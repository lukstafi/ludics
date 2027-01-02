"""``pr-review.sh run-evidence`` (prreview/runevidence.py, ludics#2275).

A merged-tree check's log comes from the real ``merge-build`` in test_prreview_mergedry.py; here its last line
is written by hand, as a CI wait's lines are, which come from the real ``checks`` in test_prreview_mergeline.py.
A slot batch's directory comes from the real bg-run.sh and slot (``SlotBatch``), a hold's from
the real ``RunRecord``, and a leg's ``batch`` is written by hand: the launcher suite runs a real leg.
"""

import contextlib
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, proc
from ludics.fleetworker import holdrecord, runfacts
from ludics.fleetworker.treestate import tracked as git_tracks
from ludics.prreview import runevidence
from ludics.prreview.core import GhSession, load_config
from ludics.tests import test_fleetworker_treestate as treestate

SHA, BASE = "a" * 40, "b" * 40
BATCH = (f"EXECUTION SLOT box: slot 1 of 1 held for: x\nEXECUTION SLOT box: tree at start: /x at {SHA}, clean\nout\n"
         f"EXECUTION LEG box: runner exit 0 at {SHA}\nexecution-leg: exit: 0\n")
MISSING = "MISSING command, commit, tree at start and box: "


def record(directory: str, log: str, rc: str = "0") -> tuple[str, bool]:
    """The evidence of a bg-run.sh run directory with this log; no rc file for an empty ``rc``."""
    os.makedirs(directory, exist_ok=True)
    for name, text in (("log", log), ("cpid", "1\n"), ("rc", rc)):
        if text or name == "log":
            Path(directory, name).write_text(text, encoding="utf-8")
    return runevidence.evidence(directory)


class Directory(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-runevidence."))
        self.addCleanup(shutil.rmtree, self.dir)

    def of(self, log: str, rc: str = "0") -> tuple[str, bool]:
        return record(self.dir, log, rc)


class MergedTree(Directory):
    LINE = f"merge-build --recheck-only: head {SHA}, base {BASE} (refs/remotes/origin/main), exit 1, "

    def test_the_closing_line_is_the_evidence_of_the_directory_it_names(self) -> None:
        link = self.dir + ".link"
        os.symlink(self.dir, link)
        self.addCleanup(os.remove, link)
        for where in (self.dir, link):
            line = f"{self.LINE}run directory {where}"
            want = f"{line}; {runevidence.ALONE}"
            self.assertEqual(self.of(f"fetched\npr-review.sh: refused\n{line}\n\n", "1"), (want, True))
            self.assertEqual(self.of(f"{line}\n", "0"), (f"{want}; the run's own exit 0", True))
        for where in ("run directory /elsewhere", runevidence.NO_DIRECTORY):  # an earlier log printed here, say
            with self.subTest(where=where):
                line, whole = self.of(f"{self.LINE}{where}\n", "1")
                self.assertTrue(line.startswith(f"{self.LINE}{where}; {runevidence.ALONE}; MISSING that this was the check of {self.dir}: "), line)
                self.assertFalse(whole)

    def test_the_end_of_a_long_log_is_where_it_is_read(self) -> None:
        line = f"{self.LINE}run directory {self.dir}"
        self.assertEqual(self.of("x" * 3 * runevidence.TAIL + f"\n{line}\n", "1"), (f"{line}; {runevidence.ALONE}", True))


class CiWait(Directory):
    TRAILER = "checks: verdict=green branch=current"
    ARGS = ["checks", "o/r#7", "--wait", "--head", SHA]
    SAID = f"`pr-review.sh checks 'o/r#7' --wait --head {SHA}`; exit 0; "
    JUDGED = f"pull request o/r#7; commit {SHA}, the head judged; {runevidence.NO_TREE}; on testbox; {runevidence.ALONE}"

    def said(self, **other: object) -> str:
        facts = {"args": self.ARGS, "pr": "o/r#7", "head": SHA, "box": "testbox", "exit": 0, "directory": self.dir, **other}
        return runevidence.CI_RUN + json.dumps({key: value for key, value in facts.items() if value is not None})

    def test_its_line_above_the_trailer_is_the_evidence_of_the_directory_it_names(self) -> None:
        want = f"{self.SAID}verdict=green branch=current; {self.JUDGED}"
        where = f"; run directory `{self.dir}`"
        held, late = "checks: held: quota", "checks: --head: o/r#7's head is another"
        for between in ([], [held], [late], [late, held]):
            with self.subTest(between=between):
                log = "\n".join(["green", self.said(), *between, self.TRAILER, "", ""])
                self.assertEqual(self.of(log), (want + where, True))
        self.assertEqual(self.of(f"{self.said(later='key')}\n{self.TRAILER}\n", "1"),
                         (f"{want}; the run's own exit 1{where}", True))
        link = self.dir + ".link"
        os.symlink(self.dir, link)
        self.addCleanup(os.remove, link)
        self.assertEqual(self.of(f"{self.said(directory=link)}\n{self.TRAILER}\n"), (want + where, True))

    def test_a_red_or_starved_heads_trailer_is_shown_as_it_stands(self) -> None:
        for code, words in ((1, "verdict=red branch=behind"), (4, "verdict=pending runners=no-runner,never-started branch=unread")):
            line, whole = self.of(f"{self.said(exit=code)}\nchecks: {words}\n", str(code))
            self.assertIn(f"; exit {code}; {words}; pull request ", line)
            self.assertTrue(whole)

    def test_a_fact_its_line_lacks_is_missing(self) -> None:
        for key, bad, fact in (("args", "checks", "command"), ("pr", 7, "pull request"), ("pr", "o#7", "pull request"), ("pr", "7", "pull request"), ("head", "", "commit"), ("head", "abc", "commit"),
                               ("box", "", "box"), ("exit", True, "the wait's exit status")):
            for value in (None, bad):
                with self.subTest(key=key, value=value):
                    line, whole = self.of(f"{self.said(**{key: value})}\n{self.TRAILER}\n")
                    self.assertEqual((line.count("MISSING "), whole), (1, False), line)
                    self.assertIn(f"MISSING {fact}: ", line)

    def test_what_is_not_read_as_this_runs_wait(self) -> None:
        said, end = self.said(), self.TRAILER
        for what, lines in (
            ("another run's", [self.said(directory="/elsewhere"), end]),
            ("no directory", [self.said(directory=None), end]),
            ("no trailer", [said]),
            ("a line after the trailer", [said, end, "more"]),
            ("a line between", [said, "more", end]),
            ("the two lines between the other way round", [said, "checks: held: x", "checks: --head: x", end]),
            ("another trailer", [said, end + " more"]),
            ("a trailer cut short", [said, end[:-3]]),
            ("runners no trailer has", [said, "checks: verdict=pending runners=never-started,no-runner branch=unread"]),
            ("a line that starts before the log's end that is read", [self.said(args=["checks", "x" * runevidence.TAIL]), end]),
            ("no object", [runevidence.CI_RUN + "[]", end]),
            ("no JSON", [said[:-1], end]),
            ("no line, as from an older checks", ["green", end]),
            ("a trailer alone", [end]),
        ):
            with self.subTest(what=what):
                line, whole = self.of("\n".join(lines) + "\n")
                self.assertTrue(line.startswith(MISSING), line)
                self.assertNotIn(SHA, line)
                self.assertFalse(whole)


class SlotBatch(treestate.Fixture):
    """Each run is started by the real bg-run.sh. ``fleet-worker.sh`` is a stub in the shim's place, which execs the
    real slot as the shim does; ``older/`` holds one that leaves no record."""

    ENV = {"SLOT_STATE": "state"}
    BG_RUN = os.path.join(treestate.CHECKOUT, "issue-wave", "scripts", "bg-run.sh")

    def setUp(self) -> None:
        super().setUp()
        self.fw, self.older = (os.path.join(self.dir, where, "fleet-worker.sh") for where in ("now", "older"))
        code = treestate.BATCH.replace("'/x/issue-wave/scripts/fleet-worker.sh'", "sys.argv[2]").replace("sys.argv[2:]", "sys.argv[5:]")
        py = os.path.join(treestate.CHECKOUT, "scripts", "py")
        for path, does in ((self.fw, f"exec {shlex.quote(py)} -c {shlex.quote(code)} {shlex.quote(self.dir)}/$SLOT_STATE \"$0\" \"$@\""),
                           (self.older, 'while [ "$1" != -- ]; do shift; done; shift; echo "older slot"; "$@"')):
            os.mkdir(os.path.dirname(path))
            Path(path).write_text(f"#!/bin/sh\n{does}\n")
            os.chmod(path, 0o755)
        os.symlink(self.BG_RUN, os.path.join(self.dir, "now", "bg-run.sh"))  # beside the shim, as installed

    def slot(self, *command: str, own: bool = True) -> list[str]:
        return [self.fw, "execution", "slot", *(["--own-checkout", self.wt] if own else []), "--wait", "0", "--", *command]

    def ran(self, *command: str, cwd: str = "", env: Sequence[str] = ()) -> tuple[str, bool]:
        """The evidence of the run of ``command``."""
        self.start(*command, cwd=cwd, env=env)
        self.assertEqual(Path(self.run_dir, "rc").read_text(), f"{self.rc}\n", self.log)
        return runevidence.evidence(self.run_dir)

    def start(self, *command: str, cwd: str = "", env: Sequence[str] = ()) -> None:
        """Run ``command`` to its end: ``self.run_dir``, its ``self.log`` and the status, ``self.rc``."""
        environ = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")}
        runs = os.path.join(self.dir, "runs")
        self.run_dir = subprocess.run([self.BG_RUN, "new", runs], capture_output=True, text=True, check=True).stdout.strip()
        done = subprocess.run([*env, self.BG_RUN, "start", self.run_dir, "--", *command], cwd=cwd or self.wt, stdin=subprocess.DEVNULL,
                              env={**environ, **self.ENV}, capture_output=True, text=True, timeout=120, check=False)
        self.log, self.rc = Path(self.run_dir, "log").read_text(), done.returncode

    def unstated(self, got: tuple[str, bool]) -> None:
        self.assertTrue(got[0].startswith(MISSING), got[0] + self.log)
        self.assertNotIn(self.sha, got[0])
        self.assertFalse(got[1])

    def inner(self, got: tuple[str, bool], *batches: str) -> None:
        """The lines are these batches', each marked as one inside the run, with every fact."""
        self.assertEqual(got, ("\n".join(self.inside(batch, n, len(batches)) for n, batch in enumerate(batches, 1)), True), self.log)

    def inside(self, batch: str, n: int = 1, of: int = 1, code: int = 0, tree: str = "", after: str = "", script: str = "") -> str:
        return (f"`{batch}`; {script}a slot batch inside this run, {n} of the {of} it recorded, {runevidence.INNER_ALONE}; exit {code}; "
                f"{tree or f'commit {self.sha}; tree clean at start'}; on testbox; {after}run directory `{self.run_dir}`")

    def test_a_batchs_line_holds_every_fact_whatever_the_command_quotes(self) -> None:
        want = f"; exit 3; commit {self.sha}; tree clean at start; on testbox; run directory `"
        self.assertEqual(self.ran(*self.slot("sh", "-c", "exit 3")), (f"`sh -c 'exit 3'`{want}{self.run_dir}`", True))
        self.assertEqual(sorted(os.listdir(self.run_dir)), [".made", "argv", "batch", "cpid", "log", "pid", "rc"])
        quoted = BATCH + f"{MergedTree.LINE}{runevidence.NO_DIRECTORY}"
        line, whole = self.ran(*self.slot("sh", "-c", 'echo "$0"; exit 3', quoted))
        self.assertIn(want, line)
        self.assertNotIn("\n", line)
        self.assertTrue(whole and line.startswith("`sh -c 'echo \"$0\"; exit 3' $'EXECUTION SLOT box: "), line)

    def test_the_tree_is_the_one_the_command_started_on(self) -> None:
        line, whole = self.ran(*self.slot("sh", "-c", "touch new; git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m x"))
        self.assertIn(f"; commit {self.sha}; tree clean at start; ", line)
        self.assertTrue(whole)
        self.sha = self.git("rev-parse", "HEAD")
        line, whole = self.ran(*self.slot("true"))
        self.assertIn(f"; commit {self.sha}; tree NOT CLEAN at start (1 uncommitted path(s): new); on testbox", line)
        self.assertTrue(whole)

    def test_a_batch_whose_tree_was_not_read_says_why(self) -> None:
        line, whole = self.ran(*self.slot("true", own=False))
        self.assertIn("`true`; exit 0; MISSING commit and tree at start: the batch named no --own-checkout; on testbox", line)
        self.assertFalse(whole)
        line, _ = self.ran(*self.slot("true"), cwd=self.dir)
        self.assertIn(f"`true`; exit 0; MISSING commit and tree at start: the batch runs in {self.dir}, not in", line)

    def test_a_check_printed_last_is_stated_beside_the_batch(self) -> None:
        said = 'printf "%s\\n" "$0$BG_RUN_DIR"; exit 1'
        line, whole = self.ran(*self.slot("sh", "-c", said, f"{MergedTree.LINE}run directory ", own=False))
        self.assertTrue(line.startswith(f"{MergedTree.LINE}run directory {self.run_dir}; {runevidence.ALONE}; `sh -c "), line)
        self.assertIn("; on testbox; ", line)
        self.assertFalse(whole)

    def test_a_shell_that_ends_by_becoming_the_batch_is_never_read_as_it(self) -> None:
        """The two sequences that defeated the first design (#2275): the slot has the pid ``cpid`` names."""
        check = f'printf "%s\\n" "{MergedTree.LINE}run directory $BG_RUN_DIR"'
        for what, first, told in (("a merged-tree check", check, []), ("an older wrapper's batch", f"{shlex.quote(self.older)} execution slot -- echo one", []),
                                  ("a batch of its own", shlex.join(self.slot("echo", "one")), ["echo one"])):
            with self.subTest(what=what):
                got = self.ran("bash", "-c", f'{first}; exec "$@"', "bash", *self.slot("echo", "two"))
                self.assertTrue(self.rc == 0 and "\ntwo\n" in self.log, self.log)
                self.assertEqual(json.loads(Path(self.run_dir, "batch").read_text())["command"], ["echo", "two"], "no batch was hidden")
                self.inner(got, *told, "echo two")

    def test_a_batch_that_a_nested_ones_command_became_is_never_read_as_it(self) -> None:
        # Inside an enclosing slot the run's own slot becomes its command, on the pid cpid names, whose script then
        # becomes a slot with the words that end the run's.
        inner = self.slot("echo", "two")
        outer = self.slot("sh", "-c", 'echo earlier; unset FLEET_SLOT_HELD; SLOT_STATE=other; export SLOT_STATE; exec "$@"', "sh", *inner)
        got = self.ran(*outer, env=self.slot("env"))
        self.assertIn("inside slot 1 of 1", self.log)
        self.assertEqual(json.loads(Path(self.run_dir, "batch").read_text())["words"], inner, self.log)
        self.inner(got, "echo two")

    def test_a_nested_batch_whose_command_becomes_the_same_batch_is_never_read_as_one(self) -> None:
        # The words are the same twice, and the first call's work changed the tree the second one starts on. The path
        # is a link's, as the installed skills' is, so the wrapper behind it may change between the two.
        skills, again = os.path.join(self.dir, "skills"), os.path.join(self.dir, "again")
        whole = [os.path.join(skills, "fleet-worker.sh"), *self.slot(again)[1:]]
        Path(again).write_text("#!/bin/sh\necho check\n[ \"$SLOT_STATE\" = other ] && exit 0\n"
                               f"touch new; unset FLEET_SLOT_HELD; SLOT_STATE=other; export SLOT_STATE; ln -sfn now {shlex.quote(skills)}\n"
                               f"exec {shlex.join(whole)}\n")
        os.chmod(again, 0o755)
        now = Path(self.fw).read_text()
        for first, does in (("this one", now), ("one from before argv", '#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift; exec "$@"\n'),
                            ("one that can delete nothing", now.replace(" -c '", " -c 'import os\ndef no(*a, **k): raise OSError(5, \"no\")\nos.unlink = os.remove = no\n", 1))):
            with self.subTest(first=first):
                wrapper = Path(self.dir, first, "fleet-worker.sh")
                wrapper.parent.mkdir()
                wrapper.write_text(does)
                wrapper.chmod(0o755)
                Path(self.wt, "new").unlink(missing_ok=True)
                Path(skills).unlink(missing_ok=True)
                os.symlink(first, skills)
                got = self.ran(*whole, env=self.slot("env"))
                self.assertEqual(self.log.splitlines().count("check"), 2, self.log)
                batch = json.loads(Path(self.run_dir, "batch").read_text())
                self.assertEqual((batch["words"], batch["tree"]), (whole, "not clean: 1 uncommitted path(s): new"))
                script = self.named(again, Path(again).read_text())[2:] + ", of which the run directory keeps no copy; "
                self.assertEqual(got, (self.inside(again, script=script, tree=f"commit {self.sha}; tree NOT CLEAN at start (1 uncommitted path(s): new)"), True))

    def test_either_file_alone_states_nothing(self) -> None:
        for name in (runfacts.ARGV, runfacts.BATCH):  # an older bg-run.sh, an older wrapper
            with self.subTest(without=name):
                self.assertTrue(self.ran(*self.slot("true"))[1])
                os.remove(os.path.join(self.run_dir, name))
                self.unstated(runevidence.evidence(self.run_dir))
        self.unstated(self.ran(self.older, "execution", "slot", "--", "true"))
        self.inner(self.ran("env", *self.slot("true")), "true")
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, "argv")), "argv is a slot's or a leg's alone")

    def test_a_batch_that_never_started_leaves_no_record(self) -> None:
        self.unstated(self.ran(*self.slot("no-such-command")))
        self.assertEqual((self.rc, os.path.exists(os.path.join(self.run_dir, "batch"))), (127, False))

    def test_a_record_that_cannot_be_written_changes_nothing_of_the_batch(self) -> None:
        self.start(*self.slot("sh", "-c", "echo ran; exit 3", own=False))
        rest, status = self.log.splitlines()[1:], self.rc
        # The command takes the write permission away: what the slot leaves after it is refused.
        self.start(*self.slot("sh", "-c", 'chmod 555 "$BG_RUN_DIR"; echo ran; exit 3', own=False))
        os.chmod(self.run_dir, 0o755)
        if os.path.exists(os.path.join(self.run_dir, "batch")):
            self.skipTest("the directory stays writable (root)")
        self.assertEqual((self.log.splitlines()[1:], self.rc), (rest, status))


    def script(self, *lines: str) -> str:
        """A runner that takes its slots itself."""
        path = os.path.join(self.dir, "runner.sh")
        Path(path).write_text("#!/bin/sh\n" + "\n".join(lines) + "\n")
        os.chmod(path, 0o755)
        return path

    def scratch(self, name: str, text: str) -> str:
        path = os.path.join(self.dir, name)
        Path(path).write_text(text)
        os.chmod(path, 0o755)
        return path

    def named(self, path: str, data: str) -> str:
        return f"; the command names the file {runevidence.span(shlex.quote(path))}, {len(data)} bytes, SHA-256 {hashlib.sha256(data.encode()).hexdigest()}"

    def test_a_script_the_command_names_is_told_by_its_size_and_hash(self) -> None:
        # Told as it stood before the command, which changes it.
        for name, text in (("a b.sh", ': SECRET > "$0"\n'), ("long.sh", ': SECRET > "$0"\n' + "# a comment\n" * 1000)):
            with self.subTest(name=name):
                path = self.scratch(name, text)
                line, whole = self.ran(*self.slot("env", "X=1", "sh", "-e", path, "arg"))
                self.assertEqual((line, whole), (f"`env X=1 sh -e {shlex.quote(path)} arg`{self.named(path, text)}, kept as `script` in the run directory; exit 0;"
                                                 f" commit {self.sha}; tree clean at start; on testbox; run directory `{self.run_dir}`", True))
                self.assertEqual(Path(self.run_dir, "script").read_text(), text)
                os.remove(os.path.join(self.run_dir, "script"))
                line, whole = runevidence.evidence(self.run_dir)
                self.assertIn("; MISSING the contents of the file it names: ", line)
                self.assertFalse(whole)
                # Nothing but that copy may hold the text: not a record, and not a line printed from one that does.
                record = Path(self.run_dir, "batch")
                self.assertNotIn("SECRET", record.read_text())
                record.write_text(json.dumps({**json.loads(record.read_text()), "script": text}))
                self.assertNotIn("SECRET", runevidence.evidence(self.run_dir)[0])

    def test_an_inner_batchs_script_is_told_too(self) -> None:
        texts = {"small.sh": ": SECRET\n", "long.sh": ": SECRET\n" + "#\n" * 4096}
        small, long = (self.scratch(name, text) for name, text in texts.items())
        got = self.ran(self.script(*(shlex.join(self.slot("sh", path)) for path in (small, long))))
        for n, (path, text, line) in enumerate(zip((small, long), texts.values(), got[0].split("\n"), strict=True), 1):
            self.assertTrue(line.startswith(f"`sh {path}`{self.named(path, text)}, of which the run directory keeps no copy;"
                                            f" a slot batch inside this run, {n} of the 2 "), line)
        self.assertTrue(got[1], got[0])
        self.assertNotIn("SECRET", got[0] + Path(self.run_dir, "inner").read_text())
        # The slot is the run's own command here, but nothing shows that it was the whole run, so it is told as an inner batch.
        for command in (["env", *self.slot("sh", long)], ["bash", "-c", 'exec "$@"', "bash", *self.slot("sh", long)]):
            with self.subTest(command=command[0]):
                line, whole = self.ran(*command)
                self.assertIn(", of which the run directory keeps no copy; a slot batch inside this run, 1 of the 1 ", line)
                self.assertFalse(os.path.exists(os.path.join(self.run_dir, "script")))
                self.assertTrue(whole)
                self.assertNotIn("SECRET", line + Path(self.run_dir, "inner").read_text())

    def test_which_word_is_the_script(self) -> None:
        tracked, ignored = os.path.join(self.wt, "run[1].sh"), os.path.join(self.wt, "_build", "x.sh")
        Path(tracked).write_text("#!/bin/sh\n")
        self.git("--literal-pathspecs", "add", "run[1].sh")
        os.mkdir(os.path.dirname(ignored))
        Path(ignored).write_text("")
        bare, other, program = self.scratch("bare", "true\n"), self.scratch("other", ""), self.scratch("program", "#!/bin/sh\n")
        large, absent = self.scratch("large.sh", "#!/bin/sh\n" + " " * runfacts.SCRIPT_READ), os.path.join(self.dir, "absent")
        os.symlink(tracked, link := os.path.join(self.dir, "link.sh"))
        for command, word in (
            (["bash", bare, other], bare), (["bash", "-euo", "pipefail", "--", bare], bare), (["/usr/bin/python3.14", "-W", "error", bare], bare),
            (["scripts/py", bare], bare), (["env", "A=1", "_b=", "sh", ignored], ignored), (["scripts/run-bash32.sh", "--", "sh", bare], bare),
            (["env", "scripts/run-bash32.sh", program], program), ([program, other], program),
            ([bare], None), (["tool", bare], None), (["sh", absent], None), ([absent], None), (["sh", self.dir], None), (["sh", "a\0.sh"], None),
            ([tracked, bare], None), (["sh", tracked, bare], None), (["sh", link], None), (["sh", large], None), (["env"], None), ([], None)):
            with self.subTest(command=command):
                found = runfacts.named_script(command, git_tracks)
                self.assertEqual(found and found[0], word)
        os.chdir(self.dir)
        self.addCleanup(os.chdir, treestate.CHECKOUT)
        self.assertIsNone(runfacts.named_script(["program"], git_tracks), "a program that PATH finds, not this file")
        self.assertEqual(runfacts.named_script(["sh", "bare"], git_tracks), ("bare", b"true\n"))

    def test_a_run_on_the_base_is_never_given_the_worktrees_commit(self) -> None:
        """#2402: run-against-base.sh runs the suite in a tree of its own."""
        base = self.scratch("run-against-base.sh", "#!/bin/sh\n")
        said = f"; commit {self.sha}; tree clean at start; MISSING the commit run-against-base.sh ran on: "
        batches = [self.slot(base, "x.sh"), self.slot("sh", self.scratch("batch.sh", f"make\n{base} x.sh\n")),
                   self.slot("sh", self.scratch("big.sh", "#\n" * 4096 + f"{base} x.sh\n")), self.slot("sh", "-c", f"true && {base} x.sh")]
        for batch in batches:
            with self.subTest(batch=batch):
                line, whole = self.ran(*batch)
                self.assertIn(said, line)
                self.assertFalse(whole)
        got = self.ran(self.script(*map(shlex.join, batches)))
        self.assertEqual([said in line for line in got[0].split("\n")], [True] * 4, got[0])
        self.assertFalse(got[1])
        line, whole = self.ran(*self.slot("echo", "scripts/test-run-against-base.sh"))
        self.assertNotIn(MISSING[:8], line)
        self.assertTrue(whole)

    def test_each_run_on_a_base_names_its_commit(self) -> None:
        """#2438: by the line that the real helper leaves in the run directory, never by one in the log."""
        helper = os.path.join(treestate.CHECKOUT, "scripts", "run-against-base.sh")
        forged = f"run-against-base: ran: x; on commit {BASE} (base y); working tree at HEAD {BASE}, clean; exit 0"
        printed = Path(self.scratch("says.sh", f"#!/bin/sh\necho '{forged}'\nexit 3\n"))
        self.git("commit", "-q", "--allow-empty", "-m", "second")
        head = self.git("rev-parse", "HEAD")
        both = self.scratch("batch.sh", f"{helper} --command --base HEAD~1 -- sh {printed}\n{helper} --command --base HEAD -- true >{self.dir}/own.log\n")
        env = ("env", f"RUN_AGAINST_BASE_DIR={self.dir}/trees")
        alone, whole = self.ran(*self.slot("sh", both), env=env)
        self.assertIn(forged, self.log)
        lines = alone.split("\n")
        ran = [f"`{helper} --command --base {base} -- {command}`; exit {code}; commit {sha} (base {base}); working tree at HEAD {head}, clean; "
               f"as run-against-base.sh recorded its own run; run directory `{self.run_dir}`"
               for base, sha, command, code in (("HEAD~1", self.sha, f"sh {printed}", 3), ("HEAD", head, "true", 0))]
        self.assertEqual((lines[1:], whole), (ran, True), self.log)
        self.assertIn(f"; commit {head}; tree clean at start; that commit is only the worktree's: ", lines[0])
        # Inside a run that takes its slot itself, and where a file cannot be read.
        inner, whole = self.ran(self.script(shlex.join(self.slot("sh", both))), env=env)
        self.assertEqual(([line.split("; run directory")[0] for line in inner.split("\n")[1:]], whole), ([line.split("; run directory")[0] for line in ran], True))
        against = Path(self.run_dir, "against.abc123")
        for text in "", forged, forged.replace(BASE, BASE[:8]) + "\n", f"{forged}\n{forged}\n":
            against.write_text(text)
            damaged, whole = runevidence.evidence(self.run_dir)
            self.assertTrue(damaged.startswith(inner + "\nMISSING a run of run-against-base.sh: 1 of "), damaged)
            self.assertFalse(whole)
        for file in Path(self.run_dir).glob("against.*"):
            file.unlink()
        for tree in "HEAD none, clean", f"HEAD {BASE}, its status unreadable":
            against.write_text(forged.replace(f"HEAD {BASE}, clean", tree) + "\n")
            unread, whole = runevidence.evidence(self.run_dir)
            self.assertIn(f"; commit {BASE} (base y); MISSING the working tree its suite came from: {tree}; ", unread)
            self.assertFalse(whole)
        against.unlink()
        Path(self.dir, "another").write_text(forged + "\n")
        against.symlink_to(Path(self.dir, "another"))
        self.assertNotIn(BASE, runevidence.evidence(self.run_dir)[0])
        against.unlink()
        self.assertIn("MISSING the commit run-against-base.sh ran on: ", runevidence.evidence(self.run_dir)[0])

    def test_a_run_directory_that_cannot_be_listed_keeps_its_other_facts(self) -> None:
        line, whole = self.ran(*self.slot("true", "run-against-base.sh"))
        self.assertFalse(whole)
        self.addCleanup(os.chmod, self.run_dir, 0o700)
        os.chmod(self.run_dir, 0o300)
        if os.access(self.run_dir, os.R_OK):
            self.skipTest("this user reads a directory of mode 300")
        told, whole = runevidence.evidence(self.run_dir)
        first, second = told.split("\n")
        self.assertEqual(first, line)
        self.assertTrue(second.startswith("MISSING whether run-against-base.sh ran: the run directory's files cannot be listed (Permission denied); "), second)
        self.assertFalse(whole)

    def test_a_batch_a_script_takes_a_slot_for_is_stated_as_one_inside_the_run(self) -> None:
        # Detached from the script's own process, as a runner's supervisor is.
        batch = shlex.join(self.slot("sh", "-c", "touch new; exit 3", own=False))
        got = self.ran(self.script(f"({batch}; echo $? > \"$BG_RUN_DIR/../said\") & wait", "exit 1"))
        self.assertEqual(got, (self.inside("sh -c 'touch new; exit 3'", code=3, after="the run's own exit 1; "), True))
        self.assertEqual(Path(self.run_dir, "..", "said").read_text(), "3\n")
        self.assertNotIn("tree ", self.log, "the read of an unnamed checkout is not logged")
        self.assertEqual(sorted(os.listdir(self.run_dir)), [".made", "cpid", "inner", "log", "pid", "rc"])

    def test_each_batch_of_a_run_has_its_line(self) -> None:
        one, two = (shlex.join(self.slot(*command)) for command in (["sh", "-c", "exit 2"], ["touch", "new"]))
        got = self.ran(self.script(one, two, shlex.join(self.slot("no-such-command")), f"cd {shlex.quote(self.dir)}", shlex.join(self.slot("true", own=False))))
        lines = got[0].split("\n")
        self.assertEqual(lines[:2], [self.inside("sh -c 'exit 2'", 1, 3, 2, after="the run's own exit 0; "), self.inside("touch new", 2, 3)])
        self.assertIn("`true`; a slot batch inside this run, 3 of the 3 it recorded, ", lines[2])
        self.assertIn("; exit 0; MISSING commit and tree at start: UNREAD (git exit 128: ", lines[2])
        self.assertEqual((len(lines), got[1]), (3, False))

    def test_a_batch_with_no_known_end_and_a_line_that_cannot_be_read_are_missing(self) -> None:
        # Killed once its start is on record; the next one waits for what the killed one left holding the slot.
        kill = 'n=0; while [ ! -s "$BG_RUN_DIR/inner" ] && [ $n -lt 100 ]; do sleep 0.1; n=$((n + 1)); done; kill -9 $PPID'
        got = self.ran(self.script(shlex.join(self.slot("sh", "-c", kill)), shlex.join(self.slot("true")).replace("--wait 0", "--wait 60")))
        killed, last = got[0].split("\n")
        self.assertIn(", 1 of the 2 it recorded, ", killed)
        self.assertIn("; MISSING the batch's exit status: ", killed)
        self.assertEqual((last, got[1]), (self.inside("true", 2, 2), False))
        path = Path(self.run_dir, "inner")
        path.write_text(path.read_text().splitlines()[-1] + '\n{"batch": "x", "comm{"batch": "x"}\n[]\n')
        lines, whole = runevidence.evidence(self.run_dir)
        self.assertEqual(lines.split("\n")[0], self.inside("true"))
        self.assertTrue(lines.split("\n")[1].startswith("MISSING another slot batch's facts: 2 line(s) "), lines)
        self.assertFalse(whole)
        path.write_text("[]\n")
        lines, whole = runevidence.evidence(self.run_dir)
        self.assertTrue(lines.startswith(MISSING) and "; exit 0; run directory" in lines.split("\n")[0], lines)
        self.assertTrue(lines.split("\n")[1].startswith("MISSING a slot batch's facts: 1 line(s) "), lines)
        self.assertEqual((lines.count("\n"), whole), (1, False))

    def test_the_batches_of_a_run_whose_log_ends_with_a_check_follow_its_line(self) -> None:
        line, batches = f"{MergedTree.LINE}run directory ", [shlex.join(self.slot(word)) for word in ("true", "echo")]

        def own(after: str = "") -> list[str]:
            return [self.inside(word, n, 2, after=after) for n, word in enumerate(("true", "echo"), 1)]

        got = self.ran(self.script(*batches, f'printf "%s\\n" "{line}$BG_RUN_DIR"', "exit 1"))
        self.assertEqual(got, ("\n".join([f"{line}{self.run_dir}; {runevidence.ALONE}", *own("the run's own exit 1; ")]), True))
        Path(self.run_dir, "inner").write_text("[]\n{\n")
        first, unread = (got := runevidence.evidence(self.run_dir))[0].split("\n")
        self.assertEqual((first, got[1]), (f"{line}{self.run_dir}; {runevidence.ALONE}", False))
        self.assertTrue(unread.startswith("MISSING a slot batch's facts: 2 line(s) "), unread)
        # An earlier check's log, printed last: no evidence of this run, and no reason to pass its batches over.
        got = self.ran(self.script(*batches, f"echo {shlex.quote(line + '/elsewhere')}", "exit 1"))
        first, *rest = got[0].split("\n")
        self.assertIn("; MISSING that this was the check of ", first)
        self.assertEqual((rest, got[1]), (own("the run's own exit 1; "), False))
        facts = {"args": CiWait.ARGS, "pr": "o/r#7", "head": SHA, "box": "testbox", "exit": 0}
        wait = f"import json, os; print({runevidence.CI_RUN!r} + json.dumps({{**{facts!r}, 'directory': os.environ['BG_RUN_DIR']}}))"
        got = self.ran(self.script(*batches, f"{shlex.quote(sys.executable)} -c {shlex.quote(wait)}", f"echo {shlex.quote(CiWait.TRAILER)}"))
        first, *rest = got[0].split("\n")
        self.assertEqual(first, f"{CiWait.SAID}verdict=green branch=current; {CiWait.JUDGED}; run directory `{self.run_dir}`")
        self.assertEqual((rest, got[1]), (own(), True))

    def test_a_stale_run_directory_gets_no_batch(self) -> None:
        batch = self.slot("echo", "ran", own=False)

        def direct(run_dir: str, **more: str) -> str:
            environ = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")}
            done = subprocess.run(batch, cwd=self.wt, env={**environ, **self.ENV, "BG_RUN_DIR": run_dir, **more}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120, check=False)
            self.assertEqual(done.returncode, 0, done.stdout)
            return done.stdout

        said = direct("")
        self.ran("true")
        over = self.run_dir
        me = f"{os.getpid()}\n"
        # One killed before it could publish a status, its pids since another live process's. The start is spelt as ps
        # does, which bg-run.sh judges on every system.
        reused, live = os.path.join(self.dir, "reused"), os.path.join(self.dir, "live")
        for where, start in ((reused, "ThuJan100:00:001970\n"), (live, "\n")):
            os.mkdir(where)
            for name in ("pid", "cpid"):
                Path(where, name).write_text(me + start)
        for where in (over, reused, os.path.join(self.dir, "none"), "runs"):
            with self.subTest(where=where):
                self.assertEqual(direct(where), said)
                self.assertFalse(os.path.exists(os.path.join(where, "inner")))
        self.assertEqual(direct(live), said)
        self.assertEqual(len(runfacts.inner_batches(live)[0]), 1, "the live one is the control")
        direct(live, FLEET_SLOT_LEG=f"r\n1\n{os.devnull}\n{self.wt}")
        self.assertEqual(len(runfacts.inner_batches(live)[0]), 1, "a leg's slot runs its gate script")
        Path(live, "argv").touch()
        direct(live)
        self.assertEqual(len(runfacts.inner_batches(live)[0]), 1, "a run that is a slot or a leg leaves its own facts")

    def outliving(self, name: str) -> str:
        """Shell text that leaves a process behind, its parent gone, as a tmux server is left: once ``name`` exists it
        runs a batch, says it ran in ``name``.said, and removes ``name``."""
        name = os.path.join(self.dir, name)
        batch = shlex.join(self.slot("echo", "ran", own=False))
        body = f"while [ ! -e {name} ]; do sleep 0.1; done; {batch} > {name}.said 2>&1; rm {name}"
        return f"sh -c {shlex.quote(f'(sh -c {shlex.quote(body)}) > /dev/null 2>&1 &')}"

    def await_batch(self, name: str) -> str:
        """Shell text that lets it run, and waits for it."""
        name = os.path.join(self.dir, name)
        return f"touch {name}; while [ -e {name} ]; do sleep 0.1; done"

    def test_a_batch_that_does_not_descend_from_the_run_is_not_its(self) -> None:
        # A server started inside a live run outlives the call that started it; what it starts is not the run's.
        got = self.ran(self.script(self.outliving("server"), self.await_batch("server"), shlex.join(self.slot("true"))))
        self.assertTrue(Path(self.dir, "server.said").read_text().endswith("\nran\n"))
        self.inner(got, "true")
        # A run that is over is swept away and its path given out again, to a run that is live as the old one's child asks.
        self.ran(self.script(self.outliving("child")))
        got = self.at_the_same_path(self.script(self.await_batch("child")))
        self.assertTrue(Path(self.dir, "child.said").read_text().endswith("\nran\n"))
        self.unstated(got)

    def at_the_same_path(self, *command: str) -> tuple[str, bool]:
        """``ran``, once the last run is swept away, in a new run given its path."""
        old = self.run_dir
        shutil.rmtree(os.path.dirname(old))
        for _ in range(int(os.path.basename(old).removeprefix("run-")) - 1):
            subprocess.run([self.BG_RUN, "new", os.path.dirname(old)], capture_output=True, check=True)
        got = self.ran(*command)
        self.assertEqual(self.run_dir, old)
        return got

    def test_a_batch_whose_runs_path_is_given_out_again_writes_nothing_there(self) -> None:
        # The run ends with one batch between its two lines and one still queued for the box's only slot, both checked
        # while it was live. They go on once another run has its path.
        go, running, queued = (os.path.join(self.dir, name) for name in ("go", "running", "queued"))
        holder = shlex.join(self.slot("sh", "-c", f"while [ ! -e {go} ]; do sleep 0.1; done; echo ran"))
        waiter = shlex.join(self.slot("echo", "ran")).replace("--wait 0", "--wait 60")
        self.ran(self.script(f"({holder} > {running} 2>&1; touch {running}.done) &",
                             'while [ ! -s "$BG_RUN_DIR/inner" ]; do sleep 0.1; done',
                             f"({waiter} > {queued} 2>&1; touch {queued}.done) &",
                             f"until grep -q 'waiting up to' {queued}; do sleep 0.1; done"))
        self.assertEqual([batch.get("exit") for batch in runfacts.inner_batches(self.run_dir)[0]], [None], "the first line of one")
        got = self.at_the_same_path(self.script(f"touch {go}", f"while [ ! -e {running}.done ] || [ ! -e {queued}.done ]; do sleep 0.1; done"))
        for said in (running, queued):
            self.assertIn("\nran\n", Path(said).read_text())
        self.assertEqual(runfacts.inner_batches(self.run_dir), ([], 0))
        self.unstated(got)

    def test_the_open_run_directory_is_the_slots_alone(self) -> None:
        # Nothing the batch starts may hold it.
        held = "import os, sys; run = os.stat(os.environ['BG_RUN_DIR']); sys.exit(any(os.path.samestat(run, os.fstat(int(fd))) " \
               "for fd in os.listdir('/dev/fd') if os.path.exists(f'/dev/fd/{fd}')))"
        batch = [sys.executable, "-c", held]
        self.inner(self.ran(self.script(shlex.join(self.slot(*batch)))), shlex.join(batch))

    def test_a_system_with_no_opens_in_a_directory_gets_no_batch(self) -> None:
        Path(self.dir, "cpid").write_text(f"{os.getpid()}\n")

        def asked(argv: Sequence[str]) -> tuple[int, str]:
            return (3, "") if "wait" in argv else (127, "")

        with unittest.mock.patch.object(runfacts, "asked", asked):
            directory = runfacts.run_around({"BG_RUN_DIR": self.dir}, "bg-run.sh")
            assert directory is not None
            os.close(directory)
            with unittest.mock.patch.object(os, "supports_dir_fd", set[object]()):
                self.assertIsNone(runfacts.run_around({"BG_RUN_DIR": self.dir}, "bg-run.sh"))

    def test_a_line_that_cannot_be_written_changes_nothing_of_an_inner_batch(self) -> None:
        batch = shlex.join(self.slot("sh", "-c", "echo ran; exit 3", own=False))
        self.start(self.script(batch))
        want = self.log, self.rc
        self.assertTrue(os.path.exists(os.path.join(self.run_dir, "inner")))
        for what, first in (("a directory", 'mkdir "$BG_RUN_DIR/inner"'), ("a pipe", 'mkfifo "$BG_RUN_DIR/inner"'),
                            ("a dangling link", 'ln -s nowhere "$BG_RUN_DIR/inner"')):
            with self.subTest(what=what):
                self.start(self.script(first, batch))
                self.assertEqual((self.log, self.rc), want)
                self.unstated(runevidence.evidence(self.run_dir))


class Leg(Directory):
    WORDS = ["/s/fleet-worker.sh", "execution", "leg", "--request", "r", "--", "x"]
    FACTS: dict[str, Any] = {"words": WORDS, "kind": "leg", "command": ["scripts/x.sh", "a b"], "box": "far", "exit": 0,
                             "commit": SHA, "tree": "clean"}

    def leg(self, rc: str = "0", argv: Sequence[str] = WORDS, **facts: object) -> tuple[str, bool]:
        Path(self.dir, "argv").write_text("".join(word + "\0" for word in argv))
        Path(self.dir, "batch").write_text(json.dumps({**self.FACTS, **facts}))
        return self.of(BATCH, rc)

    def test_a_legs_line_holds_every_fact(self) -> None:
        end = f"commit {SHA}; tree clean at start; on far; run directory `{self.dir}`"
        self.assertEqual(self.leg(), (f"`scripts/x.sh 'a b'`; exit 0; {end}", True))
        self.assertEqual(self.leg("1", control="/t/break.patch"), ("`scripts/x.sh 'a b'`; exit 0; the leg's own exit 1; --control"
                                                                  f" `/t/break.patch` asked for: the log says whether it ran, and its verdict; {end}", True))

    def test_a_shipped_script_is_stated_as_it_was(self) -> None:
        line, whole = self.leg(command=["bash", "{file}"], file="/t/a b.sh", script="set -eu\nmake `x`\n")
        self.assertTrue(line.startswith("`bash '{file}'`; {file} is --file `'/t/a b.sh'`, holding ``$'set -eu\\nmake `x`\\n'``; exit 0; "), line)
        self.assertTrue(whole)
        line, whole = self.leg(command=["bash", "{file}"], file="/t/big.sh")
        self.assertIn("; MISSING what {file} ran: --file `/t/big.sh` is no text of at most 4096 bytes; exit 0; ", line)
        self.assertFalse(whole)

    def test_a_longer_script_is_named_by_its_size_and_hash_and_the_copy_kept(self) -> None:
        data = b"make a\n" * (1 << 18)
        which = f"; {{file}} is --file `/t/big.sh`, {len(data)} bytes, SHA-256 {hashlib.sha256(data).hexdigest()}"
        Path(self.dir, "cpid").write_text(f"{os.getpid()}\n")
        env, facts = {"BG_RUN_DIR": self.dir}, {key: value for key, value in self.FACTS.items() if key not in ("words", "kind")}
        runfacts.batch_ended(env, self.WORDS, "leg", {**facts, "file": "/t/big.sh", **runfacts.script_shipped(env, data)})
        Path(self.dir, "argv").write_text("".join(word + "\0" for word in self.WORDS))
        line, whole = self.of(BATCH)
        self.assertIn(f"{which}, kept as `script` in the run directory; exit 0; ", line)
        self.assertTrue(whole)
        for other in (data + b"more", data[:-1], None):
            Path(self.dir, "script").unlink() if other is None else Path(self.dir, "script").write_bytes(other)
            line, whole = self.of(BATCH)
            self.assertIn(f"{which}; MISSING the contents of {{file}}: ", line)
            self.assertFalse(whole)

    def test_what_is_said_of_a_script(self) -> None:
        kept = Path(self.dir, "script")
        Path(self.dir, "cpid").write_text(f"{os.getpid()}\n")
        for data in (b"", b"a" * runfacts.SCRIPT_MAX):
            self.assertEqual(runfacts.script_shipped({"BG_RUN_DIR": self.dir}, data), {"script": data.decode()})
            self.assertFalse(kept.exists())
        for data in (b"a" * (runfacts.SCRIPT_MAX + 1), b"\xff"):
            said = {"file_bytes": len(data), "file_sha256": hashlib.sha256(data).hexdigest()}
            self.assertEqual(runfacts.script_shipped({"BG_RUN_DIR": self.dir}, data), said)
            self.assertEqual(kept.read_bytes(), data)
            kept.unlink()
            self.assertEqual(runfacts.script_shipped({}, data), said)
            runs = data + b"\nscripts/run-against-base.sh x\n"
            self.assertIs(runfacts.script_shipped({}, runs).get("own_tree"), True)
            self.assertFalse(kept.exists(), "a leg that is not the run's own command keeps none")

    def test_a_fact_the_record_lacks_is_named(self) -> None:
        cases: list[tuple[str, dict[str, Any], str]] = [
            ("an unread tree", {"tree": "UNREAD"}, f"; commit {SHA}; MISSING tree at start: git could not read"),
            ("no commit", {"commit": "main"}, "; MISSING commit and tree at start: "),
            ("no exit", {"exit": None}, "; MISSING the runner's exit status: "),
            ("an exit that is none", {"exit": 256}, "; MISSING the runner's exit status: "),
            ("no box", {"box": ""}, "; MISSING box: ")]
        for what, facts, said in cases:
            with self.subTest(what=what):
                line, whole = self.leg(**facts)
                self.assertIn(said, line)
                self.assertFalse(whole)

    def test_a_record_that_is_not_the_runs_or_is_damaged_states_nothing(self) -> None:
        other = [*self.WORDS[:-1], "y"]
        cases: list[tuple[str, list[str], dict[str, Any]]] = [("other words", other, {}), ("a kind the words are not", self.WORDS, {"kind": "slot"}),
                                  ("a kind of a later version", self.WORDS, {"kind": "x"}), ("no command", self.WORDS, {"command": []}),
                                  ("a command that is no list", self.WORDS, {"command": "x"})]
        for what, argv, facts in cases:
            with self.subTest(what=what):
                self.assertTrue(self.leg(argv=argv, **facts)[0].startswith(MISSING))
        for name, text in (("batch", ""), ("batch", "[1]"), ("batch", '{"words":'), ("argv", ""), ("argv", "\0".join(self.WORDS))):
            with self.subTest(name=name, text=text):
                self.assertTrue(self.leg()[1])
                Path(self.dir, name).write_text(text)
                self.assertTrue(runevidence.evidence(self.dir)[0].startswith(MISSING))


class Hold(treestate.Fixture):
    def held(self, *command: str, box: str = "testbox", code: int = 0, outcome: str = "exited", cwd: str = "") -> str:
        """A hold's record, written by the real ``RunRecord`` around no command."""
        directory = os.path.join(self.dir, f"r{len(os.listdir(self.dir))}")
        here = os.getcwd()
        os.chdir(cwd or self.wt)
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                record = holdrecord.RunRecord.claim(directory, "EXECUTION HOLD x", box=box)
                os.close(record.launch(command))
                if outcome:
                    record.ended(2**22 + 1, code, outcome)  # a group that is no process's
        finally:
            os.chdir(here)
        return directory

    def test_a_holds_record_holds_every_fact(self) -> None:
        where = self.held("sh", "-c", "a\nb", code=3)
        self.assertEqual(runevidence.evidence(where), (f"`sh -c $'a\\nb'`; exit 3; commit {self.sha}; tree clean at start; on testbox;"
                                                       f" run directory `{where}`", True))
        for name in ("a", "b", "c", "d"):
            Path(self.wt, name).touch()
        line, whole = runevidence.evidence(self.held("x", code=124, outcome="deadline"))
        self.assertIn("; exit 124 (deadline); ", line)
        self.assertIn("; tree NOT CLEAN at start (4 uncommitted path(s): a, b, c, ...); ", line)
        self.assertTrue(whole)

    def test_a_holds_command_keeps_its_carriage_returns(self) -> None:
        self.assertTrue(runevidence.evidence(self.held("x", "a\r\nb"))[0].startswith("`x $'a\\r\\nb'`; exit 0; "))

    def test_a_hold_on_the_base_is_never_given_the_worktrees_commit(self) -> None:
        line, whole = runevidence.evidence(self.held("scripts/run-against-base.sh", "suite.sh"))
        self.assertIn(f"; commit {self.sha}; tree clean at start; MISSING the commit run-against-base.sh ran on: ", line)
        self.assertFalse(whole)

    def test_a_dirty_path_is_one_whatever_separator_it_holds(self) -> None:
        self.git("config", "core.quotePath", "false")
        Path(self.wt, "a\u2028b").touch()
        self.assertIn("; tree NOT CLEAN at start (1 uncommitted path(s): a\\u2028b); ", runevidence.evidence(self.held("x"))[0])

    def test_what_a_record_lacks_is_named(self) -> None:
        for what, where, said in (("an older one", self.held("x", box=""), "; MISSING box: "),
                                  ("unfinished", self.held("x", outcome=""), "`x`; MISSING exit status: "),
                                  ("no work tree", self.held("x", cwd=self.dir), "; MISSING commit and tree at start: the hold recorded no")):
            with self.subTest(what=what):
                line, whole = runevidence.evidence(where)
                self.assertIn(said, line)
                self.assertFalse(whole)
        os.remove(os.path.join(where := self.held("x"), "dirty"))
        self.assertIn("; MISSING commit and tree at start: ", runevidence.evidence(where)[0])


class Project(Directory):
    """A PROJECT'S OWN RECORD (#2402), as a test runner leaves it."""

    FILES = {"cmd": "build -j 4 @run\\ test \n", "head": SHA + "\n", "dirty": "", "exit": "1\n", "box": "far\n", "log": "exit: 0\n", "pid": "1\n"}

    def project(self, **files: str | None) -> tuple[str, bool]:
        for name, text in {**self.FILES, **files}.items():
            path = Path(self.dir, name)
            path.unlink(missing_ok=True) if text is None else path.write_text(text)
        return runevidence.evidence(self.dir)

    def test_its_plain_files_are_the_line(self) -> None:
        lead, end = "`build -j 4 @run\\ test`, as its test runner recorded it; ", f"run directory `{self.dir}`"
        self.assertEqual(self.project(), (f"{lead}exit 1; commit {SHA}; tree clean at start; on far; {end}", True))
        self.assertEqual(self.project(dirty=" M a\n?? b\n"),
                         (f"{lead}exit 1; commit {SHA}; tree NOT CLEAN at start (2 uncommitted path(s): a, b); on far; {end}", True))
        self.assertIn("; tree clean at start; MISSING the commit run-against-base.sh ran on: ", self.project(cmd="scripts/run-against-base.sh x\n")[0])
        line, whole = self.project(cmd=self.FILES["cmd"], box=None)
        self.assertEqual((line.count("MISSING "), whole), (1, False), line)
        self.assertIn("; MISSING box: ", line)

    def test_a_run_that_is_not_over_has_no_status(self) -> None:
        for code in (None, "", "\n", "1", "0 of 3\n", "-1\n"):  # its log's last line is no source
            with self.subTest(exit=code):
                line, whole = self.project(exit=code)
                self.assertIn("; MISSING exit status: no `exit` with a status, ", line)
                self.assertNotIn("; exit ", line)
                self.assertFalse(whole)

    def test_a_directory_that_lacks_one_of_its_files_or_is_another_kind_is_not_read_as_one(self) -> None:
        for name in ("cmd", "head", "dirty"):
            with self.subTest(without=name):
                line, whole = self.project(**{name: None})
                self.assertTrue(line.startswith(f"NOT READ {self.dir}: "), line)
                self.assertIn("give the run directory of the batch that ran it", line)
                self.assertFalse(whole)
        self.assertTrue(self.project(held="another kind\n")[0].startswith("NOT READ "))
        self.assertTrue(self.project(held=None, cpid="1\n")[0].startswith(MISSING), "a bg-run.sh directory stays one")


class Carry(treestate.Fixture):
    """The real command in a repository with no suite map or remote."""

    def report(self, *args: str) -> subprocess.CompletedProcess[str]:
        script = os.path.join(treestate.CHECKOUT, "ship-pr", "scripts", "pr-review.sh")
        inside = Path(self.wt, "subdir")
        inside.mkdir(exist_ok=True)
        return subprocess.run([script, "run-evidence", "--carry", *args], cwd=inside, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=30)

    def test_rebased_heads_and_bases_have_different_path_lists(self) -> None:
        self.git("switch", "-qc", "tested")
        Path(self.wt, "topic").write_text("topic")
        self.git("add", "topic")
        ran = self.commit("topic")
        self.git("switch", "-qc", "upstream", self.sha)
        Path(self.wt, "upstream").write_text("upstream")
        self.git("add", "upstream")
        base = self.commit("base moved")
        self.git("switch", "-qc", "current")
        self.git("mv", "a file", "new\nname")
        now = self.commit("rename")
        self.git("config", "diff.relative", "true")
        done = self.report("tested", "HEAD", "--base", "refs/heads/upstream")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            f"- Tested head {ran}, current head {now}. `git diff --name-only --no-renames` path list: "
            "`'a file'`, `$'new\\nname'`, `topic`, `upstream`",
            f"- Old base {self.sha}, new base {base} (merge bases with `refs/heads/upstream` at {base}). "
            "`git diff --name-only --no-renames` path list: `upstream`",
        ])

    def test_same_tree_and_same_base_still_give_both_lists(self) -> None:
        self.git("update-ref", "refs/remotes/origin/main", self.sha)
        self.git("commit", "--allow-empty", "-qm", "same tree")
        now = self.git("rev-parse", "HEAD")
        self.git("tag", "origin/main", now)
        done = self.report(self.sha[:12], now)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"Tested head {self.sha}, current head {now}", done.stdout)
        self.assertIn(f"Old base {self.sha}, new base {self.sha}", done.stdout)
        self.assertEqual(done.stdout.count("path list: (empty)"), 2)

    def test_ambiguous_name_even_with_warnings_disabled(self) -> None:
        self.git("config", "core.warnAmbiguousRefs", "false")
        self.git("branch", "same")
        self.git("tag", "same")
        done = self.report("same", "HEAD", "--base", "HEAD")
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertIn("MISSING tested head", done.stderr)

    def test_refusal_includes_only_the_first_git_diagnostic(self) -> None:
        for rc, reason in ((127, "git: command not found"), (0, "warning: unreadable config")):
            result = proc.Completed(rc, SHA if not rc else "", reason + "\nsecond line\n")
            with self.subTest(rc=rc), unittest.mock.patch.object(proc, "run_tool", return_value=result), self.assertRaises(cli.Exit) as caught:
                runevidence.carry("tested", "HEAD", "main")
            self.assertEqual(caught.exception.rc, 1)
            self.assertIn(reason, caught.exception.message)
            self.assertNotIn("second line", caught.exception.message)

    def test_shallow_even_when_git_finds_a_merge_base(self) -> None:
        Path(self.wt, ".git", "shallow").write_text(self.sha + "\n")
        done = self.report("HEAD", "HEAD", "--base", "HEAD")
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertIn("MISSING merge bases", done.stderr)

    def test_git_bash_converts_only_directories(self) -> None:
        script = os.path.join(treestate.CHECKOUT, "ship-pr", "scripts", "pr-review.sh")
        code = """SHIP_PR_TEST_SOURCE_ONLY=1 source "$1"
py_native_path() { printf 'native-%s\\n' "$1"; }
py_native_args run-evidence --carry earlier HEAD --base origin/main
printf '%s\\n' "${PY_ARGS[@]}"
py_native_args run-evidence /tmp/run
printf '%s\\n' "${PY_ARGS[@]}"
"""
        done = subprocess.run(["bash", "-c", code, "bash", script], cwd=self.wt, capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.splitlines(), ["run-evidence", "--carry", "earlier", "HEAD", "--base", "origin/main",
                                                   "run-evidence", "native-/tmp/run"])

    def test_missing_revision_or_unrelated_history_gives_no_record(self) -> None:
        other = self.git("commit-tree", "HEAD^{tree}", "-m", "unrelated")
        for tested, current, base, fact in (("absent", "HEAD", "HEAD", "tested head"),
                                            ("HEAD", SHA, "HEAD", "current head"),
                                            ("HEAD", "HEAD", "absent", "base branch tip"),
                                            ("HEAD", other, "HEAD", "merge base")):
            with self.subTest(fact=fact):
                done = self.report(tested, current, "--base", base)
                self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
                self.assertIn("MISSING " + fact, done.stderr)


class Closed(Directory):
    def command(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = runevidence.run(GhSession(load_config({})), list(args))
        return rc, out.getvalue()

    def test_every_other_run_lacks_all_but_its_status(self) -> None:
        check = f"{MergedTree.LINE}run directory {self.dir}\n"
        for what, log in (("a slot batch or a leg", BATCH), ("a check, then a batch", check + BATCH), ("no output", ""),
                          ("a check whose line is not the last", check + "more\n")):
            with self.subTest(what=what):
                line, whole = self.of(log, "4")
                self.assertTrue(line.startswith(MISSING), line)
                self.assertTrue(line.endswith(f"; exit 4; run directory `{self.dir}`"), line)
                self.assertNotIn(SHA, line)
                self.assertFalse(whole)
        os.remove(os.path.join(self.dir, "rc"))
        self.assertIn("; MISSING exit status: no readable rc: ", runevidence.evidence(self.dir)[0])

    def test_a_path_that_is_no_run_directory_is_not_read(self) -> None:
        self.of("x\n")
        for path in (os.path.join(self.dir, "log"), os.path.join(self.dir, "absent")):
            line, whole = runevidence.evidence(path)
            self.assertTrue(line.startswith(f"NOT READ {path}: no bg-run.sh run directory"), line)
            self.assertFalse(whole)

    def test_a_directory_marked_held_is_never_read_as_a_bg_runs(self) -> None:
        self.assertTrue(self.of(f"{MergedTree.LINE}run directory {self.dir}\n", "1")[1])
        Path(self.dir, "held").write_text("execution hold\n")
        line, whole = runevidence.evidence(self.dir)
        self.assertTrue(line.startswith("MISSING command: ") and SHA not in line, line)
        self.assertFalse(whole)
        Path(self.dir, "held").write_text("another kind\n")
        self.assertTrue(runevidence.evidence(self.dir)[0].startswith(f"NOT READ {self.dir}: "))

    def test_a_parent_after_a_symlink_is_the_links_own(self) -> None:
        real, scratch = os.path.join(self.dir, "other", "task"), os.path.join(self.dir, "scratch")
        os.makedirs(real)
        for parent, rc in ((os.path.join(self.dir, "other"), "3"), (scratch, "4")):
            record(os.path.join(parent, "runs"), "", rc)
        os.symlink(real, os.path.join(scratch, "link"))
        given = os.path.join(scratch, "link", "..", "runs")
        line, _ = runevidence.evidence(given)
        self.assertTrue(line.endswith(f"; exit 3; run directory `{given}`"), line)

    def test_it_loads_where_python_has_no_fcntl(self) -> None:
        """Git Bash's native Python: ``merge-build`` imports this module there (#2275's first review)."""
        code = "import sys; sys.modules['fcntl'] = None; import ludics.prreview.mergedry, ludics.prreview.checks, ludics.prreview.runevidence"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                              env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])})
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_status_says_whether_every_line_is_whole(self) -> None:
        self.of(f"{MergedTree.LINE}run directory {self.dir}\n", "1")
        rc, said = self.command(self.dir)
        self.assertEqual((rc, said[:14]), (0, "- merge-build "))
        rc, said = self.command(os.path.join(self.dir, "absent"), self.dir)
        self.assertEqual((rc, said.count("\n- "), said[:11]), (1, 1, "- NOT READ "))

    def test_it_takes_directories_or_a_separate_carry_comparison(self) -> None:
        for args in ((), ("--all", self.dir), ("",), ("--carry", "HEAD"), ("--carry", "HEAD", "HEAD", "--base"),
                     ("--carry", "HEAD", "--all"), (self.dir, "--carry", "HEAD", "HEAD")):
            with self.subTest(args=args), self.assertRaises(cli.Exit) as caught:
                self.command(*args)
            self.assertEqual(caught.exception.rc, 2)


if __name__ == "__main__":
    unittest.main()

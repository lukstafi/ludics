"""ludics.fleetworker.holdrecord: THE RUN RECORD of ``execution hold --record`` (#870) -- the claim's
refusals, the launch facts, the published exit, and ``run_command``'s status for each outcome."""

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from ludics import cli
from ludics.fleetworker import group, slot
from ludics.fleetworker.holdrecord import RunRecord

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory(prefix="holdrecord-")
        self.addCleanup(holder.cleanup)
        self.tmp = os.path.realpath(holder.name)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)

    def checkout(self) -> str:
        repo = os.path.join(self.tmp, "repo")
        env = {**os.environ, **GIT_ENV}
        subprocess.run(["git", "init", "-q", repo], check=True, env=env)
        subprocess.run(["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "init"], check=True, env=env)
        return repo

    def head(self, repo: str) -> str:
        return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True).stdout.strip()

    def read(self, record: str, name: str) -> str:
        with open(os.path.join(record, name), encoding="utf-8") as handle:
            return handle.read()


class Claim(Scratch):
    def refused(self, directory: str) -> str:
        with self.assertRaises(cli.Exit) as raised:
            RunRecord.claim(directory, "EXECUTION HOLD box")
        self.assertEqual(raised.exception.rc, 2)
        self.assertTrue(raised.exception.message.endswith("; nothing started"), raised.exception.message)
        return raised.exception.message

    def test_a_fresh_or_empty_absolute_directory_is_claimed_with_its_kind_and_pid(self) -> None:
        os.chdir(self.tmp)
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        for directory in (os.path.join(self.tmp, "fresh"), empty):
            RunRecord.claim(directory, "EXECUTION HOLD box")
            self.assertEqual(sorted(os.listdir(directory)), ["held", "pid", "request"])
            self.assertEqual(self.read(directory, "request"), "-\n")  # a bare hold's binding
            self.assertEqual(self.read(directory, "held"), "execution hold\n")
            self.assertEqual(self.read(directory, "pid"), f"{os.getpid()}\n")
        named = os.path.join(self.tmp, "named")
        RunRecord.claim(named, "EXECUTION HOLD box", "m-1")
        self.assertEqual(self.read(named, "request"), "m-1\n")

    def test_the_claim_refuses_what_could_hold_another_record_or_read_as_dirty(self) -> None:
        repo = self.checkout()
        os.chdir(repo)
        self.assertIn("must be absolute", self.refused("runs/r"))
        used = os.path.join(self.tmp, "used")
        RunRecord.claim(used, "EXECUTION HOLD box")
        self.assertIn("the directory is not empty", self.refused(used))
        afile = os.path.join(self.tmp, "afile")
        open(afile, "w").close()
        self.assertIn("it exists and is not a directory", self.refused(afile))
        self.assertIn("cannot make it", self.refused(os.path.join(self.tmp, "no", "parent")))
        inside = os.path.join(repo, "runs-r")
        self.assertIn("inside the work tree", self.refused(inside))
        self.assertFalse(os.path.exists(inside), "a refused claim left the directory it made")
        # A directory the checkout ignores reads as no path at launch: claimed.
        with open(os.path.join(repo, ".git", "info", "exclude"), "a", encoding="utf-8") as handle:
            handle.write("ignored-runs/\n")
        os.mkdir(os.path.join(repo, "ignored-runs"))
        RunRecord.claim(os.path.join(repo, "ignored-runs", "r"), "EXECUTION HOLD box")


class Launch(Scratch):
    def test_in_a_clean_checkout_the_record_names_its_head_and_an_empty_dirty(self) -> None:
        repo = self.checkout()
        os.chdir(repo)
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        os.close(record.launch(["bench", "--size", "a b"]))
        self.assertEqual(self.read(record.directory, "head"), self.head(repo) + "\n")
        self.assertEqual(self.read(record.directory, "dirty"), "")
        self.assertEqual(self.read(record.directory, "wt"), repo + "\n")
        self.assertEqual(self.read(record.directory, "cmd"), "bench --size 'a b'\n")
        self.assertEqual(self.read(record.directory, "log"), "")
        self.assertNotIn("exit", os.listdir(record.directory))

    def test_uncommitted_paths_are_listed_and_a_subdirectory_names_the_top(self) -> None:
        repo = self.checkout()
        os.mkdir(os.path.join(repo, "sub"))
        open(os.path.join(repo, "sub", "new.ml"), "w").close()
        os.chdir(os.path.join(repo, "sub"))
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        os.close(record.launch(["true"]))
        self.assertEqual(self.read(record.directory, "dirty"), "?? sub/\n")
        self.assertEqual(self.read(record.directory, "wt"), repo + "\n")

    def test_outside_a_checkout_there_is_no_head_or_dirty(self) -> None:
        plain = os.path.join(self.tmp, "plain")
        os.mkdir(plain)
        os.chdir(plain)
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": self.tmp}):
            record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
            os.close(record.launch(["true"]))
        self.assertEqual(sorted(os.listdir(record.directory)), ["cmd", "held", "log", "pid", "request", "wt"])
        self.assertEqual(self.read(record.directory, "wt"), plain + "\n")

    def launch_with_status_failing(self, failures: int) -> tuple[RunRecord, int, str]:
        """Launch in a clean checkout whose first ``failures`` `git status` reads fail."""
        repo = self.checkout()
        os.chdir(repo)
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        real = subprocess.run
        left = [failures]

        def failing_status(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if argv[:2] == ["git", "status"] and left[0] > 0:
                left[0] -= 1
                return subprocess.CompletedProcess(argv, 128, "", "fatal: index locked")
            return real(argv, **kwargs)  # type: ignore[call-overload]

        err = io.StringIO()
        with mock.patch("ludics.fleetworker.holdrecord.subprocess.run", side_effect=failing_status) as ran, \
                contextlib.redirect_stderr(err):
            os.close(record.launch(["true"]))
        return record, sum(call.args[0][:2] == ["git", "status"] for call in ran.call_args_list), err.getvalue()

    def test_a_failed_launch_source_read_is_retried(self) -> None:
        record, reads, said = self.launch_with_status_failing(1)
        self.assertEqual(reads, 2)
        self.assertEqual(self.read(record.directory, "dirty"), "")
        self.assertIn("head", os.listdir(record.directory))
        self.assertNotIn("no launch source recorded", said)

    def test_an_unreadable_launch_source_records_neither_and_says_so(self) -> None:
        record, reads, said = self.launch_with_status_failing(3)
        self.assertEqual(reads, 3)
        self.assertNotIn("head", os.listdir(record.directory))
        self.assertNotIn("dirty", os.listdir(record.directory))
        self.assertIn("no launch source recorded", said)

    @unittest.skipIf(os.geteuid() == 0, "root opens every directory")
    def test_a_status_git_warned_in_is_no_launch_source(self) -> None:
        """#2104: git exits 0 and lists no path of a directory it cannot open."""
        repo = self.checkout()
        shut = os.path.join(repo, "shut")
        os.mkdir(shut)
        open(os.path.join(shut, "new"), "w", encoding="utf-8").close()
        os.chmod(shut, 0)
        self.addCleanup(os.chmod, shut, 0o700)
        os.chdir(repo)
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            os.close(record.launch(["true"]))
        self.assertFalse({"head", "dirty"} & set(os.listdir(record.directory)))
        self.assertRegex(err.getvalue(), "no launch source recorded .*: warning: .*shut")

    def test_an_unwritable_record_refuses_before_the_command_starts(self) -> None:
        os.chdir(self.tmp)
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        with mock.patch("builtins.open", side_effect=OSError("disk full")), self.assertRaises(cli.Exit) as raised:
            record.launch(["true"])
        self.assertEqual(raised.exception.rc, 1)
        self.assertIn("cannot write the run record", raised.exception.message)


class Ended(Scratch):
    """``run_command`` publishes how the command ended, then its status LAST: its own, 124 at its
    --deadline, 128+N for a signal; it asks the group to be reaped, publishes nothing while a
    member still runs, and a command that cannot be started publishes nothing."""

    def run_under(self, outcome: group.Outcome, running: bool = False) -> tuple[str, str, int]:
        os.chdir(self.tmp)
        directory = os.path.join(self.tmp, f"r-{type(outcome).__name__}-{len(os.listdir(self.tmp))}")
        record = RunRecord.claim(directory, "EXECUTION HOLD box")
        seen: dict[str, object] = {}

        def run(*args: object, **kwargs: object) -> group.Outcome:
            seen.update(kwargs)
            self.assertNotIn("exit", os.listdir(directory), "the exit was published before the command ended")
            started = kwargs["started"]
            assert callable(started)
            started(4242)
            return outcome

        err = io.StringIO()
        with mock.patch.object(slot.group, "run", side_effect=run), mock.patch.object(slot.group, "die_of",
                                                                                    side_effect=cli.Exit(99)), \
                mock.patch("ludics.fleetworker.holdrecord.group_running", return_value=running) as probed, \
                self.assertRaises(cli.Exit) as raised, contextlib.redirect_stderr(err):
            slot.run_command(slot.HOLD_PREFIX, "box", ["true"], None, "", None, record=record)
        self.assertIsInstance(seen.get("output"), int)
        self.assertEqual(seen.get("reap"), "--record")
        probed.assert_called_with(4242)
        if running:
            self.assertIn("still runs after it was ended", err.getvalue())
            self.assertNotIn("exit", os.listdir(directory))
            return "", "", raised.exception.rc
        return self.read(directory, "outcome"), self.read(directory, "exit"), raised.exception.rc

    def test_each_outcome_publishes_how_it_ended_and_its_status(self) -> None:
        self.assertEqual(self.run_under(group.Exited(0)), ("exited\n", "0\n", 0))
        self.assertEqual(self.run_under(group.Exited(124)), ("exited\n", "124\n", 124))
        self.assertEqual(self.run_under(group.Expired()), ("deadline\n", "124\n", 124))
        self.assertEqual(self.run_under(group.Exited(143)), ("exited\n", "143\n", 143))
        self.assertEqual(self.run_under(group.Killed(9)), ("signal KILL\n", "137\n", 99))
        self.assertEqual(self.run_under(group.Interrupted(15)), ("interrupted TERM\n", "143\n", 99))
        self.assertEqual(self.run_under(group.Interrupted(14)), ("interrupted ALRM\n", "142\n", 99))
        # A signal Python's enum names none of (Linux's intermediate real-time ones) by its number.
        self.assertEqual(self.run_under(group.Killed(35)), ("signal 35\n", "163\n", 99))

    def test_a_group_still_running_publishes_no_exit(self) -> None:
        with mock.patch("ludics.fleetworker.holdrecord.SETTLE", 0.2):
            self.assertEqual(self.run_under(group.Exited(0), running=True), ("", "", 0))

    def test_a_group_that_finishes_exiting_within_the_settle_publishes(self) -> None:
        os.chdir(self.tmp)
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        with mock.patch("ludics.fleetworker.holdrecord.group_running", side_effect=[True, True, False, False]):
            record.ended(4242, 0, "exited")
        self.assertEqual(self.read(record.directory, "exit"), "0\n")

    def test_the_group_probe_skips_zombies_and_counts_what_it_cannot_list(self) -> None:
        from ludics.fleetworker import holdrecord

        with mock.patch.object(holdrecord.os, "killpg", side_effect=ProcessLookupError):
            self.assertFalse(holdrecord.group_running(77))
        for out, rc, want in ((" 77 Z\n 78 S\n", 0, False), (" 77 Z\n 77 S+\n", 0, True), ("", 1, True)):
            with self.subTest(out=out), mock.patch.object(holdrecord.os, "killpg", return_value=None), \
                    mock.patch.object(holdrecord.subprocess, "run",
                                      return_value=subprocess.CompletedProcess(["ps"], rc, out, "")):
                self.assertIs(holdrecord.group_running(77), want)
        # EPERM: a member it may not signal, which a successful listing may omit (hidepid), is
        # never proof the group is gone -- the listing is not even asked.
        with mock.patch.object(holdrecord.os, "killpg", side_effect=PermissionError), \
                mock.patch.object(holdrecord.subprocess, "run",
                                  return_value=subprocess.CompletedProcess(["ps"], 0, " 78 S\n 79 R\n", "")) as listed:
            self.assertTrue(holdrecord.group_running(77))
        listed.assert_not_called()

    def test_a_command_that_cannot_start_publishes_no_exit(self) -> None:
        os.chdir(self.tmp)
        record = RunRecord.claim(os.path.join(self.tmp, "r"), "EXECUTION HOLD box")
        with mock.patch.object(slot.group, "run", side_effect=OSError("bad interpreter")), \
                self.assertRaises(cli.Exit), contextlib.redirect_stderr(io.StringIO()), \
                contextlib.redirect_stdout(io.StringIO()):
            slot.run_command(slot.HOLD_PREFIX, "box", ["true"], None, "", None, record=record)
        self.assertNotIn("exit", os.listdir(record.directory))


class CmdHold(Scratch):
    def test_record_is_claimed_past_every_refusal_and_handed_to_the_hold(self) -> None:
        from ludics.fleetworker.config import load_config

        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        os.chdir(self.tmp)
        directory = os.path.join(self.tmp, "r")
        with mock.patch.object(slot, "hold") as hold:
            slot.cmd_hold(cfg, ["--record", directory, "--", "true"])
        record = hold.call_args.kwargs["record"]
        self.assertIsInstance(record, RunRecord)
        self.assertEqual(record.directory, directory)
        with self.assertRaises(cli.Exit) as raised:
            slot.cmd_hold(cfg, ["--request", "m", "--worktree", "/w", "--rev", "main", "--record", directory + "2",
                                "--", "true"])
        self.assertIn("--record does not go with --worktree", raised.exception.message)
        self.assertFalse(os.path.exists(directory + "2"))

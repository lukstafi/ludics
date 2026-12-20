"""Which evidence can supply a lease. test-fleet-worker.sh exercises real pushes and fetches."""

import contextlib
import io
import subprocess
import tempfile
import unittest

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker.lastpushed import cmd_last_pushed


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True, text=True
    ).stdout


class LastPushed(unittest.TestCase):
    def refuses(self, rc: int, *args: str) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(cli.Exit) as caught:
            cmd_last_pushed(list(args))
        self.assertEqual(caught.exception.rc, rc)
        self.assertEqual(out.getvalue(), "")

    def test_requires_one_literal_branch(self) -> None:
        for args in ([], ["a", "b"], ["HEAD"], ["topic@{1}"], ["--all"]):
            with self.subTest(args=args):
                self.refuses(2, *args)

    def test_latest_push_is_one_complete_line_after_a_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as repo, contextlib.chdir(repo):
            git("init", "-q")
            ref = "refs/remotes/origin/topic"
            for subject in ("first", "second"):
                git("commit", "--allow-empty", "-qm", subject)
                git("update-ref", "-m", "update by push", ref, "HEAD")
            expected = git("rev-parse", "HEAD")
            git("commit", "--allow-empty", "-qm", "other")
            git("update-ref", "-m", "fetch origin: fast-forward", ref, "HEAD")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cmd_last_pushed(["topic"]), 0)
            self.assertEqual(out.getvalue(), expected)

    def test_neither_a_fetch_nor_a_commit_subject_is_a_push(self) -> None:
        with tempfile.TemporaryDirectory() as repo, contextlib.chdir(repo):
            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "update by push")
            git("update-ref", "-m", "fetch origin update by push: fast-forward", "refs/remotes/origin/topic", "HEAD")
            self.refuses(1, "topic")

    def test_missing_tracking_log_cannot_fall_back_to_a_local_branch(self) -> None:
        with tempfile.TemporaryDirectory() as repo, contextlib.chdir(repo):
            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "local")
            git("update-ref", "-m", "update by push", "refs/heads/refs/remotes/origin/topic", "HEAD")
            self.refuses(1, "topic")

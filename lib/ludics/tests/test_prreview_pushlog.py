"""prreview/pushlog.py: when a head was pushed, or why that does not read; and clock.py's stamps."""

import contextlib
import io
import unittest
from collections.abc import Sequence

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import proc
from ludics.prreview.clock import event_age, is_stamp
from ludics.prreview.core import GhFailed, GhSession, GhUnanswered, load_config
from ludics.prreview.pushlog import Push, Stand, read_push, read_stand

HEAD = "a" * 40


class ReadPush(unittest.TestCase):
    def read(self, out: str = "", err: str = "", repo: str = "o/r", branch: str = "topic") -> tuple[Push, list[str]]:
        asked: list[str] = []

        def gh(name: str, args: Sequence[str]) -> proc.Completed:
            asked.append(args[1])
            return proc.Completed(1 if err else 0, out, err)

        session = GhSession(load_config({"SHIP_PR_REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1"}), run=gh, sleep=lambda _s: None)
        with contextlib.redirect_stderr(io.StringIO()):
            return read_push(session, repo, branch, HEAD), asked

    def test_the_newest_update_dates_the_head_it_left_the_branch_at(self) -> None:
        push, asked = self.read(f"{HEAD}\t2026-09-01T00:00:00.75Z\n", branch="a#b/c")
        self.assertEqual(push, Push(at="2026-09-01T00:00:00Z"))
        self.assertEqual(asked, ["repos/o/r/activity?ref=refs/heads/a%23b/c&per_page=1"])

    def test_anything_else_has_no_time_and_says_why(self) -> None:
        for out, why in (
            ("-\t-\n", "o/r's activity log has no update of the branch"),
            (f"{'0' * 40}\t2026-09-01T00:00:00Z\n", "left it at 0000000, not this head"),
            (f"{HEAD}\t-\n", "gives it no readable time"),
            (f"{HEAD}\t2026-13-01T00:00:00Z\n", "gives it no readable time"),
            (f"{HEAD}\tyesterday\n", "gives it no readable time"),
        ):
            with self.subTest(out):
                push, _ = self.read(out)
                self.assertEqual((push.at, push.failed), ("", None))
                self.assertIn(why, push.why)

    def test_a_failed_read_keeps_how_it_failed(self) -> None:
        for err, failed in (("gh: Not Found (HTTP 404)\n", GhFailed), ("gh: HTTP 503\n", GhUnanswered)):
            with self.subTest(err):
                push, _ = self.read(err=err)
                self.assertEqual((push.at, push.why), ("", err.strip()))
                self.assertIsInstance(push.failed, failed)

    def test_a_pr_that_names_no_head_branch_is_not_asked_about(self) -> None:
        for repo, branch in (("", "topic"), ("o/r", "")):
            push, asked = self.read(repo=repo, branch=branch)
            self.assertEqual((push.at, asked), ("", []))
            self.assertIn("names no head repository and branch", push.why)


class ReadStand(unittest.TestCase):
    """ludics#2341: a head pushed and then replaced is an older update's; the newest update's is not."""

    def read(self, out: str = "", err: str = "", repo: str = "o/r", branch: str = "a#b/c") -> tuple[Stand, list[str]]:
        asked: list[str] = []

        def gh(name: str, args: Sequence[str]) -> proc.Completed:
            asked.append(args[1])
            return proc.Completed(1 if err else 0, out, err)

        session = GhSession(load_config({"SHIP_PR_REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1"}), run=gh, sleep=lambda _s: None)
        with contextlib.redirect_stderr(io.StringIO()):
            return read_stand(session, repo, branch, HEAD), asked

    def test_the_newest_update_wins_and_an_older_one_is_replaced(self) -> None:
        other = "b" * 40
        for out, want in (
            (f"{HEAD}\n", Stand("tip")),
            (f"{HEAD} {other} {HEAD}\n", Stand("tip")),
            (f"{other} {HEAD}\n", Stand("replaced", newest=other)),
            (f"{'0' * 40} {HEAD}\n", Stand("replaced", newest="0" * 40)),
            (f"{other} -\n", Stand("unlisted")),
            ("\n", Stand("unlisted")),
        ):
            with self.subTest(out):
                stand, asked = self.read(out)
                self.assertEqual(stand, want)
                self.assertEqual(asked, ["repos/o/r/activity?ref=refs/heads/a%23b/c&per_page=100"], "one read")

    def test_a_log_that_does_not_answer_is_unread_and_says_why(self) -> None:
        for err, failed in (("gh: Not Found (HTTP 404)\n", GhFailed), ("gh: HTTP 503\n", GhUnanswered)):
            stand, _ = self.read(err=err)
            self.assertEqual((stand.kind, stand.why), ("unread", err.strip()))
            self.assertIsInstance(stand.failed, failed)
        for repo, branch in (("", "topic"), ("o/r", "")):
            stand, asked = self.read(repo=repo, branch=branch)
            self.assertEqual((stand.kind, stand.failed, asked), ("unread", None, []))
            self.assertIn("names no head repository and branch", stand.why)


class Stamps(unittest.TestCase):
    def test_a_stamp_has_the_shape_and_the_value_of_a_time(self) -> None:
        for text, want in (("2026-09-01T00:00:00Z", True), ("2026-09-01T00:00:00.5Z", True),
                           ("2026-09-01T25:00:00Z", False), ("2026-02-31T00:00:00Z", False),
                           ("0000-01-01T00:00:00Z", False), ("2026-09-01 00:00:00", False), ("", False)):
            self.assertEqual(is_stamp(text), want, text)

    def test_an_event_ahead_of_the_clock_just_happened(self) -> None:
        # 2026-01-01T00:00:00Z
        for now, want in ((1767225600 + 90, 90), (1767225600 - 90, 0)):
            self.assertEqual(event_age("2026-01-01T00:00:00.5Z", now), want)
        self.assertIsNone(event_age("", 0))


if __name__ == "__main__":
    unittest.main()

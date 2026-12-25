"""``pr-review.sh watch`` and ``retry run watch``: the pieces whose answers are jq's or bash's, and the
production path end to end (``scripts/py -m ludics.prreview`` and pr-review.sh's ``main``, which
execs it) with a fake gh BINARY (tests/fake.py) that answers by endpoint.

The fixture suites (ship-pr/scripts/test-pr-review-watch.sh and the watch cases of
test-pr-review-status.sh) pin the command's behaviour through the shell bridge; these pin the
rules a port gets wrong silently -- jq's ordering and ``max_by`` ties, the regex dialect, the
fold of duplicated threads -- and the binary path, where no shell function exists.
"""

import contextlib
import io
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from ludics import proc
from ludics.prreview.core import GhSession, Json, load_config
from ludics.prreview.watch import (
    Watch,
    WatchConfig,
    _cut_f12,  # pyright: ignore[reportPrivateUsage]
    item_about_head,
    load_watch_config,
    tmp_sweep_stale,
)
from ludics.prreview.clock import FileClock, FuncClock, age_of, fmt_age, freshest_age
from ludics.prreview.jqsem import (
    JqError,
    cmp,
    fromdateiso8601,
    jmax,
    jstr,
    max_by,
    onig,
    sort_by,
)
from ludics.prreview.feeds import Ctx, Head
from ludics.prreview.poll import (
    CODEX_ABOUT_OPEN,
    fold_codex_about,
    fold_inline,
    item_line,
    item_side,
    item_was,
    poll,
    short,
)
from ludics.prreview.checkruns import conclusion_class
from ludics.prreview.state import State
from ludics.tests.fake import Answer, FakeTool, When

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
PY = os.path.join(ROOT, "scripts", "py")
PR_REVIEW = os.path.join(ROOT, "ship-pr", "scripts", "pr-review.sh")
PUSH_LOG = "repos/o/r/activity?ref=refs/heads/topic&per_page=1"


class JqSemantics(unittest.TestCase):
    def test_the_order_is_jqs_across_types(self) -> None:
        values: list[Json] = [{"a": 1}, [1], "a", 2, True, False, None]
        self.assertEqual(sort_by(values, lambda v: v), [None, False, True, 2, "a", [1], {"a": 1}])
        self.assertGreater(cmp("2", 10), 0, "a string sorts above any number")

    def test_max_by_keeps_the_last_of_equal_maxima(self) -> None:
        rows: list[Json] = [{"a": 1, "i": 1}, {"a": 1, "i": 2}, {"a": 0, "i": 3}]
        self.assertEqual(max_by(rows, lambda r: r["a"] if isinstance(r, dict) else None), {"a": 1, "i": 2})
        self.assertIsNone(jmax([]))

    def test_interpolation_prints_like_jq(self) -> None:
        values: list[Json] = [None, True, 7, 1.5, "x", [1, "a"]]
        self.assertEqual([jstr(v) for v in values],
                         ["null", "true", "7", "1.5", "x", '[1,"a"]'])

    def test_the_regex_dialect(self) -> None:
        self.assertIsNotNone(onig("x\\z").search("ax"))
        self.assertIsNone(onig("x\\z").search("x\n"), "\\z is the very end")
        self.assertIsNotNone(onig("x$").search("x\n"), "$ is the end or before a final newline")
        self.assertIsNotNone(onig("[[:space:]]").search(" "), "White_Space includes NBSP")
        self.assertIsNone(onig("[[:space:]]").search("\x1c"), "but not the information separators")
        m = onig("ref (?<s>[0-9a-f]+)").search("ref 1e14b13")
        self.assertEqual(m.group("s") if m else None, "1e14b13")

    def test_fromdateiso8601_is_strptime_and_timegm(self) -> None:
        self.assertEqual(fromdateiso8601("2026-09-04T22:47:25Z"), 1788562045)
        with self.assertRaises(JqError):
            fromdateiso8601("2026-09-04T22:47:25.387018Z")
        self.assertEqual(fromdateiso8601("2026-02-30T22:47:25Z"), 1772491645, "Feb 30 is Mar 2")


class Clock(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.path = tempfile.mkstemp(prefix="ludics-clock.")
        os.close(fd)
        with open(self.path, "w") as f:
            f.write("1788562045\n")
        self.clock = FileClock(self.path)

    def tearDown(self) -> None:
        os.remove(self.path)

    def test_a_sleep_advances_the_file_instead_of_waiting(self) -> None:
        self.clock.sleep(1200)
        self.assertEqual(self.clock.now(), 1788562045 + 1200)

    def test_an_age_is_none_rather_than_zero_when_there_is_nothing_to_measure(self) -> None:
        self.assertEqual(age_of("2026-09-04T22:46:25Z", self.clock.time()), 60)
        self.assertIsNone(age_of("2026-09-04T22:48:25Z", self.clock.time()), "the future has no age")
        self.assertIsNone(age_of("", self.clock.time()))
        self.assertIsNone(age_of("garbage", self.clock.time()))
        self.assertEqual(freshest_age("2099-01-01T00:00:00Z", "", "2026-09-04T22:37:25Z", now=self.clock.time()), 600,
                         "each clock is validated on its own before the freshest wins")
        self.assertEqual((fmt_age(None), fmt_age(59), fmt_age(1203)), ("an unknown time", "59s", "20m"))


def _row(id_: int, **extra: Json) -> dict[str, Json]:
    row: dict[str, Json] = {"id": id_, "path": "a.sh", "line": 3, "original_line": 3, "body": "a finding",
                            "original_commit_id": "abc", "commit_id": "abc", "user": {"login": "r[bot]"}}
    row.update(extra)
    return row


class PollRendering(unittest.TestCase):
    def test_threads_at_one_anchor_fold_whatever_their_text(self) -> None:
        entries = fold_inline([_row(900), _row(901, body="another", node_id="X", url="u"), _row(902, line=9)])
        self.assertEqual([e.thread_ids for e in entries], [[900, 901], [902]])
        self.assertEqual(entries[0].thread_bodies, [(900, "a finding"), (901, "another")])

    def test_a_field_nobody_enumerated_keeps_two_threads_apart(self) -> None:
        entries = fold_inline([_row(900, side="LEFT"), _row(901, side="RIGHT")])
        self.assertEqual(len(entries), 2)

    def test_the_anchor_renders_what_the_row_carries(self) -> None:
        self.assertEqual(item_line({"position": 12}), "@12")
        self.assertEqual(item_line({"line": None}), "?")
        self.assertEqual(item_line({"line": 40, "start_line": 36}), "36-40")
        self.assertEqual(item_was({"line": 40, "start_line": 36, "original_line": 34, "original_start_line": 30}),
                         " was=30-34")
        self.assertEqual(item_side({"side": "RIGHT", "start_side": "LEFT"}), " start_side=LEFT")
        self.assertEqual((short(None), short(""), short("1234567890")), ("-", "-", "1234567"))

    def test_only_the_exact_about_block_at_the_end_folds(self) -> None:
        opener = "<details> <summary>ℹ️ About Codex in GitHub</summary>"
        body = f"P1: x\n\n{opener}\ntext\n</details>\n  "
        self.assertEqual(fold_codex_about(body), 'P1: x\n\n[Codex "About Codex in GitHub" boilerplate folded]')
        self.assertEqual(fold_codex_about(body + "more"), body + "more", "text after the block")
        self.assertEqual(fold_codex_about(body.replace("️", "")), body.replace("️", ""))


    def test_a_round_that_fails_mid_rendering_keeps_its_text_but_no_machine_lines(self) -> None:
        """The premise of the watch suite's quoted-watermark case: a rendering that fails after a
        body quoting a "watermark:" line leaves that line in the partial output, as jq's stream
        did, and only the status and the empty machine fields say the round is not one."""
        feeds: dict[str, Json] = {
            "pulls/7/comments": [_row(900, body="a finding\nwatermark: 9000,9000,9000")],
            "issues/7/comments": [],
            "pulls/7/reviews": [{"id": 800, "user": {"login": "r[bot]"}, "state": "COMMENTED",
                                 "commit_id": 12345, "body": "findings"}],
            "pulls/7/reviews/800/comments": [],
        }

        def run(_tool: str, args: Sequence[str]) -> proc.Completed:
            endpoint = args[-1].removeprefix("repos/o/r/").split("?")[0]
            return proc.Completed(0, json.dumps(feeds[endpoint]), "")

        session = GhSession(load_config({"REPO": "o/r"}), run=run, sleep=lambda _s: None)
        ctx = Ctx(session, "o/r", "r", FileClock(os.devnull), 600)
        result = poll(ctx, "7", "5,5,5")
        self.assertEqual(result.rc, 4, "a commit_id the commit column cannot slice")
        self.assertIn("\nwatermark: 9000,9000,9000\n", result.text)
        self.assertEqual((result.items, result.watermark), ("", ""))


class Pieces(unittest.TestCase):
    def test_an_item_is_about_the_head_by_prefix_either_way(self) -> None:
        self.assertTrue(item_about_head("2222222", "2222222bbbb"))
        self.assertTrue(item_about_head("-", "2222222bbbb"), "no stamp is no evidence")
        self.assertTrue(item_about_head("1111111", ""), "an unread head holds nothing back")
        self.assertFalse(item_about_head("1111111", "2222222bbbb"))

    def test_the_write_gates_take_no_head_for_another_with_its_seven_digits(self) -> None:
        from ludics.prreview import state

        failed, twin = "2222222" + "b" * 33, "2222222" + "c" * 33
        env = {"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1"}
        ctx = Ctx(GhSession(load_config(env)), "o/r", "r", FuncClock(time=lambda: 0.0, sleep=lambda _s: None), 600)
        watch = Watch(ctx, "7", "0,0,0", load_watch_config({}), round_gap=300, threshold="12")
        for now_head, refused in ((failed, False), (twin, True)):
            with mock.patch.object(watch, "write_gate", return_value=("open", now_head)):
                self.assertIs(watch.write_refusal(failed) is not None, refused, now_head)
                with mock.patch("ludics.prreview.watch.stall_nudge_read", return_value=state.NudgeClear(now_head)):
                    self.assertIs(watch.init_failure_gate(failed) is not None, refused, now_head)
        with mock.patch.object(watch, "write_gate", return_value=("open", "")):
            self.assertIsNotNone(watch.write_refusal(""), "an unread head is never the failed one")

    def test_a_failure_first_read_on_one_head_is_no_twin_s(self) -> None:
        """ludics#2033: a Failed row names seven digits, so the same row reads as the failure of a
        later head that shares them. A row the loop has not taken up is the head's it reads on."""
        from ludics.prreview.state import State

        failed, twin = "2222222" + "b" * 33, "2222222" + "c" * 33
        env = {"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1"}
        ctx = Ctx(GhSession(load_config(env)), "o/r", "r", FuncClock(time=lambda: 0.0, sleep=lambda _s: None), 600)
        watch = Watch(ctx, "7", "0,0,0", load_watch_config({}), round_gap=300, threshold="12")
        watch.failures["2222222|run|Failed at 1"] = failed
        for head, detail, refused in (
            (failed, "2222222|run|Failed at 1", False),
            (twin, "2222222|run|Failed at 1", True),
            (twin, "2222222|run|Failed at 2", False),
        ):
            with mock.patch.object(watch, "write_gate", return_value=("open", head)):
                gate = watch.failure_gate(State("failed", 0, "clean", detail, head))
                self.assertIs(gate is not None, refused, (head, detail))

    def test_a_failure_is_answered_by_a_request_at_or_after_it(self) -> None:
        from ludics.prreview.state import failure_answered

        def comment(login: str, at: Json, body: str = "@codex review") -> dict[str, Json]:
            return {"id": 700, "user": {"login": login}, "created_at": at, "body": body}

        failure = comment("r[bot]", "2026-09-21T14:12:20Z", "To use Codex here, create an environment for this repo.")
        for word, other, answered in (
            ("a request since", comment("me", "2026-09-21T14:12:21Z"), True),
            ("one in the same second, as the state reads it", comment("me", "2026-09-21T14:12:20Z"), True),
            ("one before it", comment("me", "2026-09-21T14:12:19Z"), False),
            ("the reviewer's own words", comment("r[bot]", "2026-09-21T14:12:21Z"), False),
            ("a comment that asks for nothing", comment("me", "2026-09-21T14:12:21Z", "noted"), False),
        ):
            self.assertIs(failure_answered([failure, other], failure, "r"), answered, word)
        for at in (None, "", "soon"):
            self.assertFalse(
                failure_answered([comment("me", "2026-09-21T14:12:21Z")], {**failure, "created_at": at}, "r"),
                "a failure whose time does not read is not answered",
            )

    def test_comment_about_other_head_boundary(self) -> None:
        from ludics.prreview.state import comment_about_other_head

        h1 = "1111111aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        h2 = "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        now = float(fromdateiso8601("2026-09-21T14:13:20Z"))
        head_at = "2026-09-21T14:12:20Z"
        pr_created = "2026-09-21T14:00:00Z"
        env_body = (
            "To use Codex here, [create an environment for this repo]"
            "(https://chatgpt.com/codex/cloud/settings/environments)."
        )
        git_other = (
            "Codex Review: Something went wrong. Try again later by commenting \"@codex review\".\n"
            f"Provided git ref {h1} does not exist"
        )
        git_current = (
            "Codex Review: Something went wrong. Try again later by commenting \"@codex review\".\n"
            f"Provided git ref {h2[:10]} does not exist"
        )
        git_noref = "Codex Review: Something went wrong. Try again later by commenting \"@codex review\"."
        receipt_body = (
            "<!-- codex-review-receipt:v1 -->\n\n"
            "Codex Review: Didn't find any major issues. Swish!\n\n"
            f"{CODEX_ABOUT_OPEN}\nboilerplate\n</details>\n"
        )

        def make_ctx(push_date: str | None, pushed: str = h2) -> tuple[Ctx, list[list[str]]]:
            calls: list[list[str]] = []

            def run(_tool: str, args: Sequence[str]) -> proc.Completed:
                calls.append(list(args))
                if push_date is None:
                    return proc.Completed(1, "", "gh: 500")
                return proc.Completed(0, f"{pushed}\t{push_date}\n", "")

            session = GhSession(load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1"}), run=run, sleep=lambda _s: None)
            return Ctx(session, "o/r", "r", FuncClock(time=lambda: now, sleep=lambda _s: None), 600), calls

        def comment(body: str, at: Json, login: str = "r[bot]") -> dict[str, Json]:
            return {"id": 700, "user": {"login": login}, "created_at": at, "body": body}

        head = Head(h2, "clean", pr_created, "", "topic", "o/r")
        ctx, calls = make_ctx(head_at)
        self.assertTrue(comment_about_other_head(ctx, comment(git_other, "2026-09-21T14:13:00Z"), head),
                        "Provided git ref naming another head beats a newer timestamp")
        self.assertEqual(calls, [], "ref mismatch needs no push lookup")
        self.assertFalse(comment_about_other_head(ctx, comment(git_current, "2026-09-21T14:05:00Z"), head),
                         "Provided git ref naming this head is never suppressed by an older timestamp")
        self.assertTrue(comment_about_other_head(ctx, comment(env_body, "2026-09-21T14:10:00Z"), head),
                        "env init failure predating head_at")
        self.assertFalse(comment_about_other_head(ctx, comment(env_body, head_at), head),
                         "same-second env init failure stays actionable (fail-closed tie)")
        self.assertFalse(comment_about_other_head(ctx, comment(env_body, "2026-09-21T14:12:20.500Z"), head),
                         "fractional second after head_at is NOT before floor")
        self.assertFalse(comment_about_other_head(ctx, comment(env_body, "2026-09-21T14:12:21Z"), head),
                         "env init failure after head_at belongs to this head")
        self.assertTrue(comment_about_other_head(ctx, comment(git_noref, "2026-09-21T14:10:00Z"), head),
                        "ref-less git init failure predating head_at")
        self.assertFalse(comment_about_other_head(ctx, comment(git_noref, head_at), head),
                         "same-second ref-less git init failure stays actionable (fail-closed tie)")
        self.assertFalse(comment_about_other_head(ctx, comment(git_noref, "2026-09-21T14:12:21Z"), head),
                         "ref-less git init failure after head_at stays actionable")
        self.assertTrue(comment_about_other_head(ctx, comment(receipt_body, "2026-09-21T14:12:19Z"), head),
                        "commit-less receipt strictly before head_at")
        self.assertFalse(comment_about_other_head(ctx, comment(receipt_body, head_at), head),
                         "commit-less receipt at head_at matches _receipt_binding and stays actionable")
        first_seen = fromdateiso8601("2026-09-21T14:10:00Z")
        self.assertFalse(comment_about_other_head(ctx, comment(receipt_body, "2026-09-21T14:11:00Z"), head,
                                                  first_seen=first_seen),
                         "first_seen caps a later push of the head so a post-observation receipt stays actionable")
        self.assertTrue(comment_about_other_head(ctx, comment(receipt_body, "2026-09-21T14:09:59Z"), head,
                                                 first_seen=first_seen),
                        "a receipt strictly before first_seen still scrolls past")
        self.assertFalse(comment_about_other_head(ctx, comment("Codex Review: no commit named here", "2026-09-01T00:01:00Z"), head),
                         "arbitrary unstamped comment stays actionable (fail-closed)")
        self.assertFalse(comment_about_other_head(ctx, comment("<!-- codex-pull-request-review-summary -->\n" + env_body, "2026-09-01T00:01:00Z"), head))
        self.assertFalse(comment_about_other_head(ctx, comment(env_body, "2026-09-21T14:10:00Z", login="other"), head))
        self.assertFalse(comment_about_other_head(ctx, comment(env_body, "not-a-timestamp"), head))
        self.assertFalse(comment_about_other_head(ctx, comment(env_body, "2026-09-21T14:10:00Z"), Head("", "unread", pr_created, "err")))

        ctx_moved, _ = make_ctx(head_at, pushed=h1)
        self.assertFalse(comment_about_other_head(ctx_moved, comment(env_body, "2026-09-21T14:10:00Z"), head),
                         "a branch whose newest update is another commit fails closed")
        ctx_err, err_calls = make_ctx(None)
        ctx_err.snap.arm()
        self.assertFalse(comment_about_other_head(ctx_err, comment(receipt_body, "2026-09-21T14:10:00Z"), head),
                         "an unread push fails closed")
        self.assertFalse(comment_about_other_head(ctx_err, comment(env_body, "2026-09-21T14:10:00Z"), head),
                         "second comment in the same armed snapshot reuses the failed lookup")
        self.assertEqual(len(err_calls), 1, "one failed push lookup per armed snapshot")
        ctx_err.snap.arm()
        self.assertFalse(comment_about_other_head(ctx_err, comment(env_body, "2026-09-21T14:10:00Z"), head),
                         "re-arming the snapshot for the next poll retries the failed lookup")
        self.assertEqual(len(err_calls), 2, "next poll attempts the lookup again")

    def test_watch_loop_caps_arrival_at_first_seen_and_shares_failed_push_lookup(self) -> None:
        h2 = "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        env_body = (
            "To use Codex here, [create an environment for this repo]"
            "(https://chatgpt.com/codex/cloud/settings/environments)."
        )
        receipt_body = (
            "<!-- codex-review-receipt:v1 -->\n\n"
            "Codex Review: Didn't find any major issues. Swish!\n\n"
            f"{CODEX_ABOUT_OPEN}\nboilerplate\n</details>\n"
        )

        # Three-poll control with an intervening unread head: poll 1 observes H2 at 12:00 while
        # H2's newest push is 12:02 (pushed away and back); poll 2 at 12:01:30 cannot read the head (resetting
        # first_seen for pickup grace); H2's commit-less receipt dated 12:01 arrives by poll 3 at
        # 12:03 and must still end the wait because earliest_seen remains 12:00.
        t_clock = [float(fromdateiso8601("2026-09-21T12:00:00Z"))]
        poll_n = [0]

        def run_skew(_tool: str, args: Sequence[str]) -> proc.Completed:
            if "repos/o/r/pulls/7/comments?per_page=100" in args:
                poll_n[0] += 1
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/comments?per_page=100" in args:
                if poll_n[0] >= 3:
                    items = [{"id": 710, "user": {"login": "r[bot]"},
                              "created_at": "2026-09-21T12:01:00Z", "updated_at": "2026-09-21T12:01:00Z",
                              "body": receipt_body}]
                    return proc.Completed(0, json.dumps(items) + "\n", "")
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/reactions?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7/reviews?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7" in args and ".head.sha" in args[-1]:
                if poll_n[0] == 2:
                    return proc.Completed(1, "", "gh: HTTP 500\n")
                return proc.Completed(0, f"{h2}\tclean\t2026-09-21T11:50:00Z\ttopic\to/r\n", "")
            if PUSH_LOG in args:
                return proc.Completed(0, f"{h2}\t2026-09-21T12:02:00Z\n", "")
            return proc.Completed(1, "", "gh: no answer\n")

        def advance(secs: float) -> None:
            t_clock[0] += secs

        session = GhSession(load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0"}),
                            run=run_skew, sleep=lambda _s: None)
        ctx = Ctx(session, "o/r", "r", FuncClock(time=lambda: t_clock[0], sleep=advance), 600)
        cfg = WatchConfig(grace=1200, stall=1800, stale_base=None, interval=90, timeout=360)
        watch = Watch(ctx, "7", "", cfg, round_gap=300, threshold="12", nudge=False)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = watch.run()
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(poll_n[0], 3, "receipt landed on poll 3 at 12:03 after poll 2's unread head")
        self.assertEqual(ctx.earliest_seen[h2], fromdateiso8601("2026-09-21T12:00:00Z"),
                         "earliest_seen preserved across the unread head")
        self.assertEqual(watch.first_seen[h2], fromdateiso8601("2026-09-21T12:03:00Z"),
                         "first_seen still reset after the unread head for pickup grace")
        self.assertIn("--- summary id=710 commit=-", out.getvalue())
        self.assertNotIn("NOT about head", err.getvalue())

        # Opening-read control: the opening status_state() read observes H2 at 12:00:00 while
        # H2's newest push is 12:00:02; the receipt dated 12:00:01 lands before poll 1 reads
        # H2 at 12:00:03. Poll 1 must end the wait on id=711 because pr_head_read recorded 12:00:00.
        t_open = [float(fromdateiso8601("2026-09-21T12:00:00Z"))]
        open_poll = [0]

        def run_opening_skew(_tool: str, args: Sequence[str]) -> proc.Completed:
            if "repos/o/r/pulls/7/comments?per_page=100" in args:
                open_poll[0] += 1
                t_open[0] = float(fromdateiso8601("2026-09-21T12:00:03Z"))
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/comments?per_page=100" in args:
                if open_poll[0] >= 1:
                    items = [{"id": 711, "user": {"login": "r[bot]"},
                              "created_at": "2026-09-21T12:00:01Z", "updated_at": "2026-09-21T12:00:01Z",
                              "body": receipt_body}]
                    return proc.Completed(0, json.dumps(items) + "\n", "")
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/reactions?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7/reviews?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7" in args and ".head.sha" in args[-1]:
                return proc.Completed(0, f"{h2}\tclean\t2026-09-21T11:50:00Z\ttopic\to/r\n", "")
            if PUSH_LOG in args:
                return proc.Completed(0, f"{h2}\t2026-09-21T12:00:02Z\n", "")
            return proc.Completed(1, "", "gh: no answer\n")

        session_open = GhSession(load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0"}),
                                 run=run_opening_skew, sleep=lambda _s: None)
        ctx_open = Ctx(session_open, "o/r", "r",
                       FuncClock(time=lambda: t_open[0], sleep=lambda s: t_open.__setitem__(0, t_open[0] + s)), 600)
        watch_open = Watch(ctx_open, "7", "", cfg, round_gap=300, threshold="12", nudge=False)
        out_o, err_o = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_o), contextlib.redirect_stderr(err_o):
            rc_o = watch_open.run()
        self.assertEqual(rc_o, 0, err_o.getvalue())
        self.assertEqual(open_poll[0], 1, "poll 1 ends on the receipt that landed after the opening read")
        self.assertEqual(ctx_open.earliest_seen[h2], fromdateiso8601("2026-09-21T12:00:00Z"),
                         "earliest_seen recorded by the opening status_state head read")
        self.assertEqual(watch_open.first_seen[h2], fromdateiso8601("2026-09-21T12:00:03Z"),
                         "first_seen reflects poll 1's arrival for pickup grace")
        self.assertIn("--- summary id=711 commit=-", out_o.getvalue())
        self.assertNotIn("NOT about head", err_o.getvalue())

        # Watch-loop lookup count: when the push lookup fails during poll 1 with two unstamped
        # comments, round() and gated_state() share the single failed lookup (1 call in poll 1,
        # not 3) and agree that the items stay actionable.
        t_clock2 = [float(fromdateiso8601("2026-09-21T14:13:20Z"))]
        poll_n2 = [0]
        push_calls_by_poll: list[int] = []

        def run_fail_once(_tool: str, args: Sequence[str]) -> proc.Completed:
            if "repos/o/r/pulls/7/comments?per_page=100" in args:
                poll_n2[0] += 1
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/comments?per_page=100" in args:
                if poll_n2[0] >= 1:
                    items = [
                        {"id": 700, "user": {"login": "r[bot]"},
                         "created_at": "2026-09-21T14:10:00Z", "updated_at": "2026-09-21T14:10:00Z",
                         "body": env_body},
                        {"id": 701, "user": {"login": "r[bot]"},
                         "created_at": "2026-09-21T14:11:00Z", "updated_at": "2026-09-21T14:11:00Z",
                         "body": receipt_body},
                    ]
                    return proc.Completed(0, json.dumps(items) + "\n", "")
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/reactions?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7/reviews?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7" in args and ".head.sha" in args[-1]:
                return proc.Completed(0, f"{h2}\tclean\t2026-09-21T14:00:00Z\ttopic\to/r\n", "")
            if PUSH_LOG in args:
                push_calls_by_poll.append(poll_n2[0])
                return proc.Completed(1, "", "gh: HTTP 503\n")
            return proc.Completed(1, "", "gh: no answer\n")

        session2 = GhSession(load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0"}),
                             run=run_fail_once, sleep=lambda _s: None)
        ctx2 = Ctx(session2, "o/r", "r", FuncClock(time=lambda: t_clock2[0], sleep=lambda s: t_clock2.__setitem__(0, t_clock2[0] + s)), 600)
        cfg2 = WatchConfig(grace=1200, stall=1800, stale_base=None, interval=30, timeout=60)
        out2, err2 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            rc2 = Watch(ctx2, "7", "", cfg2, round_gap=300, threshold="12", nudge=False).run()
        self.assertEqual(rc2, 0, err2.getvalue())
        self.assertEqual(push_calls_by_poll.count(1), 1,
                         f"round() + gated_state() must make exactly 1 push lookup on poll 1, got {push_calls_by_poll}")
        self.assertIn("ending the wait on summary id=700 commit=-", err2.getvalue())

        # And a push lookup that failed on poll 1 is retried on poll 2 once the snapshot re-arms.
        t_clock3 = [float(fromdateiso8601("2026-09-21T14:13:20Z"))]
        poll_n3 = [0]
        push_calls3: list[int] = []

        def run_retry_next(_tool: str, args: Sequence[str]) -> proc.Completed:
            if "repos/o/r/pulls/7/comments?per_page=100" in args:
                poll_n3[0] += 1
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/issues/7/comments?per_page=100" in args:
                # A request whose head only the push tells makes every round look it up.
                items = [{"id": 699, "user": {"login": "maintainer"},
                          "created_at": "2026-09-21T14:09:00Z", "updated_at": "2026-09-21T14:09:00Z",
                          "body": "@codex review"}]
                if poll_n3[0] >= 2:
                    items.append({"id": 702, "user": {"login": "r[bot]"},
                                  "created_at": "2026-09-21T14:10:00Z", "updated_at": "2026-09-21T14:10:00Z",
                                  "body": receipt_body})
                return proc.Completed(0, json.dumps(items) + "\n", "")
            if "repos/o/r/issues/7/reactions?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7/reviews?per_page=100" in args:
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7" in args and ".head.sha" in args[-1]:
                return proc.Completed(0, f"{h2}\tclean\t2026-09-21T14:00:00Z\ttopic\to/r\n", "")
            if PUSH_LOG in args:
                push_calls3.append(poll_n3[0])
                if poll_n3[0] <= 1:
                    return proc.Completed(1, "", "gh: HTTP 503\n")
                return proc.Completed(0, f"{h2}\t2026-09-21T14:12:20Z\n", "")
            return proc.Completed(1, "", "gh: no answer\n")

        session3 = GhSession(load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0"}),
                             run=run_retry_next, sleep=lambda _s: None)
        ctx3 = Ctx(session3, "o/r", "r", FuncClock(time=lambda: t_clock3[0], sleep=lambda s: t_clock3.__setitem__(0, t_clock3[0] + s)), 600)
        out3, err3 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out3), contextlib.redirect_stderr(err3):
            rc3 = Watch(ctx3, "7", "", cfg2, round_gap=300, threshold="12", nudge=False).run()
        self.assertEqual(rc3, 1, err3.getvalue())
        self.assertEqual(push_calls3.count(1), 1, "poll 1 failed once")
        self.assertEqual(push_calls3.count(2), 1, "poll 2 retried once and cached the answer")
        self.assertIn("1 item(s) NOT about head 2222222", err3.getvalue())

    def test_a_nudged_head_s_hold_reads_the_request_record_and_the_head_s_grace(self) -> None:
        """ludics#1539: a `nudged` head whose request the record reads as an earlier head's is held
        as an `expected` one is (the pickup margin), and to the head's own grace while that runs
        (``end``'s final read can date the head where the loop's could not); one whose request
        stands on the head holds for the rest of its own grace (review of #1998), and then goes
        on to its once-per-head remedy."""
        h2 = "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        now = float(fromdateiso8601("2026-11-27T12:00:00Z"))
        asked_at = ["2026-11-27T11:12:04Z"]

        def run(_tool: str, args: Sequence[str]) -> proc.Completed:
            if "repos/o/r/issues/7/comments?per_page=100" in args:
                items = [{"id": 7216797972, "user": {"login": "maintainer"}, "created_at": asked_at[0],
                          "updated_at": asked_at[0], "body": "@codex review"}]
                return proc.Completed(0, json.dumps(items) + "\n", "")
            if {"repos/o/r/pulls/7/reviews?per_page=100", "repos/o/r/issues/7/reactions?per_page=100"} & set(args):
                return proc.Completed(0, "[]\n", "")
            if "repos/o/r/pulls/7" in args and ".head.sha" in args[-1]:
                return proc.Completed(0, f"{h2}\tclean\t2026-11-27T11:09:49Z\ttopic\to/r\n", "")
            if PUSH_LOG in args:
                return proc.Completed(0, f"{h2}\t2026-11-27T11:15:53Z\n", "")
            return proc.Completed(1, "", "gh: no answer\n")

        def armed(seen: float = now - 1800) -> Watch:
            session = GhSession(load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1",
                                             "SHIP_PR_API_BACKOFF": "0"}), run=run, sleep=lambda _s: None)
            ctx = Ctx(session, "o/r", "r", FuncClock(time=lambda: now), 2400, pickup=300)
            # The process first read the head after the request (the cap, ``_seen_floor``).
            ctx.earliest_seen[h2] = int(now - 1800)
            cfg = WatchConfig(grace=1200, stall=2400, stale_base=None, interval=60, timeout=900)
            watch = Watch(ctx, "7", "0,0,500", cfg, round_gap=300, threshold="12")
            watch.polled.head = h2
            watch.first_seen[h2] = int(seen)
            return watch

        def nudged(age: int) -> State:
            return State("nudged", age, "clean", "7216797972|fresh review nudge; waiting for pickup")

        def hold(age: int, seen: float = now - 1800) -> int | None:
            with contextlib.redirect_stderr(io.StringIO()):
                return armed(seen).nudge_hold(nudged(age))

        def remedy() -> str | int | None:
            with contextlib.redirect_stderr(io.StringIO()):
                return armed().nudge_or_remedy(nudged(1300), "due")

        self.assertEqual(hold(600), int(now) + 600, "an earlier head's request: held to the head's grace")
        self.assertIsNone(hold(1300), "past the grace and the pickup margin: nudged now")
        self.assertEqual(hold(1300, seen=now - 100), int(now) + 200, "inside the pickup margin: held to it")
        asked_at[0] = "2026-11-27T11:20:00Z"
        self.assertIsNone(hold(600), "control: a request on the head past its own grace holds nothing")
        asked_at[0] = "2026-11-27T11:50:00Z"
        self.assertEqual(hold(1300), int(now) + 600, "and one inside it holds, whatever the state's age")
        self.assertEqual(remedy(), int(now) + 600, "nor does the remedy call it spent, asked without the hold")
        asked_at[0] = "2026-11-27T11:20:00Z"
        self.assertIn("so no second one", str(remedy()), "control: one past its grace is spent")

    def test_cut_keeps_a_line_without_the_delimiter(self) -> None:
        self.assertEqual((_cut_f12("a|run|text|more"), _cut_f12("plain")), ("a|run", "plain"))

    def test_conclusion_classes(self) -> None:
        self.assertEqual([conclusion_class(c) for c in ("failure", "skipped", "", "cancelled")],
                         ["red", "green", "pending", "nogo"])

    def test_the_sweep_takes_only_what_a_dead_owner_left(self) -> None:
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-sweep."))
        try:
            dead = subprocess.Popen([sys.executable, "-c", "pass"])
            dead.wait()
            live = os.getpid()
            for name in (f"pr-review-snap.{dead.pid}.AAAA", f"pr-review-snap.{live}.BBBB"):
                os.mkdir(os.path.join(root, name))
            for name in (f"pr-review-err.{dead.pid}", f"pr-review-gh.{live}.X", "pr-review-gh.vswQwU"):
                open(os.path.join(root, name), "w").close()
            tmp_sweep_stale({"TMPDIR": root + "/", "SHIP_PR_STATE_DIR": root + "/state"})
            self.assertEqual(sorted(os.listdir(root)),
                             sorted([f"pr-review-snap.{live}.BBBB", f"pr-review-gh.{live}.X", "pr-review-gh.vswQwU"]))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_merge_build_scratch_sweep_checks_state_and_tmpdir(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / "state"
            builds = state / "merge-builds"
            builds.mkdir(parents=True)
            with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
                child.wait()
            dead = f"pr-review-build.{child.pid}.abandoned"
            live = f"pr-review-build.{os.getpid()}.active"
            for parent in (builds, Path(root)):
                (parent / dead).mkdir()
                (parent / dead / "tree").mkdir()
                (parent / live).mkdir()
            # A receipt can share the prefix, and other temporary families do not live here.
            receipt = builds / f"pr-review-build.{child.pid}.org--repo.jsonl"
            receipt.touch()
            link = builds / (dead + "-link")
            link.symlink_to(builds / live)
            other = builds / f"pr-review-test.{child.pid}.suite"
            other.mkdir()
            tmp_sweep_stale({"SHIP_PR_STATE_DIR": str(state), "TMPDIR": root})
            for parent in (builds, Path(root)):
                self.assertFalse((parent / dead).exists())
                self.assertTrue((parent / live).is_dir())
            self.assertTrue(receipt.is_file())
            self.assertTrue(link.is_symlink())
            self.assertTrue(other.is_dir())


# --- the production path ------------------------------------------------------------------------------

class EndToEnd(unittest.TestCase):
    """tests/fake.py's gh first on PATH, answering by endpoint (already in the shape --jq would print)."""

    def setUp(self) -> None:
        self.gh = FakeTool("gh")
        self.dir = self.gh.dir
        self.answer({})
        self.clock = os.path.join(self.dir, "clock")
        with open(self.clock, "w") as f:
            f.write("1790000000\n")
        self.tmp = os.path.join(self.dir, "tmp")
        os.mkdir(self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def answer(self, answers: dict[str, dict[str, str | int]]) -> None:
        """Each key is an endpoint (one whole argument of the call) or a ``run <subcommand>``."""
        self.gh.route(*((When(prefix=tuple(key.split(" "))) if key.startswith("run ") else When(has=(key,)),
                         Answer(rc=int(a.get("rc", 0)), stdout=str(a.get("stdout", "")), stderr=str(a.get("stderr", ""))))
                        for key, a in answers.items()),
                      otherwise=Answer(rc=1, stderr="fake gh: no answer\n"))

    def calls(self) -> list[list[str]]:
        return self.gh.calls()

    def run_cmd(self, entry: list[str], *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        e = dict(os.environ)
        e.update({"PATH": f"{self.dir}{os.pathsep}{e.get('PATH', '')}", "TMPDIR": self.tmp,
                  "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0", "REPO": "",
                  "SHIP_PR_TEST_CLOCK": self.clock,
                  "SHIP_PR_STATE_DIR": os.path.join(self.tmp, "state")})
        e.update(env)
        return subprocess.run([*entry, *args], capture_output=True, text=True, env=e, cwd=self.dir,
                              check=False)

    def entries(self) -> list[list[str]]:
        return [[PY, "-m", "ludics.prreview"], [PR_REVIEW]]

    def quiet_pr(self) -> None:
        h2 = "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        self.answer({
            "repos/o/r/issues/7/reactions?per_page=100": {"stdout": "[]\n"},
            "repos/o/r/issues/7/comments?per_page=100": {"stdout": "[]\n"},
            "repos/o/r/pulls/7/reviews?per_page=100": {"stdout": "[]\n"},
            "repos/o/r/pulls/7/comments?per_page=100": {"stdout": "[]\n"},
            "repos/o/r/pulls/7": {"stdout": f"{h2}\tclean\t2026-09-21T14:12:20Z\ttopic\to/r\n"},
            f"repos/o/r/commits/{h2}": {"stdout": "2026-09-21T14:12:20Z\n"},
        })

    def test_a_quiet_window_runs_on_the_test_clock_and_ends_on_a_watermark(self) -> None:
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.quiet_pr()
                with open(self.clock, "w") as f:
                    f.write("1790000000\n")
                done = self.run_cmd(entry, "watch", "o/r#7", "5,6,7", WATCH_INTERVAL="30", WATCH_TIMEOUT="60")
                self.assertEqual(done.returncode, 1, done.stderr)
                lines = done.stdout.splitlines()
                self.assertEqual(lines[-1], "watermark: 5,6,7")
                self.assertTrue(lines[0].startswith("no reviewer activity about head 2222222 in 60s; status: review EXPECTED"),
                                lines[0])
                self.assertIn("watching PR o/r#7, every 30s for up to 60s; from:", done.stderr)
                self.assertEqual(
                    [line for line in done.stderr.splitlines() if "next poll" in line],
                    ["pr-review.sh: watching 'o/r#7': next poll at 14:14:20Z "
                     "(polling backoff while review state is unchanged)"],
                )
                with open(self.clock) as f:
                    self.assertEqual(int(f.read()), 1790000000 + 60, "two 30s pauses, on the file clock")

    def test_watermarkless_watch_waits_past_older_head_items(self) -> None:
        h1 = "1111111aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        h2 = "2222222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        summary_table = (
            "<!-- codex-pull-request-review-summary -->\n"
            f"| Code Review | ✅ **Completed** <relative-time datetime=\"2026-09-21T14:11:00Z\">now</relative-time> | `{h1[:7]}` | Manual request |"
        )
        env_failure = (
            "To use Codex here, [create an environment for this repo]"
            "(https://chatgpt.com/codex/cloud/settings/environments)."
        )
        stamped_receipt = (
            "<!-- codex-review-receipt:v1 -->\n\n"
            "Codex Review: Didn't find any major issues. Swish!\n\n"
            f"**Reviewed commit:** `{h1[:10]}`\n"
        )
        commitless_receipt = (
            "<!-- codex-review-receipt:v1 -->\n\n"
            "Codex Review: Didn't find any major issues. Swish!\n\n"
            f"{CODEX_ABOUT_OPEN}\nboilerplate\n</details>\n"
        )

        def setup_pr(comments: list[dict[str, Json]], reviews: list[dict[str, Json]] | None = None) -> None:
            routes: dict[str, dict[str, str | int]] = {
                "repos/o/r/issues/7/reactions?per_page=100": {"stdout": "[]\n"},
                "repos/o/r/issues/7/comments?per_page=100": {"stdout": json.dumps(comments) + "\n"},
                "repos/o/r/pulls/7/reviews?per_page=100": {"stdout": json.dumps(reviews or []) + "\n"},
                "repos/o/r/pulls/7/comments?per_page=100": {"stdout": "[]\n"},
                "repos/o/r/pulls/7": {"stdout": f"{h2}\tclean\t2026-09-21T14:00:00Z\ttopic\to/r\n"},
                f"repos/o/r/commits/{h2}": {"stdout": "2026-09-21T14:12:20Z\n"},
                PUSH_LOG: {"stdout": f"{h2}\t2026-09-21T14:12:20Z\n"},
            }
            for r in reviews or []:
                routes[f"repos/o/r/pulls/7/reviews/{r['id']}/comments?per_page=100"] = {"stdout": "[]\n"}
            self.answer(routes)

        older_env_and_receipt: list[dict[str, Json]] = [
            {"id": 700, "user": {"login": "chatgpt-codex-connector[bot]"},
             "created_at": "2026-09-21T14:10:00Z", "updated_at": "2026-09-21T14:10:00Z", "body": env_failure},
            {"id": 701, "user": {"login": "chatgpt-codex-connector[bot]"},
             "created_at": "2026-09-21T14:11:00Z", "updated_at": "2026-09-21T14:11:00Z", "body": summary_table},
            {"id": 702, "user": {"login": "chatgpt-codex-connector[bot]"},
             "created_at": "2026-09-21T14:11:30Z", "updated_at": "2026-09-21T14:11:30Z", "body": stamped_receipt},
        ]
        older_commitless_receipt: list[dict[str, Json]] = [
            {"id": 701, "user": {"login": "chatgpt-codex-connector[bot]"},
             "created_at": "2026-09-21T14:11:00Z", "updated_at": "2026-09-21T14:11:00Z", "body": summary_table},
            {"id": 703, "user": {"login": "chatgpt-codex-connector[bot]"},
             "created_at": "2026-09-21T14:11:30Z", "updated_at": "2026-09-21T14:11:30Z", "body": commitless_receipt},
        ]

        for entry in self.entries():
            for label, comments, expected_count, expected_mark in (
                ("pr1400-env-and-receipt", older_env_and_receipt, "2 item(s)", "watermark: 0,702,0"),
                ("older-commitless-receipt", older_commitless_receipt, "1 item(s)", "watermark: 0,703,0"),
            ):
                with self.subTest(entry=entry[0], case=label):
                    setup_pr(comments)
                    with open(self.clock, "w") as f:
                        f.write("1790000000\n")
                    done = self.run_cmd(entry, "watch", "o/r#7", "--no-nudge",
                                        WATCH_INTERVAL="30", WATCH_TIMEOUT="60")
                    self.assertEqual(done.returncode, 1, done.stderr)
                    self.assertIn(f"{expected_count} NOT about head {h2[:7]}", done.stderr)
                    self.assertNotIn("ending the wait on summary", done.stderr)
                    lines = done.stdout.splitlines()
                    self.assertEqual(lines[-1], expected_mark)
                    self.assertTrue(lines[0].startswith(f"no reviewer activity about head {h2[:7]} in 60s"), lines[0])
                    with open(self.clock) as f:
                        self.assertEqual(int(f.read()), 1790000000 + 60, "waited out the window instead of exiting at once")

            with self.subTest(entry=entry[0], case="current-head-round-ends-wait"):
                setup_pr(
                    older_env_and_receipt,
                    reviews=[{
                        "id": 501, "user": {"login": "chatgpt-codex-connector[bot]"},
                        "state": "COMMENTED", "commit_id": h2,
                        "submitted_at": "2026-09-21T14:13:00Z", "body": "finding on new head",
                    }],
                )
                with open(self.clock, "w") as f:
                    f.write("1790000000\n")
                done = self.run_cmd(entry, "watch", "o/r#7", "--no-nudge",
                                    WATCH_INTERVAL="30", WATCH_TIMEOUT="60")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(f"ending the wait on review id=501 state=COMMENTED commit={h2[:7]}", done.stderr)
                self.assertIn(f"--- review id=501 state=COMMENTED commit={h2[:7]}", done.stdout)
                self.assertEqual(done.stdout.splitlines()[-1], "watermark: 0,702,501")

    @unittest.skipUnless(os.name == "posix", "retention locking and SIGKILL need POSIX")
    def test_abandoned_merge_build_staging_is_reaped(self) -> None:
        import fcntl

        head, tip = "e" * 40, "f" * 40
        state = Path(self.tmp) / "state" / "merge-builds"
        logs = state / "logs"
        command = logs / "other--repo" / "8" / head / tip / "build"
        source = Path(self.dir) / "source"
        source.write_text("evidence\n")
        # Leave a stage the real writer acquired the lock for and started filling.
        code = """
import shutil, sys
from unittest import mock
from ludics.prreview.mergebuild import _retain

copyfile = shutil.copyfile
def stop_after_copy(source, destination):
    copyfile(source, destination)
    print('staged', flush=True)
    sys.stdin.read()

head, tip, source = sys.argv[1:]
with mock.patch.object(shutil, 'copyfile', stop_after_copy):
    with _retain('other/repo', '8', head, tip, 'build', source, source):
        pass
"""
        lib = Path(__file__).resolve().parents[2]
        with subprocess.Popen(
            [sys.executable, "-B", "-c", code, head, tip, str(source)],
            env={**os.environ, "PYTHONPATH": str(lib), "SHIP_PR_STATE_DIR": str(state.parent)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as writer:
            assert writer.stdout is not None
            try:
                self.assertTrue(select.select([writer.stdout], [], [], 10)[0], "writer reached staging")
                self.assertEqual(writer.stdout.readline(), "staged\n")
            finally:
                writer.kill()
                writer.wait(timeout=10)

        old = time.time() - 8 * 86400

        def age(*paths: Path) -> None:
            for path in paths:
                os.utime(path, (old, old))

        def stage(directory: Path, leaf: str) -> Path:
            staging = directory / leaf
            staging.mkdir(parents=True)
            (staging / "build.log").write_text("evidence\n")
            (directory / ".lock").touch()
            age(staging / "build.log", staging, directory)
            return staging

        pending = command / ".pending"
        self.assertEqual((pending / "build.log").read_text(), "evidence\n")
        published = command / ("a" * 32)
        published.mkdir()
        (published / "build.log").write_text("published\n")
        legacy = command.parent / "build.log"
        legacy.write_text("legacy\n")
        receipt = state / "other--repo.jsonl"
        receipt.write_text(json.dumps({"log_dir": str(published)}) + "\n")
        retired = stage(command, ".retired")
        age(pending / "build.log", pending)
        fresh_retirement = stage(command.parent.with_name("a" * 40) / "build", ".retired")
        os.utime(fresh_retirement.parent)  # A just-retired directory can still carry old pair mtimes.
        fresh_stage = stage(command.parent.with_name("1" * 40) / "build", ".pending")
        os.utime(fresh_stage)
        fresh_log = stage(command.parent.with_name("2" * 40) / "build", ".pending")
        os.utime(fresh_log / "build.log")
        locked = stage(command.parent.with_name("b" * 40) / "build", ".pending")
        foreign = stage(command.parent.with_name("c" * 40) / "build", ".pending")
        (foreign / "keep").write_text("outside the pair\n")
        age(foreign)
        alias = command.parent.with_name("d" * 40)
        target = Path(self.dir) / "target"
        linked = stage(target / "build", ".pending")
        alias.symlink_to(target, target_is_directory=True)

        def sweep() -> None:
            self.quiet_pr()
            done = self.run_cmd([PR_REVIEW], "watch", "o/r#7", "--no-nudge", WATCH_INTERVAL="1", WATCH_TIMEOUT="1")
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertIn("no reviewer activity", done.stdout)

        with (locked.parent / ".lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            sweep()

        self.assertFalse(pending.exists(), "the killed writer's old staging was reaped")
        self.assertFalse(retired.exists(), "the old retirement directory was reaped")
        self.assertTrue((command / ".lock").is_file(), "the lock inode stays available for retries")
        for reason, kept in (
            ("recent retirement", fresh_retirement), ("fresh directory", fresh_stage),
            ("fresh file", fresh_log), ("held lock", locked), ("extra file", foreign), ("symlink", linked),
        ):
            with self.subTest(reason=reason):
                self.assertTrue(kept.is_dir(), "the stage survived the sweep")
                self.assertEqual((kept / "build.log").read_text(), "evidence\n")
        self.assertEqual((published / "build.log").read_text(), "published\n")
        self.assertEqual(legacy.read_text(), "legacy\n")
        self.assertEqual(json.loads(receipt.read_text())["log_dir"], str(published))

        sweep()
        self.assertTrue(locked.exists(), "another watch within the daily interval skips the sweep")
        age(logs / ".staging-sweep")
        sweep()
        self.assertFalse(locked.exists(), "the next sweep can take the released lock")

    def test_a_pr_without_a_repository_is_refused_before_any_read(self) -> None:
        self.quiet_pr()
        done = self.run_cmd([PR_REVIEW], "watch", "7")
        self.assertEqual(done.returncode, 2)
        self.assertIn("PR 7 was given with no repository", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_misspelt_opt_out_is_refused_before_any_read(self) -> None:
        # Review of #583, round 1: a watch told not to write must not write because of a typo.
        self.quiet_pr()
        for args in (["0,0,0", "--no-nudeg"], ["--no-nuge"], ["0,0,0", "1,1,1"]):
            with self.subTest(args=args):
                done = self.run_cmd([PR_REVIEW], "watch", "o/r#7", *args)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn("watch:", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_missing_pr_is_bashs_usage_exit(self) -> None:
        done = self.run_cmd([PY, "-m", "ludics.prreview"], "watch")
        self.assertEqual((done.returncode, done.stderr), (1, "pr-review.sh: 1: usage: watch <pr> [watermark] [--no-nudge]\n"))

    def test_the_run_await_through_retry(self) -> None:
        cases: tuple[tuple[dict[str, str | int], int, str], ...] = (
            ({"stdout": "completed\tsuccess\n"}, 0, "run 5 in o/r: success"),
            ({"stdout": "completed\tfailure\n"}, 1, "the run FAILED"),
            ({"stdout": "completed\tcancelled\n"}, 4, "stopped, not judged"),
            ({"rc": 1, "stderr": "gh: Not Found (HTTP 404)\n"}, 2, "no run 5 readable here"),
            ({"rc": 1, "stderr": "gh: HTTP 503: Service Unavailable\n"}, 3, "UNKNOWN"),
        )
        for answer, rc, text in cases:
            with self.subTest(rc=rc):
                self.answer({"run view": answer})
                done = self.run_cmd([PR_REVIEW], "retry", "run", "watch", "o/r#5")
                self.assertEqual(done.returncode, rc, done.stderr)
                self.assertIn(text, done.stdout + done.stderr)

    def test_the_run_await_sleeps_on_the_test_clock_to_its_deadline(self) -> None:
        self.answer({"run view": {"stdout": "in_progress\tpending\n"}})
        # A build cap at the interval keeps the pause fixed (the polling budget doubles it from the
        # interval up to the cap; test-pr-review-budget.sh pins the backoff itself).
        done = self.run_cmd([PR_REVIEW], "retry", "run", "watch", "o/r#5", "-i", "100",
                            SHIP_PR_CHECKS_WAIT="250", SHIP_PR_CHECKS_HEARTBEAT="200",
                            SHIP_PR_BUILD_POLL_CAP="100")
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertIn("has NO VERDICT after 4 min (status: in_progress)", done.stderr)
        self.assertEqual(done.stderr.count("still waiting on run 5 in o/r: in_progress after 3 min"), 1)
        self.assertEqual(len(self.calls()), 4, "reads at 0, 100, 200 and the capped 250")

    def test_the_run_await_reports_its_backed_off_poll(self) -> None:
        self.answer({"run view": {"stdout": "in_progress\tpending\n"}})
        done = self.run_cmd([PR_REVIEW], "retry", "run", "watch", "o/r#5", "-i", "100",
                            SHIP_PR_CHECKS_WAIT="250", SHIP_PR_BUILD_POLL_CAP="600")
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertEqual(len(self.calls()), 3, "reads at 0, 100 and the capped 250")
        self.assertEqual(
            [line for line in done.stderr.splitlines() if "next poll" in line],
            ["pr-review.sh: run 5 in o/r: next poll at 14:17:30Z "
             "(polling backoff while the run is unfinished)"],
        )


if __name__ == "__main__":
    unittest.main()

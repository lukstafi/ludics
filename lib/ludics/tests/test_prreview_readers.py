"""ludics.prreview's readers: poll, rounds, status, and the jq semantics they read feeds with.

The shell suites (test-pr-review-status.sh, -rounds.sh, -watch.sh) are the conformance suite;
these pin the logic underneath them directly, with gh replaced by a table of answers. Since the
integration (ludics-lite#403) the readers and ``watch`` share one implementation (feeds.py,
state.py, poll.py, jqsem.py), so these pin what both read.
"""

import contextlib
import io
import json
import time
import unittest
from collections.abc import Callable, Sequence
from typing import Any
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import proc
from ludics.prreview import jqsem as jq
from ludics.prreview import branchtip, poll, rounds, state, status, threads
from ludics.prreview.clock import FuncClock
from ludics.prreview.core import GhSession, Json, json_stream, load_config
from ludics.prreview.feeds import HEAD_JQ, Ctx
from ludics.prreview.pushlog import PUSH_JQ
from ludics.prreview.shtext import tab_fields

REV = "chatgpt-codex-connector"
BOT = REV + "[bot]"
HEAD = "a" * 40
# The file's one read of the clock: a second that ticks between two reads would part times a case
# means as equal (#2162). ``iso`` and ``ctx`` both keep to it.
NOW = int(time.time())


def iso(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - seconds_ago))


def tsv(fields: Sequence[str]) -> str:
    """``@tsv`` over strings."""
    return "\t".join(
        f.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
        for f in fields
    )


PUSH_LOG = "repos/o/r/activity?ref=refs/heads/topic&per_page=1"


class FakeGh:
    """gh as a table: endpoint -> JSON (or a callable of the args), applying the few --jq filters
    the readers send the way gh would."""

    def __init__(self, answers: dict[str, Json | Callable[[Sequence[str]], Json]]) -> None:
        self.answers = answers
        self.calls: list[str] = []
        self.down: set[str] = set()

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        assert name == "gh" and args[0] == "api"
        endpoint = next(a for a in args[1:] if not a.startswith("-") and "/" in a or a == "graphql")
        self.calls.append(endpoint)
        if endpoint in self.down:
            return proc.Completed(1, "", "gh: HTTP 503: No server is currently available\n")
        answer = self.answers.get(endpoint)
        if answer is None:
            return proc.Completed(1, "", "gh: Not Found (HTTP 404)\n")
        value = answer(args) if callable(answer) else answer
        if "--jq" in args:
            return proc.Completed(0, self._filter(args[args.index("--jq") + 1], value), "")
        return proc.Completed(0, json.dumps(value) + "\n", "")

    @staticmethod
    def _filter(expr: str, value: Json) -> str:
        if expr == HEAD_JQ:
            fields = [jq.jstr(jq.alt(jq.path(value, *p), "-")) for p in (("head", "sha"),
                      ("mergeable_state",), ("created_at",), ("head", "ref"),
                      ("head", "repo", "full_name"))]
            return tsv(fields) + "\n"
        if expr == branchtip.PR_JQ:
            # Not open, so no refs read: the tip's own cases are the status suite's.
            return "closed\t-\t-\t-\n"
        if expr == PUSH_JQ:
            newest = value[0] if isinstance(value, list) and value else None
            return tsv([jq.jstr(jq.alt(jq.path(newest, k), "-")) for k in ("after", "timestamp")]) + "\n"
        if expr == ".commit.committer.date":
            return jq.jstr(jq.path(value, "commit", "committer", "date")) + "\n"
        if expr == ".data.repository.pullRequest.reviewThreads":
            return json.dumps(jq.path(value, "data", "repository", "pullRequest", "reviewThreads")) + "\n"
        raise AssertionError(f"unexpected --jq {expr}")


def session(gh: FakeGh, **env: str) -> GhSession:
    base = {"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0"}
    base.update(env)
    return GhSession(load_config(base), run=gh, sleep=lambda _s: None)


def ctx(gh: FakeGh, nudge_after: int | None = None, **env: str) -> Ctx:
    """The reads' context outside a watch, its clock stopped at ``NOW``, STALL 2400."""
    s = session(gh, **env)
    return Ctx(s, "o/r", s.config.reviewer, FuncClock(lambda: NOW), 2400, nudge_after=nudge_after)


def feeds(
    *,
    reactions: Sequence[Json] | None = None,
    comments: Sequence[Json] | None = None,
    reviews: Sequence[Json] | None = None,
    inline: Sequence[Json] | None = None,
    review_comments: Sequence[Json] | None = None,
    head: str = HEAD,
    mstate: str = "clean",
    created: str = "2026-09-01T00:00:00Z",
    head_at: str = "2026-09-01T00:00:00Z",
    pushed_at: str | None = None,
    threads: Sequence[Json] | None = None,
) -> FakeGh:
    """``pushed_at`` dates the head's push in the activity log: at ``head_at`` unless given."""
    answers: dict[str, Json | Callable[[Sequence[str]], Json]] = {
        "repos/o/r/issues/7/reactions?per_page=100": list(reactions or []),
        "repos/o/r/issues/7/comments?per_page=100": list(comments or []),
        "repos/o/r/pulls/7/reviews?per_page=100": list(reviews or []),
        "repos/o/r/pulls/7/comments?per_page=100": list(inline or []),
        "repos/o/r/pulls/7": {"head": {"sha": head, "ref": "topic", "repo": {"full_name": "o/r"}},
                              "mergeable_state": mstate, "created_at": created},
        PUSH_LOG: [{"after": head, "timestamp": head_at if pushed_at is None else pushed_at}],
        f"repos/o/r/commits/{head}": {"commit": {"committer": {"date": head_at}}},
        "graphql": {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "totalCount": len(threads or []), "pageInfo": {"hasNextPage": False, "endCursor": "c"},
            "nodes": list(threads or [])}}}}},
    }
    gh = FakeGh(answers)
    for rid in range(1, 1000):
        gh.answers[f"repos/o/r/pulls/7/reviews/{rid}/comments?per_page=100"] = list(review_comments or [])
    return gh


def reaction(content: str, at: str) -> Json:
    return {"user": {"login": BOT}, "content": content, "created_at": at}


def review(
    rid: int, sha: str, at: str, body: str = "findings", st: str = "COMMENTED"
) -> dict[str, Json]:
    return {"id": rid, "user": {"login": BOT}, "state": st, "commit_id": sha,
            "submitted_at": at, "body": body}


def comment(cid: int, at: str, body: str, login: str = BOT) -> dict[str, Json]:
    return {"id": cid, "user": {"login": login}, "created_at": at, "updated_at": at, "body": body}


def run_state(gh: FakeGh, nudge_after: int | None = None) -> state.State:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        got = state.status_state(ctx(gh, nudge_after), "7")
    # Every failure any case here reads names its head in full, and no other state names one.
    assert got.head == (HEAD if got.tok == "failed" else ""), (got.head, got.line())
    return got


def gated(gh: FakeGh, st: state.State) -> state.State:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        return state.approval_gate(ctx(gh), "7", st)


# --- jq semantics ---------------------------------------------------------------------------------


class JqSemantics(unittest.TestCase):
    def test_a_stream_parses_as_jq_reads_it(self) -> None:
        self.assertEqual(json_stream('[1] [{"a":"b"}]\n'), [[1], [{"a": "b"}]])
        self.assertEqual(json_stream('["\\ud83d\\ude00"]'), [["\U0001f600"]])
        # A lone high-surrogate escape is jq's parse error, a lone low one its U+FFFD.
        self.assertIsNone(json_stream('[{"b":"\\ud83d"}]'))
        self.assertIsNone(json_stream('[{"\\uD83D":1}]'))
        self.assertIsNone(json_stream('[1] ["x\\ud83d\\u0041"]'))
        self.assertEqual(json_stream('[{"b":"a\\udc80"}]'), [[{"b": "a\ufffd"}]])
        self.assertEqual(json_stream('["\\\\ud83d"]'), [["\\ud83d"]])
        self.assertIsNone(json_stream("[1"))

    def test_order_is_jqs(self) -> None:
        values: list[Json] = [{"a": 1}, [1], "a", 2, True, False, None]
        self.assertEqual(jq.sort_by(values, lambda v: v), [None, False, True, 2, "a", [1], {"a": 1}])
        self.assertNotEqual(jq.cmp(1, True), 0)
        self.assertEqual(jq.cmp(1, 1.0), 0)
        self.assertTrue(jq.gt("1", 5))

    def test_max_by_keeps_the_last_of_equals_and_none_of_nothing(self) -> None:
        items: list[dict[str, Json]] = [{"k": 1, "n": "first"}, {"k": 1, "n": "last"}, {"k": 0, "n": "x"}]
        best = jq.max_by(items, lambda i: i["k"])
        self.assertEqual(best, {"k": 1, "n": "last"})
        nothing: list[Json] = []
        self.assertIsNone(jq.max_by(nothing, lambda i: i))

    def test_indexing_refuses_what_jq_refuses(self) -> None:
        self.assertIsNone(jq.idx(None, "a"))
        with self.assertRaises(jq.JqError):
            jq.idx("s", "a")
        with self.assertRaises(jq.JqError):
            jq.startswith(5, "x")
        with self.assertRaises(jq.JqError):
            jq.test(7, jq.onig("[^[:space:]]"))
        with self.assertRaises(jq.JqError):
            poll.short(7)
        self.assertEqual(poll.short("héllo wörld"), "héllo w")

    def test_fromdateiso8601_is_strptimes(self) -> None:
        self.assertEqual(jq.fromdateiso8601("2026-09-01T00:00:00Z"), 1788220800)
        self.assertEqual(jq.fromdateiso8601("2026-9-1T0:0:0Z"), 1788220800)
        for bad in ("2026-09-01T00:00:00.5Z", "2026-13-01T00:00:00Z", "2026-09-01 00:00:00Z", "x"):
            with self.assertRaises(jq.JqError, msg=bad):
                jq.fromdateiso8601(bad)
        with self.assertRaises(jq.JqError):
            jq.fromdateiso8601(5)

    def test_tab_fields(self) -> None:
        self.assertEqual(tab_fields("a\t\tb\tc d\t", 3), ["a", "b", "c d"])
        self.assertEqual(tab_fields("", 3), ["", "", ""])
        self.assertEqual(tab_fields("a\tb\nc\td", 2), ["a", "b"])

    def test_space_is_unicode_white_space_not_pythons(self) -> None:
        nonspace = jq.onig("[^[:space:]]")
        self.assertTrue(jq.test("\x1c", nonspace))
        self.assertFalse(jq.test("\xa0\u3000\u2028\t", nonspace))


# --- poll -----------------------------------------------------------------------------------------


class PollItems(unittest.TestCase):
    def test_threads_at_one_anchor_fold_with_every_distinct_body(self) -> None:
        a: Json = {"id": 900, "path": "x", "line": 3, "body": "one"}
        b: Json = {"id": 901, "path": "x", "line": 3, "body": "two"}
        c: Json = {"id": 902, "path": "x", "line": 3, "body": "one"}
        d: Json = {"id": 903, "path": "y", "line": 3, "body": "one"}
        folded = poll.fold_inline([a, d, b, c])
        self.assertEqual([poll.thread_list(f) for f in folded], ["900+901+902", "903"])
        self.assertEqual(poll.body_block(folded[0]), "[thread 900]\none\n[thread 901]\ntwo")
        self.assertEqual(poll.dupe_note(folded[0]),
                         " (3 threads at one location, 2 findings as written; one reply answers all)")
        self.assertEqual(poll.dupe_note(folded[1]), "")

    def test_the_anchor_line(self) -> None:
        self.assertEqual(poll.item_line({"line": 5, "start_line": 3}), "3-5")
        self.assertEqual(poll.item_line({"position": 12}), "@12")
        self.assertEqual(poll.item_line({}), "?")
        self.assertEqual(poll.item_side({"side": "LEFT", "start_side": "RIGHT"}),
                         " side=LEFT start_side=RIGHT")
        self.assertEqual(poll.item_was({"line": 7, "original_line": 3}), " was=3")
        self.assertEqual(poll.item_was({"position": 9, "original_position": 5}), " was=@5")
        self.assertEqual(poll.item_was({"position": 5, "original_position": 5}), "")

    def test_short_and_stamps(self) -> None:
        self.assertEqual(poll.short(None), "-")
        self.assertEqual(poll.short(""), "-")
        self.assertEqual(poll.short(HEAD), "aaaaaaa")
        body = "**Reviewed commit:** `ccccccc`\nlater **Reviewed commit:** `ddddddd1`"
        self.assertEqual(poll.item_stamp({"body": body}), "ddddddd")

    def test_the_about_codex_block_folds_only_as_the_body_s_end(self) -> None:
        block = poll.CODEX_ABOUT_OPEN + "\ninterior\n</details>\n  "
        self.assertEqual(poll.fold_codex_about("findings\n" + block),
                         "findings\n" + poll.CODEX_ABOUT_FOLDED)
        self.assertEqual(poll.fold_codex_about("x" + block + "more"), "x" + block + "more")
        self.assertEqual(poll.fold_codex_about(None), "")


class PollRound(unittest.TestCase):
    def run_poll(self, gh: FakeGh, mark: str = "") -> tuple[int, str, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = poll.poll(ctx(gh), "7", mark)
        return result.rc, result.text, err.getvalue()

    def test_a_round(self) -> None:
        gh = feeds(
            inline=[{"id": 900, "path": "a.sh", "line": 3, "body": "a finding",
                     "user": {"login": BOT}, "original_commit_id": HEAD}],
            comments=[comment(700, "2026-09-01T00:00:00Z", "summary\n**Reviewed commit:** `aaaaaaa`"),
                      comment(701, "2026-09-01T00:00:00Z", "<!-- codex-pull-request-review-summary -->")],
            reviews=[review(800, HEAD, "2026-09-01T00:00:00Z")],
        )
        rc, out, _ = self.run_poll(gh)
        self.assertEqual(rc, 0)
        self.assertIn(f"--- inline id=900 a.sh:3 commit=aaaaaaa by {BOT}\na finding", out)
        self.assertIn(f"--- summary id=700 commit=aaaaaaa by {BOT}", out)
        self.assertNotIn("id=701", out)
        self.assertIn(f"items: inline:900:aaaaaaa:{BOT}:- summary:700:aaaaaaa:{BOT}:- "
                      f"review:800:aaaaaaa:{BOT}:COMMENTED", out)
        self.assertTrue(out.endswith("watermark: 900,701,800\n"))

    def test_a_shape_the_rendering_cannot_take_fails_after_what_was_printed(self) -> None:
        gh = feeds(
            inline=[{"id": 900, "body": "printed first", "user": {"login": BOT},
                     "original_commit_id": HEAD}],
            reviews=[{**review(800, HEAD, "2026-09-01T00:00:00Z"), "commit_id": 7}],
        )
        rc, out, _ = self.run_poll(gh)
        self.assertEqual(rc, 4)
        self.assertIn("printed first", out)
        self.assertNotIn("watermark:", out)

    def test_the_index_and_watermark_lines_are_what_the_shell_captured(self) -> None:
        # The watermark was `jq -s` without -c, so an array maximum spans lines; each items field
        # was a command substitution, which drops a NUL. Neither shape is GitHub's, but the lines
        # are what watch reads.
        gh = feeds(
            comments=[{**comment(0, "x", "a"), "id": "8\u00000"}, {**comment(0, "x", "b"), "id": [1]}],
        )
        rc, out, _ = self.run_poll(gh)
        self.assertEqual(rc, 0)
        self.assertIn(f"items:  summary:80:-:{BOT}:-", out)
        self.assertIn("--- summary id=8\u00000 ", out)
        self.assertTrue(out.endswith("watermark: 0,[\n  1\n],0\n"), out)

    def test_a_feed_that_did_not_answer_is_exit_3(self) -> None:
        gh = feeds()
        gh.down.add("repos/o/r/issues/7/comments?per_page=100")
        rc, out, err = self.run_poll(gh)
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("feed(s): summary after 1 attempts each", err)


# --- rounds ---------------------------------------------------------------------------------------


class Rounds(unittest.TestCase):
    def count(self, reviews: Sequence[Json], comments: Sequence[Json] | None = None, gap: int = 900,
              icap: int | None = None, rcap: int | None = None) -> str:
        gh = feeds(reviews=reviews, comments=comments)
        got = state.review_rounds(ctx(gh), "7", gap, icap, rcap)
        return f"{got.token()}|{got.detail}"

    def test_bursts_by_head_and_gap(self) -> None:
        r = self.count([
            review(1, "aaaa", "2026-09-01T10:00:00Z"),
            review(2, "aaaa", "2026-09-01T10:00:03Z"),
            review(3, "aaaa", "2026-09-01T10:40:00Z"),
            review(4, "bbbb", "2026-09-01T11:00:00Z", st="CHANGES_REQUESTED"),
            review(5, "cccc", "2026-09-01T12:00:00Z", st="APPROVED"),
        ])
        self.assertEqual(r, f"3|3 round(s) of {REV} findings over 2 head(s)")

    def test_a_comment_quoting_a_truncated_sha_joins_its_burst(self) -> None:
        r = self.count([review(1, "aaaa1111", "2026-09-01T10:00:00Z")],
                       [comment(9, "2026-09-01T10:00:05Z", "**Reviewed commit:** `aaaa111`")])
        self.assertTrue(r.startswith("1|"))

    def test_caps_count_as_of_a_watermark(self) -> None:
        reviews = [review(1, "aaaa", "2026-09-01T10:00:00Z"), review(2, "bbbb", "2026-09-01T11:00:00Z")]
        self.assertTrue(self.count(reviews, rcap=1).startswith("1|"))
        self.assertTrue(self.count(reviews).startswith("2|"))

    def test_a_date_that_does_not_parse_is_unknown(self) -> None:
        self.assertEqual(self.count([review(1, "aaaa", "yesterday")]),
                         "unknown|the reviews feed did not parse")

    def test_an_unreadable_head_tally_is_a_question_mark_not_a_number(self) -> None:
        # The tally reads nothing the count did not read first, so no feed breaks it alone; the
        # shell suite broke the shell's program by name until the shell half was retired.
        reviews = [review(1, "aaaa", "2026-09-01T10:00:00Z"), review(2, "bbbb", "2026-09-01T11:00:00Z")]
        self.assertEqual(self.count(reviews), f"2|2 round(s) of {REV} findings over 2 head(s)")
        with mock.patch.object(state, "unique", side_effect=jq.JqError("broken on purpose")):
            self.assertEqual(self.count(reviews), f"2|2 round(s) of {REV} findings over ? head(s)")

    def test_round_1s_size_is_its_reviews_top_level_inline_comments(self) -> None:
        # ludics-lite#650: two reviews in round 1's burst, one with a thread reply that is no finding;
        # round 2's comments are not read.
        gh = feeds(reviews=[review(1, "aaaa", "2026-09-01T10:00:00Z"), review(2, "aaaa", "2026-09-01T10:00:03Z"),
                            review(3, "bbbb", "2026-09-01T11:00:00Z")])
        finding: Json = {"id": 50, "body": "P2"}
        reply: Json = {"id": 51, "body": "ok", "in_reply_to_id": 50}
        first: list[Json] = [finding, finding, reply]
        second: list[Json] = [finding] * 3
        later: list[Json] = [finding] * 40
        gh.answers["repos/o/r/pulls/7/reviews/1/comments?per_page=100"] = first
        gh.answers["repos/o/r/pulls/7/reviews/2/comments?per_page=100"] = second
        gh.answers["repos/o/r/pulls/7/reviews/3/comments?per_page=100"] = later
        got = state.review_rounds(ctx(gh), "7", 900, first=True)
        self.assertEqual((got.token(), got.first_token()), ("2", "5"))
        self.assertNotIn("repos/o/r/pulls/7/reviews/3/comments?per_page=100", gh.calls)
        self.assertIsNone(state.review_rounds(ctx(gh), "7", 900).first, "not read unless asked")

    def test_round_1s_size_is_unknown_when_unread_and_zero_with_no_rounds(self) -> None:
        gh = feeds(reviews=[review(1, "aaaa", "2026-09-01T10:00:00Z")])
        gh.down.add("repos/o/r/pulls/7/reviews/1/comments?per_page=100")
        got = state.review_rounds(ctx(gh), "7", 900, first=True)
        self.assertEqual((got.token(), got.first_token()), ("1", "unknown"))
        idless = {k: v for k, v in review(1, "aaaa", "2026-09-01T10:00:00Z").items() if k != "id"}
        got = state.review_rounds(ctx(feeds(reviews=[idless])), "7", 900, first=True)
        self.assertEqual(got.first_token(), "unknown", "a review with no numeric id is not counted as empty")
        self.assertEqual(state.review_rounds(ctx(feeds()), "7", 900, first=True).first_token(), "0")
        # A comment-only round 1 counts no inline findings: the size is a lower bound.
        only = feeds(comments=[comment(9, "2026-09-01T10:00:00Z", "**Reviewed commit:** `aaaa111`")])
        self.assertEqual(state.review_rounds(ctx(only), "7", 900, first=True).first_token(), "0")

    def test_the_confirm_round_is_counted_off_the_comments_feed_the_count_read(self) -> None:
        """ludics#1543: the PR's confirm checkpoint posts, read off the same comments feed (no read
        of its own, so inside the polling budget). At-open posts, plain comments and a heading that
        does not read are not confirms; it is only read when asked, like ``first``."""
        footer = "\n\n(Posted by the wave coordinator, Astra review checkpoint)"
        posts = [comment(1, "2026-09-01T10:00:00Z", "### Review checkpoint (at-open): head abcdef12\n\nVERDICT: blocking (1 blocking, 0 suggestions)" + footer, "me"),
                 comment(2, "2026-09-01T11:00:00Z", "### Review checkpoint (confirm): head abcdef12\n\nVERDICT: blocking (1 blocking, 0 suggestions)" + footer, "me"),
                 comment(3, "2026-09-01T12:00:00Z", "### Review checkpoint (confirm, measurement): head " + "ab" * 20 + "\n\nVERDICT: clean" + footer, "me"),
                 comment(4, "2026-09-01T13:00:00Z", "### Review checkpoint (confirm): head ABCDEF12\n\nVERDICT: clean" + footer, "me"),
                 comment(5, "2026-09-01T14:00:00Z", "### Review checkpoint (confirm): head abcdef12\n\nVERDICT: clean", "me")]
        gh = feeds(comments=posts)
        got = state.review_rounds(ctx(gh), "7", 900, first=True)
        self.assertEqual(got.confirms_token(), "2", "the confirm and the measurement confirm; not the at-open, an unread heading, or no footer")
        self.assertEqual(gh.calls.count("repos/o/r/issues/7/comments?per_page=100"), 1, "one read of the comments, the count's")
        self.assertIsNone(state.review_rounds(ctx(gh), "7", 900).confirms, "not read unless asked")
        self.assertEqual(state.review_rounds(ctx(feeds()), "7", 900, first=True).confirms_token(), "0")
        unread = feeds(comments=[{"id": 9, "user": {"login": "me"}, "created_at": "2026-09-01T10:00:00Z", "body": None}])
        self.assertEqual(state.review_rounds(ctx(unread), "7", 900, first=True).confirms_token(), "unknown")
        down = feeds()
        down.down.add("repos/o/r/issues/7/comments?per_page=100")
        self.assertEqual(state.review_rounds(ctx(down), "7", 900, first=True).confirms_token(), "unknown",
                         "an unread feed is unknown, never 0")
        self.assertEqual(down.calls.count("repos/o/r/issues/7/comments?per_page=100"), 1, "and a failed read is not re-sent")
        self.assertEqual(state.confirm_posts({"message": "Not Found"}), None)

    def test_the_confirm_round_survives_a_count_that_failed(self) -> None:
        """The confirm round is the comments feed's alone: a reviews read that failed, a substantive
        check that could not be made, or a parse that failed leaves it known (the checkpoint's
        confirm finding on #1584), the feed read once each time."""
        footer = "\n\n(Posted by the wave coordinator, Astra review checkpoint)"
        confirms = [comment(i, "2026-09-01T11:00:00Z", "### Review checkpoint (confirm): head abcdef12\n\nVERDICT: clean" + footer, "me")
                    for i in (1, 2, 3)]
        reviews_down = feeds(comments=confirms)
        reviews_down.down.add("repos/o/r/pulls/7/reviews?per_page=100")
        empty = review(1, "aaaa", "2026-09-01T10:00:00Z", body="")
        unsubstantive = feeds(comments=confirms, reviews=[empty])
        unsubstantive.down.add("repos/o/r/pulls/7/reviews/1/comments?per_page=100")
        unparsed = feeds(comments=confirms, reviews=[review(1, "aaaa", "yesterday")])
        for name, gh in (("reviews read failed", reviews_down), ("not substantive", unsubstantive), ("parse failed", unparsed)):
            with self.subTest(name):
                got = state.review_rounds(ctx(gh), "7", 900, first=True)
                self.assertEqual((got.token(), got.confirms_token()), ("unknown", "3"))
                self.assertEqual(gh.calls.count("repos/o/r/issues/7/comments?per_page=100"), 1)

    def test_rounds_line(self) -> None:
        self.assertEqual(rounds.rounds_line("2|d", 12), ("review rounds with findings: 2 of 12 (d)", 0))
        self.assertEqual(rounds.rounds_line("2|d", None)[1], 0)
        self.assertEqual(rounds.rounds_line("13|d", 12)[1], 1)
        self.assertEqual(rounds.rounds_line("unknown|why", 12)[1], 3)
        self.assertEqual(rounds.count_token("unknown|why"), "unknown")
        self.assertEqual(rounds.count_token("4|x"), "4")


# --- status ---------------------------------------------------------------------------------------


class StatusState(unittest.TestCase):
    def test_idle_on_a_review_of_the_head(self) -> None:
        st = run_state(feeds(reviews=[review(5, HEAD, "2026-09-01T00:00:00Z")]))
        self.assertEqual(st.tok, "idle", st.line())
        self.assertEqual(st.merge, "clean")

    def test_a_thumbs_up_is_an_approval_and_the_gate_reads_the_threads(self) -> None:
        gh = feeds(reactions=[reaction("+1", iso(30))], head_at=iso(3600),
                   threads=[{"isResolved": False, "path": "a b.sh",
                             "comments": {"nodes": [{"fullDatabaseId": "4095735704",
                                                     "author": {"login": "codex"}}]}}])
        st = run_state(gh)
        self.assertEqual(st.line(), f"approved|-|clean|👍 from {REV}")
        self.assertEqual(gated(gh, st).line(),
                         f"unresolved|-|clean|1|👍 from {REV}|4095735704 by codex on a\\ b.sh")

    def test_a_live_eyes_is_reviewing_and_an_old_one_stalled(self) -> None:
        self.assertEqual(run_state(feeds(reactions=[reaction("eyes", iso(60))])).tok, "reviewing")
        self.assertEqual(run_state(feeds(reactions=[reaction("eyes", iso(9999))])).tok, "stalled")

    def test_a_feed_that_did_not_answer_is_unknown(self) -> None:
        gh = feeds()
        gh.down.add("repos/o/r/issues/7/reactions?per_page=100")
        self.assertTrue(run_state(gh).line().startswith("unknown|-|-|the reactions API did not answer (gh: HTTP 503"))

    def test_a_shape_a_read_cannot_take_is_unknown(self) -> None:
        st = run_state(feeds(comments=[{**comment(1, "2026-09-01T00:00:00Z", "x"), "body": 7}]))
        # The head is read after the feeds, so no mergeability rides on this line yet.
        self.assertEqual(st.line(), "unknown|-|-|the comments feed did not parse")

    def test_a_pending_request_is_nudged(self) -> None:
        st = run_state(feeds(comments=[comment(9, iso(30), "@codex review", login="me")]), 1)
        self.assertEqual(st.tok, "nudged", st.line())
        self.assertEqual(state.status_line(st, "o/r", "7").split(" — ")[0], "review EXPECTED but not started")

    def test_an_earlier_head_s_request_is_not_pending(self) -> None:
        """ludics#1443, PR #1400's comment list: to a watch with no watermark at all, a request
        older than the head's arrival was an earlier head's, as ``nudge_read`` reads it."""
        asked = comment(7216797972, "2026-11-27T11:12:04Z", "@codex review", login="me")
        created = "2026-11-27T11:09:49Z"

        def read(gh: FakeGh, nudge_after: int = 0, no_watermark: bool = True, seen: str = "") -> str:
            c = ctx(gh, nudge_after)
            c.no_watermark = no_watermark
            if seen:
                c.earliest_seen[HEAD] = jq.fromdateiso8601(seen)
            with contextlib.redirect_stderr(io.StringIO()):
                return state.status_state(c, "7").tok

        gh = feeds(comments=[asked], created=created, head_at="2026-11-27T11:15:53Z")
        self.assertEqual(read(gh), "expected", "no watermark: an earlier head's request")
        self.assertEqual(run_nudge(gh), state.NudgeClear(HEAD), "and the watch's own read agrees")
        self.assertEqual(read(gh, no_watermark=False), "nudged",
                         "a supplied watermark with a zero issue cursor keeps the request above it")
        self.assertEqual(read(gh, 1, no_watermark=False), "nudged", "and so does any supplied watermark")
        early = feeds(comments=[asked], created=created, head_at="2026-11-27T11:10:30Z")
        self.assertEqual(read(early), "nudged", "control: a request after the head's commit is pending on it")
        self.assertEqual(read(feeds(comments=[asked], created="", head_at="")), "nudged",
                         "an arrival that does not read keeps the request pending")
        # The local review of #1443: a head the watch saw at 11:11:00Z, pushed away and back since,
        # cannot disown a request made on it at 11:12:04Z.
        self.assertEqual(read(gh, seen="2026-11-27T11:11:00Z"), "nudged",
                         "the floor is capped at when the head was first seen")

    def test_the_initialization_failure_names_its_head(self) -> None:
        body = ("Codex Review: Something went wrong. Try again later by commenting “@codex review”.\n\n"
                f"```\nProvided git ref {HEAD} does not exist\n```")
        st = run_state(feeds(comments=[comment(1, "2026-09-01T01:00:00Z", body)]))
        self.assertEqual(st.tok, "failed", st.line())
        self.assertEqual(st.detail.split("|")[:2], ["aaaaaaa", "git"])

    def test_the_initialization_failure_after_a_request_on_the_head_is_again(self) -> None:
        """ludics-lite#792: a request on the head before the failure makes it ``-again`` (handed
        back by ``watch``); one after it has answered it; one before the head arrived is not on it."""
        git = ("Codex Review: Something went wrong. Try again later by commenting “@codex review”.\n\n"
               f"```\nProvided git ref {HEAD} does not exist\n```")
        env = ("To use Codex here, [create an environment for this repo]"
               "(https://chatgpt.com/codex/cloud/settings/environments).")
        for body, kind in ((git, "git"), (env, "env")):
            with self.subTest(kind):
                fail = comment(2, "2026-09-01T01:00:00Z", body)
                first = run_state(feeds(comments=[fail]))
                self.assertEqual(first.detail.split("|")[1], kind, first.line())
                self.assertIn("`watch` posts it itself", state.status_line(first, "o/r", "7"))
                asked = comment(1, "2026-09-01T00:30:00Z", "@codex review", login="me")
                again = run_state(feeds(comments=[asked, fail]))
                self.assertEqual(again.tok, "failed", again.line())
                self.assertEqual(again.detail.split("|")[1], f"{kind}-again", again.line())
                line = state.status_line(again, "o/r", "7")
                self.assertIn("AGAIN", line)
                self.assertNotIn("`watch` posts it itself", line)
                self.assertEqual("push a new head" in line, kind == "git", line)
                self.assertEqual("maintainer's to set up" in line, kind == "env", line)
                early = run_state(feeds(comments=[asked, fail], head_at="2026-09-01T00:45:00Z"))
                self.assertEqual(early.detail.split("|")[1], kind, "a request before the head arrived")
                later = comment(3, "2026-09-01T01:30:00Z", "@codex review", login="me")
                answered = run_state(feeds(comments=[fail, later]))
                self.assertEqual(answered.tok, "expected", answered.line())


    def test_a_failure_on_a_returning_head_counts_the_request_made_at_its_first_sight(self) -> None:
        """ludics#1623's local review: a head pushed away and back is dated by its newest push, but
        a request made on it since the watch first saw it is still its one, so a failure after it is
        ``-again`` and the watch posts no second."""
        env = ("To use Codex here, [create an environment for this repo]"
               "(https://chatgpt.com/codex/cloud/settings/environments).")
        head_row = ("<!-- codex-pull-request-review-summary -->\n| 📝 **Code Review** | {} "
                    '<relative-time datetime="2026-09-01T01:00:00Z">x</relative-time> | {} | New commits |')
        asked = comment(1, "2026-09-01T00:30:00Z", "@codex review", login="me")
        for name, body in (
            ("failed row", head_row.format("⚠️ **Failed**", f"`{HEAD[:7]}`")),
            ("commitless row", head_row.format("✅ **Completed**", "—") + (
                '\n<!-- codex-review-state:v1 {"code_review":{"commit_sha":null,"has_any_findings":null,'
                '"has_unresolved_findings":null,"status":"completed"}} -->')),
            ("environment", env),
        ):
            with self.subTest(name):
                gh = feeds(comments=[asked, comment(2, "2026-09-01T01:00:00Z", body)],
                           pushed_at="2026-09-01T00:45:00Z")
                kinds: list[str] = []
                for seen in (None, "2026-09-01T00:10:00Z"):
                    c = ctx(gh)
                    if seen:
                        c.earliest_seen[HEAD] = jq.fromdateiso8601(seen)
                    with contextlib.redirect_stderr(io.StringIO()):
                        st = state.status_state(c, "7")
                    self.assertEqual(st.tok, "failed", st.line())
                    kinds.append(st.detail.split("|")[1])
                self.assertFalse(kinds[0].endswith("-again"), f"control: not seen before its push {kinds}")
                self.assertTrue(kinds[1].endswith("-again"), kinds)


def run_nudge(gh: FakeGh) -> state.NudgeRead:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        return state.nudge_read(ctx(gh), "7")


class NudgeRead(unittest.TestCase):
    """``nudge_read``: what bars the watch's automatic request on the head (ludics-lite#570)."""

    def test_nothing_standing_is_clear(self) -> None:
        self.assertEqual(run_nudge(feeds(reviews=[review(5, "b" * 40, iso(600))])), state.NudgeClear(HEAD),
                         "a review of another head stands for nothing here")

    def test_a_request_since_the_head_arrived_is_the_record(self) -> None:
        asked = comment(9, iso(30), "@codex review", login="me")
        read = run_nudge(feeds(comments=[asked], head_at=iso(600), created=iso(9000)))
        self.assertIsInstance(read, state.NudgeBarred)
        assert isinstance(read, state.NudgeBarred)
        self.assertTrue(read.asked, read.why)
        self.assertIn("already stands on head aaaaaaa", read.why)
        self.assertEqual(run_nudge(feeds(comments=[asked], head_at=iso(10), created=iso(9000))),
                         state.NudgeClear(HEAD), "a request older than the head's commit was an earlier head's")
        self.assertEqual(run_nudge(feeds(comments=[asked], head_at=iso(600), created=iso(10))),
                         state.NudgeClear(HEAD), "and so is one older than the PR")
        unread = run_nudge(feeds(comments=[asked], head_at="", created=""))
        self.assertIsInstance(unread, state.NudgeBarred, "with no readable arrival every request counts")
        quoted = comment(9, iso(30), "Thanks; @codex review was asked for earlier", login="me")
        self.assertIsInstance(run_nudge(feeds(comments=[quoted], head_at=iso(600))), state.NudgeBarred,
                              "a quoted summon is a summon to the connector")
        for at in (None, 7, "", "0broken", "2026-10-12 16:00:00"):
            undated = {**comment(9, iso(30), "@codex review", login="me"), "created_at": at}
            self.assertIsInstance(run_nudge(feeds(comments=[undated], head_at=iso(600))), state.NudgeBarred,
                                  f"a request with no readable time ({at!r}) is still a request")
        mine = comment(9, iso(30), "@codex review")
        self.assertEqual(run_nudge(feeds(comments=[mine], head_at=iso(600))), state.NudgeClear(HEAD),
                         "the reviewer's own words are not a request")

    def test_the_arrival_is_the_push_and_never_the_commit_s_date(self) -> None:
        """ludics#1623: a request is the head's or an earlier one's by when the head was pushed, on
        GitHub's clock. A push that does not read leaves the PR's creation, which can only count
        more requests."""
        asked = comment(9, iso(300), "@codex review", login="me")

        def read(gh: FakeGh) -> state.NudgeRead:
            return run_nudge(gh)

        ahead = feeds(comments=[asked], head_at=iso(100), pushed_at=iso(400), created=iso(9000))
        self.assertIsInstance(read(ahead), state.NudgeBarred, "pushed before the request, dated after it")
        late = feeds(comments=[asked], head_at=iso(4000), pushed_at=iso(200), created=iso(9000))
        self.assertEqual(read(late), state.NudgeClear(HEAD), "committed long before the request, pushed after it")
        update: dict[str, Json] = {"after": HEAD, "timestamp": iso(200)}
        log = PUSH_LOG
        cases: list[tuple[str, list[Json], bool]] = [
            ("control", [update], True),
            ("fraction", [{**update, "timestamp": iso(200).replace("Z", ".25Z")}], True),
            ("no update", [], False),
            ("a newer update of the branch", [{**update, "after": "b" * 40}], False),
            ("a deleted branch", [{**update, "after": "0" * 40}], False),
            ("no timestamp", [{"after": HEAD}], False),
            ("another shape", [{**update, "timestamp": "yesterday"}], False),
        ]
        for name, answer, clear in cases:
            with self.subTest(name):
                gh = feeds(comments=[asked], head_at=iso(100), created=iso(9000))
                gh.answers[log] = answer
                got = read(gh)
                if clear:
                    self.assertEqual(got, state.NudgeClear(HEAD))
                else:
                    assert isinstance(got, state.NudgeBarred), name
                    self.assertIn("when the head was pushed does not read", got.why)
        gone = feeds(comments=[asked], head_at=iso(100), created=iso(9000))
        gone.answers["repos/o/r/pulls/7"] = {"head": {"sha": HEAD, "ref": "topic", "repo": None},
                                             "mergeable_state": "clean", "created_at": iso(9000)}
        self.assertIsInstance(read(gone), state.NudgeBarred, "a head whose repository is gone has no log")
        fork = feeds(comments=[asked], head_at=iso(100), created=iso(9000))
        fork.answers["repos/o/r/pulls/7"] = {"head": {"sha": HEAD, "ref": "a#b/c", "repo": {"full_name": "f/r"}},
                                             "mergeable_state": "clean", "created_at": iso(9000)}
        fork.answers["repos/f/r/activity?ref=refs/heads/a%23b/c&per_page=1"] = [update]
        self.assertEqual(read(fork), state.NudgeClear(HEAD), "the head repository's log, its branch encoded")

    def test_the_record_s_floor_is_capped_at_the_head_s_first_sight(self) -> None:
        """ludics#1539: ``watch`` nudges a ``nudged`` head when this read is CLEAR, so a head
        pushed away and back, its newest push past when the watch first saw it, cannot disown a
        request made on it after that sight, as ``status_state``'s floor cannot (ludics#1443)."""
        asked = comment(9, iso(30), "@codex review", login="me")
        gh = feeds(comments=[asked], head_at=iso(10), created=iso(9000))
        self.assertEqual(run_nudge(gh), state.NudgeClear(HEAD), "uncapped: the push is the floor")
        c = ctx(gh)
        c.earliest_seen[HEAD] = NOW - 60
        with contextlib.redirect_stderr(io.StringIO()):
            read = state.nudge_read(c, "7")
        self.assertIsInstance(read, state.NudgeBarred, "the head was seen before the request")
        assert isinstance(read, state.NudgeBarred)
        self.assertTrue(read.asked, read.why)

    def test_the_reviewers_word_on_the_head_bars_it(self) -> None:
        for name, gh in (
            ("review", feeds(reviews=[review(5, HEAD, iso(60))])),
            ("verdict", feeds(comments=[comment(5, iso(60), f"Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:7]}`")])),
            ("unread row", feeds(comments=[comment(5, iso(60), (
                "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
                "| 📝 **Code Review** | ✅ **Completed** at some point | aaaaaaa | New commits |"))])),
            ("row in another shape", feeds(comments=[comment(5, iso(60), (
                "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
                f"| 📝 **Code Review** | ⏭️ **Skipped** <relative-time datetime=\"{iso(60)}\">x</relative-time> | `{HEAD[:7]}` | New commits |"))])),
            ("completed row", feeds(comments=[comment(5, iso(60), (
                "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
                f"| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{iso(60)}\">x</relative-time> | `{HEAD[:7]}` | New commits |"))])),
        ):
            with self.subTest(name):
                read = run_nudge(gh)
                self.assertIsInstance(read, state.NudgeBarred)
                assert isinstance(read, state.NudgeBarred)
                self.assertFalse(read.asked, read.why)
                if name != "unread row":
                    self.assertIn("aaaaaaa", read.why)

    def test_a_request_made_after_the_reviewer_s_word_is_what_stands(self) -> None:
        for status in ("✅ **Completed**", "⚠️ **Failed**"):
            word = comment(5, iso(300), (
                "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
                f"| 📝 **Code Review** | {status} <relative-time datetime=\"{iso(300)}\">x</relative-time> | `{HEAD[:7]}` | New commits |"))
            for asked_at, stands in ((400, "word"), (300, "word"), (200, "request")):
                with self.subTest(status=status, asked_at=asked_at):
                    asked = comment(9, iso(asked_at), "@codex review", login="me")
                    read = run_nudge(feeds(comments=[word, asked], head_at=iso(600), created=iso(9000)))
                    assert isinstance(read, state.NudgeBarred)
                    self.assertEqual(bool(read.asked), stands == "request", read.why)
                    self.assertIn("already stands" if stands == "request" else "summary marks", read.why)

    def test_the_newest_of_the_reviewer_s_words_is_compared_with_the_request(self) -> None:
        """Review of #1998: findings, a request, then a Completed row, each on the head."""
        found = review(600, HEAD, iso(500))
        done = comment(5, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f"| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{iso(100)}\">x</relative-time> | `{HEAD[:7]}` | New commits |"))
        for asked_at, why in ((300, "marks head aaaaaaa's Code Review completed"), (50, "already stands")):
            with self.subTest(asked_at):
                asked = comment(9, iso(asked_at), "@codex review", login="me")
                read = run_nudge(feeds(comments=[done, asked], reviews=[found],
                                       head_at=iso(900), created=iso(9000)))
                assert isinstance(read, state.NudgeBarred)
                self.assertIn(why, read.why)

    def test_a_thumb_since_the_push_bars_it_whatever_the_commit_s_date(self) -> None:
        """Review of #1998: the state approves no 👍 it cannot date after the push, and one from the
        push on may still be this head's, which a request would clear."""
        for name, plus, summary, barred in (
            ("since the push", 400, "", True), ("in its second", 500, "", True), ("before it", 600, "", False),
            ("another head's, by the summary", 400, "b" * 7, False),
        ):
            with self.subTest(name):
                comments: list[Json] = [] if not summary else [comment(5, iso(450), (
                    "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
                    f"| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{iso(450)}\">x</relative-time> | `{summary}` | New commits |"))]
                read = run_nudge(feeds(reactions=[reaction("+1", iso(plus))], comments=comments,
                                       head_at=iso(300), pushed_at=iso(500), created=iso(9000)))
                if barred:
                    assert isinstance(read, state.NudgeBarred)
                    self.assertIn("a request would clear it", read.why)
                    self.assertFalse(read.asked)
                else:
                    self.assertEqual(read, state.NudgeClear(HEAD))

    def test_a_thumb_approves_only_after_a_push_read_as_it_does(self) -> None:
        """ludics#2034: with no summary row, a 👍 is dated by the push, never by the commit; and a
        push the watch kept from an earlier round is read again before it approves."""
        for name, plus, pushed, kept, want in (
            ("after the push", 400, iso(500), None, "approved"),
            ("before it", 600, iso(500), None, "expected"),
            ("in its second", 500, iso(500), None, "expected"),
            ("the push unread", 400, "yesterday", None, "expected"),
            ("no time of its own", None, iso(500), None, "expected"),
            ("a kept push that stands", 400, iso(500), iso(500), "approved"),
            ("a kept push the head has come back since", 400, iso(300), iso(500), "expected"),
            ("a kept push that no longer reads", 400, "yesterday", iso(500), "expected"),
        ):
            with self.subTest(name):
                at = "z" if plus is None else iso(plus)
                gh = feeds(reactions=[reaction("+1", at)], head_at=iso(450), pushed_at=pushed, created=iso(9000))
                c = ctx(gh)
                if kept is not None:
                    c.pushed[HEAD] = kept
                with contextlib.redirect_stderr(io.StringIO()):
                    got = state.status_state(c, "7")
                self.assertEqual(got.tok, want, got.detail)
                self.assertEqual("does not read" in got.detail, pushed == "yesterday" or plus is None, got.detail)
                self.assertEqual(gh.calls.count(PUSH_LOG), 1)
                self.assertNotIn(f"repos/o/r/commits/{HEAD}", gh.calls)

    def test_only_a_completed_row_gives_the_head_a_thumb_without_the_push(self) -> None:
        """ludics#2101: a row naming the head gave it the 👍 whatever the row said. What each row
        answers over a 👍 from before the head's push, from after it, and under an unread push.

        Unresolved findings on the head's own record outrank a 👍 of any time (ludics#2193): a clean
        rerun on the same head rewrote the record two seconds before its 👍 (lukstafi/ludics#2098's
        3c6591a, 2026-12-25), so a 👍 beside such a record is an earlier head's, landing late."""
        def record(status: str, unresolved: bool | None) -> str:
            return "<!-- codex-review-state:v1 " + json.dumps({"code_review": {
                "commit_sha": HEAD, "has_any_findings": unresolved, "has_unresolved_findings": unresolved,
                "status": status}}) + " -->\n"

        done, failed = "✅ **Completed**", "⚠️ **Failed**"
        for name, status, rec, commit, before, after, unread in (
            ("Completed, no record", done, "", HEAD[:7], "approved", "approved", "approved"),
            ("Completed clean", done, record("completed", False), HEAD[:7], "approved", "approved", "approved"),
            ("Completed, no findings recorded", done, record("completed", None), HEAD[:7],
             "failed", "approved", "expected"),
            ("Completed, findings unresolved", done, record("completed", True), HEAD[:7],
             "expected", "expected", "expected"),
            ("Completed in another shape", "✅ Completed", "", HEAD[:7], "expected", "approved", "expected"),
            ("Completed naming no commit", done, record("completed", None).replace(f'"{HEAD}"', "null"), "",
             "failed", "approved", "expected"),
            ("Failed", failed, "", HEAD[:7], "failed", "approved", "expected"),
            ("Skipped", "⏭️ **Skipped**", "", HEAD[:7], "expected", "approved", "expected"),
            ("a word not known", "🌀 **Queued**", "", HEAD[:7], "expected", "approved", "expected"),
            # Newer than the 👍, it is the round in flight whoever's the 👍 is.
            ("Running", "🔄 **Running**", "", HEAD[:7], "reviewing", "reviewing", "reviewing"),
            # The app has not taken the head up, so the 👍 is not the head's, whatever the word.
            ("Completed on another head", done, "", "b" * 7, "expected", "expected", "expected"),
            ("Failed on another head", failed, "", "b" * 7, "expected", "expected", "expected"),
            ("Running on another head", "🔄 **Running**", "", "b" * 7, "expected", "expected", "expected"),
        ):
            row = comment(5, iso(100), (
                f"<!-- codex-pull-request-review-summary -->\n{rec}| Review | Status | Commit | Trigger |\n"
                f'| 📝 **Code Review** | {status} <relative-time datetime="{iso(100)}">x</relative-time>'
                f" | {f'`{commit}`' if commit else '—'} | New commits |"))
            for when, plus, pushed, want in (("before", 600, iso(500), before), ("after", 200, iso(500), after),
                                             ("unread", 600, "yesterday", unread)):
                with self.subTest(name, when=when):
                    gh = feeds(reactions=[reaction("+1", iso(plus))], comments=[row], head_at=iso(500),
                               pushed_at=pushed, created=iso(9000))
                    got = run_state(gh)
                    self.assertEqual(got.tok, want, got.detail)
                    if name in ("Completed, no record", "Completed clean"):
                        # The row gave it, not the push, nor the clean record's own arm further on.
                        self.assertEqual(got.detail, f"👍 from {REV}")
                        self.assertEqual(gh.calls.count(PUSH_LOG), 0)
                    if name == "Completed, findings unresolved":
                        self.assertIn(f"the 👍 at {iso(plus)} is no approval, since {REV}'s summary"
                                      " records unresolved findings for head aaaaaaa", got.detail)

    def test_unresolved_findings_and_a_review_of_the_head_leave_a_later_thumb_idle(self) -> None:
        """ludics#2193: the round's review in the feed too, the 👍 after both the push and it."""
        for unresolved, want in ((True, "idle"), (False, "approved")):
            with self.subTest(unresolved=unresolved):
                got = run_state(feeds(
                    reactions=[reaction("+1", iso(50))], reviews=[review(5, HEAD, iso(103))],
                    comments=[state_summary(1, iso(100), state_record(unresolved=unresolved))],
                    head_at=iso(500), created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)

    def test_unresolved_findings_on_the_head_outrank_a_verdict_comment_on_it(self) -> None:
        """Review of #2206: a clean round's verdict comment stays in the feed when a rerun on the same
        head finds something, and approved over the record, with a late 👍 or without one."""
        for said, late, eyes in ((300, None, None), (300, 50, None), (60, None, None), (300, None, 400)):
            for unresolved, want in ((True, "expected"), (False, "approved")):
                with self.subTest(said=said, late=late, eyes=eyes, unresolved=unresolved):
                    verdict = comment(2, iso(said), (
                        f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:10]}`"))
                    got = run_state(feeds(
                        reactions=[reaction(c, iso(at)) for c, at in (("+1", late), ("eyes", eyes)) if at],
                        comments=[verdict, state_summary(1, iso(100), state_record(unresolved=unresolved))],
                        head_at=iso(500), created=iso(9000)))
                    self.assertEqual(got.tok, want, got.detail)
                    if unresolved:
                        self.assertIn(f"the no-findings verdict at {iso(said)} is no approval, since {REV}'s"
                                      " summary records unresolved findings for head aaaaaaa", got.detail)
                        self.assertEqual("the 👍 at" in got.detail, late is not None, got.detail)

    def test_a_review_of_the_head_since_a_verdict_comment_on_it_outranks_it(self) -> None:
        """ludics#2232: with no state record to say so, a rerun's review of the same head approved
        over the earlier round's verdict comment, its findings in the review's body unseen."""
        other = "b" * 40
        for name, reviews, eyes, want in (
            ("since the verdict", [review(5, HEAD, iso(150))], None, "idle"),
            ("since the verdict, over an older 👀", [review(5, HEAD, iso(150))], 400, "idle"),
            # The two have no order there, so the verdict does not approve.
            ("in the verdict's second", [review(5, HEAD, iso(200))], None, "idle"),
            ("in it, with a fraction", [review(5, HEAD, iso(200)[:-1] + ".5Z")], None, "idle"),
            ("from before the verdict", [review(5, HEAD, iso(300))], None, "approved"),
            ("of another commit, since", [review(5, other, iso(150))], 400, "approved"),
            ("of the head, then of another", [review(5, HEAD, iso(150)), review(6, other, iso(120))], None, "idle"),
        ):
            with self.subTest(name):
                verdict = comment(2, iso(200), (
                    f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:10]}`"))
                got = run_state(feeds(reactions=[] if eyes is None else [reaction("eyes", iso(eyes))],
                                      comments=[verdict], reviews=reviews, head_at=iso(500), created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)
        # Nor does the verdict hide a review of its own second from an older 👍.
        for said, eyes, want in ((200, None, "idle"), (150, None, "idle"), (120, None, "approved"),
                                 (150, 50, "reviewing")):
            with self.subTest("under an older 👍", said=said, eyes=eyes):
                verdict = comment(2, iso(said), (
                    f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:10]}`"))
                raised = [] if eyes is None else [reaction("eyes", iso(eyes))]
                got = run_state(feeds(reactions=[reaction("+1", iso(400)), *raised], comments=[verdict],
                                      reviews=[review(5, HEAD, iso(150)[:-1] + ".5Z")], head_at=iso(500),
                                      created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)

    def test_a_findings_comment_on_the_head_counts_as_a_review_of_it(self) -> None:
        """ludics#2272: findings stamped with the head in a comment approved it under an older verdict
        comment, and with none it read as not reviewed, or as a failed run to request again."""
        def said(at: int, body: str, sha: str = HEAD, edited: int | None = None, id: int = 2) -> Json:
            word = comment(id, iso(at), f"Codex Review: {body}\n\n**Reviewed commit:** `{sha[:10]}`")
            return word if edited is None else {**word, "updated_at": iso(edited)}
        clean, two, other = "Didn't find any major issues.", "two issues.", "b" * 40
        verdict = said(200, clean, id=3)
        failed = comment(5, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f'| 📝 **Code Review** | ⚠️ **Failed** <relative-time datetime="{iso(100)}">x</relative-time>'
            f" | `{HEAD[:7]}` | New commits |"))
        done = {**failed, "body": str(failed["body"]).replace("⚠️ **Failed**", "✅ **Completed**")}
        for name, comments, plus, eyes, want in (
            ("since the verdict", [verdict, said(150, two)], None, None, "idle"),
            ("since it, over an older 👀", [verdict, said(150, two)], None, 400, "idle"),
            ("since it, under a newer 👀", [verdict, said(150, two)], None, 50, "reviewing"),
            # In one second the two have no order, whichever the feed lists first.
            ("in its second, listed after", [verdict, said(200, two)], None, None, "idle"),
            ("in its second, listed before", [said(200, two), verdict], None, None, "idle"),
            ("in its second, under an older 👍", [said(200, two), verdict], 400, None, "idle"),
            ("edited since it", [said(300, two, edited=150), verdict], None, None, "idle"),
            ("from before it", [said(300, two), verdict], None, None, "approved"),
            ("on another commit, since it", [verdict, said(150, two, other)], None, None, "approved"),
            ("with no verdict", [said(150, two)], None, None, "idle"),
            ("before a failed run", [said(150, two), failed], None, None, "idle"),
            ("on another commit, before one", [said(150, two, other), failed], None, None, "failed"),
            # An edit since the 👀 is a word since it: it ends the round, whatever the row says.
            ("edited since the 👀", [said(300, two, edited=60), verdict], None, 120, "idle"),
            ("edited since the row Completed", [said(300, two, edited=60), verdict, done], None, 120, "idle"),
            ("edited since the row Failed", [said(300, two, edited=60), verdict, failed], None, 120, "idle"),
            ("edited before the 👀", [said(300, two, edited=150), verdict], None, 120, "reviewing"),
            ("edited before a clean rerun", [said(300, two, edited=150), verdict, done], None, 120, "approved"),
            ("edited before a failed rerun", [said(300, two, edited=150), failed], None, 120, "failed"),
        ):
            with self.subTest(name):
                got = run_state(feeds(reactions=[reaction(c, iso(at)) for c, at in (("+1", plus), ("eyes", eyes)) if at],
                                      comments=comments, head_at=iso(500), created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)

    def test_a_later_review_of_another_commit_hides_no_review_of_the_head(self) -> None:
        """ludics#2272: only the newest review's commit was compared with the head."""
        mine, theirs = review(5, HEAD, iso(150)), review(6, "b" * 40, iso(120))
        request = comment(9, iso(130), "@codex review", login="me")
        for name, reviews, comments, want in (
            ("the head's, then another's", [mine, theirs], [], "idle"),
            ("both in one second", [mine, review(6, "b" * 40, iso(150))], [], "idle"),
            ("another's alone", [theirs], [], "expected"),
            ("a request between the two", [mine, theirs], [request], "nudged"),
        ):
            with self.subTest(name):
                got = run_state(feeds(comments=comments, reviews=reviews, head_at=iso(500), created=iso(9000)), 8)
                self.assertEqual(got.tok, want, got.detail)
                if want == "idle":
                    self.assertEqual(got.detail, f"{REV} reviewed head aaaaaaa at {iso(150)}")

    def test_an_older_thumb_hides_no_rerun_after_findings(self) -> None:
        """ludics#2272: the 👍 path returned on findings newer than the 👍 with a newer 👀 unread. The
        rerun is over once its row on the head ends or the reviewer speaks, and nothing approves there."""
        clean = "Codex Review: Didn't find any major issues."
        def row(status: str, sha: str) -> Json:
            return comment(5, iso(100), (
                "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
                f'| 📝 **Code Review** | {status} <relative-time datetime="{iso(100)}">x</relative-time>'
                f" | `{sha[:7]}` | Manual request |"))
        done, broke = "✅ **Completed**", "⚠️ **Failed**"
        for name, eyes, comments, later, want in (
            ("a newer 👀", 50, [], [], "reviewing"),
            ("an older 👀", 200, [], [], "idle"),
            ("one in the findings' second", 150, [], [], "idle"),
            ("a newer 👀 than the row's end", 50, [row(done, HEAD)], [], "reviewing"),
            ("the row Completed since", 120, [row(done, HEAD)], [], "idle"),
            ("the row Failed since", 120, [row(broke, HEAD)], [], "idle"),
            ("a receipt since", 120, [comment(2, iso(60), clean)], [], "idle"),
            ("a findings comment edited since", 120, [{**comment(2, iso(300), (
                f"Codex Review: two issues.\n\n**Reviewed commit:** `{HEAD[:10]}`")), "updated_at": iso(60)}], [],
             "idle"),
            ("a review of another commit since", 120, [], [review(6, "b" * 40, iso(60))], "idle"),
        ):
            for plus in (400, 600):
                with self.subTest(name, plus=plus):
                    got = run_state(feeds(reactions=[reaction("+1", iso(plus)), reaction("eyes", iso(eyes))],
                                          comments=comments, reviews=[review(5, HEAD, iso(150)), *later],
                                          head_at=iso(500), created=iso(9000)))
                    self.assertEqual(got.tok, want, got.detail)
                    # No rerun: the line is the findings', as it was.
                    self.assertEqual("posted findings for head aaaaaaa at" in got.detail, want == "idle", got.detail)
        # Findings in a verdict's second stand as findings alone do, whichever the feed lists first.
        def said(id: int, body: str) -> Json:
            return comment(id, iso(150), f"Codex Review: {body}\n\n**Reviewed commit:** `{HEAD[:10]}`")
        two, none = said(2, "two issues."), said(3, "Didn't find any major issues.")
        for status, eyes, want in ((done, 120, "idle"), (broke, 120, "idle"), (done, 50, "reviewing"),
                                   (broke, 50, "reviewing")):
            for name, comments, reviews in (("verdict last", [two, none], []), ("findings last", [none, two], []),
                                            ("a review", [none], [review(5, HEAD, iso(150))])):
                with self.subTest("in one second", status=status, eyes=eyes, listed=name):
                    got = run_state(feeds(reactions=[reaction("+1", iso(400)), reaction("eyes", iso(eyes))],
                                          comments=[*comments, row(status, HEAD)], reviews=reviews,
                                          head_at=iso(500), created=iso(9000)))
                    self.assertEqual(got.tok, want, got.detail)
        # With the comments unread, whether the rerun ended is not known, and the findings stand.
        unread = feeds(reactions=[reaction("+1", iso(400)), reaction("eyes", iso(50))],
                       reviews=[review(5, HEAD, iso(150))], head_at=iso(500), created=iso(9000))
        unread.down = {endpoint for endpoint in unread.answers if "issues/7/comments" in endpoint}
        self.assertTrue(unread.down)
        self.assertEqual(run_state(unread).tok, "idle")
        # Up longer than a round takes, it is the stall it is with no 👍.
        got = run_state(feeds(reactions=[reaction("+1", iso(4000)), reaction("eyes", iso(3000))],
                              reviews=[review(5, HEAD, iso(3500))], head_at=iso(5000), created=iso(9000)))
        self.assertEqual(got.tok, "stalled", got.detail)

    def test_an_earlier_head_s_thumb_over_an_older_eyes_leaves_the_run_failed(self) -> None:
        """ludics#2174: the 👀 bounds the run, and an earlier head's 👍 after it is no word of the
        reviewer's inside it. One that may be this head's still is."""
        row = comment(5, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f'| 📝 **Code Review** | ⚠️ **Failed** <relative-time datetime="{iso(100)}">x</relative-time>'
            f" | `{HEAD[:7]}` | New commits |"))
        for name, plus, pushed, reviews, want in (
            ("before the push", 600, iso(500), [], "failed"),
            ("in the push's second", 500, iso(500), [], "expected"),
            ("the push unread", 600, "yesterday", [], "expected"),
            ("an earlier head's review since the 👀 too", 600, iso(500), [review(5, "b" * 40, iso(700))], "failed"),
        ):
            with self.subTest(name):
                got = run_state(feeds(reactions=[reaction("eyes", iso(900)), reaction("+1", iso(plus))],
                                      comments=[row], reviews=reviews, head_at=iso(500), pushed_at=pushed,
                                      created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)
                if want == "failed":
                    self.assertIn(f"no 👍 for it (the one at {iso(600)} is from before the head arrived", got.detail)

    def test_a_review_of_another_commit_from_before_the_arrival_leaves_the_run_failed(self) -> None:
        """ludics#2193: a review names its commit, so one of an earlier head from before this one
        arrived says nothing about this head's run, though it is newer than the 👀 the run is
        bounded by. One since the arrival, or not provably from before it, still ends the reading."""
        failed = comment(5, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f'| 📝 **Code Review** | ⚠️ **Failed** <relative-time datetime="{iso(100)}">x</relative-time>'
            f" | `{HEAD[:7]}` | New commits |"))
        unjudged = state_summary(5, iso(100), state_record(unresolved=None, any_findings=None))
        other = "b" * 40
        for name, reviews, pushed, want in (
            ("before the push", [review(5, other, iso(700))], iso(500), "failed"),
            ("in the push's second", [review(5, other, iso(500))], iso(500), "expected"),
            ("since the push", [review(5, other, iso(300))], iso(500), "expected"),
            ("one before the push, one since", [review(5, other, iso(700)), review(6, other, iso(300))],
             iso(500), "expected"),
            ("the push unread", [review(5, other, iso(700))], "yesterday", "expected"),
            ("of the head", [review(5, HEAD, iso(300))], iso(500), "idle"),
            # A head pushed away and back since: its review is its own from before its newest push.
            ("of the head, before the push", [review(5, HEAD, iso(700))], iso(500), "idle"),
        ):
            for row, comments in (("Failed", [failed]), ("Completed, no findings recorded", [unjudged])):
                with self.subTest(name, row=row):
                    got = run_state(feeds(reactions=[reaction("eyes", iso(900))], comments=comments,
                                          reviews=reviews, head_at=iso(500), pushed_at=pushed, created=iso(9000)))
                    self.assertEqual(got.tok, want, got.detail)

    def test_a_comment_on_another_commit_from_before_the_arrival_leaves_the_run_failed(self) -> None:
        """ludics#2232: as the review above, a comment stamped with an earlier head and from before
        this one arrived is no word inside this head's run."""
        failed = comment(5, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f'| 📝 **Code Review** | ⚠️ **Failed** <relative-time datetime="{iso(100)}">x</relative-time>'
            f" | `{HEAD[:7]}` | New commits |"))
        unjudged = state_summary(5, iso(100), state_record(unresolved=None, any_findings=None))
        clean = "Codex Review: Didn't find any major issues."
        mine, other = (f"\n\n**Reviewed commit:** `{sha[:10]}`" for sha in (HEAD, "b" * 40))
        for name, body, at, pushed, want in (
            ("before the push", clean + other, 700, iso(500), "failed"),
            ("findings, before the push", "Codex Review: two issues." + other, 700, iso(500), "failed"),
            ("in the push's second", clean + other, 500, iso(500), "expected"),
            ("since the push", clean + other, 300, iso(500), "expected"),
            ("the push unread", clean + other, 700, "yesterday", "expected"),
            ("naming no commit", "Codex Review: two issues.", 700, iso(500), "expected"),
            # A head pushed away and back since: the comment is its own from before its newest push.
            ("naming the head too", "Codex Review: two issues." + mine + other, 700, iso(500), "expected"),
        ):
            for row, summary in (("Failed", failed), ("Completed, no findings recorded", unjudged)):
                with self.subTest(name, row=row):
                    got = run_state(feeds(reactions=[reaction("eyes", iso(900))],
                                          comments=[summary, comment(2, iso(at), body)],
                                          head_at=iso(500), pushed_at=pushed, created=iso(9000)))
                    self.assertEqual(got.tok, want, got.detail)
        # One edited since the arrival is a word since then, also where only the comment beside it, which
        # is left out, was created after the 👀. Alone there, it did not end the reading before either.
        before = comment(3, iso(700), clean + other)
        for made, edited, beside, want in (
            (700, 600, [], "failed"), (700, 300, [], "expected"), (1000, 300, [], "failed"),
            (1000, 600, [before], "failed"), (1000, 300, [before], "expected"),
        ):
            with self.subTest(made=made, edited=edited, beside=len(beside)):
                word = {**comment(2, iso(made), clean + other), "updated_at": iso(edited)}
                got = run_state(feeds(reactions=[reaction("eyes", iso(900))], comments=[failed, word, *beside],
                                      head_at=iso(500), created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)

    def test_an_earlier_head_s_thumb_over_a_row_naming_no_commit_is_dated_by_the_arrival(self) -> None:
        """ludics#2174: only a 👍 from before the head's arrival leaves the run failed; one that may
        be this head's is not for a request to clear."""
        row = state_summary(5, iso(100), state_record(sha=None, unresolved=None, any_findings=None))
        row["body"] = str(row["body"]).replace(f"`{HEAD[:7]}`", "—")
        pushed = iso(500)
        for name, plus, push, want in (
            ("before the push", iso(600), pushed, "failed"),
            ("in its second", pushed, pushed, "expected"),
            ("in its second, with a fraction", pushed[:-1] + ".5Z", pushed, "expected"),
            # Sorts before the push, so only its not being a time keeps it from reading as earlier.
            ("no time of its own", "0", pushed, "expected"),
            ("the push unread", iso(600), "yesterday", "expected"),
        ):
            with self.subTest(name):
                got = run_state(feeds(reactions=[reaction("+1", plus)], comments=[row], head_at=pushed,
                                      pushed_at=push, created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)
                if want == "failed":
                    self.assertTrue(got.detail.startswith("aaaaaaa|run|"), got.detail)
                    self.assertIn(f"no 👍 for it (the one at {plus} is from before the head arrived", got.detail)

    def test_a_thumb_in_the_push_s_second_keeps_a_failed_run_from_a_request(self) -> None:
        """ludics#2101: the two have no order there, so the 👍 is no approval, and as it may be this
        head's, nor is the run read as the failure ``watch`` posts a request over."""
        row = comment(5, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f'| 📝 **Code Review** | ⚠️ **Failed** <relative-time datetime="{iso(100)}">x</relative-time>'
            f" | `{HEAD[:7]}` | New commits |"))
        pushed = iso(500)
        for name, plus, want in (("whole", pushed, "expected"), ("fraction", pushed[:-1] + ".5Z", "expected"),
                                 ("seconds before", iso(510)[:-1] + ".9Z", "failed")):
            with self.subTest(name):
                got = run_state(feeds(reactions=[reaction("+1", plus)], comments=[row], head_at=pushed,
                                      pushed_at=pushed, created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)

    def test_a_running_row_older_than_the_thumb_leaves_it_to_the_push(self) -> None:
        """ludics#2101: a head pushed away and back keeps its old Running row, and the 👍 over it may
        be the other head's."""
        row = comment(5, iso(800), (
            "<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Trigger |\n"
            f'| 📝 **Code Review** | 🔄 **Running** since <relative-time datetime="{iso(800)}">x</relative-time>'
            f" | `{HEAD[:7]}` | New commits |"))
        for pushed, want in ((900, "approved"), (500, "expected")):
            with self.subTest(pushed):
                got = run_state(feeds(reactions=[reaction("+1", iso(600))], comments=[row], head_at=iso(950),
                                      pushed_at=iso(pushed), created=iso(9000)))
                self.assertEqual(got.tok, want, got.detail)

    def test_a_receipt_binds_to_a_push_read_as_it_approves(self) -> None:
        """Review of #1998: a head pushed away and back between two polls keeps its first push in
        the watch, which must not approve it by a receipt whose request was the other head's."""
        done = comment(1, iso(100), (
            "<!-- codex-pull-request-review-summary -->\n"
            '<!-- codex-review-state:v1 {"code_review":{"commit_sha":null,"has_any_findings":null,'
            '"has_unresolved_findings":null,"status":"completed"}} -->\n'
            "| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n"
            f"| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{iso(100)}\">x</relative-time> | — | Manual request |"))
        receipt = comment(3, iso(110), (
            "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues. Keep it up!"
            "\n\n<details> <summary>ℹ️ About Codex in GitHub</summary>\nboilerplate\n</details>\n"))
        asked = comment(2, iso(300), "@codex review", login="me")
        for name, newest, tok in (("it stayed", 900, "approved"), ("it came back", 200, "expected"), ("unread", 0, "expected")):
            with self.subTest(name):
                gh = feeds(comments=[done, asked, receipt], head_at=iso(1000), pushed_at=iso(newest), created=iso(9000))
                if not newest:
                    gh.answers[PUSH_LOG] = []
                c = ctx(gh)
                c.pushed[HEAD] = iso(900)
                self.assertEqual(state.status_state(c, "7").tok, tok)
                self.assertEqual(c.pushed[HEAD], iso(900), "the request record keeps the earlier push")

    def test_a_read_that_did_not_answer_bars_it(self) -> None:
        for endpoint in ("repos/o/r/issues/7/reactions?per_page=100",
                         "repos/o/r/issues/7/comments?per_page=100", "repos/o/r/pulls/7/reviews?per_page=100",
                         "repos/o/r/pulls/7"):
            with self.subTest(endpoint):
                gh = feeds()
                gh.down.add(endpoint)
                read = run_nudge(gh)
                self.assertIsInstance(read, state.NudgeBarred)
                assert isinstance(read, state.NudgeBarred)
                self.assertIn("did not answer", read.why)


class FailedRowWithNote(unittest.TestCase):
    """ludics#931: lukstafi/ludics#886's Failed row (2026-11-03, read back from the summary's edit
    history) closes its Status cell with the app's note after a ``<br/>``. The row reading missed
    it, so the state read EXPECTED and the watch's nudge read was barred by the row naming the
    head. Verbatim but for its head (#886's f76f78a) and the stamp, moved to a minute ago."""

    def summary(self, note: str) -> dict[str, Json]:
        at = iso(60)
        return comment(1, at, (
            "<!-- codex-pull-request-review-summary -->\n"
            '<!-- codex-review-state:v1 {"code_review":{"commit_sha":"' + HEAD + '","has_any_findings":true,'
            '"has_unresolved_findings":true,"status":"failed"}} -->\n\n## Codex Review Summary\n\n'
            "| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n"
            f"| 📝 **Code Review** | ⚠️ **Failed** <relative-time datetime=\"{at[:-1]}.512899Z\">{at[:-1]}.512899Z"
            f"</relative-time>{note} | `{HEAD[:7]}` | PR opened |"))

    NOTE = "<br/>We couldn’t complete this review. Comment `@codex review` to try again."

    def test_the_note_is_the_same_failed_run(self) -> None:
        st = run_state(feeds(comments=[self.summary(self.NOTE)], head_at=iso(300), created=iso(200)))
        self.assertEqual(st.tok, "failed", st.line())
        self.assertTrue(st.detail.startswith("aaaaaaa|run|"), st.detail)
        reworded = self.NOTE.replace("couldn’t complete", "could not finish")
        self.assertEqual(run_state(feeds(comments=[self.summary(reworded)], head_at=iso(300),
                                         created=iso(200))).tok, "failed", "the note's words are not read")

    def test_a_note_outside_the_boundary_keeps_the_old_reading(self) -> None:
        for note in ("<br/><b>We couldn’t complete this review.</b>", "<br>We couldn’t complete this review."):
            with self.subTest(note):
                st = run_state(feeds(comments=[self.summary(note)], head_at=iso(300), created=iso(200)))
                self.assertEqual(st.tok, "expected", st.line())


class NoFindingsRecorded(unittest.TestCase):
    """ludics#1387: lukstafi/ludics#1378's summary for head 9c0c1d9 (2026-11-25T20:15:10Z, read
    back from its edit history) marked the Code Review Completed with a record whose
    has_any_findings and has_unresolved_findings were both null, its 👀 gone, and nothing else
    posted: the state read EXPECTED and the watch's nudge read was barred by the row naming the
    head. It is the failed run, re-requested once. Verbatim but for the head and the stamp."""

    def summary(self, at: str, **flags: Json) -> dict[str, Json]:
        code: dict[str, Json] = {"commit_sha": HEAD, "has_any_findings": None,
                                 "has_unresolved_findings": None, "status": "completed"}
        code.update(flags)
        record = json.dumps({"code_review": code, "security_review": {
            "commit_sha": None, "has_any_findings": None, "has_unresolved_findings": None, "status": None}},
            separators=(",", ":"))
        return comment(1, at, (
            "<!-- codex-pull-request-review-summary -->\n"
            f"<!-- codex-review-state:v1 {record} -->\n\n<details>\n"
            "<summary><strong>Codex Review Summary</strong>: ✅ Completed</summary>\n\n"
            "This comment shows the latest Codex review activity on this pull request.\n\n"
            "| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n"
            f"| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{at[:-1]}.146160Z\">{at[:-1]}.146160Z"
            f"</relative-time> | `{HEAD[:7]}` | New commit |\n\n</details>"))

    def read(self, *extra: Json, reactions: Sequence[Json] = (), reviews: Sequence[Json] = (),
             **flags: Json) -> state.State:
        return run_state(feeds(comments=[self.summary(iso(60), **flags), *extra], reactions=reactions,
                               reviews=reviews, head_at=iso(300), created=iso(9000)))

    def test_the_round_is_the_failed_run(self) -> None:
        st = self.read()
        self.assertEqual(st.tok, "failed", st.line())
        self.assertTrue(st.detail.startswith("aaaaaaa|run|"), st.detail)
        self.assertIn("Code Review Completed with no findings recorded", st.detail)

    def test_a_request_on_the_head_makes_it_one_request(self) -> None:
        st = self.read(comment(9, iso(120), "@codex review", login="me"))
        self.assertEqual(st.tok, "failed", st.line())
        self.assertTrue(st.detail.startswith("aaaaaaa|run-again|"), "a request before it: handed back")
        after = self.read(comment(9, iso(30), "@codex review", login="me"))
        self.assertNotEqual(after.tok, "failed", "a request since it: the round it asks for is due")
        earlier = self.read(comment(9, iso(600), "@codex review", login="me"))
        self.assertTrue(earlier.detail.startswith("aaaaaaa|run|"), "a request before the head arrived was an earlier head's")

    def test_a_verdict_for_the_head_is_no_failed_run(self) -> None:
        stamped = f"**Reviewed commit:** `{HEAD[:10]}`"
        about = "\n\n<details> <summary>ℹ️ About Codex in GitHub</summary>\nx\n</details>"
        none: list[Json] = []
        cases: list[tuple[str, list[Json], list[Json], list[Json], dict[str, Json]]] = [
            ("a 👍", none, [reaction("+1", iso(50))], none, {}),
            ("a review of the head", none, none, [review(5, HEAD, iso(62))], {}),
            ("a findings comment on the head", [comment(2, iso(65), f"A finding.\n\n{stamped}")], none, none, {}),
            ("a no-findings verdict on the head",
             [comment(2, iso(62), f"Codex Review: Didn't find any major issues.\n\n{stamped}")], none, none, {}),
            ("a receipt naming no commit", [comment(2, iso(62), (
                "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues. Keep it up!"
                + about))], none, none, {}),
            ("a clean record", none, none, none, {"has_any_findings": False, "has_unresolved_findings": False}),
            ("unresolved findings", none, none, none, {"has_any_findings": True, "has_unresolved_findings": True}),
            ("findings recorded, unresolved null", none, none, none, {"has_any_findings": False}),
        ]
        for name, extra, reactions, reviews, flags in cases:
            with self.subTest(name):
                st = self.read(*extra, reactions=reactions, reviews=reviews, **flags)
                self.assertNotEqual(st.tok, "failed", st.line())
                self.assertNotIn("no findings recorded", st.detail)

    def test_an_eyes_under_it_bounds_the_same_failed_run(self) -> None:
        # Local review of #1387, P1: a 👀 still in the snapshot made the Completed-row arm approve.
        st = self.read(reactions=[reaction("eyes", iso(120))])
        self.assertEqual(st.tok, "failed", st.line())
        self.assertTrue(st.detail.startswith("aaaaaaa|run|"), st.detail)
        bare = self.summary(iso(60))
        bare["body"] = str(bare["body"]).replace("<!-- codex-review-state:v1 ", "<!-- no-record ", 1)
        self.assertEqual(run_state(feeds(comments=[bare], reactions=[reaction("eyes", iso(120))], head_at=iso(300),
                                         created=iso(9000))).tok, "approved",
                         "control: a Completed row over a 👀 with no record approves, as before")

    def test_what_belongs_to_another_head_does_not_answer_it(self) -> None:
        # Local review of #1387, P2: an earlier head's receipt, and a newer verdict for another
        # head over this head's own, are read by head.
        about = "\n\n<details> <summary>ℹ️ About Codex in GitHub</summary>\nx\n</details>"
        old_receipt = comment(2, iso(400), (
            "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues. Keep it up!" + about))
        st = self.read(old_receipt)
        self.assertEqual(st.tok, "failed", "a receipt older than the head's arrival is an earlier head's")
        mine = comment(2, iso(70), f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:10]}`")
        theirs = comment(3, iso(65), "Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `bbbbbbbbbb`")
        self.assertNotEqual(self.read(mine, theirs).tok, "failed",
                            "this head's verdict under a newer one for another head is still this head's")

    def test_a_record_out_of_the_boundary_keeps_the_old_reading(self) -> None:
        absent = self.summary(iso(60))
        absent["body"] = str(absent["body"]).replace('"has_any_findings":null,', "", 1)
        other = self.summary(iso(60))
        other["body"] = str(other["body"]).replace(f'"commit_sha":"{HEAD}"', '"commit_sha":"' + "b" * 40 + '"')
        running = self.summary(iso(60), status="running")
        for name, c in (("no has_any_findings key", absent), ("another head's record", other),
                        ("a running record", running)):
            with self.subTest(name):
                st = run_state(feeds(comments=[c], head_at=iso(300), created=iso(9000)))
                self.assertEqual(st.tok, "expected", st.line())


def state_summary(cid: int, at: str, record: str, row_sha: str = HEAD[:7], edited: str = "") -> dict[str, Json]:
    """The reviewer's summary comment as the app writes it (lukstafi/ludics-lite#690's, 2026-10-18):
    the tag, the hidden state record, and the table with its Code Review row, Completed at ``at``.
    ``edited``: the comment's ``updated_at`` when an edit since (a security-review row) moved it."""
    c = comment(cid, at, (
        "<!-- codex-pull-request-review-summary -->\n"
        f"<!-- codex-review-state:v1 {record} -->\n\n## Codex Review Summary\n\n"
        "This comment shows the latest Codex review activity on this pull request.\n\n"
        "| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n"
        f"| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{at[:-1]}.001490Z\">{at}</relative-time>"
        f" | `{row_sha}` | New commits |\n\n\n\n<details> <summary>ℹ️ About Codex in GitHub</summary>\n</details>"))
    if edited:
        c["updated_at"] = edited
    return c


def state_record(sha: Json = HEAD, status: Json = "completed", unresolved: Json = False,
                 any_findings: Json = True) -> str:
    return json.dumps({
        "code_review": {"commit_sha": sha, "has_any_findings": any_findings,
                        "has_unresolved_findings": unresolved, "status": status},
        "security_review": {"commit_sha": None, "has_any_findings": None,
                            "has_unresolved_findings": None, "status": None}},
        separators=(",", ":"))


class SummaryStateRecord(unittest.TestCase):
    """The hidden ``codex-review-state:v1`` record as a clean round's verdict when the app put up no
    👍 and left no 👀 (ludics-lite#702: PRs #677 and #690 read EXPECTED and drew nudge advice)."""

    def test_the_record_is_read_whole(self) -> None:
        at = "2026-10-18T16:27:30Z"
        got = state.summary_state([state_summary(1, at, state_record())], REV)
        self.assertEqual(got, state.SummaryState(HEAD, "completed", False, at))
        running = state.summary_state([state_summary(1, at, state_record(status="running", unresolved=None))], REV)
        self.assertEqual(running, state.SummaryState(HEAD, "running", None, at), "a running record reads too (#586)")
        self.assertIsNone(state.head_summary_state([state_summary(1, at, state_record())], REV, "b" * 40))
        self.assertIsNone(state.head_summary_state([state_summary(1, at, state_record(sha=HEAD[:7]))], REV, HEAD))

    def test_any_other_shape_is_no_reading(self) -> None:
        at = "2026-10-18T16:27:30Z"
        good = state_record()
        for name, body_record in (
            ("not JSON", "{code_review: completed}"),
            ("truncated", good[:-1]),
            ("an array", "[" + good + "]"),
            # Last-wins would read the second, clean, half: a duplicate is no reading at all.
            ("a duplicate key", state_record(unresolved=True)[:-1] + ',"code_review":'
             + json.dumps(json.loads(good)["code_review"], separators=(",", ":")) + "}"),
            ("code_review not an object", '{"code_review":"completed"}'),
            ("no has_unresolved_findings", '{"code_review":{"commit_sha":"' + HEAD + '","status":"completed"}}'),
            ("a string flag", state_record(unresolved="false")),
            ("a number flag", state_record(unresolved=0)),
            ("a short sha", state_record(sha=HEAD[:7])),
            ("an upper-case sha", state_record(sha=HEAD.upper())),
            ("a null sha", state_record(sha=None)),
            ("an empty status", state_record(status="")),
            ("a null status", state_record(status=None)),
        ):
            with self.subTest(name):
                self.assertIsNone(state.summary_state([state_summary(1, at, body_record)], REV))
        twice = state_summary(1, at, good)
        twice["body"] = str(twice["body"]) + "\n<!-- codex-review-state:v1 " + good + " -->"
        self.assertIsNone(state.summary_state([twice], REV), "a second record is no reading")
        split = state_summary(1, at, good.replace(",", ",\n", 1))
        self.assertIsNone(state.summary_state([split], REV), "a record across lines is no reading")
        self.assertIsNone(state.summary_state([state_summary(1, at, good, row_sha="bbbbbbb")], REV),
                          "a row naming another commit disagrees with the record")
        undated = state_summary(1, at, good)
        undated["body"] = str(undated["body"]).replace('datetime="2026-10-18T16:27:30.001490Z"', "")
        self.assertIsNone(state.summary_state([undated], REV), "nor a record whose row does not date it")
        edited = state.summary_state([state_summary(1, at, good, edited="2026-10-18T16:31:00Z")], REV)
        self.assertEqual(edited, state.SummaryState(HEAD, "completed", False, at),
                         "the row dates the record, never the comment's edit time")
        stranger = state_summary(1, at, good)
        stranger["user"] = {"login": "me"}
        self.assertIsNone(state.summary_state([stranger], REV), "only the reviewer's summary is read")
        older = state_summary(1, "2026-10-18T16:00:00Z", good)
        newest = comment(2, at, "<!-- codex-pull-request-review-summary -->\n| Review | Status |")
        self.assertIsNone(state.summary_state([older, newest], REV), "only the NEWEST summary is read")

    def test_a_clean_record_for_the_head_is_an_approval(self) -> None:
        at = "2026-10-18T16:27:30Z"
        earlier = review(5, "b" * 40, "2026-10-18T16:17:01Z")
        st = run_state(feeds(comments=[state_summary(1, at, state_record())], reviews=[earlier]))
        self.assertEqual(st.tok, "approved", st.line())
        self.assertIn("completed with no unresolved findings, Completed at 2026-10-18T16:27:30Z", st.detail)
        self.assertEqual(run_state(feeds(reviews=[earlier])).tok, "expected", "control: no record, as before")

    def test_a_record_that_is_not_a_clean_verdict_for_the_head_stays_expected(self) -> None:
        at = "2026-10-18T16:27:30Z"
        earlier = review(5, "b" * 40, "2026-10-18T16:17:01Z")
        for name, record in (
            ("another head", state_record(sha="b" * 40)),
            ("unresolved findings", state_record(unresolved=True)),
            ("still running", state_record(status="running", unresolved=None)),
            ("failed", state_record(status="failed")),
        ):
            with self.subTest(name):
                st = run_state(feeds(comments=[state_summary(1, at, record)], reviews=[earlier]))
                self.assertEqual(st.tok, "expected", st.line())

    def test_a_record_with_unresolved_findings_over_an_eyes_approves_nothing(self) -> None:
        """ludics#2174: the review of a findings round had not reached the feed, so the Completed row
        over its 👀 looked silent and approved the head."""
        for name, record, old, fresh in (
            ("unresolved findings", state_record(unresolved=True), "stalled", "reviewing"),
            # ludics#2193: nor does a record that does not say whether any is unresolved.
            ("unresolved null", state_record(unresolved=None, any_findings=False), "stalled", "reviewing"),
            ("control: a clean record", state_record(), "approved", "approved"),
            ("control: no record that reads", "{}", "approved", "approved"),
        ):
            for eyes, want in ((3000, old), (300, fresh)):
                with self.subTest(name, eyes=eyes):
                    st = run_state(feeds(comments=[state_summary(1, iso(60), record)],
                                         reactions=[reaction("eyes", iso(eyes))]))
                    self.assertEqual(st.tok, want, st.line())

    def test_anything_posted_since_or_about_the_head_outranks_the_record(self) -> None:
        at = "2026-10-18T16:27:30Z"
        rec = state_summary(1, at, state_record())
        # #683's order: the findings review three seconds before the record is written.
        st = run_state(feeds(comments=[rec], reviews=[review(5, HEAD, "2026-10-18T16:27:27Z")]))
        self.assertEqual(st.tok, "idle", st.line())
        later = review(5, "b" * 40, "2026-10-18T16:28:00Z")
        self.assertEqual(run_state(feeds(comments=[rec], reviews=[later])).tok, "expected",
                         "a review posted after the record, whatever its head")
        stamped = comment(2, "2026-10-18T16:20:00Z", f"A finding.\n\n**Reviewed commit:** `{HEAD[:10]}`")
        self.assertEqual(run_state(feeds(comments=[stamped, rec])).tok, "idle",
                         "a findings comment stamped with the head")
        eyes = reaction("eyes", "2026-10-18T16:30:00Z")
        self.assertEqual(run_state(feeds(comments=[rec], reactions=[eyes])).tok, "stalled",
                         "a 👀 newer than the record is a new round")
        # The local review of #702: an edit of the summary after a newer 👀 moves updated_at, not
        # the round's completion, so the old record still does not answer the 👀.
        edited = state_summary(1, at, state_record(), edited="2026-10-18T16:31:00Z")
        self.assertEqual(run_state(feeds(comments=[edited], reactions=[eyes])).tok, "stalled",
                         "a summary edited after a newer 👀 is not a newer verdict")
        unclean_row = state_summary(1, at, state_record())
        unclean_row["body"] = str(unclean_row["body"]).replace("✅ **Completed**", "⚠️ **Failed**")
        self.assertNotEqual(run_state(feeds(comments=[unclean_row])).tok, "approved",
                            "a record whose row is not the Completed shape is not a verdict")
        old_eyes = reaction("eyes", "2026-10-18T16:20:00Z")
        self.assertEqual(run_state(feeds(comments=[rec], reactions=[old_eyes])).tok, "approved",
                         "a 👀 older than the record is the round it records")
        nudge = comment(3, "2026-10-18T16:40:00Z", "@codex review", login="me")
        self.assertEqual(run_state(feeds(comments=[rec, nudge]), nudge_after=2).tok, "nudged",
                         "a record older than a pending request does not answer it")

    def test_the_approval_passes_the_thread_gate(self) -> None:
        rec = state_summary(1, "2026-10-18T16:27:30Z", state_record())
        thread: Json = {"isResolved": False, "path": "a.py",
                  "comments": {"nodes": [{"fullDatabaseId": "9", "author": {"login": "codex"}}]}}
        gh = feeds(comments=[rec], threads=[thread])
        st = run_state(gh)
        self.assertEqual(st.tok, "approved", st.line())
        self.assertEqual(gated(gh, st).tok, "unresolved", "an open thread under it is not a clean approval")


def running_summary(cid: int, at: str, row_sha: str = HEAD[:7], stamp: str = "") -> dict[str, Json]:
    """The reviewer's summary comment while a round runs: its Code Review row Running since ``at``
    on ``row_sha`` (lukstafi/ludics-lite#581's, 2026-10-12). ``stamp``: the row's datetime cell
    when it is not ``at``'s."""
    cell = stamp if stamp else f'<relative-time datetime="{at[:-1]}.484070Z">{at}</relative-time>'
    return comment(cid, at, (
        "<!-- codex-pull-request-review-summary -->\n"
        "| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n"
        f"| 📝 **Code Review** | 🔄 **Running** {cell} | `{row_sha}` | New commits |"))


class StaleEyesUnderARunningRow(unittest.TestCase):
    """ludics-lite#586: a 👀 left up by an older head's stuck round, past STALL with nothing said
    since, read the CURRENT head as stalled while the summary's newest Code Review row said that
    head's round was Running (#581: head fb80745, reviewed three minutes later)."""

    old_eyes = reaction("eyes", iso(9999))

    def test_a_running_row_for_the_head_after_the_eyes_is_reviewing(self) -> None:
        st = run_state(feeds(reactions=[self.old_eyes], comments=[running_summary(1, iso(60))]))
        self.assertEqual(st.tok, "reviewing", st.line())
        self.assertIsNotNone(st.age)
        self.assertLess(st.age or 0, 2400, "aged from the row, not from the 👀")
        self.assertIn("Code Review Running for head aaaaaaa since", st.detail)
        self.assertEqual(run_state(feeds(reactions=[self.old_eyes])).tok, "stalled", "control: no row, as before")

    def test_the_row_ages_into_a_stall_of_its_own(self) -> None:
        st = run_state(feeds(reactions=[self.old_eyes], comments=[running_summary(1, iso(5000))]))
        self.assertEqual(st.tok, "stalled", st.line())
        self.assertIn("Code Review Running for head aaaaaaa since", st.detail, "the row's stall, not the 👀's")

    def test_a_row_for_another_head_or_older_than_the_eyes_leaves_the_reactions_to_decide(self) -> None:
        older_head = running_summary(1, iso(60), row_sha="bbbbbbb")
        st = run_state(feeds(reactions=[self.old_eyes], comments=[older_head]))
        self.assertEqual((st.tok, st.detail.startswith("👀 from")), ("stalled", True), st.line())
        older_row = running_summary(1, iso(5000))
        st = run_state(feeds(reactions=[reaction("eyes", iso(3000))], comments=[older_row]))
        self.assertEqual((st.tok, st.detail.startswith("👀 from")), ("stalled", True), st.line())
        st = run_state(feeds(reactions=[reaction("eyes", iso(60))], comments=[older_row]))
        self.assertEqual((st.tok, st.detail.startswith("👀 from")), ("reviewing", True), st.line())
        completed = running_summary(1, iso(60))
        completed["body"] = str(completed["body"]).replace("🔄 **Running**", "✅ **Completed**")
        st = run_state(feeds(reactions=[self.old_eyes], comments=[completed, review(5, "b" * 40, iso(9000))]))
        self.assertNotEqual(st.tok, "reviewing", "only a Running row is a round in flight")
        older = running_summary(1, iso(120))
        newest = comment(2, iso(30), "<!-- codex-pull-request-review-summary -->\n| Review | Status |")
        st = run_state(feeds(reactions=[self.old_eyes], comments=[older, newest]))
        self.assertEqual(st.tok, "stalled", "only the NEWEST summary is read")

    def test_a_same_head_rerun_after_findings_is_reviewing(self) -> None:
        # Review of #747, round 1: findings on the head spend the old 👀, then a rerun on the same
        # head puts the row back to Running -- the round in flight, not `idle` on the old findings.
        findings = review(5, HEAD, iso(600))
        st = run_state(feeds(reactions=[self.old_eyes], reviews=[findings],
                             comments=[running_summary(1, iso(60))]))
        self.assertEqual(st.tok, "reviewing", st.line())
        st = run_state(feeds(reviews=[findings], comments=[running_summary(1, iso(60))]))
        self.assertEqual(st.tok, "reviewing", "with no 👀 at all, too")
        st = run_state(feeds(reactions=[self.old_eyes], reviews=[findings],
                             comments=[running_summary(1, iso(900))]))
        self.assertEqual(st.tok, "idle", "a row older than the reviewer's last word is that round's")
        st = run_state(feeds(reviews=[findings], comments=[running_summary(1, iso(60), row_sha="bbbbbbb")]))
        self.assertEqual(st.tok, "idle", "a row for another head is not this head's round")
        nudge = comment(9, iso(30), "@codex review", login="me")
        st = run_state(feeds(reviews=[findings], comments=[running_summary(1, iso(60)), nudge]), 2)
        self.assertEqual(st.tok, "nudged", "a row older than a pending request does not answer it")

    def test_a_same_head_rerun_after_a_clean_verdict_is_reviewing(self) -> None:
        # Review of #747, round 2: a verdict on the head approves it until a newer Running row says
        # a rerun of that head is under way, as a newer Running row outranks a 👍.
        verdict = comment(5, iso(600), f"Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:7]}`")
        st = run_state(feeds(comments=[verdict, running_summary(1, iso(60))]))
        self.assertEqual(st.tok, "reviewing", st.line())
        st = run_state(feeds(comments=[verdict, running_summary(1, iso(900))]))
        self.assertEqual(st.tok, "approved", "a row older than the verdict is the round that gave it")

    def test_an_unreadable_running_row_is_unknown(self) -> None:
        for name, stamp in (("no datetime", "just now"),
                            ("not a timestamp", '<relative-time datetime="yesterday">x</relative-time>')):
            with self.subTest(name):
                st = run_state(feeds(reactions=[self.old_eyes], comments=[running_summary(1, iso(60), stamp=stamp)]))
                self.assertEqual(st.tok, "unknown", st.line())
                self.assertIn("matched the Running test", st.detail)
        unread = running_summary(1, iso(60), stamp="just now")
        self.assertEqual(run_state(feeds(comments=[unread])).tok, "unknown",
                         "nor with no 👀 at all: a readable one would decide there too")

    def test_the_read_refuses_when_it_fails(self) -> None:
        gh = feeds(reactions=[self.old_eyes], comments=[running_summary(1, iso(60))])
        def broken(*_a: Any) -> tuple[bool, str]:
            raise jq.JqError("broken on purpose")

        with mock.patch.object(state, "_head_running_row", broken):
            st = run_state(gh)
        self.assertEqual((st.tok, st.detail), ("unknown", "the summary's Code Review rows did not parse"))


def summary_rows(cid: int, at: str, *rows: tuple[str, str, str]) -> dict[str, Json]:
    """A reviewer's summary comment written at ``at`` with one Code Review row per ``(status, at,
    sha)``: ``Running`` or ``Completed``, the row's own stamp, the commit it names."""
    shapes = {"Running": "🔄 **Running**", "Completed": "✅ **Completed**"}
    lines = [
        f"| 📝 **Code Review** | {shapes[st]} <relative-time datetime=\"{row_at[:-1]}.484070Z\">{row_at}"
        f"</relative-time> | `{sha}` | New commits |"
        for st, row_at, sha in rows
    ]
    return comment(cid, at, (
        "<!-- codex-pull-request-review-summary -->\n"
        "| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n" + "\n".join(lines)))


class OneSummaryReader(unittest.TestCase):
    """ludics-lite#752: the 👍 path's ``_evidence`` took Running rows from EVERY summary, while #586's
    arm read only the newest summary's newest row. Every arm now reads that one row
    (``_head_running_row``), so a Running row the reviewer has since written past is no round in
    flight on any path."""

    plus = reaction("+1", iso(3000))
    short = HEAD[:7]

    def test_an_older_summarys_stale_running_row_does_not_outrank_the_thumbs_up(self) -> None:
        stale = summary_rows(1, iso(600), ("Running", iso(600), self.short))
        done = summary_rows(2, iso(300), ("Completed", iso(300), self.short))
        for order in ([stale, done], [done, stale]):
            st = run_state(feeds(reactions=[self.plus], comments=order))
            self.assertEqual(st.line(), f"approved|-|clean|👍 from {REV}", "whatever the feed's order")
        unread = running_summary(1, iso(600), stamp="just now")
        st = run_state(feeds(reactions=[self.plus], comments=[unread, done]))
        self.assertEqual(st.tok, "approved", "nor does an older summary's Running row the stamp cannot read")

    def test_a_running_row_below_a_newer_row_is_a_finished_round(self) -> None:
        both = summary_rows(1, iso(300), ("Running", iso(600), self.short), ("Completed", iso(300), self.short))
        self.assertEqual(run_state(feeds(reactions=[self.plus], comments=[both])).tok, "approved")
        # The order the rows sit in is not their time order: the stamps decide, fractions included.
        flipped = summary_rows(1, iso(300), ("Completed", iso(300), self.short), ("Running", iso(600), self.short))
        self.assertEqual(run_state(feeds(reactions=[self.plus], comments=[flipped])).tok, "approved")
        newer_run = summary_rows(1, iso(300), ("Completed", iso(600), self.short), ("Running", iso(300), self.short))
        self.assertEqual(run_state(feeds(reactions=[self.plus], comments=[newer_run])).tok, "reviewing",
                         "control: the newest row Running on the head outranks an older 👍")

    def test_the_newest_running_row_still_outranks_an_older_thumbs_up(self) -> None:
        st = run_state(feeds(reactions=[self.plus], comments=[running_summary(1, iso(600))]))
        self.assertEqual(st.tok, "reviewing", st.line())
        self.assertIn("Code Review Running for head aaaaaaa", st.detail)
        self.assertLess(st.age or 0, 2400, "aged from the row")
        st = run_state(feeds(reactions=[reaction("+1", iso(9000))], comments=[running_summary(1, iso(5000))]))
        self.assertEqual(st.tok, "stalled", "and stalls by the row's age")
        edited = running_summary(1, iso(600))
        edited["updated_at"] = iso(10)
        st = run_state(feeds(reactions=[self.plus], comments=[edited]))
        self.assertEqual(st.tok, "reviewing", st.line())
        self.assertGreater(st.age or 0, 500, "an edit selects the summary; the row dates the round")
        other = running_summary(1, iso(600), row_sha="bbbbbbb")
        self.assertNotIn(run_state(feeds(reactions=[self.plus], comments=[other])).tok, ("reviewing", "stalled"),
                         "another head's Running row is no round of this head's")

    def test_a_newest_running_row_with_no_timestamp_is_unknown_under_a_thumbs_up_too(self) -> None:
        bad = running_summary(1, iso(600), stamp='<relative-time datetime="yesterday">x</relative-time>')
        st = run_state(feeds(reactions=[self.plus], comments=[bad]))
        self.assertEqual(st.tok, "unknown", st.line())
        self.assertIn("matched the Running test", st.detail)

    def test_the_nudge_reads_the_same_row(self) -> None:
        stale = summary_rows(1, iso(600), ("Running", iso(600), self.short))
        other = summary_rows(2, iso(300), ("Completed", iso(300), "bbbbbbb"))
        self.assertEqual(run_nudge(feeds(comments=[stale, other])), state.NudgeClear(HEAD),
                         "an older summary's Running row bars nothing")
        mine = summary_rows(2, iso(300), ("Completed", iso(300), self.short))
        self.assertIsInstance(run_nudge(feeds(comments=[stale, mine])), state.NudgeBarred,
                              "the newest summary's row naming the head still bars it")
        unread = running_summary(2, iso(300), stamp="just now")
        self.assertIsInstance(run_nudge(feeds(comments=[stale, unread])), state.NudgeBarred,
                              "and so does one of its rows that does not read")


class EyesBeforeTheHeadArrived(unittest.TestCase):
    """The fold-in to ludics-lite#752 from #770's hand-back: a 👀 an earlier head's hung round left
    up read the next head as STALLED seconds after its push (#770's 1af99c3, "STALLED ... 81m").
    Inside the head's pickup margin (knobs.PICKUP, the clock watch holds its nudge on) it is read
    as that head's pickup; after it, as the stall it is, so the watch's 5-minute nudge stands."""

    old_eyes = reaction("eyes", iso(9999))

    def test_a_fresh_push_under_an_old_eyes_is_its_pickup(self) -> None:
        st = run_state(feeds(reactions=[self.old_eyes], head_at=iso(60)))
        self.assertEqual(st.tok, "reviewing", st.line())
        self.assertLess(st.age or 0, 300, "aged from the head's arrival")
        self.assertIn("predates head aaaaaaa's arrival at", st.detail)
        st = run_state(feeds(reactions=[self.old_eyes], head_at="2026-09-01T00:00:00Z", created=iso(60)))
        self.assertEqual(st.tok, "reviewing", "a PR opened since is an arrival too")

    def test_past_the_pickup_the_eyes_is_the_stall_it_is(self) -> None:
        st = run_state(feeds(reactions=[self.old_eyes], head_at=iso(400)))
        self.assertEqual(st.tok, "stalled", st.line())
        self.assertGreater(st.age or 0, 9000, "aged from the 👀 itself, as before")
        younger = run_state(feeds(reactions=[reaction("eyes", iso(3000))], head_at=iso(9999)))
        self.assertEqual(younger.tok, "stalled", "a 👀 newer than the head is that head's own")

    def test_an_arrival_that_does_not_read_leaves_the_stall(self) -> None:
        gh = feeds(reactions=[self.old_eyes], head_at=iso(60))
        gh.down.add(PUSH_LOG)
        self.assertEqual(run_state(gh).tok, "stalled")

    def test_the_head_s_push_is_read_once_per_context(self) -> None:
        gh = feeds(reactions=[self.old_eyes], head_at=iso(60))
        c = ctx(gh)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            first = state.status_state(c, "7")
            second = state.status_state(c, "7")
        self.assertEqual((first.tok, second.tok), ("reviewing", "reviewing"))
        self.assertEqual(gh.calls.count(PUSH_LOG), 1)
        gh = feeds(reactions=[self.old_eyes], head_at=iso(60))
        gh.down.add(PUSH_LOG)
        c = ctx(gh)
        with contextlib.redirect_stderr(err):
            state.status_state(c, "7")
            state.status_state(c, "7")
            self.assertEqual(gh.calls.count(PUSH_LOG), 1, "one round's reads share a failed one")
            c.snap.arm()
            state.status_state(c, "7")
        self.assertEqual(gh.calls.count(PUSH_LOG), 2, "and the next round asks again")


def run_stall_nudge(gh: FakeGh) -> state.NudgeRead:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        return state.stall_nudge_read(ctx(gh), "7")


class StallNudgeRead(unittest.TestCase):
    """``stall_nudge_read``: what bars the watch's one request over a STALLED round
    (ludics-lite#760). The stalled round's own Running row and 👀 bar nothing here, where
    ``nudge_read`` would read the row as the reviewer's evidence for the head."""

    hung = running_summary(1, iso(5000))

    def barred(self, gh: FakeGh) -> state.NudgeBarred:
        read = run_stall_nudge(gh)
        self.assertIsInstance(read, state.NudgeBarred)
        assert isinstance(read, state.NudgeBarred)
        return read

    def test_a_hung_round_with_nothing_standing_is_clear(self) -> None:
        gh = feeds(reactions=[reaction("eyes", iso(9999))], comments=[self.hung],
                   reviews=[review(5, HEAD, iso(9000))], head_at=iso(9500), created=iso(9500))
        self.assertEqual(run_state(gh).tok, "stalled", "control: the state is the stall")
        self.assertEqual(run_stall_nudge(gh), state.NudgeClear(HEAD),
                         "a findings review of the head is no approval for a request to clear")
        self.assertIsInstance(run_nudge(gh), state.NudgeBarred,
                              "where the expected nudge's read takes the Running row as evidence")

    def test_an_approval_that_may_stand_bars_it(self) -> None:
        stamped = f"Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:7]}`"
        completed = running_summary(1, iso(6000))
        completed["body"] = str(completed["body"]).replace("🔄 **Running**", "✅ **Completed**")
        for name, gh, why in (
            ("thumb", feeds(reactions=[reaction("+1", iso(9000)), reaction("eyes", iso(9999))],
                            comments=[self.hung]), "a 👍 from"),
            ("verdict", feeds(comments=[comment(5, iso(6000), stamped), self.hung]), "no-findings verdict"),
            ("unstamped verdict", feeds(comments=[comment(5, iso(6000), "Didn't find any major issues."),
                                                 self.hung]), "no-findings verdict"),
            ("completed row", feeds(reactions=[reaction("eyes", iso(5000))], comments=[completed]),
             "Code Review Completed"),
        ):
            with self.subTest(name):
                read = self.barred(gh)
                self.assertIn(why, read.why)
                self.assertFalse(read.asked, "an approval is not a request")
        rerun = running_summary(1, iso(5000))
        rerun["body"] = str(rerun["body"]) + (
            f"\n| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"{iso(7000)}\">x</relative-time>"
            f" | `{HEAD[:7]}` | New commits |")
        self.assertEqual(run_stall_nudge(feeds(comments=[rerun])), state.NudgeClear(HEAD),
                         "an older Completed row under the newer Running one is a finished round (review of #770)")
        other = "Didn't find any major issues.\n\n**Reviewed commit:** `bbbbbbb`"
        self.assertEqual(run_stall_nudge(feeds(comments=[comment(5, iso(6000), other), self.hung])),
                         state.NudgeClear(HEAD), "a verdict for another head stands for nothing here")

    def test_a_request_since_the_head_arrived_is_the_once_per_head_record(self) -> None:
        asked = comment(9, iso(4000), "@codex review", login="me")
        read = self.barred(feeds(comments=[self.hung, asked], head_at=iso(6000), created=iso(9000)))
        self.assertTrue(read.asked, read.why)
        self.assertIn("already stands on head aaaaaaa", read.why)
        self.assertEqual(run_stall_nudge(feeds(comments=[self.hung, asked], head_at=iso(3000), created=iso(9000))),
                         state.NudgeClear(HEAD), "a request older than the head's commit was an earlier head's")

    def test_a_read_that_did_not_answer_or_a_row_that_does_not_read_bars_it(self) -> None:
        for endpoint in ("repos/o/r/issues/7/reactions?per_page=100", "repos/o/r/issues/7/comments?per_page=100",
                         "repos/o/r/pulls/7"):
            with self.subTest(endpoint):
                gh = feeds(comments=[self.hung])
                gh.down.add(endpoint)
                self.assertIn("did not answer", self.barred(gh).why)
        unread = running_summary(1, iso(5000), stamp="just now")
        self.assertIn("could not be read", self.barred(feeds(comments=[unread])).why)


class BrokenReads(unittest.TestCase):
    """A read of status_state that no feed can break on its own -- an earlier read of the same feed
    takes every shape it would -- still refuses rather than answers when it fails (ludics-lite#89):
    each is broken here, one at a time, beside a control run of the same fixture. The shell suite
    broke the shell's jq programs for these by name (test-pr-review-status.sh's with_broken_jq
    cases) until the shell half of pr-review.sh was retired; these are the sites that serve now."""

    def broken(self, gh: FakeGh, target: str, nth: int = 1) -> state.State:
        """status_state with ``state.<target>`` raising JqError on its nth call."""
        real = getattr(state, target)
        calls = 0

        def fail_once(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == nth:
                raise jq.JqError("broken on purpose")
            return real(*args, **kwargs)

        with mock.patch.object(state, target, fail_once):
            return run_state(gh)

    def assert_unknown(self, st: state.State, detail: str) -> None:
        self.assertEqual((st.tok, st.detail), ("unknown", detail), st.line())

    def test_the_reviews_the_verdicts_and_the_summary_rows_refuse(self) -> None:
        idle = feeds(reviews=[review(5, HEAD, "2026-09-01T00:00:00Z")])
        self.assertEqual(run_state(idle).tok, "idle", "control: the fixture reads idle")
        # sort_by's first call in status_state is the reviews read, its second the verdict scan.
        self.assert_unknown(self.broken(idle, "sort_by", 1), "the reviews feed did not parse")
        self.assert_unknown(self.broken(idle, "sort_by", 2), "the verdict comments feed did not parse")
        self.assert_unknown(self.broken(idle, "_init_failure"),
                            "the initialization-failure comments feed did not parse")
        self.assert_unknown(self.broken(idle, "_done_row"), "the summary comments feed did not parse")

    def test_the_verdict_s_head_read_refuses(self) -> None:
        verdict = feeds(comments=[comment(1, "2026-09-01T01:00:00Z", (
            f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:10]}`"))])
        self.assertEqual(run_state(verdict).tok, "approved", "control: the fixture reaches the verdict's read")
        self.assert_unknown(self.broken(verdict, "_review_of_head_at"),
                            "the reviewer's findings for the head did not parse")

    def test_the_failed_head_read_refuses(self) -> None:
        body = ("Codex Review: Something went wrong. Try again later by commenting “@codex review”.\n\n"
                f"```\nProvided git ref {HEAD} does not exist\n```")
        failed = feeds(comments=[comment(1, "2026-09-01T01:00:00Z", body)])
        self.assertEqual(run_state(failed).tok, "failed", "control: the fixture reaches the failed-head read")
        self.assert_unknown(self.broken(failed, "_review_of_head_at"),
                            "the reviewer's findings for the head did not parse")
        # A findings comment from before the failure leaves it standing; one edited since does not.
        for edited, want in (("2026-09-01T00:30:00Z", "failed"), ("2026-09-01T01:30:00Z", "idle")):
            with self.subTest(edited=edited):
                word = {**comment(2, "2026-09-01T00:20:00Z", (
                    f"Codex Review: two issues.\n\n**Reviewed commit:** `{HEAD[:10]}`")), "updated_at": edited}
                self.assertEqual(run_state(feeds(comments=[word, comment(1, "2026-09-01T01:00:00Z", body)])).tok, want)

    def test_the_completed_row_read_refuses(self) -> None:
        head = "fc6ff6a" + "0" * 33
        row = ("<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Review trigger |\n"
               "| --- | --- | --- | --- |\n| 📝 **Code Review** | ✅ **Completed** <relative-time"
               ' datetime="2026-09-27T01:10:51.510504Z">2026-09-27T01:10:51Z</relative-time> | `fc6ff6a` |'
               " New commits |")
        completed = feeds(head=head, head_at="2026-09-27T01:06:05Z",
                          reviews=[review(5, "b67e463" + "0" * 33, "2026-09-27T01:03:11Z")],
                          reactions=[reaction("eyes", "2026-09-27T01:06:53Z")],
                          comments=[comment(1, "2026-09-27T01:10:51Z", row)])
        self.assertEqual(run_state(completed).tok, "approved", "control: the fixture reaches the Completed row")
        self.assert_unknown(self.broken(completed, "_done_row"), "the summary comments feed did not parse")


class StatusLine(unittest.TestCase):
    def test_tokens(self) -> None:
        def line(tok: state.Token, age: int | None, merge: str, detail: str, pr: str = "7") -> str:
            return state.status_line(state.State(tok, age, merge, detail), "o/r", pr)

        self.assertEqual(line("approved", None, "dirty", "x"),
                         "approved (x); " + state.conflict_note("dirty", "o/r", "7"))
        self.assertIn("the next move is yours", line("idle", 5, "clean", "d"))
        self.assertNotIn("the next move is yours", line("idle", 5, "draft", "d"))
        self.assertIn("gh pr ready <pr> --repo o/r", line("idle", 5, "draft", "d", ""))
        self.assertIn("running 2m", line("reviewing", 125, "clean", "d"))

    def test_the_status_line_entry_keeps_pipes_in_the_detail_and_names_a_stranger(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status.run_line(session(feeds()), ["unknown|-|-|gh: 502 | Bad Gateway", "7"])
            status.run_line(session(feeds()), ["weird|-|-|", "7"])
        first, second = out.getvalue().splitlines()
        self.assertEqual(first, state.status_line(state.State("unknown", None, "-", "gh: 502 | Bad Gateway"), "o/r", "7"))
        self.assertEqual(second, "unrecognised state 'weird' — treat as unknown and retry")

    def test_threads_named_names_ten(self) -> None:
        rows = [tsv([str(i), "u", "p"]) for i in range(12)]
        n, shown = threads.threads_named(rows)
        self.assertEqual(n, 12)
        self.assertTrue(shown.endswith("9 by u on p, and 2 more"))



def thread(cid: int, original: Json, current: Json, resolved: bool = False, path: str = "a.sh") -> Json:
    """One reviewThreads node: the first comment's ids, author and its two commits as GraphQL
    serves them (``None`` for a commit it serves as null)."""
    def commit(oid: Json) -> Json:
        return None if oid is None else {"oid": oid}

    return {"id": f"T{cid}", "isResolved": resolved, "path": path,
            "comments": {"nodes": [{"fullDatabaseId": str(cid), "databaseId": cid, "author": {"login": "codex"},
                                    "originalCommit": commit(original), "commit": commit(current)}]}}


class ThreadsByHead(unittest.TestCase):
    """ludics-lite#587: the open threads counted on the head they were written on and on earlier
    heads, so a worker sees an earlier head's finding before pushing past it."""

    old = "b" * 40

    def rows(self, *nodes: Json) -> list[str]:
        return threads.open_rows({"nodes": list(nodes)})

    def test_rows_carry_both_commits_and_an_unread_one_as_a_dash(self) -> None:
        self.assertEqual(self.rows(thread(1, HEAD, HEAD)), [tsv(["1", "codex", "a.sh", HEAD, HEAD])])
        for name, oid in (("null", None), ("short", HEAD[:7]), ("upper", HEAD.upper()), ("number", 7)):
            with self.subTest(name):
                row = self.rows(thread(1, oid, oid))[0]
                self.assertEqual(tab_fields(row, 5)[3:], ["-", "-"])
        bare = self.rows({"isResolved": False, "path": "a.sh",
                          "comments": {"nodes": [{"fullDatabaseId": "9", "author": {"login": "c"}}]}})
        self.assertEqual(tab_fields(bare[0], 5), ["9", "c", "a.sh", "-", "-"], "fields the node lacks")
        with self.assertRaises(jq.JqError):
            self.rows({"isResolved": False, "path": "a.sh", "comments": {"nodes": [{"originalCommit": "x"}]}})

    def test_the_original_commit_decides_and_the_current_one_only_sub_counts(self) -> None:
        rows = self.rows(thread(1, HEAD, HEAD), thread(2, self.old, HEAD), thread(3, self.old, self.old),
                         thread(4, None, HEAD), thread(5, self.old, None))
        split = threads.threads_by_head(rows, HEAD)
        self.assertEqual(split.on_head, 1)
        self.assertEqual([tab_fields(r, 5)[0] for r in split.earlier], ["2", "3", "4", "5"],
                         "a thread whose origin does not read is an earlier head's, even on the head's lines")
        self.assertEqual(split.on_lines, 2, "2 and 4 still sit on the head's lines")
        none = threads.threads_by_head(rows, "")
        self.assertEqual((none.on_head, len(none.earlier)), (0, 5), "no head, nothing is on it")

    def test_the_line(self) -> None:
        rows = self.rows(thread(1, HEAD, HEAD), thread(2, self.old, HEAD), thread(3, self.old, self.old, path="b c.sh"))
        line = threads.threads_line(threads.OpenThreads(rows), HEAD)
        self.assertEqual(
            line,
            "review threads: 1 open on head aaaaaaa, 2 on earlier heads (1 of them on lines head aaaaaaa"
            " still has): 2 by codex on a.sh, 3 by codex on b\\ c.sh — answer and resolve these before"
            " pushing past them")
        self.assertEqual(threads.threads_line(threads.OpenThreads(self.rows(thread(1, HEAD, HEAD))), HEAD),
                         "review threads: 1 open on head aaaaaaa, 0 on earlier heads")
        self.assertEqual(threads.threads_line(threads.OpenThreads([]), HEAD), "review threads: none open")
        self.assertTrue(threads.threads_line(threads.OpenThreads(rows), "").startswith(
            "review threads: 3 open (the head did not read, so they are not split by head): 1 by codex"))
        unread = threads.threads_line(threads.WalkUnread("GraphQL did not answer"), HEAD)
        self.assertEqual(unread, "review threads: UNREAD — GraphQL did not answer; this is not 'none open'")

    def test_status_prints_the_split_from_the_one_walk_the_gate_shares(self) -> None:
        nodes = [thread(1, HEAD, HEAD), thread(2, self.old, self.old)]
        for name, reactions, walks in (("idle", [], 1), ("approved", [reaction("+1", iso(30))], 1)):
            with self.subTest(name):
                gh = feeds(reactions=reactions, reviews=[review(5, HEAD, iso(600))], head_at=iso(3600),
                           threads=nodes)
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                        mock.patch.dict("os.environ", {"SHIP_PR_TEST_CLOCK": ""}):
                    rc = status.run(session(gh), ["7"])
                lines = out.getvalue().splitlines()
                self.assertEqual(rc, 0)
                self.assertEqual(lines[1], "review threads: 1 open on head aaaaaaa, 1 on earlier heads: 2 by"
                                 " codex on a.sh — answer and resolve these before pushing past them", lines)
                self.assertEqual(gh.calls.count("graphql"), walks, "one walk, shared with the gate")
                self.assertEqual(gh.calls.count("repos/o/r/pulls/7"), 2, "and no second head read for it: the other is the tip's")

    def test_threads_named_reads_the_longer_row(self) -> None:
        n, shown = threads.threads_named([tsv(["1", "u", "p", HEAD, "-"])])
        self.assertEqual((n, shown), (1, "1 by u on p"))


if __name__ == "__main__":
    unittest.main()

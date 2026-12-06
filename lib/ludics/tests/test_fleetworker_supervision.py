"""ludics.fleetworker.supervision: ``prs`` ends a read that printed PRs with one line naming each
of them, so a reader's ``tail`` that cut the first PR line still names that PR (ludics#1050), and
shows each PR's peer-confirm round beside its review rounds (ludics#1543)."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from ludics.fleetworker import supervision
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.prreview.checkpoint import headed
from ludics.prreview.core import Json
from ludics.tests import fake
from ludics.tests.fake import Answer, When


def pr(number: int, branch: str) -> dict[str, object]:
    return {"number": number, "title": f"PR {number}", "headRefName": branch, "headRefOid": f"c{number}",
            "createdAt": "2026-11-10T16:48:32Z", "isDraft": False, "isCrossRepository": False,
            "closingIssuesReferences": []}


def posted(kind: str, verdict: str = "VERDICT: blocking (1 blocking, 0 suggestions)", n: int = 1) -> dict[str, object]:
    """A review-checkpoint post as ``wave review`` leaves it on the PR."""
    body = headed(kind, "abcdef1234567890" * 2 + "abcdef12", f"A finding.\n\n{verdict}\n")
    return {"html_url": f"https://github.com/o/r/pull/7#issuecomment-{n}",
            "body": body + "\n(Posted by the wave coordinator, Astra review checkpoint)\n"}


def comments(*pages: list[dict[str, object]]) -> Answer:
    """A paged ``issues/<pr>/comments`` read: one JSON document per page, as ``gh --paginate`` prints."""
    return Answer(stdout="".join(json.dumps(page) for page in pages) + "\n")


class PrsTally(unittest.TestCase):
    """The open-PR list, ``rounds``, ``checks`` and the head's date come from a fake pr-review.sh
    in a scratch checkout, run the way ``cmd_prs`` runs it: through the binary."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-prs-tally."))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.helper = fake.FakeTool("pr-review.sh")
        self.addCleanup(shutil.rmtree, self.helper.dir, ignore_errors=True)
        scripts = os.path.join(self.root, "ship-pr", "scripts")
        os.makedirs(scripts)
        wrapper = os.path.join(scripts, "pr-review.sh")
        with open(wrapper, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nexec "{os.path.join(self.helper.dir, "pr-review.sh")}" "$@"\n')
        os.chmod(wrapper, 0o755)
        self.cfg = load_config(os.path.join(self.root, "issue-wave", "scripts", "fleet-worker.sh"),
                               {"FLEET_LOCAL_BOX": ""}, host="unmapped")

    def answer(self, listing: list[dict[str, object]], *confirms: tuple[int, Answer]) -> None:
        """The reads, every PR's comments holding no checkpoint post unless ``confirms`` gives
        ``(PR number, its comments read's answer)``."""
        self.helper.route(
            (When(prefix=("retry", "--read", "pr", "list")), Answer(stdout=json.dumps(listing))),
            *((When(prefix=("retry", "--read", "api", "--paginate", f"repos/o/r/issues/{n}/comments?per_page=100")), a)
              for n, a in confirms),
            (When(prefix=("retry", "--read", "api", "--paginate")), comments([{"html_url": "u", "body": "LGTM"}])),
            (When(prefix=("rounds",)), Answer(stdout="rounds: n=1 threshold=off first=0\n")),
            (When(prefix=("checks",)), Answer(stdout="green\nchecks: verdict=green branch=current\n")),
            (When(prefix=("retry", "--read", "api")), Answer(stdout="2026-11-10T17:10:00Z\n")),
        )

    def prs(self, *args: str) -> tuple[int, list[str]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = supervision.cmd_prs(self.cfg, ["o/r", *args])
        return rc, out.getvalue().splitlines()

    def test_the_last_line_names_every_pr_printed_in_order(self) -> None:
        self.answer([pr(1880, "claude/w1110-2036"), pr(1877, "claude/w1110-2027"), pr(1878, "claude/w1110-2102")])
        rc, lines = self.prs()
        self.assertEqual(rc, 0, lines)
        self.assertEqual([line.split(" ")[0] for line in lines[:-1]], ["o/r#1877", "o/r#1878", "o/r#1880"])
        self.assertEqual(lines[-1], "PRS o/r: 3 open PRs listed above: #1877 #1878 #1880")

    def test_the_prs_due_are_named_on_a_line_of_the_reads_own_above_the_last(self) -> None:
        """The wave heartbeat's ``converge`` wake reads this line, never a PR line: that ends in a title."""
        listing = [pr(7, "claude/issue-7"), pr(9, "claude/issue-9"), pr(12, "claude/issue-12")]
        listing[0]["title"] = "a title" + supervision.converge_note("9", "unknown", "5")
        self.helper.route(
            (When(prefix=("retry", "--read", "pr", "list")), Answer(stdout=json.dumps(listing))),
            (When(prefix=("retry", "--read", "api", "--paginate")), comments([])),
            (When(prefix=("rounds", "o/r#7")), Answer(stdout="rounds: n=1 threshold=off first=0\n")),
            (When(prefix=("rounds",)), Answer(stdout="rounds: n=6 threshold=off first=0\n")),
            (When(prefix=("checks",)), Answer(stdout="green\nchecks: verdict=green branch=current\n")),
            (When(prefix=("retry", "--read", "api")), Answer(stdout="2026-11-10T17:10:00Z\n")),
        )
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertEqual(lines[-2:], ["PRS o/r: CONVERGE due: #9 #12", "PRS o/r: 3 open PRs listed above: #7 #9 #12"])
        self.assertEqual(supervision.prs_sets(lines), (frozenset({"o/r#9", "o/r#12"}), frozenset({"o/r#7", "o/r#9", "o/r#12"})),
                         "the PR whose title quotes a note is listed and not due")
        self.answer(listing)
        rc, lines = self.prs()
        self.assertEqual(rc, 0, lines)
        self.assertEqual([line for line in lines if line.startswith("PRS ")], ["PRS o/r: 3 open PRs listed above: #7 #9 #12"],
                         "a read with no PR due prints no due line")
        self.assertEqual(supervision.prs_sets(lines)[0], frozenset())

    def test_a_tail_that_cut_the_first_pr_line_still_names_that_pr(self) -> None:
        """The heartbeat of ludics#1050: read through ``tail``, its first PR line was gone."""
        self.answer([pr(n, f"claude/w1110-{n}") for n in (1877, 1878, 1880, 1881, 1882, 1883)])
        _, lines = self.prs()
        kept = lines[-5:]
        self.assertFalse(any(line.startswith("o/r#1877 ") for line in kept), kept)
        self.assertIn("#1877", kept[-1].split(" "))

    def test_one_pr_is_spelled_in_the_singular(self) -> None:
        self.answer([pr(7, "claude/issue-7")])
        _, lines = self.prs()
        self.assertEqual(lines[-1], "PRS o/r: 1 open PR listed above: #7")

    def test_a_read_with_no_pr_ends_with_its_no_open_prs_line_alone(self) -> None:
        self.answer([])
        rc, lines = self.prs()
        self.assertEqual((rc, lines), (0, ["PRS o/r: no open PRs"]))

    def test_the_steady_line_cuts_only_the_fields_that_move_with_the_clock(self) -> None:
        self.answer([pr(7, "claude/issue-7")])
        line = self.prs()[1][0]
        self.assertRegex(line, r" head=[0-9]", "the writer prints the head's age (the line steady_prs_line reads)")
        self.assertEqual(supervision.steady_prs_line(line), "o/r#7 rounds=1 confirms=0 ci=green branch=current claude/issue-7: PR 7")
        for written, steady in (
                ("o/r#7 rounds=2 ci=red branch=behind head=3h2m merge-build=412s/1800s draft claude/x: T head=1m",
                 "o/r#7 rounds=2 ci=red branch=behind merge-build=running/1800s draft claude/x: T head=1m"),
                ("o/r#7 rounds=2 ci=green branch=current head=9m merge-build=waiting(window,61s) claude/x: T",
                 "o/r#7 rounds=2 ci=green branch=current merge-build=waiting(window) claude/x: T"),
                ("o/r#7 rounds=2 ci=green branch=current head=? merge-build=waiting(slot) claude/x: T",
                 "o/r#7 rounds=2 ci=green branch=current merge-build=waiting(slot) claude/x: T"),
                ("PRS o/r: 1 open PR listed above: #7", "PRS o/r: 1 open PR listed above: #7")):
            self.assertEqual(supervision.steady_prs_line(written), steady)

    def test_each_pr_shows_its_peer_confirm_round_beside_its_review_rounds(self) -> None:
        """ludics#1543: a PR at its third confirm looked quiet. Only posts whose heading reads
        ``confirm`` count, across every page; a PR with none reads confirms=0 (the negative control)."""
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")],
                    (9, comments([posted("at-open", n=1), {"html_url": "u", "body": "a plain comment"}, posted("confirm", n=2)],
                                 [posted("confirm", "VERDICT: clean", n=3),
                                  {"html_url": "u", "body": "### Review checkpoint (confirm): head ABCDEF12\n\nVERDICT: clean\n"
                                   "(Posted by the wave coordinator, Astra review checkpoint)"}])))
        rc, lines = self.prs()
        self.assertEqual(rc, 0, lines)
        self.assertRegex(lines[0], r"^o/r#7 rounds=1 confirms=0 ci=green ")
        self.assertRegex(lines[1], r"^o/r#9 rounds=1 confirms=2 ci=green ",
                         "two confirms over two pages; the at-open post, a plain comment and an unread heading are none")
        self.assertNotIn("CONVERGE", "\n".join(lines))
        self.assertIn(["retry", "--read", "api", "--paginate", "repos/o/r/issues/9/comments?per_page=100"],
                      [call[:5] for call in self.helper.calls()])

    def test_a_pr_at_the_confirm_flag_joins_the_due_line(self) -> None:
        """The heartbeat's ``converge`` wake reads the due line, so a confirm-due PR wakes it with no
        change in wave.py; under the flag it does not."""
        flagged = [posted("confirm", n=i) for i in range(supervision.CONFIRM_FLAG)]
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")],
                    (7, comments(flagged[:-1])), (9, comments(flagged)))
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertNotIn("CONVERGE", lines[0])
        self.assertTrue(lines[1].endswith(f"PR 9 -- CONVERGE: {supervision.CONFIRM_FLAG} peer-confirm rounds"
                                          f" (flag at {supervision.CONFIRM_FLAG}): read the confirm thread before the next round"), lines)
        self.assertEqual(lines[-2], "PRS o/r: CONVERGE due: #9/confirms")
        self.assertEqual(supervision.prs_sets(lines)[0], frozenset({"o/r#9/confirms"}))
        self.assertEqual(supervision.due_pr("o/r#9/confirms"), "o/r#9")
        self.assertEqual(supervision.CONFIRM_FLAG, 3, "the third confirm, the round wavereview's steer starts at")

    def test_a_pr_due_for_both_reasons_is_named_once_per_reason(self) -> None:
        """So the heartbeat wakes on the second reason of a PR already due for the first."""
        listing = [pr(9, "claude/issue-9")]
        self.helper.route(
            (When(prefix=("retry", "--read", "pr", "list")), Answer(stdout=json.dumps(listing))),
            (When(prefix=("retry", "--read", "api", "--paginate")),
             comments([posted("confirm", n=i) for i in range(supervision.CONFIRM_FLAG)])),
            (When(prefix=("rounds",)), Answer(stdout="rounds: n=6 threshold=off first=0\n")),
            (When(prefix=("checks",)), Answer(stdout="green\nchecks: verdict=green branch=current\n")),
            (When(prefix=("retry", "--read", "api")), Answer(stdout="2026-11-10T17:10:00Z\n")),
        )
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertIn(" -- CONVERGE: 6 review rounds with findings (flag at 5): send the convergence policy -- CONVERGE: 3 peer-confirm rounds", lines[0])
        self.assertEqual(lines[-2], "PRS o/r: CONVERGE due: #9 #9/confirms")
        self.assertEqual(supervision.prs_sets(lines)[0], frozenset({"o/r#9", "o/r#9/confirms"}))

    def test_an_unread_confirm_count_reads_as_a_question_mark_and_exit_4_never_0(self) -> None:
        for answer in (Answer(rc=3), Answer(rc=1), Answer(stdout="not json"), Answer(stdout='{"message": "Not Found"}'),
                       Answer(stdout=""), comments([{"body": "no url"}])):
            with self.subTest(answer=answer):
                self.answer([pr(7, "claude/issue-7")], (7, answer))
                rc, lines = self.prs()
                self.assertEqual(rc, 4, lines)
                self.assertRegex(lines[0], r"^o/r#7 rounds=1 confirms=\? ci=green ")


class ClosingReferences(unittest.TestCase):
    """Use a fake gh 2.46 through the retry wrapper; never supply closing JSON via pr list."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-closing-refs."))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "ship-pr", "scripts"))
        self.cfg = load_config(os.path.join(self.root, "issue-wave", "scripts", "fleet-worker.sh"),
                               {"FLEET_LOCAL_BOX": ""}, host="unmapped")
        self.gh = fake.FakeTool("gh")
        self.addCleanup(shutil.rmtree, self.gh.dir, ignore_errors=True)
        self.gh.__enter__()
        self.addCleanup(self.gh.__exit__, None, None, None)
        self.wrapper = os.path.join(self.root, "ship-pr", "scripts", "pr-review.sh")
        with open(self.wrapper, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nshift 2\nexec gh "$@"\n')
        os.chmod(self.wrapper, 0o755)
        record = {"request": {"wave": "w", "issue": "o/r#42"}}
        self.registry = mock.patch.object(supervision, "listing", return_value=Done(0, json.dumps([record])))
        self.registry.start()
        self.addCleanup(self.registry.stop)

    def page(self, numbers: list[int], more: bool = False, total: int = 1) -> dict[str, object]:
        return {"data": {"repository": {"pullRequest": {"number": 7, "closingIssuesReferences": {
            "totalCount": total, "pageInfo": {"hasNextPage": more, "endCursor": "cursor" if more else None},
            "nodes": [{"number": n, "repository": {"name": "r", "owner": {"login": "o"}}} for n in numbers]}}}}}

    def route(self, pages: list[object], rc: int = 0) -> None:
        row = pr(7, "feature")
        del row["closingIssuesReferences"]
        self.gh.route(
            (When(prefix=("pr", "list"), text=("closingIssuesReferences",)), Answer(rc=2)),
            (When(prefix=("pr", "list")), Answer(stdout=json.dumps([row]))),
            (When(prefix=("api", "graphql"), text=("closingIssuesReferences",)),
             Answer(rc=rc, stdout="\n".join(json.dumps(p) for p in pages))),
        )

    def selection(self, limit: str = "1000") -> tuple[int, list[supervision.PrRow] | None, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc, rows = supervision.open_prs(self.cfg, "SIBLING-SCAN", "o/r", "w", self.wrapper, limit)
        return rc, rows, out.getvalue()

    def test_graphql_complete_population_selects_the_closing_pr(self) -> None:
        self.route([self.page([42])])
        rc, rows, out = self.selection()
        self.assertEqual(rc, 0, out)
        self.assertEqual([r.number for r in rows or []], ["7"])
        calls = self.gh.calls()
        self.assertIn("--paginate", calls[-1])
        self.assertIn("number=7", calls[-1])
        self.assertNotIn("closingIssuesReferences", calls[0][-1])

    def test_selection_uses_enriched_pages_even_if_sort_copies_rows(self) -> None:
        self.route([self.page([42])])
        original = supervision.sorted_prs

        def copying_sort(doc: Json) -> list[Json]:
            return original(json.loads(json.dumps(doc)))

        with mock.patch.object(supervision, "sorted_prs", side_effect=copying_sort):
            rc, rows, out = self.selection()
        self.assertEqual(rc, 0, out)
        self.assertEqual([r.number for r in rows or []], ["7"])

    def test_refused_closing_read_names_the_pr_and_helper_exit(self) -> None:
        self.route([], rc=2)
        rc, rows, out = self.selection()
        self.assertEqual(rc, 1, out)
        self.assertIsNone(rows)
        self.assertIn("closing references of o/r#7", out)
        self.assertIn("pr-review.sh exit 2", out)
        self.assertNotIn("did not parse", out)

    def test_graphql_pagination_finds_a_reference_on_the_second_page(self) -> None:
        self.route([self.page([41], True, 2), self.page([42], total=2)])
        rc, rows, out = self.selection()
        self.assertEqual(rc, 0, out)
        self.assertEqual([r.number for r in rows or []], ["7"])

    def test_graphql_partial_population_is_refused(self) -> None:
        cases: list[list[object]] = [
            [], [self.page([42], True)], [self.page([42], total=2)],
            [self.page([42], True, 2), self.page([42], total=2)],
            [self.page([41], True, 2), self.page([42], total=3)],
            [self.page([42]), self.page([41])],
            [{"data": {"repository": {"pullRequest": None}}}],
            [{**self.page([42]), "errors": [{"message": "partial data"}]}],
        ]
        for pages in cases:
            with self.subTest(pages=pages):
                self.route(pages)
                rc, rows, out = self.selection()
                self.assertEqual(rc, 1, out)
                self.assertIsNone(rows)
                self.assertIn("REFUSED", out)

    def test_graphql_unreachable_is_not_an_empty_selection(self) -> None:
        self.route([], rc=3)
        rc, rows, out = self.selection()
        self.assertEqual(rc, 4, out)
        self.assertIsNone(rows)
        self.assertIn("UNREACHABLE", out)

    def test_open_population_cap_still_blocks_a_complete_claim(self) -> None:
        self.route([self.page([42])])
        rc, rows, out = self.selection("1")
        self.assertEqual(rc, 4, out)
        self.assertEqual([r.number for r in rows or []], ["7"])
        self.assertIn("INCOMPLETE", out)


if __name__ == "__main__":
    unittest.main()

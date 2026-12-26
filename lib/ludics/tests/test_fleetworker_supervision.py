"""ludics.fleetworker.supervision: ``prs`` ends a read that printed PRs with one line naming each
of them, so a reader's ``tail`` that cut the first PR line still names that PR (ludics#1050), and
shows each PR's peer-confirm round beside its review rounds (ludics#1543)."""

import contextlib
import dataclasses
import io
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from unittest import mock

from ludics.fleetworker import supervision, wave
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.prreview.core import Json
from ludics.tests import fake
from ludics.tests.fake import Answer, When


def pr(number: int, branch: str) -> dict[str, object]:
    return {"number": number, "title": f"PR {number}", "headRefName": branch, "headRefOid": f"c{number}",
            "createdAt": "2026-11-10T16:48:32Z", "isDraft": False, "isCrossRepository": False,
            "closingIssuesReferences": []}


def trailer(n: int | str = 1, confirms: str = "0", threshold: str = "off") -> Answer:
    """``pr-review.sh rounds``'s output: its confirm line, then its trailer (unchanged by ludics#1543)."""
    first = "unknown" if n == "unknown" else "0"
    return Answer(stdout=f"review rounds with findings: {n}\nconfirms: n={confirms}\nrounds: n={n} threshold={threshold} first={first}\n")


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

    def answer(self, listing: list[dict[str, object]], *rounds: tuple[int, Answer]) -> None:
        """The reads, every PR at one round and no confirm unless ``rounds`` gives ``(PR number,
        its rounds answer)``."""
        self.helper.route(
            (When(prefix=(*supervision.POLLED_READ, "pr", "list")), Answer(stdout=json.dumps(listing))),
            *((When(prefix=("rounds", f"o/r#{n}")), a) for n, a in rounds),
            (When(prefix=("rounds",)), trailer()),
            (When(prefix=("checks",)), Answer(stdout="green\nchecks: verdict=green branch=current\n")),
            (When(prefix=(*supervision.POLLED_READ, "api")), Answer(stdout="2026-11-10T17:10:00Z\n")),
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
            (When(prefix=(*supervision.POLLED_READ, "pr", "list")), Answer(stdout=json.dumps(listing))),
            (When(prefix=("rounds", "o/r#7")), trailer(1)),
            (When(prefix=("rounds",)), trailer(6)),
            (When(prefix=("checks",)), Answer(stdout="green\nchecks: verdict=green branch=current\n")),
            (When(prefix=(*supervision.POLLED_READ, "api")), Answer(stdout="2026-11-10T17:10:00Z\n")),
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

    def test_the_heads_age_names_the_date_it_is_by(self) -> None:
        """ludics#2120: a head pushed today from an old commit reads as the commit's age, so the line says so."""
        def clock(seconds: int) -> str:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1_800_000_000 - seconds))

        for date, created, said in ((clock(10_920), clock(200_000), "3h2m(commit)"), (clock(200_000), clock(540), "9m(opened)"),
                                    ("", clock(180_000), "2d2h(opened)"), (clock(60), "", "1m(commit)"),
                                    (clock(60), clock(60), "1m(commit)"), ("", "", "?"), (clock(-60), "", "?")):
            self.assertEqual(supervision.head_age(date, created, 1_800_000_000), said)

    def test_the_steady_line_cuts_only_the_fields_that_move_with_the_clock(self) -> None:
        self.answer([pr(7, "claude/issue-7")])
        line = self.prs()[1][0]
        self.assertRegex(line, r" head=[0-9]+\S*\(commit\) ", "the writer prints the head's age (the line steady_prs_line reads)")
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
        """ludics#1543: a PR at its third confirm looked quiet. The round is ``pr-review.sh rounds``'
        confirm line (counted off the comments feed it reads, inside the polling budget), so ``prs``
        makes no read of its own for it; a PR with none reads confirms=0."""
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")], (9, trailer(confirms="2")))
        rc, lines = self.prs()
        self.assertEqual(rc, 0, lines)
        self.assertRegex(lines[0], r"^o/r#7 rounds=1 confirms=0 ci=green ")
        self.assertRegex(lines[1], r"^o/r#9 rounds=1 confirms=2 ci=green ")
        self.assertNotIn("CONVERGE", "\n".join(lines))
        self.assertFalse([call for call in self.helper.calls() if any("/comments" in arg for arg in call)],
                         "no comments read beside rounds' own")

    def test_a_pr_at_the_confirm_flag_is_named_on_its_own_due_line(self) -> None:
        """The heartbeat's ``converge`` wake reads it; under the flag nothing is due."""
        flag = supervision.CONFIRM_FLAG
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")],
                    (7, trailer(confirms=str(flag - 1))), (9, trailer(confirms=str(flag))))
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertNotIn("CONVERGE", lines[0])
        self.assertTrue(lines[1].endswith(f"PR 9 -- CONVERGE: {flag} peer-confirm rounds"
                                          f" (flag at {flag}): read the confirm thread before the next round"), lines)
        self.assertEqual(lines[-2], "PRS o/r: CONVERGE confirms due: #9")
        self.assertEqual(supervision.prs_sets(lines)[0], frozenset({"o/r#9/confirms"}))
        self.assertEqual(supervision.due_pr("o/r#9/confirms"), "o/r#9")
        self.assertEqual(flag, 3, "the third confirm, the round wavereview's steer starts at")

    def test_a_pr_due_for_both_reasons_keeps_the_review_rounds_line_in_its_old_shape(self) -> None:
        """Each reason its own key, so the heartbeat wakes on the second reason of a PR already due
        for the first; the review-rounds line stays PR numbers alone, so a heartbeat still running the
        previous ``prs_sets`` reads it whole (the base's grammar, below) and passes the confirms line by."""
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")],
                    (7, trailer(6, "0")), (9, trailer(6, str(supervision.CONFIRM_FLAG))))
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertIn(" -- CONVERGE: 6 review rounds with findings (flag at 5): send the convergence policy"
                      " -- CONVERGE: 3 peer-confirm rounds", lines[1])
        self.assertEqual(lines[-3:-1], ["PRS o/r: CONVERGE confirms due: #9", "PRS o/r: CONVERGE due: #7 #9"])
        self.assertEqual(supervision.prs_sets(lines)[0], frozenset({"o/r#7", "o/r#9", "o/r#9/confirms"}))
        base_due = re.compile(r"PRS (\S+): CONVERGE due:((?: #[0-9]+)+)")  # 23b880e2's _DUE_LINE
        self.assertEqual([line for line in lines if base_due.fullmatch(line)], ["PRS o/r: CONVERGE due: #7 #9"])

    def test_each_round_past_ship_prs_cap_is_a_due_key_of_its_own(self) -> None:
        """ludics#1653: a PR already due keeps its review-rounds key as its rounds climb, so a native
        worker running rounds past the cap in one turn woke nobody (t926, #1615: rounds 14 to 21).
        The cap is the rounds trailer's threshold, which ``prs`` no longer forces off; each round past
        it is keyed ``<repo>#<n>/round<r>``, on a line of its own the base's grammar passes by."""
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9"), pr(12, "claude/issue-12")],
                    (7, trailer(6, threshold="6")), (9, trailer(7, threshold="6")), (12, trailer(9, threshold="off")))
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertNotIn("cap", lines[0], "at the cap is not past it")
        self.assertTrue(lines[1].endswith(" -- CONVERGE: round 7 past ship-pr's 6-round cap:"
                                          " read the worker's transcript tail and hold it to the cap"), lines)
        self.assertNotIn("cap", lines[2], "no cap set, none to pass")
        self.assertEqual(lines[-3:-1], ["PRS o/r: CONVERGE past the 6-round cap: #9/7", "PRS o/r: CONVERGE due: #7 #9 #12"])
        self.assertEqual(supervision.prs_sets(lines)[0], frozenset({"o/r#7", "o/r#9", "o/r#12", "o/r#9/round7"}))
        self.assertEqual(supervision.due_pr("o/r#9/round7"), "o/r#9")
        self.assertEqual(supervision.due_pr("o/r#9"), "o/r#9")
        base_due = re.compile(r"PRS (\S+): CONVERGE due:((?: #[0-9]+)+)")  # 23b880e2's _DUE_LINE
        self.assertEqual([line for line in lines if base_due.fullmatch(line)], ["PRS o/r: CONVERGE due: #7 #9 #12"])
        self.answer([pr(9, "claude/issue-9")], (9, trailer(8, threshold="6")))
        self.assertEqual(supervision.prs_sets(self.prs()[1])[0], frozenset({"o/r#9", "o/r#9/round7", "o/r#9/round8"}),
                         "the next round adds a key, and every round past the cap keeps one")

    def test_the_rounds_read_passes_ship_prs_threshold_through(self) -> None:
        """The cap is the helper's to resolve: ``prs`` sets no SHIP_PR_ROUND_THRESHOLD of its own."""
        self.answer([pr(7, "claude/issue-7")])
        wrapper = os.path.join(self.root, "ship-pr", "scripts", "pr-review.sh")
        with open(wrapper, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nif [ "$1" = rounds ]; then\n'
                    "  printf 'x\\nconfirms: n=0\\nrounds: n=5 threshold=%s first=0\\n' \"${SHIP_PR_ROUND_THRESHOLD-unset}\"; exit 0\nfi\n"
                    f'exec "{os.path.join(self.helper.dir, "pr-review.sh")}" "$@"\n')
        for env, shown in (({}, "unset"), ({"SHIP_PR_ROUND_THRESHOLD": "4"}, "4")):
            with self.subTest(env=env):
                self.cfg = dataclasses.replace(self.cfg, env={**self.cfg.env, **env})
                rc, lines = self.prs()
                self.assertEqual(rc, 4 if shown == "unset" else 1, lines)
                if shown == "4":
                    self.assertEqual(lines[-3], "PRS o/r: CONVERGE past the 4-round cap: #7/5")

    def test_a_count_the_helper_could_not_make_still_flags_a_read_confirm_round(self) -> None:
        """The confirm line stands apart from the trailer: a PR whose review rounds are unread (its
        reviews read failed) still shows its third confirm, due on the confirms line, exit 1."""
        self.answer([pr(7, "claude/issue-7")], (7, trailer("unknown", "3")))
        rc, lines = self.prs()
        self.assertEqual(rc, 1, lines)
        self.assertRegex(lines[0], r"^o/r#7 rounds=\? confirms=3 ci=green .* -- CONVERGE: 3 peer-confirm rounds")
        self.assertEqual(lines[-2], "PRS o/r: CONVERGE confirms due: #7")

    def test_an_unread_confirm_round_reads_as_a_question_mark_and_exit_4_never_0(self) -> None:
        for answer in (trailer(confirms="unknown"),
                       Answer(stdout="review rounds with findings: 1\nrounds: n=1 threshold=off first=0\n"),  # no confirm line
                       Answer(stdout="rounds: n=1 threshold=off first=0\n"),
                       Answer(stdout="confirms: n=\nrounds: n=1 threshold=off first=0\n")):
            with self.subTest(answer=answer):
                self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")], (7, answer))
                rc, lines = self.prs()
                self.assertEqual(rc, 4, lines)
                self.assertRegex(lines[0], r"^o/r#7 rounds=(1|\?) confirms=\? ci=green ")
                self.assertRegex(lines[1], r"^o/r#9 rounds=1 confirms=0 ci=green ", "the other PR reads whole")
        self.answer([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")], (7, trailer(confirms="unknown")), (9, trailer(6)))
        rc, lines = self.prs()
        self.assertEqual(rc, 1, "a flag on another PR wins over an unread round, as for review rounds")


    def test_a_head_date_the_budget_held_is_said_and_is_a_read_that_did_not_answer(self) -> None:
        held = Answer(rc=3, stdout="retry: held: quota hold until 12:00:00Z; no call was made\n")
        self.helper.route(
            (When(prefix=(*supervision.POLLED_READ, "pr", "list")),
             Answer(stdout=json.dumps([pr(7, "claude/issue-7"), pr(9, "claude/issue-9")]))),
            (When(prefix=("rounds",)), trailer()),
            (When(prefix=("checks",)), Answer(stdout="green\nchecks: verdict=green branch=current\n")),
            (When(prefix=(*supervision.POLLED_READ, "api")), held),
        )
        rc, lines = self.prs()
        self.assertEqual(rc, 4, lines)
        self.assertEqual(lines[-2:], [
            "PRS UNREACHABLE: reads of o/r #7 (head date) #9 (head date) were held by the polling budget: quota hold"
            " until 12:00:00Z; no call was made. What such a read did not fill is unread, and head= without its"
            " head date is the PR's own age",
            "PRS o/r: 2 open PRs listed above: #7 #9"])
        self.assertEqual(supervision.prs_sets(lines), (frozenset(), frozenset({"o/r#7", "o/r#9"})),
                         "the heartbeat's reader, an older one included, passes the line by")

    def test_a_hold_that_ended_before_the_next_read_is_still_said(self) -> None:
        """Each read's hold is that read's: one that answered after it does not hide it, a green build
        whose branch comparison was held included."""
        why = "quota hold until 12:00:00Z; no call was made"
        read = Answer(stdout="green\nchecks: verdict=green branch=current\n")
        self.helper.route(
            (When(prefix=(*supervision.POLLED_READ, "pr", "list")),
             Answer(stdout=json.dumps([pr(n, f"claude/issue-{n}") for n in (7, 9, 12)]))),
            (When(prefix=("rounds", "o/r#7")),
             Answer(rc=3, stdout=f"UNKNOWN\nrounds: held: {why}\nconfirms: n=2\nrounds: n=unknown threshold=off first=unknown\n")),
            (When(prefix=("rounds",)), trailer()),
            (When(prefix=("checks", "o/r#9")),
             Answer(stdout=f"green\nunread\nchecks: held: {why}\nchecks: verdict=green branch=unread\n")),
            (When(prefix=("checks",)), read),
            (When(prefix=(*supervision.POLLED_READ, "api")), Answer(stdout="2026-11-10T16:48:32Z\n")),
        )
        rc, lines = self.prs()
        self.assertEqual(rc, 4, lines)
        self.assertRegex(lines[0], r"\Ao/r#7 rounds=\? confirms=2 ci=green branch=current ")
        self.assertRegex(lines[1], r"\Ao/r#9 rounds=1 confirms=0 ci=green branch=unread ")
        self.assertTrue(lines[3].startswith(f"PRS UNREACHABLE: reads of o/r #7 (rounds) #9 (checks) were held by the polling budget: {why}."), lines)
        self.assertEqual(lines[4:], ["PRS o/r: 3 open PRs listed above: #7 #9 #12"])

        self.helper.route(
            (When(prefix=(*supervision.POLLED_READ, "pr", "list")), Answer(stdout=json.dumps([pr(9, "claude/issue-9")]))),
            (When(prefix=("rounds",)), trailer()),
            (When(prefix=("checks",)),
             Answer(stdout=f"green\nunread\nchecks: held: {why}\nchecks: verdict=green branch=unread\n")),
            (When(prefix=(*supervision.POLLED_READ, "api")), Answer(stdout="2026-11-10T16:48:32Z\n")),
        )
        rc, lines = self.prs()
        self.assertEqual((rc, len(lines)), (4, 3), lines)
        self.assertIn("#9 (checks)", lines[1])


class HeldByTheBudget(unittest.TestCase):
    """``prs`` through the checkout's own pr-review.sh while a quota hold stands (ludics#1628)."""

    def test_a_held_list_is_said_and_never_empty(self) -> None:
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-prs-held."))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        checkout = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
        holds = os.path.join(root, "quota-holds")
        os.mkdir(holds)
        until = int(time.time()) + 3600
        with open(os.path.join(holds, f"{until}.planted"), "w", encoding="utf-8") as f:
            f.write("graphql\t3600\tits headers\n")
        cfg = load_config(os.path.join(checkout, "issue-wave", "scripts", "fleet-worker.sh"),
                          {"FLEET_LOCAL_BOX": ""}, host="unmapped")
        out = io.StringIO()
        with fake.FakeTool("gh") as gh, mock.patch.dict(os.environ, {"SHIP_PR_STATE_DIR": root}):
            gh.script(Answer(stdout="[]\n"))
            with contextlib.redirect_stdout(out):
                rc = supervision.cmd_prs(cfg, ["o/r"])
            self.assertEqual(gh.calls(), [], "no request while the hold stands")
        lines = out.getvalue().splitlines()
        self.assertEqual((rc, len(lines)), (4, 1), lines)
        self.assertRegex(lines[0], r"\APRS UNREACHABLE: the open PRs of o/r did not answer \(held by the polling budget:"
                                   r" quota hold until .*; no call was made\)\Z")
        self.assertEqual(supervision.prs_sets(lines), (frozenset(), None), "a read that did not finish, not an empty list")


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
            f.write('#!/bin/sh\n[ "$1" != retry ] || shift 3\nexec gh "$@"\n')
        os.chmod(self.wrapper, 0o755)
        record = {"request": {"wave": "w", "issue": "o/r#42"}}
        self.registry = mock.patch.object(supervision, "listing", return_value=Done(0, json.dumps([record])))
        self.registry.start()
        self.addCleanup(self.registry.stop)

    def page(self, numbers: list[int], more: bool = False, total: int = 1, of: int = 7) -> dict[str, object]:
        return {"data": {"repository": {"pullRequest": {"number": of, "closingIssuesReferences": {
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
            rc, rows, _ = supervision.open_prs(self.cfg, "SIBLING-SCAN", "o/r", "w", self.wrapper, limit)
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

    def test_a_held_closing_or_cross_reference_read_is_said(self) -> None:
        held = Answer(rc=3, stdout="retry: held: quota hold until 12:00:00Z\n")
        why = "did not answer (held by the polling budget: quota hold until 12:00:00Z)"
        row = pr(7, "feature")
        del row["closingIssuesReferences"]
        listed = (When(prefix=("pr", "list")), Answer(stdout=json.dumps([row])))
        self.gh.route(listed, (When(prefix=("api", "graphql")), held))
        rc, rows, out = self.selection()
        self.assertEqual((rc, rows), (4, None), out)
        self.assertIn(f"SIBLING-SCAN UNREACHABLE: the closing references of o/r#7: closing references {why}", out)
        self.gh.route(listed, (When(prefix=("api", "graphql"), text=("closingIssuesReferences",)),
                               Answer(stdout=json.dumps(self.page([], total=0)))),
                      (When(prefix=("api", "graphql")), held))
        rc, rows, out = self.selection()
        self.assertEqual((rc, rows), (4, []), out)
        self.assertIn(f"SIBLING-SCAN UNREACHABLE: the cross-references of o/r#42 {why}, so a PR", out)

    def test_an_unanswered_cross_reference_read_leaves_the_list_open(self) -> None:
        """The PR it would have named may be open, so neither closing line certifies the list: the
        heartbeat would drop that PR's due keys (``wave.next_converge``)."""
        held = Answer(rc=3, stdout="retry: held: quota hold until 12:00:00Z\n")
        outage = Answer(rc=3)
        refused = Answer(rc=1)
        for closes, shown in (([], "none"), ([42], "#7")):
            for name, xref in (("held", held), ("outage", outage), ("refused", refused)):
                with self.subTest(shown=shown, xref=name):
                    rows = [pr(7, "feature"), pr(8, "other")]
                    for row in rows:
                        del row["closingIssuesReferences"]
                    self.gh.route(
                        (When(prefix=("pr", "list")), Answer(stdout=json.dumps(rows))),
                        (When(prefix=("api", "graphql"), text=("closingIssuesReferences", "number=7")),
                         Answer(stdout=json.dumps(self.page(closes, total=len(closes))))),
                        (When(prefix=("api", "graphql"), text=("closingIssuesReferences",)), Answer(stdout=json.dumps(self.page([], total=0, of=8)))),
                        (When(prefix=("api", "graphql")), xref),
                        (When(prefix=("rounds",)), trailer()),
                        (When(prefix=("checks",)), Answer(stdout="checks: verdict=green branch=current\n")),
                        (When(prefix=("api",)), Answer(stdout="2026-11-10T16:48:32Z\n")),
                    )
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        rc = supervision.cmd_prs(self.cfg, ["o/r", "--wave", "w"])
                    lines = out.getvalue().splitlines()
                    self.assertEqual([line.split(" ")[0] for line in lines if line.startswith("o/r#")],
                                     ["o/r#7"] if closes else [], lines)
                    listed = supervision.prs_sets(lines)[1]
                    if name == "refused":
                        self.assertEqual((rc, listed), (1, frozenset({"o/r#7"} if closes else ())), lines)
                        continue
                    self.assertEqual((rc, listed), (4, None), lines)
                    self.assertEqual(lines[-1], "PRS UNFINISHED o/r: a cross-reference read did not answer, so this is"
                                                f" not the whole list; listed above: {shown}")
                    due = frozenset({"o/r#8"})
                    self.assertEqual(wave.next_converge(due, lines), due, "a PR due before stays due")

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

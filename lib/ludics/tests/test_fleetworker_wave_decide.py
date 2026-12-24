"""Wave decisions and their issue records."""

import contextlib
import json
import os
import unittest
from collections.abc import Callable, Generator
from typing import Any
from unittest import mock

from ludics.fleetworker import wavedecide, waveprep
from ludics.fleetworker.transport import Done
from ludics.prreview import comment, reply
from ludics.tests.fake import Answer, FakeTool, When
from ludics.tests.test_prreview_writers import Gh, field, ok, session
from ludics.tests.wave_harness import WaveDirCase, captured
from ludics.tests.wave_harness import setUpModule as setUpModule


class Decide(WaveDirCase):
    """wave decide: a decision posted under the right heading, labelled, and recorded for the ledger."""

    URL = "https://github.com/o/up/issues/2154#issuecomment-7"
    ANSWER = "## Decision update (maintainer, via the wave coordinator)\n\nThe GPU witness is required.\n"

    def setUp(self) -> None:
        super().setUp()
        self.comment = Done(0, self.URL + "\n")
        self.body = os.path.join(self.dir, "body.md")

    def helper(self, argv: list[str], **_: Any) -> Done:
        self.shim_calls.append([os.path.basename(argv[0]), *argv[1:]])
        return self.comment

    def posted(self, gh: Gh) -> Callable[..., Done]:
        """The real ``pr-review.sh comment`` in the helper's place, over a fake gh, so a test reads the body GitHub gets."""
        def post(argv: list[str], **_: Any) -> Done:
            self.assertEqual(argv[1], "comment")
            rc, out, err = captured(comment.run, session(gh), argv[2:])
            self.assertEqual(rc, 0, err)
            return Done(rc, out)
        return post

    @contextlib.contextmanager
    def world(self, label_rc: int = 0, gate: int = 0) -> Generator[FakeTool]:
        with (FakeTool("gh") as gh, mock.patch.object(wavedecide, "anchor_gate", return_value=gate),
              mock.patch.object(wavedecide, "run", side_effect=self.helper)):
            gh.route((When(prefix=("issue", "edit")), Answer(rc=label_rc, stderr="label not found" if label_rc else "")))
            yield gh

    def decide(self, text: str | bytes, *args: str, tier: str = "mid-wave", call: str = "part 2 may add a bounded replay") -> tuple[int, str, str]:
        with open(self.body, "wb") as f:
            f.write(text.encode() if isinstance(text, str) else text)
        return captured(wavedecide.cmd_decide, self.cfg, [self.path, "2154", "--tier", tier, "--call", call, "--body-file", self.body,
                                                          "--by", "Claude Fable 5.2", *args])

    def records(self) -> list[dict[str, Any]]:
        with open(os.path.join(self.wavedir, "decisions.jsonl")) as f:
            return [json.loads(line) for line in f]

    def rows(self) -> list[tuple[str, str]]:
        rc, out, err = captured(wavedecide.cmd_decisions, self.cfg, [self.path])
        self.assertEqual(rc, 0, err)
        return [(row.split(" | ")[2], row.split(" | ")[-1].removesuffix(" |")) for row in out.splitlines()[2:]]

    def test_a_mid_wave_call_is_posted_as_the_waves_own_labelled_and_recorded_unreviewed(self) -> None:
        with self.world() as gh:
            rc, out, err = self.decide("**Coordinator decision (wv)**: part 2 may add a bounded replay.\n", "--task", "t2154")
            self.assertEqual(rc, 0, out + err)
            self.assertEqual([[*c[:4], *c[5:]] for c in self.shim_calls],
                             [["pr-review.sh", "comment", "o/up#2154", "--body-file", "--coordinator", "Claude Fable 5.2"]])
            self.assertEqual(gh.calls(), [["issue", "edit", "2154", "--repo", "o/up", "--add-label", "design-joint"]])
            self.assertEqual(out, f"WAVE DECIDE o/up#2154: tier mid-wave recorded as unreviewed: part 2 may add a bounded replay ({self.URL})\n")
            got = self.records()[0]
            self.assertEqual({k: got[k] for k in ("issue", "tier", "task", "call", "who", "url", "status")},
                             {"issue": "o/up#2154", "tier": "mid-wave", "task": "t2154", "call": "part 2 may add a bounded replay",
                              "who": "coordinator of wv (Claude Fable 5.2)", "url": self.URL, "status": "unreviewed"})
            self.shim_calls.clear()
            rc, out, _ = self.decide("**Coordinator decision (wv)**: again.\n")
            self.assertEqual((rc, self.shim_calls, len(self.records())), (0, [], 1), "the same issue and call is the decision already made")
            self.assertIn("already recorded", out)
            rc, out, _ = self.decide("## Recommendation\n\nx\n", tier="2")
            self.assertEqual((rc, self.shim_calls, len(self.records())), (0, [], 1), "the wave's call under its other tier is the same decision")

    def test_every_tier_checks_the_body_before_locking_even_on_retry_and_recovery(self) -> None:
        for tier in wavedecide.TIERS:
            body = self.ANSWER if tier == "3" else "## Recommendation\n"
            with self.world():
                self.assertEqual(self.decide(body, tier=tier, call=tier)[0], 0)
            self.shim_calls.clear()
            before = self.records()
            with self.world() as gh, mock.patch.object(wavedecide.fcntl, "flock") as lock:
                for call, args in (("fresh", ()), (tier, ()), ("recover", ("--posted", self.URL + "1")),
                                   ("replay", ("--posted", self.URL))):
                    for data, why in ((body.encode() + b"\xff", "is not UTF-8 text"), (body.encode() + b"\0", "holds a NUL byte"),
                                      (b"", "is empty"), (b" \t\n", "is empty")):
                        with self.subTest(tier=tier, call=call, data=data):
                            rc, out, err = self.decide(data, *args, tier=tier, call=call)
                            self.assertEqual((rc, out), (2, ""))
                            self.assertIn("wave decide: --body-file", err)
                            self.assertIn(why, err)
                lock.assert_not_called()
                self.assertEqual((self.shim_calls, gh.calls(), self.records()), ([], [], before))

    def test_a_body_replaced_while_the_call_waits_for_the_lock_is_not_what_is_posted(self) -> None:
        """ludics#1947: the text that passed the heading checks is the text posted, at every tier, whatever the file holds later."""
        scope, footer = wavedecide.scope_heading("wv", "t2154"), "\n\n" + comment.coordinator_footer("Claude Fable 5.2")
        for tier, body, later, sent in (
                ("2", "\n## Recommendation\r\n\r\nDefer it.\n", self.ANSWER, "\n## Recommendation\r\n\r\nDefer it." + footer),
                ("mid-wave", f"{scope}\n\nItem 4 is out.\n", wavedecide.scope_heading("wv", "t9") + "\n\nAll of it is out.\n",
                 f"{scope}\n\nItem 4 is out." + footer),
                ("3", self.ANSWER, "## Recommendation\n",
                 self.ANSWER.replace("\n\n", "\n\n**Task** `t2154`\n\n") + reply.MARKER)):
            gh = Gh(lambda _: ok(self.URL + "\n"))

            def replacing(*_: Any, later: str = later) -> None:
                with open(self.body, "w") as f:
                    f.write(later)

            with (self.subTest(tier=tier), self.world(), mock.patch.object(wavedecide.fcntl, "flock", side_effect=replacing) as lock,
                  mock.patch.object(wavedecide, "run", side_effect=self.posted(gh))):
                rc, out, err = self.decide(body, "--task", "t2154", tier=tier, call=tier)
                self.assertEqual(rc, 0, out + err)
                lock.assert_called_once()
                self.assertEqual([field(call, "body") for call in gh.calls], [sent])
                with open(self.body) as f:
                    self.assertEqual(f.read(), later, "the caller's file is never rewritten")

    def test_a_retry_that_overlaps_the_first_calls_post_waits_and_reads_its_record(self) -> None:
        """The check, the post and the record are one locked step: a second call made while the first is posting cannot read an
        empty ledger. The overlapping call here is made from inside the first one's post, so it must wait, and it is seen to."""
        import fcntl
        probes: list[bool] = []

        def posting(argv: list[str], **_: Any) -> Done:
            self.shim_calls.append([os.path.basename(argv[0]), *argv[1:]])
            with open(os.path.join(self.wavedir, "decisions.lock"), "a") as other:
                try:
                    fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    probes.append(False)
                except OSError:
                    probes.append(True)
            return self.comment

        with self.world(), mock.patch.object(wavedecide, "run", side_effect=posting):
            rc, out, _ = self.decide("**Coordinator decision (wv)**: x.\n")
            self.assertEqual((rc, probes), (0, [True]), out + ": the lock is held across the post")
            rc, out, _ = self.decide("**Coordinator decision (wv)**: x.\n")
            self.assertEqual((rc, len(self.shim_calls), len(self.records())), (0, 1, 1), "the retry, once it has the lock, finds the record")

    def test_the_maintainers_answer_to_a_call_the_wave_recorded_is_posted_and_is_the_ledgers_row(self) -> None:
        heading = "## Decision update (maintainer, via the wave coordinator)"
        with self.world():
            self.decide("## Recommendation (wv decision gate, veto-able)\n\nx\n", tier="2")
            self.shim_calls.clear()
            rc, out, _ = self.decide(f"{heading}\n\nYes.\n", tier="3")
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(self.shim_calls), 1, "the maintainer's approval is no retry of the wave's recommendation")
            self.assertEqual([(e["tier"], e["status"]) for e in self.records()], [("2", "unreviewed"), ("3", "ok")])
            self.shim_calls.clear()
            self.assertEqual((self.decide(f"{heading}\n\nYes.\n", tier="3")[0], self.shim_calls, len(self.records())), (0, [], 2))
            self.decide("**Coordinator decision (wv)**: y.\n", call="another call")
        _, out, _ = captured(wavedecide.cmd_decisions, self.cfg, [self.path])
        rows = out.splitlines()[2:]
        self.assertEqual([r.split(" | ")[2:4] for r in rows], [["another call", "coordinator of wv (Claude Fable 5.2)"],
                                                              ["part 2 may add a bounded replay", "maintainer"]],
                         "the wave's row that the maintainer answered is not printed beside the maintainer's")

    def test_issue_wide_and_task_recommendations_can_be_answered_separately(self) -> None:
        call = "defer the GPU witness"
        with self.world() as gh:
            self.assertEqual(self.decide("## Recommendation\n", tier="2", call=call)[0], 0)
            self.assertEqual(self.decide("## Adopted\n", "--task", "t42", call=call)[0], 0)
            self.assertEqual([e["task"] for e in self.records()], ["", "t42"])
            rc, out, _ = self.decide(self.ANSWER, tier="3", call=call)
            self.assertEqual((rc, len(self.shim_calls), len(gh.calls())), (1, 2, 2), out)
            self.assertIn("--issue-wide", out)
            self.assertEqual(self.decide(self.ANSWER, "--issue-wide", tier="3", call=call)[0], 0)
            self.assertCountEqual(self.rows(), [(call, "ok"), ("[`t42`] " + call, "unreviewed")])
            self.assertEqual(self.decide(self.ANSWER, "--task", "t42", tier="3", call=call)[0], 0)
            self.assertCountEqual(self.rows(), [(call, "ok"), ("[`t42`] " + call, "ok")])

    def test_historical_answer_uses_only_the_preceding_records_and_still_matches_a_retry(self) -> None:
        with open(os.path.join(self.wavedir, "decisions.jsonl"), "w") as f:
            for task, tier in (("t42", "2"), ("", "3"), ("t43", "mid-wave")):
                f.write(json.dumps({"issue": "o/up#2154", "call": "defer", "task": task, "tier": tier,
                                    "status": "ok" if tier == "3" else "unreviewed"}) + "\n")
        self.assertCountEqual(self.rows(), [("[`t42`] defer", "ok"), ("[`t43`] defer", "unreviewed")])
        with self.world():
            self.assertEqual(self.decide(self.ANSWER, "--task", "t42", tier="3", call="defer")[0], 0)
            self.assertEqual((self.shim_calls, self.records()[1]["task"]), ([], ""))

    def test_ambiguous_historical_answer_remains_visible_and_covers_neither_task(self) -> None:
        with open(os.path.join(self.wavedir, "decisions.jsonl"), "w") as f:
            for task in ("t42", "t43"):
                f.write(json.dumps({"issue": "o/up#2154", "call": "defer", "task": task, "tier": "mid-wave", "status": "unreviewed"}) + "\n")
            f.write(json.dumps({"issue": "o/up#2154", "call": "defer", "tier": "3", "status": "ok"}) + "\n")
        self.assertCountEqual(self.rows(), [("[`t42`] defer", "unreviewed"), ("[`t43`] defer", "unreviewed"),
                                            ("[ambiguous task] defer", "ok")])

    def test_recovery_names_the_original_target_even_if_a_task_records_the_call_before_retry(self) -> None:
        with self.world():
            self.comment = Done(3, "")
            rc, out, _ = self.decide(self.ANSWER, tier="3", call="defer")
            self.assertEqual(rc, 4, out)
            self.assertIn("--posted <its URL> and --issue-wide", out)
            self.comment = Done(0, self.URL + "\n")
            self.assertEqual(self.decide("## Recommendation\n", "--task", "t42", tier="2", call="defer")[0], 0)
            self.comment = Done(3, "")
            rc, out, _ = self.decide(self.ANSWER, tier="3", call="defer")
            self.assertEqual(rc, 4, out)
            self.assertIn("--posted <its URL> and --task t42", out)
            rc, out, _ = self.decide(self.ANSWER, "--posted", self.URL + "1", "--issue-wide", tier="3", call="defer")
            self.assertEqual(rc, 0, out)
            self.assertCountEqual(self.rows(), [("defer", "ok"), ("[`t42`] defer", "unreviewed")])

    def test_omitted_target_is_recorded_and_a_recovered_url_survives_later_ambiguity(self) -> None:
        recovered = "https://github.com/o/up/issues/2154#issuecomment-99"
        with self.world():
            self.assertEqual(self.decide("## Recommendation\n", "--task", "t42", tier="2")[0], 0)
            self.assertEqual(self.decide(self.ANSWER, "--posted", recovered, tier="3")[0], 0)
            self.assertEqual(self.records()[1]["task"], "t42")
            self.assertEqual(self.decide("## Recommendation\n", "--task", "t43", tier="2")[0], 0)
            self.assertEqual(self.decide(self.ANSWER, "--posted", recovered, tier="3")[0], 0)
            self.assertEqual((len(self.shim_calls), len(self.records())), (2, 3))

    def test_posted_answer_names_the_selected_task_and_leaves_its_sibling_outstanding(self) -> None:
        gh = Gh(lambda _: ok(self.URL + "\n"))
        with self.world():
            for task in ("t42", "t43"):
                self.assertEqual(self.decide("## Recommendation\n", "--task", task, tier="2", call="defer")[0], 0)
            with mock.patch.object(wavedecide, "run", side_effect=self.posted(gh)):
                self.assertEqual(self.decide(self.ANSWER, "--task", "t42", tier="3", call="defer")[0], 0)
            self.assertEqual(field(gh.calls[0], "body"), "## Decision update (maintainer, via the wave coordinator)\n\n"
                             "**Task** `t42`\n\nThe GPU witness is required.\n" + reply.MARKER)
            with open(self.body) as original:
                self.assertEqual(original.read(), self.ANSWER)
            self.assertCountEqual(self.rows(), [("[`t42`] defer", "ok"), ("[`t43`] defer", "unreviewed")])
            self.assertEqual(self.decide(self.ANSWER, "--task", "t43", tier="3", call="defer")[0], 0)
            self.assertCountEqual(self.rows(), [("[`t42`] defer", "ok"), ("[`t43`] defer", "ok")])

    def test_the_tier_and_the_heading_must_agree_on_whose_decision_it_is(self) -> None:
        heading = "## Decision update (maintainer, via the wave coordinator)"
        with self.world():
            rc, out, _ = self.decide(f"{heading}\n\nDefine all three specs.\n", tier="3", call="define all three specs")
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.shim_calls[0][1:-1], ["comment", "o/up#2154", "--body-file"], "the maintainer's answer carries no wave footer")
            self.assertEqual((self.records()[0]["who"], self.records()[0]["status"]), ("maintainer", "ok"))
            self.shim_calls.clear()
            for text, tier, why in (("## Recommendation\n\nx\n", "3", "a tier-3 body starts with the line"),
                                    (f"{heading}\n\nx\n", "2", "which reads as the maintainer's decision"),
                                    ("## Decision: refuse\n", "mid-wave", "which reads as the maintainer's decision"),
                                    ("\n\n### Decision\nx", "2", "which reads as the maintainer's decision")):
                rc, out, _ = self.decide(text, tier=tier, call="another call")
                self.assertEqual((rc, self.shim_calls), (1, []), text)
                self.assertIn(why, out)
            self.assertEqual(len(self.records()), 1)

    def test_a_scope_decision_is_headed_for_its_wave_and_task_as_wave_review_reads_it(self) -> None:
        """ludics#1693: wave review reads ``## Scope decision (<wave>, <task>)`` only, so another spelling is refused, not posted
        for no reviewer to read."""
        heading = wavedecide.scope_heading("wv", "t2154")
        self.assertEqual(heading, "## Scope decision (wv, t2154)")
        with self.world():
            for text, args in (("## Scope decision (wv, t2154)\n\nx\n", ()), ("## Scope decision (wv, t9)\n\nx\n", ("--task", "t2154")),
                               ("## Scope decision (wave-x, t2154)\n", ("--task", "t2154")), ("## Scope decisions (wv, t2154)\n", ("--task", "t2154")),
                               ("### scope Decision\n", ("--task", "t2154")), (f"{heading} extra\n", ("--task", "t2154"))):
                rc, out, _ = self.decide(text, *args, call="item 4 is out")
                self.assertEqual((rc, self.shim_calls), (1, []), text)
                self.assertIn(f"a scope decision starts with exactly the line {heading if args else '## Scope decision (wv, <task>)'!r}", out)
            rc, out, _ = self.decide(f"{heading}\n\nThe `@@BRIEF@@` part is out.\n", "--task", "t2154", call="item 4 is out")
            self.assertEqual((rc, self.shim_calls), (1, []))
            self.assertIn("refuses the placeholder @@BRIEF@@", out)
            rc, out, _ = self.decide(f"\n{heading}\n\nItem 4 is out.\n", "--task", "t2154", call="item 4 is out")
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(self.shim_calls), 1)
            self.assertEqual(self.records()[0]["task"], "t2154")
            # Step 2 keys a scope decision by its task: a second task of the issue takes the same call.
            rc, out, _ = self.decide("## Scope decision (wv, p9)\n\nItem 4 is out.\n", "--task", "p9", call="item 4 is out")
            self.assertEqual((rc, len(self.shim_calls), [e["task"] for e in self.records()]), (0, 2, ["t2154", "p9"]), out)
            rc, out, _ = self.decide(f"{heading}\n\nAgain.\n", "--task", "t2154", call="item 4 is out")
            self.assertEqual((rc, len(self.shim_calls)), (0, 3), "a scope decision is never deduplicated: " + out)
        # A prepared task's scope decision goes on the issue its review reads.
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        with self.world():
            rc, out, _ = self.decide("## Scope decision (wv, t42)\n\nx\n", "--task", "t42", call="t42's call")
            self.assertEqual((rc, len(self.shim_calls)), (1, 3), out)
            self.assertIn("t42's review reads the scope decisions on o/up#42, the issue its prep recorded, not #2154", out)

    def test_scope_decisions_are_mid_wave_posted_every_time_and_a_recovered_url_is_recorded_once(self) -> None:
        """The checkpoint's findings on #1717: a tier-2 scope heading posts nothing; every scope decision is posted, since the
        issue's comments (a hand-posted one included) and not the ledger say which is the newest; and replaying the recovery of
        an ambiguous post (--posted <url>) records that comment once."""
        defer, restore = "defer the GPU witness", "restore the GPU witness"
        with self.world():
            rc, out, _ = self.decide("## Scope decision (wv, t42)\n\nx\n", "--task", "t42", tier="2", call=defer)
            self.assertEqual((rc, self.shim_calls), (1, []), out)
            self.assertIn("a scope decision is the coordinator's mid-wave call, not tier 2", out)
            self.assertEqual(self.decide("## Recommendation (wv)\n\nDefer it.\n", "--task", "t42", tier="2", call=defer)[0], 0)
            for text, call, posts in (("## Scope decision (wv, t42)\n\nDeferred.\n", defer, 2),
                                      ("## Scope decision (wv, t42)\n\nRestored.\n", restore, 3),
                                      ("## Scope decision (wv, t42)\n\nDeferred again.\n", defer, 4),
                                      ("## Scope decision (wv, t42)\n\nDeferred again.\n", defer, 5)):
                rc, out, _ = self.decide(text, "--task", "t42", call=call)
                self.assertEqual((rc, len(self.shim_calls)), (0, posts), text + out)
                self.assertIn("a decision that widens the scope again reaches it through a fresh at-open review only", out)
            self.assertEqual([e["call"] for e in self.records()], [defer] * 2 + [restore] + [defer] * 2)
            recovered = "https://github.com/o/up/issues/2154#issuecomment-99"
            for _ in range(2):
                rc, out, _ = self.decide("## Scope decision (wv, t42)\n\nRecovered.\n", "--task", "t42", "--posted", recovered,
                                         call=restore)
                self.assertEqual((rc, len(self.shim_calls)), (0, 5), out)
            self.assertIn("already recorded", out)
            self.assertEqual([e["url"] for e in self.records()].count(recovered), 1, "a replayed recovery records nothing twice")

    def test_a_post_that_fails_records_nothing_and_a_missing_label_is_a_note(self) -> None:
        with self.world(label_rc=1):
            self.comment = Done(1, "")
            rc, out, _ = self.decide("## Recommendation (wv decision gate, veto-able)\n\nx\n", tier="2")
            self.assertEqual(rc, 1)
            self.assertIn("pr-review.sh comment exit 1: nothing posted, nothing recorded", out)
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "decisions.jsonl")))
            self.comment = Done(3, "")
            rc, out, _ = self.decide("## Recommendation\n\nx\n", tier="2")
            self.assertEqual(rc, 4)
            self.assertIn("re-run with --posted <its URL>", out)
            self.shim_calls.clear()
            rc, out, _ = self.decide("## Recommendation\n\nx\n", "--posted", self.URL, tier="2")
            self.assertEqual((rc, self.shim_calls), (0, []), out)
            self.assertIn("WAVE DECIDE NOTE o/up#2154: the label design-joint was not added (gh exit 1: label not found)", out)
            self.assertEqual(self.records()[0]["url"], self.URL)
        with self.world(gate=1):
            self.assertEqual((self.decide("## Recommendation\n", tier="2", call="a third call")[0], self.shim_calls), (1, []))

    def test_decisions_prints_the_ledgers_rows_newest_first(self) -> None:
        rc, out, _ = captured(wavedecide.cmd_decisions, self.cfg, [self.path])
        self.assertEqual((rc, out), (0, "WAVE DECISIONS wv: none recorded\n"))
        with open(os.path.join(self.wavedir, "decisions.jsonl"), "w") as f:
            f.write(json.dumps({"at": "2026-11-11T16:00:00Z", "issue": "o/up#2134", "call": "a multiple | a floor", "who": "coordinator of wv (M)",
                                "url": "https://x/1", "status": "unreviewed"}) + "\nnot json\n")
            f.write(json.dumps({"at": "2026-11-11T22:40:00Z", "issue": "o/up#2154", "call": "bounded replay", "who": "maintainer",
                                "url": "https://x/2", "status": "ok"}) + "\n")
        rc, out, _ = captured(wavedecide.cmd_decisions, self.cfg, [self.path])
        self.assertEqual(out, wavedecide.HEADER + "\n| 2026-11-11 | o/up#2154 | bounded replay | maintainer | [comment](https://x/2) | ok |\n"
                              "| 2026-11-11 | o/up#2134 | a multiple \\| a floor | coordinator of wv (M) | [comment](https://x/1) | unreviewed |\n")

    def test_usage(self) -> None:
        with open(self.body, "w") as f:
            f.write("x\n")
        good = [self.path, "2154", "--tier", "2", "--call", "c", "--body-file", self.body, "--by", "M"]
        for args, why in (([self.path], "name the wave file and the issue's number"), ([self.path, "t42"], "name the wave file and the issue's number"),
                          ([*good[:2], "--tier", "1", *good[4:]], "--tier is one of 2, mid-wave, 3"),
                          ([*good[:4], "--call", "  ", *good[6:]], "--call takes the decision in one line"),
                          ([*good[:8], "--by", "Opus (5.5)"], "--by takes the coordinator's model"),
                          ([*good, "--task", "7x"], "--task '7x' does not match"),
                          ([*good, "--task", "t42", "--issue-wide"], "choose either --task or --issue-wide"),
                          ([*good, "--task", ""], "--task needs a value"),
                          ([*good[:6], "--body-file", "/nonexistent/body.md", *good[8:]], "does not exist"),
                          ([*good[:6], "--body-file", self.dir, *good[8:]], "is not a regular file"),
                          ([*good[:6], "--body-file", "-", *good[8:]], "stdin"),
                          ([*good, "--task"], "--task needs a value"), ([*good, "--force", "1"], "unknown option --force")):
            rc, _, err = captured(wavedecide.cmd_decide, self.cfg, args)
            self.assertEqual(rc, 2, args)
            self.assertIn(why, err)
        rc, _, err = captured(wavedecide.cmd_decisions, self.cfg, [])
        self.assertIn("name the wave file", err)


if __name__ == "__main__":
    unittest.main()

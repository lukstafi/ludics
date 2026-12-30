"""evidence.py's lines, what is read of them and THE HOLD (ludics#1966), on comments alone."""

import unittest

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.prreview import evidence
from ludics.prreview.checkpoint import headed, heading
from ludics.prreview.comment import coordinator_footer

H, OLD = "1f230a8f" + "0" * 32, "aaaaaaaa" + "0" * 32
RUN = "rog:/home/u/.runs/cmp-1"
FOOTER = coordinator_footer("Claude Opus 5.6")
CHECKPOINT = coordinator_footer("Claude Opus 5.6 review checkpoint")


def result(word: str, head: str = H, run: str = RUN, name: str = "compare") -> str:
    return f"{evidence.PREFIX} {word} {name} head={head} run={run}"


def answer(run: str = RUN, name: str = "compare") -> str:
    return f"{evidence.answered_line(name, run)}\n\nAcceptable.\n\n{FOOTER}"


OWES = evidence.owes_line("compare")


class Evidence(unittest.TestCase):
    def read(self, *bodies: str) -> tuple[list[evidence.Event], list[evidence.Malformed]]:
        return evidence.read((f"u{i}", body) for i, body in enumerate(bodies))

    def held(self, *bodies: str, selected: tuple[str, ...] = (), head: str = H) -> list[str]:
        events, malformed = self.read(*bodies)
        self.assertEqual(malformed, [])
        return [evidence.said(hold, {name: "run the GPU tests" for name in selected}, head)
                for hold in evidence.holds_of(events, selected, head)]

    def test_the_hold(self) -> None:
        cases: list[tuple[str, list[str], bool]] = [
            ("nothing declared", ["A comment."], False),
            ("owed, no result", [OWES], True),
            ("a clean result at the head", [OWES, result("clean")], False),
            ("a clean result at another head", [OWES, result("clean", OLD)], True),
            ("a finding nobody answered", [OWES, result("finding")], True),
            ("an undeclared finding", [result("finding")], True),
            ("an undeclared finding at an older head", [result("finding", OLD)], True),
            ("an undeclared clean result", [result("clean", OLD)], False),
            ("an answered finding", [OWES, result("finding"), answer()], False),
            ("an answer before the finding", [OWES, answer(), result("finding")], True),
            ("an answer for another run", [OWES, result("finding"), answer("rog:/other")], True),
            ("an answer for another name", [OWES, result("finding"), answer(name="other")], True),
            ("an answer without the coordinator's footer", [OWES, result("finding"), evidence.answered_line("compare", RUN)], True),
            ("a later clean run hides no finding", [OWES, result("finding"), result("clean", run="rog:/again")], True),
            ("an answered finding restated for a new head", [OWES, result("finding", OLD), answer(), result("finding")], False),
            ("an answered finding, then a push", [OWES, result("finding", OLD), answer()], True),
            ("an unanswered finding at an older head, clean at this one", [OWES, result("finding", OLD), result("clean")], False),
            ("two findings, one answered", [result("finding"), result("finding", run="rog:/b"), answer()], True),
        ]
        for name, bodies, holds in cases:
            with self.subTest(name):
                self.assertEqual(bool(self.held(*bodies)), holds)

    def test_a_hold_says_what_is_missing_or_unanswered(self) -> None:
        self.assertEqual(self.held(selected=("gpu-schedules",)),
                         ["`gpu-schedules` (the project's list: 'run the GPU tests') has no result for 1f230a8f"])
        self.assertEqual(self.held(OWES, result("clean", OLD)), ["`compare` has no result for 1f230a8f, its newest is for aaaaaaaa"])
        self.assertEqual(self.held(OWES, result("finding")), [f"`compare` ended with a finding nobody has answered: run {RUN} (u1)"])
        self.assertEqual(self.held(result("clean", name="gpu-schedules"), selected=("gpu-schedules",)), [])

    def test_the_block_starts_a_comment_or_follows_a_checkpoints_heading(self) -> None:
        post = headed("at-open", H, "A finding.\n\nVERDICT: clean\n", "", [evidence.owes_line("a"), evidence.owes_line("b")])
        self.assertTrue(post.startswith(f"{heading('at-open', H)}\n{evidence.owes_line('a')}\n"), post)
        events, malformed = self.read(
            f"{post}\n{CHECKPOINT}", f"\n\n{evidence.owes_line('c')}  \r\n{result('clean', name='c')}\r\n\r\nprose",
            f"Prose first.\n{evidence.owes_line('d')}", f"> {evidence.owes_line('e')}",
            f"{evidence.owes_line('f')}\n\n{evidence.owes_line('g')}", "")
        self.assertEqual(malformed, [])
        self.assertEqual([(e.kind, e.name) for e in events], [("owes", "a"), ("owes", "b"), ("owes", "c"), ("clean", "c"), ("owes", "f")])

    def test_a_checkpoint_post_with_no_readable_heading_skips_no_evidence_line(self) -> None:
        events, _ = self.read(f"{result('finding')}\n\nVERDICT: clean\n\n{CHECKPOINT}")
        self.assertEqual([e.kind for e in events], ["finding"])

    def test_a_line_the_reviewer_typed_under_the_heading_is_no_evidence(self) -> None:
        typed = f"{heading('confirm', H)}\n{evidence.answered_line('compare', RUN)}\n\nVERDICT: clean\n"
        self.assertEqual(self.read(f"{headed('confirm', H, typed)}\n{CHECKPOINT}"), ([], []))

    def test_a_line_that_is_none_of_the_four_forms_is_malformed_never_skipped(self) -> None:
        for line in (f"{evidence.PREFIX} finding compare head=1f230a8f run={RUN}", f"{evidence.PREFIX} clean compare head={H}",
                     f"{evidence.PREFIX} owes Compare", f"{evidence.PREFIX} passed compare", f"`{OWES}`", f"- {OWES}", f"  {OWES}",
                     f"{OWES} please", evidence.PREFIX, evidence.result_line("compare", H)):
            with self.subTest(line):
                events, malformed = self.read(f"{line}\n{result('clean')}")
                self.assertEqual([m.line for m in malformed], [line.rstrip()])
                self.assertEqual([e.kind for e in events], ["clean"], "the block goes on")

    def test_only_a_list_of_distinct_names_is_a_record(self) -> None:
        self.assertIsNone(evidence.names_problem(["compare", "gpu-schedules"]))
        for bad in ([], "compare", None, ["a", "a"], ["A"], ["a b"], [1], ["-a"], ["a" * 64], ["a\n"]):
            with self.subTest(bad=bad):
                self.assertIsNotNone(evidence.names_problem(bad))


if __name__ == "__main__":
    unittest.main()

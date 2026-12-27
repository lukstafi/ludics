"""stategrid.py, the grid a change to ``prreview/state.py`` is compared over (ludics#2193): its
fixtures are the shapes they are named for, and a moved reading cannot go unreported."""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.prreview import state
from ludics.prreview.core import Json
from ludics.tests import stategrid as grid
from ludics.tests import test_prreview_readers as t


def key(
    row: str, thumb: str = "none", review: str = "none", eyes: str = "none", word: str = "none",
) -> grid.Combination:
    return (row, thumb, eyes, review, word, "read", "-")


class Fixtures(unittest.TestCase):
    def test_each_row_reads_as_the_shape_it_is_named_for(self) -> None:
        """A row the readers do not parse would be the same reading on both sides, whatever changed."""
        got: dict[str, tuple[str, object, bool]] = {}
        for name, row in grid.ROWS.items():
            comments: list[Json] = [] if row is None else [grid._summary(row)]  # pyright: ignore[reportPrivateUsage]
            kind = state._done_row(comments, t.REV)[0]  # pyright: ignore[reportPrivateUsage]
            if state._commitless_done(comments, t.REV)[0]:  # pyright: ignore[reportPrivateUsage]
                kind = "no commit"
            if state._head_running_row(comments, t.REV, t.HEAD)[1]:  # pyright: ignore[reportPrivateUsage]
                kind = "running"
            record = state.summary_state(comments, t.REV)
            unrecorded = state._findings_unrecorded(comments, t.REV)  # pyright: ignore[reportPrivateUsage]
            got[name] = kind, "-" if record is None else (record.sha[0], record.unresolved), unrecorded
        self.assertEqual(got, {
            "none": ("", "-", False),
            "completed, no record": ("completed", "-", False),
            "completed, clean": ("completed", ("a", False), False),
            "completed, unresolved": ("completed", ("a", True), False),
            "completed, null": ("completed", ("a", None), True),
            "completed, unresolved null": ("completed", ("a", None), False),
            "completed, no commit": ("no commit", "-", True),
            "completed, no commit, no record": ("", "-", False),
            "completed, another head": ("completed", ("b", True), False),
            "failed, no record": ("failed", "-", False),
            "failed": ("failed", ("a", None), True),
            "failed, another head": ("failed", "-", False),
            "running": ("running", ("a", None), True),
        })

    def test_a_reading_is_the_whole_state_dated_from_the_grid_s_clock(self) -> None:
        read = grid._reading  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(read(*key("none", "400")), f"approved|None|clean||👍 from {t.REV}")
        self.assertIn("|the 👍", read(*key("none", "600")).replace("; ", "|"))
        self.assertIn("the 👍 at <600s ago> is not from after head aaaaaaa's push at <500s ago>",
                      read(*key("none", "600")))
        self.assertIn(f"|{t.HEAD}|", read(*key("failed")), "the head a failure names")

    def test_a_word_reads_as_the_commit_it_is_stamped_with(self) -> None:
        """ludics#2232's two shapes first: another commit's verdict over a failed run, and the head's own
        under a review of it, each beside the neighbour it must not take along."""
        for combination, want in (
            (key("failed", eyes="1000", word="other verdict 550"), "failed"),
            (key("failed", eyes="1000", word="other verdict 300"), "expected"),
            (key("none", review="head 150", word="verdict 200"), "idle"),
            (key("none", review="head 150", word="verdict 120"), "approved"),
            (key("none", "400", "head 150", word="verdict 150"), "idle"),
            (key("none", "400", "head 150", word="verdict 120"), "approved"),
            # ludics#2272's: findings in a comment, a rerun under an older 👍, another commit's late review.
            (key("none", word="verdict 200, findings 150"), "idle"),
            (key("none", word="findings 150, verdict 150"), "idle"),
            (key("none", word="findings 150, verdict 120"), "approved"),
            (key("completed, no record", eyes="120", word="verdict 200, findings 300 edited 60"), "idle"),
            (key("completed, no record", "400", eyes="120", word="findings 150, verdict 150"), "idle"),
            (key("completed, no record", "400", eyes="120", word="verdict 150, findings 150"), "idle"),
            (key("none", word="findings 150"), "idle"),
            (key("none", "400", "head 150", eyes="50"), "reviewing"),
            (key("completed, clean", "400", "head 150", eyes="120"), "idle"),
            (key("none", review="head 150, other 120"), "idle"),
            (key("none", review="other 60"), "expected"),
        ):
            with self.subTest(combination):
                for value, axis in zip(combination[1:5], (grid.THUMBS, grid.EYES, grid.REVIEWS, grid.WORDS)):
                    self.assertIn(value, axis)
                got = grid._reading(*combination)  # pyright: ignore[reportPrivateUsage]
                self.assertEqual(got.partition("|")[0], want, got)


class Compare(unittest.TestCase):
    BASE = {key("x", "400"): "approved|d", key("x", "600"): "expected|d", key("x", "400", "head 150"): "idle|d"}

    def test_a_moved_reading_is_named_with_the_axes_it_moved_on(self) -> None:
        self.assertEqual(grid.compare(self.BASE, dict(self.BASE)), ["3 combinations; 0 moved"])
        head = {**self.BASE, key("x", "400"): "expected|e"}
        self.assertEqual(grid.compare(self.BASE, head), [
            "3 combinations; 1 moved", "1  x: approved->expected", "      👍: 400", "      review: none",
            "      e.g. 400 / none / none / none / read / -: expected|e"])

    def test_a_change_in_the_detail_alone_is_a_moved_reading(self) -> None:
        lines = grid.compare(self.BASE, {**self.BASE, key("x", "600"): "expected|other"})
        self.assertEqual(lines[:2], ["3 combinations; 1 moved", "1  x: expected, in its detail"])

    def test_two_grids_are_not_compared(self) -> None:
        for head in ({}, {key("x", "400"): "approved|d"}, {**self.BASE, key("y"): "idle|d"}):
            with self.assertRaises(ValueError):
                grid.compare(self.BASE, head)
        with self.assertRaises(ValueError):
            grid.compare({}, {})

    def test_the_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base, head, cut = (os.path.join(tmp, n) for n in ("base", "head", "cut"))
            for path, rows in ((base, self.BASE), (head, {**self.BASE, key("x", "400"): "idle|d"}),
                               (cut, {key("x"): "idle|d"})):
                with mock.patch.object(grid, "readings", return_value=iter(rows.items())):
                    self.assertEqual(grid.main(["read", path]), 0)
            for args, want, said in (
                (["compare", base, base], 0, "0 moved"), (["compare", base, head], 1, "approved->idle"),
                (["compare", base, cut], 2, "not the same grid"), (["compare", base], 2, "usage"),
            ):
                with self.subTest(args=args[1:]):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                        self.assertEqual(grid.main(args), want)
                    self.assertIn(said, out.getvalue())


if __name__ == "__main__":
    unittest.main()

"""``fleetworker/runtimes.py``: THE EXPECTED FINISH of a run on a box (ludics#2055)."""

import functools
import os
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import batchlog, runtimes, slot

NOW = 1_800_000_000.0
CLONE = "/srv/r"
SUITE = "tools/test-run.sh run build @runtest @train -j 4"


def stamp(ago: float) -> str:
    return datetime.fromtimestamp(NOW - ago, timezone.utc).isoformat(timespec="seconds")


def ran(minutes: float, ago: float = 3600, command: str = SUITE, where: str = "", code: int = 0, **fields: Any) -> dict[str, Any]:
    """A line of a batch that took ``minutes`` and ended ``ago`` seconds ago, by default in a worktree of its own."""
    where = where or f"{CLONE}-placed/w-{minutes}-{ago}"
    return {"started": stamp(ago + minutes * 60), "ended": stamp(ago), "exit": code, "command": command, "kind": "cpu",
            "request": None, "checkout": where, "cwd": where, **fields}


def held(index: int, age: float, command: str = "other", where: str = "/srv/o", verdict: str = "confirmed", **batch: Any) -> dict[str, Any]:
    record = {"verdict": verdict, "taken": stamp(age * 60),
              "batch": {"request": None, "command": command, "checkout": where, "cwd": where, "kind": "cpu", **batch}}
    return {"event": "held", "slot": index, "record": record}


def waiting(order: list[int] | None, command: str = "other", phase: str = "slot") -> dict[str, Any]:
    return {"event": "waiting", "phase": phase, "order": order,
            "batch": {"request": None, "command": command, "checkout": f"{CLONE}-placed/q", "cwd": "/", "kind": "cpu"}}


def box(*lines: dict[str, Any], slots: list[dict[str, Any]] | None = None) -> runtimes.Box:
    batches = [batch for line in lines if (batch := batchlog.batch_of(line)) is not None]
    return runtimes.Box(runtimes.Log(batches, NOW), slots or [])


class Kind(unittest.TestCase):
    def test_a_command_is_spelled_as_the_log_spells_it(self) -> None:
        words = ["env", "B=cc", "tools/run", "a b", "@x"]
        self.assertEqual(runtimes.command_of({"runner": words}), "env B=cc tools/run 'a b' @x")
        self.assertEqual(runtimes.command_of({"runner": "env B=cc  tools/run @x "}), "env B=cc tools/run @x")
        self.assertEqual(runtimes.command_of({"runner": " run 'a  b'"}), "run 'a  b'", "a quoted word keeps its blanks")
        self.assertEqual(runtimes.command_of({"runner": ["r"], "leg_options": ["--cpu", "--deadline", "9"]}), "r")

    def test_what_the_log_may_spell_otherwise_has_no_kind(self) -> None:
        for runner in ("run $X", "run `x`", "run *.ml", "~/run", "run {a,b}", "run [a]", "run a?", 'run "x', "run \"x y\"", "run a\\ b", "run a\nb", "run  'a b'", ""):
            with self.subTest(runner):
                self.assertEqual(runtimes.command_of({"runner": runner}), "")
        for block in ({"runner": ["sh", "{file}"], "leg_options": ["--file", "/x"]}, {"runner": "r", "leg_options": ["--control", "/p"]},
                      {"command": "r"}):
            with self.subTest(block):
                self.assertEqual(runtimes.command_of(block), "")
        width = batchlog.COMMAND_WIDTH
        self.assertEqual(runtimes.command_of({"runner": ["r" * (width - 1)]}), "r" * (width - 1))
        self.assertEqual(runtimes.command_of({"runner": ["r" * width]}), "", "the log's line may be a longer command, cut")


class Time(unittest.TestCase):
    def typical(self, *lines: dict[str, Any], clone: str = CLONE) -> float | None:
        value = box(*lines).log.typical(clone, SUITE)
        return None if value is None else value / 60

    def test_the_time_is_the_median_of_the_passes_in_any_order(self) -> None:
        self.assertEqual(self.typical(ran(31, 10), ran(90, 5), ran(30, 20)), 31)
        self.assertEqual(self.typical(ran(30), ran(32)), 31)
        self.assertIsNone(self.typical())

    def test_only_this_projects_runs_of_this_command_count(self) -> None:
        targeted = SUITE.replace("@runtest @train", "@test/runtest-x")
        self.assertEqual(self.typical(ran(30), *(ran(1, n, targeted) for n in range(5)), ran(80, command=SUITE + " @slow")), 30)
        self.assertIsNone(self.typical(ran(5, where="/srv/other-placed/w"), ran(5, where="/srv/r2")))
        for where in (CLONE, f"{CLONE}-worktrees/w", f"{CLONE}-placed/w-1", f"{CLONE}/"):
            with self.subTest(where):
                self.assertEqual(self.typical(ran(30, where=where)), 30)
        self.assertEqual(self.typical(ran(30, checkout=None, cwd=f"{CLONE}-worktrees/w")), 30, "a batch that named no checkout")
        self.assertIsNone(self.typical(ran(30, checkout=None, cwd=None)))

    def test_a_failure_a_stale_pass_and_an_impossible_time_do_not_count(self) -> None:
        for name, line in {"failed": ran(5, code=1), "timed out": ran(5, code=124), "stale": ran(5, runtimes.FRESH + 1),
                           "future": ran(5, -60), "empty": ran(0), "backwards": ran(-5)}.items():
            with self.subTest(name):
                self.assertIsNone(self.typical(line))
                self.assertEqual(self.typical(line, ran(30)), 30)
        self.assertEqual(self.typical(ran(5, runtimes.FRESH)), 5)

    def test_a_rerun_in_a_built_tree_does_not_count(self) -> None:
        tree = f"{CLONE}-placed/w-1"
        self.assertIsNone(self.typical(ran(30, 9000, where=tree, code=1), ran(1.7, 60, where=tree)))
        self.assertIsNone(self.typical(ran(160, 9000, SUITE + " @slow", tree, 1), ran(2, 60, where=tree)), "whatever filled the tree")
        self.assertEqual(self.typical(ran(30, 9000, where=tree + "x", code=1), ran(1.7, 60, where=tree)), 1.7, "another tree")
        self.assertEqual(self.typical(ran(1, 9000, "make deps", tree), ran(30, 60, where=tree)), 30)
        self.assertEqual(self.typical(ran(30, 60, where=tree), ran(2, 9000, where=tree)), 16, "the short run came first")

    def test_ordinary_runs_in_one_checkout_all_count(self) -> None:
        """The control of the ratio: with any longer run as the bound, only the 7.5 would be left."""
        lines = [ran(m, 9000 - 900 * n, where=CLONE) for n, m in enumerate((7.5, 6.8, 7.1, 6.9))]
        self.assertEqual(self.typical(*lines), 7)


class Wait(unittest.TestCase):
    def wait(self, *slots: dict[str, Any], lines: tuple[dict[str, Any], ...] = (), mine: tuple[int, ...] = (1, 2), cap: int = 2,
             pending: tuple[tuple[int, ...], ...] = ()) -> float:
        return runtimes.wait(box(*lines, slots=list(slots)), cap, mine, pending, 30 * 60) / 60

    def test_a_free_slot_is_no_wait(self) -> None:
        self.assertEqual(self.wait(), 0)
        self.assertEqual(self.wait(held(1, 5)), 0)
        self.assertEqual(self.wait(held(1, 5), mine=(1,)), 5, "the free one is not this run's to take")

    def test_a_holder_is_expected_to_end_by_its_own_kinds_median(self) -> None:
        tree = f"{CLONE}-placed/x"
        self.assertEqual(self.wait(held(1, 1, SUITE, tree), held(2, 28, SUITE, tree), lines=(ran(30),)), 2)
        # Another project's leg is found by its own clone, not by this run's.
        other = "/srv/o-placed/x"
        self.assertEqual(self.wait(held(1, 1, "make", other), mine=(1,), lines=(ran(30), ran(20, command="make", where="/srv/o"))), 19)
        self.assertEqual(self.wait(held(1, 4, "make", other), mine=(1,), lines=(ran(30, command="make", where="/srv/p"),)), 4)

    def test_a_legs_slot_plan_is_no_batch_of_the_legs_kind(self) -> None:
        tree = f"{CLONE}-placed/x"
        for marks, minutes in ((batchlog.NO_MARKS, 2), ("/tmp/marks", 28)):
            with mock.patch.dict(os.environ, {batchlog.LEG_ENV: f"r\n1\n{marks}\n{tree}"}):
                line = held(1, 2)
                line["record"]["batch"] = batchlog.BatchLine("/x", "b", ["gate", "make"], "cpu", "", "").identity()
            self.assertEqual(self.wait(line, mine=(1,), lines=(ran(30, command="make"),)), minutes)

    def test_a_holder_past_its_median_or_just_started_is_not_free(self) -> None:
        self.assertEqual(self.wait(held(1, 45, SUITE, CLONE), mine=(1,), lines=(ran(30),)), 15)
        for age in (30, 29.9):
            self.assertEqual(self.wait(held(1, age, SUITE, CLONE), mine=(1,), lines=(ran(30),)), 1)
        self.assertEqual((self.wait(held(1, 0), mine=(1,)), self.wait(held(1, -9), mine=(1,))), (1, 1))

    def test_a_holder_that_is_not_known_leaves_the_wait_unknown_unless_another_slot_is_free(self) -> None:
        unknown = [held(1, 5, verdict="unconfirmed"), {**held(1, 5), "record": None}, {"event": "untested", "slot": 1},
                   {**held(1, 5), "record": {"verdict": "confirmed", "taken": None}}]
        for line in unknown:
            with self.subTest(line):
                self.assertEqual(self.wait(line, mine=(1,)), float("inf"))
                self.assertEqual(self.wait(line), 0)

    def test_a_slot_counts_once_and_only_within_the_boxs_count(self) -> None:
        self.assertEqual(self.wait(held(1, 5), held(1, 5), held(3, 9)), 0)
        self.assertEqual(self.wait(held(1, 5), held(1, 5), mine=(1,)), 5)

    def test_each_waiter_takes_the_earliest_slot_its_record_names(self) -> None:
        lines = (ran(30), ran(10, command="x"))  # an average batch: 20
        self.assertEqual(self.wait(held(1, 5), held(2, 9), waiting([1, 2]), lines=lines), 9)
        self.assertEqual(self.wait(held(1, 5), held(2, 9), waiting([2]), lines=lines), 5, "it waits for a slot this run does not need")
        self.assertEqual(self.wait(held(1, 5), waiting([1]), mine=(1,), lines=lines), 25)
        self.assertEqual(self.wait(held(1, 5), waiting([1], SUITE), mine=(1,), lines=lines), 35, "its own kind's median")
        self.assertEqual(self.wait(held(1, 5), waiting(None), waiting([9]), mine=(1,), lines=lines), 5, "one with no place in the queue")

    def test_waiters_are_served_in_the_queues_order_and_not_as_listed(self) -> None:
        long, short = {**waiting([1, 2], SUITE), "place": 1}, {**waiting([1], "x", CLONE), "place": 2}
        for listed in ((long, short), (short, long)):
            self.assertEqual(self.wait(held(1, 5), held(2, 9), *listed, lines=(ran(30), ran(10, command="x"))), 9)

    def test_a_log_whose_clock_went_back_gives_no_negative_wait(self) -> None:
        back = ran(-500, command="x")
        self.assertEqual(self.wait(held(1, 5), waiting([1]), mine=(1,), lines=(ran(20), back)), 25)
        self.assertEqual(self.wait(held(1, 5), waiting([1]), mine=(1,), lines=(back,)), 35, "as long as this run")

    def test_a_waiter_that_does_not_say_which_slots_waits_for_this_runs(self) -> None:
        old = {"event": "waiting", "phase": "slot"}
        self.assertEqual(self.wait(held(1, 5), old, mine=(1,), lines=(ran(20),)), 25)
        self.assertEqual(self.wait(held(1, 5), {**old, "phase": "window"}, mine=(1,), lines=(ran(20),)), 5)

    def test_an_assigned_run_that_has_not_started_goes_ahead(self) -> None:
        self.assertEqual(self.wait(pending=((1, 2),)), 0)
        self.assertEqual(self.wait(pending=((1, 2), (1, 2))), 30)
        self.assertEqual(self.wait(pending=((1,), (1,))), 0, "gpu runs do not hold up slot 2")


class Finish(unittest.TestCase):
    def estimate(self, read: runtimes.Box, cap: int = 5, tokens: int = 3, cpu: bool | None = None,
                 pending: tuple[bool | None, ...] = ()) -> runtimes.Estimate | str:
        slots_of = functools.partial(slot.slot_order, cap, tokens, reservation=None, lane=None, short=False)
        return runtimes.estimate(read, CLONE, SUITE, cap, slots_of, cpu, pending)

    def test_the_finish_is_the_wait_and_the_run(self) -> None:
        found = self.estimate(box(ran(30), ran(34), slots=[held(4, 5), held(5, 7)]))
        assert isinstance(found, runtimes.Estimate)
        self.assertEqual((found.runs, found.run / 60, found.wait / 60, found.finish / 60), (2, 32, 5, 37))
        self.assertEqual(found.said(), "in about 37 min (median of 2 runs 32 min, wait 5.0 min)")
        self.assertEqual(self.estimate(box(ran(30, code=1))), runtimes.NO_TIME)
        self.assertEqual(self.estimate(box(ran(30), slots=[held(4, 5, verdict="unknown"), held(5, 7, verdict="unknown")])), runtimes.NO_SLOT)

    def test_a_request_that_says_neither_cpu_nor_gpu_takes_its_passes_word(self) -> None:
        tokens = [held(1, 9), held(2, 9), held(3, 9)]
        for kinds, cpu, wait in ((["cpu", "cpu"], None, 0), (["cpu", "gpu"], None, 9), (["cpu", None], None, 9),
                                 (["cpu"], False, 9), (["gpu"], True, 0)):
            with self.subTest(kinds=kinds, cpu=cpu):
                found = self.estimate(box(*(ran(30, n, kind=kind) for n, kind in enumerate(kinds)), slots=tokens), cpu=cpu)
                assert isinstance(found, runtimes.Estimate)
                self.assertEqual(found.wait / 60, wait)

    def test_a_pending_run_takes_the_slots_of_its_own_class(self) -> None:
        for pending, wait in (((False, False), 0), ((None, None), 30), ((True, True), 30)):
            found = self.estimate(box(ran(30)), pending=pending)
            assert isinstance(found, runtimes.Estimate)
            self.assertEqual(found.wait / 60, wait)


class Ranked(unittest.TestCase):
    def test_boxes_with_a_time_are_sorted_among_their_own_places(self) -> None:
        boxes = ["a", "b", "c", "d"]
        self.assertEqual(runtimes.ranked(boxes, {}), boxes)
        self.assertEqual(runtimes.ranked(boxes, {"a": 4, "b": 3, "c": 2, "d": 1}), ["d", "c", "b", "a"])
        self.assertEqual(runtimes.ranked(boxes, {"b": 3, "d": 1}), ["a", "d", "c", "b"], "a and c keep their places")
        self.assertEqual(runtimes.ranked(boxes, {"d": 1}), boxes)
        self.assertEqual(runtimes.ranked(boxes, {"a": 2, "b": 2, "c": 1}), ["c", "a", "b", "d"], "a tie keeps the order")

    def test_the_live_batches_are_known_only_when_every_one_says_which_it_is(self) -> None:
        self.assertEqual(box().live(), [])
        both = box(slots=[held(1, 5, request="r1"), waiting([1])]).live()
        assert both is not None
        self.assertEqual([b.request for b in both], ["r1", None])
        for line in ({**held(2, 5), "record": None}, held(2, 5, verdict="unknown"), {"event": "waiting"},
                     {**held(2, 5), "record": {"verdict": "confirmed", "batch": None}}):
            with self.subTest(line):
                self.assertIsNone(box(slots=[held(1, 5), line]).live())


if __name__ == "__main__":
    unittest.main()

"""``fleetworker/wavetimes.py`` (``board times``, ludics#2055), whole runs over fixtures: a board kept by
the store under a scratch anchor, each box's batch log read through the real far-side read (``other``
over an ssh on PATH that runs here, ``asleep`` one that does not answer), and the registry's and
GitHub's answers given, but for the case that reads the scratch anchor's own registry."""

import contextlib
import io
import json
import os
from datetime import datetime
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import board, execution, wavetimes
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests.test_fleetworker_registry import plant
from ludics.tests.test_fleetworker_status import SCRIPT, Anchor

SSH = """#!/bin/sh
for word; do case $word in asleep) exit 255 ;; esac; last=$word; done
exec sh -c "$last"
"""


def at(clock: str, day: int = 5) -> str:
    return f"2026-01-{day:02}T{clock}:00+00:00"


def batch(start: str, end: str, waited: int | None = 0, **named: str) -> dict[str, Any]:
    line: dict[str, Any] = {"started": at(start), "ended": at(end), "exit": 0, "command": "make", "waited": waited, **named}
    return line


def measured(host: str, start: str, end: str | None) -> dict[str, Any]:
    return {"request_id": f"m-{start}", "state": "concluded" if end else "running", "created_at": at(start),
            "updated_at": at(end or start), "request": {"kind": "measurement", "wave": "w0", "execution_host": host}}


class Times(Anchor):
    BEFORE: dict[str, Any] = {**batch("08:00", "09:00"), "started": at("08:00", 4), "ended": at("09:00", 4)}

    def setUp(self) -> None:
        super().setUp()
        self.write("bin/ssh", SSH)
        os.chmod(os.path.join(self.root, "bin", "ssh"), 0o755)
        self.env.update(PATH=os.path.join(self.root, "bin") + os.pathsep + self.env["PATH"],
                        FLEET_BOXES="here other", FLEET_LOCAL_BOX="here", FLEET_BOX_CORRECTNESS_SLOTS="here=2 other=1",
                        FLEET_SLOT_STATE=os.path.join(self.root, "slots"))
        self.merges: dict[str, Any] = {}
        self.asked: list[str] = []
        self.registry: list[dict[str, Any]] = []
        self.now = at("20:00")
        self.whole_wave()

    def whole_wave(self) -> None:
        """10:00 to 14:00, three tasks merged and one dropped, a log on each box that began before it."""
        self.task("t1", "10:00", "12:00", 1, standing="w-t1-here")
        self.task("t2", "10:30", "14:00", 2, worktree="/w/t2", agent_host="here",
                  placements='[{"box":"other","path":"/w/t2-leg"}]')
        self.task("t3", "10:00", "11:00", 3)
        self.row("w", "t4", state="dropped")
        self.log("here", self.BEFORE,
                 batch("09:30", "10:30", 500, request="z-1"),  # another wave's, half of it in the window
                 batch("10:00", "11:00", 60, request="w-t1-here"),
                 batch("11:00", "13:00", 999, checkout="/w/t22"),
                 batch("13:30", "14:00", 0, cwd="/w/t2/sub"),
                 batch("15:00", "16:00", 700, request="w-t1-here"))  # after the last merge
        self.log("other", self.BEFORE,
                 batch("10:00", "10:30", 600, checkout="/w/t2-leg"),
                 batch("10:30", "11:30", 0, request="z-2"))
        self.registry += [measured("other", "11:00", "12:00"), measured("other", "11:30", "13:00")]

    def task(self, task: str, launch: str, merge: str, pr: int, **fields: str) -> None:
        self.row("w", task, launched_at=f"2026-01-05T{launch}:00Z", state=f"merged #{pr}", pr=str(pr), repository="o/r", **fields)
        self.merges[str(pr)] = {"state": "MERGED", "mergedAt": f"2026-01-05T{merge}:00Z"}

    def log(self, box: str, *lines: dict[str, Any]) -> None:
        self.write(f"slots/{box}/batches.jsonl", "".join(json.dumps(line) + "\n" for line in lines))

    def github(self, _cfg: object, args: list[str]) -> Any:
        self.assertEqual([args[:2], args[3:]], [["pr", "view"], ["--repo", "o/r", "--json", "state,mergedAt"]])
        self.asked.append(args[2])
        return self.merges[args[2]]

    def times(self, listing: Done | None = None, real: bool = False) -> tuple[int, list[str]]:
        """The report; ``real`` reads the registry on the scratch anchor instead of a given listing."""
        given = execution.listing if real else mock.Mock(return_value=listing or Done(0, json.dumps(self.registry)))
        cfg = load_config(SCRIPT, self.env, host="testbox")
        clock = mock.Mock(wraps=datetime)
        clock.now.return_value = datetime.fromisoformat(self.now)
        out = io.StringIO()
        with (contextlib.redirect_stdout(out), mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(wavetimes, "datetime", clock), mock.patch.object(wavetimes, "gh_json", self.github),
              mock.patch.object(wavetimes, "listing", given)):
            rc = board.cmd_board(cfg, ["times", "w"])
        return rc, out.getvalue().splitlines()

    def gaps(self, *said: str, **asked: Any) -> list[str]:
        """The lines of an incomplete report whose gaps are exactly these."""
        rc, lines = self.times(**asked)
        self.assertEqual((rc, [line for line in lines if line.startswith("INCOMPLETE: ")]),
                         (3, [f"INCOMPLETE: {gap}" for gap in said]), lines)
        return lines

    def test_the_three_figures_of_a_wave(self) -> None:
        self.assertEqual(self.times(), (0, [
            "WAVE TIMES w: 2026-01-05T10:00:00Z to 2026-01-05T14:00:00Z, 4.0 h (first launch to last merge)",
            "slot waiting: 3 batches logged, 2 of them waited, 11 min in all; median 60s, middle half 30s to 6 min, all 0s to 10 min",
            "idle slots, here: 4.0 of 8.0 slot-hours (50%), 2 slots",
            "idle slots, other: 1.0 of 2.0 slot-hours (50%), 1 slot; a measurement held the box 2.0 h",
            "launch to merge: median 2.0 h, middle half 90 min to 2.8 h, all 60 min to 3.5 h (3 of 4 tasks)",
            "closed without a merge: t4 (dropped)"]))

    def test_a_batch_refused_a_slot_is_counted_beside_and_changes_no_other_figure(self) -> None:
        _, before = self.times()

        def refused(clock: str, waited: int, **named: str) -> dict[str, Any]:
            return {"refused": at(clock), "exit": 1, "command": "make", "waited": waited, **named}

        with open(os.path.join(self.root, "slots/here/batches.jsonl"), "a", encoding="utf-8") as f:
            for line in (refused("11:00", 1800, request="w-t1-here"), refused("12:00", 3600, cwd="/w/t2"),
                         refused("12:00", 9000, request="z-1"), refused("15:00", 9000, request="w-t1-here")):
                f.write(json.dumps(line) + "\n")
        rc, lines = self.times()
        self.assertEqual((rc, lines), (0, [before[0], before[1] + "; 2 more refused a slot after waiting 90 min in all", *before[2:]]))

    def test_github_is_asked_only_for_a_row_without_a_merge_time(self) -> None:
        """ludics#2120: ``board close`` writes ``merged_at``; a row it closed before that, or one whose value
        is no time, is asked."""
        report = self.times()
        self.assertEqual(self.asked, ["1", "2", "3"])
        times = {f"t{n}": self.merges[str(n)]["mergedAt"] for n in (1, 2, 3)}
        self.asked.clear()
        self.row("w", "t1", merged_at=times["t1"])
        self.row("w", "t3", merged_at="")
        self.assertEqual(self.times(), report)
        self.assertEqual(self.asked, ["2", "3"])
        self.asked.clear()
        for task, when in times.items():
            self.row("w", task, merged_at=when)
        self.assertEqual(self.times(), report)
        self.assertEqual(self.asked, [])

    def test_a_box_that_does_not_answer_or_has_no_log_is_named(self) -> None:
        self.env["FLEET_BOXES"] = "here other asleep bare"
        self.log("other", {"note": "no batch"})
        lines = self.gaps(*(f"{why}, so its idle time and the wave's waits there are not known" for why in (
            f"the batch log on other ({self.root}/slots/other/batches.jsonl) holds no batch",
            "batch log unread: asleep did not answer",
            f"no batch log on bare ({self.root}/slots/bare/batches.jsonl)")))
        self.assertEqual([line for line in lines if line.startswith("idle slots, ")], [
            "idle slots, here: 4.0 of 8.0 slot-hours (50%), 2 slots", "idle slots, other: not known",
            "idle slots, asleep: not known", "idle slots, bare: not known"])

    def test_a_box_of_the_wave_that_left_the_roster_is_named(self) -> None:
        self.env.update(FLEET_BOXES="here", FLEET_BOX_CORRECTNESS_SLOTS="here=2")
        rc, lines = self.times()
        self.assertEqual((rc, lines[3]), (3, "idle slots, other: not known"))
        self.assertRegex(lines[-1], "^INCOMPLETE: batch log unread on other: other is no box of this fleet")

    def test_a_log_that_begins_inside_the_window_covers_the_rest_of_it(self) -> None:
        self.log("here", batch("10:00", "11:00", 60, request="w-t1-here"), batch("12:00", "13:00", request="z"))
        lines = self.gaps("the batch log on here begins at 2026-01-05T11:00:00Z; nothing is known of the box before")
        self.assertIn("idle slots, here: 5.0 of 6.0 slot-hours (83%), 2 slots", lines)
        self.log("here", batch("15:00", "16:00"))
        lines = self.gaps("the batch log on here begins at 2026-01-05T16:00:00Z, after the window")
        self.assertIn("idle slots, here: not known", lines)

    def test_a_batch_that_does_not_say_its_wait_is_counted_apart(self) -> None:
        self.log("other", self.BEFORE, batch("10:00", "10:30", None, checkout="/w/t2-leg"))
        lines = self.gaps("1 of the wave's batches on other do not say how long they waited")
        self.assertRegex(lines[1], "^slot waiting: 3 batches logged, 1 of them waited, 60s in all;")
        self.log("here", self.BEFORE)
        lines = self.gaps("1 of the wave's batches on other do not say how long they waited")
        self.assertEqual(lines[1], "slot waiting: not known, 1 batches of the wave logged")

    def test_no_logged_batch_is_no_wait_of_zero(self) -> None:
        self.log("here", self.BEFORE)
        self.log("other", self.BEFORE)
        lines = self.gaps("no batch of the wave is in any log that was read")
        self.assertEqual(lines[1], "slot waiting: not known, no batches of the wave logged")

    def test_an_open_task_moves_the_window_to_now(self) -> None:
        self.row("w", "t5", launched_at="2026-01-05T09:00:00Z", state="launched")
        self.row("w", "t6", state="?")
        lines = self.gaps("still open: t5 (active), t6 (unknown)")
        self.assertEqual(lines[0], "WAVE TIMES w: 2026-01-05T09:00:00Z to 2026-01-05T20:00:00Z, 11.0 h (first launch to now)")
        self.assertIn(" (3 of 6 tasks)", lines[4])

    def test_a_task_with_a_time_missing_is_named_and_left_out(self) -> None:
        self.merges["1"] = "gh pr view 1 exit 1: down"
        self.merges["3"] = {"state": "MERGED", "mergedAt": None}
        self.row("w", "t5", state="merged at abc")
        self.task("t6", "10:00", "09:00", 6)
        self.task("t7", "10:00", "13:00", 7)
        self.row("w", "t7", launched_at="soon")
        self.task("t8", "10:00", "13:00", 8)
        self.row("w", "t8", state="closed")
        self.merges["8"] = {"state": "CLOSED", "mergedAt": None}
        lines = self.gaps(
            "task t1 has no merge time: o/r#1 could not be read (gh pr view 1 exit 1: down)",
            "task t3 has no merge time: GitHub gives no merge time for o/r#3",
            "task t5 has no merge time: its row names no PR",
            "task t6 is left out: its PR merged before its launch time on the board",
            "task t7 has no launch time on the board")
        self.assertEqual(lines[4:6], ["launch to merge: median 3.5 h (1 of 8 tasks)",
                                      "closed without a merge: t4 (dropped), t8 (its PR is not merged)"])

    def test_a_merge_time_not_known_leaves_the_window_open(self) -> None:
        self.merges["2"] = "gh pr view 2 exit 1: down"  # the last to merge
        lines = self.gaps("task t2 has no merge time: o/r#2 could not be read (gh pr view 2 exit 1: down)")
        self.assertEqual(lines[0], "WAVE TIMES w: 2026-01-05T10:00:00Z to 2026-01-05T20:00:00Z, 10.0 h (first launch to now)")
        self.assertRegex(lines[1], "^slot waiting: 4 batches logged")

    def test_the_registry_adds_the_waves_own_records(self) -> None:
        self.log("other", self.BEFORE, batch("13:00", "14:00", 5, request="w-extra"), batch("13:00", "14:00", 7, cwd="/w/dispatched"))
        self.assertRegex(self.times()[1][1], "^slot waiting: 2 batches logged")
        self.registry += [{"request_id": "w-extra", "state": "concluded", "checkout": "/w/dispatched",
                           "request": {"wave": "w", "kind": "correctness", "execution_host": "other"}}]
        self.assertRegex(self.times()[1][1], "^slot waiting: 4 batches logged")
        self.registry += [{"request_id": "w-far", "state": "concluded",
                           "request": {"wave": "w", "kind": "correctness", "execution_host": "gone"}}]
        self.assertIn("idle slots, gone: not known", self.times()[1])

    def test_a_box_that_only_measured_for_the_wave_is_named_when_it_left_the_roster(self) -> None:
        self.registry += [{**measured("gone", "11:00", "12:00"), "request": {
            "wave": "w", "kind": "measurement", "execution_host": "gone"}}]
        rc, lines = self.times()
        self.assertEqual((rc, lines[4]), (3, "idle slots, gone: not known"))
        self.assertRegex(lines[-1], "^INCOMPLETE: batch log unread on gone: ")

    def test_a_loops_tip_run_is_the_waves_by_where_it_ran(self) -> None:
        self.log("other", self.BEFORE, batch("13:00", "14:00", 5, cwd="/loops/multidev"))
        self.assertRegex(self.times()[1][1], "^slot waiting: 2 batches logged")
        # As waveloop.payload_of reserves it and tiprun.py records it: no ``checkout``.
        run: dict[str, Any] = {"request_id": "w-multidev-1", "state": "concluded", "tip_run": True,
                               "remote_checkout": "/loops/multidev", "request": {
                                   "wave": "w", "worker": "coordinator", "transport": "coordinator", "integration": True,
                                   "kind": "correctness", "execution_host": "other"}}
        self.registry.append(run)
        self.assertRegex(self.times()[1][1], "^slot waiting: 3 batches logged")
        del run["tip_run"]  # any other record's is where a run was read, a shared clone perhaps
        self.assertRegex(self.times()[1][1], "^slot waiting: 2 batches logged")

    def test_an_unread_registry_is_said_and_an_unreached_anchor_ends_the_report(self) -> None:
        lines = self.gaps("the registry could not be read, so a measurement's time counts as idle and a batch is"
                          " known as the wave's by the board alone", listing=Done(1, ""))
        self.assertIn("idle slots, other: 2.5 of 4.0 slot-hours (62%), 1 slot", lines)
        self.assertEqual(self.times(listing=Done(255, "")), (4, ["BOARD UNREACHABLE local"]))

    def test_an_outstanding_measurement_holds_the_box_to_the_end(self) -> None:
        self.registry[:] = [measured("other", "09:00", None)]
        self.assertIn("idle slots, other: none open; a measurement held the box 4.0 h", self.times()[1])

    def test_the_report_changes_no_board_record_or_log(self) -> None:
        def files() -> dict[str, bytes]:
            found: dict[str, bytes] = {}
            for folder, _, names in os.walk(self.root):
                for name in names:
                    with open(os.path.join(folder, name), "rb") as f:
                        found[os.path.join(folder, name)] = f.read()
            return found
        before = files()
        self.assertEqual(self.times(real=True)[0], 0)
        lock = os.path.join(self.root, "executions.lock")  # the registry's own, made by its first listing
        self.assertEqual(files(), {**before, lock: b""})
        plant(self.root, "token")
        before = files()
        rc, lines = self.times(real=True)
        self.assertEqual((rc, lines[4]), (3, "idle slots, mac: not known"), "the planted records' box, so they were read")
        self.assertEqual(files(), before)

    def test_a_wave_without_a_board_has_no_report(self) -> None:
        os.remove(os.path.join(self.root, "boards", "w.json"))
        self.assertEqual(self.times(), (1, []))

    def test_usage(self) -> None:
        for words in ([], [""], ["w", "x"]):
            with self.assertRaises(cli.Exit) as caught, contextlib.redirect_stderr(io.StringIO()):
                board.cmd_board(self.cfg, ["times", *words])
            self.assertEqual(caught.exception.rc, 2)

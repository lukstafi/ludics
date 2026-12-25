"""The fleet's schedule (ludics#2055): ludics.fleetworker.boardstore's ``schedule-`` actions, and
ludics.fleetworker.schedule's command-line reading."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import boardstore, schedule
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests.test_fleetworker_registry import supply_facts

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
NOW = datetime(2026, 12, 25, 16, 0, 5, tzinfo=timezone.utc)
STAMPED = "2026-12-25T16:00:05Z"


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-schedule-test."))
        self.path = os.path.join(self.root, "schedule.json")
        clock = mock.patch.object(boardstore, "now_utc", return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def call(self, action: str, payload: dict[str, Any], caller: str = "mac/one") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = boardstore.run(["-", self.root, action, caller, json.dumps(payload)])
        return rc, out.getvalue(), err.getvalue()

    def take(self, caller: str = "mac/one") -> str:
        rc, out, err = self.call("schedule-take", {}, caller)
        self.assertEqual((rc, err), (0, ""))
        return out

    def set(self, project: str | None, *words: str, new: bool = False, caller: str = "mac/one") -> tuple[int, str, str]:
        return self.call("schedule-set", {"project": project, "new_project": new,
                                          "fields": [word.split("=", 1) for word in words]}, caller)

    def write(self, project: str | None, *words: str, new: bool = False) -> None:
        rc, _, err = self.set(project, *words, new=new)
        self.assertEqual((rc, err), (0, ""))

    def doc(self) -> dict[str, Any]:
        rc, out, err = self.call("schedule-show", {"json": True})
        self.assertEqual((rc, err), (0, ""))
        return json.loads(out)

    def bytes(self) -> bytes:
        with open(self.path, "rb") as f:
            return f.read()

    def seed(self, doc: Any) -> None:
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def refuses(self, why: str, project: str | None, *words: str, new: bool = False) -> None:
        before = self.bytes()
        rc, out, err = self.set(project, *words, new=new)
        self.assertEqual((rc, out), (1, ""), words)
        self.assertRegex(err, r"\ASCHEDULE REFUSED: .*" + why)
        self.assertEqual(self.bytes(), before, "a refusal writes nothing")


class Fields(Case):
    def setUp(self) -> None:
        super().setUp()
        self.take()
        self.write("ludics", "state=running", "wave=wave-20261225-ludics", new=True)

    def test_every_field_is_set_shown_and_cleared(self) -> None:
        self.write("ludics", "state=closing", "shares=rog=4 mac=0", "planned_at=now")
        self.write(None, "last_sweep_at=2026-12-20T05:00:00Z", "next_pause=2027-01-06")
        self.assertEqual(self.doc(), {
            "schedule": 1, "created_at": STAMPED, "updated_at": STAMPED,
            "keeper": {"id": "mac/one", "since": STAMPED},
            "last_sweep_at": "2026-12-20T05:00:00Z", "next_pause": "2027-01-06",
            "projects": {"ludics": {"state": "closing", "wave": "wave-20261225-ludics", "shares": {"rog": 4, "mac": 0},
                                    "planned_at": STAMPED, "updated_at": STAMPED}}})
        self.assertEqual(self.call("schedule-show", {})[1], f"""# Schedule

- keeper: mac/one since {STAMPED}
- updated_at: {STAMPED}
- last_sweep_at: 2026-12-20T05:00:00Z
- next_pause: 2027-01-06

| project | state | wave | shares | planned_at | updated_at |
| --- | --- | --- | --- | --- | --- |
| ludics | closing | wave-20261225-ludics | rog=4 mac=0 | {STAMPED} | {STAMPED} |
""")
        self.write("ludics", "state=held", "wave=none", "shares=none", "planned_at=none")
        self.write(None, "last_sweep_at=none", "next_pause=none")
        self.assertEqual(self.doc()["projects"], {"ludics": {"state": "held", "updated_at": STAMPED}})
        self.assertEqual(set(self.doc()), {"schedule", "created_at", "updated_at", "keeper", "projects"})
        self.assertIn("- next_pause: -\n", self.call("schedule-show", {})[1])

    def test_one_project_s_write_leaves_the_rest(self) -> None:
        self.write("ocannl", "state=ready", "shares=rog=2", new=True)
        before = self.doc()["projects"]["ludics"]
        self.write("ocannl", "state=held")
        self.assertEqual(self.doc()["projects"],
                         {"ludics": before, "ocannl": {"state": "held", "shares": {"rog": 2}, "updated_at": STAMPED}})

    def test_values_outside_a_field_s_form_refuse(self) -> None:
        for word, why in (("state=paused", "one of running, closing, ready, held"), ("state=none", "one of running"),
                          ("wave=a b", "a wave must be"), ("wave=", "a wave must be"),
                          ("shares=rog", "shares are"), ("shares=rog=-1", "shares are"), ("shares=rog=1.5", "shares are"),
                          ("shares=rog=1 rog=2", "each box once"), ("shares=", "at least one"),
                          ("planned_at=2026-12-25", "YYYY-MM-DDTHH"), ("planned_at=2026-12-25T1:00:00Z", "YYYY-MM-DDTHH"),
                          ("next_pause=2027-01-06", "not one of a project's keys"), ("owner=x", "not one of a project's keys")):
            self.refuses(why, "ludics", word)
        for word, why in (("next_pause=2027-02-30", "YYYY-MM-DD"), ("next_pause=2027-1-6", "YYYY-MM-DD"),
                          ("next_pause=sunday", "YYYY-MM-DD"), ("state=held", "not one of the schedule's own keys")):
            self.refuses(why, None, word)
        self.refuses("names each key once", "ludics", "state=held", "state=ready")

    def test_one_bad_pair_refuses_the_whole_write(self) -> None:
        self.refuses("a wave must be", "ludics", "state=held", "wave=a b")

    def test_a_time_in_the_future_refuses(self) -> None:
        self.write("ludics", f"planned_at={STAMPED}")
        self.refuses("in the future", "ludics", "planned_at=2026-12-25T16:00:06Z")
        self.refuses("in the future", None, "last_sweep_at=2026-12-26T00:00:00Z")

    def test_a_pause_has_passed_once_its_date_is_over_in_every_zone(self) -> None:
        self.refuses("has passed", None, "next_pause=2026-12-24")
        self.write(None, "next_pause=2026-12-25")
        self.clock.return_value = NOW.replace(hour=11, minute=59)  # still the 24th at UTC-12
        self.write(None, "next_pause=2026-12-24")
        self.refuses("has passed", None, "next_pause=2026-12-23")
        self.clock.return_value = NOW.replace(hour=12, minute=0, second=0)
        self.refuses("has passed", None, "next_pause=2026-12-24")

    def test_each_write_stamps_what_it_wrote_and_nothing_else(self) -> None:
        def stamps() -> list[str]:
            doc = self.doc()
            return [stamp[11:13] for stamp in (doc["created_at"], doc["keeper"]["since"], doc["updated_at"],
                                               *(entry["updated_at"] for entry in doc["projects"].values()))]

        self.write("ocannl", "state=ready", new=True)
        self.assertEqual(stamps(), ["16", "16", "16", "16", "16"])
        self.clock.return_value = NOW.replace(hour=17)
        self.write("ludics", "planned_at=now")
        self.assertEqual(stamps(), ["16", "16", "17", "17", "16"])
        self.assertEqual(self.doc()["projects"]["ludics"]["planned_at"], "2026-12-25T17:00:05Z")
        self.clock.return_value = NOW.replace(hour=18)
        self.write(None, "last_sweep_at=now")
        self.assertEqual(stamps(), ["16", "16", "18", "17", "16"])
        self.clock.return_value = NOW.replace(hour=19)
        self.assertEqual(self.take("tuf/two"), "SCHEDULE TAKEN by tuf/two -- was mac/one since 2026-12-25T16:00:05Z,"
                                               " last written 2026-12-25T18:00:05Z\n")
        self.assertEqual(stamps(), ["16", "19", "19", "17", "16"])
        self.assertEqual(self.doc()["last_sweep_at"], "2026-12-25T18:00:05Z")

    def test_a_pause_may_fall_on_any_weekday(self) -> None:
        for day in range(1, 8):
            self.write(None, f"next_pause=2027-01-0{day}")

    def test_running_and_closing_need_a_wave(self) -> None:
        self.refuses("ludics is running, which needs its wave", "ludics", "wave=none")
        self.refuses("ocannl is closing, which needs its wave", "ocannl", "state=closing", new=True)
        self.write("ocannl", "state=closing", "wave=w", new=True)

    def test_a_new_project_is_said_to_be_one(self) -> None:
        self.refuses(r"no project ludic in the schedule; the nearest is ludics \(a new one takes set --new-project\)",
                     "ludic", "state=held")
        self.refuses("a new project needs its state", "ocannl", "planned_at=now", new=True)
        self.refuses("a project must be", "a/b", "state=held", new=True)
        self.write("ludics", "state=held", new=True)  # as board set --new-row: no refusal on one that is there


class Keeper(Case):
    def test_take_starts_the_file_and_set_does_not(self) -> None:
        self.assertEqual(self.set(None, "next_pause=2027-01-06"),
                         (1, "", "SCHEDULE REFUSED: no schedule on the anchor (schedule take starts it)\n"))
        self.assertEqual(os.listdir(self.root), [])
        self.assertEqual(self.take(), "SCHEDULE TAKEN by mac/one (started)\n")
        self.assertEqual(self.doc()["projects"], {})

    def test_only_the_keeper_writes_and_a_replaced_one_is_told(self) -> None:
        self.take()
        self.write("ludics", "state=held", new=True)
        before = self.bytes()
        rc, out, err = self.set("ludics", "state=ready", caller="tuf/two")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn(f"kept by mac/one since {STAMPED}, last written {STAMPED}, not by tuf/two", err)
        self.assertEqual(self.bytes(), before)
        self.assertEqual(self.take("tuf/two"),
                         f"SCHEDULE TAKEN by tuf/two -- was mac/one since {STAMPED}, last written {STAMPED}\n")
        self.assertEqual(self.doc()["projects"]["ludics"]["state"], "held", "a take keeps the schedule")
        self.refuses("kept by tuf/two", "ludics", "state=ready")
        self.assertEqual(self.set("ludics", "state=ready", caller="tuf/two")[0], 0)

    def test_a_repeated_take_writes_nothing(self) -> None:
        self.take()
        before = self.bytes()
        with mock.patch.object(boardstore, "publish", side_effect=AssertionError("written")):
            self.assertEqual(self.take(), f"SCHEDULE TAKEN already by mac/one since {STAMPED}\n")
        self.assertEqual(self.bytes(), before)


class Document(Case):
    def test_a_later_field_is_read_shown_and_kept(self) -> None:
        self.take()
        self.write("ludics", "state=held", new=True)
        doc = self.doc()
        doc["cap"] = {"waves": 3}
        doc["keeper"]["box"] = "mac"
        doc["projects"]["ludics"].update(state="paused", order=["a|b", 1])
        self.seed(doc)
        self.assertEqual(self.doc(), doc)
        view = self.call("schedule-show", {})[1]
        self.assertIn('- keeper box: mac\n- cap: {"waves": 3}\n', view)
        self.assertIn("| project | state | wave | shares | planned_at | updated_at | order |\n", view)
        self.assertIn('| ludics | paused | - | - | - | ' + STAMPED + ' | ["a\\|b", 1] |\n', view)
        self.write("ludics", "planned_at=now")
        doc["projects"]["ludics"]["planned_at"] = STAMPED
        self.assertEqual(self.doc(), doc)
        self.take("tuf/two")
        self.assertEqual(self.doc(), {**doc, "keeper": {"id": "tuf/two", "since": STAMPED, "box": "mac"}})

    def test_a_file_that_is_no_schedule_is_never_overwritten(self) -> None:
        self.take()
        self.write("ludics", "state=held", new=True)
        good = self.doc()
        project = good["projects"]["ludics"]
        bads: list[Any] = [
            [], {**good, "schedule": 2}, {**good, "schedule": True}, {**good, "keeper": "x"},
            {**good, "next_pause": "soon"}, {**good, "last_sweep_at": 5}, {**good, "projects": []},
            {**good, "projects": {"ludics": {**project, "shares": {"rog": "4"}}}},
            {**good, "projects": {"ludics": {**project, "state": 1}}},
            {**good, "projects": {"ludics": {**project, "state": "running"}}}]
        for bad in bads:
            self.seed(bad)
            before = self.bytes()
            for action, payload in (("schedule-show", {}), ("schedule-take", {}),
                                    ("schedule-set", {"project": None, "fields": [["next_pause", "none"]]})):
                rc, out, err = self.call(action, payload, "tuf/two")
                self.assertEqual((rc, out), (1, ""), bad)
                self.assertRegex(err, r"\ASCHEDULE REFUSED: .* is not a valid schedule \(")
            self.assertEqual(self.bytes(), before)

    def test_what_may_stand_at_the_path(self) -> None:
        self.assertEqual(self.call("schedule-show", {}), (5, "", "SCHEDULE REFUSED: no schedule on the anchor\n"))
        self.take()
        real = os.path.join(self.root, "elsewhere.json")
        os.rename(self.path, real)
        for make in (lambda: os.symlink(real, self.path), lambda: os.symlink("nothing", self.path),
                     lambda: os.mkfifo(self.path), lambda: os.mkdir(self.path)):
            make()
            for action in ("schedule-show", "schedule-take"):
                rc, _, err = self.call(action, {}, "tuf/two")
                self.assertEqual(rc, 1)
                self.assertIn("is no regular file; left as it is", err)
            (os.rmdir if os.path.isdir(self.path) and not os.path.islink(self.path) else os.unlink)(self.path)
        shutil.rmtree(self.root)
        rc, _, err = self.call("schedule-show", {})
        self.assertEqual((rc, err), (1, f"SCHEDULE REFUSED: the anchor state root {self.root} is not a directory\n"))
        os.mkdir(self.root)

    def test_a_write_is_one_replace_that_leaves_no_debris(self) -> None:
        self.take()
        before = self.bytes()
        with mock.patch.object(boardstore.os, "replace", side_effect=OSError("disk")) as replace:
            self.assertEqual(self.set(None, "next_pause=2027-01-06")[0], 1)
        self.assertEqual(replace.call_count, 1)
        self.assertEqual((self.bytes(), os.listdir(self.root)), (before, ["schedule.json"]))

    def test_the_board_scan_does_not_see_it(self) -> None:
        self.take()
        supply_facts()
        self.assertEqual(self.call("scan", {"since_hours": None}), (0, '{"boards": [], "refused": []}\n', ""))
        self.assertEqual(self.call("set", {"wave": "w", "create": True, "new_row": True, "task": "t",
                                           "fields": [["state", "pending"]]})[0], 0)
        boards = json.loads(self.call("scan", {"since_hours": None})[1])
        self.assertEqual(([b["wave"] for b in boards["boards"]], boards["refused"]), (["w"], []))


class CommandLine(unittest.TestCase):
    def run_verb(self, *args: str, **env: str) -> tuple[int, str, list[tuple[str, list[str]]]]:
        cfg = load_config(os.path.join(CHECKOUT, "issue-wave/scripts/fleet-worker.sh"),
                          {"HOME": "/h", "FLEET_COORDINATOR": "me", "FLEET_BOXES": "rog mac",
                           "FLEET_BOX_CORRECTNESS_SLOTS": "rog=4", **env})
        sent: list[tuple[str, list[str]]] = []

        def far(cfg: Any, box: str, script: str, argv: list[str], **_: Any) -> Done:
            sent.append((script, argv))
            return Done(0, "")

        err = io.StringIO()
        with mock.patch.object(schedule, "run_on", far), contextlib.redirect_stderr(err), \
                mock.patch.object(schedule, "short_hostname", return_value="host"):
            try:
                rc = schedule.cmd_schedule(cfg, list(args))
            except cli.Exit as exc:
                return exc.rc, exc.message, sent
        return rc, err.getvalue(), sent

    def test_a_writer_takes_the_lock_and_names_itself_and_a_reader_does_neither(self) -> None:
        for args, action in ((["take"], "schedule-take"), (["set", "next_pause=none"], "schedule-set")):
            rc, _, [(script, argv)] = self.run_verb(*args, FLEET_LOCK_WAIT="7")
            self.assertEqual((rc, argv), (0, ["7", action, "host/me", "-"]))
            self.assertIn(schedule.LOCKED, script)
            self.assertEqual(self.run_verb(*args, FLEET_COORDINATOR="")[0], 2)
        rc, _, [(script, argv)] = self.run_verb("show", FLEET_COORDINATOR="")
        self.assertEqual((rc, argv), (0, ["schedule-show", "x", "-"]))
        self.assertNotIn(schedule.LOCKED, script)

    def test_set_reads_a_project_before_its_pairs(self) -> None:
        self.assertEqual(schedule.set_payload(["next_pause=x=y"]),
                         {"project": None, "new_project": False, "fields": [["next_pause", "x=y"]]})
        self.assertEqual(schedule.set_payload(["--new-project", "p", "state=held"]),
                         {"project": "p", "new_project": True, "fields": [["state", "held"]]})

    def test_a_line_off_the_grammar_is_a_usage_error(self) -> None:
        for args in ([], ["show", "x"], ["take", "x"], ["edit"], ["set"], ["set", "p"], ["set", "p", "novalue"],
                     ["set", "--new-project", "state=held"], ["set", "--take", "state=held"], ["set", "", "state=held"]):
            rc, _, sent = self.run_verb(*args)
            self.assertEqual((rc, sent), (2, []), args)

    def test_shares_name_roster_boxes_within_their_slots(self) -> None:
        for shares, why in (("tuf=1", "tuf, which is not in FLEET_BOXES"), ("rog=5", "above its 4"), ("mac=2", "above its 1")):
            rc, err, sent = self.run_verb("set", "p", "state=held", f"shares={shares}")
            self.assertEqual((rc, sent), (1, []))
            self.assertRegex(err, "SCHEDULE REFUSED: shares .*" + why)
        for shares in ("rog=4 mac=0", "none", "off the grammar"):  # the last is the store's to refuse
            self.assertEqual(len(self.run_verb("set", "p", f"shares={shares}")[2]), 1)

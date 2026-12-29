"""stalltree.py (ludics#1745): A STALL's tree and slot readings, and the ``status`` flags that print them."""

import dataclasses
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from typing import Any
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import farside, stalltree, wavedrive, workers
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests.fake import git_warning_once
from ludics.tests.farwords import sent, words


class CpuTime(unittest.TestCase):
    def test_the_two_shapes_and_no_other(self) -> None:
        cases: dict[str, float | None] = {
            "00:00:07": 7, "01:02:03": 3723, "2-03:04:05": 2 * 86400 + 11045, "100:00:00": 360000,  # procps
            "0:07.25": 7.25, "12:34.56": 754.56, "1234:00.00": 74040,  # BSD/macOS, minutes uncapped
            "7": None, "1:2:3": None, "0:7.25": None, "00:00:07.5": None, "-1:00.00": None, "": None, "1:00": None,
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                got = stalltree.cputime(text)
                if want is None:
                    self.assertIsNone(got)
                else:
                    self.assertAlmostEqual(got or -1.0, want)


class Tree(unittest.TestCase):
    def test_a_tree_reads_its_proc_lines_and_an_unread_one_is_none(self) -> None:
        out = ("TREE roots=900 901\n"
               "PROC 1001 900 00:01:00 Sun Dec  3 16:06:24 2026 invargent -x 'a b'\n"
               "PROC 1002 1001 1:00.50 Mon Dec 14 01:00:00 2026 sh\n"
               "PROC 1003 1001 bogus Mon Dec 14 01:00:00 2026 sh\n"
               "PROC x 1 00:00:01 Mon Dec 14 01:00:00 2026 sh\n"
               "PROC 1004  900   0:01.00 Sun Dec  3 16:06:24 2026     sleep 5\n"
               "PROC 1005 900 00:00:02 T123456 make -j\n"
               "RUNNING far/w1-42 kind=codex ...\n")
        tree = stalltree.parse_tree(out)
        assert tree is not None
        self.assertEqual([(p.pid, p.ppid, p.cpu, p.start, p.args) for p in tree.procs],
                         [(1001, 900, 60, "Sun Dec 3 16:06:24 2026", "invargent -x 'a b'"),
                          (1002, 1001, 60.5, "Mon Dec 14 01:00:00 2026", "sh"),
                          (1003, 1001, None, "Mon Dec 14 01:00:00 2026", "sh"),
                          (1004, 900, 1.0, "Sun Dec 3 16:06:24 2026", "sleep 5"),  # ps's padded columns
                          (1005, 900, 2, "T123456", "make -j")])  # Linux: the kernel's start tick
        self.assertEqual(tree.procs[0].key, "1001 Sun Dec 3 16:06:24 2026")
        for unread in ("TREE? no CLI process of far/w1-42\nRUNNING ...\n", "RUNNING ...\n",
                       "PROC 1001 900 00:01:00 Sun Dec  3 16:06:24 2026 x\n"):
            self.assertIsNone(stalltree.parse_tree(unread), unread)
        empty = stalltree.parse_tree("TREE roots=900\nRUNNING ...\n")
        self.assertEqual(empty.procs if empty else None, ())


def proc(pid: int, cpu: float | None, ppid: int = 900, start: str = "s") -> stalltree.Proc:
    return stalltree.Proc(pid, ppid, cpu, start, "x")


class BusyStep(unittest.TestCase):
    def test_a_streak_starts_at_the_earlier_sample_and_lasts_while_every_interval_is_busy(self) -> None:
        sample = stalltree.busy_step(None, stalltree.Tree((proc(1, 100.0),)), 0.0)
        for at in (30.0, 60.0, 90.0):
            sample = stalltree.busy_step(sample, stalltree.Tree((proc(1, 100.0 + at),)), at)
        assert sample is not None
        self.assertEqual(sample["procs"]["1 s"], {"cpu": 190.0, "at": 90.0, "since": 0.0, "from": 100.0})
        tree = stalltree.Tree((proc(1, 190.0),))
        [busy] = stalltree.busy_for(sample, tree, 90)
        self.assertEqual((busy.proc.pid, busy.since, busy.share), (1, 0.0, 1.0))
        self.assertEqual(stalltree.busy_for(sample, tree, 91), [])
        # An interval under BUSY_SHARE ends it; the next busy one starts another.
        sample = stalltree.busy_step(sample, stalltree.Tree((proc(1, 200.0),)), 120.0)
        assert sample is not None
        self.assertIsNone(sample["procs"]["1 s"]["since"])

    def test_whole_cpu_seconds_on_a_short_poll_do_not_end_a_streak(self) -> None:
        # procps prints whole CPU-seconds: a CPU-bound process polled every 2 s gains 1 or 2 by turns.
        sample: dict[str, Any] | None = None
        for at in range(0, 62, 2):
            sample = stalltree.busy_step(sample, stalltree.Tree((proc(1, float(at - (at // 2) % 2)),)), float(at))
        assert sample is not None
        self.assertEqual(sample["procs"]["1 s"]["since"], 0.0, "judged over BUSY_SPAN, it stays busy")

    def test_a_short_interval_that_shows_the_share_extends_a_streak_and_one_that_does_not_keeps_it(self) -> None:
        sample = None
        for at, cpu in ((0.0, 0.0), (870.0, 870.0), (899.0, 899.0), (900.0, 900.0)):  # procps: 00:14:59, 00:15:00
            sample = stalltree.busy_step(sample, stalltree.Tree((proc(1, cpu),)), at)
        [busy] = stalltree.busy_for(sample, stalltree.Tree((proc(1, 900.0),)), 900)
        self.assertEqual((busy.since, busy.through), (0.0, 900.0))
        idle = None
        for at, cpu in ((0.0, 0.0), (885.0, 708.0), (900.0, 708.0)):  # 80% to 885 s, idle after
            idle = stalltree.busy_step(idle, stalltree.Tree((proc(1, cpu),)), at)
        assert idle is not None
        self.assertEqual((idle["procs"]["1 s"]["at"], idle["procs"]["1 s"]["since"]), (885.0, 0.0), "inconclusive: kept")
        self.assertEqual(stalltree.busy_for(idle, stalltree.Tree((proc(1, 708.0),)), 900), [])

    def test_what_has_no_streak(self) -> None:
        base = stalltree.busy_step(None, stalltree.Tree((proc(1, 100.0), proc(2, 5.0))), 100.0)
        cases: dict[str, tuple[stalltree.Tree, float]] = {
            "a new process": (stalltree.Tree((proc(3, 500.0),)), 130.0),
            "a reused pid": (stalltree.Tree((proc(1, 130.0, start="t"),)), 130.0),
            "a time that went down": (stalltree.Tree((proc(1, 90.0),)), 130.0),
            "a clock that ran back": (stalltree.Tree((proc(1, 130.0),)), 70.0),
            "the same clock": (stalltree.Tree((proc(1, 130.0),)), 100.0),
            "an unread time": (stalltree.Tree((proc(1, None),)), 130.0),
            "under the share": (stalltree.Tree((proc(1, 123.0),)), 130.0),
        }
        for what, (tree, at) in cases.items():
            with self.subTest(what):
                sample = stalltree.busy_step(base, tree, at)
                assert sample is not None
                self.assertTrue(all(entry["since"] is None for entry in sample["procs"].values()), sample)
        self.assertIs(stalltree.busy_step(base, None, 130.0), base, "an unread tree keeps the previous sample")

    def test_the_samples_file_reads_its_own_version_and_shape_alone(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "logs", "drive.busy")
            rows: dict[str, dict[str, Any]] = {"t42 w1-42": {"at": 1.0, "procs": {"1 s": {"cpu": 2.0, "at": 1.0, "since": None, "from": None}}}}
            stalltree.save_busy(path, rows)
            self.assertEqual(stalltree.load_busy(path), rows)
            for text in ("", "{", json.dumps({"v": 99, "rows": rows}), json.dumps({"v": 1, "rows": rows}),
                         json.dumps({"v": 2, "rows": {"k": {"at": 1, "procs": {"1 s": {"cpu": 2, "since": None, "from": None}}}}}),
                         json.dumps({"v": 2, "rows": {"k": {"at": "1", "procs": {}}}}),
                         json.dumps({"v": 2, "rows": {"k": {"at": 1, "procs": {"1 s": {"cpu": 2, "at": 1, "since": 1, "from": None}}}}})):
                with open(path, "w") as f:
                    f.write(text)
                self.assertEqual(stalltree.load_busy(path), {}, text)


def slot_line(pid: int, verdict: str = "confirmed", own: str | None = "/w/t42", taken: str = "2026-12-13T10:00:00+00:00",
              deadline: int | None = None, left: int | None = None, event: str = "held") -> str:
    record = {"verdict": verdict, "pid": pid, "own_checkout": own, "taken": taken, "deadline": deadline, "left": left}
    return "SLOT " + json.dumps({"event": event, "at": "2026-12-13T10:30:00+00:00", "slot": 2, "pid": pid, "record": record})


class Slots(unittest.TestCase):
    def test_only_a_held_confirmed_record_is_read(self) -> None:
        out = "\n".join(["SLOTS", slot_line(1), slot_line(2, verdict="unconfirmed"), slot_line(3, event="waiting"),
                         "SLOT not json", 'SLOT {"event": "held", "record": null}', "RUNNING ..."])
        [hold] = stalltree.parse_slots(out) or []
        self.assertEqual((hold.pid, hold.own_checkout, hold.age), (1, "/w/t42", 1800.0))
        self.assertEqual(stalltree.parse_slots("SLOTS\nRUNNING ...\n"), [], "an empty listing is a reading")
        for unread in ("RUNNING ...\n", "SLOT? exit=127 no python\nRUNNING ...\n"):
            self.assertIsNone(stalltree.parse_slots(unread), unread)

    def test_the_own_hold_and_its_bound(self) -> None:
        def hold(**fields: Any) -> stalltree.Hold:
            return dataclasses.replace(stalltree.Hold(2, 1, "/w/t42", None, None, 600.0), **fields)

        cases: dict[str, tuple[stalltree.Hold, bool]] = {
            "its own, young": (hold(), True),
            "its own, spelled with a trailing separator": (hold(own_checkout="/w/t42/"), True),
            "its own, past the bound": (hold(age=3600.0), False),
            "its own, of an unread age": (hold(age=None), False),
            "its own, deadline left": (hold(deadline=7200, left=1, age=99999.0), True),
            "its own, deadline spent": (hold(deadline=7200, left=0, age=1.0), False),
            "another checkout's": (hold(own_checkout="/w/t43"), False),
            "a prefix of it": (hold(own_checkout="/w/t4"), False),
            "none named": (hold(own_checkout=None), False),
        }
        for what, (h, explains) in cases.items():
            with self.subTest(what):
                got, _ = stalltree.own_hold([h], "/w/t42", 3600)
                self.assertEqual(got is not None, explains)
        self.assertEqual(stalltree.own_hold([hold()], "", 3600)[0], None, "a row with no worktree has no own hold")

    def test_a_slot_subtree_is_a_confirmed_holder_s_descendants(self) -> None:
        tree = stalltree.Tree((proc(10, 0.0), proc(11, 0.0, ppid=10), proc(12, 0.0, ppid=11), proc(20, 0.0)))
        holds = [stalltree.Hold(1, 10, None, None, None, None)]
        self.assertEqual([p.pid for p in tree.procs if stalltree.in_slot(p, tree, holds)], [10, 11, 12])
        loop = stalltree.Tree((proc(1, 0.0, ppid=2), proc(2, 0.0, ppid=1)))
        self.assertFalse(stalltree.in_slot(loop.procs[0], loop, holds), "a ppid cycle ends the walk")


class StatusFlags(unittest.TestCase):
    def test_a_git_status_that_warns_keeps_its_count_and_the_line_says_it_is_short(self) -> None:
        """ludics#2191: wave drive's A STALL goes on reading the line; a `?` would end its watch."""
        with tempfile.TemporaryDirectory(prefix="a state ") as d:
            repo, record = os.path.join(d, "repo"), os.path.join(d, "workers", "w")
            os.makedirs(record)
            git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@localhost"]
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
            for path, text in ((os.path.join(repo, "seen"), ""), (os.path.join(record, "stream.jsonl"), "{}\n"),
                               (os.path.join(record, "exit"), "0\n"), (os.path.join(record, "meta"), f"kind=codex\ncwd={repo}\nresumes=0\n")):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            head = f"STATE={shlex.quote(d)}\nBOX=box\n" + farside.HELPERS
            bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS

            def line() -> str:
                said = subprocess.run([bash, "-s", "--", *words(farside.STATUS_ARGS, name="w")], input=head + farside.STATUS, check=True,
                                      capture_output=True, text=True).stdout.rstrip("\n")
                return re.sub("[0-9]+(s quiet| seconds? ago)", "-", said)  # the two that move by themselves

            whole = line()
            with git_warning_once() as reads:
                self.assertEqual((line(), reads()), (whole + " | git status warned: dirty= is short of what it could not read", 1))
                self.assertEqual(line(), whole)
            for said in (whole, whole + " | git status warned: dirty= is short of what it could not read"):
                tree, read = wavedrive.WORKTREE.search(said), wavedrive.STATUS.match(said)
                assert tree is not None and read is not None
                self.assertEqual((tree.group(2), tree.group(3), read.group(3)), ("1", "main", "0"))
            with open(os.path.join(repo, ".git", "index"), "wb") as f:
                f.write(b"not an index")
            self.assertIn(" dirty=? branch=main | ", line())

    def test_tree_and_slots_add_their_far_sides_before_the_status_line(self) -> None:
        cfg = load_config("/x/fleet-worker.sh", {"FLEET_LOCAL_BOX": "mac", "HOME": "/home/u"})
        cases = {(): "", ("--tree",): farside.STATUS_TREE, ("--slots",): farside.STATUS_SLOTS,
                 ("--tree", "--slots"): farside.STATUS_SLOTS + farside.STATUS_TREE}
        for flags, extra in cases.items():
            with self.subTest(flags=flags), mock.patch.object(workers, "run_on", return_value=Done(0, "")) as run:
                self.assertEqual(workers.cmd_status(cfg, ["far", "w1-42", *flags]), 0)
                script = run.call_args.args[2]
                self.assertTrue(script.endswith(extra + farside.STATUS), flags)
                self.assertEqual(sent(run.call_args.args[3])[0]["name"], "w1-42")
        for bad in (["--tree", "--tree"], ["--json"], ["tree"]):
            with self.subTest(bad=bad), mock.patch.object(workers, "run_on") as run, self.assertRaises(cli.Exit):
                workers.cmd_status(cfg, ["far", "w1-42", *bad])
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Taking back a prepared task before launch."""

import contextlib
import fcntl
import glob
import json
import os
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from ludics.fleetworker import wavelaunch, waveprep, waveunprep
from ludics.fleetworker.boardstore import NO_BOARD_EXIT
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.tests.fake import Answer, FakeTool, When
# Import the module so unittest does not collect MixedWave a second time alongside its subclass.
from ludics.tests import test_fleetworker_wave_launch as launch
from ludics.tests.wave_harness import captured, git
from ludics.tests.wave_harness import setUpModule as setUpModule


class Unprep(launch.MixedWave):
    """wave unprep: a prepared, never-launched CLI task taken back, so it is prepared again under its own id."""

    def setUp(self) -> None:
        super().setUp()
        self.rows: list[dict[str, Any]] = []
        self.records: list[dict[str, Any]] = []
        self.listing_rc = 0
        self.board_rc: int | None = None
        self.forget_calls: list[tuple[str, str, str]] = []
        self.forget_rc: list[int] = []

    def board_run(self, argv: list[str], **_: Any) -> Done:
        """The shim, with ``board set --new-row`` kept as the row the board reads back."""
        self.shim_calls.append(argv[1:])
        rc = self.shim_rc.get(" ".join(argv[1:3]), 0)
        if rc == 0 and argv[1:3] == ["board", "set"] and "--new-row" in argv:
            task = argv[argv.index("--new-row") + 2]
            fields = dict(word.split("=", 1) for word in argv[argv.index("--new-row") + 3:])
            self.rows = [r for r in self.rows if r["task"] != task] + [{"task": task, "fields": fields}]
        return Done(rc, "")

    def board(self, _cfg: Any, _wave: str) -> dict[str, Any] | int:
        return self.board_rc if self.board_rc is not None else ({"tasks": self.rows} if self.rows else NO_BOARD_EXIT)

    def forget(self, _cfg: Any, _wave: str, task: str, worker: str, state: str = "pending",
               *, expected: dict[str, str] | None = None) -> int:
        self.forget_calls.append((task, worker, state))
        if expected is not None and any(r["task"] == task and any(r["fields"].get(key, "") != value for key, value in expected.items())
                                        for r in self.rows):
            return 1
        rc = self.forget_rc.pop(0) if self.forget_rc else 0
        if rc in (0, 4):  # 4: the removal landed and its acknowledgement was lost
            self.rows = [r for r in self.rows if not (r["task"] == task and r["fields"].get("worker") == worker
                                                       and r["fields"].get("state") == state)]
        return rc

    @contextlib.contextmanager
    def world(self, prs: list[dict[str, Any]] | None = None) -> Generator[FakeTool]:
        def listed(_cfg: Any) -> Done:
            return Done(self.listing_rc, json.dumps(self.records))
        with (FakeTool("gh") as gh,
              mock.patch.object(waveprep, "anchor_gate", return_value=0),
              mock.patch.object(waveprep, "listing", side_effect=listed),
              mock.patch.object(waveprep, "board_status", side_effect=self.board),
              mock.patch.object(waveprep, "run", side_effect=self.board_run),
              mock.patch.object(wavelaunch, "run", side_effect=self.launch_run),
              mock.patch.object(wavelaunch, "run_on", side_effect=self.far_run),
              mock.patch.object(waveunprep, "anchor_gate", return_value=0),
              mock.patch.object(waveunprep, "listing", side_effect=listed),
              mock.patch.object(waveunprep, "board_status", side_effect=self.board),
              mock.patch.object(waveunprep, "forget_row", side_effect=self.forget),
              mock.patch.object(waveunprep, "run", side_effect=self.board_run),
              mock.patch.object(waveunprep, "run_on", side_effect=self.far_run)):
            gh.route((When(prefix=("pr", "list")), Answer(stdout=json.dumps(prs or []))),
                     (When(prefix=("api", "graphql"), text=("closedByPullRequestsReferences",)), Answer(stdout="[]")))
            yield gh

    def unprep(self, task: str = "t42") -> tuple[int, str, str]:
        return captured(waveunprep.cmd_unprep, self.cfg, [self.path, task])

    def files(self, task: str = "t42") -> list[str]:
        return [p for p in (os.path.join(self.wavedir, "reserve", n) for n in (f"{task}.json", f"{task}-gpu.json", f"{task}-base.json"))
                if os.path.lexists(p)] + [p for p in (os.path.join(self.wavedir, "briefs", f"brief-{task}.md"),) if os.path.lexists(p)]

    def tombs(self, task: str = "t42") -> list[str]:
        return glob.glob(os.path.join(self.wavedir, "prep", f"{task}.unprepared-*.json"))

    def advance(self) -> str:
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved")
        git("-C", repo, "push", "-q", "origin", "main")
        return git("-C", repo, "rev-parse", "HEAD")

    def test_a_stale_prep_is_taken_back_and_prepared_again_under_its_own_id(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            self.assertEqual(len(self.files()), 4)
            tip = self.advance()
            with open(self.path) as f:
                edited = json.load(f)
            edited["legs"], edited["profiles"]["sol"]["model"] = {}, "gpt-7"  # edited since: the manifest still names what was made
            with open(self.path, "w") as f:
                json.dump(edited, f)
            rc, out, _ = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")
            self.assertEqual(rc, 1, "without the verb the task can only be prepared under a new id")
            self.assertIn("a prep manifest", out)
            self.shim_calls.clear()
            rc, out, err = self.unprep()
            self.assertEqual(rc, 0, out + err)
            self.assertIn("WAVE UNPREP t42: unprepared: ", out)
            self.assertEqual(self.files(), [], "every file prep wrote, the leg's payload the edited wave file no longer names included")
            self.assertEqual(self.rows, [])
            self.assertEqual(self.forget_calls, [("t42", "w1-42", "pending")])
            self.assertEqual(self.far_calls, [], "a remote task's worktree path is read, and nothing is made or removed there")
            [tomb] = self.tombs()
            with open(tomb) as f:
                self.assertEqual(json.load(f)["done"][-2:], ["ready", "unprepare"])
            self.assertEqual([c[:2] for c in self.shim_calls], [["board", "log"]])
            rc, out, _ = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.manifest()["base"], tip, "prepared again at the moved tip, under its own id")
            self.assertEqual(self.unprep()[0], 0, "and it can be taken back again")

    def test_a_callers_git_dir_names_no_other_repository(self) -> None:
        git_dir, repo = os.path.join(self.foreign_repo(), ".git"), os.path.join(self.dir, "repo")
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            git("-C", repo, "push", "-q", "origin", "main:codex/w1-42")
            rc, out, _ = self.dispatched(git_dir, "wave", "unprep", self.path, "t42")
            self.assertEqual(rc, 1, "the wave's own origin has the worker's branch, the caller's has not: " + out)
            self.assertIn("branch codex/w1-42 exists on origin (a worker pushed); nothing removed", out)
            git("-C", repo, "push", "-q", "origin", ":codex/w1-42")
            rc, out, err = self.dispatched(git_dir, "wave", "unprep", self.path, "t42")
            self.assertEqual(rc, 0, out + err)

    def test_guarded_unprep_preserves_a_row_whose_approval_changed(self) -> None:
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far",
                                     "--reassignment-reason", "Needs the far host")
            self.assertEqual(rc, 0, out + err)
            approval = self.manifest()["reassignment"]
            self.rows[0]["fields"]["reassignment_reason"] = "A different approval"
            rc, out, err = captured(waveunprep.cmd_unprep, self.cfg, [self.path, "t42", "--reassignment-approval", json.dumps(approval)])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("the row's removal exited 1", out)
        self.assertEqual(self.rows[0]["fields"]["reassignment_reason"], "A different approval")
        self.assertTrue(self.files())

    def test_a_local_scratch_is_removed_when_empty_and_left_when_not(self) -> None:
        scratch = os.path.join(self.wavedir, "scratch", "t42")
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol")[0], 0)
            self.assertTrue(os.path.isdir(os.path.join(scratch, "runs")))
            self.assertEqual(self.unprep()[0], 0)
            self.assertFalse(os.path.lexists(scratch))
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol")[0], 0)
            with open(os.path.join(scratch, "notes"), "w") as f:
                f.write("kept\n")
            rc, out, _ = self.unprep()
            self.assertEqual(rc, 0, out)
            self.assertIn(f"WAVE UNPREP NOTE t42: {scratch} is left", out)
            self.assertTrue(os.path.exists(os.path.join(scratch, "notes")) and not os.path.lexists(os.path.join(scratch, "runs")))
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol")[0], 0, "prep takes a scratch left as it is")

    def test_a_prep_that_failed_part_way_is_taken_back(self) -> None:
        with self.world():
            self.shim_rc = {"board set": 1}
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 1)
            self.shim_rc = {}
            self.assertEqual(self.manifest()["done"][-1][:6], "brief ")
            rc, out, _ = self.unprep()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.files(), [])
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)

    def test_a_run_twice_and_an_interrupted_run_end_unprepared(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            self.forget_rc = [4]
            rc, out, _ = self.unprep()
            self.assertEqual(rc, 4, out)
            self.assertIn("WAVE UNPREP UNKNOWN t42 at row:", out)
            self.assertIn("a re-run goes on from here", out)
            self.assertEqual(self.manifest()["done"][-1], "unprepare", "the fence: wave launch refuses the task now")
            rc, out, _ = self.start()
            self.assertEqual(rc, 1)
            self.assertIn("its prep did not finish", out)
            brief = os.path.join(self.wavedir, "briefs", "brief-t42.md")
            real_remove = os.remove

            def remove(path: str) -> None:
                if path == brief:
                    raise PermissionError(13, "Permission denied")
                real_remove(path)
            with mock.patch.object(waveunprep.os, "remove", side_effect=remove):
                rc, out, _ = self.unprep()
            self.assertEqual(rc, 1, out)
            self.assertIn("WAVE UNPREP FAILED t42 at files: cannot remove", out)
            self.assertIn("WAVE UNPREP REMOVED t42: ", out)
            self.assertTrue(os.path.exists(brief))
            rc, out, _ = self.unprep()
            self.assertEqual(rc, 0, out)
            self.assertEqual((self.files(), len(self.tombs())), ([], 1))
            self.assertEqual(self.unprep()[1], f"WAVE UNPREP t42: nothing recorded to undo (no prep manifest {self.wavedir}/prep/t42.json)\n")

    def assert_refused(self, why: str, rc: int = 1) -> None:
        before = self.manifest()
        got, out, _ = self.unprep()
        self.assertEqual(got, rc, out)
        self.assertIn(why, out)
        self.assertIn("nothing removed", out)
        self.assertEqual(self.manifest(), before, "no fence")
        self.assertEqual((len(self.files()), self.forget_calls, self.tombs()), (3, [], []))

    def test_unprep_lease_loss_keeps_the_fence_for_the_next_coordinator(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            self.forget_rc = [6]
            self.shim_rc["board log"] = 6
            for step in ("row", "log"):
                with self.subTest(step=step):
                    rc, out, _ = self.unprep()
                    self.assertEqual(rc, 6, out)
                    self.assertIn(f"at {step}:", out)
                    self.assertEqual(self.manifest()["done"][-1], waveunprep.FENCE)
            self.shim_rc.clear()
            self.assertEqual(self.unprep()[0], 0)
            self.assertEqual(len(self.tombs()), 1)

    def test_the_hosts_own_silence_has_its_own_exit_only_for_a_caller_that_asks(self) -> None:
        """A running driver calls the served copy of this verb: one that predates the 7 must still read a 4."""
        def asked(*flags: str) -> int:
            return captured(waveunprep.cmd_unprep, self.cfg, [self.path, "t42", *flags])[0]

        away = ("--host-away", "far")
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            files = self.files()
            self.far_state = Done(UNREACHABLE, "")
            self.assertEqual((asked(), asked(waveunprep.HOST_STATUS_ARG)), (4, waveunprep.HOST_UNREAD))
            self.far_state = Done(0, "unreadable")
            self.assertEqual((asked(*away), asked(waveunprep.HOST_STATUS_ARG, *away)), (4, waveunprep.HOST_UNREAD))
            for self.listing_rc, self.board_rc in ((1, None), (0, 4)):
                self.assertEqual(asked(waveunprep.HOST_STATUS_ARG), 4, "a shared read that fails too is the one answered")
            self.assertEqual((self.files(), self.forget_calls), (files, []))

    def test_an_exit_after_the_host_answered_says_so_to_the_driver_alone(self) -> None:
        """ludics#2032: an exit 4 is a shared read's before the host is asked, or the row removal's after it answered."""
        def asked(*flags: str) -> tuple[int, list[str]]:
            rc, out, _ = captured(waveunprep.cmd_unprep, self.cfg, [self.path, "t42", *flags])
            return rc, out.splitlines()

        read = waveunprep.HOST_READ_LINE + "t42"
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            self.board_rc = 4
            rc, lines = asked(waveunprep.HOST_STATUS_ARG)
            self.assertEqual((rc, read in lines), (4, False), "a shared read failed first")
            self.board_rc = None
            self.forget_rc = [4, 4, 4]
            rc, lines = asked(waveunprep.HOST_STATUS_ARG)
            self.assertEqual((rc, lines.count(read)), (4, 1), lines)
            self.assertNotEqual(lines[-1], read, "a running driver reads the last line")
            rc, lines = asked()
            self.assertEqual((rc, read in lines), (4, False), "not asked for")
            self.far_state = Done(UNREACHABLE, "")
            rc, lines = asked(waveunprep.HOST_STATUS_ARG)
            self.assertEqual((rc, read in lines), (waveunprep.HOST_UNREAD, False))

    def test_a_move_off_an_unreachable_host_never_says_the_host_was_read(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            self.far_state, self.forget_rc = Done(UNREACHABLE, ""), [4]
            rc, out, _ = captured(waveunprep.cmd_unprep, self.cfg,
                                  [self.path, "t42", waveunprep.HOST_STATUS_ARG, "--host-away", "far"])
            self.assertEqual((rc, waveunprep.HOST_READ_LINE in out), (4, False), out)

    def test_host_away_only_relaxes_an_unreachable_remote_read_for_a_move(self) -> None:
        def move(host: str = "far") -> tuple[int, str, str]:
            return captured(waveunprep.cmd_unprep, self.cfg, [self.path, "t42", "--host-away", host])

        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            files = self.files()
            self.far_state = Done(UNREACHABLE, "")
            self.assertEqual(self.unprep()[0], 4)
            self.assertEqual(move("mac")[0], 1)
            self.records = [{"request_id": "wv-t42-far-iterate", "state": "concluded"}]
            self.assertIn("registry holds", move()[1])
            self.records = []
            self.far_state = Done(0, "unreadable")
            self.assertEqual(move()[0], 4)
            self.far_state = Done(0, f"worktree={self.base} dirty=0\n")
            self.assertEqual(move()[0], 5, "clean at the base: launch can reuse it")
            self.far_state = Done(0, f"worktree={self.base} dirty=1\n")
            self.assertEqual(move()[0], 1)
            # A name ssh refused is this host's trouble, no evidence that the far one is away.
            self.far_state = Done(UNREACHABLE, "", unresolved="Could not resolve hostname far: Name or service not known")
            rc, out, _ = move()
            self.assertEqual(rc, 4)
            self.assertIn("nothing removed (ssh: Could not resolve hostname far: ", out)
            self.assertEqual(self.files(), files)
            self.far_state = Done(UNREACHABLE, "")
            self.forget_rc = [4]
            self.assertEqual(move()[0], 4)
            self.assertEqual((self.manifest()["moving_from"], self.rows), ("far", []))
            rc, out, err = move()
            self.assertEqual(rc, 0, out + err)
            self.assertIn("far did not answer; inspect", out)
            self.assertEqual((self.files(), self.far_calls), ([], []))
            with open(self.tombs()[0]) as f:
                self.assertEqual(json.load(f)["launch"]["host"], "far")

    def test_what_may_have_launched_or_is_not_this_preps_refuses_removing_nothing(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            mine = dict(self.rows[0]["fields"])
            os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
            ledger = os.path.join(self.wavedir, "logs", "drive.jsonl")
            with open(ledger, "w") as f:
                f.write(json.dumps({"task": "t42", "worker": "", "session": "", "turn": -1, "status": "launching", "holds": "far"}) + "\n")
            self.assert_refused("the driver's last launch line for the task (launching) holds a slot on far")
            with open(ledger, "a") as f:
                f.write(json.dumps({"task": "t42", "worker": "", "session": "", "turn": -1, "status": "retry"}) + "\n")
            self.records = [{"request_id": "wv-t42-far-iterate", "state": "concluded"}]
            self.assert_refused("the registry holds wv-t42-far-iterate (concluded): a launch reserved it")
            self.records = []
            for fields, word in (({**mine, "state": "launched"}, "state='launched'"), ({**mine, "worker": "w1-99"}, "worker='w1-99'")):
                self.rows = [{"task": "t42", "fields": fields}]
                self.assert_refused(f"the board's row for t42 is {word}" if word.startswith("state") else word)
            self.rows = [{"task": "t42", "fields": mine}]
            self.far_state = Done(0, f"worktree={self.base} dirty=0\n")
            self.assert_refused("exists on far (worktree=")
            self.far_state = Done(UNREACHABLE, "")
            self.assert_refused("WAVE UNPREP UNKNOWN t42: the worktree path", 4)
            self.far_state = Done(0, "worktree=absent\n")
            self.listing_rc = 1
            self.assert_refused("WAVE UNPREP UNKNOWN t42: the anchor's registry could not be read", 4)
            self.listing_rc, self.board_rc = 0, 4
            self.assert_refused("the board of wv could not be read", 4)
            self.board_rc = None
            repo = os.path.join(self.dir, "repo")
            git("-C", repo, "push", "-q", "origin", "main:refs/heads/codex/w1-42")
            self.assert_refused("branch codex/w1-42 exists on origin")
            git("-C", repo, "push", "-q", "origin", ":refs/heads/codex/w1-42")
            brief = os.path.join(self.wavedir, "briefs", "brief-t42.md")
            os.rename(brief, brief + ".kept")
            os.mkdir(brief)
            self.assert_refused("is no regular file")
            os.rmdir(brief)
            os.rename(brief + ".kept", brief)
            manifest = self.manifest()
            with open(os.path.join(self.wavedir, "prep", "t42.json"), "w") as f:
                json.dump({**manifest, "done": [*manifest["done"], "worktree /x on branch b at c"]}, f)
            self.assert_refused("records a step no CLI prep writes ('worktree /x")
            with open(os.path.join(self.wavedir, "prep", "t42.json"), "w") as f:
                json.dump({**manifest, "done": [*manifest["done"], "launched far/w1-42"]}, f)
            self.assert_refused("records a launch")

    def test_a_file_of_the_same_name_another_task_wrote_is_never_removed(self) -> None:
        """A prep that stopped before its leg payload; then task t42-gpu's own payload takes that name."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            other = os.path.join(self.wavedir, "reserve", "t42-gpu.json")
            with open(other, "w") as f:
                json.dump({"request_id": "wv-t42-gpu-far-iterate", "worker": "w1-t42-gpu"}, f)
            before = self.manifest()
            rc, out, _ = self.unprep()
            self.assertEqual(rc, 1, out)
            self.assertIn(f"WAVE UNPREP REFUSED t42: {other} does not name request_id wv-t42-gpu-box-iterate, as this prep's does", out)
            self.assertEqual((self.manifest(), len(self.files()), self.forget_calls), (before, 4, []))
            with open(os.path.join(self.wavedir, "reserve", "t42-base.json"), "w") as f:
                json.dump({"worker": "w1-t42-base"}, f)
            os.remove(other)
            rc, out, _ = self.unprep()
            self.assertEqual(rc, 1, out)
            self.assertIn("t42-base.json does not name worker w1-42", out)

    def test_a_native_task_is_refused_loudly(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t43", "--base", "main", "--profile", "opus")[0], 0)
            rc, out, _ = self.unprep("t43")
        self.assertEqual(rc, 1, out)
        self.assertIn("WAVE UNPREP REFUSED t43: a subagent task: its prep took a worktree, a branch and standing reservations", out)
        self.assertIn("prepare it again under a new task id; nothing removed", out)
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "repo-worktrees", "w1-43")))
        self.assertEqual(self.forget_calls, [])

    def test_the_task_lock_keeps_prep_launch_and_unprep_apart(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            with open(os.path.join(self.wavedir, "prep", "t42.lock"), "a") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                for verb, call in (("UNPREP", self.unprep), ("LAUNCH", self.start)):
                    rc, out, _ = call()
                    self.assertEqual(rc, 1, out)
                    self.assertIn(f"WAVE {verb} REFUSED t42: another wave prep, launch or unprep of the task holds", out)
                rc, out, _ = self.prep("t44", "--issue", "42", "--base", "main", "--profile", "sol")
                self.assertNotIn("holds", out, "another task's lock is its own")
            self.assertEqual((self.forget_calls, len(self.files())), ([], 3))
            self.assertEqual(self.unprep()[0], 0)


if __name__ == "__main__":
    unittest.main()

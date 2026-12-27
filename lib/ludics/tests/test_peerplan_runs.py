"""ludics.peerplan, part 2 of 2: start's refusals, the session a managed run starts in, a run's
verdicts, the critique's gate, ``clean``, ``bg-run.sh stop`` and the fixture's teardown reap, and
``save-plan`` (#1455).

The fixture is peerplan_harness.PeerPlanCase; test_peerplan.py holds part 1, the planner and
critic choice.
"""

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from ludics import cli
from ludics.peerplan import plan
from ludics.tests import peerplan_harness as harness
from ludics.tests.fake import Answer, FakeTool, When, half_made_worktree
from ludics.tests.peerplan_harness import BG_RUN, ENTRY, running


class CleanUnread(unittest.TestCase):
    def test_dangling_runs_never_removes_worktree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ludics-clean.") as tmp:
            os.symlink("missing", os.path.join(tmp, "runs"))
            meta = plan.Meta("o/r#7", tmp, "main", tmp, "m", "high")
            with (
                mock.patch.object(plan, "load_meta", return_value=meta),
                mock.patch.object(plan.proc, "run_tool") as git_call,
                self.assertRaises(cli.Exit) as refused,
            ):
                plan.clean([tmp])
            self.assertEqual(refused.exception.rc, 1)
            git_call.assert_not_called()


class PeerPlanRuns(harness.PeerPlanCase):
    def test_an_unpaired_row_refuses_before_allocation(self) -> None:
        self.paired_board("paired")
        self.assert_start_refused("planner fields require a paired planning mode", "--wave", "w", "--task", "t8")
        self.assertNotIn("planner", self.board_fields()["t8"])

    def test_a_mistyped_task_refuses_before_allocation(self) -> None:
        self.paired_board("paired")
        self.assert_start_refused('no task "t77" on the board of w', "--wave", "w", "--task", "t77")

    def test_a_missing_board_refuses_before_allocation(self) -> None:
        self.paired_board("paired")
        self.assert_start_refused("no board for wave other", "--wave", "other", "--task", "t7")

    def test_an_unreadable_board_fails_before_allocation(self) -> None:
        self.paired_board("paired")
        with open(os.path.join(self.tmp, "fleet", "boards", "w.json"), "w", encoding="utf-8") as f:
            f.write("invalid JSON\n")
        self.assert_start_refused("cannot read the board of w", "--wave", "w", "--task", "t7", status=1)

    def test_a_mismatched_plan_dir_refuses_before_allocation(self) -> None:
        self.paired_board("paired")
        self.fleet("board", "set", "w", "t8", "planning=paired", f"plan_dir={self.dir}-other")
        before = self.board_fields()
        self.assert_start_refused('planner fields require the recorded plan_dir on "t8"', "--wave", "w", "--task", "t8")
        self.assertEqual(self.board_fields(), before)

    def test_a_plan_dir_changed_after_allocation_refuses_before_dispatch(self) -> None:
        self.paired_board("paired")
        run = self.start_on_board("t7", "--model", "fable", "--managed")
        self.fleet("board", "set", "w", "t7", f"plan_dir={self.dir}-other")
        before = self.board_fields()
        subprocess.run([BG_RUN, "start", run, "--", ENTRY, "_run", "plan", self.dir],
                       capture_output=True, text=True, check=False)
        self.assertEqual(self.wait(run), "rc=1")
        with open(os.path.join(run, "log"), encoding="utf-8") as f:
            self.assertIn('planner fields require the recorded plan_dir on "t7"', f.read())
        self.assertEqual(self.board_fields(), before)
        self.assertFalse(os.path.exists(os.path.join(self.claude.dir, "calls.jsonl")))

    def test_a_stdout_only_board_lease_refusal_is_in_the_run_log(self) -> None:
        self.paired_board("paired")
        self.fleet("release")
        run = self.start_on_board("t7", "--model", "fable")
        self.assertEqual(self.wait(run), "rc=1")
        with open(os.path.join(run, "log"), encoding="utf-8") as f:
            self.assertIn("you hold no coordinator lease", f.read())
        self.assertFalse(os.path.exists(os.path.join(self.claude.dir, "calls.jsonl")))

    def test_managed_runs_start_in_the_callers_session(self) -> None:
        self.paired_board("paired+critique")
        run = self.start_on_board("t7", "--model", "gpt-6.2-sol", "--effort", "medium", "--managed")
        self.assertFalse(os.path.exists(os.path.join(self.codex.dir, "calls.jsonl")), "nothing started")
        self.assertNotIn("planner", self.board_fields()["t7"])
        with open(os.path.join(self.dir, "plan-run"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), run)
        # The coordinator's own foreground start, as a managed command session holds it.
        subprocess.run([BG_RUN, "start", run, "--", ENTRY, "_run", "plan", self.dir], check=True)
        self.assertEqual(self.wait(run), "rc=0")
        fields = self.board_fields()["t7"]
        self.assertEqual((fields["planner"], fields["planner_effort"]), ("gpt-6.2-sol", "medium"))
        first = self.codex_calls()[0]
        self.assertIn("gpt-6.2-sol", first.argv)
        self.assertIn("model_reasoning_effort=medium", first.argv)
        done = self.entry("critique", self.dir, "--model", "gpt-6.3-astra", "--plan", self.reconciled(), "--managed")
        self.assertEqual(done.returncode, 0, done.stderr)
        run = done.stdout.strip()
        self.assertEqual(len(self.codex_calls()), 1, "nothing started")
        subprocess.run([BG_RUN, "start", run, "--", ENTRY, "_run", "critique", self.dir], check=True)
        self.assertEqual(self.wait(run), "rc=0")
        second = self.codex_calls()[1]
        self.assertEqual(second.argv[:4], ["exec", "--json", "-m", "gpt-6.3-astra"])
        # The plans are data to the critique, as the issue was to the plan.
        self.assert_critique_brief(second.stdin)

    def test_a_plan_from_elsewhere_is_copied_to_the_record(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        mine = os.path.join(self.tmp, "elsewhere.md")
        with open(mine, "w", encoding="utf-8") as f:
            f.write("from elsewhere\n")
        done = self.entry("critique", self.dir, "--model", "gpt-6.3-astra", "--plan", mine)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        with open(os.path.join(self.dir, "reconciled-plan.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "from elsewhere\n")

    def test_a_failed_critique_launch_can_be_retried(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        mine = os.path.join(self.dir, "claude-plan.md")
        with open(mine, "w", encoding="utf-8") as f:
            f.write("my plan\n")
        # Invalid FLEET_RUNNER_GRACE makes bg-run.sh spawn refuse immediately, root or not,
        # while leaving <dir>/runs intact so settled() reads the finished planning run directly
        # instead of spinning for BG_RUN_START_GRACE.
        with mock.patch.dict(os.environ, {"FLEET_RUNNER_GRACE": "bad"}):
            done = self.entry("critique", self.dir, "--model", "gpt-6.3-astra", "--plan", mine)
        self.assertEqual(done.returncode, 1)
        self.assertIn("bg-run.sh spawn failed", done.stderr)
        done = self.entry("critique", self.dir, "--model", "gpt-6.3-astra", "--plan", mine)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")

    def test_bg_run_stop_ends_codex_too(self) -> None:
        os.environ["FAKE_CODEX_MODE"] = "hang"
        run = self.start()
        pid = self.hung_codex()
        stop = subprocess.run([BG_RUN, "stop", run], capture_output=True, text=True, check=False)
        self.assertEqual(stop.returncode, 0, stop.stderr)
        self.assertTrue(self.wait(run).startswith("STOPPED"))
        for _ in range(100):
            if not running(pid):
                break
            time.sleep(0.1)
        else:
            os.kill(pid, 9)
            self.fail("codex outlived bg-run.sh stop")
        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_teardown_ends_a_run_a_failing_test_left_live(self) -> None:
        """The reap (#1441): a run no start has claimed yet never runs, a run-like directory
        outside the fixture's run parents or behind a symlink is not touched, and what a test that fails before its
        own stop leaves running, the fixture's registered cleanups end before they remove the
        run's directory, whatever stop grace the environment carries."""
        pending = subprocess.run([BG_RUN, "new", os.path.join(self.tmp, "runs")],
                                 capture_output=True, text=True, check=True).stdout.strip()
        outside = os.path.join(self.repo, "examples", "runs", "run-1")
        os.makedirs(outside)
        linked = os.path.join(self.tmp, "elsewhere", "run-1")  # reached through a run and a parent link
        os.makedirs(linked)
        os.symlink(linked, os.path.join(self.tmp, "runs", "run-90"))
        plans = self.dir
        self.dir = os.path.join(self.tmp, "linked", "w-7")
        os.makedirs(self.dir)
        os.symlink(os.path.dirname(linked), os.path.join(self.dir, "runs"))
        self.dir = plans
        self.stop_unfinished_runs()
        late = subprocess.run([BG_RUN, "start", pending, "--", "true"], capture_output=True, text=True, check=False)
        self.assertEqual(late.returncode, 2, late.stderr)
        self.assertFalse(os.path.lexists(os.path.join(pending, "log")))
        self.assertEqual((os.listdir(outside), os.listdir(linked)), ([], []))
        os.environ["FAKE_CODEX_MODE"] = "hang"
        self.start()
        pid = self.hung_codex()
        # The reap runs before setUp's environment patch restores the environment it found.
        os.environ["BG_RUN_STOP_GRACE"] = "bad"
        self.doCleanups()
        for _ in range(100):
            if not running(pid):
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
            self.fail("the hung codex outlived teardown's reap")

    def test_teardown_fails_on_a_run_it_could_not_stop(self) -> None:
        """The reap's refusals are the test's failure, not silence: a run whose wrapper does not
        lead its group, which ``stop`` refuses (exit 2), is reported once every run is tried."""
        run = subprocess.run([BG_RUN, "new", os.path.join(self.tmp, "runs")],
                             capture_output=True, text=True, check=True).stdout.strip()
        # A group of its own led by sh, so the wrapper is a member, not the leader.
        holder = subprocess.Popen(["sh", "-c", 'bash "$0" start "$1" -- sleep 30; :', BG_RUN, run],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(holder.wait)
        self.addCleanup(os.killpg, holder.pid, signal.SIGKILL)
        for _ in range(100):
            if os.path.exists(os.path.join(run, "cpid")):
                break
            time.sleep(0.1)
        with self.assertRaises(AssertionError) as refused:
            self.stop_unfinished_runs()
        self.assertIn(f"{run}: exit 2", str(refused.exception))

    def test_a_failed_start_leaves_nothing_behind(self) -> None:
        real = shutil.which("git")
        assert real is not None
        fake = FakeTool("git")
        # The real git, but for one injected failure.
        fake.route((When(has=("worktree", "add")), Answer(rc=128, stderr="fatal: injected worktree add failure\n")),
                   through=real)
        with fake:
            done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", "fable")
        self.assertEqual(done.returncode, 1)
        self.assertIn("injected worktree add failure", done.stderr)
        self.assertFalse(os.path.exists(self.dir))
        # So the same path takes a fresh start.
        self.assertEqual(self.wait(self.start()), "rc=0")

    def test_the_worktree_is_the_given_checkouts_under_a_foreign_git_dir(self) -> None:
        """ludics#2187: GIT_DIR outranks `git -C`, in start's own git, in the planner's and in clean's."""
        other = os.path.join(self.tmp, "other")
        harness.git("init", "-q", "-b", "main", other)
        harness.git("-C", other, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "another's")
        wt = os.path.join(self.dir, "worktree")

        def listed(repo: str) -> list[str]:
            words = harness.git("-C", repo, "worktree", "list", "--porcelain").split("\n")
            return [w.removeprefix("worktree ") for w in words if w.startswith("worktree ")]

        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(other, ".git")}):
            started = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                                 "--model", "gpt-6.2-sol")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.wait(started.stdout.strip()), "rc=0")
        self.assertEqual((listed(self.repo), listed(other)), ([self.repo, wt], [other]))
        self.assertEqual(harness.git("-C", wt, "rev-parse", "HEAD"), harness.git("-C", self.repo, "rev-parse", "main"))
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(other, ".git")}):
            cleaned = self.entry("clean", self.dir)
        self.assertEqual((cleaned.returncode, listed(self.repo)), (0, [self.repo]), cleaned.stderr)

    def test_a_start_over_another_adds_empty_commondir_goes_on(self) -> None:
        with half_made_worktree(self.repo) as adds:
            self.assertEqual(self.wait(self.start()), "rc=0")
            self.assertEqual(len(adds()), 2)

    def test_clean_refuses_a_live_run_and_passes_a_failed_launch(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        # Runs under <dir>/runs that no marker names, as an interrupted spawn leaves them.
        parent = os.path.join(self.dir, "runs")
        live = subprocess.run([BG_RUN, "spawn", parent, "--", "sleep", "30"], capture_output=True, text=True, check=True)
        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 1)
        self.assertIn("still live", done.stderr)
        subprocess.run([BG_RUN, "stop", live.stdout.strip()], capture_output=True, check=False)
        # A run whose start publishes its pid only after clean's first look: STARTING, then live.
        late = subprocess.run([BG_RUN, "new", parent], capture_output=True, text=True, check=True).stdout.strip()
        starter = subprocess.Popen(
            ["sh", "-c", 'sleep 3; exec "$0" start "$1" -- sleep 30', BG_RUN, late],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            done = self.entry("clean", self.dir)
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn("still live", done.stderr)
        finally:
            # The start and its command, which outlives a killed start.
            os.killpg(starter.pid, signal.SIGKILL)
            starter.wait()
        self.assertTrue(self.wait(late).startswith("DIED"))
        # A run directory no start ever claimed: STARTING past the grace, a launch that failed.
        subprocess.run([BG_RUN, "new", parent], capture_output=True, text=True, check=True)
        os.environ["BG_RUN_START_GRACE"] = "2"
        self.addCleanup(os.environ.pop, "BG_RUN_START_GRACE", None)
        began = time.monotonic()
        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertGreater(time.monotonic() - began, 2)

    def test_start_refuses_without_a_gh_account(self) -> None:
        self.answer_gh(login="not a login")
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", "fable")
        self.assertEqual(done.returncode, 1)
        self.assertIn("gh account", done.stderr)
        self.assertFalse(os.path.exists(self.dir))

    def test_clean_refuses_when_the_run_cannot_be_read(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        os.environ["BG_RUN_POLL"] = "x"  # every wait then exits 2, with no verdict
        self.addCleanup(os.environ.pop, "BG_RUN_POLL", None)
        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot read the run", done.stderr)
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "worktree")))

    def test_start_refuses_a_used_directory(self) -> None:
        os.makedirs(self.dir)
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", "fable")
        self.assertEqual(done.returncode, 1)
        self.assertIn("fresh directory", done.stderr)

    def test_start_refuses_an_unknown_base(self) -> None:
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "nope", "--model", "fable")
        self.assertEqual(done.returncode, 1)
        self.assertIn("is not a commit", done.stderr)
        self.assertFalse(os.path.exists(self.dir))

    def test_start_refuses_an_unreadable_issue(self) -> None:
        self.answer_gh(issue=Answer(rc=1, stderr="HTTP 404\n"))
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", "fable")
        self.assertEqual(done.returncode, 1)
        self.assertIn("HTTP 404", done.stderr)

    def test_a_failed_plan_is_the_runs_verdict_and_the_critic_reads_the_reconciled_plan_alone(self) -> None:
        """PEER_PLAN_UNAVAILABLE still gets a critique: the run has ended, and the brief says so."""
        os.environ["FAKE_CODEX_MODE"] = "fail"
        self.assertEqual(self.wait(self.start()), "rc=5")
        del os.environ["FAKE_CODEX_MODE"]
        self.critique_ok("--model", "gpt-6.3-astra")
        critic = self.codex_calls()[1]
        self.assertIn("## The second plan\n\nUnavailable: the second planner's run gave the implementer no plan (rc=5", critic.stdin)
        self.assertIn("my reconciled plan", critic.stdin)

    def test_a_stopped_planners_partial_file_is_not_given_to_the_critic(self) -> None:
        """The worker got PEER_PLAN_UNAVAILABLE for a stopped run: the critic must not read the file it left."""
        os.environ["FAKE_CODEX_MODE"] = "write-then-hang"
        self.addCleanup(os.environ.pop, "FAKE_CODEX_MODE", None)
        run = self.start()
        self.hung_codex()
        subprocess.run([BG_RUN, "stop", run], capture_output=True, check=False)
        self.assertEqual(self.wait(run), "STOPPED")
        self.assertTrue(os.path.exists(os.path.join(self.dir, "peer-plan.md")), "the stopped planner left a file")
        del os.environ["FAKE_CODEX_MODE"]
        self.critique_ok("--model", "gpt-6.3-astra")
        critic = self.codex_calls()[1]
        self.assertIn("## The second plan\n\nUnavailable: the second planner's run gave the implementer no plan (STOPPED",
                      critic.stdin)
        self.assertNotIn("```markdown\nplan\n```", critic.stdin)

    def test_a_live_planning_run_holds_the_critique_even_once_its_plan_file_exists(self) -> None:
        for mode in ("hang", "write-then-hang"):
            with self.subTest(mode=mode):
                self.dir = os.path.join(self.tmp, f"plans-{mode}", "w-7")
                os.environ["FAKE_CODEX_MODE"] = mode
                self.addCleanup(os.environ.pop, "FAKE_CODEX_MODE", None)
                pidfile = os.path.join(self.codex.dir, "pid")
                if os.path.exists(pidfile):
                    os.remove(pidfile)
                run = self.start()
                self.hung_codex()
                self.assertEqual(os.path.exists(os.path.join(self.dir, "peer-plan.md")), mode == "write-then-hang")
                done = self.entry("critique", self.dir, "--model", "gpt-6.3-astra", "--plan", self.reconciled(), "--managed")
                subprocess.run([BG_RUN, "stop", run], capture_output=True, check=False)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("is still live", done.stderr)
                self.assertFalse(os.path.lexists(os.path.join(self.dir, "critique-brief.md")))

    def test_an_empty_plan_fails_the_run(self) -> None:
        os.environ["FAKE_CODEX_MODE"] = "silent"
        self.assertEqual(self.wait(self.start()), "rc=1")

    def test_a_blank_output_fails_the_run_whichever_cli_wrote_it(self) -> None:
        for tool, model in (("codex", "gpt-6.2-sol"), ("claude", "opus")):
            for kind in ("plan", "critique"):
                with self.subTest(tool=tool, kind=kind):
                    self.dir = os.path.join(self.tmp, f"plans-{tool}-{kind}", "w-7")
                    blank = mock.patch.dict(os.environ, {f"FAKE_{tool.upper()}_MODE": "blank"})
                    if kind == "critique":
                        self.assertEqual(self.wait(self.start()), "rc=0")
                        args = ["critique", self.dir, "--plan", self.reconciled(), "--model", model]
                    else:
                        args = ["start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", model]
                    with blank:
                        done = self.entry(*args)
                        self.assertEqual(done.returncode, 0, done.stderr)
                        run = done.stdout.strip()
                        self.assertEqual(self.wait(run), "rc=1")
                    with open(os.path.join(run, "log"), encoding="utf-8") as f:
                        self.assertIn(f"{tool} exited 0 and left no text in", f.read())

    def test_a_blank_plan_is_refused_before_the_critic_starts(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        done = self.entry("critique", self.dir, "--model", "gpt-6.3-astra", "--plan", self.reconciled(" \n\t\n"))
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("is missing or blank", done.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.dir, "critique-run")))
        self.assertEqual(len(self.codex_calls()), 1, "the planner's call alone")
        self.critique_ok("--model", "gpt-6.3-astra")  # the refusal does not spend the one critique

    def test_an_older_blank_peer_plan_is_no_second_plan(self) -> None:
        """A run that ended rc=0 with a blank plan, before the run itself failed on one."""
        self.assertEqual(self.wait(self.start()), "rc=0")
        with open(os.path.join(self.dir, "peer-plan.md"), "w", encoding="utf-8") as f:
            f.write("\n \n")
        self.critique_ok("--model", "gpt-6.3-astra")
        self.assertIn("## The second plan\n\nUnavailable: the second planner's run gave the implementer no plan (rc=0 with no plan)",
                      self.codex_calls()[1].stdin)


def assistant(*blocks: dict[str, object], mid: str = "msg_1", **extra: object) -> dict[str, object]:
    """One transcript line of an assistant message, in Claude Code's shape: one content block."""
    message: dict[str, object] = {"id": mid, "type": "message", "role": "assistant", "content": list(blocks)}
    return {"type": "assistant", "isSidechain": True, "message": message, **extra}


def text(body: str) -> dict[str, object]:
    return {"type": "text", "text": body}


def handback(report: object, mid: str = "msg_1", name: str = "SubagentHandback") -> list[dict[str, object]]:
    """A native worker's final report in the shape Claude Code wrote on 2026-12-05 (t1475, t1491):
    an assistant line whose one block is a ``SubagentHandback`` tool call carrying the report as
    ``input.message``, the record's ``wireToolInputs`` copy beside it, then the delivery result."""
    call: dict[str, object] = {"type": "tool_use", "id": "toolu_h", "name": name, "input": {"message": report}, "caller": {"type": "direct"}}
    delivered = '{"success":true,"message":"Report delivered to your caller."}'
    return [assistant(call, mid=mid, wireToolInputs={"toolu_h": {"message": report}}),
            user([{"type": "tool_result", "tool_use_id": "toolu_h", "content": [text(delivered)]}])]


def user(content: object) -> dict[str, object]:
    return {"type": "user", "isSidechain": True, "message": {"role": "user", "content": content}}


def tool_result(body: str) -> dict[str, object]:
    return user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": body}])


BRIEF = user("End your turn with the plan:\nPLAN_READY\n<the plan, Markdown>\nEND_PLAN_READY\n")


class SavePlan(unittest.TestCase):
    """``save-plan``: the worker's last PLAN_READY block, from its transcript, to claude-plan.md."""

    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ludics-peerplan."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = os.path.join(self.tmp, "plans", "w-7")
        os.makedirs(self.dir)
        meta = {k: "x" for k in ("issue", "checkout", "base", "worktree", "model", "effort")}
        with open(os.path.join(self.dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f)
        self.record = os.path.join(self.dir, "claude-plan.md")
        self.transcript = os.path.join(self.tmp, "agent-a1.jsonl")

    def save(self, *records: dict[str, object], raw: str = "") -> subprocess.CompletedProcess[str]:
        with open(self.transcript, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in records) + raw)
        return subprocess.run(
            [ENTRY, "save-plan", self.dir, "--from-transcript", self.transcript],
            capture_output=True,
            text=True,
            check=False,
        )

    def saved(self) -> str:
        with open(self.record, encoding="utf-8") as f:
            return f.read()

    def provenance(self) -> str:
        with open(os.path.join(self.dir, "claude-plan.from"), encoding="utf-8") as f:
            return f.read()

    def refused(self, done: subprocess.CompletedProcess[str], why: str) -> None:
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(why, done.stderr)
        self.assertFalse(os.path.lexists(self.record))
        self.assertEqual(sorted(os.listdir(self.dir)), ["meta.json"])

    def test_one_block_is_saved(self) -> None:
        plan = "PLAN_READY\n## Approach\n\nDo it.\n  PLAN_READY quoted, indented\nEND_PLAN_READY"
        done = self.save(BRIEF, assistant({"type": "thinking", "thinking": ""}), assistant(text(plan)))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, f"SAVED {self.record}\n")
        self.assertEqual(self.saved(), "## Approach\n\nDo it.\n  PLAN_READY quoted, indented\n")

    def test_the_output_file_symlink_is_followed(self) -> None:
        link = os.path.join(self.tmp, "a1.output")
        self.save(assistant(text("PLAN_READY\nlinked\nEND_PLAN_READY")))
        os.symlink(self.transcript, link)
        done = subprocess.run([ENTRY, "save-plan", self.dir, "--from-transcript", link], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved(), "linked\n")

    def test_a_block_in_the_hand_back_report_is_saved(self) -> None:
        """#1532: the report's message is read like a text block, with the block after a preamble
        (t1475) or opening it (t1491)."""
        preamble = "t9 startup check passed.\n\nPLAN_READY\n## Approach\n\nDo it.\nEND_PLAN_READY"
        done = self.save(BRIEF, assistant({"type": "thinking", "thinking": ""}), *handback(preamble))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved(), "## Approach\n\nDo it.\n")
        done = self.save(BRIEF, *handback("PLAN_READY\nopening\nEND_PLAN_READY"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved(), "opening\n")
        # A report after a text block with its own block (t1447's shape) is the later word.
        done = self.save(assistant(text("PLAN_READY\ndraft\nEND_PLAN_READY")), *handback("PLAN_READY\nreport\nEND_PLAN_READY", mid="msg_2"))
        self.assertEqual((done.returncode, self.saved()), (0, "report\n"), done.stderr)
        self.assertEqual(json.loads(self.provenance()), {"transcript": self.transcript, "block": 1, "counts_handbacks": True})

    def test_a_hand_back_report_with_no_block_is_refused(self) -> None:
        self.refused(self.save(BRIEF, *handback("Blocked: the issue needs a decision first.")), "no PLAN_READY block")
        # The report is the last word: an earlier text block is not taken over its unterminated one.
        done = self.save(assistant(text("PLAN_READY\nearlier\nEND_PLAN_READY")), *handback("PLAN_READY\ncut off", mid="msg_2"))
        self.refused(done, "unterminated")

    def test_the_last_message_with_a_block_wins(self) -> None:
        done = self.save(
            assistant(text("PLAN_READY\nfirst\nEND_PLAN_READY"), mid="msg_1"),
            user("PEER_PLAN /p/peer-plan.md"),
            assistant(text("PLAN_READY\nsecond\nEND_PLAN_READY\n\nPLAN_READY\nthird\nEND_PLAN_READY"), mid="msg_2"),
            assistant(text("Reconciled; posting the comment."), mid="msg_3"),
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved(), "third\n")

    def test_a_save_replaces_an_earlier_one(self) -> None:
        with open(self.record, "w", encoding="utf-8") as f:
            f.write("old\n")
        self.assertEqual(self.save(assistant(text("PLAN_READY\nnew\nEND_PLAN_READY"))).returncode, 0)
        self.assertEqual(self.saved(), "new\n")
        self.assertEqual(sorted(os.listdir(self.dir)), ["claude-plan.from", "claude-plan.md", "meta.json"])

    def test_no_block_is_refused(self) -> None:
        done = self.save(BRIEF, assistant(text("I have a question first.")))
        self.refused(done, "no PLAN_READY block")
        # The brief quotes the markers, but only assistant records are scanned for an unread one.
        self.assertTrue(done.stderr.endswith(": no PLAN_READY block in the worker's messages\n"), done.stderr)

    def test_a_refusal_names_where_an_unread_marker_sits(self) -> None:
        """#1644: with no allowlisted shape holding a marker, the refusal names the last assistant
        line's shapes that do, as a format change would leave them (here the report moved from
        ``input.message`` to ``input.report``), and still saves nothing from them."""
        moved = "PLAN_READY\nmoved\nEND_PLAN_READY"
        call: dict[str, object] = {"type": "tool_use", "id": "toolu_h", "name": "SubagentHandback", "input": {"report": moved}}
        done = self.save(BRIEF, assistant({"type": "thinking", "thinking": moved}), assistant(text("Handing back.")),
                         assistant(call, wireToolInputs={"toolu_h": {"report": moved}}), tool_result(moved))
        self.refused(done, "no PLAN_READY block in the worker's messages; a marker line sits in a shape this reader"
                           " does not read, on line 4: assistant record, tool_use item \"SubagentHandback\", field"
                           " input.report; assistant record, field wireToolInputs.toolu_h.report\n")

    def test_a_refusal_names_why_and_where_a_marker_sits_unread(self) -> None:
        """#1644: the shape named says why the reader skipped it, and never echoes what it holds;
        one subtest per shape, so each fails on its own without the scan."""
        moved = "PLAN_READY\nmoved\nEND_PLAN_READY"
        wire: dict[str, object] = {"wireToolInputs": {"toolu_h": {"report": moved}}}
        cases: list[tuple[str, list[dict[str, object]], str]] = [
            ("an API error", [assistant(text(moved), isApiErrorMessage=True), assistant(text("no marker"), mid="msg_2")],
             "on line 1: assistant API-error record, text item, field text\n"),
            ("another role", [{"type": "assistant", "message": {"role": "user", "content": [text(moved)]}}],
             'on line 1: assistant record with message.role "user", text item, field text\n'),
            ("no role", [{"type": "assistant", "message": {"content": [text(moved)]}}],
             "on line 1: assistant record with no message.role, text item, field text\n"),
            ("an empty message", [{"type": "assistant", "message": {}, **wire}],
             "on line 1: assistant record with no message.role, field wireToolInputs.toolu_h.report\n"),
            ("no message", [{"type": "assistant", **wire}],
             "on line 1: assistant record with no message.role, field wireToolInputs.toolu_h.report\n"),
            ("a string message", [{"type": "assistant", "message": moved}],
             "on line 1: assistant record with no message.role, field message\n"),
            # Metadata is named by shape: a structured item type or role never prints the plan it holds.
            ("structured metadata", [{"type": "assistant", "message": {"role": {"r": moved}, "content": [
                {"type": {"t": moved}, "body": moved}, {"type": "tool_use", "name": "x" * 50, "input": {"a-b": moved}}]}}],
             "on line 1: assistant record with message.role (object), field message.role.r;"
             " assistant record with message.role (object), (object) item, field type.t;"
             " assistant record with message.role (object), (object) item, field body;"
             f' assistant record with message.role (object), tool_use item "{"x" * 40}...", field input."a-b"\n'),
            # A key holding a marker is named as a key of its field, and never echoed.
            ("a marker key", [assistant({"type": "tool_use", "id": "t", "name": "TaskUpdate", "input": {"metadata": {
                "PLAN_READY": True, "PLAN_READY\nmoved": {"x": moved}}}})],
             'on line 1: assistant record, tool_use item "TaskUpdate", a key of field input.metadata;'
             ' assistant record, tool_use item "TaskUpdate", field input.metadata.(a marker key).x\n'),
            ("a marker key of the record", [{"PLAN_READY\nmoved": 1, **assistant(text("no marker"))}],
             "on line 1: assistant record, a key of the record\n"),
        ]
        for name, records, why in cases:
            with self.subTest(name):
                done = self.save(*records)
                self.refused(done, why)
                self.assertNotIn("moved", done.stderr)

    def test_an_unterminated_block_is_refused(self) -> None:
        done = self.save(
            assistant(text("PLAN_READY\nearlier\nEND_PLAN_READY"), mid="msg_1"),
            assistant(text("PLAN_READY\n## Approach\ncut off here"), mid="msg_2"),
        )
        self.refused(done, "unterminated")

    def test_a_malformed_last_block_is_refused(self) -> None:
        self.refused(self.save(assistant(text("PLAN_READY\na\nPLAN_READY\nb\nEND_PLAN_READY"))), "opens again")
        self.refused(self.save(assistant(text("done\nEND_PLAN_READY"))), "no PLAN_READY before it")
        self.refused(self.save(assistant(text("PLAN_READY\n\n  \nEND_PLAN_READY"))), "is empty")

    def test_blocks_outside_the_workers_text_are_not_taken(self) -> None:
        quoted = "PLAN_READY\nquoted\nEND_PLAN_READY"
        others: list[dict[str, object]] = [
            BRIEF,
            tool_result(quoted),
            user([{"type": "tool_result", "tool_use_id": "t", "content": [text(quoted)]}]),
            {"type": "api-request-blob", "message": {"role": "user", "content": [text(quoted)]}},
            {"type": "attachment", "attachment": {"type": "environment"}, "rendered": quoted},
            assistant({"type": "thinking", "thinking": quoted}),
            assistant({"type": "tool_use", "id": "t", "name": "Write", "input": {"content": quoted}}),
            *handback(quoted, name="SendMessage"),
            *handback({"text": quoted}),
            assistant({"type": "tool_use", "id": "t", "name": "SubagentHandback", "input": {"summary": quoted}}),
            assistant({"type": "tool_use", "id": "t", "name": "SubagentHandback", "input": quoted}),
            assistant({"type": "tool_use", "id": "t", "name": "SubagentHandback", "input": {"message": "no block"}},
                      wireToolInputs={"t": {"message": quoted}}),
            assistant(text(quoted), isApiErrorMessage=True),
            {"type": "assistant", "message": {"role": "assistant", "content": quoted}},
        ]
        # The refusal names the last assistant line's unread shape; the user records after it are not scanned.
        self.refused(self.save(*others), "no PLAN_READY block in the worker's messages; a marker line sits in a shape"
                                         " this reader does not read, on line 16: assistant record, field message.content\n")
        done = self.save(assistant(text("PLAN_READY\nmine\nEND_PLAN_READY")), *others)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved(), "mine\n")

    def test_a_file_that_is_not_a_transcript_is_refused(self) -> None:
        self.refused(self.save(raw="PLAN_READY\nplain text\nEND_PLAN_READY\n"), "line 1 is not JSON")
        block = assistant(text("PLAN_READY\nmine\nEND_PLAN_READY"))
        self.refused(self.save(block, raw='{"type": "assistant", "mess'), "line 2 is not JSON")
        self.refused(self.save(block, raw="[1]\n"), "line 2 is not a JSON object")

    def test_refusals_of_the_directory_and_the_file(self) -> None:
        missing = subprocess.run(
            [ENTRY, "save-plan", self.dir, "--from-transcript", os.path.join(self.tmp, "nope")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.refused(missing, "cannot read the transcript")
        block = assistant(text("PLAN_READY\nmine\nEND_PLAN_READY"))
        with open(self.transcript, "wb") as f:
            f.write(b"\xff\n")
        bad = subprocess.run([ENTRY, "save-plan", self.dir, "--from-transcript", self.transcript], capture_output=True, text=True, check=False)
        self.refused(bad, "cannot read the transcript")
        open(os.path.join(self.dir, "critique-brief.md"), "w", encoding="utf-8").close()
        done = self.save(block)
        self.assertEqual(done.returncode, 1)
        self.assertIn("already has a critique", done.stderr)
        self.assertFalse(os.path.lexists(self.record))
        os.remove(os.path.join(self.dir, "meta.json"))
        self.assertIn("is not a plan directory", self.save(block).stderr)

    def test_the_reconciled_plan_has_its_own_record_from_a_later_block(self) -> None:
        """``--reconciled``: the worker's next PLAN_READY block, once resumed with the peer plan, and
        never the first plan's block again."""
        def reconciled(path: str | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.run([ENTRY, "save-plan", self.dir, "--from-transcript", path or self.transcript, "--reconciled"],
                                  capture_output=True, text=True, check=False)
        first = assistant(text("PLAN_READY\nfirst\nEND_PLAN_READY"), mid="msg_1")
        self.save(first)
        os.remove(self.record)
        os.remove(os.path.join(self.dir, "claude-plan.from"))
        self.refused(reconciled(), "save the worker's first PLAN_READY block before its reconciled one")
        self.assertEqual(self.save(first).returncode, 0)
        done = reconciled()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("has not handed back its reconciled plan yet", done.stderr)
        target = os.path.join(self.dir, "reconciled-plan.md")
        self.assertFalse(os.path.lexists(target))
        # The worker resumed and handed back its reconciled plan: the same transcript, grown.
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(json.dumps(user("PEER_PLAN /p/peer-plan.md")) + "\n")
            f.write(json.dumps(assistant(text("PLAN_READY\nreconciled\nEND_PLAN_READY"), mid="msg_2")) + "\n")
        other = os.path.join(self.tmp, "other.jsonl")
        shutil.copyfile(self.transcript, other)
        self.assertIn("is not the transcript the first plan came from", reconciled(other).stderr)
        done = reconciled()
        self.assertEqual((done.returncode, done.stdout), (0, f"SAVED {target}\n"), done.stderr)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "reconciled\n")
        self.assertEqual(self.saved(), "first\n", "the first plan's record stays as it was")
        open(os.path.join(self.dir, "critique-brief.md"), "w", encoding="utf-8").close()
        self.assertIn("already has a critique", reconciled().stderr)

    def reconciled(self, *source: str) -> subprocess.CompletedProcess[str]:
        args = list(source) or ["--from-transcript", self.transcript]
        return subprocess.run([ENTRY, "save-plan", self.dir, *args, "--reconciled"], capture_output=True, text=True, check=False)

    def append(self, *records: dict[str, object]) -> None:
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in records))

    def not_yet(self, done: subprocess.CompletedProcess[str], why: str = "has not handed back its reconciled plan yet") -> None:
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(why, done.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.dir, "reconciled-plan.md")))

    def reconciled_plan(self) -> str:
        with open(os.path.join(self.dir, "reconciled-plan.md"), encoding="utf-8") as f:
            return f.read()

    def test_the_reconciled_plan_comes_from_a_later_hand_back_report(self) -> None:
        """Both plans in hand-back reports, as a native worker sends them: the first report's block
        is never taken as the reconciled plan."""
        self.assertEqual(self.save(*handback("Startup passed.\nPLAN_READY\nfirst\nEND_PLAN_READY")).returncode, 0)
        self.not_yet(self.reconciled())
        self.append(user("PEER_PLAN /p/peer-plan.md"), *handback("PLAN_READY\nreconciled\nEND_PLAN_READY", mid="msg_2"))
        done = self.reconciled()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.reconciled_plan(), "reconciled\n")

    def test_a_reconciled_plan_answers_a_peer_plan_resume(self) -> None:
        """Block order is not the boundary: t1447's first turn carries the first plan twice, as text
        and again in its report, and the report can land after the first plan was saved."""
        plan = "PLAN_READY\nfirst\nEND_PLAN_READY"
        self.assertEqual(self.save(assistant(text(plan), mid="msg_1")).returncode, 0)
        self.append(*handback(plan, mid="msg_1"))
        self.not_yet(self.reconciled())
        # Not resumes: a mention past the first line's first word, a later line (a resend request
        # quoting the command, in the envelope), a later list item, tool results quoting one.
        envelope = "The coordinator sent a message while you were working:\n"
        self.append(user("continue; PEER_PLAN comes later"),
                    user(envelope + "Please resend the first report. The next command will be:\nPEER_PLAN /p/peer-plan.md"),
                    user([text("A note."), text("PEER_PLAN /p/peer-plan.md")]),
                    tool_result("PEER_PLAN /p/peer-plan.md"),
                    user([{"type": "tool_result", "tool_use_id": "t", "content": [text("PEER_PLAN /p/peer-plan.md")]}]),
                    *handback(plan, mid="msg_2"))
        self.not_yet(self.reconciled())
        # Claude Code's shape of a coordinator message to a worker (isMeta, its own first line).
        resume = user(envelope + "\n  PEER_PLAN_UNAVAILABLE rc=1\nthe log tail")
        resume.update({"isMeta": True, "origin": {"kind": "coordinator"}})
        self.append(resume, *handback("PLAN_READY\nreconciled\nEND_PLAN_READY", mid="msg_3"))
        done = self.reconciled()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.reconciled_plan(), "reconciled\n")

    def test_a_first_plan_saved_before_hand_backs_were_read(self) -> None:
        """A claude-plan.from with no counts_handbacks mark was written by the reader before #1532,
        whose "block" indexes plain text blocks alone."""
        plan = "PLAN_READY\nfirst\nEND_PLAN_READY"
        startup = handback("Startup passed.", mid="msg_0")
        def legacy(*records: dict[str, object], block: int = 0) -> None:
            with open(self.transcript, "w", encoding="utf-8") as f:
                f.write("".join(json.dumps(r) + "\n" for r in records))
            with open(self.record, "w", encoding="utf-8") as f:
                f.write("first\n")
            with open(os.path.join(self.dir, "claude-plan.from"), "w", encoding="utf-8") as f:
                json.dump({"transcript": self.transcript, "block": block}, f)
        # t1447's first turn: the report's copy of the first plan is not a reconciled plan.
        legacy(*startup, assistant(text(plan), mid="msg_1"), *handback(plan, mid="msg_1"))
        self.not_yet(self.reconciled())
        # After the resume (a list-content message), the reconciled plan as text, then its report.
        recon = "PLAN_READY\nreconciled\nEND_PLAN_READY"
        self.append(user([text("PEER_PLAN /p/peer-plan.md")]), assistant(text(recon), mid="msg_2"), *handback(recon, mid="msg_2"))
        done = self.reconciled()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.reconciled_plan(), "reconciled\n")
        os.remove(os.path.join(self.dir, "reconciled-plan.md"))
        # Block 1 counts text blocks only: this transcript has one, whatever its reports.
        legacy(*startup, assistant(text(plan), mid="msg_1"), *handback(plan, mid="msg_1"), block=1)
        self.not_yet(self.reconciled(), "does not hold the first plan's block (1)")
        # The --from-file fallback refuses a copy of the first plan and saves a changed one.
        message = os.path.join(self.tmp, "report.md")
        with open(message, "w", encoding="utf-8") as f:
            f.write("Startup passed.\n" + plan + "\n")
        self.not_yet(self.reconciled("--from-file", message), "matches the first plan's file or content")
        with open(message, "w", encoding="utf-8") as f:
            f.write(recon + "\n")
        done = self.reconciled("--from-file", message)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.reconciled_plan(), "reconciled\n")

    def test_the_file_fallback_compares_line_endings_aside(self) -> None:
        """A report's CRLF block is saved with its CRs; a file copy of the same report, with the
        other line endings, is still the first plan, a blank line at either edge included."""
        message = os.path.join(self.tmp, "report.md")
        def copy(body: str) -> subprocess.CompletedProcess[str]:
            with open(message, "w", encoding="utf-8", newline="") as f:
                f.write(body)
            return self.reconciled("--from-file", message)
        for first in ("first", "\nfirst", "first\n"):
            report = f"PLAN_READY\n{first}\nEND_PLAN_READY\n"
            for saved_eol, copy_eol in (("\r\n", "\n"), ("\n", "\r\n"), ("\r\n", "\r\n")):
                with self.subTest(first=first, saved=saved_eol, copy=copy_eol):
                    for name in ("claude-plan.md", "claude-plan.from", "reconciled-plan.md"):
                        if os.path.lexists(os.path.join(self.dir, name)):
                            os.remove(os.path.join(self.dir, name))
                    done = self.save(*handback("Startup passed.\n" + report.replace("\n", saved_eol)))
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.not_yet(copy(report.replace("\n", copy_eol)), "matches the first plan's file or content")
        with open(self.record, "rb") as f:
            self.assertEqual(f.read(), b"first\r\n\r\n", "a CRLF report is saved as it came")
        done = copy("PLAN_READY\r\nreconciled\r\nEND_PLAN_READY\r\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(os.path.join(self.dir, "reconciled-plan.md"), "rb") as f:
            self.assertEqual(f.read(), b"reconciled\r\n")

    def test_save_plan_from_plain_message_file_and_reconciled(self) -> None:
        msg1 = os.path.join(self.tmp, "msg1.md")
        with open(msg1, "w", encoding="utf-8") as f:
            f.write("Intro prose\nPLAN_READY\n# First plan\nEND_PLAN_READY\n")
        done = subprocess.run([ENTRY, "save-plan", self.dir, "--from-file", msg1], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved(), "# First plan\n")
        # Replaying the first file or identical content as --reconciled is refused.
        replay_file = subprocess.run([ENTRY, "save-plan", self.dir, "--from-file", msg1, "--reconciled"],
                                     capture_output=True, text=True, check=False)
        self.assertEqual(replay_file.returncode, 1)
        self.assertIn("has not handed back its reconciled plan yet", replay_file.stderr)
        dup = os.path.join(self.tmp, "dup.md")
        shutil.copyfile(msg1, dup)
        replay_content = subprocess.run([ENTRY, "save-plan", self.dir, "--from-file", dup, "--reconciled"],
                                        capture_output=True, text=True, check=False)
        self.assertEqual(replay_content.returncode, 1)
        self.assertIn("has not handed back its reconciled plan yet", replay_content.stderr)
        msg2 = os.path.join(self.tmp, "msg2.md")
        with open(msg2, "w", encoding="utf-8") as f:
            f.write("PLAN_READY\n# Reconciled plan\nEND_PLAN_READY\n")
        done2 = subprocess.run([ENTRY, "save-plan", self.dir, "--from-file", msg2, "--reconciled"], capture_output=True, text=True, check=False)
        self.assertEqual(done2.returncode, 0, done2.stderr)
        with open(os.path.join(self.dir, "reconciled-plan.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "# Reconciled plan\n")
        both = subprocess.run([ENTRY, "save-plan", self.dir, "--from-file", msg1, "--from-transcript", self.transcript],
                              capture_output=True, text=True, check=False)
        self.assertEqual(both.returncode, 2)

    def test_usage(self) -> None:
        self.assertEqual(subprocess.run([ENTRY, "save-plan", self.dir], capture_output=True, check=False).returncode, 2)
        done = subprocess.run([ENTRY, "save-plan", self.dir, "--plan", "x"], capture_output=True, check=False)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()

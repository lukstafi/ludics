"""Coordinator preflight and task preparation."""

import contextlib
import dataclasses
import io
import json
import os
import re
import shlex
import shutil
import textwrap
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from ludics.fleetworker import preflight, takeover, wavedrive, waveprep
from ludics.fleetworker.boardstore import NO_BOARD_EXIT
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.tests.fake import Answer, FakeTool, When, half_made_worktree
from ludics.tests.wave_harness import SCRIPT, WaveDirCase, captured, git, placed, placed_in, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule


class CoordinatorPreflight(WaveDirCase):
    ok = Answer(stdout='{"type":"result","is_error":false,"result":"ok"}')

    def probe(self, *args: str, box: str = "mac") -> tuple[int, str, str]:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "mac", "FLEET_PROBE_TIMEOUT": "1"})
        return captured(preflight.cmd_preflight, cfg, [box, "--planner", self.path, *args])

    def test_wave_planner_critic_and_reviewer_each_get_a_headless_turn(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, review={"kind": "claude", "model": "opus"},
            planning={"planner": {"model": "fable"}, "critic": {"model": "gpt-6.3-astra"}},
        )))
        with FakeTool("claude") as claude, FakeTool("codex") as codex:
            claude.route(
                (When(prefix=("-p", "--model", "fable"), has=("high", "json")), self.ok),
                (When(prefix=("-p", "--model", "opus"), has=("high", "json")), self.ok),
            )
            codex.route((When(has=("gpt-6.3-astra", "read-only", "--ephemeral", "model_reasoning_effort=high")),
                         Answer(file_flag="-o", file_text="ok\n")))
            rc, out, err = self.probe("--mode", "paired+critique")
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out.splitlines(), ["PREFLIGHT OK mac planner (claude fable)",
                                                "PREFLIGHT OK mac critic (codex gpt-6.3-astra)",
                                                "PREFLIGHT OK mac reviewer (claude opus)"])
            calls = claude.calls()
            for call_argv in calls:
                self.assertIn("--strict-mcp-config", call_argv)
                self.assertNotIn("--mcp-config", call_argv)
            self.assertEqual(
                calls,
                [
                    ["-p", "--model", "fable", "--effort", "high", "--output-format", "json",
                     "--no-session-persistence", "--strict-mcp-config",
                     "--settings", '{"disableAllHooks":true}', "--tools", ""],
                    ["-p", "--model", "opus", "--effort", "high", "--output-format", "json",
                     "--no-session-persistence", "--strict-mcp-config",
                     "--settings", '{"disableAllHooks":true}', "--tools", ""],
                ],
            )
            self.assertEqual(len(codex.calls()), 1, "the critic gets its own probe")
            # paired alone has no critique, so no critic probe.
            self.assertEqual(self.probe("--mode", "paired")[1].splitlines(),
                             ["PREFLIGHT OK mac planner (claude fable)", "PREFLIGHT OK mac reviewer (claude opus)"])
            self.assertEqual(len(codex.calls()), 1)

    def test_wave_planning_and_cross_family_review_probe_without_model_overrides(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, transport="subagent", kind="gemini", vars={"MAIN": "main"},
            review={"by_kind": {
                "codex": {"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"},
                "gemini": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"},
            }},
            planning={"by_kind": {
                "codex": {"planner": {"model": "gemini-4-neon-high"}, "critic": {"model": "gpt-6.3-astra", "effort": "high"}},
                "gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"}, "critic": {"model": "gemini-4-neon-high"}},
            }},
        )))
        agy_ok = Answer(stdout=json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}) + "\n")
        with FakeTool("claude") as claude, FakeTool("codex") as codex, FakeTool("agy") as agy:
            agy.route((When(has=("gemini-4-neon-high",)), agy_ok))
            codex.route(
                (When(has=("gpt-6.2-sol", "read-only", "model_reasoning_effort=high")), Answer(file_flag="-o", file_text="ok\n")),
                (When(has=("gpt-6.3-astra", "read-only", "model_reasoning_effort=high")), Answer(file_flag="-o", file_text="ok\n")),
            )
            rc, out, err = self.probe("--mode", "paired+critique")
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(claude.calls(), [], "no Claude probe runs in a no-Claude wave")
            self.assertEqual(out.splitlines(), [
                "PREFLIGHT OK mac planner (codex) (agy gemini-4-neon-high)",
                "PREFLIGHT OK mac planner (gemini) (codex gpt-6.2-sol)",
                "PREFLIGHT OK mac critic (codex) (codex gpt-6.3-astra)",
                "PREFLIGHT OK mac critic (gemini) (agy gemini-4-neon-high)",
                "PREFLIGHT OK mac reviewer (codex) (agy gemini-4-neon-high)",
                "PREFLIGHT OK mac reviewer (gemini) (codex gpt-6.3-astra)",
            ])

    def test_missing_role_refuses_before_any_headless_turn(self) -> None:
        cases: tuple[tuple[str, dict[str, Any], str], ...] = (
            ("paired", {}, "planner"),
            ("paired", {"planning": {"critic": {"model": "opus"}}}, "planner"),
            ("paired+critique", {"planning": {"planner": {"model": "opus"}}}, "critic"),
            ("paired", {"planning": {"by_kind": {"codex": {"planner": {"model": "opus"}}}}}, "planner (claude)"),
            ("paired+critique", {"planning": {"planner": {"model": "opus"},
                                              "by_kind": {"codex": {"critic": {"model": "opus"}}}}}, "critic (claude)"),
        )
        for mode, settings, missing in cases:
            with self.subTest(mode=mode, settings=settings), mock.patch.object(preflight, "probe_coordinator_turn", return_value="") as probe:
                self.write("wave.json", json.dumps(wave_data(self.dir, review={"kind": "claude", "model": "opus"}, **settings)))
                rc, out, err = self.probe("--mode", mode)
                self.assertEqual((rc, out), (2, ""), err)
                self.assertIn(f"missing {missing} model", err)
                self.assertIn("fleet-worker.sh wave defaults --project <core>", err)
                probe.assert_not_called()

    def test_an_unused_critic_override_does_not_require_a_planner_for_its_kind(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, planning={"by_kind": {"claude": {"planner": {"model": "opus"}},
                                            "codex": {"critic": {"model": "fable"}}}},
        )))
        with FakeTool("claude") as claude:
            claude.route((When(prefix=("-p", "--model", "opus")), self.ok))
            self.assertEqual(self.probe("--mode", "paired"), (0, "PREFLIGHT OK mac planner (claude) (claude opus)\n", ""))

    def test_partial_planning_by_kind_still_probes_wave_planner_for_uncovered_worker_kind(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, transport="subagent", kind="gemini",
            profiles={"sol": {"transport": "cli", "kind": "codex"}},
            planning={"planner": {"model": "fable"},
                      "by_kind": {"gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"}}}},
        )))
        with FakeTool("claude") as claude, FakeTool("codex") as codex:
            claude.route((When(prefix=("-p", "--model", "fable"), has=("high",)), self.ok))
            codex.route((When(has=("gpt-6.2-sol", "read-only", "model_reasoning_effort=high")),
                         Answer(file_flag="-o", file_text="ok\n")))
            rc, out, err = self.probe("--mode", "paired")
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out.splitlines(), [
                "PREFLIGHT OK mac planner (codex) (claude fable)",
                "PREFLIGHT OK mac planner (gemini) (codex gpt-6.2-sol)",
            ])

    def test_a_named_critic_is_the_one_probed(self) -> None:
        with FakeTool("claude") as claude, FakeTool("codex") as codex:
            claude.route((When(prefix=("-p", "--model", "fable")), self.ok),
                         (When(prefix=("-p", "--model", "opus"), has=("medium",)), self.ok))
            rc, out, err = self.probe("--mode", "paired+critique", "--model", "fable", "--critic-model", "opus", "--critic-effort", "medium")
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out.splitlines(), ["PREFLIGHT OK mac planner (claude fable)", "PREFLIGHT OK mac critic (claude opus)"])
            self.assertEqual(codex.calls(), [], "a named critic replaces the default's probe")
            rc, _, err = self.probe("--mode", "paired", "--critic-model", "opus")
            self.assertEqual(rc, 2)
            self.assertIn("require --mode paired+critique", err)

    def test_single_dash_option_values_refuse_before_any_probe(self) -> None:
        cases = (
            ("--model", "claude-custom", "--effort", "-low"),
            ("--model", "gpt-custom", "--effort", "-low"),
            ("--model", "gemini-custom", "--effort", "-low"),
            ("--model", "-x"),
        )
        for args in cases:
            with self.subTest(args=args), FakeTool("claude") as claude, FakeTool("codex") as codex, FakeTool("agy") as agy:
                rc, out, err = self.probe("--mode", "paired", *args)
                self.assertEqual((rc, out, claude.calls(), codex.calls(), agy.calls()), (2, "", [], [], []), err)
                self.assertIn(f"preflight --planner: {args[-2]} must match", err)

    def test_claude_probe_builder_still_refuses_invalid_model(self) -> None:
        with FakeTool("claude") as claude:
            why = preflight.probe_coordinator_turn("claude", "-bad", "", 1)
            self.assertIn("model must be a non-empty model name", why)
            self.assertEqual(claude.calls(), [])

    def test_expired_claude_login_refuses_with_both_repairs(self) -> None:
        with FakeTool("claude") as claude:
            failures = [
                Answer(1, '{"type":"result","terminal_reason":"api_error","is_error":true,'
                          '"result":"This login reached its time limit and cannot be renewed. private diagnostic"}'),
                Answer(0, '{"is_error":true,"errors":["authentication_error"]}'),
                Answer(1, "Not logged in · Please run /login"),
                Answer(1, stderr="API Error: 401 Unauthorized"),
            ]
            for failure in failures:
                with self.subTest(failure=failure):
                    claude.script(failure)
                    rc, out, err = self.probe("--mode", "paired", "--model", "claude-custom", "--effort", "low")
                    self.assertEqual((rc, out), (1, ""))
                    self.assertIn("PREFLIGHT REFUSED mac planner (claude claude-custom)", err)
                    self.assertIn("claude auth login", err)
                    self.assertIn("claude setup-token", err)
                    self.assertIn("unset it to use a stored login", err)
                    self.assertNotIn("private diagnostic", err)
                    argv, = claude.calls()
                    self.assertIn("low", argv)

    def test_timeout_refuses_without_suggesting_an_auth_repair(self) -> None:
        with FakeTool("claude") as claude:
            with open(os.path.join(claude.dir, "claude"), "w") as f:
                f.write("#!/bin/sh\nsleep 4\n")
            rc, out, err = self.probe("--mode", "paired", "--model", "fable")
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("claude headless probe timed out after 1s", err)
            self.assertNotIn("claude auth login", err)

    def test_success_text_and_unrelated_failure_fields_are_outside_auth_check(self) -> None:
        with FakeTool("claude") as claude:
            claude.script(Answer(stdout='{"is_error":false,"result":"not logged in"}'),
                          Answer(1, '{"is_error":true,"result":"service down","session_id":"invalid api key"}'))
            self.assertEqual(self.probe("--mode", "paired", "--model", "fable")[0], 0)
            rc, _, err = self.probe("--mode", "paired", "--model", "fable")
            self.assertEqual(rc, 1)
            self.assertIn("no successful headless result", err)
            self.assertNotIn("claude auth login", err)

    def test_no_roles_no_cli_and_no_remote_probe(self) -> None:
        with FakeTool("claude") as claude:
            self.assertEqual(self.probe(), (0, "", ""))
            self.assertEqual(self.probe("--mode", "paired", box="other")[0], 2)
            self.assertEqual(claude.calls(), [])
        with mock.patch.dict(os.environ, {"PATH": self.dir}):
            self.assertEqual(self.probe("--mode", "paired", "--model", "fable"), (0, "PREFLIGHT SKIP mac planner (claude fable):"
                                                             " claude is absent from PATH\n", ""))

    def test_non_claude_models_use_their_own_cli(self) -> None:
        self.write("wave.json", json.dumps(wave_data(self.dir, review={"kind": "gemini", "model": "gemini-reviewer"})))
        with FakeTool("codex") as codex, FakeTool("agy") as agy:
            codex.route((When(has=("gpt-custom", "read-only", "--ephemeral", "model_reasoning_effort=low")),
                         Answer(file_flag="-o", file_text="ok\n")))
            agy.route((When(prefix=("--model", "gemini-reviewer"), has=("stream-json", '{"toolPermission":"strict"}')),
                       Answer(stdout='{"event":"result","result":{"status":"SUCCESS","response":"ok"}}')))
            rc, out, err = self.probe("--mode", "paired", "--model", "gpt-custom", "--effort", "low")
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out.splitlines(), ["PREFLIGHT OK mac planner (codex gpt-custom)",
                                                "PREFLIGHT OK mac reviewer (agy gemini-reviewer)"])
            argv, = agy.calls()
            self.assertNotIn("--dangerously-skip-permissions", argv)

    def test_profile_critic_covers_its_kind_only_while_all_profiles_of_that_kind_name_one(self) -> None:
        data = wave_data(
            self.dir, planning={"planner": {"model": "opus"}, "by_kind": {"claude": {"critic": {"model": "opus"}}}},
            profiles={"sol": {"transport": "cli", "kind": "codex", "critic": {"model": "fable"}}},
        )
        self.write("wave.json", json.dumps(data))
        with FakeTool("claude") as claude:
            claude.route((When(prefix=("-p",)), self.ok))
            rc, out, err = self.probe("--mode", "paired+critique")
            self.assertEqual((rc, err), (0, ""))
            self.assertIn("critic (profile sol) (claude fable)", out)
            data["profiles"]["other"] = {"transport": "cli", "kind": "codex"}
            self.write("wave.json", json.dumps(data))
            rc, out, err = self.probe("--mode", "paired+critique")
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("missing critic (codex) model", err)

    def test_profile_critic_overrides_are_probed_under_paired_critique(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, planning={"planner": {"model": "fable"}, "critic": {"model": "gpt-6.3-astra"}},
            profiles={
                "sol": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high",
                        "critic": {"model": "opus", "effort": "high"}},
                "sol-default": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "medium"},
            },
        )))
        with FakeTool("claude") as claude, FakeTool("codex") as codex:
            claude.route((When(prefix=("-p", "--model", "fable")), self.ok),
                         (When(prefix=("-p", "--model", "opus"), has=("high",)), self.ok))
            codex.route((When(has=("gpt-6.3-astra", "read-only")), Answer(file_flag="-o", file_text="ok\n")))
            rc, out, err = self.probe("--mode", "paired+critique")
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(out.splitlines(), [
                "PREFLIGHT OK mac planner (claude fable)",
                "PREFLIGHT OK mac critic (codex gpt-6.3-astra)",
                "PREFLIGHT OK mac critic (profile sol) (claude opus)",
            ])


class Prep(WaveDirCase):
    @contextlib.contextmanager
    def world(self, prs: list[dict[str, Any]] | None = None, records: list[dict[str, Any]] | None = None,
              board: Any = NO_BOARD_EXIT, head_prs: list[dict[str, Any]] | None = None,
              linked: list[dict[str, Any]] | None = None) -> Generator[FakeTool]:
        with (FakeTool("gh") as gh,
              mock.patch.object(waveprep, "anchor_gate", return_value=0),
              mock.patch.object(waveprep, "listing", return_value=Done(0, json.dumps(records or []))),
              mock.patch.object(waveprep, "board_status", return_value=board),
              mock.patch.object(waveprep, "run", side_effect=self.fake_run)):
            gh.route((When(prefix=("pr", "list"), has=("--head",)), Answer(stdout=json.dumps(head_prs or []))),
                     (When(prefix=("pr", "list")), Answer(stdout=json.dumps(prs or []))),
                     (When(prefix=("api", "graphql"), text=("closedByPullRequestsReferences",)),
                      Answer(stdout=json.dumps(linked or []))))
            yield gh

    def prep(self, *args: str) -> tuple[int, str, str]:
        return captured(waveprep.cmd_prep, self.cfg, [self.path, *args])

    def test_a_ready_prep_makes_each_piece_in_order(self) -> None:
        with self.world() as gh:
            rc, out, err = self.prep("t42", "--base", "main", "--mode", "paired+critique", "--legs", "gpu-box")
            pr_calls = gh.calls()
        self.assertEqual(rc, 0, out + err)
        wt = os.path.join(self.dir, "repo-worktrees", "w1-42")
        self.assertIn(f"WAVE PREP t42: ready: brief {self.wavedir}/briefs/brief-t42.md worktree {wt} branch claude/w1-42", out)
        self.assertEqual(git("-C", wt, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git("-C", wt, "branch", "--show-current"), "claude/w1-42")
        self.assertEqual([c[6:8] for c in pr_calls if c[:2] == ["pr", "list"]],
                         [["--head", "claude/w1-42"], ["--search", "42"]])
        self.assertEqual(pr_calls[-1][:2], ["api", "graphql"])
        self.assertIn("number=42", pr_calls[-1])
        self.assertTrue(any("nodes { number title state repository" in arg for arg in pr_calls[-1]))
        verbs = [c[:2] for c in self.shim_calls]
        self.assertEqual(verbs, [["execution", "run"], ["execution", "run"], ["board", "set"]])
        with open(self.shim_calls[0][2]) as f:
            own = json.load(f)
        with open(self.shim_calls[1][2]) as f:
            leg = json.load(f)
        self.assertEqual((own["request_id"], own["execution_host"], own["checkout"], own["standing"], own["issue"],
                          own["purpose"], own["requested_revision"]),
                         ("wv-t42-mac-iterate", "mac", wt, True, "o/up#42", "standing iteration for t42", self.base))
        self.assertEqual((leg["request_id"], leg["execution_host"], leg["checkout"], leg["purpose"]),
                         ("wv-t42-gpu-box-iterate", "gpu-box", "/home/u/repo-worktrees/w1-42-gpu", "GPU cuda for t42"))
        board = self.shim_calls[2]
        self.assertEqual(board[2:6], ["--create", "--new-row", "wv", "t42"])
        for want in ("issue=o/up#42", f"worktree={wt}", "exec_hosts=mac,gpu-box", "state=pending", "requests=none",
                     "standing=wv-t42-mac-iterate wv-t42-gpu-box-iterate", "planning=paired+critique",
                     f"plan_dir={self.dir}/state/plans/wv-42"):
            self.assertIn(want, board)
        self.assertEqual(placed_in(board), placed(("gpu-box", "/home/u/repo-worktrees/w1-42-gpu")))
        self.assertFalse(any(f.startswith("agent=") for f in board), "prep never names the agent")
        with open(os.path.join(self.wavedir, "briefs", "brief-t42.md")) as f:
            brief = f.read()
        self.assertIn(f"Worker w1-42 of wv (session-1): {wt} on claude/w1-42 at {self.base}, scratch {self.wavedir}/scratch/t42", brief)
        self.assertIn("# Task t42: o/up#42", brief)
        self.assertIn("- gpu-box (cuda): wv-t42-gpu-box-iterate at /home/u/repo-worktrees/w1-42-gpu from /home/u/repo", brief)
        self.assertTrue(brief.endswith("Plan first (paired+critique).\n"))
        with open(os.path.join(self.wavedir, "reserve", "t42-base.json")) as f:
            self.assertEqual(json.load(f), {"wave": "wv", "worker": "w1-42", "transport": "subagent", "agent_host": "mac",
                                            "repository": "o/staging", "branch": "claude/w1-42", "issue": "o/up#42"})
        self.assertTrue(os.path.isdir(os.path.join(self.wavedir, "scratch", "t42", "runs")))

    def test_a_callers_git_dir_names_no_other_repository(self) -> None:
        other = self.foreign_repo()
        before = git("-C", other, "for-each-ref")
        with self.world():
            rc, out, err = self.dispatched(os.path.join(other, ".git"), "wave", "prep", self.path, "t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        wt = os.path.join(self.dir, "repo-worktrees", "w1-42")
        self.assertEqual(git("-C", wt, "rev-parse", "HEAD"), self.base)
        self.assertIn(f"worktree {wt}\n", git("-C", os.path.join(self.dir, "repo"), "worktree", "list", "--porcelain"))
        self.assertEqual(git("-C", other, "for-each-ref"), before, "no branch is made in the caller's repository")

    def test_a_prep_over_another_adds_empty_commondir_goes_on(self) -> None:
        with self.world(), half_made_worktree(os.path.join(self.dir, "repo")) as adds:
            rc, out, err = self.prep("t42", "--base", "main")
            self.assertEqual((rc, len(adds())), (0, 2), out + err)
        wt = os.path.join(self.dir, "repo-worktrees", "w1-42")
        self.assertEqual((git("-C", wt, "rev-parse", "HEAD"), git("-C", wt, "branch", "--show-current")), (self.base, "claude/w1-42"))

    def test_a_listing_over_another_adds_empty_commondir_is_read_again(self) -> None:
        with self.world(), half_made_worktree(os.path.join(self.dir, "repo"), of="worktree list") as lists:
            rc, out, err = self.prep("t42", "--base", "main")
            self.assertEqual((rc, len(lists())), (0, 2), out + err)

    def test_coordinator_inputs_go_to_the_assign_base_and_manifest_only(self) -> None:
        with self.world():
            for pattern in ("../src", ""):
                self.assertEqual(self.prep("t42", "--base", "main", "--input", pattern)[0], 2)
            self.assertEqual(self.shim_calls, [])
            rc, out, err = self.prep("t42", "--base", "main", "--input", "a b/*.ml", "--input", "bench/")
            self.assertEqual(rc, 0, out + err)
        for name in ("reserve/t42-base.json", "prep/t42.json"):
            with open(os.path.join(self.wavedir, name)) as f:
                self.assertEqual(json.load(f)["inputs"], ["a b/*.ml", "bench/"])
        with open(self.shim_calls[0][2]) as f:
            self.assertNotIn("inputs", json.load(f))

    def test_owed_evidence_goes_to_the_manifest_and_the_brief_and_needs_a_reviewer(self) -> None:
        with self.world():
            for bad in (["Compare"], ["compare", "--evidence", "compare"]):
                rc, _, err = self.prep("t42", "--base", "main", "--evidence", *bad)
                self.assertEqual(rc, 2)
                self.assertIn("evidence is a nonempty list of distinct names", err)
            rc, _, err = self.prep("t42", "--base", "main", "--evidence", "compare")
            self.assertEqual(rc, 2)
            self.assertIn("--evidence needs a configured reviewer", err)
            self.assertEqual(self.shim_calls, [])
            with open(self.path) as f:
                data = json.load(f)
            with open(self.path, "w") as f:
                json.dump({**data, "review": {"kind": "claude", "model": "opus"}}, f)
            self.write("tail.md", "Owed: @@EVIDENCE@@.\n")
            rc, out, err = self.prep("t42", "--base", "main", "--evidence", "compare", "--evidence", "gpu-run")
            self.assertEqual(rc, 0, out + err)
        with open(os.path.join(self.wavedir, "prep", "t42.json")) as f:
            self.assertEqual(json.load(f)["evidence"], ["compare", "gpu-run"])
        with open(os.path.join(self.wavedir, "briefs", "brief-t42.md")) as f:
            self.assertIn("Owed: `compare`, `gpu-run`.", f.read())

    def prep_notes(self, task: str, *args: str) -> list[str]:
        self.write(f"tasks/{task}.md", "# Task @@T@@: @@ISSUE@@\n")
        with self.world():
            rc, out, err = self.prep(task, "--base", "main", *args)
        self.assertEqual(rc, 0, out + err)
        self.assertIn(f"WAVE PREP {task}: ready", out)
        self.assertNotIn("WAVE PREP NOTE", out)
        return err.splitlines()

    def test_prep_notes_missing_and_off_tier_profiles_without_changing_the_worker(self) -> None:
        worker = {"transport": "cli", "kind": "codex", "model": "gpt-test"}
        self.rewave(profiles={"light": worker, "strong": worker})
        for i, (tier, expected, chosen) in enumerate((
            ("D1", "light", "strong"), ("D1/D2", "light", "strong"), ("D2", "strong", "light"),
            ("D2/D3", "strong", "light"), ("D3", "strong", ""),
        )):
            with self.subTest(tier=tier):
                task = f"t{42 + i}"
                args = ["--profile", chosen] if chosen else []
                notes = self.prep_notes(task, "--tier", tier, *args)
                used = f"profile {chosen}" if chosen else "the wave default (no --profile)"
                self.assertEqual(notes, [f"WAVE PREP NOTE {task}: tier {tier} calls for profile {expected}. Prep used {used}."])
                with open(os.path.join(self.wavedir, "prep", f"{task}.json")) as f:
                    self.assertEqual(json.load(f).get("profile"), chosen or None)

    def test_prep_notes_respect_the_tier_scope_and_native_aliases(self) -> None:
        worker = {"transport": "cli", "kind": "codex", "model": "gpt-test", "effort": "high"}
        profiles = {"light": worker, "strong": worker, "strong-native": {**worker, "transport": "subagent"}}
        self.rewave(profiles=profiles)
        self.assertEqual(self.prep_notes("t42", "--tier", "D1/D2", "--profile", "light"), [])
        self.assertEqual(self.prep_notes("t43", "--tier", "D3", "--profile", "strong-native"), [])
        self.assertEqual(self.prep_notes("t44"), [])
        self.rewave(profiles=profiles, split={"by": "issue-number", "odd": "light", "even": "strong"})
        self.assertEqual(self.prep_notes("t45", "--tier", "D3", "--profile", "light"), [])
        self.rewave(profiles={"astra": {**worker, "model": "gpt-6.3-astra", "critic": {"model": "opus"}}})
        self.assertEqual(self.prep_notes("t46", "--tier", "D3", "--profile", "astra", "--mode", "paired+critique"), [])
        self.rewave(profiles={**profiles, "strong-native": {**worker, "transport": "subagent", "model": "gpt-other"}})
        self.assertEqual(self.prep_notes("t47", "--tier", "D3", "--profile", "strong-native"),
                         ["WAVE PREP NOTE t47: tier D3 calls for profile strong. Prep used profile strong-native."])

    def test_prep_notes_worker_critic_even_on_reassignment(self) -> None:
        worker = {"transport": "cli", "kind": "codex", "model": "gpt-worker", "effort": "high"}
        self.rewave(profiles={"light": worker, "strong": {**worker, "critic": {"model": "gpt-worker", "effort": "low"}}},
                    planning={"by_kind": {"codex": {"critic": {"model": "gpt-other"}}}})
        args = ("--tier", "D1/D2", "--profile", "strong", "--mode", "paired+critique")
        collision = "the worker and its paired+critique critic both use model gpt-worker."
        self.assertEqual(self.prep_notes("t42", *args, "--reassignment-reason", "needs the larger model"),
                         [f"WAVE PREP NOTE t42: {collision}"])
        self.assertEqual(self.prep_notes("t43", *args), [
            "WAVE PREP NOTE t43: tier D1/D2 calls for profile light. Prep used profile strong.",
            f"WAVE PREP NOTE t43: {collision}"])

    def test_prep_notes_follow_the_resolved_critic_only_in_critique_mode(self) -> None:
        worker = {"transport": "cli", "kind": "codex"}
        profiles = {"kind": {**worker, "model": "gpt-kind"}, "wave": {**worker, "model": "gpt-wave"},
                    "astra": {**worker, "model": "gpt-6.3-astra"},
                    "override": {**worker, "model": "gpt-kind", "critic": {"model": "opus"}}}
        args = ("--mode", "paired+critique", "--profile")
        self.rewave(profiles=profiles, planning={"critic": {"model": "gpt-wave"},
                                                "by_kind": {"codex": {"critic": {"model": "gpt-kind"}}}})
        self.assertEqual(self.prep_notes("t42", *args, "override"), [])
        self.assertEqual(self.prep_notes("t43", *args, "wave"), [])
        self.assertEqual(self.prep_notes("t44", "--mode", "paired", "--profile", "kind"), [])
        with self.subTest(source="by_kind"):
            self.assertEqual(self.prep_notes("t45", *args, "kind"),
                             ["WAVE PREP NOTE t45: the worker and its paired+critique critic both use model gpt-kind."])
        with self.subTest(source="planning"):
            self.rewave(profiles=profiles, planning={"critic": {"model": "gpt-wave"}})
            self.assertEqual(self.prep_notes("t46", *args, "wave"),
                             ["WAVE PREP NOTE t46: the worker and its paired+critique critic both use model gpt-wave."])
        with self.subTest(source="no critic"):
            self.rewave(profiles=profiles)
            self.assertEqual(self.prep_notes("t47", *args, "astra"), [])

    def test_a_triage_owner_is_prepared_under_its_halt(self) -> None:
        """waveprep.py's THE TRIAGE OWNER (ludics#1476): the halt's generation read in place of its
        refusal, and the three facts in every payload, the base, the launch record and the row."""
        with (self.world(), mock.patch.object(waveprep, "triage_gate", return_value=(0, "h1")) as gate,
              mock.patch.object(waveprep, "anchor_gate", return_value=0) as anchor):
            rc, out, err = self.prep("t42", "--base", "main", "--legs", "gpu-box", "--triage", "owner of red abc",
                                     "--triage-boxes", "elite-nv-wsl")
            self.assertEqual(rc, 0, out + err)
            gate.assert_called_once()
            anchor.assert_not_called()
        boxes = ["elite-nv-wsl", "gpu-box", "mac"]
        for call in self.shim_calls[:2]:
            with open(call[2]) as f:
                payload = json.load(f)
            self.assertEqual((payload["triage_reason"], payload["triage_boxes"], payload["triage_halt"]),
                             ("owner of red abc", boxes, "h1"))
        with open(os.path.join(self.wavedir, "reserve", "t42-base.json")) as f:
            base = json.load(f)
        self.assertEqual((base["triage_reason"], base["triage_boxes"], base["triage_halt"]), ("owner of red abc", boxes, "h1"))
        with open(os.path.join(self.wavedir, "prep", "t42.json")) as f:
            launch = json.load(f)["launch"]
        self.assertEqual((launch["triage"], launch["triage_halt"]), ("owner of red abc", "h1"))
        for want in ("triage=owner of red abc", "triage_boxes=elite-nv-wsl,gpu-box,mac", "triage_halt=h1"):
            self.assertIn(want, self.shim_calls[2])

    def test_an_ordinary_prep_carries_no_triage(self) -> None:
        with self.world(), mock.patch.object(waveprep, "triage_gate") as gate:
            self.assertEqual(self.prep("t42", "--base", "main")[0], 0)
            gate.assert_not_called()
        with open(self.shim_calls[0][2]) as f:
            self.assertFalse({"triage_reason", "triage_boxes", "triage_halt"} & set(json.load(f)))
        with open(os.path.join(self.wavedir, "reserve", "t42-base.json")) as f:
            self.assertFalse({"triage_reason", "triage_boxes", "triage_halt"} & set(json.load(f)))
        self.assertFalse(any(f.startswith("triage") for f in self.shim_calls[1]))

    def test_a_triage_prep_the_gate_refuses_makes_nothing(self) -> None:
        with self.world(), mock.patch.object(waveprep, "triage_gate", return_value=(1, "")):
            rc, out, _ = self.prep("t42", "--base", "main", "--triage", "owner of red abc")
        self.assertEqual(rc, 1)
        self.assert_made_nothing(out)

    def test_the_triage_options_are_checked_before_anything(self) -> None:
        cases = {
            "boxes without a triage": (["--triage-boxes", "mac-studio"], "only for a --triage task"),
            "a blank reason": (["--triage", " "], "--triage needs a nonblank single line"),
            "a box off the roster": (["--triage", "r", "--triage-boxes", "nowhere"], "not a FLEET_BOXES entry"),
            "a box twice": (["--triage", "r", "--triage-boxes", "rog-nv-linux,rog-nv-linux"], "names a box twice"),
        }
        for name, (extra, why) in cases.items():
            with self.subTest(name), self.world():
                rc, out, err = self.prep("t42", "--base", "main", *extra)
                self.assertEqual(rc, 2, out + err)
                self.assertIn(why, err)
                self.assert_made_nothing(out)

    def assert_made_nothing(self, out: str) -> None:
        self.assertEqual(self.shim_calls, [], out)
        self.assertFalse(os.path.lexists(os.path.join(self.dir, "repo-worktrees", "w1-42")), out)
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "prep", "t42.json")), out)

    def test_an_existing_worktree_refuses_before_anything_is_made(self) -> None:
        os.makedirs(os.path.join(self.dir, "repo-worktrees", "w1-42"))
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("WAVE PREP REFUSED t42: the worktree path", out)
        self.assertEqual(self.shim_calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "prep", "t42.json")))

    def test_each_other_existing_identity_refuses_making_nothing(self) -> None:
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "branch", "claude/w1-42")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("branch claude/w1-42 exists in", out)
        self.assert_made_nothing(out)
        git("-C", repo, "push", "-q", "origin", "claude/w1-42")
        git("-C", repo, "branch", "-D", "claude/w1-42")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertIn("exists on origin", out)
        self.assert_made_nothing(out)
        git("-C", repo, "push", "-q", "origin", "--delete", "claude/w1-42")
        cases: list[tuple[dict[str, Any], str]] = [
            ({"records": [{"request_id": "WV-t42-mac-iterate"}]}, "the registry holds wv-t42-mac-iterate"),
            ({"board": {"tasks": [{"task": "t42", "fields": {}}]}}, "has a row for t42"),
            ({"prs": [{"number": 7, "title": "t", "body": "Closes o/up#42", "headRefName": "x"}]}, "open rival PR(s) #7"),
            ({"head_prs": [{"number": 8, "title": "t", "body": "", "headRefName": "claude/w1-42"}]}, "open rival PR(s) #8"),
            ({"board": 4}, "WAVE PREP UNKNOWN t42: the board"),
            ({"board": 1}, "it is not a wave with no board yet"),
        ]
        for world, word in cases:
            with self.subTest(word), self.world(**world):
                rc, out, _ = self.prep("t42", "--base", "main")
                self.assertIn(word, out)
                self.assertNotEqual(rc, 0)
                self.assert_made_nothing(out)

    def test_only_the_stores_no_board_exit_is_no_board(self) -> None:
        """board_status reads the store's exit, never its text: the no-board line under exit 1 is a
        refusal, and no text under exit 5 is needed (#1047's follow-up)."""
        cases: list[tuple[int, str, dict[str, Any] | int]] = [
            (NO_BOARD_EXIT, "", NO_BOARD_EXIT),
            (1, "BOARD REFUSED: no board for wave wv on the anchor\n", 1),
            (1, "BOARD REFUSED: the board of wv is not JSON\n", 1),
            (UNREACHABLE, "", 4),
            (0, '{"wave": "wv", "tasks": []}', {"wave": "wv", "tasks": []})]
        for rc, said, want in cases:
            with self.subTest(rc=rc, said=said), mock.patch.object(takeover, "run_on", return_value=Done(rc, said)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(takeover.board_status(self.cfg, "wv"), want)
                self.assertEqual(takeover.board_document(self.cfg, "wv"), 1 if want == NO_BOARD_EXIT else want,
                                 "board_document's callers keep exit 1 for no board")

    def test_a_listed_pr_the_coordinator_passes_is_no_rival_and_near_numbers_are_none(self) -> None:
        prs = [{"number": 7, "title": "Fix o/up#42", "body": "", "headRefName": "x"},
               {"number": 9, "title": "Fix #420 and o/up#4200", "body": "&#42;", "headRefName": "y"}]
        with self.world(prs=prs):
            rc, out, err = self.prep("t42", "--base", "main", "--allow-rival", "7")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("WAVE PREP NOTE", out)

    def test_prose_mention_is_a_note_and_prep_continues(self) -> None:
        prs = [{"number": 7, "title": "Sibling work", "body": "Issue #42 may change shared arguments."},
               {"number": 8, "title": "Changes near o/up#42", "body": "Closes elsewhere/project#42"},
               {"number": 10, "title": "Independent fix", "body": "The fix is independent of o/up#42."}]
        links = [{"number": 11, "title": "Another repo", "state": "OPEN", "repository": {"nameWithOwner": "elsewhere/project"}}]
        with self.world(prs=prs, linked=links):
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        for pr in (7, 8, 10):
            self.assertIn(f"WAVE PREP NOTE t42: open PR #{pr} mentions issue number #42", out)
        self.assertIn("WAVE PREP t42: ready:", out)

    def test_same_sentence_prose_mention_does_not_compete(self) -> None:
        prs = [{"number": 7, "title": "Sibling", "body": "Closes o/up#99 (sibling o/up#42 shares argv)"},
               {"number": 8, "title": "Other sibling", "body": "Fixes o/up#98; the change in o/up#42 lands separately"}]
        with self.world(prs=prs):
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        for pr in (7, 8):
            self.assertIn(f"WAVE PREP NOTE t42: open PR #{pr} mentions issue number #42", out)
        self.assertIn("WAVE PREP t42: ready:", out)

    def test_each_closing_keyword_binds_its_own_reference(self) -> None:
        for body in ("Fixes o/up#99 and closes o/up#42", "This fix closes o/up#42"):
            prs = [{"number": 7, "title": "Fix", "body": body}]
            with self.subTest(body=body), self.world(prs=prs):
                rc, out, err = self.prep("t42", "--base", "main")
                self.assertEqual(rc, 1, out + err)
                self.assertIn("WAVE PREP REFUSED t42: open rival PR(s) #7 ", out)
                self.assert_made_nothing(out)

    def test_linked_pr_without_a_search_hit_refuses(self) -> None:
        links = [{"number": 9, "title": "Independent title", "state": "OPEN", "repository": {"nameWithOwner": "O/STAGING"}}]
        with self.world(linked=links):
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("WAVE PREP REFUSED t42: open rival PR(s) #9 ", out)
        self.assert_made_nothing(out)

    def test_merged_closing_link_leaves_prep_ready(self) -> None:
        link = {"number": 9, "title": "Old fix", "state": "MERGED", "repository": {"nameWithOwner": "o/staging"}}
        with self.world(linked=[link]):
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("WAVE PREP t42: ready:", out)

    def test_linked_pr_without_a_state_is_unknown(self) -> None:
        links = [{"number": 9, "title": "Independent title", "repository": {"nameWithOwner": "o/staging"}}]
        with self.world(linked=links):
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 4, out + err)
        self.assertIn("lacks its PR state", out)
        self.assert_made_nothing(out)

    def test_linked_pr_without_a_repository_is_unknown(self) -> None:
        with self.world(linked=[{"number": 9, "title": "Independent title", "state": "OPEN", "repository": None}]):
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 4, out + err)
        self.assertIn("lacks its PR repository", out)
        self.assert_made_nothing(out)

    def test_an_unrendered_placeholder_refuses_before_the_worktree(self) -> None:
        self.write("tasks/t42.md", "# Task @@T@@ needs @@NOPE@@\n")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("@@NOPE@@ is not rendered", out)
        self.assert_made_nothing(out)

    def test_a_source_task_has_no_issue_and_an_issue_template_refuses(self) -> None:
        with self.world() as gh:
            rc, out, err = self.prep("p8", "--source", "1910", "--base", "main", "--mode", "paired+critique")
            pr_calls = gh.calls()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([c[6:8] for c in pr_calls], [["--head", "claude/w1-p8"]])
        board = self.shim_calls[-1]
        self.assertIn("source=o/up#1910", board)
        self.assertIn(f"plan_dir={self.dir}/state/plans/wv-p8", board)
        self.assertFalse(any(f.startswith("issue=") for f in board))
        with open(self.shim_calls[0][2]) as f:
            self.assertNotIn("issue", json.load(f), "a no-issue task's records name no issue")
        with open(os.path.join(self.wavedir, "reserve", "p8-base.json")) as f:
            self.assertNotIn("issue", json.load(f))
        self.write("tasks/p9.md", "Closes @@ISSUE@@\n")
        with self.world():
            rc, out, _ = self.prep("p9", "--source", "1911", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("@@ISSUE@@ is not rendered", out)

    def test_the_stages_of_one_issue_get_their_own_worker_branch_and_plan_directory(self) -> None:
        """waveprep.py's THE STAGE (ludics#1491): wave-20261204-invargent's t147a/t147b, both of issue
        147, collided on worker, branch and plan directory; a stage each keeps them apart."""
        for task in ("t147a", "t147b"):
            self.write(f"tasks/{task}.md", "# Task @@T@@: @@ISSUE@@\n")
        rows: list[dict[str, Any]] = []
        for task, stage in (("t147a", "s1"), ("t147b", "design2")):
            with self.world(board={"tasks": rows}):
                rc, out, err = self.prep(task, "--issue", "147", "--stage", stage, "--base", "main", "--mode", "paired+critique",
                                         "--legs", "gpu-box")
            self.assertEqual(rc, 0, out + err)
            worker = f"w1-147-{stage}"
            wt = os.path.join(self.dir, "repo-worktrees", worker)
            self.assertIn(f"worktree {wt} branch claude/{worker}", out)
            self.assertEqual(git("-C", wt, "branch", "--show-current"), f"claude/{worker}")
            board = self.shim_calls[-1]
            for want in (f"worker={worker}", f"plan_dir={self.dir}/state/plans/wv-147-{stage}", "issue=o/up#147"):
                self.assertIn(want, board)
            self.assertEqual(placed_in(board), placed(("gpu-box", f"/home/u/repo-worktrees/{worker}-gpu")))
            with open(os.path.join(self.wavedir, "prep", f"{task}.json")) as f:
                manifest = json.load(f)
            self.assertEqual((manifest["stage"], manifest["worker"], manifest["launch"]["branch"], manifest["launch"]["number"]),
                             (stage, worker, f"claude/{worker}", "147"))
            rows.append({"task": task, "fields": {"worker": worker}})

    def test_a_second_task_of_one_worker_refuses_naming_the_stage(self) -> None:
        """THE STAGE's board read: the incident's second stage, unstaged, refuses before anything is made
        (the base made it, and its launch was refused every 300 s on the first stage's record)."""
        self.write("tasks/t42b.md", "# Task @@T@@: @@ISSUE@@\n")
        board = {"tasks": [{"task": "t42", "fields": {"worker": "W1-42", "state": "merged"}}]}
        with self.world(board=board):
            rc, out, _ = self.prep("t42b", "--issue", "42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("WAVE PREP REFUSED t42b: worker w1-42 is task t42's on the board of wv, and so would be its branch and plan"
                      " directory: give this task a --stage", out)
        self.assert_made_nothing(out)
        with self.world(board=board):
            rc, out, err = self.prep("t42b", "--issue", "42", "--stage", "b", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("branch claude/w1-42-b", out)

    def test_a_worktree_another_row_records_refuses_in_either_order(self) -> None:
        """THE STAGE's board read of worktrees: the legs may change between two preps, so the board's
        recorded worktrees decide, not the wave file's suffixes now."""
        self.write("tasks/t42b.md", "# Task @@T@@: @@ISSUE@@\n")
        staged = os.path.join(self.dir, "repo-worktrees", "w1-42-cpu")
        # A stage gpu prepared on gpu-box first, the leg suffix gpu added after: the leg lands on it.
        fields = {"worker": "w1-42-gpu", "agent_host": "gpu-box", "worktree": "/home/u/repo-worktrees/w1-42-gpu"}
        board: dict[str, Any] = {"tasks": [{"task": "t42b", "fields": fields}]}
        with self.world(board=board):
            rc, out, _ = self.prep("t42", "--base", "main", "--legs", "gpu-box")
        self.assertEqual(rc, 1)
        self.assertIn("WAVE PREP REFUSED t42: the worktree /home/u/repo-worktrees/w1-42-gpu on gpu-box is task t42b's", out)
        self.assert_made_nothing(out)
        fields["agent_host"] = "far"
        with self.world(board=board):
            self.assertEqual(self.prep("t42", "--base", "main", "--legs", "gpu-box")[0], 0, "the same path on another box is no collision")
        self.shim_calls.clear()
        # The unstaged task's leg first, its suffix since renamed or removed: a stage of that name lands
        # on it, whatever the spelling of the box (``local`` is this box) or the case of the path.
        spelled = staged.upper()
        held_cfg, self.cfg = self.cfg, dataclasses.replace(self.cfg, local_box="mac")
        for box in ("mac", "local"):
            board = {"tasks": [{"task": "t42", "fields": {"worker": "w1-42", "agent_host": "mac", "worktree": "/x/w1-42"},
                                "placements": placed((box, spelled), ("gpu-box", "/home/u/repo-worktrees/w1-42-gpu"))}]}
            with self.subTest(box=box), self.world(board=board):
                rc, out, _ = self.prep("t42b", "--issue", "42", "--stage", "cpu", "--base", "main")
                self.assertEqual(rc, 1)
                self.assertIn(f"WAVE PREP REFUSED t42b: the worktree {spelled} on {box} is task t42's on the board of wv:"
                              " give this task another --stage; nothing made", out)
                self.assertEqual(self.shim_calls, [], out)
                self.assertFalse(os.path.lexists(staged), out)
        self.cfg = held_cfg
        # A recorded placement on this task's box compares under one key whatever its writer's spelling (a
        # trailing /, a // root, NFD: execution assign keeps a checkout as given): an equivalent spelling of
        # the proposed worktree refuses...
        self.write("tasks/t42c.md", "# Task @@T@@: @@ISSUE@@\n")
        wt = os.path.join(self.dir, "repo-worktrees", "w1-42-y")
        for path in (f"{wt}/", f"/{wt}", f"{wt.upper()}/./"):
            board = {"tasks": [{"task": "t42", "fields": {"worker": "w1-42", "agent_host": "far"}, "placements": placed(("mac", path))}]}
            with self.subTest(path=path), self.world(board=board):
                rc, out, _ = self.prep("t42c", "--issue", "42", "--stage", "y", "--base", "main")
                self.assertEqual(rc, 1)
                self.assertIn(f"WAVE PREP REFUSED t42c: the worktree {shlex.quote(path)} on mac is task t42's", out)
                self.assertEqual(self.shim_calls, [], out)
        # ...and a row from before ludics#1558 (an old farside text, never split: ludics#1558) refuses
        # whatever box it might name, since no disjointness can be shown against it, naming the repair.
        for old in ("mac:/srv/team repo-worktrees/w1-42-cpu", "elsewhere:/srv/x", "nonesuch"):
            board = {"tasks": [{"task": "t42", "fields": {"worker": "w1-42", "agent_host": "far", "farside": old}}]}
            with self.subTest(old=old), self.world(board=board):
                rc, out, _ = self.prep("t42c", "--issue", "42", "--stage", "y", "--base", "main")
                self.assertEqual(rc, 1)
                self.assertIn(f"WAVE PREP REFUSED t42c: task t42's row on the board of wv records its far-side worktrees as"
                              f" farside={shlex.quote(old)}, from before ludics#1558", out)
                self.assertIn("board set wv t42 'replace_placements=[", out)
                self.assertEqual(self.shim_calls, [], out)
        # What the writers record stops nothing unrelated: on this task's own box, a trailing /, a // root and an
        # NFD spelling of other directories, and a path one blank away from this task's; on other boxes, a
        # worktree with a blank, a Windows checkout (assign.py); and an old row whose text is none, padded or not.
        unrelated: list[dict[str, Any]] = [
            {"fields": {"worker": "w1-49", "agent_host": "far"},
             "placements": placed(("mac", "/srv/build/"), ("mac", "//Users/shared/build"), ("mac", "/Users/shared/cafe\u0301"),
                                  ("mac", f"{wt} old"))},
            {"fields": {"worker": "w1-50", "agent_host": "far", "worktree": "/srv/team repo-worktrees/w1-50", "farside": "none"}},
            {"fields": {"worker": "w1-51", "agent_host": "far", "worktree": "/home/u/repo-worktrees/w1-51"},
             "placements": placed(("win", "C:/src/repo"), ("win", "C:\\src\\other"))},
            {"fields": {"worker": "w1-52", "agent_host": "far", "farside": "  none "}, "placements": []}]
        board = {"tasks": [{"task": f"t{49 + i}", **row} for i, row in enumerate(unrelated)]}
        with self.world(board=board):
            rc, out, err = self.prep("t42c", "--issue", "42", "--stage", "y", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        self.shim_calls.clear()
        # The same directory recorded on a Windows box compares under that box's key (normpath, case).
        board = {"tasks": [{"task": "t51", "fields": {"worker": "w1-51"}, "placements": placed(("gpu-box", "/HOME/u/repo-worktrees/w1-42-x-gpu/"))}]}
        with self.world(board=board):
            rc, out, _ = self.prep("t42b", "--issue", "42", "--stage", "x", "--base", "main", "--legs", "gpu-box")
        self.assertEqual(rc, 1)
        self.assertIn("WAVE PREP REFUSED t42b: the worktree /HOME/u/repo-worktrees/w1-42-x-gpu/ on gpu-box is task t51's", out)
        self.shim_calls.clear()
        # A checkout spelled other than canonically is refused: placements compare as spelled.
        for checkout in ("//home/u/repo", "/home/u/./repo", "/home/u/cafe\u0301"):
            data = wave_data(self.dir)
            data["legs"]["gpu-box"]["checkout"] = checkout
            with open(self.path, "w") as f:
                json.dump(data, f)
            with self.subTest(checkout=checkout), self.world():
                rc, out, _ = self.prep("t42b", "--issue", "42", "--stage", "x", "--base", "main", "--legs", "gpu-box")
                self.assertEqual(rc, 1)
                self.assertIn("WAVE PREP REFUSED t42b: the gpu-box leg's checkout", out)
                self.assertIn("is not in canonical form", out)
                self.assertEqual(self.shim_calls, [], out)
        # A leg worktree with a blank is recorded whole now (ludics#1558): the board keeps the pair.
        data = wave_data(self.dir)
        data["legs"]["gpu-box"]["checkout"] = "/home/u/team repo"
        with open(self.path, "w") as f:
            json.dump(data, f)
        with self.world():
            rc, out, err = self.prep("t42b", "--issue", "42", "--stage", "x", "--base", "main", "--legs", "gpu-box")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(placed_in(self.shim_calls[-1]), placed(("gpu-box", "/home/u/team repo-worktrees/w1-42-x-gpu")))

    def test_a_stage_outside_its_grammar_or_on_a_legs_name_refuses(self) -> None:
        """THE STAGE's disjoint names: no case-only twin, no hyphen (``42-a-b`` is stage a's leg b, or
        stage a-b), no leg's suffix (``42-gpu`` is t42's gpu leg worktree), and no --source task."""
        for args, why in [*((("--stage", stage), "--stage is lowercase letters and digits")
                            for stage in ("S1", "a-b", "a_b", "-a", "a/b", "")),
                          (("--stage", "gpu"), "--stage 'gpu' would name a worktree another task's leg 'gpu' names"),
                          (("--source", "42", "--stage", "s1"), "--stage is for an issue task")]:
            with self.subTest(args=args), self.world():
                rc, _, err = self.prep("t42", *args, "--base", "main")
                self.assertEqual(rc, 2)
                self.assertIn(why, err)
                self.assert_made_nothing(err)

    def test_a_failed_reservation_reports_what_was_made_and_writes_no_row(self) -> None:
        self.shim_rc["execution run"] = 4
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 4)
        self.assertIn("WAVE PREP UNKNOWN t42 at reservation: execution run", out)
        self.assertIn("WAVE PREP MADE t42: worktree ", out)
        self.assertIn("WAVE PREP MADE t42: the manifest ", out)
        self.assertNotIn(["board", "set"], [c[:2] for c in self.shim_calls])
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("the worktree path", out)

    def test_prep_lease_loss_preserves_a_nested_mutation_status(self) -> None:
        with self.world():
            for task, step in (("t42", "execution run"), ("t43", "board set")):
                with self.subTest(step=step):
                    self.write(f"tasks/{task}.md", "# Task @@T@@")
                    self.shim_rc = {step: 6}
                    rc, out, _ = self.prep(task, "--base", "main")
                    self.assertEqual(rc, 6, out)
                    self.assertIn("WAVE PREP MADE", out)
                    self.assertIn(step, out)

    # --- THE PARTS and THE PROJECT PART (ludics#1072) ---------------------------------------------

    def rewave(self, **more: Any) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, **more), f)

    def commit(self, rel: str, text: str) -> str:
        repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
        with open(os.path.join(repo, rel), "w") as f:
            f.write(text)
        git("-C", repo, "add", rel)
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "project part")
        return git("-C", repo, "rev-parse", "HEAD")

    def brief(self) -> str:
        with open(os.path.join(self.wavedir, "briefs", "brief-t42.md")) as f:
            return f.read()

    def test_a_part_the_wave_lacks_is_the_shipped_one_and_the_wave_part_wins(self) -> None:
        # The wave's common.md wins; planning-paired.md, which the wave directory lacks, is the
        # shipped one, rendered with the task's issue.
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--mode", "paired")
        self.assertEqual(rc, 0, out + err)
        brief = self.brief()
        self.assertTrue(brief.startswith("Worker w1-42 of wv (session-1)"), brief[:200])
        self.assertIn("## Paired planning (mode: paired)", brief)
        self.assertIn("one comment on o/up#42 (`gh issue comment 42 --repo\n  o/up --body-file <file>`)", brief)
        with open(os.path.join(waveprep.TEMPLATES, "shared", "planning-paired.md")) as f:
            self.assertIn("@@ISSUE_REPO@@#@@N@@", f.read(), "the fixture reads the shipped part, not a copy")

    def test_the_plan_gate_part_follows_the_planning_part_and_only_where_asked(self) -> None:
        """THE PLAN GATE (ludics#2109): the last word on when the worker implements, before the tail."""
        self.write("tail.md", "The tail.\n")
        with self.world():
            rc, _, err = self.prep("t42", "--base", "main", "--plan-gate", "--triage", "owner of red abc")
            self.assertEqual(rc, 2)
            self.assertIn("--plan-gate and --triage exclude each other", err)
            rc, out, err = self.prep("t42", "--base", "main", "--mode", "paired", "--plan-gate")
            self.assertEqual(rc, 0, out + err)
            gated = self.brief()
            self.write("tasks/t43.md", "# Task @@T@@\n")
            self.assertEqual(self.prep("t43", "--base", "main", "--mode", "paired")[0], 0)
        places = [gated.index(text) for text in ("## Paired planning (mode: paired)", "## Plan gate (planning mode: paired)", "The tail.")]
        self.assertEqual(places, sorted(places))
        self.assertIn(f"`git diff --stat {self.base} <sha>`", gated)
        with open(os.path.join(self.wavedir, "briefs", "brief-t43.md")) as f:
            self.assertNotIn("Plan gate", f.read())
        for task, recorded in (("t42", True), ("t43", None)):
            with open(os.path.join(self.wavedir, "prep", f"{task}.json")) as f:
                self.assertIs(json.load(f).get("plan_gate"), recorded, task)

    def test_the_drivers_reader_knows_both_endings_the_plan_gate_part_gives(self) -> None:
        """Each indented block of the part is a message a worker ends its turn with (wavedrive.py's A PLAN GATE)."""
        with open(os.path.join(waveprep.TEMPLATES, "shared", "plan-gate.md")) as f:
            blocks = [textwrap.dedent(block) for block in re.findall(r"(?:^ {6}.*\n)+", f.read(), re.M)]
        self.assertEqual([wavedrive.classify(block).kind for block in blocks], ["plan", "reconciled"], blocks)

    def test_the_shipped_planning_part_stands_in_for_no_native_codex_worker(self) -> None:
        self.rewave(kind="codex")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main", "--mode", "paired")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"WAVE PREP REFUSED t42: the template part {self.wavedir}/planning-paired.md does not exist", out)
        self.assertNotIn("nor the shipped", out)
        self.assert_made_nothing(out)
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main", "--plan-gate")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"WAVE PREP REFUSED t42: the template part {self.wavedir}/plan-gate.md does not exist", out)
        self.assert_made_nothing(out)

    def test_a_claude_cli_worker_preps_from_the_shipped_parts_alone(self) -> None:
        # No common.md and no common/ in the wave directory: cli-claude/ and shared/ give the whole
        # brief, the shipped planning part included.
        os.unlink(os.path.join(self.wavedir, "common.md"))
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "common")))
        self.write("project.md", "## This project\nUse the project tests.\n")
        self.rewave(kind="claude", transport="cli", vars={"COORDINATOR": "local_c", "MAIN": "main"})
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--mode", "paired")
        self.assertEqual(rc, 0, out + err)
        brief = self.brief()
        self.assertNotIn("@@", brief)
        self.assertTrue(brief.startswith("## Who you are and where you work\n\nYou are a Claude Code CLI worker of wave"), brief[:200])
        self.assertIn("for the\ncoordinator session `local_c`", brief)
        self.assertIn("## Paired planning (mode: paired)", brief)
        self.assertIn("## This project", brief)
        self.assertIn("execution slot --bg", brief)
        self.assertIn("bg-run.sh wait <dir> --within 540", brief)
        self.assertNotIn("subagent cap", brief)
        self.assertNotIn("codex exec", brief)

    def test_native_codex_without_wave_common_parts_renders(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        self.write("project.md", "## This project\nUse the project tests.\n")
        self.rewave(kind="codex", vars={"COORDINATOR": "local_c", "MAIN": "main"})
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        brief = self.brief()
        self.assertNotIn("@@", brief)
        self.assertIn("You are a native Codex worker", brief)
        self.assertIn("`send_message`", brief)
        self.assertIn("`write_stdin`", brief)
        self.assertIn("Only the final hand-back ends your lifecycle", brief)
        self.assertIn("## This project", brief)
        self.assertNotIn("Claude Code", brief)
        self.assertNotIn("bg-run.sh spawn", brief)

    def test_the_shipped_common_part_renders_with_the_project_part_at_the_base(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        base = self.commit("docs/brief.md", "## This project\n\nWork in @@WT@@ of @@CHECKOUT@@.\n")
        self.commit("docs/brief.md", "## A later edit, past the base\n")
        self.rewave(vars={"COORDINATOR": "local_1", "MAIN": "trunk"}, project_part="docs/brief.md")
        with self.world():
            rc, out, err = self.prep("t42", "--base", base)
        self.assertEqual(rc, 0, out + err)
        brief, wt = self.brief(), os.path.join(self.dir, "repo-worktrees", "w1-42")
        self.assertIn("coordinator session `local_1` on `mac`", brief)
        self.assertIn(f"## This project\n\nWork in {wt} of {self.dir}/repo.\n\n## Running tests", brief)
        self.assertNotIn("A later edit", brief)
        self.assertIn(f"project part docs/brief.md at {base} (base)", out)
        self.assertIn(f"created from base `{base}` (explicit revision {base} at prep)", brief)
        self.assertIn("gh issue view <N> --repo o/up --json number,title,body,comments", brief)
        self.assertIn(f'pr-review.sh merge -C "{wt}" o/staging#<pr> --wait', brief)
        # Where a worker rewrites its PR body, the brief names the verb that works (ludics#1722).
        self.assertIn("`~/.claude/skills/ship-pr/scripts/pr-review.sh body o/staging#<pr> <file>`", brief)
        self.assertIn("Never `gh pr edit\n  --body-file`", brief)
        self.assertNotIn("@@", brief)

    def test_project_part_falls_back_to_default_tip_on_a_stacked_base(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        tip = self.commit("docs/brief.md", "## Default tip project for @@T@@\n")
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "update-ref", "refs/remotes/origin/main", tip)
        self.commit("docs/brief.md", "## Unpushed checkout text\n")
        self.rewave(vars={"COORDINATOR": "local_1", "MAIN": "main"}, project_part="docs/brief.md")
        with self.world():
            rc, out, err = self.prep("t42", "--base", self.base)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("## Default tip project for t42", self.brief())
        self.assertNotIn("Unpushed checkout text", self.brief())
        self.assertIn(f"project part docs/brief.md at {tip} (origin/main fallback)", out)
        self.assertIn(f"created from base `{self.base}` (explicit revision {self.base} at prep)", self.brief())
        self.assertNotIn("(origin/main at prep)", self.brief())
        self.assertEqual(git("-C", os.path.join(self.dir, "repo-worktrees", "w1-42"), "rev-parse", "HEAD"), self.base)

    def test_project_fallback_uses_the_tip_resolved_with_the_base(self) -> None:
        self.write("common.md", "@@PROJECT@@\n")
        tip = self.commit("docs/brief.md", "## Resolved tip\n")
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "update-ref", "refs/remotes/origin/main", tip)
        self.rewave(vars={"MAIN": "main"}, project_part="docs/brief.md")
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.resolve_base(prep)
        later = self.commit("docs/brief.md", "## Later tip\n")
        git("-C", repo, "update-ref", "refs/remotes/origin/main", later)
        text = waveprep.brief_text(prep)
        self.assertIn("## Resolved tip", text)
        self.assertNotIn("## Later tip", text)

    def test_project_part_missing_at_both_revisions_refuses_before_writes(self) -> None:
        self.write("common.md", "@@PROJECT@@\n")
        tip = self.commit("other.txt", "tip\n")
        git("-C", os.path.join(self.dir, "repo"), "update-ref", "refs/remotes/origin/main", tip)
        self.rewave(vars={"MAIN": "main"}, project_part="docs/absent.md")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", self.base)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"at base {self.base} or origin/main fallback {tip}", out)
        self.assert_made_nothing(out)

    def test_project_fallback_requires_a_known_default_tip(self) -> None:
        self.write("common.md", "@@PROJECT@@\n")
        self.rewave(vars={"MAIN": "absent"}, project_part="docs/absent.md")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", self.base)
        self.assertEqual(rc, 1, out)
        self.assertIn("fallback needs vars.MAIN and its origin remote-tracking commit", out)
        self.assert_made_nothing(out)

    def test_origin_line_distinguishes_default_tip_from_a_stacked_branch(self) -> None:
        self.write("common.md", "@@BASE@@ (@@BASE_ORIGIN@@)\n")
        self.rewave(vars={"MAIN": "main"})
        with self.world():
            rc, out, err = self.prep("t42", "--base", "origin/main")
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(self.brief().startswith(f"{self.base} (origin/main at prep)\n"), self.brief())
        stacked = self.commit("stack.txt", "stack\n")
        git("-C", os.path.join(self.dir, "repo"), "branch", "sibling", stacked)
        with self.world():
            rc, out, err = self.prep("p8", "--source", "42", "--base", "sibling")
        self.assertEqual(rc, 0, out + err)
        with open(os.path.join(self.wavedir, "briefs", "brief-p8.md")) as f:
            self.assertTrue(f.read().startswith(f"{stacked} (explicit revision sibling at prep)\n"))

    def test_the_task_paths_grammar_reads_only_its_recognised_forms(self) -> None:
        """waveprep.py's THE TASK PATHS (ludics#1759), the closed grammar: label lines and their
        blocks, single-backtick spans of two or more segments, `(new)` exempt."""
        text = "\n".join([
            "# Task t1: Main files: `not/a-label-line.md`",  # 1: a heading, no label line
            "Main files: `a/b.py` (parsing), `c/d.md` (and `e.md`), `f/g.py` / `h.py`, `dir/sub/`.",  # 2
            "- **Files you own:** `w/x.ml`, `w/new.ml` (new), `w/{y,z}.ml`, `w/*.ml`, `@@WT@@/q`,",  # 3
            "  `/abs/path`, `~/home/p`, `o/r#7`, `w/../up`, `./w/x`, `two words/x`, ``dbl/tick``,",
            "  and `wrapped/",
            "  span`, then `w/last.ml`",
            "**Main files**: `bold/after.md`",  # 7: another label line ends the block above
            "",
            "Prose naming `prose/path.md` is no file line, Files you own: `mid/line.md` neither.",
            "- next item `item/path.md`",
            "Main files: `one/x`",  # 11
            "- item/after `stop/here.md`",
            "Main files: ``a`b``, `after/double.md`, ``x/y``, `has space/x`, a lone ` tick",  # 13
            "Main files: `src/parser.py` (handles \\`), `src/missing.py`, `in/span\\`, `after/esc.md`",  # 14
        ])
        self.assertEqual(waveprep.task_paths(text), [
            (2, "a/b.py"), (2, "c/d.md"), (2, "f/g.py"), (2, "dir/sub/"),
            (3, "w/x.ml"), (3, "w/last.ml"),
            (7, "bold/after.md"), (11, "one/x"), (13, "after/double.md"),
            (14, "src/parser.py"), (14, "src/missing.py"), (14, "after/esc.md"),
        ])

    def test_a_task_part_path_absent_at_the_base_refuses_before_writes(self) -> None:
        """THE TASK PATHS: a path that exists at the base passes, a missing one refuses (nothing made),
        a path added only after the base refuses at that base, and `(new)` passes."""
        self.commit("src/lib/present.ml", "x\n")
        base = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        later = self.commit("src/lib/later.ml", "x\n")
        self.write("tasks/t42.md", "# Task @@T@@: @@ISSUE@@\n\n- Files you own: `src/lib/present.ml`,\n"
                                   "  `tensor/assignments.ml`, `src/lib/later.ml`, `src/lib/present.ml/`\n")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", base)
        self.assertEqual(rc, 1, out)
        self.assertIn("the task part " + shlex.quote(os.path.join(self.wavedir, "tasks", "t42.md"))
                      + " names tensor/assignments.ml (line 3), src/lib/later.ml (line 3), src/lib/present.ml/ (line 3)"
                      " on a Main files:/Files"
                      f" you own: line, absent at base {base}", out)
        self.assert_made_nothing(out)
        with self.world():
            rc, out, _ = self.prep("t42", "--base", later)
        self.assertEqual(rc, 1, out)
        self.assertIn("names tensor/assignments.ml (line 3), src/lib/present.ml/ (line 3) on a", out)
        self.assertNotIn("later.ml", out, "present at the later base")
        self.assert_made_nothing(out)
        self.write("tasks/t42.md", "# Task @@T@@: @@ISSUE@@\n\nMain files: `src/lib/present.ml`, `src/lib/`,"
                                   " `src/lib/made.ml` (new), `present.ml`.\n")
        with self.world():
            rc, out, err = self.prep("t42", "--base", base)
        self.assertEqual(rc, 0, out + err)

    def test_the_wave_directorys_project_part_wins_and_a_missing_one_refuses(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        self.rewave(vars={"COORDINATOR": "local_1", "MAIN": "main"})
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("a part names @@PROJECT@@, and neither", out)
        self.assert_made_nothing(out)
        self.rewave(vars={"COORDINATOR": "local_1", "MAIN": "main"}, project_part="docs/absent.md")
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn("the project part docs/absent.md cannot be read in", out)
        self.assert_made_nothing(out)
        self.write("project.md", "## The wave's own project part, @@T@@\n")
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("## The wave's own project part, t42\n", self.brief())

    def test_the_wave_directorys_common_parts_win_over_the_shipped_ones(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        # The wave directory's common parts win, one by one, over the kind's shipped parts and the
        # shared ones; a part it lacks is still the shipped one.
        os.makedirs(os.path.join(self.wavedir, "common"))
        for name in waveprep.OWN:
            self.write(f"common/{name}", f"## The wave's own {name} for @@WORKER@@\n")
        self.write("common/startup.md", "## Startup, as this wave words it\n")
        self.rewave(kind="claude", transport="cli", vars={"COORDINATOR": "local_1", "MAIN": "main"},
                    project_part="docs/absent.md")
        self.write("project.md", "## The project\n")
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        brief = self.brief()
        self.assertTrue(brief.startswith("## The wave's own who.md for w1-42\n\n- Repository: `o/staging`"), brief[:120])
        self.assertIn("## Startup, as this wave words it\n\n## The task\n", brief)
        self.assertNotIn("## Startup (first thing", brief)
        self.assertIn("## The wave's own blocking.md for w1-42\n\n## The wave's own context.md for w1-42\n\n## Landing: ship-pr\n", brief)
        self.assertNotIn("## The review checkpoint", brief, "a wave file with no review asks for none")

    def test_a_part_neither_the_wave_nor_the_repository_has_refuses(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        self.rewave(kind="claude", transport="cli")
        # Every kind ships its own parts, so a tree that ships only shared/ stands in for a kind without.
        templates = os.path.join(self.dir, "templates")
        shutil.copytree(os.path.join(waveprep.TEMPLATES, "shared"), os.path.join(templates, "shared"))
        with self.world(), mock.patch.object(waveprep, "TEMPLATES", templates):
            rc, out, _ = self.prep("t42", "--base", "main")
            shipped = waveprep.shipped_dir("claude", True)
        self.assertEqual(rc, 1)
        self.assertIn(f"WAVE PREP REFUSED t42: the common part who.md exists nowhere: not {self.wavedir}/common.md (the whole of"
                      f" them), nor {self.wavedir}/common/who.md, nor {shipped}/who.md, nor"
                      f" {templates}/shared/who.md", out)
        self.assert_made_nothing(out)
        self.write("common.md", "C\n")
        os.unlink(os.path.join(self.wavedir, "legs.md"))
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main", "--legs", "gpu-box")
        self.assertEqual(rc, 1)
        self.assertIn(f"the template part {self.wavedir}/legs.md does not exist", out)
        self.assertNotIn("nor the shipped", out, "the repository ships no legs part")
        self.assert_made_nothing(out)

    def test_acceptance_measurement_persists_in_manifest_and_board_and_requires_reviewer(self) -> None:
        for bad in ("standard", ""):
            rc, _, err = self.prep("t42", "--base", "main", "--acceptance", bad)
            self.assertEqual(rc, 2)
            self.assertIn("--acceptance is one of measurement", err)
        # Wave has no review configured yet: --acceptance measurement must refuse.
        rc, _, err = self.prep("t42", "--base", "main", "--acceptance", "measurement")
        self.assertEqual(rc, 2)
        self.assertIn("--acceptance measurement needs a configured reviewer", err)
        # With review configured: manifest, board, and rendered brief carry acceptance=measurement.
        os.unlink(os.path.join(self.wavedir, "common.md"))
        self.write("project.md", "## Project\n")
        self.rewave(review={"kind": "claude", "model": "opus", "label": "Claude Opus 5.5"}, vars={"COORDINATOR": "s", "MAIN": "main"})
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--acceptance", "measurement")
        self.assertEqual(rc, 0, out + err)
        with open(os.path.join(self.wavedir, "prep", "t42.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest.get("acceptance"), "measurement")
        self.assertNotIn("acceptance", manifest["launch"])
        board = [c for c in self.shim_calls if c[:2] == ["board", "set"]]
        self.assertIn("acceptance=measurement", board[-1])
        self.assertIn("Task acceptance mode: `measurement`.", self.brief())
        # Control: a task without --acceptance gets neither.
        self.write("tasks/t43.md", "## Task @@T@@\n")
        self.shim_calls.clear()
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main")
        self.assertEqual(rc, 0, out + err)
        with open(os.path.join(self.wavedir, "prep", "t43.json"), encoding="utf-8") as f:
            self.assertNotIn("acceptance", json.load(f))
        board = [c for c in self.shim_calls if c[:2] == ["board", "set"]]
        self.assertFalse(any(word.startswith("acceptance=") for word in board[-1]))
        with open(os.path.join(self.wavedir, "briefs", "brief-t43.md"), encoding="utf-8") as f:
            self.assertIn("Task acceptance mode: `standard`.", f.read())


if __name__ == "__main__":
    unittest.main()

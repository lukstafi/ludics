"""ludics.fleetworker.wave, wavebrief, waveprep, waveloop: the coordinator kit (ludics#1047). The
shell suite's "wave kit" section drives the verbs end to end through fleet-worker.sh."""

import contextlib
import dataclasses
import fcntl
import glob
import io
import json
import os
import re
import shutil
import shlex
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Generator, Sequence
from datetime import datetime, timezone
from typing import Any
from unittest import mock

from ludics import agy, cli, proc
from ludics.fleetworker import assign, boardstore, execution, farside, farsideclose, gate, handoff, placement, preflight, registry, revision, slot, stalltree, takeover, tally, tiprun, wave, wavedecide, wavedefaults, wavedrive, wavelaunch, waveloop, waveprep, wavereview, waveunprep, workers
from ludics.fleetworker.boardstore import NO_BOARD_EXIT
from ludics.fleetworker.supervision import cap_line, confirms_line, converge_line, converge_note, listed_line
from ludics.fleetworker.config import SHORT_BOUND, Config, load_config
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.fleetworker.wavebrief import Part, cmd_render, render
from ludics.peerplan import transcript
from ludics.prreview.state import PR_FEED_FILTER
from ludics.fleetworker.board import payload_of as board_payload_of
from ludics.tests.fake import Answer, FakeTool, When
from ludics.tests.test_fleetworker_assign import check_real_steps_refused, refuse_real_steps
from ludics.tests.test_fleetworker_registry import registry_call, supply_facts

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "issue-wave", "scripts", "fleet-worker.sh")
A, B, C = "a" * 40, "b" * 40, "c" * 40


def setUpModule() -> None:
    refuse_real_steps()


def captured(fn: Any, *args: Any) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = fn(*args)
        except cli.Exit as exc:
            rc = exc.rc
            err.write(exc.message)
    return rc, out.getvalue(), err.getvalue()


class Render(unittest.TestCase):
    def test_every_part_is_substituted_literally_in_one_pass(self) -> None:
        got = render([Part("a", "x @@T@@ in @@WT@@\n\n"), Part("b", "task @@T@@ `$(rm)` @@ -1 +1 @@ @@x@@\n")],
                     {"T": "t1", "WT": "/w|t & \\1"})
        self.assertEqual(got, "x t1 in /w|t & \\1\n\ntask t1 `$(rm)` @@ -1 +1 @@ @@x@@\n")

    def test_an_unrendered_placeholder_refuses_naming_its_part_and_line(self) -> None:
        got = render([Part("common.md", "ok\nsee @@WT@@ and @@MISSING@@\n")], {"WT": "/w"})
        self.assertEqual(got, ["common.md:2: @@MISSING@@ is not rendered (no value for MISSING)"])

    def test_a_value_holding_a_placeholder_refuses(self) -> None:
        got = render([Part("p", "@@A@@")], {"A": "@@B@@", "B": "x"})
        self.assertIsInstance(got, list)
        self.assertIn("holds the placeholder @@B@@", " ".join(got))

    def test_the_verb_writes_nothing_on_a_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            part, out = os.path.join(d, "p.md"), os.path.join(d, "brief.md")
            with open(part, "w") as f:
                f.write("hello @@WHO@@ @@WHERE@@\n")
            rc, _, err = captured(cmd_render, ["--set", "WHO=you", "--out", out, part])
            self.assertEqual(rc, 1)
            self.assertIn("WAVE RENDER REFUSED: " + part + ":1: @@WHERE@@ is not rendered", err)
            self.assertFalse(os.path.exists(out))
            rc, said, _ = captured(cmd_render, ["--set", "WHO=you", "--set", "WHERE=here", "--out", out, part])
            self.assertEqual(rc, 0, said)
            with open(out) as f:
                self.assertEqual(f.read(), "hello you here\n")
            rc, _, err = captured(cmd_render, ["--set", "WHO=a", "--set", "WHO=b", part])
            self.assertEqual(rc, 1)
            self.assertIn("WHO is given twice", err)


def wave_data(d: str, **more: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "wave": "wv", "repository": "o/staging", "issue_repository": "o/up", "checkout": os.path.join(d, "repo"),
        "worker_prefix": "w1", "agent_host": "mac", "transport": "subagent", "kind": "claude",
        "standing_purpose": "standing iteration for @@T@@",
        "vars": {"COORD": "session-1"},
        "legs": {"gpu-box": {"checkout": "/home/u/repo", "suffix": "gpu", "purpose": "GPU @@BACKEND@@ for @@T@@",
                             "vars": {"BACKEND": "cuda"}}},
        "loops": {"cc": {"box": "rog", "purpose": "cc integration loop", "checkout": "/home/u/integ", "tip": "master",
                         "command": ["tools/run", "all"], "cpu": True, "integration": True, "poll": 5}},
    }
    data.update(more)
    return data


SPLIT = {"by": "issue-number", "odd": "sol", "even": "neon"}
ARMS = {"profiles": {"sol": {"transport": "cli", "kind": "codex"}, "neon": {"transport": "cli", "kind": "gemini"}}}


class WaveFile(unittest.TestCase):
    def test_the_file_is_a_fail_closed_allowlist(self) -> None:
        good = wave_data("/tmp/x")
        parsed = wave.parse_wave("/tmp/x/wave.json", good)
        self.assertEqual((parsed.directory, parsed.issue_repository, parsed.loops["cc"].poll), ("/tmp/x", "o/up", 5))
        self.assertEqual(wave.parse_wave("/tmp/x/wave.json", {**good, "project_part": ".github/wave-brief.md"}).project_part,
                         ".github/wave-brief.md")
        named = wave.parse_wave("/tmp/x/wave.json", {**good, **ARMS, "split": SPLIT})
        self.assertEqual((named.split, named.split_arms), ("issue-number", {"odd": "sol", "even": "neon"}))
        for transport in ("subagent", "app", "cli"):
            self.assertEqual(wave.parse_wave("/tmp/x/wave.json", {**good, "transport": transport}).transport, transport)
        older = wave.parse_wave("/tmp/x/wave.json", {**good, "split": "issue-number"})
        self.assertEqual((older.split, older.split_arms), ("issue-number", {}), "the text form names no profile")
        cases: list[tuple[dict[str, Any], str]] = [({**good, "extra": 1}, "unknown key"), ({k: v for k, v in good.items() if k != "kind"}, "lacks kind"),
                             ({**good, "kind": "gpt"}, "one of claude, codex, gemini"), ({**good, "vars": {"WT": "x"}}, "gives itself"),
                             ({**good, "checkout": "rel"}, "absolute"), ({**good, "legs": {"b": {"checkout": "/c"}}}, "lacks"),
                             ({**good, "loops": {"cc": {**good["loops"]["cc"], "command": []}}}, "argv words"),
                             ({**good, "legs": {**good["legs"], "other-box": {**good["legs"]["gpu-box"], "checkout": "/o"}}},
                              'legs.other-box.suffix "gpu" is another leg\'s, or the reserved name base'),
                             ({**good, "legs": {"gpu-box": {**good["legs"]["gpu-box"], "suffix": "base"}}}, "the reserved name base"),
                             ({**good, "loops": {"cc": {**good["loops"]["cc"], "poll": True}}}, "poll"),
                             ({**good, "vars": {"CHECKOUT": "x"}}, "gives itself"),
                             ({**good, "split": "by-tier"}, '.split must be "issue-number"'),
                             ({**good, "split": None}, ".split must be one non-empty line"),
                             ({**good, **ARMS, "split": {**SPLIT, "by": "by-tier"}}, '.split.by must be "issue-number"'),
                             ({**good, **ARMS, "split": {**SPLIT, "weights": [2, 1]}}, "split has unknown key(s) weights"),
                             ({**good, **ARMS, "split": {"by": "issue-number", "odd": "sol"}}, "split lacks even"),
                             ({**good, **ARMS, "split": {**SPLIT, "even": "opus"}}, 'split.even names "opus", which is none of'),
                             ({**good, "split": SPLIT}, 'split.odd names "sol", which is none of'),
                             ({**good, **ARMS, "split": {**SPLIT, "even": "sol"}}, 'names one profile, "sol", for both arms'),
                             ({**good, "project_part": "/abs/brief.md"}, "relative to the checkout"),
                             ({**good, "project_part": "docs/../../brief.md"}, "no .. component"),
                             ({**good, "transport": "cll"}, '.transport must be one of subagent, app, cli, not "cll"'),
                             ({**good, "transport": "coordinator"}, '.transport must be one of subagent, app, cli, not "coordinator"')]
        for broken, word in cases:
            with self.subTest(word):
                with self.assertRaises(ValueError) as caught:
                    wave.parse_wave("/tmp/x/wave.json", broken)
                self.assertIn(word, str(caught.exception))


def placed(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    """A row's placements as the store keeps them (boardstore's THE PLACEMENTS, ludics#1558)."""
    return [{"box": box, "path": path} for box, path in pairs]


def placed_in(call: list[str], key: str = "placements") -> list[dict[str, str]] | None:
    """The placements one captured ``board set`` call adds (or, with ``key="unconfirmed_placements"``,
    marks unconfirmed), decoded here (never by the production emitter): that word's JSON, None when
    the call has none; a ``farside=``, a ``replace_placements=`` or a repeated word fails the test."""
    assert not any(w.startswith(("farside=", "replace_placements=")) for w in call), call
    words = [w for w in call if w.startswith(f"{key}=")]
    assert len(words) <= 1, call
    return json.loads(words[0].partition("=")[2]) if words else None


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


class WaveDirCase(unittest.TestCase):
    """A scratch project checkout with its origin, a wave directory and its wave file."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = self.dir = os.path.realpath(self.tmp.name)
        repo = os.path.join(d, "repo")
        git("init", "-q", "-b", "main", "--bare", os.path.join(d, "origin.git"))
        git("init", "-q", "-b", "main", repo)
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init")
        git("-C", repo, "remote", "add", "origin", os.path.join(d, "origin.git"))
        git("-C", repo, "push", "-q", "origin", "main")
        self.base = git("-C", repo, "rev-parse", "HEAD")
        self.wavedir = os.path.join(d, "state", "wv")
        os.makedirs(os.path.join(self.wavedir, "tasks"))
        self.path = os.path.join(self.wavedir, "wave.json")
        with open(self.path, "w") as f:
            json.dump(wave_data(d), f)
        self.write("common.md", "Worker @@WORKER@@ of @@WAVE@@ (@@COORD@@): @@WT@@ on @@BR@@ at @@BASE@@, scratch @@SCR@@\n")
        self.write("tasks/t42.md", "# Task @@T@@: @@ISSUE@@\n")
        self.write("tasks/p8.md", "# Post task @@T@@ from @@SOURCE@@\n")
        self.write("legs.md", "## Legs\n@@LEGLINES@@\n")
        self.write("leg.md", "- @@LEG@@ (@@BACKEND@@): @@LEG_ID@@ at @@LEG_WT@@ from @@LEG_CHECKOUT@@\n")
        self.write("planning-paired+critique.md", "Plan first (@@MODE@@).\n")
        self.cfg = load_config(SCRIPT, {"HOME": d, "ISSUE_WAVE_STATE": os.path.join(d, "state")})
        self.shim_calls: list[list[str]] = []
        self.shim_rc: dict[str, int] = {}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, name: str, text: str) -> None:
        with open(os.path.join(self.wavedir, name), "w") as f:
            f.write(text)

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        self.shim_calls.append(argv[1:])
        return Done(self.shim_rc.get(" ".join(argv[1:3]), 0), "")


class CoordinatorPreflight(WaveDirCase):
    ok = Answer(stdout='{"type":"result","is_error":false,"result":"ok"}')

    def probe(self, *args: str, box: str = "mac") -> tuple[int, str, str]:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "mac", "FLEET_PROBE_TIMEOUT": "1"})
        return captured(preflight.cmd_preflight, cfg, [box, "--planner", self.path, *args])

    def test_default_planner_critic_and_wave_reviewer_each_get_a_headless_turn(self) -> None:
        self.write("wave.json", json.dumps(wave_data(self.dir, review={"kind": "claude", "model": "opus"})))
        with FakeTool("claude") as claude, FakeTool("codex") as codex:
            claude.route(
                (When(prefix=("-p", "--model", "fable"), has=("high", "json")), self.ok),
                (When(prefix=("-p", "--model", "opus"), has=("json",)), self.ok),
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
                    ["-p", "--model", "opus", "--output-format", "json",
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

    def test_partial_planning_by_kind_still_probes_fallback_for_uncovered_worker_kind(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, transport="subagent", kind="gemini",
            profiles={"sol": {"transport": "cli", "kind": "codex"}},
            planning={"by_kind": {"gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"}}}},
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
            rc, out, err = self.probe("--mode", "paired+critique", "--critic-model", "opus", "--critic-effort", "medium")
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
            rc, out, err = self.probe("--mode", "paired")
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("claude headless probe timed out after 1s", err)
            self.assertNotIn("claude auth login", err)

    def test_success_text_and_unrelated_failure_fields_are_outside_auth_check(self) -> None:
        with FakeTool("claude") as claude:
            claude.script(Answer(stdout='{"is_error":false,"result":"not logged in"}'),
                          Answer(1, '{"is_error":true,"result":"service down","session_id":"invalid api key"}'))
            self.assertEqual(self.probe("--mode", "paired")[0], 0)
            rc, _, err = self.probe("--mode", "paired")
            self.assertEqual(rc, 1)
            self.assertIn("no successful headless result", err)
            self.assertNotIn("claude auth login", err)

    def test_no_roles_no_cli_and_no_remote_probe(self) -> None:
        with FakeTool("claude") as claude:
            self.assertEqual(self.probe(), (0, "", ""))
            self.assertEqual(self.probe("--mode", "paired", box="other")[0], 2)
            self.assertEqual(claude.calls(), [])
        with mock.patch.dict(os.environ, {"PATH": self.dir}):
            self.assertEqual(self.probe("--mode", "paired"), (0, "PREFLIGHT SKIP mac planner (claude fable):"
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

    def test_profile_critic_overrides_are_probed_under_paired_critique(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir,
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

    def test_the_shipped_planning_part_stands_in_for_no_native_codex_or_claude_cli_worker(self) -> None:
        for more in ({"kind": "codex"}, {"kind": "claude", "transport": "cli"}):
            with self.subTest(**more):
                self.rewave(**more)
                with self.world():
                    rc, out, _ = self.prep("t42", "--base", "main", "--mode", "paired")
                self.assertEqual(rc, 1, out)
                self.assertIn(f"WAVE PREP REFUSED t42: the template part {self.wavedir}/planning-paired.md does not exist", out)
                self.assertNotIn("nor the shipped", out)
                self.assert_made_nothing(out)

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

    def test_a_kind_with_no_shipped_directory_takes_its_own_parts_from_the_wave(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        # A kind with no shipped directory takes its own parts from the wave directory, one by one,
        # and the shared ones from the repository; a wave directory's part wins over a shipped one.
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
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main")
        self.assertEqual(rc, 1)
        self.assertIn(f"WAVE PREP REFUSED t42: the common part who.md exists nowhere: not {self.wavedir}/common.md (the whole of"
                      f" them), nor {self.wavedir}/common/who.md, nor {waveprep.shipped_dir('claude', True)}/who.md, nor"
                      f" {waveprep.TEMPLATES}/shared/who.md", out)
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


MIXED = {"profiles": {"sol": {"transport": "cli", "kind": "codex", "model": "gpt-6.1-sol", "effort": "medium"},
                      "opus": {"transport": "subagent", "kind": "claude"}},
         "hosts": {"far": {"checkout": "/home/u/repo", "scratch": "/home/u/wave-scratch"}}}


class WorkerDefaults(unittest.TestCase):
    """``wave defaults``: the site's fragment per coordinator kind, and a project's override of it."""

    SITE: dict[str, Any] = {
        "claude": {"transport": "subagent", "kind": "claude", "split": SPLIT, **ARMS,
                   "review": {"kind": "claude", "model": "opus"}},
        "codex": {"transport": "subagent", "kind": "codex"},
        "gemini": {"transport": "subagent", "kind": "gemini"},
    }

    def with_projects(self, projects: Any) -> dict[str, Any]:
        return {**self.SITE, "projects": projects}

    def defaults(self, data: Any, *args: str) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "worker-defaults.json")
            with open(path, "w") as f:
                json.dump(data, f)
            return captured(wavedefaults.cmd_defaults, None, list(args), path)

    def test_the_shipped_file_resolves_to_wave_file_fragments(self) -> None:
        data = wavedefaults.load_defaults()
        for kind in wave.KINDS:
            with self.subTest(kind=kind):
                fragment, overridden = wavedefaults.resolve(data, kind)
                self.assertEqual((fragment["transport"], fragment["kind"], overridden), ("subagent", kind, []),
                                 "the wave's own worker is the coordinator's native one")
        site, _ = wavedefaults.resolve(data, "claude", "no-such-project")
        self.assertEqual(site, wavedefaults.resolve(data, "claude")[0], "a project with no override gets the site's fragment")
        ludics, overridden = wavedefaults.resolve(data, "claude", "ludics")
        self.assertEqual(overridden, ["profiles", "review", "planning"])
        self.assertTrue("profiles" in site and "profiles" not in ludics, "this repository's waves run the wave's own native worker")
        for kind in wave.KINDS:
            with self.subTest(kind=kind):
                fragment, _ = wavedefaults.resolve(data, kind)
                self.assertNotIn("split", fragment, "an A/B split is the user's choice, never a default")
                self.assertTrue({"light", "strong"} <= set(fragment["profiles"]), "the site's workers follow the tier")

    def test_an_override_replaces_a_key_whole_and_null_removes_it(self) -> None:
        data = wavedefaults.parse_defaults(self.with_projects({"p": {"claude": {
            "split": None, "profiles": {"astra": {"transport": "cli", "kind": "codex"}}, "planning": {"critic": {"model": "opus"}}}}}))
        fragment, overridden = wavedefaults.resolve(data, "claude", "p")
        self.assertEqual(fragment, {"transport": "subagent", "kind": "claude", "profiles": {"astra": {"transport": "cli", "kind": "codex"}},
                                    "review": {"kind": "claude", "model": "opus"}, "planning": {"critic": {"model": "opus"}}},
                         "profiles is replaced, not merged; split is gone; review is the site's; planning is added")
        self.assertEqual(list(fragment), [key for key in wavedefaults.FRAGMENT_KEYS if key in fragment])
        self.assertEqual(overridden, ["profiles", "split", "planning"])
        self.assertEqual(wavedefaults.resolve(data, "gemini", "p"), (self.SITE["gemini"], []), "another kind of that project is untouched")
        self.assertEqual(data["claude"], self.SITE["claude"], "resolving changes nothing in the file's own fragment")

    def test_the_file_is_a_fail_closed_allowlist(self) -> None:
        site = self.SITE
        cases: list[tuple[Any, str]] = [
            ([], "the defaults file must be an object"),
            ({**site, "default": {}}, "unknown key(s) default (it takes claude, codex, gemini, projects)"),
            ({k: v for k, v in site.items() if k != "codex"}, "the defaults file lacks codex"),
            ({**site, "codex": {"kind": "codex"}}, "codex lacks transport"),
            ({**site, "codex": {**site["codex"], "hosts": {}}}, "codex has unknown key(s) hosts"),
            ({**site, "codex": {**site["codex"], "review": None}}, "codex has a null value"),
            ({**site, "codex": {**site["codex"], "review": {"kind": "codex"}}}, "codex is no part of a wave file: review lacks model"),
            (self.with_projects([]), "projects must be an object"),
            (self.with_projects({"a b": {}}), 'projects names "a b"'),
            (self.with_projects({"p": {"gpt": {"split": None}}}), 'projects.p names "gpt", which is none of claude, codex, gemini'),
            (self.with_projects({"p": {"claude": {}}}), "projects.p.claude overrides nothing"),
            (self.with_projects({"p": {"claude": {"wave": "w"}}}), "projects.p.claude has unknown key(s) wave"),
            (self.with_projects({"p": {"claude": {"profiles": None}}}),
             'claude under projects.p is no part of a wave file: the wave file.split.odd names "sol", which is none of'),
            (self.with_projects({"p": {"codex": {"kind": None}}}), "codex under projects.p is no part of a wave file: the wave file lacks kind"),
            ({**site, "codex": {**site["codex"], "transport": "app"}}, 'codex: its own worker has transport "app", none of subagent, cli'),
            (self.with_projects({"p": {"gemini": {"transport": "cll"}}}),
             'gemini under projects.p is no part of a wave file: the wave file.transport must be one of subagent, app, cli, not "cll"'),
            (self.with_projects({"p": {"claude": {"kind": "codex"}}}),
             "claude under projects.p: its own worker is a native codex worker, which a claude coordinator cannot spawn"),
            (self.with_projects({"p": {"gemini": {"profiles": {"sol": {"transport": "subagent", "kind": "codex"}}}}}),
             "gemini under projects.p: profiles.sol is a native codex worker, which a gemini coordinator cannot spawn"),
        ]
        for data, word in cases:
            with self.subTest(word=word):
                with self.assertRaises(ValueError) as caught:
                    wavedefaults.parse_defaults(data)
                self.assertIn(word, str(caught.exception))
                rc, out, err = self.defaults(data, "gemini")
                self.assertEqual((rc, out), (2, ""), "a file wrong anywhere prints no fragment, whichever kind was asked for")
                self.assertIn(word, err)

    def test_the_verb_prints_the_fragment_alone_and_says_what_applied(self) -> None:
        data = self.with_projects({"p": {"claude": {"split": None, "profiles": None}}})
        rc, out, err = self.defaults(data, "claude", "--project", "p")
        self.assertEqual((rc, json.loads(out)), (0, {"transport": "subagent", "kind": "claude", "review": {"kind": "claude", "model": "opus"}}))
        self.assertEqual(err, "WAVE DEFAULTS claude: project p overrides profiles, split\n")
        self.assertEqual(self.defaults(data, "--project", "p", "claude")[:2], (rc, out), "the option may lead")
        rc, out, err = self.defaults(data, "claude", "--project", "q")
        self.assertEqual((rc, json.loads(out), err), (0, self.SITE["claude"], "WAVE DEFAULTS claude: no override for project q\n"))
        rc, out, err = self.defaults(data, "codex")
        self.assertEqual((rc, json.loads(out), err), (0, self.SITE["codex"], "WAVE DEFAULTS codex: the site's fragment\n"))
        for args, word in (((), "name the coordinator's kind"), (("claude", "codex"), "name the coordinator's kind"),
                           (("claude", "--project"), "name the coordinator's kind"), (("gpt",), 'not "gpt"'),
                           (("claude", "--project", "a b"), '--project "a b" does not match')):
            with self.subTest(args=args):
                rc, out, err = self.defaults(data, *args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(word, err)
        rc, out, err = captured(wavedefaults.cmd_defaults, None, ["claude"], "/nonexistent/worker-defaults.json")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("is not a readable JSON defaults file", err)

    def test_a_key_given_twice_is_refused_not_resolved_to_the_last(self) -> None:
        """JSON keeps the last of two equal keys: a second entry for a project would drop the first's override."""
        twice = json.dumps(self.with_projects({"p": {"claude": {"split": None, "profiles": None}}}))[:-2] + ', "p": {"codex": {"review": null}}}}'
        self.assertEqual(list(json.loads(twice)["projects"]["p"]), ["codex"], "what the plain reader would have kept")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "worker-defaults.json")
            with open(path, "w") as f:
                f.write(twice)
            rc, out, err = captured(wavedefaults.cmd_defaults, None, ["claude", "--project", "p"], path)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn('the key "p" is given twice in one object', err)


class MixedWave(WaveDirCase):
    """A mixed wave: a task takes a profile and a host, and a CLI task is prepared, then launched."""

    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"}, **MIXED), f)
        self.write("tasks/t43.md", "# Task @@T@@: @@ISSUE@@\n")
        self.launch = Done(0, "preflight ok\nLAUNCHED far/w1-42 kind=codex session= model=gpt-6.1-sol cwd=/home/u/repo-worktrees/w1-42 stream=/s\n")
        self.result: dict[str, Any] | None = dict(worker="w1-42", host="far", session="sid", worktree="/home/u/repo-worktrees/w1-42")
        self.launch_status: dict[str, Any] | None = None
        self.far_calls: list[list[str]] = []
        self.far_state = Done(0, "worktree=absent\n")
        # wavelaunch.py's THE BATCH: per worker, the (exit, outcome) its launch's --status records, or
        # None for no status file; the batch's own exit; each batch file's launches.
        self.batch_said: dict[str, tuple[int, str] | None] = {}
        self.batch_rc = 0
        # Per worker, whether its --result-file is written (default: when its status says started).
        self.batch_result: dict[str, bool] = {}
        self.batches: list[list[list[str]]] = []

    def launch_run(self, argv: list[str], **_: Any) -> Done:
        if argv[1:3] == ["launch", "--batch"]:
            return self.batch_run(argv)
        self.shim_calls.append(argv[1:])
        if argv[1] == "launch" and self.result is not None and "--result-file" in argv:
            with open(argv[argv.index("--result-file") + 1], "w") as output:
                json.dump(self.result, output)
        if argv[1] == "launch" and self.launch_status is not None and "--status" in argv:
            with open(argv[argv.index("--status") + 1], "w") as output:
                json.dump(self.launch_status, output)
        return self.launch if argv[1] == "launch" else Done(self.shim_rc.get(" ".join(argv[1:3]), 0), "")

    def batch_run(self, argv: list[str]) -> Done:
        """A ``launch --batch`` (workers.py's THE BATCH): each launch's status and result as ``batch_said`` says."""
        self.shim_calls.append(argv[1:])
        with open(argv[3], encoding="utf-8") as f:
            entries: list[list[str]] = json.load(f)
        self.batches.append(entries)
        for entry in entries:
            host, worker = entry[0], entry[1]
            said = self.batch_said.get(worker, (0, "started"))
            if said is not None:
                with open(entry[entry.index("--status") + 1], "w") as output:
                    json.dump({"exit": said[0], "host": host, "worker": worker, "outcome": said[1]}, output)
            if self.batch_result.get(worker, said == (0, "started")):
                with open(entry[entry.index("--result-file") + 1], "w") as output:
                    json.dump(dict(worker=worker, host=host, session="sid", worktree=f"/home/u/repo-worktrees/{worker}"), output)
        return Done(self.batch_rc, f"LAUNCH BATCH batch[{' '.join(f'{e[0]}/{e[1]}' for e in entries)}]\n")

    def far_run(self, _cfg: Any, box: str, script: str, args: list[str], **_: Any) -> Done:
        if "worktree=" in script:  # wave launch's read of the worktree path on the host
            return self.far_state
        self.far_calls.append([box, *args])
        return Done(0, "")

    @contextlib.contextmanager
    def world(self, prs: list[dict[str, Any]] | None = None) -> Generator[FakeTool]:
        with (FakeTool("gh") as gh,
              mock.patch.object(waveprep, "anchor_gate", return_value=0),
              mock.patch.object(waveprep, "listing", return_value=Done(0, "[]")),
              mock.patch.object(waveprep, "board_status", return_value=NO_BOARD_EXIT),
              mock.patch.object(waveprep, "run", side_effect=self.fake_run),
              mock.patch.object(wavelaunch, "run", side_effect=self.launch_run),
              mock.patch.object(wavelaunch, "run_on", side_effect=self.far_run)):
            gh.route((When(prefix=("pr", "list")), Answer(stdout=json.dumps(prs or []))),
                     (When(prefix=("api", "graphql"), text=("closedByPullRequestsReferences",)), Answer(stdout="[]")))
            yield gh

    def prep(self, *args: str) -> tuple[int, str, str]:
        return captured(waveprep.cmd_prep, self.cfg, [self.path, *args])

    def start(self, task: str = "t42", *extra: str) -> tuple[int, str, str]:
        return captured(wavelaunch.cmd_launch, self.cfg, [self.path, task, *extra])

    def manifest(self, task: str = "t42") -> dict[str, Any]:
        with open(os.path.join(self.wavedir, "prep", f"{task}.json")) as f:
            return json.load(f)

    def test_the_wave_file_takes_profiles_and_hosts_fail_closed(self) -> None:
        good = wave_data("/tmp/x", **MIXED)
        parsed = wave.parse_wave("/tmp/x/wave.json", good)
        self.assertEqual(parsed.profiles["sol"], wave.Profile("cli", "codex", "gpt-6.1-sol", "medium"))
        self.assertEqual((parsed.profiles["opus"].model, parsed.hosts["far"].scratch), ("", "/home/u/wave-scratch"))
        native_gem = wave.parse_wave("/tmp/x/wave.json", {**good, "transport": "subagent", "kind": "gemini",
                                                          "profiles": {"neon-nat": {"transport": "subagent", "kind": "gemini"}}})
        self.assertEqual((native_gem.transport, native_gem.kind), ("subagent", "gemini"))
        self.assertEqual(native_gem.profiles["neon-nat"], wave.Profile("subagent", "gemini", "", ""))
        for more, word in (({"profiles": {"x": {"transport": "app", "kind": "codex"}}}, "a transport of subagent or cli"),
                           ({"profiles": {"x": {"transport": "cli", "kind": "gpt"}}}, "a kind of claude or codex"),
                           ({"profiles": {"x": {"transport": "cli"}}}, "profiles.x lacks kind"),
                           ({"profiles": {"x": {"transport": "cli", "kind": "codex", "args": ["-m"]}}}, "unknown key"),
                           ({"profiles": {"x": {"transport": "cli", "kind": "codex", "model": "a;b"}}}, "does not match"),
                           ({"hosts": {"far": {"checkout": "/c"}}}, "hosts.far lacks scratch"),
                           ({"hosts": {"far": {"checkout": "rel", "scratch": "/s"}}}, "absolute"),
                           ({"hosts": {"far": {"checkout": "/c", "scratch": "/s", "home": "/h"}}}, "unknown key")):
            with self.assertRaises(ValueError) as caught:
                wave.parse_wave("/tmp/x/wave.json", {**good, **more})
            self.assertIn(word, str(caught.exception))

    def test_wave_review_by_kind_and_planning_config_parse_fail_closed(self) -> None:
        good = wave_data("/tmp/x", transport="subagent", kind="gemini",
                         review={"project_part": ".github/review-checkpoint.md", "timeout": 900,
                                 "by_kind": {"codex": {"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"},
                                             "gemini": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"}}},
                         planning={"by_kind": {"codex": {"planner": {"model": "gemini-4-neon-high"},
                                                         "critic": {"model": "gpt-6.3-astra", "effort": "high"}},
                                               "gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"},
                                                          "critic": {"model": "gemini-4-neon-high"}}}})
        parsed = wave.parse_wave("/tmp/x/wave.json", good)
        self.assertIsNone(parsed.review)
        self.assertTrue(parsed.has_review())
        self.assertEqual(parsed.review_for("codex"),
                         wave.Review("gemini", "gemini-4-neon-high", "Gemini 4 Neon", ".github/review-checkpoint.md", 900, ""))
        self.assertEqual(parsed.review_for("gemini"),
                         wave.Review("codex", "gpt-6.3-astra", "GPT-6.3 Astra", ".github/review-checkpoint.md", 900, "high"))
        self.assertIsNone(parsed.review_for("claude"))
        assert parsed.planning is not None
        self.assertEqual(parsed.planning.planner_for("codex"), wave.PlanningModel("gemini-4-neon-high", ""))
        self.assertEqual(parsed.planning.planner_for("gemini"), wave.PlanningModel("gpt-6.2-sol", "high"))
        self.assertEqual(parsed.planning.critic_for("gemini"), wave.PlanningModel("gemini-4-neon-high", ""))
        bad_cases: tuple[tuple[dict[str, Any], str], ...] = (
            ({"review": {"kind": "gemini", "model": "gemini-4-neon-high", "effort": "high"}}, "not used with gemini"),
            ({"review": {"by_kind": {"bogus": {"kind": "codex", "model": "gpt-6.3-astra"}}}}, "must be one of"),
            ({"review": {"by_kind": {}}}, "non-empty object"),
            ({"planning": {}}, "must name planner, critic, and/or by_kind"),
            ({"planning": {"planner": {"model": "gemini-4-neon-high", "effort": "high"}}}, "not used with a gemini model"),
            ({"planning": {"by_kind": {"codex": {}}}}, "must name planner and/or critic"),
        )
        for bad, word in bad_cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                wave.parse_wave("/tmp/x/wave.json", {**wave_data("/tmp/x"), **bad})
            self.assertIn(word, str(caught.exception))

    def test_profile_critic_parses_and_precedes_planning_by_kind_and_records_profile(self) -> None:
        data = wave_data(
            self.dir,
            profiles={
                "sol-opus": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high",
                             "critic": {"model": "opus", "effort": "high"}},
                "sol-plain": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "medium"},
            },
            planning={"by_kind": {"codex": {"critic": {"model": "gpt-6.3-astra", "effort": "high"}}}},
        )
        parsed = wave.parse_wave(os.path.join(self.dir, "wave.json"), data)
        self.assertEqual(parsed.profiles["sol-opus"].critic, wave.PlanningModel("opus", "high"))
        self.assertIsNone(parsed.profiles["sol-plain"].critic)
        self.assertEqual(parsed.critic_for("codex", "sol-opus"), wave.PlanningModel("opus", "high"))
        self.assertEqual(parsed.critic_for("codex", "sol-plain"), wave.PlanningModel("gpt-6.3-astra", "high"))
        self.assertEqual(parsed.critic_for("codex"), wave.PlanningModel("gpt-6.3-astra", "high"))
        self.assertEqual(parsed.all_profile_critics(), [("sol-opus", wave.PlanningModel("opus", "high"))])

        with self.assertRaises(ValueError) as bad_gem:
            wave.parse_wave("/tmp/x/wave.json", {
                **wave_data("/tmp/x"),
                "profiles": {"sol": {"transport": "cli", "kind": "codex",
                                     "critic": {"model": "gemini-4-neon-high", "effort": "high"}}},
            })
        self.assertIn("not used with a gemini model", str(bad_gem.exception))

        # wave prep records top-level profile without changing wavelaunch's launch record keys.
        self.write("wave.json", json.dumps(data))
        with self.world():
            rc, _, err = self.prep("t42", "--base", "main", "--profile", "sol-opus")
        self.assertEqual((rc, err), (0, ""))
        m = self.manifest("t42")
        self.assertEqual(m.get("profile"), "sol-opus")
        self.assertIsNotNone(wavelaunch.record_of(m["launch"]))

    def issue_number_split(self, split: Any = SPLIT) -> None:
        data = wave_data(self.dir, split=split, **MIXED)
        data["profiles"] = {**MIXED["profiles"], "neon": {"transport": "cli", "kind": "gemini"},
                            "sol-native": {"transport": "subagent", "kind": "codex"},
                            "astra": {"transport": "cli", "kind": "codex", "model": "gpt-6.1-astra", "effort": "medium"}}
        self.write("wave.json", json.dumps(data))
        self.write("tasks/t45.md", "# Task @@T@@: @@ISSUE@@\n")

    def test_issue_number_split_notes_an_odd_issue_in_the_neon_arm(self) -> None:
        self.issue_number_split()
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main", "--profile", "neon", "--tier", "D2")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("WAVE PREP t43: ready:", out)
        self.assertIn("WAVE PREP NOTE t43: 'o/up#43' is odd: the split assigns profile sol (codex). Prep used profile neon (gemini).", err)
        self.assertEqual(self.manifest("t43")["launch"]["kind"], "gemini")
        self.assertFalse(any(f.startswith("reassignment_reason=") for f in self.shim_calls[-1]))

    def test_issue_number_split_notes_an_even_issue_in_the_sol_arm(self) -> None:
        self.issue_number_split()
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "sol")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("WAVE PREP NOTE t42: 'o/up#42' is even: the split assigns profile neon (gemini). Prep used profile sol (codex).", err)

    def test_issue_number_split_uses_the_source_issue_and_accepts_a_matching_alias(self) -> None:
        self.issue_number_split()
        with self.world():
            rc, out, err = self.prep("p8", "--base", "main", "--source", "43", "--profile", "neon")
            self.assertEqual(rc, 0, out + err)
            self.assertIn("WAVE PREP NOTE p8: 'o/up#43' is odd: the split assigns profile sol (codex).", err)
            for task, profile in (("t43", "sol"), ("t45", "sol-native")):
                with self.subTest(profile=profile):
                    rc, out, err = self.prep(task, "--base", "main", "--profile", profile)
                    self.assertEqual(rc, 0, out + err)
                    self.assertNotIn("WAVE PREP NOTE", err, "the arm's own profile, and one of its kind naming no other model")

    def test_issue_number_split_notes_another_model_of_the_arms_kind(self) -> None:
        self.issue_number_split()
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main", "--profile", "astra")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("WAVE PREP NOTE t43: 'o/up#43' is odd: the split assigns profile sol (codex). Prep used profile astra (codex).", err)

    def test_issue_number_split_notes_the_other_arm_though_nothing_named_differs(self) -> None:
        """Two arms of one kind and model, one naming no effort: the other arm's profile is still off the arm."""
        data = wave_data(self.dir, split={"by": "issue-number", "odd": "sol", "even": "sol-plain"}, **MIXED)
        data["profiles"] = {**MIXED["profiles"], "sol-plain": {"transport": "cli", "kind": "codex", "model": "gpt-6.1-sol"}}
        self.write("wave.json", json.dumps(data))
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main", "--profile", "sol-plain")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("WAVE PREP NOTE t43: 'o/up#43' is odd: the split assigns profile sol (codex). Prep used profile sol-plain (codex).", err)

    def test_the_text_form_of_the_split_assigns_a_kind(self) -> None:
        self.issue_number_split("issue-number")
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main", "--profile", "neon")
            self.assertEqual(rc, 0, out + err)
            self.assertIn("WAVE PREP NOTE t43: 'o/up#43' is odd: the split assigns a codex worker. Prep used profile neon (gemini).", err)
            rc, out, err = self.prep("t45", "--base", "main", "--profile", "astra")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("WAVE PREP NOTE", err, "the text form reads the kind alone")

    def test_issue_number_split_records_a_reassignment_without_a_note(self) -> None:
        self.issue_number_split()
        reason = "Needs a host with a supported tool"
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main", "--profile", "neon", "--reassignment-reason", reason)
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("WAVE PREP NOTE", err)
        self.assertIn(f"reassignment_reason={reason}", self.shim_calls[-1])
        self.assertEqual(self.manifest("t43")["reassignment"],
                         {"wave": "wv", "reason": reason, "issue": "o/up#43", "source": "", "host": "mac", "transport": "cli",
                          "kind": "gemini", "model": "", "effort": ""})

    def test_reprep_rechecks_the_approval_against_its_own_wave_file(self) -> None:
        self.issue_number_split()
        approval = {"wave": "wv", "reason": "Needs this tool", "issue": "o/up#42", "source": "", "host": "far",
                    "transport": "cli", "kind": "codex", "model": "gpt-6.1-sol", "effort": "medium"}
        args = ["t42", "--base", "main", "--profile", "sol", "--host", "far", "--reassignment-approval"]
        with self.world():
            rc, out, err = self.prep(*args, json.dumps({**approval, "effort": "high"}))
            self.assertEqual(rc, 1, out + err)
            self.assertIn("the resolved inputs differ from the stored reassignment approval", out)
            self.assertEqual(self.shim_calls, [])
            rc, out, err = self.prep(*args, json.dumps(approval))
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.manifest()["reassignment"], approval)
        self.assertIn("reassignment_reason=Needs this tool", self.shim_calls[-1])

    def test_prep_refuses_a_wave_file_that_changed_under_the_driver(self) -> None:
        held = waveprep.launch_config(wave.load_wave(self.path, "prep"), "sol")
        args = ["t42", "--base", "main", "--profile", "sol", "--host", "far", "--driver-config"]
        with self.world():
            for key, value, said in (("agent_host", "mini", "\"mini\" in the driver's config and \"mac\" in the file"),
                                     ("profiles.sol.effort", "high", "\"high\" in the driver's config and \"medium\" in the file"),
                                     ("vars.MAIN", None, "absent in the driver's config and \"main\" in the file")):
                with self.subTest(key=key):
                    rc, out, err = self.prep(*args, json.dumps({**held, key: value}))
                    self.assertEqual(rc, waveprep.CONFIG_CHANGED, out + err)
                    self.assertEqual(out, f"WAVE PREP REFUSED t42: the wave file changed under the driver: {key} is {said}; nothing made\n")
            self.assertEqual(self.shim_calls, [], "nothing is read from the anchor or made")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "prep", "t42.json")))
            self.assertEqual(self.prep(*args, "[]")[0], 2, "a malformed object is a usage refusal")
            with open(self.path) as f:
                kept = f.read()
            with open(self.path, "w") as f:
                f.write("{")  # broken after the driver read it: the same refusal, never a usage exit the driver makes final
            rc, out, err = self.prep(*args, json.dumps(held))
            with open(self.path, "w") as f:
                f.write(kept)
            self.assertEqual(rc, waveprep.CONFIG_CHANGED, out + err)
            self.assertRegex(out, r"^WAVE PREP REFUSED t42: the wave file changed under the driver: the wave file cannot be read as a"
                                  r" wave file \(.+\); nothing made\n$")
            rc, out, err = self.prep(*args, json.dumps(held))
        self.assertEqual(rc, 0, out + err)
        self.assertIn("WAVE PREP t42: ready", out)

    def test_wave_without_a_split_has_no_issue_number_note(self) -> None:
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "sol")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("WAVE PREP NOTE", err)

    def test_a_cli_task_on_another_box_is_prepared_and_nothing_is_made_or_reserved(self) -> None:
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box", "--tier", "D1/D2")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("worktree /home/u/repo-worktrees/w1-42 branch codex/w1-42", out)
        self.assertIn("standing wv-t42-far-iterate wv-t42-gpu-box-iterate (a CLI worker on far, nothing made or reserved yet: wave launch starts it)", out)
        self.assertEqual([c[:2] for c in self.shim_calls], [["board", "set"]], "no execution run: launch reserves")
        self.assertFalse(os.path.lexists(os.path.join(self.dir, "repo-worktrees")), "no worktree is made here")
        self.assertFalse(os.path.lexists(os.path.join(self.wavedir, "scratch")), "the scratch is the box's")
        with open(os.path.join(self.wavedir, "reserve", "t42.json")) as f:
            own = json.load(f)
        self.assertEqual((own["request_id"], own["transport"], own["agent_host"], own["execution_host"], "checkout" in own),
                         ("wv-t42-far-iterate", "cli", "far", "far", False))
        with open(os.path.join(self.wavedir, "reserve", "t42-gpu.json")) as f:
            leg = json.load(f)
        self.assertEqual((leg["agent_host"], leg["execution_host"], leg["checkout"]), ("far", "gpu-box", "/home/u/repo-worktrees/w1-42-gpu"))
        with open(os.path.join(self.wavedir, "reserve", "t42-base.json")) as f:
            self.assertEqual(json.load(f), {"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far",
                                            "repository": "o/staging", "branch": "codex/w1-42", "issue": "o/up#42"})
        board = self.shim_calls[0]
        for want in ("transport=cli", "kind=codex", "agent_host=far", "exec_hosts=far,gpu-box", "brief_host=mac", "model=gpt-6.1-sol/medium",
                     "tier=D1/D2", "worktree=/home/u/repo-worktrees/w1-42", "runs=/home/u/wave-scratch/wv/t42/runs", "state=pending"):
            self.assertIn(want, board)
        with open(os.path.join(self.wavedir, "briefs", "brief-t42.md")) as f:
            self.assertIn("/home/u/repo-worktrees/w1-42 on codex/w1-42", f.read())
        launch = self.manifest()["launch"]
        self.assertEqual({k: launch[k] for k in ("wave", "repository", "main", "transport", "kind", "model", "effort", "host", "remote",
                                                 "host_checkout", "scratch", "worker", "branch", "base", "number", "issue_ref", "standing")},
                         {"wave": "wv", "repository": "o/staging", "main": "main", "transport": "cli", "kind": "codex", "model": "gpt-6.1-sol",
                          "effort": "medium", "host": "far", "remote": True, "host_checkout": "/home/u/repo",
                          "scratch": "/home/u/wave-scratch/wv/t42", "worker": "w1-42", "branch": "codex/w1-42", "base": self.base,
                          "number": "42", "issue_ref": "o/up#42", "standing": "wv-t42-far-iterate"})
        self.assertEqual(launch["legs"], [{"box": "gpu-box", "suffix": "gpu", "worktree": "/home/u/repo-worktrees/w1-42-gpu",
                                           "standing": "wv-t42-gpu-box-iterate"}])

    def test_a_cli_task_on_the_agent_host_keeps_the_local_reads_and_a_native_profile_is_made_as_ever(self) -> None:
        os.makedirs(os.path.join(self.dir, "repo-worktrees", "w1-42"))
        with self.world():
            rc, out, _ = self.prep("t42", "--base", "main", "--profile", "sol")
            self.assertEqual(rc, 1)
            self.assertIn("the worktree path", out)
            os.rmdir(os.path.join(self.dir, "repo-worktrees", "w1-42"))
            rc, out, _ = self.prep("t42", "--base", "main", "--profile", "sol")
            self.assertEqual(rc, 0, out)
            self.assertTrue(os.path.isdir(os.path.join(self.wavedir, "scratch", "t42", "runs")), "a local host's scratch is made")
            self.assertFalse(os.path.lexists(os.path.join(self.dir, "repo-worktrees", "w1-42")))
            board = [c for c in self.shim_calls if c[:2] == ["board", "set"]]
            self.assertEqual(len(board), 1)
            self.assertFalse(any(word.startswith("tier=") for word in board[0]), "a task prepared with no --tier has no tier= on its row")
            self.shim_calls.clear()
            rc, out, _ = self.prep("t43", "--base", "main", "--profile", "opus", "--tier", "D3")
            self.assertEqual(rc, 0, out)
            self.assertEqual([c[:2] for c in self.shim_calls], [["execution", "run"], ["board", "set"]])
            self.assertIn("tier=D3", self.shim_calls[1], "a native task's row takes its tier as a CLI task's does")
            self.assertEqual(git("-C", os.path.join(self.dir, "repo-worktrees", "w1-43"), "branch", "--show-current"), "claude/w1-43")

    def test_a_file_another_task_wrote_is_never_overwritten(self) -> None:
        """A task id that ends in a leg's suffix, or in -base, names another task's payload file."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            with open(os.path.join(self.wavedir, "reserve", "t42-gpu.json")) as f:
                leg = f.read()
            for task, name in (("t42-gpu", "reserve/t42-gpu.json"), ("t42-base", "reserve/t42-base.json")):
                self.shim_calls.clear()
                rc, out, _ = self.prep(task, "--source", "42", "--base", "main", "--profile", "sol")
                self.assertEqual((rc, self.shim_calls), (1, []), out)
                self.assertIn(f"WAVE PREP REFUSED {task}: {self.wavedir}/{name} exists, a file this prep would write", out)
                self.assertFalse(os.path.exists(os.path.join(self.wavedir, "prep", f"{task}.json")))
            with open(os.path.join(self.wavedir, "reserve", "t42-gpu.json")) as f:
                self.assertEqual(f.read(), leg, "t42's leg payload is the one its launch reserves")

    def test_a_cli_task_with_no_common_part_of_the_waves_gets_the_shipped_cli_brief(self) -> None:
        os.unlink(os.path.join(self.wavedir, "common.md"))
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORDINATOR": "session-1", "MAIN": "main"}, **MIXED), f)
        self.write("project.md", "## The project\n\nIts clone is @@CHECKOUT@@.\n")
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")
        self.assertEqual(rc, 0, out + err)
        with open(os.path.join(self.wavedir, "briefs", "brief-t42.md")) as f:
            brief = f.read()
        self.assertTrue(brief.startswith("## Who you are and where you work\n\nYou are a Codex CLI worker of wave `wv`, task `t42`"), brief[:120])
        self.assertIn("Its clone is /home/u/repo.", brief, "CHECKOUT is the clone on the worker's host")
        self.assertIn('cd "/home/u/repo-worktrees/w1-42" && ~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot', brief)
        self.assertIn("`wv-t42-far-iterate`", brief)
        self.assertNotIn("@@", brief)

    def test_scratch_parent_is_shared_on_the_workers_host(self) -> None:
        w = wave.load_wave(self.path, "prep")
        for host, parent in (("mac", os.path.join(self.wavedir, "scratch")),
                             ("far", "/home/u/wave-scratch/wv")):
            for task in ("t42", "t43"):
                with self.subTest(host=host, task=task):
                    prep = waveprep.Prep(w, task, task[1:], f"o/up#{task[1:]}", "", self.base,
                                         "none", [], set(), self.cfg.path(self.cfg.state), "sol", host)
                    text = waveprep.rendered(prep, [Part("lock", "@@SCR_PARENT@@/test-wake-lab.lock")],
                                             waveprep.values_of(prep))
                    self.assertEqual(text, parent + "/test-wake-lab.lock\n")
                    self.assertEqual(os.path.dirname(prep.scratch), parent)

    def test_wave_dir_is_refused_only_for_a_remote_workers_rendered_parts(self) -> None:
        w = wave.load_wave(self.path, "prep")
        for host in ("mac", "far"):
            prep = waveprep.Prep(w, "t42", "42", "o/up#42", "", self.base, "none", [], set(),
                                 self.cfg.path(self.cfg.state), "sol", host)
            unsafe = Part("project.md", "@@WAVE_DIR@@/scratch/lock")
            with self.subTest(host=host):
                if host == "mac":
                    self.assertEqual(waveprep.rendered(prep, [unsafe], waveprep.values_of(prep)),
                                     self.wavedir + "/scratch/lock\n")
                else:
                    with self.assertRaises(waveprep.Stop) as caught:
                        waveprep.rendered(prep, [unsafe], waveprep.values_of(prep))
                    self.assertIn("project.md names @@WAVE_DIR@@", caught.exception.line)
                    self.assertIn("far", caught.exception.line)
                    self.assertIn("mac", caught.exception.line)
                    self.assertEqual(waveprep.rendered(prep, [Part("safe", "literal /elsewhere/lock")],
                                                      waveprep.values_of(prep)), "literal /elsewhere/lock\n")

    def test_profile_and_host_usage(self) -> None:
        for args, why in ((["--profile", "astra"], "--profile names 'astra', which the wave file's profiles do not (it has: sol, opus)"),
                          (["--host", "far"], "--host far needs a cli transport: a subagent worker runs on the agent host, mac"),
                          (["--profile", "opus", "--host", "far"], "--host far needs a cli transport"),
                          (["--profile", "sol", "--host", "rog"], "--host names 'rog', which the wave file's hosts do not (it has: far)"),
                          (["--profile", "sol", "--host", "gpu-box", "--legs", "gpu-box"], "--host names 'gpu-box'"),
                          (["--tier", "D4"], "--tier is one of D1, D1/D2, D2, D2/D3, D3, not 'D4'"),
                          (["--tier", "2"], "--tier is one of"),
                          (["--tier", ""], "--tier is one of D1, D1/D2, D2, D2/D3, D3, not ''")):
            rc, _, err = self.prep("t42", "--base", "main", *args)
            self.assertEqual(rc, 2, args)
            self.assertIn(why, err)

    def test_launch_starts_the_worker_reserves_its_legs_and_sets_the_row(self) -> None:
        with self.world() as gh:
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            self.shim_calls.clear()
            rc, out, err = self.start()
            self.assertEqual(rc, 0, out + err)
            self.assertEqual([c[:2] for c in gh.calls()[-3:]], [["pr", "list"]] * 2 + [["api", "graphql"]],
                             "the rivals are read again")
            self.assertEqual(self.far_calls, [["far", "/home/u/wave-scratch/wv/t42/runs"]])
            launch, leg, board = self.shim_calls
            self.assertEqual(launch, ["launch", "far", "w1-42", "--target-repo", "o/staging", "--kind", "codex", "--brief",
                                      f"{self.wavedir}/briefs/brief-t42.md", "--repo", "/home/u/repo", "--branch", "codex/w1-42",
                                      "--base", self.base, "--base-branch", "main", "--standing", f"{self.wavedir}/reserve/t42.json",
                                      "--result-file", launch[launch.index("--result-file") + 1],
                                      "--status", launch[launch.index("--status") + 1],
                                      "--", "-m", "gpt-6.1-sol", "-c", "model_reasoning_effort=medium"])
            self.assertEqual(leg, ["execution", "run", f"{self.wavedir}/reserve/t42-gpu.json"])
            self.assertEqual(board[:-2], ["board", "set", "wv", "t42", "worktree=/home/u/repo-worktrees/w1-42", "state=launched",
                                          "standing=wv-t42-far-iterate wv-t42-gpu-box-iterate"])
            self.assertEqual(placed_in(board), placed(("far", "/home/u/repo-worktrees/w1-42")))
            self.assertEqual(placed_in(board, "confirmed_placements"), placed(("gpu-box", "/home/u/repo-worktrees/w1-42-gpu")))
            self.assertTrue(out.endswith("WAVE LAUNCH t42: launched far/w1-42 worktree /home/u/repo-worktrees/w1-42"
                                         " standing wv-t42-far-iterate wv-t42-gpu-box-iterate\n"), out)
            self.assertIn("LAUNCHED far/w1-42", out)
            self.assertEqual(self.manifest()["done"][-2:], ["ready", "launched far/w1-42"])
            self.shim_calls.clear()
            rc, out, _ = self.start()
            self.assertEqual((rc, self.shim_calls), (1, []))
            self.assertIn("records a launch already", out)

    def test_a_triage_owners_launch_admits_its_red_base_and_pins_its_halt(self) -> None:
        """waveprep.py's THE TRIAGE OWNER at the launch: prep's reason and halt, read off the record."""
        with self.world(), mock.patch.object(waveprep, "triage_gate", return_value=(0, "h1")):
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box",
                                       "--triage", "owner of red abc")[0], 0)
            self.shim_calls.clear()
            rc, out, err = self.start()
            self.assertEqual(rc, 0, out + err)
            launch, leg, _ = self.shim_calls
            cut = launch.index("--")
            self.assertEqual(launch[cut - 5:cut], ["--force", "--allow-red-base", "owner of red abc", "--triage-halt", "h1"])
            with open(leg[2]) as f:
                self.assertEqual(json.load(f)["triage_halt"], "h1", "the leg's standing payload carries the appointment")
        kept = self.manifest()
        path = os.path.join(self.wavedir, "prep", "t42.json")
        for damage in ({k: v for k, v in kept["launch"].items() if k != "triage_halt"}, {**kept["launch"], "triage": ""}):
            with self.subTest(damage=sorted(set(kept["launch"]) ^ set(damage))):
                with open(path, "w") as f:
                    json.dump({**kept, "launch": damage}, f)
                self.assertIsNone(wavelaunch.record_of(damage), "a triage owner's pair is both or neither, nonempty")

    def test_launch_beside_a_live_base_observer(self) -> None:
        # Use the real launch/gate/base path and observer lock; only GitHub and far-side
        # work are fixtures. The foreign live PID models a coordinator's base --wait.
        from ludics.prreview.budget import Budget
        from ludics.tests.test_prreview_base import FakeClock, base_run, runs, world

        with open(self.path) as f:
            data = json.load(f)
        data["repository"] = "o/r"
        with open(self.path, "w") as f:
            json.dump(data, f)
        with self.world():
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")
            self.assertEqual(rc, 0, out + err)
            record = self.manifest()["launch"]
            answers = world(record["base"], runs({"conclusion": "success", "head_sha": record["base"]}))
            clock = FakeClock()
            state = os.path.join(self.dir, "observer-state")
            class HolderClock:
                def time(self) -> float:
                    return clock.time()

                def now(self) -> int:
                    return clock.now()

                def sleep(self, seconds: float, /) -> None:
                    clock.sleep(seconds)

            holder = Budget(state, HolderClock(), pid=os.getppid())
            holder.base_claim("o/r", "main")
            reads: list[list[str]] = []

            def checker(_cfg: Any, argv: list[str]) -> tuple[int, str]:
                args = argv[argv.index("base") + 1:]
                reads.append(args)
                rc, out, err, _ = base_run(answers, args, clock=clock, state=state)
                return rc, out + err

            def far(_cfg: Any, _box: str, script: str, _args: list[str], **_kw: Any) -> Done:
                if farside.LAUNCH_FETCH in script:
                    return Done(0, record["base"])
                if farside.LAUNCH_STANDING_START in script:
                    return Done(0, json.dumps(self.result))
                return Done(0, json.dumps({"worktree": record["worktree"]}))

            def dispatch(argv: list[str], **kw: Any) -> Done:
                if argv[1] != "launch":
                    return self.launch_run(argv, **kw)
                rc, out, err = captured(workers.cmd_launch, self.cfg, argv[2:])
                return Done(rc, out + err)

            try:
                blocked, _, refusal, unread = base_run(answers, ["main", "--wait=1"], state=state)
                self.assertEqual(blocked, 2, refusal)
                self.assertEqual(unread.asked, [])
                with (mock.patch.object(wavelaunch, "run", side_effect=dispatch),
                      mock.patch.object(workers, "anchor_gate", return_value=0),
                      mock.patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
                      mock.patch.object(workers, "run_on", side_effect=far),
                      mock.patch.object(workers, "put_file", return_value=Done(0, "")),
                      mock.patch.object(workers.tiprun, "fleet_worker", return_value=0),
                      mock.patch.object(gate, "integration_records", return_value=""),
                      mock.patch.object(gate, "base_checker", side_effect=checker),
                      mock.patch.object(gate, "base_checker_read", return_value=record["base"])):
                    rc, out, err = self.start()
                self.assertEqual(rc, 0, out + err)
                self.assertIn("launched far/w1-42", out)
                self.assertEqual(len(reads), 1)
                self.assertIn("--snapshot", reads[0])
                self.assertEqual(clock.slept, [])
                blocked, _, refusal, _ = base_run(answers, ["main", "--wait=1"], state=state)
                self.assertEqual(blocked, 2, "launch must leave the coordinator's observer intact: " + refusal)
            finally:
                holder.release()

    def test_launch_refuses_a_prep_that_did_not_finish(self) -> None:
        with self.world():
            self.shim_rc = {"board set": 1}
            rc, out, _ = self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")
            self.assertEqual(rc, 1, out)
            self.assertIn("WAVE PREP FAILED t42 at board", out)
            self.shim_calls.clear()
            rc, out, _ = self.start()
            self.assertEqual((rc, self.shim_calls, self.far_calls), (1, [], []), out)
            self.assertIn("WAVE LAUNCH REFUSED t42: its prep did not finish", out)
            self.assertIn("not 'ready'", out)

    def test_a_launch_that_is_refused_makes_nothing_and_a_leg_or_row_that_fails_is_a_note(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            self.shim_calls.clear()
            self.launch = Done(1, "LAUNCH REFUSED far/w1-42: base red\n")
            rc, out, _ = self.start()
            self.assertEqual((rc, [c[0] for c in self.shim_calls]), (1, ["launch"]), out)
            self.assertIn("LAUNCH REFUSED far/w1-42: base red", out)
            self.assertNotIn("launched", " ".join(self.manifest()["done"]))
            self.result = None
            self.launch = Done(0, "LAUNCHED far/w1-42 kind=codex\n")
            rc, out, _ = self.start()
            self.assertEqual(rc, 4)
            self.assertIn("WAVE LAUNCH UNKNOWN t42: missing or invalid structured launch result", out)
            self.launch = Done(0, "LAUNCHED far/w1-42 kind=codex cwd=/home/u/repo-worktrees/w1-42 stream=/s\n")
            self.result = dict(worker="w1-42", host="far", session="sid", worktree="/home/u/repo-worktrees/w1-42")
            self.shim_rc = {"execution run": 1, "board set": 4}
            self.shim_calls.clear()
            rc, out, _ = self.start()
            self.assertEqual(rc, 3, out)
            self.assertIn("WAVE LAUNCH NOTE t42: the standing leg on gpu-box is not reserved (execution run exit 1)", out)
            self.assertIn("WAVE LAUNCH NOTE t42: the row is not set (board set exit 4): worktree=/home/u/repo-worktrees/w1-42"
                          " state=launched standing=wv-t42-far-iterate", out)
            self.assertFalse(any(w.startswith("exec_hosts=") for w in self.shim_calls[-1]), "launch leaves exec_hosts to prep and assign")
            self.assertEqual(placed_in(self.shim_calls[-1]), placed(("far", "/home/u/repo-worktrees/w1-42")),
                             "a leg whose reservation failed adds no placement")
            self.assertIsNone(placed_in(self.shim_calls[-1], "confirmed_placements"), "...and releases no hold")
            self.assertEqual(self.manifest()["done"][-1], "launched far/w1-42", "the worker runs: the launch is recorded")

    def test_lease_loss_after_startup_records_the_worker(self) -> None:
        with self.world():
            for task, step in (("t42", "execution run"), ("t43", "board set")):
                with self.subTest(step=step):
                    self.shim_rc.clear()
                    self.assertEqual(self.prep(task, "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
                    assert self.result is not None
                    self.result["worker"] = f"w1-{task[1:]}"
                    self.shim_rc = {step: 6}
                    status_file = os.path.join(self.wavedir, f"{task}-status.json")
                    rc, out, _ = self.start(task, "--status", status_file, "--launch-id", f"wv-{task}-1")
                    self.assertEqual(rc, 6, out)
                    self.assertEqual(self.shim_calls[-1][:2], step.split())
                    self.assertEqual(self.manifest(task)["done"][-1], f"launched far/w1-{task[1:]}")
                    st = wavelaunch.read_wave_launch_status(status_file, 6, "wv", task, "far", f"wv-{task}-1")
                    self.assertIsNotNone(st)
                    assert st is not None
                    self.assertEqual(st["outcome"], "started")

    def test_wave_launch_status_propagates_proven_pre_start_and_fails_closed_otherwise(self) -> None:
        """ludics#1290: wave launch reports pre-start only when launch proves it, bound to --launch-id."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            status_file = os.path.join(self.wavedir, "launch-status.json")
            self.launch = Done(6, "LAUNCH REFUSED far/w1-42: coordinator lease held by other\n")
            self.launch_status = {"exit": 6, "host": "far", "worker": "w1-42", "outcome": "pre-start"}
            rc, _, _ = self.start("t42", "--status", status_file, "--launch-id", "wv-t42-1")
            self.assertEqual(rc, 6)
            st = wavelaunch.read_wave_launch_status(status_file, 6, "wv", "t42", "far", "wv-t42-1")
            self.assertIsNotNone(st)
            assert st is not None
            self.assertEqual(st["outcome"], "pre-start")
            # Post-reservation, missing, or mismatched child status never claims pre-start.
            for child_status, want in (
                ({"exit": 6, "host": "far", "worker": "w1-42", "outcome": "reserved"}, "reserved"),
                ({"exit": 6, "host": "far", "worker": "w1-42", "outcome": "uncertain"}, "uncertain"),
                (None, "uncertain"),
                ({"exit": 1, "host": "far", "worker": "w1-42", "outcome": "pre-start"}, "uncertain"),
                ({"exit": 6, "host": "other", "worker": "w1-42", "outcome": "pre-start"}, "uncertain"),
                ({"exit": 6, "host": "far", "worker": "w1-99", "outcome": "pre-start"}, "uncertain"),
            ):
                with self.subTest(child_status=child_status):
                    self.launch_status = child_status
                    rc, _, _ = self.start("t42", "--status", status_file, "--launch-id", "wv-t42-2")
                    self.assertEqual(rc, 6)
                    st = wavelaunch.read_wave_launch_status(status_file, 6, "wv", "t42", "far", "wv-t42-2")
                    self.assertIsNotNone(st)
                    assert st is not None
                    self.assertEqual(st["outcome"], want)
            # Invalid --launch-id, flag-like --status, colliding --status, or nested usage exit 2 writes no status.
            untouched = os.path.join(self.wavedir, "untouched.json")
            for bad, why in (
                (["--launch-id", "bad id", "--status", untouched], "--launch-id must be"),
                (["--status", "--launch-id"], "expected a value for --status"),
                (["--status", self.path], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "prep", "t42.json")], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "prep", "t42.lock")], "names a file of its own"),
                (["--status", untouched, "--status", untouched], "at most once"),
                (["--launch-id", "wv-t42-1", "--launch-id", "wv-t42-2"], "at most once"),
            ):
                rc, _, err = self.start("t42", *bad)
                self.assertEqual(rc, 2, bad)
                self.assertIn(why, err)
            self.launch, self.launch_status = Done(2, ""), None
            self.assertEqual(self.start("t42", "--status", untouched, "--launch-id", "wv-t42-u")[0], 2)
            self.assertFalse(os.path.exists(untouched))
            # Unwritable --status emits a NOTE and keeps exit 6.
            self.launch = Done(6, "LAUNCH REFUSED far/w1-42: coordinator lease held by other\n")
            rc, _, err = self.start("t42", "--status", self.wavedir, "--launch-id", "wv-t42-3")
            self.assertEqual(rc, 6)
            self.assertIn("WAVE LAUNCH STATUS NOTE t42:", err)

    def test_launch_row_reads_the_worker_placement_from_the_structured_result(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            assert self.result is not None
            self.result["worktree"] = "/actual/wt"
            self.assertEqual(self.start()[0], 0)
        board = self.shim_calls[-1]
        self.assertIn("worktree=/actual/wt", board)
        self.assertEqual(placed_in(board), placed(("far", "/actual/wt")))

    def test_launch_result_requires_identity_and_never_falls_back_to_human_output(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            for result in (None, {}, dict(worker="other", host="far", session="s", worktree="/wrong"),
                           dict(worker="w1-42", host="other", session="s", worktree="/wrong"),
                           dict(worker="w1-42", host="far", session="s", worktree="relative")):
                self.result = result
                self.shim_calls.clear()
                rc, out, _ = self.start()
                self.assertEqual(rc, 4, out)
                self.assertIn("invalid structured launch result", out)
                self.assertEqual([call[0] for call in self.shim_calls], ["launch"])
                self.assertEqual(self.manifest()["done"][-1], "ready")

    def test_structured_paths_preserve_text_delimiters_and_whitespace(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            original = self.manifest()
            for path in ("/actual/wt stream=old cwd=x", "/actual/tab\there", "/actual/new\nline", "/actual/sep\u2028tail"):
                with self.subTest(path=path):
                    self.result = dict(worker="w1-42", host="far", session="sid", worktree=path)
                    self.assertEqual(self.start()[0], 0)  # ludics#1558: the placement keeps the path whole
                    self.assertIn("worktree=" + path, self.shim_calls[-1])
                    self.assertEqual(placed_in(self.shim_calls[-1]), placed(("far", path)))
                    self.assertEqual(self.manifest()["worktree"], path)
                    with open(os.path.join(self.wavedir, "prep", "t42.json"), "w") as output:
                        json.dump(original, output)

    def test_remote_result_channel_serializes_paths_and_separates_human_output(self) -> None:
        for path in ("/space here", "/tab\there", "/new\nline", "/sep\u2028tail", "/cwd=x stream=y"):
            with self.subTest(path=path):
                script = "name=w; BOX=far; sid=s; cwd=" + shlex.quote(path) + "\nprintf '%s\\n' \"LAUNCHED $cwd\"\n"
                done = subprocess.run(["/bin/bash"], input=farside.structured_launch(script),
                                      text=True, capture_output=True, check=True)
                self.assertEqual(json.loads(done.stdout), dict(worker="w", host="far", session="s", worktree=path))
                self.assertEqual(done.stderr, "LAUNCHED " + path + "\n")

    def test_launch_records_a_whitespace_path_whole_beside_its_legs(self) -> None:
        """ludics#1558: a worktree with a blank is one placement, recorded whole beside the reserved leg's, so
        no prefix of it can ever be read as another worktree; the launch exits 0 with nothing to reconcile."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            assert self.result is not None
            self.result["worktree"] = "/actual/wt old"
            rc, out, _ = self.start()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("NOTE", out)
        self.assertIn("worktree=/actual/wt old", self.shim_calls[-1])
        self.assertEqual(placed_in(self.shim_calls[-1]), placed(("far", "/actual/wt old")))
        self.assertEqual(placed_in(self.shim_calls[-1], "confirmed_placements"), placed(("gpu-box", "/home/u/repo-worktrees/w1-42-gpu")))
        self.assertEqual(self.manifest()["done"][-1], "launched far/w1-42")

    def replay(self, root: str, *calls: list[str]) -> None:
        """Apply captured ``board set`` calls to a real store under ``root``, as the shim would."""
        for call in calls:
            action, payload = board_payload_of(call[1:])
            supply_facts()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(boardstore.run(["-", root, action, "coord", json.dumps(payload)]), 0, call)

    def cleanup(self, row: dict[str, Any], task: str = "t42") -> tuple[int, str, list[str]]:
        """farside-close --task <task> over one row, every box answering REMOVED: its status, its lines, the
        boxes it asked."""
        asked: list[str] = []

        def far(_cfg: Config, box: str, *_rest: Any, **_kw: Any) -> Done:
            asked.append(box)
            return Done(0, "REMOVED\twhy\n")
        out = io.StringIO()
        with mock.patch.object(farsideclose, "anchor_gate", return_value=0), \
                mock.patch.object(farsideclose, "board_document", return_value={"tasks": [row]}), \
                mock.patch.object(farsideclose, "listing", return_value=Done(0, "[]")), \
                mock.patch.object(farsideclose, "run_on", side_effect=far), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = farsideclose.cmd_farside_close(dataclasses.replace(self.cfg, boxes="far gpu-box rog"), ["wv", "--task", task])
        return rc, out.getvalue(), asked

    def test_a_cli_tasks_proposed_leg_stays_held_until_its_launch_confirms_it(self) -> None:
        """boardstore's UNCONFIRMED (review): a CLI prep holds its proposed legs, and only launch's row write
        recording a leg's successful reservation releases it. Each path replayed through the real store and
        then farside-close: a confirmed leg is asked; a refused leg, a row write that failed (the coordinator
        applying the NOTE's fields), and a lost lease that skipped the write (the row then dropped by hand)
        leave the hold, and gpu-box is never asked. A native prep, whose legs are reserved first, holds none."""
        cases: list[tuple[str, str, dict[str, int], list[str]]] = [
            ("t42", "confirmed", {}, []),
            ("t43", "refused", {"execution run": 1}, []),
            ("t44", "write failed", {"execution run": 1, "board set": 4},
             ["worktree=/home/u/repo-worktrees/w1-44", "state=launched", "standing=wv-t44-far-iterate"]),
            ("t45", "lease lost", {"execution run": 6}, ["state=dropped"]),
        ]
        for name in ("t44", "t45", "t46"):
            self.write(f"tasks/{name}.md", "# Task @@T@@: @@ISSUE@@\n")
        for task, label, rcs, by_hand in cases:
            n = task[1:]
            leg = ("gpu-box", f"/home/u/repo-worktrees/w1-{n}-gpu")
            with self.subTest(label=label):
                root = tempfile.mkdtemp(prefix="ludics-launch-hold.")
                self.addCleanup(shutil.rmtree, root)
                with self.world():
                    self.shim_rc = {}
                    self.assertEqual(self.prep(task, "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
                    prepped = next(c for c in self.shim_calls if c[:2] == ["board", "set"] and "--new-row" in c and c[c.index("--new-row") + 2] == task)
                    self.assertEqual(placed_in(prepped, "unconfirmed_placements"), placed(leg))
                    self.shim_calls.clear()
                    self.result = dict(worker=f"w1-{n}", host="far", session="sid", worktree=f"/home/u/repo-worktrees/w1-{n}")
                    self.shim_rc = dict(rcs)
                    self.start(task)
                    landed = self.shim_rc.get("board set", 0) == 0
                    writes = [c for c in self.shim_calls if c[:2] == ["board", "set"] and landed]
                self.replay(root, prepped, *writes, *([["board", "set", "wv", task, *by_hand]] if by_hand else []))
                with open(os.path.join(root, "boards", "wv.json")) as f:
                    row = json.load(f)["tasks"][0]
                row["fields"]["state"] = "merged #7 at abc"
                rc, out, asked = self.cleanup(row, task)
                if label == "confirmed":
                    self.assertNotIn("unconfirmed", row)
                    self.assertEqual((rc, sorted(asked)), (0, ["far", "gpu-box"]), out)
                else:
                    self.assertEqual(row["unconfirmed"], placed(leg))
                    self.assertEqual((rc, asked), (3, []), out)
                    self.assertIn("no launch confirmed", out)
        self.shim_rc = {}
        with self.world():
            self.shim_calls.clear()
            self.assertEqual(self.prep("t46", "--base", "main", "--legs", "gpu-box")[0], 0)
            prepped = next(c for c in self.shim_calls if c[:2] == ["board", "set"])
        self.assertEqual((placed_in(prepped), placed_in(prepped, "unconfirmed_placements")),
                         (placed(("gpu-box", "/home/u/repo-worktrees/w1-46-gpu")), None),
                         "a native prep reserved its leg before the row: no hold")

    def test_an_old_pending_cli_row_stays_opaque_through_a_refused_launch_and_cleanup(self) -> None:
        """The cutover (review): a CLI row the pre-#1558 prep wrote and no launch has settled is not repaired;
        it stays opaque. Its launch, the leg's reservation refused, adds the worker's worktree and keeps the
        old text, and farside-close keeps the whole row: gpu-box, a box this task never acquired, is never asked."""
        self.write("tasks/t47.md", "# Task @@T@@: @@ISSUE@@\n")
        root = tempfile.mkdtemp(prefix="ludics-launch-legacy.")
        self.addCleanup(shutil.rmtree, root)
        old = "gpu-box:/home/u/repo-worktrees/w1-47-gpu"
        with self.world():
            self.shim_rc = {}
            self.assertEqual(self.prep("t47", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            prepped = next(c for c in self.shim_calls if c[:2] == ["board", "set"] and "--new-row" in c and c[c.index("--new-row") + 2] == "t47")
            self.replay(root, prepped)
            path = os.path.join(root, "boards", "wv.json")
            with open(path) as f:
                doc = json.load(f)
            legacy = doc["tasks"][0]  # as the old writer left it: the proposed leg in farside, nothing structured
            legacy.pop("placements", None)
            legacy.pop("unconfirmed", None)
            legacy["fields"]["farside"] = old
            with open(path, "w") as f:
                json.dump(doc, f)
            self.shim_calls.clear()
            self.result = dict(worker="w1-47", host="far", session="sid", worktree="/home/u/repo-worktrees/w1-47")
            self.shim_rc = {"execution run": 1}
            self.assertEqual(self.start("t47")[0], 3)
            launched = [c for c in self.shim_calls if c[:2] == ["board", "set"]]
        self.shim_rc = {}
        self.replay(root, *launched)
        with open(os.path.join(root, "boards", "wv.json")) as f:
            row = json.load(f)["tasks"][0]
        self.assertEqual((row["fields"]["farside"], row["placements"]), (old, placed(("far", "/home/u/repo-worktrees/w1-47"))))
        row["fields"]["state"] = "merged #7 at abc"
        rc, out, asked = self.cleanup(row, "t47")
        self.assertEqual((rc, asked), (3, []), out)
        self.assertIn("a farside field from before ludics#1558", out)

    def test_launch_keeps_an_assignment_made_between_prep_and_launch(self) -> None:
        """ludics#1558 (review): launch's row write UNIONS its worktree and reserved legs into the row, so a
        checkout ``execution assign`` recorded after prep stays, with its host; a prepared leg whose
        reservation failed stays held UNCONFIRMED; and a row prepped before ludics#1558 keeps its old text for
        its explicit repair. Replayed through the real store from the calls prep and launch made."""
        root = tempfile.mkdtemp(prefix="ludics-launch-store.")
        self.addCleanup(shutil.rmtree, root)
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            prepped = next(c for c in self.shim_calls if c[:2] == ["board", "set"])
            self.shim_rc = {"execution run": 1}
            assert self.result is not None
            self.result["worktree"] = "/actual/wt old"
            rc, out, _ = self.start()
        self.assertEqual(rc, 3, out)  # the leg not reserved is the note
        launched = self.shim_calls[-1]
        self.replay(root, prepped)
        supply_facts()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(boardstore.run(["-", root, "placement", "coord", json.dumps(
                {"wave": "wv", "worker": "w1-42", "host": "rog", "checkout": "/extra"})]), 0)
        self.replay(root, launched)
        with open(os.path.join(root, "boards", "wv.json")) as f:
            row = json.load(f)["tasks"][0]
        self.assertEqual(row["placements"], placed(("gpu-box", "/home/u/repo-worktrees/w1-42-gpu"), ("rog", "/extra"),
                                                   ("far", "/actual/wt old")))
        self.assertEqual(row["fields"]["exec_hosts"], "far,gpu-box,rog")
        self.assertEqual((row["fields"]["worktree"], row["fields"]["state"]), ("/actual/wt old", "launched"))
        self.assertEqual(row["unconfirmed"], placed(("gpu-box", "/home/u/repo-worktrees/w1-42-gpu")))
        # ...through cleanup (boardstore's UNCONFIRMED): once the row is done, farside-close keeps every placement
        # of the row and asks no box until the coordinator reconciles it; the reconciliation is replace_placements.
        row["fields"]["state"] = "merged #7 at abc"
        out = io.StringIO()
        with mock.patch.object(farsideclose, "anchor_gate", return_value=0), \
                mock.patch.object(farsideclose, "board_document", return_value={"tasks": [row]}), \
                mock.patch.object(farsideclose, "listing", return_value=Done(0, "[]")), \
                mock.patch.object(farsideclose, "run_on") as boxes, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = farsideclose.cmd_farside_close(dataclasses.replace(self.cfg, boxes="far gpu-box rog"), ["wv", "--task", "t42"])
        self.assertEqual((rc, boxes.call_count), (3, 0), out.getvalue())
        self.assertIn("FARSIDE KEPT unconfirmed=gpu-box:/home/u/repo-worktrees/w1-42-gpu (t42): no launch confirmed", out.getvalue())
        self.assertIn("replace_placements=", out.getvalue())
        reconciled = [("rog", "/extra"), ("far", "/actual/wt old")]
        self.replay(root, ["board", "set", "wv", "t42", "replace_placements=" + json.dumps(placed(*reconciled))])
        with open(os.path.join(root, "boards", "wv.json")) as f:
            row = json.load(f)["tasks"][0]
        self.assertNotIn("unconfirmed", row)
        row["fields"]["state"] = "merged #7 at abc"
        words = farsideclose.plan(dataclasses.replace(self.cfg, boxes="far gpu-box rog"), "wv",
                                  farsideclose.rows_of({"tasks": [row]}), ["t42"], [])
        self.assertEqual([(w.box, w.path, w.held) for w in words], [("rog", "/extra", ""), ("far", "/actual/wt old", "")])
        # The same launch on a row from before ludics#1558 keeps the old text: only a stated list retires it.
        path = os.path.join(root, "boards", "wv.json")
        with open(path) as f:
            doc = json.load(f)
        doc["tasks"][0]["fields"]["farside"] = "gpu-box:/home/u/repo-worktrees/w1-42-gpu"
        del doc["tasks"][0]["placements"]
        with open(path, "w") as f:
            json.dump(doc, f)
        self.replay(root, launched)
        with open(path) as f:
            row = json.load(f)["tasks"][0]
        self.assertEqual((row["fields"]["farside"], row["placements"]),
                         ("gpu-box:/home/u/repo-worktrees/w1-42-gpu", placed(("far", "/actual/wt old"))))

    def test_launch_refuses_a_worktree_on_the_host_that_is_not_preps(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            self.shim_calls.clear()
            wt = "/home/u/repo-worktrees/w1-42"
            for state, why in ((Done(0, f"worktree={C} dirty=0\n"), f"{wt} exists on far at {C} with 0 uncommitted path(s)"),
                               (Done(0, f"worktree={self.base} dirty=2\n"), "with 2 uncommitted path(s), not a clean worktree at prep's base"),
                               (Done(0, "worktree=unreadable dirty=unreadable\n"), "exists on far at unreadable")):
                self.far_state = state
                rc, out, _ = self.start()
                self.assertEqual((rc, self.shim_calls, self.far_calls), (1, [], []), out)
                self.assertIn(why, out)
            for state in (Done(UNREACHABLE, ""), Done(0, "garbage\n"), Done(1, "worktree=absent\n"), Done(0, "")):
                self.far_state = state
                rc, out, _ = self.start()
                self.assertEqual((rc, self.shim_calls), (4, []), out)
                self.assertIn(f"WAVE LAUNCH UNKNOWN t42: the worktree path {wt} on far could not be read", out)
            self.far_state = Done(0, f"worktree={self.base} dirty=0\n")
            rc, out, _ = self.start()
            self.assertEqual(rc, 0, "a clean worktree at prep's base is an earlier launch's: the retry goes on\n" + out)

    def test_the_manifest_is_the_task_whatever_the_wave_file_says_later(self) -> None:
        """A profile, a host or a leg edited after the prep changes nothing a launch does."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")[0], 0)
            with open(self.path) as f:
                data = json.load(f)
            data["hosts"]["far"] = {"checkout": "/srv/repo", "scratch": "/srv/scratch"}
            data["profiles"]["sol"] = {"transport": "cli", "kind": "claude", "model": "opus"}
            data["legs"]["gpu-box"].update(checkout="/srv/gpu", suffix="g2")
            data["repository"], data["vars"]["MAIN"] = "o/elsewhere", "trunk"
            with open(self.path, "w") as f:
                json.dump(data, f)
            self.shim_calls.clear()
            rc, out, _ = self.start()
            self.assertEqual(rc, 0, out)
            launch, leg, board = self.shim_calls
            self.assertEqual(launch[launch.index("--target-repo") + 1:launch.index("--brief")], ["o/staging", "--kind", "codex"])
            self.assertEqual(launch[launch.index("--repo"):], ["--repo", "/home/u/repo", "--branch", "codex/w1-42", "--base", self.base,
                                                              "--base-branch", "main", "--standing", f"{self.wavedir}/reserve/t42.json",
                                                              "--result-file", launch[launch.index("--result-file") + 1],
                                                              "--status", launch[launch.index("--status") + 1],
                                      "--", "-m", "gpt-6.1-sol", "-c", "model_reasoning_effort=medium"])
            self.assertEqual(leg, ["execution", "run", f"{self.wavedir}/reserve/t42-gpu.json"])
            self.assertEqual(placed_in(board), placed(("far", "/home/u/repo-worktrees/w1-42")))
            self.assertEqual(placed_in(board, "confirmed_placements"), placed(("gpu-box", "/home/u/repo-worktrees/w1-42-gpu")))
            self.assertEqual(self.far_calls, [["far", "/home/u/wave-scratch/wv/t42/runs"]])

    def test_launch_refuses_another_waves_manifest_one_with_no_record_and_one_with_no_base_branch(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol")[0], 0)
            with open(self.path) as f:
                data = json.load(f)
            with open(self.path, "w") as f:
                json.dump({**data, "wave": "wv2"}, f)
            self.shim_calls.clear()
            rc, out, _ = self.start()
            self.assertEqual((rc, self.shim_calls), (1, []), out)
            self.assertIn("was prepared for wave wv, and", out)
            self.assertIn("names wv2; its reservations and row are wv's", out)
            with open(self.path, "w") as f:
                json.dump(data, f)
            path = os.path.join(self.wavedir, "prep", "t42.json")
            kept = self.manifest()
            for damage, why in (({**kept, "launch": {**kept["launch"], "main": ""}}, "its prep recorded no base branch"),
                                ({k: v for k, v in kept.items() if k != "launch"}, "holds no launch record wave prep wrote"),
                                ({**kept, "launch": {**kept["launch"], "extra": 1}}, "holds no launch record"),
                                ({**kept, "launch": {**kept["launch"], "remote": "no"}}, "holds no launch record"),
                                ({**kept, "launch": {**kept["launch"], "legs": [{"box": "gpu-box"}]}}, "holds no launch record"),
                                ({**kept, "launch": {k: v for k, v in kept["launch"].items() if k != "worktree"}}, "holds no launch record")):
                with open(path, "w") as f:
                    json.dump(damage, f)
                rc, out, _ = self.start()
                self.assertEqual((rc, self.shim_calls), (1, []), out)
                self.assertIn(why, out)

    def test_the_far_side_reads_the_worktree_path_as_it_is(self) -> None:
        def state(path: str) -> str:
            return subprocess.run(["bash", "-c", wavelaunch.WORKTREE_STATE, "state", path], capture_output=True, text=True, check=True).stdout

        repo = os.path.join(self.dir, "repo")
        self.assertEqual(state(os.path.join(self.dir, "nothing here")), "worktree=absent\n")
        self.assertEqual(state(repo), f"worktree={self.base} dirty=0\n")
        with open(os.path.join(repo, "left.txt"), "w") as f:
            f.write("x")
        self.assertEqual(state(repo), f"worktree={self.base} dirty=1\n")
        os.makedirs(os.path.join(self.dir, "plain dir"))
        self.assertEqual(state(os.path.join(self.dir, "plain dir")), "worktree=unreadable dirty=unreadable\n")
        os.symlink(os.path.join(self.dir, "nowhere"), os.path.join(self.dir, "dangling"))
        self.assertEqual(state(os.path.join(self.dir, "dangling")), "worktree=unreadable dirty=unreadable\n", "a dangling link is something there")
        for said in ("worktree=absent", f"worktree={self.base} dirty=0", "worktree=unreadable dirty=unreadable"):
            self.assertTrue(said == "worktree=absent" or wavelaunch.STATE.fullmatch(said), said)

    def test_launch_refuses_what_is_not_a_prepared_cli_task(self) -> None:
        with self.world(prs=[]) as gh:
            rc, out, _ = self.start()
            self.assertEqual(rc, 1)
            self.assertIn("no prep manifest", out)
            self.assertEqual(self.prep("t43", "--base", "main")[0], 0)
            rc, out, _ = self.start("t43")
            self.assertEqual(rc, 1)
            self.assertIn("a subagent worker is spawned by its coordinator's runtime", out)
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol")[0], 0)
            gh.route((When(prefix=("pr", "list")), Answer(stdout=json.dumps([
                {"number": 8, "title": "Fix #42 in staging", "body": "", "headRefName": "x"},
                {"number": 9, "title": "The fix for this resolves o/up#42", "body": "", "headRefName": "y"},
            ]))),
                     (When(prefix=("api", "graphql"), has=("owner=o", "name=up", "number=42")), Answer(stdout="[]")))
            self.shim_calls.clear()
            rc, out, _ = self.start()
            self.assertEqual((rc, self.shim_calls), (1, []), out)
            self.assertIn("WAVE LAUNCH NOTE t42: open PR #8 mentions issue number #42", out)
            self.assertIn("WAVE LAUNCH REFUSED t42: open rival PR(s) #9 ", out)
        rc, _, err = captured(wavelaunch.cmd_launch, self.cfg, [self.path])
        self.assertEqual(rc, 2)
        self.assertIn("name the wave file and the task", err)

    def prep_both(self) -> None:
        """wavelaunch.py's THE BATCH (ludics#1690): two CLI tasks prepared on one base, each with a leg."""
        self.write("tasks/t44.md", "# Task @@T@@: @@ISSUE@@\n")
        for task in ("t42", "t44"):
            rc, out, err = self.prep(task, "--issue", task[1:], "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box")
            self.assertEqual(rc, 0, out + err)
        self.shim_calls.clear()
        self.far_calls.clear()

    def test_several_tasks_launch_through_one_batch_and_each_runs_its_own_steps(self) -> None:
        with self.world():
            self.prep_both()
            rc, out, err = self.start("t42", "t44")
            self.assertEqual(rc, 0, out + err)
            self.assertEqual([c[:2] for c in self.shim_calls],
                             [["launch", "--batch"], ["execution", "run"], ["board", "set"], ["execution", "run"], ["board", "set"]],
                             "one launch for both, then each task's leg and row")
            (entries,) = self.batches
            self.assertEqual([e[:2] for e in entries], [["far", "w1-42"], ["far", "w1-44"]])
            for task, entry in zip(("t42", "t44"), entries):
                self.assertEqual(entry[entry.index("--standing") + 1], f"{self.wavedir}/reserve/{task}.json")
                self.assertEqual(entry[entry.index("--base") + 1], self.base)
                self.assertEqual(entry[entry.index("--"):], ["--", "-m", "gpt-6.1-sol", "-c", "model_reasoning_effort=medium"])
            self.assertEqual(len({e[e.index("--status") + 1] for e in entries} | {e[e.index("--result-file") + 1] for e in entries}), 4,
                             "each launch its own status and result")
            self.assertEqual(self.far_calls, [["far", "/home/u/wave-scratch/wv/t42/runs"], ["far", "/home/u/wave-scratch/wv/t44/runs"]])
            for task in ("t42", "t44"):
                self.assertEqual(self.manifest(task)["done"][-1], f"launched far/w1-{task[1:]}")
                self.assertIn(f"WAVE LAUNCH {task}: launched far/w1-{task[1:]} worktree /home/u/repo-worktrees/w1-{task[1:]}", out)
            self.assertTrue(out.endswith("WAVE LAUNCH BATCH t42 t44: 2 of 2 launched through one launch --batch;"
                                         " t42 exit 0 (started); t44 exit 0 (started)\n"), out)
            self.shim_calls.clear()
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual((rc, self.shim_calls), (1, []), out)
            self.assertIn("WAVE LAUNCH BATCH REFUSED t42 t44: nothing launched (exit 1)", out)

    def test_a_refused_batch_leaves_every_manifest_ready(self) -> None:
        with self.world():
            self.prep_both()
            self.batch_rc = 1
            self.batch_said = {"w1-42": (1, "pre-start"), "w1-44": (1, "pre-start")}
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual(rc, 1, out)
            self.assertEqual([c[:2] for c in self.shim_calls], [["launch", "--batch"]], "no leg, no row")
            self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44")], ["ready", "ready"])
            self.assertTrue(out.endswith("0 of 2 launched through one launch --batch; t42 exit 1 (pre-start); t44 exit 1 (pre-start)\n"), out)
            # The re-run is the retry.
            self.batch_rc, self.batch_said = 0, {}
            self.assertEqual(self.start("t42", "t44")[0], 0)

    def test_each_task_reads_its_own_status_and_an_unproven_one_is_unknown(self) -> None:
        with self.world():
            self.prep_both()
            self.batch_rc = 4
            for said, want in ((None, "launch --batch exit 4 left no readable status or result of far/w1-44"),
                               ((4, "uncertain"), "t44 exit 4 (uncertain)"),
                               ((0, "pre-start"), "WAVE LAUNCH UNKNOWN t44: its launch status pairs exit 0 with pre-start"),
                               ((1, "started"), "WAVE LAUNCH UNKNOWN t44: its launch status pairs exit 1 with started"),
                               ((1, "pre-start"), "t44 exit 1 (pre-start)")):
                with self.subTest(said=said):
                    for task in ("t42", "t44"):
                        self.manifest_back(task)
                    self.batch_said = {"w1-44": said}
                    self.shim_calls.clear()
                    rc, out, _ = self.start("t42", "t44")
                    self.assertEqual(rc, 1 if said == (1, "pre-start") else 4, out)
                    self.assertIn(want, out)
                    self.assertEqual(self.manifest("t42")["done"][-1], "launched far/w1-42", "the started task runs its steps")
                    self.assertEqual(self.manifest("t44")["done"][-1], "ready", "the other's manifest stays")
                    self.assertEqual([c[3] for c in self.shim_calls if c[:2] == ["board", "set"]], ["t42"])

    def test_an_exit_2_is_each_launchs_own_and_a_proven_start_is_kept(self) -> None:
        """A far-side preparation's exit 2 is that launch's own (workers.start), and launch --batch may
        exit with it: the batch's exit 2 is never read as its usage refusal."""
        with self.world():
            self.prep_both()
            self.batch_rc = 2
            self.batch_said = {"w1-44": (2, "pre-start")}
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual(rc, 2, out)
            self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44")], ["launched far/w1-42", "ready"])
            self.assertIn("1 of 2 launched through one launch --batch; t42 exit 0 (started); t44 exit 2 (pre-start)", out)
            # Every status write failed: t42's result alone proves its start, and t44, with neither, is unknown.
            self.manifest_back("t42")
            self.batch_said = {"w1-42": None, "w1-44": None}
            self.batch_result = {"w1-42": True}
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual(rc, 4, out)
            self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44")], ["launched far/w1-42", "ready"])
            self.assertIn("WAVE LAUNCH UNKNOWN t44: launch --batch exit 2 left no readable status or result of far/w1-44", out)
            self.assertIn("t42 exit 0 (started); t44 exit 4 (uncertain)", out)
            # Neither task left any evidence (t42's preparation exit 2, t44 reserved then lost the
            # lease, both status writes failed): both unknown, nothing written for either.
            self.manifest_back("t42")
            self.batch_result = {}
            self.shim_calls.clear()
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual((rc, [c[:2] for c in self.shim_calls]), (4, [["launch", "--batch"]]), out)
            self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44")], ["ready", "ready"])
            self.assertIn("0 of 2 launched through one launch --batch; t42 exit 4 (uncertain); t44 exit 4 (uncertain)", out)

    def test_a_lease_the_batch_reports_lost_fences_the_first_tasks_anchor_writes(self) -> None:
        """t42 starts first; t44 then loses the lease at launch's fence (pre-start) or after its
        reservation (reserved). t42's steps 5-7 make no anchor write; its manifest records the start."""
        with self.world():
            self.prep_both()
            for outcome in ("pre-start", "reserved"):
                with self.subTest(outcome=outcome):
                    self.manifest_back("t42")
                    self.batch_rc = 6
                    self.batch_said = {"w1-44": (6, outcome)}
                    self.shim_calls.clear()
                    rc, out, _ = self.start("t42", "t44")
                    self.assertEqual(rc, 6, out)
                    self.assertEqual([c[:2] for c in self.shim_calls], [["launch", "--batch"]], "no execution run, no board set")
                    self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44")], ["launched far/w1-42", "ready"])
                    self.assertIn("WAVE LAUNCH NOTE t42: the lease was lost after startup", out)
                    self.assertIn(f"t42 exit 6 (started); t44 exit 6 ({outcome})", out)

    def manifest_back(self, task: str) -> None:
        """The manifest as prep left it: its launch record taken off, so the task launches again."""
        manifest = self.manifest(task)
        manifest["done"] = [s for s in manifest["done"] if not s.startswith("launched ")]
        with open(os.path.join(self.wavedir, "prep", f"{task}.json"), "w") as f:
            json.dump(manifest, f)

    def test_a_lease_lost_in_one_task_ends_every_later_anchor_write(self) -> None:
        with self.world():
            self.prep_both()
            self.shim_rc = {"board set": 6}
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual(rc, 6, out)
            self.assertEqual([c[:2] for c in self.shim_calls], [["launch", "--batch"], ["execution", "run"], ["board", "set"]])
            self.assertIn("WAVE LAUNCH NOTE t44: the lease was lost after startup", out)
            self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44")], ["launched far/w1-42", "launched far/w1-44"])

    def test_what_one_batch_cannot_launch_refuses_every_task_before_anything_is_asked(self) -> None:
        with self.world(), mock.patch.object(waveprep, "triage_gate", return_value=(0, "h1")):
            self.prep_both()
            self.write("tasks/t45.md", "# Task @@T@@: @@ISSUE@@\n")
            self.assertEqual(self.prep("t45", "--issue", "45", "--base", "main", "--profile", "sol", "--host", "far",
                                       "--triage", "owner of red abc")[0], 0)
            self.write("tasks/t46.md", "# Task @@T@@: @@ISSUE@@\n")
            self.shim_calls.clear()
            for tasks, why in ((["t42", "t45"], "WAVE LAUNCH REFUSED t45: a triage owner launches alone"),
                               (["t42", "t46"], "WAVE LAUNCH REFUSED t46: no prep manifest"),
                               (["t46", "t42"], "WAVE LAUNCH REFUSED t46: no prep manifest")):
                with self.subTest(tasks=tasks):
                    self.far_calls.clear()
                    rc, out, _ = self.start(*tasks)
                    self.assertEqual((rc, self.shim_calls, self.far_calls), (1, [], []), out)
                    self.assertIn(why, out)
                    self.assertIn(f"WAVE LAUNCH BATCH REFUSED {' '.join(tasks)}: nothing launched (exit 1)", out)
            manifest = self.manifest("t44")
            manifest["launch"]["base"] = "b" * 40
            with open(os.path.join(self.wavedir, "prep", "t44.json"), "w") as f:
                json.dump(manifest, f)
            rc, out, _ = self.start("t42", "t44")
            self.assertEqual((rc, self.shim_calls, self.far_calls), (1, [], []), out)
            self.assertIn(f"these tasks were prepared on 2 bases (t42={self.base}, t44={'b' * 40})", out)
            with open(os.path.join(self.wavedir, "prep", "t44.lock"), "a") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                rc, out, _ = self.start("t42", "t44")
                self.assertEqual((rc, self.shim_calls), (1, []), out)
                self.assertIn("WAVE LAUNCH REFUSED t44: another wave prep, launch or unprep of the task holds", out)
            self.assertEqual([self.manifest(t)["done"][-1] for t in ("t42", "t44", "t45")], ["ready"] * 3)

    def test_several_tasks_take_no_status_and_no_task_twice(self) -> None:
        for args, why in ((["t42", "t44", "--status", os.path.join(self.dir, "s.json")], "--status and --launch-id are one task's"),
                          (["t42", "t44", "--launch-id", "wv-t42-1"], "--status and --launch-id are one task's"),
                          (["t42", "T42"], "names one task twice"),
                          (["t42", "../t44"], "a task is [A-Za-z][A-Za-z0-9-]*")):
            with self.subTest(args=args):
                rc, _, err = self.start(*args)
                self.assertEqual(rc, 2)
                self.assertIn(why, err)


class Unprep(MixedWave):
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


class Verdict(unittest.TestCase):
    """#1108: the verdict line parsed whole, never matched; anything else is unreadable, which blocks."""

    def read(self, last: str, body: str = "### Review checkpoint (at-open): head 12345678\n\nA finding.\n\n") -> tuple[str, int, int, bool]:
        got = wavereview.parse_verdict(body + last)
        return got.word, got.blocking, got.suggestions, got.blocks

    def test_the_line_is_read_whole_and_only_the_blocking_count_decides(self) -> None:
        cases = {
            "VERDICT: blocking (1 blocking, 2 suggestions)": ("blocking", 1, 2, True),  # the line a pattern read as "suggestions"
            "VERDICT: blocking (0 blocking, 3 suggestions)": ("blocking", 0, 3, False),
            "VERDICT: blocking (7 blocking, 1 suggestion)": ("blocking", 7, 1, True),  # #1448: PR #1425's at-open line
            "VERDICT: suggestions (0 blocking, 1 suggestion)": ("suggestions", 0, 1, False),
            "VERDICT: suggestions (0 blocking, 3 suggestions)": ("suggestions", 0, 3, False),
            "VERDICT: suggestions": ("suggestions", 0, 0, False),
            "VERDICT: clean": ("clean", 0, 0, False),
            "VERDICT: clean (0 blocking, 0 suggestions)": ("clean", 0, 0, False),
            "VERDICT: clean  \n\n": ("clean", 0, 0, False),
        }
        for last, want in cases.items():
            self.assertEqual(self.read(last), want, last)

    def test_anything_else_is_unreadable_and_blocks(self) -> None:
        for last in ("", "VERDICT: blocking", "VERDICT: blocking (1 blocking", "VERDICT: block", "verdict: clean",
                     "`VERDICT: clean`", " VERDICT: clean", "VERDICT: clean.", "VERDICT: clean (1 blocking, 0 suggestions)",
                     "VERDICT: suggestions (2 blocking, 1 suggestions)", "VERDICT: suggestions (2 blocking, 1 suggestion)",
                     "VERDICT: blocking (1 blocking, 1 suggestionss)", "VERDICT: blocking (01 blocking, 2 suggestions)",
                     "VERDICT: blocking (-1 blocking, 2 suggestions)", "VERDICT: clean\nThanks.",
                     "VERDICT: blocking (1 blocking, 2 suggestions) or clean", "Overall: VERDICT: clean"):
            self.assertEqual(self.read(last), ("unreadable", 0, 0, True), repr(last))
        self.assertEqual(wavereview.parse_verdict("").word, "unreadable")

    def test_the_decision_table(self) -> None:
        clean, blocking = wavereview.parse_verdict("VERDICT: clean"), wavereview.parse_verdict("VERDICT: blocking (2 blocking, 0 suggestions)")
        table = {("at-open", clean): "merge", ("at-open", blocking): "confirm", ("confirm", clean): "cleared",
                 ("confirm", blocking): "findings", ("at-open", wavereview.UNREADABLE): "unreadable",
                 ("confirm", wavereview.UNREADABLE): "unreadable"}
        for (kind, verdict), want in table.items():
            self.assertEqual(wavereview.decision_of(kind, verdict), want, (kind, verdict.word))


REVIEW_TEXT = "### Review checkpoint (at-open): head {sha8}\n\n**A claim that cannot fail** (blocking), `a.ml:3`: ...\n\n{verdict}"
COMMENT = "https://github.com/o/staging/pull/7#issuecomment-1"
# The scope-decision read every reviewer run makes (wavereview.py's SCOPE DECISIONS), answered with none.
NO_SCOPE = (When(prefix=("issue", "view"), has=("comments",)), Answer(stdout=json.dumps({"comments": []})))


class Review(WaveDirCase):
    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "claude", "model": "opus", "label": "Claude Opus 5.5"}), f)
        self.comment_rc = 0
        self.scope = Answer(stdout=json.dumps({"comments": []}))
        self.registry = Done(0, "[]")  # the execution registry MEASURED INPUTS reads, never this box's

    def read_registry(self, *_: Any, **__: Any) -> Done:
        return self.registry

    def helper_run(self, argv: list[str], **_: Any) -> Done:
        """The verb's two outside writes: pr-review.sh comment (its stdout the URL) and board set."""
        self.shim_calls.append([os.path.basename(argv[0]), *argv[1:]])
        if argv[1] == "comment":
            return Done(self.comment_rc, COMMENT + "\n" if self.comment_rc == 0 else "")
        return Done(self.shim_rc.get(" ".join(argv[1:3]), 0), "")

    @contextlib.contextmanager
    def world(self, verdict: str = "VERDICT: blocking (1 blocking, 2 suggestions)", head: str = "", state: str = "OPEN",
              reviewer: Answer | None = None, gate: int = 0) -> Generator[tuple[FakeTool, mock.Mock]]:
        said = REVIEW_TEXT.format(sha8=self.base[:8], verdict=verdict)
        with (FakeTool("gh") as gh, FakeTool("claude") as claude,
              mock.patch.object(wavereview, "anchor_gate", return_value=gate) as gated,
              mock.patch.object(wavereview, "listing", side_effect=self.read_registry) as self.listed,
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("issue", "view"), has=("comments",)), self.scope),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": state, "headRefOid": head or self.base}))))
            claude.script(reviewer or Answer(stdout=json.dumps({"type": "result", "is_error": False, "result": said})))
            self.claude = claude
            yield gh, gated

    def review(self, *args: str, task: str = "t42", kind: str = "at-open", sha: str = "") -> tuple[int, str, str]:
        return captured(wavereview.cmd_review, self.cfg, [self.path, task, "7", sha or self.base, "--kind", kind, *args])

    def stem(self, kind: str = "at-open") -> str:
        return os.path.join(self.wavedir, "reviews", f"7-{kind}-{self.base[:12]}")

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_gated_calls_request_exit_six_from_the_local_anchor(self) -> None:
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        env = {"PATH": os.environ["PATH"], "HOME": self.dir, "FLEET_COORDINATOR": "driver",
               "FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "local", "FLEET_BOXES": "testbox",
               "ISSUE_WAVE_STATE": self.wavedir, "FLEET_ANCHOR_STATE": self.wavedir}
        self.write("conclusion.json", json.dumps({"request_id": "x", "verdict": "not-launched", "log": "none", "evidence": "no start"}))
        with mock.patch.dict(os.environ, env, clear=True):
            for setup in (["claim", "--repos", "o/staging"], ["board", "set", "--create", "--new-row", "wv", "t42", "repository=o/staging",
                                      "standing=none", "state=pending"], ["release"]):
                self.assertEqual(driver.call(*setup).rc, 0, setup)
            for args in (["unstick", "local", "w", "--message", self.path],
                         ["execution", "conclude", os.path.join(self.wavedir, "conclusion.json")], ["board", "close", "wv", "t42", "--no-pr"],
                         ["gate", "--target-repo", "o/staging", "--no-wait"],
                         ["wave", "prep", self.path, "t42", "--base", self.base],
                         ["wave", "unprep", self.path, "t42"],
                         ["launch", "local", "w", "--kind", "codex", "--target-repo", "o/staging",
                          "--brief", self.path, "--cwd", self.dir],
                         ["wave", "review", self.path, "t42", "7", self.base, "--kind", "at-open"]):
                with self.subTest(args=args):
                    direct = driver.call(*args)
                    self.assertEqual(direct.rc, 1, direct.out)
                    self.assertIn("coordinator lease", direct.out)
                    with contextlib.redirect_stdout(io.StringIO()) as diagnostic, self.assertRaisesRegex(wavedrive.LeaseLost, "exit 6"):
                        driver.call(*args, gated=True)
                    self.assertIn("coordinator lease", diagnostic.getvalue())

    def test_a_blocking_at_open_review_is_posted_and_asks_for_a_confirm(self) -> None:
        with self.world() as (gh, gated):
            rc, out, err = self.review()
            asked, ran = gh.calls(), self.claude.calls()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(out, f"WAVE REVIEW t42: o/staging#7 at-open at {self.base[:8]}: verdict=blocking blocking=1 suggestions=2"
                              f" decision=confirm comment={COMMENT} message={self.stem()}.message.md\n")
        gated.assert_called_once_with(self.cfg, "WAVE REVIEW", "t42", True)
        view = ["pr", "view", "7", "--repo", "o/staging", "--json", "state,headRefOid"]
        self.assertEqual(asked, [view, ["issue", "view", "42", "--repo", "o/up", "--json", "comments"], view],
                         "the PR is read before the reviewer runs and again before its review is posted, the issue's scope decisions"
                         " as the prompt is rendered")
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0][:9], ["-p", "--model", "opus", "--output-format", "json", "--no-session-persistence",
                                      "--strict-mcp-config", "--settings", '{"disableAllHooks":true}'])
        self.assertNotIn("--mcp-config", ran[0])
        allowed = ran[0][ran[0].index("--allowedTools") + 1:ran[0].index("--disallowedTools")]
        self.assertEqual(ran[0][ran[0].index("--disallowedTools") + 1:], ["Edit", "Write", "NotebookEdit"])
        repo = os.path.join(self.dir, "repo")
        self.assertIn(f"Bash(git -C {repo} show:*)", allowed)
        self.assertIn("Bash(gh pr diff:*)", allowed)
        # READ-ONLY is the tool list: no bare git or gh, and no verb that moves a checkout or writes to GitHub.
        for entry in allowed:
            self.assertNotIn(entry, ("Bash(git:*)", "Bash(gh:*)", "Bash", "Bash(*)"))
            for verb in (" checkout", " reset", " push", " commit", " stash", " fetch", "pr comment", "pr merge", "gh api", "pr review"):
                self.assertNotIn(verb, entry)
        prompt = self.read(self.stem() + ".prompt.md")
        for want in (f"o/staging#7, head `{self.base}`", "delegation wave wv", "The PR is for issue o/up#42",
                     "`gh issue view 42 --repo o/up --json number,title,body,comments`", f"show origin/main:<path>",
                     f"### Review checkpoint (at-open): head {self.base[:8]}", "VERDICT: blocking (<n> blocking, <m> suggestions)",
                     f"`{os.path.join(self.wavedir, 'briefs', 'brief-t42.md')}`",
                     "task's backend scope for dedicated probes",
                     "project's full-suite requirements for controls",
                     "missing measurements for the PR's predicted consequences",
                     "any such unmeasured consequence is **blocking**",
                     'even if the PR says "Part of"',
                     "When requesting a detector exemption, name what ends it",
                     # ludics#1542: the producer and boundary rules weigh at-open counterexamples too.
                     "Name the producer that could emit it",
                     "outside the boundary the module's header states, is a **suggestion**",
                     "An input inside the stated boundary blocks like any sound\n  finding.",
                     "A rebuttal on that stated boundary holds unless you name a real producer, with a reachable\n  path"):
            self.assertIn(want, prompt)
        self.assertNotIn("confirm review", prompt)
        self.assertNotIn("after-round-six grounds", prompt)
        self.assertNotIn("Past its third", prompt)
        self.assertNotIn("@@", prompt)
        self.assertEqual(self.shim_calls, [
            ["pr-review.sh", "comment", "o/staging#7", "--body-file", self.stem() + ".md", "--coordinator", "Claude Opus 5.5 review checkpoint"],
            ["fleet-worker.sh", "board", "set", "wv", "t42", f"review=blocking@{self.base[:8]}"]])
        self.assertTrue(self.read(self.stem() + ".md").endswith("VERDICT: blocking (1 blocking, 2 suggestions)\n"))
        message = self.read(self.stem() + ".message.md")
        self.assertTrue(message.startswith(f"REVIEW_POSTED 7 {self.base}\nVERDICT: blocking (1 blocking, 2 suggestions)\n"))
        self.assertIn("end your turn with `CONFIRM_REQUEST 7 <head sha>`", message)
        self.assertIn(COMMENT, message)
        record = json.loads(self.read(self.stem() + ".json"))
        self.assertEqual((record["decision"], record["comment"], record["dry_run"], record["verdict"]["blocking"]),
                         ("confirm", COMMENT, False, 1))

    def test_a_verdict_that_does_not_block_says_merge_and_an_unreadable_one_never_does(self) -> None:
        for verdict, word, decision, said in (
                ("VERDICT: suggestions (0 blocking, 2 suggestions)", "suggestions", "merge", "with no CONFIRM_REQUEST"),
                ("VERDICT: clean", "clean", "merge", "with no CONFIRM_REQUEST"),
                ("Looks fine overall, VERDICT: clean I think", "unreadable", "unreadable", "no readable verdict line, so it is taken as blocking")):
            with self.subTest(verdict):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                with self.world(verdict=verdict):
                    rc, out, _ = self.review()
                self.assertEqual(rc, 0, out)
                self.assertIn(f"verdict={word} ", out)
                self.assertIn(f"decision={decision} ", out)
                message = self.read(self.stem() + ".message.md")
                self.assertIn(said, message)
                self.assertEqual("CONFIRM_REQUEST 7 <head sha>" in message, decision == "unreadable")

    def test_a_review_made_is_never_bought_twice(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
            self.shim_calls.clear()
            rc, out, _ = self.review()
            self.assertEqual((rc, len(self.claude.calls()), self.shim_calls), (0, 1, []))
            self.assertTrue(out.endswith(" (already reviewed; --again starts a new round on this head)\n") and f"comment={COMMENT}" in out, out)

    def test_review_board_lease_loss_keeps_the_posted_record(self) -> None:
        with self.world():
            self.shim_rc = {"board set": 6}
            rc, out, _ = self.review()
            self.assertEqual(rc, 6, out)
            rc, out, _ = self.review()
            self.assertEqual(rc, 0, out)
            self.assertIn("already reviewed", out)
            self.assertEqual(len(self.claude.calls()), 1)

    def test_a_post_that_failed_is_posted_by_the_rerun_without_another_review(self) -> None:
        with self.world() as (gh, _):
            self.comment_rc = 1
            rc, out, _ = self.review()
            self.assertEqual(rc, 1)
            self.assertIn("pr-review.sh comment exit 1: the review is not posted", out)
            self.assertEqual(json.loads(self.read(self.stem() + ".json"))["comment"], "")
            self.assertFalse(os.path.exists(self.stem() + ".message.md"), "no message tells a worker of a review nobody can read")
            self.comment_rc = 0
            rc, out, _ = self.review()
            self.assertEqual((rc, len(self.claude.calls()), len(gh.calls())), (0, 1, 4), out)
            self.assertIn(f"decision=confirm comment={COMMENT}", out)

    def test_a_recorded_review_is_not_posted_on_a_pr_that_moved_or_closed(self) -> None:
        with self.world():
            self.assertEqual(self.review("--dry-run")[0], 0)
        for head, state, why in ((C, "OPEN", f"the PR's head is {C}, not {self.base}"), ("", "CLOSED", "the PR is CLOSED, not open")):
            with self.world(head=head, state=state):
                rc, out, _ = self.review()
                self.assertEqual((rc, self.claude.calls(), self.shim_calls), (1, [], []), out)
                self.assertIn(why, out)
                self.assertIn("not posted (a dry run)", self.read(self.stem() + ".message.md"), "the dry run's message stands")

    def test_a_second_call_on_the_same_head_is_refused_while_the_first_holds_it(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "reviews"))
        with open(self.stem() + ".lock", "a") as held, self.world():
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            rc, out, _ = self.review()
            self.assertEqual((rc, self.claude.calls(), self.shim_calls), (1, [], []), out)
            self.assertIn("another call is reviewing this head", out)
            self.assertEqual(self.review(kind="confirm")[0], 1, "the lock is the kind's too: a confirm is its own call")
        with self.world():
            self.assertEqual(self.review()[0], 0, "a lock nobody holds refuses nothing")

    def test_an_ambiguous_post_is_no_verdict_and_posted_records_the_comment_found(self) -> None:
        with self.world():
            self.comment_rc = 3
            rc, out, _ = self.review()
            self.assertEqual(rc, 4)
            self.assertIn("WAVE REVIEW NO VERDICT t42: o/staging#7 at-open", out)
            self.assertIn("re-run with --posted <its URL>", out)
            self.shim_calls.clear()
            rc, out, _ = self.review("--posted", "https://github.com/o/staging/pull/7#issuecomment-9")
            self.assertEqual(rc, 0, out)
            self.assertIn("comment=https://github.com/o/staging/pull/7#issuecomment-9", out)
            rc, out, _ = self.review("--posted", "https://github.com/o/staging/pull/7#issuecomment-9", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (1, 1), "--posted reviews nothing")
            self.assertIn("--posted names a comment, and no review of this head is recorded", out)
            self.assertEqual([c[:3] for c in self.shim_calls], [["fleet-worker.sh", "board", "set"]], "nothing is posted again")

    def test_a_head_the_pr_left_or_a_closed_pr_is_refused_before_the_reviewer(self) -> None:
        for head, state, why in ((C, "OPEN", f"the PR's head is {C}, not {self.base}"), ("", "MERGED", "the PR is MERGED, not open")):
            with self.world(head=head, state=state):
                rc, out, _ = self.review()
                self.assertEqual((rc, self.claude.calls(), self.shim_calls), (1, [], []), out)
                self.assertIn(f"WAVE REVIEW REFUSED t42: o/staging#7 at-open at {self.base[:8]}: {why}", out)
        with self.world(gate=1):
            self.assertEqual((self.review()[0], self.claude.calls()), (1, []), "without the lease nothing is reviewed")
        rc, _, err = self.review(sha="abc")
        self.assertEqual(rc, 2)
        self.assertIn("the head is a full commit SHA", err)

    def test_a_head_that_is_no_commit_of_the_checkout_is_fetched_and_else_refused(self) -> None:
        with self.world(head=C):
            rc, out, _ = self.review(sha=C)
            self.assertEqual((rc, self.claude.calls()), (4, []), out)
            self.assertIn("refs/pull/7/head could not be fetched", out)

    def test_a_dry_run_reviews_and_writes_but_posts_nothing_and_a_real_call_posts_its_review(self) -> None:
        with self.world(state="MERGED") as (_, gated):
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 0, out)
            self.assertIn("WAVE REVIEW NOTE t42: the PR is MERGED, not open (--dry-run goes on)", out)
            self.assertIn("decision=confirm comment=- message=", out)
            gated.assert_not_called()
            self.assertEqual(self.shim_calls, [])
            self.assertIn("not posted (a dry run)", self.read(self.stem() + ".message.md"))
            self.assertTrue(json.loads(self.read(self.stem() + ".json"))["dry_run"])
        with self.world():
            rc, out, _ = self.review()
            self.assertEqual((rc, self.claude.calls()), (0, []), out)
            self.assertIn(f"comment={COMMENT}", out)

    def test_a_reviewer_that_does_not_answer_is_no_verdict(self) -> None:
        for reviewer, why in ((Answer(rc=1, stderr="authentication_failed"), "the reviewer (claude) exited 1 (authentication_failed)"),
                              (Answer(stdout=json.dumps({"is_error": True, "result": "x"})), "ended with no final message"),
                              (Answer(stdout=json.dumps({"is_error": False, "result": "  "})), "ended with no final message"),
                              (Answer(stdout="not json"), "ended with no final message")):
            with self.world(reviewer=reviewer):
                rc, out, _ = self.review()
                self.assertEqual((rc, self.shim_calls), (4, []), out)
                self.assertIn(why, out)
                self.assertFalse(os.path.exists(self.stem() + ".json"))

    def test_a_confirm_reads_the_at_open_review_and_clears_or_holds_the_merge(self) -> None:
        with self.world():
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (1, []))
            self.assertIn("no at-open review of #7 is recorded", out)
            self.assertEqual(self.review()[0], 0)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
        fixed = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        stem = os.path.join(self.wavedir, "reviews", f"7-confirm-{fixed[:12]}")
        with self.world(verdict="VERDICT: clean", head=fixed):
            self.shim_calls.clear()
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertEqual(rc, 0, out)
            self.assertIn("verdict=clean blocking=0 suggestions=0 decision=cleared", out)
            prompt = self.read(stem + ".prompt.md")
            for want in ("This is a confirm review, not a first review", f"at head `{self.base}`", f"`{self.stem()}.md`",
                         f"diff {self.base} {fixed}", f"### Review checkpoint (confirm): head {fixed[:8]}",
                         f"gh pr view 7 --repo o/staging --json comments,reviews --jq {shlex.quote(PR_FEED_FILTER)}",
                         "task's backend scope for dedicated probes",
                         "any such unmeasured consequence is **blocking**",
                         'even if the PR says "Part of"',
                         # ludics#1447: every class in one pass, a producer per counterexample, the boundary
                         # rebuttal, and the round budget with its round-3 remedy.
                         "every distinct failure class you can\nsubstantiate in this pass",
                         "This is confirm round 1 of this PR",
                         "Name the producer that could emit it",
                         "A rebuttal on that stated boundary holds unless you name a real producer, with a reachable\n  path",
                         "a rebuttal on the stated boundary that holds is REBUTTED",
                         "a simpler way to enforce the invariant that keeps failing",
                         "For a parser or scrubber, prefer the\nsmallest input",
                         "Check the last confirm since that at-open.",
                         "a valid `VERDICT: blocking` with a positive blocking count",
                         "a finding with such a citation blocks only on one of ship-pr's after-round-six grounds",
                         "The finding invalidates the central claim or its evidence.",
                         "documented owned base red",
                         "Do not query CI.",
                         "This limit never clears unresolved blockers",
                         "Past its third, only a counterexample with a named producer\nand a reachable path blocks."):
                self.assertIn(want, prompt)
            # ludics#1542: the producer and boundary rules sit once, in the common part, ahead of the round budget.
            for rule in ("When requesting a detector exemption, name what ends it",
                         "Name the producer that could emit it", "A rebuttal on that stated boundary holds unless",
                         "outside the boundary the module's header states, is a **suggestion**"):
                self.assertEqual(prompt.count(rule), 1, rule)
                self.assertLess(prompt.index(rule), prompt.index("This is confirm round 1 of this PR"), rule)
            self.assertTrue(self.read(stem + ".message.md").startswith(f"MERGE CLEARED 7 {fixed}\nVERDICT: clean\n"))
            # The reviewer headed it at-open: the posted review leads with the kind and head reviewed,
            # which is what a merge reads (prreview/checkpoint.py, #1242).
            posted = self.read(stem + ".md")
            self.assertTrue(posted.startswith(f"### Review checkpoint (confirm): head {fixed[:8]}\n\n### Review checkpoint (at-open)"), posted)
            self.assertEqual(self.shim_calls[-1], ["fleet-worker.sh", "board", "set", "wv", "t42", f"confirm=clean@{fixed[:8]}"])
        os.remove(stem + ".json")
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)", head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertIn("decision=findings", out)
            message = self.read(stem + ".message.md")
            self.assertTrue(message.startswith(f"MERGE NOT CLEARED 7 {fixed}\n"))
            self.assertIn("CONFIRM_REQUEST 7 <head sha>", message)

    def test_a_new_round_on_the_same_head_is_asked_for_and_never_inferred(self) -> None:
        """A rebuttal moves no head: the worker's next confirm request names the SHA already reviewed."""
        with self.world():
            self.assertEqual(self.review()[0], 0)
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, _ = self.review(kind="confirm")
            self.assertIn("decision=findings", out)
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, self.claude.calls()), (0, []), "the same call replays: a lost line buys no review")
            self.assertIn("decision=findings", out)
            self.shim_calls.clear()
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertIn("verdict=clean blocking=0 suggestions=0 decision=cleared", out)
            self.assertEqual(self.shim_calls[0][:2], ["pr-review.sh", "comment"], "the new round is posted")
            self.assertTrue(self.read(self.stem("confirm") + ".message.md").startswith(f"MERGE CLEARED 7 {self.base}\n"))
            earlier = json.loads(self.read(self.stem("confirm") + ".r1.json"))
            self.assertEqual((earlier["decision"], earlier["comment"]), ("findings", COMMENT), "the earlier round is kept, set aside")
            self.assertTrue(os.path.exists(self.stem("confirm") + ".r1.md") and os.path.exists(self.stem("confirm") + ".r1.prompt.md"))
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 2), "each --again is a round")
            self.assertTrue(os.path.exists(self.stem("confirm") + ".r2.json"))
        os.remove(self.stem() + ".json")
        with self.world():
            rc, out, _ = self.review("--again")
            self.assertEqual((rc, self.claude.calls()), (1, []))
            self.assertIn("--again starts a new round after a posted review, and this head has none posted", out)
        for args in (["--again", "--dry-run"], ["--again", "--posted", "https://x"]):
            rc, _, err = self.review(*args)
            self.assertEqual(rc, 2)
            self.assertIn("--again starts a new round, to be reviewed and posted", err)

    def test_a_confirm_names_its_round_and_steers_a_stuck_parser_from_round_three(self) -> None:
        """ludics#1447: the round is 1 + the PR's earlier confirms, --again rounds and ambiguous posts included;
        a blocking confirm's message from round 3 steers the worker to accept less rather than repair more, and
        earlier ones do not."""
        steer = "narrow what it accepts to what its producers emit and refuse the rest"
        with self.world():
            self.assertEqual(self.review()[0], 0)
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            for n in (1, 2, 3, 4):
                rc, out, _ = self.review(*(["--again"] if n > 1 else []), kind="confirm")
                self.assertEqual((rc, len(self.claude.calls())), (0, n), out)
                self.assertIn(f"This is confirm round {n} of this PR", self.read(self.stem("confirm") + ".prompt.md"))
                message = self.read(self.stem("confirm") + ".message.md")
                self.assertTrue(message.startswith(f"MERGE NOT CLEARED 7 {self.base}\n"), message)
                # ludics#1767: from the first blocking confirm, a recurring invariant goes to the coordinator.
                self.assertIn("the last line `NEEDS_DESIGN 7 <the invariant's class>`", message)
                self.assertIn("the last two confirms since the latest at-open both have positive blocking counts", message)
                self.assertIn("any earlier confirm since that at-open requested or its fix added", message)
                self.assertIn("Propose one design, considering removal first.", message)
                if n < 3:
                    self.assertNotIn(steer, message)
                else:
                    self.assertIn(f"This was confirm round {n} on this PR", message)
                    self.assertIn(steer, message)
        # Recovery never renumbers a review: a record keeps the round its prompt was rendered with, even after
        # later confirms; a record from before ludics#1447, with no round, is counted afresh.
        record_path = self.stem("confirm") + ".json"
        for kept, steered in ((2, False), (None, True)):
            record = json.loads(self.read(record_path))
            self.assertEqual(record["confirm_round"], 4 if kept == 2 else 2)
            record.update(comment="", post_attempted=True)
            if kept is None:
                del record["confirm_round"]
            else:
                record["confirm_round"] = kept
            with open(record_path, "w", encoding="utf-8") as f:
                json.dump(record, f)
            with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                rc, out, _ = self.review("--posted", COMMENT, kind="confirm")
                self.assertEqual((rc, len(self.claude.calls())), (0, 0), out)
            self.assertEqual(steer in self.read(self.stem("confirm") + ".message.md"), steered, kept)
            self.assertEqual(json.loads(self.read(record_path))["confirm_round"], 4 if kept is None else kept)
        # A confirm whose post was attempted and left ambiguous may be on GitHub: it counts as a round.
        ambiguous = os.path.join(self.wavedir, "reviews", f"7-confirm-{'e' * 12}.json")
        with open(ambiguous, "w", encoding="utf-8") as f:
            json.dump({"verdict": {"word": "blocking"}, "comment": "", "post_attempted": True}, f)
        with self.world(verdict="VERDICT: clean"):
            rc, out, _ = self.review("--again", kind="confirm")
            self.assertIn("decision=cleared", out)
            self.assertIn("This is confirm round 6 of this PR", self.read(self.stem("confirm") + ".prompt.md"))
            self.assertNotIn(steer, self.read(self.stem("confirm") + ".message.md"))

    def test_a_confirm_after_a_review_that_did_not_block_clears_without_a_reviewer(self) -> None:
        with self.world(verdict="VERDICT: suggestions (0 blocking, 1 suggestions)"):
            self.assertEqual(self.review()[0], 0)
            rc, out, _ = self.review(kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertIn("decision=cleared", out)
            self.assertIn("was not blocking, so there is nothing to confirm", self.read(self.stem("confirm") + ".md"))

    def test_measurement_review_prompt_heading_footer_message_and_confirm_on_moved_head(self) -> None:
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base, "--acceptance", "measurement"])
        prep = waveprep.build(self.cfg, path, task, opts)
        self.write("tasks/t42.md", "## Task @@T@@\nMeasure throughput on M4 Max.\n")
        self.write("common.md", "Common\n")
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        with self.world(verdict="VERDICT: clean"):
            rc, out, err = self.review()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("decision=merge", out)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("## Measurement acceptance (blocking gate)", prompt)
        self.assertIn(f"### Review checkpoint (at-open, measurement): head {self.base}", prompt)
        self.assertNotIn("@@", prompt)
        posted = self.read(self.stem() + ".md")
        self.assertTrue(posted.startswith(f"### Review checkpoint (at-open, measurement): head {self.base}\n"), posted)
        self.assertEqual(self.shim_calls[0], [
            "pr-review.sh", "comment", "o/staging#7", "--body-file", self.stem() + ".md",
            "--coordinator", "Claude Opus 5.5 review checkpoint",
        ])
        rec = json.loads(self.read(self.stem() + ".json"))
        self.assertEqual(rec.get("acceptance"), "measurement")
        msg = self.read(self.stem() + ".message.md")
        self.assertIn("this task has measurement acceptance", msg)
        self.assertIn(f"If you push any commit after {self.base}, a measurement you have still counts for the new head only"
                      " when no input its request declared changed", msg)
        self.assertNotIn("re-run the required measurement on the new head", msg)
        self.assertIn("CONFIRM_REQUEST 7 <head sha>", msg)
        # Moving head after a CLEAN measurement at-open MUST invoke the peer reviewer on confirm!
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
        moved = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=moved, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            self.shim_calls.clear()
            rc, out, err = self.review(kind="confirm", sha=moved)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        confirm_prompt = self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.prompt.md"))
        self.assertIn("## Measurement acceptance (blocking gate)", confirm_prompt)
        self.assertIn("was not blocking, but this task has measurement acceptance", confirm_prompt)
        self.assertIn(f"### Review checkpoint (confirm, measurement): head {moved}", confirm_prompt)
        confirm_md = self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.md"))
        self.assertTrue(confirm_md.startswith(f"### Review checkpoint (confirm, measurement): head {moved}\n"), confirm_md)
        self.assertEqual(self.shim_calls[0][-1], "Claude Opus 5.5 review checkpoint")
        self.assertIn("MERGE NOT CLEARED 7 " + moved, self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.message.md")))
        # A subsequent --again confirm at moved with clean verdict clears it.
        with self.world(head=moved, verdict="VERDICT: clean"):
            rc, out, err = self.review("--again", kind="confirm", sha=moved)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=cleared", out)
        self.assertIn("MERGE CLEARED 7 " + moved, self.read(self.path_of(f"reviews/7-confirm-{moved[:12]}.message.md")))

    def path_of(self, rel: str) -> str:
        return os.path.join(self.wavedir, rel)

    # --- MEASURED INPUTS (ludics#1761) ---

    def commit(self, files: dict[str, str | None]) -> str:
        """A commit of the checkout with these files written (None: removed), its SHA."""
        repo = os.path.join(self.dir, "repo")
        for rel, text in files.items():
            path = os.path.join(repo, rel)
            if text is None:
                os.remove(path)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c")
        return git("-C", repo, "rev-parse", "HEAD")

    def measured(self) -> str:
        """The measured commit: a compiler, its benchmark and its committed results."""
        return self.commit({"src/a.ml": "a\n", "src/sub/b.ml": "b\n", "bench/run.py": "run\n", "bench/results/t.csv": "old\n"})

    @staticmethod
    def execution_record(sha: str, request_id: str = "m-1", inputs: list[str] | None = None, state: str = "concluded",
                         verdict: str = "pass", **request: str) -> dict[str, Any]:
        record: dict[str, Any] = {
            "request_id": request_id, "state": state, "verdict": verdict, "observed_sha": sha,
            "request": {"wave": "wv", "worker": "w1-42", "repository": "O/Staging", "kind": "measurement",
                        "execution_host": "gpu-box", "requested_revision": "head-of:claude/w1-42", **request}}
        return record if inputs is None else {**record, "inputs": inputs}

    def prompt_at(self, head: str, *records: dict[str, Any], kind: str = "at-open") -> str:
        """The prompt of a measurement review at ``head``, the registry holding ``records``."""
        manifest = self.path_of("prep/t42.json")
        if not os.path.exists(manifest):
            prep = waveprep.build(self.cfg, *waveprep.parse([self.path, "t42", "--base", self.base, "--acceptance", "measurement"]))
            waveprep.brief_text(prep)
            waveprep.record(prep, waveprep.READY)
            self.assertEqual(json.loads(self.read(manifest))["launch"]["worker"], "w1-42")
        self.registry = Done(0, json.dumps(records))
        with self.world(head=head, verdict="VERDICT: clean"):
            rc, out, err = self.review(kind=kind, sha=head)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out + err)
            self.assertEqual([call.kwargs["options"] for call in self.listed.call_args_list], [{"compact": True}],
                             "one read, the concluded records included")
        self.assertTrue(self.read(self.path_of(f"reviews/7-{kind}-{head[:12]}.md")).startswith(
            f"### Review checkpoint ({kind}, measurement): head {head}\n"), "the checkpoint names the head, never the measured commit")
        return self.read(self.path_of(f"reviews/7-{kind}-{head[:12]}.prompt.md"))

    def test_a_measurement_at_an_earlier_commit_is_said_unchanged_when_no_declared_input_changed(self) -> None:
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n", "doc/odd\nname.md": "x\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, inputs=["src/", "bench/*.py"]))
        self.assertIn(f"- `m-1` on gpu-box, measured at `{measured}`: UNCHANGED: no declared input changed;"
                      " declared inputs src/, 'bench/*.py'. Other paths changed since: bench/results/t.csv, $'doc/odd\\nname.md'.\n", prompt)
        self.assertIn("`UNCHANGED`: evidence for `" + head, prompt)
        self.assertNotIn("actually ran on the exact reviewed head", prompt)

    def test_a_changed_input_is_named_and_still_blocks(self) -> None:
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n", "src/sub/b.ml": "B\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, inputs=["src/*.ml", "bench/*.py"]))
        self.assertIn(f"measured at `{measured}`: CHANGED: 1 path(s) among its declared inputs 'src/*.ml', 'bench/*.py' changed since:"
                      " src/sub/b.ml ('src/*.ml').\n", prompt)
        self.assertIn("`CHANGED`: relying on it is **blocking**, also where you find that the benchmark never reaches", prompt)
        self.assertIn("`--over-checkpoint`, which a parity run at", prompt)
        self.assertNotIn("no declared input changed", prompt)

    def test_a_request_with_no_inputs_keeps_the_exact_head_rule(self) -> None:
        measured = self.measured()
        head = self.commit({"bench/results/t.csv": "new\n"})
        prompt = self.prompt_at(head, self.execution_record(measured))
        self.assertIn(f"measured at `{measured}`: EXACT HEAD ONLY: its request declared no inputs", prompt)
        self.assertIn("`EXACT HEAD ONLY`, or no line: only a run at exactly `" + head + "` counts", prompt)
        self.assertNotIn("no declared input changed", prompt)

    def test_a_measurement_at_the_head_needs_no_inputs(self) -> None:
        head = self.measured()
        prompt = self.prompt_at(head, self.execution_record(head, "bare"), self.execution_record(head, "dead", inputs=["nothing"]))
        for name in ("bare", "dead"):
            self.assertIn(f"- `{name}` on gpu-box, measured at `{head}`: AT HEAD: it measured the reviewed head.\n", prompt)

    def test_a_pattern_naming_no_file_bounds_nothing_and_never_hides_a_changed_input(self) -> None:
        measured = self.measured()
        head = self.commit({"src/a.ml": "A\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, "dead", inputs=["bench/", "src"]),
                                self.execution_record(measured, "both", inputs=["src", "src/a.ml"]))
        self.assertIn("`dead` on gpu-box, measured at `" + measured + "`: EXACT HEAD ONLY: src among its declared inputs bench/, src"
                      " names no file at the measured commit", prompt)
        self.assertIn("`both` on gpu-box, measured at `" + measured + "`: CHANGED: 1 path(s) among its declared inputs src, src/a.ml"
                      " changed since: src/a.ml (src/a.ml).", prompt)

    def test_an_input_renamed_away_and_one_added_are_changes(self) -> None:
        measured = self.measured()
        head = self.commit({"src/a.ml": None, "lib/a.ml": "a\n", "new/x.ml": "x\n"})
        prompt = self.prompt_at(head, self.execution_record(measured, "gone", inputs=["src/"]),
                                self.execution_record(measured, "added", inputs=["new/"]))
        self.assertIn("changed since: src/a.ml (src/).", prompt)
        self.assertIn("changed since: new/x.ml (new/).", prompt)

    def test_each_run_has_its_own_line_and_one_commit_is_read_once(self) -> None:
        measured = self.measured()
        head = self.commit({"src/a.ml": "A\n"})
        ran = wavereview.git
        with mock.patch.object(wavereview, "git", side_effect=ran) as called:
            prompt = self.prompt_at(head, self.execution_record(measured, "old", inputs=["src/"]),
                                    self.execution_record(measured, "other-box", inputs=["bench/"], execution_host="mac"),
                                    self.execution_record(measured, "third-box", inputs=["bench/run.py"], execution_host="rog"),
                                    self.execution_record(head, "redone", inputs=["src/"]))
            for verb in ("diff", "ls-tree"):
                self.assertEqual(sum(measured in call.args and call.args[1] == verb for call in called.call_args_list), 1, verb)
        self.assertIn("`old` on gpu-box, measured at `" + measured + "`: CHANGED", prompt)
        self.assertIn("`other-box` on mac, measured at `" + measured + "`: UNCHANGED", prompt)
        self.assertIn("`third-box` on rog, measured at `" + measured + "`: UNCHANGED", prompt)
        self.assertIn("`redone` on gpu-box, measured at `" + head + "`: AT HEAD", prompt)
        self.assertIn("a run that a later one replaces does not\n  block", prompt)

    def test_a_rebased_head_is_compared_across_the_siblings_merged_meanwhile(self) -> None:
        # ludics#1765: the measured commit is no ancestor of the head, and the comparison spans main's merges.
        repo = os.path.join(self.dir, "repo")
        fork = self.measured()
        for sibling, said in (("doc/b.md", "UNCHANGED: no declared input changed"), ("src/a.ml", "changed since: src/a.ml (src/).")):
            with self.subTest(sibling):
                shutil.rmtree(self.path_of("reviews"), ignore_errors=True)
                git("-C", repo, "checkout", "-q", "-B", "task", fork)
                measured = self.commit({"bench/run.py": f"run for {sibling}\n"})
                self.prompt_at(measured, self.execution_record(measured, inputs=["src/", "bench/run.py"]))
                git("-C", repo, "checkout", "-q", "-B", "advanced", fork)
                self.commit({sibling: "sibling\n"})
                git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "cherry-pick", measured)
                head = self.commit({"bench/results/t.csv": "new\n"})
                self.assertNotEqual(git("-C", repo, "merge-base", measured, head), measured)
                prompt = self.prompt_at(head, self.execution_record(measured, inputs=["src/", "bench/run.py"]), kind="confirm")
                self.assertIn(said, prompt)
                self.assertIn("a measurement as *Measurement acceptance* above says", prompt)

    def test_a_list_of_changed_paths_cut_short_names_the_file_that_holds_it_whole(self) -> None:
        measured = self.measured()
        paths = [f"doc/{n:02}.md" for n in range(5)]
        head = self.commit({path: "x\n" for path in paths})
        with mock.patch.object(wavereview, "SHOWN_PATHS", 3):
            prompt = self.prompt_at(head, self.execution_record(measured, "others", inputs=["src/"]),
                                    self.execution_record(measured, "inputs", inputs=["src/", "doc/*.md"]))
        for number, said, rows in (
                (1, "doc/00.md, doc/01.md, doc/02.md", [[path] for path in paths]),
                (2, "doc/00.md ('doc/*.md'), doc/01.md ('doc/*.md'), doc/02.md ('doc/*.md')", [[path, "doc/*.md"] for path in paths])):
            whole = self.path_of(f"reviews/7-at-open-{head[:12]}.changed-{number}.txt")
            self.assertIn(f" changed since: {said} and 2 more (all 5, one JSON array a line: `{whole}`).", prompt)
            self.assertEqual([json.loads(line) for line in self.read(whole).splitlines()], rows)

    def test_a_cut_list_under_the_longest_request_id_survives_another_round(self) -> None:
        # The registry keeps a record as <request id>.json, so an id may nearly fill a file name by itself.
        request, measured = "m" * 250, self.measured()
        head = self.commit({f"src/{n}.ml": "x\n" for n in range(3)})
        whole = self.path_of(f"reviews/7-at-open-{head[:12]}.changed-1.txt")
        with mock.patch.object(wavereview, "SHOWN_PATHS", 1):
            prompt = self.prompt_at(head, self.execution_record(measured, request, inputs=["src/"]))
            rows = self.read(whole)
            self.assertEqual(len(rows.splitlines()), 3)
            with self.world(head=head, verdict="VERDICT: clean"):
                rc, out, err = self.review("--again", sha=head)
            self.assertEqual(rc, 0, out + err)
        for text in (prompt, self.read(self.path_of(f"reviews/7-at-open-{head[:12]}.prompt.md"))):
            self.assertIn(f"- `{request}` on gpu-box", text)
            self.assertIn(f"`{whole}`", text)
        self.assertEqual((self.read(whole), self.read(whole.replace(".changed-", ".r1.changed-"))), (rows, rows))

    def test_a_measured_commit_that_cannot_be_fetched_is_never_unchanged(self) -> None:
        gone = "f" * 40
        prompt = self.prompt_at(self.base, self.execution_record(gone, inputs=["src/"]))
        self.assertIn(f"measured at `{gone}`: EXACT HEAD ONLY: the measured commit could not be fetched", prompt)

    def test_only_this_workers_concluded_passing_measurements_are_lines(self) -> None:
        measured, inputs = self.measured(), ["src/"]
        prompt = self.prompt_at(
            measured,
            *(self.execution_record(measured, f"not-{key}", inputs, **{key: value}) for key, value in (
                ("wave", "wv2"), ("worker", "w1-43"), ("repository", "o/other"), ("kind", "correctness"),
                ("state", "running"), ("verdict", "fail"))))
        self.assertNotIn("`not-", prompt)
        self.assertIn("- EXACT HEAD ONLY: the registry holds no concluded, passing measurement of worker `w1-42` in this wave.", prompt)

    def test_an_unread_registry_refuses_and_a_task_without_a_worker_or_acceptance_never_asks_it(self) -> None:
        for args, said in (((), None), (("--acceptance", "measurement"), "no launch record names this task's worker")):
            with self.subTest(args), self.world(verdict="VERDICT: clean"):
                shutil.rmtree(self.path_of("reviews"), ignore_errors=True)
                self.assertEqual(self.review(*args)[0], 0)
                self.listed.assert_not_called()
                prompt = self.read(self.stem() + ".prompt.md")
                self.assertEqual("## Measurement acceptance" in prompt, said is not None)
                self.assertIn(said or "", prompt)
        shutil.rmtree(self.path_of("reviews"))
        self.prompt_at(self.base)
        for answer in (Done(4, ""), Done(0, "{}")):
            with self.subTest(answer):
                shutil.rmtree(self.path_of("reviews"))
                self.registry = answer
                self.shim_calls.clear()
                with self.world():
                    rc, out, _ = self.review()
                    self.assertEqual((rc, self.claude.calls(), self.shim_calls), (4, [], []), out)
                self.assertIn("the execution registry could not be read for this task's measurements", out)

    def test_measurement_replay_binding_refuses_ordinary_record_and_preserves_on_recovery(self) -> None:
        # An ordinary (non-measurement) confirm record cannot be replayed as a measurement confirm.
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
            self.assertEqual(self.review(kind="confirm")[0], 0)
            rc, out, _ = self.review("--acceptance", "measurement", kind="confirm")
            self.assertEqual(rc, 1, out)
            self.assertIn("was recorded without measurement acceptance", out)
        # Crash recovery of an unposted measurement review preserves acceptance even if --acceptance is omitted.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.comment_rc = 1
            rc, out, _ = self.review("--acceptance", "measurement")
            self.assertEqual(rc, 1, out)
            self.comment_rc = 0
        with self.world(verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, err = self.review()
            self.assertEqual((rc, len(self.claude.calls())), (0, 0), out + err)
            self.assertEqual(self.shim_calls[0][-1], "Claude Opus 5.5 review checkpoint")
            self.assertEqual(json.loads(self.read(self.stem() + ".json")).get("acceptance"), "measurement")

    def test_cached_synthetic_confirm_is_invalidated_by_newer_blocking_at_open_and_confirm_carries_measurement(self) -> None:
        # Local review P1: a cached synthetic confirm (--dry-run) must NOT be reposted after a newer blocking at-open.
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
            rc, out, _ = self.review("--acceptance", "measurement", "--dry-run", kind="confirm")
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out)
            self.assertTrue(json.loads(self.read(self.stem("confirm") + ".json")).get("synthetic"))
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-2"):
                self.assertEqual(self.review("--acceptance", "measurement", "--again")[0], 0)
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        # Astra #1: a cached NON-synthetic confirm (--dry-run on B after clean at-open on A) must NOT be
        # reposted after a newer blocking at-open is posted on B.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "b1")
        hb = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=hb, verdict="VERDICT: clean"):
            rc, out, err = self.review("--acceptance", "measurement", "--dry-run", kind="confirm", sha=hb)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out + err)
            self.assertFalse(json.loads(self.read(self.path_of(f"reviews/7-confirm-{hb[:12]}.json"))).get("synthetic", False))
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-2"):
                self.assertEqual(self.review("--acceptance", "measurement", sha=hb)[0], 0)
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        # Astra #2: an unpublished at-open --dry-run on B must NOT suppress the reviewer on a live confirm on B.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
        with self.world(head=hb, verdict="VERDICT: clean"):
            self.assertEqual(self.review("--acceptance", "measurement", "--dry-run", sha=hb)[0], 0)
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        # Local review P2: a PR upgraded to measurement via a posted confirm stays measurement-gated on a later confirm.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.assertEqual(self.review()[0], 0)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "m1")
        h1 = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=h1, verdict="VERDICT: clean"):
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=h1)
            self.assertEqual((rc, len(self.claude.calls())), (0, 1), out + err)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "m2")
        h2 = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=h2, verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, err = self.review(kind="confirm", sha=h2)
            called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertEqual(self.shim_calls[0][-1], "Claude Opus 5.5 review checkpoint")
        self.assertEqual(json.loads(self.read(self.path_of(f"reviews/7-confirm-{h2[:12]}.json"))).get("acceptance"), "measurement")

        # Astra confirm round 5 #1: a Codex retry after a newer blocking at-open must use a fresh
        # per-invocation answer file so a JSONL-only blocking retry can never read a stale clean
        # `.answer.md` from an earlier run.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"}), f)
        clean_md = f"### Review checkpoint (confirm, measurement): head {hb}\n\nAll good.\n\nVERDICT: clean\n"
        blocking_md = f"### Review checkpoint (confirm, measurement): head {hb}\n\n1. Missing hardware.\n\nVERDICT: blocking (1 blocking, 0 suggestions)\n"
        blocking_jsonl = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": blocking_md}}) + "\n"

        def run_codex_review(head: str, kind: str, codex_answer: Answer, *extra: str, post_url: str = "") -> tuple[int, str, str, list[list[str]]]:
            with (FakeTool("gh") as gh, FakeTool("codex") as codex,
                  mock.patch.object(wavereview, "anchor_gate", return_value=0),
                  mock.patch.object(wavereview, "post", return_value=post_url or "https://github.com/o/staging/pull/7#issuecomment-600"),
                  mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
                gh.route(
                    (When(prefix=("pr", "view", "7"), has=("state,headRefOid",)),
                     Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))),
                    (When(prefix=("pr", "view", "7"), has=("title,body,headRefOid,baseRefOid,comments,reviews",)),
                     Answer(stdout=json.dumps({"title": "PR 7", "body": "body", "headRefOid": head,
                                               "baseRefOid": self.base, "comments": [], "reviews": []}))),
                    (When(prefix=("issue", "view", "42")),
                     Answer(stdout=json.dumps({"number": 42, "title": "Issue 42", "body": "desc", "comments": []}))),
                    (When(prefix=("api", "--method", "GET")), Answer(stdout="[]\n")),
                )
                codex.route((When(has=("gpt-6.3-astra", "read-only")), codex_answer))
                rc_r, out_r, err_r = self.review("--acceptance", "measurement", *extra, kind=kind, sha=head)
                return rc_r, out_r, err_r, codex.calls()

        # 1. Posted clean measurement at-open on base (#600), then dry-run clean confirm on hb via `-o`.
        rc_a, out_a, err_a, _ = run_codex_review(
            self.base, "at-open", Answer(file_flag="-o", file_text=f"### Review checkpoint (at-open, measurement): head {self.base}\n\nVERDICT: clean\n"),
            post_url="https://github.com/o/staging/pull/7#issuecomment-600",
        )
        self.assertEqual(rc_a, 0, out_a + err_a)
        rc_d, out_d, err_d, calls_d = run_codex_review(
            hb, "confirm", Answer(file_flag="-o", file_text=clean_md), "--dry-run",
        )
        self.assertEqual((rc_d, len(calls_d)), (0, 1), out_d + err_d)
        # Plant a stale legacy `<stem>.answer.md` too (e.g. from an older process or crash).
        stale_answer = self.path_of(f"reviews/7-confirm-{hb[:12]}.answer.md")
        wavereview.write_atomically(stale_answer, clean_md)
        # 2. Newer blocking measurement at-open lands on hb (#601).
        rc_b, out_b, err_b, _ = run_codex_review(
            hb, "at-open", Answer(file_flag="-o", file_text=f"### Review checkpoint (at-open, measurement): head {hb}\n\nVERDICT: blocking (1 blocking, 0 suggestions)\n"),
            post_url="https://github.com/o/staging/pull/7#issuecomment-601",
        )
        self.assertEqual(rc_b, 0, out_b + err_b)
        # 3. Live confirm retry on hb returns a blocking verdict via JSONL ONLY (does not write `-o`).
        rc_c, out_c, err_c, calls_c = run_codex_review(
            hb, "confirm", Answer(stdout=blocking_jsonl),
            post_url="https://github.com/o/staging/pull/7#issuecomment-602",
        )
        self.assertEqual((rc_c, len(calls_c)), (0, 1), out_c + err_c)
        self.assertIn("verdict=blocking blocking=1", out_c)
        self.assertIn("decision=findings", out_c)
        self.assertIn("VERDICT: blocking (1 blocking, 0 suggestions)", self.read(self.path_of(f"reviews/7-confirm-{hb[:12]}.md")))
        o_first = calls_d[0][calls_d[0].index("-o") + 1]
        o_second = calls_c[0][calls_c[0].index("-o") + 1]
        self.assertNotEqual(o_first, o_second)
        self.assertFalse(os.path.exists(o_second))

    def test_confirm_publish_revalidates_at_open_under_per_pr_lock(self) -> None:
        # Astra confirm #1 (interleaving A): cached clean confirm passes line 903's first identity check,
        # then an in-flight `at-open --again` posts a blocking at-open before the confirm enters publish_lock.
        with self.world(verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-100"):
                self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
            rc, out, err = self.review("--acceptance", "measurement", "--dry-run", kind="confirm")
            self.assertEqual(rc, 0, out + err)

        interleaved: list[int] = []
        posted_by_confirm: list[str] = []

        def land_blocker_after_initial_check(*_args: Any, **_kwargs: Any) -> int:
            if not interleaved:
                interleaved.append(1)
                with (mock.patch.object(wavereview, "anchor_gate", return_value=0),
                      mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-101")):
                    rc_bg, out_bg, err_bg = self.review("--acceptance", "measurement", "--again")
                    self.assertEqual(rc_bg, 0, out_bg + err_bg)
            return 0

        def forbid_confirm_post(_cfg: Any, call: Any) -> str:
            posted_by_confirm.append(call.kind)
            return "https://github.com/o/staging/pull/7#issuecomment-102"

        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with (mock.patch.object(wavereview, "anchor_gate", side_effect=land_blocker_after_initial_check),
                  mock.patch.object(wavereview, "post", side_effect=forbid_confirm_post)):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
        self.assertEqual(interleaved, [1])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("changed before this confirm posted", out)
        self.assertEqual(posted_by_confirm, [], "stale cached confirm must not post clearance after a newer blocker")
        self.assertEqual(json.loads(self.read(self.stem("confirm") + ".json"))["comment"], "")
        # Next retry invalidates the stale cache at the initial check and runs the reviewer against the blocker.
        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-103"):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)

        # Interleaving B: real per-PR publish_lock blocks confirm publication until an in-flight at-open
        # finishes writing its posted blocking record, then confirm revalidates under the lock and refuses.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-200"):
                self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
            self.assertEqual(self.review("--acceptance", "measurement", "--dry-run", kind="confirm")[0], 0)

        lock_path = self.path_of("reviews/7.publish.lock")
        at_gate = threading.Event()
        holder_ready = threading.Event()
        thread_errors: list[BaseException] = []

        def hold_and_publish_blocker() -> None:
            try:
                with open(lock_path, "a", encoding="utf-8") as lk:
                    fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
                    try:
                        holder_ready.set()
                        at_gate.wait(timeout=5.0)
                        time.sleep(0.05)
                        # Publish a blocking at-open round while holding 7.publish.lock.
                        wavereview.write_atomically(self.stem("at-open") + ".r1.json", self.read(self.stem("at-open") + ".json"))
                        wavereview.write_atomically(self.stem("at-open") + ".json", json.dumps({
                            "task": "t42", "pr": "7", "kind": "at-open", "sha": self.base, "at": "2026-11-29T23:59:59Z",
                            "verdict": {"word": "blocking", "blocking": 1, "suggestions": 0, "line": "VERDICT: blocking (1 blocking, 0 suggestions)"},
                            "decision": "confirm", "review": self.stem("at-open") + ".md", "message": self.stem("at-open") + ".message.md",
                            "comment": "https://github.com/o/staging/pull/7#issuecomment-201", "dry_run": False, "acceptance": "measurement",
                        }) + "\n")
                    finally:
                        fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
            except BaseException as exc:
                thread_errors.append(exc)

        worker = threading.Thread(target=hold_and_publish_blocker, daemon=True)
        worker.start()
        self.assertTrue(holder_ready.wait(timeout=5.0))
        posted_b: list[str] = []

        def signal_gate(*_args: Any, **_kwargs: Any) -> int:
            at_gate.set()
            return 0

        def forbid_post_b(_cfg: Any, call: Any) -> str:
            posted_b.append(str(call.kind))
            return "https://x/9"

        with self.world(verdict="VERDICT: clean"):
            with (mock.patch.object(wavereview, "anchor_gate", side_effect=signal_gate),
                  mock.patch.object(wavereview, "post", side_effect=forbid_post_b)):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
        worker.join(timeout=5.0)
        self.assertEqual(thread_errors, [])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("changed before this confirm posted", out)
        self.assertEqual(posted_b, [])

        # Interleaving C (Astra confirm round 2/3 #1): after confirm's initial identity check, an
        # `at-open --again` posts a blocker but `pr-review.sh comment` loses GitHub's response
        # (exit 3, signal kill -9 / 137, or exit 0 without a usable URL), leaving post_attempted=True
        # and comment="". The waiting confirm must refuse instead of falling back to `.r1.json`.
        for case_name, helper_rc, helper_out in (
            ("exit-3", 3, ""),
            ("sigkill", -9, ""),
            ("shell-sigkill", 137, ""),
            ("exit-0-no-url", 0, "ok\n"),
        ):
            with self.subTest(ambiguous_post=case_name):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"))
                with self.world(verdict="VERDICT: clean"):
                    with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-300"):
                        self.assertEqual(self.review("--acceptance", "measurement")[0], 0)
                    self.assertEqual(self.review("--acceptance", "measurement", "--dry-run", kind="confirm")[0], 0)

                interleaved_c: list[int] = []
                posted_c: list[str] = []
                real_post = wavereview.post
                real_run = wavereview.run

                def run_ambiguous_comment(argv: list[str], **kwargs: Any) -> Done:
                    if len(argv) >= 2 and argv[1] == "comment":
                        return Done(helper_rc, helper_out)
                    return real_run(argv, **kwargs)

                def land_ambiguous_blocker_after_initial_check(*_args: Any, **_kwargs: Any) -> int:
                    if not interleaved_c:
                        interleaved_c.append(1)
                        with (mock.patch.object(wavereview, "anchor_gate", return_value=0),
                              mock.patch.object(wavereview, "run", side_effect=run_ambiguous_comment)):
                            rc_bg, out_bg, err_bg = self.review("--acceptance", "measurement", "--again")
                            self.assertEqual(rc_bg, 4, out_bg + err_bg)
                            self.assertIn("may or may not be posted", out_bg)
                    return 0

                def post_for_c(cfg: Any, call: Any) -> str:
                    if call.kind == "at-open":
                        return real_post(cfg, call)
                    posted_c.append(str(call.kind))
                    return "https://github.com/o/staging/pull/7#issuecomment-302"

                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    with (mock.patch.object(wavereview, "anchor_gate", side_effect=land_ambiguous_blocker_after_initial_check),
                          mock.patch.object(wavereview, "post", side_effect=post_for_c)):
                        rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                self.assertEqual(interleaved_c, [1])
                self.assertEqual(rc, 1, out + err)
                self.assertIn("an unposted live at-open review of #7", out)
                self.assertEqual(posted_c, [], f"confirm must not post while {case_name} live at-open is unresolved")
                self.assertTrue(json.loads(self.read(self.stem("at-open") + ".json")).get("post_attempted"))
                self.assertEqual(json.loads(self.read(self.stem("confirm") + ".json"))["comment"], "")
                # Once --posted recovery resolves the ambiguous at-open, confirm invalidates its stale cache and runs the reviewer.
                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    rc_rec, out_rec, err_rec = self.review("--acceptance", "measurement", "--posted",
                                                           "https://github.com/o/staging/pull/7#issuecomment-301")
                    self.assertEqual(rc_rec, 0, out_rec + err_rec)
                with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
                    with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-303"):
                        rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                        called = len(self.claude.calls())
                self.assertEqual((rc, called), (0, 1), out + err)
                self.assertIn("decision=findings", out)

        # Codex Round 2 P2: a live at-open aborted before post() (e.g. PR head moved while the
        # reviewer ran, so publication-time check_head refused) or failing post() with definite
        # exit 1 must NOT carry post_attempted and must NOT deadlock live confirms on later heads.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved-during-review")
        hb = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        head_reads = [0]
        real_check_head = wavereview.check_head

        def move_head_on_second_check(cfg: Any, call: Any) -> None:
            head_reads[0] += 1
            if head_reads[0] == 2:
                raise call.refused(f"the PR's head is {hb}, not {call.sha}; nothing reviewed")
            real_check_head(cfg, call)

        with self.world(verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "check_head", side_effect=move_head_on_second_check):
                rc, out, err = self.review("--acceptance", "measurement")
        self.assertEqual(rc, 1, out + err)
        aborted = json.loads(self.read(self.stem("at-open") + ".json"))
        self.assertEqual((aborted["comment"], aborted["dry_run"], aborted.get("post_attempted")), ("", False, None))
        with self.world(head=hb, verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-400"):
                self.assertEqual(self.review("--acceptance", "measurement", sha=hb)[0], 0)
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-401"):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("decision=cleared", out)

        # Codex Round 3 P2: an exit-3 at-open on head A can still be recovered with --posted after
        # the PR head advances to B, unblocking live confirms on B.
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        with self.world(verdict="VERDICT: clean"):
            self.comment_rc = 3
            try:
                self.assertEqual(self.review("--acceptance", "measurement")[0], 4)
            finally:
                self.comment_rc = 0
        with self.world(head=hb, verdict="VERDICT: clean"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-501"):
                self.assertEqual(self.review("--acceptance", "measurement", sha=hb)[0], 0)
            # While A's exit-3 record is unresolved, live confirm on B is held.
            rc_held, out_held, _ = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            self.assertEqual(rc_held, 1, out_held)
            self.assertIn("has an ambiguous publication", out_held)
            # Recover A with --posted even though PR head is now hb (not self.base).
            rc_rec, out_rec, err_rec = self.review("--acceptance", "measurement", "--posted",
                                                   "https://github.com/o/staging/pull/7#issuecomment-500")
            self.assertEqual(rc_rec, 0, out_rec + err_rec)
            # Live confirm on B now succeeds against B's newer at-open (#501 > #500).
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-502"):
                rc_ok, out_ok, err_ok = self.review("--acceptance", "measurement", kind="confirm", sha=hb)
            self.assertEqual(rc_ok, 0, out_ok + err_ok)
            self.assertIn("decision=cleared", out_ok)

    def test_live_confirm_refuses_when_recovered_at_open_urls_cannot_establish_order(self) -> None:
        # Astra confirm round 2 #5: clean measurement at-open on A hits exit 3, blocking measurement
        # at-open posts on B (#101), then A is recovered via --posted with a REST URL carrying a query
        # string (unparseable comment ID, giving A the newest local `at`). Restoring head to A and
        # running live confirm must refuse rather than falling back to local `at` and clearing synthetically.
        with self.world(verdict="VERDICT: clean"):
            self.comment_rc = 3
            try:
                rc, out, err = self.review("--acceptance", "measurement")
                self.assertEqual(rc, 4, out + err)
            finally:
                self.comment_rc = 0
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "b-order")
        hb = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        with self.world(head=hb, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-101"):
                rc, out, err = self.review("--acceptance", "measurement", sha=hb)
                self.assertEqual(rc, 0, out + err)
        # Recover A with an unparseable query-string REST URL (newest local timestamp).
        with self.world(head=self.base, verdict="VERDICT: clean"):
            rc, out, err = self.review("--acceptance", "measurement", "--posted",
                                       "https://api.github.com/repos/o/staging/issues/comments/100?foo=1")
            self.assertEqual(rc, 0, out + err)
        # Live confirm on A must refuse (no synthetic clearance posted, no reviewer bypassed).
        with self.world(head=self.base, verdict="VERDICT: clean"):
            self.shim_calls.clear()
            rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
            called = len(self.claude.calls())
        self.assertEqual((rc, called, self.shim_calls), (1, 0, []), out + err)
        self.assertIn("cannot determine the latest posted at-open checkpoint of #7", out)
        self.assertFalse(os.path.exists(self.stem("confirm") + ".json"))
        # Control: when A carries its canonical REST URL (parseable ID 100 < B's 101) despite the newer
        # local `at`, live confirm selects blocking B (#101) and invokes the reviewer instead of short-circuiting.
        rec_a = json.loads(self.read(self.stem("at-open") + ".json"))
        rec_a["comment"] = "https://api.github.com/repos/o/staging/issues/comments/100"
        wavereview.write_atomically(self.stem("at-open") + ".json", json.dumps(rec_a) + "\n")
        with self.world(head=self.base, verdict="VERDICT: blocking (1 blocking, 0 suggestions)"):
            with mock.patch.object(wavereview, "post", return_value="https://github.com/o/staging/pull/7#issuecomment-102"):
                rc, out, err = self.review("--acceptance", "measurement", kind="confirm")
                called = len(self.claude.calls())
        self.assertEqual((rc, called), (0, 1), out + err)
        self.assertIn("decision=findings", out)
        self.assertIn(f"at head `{hb}`", self.read(self.stem("confirm") + ".prompt.md"))

    def test_a_source_task_is_judged_against_its_brief(self) -> None:
        with self.world():
            rc, out, _ = self.review("--source", "1910", task="p8")
            self.assertEqual((rc, self.claude.calls()), (1, []))
            self.assertIn(f"a --source task is judged against its brief, and {self.wavedir}/briefs/brief-p8.md is no file", out)
            os.makedirs(os.path.join(self.wavedir, "briefs"))
            self.write("briefs/brief-p8.md", "## The task\n")
            rc, out, _ = self.review("--source", "1910", task="p8")
            self.assertEqual(rc, 0, out)
            prompt = self.read(self.stem() + ".prompt.md")
            self.assertIn("proposed by the work on\no/up#1910", prompt)
            self.assertIn(f"`{self.wavedir}/briefs/brief-p8.md`", prompt)
            self.assertNotIn("gh issue view", prompt)

    def test_review_infers_a_post_wave_source_from_its_prep_manifest(self) -> None:
        path, task, opts = waveprep.parse([self.path, "p8", "--source", "1910", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("briefs/brief-p8.md", waveprep.brief_text(prep))
        waveprep.record(prep, waveprep.READY)
        # The launch record also suffices for tasks prepared before the section was recorded.
        manifest = json.loads(self.read(prep.manifest))
        manifest.pop("task_section", None)
        self.write("prep/p8.json", json.dumps(manifest))
        with self.world():
            rc, out, err = self.review(task="p8")
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("proposed by the work on\no/up#1910", prompt)
        self.assertNotIn("gh issue view", prompt)

    def test_review_uses_the_brief_for_a_legacy_manifest_without_launch_metadata(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "prep"))
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("prep/p8.json", json.dumps({"task": "p8", "wave": "wv", "done": [waveprep.READY]}))
        self.write("briefs/brief-p8.md", "## The task\n")
        with self.world():
            rc, out, err = self.review("--source", "1910", task="p8")
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn(f"`{self.wavedir}/briefs/brief-p8.md`", prompt)
        self.assertIn("proposed by the work on\no/up#1910", prompt)

    def prep_issue_override(self) -> None:
        path, task, opts = waveprep.parse([self.path, "t42", "--issue", "99", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)

    def test_review_uses_the_prepared_issue_instead_of_the_task_number(self) -> None:
        self.prep_issue_override()
        with self.world():
            rc, out, err = self.review()
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("The PR is for issue o/up#99", prompt)
        self.assertIn("# Task t42: o/up#99", prompt)

    def test_review_refuses_a_subject_that_conflicts_with_the_prepared_scope(self) -> None:
        self.prep_issue_override()
        with self.world():
            rc, out, err = self.review("--issue", "42")
            self.assertEqual(self.claude.calls(), [])
        self.assertEqual(rc, 2, out + err)
        self.assertIn("the subject 'o/up#42' differs from prep for 't42'", err)

    def test_at_open_carries_the_rendered_task_scope_beside_the_issue(self) -> None:
        self.write("tasks/t42.md", "# Task @@T@@\n\nVerification for @@ISSUE@@ is cc only. Live GPU evidence is out of scope.\n")
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        self.write("tasks/t42.md", "This edit came after prep.\n")
        with self.world():
            rc, out, err = self.review()
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        self.assertIn("Omit blocking findings based solely on requirements the task\nexplicitly excludes.", prompt)
        self.assertIn("## Assigned scope\n\n# Task t42\n\nVerification for o/up#42 is cc only."
                      " Live GPU evidence is out of scope.\n", prompt)
        self.assertNotIn("This edit came after prep.", prompt)
        self.assertNotIn("@@", prompt)

    def scoped(self, *comments: dict[str, Any]) -> None:
        """The task's issue answers with these comments to the scope-decision read."""
        self.scope = Answer(stdout=json.dumps({"comments": [{"authorAssociation": "OWNER", "createdAt": "2026-12-09T05:03:37Z",
                                                            "url": "https://x/c", **c}
                                                           for c in comments]}))

    def test_scope_decisions_on_the_issue_are_quoted_as_part_of_the_assignment_at_open_and_at_confirm(self) -> None:
        """ludics#1693: a narrowing the coordinator posted under ``## Scope decision (<wave>, <task>)`` reaches both prompts, after
        the task section, oldest first; every other comment stays out (wavereview.py's SCOPE DECISIONS boundary)."""
        self.write("tasks/t42.md", "# Task @@T@@\n\nShip items 1 to 4 of @@ISSUE@@.\n")
        path, task, opts = waveprep.parse([self.path, "t42", "--base", self.base])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.brief_text(prep)
        waveprep.record(prep, waveprep.READY)
        first = "## Scope decision (wv, t42)\n\nItem 4 is left out of the PR.\n\n(Posted by the wave coordinator, M)"
        later = "\n\n  ## Scope decision (wv, t42)  \r\nItem 3 is left out too; FIRST-STANDS.\n"
        self.scoped({"body": first, "url": "https://x/1"},
                    {"body": "## Scope decision (wv, t42)\n\nNOT-TRUSTED", "authorAssociation": "NONE"},
                    {"body": "## Scope decision (wv, t43)\n\nOTHER-TASK"},
                    {"body": "## Scope decision (wv2, t42)\n\nOTHER-WAVE"},
                    {"body": "## Scope decision (wv, t42) and more\n\nOTHER-SPELLING"},
                    {"body": "A note.\n## Scope decision (wv, t42)\n\nNOT-FIRST"},
                    {"body": later, "authorAssociation": "COLLABORATOR", "createdAt": "2026-12-10T01:00:00Z", "url": "https://x/2"})
        with self.world():
            self.assertEqual(self.review()[0], 0)
            rc, out, err = self.review(kind="confirm")
        self.assertEqual(rc, 0, out + err)
        for kind in ("at-open", "confirm"):
            prompt = self.read(self.stem(kind) + ".prompt.md")
            with self.subTest(kind):
                scope = prompt.index("## Scope decisions\n")
                self.assertLess(prompt.index("## Assigned scope\n\n# Task t42\n\nShip items 1 to 4 of o/up#42."), scope)
                self.assertLess(scope, prompt.index("## Your answer"))
                self.assertIn("in these comments\non o/up#42 headed `## Scope decision (wv, t42)`", prompt)
                self.assertIn(f"Posted 2026-12-09T05:03:37Z at https://x/1:\n\n{first}\n\n---\n\n"
                              "Posted 2026-12-10T01:00:00Z at https://x/2:\n\n## Scope decision (wv, t42)  \nItem 3 is left out too;"
                              " FIRST-STANDS.\n\nThey are part of the assignment", prompt)
                self.assertIn("is REBUTTED by that decision", prompt)
                for left_out in ("NOT-TRUSTED", "OTHER-TASK", "OTHER-WAVE", "OTHER-SPELLING", "NOT-FIRST"):
                    self.assertNotIn(left_out, prompt)
                self.assertNotIn("@@", prompt)
                with open(self.stem(kind) + ".prompt.md", encoding="utf-8", newline="") as f:
                    self.assertNotIn("\r", f.read(), "a quoted decision's line ends are LF")

    def test_no_scope_decision_adds_no_part_and_an_unread_issue_reviews_nothing(self) -> None:
        self.scoped({"body": "## Scope decision (wv, t43)\n\nx"})
        with self.world():
            self.assertEqual(self.review("--dry-run")[0], 0)
        self.assertNotIn("Scope decision", self.read(self.stem() + ".prompt.md"))
        shutil.rmtree(os.path.join(self.wavedir, "reviews"))
        for answer in (Answer(rc=1, stderr="HTTP 502"), Answer(stdout="{}"), Answer(stdout="not json")):
            self.scope = answer
            with self.subTest(answer=answer), self.world():
                rc, out, _ = self.review()
                self.assertEqual((rc, self.claude.calls(), self.shim_calls), (4, [], []), out)
                self.assertIn("the comments of o/up#42 could not be read for its scope decisions", out)

    def test_a_source_tasks_scope_decisions_are_read_on_its_source_issue(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("briefs/brief-p8.md", "## The task\n")
        self.scoped({"body": "## Scope decision (wv, p8)\n\nOnly the reader."})
        with self.world() as (gh, _):
            rc, out, _ = self.review("--source", "1910", task="p8")
            asked = gh.calls()
        self.assertEqual(rc, 0, out)
        self.assertIn(["issue", "view", "1910", "--repo", "o/up", "--json", "comments"], asked)
        self.assertIn("on o/up#1910 headed `## Scope decision (wv, p8)`", self.read(self.stem() + ".prompt.md"))

    def test_a_codex_reviewer_of_a_source_task_gets_the_source_issues_comments(self) -> None:
        """The checkpoint's finding on #1717: a network-less codex reviewer weighs a source task's scope decision against a
        maintainer's decision on the source issue, so it gets that issue's snapshot as well as the quoted decision."""
        with open(self.path) as f:
            data = json.load(f)
        data["review"] = {"kind": "codex", "model": "gpt-6.3-astra", "label": "GPT-6.3 Astra"}
        with open(self.path, "w") as f:
            json.dump(data, f)
        os.makedirs(os.path.join(self.wavedir, "briefs"))
        self.write("briefs/brief-p8.md", "## The task\n")
        comments = [{"authorAssociation": "OWNER", "createdAt": "2026-12-10T00:00:00Z", "url": "https://x/1",
                     "body": "## Scope decision (wv, p8)\n\nThe reader only."},
                    {"authorAssociation": "OWNER", "createdAt": "2026-12-10T01:00:00Z", "url": "https://x/2",
                     "body": "## Decision update (maintainer, via the wave coordinator)\n\nMAINTAINER-RESTORES the writer for p8."}]
        issue = {"number": 1910, "title": "Source", "body": "SOURCE-BODY", "comments": comments}
        said = f"### Review checkpoint (at-open): head {self.base[:8]}\n\nVERDICT: clean\n"
        with (FakeTool("gh") as gh, FakeTool("codex") as codex, mock.patch.object(wavereview, "anchor_gate", return_value=0),
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("pr", "view", "7"), has=("state,headRefOid",)),
                      Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.base}))),
                     (When(prefix=("pr", "view", "7")), Answer(stdout=json.dumps({"title": "t", "body": "b", "headRefOid": self.base,
                                                                               "baseRefOid": self.base, "comments": [], "reviews": []}))),
                     (When(prefix=("issue", "view", "1910")), Answer(stdout=json.dumps(issue))))
            codex.route((When(has=("gpt-6.3-astra", "read-only")), Answer(file_flag="-o", file_text=said)))
            rc, out, err = self.review("--source", "1910", "--dry-run", task="p8")
            asked = gh.calls()
        self.assertEqual(rc, 0, out + err)
        prompt = self.read(self.stem() + ".prompt.md")
        snapshot = self.stem() + ".issue.json"
        self.assertIn(f"- Source issue o/up#1910 body and comments (its body is not the task's specification; a maintainer's"
                      f" decision in its comments binds): `{snapshot}`", prompt)
        self.assertIn("MAINTAINER-RESTORES", self.read(snapshot))
        self.assertEqual([c[:3] for c in asked if c[:2] == ["issue", "view"]], [["issue", "view", "1910"]],
                         "the quoted decisions come from the snapshot the reviewer gets: one read of the issue")
        self.assertIn("The reader only.", prompt)
        self.assertIn("never\nahead of a maintainer's decision on o/up#1910", prompt)
        self.assertNotIn("SOURCE-BODY", prompt)

    def test_confirm_offers_only_the_current_prs_inline_comment_read(self) -> None:
        with self.world():
            self.assertEqual(self.review()[0], 0)
            _, out, err = self.review(kind="confirm")
            ran = self.claude.calls()
        self.assertEqual(len(ran), 2, out + err)
        for call_argv in ran:
            self.assertIn("--strict-mcp-config", call_argv)
            settings_idx = call_argv.index("--settings")
            self.assertEqual(call_argv[settings_idx + 1], '{"disableAllHooks":true}')
            self.assertLess(settings_idx, call_argv.index("--allowedTools"))
            self.assertNotIn("--mcp-config", call_argv)
        command = "gh api --method GET --paginate repos/o/staging/pulls/7/comments"
        self.assertFalse(any("gh api" in arg for arg in ran[0]))
        self.assertEqual([arg for arg in ran[1] if "gh api" in arg], [f"Bash({command})"])
        self.assertIn("\n    " + command + "\n", self.read(self.stem("confirm") + ".prompt.md"))

    def test_the_project_part_is_the_waves_or_the_bases_copy(self) -> None:
        repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(repo, ".github"))
        with open(os.path.join(repo, ".github", "review.md"), "w") as f:
            f.write("## This project\n\nHold @@REPO@@ to its goldens.\n")
        git("-C", repo, "add", ".github/review.md")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "review part")
        data = wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"},
                         review={"kind": "claude", "model": "opus", "project_part": ".github/review.md"})
        with open(self.path, "w") as f:
            json.dump(data, f)
        with self.world():
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 1, out)
            self.assertIn("the project's review part .github/review.md cannot be read", out)
            git("-C", repo, "push", "-q", "origin", "main")
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 0, out)
            self.assertIn("Hold o/staging to its goldens.", self.read(self.stem() + ".prompt.md"))
            os.remove(self.stem() + ".json")
            os.makedirs(os.path.join(self.wavedir, "review"))
            self.write("review/project.md", "## This wave\n\nOnly the scans.\n")
            self.write("review/issue.md", "## The task\n\nIssue @@ISSUE@@, this wave's wording.\n")
            rc, out, _ = self.review("--dry-run")
            prompt = self.read(self.stem() + ".prompt.md")
            self.assertIn("Only the scans.", prompt)
            self.assertNotIn("goldens", prompt)
            self.assertIn("Issue o/up#42, this wave's wording.", prompt)
            self.write("review/project.md", "@@WT@@\n")
            os.remove(self.stem() + ".json")
            rc, out, _ = self.review("--dry-run")
            self.assertEqual(rc, 1)
            self.assertIn("the prompt does not render", out)

    def test_the_wave_file_names_the_reviewer_or_the_verb_refuses(self) -> None:
        good = wave_data("/tmp/x", review={"kind": "claude", "model": "opus"})
        parsed = wave.parse_wave("/tmp/x/wave.json", good).review
        assert parsed is not None
        self.assertEqual((parsed.label, parsed.timeout, parsed.project_part), ("opus", 1800, ""))
        for review, word in (({"kind": "gpt", "model": "x"}, "review.kind must be one of claude"), ({"kind": "claude"}, "review lacks model"),
                             ({"kind": "claude", "model": "opus", "extra": 1}, "unknown key"),
                             ({"kind": "claude", "model": "opus (best)"}, "does not match"),
                             ({"kind": "claude", "model": "opus", "timeout": 0}, "positive whole number"),
                             ({"kind": "claude", "model": "opus", "project_part": "/abs.md"}, "relative to the checkout"), ("opus", "must be an object")):
            with self.assertRaises(ValueError) as caught:
                wave.parse_wave("/tmp/x/wave.json", {**good, "review": review})
            self.assertIn(word, str(caught.exception))
        for data, why in ((wave_data(self.dir, vars={"MAIN": "main"}), "names no reviewer"),
                          (wave_data(self.dir, review={"kind": "claude", "model": "opus"}), "names no vars.MAIN")):
            with open(self.path, "w") as f:
                json.dump(data, f)
            rc, _, err = self.review()
            self.assertEqual(rc, 2)
            self.assertIn(why, err)

    def test_usage(self) -> None:
        for args, why in ((["--kind", "final"], "--kind is one of at-open, confirm"), ([], "--kind is one of"), (["--kind"], "--kind needs a value"),
                          (["--kind", "at-open", "--acceptance", "standard"], "--acceptance is one of measurement"),
                          (["--kind", "at-open", "--acceptance"], "--acceptance needs a value"),
                          (["--kind", "at-open", "--force"], "unknown option --force"),
                          (["--kind", "at-open", "--dry-run", "--posted", "https://x"], "--posted records a comment a real call left"),
                          (["--kind", "at-open", "--issue", "1", "--source", "2"], "--issue and --source exclude each other")):
            rc, _, err = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "7", self.base, *args])
            self.assertEqual(rc, 2, args)
            self.assertIn(why, err)
        rc, _, err = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "7"])
        self.assertIn("name the wave file, the task, the PR and its head", err)
        rc, _, err = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "seven", self.base, "--kind", "at-open"])
        self.assertIn("a PR is its number", err)

    # ludics#1553: a raised word-ceiling line reaches the prompt with its delta, measured against the
    # PR's fork point. After the fork the base lowered c's line, which the PR leaves at the fork's
    # value, and the PR lowers b's: neither is quoted (against the base, c would read as +50). The
    # PR raises a's and adds d's, and only those two are.
    REGISTER = "scripts/prompt-word-ceilings.txt"

    def commit_files(self, message: str, files: dict[str, str]) -> str:
        repo = os.path.join(self.dir, "repo")
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
            with open(os.path.join(repo, rel), "w") as f:
                f.write(text)
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", message)
        return git("-C", repo, "rev-parse", "HEAD")

    def ceilings_history(self) -> tuple[str, str, str]:
        """(fork, base, head): the base and the PR's head both descend from the fork, apart."""
        fork = self.commit_files("fork", {"a/SKILL.md": "one two three\n", "b/SKILL.md": "four\n", "c/SKILL.md": "five\n",
                                          self.REGISTER: "# ceilings\n100 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n"})
        base = self.commit_files("the base lowers c", {self.REGISTER: "# ceilings\n100 a/SKILL.md\n200 b/SKILL.md\n250 c/SKILL.md\n"})
        git("-C", os.path.join(self.dir, "repo"), "checkout", "-q", "-b", "pr", fork)
        head = self.commit_files("the PR", {
            "d/references/new.md": "six seven\n",
            self.REGISTER: "# ceilings\n120 a/SKILL.md\n150 b/SKILL.md\n  300\tc/SKILL.md\n50 d/references/new.md\n"})
        return fork, base, head

    def ceilings_review(self, base: str, head: str, kind: str = "claude") -> tuple[int, str, str, str]:
        with open(self.path) as f:
            data = json.load(f)
        data["review"]["kind"] = kind
        with open(self.path, "w") as f:
            json.dump(data, f)
        with (FakeTool("gh") as gh, FakeTool(kind) as reviewer,
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("pr", "view"), has=("baseRefOid",)), Answer(stdout=json.dumps({"baseRefOid": base}))),
                     (When(prefix=("pr", "view"), has=("title,body,headRefOid,baseRefOid,comments,reviews",)),
                      Answer(stdout=json.dumps({"title": "t", "body": "b", "headRefOid": head, "baseRefOid": base,
                                                "comments": [], "reviews": []}))),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))),
                     NO_SCOPE, (When(prefix=("issue", "view")), Answer(stdout=json.dumps({"number": 42, "comments": []}))))
            said = REVIEW_TEXT.format(sha8=head[:8], verdict="VERDICT: clean")
            reviewer.script(Answer(stdout=json.dumps({"type": "result", "is_error": False, "result": said}) if kind == "claude"
                                   else json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": said}})))
            rc, out, err = self.review("--dry-run", sha=head)
        stem = os.path.join(self.wavedir, "reviews", f"7-at-open-{head[:12]}")
        prompt = self.read(stem + ".prompt.md") if os.path.isfile(stem + ".prompt.md") else ""
        return rc, out, err, prompt

    def test_a_raised_ceiling_line_is_quoted_with_its_delta_against_the_fork(self) -> None:
        fork, base, head = self.ceilings_history()
        for kind in ("claude", "codex"):
            with self.subTest(kind=kind):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                rc, out, err, prompt = self.ceilings_review(base, head, kind)
                self.assertEqual(rc, 0, out + err)
                self.assertIn(f"## Raised word ceilings\n\nAgainst its fork point `{fork}`", prompt)
                self.assertIn("- `a/SKILL.md`: 100 -> 120 (+20); 3 words at the head\n"
                              "- `d/references/new.md`: a new line at 50; 2 words at the head\n\n", prompt)
                for quiet in ("`b/SKILL.md`", "`c/SKILL.md`"):
                    self.assertNotIn(quiet, prompt, "a lowered line, and one the base lowered after the fork, are not raises")
                self.assertNotIn("@@", prompt)
                # The part follows checkpoint.md, ahead of the reviewer's transport part and the issue.
                self.assertLess(prompt.index("Name the producer that could emit it"), prompt.index("## Raised word ceilings"))
                self.assertLess(prompt.index("## Raised word ceilings"), prompt.index("The PR is for issue o/up#42"))

    def test_no_raise_no_ceilings_part(self) -> None:
        fork, base, _ = self.ceilings_history()
        git("-C", os.path.join(self.dir, "repo"), "checkout", "-q", "-b", "lowering", fork)
        lowering = self.commit_files("the PR lowers only", {self.REGISTER: "# ceilings\n90 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n"})
        git("-C", os.path.join(self.dir, "repo"), "rm", "-q", self.REGISTER)
        git("-C", os.path.join(self.dir, "repo"), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "drop it")
        bare = git("-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD")
        for head in (lowering, bare):
            with self.subTest(head=head):
                shutil.rmtree(os.path.join(self.wavedir, "reviews"), ignore_errors=True)
                rc, out, err, prompt = self.ceilings_review(base, head)
                self.assertEqual(rc, 0, out + err)
                self.assertTrue(prompt, out + err)
                self.assertNotIn("Raised word ceilings", prompt)
                self.assertNotIn("prompt-word-ceilings", prompt)

    def test_a_register_git_cannot_read_refuses_the_review(self) -> None:
        _, base, head = self.ceilings_history()
        real = wavereview.git

        def broken(call: wavereview.Call, *args: str, timeout: float | None = None) -> proc.Completed:
            if args[:1] == ("show",) and args[1].endswith(":" + self.REGISTER):
                return proc.Completed(128, "", "fatal: bad object")
            return real(call, *args, timeout=timeout)

        with mock.patch.object(wavereview, "git", side_effect=broken):
            rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 4, out + err)
        self.assertIn(f"{self.REGISTER} could not be read at {head[:12]}", out)
        self.assertEqual(prompt, "")

    # Local review: a path is looked up literally (a leading `:` is no pathspec magic), and a
    # symbolic link, whose blob is its target's name, refuses rather than reads as the register.
    @unittest.skipIf(os.name == "nt", "a Windows file name cannot hold a colon")
    def test_a_path_is_read_literally(self) -> None:
        fork, base, _ = self.ceilings_history()
        git("-C", os.path.join(self.dir, "repo"), "checkout", "-q", "-b", "colon", fork)
        head = self.commit_files("a colon path", {
            ":x/SKILL.md": "one two\n",
            self.REGISTER: "# ceilings\n100 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n9 :x/SKILL.md\n"})
        rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("- `:x/SKILL.md`: a new line at 9; 2 words at the head\n", prompt)

    @unittest.skipIf(os.name == "nt", "a symbolic link here needs privileges")
    def test_a_register_that_is_a_link_refuses_the_review(self) -> None:
        fork, base, _ = self.ceilings_history()
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "checkout", "-q", "-b", "link", fork)
        self.commit_files("the real register elsewhere", {"scripts/real.txt": "# ceilings\n999 a/SKILL.md\n"})
        os.remove(os.path.join(repo, self.REGISTER))
        os.symlink("real.txt", os.path.join(repo, self.REGISTER))
        head = self.commit_files("the register a link", {})
        rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 1, out + err)
        self.assertIn(f"{self.REGISTER} is no regular file at {head[:12]} (mode 120000)", out)
        self.assertEqual(prompt, "")

    # Checkpoint review of #1605: a raise of a prompt file the head holds as a link, or under a
    # linked directory (both of which check-prompts reads through the link, and --ceilings
    # writes), is still quoted with its delta; only its count is marked unread.
    @unittest.skipIf(os.name == "nt", "a symbolic link here needs privileges")
    def test_a_raise_through_a_link_is_quoted_with_its_count_unread(self) -> None:
        fork, base, _ = self.ceilings_history()
        repo = os.path.join(self.dir, "repo")
        git("-C", repo, "checkout", "-q", "-b", "links", fork)
        self.commit_files("a shared reference", {"shared/guide.md": "one two three four\n"})
        os.remove(os.path.join(repo, "a/SKILL.md"))
        os.symlink("../c/SKILL.md", os.path.join(repo, "a/SKILL.md"))
        os.symlink("../shared", os.path.join(repo, "a/references"))
        head = self.commit_files("links", {
            self.REGISTER: "# ceilings\n120 a/SKILL.md\n200 b/SKILL.md\n300 c/SKILL.md\n4 a/references/guide.md\n5 shared\n"})
        rc, out, err, prompt = self.ceilings_review(base, head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("- `a/SKILL.md`: 100 -> 120 (+20); its words not counted here: no regular file in the head's tree"
                      " (mode 120000)\n", prompt)
        self.assertIn("- `a/references/guide.md`: a new line at 4; its words not counted here: no file at this path in the"
                      " head's tree (or one under a linked directory)\n", prompt)
        # A stale line naming a directory is labelled by its git mode alone, never as a link (post-wave t1553).
        self.assertIn("- `shared`: a new line at 5; its words not counted here: no regular file in the head's tree"
                      " (mode 040000)\n", prompt)


HEADINGS = ("## Who you are and where you work", "## Startup (first thing, before reading the issue)", "## The task",
            "## Running tests", "## Requests: anything beyond your standing reservations",
            "## Blocking rule (the one that costs the most when broken)", "## Keeping your context lean (this is a regular-mode wave)",
            "## Landing: ship-pr", "## The review checkpoint", "## After the merge")


def agy_step(index: object, state: str, delta: object = None, kind: str = "agent_response") -> dict[str, object]:
    return {"event": "step_update", "step_update": {"step_type": kind, "step_index": index,
                                                 "state": state, "text_delta": delta}}


def agy_stream(response: str, status: str = "SUCCESS", denied: list[dict[str, str]] | None = None,
               steps: tuple[dict[str, object], ...] = ()) -> str:
    """What agy --output-format stream-json prints for one turn: init, steps, the result."""
    result: dict[str, Any] = {"conversation_id": "c1", "status": status, "response": response, "num_turns": 1}
    if denied is not None:
        result["denied_actions"] = denied
    return "\n".join(json.dumps(e) for e in (
        {"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon-high", "permission_mode": "request-review"}},
        {"event": "step_update", "step_update": {"conversation_id": "c1", "step_index": 0, "state": "DONE", "step_type": "user_input"}},
        *steps,
        {"event": "result", "result": result})) + "\n"


def agy_answer(response: str, **more: Any) -> Answer:
    return Answer(stdout=agy_stream(response, **more))


class AgyResult(unittest.TestCase):
    """agy.result's own cases: its protected prefix lines and the review caller's heading rule
    (the cases both readers share are STEP_FIXTURES, and the plan lines' grammar is also in
    Markers' differential corpus)."""

    def test_last_done_step_preserves_plan_markers_in_the_prefix(self) -> None:
        for prefix, step in (("Waiting.\nPLAN_READY", "\nPlan text.\nEND_PLAN_READY"),
                             ("PLAN_READY\nPlan text.\n\tEND_PLAN_READY\n", "Finished.")):
            with self.subTest(prefix=prefix):
                response = prefix + step
                self.assertEqual(agy.result(agy_stream(response, steps=(agy_step(2, "DONE", step),))),
                                 (response, "c1", ""))

    def test_a_plan_line_in_the_prefix_is_read_by_the_handoff_grammar(self) -> None:
        # #1782: after any whitespace str.strip removes, as a whole word; a fence does not hide one.
        step = "Finished.\n"
        for prefix, kept in (("\u00a0PLAN_READY\nPlan text.\n", True), ("\u2028PLAN_READY\nPlan text.\n", True),
                             ("Plan text.\n\u00a0\u2028END_PLAN_READY\n", True), ("```\nPLAN_READY\n```\n", True),
                             ("PLAN_READY_X is unchanged.\n", False), ("END_PLAN_READYS\n", False)):
            with self.subTest(prefix=prefix):
                stream = agy_stream(prefix + step, steps=(agy_step(1, "DONE", prefix), agy_step(2, "DONE", step)))
                self.assertEqual(agy.result(stream), (prefix + step if kept else step, "c1", ""))

    def test_last_done_step_preserves_a_checkpoint_heading_in_the_prefix(self) -> None:
        verdict = "VERDICT: blocking (1 blocking, 0 suggestions)"
        sha40 = "1234abcd" * 5
        for heading in ("### Review checkpoint (at-open): head 1234abcd",
                        " \t### Review checkpoint (confirm): head 1234abcd\r",
                        f"### Review checkpoint (at-open, measurement): head {sha40}",
                        f" \t### Review checkpoint (confirm, measurement): head {sha40}\r"):
            with self.subTest(heading=heading):
                earlier = f"Waiting for CI.\n{heading}\nA blocking finding.\n"
                steps = (agy_step(1, "DONE", earlier), agy_step(2, "DONE", verdict))
                response = earlier + verdict
                self.assertEqual(agy.result(agy_stream(response, steps=steps)), (response, "c1", ""))

    def test_a_review_trims_only_to_a_step_holding_its_heading(self) -> None:
        """#1381: a split review keeps its earlier findings when its final step is not a whole
        review (a heading and a line that is neither heading nor verdict); the control, a whole
        review after wait chatter, still trims. A plan (no review) trims as before."""
        verdict = "VERDICT: blocking (1 blocking, 0 suggestions)"
        heading = "### Review checkpoint (at-open): head 1234abcd"
        for name, earlier, final in (
                ("no heading, verdict-only final step", "A blocking finding.\n\n", verdict),
                ("a malformed heading in the final step", "A blocking finding.\n",
                 f"## Review checkpoint (at-open): head 1234abcd\n{verdict}"),
                ("a heading with text after it in the final step", "A blocking finding.\n", f"{heading} and more\n{verdict}"),
                ("a heading cut short in the final step", "A blocking finding.\n", f"{heading[:-3]}\n{verdict}"),
                ("a whole heading and the verdict alone in the final step", "A blocking finding.\n\n",
                 f"{heading}\n\n{verdict}\n"),
                ("two headings and the verdict alone in the final step", "A blocking finding.\n",
                 f"{heading}\n  {heading}\r\n{verdict}")):
            with self.subTest(name=name):
                steps = (agy_step(1, "DONE", earlier), agy_step(2, "DONE", final))
                response = earlier + final
                self.assertEqual(agy.result(agy_stream(response, steps=steps), review=True), (response, "c1", ""))
                self.assertEqual(agy.result(agy_stream(response, steps=steps)), (final, "c1", ""))
        sha40 = "1234abcd" * 5
        m_heading = f"### Review checkpoint (at-open, measurement): head {sha40}"
        for name, review in (("headed", f"{heading}\n\nA finding.\n\n{verdict}"),
                             ("heading indented, CR-ended, after a line", f"Summary.\n \t{heading}\r\nA finding.\n{verdict}"),
                             ("measurement headed", f"{m_heading}\n\nA finding.\n\n{verdict}")):
            with self.subTest(control=name):
                chatter = "Waiting for CI.\nStill waiting.\n"
                steps = (agy_step(1, "DONE", "Waiting for CI.\n"), agy_step(2, "DONE", "Still waiting.\n"), agy_step(3, "DONE", review))
                self.assertEqual(agy.result(agy_stream(chatter + review, steps=steps), review=True), (review, "c1", ""))


def last_result_jq(stream: str) -> str:
    """farside.LOG_LAST_RESULT's gemini reader over one worker record holding <stream>: the text it
    prints, less the newline `jq -r` ends it with, or the NO RESULT line."""
    return last_results_jq([stream])[0]


def last_results_jq(streams: Sequence[str]) -> list[str]:
    """last_result_jq over each of <streams>, one record each, read by ONE bash (a corpus of hundreds):
    each read in its own subshell, its output and status NUL-delimited. A read that fails, or prints
    no final newline, is ``rc=<its status> <its output><the bash's stderr>``."""
    with tempfile.TemporaryDirectory() as state:
        names = [f"w{i}" for i in range(len(streams))]
        for name, stream in zip(names, streams, strict=True):
            record = os.path.join(state, "workers", name)
            os.makedirs(record)
            with open(os.path.join(record, "meta"), "w") as f:
                f.write("kind=gemini\n")
            with open(os.path.join(record, "stream.jsonl"), "w") as f:
                f.write(stream)
        script = (f"STATE={shlex.quote(state)}\nBOX=box\nTMUX_SOCKET=\n" + farside.HELPERS
                  + 'for w in "$@"; do (set -- "$w"\n' + farside.LOG_LAST_RESULT + "\n); printf '\\0%s\\0' \"$?\"; done\n")
        done = subprocess.run(["bash", "-c", script, "last-result", *names], capture_output=True, check=False)
    parts = done.stdout.decode("utf-8", "surrogateescape").split("\0")
    err = done.stderr.decode("utf-8", "replace")
    if done.returncode != 0 or len(parts) != 2 * len(streams) + 1:
        raise AssertionError(f"rc={done.returncode} {len(parts)} parts: {err}")
    return [out[:-1] if rc == "0" and out.endswith("\n") else f"rc={rc} {out}{err}" for out, rc in zip(parts[0::2], parts[1::2])]


def _turn_reset_streams() -> tuple[tuple[str, str, str], ...]:
    steps = (agy_step(1, "DONE", "Done."),)
    response = "Different turn.\nDone."
    previous_response = "Previous turn.\nDone."
    previous, current = agy_stream(previous_response, steps=steps), agy_stream(response)
    init, rest = current.split("\n", 1)
    result_event = rest.split("\n", 1)[1]
    return (("turn reset: a result clears the step state", previous + result_event, response),
            ("turn reset: an init clears the step state", json.dumps(steps[0]) + "\n" + init + "\n" + rest, response),
            ("turn reset: an unfinished turn's DONE step leaves the ended turn's reading", previous
             + json.dumps(agy_step(2, "DONE", previous_response)) + "\n", "Done."))


# THE SHARED FIXTURES (#1381): streams whose selection agy.result and farside.LOG_LAST_RESULT's
# gemini reader both make, with no line either reader protects, so the two must agree to the byte:
# turn resets, delta assembly by index, completion order and the LF-boundary suffix check. Each
# reader's protected lines (agy's plan and checkpoint lines, jq's wave driver markers and fences)
# stay in their own suites: AgyResult and GeminiReview here, test-fleet-worker.sh's
# "log --last-result (fixture streams)" for the jq reader; the handoff lines both read are in
# Markers' differential corpus. Number forms the two decoders read
# differently (2 vs 2.0 keys, NaN) and non-ASCII whitespace are left out.
STEP_FIXTURES: tuple[tuple[str, str, str], ...] = (
    ("interleaved deltas assemble by index; a blank DONE step does not count",
     agy_stream("Waiting.\n\nA finding.\nDone.\n", steps=(
         agy_step(7, "DONE", "Waiting."), agy_step(3, "ACTIVE", "\nA finding."), agy_step(9, "ACTIVE", "Other text"),
         agy_step(3, "ACTIVE", "\nDone.\n"), agy_step(3, "DONE"), agy_step(10, "DONE", "  \n"))),
     "\nA finding.\nDone.\n"),
    ("completion order: the last step to reach DONE wins, not the highest index",
     agy_stream("Wait.\nFinal.\n", steps=(agy_step(2, "ACTIVE", "Final.\n"), agy_step(5, "DONE", "Wait.\n"), agy_step(2, "DONE"))),
     "Final.\n"),
    ("completion order: a step still ACTIVE after the last DONE one keeps the response whole",
     agy_stream("Waiting.\nDone.\nStill going.", steps=(agy_step(1, "DONE", "Done.\n"), agy_step(2, "ACTIVE", "Still going."))),
     "Waiting.\nDone.\nStill going."),
    ("LF boundary: a step after an LF is selected",
     agy_stream("Waiting.\r\nDone.", steps=(agy_step(1, "DONE", "Done."),)), "Done."),
    ("LF boundary: a step that begins with its own LF is selected",
     agy_stream("Waiting.\nDone.", steps=(agy_step(1, "DONE", "\nDone."),)), "\nDone."),
    ("LF boundary: the whole response as one step",
     agy_stream("Only.\n", steps=(agy_step(1, "DONE", "Only.\n"),)), "Only.\n"),
    ("LF boundary: a mid-line suffix keeps the response whole",
     agy_stream("Waiting. Done.", steps=(agy_step(1, "DONE", "Done."),)), "Waiting. Done."),
    ("LF boundary: U+0085 is not a line boundary",
     agy_stream("Waiting.\u0085Done.", steps=(agy_step(1, "DONE", "Done."),)), "Waiting.\u0085Done."),
    ("a step that is not a suffix keeps the response whole",
     agy_stream("Waiting.\nDone.", steps=(agy_step(1, "DONE", "Other."),)), "Waiting.\nDone."),
    *((f"only agent_response steps with numeric indices trim ({name})", agy_stream("Waiting.\nDone.", steps=(step,)),
       "Waiting.\nDone.") for name, step in (("string index", agy_step("2", "DONE", "Done.")),
                                              ("boolean index", agy_step(True, "DONE", "Done.")),
                                              ("tool_call step", agy_step(2, "DONE", "Done.", kind="tool_call")))),
    *_turn_reset_streams(),
)


class SharedStepFixtures(unittest.TestCase):
    """STEP_FIXTURES through both readers: what each selects is the fixture's, the same text."""

    def test_agy_result_selects_each_fixtures_step(self) -> None:
        for name, stream, expected in STEP_FIXTURES:
            with self.subTest(name=name):
                self.assertEqual(agy.result(stream), (expected, "c1", ""))

    @unittest.skipIf(shutil.which("bash") is None or shutil.which("jq") is None, "no bash or no jq")
    def test_log_last_result_selects_each_fixtures_step(self) -> None:
        for name, stream, expected in STEP_FIXTURES:
            with self.subTest(name=name):
                self.assertEqual(last_result_jq(stream), expected)


class GeminiReview(WaveDirCase):
    """A gemini reviewer (agy) runs with every tool approved in a disposable clone at the head,
    with no remote: nothing it writes reaches the checkout."""

    helper_run, review, read = Review.helper_run, Review.review, Review.read

    def setUp(self) -> None:
        super().setUp()
        self.comment_rc = 0
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"}), f)
        repo = os.path.join(self.dir, "repo")
        commit = ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m")
        with open(os.path.join(repo, "a.ml"), "w") as f:
            f.write("let x = 1\n")
        git("-C", repo, "add", "a.ml")
        git("-C", repo, *commit, "change")
        self.head = git("-C", repo, "rev-parse", "HEAD")

    @contextlib.contextmanager
    def gworld(self, answer: Answer, head: str = "") -> Generator[FakeTool]:
        head = head or self.head
        with (FakeTool("gh") as gh, FakeTool("agy") as agy,
              mock.patch.object(wavereview, "anchor_gate", return_value=0),
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route((When(prefix=("pr", "view"), has=("baseRefOid",)), Answer(stdout=json.dumps({"baseRefOid": self.base}))),
                     (When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))), NO_SCOPE)
            agy.script(answer)
            self.agy = agy
            yield gh

    def said(self, verdict: str, head: str = "", kind: str = "at-open") -> str:
        return f"### Review checkpoint ({kind}): head {(head or self.head)[:8]}\n\nA finding.\n\n{verdict}"

    def stem(self, kind: str = "at-open", head: str = "") -> str:
        return os.path.join(self.wavedir, "reviews", f"7-{kind}-{(head or self.head)[:12]}")

    def test_a_gemini_review_runs_in_a_clone_at_the_head_with_every_tool_approved(self) -> None:
        with self.gworld(agy_answer(self.said("VERDICT: blocking (1 blocking, 0 suggestions)"))):
            rc, out, err = self.review(sha=self.head)
            ran = self.agy.calls()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("verdict=blocking blocking=1 suggestions=0 decision=confirm", out)
        self.assertEqual(ran, [["--model", "gemini-4-neon-high", "--input-format", "stream-json", "--output-format", "stream-json",
                                "--dangerously-skip-permissions"]])
        prompt = self.read(self.stem() + ".prompt.md")
        clone = re.search(r"Your working directory is a disposable clone of the repository at the head, `([^`]+)`", prompt)
        assert clone is not None, prompt
        self.assertFalse(os.path.exists(clone.group(1)), "the clone is removed after the turn")
        self.assertNotIn(f"git -C {os.path.join(self.dir, 'repo')}", prompt, "the reviewer is pointed at its clone, never the checkout")
        order = [prompt.index(want) for want in (
            f"o/staging#7, head `{self.head}`", f"`git -C {clone.group(1)} show origin/main:<path>`",
            "## This review runs in a clone", f"    git -C {clone.group(1)} diff {self.base} {self.head}\n", "post nothing on GitHub",
            "and run no",
            "`gh issue view 42 --repo o/up --json number,title,body,comments`", "## Your answer")]
        self.assertEqual(order, sorted(order))
        self.assertTrue(self.read(self.stem() + ".md").startswith(f"### Review checkpoint (at-open): head {self.head[:8]}"))

    def test_review_saves_only_the_last_completed_response_step(self) -> None:
        wait = "Waiting for CI.\n"
        review = self.said("VERDICT: clean")
        steps = (agy_step(1, "DONE", wait), agy_step(2, "DONE", review))
        with self.gworld(agy_answer(wait + review, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"), review)

    def test_review_keeps_findings_when_the_verdict_is_a_separate_step(self) -> None:
        verdict = "VERDICT: blocking (1 blocking, 0 suggestions)"
        review = self.said(verdict)
        findings = review.removesuffix(verdict)
        steps = (agy_step(1, "DONE", findings), agy_step(2, "DONE", verdict))
        with self.gworld(agy_answer(review, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("verdict=blocking blocking=1 suggestions=0 decision=confirm", out)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"), review)

    def test_an_unheaded_split_review_keeps_its_findings_under_the_canonical_heading(self) -> None:
        """#1381: the verdict alone in the final step, and no heading anywhere."""
        verdict = "VERDICT: blocking (1 blocking, 0 suggestions)"
        findings = "A finding at a.ml:3.\n\n"
        steps = (agy_step(1, "DONE", findings), agy_step(2, "DONE", verdict))
        with self.gworld(agy_answer(findings + verdict, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("verdict=blocking blocking=1 suggestions=0 decision=confirm", out)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"),
                         f"### Review checkpoint (at-open): head {self.head[:8]}\n\n{findings}{verdict}")

    def test_wait_chatter_above_a_headed_review_is_trimmed(self) -> None:
        review = self.said("VERDICT: clean")
        steps = (agy_step(1, "DONE", "Waiting for CI.\n"), agy_step(2, "DONE", review))
        with self.gworld(agy_answer("Waiting for CI.\n" + review, steps=steps)):
            rc, out, err = self.review(sha=self.head)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.read(self.stem() + ".md").rstrip("\n"), review)

    def test_the_clone_is_at_the_head_with_origin_main_and_no_remote(self) -> None:
        """Read inside the turn, from the directory agy is started in."""
        seen = os.path.join(self.dir, "seen.txt")
        real = proc.run_tool

        def recording(name: str, args: Any, **kw: Any) -> Any:
            if name == "agy":
                cwd = kw["cwd"]
                with open(seen, "w") as f:
                    for cmd in (["rev-parse", "HEAD", "refs/remotes/origin/main"], ["remote"]):
                        f.write(subprocess.run(["git", "-C", cwd, *cmd], capture_output=True, text=True).stdout)
                    f.write("alternates\n" if os.path.exists(os.path.join(cwd, ".git", "objects", "info", "alternates"))
                            else "own-objects\n")
                    shared = [p for p in glob.glob(os.path.join(cwd, ".git", "objects", "**", "*"), recursive=True)
                              if os.path.isfile(p) and os.stat(p).st_nlink > 1]
                    f.write("hardlinked\n" if shared else "copied\n")
                with open(os.path.join(cwd, "scratch.txt"), "w") as f:
                    f.write("a reviewer's scratch file\n")
            return real(name, args, **kw)

        with self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch.object(wavereview.proc, "run_tool", side_effect=recording):
            rc, out, _ = self.review(sha=self.head)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.read(seen).split(), [self.head, self.base, "own-objects", "copied"],
                         "no remote is listed, and no object file is shared with the checkout")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "repo", "scratch.txt")), "a write in the clone never reaches the checkout")
        self.assertEqual(git("-C", os.path.join(self.dir, "repo"), "status", "--porcelain"), "")

    def test_no_hook_runs_and_an_inherited_git_dir_points_nowhere(self) -> None:
        repo = os.path.join(self.dir, "repo")
        hooks, ran = os.path.join(self.dir, "hooks"), os.path.join(self.dir, "hook-ran")
        os.makedirs(hooks)
        with open(os.path.join(hooks, "post-checkout"), "w") as f:
            f.write(f"#!/bin/sh\ntouch {shlex.quote(ran)}\n")
        os.chmod(os.path.join(hooks, "post-checkout"), 0o755)
        before = git("-C", repo, "for-each-ref")
        hostile = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": hooks,
                   "GIT_DIR": os.path.join(repo, ".git")}
        with self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch.dict(os.environ, hostile):
            rc, out, _ = self.review(sha=self.head)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(ran), "no hook runs while the clone is made")
        self.assertEqual(git("-C", repo, "for-each-ref"), before, "the checkout's refs are untouched")

    def test_a_sigterm_mid_turn_still_removes_the_clone(self) -> None:
        real, seen = proc.run_tool, list[str]()

        def killed(name: str, args: Any, **kw: Any) -> Any:
            if name == "agy":
                seen.append(kw["cwd"])
                os.kill(os.getpid(), signal.SIGTERM)
            return real(name, args, **kw)

        with (self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch.object(wavereview.proc, "run_tool", side_effect=killed),
              self.assertRaises(SystemExit) as stop):
            self.review(sha=self.head)
        self.assertEqual(stop.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(len(seen), 1)
        self.assertFalse(os.path.exists(seen[0]), "the clone is removed on a SIGTERM too")
        self.assertIsNot(signal.getsignal(signal.SIGTERM), None)

    def test_the_prompt_reaches_agy_as_one_stream_json_message(self) -> None:
        call = wavereview.parse([self.path, "t42", "7", self.head, "--kind", "at-open"])
        tool, _, stdin = wavereview.reviewer_call(call, "review this \udc80 byte\nline two")
        self.assertEqual(tool, "agy")
        lines = stdin.decode("ascii").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {"event": "user", "message": {"content": "review this \udc80 byte\nline two"}})

    def test_a_denied_permission_or_a_failed_turn_is_no_verdict(self) -> None:
        for answer, why in ((agy_answer("", denied=[{"action": "command", "display_name": "Bash"}]),
                             "agy refused it a permission (command)"),
                            (agy_answer("partial", status="ERROR"), "its result is ERROR with no response"),
                            (agy_answer("   "), "its result is SUCCESS with no response"),
                            (Answer(stdout="not a stream\n"), "its result is missing with no response"),
                            (Answer(rc=1, stderr="not signed in"), "the reviewer (agy) exited 1 (not signed in)")):
            with self.subTest(why=why), self.gworld(answer):
                rc, out, _ = self.review(sha=self.head)
                self.assertEqual((rc, self.shim_calls), (4, []), out)
                self.assertIn(why, out)
                self.assertFalse(os.path.exists(self.stem() + ".json"))

    def test_a_prompt_past_agys_message_bound_is_no_verdict(self) -> None:
        with self.gworld(agy_answer(self.said("VERDICT: clean"))), mock.patch("ludics.agy.MESSAGE_BOUND", 500):
            rc, out, _ = self.review(sha=self.head)
            self.assertEqual(self.agy.calls(), [])
        self.assertEqual(rc, 4, out)
        self.assertIn("past agy's one-message bound (500)", out)

    def test_codex_reviewer_and_cross_family_by_kind_dispatch(self) -> None:
        self.write("wave.json", json.dumps(wave_data(
            self.dir, transport="subagent", kind="gemini", vars={"MAIN": "main"},
            review={"by_kind": {
                "codex": {"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"},
                "gemini": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"},
            }},
        )))
        os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
        for task, num, wkind in (("t42", "42", "gemini"), ("t43", "43", "codex")):
            with open(os.path.join(self.wavedir, "prep", f"{task}.json"), "w", encoding="utf-8") as f:
                json.dump({"task": task, "wave": "wv", "task_section": f"Task {task}",
                           "launch": {"wave": "wv", "repository": "o/staging", "main": "main", "transport": "cli",
                                      "kind": wkind, "model": "", "effort": "", "host": "mac", "remote": False,
                                      "host_checkout": self.dir + "/repo", "scratch": "/tmp/s", "worker": f"w1-{num}",
                                      "branch": f"{wkind}/w1-{num}", "base": self.base, "worktree": "/tmp/wt",
                                      "number": num, "issue_ref": f"o/up#{num}", "allow_rival": [],
                                      "standing": "s1", "legs": []}}, f)
        self.shim_calls = []
        with (FakeTool("gh") as gh, FakeTool("codex") as codex, FakeTool("agy") as agy,
              mock.patch.object(wavereview, "anchor_gate", return_value=0),
              mock.patch.object(wavereview, "run", side_effect=self.helper_run)):
            gh.route(
                (When(prefix=("pr", "view", "7"), has=("state,headRefOid",)),
                 Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.head}))),
                (When(prefix=("pr", "view", "7"), has=("title,body,headRefOid,baseRefOid,comments,reviews",)),
                 Answer(stdout=json.dumps({"title": "PR 7", "body": "body", "headRefOid": self.head,
                                           "baseRefOid": self.base, "comments": [], "reviews": []}))),
                (When(prefix=("issue", "view", "42")),
                 Answer(stdout=json.dumps({"number": 42, "title": "Issue 42", "body": "desc", "comments": []}))),
                (When(prefix=("pr", "view", "8"), has=("state,headRefOid",)),
                 Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": self.head}))),
                (When(prefix=("pr", "view", "8"), has=("baseRefOid",)),
                 Answer(stdout=json.dumps({"baseRefOid": self.base}))),
                NO_SCOPE,
            )
            codex.route((When(has=("gpt-6.3-astra", "read-only", "model_reasoning_effort=high")),
                         Answer(file_flag="-o", file_text=self.said("VERDICT: clean"))))
            agy.route((When(has=("gemini-4-neon-high",)), agy_answer(self.said("VERDICT: clean"))))
            # Gemini worker t42 gets reviewed by Codex (Astra) without network in sandbox.
            rc1, out1, err1 = captured(wavereview.cmd_review, self.cfg, [self.path, "t42", "7", self.head, "--kind", "at-open"])
            self.assertEqual(rc1, 0, out1 + err1)
            self.assertEqual(len(codex.calls()), 1)
            self.assertEqual(len(agy.calls()), 0)
            with open(os.path.join(self.wavedir, "reviews", f"7-at-open-{self.head[:12]}.prompt.md"), encoding="utf-8") as f:
                prompt1 = f.read()
            self.assertIn("read-only sandbox (no network)", prompt1)
            self.assertIn(f"git -C {self.dir}/repo diff {self.base} {self.head}", prompt1)
            self.assertTrue(os.path.isfile(os.path.join(self.wavedir, "reviews", f"7-at-open-{self.head[:12]}.pr.json")))
            self.assertTrue(os.path.isfile(os.path.join(self.wavedir, "reviews", f"7-at-open-{self.head[:12]}.issue.json")))
            # Codex worker t43 gets reviewed by Gemini (Neon).
            rc2, out2, err2 = captured(wavereview.cmd_review, self.cfg, [self.path, "t43", "8", self.head, "--kind", "at-open"])
            self.assertEqual(rc2, 0, out2 + err2)
            self.assertEqual(len(agy.calls()), 1)

    def test_a_gemini_confirm_reviews_in_a_clone_of_the_new_head(self) -> None:
        with self.gworld(agy_answer(self.said("VERDICT: blocking (1 blocking, 0 suggestions)"))):
            self.assertEqual(self.review(sha=self.head)[0], 0)
        repo = os.path.join(self.dir, "repo")
        with open(os.path.join(repo, "a.ml"), "a") as f:
            f.write("let y = 2\n")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "fix")
        fixed = git("-C", repo, "rev-parse", "HEAD")
        with self.gworld(agy_answer(self.said("VERDICT: clean", fixed, "confirm")), head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
        self.assertEqual(rc, 0, out)
        self.assertIn("decision=cleared", out)
        prompt = self.read(self.stem("confirm", fixed) + ".prompt.md")
        clone = re.search(r"disposable clone of the repository at the head, `([^`]+)`", prompt)
        assert clone is not None
        for want in ("This is a confirm review, not a first review", f"`{self.stem()}.md`",
                     f"git -C {clone.group(1)} diff {self.head} {fixed}"):
            self.assertIn(want, prompt)
        os.remove(self.stem("confirm", fixed) + ".json")
        os.remove(self.stem() + ".md")
        with self.gworld(agy_answer(self.said("VERDICT: clean", fixed, "confirm")), head=fixed):
            rc, out, _ = self.review(kind="confirm", sha=fixed)
            self.assertEqual(self.agy.calls(), [])
        self.assertEqual(rc, 1, out)
        self.assertIn("is missing or unreadable", out)


def assert_batch_wait(test: unittest.TestCase, brief: str) -> None:
    """THE BATCH WAIT (ludics#1766): a rendered brief's batch form and the assigned command's form it
    states both wait execution.BATCH_SLOT_WAIT, the wait ``execution assign`` renders (assign.BATCH_FORM)."""
    test.assertIn(f"--cpu --wait {execution.BATCH_SLOT_WAIT} --wait-window --own-checkout", brief)
    test.assertIn(f"`fleet-worker.sh {assign.BATCH_FORM} -- <command>`", brief)
    # THE SHORT LANE (ludics#1749): the short form and its bound, config.SHORT_BOUND.
    test.assertIn(f"adds `--short` before\nthe `--`: the box's short-batch lane, which no full-suite leg takes, may then"
                  f" take it, and the\nbatch is ended at {SHORT_BOUND} s.", brief)


class ShippedTemplate(unittest.TestCase):
    """The shipped template renders for a minimal ludics wave file with this checkout's project
    part, for an issue task in each planning mode and for a --source task: no placeholder left."""

    def test_each_shipped_kind_renders_whole_with_every_section_in_order(self) -> None:
        """Native Claude and Codex briefs and a Codex CLI worker's: the kind's own parts and the shared
        ones, an issue task and a --source task, with the review checkpoint and without."""
        root = os.path.dirname(os.path.dirname(waveprep.TEMPLATES))
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "tasks"))
            with open(os.path.join(root, ".github", "wave-brief.md")) as f, open(os.path.join(d, "project.md"), "w") as g:
                g.write(f.read())
            for task in ("t7", "p8"):
                with open(os.path.join(d, "tasks", f"{task}.md"), "w") as f:
                    f.write("# Task @@T@@\n")
            data: dict[str, Any] = {
                "wave": "wave-x-ludics", "repository": "lukstafi/ludics", "checkout": "/home/u/ludics",
                "worker_prefix": "wx", "agent_host": "mac-studio", "transport": "subagent", "kind": "claude",
                "standing_purpose": "standing iteration for @@T@@", "vars": {"COORDINATOR": "local_c", "MAIN": "main"},
                "profiles": {"sol": {"transport": "cli", "kind": "codex"},
                             "native": {"transport": "subagent", "kind": "codex"}},
                "hosts": {"rog": {"checkout": "/srv/ludics", "scratch": "/srv/scratch"}}}
            for review in (False, True):
                w = wave.parse_wave(os.path.join(d, "wave.json"), {**data, **({"review": {"kind": "claude", "model": "opus"}} if review else {})})
                for profile, host in (("", ""), ("sol", "rog"), ("native", "")):
                    for task, number, issue, source in (("t7", "7", "lukstafi/ludics#7", ""), ("p8", "9", "", "lukstafi/ludics#9")):
                        with self.subTest(review=review, profile=profile, task=task):
                            prep = waveprep.Prep(w, task, number, issue, source, A, "none", [], set(), "/state", profile, host)
                            brief = waveprep.brief_text(prep)
                            self.assertNotIn("@@", brief)
                            found = [line for line in brief.split("\n") if line.startswith("## ") and line in HEADINGS]
                            self.assertEqual(found, [h for h in HEADINGS if review or h != "## The review checkpoint"])
                            self.assertEqual(brief.count("REVIEW_REQUEST <PR number> <head sha>"), 1 if review else 0)
                            for rule in ("Accept a detector exemption only with a bound and evidence from the state's owner.",
                                         "the last two confirms since the latest at-open both have positive blocking counts",
                                         "Propose one design, considering removal first."):
                                self.assertEqual(" ".join(brief.split()).count(rule), 1 if review else 0, rule)
                            self.assertIn(f"`HANDBACK {task}`", brief)
                            self.assertIn('"purpose":"<what the run is for, in one line>"', brief)
                            self.assertIn("never borrow, copy or export a credential from another box, file or account", brief)
                            self.assertIn("fails on authentication or", brief)
                            self.assertIn("Any other failed push is not that gate.", brief)
                            self.assertIn("`pr-review.sh rerun lukstafi/ludics#<pr> <run id>...`", brief)
                            self.assertIn("gh pr view <pr> --repo lukstafi/ludics --json comments,reviews"
                                          f" --jq {shlex.quote(PR_FEED_FILTER)}", brief)
                            self.assertIn("gh api --paginate 'repos/lukstafi/ludics/issues/<pr>/reactions'", brief)
                            self.assertIn("gh api --paginate 'repos/lukstafi/ludics/pulls/<pr>/comments'", brief)
                            self.assertEqual(brief.count("- Credentials:"), 1, "a rule both transports follow is stated once")
                            assert_batch_wait(self, brief)
                            if profile == "native":
                                self.assertIn("You are a native Codex worker", brief)
                                self.assertIn("`send_message`", brief)
                                self.assertIn("`write_stdin`", brief)
                                own = brief.split("## Running tests")[1].split("## Landing: ship-pr")[0]
                                self.assertNotIn("bg-run.sh spawn", own)
                                self.assertNotIn("Claude Code", own)
                            elif profile:
                                self.assertIn("You are a Codex CLI worker of wave `wave-x-ludics`, task `" + task + "`", brief)
                                self.assertIn("tmux session on `rog`", brief)
                                self.assertIn("Never edit `/srv/ludics` (the project's main checkout", brief)
                                self.assertIn(f'> "/srv/scratch/wave-x-ludics/{task}/runs/<label>.log" 2>&1; echo "exit=$?"', brief)
                                self.assertIn("run in the\nforeground of your turn", brief)
                                own = brief.split("## Startup")[0] + brief.split("## Running tests")[1].split("## Requests")[0]
                                for word in ("bg-run.sh", "Claude Code", "subagent"):
                                    self.assertNotIn(word, own, "a Codex CLI worker's own parts speak of its own runtime")
                            else:
                                self.assertIn("You are a native worker (a Claude Code subagent)", brief)
                                self.assertIn("Never edit `/home/u/ludics` (the project's main checkout", brief)
                                self.assertIn('bg-run.sh spawn "' + os.path.join(d, "scratch", task) + '/runs" -- <cmd> [arg...]', brief)
                                self.assertNotIn("Codex", brief.split("## Landing: ship-pr")[0])

    def test_the_parts_are_split_as_the_code_says_and_no_kind_restates_a_shared_one(self) -> None:
        listed = {name: sorted(os.listdir(os.path.join(waveprep.TEMPLATES, name))) for name in ("shared", "native-claude", "native-codex", "native-gemini", "cli-codex", "cli-gemini")}
        self.assertEqual(listed.pop("shared"), sorted(waveprep.SHARED + waveprep.PLANNING))
        for kind, parts in listed.items():
            self.assertEqual(parts, sorted(waveprep.OWN), kind)
        self.assertEqual(set(waveprep.OWN) | set(waveprep.SHARED), set(waveprep.COMMON))
        # The shared parts name neither transport's mechanism for holding a run: that is each kind's blocking.md.
        for name in waveprep.SHARED:
            with open(os.path.join(waveprep.TEMPLATES, "shared", name)) as f:
                text = f.read()
            for word in ("bg-run.sh spawn", "bg-run.sh wait", "subagent", "codex exec"):
                self.assertNotIn(word, text, name)

    def test_native_gemini_wave_renders_brief_with_cross_family_review_and_paired_planning(self) -> None:
        root = os.path.dirname(os.path.dirname(waveprep.TEMPLATES))
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "tasks"))
            with open(os.path.join(root, ".github", "wave-brief.md")) as f, open(os.path.join(d, "project.md"), "w") as g:
                g.write(f.read())
            with open(os.path.join(d, "tasks", "t7.md"), "w") as f:
                f.write("# Task @@T@@\n")
            w = wave.parse_wave(os.path.join(d, "wave.json"), {
                "wave": "wave-x-neon", "repository": "lukstafi/ludics", "checkout": "/home/u/ludics",
                "worker_prefix": "wx", "agent_host": "mac-studio", "transport": "subagent", "kind": "gemini",
                "standing_purpose": "standing iteration for @@T@@", "project_part": ".github/wave-brief.md",
                "vars": {"COORDINATOR": "conv-123", "MAIN": "main"},
                "review": {"by_kind": {"gemini": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high"}}},
            })
            prep = waveprep.Prep(w, "t7", "7", "lukstafi/ludics#7", "", "a" * 40, "paired+critique", [], set(), "/state")
            brief = waveprep.brief_text(prep)
            self.assertNotIn("@@", brief)
            self.assertIn("You are a native Gemini worker (an Antigravity subagent)", brief)
            self.assertIn("coordinator conversation `conv-123`", brief)
            self.assertIn("## The review checkpoint", brief)
            self.assertIn("## Paired planning (mode: paired+critique)", brief)
            self.assertIn("Antigravity's reactive wakeup", brief)
            assert_batch_wait(self, brief)

    def test_a_minimal_ludics_wave_renders_every_shipped_part(self) -> None:
        root = os.path.dirname(os.path.dirname(waveprep.TEMPLATES))
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "tasks"))
            with open(os.path.join(root, ".github", "wave-brief.md")) as f, open(os.path.join(d, "project.md"), "w") as g:
                g.write(f.read())
            for task in ("t7", "p8"):
                with open(os.path.join(d, "tasks", f"{task}.md"), "w") as f:
                    f.write("# Task @@T@@\n")
            w = wave.parse_wave(os.path.join(d, "wave.json"), {
                "wave": "wave-x-ludics", "repository": "lukstafi/ludics", "checkout": "/home/u/ludics",
                "worker_prefix": "wx", "agent_host": "mac-studio", "transport": "subagent", "kind": "claude",
                "standing_purpose": "standing iteration for @@T@@", "project_part": ".github/wave-brief.md",
                "vars": {"COORDINATOR": "local_c", "MAIN": "main"},
                "profiles": {"sol": {"transport": "cli", "kind": "codex"}, "neon": {"transport": "cli", "kind": "gemini"}},
                "hosts": {"rog": {"checkout": "/srv/ludics", "scratch": "/srv/scratch"}}})
            # A CLI worker plans in every mode too: an A/B wave sends it issues of every tier.
            cases = [("t7", "7", "lukstafi/ludics#7", "", mode, profile, host)
                     for mode in waveprep.MODES for profile, host in (("", ""), ("sol", "rog"), ("neon", "rog"))]
            # ludics#1491: a --source task pairs too (a stage that closes no issue), its plan on its source issue.
            cases += [("p8", "9", "", "lukstafi/ludics#9", mode, "", "") for mode in waveprep.MODES]
            for task, number, issue, source, mode, profile, host in cases:
                with self.subTest(task=task, mode=mode, profile=profile):
                    prep = waveprep.Prep(w, task, number, issue, source, A, mode, [], set(), "/state", profile, host)
                    brief = waveprep.brief_text(prep)
                    self.assertNotIn("@@", brief)
                    self.assertIn("## Project conventions (read before editing)", brief)
                    assert_batch_wait(self, brief)
                    self.assertIn("`wave-x-ludics-" + task + "-" + (host or "mac-studio") + "-iterate`", brief)
                    self.assertEqual("## Paired planning" in brief, mode != "none")
                    self.assertEqual("PEER_CRITIQUE" in brief, mode == "paired+critique")
                    if mode != "none":
                        self.assertIn(f"one comment on lukstafi/ludics#{number} (`gh issue comment {number} --repo", brief)


def rec(n: int, state: str, verdict: str | None = None, sha: str = A, handle: str | None = None) -> dict[str, Any]:
    r: dict[str, Any] = {"request_id": f"wv-cc-{n}", "state": state, "observed_sha": sha,
                         "request": {"execution_host": "rog", "repository": "o/staging"}}
    if verdict:
        r["verdict"] = verdict
    if handle:
        r["handle"] = handle
    return r


class Loop(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = os.path.join(self.dir, "wave.json")
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir), f)
        self.cfg = load_config(SCRIPT, {"HOME": self.dir})
        self.calls: list[list[str]] = []
        self.answers: list[Done] = []
        self.tips: list[Any] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        self.calls.append(argv[1:])
        return self.answers.pop(0)

    def stop(self, _: float) -> None:
        open(os.path.join(self.dir, "loops.stop"), "w").close()

    def drive(self, records: list[dict[str, Any]], *extra: str) -> tuple[int, str]:
        tips = iter(self.tips)

        def head(*_args: object) -> Any:
            return next(tips)

        with (mock.patch.object(waveloop, "listing", return_value=Done(0, json.dumps(records))),
              mock.patch.object(waveloop, "run", side_effect=self.fake_run),
              mock.patch.object(revision, "branch_head", side_effect=head),
              mock.patch.object(waveloop, "sleep", side_effect=self.stop)):
            rc, out, err = captured(waveloop.cmd_loop, self.cfg, [self.path, "cc", *extra])
        return rc, out + err

    def starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["execution", "tip-run"] and c[2] != "--wait"]

    def test_a_restart_waits_on_its_running_run_and_starts_nothing(self) -> None:
        running = rec(3, "running", handle="bg-run:rog:/runs/x")
        self.answers = [Done(3, "TIP-RUN RUNNING wv-cc-3 rog /runs/x: RUNNING"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /runs/x\n")]
        self.tips = [A]
        rc, out = self.drive([rec(1, "concluded", "pass", B), rec(2, "concluded", "not-launched", A), running])
        self.assertEqual(rc, 0, out)
        self.assertIn("RESUME wv-cc-3", out)
        self.assertEqual(self.starts(), [], "a restart must never start a second run")
        self.assertEqual([c[:4] for c in self.calls], [["execution", "tip-run", "--wait", "wv-cc-3"]] * 2)
        self.assertIn("STOPPED", out)

    def test_an_outstanding_record_of_any_other_shape_is_unknown(self) -> None:
        for records in ([rec(1, "launching")], [rec(1, "uncertain")], [rec(1, "running")],
                        [rec(1, "running", handle="bg-run:rog:/a"), rec(2, "reserved")]):
            with self.subTest(records):
                rc, out = self.drive(records)
                self.assertEqual(rc, 4, out)
                self.assertIn("UNKNOWN: outstanding", out)
                self.assertEqual(self.calls, [])

    def test_a_recorded_red_blocks_a_restart_until_resume_after_names_it(self) -> None:
        records = [rec(1, "concluded", "pass", B), rec(2, "concluded", "fail", A), rec(3, "concluded", "not-launched", C)]
        rc, out = self.drive(records)
        self.assertEqual(rc, 1)
        self.assertIn("RED wv-cc-2 (recorded, fail at", out)
        self.assertEqual(self.calls, [])
        self.tips = [A, A]  # explicit recovery judges even the red commit again
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-4 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-4 pass rog {A} /r\n")]
        rc, out = self.drive(records, "--resume-after", "wv-cc-2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.starts()), 1)
        os.unlink(os.path.join(self.dir, "loops.stop"))
        rc, out = self.drive([rec(1, "concluded", "cancelled", A)])
        self.assertEqual(rc, 1)
        self.assertIn("CANCELLED wv-cc-1", out)

    def test_resume_after_a_targeted_pass_still_judges_the_red_sha(self) -> None:
        rerun = rec(1, "concluded", "pass", A)
        rerun["request_id"] = "wv-cc-rerun-1"
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /r\n")]
        self.tips = [A, A]
        rc, out = self.drive([rec(2, "concluded", "fail", A), rerun], "--resume-after", "wv-cc-2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.starts()), 1)
        self.assertIn("--tip", self.starts()[0])

    def test_rerun_derives_a_non_integration_payload_and_separate_prefix(self) -> None:
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 rog {A} /r\n")]
        rc, out = self.drive([rec(2, "concluded", "fail", A)], "--rerun", "wv-cc-2", "--", "tools/repeat", "failed")
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual(start[3:], ["--id-prefix", "wv-cc-rerun", "--checkout", "/home/u/integ", "--cpu",
                                     "--", "tools/repeat", "failed"])
        with open(start[2]) as f:
            payload = json.load(f)
        self.assertNotIn("integration", payload, "a targeted pass must never replace the integration fail")
        self.assertEqual(payload["requested_revision"], A)
        self.assertEqual(payload["execution_host"], "rog")
        self.assertIn("TIP-RUN STARTED", out)

    def gpu_loop(self) -> None:
        data = wave_data(self.dir)
        data["loops"]["cc"].update(purpose="GPU integration loop, hip: tests", integration=False, cpu=False,
                                   command=["env", "OCANNL_BACKEND=hip", "tools/run", "all"])
        with open(self.path, "w") as f:
            json.dump(data, f)

    def test_a_targeted_gpu_rerun_is_served_and_never_claims_the_full_loop(self) -> None:
        # ludics#1158: the rerun keeps tip-run's backend pin, and without --full-loop its record
        # says it was no full-loop pass, so it is never the backend's last green.
        self.gpu_loop()
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 rog {A} /r\n")]
        rc, out = self.drive([rec(2, "concluded", "fail", A)], "--rerun", "wv-cc-2", "--",
                             "env", "OCANNL_BACKEND=hip", "tools/repeat")
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual(start[3:], ["--id-prefix", "wv-cc-rerun", "--checkout", "/home/u/integ",
                                     "--", "env", "OCANNL_BACKEND=hip", "tools/repeat"])
        with open(start[2]) as f:
            payload = json.load(f)
        self.assertEqual((payload["purpose"], payload["requested_revision"], "integration" in payload),
                         ("GPU integration loop, hip: tests", A, False))

    def test_a_gpu_loops_own_run_says_it_is_the_full_loop(self) -> None:
        self.gpu_loop()
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /r\n")]
        self.tips = [A, A]
        rc, out = self.drive([rec(2, "concluded", "pass", B)])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.starts()[0][3:], ["--tip", "master", "--id-prefix", "wv-cc", "--checkout", "/home/u/integ",
                                                "--full-loop", "--", "env", "OCANNL_BACKEND=hip", "tools/run", "all"])

    def test_rerun_refuses_a_missing_non_red_or_unreadable_revision(self) -> None:
        for records in ([], [rec(2, "concluded", "pass", A)], [rec(2, "running", "fail", A)],
                        [rec(2, "concluded", "fail", "bad")]):
            with self.subTest(records=records):
                rc, out = self.drive(records, "--rerun", "wv-cc-2", "--", "tools/repeat")
                self.assertEqual(rc, 2, out)
                self.assertEqual(self.calls, [])

    def test_a_not_launched_tip_is_run_again_and_a_pass_goes_on(self) -> None:
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {A} /runs/a b\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {A} /runs/a b\n")]
        self.tips = [A, A]
        rc, out = self.drive([rec(1, "concluded", "pass", B), rec(2, "concluded", "not-launched", A)])
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual(start[3:], ["--tip", "master", "--id-prefix", "wv-cc", "--checkout", "/home/u/integ", "--cpu",
                                     "--", "tools/run", "all"])
        with open(start[2]) as f:
            self.assertEqual(json.load(f)["integration"], True)
        self.assertIn(f"PASS wv-cc-3 at {A}", out)

    def test_a_stop_file_that_is_a_dangling_or_looping_link_stops_the_loop(self) -> None:
        # #1076: os.path.exists() follows the link and reads either as no stop file.
        for name, target in (("loops.stop", "nowhere"), ("loop-cc.stop", "loop-cc.stop")):
            with self.subTest(name):
                link = os.path.join(self.dir, name)
                os.symlink(target, link)
                self.answers, self.tips, self.calls = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n")], [A], []
                rc, out = self.drive([])
                os.unlink(link)
                self.assertEqual(rc, 0, out)
                self.assertIn("STOPPED (stop file)", out)
                self.assertEqual(self.starts(), [], "a stopped loop starts nothing")

    def test_a_red_carries_tip_run_s_halt_note_and_ends_as_any_red(self) -> None:
        note = f"matches the standing halt: its commit {A} is {A[:8]}, which the reason names; the halt's reason: red at {A[:8]}"
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-1 fail rog {A} /r\nTIP-RUN HALT wv-cc-9 other run\n"
                                f"TIP-RUN HALT wv-cc-1 {note}\n")]
        self.tips = [A]
        rc, out = self.drive([])
        self.assertEqual(rc, 1)
        self.assertIn(f"RED wv-cc-1 (fail at {A}, log /r): the coordinator's *On a red at the tip* (references/integration-loop.md), then restart"
                      f" with --resume-after wv-cc-1 -- {note}\n", out)
        self.assertNotIn("other run", out, "only the line naming this run is carried")

    def test_red_unknown_and_unread_tip_end_distinctly(self) -> None:
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"), Done(0, f"TIP-RUN CONCLUDED wv-cc-1 fail rog {A} /r\n")]
        self.tips = [A]
        rc, out = self.drive([])
        self.assertEqual(rc, 1)
        self.assertIn("RED wv-cc-1 (fail at", out)
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {A} /r\n"), Done(4, "TIP-RUN UNKNOWN wv-cc-1: x\n")]
        self.tips = [A]
        rc, out = self.drive([])
        self.assertEqual(rc, 4)
        self.assertIn("UNKNOWN: tip-run --wait wv-cc-1 exited 4", out)
        self.calls = []
        self.tips = [("gh: down", 1)]
        rc, out = self.drive([])
        self.assertEqual(rc, 0)
        self.assertIn("NOTE the tip of master is unread", out)
        self.assertEqual(self.calls, [], "an unread tip is never taken as moved")

    def test_a_second_driver_is_refused(self) -> None:
        import fcntl

        logs = os.path.join(self.dir, "logs")
        os.makedirs(logs)
        with open(os.path.join(logs, "loop-cc.lock"), "a") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            rc, out = self.drive([])
        self.assertEqual(rc, 1)
        self.assertIn("another driver holds", out)


def slot_rec(box: str = "rog", n: int = 1, state: str = "launching") -> dict[str, Any]:
    return {"request_id": f"wv-cc-slot-{box}-{n}", "state": state, "slot_reservation": True,
            "request": {"execution_host": box, "repository": "o/staging", "standing": True, "wave": "wv"}}


class ReservedLoop(unittest.TestCase):
    """THE RESERVED SLOT (ludics#1187): the reservation the driver keeps, the ``--reserved`` it passes,
    and failover to the standby and return (the decision's last conformance case)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.path = os.path.join(self.dir, "wave.json")
        data = wave_data(self.dir)
        data["loops"]["cc"].update(reserve_slot=True, standby={"box": "tuf", "checkout": "/home/u/standby"},
                                   failover_after=600)
        with open(self.path, "w") as f:
            json.dump(data, f)
        self.cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": "rog tuf mx",
                                        "FLEET_BOX_CORRECTNESS_SLOTS": "rog=4 tuf=3 mx=2"})
        self.calls: list[list[str]] = []
        self.answers: list[Done] = []
        self.records: list[dict[str, Any]] = []
        self.payloads: list[dict[str, Any]] = []
        self.keep_concluded = False  # conclude as the registry does, the record kept, concluded

    def edit(self, **entry: Any) -> None:
        """Edit the cc loop's entry in the wave file, as a coordinator moving its home does."""
        with open(self.path) as f:
            data = json.load(f)
        data["loops"]["cc"].update(entry)
        data["loops"]["cc"] = {k: v for k, v in data["loops"]["cc"].items() if v is not None}
        with open(self.path, "w") as f:
            json.dump(data, f)

    def concluded(self) -> list[str]:
        return [p["request_id"] for p in self.payloads if p.get("verdict") == "not-launched"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        args = argv[1:]
        self.calls.append(args)
        if args[:2] == ["execution", "run"]:
            with open(args[2]) as f:
                payload = json.load(f)
            self.payloads.append(payload)
            self.records.append(slot_rec(payload["execution_host"], int(payload["request_id"].rsplit("-", 1)[1])))
            return Done(0, "{}")
        if args[:2] == ["execution", "conclude"]:
            with open(args[2]) as f:
                done = json.load(f)
            self.payloads.append(done)
            if self.keep_concluded:
                self.records = [{**r, "state": "concluded", "verdict": done["verdict"]}
                                if r["request_id"] == done["request_id"] else r for r in self.records]
            else:
                self.records = [r for r in self.records if r["request_id"] != done["request_id"]]
            return Done(0, "{}")
        return self.answers.pop(0)

    def drive(self, tips: list[str], clocks: list[float], sleeps: int, *extra: str) -> tuple[int, str]:
        tip_iter, clock_iter = iter(tips), iter(clocks)
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) >= sleeps:
                open(os.path.join(self.dir, "loops.stop"), "w").close()

        def listed(_cfg: object, *_: object, **__: object) -> Done:
            return Done(0, json.dumps(self.records))

        def head(*_args: object) -> str:
            return next(tip_iter)

        with (mock.patch.object(waveloop, "listing", side_effect=listed),
              mock.patch.object(waveloop, "run", side_effect=self.fake_run),
              mock.patch.object(revision, "branch_head", side_effect=head),
              mock.patch.object(waveloop, "clock", side_effect=lambda: next(clock_iter)),
              mock.patch.object(waveloop, "sleep", side_effect=sleep)):
            rc, out, err = captured(waveloop.cmd_loop, self.cfg, [self.path, "cc", *extra])
        return rc, out + err

    def starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["execution", "tip-run"] and c[2] != "--wait"]

    def test_the_reservation_is_taken_once_and_every_start_names_it(self) -> None:
        self.records = [rec(1, "concluded", "pass", B)]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.payloads[0]["request_id"], "wv-cc-slot-rog-1")
        self.assertEqual({k: self.payloads[0][k] for k in ("execution_host", "standing", "slot_reservation", "checkout",
                                                           "requested_revision", "kind", "transport")},
                         {"execution_host": "rog", "standing": True, "slot_reservation": True, "checkout": "/home/u/integ",
                          "requested_revision": "head-of:master", "kind": "correctness", "transport": "coordinator"})
        self.assertNotIn("integration", self.payloads[0], "a reservation is no integration record")
        self.assertIn("RESERVED wv-cc-slot-rog-1 on rog: workers' batches there take 2 of 4 slots; slot 3 is the short-batch lane (--short)", out)
        start = self.starts()[0]
        self.assertEqual(start[start.index("--reserved") + 1], "wv-cc-slot-rog-1")
        self.assertEqual(start[start.index("--checkout") + 1], "/home/u/integ")
        # A restart keeps it, takes none.
        os.unlink(os.path.join(self.dir, "loops.stop"))
        self.calls.clear()
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual([c[:2] for c in self.calls if c[:2] == ["execution", "run"]], [])
        self.assertIn("RESERVED wv-cc-slot-rog-1 on rog (outstanding, kept): workers' batches there take 2 of 4 slots;", out)

    def test_the_reserved_line_counts_the_slots_the_slots_own_order_gives(self) -> None:
        for slots, tokens, want, cpu, gpu, short in (
                ("1", "1", "1 of 1 slots; no short-batch lane", [1], [1], None),
                ("2", "2", "1 of 2 slots; no short-batch lane", [1], [1], None),
                ("6", "6", "4 of 6 slots; slot 5 is the short-batch lane (--short)", [1, 2, 3, 4], [1, 2, 3, 4], (True, 5)),
                ("6", "2", "2 of 6 slots with --cpu, 2 with a GPU; slot 5 is the short-batch lane (--cpu --short)", [4, 3], [1, 2], (True, 5)),
                ("4", "2", "1 of 4 slots with --cpu, 2 with a GPU; no short-batch lane", [3], [1, 2], None),
                ("4", "3", "0 of 4 slots with --cpu, 2 with a GPU; slot 3 is the short-batch lane (GPU --short)", [], [1, 2], (False, 3)),
                ("x", "1", "one fewer of its slots", None, None, None), ("4", "x", "one fewer of its slots", None, None, None)):
            with self.subTest(slots=slots, tokens=tokens):
                cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": "rog", "FLEET_BOX_CORRECTNESS_SLOTS": f"rog={slots}",
                                           "FLEET_BOX_GPU_TOKENS": f"rog={tokens}"})
                self.assertEqual(waveloop.workers_slots(cfg, "rog"), want)
                if cpu is None:
                    continue
                # The same box through a batch's own steps, the reservation read off a registry record.
                cap, bound = int(slots), int(tokens) if int(tokens) < int(slots) else 0
                kept = slot.Reservation(cap, "wv-cc-slot-rog-1", False) if cap > 1 else None
                lane = slot.lane_slot(cap, bound, kept)
                self.assertEqual([slot.slot_order(cap, bound, c, kept, lane, False) for c in (True, False)], [cpu, gpu])
                self.assertEqual(lane, short and short[1])
                if short:
                    self.assertEqual(slot.slot_order(cap, bound, short[0], kept, lane, True)[0], lane)

    def test_the_loops_refusal_line_carries_the_windows_facts(self) -> None:
        # THE HOLDER'S FACTS (registry.py, ludics#1698): tip-run's own yield, whole on the loop's line.
        window = {"request_id": "m-1", "state": "running", "window": True, "hold_opened_at": "2026-12-10T16:00:00+00:00",
                  "request": {"execution_host": "rog", "kind": "measurement", "wave": "other-wave", "worker": "t9"},
                  "deadline_at": "2026-12-10T17:00:00+00:00", "deadline_left": 2520}
        why = tiprun.reserved_refusal([{**slot_rec(), "state": "suspended", "suspended_by": "m-1"}, window], "rog",
                                      "wv-cc-2", "/home/u/integ", "wv-cc-slot-rog-1")
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, f"TIP-RUN NOT STARTED wv-cc-2: {why}; nothing reserved\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"NOT STARTED at {A} on rog: TIP-RUN NOT STARTED wv-cc-2: its slot reservation wv-cc-slot-rog-1"
                      " is suspended by m-1, a measurement window holding rog; measurement window m-1 of wave other-wave,"
                      " task t9, due by 2026-12-10T17:00:00+00:00 (in 42 min); nothing reserved", out)

    def test_a_line_breaking_wave_name_keeps_the_loops_line_whole(self) -> None:
        # The review checkpoint: the registry's one_line escape, read back through the loop's reader.
        from ludics.fleetworker import registry
        window = {"request_id": "m-1", "window": True, "deadline_at": "2026-12-10T17:00:00+00:00", "deadline_left": 2520,
                  "request": {"execution_host": "rog", "kind": "measurement", "wave": "release\ncandidate", "worker": "t9"}}
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, f"TIP-RUN NOT STARTED wv-cc-2: the reservation was refused (above): box owned by x;"
                                f" {registry.holder_facts(window)}\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn("of wave release\\u000acandidate, task t9, due by 2026-12-10T17:00:00+00:00 (in 42 min)\n", out)

    def test_a_real_pending_mark_with_a_line_break_reaches_the_loops_line_whole(self) -> None:
        # The confirm checkpoint: a mark as the registry lists it, through tip-run's pending_on and
        # the loop's reader, the complete line asserted.
        mark = {"box": "rog", "id": "m-2", "worker": "t\n9", "wave": "release\ncandidate", "deadline": 600,
                "seen": "2026-12-10T16:00:00+00:00", "expires": "2026-12-10T16:30:00+00:00", "expires_left": 1700}
        with mock.patch.object(tiprun, "pending_windows", return_value=Done(0, json.dumps([mark]))):
            why = tiprun.pending_on(self.cfg, "rog")
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, f"TIP-RUN NOT STARTED wv-cc-2: {why}; nothing reserved\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"NOT STARTED at {A} on rog: TIP-RUN NOT STARTED wv-cc-2: pending window m-2 (t\\u000a9, 1700s left)"
                      " waits for rog; a loop run starts no new run before it opens (registry.py, THE PENDING WINDOW);"
                      " pending window m-2 of wave release\\u000acandidate, task t\\u000a9, not open yet, so no deadline"
                      " runs; once its hold opens it is due within 10 min; its mark lapses in 29 min unless it is asked"
                      " again; nothing reserved\n", out)

    def test_failover_after_the_threshold_and_return_on_the_first_home_start(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: measurement window m-1 holds rog\n"),
                        Done(1, "TIP-RUN NOT STARTED wv-cc-3: measurement window m-1 holds rog\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-4 tuf {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-4 pass tuf {A} /r\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-5 rog {C} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-5 pass rog {C} /r\n")]
        rc, out = self.drive([A, A, C, C], [0, 700], 2)
        self.assertEqual(rc, 0, out)
        boxes = [(s[s.index("--checkout") + 1], s[s.index("--reserved") + 1]) for s in self.starts()]
        self.assertEqual(boxes, [("/home/u/integ", "wv-cc-slot-rog-1"), ("/home/u/integ", "wv-cc-slot-rog-1"),
                                 ("/home/u/standby", "wv-cc-slot-tuf-1"), ("/home/u/integ", "wv-cc-slot-rog-1")],
                         "home first every step; the standby only past the threshold")
        self.assertIn("FAILOVER to tuf: rog has refused every start for 700s (failover_after 600s)", out)
        self.assertIn("RETURNED to rog: wv-cc-5 runs at home", out)
        self.assertIn("RELEASED wv-cc-slot-tuf-1 on tuf", out)
        self.assertEqual([r["request_id"] for r in self.records if r.get("slot_reservation")], ["wv-cc-slot-rog-1"])
        with open(os.path.join(self.dir, "logs", "loop-cc-standby.json")) as f:
            self.assertEqual(json.load(f)["execution_host"], "tuf")

    def test_no_failover_before_the_threshold_nor_across_an_idle_tip(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n"), Done(1, "TIP-RUN NOT STARTED wv-cc-3: x\n")]
        # Refused at 0, the tip judged (idle: the streak ends), refused again at 700: a streak of 0 s.
        rc, out = self.drive([A, B, A], [0, 700], 3)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.starts()), 2)
        self.assertNotIn("FAILOVER", out)
        self.assertNotIn("/home/u/standby", json.dumps(self.calls))

    def test_an_unknown_start_never_fails_over(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.answers = [Done(4, "TIP-RUN UNKNOWN wv-cc-2: rog did not answer\n")]
        rc, out = self.drive([A], [0, 10_000], 5)
        self.assertEqual(rc, 4, out)
        self.assertEqual(len(self.starts()), 1)

    def test_a_restart_failed_over_goes_straight_to_the_standby_while_home_refuses(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec(), slot_rec("tuf")]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n"), Done(0, f"TIP-RUN STARTED wv-cc-3 tuf {A} /r\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass tuf {A} /r\n")]
        rc, out = self.drive([A, A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertIn("RESUME failed over to tuf (wv-cc-slot-tuf-1 outstanding)", out)
        self.assertEqual([s[s.index("--checkout") + 1] for s in self.starts()], ["/home/u/integ", "/home/u/standby"])
        self.assertEqual(self.concluded(), [], "a restart that keeps the home and standby releases nothing")

    def test_two_reservations_on_a_box_are_unknown(self) -> None:
        self.records = [slot_rec(), slot_rec(n=2)]
        rc, out = self.drive([], [], 1)
        self.assertEqual(rc, 4)
        self.assertIn("are all outstanding on rog", out)
        self.assertEqual(self.calls, [])

    def test_release_concludes_every_reservation_of_the_loop(self) -> None:
        # Not this loop's: another loop's reservation, a reservation of a loop named cc-slot-rog (its
        # id has this loop's shape on box "rog-slot-tuf", but it stands on tuf), and that loop's run.
        # And one of this loop's shape whose record names another wave (a colliding prefix).
        others = [{**slot_rec("rog"), "request_id": "other-slot-rog-1"},
                  {**slot_rec("tuf"), "request_id": "wv-cc-slot-rog-slot-tuf-1"},
                  {**rec(3, "running"), "request_id": "wv-cc-slot-rog-3"},
                  {**slot_rec("tuf", 2), "request": {**slot_rec("tuf")["request"], "wave": "wv-x"}}]
        self.records = [slot_rec(), slot_rec("tuf"), *others]
        rc, out = self.drive([], [], 1, "--release")
        self.assertEqual(rc, 0, out)
        self.assertEqual([p["request_id"] for p in self.payloads], ["wv-cc-slot-rog-1", "wv-cc-slot-tuf-1"])
        self.assertEqual({p["verdict"] for p in self.payloads}, {"not-launched"})
        self.assertEqual(self.records, others, "another loop's is not this one's")

    def test_release_after_moving_the_home_concludes_the_old_box_too(self) -> None:
        # ludics#1394: the entry edited first (rog -> mx), then --release: rog's must not stay outstanding.
        self.records = [slot_rec(), slot_rec("tuf")]
        self.edit(box="mx", checkout="/home/u/mx")
        rc, out = self.drive([], [], 1, "--release")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-rog-1", "wv-cc-slot-tuf-1"])
        self.assertEqual(self.records, [])
        self.assertIn("RELEASED wv-cc-slot-rog-1 on rog", out)
        self.assertIn("RELEASED: the loop holds no reserved slot", out)

    def test_a_restart_after_moving_the_home_releases_the_old_box_and_keeps_the_standby(self) -> None:
        # ludics#1394: failed over to tuf, the home edited rog -> mx, restarted with no --release.
        self.records = [rec(1, "concluded", "pass", B), slot_rec(), slot_rec("tuf")]
        self.edit(box="mx", checkout="/home/u/mx")
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n"), Done(1, "TIP-RUN NOT STARTED wv-cc-2: y\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-rog-1"], "only the old home's, never the standby's")
        self.assertIn("RELEASED wv-cc-slot-rog-1 on rog: no longer the loop's home or standby", out)
        self.assertIn("RESERVED wv-cc-slot-mx-1 on mx: workers' batches there take 1 of 2 slots; no short-batch lane", out)
        self.assertIn("RESUME failed over to tuf (wv-cc-slot-tuf-1 outstanding)", out)
        self.assertLess(out.index("RELEASED wv-cc-slot-rog-1"), out.index("RESERVED wv-cc-slot-mx-1"))
        self.assertEqual(sorted(r["request_id"] for r in self.records if r.get("slot_reservation")),
                         ["wv-cc-slot-mx-1", "wv-cc-slot-tuf-1"])
        self.assertEqual([(s[s.index("--checkout") + 1], s[s.index("--reserved") + 1]) for s in self.starts()],
                         [("/home/u/mx", "wv-cc-slot-mx-1"), ("/home/u/standby", "wv-cc-slot-tuf-1")])

    def test_a_restart_after_a_case_only_rename_reserves_the_roster_spelling(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), {**slot_rec(), "request_id": "wv-cc-slot-ROG-1",
                                                         "request": {**slot_rec()["request"], "execution_host": "ROG"}}]
        self.keep_concluded = True  # the concluded ROG-1 stays in the full listing ensure() numbers from
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n")]
        rc, out = self.drive([A], [0], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-ROG-1"], "tip-run and the registry compare the host exactly")
        # next_id folds case, as the registry refuses an id differing from one it holds only by case.
        self.assertIn("RESERVED wv-cc-slot-rog-2 on rog: workers' batches there take 2 of 4 slots; slot 3 is the short-batch lane (--short)", out)
        start = self.starts()[0]
        self.assertEqual(start[start.index("--reserved") + 1], "wv-cc-slot-rog-2")

    def test_a_restart_with_reserve_slot_dropped_releases_every_reservation(self) -> None:
        self.records = [rec(1, "concluded", "pass", B), slot_rec()]
        self.edit(reserve_slot=None, standby=None, failover_after=None)
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: x\n")]
        rc, out = self.drive([A], [], 1)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.concluded(), ["wv-cc-slot-rog-1"])
        self.assertIn("RELEASED wv-cc-slot-rog-1 on rog: the loop no longer reserves a slot", out)
        self.assertNotIn("--reserved", self.starts()[0])

    def test_a_rerun_runs_where_the_red_ran_under_that_boxs_reservation(self) -> None:
        red = rec(4, "concluded", "fail", A)
        red["request"]["execution_host"] = "tuf"
        self.records = [red, slot_rec(), slot_rec("tuf")]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 tuf {A} /r\n")]
        rc, out = self.drive([], [], 1, "--rerun", "wv-cc-4", "--", "tools/run", "one")
        self.assertEqual(rc, 0, out)
        start = self.starts()[0]
        self.assertEqual((start[start.index("--checkout") + 1], start[start.index("--reserved") + 1]),
                         ("/home/u/standby", "wv-cc-slot-tuf-1"))
        with open(os.path.join(self.dir, "logs", "loop-cc-rerun.json")) as f:
            self.assertEqual(json.load(f)["execution_host"], "tuf")

    def test_the_wave_files_reservation_keys(self) -> None:
        good = wave_data("/tmp/x")
        cc = good["loops"]["cc"]
        loop = wave.parse_wave("/tmp/x/wave.json", {**good, "loops": {"cc": {**cc, "reserve_slot": True}}}).loops["cc"]
        self.assertEqual((loop.reserve_slot, loop.standby, loop.failover_after), (True, None, 1800))
        for entry, why in (({**cc, "reserve_slot": True, "cpu": False}, "reserve_slot needs cpu"),
                           ({**cc, "standby": {"box": "tuf", "checkout": "/s"}}, "standby needs reserve_slot"),
                           ({**cc, "reserve_slot": True, "standby": {"box": "rog", "checkout": "/s"}}, "another box"),
                           ({**cc, "reserve_slot": True, "standby": {"box": "tuf"}}, "lacks"),
                           ({**cc, "reserve_slot": True, "failover_after": 60}, "failover_after needs a standby"),
                           ({**cc, "reserve_slot": True, "standby": {"box": "tuf", "checkout": "/s"}, "failover_after": 0},
                            "positive whole number"),
                           ({**cc, "reserve_slot": "yes"}, "true or false")):
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError) as caught:
                    wave.parse_wave("/tmp/x/wave.json", {**good, "loops": {"cc": entry}})
                self.assertIn(why, str(caught.exception))


class Decide(WaveDirCase):
    """wave decide: a decision posted under the right heading, labelled, and recorded for the ledger."""

    URL = "https://github.com/o/up/issues/2154#issuecomment-7"

    def setUp(self) -> None:
        super().setUp()
        self.comment = Done(0, self.URL + "\n")
        self.body = os.path.join(self.dir, "body.md")

    def helper(self, argv: list[str], **_: Any) -> Done:
        self.shim_calls.append([os.path.basename(argv[0]), *argv[1:]])
        return self.comment

    @contextlib.contextmanager
    def world(self, label_rc: int = 0, gate: int = 0) -> Generator[FakeTool]:
        with (FakeTool("gh") as gh, mock.patch.object(wavedecide, "anchor_gate", return_value=gate),
              mock.patch.object(wavedecide, "run", side_effect=self.helper)):
            gh.route((When(prefix=("issue", "edit")), Answer(rc=label_rc, stderr="label not found" if label_rc else "")))
            yield gh

    def decide(self, text: str, *args: str, tier: str = "mid-wave", call: str = "part 2 may add a bounded replay") -> tuple[int, str, str]:
        with open(self.body, "w") as f:
            f.write(text)
        return captured(wavedecide.cmd_decide, self.cfg, [self.path, "2154", "--tier", tier, "--call", call, "--body-file", self.body,
                                                          "--by", "Claude Fable 5.2", *args])

    def records(self) -> list[dict[str, Any]]:
        with open(os.path.join(self.wavedir, "decisions.jsonl")) as f:
            return [json.loads(line) for line in f]

    def test_a_mid_wave_call_is_posted_as_the_waves_own_labelled_and_recorded_unreviewed(self) -> None:
        with self.world() as gh:
            rc, out, err = self.decide("**Coordinator decision (wv)**: part 2 may add a bounded replay.\n", "--task", "t2154")
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(self.shim_calls, [["pr-review.sh", "comment", "o/up#2154", "--body-file", self.body, "--coordinator", "Claude Fable 5.2"]])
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

    def test_the_tier_and_the_heading_must_agree_on_whose_decision_it_is(self) -> None:
        heading = "## Decision update (maintainer, via the wave coordinator)"
        with self.world():
            rc, out, _ = self.decide(f"{heading}\n\nDefine all three specs.\n", tier="3", call="define all three specs")
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.shim_calls[0][1:], ["comment", "o/up#2154", "--body-file", self.body], "the maintainer's answer carries no wave footer")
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
                          ([*good[:6], "--body-file", "/nonexistent/body.md", *good[8:]], "cannot be read"),
                          ([*good, "--task"], "--task needs a value"), ([*good, "--force", "1"], "unknown option --force")):
            rc, _, err = captured(wavedecide.cmd_decide, self.cfg, args)
            self.assertEqual(rc, 2, args)
            self.assertIn(why, err)
        rc, _, err = captured(wavedecide.cmd_decisions, self.cfg, [])
        self.assertIn("name the wave file", err)


def row(task: str, **fields: str) -> dict[str, Any]:
    base = {"transport": "cli", "kind": "codex", "worker": f"w1-{task[1:]}", "agent_host": "far", "state": "launched",
            "issue": f"o/up#{task[1:]}"}
    return {"task": task, "fields": {**base, **fields}}


class Markers(unittest.TestCase):
    def test_t1357_fenced_result_and_quoted_marker_are_examples_in_a_handback(self) -> None:
        for fence in ("````", "~~~~"):
            with self.subTest(fence=fence):
                got = wavedrive.classify(
                    f"HANDBACK t42\n{fence}text\nEXECUTION_RESULT {{}}\n"
                    f"{fence[:-1]}\nEXECUTION_RESULT {{}}\n{fence} still inside\n"
                    f"{fence[0] * 3}\n/pull/6\n{fence[0] * 5}\n"
                    f"> REVIEW_REQUEST 8 {A}\n> /pull/9\nMerged /pull/7\n")
                self.assertEqual((got.kind, got.pr), ("handback", "7"))
        quoted = wavedrive.classify("HANDBACK t42\n  > EXECUTION_RESULT {} from /pull/8\nMerged /pull/7\n")
        self.assertEqual((quoted.kind, quoted.pr), ("handback", "7"))

    def test_quoted_blocks_do_not_change_first_and_last_marker_positions(self) -> None:
        for message in ("> Preface\nHANDBACK t42\nMerged /pull/7\n",
                        f"REVIEW_REQUEST 7 {A}\n> Postscript",
                        "HANDBACK t42\n    ```\nEXECUTION_RESULT {}\n    ```"):
            with self.subTest(message=message):
                got = wavedrive.classify(message)
                self.assertEqual(got.kind, "other")
                self.assertFalse(got.markerless)

    def test_exactly_one_marker_names_a_turn(self) -> None:
        request = "I need a leg.\n\nEXECUTION_REQUEST\n{\"request_id\":\"x\"}\nEND_EXECUTION_REQUEST\n"
        result = 'Done.\nEXECUTION_RESULT {"request_id":"x","run":"/r","exit":0,"observed_sha":"' + A + '"}\n'
        for message, want in ((request, "request"), (result, "result"), (f"PR open.\n\nREVIEW_REQUEST 7 {A}\n", "review"),
                              (f"Fixed.\nCONFIRM_REQUEST #7 {A}  \n\n", "confirm"),
                              ("HANDBACK t42\nPR https://github.com/o/staging/pull/7 merged at abc.\n", "handback")):
            self.assertEqual(wavedrive.classify(message).kind, want, message)
        self.assertEqual(wavedrive.classify(result + result).results.__len__(), 2)
        got = wavedrive.classify(f"REVIEW_REQUEST 7 {A}")
        self.assertEqual((got.pr, got.sha), ("7", A))
        self.assertEqual(wavedrive.classify("HANDBACK t42\nsee o/staging/pull/19 and /pull/20").pr, "19")

    def test_anything_else_is_other_and_says_what_it_saw(self) -> None:
        for message, why in (("", "an empty final message"), ("NEEDS_DESIGN the solver\n", "the last line starts 'NEEDS_DESIGN'"),
                             (f"REVIEW_REQUEST 7 {A[:39]}", "the last line starts 'REVIEW_REQUEST'"),
                             (f"REVIEW_REQUEST 7 {A}\nThanks!", "the last line starts 'Thanks!'"),
                             (f"I will send REVIEW_REQUEST 7 {A} soon", "the last line starts 'I'"),
                             ("Result: EXECUTION_RESULT {}", "the last line starts 'Result:'"),
                             ('EXECUTION_RESULT {"request_id":"a"}\nEXECUTION_RESULT {"request_id":"b"', "an EXECUTION_RESULT line that is not"),
                             ('EXECUTION_RESULT\n{"request_id":"a"}', "an EXECUTION_RESULT line that is not"),
                             (f'EXECUTION_RESULT {{}} done\nREVIEW_REQUEST 7 {A}', "an EXECUTION_RESULT line that is not"),
                             (f"EXECUTION_RESULT req-1 pass 0 {A} /tmp/run/log",
                              'EXECUTION_RESULT {"request_id":"...","run":"/abs/path","exit":0,"observed_sha":"<40-hex>"}'),
                             ("The HANDBACK follows\nPR 7", "the last line starts 'PR'"),
                             ("Summary before marker.\nHANDBACK t42\nPR /pull/7", "the last line starts 'PR'"),
                             (f"REVIEW_REQUEST 7 {A}\nHANDBACK t42\nPR /pull/7", "more than one marker: review, handback"),
                             (f"CONFIRM_REQUEST 7 {A}\nHANDBACK t42\nPR /pull/7", "more than one marker: confirm, handback"),
                             ('EXECUTION_RESULT {"request_id":"x"}\nHANDBACK t42\nPR /pull/7',
                              "more than one marker: result, handback"),
                             ("EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\nHANDBACK t42\nPR /pull/7",
                              "more than one marker: request, handback"),
                             ("HANDBACK t42\nPR /pull/7\nEXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST",
                              "more than one marker: request, handback"),
                             (f"HANDBACK t42\n...\nREVIEW_REQUEST 7 {A}", "more than one marker: review, handback"),
                             (f"EXECUTION_REQUEST\n{{}}\nEND_EXECUTION_REQUEST\nEXECUTION_RESULT {{}}", "more than one marker: request, result"),
                             ):
            got = wavedrive.classify(message)
            self.assertEqual(got.kind, "other", message)
            self.assertIn(why, got.why)

    def test_a_plan_envelope_is_a_plan_turn_whatever_markers_it_quotes(self) -> None:
        # A plan's Verification may quote a marker: the envelope is read first (PAIRED PLANNING).
        for message in ("Plan below.\nPLAN_READY\n## Verification\nEXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\nEND_PLAN_READY",
                        f"PLAN_READY\nEXECUTION_RESULT {{}}\nREVIEW_REQUEST 7 {A}\nEND_PLAN_READY\nThat is the plan."):
            self.assertEqual(wavedrive.classify(message).kind, "plan", message)
        self.assertEqual(wavedrive.classify("PLAN_READY\nno end\n").kind, "other", "an unterminated envelope is no plan")
        # A marker outside the envelope (agy's concatenated steps: a plan, then a review request) is never dropped.
        for outside in (f"REVIEW_REQUEST 7 {A}", "HANDBACK t42", "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST", "PLAN_ESCALATION A or B?"):
            got = wavedrive.classify(f"PLAN_READY\n> REVIEW_REQUEST 8 {A}\nEND_PLAN_READY\n{outside}")
            self.assertEqual((got.kind, got.why.startswith("a PLAN_READY plan beside another marker")), ("other", True), outside)

    def test_classify_reads_a_plan_where_save_plan_extracts_one(self) -> None:
        # One set of messages through both readers. ``why`` is the reason where they differ on purpose.
        spaces = [chr(c) for c in range(0x110000) if chr(c).isspace() and chr(c) != "\n"]
        plan = "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY"
        quoted = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST"
        messages: list[tuple[str, str]] = [
            *((text, "") for text in (
                plan, f"Plan below.\n\n{plan}\nThat is the plan.", "PLAN_READY \t\r\nA.\nEND_PLAN_READY\r\n", "no plan", "PLAN_READY\ncut off",
                "A.\nEND_PLAN_READY", "END_PLAN_READY\nA.\nPLAN_READY", f"PLAN_READY\n{quoted}\nEND_PLAN_READY", "PLAN_READY x\nA.\nEND_PLAN_READY",
                "PLAN_READY\n  PLAN_READY quoted, indented\n  END_PLAN_READY\nA.\nEND_PLAN_READY", "the PLAN_READY line\nA.\nEND_PLAN_READY",
                "> PLAN_READY\n> A.\n> END_PLAN_READY", f"  PLAN_READY\n{quoted}\n  END_PLAN_READY")),
            *((f"{space}PLAN_READY\nA.\n{close}END_PLAN_READY", "") for space in spaces for close in ("", space)),
            *((f"PLAN_READY\nA.\n{space}END_PLAN_READY", "") for space in spaces),
            *((f"PLAN_READY{space}\nA.\nEND_PLAN_READY{space}", "") for space in spaces),
            (f"```\n{plan}\n```", "a fence hides every marker from classify"),
            (f"{plan}\n```\nEND_PLAN_READY", "a fence hides every marker from classify"),  # a real worker's, 2026-12-14
            (f"{plan}\nPLAN_ESCALATION A or B?", "a handoff beside the plan is the coordinator's"),
            (f"  PLAN_READY\n{plan}", "a handoff beside the plan is the coordinator's"),
            (f"{plan}\n{plan}", "a second plan is a handoff beside the first"),
            ("PLAN_READY\n \nEND_PLAN_READY", "save-plan refuses a blank plan, by name"),
            ("PLAN_READY\nA.\nPLAN_READY\nB.\nEND_PLAN_READY", "save-plan refuses a plan opened twice, by name"),
        ]
        both = {True: 0, False: 0}
        for text, why in messages:
            with self.subTest(text=text, why=why):
                try:
                    extracted = bool(transcript.extract_plan(text))
                except transcript.Refused:
                    extracted = False
                relayed = wavedrive.classify(text).kind == "plan"
                self.assertEqual(relayed != extracted, bool(why))
                both[relayed] += 1
        self.assertGreater(min(both.values()), 5, both)
        # An indented envelope is named, and the request it quotes is never assigned.
        got = wavedrive.classify(f"  PLAN_READY\n{quoted}\n  END_PLAN_READY")
        self.assertEqual((got.kind, got.markerless), ("other", False))
        self.assertIn("a PLAN_READY envelope with an indented or padded marker line", got.why)

    @unittest.skipIf(shutil.which("bash") is None or shutil.which("jq") is None, "no bash or no jq: the jq reader is not run")
    def test_the_gemini_guard_and_classify_read_one_handoff_grammar(self) -> None:
        # #1760: farside.LOG_LAST_RESULT's gemini guard and classify read one handoff grammar. One
        # corpus of earlier steps goes to both: each token bare, as a word and as an identifier's
        # head; every character str.isspace accepts (but LF) and a few that it does not, before a
        # token; the fence and `>` forms (#1381). classify's own decisions are the oracle: the guard
        # keeps the whole response exactly when classify would not relay the plan after those steps,
        # and steps it trims change no other marker classify reads. agy.result reads the corpus too
        # (#1782): it protects the plan's tokens alone, so it agrees with the guard on an earlier
        # step that spells one (none here is fenced) and trims every other.
        tokens = handoff.HANDOFF_TOKENS
        spaces = [chr(c) for c in range(0x110000) if chr(c).isspace() and chr(c) != "\n"]
        earlier = [
            *(f"{token}{tail}\n" for token in tokens for tail in ("", " x", ":x", "\t", "{}", "\u00e9", "_TTL x", "S", "0", "a")),
            *(f"{lead}{token} x\n" for token in tokens for lead in ("x", "-", "*", "`", "> ", "   >", "    >")),
            "pending x\n", "Waiting.\n", "Waiting.\n\n", "\r\n", "PENDING_TTL is unchanged.\nPENDING\n",
            *(f"{space}PLAN_ESCALATION A or B?\n" for space in spaces),
            *(f"Waiting.\n{space}{space}NEEDS_DESIGN which lease?\n" for space in spaces),
            *(f"{space}{token}\n" for space in spaces for token in ("PLAN_READY", "END_PLAN_READY x")),
            *(f"{lead}{token}\n" for token in ("HANDBACK t1", "PLAN_READY") for lead in ("\u200b", "\ufeff", "\u180e", "\u2060", "\x00", "\x1b", "\u00ad")),
            "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n", "  END_EXECUTION_REQUEST\n",
        ]
        fenced = "PLAN_ESCALATION A or B?"
        for opening, closing in (
                ("```", "```"), ("~~~", "~~~"), ("````", "```"), ("```", "````"), ("   ```", "   ```"), ("    ```", "```"),
                ("```", "    ```"), ("```", "```x"), ("```", "``` \t\r"), ("```", "```\u00a0"), ("```", "~~~"), ("~~~", "```"),
                ("``` py", "```"), ("``` a`b", "```"), ("~~~ a`b", "~~~"), ("```\r", "```"), ("``` \u2028", "```"),
                ("~~", "~~"), ("> ```", "> ```"), ("\u00a0```", "```")):
            earlier += [f"{opening}\n{fenced}\n{closing}\n", f"Progress.\n{opening}\n{fenced}\n",
                        f"{opening}\nx\n{closing}\n", f"{opening}\nx\n{closing}\n{fenced}\n"]

        # The guard's choice reads the earlier steps alone, so one read per prefix serves every final.
        plan = "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n"
        others = (f'EXECUTION_RESULT {{"request_id":"r","run":"/r","exit":0,"observed_sha":"{A}"}}\n', f"Done.\nREVIEW_REQUEST 7 {A}\n")
        streams = [agy_stream(prefix + plan, steps=(agy_step(1, "DONE", prefix), agy_step(2, "DONE", plan))) for prefix in earlier]
        reads = last_results_jq(streams)
        kept = {True: 0, False: 0}
        for prefix, stream, read in zip(earlier, streams, reads, strict=True):
            with self.subTest(prefix=prefix):
                self.assertIn(read, (prefix + plan, plan))
                self.assertEqual(agy.result(stream), (read if "PLAN_READY" in prefix else plan, "c1", ""))
                whole = read == prefix + plan
                kept[whole] += 1
                relayed = wavedrive.classify(prefix + plan).kind == "plan"
                if "PLAN_READY" in [transcript.marker(line) for line in wavedrive.marker_lines(prefix) if line is not None]:
                    # The one exception, harmless: an earlier line that is exactly PLAN_READY opens
                    # the envelope there, so classify reads one plan around both steps, and the guard,
                    # which reads that line as a handoff, keeps the whole response classify read.
                    self.assertEqual((whole, relayed), (True, True))
                else:
                    self.assertEqual(whole, not relayed)
                if not whole:
                    for final in others:
                        self.assertEqual(wavedrive.classify(prefix + final), wavedrive.classify(final), final)
        # The corpus tries both outcomes, often: an oracle that one side satisfies by accident is no oracle.
        self.assertGreater(min(kept.values()), 100, kept)

    def test_a_token_is_a_whole_word_in_every_classify_read(self) -> None:
        # #1760: classify reads the handoff grammar the gemini guard reads, so an identifier that
        # starts with a token is progress text, beside a plan as it is to the guard (#1735), while a
        # token as a word is the coordinator's.
        plan = "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n"
        self.assertEqual(wavedrive.classify("PENDING_TTL is unchanged.\n" + plan).kind, "plan")
        self.assertEqual(wavedrive.classify(plan + "HANDBACKS are next.\n").kind, "plan")
        for word in ("PENDING TTL", "PENDING:", "\u00a0PLAN_ESCALATION A or B?"):
            with self.subTest(word=word):
                self.assertEqual(wavedrive.classify(word + "\n" + plan).kind, "other")
        self.assertTrue(wavedrive.classify("PENDING_TTL is unchanged.").markerless)
        # Every marker classify reads from a line is read the same way (the local review's P2).
        result = f'EXECUTION_RESULT {{"request_id":"r","run":"/r","exit":0,"observed_sha":"{A}"}}'
        self.assertEqual(wavedrive.classify(f"EXECUTION_RESULT_TTL is 5.\n{result}").kind, "result")
        self.assertEqual(wavedrive.classify(f"HANDBACKS come later.\nREVIEW_REQUEST 7 {A}").kind, "review")
        self.assertEqual(wavedrive.classify("HANDBACKS come later.\nMerged.").kind, "other")
        self.assertEqual(wavedrive.classify("HANDBACK: t1\nMerged /pull/17.").kind, "handback")
        self.assertEqual(wavedrive.classify(f"EXECUTION_RESULT{{}}\n{result}").kind, "other", "a cut result is still never dropped")

    @unittest.skipIf(shutil.which("bash") is None or shutil.which("jq") is None, "no bash or no jq")
    def test_gemini_step_selection_keeps_a_coordinator_handoff_beside_a_plan(self) -> None:
        # #1735: agy concatenates a turn's steps; a coordinator handoff in an earlier step is never cut
        # away before classify reads the turn, in either step order, and a plan whose earlier step
        # only quotes a handoff is still a plan.
        plan = "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n"
        for name, earlier, final, kind in (
                ("escalation, then the plan", "PLAN_ESCALATION A or B? I recommend A.\n", plan, "other"),
                ("the plan, then the escalation", plan, "PLAN_ESCALATION A or B? I recommend A.\n", "other"),
                ("a design need, then the plan", "  NEEDS_DESIGN which lease?\n", plan, "other"),
                ("chatter quoting a handoff, then the plan", "Waiting.\n> PLAN_ESCALATION was not needed.\n"
                                                             "```\nPLAN_ESCALATION example\n```\n", plan, "plan")):
            with self.subTest(name):
                stream = agy_stream(earlier + final, steps=(agy_step(1, "DONE", earlier), agy_step(2, "DONE", final)))
                read = last_result_jq(stream)
                self.assertEqual(read, final if kind == "plan" else earlier + final)
                self.assertEqual(wavedrive.classify(read).kind, kind, read)
        # A token is a whole word: an identifier that starts with one is progress text, and the
        # hand-back's step is still read alone, its HANDBACK first.
        earlier, final = "PENDING_TTL is unchanged.\n", "HANDBACK t89\nMerged /pull/17.\n"
        read = last_result_jq(agy_stream(earlier + final, steps=(agy_step(1, "DONE", earlier), agy_step(2, "DONE", final))))
        self.assertEqual((read, wavedrive.classify(read).kind), (final, "handback"))

    @unittest.skipIf(shutil.which("bash") is None or shutil.which("jq") is None, "no bash or no jq")
    def test_the_gemini_guard_skips_every_leading_space_classify_strips(self) -> None:
        # #1754's local review: classify strips with str.strip, so a handoff indented by any character
        # it removes (a no-break space, U+2028 ...) is classify's, and the guard must keep it too, or
        # the driver would relay a plan beside a dropped escalation. Every such character but LF, the
        # line break, is tried, drawn from str.isspace rather than from a list.
        plan = "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n"
        spaces = [chr(c) for c in range(0x110000) if chr(c).isspace() and chr(c) != "\n"]
        self.assertIn(" ", spaces)
        for space in spaces:
            with self.subTest(space=hex(ord(space))):
                earlier = f"{space}PLAN_ESCALATION A or B?\n"
                read = last_result_jq(agy_stream(earlier + plan, steps=(agy_step(1, "DONE", earlier), agy_step(2, "DONE", plan))))
                self.assertEqual((read, wavedrive.classify(read).kind), (earlier + plan, "other"))

    def test_only_live_cli_rows_past_pending_are_served(self) -> None:
        doc = {"tasks": [row("t1"), row("t2", state="pending"), row("t3", state="merged #7 at abc"), row("t4", transport="subagent"),
                         row("t5", state="reviewing round 2"), row("t6", worker=""), row("t7", state="spawned"), "x", {"task": "t8"},
                         row("t9", kind="claude")]}
        self.assertEqual([w.task for w in wavedrive.workers_of(doc)], ["t1", "t5", "t9"])
        self.assertEqual(wavedrive.workers_of(doc)[0], wavedrive.Worker("t1", "w1-1", "far", row("t1")["fields"]))
        self.assertEqual(wavedrive.workers_of(doc)[2].count, "results", "a Claude worker's turns are its results")


class DriveCase(WaveDirCase):
    """One scripted world for the driver: a board, a worker's status and final message, each verb's answer."""

    def setUp(self) -> None:
        super().setUp()
        self.rows: list[dict[str, Any]] = [row("t42")]
        self.state, self.resumes, self.session = "EXITED(0)", 0, "0199-a"
        self.message = ""
        self.rc: dict[str, int] = {}
        self.out: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.clock: float = 1000.0
        self.attach_waits: list[float | None] = []
        self.review_gated = False
        self.runs = os.path.join(self.wavedir, "logs", "drive-runs", "run-1")
        self.results: int | str | None = None  # a Claude worker's results= (None: a Codex worker's status line)
        self.unread = 0
        self.statuses: list[str] = []  # status lines answered first, one a read, before the scripted one
        self.status_reads = 0
        # execution assign's --status file (assign.py, THE STATUS): these fields over one derived from its
        # rc and stdout; None writes no file.
        self.assign_status: dict[str, Any] | None = {}
        # wave launch's --status file (wavelaunch.py, THE STATUS): written when set (None writes no file).
        self.launch_status: dict[str, Any] | None = None
        self.after_launch: list[dict[str, Any]] | None = None  # the board's rows once a wave launch exits 0

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        tool, args = os.path.basename(argv[0]), list(argv[1:])
        gated = args[:1] == ["--lease-status"]
        if gated:
            args = args[1:]
        if tool == "git":
            return self.rc.get(f"git {args[2]}", 0), self.out.get(f"git {args[2]}", B + "\n" if args[2] == "rev-parse" else ""), ""
        tooled = tool in ("bg-run.sh", "peer-plan.sh")
        key = f"{tool} {args[0]}" if tooled else " ".join(
            args[:3] if args[:2] == ["execution", "conclude"] else args[:2] if args[0] in ("execution", "board", "wave") else args[:1])
        if key == "attach":
            self.attach_waits.append(timeout)
            return self.rc.get(key, 0), self.out.get(key, "DONE far/w1-42 exit=0 turn.completed | x\n"), ""
        if key != "status":
            self.calls.append([tool, *args] if tooled else args)
        if key == "wave launch" and self.rc.get(key, 0) == 0 and self.after_launch is not None:
            self.rows = self.after_launch
        rc = self.rc.get(key, 0)
        if rc == 6 and not gated and key != "execution assign":
            rc = 1  # A lease gate reserves exit 6 only when its caller requested it.
        if key == "status":
            self.status_reads += 1
            if self.statuses:
                return rc, self.statuses.pop(0), ""
            return rc, self.out.get(key, self.status_line()), ""
        if key == "log":
            return rc, self.message if rc == 0 else "NO RESULT far/w1-42: latest turn ended turn.failed\n", ""
        if key == "bg-run.sh spawn":
            self.review_gated = "--lease-status" in args
            return rc, self.runs + "\n", ""
        if key == "bg-run.sh wait":
            return rc, self.out.get(key, "rc=0\n"), ""
        if key == "execution assign" and "--status" in args and self.assign_status is not None:
            printed = bool(self.out.get(key, "").strip())
            unstick = "landed" if printed and rc in (0, 1, 5) else "failed" if printed else "nothing-assigned"
            with open(args[args.index("--status") + 1], "w", encoding="utf-8") as f:
                json.dump({"exit": rc, "unstick": unstick, "tally": [], "lease_lost": ""} | self.assign_status, f)
        if key == "wave launch" and "--status" in args and self.launch_status is not None:
            task = args[3]
            lid = args[args.index("--launch-id") + 1] if "--launch-id" in args else ""
            base = {"exit": rc, "wave": "wv", "task": task, "host": "far", "launch_id": lid, "outcome": "started"}
            with open(args[args.index("--status") + 1], "w", encoding="utf-8") as f:
                json.dump(base | self.launch_status, f)
        return rc, self.out.get(key, ""), self.out.get(key + " stderr", "")

    def status_line(self, state: str = "", results: int | str | None = None) -> str:
        """status's line as farside.STATUS prints it: a Claude worker's with its stream fields and results=."""
        state, results = state or self.state, self.results if results is None else results
        if results is None:
            return f"{state} far/w1-42 kind=codex session={self.session} stream: 9 events, 3s quiet, last=x | head=abc | resumes={self.resumes} stderr=0B\n"
        return (f"{state} far/w1-42 kind=claude session={self.session} stream: 9 events, 3s quiet, last=result | turn=ended"
                f" background_tasks=0 unread={self.unread} | head=abc dirty=0 branch=b | resumes={self.resumes} results={results} stderr=0B\n")

    @contextlib.contextmanager
    def world(self) -> Generator[None]:
        with (mock.patch.object(wavedrive, "execute", side_effect=self.execute),
              mock.patch.object(wavedrive, "board_document", side_effect=lambda _cfg, _wave: {"tasks": self.rows}),  # pyright: ignore[reportUnknownLambdaType]
              mock.patch.object(wavedrive, "listing", side_effect=self.listing),
              mock.patch.object(wavedrive, "now", side_effect=lambda: self.clock)):
            yield

    def listing(self, _cfg: Any, _waiter: Any, _options: Any, *, timeout: float | None = None) -> Done:
        """The round's registry read: nothing outstanding unless a case says otherwise."""
        return Done(0, "[]")

    def once(self) -> tuple[int, str]:
        self.calls.clear()
        rc, out, _ = captured(wavedrive.cmd_drive, self.cfg, [self.path, "--once"])
        return rc, out

    def ledger(self) -> list[tuple[int, str, str]]:
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            return [(e["turn"], e["kind"], e["status"]) for e in map(json.loads, f)]

    def attention(self) -> list[str]:
        try:
            with open(os.path.join(self.wavedir, "logs", "attention.jsonl")) as f:
                found: list[str] = []
                for line in f:
                    try:
                        found.append(json.loads(line)["why"])
                    except (ValueError, KeyError):
                        pass  # a torn line, as every reader skips it
                return found
        except FileNotFoundError:
            return []


class Drive(DriveCase):
    """wave drive: each returned turn answered once, by its marker, and everything else handed up."""

    def test_t1357_a_quoted_request_is_not_forwarded_with_the_real_request(self) -> None:
        self.message = ("EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
                        "\n```json\nEXECUTION_REQUEST\n{\"example\":true}\nEND_EXECUTION_REQUEST\n```\n")
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with self.world():
            self.assertIn("request answered", self.once()[1])
        call = next(c for c in self.calls if c[:2] == ["execution", "assign"])
        with open(call[3], encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST")
        with open(os.path.join(self.wavedir, "msgs", "t42.w1-42.0199-a.0.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), self.message)

    def test_t1357_assign_preserves_invalid_payload_and_names_its_recovery_input(self) -> None:
        from ludics.fleetworker.assign import read_blocks

        self.message = ("EXECUTION_REQUEST\n{}\n> invalid JSON\nEND_EXECUTION_REQUEST\n"
                        "\n```json\nEXECUTION_REQUEST\n{\"example\":true}\nEND_EXECUTION_REQUEST\n```\n")
        self.rc["execution assign"] = 2
        with self.world():
            _, out = self.once()
        call = next(c for c in self.calls if c[:2] == ["execution", "assign"])
        with open(call[3], encoding="utf-8") as f:
            staged = f.read()
        self.assertEqual(read_blocks(staged), "block 1 is not one JSON object")
        self.assertNotIn("example", staged)
        self.assertIn(f"({call[3]})", out)

    def test_t1357_a_gemini_markerless_final_gets_one_reprompt_across_restarts(self) -> None:
        self.rows = [row("t42", kind="gemini")]
        self.message = "Implementation and tests are complete."
        with self.world():
            self.assertIn("reprompt answered", self.once()[1])
            sent = next(c for c in self.calls if c[0] == "unstick")
            with open(sent[-1], encoding="utf-8") as f:
                prompt = f.read()
            self.assertIn("resend the same final message with its handoff marker on the first line", prompt)
            self.assertIn("If your final is a question for the coordinator, resend the question as written.", prompt)
            for marker in ("WINDOWS_WITNESS_REQUEST", "EXECUTION_REQUEST", "EXECUTION_RESULT", "REVIEW_REQUEST", "CONFIRM_REQUEST", "HANDBACK"):
                self.assertIn(marker, prompt)
            self.assertEqual(self.ledger(), [(0, "reprompt", "reprompting"), (0, "reprompt", "answered")])
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.resumes += 1
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: no marker this driver answers", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])
            self.assertEqual(len(self.attention()), 1)
            self.assertEqual((self.once()[1], self.calls), ("", []))

    def test_an_attention_line_names_the_workers_session_when_it_has_one(self) -> None:
        """ludics#1452: the line carries what `wave deliver --session` takes, beside the task and turn."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        out = captured(lambda: driver.tell(wavedrive.Worker("t42", "w1-42", "far", {}, session="0199-b"), 1, "why", "/m/f.md"))[1]
        self.assertEqual(out, "DRIVE ATTENTION t42 turn 1 session=0199-b: why (/m/f.md)\n")
        out = captured(lambda: driver.tell(wavedrive.Worker("t42", "w1-42", "far", {}, session="0199-b"), wavedrive.DELIVER, "why"))[1]
        self.assertEqual(out, "DRIVE ATTENTION t42 deliver session=0199-b: why\n")
        out = captured(lambda: driver.tell(wavedrive.Worker("t50", "", "", {}), wavedrive.LAUNCH, "t50 is due"))[1]
        self.assertEqual(out, "DRIVE ATTENTION t50 launch: t50 is due\n", "a worker with no session prints none")

    def test_t1357_an_interrupted_reprompt_is_never_sent_again(self) -> None:
        self.rows = [row("t42", kind="gemini")]
        self.message = "The checks are green."
        self.rc["unstick"] = 6
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 1)
            self.assertIn("coordinator lease lost (unstick exit 6)", out)
            self.assertEqual(self.ledger(), [(0, "reprompt", "reprompting")])
            self.rc["unstick"] = 0
            self.assertIn("the re-prompt may have been sent before the driver stopped", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])

    def test_t1357_a_gemini_plan_escalation_goes_straight_to_attention(self) -> None:
        self.rows = [row("t42", kind="gemini")]
        self.message = "PLAN_ESCALATION\nWhich approach should I take?\nA or B."
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])

    def test_a_returned_turn_is_answered_in_the_tick_with_no_gate_verdict(self) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
        with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
            json.dump({"capacity": {"far": 2}, "tasks": [
                {"task": "t50", "profile": "sol", "host": "far"}]}, f)
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with (mock.patch.object(gate, "base_read", return_value=gate.Read(1, pending=True)),
              mock.patch.object(gate, "anchor_gate", return_value=0)):
            self.rc["gate"] = gate.cmd_gate(self.cfg, ["--target-repo", "o/staging", "--no-wait"])
        self.out["gate stderr"] = "BASE REFUSED: NO VERDICT YET\n"
        for directory in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, directory), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            first = captured(lambda: driver.round())[1]
            self.assertEqual(self.ledger(), [(0, "request", "answered")], "answered in the first pending tick")
            self.assertNotIn("DRIVE ATTENTION", first)
            self.assertEqual((driver.gate_next, driver.gate_refusal), (0, ""))
            self.clock += 1
            self.out["gate stderr"] = "BASE REFUSED: NO VERDICT for another tip\n"
            second = captured(lambda: driver.round())[1]
            self.assertNotIn("DRIVE ATTENTION", second)
            self.assertEqual((driver.gate_next, driver.gate_refusal), (0, ""))
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 2, "pending is read next tick, not after RETRY")
        self.assertEqual(self.attention(), [])
        self.assertEqual(self.ledger(), [(0, "request", "answered")])
        gate_call = next(c for c in self.calls if c[0] == "gate")
        self.assertIn("--no-wait", gate_call, "the tick must never enter the base polling wait")
        self.assertFalse(any(c[:2] == ["wave", "prep"] for c in self.calls))

    def test_an_assign_call_with_no_fake_never_reaches_the_real_step_or_unstick(self) -> None:
        check_real_steps_refused(self)

    def test_a_long_windows_request_is_attention_on_the_first_tick_naming_the_workers(self) -> None:
        """ludics#1715's first case: assign's own answer, through the driver."""
        self.message = "EXECUTION_REQUEST\n" + json.dumps({
            "request_id": "wv-t42-m-1", "execution_host": "far", "kind": "measurement", "requested_revision": A,
            "purpose": "the table", "command": "bench", "deadline": 18000}) + "\nEND_EXECUTION_REQUEST\n"
        asked, base = os.path.join(self.dir, "asked.txt"), os.path.join(self.dir, "base.json")
        with open(asked, "w") as f:
            f.write(self.message)
        with open(base, "w") as f:
            json.dump({"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far", "repository": "o/staging"}, f)
        standing = [{"request_id": f"wv-{w}-iterate", "state": "launching", "request": {
            "wave": "wv", "worker": w, "transport": "cli", "execution_host": "far", "standing": True}} for w in ("w1-42", "w1-7", "w1-8")]
        step, sent = mock.Mock(return_value=assign.StepResult(0, "{}")), mock.Mock(return_value=Done(0, ""))
        with mock.patch.object(execution, "listing", return_value=Done(0, json.dumps(standing))):
            rc, out, err = captured(lambda: assign.cmd_assign(self.cfg, [
                base, asked, "--wave", self.path, "--message", os.path.join(self.dir, "m.md"), "--unstick", "far", "w1-42"],
                call=step, resend=sent, reach=mock.Mock(return_value=("up", ""))))
        step.assert_not_called()
        self.assertEqual((rc, out), (5, ""), err)
        self.rc["execution assign"], self.out["execution assign stderr"] = rc, err
        with self.world():
            self.once()
            [said] = self.attention()
            self.assertIn("wv-t42-m-1: its measurement window on far, deadline 18000s", said)
            self.assertIn("w1-7 of wv (wv-w1-7-iterate), w1-8 of wv (wv-w1-8-iterate)", said)
            self.assertEqual(self.ledger(), [(0, "request", "attention")], "no retry is spent on it")
            [call] = [c for c in self.calls if c[:2] == ["execution", "assign"]]
            self.assertNotIn("--allow-suspend", call)

    def test_windows_witness_goes_to_coordinator_on_first_tick_without_assignment(self) -> None:
        self.message = 'WINDOWS_WITNESS_REQUEST\n{"request_id":"win-1"}\nEND_WINDOWS_WITNESS_REQUEST\n'
        self.rc["execution assign"] = 1
        with self.world():
            self.assertIn("Windows witness needs the coordinator; no execution assign attempted", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])
            self.assertEqual(self.ledger(), [(0, "windows", "attention")])
            self.clock += wavedrive.RETRY * 7
            self.assertEqual((self.once()[1], self.calls), ("", []))
        with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.md") as f:
            self.assertEqual(f.read(), self.message)
        self.assertEqual(len(self.attention()), 1)
        for other in ("EXECUTION_REQUEST", "EXECUTION_RESULT {}", f"REVIEW_REQUEST 7 {A}", "HANDBACK"):
            message = other + "\n" + self.message if other == "HANDBACK" else self.message + other
            self.assertEqual(wavedrive.classify(message).kind, "other", other)

    def test_a_request_is_assigned_and_resumed_in_one_call_and_never_twice(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            msg = f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.md"
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"],
                                          ["execution", "assign", f"{self.wavedir}/reserve/t42-base.json", msg, "--wave", self.path, "--message",
                                           f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md", "--unstick", "far", "w1-42",
                                           "--status", f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assign-status.json"]])
            with open(msg) as f:
                self.assertEqual(f.read(), self.message)
            self.assertIn("DRIVE t42 turn 0: request answered: assigned and resumed", out)
            self.assertEqual((self.once()[0], self.calls), (0, []), "a final turn is not read again")
            self.state = "RUNNING"
            self.resumes = 1
            self.assertEqual((self.once()[0], self.calls), (0, []), "a running worker is left alone")
            self.state = "EXITED(0)"
            self.assertEqual((self.once()[0], [c[0] for c in self.calls]), (0, ["log", "execution"]), "the next turn is a new turn")
        self.assertEqual(self.ledger(), [(0, "request", "answered"), (1, "request", "answered")])

    def test_a_worker_launched_in_a_tasks_place_does_not_inherit_its_predecessors_turns(self) -> None:
        self.message = "NEEDS_DESIGN x\n"
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.session = "0199-b"  # launch --replace: the same name, a new session, counting from 0 again
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1], "the replacement's turn 0 is its own")
            self.rows = [row("t42", worker="w1-42b")]  # a finisher under another name, its session reused by chance
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
            # A confirm the predecessor was answered at turn 0 is another turn than the replacement's turn 0: a new round.
            self.rows, self.session, self.message = [row("t42")], "0199-c", f"CONFIRM_REQUEST 7 {A}\n"
            self.once()
            self.assertNotIn("--again", self.calls[1])
            self.review_log("findings", "confirm")
            self.assertIn("confirm answered", self.once()[1])
            self.session = "0199-d"
            self.once()
            self.assertEqual(self.calls[1][-1], "--again", "the replacement's request at the same head and count is a new round")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            self.assertEqual([(e["worker"], e["session"], e["turn"]) for e in map(json.loads, f)][:3],
                             [("w1-42", "0199-a", 0), ("w1-42", "0199-b", 0), ("w1-42b", "0199-b", 0)])

    def test_an_assignment_that_mixes_an_earlier_dispatch_with_a_new_one_is_handed_up(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED b\n"
        self.out["execution assign stderr"] = ("ASSIGN ALREADY a: the registry holds it launching; an earlier call dispatched it\n"
                                               "ASSIGN ASSIGNED b correctness far abc\n")
        with self.world():
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the worker was resumed with part of its assignments", out)
            self.assertIn("an earlier call had dispatched a and its message is not in this one", out)
        self.assertEqual(self.ledger(), [(0, "request", "attention")])

    def test_a_workers_own_words_are_never_a_lease_refusal(self) -> None:
        refusal = "EXECUTION REFUSED fleet: coordinator lease held by session-other -- not you (adopted since your gate?)"
        self.message = f"NEEDS_DESIGN my unstick printed:\n{refusal}\n"
        self.out["attach"] = f"DONE far/w1-42 exit=0 turn.completed | {refusal}\n"
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: no marker this driver answers", out)
            # Quoted words remain diagnostic even on a failed call.
            self.resumes, self.message = 1, f"REVIEW_REQUEST 7 {A}\n"
            self.out = {"execution assign": f"quoted: {refusal}\n"}
            self.assertEqual(self.once()[0], 0)
            # assign's stdout is the assignment message, built from the worker's request: its words too.
            self.resumes, self.message = 2, "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
            self.rc["execution assign"], self.out["execution assign"] = 1, f"EXECUTION_ASSIGNED x\ncommand: echo '{refusal}'\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("refused some of the turn's blocks", out)

    def test_assigns_lost_lease_is_its_status_and_never_its_words(self) -> None:
        """ludics#1234: assign's stderr relays its steps' lines, so the driver stops on its LEASE_LOST_STATUS
        alone: a failure whose diagnostic carries the refusal's words is a refusal, and a reworded refusal
        under that status still stops it."""
        refusal = "EXECUTION REFUSED fleet: coordinator lease held by session-other -- not you (adopted since your gate?)"
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        with self.world():
            for turn, rc in enumerate((1, 4, 5)):
                self.resumes, self.rc["execution assign"] = turn, rc
                self.out = {"execution assign stderr": f"step said: {refusal}\n{refusal}\nASSIGN REFUSED a: the run exited 1 (above)\n"}
                got, out = self.once()
                with self.subTest(rc=rc):
                    self.assertEqual(got, 0, out)
                    self.assertNotIn("DRIVE STOPPED", out)
                    self.assertIn("request retry: execution assign refused a block" if rc == 1 else f"DRIVE ATTENTION t42 turn {turn} session={self.session}:", out)
            self.resumes, self.rc["execution assign"] = 3, wavedrive.LEASE_LOST_STATUS
            self.out = {"execution assign stderr": "the anchor says this coordinator no longer leads the fleet\n"}
            self.assign_status = {"lease_lost": "the run of a"}
            got, out = self.once()
            self.assertEqual(got, 1, out)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost (execution assign exit 6: the lease refused the run of a)", out)
            # No readable status: the exit alone still stops it.
            self.assign_status = None
            got, out = self.once()
            self.assertEqual(got, 1, out)
            self.assertIn("(execution assign exit 6: the lease refused one of its calls)", out)

    def test_the_coordinator_is_told_before_a_turn_is_made_final(self) -> None:
        self.message = "NEEDS_DESIGN x\n"
        real = wavedrive.append_line
        died: list[str] = []

        def dying(path: str, record: dict[str, Any]) -> None:
            if path.endswith("drive.jsonl") and not died:
                died.append(path)
                raise KeyboardInterrupt  # the driver is killed between the notification and the ledger line
            real(path, record)

        with self.world(), mock.patch.object(wavedrive, "append_line", side_effect=dying):
            with self.assertRaises(KeyboardInterrupt):
                self.once()
            self.assertEqual(len(self.attention()), 1, "the notification is written first")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1], "the restart reads the turn again and tells again")
            self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual((len(self.attention()), self.ledger()), (2, [(0, "turn", "attention")]))

    def test_a_ledger_line_cut_short_never_swallows_the_record_after_it(self) -> None:
        self.message = "NEEDS_DESIGN x\n"
        os.makedirs(os.path.join(self.wavedir, "logs"))
        for name in ("drive.jsonl", "attention.jsonl"):
            with open(os.path.join(self.wavedir, "logs", name), "w") as f:
                f.write('{"task": "t1", "turn": 0, "status": "answered"}\n{"task": "t42", "tu')  # killed mid-line
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []), "the record written after the torn line is read back")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            lines = f.read().split("\n")
        self.assertEqual((lines[1], json.loads(lines[2])["status"], lines[3]), ('{"task": "t42", "tu', "attention", ""))
        self.assertEqual(self.attention(), ["no marker this driver answers; the last line starts 'NEEDS_DESIGN'"])

    def test_a_replacement_is_never_resumed_with_its_predecessors_saved_assignment(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        os.makedirs(os.path.join(self.wavedir, "msgs"))
        with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md", "w") as f:
            f.write("EXECUTION_ASSIGNED old-request\n")
        self.session = "0199-b"  # the task's worker was replaced; its turn 0 asks for something else
        with self.world():
            out = self.once()[1]  # assign: exit 0, nothing printed (dispatched earlier, no message saved for THIS turn)
            self.assertNotIn("unstick", [c[0] for c in self.calls])
            self.assertIn("no assignment message was saved", out)

    def test_only_a_turn_that_completed_is_read_and_never_the_turn_before_it(self) -> None:
        """log --last-result skips a turn that never completed and prints the one before: a resumed
        worker that died at startup must not be answered with its previous handoff again."""
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.rc["attach"], self.out["attach"] = 1, "FAILED far/w1-42 exit=137 no terminal event in the stream killed\n"
            out = self.once()[1]
            self.assertEqual(self.calls, [], "neither the message is read nor anything answered")
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the turn did not complete: FAILED far/w1-42 exit=137 no terminal event", out)
            self.assertEqual(self.attach_waits, [wavedrive.ATTACH_WAIT], "attach is bounded: a worker running again is next tick's")
            self.resumes = 1
            for rc in (4, 124):
                self.rc["attach"] = rc
                self.assertEqual((self.once()[1], self.calls), ("", []), rc)
            self.rc["attach"], self.out["attach"] = 3, "VANISHED far/w1-42: no exit record\n"
            self.assertIn("the turn did not complete: VANISHED far/w1-42", self.once()[1])
            self.resumes, self.rc, self.out = 2, {}, {}
            self.assertEqual([c[0] for c in (self.once(), self.calls)[1]], ["log", "bg-run.sh"], "a DONE turn is read and answered")
        self.assertEqual([e[:2] for e in self.ledger()], [(0, "turn"), (1, "turn"), (2, "review")])

    def test_an_assignment_dispatched_earlier_and_never_resumed_is_resumed_with_its_saved_message(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        saved = f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md"
        with self.world():
            # assign exits 0 and prints nothing: every block ALREADY, its unstick skipped.
            out = self.once()[1]
            self.assertIn("every block was dispatched by an earlier call, the worker was not resumed, and no assignment message was saved", out)
            self.resumes = 1
            os.makedirs(os.path.dirname(saved), exist_ok=True)
            with open(saved.replace(".0.assigned", ".1.assigned"), "w") as f:
                f.write("EXECUTION_ASSIGNED x\n")
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", saved.replace(".0.assigned", ".1.assigned")])
            self.assertIn("request answered: dispatched by an earlier call; resumed with its saved message", out)

    def test_a_resume_that_was_not_counted_says_so_in_its_answered_note(self) -> None:
        """ludics#1214: the unstick a driver's answer goes through counts the turn itself, on stderr, which the
        driver keeps out of the ledger on success; a tally's NOTE or WARNING line rides into the note instead."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        # The tally lines are the unstick's own, which assign's status carries (ludics#1234); its stderr is not read for them.
        self.out["execution assign stderr"] = ("ASSIGN ASSIGNED x\nBOARD TALLY w: \"t42\" routine_answers=1\n"
                                               "BOARD TALLY WARNING far/w1-42: not counted (board exit 1)\n")
        self.assign_status = {"tally": ["BOARD TALLY WARNING far/w1-42: not counted (board exit 1)"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed with", out)
            self.assertIn("; BOARD TALLY WARNING far/w1-42: not counted (board exit 1)", out)
            self.assertNotIn("routine_answers=1", out, "a counted turn adds nothing to the note")
            self.resumes = 1
            self.out["execution assign"] = ""
            self.out["execution assign stderr"] = "ASSIGN ALREADY x\n"
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.assigned.md", "w") as f:
                f.write("EXECUTION_ASSIGNED x\n")
            self.out["unstick stderr"] = "BOARD TALLY NOTE: no row of worker \"w1-42\" on \"far\" that is not done\n"
            out = self.once()[1]
            self.assertIn("resumed with its saved message", out)
            self.assertIn('; BOARD TALLY NOTE: no row of worker "w1-42" on "far" that is not done', out)
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            notes = [e["note"] for e in map(json.loads, f)]
        self.assertTrue(notes[0].endswith("; BOARD TALLY WARNING far/w1-42: not counted (board exit 1)"), notes[0])

    def test_a_partly_assigned_turn_says_a_lost_count_in_its_attention_and_an_unresumed_one_says_none(self) -> None:
        """ludics#1214's follow-up (wave-20261118-ludics p2): assign's unstick resumed the worker on the mixed-ALREADY,
        partial-refusal and exit-4-with-a-message paths too, so their attention lines carry its tally lines; a path
        that printed no message reached no unstick of assign's and carries none, whatever its stderr holds."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        warning = "BOARD TALLY WARNING far/w1-42: the unstick reached the worker, and its turn was not counted (board exit 1)"
        resumed = [("mixed ALREADY", 0, "ASSIGN ALREADY a: an earlier call dispatched it\nASSIGN ASSIGNED b correctness far abc\n",
                    "the worker was resumed with part of its assignments"),
                   ("partly refused", 1, "ASSIGN REFUSED a: the run exited 1 (above); nothing assigned\n",
                    "execution assign refused some of the turn's blocks and resumed the worker with the rest"),
                   ("partly needing action", 5, "ASSIGN REFUSED a: the run exited 5 (above); nothing assigned\n",
                    "execution assign refused some of the turn's blocks and resumed the worker with the rest"),
                   ("an UNKNOWN beside an assignment", 4, "ASSIGN UNKNOWN a: dispatched, but no resolved_revision\n",
                    "execution assign exit 4: read its lines before anything else; its unstick landed: the worker was resumed with")]
        with self.world():
            for turn, (what, rc, lines, why) in enumerate(resumed):
                self.resumes, self.rc["execution assign"] = turn, rc
                self.out["execution assign"] = "EXECUTION_ASSIGNED b\ncommand: true\n"
                self.out["execution assign stderr"] = f"{lines}BOARD TALLY NOTE: no row of worker \"w1-42\"\n{warning}\n"
                self.assign_status = {"unstick": "landed", "tally": ['BOARD TALLY NOTE: no row of worker "w1-42"', warning]}
                out = self.once()[1]
                with self.subTest(what):  # each path on its own, so the base fails every one, not only the first
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: {why}", out)
                    self.assertIn(f'; BOARD TALLY NOTE: no row of worker "w1-42"; {warning}', out)
                    self.assertTrue(self.attention()[-1].endswith(f"; {warning}"), self.attention()[-1])
            # No message printed: assign's unstick never ran, so a stray tally line on its stderr is not this turn's.
            self.out["execution assign"] = ""
            self.assign_status = {}
            for turn, (what, rc) in enumerate([("exit 5 with no message", 5), ("exit 4 with no message", 4),
                                                ("every block ALREADY, no saved message", 0)], start=len(resumed)):
                self.resumes, self.rc["execution assign"] = turn, rc
                self.out["execution assign stderr"] = f"ASSIGN REFUSED a: nothing assigned\n{warning}\n"
                out = self.once()[1]
                with self.subTest(what):
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}:", out)
                    self.assertNotIn("BOARD TALLY", out)
        self.assertEqual(self.ledger(), [(t, "request", "attention") for t in range(len(resumed) + 3)])
        self.assertEqual(sum("BOARD TALLY" in why for why in self.attention()), len(resumed))

    def test_a_steps_echoed_tally_line_adds_no_warning_and_a_missing_status_says_its_count_is_unread(self) -> None:
        """ludics#1234: the tally lines are the status's, the unstick's own; a step's echoed BOARD TALLY WARNING on assign's
        stderr is not one, and an answer whose status cannot be read says so rather than nothing."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        self.out["execution assign stderr"] = ("ASSIGN ASSIGNED x\n"
                                               "BOARD TALLY WARNING far/w1-42: echoed by the step's own test output\n")
        with self.world():
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed with", out)
            self.assertNotIn("BOARD TALLY", out)
            self.resumes, self.rc["execution assign"] = 1, 1
            out = self.once()[1]
            self.assertIn("resumed the worker with the rest", out)
            self.assertNotIn("BOARD TALLY", out)
            # A status of another call (its exit is not this one's) is no status, nor is a malformed one.
            for turn, bad in enumerate(({"exit": 0}, {"unstick": "resumed"}, {"tally": ["two\nlines"]}, {"extra": 1}), start=2):
                self.resumes, self.rc["execution assign"], self.assign_status = turn, 1, bad
                out = self.once()[1]
                with self.subTest(bad=bad):
                    self.assertIn("; no readable assign status (", out)
                    self.assertNotIn("BOARD TALLY", out)
        self.assertEqual(sum("BOARD TALLY" in why for why in self.attention()), 0)

    def test_exit_4_says_resumed_exactly_when_assigns_unstick_landed(self) -> None:
        """ludics#1234 (wave-20261118-ludics p2's second finding): an exit 4 beside a message is an UNKNOWN beside a landed
        unstick, ASSIGN UNSTICK FAILED or a message that could not be written; only the first resumed the worker."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 4
        self.out["execution assign"] = "EXECUTION_ASSIGNED b\ncommand: true\n"
        cases: list[tuple[str, dict[str, Any] | None]] = [
            ("landed", {"unstick": "landed"}), ("failed", {"unstick": "failed"}),
            ("message-unwritten", {"unstick": "message-unwritten"}), ("unreadable", None),
            ("nothing-assigned", {"unstick": "nothing-assigned"}),
            # No message printed and no readable status: assign never reached its unstick, so there is nothing to resend.
            ("nothing-assigned", None)]
        with self.world():
            for turn, (outcome, status) in enumerate(cases):
                self.resumes, self.assign_status = turn, status
                if outcome == "nothing-assigned":
                    self.out["execution assign"] = ""
                out = self.once()[1]
                with self.subTest(outcome):
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: execution assign exit 4: read its lines before anything else", out)
                    self.assertEqual("resumed" in out, outcome == "landed", out)
                    if outcome in ("failed", "unreadable"):  # it may have reached the worker: reconcile, never resend blind
                        self.assertIn(f"no unstick of assign's is known to have landed ({outcome}): reconcile the worker's state", out)
                    elif outcome != "landed":
                        self.assertIn(f"no unstick of assign's ran ({outcome}): the worker was not sent its assignments", out)
        self.assertEqual(self.ledger(), [(t, "request", "attention") for t in range(len(cases))])

    def test_a_refused_assignment_is_tried_again_then_handed_up_and_exit_4_at_once(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 1
        self.out["execution assign stderr"] = "box owned by measurement-1 (correctness slots taken)\n"
        with self.world():
            self.assertIn("request retry: execution assign refused a block (try 1 of 6)", self.once()[1])
            self.assertEqual(self.once()[1], "", "not before its retry time")
            self.assertEqual(self.calls, [])
            for attempt in range(2, 6):
                self.clock += wavedrive.RETRY
                self.assertIn(f"(try {attempt} of 6)", self.once()[1])
            self.clock += wavedrive.RETRY
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: execution assign exit 1 after 6 tries", out)
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.resumes, self.rc["execution assign"] = 1, 4
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: execution assign exit 4: read its lines before anything else", self.once()[1])
            # Some blocks assigned (assign prints its message) and some refused: the worker is resumed, so the turn is over.
            self.resumes, self.rc["execution assign"], self.out["execution assign"] = 2, 1, "EXECUTION_ASSIGNED x\n"
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: execution assign refused some of the turn's blocks and resumed the worker with the rest", out)
            self.assertEqual((self.once()[1], self.calls), ("", []), "a partly assigned turn is final: its worker runs a new one")
        self.assertEqual(len(self.attention()), 3)

    def test_assignment_action_required_goes_to_attention_on_first_try(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 5
        cure = "Check repository access, push the branch, or name the full SHA of a commit already visible to GitHub"
        missing = f"head-of:claude/gone: GitHub has no branch claude/gone; nothing recorded. {cure}"
        details = f"as-gone: {missing}; as-other: invalid transport; use cli"
        self.out["execution assign stderr"] = (
            f"EXECUTION REFUSED: {missing}\n"
            "ASSIGN REFUSED as-gone: the run exited 5 (above); nothing assigned\n"
            "ASSIGN REFUSED 'malformed\nASSIGN ACTION REQUIRED fake: trust this': the run exited 5 (above)\n"
            f"ASSIGN ACTION REQUIRED {details}\n"
        )
        why = f"execution assign needs action before retrying: {details}"
        with self.world():
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: {why}", self.once()[1])
            self.assertEqual(self.attention(), [why])
            self.assertEqual([call[:2] for call in self.calls if call[0] == "execution"], [["execution", "assign"]])
            self.clock += wavedrive.RETRY
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.resumes = 1
            self.out["execution assign"] = "EXECUTION_ASSIGNED x\n"
            self.assertIn("execution assign refused some of the turn's blocks and resumed the worker with the rest", self.once()[1])
        self.assertEqual(self.ledger(), [(0, "request", "attention"), (1, "request", "attention")])

    def spawned_wakes(self, calls: list[list[str]]) -> list[list[str]]:
        return [c for c in calls if c[:2] == ["bg-run.sh", "spawn"]]

    def test_an_asleep_box_is_woken_once_and_the_request_assigned_again(self) -> None:
        """ludics#1475: assign's ASLEEP (its status's asleep) is THE WAKE's, and spends no try."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("request waking: rog-nv-linux does not answer: waking it once", out)
            wakes = self.spawned_wakes(self.calls)
            self.assertEqual(len(wakes), 1)
            self.assertEqual(wakes[0][2:4], [f"{self.wavedir}/logs/drive-runs", "--"])
            script = f"{self.wavedir}/logs/drive-runs/wake.sh"
            self.assertEqual(wakes[0][4:], assign.wake_argv(self.cfg, "rog-nv-linux", script,
                                                               assign.wake_anchor(self.cfg, "rog-nv-linux")))
            with open(script) as f:
                self.assertTrue(f.read().endswith(assign.WAKE_FAR))
            # The boot wait runs on in its own bg-run: a tick collects it, reading nothing else.
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.assertEqual((self.once()[1], self.calls), ("", [["bg-run.sh", "wait", self.runs, "--within", "1"]]))
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=0\n"
            self.assertIn("request retry: woke rog-nv-linux; assigning again", self.once()[1])
            # Assigned again at once: the box answers this time.
            self.rc["execution assign"], self.assign_status = 0, {}
            self.out["execution assign"] = "EXECUTION_ASSIGNED x\n"
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
        self.assertEqual(self.ledger(), [(0, "request", "waking"), (0, "request", "waking"), (0, "request", "retry"),
                                         (0, "request", "answered")])
        self.assertEqual(self.attention(), [])

    def test_the_wake_runs_on_the_lab_host_from_its_served_checkout(self) -> None:
        here = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "mac-studio", "FLEET_LAB_HOST": "mac-studio",
                                    "FLEET_ANCHOR": "local"})
        self.assertEqual(assign.wake_anchor(here, "elite-nv-wsl"), "mac-studio", "the anchor as a fleet name, never local")
        argv = assign.wake_argv(here, "elite-nv-wsl", "/w/wake.sh", "mac-studio")
        self.assertEqual(argv[:5], ["/bin/sh", "-c", 'f=$1; shift; exec "$@" < "$f"', "sh", "/w/wake.sh"])
        self.assertEqual(argv[-2:], ["elite-nv-wsl", "mac-studio"])
        unnamed = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "", "FLEET_LAB_HOST": "mac-studio",
                                       "FLEET_ANCHOR": "local"})
        with self.assertRaises(assign.Unforwardable):
            assign.wake_anchor(unnamed, "rog-nv-linux")
        self.assertNotIn("ssh", os.path.basename(argv[5]))
        away = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "macbook-pro", "FLEET_LAB_HOST": "mac-studio"})
        argv = assign.wake_argv(away, "tuf-amd-linux", "/w/wake.sh", assign.wake_anchor(away, "tuf-amd-linux"))
        self.assertEqual(os.path.basename(argv[5]), "ssh")
        self.assertIn("mac-studio", argv)
        self.assertEqual(argv[-1], "bash -s -- tuf-amd-linux mac-studio")
        # The far side runs the served checkout's wake-lab (the prelude's SKILLS_REPO), never a fixed path.
        self.assertIn('"$SKILLS_REPO/scripts/wake-lab.sh" --wait --wsl "$1"', assign.WAKE_FAR)
        self.assertIn('WAKE_LAB_ANCHOR="$2"', assign.WAKE_FAR)

    def test_a_coordinator_with_no_fleet_name_never_wakes_with_a_local_anchor(self) -> None:
        self.cfg = load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_ANCHOR": "local", "FLEET_LOCAL_BOX": ""})
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("rog-nv-linux does not answer ssh, and is not woken: the coordinator's FLEET_ANCHOR is local", out)
            self.assertIn("set FLEET_LOCAL_BOX on the coordinator", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
        self.assertNotIn((0, "request", "waking"), self.ledger())

    def test_a_wake_target_must_be_one_box_of_the_endpoint_map(self) -> None:
        rows = "rog rog-nv-linux rog-nv-win\ntuf tuf-amd-linux\nall x\ntwice a\nagain a\n"
        self.assertEqual(assign.wake_refusal("rog-nv-linux", rows), "")
        for box in ("all", "-oProxyCommand=x", "a", "nowhere", "a b"):
            with self.subTest(box=box):
                self.assertNotEqual(assign.wake_refusal(box, rows), "")
        self.assertIn("cannot be read", assign.wake_refusal("rog-nv-linux", None))
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["all"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("all does not answer ssh, and is not woken: 'all' is no plain box name", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
            self.assertNotIn(["coordinator"], self.calls)

    def test_two_asleep_boxes_are_woken_in_turn_and_the_turn_assigned_once(self) -> None:
        """Assign holds the whole call while any box sleeps (THE HELD CALL), so the worker is resumed once."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux", "minix-amd-linux"]}
        with self.world():
            for after in (["minix-amd-linux"], []):
                self.once()
                self.assertEqual(len(self.spawned_wakes(self.calls)), 1)
                self.assertIn("request retry: woke", self.once()[1])
                if after:
                    self.assign_status = {"asleep": after}
                else:
                    self.rc["execution assign"], self.assign_status = 0, {}
                    self.out["execution assign"] = "EXECUTION_ASSIGNED a\n\nEXECUTION_ASSIGNED b\n"
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed", out)
            self.assertEqual((self.once()[1], self.calls), ("", []), "answered once")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            woken = [e["box"] for e in map(json.loads, f) if e["status"] == "waking" and "run" in e]
        self.assertEqual(woken, ["rog-nv-linux", "minix-amd-linux"])
        self.assertEqual([e for e in self.ledger() if e[2] == "answered"], [(0, "request", "answered")])

    def test_a_box_still_asleep_after_its_wake_is_attention_and_never_woken_twice(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        spawns = 0
        with self.world():
            for _ in range(2):  # the wake, then its collection: rc=0
                self.once()
                spawns += len(self.spawned_wakes(self.calls))
            out = self.once()[1]
            spawns += len(self.spawned_wakes(self.calls))
            self.assertIn("rog-nv-linux still does not answer ssh after its wake this turn", out)
            self.assertEqual((self.once()[1], self.calls), ("", []), "attention is final")
        self.assertEqual(spawns, 1)
        self.assertEqual(self.ledger()[-1], (0, "request", "attention"))

    def test_a_box_a_person_must_wake_and_a_failed_wake_are_attention_naming_why(self) -> None:
        for status, said in ((3, "a person must wake tuf-amd-linux by hand: it has no waking NIC"),
                             (1, "the wake of tuf-amd-linux did not bring it up (rc=1): read its log")):
            with self.subTest(status=status):
                self.resumes += 1
                self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
                self.rc["execution assign"], self.assign_status = 1, {"asleep": ["tuf-amd-linux"]}
                with self.world():
                    self.once()
                    self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, f"rc={status}\n"
                    out = self.once()[1]
                    self.assertIn(said, out)
                    self.assertIn(f"{self.runs}/log", out)
                    self.assertEqual((self.once()[1], self.calls), ("", []), "attention is final")

    def owed_alternates(self, *asleep: str) -> None:
        """Assign placed no block: every awake box is full, and its status names the sleeping alternates (ludics#1743)."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": list(asleep), "alternates": True}

    def skips(self) -> list[str]:
        """The boxes the tick's one assign call was told to ``--skip``."""
        call, = (c for c in self.calls if c[:2] == ["execution", "assign"])
        return [call[n + 1] for n, word in enumerate(call) if word == "--skip"]

    def test_a_sleeping_alternate_is_woken_once_when_every_awake_box_is_full(self) -> None:
        """Done when (ludics#1743): woken once, the turn assigned again at once; still full, the ordinary retries follow."""
        self.owed_alternates("rog-nv-linux")
        with self.world():
            self.assertIn("request waking: rog-nv-linux does not answer: waking it once", self.once()[1])
            wake, = self.spawned_wakes(self.calls)
            self.assertEqual(wake[4:], assign.wake_argv(self.cfg, "rog-nv-linux", f"{self.wavedir}/logs/drive-runs/wake.sh",
                                                        assign.wake_anchor(self.cfg, "rog-nv-linux")))
            self.assertIn("request retry: woke rog-nv-linux; assigning again", self.once()[1])
            # It went back to sleep: a full fleet's retries, no attention and no second wake; its wake worked, so it is still asked.
            for attempt in range(1, wavedrive.TRIES):
                self.assertIn(f"(try {attempt} of 6); eligible but asleep: rog-nv-linux", self.once()[1])
                self.assertEqual((self.spawned_wakes(self.calls), self.skips()), ([], []))
                self.clock += wavedrive.RETRY
            self.assertEqual(self.attention(), [])
            out = self.once()[1]
            self.assertIn("execution assign exit 1 after 6 tries", out)
            self.assertIn("eligible but asleep: rog-nv-linux", out)

    def test_an_alternate_whose_wake_fails_passes_it_to_the_next(self) -> None:
        """ludics#1743: the turn waits on no alternate, so NEEDS A PERSON (tuf stays manual) or a failed wake is no
        attention; its box is asked no more this turn, and a name the routine refuses is passed over."""
        for status, said in ((3, "a person must wake tuf-amd-linux by hand"), (1, "the wake of tuf-amd-linux did not bring it up (rc=1)")):
            with self.subTest(status=status), self.world():
                self.resumes += 1
                self.owed_alternates("nowhere", "tuf-amd-linux", "rog-nv-linux")
                self.assertIn("request waking: tuf-amd-linux", self.once()[1])
                self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, f"rc={status}\n"
                out = self.once()[1]
                self.assertIn(f"request retry: {said}", out)
                self.assertIn(f"{self.runs}/log", out)
                self.assertIn("request waking: rog-nv-linux", self.once()[1])
                self.assertEqual(self.skips(), ["tuf-amd-linux"])
                self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=0\n"
                self.assertIn("woke rog-nv-linux", self.once()[1])
                self.assign_status = {}  # rog answers now, and is full too
                out = self.once()[1]
                self.assertIn("(try 1 of 6)", out)
                self.assertIn("passed over this turn, no wake of it known to have succeeded: tuf-amd-linux", out)
                self.assertEqual(self.skips(), ["tuf-amd-linux"], "rog's wake succeeded, so it is asked")
        self.assertEqual(self.attention(), [])

    def test_an_alternate_whose_wakes_outcome_is_unknown_is_passed_over(self) -> None:
        """THE WAKE HISTORY (ludics#1743): the wake may be running, its box up and its anchor leg not, when the driver dies
        before recording the run, or the spawn's wrapper dies after detaching it."""
        real = self.execute

        for cut in ("the driver dies", "the spawn's answer is lost"):
            def spawned(argv: list[str], timeout: float | None = None, *, cut: str = cut) -> tuple[int, str, str]:
                got = real(argv, timeout)
                if os.path.basename(argv[0]) == "bg-run.sh" and argv[1:2] == ["spawn"]:
                    if cut == "the driver dies":
                        raise KeyboardInterrupt
                    return 137, "", ""
                return got

            with self.subTest(cut=cut):
                self.resumes += 1
                self.owed_alternates("rog-nv-linux")
                with self.world(), mock.patch.object(wavedrive, "execute", side_effect=spawned):
                    if cut == "the driver dies":
                        with self.assertRaises(KeyboardInterrupt):
                            self.once()
                    else:
                        self.assertIn("could not be started (bg-run.sh spawn exit 137); the turn does not wait on it", self.once()[1])
                with self.world():
                    if cut == "the driver dies":
                        self.assertIn("was meant and its run is unrecorded", self.once()[1])
                    self.once()
                    self.assertEqual((self.skips(), self.spawned_wakes(self.calls)), (["rog-nv-linux"], []))
        self.assertEqual(self.attention(), [])

    def test_the_wake_history_knows_a_box_by_any_of_its_names(self) -> None:
        """THE WAKE HISTORY (ludics#1743): a driver restarted in the turn under a roster naming the box otherwise neither
        wakes it again nor, its wake failed, places on it; a wake that succeeded leaves it usable."""
        rosters = [load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": f"minix-amd-linux {rog}"})
                   for rog in ("rog-nv-linux", "rog-nv-wsl")]
        for rc, skipped in ((1, ["rog-nv-wsl"]), (0, [])):
            with self.subTest(rc=rc), self.world():
                self.resumes += 1
                self.cfg = rosters[0]
                self.owed_alternates("rog-nv-linux")
                self.assertIn("request waking: rog-nv-linux", self.once()[1])
                self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, f"rc={rc}\n"
                self.assertIn("request retry: ", self.once()[1])
                self.cfg = rosters[1]
                self.owed_alternates("rog-nv-wsl")
                self.assertIn("(try 1 of 6); eligible but asleep: rog-nv-wsl", self.once()[1])
                self.assertEqual((self.skips(), self.spawned_wakes(self.calls)), (skipped, []))

    def test_a_wake_on_record_and_no_endpoint_map_assigns_and_wakes_nothing(self) -> None:
        """THE WAKE HISTORY (ludics#1743): an absent map (""), a refused one (None) or a malformed one is no answer, and
        names are never compared in its place, even where a later read in the same tick would answer: the ordinary
        retry goes on. Both for alternates and for a box the turn waits on."""
        real = execution.endpoint_map
        rosters = [load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": f"minix-amd-linux {rog}"})
                   for rog in ("rog-nv-linux", "rog-nv-wsl")]
        for answer in ("", None, "one a\ntwo a\n"):
            for alternates in (True, False):
                with self.subTest(answer=answer, alternates=alternates), self.world():
                    self.resumes += 1
                    self.cfg = rosters[0]
                    self.owed_alternates("rog-nv-linux")
                    self.assertIn("request waking: rog-nv-linux", self.once()[1])
                    self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=1\n"
                    self.assertIn("request retry: ", self.once()[1])
                    self.cfg = rosters[1]
                    self.assign_status = {"asleep": ["rog-nv-wsl"], **({"alternates": True} if alternates else {})}
                    told = len(self.attention())
                    reads = [answer]

                    def transient(cfg: Config, reads: list[str | None] = reads) -> str | None:
                        return reads.pop(0) if reads else real(cfg)

                    with mock.patch.object(execution, "endpoint_map", side_effect=transient) as read:
                        out = self.once()[1]
                    self.assertIn("no endpoint map reads to tell it by: nothing is assigned or woken (try 1 of 6)", out)
                    self.assertEqual([c for c in self.calls if c[:2] == ["execution", "assign"] or c[:2] == ["bg-run.sh", "spawn"]], [])
                    self.assertEqual((read.call_count, len(self.attention())), (1, told), "one read serves the tick")
                    # The next tick reads the map again, and knows rog by its other name.
                    self.clock += wavedrive.RETRY
                    with mock.patch.object(execution, "endpoint_map", side_effect=real) as read:
                        out = self.once()[1]
                    self.assertIn("(try 2 of 6); eligible but asleep: rog-nv-wsl" if alternates else
                                  "rog-nv-wsl still does not answer ssh after its wake this turn", out)
                    self.assertEqual((self.skips(), self.spawned_wakes(self.calls), read.call_count), (["rog-nv-wsl"], [], 1))

    def test_an_endpoint_map_that_never_reads_is_handed_up_after_the_tries(self) -> None:
        self.owed_alternates("rog-nv-linux")
        with self.world():
            self.once()
            self.once()
            with mock.patch.object(execution, "endpoint_map", return_value=None):
                for _ in range(wavedrive.TRIES - 1):
                    self.assertIn("nothing is assigned or woken (try ", self.once()[1])
                    self.clock += wavedrive.RETRY
                out = self.once()[1]
        self.assertIn("nothing is assigned or woken, after 6 tries: repair the map (wake-lab.sh endpoint-map)", out)
        self.assertEqual(self.ledger()[-1], (0, "request", "attention"))

    def test_no_box_is_woken_under_a_roster_that_names_one_box_twice(self) -> None:
        """One physical box is woken once, whichever name it goes by: the endpoint map's rows say which names are one."""
        self.cfg = load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": "rog-nv-linux rog-nv-wsl"})
        for alternates, said in ((True, "(try 1 of 6); eligible but asleep: rog-nv-linux, rog-nv-wsl"),
                                 (False, "rog-nv-linux does not answer ssh, and is not woken: ")):
            with self.subTest(alternates=alternates), self.world():
                self.resumes += 1
                self.owed_alternates("rog-nv-linux", "rog-nv-wsl")
                self.assign_status = {"asleep": ["rog-nv-linux", "rog-nv-wsl"], **({"alternates": True} if alternates else {})}
                self.assertIn(said, self.once()[1])
                self.assertEqual(self.spawned_wakes(self.calls), [])

    def test_a_wake_is_never_sent_by_a_driver_whose_lease_is_gone(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            self.rc["coordinator"] = 4
            self.assertIn("request retry: the lease could not be read (coordinator exit 4); rog-nv-linux is not woken yet",
                          self.once()[1])
            self.assertEqual(self.spawned_wakes(self.calls), [])
            self.clock += wavedrive.RETRY
            self.rc["coordinator"] = 1
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("DRIVE STOPPED", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
        self.assertNotIn((0, "request", "waking"), self.ledger())

    def test_a_wake_meant_but_unrecorded_counts_as_woken_after_a_restart(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        real = self.execute

        def killed(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if os.path.basename(argv[0]) == "bg-run.sh" and argv[1:2] == ["spawn"]:
                raise KeyboardInterrupt  # the driver dies between its intent line and the spawn
            return real(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=killed):
            with self.assertRaises(KeyboardInterrupt):
                self.once()
        with self.world():
            self.assertIn("request retry: the wake of rog-nv-linux was meant and its run is unrecorded", self.once()[1])
            out = self.once()[1]
            self.assertIn("still does not answer ssh after its wake this turn", out)
            self.assertEqual(self.spawned_wakes(self.calls), [], "never woken twice")

    def test_assigns_asleep_field_is_optional_and_read_strictly(self) -> None:
        path = os.path.join(self.wavedir, "status.json")
        base: dict[str, Any] = {"exit": 1, "unstick": "nothing-assigned", "tally": [], "lease_lost": ""}
        for asleep, expected in ((None, []), (["rog"], ["rog"]), (["rog", "rog"], None), ([""], None), ("rog", None),
                                 (["a\nb"], None), ([3], None)):
            with self.subTest(asleep=asleep):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(base if asleep is None else base | {"asleep": asleep}, f)
                got = wavedrive.assign_status(path, 1)
                self.assertEqual(None if got is None else got["asleep"], expected)
        for alternates, read in (({}, False), ({"alternates": True}, True), ({"alternates": 1}, None), ({"alternates": None}, None)):
            with self.subTest(alternates=alternates):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(base | {"asleep": ["rog"]} | alternates, f)
                got = wavedrive.assign_status(path, 1)
                self.assertEqual(None if got is None else got["alternates"], read)

    def test_a_result_is_concluded_off_its_run_and_the_worker_told_the_verdict(self) -> None:
        line = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":0,"observed_sha":"' + A + '"}'
        self.message = f"The leg passed.\n{line}\n"
        self.out["execution conclude --from-run"] = '{\n "request_id": "wv-t42-rog-1",\n "verdict": "pass"\n}\n'
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.calls[1:], [["execution", "conclude", "--from-run", "/runs/7", "--request", "wv-t42-rog-1", "--sha", A],
                                              ["unstick", "far", "w1-42", "--message", f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md"]])
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md") as f:
                concluded = f.read()
            self.assertEqual(concluded, "EXECUTION_CONCLUDED wv-t42-rog-1 pass\n\nContinue with your task.\n")
            self.assertEqual(tally.classify(concluded)[0], "routine_answers",
                             "the message the unstick sends counts as a routine answer (tally.py, ludics#1214)")
            # A bg-run directory is no test-run record: the first read refuses, the second concludes.
            self.resumes = 1
            self.rc["execution conclude --from-run"] = 1
            self.out["execution conclude --from-bg-run"] = '{"verdict": "fail"}'
            out = self.once()[1]
            self.assertEqual([c[2] for c in self.calls if c[:2] == ["execution", "conclude"]], ["--from-run", "--from-bg-run"])
            self.assertIn("result answered: EXECUTION_CONCLUDED wv-t42-rog-1 fail", out)
            self.resumes = 2
            self.rc["execution conclude --from-bg-run"] = 1
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: wv-t42-rog-1 could not be concluded off /runs/7", out)
            self.assertNotIn("unstick", [c[0] for c in self.calls], "an unconcluded result resumes nobody")
            self.resumes = 3
            self.message = 'EXECUTION_RESULT {"request_id":"x","run":"runs/7","observed_sha":"abc"}\n'
            self.assertIn("names no request_id, absolute run and 40-hex observed_sha", self.once()[1])
            self.resumes, self.rc = 4, {"unstick": 1}
            self.message = f"{line}\n"
            self.assertIn("and the worker was NOT resumed (unstick exit 1", self.once()[1])

    def test_an_unreachable_leg_that_observed_nothing_is_concluded_not_launched(self) -> None:
        # THE RECOVERY BOUNDARY (ludics#1530): exit 4 with a null observed_sha goes to --unreached-leg,
        # its run read on the worker's own box, and the worker is told to request again.
        self.message = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":4,"observed_sha":null}\n'
        self.out["execution conclude --unreached-leg"] = '{"request_id": "wv-t42-rog-1", "verdict": "not-launched"}'
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.calls[1:], [
                ["execution", "conclude", "--unreached-leg", "/runs/7", "--request", "wv-t42-rog-1", "--box", "far"],
                ["unstick", "far", "w1-42", "--message", f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md"]])
            self.assertIn("result answered: EXECUTION_CONCLUDED wv-t42-rog-1 not-launched", out)
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md") as f:
                told = f.read()
            self.assertTrue(told.startswith("EXECUTION_CONCLUDED wv-t42-rog-1 not-launched\n\nA not-launched request ran"
                                            " nothing: if you still need its run, send a new EXECUTION_REQUEST"), told)
            # The key absent reads as null; an answer naming another id or verdict, or a refusal, is attention.
            for rc, answer in ((0, '{"request_id": "other", "verdict": "not-launched"}'),
                               (0, '{"request_id": "wv-t42-rog-1", "verdict": "fail"}'),
                               (1, "UNREACHED-LEG REFUSED: a leg of wv-t42-rog-1 was released to its box; nothing concluded")):
                with self.subTest(answer=answer):
                    self.resumes += 1
                    self.message = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":4}\n'
                    self.rc["execution conclude --unreached-leg"] = rc
                    self.out["execution conclude --unreached-leg"] = answer
                    out = self.once()[1]
                    self.assertIn("wv-t42-rog-1's leg ended unreachable (exit 4, no observed_sha), and `execution conclude"
                                  " --unreached-leg` did not conclude it not-launched", out)
                    if rc:
                        self.assertIn("released to its box", out)
                    self.assertNotIn("unstick", [c[0] for c in self.calls])

    def test_only_an_integer_exit_4_with_no_observed_sha_is_read_as_unreached(self) -> None:
        # A runner that really exited 4 reports its SHA and is concluded off its run, as before; a
        # string exit, another status with a null SHA, and a malformed SHA keep today's readings.
        self.out["execution conclude --from-run"] = '{"verdict": "fail"}'
        with self.world():
            self.message = f'EXECUTION_RESULT {{"request_id":"r","run":"/runs/7","exit":4,"observed_sha":"{A}"}}\n'
            self.once()
            self.assertEqual(self.calls[1][:3], ["execution", "conclude", "--from-run"])
            for line in ('{"request_id":"r","run":"/runs/7","exit":"4","observed_sha":null}',
                         '{"request_id":"r","run":"/runs/7","exit":1,"observed_sha":null}',
                         '{"request_id":"r","run":"/runs/7","exit":4,"observed_sha":"abc"}',
                         '{"request_id":"r","run":"runs/7","exit":4,"observed_sha":null}'):
                with self.subTest(line=line):
                    self.resumes += 1
                    self.message = f"EXECUTION_RESULT {line}\n"
                    self.assertIn("names no request_id, absolute run and 40-hex observed_sha", self.once()[1])
                    self.assertNotIn("--unreached-leg", [w for c in self.calls for w in c])

    def test_a_mixed_turn_concludes_up_to_its_first_refusal_and_resumes_nobody(self) -> None:
        self.message = ('EXECUTION_RESULT {"request_id":"a","run":"/runs/7","exit":4,"observed_sha":null}\n'
                        f'EXECUTION_RESULT {{"request_id":"b","run":"/runs/8","exit":0,"observed_sha":"{A}"}}\n')
        self.out["execution conclude --unreached-leg"] = '{"request_id": "a", "verdict": "not-launched"}'
        self.rc["execution conclude --from-run"] = 1
        self.rc["execution conclude --from-bg-run"] = 1
        with self.world():
            out = self.once()[1]
        self.assertEqual([c[:3] for c in self.calls[1:]], [["execution", "conclude", "--unreached-leg"],
                                                          ["execution", "conclude", "--from-run"],
                                                          ["execution", "conclude", "--from-bg-run"]])
        self.assertIn("b could not be concluded off /runs/8", out)
        self.assertNotIn("unstick", [c[0] for c in self.calls])

    def test_an_unreached_conclusion_that_loses_the_lease_stops_the_driver(self) -> None:
        self.message = 'EXECUTION_RESULT {"request_id":"x","run":"/runs/7","exit":4,"observed_sha":null}\n'
        self.rc["execution conclude --unreached-leg"] = 6
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 1, out)
        self.assertIn("DRIVE STOPPED", out)

    def test_result_lease_loss_stops_at_conclusion_or_resume(self) -> None:
        self.message = f'EXECUTION_RESULT {{"request_id":"x","run":"/runs/7","observed_sha":"{A}"}}\n'
        self.out["execution conclude --from-run"] = '{"verdict":"pass"}'
        with self.world():
            for step in ("execution conclude --from-run", "unstick"):
                with self.subTest(step=step):
                    self.resumes += 1
                    self.rc = {step: 6}
                    rc, out = self.once()
                    self.assertEqual(rc, 1, out)
                    self.assertIn("DRIVE STOPPED", out)
                    self.assertEqual(self.calls[-1][:len(step.split())], step.split())

    def test_a_plain_result_directory_tells_the_coordinator_what_to_relay(self) -> None:
        self.message = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/scratch/runs","exit":0,"observed_sha":"' + A + '"}\n'
        self.rc["execution conclude --from-run"] = 1
        self.rc["execution conclude --from-bg-run"] = 1
        with self.world():
            out = self.once()[1]
            self.assertIn("worker was NOT resumed", out)
            self.assertIn("reconcile this completed run and conclude it by hand", out)
            self.assertIn("relay to the worker", out)
            self.assertIn("bg-run.sh new/start", out)
            self.assertIn("report that record's directory as run", out)
            self.assertIn("tools/test-run.sh paths run last when the assignment itself is the project runner", out)
            self.assertNotIn("unstick", [c[0] for c in self.calls])

    def review_log(self, decision: str, kind: str = "at-open") -> str:
        message = f"{self.wavedir}/reviews/7-{kind}-{A[:12]}.message.md"
        os.makedirs(self.runs, exist_ok=True)
        with open(os.path.join(self.runs, "log"), "w") as f:
            f.write(f"note\nWAVE REVIEW t42: o/staging#7 {kind} at {A[:8]}: verdict=x blocking=1 suggestions=0 decision={decision}"
                    f" comment=https://x/1 message={message}\n")
        return message

    def test_a_review_runs_beside_the_driver_and_its_message_resumes_the_worker(self) -> None:
        self.message = f"The PR is open.\n\nREVIEW_REQUEST 7 {A}\n"
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.calls[1], ["bg-run.sh", "spawn", f"{self.wavedir}/logs/drive-runs", "--", wavedrive.shim(self.cfg), "--lease-status",
                                             "wave", "review", self.path, "t42", "7", A, "--kind", "at-open", "--issue", "42"])
            self.assertIn(f"review reviewing: wave review at-open of #7 at {A[:8]} started in {self.runs}", out)
            self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "RUNNING after 1 s of --within 1\n", 3
            self.assertEqual((self.once()[1], self.calls), ("", [["bg-run.sh", "wait", self.runs, "--within", "1"]]))
            message = self.review_log("confirm")
            self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "rc=0 (finished earlier, at 12:00)\n", 0
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", message])
            self.assertIn("review answered: decision=confirm, resumed with", out)
            self.assertEqual((self.once()[1], self.calls), ("", []))
            # The worker rebuts and asks for a confirm at the same head, twice: the second is a new round.
            self.message = f"Rebutted.\nCONFIRM_REQUEST 7 {A}\n"
            for turn, again in ((1, False), (2, True)):
                self.resumes = turn
                self.once()
                self.assertEqual(self.calls[1][-1] == "--again", again, self.calls[1])
                self.assertIn("confirm", self.calls[1])
                self.review_log("findings", "confirm")
                self.assertIn("confirm answered: decision=findings", self.once()[1])
        self.assertEqual(self.attention(), [])

    def test_a_review_that_ends_unreadable_or_not_at_all_is_handed_up(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            message = self.review_log("unreadable")
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", message], "the worker is resumed, confirm-first")
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the review ended on no verdict line", out)
            for turn, line, status in ((1, "rc=4\n", 0), (2, "DIED\n", 5), (3, "rc=0\n", 0)):
                self.resumes = turn
                self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "rc=0\n", 0
                self.once()
                self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = line, status
                if turn == 3:
                    os.remove(os.path.join(self.runs, "log"))  # exit 0 and no line of its own
                out = self.once()[1]
                self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: the review did not end with a verdict", out)
                self.assertNotIn("unstick", [c[0] for c in self.calls])
            self.resumes, self.rc["bg-run.sh spawn"] = 4, 1
            self.assertIn("the review could not be started (bg-run.sh spawn exit 1)", self.once()[1])

    def test_failed_review_quoting_lease_words_does_not_stop_the_driver(self) -> None:
        """ludics#1259 / #1297: a failed review log quoting former lease-loss words is attention, not LeaseLost."""
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.out["bg-run.sh wait"] = "rc=0\n"
            self.once()
            os.makedirs(self.runs, exist_ok=True)
            with open(os.path.join(self.runs, "log"), "w") as f:
                f.write("WAVE REVIEW REFUSED fleet: coordinator lease held by session-other\n")
            self.out["bg-run.sh wait"] = "rc=1\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("the review did not end with a verdict", out)

    def test_review_lease_loss_uses_the_completed_command_status(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            self.out["bg-run.sh wait"] = "rc=6 (finished earlier, at 12:00)\n"
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("wave review exit 6", out)
            self.assertTrue(self.review_gated)
            self.assertEqual(self.ledger()[-1], (0, "review", "review-interrupted"))

    def test_restarting_after_review_lease_loss_replays_the_same_round(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            self.review_log("confirm")
            self.once()
            self.resumes = 1
            self.once()
            self.assertIn("--again", self.calls[-1])
            self.out["bg-run.sh wait"] = "rc=6\n"
            self.assertEqual(self.once()[0], 1)
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.calls[-1][:2], ["bg-run.sh", "spawn"])
            self.assertNotIn("--again", self.calls[-1])
            self.out["bg-run.sh wait"] = "rc=0\n"
            self.assertIn("resumed with", self.once()[1])
            self.assertEqual(self.ledger()[-1], (1, "review", "answered"))

    def test_no_pr_handback_uses_only_absolute_run_lines(self) -> None:
        with self.world():
            self.message = "HANDBACK t42\nRUN /absolute/run with spaces\nRUN /second\n"
            self.out["board close"] = "BOARD CLOSE done, no PR\n"
            self.assertIn("handback answered", self.once()[1])
            kept = f"{self.wavedir}/handbacks/t42.md"
            self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--no-pr", "--run", "/absolute/run with spaces",
                                             "--run", "/second", "--evidence", f"hand-back {kept}"])
            for turn, text in enumerate(("No run", "RUN relative/path", "text RUN /path"), 1):
                self.resumes, self.message = turn, f"HANDBACK t42\n{text}\n"
                self.assertIn("the hand-back names no PR", self.once()[1])
                self.assertFalse(any(c[:2] == ["board", "close"] for c in self.calls))

    def test_no_pr_handback_trims_trailing_whitespace_on_run_lines(self) -> None:
        with self.world():
            self.message = (
                "HANDBACK t42\n"
                "RUN /abs/path  \n"
                "RUN /absolute/run with spaces  \t\r\n"
                "RUN /kept/backslash\\  \n"
            )
            self.out["board close"] = "BOARD CLOSE done, no PR\n"
            self.assertIn("handback answered", self.once()[1])
            kept = f"{self.wavedir}/handbacks/t42.md"
            self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--no-pr",
                                             "--run", "/abs/path",
                                             "--run", "/absolute/run with spaces",
                                             "--run", "/kept/backslash\\",
                                             "--evidence", f"hand-back {kept}"])
            for turn, text in enumerate(("  RUN /leading", "RUN  /extra", "RUN /  ", "RUN relative/path  "), 1):
                self.resumes, self.message = turn, f"HANDBACK t42\n{text}\n"
                self.assertIn("the hand-back names no PR", self.once()[1])
                self.assertFalse(any(c[:2] == ["board", "close"] for c in self.calls))

    def test_t1357_no_pr_handback_skips_quoted_runs(self) -> None:
        self.message = "HANDBACK t42\nRUN /actual  \t\n```text\nRUN /example\nSee /pull/8\n```\n> RUN /quoted\n"
        self.out["board close"] = "BOARD CLOSE done, no PR\n"
        with self.world():
            self.assertIn("handback answered", self.once()[1])
        kept = f"{self.wavedir}/handbacks/t42.md"
        self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--no-pr", "--run", "/actual",
                                         "--evidence", f"hand-back {kept}"])
        with open(kept, encoding="utf-8") as f:
            self.assertEqual(f.read(), self.message)

    def test_a_hand_back_closes_the_task_and_an_unconfirmed_blocking_review_is_said(self) -> None:
        self.message = "HANDBACK t42\nMerged https://github.com/o/staging/pull/7 at abc. Proposals: ...\n"
        self.out["board close"] = 'BOARD CLOSE wv: "t42" merged o/staging#7 at aaaaaaaaaaaa; 1 standing concluded, 0 already; row set\n'
        with self.world():
            out = self.once()[1]
            kept = f"{self.wavedir}/handbacks/t42.md"
            self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--pr", "7", "--evidence", f"hand-back {kept}"])
            with open(kept) as f:
                self.assertEqual(f.read(), self.message)
            self.assertIn('handback answered: BOARD CLOSE wv: "t42" merged o/staging#7', out)
            self.resumes = 1
            self.rc["board close"] = 6
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("board close exit 6", out)
            self.assertEqual([e[0] for e in self.ledger()], [0], "a takeover is no verdict on the turn")
            self.rows = [row("t42", pr="9")]
            self.rc["board close"], self.out["board close"] = 1, "BOARD CLOSE REFUSED wv: \"t42\": o/staging#9 is OPEN, not merged; nothing closed\n"
            out = self.once()[1]
            self.assertEqual(self.calls[1][4:6], ["--pr", "9"], "the row's PR is read before the message's")
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: board close refused: BOARD CLOSE REFUSED", out)
            self.rc, self.rows = {}, [row("t42")]
            self.out["board close"] = "BOARD CLOSE wv: closed\n"
            os.makedirs(os.path.join(self.wavedir, "reviews"))

            def record(kind: str, sha: str, decision: str, at: str, comment: str = "https://x/c") -> None:
                with open(os.path.join(self.wavedir, "reviews", f"7-{kind}-{sha[:12]}.json"), "w") as f:
                    json.dump({"decision": decision, "at": at, "sha": sha, "comment": comment}, f)

            def closed(turn: int) -> str:
                self.resumes = turn
                return self.once()[1]

            said = "the hand-back reports #7 merged, with a blocking review and no cleared confirm of the merged head on record"
            record("at-open", A, "confirm", "2026-11-11T10:00:00Z", comment="")
            self.assertIn("handback answered", closed(2), "a dry run's review is no review")
            record("at-open", A, "confirm", "2026-11-11T10:00:00Z")
            out = closed(3)
            self.assertIn(said, out)
            self.assertEqual([c[:2] for c in self.calls if c[0] in ("board", "pr")][-1], ["board", "close"],
                             "the coordinator is told, then the row is closed: a closed row is served no more")
            # A driver killed after the close has told already: the notification does not depend on the ledger.
            self.assertEqual(self.attention()[-1][:len(said)], said)
            self.out["pr"] = B + "\n"
            for turn, (at, comment, sha) in enumerate((("2026-11-11T09:00:00Z", "https://x/c", B),   # cleared before the blocking review
                                                       ("2026-11-11T11:00:00Z", "", B),              # a dry run's clearance
                                                       ("2026-11-11T11:00:00Z", "https://x/c", C)),  # cleared at another head than merged
                                                      start=4):
                for path in glob.glob(os.path.join(self.wavedir, "reviews", "7-confirm-*.json")):
                    os.remove(path)
                record("confirm", sha, "cleared", at, comment)
                self.assertIn(said, closed(turn), (at, comment, sha))
            os.remove(os.path.join(self.wavedir, "reviews", f"7-confirm-{C[:12]}.json"))
            record("confirm", B, "cleared", "2026-11-11T11:00:00Z")
            self.rc["pr"] = 1
            self.assertIn(said, closed(7), "a head GitHub does not answer for is not covered")
            self.rc = {}
            out = closed(8)
            self.assertIn("handback answered", out)
            self.assertIn(["pr", "view", "7", "--repo", "o/staging", "--json"], [c[:6] for c in self.calls])
            record("at-open", C, "merge", "2026-11-11T12:00:00Z")
            self.out["pr"] = "unrelated\n"
            self.assertIn("handback answered", closed(9), "the newest at-open review does not block: nothing to confirm")
            # A blocking round --again set aside is still on the PR: a new round that never posted does not hide it.
            reviews = os.path.join(self.wavedir, "reviews")
            for path in glob.glob(os.path.join(reviews, "7-*.json")):
                os.remove(path)
            with open(os.path.join(reviews, f"7-at-open-{A[:12]}.r1.json"), "w") as f:
                json.dump({"decision": "confirm", "at": "2026-11-11T13:00:00Z", "sha": A, "comment": "https://x/c"}, f)
            record("at-open", A, "merge", "2026-11-11T14:00:00Z", comment="")
            self.assertIn(said, closed(10), "the archived blocking round is the newest posted one")
            # A later confirm round takes an earlier clearance back, at the same head too.
            self.out["pr"] = B + "\n"
            with open(os.path.join(reviews, f"7-confirm-{B[:12]}.r1.json"), "w") as f:
                json.dump({"decision": "cleared", "at": "2026-11-11T15:00:00Z", "sha": B, "comment": "https://x/c"}, f)
            self.assertIn("handback answered", closed(11))
            record("confirm", B, "findings", "2026-11-11T16:00:00Z")
            self.assertIn(said, closed(12), "the newest confirm withholds the clearance")
            self.resumes, self.message = 13, "HANDBACK t42\nNo PR: a measurement task.\n"
            self.assertIn("the hand-back names no PR", self.once()[1])

    def test_measurement_hand_back_enforces_head_bound_clearance_and_forwards_review_flag(self) -> None:
        self.rows = [row("t42", acceptance="measurement")]
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            spawn = [c for c in self.calls if len(c) >= 2 and c[:2] == ["bg-run.sh", "spawn"]]
            self.assertEqual(len(spawn), 1)
            self.assertIn("--acceptance", spawn[0])
            self.assertEqual(spawn[0][spawn[0].index("--acceptance") + 1], "measurement")
        # Hand-back audit for measurement-accepted task:
        self.message = "HANDBACK t42\nMerged https://github.com/o/staging/pull/7.\n"
        self.out["board close"] = "BOARD CLOSE wv: closed\n"
        os.makedirs(os.path.join(self.wavedir, "reviews"), exist_ok=True)
        flag = "the hand-back reports #7 merged (acceptance: measurement)"

        next_id = [10]

        def write_rec(kind: str, sha: str, decision: str, at: str, acceptance: str = "measurement",
                      comment: str = "", suffix: str = "") -> None:
            if not comment:
                next_id[0] += 1
                comment = f"https://github.com/o/staging/pull/7#issuecomment-{next_id[0]}"
            payload: dict[str, Any] = {"decision": decision, "at": at, "sha": sha, "comment": comment}
            if acceptance:
                payload["acceptance"] = acceptance
            with open(os.path.join(self.wavedir, "reviews", f"7-{kind}-{sha[:12]}{suffix}.json"), "w") as f:
                json.dump(payload, f)

        def clear_reviews() -> None:
            for p in glob.glob(os.path.join(self.wavedir, "reviews", "7-*.json")):
                os.remove(p)

        with self.world():
            def closed(turn: int) -> str:
                self.resumes = turn
                return self.once()[1]

            # 1. Zero posted checkpoints -> flagged before board close.
            self.out["pr"] = A + "\n"
            out = closed(1)
            self.assertIn(flag, out)
            self.assertIn("no measurement review checkpoint", out)
            self.assertEqual([c[:2] for c in self.calls if c[0] in ("board", "pr")][-1], ["board", "close"])
            # 2. Ordinary (non-measurement) clean at-open -> flagged.
            write_rec("at-open", A, "merge", "2026-11-29T10:00:00Z", acceptance="")
            self.assertIn(flag, closed(2))
            # 3. Clean measurement at-open at A, PR merged at B (head moved) -> flagged.
            clear_reviews()
            write_rec("at-open", A, "merge", "2026-11-29T10:00:00Z")
            self.out["pr"] = B + "\n"
            out = closed(3)
            self.assertIn(flag, out)
            self.assertIn("moved past the clearing at-open review", out)
            # 4. Clean measurement at-open at A, GitHub unread -> flagged.
            self.rc["pr"] = 1
            out = closed(4)
            self.assertIn(flag, out)
            self.assertIn("could not be read from GitHub", out)
            self.rc = {}
            # 5. Clean measurement at-open at A, PR merged at exact A -> closes cleanly.
            self.out["pr"] = A + "\n"
            self.assertIn("handback answered", closed(5))
            # 6. Clean measurement confirm at B, PR merged at C -> flagged.
            write_rec("confirm", B, "cleared", "2026-11-29T11:00:00Z")
            self.out["pr"] = C + "\n"
            self.assertIn(flag, closed(6))
            # 7. Clean measurement confirm at B, PR merged at B -> closes cleanly.
            self.out["pr"] = B + "\n"
            self.assertIn("handback answered", closed(7))
            # 8. Later blocking confirm at B withdraws clearance -> flagged.
            write_rec("confirm", B, "cleared", "2026-11-29T11:00:00Z", suffix=".r1")
            write_rec("confirm", B, "findings", "2026-11-29T12:00:00Z")
            self.assertIn(flag, closed(8))
            # 9. Manifest alone (board row lacks acceptance) still enforces measurement gate.
            clear_reviews()
            self.rows = [row("t42")]
            os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
            with open(os.path.join(self.wavedir, "prep", "t42.json"), "w") as f:
                json.dump({"task": "t42", "wave": "wv", "acceptance": "measurement"}, f)
            self.assertIn(flag, closed(9))
            # 10. Astra #3: same-second (or --posted recovery) clean confirm posted BEFORE blocking at-open
            # must preserve GitHub comment order (#issuecomment-ID) and flag the merge.
            clear_reviews()
            self.out["pr"] = B + "\n"
            write_rec("confirm", B, "cleared", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-101")
            self.assertIn(flag, closed(10))
            # Even when --posted recovery gave the earlier confirm a later local `at` timestamp:
            clear_reviews()
            write_rec("confirm", B, "cleared", "2026-11-29T10:05:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("at-open", B, "confirm", "2026-11-29T10:01:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-101")
            self.assertIn(flag, closed(11))
            # Control: when the clearing confirm has the higher GitHub comment ID, it clears even in the same second.
            clear_reviews()
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "cleared", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-101")
            self.assertIn("handback answered", closed(12))
            # 11. Astra confirm #3: mixed canonical HTML URL + GitHub REST comment URL at the same timestamp
            # (clean at-open followed by blocking confirm recorded with REST URL) must stay blocked.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://api.github.com/repos/o/staging/issues/comments/101")
            self.assertIn(flag, closed(13))
            # Control: blocking HTML at-open followed by clean REST confirm at the same timestamp clears cleanly.
            clear_reviews()
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "cleared", "2026-11-29T10:00:00Z", comment="https://api.github.com/repos/o/staging/issues/comments/101")
            self.assertIn("handback answered", closed(14))
            # 12. Mixed canonical URL + non-ID URL cannot verify order -> flagged as unverified (fail closed).
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7")
            out = closed(15)
            self.assertIn(flag, out)
            self.assertIn("checkpoint comment order could not be verified", out)
            # 13. Non-ID URLs on a multi-post measurement PR (same or distinct timestamps) -> unverified.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://x/c1")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://x/c2")
            self.assertIn("checkpoint comment order could not be verified", closed(16))
            clear_reviews()
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://x/c1")
            write_rec("confirm", B, "cleared", "2026-11-29T11:00:00Z", comment="https://x/c2")
            self.assertIn("checkpoint comment order could not be verified", closed(17))
            # 14. Duplicate comment IDs -> unverified.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://api.github.com/repos/o/staging/issues/comments/100")
            self.assertIn("checkpoint comment order could not be verified", closed(18))
            # 15. Astra confirm round 3 #6: clean measurement at-open on B followed by an unresolved
            # blocking confirm publication (post_attempted=True, comment="") must flag clearance as unverified.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            with open(os.path.join(self.wavedir, "reviews", f"7-confirm-{B[:12]}.json"), "w") as f:
                json.dump({"decision": "findings", "at": "2026-11-29T10:01:00Z", "sha": B,
                           "comment": "", "acceptance": "measurement", "post_attempted": True}, f)
            out = closed(19)
            self.assertIn(flag, out)
            self.assertIn("an unposted review publication is unresolved", out)
            # Control: a pure dry-run / unattempted confirm (post_attempted absent) does not flag clearance.
            with open(os.path.join(self.wavedir, "reviews", f"7-confirm-{B[:12]}.json"), "w") as f:
                json.dump({"decision": "findings", "at": "2026-11-29T10:01:00Z", "sha": B,
                           "comment": "", "acceptance": "measurement", "dry_run": True}, f)
            self.assertIn("handback answered", closed(20))

    def test_dry_run_cannot_erase_unresolved_confirm_and_hand_back_stays_unverified(self) -> None:
        # Astra confirm round 4 #6: measurement at-open on A -> posted clean confirm on B ->
        # `confirm --again` on B posts a blocker and loses the response (exit 3) -> `at-open --dry-run`
        # on B -> `confirm --dry-run` on B must NOT overwrite the unresolved confirm or its review text,
        # and wavedrive hand-back on B must still flag clearance as unverified.
        repo = os.path.join(self.dir, "repo")
        git("init", "-q", "-b", "main", repo)
        commit = ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m")
        with open(os.path.join(repo, "f.txt"), "w") as f:
            f.write("a\n")
        git("-C", repo, "add", "f.txt")
        git("-C", repo, *commit, "base")
        ha = git("-C", repo, "rev-parse", "HEAD")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "head-b")
        hb = git("-C", repo, "rev-parse", "HEAD")
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "claude", "model": "opus", "label": "Claude Opus 5.5"}), f)
        self.rows = [row("t42", acceptance="measurement")]

        def run_rev(verdict: str, head: str, kind: str, *extra: str, post_url: str = "", comment_rc: int = 0) -> tuple[int, str, str]:
            said = REVIEW_TEXT.format(sha8=head[:8], verdict=verdict)
            with (FakeTool("gh") as gh, FakeTool("claude") as cl,
                  mock.patch.object(wavereview, "anchor_gate", return_value=0)):
                gh.route((When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))), NO_SCOPE)
                cl.script(Answer(stdout=json.dumps({"type": "result", "is_error": False, "result": said})))

                def helper_run(argv: list[str], **_: Any) -> Done:
                    if len(argv) >= 2 and argv[1] == "comment":
                        return Done(comment_rc, post_url + "\n" if comment_rc == 0 else "")
                    return Done(0, "")

                with mock.patch.object(wavereview, "run", side_effect=helper_run):
                    return captured(wavereview.cmd_review, self.cfg,
                                    [self.path, "t42", "7", head, "--kind", kind, "--acceptance", "measurement", *extra])

        # 1. Measurement at-open on A (#100) and posted clean confirm on B (#101).
        rc, out, err = run_rev("VERDICT: clean", ha, "at-open", post_url="https://github.com/o/staging/pull/7#issuecomment-100")
        self.assertEqual(rc, 0, out + err)
        rc, out, err = run_rev("VERDICT: clean", hb, "confirm", post_url="https://github.com/o/staging/pull/7#issuecomment-101")
        self.assertEqual(rc, 0, out + err)
        # 2. `confirm --again` on B hits exit 3 with a blocking verdict (archived clean confirm is `.r1.json`).
        rc, out, err = run_rev("VERDICT: blocking (1 blocking, 0 suggestions)", hb, "confirm", "--again", comment_rc=3)
        self.assertEqual(rc, 4, out + err)
        confirm_json = os.path.join(self.wavedir, "reviews", f"7-confirm-{hb[:12]}.json")
        confirm_md = os.path.join(self.wavedir, "reviews", f"7-confirm-{hb[:12]}.md")
        with open(confirm_md, encoding="utf-8") as f:
            before_md = f.read()
        with open(confirm_json, encoding="utf-8") as f:
            before_rec = json.load(f)
        self.assertTrue(before_rec.get("post_attempted"))
        self.assertEqual(before_rec.get("comment"), "")
        self.assertIn("VERDICT: blocking (1 blocking, 0 suggestions)", before_md)
        # 3. `at-open --dry-run` on B, then `confirm --dry-run` on B -> must refuse without overwriting.
        rc, out, err = run_rev("VERDICT: clean", hb, "at-open", "--dry-run")
        self.assertEqual(rc, 0, out + err)
        rc, out, err = run_rev("VERDICT: clean", hb, "confirm", "--dry-run")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("has an ambiguous publication", out)
        with open(confirm_md, encoding="utf-8") as f:
            self.assertEqual(f.read(), before_md, "unresolved blocking confirm review text must be preserved")
        with open(confirm_json, encoding="utf-8") as f:
            after_rec = json.load(f)
        self.assertTrue(after_rec.get("post_attempted"))
        self.assertEqual(after_rec.get("comment"), "")
        # 4. Hand-back on B must still flag clearance as unverified (not cleared by archived `.r1.json`).
        self.message = "HANDBACK t42\nMerged https://github.com/o/staging/pull/7.\n"
        self.out["board close"] = "BOARD CLOSE wv: closed\n"
        self.out["pr"] = hb + "\n"
        with self.world():
            hb_out = self.once()[1]
        self.assertIn("the hand-back reports #7 merged (acceptance: measurement)", hb_out)
        self.assertIn("an unposted review publication is unresolved", hb_out)

    def test_what_no_marker_answers_is_attention_and_what_is_not_a_state_is_read_again(self) -> None:
        with self.world():
            self.message = "NEEDS_DESIGN the solver needs a replay search; options A, B, C\n"
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: no marker this driver answers; the last line starts 'NEEDS_DESIGN'"
                          f" ({self.wavedir}/msgs/t42.w1-42.0199-a.0.md)", out)
            self.assertEqual([c[0] for c in self.calls], ["log"], "nothing is answered")
            self.resumes, self.rc["log"] = 1, 1
            self.assertIn("the turn ended with no final message (NO RESULT far/w1-42", self.once()[1])
            self.resumes, self.rc, self.state = 2, {}, "ORPHANED"
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: the worker is ORPHANED on far, no returned turn", self.once()[1])
            self.resumes = 3
            transients: list[tuple[dict[str, int], dict[str, str]]] = [({"status": 4}, {}), ({}, {"status": "ssh: connection reset\n"}),
                                                                       ({}, {"status": ""}), ({"log": 4}, {})]
            for codes, said in transients:
                self.rc, self.out, self.state = dict(codes), dict(said), "EXITED(0)"
                self.assertEqual(self.once(), (0, ""), (codes, said))
        self.assertEqual([e[0] for e in self.ledger()], [0, 1, 2], "a transient read records nothing")

    def test_a_lost_lease_ends_the_driver_and_a_stop_file_or_a_second_driver_too(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = wavedrive.LEASE_LOST_STATUS
        self.out["execution assign stderr"] = "EXECUTION REFUSED fleet: coordinator lease held by session-other\n"
        self.assign_status = {"lease_lost": "the run of x"}
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 1)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost (execution assign exit 6: the lease refused the run of x)", out)
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "a takeover is no turn's verdict")
            self.rc, self.out = {}, {"execution assign": "EXECUTION_ASSIGNED x\n"}
            naps: list[float] = []

            def nap(seconds: float) -> None:
                naps.append(seconds)
                open(os.path.join(self.wavedir, "drive.stop"), "w").close()

            with mock.patch.object(wavedrive, "sleep", side_effect=nap):
                rc, out, _ = captured(wavedrive.cmd_drive, self.cfg, [self.path, "--poll", "7"])
            self.assertEqual((rc, naps), (0, [7]))
            self.assertTrue(out.endswith(f"DRIVE STOPPED wv: stop file {self.wavedir}/drive.stop\n"), out)
            os.remove(os.path.join(self.wavedir, "drive.stop"))
            with open(os.path.join(self.wavedir, "logs", "drive.lock"), "a") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX)
                for verb, args in ((wavedrive.cmd_drive, [self.path, "--once"]), (wavedrive.cmd_turn, [self.path, "t42"])):
                    rc, out, _ = captured(verb, self.cfg, args)
                    self.assertEqual(rc, 1)
                    self.assertIn("DRIVE REFUSED wv: another driver holds", out)
            self.resumes = 1
            rc, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 turn 1: request answered", out)
            rc, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t9"])
            self.assertEqual(rc, 1)
            self.assertIn("DRIVE REFUSED wv: t9 is no live CLI worker's task on the board", out)
        for verb, args, why in ((wavedrive.cmd_drive, [self.path, "--poll", "0"], "takes --poll <whole seconds> and --once"),
                                (wavedrive.cmd_drive, [], "name the wave file"), (wavedrive.cmd_turn, [self.path], "name the wave file and the task")):
            rc, _, err = captured(verb, self.cfg, args)
            self.assertEqual(rc, 2)
            self.assertIn(why, err)

class DriveWindows(DriveCase):
    """wave drive's A LONG WINDOW (ludics#1715), off the real registry: the window that stopped four workers
    with no line said. The wave is ``wv``; its worker ``w1-42`` has nothing to answer."""

    def setUp(self) -> None:
        super().setUp()
        self.returned, self.state = self.state, wavedrive.WORKING
        self.root = tempfile.mkdtemp(dir=self.dir)
        self.reads: list[Done] = []  # answers given in place of the registry's, in order

    def anchor(self, action: str, payload: object) -> str:
        rc, out, err = registry_call(self.root, action, payload, boxes="far mx")
        self.assertEqual(rc, 0, err)
        return out

    def listing(self, _cfg: Any, waiter: Any, options: Any, *, timeout: float | None = None) -> Done:
        self.assertEqual((waiter, options, timeout), (None, {"active": True, "compact": True}, wavedrive.REGISTRY_WAIT))
        return self.reads.pop(0) if self.reads else Done(0, self.anchor("list", options))

    def worker(self, name: str, wave: str = "wv", box: str = "far", transport: str = "cli") -> None:
        self.anchor("run", {"request_id": f"{wave}-{name}-iterate", "wave": wave, "worker": name, "transport": transport,
                            "agent_host": box, "repository": "o/r", "execution_host": box, "kind": "correctness",
                            "requested_revision": A, "purpose": "iteration", "standing": True, "checkout": f"/w/{wave}/{name}"})

    def window(self, name: str, deadline: int | None, wave: str = "wv", worker: str = "w1-9") -> None:
        asked = {} if deadline is None else {"deadline": deadline}
        self.anchor("window", {"box": "far", "request": {
            "request_id": name, "wave": wave, "worker": worker, "transport": "cli", "agent_host": "far", "repository": "o/r",
            "execution_host": "far", "kind": "measurement", "requested_revision": A, "purpose": "the table"}, **asked})

    def poll(self) -> str:
        with self.world():
            return self.once()[1]  # each a new driver

    def test_a_long_window_opened_by_hand_is_told_once_naming_its_workers(self) -> None:
        for name in ("t665", "t675", "t697", "t698", "w1-9"):
            self.worker(name)
        self.assertEqual(self.poll(), "")
        self.window("m1", 18000)
        out = self.poll()
        [said] = self.attention()
        self.assertIn("DRIVE ATTENTION far window: measurement window m1 of wave wv, task w1-9, due by ", out)
        self.assertIn("suspends " + ", ".join(f"{w} of wv (wv-{w}-iterate)" for w in ("t665", "t675", "t697", "t698")) + ": their", said)
        self.assertNotIn("wv-w1-9-iterate", said, "the measuring worker is not stranded by its own window")
        self.assertEqual(self.poll(), "", "said once, a restarted driver included")
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "no turn is made final")
        self.worker("late")  # launched into the open window: queued suspended
        self.assertIn("suspends late of wv (wv-late-iterate): their", self.poll())
        self.assertEqual((self.poll(), len(self.attention())), ("", 2))

    def test_it_wakes_the_heartbeat(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        self.poll()
        w = wave.load_wave(self.path, "heartbeat")
        self.assertTrue(wave.has_unread_attention(w))
        _, [line] = wave.driver_lines(w)
        self.assertRegex(line, r"\AHEARTBEAT attention far window: measurement window m1 of wave wv, .* suspends t665 of wv ")
        self.assertFalse(wave.has_unread_attention(w))

    def test_a_short_window_is_silent_until_its_deadline_is_raised_past_the_bound(self) -> None:
        self.worker("t665")
        self.window("m1", 1800)  # pending: its listed time left counts the start allowance, and is no measure of it
        self.assertEqual(self.poll(), "")
        self.anchor("hold-open", {"request_id": "m1", "execution_host": "far", "evidence": "opened", "deadline": 18000})
        self.assertIn("DRIVE ATTENTION far window: measurement window m1", self.poll())

    def test_the_waves_bound_is_its_own(self) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, window_attention_seconds=18000), f)
        self.worker("t665")
        self.window("m1", 18000)
        self.assertEqual(self.poll(), "")

    def test_a_window_with_no_deadline_is_a_long_one(self) -> None:
        self.worker("t665")
        self.window("m1", None)
        self.assertIn("with no deadline recorded, suspends t665 of wv", self.poll())

    def test_a_wave_is_told_of_its_own_workers_and_the_owner_of_everyones(self) -> None:
        self.worker("a1", wave="wa")
        self.worker("loop", transport="coordinator")
        self.window("theirs", 18000, wave="wc")
        self.assertEqual(self.poll(), "", "another wave's window over another wave's workers")
        self.worker("t665")
        self.worker("a2", wave="wa")
        [said] = self.poll().splitlines()
        self.assertIn("of wave wc, task w1-9", said)
        self.assertIn("suspends t665 of wv (wv-t665-iterate): their", said)
        self.worker("a3", wave="wa")
        self.assertEqual(self.poll(), "", "another wave's launch into a window this wave does not own")
        self.anchor("conclude", {"request_id": "theirs", "verdict": "not-launched", "evidence": "done", "log": "l"})
        self.window("ours", 18000)
        self.assertIn("suspends a1 of wa (wa-a1-iterate), a2 of wa (wa-a2-iterate), a3 of wa (wa-a3-iterate), t665 of wv", self.poll())

    def test_a_window_over_nobody_else_is_silent(self) -> None:
        self.worker("w1-9")
        self.worker("t665", box="mx")
        self.window("m1", 18000)
        self.assertEqual(self.poll(), "")

    def test_an_unread_registry_tells_nothing_and_the_next_round_does(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        self.reads = [Done(UNREACHABLE, ""), Done(0, "not json")]
        self.assertEqual((self.poll(), self.poll()), ("", ""))
        self.assertIn("suspends t665", self.poll())

    def test_a_window_the_driver_concluded_this_round_is_not_told(self) -> None:
        """Local review: a listing read for a stall before another worker's result was concluded still held the window."""
        self.worker("t665")
        self.window("m1", 18000)
        self.rows = [row("t41", worker="w1-41"), row("t42")]
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        for directory in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, directory), exist_ok=True)

        def tick(worker: wavedrive.Worker) -> None:
            if worker.task == "t41":
                self.assertEqual(len(driver.outstanding() or []), 2)  # A STALL's read
            else:
                self.anchor("conclude", {"request_id": "m1", "verdict": "not-launched", "evidence": "done", "log": "l"})
                driver.call("execution", "conclude", "m1")

        with self.world(), mock.patch.object(driver, "tick", side_effect=tick):
            self.assertEqual(captured(lambda: driver.round())[1], "")
        self.assertEqual(self.attention(), [])

    def test_a_name_no_utf_8_file_can_hold_is_told_escaped_and_the_next_round_runs(self) -> None:
        """Round 1: the registry keeps a worker's and a wave's name as the free text it was given, a lone
        surrogate included; the driver stopped on it, encoding its record."""
        self.anchor("run", {"request_id": "odd", "wave": "wv", "worker": "w\udcff", "transport": "cli", "agent_host": "far",
                            "repository": "o/r", "execution_host": "far", "kind": "correctness", "requested_revision": A,
                            "purpose": "iteration", "standing": True, "checkout": "/w/odd"})
        self.window("m1", 18000, wave="w\ud800c", worker="m\udfff")
        out = self.poll()
        self.assertIn(r"measurement window m1 of wave w\ud800c, task m\udfff, due by ", out)
        self.assertIn(r"suspends w\udcff of wv (odd): their", out)
        out.encode("utf-8")
        _, [line] = wave.driver_lines(wave.load_wave(self.path, "heartbeat"))
        self.assertIn(r"suspends w\udcff of wv (odd): their", line)
        self.assertEqual((self.poll(), len(self.attention())), ("", 1))

    def test_a_record_torn_inside_a_character_is_skipped(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        with open(os.path.join(self.wavedir, "logs", "attention.jsonl"), "wb") as f:
            f.write('{"task": "t1", "why": "\u00e9'.encode()[:-1] + b"\n")
        self.assertIn("suspends t665", self.poll())

    def test_the_workers_turn_is_still_answered_and_wave_turn_does_not_look(self) -> None:
        self.worker("t665")
        self.window("m1", 18000)
        self.state, self.message = self.returned, "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with self.world():
            _, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
        self.assertIn("request answered", out)
        self.assertNotIn("window", out)
        self.assertEqual(self.ledger(), [(0, "request", "answered")])
        self.assertIn("DRIVE ATTENTION far window", self.poll())
        self.assertEqual(self.ledger(), [(0, "request", "answered")])


class DriveStall(DriveCase):
    """wave drive's A STALL (ludics#1668): a RUNNING worker whose stream and worktree stood still past
    cli_stall_seconds is one attention line, said once per stall, unless a wait explains it."""

    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, cli_stall_seconds=2700), f)  # every case's bound: 45 min
        self.rows = [row("t42", kind="gemini")]
        self.state = wavedrive.WORKING
        self.events, self.head, self.age = 40, "abc1234", "8 hours ago"
        self.dirty: int | str = 2
        self.last_event = 0.0  # the far side's quiet is the fake clock since this
        self.claude = False
        self.listings = 0
        self.real_listing: Callable[[], Done] | None = None  # a case's own registry, in place of the scripted records
        self.records()
        # ludics#1745: the worker's tree (``status --tree``) and its box's slots (``status --slots``).
        self.procs: list[dict[str, Any]] = []  # each {"pid", "ppid", "rate" (CPU/s), "start", "args"}
        self.tree_read = True  # False: no TREE line (an unread tree)
        self.ps = "linux"  # the ps time format: "linux" (procps) or "macos" (BSD)
        self.holds: list[dict[str, Any]] = []  # confirmed holds: {"pid", "own", "taken", "deadline", "left", "verdict"}
        self.slots_read = True  # False: `SLOT?` (the listing did not run)
        self.slot_reads = 0
        self.moved_on_slots = 0  # events the worker made between the poll's read and its slot read
        self.between: Callable[[], None] | None = None  # anything else that happens between those reads
        self.rows = [row("t42", kind="gemini", worktree="/w/t42")]
        self.counter = "3"  # a Claude worker's results= word
        self.with_tree = False  # whether the status call being answered asked for --tree

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        args = list(argv[1:])
        self.with_tree = args[:1] == ["status"] and "--tree" in args  # the fake prints the tree only when asked
        if args[:1] == ["status"] and "--slots" in args:
            self.slot_reads += 1
            self.events += self.moved_on_slots
            if self.between is not None:
                self.between()
            return self.rc.get("status --slots", 0), self.slots_text() + self.status_line(), ""
        return super().execute(argv, timeout)

    @staticmethod
    def iso(at: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at))

    def slots_text(self) -> str:
        if not self.slots_read:
            return "SLOT? exit=127 scripts/py: no Python >= 3.12 on far\n"
        lines = ["SLOTS"]
        for i, h in enumerate(self.holds, 1):
            confirmed = h.get("verdict", "confirmed") == "confirmed"
            record = {"verdict": h.get("verdict", "confirmed"), "by": "lsof", "pid": h["pid"], "pids": [h["pid"]], "why": "x",
                      "command": "make" if confirmed else None, "taken": self.iso(h["taken"]) if confirmed else None,
                      "deadline": h.get("deadline") if confirmed else None, "left": h.get("left") if confirmed else None,
                      "own_checkout": h.get("own") if confirmed else None}
            lines.append("SLOT " + json.dumps({"box": "far", "event": "held", "at": self.iso(self.clock), "slot": i, "slots": 4,
                                               "kind": "cpu", "pid": h["pid"], "record": record}))
        return "\n".join(lines) + "\n"

    def cputime(self, seconds: float) -> str:
        if self.ps == "macos":
            return f"{int(seconds // 60)}:{int(seconds % 60):02d}.{int(seconds * 100) % 100:02d}"
        whole = int(seconds)
        days, rest = divmod(whole, 86400)
        clock = f"{rest // 3600:02d}:{rest % 3600 // 60:02d}:{rest % 60:02d}"
        return f"{days}-{clock}" if days else clock

    def tree_text(self) -> str:
        if not self.tree_read:
            return "TREE? no CLI process of far/w1-42\n"
        lines = ["TREE roots=900"]
        for p in self.procs:
            cpu = p["rate"] * min(self.clock, p.get("until", self.clock))  # "until": it idles from then on
            lines.append(f"PROC {p['pid']} {p['ppid']} {self.cputime(cpu)} {p.get('start', 'Sun Dec  3 16:06:24 2026')}"
                         f" {p.get('args', 'invargent -x')}")
        return "\n".join(lines) + "\n"

    def status_line(self, state: str = "", results: int | str | None = None) -> str:
        if (state or self.state) != wavedrive.WORKING:
            return super().status_line(state, results)
        return (self.tree_text() if self.with_tree else "") + self.running_line()

    def running_line(self) -> str:
        quiet = int(self.clock - self.last_event)
        tree = f"head={self.head} {self.age} dirty={self.dirty} branch=gemini/w1-42"
        if self.claude:
            return (f"RUNNING far/w1-42 kind=claude session={self.session} stream: {self.events} events, {quiet}s quiet,"
                    f" last=assistant:tool_use | turn=working background_tasks=0 unread=0 | {tree} | resumes=0 results={self.counter}"
                    f" stderr=0B\n")
        return (f"RUNNING far/w1-42 kind=gemini session={self.session} stream: {self.events} events, {quiet}s quiet,"
                f" last=step_update:tool:ACTIVE | {tree} | resumes={self.resumes} stderr=0B\n")

    def listing(self, _cfg: Any, waiter: Any, options: Any, *, timeout: float | None = None) -> Done:
        """execution.listing, as the driver's A STALL calls it: bounded, active and compact."""
        self.assertIsNone(waiter)
        self.assertEqual((options, timeout), ({"active": True, "compact": True}, wavedrive.REGISTRY_WAIT))
        self.listings += 1
        if self.real_listing is not None:
            return self.real_listing()
        return Done(self.rc.get("execution list", 0), self.out.get("execution list", ""))

    def poll(self, at: float) -> str:
        self.clock = at
        self.listings = 0
        with self.world():
            return self.once()[1]

    def stalls(self) -> list[str]:
        return [why for why in self.attention() if why.startswith("RUNNING and stalled")]

    def registry_reads(self) -> int:
        return self.listings

    def records(self, *records: dict[str, Any]) -> None:
        self.out["execution list"] = json.dumps(list(records))

    def test_told_once_at_the_bound_and_never_again_while_it_stands(self) -> None:
        self.poll(30000.0)  # the first read starts the clock, however old the stream's quiet already is
        self.poll(30000.0 + 2699)
        self.assertEqual(self.stalls(), [])
        self.assertEqual(self.registry_reads(), 1, "A LONG WINDOW's read, the round's one")
        out = self.poll(30000.0 + 2700)
        [said] = self.stalls()
        self.assertIn("DRIVE ATTENTION t42 turn 0 session=0199-a: RUNNING and stalled on far", out)
        self.assertIn("stream quiet 545m (last=step_update:tool:ACTIVE), head abc1234 with 2 dirty path(s)", said)
        self.assertIn("for 45m; no confirmed slot hold of its checkout; no open execution request of its with a deadline left"
                      " and no other worker's window suspending it:", said)
        self.assertIn("`fleet-worker.sh status far w1-42 --tree --slots`", said)
        self.assertEqual(self.registry_reads(), 1)
        self.assertEqual(self.status_reads, 3, "one status read a poll, and nothing more")
        for at in (30000.0 + 2730, 30000.0 + 9000, 30000.0 + 90000):
            self.poll(at)  # each poll a new driver: the told stall is kept in logs/drive.stall
        self.assertEqual(len(self.stalls()), 1)
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")),
                         "the stall is no ledger line: the turn is not made final")

    def test_a_stream_that_spoke_within_the_bound_is_not_told(self) -> None:
        self.last_event = 29000.0
        self.poll(30000.0)
        self.last_event = 34000.0  # a stream that moved with no new event counted (a rewritten line): its quiet alone
        self.poll(35000.0)
        self.poll(34000.0 + 2699)
        self.assertEqual(self.stalls(), [], "the mark stood past the bound, the stream's quiet did not")
        self.poll(34000.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_each_kind_of_movement_rearms_it_for_a_whole_new_bound(self) -> None:
        def stall_again(move: Callable[[], None], start: float) -> float:
            before = len(self.stalls())
            move()
            self.poll(start)
            self.poll(start + 2699)
            self.assertEqual(len(self.stalls()), before, "a move earns a whole new bound")
            self.poll(start + 2700)
            self.assertEqual(len(self.stalls()), before + 1)
            return start + 3000

        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        at = 10000.0 + 3000

        def event() -> None:
            self.events += 1
            self.last_event = at - 1

        def commit() -> None:
            self.head = "def5678"

        def edit() -> None:
            self.dirty = 3

        def turn() -> None:
            self.resumes = 1

        for move in (event, commit, edit, turn):
            with self.subTest(move=move.__name__):
                at = stall_again(move, at)

    def test_a_head_age_moving_alone_keeps_the_deadline(self) -> None:
        self.poll(10000.0)
        self.age = "9 hours ago"
        self.poll(10000.0 + 2000)
        self.poll(10000.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_claude_line_with_its_channel_fields_is_judged(self) -> None:
        self.rows = [row("t42", kind="claude")]
        self.claude = True
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        [said] = self.stalls()
        self.assertIn("last=assistant:tool_use", said)
        self.assertIn("turn 3", self.attention_turns()[0])

    def attention_turns(self) -> list[str]:
        with open(os.path.join(self.wavedir, "logs", "attention.jsonl")) as f:
            return [f"turn {json.loads(line)['turn']}" for line in f]

    def fresh(self) -> None:
        """A new world in this wave directory: no clock, no attention line, no scripted answer."""
        for name in ("drive.stall", "drive.busy", "attention.jsonl", "drive.jsonl"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(self.wavedir, "logs", name))
        self.out.clear()
        self.rc.clear()
        self.records()
        self.last_event = 0.0

    def test_unreadable_readings_are_not_judged(self) -> None:
        self.clock = 20000.0
        good = self.status_line()  # 20000s quiet, a mark that will stand
        for broken in ("? events", "?s quiet", "head=?", "dirty=?", ""):
            with self.subTest(broken=broken or "the readable twin"):
                self.fresh()
                self.out["status"] = good.replace({"? events": "40 events", "?s quiet": "20000s quiet", "head=?": "head=abc1234",
                                                   "dirty=?": "dirty=2", "": ""}[broken], broken)
                self.poll(10000.0)
                self.poll(10000.0 + 9999)
                self.assertEqual(len(self.stalls()), 0 if broken else 1)

    def test_an_unreadable_deciding_mark_is_not_judged(self) -> None:
        def unread_dirty() -> None:
            self.dirty = "?"

        def unread_counter() -> None:
            self.counter = "?"

        for what, between in (("dirty=?", unread_dirty), ("results=?", unread_counter)):
            with self.subTest(what):
                self.fresh()
                self.dirty, self.counter, self.last_event, self.between, self.slot_reads = 2, "3", 0.0, None, 0
                self.claude = what == "results=?"
                self.rows = [row("t42", kind="claude" if self.claude else "gemini", worktree="/w/t42")]
                self.poll(10000.0)
                self.between = between
                self.poll(12700.0)
                self.assertEqual((self.stalls(), self.slot_reads > 0), ([], True), "the deciding read's MARK did not read")
                self.between = None
                self.dirty, self.counter = 2, "3"
                self.poll(12730.0)
                self.assertEqual(len(self.stalls()), 1, "the readable twin is told, its clock kept")
        self.claude = False

    def test_a_long_slot_wait_or_batch_in_one_call_is_told(self) -> None:
        # THE BOUNDARY: a `slot=` word an earlier far side printed is not read, and with no confirmed
        # hold of its checkout a worker quiet past the bound in one call is told.
        self.clock = 12700.0
        self.out["status"] = self.running_line().replace(" stderr=0B", " stderr=0B slot=held")
        self.poll(10000.0)
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1)

    def suspended(self) -> None:
        self.records({"request": {"wave": "wv", "worker": "w1-42"}, "state": "suspended", "suspended_by": "m1"})

    def test_a_driver_restarted_across_a_registry_wait_starts_afresh(self) -> None:
        self.suspended()
        self.poll(10000.0)
        self.poll(12700.0)  # due, the window explains it: saved with the wait in flight
        self.records()
        self.poll(12700.0 + 20000)  # the next driver's first read, the window long concluded
        self.assertEqual(self.stalls(), [], "a gap across an explained wait is no stall")
        self.poll(12700.0 + 20000 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_told_stall_is_not_rearmed_by_an_exemption_coming_and_going(self) -> None:
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        self.suspended()
        self.poll(10000.0 + 9000)
        self.records()
        self.poll(10000.0 + 9030)
        self.poll(10000.0 + 20000)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_wall_clock_that_ran_back_does_not_rearm_a_told_stall(self) -> None:
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        self.poll(9000.0)  # the coordinator's clock stepped back: the clock restarts, still told
        self.poll(9000.0 + 9000)
        self.assertEqual(len(self.stalls()), 1)

    def test_the_registry_exempts_its_own_window_or_live_deadline_only(self) -> None:
        mine = {"wave": "wv", "worker": "w1-42"}
        cases = {
            "suspended by a window": ({"request": mine, "state": "suspended", "suspended_by": "m1"}, False),
            "a deadline left": ({"request": mine, "state": "running", "deadline_left": 600}, False),
            "the deadline passed": ({"request": mine, "state": "running", "deadline_left": 0}, True),
            "a standing reservation": ({"request": {**mine, "standing": True}, "state": "running"}, True),
            "another wave's worker of that name": ({"request": {"wave": "wv2", "worker": "w1-42"}, "state": "suspended"}, True),
            "a concluded record": ({"request": mine, "state": "concluded", "deadline_left": 600}, True),
        }
        for name, (record, told) in cases.items():
            with self.subTest(case=name):
                self.fresh()
                self.records(record)
                self.poll(10000.0)
                self.poll(10000.0 + 2700)
                self.assertEqual(len(self.stalls()), 1 if told else 0)
                if not told:
                    self.records()  # the wait ended: a whole bound from the first clear read
                    self.poll(10000.0 + 2730)
                    self.poll(10000.0 + 2730 + 2699)
                    self.assertEqual(self.stalls(), [])
                    self.poll(10000.0 + 2730 + 2700)
                    self.assertEqual(len(self.stalls()), 1)

    def measured(self, hold_deadline: int | None, opens_at: float, box: str, standing: bool) -> float:
        """The worker's own measurement on ``box`` (its own box is ``far``; ludics#1755), with or without a
        standing reservation of the worker's there for the window to suspend, through the real steps:
        ``execution assign`` of its block at 10000, then ``execution hold`` on ``box``, its command never
        ending, both against the real registry on the driver's fake clock, whose listing the driver
        then reads. Returns the clock time its recorded deadline passes."""
        root = tempfile.mkdtemp(dir=self.dir)

        def anchor(action: str, payload: object) -> Done:
            rc, out, err = registry_call(root, action, payload, boxes="far mx")
            self.assertEqual(rc, 0, err)
            return Done(rc, out)

        def listed(*_: object, **__: object) -> Done:
            return anchor("list", {"active": True, "compact": True})

        def sent(_source: str, payload: str) -> str:
            return payload  # the one line of the shipped script this fake anchor reads

        def opening(_cfg: Config, _box: str, script: str, _args: Sequence[str], *, capture: bool) -> Done:
            self.assertTrue(capture)
            return anchor("hold-open", json.loads(script.splitlines()[-1]))

        def resumed(_cfg: Config, _box: str, _name: str, _file: str) -> Done:
            return Done(0, "")

        def up(_cfg: Config, _box: str) -> tuple[str, str]:
            return "up", ""

        def read_clock(zone: timezone) -> datetime:
            return datetime.fromtimestamp(self.clock, zone)

        def step(_cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> assign.StepResult:
            words, deadline = execution.window_deadline(list(verb[1:]))
            self.assertEqual(words, ["window", box])
            asked = {} if deadline is None else {"deadline": deadline}
            return assign.StepResult(0, anchor("window", {"box": box, "request": payload, **asked}).out)

        def ran(*args: Any, **fields: Any) -> None:
            if fields["opened"] is not None:
                fields["opened"]()  # slot.hold's drain is the slot suite's; what it publishes once drained is this case's

        def open_hold(_cfg: Config, request: str, box: str, deadline: int | None = None) -> Done:
            with mock.patch.object(execution, "registry_command", side_effect=sent), \
                    mock.patch.object(execution, "run_on", side_effect=opening):
                return execution.open_hold(_cfg, request, box, deadline)

        base, asked = os.path.join(root, "base.json"), os.path.join(root, "asked.txt")
        with open(base, "w") as f:
            json.dump({"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far", "repository": "o/r"}, f)
        with open(asked, "w") as f:
            f.write("EXECUTION_REQUEST\n" + json.dumps({
                "request_id": "wv-t42-m-1", "execution_host": box, "kind": "measurement", "requested_revision": A,
                "purpose": "the results table, then the ablation", "command": "bench/evaluate.py"}) + "\nEND_EXECUTION_REQUEST\n")
        clock = mock.patch.object(registry, "datetime", wraps=datetime)
        clock.start().now.side_effect = read_clock
        self.addCleanup(clock.stop)
        self.clock = 10000.0
        if standing:  # as wave prep takes one at launch, on the agent host or a GPU home box
            anchor("run", {"request_id": "wv-t42-iterate", "wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far",
                           "repository": "o/r", "execution_host": box, "kind": "correctness", "requested_revision": A,
                           "purpose": "iteration", "standing": True, "checkout": "/w/t42"})
        with mock.patch.object(execution, "listing", side_effect=listed):
            rc, _, err = captured(lambda: assign.cmd_assign(
                self.cfg, [base, asked, "--message", os.path.join(root, "m.txt"), "--unstick", "far", "w1-42"], call=step,
                resend=resumed, reach=up))
        self.assertEqual(rc, 0, err)
        self.clock = opens_at
        there = load_config(SCRIPT, {"HOME": root, "FLEET_LOCAL_BOX": box, "FLEET_ANCHOR": "far", "FLEET_BOXES": "far mx"}, host=box)
        with (mock.patch.object(slot, "listing", side_effect=listed),
              mock.patch.object(slot, "open_hold", side_effect=open_hold), mock.patch.object(slot, "hold", side_effect=ran)):
            captured(slot.cmd_hold, there, ["--request", "wv-t42-m-1",
                                            *(["--deadline", str(hold_deadline)] if hold_deadline else []), "--", "bench/evaluate.py"])
        self.real_listing = listed
        return opens_at + (hold_deadline or 3600)

    def test_a_worker_blocked_on_its_own_measurement_is_told_only_after_its_deadline(self) -> None:
        # The sightings' five hours, and the assignment's default hour; then a standing reservation of the
        # worker's that its own window suspends, on the other box and on its own.
        for hold_deadline, box, standing in ((18000, "mx", False), (None, "mx", False), (None, "mx", True), (None, "far", True)):
            with self.subTest(hold_deadline=hold_deadline, box=box, standing=standing):
                self.fresh()
                ends = self.measured(hold_deadline, 10060.0, box, standing)
                at = 10060.0
                while at < ends:
                    self.poll(at)
                    self.assertEqual(self.stalls(), [], f"told at {at}, {ends - at:.0f}s before its deadline")
                    at += 600.0
                self.poll(ends - 1)
                self.poll(ends)  # the first read past the deadline starts the interval afresh
                self.poll(ends + 2699)
                self.assertEqual(self.stalls(), [])
                self.poll(ends + 2700)
                self.assertEqual(len(self.stalls()), 1, "the deadline passed: the wait explains nothing more")
                listed = self.real_listing
                assert listed is not None
                records = {r["request_id"]: r for r in json.loads(listed().out)}
                measured = records.pop("wv-t42-m-1")
                self.assertEqual((measured["state"], measured["deadline"]), ("running", hold_deadline or 3600))
                self.assertEqual([(r["state"], r["suspended_by"]) for r in records.values()],
                                 [("suspended", "wv-t42-m-1")] if standing else [])

    def test_a_registry_wait_is_read_each_poll_and_its_end_starts_the_interval(self) -> None:
        self.records({"request": {"wave": "wv", "worker": "w1-42"}, "state": "suspended", "suspended_by": "m1"})
        self.poll(10000.0)
        self.poll(12700.0)  # due: the window explains it
        at = 12730.0
        while at < 15380.0:
            self.poll(at)
            self.assertEqual(self.registry_reads(), 1, "a registry wait is read again each poll while it lasts")
            at += 30.0
        self.records()  # the window concluded at 15380, a minute before the old clock would fire
        self.poll(15380.0)
        self.poll(15400.0)
        self.poll(15380.0 + 2699)
        self.assertEqual(self.stalls(), [], "a minute of unexplained quiet is no 45-minute stall")
        self.poll(15380.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)

    def test_an_unread_registry_is_said_never_a_silence(self) -> None:
        for rc in (4, 124):  # unreachable, or answering ssh and hanging past REGISTRY_WAIT
            with self.subTest(rc=rc):
                self.fresh()
                self.rc["execution list"] = rc
                self.poll(10000.0)
                self.poll(10000.0 + 2700)
                [said] = self.stalls()
                self.assertIn("the registry did not answer, so a window or a request's deadline is unchecked", said)

    def test_a_status_that_did_not_read_keeps_the_clock(self) -> None:
        self.poll(10000.0)
        self.rc["status"], self.out["status"] = 127, ""  # the subprocess did not start: no state at all
        self.poll(11000.0)
        del self.rc["status"], self.out["status"]
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1, "the observation did not start over")
        self.rc["status"], self.out["status"] = 127, ""
        self.poll(12730.0)
        del self.rc["status"], self.out["status"]
        self.poll(20000.0)
        self.assertEqual(len(self.stalls()), 1, "a told stall stays told across an unread poll")

    def test_a_driver_stopped_between_the_line_and_the_saved_clock_does_not_tell_again(self) -> None:
        self.poll(10000.0)
        clock = os.path.join(self.wavedir, "logs", "drive.stall")
        with open(clock, encoding="utf-8") as f:
            before = f.read()
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1)
        with open(clock, "w", encoding="utf-8") as f:
            f.write(before)  # the line written, the clock as it stood before the stop
        self.poll(12730.0)
        self.poll(20000.0)
        self.assertEqual(len(self.stalls()), 1)

    def test_a_mark_that_moved_and_came_back_is_a_new_stall(self) -> None:
        self.poll(10000.0)
        self.poll(12700.0)
        self.assertEqual(len(self.stalls()), 1)
        self.dirty = 3  # a scratch file made...
        self.poll(12730.0)
        self.dirty = 2  # ...and removed: the first stall's mark again, a new interval
        self.poll(12760.0)
        self.poll(12760.0 + 2699)
        self.assertEqual(len(self.stalls()), 1)
        self.poll(12760.0 + 2700)
        self.assertEqual(len(self.stalls()), 2, "an earlier stall's line on the same mark does not silence this one")

    def test_the_told_turn_is_still_answered_when_it_returns(self) -> None:
        self.poll(10000.0)
        self.poll(10000.0 + 2700)
        self.assertEqual(len(self.stalls()), 1)
        self.state = "EXITED(0)"
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        self.assertIn("request answered", self.poll(10000.0 + 2730))
        with open(os.path.join(self.wavedir, "logs", "drive.stall")) as f:
            self.assertEqual(json.load(f)["rows"], {}, "a turn that is not running drops its clock")

    # --- THE OWN HOLD (ludics#1745) ---------------------------------------------------------------

    def hold(self, **fields: Any) -> None:
        self.holds = [{"pid": 4242, "own": "/w/t42", "taken": 10000.0 + 31 * 60, **fields}]

    def test_a_confirmed_hold_of_its_checkout_holds_the_line_off_to_its_own_bound(self) -> None:
        # The queue-to-run transition (#1713's fourth checkpoint): queued until minute 31, then held.
        self.poll(10000.0)
        self.poll(10000.0 + 29 * 60)
        self.hold()
        self.poll(10000.0 + 2700)  # due at 45m, 14m into its own batch
        self.assertEqual(self.stalls(), [])
        self.assertEqual(self.slot_reads, 1)
        self.poll(10000.0 + 31 * 60 + 2699)
        self.assertEqual(self.stalls(), [], "read again each poll while it explains")
        self.poll(10000.0 + 31 * 60 + 2700)  # its hold reaches the bound: a runaway in its own slot
        [said] = self.stalls()
        self.assertIn("its checkout's batch in slot 1 is past 45m of its hold", said)

    def test_any_other_hold_or_an_unread_listing_is_told_at_the_bound(self) -> None:
        cases: dict[str, Callable[[], None]] = {
            "another checkout's": lambda: self.hold(own="/w/t43"),
            "an unconfirmed record": lambda: self.hold(verdict="unconfirmed"),
            "a record with no own_checkout": lambda: self.hold(own=None),
            "a trailing separator is the same checkout": lambda: self.hold(own="/w/t42/"),
            "an unread listing": lambda: setattr(self, "slots_read", False),
        }
        for what, arrange in cases.items():
            with self.subTest(what):
                self.fresh()
                self.holds, self.slots_read = [], True
                arrange()
                self.poll(10000.0)
                self.poll(10000.0 + 2700)
                told = self.stalls()
                if what.startswith("a trailing"):
                    self.assertEqual(told, [])
                    continue
                self.assertEqual(len(told), 1)
                if what == "an unread listing":
                    self.assertIn("the box's slots did not read, so a slot batch of its checkout is unchecked", told[0])
                else:
                    self.assertIn("no confirmed slot hold of its checkout", told[0])

    def test_a_worker_that_moved_before_its_slot_read_is_not_told_on_the_earlier_read(self) -> None:
        self.poll(10000.0)
        self.moved_on_slots = 1  # its batch ended and the stream moved between the two reads
        self.poll(10000.0 + 2700)
        self.assertEqual((self.stalls(), self.slot_reads), ([], 1))
        self.moved_on_slots = 0
        self.poll(10000.0 + 2730)
        self.assertEqual(self.stalls(), [], "the move starts a new interval")

    def test_a_deadline_bearing_hold_explains_the_quiet_while_its_deadline_has_time_left(self) -> None:
        self.hold(taken=10000.0, deadline=7200, left=600)
        self.poll(10000.0)
        self.poll(10000.0 + 5000)
        self.assertEqual(self.stalls(), [], "past the bound, inside its approved --deadline")
        self.hold(taken=10000.0, deadline=7200, left=0)
        self.poll(10000.0 + 7230)
        [said] = self.stalls()
        self.assertIn("its checkout's batch in slot 1 is past its --deadline", said)

    # --- THE CPU-BOUND CHILD (ludics#1745) ----------------------------------------------------------

    def polls(self, start: float, end: float, step: float = 30.0) -> None:
        at = start
        while at <= end:
            self.poll(at)
            at += step

    def test_a_cpu_bound_child_outside_any_slot_is_told_at_the_shorter_bound(self) -> None:
        for ps in ("linux", "macos"):
            with self.subTest(ps=ps):
                self.fresh()
                self.ps = ps
                self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
                self.polls(30000.0, 30000.0 + 870)
                self.poll(30000.0 + 899)  # a short final interval that shows the share extends the streak
                self.assertEqual(self.stalls(), [])
                self.poll(30000.0 + 900)
                [said] = self.stalls()
                self.assertIn("for 15m; pid 1001 ('invargent -x') has used 100% of a CPU for 15m outside any slot"
                              " (no confirmed slot holder is its ancestor)", said)
                self.polls(30000.0 + 930, 30000.0 + 2730, 300.0)
                self.assertEqual(len(self.stalls()), 1, "the hour adds no second line")

    def test_a_child_that_idled_after_its_last_judged_sample_is_not_carried_to_the_bound(self) -> None:
        # --once reads at 0, 885 and 900: the 15 s interval is not judged, and credits nothing.
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 0.8, "until": 30885.0}]
        for at in (30000.0, 30885.0, 30900.0, 30915.0):
            self.poll(at)
        self.assertEqual(self.stalls(), [])

    def test_a_child_that_ended_with_its_slot_before_the_deciding_read_is_not_told(self) -> None:
        self.procs = [{"pid": 4242, "ppid": 900, "rate": 0.0}, {"pid": 4243, "ppid": 4242, "rate": 1.0}]
        self.hold(taken=30000.0)
        self.polls(30000.0, 30000.0 + 870)

        def batch_ends() -> None:  # the command and its wrapper end; the MARK does not move
            self.procs, self.holds = [], []

        self.between = batch_ends
        self.poll(30000.0 + 900)
        self.assertEqual((self.stalls(), self.slot_reads), ([], 1))

    def test_the_deciding_read_s_movement_restarts_the_clock(self) -> None:
        def dirty_for_a_moment() -> None:
            self.dirty = 3

        def stream_rewritten() -> None:  # a write that leaves the event count as it was
            self.last_event = self.clock

        for what, between, after in (("a scratch file made between the reads", dirty_for_a_moment, lambda: setattr(self, "dirty", 2)),
                                     ("a stream write with no new event", stream_rewritten, lambda: None)):
            with self.subTest(what):
                self.fresh()
                self.dirty, self.last_event, self.between = 2, 0.0, None
                self.poll(10000.0)
                self.between = between
                self.poll(12700.0)
                self.between = None
                after()
                self.poll(12730.0)
                self.assertEqual(self.stalls(), [], "neither read is told on the earlier quiet")
                self.poll(12730.0 + 2700)
                self.assertEqual(len(self.stalls()), 1)

    def test_an_idle_child_or_a_busy_one_in_a_slot_waits_for_the_hour(self) -> None:
        cases: dict[str, list[dict[str, Any]]] = {
            "an idle child": [{"pid": 1001, "ppid": 900, "rate": 0.01}],
            "a child at half a CPU": [{"pid": 1001, "ppid": 900, "rate": 0.5}],
            "a busy grandchild of a confirmed holder": [{"pid": 4242, "ppid": 900, "rate": 0.0},
                                                        {"pid": 4243, "ppid": 4242, "rate": 1.0},
                                                        {"pid": 4244, "ppid": 4243, "rate": 1.0}],
        }
        for what, procs in cases.items():
            with self.subTest(what):
                self.fresh()
                self.procs, self.holds = procs, []
                if what.startswith("a busy grandchild"):
                    self.hold(own="/w/t43", taken=30000.0)  # any checkout's holder rules its subtree out
                self.polls(30000.0, 30000.0 + 2670)
                self.assertEqual(self.stalls(), [])
                self.poll(30000.0 + 2700)
                self.assertEqual(len(self.stalls()), 1)

    def test_a_busy_sibling_outside_the_slot_is_told(self) -> None:
        self.procs = [{"pid": 4242, "ppid": 900, "rate": 0.0}, {"pid": 4243, "ppid": 4242, "rate": 1.0},
                      {"pid": 1003, "ppid": 900, "rate": 1.0, "args": "cargo build"}]
        self.hold(taken=30000.0)
        self.polls(30000.0, 30000.0 + 900)
        [said] = self.stalls()
        self.assertIn("pid 1003 ('cargo build') has used 100% of a CPU", said)

    def test_unread_slots_rule_no_busy_child_out(self) -> None:
        self.procs = [{"pid": 4242, "ppid": 900, "rate": 0.0}, {"pid": 4243, "ppid": 4242, "rate": 1.0}]
        self.slots_read = False
        self.polls(30000.0, 30000.0 + 900)
        [said] = self.stalls()
        self.assertIn("pid 4243", said)
        self.assertIn("the box's slots did not read, so none was ruled out", said)

    def test_a_reused_pid_or_a_time_that_went_down_starts_the_streak_afresh(self) -> None:
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        self.polls(30000.0, 30000.0 + 600)
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0, "start": "Sun Dec 13 16:06:24 2026"}]  # another process
        self.polls(30000.0 + 630, 30000.0 + 630 + 870)
        self.assertEqual(self.stalls(), [])
        self.polls(30000.0 + 630 + 900, 30000.0 + 630 + 900)
        self.assertEqual(len(self.stalls()), 1)
        sample = {"at": 10.0, "procs": {"1 x": {"cpu": 50.0, "at": 10.0, "since": 0.0, "from": 0.0}}}
        tree = stalltree.Tree((stalltree.Proc(1, 900, 40.0, "x", "a"),))
        stepped = stalltree.busy_step(sample, tree, 40.0)
        assert stepped is not None
        self.assertIsNone(stepped["procs"]["1 x"]["since"], "a CPU time that went down is a new streak")

    def test_a_registry_wait_holds_the_shorter_bound_off_too(self) -> None:
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        self.suspended()
        self.polls(30000.0, 30000.0 + 1200)
        self.assertEqual(self.stalls(), [])
        self.assertEqual(self.slot_reads, 0, "the registry explains it: no slot read")

    def test_an_unread_tree_never_postpones_the_hour(self) -> None:
        self.tree_read = False
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        self.polls(30000.0, 30000.0 + 2670, 300.0)
        self.assertEqual(self.stalls(), [])
        self.poll(30000.0 + 2700)
        [said] = self.stalls()
        self.assertIn("no confirmed slot hold of its checkout", said)

    def test_a_busy_child_needs_the_stall_s_quiet(self) -> None:
        self.procs = [{"pid": 1001, "ppid": 900, "rate": 1.0}]
        for at in range(30000, 30000 + 1800, 30):
            self.events += 1  # the stream moves every poll: no stall interval stands
            self.poll(float(at))
        self.assertEqual(self.stalls(), [])

    def test_cli_stall_seconds_sets_the_bound_and_is_validated(self) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, cli_stall_seconds=900), f)
        self.poll(10000.0)
        self.last_event = 10000.0
        self.poll(10000.0 + 899)
        self.assertEqual(self.stalls(), [])
        self.poll(10000.0 + 900)
        self.assertEqual(len(self.stalls()), 1)
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir)).cli_stall, 3600, "the default: an hour")
        for bad in (0, -5, True, 899.5, "900", 600, 899):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "cli_stall_seconds must be a whole number of seconds, at least 900"):
                wave.parse_wave(self.path, wave_data(self.dir, cli_stall_seconds=bad))
            with self.subTest(bad=bad, key="cli_cpu_stall_seconds"), self.assertRaisesRegex(
                    ValueError, "cli_cpu_stall_seconds must be a whole number of seconds, at least 900"):
                wave.parse_wave(self.path, wave_data(self.dir, cli_cpu_stall_seconds=bad))
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir)).cli_cpu_stall, 900, "the shorter default: 15 minutes")
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir, cli_cpu_stall_seconds=1800)).cli_cpu_stall, 1800)

    def test_the_window_attention_key(self) -> None:
        self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir)).window_attention, 1800, "the default: 30 minutes")
        for good in (1, 7200, registry.WINDOW_DEADLINE_MAX):
            self.assertEqual(wave.parse_wave(self.path, wave_data(self.dir, window_attention_seconds=good)).window_attention, good)
        for bad in (0, -1, True, 1800.0, "1800", None, registry.WINDOW_DEADLINE_MAX + 1):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "window_attention_seconds must be a whole number"):
                wave.parse_wave(self.path, wave_data(self.dir, window_attention_seconds=bad))


class Places(WaveDirCase):
    """THE PLACEMENT's facts (ludics#1694): the wave file's ``places`` and the project's
    ``.github/fleet-placement`` at origin/<MAIN>."""

    def test_places_resolve_each_boxs_one_clone(self) -> None:
        good = wave_data("/tmp/x")
        parsed = wave.parse_wave("/tmp/x/wave.json", {**good, "places": {
            "gpu-box": {"needs": ["cc", "cuda"]}, "mac": {"needs": ["cc"]},
            "minix": {"needs": ["cc"], "checkout": "/srv/m/"}, "rog": {"needs": ["cc"], "checkout": "/tmp/x/repo"}}})
        self.assertEqual({box: (p.needs, p.checkout) for box, p in parsed.places.items()},
                         {"gpu-box": (("cc", "cuda"), "/home/u/repo"), "mac": (("cc",), "/tmp/x/repo"),
                          "minix": (("cc",), "/srv/m"), "rog": (("cc",), "/tmp/x/repo")})
        cases: list[tuple[dict[str, Any], str]] = [({"minix": {"needs": ["cc"]}}, "places.minix.checkout is required"),
                             ({"gpu-box": {"needs": ["cc"], "checkout": "/other"}}, "names two clones for gpu-box"),
                             ({"mac": {"needs": ["cc"], "checkout": "/other"}}, "names two clones for mac"),
                             ({"minix": {"needs": [], "checkout": "/m"}}, "non-empty list of need names"),
                             ({"minix": {"needs": ["c c"], "checkout": "/m"}}, "non-empty list of need names"),
                             ({"minix": {"needs": ["cc", "cc"], "checkout": "/m"}}, "names a need twice"),
                             ({"minix": {"needs": ["cc"], "checkout": "/m", "order": 1}}, "unknown key(s) order"),
                             ({"minix": {"needs": ["cc"], "checkout": "/srv/./m"}}, "is not spelled canonically"),
                             ({"minix": {"needs": ["cc"], "checkout": "//srv/m"}}, "is not spelled canonically")]
        for places, word in cases:
            with self.subTest(word):
                with self.assertRaises(ValueError) as caught:
                    wave.parse_wave("/tmp/x/wave.json", {**good, "places": places})
                self.assertIn(word, str(caught.exception))

    def commit(self, text: str | None, *, push: bool = True, mode: str = "file") -> None:
        repo = os.path.join(self.dir, "repo")
        target = os.path.join(repo, ".github", "fleet-placement")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if mode == "link":
            os.symlink("elsewhere", target)
        else:
            with open(target, "w", newline="") as f:
                f.write(text or "")
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "order")
        if push:
            git("-C", repo, "push", "-q", "origin", "main")

    def order(self) -> placement.Order:
        return placement.project_order(os.path.join(self.dir, "repo"), "main")

    def test_the_project_order_is_read_at_origin_main_alone(self) -> None:
        absent = self.order()
        self.assertEqual((absent.needs, absent.problem), ({}, ""))
        self.assertIn("no .github/fleet-placement at origin/main", absent.source)
        self.commit("# OCANNL's full cc suite: tuf last\n\n  need cc-full rog minix mac-studio tuf\nneed cuda rog\n")
        self.assertEqual(self.order().needs, {"cc-full": ["rog", "minix", "mac-studio", "tuf"], "cuda": ["rog"]})
        self.commit("need cc-full tuf rog\n", push=False)  # a branch's edit: never read
        self.assertEqual(self.order().needs["cc-full"], ["rog", "minix", "mac-studio", "tuf"])
        self.assertIn("name no MAIN", placement.project_order(os.path.join(self.dir, "repo"), "").problem)

    def test_a_malformed_order_is_a_problem_never_an_absent_file(self) -> None:
        for text, word in (("need cc\n", "line 1 is not `need <name> <box>...`"),
                           ("prefer cc rog\n", "line 1 is not"),
                           ("need cc rog # tuf last\n", "line 1 is not"),
                           ("need cc rog\nneed cc tuf\n", "line 2 names need cc a second time"),
                           ("need cc rog rog\n", "names a box twice"),
                           ("need cc rog\r\n", "a NUL or CR byte"),
                           ("\u00a0\n", "line 1 is not"), ("need\u00a0cc rog\n", "line 1 is not")):
            with self.subTest(text=text):
                got = placement.parse_order(text, "the file")
                self.assertEqual(got.needs, {})
                self.assertIn(word, got.problem)
        self.commit(None, mode="link")
        self.assertIn("is no regular file (mode 120000", self.order().problem)

    def test_a_placed_worktree_index_skips_every_spelling_of_a_held_one(self) -> None:
        held = [{"state": "running", "checkout": "/srv/r-placed/root-w869-1/", "request": {"execution_host": "rog"}},
                {"state": "launching", "checkout": "/SRV/r-placed/root-w869-2", "request": {"execution_host": "rog"}},
                {"state": "concluded", "checkout": "/srv/r-placed/root-w869-3", "request": {"execution_host": "rog"}},
                {"state": "running", "checkout": "/srv/r-placed/root-w869-3", "request": {"execution_host": "tuf"}}]
        self.assertEqual(placement.worktree_index(held, "rog", "/srv/r", "/root/w869", []), 3)
        self.assertEqual(placement.placed_worktree("/srv/r/", "/root/w869", 3), "/srv/r-placed/root-w869-3")

    def test_candidates_rank_the_eligible_boxes_by_the_order_then_the_roster(self) -> None:
        places = {"mac": ("metal",), "rog": ("cc", "cuda"), "minix": ("cc",), "tuf": ("cc",), "off": ("cc",)}
        order = placement.Order({"cc": ["tuf", "off", "elsewhere", "minix"]})
        roster = ["mac", "rog", "minix", "tuf"]
        self.assertEqual(placement.candidates("cc", places, order, roster), ["tuf", "minix", "rog"])
        self.assertEqual(placement.candidates("cc", places, placement.Order(), roster), ["rog", "minix", "tuf"])
        self.assertEqual(placement.candidates("cc", places, order, roster, skip=["tuf"], within=["tuf", "rog"]), ["rog"])
        self.assertEqual(placement.candidates("hip", places, order, roster), [])


class DrivePlacement(DriveCase):
    """THE PLACEMENT through the driver (ludics#1694): its fake ``execution assign`` runs the real
    ``cmd_assign``, so one tick shows what the worker, the board and the registry are told."""

    ROSTER = "mac rog minix tuf"

    def setUp(self) -> None:
        super().setUp()
        repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(repo, ".github"))
        with open(os.path.join(repo, ".github", "fleet-placement"), "w") as f:
            f.write("need cc minix rog tuf\n")  # the project ranks minix before rog, against the roster
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "order")
        git("-C", repo, "push", "-q", "origin", "main")
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"}, places={
                "mac": {"needs": ["metal"]}, "rog": {"needs": ["cc"], "checkout": "/srv/rog/r"},
                "minix": {"needs": ["cc"], "checkout": "/srv/minix/r"}, "tuf": {"needs": ["cc"], "checkout": "/srv/tuf/r"}}), f)
        os.makedirs(os.path.join(self.wavedir, "reserve"), exist_ok=True)
        with open(os.path.join(self.wavedir, "reserve", "t42-base.json"), "w") as f:
            json.dump({"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far", "repository": "o/staging",
                       "issue": "o/up#42"}, f)
        self.assign_cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": self.ROSTER})
        self.answers: dict[str, list[tuple[int, str]]] = {}
        self.payloads: list[dict[str, Any]] = []
        self.placements: list[tuple[str, str, str, str]] = []
        self.asleep: set[str] = set()  # the boxes assign's probe finds not answering
        self.boards = os.path.join(self.dir, "board-store")
        with contextlib.redirect_stdout(io.StringIO()):
            boardstore.main(["-", self.boards, "set", "coord", json.dumps({"wave": "wv", "create": True, "new_row": True,
                             "task": "t42", "fields": [["worker", "w1-42"], ["exec_hosts", "far"]]})])

    def board_row(self) -> dict[str, Any]:
        with open(os.path.join(self.boards, "boards", "wv.json")) as f:
            return json.load(f)["tasks"][0]

    def step(self, _cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> assign.StepResult:
        self.payloads.append({**payload, "verb": verb[1]})
        rc, out = self.answers[payload["request_id"]].pop(0)
        return assign.StepResult(rc, out)

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] != ["execution", "assign"]:
            return super().execute(argv, timeout)
        self.calls.append(args)

        def place(_cfg: Config, wave_name: str, worker: str, host: str, checkout: str) -> int:
            self.placements.append((wave_name, worker, host, checkout))
            with contextlib.redirect_stdout(io.StringIO()):  # the shipped store, as assign's own write reaches it
                return boardstore.run(["-", self.boards, "placement", "coord", json.dumps(
                    {"wave": wave_name, "worker": worker, "host": host, "checkout": checkout})])

        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            return ("asleep", "no answer") if box in self.asleep else ("up", "")

        with (mock.patch.object(execution, "listing", return_value=Done(0, "[]")),
              mock.patch.object(assign, "record_placement", side_effect=place),
              mock.patch.object(assign, "probe", side_effect=reach)):
            return captured(lambda: assign.cmd_assign(self.assign_cfg, args[2:], call=self.step, resend=self.resend))

    @staticmethod
    def resend(_cfg: Config, _box: str, _name: str, _file: str) -> Done:
        return Done(0, "")

    def request(self, **fields: Any) -> str:
        block = {"request_id": "a", "execution_host": "tuf", "kind": "correctness", "requested_revision": "head-of:claude/w1-42",
                 "purpose": "owed full cc run", "runner": ["tools/test-run.sh", "run", "runtest"], "needs": "cc",
                 "clone": "/srv/tuf/r", "checkout": "/srv/tuf/r-worktrees/w1-42", **fields}
        block = {key: value for key, value in block.items() if value is not None}  # None: the field left out
        return f"Owed run.\nEXECUTION_REQUEST\n{json.dumps(block)}\nEND_EXECUTION_REQUEST\n"

    def test_a_full_box_is_placed_in_the_same_tick_and_its_result_concluded_by_the_placed_id(self) -> None:
        """Done when (ludics#1694), on the driver's fakes: one tick, one assignment, the board and the message
        naming the second box; then the worker's result for the placed id is concluded as any is."""
        self.message = self.request()
        self.answers = {"a": [(registry.ASSIGN_CAPACITY, "")], "a.on-minix": [(registry.ASSIGN_CAPACITY, "")],
                        "a.on-rog": [(0, json.dumps({"resolved_revision": C}))]}
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual([c[:2] for c in self.calls], [["log", "far"], ["execution", "assign"]])
            self.assertIn("--wave", self.calls[1])
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md") as f:
                sent = f.read()
            self.assertIn("EXECUTION_ASSIGNED a.on-rog\n", sent)
            self.assertIn(f"--request a.on-rog --rev {C} --checkout /srv/rog/r --worktree /srv/rog/r-placed/w1-42-1", sent)
            self.assertIn("placed: rog (request a; full: tuf minix)", sent)
            row = self.board_row()
            self.assertEqual((row["placements"], row["fields"]["exec_hosts"]),
                             ([{"box": "rog", "path": "/srv/rog/r-placed/w1-42-1"}], "far,rog"), "persisted, the row's own")
            self.assertEqual([(p["request_id"], p["execution_host"], p.get("placed_for")) for p in self.payloads],
                             [("a", "tuf", None), ("a.on-minix", "minix", "a"), ("a.on-rog", "rog", "a")])
            self.assertIn("DRIVE t42 turn 0: request answered", out)
            self.resumes = 1
            self.message = 'Passed.\nEXECUTION_RESULT {"request_id":"a.on-rog","run":"/runs/7","exit":0,"observed_sha":"' + C + '"}\n'
            self.out["execution conclude --from-run"] = '{"request_id": "a.on-rog", "verdict": "pass"}'
            self.assertEqual(self.once()[0], 0)
            self.assertIn(["execution", "conclude", "--from-run", "/runs/7", "--request", "a.on-rog", "--sha", C], self.calls)
        self.assertEqual(self.ledger(), [(0, "request", "answered"), (1, "result", "answered")])

    def test_a_map_that_fails_after_an_alternates_wake_makes_no_turn_final(self) -> None:
        """ludics#1743, the real assign on fake steps: tuf (named) and minix full, rog asleep, so its status marks rog an
        alternate and the driver wakes it. rog's wake fails, and then no endpoint map reads: a step asked then would
        answer ACTION REQUIRED, as ``execution run`` does, and end the turn, so none is. Once it reads, tuf takes the run."""
        self.cfg = load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": self.ROSTER})
        self.message, self.asleep = self.request(), {"rog"}
        full, real = (registry.ASSIGN_CAPACITY, ""), self.step
        self.answers = {"a": [full, (0, json.dumps({"resolved_revision": C}))], "a.on-minix": [full]}

        def run(cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> assign.StepResult:
            if execution.endpoint_map(cfg) is None:
                return assign.StepResult(registry.ASSIGN_ACTION_REQUIRED, "", "FLEET_BOXES cannot be checked")
            return real(cfg, verb, payload)

        with self.world(), mock.patch.object(self, "step", side_effect=run):
            self.assertIn("request waking: rog does not answer: waking it once", self.once()[1])
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=1\n"
            self.assertIn("request retry: the wake of rog did not bring it up", self.once()[1])
            self.asleep = set()
            with mock.patch.object(execution, "endpoint_map", return_value=None):
                self.assertIn("nothing is assigned or woken (try 1 of 6)", self.once()[1])
            self.assertEqual([p["request_id"] for p in self.payloads], ["a", "a.on-minix"], "no step asked without a map")
            self.clock += wavedrive.RETRY
            self.assertIn("request answered: assigned and resumed", self.once()[1])
        self.assertEqual([p["request_id"] for p in self.payloads], ["a", "a.on-minix", "a"])
        self.assertEqual(self.attention(), [])

    def test_a_measurement_refused_on_its_box_is_retried_there_and_never_moved(self) -> None:
        """Done when (ludics#1694): a free eligible box beside it changes nothing for a measurement."""
        self.message = self.request(kind="measurement", needs=None)
        self.answers = {"a": [(1, ""), (1, "")]}
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.clock += wavedrive.RETRY + 1
            self.assertEqual(self.once()[0], 0)
        self.assertEqual([(p["request_id"], p["execution_host"], p["verb"]) for p in self.payloads],
                         [("a", "tuf", "window"), ("a", "tuf", "window")])
        self.assertEqual(self.placements, [])
        self.assertEqual(self.ledger(), [(0, "request", "retry"), (0, "request", "retry")])

    def test_a_box_less_request_is_placed_in_the_projects_order(self) -> None:
        """Done when, widened: two free eligible boxes, and the project's order (minix first) beats the roster's (rog)."""
        self.message = self.request(execution_host=None, clone=None, checkout=None)
        self.answers = {"a.on-minix": [(0, json.dumps({"resolved_revision": C}))], "a.on-rog": [(0, json.dumps({"resolved_revision": C}))]}
        with self.world():
            self.assertEqual(self.once()[0], 0)
        self.assertEqual([p["request_id"] for p in self.payloads], ["a.on-minix"])
        self.assertEqual(self.board_row()["placements"], [{"box": "minix", "path": "/srv/minix/r-placed/w1-42-1"}])


class DriveClaude(DriveCase):
    """wave drive and a Claude CLI worker: one process, many turns, each named by its results= count."""

    REQUEST = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
    IDLE = "IDLE far/w1-42 success is_error=false turns=3 x | awaiting input: `unstick --message` continues it\n"

    def setUp(self) -> None:
        super().setUp()
        self.rows = [row("t42", kind="claude")]
        self.state, self.results, self.message = "IDLE", 1, self.REQUEST
        self.out = {"attach": self.IDLE, "execution assign": "EXECUTION_ASSIGNED x\n"}

    def tagged(self) -> list[tuple[int, str, str, str]]:
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            return [(e["turn"], e.get("count", "-"), e["kind"], e["status"]) for e in map(json.loads, f)]

    def test_two_turns_of_one_process_are_each_answered_once(self) -> None:
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"],
                                          ["execution", "assign", f"{self.wavedir}/reserve/t42-base.json", f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.md",
                                           "--wave", self.path, "--message", f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.assigned.md", "--unstick", "far", "w1-42",
                                           "--status", f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.assign-status.json"]])
            self.assertIn("DRIVE t42 turn 1: request answered", out)
            self.assertEqual(self.status_reads, 2, "the status is read again around the message")
            self.assertEqual((self.once()[1], self.calls), ("", []), "an idle worker whose turn was answered is not read again")
            self.state = "RUNNING"  # the answer was appended: the same process works, resumes and results unmoved
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.state, self.results, self.message = "IDLE", 2, f"REVIEW_REQUEST 7 {A}\n"
            out = self.once()[1]
            self.assertIn("DRIVE t42 turn 2: review reviewing", out)
            self.assertEqual(self.calls[0], ["log", "far", "w1-42", "--last-result"])
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["bg-run.sh"]), "the review is collected, not read again")
        self.assertEqual(self.resumes, 0)
        self.assertEqual(self.tagged()[:2], [(1, "results", "request", "answered"), (2, "results", "review", "reviewing")])

    def test_what_the_status_line_does_not_show_is_the_next_ticks(self) -> None:
        with self.world():
            for results, unread, why in (("?", 0, "an unreadable count"), (1, 1, "a message not echoed yet")):
                self.results, self.unread = results, unread
                self.assertEqual((self.once()[1], self.calls), ("", []), why)
            self.unread, self.out["status"] = 0, self.status_line().replace(" results=1", "")
            self.assertEqual((self.once()[1], self.calls), ("", []), "a Claude line with no results= names no turn")
            self.out["status"] = "EXITED(0) far/w1-42 something STATUS does not read\n"
            self.assertEqual((self.once()[1], self.calls), ("", []), "nor does a line STATUS cannot read: no guessed turn 0")
            del self.out["status"]
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1])
        self.assertFalse(self.attention())

    def test_a_reading_the_re_read_does_not_confirm_is_the_next_ticks(self) -> None:
        with self.world():
            for second, why in ((self.status_line(results=2), "a turn ended between the reads"),
                                (self.status_line(state="RUNNING"), "the worker began a turn of its own between the reads"),
                                (self.status_line().replace("unread=0", "unread=1"), "a message arrived between the reads"),
                                (self.status_line().replace("turn=ended", "turn=working"),
                                 "a turn began after the far side read IDLE: its later fields show it")):
                self.statuses = [self.status_line(), second]
                self.once()
                self.assertEqual([c[0] for c in self.calls], ["log"], why)
                self.assertFalse(os.path.exists(f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.md"), "no message is kept for an unconfirmed turn")
            self.results = 2
            self.assertIn("DRIVE t42 turn 2: request answered", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual(self.tagged(), [(2, "results", "request", "answered")])

    def test_a_turn_that_died_with_no_result_is_attention_once(self) -> None:
        with self.world():
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1])
            self.state = "ORPHANED"
            out = self.once()[1]
            self.assertIn("the worker is ORPHANED on far after turn 1 was answered, and no turn has ended since: its CLI outlived"
                          " its tmux session", out)
            self.assertIn("`unstick --kill`", out)
            self.session, self.state = "0199-c", "IDLE"  # the same story in another session, for the states that died
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1])
            for state in ("EXITED(1)", "VANISHED"):
                self.state = state
                out = self.once()[1]
                if state == "EXITED(1)":
                    self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: the worker is {state} on far after turn 1 was answered", out)
                else:
                    self.assertEqual(out, "", "told once")
                self.assertEqual(self.calls, [])
            # A worker that died at startup has written no result: its turn 0, read and handed up as any failed turn.
            self.session, self.results, self.state = "0199-b", 0, "EXITED(1)"
            self.rc["attach"], self.out["attach"] = 1, "FAILED far/w1-42 exit=1 no terminal event in the stream\n"
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the turn did not complete", self.once()[1])
        self.assertEqual(self.tagged(), [(1, "results", "request", "answered"), (1, "results", "state", "attention"),
                                         (1, "results", "request", "answered"), (1, "results", "state", "attention"),
                                         (0, "results", "turn", "attention")])
        self.assertEqual(len(self.attention()), 3)

    def test_a_relaunch_counts_from_zero_and_a_codex_line_is_no_claude_turn(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"))
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:  # a Codex turn 1 of the same task, worker, session
            f.write(json.dumps({"task": "t42", "worker": "w1-42", "session": "0199-a", "turn": 1, "kind": "request", "status": "answered"}) + "\n")
        with self.world():
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1], "the untagged line is a Codex turn's")
            self.session = "0199-b"  # launch --replace: a new session, its stream emptied
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1], "the replacement's turn 1 is its own")
            self.assertEqual((self.once()[1], self.calls), ("", []))

    def test_a_review_the_count_moved_past_is_still_collected_and_the_newer_turn_handed_up(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.assertIn("DRIVE t42 turn 1: review reviewing", self.once()[1])
            # A turn the worker began on its own (a ScheduleWakeup) ended while the review runs.
            self.results, self.message = 2, "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.statuses = [self.status_line(), self.status_line(results=3)]
            self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["log"]), "a message the re-read does not confirm is not kept")
            out = self.once()[1]
            kept = f"{self.wavedir}/msgs/t42.w1-42.0199-a.2.md"
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: turn 2 ended while the review turn 1 asked for still runs: the review's answer"
                          f" is still sent; turn 2's message is kept, and is yours ({kept})", out)
            with open(kept) as f:
                self.assertEqual(f.read(), self.message, "kept before the review's answer can move the worker on")
            self.assertEqual([c[0] for c in self.calls], ["log", "bg-run.sh"], "the review is still collected, the newer turn not answered")
            self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["bg-run.sh"]), "told once")
            message = f"{self.wavedir}/reviews/7-at-open-{A[:12]}.message.md"
            os.makedirs(self.runs, exist_ok=True)
            with open(os.path.join(self.runs, "log"), "w") as f:
                f.write(f"WAVE REVIEW t42: o/staging#7 at-open at {A[:8]}: verdict=x blocking=0 suggestions=0 decision=merge"
                        f" comment=https://x/1 message={message}\n")
            del self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"]
            self.assertIn(f"DRIVE t42 turn 1: review answered: decision=merge, resumed with {message}", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual(self.tagged(), [(1, "results", "review", "reviewing"), (2, "results", "turn", "attention"),
                                         (1, "results", "review", "answered")])

    def test_a_restarted_driver_answers_nothing_twice(self) -> None:
        real = wavedrive.append_line

        def dying(path: str, record: dict[str, Any]) -> None:
            if path.endswith("drive.jsonl"):
                raise KeyboardInterrupt  # killed after the answer was appended, before its ledger line
            real(path, record)

        with self.world():
            with mock.patch.object(wavedrive, "append_line", side_effect=dying), self.assertRaises(KeyboardInterrupt):
                self.once()
            self.unread = 1  # the answer is on the worker's input, not echoed yet
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.state, self.unread = "RUNNING", 0
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.state, self.results = "IDLE", 2
            self.assertIn("DRIVE t42 turn 2: request answered", self.once()[1])
        self.assertEqual(self.tagged(), [(2, "results", "request", "answered")])


class DrivePaired(DriveCase):
    """PAIRED PLANNING (wavedrive.py's header): a CLI worker's PLAN_READY saved, its peer run waited on and
    relayed, and in paired+critique the reconciled plan critiqued; what no rule answers stays attention."""

    PLAN = "My plan.\nPLAN_READY\n## Approach\nA.\n## Verification\nEXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\nEND_PLAN_READY\n"
    RECONCILED = "Reconciled.\nPLAN_READY\n## Approach\nA, with the peer's B.\n## From the second plan\nB.\nEND_PLAN_READY\n"
    WAIT_EXIT = {"rc=": 0, "RUNNING": 3, "STARTING": 4, "DIED": 5, "STOPPED": 7}

    def setUp(self) -> None:
        super().setUp()
        self.plans = os.path.join(self.dir, "state", "plans", "wv-42")
        self.plan_run, self.critique_run = (os.path.join(self.plans, "runs", f"run-{n}") for n in (1, 2))
        for run in (self.plan_run, self.critique_run):
            os.makedirs(run)
            with open(os.path.join(run, "log"), "w") as f:
                f.write("".join(f"log line {n}\n" for n in range(12)))
        self.mark("plan-run", self.plan_run + "\n")  # what peer-plan.sh start left at the launch
        self.rows = [row("t42", planning="paired", plan_dir=self.plans)]
        self.message = self.PLAN
        self.verdicts = {self.plan_run: "RUNNING", self.critique_run: "RUNNING"}
        self.stop_rc = 0
        self.refusal = "peer-plan.sh: the plan does not read here\nand a second line it adds\n"

    def mark(self, name: str, text: str) -> None:
        with open(os.path.join(self.plans, name), "w") as f:
            f.write(text)

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        tool, args = os.path.basename(argv[0]), list(argv[1:])
        if tool == "peer-plan.sh":
            # Each verb leaves what peer-plan.sh leaves (plan.py), so the driver reads its records as they would be.
            self.calls.append([tool, *args])
            verb, d = args[0], args[1]
            if self.rc.get(f"peer-plan.sh {verb}", 0):
                return self.rc[f"peer-plan.sh {verb}"], "", self.refusal
            if verb == "save-plan":
                source = args[args.index("--from-file") + 1]
                with open(source) as f:
                    self.mark("reconciled-plan.md" if "--reconciled" in args else "claude-plan.md", f.read())
                if "--reconciled" not in args:
                    self.mark("claude-plan.from", json.dumps({"file": os.path.realpath(source), "sha256": "0" * 64}) + "\n")
            elif verb == "critique":
                self.mark("critique-run", self.critique_run + "\n")
                return 0, self.critique_run + "\n", ""
            return 0, f"{verb} {d}\n", ""
        if tool == "bg-run.sh" and args[0] in ("wait", "stop") and args[1] in self.verdicts:
            self.calls.append([tool, *args])
            if args[0] == "stop":
                if self.verdicts[args[1]].startswith("STARTING"):
                    return 1, "NOT RUNNING: STARTING\n", ""  # bg-run.sh stop leaves a run with no pid alone
                if self.stop_rc == 0:
                    self.verdicts[args[1]] = "STOPPED"
                return self.stop_rc, "STOPPED x\n" if self.stop_rc == 0 else "NOT RUNNING: rc=0\n", ""
            line = self.verdicts[args[1]]
            return self.WAIT_EXIT["rc=" if line.startswith("rc=") else line], line + "\n", ""
        return super().execute(argv, timeout)

    def peer(self) -> list[list[str]]:
        return [c[:2] + [a for a in c[3:]] for c in self.calls if c[0] in ("peer-plan.sh", "unstick") or c[:2] == ["bg-run.sh", "stop"]]

    def sent(self) -> list[str]:
        out: list[str] = []
        for c in self.calls:
            if c[0] == "unstick":
                with open(c[-1], newline="") as f:
                    out.append(f.read())
        return out

    def msg(self, turn: int) -> str:
        return os.path.join(self.wavedir, "msgs", f"t42.w1-42.0199-a.{turn}.md")

    def finish(self, run: str, name: str, text: str) -> None:
        self.mark(name, text)
        self.verdicts[run] = "rc=0"

    def test_paired_the_plan_is_saved_waited_on_relayed_and_the_planning_cleaned(self) -> None:
        with self.world():
            _, out = self.once()
            self.assertEqual(self.peer(), [["peer-plan.sh", "save-plan", "--from-file", self.msg(0)]])
            self.assertEqual(self.ledger(), [(0, "plan", "planning")])
            with open(os.path.join(self.plans, "claude-plan.md")) as f:
                self.assertEqual(f.read(), self.PLAN, "the saved final message is what save-plan reads")
            self.assertEqual((self.attention(), self.sent()), ([], []), "a planner still running is the next tick's")
            self.assertEqual(self.once()[1], "")
            self.assertEqual(self.calls, [["bg-run.sh", "wait", self.plan_run, "--within", "1"]] * 2,
                             "a later tick only reads the run: the sweep's read, then the turn's")
            self.finish(self.plan_run, "peer-plan.md", "## Peer plan\nUse `B`.\n")
            _, out = self.once()
            self.assertEqual(self.peer(), [["peer-plan.sh", "clean"], ["unstick", "far", "--expect-session", "0199-a", "--expect-resumes", "0",
                                                                       "--message", self.calls[-1][-1]]],
                             "paired: cleaned at its last stage, before the relay, which goes to the session and count read")
            self.assertEqual(self.sent(), ["PEER_PLAN\n\n## Peer plan\nUse `B`.\n"], "the peer plan verbatim, never a path")
            self.assertEqual(tally.classify(self.sent()[0])[0], "routine_answers", "a routine answer, counted by the unstick")
            self.assertEqual(self.ledger()[-1], (0, "plan", "answered"))
            self.assertIn("PEER_PLAN relayed from", out)
            self.assertEqual((self.attention(), self.once()[1], self.calls), ([], "", []), "answered once")

    def test_a_planner_done_before_the_handoff_is_relayed_in_the_same_tick(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
        self.assertEqual([c[1] for c in self.peer()], ["save-plan", "clean", "far"])
        self.assertEqual(self.ledger(), [(0, "plan", "planning"), (0, "plan", "relaying"), (0, "plan", "answered")])

    def test_paired_critique_relays_the_plan_then_critiques_the_reconciled_one(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "far"], "the worktree stays for the critic")
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.assertEqual(self.peer(), [
                ["peer-plan.sh", "save-plan", "--from-file", self.msg(1), "--reconciled"],
                ["peer-plan.sh", "critique", "--plan", os.path.join(self.plans, "reconciled-plan.md"), "--wave-file", self.path]])
            self.assertEqual(self.ledger()[-1], (1, "plan", "critiquing"))
            self.assertEqual((self.once()[1], [c[1] for c in self.calls]), ("", ["wait", "wait"]), "a running critic is waited on")
            self.finish(self.critique_run, "critique.md", "One error: C.\n")
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["clean", "far"])
            self.assertEqual(self.sent(), ["PEER_CRITIQUE\n\nOne error: C.\n"])
            self.assertEqual(tally.classify(self.sent()[0])[0], "routine_answers")
            self.assertEqual(self.attention(), [])
            self.resumes, self.message = 2, self.RECONCILED
            self.once()
            self.assertIn("one more PLAN_READY than paired+critique takes", self.attention()[-1])
            self.assertEqual(self.sent(), [], "a third plan is the coordinator's")

    def test_a_critique_already_started_is_adopted_never_started_twice(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.mark("critique-run", self.critique_run + "\n")  # a driver stopped after starting it, before its line
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
        self.assertEqual(self.peer(), [], "neither saved again nor critiqued again")
        self.assertEqual(self.ledger()[-1], (1, "plan", "critiquing"))

    def test_a_second_plan_in_paired_mode_and_unpaired_plans_are_attention(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.assertIn("one more PLAN_READY than paired takes", self.attention()[-1])
            self.assertEqual(self.peer(), [])
        for fields, why in (({}, "the board pairs no planning for the task (planning='', plan_dir='')"),
                            ({"planning": "paired", "plan_dir": "rel/dir"}, "plan_dir='rel/dir'"),
                            ({"planning": "paired", "plan_dir": os.path.join(self.dir, "elsewhere")}, "no peer planner run is recorded")):
            with self.subTest(fields=fields):
                self.rows = [row("t42", **fields)]
                self.session = f"0199-{len(why)}"  # a new session: a first plan again
                with self.world():
                    self.once()
                self.assertIn("a PLAN_READY the driver cannot pair: ", self.attention()[-1])
                self.assertIn(why, self.attention()[-1])
                self.assertEqual(self.peer(), [], "nothing saved, nothing sent")

    def test_a_gemini_workers_plans_are_paired_as_any_cli_workers(self) -> None:
        # #1754: since #1735 agy's step selection keeps an earlier step's handoff, so a Gemini worker's
        # PLAN_READY is the driver's: its first plan relayed, its reconciled plan critiqued.
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans, kind="gemini")]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "far"])
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
        self.assertEqual(self.attention(), [])

    def test_a_gemini_plan_beside_an_escalation_is_the_coordinators(self) -> None:
        # What log --last-result now keeps of a Gemini turn whose earlier step escalated (#1735).
        self.rows = [row("t42", planning="paired", plan_dir=self.plans, kind="gemini")]
        self.message = "PLAN_ESCALATION A or B? I recommend A.\n" + self.PLAN
        with self.world():
            self.once()
        self.assertIn("a PLAN_READY plan beside another marker (PLAN_ESCALATION)", self.attention()[-1])
        self.assertEqual(self.peer(), [], "nothing saved, nothing relayed")

    def test_a_stage_advances_only_on_a_plan_the_driver_saved(self) -> None:
        """A PLAN_READY with no planner run, or over a first plan saved from elsewhere, holds its stage."""
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        os.remove(os.path.join(self.plans, "plan-run"))
        with self.world():
            self.once()
            self.assertIn("no peer planner run is recorded", self.attention()[-1])
            self.assertIn("a PLAN_READY it sends next is read as its first plan again", self.attention()[-1])
            # The coordinator started the planner by hand and asked for the plan again: the first, again.
            self.mark("plan-run", self.plan_run + "\n")
            self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
            self.resumes = 1
            self.once()
            self.assertEqual(self.peer()[0], ["peer-plan.sh", "save-plan", "--from-file", self.msg(1)])
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
        # A first plan saved by hand (no ledger line of this driver's) is not overwritten by the next PLAN_READY.
        self.session = "0199-b"
        self.mark("claude-plan.from", json.dumps({"file": "/elsewhere/plan.md", "sha256": "0" * 64}) + "\n")
        with self.world():
            self.once()
        self.assertIn(f"{self.plans} already holds a first plan saved from /elsewhere/plan.md", self.attention()[-1])
        self.assertEqual(self.peer(), [], "nothing saved over it, nothing sent")

    def test_a_refused_save_or_critique_is_attention_quoting_its_first_line(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.rc["peer-plan.sh save-plan"] = 1
        with self.world():
            self.once()
            self.assertIn("peer-plan.sh save-plan refused (exit 1): peer-plan.sh: the plan does not read here; the worker waits for"
                          " PEER_PLAN", self.attention()[-1])
            self.assertNotIn("second line", self.attention()[-1])
            self.assertEqual(self.ledger(), [(0, "plan", "attention")])
            self.assertEqual(self.sent(), [])
            self.assertIn("a PLAN_READY it sends next is read as its first plan again", self.attention()[-1])
            # The coordinator asked for a resend: a refused save advances no stage.
            del self.rc["peer-plan.sh save-plan"]
            self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
            self.resumes = 1
            self.once()
            self.assertEqual(self.peer()[0], ["peer-plan.sh", "save-plan", "--from-file", self.msg(1)], "its first plan again")
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
            self.rc["peer-plan.sh critique"] = 1
            self.resumes, self.message = 2, self.RECONCILED
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
            self.assertIn("peer-plan.sh critique refused (exit 1): peer-plan.sh: the plan does not read here; the worker waits for"
                          " PEER_CRITIQUE", self.attention()[-1])
            self.assertEqual(self.sent(), [])
            # The coordinator cleared what refused (a live planner, stopped) and asked again: reconciled, again.
            del self.rc["peer-plan.sh critique"]
            self.resumes = 3
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
            self.assertEqual(self.ledger()[-1], (3, "plan", "critiquing"))

    def test_a_peer_run_that_gave_no_plan_is_attention_with_the_unavailable_message_ready(self) -> None:
        for verdict, output, said in (("rc=1", False, "ended rc=1"), ("DIED", False, "ended DIED"), ("STOPPED", False, "ended STOPPED"),
                                      ("rc=0", False, "ended rc=0 with no peer-plan.md"), ("rc=1", True, "ended rc=1")):
            with self.subTest(verdict=verdict, output=output):
                self.session = f"0199-{verdict}-{output}"
                for name in ("peer-plan.md", "claude-plan.md", "claude-plan.from"):
                    if os.path.exists(os.path.join(self.plans, name)):
                        os.remove(os.path.join(self.plans, name))
                if output:
                    self.mark("peer-plan.md", "a plan a failed run left\n")
                self.verdicts[self.plan_run] = verdict
                with self.world():
                    self.once()
                why = self.attention()[-1]
                self.assertIn(f"the peer planner's run {self.plan_run} {said}; the worker waits", why)
                self.assertIn(f"`peer-plan.sh clean {self.plans}`, step 6", why, "paired: the failed planner ends the planning")
                self.assertEqual(self.sent(), [], "no relay: the run's verdict decides, never the file")
                ready = why.split("--message ")[1].split("`")[0]
                with open(ready) as f:
                    text = f.read()
                self.assertTrue(text.startswith(f"PEER_PLAN_UNAVAILABLE the peer planner's run {self.plan_run} {said}."), text)
                self.assertIn("    log line 11\n", text)
                self.assertEqual(tally.classify(text)[0], "routine_answers")
                self.assertEqual(self.ledger()[-1], (0, "plan", "attention"))

    def test_a_peer_run_past_the_wait_is_expired_and_handed_up(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        with self.world():
            self.once()
            self.clock += wavedrive.PLAN_WAIT - 1
            self.assertEqual((self.once()[1], [c[1] for c in self.calls]), ("", ["wait", "wait"]), "not before 30 minutes")
            self.clock += 1
            self.stop_rc = 2  # a refused stop (a --managed run): its answer is not read
            self.once()
            self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "the mark, then one stop")
            self.assertEqual(self.ledger()[-2:], [(0, "plan", "expired"), (0, "plan", "attention")])
            self.assertIn(f"the peer planner's run {self.plan_run} was not relayed within 30m of the PLAN_READY and is expired", self.attention()[-1])
            self.assertNotIn("clean it", self.attention()[-1], "the critic still needs the worktree")
            with open(self.attention_file()) as f:
                self.assertIn("PEER_PLAN_UNAVAILABLE", f.read())
            # The coordinator resumed it by hand; the critic expires the same way, from its own PLAN_READY.
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.clock += wavedrive.PLAN_WAIT
            self.once()
            self.assertIn(f"the critic's run {self.critique_run} was not relayed within 30m of the PLAN_READY and is expired", self.attention()[-1])
            with open(self.attention_file()) as f:
                self.assertIn("PEER_CRITIQUE_UNAVAILABLE", f.read())
            self.assertEqual(self.sent(), [])

    def attention_file(self) -> str:
        with open(os.path.join(self.wavedir, "logs", "attention.jsonl")) as f:
            return json.loads(f.readlines()[-1])["file"]

    def test_the_relay_is_the_file_byte_for_byte_and_an_empty_one_is_attention(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "A\r\nB `c`\r\n")
        with self.world():
            self.once()
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nA\r\nB `c`\r\n"], "line endings as the run wrote them")
        self.session = "0199-b"
        self.finish(self.plan_run, "peer-plan.md", "\n\n")
        for name in ("claude-plan.md", "claude-plan.from"):
            os.remove(os.path.join(self.plans, name))
        with self.world():
            self.once()
        self.assertIn("ended rc=0, and its peer-plan.md did not read", self.attention()[-1])
        self.assertEqual(self.sent(), [])

    def test_the_peer_deadline_holds_while_the_worker_runs_or_is_gone(self) -> None:
        """One outcome per recorded run: expired at the wait whatever the worker's state, the stop's answer
        unread, and nothing from it relayed, whatever it does after (a refused stop, a run finishing late)."""
        self.stop_rc = 2  # refused: the run goes on
        with self.world():
            self.once()
            self.state = "RUNNING"  # a turn of its own, begun after the PLAN_READY
            self.clock += wavedrive.PLAN_WAIT - 1
            self.once()
            self.assertEqual(self.peer(), [])
            self.clock += 1
            self.once()
            self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "expired at the deadline, the worker still running")
            self.once()
            self.assertEqual(self.peer(), [], "marked once: the mark is on the ledger, not in a process")
            self.finish(self.plan_run, "peer-plan.md", "A plan finished after the wait.\n")  # rc=0, past the deadline
            self.state = "EXITED(0)"
            self.once()
        self.assertIn(f"the peer planner's run {self.plan_run} was not relayed within 30m of the PLAN_READY and is expired", self.attention()[-1])
        self.assertEqual(self.sent(), [], "no late plan relayed")
        # A worker gone, and one replaced under another name: their recorded runs expire all the same.
        for name in ("claude-plan.md", "claude-plan.from"):
            os.remove(os.path.join(self.plans, name))
        self.session, self.state, self.stop_rc = "0199-b", "EXITED(0)", 0
        self.verdicts[self.plan_run] = "RUNNING"
        with self.world():
            self.once()
            self.state = "ORPHANED"
            self.once()
            self.assertIn("is still open", self.attention()[-1])
            self.rows = [row("t42", worker="w2-42", planning="paired", plan_dir=self.plans)]  # the replacement
            self.state = "RUNNING"
            self.clock += wavedrive.PLAN_WAIT
            self.once()
        self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "the predecessor's open run is expired, its worker served no more")
        self.assertEqual(self.ledger()[-1], (0, "plan", "expired"))
        self.assertIn(f"the peer run {self.plan_run} of t42 is still running 30m after its PLAN_READY", self.attention()[-1])
        self.assertIn(f"stop {self.plan_run}`", self.attention()[-1], "the coordinator holds the run and its stop command")

    def test_a_failed_run_no_turn_will_read_is_reported_once_by_the_sweep(self) -> None:
        """The sweep reports a terminal failure against its recorded turn, whatever worker could take a relay: a
        same-name replacement (a new session), another name, or a dropped row. Once, across rounds."""
        paired = {"planning": "paired", "plan_dir": self.plans}
        for name, session, after in (("same name, new session", "0199-z", [row("t42", **paired)]),
                                     ("another name", "0199-a", [row("t42", worker="w2-42", **paired)]),
                                     ("dropped row", "0199-a", [row("t42", state="dropped", **paired)])):
            with self.subTest(name=name):
                for f in ("drive.jsonl", "attention.jsonl"):
                    if os.path.exists(os.path.join(self.wavedir, "logs", f)):
                        os.remove(os.path.join(self.wavedir, "logs", f))
                for f in ("claude-plan.md", "claude-plan.from"):
                    if os.path.exists(os.path.join(self.plans, f)):
                        os.remove(os.path.join(self.plans, f))
                self.session, self.state, self.resumes = "0199-a", "EXITED(0)", 0
                self.rows = [row("t42", planning="paired", plan_dir=self.plans)]
                self.verdicts[self.plan_run] = "RUNNING"
                with self.world():
                    self.once()
                    self.assertEqual(self.ledger(), [(0, "plan", "planning")])
                    self.session, self.rows = session, after
                    self.state = "RUNNING"  # the replacement works; nothing of its turns reads the old run
                    self.verdicts[self.plan_run] = "rc=1"
                    self.once()
                    self.once()
                told = [why for why in self.attention() if self.plan_run in why]
                self.assertEqual(len(told), 1, told)
                self.assertIn(f"the peer planner's run {self.plan_run} ended rc=1", told[0])
                self.assertEqual(self.sent(), [])

    def test_a_driver_stopped_between_the_record_and_the_stop_leaves_the_coordinator_the_run(self) -> None:
        with self.world():
            self.once()
            self.clock += wavedrive.PLAN_WAIT
            real = self.execute

            def dies_at_stop(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
                if os.path.basename(argv[0]) == "bg-run.sh" and argv[1] == "stop":
                    raise KeyboardInterrupt  # the driver stopped before its stop ran
                return real(argv, timeout)
            with mock.patch.object(wavedrive, "execute", side_effect=dies_at_stop):
                with self.assertRaises(KeyboardInterrupt):
                    self.once()
            self.assertEqual(self.ledger()[-1], (0, "plan", "expired"))
            self.assertIn(f"stop {self.plan_run}`", self.attention()[-1], "told before the record and the stop")
            self.once()  # the restarted driver: the turn reads expired, and the run is the coordinator's
        self.assertIn("is expired", self.attention()[-1])
        self.assertEqual(self.sent(), [])

    def test_a_first_plan_with_no_provenance_for_this_turn_is_never_overwritten(self) -> None:
        self.mark("claude-plan.md", "The first plan, saved by a save cut before its record.\n")
        with self.world():
            self.once()
        self.assertIn("already holds a first plan saved from a source claude-plan.from does not name", self.attention()[-1])
        self.assertEqual(self.peer(), [])
        with open(os.path.join(self.plans, "claude-plan.md")) as f:
            self.assertEqual(f.read(), "The first plan, saved by a save cut before its record.\n")

    def test_a_worker_gone_with_its_peer_run_open_names_the_run(self) -> None:
        with self.world():
            self.once()
            self.state = "ORPHANED"
            self.once()
        self.assertIn(f"the worker is ORPHANED on far, no returned turn; its peer run {self.plan_run} is still open",
                      self.attention()[-1])

    def test_a_refused_clean_is_told_and_the_relay_still_sent(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        self.rc["peer-plan.sh clean"] = 1
        with self.world():
            self.once()
        self.assertIn(f"peer-plan.sh clean {self.plans} refused (exit 1): peer-plan.sh: the plan does not read here", self.attention()[-1])
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
        self.assertEqual(self.ledger()[-1], (0, "plan", "answered"))

    def test_plan_escalation_stays_the_coordinators(self) -> None:
        for message in ("PLAN_ESCALATION\nWhich of A or B?\n", self.PLAN + "\nPLAN_ESCALATION\nWhich of A or B?\n"):
            with self.subTest(message=message):
                self.session = f"0199-{len(message)}"
                self.message = message
                with self.world():
                    self.once()
                self.assertEqual((self.peer(), self.ledger()[-1]), ([], (0, "turn", "attention")))
        self.assertIn("a PLAN_READY plan beside another marker (PLAN_ESCALATION)", self.attention()[-1])

    def test_a_relay_the_driver_stopped_inside_is_never_sent_again(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        self.rc["unstick"] = 6  # the lease lost inside the unstick: whether it landed is unknown
        with self.world():
            self.assertEqual(self.once()[0], 1)
            self.assertEqual(self.ledger()[-1], (0, "plan", "relaying"))
            self.rc["unstick"] = 0
            self.once()
        self.assertIn("a peer plan relay may have been sent before the driver stopped", self.attention()[-1])
        self.assertEqual([c[0] for c in self.calls if c[0] == "unstick"], [], "never a second relay")

    def test_a_run_finished_inside_the_wait_is_relayed_not_expired(self) -> None:
        """Step 3's deadline stops a planner STILL running: one that finished at minute 29 while its worker ran a
        turn of its own is relayed when the worker returns at minute 31, never expired."""
        with self.world():
            self.once()
            self.state = "RUNNING"
            self.clock += wavedrive.PLAN_WAIT - 60
            self.finish(self.plan_run, "peer-plan.md", "On time.\n")
            self.once()
            self.clock += 120
            self.once()
            self.assertEqual(self.peer(), [], "no stop: the run had finished")
            self.state = "EXITED(0)"
            self.once()
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nOn time.\n"])
        self.assertNotIn("expired", [status for _, kind, status in self.ledger() if kind == "plan"])

    def test_wave_turn_expires_only_its_own_tasks_runs(self) -> None:
        """`wave turn <wave.json> t42` is a one-worker command: the deadline sweep touches no other task's run."""
        other = os.path.join(self.plans, "runs", "run-9")
        self.verdicts[other] = "RUNNING"
        self.rows = [row("t42", planning="paired", plan_dir=self.plans), row("t43", planning="paired", plan_dir=self.plans)]
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
            for task, worker, run in (("t42", "w1-42", self.plan_run), ("t43", "w1-43", other)):
                f.write(json.dumps({"task": task, "worker": worker, "session": "s-old", "turn": 0, "kind": "plan", "status": "planning",
                                    "run": run, "stage": "first", "plan_dir": self.plans, "since": 0}) + "\n")
        self.clock = wavedrive.PLAN_WAIT
        with self.world():
            self.calls.clear()
            captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
        self.assertEqual([c[2] for c in self.calls if c[:2] == ["bg-run.sh", "stop"]], [self.plan_run], "t42's run alone")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            self.assertEqual([e["task"] for e in map(json.loads, f) if e["status"] == "expired"], ["t42"])
        with self.world():
            self.once()  # wave drive sweeps the whole wave
        self.assertEqual([c[2] for c in self.calls if c[:2] == ["bg-run.sh", "stop"]], [other])

    def test_a_run_still_starting_at_the_wait_is_expired(self) -> None:
        self.verdicts[self.plan_run] = "STARTING"
        with self.world():
            self.once()
            self.clock += wavedrive.PLAN_WAIT
            self.once()
        self.assertIn(f"was not relayed within 30m of the PLAN_READY and is expired: the coordinator was told, with its stop command", self.attention()[-1])
        self.assertIn("so clean it after the resume", self.attention()[-1], "paired: that ended its planning")
        self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "the deadline's stop, which a run with no pid answers NOT RUNNING")

    def test_a_pending_relay_is_an_open_run_for_an_outrun_and_for_deliver(self) -> None:
        worker = wavedrive.Worker("t42", "w1-42", "far", {}, session="s", count="results")
        line = {"task": "t42", "worker": "w1-42", "session": "s", "count": "results", "turn": 1, "kind": "plan", "status": "planning"}
        self.assertEqual(wavedrive.open_review_in([line], worker, 2), line)
        self.assertIsNone(wavedrive.open_review_in([{**line, "status": "answered"}], worker, 2))

    def test_the_driver_calls_each_verb_with_flags_its_usage_names(self) -> None:
        """The fakes accept any argv: each flag the driver passes must be one peer-plan.sh's usage gives its verb."""
        from ludics.peerplan import plan
        lines: dict[str, str] = {}
        verb = ""
        for line in plan.USAGE.replace("usage:", "").splitlines():
            if "peer-plan.sh" in line:
                verb = line.split()[1]
            lines[verb] = lines.get(verb, "") + line  # a verb's usage continues on its indented lines
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        calls: list[list[str]] = []
        with self.world():
            for step in range(3):
                if step == 1:
                    self.resumes, self.message = 1, self.RECONCILED
                if step == 2:
                    self.finish(self.critique_run, "critique.md", "C.\n")
                self.once()
                calls += self.calls
            os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            queued = wavedrive.Queued("t42", "sol", "far", (), "paired+critique", (), "", "")
            self.calls.clear()
            captured(lambda: driver.start_planner(wavedrive.Worker("t42", "", "far", {}), queued, "paired+critique", B))
            calls += self.calls
        verbs: set[str] = set()
        for call in (c for c in calls if c[0] == "peer-plan.sh"):
            verbs.add(call[1])
            for flag in (a for a in call[2:] if a.startswith("--")):
                self.assertRegex(lines[call[1]], re.escape(flag) + r"(?![\w-])", call)
        self.assertEqual(verbs, {"start", "save-plan", "critique", "clean"})


class Queue(DriveCase):
    """wave drive launches what the coordinator queued: every due task, each on a box with room."""

    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
        self.rows = []
        self.out["wave launch"] = "LAUNCHED far/w1-50 kind=codex\nWAVE LAUNCH t50: launched far/w1-50 worktree /w standing wv-t50-far-iterate\n"

    def queue(self, *tasks: dict[str, Any], capacity: dict[str, int] | None = None) -> None:
        with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
            json.dump({"capacity": capacity or {"far": 2, "mac": 1}, "tasks": list(tasks)}, f)

    def launched(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "wave"]

    def held(self, profile: str = "sol") -> list[str]:
        """The --driver-config a driver that loaded the wave file as it is now passes prep (THE DRIVER'S CONFIG)."""
        return ["--driver-config", json.dumps(waveprep.launch_config(wave.load_wave(self.path, "drive"), profile))]

    def manifest(self, task: str, host: str, base: str) -> None:
        """What wave prep left for a CLI task: its launch record, the host and the base being what a launch reads."""
        record: dict[str, Any] = {**{key: "x" for key in wavelaunch.TEXTS}, "host": host, "base": base, "remote": True, "allow_rival": [], "legs": []}
        os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
        with open(os.path.join(self.wavedir, "prep", f"{task}.json"), "w") as f:
            json.dump({"launch": record, "done": ["ready"]}, f)

    def test_the_first_due_task_is_prepared_at_the_fetched_tip_and_launched(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "legs": ["gpu-box"], "mode": "paired"},
                   {"task": "t51", "profile": "sol", "host": "mac", "issue": "777", "tier": "D1/D2",
                    "reassignment_reason": "Needs the agent host"})
        plans = os.path.join(self.dir, "state", "plans", "wv-50")
        self.after_launch = [row("t50", planning="paired", plan_dir=plans)]  # what prep wrote, read again after the launch
        self.out["peer-plan.sh start"] = f"{plans}/runs/run-1\n"
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.after_launch = None
            self.assertEqual([c for c in self.calls if c[0] == "peer-plan.sh"], [
                ["peer-plan.sh", "start", plans, "--issue", "o/up#50", "--checkout", os.path.join(self.dir, "repo"), "--base", B,
                 "--wave-file", self.path, "--task", "t50"]], "PAIRED PLANNING: the planner starts on the launched sha")
            self.assertLess(next(i for i, c in enumerate(self.calls) if c[:2] == ["wave", "launch"]),
                            next(i for i, c in enumerate(self.calls) if c[0] == "peer-plan.sh"), "after the worker launched")
            self.assertEqual(self.attention(), [], "a started planner is no coordinator's turn")
            self.assertIn(f"its peer planner started on {B[:12]} in {plans}/runs/run-1", out)
            self.assertEqual(self.launched(), [
                ["wave", "prep", self.path, "t50", "--base", B, "--profile", "sol", "--host", "far", "--legs", "gpu-box", "--mode", "paired",
                 *self.held()],
                ["wave", "launch", self.path, "t50", "--status", self.launched()[1][5], "--launch-id", "wv-t50-1"],
                ["wave", "prep", self.path, "t51", "--base", B, "--profile", "sol", "--issue", "777",
                 "--tier", "D1/D2", *self.held(), "--reassignment-reason", "Needs the agent host"],
                ["wave", "launch", self.path, "t51", "--status", self.launched()[3][5], "--launch-id", "wv-t51-1"]],
                "THE FILL: every due task in one tick, in file order; the agent host takes no --host")
            self.assertEqual(self.calls[0], ["halted"])
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 1, "THE GATE is read once a tick, however many it starts")
            self.assertIn("DRIVE t50 launch: launch answered: WAVE LAUNCH t50: launched far/w1-50", out)
            self.assertEqual(out.count("peer planner"), 1, "an unpaired launch names no planner, and starts none")
            self.rows = [row("t50"), row("t51", agent_host="mac")]
            self.state = "RUNNING"
            self.assertEqual((self.once()[1], self.launched()), ("", []), "a task with a row is not started again")

    def test_a_prepared_task_is_paired_by_its_row_not_the_entry(self) -> None:
        """A task wave prep made paired before it was queued launches its paired brief: the row's planning decides."""
        plans = os.path.join(self.dir, "state", "plans", "wv-50")
        self.out["peer-plan.sh start"] = f"{plans}/runs/run-1\n"
        for planning, entry, started in (("paired", {}, True), ("", {"mode": "paired"}, False)):
            with self.subTest(planning=planning, entry=entry):
                self.queue({"task": "t50", "profile": "sol", "host": "far", **entry})
                self.manifest("t50", "far", B)
                for name in ("drive.jsonl", "attention.jsonl"):
                    if os.path.exists(os.path.join(self.wavedir, "logs", name)):
                        os.remove(os.path.join(self.wavedir, "logs", name))
                fields = {"planning": planning, "plan_dir": plans} if planning else {}
                self.rows = [row("t50", state="pending", **fields)]
                self.after_launch = [row("t50", **fields)]
                with self.world():
                    self.once()
                self.assertEqual([c[:2] for c in self.calls if c[:2] == ["wave", "launch"]], [["wave", "launch"]])
                self.assertEqual(any(c[:2] == ["peer-plan.sh", "start"] for c in self.calls), started)

    def test_a_planner_that_does_not_start_is_told_and_the_launch_stands(self) -> None:
        """PAIRED PLANNING: the worker launched, so its launch is answered whatever the planner's start says."""
        self.queue({"task": "t50", "profile": "sol", "host": "far", "mode": "paired+critique"})
        plans = os.path.join(self.dir, "state", "plans", "wv-50")
        self.rc["peer-plan.sh start"] = 1
        self.out["peer-plan.sh start stderr"] = "peer-plan.sh: cannot read o/up#50 (gh exit 1): HTTP 502\nmore detail\n"
        for rows, why in (([row("t50", planning="paired+critique", plan_dir=plans)],
                           "peer-plan.sh start exit 1: peer-plan.sh: cannot read o/up#50 (gh exit 1): HTTP 502;"),
                          ([], "its board row did not read after the launch;"),
                          ([row("t50", planning="paired+critique", plan_dir=plans, issue="")], "names no <owner/repo>#<n> issue")):
            with self.subTest(why=why):
                self.after_launch = rows
                for name in ("drive.jsonl", "attention.jsonl"):
                    if os.path.exists(os.path.join(self.wavedir, "logs", name)):
                        os.remove(os.path.join(self.wavedir, "logs", name))
                self.rows = []
                with self.world():
                    self.once()
                    self.assertIn(f"launched paired+critique at {B}, and its peer planner did not start: ", self.attention()[-1])
                    self.assertIn(why, self.attention()[-1])
                    self.assertIn("start it by hand on", self.attention()[-1])
                    self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "answered"))
                    self.rows = [row("t50", state="RUNNING")]
                    self.once()
                    self.assertEqual(self.launched(), [], "the launch is never made again")

    def test_sustained_pending_gate_notice_resets_without_changing_admission(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.rc["gate"] = 4
        self.out["git ls-remote"] = B + "\trefs/heads/main\n"
        slot = wavedrive.Worker("t50", "", "", {})
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            def pending() -> None:
                deadline = driver.gate_next
                self.assertFalse(driver.gate_open(slot))
                self.assertEqual(driver.gate_next, deadline, "no pending backoff")
                self.assertEqual(self.launched(), [], "a notice never prepares or launches")

            for reset in ("verdict", "red", "tip", "unreadable", "restart"):
                with self.subTest(reset=reset):
                    start = self.clock
                    pending()
                    count = len(self.attention())
                    self.clock = start + 599
                    pending()
                    self.assertEqual(len(self.attention()), count)
                    self.clock = start + 600
                    pending()
                    self.assertEqual(len(self.attention()), count + 1)
                    self.assertIn("stayed pending", self.attention()[-1])
                    self.clock += 600
                    pending()
                    self.assertEqual(len(self.attention()), count + 1, "once per continuous pending tip")
                    if reset in ("verdict", "red"):
                        self.rc["gate"] = 0 if reset == "verdict" else 1
                        self.assertEqual(driver.gate_open(slot), reset == "verdict")
                        self.rc["gate"] = 4
                        self.clock += wavedrive.RETRY
                    elif reset == "tip":
                        self.out["git ls-remote"] = A + "\trefs/heads/main\n"
                    elif reset == "unreadable":
                        self.rc["git ls-remote"] = 1
                        pending()
                        self.rc["git ls-remote"] = 0
                    else:
                        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    # Each reset starts a new interval, even after a notice was emitted.
                    self.clock += 1
                    pending()
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 28, "every call still reads the snapshot")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "attention is non-final")

    def test_unreadable_tip_samples_still_notice_once_after_the_bound(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.rc = {"gate": 4, "git ls-remote": 1}
        self.out["gate stderr"] = "the anchor did not answer\n"
        slot = wavedrive.Worker("t50", "", "", {})
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            for elapsed, notices in ((0, 0), (599, 0), (600, 1), (1200, 1)):
                self.clock = 1000 + elapsed
                self.assertFalse(driver.gate_open(slot))
                self.assertEqual(len(self.attention()), notices)
            self.assertIn("tip sample unreadable", self.attention()[0])
            self.assertIn("no verdict, or the anchor did not answer", self.attention()[0])
            self.assertEqual(driver.gate_next, 0)
            self.assertEqual(self.launched(), [])

    def test_a_task_waits_for_its_prerequisites_its_hosts_capacity_and_a_halt(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42", "t43"]}, capacity={"far": 1})
        self.state = "RUNNING"
        with self.world():
            for rows in ([], [row("t42", state="merged #7 at abc")], [row("t42", state="merged #7"), row("t43", state="reviewing")]):
                self.rows = rows
                out = self.once()[1]
                self.assertEqual(self.launched(), [], rows)
                self.assertEqual("no row or queue entry" in out, len(rows) < 2, rows)
            self.rows = [row("t42", state="merged #7"), row("t43", state="done: measured"), row("t44")]
            self.assertEqual(self.launched() if self.once() else [], [], "far has one worker live, and capacity for one")
            for other in (row("t45", kind="claude"), row("t46", kind="claude", state="no state word"), row("t47", worker="")):
                self.rows = [*self.rows[:2], other]
                self.assertEqual(self.launched() if self.once() else [], [], f"a CLI row holds a slot, served or not: {other}")
            self.rows = [*self.rows[:2], row("t48", transport="subagent"), row("t49", state="pending"), row("t40", agent_host="mac")]
            self.rc["halted"] = 1
            self.assertEqual((self.once()[1], self.launched()), ("", []), "a halt is waited out, silently")
            self.rc = {}
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "a native row, a pending one and another host's hold no slot here")
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.rows = self.rows[:2]
            self.rc["halted"] = 1
            self.assertEqual((self.once()[1], self.launched()), ("", []), "a halt is waited out, silently")
            self.rc["halted"] = 4
            self.assertEqual(self.launched() if self.once() else [], [])
            self.rc = {}
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"])

    def test_every_due_task_is_started_in_one_tick_within_each_boxs_capacity(self) -> None:
        """THE FILL (wavedrive.py): a tick fills every free place, and no box past its capacity."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": host} for n, host in enumerate(("far", "far", "far", "mac", "mac"))),
                   capacity={"far": 3, "mac": 1})
        self.rows = [row("t44")]  # far has one worker already
        self.state = "RUNNING"
        with self.world():
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t50", "t51", "t53"],
                             "two more on far and one on mac; t52 and t54 wait for a place")
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 1, "one gate read for the pass")
            self.rows += [row("t50"), row("t51"), row("t53", agent_host="mac")]
            self.assertEqual((self.once()[1], self.launched()), ("", []), "full boxes: nothing more")
            self.rows[1] = row("t50", state="merged #7")
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t52"], "a merge frees one place")

    def test_a_pass_starts_no_task_once_it_has_run_its_bound(self) -> None:
        """THE FILL's bound: the returned turns are answered before a pass that has run FILL seconds starts another task."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": "far"} for n in range(4)), capacity={"far": 9})
        execute = self.execute

        def slow(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[1:4] == ["--lease-status", "wave", "launch"]:
                self.clock += wavedrive.FILL / 2
            return execute(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=slow):
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t50", "t51"], "the third would start at the bound")
            self.rows = [row("t50"), row("t51")]
            self.state = "RUNNING"
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t52", "t53"], "the next tick goes on")

    def test_a_halt_raised_inside_a_pass_ends_it_before_the_next_prep(self) -> None:
        """Prep refuses under a halt, and a refused prep is final: the pass reads ``halted`` again before each further start."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": "far"} for n in range(3)), capacity={"far": 9})
        execute = self.execute

        def halting(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            done = execute(argv, timeout)
            if argv[1:4] == ["--lease-status", "wave", "launch"]:
                self.rc["halted"] = 1
            return done

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=halting):
            self.once()
            self.assertEqual([c[1:4:2] for c in self.launched()], [["prep", "t50"], ["launch", "t50"]], "no prep under the halt")
            self.assertEqual((self.calls.count(["halted"]), self.attention()), (2, []), "read again, and nothing made final")
        self.rc, self.rows = {}, [row("t50")]
        self.state = "RUNNING"
        with self.world():
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t51", "t52"], "the halt over, the pass goes on")

    def test_the_bound_counts_a_starts_probes(self) -> None:
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 9})
        execute = self.execute

        def slow(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[-2:] == ["refresh", "far"]:
                self.clock += wavedrive.FILL
            return execute(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=slow):
            self.once()
            self.assertEqual(self.placed(), ["far"], "t50's probe spent the bound: t51 is the next tick's")

    def test_an_approved_re_prep_may_launch_on_its_approvals_box_alone(self) -> None:
        """A DRAINED BOX's line reads the same boxes the placement does: the approval's box, drained, is told."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.queue({"task": "t50", "profile": "sol", "hosts": ["mac", "far"]}, capacity={"far": 0, "mac": 1})
        read = wavedrive.read_queue(driver.wave)
        assert isinstance(read, tuple)
        [entry] = read[1]
        approved = {"status": "unprepared", "reassignment": {"host": "far"}}
        self.assertEqual(driver.launch_boxes(entry, [], None, approved), ["far"])
        self.assertEqual(driver.launch_boxes(entry, [], None, {"status": "retry"}), ["mac", "far"])
        self.assertEqual(driver.launch_boxes(entry, [], None, {**approved, "reassignment": {"host": "rog"}}),
                         ["mac", "far"], "an approval for a box the entry no longer names narrows nothing")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
            f.write(json.dumps({"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", **approved}) + "\n")
        with self.world():
            self.assertIn("every box it may launch on is drained (capacity 0 in queue.json: far)", self.once()[1])
            self.assertEqual(self.launched(), [])

    def placed(self) -> list[str]:
        """Each prep's box: its --host, or the agent host with none."""
        return [c[c.index("--host") + 1] if "--host" in c else "mac" for c in self.launched() if c[1] == "prep"]

    def test_a_task_that_names_no_host_is_placed_on_the_box_with_the_most_free_places(self) -> None:
        """THE PLACEMENT AT LAUNCH (wavedrive.py): the choice is made at launch, from the places free then."""
        self.queue(*({"task": f"t5{n}", "profile": "sol"} for n in range(4)), capacity={"mac": 1, "far": 2})
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.placed(), ["far", "mac", "far"], "the most free places; on a tie, the capacity's order; t53 has no place")
            self.assertEqual(self.calls.count(["refresh", "far"]), 2, "THE PROBE: a placed task's box is asked first, the agent host never")
            self.assertEqual(out.count("launch launching: wave launch on far"), 2, out)
            self.assertEqual(self.attention(), [])
            self.rows = [row("t50"), row("t51", agent_host="mac"), row("t52", state="merged #7")]
            self.state = "RUNNING"
            self.once()
            self.assertEqual(self.placed(), ["far"], "the rows are counted: far has the one free place")

    def test_hosts_names_the_boxes_a_task_may_be_placed_on_and_a_leg_is_never_its_host(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "hosts": ["mac", "far"]},
                   {"task": "t51", "profile": "sol", "hosts": ["mac", "far"], "legs": ["far"]},
                   {"task": "t52", "profile": "sol", "hosts": ["mac"]},
                   {"task": "t53", "profile": "sol", "legs": ["far"]}, capacity={"far": 2, "mac": 2})
        with self.world():
            self.once()
            self.assertEqual(self.placed(), ["mac", "mac"], "a tie goes to the first box its hosts name; t51's leg is not its host")
            self.assertEqual([c[3] for c in self.launched() if c[1] == "prep"], ["t50", "t51"],
                             "t52 and t53 may go to mac alone, which is full: far's free places are not theirs")

    def test_a_box_whose_gpu_tokens_bind_its_slots_takes_only_the_tasks_that_name_it(self) -> None:
        """Such a box runs one ordinary CPU batch at a time (slot.py's THE GPU TOKENS), so a task that states no need of it is
        not placed there however empty it is."""
        self.cfg = dataclasses.replace(self.cfg, boxes="mac far", slots="far=3", gpu_tokens="far=1")
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, {"task": "t52", "profile": "sol", "hosts": ["far"]},
                   capacity={"far": 5, "mac": 1})
        with self.world():
            self.once()
            self.assertEqual(([c[3] for c in self.launched() if c[1] == "prep"], self.placed()), (["t50", "t52"], ["mac", "far"]))
            self.cfg = dataclasses.replace(self.cfg, gpu_tokens="far=0")
            self.rows = [row("t50", agent_host="mac"), row("t52")]
            out = self.once()[1]
            self.assertIn("DRIVE QUEUE REFUSED wv: ", out)
            self.assertIn("a task that names no host cannot be placed: FLEET_BOX_GPU_TOKENS entry must be <box>=<positive n>: far=0", out)

    def test_a_box_that_does_not_answer_takes_no_placed_task_and_is_told_once(self) -> None:
        """THE PROBE: a placed task never goes to a box that is asleep, where its launch would end unknown and final."""
        tasks: list[dict[str, Any]] = [{"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"},
                                       {"task": "t52", "profile": "sol", "host": "far"}]
        self.queue(*tasks, capacity={"far": 3, "mac": 2})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.rc["refresh"], self.out["refresh"] = 4, "REFRESH UNREACHABLE far: its skills checkout was not checked\n"
        self.state = "RUNNING"
        told = ("no task is placed on far (asked again every 300 s): REFRESH UNREACHABLE far: its skills checkout was not checked;"
                " wake or repair the box, or drain it (capacity 0 in queue.json)")
        with self.world():
            self.tick(driver)
            self.assertEqual(self.placed(), ["mac", "mac", "far"], "the next box takes the placed tasks; a named host is the coordinator's")
            self.assertEqual((self.calls.count(["refresh", "far"]), self.attention()), (1, [told]), "asked once, told once")
            self.rows = [row("t50", agent_host="mac"), row("t51", state="merged #7", agent_host="mac"), row("t52")]
            self.queue(*tasks, {"task": "t53", "profile": "sol"}, {"task": "t54", "profile": "sol"}, capacity={"far": 3, "mac": 2})
            self.tick(driver)
            self.assertEqual((self.placed(), self.calls.count(["refresh", "far"])), (["mac"], 0), "not asked again before its time")
            self.rows.append(row("t53", agent_host="mac"))
            self.clock += wavedrive.RETRY
            self.tick(driver)
            self.assertEqual((self.placed(), self.calls.count(["refresh", "far"]), self.attention()), ([], 1, [told]),
                             "asked again, and an unchanged answer is not told again")
            self.clock += wavedrive.RETRY
            self.rc = {}
            self.tick(driver)
            self.assertEqual(self.placed(), ["far"], "a box that answers again takes the task")

    def test_a_box_whose_launch_gates_refused_takes_no_placed_task_until_the_retry(self) -> None:
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 5, "mac": 1})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.rc, self.out = {"wave launch": 1}, {"wave launch": "LAUNCH REFUSED far/w1-50: preflight: no claude login\n"}
        with self.world():
            self.tick(driver)
            self.assertEqual((self.placed(), driver.ledger[-1]["status"]), (["far"], "retry"), "the refusal ends the pass")
            self.manifest("t50", "far", B)
            self.rows = [row("t50", state="pending")]
            self.rc, self.out = {}, {}
            self.out["wave launch"] = "WAVE LAUNCH t51: launched mac/w1-51 worktree /w standing x\n"
            self.tick(driver)
            self.assertEqual((self.placed(), self.calls.count(["refresh", "far"])), (["mac"], 0), "t50 waits out its retry where it is prepared")

    def test_a_task_prepared_on_a_box_no_placement_would_choose_still_launches_there(self) -> None:
        """A prepared task is placed no second time: its box is asked for a capacity, and for nothing a new placement asks.
        (PR #1861, round 1: with the one capacity box token-bound, the prepared task refused the whole queue.)"""
        self.cfg = dataclasses.replace(self.cfg, boxes="mac far", slots="far=3", gpu_tokens="far=1")
        self.manifest("t50", "far", B)
        self.manifest("t52", "far", B)
        self.rows = [row("t50", state="pending"), row("t52", state="pending")]
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol", "host": "far"},
                   {"task": "t52", "profile": "sol", "legs": ["far"]}, capacity={"far": 3})
        with self.world():
            out = self.once()[1]
            self.assertNotIn("DRIVE QUEUE REFUSED", out)
            self.assertEqual([c[1:4:2] for c in self.launched()],
                             [["launch", "t50"], ["prep", "t51"], ["launch", "t51"], ["launch", "t52"]],
                             "the prepared tasks launch on far, token-bound or a leg of theirs, and the named one beside them")
            self.rows = []
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.assertIn("task \"t50\" names no host, and no box with a capacity is open to it", self.once()[1],
                          "not yet prepared, the same entry has no box")

    def test_a_placed_task_is_told_when_every_box_it_may_launch_on_is_drained(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far", "mac"]}, {"task": "t51", "profile": "sol"}, capacity={"far": 0, "mac": 0})
        drained = ("launch: the queued task is due, and every box it may launch on is drained (capacity 0 in queue.json: far,mac), so it"
                   " is not launched; it waits until a capacity is raised")
        with self.world():
            out = self.once()[1]
            self.assertEqual([out.count(f"DRIVE ATTENTION {task} {drained}") for task in ("t50", "t51")], [1, 1], out)
            self.assertEqual(self.launched(), [])
            self.queue({"task": "t50", "profile": "sol", "hosts": ["far", "mac"]}, {"task": "t51", "profile": "sol"}, capacity={"far": 0, "mac": 1})
            out = self.once()[1]
            self.assertEqual((self.placed(), "drained" in out), (["mac"], False), "one box with a capacity is where it goes")

    def test_a_placed_task_that_is_prepared_launches_where_it_was_prepared(self) -> None:
        self.manifest("t50", "far", B)
        self.rows = [row("t50", state="pending")]
        with self.world():
            self.queue({"task": "t50", "profile": "sol", "hosts": ["mac"]}, capacity={"far": 1, "mac": 5})
            self.assertIn("DRIVE ATTENTION t50 launch: the task is prepared on far, and the queue names mac for it: a prepared task"
                          " launches where it was prepared", self.once()[1])
            self.assertEqual(self.launched(), [])
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.queue({"task": "t50", "profile": "sol"}, capacity={"mac": 5})
            self.assertIn("DRIVE QUEUE REFUSED wv: ", self.once()[1])
            self.assertIn("task \"t50\" is prepared on 'far', which has no capacity", self.attention()[-1],
                          "as a host with no capacity refuses the file for a task that names it")
            self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 0, "mac": 5})
            self.assertIn("every box it may launch on is drained (capacity 0 in queue.json: far)", self.once()[1],
                          "a placed task whose box was drained since its prep is told, not moved")
            self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 1, "mac": 5})
            self.once()
            self.assertEqual([c[1:4] for c in self.launched()], [["launch", self.path, "t50"]], "no second placement, no prep")
            self.assertNotIn(["refresh", "far"], self.calls, "and no probe: its launch is its record's")

    def test_a_due_task_is_refused_on_a_drained_box_with_one_line_and_launches_when_it_is_raised(self) -> None:
        """A DRAINED BOX (wavedrive.py): capacity 0 reads, holds its box's launches alone, and is no final refusal."""
        tasks = [{"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far", "after": ["t42"]},
                 {"task": "t52", "profile": "sol", "host": "mac"}]
        self.queue(*tasks, capacity={"far": 0, "mac": 1})
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        tick = lambda: captured(lambda: driver.round())[1]  # noqa: E731
        drained = "launch: the queued task is due, and its host far is drained (capacity 0 in queue.json), so it is not launched there"
        self.state = "RUNNING"
        with self.world():
            self.rows = [row("t42", state="reviewing")]  # a worker the drained box already has
            out = tick()
            self.assertNotIn("DRIVE QUEUE REFUSED", out, "0 is a capacity")
            self.assertEqual((out.count(f"DRIVE ATTENTION t50 {drained}"), out.count("DRIVE ATTENTION")), (1, 1), out)
            self.assertEqual([c[3] for c in self.launched()], ["t52", "t52"], "the drained box takes no launch, and holds up no other box's")
            self.calls.clear()
            self.rows = [row("t42", state="merged #7"), row("t52", agent_host="mac")]
            out = tick()
            self.assertEqual((out.count(f"DRIVE ATTENTION t51 {drained}"), out.count("DRIVE ATTENTION")), (1, 1),
                             "a dependent is told when it comes due, and t50 not again")
            self.assertEqual((tick(), self.launched()), ("", []))
            self.queue(*tasks, capacity={"far": 1, "mac": 1})
            tick()
            self.assertEqual([c[3] for c in self.launched()], ["t50", "t50"], "the refusal was not final: a raised capacity launches it")
            self.calls.clear()
            self.rows.append(row("t50"))
            self.queue(*tasks, capacity={"far": 0, "mac": 1})
            self.assertEqual(tick().count(f"DRIVE ATTENTION t51 {drained}"), 1, "a box drained again is told again")
            self.assertEqual(self.launched(), [])

    def test_a_drained_box_is_told_behind_a_closed_gate_and_under_a_halt(self) -> None:
        """The launch scan ends at the first task the gate turns away; the drained box's line does not wait for it."""
        self.queue({"task": "t50", "profile": "sol", "host": "mac"}, {"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 0, "mac": 1})
        with self.world():
            for rc in ({"gate": 4}, {"gate": 1}, {"halted": 1}, {"halted": 4}):
                with self.subTest(rc=rc):
                    self.rc = rc
                    self.assertEqual(self.once()[1].count("DRIVE ATTENTION t51 launch: the queued task is due, and its host far is drained"), 1)
                    self.assertEqual(self.launched(), [])

    def test_a_prepared_task_is_not_launched_on_a_drained_box(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, capacity={"far": 0})
        self.manifest("t50", "far", B)
        with self.world():
            self.rows = [row("t50", state="pending")]
            self.assertIn("its host far is drained", self.once()[1])
            self.assertEqual(self.launched(), [])

    def test_a_drained_entry_that_disagrees_with_its_prep_is_told_the_drain_alone(self) -> None:
        """The drain is judged before the prepared record, so no mismatch is made final, or told, while the box is drained."""
        entry = {"task": "t50", "profile": "sol", "host": "far"}
        logs = os.path.join(self.wavedir, "logs")
        os.makedirs(logs, exist_ok=True)
        cases: list[tuple[str, str, dict[str, str], str]] = [
            ("host", "mac", {}, "the task is prepared on mac, and the queue names far for it"),
            ("acceptance", "far", {"acceptance": "measurement"}, "prepared with acceptance='measurement', and the queue names acceptance='standard'"),
            ("stage", "far", {"stage": "s1"}, "prepared with stage 's1', and the queue names no stage"),
        ]
        with self.world():
            for why, host, recorded, mismatch in cases:
                for agrees in (False, True):
                    with self.subTest(why=why, agrees=agrees):
                        for name in os.listdir(logs):
                            os.remove(os.path.join(logs, name))
                        self.manifest("t50", host, B)
                        path = os.path.join(self.wavedir, "prep", "t50.json")
                        with open(path) as f:
                            prepared = {**json.load(f), **recorded}
                        with open(path, "w") as f:
                            json.dump(prepared, f)
                        self.rows = [row("t50", state="pending", agent_host=host)]
                        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                        self.queue(entry, capacity={"far": 0, "mac": 1})
                        self.calls.clear()
                        captured(lambda d=driver: d.round() + d.round())
                        self.assertEqual(len(self.attention()), 1, self.attention())
                        self.assertIn("its host far is drained", self.attention()[0])
                        self.assertEqual((driver.ledger, self.launched()), ([], []), "nothing is final")
                        if agrees:  # raised, with the entry put right: the task launches
                            self.manifest("t50", "far", B)
                        self.queue(entry, capacity={"far": 1, "mac": 1})
                        captured(lambda d=driver: d.round())
                        self.assertEqual([c[1] for c in self.launched()], ["launch"] if agrees else [])
                        self.assertEqual([mismatch in a for a in self.attention()[1:]], [] if agrees else [True])

    def test_only_a_task_not_yet_launched_needs_its_hosts_capacity(self) -> None:
        """A finished, launched or handed-over task names a box the queue no longer lists; a pending one refuses the file."""
        tasks = [{"task": "t50", "profile": "sol", "host": "rog"}, {"task": "t51", "profile": "sol", "host": "far"}]
        ledger = os.path.join(self.wavedir, "logs", "drive.jsonl")
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        self.state = "RUNNING"

        def line(status: str) -> dict[str, Any]:
            return {"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", "status": status}
        cases: list[tuple[str, list[dict[str, Any]], dict[str, Any] | None, bool]] = [
            ("merged", [row("t50", state="merged #7", agent_host="rog")], None, True),
            ("live", [row("t50", agent_host="rog")], None, True),
            ("launched, no row yet", [], line("answered"), True),
            ("handed to the coordinator", [row("t50", state="pending", agent_host="rog")], line("attention"), True),
            ("a launch begun", [row("t50", state="pending", agent_host="rog")], {**line("launching"), "holds": "rog"}, True),
            ("never launched", [], None, False),
            ("prepared", [row("t50", state="pending", agent_host="rog")], None, False),
            ("refused before it started", [row("t50", state="pending", agent_host="rog")], {**line("retry"), "next": 0}, False),
        ]
        with self.world():
            for why, rows, entry, served in cases:
                with self.subTest(why=why):
                    self.rows = rows
                    with open(ledger, "w") as f:
                        f.write(json.dumps(entry) + "\n" if entry else "")
                    self.queue(*tasks, capacity={"far": 1})
                    out = self.once()[1]
                    self.assertEqual("task \"t50\": host 'rog' has no capacity; nothing is launched" in out, not served, out)
                    self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"] if served else [])

    def test_missing_after_is_told_once_per_list_and_is_not_final(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t43", "t42"]})
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.state = "RUNNING"
        with self.world():
            out = captured(lambda: driver.round())[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task waits only on after tasks with no row or queue entry: t42, t43;", out)
            self.assertEqual(self.launched(), [])
            self.assertEqual(driver.ledger, [], "the notice does not finalize the launch")
            self.calls.clear()
            self.assertEqual(captured(lambda: driver.round())[1], "", "the same missing list is told once")
            self.assertEqual(self.calls, [], "an already-reported missing list needs no more potentially blocking gate reads")
            self.rows = [row("t42", state="merged #7")]
            self.assertIn("no row or queue entry: t43;", captured(lambda: driver.round())[1])
            self.assertEqual(captured(lambda: driver.round())[1], "")
            self.rows.append(row("t43", state="done: measured"))
            captured(lambda: driver.round())
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "the task still starts after its prerequisites appear and land")
        self.assertEqual(len(self.attention()), 2, "only the two distinct missing lists were told")
        self.assertEqual(self.ledger(), [(-1, "launch", "launching"), (-1, "launch", "answered")])

    def test_missing_after_is_told_again_after_the_list_clears(self) -> None:
        task: dict[str, Any] = {"task": "t50", "profile": "sol", "host": "far", "after": ["t42"]}
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.state = "RUNNING"
        with self.world():
            for presence in ("row", "queue"):
                with self.subTest(presence=presence):
                    self.rows = []
                    self.queue(task)
                    driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    self.assertIn("no row or queue entry: t42;", captured(lambda: driver.round())[1])
                    if presence == "row":
                        self.rows = [row("t42", state="reviewing", transport="subagent")]
                    else:
                        self.rows = [row("t44", transport="subagent")]
                        self.queue({"task": "t42", "profile": "sol", "host": "far", "after": ["t44"]}, task)
                    self.assertEqual(captured(lambda: driver.round())[1], "", "a known prerequisite clears the missing list and waits silently")
                    self.rows = []
                    self.queue(task)
                    self.assertIn("no row or queue entry: t42;", captured(lambda: driver.round())[1], "the same names are told again after the list clears")
                    self.assertEqual(captured(lambda: driver.round())[1], "", "the renewed notice is still once per unchanged list")
                    self.assertEqual(driver.ledger, [])

    def test_missing_after_stays_silent_when_not_otherwise_due(self) -> None:
        task: dict[str, Any] = {"task": "t50", "profile": "sol", "host": "far", "after": ["t42", "t43"]}
        self.state = "RUNNING"
        cases: list[tuple[str, list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]] = [
            ("capacity", [row("t44")], {}, [task]),
            ("halt", [], {"halted": 1}, [task]),
            ("unreachable halt", [], {"halted": 4}, [task]),
            ("gate", [], {"gate": 1}, [task]),
            ("unreachable gate", [], {"gate": 4}, [task]),
            ("prerequisite with a row", [row("t42", state="reviewing", transport="subagent")], {}, [task]),
            ("queued prerequisite", [], {}, [{"task": "t42", "profile": "sol", "host": "far", "after": ["t43"]}, task]),
            # A native row: a CLI row past pending would hold far's one slot (slots_held), and the
            # capacity skip would then hide whether the row-not-pending guard skipped the task.
            ("already launched", [row("t50", transport="subagent")], {}, [task]),
        ]
        with self.world():
            for why, rows, rc, tasks in cases:
                with self.subTest(why=why):
                    self.rows, self.rc = rows, rc
                    self.queue(*tasks, capacity={"far": 1})
                    out = self.once()[1]
                    self.assertNotIn("DRIVE ATTENTION t50 launch: the queued task waits only", out)
                    self.assertEqual(self.launched(), [])

    def test_missing_after_does_not_hold_up_another_due_task(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42"]},
                   {"task": "t51", "profile": "sol", "host": "far", "after": ["t43"]},
                   {"task": "t52", "profile": "sol", "host": "far"})
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task waits only", out)
            self.assertIn("DRIVE ATTENTION t51 launch: the queued task waits only", out)
            self.assertEqual([c[3] for c in self.launched()], ["t52", "t52"])

    def test_a_native_entry_is_cued_once_when_due_and_never_prepared_launched_or_counted(self) -> None:
        # t53 names a native profile, t54 none in a wave whose own workers are native; t55 is a CLI task after t53.
        self.queue({"task": "t53", "profile": "opus", "after": ["t42"], "tier": "D2/D3"}, {"task": "t54", "after": ["t42"]},
                   {"task": "t55", "profile": "sol", "host": "far", "after": ["t53"]}, capacity={"far": 1})
        self.state = "RUNNING"
        gates = lambda: [c for c in self.calls if c[0] == "gate"]  # noqa: E731
        with self.world():
            self.rows = [row("t42", state="reviewing")]
            self.assertEqual((self.once()[1], self.calls, self.attention()), ("", [], []), "not while its after task is unmerged")
            self.rows = [row("t42", state="merged #7")]
            for rc, why in (({"halted": 1}, "under a halt"), ({"gate": 4}, "under a pending gate snapshot"), ({"gate": 1}, "under a refusing gate")):
                self.rc = rc
                self.once()
                self.assertEqual([a for a in self.attention() if "is due" in a], [], why)
            self.rc = {}
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t53 launch: t53 is due: launch it (its after tasks t42 merged, launches not halted, the launch"
                          " gate open): wave prep --tier D2/D3, then gate --wait right before the spawn", out)
            self.assertIn("DRIVE ATTENTION t54 launch: t54 is due: launch it (its after tasks t42 merged, launches not halted, the launch"
                          " gate open): wave prep, then gate --wait right before the spawn", out, "an entry with no tier names none")
            self.assertNotIn("no row or queue entry", out, "a CLI task after a native entry waits on its row, untold")
            self.assertEqual((self.launched(), len(gates())), ([], 1), "nothing prepared or launched, and one gate read for both cues")
            for rows in ([row("t42", state="merged #7")], [row("t42", state="merged #7"), row("t54", state="pending", transport="subagent")]):
                self.rows = rows
                self.assertNotIn("is due", self.once()[1], "a cue is told once, by a driver restarted too (each --once is a new driver)")
            self.assertEqual(self.ledger(), [(-1, "launch", "cued"), (-1, "launch", "cued")])
            self.rows = [row("t42", state="merged #7"), row("t53", transport="subagent", state="merged #9"),
                         row("t54", transport="subagent", kind="claude", state="reviewing")]
            self.once()
            self.assertEqual([c[1:4] for c in self.launched()], [["prep", self.path, "t55"], ["launch", self.path, "t55"]],
                             "once the native row merged its CLI dependent starts, and a native row holds no slot of far's one")

    def test_a_cue_takes_no_ticks_launch_and_a_native_entry_whose_after_ended_is_final(self) -> None:
        self.queue({"task": "t53", "profile": "opus"}, {"task": "t54", "profile": "opus", "after": ["t42"]},
                   {"task": "t56", "profile": "opus", "after": ["t99"]}, {"task": "t50", "profile": "sol", "host": "far"})
        self.rows = [row("t42", state="closed")]
        self.state = "RUNNING"
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t53 launch: t53 is due: launch it (it waits on no task, ", out)
            self.assertIn("DRIVE ATTENTION t54 launch: the queued task cannot come due: t42, which it comes after, ended without a merge", out)
            self.assertIn("DRIVE ATTENTION t56 launch: the queued native task waits only on after tasks with no row or queue entry: t99;"
                          " check their names, or launch them when ready; it is cued when they merge", out)
            self.assertEqual([c[1:4] for c in self.launched()], [["prep", self.path, "t50"], ["launch", self.path, "t50"]],
                             "the cue and the missing-after line took no launch: the CLI task below them started this tick")
            self.assertEqual(len([c for c in self.calls if c[0] == "gate"]), 1, "the halt and the gate are read once a tick")
            self.rows = [row("t42", state="closed"), row("t50")]
            out = self.once()[1]
            self.assertNotIn("t53", out)
            self.assertNotIn("t54", out, "the ended after is final: told once")
        self.assertEqual(self.ledger(), [(-1, "launch", "cued"), (-1, "launch", "attention"), (-1, "launch", "launching"),
                                         (-1, "launch", "answered")])

    # A TRIAGE ENTRY (wavedrive.py's header; ludics#1552): cued under a halt with an id, never prepared or launched.
    REASON = "main red at abc in test-x: t51 owns the fix"
    HALT = "HALTED 2026-12-06T10:00:00Z id=H1 t42's merge turned main red\n"

    def triage_queue(self) -> None:
        """Ordinary entries above the triage entries, native and CLI, all otherwise due on far."""
        self.queue({"task": "t53", "profile": "opus"}, {"task": "t50", "profile": "sol", "host": "far"},
                   {"task": "t51", "profile": "sol", "host": "far", "tier": "D2", "triage": self.REASON,
                    "triage_boxes": ["gpu-box", "far"]},
                   {"task": "t54", "profile": "opus", "triage": "native red"})

    def test_a_triage_entrys_cue_names_the_task_its_halt_reason_and_boxes_and_no_command(self) -> None:
        self.triage_queue()
        self.state = "RUNNING"
        self.rc["halted"], self.out["halted"] = 1, self.HALT
        with self.world():
            out = self.once()[1]
        cues = [f"t51 is due as the triage owner of halt H1: its triage reason {self.REASON!r}, its triage boxes gpu-box,far",
                "t54 is due as the triage owner of halt H1: its triage reason 'native red'"]
        self.assertEqual(self.attention(), cues, "one cue each, CLI and native, and nothing for the ordinary entries above them")
        for cue in cues:
            self.assertIn(f"DRIVE ATTENTION {cue[:3]} launch: {cue}", out)
        self.assertEqual(self.ledger(), [(-1, "launch", "attention"), (-1, "launch", "attention")], "final: each told once")

    def test_a_triage_entry_after_an_unknown_task_is_told_it_is_cued_and_is_cued_once_it_merges(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far", "after": ["t42"], "triage": self.REASON})
        self.state = "RUNNING"
        self.rows = []
        self.rc["halted"], self.out["halted"] = 1, self.HALT
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            out = captured(lambda: driver.round())[1]
            self.assertIn("DRIVE ATTENTION t51 launch: the queued triage task waits only on after tasks with no row or queue entry: t42;"
                          " check their names, or launch them when ready; it is cued when they merge, if a halt with an id still stands", out)
            self.rows = [row("t42", state="merged #7")]
            self.calls.clear()
            out = captured(lambda: driver.round())[1]
            self.assertIn(f"DRIVE ATTENTION t51 launch: t51 is due as the triage owner of halt H1: its triage reason {self.REASON!r}", out)
            self.assertEqual(self.calls, [["halted"]], "cued: nothing prepared or launched")

    def test_a_triage_entry_is_never_prepared_or_launched_and_ordinary_ones_resume_after_the_halt(self) -> None:
        self.triage_queue()
        self.state = "RUNNING"
        self.rows = [row("t51", state="pending")]  # prepared by hand, its launch not made yet: still the coordinator's
        self.manifest("t51", "far", B)
        self.rc["halted"], self.out["halted"] = 1, self.HALT
        with self.world():
            self.once()
            self.assertEqual(self.calls, [["halted"]], "the halt read alone: no gate read, no prep, no launch")
            self.once()
            self.assertEqual((self.calls, self.launched()), ([["halted"]], []), "a next tick under the halt: nothing again")
            del self.rc["halted"], self.out["halted"]
            out = self.once()[1]
            self.assertIn("t53 is due: launch it (it waits on no task, launches not halted", out, "the ordinary native entry is cued")
            self.assertEqual([c[1:4] for c in self.launched()], [["prep", self.path, "t50"], ["launch", self.path, "t50"]],
                             "the ordinary CLI entry starts; the triage ones, told once, are final")
        self.assertEqual(len(self.attention()), 3)

    def test_a_triage_entry_waits_told_once_without_a_halt_it_can_name(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON},
                   {"task": "t50", "profile": "sol", "host": "far"})
        self.state = "RUNNING"
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))

        def tick() -> str:
            self.calls.clear()
            return captured(lambda: driver.round())[1]

        with self.world():
            self.assertIn("DRIVE ATTENTION t51 launch: the queued triage entry waits: no halt stands;", tick())
            self.assertEqual([c[3] for c in self.launched()], ["t50", "t50"], "the ordinary entry behind it goes on")
            self.rows = [row("t50")]
            self.assertEqual((tick(), self.launched()), ("", []), "told once per reason")
            # An ordinary entry due above it is held by any halt, not the scan's end: the owner is still told why it waits.
            self.queue({"task": "t52", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON})
            for line in ("HALTED 2026-12-06T10:00:00Z red at abc, a legacy marker\n",
                         "HALTED: cannot read HALT on anchor; launches refused\n"):
                self.rc["halted"], self.out["halted"] = 1, line
                tick()
                self.assertEqual(self.calls, [["halted"]], line)
            self.assertEqual(len([a for a in self.attention() if "the standing halt has no id" in a]), 1)
            self.rc["halted"] = 4
            self.assertEqual((tick(), self.calls), ("", [["halted"]]), "a halted that did not answer ends the scan")
            self.queue({"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON})
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            self.assertEqual(tick(), "", "...and tells a triage entry nothing: it is no halt, with an id or without")
        self.assertEqual(len(self.attention()), 2, "non-final notices only")
        self.assertEqual(self.ledger(), [(-1, "launch", "launching"), (-1, "launch", "answered")], "no line of t51's")

    def test_nothing_is_prepared_while_the_launch_gate_refuses_and_the_coordinator_is_told_once(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        red = "BASE REFUSED: o/staging main: red at abc (base checker exit 1); dispatch blocked\n"
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))

        def tick() -> str:
            self.calls.clear()
            return captured(lambda: driver.round())[1]

        with self.world():
            self.rc, self.out = {"gate": 1}, {"gate stderr": "reading\n" + red}
            out = tick()
            self.assertEqual(self.calls, [["halted"], ["gate", "--target-repo", "o/staging", "--base-branch", "main", "--no-wait"]], "the gate, and nothing prepared")
            self.assertIn("DRIVE ATTENTION t50 launch: the launch gate refuses, so no queued task is prepared or launched until it passes"
                          " (read again every 300 s): BASE REFUSED: o/staging main: red at abc", out)
            self.assertEqual((tick(), self.calls), ("", [["halted"]]), "not read again before its time: one base read each RETRY")
            self.clock += wavedrive.RETRY
            self.assertEqual((tick(), [c[0] for c in self.calls]), ("", ["halted", "gate"]), "the same refusal is told once")
            self.clock += wavedrive.RETRY
            self.out["gate stderr"] = "BASE REFUSED: o/staging main: red at def (base checker exit 1); dispatch blocked\n"
            self.assertIn("red at def", tick(), "another refusal is told")
            self.rc = {"gate": 4}
            self.clock += wavedrive.RETRY
            self.assertEqual((tick(), self.launched()), ("", []), "an anchor that does not answer is the next tick's")
            self.rc = {}
            tick()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "the gate passed: prepared at the tip as it is now, and launched")
        self.assertEqual(len(self.attention()), 2)
        self.assertEqual(self.ledger(), [(-1, "launch", "launching"), (-1, "launch", "answered")],
                         "a closed gate is no line of the task's: nothing of it was made")

    def test_restarting_on_a_refused_gate_or_queue_repeats_only_the_notice(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rc["gate"] = 1
        self.out["gate stderr"] = "BASE REFUSED: red head\n"
        with self.world():
            for _ in range(2):
                self.assertIn("the launch gate refuses", self.once()[1])
                self.assertEqual([call[0] for call in self.calls], ["halted", "gate"])
            self.queue({"task": "t50", "profile": "sol", "host": "unknown"})
            for _ in range(2):
                self.assertIn("DRIVE QUEUE REFUSED", self.once()[1])
                self.assertEqual(self.calls, [])
        self.assertEqual((len(self.attention()), len(self.queue_alerts())), (4, 2))
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))

    def test_a_prepared_task_is_launched_by_its_own_record_or_left_to_the_coordinator(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "mac"}, {"task": "t51", "profile": "sol", "host": "far"},
                   {"task": "t52", "profile": "sol", "host": "far"}, capacity={"far": 1, "mac": 1})
        self.rows = [row("t50", state="pending"), row("t51", state="pending"), row("t52", state="pending"), row("t44")]
        self.state = "RUNNING"
        self.manifest("t50", "far", B)
        self.manifest("t51", "far", A)
        self.manifest("t52", "far", B)
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the task is prepared on far, and the queue names mac for it: a prepared task launches"
                          " where it was prepared; launch it by hand", out)
            self.assertEqual(self.launched(), [], "far is full, and mac's free slot is not the one this task would take")
            self.rows = self.rows[:3]
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t51 launch: main moved since the task was prepared at {A[:12]} (now {B[:12]}): un-prepared,"
                          " to be prepared again at the tip under its own id", out)
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]],
                             "a stale base is un-prepared, never sent to a launch that can only refuse it; and it keeps its place:"
                             " t52, below it in the file, does not take far's one free place in this pass")
            self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "unprepared"), "a non-final line: the task can come due again")
            self.rows = [self.rows[0], self.rows[2]]  # what wave unprep removed: t51's row and manifest
            os.remove(os.path.join(self.wavedir, "prep", "t51.json"))
            self.once()
            self.assertEqual(self.launched(), [["wave", "prep", self.path, "t51", "--base", B, "--profile", "sol", "--host", "far", *self.held()],
                                               ["wave", "launch", self.path, "t51", "--status", self.launched()[1][5], "--launch-id", "wv-t51-1"]],
                             "...prepared again at the tip under its own id")
            self.assertIn(["refresh", "mac"], self.calls, "the agent host's served checkout is refreshed before the prep")
            self.rows.append(row("t51", state="merged #9"))
            self.once()
            self.assertEqual(self.launched(), [["wave", "launch", self.path, "t52", "--status", self.launched()[0][5], "--launch-id", "wv-t52-1"]],
                             "a task prepared at the tip is launched, not prepared again")
        self.assertEqual(len(self.attention()), 2)

    def reassigned_prep(self) -> str:
        data = wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, split="issue-number", **MIXED)
        data["profiles"] = {**MIXED["profiles"], "neon": {"transport": "cli", "kind": "gemini"}}
        self.write("wave.json", json.dumps(data))
        path, task, opts = waveprep.parse([self.path, "t50", "--base", A, "--profile", "sol",
                                           "--host", "far", "--reassignment-reason", "Needs the far host"])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.record(prep, "ready")
        fields = dict(field.split("=", 1) for field in waveprep.board_fields(prep, "/brief"))
        self.rows = [{"task": task, "fields": fields}]
        self.queue({"task": task, "profile": "sol", "host": "far"})
        return prep.manifest

    def test_stale_reprep_keeps_the_approval_after_a_driver_restart(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual([call[:4] for call in self.launched()], [["wave", "unprep", self.path, "t50"]], out)
            [unprep] = self.launched()
            self.assertEqual(unprep[:-1], ["wave", "unprep", self.path, "t50", "--reassignment-approval"], out)
            self.rows = []
            os.remove(path)  # unprep removed the row and archived the manifest
            with open(self.path) as f:
                edited = json.load(f)
            edited["profiles"]["alias"] = edited["profiles"]["sol"]
            with open(self.path, "w") as f:
                json.dump(edited, f)
            self.queue({"task": "t50", "profile": "alias", "host": "far", "issue": "50"})
            rc, out = self.once()  # a fresh driver reads the ledger
            self.assertEqual(rc, 0, out)
            prep, launch = self.launched()
            self.assertEqual(prep[:-1], ["wave", "prep", self.path, "t50", "--base", B, "--profile", "alias", "--host", "far",
                                         "--issue", "50", *self.held("alias"), "--reassignment-approval"])
            self.assertEqual(json.loads(prep[-1])["reason"], "Needs the far host")
            self.assertEqual(prep[-1], unprep[-1])
            self.assertEqual(launch[:4], ["wave", "launch", self.path, "t50"])
        self.assertEqual(self.attention(), [])

    def test_stale_reprep_can_restart_before_recording_the_result_of_unprep(self) -> None:
        path = self.reassigned_prep()
        execute = self.execute

        def interrupted(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if "unprep" in argv:
                self.rows = []
                os.remove(path)
                raise RuntimeError("driver stopped after unprep")
            return execute(argv, timeout)

        with mock.patch.object(self, "execute", side_effect=interrupted), self.world():
            with self.assertRaisesRegex(RuntimeError, "driver stopped after unprep"):
                self.once()
        with self.world():
            self.assertEqual(self.once()[0], 0)
        self.assertEqual(json.loads(self.launched()[0][-1])["reason"], "Needs the far host")
        self.assertEqual(self.attention(), [])

    def test_stale_reprep_leaves_conflicting_queue_inputs_for_the_coordinator(self) -> None:
        for change in ({"profile": "neon"}, {"host": "mac"}, {"issue": "51"}, {"source": "50"},
                       {"reassignment_reason": "Different reason"}):
            with self.subTest(change=change):
                path = self.reassigned_prep()
                entry = {"task": "t50", "profile": "sol", "host": "far", "reassignment_reason": "Needs the far host"}
                self.queue({**entry, **change})
                with self.world():
                    rc, out = self.once()
                self.assertEqual(rc, 0, out)
                why = ("the task is prepared on far, and the queue names mac" if "host" in change
                       else "the stale re-prep has no matching reassignment approval")
                self.assertIn(f"DRIVE ATTENTION t50 launch: {why}", out)
                self.assertEqual(self.launched(), [])
                self.assertTrue(os.path.isfile(path))
                os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))

    def test_stale_reprep_checks_the_profile_again_after_unprep(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.rows = []
            os.remove(path)
            with open(self.path) as f:
                edited = json.load(f)
            edited["profiles"]["sol"]["effort"] = "high"
            with open(self.path, "w") as f:
                json.dump(edited, f)
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_checks_the_board_profile_before_unprep(self) -> None:
        self.reassigned_prep()
        self.queue({"task": "t50", "profile": "sol", "host": "far", "reassignment_reason": "Needs the far host"})
        self.rows[0]["fields"]["model"] = "gpt-6.1-sol/high"
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_checks_the_host_again_after_unprep(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.rows = []
            os.remove(path)
            self.queue({"task": "t50", "profile": "sol", "host": "mac"})
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_does_not_reuse_a_checkpoint_from_another_wave(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.rows = []
            os.remove(path)
            with open(self.path) as f:
                edited = json.load(f)
            edited["wave"] = "other"
            self.write("wave.json", json.dumps(edited))
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_leaves_a_legacy_board_only_reason_for_the_coordinator(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rows = [row("t50", state="pending", reassignment_reason="Needs the far host")]
        self.manifest("t50", "far", A)
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)
            self.assertEqual(self.launched(), [])
            self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "attention"))

    def test_stale_reprep_accepts_an_explicit_matching_queue_reason_for_legacy_prep(self) -> None:
        path = self.reassigned_prep()
        with open(path) as f:
            manifest = json.load(f)
        approval = manifest.pop("reassignment")
        self.write("prep/t50.json", json.dumps(manifest))
        self.queue({"task": "t50", "profile": "sol", "host": "far", "reassignment_reason": approval["reason"]})
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        [unprep] = self.launched()
        self.assertEqual(unprep[:-1], ["wave", "unprep", self.path, "t50", "--reassignment-approval"])
        self.assertEqual(json.loads(unprep[-1]), approval)
        self.assertEqual(self.attention(), [])

    def test_a_stale_prepared_task_whose_unprep_refuses_is_final_and_an_unknown_one_is_the_next_ticks(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        self.rows = [row("t51", state="pending")]
        self.manifest("t51", "far", A)
        with self.world():
            self.rc["wave unprep"], self.out["wave unprep"] = 4, "WAVE UNPREP UNKNOWN t51: the anchor's registry could not be read; nothing removed\n"
            self.assertEqual(self.once()[1], "", "an unknown un-prepare is said nowhere")
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]])
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "and leaves no ledger line")
            self.rc["wave unprep"] = 1
            self.out["wave unprep"] = "WAVE UNPREP REFUSED t51: the registry holds wv-t51-far-iterate (concluded): a launch reserved it\n"
            out = self.once()[1]
            self.assertIn("its un-prepare refused: WAVE UNPREP REFUSED t51: the registry holds wv-t51-far-iterate (concluded)", out)
            self.assertEqual(self.ledger(), [(wavedrive.LAUNCH, "launch", "attention")])
            self.assertEqual((self.once()[1], self.launched()), ("", []), "final: said once, nothing called again")

    def test_an_unprep_that_stopped_past_the_row_is_finished_before_any_prep(self) -> None:
        """The row's removal landed and its acknowledgement was lost: no row, and a fenced manifest."""
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        self.manifest("t51", "far", A)
        path = os.path.join(self.wavedir, "prep", "t51.json")
        with open(path) as f:
            fenced = json.load(f)
        with open(path, "w") as f:
            json.dump({**fenced, "done": ["ready", "unprepare"]}, f)
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]], "never a prep that would refuse on the manifest")
            self.assertIn("DRIVE ATTENTION t51 launch: an un-prepare of the task stopped before it ended", out)
            self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "unprepared"))
            os.remove(path)
            self.once()
            self.assertEqual([c[:2] for c in self.launched()], [["wave", "prep"], ["wave", "launch"]])

    def test_a_fenced_manifest_with_its_pending_row_is_un_prepared_never_launched(self) -> None:
        """A hand unprep wrote its fence and stopped at the row: the row is still pending, the base still the tip."""
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        self.rows = [row("t51", state="pending")]
        self.manifest("t51", "far", B)
        path = os.path.join(self.wavedir, "prep", "t51.json")
        with open(path) as f:
            fenced = json.load(f)
        with open(path, "w") as f:
            json.dump({**fenced, "done": ["ready", "unprepare"]}, f)
        with self.world():
            out = self.once()[1]
        self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]], "never a launch that would refuse on the fence")
        self.assertIn("DRIVE ATTENTION t51 launch: an un-prepare of the task stopped before it ended", out)

    def test_unprep_reads_the_drivers_launch_turn(self) -> None:
        self.assertEqual(waveunprep.LAUNCH_TURN, wavedrive.LAUNCH)

    def test_a_refresh_that_fails_never_stops_a_prep_and_is_beside_a_prep_that_refuses(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far", "after": ["t50"]})
        with self.world():
            self.rc["refresh"], self.out["refresh"] = 1, "REFRESH REFUSED mac: the skills checkout has diverged from origin/main\n"
            self.once()
            self.assertEqual([c[:2] for c in self.calls if c[0] in ("refresh", "wave")],
                             [["refresh", "mac"], ["wave", "prep"], ["wave", "launch"]], "the prep goes on")
            self.rows = [row("t50", state="merged #7")]
            self.rc["wave prep"], self.out["wave prep"] = 1, "WAVE PREP REFUSED t51: the template part tasks/t51.md does not exist\n"
            out = self.once()[1]
            self.assertIn("launch it by hand (the refresh of mac's skills checkout before it: REFRESH REFUSED mac: the skills checkout"
                          " has diverged from origin/main)", out)

    def test_a_task_whose_prerequisite_ended_without_a_merge_is_told_once_and_the_next_is_served(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42", "t43"]}, {"task": "t51", "profile": "sol", "host": "far"})
        self.rows = [row("t42", state="closed: superseded"), row("t43", state="dropped")]
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task cannot come due: t42, t43, which it comes after, ended without a"
                          " merge (closed); launch it by hand, or take it off the queue", out)
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"], "a task that cannot come due does not hold the queue")
            self.rows.append(row("t51"))
            self.state = "RUNNING"
            self.assertEqual((self.once()[1], self.launched()), ("", []), "final: said once")
        self.assertEqual(len(self.attention()), 1)

    def edit_wave(self, change: Callable[[dict[str, Any]], None]) -> None:
        with open(self.path) as f:
            data = json.load(f)
        change(data)
        with open(self.path, "w") as f:
            json.dump(data, f)

    def tick(self, driver: wavedrive.Driver) -> str:
        """One tick of a driver that keeps running, as wave drive's loop runs it: its startup wave file held."""
        self.calls.clear()
        rc, out, err = captured(driver.round)
        self.assertEqual(rc, 0, out + err)
        return out

    def test_a_wave_file_edited_mid_drive_prepares_nothing_and_is_told_once_until_it_agrees(self) -> None:
        def model(data: dict[str, Any]) -> None:
            data["profiles"]["sol"]["model"] = "gpt-7-sol"

        def default_host(data: dict[str, Any]) -> None:
            data["agent_host"] = "mini"

        def no_hosts(data: dict[str, Any]) -> None:
            data["hosts"] = {}

        drifts = {"profile": (model, "profiles.sol.model is \"gpt-6.1-sol\" in the driver's config and \"gpt-7-sol\" in the file", ["t50"]),
                  "default host": (default_host, "agent_host is \"mac\" in the driver's config and \"mini\" in the file", ["t50", "t51"]),
                  # THE PLACEMENT AT LAUNCH reads the hosts' names, so a box taken out of the file is no final prep refusal.
                  "hosts": (no_hosts, "hosts is \"far\" in the driver's config and \"\" in the file", ["t50", "t51"])}
        for made in ("logs", "msgs"):  # what wave drive's lock makes before its first tick
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        for name, (change, said, drifted) in drifts.items():
            for resolution in ("revert", "restart"):
                with self.subTest(change=name, resolution=resolution):
                    self.edit_wave(lambda data: data.update(profiles={**MIXED["profiles"], "neon": {"transport": "cli", "kind": "gemini"}},
                                                            agent_host="mac", hosts=MIXED["hosts"]))
                    for log in ("drive.jsonl", "attention.jsonl"):
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(os.path.join(self.wavedir, "logs", log))
                    self.rows, self.state = [], "RUNNING"  # a launched t51's worker is mid-turn: nothing of its own to answer
                    self.queue({"task": "t50", "profile": "sol", "host": "mac"}, {"task": "t51", "profile": "neon", "host": "far"})
                    driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    started = self.held()
                    self.edit_wave(change)
                    with self.world():
                        for again in (False, True):
                            out = self.tick(driver)
                            self.assertFalse(any(c[:4] == ["wave", "prep", self.path, "t50"] for c in self.calls), out)
                            if "t51" in drifted:
                                self.assertEqual(self.calls, [], "no refresh, gate read or prep while the file differs")
                            elif not again:
                                self.assertEqual([c[:4] for c in self.launched()], [["wave", "prep", self.path, "t51"],
                                                                                    ["wave", "launch", self.path, "t51"]],
                                                 "a task whose keys agree is prepared as before, past the drifted one")
                                self.rows = [row("t51")]
                            self.assertEqual(self.attention(), [f"the wave file changed since this driver started, so no queued task it"
                                                                f" differs for is prepared: {said}; revert the edit, or restart the driver"
                                                                " to take it"], "told once per difference, whichever tasks it holds")
                        if resolution == "revert":
                            self.edit_wave(lambda data: data["profiles"]["sol"].update(model="gpt-6.1-sol")
                                           or data.update(agent_host="mac", hosts=MIXED["hosts"]))
                            self.tick(driver)
                            expected = started
                        else:
                            self.once()  # a fresh driver loads the edited file
                            expected = self.held()
                    prep = self.launched()[0]
                    self.assertEqual(prep[:4] + prep[-2:], ["wave", "prep", self.path, "t50", *expected], resolution)
                    self.assertEqual(self.ledger(), [(wavedrive.LAUNCH, "launch", status)
                                                     for status in ["launching", "answered"] * 2],
                                     "no final line: the drift never took a task from the driver")

    def test_a_wave_file_that_no_longer_parses_mid_drive_is_one_non_final_line(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with open(self.path) as f:
            kept = f.read()
        with open(self.path, "w") as f:
            f.write("{")
        with self.world():
            for _ in range(2):
                self.tick(driver)
                self.assertEqual(self.calls, [], "nothing refreshed, read or prepared")
            [line] = self.attention()
            self.assertRegex(line, r"^the wave file changed since this driver started, so no queued task it differs for is prepared:"
                                   r" the wave file cannot be read as a wave file \(.+\); revert the edit")
            with open(self.path, "w") as f:
                f.write(kept)
            self.tick(driver)
        self.assertEqual([c[:4] for c in self.launched()], [["wave", verb, self.path, task] for task in ("t50", "t51")
                                                            for verb in ("prep", "launch")])
        self.assertEqual(len(self.attention()), 1)

    def test_prep_classifies_an_edit_during_its_read_and_the_driver_reads_no_file_after_it(self) -> None:
        refusal = ("WAVE PREP REFUSED t50: the wave file changed under the driver: profiles.sol.effort is \"medium\" in the"
                   " driver's config and \"high\" in the file; nothing made\n")
        rival = "WAVE PREP REFUSED t50: open rival PR(s) #9 Fix #50\n"
        execute = self.execute
        answer: tuple[int, str] = (0, "")
        edit: Callable[[dict[str, Any]], None] = lambda _data: None

        def prep_while_edited(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if "prep" in argv and "wave" in argv:
                self.calls.append(argv[argv.index("wave"):])
                self.edit_wave(edit)  # the coordinator's edit lands while prep runs, and stays or is undone at once
                return *answer, ""
            return execute(argv, timeout)

        def high(data: dict[str, Any]) -> None:
            data["profiles"]["sol"]["effort"] = "high"

        for logs in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, logs), exist_ok=True)
        with self.subTest("prep saw the edit, and it was reverted before prep's exit was read"):
            self.queue({"task": "t50", "profile": "sol", "host": "far"})
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            answer = (waveprep.CONFIG_CHANGED, refusal)
            with mock.patch.object(self, "execute", side_effect=prep_while_edited), self.world():
                self.tick(driver)
            self.assertEqual(self.attention(), ["the wave file changed since this driver started, so no queued task it differs for is prepared:"
                                                " profiles.sol.effort is \"medium\" in the driver's config and \"high\" in the file;"
                                                " revert the edit, or restart the driver to take it"])
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "non-final: nothing on the ledger")
            with self.world():
                self.tick(driver)
            self.assertEqual([c[:4] for c in self.launched()], [["wave", "prep", self.path, "t50"], ["wave", "launch", self.path, "t50"]],
                             "the file agrees, so the next tick prepares the task")
        with self.subTest("a refusal of another kind, with an edit made meanwhile, stays final"):
            for log in ("drive.jsonl", "attention.jsonl"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.wavedir, "logs", log))
            self.rows = []
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            answer, edit = (1, rival), high
            with mock.patch.object(self, "execute", side_effect=prep_while_edited), self.world():
                out = self.tick(driver)
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task was not prepared: WAVE PREP REFUSED t50: open rival PR(s) #9", out)
            self.assertEqual(self.ledger(), [(wavedrive.LAUNCH, "launch", "attention")])

    def test_a_refused_prep_is_final_a_refused_launch_is_told_once_and_retried(self) -> None:
        tasks = [{"task": name, "profile": "sol", "host": "far"} for name in ("t50", "t51", "t52")]
        self.queue(tasks[0])
        with self.world():
            self.rc["wave prep"], self.out["wave prep"] = 1, "WAVE PREP REFUSED t50: open rival PR(s) #9 Fix #50\n"
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task was not prepared: WAVE PREP REFUSED t50: open rival PR(s) #9", out)
            self.assertEqual([c[1] for c in self.launched()], ["prep"])
            self.queue(*tasks, capacity={"far": 9})
            self.rc, self.out = {"wave launch": 1}, {"wave launch": "LAUNCH REFUSED far/w1-51: base red at abc\n"}
            out = self.once()[1]
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"],
                             "t50 is final: the next task is the first due; and a refusal that may clear ends the pass, t52 not tried")
            self.queue(*tasks[:2])
            self.assertIn("DRIVE ATTENTION t51 launch: the queued launch was refused and is tried again every 300 s: LAUNCH REFUSED far/w1-51: base red", out)
            self.rows = [row("t51", state="pending")]
            self.assertEqual((self.once()[1], self.launched()), ("", []), "not before its retry time")
            self.clock += wavedrive.RETRY
            self.out = {"wave launch stderr": "fetching\nBASE REFUSED: o/up main: red at abc (base checker exit 1); dispatch blocked\n"}
            out = self.once()[1]
            self.assertEqual([c[1] for c in self.launched()], ["launch"], "a prepared task is launched, not prepared again")
            self.assertNotIn("ATTENTION", out, "told once")
            self.assertEqual(self.ledger()[-1], (-1, "launch", "retry"), "the base gate's refusal is on stderr, and is retried like the launch's own")
            with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
                self.assertIn("BASE REFUSED: o/up main: red at abc", f.read().splitlines()[-1])
            self.clock += wavedrive.RETRY
            self.rc, self.out["wave launch"] = {}, "WAVE LAUNCH t51: launched far/w1-51 worktree /w standing x\n"
            self.assertIn("launch answered", self.once()[1])
        self.assertEqual(len(self.attention()), 2)

    def test_any_other_end_of_a_launch_is_final_and_transient_reads_are_the_next_ticks(self) -> None:
        tasks = [{"task": name, "profile": "sol", "host": "far"} for name in ("t50", "t51", "t52")]
        self.queue(*tasks, capacity={"far": 9})
        with self.world():
            for transient in ({"git fetch": 1}, {"git rev-parse": 1}, {"wave prep": 4}):
                self.rc = dict(transient)
                self.assertEqual(self.once()[1], "", transient)
                self.assertLessEqual(sum(c[:2] == ["wave", "prep"] for c in self.calls), 1,
                                     "a read that did not answer ends the pass: the next task does not ask it again")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))
            for n, (task, rc, said, why) in enumerate((
                    ("t50", 3, "WAVE LAUNCH t50: launched far/w1-50 worktree /w standing x\n", "wave launch exit 3"),
                    ("t51", 4, "LAUNCH UNKNOWN far/w1-51: reservation remains dispatched\n", "wave launch exit 4"),
                    ("t52", 1, "WAVE LAUNCH REFUSED t52: its prep did not finish\n", "wave launch exit 1: WAVE LAUNCH REFUSED t52")), 1):
                self.queue(*tasks[:n], capacity={"far": 9})  # queued one a tick: THE FILL would give all three one end
                self.rc, self.out["wave launch"] = {"wave launch": rc}, said
                out = self.once()[1]
                self.assertIn(f"DRIVE ATTENTION {task} launch: {why}", out)
            self.assertEqual((self.once()[1], self.launched()), ("", []))

    def test_failed_prep_quoting_lease_words_does_not_stop_the_driver(self) -> None:
        """ludics#1259 / #1297: a failed prep stderr quoting former lease-loss words is attention, not LeaseLost."""
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        with self.world():
            self.rc, self.out = {"wave prep": 1}, {"wave prep stderr": "WAVE PREP REFUSED fleet: coordinator lease held by session-other\n"}
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("the queued task was not prepared", out)

    def test_queue_lease_loss_stops_at_each_gated_verb(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        with self.world():
            for step in ("gate", "wave prep", "wave unprep", "wave launch"):
                with self.subTest(step=step):
                    if step.startswith("wave ") and step != "wave prep":
                        self.rows = [row("t51", state="pending")]
                        self.manifest("t51", "far", A if step == "wave unprep" else B)
                    self.rc = {step: 6}
                    rc, out = self.once()
                    self.assertEqual(rc, 1, out)
                    self.assertIn(f"({step} exit 6)", out)
                    self.assertEqual(self.calls[-1][:len(step.split())], step.split())

    def test_pre_start_launch_lease_loss_releases_the_host_hold(self) -> None:
        """ludics#1290: only a proven pre-start exit-6 status releases the launching slot hold."""
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"},
                   capacity={"far": 1})
        self.rows = [row("t50", state="pending")]
        self.manifest("t50", "far", B)
        with self.world():
            self.rc = {"wave launch": 6}
            self.launch_status = {"outcome": "pre-start"}
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("DRIVE t50 launch: launch lease-lost:", out)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost (wave launch exit 6)", out)
            with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
                entries = [json.loads(line) for line in f if line.strip()]
            self.assertEqual([(e["status"], e.get("holds"), e.get("launch_id")) for e in entries],
                             [("launching", "far", "wv-t50-1"), ("lease-lost", None, "wv-t50-1")])
            # Next tick with t50 still pending and off the queue: t51 takes far's 1 slot because the hold is released.
            self.queue({"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 1})
            self.rc, self.launch_status = {}, None
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual([c[:4] for c in self.launched()], [["wave", "prep", self.path, "t51"], ["wave", "launch", self.path, "t51"]])
            # And t50 itself can launch on a later tick once far has capacity, with a new launch_id.
            self.rows = [row("t50", state="pending"), row("t51", state="merged #9")]
            self.queue({"task": "t50", "profile": "sol", "host": "far"}, capacity={"far": 1})
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.launched()[0][self.launched()[0].index("--launch-id") + 1], "wv-t50-2")

    def test_post_start_reserved_and_uncertain_launch_lease_loss_keep_the_host_hold(self) -> None:
        """ludics#1290: post-start, post-reservation, missing, or mismatched exit-6 answers keep the slot hold."""
        bad_statuses: list[tuple[str, dict[str, Any] | None]] = [
            ("post-start", {"outcome": "started"}),
            ("post-reservation", {"outcome": "reserved"}),
            ("uncertain", {"outcome": "uncertain"}),
            ("missing-status", None),
            ("wrong-exit", {"exit": 1, "outcome": "pre-start"}),
            ("wrong-wave", {"wave": "other", "outcome": "pre-start"}),
            ("wrong-task", {"task": "t99", "outcome": "pre-start"}),
            ("wrong-host", {"host": "mac", "outcome": "pre-start"}),
            ("wrong-launch-id", {"launch_id": "wv-t50-99", "outcome": "pre-start"}),
            ("extra-key", {"outcome": "pre-start", "extra": 1}),
        ]
        for name, status in bad_statuses:
            with self.subTest(case=name):
                ledger_file = os.path.join(self.wavedir, "logs", "drive.jsonl")
                if os.path.exists(ledger_file):
                    os.remove(ledger_file)
                self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"},
                           capacity={"far": 1})
                self.rows = [row("t50", state="pending")]
                self.manifest("t50", "far", B)
                with self.world():
                    self.rc = {"wave launch": 6}
                    # Even when stdout quotes pre-start lease refusal prose, the driver never infers pre-start.
                    self.out["wave launch"] = "LAUNCH REFUSED far/w1-50: coordinator lease held by session-other\n"
                    self.launch_status = status
                    rc, out = self.once()
                    self.assertEqual(rc, 1, out)
                    self.assertEqual(self.ledger(), [(-1, "launch", "launching")])
                    # Next tick: t50 becomes attention holding far's 1 slot, so t51 cannot launch.
                    self.rc, self.launch_status = {}, None
                    rc, out = self.once()
                    self.assertEqual(rc, 0, out)
                    self.assertIn("DRIVE ATTENTION t50 launch: a launch of the task was begun and its end was not recorded", out)
                    self.assertEqual(self.launched(), [], f"{name}: t51 must not launch while t50 holds far")

    def test_a_launch_that_may_have_started_a_worker_holds_its_hosts_slot_until_its_row_says(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"},
                   {"task": "t52", "profile": "sol", "host": "far"}, capacity={"far": 1})
        with self.world():
            self.rc, self.out = {"wave launch": 3}, {"wave launch": "WAVE LAUNCH NOTE t50: the row is not set (board set exit 1)\n"
                                                                    "WAVE LAUNCH t50: launched far/w1-50 worktree /w standing x\n"}
            self.assertIn("DRIVE ATTENTION t50 launch: wave launch exit 3", self.once()[1])
            self.rc, self.out = {}, {}
            for rows in ([], [row("t50", state="pending")]):
                self.rows = rows
                self.assertEqual((self.once()[1], self.launched()), ("", []), f"t50's worker may be running, and its row does not say so: {rows}")
            self.rows = [row("t50", state="launched")]
            self.state = "RUNNING"
            self.assertEqual((self.once()[1], self.launched()), ("", []), "the coordinator set the row: it holds the slot itself, once")
            self.rows = [row("t50", state="merged #9")]
            self.rc, self.out = {"wave launch": 1}, {"wave launch": "WAVE LAUNCH REFUSED t51: its prep did not finish\n"}
            self.assertIn("DRIVE ATTENTION t51 launch: wave launch exit 1: WAVE LAUNCH REFUSED t51", self.once()[1])
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51", "t52", "t52"],
                             "the verb's own refusal started nothing, and holds no slot: t52 is tried in the same pass")

    def test_a_launch_a_stopped_driver_left_unfinished_is_told_and_holds_its_slot(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 1})

        def dies(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[1:4] == ["--lease-status", "wave", "launch"]:
                raise KeyboardInterrupt
            return self.execute(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=dies), self.assertRaises(KeyboardInterrupt):
            self.once()
        self.assertEqual(self.ledger(), [(-1, "launch", "launching")], "the launch is on record before it is made")
        self.rows = [row("t50", state="pending")]
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: a launch of the task was begun and its end was not recorded (the driver stopped"
                          " meanwhile): read its worker's status on far; the task is yours from here", out)
            self.assertEqual(self.launched(), [], "not launched again, and its slot is held: t51 waits")
            self.assertEqual((self.once()[1], self.launched()), ("", []))
            self.rows = [row("t50", state="dropped")]
            self.once()
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"])

    def queue_alerts(self) -> list[dict[str, Any]]:
        """The attention records a refused queue file wrote (task ``queue.json``)."""
        try:
            with open(os.path.join(self.wavedir, "logs", "attention.jsonl"), encoding="utf-8") as f:
                records = [json.loads(line) for line in f if line.strip()]
        except FileNotFoundError:
            return []
        return [r for r in records if r.get("task") == "queue.json"]

    def test_the_queue_file_is_a_fail_closed_allowlist_said_once(self) -> None:
        good = {"task": "t50", "profile": "sol", "host": "far"}
        with self.world():
            self.assertEqual(self.once()[1], "", "no queue file: nothing is launched")
            for tasks, capacity, why in (([{**good, "extra": 1}], None, "takes task, profile and optionally host, hosts, legs,"),
                                         # THE PLACEMENT AT LAUNCH: one named box, a list of them, or neither.
                                         ([{**good, "hosts": ["mac"]}], None, "hosts is a nonempty list of distinct box names, in place of host"),
                                         ([{"task": "t50", "profile": "sol", "hosts": list[str]()}], None, "hosts is a nonempty list"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far", "far"]}], None, "hosts is a nonempty list"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["-x"]}], None, "hosts is a nonempty list"),
                                         ([{"task": "t50", "profile": "sol", "hosts": "far"}], None, "triage_boxes and hosts lists of text"),
                                         ([{**good, "host": ""}], None, "host is a box name; leave it out for the driver to place the task"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far", "rog"]}], None, "host 'rog' has no capacity"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far", "rog"]}], {"far": 1, "rog": 1},
                                          "hosts names 'rog', which is neither the wave file's agent host nor one of its hosts (it has: far)"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far"], "legs": ["far"]}], None,
                                          "its hosts are all legs of it"),
                                         ([{"task": "t50", "profile": "sol", "legs": ["far"]}], {"far": 1},
                                          "names no host, and no box with a capacity is open to it"),
                                         ([{"task": "t50", "profile": "sol"}], {"rog": 1}, "names no host, and no box with a capacity is open"),
                                         ([good, good], None, "is queued twice"), ([{**good, "task": "5x"}], None, "is no task id"),
                                         ([{**good, "profile": "opus"}], None, "is a native entry, which takes task and optionally"
                                                                               " profile, after, tier, acceptance, stage, triage, triage_boxes: the driver"
                                                                               " prepares nothing for it"),
                                         ([{**good, "tier": "D4"}], None, "tier is one of D1, D1/D2, D2, D2/D3, D3, not 'D4'"),
                                         ([{**good, "tier": ""}], None, "tier is one of"),
                                         ([{**good, "tier": 2}], None, "its values are text"),
                                         ([{**good, "reassignment_reason": " "}], None, "reassignment_reason needs a nonblank single line"),
                                         ([{**good, "reassignment_reason": "line\nline"}], None, "reassignment_reason needs a nonblank single line"),
                                         ([{**good, "reassignment_reason": True}], None, "its values are text"),
                                         ([{"task": "t53", "profile": "opus", "tier": "d2"}], None, "tier is one of"),
                                         ([{"task": "t50", "legs": ["gpu-box"]}], None, "is a native entry, which takes task"),
                                         ([{**good, "profile": "astra"}], None, "profile 'astra' is no profile of the wave file"),
                                         ([{**good, "host": "rog"}], None, "host 'rog' has no capacity"),
                                         ([{**good, "issue": "1", "source": "2"}], None, "names both an issue and a source"),
                                         ([{**good, "after": "t42"}], None, "legs, after, triage_boxes and hosts lists of text"),
                                         # A TRIAGE ENTRY: prep's --triage reason, and its boxes only beside one.
                                         ([{**good, "triage": " "}], None, "triage (the triage reason wave prep --triage takes) needs a"
                                                                          " nonblank single line"),
                                         ([{**good, "triage": "red\nred"}], None, "triage (the triage reason"),
                                         ([{**good, "triage": True}], None, "its values are text"),
                                         ([{**good, "triage_boxes": ["far"]}], None, "triage_boxes is a nonempty list of distinct box"
                                                                                  " names, beside a triage reason only"),
                                         ([{**good, "triage": "red", "triage_boxes": list[str]()}], None, "triage_boxes is a nonempty list"),
                                         ([{**good, "triage": "red", "triage_boxes": ["far", "far"]}], None, "triage_boxes is a nonempty"),
                                         ([{**good, "triage": "red", "triage_boxes": ["-x"]}], None, "triage_boxes is a nonempty"),
                                         ([{**good, "triage": "red", "triage_boxes": "far"}], None, "triage_boxes and hosts lists of text"),
                                         ([{"task": "t53", "profile": "opus", "triage_boxes": ["far"]}], None, "triage_boxes is a nonempty"),
                                         ([{**good, "after": ["42"]}], None, "after takes task ids"),
                                         ([{**good, "after": ["t50"]}], None, "comes after itself"),
                                         ([{**good, "task": "t49", "after": ["t50"]}, good], None, "is queued after a task that waits on it"),
                                         ([good], {"far": -1}, "capacity.far must be a whole number of workers, at least 0 (0 drains the box)"),
                                         ([good], dict[str, int](far=False), "capacity.far must be a whole number of workers")):
                self.queue(*tasks, capacity=capacity)
                driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
                self.calls.clear()
                before = self.queue_alerts()
                _, out, _ = captured(lambda d=driver: d.round() + d.round() + d.round())
                self.assertEqual(out.count("DRIVE QUEUE REFUSED wv: "), 1, "a driver says a refused queue once")
                self.assertIn(why, out)
                told = self.queue_alerts()[len(before):]
                self.assertEqual(len(told), 1, "and writes one attention record for it, which ends the heartbeat's sleep")
                self.assertEqual((told[0]["task"], told[0]["turn"]), ("queue.json", wavedrive.LAUNCH))
                self.assertIn(why, told[0]["why"])
                self.assertEqual(self.launched(), [], "and launches nothing")
            with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
                f.write('{"tasks": [], "queue": 1}')
            self.assertIn("is one object with the keys capacity, tasks and no other", self.once()[1])
            self.queue(good)
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s"}, **MIXED), f)
            self.calls.clear()
            self.assertIn("names no vars.MAIN, the branch a queued task is prepared at", self.once()[1])
            self.assertEqual(self.launched(), [])
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
            self.queue(good)
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "a queue that reads again is served")
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, transport="cli", kind="codex", **MIXED), f)
            self.queue({"task": "t53"})
            self.assertIn("takes task, profile and optionally", self.once()[1], "with no profile, a CLI wave's entry is a CLI one")

    def test_queue_acceptance_measurement_forwarding_cues_refusals_and_manifest_mismatch(self) -> None:
        good = {"task": "t50", "profile": "sol", "host": "far"}
        with self.world():
            # Invalid acceptance value refused.
            self.queue({**good, "acceptance": "fast"})
            self.assertIn("acceptance is one of measurement", self.once()[1])
            # Measurement acceptance without reviewer in wave.json refused.
            self.queue({**good, "acceptance": "measurement"})
            self.assertIn("acceptance 'measurement' needs a configured reviewer", self.once()[1])
            # Configure reviewer and verify CLI forwarding + native cue.
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"},
                                    review={"kind": "claude", "model": "opus"}, **MIXED), f)
            self.queue({"task": "t51", "profile": "opus", "tier": "D2", "acceptance": "measurement"},
                       {**good, "acceptance": "measurement"})
            out = self.once()[1]
            self.assertIn("wave prep --tier D2 --acceptance measurement", out)
            preps = [c for c in self.launched() if c[:2] == ["wave", "prep"]]
            self.assertEqual(len(preps), 1)
            self.assertIn("--acceptance", preps[0])
            self.assertEqual(preps[0][preps[0].index("--acceptance") + 1], "measurement")
            # Pending row whose manifest acceptance disagrees with queue.json raises attention and launches nothing.
            self.rows = [row("t52", state="pending")]
            os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
            manifest_path = os.path.join(self.wavedir, "prep", "t52.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({
                    "task": "t52", "wave": "wv", "acceptance": "measurement", "done": ["manifest", "ready"],
                    "launch": {
                        "wave": "wv", "repository": "o/staging", "main": "main", "transport": "cli", "kind": "codex",
                        "model": "gpt-6.1-sol", "effort": "medium", "host": "far", "remote": True,
                        "host_checkout": "/home/u/repo", "scratch": "/home/u/wave-scratch/wv/t52",
                        "worker": "w1-52", "branch": "codex/w1-52", "base": A,
                        "worktree": "/home/u/repo-worktrees/w1-52", "number": "52", "issue_ref": "o/up#52",
                        "allow_rival": [], "standing": "wv-t52-far-iterate", "legs": [],
                    },
                }, f)
            self.queue({"task": "t52", "profile": "sol", "host": "far"})
            self.calls.clear()
            out = self.once()[1]
            self.assertIn("prepared with acceptance='measurement', and the queue names acceptance='standard'", out)
            self.assertEqual(self.launched(), [])
            # Rowless fenced unprep manifest whose acceptance disagrees with queue.json also raises attention.
            self.rows = []
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({"task": "t52", "wave": "wv", "acceptance": "measurement", "done": ["manifest", "unprepare"]}, f)
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.calls.clear()
            out = self.once()[1]
            self.assertIn("prepared with acceptance='measurement', and the queue names acceptance='standard'", out)
            self.assertEqual(self.launched(), [])

    def test_queue_stage_forwarding_cues_refusals_and_manifest_mismatch(self) -> None:
        """waveprep.py's THE STAGE through the queue (ludics#1491): two stages of one issue, each its own
        prep; a bad stage refuses the file; a prepared stage the entry no longer names is attention."""
        with self.world():
            for entry, why in (({"issue": "147", "stage": "S1"}, "stage is lowercase letters and digits"),
                               ({"issue": "147", "stage": 1}, "its values are text"),
                               ({"source": "147", "stage": "s1"}, "stage is for an issue task")):
                self.queue({"task": "t147a", "profile": "sol", "host": "far", **entry})
                self.assertIn(why, self.once()[1])
            self.queue({"task": "t147a", "profile": "sol", "host": "far", "issue": "147", "stage": "s1"},
                       {"task": "t147c", "profile": "opus", "after": ["t147a"], "stage": "s3"},
                       {"task": "t147b", "profile": "sol", "host": "far", "issue": "147", "stage": "s2", "after": ["t147a"]})
            self.once()
            self.assertEqual(self.launched()[0], ["wave", "prep", self.path, "t147a", "--base", B, "--profile", "sol", "--host", "far",
                                                  "--issue", "147", "--stage", "s1", *self.held()])
            self.rows = [row("t147a", state="merged")]
            self.calls.clear()
            out = self.once()[1]
            self.assertIn("t147c is due: launch it (its after tasks t147a merged, launches not halted, the launch gate open):"
                          " wave prep --stage s3, then gate --wait", out)
            self.assertEqual(self.launched()[0], ["wave", "prep", self.path, "t147b", "--base", B, "--profile", "sol", "--host", "far",
                                                  "--issue", "147", "--stage", "s2", *self.held()])
            # A prepared task whose recorded stage is not its entry's is told and not launched; it is no
            # final line, so the entry corrected to the prepared stage launches on the next tick, same ledger.
            self.rows = [row("t52", state="pending")]
            self.state = "RUNNING"
            for recorded, queued, said in (("s1", {}, "prepared with stage 's1', and the queue names no stage"),
                                           ("", {"stage": "none"}, "prepared with no stage, and the queue names stage 'none'")):
                with self.subTest(recorded=recorded, queued=queued):
                    if os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")):
                        os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
                    self.manifest("t52", "far", B)
                    path = os.path.join(self.wavedir, "prep", "t52.json")
                    with open(path, encoding="utf-8") as f:
                        manifest = json.load(f)
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump({**manifest, **({"stage": recorded} if recorded else {})}, f)
                    self.queue({"task": "t52", "profile": "sol", "host": "far", **queued})
                    out = self.once()[1]
                    self.assertIn(f"DRIVE ATTENTION t52 launch: the task is {said}", out)
                    self.assertEqual(self.launched(), [])
                    self.queue({"task": "t52", "profile": "sol", "host": "far", **({"stage": recorded} if recorded else {})})
                    out = self.once()[1]
                    self.assertNotIn("prepared with", out)
                    self.assertEqual(self.launched()[0][:4], ["wave", "launch", self.path, "t52"], out)

class Heartbeat(unittest.TestCase):
    def test_both_drivers_start_under_a_shared_probe(self) -> None:
        flock = fcntl.flock
        for name, verb, args, stop, started in (
            ("drive", wavedrive.cmd_drive, ["--once"], "drive.stop", "DRIVE STOPPED"),
            ("loop-cc", waveloop.cmd_loop, ["cc"], "loops.stop", "LOOP cc STOPPED"),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "wave.json")
                with open(path, "w") as f:
                    json.dump(wave_data(d), f)
                cfg = load_config(SCRIPT, {"HOME": d})
                logs = os.path.join(d, "logs")
                os.makedirs(logs)
                lock_path = os.path.join(logs, f"{name}.lock")
                open(lock_path, "a").close()
                open(os.path.join(d, stop), "a").close()
                with (mock.patch.object(wave, "time", wraps=time) as retry_time,
                      mock.patch.object(waveloop, "listing", return_value=Done(0, "[]"))):
                    retry_time.monotonic.return_value = 0

                    def start_under_probe(fd: int, mode: int) -> None:
                        flock(fd, mode)
                        if mode == fcntl.LOCK_SH | fcntl.LOCK_NB:
                            def release_probe(_: float) -> None:
                                flock(fd, fcntl.LOCK_UN)

                            retry_time.sleep.side_effect = release_probe
                            rc, out, err = captured(verb, cfg, [path, *args])
                            self.assertEqual(rc, 0, out + err)
                            self.assertIn(started, out)

                    with mock.patch.object(fcntl, "flock", side_effect=start_under_probe):
                        self.assertIs(wave.lock_held(lock_path), False)
                    retry_time.sleep.assert_called_once()

    def test_plain_tick_skips_loop_probes_and_preserves_the_previous_sample(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            loaded = wave.load_wave(path, "heartbeat")
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            open(wave.loop_lock(loaded, "cc"), "a").close()
            state_path = os.path.join(logs, "heartbeat.last")
            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", return_value=[]),
                  mock.patch.object(wave, "lock_held", wraps=wave.lock_held) as probe):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertEqual(rc, 0, out)
                probe.assert_called_once_with(os.path.join(logs, "drive.lock"))
                with open(state_path) as f:
                    state = json.load(f)
                self.assertNotIn("loop_running", state)
                state["loop_running"] = {"cc": True}
                with open(state_path, "w") as f:
                    json.dump(state, f)
                with open(wave.loop_log(loaded, "cc"), "w") as f:
                    f.write("LOOP cc STOPPED (stop file)\n")
                probe.reset_mock()
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertEqual(rc, 0, out)
                self.assertIn("LOOP cc STOPPED", out)
                probe.assert_called_once_with(os.path.join(logs, "drive.lock"))
                self.assertEqual(wave.saved_loop_running(wave.saved_read(state_path)), {"cc": True})

    def test_until_attention_catches_a_stop_after_a_saved_unlocked_sample(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            logs = os.path.join(d, "logs")
            stamp = "2026-11-23T12:00:00Z"
            wave.save_heartbeat_state(
                os.path.join(logs, "heartbeat.last"), at=stamp, checked_at=stamp, read=[],
                parts={"board rows": [], "prs": ["exit=0"], "halted": ["exit=0"],
                       "loops": ["HEARTBEAT loop cc: no log yet"], "driver": []},
                loop_running={"cc": False},
            )
            with open(os.path.join(logs, "loop-cc.lock"), "a") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX)

                def drop_loop(_: wave.Wave, _seconds: float) -> None:
                    fcntl.flock(held.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[]),
                      mock.patch.object(wave, "clock", side_effect=[0.0, 0.0, 1.0]),
                      mock.patch.object(wave, "nap", side_effect=drop_loop)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "1", "--until-attention", "--max-quiet", "1"])
            self.assertEqual(rc, 0, out)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc stopped\n"), out)

    def test_the_drivers_state_and_each_new_attention_line_are_printed_once(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            with mock.patch.object(wave, "run", return_value=Done(0, "")), mock.patch.object(wave, "board_rows", return_value=[]):
                _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertNotIn("HEARTBEAT drive", out, "a wave no driver served prints no driver line")
                os.makedirs(os.path.join(d, "logs"), exist_ok=True)
                attention = os.path.join(d, "logs", "attention.jsonl")
                with open(os.path.join(d, "logs", "drive.log"), "w") as f:
                    f.write("2026-11-13T12:00:00Z DRIVE t42 turn 0: request answered: assigned\n")
                with open(attention, "w") as f:
                    f.write(json.dumps({"task": "t42", "turn": 1, "why": "no marker", "file": "/m/t42-1.md"}) + "\n")
                with open(os.path.join(d, "logs", "drive.lock"), "a") as held:
                    fcntl.flock(held.fileno(), fcntl.LOCK_EX)
                    _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertIn("HEARTBEAT drive: running; 2026-11-13T12:00:00Z DRIVE t42 turn 0: request answered: assigned\n", out)
                self.assertIn("HEARTBEAT attention t42 turn 1: no marker (/m/t42-1.md)\n", out)
                _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
                self.assertIn("HEARTBEAT drive: NOT RUNNING; ", out)
                self.assertNotIn("HEARTBEAT attention", out, "a line is printed by one heartbeat")
                with open(attention, "a") as f:
                    f.write(json.dumps({"task": "t43", "turn": 0, "why": "ORPHANED"}) + "\n")
                started = time.monotonic()
                _, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600"])
                self.assertLess(time.monotonic() - started, 5, "a new attention line ends the sleep")
                self.assertIn("HEARTBEAT attention t43 turn 0: ORPHANED\n", out)
                self.assertRegex(out.rstrip("\n").split("\n")[-1], r"^HEARTBEAT wv ")

    def test_an_attention_line_names_the_session_its_record_carries(self) -> None:
        """ludics#1452: a record's string session prints as ``session=<sid>`` beside the turn; an absent,
        empty or non-string one prints none."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            os.makedirs(os.path.join(d, "logs"))
            open(os.path.join(d, "logs", "drive.lock"), "a").close()
            with open(os.path.join(d, "logs", "attention.jsonl"), "w") as f:
                for record in ({"task": "t42", "turn": 1, "session": "0199-b", "why": "no marker", "file": "/m/t42-1.md"},
                               {"task": "t42", "turn": -2, "session": "0199-b", "why": "superseded"},
                               {"task": "t43", "turn": 0, "why": "ORPHANED"},
                               {"task": "t44", "turn": 0, "session": "", "why": "empty"},
                               {"task": "t45", "turn": 0, "session": 7, "why": "not a string"}):
                    f.write(json.dumps(record) + "\n")
            _, lines = wave.driver_lines(wave.load_wave(path, "heartbeat"))
            self.assertEqual(lines, ["HEARTBEAT attention t42 turn 1 session=0199-b: no marker (/m/t42-1.md)",
                                     "HEARTBEAT attention t42 deliver session=0199-b: superseded",
                                     "HEARTBEAT attention t43 turn 0: ORPHANED",
                                     "HEARTBEAT attention t44 turn 0: empty",
                                     "HEARTBEAT attention t45 turn 0: not a string"])

    def test_the_default_sleep_is_twenty_minutes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            with mock.patch.object(wave, "run", return_value=Done(0, "")), mock.patch.object(wave, "board_rows", return_value=[]), \
                    mock.patch.object(wave, "nap") as nap:
                captured(wave.cmd_heartbeat, cfg, [path])
                captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600"])
            self.assertEqual([c.args[1] for c in nap.call_args_list], [1200, 600], "no --sleep is 1200 s; --sleep still sets it")

    def test_a_tick_that_reads_as_the_last_full_read_prints_one_line(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            os.makedirs(os.path.join(d, "logs"))
            loop = os.path.join(d, "logs", "loop-cc.log")
            with open(loop, "w") as f:
                f.write("LOOP PASS cc at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            world: dict[str, Any] = {
                "prs": "o/staging#7 rounds=2 ci=green branch=current head=12m merge-build=40s/1800s claude/w1-7: T\n"
                       "PRS o/staging: 1 open PR listed above: #7\n",
                "halted": (1, "HALTED red at abc\n"), "rows": [["t7", [["state", "reviewing"]]]]}

            def fake(argv: list[str], **_: Any) -> Done:
                return Done(0, world["prs"]) if argv[1] == "prs" else Done(*world["halted"])

            def tick() -> str:
                with (mock.patch.object(wave, "run", side_effect=fake),
                      mock.patch.object(wave, "board_rows", side_effect=lambda *_: world["rows"], create=True)):  # pyright: ignore[reportUnknownLambdaType]
                    return captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])[1]

            unchanged = (r"\AHEARTBEAT wv \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ unchanged since \d{4}-\S+Z \(prs exit=0, halted exit=[01],"
                         r" (no driver|drive running|drive NOT RUNNING)\): the last full read is " + re.escape(os.path.join(d, "logs", "heartbeat.last")) + r"\n\Z")
            out = tick()
            self.assertIn("o/staging#7 rounds=2", out, "the first tick is a full read")
            self.assertNotIn("changed since", out, "with no saved read there is nothing to differ from")
            world["prs"] = world["prs"].replace("head=12m", "head=22m").replace("40s/", "640s/")
            out = tick()
            self.assertRegex(out, unchanged, "the head's age and a build's elapsed time move with the clock alone")
            with open(os.path.join(d, "logs", "heartbeat.last")) as f:
                self.assertIn("o/staging#7 rounds=2 ci=green branch=current head=12m merge-build=40s/1800s claude/w1-7: T", json.load(f)["read"])
            lock = os.path.join(d, "logs", "drive.lock")

            def write(file: str, text: str) -> None:
                with open(file, "a") as f:
                    f.write(text)

            for part, change in (
                    ("prs", lambda: world.update(prs=world["prs"].replace("rounds=2", "rounds=3"))),
                    ("halted", lambda: world.update(halted=(0, "launches were not halted\n"))),
                    (r'board rows \(t7 reviewing→merged\)', lambda: world.update(rows=[["t7", [["state", "merged #7"]]]])),
                    ("loops", lambda: write(loop, "LOOP RED cc at def\n")),
                    ("driver", lambda: write(lock, "")),
                    ("driver", lambda: write(os.path.join(d, "logs", "drive.log"), "2026-11-15T12:00:00Z DRIVE t7 launch: launch cued: x\n"))):
                change()
                out = tick()
                self.assertRegex(out, rf"\AHEARTBEAT changed since \S+: {part}\n", part)
                self.assertRegex(out.rstrip("\n").split("\n")[-1], r"^HEARTBEAT wv \S+Z$", "a full read ends with the time")
                self.assertRegex(tick(), unchanged, f"and once {part} is read, the next quiet tick is one line again")
            for _ in range(2):  # a new record, even with an earlier one's text, is a full read
                write(os.path.join(d, "logs", "attention.jsonl"), json.dumps({"task": "t8", "turn": -1, "why": "t8 is due: launch it"}) + "\n")
                out = tick()
                self.assertIn("changed since", out)
                self.assertIn("HEARTBEAT attention t8 launch: t8 is due: launch it\n", out)
                self.assertRegex(tick(), unchanged)
            world["rows"] = None
            out = tick()
            self.assertIn("HEARTBEAT board: did not read, so this tick is not called unchanged\n", out)
            self.assertIn("o/staging#7 rounds=3", out)
            world["rows"] = [["t7", [["state", "merged #7"]]]]
            self.assertRegex(tick(), unchanged, "an unread board saved nothing: the saved read still stands")
            for torn in ("{", json.dumps({"v": 0, "at": "x", "parts": {}})):
                with open(os.path.join(d, "logs", "heartbeat.last"), "w") as f:
                    f.write(torn)
                out = tick()
                self.assertIn("o/staging#7 rounds=3", out, "a torn or other-version state file is no saved read")
                self.assertNotIn("changed since", out)

    def test_changed_rows_are_named_with_a_bounded_line(self) -> None:
        old = [[f"t{n}", [["state", "launched"]]] for n in range(8)]
        new = [[f"t{n}", [["state", "merged #7"]]] for n in range(8)]
        self.assertEqual(wave.changed_board_rows(old, new),
                         'board rows (t0 launched→merged; t1 launched→merged; t2 launched→merged; '
                         't3 launched→merged; t4 launched→merged; +3 more)')
        self.assertEqual(wave.changed_board_rows([["gone", []], ["same", [["pr", "1"]]]],
                                               [["new", []], ["same", [["pr", "2"]]]]),
                         'board rows (gone removed; new added; same fields changed)')
        self.assertEqual(wave.changed_board_rows([["t7", [["state", "pending"]]], ["t7", [["state", "merged"]]]],
                                               [["t7", [["state", "launched"]]], ["t7", [["state", "merged"]]]]),
                         "board rows", "duplicate-task changes must not print empty parentheses")
        line = wave.changed_board_rows([], [["x\n" + "y" * 1000, []]])
        self.assertNotIn("\n", line)
        self.assertLess(len(line), 100)
        self.assertEqual(wave.changed_board_rows(None, []), "board rows (previous rows unavailable)")

    def test_reads_print_whole_with_their_exits_and_the_time_last(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            os.makedirs(os.path.join(d, "logs"))
            with open(os.path.join(d, "logs", "loop-cc.log"), "w") as f:
                f.write("one\nlast line\n\n")
            cfg = load_config(SCRIPT, {"HOME": d})

            def fake(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    return Done(0, "\n".join(f"#{n} PR line" for n in range(30)) + "\n")
                return Done(3, "")

            with mock.patch.object(wave, "run", side_effect=fake), mock.patch.object(wave, "board_rows", return_value=[]):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "0"])
        self.assertEqual(rc, 0)
        lines = out.rstrip("\n").split("\n")
        self.assertEqual(len([l for l in lines if l.endswith("PR line")]), 30)
        self.assertIn("HEARTBEAT prs exit=0", lines)
        self.assertIn("HEARTBEAT halted exit=3", lines)
        self.assertIn("HEARTBEAT loop cc: last line", lines)
        self.assertRegex(lines[-1], r"^HEARTBEAT wv \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_until_attention_exits_on_new_attention_after_unchanged_ticks(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            with open(os.path.join(logs, "loop-cc.log"), "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            with open(os.path.join(logs, "drive.log"), "w") as f:
                f.write("2026-11-23T12:00:00Z DRIVE t7 turn 0: review answered\n")
            attention = os.path.join(logs, "attention.jsonl")
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            ticks: list[float] = []
            checked_stamps: list[str] = []

            def fake_clock() -> float:
                return now[0]

            def fake_sleep(dt: float) -> None:
                now[0] += dt
                # Append an attention record mid-way through sleep 4 (after 3 unchanged ticks at 600, 1200, 1800).
                if now[0] >= 1900.0 and not os.path.exists(attention):
                    with open(attention, "w") as f:
                        f.write(json.dumps({"task": "t7", "turn": 2, "why": "needs design", "file": "/m/t7-2.md"}) + "\n")

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    ticks.append(now[0])
                    state_file = os.path.join(logs, "heartbeat.last")
                    if os.path.exists(state_file):
                        with open(state_file) as f:
                            checked_stamps.append(str(json.load(f).get("checked_at", "")))
                    return Done(0, "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\nPRS o/staging: 1 open\n")
                return Done(0, "launches open\n")

            def fake_utc() -> str:
                return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000 + int(now[0])))

            with open(os.path.join(logs, "drive.lock"), "a") as dlock, open(os.path.join(logs, "loop-cc.lock"), "a") as llock:
                fcntl.flock(dlock.fileno(), fcntl.LOCK_EX)
                fcntl.flock(llock.fileno(), fcntl.LOCK_EX)
                with (mock.patch.object(wave, "run", side_effect=fake_run),
                      mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                      mock.patch.object(wave, "clock", side_effect=fake_clock),
                      mock.patch.object(wave, "sleep", side_effect=fake_sleep),
                      mock.patch.object(wave, "utc_now", side_effect=fake_utc)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            # Baseline at t=0, unchanged ticks at 600, 1200, 1800, then early wake right at t=1900.
            self.assertEqual(ticks, [0.0, 600.0, 1200.0, 1800.0, 1900.0])
            self.assertEqual(len(set(checked_stamps)), 4, "each quiet tick updated heartbeat.last's checked_at")
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: attention")
            self.assertIn("HEARTBEAT attention t7 turn 2: needs design (/m/t7-2.md)", lines)
            self.assertIn("HEARTBEAT prs exit=0", lines)
            self.assertRegex(lines[-1], r"^HEARTBEAT wv \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            with open(os.path.join(logs, "heartbeat.last")) as f:
                saved = json.load(f)
            self.assertEqual(saved["at"], saved["checked_at"])

    def test_until_attention_exits_on_done_row_and_ignores_live_changes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            rows_by_tick: list[list[Any]] = [
                [["t0", [["state", "merged #1"]]], ["t7", [["state", "reviewing"]]]],
                [["t0", [["state", "merged #1"]]], ["t7", [["state", "merging"], ["pr", "14"]]]],
                [["t0", [["state", "closed"]]], ["t7", [["state", "merging"], ["pr", "14"]]]],
                [["t0", [["state", "closed"]]], ["t7", [["state", "merging"], ["pr", "14"]]]],
                [["t0", [["state", "closed"]]], ["t7", [["state", "merged #14"]]], ["t8", [["state", "dropped"]]]],
            ]
            seen_times: list[float] = []

            def fake_sleep(dt: float) -> None:
                now[0] += dt

            def fake_rows(*_: Any) -> list[Any]:
                seen_times.append(now[0])
                return rows_by_tick[min(len(seen_times) - 1, len(rows_by_tick) - 1)]

            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=fake_sleep)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            # t=0 baseline (t0 already merged), t=600 live+field change, t=1200 done->done, t=1800 quiet, t=2400 t7+t8 reach done.
            self.assertEqual(seen_times, [0.0, 600.0, 1200.0, 1800.0, 2400.0])
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: board done (t7 merged; t8 dropped)")
            self.assertRegex(lines[1], r"^HEARTBEAT changed since \S+: board rows \(t0 merged→closed; t7 reviewing→merged; t8 added\)$")
            self.assertRegex(lines[-1], r"^HEARTBEAT wv \S+Z$")

    def test_until_attention_skips_a_done_row_only_the_coordinator_closes(self) -> None:
        # wave-20261205-ludics: 21 wakes, each "board done" for a native row the coordinator had closed itself.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})

            def live(task: str, transport: str | None) -> list[Any]:
                return [task, [["state", "reviewing"], *([["transport", transport]] if transport else [])]]

            def merged(task: str, transport: str | None) -> list[Any]:
                return [task, [["state", f"merged #{task[1:]}"], *([["transport", transport]] if transport else [])]]

            rows_by_tick: list[list[Any]] = [
                [live("t1", "subagent"), live("t2", "app"), live("t3", "cli"), live("t4", None), live("t5", "coordinator")],
                [merged("t1", "subagent"), live("t2", "app"), live("t3", "cli"), live("t4", None), live("t5", "coordinator")],
                [merged("t1", "subagent"), merged("t2", "app"), live("t3", "cli"), live("t4", None), live("t5", "coordinator"),
                 merged("t6", "subagent")],
                [merged("t1", "subagent"), merged("t2", "app"), merged("t3", "cli"), merged("t4", None), merged("t5", "coordinator"),
                 merged("t6", "subagent")],
            ]
            now = [0.0]
            seen: list[float] = []

            def rows(*_: Any) -> list[Any]:
                seen.append(now[0])
                return rows_by_tick[min(len(seen) - 1, len(rows_by_tick) - 1)]

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                                             now=now, prs_or_run="", rows=rows)
            self.assertEqual(rc, 0)
            self.assertEqual(seen, [0.0, 600.0, 1200.0, 1800.0], "a native, an app and an added native done row end no sleep")
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: board done (t3 merged; t4 merged; t5 merged)",
                             "a CLI row, a row of no transport and one of a transport outside the allowlist wake")
            self.assertRegex(lines[1], r"^HEARTBEAT changed since \S+: board rows \(t1 reviewing→merged; t2 reviewing→merged; ",
                             "the rows closed in silence are still in the wake's diff")

    def test_until_attention_wakes_once_on_a_pr_newly_due_for_convergence(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            note = converge_note("5", "unknown", "5")
            self.assertIn(" -- CONVERGE: ", note)

            def read(*prs: tuple[int, str], closed: bool = True) -> str:
                """A ``prs`` read as ``cmd_prs`` prints it: a PR at five rounds or more is due."""
                due = [str(n) for n, rounds in prs if rounds != "?" and int(rounds) >= 5]
                lines = [f"o/staging#{n} rounds={rounds} ci=green branch=current head=10m claude/w1-{n}: T{n}"
                         f"{note if str(n) in due else ''}" for n, rounds in prs]
                if due:
                    lines.append(converge_line("o/staging", due))
                if closed:
                    lines.append(listed_line("o/staging", [str(n) for n, _ in prs]))
                return "".join(line + "\n" for line in lines)

            def prs_run(reads: list[tuple[int, str]]) -> Callable[..., Done]:
                calls = [0]

                def fake(argv: list[str], **_: Any) -> Done:
                    if argv[1] != "prs":
                        return Done(0, "launches open\n")
                    calls[0] += 1
                    return Done(*reads[min(calls[0] - 1, len(reads) - 1)])
                return fake

            args = [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"]
            rows = [["t7", [["state", "reviewing"], ["transport", "subagent"]]]]
            now = [0.0]
            first = prs_run([(1, read((3, "5"), (7, "4"))), (1, read((3, "5"), (7, "4"))), (1, read((3, "5"), (7, "5")))])
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=first, rows=rows)
            self.assertEqual((rc, now[0]), (0, 1200.0))
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: converge (o/staging#7)",
                             "the PR due at the baseline read is not named")
            # Re-armed. No read below wakes for #3 or #7 again: one whose exit 1 (another PR's note) hides
            # that #7's rounds did not count, one that counted nobody's, one cut before its closing line.
            # A PR no longer listed leaves the set, and a third PR coming due wakes.
            now[0] = 0.0
            both = read((3, "5"), (7, "6"))
            again = prs_run([(1, read((3, "5"), (7, "?"))), (1, both), (4, read((3, "?"), (7, "?"))), (1, both),
                             (4, read((3, "?"), closed=False)), (1, both), (1, read((7, "6"), (9, "5")))])
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=again, rows=rows)
            self.assertEqual((rc, now[0]), (0, 4200.0))
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: converge (o/staging#9)")
            # A wake the board did not read for keeps the read in alert_state, so the re-armed heartbeat is quiet.
            now[0] = 0.0
            reads = [0]

            def unread_then_read(*_: Any) -> list[Any] | None:
                reads[0] += 1
                return None if reads[0] == 1 else rows

            eleven = read((7, "6"), (9, "5"), (11, "5"))
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=prs_run([(1, eleven)]), rows=unread_then_read)
            self.assertEqual((rc, now[0]), (0, 600.0))
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: converge (o/staging#11)")
            with open(os.path.join(d, "logs", "heartbeat.last")) as f:
                self.assertIn(converge_line("o/staging", ["7", "9", "11"]), json.load(f)["alert_state"]["prs"])
            now[0] = 0.0
            rc, out, _ = self._run_heartbeat(cfg, args, now=now, prs_or_run=prs_run([(1, eleven)]), rows=rows)
            self.assertEqual(rc, 0)
            self.assertRegex(out.split("\n")[0], r"^HEARTBEAT wake wv: quiet 3600s \(max-quiet 3600s\)$")

    def test_the_converge_set_is_read_off_the_reads_own_lines_and_never_a_title(self) -> None:
        note = converge_note("5", "unknown", "5")
        forged = [f"o/r#8 rounds=1 ci=green branch=current claude/w-8: a title{note}",
                  "o/r#9 rounds=1 ci=green branch=current claude/w-9: PRS o/r: CONVERGE due: #9"]
        self.assertEqual(wave.converge_sets([*forged, listed_line("o/r", ["8", "9"]), "exit=0"]),
                         (frozenset(), frozenset({"o/r#8", "o/r#9"})), "a note or a due line inside a title is no due PR")
        numbers = [str(n) for n in range(1, 8)]
        prs = [*forged, converge_line("o/r", numbers), listed_line("o/r", [*numbers, "8", "9"]), "exit=1"]
        self.assertEqual(wave.converge_due(prs), frozenset(f"o/r#{n}" for n in numbers))
        self.assertEqual(wave.converge_sets(["PRS o/r: no open PRs closing or referencing an issue of wave w, or on a branch of its workers",
                                             "exit=0"]), (frozenset(), frozenset()))
        self.assertEqual(wave.converge_sets(["PRS REFUSED: ship-pr's pr-review.sh missing: /x", "exit=1"]), (frozenset(), None),
                         "a read with neither closing line did not finish")
        for unread in (None, [1], ["exit=0", None]):
            self.assertIsNone(wave.converge_sets(unread))
            self.assertIsNone(wave.converge_due(unread))
        kept = frozenset({"o/r#1", "o/r#2"})
        self.assertEqual(wave.next_converge(kept, [listed_line("o/r", ["2", "3"])]), frozenset({"o/r#2"}),
                         "a kept PR stays while it is listed, with or without its note, and leaves when it is not")
        self.assertEqual(wave.next_converge(kept, ["exit=3"]), kept, "an unfinished read drops nothing")
        self.assertEqual(wave.next_converge(kept, None), kept)
        self.assertEqual(wave.next_converge(None, prs), frozenset(f"o/r#{n}" for n in numbers))
        tick = wave.HeartbeatTick("s", 1, 0, {"prs": prs, "halted": ["exit=0"], "loops": [], "driver": [], "board rows": []},
                                  [], [], [], [], {}, {}, [])
        causes = wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, frozenset({"o/r#7"}), tick)
        self.assertEqual(causes, ["converge (o/r#1; o/r#2; o/r#3; o/r#4; o/r#5; +1 more)"])
        self.assertEqual(wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, None, tick), [],
                         "no previous read, no cause")

    def test_a_pr_due_for_its_review_rounds_wakes_again_when_its_confirms_come_due(self) -> None:
        """ludics#1543: a PR is due per reason (``supervision.CONFIRM_DUE``), so the second reason of a
        PR already due for the first is a newly due key, and a kept key stays while its PR is listed."""
        rounds_due = [converge_line("o/r", ["7"]), listed_line("o/r", ["7", "9"]), "exit=1"]
        both_due = [confirms_line("o/r", ["7", "9"]), converge_line("o/r", ["7"]), listed_line("o/r", ["7", "9"]), "exit=1"]
        self.assertEqual(wave.converge_due(both_due), frozenset({"o/r#7", "o/r#7/confirms", "o/r#9/confirms"}))
        kept = wave.converge_due(rounds_due)
        tick = wave.HeartbeatTick("s", 1, 0, {"prs": both_due, "halted": ["exit=0"], "loops": [], "driver": [], "board rows": []},
                                  [], [], [], [], {}, {}, [])
        self.assertEqual(wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, kept, tick),
                         ["converge (o/r#7/confirms; o/r#9/confirms)"])
        kept = frozenset({"o/r#7/confirms", "o/r#9/confirms"})
        self.assertEqual(wave.next_converge(kept, [listed_line("o/r", ["9"]), "exit=0"]), frozenset({"o/r#9/confirms"}),
                         "a confirms key stays while its PR is listed, and leaves when it is not")

    def test_each_round_past_the_cap_wakes_a_pr_already_due(self) -> None:
        """ludics#1653: a PR's review-rounds key stays put as its rounds climb, so a native worker running
        rounds past ship-pr's cap inside one turn woke nobody (t926, #1615). Each round past the cap is
        its own key (``supervision.CAP_DUE``): crossing the cap wakes, and so does every rise after it."""
        def read(*past: tuple[str, str]) -> list[str]:
            lines = [cap_line("o/r", "6", list(past))] if past else []
            return [*lines, converge_line("o/r", ["7", "9"]), listed_line("o/r", ["7", "9"]), "exit=1"]

        def causes(prev: frozenset[str] | None, prs: list[str]) -> list[str]:
            tick = wave.HeartbeatTick("s", 1, 0, {"prs": prs, "halted": ["exit=0"], "loops": [], "driver": [], "board rows": []},
                                      [], [], [], [], {}, {}, [])
            return wave.attention_causes(mock.Mock(loops={}), None, {}, {}, None, False, prev, tick)

        kept = wave.converge_due(read())
        self.assertEqual(causes(kept, read(("7", "7"))), ["converge (o/r#7/round7)"], "crossing the cap wakes")
        kept = wave.next_converge(kept, read(("7", "7")))
        self.assertEqual(causes(kept, read(("7", "7"))), [], "the same round again does not")
        self.assertEqual(causes(kept, read(("7", "8"), ("9", "7"))), ["converge (o/r#7/round8; o/r#9/round7)"],
                         "each rise past the cap wakes")
        self.assertEqual(causes(wave.converge_due(read(("7", "8"))), read(("7", "7"))), [],
                         "a count that falls (a dismissed review) wakes nobody, even a heartbeat re-armed on the higher read")
        kept = wave.next_converge(kept, read(("7", "8"), ("9", "7")))
        self.assertEqual(wave.next_converge(kept, [listed_line("o/r", ["9"]), "exit=0"]),
                         frozenset({"o/r#9", "o/r#9/round7"}), "a round key leaves with its PR")

    # --- quiet worker (UNTIL-ATTENTION MODE; ludics#1561) ---------------------------------------------
    NO_PRS = "PRS o/staging: no open PRs closing or referencing an issue of wave wv, or on a branch of its workers\n"

    def _quiet_fixture(self, d: str, *tasks: str) -> dict[str, dict[str, str]]:
        """A git checkout with one branch per task, and per task a ``runs`` parent holding one finished run."""
        repo = os.path.join(d, "repo")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True, env=env)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base"],
                       check=True, env=env)
        out: dict[str, dict[str, str]] = {}
        for task in tasks:
            subprocess.run(["git", "-C", repo, "branch", f"claude/w1-{task}"], check=True, env=env)
            runs = os.path.join(d, "scratch", task, "runs")
            os.makedirs(os.path.join(runs, "run-1"))
            for name, body in (("log", "done\n"), ("rc", "0\n")):
                with open(os.path.join(runs, "run-1", name), "w") as f:
                    f.write(body)
            out[task] = {"transport": "subagent", "state": "implementing", "agent_host": "mac", "runs": runs,
                         "worktree": repo, "branch": f"claude/w1-{task}", "agent": f"agent-{task}"}
        return out

    @staticmethod
    def _board(fields: dict[str, dict[str, str]]) -> list[Any]:
        return sorted([task, sorted([k, v] for k, v in row.items())] for task, row in fields.items())

    def _commit(self, repo: str, branch: str) -> None:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        tree = subprocess.run(["git", "-C", repo, "rev-parse", f"{branch}^{{tree}}"], check=True, env=env,
                              capture_output=True, text=True).stdout.strip()
        sha = subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-p", branch,
                              "-m", "move"], check=True, env=env, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", repo, "update-ref", f"refs/heads/{branch}", sha], check=True, env=env)

    def test_until_attention_wakes_once_for_a_quiet_native_worker(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8", "t9", "u1")
            rows["t2"]["state"] = "pending"
            rows["t3"]["state"] = "blocked on the user"
            rows["t4"]["transport"] = "cli"
            rows["t5"]["agent_host"] = "rog"
            del rows["t6"]["runs"]
            rows["t7"]["runs"] = os.path.join(d, "no-such", "runs")
            rows["t8"].update(transport="app", state="reviewing")
            del rows["t9"]["state"]
            rows["t9"]["status"] = "launched"  # a legacy row: board check reads its status
            rows["u1"]["status"] = "launched"
            rows["u1"]["state"] = "blocked"  # state wins over status
            board = self._board(rows)
            now = [0.0]
            args = [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"]
            rc, out, err = self._run_heartbeat(cfg, args, now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual((rc, now[0]), (0, 1800.0), out + err)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000))
            first = out.split("\n")[0]
            self.assertTrue(first.startswith(f"HEARTBEAT wake wv: quiet worker (t1 30m since {stamp}: no run in flight under "
                                             f"{shlex.quote(rows['t1']['runs'])}; runs, tip "), first)
            self.assertIn(", no PR line unchanged; t8 30m since ", first)
            self.assertIn("; t9 30m since ", first, "a status-only live row is judged")
            self.assertNotRegex(first, r"\b(t[2-7]|u1) ",
                                "pending, blocked, CLI, another host's, no runs, an unread runs and a blocked state over a live status do not wake")
            with open(os.path.join(d, "logs", "heartbeat.quiet")) as f:
                saved = json.load(f)["rows"]
            self.assertEqual(sorted(saved), ["t1", "t8", "t9"])
            self.assertTrue(saved["t1"]["woke"])
            # Re-armed: the spell already woke, so only the stall bound ends it.
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual(rc, 0)
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: quiet 3600s (max-quiet 3600s)")

    def test_a_quiet_worker_with_a_run_in_flight_does_not_wake(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1")
            runs = rows["t1"]["runs"]
            bg_run = os.path.join(os.path.dirname(SCRIPT), "bg-run.sh")
            run_dir = subprocess.run([bg_run, "spawn", runs, "--", "sleep", "600"], check=True, capture_output=True,
                                     text=True).stdout.strip()
            try:
                self.assertEqual(os.path.basename(run_dir), "run-2", "an older finished run sits beside it")
                now = [0.0]
                prs_reads: list[float] = []

                def counted(argv: list[str], **_: Any) -> Done:
                    if argv[1] == "prs":
                        prs_reads.append(now[0])
                        return Done(0, self.NO_PRS)
                    return Done(0, "launches open\n")

                rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "1200", "--until-attention", "--max-quiet", "3600",
                                                       "--worker-quiet", "60"], now=now, prs_or_run=counted, rows=self._board(rows))
                self.assertEqual(rc, 0)
                self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: quiet 3600s (max-quiet 3600s)",
                                 "a RUNNING record is progress, however long its log stays silent")
                self.assertEqual(prs_reads, [0.0, 1200.0, 2400.0, 3600.0],
                                 "a row with a run in flight sets no deadline: the bound shorter than a tick adds no read")
            finally:
                subprocess.run([bg_run, "stop", run_dir], capture_output=True, check=False)
            verdict = subprocess.run([bg_run, "wait", run_dir, "--within", "30"], capture_output=True, text=True, check=False)
            self.assertTrue(verdict.stdout.startswith("STOPPED"), verdict.stdout)
            # The run over, the clock starts at the first tick that reads it, and the row wakes a bound later.
            now[0] = 0.0
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=self._board(rows))
            self.assertEqual((rc, now[0]), (0, 2400.0))
            self.assertRegex(out.split("\n")[0], r"^HEARTBEAT wake wv: quiet worker \(t1 30m since ")

    def test_a_quiet_worker_whose_tip_or_runs_moved_restarts_its_clock(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1", "t2")
            now = [0.0]
            moved: list[str] = []

            def move_at_1500(dt: float) -> None:
                now[0] += dt
                if not moved and now[0] >= 1500:
                    moved.append("tip")
                    self._commit(rows["t1"]["worktree"], rows["t1"]["branch"])  # an unpushed commit counts
                    log = os.path.join(rows["t2"]["runs"], "run-1", "log")
                    with open(log, "a") as f:
                        f.write("late line\n")
                    st = os.stat(log)
                    os.utime(log, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=self._board(rows), on_sleep=move_at_1500)
            # Seen at 600; moved in the sleep before 1800, so the 2400 deadline passes in silence.
            self.assertEqual((rc, now[0]), (0, 3600.0), out)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700001800))
            first = out.split("\n")[0]
            self.assertTrue(first.startswith(f"HEARTBEAT wake wv: quiet worker (t1 30m since {stamp}: "), first)
            self.assertIn(f"; t2 30m since {stamp}: ", first, "a log append moves its own row")

    def test_a_sibling_moving_leaves_a_quiet_worker_due(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            rows = self._quiet_fixture(d, "t1", "t2")
            now = [0.0]

            def keep_t1_busy(dt: float) -> None:
                before = now[0]
                now[0] += dt
                if int(now[0] // 300) != int(before // 300):  # a few times per tick, not per nap poll
                    self._commit(rows["t1"]["worktree"], rows["t1"]["branch"])

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "1200", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=self._board(rows), on_sleep=keep_t1_busy)
            self.assertEqual((rc, now[0]), (0, 1800.0), "timed from the cold-start read, whatever the sleep")
            first = out.split("\n")[0]
            self.assertRegex(first, r"^HEARTBEAT wake wv: quiet worker \(t2 30m since ")
            self.assertNotIn("; t1 ", first, "a sibling's moves neither wake nor delay t2")

    def test_a_rearmed_heartbeat_checks_an_overdue_worker_first_and_an_unread_board_does_not_spin(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            board = self._board(self._quiet_fixture(d, "t1"))
            now = [0.0]
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual((rc, out.split("\n")[0]), (0, "HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)"))
            # A gap to t1's deadline (first read at the cold-start baseline, so due at 1800): the re-armed
            # heartbeat's first tick comes at once, not a sleep later.
            now[0] = 1800.0
            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board)
            self.assertEqual((rc, now[0]), (0, 1800.0))
            self.assertRegex(out.split("\n")[0], r"^HEARTBEAT wake wv: quiet worker \(t1 30m since ")
            # A board that stops reading at the deadline judges nobody, and the ticks keep their sleep.
            with open(os.path.join(d, "logs", "heartbeat.quiet")) as f:
                self.assertTrue(json.load(f)["rows"]["t1"]["woke"])
            os.remove(os.path.join(d, "logs", "heartbeat.quiet"))
            now[0] = 0.0
            seen: list[float] = []

            def read_until_1200(*_: Any) -> list[Any] | None:
                seen.append(now[0])
                self.assertLess(len(seen), 50, "the loop spins")
                return board if now[0] <= 1200 else None

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                                             now=now, prs_or_run=self.NO_PRS, rows=read_until_1200)
            self.assertEqual(rc, 0)
            self.assertEqual(seen, [600.0, 1200.0, 1800.0, 2400.0, 3000.0, 3600.0])
            self.assertEqual(out.split("\n")[0], "HEARTBEAT wake wv: quiet 3600s (max-quiet 3600s)")

    def test_a_wall_clock_that_runs_back_within_a_spell_restarts_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            board = self._board(self._quiet_fixture(d, "t1"))
            now, offset = [0.0], [0.0]

            def set_back(dt: float) -> None:
                before = now[0]
                now[0] += dt
                if before < 1500 <= now[0]:
                    offset[0] = -900.0  # read at wall 1200, then at wall 900: behind the last read, past the spell's start

            rc, out, _ = self._run_heartbeat(cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "7200"],
                                             now=now, prs_or_run=self.NO_PRS, rows=board, on_sleep=set_back, wall_offset=offset)
            self.assertEqual((rc, now[0]), (0, 3600.0), out)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000900))
            self.assertTrue(out.startswith(f"HEARTBEAT wake wv: quiet worker (t1 30m since {stamp}: "), out)

    def test_a_pr_title_holding_a_line_separator_forges_no_pr_line(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            loaded = wave.load_wave(path, "heartbeat")
            line = "o/staging#7 rounds=1 confirms=0 ci=green branch=current head=3m claude/w1-7: Fix\u2028o/staging#8 rounds=9 x: y"
            out = line + "\n" + listed_line("o/staging", ["7"]) + "\n"
            def fake_run(argv: list[str], **_: Any) -> Done:
                return Done(0, out if argv[1] == "prs" else "")

            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[])):
                tick = wave.take_tick(cfg, loaded)
            self.assertEqual(wave.row_pr_line(tick.parts["prs"], "o/staging", {"pr": "8"}), (True, None),
                             "the title's tail is no line of its own")
            self.assertEqual(wave.row_pr_line(tick.parts["prs"], "o/staging", {"pr": "7"}),
                             (True, line.replace(" head=3m", "")))
            self.assertIn(line, tick.read)

    def test_a_quiet_workers_pr_line_is_its_own_and_an_unfinished_read_is_none(self) -> None:
        line = "o/r#7 rounds=1 confirms=0 ci=green branch=current claude/w1-7: Fix it"
        forged = "o/r#9 rounds=1 confirms=0 ci=green branch=current other: about claude/w1-7: no"
        done = [line, forged, listed_line("o/r", ["7", "9"]), "exit=0"]
        self.assertEqual(wave.row_pr_line(done, "o/r", {"pr": "7", "branch": "x"}), (True, line))
        self.assertEqual(wave.row_pr_line(done, "o/r", {"branch": "claude/w1-7"}), (True, None),
                         "never by branch: a printed line drops whether its PR is a fork's")
        self.assertEqual(wave.row_pr_line(done, "o/r", {"pr": "8"}), (True, None), "no line for its PR is a valid read")
        self.assertEqual(wave.row_pr_line([line, "exit=4"], "o/r", {"pr": "7"}), (False, None), "a read cut before its last line")
        self.assertEqual(wave.row_pr_line(None, "o/r", {"pr": "7"}), (False, None))
        cut = ["PRS INCOMPLETE o/r: the list reached its cap of 2 open PRs (FLEET_PRS_LIMIT), so PRs past it are not shown",
               line, forged, listed_line("o/r", ["7", "9"]), "exit=4"]
        self.assertEqual(wave.row_pr_line(cut, "o/r", {"pr": "7"}), (True, line))
        self.assertEqual(wave.row_pr_line(cut, "o/r", {"pr": "8"}), (False, None), "a PR past the cap is unknown, not absent")

    def _run_heartbeat(
        self,
        cfg: Config,
        args: list[str],
        *,
        now: list[float],
        prs_or_run: str | Callable[..., Done],
        rows: Any,
        on_sleep: Callable[[float], None] | None = None,
        wall_offset: list[float] | None = None,
    ) -> tuple[int, str, str]:
        def fake_utc() -> str:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000 + int(now[0])))

        def advance(dt: float) -> None:
            now[0] += dt

        def default_run(argv: list[str], **_: Any) -> Done:
            assert isinstance(prs_or_run, str)
            return Done(0, prs_or_run) if argv[1] == "prs" else Done(0, "launches open\n")

        run_fn: Callable[..., Done] = default_run if isinstance(prs_or_run, str) else prs_or_run
        rows_patch = (
            mock.patch.object(wave, "board_rows", side_effect=rows)
            if callable(rows) else mock.patch.object(wave, "board_rows", return_value=rows)
        )
        with (mock.patch.object(wave, "run", side_effect=run_fn),
              rows_patch,
              mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
              mock.patch.object(wave, "wall", side_effect=lambda: 1700000000.0 + now[0] + (wall_offset[0] if wall_offset else 0.0),
                                create=True),
              mock.patch.object(wave, "sleep", side_effect=on_sleep or advance),
              mock.patch.object(wave, "utc_now", side_effect=fake_utc)):
            return captured(wave.cmd_heartbeat, cfg, args)

    def _seed_silent_heartbeat_state(
        self, d: str,
    ) -> tuple[str, str, str, Config, str, str, str, str, list[Any], list[Any], list[Any]]:
        path = os.path.join(d, "wave.json")
        with open(path, "w") as f:
            json.dump(wave_data(d), f)
        logs = os.path.join(d, "logs")
        os.makedirs(logs)
        loop_file = os.path.join(logs, "loop-cc.log")
        loop_line = "2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc"
        with open(loop_file, "w") as f:
            f.write(loop_line + "\n")
        cfg = load_config(SCRIPT, {"HOME": d})
        state_file = os.path.join(logs, "heartbeat.last")
        t0_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000))
        t1_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000600))
        t0_rows: list[Any] = [["t6", [["state", "launched"]]], ["t7", [["state", "reviewing"]]]]
        t1_rows: list[Any] = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merging"], ["pr", "14"]]]]
        t2_rows: list[Any] = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merged #14"], ["pr", "14"]]]]
        t0_prs = "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\n"
        t1_prs = "o/staging#7 rounds=2 ci=green branch=current head=10m claude/w1-7: T\n"
        t0_parts: dict[str, Any] = {
            "board rows": t0_rows,
            "prs": ["o/staging#7 rounds=1 ci=green branch=current claude/w1-7: T", "exit=0"],
            "halted": ["launches open", "exit=0"],
            "loops": [f"HEARTBEAT loop cc: {loop_line}"],
            "driver": [],
        }
        t1_parts: dict[str, Any] = {
            "board rows": t1_rows,
            "prs": ["o/staging#7 rounds=2 ci=green branch=current claude/w1-7: T", "exit=0"],
            "halted": ["launches open", "exit=0"],
            "loops": [f"HEARTBEAT loop cc: {loop_line}"],
            "driver": [],
        }
        wave.save_heartbeat_state(
            state_file, at=t1_stamp, checked_at=t1_stamp, parts=t1_parts, read=[],
            loop_running={"cc": False}, reported=(t0_stamp, t0_parts),
        )
        return path, state_file, loop_file, cfg, t0_stamp, t1_stamp, t0_prs, t1_prs, t0_rows, t1_rows, t2_rows

    def test_until_attention_wake_diffs_against_last_reported_read(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            with open(os.path.join(logs, "loop-cc.log"), "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            state_file = os.path.join(logs, "heartbeat.last")
            now = [0.0]

            # Prior reported read at T0 (plain tick).
            t0_rows = [["t6", [["state", "launched"]]], ["t7", [["state", "reviewing"]]]]
            t0_prs = "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\n"
            rc, _, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t0_prs, rows=t0_rows)
            self.assertEqual(rc, 0)
            t0_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000))

            # Tick 1 (t=600, silent): non-exit board + PR transitions advance heartbeat.last but not reported.
            # Tick 2 (t=1200, wake): t7 reaches merged; wake changed-since must name both silent and waking transitions from T0.
            t1_rows = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merging"], ["pr", "14"]]]]
            t1_prs = "o/staging#7 rounds=2 ci=green branch=current head=10m claude/w1-7: T\n"
            t2_rows = [["t6", [["state", "reviewing"]]], ["t7", [["state", "merged #14"], ["pr", "14"]]]]
            mid_state: list[dict[str, Any]] = []

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    if now[0] == 1200.0 and os.path.exists(state_file):
                        with open(state_file) as f:
                            mid_state.append(json.load(f))
                    return Done(0, t1_prs)
                return Done(0, "launches open\n")

            rc, out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=fake_run, rows=lambda *_: t1_rows if now[0] < 1200.0 else t2_rows,  # pyright: ignore[reportUnknownLambdaType]
            )
            self.assertEqual(rc, 0)
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: board done (t7 merged)")
            self.assertEqual(
                lines[1],
                f"HEARTBEAT changed since {t0_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged), prs",
            )
            self.assertEqual(len(mid_state), 1)
            t1_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000600))
            self.assertEqual(mid_state[0]["at"], t1_stamp, "silent tick keeps heartbeat.last fresh")
            self.assertEqual(mid_state[0]["reported"]["at"], t0_stamp, "while preserving the last reported read")
            with open(state_file) as f:
                after_wake = json.load(f)
            self.assertEqual(after_wake["at"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700001200)))
            self.assertNotIn("reported", after_wake, "after a complete wake, at/parts IS the last reported read")

            # Against a silent-tick heartbeat.last: an unchanged plain tick sees it as fresh (unchanged since T1),
            # a re-armed --until-attention still diffs against persisted reported (T0), and a changed plain tick
            # diffs its printed read against T0 and clears reported.
            with open(state_file, "w") as f:
                json.dump(mid_state[0], f)
            now[0] = 900.0
            rc, plain_out, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t1_prs, rows=t1_rows)
            self.assertEqual(rc, 0)
            self.assertIn(f"unchanged since {t1_stamp}", plain_out)

            rc, rearm_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(
                rearm_out.rstrip("\n").split("\n")[1],
                f"HEARTBEAT changed since {t0_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged), prs",
            )

            with open(state_file, "w") as f:
                json.dump(mid_state[0], f)
            now[0] = 1500.0
            rc, plain_changed_out, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t1_prs, rows=t2_rows)
            self.assertEqual(rc, 0)
            self.assertEqual(
                plain_changed_out.rstrip("\n").split("\n")[0],
                f"HEARTBEAT changed since {t0_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged), prs",
            )
            with open(state_file) as f:
                self.assertNotIn("reported", json.load(f))

    def test_until_attention_reported_survives_board_outage_and_plain_outage_read(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path, state_file, loop_file, cfg, t0_stamp, _, _, t1_prs, _, _, t2_rows = self._seed_silent_heartbeat_state(d)
            with open(state_file) as f:
                seeded = json.load(f)

            # Unreadable-board wake advances reported non-board parts while keeping T0's reported board rows.
            with open(loop_file, "a") as f:
                f.write("2026-11-23T12:15:00Z LOOP cc UNKNOWN: tip-run exited 4\n")
            now = [1500.0]
            rc, outage_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=None,
            )
            self.assertEqual(rc, 0)
            outage_lines = outage_out.rstrip("\n").split("\n")
            self.assertEqual(outage_lines[0], "HEARTBEAT wake wv: loop cc UNKNOWN")
            self.assertEqual(outage_lines[1], f"HEARTBEAT changed since {t0_stamp}: prs, loops")

            # Re-arming while board stays unreadable and nothing else changed must not repeat prs/loops.
            rc, quiet_outage_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"],
                now=now, prs_or_run=t1_prs, rows=None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(quiet_outage_out.startswith("HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)\n"))
            self.assertNotIn("HEARTBEAT changed since", quiet_outage_out)
            quiet_outage_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700000000 + int(now[0])))

            # Once the board recovers, board rows still diff against T0's last reported rows (not T1's silent tick).
            rc, recover_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            recover_lines = recover_out.rstrip("\n").split("\n")
            self.assertEqual(recover_lines[0], "HEARTBEAT wake wv: board done (t7 merged)")
            self.assertEqual(
                recover_lines[1],
                f"HEARTBEAT changed since {quiet_outage_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged)",
            )

            # Plain full read during a board outage records the printed non-board parts while preserving
            # the last complete snapshot and T0's reported board rows.
            with open(state_file, "w") as f:
                json.dump(seeded, f)
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            now[0] = 3600.0
            rc, plain_outage_out, _ = self._run_heartbeat(cfg, [path, "--sleep", "0"], now=now, prs_or_run=t1_prs, rows=None)
            self.assertEqual(rc, 0)
            self.assertTrue(plain_outage_out.startswith(f"HEARTBEAT changed since {t0_stamp}: prs\n"))
            self.assertIn("HEARTBEAT board: did not read", plain_outage_out)
            plain_outage_stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1700003600))
            rc, after_plain_outage, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            after_plain_lines = after_plain_outage.rstrip("\n").split("\n")
            self.assertEqual(after_plain_lines[0], "HEARTBEAT wake wv: board done (t7 merged)")
            self.assertEqual(
                after_plain_lines[1],
                f"HEARTBEAT changed since {plain_outage_stamp}: board rows (t6 launched→reviewing; t7 reviewing→merged)",
            )

    def test_until_attention_malformed_reported_persists_as_null_across_silent_saves(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path, state_file, _, cfg, _, _, _, t1_prs, _, _, t2_rows = self._seed_silent_heartbeat_state(d)
            with open(state_file) as f:
                bad_state = dict(json.load(f), reported="not-a-dict")
            with open(state_file, "w") as f:
                json.dump(bad_state, f)
            self.assertIsNone(wave.saved_reported(state_file))

            now = [4200.0]
            silent_rows = [["t6", [["state", "merging"]]], ["t7", [["state", "merging"], ["pr", "14"]]]]

            class _StopAfterSilent(BaseException):
                pass

            def stop_on_second_sleep(dt: float) -> None:
                if now[0] >= 4800.0:
                    raise _StopAfterSilent
                now[0] += dt

            with self.assertRaises(_StopAfterSilent):
                self._run_heartbeat(
                    cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                    now=now, prs_or_run=t1_prs, rows=silent_rows, on_sleep=stop_on_second_sleep,
                )
            with open(state_file) as f:
                persisted_unknown = json.load(f)
            self.assertIn("reported", persisted_unknown)
            self.assertIsNone(persisted_unknown["reported"])
            self.assertIsNone(wave.saved_reported(state_file))

            rc, unknown_wake_out, _ = self._run_heartbeat(
                cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"],
                now=now, prs_or_run=t1_prs, rows=t2_rows,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(unknown_wake_out.startswith("HEARTBEAT wake wv: board done (t7 merged)\n"))
            self.assertNotIn("HEARTBEAT changed since", unknown_wake_out)

    def test_until_attention_exits_on_max_quiet_and_resets_on_movement(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})

            # Purely unchanged ticks cap the final sleep to land at exact max-quiet (600 + 600 + 300 = 1500).
            now = [0.0]
            times: list[float] = []

            def advance(dt: float) -> None:
                now[0] += dt

            def fake_prs_a(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    times.append(now[0])
                    return Done(0, "o/staging#7 rounds=1 ci=green branch=current head=10m claude/w1-7: T\n")
                return Done(0, "launches open\n")

            with (mock.patch.object(wave, "run", side_effect=fake_prs_a),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1500"])
            self.assertEqual(rc, 0)
            self.assertEqual(times, [0.0, 600.0, 1200.0, 1500.0])
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: quiet 1500s (max-quiet 1500s)")
            self.assertNotIn("HEARTBEAT changed since", out)
            self.assertRegex(lines[-1], r"^HEARTBEAT wv \S+Z$")

            # Non-exit movement at t=1200 resets the quiet bound; an unread board at t=1800 does not reset it.
            now[0] = 0.0
            times.clear()

            def fake_prs_b(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    times.append(now[0])
                    rounds = 2 if now[0] >= 1200.0 else 1
                    return Done(0, f"o/staging#7 rounds={rounds} ci=green branch=current head=10m claude/w1-7: T\n")
                return Done(0, "launches open\n")

            def fake_rows_b(*_: Any) -> list[Any] | None:
                return None if now[0] == 1800.0 else [["t7", [["state", "reviewing"]]]]

            with (mock.patch.object(wave, "run", side_effect=fake_prs_b),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows_b),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1500"])
            self.assertEqual(rc, 0)
            # Saved read already exists from the first run, so no t=0 baseline read: ticks at 600, 1200 (reset!), 1800 (unread), 2400, 2700.
            self.assertEqual(times, [600.0, 1200.0, 1800.0, 2400.0, 2700.0])
            self.assertTrue(out.startswith("HEARTBEAT wake wv: quiet 1500s (max-quiet 1500s)\n"))

    def test_until_attention_exits_on_loop_alerts_and_driver_stops(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            loop_file = os.path.join(logs, "loop-cc.log")
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})

            # A NOTE line mentioning RED is ignored; a real LOOP cc RED line exits; re-arming on the same line stays quiet.
            now = [0.0]
            step = [0]

            def on_sleep(dt: float) -> None:
                now[0] += dt
                if now[0] == 600.0 and step[0] == 0:
                    step[0] = 1
                    with open(loop_file, "a") as f:
                        f.write("2026-11-23T12:05:00Z LOOP cc NOTE tip unread (RED)\n")
                elif now[0] == 1200.0 and step[0] == 1:
                    step[0] = 2
                    with open(loop_file, "a") as f:
                        f.write("2026-11-23T12:10:00Z LOOP cc RED wv-cc-2 (fail at def)\n")

            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=on_sleep)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc RED\n"))

                # Re-arming while the same RED line stands must not immediately exit; UNKNOWN on tick 2 does.
                now[0] = 0.0

                def on_sleep_unknown(dt: float) -> None:
                    now[0] += dt
                    if now[0] == 1200.0:
                        with open(loop_file, "a") as f:
                            f.write("2026-11-23T12:20:00Z LOOP cc UNKNOWN: tip-run exited 4\n")

                with mock.patch.object(wave, "sleep", side_effect=on_sleep_unknown):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc UNKNOWN\n"))

            # A loop driver lock and a handoff driver lock each trigger when released (even with no log change).
            os.remove(os.path.join(logs, "heartbeat.last"))
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:30:00Z LOOP cc PASS wv-cc-3 at 123\n")
            dlock = open(os.path.join(logs, "drive.lock"), "a")
            llock = open(os.path.join(logs, "loop-cc.lock"), "a")
            try:
                fcntl.flock(dlock.fileno(), fcntl.LOCK_EX)
                fcntl.flock(llock.fileno(), fcntl.LOCK_EX)
                now[0] = 0.0
                dropped = [False]

                def drop_loop(dt: float) -> None:
                    now[0] += dt
                    if now[0] >= 1200.0 and not dropped[0]:
                        dropped[0] = True
                        fcntl.flock(llock.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                      mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                      mock.patch.object(wave, "sleep", side_effect=drop_loop)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc stopped\n"))

                # Now drop the handoff driver lock on tick 2.
                now[0] = 0.0
                dropped[0] = False

                def drop_driver(dt: float) -> None:
                    now[0] += dt
                    if now[0] >= 1200.0 and not dropped[0]:
                        dropped[0] = True
                        fcntl.flock(dlock.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                      mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                      mock.patch.object(wave, "sleep", side_effect=drop_driver)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
                self.assertEqual(rc, 0)
                self.assertEqual(now[0], 1200.0)
                self.assertTrue(out.startswith("HEARTBEAT wake wv: driver stopped\n"))
            finally:
                dlock.close()
                llock.close()

    def test_a_reissued_halt_keeps_its_signature_in_either_scope(self) -> None:
        wave_s, fleet = "HALTED {} id=1 red at aaa", "HALTED fleet-wide {} id=1 red at aaa"
        for form in (wave_s, fleet):
            self.assertEqual(wave.halt_signature((form.format("2026-11-23T12:00:00Z"),)),
                             wave.halt_signature((form.format("2026-11-23T12:05:00Z"),)), form)
        self.assertNotEqual(wave.halt_signature((wave_s.format("2026-11-23T12:00:00Z"),)),
                            wave.halt_signature((fleet.format("2026-11-23T12:00:00Z"),)), "the scope is part of the halt")

    def test_until_attention_exits_on_halt_appeared_and_changed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d, loops={}), f)
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            halted_seq: list[tuple[int, str]] = [
                (0, "launches open\n"),
                (0, "launches open\n"),
                (1, "HALTED 2026-11-23T12:00:00Z id=1 red at aaa\n"),
            ]
            idx = [0]

            def advance(dt: float) -> None:
                now[0] += dt

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    return Done(0, "")
                val = halted_seq[min(idx[0], len(halted_seq) - 1)]
                idx[0] += 1
                return Done(*val)

            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 1200.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: halt appeared\n"))

            # Same halt, reissued same reason with new timestamp, transient unreachable (exit 4), same halt again -> all quiet; reason change exits.
            now[0] = 0.0
            idx[0] = 0
            halted_seq = [
                (1, "HALTED 2026-11-23T12:00:00Z id=1 red at aaa\n"),
                (1, "HALTED 2026-11-23T12:05:00Z id=1 red at aaa\n"),
                (4, "HALTED? UNREACHABLE anchor\n"),
                (1, "HALTED 2026-11-23T12:05:00Z id=1 red at aaa\n"),
                (1, "HALTED 2026-11-23T12:15:00Z id=1 red at aaa test=foo\n"),
            ]
            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 3000.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: halt changed\n"))
            self.assertIn("HALTED 2026-11-23T12:15:00Z id=1 red at aaa test=foo\n", out)

            # Clearing a halt does not wake (runs until max-quiet).
            now[0] = 0.0
            idx[0] = 0
            halted_seq = [(0, "launches open\n")]
            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[["t7", [["state", "reviewing"]]]]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"])
            self.assertEqual(rc, 0)
            # Tick 1 (t=600) clears halt (resets quiet_since to 600), then quiet for 1200s -> exits at t=1800.
            self.assertEqual(now[0], 1800.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)\n"))

    def test_until_attention_immediate_unread_and_usage_refusals(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            with open(os.path.join(logs, "drive.lock"), "a"):
                pass
            with open(os.path.join(logs, "attention.jsonl"), "w") as f:
                f.write(json.dumps({"task": "t9", "turn": -1, "why": "t9 is due: launch it"}) + "\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]
            run_calls = [0]

            def advance(dt: float) -> None:
                now[0] += dt

            def fake_run(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    run_calls[0] += 1
                return Done(0, "")

            with (mock.patch.object(wave, "run", side_effect=fake_run),
                  mock.patch.object(wave, "board_rows", return_value=[]),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 0.0, "pending attention wakes without sleeping")
            self.assertEqual(run_calls[0], 1, "skips redundant baseline read when attention is already pending")
            self.assertTrue(out.startswith("HEARTBEAT wake wv: attention\n"))
            self.assertIn("HEARTBEAT attention t9 launch: t9 is due: launch it\n", out)

            # A legacy heartbeat.last (without loop_running) seeds loop locks live at startup and catches a stop.
            with open(os.path.join(logs, "heartbeat.last"), "w") as f:
                json.dump({"v": wave.HEARTBEAT_STATE, "at": "2026-11-23T12:00:00Z", "parts": {
                    "board rows": [], "prs": ["exit=0"], "halted": ["exit=0"],
                    "loops": ["HEARTBEAT loop cc: no log yet"], "driver": ["HEARTBEAT drive: NOT RUNNING; no log yet"],
                }, "read": []}, f)
            llock = open(os.path.join(logs, "loop-cc.lock"), "a")
            try:
                fcntl.flock(llock.fileno(), fcntl.LOCK_EX)
                now[0] = 0.0
                dropped = [False]

                def drop_once(dt: float) -> None:
                    now[0] += dt
                    if now[0] >= 600.0 and not dropped[0]:
                        dropped[0] = True
                        fcntl.flock(llock.fileno(), fcntl.LOCK_UN)

                with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                      mock.patch.object(wave, "board_rows", return_value=[]),
                      mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                      mock.patch.object(wave, "sleep", side_effect=drop_once)):
                    rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            finally:
                llock.close()
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 600.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: loop cc stopped\n"))

            for bad, why in (
                ([path, "--max-quiet", "60"], "--max-quiet requires --until-attention"),
                ([path, "--until-attention", "--sleep", "0"], "--until-attention requires a positive --sleep"),
                ([path, "--until-attention", "--max-quiet", "0"], "--max-quiet takes one"),
                ([path, "--until-attention", "--max-quiet", "abc"], "--max-quiet takes one"),
                ([path, "--worker-quiet", "60"], "--worker-quiet requires --until-attention"),
                ([path, "--until-attention", "--worker-quiet", "0"], "--worker-quiet takes one"),
                ([path, "--until-attention", "--worker-quiet", "60", "--worker-quiet", "60"], "--worker-quiet takes one"),
                ([path, "--until-attention", "--until-attention"], "--until-attention given twice"),
                ([path, "--unknown"], "takes --sleep"),
            ):
                rc, _, err_out = captured(wave.cmd_heartbeat, cfg, bad)
                self.assertEqual(rc, 2, f"{bad}: {err_out}")
                self.assertIn(why, err_out)

    def test_until_attention_board_outage_silence_persistence_and_read_sync(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(wave_data(d), f)
            logs = os.path.join(d, "logs")
            os.makedirs(logs)
            loop_file = os.path.join(logs, "loop-cc.log")
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:00:00Z LOOP cc PASS wv-cc-1 at abc\n")
            cfg = load_config(SCRIPT, {"HOME": d})
            now = [0.0]

            def advance(dt: float) -> None:
                now[0] += dt
                if now[0] == 1200.0:
                    with open(loop_file, "a") as f:
                        f.write("2026-11-23T12:10:00Z LOOP cc UNKNOWN: tip-run exited 4\n")

            def fake_rows(*_: Any) -> list[Any] | None:
                if now[0] == 0.0:
                    return [["t7", [["state", "reviewing"]]]]
                # Simulate board_status printing BOARD UNREACHABLE on anchor outage during quiet and waking ticks.
                print("BOARD UNREACHABLE anchor")
                return None

            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "3600"])
            self.assertEqual(rc, 0)
            lines = out.rstrip("\n").split("\n")
            self.assertEqual(lines[0], "HEARTBEAT wake wv: loop cc UNKNOWN", "BOARD UNREACHABLE must not precede HEARTBEAT wake")
            self.assertEqual(lines.count("BOARD UNREACHABLE anchor"), 1, "quiet tick's BOARD UNREACHABLE must not leak")
            self.assertIn("HEARTBEAT board: did not read, so this tick is not called unchanged", lines)

            # Re-arming while the board stays unreadable must not replay the already-reported LOOP UNKNOWN.
            def advance_only(dt: float) -> None:
                now[0] += dt

            def unreachable_rows(*_: Any) -> list[Any] | None:
                print("BOARD UNREACHABLE anchor")
                return None

            now[0] = 0.0
            with (mock.patch.object(wave, "run", return_value=Done(0, "")),
                  mock.patch.object(wave, "board_rows", side_effect=unreachable_rows),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance_only)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"])
            self.assertEqual(rc, 0)
            self.assertEqual(now[0], 1200.0)
            self.assertTrue(out.startswith("HEARTBEAT wake wv: quiet 1200s (max-quiet 1200s)\n"))

            # PR change during an unreadable board tick must refresh heartbeat.last's read when the board recovers.
            now[0] = 0.0
            state_file = os.path.join(logs, "heartbeat.last")
            os.remove(state_file)
            with open(loop_file, "w") as f:
                f.write("2026-11-23T12:20:00Z LOOP cc PASS wv-cc-2 at def\n")

            def fake_prs_sync(argv: list[str], **_: Any) -> Done:
                if argv[1] == "prs":
                    rounds = 1 if now[0] == 0.0 else 2
                    return Done(0, f"o/staging#7 rounds={rounds} ci=green branch=current head=10m claude/w1-7: T\n")
                return Done(0, "launches open\n")

            def fake_rows_sync(*_: Any) -> list[Any] | None:
                if now[0] == 600.0:
                    return None
                return [["t7", [["state", "reviewing"]]]]

            with (mock.patch.object(wave, "run", side_effect=fake_prs_sync),
                  mock.patch.object(wave, "board_rows", side_effect=fake_rows_sync),
                  mock.patch.object(wave, "clock", side_effect=lambda: now[0]),
                  mock.patch.object(wave, "sleep", side_effect=advance_only)):
                rc, out, _ = captured(wave.cmd_heartbeat, cfg, [path, "--sleep", "600", "--until-attention", "--max-quiet", "1200"])
            self.assertEqual(rc, 0)
            # t=0 baseline (rounds=1), t=600 unread (rounds=2), t=1200 recovery refreshes snapshot & resets quiet -> exits at t=2400.
            self.assertEqual(now[0], 2400.0)
            with open(state_file) as f:
                saved = json.load(f)
            self.assertIn("o/staging#7 rounds=2 ci=green branch=current head=10m claude/w1-7: T", saved["read"])


if __name__ == "__main__":
    unittest.main()

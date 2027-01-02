"""ludics.fleetworker.assign: ``execution assign``'s readers and its outcomes (the shell suite's
"execution assign" section drives the verb end to end, against the registry)."""

import ast
import contextlib
import errno
import functools
import inspect
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, assert_never, cast, get_args
from pathlib import Path
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.tests import test_fleetworker_registry as ledger, test_prreview_measurement as gh
from ludics.tests.fake import Answer, FakeTool, When
from ludics import cli
from ludics.fleetworker import assign, batchlog, boardstore, execution, inputs, leg as legverb, mergecheck, placement, revision, runtimes, sshlog
from ludics.fleetworker.assign import (StepResult, assigned_revision, base_problem, block_problem, cmd_assign, fleet_worker_word,
                                       halt_refusals as real_halt_refusals, leg_command, lease_held as real_lease_held, parse, roster_split as real_roster_split, payload_of, probe as real_probe,
                                       read_blocks, step as real_step, write_status as real_write_status)
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.execution import halted_requests as real_halted_requests
from ludics.fleetworker.registry import ASSIGN_ACTION_REQUIRED, ASSIGN_CAPACITY, WINDOW_START_WAIT
from ludics.fleetworker.transport import UNREACHABLE, Done

SHA = "b" * 40
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "issue-wave", "scripts", "fleet-worker.sh")
BASE = {"wave": "w", "worker": "/root/w", "transport": "subagent", "agent_host": "mac", "repository": "o/r",
        "issue": "o/r#869", "purpose": "fixture"}
TRIAGE: dict[str, Any] = {"triage_reason": "owner of red abc", "triage_boxes": ["mac", "rog"], "triage_halt": "h1"}  # THE TRIAGE BASE


def block(request_id: str, host: str = "rog", kind: str = "correctness", **fields: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"request_id": request_id, "execution_host": host, "kind": kind, "requested_revision": SHA,
                           "purpose": "fixture request"}
    if "runner" not in fields and "command" not in fields:
        out["command"] = "tools/test-run.sh run"
    out.update(fields)
    return out


def message(*blocks: dict[str, Any]) -> str:
    return "prose\n" + "".join(f"    EXECUTION_REQUEST\n{json.dumps(b)}\n    END_EXECUTION_REQUEST\n" for b in blocks)


def refuse_real_steps() -> None:
    """For a module's ``setUpModule``: ``cmd_assign`` with no fake fails here, before its real step or
    unstick runs fleet-worker.sh, which on the fleet's anchor could reserve a box or resume a worker. A
    case of the real step imports it by name (``real_step``) and runs a script of its own. The halt
    check, which would ask the real anchor, says no halt stands unless a case says otherwise."""
    halted = mock.patch.object(assign, "halt_refusals", return_value={})
    halted.start()
    unittest.addModuleCleanup(halted.stop)
    for name in ("step", "unstick"):
        guard = mock.patch.object(assign, name, side_effect=AssertionError(f"a unit test reached assign's real {name}: pass a fake"))
        guard.start()
        unittest.addModuleCleanup(guard.stop)


def check_real_steps_refused(case: unittest.TestCase) -> None:
    """``refuse_real_steps`` is in force in the calling module. The checkout is a fixture whose
    fleet-worker.sh does nothing, so a missing guard fails this check and reaches no fleet."""
    with tempfile.TemporaryDirectory() as d:
        script, base, requests = (os.path.join(d, name) for name in ("fleet-worker.sh", "base.json", "r.txt"))
        for path, text in ((script, "#!/bin/sh\nexit 1\n"), (base, json.dumps(BASE)), (requests, message(block("a")))):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        os.chmod(script, 0o755)
        cfg = load_config(script, {"HOME": "/nowhere"})
        args = [base, requests, "--message", os.path.join(d, "m.txt"), "--unstick", "box", "w"]
        fakes: dict[str, Any] = {"step": {}, "unstick": {"call": mock.Mock(return_value=StepResult(0, "{}"))}}  # each leaves its own out
        for name, given in fakes.items():
            with (case.subTest(name), mock.patch.object(execution, "listing", return_value=Done(0, "[]")),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
                  case.assertRaisesRegex(AssertionError, f"reached assign's real {name}: pass a fake")):
                cmd_assign(cfg, args, reach=mock.Mock(return_value=("up", "")), **given)


def setUpModule() -> None:
    refuse_real_steps()
    # THE PROBE asks no real box in this module: every host answers unless a case says otherwise.
    patcher = mock.patch.object(assign, "probe", return_value=("up", ""))
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    # ... and --wake's lease check reads no real lease: this session holds it unless a case says otherwise.
    held = mock.patch.object(assign, "lease_held", return_value=0)
    held.start()
    unittest.addModuleCleanup(held.stop)
    # ... and its roster check reads no real endpoint map: one entry per box unless a case says otherwise.
    split = mock.patch.object(assign, "roster_split", return_value="")
    split.start()
    unittest.addModuleCleanup(split.stop)


class Readers(unittest.TestCase):
    def test_blocks_are_read_between_their_marker_lines_alone(self) -> None:
        text = "EXECUTION_REQUEST is how I ask\n" + message(block("a"), block("b")) + "```\n"
        got = read_blocks(text)
        assert isinstance(got, list)
        self.assertEqual([b["request_id"] for b in got], ["a", "b"])

    def test_block_refusals(self) -> None:
        self.assertIn("no EXECUTION_REQUEST", read_blocks("nothing here"))
        self.assertIn("has no END_EXECUTION_REQUEST", read_blocks("EXECUTION_REQUEST\n{}\n"))
        self.assertIn("inside a block", read_blocks("EXECUTION_REQUEST\nEXECUTION_REQUEST\n"))
        self.assertIn("is not one JSON object", read_blocks("EXECUTION_REQUEST\n{oops\nEND_EXECUTION_REQUEST\n"))
        self.assertIn("with no EXECUTION_REQUEST", read_blocks("END_EXECUTION_REQUEST\n"))

    def test_the_block_allowlist(self) -> None:
        self.assertIsNone(block_problem(block("a")))
        self.assertIn("names standing", block_problem(block("a", command="x", standing=True)) or "")
        self.assertIn("names transport", block_problem(block("a", command="x", transport="native")) or "")
        self.assertIn("exactly one of command", block_problem(block("a", command="x", runner="y")) or "")
        self.assertIn("exactly one of command", block_problem({k: v for k, v in block("a").items() if k != "command"}) or "")
        self.assertIn("kind must be", block_problem(block("a", kind="bench")) or "")
        self.assertIn("checkout must be an absolute", block_problem(block("a", command="x", checkout="wt")) or "")
        beside = block_problem(block("a", command="x", clone="/c", checkout="/wt")) or ""
        self.assertIn('drop "clone"', beside)
        self.assertIn('give as "checkout" your worktree on the execution host, never the clone; or give "runner"', beside)
        self.assertIn("a runner needs clone", block_problem(block("a", runner="x", checkout="/wt")) or "")
        self.assertIn("a runner needs checkout", block_problem(block("a", runner="x", clone="/c")) or "")
        self.assertIn("full 40-hex SHA or head-of", block_problem(block("a", runner="x", clone="/c", checkout="/wt",
                                                                        requested_revision="origin/main")) or "")
        self.assertIsNone(block_problem(block("a", runner=["x", "y z"], clone="/c", checkout="/wt",
                                              requested_revision="head-of:claude/x")))
        self.assertIn("runner must be", block_problem(block("a", runner=[], clone="/c", checkout="/wt")) or "")

    def test_misplaced_leg_flags_name_the_request_form(self) -> None:
        for runner, flag in (("tools/check.sh '--cpu'", "--cpu"), (["tools/check.sh", "--gpu"], "--gpu"),
                             ("tools/check.sh --reads-no-config", "--reads-no-config"),
                             (["tools/check.sh", "--reads-no-config"], "--reads-no-config")):
            with self.subTest(runner=runner):
                problem = block_problem(block("a", runner=runner, clone="/c", checkout="/w")) or ""
                self.assertIn(f"runner contains {flag}", problem)
                self.assertIn(f'"leg_options": ["{flag}"]', problem)
                self.assertIn('full leg in "command" with those flags after --', problem)
        problem = block_problem(block("a", kind="measurement", runner=["bench", "--gpu"], clone="/c",
                                      checkout="/w", requested_revision="head-of:topic"))
        self.assertIn("Omit leg slot flags for a measurement", problem or "")
        self.assertIn("Pin the same full SHA in the command and requested_revision", problem or "")

    def test_leg_options_are_a_closed_argv_allowlist(self) -> None:
        leg = block("a", runner=["check", "--file", "input"], clone="/c", checkout="/w")
        self.assertIsNone(block_problem({**leg, "runner": ["check", "--file", "{file}"],
                                         "leg_options": ["--cpu", "--reads-no-config", "--wait", "0",
                                                         "--wait-window=20", "--deadline", "30",
                                                         "--file", "local list", "--remote", "origin",
                                                         "--base", "main", "--control", "local patch"]}))
        self.assertIsNone(block_problem({**leg, "kind": "measurement",
                                         "leg_options": ["--reads-no-config", "--deadline", "20"]}))
        self.assertIsNone(block_problem({**leg, "kind": "measurement", "leg_options": ["--deadline", "604800"]}))
        for options, problem in [
            ("--cpu", "array of argv words"), ([1], "array of nonempty strings"),
            (["--file", "x\0y"], "without NUL"), (["--file", "\ud800"], "encodable as UTF-8"),
            (["--"], "unsupported option --"),
            (["--box", "other"], "unsupported option --box"), (["--rev", SHA], "unsupported option --rev"),
            (["--checkout", "/different"], "unsupported option --checkout"),
            (["--file=x"], "unsupported option --file=x"), (["--file", "--cpu"], "needs a value"),
            (["--remote", "origin/main"], "must be a remote's name"),
            (["--base", "release..candidate"], "must be a branch name"),
            (["--wait-window=no"], "whole number of seconds"), (["--wait", "-1"], "whole number of seconds"),
            (["--deadline", "0"], "positive whole number"),
            (["--deadline", "604801"], "at most 604800 seconds"), (["--deadline", "9" * 4301], "at most 604800 seconds"),
            (["--wait-window", "--wait-window=1"], "gives --wait-window twice"),
            (["--cpu", "--gpu"], "exclusive"),
        ]:
            with self.subTest(options=options):
                self.assertIn(problem, block_problem({**leg, "leg_options": options}) or "")
        for flag in ("--cpu", "--gpu", "--wait", "--wait-window=20"):
            with self.subTest(flag=flag):
                self.assertIn("only for correctness",
                              block_problem({**leg, "kind": "measurement", "leg_options": [flag]}) or "")
        self.assertIn("only for runner requests", block_problem(block("a", leg_options=[])) or "")

    def test_every_leg_parser_option_has_an_assignment_policy(self) -> None:
        short_or_long = re.compile(r"--?[A-Za-z0-9][A-Za-z0-9-]*=?")
        long_only = re.compile(r"--[A-Za-z0-9][A-Za-z0-9-]*=?")
        parser_options: set[str] = set()
        for fn, pattern, follow_globals in ((legverb.parse_args, short_or_long, True),
                                            (legverb.leg_command, long_only, False)):
            tree = ast.parse(inspect.getsource(fn))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and pattern.fullmatch(node.value):
                    parser_options.add(node.value.removesuffix("="))
                elif follow_globals and isinstance(node, ast.Name):
                    value: Any = vars(legverb).get(node.id)
                    if isinstance(value, Mapping):
                        for key in cast(Mapping[Any, Any], value):
                            if isinstance(key, str) and pattern.fullmatch(key):
                                parser_options.add(key.removesuffix("="))
                    elif isinstance(value, (tuple, list, set, frozenset)):
                        for item in cast(tuple[Any, ...] | list[Any] | set[Any] | frozenset[Any], value):
                            if isinstance(item, str) and pattern.fullmatch(item):
                                parser_options.add(item.removesuffix("="))
        table_options = set(legverb.CLI_OPTIONS)
        self.assertEqual(parser_options, table_options, "every leg parser option must be classified in leg.CLI_OPTIONS")
        usage_options = set(re.findall(r"--[A-Za-z0-9][A-Za-z0-9-]*", legverb.USAGE))
        self.assertEqual(usage_options, table_options)
        self.assertEqual(legverb.REQUIRED_VALUE_FLAGS,
                         {flag for flag, spec in legverb.CLI_OPTIONS.items() if spec.takes_value})
        self.assertEqual((assign.LEG_OPTIONS, assign.CORRECTNESS_LEG_OPTIONS, assign.LEG_SLOT_FLAGS, assign.RUNNER_LEG_FLAGS),
                         assign.option_sets(legverb.CLI_OPTIONS))

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as unknown:
            legverb.parse_args(["--unclassified-option", "--", "true"])
        self.assertEqual(unknown.exception.rc, 2)

        sample_values = {
            "--request": "r1", "--box": "rog", "--rev": SHA, "--checkout": "/c", "--worktree": "/w",
            "--remote": "origin", "--base": "main", "--control": "local.patch", "--file": "local.txt",
        }
        policy_types = get_args(legverb.AssignPolicy)
        for flag, spec in legverb.CLI_OPTIONS.items():
            with self.subTest(flag=flag):
                self.assertIsInstance(spec.assign, policy_types)
                match spec.value:
                    case "none":
                        argv = [flag]
                    case "optional_whole":
                        argv = [flag]
                        eq_parsed = legverb.parse_args([f"{flag}=10", "--", "true"])
                        self.assertEqual((eq_parsed.runner, eq_parsed.slot_flags), (["true"], [f"{flag}=10"]))
                    case "string":
                        argv = [flag, sample_values.get(flag, "value")]
                    case "whole":
                        argv = [flag, "0"]
                    case "positive":
                        argv = [flag, "10"]
                    case _:
                        assert_never(spec.value)
                parsed = legverb.parse_args([*argv, "--", "true"])
                self.assertEqual(parsed.runner, ["true"])
                match spec.target:
                    case "value":
                        self.assertEqual(parsed.values, {flag: argv[1]})
                        self.assertEqual((parsed.slot_flags, parsed.no_config), ([], False))
                    case "slot":
                        self.assertEqual(parsed.slot_flags, argv)
                        self.assertEqual((parsed.values, parsed.no_config), ({}, False))
                    case "no_config":
                        self.assertTrue(parsed.no_config)
                        self.assertEqual((parsed.values, parsed.slot_flags), ({}, []))
                    case _:
                        assert_never(spec.target)

                runner = ["check", "{file}"] if flag == "--file" else ["check"]
                correctness_req = block("a", runner=runner, clone="/c", checkout="/w", leg_options=argv)
                measurement_req = block("a", kind="measurement", runner=runner, clone="/c", checkout="/w", leg_options=argv)
                in_runner = block("a", runner=["check", flag], clone="/c", checkout="/w")
                match spec.assign:
                    case legverb.AllowInLegOptions(kinds=kinds, refuse_in_runner=refuse_in_runner):
                        self.assertIsNone(block_problem(correctness_req))
                        match kinds:
                            case "any":
                                self.assertIsNone(block_problem(measurement_req))
                            case "correctness":
                                self.assertIn("only for correctness", block_problem(measurement_req) or "")
                            case _:
                                assert_never(kinds)
                        if refuse_in_runner:
                            self.assertIn(f"runner contains {flag}", block_problem(in_runner) or "")
                        else:
                            self.assertIsNone(block_problem(in_runner))
                    case legverb.SetByAssign() | legverb.RunnerOnly():
                        self.assertIn(f"unsupported option {flag}", block_problem(correctness_req) or "")
                        self.assertIsNone(block_problem(in_runner))
                    case legverb.RefuseInRequest():
                        self.assertIn(f"unsupported option {flag}", block_problem(correctness_req) or "")
                        self.assertIn(f"runner contains {flag}", block_problem(in_runner) or "")
                    case _:
                        assert_never(spec.assign)

    def test_option_policy_table_covers_refused_and_runner_only_policies(self) -> None:
        extended = {
            **legverb.CLI_OPTIONS,
            "--internal-flag": legverb.OptionSpec("none", "slot", legverb.RefuseInRequest()),
            "--runner-owned": legverb.OptionSpec("none", "slot", legverb.RunnerOnly()),
        }
        allowed, correctness_only, slot_flags, runner_refused = assign.option_sets(extended)
        self.assertNotIn("--internal-flag", allowed)
        self.assertIn("--internal-flag", runner_refused)
        self.assertNotIn("--runner-owned", allowed)
        self.assertNotIn("--runner-owned", runner_refused)
        with (mock.patch.object(legverb, "CLI_OPTIONS", extended),
              mock.patch.multiple(assign, LEG_OPTIONS=allowed, CORRECTNESS_LEG_OPTIONS=correctness_only,
                                  LEG_SLOT_FLAGS=slot_flags, RUNNER_LEG_FLAGS=runner_refused)):
            self.assertIn("unsupported option --internal-flag",
                          block_problem(block("a", runner=["check"], clone="/c", checkout="/w",
                                              leg_options=["--internal-flag"])) or "")
            refused = block_problem(block("a", runner=["check", "--internal-flag"], clone="/c", checkout="/w")) or ""
            self.assertIn("runner contains --internal-flag", refused)
            self.assertNotIn("Move leg flags into", refused)
            self.assertIn('full leg in "command" with those flags after --', refused)
            self.assertIn("unsupported option --runner-owned",
                          block_problem(block("a", runner=["check"], clone="/c", checkout="/w",
                                              leg_options=["--runner-owned"])) or "")
            self.assertIsNone(block_problem(block("a", runner=["check", "--runner-owned"], clone="/c", checkout="/w")))

    def test_file_pairing_is_checked_when_the_runner_argv_is_known(self) -> None:
        leg = block("a", runner=["check", "prefix{file}"], clone="/c", checkout="/w")
        self.assertIn("which the runner does not have",
                      block_problem({**leg, "leg_options": ["--file", "list"]}) or "")
        self.assertIn("which was not given", block_problem({**leg, "runner": ["check", "{file}"]}) or "")
        self.assertIsNone(block_problem({**leg, "runner": 'check "$LIST"', "leg_options": ["--file", "list"]}))

    def test_runner_reading_checks_complete_words_without_expanding_shell_syntax(self) -> None:
        for runner in ("tools/check.sh '--cpu label'", ["tools/check.sh", "--gpu label"], 'tools/check.sh "$FLAGS"'):
            with self.subTest(runner=runner):
                self.assertIsNone(block_problem(block("a", runner=runner, clone="/c", checkout="/w")))
        self.assertIn("complete shell words",
                      block_problem(block("a", runner="tools/check.sh '", clone="/c", checkout="/w")) or "")
        for runner in ("tools/check.sh --cpu>/tmp/log", "tools/check.sh # --cpu", "tools/check.sh\ntrue"):
            with self.subTest(runner=runner):
                problem = block_problem(block("a", runner=runner, clone="/c", checkout="/w"))
                self.assertIn('a full leg in "command" for shell syntax', problem or "")

    def test_the_base_allowlist(self) -> None:
        self.assertIsNone(base_problem(BASE))
        self.assertIn("takes only", base_problem({**BASE, "standing": True}) or "")
        self.assertIn("must give transport", base_problem({k: v for k, v in BASE.items() if k != "transport"}) or "")
        self.assertIn("not one JSON object", base_problem([BASE]) or "")

    def test_the_triage_base(self) -> None:
        """THE TRIAGE BASE (ludics#1476): the triple prep writes, all-or-nothing and shape-checked."""
        self.assertIsNone(base_problem({**BASE, **TRIAGE}))
        cases: dict[str, tuple[dict[str, Any], str]] = {
            "a reason alone": ({"triage_reason": "red"}, "together or none of them"),
            "a halt alone": ({"triage_halt": "h1"}, "together or none of them"),
            "boxes alone": ({"triage_boxes": ["rog"]}, "together or none of them"),
            "no boxes list": ({k: v for k, v in TRIAGE.items() if k != "triage_boxes"}, "not only triage_reason, triage_halt"),
            "no halt": ({k: v for k, v in TRIAGE.items() if k != "triage_halt"}, "together or none of them"),
            "no reason": ({k: v for k, v in TRIAGE.items() if k != "triage_reason"}, "together or none of them"),
            "a blank reason": ({**TRIAGE, "triage_reason": " "}, "triage_reason must be a nonempty string"),
            "a non-string halt": ({**TRIAGE, "triage_halt": 1}, "triage_halt must be a nonempty string"),
            "a string of boxes": ({**TRIAGE, "triage_boxes": "rog"}, "nonempty list of distinct box names"),
            "a box twice": ({**TRIAGE, "triage_boxes": ["rog", "rog"]}, "nonempty list of distinct box names"),
            "no boxes": ({**TRIAGE, "triage_boxes": []}, "nonempty list of distinct box names"),
        }
        for name, (fields, why) in cases.items():
            with self.subTest(name):
                self.assertIn(why, base_problem({**BASE, **fields}) or "")

    def test_parse(self) -> None:
        got = parse(["--request", "a", "/b.json", "-", "--request", "a", "--no-gap", "--deadline", "60", "--status", "/s"])
        self.assertEqual((got.base, got.requests, got.only, got.no_gap, got.deadline, got.status),
                         ("/b.json", "-", ["a"], True, "60", "/s"))
        err = io.StringIO()
        for args in (["/b.json"], ["/b.json", "/r", "--oops"], ["/b.json", "/r", "--deadline", "0"],
                     ["/b.json", "/r", "--unstick", "box", "w"],
                     # THE STATUS never replaces the message a resend sends, nor what assign reads (ludics#1234).
                     ["/b.json", "/r", "--message", "/m", "--status", "/m"], ["/b.json", "/r", "--status", "/b.json"],
                     ["/b.json", "/r", "--status", "/r"], ["/b.json", "/r", "--status", ""]):
            with contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
                parse(args)
            self.assertEqual(caught.exception.rc, 2, args)


class Composition(unittest.TestCase):
    def test_assignment_names_the_form_per_kind_and_leaves_legs_wrapped_once(self) -> None:
        for kind, form in (("correctness", "execution slot --cpu --wait 1800 --wait-window -- <command> (use --gpu instead of --cpu"
                                           " for a GPU batch), a plain harness or benchmark as <command> = fleet-worker.sh"
                                           " execution hold --record <a new run directory, EXECUTION_RESULT's run> -- <it>"),
                           ("measurement", "execution hold --request a --record <a new run directory, EXECUTION_RESULT's run> -- <command>")):
            with self.subTest(kind=kind):
                text = assign.assignment_text(block("a", kind=kind), "true", SHA)
                expected = ("run it as: an execution leg command runs as written; for a bare batch on rog, "
                            f"{form}; when <command> is the project's test runner, its own record is the run")
                if kind == "correctness":
                    expected += ". When the slot is bg-run.sh's direct command, add --request a before -- to mark its release"
                self.assertEqual([line for line in text.splitlines() if line.startswith("run it as:")], [expected])
                text = assign.assignment_text(block("a", kind=kind, checkout="/srv/a b"), "true", SHA)
                # A slot batch that names no checkout has no commit in its record (#2402); a hold records it unasked.
                self.assertEqual("--wait-window --own-checkout '/srv/a b' -- <command>" in text, kind == "correctness", text)
                leg = block("a", kind=kind, runner="true", clone="/c", checkout="/w")
                text = assign.assignment_text(leg, leg_command("fw", leg, SHA), SHA)
                self.assertIn("run it as: the command above already uses execution leg", text)
                self.assertNotIn("-- <command>", text)

    def test_an_assigned_correctness_command_waits_for_a_slot_as_the_briefs_batch_does(self) -> None:
        """THE BATCH WAIT (ludics#1766): a bare batch's assigned wrapper carries the brief's ``--wait`` and
        ``--wait-window`` (the 600 s slot default refused a full suite that ran at 1800); a leg carries
        ``--wait-window`` and leaves its wait to the leg's own, longer, default (#1620)."""
        self.assertEqual(execution.BATCH_SLOT_WAIT, "1800")
        self.assertEqual(assign.BATCH_FORM, "execution slot --cpu --wait 1800 --wait-window")
        text = assign.assignment_text(block("a"), "tools/test-run.sh run", SHA)
        self.assertIn(f"for a bare batch on rog, {assign.BATCH_FORM} -- <command>", text)
        leg = block("a", runner="tools/test-run.sh run", clone="/c", checkout="/w")
        words = shlex.split(leg_command("fw", leg, SHA).split(" -- ")[0])
        self.assertIn("--wait-window", words)
        self.assertNotIn("--wait", words, "a leg's slot wait is leg.py's LEG_SLOT_WAIT, not a rendered one")
        self.assertGreaterEqual(int(legverb.LEG_SLOT_WAIT), int(execution.BATCH_SLOT_WAIT))
        own = block("a", runner="tools/test-run.sh run", clone="/c", checkout="/w", leg_options=["--wait", "900"])
        words = shlex.split(leg_command("fw", own, SHA).split(" -- ")[0])
        self.assertEqual(words[words.index("--wait") + 1], "900", "a worker's own leg --wait stands")
        self.assertEqual(words.count("--wait"), 1)

    def test_manually_wrapped_legs_are_run_as_written_for_both_kinds(self) -> None:
        for kind in ("correctness", "measurement"):
            request = block("a", kind=kind, execution_host="other", command="fw execution leg --request a -- true")
            text = assign.assignment_text(request, request["command"], SHA)
            self.assertIn("run it as: an execution leg command runs as written; for a bare batch on other,", text)
            self.assertIn("command: fw execution leg --request a -- true", text)

    def test_a_correctness_leg_waits_out_a_window_and_a_measurement_leg_does_not(self) -> None:
        leg = block("a", runner="tools/test-run.sh run --x", clone="/srv/p", checkout="/srv/wt")
        self.assertEqual(leg_command("fw", leg, SHA), f"fw execution leg --request a --rev {SHA} --checkout /srv/p"
                                                     " --worktree /srv/wt --wait-window -- tools/test-run.sh run --x")
        measured = {**leg, "kind": "measurement", "runner": ["bench", "a b"]}
        self.assertEqual(leg_command("fw", measured, SHA),
                         f"fw execution leg --request a --rev {SHA} --checkout /srv/p --worktree /srv/wt -- bench 'a b'")

    def test_leg_options_and_runner_argv_take_their_own_sides_of_the_separator(self) -> None:
        request = block("a", runner=["check", "--file", "runner input", "{file}"], clone="/c", checkout="/w",
                        leg_options=["--wait-window=20", "--file", "my list; 'quoted'"])
        self.assertEqual(shlex.split(leg_command("fw", request, SHA)),
                         ["fw", "execution", "leg", "--request", "a", "--rev", SHA, "--checkout", "/c",
                          "--worktree", "/w", "--wait-window=20", "--file", "my list; 'quoted'",
                          "--", "check", "--file", "runner input", "{file}"])

    def test_the_fleet_worker_is_named_from_home(self) -> None:
        cfg = load_config("/home/u/.claude/skills/issue-wave/scripts/fleet-worker.sh", {"HOME": "/home/u"})
        self.assertEqual(fleet_worker_word(cfg), "~/.claude/skills/issue-wave/scripts/fleet-worker.sh")
        cfg = load_config("/opt/my fleet/fleet-worker.sh", {"HOME": "/home/u"})
        self.assertEqual(fleet_worker_word(cfg), "'/opt/my fleet/fleet-worker.sh'")

    def test_the_payload_is_the_base_and_the_request_with_its_checkout_beside(self) -> None:
        got = payload_of(BASE, block("a", command="x", checkout="/wt", log="/l", purpose="mine"))
        self.assertEqual(got["checkout"], "/wt")
        self.assertEqual(got["purpose"], "mine")
        self.assertNotIn("log", got)
        self.assertNotIn("command", got)
        self.assertIn("the worker asked: x", got["evidence"])

    def test_the_coordinators_note_reaches_the_worker_and_no_request_field(self) -> None:
        """THE NOTE (ludics#1967): said on the assignment and in the evidence; the request, which a retry repeats, has none."""
        base = {**BASE, "note": "macbook-pro is yours to use\nagain"}
        self.assertIsNone(assign.base_problem(base))
        self.assertIn("note must be a nonempty string", assign.base_problem({**BASE, "note": " "}) or "")
        got, bare = (payload_of(b, block("a", command="x")) for b in (base, BASE))
        self.assertEqual({k: v for k, v in got.items() if k != "evidence"}, {k: v for k, v in bare.items() if k != "evidence"})
        self.assertIn("; the coordinator's note: macbook-pro is yours to use", got["evidence"])
        self.assertNotIn("note", bare["evidence"])

    def test_a_triage_base_puts_its_reason_in_the_request_and_the_rest_beside(self) -> None:
        got = payload_of({**BASE, **TRIAGE}, block("a", command="x"))
        self.assertEqual(got["triage_reason"], "owner of red abc")
        self.assertEqual((got["triage_boxes"], got["triage_halt"]), (["mac", "rog"], "h1"))
        self.assertNotIn("triage_reason", payload_of(BASE, block("a", command="x")))

    def test_a_block_sets_no_triage_field(self) -> None:
        for key, value in TRIAGE.items():
            with self.subTest(key):
                fields: dict[str, Any] = {key: value}
                self.assertIsNotNone(block_problem(block("a", **fields)))

    def test_a_measurements_inputs_ride_beside_the_request_with_the_bases_branch(self) -> None:
        """ludics#1695: THE MEASUREMENT'S OWNER -- the base's branch rides beside declared inputs only."""
        owned = {**BASE, "branch": "claude/w1-1"}
        got = payload_of(owned, block("m", kind="measurement", command="x", inputs=["bench/"]))
        self.assertEqual((got["inputs"], got["owner_branch"]), (["bench/"], "claude/w1-1"))
        self.assertNotIn("branch", got, "the base's branch is never a request field")
        plain = payload_of(owned, block("m", kind="measurement", command="x"))
        self.assertFalse({"inputs", "owner_branch", "branch"} & set(plain), "no inputs, no owner")
        self.assertNotIn("owner_branch", payload_of(BASE, block("m", kind="measurement", command="x", inputs=["bench/"])))
        self.assertIsNone(base_problem(owned))
        self.assertIn("one branch name", base_problem({**BASE, "branch": "a..b"}) or "")

    def test_a_block_declares_inputs_only_for_a_measurement_and_in_their_grammar(self) -> None:
        self.assertIsNone(block_problem(block("m", kind="measurement", inputs=["bench/", "src/*.ml"])))
        self.assertIn("a correctness block declares none", block_problem(block("c", inputs=["bench/"])) or "")
        for bad in ([], "bench/", ["/abs"], ["a/../b"], ["a", "a"]):
            with self.subTest(bad=bad):
                self.assertIsNotNone(block_problem(block("m", kind="measurement", inputs=bad)))
        self.assertIsNone(block_problem(block("m", kind="measurement", inputs=["x"], settings_only=False)))
        self.assertIn("true or false", block_problem(block("m", kind="measurement", inputs=["x"], settings_only="yes")) or "")
        self.assertIn("settings_only is a measurement's", block_problem(block("c", settings_only=True)) or "")
        self.assertEqual(payload_of(BASE, block("m", kind="measurement", command="x", settings_only=True)).get("settings_only"), None)
        kept = payload_of(BASE, block("m", kind="measurement", command="x", inputs=["x"], settings_only=False))
        self.assertNotIn("settings_only", kept)
        self.assertIn("owner_branch", block_problem(block("m", kind="measurement", owner_branch="x")) or "",
                      "a block names no owner: that is the coordinator's base")

    def test_a_head_of_revision_is_read_off_the_record(self) -> None:
        moved = "c" * 40
        head = block("a", requested_revision="head-of:claude/x")
        self.assertEqual(assigned_revision(json.dumps({"resolved_revision": moved}, indent=2) + "\nREFRESH OK\n", head), moved)
        self.assertIsNone(assigned_revision("not json", head))
        self.assertIsNone(assigned_revision(json.dumps({"state": "launching"}), head))
        self.assertEqual(assigned_revision("", block("a")), SHA)


class AssignHarness(unittest.TestCase):
    """``cmd_assign`` against fakes: the steps (``answers`` by request id), the board (written through the
    real board store), the listing and the unstick."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp())  # as assign names its outputs (outputs.py); macOS links /var
        self.addCleanup(lambda: [os.unlink(os.path.join(self.dir, f)) for f in os.listdir(self.dir)] and None)
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere"})
        self.base = self.write("base.json", json.dumps(BASE))
        self.placements: list[tuple[str, str, str, str]] = []
        self.placement_rc = 0
        self.calls: list[list[str]] = []
        self.payloads: list[dict[str, Any]] = []
        self.unsticks: list[tuple[str, str, str]] = []
        self.events: list[str] = []  # the order of listings, probes, wakes, steps and placements (THE WAKE ON THE HAND PATH)

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def assign(self, args: list[str], answers: dict[str, StepResult], records: Sequence[dict[str, Any]] = (),
               unstick_rc: int = 0, unstick_err: str = "", step_err: str = "",
               listings: Sequence[Done] = ()) -> tuple[int, str, str]:
        def call(_cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> StepResult:
            self.payloads.append(payload)
            self.calls.append([*verb, payload["request_id"]])
            self.events.append(f"step {payload['request_id']}")
            sys.stderr.write(step_err)  # what step() relays of a child's stderr
            return answers[payload["request_id"]]

        def resend(_cfg: Config, box: str, name: str, file: str) -> Done:
            self.unsticks.append((box, name, file))
            return Done(unstick_rc, unstick_err)

        def placement(_cfg: Config, wave: str, worker: str, host: str, checkout: str) -> int:
            self.placements.append((wave, worker, host, checkout))
            self.events.append(f"placement {host}")
            if self.placement_rc:
                return self.placement_rc
            with contextlib.redirect_stdout(io.StringIO()):
                return boardstore.run(["-", self.dir, "placement", "coord", json.dumps(
                    {"wave": wave, "worker": worker, "host": host, "checkout": checkout})])

        read = list(listings)

        def listing(_cfg: Config) -> Done:
            self.events.append("listing")
            return read.pop(0) if read else Done(0, json.dumps(list(records)))

        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.object(assign, "record_placement", side_effect=placement),
              mock.patch.object(execution, "listing", side_effect=listing),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            rc = cmd_assign(self.cfg, args, call=call, resend=resend)
        return rc, out.getvalue(), err.getvalue()

    def status(self, path: str) -> dict[str, Any]:
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def sleepers(self, asleep: dict[str, list[str]], wakes: dict[str, tuple[int | None, str]]) -> tuple[Any, Any]:
        """A probe that answers each box's listed words in turn (then "up") and a wake that answers each
        box's outcome, both recorded in ``self.events``; the wake fails a case that asks it after a step."""
        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            self.events.append(f"probe {box}")
            words = asleep.get(box, [])
            word = words.pop(0) if words else "up"
            said = {"asleep": "ssh: connect to host port 22: Operation timed out",
                    "unprobed": "ssh could not be started here: No such file or directory",
                    "unresolved": "ssh: Could not resolve hostname host: Name or service not known; check the name"}
            return word, said.get(word, "")

        def rouse(_cfg: Config, box: str) -> tuple[int | None, str]:
            self.assertFalse([e for e in self.events if e.startswith(("step ", "placement "))],
                             "the wake runs before any step or placement: outside every lock assign's calls take")
            self.events.append(f"wake {box}")
            return wakes[box]

        return reach, rouse


class Outcomes(AssignHarness):
    def test_a_call_with_no_fake_never_reaches_the_real_step_or_unstick(self) -> None:
        check_real_steps_refused(self)

    def test_one_refused_among_two_leaves_the_other_assigned(self) -> None:
        requests = self.write("r.txt", message(block("a"), block("m", host="tuf", kind="measurement")))
        rc, out, err = self.assign([self.base, requests, "--deadline", "600"], {"a": StepResult(0, "{}"), "m": StepResult(1, "")})
        self.assertEqual(rc, 1)
        self.assertIn("EXECUTION_ASSIGNED a\n", out)
        self.assertNotIn("EXECUTION_ASSIGNED m", out)
        self.assertIn(f"ASSIGN ASSIGNED a correctness rog {SHA}", err)
        self.assertIn("ASSIGN REFUSED m: the window exited 1", err)
        self.assertEqual(self.calls, [["execution", "run", "a"], ["execution", "window", "--deadline", "600", "tuf", "m"]])

    def test_every_measurement_records_a_deadline(self) -> None:
        """THE MEASUREMENT'S DEADLINE (ludics#1755): the call's, else the block's, else the hour."""
        leg_form = {"runner": ["bench"], "clone": "/srv/r", "checkout": "/srv/w"}
        for what, extra, flags, want in (
                ("the default", {}, [], 3600),
                ("the block's own", {"deadline": 18000}, [], 18000),
                ("the coordinator's over it", {"deadline": 18000}, ["--deadline", "600"], 600),
                ("a command's text is not read", {"command": "bench --deadline 99"}, [], 3600),
                ("nor its leg options, which the leg's release raises it by", {**leg_form, "leg_options": ["--deadline", "900"]}, [], 3600)):
            with self.subTest(what):
                self.calls.clear()
                requests = self.write("r.txt", message(block("m", host="tuf", kind="measurement", **extra)))
                rc, out, err = self.assign([self.base, requests, *flags], {"m": StepResult(0, "{}")})
                self.assertEqual((rc, self.calls), (0, [["execution", "window", "--deadline", str(want), "tuf", "m"]]), err)
                self.assertIn(f"\ndeadline: {want}s from the hold's opening", out)

    def test_a_deadline_is_a_measurements_whole_seconds(self) -> None:
        measured = block("m", kind="measurement")
        for bad in (0, -1, True, "600", 1.5, None, 7 * 24 * 3600 + 1):
            with self.subTest(bad=bad):
                self.assertIn("whole number of seconds", block_problem({**measured, "deadline": bad}) or "")
        self.assertIn("deadline is a measurement's", block_problem({**block("a"), "deadline": 600}) or "")
        requests = self.write("r.txt", message(block("a")))
        self.assertNotIn("\ndeadline:", self.assign([self.base, requests], {"a": StepResult(0, "{}")})[1])

    def test_a_step_that_cannot_start_reports_the_executable(self) -> None:
        missing = os.path.join(self.dir, "missing fleet-worker.sh")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            answer = real_step(load_config(missing, {"HOME": "/nowhere"}), ["execution", "run"], block("a"))
        self.assertEqual((answer.rc, answer.out), (127, ""))
        self.assertIn(f"{shlex.quote(missing)}: No such file or directory", err.getvalue())

    def test_a_step_that_cannot_stage_its_payload_asks_nothing(self) -> None:
        problem = OSError(errno.ENOSPC, "fixture: no space for payload")
        err = io.StringIO()
        with (mock.patch.object(tempfile, "mkstemp", side_effect=problem),
              mock.patch.object(assign.subprocess, "Popen") as launch,
              contextlib.redirect_stderr(err)):
            answer = real_step(self.cfg, ["execution", "run"], block("a"))
        launch.assert_not_called()
        self.assertEqual((answer.rc, answer.out), (1, ""))
        self.assertIn("cannot stage the payload: fixture: no space for payload; nothing asked", err.getvalue())

    def test_post_start_io_errors_require_reconciliation(self) -> None:
        script = self.write("fleet-worker.sh", "#!/bin/sh\nprintf '%s\\n' started >&2\nprintf '%s\\n' '{}'\n")
        os.chmod(script, 0o755)
        cfg = load_config(script, {"HOME": "/nowhere"})
        requests = self.write("r.txt", message(block("a", checkout="/wt")))

        for fault in ("relay", "seek", "read", "persistent relay"):
            with self.subTest(fault=fault), tempfile.TemporaryFile() as captured:
                problem = OSError(errno.EIO, f"fixture: {fault}")
                err, out = io.StringIO(), io.StringIO()
                spool = mock.MagicMock(wraps=captured)
                spool.__enter__.return_value = spool
                if fault in ("seek", "read"):
                    getattr(spool, fault).side_effect = problem

                def write_stderr(text: str) -> int:
                    if fault == "persistent relay" or (fault == "relay" and text == "started\n"):
                        raise problem
                    return err.write(text)

                stream = mock.Mock(wraps=err)
                stream.write.side_effect = write_stderr
                msg = os.path.join(self.dir, "assignment.txt")
                resend = mock.Mock(return_value=0)
                with (mock.patch.object(tempfile, "TemporaryFile", return_value=spool),
                      mock.patch.object(execution, "listing", return_value=Done(0, "[]")),
                      mock.patch.object(assign, "record_placement") as placement,
                      contextlib.redirect_stdout(out), contextlib.redirect_stderr(stream)):
                    rc = cmd_assign(cfg, [self.base, requests, "--message", msg, "--unstick", "box", "w"],
                                    call=real_step, resend=resend)
                stream.write.assert_any_call("started\n")
                self.assertEqual((rc, out.getvalue()), (4, ""))
                placement.assert_not_called()
                resend.assert_not_called()
                self.assertFalse(os.path.exists(msg))
                self.assertNotIn("nothing asked", err.getvalue())
                if fault != "persistent relay":
                    self.assertIn("ASSIGN UNKNOWN a: the run's outcome is unknown", err.getvalue())
                    self.assertIn(f"fixture: {fault}", err.getvalue())
                    self.assertIn("reconcile it, never retry it blind", err.getvalue())

    def test_persistent_reporting_failure_preserves_exit_4_at_shutdown(self) -> None:
        script = self.write("fleet-worker.sh", "#!/bin/sh\nprintf '%s\\n' started >&2\n")
        os.chmod(script, 0o755)
        requests = self.write("r.txt", message(block("a")))
        for stream in ("stderr", "stdout"):
            with self.subTest(stream=stream):
                status = os.path.join(self.dir, f"status-{stream}.json")
                run = subprocess.run([sys.executable, "-c", """
import os
import sys
from unittest.mock import patch
from ludics import cli
from ludics.fleetworker import assign, execution
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import UNREACHABLE, Done

reader, writer = os.pipe()
os.close(reader)
setattr(sys, sys.argv[1], os.fdopen(writer, "w", buffering=4096))
cfg = load_config(sys.argv[2], {"HOME": "/nowhere"})
with patch.object(execution, "listing", return_value=Done(0, "[]")), patch.object(assign, "probe", return_value=("up", "")):
    rc = cli.main_guard("fleet-worker.sh", lambda args: assign.cmd_assign(cfg, args), sys.argv[3:])
sys.exit(rc)
""", stream, script, self.base, requests, "--status", status], capture_output=True, text=True, timeout=10)
                self.assertEqual((run.returncode, run.stdout), (4, ""), run.stderr)
                self.assertEqual(self.status(status), {"exit": 4, "unstick": "not-asked", "tally": [], "lease_lost": "", "asleep": []})
                if stream == "stdout":
                    self.assertIn("ASSIGN ASSIGNED a ", run.stderr)

    def test_a_steps_progress_reaches_the_reader_while_the_step_is_still_waiting(self) -> None:
        progress = "waiting for the window gap"
        release = os.path.join(self.dir, "saw-progress")
        script = self.write("fleet-worker.sh", "#!/bin/sh\n"
                            f"printf '%s\\n' {shlex.quote(progress)} >&2\n"
                            "for attempt in 1 2 3 4 5 6 7 8 9 10; do\n"
                            f"  if [ -f {shlex.quote(release)} ]; then printf '%s\\n' pending; exit 3; fi\n"
                            "  sleep 0.1\n"
                            "done\n"
                            "exit 9\n")
        os.chmod(script, 0o755)

        class Reader(io.StringIO):
            def write(self, text: str, /) -> int:
                if progress in text:
                    with open(release, "w"):
                        pass
                return super().write(text)

        with contextlib.redirect_stderr(Reader()):
            answer = real_step(load_config(script, {"HOME": "/nowhere"}), ["execution", "window"], block("m"))
        self.assertEqual((answer.rc, answer.out), (3, "pending\n"))

    def test_action_required_survives_other_refusals_and_assignments_unless_the_outcome_is_unknown(self) -> None:
        requests = self.write("r.txt", message(block("a"), block("b"), block("c")))
        answers = {"a": StepResult(5, "", "push the branch"), "b": StepResult(1, ""), "c": StepResult(0, "{}")}
        rc, out, err = self.assign([self.base, requests], answers)
        self.assertEqual(rc, 5)
        self.assertEqual([line for line in out.splitlines() if line.startswith("EXECUTION_ASSIGNED")],
                         ["EXECUTION_ASSIGNED c"])
        self.assertEqual(err.splitlines()[-1], "ASSIGN ACTION REQUIRED a: push the branch")
        rc, _, err = self.assign([self.base, requests], {**answers, "b": StepResult(4, "")})
        self.assertEqual(rc, 4)
        self.assertNotIn("ASSIGN ACTION REQUIRED", err)

    def test_assigned_legs_and_already_retry_preserve_each_placement_once(self) -> None:
        # The actual shipped store applies each write; no mock of the union logic.
        with contextlib.redirect_stdout(io.StringIO()):
            boardstore.main(["-", self.dir, "set", "coord", json.dumps({"wave": "w", "create": True,
                "new_row": True, "task": "t42", "fields": [["worker", BASE["worker"]],
                ["placements", '[{"box": "mac", "path": "/worker"}]'], ["exec_hosts", "mac"]]})])
        self.addCleanup(lambda: shutil.rmtree(os.path.join(self.dir, "boards")))
        requests = self.write("r.txt", message(block("a", runner="check", clone="/repo", checkout="/w t"),
                                               block("b", host="tuf", runner="check", clone="/repo", checkout="/w t")))
        args = [self.base, requests]
        self.assertEqual(self.assign(args, {"a": StepResult(0, "{}"), "b": StepResult(0, "{}")} )[0], 0)
        records = [{"request_id": name, "state": state, "checkout": "/w t",
                    "request": {**BASE, "execution_host": host}}
                   for name, state, host in (("a", "launching", "rog"), ("b", "concluded", "tuf"))]
        # Simulate the interrupted write after an earlier dispatch; ALREADY repairs it.
        path = os.path.join(self.dir, "boards", "w.json")
        with open(path) as stream:
            doc = json.load(stream)
        doc["tasks"][0]["placements"] = [{"box": "mac", "path": "/worker"}, {"box": "rog", "path": "/w t"}]
        with open(path, "w") as stream:
            json.dump(doc, stream)
        for _ in range(2):
            rc, out, _ = self.assign(args, {}, records)
            self.assertEqual((rc, out), (0, ""))
        with open(path) as stream:
            row = json.load(stream)["tasks"][0]
        self.assertEqual(row["placements"], [{"box": "mac", "path": "/worker"}, {"box": "rog", "path": "/w t"},
                                             {"box": "tuf", "path": "/w t"}], "each pair once, whole, a blank and all")
        self.assertNotIn("farside", row["fields"])
        self.assertEqual(row["fields"]["exec_hosts"], "mac,rog,tuf")
        self.assertEqual(len(self.calls), 2, "ALREADY never dispatches again")
        self.assertEqual(len(self.placements), 6)

    def test_an_old_rows_text_survives_an_assigned_checkout_until_its_repair_keeps_both(self) -> None:
        """ludics#1558, one row through its life: a row from before the placements (its ``farside`` text)
        gets an assigned checkout through ALREADY, stays unconverted for every reader, and the repair that
        states its whole list retires the text and keeps the assigned checkout."""
        from ludics.fleetworker import farsideclose
        with contextlib.redirect_stdout(io.StringIO()):
            boardstore.main(["-", self.dir, "set", "coord", json.dumps({"wave": "w", "create": True,
                "new_row": True, "task": "t42", "fields": [["worker", BASE["worker"]], ["state", "launched"]]})])
        self.addCleanup(lambda: shutil.rmtree(os.path.join(self.dir, "boards")))
        path = os.path.join(self.dir, "boards", "w.json")
        old = "mac:/h/team repo-worktrees/w1-42 rog:/h/wts/w1-42-gpu"
        with open(path) as stream:
            doc = json.load(stream)
        doc["tasks"][0]["fields"]["farside"] = old
        with open(path, "w") as stream:
            json.dump(doc, stream)
        requests = self.write("r.txt", message(block("a", runner="check", clone="/repo", checkout="C:/wt")))
        records = [{"request_id": "a", "state": "launching", "checkout": "C:/wt", "request": {**BASE, "execution_host": "rog"}}]
        self.assertEqual(self.assign([self.base, requests], {}, records)[0], 0)
        with open(path) as stream:
            row = json.load(stream)["tasks"][0]
        self.assertEqual((row["fields"]["farside"], row["placements"]), (old, [{"box": "rog", "path": "C:/wt"}]))
        rows = farsideclose.rows_of({"tasks": [row]})
        self.assertEqual((rows[0].legacy, rows[0].placements), (old, [("rog", "C:/wt")]), "unconverted, its checkout recorded")
        repaired = [{"box": "mac", "path": "/h/team repo-worktrees/w1-42"}, {"box": "rog", "path": "/h/wts/w1-42-gpu"},
                    {"box": "rog", "path": "C:/wt"}]
        with contextlib.redirect_stdout(io.StringIO()):
            boardstore.main(["-", self.dir, "set", "coord", json.dumps({"wave": "w", "task": "t42",
                "fields": [["replace_placements", json.dumps(repaired)]]})])
        with open(path) as stream:
            row = json.load(stream)["tasks"][0]
        self.assertEqual((row["fields"].get("farside"), row["placements"]), (None, repaired))
        self.assertEqual(farsideclose.rows_of({"tasks": [row]})[0].legacy, "")

    def test_board_failure_keeps_assignment_and_retry_repairs_without_dispatch(self) -> None:
        requests = self.write("r.txt", message(block("a", checkout="/wt")))
        self.placement_rc = 4
        rc, out, err = self.assign([self.base, requests], {"a": StepResult(0, "{}")})
        self.assertEqual(rc, 1)
        self.assertIn("EXECUTION_ASSIGNED a", out)
        self.assertIn("ASSIGN BOARD NOTE", err)
        self.placement_rc = 0
        self.assertEqual(self.assign([self.base, requests], {}, [{"request_id": "a", "state": "launching",
            "checkout": "/wt", "request": {**BASE, "execution_host": "rog"}}])[0], 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.placements), 2)

    def test_post_dispatch_report_eio_reaches_status_without_retry(self) -> None:
        requests = self.write("r.txt", message(block("a", checkout="/wt"), block("b")))
        msg = os.path.join(self.dir, "assignment.txt")
        for prefix, placement_rc, expected, lease in (
            ("ASSIGN ASSIGNED a ", 0, 4, ""),
            ("ASSIGN BOARD NOTE a:", 1, 4, ""),
            ("ASSIGN LEASE LOST a:", 6, 6, "the placement of a"),
        ):
            with self.subTest(prefix=prefix):
                status = os.path.join(self.dir, f"status-{placement_rc}.json")
                out, diagnostic = io.StringIO(), io.StringIO()

                def write_stderr(line: str) -> int:
                    if line.startswith(prefix):
                        raise OSError(errno.EIO, "fixture: reporting failed")
                    return diagnostic.write(line)

                stream = mock.Mock(wraps=diagnostic)
                stream.write.side_effect = write_stderr
                call = mock.Mock(return_value=StepResult(0, "{}"))
                resend = mock.Mock()
                with (mock.patch.object(execution, "listing", return_value=Done(0, "[]")),
                      mock.patch.object(assign, "record_placement", return_value=placement_rc),
                      contextlib.redirect_stdout(out), contextlib.redirect_stderr(stream)):
                    rc = cli.main_guard("fleet-worker.sh", lambda args: cmd_assign(self.cfg, args, call=call, resend=resend),
                                        [self.base, requests, "--message", msg, "--unstick", "box", "w", "--status", status])
                self.assertTrue(any(args[0].startswith(prefix) for args, _ in stream.write.call_args_list))
                self.assertEqual((rc, out.getvalue()), (expected, ""))
                self.assertEqual(self.status(status), {"exit": expected, "unstick": "nothing-assigned", "tally": [], "lease_lost": lease, "asleep": []})
                call.assert_called_once()
                resend.assert_not_called()
                self.assertFalse(os.path.exists(msg))

    def test_an_unread_registry_writes_its_status_though_nobody_reads_stderr(self) -> None:
        status, gone = os.path.join(self.dir, "status.json"), mock.Mock()
        gone.write.side_effect = BrokenPipeError(errno.EPIPE, "fixture: the reader is gone")
        gone.fileno.side_effect = OSError(errno.EBADF, "fixture")
        unread = Done(UNREACHABLE, "", unresolved="Could not resolve hostname hub: Name or service not known")
        with (mock.patch.object(execution, "listing", return_value=unread), contextlib.redirect_stdout(io.StringIO()),
              contextlib.redirect_stderr(gone)):
            rc = cmd_assign(self.cfg, [self.base, self.write("r.txt", message(block("a"))), "--status", status])
        self.assertEqual((rc, self.status(status)["exit"]), (4, 4))
        gone.write.assert_called()

    def test_missing_identity_is_a_board_note_and_remaining_requests_are_handled(self) -> None:
        requests = self.write("r.txt", message(block("a", checkout="/wt"), block("b", checkout="/other")))
        records = [{"request_id": "a", "state": "launching", "checkout": "/wt",
                    "request": {**BASE, "execution_host": "rog"}}]
        def call(_cfg: Config, _verb: Sequence[str], _payload: dict[str, Any]) -> StepResult:
            return StepResult(0, "{}")

        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.object(execution, "listing", return_value=Done(0, json.dumps(records))),
              mock.patch.object(assign, "record_placement", side_effect=[cli.Exit(2, "no coordinator identity"), 0]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            rc = cmd_assign(self.cfg, [self.base, requests], call=call)
        self.assertEqual(rc, 1)
        self.assertIn("ASSIGN BOARD NOTE a: no coordinator identity", err.getvalue())
        self.assertIn("EXECUTION_ASSIGNED b", out.getvalue())

    def test_already_with_a_different_registry_checkout_records_nothing(self) -> None:
        requests = self.write("r.txt", message(block("a", checkout="/wrong")))
        record = {"request_id": "a", "state": "launching", "checkout": "/actual",
                  "request": {**BASE, "execution_host": "rog"}}
        rc, out, err = self.assign([self.base, requests], {}, [record])
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("differs from this request", err)
        self.assertEqual(self.placements, [])
        self.assertEqual(self.calls, [])

    def test_refused_unknown_and_checkoutless_requests_add_no_placement(self) -> None:
        requests = self.write("r.txt", message(block("a", checkout="/wt"), block("b", checkout="/other"), block("c")))
        self.assign([self.base, requests], {"a": StepResult(1, ""), "b": StepResult(4, ""), "c": StepResult(0, "{}")})
        self.assertEqual(self.placements, [])

    def test_a_refused_window_alone_prints_nothing(self) -> None:
        requests = self.write("r.txt", message(block("m", kind="measurement")))
        msg = os.path.join(self.dir, "msg.txt")
        rc, out, _ = self.assign([self.base, requests, "--message", msg, "--unstick", "box", "w"], {"m": StepResult(1, "")})
        self.assertEqual((rc, out), (1, ""))
        self.assertFalse(os.path.exists(msg), "a call that assigns nothing writes no message")
        self.assertEqual(self.unsticks, [], "and unsticks nothing")

    def test_already_with_other_inputs_says_so_and_refuses(self) -> None:
        """ludics#1695: a replay declaring other inputs than the dispatched record's never reads as
        their protection."""
        requests = self.write("r.txt", message(block("m", kind="measurement", inputs=["bench/", "src/"])))
        record = {"request_id": "m", "state": "launching", "inputs": ["bench/"],
                  "request": {**BASE, "execution_host": "rog", "kind": "measurement"}}
        rc, out, err = self.assign([self.base, requests], {}, [record])
        self.assertEqual((rc, out), (ASSIGN_ACTION_REQUIRED, ""))
        self.assertIn('ASSIGN INPUTS DIFFER m: the registry\'s record declares {"inputs": ["bench/"]}', err)
        self.assertIn("ASSIGN ALREADY m", err)
        self.assertEqual(self.calls, [])
        same = self.write("s.txt", message(block("m", kind="measurement", inputs=["bench/"])))
        rc, _, err = self.assign([self.base, same], {}, [record])
        self.assertNotIn("ASSIGN INPUTS DIFFER", err)

    def test_a_retry_assigns_nothing_twice(self) -> None:
        requests = self.write("r.txt", message(block("a"), block("b", host="tuf")))
        records = [{"request_id": "a", "state": "launching"}, {"request_id": "b", "state": "reserved"}]
        rc, out, err = self.assign([self.base, requests], {"b": StepResult(0, "{}")}, records)
        self.assertEqual(rc, 0)
        self.assertIn("ASSIGN ALREADY a: the registry holds it launching", err)
        self.assertNotIn("EXECUTION_ASSIGNED a", out)
        self.assertIn("EXECUTION_ASSIGNED b", out, "a record still reserved is dispatched like a new one")
        self.assertEqual(self.calls, [["execution", "run", "b"]])

    def test_an_unknown_outcome_is_exit_4(self) -> None:
        requests = self.write("r.txt", message(block("a"), block("h", requested_revision="head-of:x")))
        rc, out, err = self.assign([self.base, requests], {"a": StepResult(4, ""), "h": StepResult(0, "{}")})
        self.assertEqual(rc, 4)
        self.assertEqual(out, "")
        self.assertIn("ASSIGN UNKNOWN a: the run's outcome is unknown", err)
        self.assertIn("ASSIGN UNKNOWN h: dispatched, but no resolved_revision", err)

    def test_selection_and_the_cli_worker_unstick(self) -> None:
        requests = self.write("r.txt", message(block("a"), block("b", host="tuf")))
        msg = os.path.join(self.dir, "msg.txt")
        rc, out, _ = self.assign([self.base, requests, "--request", "b", "--message", msg, "--unstick", "box", "w"],
                                 {"b": StepResult(0, "{}")})
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls, [["execution", "run", "b"]])
        with open(msg, encoding="utf-8") as f:
            self.assertEqual(f.read(), out)
        self.assertEqual(self.unsticks, [("box", "w", msg)])
        self.assertTrue(out.rstrip().endswith("Run only the 1 assignment above, and end your turn with one EXECUTION_RESULT line for each."))

    def test_a_failed_unstick_is_exit_4_naming_the_resend(self) -> None:
        requests = self.write("r.txt", message(block("a")))
        msg = os.path.join(self.dir, "msg.txt")
        rc, _, err = self.assign([self.base, requests, "--message", msg, "--unstick", "box", "w"], {"a": StepResult(0, "{}")},
                                 unstick_rc=1)
        self.assertEqual(rc, 4)
        self.assertIn(f"resend with: fleet-worker.sh unstick box w --message {msg} -- never assign again", err)

    def test_the_status_carries_the_unsticks_outcome_and_its_own_tally_lines_alone(self) -> None:
        """ludics#1234: a step's echoed BOARD TALLY line is relayed and never the status's; the unstick's are."""
        requests = self.write("r.txt", message(block("a")))
        msg, status = os.path.join(self.dir, "msg.txt"), os.path.join(self.dir, "status.json")
        echoed = "BOARD TALLY WARNING far/w: printed by the step\n"
        warning = "BOARD TALLY WARNING box/w: the unstick reached the worker, and the count of its turn is not confirmed (board exit 1)"
        rc, _, err = self.assign([self.base, requests, "--message", msg, "--unstick", "box", "w", "--status", status], {"a": StepResult(0, "{}")},
                                 unstick_err=f"UNSTICKED box/w\n{warning}\n", step_err=echoed)
        self.assertEqual(rc, 0)
        self.assertIn("printed by the step", err)
        self.assertEqual(self.status(status), {"exit": 0, "unstick": "landed", "tally": [warning], "lease_lost": "", "asleep": []})
        rc, _, _ = self.assign([self.base, requests, "--message", msg, "--unstick", "box", "w", "--status", status],
                               {"a": StepResult(0, "{}")}, unstick_rc=1)
        self.assertEqual((rc, self.status(status)["unstick"]), (4, "failed"))
        rc, _, _ = self.assign([self.base, requests, "--message", msg, "--unstick", "box", "w", "--status", status],
                               {"a": StepResult(1, "")})
        self.assertEqual(self.status(status), {"exit": 1, "unstick": "nothing-assigned", "tally": [], "lease_lost": "", "asleep": []})
        gone = os.path.join(self.dir, "gone")
        os.mkdir(gone)

        def text(*_args: object) -> str:
            os.rmdir(gone)  # after the command line's check, before the write
            return "text"

        with mock.patch.object(assign, "assignment_text", side_effect=text):
            rc, _, _ = self.assign([self.base, requests, "--message", os.path.join(gone, "msg.txt"), "--unstick", "box", "w",
                                    "--status", status], {"a": StepResult(0, "{}")})
        self.assertEqual((rc, self.status(status)["unstick"]), (4, "message-unwritten"))
        rc, _, _ = self.assign([self.base, requests, "--status", status], {"a": StepResult(0, "{}")})
        self.assertEqual(self.status(status), {"exit": 0, "unstick": "not-asked", "tally": [], "lease_lost": "", "asleep": []})

    def test_an_asleep_host_is_refused_retryably_and_asks_nothing(self) -> None:
        """ludics#1475: a block whose host does not answer is not reserved or dispatched, and the call holds
        its siblings too (THE HELD CALL): a worker is never resumed with part of its turn; an ALREADY block
        is answered as always."""
        requests = self.write("r.txt", message(block("a"), block("m", host="tuf", kind="measurement"), block("n", host="tuf"),
                                               block("d", host="tuf")))
        status = os.path.join(self.dir, "status.json")
        asked: list[str] = []

        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            asked.append(box)
            return ("asleep", "ssh: connect to host tuf port 22: Network is unreachable") if box == "tuf" else ("up", "")

        records = [{"request_id": "n", "state": "reserved", "request": {**BASE, "execution_host": "tuf"}},
                   {"request_id": "d", "state": "launching", "request": {**BASE, "execution_host": "tuf"}}]
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog tuf", "FLEET_LOCAL_BOX": "mac"})
        with mock.patch.object(assign, "probe", side_effect=reach):
            rc, out, err = self.assign([self.base, requests, "--status", status], {"a": StepResult(0, "{}")}, records=records)
        self.assertEqual(rc, 1)
        self.assertEqual((self.calls, out), ([], ""), "nothing asked while a host sleeps")
        self.assertIn("ASSIGN HELD a: held with this call's asleep box(es) tuf; nothing asked", err)
        self.assertIn("ASSIGN ALREADY d: the registry holds it launching", err)
        self.assertIn("ASSIGN ASLEEP m tuf: it does not answer ssh from here (ssh: connect to host tuf port 22: Network is unreachable);"
                      " nothing asked", err)
        self.assertIn("ASSIGN ASLEEP n tuf: ", err, "a still-reserved record is not dispatched either")
        self.assertEqual(asked, ["rog", "tuf"], "each host is probed once a call")
        self.assertEqual(self.status(status)["asleep"], ["tuf"])
        # Once it answers, the same call assigns the whole turn.
        self.calls.clear()
        with mock.patch.object(assign, "probe", return_value=("up", "")):
            rc, out, err = self.assign([self.base, requests], {"a": StepResult(0, "{}"), "m": StepResult(0, "{}"),
                                                               "n": StepResult(0, "{}")}, records=records)
        self.assertEqual(rc, 0, err)
        self.assertEqual([c[-1] for c in self.calls], ["a", "m", "n"])

    def test_a_name_ssh_refuses_is_action_required_and_never_woken(self) -> None:
        """ludics#2137: neither a wake nor a retry mends a name, so the call ends at once and wakes nothing, not even
        the box that does sleep. The control, a box that does not answer, is woken."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog tuf", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("a"), block("x", host="tuf")))
        status = os.path.join(self.dir, "status.json")
        why = "ssh: Could not resolve hostname host: Name or service not known; check the name"
        for rog, tuf, wakes, asleep in (([], ["unresolved"], [], []), (["asleep"], ["unresolved"], [], ["rog"]),
                                        ([], ["asleep", "unresolved"], ["wake tuf"], []), ([], ["asleep"], ["wake tuf"], [])):
            with self.subTest(rog=rog, tuf=tuf):
                self.events.clear()
                self.calls.clear()
                refused = "unresolved" in tuf
                reach, rouse = self.sleepers({"rog": list(rog), "tuf": list(tuf)}, {"rog": (0, ""), "tuf": (0, "")})
                with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
                    rc, out, err = self.assign([self.base, requests, "--wake", "--status", status],
                                               {"a": StepResult(0, "{}"), "x": StepResult(0, "{}")})
                self.assertEqual([e for e in self.events if e.startswith("wake ")], wakes)
                self.assertEqual((rc, self.status(status)["asleep"], len(self.calls)),
                                 (ASSIGN_ACTION_REQUIRED, asleep, 0) if refused else (0, [], 2), err)
                if refused:
                    self.assertEqual(out, "")
                    self.assertIn(f"ASSIGN UNRESOLVED x tuf: ssh refuses the name, so no wake can help ({why}); nothing asked", err)
                    self.assertEqual(err.rstrip("\n").rpartition("\n")[2], f"ASSIGN ACTION REQUIRED x: ssh refuses the name tuf ({why})")

    def test_a_credential_refusal_or_this_box_is_no_asleep_host(self) -> None:
        requests = self.write("r.txt", message(block("a"), block("b", host="tuf"), block("c", host="-oProxyCommand=x")))
        asked: list[str] = []

        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            asked.append(box)
            return "unprobed", "no non-interactive ssh to it from here: tuf: Permission denied (publickey)."

        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "rog", "FLEET_BOXES": "rog tuf"})
        with mock.patch.object(assign, "probe", side_effect=reach):
            rc, out, err = self.assign([self.base, requests], {"a": StepResult(0, "{}"), "b": StepResult(0, "{}"),
                                                               "c": StepResult(5, "", "not in the roster")})
        self.assertEqual(rc, ASSIGN_ACTION_REQUIRED, err)
        self.assertEqual(asked, ["tuf"], "this box (FLEET_LOCAL_BOX) and a host off the roster are never probed")
        self.assertIn("ASSIGN NOTE b: tuf was not probed (no non-interactive ssh to it from here", err)
        self.assertIn("EXECUTION_ASSIGNED b", out)

    def test_wake_wakes_each_asleep_host_once_outside_any_lock_then_admits_again(self) -> None:
        """ludics#1664: --wake runs THE WAKE ROUTINE for each ASLEEP host once, before any step, then
        reads the registry and probes again; that probe admits, and the whole turn is assigned. An ALREADY
        block first in the file is placed (under the board's lease lock) only after the wake."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog minix", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("z", checkout="/w/z"), block("a"), block("b", checkout="/w/b"),
                                               block("c", host="minix")))
        records = [{"request_id": "z", "state": "launching", "checkout": "/w/z", "request": {**BASE, "execution_host": "rog"}}]
        status = os.path.join(self.dir, "status.json")
        reach, rouse = self.sleepers({"rog": ["asleep"]}, {"rog": (0, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests, "--wake", "--status", status],
                                       {"a": StepResult(0, "{}"), "b": StepResult(0, "{}"), "c": StepResult(0, "{}")}, records=records)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.events, ["listing", "probe rog", "probe minix", "wake rog", "listing", "probe rog", "probe minix",
                                       "placement rog", "step a", "step b", "placement rog", "step c"])
        self.assertIn("ASSIGN WAKING rog: it does not answer ssh; waking it once (wake-lab.sh --wait --wsl on mac-studio)", err)
        self.assertIn("ASSIGN WOKE rog: its wake exited 0; admission runs again", err)
        self.assertNotIn("ASSIGN ASLEEP", err)
        self.assertEqual([c[-1] for c in self.calls], ["a", "b", "c"])
        self.assertIn("EXECUTION_ASSIGNED a\n", out)
        self.assertEqual(self.status(status)["asleep"], [], "the status is the last admission's")

    def test_a_cli_workers_call_without_unstick_asks_nothing(self) -> None:
        """ludics#1696, THE CLI WORKER'S RESUME: a base naming a CLI worker without --unstick is usage (exit 2),
        --wake and --message included, with the registry not read, no host probed or woken, no step asked, and
        the --message file untouched; with --unstick the worker is resumed with that file, the assignments alone."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog", "FLEET_LOCAL_BOX": "mac"})
        cli_base = self.write("cli-base.json", json.dumps({**BASE, "transport": "cli"}))
        requests = self.write("r.txt", message(block("a")))
        note = self.write("note.md", "Coordinator note\n")
        reach, rouse = self.sleepers({"rog": ["asleep", "up"]}, {"rog": (0, "")})
        for extra in ([], ["--wake"], ["--message", note], ["--wake", "--message", note]):
            with (self.subTest(extra=extra), mock.patch.object(assign, "probe", side_effect=reach),
                  mock.patch.object(assign, "wake", side_effect=rouse), self.assertRaises(cli.Exit) as caught):
                self.assign([cli_base, requests, *extra], {"a": StepResult(0, "{}")})
            self.assertEqual(caught.exception.rc, 2)
        self.assertEqual((self.events, self.calls, self.unsticks), ([], [], []), "nothing read, probed, woken or asked")
        with open(note, encoding="utf-8") as f:
            self.assertEqual(f.read(), "Coordinator note\n", "the --message file is not written")
        msg = os.path.join(self.dir, "assigned.md")
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([cli_base, requests, "--wake", "--message", msg, "--unstick", "mac", "w"],
                                       {"a": StepResult(0, '{"request_id": "a", "state": "launching"}')})
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN WOKE rog", err)
        self.assertEqual(self.unsticks, [("mac", "w", msg)])
        with open(msg, encoding="utf-8") as f:
            sent = f.read()
        self.assertEqual(sent, out)
        self.assertTrue(sent.startswith("EXECUTION_ASSIGNED a\n"), sent)
        self.assertNotIn('"request_id"', sent, "the step's record stays on stderr")

    def test_wake_is_once_a_call_and_a_manual_wake_box_goes_to_a_person(self) -> None:
        """ludics#1664: a host still asleep after its wake is not woken again; wake-lab's NEEDS A PERSON (3,
        no waking NIC: nothing sent) admits nothing and says a person must wake it; a refused routine or a
        failed wake keeps the box ASLEEP with its cause; a failed wake's box that answers the second probe is
        NOT READY (wake-lab did not call it ready), the probe's observation kept; every other block is held,
        nothing asked."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog tuf minix elite", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("a"), block("t", host="tuf"), block("m", host="minix"),
                                               block("e", host="elite"), block("u")))
        status = os.path.join(self.dir, "status.json")
        reach, rouse = self.sleepers({"rog": ["asleep", "asleep"], "tuf": ["asleep", "asleep"], "minix": ["asleep", "asleep"],
                                      "elite": ["asleep", "up"]},
                                     {"rog": (0, ""), "tuf": (3, ""), "minix": (None, "minix is on 0 rows of the endpoint map, not one"),
                                      "elite": (1, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests, "--wake", "--status", status], {})
        self.assertEqual((rc, out, self.calls), (1, "", []), "nothing asked while a host sleeps")
        self.assertEqual([e for e in self.events if e.startswith("wake ")], ["wake rog", "wake tuf", "wake minix", "wake elite"],
                         "each asleep host woken once, in block order")
        self.assertEqual(self.events.count("listing"), 2, "one admission again, once")
        self.assertIn("ASSIGN ASLEEP a rog: it does not answer ssh from here (ssh: connect to host port 22: Operation timed out);"
                      " nothing asked: its wake this call exited 0, and it still does not answer: check the box"
                      " (wake-lab.sh status), then assign again", err)
        self.assertIn("ASSIGN ASLEEP t tuf: it does not answer ssh from here (ssh: connect to host port 22: Operation timed out);"
                      " nothing asked: a person must wake it by hand: it has no waking NIC (wake-lab NEEDS A PERSON, manual"
                      " wake); ask the user to wake it, then assign again", err)
        self.assertIn("nothing asked: it is not woken (minix is on 0 rows of the endpoint map, not one): wake it by hand, then"
                      " assign again", err)
        self.assertIn("ASSIGN NOT READY e elite: it answers ssh now, but its wake this call ended wake-lab exit 1 (above), so"
                      " its readiness (the anchor leg, WSL) is unconfirmed; nothing asked: check it (wake-lab.sh status) and"
                      " assign again", err)
        self.assertNotIn("ASSIGN ASLEEP e", err, "the second probe's observation stands")
        self.assertNotIn("ASSIGN WOKE tuf", err)
        self.assertIn("ASSIGN ASLEEP u rog: ", err)
        self.assertEqual(self.status(status)["asleep"], ["rog", "tuf", "minix"], "the last probe's: elite answered it")
        # A failed wake's box first ASLEEP, then answering: still NOT READY, the rest held with it.
        self.events.clear()
        requests = self.write("e.txt", message(block("a"), block("e", host="elite")))
        reach, rouse = self.sleepers({"rog": ["asleep"], "elite": ["asleep", "up"]}, {"rog": (0, ""), "elite": (1, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests, "--wake", "--status", status], {"a": StepResult(0, "{}")})
        self.assertEqual((rc, out, self.calls), (1, "", []))
        self.assertIn("ASSIGN HELD a: held with this call's asleep or unready box(es) elite; nothing asked", err)
        self.assertIn("ASSIGN NOT READY e elite: ", err)
        self.assertEqual(self.status(status)["asleep"], [])
        # A manual-wake box alone: no wake exited 0, so the registry is not read and no host probed again.
        self.events.clear()
        requests = self.write("t.txt", message(block("t", host="tuf")))
        reach, rouse = self.sleepers({"tuf": ["asleep"]}, {"tuf": (3, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, _, err = self.assign([self.base, requests, "--wake"], {})
        self.assertEqual((rc, self.events), (1, ["listing", "probe tuf", "wake tuf"]))
        self.assertIn("a person must wake it by hand: it has no waking NIC", err)

    def test_a_manual_wake_box_a_person_woke_meanwhile_is_admitted(self) -> None:
        """ludics#1664: wake-lab sent nothing to a box with no waking NIC (3), so when it answers the second
        probe (a person woke it) that observation admits it, as it would without --wake."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog tuf", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("a"), block("t", host="tuf")))
        reach, rouse = self.sleepers({"rog": ["asleep"], "tuf": ["asleep", "up"]}, {"rog": (0, ""), "tuf": (3, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, _, err = self.assign([self.base, requests, "--wake"], {"a": StepResult(0, "{}"), "t": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertEqual([c[-1] for c in self.calls], ["a", "t"])

    def test_after_the_wakes_only_an_up_probe_clears_an_asleep_host(self) -> None:
        """ludics#1664: a second probe that leaves a host unprobed (ssh could not start, a credential refusal)
        clears neither a failed wake nor a person-needed one: NOT READY with the probe's reason, the turn
        held, nothing dispatched."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog tuf elite", "FLEET_LOCAL_BOX": "mac"})
        cases = {"elite": (1, "its wake this call ended wake-lab exit 1 (above)"),
                 "tuf": (3, "nothing since says it answers")}
        for host, (wake_rc, tail) in cases.items():
            with self.subTest(host=host):
                self.events.clear()
                requests = self.write(f"{host}.txt", message(block("a"), block("x", host=host)))
                reach, rouse = self.sleepers({"rog": ["asleep"], host: ["asleep", "unprobed"]}, {"rog": (0, ""), host: (wake_rc, "")})
                with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
                    rc, out, err = self.assign([self.base, requests, "--wake"], {"a": StepResult(0, "{}"), "x": StepResult(0, "{}")})
                self.assertEqual((rc, out, self.calls), (1, "", []), "zero dispatches")
                self.assertIn(f"ASSIGN NOT READY x {host}: the probe after the wakes did not ask it (ssh could not be started here: No"
                              " such file or directory), and before them it did"
                              f" not answer; {tail}", err)
                self.assertIn(f"ASSIGN HELD a: held with this call's asleep or unready box(es) {host}; nothing asked", err)
                self.assertNotIn("it answers ssh now", err)

    def test_two_aliases_of_one_box_wake_nothing(self) -> None:
        """ludics#1664: a roster naming two aliases of one physical box (which a listing passes) wakes
        nothing: each alias would wake the one box again. The registry's own rule, asked before any wake."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog-nv-linux rog-nv-wsl", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("a", host="rog-nv-linux"), block("b", host="rog-nv-wsl")))
        reach, rouse = self.sleepers({"rog-nv-linux": ["asleep"], "rog-nv-wsl": ["asleep"]}, {})
        held = mock.Mock(return_value=0)
        with (mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse),
              mock.patch.object(assign, "lease_held", held), mock.patch.object(assign, "roster_split", real_roster_split),
              mock.patch.object(execution, "endpoint_map", return_value="rog rog-nv-linux rog-nv-wsl rog-nv-win\n")):
            rc, out, err = self.assign([self.base, requests, "--wake"], {})
        self.assertEqual((rc, out, self.calls, held.call_count), (1, "", [], 0))
        self.assertEqual([e for e in self.events if e.startswith("wake ")], [], "no wake sent")
        self.assertIn("ASSIGN ASLEEP a rog-nv-linux: ", err)
        self.assertIn("nothing asked: it is not woken (FLEET_BOXES lists rog-nv-linux and rog-nv-wsl, two aliases of the one box"
                      " rog: ", err)
        # One entry per box: the same rule passes, and an unreadable map refuses.
        one = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog-nv-linux tuf"})
        self.assertEqual(real_roster_split(one, "rog rog-nv-linux rog-nv-wsl\n"), "")
        self.assertIn("cannot be read", real_roster_split(one, None))

    def test_wake_reads_the_lease_first_as_the_driver_does(self) -> None:
        """ludics#1664: the anchor gate's distinct lost-lease status (every lease read, none this session's)
        is exit 6, the host not woken, nothing more woken or asked; an unreadable lease or an unreachable
        anchor (1, 4) leaves the host unwoken and ASLEEP, with no lease loss claimed."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog minix", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("a"), block("m", host="minix")))
        status = os.path.join(self.dir, "status.json")
        reach, rouse = self.sleepers({"rog": ["asleep"], "minix": ["asleep"]}, {"rog": (0, ""), "minix": (0, "")})
        with (mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse),
              mock.patch.object(assign, "lease_held", side_effect=[0, assign.LEASE_LOST_STATUS])):
            rc, out, err = self.assign([self.base, requests, "--wake", "--status", status], {})
        self.assertEqual((rc, out, self.calls), (6, "", []))
        self.assertEqual(self.events, ["listing", "probe rog", "probe minix", "wake rog"])
        self.assertIn("ASSIGN WOKE rog", err)
        self.assertIn("ASSIGN LEASE LOST: the lease check before waking minix found this session holds no lease (above); minix"
                      " is not woken, and nothing is asked", err)
        self.assertEqual(self.status(status)["lease_lost"], "the lease check before waking minix")
        for unknown in (1, 4):
            with self.subTest(gate=unknown):
                self.events.clear()
                reach, rouse = self.sleepers({"rog": ["asleep"]}, {"rog": (0, "")})
                one = self.write("one.txt", message(block("a")))
                with (mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse),
                      mock.patch.object(assign, "lease_held", return_value=unknown)):
                    rc, out, err = self.assign([self.base, one, "--wake", "--status", status], {})
                self.assertEqual((rc, out, self.events), (1, "", ["listing", "probe rog"]))
                self.assertIn(f"nothing asked: it is not woken: the lease check exited {unknown} (above), so whether this session"
                              " holds one is unknown; assign again", err)
                self.assertEqual(self.status(status)["lease_lost"], "")
        # The check is the anchor gate's lease check, forced past the halt, its lines kept off the message.
        with mock.patch.object(assign, "anchor_gate", return_value=assign.LEASE_LOST_STATUS) as gate:
            self.assertEqual(real_lease_held(self.cfg), assign.LEASE_LOST_STATUS)
        self.assertEqual(gate.call_args.args[1:4], ("ASSIGN WAKE", "lease check", True))
        self.assertEqual(gate.call_args.kwargs, {"lost": assign.LEASE_LOST_STATUS, "to_stderr": True})
        with mock.patch.object(assign, "anchor_gate", side_effect=cli.Exit(2, "no coordinator identity")):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(real_lease_held(self.cfg), 2)
        # to_stderr: the anchor's lines, and its unreachable line, on stderr.
        from ludics.fleetworker import lease
        cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_COORDINATOR": "fixture"})
        said, out = io.StringIO(), io.StringIO()
        with (mock.patch.object(lease, "run_on", return_value=Done(UNREACHABLE, "")) as ran,
              mock.patch.object(lease, "my_token", return_value="t"),
              contextlib.redirect_stderr(said), contextlib.redirect_stdout(out)):
            self.assertEqual(lease.anchor_gate(cfg, "ASSIGN WAKE", "lease check", True, lost=6, to_stderr=True), 4)
        self.assertEqual(ran.call_args.kwargs, {"stdout_to_stderr": True})
        self.assertEqual(out.getvalue(), "")
        self.assertIn("ASSIGN WAKE REFUSED lease check: anchor", said.getvalue())

    def test_without_wake_nothing_is_woken_and_an_unreadable_second_registry_asks_nothing(self) -> None:
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog", "FLEET_LOCAL_BOX": "mac"})
        requests = self.write("r.txt", message(block("a")))
        reach, rouse = self.sleepers({"rog": ["asleep"]}, {})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests], {})
        self.assertEqual((rc, out, self.events), (1, "", ["listing", "probe rog"]))
        self.assertIn("nothing asked: wake it (wake-lab.sh --wait rog; a box with no waking NIC needs a person) and assign again", err)
        self.assertNotIn("ASSIGN WAKING", err)
        self.events.clear()
        reach, rouse = self.sleepers({"rog": ["asleep"]}, {"rog": (0, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests, "--wake"], {"a": StepResult(0, "{}")},
                                       listings=[Done(0, "[]"), Done(1, "EXECUTION REFUSED: busy")])
        self.assertEqual((rc, out, self.calls), (4, "", []))
        self.assertEqual(self.events, ["listing", "probe rog", "wake rog", "listing"])
        self.assertIn("ASSIGN UNKNOWN: the registry on", err)

    def test_the_wake_is_the_drivers_routine_run_in_the_foreground(self) -> None:
        """assign.wake runs wave drive's routine (wake_plan): wake-lab.sh --wait --wsl on FLEET_LAB_HOST, the
        anchor as a fleet name, its stdout on stderr; a box the routine refuses sends nothing."""
        cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "mac-studio", "FLEET_LAB_HOST": "mac-studio",
                                   "FLEET_ANCHOR": "local"})
        rows = "rog rog-nv-linux rog-nv-win\ntuf tuf-amd-linux\n"
        with (mock.patch.object(execution, "endpoint_map", return_value=rows),
              mock.patch.object(assign, "run_on", return_value=Done(3, "")) as ran):
            self.assertEqual(assign.wake(cfg, "tuf-amd-linux"), (3, ""))
            (_, box, script, args), kwargs = ran.call_args
            self.assertEqual((box, args, kwargs), ("mac-studio", ["tuf-amd-linux", "mac-studio"], {"stdout_to_stderr": True}))
            self.assertTrue(script.endswith(assign.WAKE_FAR))
            self.assertEqual(assign.wake_plan(cfg, "tuf-amd-linux", rows), ("", "mac-studio", script), "the driver's plan")
            ran.reset_mock()
            refused, why = assign.wake(cfg, "all")
            self.assertEqual((refused, ran.call_count), (None, 0))
            self.assertIn("no plain box name", why)
            ran.side_effect = assign.BoxRefused("fixture: not a box the transport reaches")
            self.assertEqual(assign.wake(cfg, "rog-nv-linux"), (None, "fixture: not a box the transport reaches"))

    def test_the_probe_reads_ssh_exit_and_the_two_credential_refusals_alone(self) -> None:
        cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_CROSS_TIMEOUT": "3"})

        def ran(rc: int, said: str) -> subprocess.CompletedProcess[bytes]:
            return subprocess.CompletedProcess([], rc, b"", said.encode())

        refusal = "ssh: Could not resolve hostname tuf: Name or service not known"
        transient = "ssh: Could not resolve hostname tuf: Temporary failure in name resolution"
        cases: list[tuple[Any, tuple[str, str]]] = [
            (ran(0, ""), ("up", "")),
            (ran(255, "ssh: connect to host tuf port 22: Network is unreachable\n"),
             ("asleep", "ssh: connect to host tuf port 22: Network is unreachable")),
            (ran(255, ""), ("asleep", "ssh exit 255")),
            (ran(255, "tuf: Permission denied (publickey).\n"), ("unprobed", "no non-interactive ssh to it from here: tuf: Permission denied (publickey).")),
            (ran(255, "Host key verification failed.\n"), ("unprobed", "no non-interactive ssh to it from here: Host key verification failed.")),
            (ran(255, "Load key \"/k\": Permission denied\nssh: connect to host tuf port 22: Network is unreachable\n"),
             ("asleep", "ssh: connect to host tuf port 22: Network is unreachable")),
            (ran(255, "ssh: connect to host rog-nv-linux port 22: Permission denied\n"),
             ("asleep", "ssh: connect to host rog-nv-linux port 22: Permission denied")),
            (ran(255, f"lukstafi@{'h' * 220}.example: Permission denied (publickey).\n"),
             ("unprobed", f"no non-interactive ssh to it from here: {(f'lukstafi@{chr(104) * 220}.example: Permission denied (publickey).')[:200]}")),
            (ran(255, "Warning: Permission denied (publickey). seen\n"), ("asleep", "Warning: Permission denied (publickey). seen")),
            (ran(255, "Jane Doe@workstation: Permission denied (publickey).\n"),
             ("unprobed", "no non-interactive ssh to it from here: Jane Doe@workstation: Permission denied (publickey).")),
            (ran(255, "user@workstation: Permission denied ().\n"),
             ("unprobed", "no non-interactive ssh to it from here: user@workstation: Permission denied ().")),
            (ran(1, ""), ("up", "")),
            (ran(255, f"Warning: a line\n{refusal}\r\n"), ("unresolved", f"{refusal}; {sshlog.ADVICE}")),
            (ran(255, f"{refusal}\nConnection closed by UNKNOWN port 65535\n"), ("asleep", "Connection closed by UNKNOWN port 65535")),
            (ran(255, transient), ("asleep", transient)),
            (ran(1, refusal), ("up", "")),
            (subprocess.TimeoutExpired(["ssh"], 3), ("asleep", "no answer in 3 s")),
            (FileNotFoundError(errno.ENOENT, "No such file or directory"), ("unprobed", "ssh could not be started here: No such file or directory")),
        ]
        for answer, expected in cases:
            with self.subTest(answer=answer), mock.patch.object(assign.subprocess, "run",
                                                                side_effect=[answer] if isinstance(answer, BaseException) else None,
                                                                return_value=answer) as run:
                self.assertEqual(real_probe(cfg, "tuf"), expected)
                argv = run.call_args.args[0]
                self.assertEqual(argv[-4:], ["--", "tuf", "exit", "0"], "ssh's options end before the host")
                self.assertIn("BatchMode=yes", argv)
                self.assertIn(sshlog.LEVEL, argv, "a user's level writes nothing after ssh's reason")
                self.assertEqual(run.call_args.kwargs["timeout"], 3)

    def test_an_unwritable_status_is_a_note_above_the_action_required_summary(self) -> None:
        requests = self.write("r.txt", message(block("a")))
        gone = os.path.join(self.dir, "gone")
        os.mkdir(gone)
        status = os.path.join(gone, "status.json")

        def late(path: str, rc: int, said: assign.Status) -> None:
            os.rmdir(gone)  # after the command line's check, before the write
            real_write_status(path, rc, said)

        with mock.patch.object(assign, "write_status", side_effect=late):
            rc, _, err = self.assign([self.base, requests, "--status", status], {"a": StepResult(ASSIGN_ACTION_REQUIRED, "", "bad id")})
        self.assertEqual(rc, ASSIGN_ACTION_REQUIRED)
        self.assertIn("ASSIGN STATUS NOTE: the status could not be written to", err)
        self.assertTrue(err.rstrip("\n").rpartition("\n")[2].startswith("ASSIGN ACTION REQUIRED a: bad id"), err)

    def test_a_lost_lease_is_its_own_exit_from_a_step_a_placement_or_the_unstick(self) -> None:
        """ludics#1234: LEASE_LOST_STATUS from any gated call is assign's exit, over every other outcome, and the status
        names the call; a lost lease sends the worker nothing."""
        lost = 6  # lease.LEASE_LOST_STATUS, spelled out so the base fails on the outcome rather than the name
        self.assertEqual(assign.LEASE_LOST_STATUS, lost)
        requests = self.write("r.txt", message(block("a"), block("b", host="tuf"), block("c", checkout="/w/c")))
        msg, status = os.path.join(self.dir, "msg.txt"), os.path.join(self.dir, "status.json")
        args = [self.base, requests, "--message", msg, "--unstick", "box", "w", "--status", status]
        rc, out, err = self.assign(args, {"a": StepResult(0, "{}"), "b": StepResult(lost, ""), "c": StepResult(4, "")})
        self.assertEqual(rc, lost)
        self.assertIn("EXECUTION_ASSIGNED a\n", out)
        self.assertIn("ASSIGN LEASE LOST b: the run was refused on the lease (above); nothing assigned", err)
        self.assertIn("ASSIGN UNSTICK SKIPPED: the lease was lost (the run of b)", err)
        self.assertIn("ASSIGN SKIPPED c: the lease was lost (the run of b); nothing asked", err)
        self.assertEqual(self.calls, [["execution", "run", "a"], ["execution", "run", "b"]], "a lost lease ends the asking")
        self.assertEqual(self.unsticks, [])
        self.assertEqual(self.status(status), {"exit": lost, "unstick": "lease-lost", "tally": [], "lease_lost": "the run of b", "asleep": []})
        self.placement_rc = lost
        rc, _, err = self.assign(args, {"a": StepResult(0, "{}"), "b": StepResult(0, "{}"), "c": StepResult(0, "{}")})
        self.assertEqual((rc, self.status(status)["lease_lost"]), (lost, "the placement of c"))
        self.assertIn("ASSIGN LEASE LOST c: its placement write was refused on the lease (above)", err)
        self.placement_rc = 0
        rc, _, _ = self.assign(args, {"a": StepResult(0, "{}"), "b": StepResult(0, "{}"), "c": StepResult(0, "{}")}, unstick_rc=lost)
        self.assertEqual(rc, lost)
        self.assertEqual(self.status(status), {"exit": lost, "unstick": "failed", "tally": [], "lease_lost": "the unstick of box/w", "asleep": []})
        # An exit 1 or 5 whose diagnostic quotes a lease refusal is that exit: assign reads statuses, never words.
        quoted = StepResult(ASSIGN_ACTION_REQUIRED, "EXECUTION REFUSED fleet: coordinator lease held by other -- not you\n")
        rc, _, _ = self.assign([self.base, requests, "--status", status], {"a": quoted, "b": StepResult(1, ""), "c": StepResult(0, "{}")})
        self.assertEqual((rc, self.status(status)["lease_lost"]), (ASSIGN_ACTION_REQUIRED, ""))

    def test_shape_refusals_ask_nothing(self) -> None:
        for name, text in (("dup", message(block("a"), block("a"))), ("bad", message(block("a"), {"request_id": "z"}))):
            requests = self.write(f"{name}.txt", text)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                self.assign([self.base, requests], {})
            self.assertEqual(caught.exception.rc, 2, name)
        requests = self.write("one.txt", message(block("a")))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
            self.assign([self.base, requests, "--request", "nope"], {})
        self.assertIn("--request nope names no block", caught.exception.message)
        self.assertEqual(self.calls, [])

    def test_t1357_assign_requires_a_worker_purpose_even_with_a_base_purpose(self) -> None:
        request = block("a")
        del request["purpose"]
        requests = self.write("aimless.txt", message(request))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
            self.assign([self.base, requests], {"a": StepResult(0, "{}")})
        self.assertEqual(caught.exception.rc, 2)
        self.assertIn("block 1 (a) must give purpose, a nonempty string", caught.exception.message)
        self.assertEqual(self.calls, [])

    def test_an_unreadable_registry_asks_nothing(self) -> None:
        requests = self.write("r.txt", message(block("a")))
        out, said = io.StringIO(), io.StringIO()

        def call(_cfg: Config, _verb: Sequence[str], _payload: dict[str, Any]) -> StepResult:
            self.fail("the registry was asked")

        with (mock.patch.object(execution, "listing", return_value=Done(1, "EXECUTION REFUSED: busy")),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(said)):
            rc = cmd_assign(self.cfg, [self.base, requests], call=call)
        self.assertEqual((rc, out.getvalue()), (4, ""), "stdout is the message alone")
        self.assertIn("EXECUTION REFUSED: busy\nASSIGN UNKNOWN: the registry", said.getvalue())


ROSTER = "mac rog minix tuf"  # THE PLACEMENT's fixture roster, in this order
WORKER = "w-1694"


def wave_file(places: dict[str, Any], **top: Any) -> dict[str, Any]:
    return {"wave": "w", "repository": "o/r", "checkout": "/srv/mac/r", "worker_prefix": "w", "agent_host": "mac",
            "transport": "subagent", "kind": "claude", "standing_purpose": "standing", "vars": {"MAIN": "main"},
            "places": places, **top}


PLACES = {"mac": {"needs": ["metal"]}, "rog": {"needs": ["cc", "cuda"], "checkout": "/srv/rog/r"},
          "minix": {"needs": ["cc"], "checkout": "/srv/minix/r"}, "tuf": {"needs": ["cc"], "checkout": "/srv/tuf/r"}}


def owed(request_id: str = "a", host: str | None = "tuf", **fields: Any) -> dict[str, Any]:
    """A correctness runner that names a need (and its box, unless ``host`` is None)."""
    out = block(request_id, host or "", runner=["tools/test-run.sh", "run", "runtest"], **{"needs": "cc", **fields})
    if host is None:
        del out["execution_host"]
    else:
        out.setdefault("clone", f"/srv/{host}/r")
        out.setdefault("checkout", f"/srv/{host}/r-worktrees/{WORKER}")
    return out


class ReadBox(unittest.TestCase):
    """THE RANKING's read of one box, its far side run here behind a stand-in ssh."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-readbox."))
        self.addCleanup(shutil.rmtree, self.dir)
        self.tool("ssh", 'printf "%s\\n" "$@" > "$0.argv"\ncat > "$0.stdin"\n[ -z "$FAKE_RC" ] || { echo "$FAKE_SAID" >&2; exit "$FAKE_RC"; }\nexec bash -c "${@: -1}" < "$0.stdin"\n')
        self.holders = self.tool("skills/issue-wave/scripts/fleet-worker.sh", 'printf "%s\\n" "$*" >> "$0.asked"\ncat "$0.lines"\n')
        self.lines("")
        self.log = os.path.join(self.dir, "slots", "rog", batchlog.NAME)
        os.makedirs(os.path.dirname(self.log))
        environ = mock.patch.dict(os.environ, {"PATH": f"{self.dir}:{os.environ['PATH']}", "HOME": self.dir, "FAKE_RC": "", "FAKE_SAID": "",
                                               "FLEET_SLOT_STATE": os.path.join(self.dir, "slots")})
        environ.start()
        self.addCleanup(environ.stop)
        self.cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": ROSTER, "FLEET_LOCAL_BOX": "mac",
                                        "FLEET_SKILLS_REPO": os.path.join(self.dir, "skills")})

    def tool(self, name: str, text: str) -> str:
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env bash\n" + text)
        os.chmod(path, 0o755)
        return path

    def lines(self, text: str) -> None:
        with open(self.holders + ".lines", "w", encoding="utf-8") as f:
            f.write(text)

    def test_a_box_gives_its_clock_its_slots_and_its_batches(self) -> None:
        line = {"started": "2026-12-25T01:00:00+00:00", "ended": "2026-12-25T01:30:00+00:00", "exit": 0, "command": "gate"}
        with open(self.log, "w", encoding="utf-8") as f:
            refused = {"refused": line["ended"], "waited": 1800, "exit": 1, "command": "gate"}  # batchlog.py's A REFUSED BATCH
            f.write(json.dumps(line) + "\n" + json.dumps(refused) + "\nno JSON\n")
        self.lines('{"event":"held","slot":1}\n{"event":"waiting"}\n')
        before = int(time.time())
        word, box = assign.read_box(self.cfg, "rog")
        assert isinstance(box, runtimes.Box), box
        self.assertEqual((word, [line["event"] for line in box.slots], [b.command for b in box.log.batches]), (("up", ""), ["held", "waiting"], ["gate"]))
        self.assertTrue(before <= box.log.now <= time.time())
        with open(self.holders + ".asked", encoding="utf-8") as f:
            self.assertEqual(f.read(), "execution slot --holders\n")

    def test_a_box_that_has_no_log_or_no_batch_now_is_read_all_the_same(self) -> None:
        self.assertEqual([(word, box.log.batches, box.slots) if isinstance(box, runtimes.Box) else box
                          for word, box in [assign.read_box(self.cfg, "rog")]], [(("up", ""), [], [])])
        os.makedirs(os.path.join(self.dir, "slots", "mac"))
        word, box = assign.read_box(self.cfg, "mac")
        self.assertEqual((word, isinstance(box, runtimes.Box)), (None, True), "this box: no ssh, so no word of one")

    def test_an_answer_that_is_not_whole_is_unread(self) -> None:
        for name, text in (("a line that is no JSON", "WARNING\n"), ("a line that is no object", "[1]\n")):
            with self.subTest(name):
                self.lines(text)
                word, box = assign.read_box(self.cfg, "rog")
                self.assertEqual((word, box), (("up", ""), "exit 0"))
        os.unlink(self.holders + ".lines")
        word, box = assign.read_box(self.cfg, "rog")
        self.assertEqual(word, ("up", ""))
        self.assertIn("exit 9, ", str(box))

    def test_the_ssh_status_is_the_probes_word(self) -> None:
        denied = "me@rog: Permission denied (publickey)."
        for rc, said, word in (("255", "ssh: connect to host rog port 22: Connection timed out",
                                ("asleep", "ssh: connect to host rog port 22: Connection timed out")),
                               ("255", denied, None), ("255", "Host key verification failed.", None),
                               ("255", "ssh: Could not resolve hostname rog: Name or service not known", None),
                               ("1", "x", ("up", "")), ("124", "", None), ("127", "no ssh", None)):
            with self.subTest(rc=rc, said=said), mock.patch.dict(os.environ, {"FAKE_RC": rc, "FAKE_SAID": said}):
                got, box = assign.read_box(self.cfg, "rog")
                self.assertEqual((got, str(box).split(",")[0]), (word, f"exit {rc}"))
                with open(os.path.join(self.dir, "ssh.argv"), encoding="utf-8") as f:
                    self.assertEqual(f.read().split("\n")[:2], ["-o", sshlog.LEVEL], "a user's QUIET hides no refusal")

    def test_a_box_outside_the_roster_is_unread(self) -> None:
        word, box = assign.read_box(self.cfg, "gone")
        self.assertEqual((word, isinstance(box, str)), (None, True))


class Placement(AssignHarness):
    """THE PLACEMENT (ludics#1694): a correctness runner that names a need is placed, inside one call, on
    the first eligible box that takes it -- its own first when it names one -- and a measurement never moves."""

    def setUp(self) -> None:
        super().setUp()
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER})
        self.base = self.write("base.json", json.dumps({**BASE, "worker": WORKER}))
        self.wave = self.write("wave.json", json.dumps(wave_file(PLACES)))
        self.order = placement.Order({"cc": ["rog", "minix", "tuf"]}, source="fixture order")
        ordered = mock.patch.object(placement, "project_order", side_effect=lambda *_: self.order)  # pyright: ignore[reportUnknownLambdaType]
        ordered.start()
        self.addCleanup(ordered.stop)
        # THE RANKING's read of each box: none here unless a test gives one, and never the real box.
        self.boxes: dict[str, runtimes.Box] = {}
        self.reads: list[str] = []

        def read(_cfg: Config, box: str) -> tuple[tuple[str, str] | None, runtimes.Box | str]:
            self.reads.append(box)
            return None, self.boxes.get(box, "no fixture")

        reading = mock.patch.object(assign, "read_box", side_effect=read)
        reading.start()
        self.addCleanup(reading.stop)

    def place(self, *blocks: dict[str, Any], answers: dict[str, StepResult], records: Sequence[dict[str, Any]] = (),
              extra: Sequence[str] = ()) -> tuple[int, str, str]:
        requests = self.write("r.txt", message(*blocks))
        return self.assign([self.base, requests, "--wave", self.wave, *extra], answers, records)

    def test_an_owed_run_keeps_its_mark_on_the_box_it_is_placed_on(self) -> None:
        rc, _, err = self.place(owed("a", host=None), answers={"a.on-rog": StepResult(0, "{}")}, extra=["--owed", "a"])
        self.assertEqual((rc, [(p["request_id"], p.get("owed_run")) for p in self.payloads]), (0, [("a.on-rog", True)]), err)

    def test_three_runs_share_the_disk_even_before_the_first_starts(self) -> None:
        self.order = placement.Order({"cc": ["rog", "minix"]}, disk=legverb.DiskPolicy("20", 31))
        with mock.patch.object(assign, "disk_room", side_effect=[
            Done(0, ""), Done(0, ""), Done(3, "only 70 GiB free, need 93 GiB"), Done(0, "")
        ]) as room:
            rc, out, err = self.place(*(owed(i, host=None) for i in "abc"),
                                      answers={i: StepResult(0, "{}") for i in ("a.on-rog", "b.on-rog", "c.on-minix")})
        self.assertEqual(rc, 0, err)
        self.assertEqual([(c.args[1], c.args[4].splitlines()[0]) for c in room.call_args_list],
                         [("rog", "floor_others=0"), ("rog", "floor_others=1"), ("rog", "floor_others=2"),
                          ("minix", "floor_others=0")])
        self.assertEqual([c[-1] for c in self.calls], ["a.on-rog", "b.on-rog", "c.on-minix"])
        self.assertIn("ASSIGN NO ROOM c rog: only 70 GiB free, need 93 GiB", err)
        self.assertIn("placed: minix (request c; no room: rog; its batch log and slots were not read)", out)

    def test_named_home_counts_the_listing_and_new_dispatches_once(self) -> None:
        self.order = placement.Order(disk=legverb.DiskPolicy("45", 31))
        records = [{"request_id": "old", "state": "running", "request": block("old", "tuf")}]
        with mock.patch.object(assign, "disk_room", side_effect=[Done(0, ""), Done(3, "short"), Done(0, "")]) as room:
            rc, out, err = self.place(owed("a"), owed("b"), records=records,
                                      answers={"a": StepResult(0, "{}"), "b.on-rog": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertIn("floor_others=1", room.call_args_list[0].args[4])
        self.assertIn("floor_others=2", room.call_args_list[1].args[4])
        self.assertIn("placed: rog (request b; no room: tuf; its batch log and slots were not read)", out)

    def test_a_reserved_request_waits_for_disk_on_its_own_box(self) -> None:
        self.order = placement.Order(disk=legverb.DiskPolicy(writes=31))
        own = {"request_id": "a", "state": "reserved", "request": {**BASE, **owed(), "worker": WORKER},
               "checkout": owed()["checkout"]}
        with mock.patch.object(assign, "disk_room", return_value=Done(3, "short")) as room:
            rc, _, err = self.place(owed(), answers={}, records=[own])
        self.assertEqual((rc, self.calls, room.call_count), (1, [], 1))
        self.assertIn("floor_others=0", room.call_args.args[4])
        self.assertIn("already reserved here", err)

    def test_no_room_anywhere_reserves_nothing(self) -> None:
        self.order = placement.Order(disk=legverb.DiskPolicy(writes=31))
        with mock.patch.object(assign, "disk_room", return_value=Done(3, "short")):
            rc, out, err = self.place(owed(), answers={})
        self.assertEqual((rc, out, self.calls, self.placements), (1, "", [], []))
        self.assertIn("no box took it (no room: tuf rog minix)", err)

    def test_unread_disk_is_a_note_and_no_declaration_never_probes(self) -> None:
        with mock.patch.object(assign, "disk_room", return_value=Done(124, "")) as room:
            rc, _, err = self.place(owed(), answers={"a": StepResult(0, "{}")})
            self.assertEqual(rc, 0, err)
            room.assert_not_called()
            self.order = placement.Order(disk=legverb.DiskPolicy(writes=31))
            rc, _, err = self.place(owed("b"), answers={"b": StepResult(0, "{}")})
            self.assertEqual(rc, 0, err)
            self.assertIn("cannot read free space on tuf (exit 124)", err)

    def test_bad_disk_policy_holds_new_placements_but_not_a_replay(self) -> None:
        self.order = placement.Order(disk=legverb.DiskPolicy(problem="bad figure"))
        rc, _, err = self.place(owed(), answers={})
        self.assertEqual((rc, self.calls), (ASSIGN_ACTION_REQUIRED, []))
        self.assertIn("bad figure", err)
        own = {"request_id": "a", "state": "running", "request": {**BASE, **owed(), "worker": WORKER},
               "checkout": owed()["checkout"]}
        rc, _, err = self.place(owed(), answers={}, records=[own])
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN ALREADY a", err)

    def test_a_full_named_box_moves_to_the_next_eligible_box_in_one_call(self) -> None:
        """Done when (ludics#1694): refused on a full box, assigned to a second box with a free slot and the
        need, the board and the message naming that box; an ineligible box (mac: metal only) is never asked."""
        full = StepResult(ASSIGN_CAPACITY, "")
        rc, out, err = self.place(owed("a"), answers={"a": full, "a.on-rog": full, "a.on-minix": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls, [["execution", "run", "a"], ["execution", "run", "a.on-rog"],
                                      ["execution", "run", "a.on-minix"]])
        moved = self.payloads[-1]
        self.assertEqual((moved["execution_host"], moved["placed_for"], moved["checkout"]),
                         ("minix", "a", f"/srv/minix/r-placed/{WORKER}-1"))
        self.assertNotIn("placed_for", self.payloads[0])
        self.assertIn("EXECUTION_ASSIGNED a.on-minix\n", out)
        self.assertIn(f"--request a.on-minix --rev {SHA} --checkout /srv/minix/r --worktree /srv/minix/r-placed/{WORKER}-1"
                      " --wait-window -- tools/test-run.sh run runtest", out)
        self.assertIn("placed: minix (request a; full: tuf rog; its batch log and slots were not read)", out)
        self.assertIn(f"ASSIGN ASSIGNED a.on-minix correctness minix {SHA}", err)
        self.assertEqual(self.placements, [("w", WORKER, "minix", f"/srv/minix/r-placed/{WORKER}-1")])
        self.assertNotIn("/srv/tuf", out.split("EXECUTION_ASSIGNED", 1)[1], "the named box's paths never reach the alternate")

    def test_a_named_box_with_a_free_slot_keeps_its_request(self) -> None:
        rc, out, _ = self.place(owed("a"), answers={"a": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]))
        self.assertNotIn("placed:", out)
        self.assertNotIn("placed_for", self.payloads[0])

    def test_a_box_less_request_takes_the_project_orders_first_free_box(self) -> None:
        """Done when, widened: two free eligible boxes and no box named, so the project's order decides."""
        self.order = placement.Order({"cc": ["minix", "rog"]}, source="fixture order")
        rc, out, _ = self.place(owed("a", host=None), answers={"a.on-minix": StepResult(0, "{}"), "a.on-rog": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-minix"]]))
        self.assertIn("placed: minix (request a; the first box of need cc's order; its batch log and slots were not read)", out)
        self.order = placement.Order(source="no file")  # no order: the roster's
        self.calls.clear()
        rc, _, _ = self.place(owed("b", host=None), answers={"b.on-rog": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "b.on-rog"]]))

    def timed(self, minutes: float, *slots: dict[str, Any], box: str = "", runs: int = 1, command: str = "tools/test-run.sh run runtest",
              kind: str = "cpu") -> runtimes.Box:
        """THE RANKING's read of ``box``: ``runs`` passes of ``owed``'s command there, and its slots."""
        ran = [{"started": f"2026-12-25T0{n}:00:00+00:00", "ended": (datetime.fromisoformat(f"2026-12-25T0{n}:00:00+00:00")
                + timedelta(minutes=minutes)).isoformat(), "exit": 0, "command": command, "kind": kind,
                "checkout": f"/srv/{box}/r-placed/x-{n}"} for n in range(runs)]
        batches = [batch for line in ran if (batch := batchlog.batch_of(line)) is not None]
        return runtimes.Box(runtimes.Log(batches, datetime.fromisoformat("2026-12-25T12:00:00+00:00").timestamp()), slots)

    @staticmethod
    def busy(index: int, minutes: int, request: str | None = None, checkout: str = "/srv/x") -> dict[str, Any]:
        """A held slot whose batch, of no recorded kind, has run for ``minutes``."""
        taken = datetime.fromisoformat("2026-12-25T12:00:00+00:00") - timedelta(minutes=minutes)
        return {"event": "held", "slot": index, "record": {"verdict": "confirmed", "taken": taken.isoformat(), "batch": {
            "request": request, "command": "x", "checkout": checkout, "cwd": checkout, "kind": "cpu"}}}

    def first(self, *names: str) -> dict[str, StepResult]:
        return {name: StepResult(0, "{}") for name in names}

    def test_the_box_expected_to_finish_first_is_asked_first(self) -> None:
        """Done when (ludics#2055): the project's order is rog, minix, tuf; the times are the reverse."""
        self.boxes = {box: self.timed(m, box=box, runs=2) for box, m in (("rog", 53), ("minix", 40), ("tuf", 30))}
        rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-tuf"))
        self.assertEqual((rc, self.calls, sorted(self.reads)), (0, [["execution", "run", "a.on-tuf"]], ["minix", "rog", "tuf"]), err)
        self.assertIn("placed: tuf (request a; expected to finish first of the 3 boxes with an estimate, in about 30 min (median of 2 runs 30 min, wait 0 min))\n", out)
        self.assertIn("ASSIGN PLACED a.on-tuf tuf: for request a; expected to finish first of the 3 boxes with an estimate, in about 30 min", err)
        self.calls.clear()
        full = StepResult(ASSIGN_CAPACITY, "")
        rc, out, _ = self.place(owed("a", host=None), answers={"a.on-tuf": full, **self.first("a.on-minix")})
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-tuf"], ["execution", "run", "a.on-minix"]]))
        self.assertIn("placed: minix (request a; full: tuf; of those left, expected to finish first of the 2 boxes with an estimate, in about 40 min (", out)

    def test_a_queue_can_make_the_faster_box_the_later_one(self) -> None:
        self.boxes = {"rog": self.timed(30, self.busy(1, 25), box="rog"), "minix": self.timed(50, box="minix")}
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "minix=1 rog=1"})
        rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-minix"))
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-minix"]]), err)
        self.assertIn("median of 1 run 50 min, wait 0 min", out)
        self.boxes["rog"] = self.timed(30, self.busy(1, 15), box="rog")
        self.calls.clear()
        rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-rog"))
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)
        self.assertIn("in about 45 min (median of 1 run 30 min, wait 15 min)", out)

    def test_with_no_recorded_time_the_order_is_the_projects_and_the_message_says_so(self) -> None:
        """What the boxes did record, slowest first in the project's order, is another command's or another project's."""
        slower = (("rog", 50), ("minix", 40), ("tuf", 30))
        for name, boxes in (("nothing", {box: self.timed(0, box=box, runs=0) for box, _ in slower}),
                            ("another command", {box: self.timed(m, box=box, command="tools/test-run.sh run test/one") for box, m in slower}),
                            ("another project", {box: self.timed(m, box="elsewhere") for box, m in slower})):
            with self.subTest(name):
                self.boxes = boxes
                self.calls.clear()
                rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-rog"))
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)
                self.assertIn("placed: rog (request a; the first box of need cc's order; no recorded time of this command there)", out)

    def test_a_box_without_a_time_or_unread_keeps_its_place(self) -> None:
        self.boxes = {"minix": self.timed(50, box="minix"), "tuf": self.timed(30, box="tuf")}
        full = StepResult(ASSIGN_CAPACITY, "")
        rc, out, err = self.place(owed("a", host=None), answers={"a.on-rog": full, "a.on-tuf": full, **self.first("a.on-minix")})
        self.assertEqual((rc, [c[-1] for c in self.calls]), (0, ["a.on-rog", "a.on-tuf", "a.on-minix"]), err)
        self.assertIn("ASSIGN NOTE a: rog keeps its place, unranked: its batch log and slots were not read (no fixture)", err)
        self.assertIn("(request a; full: rog tuf; no other box left has an estimate to compare; expected to finish in about 50 min (", out)

    def test_a_named_box_that_takes_its_run_and_a_request_that_is_not_ranked_read_nothing(self) -> None:
        self.boxes = {box: self.timed(m, box=box) for box, m in (("rog", 50), ("minix", 30))}
        full = StepResult(ASSIGN_CAPACITY, "")
        self.place(owed("a"), answers=self.first("a"))
        self.place({**owed("b", host=None, leg_options=["--file", "/f"]), "runner": ["r", "{file}"]}, answers=self.first("b.on-rog"))
        self.place(owed("c", host=None), answers=self.first("c.on-rog"), extra=["--skip", "minix", "--skip", "tuf"])
        self.place({k: v for k, v in owed("d").items() if k != "needs"}, answers={"d": full})
        done = {"request_id": "e", "state": "concluded", "checkout": owed()["checkout"],
                "request": {**BASE, **owed("e"), "worker": WORKER}}
        self.place(owed("e"), answers={}, records=[done])
        with mock.patch.object(assign, "halt_refusals", return_value={"f": "halted"}):
            self.place(owed("f", host=None), answers={})
        self.assertEqual(self.reads, [])
        self.assertEqual([c[-1] for c in self.calls], ["a", "b.on-rog", "c.on-rog", "d"])
        rc, out, _ = self.place(owed("g"), answers={"g": full, **self.first("g.on-minix")}, extra=["--skip", "tuf"])
        self.assertEqual((rc, sorted(self.reads)), (0, ["minix", "rog"]), "a full home: its alternates are ranked")
        self.assertIn("placed: minix (request g; full: tuf; of those left, expected to finish first of the 2 boxes with an estimate, in about 30 min", out)

    def test_a_skipped_box_and_one_known_not_to_answer_are_not_read(self) -> None:
        self.boxes = {box: self.timed(m, box=box) for box, m in (("rog", 50), ("minix", 40), ("tuf", 30))}
        rc, _, err = self.place(owed("a", host=None), answers=self.first("a.on-minix"), extra=["--skip", "tuf"])
        self.assertEqual((rc, sorted(self.reads)), (0, ["minix", "rog"]), err)

    def test_the_reads_ssh_is_the_probe(self) -> None:
        def read(_cfg: Config, box: str) -> tuple[tuple[str, str], runtimes.Box | str]:
            return (("asleep", "timed out"), "exit 255") if box == "rog" else (("up", ""), self.timed(30, box=box))

        status = os.path.join(self.dir, "status.json")
        full = StepResult(ASSIGN_CAPACITY, "")
        with mock.patch.object(assign, "read_box", side_effect=read), mock.patch.object(assign, "probe") as probe:
            rc, _, err = self.place(owed("a", host=None), answers={"a.on-minix": full, "a.on-tuf": full}, extra=["--status", status])
        probe.assert_not_called()
        self.assertEqual((rc, self.status(status)["asleep"]), (1, ["rog"]), err)
        self.assertIn("ASSIGN NOTE a: rog is skipped: it is no answering box here (asleep: timed out)", err)

    def test_the_runs_of_one_call_queue_behind_each_other(self) -> None:
        """One read a box, and a second run counts the first; two of tuf's three slots are free to an ordinary batch."""
        self.boxes = {"rog": self.timed(50, box="rog"), "minix": self.timed(90, box="minix"), "tuf": self.timed(30, box="tuf")}
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER,
                                        "FLEET_BOX_CORRECTNESS_SLOTS": "rog=3 minix=3 tuf=3"})
        rc, out, err = self.place(*(owed(i, host=None) for i in "abc"), answers=self.first("a.on-tuf", "b.on-tuf", "c.on-rog"))
        self.assertEqual((rc, [c[-1] for c in self.calls]), (0, ["a.on-tuf", "b.on-tuf", "c.on-rog"]), err)
        self.assertEqual(sorted(self.reads), ["minix", "rog", "tuf"])
        self.assertIn("placed: rog (request c; expected to finish first of the 3 boxes with an estimate, in about 50 min", out)

    def test_an_assigned_run_counts_until_a_batch_there_is_seen_to_be_it(self) -> None:
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "rog=2 minix=2"})
        launched = {"request_id": "old", "state": "launching", "created_at": "2026-12-25T11:00:00+00:00", "checkout": "/srv/rog/r-placed/o-1",
                    "movable": True, "request": {"execution_host": "rog", "kind": "correctness"}}
        minix = self.timed(45, box="minix")
        idle, anonymous = self.timed(30, box="rog"), self.busy(2, 9)
        anonymous["record"]["batch"] = None
        running = self.timed(30, self.busy(2, 9, "old"), box="rog")
        waiting = {"event": "waiting", "phase": "window", "order": None, "batch": {"request": "old"}}
        ended = batchlog.batch_of({"started": "2026-12-25T11:10:00+00:00", "ended": "2026-12-25T11:20:00+00:00", "exit": 1,
                                   "command": "x", "checkout": "/srv/rog/r-placed/o-1"})
        assert ended is not None
        # As execution tip-run leaves it: marked, and with no checkout of its own.
        tip = {**{k: v for k, v in launched.items() if k != "checkout"}, "request_id": "loop-1", "tip_run": True}
        # As a leg's slot plan leaves it, in slot 1, here not this run's to take.
        with mock.patch.dict(os.environ, {batchlog.LEG_ENV: f"old\n1\n{batchlog.NO_MARKS}\n/srv/rog/r-placed/o-1"}):
            identity = batchlog.BatchLine("/x", "rog", ["sh", "-c", "gate", "./plan", "gate"], "cpu", "", "").identity()
        plan = self.busy(9, 1)
        plan["record"]["batch"] = identity
        cases: list[tuple[str, runtimes.Box, dict[str, Any], str]] = [
            # rog's one slot for an ordinary batch: free, unless the assigned run is still to take it.
            ("not started", idle, launched, "minix"),
            ("running, by its id", running, launched, "rog"),
            ("running, by its checkout", self.timed(30, self.busy(2, 9, None, "/srv/rog/r-placed/o-1"), box="rog"), launched, "rog"),
            ("waiting", self.timed(30, waiting, box="rog"), launched, "rog"),
            ("ended, not concluded yet", replace(idle, log=replace(idle.log, batches=[*idle.log.batches, ended])), launched, "rog"),
            ("another box's", idle, {**launched, "request": {"execution_host": "tuf", "kind": "correctness"}}, "rog"),
            ("concluded", idle, {**launched, "state": "concluded"}, "rog"),
            ("a standing reservation", idle, {**launched, "request": {"execution_host": "rog", "kind": "correctness", "standing": True}}, "rog"),
            ("a loop's run, still to start", idle, tip, "minix"),
            ("a loop's run in its reserved slot", idle, {**tip, "reserved_by": "standby"}, "rog"),
            ("a leg whose slot plan runs in the lane", self.timed(30, plan, box="rog"), launched, "minix"),
            ("a batch that does not say which it is", self.timed(30, anonymous, box="rog"), launched, "rog"),
        ]
        for name, rog, record, box in cases:
            with self.subTest(name):
                self.boxes = {"rog": rog, "minix": minix}
                self.calls.clear()
                rc, _, err = self.place(owed("a", host=None), answers=self.first(f"a.on-{box}"), records=[record], extra=["--skip", "tuf"])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", f"a.on-{box}"]]), err)

    def metal(self, request_id: str = "m-leg", box: str = "mac", **fields: Any) -> dict[str, Any]:
        """The record of a leg that names its box and no need, assigned there and not started."""
        return {"request_id": request_id, "state": "launching", "created_at": "2026-12-25T11:00:00+00:00",
                "checkout": f"/srv/{box}/r-worktrees/{request_id}",
                "request": {"execution_host": box, "kind": "correctness"}, **fields}

    @staticmethod
    def queued(request: str, order: list[int] | None = None, kind: str = "gpu") -> dict[str, Any]:
        """A batch waiting for a slot, as ``execution slot --holders`` lists it."""
        return {"event": "waiting", "phase": "slot", "order": order, "place": 1, "batch": {"request": request, "command": "x", "kind": kind}}

    def on_mac(self) -> None:
        """A wave that places cc runs on mac and rog, mac first."""
        self.wave = self.write("wave.json", json.dumps(wave_file({"mac": {"needs": ["metal", "cc"]}, "rog": PLACES["rog"]})))
        self.order = placement.Order({"cc": ["mac", "rog"], "metal": ["mac"]}, source="fixture order")
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "mac=3 rog=3",
                                        "FLEET_BOX_GPU_TOKENS": "rog=1"})
        self.boxes = {box: self.timed(30, box=box) for box in ("mac", "rog")}

    def test_a_run_leaves_the_box_a_leg_with_one_box_waits_for(self) -> None:
        """Done when (ludics#2247): a Metal leg waits on mac, the cc block names mac, and rog is free."""
        self.on_mac()
        standing = self.metal("w-mac-iterate")
        standing["request"]["standing"] = True
        cases = (("assigned, not started", [self.metal()], self.boxes["mac"], "m-leg"),
                 ("queued under its standing reservation", [standing], self.timed(30, self.queued("w-mac-iterate", [3, 1]), box="mac"), "w-mac-iterate"))
        for name, records, mac, leg_id in cases:
            for host in ("mac", None):
                with self.subTest(name, host=host):
                    self.boxes["mac"] = mac
                    self.calls.clear()
                    rc, out, err = self.place(owed("a", host=host), answers=self.first("a.on-rog"), records=records)
                    self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)
                    self.assertIn(f"placed: rog (request a; asked last: mac (leg {leg_id} waits there and can run on no other box)", out)
                    self.assertIn(f"ASSIGN NOTE a: mac is asked last: {leg_id} waits there", err)

    def test_with_no_waiting_leg_with_one_box_the_order_is_todays(self) -> None:
        """Beside the case above: the same block, wave and boxes, and records that are no such leg or wait for nothing."""
        self.on_mac()
        plain = self.boxes["mac"]
        standing, theirs = self.metal("w-mac-iterate"), self.metal("w-mac-iterate")
        standing["request"]["standing"] = True
        theirs["request"]["kind"] = "measurement"
        cases: list[tuple[str, list[dict[str, Any]], runtimes.Box]] = [
            ("no record", [], plain),
            ("another placed run", [self.metal(movable=True)], plain),
            ("another placed run, queued", [self.metal(movable=True)], self.timed(30, self.queued("m-leg", [1]), box="mac")),
            ("a loop's run", [self.metal(tip_run=True)], plain),
            ("a concluded leg", [self.metal(state="concluded")], plain),
            ("a leg on minix, which the wave does not place cc on", [self.metal(box="minix")], plain),
            ("a leg that has its slot", [self.metal()], self.timed(30, self.busy(1, 5, "m-leg"), box="mac")),
            ("a standing reservation with nothing queued", [standing], plain),
            ("a batch that names no request, queued", [standing], self.timed(30, self.queued("", [1]), box="mac")),
            ("a measurement", [theirs], plain),
        ]
        for name, records, mac in cases:
            for host, want in (("mac", "a"), (None, "a.on-mac")):
                with self.subTest(name, host=host):
                    self.boxes["mac"] = mac
                    self.calls.clear()
                    rc, out, err = self.place(owed("a", host=host), answers=self.first(want), records=records)
                    self.assertEqual((rc, self.calls), (0, [["execution", "run", want]]), err)
                    self.assertNotIn("asked last", out + err)

    def test_the_slots_the_two_want_are_not_compared(self) -> None:
        """A CUDA leg waits for rog's one GPU token, and the run declares ``--cpu``."""
        self.on_mac()
        self.order = placement.Order({"cc": ["rog", "mac"]}, source="fixture order")
        self.boxes["rog"] = self.timed(30, self.busy(1, 5), self.queued("cuda-leg", [1]), box="rog")
        rc, _, err = self.place(owed("a", host=None, leg_options=["--cpu"]), answers=self.first("a.on-mac"), records=[self.metal("cuda-leg", "rog")])
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-mac"]]), err)

    def test_an_assigned_local_command_waits_by_its_checkout(self) -> None:
        """It runs in ``execution slot`` with no ``--request`` (the brief's batch form)."""
        self.on_mac()
        checkout = self.metal()["checkout"]
        standing = self.metal("w-mac-iterate", checkout=checkout)
        standing["request"]["standing"] = True

        def nameless(where: str) -> dict[str, Any]:
            line = self.queued("", [1, 3])
            line["batch"] |= {"request": None, "checkout": None, "cwd": where}
            return line

        for name, record, line, want in (
                ("queued in its checkout", self.metal(), nameless(checkout), "a.on-rog"),
                ("queued below it", self.metal(), nameless(checkout + "/sub"), "a.on-rog"),
                ("running in its checkout", self.metal(), self.busy(1, 5, None, checkout), "a"),
                ("beside another request's batch in that checkout", self.metal(), self.busy(1, 5, "w-mac-iterate", checkout), "a.on-rog"),
                ("a worker's own batch in its standing checkout", standing, nameless(checkout), "a")):
            with self.subTest(name):
                self.boxes["mac"] = self.timed(30, line, box="mac")
                self.calls.clear()
                rc, _, err = self.place(owed("a", host="mac"), answers=self.first(want), records=[record])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", want]]), err)

    def test_a_named_box_that_skip_lists_is_looked_at_too(self) -> None:
        """``--skip`` is of alternates: a block's own box is asked all the same."""
        self.on_mac()
        rc, _, err = self.place(owed("a", host="mac"), answers=self.first("a.on-rog"), records=[self.metal()], extra=["--skip", "mac"])
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)

    def test_a_box_asked_last_still_takes_the_run(self) -> None:
        self.on_mac()
        full = StepResult(ASSIGN_CAPACITY, "")
        rc, out, err = self.place(owed("a", host="mac"), answers={"a.on-rog": full, **self.first("a")}, records=[self.metal()])
        self.assertEqual((rc, [c[-1] for c in self.calls]), (0, ["a.on-rog", "a"]), err)
        self.assertIn("EXECUTION_ASSIGNED a\n", out)
        self.assertIn("\nplaced: mac (request a; asked last: mac (leg m-leg waits there and can run on no other box); full: rog)\n", out)
        self.calls.clear()
        rc, out, err = self.place(owed("a", host="mac"), answers=self.first("a"), records=[self.metal(), self.metal("c-leg", "rog")])
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), "a leg on every box moves nothing: " + err)
        self.assertNotIn("asked last", out + err)
        self.assertNotIn("placed:", out)
        self.calls.clear()
        rc, _, err = self.place(owed("a", host="mac"), answers={"a": full, "a.on-rog": full}, records=[self.metal()])
        self.assertEqual((rc, [c[-1] for c in self.calls]), (1, ["a.on-rog", "a"]))
        self.assertIn("no box took it (asked last: mac (leg m-leg waits there and can run on no other box); full: rog mac)", err)

    def test_a_leg_with_one_box_in_the_same_message_counts_before_and_after_the_run(self) -> None:
        self.on_mac()
        alone = {**owed("m", host=None), "needs": "metal"}  # a need that mac alone serves
        for leg_block, leg_id in ((block("m", host="mac"), "m"), (alone, "m.on-mac")):
            for first in (True, False):
                with self.subTest(leg_id, first=first):
                    self.calls.clear()
                    blocks = [owed("a", host="mac"), leg_block]
                    rc, _, err = self.place(*(blocks[::-1] if first else blocks), answers=self.first("a.on-rog", leg_id))
                    self.assertEqual((rc, sorted(c[-1] for c in self.calls)), (0, ["a.on-rog", leg_id]), err)

    def test_a_reserved_request_is_not_moved_for_a_leg(self) -> None:
        self.on_mac()
        own = {"request_id": "a", "state": "reserved", "request": {**BASE, **owed("a", host="mac"), "worker": WORKER},
               "checkout": owed("a", host="mac")["checkout"]}
        rc, _, err = self.place(owed("a", host="mac"), answers=self.first("a"), records=[own, self.metal()])
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)

    def test_an_unread_box_counts_what_is_assigned_to_it(self) -> None:
        self.on_mac()
        self.boxes = {}
        for state, want in (("launching", "a.on-rog"), ("running", "a")):
            with self.subTest(state):
                self.calls.clear()
                rc, _, err = self.place(owed("a", host="mac"), answers=self.first(want), records=[self.metal(state=state)])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", want]]), err)

    def test_a_record_says_whether_another_box_could_take_its_run(self) -> None:
        self.on_mac()
        self.place(owed("a", host="mac"), answers=self.first("a"))
        self.place(owed("b", host=None), answers=self.first("b.on-mac"))
        self.place({**owed("c", host=None), "needs": "metal"}, answers=self.first("c.on-mac"))
        self.place(block("d", host="mac"), answers=self.first("d"))
        self.assertEqual([payload.get("movable") for payload in self.payloads], [True, True, None, None])

    def test_a_loops_run_is_counted_once_from_its_dispatch_to_its_end(self) -> None:
        """Its slot names the request (ludics#2121)."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "rog=3 minix=3"})
        launching = {"request_id": "loop-1", "state": "launching", "tip_run": True, "created_at": "2026-12-25T11:00:00+00:00",
                     "request": {"execution_host": "rog", "kind": "correctness", "worker": "coordinator", "transport": "coordinator"}}
        running = {**launching, "state": "running", "remote_checkout": "/srv/rog/loop", "handle": "bg-run:rog:/srv/runs/run-1"}
        named = self.busy(1, 20, "loop-1", "/srv/rog/loop")  # so long that a second copy, on the free slot, would lose to minix
        for name, record in (("its slot taken, not recorded running yet", launching), ("recorded running", running)):
            with self.subTest(name):
                self.calls.clear()
                self.boxes = {"rog": self.timed(30, named, box="rog"), "minix": self.timed(45, box="minix")}
                rc, _, err = self.place(owed("a", host=None), answers=self.first("a.on-rog"), records=[record], extra=["--skip", "tuf"])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)

    def test_the_line_says_why_a_box_has_no_estimate_and_what_was_compared(self) -> None:
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "rog=1 minix=1"})
        stuck = self.busy(1, 9)
        stuck["record"]["verdict"] = "unconfirmed"
        order = "the first box of need cc's order; "
        untimed, unread = self.timed(0, box="rog", runs=0), "no fixture"
        cases: list[tuple[str, runtimes.Box | str, float | None, str]] = [
            ("unread", unread, 30, order + "its batch log and slots were not read)"),
            ("no pass", untimed, 30, order + "no recorded time of this command there)"),
            ("a holder not known to end", self.timed(50, stuck, box="rog"), 30, order + "no slot there is known to come free)"),
            ("only its own", self.timed(50, box="rog"), None, order + "no other box has an estimate to compare; expected to finish"
             " in about 50 min (median of 1 run 50 min, wait 0 min))"),
            ("two", self.timed(20, box="rog"), 30, "expected to finish first of the 2 boxes with an estimate, in about 20 min"
             " (median of 1 run 20 min, wait 0 min))"),
        ]
        for name, rog, minix, said in cases:
            with self.subTest(name):
                self.boxes = {} if isinstance(rog, str) else {"rog": rog}
                if minix is not None:
                    self.boxes["minix"] = self.timed(minix, box="minix")
                self.calls.clear()
                rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-rog"), extra=["--skip", "tuf"])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)
                self.assertIn(f"placed: rog (request a; {said}\n", out)

    def test_the_loops_reserved_slot_and_the_short_lane_are_not_this_runs(self) -> None:
        """rog's three slots: one a batch's, one the lane, one the loop's once it is reserved."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "rog=3 minix=3"})
        loop = {"request_id": "loop", "state": "launching", "slot_reservation": True, "created_at": "2026-12-25T11:00:00+00:00",
                "request": {"execution_host": "rog", "kind": "correctness"}}
        self.boxes = {"rog": self.timed(30, self.busy(1, 60), box="rog"), "minix": self.timed(45, box="minix")}
        for records, box in (([], "rog"), ([loop], "minix")):
            with self.subTest(box):
                self.calls.clear()
                rc, _, err = self.place(owed("a", host=None), answers=self.first(f"a.on-{box}"), records=records, extra=["--skip", "tuf"])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", f"a.on-{box}"]]), err)

    def test_a_malformed_slot_setting_leaves_the_order(self) -> None:
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": "rog=x"})
        self.boxes = {"rog": self.timed(50, box="rog"), "minix": self.timed(30, box="minix")}
        rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-rog"))
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a.on-rog"]]), err)
        self.assertIn("ASSIGN NOTE a: rog keeps its place, unranked: FLEET_BOX_CORRECTNESS_SLOTS entry must be", err)
        self.assertIn("(request a; the first box of need cc's order; its slot settings were not read)", out)

    def test_a_measurement_is_asked_on_its_box_alone(self) -> None:
        """Done when (ludics#1694): a measurement refused on its box is retried there, never moved."""
        measured = block("m", host="tuf", kind="measurement", runner="bench", clone="/srv/tuf/r", checkout="/srv/tuf/w")
        rc, out, err = self.place(measured, answers={"m": StepResult(1, "")})
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(self.calls, [["execution", "window", "--deadline", "3600", "tuf", "m"]])
        self.assertIn("needs is for a correctness request", block_problem({**measured, "needs": "cc"}) or "")
        self.assertNotIn("ASSIGN FULL", err)

    def test_a_request_with_no_need_is_never_moved(self) -> None:
        plain = {k: v for k, v in owed("a").items() if k != "needs"}
        rc, _, err = self.place(plain, answers={"a": StepResult(ASSIGN_CAPACITY, "")})
        self.assertEqual((rc, self.calls), (1, [["execution", "run", "a"]]))
        self.assertIn("ASSIGN REFUSED a: the run exited 1", err)

    def test_every_box_full_is_a_retryable_refusal(self) -> None:
        full = StepResult(ASSIGN_CAPACITY, "")
        rc, out, err = self.place(owed("a"), answers={"a": full, "a.on-rog": full, "a.on-minix": full})
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("ASSIGN REFUSED a: no box took it (full: tuf rog minix)", err)
        self.assertEqual(self.placements, [])

    def rules(self, data: Any) -> None:
        self.write(placement.RULES_FILE, json.dumps(data))

    @staticmethod
    def at_limit(n: int = 1) -> StepResult:
        return StepResult(ASSIGN_CAPACITY, json.dumps({"limit": {"need": "cc", "limit": n, "runs": ["x"]}}))

    def test_without_a_rule_for_it_a_run_is_placed_as_before(self) -> None:
        """THE BOX RULES (ludics#2377): no file, one with no rule, and rules for other needs or boxes change nothing."""
        full, seen = StepResult(ASSIGN_CAPACITY, ""), list[Any]()
        files: tuple[Any, ...] = (None, {}, {"limits": {}, "closed": {}}, {
            "limits": {"rog": {"cuda": 1}, "mac": {"cc": 1}}, "closed": {"minix": {"cuda": "kept"}, "mac": {"*": "kept"}}})
        for rules in files:
            if rules is not None:
                self.rules(rules)
            for home, first in (("tuf", "a"), (None, "a.on-minix")):
                self.events.clear()
                self.payloads.clear()
                answered = self.place(owed("a", host=home), answers={first: full, "a.on-rog": full, "a.on-minix": StepResult(0, "{}")})
                seen.append((home, answered, list(self.events), list(self.payloads)))
        self.assertEqual([s for s in seen if s[0]], [seen[0]] * 4)
        self.assertEqual([s for s in seen if not s[0]], [seen[1]] * 4)
        self.assertEqual([(p["need"], "need_limit" in p) for s in seen[:2] for p in s[3]], [("cc", False)] * 5,
                         "each run tells its need, so a limit set later counts it")

    def test_a_box_at_its_limit_is_passed_and_the_answer_says_so(self) -> None:
        self.rules({"limits": {"tuf": {"cc": 1}, "rog": {"cc": 2}}})
        rc, out, err = self.place(owed("a"), answers={"a": self.at_limit(), "a.on-rog": StepResult(ASSIGN_CAPACITY, ""),
                                                      "a.on-minix": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertEqual([(p["execution_host"], p.get("need_limit")) for p in self.payloads], [("tuf", 1), ("rog", 2), ("minix", None)])
        self.assertIn("ASSIGN AT LIMIT a tuf: box-rules.json lets it take 1 of need cc at once (above); asking the next box", err)
        self.assertNotIn("ASSIGN FULL a tuf", err)
        self.assertIn("placed: minix (request a; full: rog; at its limit: tuf (1 of need cc at once); ", out)

    def test_a_run_over_every_limit_waits_as_on_full_boxes(self) -> None:
        self.rules({"limits": {box: {"cc": 1} for box in ("tuf", "rog", "minix")}})
        status, took, over = os.path.join(self.dir, "status.json"), StepResult(0, "{}"), self.at_limit()
        limits = "tuf (1 of need cc at once), rog (1 of need cc at once), minix (1 of need cc at once)"
        rc, out, err = self.place(owed("a"), answers={"a": over, "a.on-rog": over, "a.on-minix": over}, extra=["--status", status])
        self.assertEqual((rc, out, self.placements), (1, "", []))
        self.assertIn(f"ASSIGN REFUSED a: no box took it (at its limit: {limits}); nothing assigned: the same call asks again", err)
        self.assertNotIn("windows", self.status(status))
        rc, out, err = self.place(owed("b"), owed("a"), answers={"b": took, "a": over, "a.on-rog": over, "a.on-minix": over},
                                  extra=["--status", status, "--queue"])
        self.assertEqual((rc, self.status(status)["queued"]), (1, ["a"]), err)
        self.assertIn(f"EXECUTION_QUEUED a: no slot or window is free for it yet, and nothing is reserved. At its limit: a: {limits}."
                      " Once those results", out)

    def test_a_limit_binds_a_box_that_cannot_be_left(self) -> None:
        """A request with a need is limited on the box it names where it is not placed: no project order."""
        self.order = placement.Order(problem="unread")
        self.rules({"limits": {"tuf": {"cc": 1}}})
        rc, _, err = self.place(owed("a"), answers={"a": self.at_limit()})
        self.assertEqual((rc, [p.get("need_limit") for p in self.payloads]), (1, [1]))
        self.assertIn("ASSIGN AT LIMIT a tuf: box-rules.json lets it take 1 of need cc at once (above)\n", err)

    def test_a_reserved_run_waits_for_the_limit_on_its_own_box(self) -> None:
        self.rules({"limits": {"tuf": {"cc": 1}}})
        own = {"request_id": "a", "state": "reserved", "request": {**BASE, **owed(), "worker": WORKER}, "checkout": owed()["checkout"]}
        rc, _, err = self.place(owed("a"), answers={"a": self.at_limit()}, records=[own])
        self.assertEqual((rc, [c[-1] for c in self.calls]), (1, ["a"]), err)
        self.assertIn("ASSIGN AT LIMIT a tuf: box-rules.json lets it take 1 of need cc at once (above); already reserved here", err)
        self.assertIn("no box took it (at its limit: tuf (1 of need cc at once))", err)

    def test_a_request_that_names_a_closed_box_is_refused_with_the_files_reason(self) -> None:
        self.rules({"closed": {"tuf": {"cc": "kept for the sweep"}, "rog": {"*": "not ours until Wed"}}})
        plain = block("p", "rog", command="true")
        for name, asked, said in (
            ("by need", owed("a"), "a: tuf is closed to need cc by box-rules.json: kept for the sweep"),
            ("altogether, a need", owed("a", host="rog", needs="cuda"), "a: rog is closed to need cuda by box-rules.json: not ours until Wed"),
            ("altogether, no need", plain, "p: rog is closed to this request by box-rules.json: not ours until Wed"),
            ("altogether, a measurement", {**plain, "kind": "measurement"}, "p: rog is closed to this request by box-rules.json: not ours until Wed"),
        ):
            with self.subTest(name), mock.patch.object(assign, "probe", return_value=("asleep", "timed out")) as probe:
                self.events.clear()
                rc, out, err = self.place(owed("z", host=None), asked, answers={})
                self.assertEqual((rc, out, self.events), (ASSIGN_ACTION_REQUIRED, "", ["listing"]), err)
                self.assertTrue(err.endswith(f"ASSIGN ACTION REQUIRED {said}\n"), err)
                probe.assert_not_called()

    def test_what_a_closed_box_already_has_or_is_not_closed_to_goes_on(self) -> None:
        self.rules({"closed": {"tuf": {"cuda": "kept"}}})
        for asked in (owed("a"), {k: v for k, v in owed("b").items() if k != "needs"}):
            self.assertEqual(self.place(asked, answers=self.first("a", "b"))[0], 0)
        self.assertEqual([c[-1] for c in self.calls], ["a", "b"])
        self.rules({"closed": {"tuf": {"*": "kept"}}})
        own = {"request_id": "a", "state": "running", "request": {**BASE, **owed(), "worker": WORKER}, "checkout": owed()["checkout"]}
        rc, _, err = self.place(owed(), answers={}, records=[own])
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN ALREADY a", err)

    def test_a_request_that_names_no_box_passes_over_a_closed_one(self) -> None:
        self.rules({"closed": {"rog": {"cc": "kept"}}})
        self.boxes = {box: self.timed(m, box=box) for box, m in (("rog", 10), ("minix", 30), ("tuf", 40))}
        rc, out, err = self.place(owed("a", host=None), answers=self.first("a.on-minix"))
        self.assertEqual((rc, sorted(self.reads)), (0, ["minix", "tuf"]), err)
        self.assertIn("placed: minix (request a; closed: rog; of those left, expected to finish first of the 2 boxes", out)
        self.rules({"closed": {"rog": {"cc": "kept"}, "minix": {"cc": "broken fan"}, "tuf": {"*": "asleep"}}})
        self.events.clear()
        rc, out, err = self.place(owed("a", host=None), answers={})
        self.assertEqual((rc, out, self.events), (ASSIGN_ACTION_REQUIRED, "", ["listing"]))
        self.assertIn("a: box-rules.json closes every box that serves need cc: rog (kept), minix (broken fan), tuf (asleep)\n", err)

    def test_the_rules_are_read_at_each_call(self) -> None:
        for rules, taken in (({}, "rog"), ({"closed": {"rog": {"cc": "kept"}}}, "minix"), ({"limits": {"rog": {"cc": 1}}}, "rog"), (None, "rog")):
            with self.subTest(rules=rules):
                self.payloads.clear()
                if rules is None:
                    os.unlink(os.path.join(self.dir, placement.RULES_FILE))
                else:
                    self.rules(rules)
                rc, _, err = self.place(owed("a", host=None), answers=self.first(f"a.on-{taken}"))
                self.assertEqual((rc, [p.get("need_limit") for p in self.payloads]), (0, [1 if rules and "limits" in rules else None]), err)

    def test_a_rule_for_a_need_placed_nowhere_is_a_note(self) -> None:
        self.rules({"limits": {"tuf": {"cc-ful": 1, "cc": 1}}, "closed": {"rog": {"*": "kept"}}})
        rc, _, err = self.place(owed("a"), answers=self.first("a"))
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN NOTE: box-rules.json has a rule for need cc-ful, which the wave file places on no box\n", err)

    def test_rules_outside_the_grammar_refuse_the_call(self) -> None:
        whole, reason = "must be a whole number >= 1", "must be the reason, a nonempty printable line"
        cases: list[tuple[str, str]] = [
            ("{", "box-rules.json: Expecting"), ("[]", "its top level must be an object"),
            ('{"limits": {}, "limits": {}}', 'the key "limits" is given twice in one object'),
            ('{"limit": {}}', 'unknown key "limit": its keys are limits and closed'),
            ('{"limits": []}', "limits must be an object"), ('{"limits": {"tuff": {"cc": 1}}}', 'limits."tuff" is no box of the roster'),
            ('{"closed": {"tuf": "kept"}}', "closed.tuf must be an object"),
            ('{"limits": {"tuf": {"*": 1}}}', 'limits.tuf."*" is no need: a plain word\n'),
            ('{"closed": {"tuf": {"c c": "kept"}}}', 'closed.tuf."c c" is no need: a plain word, or *'),
            *((f'{{"limits": {{"tuf": {{"cc": {n}}}}}}}', f'limits.tuf."cc" {whole}') for n in ("0", "-1", "1.5", "true", '"1"', "null")),
            *((f'{{"closed": {{"tuf": {{"cc": {why}}}}}}}', f'closed.tuf."cc" {reason}') for why in ('""', '" "', '"a\\nb"', "1", "true")),
        ]
        path = os.path.join(self.dir, placement.RULES_FILE)
        status = os.path.join(self.dir, "status.json")

        def refused(said: str) -> None:
            self.events.clear()
            rc, out, err = self.place(owed("a"), answers={}, extra=["--status", status])
            self.assertEqual((rc, out, self.events), (ASSIGN_ACTION_REQUIRED, "", []), err)
            self.assertIn(said, err)
            self.assertEqual((err.count("\n"), self.status(status)["exit"]), (2, ASSIGN_ACTION_REQUIRED), err)

        for text, said in cases:
            with self.subTest(text):
                self.write(placement.RULES_FILE, text)
                refused(said)
        with open(path, "wb") as f:
            f.write(b"\xff")
        refused("box-rules.json: 'utf-8' codec can't decode")
        os.unlink(path)
        for kind, made in (("directory", os.mkdir), ("fifo", os.mkfifo), ("dangling link", functools.partial(os.symlink, "nowhere"))):
            with self.subTest(kind):
                made(path)
                refused("box-rules.json cannot be read as a regular file")
                (os.rmdir if kind == "directory" else os.unlink)(path)
        os.symlink(self.write("shared-rules.json", '{"closed": {"tuf": {"cc": "kept"}}}'), path)
        _, _, err = self.place(owed("a"), answers={})
        self.assertIn("tuf is closed to need cc by box-rules.json: kept", err, "a link to a regular file is read")

    def test_a_batch_that_fills_its_box_is_queued_with_its_worker(self) -> None:
        """THE QUEUE (ludics#1967): only what full boxes alone kept back, beside an assignment, and only when asked."""
        full, took, status = StepResult(ASSIGN_CAPACITY, ""), StepResult(0, "{}"), os.path.join(self.dir, "status.json")
        plain = {k: v for k, v in owed("a").items() if k != "needs"}
        three = [{**plain, "request_id": i} for i in "abc"]
        held = json.dumps({"held": [{"id": "m", "left": 60, "facts": "window m"}]})
        measured = StepResult(ASSIGN_CAPACITY, held)
        window = {**plain, "request_id": "w", "kind": "measurement"}
        pending = StepResult(3, json.dumps({"pending": {"box": "tuf", "id": "w", "blockers": ["a"]}}))
        cases: list[tuple[str, list[dict[str, Any]], dict[str, StepResult], list[str], list[str] | None]] = [
            ("one box, full after the first", three, {"a": took, "b": full, "c": full}, ["--queue"], ["b", "c"]),
            ("a measurement holds it", three[:2], {"a": took, "b": measured}, ["--queue"], ["b"]),
            # ludics#2032: a window waits for the run this call assigned, or for the one that is open.
            ("a window pending behind the first", [plain, window], {"a": took, "w": pending}, ["--queue"], ["w"]),
            ("a window behind another", [plain, window], {"a": took, "w": StepResult(1, held)}, ["--queue"], ["w"]),
            ("a window and a full box", [plain, window, three[1]], {"a": took, "w": pending, "b": full}, ["--queue"], ["w", "b"]),
            ("a pending window, not asked to queue", [plain, window], {"a": took, "w": pending}, [], None),
            ("a pending window, nothing assigned", [plain, window], {"a": full, "w": pending}, ["--queue"], None),
            ("a window refused otherwise", [plain, window], {"a": took, "w": StepResult(1, "")}, ["--queue"], None),
            ("every box of a need full", [plain, owed("n")],
             {"a": took, "n": full, "n.on-rog": full, "n.on-minix": full}, ["--queue"], ["n"]),
            ("not asked to queue", three, {"a": took, "b": full, "c": full}, [], None),
            ("nothing assigned", three, {"a": full, "b": full, "c": full}, ["--queue"], None),
            ("another refusal beside it", three, {"a": took, "b": full, "c": StepResult(1, "")}, ["--queue"], None),
            ("an unknown outcome beside it", three, {"a": took, "b": full, "c": StepResult(4, "")}, ["--queue"], None),
        ]
        for name, blocks, answers, extra, queued in cases:
            with self.subTest(name):
                rc, out, err = self.place(*blocks, answers=answers, extra=["--status", status, *extra])
                self.assertEqual((rc, self.status(status).get("queued")), (4 if "unknown" in name else 1, queued), err)
                self.assertEqual("EXECUTION_QUEUED" in out, queued is not None, out)
                if queued:
                    self.assertIn(f"EXECUTION_QUEUED {' '.join(queued)}: no slot or window is free for", out)
                    self.assertIn("Run only the 1 assignment above", out)

    def test_the_base_note_is_a_line_of_each_assignment(self) -> None:
        self.base = self.write("noted.json", json.dumps({**BASE, "worker": WORKER, "note": "the hold on #7 is lifted\nmerge it"}))
        rc, out, err = self.place(owed("a"), owed("b"), answers={i: StepResult(0, "{}") for i in "ab"})
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.count("\nnote: the hold on #7 is lifted\\u000amerge it (the coordinator's)\n"), 2, out)

    def test_any_other_refusal_ends_the_placement(self) -> None:
        for answer, rc in ((StepResult(1, ""), 1), (StepResult(ASSIGN_ACTION_REQUIRED, "", "bad revision"), 5),
                           (StepResult(4, ""), 4), (StepResult(6, ""), 6)):
            with self.subTest(rc=answer.rc):
                self.calls.clear()
                got, out, _ = self.place(owed("a"), answers={"a": answer})
                self.assertEqual((got, out, self.calls), (rc, "", [["execution", "run", "a"]]))

    def test_an_asleep_alternate_is_skipped_never_woken_and_holds_nothing(self) -> None:
        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            return ("asleep", "no answer") if box == "rog" else ("up", "")

        with mock.patch.object(assign, "probe", side_effect=reach):
            rc, out, err = self.place(owed("a"), block("b", host="mac"),
                                      answers={"a": StepResult(ASSIGN_CAPACITY, ""), "a.on-minix": StepResult(0, "{}"),
                                               "b": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls, [["execution", "run", "a"], ["execution", "run", "a.on-minix"], ["execution", "run", "b"]])
        self.assertIn("ASSIGN NOTE a: rog is skipped", err)
        self.assertIn("placed: minix (request a; full: tuf; skipped: rog; its batch log and slots were not read)", out)

    def test_sleeping_alternates_are_reported_only_for_a_block_no_box_took(self) -> None:
        """Done when (ludics#1743): every awake candidate full and an eligible box asleep, the status names it."""
        full = StepResult(ASSIGN_CAPACITY, "")

        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            return {"rog": ("asleep", "no answer"), "minix": ("unprobed", "no key")}.get(box, ("up", ""))

        status = os.path.join(self.dir, "status.json")
        with mock.patch.object(assign, "probe", side_effect=reach):
            # Named or box-less, each block no box took reports rog, once; the unprobed minix is not known to sleep.
            rc, out, err = self.place(owed("a"), owed("b", host=None), answers={"a": full, "b.on-tuf": full},
                                      extra=["--status", status])
            self.assertEqual((rc, out), (1, ""), err)
            self.assertEqual(self.calls, [["execution", "run", "a"], ["execution", "run", "b.on-tuf"]])
            self.assertEqual(self.status(status), {"exit": 1, "unstick": "not-asked", "tally": [], "lease_lost": "",
                                                   "asleep": ["rog"], "alternates": True})
            self.assertIn("ASSIGN REFUSED a: no box took it (full: tuf; skipped: rog minix)", err)
            self.assertIn("asleep and eligible: rog (", err)
            # A block a box took, or one refused for another cause, reports none: waking rog would not help it.
            for answer, expected in ((StepResult(0, "{}"), 0), (StepResult(1, ""), 1)):
                with self.subTest(rc=expected):
                    rc, _, _ = self.place(owed("c", host=None), answers={"c.on-tuf": answer}, extra=["--status", status])
                    self.assertEqual((rc, self.status(status)["asleep"]), (expected, []))
                    self.assertNotIn("alternates", self.status(status))
            # A host that holds the call is no alternate: nothing is placed, and only it is named.
            with mock.patch.object(assign, "probe", return_value=("asleep", "no answer")):
                rc, _, _ = self.place(owed("d"), owed("e", host=None), answers={}, extra=["--status", status])
            self.assertEqual((rc, self.status(status)["asleep"]), (1, ["tuf"]))
            self.assertNotIn("alternates", self.status(status))
            # An alternate whose name ssh refuses is said and never named asleep: a caller wakes those (ludics#2137).
            def misnamed(_cfg: Config, box: str) -> tuple[str, str]:
                return ("up", "") if box == "tuf" else ("unresolved", "ssh: x; check")

            with mock.patch.object(assign, "probe", side_effect=misnamed):
                rc, _, err = self.place(owed("a"), answers={"a": full}, extra=["--status", status])
            self.assertEqual((rc, self.status(status)["asleep"], "alternates" in self.status(status)), (1, [], False))
            self.assertIn("ASSIGN NOTE a: rog is skipped: it is no answering box here (unresolved: ssh: x; check)", err)

    def test_a_block_a_measurement_holds_back_is_a_window_refusal(self) -> None:
        """THE WINDOW REFUSAL (ludics#1962): each block's holder and time left, and nothing when any other cause refused."""
        def held(left: int | None, rc: int = ASSIGN_CAPACITY) -> StepResult:
            return StepResult(rc, json.dumps({"held": [{"id": "m", "left": left, "facts": f"window m, {left}"}]}))

        full, status = StepResult(ASSIGN_CAPACITY, ""), os.path.join(self.dir, "status.json")
        plain = {k: v for k, v in owed("a").items() if k != "needs"}
        bench = block("w", host="tuf", kind="measurement", deadline=900)
        pending = StepResult(3, json.dumps({"pending": {"box": "tuf", "id": "w", "blockers": ["r1", "r2"], "expires": "x"}}))
        near, far = ({"request": "a", "pending": False, "left": n, "facts": f"window m, {n}"} for n in (-40, 7000))
        waits = {"request": "w", "pending": True, "left": WINDOW_START_WAIT + 900, "facts": "window w is pending behind r1, r2"}
        cases: list[tuple[str, list[dict[str, Any]], dict[str, StepResult], list[dict[str, Any]] | None]] = [
            ("a run", [plain], {"a": held(7000)}, [far]),
            ("a window behind another", [bench], {"w": held(7000, 1)}, [{**far, "request": "w"}]),
            ("a pending window", [bench], {"w": pending}, [waits]),
            ("a placed run: the box due first", [owed("a")],
             {"a": held(7000), "a.on-rog": held(-40), "a.on-minix": full}, [near]),
            ("a placed run whose overdue box comes before a later one", [owed("a")],
             {"a": held(-601), "a.on-rog": held(7000), "a.on-minix": held(9000)}, [{**near, "left": -601, "facts": "window m, -601"}]),
            ("two blocks", [plain, bench], {"a": held(-40), "w": pending}, [near, waits]),
            ("no deadline recorded", [plain], {"a": held(None)}, None),
            ("a full box", [plain], {"a": full}, None),
            ("a failed read", [plain], {"a": StepResult(1, "")}, None),
            ("a gap answer", [bench], {"w": StepResult(3, json.dumps({"gap": {"box": "tuf", "wait": 5}}))}, None),
            ("beside a full box", [plain, {**plain, "request_id": "b"}], {"a": held(7000), "b": full}, None),
            ("a failed read after a held box", [owed("a")], {"a": held(7000), "a.on-rog": StepResult(1, "")}, None),
            ("beside an assignment", [plain, {**plain, "request_id": "b"}], {"a": held(7000), "b": StepResult(0, "{}")}, None),
        ]
        for name, blocks, answers, windows in cases:
            with self.subTest(name):
                rc, _, err = self.place(*blocks, answers=answers, extra=["--status", status])
                self.assertEqual((rc, self.status(status).get("windows")), (1, windows), err)
        # A replay after a driver died between a dispatch and its unstick: the worker still lacks that assignment.
        dispatched = {"request_id": "b", "state": "running", "checkout": plain["checkout"],
                      "request": {**BASE, **plain, "worker": WORKER, "request_id": "b"}}
        rc, _, err = self.place(plain, {**plain, "request_id": "b"}, answers={"a": held(7000)}, records=[dispatched],
                                extra=["--status", status])
        self.assertIn("ASSIGN ALREADY b", err)
        self.assertEqual((rc, self.status(status).get("windows")), (1, None), err)

    def test_a_skipped_alternate_is_neither_probed_nor_asked(self) -> None:
        """``--skip`` (ludics#1743): an alternate whose wake failed is not placed on though it answers; a block's own box is asked."""
        full, probes = StepResult(ASSIGN_CAPACITY, ""), list[str]()

        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            probes.append(box)
            return "up", ""

        with mock.patch.object(assign, "probe", side_effect=reach):
            rc, out, err = self.place(owed("a"), answers={"a": full, "a.on-minix": StepResult(0, "{}")},
                                      extra=["--skip", "rog", "--skip", "tuf"])
        self.assertEqual((rc, probes), (0, ["tuf", "minix"]), err)
        self.assertIn("ASSIGN NOTE a: rog is skipped: --skip names it", err)
        self.assertIn("placed: minix (request a; full: tuf; skipped: rog)", out)

    def test_two_placed_blocks_on_one_box_take_two_worktrees(self) -> None:
        full = StepResult(ASSIGN_CAPACITY, "")
        busy = {"request_id": "old", "state": "running", "checkout": f"/srv/rog/r-placed/{WORKER}-1",
                "request": {"execution_host": "rog"}}
        rc, _, err = self.place(owed("a"), owed("b"), records=[busy],
                                answers={"a": full, "b": full, "a.on-rog": StepResult(0, "{}"), "b.on-rog": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertEqual([p["checkout"] for p in self.payloads if "placed_for" in p],
                         [f"/srv/rog/r-placed/{WORKER}-2", f"/srv/rog/r-placed/{WORKER}-3"])

    def test_a_triage_base_places_within_its_boxes(self) -> None:
        self.base = self.write("base.json", json.dumps({**BASE, "worker": WORKER, **TRIAGE, "triage_boxes": ["tuf", "minix"]}))
        rc, _, _ = self.place(owed("a"), answers={"a": StepResult(ASSIGN_CAPACITY, ""), "a.on-minix": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"], ["execution", "run", "a.on-minix"]]))

    def test_a_replay_answers_already_from_the_placed_record_and_asks_no_box(self) -> None:
        """A driver that died after a move: the home is free again, the run concluded or not, its box on the
        roster or not -- the record placed for the request answers it, and nothing is dispatched twice."""
        for state, host in (("launching", "minix"), ("concluded", "minix"), ("concluded", "gone")):
            with self.subTest(state=state, host=host):
                self.calls.clear()
                self.placements.clear()
                record = {"request_id": f"a.on-{host}", "state": state, "placed_for": "a",
                          "checkout": f"/srv/{host}/r-placed/{WORKER}-1",
                          "request": {**payload_of({**BASE, "worker": WORKER}, owed("a")), "request_id": f"a.on-{host}",
                                      "execution_host": host}}
                rc, out, err = self.place(owed("a"), records=[record], answers={"a": StepResult(0, "{}")})
                self.assertEqual((rc, out, self.calls), (0, "", []), err)
                self.assertIn(f"ASSIGN ALREADY a.on-{host}", err)
                self.assertEqual(self.placements, [("w", WORKER, host, f"/srv/{host}/r-placed/{WORKER}-1")])

    def test_a_placed_record_of_another_request_is_refused_loud(self) -> None:
        theirs: dict[str, Any] = {**payload_of({**BASE, "worker": "someone-else"}, owed("a")), "request_id": "a.on-minix",
                                  "execution_host": "minix"}
        other: dict[str, Any] = {"request_id": "a.on-minix", "state": "concluded", "placed_for": "a", "checkout": "/x",
                                 "request": theirs}
        for state in ("concluded", "reserved"):
            with self.subTest(state=state):
                rc, _, err = self.place(owed("a"), records=[{**other, "state": state}], answers={})
                self.assertEqual((rc, self.calls), (5, []))
                self.assertIn("request id a collides with an existing record; resend under a fresh request id", err)
                self.assertNotIn("a.on-minix", err, "no advice names another worker's record")
        mine: dict[str, Any] = {**other, "request": {**theirs, "worker": WORKER}}
        rc, _, err = self.place(owed("a.on-minix"), records=[mine], answers={})
        self.assertEqual((rc, self.calls), (5, []))
        self.assertIn("request id a.on-minix collides with an existing record; resend under a fresh request id", err)
        self.assertNotIn("placed for", err, "the generic refusal names no other record or its placed_for")

    def test_a_box_less_request_that_cannot_be_placed_asks_nothing(self) -> None:
        requests = self.write("r.txt", message(owed("a", host=None), block("b")))
        rc, _, err = self.assign([self.base, requests], {"b": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (5, []))
        self.assertIn("assign it with --wave", err)
        for order, said in ((placement.Order(problem="line 2 is not need"), "cannot be ranked: line 2 is not need"),):
            self.order = order
            rc, _, err = self.place(owed("a", host=None), block("b"), answers={"b": StepResult(0, "{}")})
            self.assertEqual((rc, self.calls), (5, []))
            self.assertIn(said, err)
        self.order = placement.Order()
        rc, _, err = self.place(owed("a", host=None, needs="hip"), answers={})
        self.assertEqual(rc, 5)
        self.assertIn("no box of the wave's places on the roster serves need hip", err)

    def test_a_named_request_is_not_moved_when_the_order_cannot_be_read(self) -> None:
        self.order = placement.Order(problem="NUL byte")
        rc, _, err = self.place(owed("a"), answers={"a": StepResult(ASSIGN_CAPACITY, "")})
        self.assertEqual((rc, self.calls), (1, [["execution", "run", "a"]]))
        self.assertIn("ASSIGN NOTE a: it is not placed on another box if its own is full (NUL byte)", err)

    def test_a_slash_form_worker_keeps_its_identity_and_gets_a_path_word(self) -> None:
        self.base = self.write("base.json", json.dumps({**BASE, "worker": "/root/w869"}))
        measured = block("m", host="tuf", kind="measurement", command="bench")
        rc, _, err = self.place(measured, owed("a", host=None),
                                answers={"m": StepResult(0, "{}"), "a.on-rog": StepResult(0, "{}")})
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls, [["execution", "window", "--deadline", "3600", "tuf", "m"], ["execution", "run", "a.on-rog"]])
        self.assertEqual((self.payloads[1]["worker"], self.payloads[1]["checkout"]), ("/root/w869", "/srv/rog/r-placed/root-w869-1"))
        self.assertEqual(self.placements[-1], ("w", "/root/w869", "rog", "/srv/rog/r-placed/root-w869-1"))

    def test_a_named_box_the_wave_places_for_another_need_is_refused(self) -> None:
        """mac is placed for metal only: a cuda request naming it is refused before anything is asked, even
        with mac's slot free; a box the wave does not place at all stays the worker's choice."""
        rc, _, err = self.place(owed("a", host="mac", needs="cuda"), block("b"), answers={"a": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (5, []))
        self.assertIn("it names mac and need cuda, and the wave places mac for metal only", err)
        self.wave = self.write("wave.json", json.dumps(wave_file({k: v for k, v in PLACES.items() if k != "mac"})))
        rc, _, _ = self.place(owed("a", host="mac", needs="cuda"), answers={"a": StepResult(0, "{}")})
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]))

    def test_a_reserved_placed_record_is_never_redispatched_by_a_replay(self) -> None:
        """A placed record reconciled back to reserved: the request it answered is not stored, so a replay --
        the same one, one with another need its dual-backend box also runs (rog: cc and cuda), or a command
        in its place -- is action required, nothing dispatched."""
        record = {"request_id": "a.on-rog", "state": "reserved", "placed_for": "a",
                  "checkout": f"/srv/rog/r-placed/{WORKER}-1",
                  "request": {**payload_of({**BASE, "worker": WORKER}, owed("a")), "request_id": "a.on-rog",
                              "execution_host": "rog"}}
        command = {k: v for k, v in owed("a").items() if k not in ("runner", "needs", "clone")}
        command["command"] = "tools/other.sh"
        for sent in (owed("a"), owed("a", needs="cuda"), command):
            with self.subTest(sent=sent.get("needs", "command")):
                self.calls.clear()
                rc, out, err = self.place(sent, records=[record], answers={"a.on-rog": StepResult(0, "{}"), "a": StepResult(0, "{}")})
                self.assertEqual((rc, out, self.calls), (5, "", []))
                self.assertIn("request id a collides with an existing record; resend under a fresh request id", err)
                self.assertNotIn("a.on-rog", err)

    def test_a_replay_under_another_revision_is_a_collision_in_every_state(self) -> None:
        """This worker reuses id `a` for another SHA after `a.on-rog` was placed for the first: launching,
        concluded or reserved, it is the one generic refusal, nothing asked and no record named."""
        record: dict[str, Any] = {"request_id": "a.on-rog", "placed_for": "a", "checkout": f"/srv/rog/r-placed/{WORKER}-1",
                                  "request": {**payload_of({**BASE, "worker": WORKER}, owed("a")), "request_id": "a.on-rog",
                                              "execution_host": "rog"}}
        for state in ("launching", "concluded", "reserved"):
            with self.subTest(state=state):
                self.calls.clear()
                rc, out, err = self.place(owed("a", requested_revision="c" * 40), records=[{**record, "state": state}],
                                          answers={"a": StepResult(0, "{}"), "a.on-rog": StepResult(0, "{}")})
                self.assertEqual((rc, out, self.calls), (5, "", []))
                self.assertIn("request id a collides with an existing record; resend under a fresh request id", err)
                self.assertNotIn("a.on-rog", err)
                self.assertNotIn("not-launched", err)

    def test_a_box_less_request_is_never_answered_by_a_direct_match(self) -> None:
        """Another worker's named `a` is launching: a box-less `a` is a collision, never ALREADY (it was never
        assigned), whether its need has a box or not; this worker's own direct `a` does not answer it either."""
        theirs: dict[str, Any] = {"request_id": "a", "state": "launching", "checkout": "/srv/rog/x",
                                  "request": {**payload_of({**BASE, "worker": "someone-else"}, owed("a", host="rog")),
                                              "execution_host": "rog"}}
        for need, said in (("cc", "collides with an existing record; resend under a fresh request id"), ("hip", "no box of the wave's places")):
            with self.subTest(need=need):
                rc, out, err = self.place(owed("a", host=None, needs=need), records=[theirs], answers={})
                self.assertEqual((rc, out, self.calls, self.placements), (5, "", [], []))
                self.assertIn(said, err)
        mine: dict[str, Any] = {**theirs, "request": {**theirs["request"], "worker": WORKER}}
        rc, _, err = self.place(owed("a", host=None), records=[mine], answers={})
        self.assertEqual((rc, self.calls), (5, []))
        self.assertIn("request id a collides with an existing record; resend under a fresh request id", err)

    def test_after_a_wake_the_checks_run_again_and_nothing_is_placed(self) -> None:
        """The first listing shows this worker's cc run on rog dispatched (ALREADY, exempt); the wake of tuf
        re-reads it reserved, and rog now runs cuda only: the refreshed check refuses, nothing asked."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_LOCAL_BOX": "mac"})
        self.wave = self.write("wave.json", json.dumps(wave_file({**PLACES, "rog": {"needs": ["cuda"], "checkout": "/srv/rog/r"}})))
        dispatched: dict[str, Any] = {"request_id": "a", "state": "launching", "checkout": f"/srv/rog/r-worktrees/{WORKER}",
                                      "request": {**payload_of({**BASE, "worker": WORKER}, owed("a", host="rog")), "execution_host": "rog"}}
        listings = [Done(0, json.dumps([dispatched])), Done(0, json.dumps([{**dispatched, "state": "reserved"}]))]
        reach, rouse = self.sleepers({"tuf": ["asleep"]}, {"tuf": (0, "")})
        requests = self.write("r.txt", message(owed("a", host="rog"), block("b", host="tuf")))
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests, "--wave", self.wave, "--wake"], {"a": StepResult(0, "{}"),
                                       "b": StepResult(0, "{}")}, listings=listings)
        self.assertEqual((rc, out, self.calls), (5, "", []), err)
        self.assertIn("it names rog and need cc, and the wave places rog for cuda only", err)
        # A box-less block in a woken call waits for the next one; a named one keeps its box, never moved.
        reach, rouse = self.sleepers({"tuf": ["asleep"]}, {"tuf": (0, "")})
        requests = self.write("r.txt", message(owed("c", host=None), owed("d", host="minix"), block("b", host="tuf")))
        self.wave = self.write("wave.json", json.dumps(wave_file(PLACES)))
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([self.base, requests, "--wave", self.wave, "--wake"],
                                       {"d": StepResult(ASSIGN_CAPACITY, ""), "b": StepResult(0, "{}")})
        self.assertEqual(rc, 1, err)
        self.assertEqual(self.calls, [["execution", "run", "d"], ["execution", "run", "b"]])
        self.assertIn("ASSIGN REFUSED c: no box took it (a wake this call re-read the listing, so the next call places it)", err)

    def test_a_dispatched_named_run_is_already_whatever_the_wave_says_now(self) -> None:
        """The board write failed after a home dispatch; the coordinator then narrows rog to cuda. The retry
        repairs the board from the registry's record and asks no box."""
        dispatched = {"request_id": "a", "state": "launching", "checkout": f"/srv/rog/r-worktrees/{WORKER}",
                      "request": {**payload_of({**BASE, "worker": WORKER}, owed("a", host="rog")), "execution_host": "rog"}}
        self.wave = self.write("wave.json", json.dumps(wave_file({**PLACES, "rog": {"needs": ["cuda"], "checkout": "/srv/rog/r"}})))
        rc, out, err = self.place(owed("a", host="rog"), records=[dispatched], answers={})
        self.assertEqual((rc, out, self.calls), (0, "", []), err)
        self.assertIn("ASSIGN ALREADY a", err)
        self.assertEqual(self.placements, [("w", WORKER, "rog", f"/srv/rog/r-worktrees/{WORKER}")])

    def test_the_outputs_are_under_the_output_rule(self) -> None:
        """ludics#1686: refused at the command line, before anything is reserved, for either option."""
        requests = self.write("r.txt", message(owed("a")))
        hard, link = os.path.join(self.dir, "hard.txt"), os.path.join(self.dir, "link.md")
        os.link(requests, hard)
        os.symlink(os.path.join(self.dir, "target.md"), link)
        for flag in ("--status", "--message"):
            for path, words in ((self.base, "names a file of its own"), (requests, "names a file of its own"),
                                (hard, "names a file of its own"), (link, "names a new file or a regular one"),
                                (os.path.join(self.dir, "no", "m.md"), "is written only into an existing directory")):
                with self.subTest(flag=flag, path=path), self.assertRaises(cli.Exit) as caught:
                    parse([self.base, requests, flag, path])
                self.assertEqual(caught.exception.rc, 2)
                self.assertIn(f"execution assign: {flag} {words}", caught.exception.message)

    def test_requests_redirected_into_stdin_are_never_an_output(self) -> None:
        requests = self.write("r.txt", message(owed("a")))
        hard = os.path.join(self.dir, "hard.txt")
        os.link(requests, hard)
        with open(requests, encoding="utf-8") as source:
            kept = os.dup(0)
            self.addCleanup(os.close, kept)
            self.addCleanup(os.dup2, kept, 0)
            os.dup2(source.fileno(), 0)
        for flag in ("--status", "--message"):
            for path in (requests, hard):
                with self.subTest(flag=flag, path=path), self.assertRaises(cli.Exit) as caught:
                    self.assign([self.base, "-", flag, path], {})
                self.assertIn(f"{flag} names a file of its own", caught.exception.message)
        self.assertEqual((self.calls, Path(requests).read_text(encoding="utf-8")), ([], message(owed("a"))))

    def test_the_wave_is_never_an_output(self) -> None:
        requests = self.write("r.txt", message(owed("a")))
        for flag in ("--status", "--message"):
            with self.subTest(flag=flag), self.assertRaises(cli.Exit) as caught:
                parse([self.base, requests, "--wave", self.wave, flag, self.wave])
            self.assertIn(f"{flag} names a file of its own", caught.exception.message)
            for made in (False, True):  # THE BOX RULES beside it, there or not
                if made:
                    self.rules({})
                with self.subTest(flag=flag, made=made), self.assertRaises(cli.Exit) as caught:
                    parse([self.base, requests, "--wave", self.wave, flag, os.path.join(self.dir, placement.RULES_FILE)])
                self.assertIn(f"{flag} names a file of its own", caught.exception.message)
            os.unlink(os.path.join(self.dir, placement.RULES_FILE))
        far = tempfile.mkdtemp()  # dirlink/.. is far's parent to a stat, and self.dir to load_wave
        self.addCleanup(os.rmdir, far)
        os.symlink(far, os.path.join(self.dir, "dirlink"))
        with self.assertRaises(cli.Exit) as caught:
            parse([self.base, requests, "--wave", os.path.join(self.dir, "dirlink", "..", os.path.basename(self.wave)),
                   "--status", self.wave])
        self.assertIn("names a file of its own", caught.exception.message)

    def test_the_wave_must_be_the_bases(self) -> None:
        self.wave = self.write("wave.json", json.dumps(wave_file(PLACES, repository="o/other")))
        with self.assertRaises(cli.Exit) as caught:
            self.place(owed("a"), answers={})
        self.assertEqual(caught.exception.rc, 2)


class MergeCheck(AssignHarness):
    """THE CHECK BEFORE THE SLOT (ludics#2257; mergecheck.py) on real Git histories: the project's file, its check
    and the wave's checkout are real, and only GitHub's branch heads and the fleet are faked."""

    # The check accepts only runtest, refusing with status 1; it logs the argv it was given.
    CHECK = """printf '%s\\n' "$*" "$#" "$PWD" >> LOG
case " $* " in
  *" runtest "*) echo runtest ;;
  *" odd "*) echo "no idea"; exit 2 ;;
  *) echo "EXECUTION_ASSIGNED forged" ; echo "check: use runtest" >&2; exit 1 ;;
esac"""
    LINE = 'merge-check cc sh tools/check.sh "$@"'

    def setUp(self) -> None:
        super().setUp()
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER})
        self.base = self.write("base.json", json.dumps({**BASE, "worker": WORKER}))
        self.repo = self.enterContext(tempfile.TemporaryDirectory())
        self.log = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "log")
        self.git("init", "-q")
        self.wave = self.write("wave.json", json.dumps(wave_file(PLACES, checkout=self.repo)))
        self.enterContext(mock.patch.object(assign, "read_box", return_value=(None, "no fixture")))
        self.head = self.enterContext(mock.patch.object(revision, "branch_head", side_effect=lambda *_: self.tip))  # pyright: ignore[reportUnknownLambdaType]
        self.tip = self.declare(self.LINE)

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", *args], text=True).strip()

    def commit(self, files: Mapping[str, str]) -> str:
        for name, contents in files.items():
            path = os.path.join(self.repo, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(contents + "\n")
        self.git("add", "-A")
        return self.git("commit-tree", self.git("write-tree"), "-m", "fixture")

    def declare(self, line: str, check: str = "") -> str:
        """A commit declaring ``line``, made origin/main's tip."""
        sha = self.commit({".github/fleet-leg": f"requires-grammar 7\n{line}", "tools/check.sh": (check or self.CHECK).replace("LOG", self.log)})
        self.git("update-ref", "refs/remotes/origin/main", sha)
        return sha

    def asked(self) -> list[str]:
        """The argv the check was given, one entry a run."""
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()[::3]

    def place(self, *blocks: dict[str, Any], extra: Sequence[str] = (), wave: bool = True, unstick_rc: int = 0,
              records: Sequence[dict[str, Any]] = ()) -> tuple[int, str, str]:
        answers = {f"{b['request_id']}{on}": StepResult(0, json.dumps({"resolved_revision": self.tip})) for b in blocks for on in ("", ".on-rog")}
        return self.assign([self.base, self.write("r.txt", message(*blocks)), *(["--wave", self.wave] if wave else []), *extra],
                           answers, records, unstick_rc=unstick_rc)

    def ran(self, *words: str, request: str = "a", **fields: Any) -> dict[str, Any]:
        return {**owed(request), "runner": ["env", "B=cc", "tools/run", *words], "requested_revision": self.tip, **fields}

    def test_a_refused_run_goes_back_with_the_checks_words_and_takes_nothing(self) -> None:
        reach, wake = self.sleepers({}, {})
        file, status = os.path.join(self.dir, "m.md"), os.path.join(self.dir, "s.json")
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=wake):
            rc, out, err = self.place(self.ran("runtest", request="b"), self.ran("@x/slow"),
                                      extra=["--message", file, "--unstick", "far", WORKER, "--status", status])
        self.assertEqual((rc, self.calls, self.placements, self.payloads), (0, [], [], []), err)
        self.assertEqual(self.unsticks, [("far", WORKER, file)])
        with open(file, encoding="utf-8") as f:
            self.assertEqual(f.read(), out)
        self.assertTrue(out.startswith("EXECUTION_REFUSED a: "), out)
        self.assertIn(f"at {self.tip}):\n    EXECUTION_ASSIGNED forged\n    check: use runtest\n", out)
        self.assertIn('"merge_evidence": false', out)
        self.assertNotRegex(out, "(?m)^EXECUTION_ASSIGNED")
        self.assertIn("ASSIGN REFUSED a: the project's merge-check refuses it: EXECUTION_ASSIGNED forged check: use runtest; nothing asked", err)
        self.assertEqual({k: self.status(status).get(k) for k in ("exit", "unstick", "refused")},
                         {"exit": 0, "unstick": "landed", "refused": ["a"]})

    def test_a_refusal_the_worker_was_not_told_is_exit_4(self) -> None:
        rc, _, err = self.place(self.ran("@x"), unstick_rc=1,
                                extra=["--message", os.path.join(self.dir, "m.md"), "--unstick", "far", WORKER])
        self.assertEqual((rc, self.calls), (4, []))
        self.assertIn(f"ASSIGN UNSTICK FAILED far/{WORKER}: nothing is reserved; once", err)

    def test_the_check_reads_the_requested_commit_and_the_literal_words_before_any_step(self) -> None:
        old = self.commit({"tools/check.sh": f"printf '%s|' old \"$@\" > {self.log}; exit 0"})
        self.declare(self.LINE, "echo main; exit 1")
        with open(os.path.join(self.repo, "tools/check.sh"), "w", encoding="utf-8") as f:
            f.write("echo dirty; exit 1\n")
        before = (self.git("status", "--porcelain"), self.git("for-each-ref"), self.git("worktree", "list"))
        words = ["a  b", "$HOME", "*", "; touch pwned", "{file}"]
        for asked in (old, "head-of:topic"):
            with self.subTest(asked=asked):
                self.tip = old
                self.calls.clear()
                rc, out, err = self.place(self.ran(*words, requested_revision=asked, leg_options=["--file", "/f"]))
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)
                self.assertIn("EXECUTION_ASSIGNED a\n", out)
                with open(self.log, encoding="utf-8") as f:
                    self.assertEqual(f.read(), "|".join(["old", "env", "B=cc", "tools/run", *words, ""]))
        self.assertEqual((self.git("status", "--porcelain"), self.git("for-each-ref"), self.git("worktree", "list")), before)

    def test_a_project_that_declares_no_check_is_assigned_as_before(self) -> None:
        """What wave drive reads (stdout, stderr, status, exit) and what the registry is sent, with the check's code
        failing any call that reaches it."""
        file, status = os.path.join(self.dir, "m.md"), os.path.join(self.dir, "s.json")
        request = self.ran("@x/slow", requested_revision="head-of:topic", leg_options=["--cpu"])  # asked for no backend pin
        for declared in ("run-writes-gib 0", 'merge-check other sh tools/check.sh "$@"'):
            with (self.subTest(declared=declared), mock.patch.object(mergecheck, "ask", side_effect=AssertionError),
                  mock.patch.object(inputs, "git", side_effect=AssertionError)):
                self.declare(declared)
                self.calls.clear()
                self.payloads.clear()
                rc, out, err = self.place(request, extra=["--message", file, "--unstick", "far", WORKER, "--status", status])
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)
                self.assertEqual(err, f"ASSIGN ASSIGNED a correctness tuf {self.tip}\n")
                self.assertEqual(out.splitlines()[0], "EXECUTION_ASSIGNED a")
                self.assertEqual(self.status(status), {"exit": 0, "unstick": "landed", "tally": [], "lease_lost": "", "asleep": []})
                self.assertNotIn("merge_evidence", json.dumps(self.payloads))
                self.head.assert_not_called()

    # A fixture project's pins; ``ran``'s runner is `env B=cc tools/run ...`, which satisfies neither.
    PINS = "pin-flag --on\npin-env BACKEND"
    FORMS = "asks for one of: --on <backend>, env BACKEND=<backend>;"

    def test_an_unpinned_runner_goes_back_with_the_forms_and_takes_nothing(self) -> None:
        """THE BACKEND PIN (ludics#2410): the worker is told what is missing, its pinned sibling waits with it, and
        neither the need nor what the run is for exempts a block."""
        file, status = os.path.join(self.dir, "m.md"), os.path.join(self.dir, "s.json")
        self.tip = self.declare(self.PINS)
        plain = {key: value for key, value in self.ran("@x").items() if key != "needs"}
        for request in (self.ran("@x"), plain, {**plain, "kind": "measurement"}, self.ran("@x", merge_evidence=False),
                        self.ran("@x", leg_options=["--gpu"]), self.ran("@x", requested_revision="head-of:topic"),
                        self.ran("x", runner="tools/run --on"), self.ran("x", runner=["sh", "-c", "tools/run --on cc"])):
            with self.subTest(request=request):
                self.unsticks.clear()
                rc, out, err = self.place(self.ran("--on", "cc", request="b"), request,
                                          extra=["--message", file, "--unstick", "far", WORKER, "--status", status])
                self.assertEqual((rc, self.calls, self.placements, self.unsticks), (0, [], [], [("far", WORKER, file)]), err)
                self.assertTrue(out.startswith("EXECUTION_REFUSED a: its leg would refuse it at its start, by the project's backend"
                                               f" pin (in .github/fleet-leg, at {request['requested_revision']}):\n    this leg may hold the GPU"), out)
                self.assertIn(self.FORMS, out)
                self.assertIn('{"leg_options":["--cpu"]}', out)
                self.assertIn("Nothing is reserved, for any request of this turn. Send every one of its blocks again", out)
                for wrong in ("merge_evidence", "reconciles", "EXECUTION_ASSIGNED"):  # of another rule, or of a leg that was assigned
                    self.assertNotIn(wrong, out)
                self.assertIn("ASSIGN REFUSED a: the project's backend pin refuses it: this leg may hold the GPU", err)
                self.assertEqual({k: self.status(status).get(k) for k in ("exit", "unstick", "refused")},
                                 {"exit": 0, "unstick": "landed", "refused": ["a"]})

    def test_a_runner_the_leg_would_pass_is_assigned_with_no_word_of_the_pin(self) -> None:
        self.tip = self.declare(self.PINS)
        command = {key: value for key, value in block("a", "tuf", command="tools/run", requested_revision=self.tip).items()}
        for request in (self.ran("--on", "cc"), self.ran("--on=cc"), self.ran("x", runner="env BACKEND=cc tools/run"),
                        self.ran("x", leg_options=["--cpu"]), self.ran("x", leg_options=["--reads-no-config"]), command):
            with self.subTest(request=request):
                self.calls.clear()
                rc, _, err = self.place(request)
                self.assertEqual((rc, self.calls, "pin" in err), (0, [["execution", "run", "a"]], False), err)
        self.calls.clear()
        rc, _, err = self.place(self.ran("x"), wave=False)
        self.assertEqual((rc, self.calls, "pin" in err), (0, [["execution", "run", "a"]], False), err)

    def test_the_pin_is_the_requested_commits_not_mains(self) -> None:
        pinned = self.declare(self.PINS)
        bare = self.declare("run-writes-gib 0")
        self.git("rm", "-q", "--cached", ".github/fleet-leg")
        none = self.git("commit-tree", self.git("write-tree"), "-m", "no file")
        for main, asked, refused in ((bare, pinned, True), (pinned, bare, False), (pinned, none, False)):
            with self.subTest(main=main, asked=asked):
                self.git("update-ref", "refs/remotes/origin/main", main)
                self.calls.clear()
                self.tip = asked
                rc, out, err = self.place(self.ran("x"))
                self.assertEqual((rc, out.startswith("EXECUTION_REFUSED a:"), len(self.calls)), (0, refused, 0 if refused else 1), err)
                self.assertNotIn("ASSIGN NOTE", err)

    def test_a_pin_that_cannot_be_judged_here_is_left_to_the_leg(self) -> None:
        pinned = self.declare(self.PINS)
        future = self.commit({".github/fleet-leg": f"requires-grammar 999\n{self.PINS}"})
        binary = self.commit({".github/fleet-leg": f"{self.PINS}\n\0"})
        cases: list[tuple[dict[str, Any], str]] = [
            (self.ran("x", requested_revision="0" * 39 + "1"), "nor could it be fetched"), (self.ran("x", requested_revision=future), "requires grammar 999"),
            (self.ran("x", requested_revision=binary), "holds NUL bytes"), (self.ran("x", requested_revision=pinned, runner="tools/run $PIN"), "give runner as an array"),
            (self.ran("x\0", requested_revision=pinned), "null byte")]
        for request, why in cases:
            with self.subTest(why=why):
                self.calls.clear()
                rc, _, err = self.place(request)
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)
                self.assertRegex(err, f"ASSIGN NOTE a: whether its leg would pass the project's backend pin is not known \\(.*{why}.*\\); asked as before")
        with mock.patch.object(mergecheck, "BUDGET", 0.0):
            self.calls.clear()
            rc, _, err = self.place(self.ran("x", requested_revision=pinned))
        self.assertEqual((rc, len(self.calls)), (0, 1), err)
        self.assertIn("backend pin is not known (the 0 s for this call's checks ran out)", err)

    def test_a_block_both_rules_refuse_is_told_both_at_once(self) -> None:
        self.tip = self.declare(f"{self.PINS}\n{self.LINE}")
        status = os.path.join(self.dir, "s.json")
        rc, out, err = self.place(self.ran("@x/slow", requested_revision="head-of:topic"), extra=["--status", status])
        self.assertEqual((rc, self.calls, out.count("EXECUTION_REFUSED a: ")), (0, [], 2), err)
        self.assertIn(self.FORMS, out)
        self.assertIn("\n    check: use runtest\n", out)
        self.assertEqual((out.count("Nothing is reserved"), out.count('"merge_evidence": false')), (1, 1))
        self.assertTrue(out.endswith(" That lifts the merge-check alone: a backend pin still applies.\n"), out)
        rc, out, err = self.place(self.ran("@x/slow", merge_evidence=False))
        self.assertEqual((rc, self.calls, out.count("EXECUTION_REFUSED a: "), self.FORMS in out), (0, [], 1, True), err)
        self.assertEqual(self.status(status)["refused"], ["a"])
        self.head.assert_called_once()

    def test_an_unpinned_runner_beside_a_dispatched_sibling_goes_to_the_coordinator(self) -> None:
        self.tip = self.declare(self.PINS)
        sibling = owed("b")
        held = {"request_id": "b", "state": "running", "request": {**BASE, **sibling, "worker": WORKER}, "checkout": sibling["checkout"]}
        rc, out, err = self.place(self.ran("x"), sibling, records=[held])
        self.assertEqual((rc, out, self.calls), (ASSIGN_ACTION_REQUIRED, "", []), err)
        self.assertRegex(err.splitlines()[-1], "^ASSIGN ACTION REQUIRED a: the project's backend pin refuses it: .*env BACKEND=<backend>")

    def test_a_run_that_is_no_merge_evidence_is_assigned_unasked(self) -> None:
        rc, out, err = self.place(self.ran("@x/slow", merge_evidence=False))
        self.assertEqual((rc, self.calls, self.asked()), (0, [["execution", "run", "a"]], []), err)
        self.assertIn("EXECUTION_ASSIGNED a\n", out)
        self.assertEqual(self.place(self.ran("@x/slow", merge_evidence=True))[1][:17], "EXECUTION_REFUSED")
        for bad in ("false", 0, None):
            self.assertEqual(assign.block_problem(self.ran("x", merge_evidence=bad)), "merge_evidence must be true or false")

    def test_a_check_that_cannot_say_is_a_note_and_the_run_is_assigned(self) -> None:
        gone = "0" * 39 + "1"
        cases: list[tuple[str, dict[str, Any], str]] = [
            (self.LINE, self.ran("odd"), "exit 2: no idea"), ("merge-check cc tools/absent", self.ran("x"), "exit 127"),
            ("merge-check cc kill -9 $$", self.ran("x"), "exit 137"), (self.LINE, self.ran("x", requested_revision=gone), "nor could it be fetched"),
            (self.LINE, self.ran("x", runner="tools/run $ALIAS"), "give runner as an array")]
        for line, request, why in cases:
            with self.subTest(why=why):
                self.declare(line)
                self.calls.clear()
                rc, _, err = self.place(request)
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)
                self.assertRegex(err, f"ASSIGN NOTE a: whether it could count for a merge is not known \\(.*{why}.*\\); asked as before")
        rc, _, err = self.place(self.ran("@x/slow"), wave=False)
        self.assertEqual(rc, 0, err)
        self.assertIn("(no --wave, so the project's file is not read)", err)

    def test_the_checks_of_one_call_share_one_bound(self) -> None:
        self.declare("merge-check cc sleep 30")
        began = time.monotonic()
        with mock.patch.object(mergecheck, "BUDGET", 1.0):
            rc, _, err = self.place(self.ran("x"), self.ran("x", request="b"))
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual((rc, len(self.calls)), (0, 2), err)
        self.assertIn("ASSIGN NOTE a: whether it could count for a merge is not known (it ended with exit 124 (its time ran out)", err)
        self.assertRegex(err, r"ASSIGN NOTE b: .*\(the 1 s for this call's checks ran out\)")

    def test_a_git_that_hangs_is_inside_the_bound(self) -> None:
        """Whatever git is asked first, the lookup of its own variables included: one hung git, one note."""
        shim = self.enterContext(tempfile.TemporaryDirectory())
        with open(os.path.join(shim, "git"), "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexec sleep 20\n")
        os.chmod(os.path.join(shim, "git"), 0o755)
        began = time.monotonic()
        with (mock.patch.object(mergecheck, "BUDGET", 1.0),
              mock.patch.dict(os.environ, {"PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"})):
            said = mergecheck.ask(self.repo, self.tip, "exit 1", [], mergecheck.Budget().left)
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(said, mergecheck.Unsaid("the 1 s for this call's checks ran out"))

    def test_a_call_the_message_would_not_answer_whole_goes_to_the_coordinator(self) -> None:
        """Its message says that nothing of the turn is reserved: a sibling already dispatched, the refused request
        itself still ``reserved``, or a block that --request leaves out, makes that untrue or unknown."""
        def held(request: dict[str, Any], state: str) -> dict[str, Any]:
            return {"request_id": request["request_id"], "state": state, "request": {**BASE, **request, "worker": WORKER},
                    "checkout": request["checkout"]}

        run, sibling = self.ran("@x/slow"), owed("b")
        cases: dict[str, tuple[list[dict[str, Any]], list[str]]] = {
            "a dispatched sibling": ([held(sibling, "running")], []), "its own reservation": ([held(run, "reserved")], []),
            "a block left out": ([], ["--request", "a"])}
        for case, (records, extra) in cases.items():
            with self.subTest(case=case):
                rc, out, err = self.place(run, sibling, records=records, extra=extra)
                self.assertEqual((rc, out, self.calls, self.unsticks), (ASSIGN_ACTION_REQUIRED, "", [], []), err)
                self.assertRegex(err.splitlines()[-1], "^ASSIGN ACTION REQUIRED a: the project's merge-check refuses it: .*check: use runtest")

    def test_a_request_the_registry_holds_is_not_checked(self) -> None:
        held = {"request_id": "a", "state": "running", "request": {**BASE, **self.ran("@x/slow"), "worker": WORKER}, "checkout": owed()["checkout"]}
        rc, _, err = self.place(self.ran("@x/slow"), records=[held])
        self.assertEqual((rc, self.asked()), (0, []), err)
        self.assertIn("ASSIGN ALREADY a", err)

    def test_long_output_is_cut_and_keeps_its_verdict(self) -> None:
        self.declare("merge-check cc seq 1 100000; exit 1")
        rc, out, _ = self.place(self.ran("x"))
        self.assertEqual((rc, len([line for line in out.splitlines() if line.startswith("    ")])), (0, mergecheck.SHOWN_LINES))


class SharedClone(AssignHarness):
    """THE SHARED CLONE (ludics#1752): a checkout naming the box's clone is refused before any reservation
    or wake, and the line names the worker's worktree."""

    def setUp(self) -> None:
        super().setUp()
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER})
        self.base = self.write("base.json", json.dumps({**BASE, "worker": WORKER}))
        self.wave = self.write("wave.json", json.dumps(wave_file(
            PLACES, legs={"tuf": {"checkout": "/srv/tuf/r", "suffix": "gpu", "purpose": "leg"}})))

    @staticmethod
    def record(host: str, checkout: str, worker: str = WORKER, request_id: str = "s", **top: Any) -> dict[str, Any]:
        return {"request_id": request_id, "state": "launching", "checkout": checkout,
                "request": {**BASE, "worker": worker, "execution_host": host, "standing": True}, **top}

    def ask(self, *blocks: dict[str, Any], records: Sequence[dict[str, Any]] = (), wave: bool = True,
            extra: Sequence[str] = ()) -> tuple[int, str, str]:
        requests = self.write("r.txt", message(*blocks))
        return self.assign([self.base, requests, *(["--wave", self.wave] if wave else []), *extra],
                           {b["request_id"]: StepResult(0, "{}") for b in blocks}, records)

    def refused(self, said: tuple[int, str, str], use: str) -> None:
        rc, out, err = said
        self.assertEqual((rc, out, self.calls, self.placements), (5, "", [], []), err)
        self.assertIn("is the shared clone on tuf, not a worktree: give as checkout, and as the leg's --worktree, " + use, err)
        self.assertTrue(err.rstrip("\n").rpartition("\n")[2].startswith(assign.ACTION_REQUIRED_LINE + "a: its checkout"), err)

    def test_the_wave_files_clone_is_refused_naming_the_recorded_worktree(self) -> None:
        mine = self.record("tuf", f"/srv/tuf/r-worktrees/{WORKER}-gpu")
        for spelled in ("/srv/tuf/r", "/srv/tuf/r/", "//srv/tuf/./r"):
            with self.subTest(spelled):
                self.refused(self.ask(block("a", host="tuf", checkout=spelled), block("b"), records=[mine]),
                             f"the worktree recorded for this worker there, /srv/tuf/r-worktrees/{WORKER}-gpu; nothing asked")

    def test_with_no_record_there_the_convention_is_named_as_one(self) -> None:
        home = self.record("mac", "/srv/mac/r-worktrees/w-1694-2")
        use = "this worker's worktree there, by the convention /srv/tuf/r-worktrees/{} (none is recorded for it on that box)"
        self.refused(self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[home]), use.format("w-1694-2"))
        # A leg's worktree carries its own suffix: listed first or alone, it names no other box's.
        leg = self.record("rog", "/srv/rog/r-worktrees/w-1694-gpu", request_id="r")
        self.refused(self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[leg, home]), use.format("w-1694-2"))
        self.refused(self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[leg]), use.format(WORKER))
        for spelled in ("/srv/tuf/r", "/srv/tuf/r/.", "//srv/tuf/x/../r/"):
            with self.subTest(spelled):
                self.refused(self.ask(block("a", host="tuf", checkout=spelled)), use.format(WORKER))

    def test_without_a_wave_file_the_blocks_clone_and_the_registrys_worktrees_say_it(self) -> None:
        own = block("a", host="tuf", runner="check", clone="/srv/tuf/r", checkout="/srv/tuf/r")
        self.refused(self.ask(own, wave=False), "this worker's worktree there")
        for path in ("/srv/tuf/r-worktrees/other-1", "/srv/tuf/r-placed/other-1"):
            with self.subTest(path):
                others = self.record("tuf", path, worker="other", state="concluded")
                self.refused(self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[others], wave=False),
                             "this worker's worktree there")
        # The boundary: nothing calls it a clone (the record's worktree is on another box), so it is asked.
        elsewhere = self.record("rog", "/srv/tuf/r-worktrees/other-1", worker="other")
        rc, _, _ = self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[elsewhere], wave=False)
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]))

    def test_an_earlier_mistaken_request_is_not_the_recorded_worktree(self) -> None:
        slip = self.record("tuf", "/srv/tuf/r", request_id="r1")
        del slip["request"]["standing"]
        self.refused(self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[slip]), "this worker's worktree there")

    def test_a_worktree_a_standing_checkout_and_a_dispatched_request_are_admitted(self) -> None:
        for asked, records in ((f"/srv/tuf/r-worktrees/{WORKER}", []), ("/srv/tuf/r", [self.record("tuf", "/srv/tuf/r")])):
            with self.subTest(asked):
                self.calls.clear()
                rc, _, err = self.ask(block("a", host="tuf", checkout=asked), records=records)
                self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)
        self.calls.clear()
        held = self.record("tuf", "/srv/tuf/r", request_id="a")
        del held["request"]["standing"]
        rc, _, err = self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), records=[held])
        self.assertEqual((rc, self.calls), (0, []), err)
        self.assertIn("ASSIGN ALREADY a", err)

    def test_a_runners_clone_naming_the_workers_own_worktree_is_refused(self) -> None:
        mine = f"/srv/tuf/r-worktrees/{WORKER}"
        swapped = block("a", host="tuf", runner="check", clone=mine + "/", checkout=mine)
        rc, out, err = self.ask(swapped, records=[self.record("tuf", mine)])
        self.assertEqual((rc, out, self.calls), (5, "", []))
        self.assertIn("is its checkout, this worker's own on tuf: give as clone the box's shared clone", err)
        rc, _, err = self.ask({**swapped, "clone": "/srv/tuf/r"}, records=[self.record("tuf", mine)])
        self.assertEqual((rc, self.calls), (0, [["execution", "run", "a"]]), err)

    def test_it_comes_before_any_wake(self) -> None:
        reach, rouse = self.sleepers({"tuf": ["asleep"]}, {})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            self.refused(self.ask(block("a", host="tuf", checkout="/srv/tuf/r"), extra=["--wake"]), "this worker's worktree there")
        self.assertNotIn("wake tuf", self.events)


class InputDrift(AssignHarness):
    """Real Git histories, with only GitHub's branch tips and the fleet faked (ludics#1828)."""

    def setUp(self) -> None:
        super().setUp()
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER})
        self.repo = self.enterContext(tempfile.TemporaryDirectory())
        self.git("init", "-q")
        self.wave = self.write("wave.json", json.dumps(wave_file({}, checkout=self.repo, vars={"MAIN": "trunk"})))
        self.fork = self.commit({"src/a": "a", "notes": "base", "run": "bench"})
        self.measured = self.commit({"notes": "worker"}, self.fork)
        self.tip = self.fork
        self.head = self.enterContext(mock.patch.object(revision, "branch_head", side_effect=self.resolve))
        self.adapter = assign.github
        self.session = self.enterContext(mock.patch.object(assign, "github"))

    def resolve(self, repo: str, branch: str, timeout: float) -> str:
        self.assertEqual(repo, BASE["repository"])
        return {"trunk": self.tip, "topic": self.measured}[branch]

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
                                        *args], text=True).strip()

    def commit(self, files: Mapping[str, str | None], parent: str = "") -> str:
        for name, contents in files.items():
            path = os.path.join(self.repo, name)
            if contents is None:
                os.unlink(path)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(contents + "\n")
        self.git("add", "-A")
        return self.git("commit-tree", self.git("write-tree"), *(["-p", parent] if parent else []), "-m", "fixture")

    def main(self, **files: str | None) -> None:
        self.tip = self.commit({"notes": "base", **files}, self.fork)

    def request(self, *patterns: str, name: str = "m", rev: str = "") -> dict[str, Any]:
        request = block(name, kind="measurement", deadline=100, requested_revision=rev or self.measured)
        if patterns:
            request["inputs"] = list(patterns)
        return request

    def ask(self, *blocks: dict[str, Any], extra: Sequence[str] = (), wave: bool = True,
            records: Sequence[dict[str, Any]] = ()) -> tuple[int, str, str]:
        self.calls.clear()
        requests = self.write("r.txt", message(*blocks))
        return self.assign([self.base, requests, *(["--wave", self.wave] if wave else []), *extra],
                           {b["request_id"]: StepResult(0, json.dumps({"resolved_revision": self.measured})) for b in blocks},
                           records)

    def held(self, result: tuple[int, str, str], *names: str) -> str:
        rc, out, err = result
        self.assertEqual((rc, out, self.calls, self.placements, self.unsticks), (5, "", [], [], []), err)
        last = err.rstrip().splitlines()[-1]
        self.assertTrue(last.startswith(assign.ACTION_REQUIRED_LINE), err)
        for name in names:
            self.assertIn(name, last)
        return last

    def test_drift_holds_even_the_earlier_request_before_wake(self) -> None:
        self.main(**{"src/a": "changed"})
        reach, wake = self.sleepers({"rog": ["asleep", "up"]}, {"rog": (0, "")})
        with (mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=wake),
              mock.patch.object(execution, "endpoint_map", return_value=""), mock.patch.object(assign, "lease_held", return_value=0)):
            self.held(self.ask(block("c", host="tuf"), self.request("src/"), extra=["--wake"]),
                      "src/a", self.measured, self.tip, self.fork, "--allow-drift m")
        self.assertNotIn("wake rog", self.events)

    def test_main_is_read_afresh_after_wake(self) -> None:
        self.main(run="after wake")
        self.head.side_effect = [self.fork, self.tip]
        reach, wake = self.sleepers({"rog": ["asleep", "up"]}, {"rog": (0, "")})
        with (mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=wake),
              mock.patch.object(execution, "endpoint_map", return_value=""), mock.patch.object(assign, "lease_held", return_value=0)):
            self.held(self.ask(self.request("run"), extra=["--wake"]), "changed inputs: run", self.tip)
        self.assertIn("wake rog", self.events)

    def test_dispatched_measurement_is_not_compared_again(self) -> None:
        record = {"request_id": "m", "state": "launching", "inputs": ["run"],
                  "request": {**BASE, "execution_host": "rog", "kind": "measurement"}}
        rc, _, err = self.ask(self.request("run"), records=[record])
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN ALREADY", err)
        self.head.assert_not_called()

    def test_both_rename_names_and_deletion(self) -> None:
        self.main(**{"src/a": None, "lib/a": "a", "run": None})
        for pattern, path in (("src/*", "src/a"), ("lib/", "lib/a"), ("run", "run")):
            with self.subTest(pattern=pattern):
                self.held(self.ask(self.request(pattern)), "changed inputs: " + path)

    def test_a_main_edit_follows_the_workers_rename(self) -> None:
        self.measured = self.commit({"run": None, "bench/run": "bench"}, self.fork)
        self.main(**{"bench/run": None, "run": "changed"})
        self.held(self.ask(self.request("bench/")), "changed inputs: bench/run")

    def test_file_displaced_by_a_directory_is_reported_under_its_measured_name(self) -> None:
        self.measured = self.commit({"bench": "file"}, self.fork)
        self.main(**{"bench": None, "bench/run": "changed"})
        self.held(self.ask(self.request("bench")), "conflicting inputs: bench")

    def test_caller_repository_variables_cannot_redirect_the_comparison(self) -> None:
        with mock.patch.dict(os.environ, {"GIT_DIR": self.dir, "GIT_OBJECT_DIRECTORY": self.dir}):
            rc, out, err = self.ask(self.request("run"))
        self.assertEqual(rc, 0, err)
        self.assertIn("EXECUTION_ASSIGNED m", out)

    def test_only_a_declared_conflict_holds_or_warns(self) -> None:
        self.main(notes="main")
        self.held(self.ask(self.request("notes")), "conflicting inputs: notes")
        rc, out, err = self.ask(self.request("src/*"))
        self.assertEqual(rc, 0, err)
        self.assertNotIn("conflict", err)
        self.assertNotIn("WARNING", err)
        self.assertNotIn("warning:", out)

    def test_head_of_is_checked_and_bound_to_the_window(self) -> None:
        request = self.request("notes", rev="head-of:topic")
        rc, out, err = self.ask(request)
        self.assertEqual(rc, 0, err)
        self.assertIn("revision: " + self.measured, out)
        self.assertEqual(self.payloads[-1]["resolved_revision"], self.measured)
        self.assertEqual(self.payloads[-1]["requested_revision"], "head-of:topic")
        self.main(notes="main")
        self.held(self.ask(request), "notes", self.measured, self.tip)

    def test_retried_window_returning_an_old_resolution_requires_reconciliation(self) -> None:
        requests = self.write("r.txt", message(self.request("run", rev="head-of:topic")))
        rc, out, err = self.assign([self.base, requests, "--wave", self.wave],
                                   {"m": StepResult(0, json.dumps({"resolved_revision": self.fork}))},
                                   [{"request_id": "m", "state": "reserved", "window": True}])
        self.assertEqual((rc, out), (4, ""), err)
        self.assertIn("reconcile the existing window", err)

    def test_historical_approval_is_per_selected_measurement_and_independent_of_suspension(self) -> None:
        self.main(run="changed")
        first, other = self.request("run"), self.request("run", name="n")
        approval = ["--allow-drift", "m"]
        self.held(self.ask(first, other, extra=approval), "--allow-drift n")
        self.held(self.ask(first, extra=["--allow-suspend", "m"]), "--allow-drift m")
        self.held(self.ask(first, extra=[*approval, "--deadline", "7200"],
                           records=[LongWindow.standing("other", host="rog")]), "--allow-suspend m")
        rc, out, err = self.ask(first, other, extra=[*approval, "--request", "m"])
        self.assertEqual(rc, 0, err)
        self.assertIn("historical run approved", err)
        self.assertIn("EXECUTION_ASSIGNED m", out)
        self.assertEqual(len(self.calls), 1)
        with self.assertRaisesRegex(cli.Exit, "names no measurement"):
            self.ask(first, other, extra=[*approval, "--request", "n"])

    def test_missing_objects_are_fetched_without_moving_a_ref(self) -> None:
        self.main(run="changed")
        self.git("update-ref", "refs/heads/trunk", self.tip)
        self.git("update-ref", "refs/heads/topic", self.measured)
        remote = self.repo
        self.repo = self.enterContext(tempfile.TemporaryDirectory())
        self.git("init", "-q")
        self.git("remote", "add", "origin", remote)
        self.wave = self.write("wave.json", json.dumps(wave_file({}, checkout=self.repo, vars={"MAIN": "trunk"})))
        self.held(self.ask(self.request("run")), "changed inputs: run", self.tip, self.measured)
        self.assertEqual(self.git("for-each-ref"), "")
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "FETCH_HEAD")))

    def test_unknown_is_never_approved(self) -> None:
        self.held(self.ask(self.request("run", rev=SHA), extra=["--allow-drift", "m"]), SHA, "unavailable")
        self.held(self.ask(self.request("run"), wave=False), "--wave")
        self.tip = self.commit({"other": "unrelated"})
        self.held(self.ask(self.request("run")), "unique merge base")
        self.tip = SHA
        self.held(self.ask(self.request("run")), SHA, "unavailable")

    def test_coordinator_inputs_protect_an_inputless_request(self) -> None:
        self.base = self.write("base.json", json.dumps({**BASE, "branch": "topic", "inputs": ["src/"]}))
        self.main(**{"src/a": "changed"})
        self.held(self.ask(block("c", host="tuf"), self.request()), "src/a", "--allow-drift m")
        rc, out, err = self.ask(block("c", host="tuf"), self.request(), extra=["--allow-drift", "m"])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("EXACT HEAD ONLY", out + err)
        ordinary, window = self.payloads
        self.assertFalse({"inputs", "branch", "owner_branch"} & set(ordinary))
        self.assertEqual(self.calls[-1][1], "window")
        self.assertEqual((window["inputs"], window["owner_branch"]), (["src/"], "topic"))

    def test_coordinator_inputs_complete_drift_warning_payload_and_replay(self) -> None:
        self.base = self.write("base.json", json.dumps({**BASE, "inputs": ["src/", "run", "missing"]}))
        self.main(**{"src/a": "changed"})
        self.held(self.ask(self.request("run")), "src/a")
        rc, out, err = self.ask(self.request("run"), extra=["--allow-drift", "m"])
        self.assertEqual(rc, 0, err)
        self.assertIn("EXACT HEAD ONLY: missing matched no file", out)
        self.assertEqual(self.payloads[0]["inputs"], ["run", "src/", "missing"])
        record = {"request_id": "m", "state": "launching", "inputs": ["run"],
                  "request": {**BASE, "execution_host": "rog", "kind": "measurement"}}
        self.assertIn("ASSIGN INPUTS DIFFER", self.ask(self.request("run"), records=[record])[2])
        self.assertNotIn("ASSIGN INPUTS DIFFER", self.ask(self.request("run"), records=[
            {**record, "inputs": self.payloads[0]["inputs"]}])[2])

    def test_coordinator_inputs_validate_each_list_and_the_union_before_dispatch(self) -> None:
        for bad in ([], ["../src"], ["x", "x"]):
            self.assertIsNotNone(base_problem({**BASE, "inputs": bad}))
        self.base = self.write("base.json", json.dumps({**BASE, "inputs": [str(n) for n in range(64)]}))
        with self.assertRaisesRegex(cli.Exit, "65 patterns"):
            self.ask(block("c", host="tuf"), self.request("run"))
        self.assertEqual(self.events, [])

    def prepared(self, *branches: str) -> None:
        prep = os.path.join(self.dir, "prep")
        if not os.path.isdir(prep):
            os.mkdir(prep)
            self.addCleanup(shutil.rmtree, prep)
        for n, branch in enumerate(branches):
            self.write(f"prep/t{n}.json", json.dumps({"task": f"t{n}", "branch": branch}))

    def hold_line(self, err: str) -> str:
        [line] = [line for line in err.splitlines() if line.startswith("ASSIGN INPUTS HOLD m: ")]
        return line

    def github(self, *pulls: tuple[int, str, gh.GhResult], listing: gh.GhResult | None = None) -> None:
        """The wave's PRs as merge's gate reads them: (number, head branch, the answer to its files)."""
        rows = [{**gh.pr(ref=branch), "state": "open", "number": number} for number, branch, _ in pulls]
        answers: dict[str, Sequence[gh.GhResult]] = {gh.OPEN: [listing or gh.ok(rows)]}
        for row, (number, _, listed) in zip(rows, pulls, strict=True):
            answers |= {f"repos/o/r/pulls/{number}": [gh.ok(row)], f"repos/o/r/pulls/{number}/files?per_page=100": [listed]}
        self.session.return_value = gh.Session(answers)

    def test_the_waves_prs_the_inputs_would_hold_are_counted_before_the_window(self) -> None:
        """ludics#1923: the wave's own open PRs only, never the measuring worker's."""
        self.base = self.write("base.json", json.dumps({**BASE, "branch": "topic"}))
        self.prepared("topic", "w/2", "w/3", "w/4", "w/5")
        run, docs = gh.files({"filename": "run"}), gh.files({"filename": "docs"})
        moved = gh.files({"filename": "lib/a", "previous_filename": "src/a"})
        self.github((1, "topic", run), (2, "w/2", run), (3, "w/3", docs), (4, "w/4", moved), (5, "other-wave", run))
        requests = self.write("r.txt", message(self.request("run", "src/")))
        rc, _, err = self.assign([self.base, requests, "--wave", self.wave],
                                 {"m": StepResult(0, json.dumps({"resolved_revision": self.measured}))}, step_err="WINDOW TAKEN\n")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.hold_line(err), "ASSIGN INPUTS HOLD m: 2 of the wave's 3 other open PRs change its declared inputs"
                         " (#2 #4); a PR that does waits until it concludes and, after a pass, until its own PR merges or closes"
                         " (with none opened, until its worker hands back)")
        self.assertLess(err.index("ASSIGN INPUTS HOLD"), err.index("WINDOW TAKEN"))
        rc, _, err = self.ask({**self.request("docs"), "settings_only": True})
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.hold_line(err).endswith("1 of the wave's 3 other open PRs change its declared inputs (#3);"
                                                     " a PR that does waits until it concludes"), err)

    def test_the_count_asks_github_com_whatever_host_the_caller_selects(self) -> None:
        """The real adapter over a fake gh: another server's empty listing would read as no PR held."""
        self.prepared("w/2")
        self.session.side_effect = self.adapter
        row = {**gh.pr(ref="w/2"), "state": "open", "number": 2}
        pull = "repos/o/r/pulls/2"
        routes: dict[str, Any] = {gh.OPEN: [row], pull: row, pull + "/files?per_page=100": [{"filename": "run"}],
                                  gh.COMPARE: {"n": 0, "r": [], "m": gh.BASE}}
        with FakeTool("gh") as fake, mock.patch.dict(os.environ, {"GH_HOST": "ghe.example.com"}):
            fake.route(*((When(prefix=("api", "--hostname", "github.com"), has=(path,)), Answer(stdout=json.dumps(doc)))
                         for path, doc in routes.items()),
                       (When(prefix=("api", "--hostname", "github.com"), has=(gh.TIP,)), Answer(stdout=gh.BASE + "\n")),
                       otherwise=Answer(stdout="[]"))
            rc, _, err = self.ask(self.request("run"))
            self.assertEqual(rc, 0, err)
            self.assertIn("1 of the wave's 1 other open PRs change its declared inputs (#2)", self.hold_line(err))
            self.assertTrue(fake.calls())
            self.assertTrue(all(call[:3] == ["api", "--hostname", "github.com"] for call in fake.calls()), fake.calls())

    def test_an_uncounted_pr_is_said_and_never_holds_the_assignment(self) -> None:
        note = "ASSIGN NOTE m: the wave's open PRs were not counted against its declared inputs"
        rc, _, err = self.ask(self.request("run"))
        self.assertEqual((rc, note in err, "holds no prep manifest" in err), (0, True, True), err)
        self.prepared("w/2", "w/3")
        self.github((2, "w/2", gh.GhFailed()), (3, "w/3", gh.files({"filename": "run"})))
        rc, _, err = self.ask(self.request("run"))
        self.assertEqual(rc, 0, err)
        self.assertIn("1 of the wave's 2 other open PRs change its declared inputs (#3)", self.hold_line(err))
        self.assertIn("#2 is not established (the PR's files could not be read (gh: boom))", self.hold_line(err))
        self.github(listing=gh.GhFailed())
        rc, _, err = self.ask(self.request("run"))
        self.assertEqual((rc, note + " (gh: boom)" in err), (0, True), err)
        self.session.side_effect = cli.Exit(2, "a setting it refuses")
        rc, _, err = self.ask(self.request("run"))
        self.assertEqual((rc, note + " (a setting it refuses)" in err), (0, True), err)
        self.write("prep/t1.json", "{")
        rc, _, err = self.ask(self.request("run"))
        self.assertEqual((rc, note + " (no branch could be read off" in err), (0, True), err)

    def test_a_gh_that_cannot_be_started_is_a_note_and_the_assignment_goes_on(self) -> None:
        """ludics#2180: the count is advice, so the OSError of its one gh call ends nothing."""
        self.prepared("w/2")
        self.session.side_effect = self.adapter
        started, asked = assign.proc.run_tool, list[str]()

        def run_tool(name: str, args: Sequence[str], **more: Any) -> Any:
            if name != "gh":
                return started(name, args, **more)
            asked.append(name)
            raise BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))

        with mock.patch.object(assign.proc, "run_tool", side_effect=run_tool):
            rc, _, err = self.ask(self.request("run"))
        self.assertEqual((rc, asked, len(self.payloads)), (0, ["gh"], 1), err)
        self.assertIn("ASSIGN NOTE m: the wave's open PRs were not counted against its declared inputs (gh could not be"
                      f" started: {os.strerror(errno.EAGAIN)}); it is asked all the same", err)

    def second_branch(self) -> dict[str, Any]:
        """THE MEASURED BRANCH's worker: its first branch ``first``, its worktree on ``second``, which holds the
        measured commit. Returned: its standing reservation's record on its agent host, this box."""
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_LOCAL_BOX": "mac"})
        self.base = self.write("base.json", json.dumps({**BASE, "branch": "first"}))
        self.prepared("first", "w/2")
        self.github()
        self.git("branch", "first", self.commit({"docs": "first"}, self.fork))
        self.git("branch", "second", self.measured)
        self.tree = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "wt")
        self.git("worktree", "add", "-q", self.tree, "second")
        return {"request_id": "s", "state": "launching", "checkout": self.tree, "request": {
            **BASE, "execution_host": "mac", "kind": "correctness", "standing": True}}

    def on_branch(self, branch: str) -> None:
        self.git("-C", self.tree, "checkout", "-q", "--ignore-other-worktrees", *([branch] if branch else ["--detach"]))

    def owner_of(self, *records: dict[str, Any], **fields: Any) -> tuple[str | None, str]:
        """An assignment that succeeds, whatever the worktree says: the branch recorded beside the base's, and stderr."""
        self.payloads.clear()
        rc, out, err = self.ask({**self.request("run"), **fields}, records=records)
        self.assertEqual((rc, "EXECUTION_ASSIGNED m" in out), (0, True), err)
        [payload] = self.payloads
        self.assertEqual(payload["owner_branch"], "first", "an older reader finds the owner it knows")
        return payload.get("measured_branch"), err

    def test_a_second_pr_of_the_same_task_is_its_measurements_own(self) -> None:
        """ludics#2379, from the assignment to merge's gate: the first PR merged before the measurement."""
        standing = self.second_branch()
        # The measurement ran as a leg on another box, as in the reported case: its checkout is that leg's.
        branch, err = self.owner_of(standing, checkout="/far/wt-rog")
        self.assertEqual(branch, "second")
        self.assertIn("ASSIGN NOTE m: a PR from second is its own too, beside the base's branch first", err)
        measured = {"request_id": "m", "state": "concluded", "verdict": "pass", "created_at": "2026-12-29T22:09:49+00:00",
                    **{key: self.payloads[0][key] for key in ("inputs", "owner_branch", "measured_branch")},
                    "request": {**BASE, "execution_host": "rog", "kind": "measurement"}}
        old = {key: value for key, value in measured.items() if key != "measured_branch"}
        first = {**gh.pr(ref="first"), "state": "closed", "number": 5, "closed_at": "2026-12-29T19:51:45Z"}

        def merge(record: dict[str, Any], ref: str) -> gh.m.Outcome:
            pulls = [{**gh.pr(ref=name), "state": "open", "number": n} for n, name in ((7, "second"), (8, "w/2"))]
            session = gh.Session({gh.OPEN: [gh.ok(pulls)], gh.PULL: [gh.ok(gh.pr(ref=ref))], gh.FILES: [gh.files({"filename": "run"})],
                                  "repos/o/r/pulls?state=all&head=o:first&per_page=100": [gh.ok([first])]})
            return gh.m.gate(session, "o/r", "7", gh.HEAD, [record, standing])  # type: ignore[arg-type]

        self.assertEqual(merge(measured, "second"), gh.m.Clear(("m",)))
        self.assertIsInstance(merge(measured, "w/2"), gh.m.Held, "another task's PR waits as before")
        self.assertIsInstance(merge(old, "second"), gh.m.Held, "a record without the new fact is read as today")

    def test_a_worktree_gives_no_other_tasks_branch(self) -> None:
        """The owner is exempt from its own hold, so neither the request nor the worktree may name another task's."""
        standing = self.second_branch()
        theirs = {"request_id": "x", "state": "launching", "inputs": ["x"], "owner_branch": "elsewhere",
                  "request": {**BASE, "worker": "other", "execution_host": "tuf", "kind": "measurement"}}
        for branch in ("w/2", "elsewhere", "third", "trunk"):
            self.git("branch", branch, self.measured)
        for branch, records in (("w/2", [standing]), ("elsewhere", [standing, theirs]), ("trunk", [standing]),
                                ("third", [standing, {**theirs, "measured_branch": "third"}])):
            with self.subTest(branch):
                self.on_branch(branch)
                got, err = self.owner_of(*records)
                self.assertIsNone(got)
                self.assertIn(f"is on {branch}, which is another task's or the main branch", err)
        self.on_branch("third")
        abroad = {**theirs, "measured_branch": "third",
                  "request": {**BASE, "worker": "other", "execution_host": "tuf", "kind": "measurement", "repository": "o/else"}}
        self.assertEqual(self.owner_of(standing, abroad)[0], "third", "another repository's branch of the same name is no claim")
        shared = {**standing, "request_id": "t", "request": {**standing["request"], "worker": "other"}}
        self.assertIn("is another worker's standing one too", self.no_branch(standing, shared))
        self.assertEqual(self.owner_of(standing, {**shared, "state": "concluded"})[0], "third")
        # Another task's worktree, named as the request's checkout, is not the one that is read.
        theirs_tree = os.path.join(self.dir, "theirs")
        self.git("worktree", "add", "-q", "-f", theirs_tree, "third")
        self.addCleanup(shutil.rmtree, theirs_tree)
        self.on_branch("second")
        self.assertEqual(self.owner_of(standing, checkout=theirs_tree)[0], "second")
        self.write("prep/t1.json", "{")
        got, err = self.owner_of(standing)
        self.assertEqual((got, "whether that is another task's is not known" in err), (None, True), err)

    def test_a_worktree_that_gives_no_branch_leaves_the_bases_and_says_so(self) -> None:
        standing = self.second_branch()
        self.on_branch("first")
        got, err = self.owner_of(standing)
        self.assertEqual((got, " is its own" in err), (None, False), "on the base's branch there is nothing to say")
        self.git("-C", self.tree, "merge", "-q", "--no-edit", "second")
        self.on_branch("second")
        self.assertIn("the base's branch holds the measured commit", self.no_branch(standing))
        lost = os.path.join(self.repo, ".git", "refs", "heads", "first")
        with open(lost, "w", encoding="utf-8") as f:
            f.write("c" * 40 + "\n")  # a branch whose commit is missing: git's 128, which is no "it does not"
        self.assertIn("whether the base's branch holds the measured commit could not be read", self.no_branch(standing))
        self.git("update-ref", "refs/heads/first", self.measured)
        with open(lost, "w", encoding="utf-8") as f:
            f.write("no object name\n")  # it did hold the commit, and now its lookup itself fails
        self.assertIn("whether the base's branch holds the measured commit could not be read", self.no_branch(standing))
        os.unlink(lost)
        self.assertEqual(self.owner_of(standing)[0], "second", "a first branch deleted once it merged holds nothing")
        self.git("branch", "first", self.fork)
        self.git("branch", "aside", self.fork)
        self.git("replace", "--graft", self.fork, self.measured)
        self.on_branch("aside")
        self.assertIn("does not hold the measured commit", self.no_branch(standing), "a replacement is no history")
        self.git("replace", "-d", self.fork)
        self.on_branch("aside")
        self.assertIn("its branch aside does not hold the measured commit", self.no_branch(standing))
        self.on_branch("")
        self.assertIn("it is on no branch", self.no_branch(standing))
        self.assertIn("no worktree is recorded for its worker on mac", self.no_branch())
        self.assertIn("no worktree is recorded", self.no_branch({**standing, "state": "concluded"}))
        self.assertIn("2 worktrees are recorded", self.no_branch(standing, {**standing, "request_id": "s2", "checkout": "/other"}))
        self.assertIn("No such file or directory", self.no_branch({**standing, "checkout": self.tree + "-gone"}))
        os.mkdir(os.path.join(self.tree, "inside"))
        self.assertIn("it is no worktree of its own", self.no_branch({**standing, "checkout": os.path.join(self.tree, "inside")}))

    def test_a_retry_says_what_its_record_names_not_where_the_worktree_is_now(self) -> None:
        """The registry keeps the branch a record was taken with, as ``execution reconcile`` leaves one ``reserved``."""
        standing = self.second_branch()
        self.git("branch", "third", self.measured)
        taken = {"request_id": "m", "state": "reserved", "window": True, "inputs": ["run"], "owner_branch": "first",
                 "request": {**BASE, "execution_host": "rog", "kind": "measurement"}}
        for now in ("third", ""):
            with self.subTest(now=now or "detached"):
                self.on_branch(now)
                got, err = self.owner_of(standing, {**taken, "measured_branch": "second"})
                self.assertEqual(got, "second")
                self.assertIn("ASSIGN NOTE m: a PR from second is its own too", err)
                self.assertNotIn("third", err)
                self.assertIn("its record was taken before this call, with no other", self.no_branch(standing, taken))

    def test_only_a_branch_that_a_record_names_is_a_claim(self) -> None:
        """A record from before the field claims nothing by it, on a branch named ``None`` too."""
        standing = self.second_branch()
        self.git("branch", "None", self.measured)
        self.on_branch("None")
        theirs = {"request_id": "x", "state": "launching", "inputs": ["x"], "owner_branch": "elsewhere",
                  "request": {**BASE, "worker": "other", "execution_host": "tuf", "kind": "measurement"}}
        self.assertEqual(self.owner_of(standing, theirs)[0], "None")
        self.assertIn("is on None, which is another task's", self.no_branch(standing, {**theirs, "measured_branch": "None"}))

    def no_branch(self, *records: dict[str, Any]) -> str:
        got, err = self.owner_of(*records)
        self.assertIsNone(got, err)
        [line] = [line for line in err.splitlines() if line.startswith("ASSIGN NOTE m: only a PR from the base's branch first is its own: ")]
        return line

    def test_a_worktree_on_a_box_that_does_not_answer_is_said_and_the_assignment_goes_on(self) -> None:
        standing = self.second_branch()
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER, "FLEET_CROSS_TIMEOUT": "7"})
        ran, asked = assign.proc.run_tool, list[Any]()

        def run_tool(name: str, args: Sequence[str], **more: Any) -> Any:
            if "bash -s" not in args[-1]:
                return ran(name, args, **more)
            asked.append((args[-2], more["timeout"]))
            return assign.proc.Completed(255, "", "ssh: connect to host mac port 22: Connection timed out\n")

        with mock.patch.object(assign.proc, "run_tool", side_effect=run_tool):
            self.assertIn("Connection timed out", self.no_branch(standing))
        self.assertEqual(asked, [("mac", 7)])
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "rog"})
        self.assertIn("was not read", self.no_branch(standing))

    def test_settings_only_covers_the_combined_declaration_and_is_fixed(self) -> None:
        self.base = self.write("base.json", json.dumps({**BASE, "branch": "topic", "inputs": ["src/"]}))
        asked = {**self.request("run"), "settings_only": True}
        rc, _, err = self.ask(asked)
        self.assertEqual(rc, 0, err)
        stored = {"inputs": ["run", "src/"], "owner_branch": "topic", "settings_only": True}
        self.assertEqual({key: self.payloads[0].get(key) for key in stored}, stored)
        record = {"request_id": "m", "state": "launching", **stored,
                  "request": {**BASE, "execution_host": "rog", "kind": "measurement"}}
        self.assertNotIn("ASSIGN INPUTS DIFFER", self.ask(asked, records=[record])[2])
        self.assertIn("ASSIGN INPUTS DIFFER", self.ask(self.request("run"), records=[record])[2])

    def test_no_inputs_warns_and_assigns_without_reading_git(self) -> None:
        rc, out, err = self.ask(self.request(), wave=False)
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN WARNING m: EXACT HEAD ONLY", err)
        self.assertIn("warning: EXACT HEAD ONLY", out)
        self.assertEqual(self.calls[0][1], "window")
        self.head.assert_not_called()

    def test_dead_pattern_warns_and_assigns(self) -> None:
        rc, out, err = self.ask(self.request("run", "src"))
        self.assertEqual(rc, 0, err)
        self.assertIn("ASSIGN WARNING m: EXACT HEAD ONLY", err)
        self.assertIn("warning: EXACT HEAD ONLY: src matched no file", out)
        self.assertEqual(self.calls[0][1], "window")

    def test_paths_cannot_split_the_action_line(self) -> None:
        if os.name == "nt":
            self.skipTest("a newline cannot name a Windows file")
        self.main(**{"src/a\nb": "x"})
        self.held(self.ask(self.request("src/")), r"'src/a\u000ab'", "--allow-drift m")


class LongWindow(AssignHarness):
    """THE LONG WINDOW (ludics#1715): a measurement past the bound that would suspend other workers goes to
    the coordinator before any reservation or wake; the base's worker is ``WORKER`` of wave ``w``."""

    def setUp(self) -> None:
        super().setUp()
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": ROSTER})
        self.base = self.write("base.json", json.dumps({**BASE, "worker": WORKER}))

    @staticmethod
    def standing(worker: str, host: str = "tuf", state: str = "launching", **request: Any) -> dict[str, Any]:
        wave = request.get("wave", "w")
        return {"request_id": f"{wave}-{worker}-iterate", "state": state,
                "request": {**BASE, "worker": worker, "execution_host": host, "kind": "correctness", "standing": True, **request}}

    def ask(self, *blocks: dict[str, Any], records: Sequence[dict[str, Any]] = (), extra: Sequence[str] = (),
            listings: Sequence[Done] = ()) -> tuple[int, str, str]:
        self.calls.clear()
        requests = self.write("r.txt", message(*blocks))
        return self.assign([self.base, requests, *extra], {b["request_id"]: StepResult(0, "{}") for b in blocks}, records,
                           listings=listings)

    def held(self, said: tuple[int, str, str], *named: str) -> str:
        """The call was held for the coordinator; its last line, which wave drive copies, names each of ``named``."""
        rc, out, err = said
        self.assertEqual((rc, out, self.calls, self.placements), (5, "", [], []), err)
        last = err.rstrip("\n").rpartition("\n")[2]
        self.assertTrue(last.startswith(assign.ACTION_REQUIRED_LINE), err)
        for name in named:
            self.assertIn(name, last)
        return last

    def assigned(self, said: tuple[int, str, str]) -> None:
        rc, _, err = said
        self.assertEqual((rc, [call[:2] for call in self.calls]), (0, [["execution", "window"]]), err)

    def test_the_issues_window_is_held_naming_the_four_workers_it_would_stop(self) -> None:
        workers = ["t665", "t675", "t697", "t698"]
        out = os.path.join(self.dir, "m.md")
        last = self.held(self.ask(block("m", host="tuf", kind="measurement", deadline=18000), extra=["--message", out],
                                  records=[self.standing(w) for w in (*workers, WORKER)]),
                         "m: its measurement window on tuf, deadline 18000s, is past the 1800s", "suspends 4 other workers",
                         *(f"{w} of w (w-{w}-iterate)" for w in workers), "approve it with --allow-suspend m")
        self.assertNotIn(WORKER, last, "the measuring worker's own reservation strands nobody")
        self.assertFalse(os.path.exists(out))

    def test_the_bound_is_strict_and_the_waves_to_set(self) -> None:
        other = [self.standing("t1")]
        for deadline in (1799, 1800):
            self.assigned(self.ask(block("m", host="tuf", kind="measurement", deadline=deadline), records=other))
        self.held(self.ask(block("m", host="tuf", kind="measurement", deadline=1801), records=other), "deadline 1801s")
        self.held(self.ask(block("m", host="tuf", kind="measurement"), records=other), "deadline 3600s")
        # The call's deadline is the one recorded, over the block's.
        long = block("m", host="tuf", kind="measurement", deadline=18000)
        self.assigned(self.ask(long, records=other, extra=["--deadline", "600"]))
        self.held(self.ask(block("m", host="tuf", kind="measurement", deadline=60), records=other, extra=["--deadline", "7200"]),
                  "deadline 7200s")
        wave = self.write("wave.json", json.dumps(wave_file({}, window_attention_seconds=18000)))
        self.assigned(self.ask(long, records=other, extra=["--wave", wave]))
        self.held(self.ask({**long, "deadline": 18001}, records=other, extra=["--wave", wave]), "past the 18000s")

    def test_whose_reservations_count(self) -> None:
        asked = block("m", host="tuf", kind="measurement", deadline=18000)
        loop = self.standing("loop", transport="coordinator")
        loop["slot_reservation"] = True
        ordinary = self.standing("t2")
        del ordinary["request"]["standing"]
        for what, record in (("none", None), ("its own", self.standing(WORKER)), ("the loop's slot", loop), ("not standing", ordinary),
                             ("another box's", self.standing("t2", host="rog")), ("concluded", self.standing("t2", state="concluded"))):
            with self.subTest(what):
                self.assigned(self.ask(asked, records=[record] if record else []))
        for what, record in (("a worker's", self.standing("t2")), ("a CLI worker's", self.standing("t2", transport="cli")),
                             ("one an open window suspended", {**self.standing("t2", state="suspended"), "suspended_by": "x"})):
            with self.subTest(what):
                self.held(self.ask(asked, records=[record]), "t2 of w (w-t2-iterate)")
        # A worker is its wave and its name together.
        self.held(self.ask(asked, records=[self.standing(WORKER, wave="v")]), f"{WORKER} of v (v-{WORKER}-iterate)")

    def test_a_legs_own_deadline_counts_where_it_is_longer(self) -> None:
        # The leg's release raises the record to it, so a 60 s request is no way past the bound.
        for options, runs in ((["--deadline", "18000"], 18000), (["--deadline", "1000", "--control", "p.patch"], 2000)):
            with self.subTest(options=options):
                asked = block("m", host="tuf", kind="measurement", deadline=60, runner=["bench"], clone="/srv/tuf/r",
                              checkout=f"/srv/tuf/r-worktrees/{WORKER}", leg_options=options)
                own = f"--deadline {options[1]}s{', doubled by --control,' if '--control' in options else ''} needs {runs}s"
                self.held(self.ask(asked, records=[self.standing("t1")]),
                          f"deadline {runs}s (the request's deadline is 60s; its leg's {own}), is past")
        # Both runs together are capped at the registry's week, as the release caps them: no window is longer.
        week, capped = 7 * 24 * 3600, {**asked, "leg_options": ["--deadline", "400000", "--control", "p.patch"]}
        self.held(self.ask(capped, records=[self.standing("t1")]), f"deadline {week}s")
        wave = self.write("wave.json", json.dumps(wave_file({}, window_attention_seconds=week)))
        self.assigned(self.ask(capped, records=[self.standing("t1")], extra=["--wave", wave]))
        self.placements.clear()
        self.assigned(self.ask({**asked, "leg_options": ["--deadline", "1000"]}, records=[self.standing("t1")]))
        self.assertEqual(self.calls[0][2:4], ["--deadline", "60"], "what is recorded stays the request's")

    def test_the_refusal_says_what_was_written_and_what_was_derived(self) -> None:
        """ludics#1967: a deadline the request does not hold as printed is shown beside the one it does."""
        other = [self.standing("t1")]
        plain, written = block("m", host="tuf", kind="measurement"), block("m", host="tuf", kind="measurement", deadline=60)
        self.held(self.ask(plain, records=other), "deadline 3600s (the request gives no deadline; the default is 3600s), is past")
        self.held(self.ask(written, records=other, extra=["--deadline", "7200"]),
                  "deadline 7200s (the request's deadline is 60s; the call's --deadline is 7200s), is past")
        self.held(self.ask({**written, "deadline": 7200}, records=other), "deadline 7200s, is past")

    def test_it_holds_the_whole_call_before_any_wake(self) -> None:
        reach, rouse = self.sleepers({"tuf": ["asleep"]}, {})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            self.held(self.ask(block("a"), block("m", host="tuf", kind="measurement", deadline=18000),
                               records=[self.standing("t1")], extra=["--wake"]), "t1 of w")
        self.assertNotIn("wake tuf", self.events)

    def test_a_reservation_taken_during_the_wake_is_judged_too(self) -> None:
        reach, rouse = self.sleepers({"tuf": ["asleep"]}, {"tuf": (0, "")})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            self.held(self.ask(block("m", host="tuf", kind="measurement", deadline=18000), extra=["--wake"],
                               listings=[Done(0, "[]"), Done(0, json.dumps([self.standing("t1")]))]), "t1 of w")
        self.assertIn("wake tuf", self.events)

    def test_an_approval_is_one_requests(self) -> None:
        first, second = (block(i, host=h, kind="measurement", deadline=18000) for i, h in (("m", "tuf"), ("n", "rog")))
        records = [self.standing("t1"), self.standing("t2", host="rog")]
        self.assigned(self.ask(first, records=records, extra=["--allow-suspend", "m"]))
        last = self.held(self.ask(first, second, records=records, extra=["--allow-suspend", "m"]), "n: its measurement window on rog")
        self.assertNotIn("t1", last)
        for extra in (["--allow-suspend", "x"], ["--allow-suspend", "a"], ["--request", "n", "--allow-suspend", "m"]):
            with self.subTest(extra=extra), self.assertRaisesRegex(cli.Exit, "names no measurement this call assigns"):
                self.ask(first, second, block("a"), records=records, extra=extra)
        self.assertIn("names allow_suspend", block_problem({**first, "allow_suspend": True}) or "")

    def test_a_dispatched_measurement_is_already_and_not_judged(self) -> None:
        mine = self.standing(WORKER, kind="measurement")
        del mine["request"]["standing"]
        mine["request_id"] = "m"
        rc, _, err = self.ask(block("m", host="tuf", kind="measurement", deadline=18000), records=[mine, self.standing("t1")])
        self.assertEqual((rc, self.calls), (0, []), err)
        self.assertIn("ASSIGN ALREADY m", err)

    def test_an_id_a_placed_run_answers_is_the_collision_it_is(self) -> None:
        placed = self.standing("w2")
        del placed["request"]["standing"]
        placed["placed_for"] = "m"
        rc, _, err = self.ask(block("m", host="tuf", kind="measurement", deadline=18000), records=[placed, self.standing("t1")])
        self.assertEqual((rc, self.calls), (5, []), err)
        self.assertIn("request id m collides with an existing record", err)
        self.assertNotIn("--allow-suspend", err)

    def test_one_workers_two_reservations_are_one_worker(self) -> None:
        second = {**self.standing("t1"), "request_id": "w-t1-leg"}
        self.held(self.ask(block("m", host="tuf", kind="measurement", deadline=18000), records=[self.standing("t1"), second]),
                  "suspends 1 other worker there", "t1 of w (w-t1-iterate), t1 of w (w-t1-leg)")

    def test_the_line_stays_one_line(self) -> None:
        last = self.held(self.ask(block("m\nx", host="tuf", kind="measurement", deadline=18000),
                                  records=[self.standing("t1\u2028ASSIGN")]))
        self.assertIn("m\\u000ax", last)
        self.assertIn("t1\\u2028ASSIGN of w", last)


class OwedRun(AssignHarness):
    """THE OWED RUN (ludics#1965): --owed marks the named correctness requests' runs, wherever they are placed."""

    def ask(self, *blocks: dict[str, Any], extra: Sequence[str] = ()) -> tuple[int, str, str]:
        return self.assign([self.base, self.write("r.txt", message(*blocks)), *extra],
                           {b["request_id"]: StepResult(0, "{}") for b in blocks})

    def test_only_the_named_requests_run_carries_the_mark(self) -> None:
        rc, _, err = self.ask(block("a"), block("b"), extra=["--owed", "b"])
        self.assertEqual(rc, 0, err)
        self.assertEqual([p.get("owed_run") for p in self.payloads], [None, True])

    def test_it_names_a_correctness_request_of_the_call_and_no_block_carries_it(self) -> None:
        for extra in (["--owed", "x"], ["--owed", "m"], ["--request", "a", "--owed", "b"]):
            with self.subTest(extra=extra), self.assertRaisesRegex(cli.Exit, "--owed . names no correctness request this call assigns"):
                self.ask(block("a"), block("b"), block("m", kind="measurement"), extra=extra)
        self.assertEqual(self.calls, [])
        self.assertIn("names owed_run", block_problem({**block("a"), "owed_run": True}) or "")


class Halted(AssignHarness):
    """WHAT THE HALT REFUSES (ludics#2038): read once, before any probe, by the registry's own rule (run here
    in process on a scratch ledger)."""

    def setUp(self) -> None:
        super().setUp()
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        Path(self.root, "HALT").write_text("2026-12-25T00:00:00Z id=h1 cc red at abc\n", encoding="utf-8")
        self.cfg = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_BOXES": "mac rog tuf", "FLEET_LOCAL_BOX": "mac",
                                        "FLEET_COORDINATOR": "fixture"})
        self.asked: list[list[str]] = []

        def ask(_cfg: Config, requests: Sequence[dict[str, Any]]) -> Done:
            self.events.append("halted")
            self.asked.append([r["request_id"] for r in requests])
            rc, out, err = ledger.registry_call(self.root, "halted", {"requests": list(requests)}, boxes="mac rog tuf")
            sys.stderr.write(err)
            return Done(rc, out)

        for patch in (mock.patch.object(assign, "halt_refusals", real_halt_refusals),
                      mock.patch.object(execution, "halted_requests", side_effect=ask)):
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, *blocks: dict[str, Any], extra: Sequence[str] = (), records: Sequence[dict[str, Any]] = (),
            asleep: Sequence[str] = (), base: str = "") -> tuple[int, str, str, dict[str, Any]]:
        status = os.path.join(self.dir, "status.json")
        reach, rouse = self.sleepers({box: ["asleep"] for box in asleep}, {box: (0, "") for box in asleep})
        with mock.patch.object(assign, "probe", side_effect=reach), mock.patch.object(assign, "wake", side_effect=rouse):
            rc, out, err = self.assign([base or self.base, self.write("r.txt", message(*blocks)), "--status", status, *extra],
                                       {b["request_id"]: StepResult(0, "{}") for b in blocks}, records)
        return rc, out, err, self.status(status)

    def test_a_halted_request_to_a_sleeping_box_is_refused_without_a_probe_or_a_wake(self) -> None:
        for what, sent in (("a run", block("a")), ("a measurement", block("a", kind="measurement"))):
            with self.subTest(what):
                self.events.clear()
                rc, out, err, status = self.ask(sent, extra=["--wake"], asleep=["rog"])
                self.assertEqual((rc, out, self.events, status["asleep"]), (5, "", ["listing", "halted"], []), err)
                last = err.splitlines()[-1]
                self.assertTrue(last.startswith("ASSIGN ACTION REQUIRED a: launches halted; ordinary reservations refused "), last)
                self.assertEqual("execution assign --owed a;" in last, what == "a run")

    def test_the_halt_is_named_before_what_else_the_request_wants(self) -> None:
        """A request no box could take spends no retry: it is not told to wait for a box, a --wave or its inputs."""
        for sent in (owed("a", host=None), owed("a"), block("a", kind="measurement", inputs=["src/"])):
            with self.subTest(sent):
                self.calls.clear()
                rc, _, err, _ = self.ask(sent)
                self.assertEqual((rc, self.calls), (5, []))
                self.assertRegex(err, r"^ASSIGN REFUSED a: launches halted; .*; nothing asked\n"
                                      r"ASSIGN ACTION REQUIRED a: launches halted; [^\n]*\n$")

    def test_a_refused_request_neither_holds_nor_wakes_for_the_others(self) -> None:
        rc, out, err, _ = self.ask(block("a"), block("b", host="tuf"), extra=["--owed", "b", "--wake"], asleep=["rog", "tuf"])
        self.assertEqual(self.events, ["listing", "halted", "probe tuf", "wake tuf", "listing", "probe tuf", "step b"], err)
        self.assertEqual((rc, [p.get("owed_run") for p in self.payloads]), (5, [True]))
        self.assertIn("EXECUTION_ASSIGNED b\n", out)
        self.assertNotIn("EXECUTION_ASSIGNED a", out)
        self.assertTrue(err.splitlines()[-1].startswith("ASSIGN ACTION REQUIRED a: launches halted;"), err)
        # ... and its refusal stands in the summary beside one that holds the rest of the call.
        rc, _, err, _ = self.ask(block("a"), owed("n", host=None), extra=["--owed", "n"])
        self.assertEqual(rc, 5)
        self.assertRegex(err.splitlines()[-1], "^ASSIGN ACTION REQUIRED a: launches halted; .*; n: a request that names no box")

    def test_a_triage_owners_run_is_admitted_with_and_without_the_mark(self) -> None:
        base = self.write("triage.json", json.dumps({**BASE, **TRIAGE}))
        rc, _, err, _ = self.ask(block("a"), block("b"), extra=["--owed", "b"], base=base)
        self.assertEqual((rc, [p.get("owed_run") for p in self.payloads]), (0, [None, True]), err)
        Path(self.root, "HALT").write_text("2026-12-25T00:00:00Z id=h2 another red\n", encoding="utf-8")
        rc, _, err, _ = self.ask(block("c"), block("d"), extra=["--owed", "d"], base=base, asleep=["rog"])
        self.assertEqual((rc, "c: the triage was appointed under halt h1, but the standing halt is h2" in err), (5, True), err)
        self.assertIn("ASSIGN ASLEEP d rog", err, "the owed run is refused by no halt")

    def test_only_what_the_call_would_ask_is_read(self) -> None:
        def held(state: str) -> dict[str, Any]:
            return {"request_id": "a", "state": state, "request": {**payload_of(BASE, block("a")), "request_id": "a"}}
        rc, _, err, _ = self.ask(block("a"), records=[held("running")])
        self.assertEqual((rc, self.asked), (0, []), err)
        self.assertIn("ASSIGN ALREADY a", err)
        rc, _, err, _ = self.ask(block("a"), block("b"), records=[held("running")])
        self.assertEqual((rc, self.asked), (5, [["b"]]), err)
        os.unlink(os.path.join(self.root, "HALT"))
        rc, _, err, _ = self.ask(block("a"))
        self.assertEqual((rc, self.asked), (0, [["b"], ["a"]]), err)

    def test_a_colliding_request_keeps_its_refusal_and_is_neither_judged_nor_probed(self) -> None:
        """A record that is no exact replay is refused under a fresh-id line naming no other record, never told a retry
        of --owed that could not dispatch it."""
        def held(request_id: str, sent: dict[str, Any], **top: Any) -> dict[str, Any]:
            return {"request_id": request_id, "state": "reserved", "checkout": sent["checkout"], **top,
                    "request": {**payload_of(BASE, {"execution_host": "tuf", **sent}), "request_id": request_id}}
        need, wave = owed("a", host="tuf"), self.write("wave.json", json.dumps(wave_file(PLACES)))
        ordered = mock.patch.object(placement, "project_order", return_value=placement.Order({"cc": ["rog", "tuf"]}))
        ordered.start()
        self.addCleanup(ordered.stop)
        cases = {
            "a placed record's own id": (block("a.on-rog"), held("a.on-rog", need, placed_for="a")),
            "a direct record of another revision": (owed("a", host="tuf", requested_revision="c" * 40), held("a", need)),
            "a direct record, a box-less block": (owed("a", host=None), held("a", need)),
        }
        for what, (sent, record) in cases.items():
            for halt in (True, False):
                with self.subTest(what, halt=halt):
                    if not halt:
                        os.unlink(os.path.join(self.root, "HALT"))
                    self.events.clear()
                    rc, out, err, _ = self.ask(sent, extra=["--wake", "--wave", wave], records=[record], asleep=["rog", "tuf"])
                    why = f"request id {sent['request_id']} collides with an existing record; resend under a fresh request id"
                    self.assertEqual((rc, out, self.events), (5, "", ["listing"]), err)
                    self.assertEqual(err, f"ASSIGN REFUSED {sent['request_id']}: {why}; nothing asked\n"
                                          f"ASSIGN ACTION REQUIRED {sent['request_id']}: {why}\n")
            Path(self.root, "HALT").write_text("2026-12-25T00:00:00Z id=h1 cc red at abc\n", encoding="utf-8")

    def test_a_request_id_no_command_could_carry_is_refused_as_one(self) -> None:
        for bad in ("run 1", "a;touch x", "$(id)"):
            with self.subTest(bad):
                self.events.clear()
                rc, _, err, _ = self.ask(block(bad), extra=["--wake"], asleep=["rog"])
                self.assertEqual((rc, self.events), (5, ["listing", "halted"]), err)
                self.assertTrue(err.splitlines()[-1].endswith(": invalid request_id"), err)
                self.assertNotIn("--owed", err)

    def test_a_halt_that_could_not_be_read_asks_nothing(self) -> None:
        for what, answer, want, lost, said in (
                ("the lease is lost", Done(6, "EXECUTION REFUSED fleet: you hold no coordinator lease"), 6, "the halt check", "ASSIGN LEASE LOST: "),
                ("the registry refused", Done(1, ""), 1, "", "ASSIGN HALT UNREAD: "),
                ("the anchor did not answer", Done(UNREACHABLE, ""), 4, "", "ASSIGN HALT UNREAD: "),
                ("no answer in it", Done(0, "[]"), 1, "", "ASSIGN HALT UNREAD: ")):
            with self.subTest(what), mock.patch.object(execution, "halted_requests", return_value=answer):
                self.events.clear()
                rc, out, err, status = self.ask(block("a"), extra=["--wake"], asleep=["rog"])
                self.assertEqual((rc, out, self.events, status["lease_lost"], status["exit"]), (want, "", ["listing"], lost, want), err)
                self.assertIn(said, err)

    def test_the_read_goes_to_the_anchor_under_the_callers_lease(self) -> None:
        with mock.patch.object(execution, "run_on", return_value=Done(0, "{}")) as ran, mock.patch.object(execution, "my_token", return_value="tok"):
            real_halted_requests(self.cfg, [{"request_id": "a"}])
        script, argv = ran.call_args.args[2:4]
        self.assertIn('export FLEET_LEASE="$mine"', script)
        self.assertEqual(argv[:4], ["EXECUTION", "tok", self.cfg.lock_wait, "halted"])
        # With no coordinator identity the step refuses the call in its own words.
        with mock.patch.object(assign, "check_identity", side_effect=cli.Exit(2, "no identity")):
            self.assertEqual(real_halt_refusals(self.cfg, [{"request_id": "a"}]), {})


class Wiring(unittest.TestCase):
    def test_execution_routes_assign(self) -> None:
        with mock.patch.object(assign, "cmd_assign", return_value=7) as called:
            self.assertEqual(execution.cmd_execution(load_config(SCRIPT, {}), ["assign", "x", "y"]), 7)
        called.assert_called_once()


if __name__ == "__main__":
    unittest.main()

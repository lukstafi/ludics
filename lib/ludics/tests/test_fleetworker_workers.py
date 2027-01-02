"""ludics.fleetworker's worker, preflight and supervision near sides: the readings the shell made of
its own text (``${pf#*skills=* }``, the usage block, jq's @tsv and @uri), the slots report, and the
far side's Python probe in scripts/py's order."""

import calendar
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch
from typing import Any, cast

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import __main__ as fleet_main
from ludics.fleetworker import farside, farsideclose, gate, lease, preflight, transport, workers
from ludics.fleetworker.__main__ import usage_text
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.farargs import NAMED_ARGS
from ludics.fleetworker.gate import uri
from ludics.fleetworker.preflight import siblings_of, slots_report
from ludics.fleetworker.supervision import (
    ROUNDS_TRAILER,
    WAVE_ISSUE,
    parse_checks,
    converge_note,
    each,
    head_age,
    length,
    load_line,
    PrRow,
    pr_rows,
    referencing_prs,
    wave_issues,
    wave_workers,
)
from ludics.fleetworker.workers import feeder_wait_ok, preflight_note, valid_name
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.fleetworker.waveprep import Prep
from ludics.prreview.core import Json, JsonStreamError, json_docs, json_stream
from ludics.prreview.jqsem import JqError, jstr, tojson
from ludics.tests.fake import git_warning_once, half_made_worktree
from ludics.tests.farwords import sent, words

SCRIPT = "/repo/issue-wave/scripts/fleet-worker.sh"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ROSTER = "mac-studio rog-nv-linux minix-amd-linux tuf-amd-linux macbook-pro elite-nv-wsl"


class Names(unittest.TestCase):
    def test_a_worker_name_is_the_safe_set_without_a_leading_dot(self) -> None:
        for name in ("w1", "a.b", "claude-issue_7"):
            self.assertTrue(valid_name(name), name)
        for name in ("", ".", "..", ".triage", "a b", "../escape", "a/b", "é"):
            self.assertFalse(valid_name(name), name)

    def test_the_feeder_wait_is_a_positive_whole_number_without_a_leading_zero(self) -> None:
        for value, want in (("10", True), ("1", True), ("0", False), ("01", False), ("1s", False)):
            cfg = load_config(SCRIPT, {"FLEET_FEEDER_WAIT": value}, host="h")
            self.assertEqual(feeder_wait_ok(cfg), want, value)
        # `${FLEET_FEEDER_WAIT:-10}`: empty is the default.
        self.assertTrue(feeder_wait_ok(load_config(SCRIPT, {"FLEET_FEEDER_WAIT": ""}, host="h")))


class FetchTimeout(unittest.TestCase):
    """Malformed fetch bounds refuse locally, even when launch's preflight is bypassed."""

    def setUp(self) -> None:
        self.cfg = load_config(SCRIPT, {"FLEET_FETCH_TIMEOUT": "soon"}, host="h")

    def test_preflight_refuses_before_transport(self) -> None:
        with patch.object(preflight, "run_on") as far:
            with self.assertRaises(cli.Exit) as caught:
                preflight.run_preflight(self.cfg, "local", "0", "0", "")
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn("FLEET_FETCH_TIMEOUT", str(caught.exception))
            far.assert_not_called()

    def launch_refuses(self, checkout: bool) -> None:
        with (tempfile.NamedTemporaryFile() as brief,
              patch.object(workers, "anchor_gate", return_value=0),
              patch.object(workers, "base_check", return_value=gate.Read(0)),
              patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
              patch.object(workers, "run_on") as far,
              patch.object(workers, "put_file") as stage):
            args = ["local", "w", "--kind", "codex", "--brief", brief.name]
            args += ["--cwd", "/checkout"] if checkout else ["--repo", "/repo", "--branch", "worker"]
            with self.assertRaises(cli.Exit) as caught:
                workers.cmd_launch(self.cfg, args)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn("FLEET_FETCH_TIMEOUT", str(caught.exception))
            far.assert_not_called()
            stage.assert_not_called()

    def test_launch_fetch_refuses_before_transport(self) -> None:
        self.launch_refuses(False)

    def test_launch_existing_checkout_refuses_before_transport(self) -> None:
        self.launch_refuses(True)

    def test_farside_close_refuses_before_lease_or_board(self) -> None:
        with (patch.object(farsideclose, "anchor_gate") as gate,
              patch.object(farsideclose, "board_document") as board):
            with self.assertRaises(cli.Exit) as caught:
                farsideclose.cmd_farside_close(self.cfg, ["wave"])
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn("FLEET_FETCH_TIMEOUT", str(caught.exception))
            gate.assert_not_called()
            board.assert_not_called()


class Replaced(Exception):
    """The process image was replaced: what a successful ``os.execv`` is to its caller."""


class OwnCheckout(unittest.TestCase):
    """preflight.py's THE COORDINATOR'S CHECKOUT (ludics#2113)."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="own-checkout."))
        self.addCleanup(shutil.rmtree, self.dir)
        self.brief = os.path.join(self.dir, "brief.md")
        Path(self.brief).write_text("the brief\n", encoding="utf-8")
        self.shim = os.path.join(self.dir, "issue-wave", "scripts", "fleet-worker.sh")

    def config(self, *, served: str = "", **env: str) -> Config:
        return load_config(self.shim, {"FLEET_LOCAL_BOX": "box", "FLEET_SKILLS_REPO": served or self.dir, **env}, host="box")

    def spec(self, name: str) -> list[str]:
        return ["local", name, "--target-repo", "o/r", "--kind", "codex", "--brief", self.brief, "--cwd", "/checkout",
                "--status", os.path.join(self.dir, f"{name}.json")]

    def call(self, cfg: Config, verb: str, args: list[str], refresh: Done, replaced: Any = Replaced) -> tuple[int, str, Any, Any]:
        """The verb over a refresh that answered ``refresh`` and an exec that raises ``replaced``: its exit,
        stdout, and the refresh and exec mocks."""
        run = workers.cmd_launch if verb == "launch" else preflight.cmd_preflight
        with (patch.object(preflight, "run_on", return_value=refresh) as far, patch.object(os, "execv", side_effect=replaced) as execv,
              patch.object(signal, "signal"), patch.object(workers, "anchor_gate", return_value=7) as anchor,
              patch.object(workers, "run_on") as box,
              contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO())):
            try:
                rc = run(cfg, args)
            except Replaced:
                rc = -1
            if refresh.rc != 0:
                anchor.assert_not_called()
            box.assert_not_called()
        return rc, out.getvalue(), far, execv

    def test_a_current_checkout_too_starts_again_with_the_same_words(self) -> None:
        # Another launch may have moved the checkout after this process read its modules, so "already
        # current" says nothing about what this process would send.
        for verb, args in (("launch", self.spec("w")), ("launch", ["--batch", "/dev/stdin"]), ("preflight", ["box", "--no-probe"]),
                           ("preflight", ["a-new-box", "--a-new-mode"])):  # the refreshed tree's to judge
            with self.subTest(verb=verb, args=args):
                cfg = replace(self.config(), lease_loss_status=6)
                rc, _, far, execv = self.call(cfg, verb, args, Done(0, "REFRESH OK box skills=a (already current)\n"))
                self.assertEqual(rc, -1)
                self.assertTrue(far.call_args.args[2].endswith(farside.REFRESH))
                execv.assert_called_once_with(self.shim, [self.shim, "--lease-status", "--own-refreshed", verb, *args])

    def test_the_second_start_and_an_unserved_tree_go_on_unrefreshed(self) -> None:
        for cfg in (replace(self.config(), own_refreshed=True), self.config(served="/elsewhere")):
            rc, _, far, execv = self.call(cfg, "launch", self.spec("w"), Done(0, ""))
            self.assertEqual(rc, 7, "the launch's first gate, reached")
            far.assert_not_called()
            execv.assert_not_called()

    def test_the_mark_is_one_process_s_and_reaches_no_nested_command(self) -> None:
        with (patch.object(fleet_main, "run_verb", return_value=0) as verb,
              patch.object(fleet_main, "load_config", return_value=self.config())):
            self.assertEqual(fleet_main.dispatch([self.shim, "--lease-status", "--own-refreshed", "launch", "box"]), 0)
        cfg = verb.call_args.args[0]
        self.assertEqual((cfg.own_refreshed, verb.call_args.args[1:]), (True, ("launch", ["box"])))
        self.assertEqual(cfg.shim_command("launch"), [self.shim, "--lease-status", "launch"])

    def test_a_checkout_that_cannot_be_refreshed_refuses_before_anything_is_asked(self) -> None:
        failed = Done(1, "REFRESH FAILED box: main does not fast-forward to origin/main -- never reset\n")
        batch = os.path.join(self.dir, "batch.json")
        Path(batch).write_text(json.dumps([self.spec("b1"), self.spec("b2")]), encoding="utf-8")
        for verb, args, label, statuses in (("launch", self.spec("w"), "LAUNCH REFUSED local/w", ("w",)),
                                            ("launch", ["--batch", batch], "LAUNCH REFUSED batch[local/b1 local/b2]", ("b1", "b2")),
                                            ("preflight", ["box"], "PREFLIGHT REFUSED box", ())):
            with self.subTest(label=label):
                rc, out, _, execv = self.call(self.config(), verb, args, failed)
                self.assertEqual(rc, 1)
                self.assertIn(f"{label}: the coordinator's own checkout {self.dir} is not at main, and the box was not asked:"
                              " REFRESH FAILED box: main does not fast-forward to origin/main", out)
                execv.assert_not_called()
                for name in statuses:
                    with open(os.path.join(self.dir, f"{name}.json"), encoding="utf-8") as f:
                        status = json.load(f)
                    self.assertEqual((status["exit"], status["outcome"]), (1, "pre-start"))

    def test_a_checkout_that_cannot_start_the_command_again_is_named_as_every_own_checkout_refusal_is(self) -> None:
        """wavedrive.py tells a launch refused for this checkout by ``OWN_CHECKOUT`` (ludics#2179)."""
        rc, out, _, _ = self.call(self.config(), "launch", self.spec("w"), Done(0, ""), OSError(13, "Permission denied"))
        self.assertEqual((rc, out), (1, f"LAUNCH REFUSED local/w: {preflight.OWN_CHECKOUT}{self.dir} was refreshed, and the command"
                                        f" cannot start again from it: {self.shim} (Permission denied)\n"))

    def test_the_refresh_waits_out_a_preflight_holding_the_lock_here(self) -> None:
        cfg = self.config(FLEET_BOXES="box a b", FLEET_PROBE_TIMEOUT="11", FLEET_FETCH_TIMEOUT="13")
        _, _, far, _ = self.call(cfg, "preflight", ["box"], Done(0, ""))
        bounds = {"fetch_timeout": "13", "probe_timeout": "11", "gh_timeout": "30", "cross_timeout": "20", "siblings": "a b"}
        given = sent(far.call_args.args[3])[0]
        self.assertEqual({name: given[name] for name in bounds}, bounds)
        refresh = words(farside.REFRESH_ARGS, **bounds)
        # Both far sides, their lock taken by a stub that says how long it would wait and stops there.
        stub = "checkout_lock() { echo \"wait $1\"; exit 0; }\n"
        preflight_words = words(farside.PREFLIGHT_ARGS, codex="0", probe="1", probe_timeout="11", fetch_timeout="13", cross="a b",
                                cross_timeout="20", gh_timeout="30")
        for script, argv, want in ((farside.REFRESH, refresh, 364), (farside.PREFLIGHT, preflight_words, 364),
                                   (farside.REFRESH, words(farside.REFRESH_ARGS, fetch_timeout="13"), 13)):
            done = subprocess.run(["bash", "-s", "--", *argv], input="BOX=box\n" + NAMED_ARGS + farside.FRESHNESS + stub + script,
                                  capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout), (0, f"wait {want}\n"), done.stderr)

    def test_a_served_checkout_git_does_not_read_whole_is_not_refreshed(self) -> None:
        """ludics#2235: git lists no change of a directory it cannot open, and exits 0."""
        origin, repo = os.path.join(self.dir, "origin"), os.path.join(self.dir, "served tree")
        commit = ["git", "-C", origin, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "--allow-empty", "-m", "more"]
        subprocess.run(["git", "init", "-q", "-b", "main", origin], check=True)
        subprocess.run(commit, check=True)
        subprocess.run(["git", "clone", "-q", origin, repo], check=True)
        subprocess.run(commit, check=True)
        script = f"STATE={shlex.quote(self.dir)}\nSKILLS_REPO={shlex.quote(repo)}\nBOX=box\n" + farside.HELPERS + farside.FRESHNESS + farside.REFRESH
        bash = "/bin/bash" if os.path.exists("/bin/bash") else "bash"  # 3.2 on macOS

        def refresh() -> tuple[int, str]:
            done = subprocess.run([bash, "-s", "--", *words(farside.REFRESH_ARGS, fetch_timeout="13")], input=script, capture_output=True, text=True)
            return done.returncode, done.stdout + done.stderr

        with git_warning_once() as reads:
            self.assertEqual(refresh(), (1, f"REFRESH FAILED box: git status warned in {repo} (cannot scan the served tree: git exit 0:"
                                            " warning: could not open directory 'shut/') -- never reset; repair it by hand,"
                                            " then run fleet-worker.sh preflight box\n"))
            self.assertEqual(reads(), 1)
            rc, said = refresh()
        self.assertEqual(rc, 0, said)
        self.assertIn("(fast-forwarded from ", said)
        with open(os.path.join(repo, ".git", "index"), "wb") as f:
            f.write(b"not an index")
        rc, said = refresh()
        self.assertEqual(rc, 1)
        self.assertIn(f"git status failed in {repo} (cannot scan the served tree: git exit 128: ", said)

    def test_the_served_checkout_under_another_spelling_is_refreshed(self) -> None:
        # Any second name of the directory stands in for the other capitals a case-insensitive volume
        # accepts and realpath keeps; the launch section takes the real one where the volume has it.
        other = self.dir + "-Other-Spelling"
        os.symlink(self.dir, other)
        self.addCleanup(os.unlink, other)
        rc, _, _, execv = self.call(replace(self.config(), checkout=other), "launch", self.spec("w"), Done(0, ""))
        self.assertEqual(rc, -1)
        execv.assert_called_once()


class StandingLaunch(unittest.TestCase):
    def test_admission_order_and_recovery_verdicts(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        # reserve, stage, gate, start, conclude, exit, final verdict, ordered side effects
        cases = [
            (0, 0, 0, 0, 0, 0, "", ["prepare", "stage", "run", "start"]),
            (1, 0, 0, 0, 0, 1, "LAUNCH REFUSED", ["prepare", "stage", "run", "cleanup"]),
            (4, 0, 0, 0, 0, 4, "reservation req outcome unknown; reconcile", ["prepare", "stage", "run", "cleanup"]),
            (0, 1, 0, 0, 0, 1, "cannot stage the brief", ["prepare", "stage"]),
            (0, 0, 1, 0, 0, 1, "LAUNCH NOT STARTED req", ["prepare", "stage", "run", "cleanup", "conclude"]),
            (0, 0, 6, 0, 0, 6, "reconcile reservation req", ["prepare", "stage", "run", "cleanup"]),
            (0, 0, 1, 0, 6, 6, "not-launched conclusion is not confirmed", ["prepare", "stage", "run", "cleanup", "conclude"]),
            (0, 0, 1, 0, 1, 4, "LAUNCH UNKNOWN req", ["prepare", "stage", "run", "cleanup", "conclude"]),
            (0, 0, 0, 1, 0, 4, "reservation req remains dispatched", ["prepare", "stage", "run", "start"]),
            (0, 0, 0, 255, 0, 4, "reservation req remains dispatched", ["prepare", "stage", "run", "start"]),
            # ludics#1023: only the proven pre-start status concludes; 2 or 143 is not proven.
            (0, 0, 0, farside.LAUNCH_NOT_STARTED, 0, 1, "LAUNCH NOT STARTED req", ["prepare", "stage", "run", "start", "conclude"]),
            (0, 0, 0, farside.LAUNCH_NOT_STARTED, 1, 4, "LAUNCH UNKNOWN req", ["prepare", "stage", "run", "start", "conclude"]),
            (0, 0, 0, 2, 0, 4, "reservation req remains dispatched", ["prepare", "stage", "run", "start"]),
            (0, 0, 0, 143, 0, 4, "reservation req remains dispatched", ["prepare", "stage", "run", "start"]),
        ]
        for reserve_rc, stage_rc, gate_rc, start_rc, conclude_rc, want, verdict, expected in cases:
            events: list[str] = []

            def run(*args: object, **kwargs: object) -> Done:
                script = str(args[2])
                if script.endswith(farside.LAUNCH_PREPARE):
                    events.append("prepare")
                    return Done(0, "notice: reused\n/checkout\n")
                if script.endswith(farside.LAUNCH_DROP_BRIEF):
                    events.append("cleanup")
                    return Done(0, "")
                events.append("start")
                self.assertIn('worktree path changed after reservation', script)
                self.assertIn('launch_revalidation=1\n', script)
                self.assertIn(farside.LAUNCH_STANDING_WORKTREE + "} >&2\n", script)
                self.assertTrue(script.endswith(farside.LAUNCH_STANDING_START), "the standing start phase")
                return Done(start_rc, "")

            def stage(*args: object) -> Done:
                events.append("stage")
                return Done(stage_rc, "")

            def worker(_cfg: object, args: list[str], payload: dict[str, Any], *, verb: str) -> int:
                events.append(args[1])
                self.assertEqual(verb, "LAUNCH")
                if args[1] == "run":
                    self.assertEqual(payload["checkout"], "/checkout")
                    return reserve_rc
                self.assertEqual(payload["request_id"], "req")
                self.assertEqual(payload["verdict"], "not-launched")
                return conclude_rc

            with tempfile.NamedTemporaryFile(mode="w+", suffix=".json") as payload:
                json.dump({"request_id": "req", "standing": True, "kind": "correctness", "execution_host": "box", "repository": "o/r"}, payload)
                payload.flush()
                output = io.StringIO()
                with (self.subTest(expected=expected, verdict=verdict),
                      patch.object(workers, "anchor_gate", side_effect=[0, 0, gate_rc]),
                      patch.object(workers, "base_check", return_value=gate.Read(0)),
                      patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
                      patch.object(workers, "run_on", side_effect=run),
                      patch.object(workers, "put_file", side_effect=stage),
                      patch.object(workers.tiprun, "fleet_worker", side_effect=worker),
                      contextlib.redirect_stdout(output)):
                    self.assertEqual(workers.cmd_launch(cfg, ["local", "w", "--target-repo", "o/r", "--kind", "codex",
                                                              "--cwd", "/checkout", "--brief", payload.name,
                                                              "--standing", payload.name]), want)
                    self.assertEqual(events, expected)
                    self.assertIn(verdict, output.getvalue())
                    if want == 4:
                        self.assertNotIn("LAUNCH REFUSED", output.getvalue())

    def test_a_triage_owners_launch_keeps_its_halt_gates_pinned(self) -> None:
        """--triage-halt (waveprep.py's THE TRIAGE OWNER): --force admits the red base, and the three
        halt gates stay, each admitting only the appointment's halt (lease.py's ANCHOR_GATE); a launch
        admitted on the red-base override starts only while that halt stands (strict)."""
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        base = ["local", "w", "--target-repo", "o/r", "--kind", "codex", "--cwd", "/checkout"]
        appointment = {"request_id": "req", "standing": True, "kind": "correctness", "execution_host": "box", "repository": "o/r",
                       "worker": "w", "triage_reason": "red", "triage_boxes": ["box"], "triage_halt": "h1"}
        with tempfile.NamedTemporaryFile(mode="w+", suffix=".json") as other:
            json.dump({**appointment, "worker": "w2"}, other)
            other.flush()
            for extra in (["--triage-halt", "h1"], ["--force", "--triage-halt", "h1"],
                          ["--allow-red-base", "red", "--triage-halt", "h1"], ["--force", "--allow-red-base", "red", "--triage-halt", " "],
                          ["--force", "--allow-red-base", "red", "--triage-halt", "h1"],  # no --standing: the registry would never see it
                          ["--force", "--allow-red-base", "red", "--triage-halt", "h1", "--standing", other.name]):  # another's
                with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit) as caught:
                    workers.cmd_launch(cfg, [*base, "--brief", "/dev/null", *extra])
                self.assertEqual(caught.exception.rc, 2)

        def far(*args: object, **kwargs: object) -> Done:
            return Done(0, "notice: reused\n/checkout\n" if str(args[2]).endswith(farside.LAUNCH_PREPARE) else "")

        pinned = ["--force", "--allow-red-base", "red", "--triage-halt", "h1"]
        cases = (  # extra, payload, the pinned reason, overridden, halt force, pin, strict
            (pinned, appointment, "red", True, False, "h1", True),
            (pinned, appointment, "red", False, False, "h1", False),  # a green base: no override to hold to
            (pinned, appointment, "", False, False, "h1", False),  # the halt ended: no override at all
            (["--force", "--allow-red-base", "red"], {k: v for k, v in appointment.items() if not k.startswith("triage")},
             None, True, True, "", False))
        for extra, request, standing, overridden, halt_force, pin, strict in cases:
            with (tempfile.NamedTemporaryFile(mode="w+", suffix=".json") as payload, self.subTest(extra=extra, standing=standing),
                  patch.object(workers, "anchor_gate", side_effect=[0, 0, 1]) as anchor,
                  patch.object(workers, "base_check", return_value=gate.Read(0, overridden=overridden)) as base_check,
                  patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
                  patch.object(workers, "run_on", side_effect=far),
                  patch.object(workers, "put_file", return_value=Done(0, "")),
                  patch.object(workers.tiprun, "fleet_worker", return_value=0),
                  patch.object(workers, "pinned_red_reason", return_value=standing) as pinned_red,
                  contextlib.redirect_stdout(io.StringIO())):
                json.dump(request, payload)
                payload.flush()
                workers.cmd_launch(cfg, [*base, "--brief", payload.name, "--standing", payload.name, *extra])
                self.assertEqual([(c.args[3], c.kwargs["triage_halt"]) for c in anchor.call_args_list], [(halt_force, pin)] * 3)
                self.assertEqual([c.kwargs.get("strict", False) for c in anchor.call_args_list], [False, strict, strict])
                self.assertTrue(base_check.call_args.args[3], "the red base's --force stands either way")
                self.assertEqual(base_check.call_args.args[4], "red" if standing is None else standing)
                self.assertEqual(pinned_red.call_count, 1 if pin else 0)

    def test_a_halt_lifted_after_the_owners_reservation_starts_nothing(self) -> None:
        """The race the strict gate closes, through the real base read (gate.base_read over a fake
        checker that reads red): the triage's halt is lifted once the standing reservation is taken,
        so the launch admitted on its red-base override starts nothing and concludes not-launched.
        With the halt still standing the same launch starts (the control)."""
        checkout = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        cfg = load_config(os.path.join(checkout, "issue-wave", "scripts", "fleet-worker.sh"), {"FLEET_LOCAL_BOX": "box"}, host="box")
        appointment = {"request_id": "req", "standing": True, "kind": "correctness", "execution_host": "box", "repository": "o/r",
                       "worker": "w", "triage_reason": "red", "triage_boxes": ["box"], "triage_halt": "h1"}
        for lift, want_events in ((True, ["run", "conclude"]), (False, ["run", "start"])):
            halt = {"standing": True}
            events: list[str] = []

            def anchor(_cfg: object, _verb: str, _label: str, force: bool, lost: object = None, repo: str = "",
                       triage_halt: str = "", strict: bool = False, cotenancy: bool = False) -> int:
                self.assertTrue(cotenancy, "every launch gate applies THE ONE-MACHINE RULE (lease.py)")
                # lease.py's ANCHOR_GATE, for a pinned caller: its own halt admits; none admits unless strict.
                return 1 if not force and not halt["standing"] and triage_halt and strict else 0

            def far(*args: object, **kwargs: object) -> Done:
                script = str(args[2])
                if script.endswith(farside.LAUNCH_PREPARE):
                    return Done(0, "notice: reused\n/checkout\n")
                if not script.endswith(farside.LAUNCH_DROP_BRIEF):
                    events.append("start")
                return Done(0, "")

            def worker(_cfg: object, args: list[str], payload: dict[str, Any], *, verb: str) -> int:
                events.append(args[1])
                if args[1] == "run" and lift:
                    halt["standing"] = False  # resume-launches, right after the reservation
                if args[1] == "conclude":
                    self.assertEqual(payload["verdict"], "not-launched")
                return 0

            with (tempfile.NamedTemporaryFile(mode="w+", suffix=".json") as payload, self.subTest(lift=lift),
                  patch.object(workers, "anchor_gate", side_effect=anchor),
                  patch.object(workers, "pinned_red_reason", return_value="red"),
                  patch.object(gate, "integration_records", return_value="[]"),
                  patch.object(gate, "checker_read", return_value=(1, None, "red at the tip")) as checker,
                  patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
                  patch.object(workers, "run_on", side_effect=far),
                  patch.object(workers, "put_file", return_value=Done(0, "")),
                  patch.object(workers.tiprun, "fleet_worker", side_effect=worker),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as said):
                json.dump(appointment, payload)
                payload.flush()
                workers.cmd_launch(cfg, ["local", "w", "--target-repo", "o/r", "--kind", "codex", "--cwd", "/checkout",
                                         "--brief", payload.name, "--standing", payload.name,
                                         "--force", "--allow-red-base", "red", "--triage-halt", "h1"])
                checker.assert_called_once()
                self.assertIn("BASE TRIAGE OVERRIDE", said.getvalue(), "the real base read admitted the red on the override")
                self.assertEqual(events, want_events)

    def structured_launch(self, preparation: str, result_path: str, unwritable: bool = False) -> tuple[int, str, list[str]]:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        events: list[str] = []
        result = json.dumps(dict(worker="w", host="box", session="sid", worktree="/checkout"))

        def run(*args: object, **kwargs: object) -> Done:
            script = str(args[2])
            self.assertTrue(kwargs.get("capture"))
            if farside.LAUNCH_STANDING_START in script:
                events.append("start")
                if unwritable:  # a directory in the way refuses the write, even root's
                    os.mkdir(result_path)
                return Done(0, result)
            events.append("prepare")
            return Done(0, preparation)

        def stage(*args: object) -> Done:
            events.append("stage")
            return Done(0, "")

        def worker(_cfg: object, args: list[str], payload: dict[str, Any], *, verb: str) -> int:
            events.append(args[1])
            self.assertEqual(args, ["execution", "run"], "unknown outcomes never conclude a reservation")
            self.assertEqual(payload["checkout"], "/checkout")
            return 0

        with tempfile.NamedTemporaryFile(mode="w+", suffix=".json") as payload:
            json.dump(dict(request_id="req", standing=True, kind="correctness", execution_host="box", repository="o/r"), payload)
            payload.flush()
            output = io.StringIO()
            with (patch.object(workers, "anchor_gate", return_value=0),
                  patch.object(workers, "base_check", return_value=gate.Read(0)),
                  patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
                  patch.object(workers, "run_on", side_effect=run),
                  patch.object(workers, "put_file", side_effect=stage),
                  patch.object(workers.tiprun, "fleet_worker", side_effect=worker),
                  contextlib.redirect_stdout(output)):
                rc = workers.cmd_launch(cfg, ["local", "w", "--target-repo", "o/r", "--kind", "codex",
                                              "--cwd", "/checkout", "--brief", payload.name, "--standing", payload.name,
                                              "--result-file", result_path])
            return rc, output.getvalue(), events

    def test_invalid_structured_preparation_never_dispatches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "result.json")
            for preparation in ("/checkout\n", "[]", "{}", '{"worktree":"relative"}', '{"worktree":42}'):
                with self.subTest(preparation=preparation):
                    rc, output, events = self.structured_launch(preparation, path)
                    self.assertEqual(rc, 4)
                    self.assertIn("preparation did not return a structured checkout", output)
                    self.assertEqual(events, ["prepare"])
                    self.assertFalse(os.path.exists(path))

    def test_unwritable_result_after_start_keeps_the_reservation_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            rc, output, events = self.structured_launch('{"worktree":"/checkout"}', os.path.join(directory, "r"), unwritable=True)
            self.assertEqual(rc, 4)
            self.assertIn("cannot write structured result; inspect status before retrying", output)
            self.assertEqual(events, ["prepare", "stage", "run", "start"])

    def test_only_the_standing_refusals_exit_not_started(self) -> None:
        # The no-standing script and preparation keep every refusal at exit 1.
        self.assertEqual(farside.LAUNCH, farside.LAUNCH_WORKTREE + farside.LAUNCH_START)
        for text in (farside.LAUNCH, farside.LAUNCH_PREPARE):
            self.assertNotIn(f"exit {farside.LAUNCH_NOT_STARTED}", text)
        # The standing texts differ from the originals in exactly the one refuse() exit each.
        for original, standing in ((farside.LAUNCH_WORKTREE, farside.LAUNCH_STANDING_WORKTREE),
                                   (farside.LAUNCH_START, farside.LAUNCH_STANDING_START)):
            changed = [(a, b) for a, b in zip(original.split("\n"), standing.split("\n")) if a != b]
            self.assertEqual(len(original.split("\n")), len(standing.split("\n")))
            self.assertEqual(len(changed), 1)
            self.assertIn("refuse() {", changed[0][0])
            self.assertEqual(changed[0][1], changed[0][0].replace("; exit 1; }", f"; exit {farside.LAUNCH_NOT_STARTED}; }}"))
        # run.sh-started (tm_worker's 2) is not proven: it keeps its plain exit 1.
        self.assertIn("run.sh had started", farside.LAUNCH_STANDING_START)
        started = next(line for line in farside.LAUNCH_STANDING_START.split("\n") if "run.sh had started" in line)
        self.assertTrue(started.endswith("; exit 1"), started)

    def test_a_changed_refuse_definition_fails_closed(self) -> None:
        for text in ("no definition here\n", 'refuse() { echo x; exit 2; }\n',
                     'refuse() { echo a; exit 1; }\nrefuse() { echo b; exit 1; }\n'):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                farside._proven_refusals(text)  # pyright: ignore[reportPrivateUsage]

    def test_payload_rejects_wrong_host_repo_and_nonstanding_before_launch(self) -> None:
        good = {"standing": True, "kind": "correctness", "execution_host": "box", "repository": "o/r"}
        for change in ({"standing": False}, {"kind": "measurement"}, {"execution_host": "other"}, {"repository": "o/other"}):
            with tempfile.NamedTemporaryFile(mode="w+", suffix=".json") as payload:
                json.dump(good | change, payload)
                payload.flush()
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(cli.Exit):
                    workers.standing_request(payload.name, "box", "o/r")

    def test_launch_status_distinguishes_pre_start_reserved_started_and_uncertain(self) -> None:
        """ludics#1290: launch --status proves pre-start lease loss and never claims it after reservation or start."""
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        cases = [
            # gates, reserve_rc, start_rc, conclude_rc, want_rc, want_outcome
            ([6], 0, 0, 0, 6, "pre-start"),
            ([0, 6], 0, 0, 0, 6, "pre-start"),
            ([0, 0], 6, 0, 0, 6, "pre-start"),
            ([0, 0], 1, 0, 0, 1, "uncertain"),
            ([0, 0], 4, 0, 0, 4, "uncertain"),
            ([0, 0, 6], 0, 0, 0, 6, "reserved"),
            ([0, 0, 1], 0, 0, 6, 6, "reserved"),
            ([0, 0, 1], 0, 0, 0, 1, "not-started"),
            ([0, 0, 0], 0, farside.LAUNCH_NOT_STARTED, 6, 6, "reserved"),
            ([0, 0, 0], 0, farside.LAUNCH_NOT_STARTED, 0, 1, "not-started"),
            ([0, 0, 0], 0, 0, 0, 0, "started"),
            ([0, 0, 0], 0, 2, 0, 4, "uncertain"),
        ]
        for gates, reserve_rc, start_rc, conclude_rc, want_rc, want_outcome in cases:
            def run(*args: object, start_rc: int = start_rc, **kwargs: object) -> Done:
                script = str(args[2])
                if script.endswith(farside.LAUNCH_PREPARE):
                    return Done(0, "/checkout\n")
                if script.endswith(farside.LAUNCH_DROP_BRIEF):
                    return Done(0, "")
                return Done(start_rc, "")

            def worker(_cfg: object, args: list[str], _payload: dict[str, Any], *, verb: str,
                       reserve_rc: int = reserve_rc, conclude_rc: int = conclude_rc) -> int:
                return reserve_rc if args[1] == "run" else conclude_rc

            with tempfile.TemporaryDirectory() as d:
                payload = os.path.join(d, "standing.json")
                status_file = os.path.join(d, "status.json")
                with open(payload, "w", encoding="utf-8") as f:
                    json.dump({"request_id": "req", "standing": True, "kind": "correctness",
                               "execution_host": "box", "repository": "o/r"}, f)
                with (self.subTest(gates=gates, reserve_rc=reserve_rc, start_rc=start_rc, conclude_rc=conclude_rc),
                      patch.object(workers, "anchor_gate", side_effect=gates),
                      patch.object(workers, "base_check", return_value=gate.Read(0)),
                      patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
                      patch.object(workers, "run_on", side_effect=run),
                      patch.object(workers, "put_file", return_value=Done(0, "")),
                      patch.object(workers.tiprun, "fleet_worker", side_effect=worker),
                      contextlib.redirect_stdout(io.StringIO())):
                    rc = workers.cmd_launch(cfg, ["local", "w", "--target-repo", "o/r", "--kind", "codex",
                                                  "--cwd", "/checkout", "--brief", payload,
                                                  "--standing", payload, "--status", status_file])
                self.assertEqual(rc, want_rc)
                read = workers.read_launch_status(status_file, want_rc, "box", "w")
                self.assertIsNotNone(read)
                assert read is not None
                self.assertEqual(read["outcome"], want_outcome)

    def test_launch_status_usage_guards_and_unwritable_note(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        with tempfile.TemporaryDirectory() as d:
            brief = os.path.join(d, "brief.md")
            open(brief, "w", encoding="utf-8").close()
            hard, link, payload = (os.path.join(d, name) for name in ("hard.md", "link.json", "standing.json"))
            os.link(brief, hard)
            os.symlink(os.path.join(d, "target.json"), link)
            with open(payload, "w", encoding="utf-8") as f:
                json.dump({"standing": True, "kind": "correctness", "execution_host": "box", "repository": "o/r"}, f)
            for extra, why in (
                (["--status"], "--status <local path> required"),
                (["--status", "--no-cross"], "--status <local path> required"),
                (["--status", os.path.join(d, "a"), "--status", os.path.join(d, "b")], "at most once"),
                (["--status", brief], "names a file of its own"),
                (["--result-file", os.path.join(d, "r"), "--status", os.path.join(d, "r")], "names a file of its own"),
                # THE OUTPUT RULE (outputs.py) on a single launch, with either option alone.
                (["--result-file", brief], "launch: --result-file names a file of its own"),
                (["--result-file", hard], "launch: --result-file names a file of its own"),
                (["--result-file", payload, "--standing", payload], "launch: --result-file names a file of its own"),
                (["--result-file", link], "launch: --result-file names a new file or a regular one"),
                (["--status", link], "launch: --status names a new file or a regular one"),
                (["--status", d], "launch: --status names a new file or a regular one"),
                (["--status", os.path.join(d, "no", "s.json")], "launch: --status is written only into an existing directory"),
            ):
                stderr = io.StringIO()
                with self.subTest(extra=extra), contextlib.redirect_stderr(stderr), self.assertRaises(cli.Exit) as caught:
                    workers.cmd_launch(cfg, ["local", "w", "--target-repo", "o/r", "--kind", "codex",
                                             "--cwd", "/checkout", "--brief", brief, *extra])
                self.assertEqual(caught.exception.rc, 2)
                self.assertIn(why, caught.exception.message)
            # A status path unwritable by the time it is written (a directory made there) emits a NOTE
            # and preserves the exit status.
            stderr = io.StringIO()
            status_file = os.path.join(d, "status.json")

            def lost(*_args: object, **_kwargs: object) -> int:
                os.mkdir(status_file)
                return 6

            with (patch.object(workers, "anchor_gate", side_effect=lost),
                  contextlib.redirect_stdout(io.StringIO()),
                  contextlib.redirect_stderr(stderr)):
                rc = workers.cmd_launch(cfg, ["local", "w", "--target-repo", "o/r", "--kind", "codex",
                                              "--cwd", "/checkout", "--brief", brief, "--status", status_file])
            self.assertEqual(rc, 6)
            self.assertIn("LAUNCH STATUS NOTE box/w:", stderr.getvalue())
            # Fail-closed reader rejects wrong exit, host, worker, outcome, or a missing key; it ignores one it does not know.
            good_path = os.path.join(d, "good.json")
            workers.write_launch_status(good_path, 6, "box", "w", "pre-start")
            self.assertIsNotNone(workers.read_launch_status(good_path, 6, "box", "w"))
            self.assertIsNone(workers.read_launch_status(good_path, 1, "box", "w"))
            self.assertIsNone(workers.read_launch_status(good_path, 6, "other", "w"))
            self.assertIsNone(workers.read_launch_status(good_path, 6, "box", "other"))
            with open(good_path, "w", encoding="utf-8") as f:
                json.dump({"exit": 6, "host": "box", "worker": "w", "outcome": "pre-start", "extra": 1}, f)
            read = workers.read_launch_status(good_path, 6, "box", "w")
            self.assertEqual(read and read["outcome"], "pre-start", "a field a newer launch writes (ludics#2114)")
            for bad in ({"exit": 6, "host": "box", "outcome": "pre-start", "extra": 1},
                        {"exit": 6, "host": "box", "worker": "w", "outcome": "new-outcome", "extra": 1}):
                with self.subTest(bad=bad):
                    with open(good_path, "w", encoding="utf-8") as f:
                        json.dump(bad, f)
                    self.assertIsNone(workers.read_launch_status(good_path, 6, "box", "w"))


def admit(*_args: object) -> gate.Read:
    return gate.Read(0)


def refuse(*_args: object) -> gate.Read:
    return gate.Read(1)


class LaunchBatch(unittest.TestCase):
    """workers.py's THE BATCH (#872): one lease read, one preflight per box, one fetch per base and
    one base-gate read for N launches, or one refusal for the whole batch."""

    SHA = "a" * 40

    def setUp(self) -> None:
        self.cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box", "FLEET_GATE_REREAD_INTERVAL": "0"}, host="box")
        self.dir = tempfile.mkdtemp(prefix="batch-test.")
        self.addCleanup(shutil.rmtree, self.dir)
        self.brief = os.path.join(self.dir, "brief.md")
        Path(self.brief).write_text("the brief\n", encoding="utf-8")
        self.link = os.path.join(self.dir, "brief-link.md")  # a hard link to the brief: another name, the same file
        os.link(self.brief, self.link)
        self.symlink = os.path.join(self.dir, "plain.json")  # an ASCII name, a link to a fresh one
        os.symlink(os.path.join(self.dir, "target.json"), self.symlink)
        os.makedirs(os.path.join(self.dir, "b", "c"))
        self.dirlink = os.path.join(self.dir, "link")  # link/.. is b, as the filesystem traverses it
        os.symlink(os.path.join(self.dir, "b", "c"), self.dirlink)
        os.makedirs(os.path.join(self.dir, "reports"))
        self.stale = os.path.join(self.dir, "latest")
        os.symlink(os.path.join(self.dir, "gone-worktree", "..", "reports"), self.stale)
        self.events: list[str] = []
        self.contacts: list[str] = []  # the anchor and the preflight, asked
        self.preflight_said = "PREFLIGHT OK skills=x"
        self.modes: list[str] = []  # each start's plan_only word (PLAN ONLY)
        self.passed: list[list[str]] = []  # and its CLI args

    def spec(self, name: str, *extra: str, box: str = "local") -> list[str]:
        return [box, name, "--target-repo", "o/r", "--kind", "claude", "--brief", self.brief,
                "--repo", "/repo", "--branch", f"claude/{name}", "--base", "origin/main",
                "--status", self.status(name), *extra]

    def status(self, name: str) -> str:
        return os.path.join(self.dir, f"{name}.status.json")

    def batch(self, *specs: list[str]) -> str:
        path = os.path.join(self.dir, "batch.json")
        Path(path).write_text(json.dumps(list(specs)), encoding="utf-8")
        return path

    def far(self, pins: dict[str, str] | None = None) -> Any:
        def run(*args: object, **kwargs: object) -> Done:
            script, (given, extra) = str(args[2]), sent(cast(list[str], args[3]))
            if script.endswith(farside.LAUNCH_FETCH):
                self.events.append("fetch")
                return Done(0, (pins or {}).get(given["base"], self.SHA) + "\n")
            self.assertTrue(script.endswith(farside.LAUNCH), "the start, past the gate")
            self.events.append(f"start {given['name']}")
            self.modes.append(given["plan_only"])
            self.passed.append(extra)
            return Done(0, "")
        return run

    def launch(self, args: list[str], base: Any, pins: dict[str, str] | None = None,
               preflight_rc: int = 0) -> tuple[int, str, str, Any, Any, Any]:
        out, said = io.StringIO(), io.StringIO()
        def anchor_gate(*_args: object, **_kwargs: object) -> int:
            self.contacts.append("anchor")
            return 0

        def run_preflight(*_args: object, **_kwargs: object) -> Done:
            self.contacts.append("preflight")
            return Done(preflight_rc, self.preflight_said)

        with (patch.object(workers, "anchor_gate", side_effect=anchor_gate) as anchor,
              patch.object(workers, "base_check", side_effect=base) as base_check,
              patch.object(workers, "run_preflight", side_effect=run_preflight) as preflight,
              patch.object(workers, "run_on", side_effect=self.far(pins)),
              patch.object(workers, "put_file", return_value=Done(0, "")),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(said)):
            rc = workers.cmd_launch(self.cfg, args)
        return rc, out.getvalue(), said.getvalue(), anchor, base_check, preflight

    def outcome(self, name: str) -> tuple[int, str]:
        with open(self.status(name), encoding="utf-8") as f:
            status = json.load(f)
        return status["exit"], status["outcome"]

    def test_n_launches_take_one_lease_read_one_preflight_one_fetch_and_one_gate_read(self) -> None:
        names = ("w1", "w2", "w3")
        # ``local`` and the local box's own name are one box: one preflight and one fetch for both.
        boxes = ("local", "box", "local")
        rc, _, said, anchor, base_check, preflight = self.launch(
            ["--batch", self.batch(*(self.spec(n, box=b) for n, b in zip(names, boxes)))], admit)
        self.assertEqual(rc, 0)
        self.assertEqual(base_check.call_count, 1, "one base-gate read for the batch")
        self.assertEqual(base_check.call_args.args[1:3], ("o/r", "main"))
        self.assertEqual(base_check.call_args.args[5], self.SHA, "read against the one commit the fetch pinned")
        self.assertEqual(preflight.call_count, 1, "one preflight for the box")
        self.assertEqual(self.events, ["fetch", *(f"start {n}" for n in names)])
        # One lease-and-halt read for the batch, then each launch's own fence before its writes.
        self.assertEqual(anchor.call_count, 1 + len(names))
        self.assertTrue(anchor.call_args_list[0].args[2].startswith("batch[local/w1 box/w2 local/w3]"))
        self.assertIn("LAUNCH BATCH batch[local/w1 box/w2 local/w3]: 3 of 3 started on one base verdict", said)
        for name in names:
            self.assertEqual(self.outcome(name), (0, "started"))
        # The contrast: the same launches one by one read the gate and the preflight once each.
        self.events.clear()
        reads = preflights = 0
        for name in names:
            rc, _, _, _, base_check, preflight = self.launch(self.spec(name), admit)
            self.assertEqual(rc, 0)
            reads, preflights = reads + base_check.call_count, preflights + preflight.call_count
        self.assertEqual((reads, preflights), (3, 3))

    def test_the_status_carries_what_codex_said_of_its_login(self) -> None:
        """ludics#2446: a field of its own, absent where no preflight of this launch passed."""
        self.preflight_said = f"PREFLIGHT OK skills=x\n{farside.CODEX_LINE}ended: why\n"
        for preflight_rc, want in ((0, "ended"), (1, None)):
            with self.subTest(preflight_rc=preflight_rc):
                rc = self.launch(self.spec("w1"), admit, preflight_rc=preflight_rc)[0]
                read = workers.read_launch_status(self.status("w1"), rc, "box", "w1")
                assert read is not None
                self.assertEqual((rc, read.get("codex_login")), (preflight_rc, want))

    def test_a_refused_gate_refuses_the_batch_once_and_starts_nothing(self) -> None:
        """Through the real base read (gate.base_read over a checker that reads red at the tip)."""
        checkout = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        self.cfg = load_config(os.path.join(checkout, "issue-wave", "scripts", "fleet-worker.sh"), {"FLEET_LOCAL_BOX": "box"},
                               host="box")
        with (patch.object(gate, "integration_records", return_value=""),
              patch.object(gate, "checker_read", return_value=(1, None, "o/r main: red at the tip")) as checker):
            rc, out, said, _, _, _ = self.launch(["--batch", self.batch(self.spec("w1"), self.spec("w2"))], gate.base_check)
        self.assertEqual(rc, 1)
        checker.assert_called_once()
        self.assertEqual(said.count("BASE REFUSED"), 1, said)
        self.assertEqual(out.count("LAUNCH BATCH REFUSED"), 1, out)
        self.assertIn("LAUNCH BATCH REFUSED batch[local/w1 local/w2]: nothing launched (exit 1)", out)
        self.assertNotIn("LAUNCH REFUSED", out)
        self.assertEqual(self.events, ["fetch"], "nothing of any launch started")
        self.assertEqual([self.outcome(n) for n in ("w1", "w2")], [(1, "pre-start")] * 2)

    def test_a_refused_batch_writes_each_status_at_its_resolved_destination(self) -> None:
        """An output under a symbolically linked directory (link -> b/c) is resolved once, and the
        status writer is given that destination: the refused batch's pre-start record is in b/c."""
        through_link = [*self.spec("w1")[:-2], "--status", os.path.join(self.dirlink, "w1.json")]
        rc, out, _, _, base_check, _ = self.launch(["--batch", self.batch(through_link, self.spec("w2"))], admit, preflight_rc=1)
        self.assertEqual((rc, base_check.call_count), (1, 0))
        self.assertIn("LAUNCH BATCH REFUSED", out)
        with open(os.path.join(self.dir, "b", "c", "w1.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"exit": 1, "host": "box", "worker": "w1", "outcome": "pre-start"})
        self.assertEqual(self.outcome("w2"), (1, "pre-start"))

    def test_a_refused_preflight_or_two_bases_refuse_the_batch_before_the_gate(self) -> None:
        rc, out, _, _, base_check, _ = self.launch(["--batch", self.batch(self.spec("w1"), self.spec("w2"))],
                                                   admit, preflight_rc=1)
        self.assertEqual((rc, base_check.call_count, self.events), (1, 0, []))
        self.assertEqual(out.count("LAUNCH BATCH REFUSED"), 1)
        self.assertEqual([self.outcome(n) for n in ("w1", "w2")], [(1, "pre-start")] * 2)
        rc, out, _, _, base_check, _ = self.launch(
            ["--batch", self.batch(self.spec("w1"), self.spec("w2", "--base", "origin/next", "--base-branch", "main"))],
            admit, pins={"origin/next": "b" * 40})
        self.assertEqual((rc, base_check.call_count), (1, 0))
        self.assertIn("resolve to different commits", out)
        self.assertEqual(self.events, ["fetch", "fetch"])

    def test_a_batch_that_one_verdict_cannot_judge_is_a_usage_error_before_anything_is_read(self) -> None:
        shared = "share --target-repo, --base-branch"
        cases = (  # the second launch, and the refusal's words
            (self.spec("w2", "--target-repo", "o/other"), shared),
            (self.spec("w2", "--base-branch", "next"), shared),
            (self.spec("W1"), "names one worker twice"),
            (self.spec("w1", box="box"), "names one worker twice"),
            (self.spec("w2", "--wait", "60"), "in a batch --wait is the batch's"),
            (self.spec("w2", "--force"), "launches alone, never in a batch"),
            (self.spec("w2", "--allow-red-base", "red"), "launches alone, never in a batch"),
            ([w for w in self.spec("w2") if w not in ("--target-repo", "o/r")], "--target-repo <owner/repo> required"),
            ([*self.spec("w2"), "--base-branch", "-x"], "invalid --base-branch"),
            ([*self.spec("w2")[:-2], "--status", self.status("W1")], "names a file of its own"),
            ([*self.spec("w2"), "--result-file", self.link], "names a file of its own"),
            # A missing directory a launch's own staging could create under another spelling, and a
            # final symbolic link the status writer would replace rather than follow.
            ([*self.spec("w2"), "--result-file", os.path.join(self.dir, "INCOMING", "w2.json")], "written only into an existing directory"),
            ([*self.spec("w2")[:-2], "--status", self.symlink], "never a symbolic link"),
            # A stale worktree link (latest -> <removed worktree>/../reports): realpath would skip the
            # missing component and land in reports; the supplied spelling does not stat.
            ([*self.spec("w2")[:-2], "--status", os.path.join(self.stale, "w2.json")], "written only into an existing directory"),
            ([*self.spec("w2"), "--result-file", self.status("w1")], "names a file of its own"),
            ([*self.spec("w2"), "--result-file", os.path.join(self.dir, "batch.json")], "names a file of its own"),
        )
        for second, words in cases:
            with self.subTest(words=words, second=second[-4:]), self.assertRaises(cli.Exit) as caught:
                self.launch(["--batch", self.batch(self.spec("w1"), second)], admit)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn(words, str(caught.exception))
            self.assertEqual((self.events, self.contacts), ([], []), "nothing asked of a box or the anchor")
        # RECOGNISED FORMS (closed): an output basename outside [A-Za-z0-9._-] is refused at the
        # charset, so no Unicode spelling pair (NFC/NFD, or a case and normalization pair such as
        # U+0390 against U+03AA U+0301, one file on case-insensitive APFS) is ever compared.
        for first, second in (("caf\u00e9.json", "cafe\u0301.json"), ("\u0390.json", "\u03aa\u0301.json")):
            with self.subTest(first=first), self.assertRaises(cli.Exit) as caught:
                self.launch(["--batch", self.batch(self.spec("w1", "--result-file", os.path.join(self.dir, first)),
                                                   self.spec("w2", "--result-file", os.path.join(self.dir, second)))], admit)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn("a file name of [A-Za-z0-9._-] only", str(caught.exception))
            self.assertEqual((self.events, self.contacts), ([], []))
        # No '..' in an output path: a writer collapsing it lexically and the filesystem traversing it
        # through a link (link -> b/c) would name two places.
        with self.assertRaises(cli.Exit) as caught:
            self.launch(["--batch", self.batch(self.spec("w1"),
                                               self.spec("w2", "--result-file", os.path.join(self.dirlink, "..", "out.json")))],
                        admit)
        self.assertIn("launch: --batch: local/w2's --result-file takes no '..' in its path", str(caught.exception))
        self.assertEqual((self.events, self.contacts), ([], []))
        for content in ("", "{}", "[]", '[["local"], "w"]', "[[1]]", '[["local", "w\\u0000"]]'):
            Path(os.path.join(self.dir, "batch.json")).write_text(content, encoding="utf-8")
            with self.subTest(content=content), self.assertRaises(cli.Exit) as caught:
                self.launch(["--batch", os.path.join(self.dir, "batch.json")], admit)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn("launch: --batch", str(caught.exception))
        # A later launch's box the transport will not reach is refused before the anchor is asked.
        with self.assertRaises(cli.Exit) as caught:
            self.launch(["--batch", self.batch(self.spec("w1"), ["no-such-box", *self.spec("w2")[1:]])], admit)
        self.assertEqual(caught.exception.rc, 2)
        self.assertIn("is no box of this fleet", str(caught.exception))
        self.assertEqual((self.events, self.contacts), ([], []))

    def test_wait_rereads_a_pending_refusal_and_not_another(self) -> None:
        pending = gate.Read(1, pending=True, why="o/r main: NO VERDICT")
        for wait, reads, want in (([], [pending], 1), (["--wait", "600"], [pending, gate.Read(0)], 0),
                                  (["--wait", "600"], [gate.Read(1, why="red"), gate.Read(0)], 1)):
            self.events.clear()
            with self.subTest(wait=wait, reads=reads):
                rc, _, said, anchor, base_check, _ = self.launch(self.spec("w1", *wait), reads)
                self.assertEqual(rc, want)
                self.assertEqual(base_check.call_count, 2 if want == 0 else 1)
                if want == 0:
                    self.assertIn("LAUNCH WAIT local/w1: o/r main: read 1 refused for now (o/r main: NO VERDICT)", said)
                    self.assertEqual(anchor.call_count, 3, "the first gate, the fence before the pause, the last fence")
        self.events.clear()
        rc, _, _, _, base_check, _ = self.launch(["--batch", self.batch(self.spec("w1"), self.spec("w2")), "--wait", "600"],
                                                 [pending, gate.Read(0)])
        self.assertEqual((rc, base_check.call_count), (0, 2))
        self.assertEqual(self.events, ["fetch", "start w1", "start w2"])

    def test_a_wait_ends_at_a_no_verdict_on_a_tip_past_the_fetched_base(self) -> None:
        """Through the real base read: a NO VERDICT whose tip is the fetched base is waited out; one on
        a tip that moved past it is refused at once (no later verdict is for that base)."""
        checkout = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        self.cfg = load_config(os.path.join(checkout, "issue-wave", "scripts", "fleet-worker.sh"),
                               {"FLEET_LOCAL_BOX": "box", "FLEET_GATE_REREAD_INTERVAL": "0"}, host="box")
        no_verdict, green = (4, None, "o/r main: NO VERDICT"), (0, "[]", "o/r main: GREEN")
        cases = ((self.SHA, "main", [no_verdict, green], 0, 2), ("b" * 40, "main", [no_verdict, green], 1, 1),
                 # A branch may hold braces: the refusal names it literally, after a green or a NO VERDICT.
                 ("b" * 40, "release-{candidate}", [green], 1, 1), ("b" * 40, "release-{candidate}", [no_verdict], 1, 1))
        for tip, branch, reads, want, count in cases:
            self.events.clear()
            with (self.subTest(tip=tip, branch=branch, first=reads[0][0]),
                  patch.object(gate, "integration_records", return_value=""),
                  patch.object(gate, "checker_read", side_effect=reads) as checker,
                  patch.object(gate, "base_checker_read", return_value=tip)):
                rc, _, said, _, _, _ = self.launch(self.spec("w1", "--wait", "600", "--base", f"origin/{branch}"), gate.base_check)
                self.assertEqual((rc, checker.call_count), (want, count))
                if want:
                    self.assertIn(f"o/r {branch} moved or differs from fetched base {self.SHA} (now {tip})", said)
                    self.assertEqual(self.events, ["fetch"])

    def test_a_plan_only_launch_reads_no_gate_and_keeps_every_other_fence(self) -> None:
        """workers.py's PLAN ONLY: against a base that would refuse, the gate alone is not read."""
        rc, _, said, anchor, base_check, preflight = self.launch(self.spec("w1", "--plan-only", "--", "--model", "m"), refuse)
        self.assertEqual((rc, base_check.call_count, anchor.call_count, preflight.call_count), (0, 0, 2, 1))
        self.assertEqual((self.events, self.modes, self.passed), (["fetch", "start w1"], ["1"], [["--model", "m"]]))
        self.assertIn("BASE GATE DEFERRED local/w1: --plan-only; before GO_IMPLEMENT run fleet-worker.sh gate"
                      " --target-repo o/r --base-branch main\n", said)
        self.assertEqual(self.outcome("w1"), (0, "started"))
        # After `--` the word is the CLI's: an ordinary launch, which the same base refuses.
        self.events.clear()
        rc, _, said, _, base_check, _ = self.launch(self.spec("w2", "--", "--plan-only"), refuse)
        self.assertEqual((rc, base_check.call_count, self.events), (1, 1, ["fetch"]))
        self.assertNotIn("DEFERRED", said)
        # A refusal at either fence, or of the box, starts nothing.
        for fences, preflight_rc, want in (([1], 0, []), ([0], 1, []), ([0, 1], 0, ["fetch"])):
            self.events.clear()
            with (self.subTest(fences=fences, preflight_rc=preflight_rc),
                  patch.object(workers, "anchor_gate", side_effect=fences),
                  patch.object(workers, "run_preflight", return_value=Done(preflight_rc, "PREFLIGHT")),
                  patch.object(workers, "run_on", side_effect=self.far()),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(workers.cmd_launch(self.cfg, self.spec("w3", "--plan-only")), 1)
                self.assertEqual(self.events, want)
                self.assertEqual(self.outcome("w3"), (1, "pre-start"))

    def test_plan_only_usage_is_refused_before_anything_is_read(self) -> None:
        no_target = [w for w in self.spec("w1") if w not in ("--target-repo", "o/r")]
        plan = self.spec("w1", "--plan-only")
        cases = (
            ([*plan, "--wait", "60"], "takes no --wait"),
            ([*plan, "--force"], "takes no --wait, --force"),
            ([*plan, "--allow-red-base", "red"], "takes no --wait, --force"),
            ([*plan, "--triage-halt", "h"], "takes no --wait, --force"),
            ([*no_target, "--plan-only"], "--target-repo <owner/repo> required"),
            ([*plan, "--base-branch", "-x"], "invalid --base-branch"),
            ([*plan, "--base", "origin/-x"], "invalid --base-branch"),
            ([plan, self.spec("w2")], "all --plan-only or none"),
            ([plan], "so it takes no --wait"),
        )
        for args, words in cases:
            if isinstance(args[0], list):  # a batch's launches
                args = ["--batch", self.batch(*cast(list[list[str]], args)), *(["--wait", "60"] if len(args) == 1 else [])]
            with self.subTest(words=words, args=args[-3:]), self.assertRaises(cli.Exit) as caught:
                self.launch(cast(list[str], args), admit)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn(words, str(caught.exception))
            self.assertEqual((self.events, self.contacts), ([], []), "nothing asked of a box or the anchor")

    def test_a_plan_only_batch_reads_no_gate_and_may_start_from_several_commits(self) -> None:
        second = self.spec("w2", "--base", "origin/next", "--base-branch", "main", "--plan-only")
        rc, _, said, anchor, base_check, preflight = self.launch(
            ["--batch", self.batch(self.spec("w1", "--plan-only"), second)], refuse, pins={"origin/next": "b" * 40})
        self.assertEqual((rc, base_check.call_count, anchor.call_count, preflight.call_count), (0, 0, 3, 1))
        self.assertEqual((self.events, self.modes), (["fetch", "fetch", "start w1", "start w2"], ["1", "1"]))
        self.assertEqual(said.count("BASE GATE DEFERRED batch[local/w1 local/w2]"), 1, said)
        self.assertIn("2 of 2 started --plan-only, the base gate deferred to GO", said)
        self.assertNotIn("base verdict", said)

    def test_an_admitted_batch_exits_unknown_first_then_the_first_refusal(self) -> None:
        self.assertEqual(workers.batch_exit([0, 0], ["started", "started"]), 0)
        self.assertEqual(workers.batch_exit([0, 1, 6], ["started", "pre-start", "reserved"]), 1)
        self.assertEqual(workers.batch_exit([1, 4, 0], ["pre-start", "uncertain", "started"]), 4)
        # An exit 1 whose start is not proven (the far side failed after run.sh may have started)
        # is unknown by its recorded outcome.
        self.assertEqual(workers.batch_exit([0, 1], ["started", "uncertain"]), 4)
        # Both fences ran before anything started: a known outcome, so the first refusal stands.
        self.assertEqual(workers.batch_exit([1, 4], ["pre-start", "pre-start"]), 1)


class UnstickTally(unittest.TestCase):
    """ludics#1214: an unstick that exited 0 counts its turn on the row (tally.py), and only then."""

    def setUp(self) -> None:
        self.cfg = load_config(SCRIPT, {}, host="h")
        self.dir = tempfile.mkdtemp(prefix="ludics-unstick-tally.")
        self.msg = os.path.join(self.dir, "msg.md")
        with open(self.msg, "w") as f:
            f.write("continue\n")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir)

    def unstick(self, rc: int, *args: str) -> tuple[int, Any]:
        def far(*call: object, **kwargs: object) -> Done:
            return Done(0, "target_repo=o/r\n") if str(call[2]).endswith(farside.RECORD_TARGET) else Done(rc, "")

        with patch.object(workers, "anchor_gate", return_value=0), patch.object(workers, "put_file", return_value=Done(0, "")), \
                patch.object(workers, "run_on", side_effect=far), patch.object(workers, "open_executions", return_value=""), \
                patch.object(workers.tally, "after_unstick") as counted:
            return workers.cmd_unstick(self.cfg, ["box", "w1-42", *args]), counted

    def test_only_an_unstick_that_exited_0_counts_and_its_exit_is_its_own(self) -> None:
        rc, counted = self.unstick(0, "--message", self.msg, "--kill")
        self.assertEqual(rc, 0)
        counted.assert_called_once_with(self.cfg, "box", "w1-42", self.msg, kill=True, interrupt=False)
        rc, counted = self.unstick(0, "--interrupt")
        counted.assert_called_once_with(self.cfg, "box", "w1-42", "", kill=False, interrupt=True)
        for failed in (1, 3):
            rc, counted = self.unstick(failed, "--message", self.msg)
            self.assertEqual(rc, failed)
            counted.assert_not_called()


REFUSED = "Could not resolve hostname box: Name or service not known"


class NotReached(unittest.TestCase):
    """ludics#1528: a name ssh refused is told from a box that does not answer, each verb's exit 4 kept."""

    ASLEEP, UNNAMED = Done(UNREACHABLE, "", past_name=True), Done(UNREACHABLE, "", unresolved=REFUSED)

    def setUp(self) -> None:
        self.cfg = load_config(SCRIPT, {"FLEET_BOXES": "box"}, host="h")

    def verb(self, cmd: Any, args: list[str], *answers: Done) -> tuple[int, list[str], Any]:
        out = io.StringIO()
        with patch.object(workers, "run_on", side_effect=answers), patch.object(workers.time, "sleep") as slept, \
                contextlib.redirect_stdout(out):
            rc = cmd(self.cfg, args)
        return rc, out.getvalue().splitlines(), slept

    def test_status_and_log_give_sshs_reason(self) -> None:
        for cmd, args, label in ((workers.cmd_status, ["box", "w1"], "STATUS"), (workers.cmd_log, ["box", "w1"], "LOG"),
                                  (workers.cmd_log, ["box", "w1", "--last-result"], "LOG"),
                                  (workers.cmd_log, ["box", "w1", "--results-since-message"], "LOG")):
            with self.subTest(label=label, args=args):
                self.assertEqual(self.verb(cmd, args, self.ASLEEP)[:2], (4, [f"{label} UNREACHABLE box/w1"]))
                rc, said, _ = self.verb(cmd, args, self.UNNAMED)
                self.assertEqual((rc, len(said)), (4, 1))
                self.assertTrue(said[0].startswith(f"{label} UNRESOLVED box/w1 (ssh: {REFUSED}; check the name, "), said)
        rc, said, _ = self.verb(workers.cmd_ls, ["box"], self.UNNAMED)
        self.assertEqual((rc, said[0].partition(" (")[0]), (4, "box: unresolved"))

    def test_attach_does_not_retry_a_refused_name_until_one_try_got_past_it(self) -> None:
        rc, said, slept = self.verb(workers.cmd_attach, ["box", "w1"], self.UNNAMED)
        self.assertEqual((rc, len(said), slept.call_count), (4, 1, 0))
        self.assertTrue(said[0].startswith(f"ATTACH UNRESOLVED box/w1 (ssh: {REFUSED}; "), said)
        # A box that does not answer is retried to the end, a minute apart.
        rc, said, slept = self.verb(workers.cmd_attach, ["box", "w1"], *[self.ASLEEP] * 40)
        self.assertEqual((rc, said[-1]), (4, "ATTACH UNREACHABLE box/w1: gave up after 40 attempts"))
        self.assertEqual(slept.call_args_list, [call(60)] * 39)
        # A name that resolved a minute ago went with this host's network: its return ends the attach.
        rc, said, slept = self.verb(workers.cmd_attach, ["box", "w1"], self.ASLEEP, self.UNNAMED, Done(3, ""))
        self.assertEqual((rc, slept.call_count), (3, 2))
        self.assertEqual(said[-1], "attach: box unresolved (attempt 2), retrying in 60s")

    def test_attach_retries_a_refusal_only_after_a_try_ssh_itself_shows_past_the_name(self) -> None:
        down, no = "ssh: connect to host box port 22: Operation timed out", f"ssh: {REFUSED}"
        temporary = "ssh: Could not resolve hostname box: Temporary failure in name resolution"
        for lines, want in (([temporary, no], (4, 1)), ([temporary, down, no], (3, 3)), ([down, no, no], (3, 3))):
            with self.subTest(lines=lines), tempfile.TemporaryDirectory() as tmp:
                ssh = os.path.join(tmp, "ssh")
                Path(ssh).write_text('#!/bin/sh\nd=${0%/*}; n=$(cat "$d/n" 2>/dev/null || echo 1); echo $((n + 1)) > "$d/n"\n'
                                     'line=$(sed -n "${n}p" "$d/lines"); [ -n "$line" ] || exit 3\n'
                                     'printf "%s\\r\\n" "$line" >> "${1#-E}"; exit 255\n')
                os.chmod(ssh, 0o755)
                Path(tmp, "lines").write_text("".join(f"{line}\n" for line in lines))
                with patch.object(workers.time, "sleep") as slept, patch.object(transport, "_ssh", return_value=ssh), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc = workers.cmd_attach(self.cfg, ["box", "w1"])
                self.assertEqual((rc, slept.call_count), want)


class OpenExecutions(unittest.TestCase):
    """ludics#1756: an interrupt's registry read -- the worker's outstanding non-standing records,
    each named; an unread registry is said, never read as none."""

    def setUp(self) -> None:
        self.cfg = load_config(SCRIPT, {}, host="h")

    def held(self, done: Done) -> str:
        with patch("ludics.fleetworker.execution.listing", return_value=done) as read:
            got = workers.open_executions(self.cfg, "w1-42")
        read.assert_called_once_with(self.cfg, None, {"active": True, "compact": True}, timeout=workers.REGISTRY_WAIT)
        return got

    def test_only_the_workers_outstanding_non_standing_records_are_held(self) -> None:
        def rec(rid: str, state: str, worker: str = "w1-42", **request: object) -> dict[str, object]:
            return {"request_id": rid, "state": state,
                    "request": {"worker": worker, "kind": "correctness", "execution_host": "rog", **request}}
        records = [rec("leg", "running"), rec("hold", "reserved", kind="measurement"),
                   rec("done", "concluded"), rec("life", "running", standing=True),
                   rec("other", "running", worker="w1-43"), {"request_id": "odd", "state": "running", "request": "x"}]
        self.assertEqual(self.held(Done(0, json.dumps(records))),
                         "leg (correctness, running, on rog); hold (measurement, reserved, on rog)")
        self.assertEqual(self.held(Done(0, "[]")), "")

    def test_the_read_comes_before_the_leases_last_re_read(self) -> None:
        # The listing can wait on the registry's lock: an adoption meanwhile must still fence the interrupt.
        calls: list[str] = []

        def gate(*_: object, **__: object) -> int:
            calls.append("gate")
            return 0

        def read(*_: object) -> str:
            calls.append("read")
            return ""

        def far(*call: object, **kwargs: object) -> Done:
            calls.append("far")
            return Done(0, "target_repo=o/r\n") if str(call[2]).endswith(farside.RECORD_TARGET) else Done(0, "")

        with patch.object(workers, "anchor_gate", side_effect=gate), patch.object(workers, "open_executions", side_effect=read), \
                patch.object(workers, "run_on", side_effect=far), patch.object(workers.tally, "after_unstick"):
            self.assertEqual(workers.cmd_unstick(self.cfg, ["box", "w1-42", "--interrupt"]), 0)
        self.assertEqual(calls, ["far", "gate", "read", "gate", "far"])

    def test_an_unread_registry_is_said(self) -> None:
        self.assertEqual(self.held(Done(UNREACHABLE, "")), f"?the registry on {self.cfg.anchor} did not answer")
        self.assertEqual(self.held(Done(1, "")), f"?the registry on {self.cfg.anchor} could not be listed (exit 1)")
        self.assertEqual(self.held(Done(0, "not json")), f"?the registry on {self.cfg.anchor} could not be listed (exit 0)")


class OwnHolds(unittest.TestCase):
    """ludics#1756: the gemini interrupt's slot read -- a confirmed hold of the worker's checkout,
    read fail-closed off the box's holders listing."""

    def own(self, listing: str, rc: int = 0, checkout: str = "/w/t") -> tuple[int, str]:
        stub = f"holders_read() {{ printf '%s' {shlex.quote(listing)}; return {rc}; }}\n"
        done = subprocess.run(["/bin/bash", "-s", "--", checkout], input=farside.OWN_HOLDS + stub + 'own_holds "$1"\n',
                              text=True, capture_output=True, check=False)
        return done.returncode, done.stdout

    @staticmethod
    def line(verdict: str = "confirmed", own: object = "/w/t", slot: int = 1) -> str:
        return json.dumps({"event": "held", "slot": slot, "record": {"verdict": verdict, "own_checkout": own, "pid": 7,
                                                                     "taken": "T", "command": "make test"}}) + "\n"

    def test_only_a_confirmed_hold_of_the_checkout_is_read(self) -> None:
        listing = (self.line() + self.line("unconfirmed", slot=2) + self.line(own=None, slot=3) + self.line(own="/w/other", slot=4)
                   + json.dumps({"event": "waiting", "pid": 9}) + "\n" + "a warning on stderr\n" + self.line(own="/w/t/", slot=5))
        self.assertEqual(self.own(listing), (0, "slot 1 (pid 7, taken T, make test)\nslot 5 (pid 7, taken T, make test)\n"))
        self.assertEqual(self.own(""), (0, ""))
        self.assertEqual(self.own(self.line(own="/w/other")), (0, ""))

    def test_the_short_lanes_fields_are_read_past(self) -> None:
        # ludics#1749: a holder record carries `short` and `lane`, a waiter line `short`; neither moves the read.
        lane = json.dumps({"event": "held", "slot": 4, "kind": "cpu", "record": {
            "verdict": "confirmed", "own_checkout": "/w/t", "pid": 8, "taken": "T", "command": "make check",
            "short": True, "lane": True}}) + "\n"
        other = json.dumps({"event": "held", "slot": 2, "record": {
            "verdict": "confirmed", "own_checkout": "/w/other", "pid": 9, "short": False, "lane": False}}) + "\n"
        waiter = json.dumps({"event": "waiting", "pid": 10, "short": True, "unknown": {}}) + "\n"
        self.assertEqual(self.own(other + lane + waiter), (0, "slot 4 (pid 8, taken T, make check)\n"))
        self.assertEqual(self.own(other + waiter), (0, ""))

    def test_a_listing_that_does_not_read_fails(self) -> None:
        self.assertEqual(self.own(self.line() + '{"event": "held", "slot"'), (1, "a listing line is not one JSON object"))
        # A bad line first, then lines that read: the later ones never mask it.
        waiting = json.dumps({"event": "waiting", "pid": 9}) + "\n"
        self.assertEqual(self.own('{"event":"held","slot"\n' + self.line(own="/w/other")), (1, "a listing line is not one JSON object"))
        self.assertEqual(self.own('{"event":"held","slot"\n' + waiting), (1, "a listing line is not one JSON object"))
        self.assertEqual(self.own("[1]\n{1}\n"), (1, "a listing line is not one JSON object"))
        self.assertEqual(self.own("Traceback: boom\n", rc=2), (1, "the listing exited 2: Traceback: boom"))


class WorkerRepoFence(unittest.TestCase):
    """ludics#1459: unstick and close gate on the repository the worker's record names, read before
    anything is staged or sent; a record with none (from before the field) is gated on any lease."""

    def setUp(self) -> None:
        self.cfg = load_config(SCRIPT, {}, host="h")
        self.dir = tempfile.mkdtemp(prefix="ludics-worker-repo.")
        self.msg = os.path.join(self.dir, "msg.md")
        with open(self.msg, "w") as f:
            f.write("continue\n")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir)

    def verb(self, verb: str, record: Done, gate_rc: int = 0) -> tuple[int, str, list[str], Any, Any]:
        """Run unstick or close with the record read answering ``record``: (exit, stdout, the far
        scripts run after the read, the gate mock, the staging mock)."""
        later: list[str] = []
        self.sent: list[list[str]] = []

        def far(*call: object, **kwargs: object) -> Done:
            script = str(call[2])
            if script.endswith(farside.RECORD_TARGET):
                self.assertEqual(sent(cast_args(call[3]))[0]["name"], "w")
                return record
            later.append(script)
            self.sent.append(cast_args(call[3]))
            return Done(0, "")

        out = io.StringIO()
        with (patch.object(workers, "anchor_gate", return_value=gate_rc) as gate,
              patch.object(workers, "put_file", return_value=Done(0, "")) as stage,
              patch.object(workers, "run_on", side_effect=far),
              patch.object(workers.tally, "after_unstick"),
              contextlib.redirect_stdout(out)):
            args = ["box", "w", "--message", self.msg] if verb == "unstick" else ["box", "w"]
            rc = (workers.cmd_unstick if verb == "unstick" else workers.cmd_close)(self.cfg, args)
        return rc, out.getvalue(), later, gate, stage

    def test_the_recorded_repository_is_what_every_gate_is_asked(self) -> None:
        for verb in ("unstick", "close"):
            rc, _, later, gate, _ = self.verb(verb, Done(0, "target_repo=Example/Project\n"))
            self.assertEqual(rc, 0, verb)
            self.assertEqual(gate.call_count, 2 if verb == "unstick" else 1)
            self.assertTrue(all(c.kwargs["repo"] == "example/project" for c in gate.call_args_list), gate.call_args_list)
            self.assertEqual(len(later), 1, verb)
            # The line as read goes to the far side, which compares the record's own under the lock.
            self.assertEqual(sent(self.sent[0])[0]["exp_target"], "target_repo=Example/Project")

    def test_a_record_naming_none_is_gated_on_any_lease(self) -> None:
        for verb in ("unstick", "close"):
            rc, _, _, gate, _ = self.verb(verb, Done(0, ""))
            self.assertEqual(rc, 0, verb)
            self.assertTrue(all(c.kwargs["repo"] == "" for c in gate.call_args_list), gate.call_args_list)
            self.assertEqual(sent(self.sent[0])[0]["exp_target"], "")

    def test_a_gate_refusal_stages_and_sends_nothing(self) -> None:
        for verb in ("unstick", "close"):
            rc, _, later, _, stage = self.verb(verb, Done(0, "target_repo=example/project\n"), gate_rc=1)
            self.assertEqual(rc, 1, verb)
            self.assertEqual(later, [], verb)
            stage.assert_not_called()

    def test_an_unread_or_malformed_record_refuses_after_only_the_any_lease_gate(self) -> None:
        for verb in ("unstick", "close"):
            for record, rc_want, said, gated in ((Done(1, "cannot read /s/workers/w/meta\n"), 1, "the worker's record was not read for its repository -- cannot read /s/workers/w/meta", 1),
                                                 (Done(0, "target_repo=not a repo\n"), 1, "names the repository 'not a repo', not an owner/repo", 1),
                                                 (Done(0, "target_repo=\n"), 1, "names the repository '', not an owner/repo", 1),
                                                 (Done(0, "example/project\n"), 1, "names the repository", 1),
                                                 (Done(255, ""), 4, "UNREACHABLE box/w", 1)):
                rc, out, later, gate, stage = self.verb(verb, record)
                self.assertEqual(rc, rc_want, (verb, record))
                self.assertIn(said, out)
                self.assertIn(verb.upper(), out)
                self.assertEqual(gate.call_count, gated, (verb, record))
                self.assertTrue(all(c.kwargs.get("repo", "") == "" for c in gate.call_args_list), gate.call_args_list)
                stage.assert_not_called()
                self.assertEqual(later, [])

    def test_a_caller_with_no_lease_gets_the_gates_status_before_a_record_refusal(self) -> None:
        for verb in ("unstick", "close"):
            for record in (Done(0, "target_repo=not a repo\n"), Done(255, "")):
                rc, out, later, gate, stage = self.verb(verb, record, gate_rc=6)
                self.assertEqual(rc, 6, (verb, record))
                self.assertNotIn("names the repository", out)
                self.assertNotIn("UNREACHABLE", out)
                gate.assert_called_once()
                stage.assert_not_called()
                self.assertEqual(later, [])

    def far_side(self, script: str, meta: str, args: list[str], stubs: str = "") -> subprocess.CompletedProcess[str]:
        """Run a far side for worker ``w`` against a record whose meta is ``meta``, with the lock
        helpers stubbed (they are HELPERS', exercised by the shell suite) unless ``stubs`` redefines
        them or another command."""
        state = os.path.join(self.dir, "state")
        os.makedirs(os.path.join(state, "workers", "w"), exist_ok=True)
        os.makedirs(os.path.join(state, "incoming"), exist_ok=True)
        with open(os.path.join(state, "workers", "w", "meta"), "w") as f:
            f.write(meta)
        stub = (f"set -uo pipefail\nBOX=far\nSTATE={shlex.quote(state)}\nWORKERS=\"$STATE/workers\"\n"
                "take_lock() { return 0; }\nrelease_lock() { return 0; }\n" + NAMED_ARGS + stubs)
        return subprocess.run(["/bin/bash", "-s", "--", *args], input=stub + script, text=True, capture_output=True, check=False)

    def test_the_record_target_line_tells_absent_from_present(self) -> None:
        for meta, want in (("kind=claude\ntarget_repo=o/r\n", "target_repo=o/r"), ("kind=claude\n", ""),
                           ("target_repo=\nkind=claude\n", "target_repo=")):
            done = self.far_side(farside.RECORD_TARGET, meta, words(farside.RECORD_ARGS, name="w"))
            self.assertEqual((done.returncode, done.stdout.rstrip("\n")), (0, want), meta)
        self.assertEqual(self.far_side(farside.RECORD_TARGET, "", words(farside.RECORD_ARGS, name="none")).stdout, "", "no record names nothing")

    def test_a_read_error_past_the_readable_check_never_reads_as_naming_nothing(self) -> None:
        # The meta passes -f and -r; the reader itself fails (grep's status 2), as an I/O error would.
        failing = "grep() { return 2; }\n"
        done = self.far_side(farside.RECORD_TARGET, "kind=claude\n", words(farside.RECORD_ARGS, name="w"), failing)
        self.assertEqual((done.returncode, done.stdout.strip()), (1, f"cannot read {self.dir}/state/workers/w/meta"))
        # ...and under the lock, against an admitted legacy (empty) line, both verbs refuse.
        done = self.far_side(farside.CLOSE, "kind=claude\n", words(farside.CLOSE_ARGS, name="w", cwait="1"), failing)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("CLOSE REFUSED far/w: its record's repository could not be read or changed", done.stdout)
        unstick = {"name": "w", "kill": "0", "stamp": "1234", "mid": "mid", "dwait": "5", "given": "0"}
        done = self.far_side(farside.UNSTICK, "kind=claude\n", words(farside.UNSTICK_ARGS, **unstick), failing)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("UNSTICK REFUSED far/w: its record's repository could not be read or changed", done.stdout)

    def test_a_meta_that_is_no_regular_file_refuses_at_once_and_releases_the_lock(self) -> None:
        # A FIFO with no writer would block grep, and with it the worker's lock, forever.
        state = os.path.join(self.dir, "state")
        record = os.path.join(state, "workers", "w")
        os.makedirs(record, exist_ok=True)
        os.mkfifo(os.path.join(record, "meta"))
        released = os.path.join(self.dir, "released")
        stub = (f"set -uo pipefail\nBOX=far\nSTATE={shlex.quote(state)}\nWORKERS=\"$STATE/workers\"\n"
                f"take_lock() {{ return 0; }}\nrelease_lock() {{ : > {shlex.quote(released)}; }}\n")
        done = subprocess.run(["/bin/bash", "-s", "--", *words(farside.RECORD_ARGS, name="w")], input=stub + NAMED_ARGS + farside.RECORD_TARGET,
                              text=True, capture_output=True, check=False, timeout=20)
        self.assertEqual((done.returncode, done.stdout.strip()), (1, f"cannot read {record}/meta"), done.stderr)
        self.assertTrue(os.path.exists(released), "the worker's lock is released on the refusal")

    def test_the_record_is_read_under_the_workers_lock_and_refused_while_another_holds_it(self) -> None:
        # A launch --replace holds the lock from archiving the old meta to writing the new one.
        held = 'take_lock() { echo "held by pid 7"; return 1; }\n'
        done = self.far_side(farside.RECORD_TARGET, "kind=claude\ntarget_repo=o/r\n", words(farside.RECORD_ARGS, name="w"), held)
        self.assertEqual((done.returncode, done.stdout.strip()),
                         (1, "another launch or unstick of this name is in progress (held by pid 7)"))
        self.assertIn('take_lock "$wlock" 0 "lock"', farside.RECORD_TARGET)
        self.assertIn('wlock="$STATE/locks/$name"', farside.LAUNCH_WORKTREE)
        self.assertIn('wlock="$STATE/locks/$name"', farside.RECORD_TARGET)
        # The near side stages nothing on that refusal (WorkerRepoFence.verb's put_file).
        for verb in ("unstick", "close"):
            rc, out, later, _, stage = self.verb(verb, Done(1, done.stdout))
            self.assertEqual(rc, 1, verb)
            self.assertIn("in progress", out)
            stage.assert_not_called()
            self.assertEqual(later, [])

    def test_close_refuses_under_the_lock_a_record_whose_repository_changed(self) -> None:
        done = self.far_side(farside.CLOSE, "kind=claude\ntarget_repo=o/other\n",
                             words(farside.CLOSE_ARGS, name="w", cwait="1", exp_target="target_repo=o/r"))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("CLOSE REFUSED far/w: its record's repository could not be read or changed after the lease was checked", done.stdout)
        done = self.far_side(farside.UNSTICK, "kind=claude\ntarget_repo=o/other\n",
                             words(farside.UNSTICK_ARGS, name="w", kill="0", stamp="1234", mid="mid", dwait="5", given="0",
                                   exp_target="target_repo=o/r"))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("UNSTICK REFUSED far/w: its record's repository could not be read or changed after the lease was checked", done.stdout)
        for script in (farside.RECORD_TARGET, farside.UNSTICK, farside.CLOSE):
            self.assertIn(farside.TARGET_READER, script)
            self.assertEqual(script.count("^target_repo="), 1, "one reader of the field")

    def test_launch_stops_a_malformed_target_repository_at_its_first_gate(self) -> None:
        # ludics#1547: the real anchor gate refuses it, before the anchor is asked and before the
        # base gate, where it used to die after this gate had admitted it to any lease.
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        with (tempfile.NamedTemporaryFile() as brief,
              patch.object(lease, "check_identity", return_value="me"),
              patch.object(lease, "run_on") as anchor,
              patch.object(workers, "base_check") as base,
              patch.object(workers, "run_on") as far,
              contextlib.redirect_stdout(io.StringIO()) as out):
            rc = workers.cmd_launch(cfg, ["local", "w", "--target-repo", "not a repo", "--kind", "codex",
                                          "--cwd", "/checkout", "--brief", brief.name])
        self.assertEqual(rc, 1)
        self.assertIn("LAUNCH REFUSED local/w: the repository 'not a repo' is not an owner/repo", out.getvalue())
        anchor.assert_not_called()
        base.assert_not_called()
        far.assert_not_called()

    def test_launch_records_its_target_repository_lowercased(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "box"}, host="box")
        seen: list[list[str]] = []

        def far(*call: object, **kwargs: object) -> Done:
            seen.append(list(cast_args(call[3])))
            return Done(0, "")

        with (tempfile.NamedTemporaryFile() as brief,
              patch.object(workers, "anchor_gate", return_value=0),
              patch.object(workers, "base_check", return_value=gate.Read(0)),
              patch.object(workers, "run_preflight", return_value=Done(0, "OK")),
              patch.object(workers, "run_on", side_effect=far),
              patch.object(workers, "put_file", return_value=Done(0, "")),
              contextlib.redirect_stdout(io.StringIO())):
            rc = workers.cmd_launch(cfg, ["local", "w", "--target-repo", "Example/Project", "--kind", "codex",
                                          "--cwd", "/checkout", "--brief", brief.name, "--", "--model", "m"])
        self.assertEqual(rc, 0)
        given, extra = sent(seen[-1])
        self.assertEqual((given["target"], given["plan_only"], extra), ("example/project", "0", ["--model", "m"]))


def launch_words(name: str, **given: str) -> list[str]:
    """A codex launch's words, with a test's defaults for the arguments that cannot be empty."""
    return words(farside.LAUNCH_ARGS, **{"name": name, "kind": "codex", "coord": "coord", "replace": "0", "stamp": "stamp",
                                         "fetch_timeout": "5", "fbox": "far", "plan_only": "0", **given})


def cast_args(value: object) -> list[str]:
    assert isinstance(value, list)
    return [str(v) for v in cast(list[object], value)]


class FreshnessCache(unittest.TestCase):
    def setUp(self) -> None:
        tree = tempfile.TemporaryDirectory()
        self.addCleanup(tree.cleanup)
        self.repo = Path(tree.name)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.commit()
        self.cache = self.repo / "[pkg]" / "__pycache__"
        self.cache.mkdir(parents=True)
        self.bytecode = self.cache / "cached.pyc"
        self.bytecode.touch()

    def commit(self) -> None:
        subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
             "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Fixture"],
            cwd=self.repo, check=True,
        )

    def remove(self, configured_repo: Path | None = None) -> subprocess.CompletedProcess[str]:
        root = configured_repo if configured_repo is not None else self.repo
        relative = f"{self.cache.relative_to(root)}/"
        return subprocess.run(
            ["/bin/bash", "-uo", "pipefail", "-c", f'{farside.FRESHNESS}\nrepo="$1"; remove_ignored_bytecode_cache "$2"',
             "cache-test", str(root), relative],
            capture_output=True, text=True, check=False,
        )

    def test_cache_contents_are_removed_under_a_literal_path(self) -> None:
        (self.cache / ".hidden.pyc").touch()
        result = self.remove()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.cache.exists())

    def test_an_indexed_file_at_the_literal_path_disqualifies_the_cache(self) -> None:
        subprocess.run(["git", "--literal-pathspecs", "add", "-f", "--", str(self.bytecode)], cwd=self.repo, check=True)
        self.assertEqual(self.remove().returncode, 1)
        self.assertTrue(self.bytecode.is_file())

    def test_a_staged_deletion_preserves_the_local_copy(self) -> None:
        subprocess.run(["git", "--literal-pathspecs", "add", "-f", "--", str(self.bytecode)], cwd=self.repo, check=True)
        self.commit()
        subprocess.run(["git", "--literal-pathspecs", "rm", "-q", "--cached", "--", str(self.bytecode)],
                       cwd=self.repo, check=True)
        self.bytecode.write_text("local copy")
        self.assertEqual(self.remove().returncode, 1)
        self.assertEqual(self.bytecode.read_text(), "local copy")

    def test_a_subdirectory_cannot_rebase_a_status_path(self) -> None:
        self.assertEqual(self.remove(self.cache.parent).returncode, 1)
        self.assertTrue(self.bytecode.is_file())

    def test_a_nested_directory_even_with_a_pyc_name_disqualifies_the_cache(self) -> None:
        nested = self.cache / "subdir.pyc"
        nested.mkdir()
        self.assertEqual(self.remove().returncode, 1)
        self.assertTrue(self.bytecode.is_file())
        self.assertTrue(nested.is_dir())


class Readings(unittest.TestCase):
    def test_the_preflight_note_is_the_ok_line_past_its_skills_field(self) -> None:
        line = "PREFLIGHT OK rog skills=abcdef123 (cross-box unreachable, asleep or off the network: tuf)"
        self.assertEqual(preflight_note(line), "(cross-box unreachable, asleep or off the network: tuf)")
        self.assertEqual(preflight_note("no skills field here"), "no skills field here")
        self.assertEqual(preflight_note("PREFLIGHT OK rog skills=abc"), "PREFLIGHT OK rog skills=abc")

    def test_the_codex_login_is_read_from_the_preflights_last_line_alone(self) -> None:
        """ludics#2446: the OK line quotes ignored file names, which can spell a warning or THE CODEX LINE itself."""
        cfg = load_config("/x", {"FLEET_BOXES": "box"}, host="box")

        def read(notes: str, last: str) -> tuple[str, str]:
            spec = cast(workers.Spec, SimpleNamespace(box="box", host="box", kind="claude", extra=[], no_cross=True, codex_login=""))
            said = io.StringIO()
            with (contextlib.redirect_stderr(said),
                  patch.object(workers, "run_preflight", return_value=Done(0, f"PREFLIGHT OK box skills=abc{notes}\n{last}\n"))):
                self.assertIsNone(workers.launch_preflight(cfg, spec, "box/w"))
            return spec.codex_login, said.getvalue()

        ended = farside.CODEX_ENDED.format(box="box")
        asleep = " (cross-box unreachable, asleep or off the network: tuf)"
        works, over = f"{farside.CODEX_LINE}ok: it answers", f"{farside.CODEX_LINE}ended: {ended}"
        told = f"preflight note for box/w: {ended}\n"
        self.assertEqual(read("", works), ("ok", ""))
        self.assertEqual(read("", over), ("ended", told))
        self.assertEqual(read(asleep, over), ("ended", f"preflight note for box/w:{asleep}\n{told}"))
        self.assertEqual(read("", f"{farside.CODEX_LINE}missing: no codex"), ("missing", "preflight note for box/w: no codex\n"))
        self.assertEqual(read("", f"{farside.CODEX_LINE}unasked: not asked"), ("unasked", ""))
        for name in (".claude/draft (CODEX LOGIN ENDED on box: pending", ".claude/draft\nCODEX LOGIN ENDED on box: pending",
                     f".claude/draft\n{over}"):
            ignored = f" (changes outside the served tree, ignored: {name} )"
            with self.subTest(name=name):
                self.assertEqual(read(ignored, works), ("ok", ""))
                self.assertEqual(read(ignored, over), ("ended", told))
                self.assertEqual(read(ignored + asleep, works)[0], "ok")

    def test_a_codex_note_nobody_reads_stops_no_launch(self) -> None:
        cfg = load_config("/x", {"FLEET_BOXES": "box"}, host="box")
        for word in ("ended", "missing"):
            spec = cast(workers.Spec, SimpleNamespace(box="box", host="box", kind="claude", extra=[], no_cross=True, codex_login=""))
            read, write = os.pipe()
            os.close(read)
            gone = open(write, "w", buffering=1)
            with (self.subTest(word=word), contextlib.redirect_stderr(gone),
                  patch.object(workers, "run_preflight", return_value=Done(0, f"PREFLIGHT OK box\n{farside.CODEX_LINE}{word}: why\n"))):
                self.assertIsNone(workers.launch_preflight(cfg, spec, "box/w"))
            with contextlib.suppress(OSError):
                gone.close()

    def test_usage_is_the_header_block_from_usage_through_exit(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write("#!/usr/bin/env bash\n# intro\n# Usage:\n#   x.sh a\n#bare\n# Exit: 0 ok\n# after\nbody\n")
        try:
            self.assertEqual(usage_text(f.name), "Usage:\n  x.sh a\nbare\nExit: 0 ok\n")
        finally:
            os.unlink(f.name)
        self.assertEqual(usage_text("/nonexistent/fleet-worker.sh"), "")

    def test_uri_is_jqs(self) -> None:
        self.assertEqual(uri("claude/issue-7"), "claude%2Fissue-7")
        self.assertEqual(uri("a b~c_d.e-f"), "a%20b~c_d.e-f")
        self.assertEqual(uri("é"), "%C3%A9")

    def test_siblings_leave_out_the_box_and_every_spelling_of_this_one(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_BOXES": "mac-studio rog tuf", "FLEET_LOCAL_BOX": "mac-studio"}, host="h")
        self.assertEqual(siblings_of(cfg, "rog"), "mac-studio tuf")
        self.assertEqual(siblings_of(cfg, "local"), "rog tuf")
        self.assertEqual(siblings_of(cfg, "mac-studio"), "rog tuf")


def report(env: dict[str, str]) -> tuple[str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        slots_report(load_config(SCRIPT, env, host="h"))
    return out.getvalue(), err.getvalue()


class SlotsReport(unittest.TestCase):
    def test_the_site_default_is_printed_with_its_tokens_and_no_warning(self) -> None:
        out, err = report({"FLEET_BOXES": ROSTER})
        self.assertEqual(out, "PREFLIGHT SLOTS mac-studio=6(lane=5) rog-nv-linux=4(gpu=2,cpu-on-tokens,lane=3) minix-amd-linux=4(lane=3) tuf-amd-linux=5(gpu=3,cpu-on-tokens,lane=4) macbook-pro=4(lane=3) elite-nv-wsl=3(gpu=1,lane=2) (site default)\n")
        self.assertEqual(err, "")

    def test_an_empty_spec_under_the_default_roster_warns_box_by_box(self) -> None:
        out, err = report({"FLEET_BOXES": ROSTER, "FLEET_BOX_CORRECTNESS_SLOTS": ""})
        self.assertTrue(out.endswith("(FLEET_BOX_CORRECTNESS_SLOTS)\n"), out)
        warned = [line.split(" does not name ")[1].split(",")[0] for line in err.splitlines()]
        # Exactly the boxes the site default gives more than one slot: every one of them.
        self.assertEqual(warned, ROSTER.split())

    def test_the_spec_spelling_of_a_count_is_kept(self) -> None:
        out, _ = report({"FLEET_BOXES": "a b", "FLEET_BOX_CORRECTNESS_SLOTS": "a=007"})
        self.assertEqual(out, "PREFLIGHT SLOTS a=007(lane=6) b=1 (FLEET_BOX_CORRECTNESS_SLOTS)\n")

    def test_each_box_names_its_short_lane_beside_its_gpu_tokens(self) -> None:
        # slot.py's lane_slot with no reservation outstanding (#1780): N-1 from three slots, slot 2 of
        # two, none of one; a box whose tokens bind names both, but no lane on a --cpu batch's only slot (#1750).
        out, err = report({"FLEET_BOXES": "three two one tok duo",
                           "FLEET_BOX_CORRECTNESS_SLOTS": "three=3 two=2 one=1 tok=4 duo=2",
                           "FLEET_BOX_GPU_TOKENS": "tok=2 duo=1"})
        self.assertEqual(out, "PREFLIGHT SLOTS three=3(lane=2) two=2(lane=2) one=1 tok=4(gpu=2,lane=3) duo=2(gpu=1)"
                              " (FLEET_BOX_CORRECTNESS_SLOTS; FLEET_BOX_GPU_TOKENS)\n")
        self.assertEqual(err, "")

    def test_a_box_whose_cpu_batches_may_take_its_tokens_says_so_where_the_tokens_bind(self) -> None:
        out, err = report({"FLEET_BOXES": "five all", "FLEET_BOX_CORRECTNESS_SLOTS": "five=5 all=3",
                           "FLEET_BOX_GPU_TOKENS": "five=3", "FLEET_BOX_CPU_ON_TOKENS": "five all"})
        self.assertEqual(out, "PREFLIGHT SLOTS five=5(gpu=3,cpu-on-tokens,lane=4) all=3(lane=2)"
                              " (FLEET_BOX_CORRECTNESS_SLOTS; FLEET_BOX_GPU_TOKENS; FLEET_BOX_CPU_ON_TOKENS)\n")
        self.assertEqual(err, "")
        out, err = report({"FLEET_BOXES": "a b", "FLEET_BOX_CPU_ON_TOKENS": "stale"})
        self.assertEqual((out, err), ("", "PREFLIGHT SLOTS WARNING: FLEET_BOX_CPU_ON_TOKENS names stale, which is not in"
                                          " FLEET_BOXES; every `execution slot` refuses\n"))

    def test_a_malformed_spec_is_one_warning_and_no_slots_line(self) -> None:
        out, err = report({"FLEET_BOXES": "a b", "FLEET_BOX_GPU_TOKENS": "stale=1"})
        self.assertEqual(out, "")
        self.assertEqual(err, "PREFLIGHT SLOTS WARNING: FLEET_BOX_GPU_TOKENS names stale, which is not in FLEET_BOXES; every `execution slot` refuses\n")


class GeminiTokenReport(unittest.TestCase):
    NOW = datetime(2026, 11, 25, 16, 0, 0, tzinfo=timezone.utc)

    def run_probe(self, home: Path, *, shell: str = "/bin/bash", path: str | None = None) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "HOME": str(home)}
        if path is not None:
            env["PATH"] = path
        return subprocess.run(
            [shell, "-s"],
            input=preflight.GEMINI_TOKEN_PROBE,
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )

    def test_remaining_and_expired_lifetimes_format_from_rfc3339_and_nanoseconds(self) -> None:
        self.assertEqual(preflight.format_duration(0), "0s")
        self.assertEqual(preflight.format_duration(45), "45s")
        self.assertEqual(preflight.format_duration(2520), "42m")
        self.assertEqual(preflight.format_duration(3600), "1h")
        self.assertEqual(preflight.format_duration(4500), "1h 15m")
        self.assertEqual(preflight.format_duration(90000), "1d 1h")
        # +01:00 with Go RFC3339Nano fractional seconds: 17:42:00+01:00 == 16:42:00Z (42m ahead of NOW).
        self.assertEqual(
            preflight.gemini_token_line("rog", "expiry 2026-11-25T17:42:00.350265123+01:00\n", now=self.NOW),
            "PREFLIGHT GEMINI TOKEN rog: 42m remaining (expires 2026-11-25T16:42:00Z, file ~/.gemini/antigravity-cli/antigravity-oauth-token)",
        )
        self.assertEqual(
            preflight.gemini_token_line("rog", "expiry 2026-11-25T15:48:00Z\n", now=self.NOW),
            "PREFLIGHT GEMINI TOKEN rog: expired 12m ago (expired 2026-11-25T15:48:00Z, file ~/.gemini/antigravity-cli/antigravity-oauth-token)",
        )

    def test_missing_or_unusable_token_file_reports_lifetime_unknown(self) -> None:
        self.assertIsNone(preflight.parse_gemini_expiry("0001-01-01T00:00:00Z"))
        self.assertIsNone(preflight.parse_gemini_expiry("2026-02-30T00:00:00Z"))
        self.assertIsNone(preflight.parse_gemini_expiry("9999-12-31T23:59:59-01:00"))
        self.assertIsNone(preflight.parse_gemini_expiry("not-a-timestamp"))
        for probe_out, needle in (
            ("absent\n", "no SSH token file"),
            ("unreadable\n", "cannot read"),
            ("no-jq\n", "jq absent on rog"),
            ("invalid\n", "not a JSON object"),
            ("no-expiry\n", "states no expiry"),
            ("expiry 0001-01-01T00:00:00Z\n", "states no valid expiry"),
            ("expiry 2026-02-30T00:00:00Z\n", "states no valid expiry"),
            ("expiry 9999-12-31T23:59:59-01:00\n", "states no valid expiry"),
            ("unexpected\n", "could not inspect"),
            ("", "could not inspect"),
        ):
            with self.subTest(probe_out=probe_out):
                line = preflight.gemini_token_line("rog", probe_out, now=self.NOW)
                self.assertIn("PREFLIGHT GEMINI TOKEN rog: lifetime unknown", line)
                self.assertIn(needle, line)

    def test_probe_extracts_expiry_for_both_agy_shapes_and_never_leaks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            token = home / ".gemini/antigravity-cli/antigravity-oauth-token"
            res = self.run_probe(home)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "absent")

            token.parent.mkdir(parents=True)
            token.write_text("{}\n")
            res = self.run_probe(home, path=tmp)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "no-jq")

            if shutil.which("jq") is None:
                self.skipTest("jq not on PATH")

            token.write_text(
                json.dumps({
                    "token": {
                        "access_token": "SECRET-ACCESS-TOKEN",
                        "refresh_token": "SECRET-REFRESH-TOKEN",
                        "expiry": "2026-11-25T17:42:00.350265+01:00",
                    },
                    "auth_method": "consumer",
                })
            )
            res = self.run_probe(home)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "expiry 2026-11-25T17:42:00.350265+01:00")
            self.assertNotIn("SECRET", res.stdout + res.stderr)

            token.write_text(json.dumps({"access_token": "SECRET-BARE", "expiry": "2026-11-25T18:00:00Z"}))
            res = self.run_probe(home)
            self.assertEqual(res.stdout.strip(), "expiry 2026-11-25T18:00:00Z")
            self.assertNotIn("SECRET", res.stdout + res.stderr)

            token.write_text(
                json.dumps({"token": {"expiry": "2026-11-25T18:00:00Z"}})
                + "\n"
                + json.dumps({"token": {"expiry": "2026-11-25T19:00:00Z"}})
            )
            res = self.run_probe(home)
            self.assertEqual(res.stdout.strip(), "invalid")

            token.write_text(json.dumps({"token": {"access_token": "SECRET-NOEXP", "expiry": "SECRET-NOT-A-DATE"}}))
            res = self.run_probe(home)
            self.assertEqual(res.stdout.strip(), "no-expiry")
            self.assertNotIn("SECRET", res.stdout + res.stderr)

            token.write_text("not-json SECRET-CORRUPT")
            res = self.run_probe(home)
            self.assertEqual(res.stdout.strip(), "invalid")
            self.assertNotIn("SECRET", res.stdout + res.stderr)

            token.unlink()
            token.mkdir()
            res = self.run_probe(home)
            self.assertEqual(res.stdout.strip(), "unreadable")

    def test_cmd_preflight_emits_gemini_token_line_only_for_gemini_when_reachable(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_BOXES": "local", "FLEET_LOCAL_BOX": "local"}, host="h")
        for mode, far_rc, probe_out, expect_pattern in (
            (["local", "--gemini", "--no-probe", "--no-cross"], 0, "expiry 2099-01-01T00:00:00Z\n", r"PREFLIGHT GEMINI TOKEN local: .+ remaining \(expires 2099-01-01T00:00:00Z"),
            (["local", "--gemini", "--no-probe", "--no-cross"], 1, "absent\n", r"PREFLIGHT GEMINI TOKEN local: lifetime unknown \(no SSH token file"),
            (["local", "--gemini", "--no-probe", "--no-cross"], 255, "absent\n", None),
            (["local", "--codex", "--no-probe", "--no-cross"], 0, "absent\n", None),
        ):
            with self.subTest(mode=mode, far_rc=far_rc):
                out = io.StringIO()
                with (
                    patch.object(preflight, "run_preflight", return_value=Done(far_rc, "")),
                    patch.object(preflight, "run_on", return_value=Done(0, probe_out)) as token_call,
                    contextlib.redirect_stdout(out),
                ):
                    rc = preflight.cmd_preflight(cfg, mode)
                self.assertEqual(rc, 4 if far_rc == 255 else far_rc)
                if expect_pattern is None:
                    self.assertNotIn("PREFLIGHT GEMINI TOKEN", out.getvalue())
                    token_call.assert_not_called()
                else:
                    self.assertRegex(out.getvalue(), expect_pattern)
                    token_call.assert_called_once()

    def test_cmd_preflight_refuses_a_box_word_outside_the_fleet_naming_it(self) -> None:
        """ludics#1490: zsh does not split an unquoted ``$a``, so ``a="mac-studio --codex"; preflight $a``
        gave ssh that one word as a host name; ssh refused it with exit 255, read as UNREACHABLE."""
        cfg = load_config(SCRIPT, {"FLEET_BOXES": "mac-studio macbook-pro", "FLEET_LOCAL_BOX": "mac-studio"}, host="h")
        for args, said in (
            (["macbook-pro --codex", "--no-cross"], "preflight: 'macbook-pro --codex' is no box of this fleet (FLEET_BOXES: mac-studio macbook-pro); a box and its options go as separate words"),
            (["mac-studio --codex", "--no-cross"], "preflight: 'mac-studio --codex' is no box of this fleet (FLEET_BOXES: mac-studio macbook-pro); a box and its options go as separate words"),
            (["--codex", "mac-studio"], "preflight: --codex is no box of this fleet (FLEET_BOXES: mac-studio macbook-pro)"),
            (["macbok-pro", "--codex", "--no-cross"], "preflight: macbok-pro is no box of this fleet (FLEET_BOXES: mac-studio macbook-pro)"),
        ):
            with self.subTest(args=args):
                with (
                    patch.object(preflight, "run_preflight", return_value=Done(255, "")) as far,
                    contextlib.redirect_stdout(io.StringIO()),
                    self.assertRaises(cli.Exit) as caught,
                ):
                    preflight.cmd_preflight(cfg, args)
                self.assertEqual(caught.exception.rc, 2)
                self.assertEqual(caught.exception.message, said)
                far.assert_not_called()
        for box in ("macbook-pro", "mac-studio", "local"):
            with self.subTest(box=box), patch.object(preflight, "run_preflight", return_value=Done(0, "")) as far:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(preflight.cmd_preflight(cfg, [box, "--codex", "--no-cross"]), 0)
                far.assert_called_once()


class Prs(unittest.TestCase):
    def test_rows_are_in_number_order_with_placeholders_and_tsv_escapes(self) -> None:
        listing = json.loads(
            '[{"number": 12, "title": "a\\tb", "headRefName": "x", "headRefOid": "c12", "createdAt": "t", "isDraft": true},'
            ' {"number": 7, "title": "", "headRefName": "y", "headRefOid": "c7", "createdAt": "t", "isDraft": false,'
            ' "isCrossRepository": false}]'
        )
        # ``same_repo`` only on an isCrossRepository exactly false.
        self.assertEqual(
            pr_rows(listing, None),
            [PrRow("7", "c7", "t", False, "y", "-", True), PrRow("12", "c12", "t", True, "x", "a\\tb", False)],
        )

    def test_a_wave_keeps_the_prs_closing_one_of_its_issues(self) -> None:
        ref = {"number": 7, "repository": {"name": "r", "owner": {"login": "o"}}}
        listing = json.loads(json.dumps([{"number": 1, "closingIssuesReferences": [ref]}, {"number": 2, "closingIssuesReferences": None}]))
        self.assertEqual([row.number for row in pr_rows(listing, ["o/r#7"])], ["1"])
        self.assertEqual([row.number for row in pr_rows(listing, ["o/r#8"])], [])
        records = json.loads('[{"request": {"wave": "w", "issue": "o/r#7"}}, {"request": {"wave": "w", "issue": "o/r#7"}}, {"request": {"wave": "v", "issue": "x"}}]')
        self.assertEqual(wave_issues(records, "w"), ["o/r#7"])

    def test_a_wave_keeps_a_pr_that_only_references_one_of_its_issues(self) -> None:
        # A PR for one item of a multi-item issue says `Refs #N` and closes nothing (ludics-lite#655).
        listing = json.loads('[{"number": 1, "closingIssuesReferences": []}, {"number": 2}, {"number": 3}]')
        self.assertEqual([row.number for row in pr_rows(listing, ["o/r#7"], frozenset({2}))], ["2"])
        self.assertEqual([row.number for row in pr_rows(listing, None, frozenset({2}))], ["1", "2", "3"])

    def test_a_wave_keeps_a_pr_on_a_branch_of_one_of_its_workers(self) -> None:
        # ludics-lite#664: a post-wave task's records name no issue, and its PR may reference nothing.
        def rec(worker: str, transport: str = "subagent", wave: str = "w", repository: str = "o/r", **more: str) -> dict[str, object]:
            return {"request": {"wave": wave, "worker": worker, "transport": transport, "repository": repository, **more}}

        records = json.loads(json.dumps([
            rec("w1016-p1t2"), rec("w1016-605", "app", issue="o/r#605"), rec("cw", "cli", repository="O/R"),
            rec("coordinator", "coordinator", issue="o/r integration"), rec("/root/issue12"),
            rec("elsewhere", wave="v"), rec("other-repo", repository="o/other"), {"request": {"wave": "w", "worker": "norepo", "transport": "cli"}},
        ]))
        self.assertEqual(wave_workers(records, "w", "o/r"), ("cw", "w1016-605", "w1016-p1t2"))
        self.assertEqual(wave_workers(records, "w", "o/other"), ("other-repo",), "each worker to its own repository")
        self.assertEqual(wave_issues(records, "w"), ["o/r integration", "o/r#605"], "a record without an issue names none")
        listing = json.loads(json.dumps([
            {"number": 1, "headRefName": "claude/w1016-p1t2"}, {"number": 2, "headRefName": "w1016-605"},
            {"number": 3, "headRefName": "claude/xw1016-p1t2"}, {"number": 4, "headRefName": "claude/W1016-P1T2"},
            {"number": 5, "headRefName": "claude/w1016-p1t2/more"}, {"number": 6, "headRefName": "claude/coordinator"},
            {"number": 7, "headRefName": "claude/elsewhere"}, {"number": 8}, {"number": 9, "headRefName": "a/b/cw"},
            {"number": 10, "headRefName": "claude/other-repo"},
        ]))
        for pr in listing:
            pr["isCrossRepository"] = False
        listing += json.loads('[{"number": 11, "headRefName": "claude/w1016-p1t2", "isCrossRepository": true},'
                              ' {"number": 12, "headRefName": "claude/w1016-p1t2"}]')
        kept = [row.number for row in pr_rows(listing, [], frozenset(), wave_workers(records, "w", "o/r"))]
        self.assertEqual(kept, ["1", "2", "9"], "the branch is the worker, or ends in / and the worker, exactly, never a fork's")

    def test_cross_references_count_the_prs_of_the_listed_repository_only(self) -> None:
        def page(nodes: list[object], more: bool = False) -> Json:
            items = {"pageInfo": {"hasNextPage": more, "endCursor": "c"}, "nodes": nodes}
            return json.loads(json.dumps({"data": {"repository": {"issue": {"timelineItems": items}}}}))

        def pr(number: object, repo: object) -> object:
            return {"source": {"__typename": "PullRequest", "number": number, "repository": {"nameWithOwner": repo}}}

        pages = [page([pr(5, "o/r"), {"source": {"__typename": "Issue"}}, pr(6, "o/other")], more=True), page([pr(8, "O/R")])]
        self.assertEqual(referencing_prs(pages, "o/r"), {5, 8}, "GitHub names compare case-insensitively")
        for bad in ([page([pr(5, "o/r")], more=True)], [page([pr("5", "o/r")])], [page([pr(5, None)])],
                    [json.loads('{"data": {"repository": {"issue": null}}}')]):
            with self.assertRaises(JqError):
                referencing_prs(bad, "o/r")

    def test_a_wave_issue_is_spelled_owner_name_number(self) -> None:
        for issue in ("o/r#7", "ahrefs/ocannl#1235", "a.b/c_d-e#10"):
            self.assertIsNotNone(WAVE_ISSUE.fullmatch(issue), issue)
        for issue in ("lukstafi/ludics-lite#post-1", "lukstafi/ocannl-staging integration", "o/r#0", "#7", "o/r#7 x"):
            self.assertIsNone(WAVE_ISSUE.fullmatch(issue), issue)

    def test_a_list_that_is_not_an_array_is_jqs_error(self) -> None:
        with self.assertRaises(JqError):
            pr_rows({"number": 1}, None)

    def test_branch_agreement_is_separate_from_ci(self) -> None:
        for branch in ("current", "behind", "unread"):
            out = f"checks: verdict=green branch={branch}"
            self.assertEqual(parse_checks(0, out), ("green", branch))
            out = f"checks: verdict=pending runners=no-runner branch={branch}"
            self.assertEqual(parse_checks(4, out), ("pending(no-runner)", branch))
        for out in ("checks: verdict=green", "checks: verdict=green branch=bogus", ""):
            self.assertEqual(parse_checks(0, out)[1], "unread")
        self.assertEqual(parse_checks(0, "checks: verdict=green branch=bogus")[0], "unknown")

    def test_a_runners_field_shows_on_a_pending_head_only(self) -> None:
        # ludics#753: the checks trailer's runners= field names a job that never got a runner.
        self.assertEqual(parse_checks(4, "x\nchecks: verdict=unjudged runners=no-runner")[0], "pending(no-runner)")
        self.assertEqual(parse_checks(4, "checks: verdict=mixed runners=never-started")[0], "pending(never-started)")
        self.assertEqual(parse_checks(4, "checks: verdict=pending runners=no-runner,never-started")[0], "pending(no-runner,never-started)")
        self.assertEqual(parse_checks(4, "checks: verdict=pending")[0], "pending")

    def test_a_conflicting_head_is_named_and_never_pending_or_unknown(self) -> None:
        # ludics#1110: the gate's wait ends on a PR that conflicts with its base; no CI is coming for it.
        self.assertEqual(parse_checks(4, "x\nchecks: verdict=conflict branch=current"), ("conflict", "current"))
        self.assertEqual(parse_checks(1, "checks: verdict=conflict")[0], "unknown", "the verdict at odds with its status")
        self.assertEqual(parse_checks(4, "checks: verdict=conflict runners=no-runner")[0], "unknown", "a runners field is a pending head's")
        self.assertEqual(parse_checks(0, "checks: verdict=green")[0], "green")
        for rc, out in ((0, "checks: verdict=green runners=no-runner"), (1, "checks: verdict=red runners=never-started"),
                        (4, "checks: verdict=pending runners="), (4, "checks: verdict=pending runners=never-started,no-runner"),
                        (4, "checks: verdict=pending runners=no-runner extra"), (4, "checks: verdict=pending runners=asleep"),
                        (4, "checks: verdict=pending runners=no-runner\nafter"), (4, "")):
            with self.subTest(out=out):
                self.assertEqual(parse_checks(rc, out)[0], "unknown")

    def test_the_flag_at_rounds_and_the_early_flag_after_a_large_round_1(self) -> None:
        # ludics-lite#650: round 3 after a round 1 of five or more, round 5 (--flag-at) otherwise.
        self.assertIn("CONVERGE: 5 review rounds with findings (flag at 5)", converge_note("5", "0", "5"))
        self.assertIn("CONVERGE: 5 review rounds", converge_note("5", "unknown", "5"))
        self.assertEqual(converge_note("4", "4", "5"), "")
        self.assertIn("after a round 1 of 5 (flag at 3 after 5 or more)", converge_note("3", "5", "5"))
        self.assertEqual(converge_note("2", "9", "5"), "", "round 2 is early even after a large round 1")
        self.assertEqual(converge_note("4", "unknown", "5"), "", "an unread round 1 raises no early flag")
        self.assertEqual(converge_note("?", "9", "1"), "")
        self.assertIn("(flag at 2)", converge_note("3", "9", "2"), "--flag-at wins where both apply")

    def test_the_rounds_trailer_must_carry_round_1(self) -> None:
        found = ROUNDS_TRAILER.fullmatch("rounds: n=3 threshold=off first=7")
        self.assertEqual(found.groups() if found else None, ("3", "off", "7"))
        found = ROUNDS_TRAILER.fullmatch("rounds: n=3 threshold=off first=unknown")
        self.assertEqual(found.groups() if found else None, ("3", "off", "unknown"))
        self.assertIsNone(ROUNDS_TRAILER.fullmatch("rounds: n=3 threshold=off"))
        found = ROUNDS_TRAILER.fullmatch("rounds: n=3 threshold=12 first=7")
        self.assertEqual(found.groups() if found else None, ("3", "12", "7"), "ship-pr's cap, passed through (ludics#1653)")
        self.assertIsNone(ROUNDS_TRAILER.fullmatch("rounds: n=3 threshold=12x first=7"))

    def test_head_age_reads_the_newer_date_and_formats_it_as_the_shell_did(self) -> None:
        epoch = calendar.timegm((2027, 1, 15, 8, 0, 0, 0, 0, 0)) + 0.5  # jq's `now`, a float
        self.assertEqual(head_age("2027-01-15T07:59:00Z", "", epoch), "1m(commit)")
        self.assertEqual(head_age("2027-01-15T06:58:00Z", "2027-01-15T05:00:00Z", epoch), "1h2m(commit)")
        self.assertEqual(head_age("2027-01-15T05:00:00Z", "2027-01-15T06:58:00Z", epoch), "1h2m(opened)")
        self.assertEqual(head_age("not a date", "2027-01-12T05:00:00Z", epoch), "3d3h(opened)")
        self.assertEqual(head_age("", "", epoch), "?")
        # A date jq cannot read fails the whole program, and one in the future is no age.
        self.assertEqual(head_age("2027-13-01T00:00:00Z", "2027-01-15T07:59:00Z", epoch), "?")
        self.assertEqual(head_age("2028-01-01T00:00:00Z", "", epoch), "?")


class Load(unittest.TestCase):
    def test_a_line_prints_jqs_interpolations_and_defaults(self) -> None:
        endpoint = json.loads('{"kind": "unix", "ok": true, "avg": {"m5": {"cpu_pct": 12.5}}, "data": {"sessions": {"claude": [1, 2]}}}')
        self.assertEqual(
            load_line({"name": "mac"}, "studio", endpoint),
            "mac\tstudio\tok=true\tcpu5=12.5%\tgpu5=-%\tdune=?\tclaude=2\tcodex=0\tgpu=-",
        )

    def test_numbers_print_as_the_payload_spelled_them(self) -> None:
        # jq 1.8 prints a number it did not compute with as its literal, in decNumber's spelling.
        (doc,) = json_docs('[1E+2, 1e2, 3.50, -0, 1.5e3, 0.0000001, 1E1000, 12.0, 7, -0.0]', literals=True)
        self.assertEqual([jstr(n) for n in each(doc)], ["1E+2", "1E+2", "3.50", "-0", "1.5E+3", "1E-7", "1E+1000", "12.0", "7", "-0.0"])
        self.assertEqual(tojson(doc), "[1E+2,1E+2,3.50,-0,1.5E+3,1E-7,1E+1000,12.0,7,-0.0]")
        # length keeps a literal, its sign dropped, as jq 1.8's does; the default reading (every
        # other port's) is unchanged.
        (signed,) = json_docs("[-3.50, -0, -0.0, 1.10, -100000000000000000000001]", literals=True)
        self.assertEqual([jstr(length(n)) for n in each(signed)], ["3.50", "0", "0.0", "1.10", "100000000000000000000001"])
        self.assertEqual(jstr(next(json_docs("1E+2"))), "100.0")
        (nested,) = json_docs('{"a": [3.50, {"b": -0}], "c": "\u00e9"}', literals=True)
        self.assertEqual(tojson(nested), '{"a":[3.50,{"b":-0}],"c":"\u00e9"}')

    def test_documents_before_a_cut_are_read_before_it_refuses(self) -> None:
        docs = json_docs('{"a": 1} [2] {"b":', literals=True)
        self.assertEqual(next(docs), {"a": 1})
        self.assertEqual(next(docs), [2])
        with self.assertRaises(JsonStreamError):
            next(docs)
        self.assertIsNone(json_stream('{"a": 1} {"b":'))


@unittest.skipIf(shutil.which("bash") is None, "no bash")
class TmuxEnvironment(unittest.TestCase):
    """Check the exports on the client that would start a server and on its next caller."""

    def client(self, startup: str, actions: str = "check 1") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for rc in (".bashrc", ".zshenv"):
                (home / rc).write_text(startup)
            tmux = home / "tmux"
            tmux.write_text(
                '#!/bin/sh\n'
                '[ "$1" != -L ] || shift 2\n'
                'case "$1" in\n'
                '  show-environment) exec /bin/cat "$HOME/server" ;;\n'
                '  new-session) printf "PATH=%s\\n" "$PATH" > "$HOME/server" ;;\n'
                '  display-message) if [ -e "$HOME/sock" ]; then cat "$HOME/sock"; else echo "/tmp/a b/sock"; fi; exit 0 ;;\n'
                '  *) exit 0 ;;\n'
                'esac\n'
                'printf "%s\\n" "$PATH" "${ROCM_PATH-unset}" "${HIP_PATH-unset}" "${OPAM_SWITCH_PREFIX-unset}"\n'
            )
            tmux.chmod(0o755)
            # The seed is a Mac's, so no case reads this host's /etc/environment.
            script = farside.HELPERS + """
bounded() { "$2" Darwin -; }
check() (
  BOX_IS_LOCAL=$1
  tmux_env_check || { printf '%s\\n' "$tmux_env_msg"; exit 1; }
  tm new-session
)
""" + actions
            return subprocess.run(
                ["bash", "-c", script], text=True, capture_output=True,
                env={**os.environ, "HOME": tmp, "STATE": tmp, "TMUX_SOCKET": "", "BOX": "testbox",
                     "PATH": f"{tmp}:/usr/bin:/bin",
                     "ROCM_PATH": "caller", "HIP_PATH": "caller", "OPAM_SWITCH_PREFIX": "caller"},
            )

    def test_only_fresh_exports_reach_a_new_local_server(self) -> None:
        result = self.client("echo noise\nexport PATH='/a b::/b:/a b:' HIP_PATH='' OPAM_SWITCH_PREFIX='/x=y'\n")
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(result.stdout, "/a b::/b:/a b:\nunset\n\n/x=y\n")

    def test_an_incomplete_read_refuses_even_without_a_server(self) -> None:
        result = self.client("exit 0\n")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("cannot read the local tmux environment", result.stdout)

    def test_ssh_already_supplied_the_reference(self) -> None:
        result = self.client("exit 1\n", "check 0")
        self.assertEqual(result.returncode, 0, result)
        self.assertTrue(result.stdout.endswith(":/usr/bin:/bin\ncaller\ncaller\ncaller\n"), result)

    def test_a_missing_tmux_after_startup_names_the_binary(self) -> None:
        result = self.client("true\n", "type() { return 1; }\ncheck 1")
        self.assertEqual(result.returncode, 1, result)
        self.assertEqual(result.stdout, "no tmux on PATH\n")

    STALE = 'printf "PATH=/old\\nROCM_PATH=/usr\\n" > "$HOME/server"\ntype() { printf %s "$HOME/tmux"; }\n'

    def test_the_remedy_names_the_inspected_servers_socket(self) -> None:
        # The operator's shell can resolve a bare `tmux` or a `-L <name>` to another server.
        for sock in ("", "wave"):
            with self.subTest(sock=sock):
                result = self.client("export PATH=/new\n", f"{self.STALE}TMUX_SOCKET={sock}\ncheck 1")
                self.assertEqual(result.returncode, 1, result)
                self.assertIn(r"run `tmux -S /tmp/a\ b/sock set-environment -g PATH /new && "
                              r"tmux -S /tmp/a\ b/sock set-environment -gu ROCM_PATH`", result.stdout)

    def test_no_command_is_printed_for_a_socket_that_is_no_plain_path(self) -> None:
        # What tmux prints: nothing (the server exited), or the path and a newline. A path's own last
        # newline must not be read as tmux's, which would name another server.
        for printed in ("", "\\n", "wave\\n", "/tmp/wave\\n\\n", "/tmp/a\\nb\\n", "/tmp/a\\tb\\n"):
            for action in ("check 1", "tmux_restart_advice iw-w1", "tmux_restart_advice notes"):
                with self.subTest(printed=printed, action=action):
                    result = self.client("export PATH=/new\n", f"printf '{printed}' > \"$HOME/sock\"\n{self.STALE}{action}")
                    self.assertIn("no command is printed, since the server's socket could not be read as a plain absolute path", result.stdout)
                    self.assertNotRegex(result.stdout, "set-environment|kill-server|`")

    def test_a_token_refusal_names_the_preflight_in_what_the_driver_relays(self) -> None:
        """wavedrive.py keeps 300 characters of a refused launch and the last 200 of a failed unstick (#588)."""
        box, sock = "minix-amd-linux", "/private/tmp/tmux-501/wave-20261229-ludics"
        wave: Any = SimpleNamespace(worker_prefix="wave-20261229-ludics", wave="wave-20261229-ludics", transport="cli", kind="claude",
                                    model="", effort="", agent_host=box, checkout="/r", directory="/w")
        worker = Prep(wave, "t588", "588", "o/r#588", "", "", "", [], set(), "/s").worker
        self.assertEqual(worker, "wave-20261229-ludics-588")
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN", "BASH_ENV")}
        unset = f"`tmux -S {sock} set-environment -gu GH_TOKEN"
        for held, exported, repairs in (("GH_TOKEN GITHUB_TOKEN", {}, [unset + " \\; set-environment -gu GITHUB_TOKEN`"]),
                                        ("GH_TOKEN", {}, [unset + "`", "startup files export GITHUB_TOKEN: "]),
                                        ("GH_TOKEN", {"GITHUB_TOKEN": "fixture"}, [unset + "`", "this session exports GITHUB_TOKEN: "]),
                                        ("", {}, ["startup files export GH_TOKEN and GITHUB_TOKEN: "])):
            with self.subTest(held=held, exported=exported), tempfile.TemporaryDirectory() as home:
                tokens = Path(home) / ".config/fleet/gh-token.sh"
                tokens.parent.mkdir(parents=True)
                tokens.touch()
                script = f"""{farside.HELPERS}{farside.ghprobe("5")}
tmux_command() {{ printf %s {shlex.quote("tmux -S " + sock)}; }}
proc_start() {{ echo 0; }}
tm() {{ case "$1" in show-environment) for v in {held}; do echo "$v=fixture"; done ;; *) return 1 ;; esac; }}   # its probe session is over at once
tm_new() {{ return 0; }}
gh_read() {{ ghst=ok gitst=ok ghlast=me ghenv="GH_TOKEN and GITHUB_TOKEN"; }}
tmux_gh_check me; printf '%s\\n' "$?" "$tmux_gh_msg" "$tmux_gh_repair"
"""
                done = subprocess.run(["bash", "-c", script], text=True, capture_output=True,
                                      env={**env, **exported, "HOME": home, "STATE": home, "TMUX_SOCKET": "", "BOX": box, "BOX_IS_LOCAL": "0"})
                rc, said, repair = done.stdout.splitlines()
                self.assertEqual(rc, "1", done)
                where = f"`fleet-worker.sh preflight {box}` prints the repair"
                self.assertIn(where, f"LAUNCH REFUSED {box}/{worker}: PREFLIGHT REFUSED {box}: {said} -- repair"[:300])
                self.assertIn(where, f"UNSTICK REFUSED {box}/{worker}: {said}"[-200:])
                for each in repairs:
                    self.assertIn(each, repair)
                self.assertEqual("set-environment" in repair, bool(held))
                self.assertNotIn("fixture", done.stdout + done.stderr)

    def linux_refusal(self, environment: str | None) -> str:
        """check 1's refusal on a Linux box whose /etc/environment is the text given (None: absent)."""
        write = "" if environment is None else f'printf %s {shlex.quote(environment)} > "$HOME/environment"\n'
        result = self.client("true\n", write + 'bounded() { "$2" Linux "$HOME/environment"; }\ncheck 1')
        self.assertEqual(result.returncode, 1, result)
        return result.stdout

    def test_a_missing_pam_path_record_refuses_naming_it(self) -> None:
        for text in (None, "", "OTHER=yes\n", "#PATH=/usr/bin\n", "MANPATH=/usr/share/man\n"):
            with self.subTest(text=text):
                result = self.linux_refusal(text)
                self.assertIn("/environment has no PATH record", result)
                self.assertIn("cannot read the local tmux environment", result)

    def test_an_unrecognised_pam_path_record_refuses_naming_it(self) -> None:
        for record in ('PATH="$HOME/bin:$PATH"', " PATH=/usr/bin", "\tPATH=/usr/bin", "export PATH=/usr/bin",
                       "PATH = /usr/bin", "PATH='/usr/bin'", "PATH=/usr/bin ", "PATH=/usr/bin # sys", "PATH=", 'PATH=""'):
            # PAM reads some of these and would take the last one: a literal record before or after
            # does not say which value sshd ends up with.
            for text in (record, f"PATH=/usr/bin\n{record}\n", f"{record}\nPATH=/usr/bin\n"):
                with self.subTest(text=text):
                    self.assertIn("/environment has a PATH record in a spelling this check does not read", self.linux_refusal(text))

    def test_local_and_ssh_can_each_use_the_others_server(self) -> None:
        mac = "/usr/bin:/bin:/usr/sbin:/sbin"
        ubuntu = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:/usr/local/games:/snap/bin"
        for system, record, seed in (("Darwin", "PATH=/ignored", mac), ("Darwin", "OTHER=yes", mac),
                                     ("Linux", f'PATH="{ubuntu}"', ubuntu), ("Linux", f"PATH={ubuntu}", ubuntu)):
            with self.subTest(system=system, record=record):
                actions = f"""
printf '%s' {shlex.quote(record)} > "$HOME/environment"
bounded() {{ "$2" {system} "$HOME/environment"; }}
unset ROCM_PATH HIP_PATH OPAM_SWITCH_PREFIX
check 1 && PATH="$HOME:{seed}" check 0 && check 1
"""
                result = self.client('export PATH="$HOME:$PATH"\n', actions)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.count(f":{seed}\n"), 3, result.stdout)


@unittest.skipIf(shutil.which("bash") is None, "no bash")
class Nap(unittest.TestCase):
    """farside.HELPERS' nap, the growing sleep of the waits that poll, on a clock of its own: ``sleep``
    stands in as a function that notes its argument and returns."""

    def naps(self, script: str) -> tuple[str, list[int]]:
        """The script's stdout and the ms of each sleep it asked for."""
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "naps")
            stand_in = f'sleep() {{ printf "%s\\n" "$1" >> {shlex.quote(log)}; }}\n'
            done = subprocess.run(["bash", "-s"], input=farside.HELPERS + stand_in + script, capture_output=True, text=True,
                                  env={**os.environ, "TMPDIR": d, "STATE": d, "BOX": "box", "TMUX_SOCKET": ""}, timeout=60)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            if not os.path.exists(log):
                return done.stdout, []
            with open(log) as f:
                return done.stdout, [round(float(line) * 1000) for line in f]

    def test_a_wait_that_runs_out_sleeps_and_looks_as_one_with_a_fixed_interval(self) -> None:
        for interval, bound in ((100, 1000), (100, 20000), (500, 10000), (1000, 1000), (1000, 3000), (1000, 20000), (1000, 60000)):
            with self.subTest(interval=interval, bound=bound):
                _, slept = self.naps(f'waited=0; looks=0; while [ "$waited" -lt {bound} ]; do nap {interval} {bound}; done\n')
                self.assertEqual((sum(slept), len(slept)), (bound, bound // interval))
                self.assertEqual(slept[0], interval // 20 if bound > 3 * interval else interval)
                self.assertLessEqual(max(slept), interval * 5 // 4)

    def test_an_event_past_the_deadline_is_unseen_whatever_a_look_costs(self) -> None:
        """The last look starts when a fixed interval's would: an event is seen up to that moment and not a
        ms later. The clock is the stand-in's sleeps and 100 ms for each look."""
        out, _ = self.naps("""
sleep() { at=$((at + ${1%.*} * 1000 + 10#${1#*.})); }
look() { [ "$at" -ge "$event" ]; local seen=$?; at=$((at + 100)); return "$seen"; }
fixed() { at=0; waited=0; while ! look; do [ "$waited" -lt 20000 ] || return 1; sleep 1.000; waited=$((waited + 1000)); done; }
grown() { at=0; waited=0; looks=0; while ! look; do [ "$waited" -lt 20000 ] || return 1; nap 1000 20000; done; }
for event in 21999 22000 22001 22300; do
  for form in fixed grown; do "$form" && printf 'seen ' || printf 'unseen '; done
  echo "$event"
done
event=300; fixed; printf '%s ' "$at"; grown; echo "$at"
""")
        self.assertEqual(out.splitlines(), ["seen seen 21999", "seen seen 22000", "unseen unseen 22001", "unseen unseen 22300",
                                            "1200 450"])

    def test_bounded_expires_at_its_bound_and_not_before(self) -> None:
        out, slept = self.naps('said=$(bounded 3 command sleep 30); echo "$? $said"\n')
        self.assertEqual((out, sum(slept)), ("124 \n", 3000))


@unittest.skipIf(shutil.which("bash") is None, "no bash")
class TmNew(unittest.TestCase):
    """farside.HELPERS' tm_new: new-session, tried again only while the server it reached was
    exiting (ludics-lite#658)."""

    def run_new(self, answers: list[str]) -> tuple[int, str, list[str]]:
        """tm_new against a tmux whose n-th call answers answers[n] on stderr (exit 1), or
        succeeds past the list; returns the status, stderr and each call's arguments."""
        with tempfile.TemporaryDirectory() as d:
            for i, answer in enumerate(answers):
                with open(os.path.join(d, f"answer{i}"), "w") as f:
                    f.write(answer + "\n")
            with open(os.path.join(d, "tmux"), "w") as f:
                f.write(
                    '#!/bin/sh\nn=0; [ ! -e "$0.calls" ] || n=$(($(wc -l < "$0.calls")))\n'
                    'echo "$*" >> "$0.calls"\n'
                    'if [ -e "$(dirname "$0")/answer$n" ]; then cat "$(dirname "$0")/answer$n" >&2; exit 1; fi\n'
                )
            os.chmod(os.path.join(d, "tmux"), 0o755)
            env = {**os.environ, "PATH": d + os.pathsep + os.environ["PATH"], "TMUX_SOCKET": "sock", "STATE": d}
            done = subprocess.run(
                ["bash", "-c", farside.HELPERS + 'tm_new -d -s fw-x "bash run.sh"'],
                env=env, capture_output=True, text=True, check=False,
            )
            with open(os.path.join(d, "tmux.calls")) as f:
                calls = f.read().splitlines()
        return done.returncode, done.stderr, calls

    def test_a_server_caught_exiting_is_tried_again(self) -> None:
        rc, err, calls = self.run_new(["server exited unexpectedly"] * 2)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(calls, ["-L sock new-session -d -s fw-x bash run.sh"] * 3)

    def test_any_other_refusal_is_final_and_keeps_its_message(self) -> None:
        rc, err, calls = self.run_new(["duplicate session: fw-x", "server exited unexpectedly"])
        self.assertEqual((rc, err, len(calls)), (1, "duplicate session: fw-x\n", 1))

    def test_a_server_that_keeps_exiting_refuses_after_five_tries(self) -> None:
        rc, err, calls = self.run_new(["server exited unexpectedly"] * 9)
        self.assertEqual((rc, err, len(calls)), (1, "server exited unexpectedly\n", 5))


@unittest.skipIf(shutil.which("bash") is None or shutil.which("tmux") is None, "no bash or no tmux")
class TmWorker(unittest.TestCase):
    """farside.HELPERS' tm_worker: a worker's session, tried again only once nothing can have
    started (#716), against a real tmux server on a scratch socket. The stand-in tmux answers the
    n-th new-session as answers[n] says (past the list it is the real one): `none`, an exiting
    server that created nothing; `created`, one that created the session first; `ran`, one whose
    session's command passed the start fence before the session went; `other`, any other refusal."""

    STAND_IN = r"""#!/bin/sh
case " $* " in *" new-session "*)
  n=0; [ ! -e "$0.calls" ] || n=$(($(wc -l < "$0.calls")))
  for a; do [ "$a" = ';' ] && break; last=$a; done; printf '%s\n' "$last" >> "$0.calls"
  how=$(cat "$(dirname "$0")/answer$n" 2>/dev/null)
  case "$how" in
    none) echo "server exited unexpectedly" >&2; exit 1 ;;
    created) "$REAL_TMUX" "$@" || exit 1; echo "server exited unexpectedly" >&2; exit 1 ;;
    ran)
      "$REAL_TMUX" "$@" || exit 1
      f=${last#rmdir }; f=${f%% *}; i=0
      while [ -d "$f" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
      "$REAL_TMUX" -L "$TMUX_SOCKET" kill-session -t =iw-w; echo "server exited unexpectedly" >&2; exit 1 ;;
    other) echo "duplicate session: iw-w" >&2; exit 1 ;;
  esac ;;
esac
exec "$REAL_TMUX" "$@"
"""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="fw-tmw.")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.sock = f"fwtest-tmw-{os.getpid()}"
        self.real = shutil.which("tmux") or "tmux"
        self.addCleanup(subprocess.run, [self.real, "-L", self.sock, "kill-server"], capture_output=True, check=False)
        self.rec = os.path.join(self.dir, "rec")
        os.mkdir(self.rec)
        with open(os.path.join(self.rec, "run.sh"), "w") as f:
            f.write(f"echo ran >> {shlex.quote(os.path.join(self.rec, 'ran'))}\nexec sleep 30\n")
        os.mkdir(os.path.join(self.dir, "bin"))
        self.tmux = os.path.join(self.dir, "bin", "tmux")
        with open(self.tmux, "w") as f:
            f.write(self.STAND_IN)
        os.chmod(self.tmux, 0o755)

    def start(self, answers: list[str]) -> tuple[int, str, list[str]]:
        """tm_worker w against the stand-in; returns its status, stderr and each try's command."""
        for i, answer in enumerate(answers):
            with open(os.path.join(self.dir, "bin", f"answer{i}"), "w") as f:
                f.write(answer + "\n")
        env = {
            **os.environ, "PATH": os.path.dirname(self.tmux) + os.pathsep + os.environ["PATH"],
            "TMUX_SOCKET": self.sock, "STATE": self.dir, "REAL_TMUX": self.real, "REC": self.rec,
        }  # fmt: skip
        done = subprocess.run(
            ["bash", "-c", farside.HELPERS + 'tm_worker w "$REC"'], env=env, capture_output=True, text=True, check=False
        )
        calls = []
        if os.path.exists(self.tmux + ".calls"):
            with open(self.tmux + ".calls") as f:
                calls = f.read().splitlines()
        return done.returncode, done.stderr, calls

    def runs(self, want: int = 0) -> int:
        """How many times run.sh started, waiting up to 5 s for it to reach <want>."""
        n = 0
        for _ in range(50):
            with contextlib.suppress(FileNotFoundError), open(os.path.join(self.rec, "ran")) as f:
                n = len(f.read().splitlines())
            if n >= want:
                break
            time.sleep(0.1)
        return n

    def sessions(self) -> int:
        done = subprocess.run(
            [self.real, "-L", self.sock, "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True, check=False
        )
        return done.stdout.splitlines().count("iw-w")

    def fences(self) -> list[str]:
        return [n for n in os.listdir(self.rec) if n.startswith("start.")]

    def cold_env(self) -> dict[str, str]:
        """Observe the real server at each worker new-session, even when a restart would win the race."""
        root = Path(self.dir)
        peer = [self.real, "-L", self.sock]
        self.assertNotEqual(subprocess.run([*peer, "show-environment", "-g"], capture_output=True).returncode, 0)
        for tool, body in {
            "git": "echo password=fixture",
            "gh": "echo fixture",
            "codex": """echo '{"type":"thread.started","thread_id":"fixture"}'
exec sleep 30""",
            "tmux": r"""
case " $* " in *" new-session "*" -s iw-w "*)
  sessions=$("$REAL_TMUX" -L "$TMUX_SOCKET" list-sessions -F '#{pid} #{session_name}' 2>/dev/null)
  printf '%s\n' "$sessions" >> "$STATE/attempts"
  [ -z "${REFUSE_WORKER:-}" ] || exit 1 ;;
*" kill-session -t =fw-ghprobe-"*) : > "$STATE/released" ;;
esac
exec "$REAL_TMUX" -f /dev/null "$@"
""",
        }.items():
            path = root / "bin" / tool
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        env = {
            "PATH": str(root / "bin") + os.pathsep + os.environ["PATH"], "HOME": self.dir, "SHELL": "/bin/sh",
            "STATE": self.dir, "BOX": "far", "BOX_IS_LOCAL": "0", "REAL_TMUX": self.real, "TMUX_SOCKET": self.sock,
        }
        if "TMUX_TMPDIR" in os.environ:
            env["TMUX_TMPDIR"] = os.environ["TMUX_TMPDIR"]
        return env

    def cold_start(self, *, resume: bool = False, refuse: bool = False) -> None:
        root = Path(self.dir)
        env = self.cold_env()
        (root / "incoming").mkdir()
        (root / "incoming/w-stamp.md").write_text("hello\n")
        if resume:
            record = root / "workers/w"
            record.mkdir(parents=True)
            (record / "meta").write_text(f"kind=codex\ncwd={root}\nsession=cold-{root.name}\nresumes=0\n")
            (record / "stream.jsonl").touch()
            (record / "exit").write_text("0\n")
            if refuse:
                (record / "run.sh").mkdir()
            script = farside.UNSTICK
            args = words(farside.UNSTICK_ARGS, name="w", kill="0", stamp="stamp", mid="mid", dwait="5", given="1")
        else:
            script = farside.LAUNCH
            args = launch_words("w", cwd=self.dir)
            if refuse:
                env["REFUSE_WORKER"] = "1"
        done = subprocess.run(
            ["bash", "-s", "--", *args], input=farside.HELPERS + farside.ghprobe("5") + script,
            env=env, capture_output=True, text=True, timeout=30,
        )
        after = subprocess.run([self.real, "-L", self.sock, "list-sessions", "-F", "#{pid} #{session_name}"],
                               capture_output=True, text=True)
        if refuse:
            self.assertEqual(done.returncode, 1, done)
            self.assertIn("cannot write" if resume else "LAUNCH REFUSED far/w: tmux failed", done.stdout)
            self.assertEqual((root / "attempts").exists(), not resume)
            # The orphan fallback could win the race after exit. Require the launcher's own release.
            self.assertTrue((root / "released").exists())
            self.assertEqual(after.stdout, "")
        else:
            self.assertEqual(done.returncode, 0, done)
            self.assertIn("RESUMED far/w" if resume else "LAUNCHED far/w", done.stdout)
            self.assertRegex(after.stdout, r"^\d+ iw-w\n\Z")
            self.assertRegex((root / "attempts").read_text(), rf"^{after.stdout.split()[0]} fw-ghprobe-\d+\n\Z")

    @unittest.skipUnless(shutil.which("jq"), "Codex launch reads the thread ID with jq")
    def test_cold_launch_uses_the_probe_server_without_a_retry(self) -> None:
        self.cold_start()

    @unittest.skipUnless(shutil.which("jq") and shutil.which("git"), "a launch over a git checkout, its thread ID read with jq")
    def test_a_plan_only_record_names_the_head_the_worker_reads(self) -> None:
        """PLAN ONLY's ``startup_head`` is read after the launch's last probe: here that probe itself
        moves the checkout's HEAD, past both the pinned base and what the preparation saw. The
        worker's own git reads the same commit, though its caller's GIT_DIR is another repository's."""
        self.plan_only_start(server_first=False)

    @unittest.skipUnless(shutil.which("jq") and shutil.which("git"), "a launch over a git checkout, its thread ID read with jq")
    def test_a_plan_only_worker_reads_its_head_on_a_server_holding_a_foreign_git_dir(self) -> None:
        self.plan_only_start(server_first=True)

    def commit(self, repo: Path, message: str) -> str:
        """An empty commit in ``repo``, a repository made when absent."""
        real = shutil.which("git") or "git"
        if not repo.exists():
            subprocess.run([real, "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run([real, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                        "commit", "-q", "--allow-empty", "-m", message], check=True)
        return subprocess.run([real, "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def plan_only_start(self, *, server_first: bool) -> None:
        root = Path(self.dir)
        env = self.cold_env()
        real = shutil.which("git") or "git"
        repo = root / "repo"
        base, later = self.commit(repo, "base"), self.commit(repo, "later")
        subprocess.run([real, "-C", str(repo), "reset", "-q", "--hard", base], check=True)
        (root / "bin/git").write_text(
            f'#!/bin/sh\ncase " $* " in *" credential "*) echo password=fixture ;; *) exec {shlex.quote(real)} "$@" ;; esac\n')
        (root / "bin/gh").write_text(
            f"#!/bin/sh\nunset GIT_DIR\n{shlex.quote(real)} -C {shlex.quote(str(repo))} update-ref HEAD {later}\necho fixture\n")
        (root / "bin/codex").write_text(
            "#!/bin/sh\necho '{\"type\":\"thread.started\",\"thread_id\":\"fixture\"}'\n"
            f"git rev-parse HEAD > {shlex.quote(str(root / 'worker-head.new'))}\n"
            f"mv {shlex.quote(str(root / 'worker-head.new'))} {shlex.quote(str(root / 'worker-head'))}\nexec sleep 30\n")
        self.commit(root / "other", "another repository's")
        env["GIT_DIR"] = str(root / "other/.git")
        if server_first:
            subprocess.run([self.real, "-L", self.sock, "-f", "/dev/null", "new-session", "-d", "-s", "holder", "sleep 60"],
                           env=env, check=True)
            del env["GIT_DIR"]
        (root / "incoming").mkdir()
        (root / "incoming/w-stamp.md").write_text("hello\n")
        args = launch_words("w", cwd=str(repo), base=base, target="o/r", plan_only="1")
        done = subprocess.run(["bash", "-s", "--", *args], input=farside.HELPERS + farside.ghprobe("5") + farside.LAUNCH,
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done)
        meta = (root / "workers/w/meta").read_text().splitlines()
        self.assertEqual([line for line in meta if line.startswith("startup_head=")], [f"startup_head={later}"])
        self.assertIn(f" startup_head={later} cwd=", done.stdout)
        for _ in range(50):
            if (root / "worker-head").exists():
                break
            time.sleep(0.1)
        self.assertEqual((root / "worker-head").read_text(), later + "\n")

    @unittest.skipUnless(shutil.which("git"), "a launch over a git checkout")
    def test_a_fresh_worktree_is_the_requested_repositorys_under_a_foreign_git_dir(self) -> None:
        """The fetch resolves, and the worktree is added to, the ``--repo`` given: with the gate
        deferred no fetched-tip comparison would notice another repository's."""
        root = Path(self.dir)
        real = shutil.which("git") or "git"
        self.commit(root / "origin", "the project's")
        subprocess.run([real, "clone", "-q", str(root / "origin"), str(root / "repo")], check=True)
        self.commit(root / "foreign-origin", "another project's")
        subprocess.run([real, "clone", "-q", str(root / "foreign-origin"), str(root / "foreign")], check=True)
        want = self.commit(root / "origin", "the project's, later")
        env = {**os.environ, "STATE": self.dir, "BOX": "far", "BOX_IS_LOCAL": "0", "TMUX_SOCKET": self.sock,
               "GIT_DIR": str(root / "foreign/.git")}

        def far(script: str, *args: str) -> str:
            done = subprocess.run(["bash", "-s", "--", *args], input=farside.HELPERS + farside.ghprobe("5") + script,
                                  env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done)
            return done.stdout.splitlines()[-1]

        with half_made_worktree(str(root / "repo"), of="fetch") as fetches:  # another add's (ludics#2241)
            env["PATH"] = os.environ["PATH"]
            self.assertEqual(far(farside.LAUNCH_FETCH, *words(farside.LAUNCH_FETCH_ARGS, repo=str(root / "repo"), base="origin/main", fetch_timeout="10")), want)
            self.assertEqual(len(fetches()), 2)
        with half_made_worktree(str(root / "repo")) as adds:  # another add's (ludics#2187)
            env["PATH"] = os.environ["PATH"]
            made = far(farside.LAUNCH_PREPARE, *launch_words("w", repo=str(root / "repo"), branch="claude/w", base=want, target="o/r", plan_only="1"))
            self.assertEqual(len(adds()), 2)
        read = subprocess.run([real, "-C", made, "rev-parse", "HEAD", "--path-format=absolute", "--git-common-dir"],
                              check=True, capture_output=True, text=True).stdout.splitlines()
        self.assertEqual((read[0], os.path.realpath(read[1])), (want, os.path.realpath(root / "repo/.git")))

    @unittest.skipUnless(shutil.which("git"), "a launch over a git checkout")
    def test_a_relative_repo_gets_its_worktree_beside_it(self) -> None:
        root = Path(os.path.realpath(self.dir))
        want = self.commit(root / "repo", "base")
        (root / "repo/src").mkdir()
        (root / "links").mkdir()
        (root / "links/repo").symlink_to(root / "repo")
        (root / "links/git").symlink_to(root / "repo/.git")
        env = {**os.environ, "STATE": self.dir, "BOX": "far", "BOX_IS_LOCAL": "0", "TMUX_SOCKET": self.sock,
               "CDPATH": str(root / "links")}

        def prepared(name: str, repo: str, where: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(["bash", "-s", "--", *launch_words(name, repo=repo, branch=f"claude/{name}", base=want, target="o/r",
                                                               plan_only="1")], input=farside.HELPERS + farside.ghprobe("5") + farside.LAUNCH_PREPARE,
                                  cwd=where, env=env, capture_output=True, text=True, timeout=30)

        for name, repo, where in (("name", "repo", root), ("dot", ".", root / "repo"), ("link", "repo", root / "links"),
                                  ("up", "../repo", root / "links"), ("parent", "links/git/..", root),
                                  ("sub", "repo/src", root), ("subdot", ".", root / "repo/src"),
                                  ("absolute", str(root / "repo"), root / "links")):
            with self.subTest(name):
                done = prepared(name, repo, where)
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1:]), (0, [str(root / "repo-worktrees" / name)]), done)
        self.assertEqual(sorted(os.listdir(root / "repo")), [".git", "src"], "nothing is made inside the checkout")
        done = prepared("none", "none", root)
        self.assertEqual((done.returncode, done.stdout), (1, "LAUNCH REFUSED far/none: no git checkout at none\n"))

    @unittest.skipUnless(shutil.which("git"), "a launch over a git checkout")
    def test_a_relative_repo_whose_root_ends_in_a_newline_is_refused(self) -> None:
        """Read without that newline, its path is the clone's beside it."""
        root = Path(os.path.realpath(self.dir))
        want = self.commit(root / "repo", "base")
        subprocess.run(["git", "clone", "-q", str(root / "repo"), str(root / "repo\n")], check=True)
        (root / "repo\n/src").mkdir()
        env = {**os.environ, "STATE": self.dir, "BOX": "far", "BOX_IS_LOCAL": "0", "TMUX_SOCKET": self.sock}
        done = subprocess.run(["bash", "-s", "--", *launch_words("w", repo=".", branch="claude/w", base=want, target="o/r", plan_only="1")],
                              input=farside.HELPERS + farside.ghprobe("5") + farside.LAUNCH_PREPARE,
                              cwd=root / "repo\n/src", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout),
                         (1, "LAUNCH REFUSED far/w: the path of the checkout at . is empty or holds a newline\n"))
        self.assertEqual([name for name in os.listdir(root) if "worktrees" in name], [])
        for clone in ("repo", "repo\n"):
            branches = subprocess.run(["git", "-C", str(root / clone), "branch", "--list", "claude/w"], check=True, capture_output=True)
            self.assertEqual(branches.stdout, b"")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root enters any directory")
    def test_a_checkout_that_cannot_be_entered_starts_nothing(self) -> None:
        """Unresolved, its path would be empty, and the launcher's own directory's commit recorded."""
        root = Path(self.dir)
        env = self.cold_env()
        self.commit(root / "launcher", "the launcher's own")
        closed = root / "closed"
        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        (root / "incoming").mkdir()
        (root / "incoming/w-stamp.md").write_text("hello\n")
        args = launch_words("w", cwd=str(closed), target="o/r", plan_only="1")
        done = subprocess.run(["bash", "-s", "--", *args], input=farside.HELPERS + farside.ghprobe("5") + farside.LAUNCH,
                              cwd=root / "launcher", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout), (1, f"LAUNCH REFUSED far/w: cannot enter {closed}\n"))
        self.assertFalse((root / "workers/w").exists())
        self.assertFalse((root / "attempts").exists(), "no worker session was tried")

    def test_cold_resume_uses_the_probe_server_without_a_retry(self) -> None:
        self.cold_start(resume=True)

    def test_refusal_between_probe_and_resume_releases_the_probe(self) -> None:
        self.cold_start(resume=True, refuse=True)

    def test_refused_worker_session_releases_the_launch_probe(self) -> None:
        self.cold_start(refuse=True)

    def test_held_probe_reaps_itself_after_launcher_death(self) -> None:
        # A dead pane stays visible unless the probe explicitly ends its own session.
        script = farside.HELPERS + farside.ghprobe("5") + r"""
tmux_gh_check "" hold || exit 1
tm set-option -w -t "=$tmux_gh_session:" remain-on-exit on || exit 2
kill -KILL "$$"
"""
        done = subprocess.run(["bash", "-s"], input=script, env=self.cold_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, -9, done)
        for _ in range(50):
            after = subprocess.run([self.real, "-L", self.sock, "list-sessions"], capture_output=True, text=True)
            if not after.stdout:
                return
            time.sleep(0.1)
        self.fail("probe outlived its launcher")

    def test_tries_that_created_nothing_are_retried_and_their_late_commands_start_nothing(self) -> None:
        rc, err, calls = self.start(["none", "none"])
        self.assertEqual((rc, err, len(calls)), (0, "", 3))
        self.assertEqual((self.runs(1), self.sessions()), (1, 1))
        for c in calls[:2]:  # a server that had forked a refused try after all, running it now
            self.assertNotEqual(subprocess.run(["sh", "-c", c], capture_output=True, check=False).returncode, 0)
        time.sleep(0.3)
        self.assertEqual((self.runs(), self.fences()), (1, []))

    def test_a_session_the_exiting_server_created_is_taken_with_no_retry(self) -> None:
        rc, _, calls = self.start(["created"])
        self.assertEqual((rc, len(calls)), (0, 1))
        self.assertEqual((self.runs(1), self.sessions()), (1, 1))

    def test_exiting_server_with_another_records_session_is_not_success(self) -> None:
        peer = [self.real, "-L", self.sock]
        subprocess.run([*peer, "new-session", "-d", "-s", "iw-w", "sleep 30", ";",
                        "set-option", "-t", "=iw-w:", "@iw-owner", "peer"], check=True)
        rc, err, calls = self.start(["none"])
        self.assertEqual((rc, len(calls), self.runs(), self.fences()), (1, 2, 0, []), err)
        owner = subprocess.check_output([*peer, "show-options", "-v", "-t", "=iw-w:", "@iw-owner"], text=True)
        self.assertEqual(owner.strip(), "peer")

    def test_owner_follows_the_record_through_an_alias_and_is_rechecked_at_stop(self) -> None:
        os.symlink(self.rec, os.path.join(self.dir, "w"))
        rc, err, _ = self.start([])
        self.assertEqual(rc, 0, err)
        done = subprocess.run(
            ["bash", "-c", farside.HELPERS + r"""
WORKERS=$STATE
alive w && owner=$(session_owner w) && [ -n "$owner" ] || exit 2
tm set-option -t =iw-w: @iw-owner peer || exit 3
stop_owned iw-w "$owner"
"""], env={**os.environ, "STATE": self.dir, "TMUX_SOCKET": self.sock},
            capture_output=True, text=True, check=False,
        )
        self.assertEqual((done.returncode, self.sessions()), (1, 1), done.stderr)

    def test_a_run_that_started_before_its_session_went_is_not_retried(self) -> None:
        rc, err, calls = self.start(["ran"])
        self.assertEqual((rc, err, len(calls)), (2, "server exited unexpectedly\n", 1))
        self.assertEqual((self.sessions(), self.fences()), (0, []))

    def test_any_other_refusal_is_final_and_leaves_no_fence(self) -> None:
        rc, err, calls = self.start(["other", "none"])
        self.assertEqual((rc, err, len(calls)), (1, "duplicate session: iw-w\n", 1))
        self.assertEqual((self.runs(), self.sessions(), self.fences()), (0, 0, []))

    def test_a_server_that_keeps_exiting_refuses_after_five_tries(self) -> None:
        os.mkdir(os.path.join(self.rec, "start.stale"))  # a fence a session never passed
        rc, err, calls = self.start(["none"] * 9)
        self.assertEqual((rc, err, len(calls)), (1, "server exited unexpectedly\n", 5))
        self.assertEqual((self.runs(), self.sessions(), self.fences()), (0, 0, []))


@unittest.skipIf(os.name == "nt", "process groups")
class CodexAsk(unittest.TestCase):
    """farside.CODEX_ASK against a codex that answers as 0.180.0 did (preflight.py's CODEX FOR THE LOCAL REVIEW)."""

    DEAD = '{"id":1,"error":{"code":-32603,"message":"failed to fetch codex rate limits: GET usage failed: 401 Unauthorized"}}'

    def ask(self, app: str, turn: str = "", *, bound: str = "20") -> tuple[str, list[str]]:
        """The word, and which codex commands ran. ``app`` and ``turn`` are shell text."""
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d, "codex")
            fake.write_text(f"#!/bin/sh\necho \"$1\" >> '{d}/ran'\ncase $1 in\n"
                            f"app-server) while read -r ask; do case $ask in *rateLimits/read*) {app or ':'} ;; esac; done ;;\n"
                            f"exec) cat > /dev/null; {turn or ':'} ;;\nesac\n")
            fake.chmod(0o755)
            done = subprocess.run([sys.executable, "-c", farside.CODEX_ASK, bound], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"})
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            return done.stdout.strip(), Path(d, "ran").read_text().split()

    def test_only_codexs_own_word_makes_a_login_ended_and_only_a_401_costs_a_turn(self) -> None:
        def says(line: str) -> str:
            return f"echo '{line}'"

        def failed(why: str) -> str:
            return says('{"type":"turn.failed","error":{"message":"' + why + '"}}')

        one, both = ["app-server"], ["app-server", "exec"]
        for name, app, turn, want in (
                ("works", says('{"id":1,"result":{"ordinaryUsageAllowed":true}}'), "", ("ok", one)),
                ("an older codex's answer", says('{"id":1,"result":{"rateLimits":{}}}'), "", ("ok", one)),
                ("over its limit", says('{"id":1,"result":{"ordinaryUsageAllowed":false}}'), "", ("limited", one)),
                ("no login", says('{"id":1,"error":{"message":"codex account authentication required to read rate limits"}}'), "", ("none", one)),
                ("offline", says('{"id":1,"error":{"message":"failed to fetch codex rate limits: error sending request"}}'), "", ("unknown", one)),
                ("no such method", says('{"id":1,"error":{"message":"unknown variant"}}'), "", ("unknown", one)),
                ("ended", says(self.DEAD), failed("Your access token could not be refreshed. Please log out and sign in again."), ("ended", both)),
                ("a 401 a turn renews", says(self.DEAD), says('{"type":"turn.completed"}'), ("ok", both)),
                ("a 401, then another failure", says(self.DEAD), failed("You have hit your usage limit."), ("unknown", both)),
                ("a 401, then no end of a turn", says(self.DEAD), says('{"type":"error","message":"sign in again"}'), ("unknown", both)),
                ("noise, then an answer", f"echo noise; echo '[1]'; {says(self.DEAD)}", failed("x"), ("unknown", both)),
                ("gone without an answer", "exit 3", "", ("unknown", one))):
            with self.subTest(name):
                self.assertEqual(self.ask(app, turn), want)

    def test_a_codex_that_does_not_answer_is_unknown_within_the_bound(self) -> None:
        began = time.monotonic()
        self.assertEqual(self.ask("sleep 50", bound="1"), ("unknown", ["app-server"]))
        self.assertLess(time.monotonic() - began, 20)


@unittest.skipIf(shutil.which("bash") is None, "no bash")
class FleetPython(unittest.TestCase):
    """farside.FLEET_PYTHON: the box's first Python >= 3.12 in scripts/py's order, or what each
    candidate was."""

    def probe(self, candidates: list[str]) -> tuple[int, str]:
        env = {**os.environ, "LUDICS_PY_CANDIDATES": "\n".join(candidates)}
        done = subprocess.run(
            ["bash", "-c", farside.FLEET_PYTHON + "fleet_python"], env=env, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stdout

    def test_the_first_qualifying_candidate_wins_and_the_rest_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            old = os.path.join(d, "old")
            with open(old, "w") as f:
                f.write("#!/bin/sh\necho 3.9.6; exit 1\n")
            junk = os.path.join(d, "junk")
            with open(junk, "w") as f:
                f.write("#!/bin/sh\nexit 3\n")
            os.chmod(old, 0o755)
            os.chmod(junk, 0o755)
            missing = os.path.join(d, "missing")
            rc, out = self.probe([missing, old, junk, "no-such-python-on-path"])
            self.assertEqual(rc, 1)
            self.assertEqual(
                out,
                f"tried {missing}: absent, {old} ({old}): Python 3.9.6, older than 3.12,"
                f" {junk} ({junk}): did not run as Python (exit 3), no-such-python-on-path: not on PATH",
            )
            rc, out = self.probe([old, sys.executable])
            self.assertEqual((rc, out), (0, sys.executable))

    def test_the_default_order_is_scripts_pys_own(self) -> None:
        # The far side cannot run scripts/py's probe from the coordinator's checkout, so it holds the
        # order as data; this pins that data to scripts/py's text, the launcher fallback included.
        with open(os.path.join(ROOT, "scripts", "py"), encoding="utf-8") as f:
            text = f.read()
        loop = re.search(r"^  for candidate in (.*?); do$", text, re.MULTILINE | re.DOTALL)
        launcher = re.search(r"^    if try py (\S+) \|\| try py (\S+); then", text, re.MULTILINE)
        assert loop is not None and launcher is not None, "scripts/py's candidate loop moved"
        self.assertEqual(tuple(shlex.split(loop.group(1).replace("\\\n", " "))), farside.PY_CANDIDATES)
        self.assertEqual(launcher.groups(), farside.PY_LAUNCHER_ARGS)

    def test_under_git_bash_the_launcher_comes_last_and_names_its_interpreter(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for name, body in (
                ("uname", "echo MINGW64_NT-10.0-19045"),
                # The launcher: no 3.12 here, a 3.13 for -3; asked for its executable, a Windows path.
                ("py", 'case "$1 $3" in "-3.12 "*) exit 103 ;; *executable*) printf "C:\\\\Py313\\\\python.exe\\r\\n" ;; *) echo 3.13.1 ;; esac'),
                ("cygpath", '[ "$1" = -u ] && echo "/c/Py313/python.exe"'),
            ):
                with open(os.path.join(d, name), "w") as f:
                    f.write(f"#!/bin/sh\n{body}\n")
                os.chmod(os.path.join(d, name), 0o755)
            # Every built-in candidate misses (this box has some of them), so the launcher is asked.
            script = (
                farside.FLEET_PYTHON
                + 'eval "orig_$(declare -f fleet_py_try)"\n'
                + 'fleet_py_try() { [ "$1" = py ] || { fleet_py_tried="$fleet_py_tried, $1: absent"; return 1; }; orig_fleet_py_try "$@"; }\n'
                + "fleet_python"
            )
            env = {k: v for k, v in os.environ.items() if k != "LUDICS_PY_CANDIDATES"}
            env["PATH"] = d + os.pathsep + "/usr/bin:/bin"
            done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
            self.assertEqual((done.returncode, done.stdout), (0, "/c/Py313/python.exe"))
            # A LUDICS_PY_CANDIDATES list replaces the order, the launcher included, as in scripts/py.
            env["LUDICS_PY_CANDIDATES"] = "python9"
            done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
            self.assertEqual((done.returncode, done.stdout), (1, "tried python9: absent"))
            del env["LUDICS_PY_CANDIDATES"]
            os.remove(os.path.join(d, "py"))
            done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 1)
            self.assertTrue(done.stdout.endswith(", py -3.12: not on PATH, py -3: not on PATH"), done.stdout)


if __name__ == "__main__":
    unittest.main()

"""Mixed-wave profiles and CLI launch."""

import contextlib
import dataclasses
import fcntl
import io
import json
import os
import shutil
import shlex
import subprocess
import tempfile
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from ludics.fleetworker import boardstore, farside, farsideclose, gate, takeover, wave, wavelaunch, waveprep, workers
from ludics.fleetworker.boardstore import NO_BOARD_EXIT
from ludics.fleetworker.config import Config
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.fleetworker.wavebrief import Part
from ludics.fleetworker.board import payload_of as board_payload_of
from ludics.tests.fake import Answer, FakeTool, When, git_warning_once
from ludics.tests.test_fleetworker_registry import supply_facts
from ludics.tests.wave_harness import C, MIXED, SPLIT, WaveDirCase, captured, git, placed, placed_in, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule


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
        record = wavelaunch.record_of(m["launch"])
        self.assertIsNotNone(record)
        # A key a newer prep adds, to the record or to a leg, changes nothing an older reader sees (ludics#2114).
        leg = {"box": "gpu-box", "suffix": "gpu", "worktree": "/w", "standing": "s"}
        legged = wavelaunch.record_of({**m["launch"], "legs": [leg]})
        self.assertIsNotNone(legged)
        self.assertEqual(wavelaunch.record_of({**m["launch"], "extra": 1}), record)
        self.assertEqual(wavelaunch.record_of({**m["launch"], "legs": [{**leg, "extra": 1}]}), legged)
        self.assertIsNone(wavelaunch.record_of({**{k: v for k, v in m["launch"].items() if k != "host"}, "extra": 1}),
                          "a known key missing is still no record")

    def issue_number_split(self, split: Any = SPLIT) -> None:
        data = wave_data(self.dir, split=split, **MIXED)
        data["profiles"] = {**MIXED["profiles"], "neon": {"transport": "cli", "kind": "gemini", "model": "gemini-4-neon-high"},
                            "neon-bare": {"transport": "cli", "kind": "gemini"},
                            "sol-native": {"transport": "subagent", "kind": "codex", "model": "gpt-6.1-sol", "effort": "medium"},
                            "sol-bare": {"transport": "subagent", "kind": "codex", "model": "gpt-6.1-sol"},
                            "sol-default": {"transport": "subagent", "kind": "codex", "effort": "medium"},
                            "sol-unset": {"transport": "subagent", "kind": "codex"},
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
                    self.assertNotIn("WAVE PREP NOTE", err, "the arm's own profile, and one of its kind, model and effort")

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

    def test_issue_number_split_notes_an_effort_the_arm_or_the_worker_leaves_unnamed(self) -> None:
        """wave ab counts a row in its declared arm only when both name the effort (ludics#2106)."""
        def note(task: str, who: str) -> str:
            return (f"WAVE PREP NOTE {task}: no effort is named by {who}: wave ab will not count this row in the split's"
                    " declared arm.\n")

        self.issue_number_split()
        with self.world():
            rc, out, err = self.prep("t43", "--base", "main", "--profile", "sol-bare")
            self.assertEqual(rc, 0, out + err)
            self.assertIn("WAVE PREP t43: ready:", out)
            self.assertEqual(err, note("t43", "the worker's profile sol-bare"))
            rc, out, err = self.prep("t42", "--base", "main", "--profile", "neon")
            self.assertEqual((rc, err), (0, ""), "a gemini model's slug carries its effort")
            self.issue_number_split({**SPLIT, "odd": "sol-bare"})
            for task, profile, who in (("t45", "sol-bare", "the arm's profile sol-bare"),
                                       ("p8", "sol", "the arm's profile sol-bare")):
                with self.subTest(task=task):
                    source = ("--source", "43") if task == "p8" else ()
                    rc, out, err = self.prep(task, "--base", "main", "--profile", profile, *source)
                    self.assertEqual(rc, 0, out + err)
                    self.assertEqual(err, note(task, who))

    def test_issue_number_split_notes_a_model_the_arm_or_the_worker_leaves_unnamed(self) -> None:
        """wave ab counts a row in its declared arm only when both name the model, gemini included (ludics#2188)."""
        tail = ": wave ab will not count this row in the split's declared arm.\n"
        both = {**SPLIT, "odd": "sol-unset", "even": "neon-bare"}
        cases = (("t42", "neon-bare", SPLIT, "no model is named by the worker's profile neon-bare"),
                 ("t43", "sol-default", SPLIT, "no model is named by the worker's profile sol-default"),
                 ("t45", "sol-unset", SPLIT, "no model is named by the worker's profile sol-unset and no effort is named by"
                                             " the worker's profile sol-unset"),
                 ("p8", "neon-bare", both, "no model is named by the arm's profile neon-bare"),
                 ("p9", "neon", both, "no model is named by the arm's profile neon-bare"),
                 ("p10", "sol-default", both, "no model is named by the arm's profile sol-unset or the worker's profile"
                                              " sol-default and no effort is named by the arm's profile sol-unset"))
        self.write("tasks/p9.md", "# Task @@T@@\n")
        self.write("tasks/p10.md", "# Task @@T@@\n")
        with self.world():
            for task, profile, split, said in cases:
                with self.subTest(task=task, profile=profile):
                    self.issue_number_split(split)
                    source = ("--source", "43" if task == "p10" else "42") if task.startswith("p") else ()
                    rc, out, err = self.prep(task, "--base", "main", "--profile", profile, *source)
                    self.assertEqual(rc, 0, out + err)
                    self.assertIn(f"WAVE PREP {task}: ready:", out)
                    self.assertEqual(err, f"WAVE PREP NOTE {task}: {said}{tail}")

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
                          "kind": "gemini", "model": "gemini-4-neon-high", "effort": ""})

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
            rc, out, err = self.prep(*args, json.dumps({**approval, "until": "noon"}))
            self.assertEqual((rc, self.shim_calls), (2, []), out + err)
            self.assertIn('needs the saved reassignment object from prep; this one has unknown key(s) "until"', err)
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
            rc, out, err = self.prep(*args, json.dumps({**held, "dropped": "x"}))
            self.assertEqual(rc, waveprep.CONFIG_CHANGED, "a key the driver sent and this prep does not know: " + out + err)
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

    def test_a_key_only_a_newer_preps_config_has_is_no_drift(self) -> None:
        """ludics#2114: a running driver sends the keys it knows, and prep compares those alone."""
        held = waveprep.launch_config(wave.load_wave(self.path, "prep"), "sol")
        with self.world(), mock.patch.object(waveprep, "launch_config", return_value={**held, "added": "x"}):
            args = ["t42", "--base", "main", "--profile", "sol", "--host", "far", "--driver-config"]
            rc, out, err = self.prep(*args, json.dumps({**held, "agent_host": "mini"}))
            self.assertEqual(rc, waveprep.CONFIG_CHANGED, out + err)
            self.assertNotIn("added", out)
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

    def test_a_plan_only_launch_defers_the_gate_and_sets_the_rows_plan_gate(self) -> None:
        """wavelaunch.py's PLAN ONLY (ludics#2040): an ordinary launch but for the option and the field."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box", "--plan-gate")[0], 0)
            self.shim_calls.clear()
            self.shim_rc = {"board set": 4}
            rc, out, err = self.start("t42", "--plan-only", "--status", os.path.join(self.dir, "s.json"))
            self.assertEqual(rc, 3, out + err)
            launch, leg, board = self.shim_calls
            self.assertEqual(launch[launch.index("--status") + 2:launch.index("--") + 1], ["--plan-only", "--"])
            self.assertEqual(leg, ["execution", "run", f"{self.wavedir}/reserve/t42-gpu.json"], "its legs are reserved")
            self.assertEqual(board[5:8], ["state=launched", "standing=wv-t42-far-iterate wv-t42-gpu-box-iterate", "plan_gate=waiting"])
            self.assertIn("state=launched standing=wv-t42-far-iterate wv-t42-gpu-box-iterate plan_gate=waiting\n", out,
                          "a row that did not land is reconciled with its gate")
            self.assertEqual(self.manifest()["done"][-1], "launched far/w1-42")

    def test_a_plan_only_launch_refuses_a_task_prepared_without_the_plan_gate(self) -> None:
        """PLAN ONLY (ludics#2109): its brief tells no worker to wait for GO, so nothing starts."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            path, kept = os.path.join(self.wavedir, "prep", "t42.json"), self.manifest()
            self.assertNotIn("plan_gate", kept, "an ordinary prep's manifest is what it was")
            for said in ({}, {"plan_gate": False}, {"plan_gate": "yes"}):
                with self.subTest(said=said), open(path, "w") as f:
                    json.dump({**kept, **said}, f)
                self.shim_calls.clear()
                self.far_calls.clear()
                rc, out, _ = self.start("t42", "--plan-only")
                self.assertEqual((rc, self.shim_calls, self.far_calls), (1, [], []), out)
                self.assertIn("WAVE LAUNCH REFUSED t42: --plan-only, and ", out)
                self.assertIn("prepare it again with wave prep --plan-gate; nothing launched", out)
                self.assertEqual(self.manifest()["done"][-1], "ready")

    def test_an_ordinary_launch_of_a_plan_gated_task_says_on_its_row_that_it_waits(self) -> None:
        """Its brief waits for GO however it was started, so the driver's A PLAN GATE has to see it."""
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--plan-gate")[0], 0)
            self.assertIs(self.manifest()["plan_gate"], True)
            self.assertNotIn("plan_gate", self.manifest()["launch"], "an older driver fails to read a record with a new key")
            self.shim_calls.clear()
            rc, out, err = self.start()
            self.assertEqual(rc, 0, out + err)
            launch, board = self.shim_calls
            self.assertNotIn("--plan-only", launch)
            self.assertIn("plan_gate=waiting", board)

    def test_a_triage_owner_is_never_plan_only(self) -> None:
        with self.world(), mock.patch.object(waveprep, "triage_gate", return_value=(0, "h1")):
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far", "--triage", "owner of red abc")[0], 0)
            self.shim_calls.clear()
            rc, out, _ = self.start("t42", "--plan-only")
            self.assertEqual((rc, self.shim_calls, self.far_calls), (1, [], []), out)
            self.assertIn("WAVE LAUNCH REFUSED t42: a triage owner acts now", out)
            self.assertEqual(self.manifest()["done"][-1], "ready")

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
            self.assertIn("WAVE LAUNCH NOTE t42: the standing leg on gpu-box is not confirmed reserved (execution run exit 1)", out)
            self.assertIn("WAVE LAUNCH NOTE t42: the row is not confirmed set (board set exit 4): worktree=/home/u/repo-worktrees/w1-42"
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
            # What codex said of its login is launch's own field, copied from a status that reads (ludics#2446).
            for host, login in (("far", "ended"), ("other", None)):
                self.launch_status = {"exit": 6, "host": host, "worker": "w1-42", "outcome": "pre-start", "codex_login": "ended"}
                self.start("t42", "--status", status_file, "--launch-id", "wv-t42-3")
                st = wavelaunch.read_wave_launch_status(status_file, 6, "wv", "t42", "far", "wv-t42-3")
                assert st is not None
                self.assertEqual(st.get("codex_login"), login)
            # Only wave launch's own usage errors leave --status untouched.
            untouched = os.path.join(self.wavedir, "untouched.json")
            link = os.path.join(self.wavedir, "link.json")
            os.symlink(untouched, link)
            for bad, why in (
                (["--launch-id", "bad id", "--status", untouched], "--launch-id must be"),
                (["--status", "--launch-id"], "expected a value for --status"),
                (["--status", self.path], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "prep", "t42.json")], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "prep", "t42.lock")], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "briefs", "brief-t42.md")], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "reserve", "t42.json")], "names a file of its own"),
                (["--status", os.path.join(self.wavedir, "reserve", "t42-absent-leg.json")], "names a file of its own"),
                (["--status", link], "wave launch: --status names a new file or a regular one"),
                (["--status", os.path.join(self.wavedir, "no", "s.json")], "is written only into an existing directory"),
                (["--status", untouched, "--status", untouched], "at most once"),
                (["--launch-id", "wv-t42-1", "--launch-id", "wv-t42-2"], "at most once"),
            ):
                rc, _, err = self.start("t42", *bad)
                self.assertEqual(rc, 2, bad)
                self.assertIn(why, err)
            self.assertFalse(os.path.exists(untouched))
            # The wave file compared is the one opened: load_wave collapses link/.. where a stat traverses it.
            elsewhere = os.path.join(self.wavedir, "elsewhere", "deep")
            os.makedirs(elsewhere)
            dirlink = os.path.join(self.wavedir, "dirlink")
            os.symlink(elsewhere, dirlink)
            spelled = os.path.join(dirlink, "..", os.path.basename(self.path))
            rc, _, err = captured(wavelaunch.cmd_launch, self.cfg, [spelled, "t42", "--status", self.path])
            self.assertEqual(rc, 2)
            self.assertIn("names a file of its own", err)
            # A --status unwritable by the time it is written (its directory gone) emits a NOTE and keeps exit 6.
            self.launch = Done(6, "LAUNCH REFUSED far/w1-42: coordinator lease held by other\n")
            gone = os.path.join(self.wavedir, "gone")
            os.mkdir(gone)

            def removed(*_args: object) -> None:
                os.rmdir(gone)

            with mock.patch.object(wavelaunch, "ready_place", side_effect=removed):
                rc, _, err = self.start("t42", "--status", os.path.join(gone, "s.json"), "--launch-id", "wv-t42-3")
            self.assertEqual(rc, 6)
            self.assertIn("WAVE LAUNCH STATUS NOTE t42:", err)

    def test_far_side_preparation_exit_2_reports_pre_start(self) -> None:
        def launch(argv: list[str], **_: Any) -> Done:
            self.assertEqual(argv[1], "launch")
            spec = workers.parse_spec(self.cfg, argv[2:])
            rc, out, err = captured(workers.start, self.cfg, spec, False)
            self.assertEqual(rc, 2, out + err)
            return Done(rc, out + err)

        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            status = os.path.join(self.wavedir, "launch-status.json")
            with (mock.patch.object(wavelaunch, "run", side_effect=launch),
                  mock.patch.object(workers, "anchor_gate", return_value=0),
                  mock.patch.object(workers, "run_on", return_value=Done(2, "preparation failed\n")) as far):
                rc, out, err = self.start("t42", "--status", status, "--launch-id", "wv-t42-1")
            far.assert_called_once()
            self.assertIn(farside.LAUNCH_WORKTREE, far.call_args.args[2])
            self.assertIn("preparation failed", out)
            self.assertEqual(rc, 1, out + err)
            st = wavelaunch.read_wave_launch_status(status, rc, "wv", "t42", "far", "wv-t42-1")
            assert st is not None
            self.assertEqual(st["outcome"], "pre-start")
            self.assertEqual(self.manifest()["done"][-1], "ready")

    def test_child_exit_2_needs_proof_before_reporting_a_refusal(self) -> None:
        with self.world():
            self.assertEqual(self.prep("t42", "--base", "main", "--profile", "sol", "--host", "far")[0], 0)
            self.launch, self.result = Done(2, "LAUNCH REFUSED far/w1-42\n"), None
            status = os.path.join(self.wavedir, "launch-status.json")
            for i, (said, want) in enumerate((
                (None, "uncertain"), ((1, "pre-start"), "uncertain"), ((2, "started"), "uncertain"),
                ((2, "uncertain"), "uncertain"), ((2, "reserved"), "reserved"), ((2, "not-started"), "not-started"),
            )):
                with self.subTest(said=said):
                    self.launch_status = None if said is None else dict(exit=said[0], host="far", worker="w1-42", outcome=said[1])
                    launch_id = f"wv-t42-{i}"
                    rc, out, err = self.start("t42", "--status", status, "--launch-id", launch_id)
                    self.assertEqual(rc, 1 if want == "not-started" else 4, out + err)
                    if rc == 4:
                        detail = "left no readable status" if said is None or said[0] != 2 else f"reported {said[1]}"
                        self.assertEqual(out.splitlines()[-1], f"WAVE LAUNCH UNKNOWN t42: launch exit 2 {detail};"
                                         " read status far w1-42 and execution list before retrying")
                    else:
                        self.assertNotIn("WAVE LAUNCH UNKNOWN", out)
                    st = wavelaunch.read_wave_launch_status(status, rc, "wv", "t42", "far", launch_id)
                    assert st is not None
                    self.assertEqual(st["outcome"], want)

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
        self.assertEqual(row["fields"]["exec_hosts"], "far,gpu-box,rog")  # the copy kept for Flotilla...
        self.assertEqual(takeover.exec_hosts(row, "wv", "w1-42", []), ["rog", "far"], "...names the failed leg; the readers' does not")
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
        with git_warning_once():
            self.assertEqual(state(repo), f"worktree={self.base} dirty=unreadable\n", "one path listed is no whole count")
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

    def prep_both(self, *extra: str) -> None:
        """wavelaunch.py's THE BATCH (ludics#1690): two CLI tasks prepared on one base, each with a leg."""
        self.write("tasks/t44.md", "# Task @@T@@: @@ISSUE@@\n")
        for task in ("t42", "t44"):
            rc, out, err = self.prep(task, "--issue", task[1:], "--base", "main", "--profile", "sol", "--host", "far", "--legs", "gpu-box", *extra)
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

    def test_a_plan_only_batch_may_span_bases_but_no_other_repository(self) -> None:
        with self.world():
            self.prep_both("--plan-gate")
            path = os.path.join(self.wavedir, "prep", "t44.json")
            kept = self.manifest("t44")
            with open(path, "w") as f:
                json.dump({key: value for key, value in kept.items() if key != "plan_gate"}, f)
            rc, out, _ = self.start("t42", "t44", "--plan-only")
            self.assertEqual((rc, self.shim_calls), (1, []), out)
            self.assertIn("WAVE LAUNCH REFUSED t44: --plan-only, and ", out, "one task without the part holds the batch")
            for key, value, what in (("repository", "o/other", "repositorys"), ("main", "next", "base branchs")):
                with open(path, "w") as f:
                    json.dump({**kept, "launch": {**kept["launch"], key: value}}, f)
                rc, out, _ = self.start("t42", "t44", "--plan-only")
                self.assertEqual((rc, self.shim_calls), (1, []), out)
                self.assertIn(f"one launch --batch takes one repository and base branch, and these tasks were prepared on 2 {what}", out)
            with open(path, "w") as f:
                json.dump({**kept, "launch": {**kept["launch"], "base": "b" * 40}}, f)
            rc, out, err = self.start("t42", "t44", "--plan-only")
            self.assertEqual(rc, 0, out + err)
            (entries,) = self.batches
            self.assertEqual([entry[entry.index("--") - 1] for entry in entries], ["--plan-only"] * 2)
            self.assertEqual([c[3] for c in self.shim_calls if c[:2] == ["board", "set"] and "plan_gate=waiting" in c], ["t42", "t44"])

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


if __name__ == "__main__":
    unittest.main()

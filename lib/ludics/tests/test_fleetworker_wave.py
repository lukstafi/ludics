"""Wave files, defaults, shipped briefs, worker streams and handoff markers.

The shell suite's "wave kit" section drives the verbs end to end through fleet-worker.sh."""

import glob
import itertools
import json
import os
import shutil
import shlex
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from typing import Any

from ludics import agy, cli
from ludics.fleetworker import (
    assign, briefparts, execution, farside, handoff, wave, waveabjudge, wavebrief, wavecritiques, wavedefaults, wavedrive, waveprep,
    wavereview,
)
from ludics.fleetworker.config import SHORT_BOUND
from ludics.fleetworker.wavebrief import Part, cmd_render, render
from ludics.peerplan import transcript
from ludics.prreview.state import PR_FEED_FILTER
from ludics.tests.farwords import words
from ludics.tests.wave_harness import A, ARMS, SPLIT, agy_step, agy_stream, captured, row, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule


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

    def test_the_output_is_under_the_output_rule(self) -> None:
        """ludics#1686: --out never replaces a part or a --set-file file, and is no link."""
        with tempfile.TemporaryDirectory() as d:
            part, value, hard, link = (os.path.join(d, name) for name in ("p.md", "v.txt", "hard.md", "link.md"))
            for path in (part, value):
                with open(path, "w") as f:
                    f.write("kept\n")
            os.link(part, hard)
            os.symlink(os.path.join(d, "target.md"), link)
            for out, words in ((part, "names a file of its own"), (value, "names a file of its own"), (hard, "names a file of its own"),
                               (link, "names a new file or a regular one"),
                               (os.path.join(d, "no", "o.md"), "is written only into an existing directory")):
                with self.subTest(out=out), self.assertRaises(cli.Exit) as caught:
                    cmd_render(["--set-file", f"V={value}", "--out", out, part])
                self.assertEqual(caught.exception.rc, 2)
                self.assertIn(f"wave render: --out {words}", caught.exception.message)
            for path in (part, value):
                with open(path) as f:
                    self.assertEqual(f.read(), "kept\n")
            rc, said, err = captured(cmd_render, ["--out", "", part])  # an empty shell variable, quoted
            self.assertEqual((rc, said), (2, ""))
            self.assertIn("wave render: --out needs a path", err)
            self.assertEqual(captured(cmd_render, [part])[:2], (0, "kept\n"), "no --out is stdout")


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

    def test_no_checkout_holds_a_dotdot_component(self) -> None:
        good = wave_data("/tmp/x")
        leg, loop = good["legs"]["gpu-box"], good["loops"]["cc"]
        spare = {"cpu": True, "reserve_slot": True}

        def every(path: str) -> dict[str, dict[str, Any]]:
            return {
                "the wave file.checkout": {"checkout": path},
                "hosts.rog.checkout": {"hosts": {"rog": {"checkout": path, "scratch": "/s"}}},
                "legs.gpu-box.checkout": {"legs": {"gpu-box": {**leg, "checkout": path}}},
                "loops.cc.checkout": {"loops": {"cc": {**loop, "checkout": path}}},
                "loops.cc.standby.checkout": {"loops": {"cc": {**loop, **spare, "standby": {"box": "minix", "checkout": path}}}},
                "places.minix.checkout": {"places": {"minix": {"needs": ["cc"], "checkout": path}}},
            }

        for key, broken in every("/a/../b").items():
            with self.subTest(key), self.assertRaises(ValueError) as caught:
                wave.parse_wave("/tmp/x/wave.json", {**good, **broken})
            self.assertEqual(str(caught.exception), f'{key} must hold no .. component, not "/a/../b"')
        # Two dots inside a name are no such component, and no reservation names a host's scratch.
        for key, kept in every("/a/..b/c..").items():
            with self.subTest(key):
                wave.parse_wave("/tmp/x/wave.json", {**good, **kept})
        wave.parse_wave("/tmp/x/wave.json", {**good, "hosts": {"rog": {"checkout": "/a", "scratch": "/s/../t"}}})


class WorkerDefaults(unittest.TestCase):
    """``wave defaults``: a project's own lineup, or the default one, whoever coordinates."""

    VARIANTS = sorted(glob.glob(os.path.join(os.path.splitext(wavedefaults.DEFAULTS)[0], "*.json")))
    DATA: dict[str, Any] = {
        "default": {"review": {"kind": "claude", "model": "opus"}, "kind": "codex",
                    "profiles": {"sol": {"kind": "codex"}, "neon": {"kind": "gemini"}}},
        "p": {"kind": "claude"},
    }
    PRINTED: dict[str, Any] = {"transport": "cli", "kind": "codex", **ARMS, "review": {"kind": "claude", "model": "opus"}}

    def defaults(self, data: Any, *args: str) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "worker-defaults.json")
            with open(path, "w") as f:
                f.write(data if isinstance(data, str) else json.dumps(data))
            return captured(wavedefaults.cmd_defaults, None, list(args), path)

    def test_every_shipped_lineup_is_complete_and_follows_the_tier(self) -> None:
        variants = {path: wavedefaults.load_defaults(path) for path in self.VARIANTS}
        self.assertTrue(variants)
        for path, project, lineup in ((path, *entry) for path, data in variants.items() for entry in data.items()):
            with self.subTest(variant=os.path.basename(path), project=project):
                self.assertNotIn("split", lineup, "an A/B split is the user's choice, never a default")
                self.assertTrue({"light", "strong"} <= set(lineup["profiles"]), "the workers follow the tier")
                self.assertTrue(lineup["review"]["model"], "every PR gets a review checkpoint")
                self.assertEqual({"planner", "critic"}, set(lineup["planning"]))
                self.assertNotIn(lineup["review"]["kind"], {entry["kind"] for entry in lineup["profiles"].values()},
                                 "no family reviews its own work")

    def test_the_live_file_is_a_copy_of_a_variant(self) -> None:
        texts: list[str] = []
        for path in (wavedefaults.DEFAULTS, *self.VARIANTS):
            with open(path, encoding="utf-8") as f:
                texts.append(f.read())
        self.assertIn(texts[0], texts[1:], "edit the variant in issue-wave/worker-defaults/, then copy it over worker-defaults.json")

    def test_a_project_gets_its_own_lineup_whole_or_the_default_one(self) -> None:
        data = wavedefaults.parse_defaults(self.DATA)
        self.assertEqual(wavedefaults.lineup_of(data, "p"), ({"transport": "cli", "kind": "claude"}, True),
                         "nothing is inherited from the default lineup")
        lineup, own = wavedefaults.lineup_of(data, "q")
        self.assertEqual((lineup, own), (self.PRINTED, False), "every worker is a CLI one")
        self.assertEqual(list(lineup), ["transport", "kind", "profiles", "review"], "in the wave file's order, not the file's")
        self.assertEqual(wavedefaults.lineup_of(data, "default"), (self.PRINTED, False))
        self.assertNotIn("transport", json.dumps(data), "printing changes nothing in the file's own lineup")

    def test_the_file_is_a_fail_closed_allowlist(self) -> None:
        def p(**changes: Any) -> dict[str, Any]:
            return {**self.DATA, "p": {**self.DATA["p"], **changes}}

        cases: list[tuple[Any, str]] = [
            ([], "the defaults file must be an object"),
            ({"p": self.DATA["p"]}, "the defaults file lacks default"),
            ({**self.DATA, "a b": self.DATA["p"]}, 'the defaults file names "a b"'),
            ({**self.DATA, "p": []}, "p must be an object"),
            ({**self.DATA, "p": {"review": {"kind": "codex", "model": "m"}}}, "p lacks kind"),
            ({**self.DATA, "projects": {"p": self.DATA["p"]}}, "projects has unknown key(s) p"),
            (p(hosts={}), "p has unknown key(s) hosts"),
            (p(review={"kind": "codex"}), "p is no part of a wave file: review lacks model"),
            (p(split=SPLIT), 'p is no part of a wave file: the wave file.split.odd names "sol", which is none of'),
            (p(kind="gpt"), "p is no part of a wave file: the wave file.kind must be one of"),
            (p(transport="cli"), "p has unknown key(s) transport"),
            (p(profiles={"near": {"transport": "subagent", "kind": "claude"}}), "p.profiles.near names a transport"),
            (p(profiles=[]), "p.profiles must be an object"),
            (p(profiles={"near": []}), "p.profiles.near must be an object"),
        ]
        for data, word in cases:
            with self.subTest(word=word):
                with self.assertRaises(ValueError) as caught:
                    wavedefaults.parse_defaults(data)
                self.assertIn(word, str(caught.exception))
                rc, out, err = self.defaults(data, "--project", "q")
                self.assertEqual((rc, out), (2, ""), "a file wrong anywhere prints no lineup, whichever project was asked for")
                self.assertIn(word, err)

    def test_the_verb_prints_the_lineup_alone_and_says_whose_it_is(self) -> None:
        rc, out, err = self.defaults(self.DATA, "--project", "p")
        self.assertEqual((rc, json.loads(out), err), (0, {"transport": "cli", "kind": "claude"}, "WAVE DEFAULTS p: its own lineup\n"))
        rc, out, err = self.defaults(self.DATA, "--project", "q")
        self.assertEqual((rc, json.loads(out), err), (0, self.PRINTED, "WAVE DEFAULTS q: no lineup of its own: the default one\n"))
        for args, word in (((), "it takes --project <core>"), (("--project",), "it takes --project <core>"),
                           (("claude", "--project", "p"), "not the coordinator's kind"), (("claude",), "not the coordinator's kind"),
                           (("--project", "a b"), '--project "a b" does not match')):
            with self.subTest(args=args):
                rc, out, err = self.defaults(self.DATA, *args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(word, err)
        rc, out, err = captured(wavedefaults.cmd_defaults, None, ["--project", "p"], "/nonexistent/worker-defaults.json")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("is not a readable JSON defaults file", err)

    def test_a_key_given_twice_is_refused_not_resolved_to_the_last(self) -> None:
        """JSON keeps the last of two equal keys: a second lineup for a project would drop the first."""
        twice = json.dumps(self.DATA)[:-1] + ', "p": {"kind": "codex"}}'
        self.assertEqual(json.loads(twice)["p"]["kind"], "codex", "what the plain reader would have kept")
        rc, out, err = self.defaults(twice, "--project", "p")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn('the key "p" is given twice in one object', err)


HEADINGS = ("## Who you are and where you work", "## Startup (first thing, before reading the issue)", "## The task",
            "## Running tests", "## Requests: anything beyond your standing reservations",
            "## Blocking rule (the one that costs the most when broken)", "## Keeping your context lean (this is a regular-mode wave)",
            "## Landing: ship-pr", "## The review checkpoint", "## After the merge")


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
        reads = [words(farside.LOG_TURNS_ARGS, name=name) for name in names]
        width = len(reads[0])
        script = (f"STATE={shlex.quote(state)}\nBOX=box\nTMUX_SOCKET=\n" + farside.HELPERS
                  + f'while [ "$#" -gt 0 ]; do (set -- "${{@:1:{width}}}"\n' + farside.LOG_LAST_RESULT
                  + f"\n); printf '\\0%s\\0' \"$?\"; shift {width}; done\n")
        done = subprocess.run(["bash", "-c", script, "last-result", *itertools.chain(*reads)], capture_output=True, check=False)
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
# stay in their own suites: AgyResult here and GeminiReview in test_fleetworker_wave_review.py,
# test-fleet-worker.sh's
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


def assert_batch_wait(test: unittest.TestCase, prep: waveprep.Prep, brief: str) -> None:
    """THE BATCH WAIT (ludics#1766): a rendered brief's batch form and the assigned command's form it
    states both wait execution.BATCH_SLOT_WAIT, the wait ``execution assign`` renders (assign.BATCH_FORM)."""
    test.assertIn(f"--cpu --wait {execution.BATCH_SLOT_WAIT} --wait-window --own-checkout", brief)
    test.assertIn(f'`fleet-worker.sh {assign.BATCH_FORM} --own-checkout "{prep.worktree}" -- <command>`', brief)
    # THE SHORT LANE (ludics#1749): the short form and its bound, config.SHORT_BOUND.
    test.assertIn(f"adds `--short` before\nthe `--`: the box's short-batch lane, which no full-suite leg takes, may then"
                  f" take it, and the\nbatch is ended at {SHORT_BOUND} s.", brief)


def assert_bound_slot(test: unittest.TestCase, prep: waveprep.Prep, brief: str) -> None:
    """The slot form that binds a run to the standing reservation (ludics#2312) fits the form the kind's batches
    take: ``--bg``, or the direct command of a run of its own."""
    running = brief.split("## Running tests")[1].split("## Requests")[0]
    asked = f'--request "{prep.standing_id(prep.host)}"'
    test.assertEqual(running.count(asked), 1)
    if prep.kind == "claude":
        test.assertIn(f"add `{asked}` to the `--bg` form above, before its `--`", " ".join(running.split()))
        return
    bound = next(line for line in running.split("\n") if asked in line)
    test.assertRegex(bound, r'bg-run\.sh start "\$D" -- \S+/fleet-worker\.sh execution slot --request ')
    test.assertNotIn(">", bound.replace("<batch>", ""), "a redirected slot is no run's direct command")


class ShippedTemplate(unittest.TestCase):
    """The shipped template renders for a minimal ludics wave file with this checkout's project
    part, for an issue task in each planning mode and for a --source task: no placeholder left."""

    def test_each_shipped_kind_renders_whole_with_every_section_in_order(self) -> None:
        """Native Claude and Codex briefs and a Claude or Codex CLI worker's: the kind's own parts and the shared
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
                             "opus": {"transport": "cli", "kind": "claude", "model": "opus"},
                             "native": {"transport": "subagent", "kind": "codex"}},
                "hosts": {"rog": {"checkout": "/srv/ludics", "scratch": "/srv/scratch"}}}
            for review in (False, True):
                w = wave.parse_wave(os.path.join(d, "wave.json"), {**data, **({"review": {"kind": "claude", "model": "opus"}} if review else {})})
                for profile, host in (("", ""), ("sol", "rog"), ("opus", "rog"), ("native", "")):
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
                            rules = " ".join(brief.split("## The task")[1].split("## Running tests")[0].split())
                            self.assertIn("the project's recorded test-run for that checkout or wrap the whole final"
                                          " verification batch in `bg-run.sh`", rules)
                            self.assertIn("For a local slot, use the `--request` form at the end of *Running tests*.", rules)
                            assert_bound_slot(self, prep, brief)
                            requests = " ".join(brief.split("## Requests")[1].split("## Blocking rule")[0].split())
                            self.assertIn("A correctness witness that needs an idle box (a deadline that must fire, say) is a"
                                          " `measurement` too", requests)
                            self.assertIn("In a no-PR hand-back message, give each standing reservation you used exactly"
                                          " one plain `RUN <absolute run directory>` line naming its final verification", rules)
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
                            assert_batch_wait(self, prep, brief)
                            if profile == "native":
                                self.assertIn("You are a native Codex worker", brief)
                                self.assertIn("`send_message`", brief)
                                self.assertIn("`write_stdin`", brief)
                                own = brief.split("## Running tests")[1].split("## Landing: ship-pr")[0]
                                self.assertNotIn("bg-run.sh spawn", own)
                                self.assertNotIn("Claude Code", own)
                            elif profile == "opus":
                                runs = f"/srv/scratch/wave-x-ludics/{task}/runs"
                                self.assertIn("You are a Claude Code CLI worker of wave `wave-x-ludics`, task `" + task + "`", brief)
                                self.assertIn("tmux session on `rog`", brief)
                                self.assertIn("Never edit `/srv/ludics` (the project's main checkout", brief)
                                self.assertIn(f'execution slot --bg "{runs}" --cpu', brief)
                                self.assertIn(f'bg-run.sh spawn "{runs}" -- <cmd> [arg...]', brief)
                                self.assertEqual(brief.count("bg-run.sh wait <dir> --within 540"), 2, "a CLI worker waits up to its 600 s limit")
                                own = brief.split("## Startup")[0] + brief.split("## Running tests")[1].split("## Requests")[0]
                                self.assertNotIn("subagent cap", own)
                            elif profile:
                                self.assertIn("You are a Codex CLI worker of wave `wave-x-ludics`, task `" + task + "`", brief)
                                self.assertIn("tmux session on `rog`", brief)
                                self.assertIn("Never edit `/srv/ludics` (the project's main checkout", brief)
                                self.assertIn(f'> "/srv/scratch/wave-x-ludics/{task}/runs/<label>.log" 2>&1; echo "exit=$?"', brief)
                                self.assertIn("run in the\nforeground of your turn", brief)
                                own = brief.split("## Startup")[0] + brief.split("## Running tests")[1].split("## Requests")[0]
                                for word in ("bg-run.sh spawn", "Claude Code", "subagent"):
                                    self.assertNotIn(word, own, "a Codex CLI worker's own parts speak of its own runtime")
                            else:
                                self.assertIn("You are a native worker (a Claude Code subagent)", brief)
                                self.assertIn("Never edit `/home/u/ludics` (the project's main checkout", brief)
                                self.assertIn('bg-run.sh spawn "' + os.path.join(d, "scratch", task) + '/runs" -- <cmd> [arg...]', brief)
                                self.assertNotIn("Codex", brief.split("## Landing: ship-pr")[0])

    def test_the_wave_modules_re_export_the_leaf_check_prompts_reads(self) -> None:
        # One object each (#1625): a second table in a verb's module would let the check pass what the verb refuses.
        for there, leaf in (
            (wave.BUILTIN, briefparts.BUILTIN),
            (waveprep.COMMON, briefparts.COMMON),
            (waveprep.OWN, briefparts.OWN),
            (waveprep.SHARED, briefparts.SHARED),
            (waveprep.PLANNING, briefparts.PLANNING),
            (waveprep.SHIPPED_VARS, briefparts.SHIPPED_VARS),
            (wavereview.COMMON_NAMES, briefparts.REVIEW_NAMES),
            (wavereview.PART_NAMES, briefparts.REVIEW_PART_NAMES),
            (waveabjudge.AB_PART_NAMES, briefparts.AB_PART_NAMES),
            (wavecritiques.CRITIQUE_AUDIT_PART_NAMES, briefparts.CRITIQUE_AUDIT_PART_NAMES),
            (wavebrief.NAME, briefparts.NAME),
            (wavebrief.PLACEHOLDER, briefparts.PLACEHOLDER),
            (wavebrief.Part, briefparts.Part),
            (wavebrief.render, briefparts.render),
        ):
            self.assertIs(there, leaf)

    def test_the_parts_are_split_as_the_code_says_and_no_kind_restates_a_shared_one(self) -> None:
        listed = {name: sorted(os.listdir(os.path.join(waveprep.TEMPLATES, name))) for name in ("shared", "native-claude", "native-codex", "native-gemini", "cli-claude", "cli-codex", "cli-gemini")}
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
            assert_batch_wait(self, prep, brief)
            assert_bound_slot(self, prep, brief)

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
                    assert_batch_wait(self, prep, brief)
                    assert_bound_slot(self, prep, brief)
                    landing = " ".join(brief.split("## Landing: ship-pr", 1)[1].split("\n## ", 1)[0].split())
                    self.assertIn(f"`git push --force-with-lease={prep.branch}:<that SHA> origin {prep.branch}`", landing)
                    self.assertIn(f"Use this push only on your own branch `{prep.branch}`.", landing)
                    self.assertIn("On any other branch, including an adopted PR's branch, merge"
                                  " `origin/main` instead of rebasing.", landing)
                    self.assertIn("`wave-x-ludics-" + task + "-" + (host or "mac-studio") + "-iterate`", brief)
                    self.assertEqual("## Paired planning" in brief, mode != "none")
                    self.assertEqual("PEER_CRITIQUE" in brief, mode == "paired+critique")
                    if mode != "none":
                        self.assertIn(f"one comment on lukstafi/ludics#{number} (`gh issue comment {number} --repo", brief)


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

    def test_quoted_blocks_do_not_change_the_first_markers_position(self) -> None:
        for message in ("> Preface\nHANDBACK t42\nMerged /pull/7\n",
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

    def test_a_review_marker_may_give_the_pull_request_as_its_link(self) -> None:
        """ludics#2258: two workers waited on ``REVIEW_REQUEST https://github.com/<owner>/<repo>/pull/<n> <sha>``."""
        for word, kind in (("REVIEW", "review"), ("CONFIRM", "confirm")):
            for ref, repository in (("7", ""), ("#7", ""), ("https://github.com/o/staging/pull/7", "o/staging"),
                                    ("https://github.com/O-x/s.t_a-g/pull/7", "O-x/s.t_a-g")):
                with self.subTest(word=word, ref=ref):
                    got = wavedrive.classify(f"PR open.\n\n{word}_REQUEST {ref} {A}\nThanks!")
                    self.assertEqual((got.kind, got.pr, got.sha, got.repository), (kind, "7", A, repository), got.why)
            # The link is closed: any other spelling of it is no marker, and the coordinator's.
            for ref in ("http://github.com/o/staging/pull/7", "https://www.github.com/o/staging/pull/7", "https://example.com/o/staging/pull/7",
                        "github.com/o/staging/pull/7", "https://github.com/o/staging/pull/7/files", "https://github.com/o/staging/pull/7/",
                        "https://github.com/o/staging/pull/7#issuecomment-1", "https://github.com/o/staging/pull/7?w=1",
                        "https://github.com/o/staging/pull/07", "https://github.com/o/staging/pull/#7", "https://github.com/o/staging/issues/7",
                        "https://github.com/staging/pull/7", "https://github.com/a/o/staging/pull/7", "<https://github.com/o/staging/pull/7>",
                        "o/staging#7"):
                with self.subTest(word=word, ref=ref):
                    got = wavedrive.classify(f"{word}_REQUEST {ref} {A}")
                    self.assertEqual((got.kind, got.markerless), ("other", False))
                    self.assertIn(f"no marker this driver answers; the last line starts '{word}_REQUEST'", got.why)

    def test_a_review_marker_with_only_prose_after_it_is_read(self) -> None:
        """ludics#1967: a worker that added a sentence after its marker waited for a review nobody started."""
        for word, kind in (("REVIEW", "review"), ("CONFIRM", "confirm")):
            ask = f"{word}_REQUEST 7 {A}"
            for message in (f"{ask}\nThanks!", f"PR open.\n\n{ask}\n\nCI is still running.\nI will wait.\n", f"{ask}\n> Postscript",
                            f"{ask}\n```\nREVIEW_REQUEST 8 {A}\nHANDBACK t42\n```\n", f"{ask}\n> CONFIRM_REQUEST 8 {A}\n",
                            f"NEEDS_DESIGN was settled.\n{ask}\nThanks!"):
                with self.subTest(message=message):
                    got = wavedrive.classify(message)
                    self.assertEqual((got.kind, got.pr, got.sha), (kind, "7", A), got.why)

    def test_results_then_one_review_request_are_the_one_pair_read(self) -> None:
        """ludics#2415: THE PAIR, and each message one step outside it, which stays the coordinator's."""
        result = 'EXECUTION_RESULT {"request_id":"x"}'
        for word, kind in (("REVIEW", "review"), ("CONFIRM", "confirm")):
            ask, both = f"{word}_REQUEST 7 {A}", f"more than one marker: result, {kind}"
            for message, count in ((f"{result}\n{ask}", 1), (f"Done.\n{result}\n{result}\n\nThe PR cites both.\n  {ask}  \n\n", 2),
                                   (f"{result}\n```\nHANDBACK t42\n```\n> REVIEW_REQUEST 8 {A}\n{ask}\n", 1)):
                with self.subTest(message=message):
                    got = wavedrive.classify(message)
                    self.assertEqual((got.kind, got.pr, got.sha, got.results), (kind, "7", A, ('{"request_id":"x"}',) * count), got.why)
            for message, why in ((f"{ask}\n{result}", both), (f"{result}\n{ask}\n{result}", both), (f"{result}\n{ask}\nThanks!", both),
                                 (f"{result}\n{ask}\n> Postscript", both), (f"{result}\n{ask}\n```\nx\n```", both),
                                 (f"{result}\nNEEDS_DESIGN 7 the solver\n{ask}", both), (f"{result}\n{ask}\nNEEDS_DESIGN 7 the solver", both),
                                 (f"{result}\nREVIEW_REQUEST 7 {A[:39]}\n{ask}", both),
                                 (f"{result}\n{ask}\n{ask}", f"{both}, {kind}"), (f"{result}\n{ask}\nHANDBACK t42", f"{both}, handback"),
                                 (f"HANDBACK t42\n{result}\n{ask}", f"{both}, handback"),
                                 (f"EXECUTION_REQUEST\n{{}}\nEND_EXECUTION_REQUEST\n{result}\n{ask}", f"more than one marker: request, result, {kind}"),
                                 (f"EXECUTION_RESULT cut\n{ask}", "an EXECUTION_RESULT line that is not")):
                with self.subTest(message=message):
                    got = wavedrive.classify(message)
                    self.assertEqual((got.kind, got.results), ("other", ()))
                    self.assertIn(why, got.why)

    def test_anything_else_is_other_and_says_what_it_saw(self) -> None:
        for message, why in (("", "an empty final message"), ("NEEDS_DESIGN the solver\n", "the last line starts 'NEEDS_DESIGN'"),
                             (f"REVIEW_REQUEST 7 {A[:39]}", "the last line starts 'REVIEW_REQUEST'"),
                             (f"REVIEW_REQUEST 7 {A}\nand CONFIRM_REQUEST 7 {A}\nCONFIRM_REQUEST 7 {A}", "more than one marker: review, confirm"),
                             (f"REVIEW_REQUEST 7 {A}\nREVIEW_REQUEST 8 {A}", "more than one marker: review, review"),
                             (f"REVIEW_REQUEST 7 {A}\nREVIEW_REQUEST https://github.com/o/staging/pull/7 {A}", "more than one marker: review, review"),
                             (f"REVIEW_REQUEST 7 {A}\nEXECUTION_RESULT {{}}", "more than one marker: result, review"),
                             (f"REVIEW_REQUEST 7 {A}\nNEEDS_DESIGN 7 the solver", "a review marker with a later NEEDS_DESIGN line"),
                             (f"REVIEW_REQUEST 7 {A}\nAgain:\nREVIEW_REQUEST 7 {A}", "more than one marker: review, review"),
                             (f"CONFIRM_REQUEST #7 {A}\nCONFIRM_REQUEST 7 {A}\nThanks!", "more than one marker: confirm, confirm"),
                             (f"CONFIRM_REQUEST 7 {A}\nCONFIRM_REQUEST 7 {A[:39]}\nThanks!", "a confirm marker with a later CONFIRM_REQUEST line"),
                             (f"> REVIEW_REQUEST 7 {A}\nThanks!", "the last line starts 'Thanks!'"),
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


if __name__ == "__main__":
    unittest.main()

"""Units of ``merge``'s build of the would-be merge commit (ludics-lite#611, prreview/mergebuild.py):
the config's grammar, the build-input boundary and the trigger, the clone's remote, and the build
itself in a real scratch repository -- refused with its output, passed, refused on a textual
conflict, superseded on a moved head, its command's contract, an interrupt during its setup
(ludics-lite#635) -- each leaving the clone as it was.

test-pr-review-merge.sh runs the same build end to end through `merge`; these pin the rules a
regression would bend first.
"""

from collections import Counter
from collections.abc import Generator, Sequence
import concurrent.futures
import contextlib
import errno
import fcntl
import io
import json
import re
import shlex
from pathlib import Path
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, cast
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, grammar, proc
from ludics.prreview import budget, buildhistory, drift, fleetpath, mergebuild, mergeref, scratchspace
from ludics.prreview.clock import FuncClock
from ludics.prreview.core import COMPARE_CAP, GhSession, Json, load_config
from ludics.fleetworker.config import SHORT_BOUND
from ludics.prreview.gate import load_gate_config
from ludics.prreview.merge import Merge, Options
from ludics.prreview.mergebuild import AboveGrammar, BuildConfig, build_inputs, build_reason, parse_config
from ludics.tests.mergebuild_harness import API, REMOTE_URLS, Repo, git
from ludics.tests.fake import FakeTool, failing_git


def parsed_any(text: str) -> tuple[BuildConfig | AboveGrammar | None, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        result = parse_config(text, "the config")
    return result, err.getvalue()


def parsed(text: str) -> tuple[BuildConfig | None, str]:
    result, err = parsed_any(text)
    assert not isinstance(result, AboveGrammar), result
    return result, err


class SlotRunner(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO needs POSIX")
    def test_fifo_runner_refuses_without_opening_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ludics-fifo-runner.") as tmp:
            source = os.path.join(tmp, "lib", "ludics", "prreview", "fleetpath.py")
            os.makedirs(os.path.dirname(source))
            scripts = os.path.join(tmp, "issue-wave", "scripts")
            os.makedirs(scripts)
            os.mkfifo(os.path.join(scripts, "fleet-worker.sh"))
            with (
                mock.patch.object(fleetpath, "__file__", source),
                mock.patch.object(mergebuild.Path, "open", side_effect=AssertionError("FIFO opened: would block")),
                self.assertRaises(cli.Exit) as refused,
            ):
                mergebuild._slot_runner()  # pyright: ignore[reportPrivateUsage]
            self.assertEqual(refused.exception.rc, 3)

    def test_dangling_slot_runner_refuses_instead_of_running_bare(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ludics-slot-runner.") as tmp:
            source = os.path.join(tmp, "lib", "ludics", "prreview", "fleetpath.py")
            os.makedirs(os.path.dirname(source))
            with open(source, "w", encoding="utf-8"):
                pass
            scripts = os.path.join(tmp, "issue-wave", "scripts")
            os.makedirs(scripts)
            os.symlink("missing", os.path.join(scripts, "fleet-worker.sh"))
            with mock.patch.object(fleetpath, "__file__", source), self.assertRaises(cli.Exit) as refused:
                mergebuild._slot_runner()  # pyright: ignore[reportPrivateUsage]
            self.assertEqual(refused.exception.rc, 3)


class Grammar(unittest.TestCase):
    def test_the_three_line_shapes_comments_and_blanks(self) -> None:
        config, err = parsed("# header\n\ncommand dune build @check\ninput *.ml\n  input\t*.mli  \ntimeout 600\r\n")
        self.assertEqual(config, BuildConfig("dune build @check", ("*.ml", "*.mli"), 600))
        self.assertEqual(err, "")

    def test_comments_lines_name_globs(self) -> None:
        config, err = parsed("command make\ninput *.ml\ncomments *.mli\ncomments  lib/*.ml \n")
        self.assertEqual(config and config.comments, ("*.mli", "lib/*.ml"))
        self.assertEqual(err, "")
        config, err = parsed("command make\ninput *.ml\ncomments\n")
        self.assertIsNone(config, "a comments line names a glob")
        self.assertIn("`comments <glob>`", err)

    def test_the_timeout_defaults(self) -> None:
        config, _ = parsed("command make\ninput *.c\n")
        self.assertEqual(config, BuildConfig("make", ("*.c",), mergebuild.DEFAULT_TIMEOUT))

    def test_the_trigger_defaults_to_same_input(self) -> None:
        config, _ = parsed("command make\ninput *.c\n")
        self.assertEqual(config and config.trigger, "same-input")
        values: tuple[mergebuild.Trigger, ...] = ("same-input", "any-input", "always")
        self.assertEqual(values, mergebuild.TRIGGERS, "every trigger word, and no other")
        for value in values:
            with self.subTest(value=value):
                config, err = parsed(f"command make\ninput *.c\ntrigger {value}\n")
                self.assertEqual(config, BuildConfig("make", ("*.c",), mergebuild.DEFAULT_TIMEOUT, value))
                self.assertEqual(err, "")

    def test_every_other_line_refuses_naming_it(self) -> None:
        for text, named in (
            ("command make\ninput *.c\ntrigger both-sides\n", "trigger both-sides"),
            ("command make\ninput *.c\ntrigger Always\n", "trigger Always"),
            ("command make\ninput *.c\ntrigger always now\n", "trigger always now"),
            ("command make\ninput *.c\ntrigger every-merge\n", "trigger every-merge"),
            ("command make\ninput *.c\ntrigger always\ntrigger always\n", "a second trigger line"),
            ("command make\ninput *.c\ntrigger Any-Input\n", "trigger Any-Input"),
            ("command make\ninput *.c\ntrigger\n", "trigger"),
            ("command make\ninput *.c\ntrigger any-input\ntrigger same-input\n", "trigger same-input"),
            ("command make\ninputs *.c\n", "inputs *.c"),
            ("command make\ninput *.c\nCommand make\n", "Command make"),
            ("command make\ninput\n", "input"),
            ("command make\ninput *.c\ntimeout 0\n", "timeout 0"),
            ("command make\ninput *.c\ntimeout 1.5\n", "timeout 1.5"),
            ("command make\ninput *.c\ntimeout ６\n", "timeout ６"),
            ("command make\ncommand cc\ninput *.c\n", "command cc"),
            ("command make\ninput *.c\ntimeout 5\ntimeout 6\n", "timeout 6"),
            ("command make\ninput *.c\ntimeout 86401\n", "timeout 86401"),
            ("command make\ninput *.c\ntimeout " + "9" * 309 + "\n", "9" * 309),
            ("command make\ninput *.c\ntimeout " + "9" * 4301 + "\n", "9" * 4301),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)

    def test_a_command_and_an_input_are_required(self) -> None:
        for text in ("input *.c\n", "command make\n", "# nothing\n", ""):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn("needs one `command` line and, unless its trigger is `always`, at least one `input`", err)

    def test_trigger_always_needs_no_input_and_takes_no_comments(self) -> None:
        # ``always`` builds every merge, so no input decides it and no comments line could apply.
        config, err = parsed("command make check\ntrigger always\n")
        self.assertEqual(config, BuildConfig("make check", (), mergebuild.DEFAULT_TIMEOUT, "always"))
        self.assertEqual(err, "")
        config, _ = parsed("trigger always\ninput *.ml\ncommand make\ntimeout 90\n")
        self.assertEqual(config, BuildConfig("make", ("*.ml",), 90, "always"), "inputs are allowed, and unused")
        config, err = parsed("command make\ntrigger always\ncomments *.mli\n")
        self.assertIsNone(config)
        self.assertIn("has `trigger always` and 1 `comments` line(s)", err)
        # The controls: the same lines under the other triggers keep their rules.
        config, err = parsed("command make\ntrigger any-input\n")
        self.assertIsNone(config, "an input is still required")
        config, _ = parsed("command make\ninput *.ml\ntrigger any-input\ncomments *.mli\n")
        self.assertEqual(config and config.comments, ("*.mli",))
        config, err = parsed("trigger always\n")
        self.assertIsNone(config, "a command is required under every trigger")

    def test_a_plan_and_its_timeout(self) -> None:
        """THE PLAN (#1218): one optional `plan` line, its bound optional beside it."""
        config, err = parsed("command make\ninput *.c\nplan  tools/plan.sh --plan-merge \n")
        self.assertEqual(config and (config.plan, config.plan_timeout), ("tools/plan.sh --plan-merge", mergebuild.PLAN_TIMEOUT))
        self.assertEqual(err, "")
        config, err = parsed("command make\ntrigger always\nplan p\nplan-timeout 90\n")
        self.assertEqual(config and (config.plan, config.plan_timeout), ("p", 90))
        self.assertEqual(err, "")
        config, _ = parsed("command make\ninput *.c\n")
        self.assertEqual(config and config.plan, None, "no plan line: no plan")
        for text, named in (
            ("command make\ninput *.c\nplan a\nplan b\n", "a second plan line"),
            ("command make\ninput *.c\nplan\n", "blank line: plan"),
            ("command make\ninput *.c\nplan a\nplan-timeout 0\n", "plan-timeout 0"),
            ("command make\ninput *.c\nplan a\nplan-timeout 86401\n", "plan-timeout 86401"),
            ("command make\ninput *.c\nplan a\nplan-timeout 5\nplan-timeout 6\n", "a second plan-timeout line"),
            ("command make\ninput *.c\nplan-timeout 5\n", "a `plan-timeout` line and no `plan` line"),
            ("command make\ninput *.c\nplan-time 5\n", "plan-time 5"),
            ("command make\ninput *.c\nplan-\n", "blank line: plan-"),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)

    def test_a_recheck_is_optional_and_cannot_replace_the_initial_command(self) -> None:
        config, err = parsed("command make\ntrigger always\nrecheck  make compile \n")
        self.assertEqual(config and (config.command, config.recheck), ("make", "make compile"), err)
        self.assertEqual(err, "")
        config, _ = parsed("command make\ntrigger always\n")
        self.assertEqual(config, BuildConfig("make", (), trigger="always"))
        for text, named in (
            ("command make\ntrigger always\nrecheck\n", "blank line: recheck"),
            ("command make\ntrigger always\nrecheck a\nrecheck b\n", "second recheck line"),
            ("trigger always\nrecheck make\n", "needs one `command` line"),
            ("command make\ntrigger always\nrecheck-timeout 5\n", "recheck-timeout 5"),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)

    def test_the_merge_refs_lines_go_together(self) -> None:
        """THE MERGE REF (#1726), grammar 2: the jobs, and what they leave to run here."""
        base = "requires-grammar 2\ncommand make\ntrigger always\n"
        job = "merge-ref-job ci.yml unit tests, shard 0 of 6 (ubuntu)\n"
        config, err = parsed(f"{base}{job}merge-ref-job  lint.yaml\tlint \nmerge-ref-rest  make fmt \n")
        self.assertEqual(config, BuildConfig("make", (), trigger="always", merge_ref_rest="make fmt", merge_ref_jobs=(
            mergeref.Job("ci.yml", "unit tests, shard 0 of 6 (ubuntu)"), mergeref.Job("lint.yaml", "lint"))), err)
        config, err = parsed(f"{base}{job}merge-ref-rest nothing\n")
        self.assertEqual(config and (len(config.merge_ref_jobs), config.merge_ref_rest), (1, None), err)
        for text, named in (
            (base + job, "has 1 `merge-ref-job` line(s) and no `merge-ref-rest` line"),
            (f"{base}merge-ref-rest nothing\n", "has 0 `merge-ref-job` line(s) and a `merge-ref-rest` line"),
            (f"{base}{job}{job}merge-ref-rest nothing\n", "names one merge-ref-job twice"),
            (f"{base}{job}merge-ref-rest nothing\nmerge-ref-rest make fmt\n", "a second merge-ref-rest line"),
            (f"{base}merge-ref-job ci.yml\nmerge-ref-rest nothing\n", "blank line: merge-ref-job ci.yml"),
            (f"{base}merge-ref-job ci lint\nmerge-ref-rest nothing\n", "blank line: merge-ref-job ci lint"),
            (f"{base}merge-ref-job .github/workflows/ci.yml lint\nmerge-ref-rest nothing\n", "blank line: merge-ref-job .github"),
            (f"{base}{job}merge-ref-rest\n", "blank line: merge-ref-rest"),
            (f"command make\ntrigger always\n{job}merge-ref-rest nothing\n", "open it with `requires-grammar 2`"),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)

    def test_guard_and_its_own_inputs_require_grammar_four(self) -> None:
        base = "command make\ninput *.c\n"
        guard = "guard check docs\nguard-input *.md\nguard-input register\n"
        current = "requires-grammar 4\n" + base
        config, err = parsed(current + guard)
        self.assertEqual(config, BuildConfig("make", ("*.c",), guard="check docs", guard_inputs=("*.md", "register")), err)
        for line in ("guard true", "guard-input *.md"):
            self.assertIn("open it with `requires-grammar 4`", parsed("requires-grammar 3\n" + base + line)[1])
            self.assertIn("together", parsed(current + line)[1])
        for line in ("guard", "guard-input", "guard false"):
            self.assertIsNone(parsed(current + guard + line)[0])
        with mock.patch.object(grammar, "VERSION", 3):
            text = (Path(__file__).resolve().parents[3] / mergebuild.CONFIG_FILE).read_text()
            refusal, err = parsed_any(text)
            assert isinstance(refusal, AboveGrammar), err
            self.assertIn("requires ship-pr-merge-build grammar 4", mergebuild.floor_refusal(refusal, "config"))

    def test_a_post_merge_command_requires_grammar_five(self) -> None:
        base = "command make\ninput *.c\n"
        line = 'post-merge tools/prune.sh "$SHIP_PR_MERGE_HEAD_SHA" \n'
        config, err = parsed("requires-grammar 5\n" + base + line)
        self.assertEqual(config, BuildConfig("make", ("*.c",), post_merge='tools/prune.sh "$SHIP_PR_MERGE_HEAD_SHA"'), err)
        for text, named in (
            ("requires-grammar 4\n" + base + line, "open it with `requires-grammar 5`"),
            ("requires-grammar 5\n" + base + line + line, "a second post-merge line"),
            ("requires-grammar 5\n" + base + "post-merge\n", "blank line: post-merge"),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)

    def test_the_evidence_list_requires_grammar_six_and_a_glob_for_each_name(self) -> None:
        base = "command make\ninput *.c\n"
        gpu = "evidence gpu-schedules run the schedule tests on a GPU \n"
        globs = "evidence-input gpu-schedules lib/sched*.ml\nevidence-input gpu-schedules admit/*\n"
        config, err = parsed("requires-grammar 6\n" + base + gpu + globs)
        listed = (mergebuild.Listed("gpu-schedules", "run the schedule tests on a GPU", ("lib/sched*.ml", "admit/*")),)
        self.assertEqual(config, BuildConfig("make", ("*.c",), evidence=listed), err)
        for text, named in (
            ("requires-grammar 5\n" + base + gpu + globs, "open it with `requires-grammar 6`"),
            ("requires-grammar 6\n" + base + gpu, "missing for gpu-schedules"),
            ("requires-grammar 6\n" + base + globs, "missing for gpu-schedules"),
            ("requires-grammar 6\n" + base + gpu + gpu + globs, "names the evidence gpu-schedules twice"),
            ("requires-grammar 6\n" + base + "evidence gpu-schedules\n" + globs, "blank line: evidence gpu-schedules"),
            ("requires-grammar 6\n" + base + "evidence GPU run it\n", "blank line: evidence GPU"),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)
        for rows, owed in (([("lib/sched_a.ml",)], True), ([("doc.md",), ("new.ml", "lib/sched_old.ml")], True),
                           ([("lib/other.ml",)], False), ([], False)):
            with self.subTest(rows=rows):
                self.assertEqual(mergebuild.owed_evidence(rows, listed),
                                 {"gpu-schedules": "run the schedule tests on a GPU"} if owed else {})

    def test_a_fleet_lease_requires_every_merge_to_build(self) -> None:
        config, err = parsed("command make\ntrigger always\nlease fleet\n")
        self.assertEqual(config, BuildConfig("make", (), trigger="always", fleet_lease=True))
        self.assertEqual(err, "")
        for text, named in (
            ("command make\ninput *.c\nlease fleet\n", "requires `trigger always`"),
            ("command make\ntrigger always\nlease fleet\nlease fleet\n", "second `lease fleet` line"),
            ("command make\ntrigger always\nlease local\n", "lease local"),
        ):
            with self.subTest(text=text):
                config, err = parsed(text)
                self.assertIsNone(config)
                self.assertIn(named, err)


class MergeTurns(unittest.TestCase):
    """MERGE TURNS (#1921): the switch older readers never open."""

    def test_only_the_one_line_switches_turns_on(self) -> None:
        for text in ("lease fleet\n", "# why\n\n \tlease  fleet \r\n# end"):
            self.assertTrue(mergebuild.parse_turns(text), text)
        for text in ("", "# lease fleet\n", "lease local\n", "lease fleet now\n", "lease fleet\nlease fleet\n",
                     "lease fleet # why\n", "requires-grammar 7\nlease fleet\n"):
            self.assertFalse(mergebuild.parse_turns(text), text)

    def test_this_repository_takes_turns_and_its_config_stays_readable_to_older_callers(self) -> None:
        root = Path(__file__).resolve().parents[3]
        self.assertTrue(mergebuild.parse_turns((root / mergebuild.TURNS_FILE).read_text(encoding="utf-8")))
        config, err = parsed((root / mergebuild.CONFIG_FILE).read_text(encoding="utf-8"))
        self.assertIsInstance(config, BuildConfig, err)
        assert isinstance(config, BuildConfig)
        self.assertFalse(config.fleet_lease, "a caller that started before #1921 refuses that line here")


class GrammarFloor(unittest.TestCase):
    """THE GRAMMAR FLOOR (grammar.py, #936): a config requiring a grammar above this checkout's is
    AboveGrammar, read no further; a met floor reads the file as before."""

    def test_an_older_reader_stops_at_the_floor_before_a_new_directive(self) -> None:
        for text, line in ((f"requires-grammar {grammar.VERSION + 1}\ncommand make\nstop-grace 30\n", 1),
                           ("# c\n\nrequires-grammar 999\nstop-grace 30\n", 3)):
            with self.subTest(text=text):
                result, err = parsed_any(text)
                self.assertEqual(result, mergebuild.AboveGrammar(int(text.split("requires-grammar ")[1].split()[0]), line))
                self.assertEqual(err, "", "the floor is judged before any directive")
        why = mergebuild.floor_refusal(mergebuild.AboveGrammar(99, 1), "o/r's .github/ship-pr-merge-build")
        self.assertIn(f"requires ship-pr-merge-build grammar 99 (line 1), and this pr-review reads grammar {grammar.VERSION}:"
                      " refresh this box's skills checkout (fleet-worker.sh refresh <box>", why)

    def test_a_met_floor_reads_the_file_as_before(self) -> None:
        config, err = parsed("# c\nrequires-grammar 1\ncommand make\ninput *.ml\ncomments *.mli\n")
        self.assertEqual(config, BuildConfig("make", ("*.ml",), comments=("*.mli",)))
        self.assertEqual(err, "")
        config, err = parsed("requires-grammar 1\ncommand make\ninput *.ml\nstop-grace 30\n")
        self.assertIsNone(config, "a met floor is no licence for a line this reader cannot read")
        self.assertIn(f"(this reader reads grammar {grammar.VERSION}), a # comment or a blank line: stop-grace 30", err)

    def test_a_newer_reader_accepts_its_directive_under_the_floor_and_asks_for_it_without(self) -> None:
        # The next directive's PR, simulated: `comments` as grammar 2's, read by a grammar-2 reader.
        with mock.patch.object(grammar, "VERSION", 2), mock.patch.dict(grammar.MERGE_BUILD_SINCE, {"comments": 2}):
            config, err = parsed("requires-grammar 2\ncommand make\ninput *.ml\ncomments *.mli\n")
            self.assertEqual(config and config.comments, ("*.mli",), err)
            for text in ("command make\ninput *.ml\ncomments *.mli\n", "requires-grammar 1\ncommand make\ninput *.ml\ncomments *.mli\n"):
                with self.subTest(text=text):
                    config, err = parsed(text)
                    self.assertIsNone(config)
                    self.assertIn("uses `comments`, which ship-pr-merge-build grammar 2 introduced, but the file", err)
                    self.assertIn("open it with `requires-grammar 2`", err)
            self.assertEqual(parsed_any("requires-grammar 3\ncommand make\n")[0], mergebuild.AboveGrammar(3, 1))

    def test_a_malformed_late_or_repeated_floor_is_refused(self) -> None:
        for text in ("requires-grammar\n", "requires-grammar 0\n", "requires-grammar 01\n", "requires-grammar -1\n",
                     "requires-grammar 1000\n", "requires-grammar 99999999999999999999\n", "requires-grammar x\n",
                     "requires-grammar 1 2\n", "requires-grammar 1\nrequires-grammar 1\n",
                     "command make\nrequires-grammar 1\n", "command make\nrequires-grammar 99\n"):
            with self.subTest(text=text):
                config, err = parsed_any(text + "command make\ninput *.ml\n")
                self.assertIsNone(config)
                self.assertIn("is not a grammar floor pr-review reads", err)


class Inputs(unittest.TestCase):
    def test_a_glob_matches_the_whole_path_and_star_crosses_slashes(self) -> None:
        paths = ["dune", "lib/dune", "lib/a.ml", "a.ml", "README.md", "test/x.mli", "lib/A.ML"]
        self.assertEqual(build_inputs(paths, ("*.ml",)), ["lib/a.ml", "a.ml"])
        self.assertEqual(build_inputs(paths, ("dune",)), ["dune"])
        self.assertEqual(build_inputs(paths, ("*/dune",)), ["lib/dune"])
        self.assertEqual(build_inputs(paths, ("*.ml", "*.mli")), ["lib/a.ml", "a.ml", "test/x.mli"])
        self.assertEqual(build_inputs(paths, ("lib",)), [])

    def test_a_renamed_path_counts_by_its_other_name(self) -> None:
        # The base renamed docs/api.txt to src/api.ml; the PR edited docs/api.txt: git carries
        # the edit into src/api.ml, so the shared path is a build input.
        renamed = {"docs/api.txt": ["src/api.ml"], "src/api.ml": ["docs/api.txt"]}
        self.assertEqual(build_inputs(["docs/api.txt"], ("*.ml",), renamed), ["docs/api.txt"])
        self.assertEqual(build_inputs(["docs/api.txt"], ("*.ml",)), [])

    def test_repository_guard_is_independent_of_the_python_build(self) -> None:
        config, err = parsed((Path(__file__).resolve().parents[3] / mergebuild.CONFIG_FILE).read_text())
        assert config is not None, err
        prompt, other = "routines/a/references/.note.md", "b/SKILL.md"
        register, code = "scripts/prompt-word-ceilings.txt", "lib/a/b.py"
        for mine, theirs, command, guard in (
            ([prompt], [code], False, False),
            ([code], [other], False, False),
            ([prompt], [other], False, True),
            ([other], [register], False, True),
            ([register], [register], False, True),
            ([code, prompt], [code], True, False),
            ([code, prompt], [code, register], True, True),
        ):
            with self.subTest(mine=mine, theirs=theirs):
                sides = drift.Drift(0, "main", "h", "t", sorted(set(mine) & set(theirs)), {}, mine, theirs)
                self.assertEqual(mergebuild.select_steps(sides, config)[0], mergebuild.Steps(command, guard))
                self.assertEqual(mergebuild.select_steps(sides, config, plan_only=True)[0], mergebuild.Steps(command, False))
        self.assertEqual(mergebuild.select_steps(drift.Drift(3), config)[0], mergebuild.Steps(True, True))

    def test_the_trigger_decides_on_the_two_sides(self) -> None:
        same = BuildConfig("make", ("*.ml",))
        anyi = BuildConfig("make", ("*.ml",), trigger="any-input")

        def reason(config: BuildConfig, pr: list[str] | None, base: list[str] | None) -> tuple[str | None, str]:
            overlap = None if pr is None or base is None else sorted(set(pr) & set(base))
            return build_reason(drift.Drift(0, "main", "h", "t", overlap, {}, pr, base), config)

        # The single-side clash: the base renamed a name in a.ml, the PR calls it from b.ml.
        self.assertEqual(reason(same, ["b.ml"], ["a.ml"]), (None, "no path changed on both sides (trigger same-input)"))
        why, _ = reason(anyi, ["b.ml"], ["a.ml"])
        self.assertEqual(why, "build inputs changed on each side (trigger any-input): the PR's b.ml; the base's a.ml")
        # any-input needs a build input on EACH side.
        self.assertEqual(reason(anyi, ["b.ml"], ["notes.md"]), (None, "trigger any-input, and the base changed no build input (*.ml)"))
        self.assertEqual(reason(anyi, ["notes.md"], ["a.ml"]), (None, "trigger any-input, and the PR changed no build input (*.ml)"))
        # same-input is today's rule, unchanged.
        why, _ = reason(same, ["a.ml", "x"], ["a.ml", "x"])
        self.assertEqual(why, "1 build input(s) changed on both sides: a.ml")
        self.assertEqual(reason(same, ["x"], ["x"]), (None, "none of the 1 path(s) changed on both sides is a build input (*.ml)"))
        # Unknown sides build under either trigger.
        for config in (same, anyi):
            with self.subTest(trigger=config.trigger):
                why, _ = reason(config, None, None)
                self.assertIn("UNKNOWN", why or "")
        # A long side is named in part.
        why, _ = reason(anyi, [f"m{i}.ml" for i in range(25)], ["a.ml"])
        self.assertIn("(and 15 more)", why or "")

    def test_trigger_always_builds_whatever_the_sides_and_the_others_need_both(self) -> None:
        always = BuildConfig("make", (), trigger="always")
        same = BuildConfig("make", ("*.ml",))
        anyi = BuildConfig("make", ("*.ml",), trigger="any-input")

        def reason(config: BuildConfig, pr: list[str] | None, base: list[str] | None) -> tuple[str | None, str]:
            overlap = None if pr is None or base is None else sorted(set(pr) & set(base))
            return build_reason(drift.Drift(0, "main", "h", "t", overlap, {}, pr, base), config)

        forced = ("trigger always: every merge of this repository is built", "")
        # A base that has not moved, a PR that changed nothing, no shared path, no build input,
        # and UNKNOWN sides: each builds.
        for pr, base in ((["a.ml"], []), ([], ["a.ml"]), ([], []), (["notes.md"], ["x.txt"]), (["a.ml"], ["a.ml"]),
                         (None, None)):
            with self.subTest(pr=pr, base=base):
                self.assertEqual(reason(always, pr, base), forced)
        # The controls: under the other two a side that changed nothing builds nothing.
        for config in (same, anyi):
            with self.subTest(trigger=config.trigger):
                self.assertEqual(reason(config, ["a.ml"], []), (
                    None, f"the base changed no path since their merge base, so no build is possible (trigger {config.trigger})"))
                self.assertEqual(reason(config, [], ["a.ml"]), (
                    None, f"the PR changed no path since their merge base, so no build is possible (trigger {config.trigger})"))
        self.assertIsNone(mergebuild.comment_candidates(
            drift.Drift(0, "main", "h", "t", ["a.ml"], {}, ["a.ml"], ["a.ml"]), always), "nothing is read again")

    def test_the_drift_maps_renames_on_both_sides(self) -> None:
        forward: Json = {"files": [{"filename": "a.ml", "previous_filename": "a.txt"}, {"filename": "x"}]}
        reverse: Json = {"files": [{"filename": "a.ml", "previous_filename": "b.ml"}]}
        got = drift._renames(forward, reverse)  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(got, {"a.ml": ["a.txt", "b.ml"], "a.txt": ["a.ml"], "b.ml": ["a.ml"]})

    def test_a_remote_names_the_repository_by_its_last_two_components(self) -> None:
        for url in (
            "https://github.com/Owner/Repo.git",
            "git@github.com:owner/repo.git",
            "git@github-work:owner/repo",
            "/tmp/x/remotes/owner/repo.git/",
            "C:\\x\\owner\\repo.git",
        ):
            with self.subTest(url=url):
                self.assertTrue(mergebuild._remote_matches(url, "owner/repo"))  # pyright: ignore[reportPrivateUsage]
        for url in ("https://github.com/owner/repo2.git", "https://github.com/other/repo", "repo"):
            with self.subTest(url=url):
                self.assertFalse(mergebuild._remote_matches(url, "owner/repo"))  # pyright: ignore[reportPrivateUsage]


class Log(unittest.TestCase):
    def shown(self, data: bytes) -> list[str]:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(data)
        try:
            return mergebuild._shown(f.name)  # pyright: ignore[reportPrivateUsage]
        finally:
            os.unlink(f.name)

    def test_a_short_log_is_shown_whole(self) -> None:
        self.assertEqual(self.shown(b"a\nb\n"), ["a", "b"])

    def test_a_long_log_is_its_two_ends(self) -> None:
        lines = self.shown(b"".join(b"line %d\n" % i for i in range(1000)))
        self.assertEqual(len(lines), mergebuild.SHOWN_HEAD + mergebuild.SHOWN_TAIL + 1)
        self.assertEqual((lines[0], lines[-1]), ("line 0", "line 999"))

    def test_middle_diagnostics_are_shown(self) -> None:
        middle = b"HARNESS targeted-suite exit: 1\nFAIL middle assertion\n"
        for padding in (b"ordinary\n" * 300, b"ordinary\n" * 20000):
            with self.subTest(size=len(padding)):
                lines = self.shown(padding + middle + padding)
                self.assertIn("HARNESS targeted-suite exit: 1", lines)
                self.assertIn("FAIL middle assertion", lines)

    def test_diagnostic_decode_replaces_invalid_utf8(self) -> None:
        lines = self.shown(b"ordinary\n" * 300 + b"HARNESS invalid \xff exit: 1\n" + b"ordinary\n" * 300)
        self.assertIn("HARNESS invalid \ufffd exit: 1", lines)

    def test_diagnostic_scan_boundary_and_no_count_cap(self) -> None:
        lines = self.shown(b"ordinary\n" * 300 + b"FAILURE no\ntext FAIL no\n" +
                           b"HARNESS suite exit: 1\n" * 201 + b"ordinary\n" * 300)
        self.assertEqual(lines.count("HARNESS suite exit: 1"), 201)
        self.assertNotIn("FAILURE no", lines)
        self.assertNotIn("text FAIL no", lines)

    def test_failure_evidence_retains_near_misses(self) -> None:
        scan = mergebuild._failure_evidence  # pyright: ignore[reportPrivateUsage]
        header = "HARNESS one.sh (shell; bash 3.2 /bin/bash)"
        failed = "FAIL  shared check"
        for literal in (
            "       seven leading spaces",
            "  real fleet run: relative/run; background record: /tmp/record",
            "FAIL one separator space",
        ):
            with self.subTest(literal=literal):
                self.assertEqual(scan([header, failed, literal]), {
                    ("", header): 1, (header, failed): 1, ("", literal): 1,
                })
        footer = "HARNESS another.sh exit: 1"
        self.assertEqual(scan([header, footer, failed]), {
            ("", header): 1, ("", footer): 1, (header, failed): 1,
        })

    def test_failure_evidence_retains_slot_capacity_and_command(self) -> None:
        scan = mergebuild._failure_evidence  # pyright: ignore[reportPrivateUsage]
        shape = "EXECUTION SLOT fixture: inside slot {} of {}, held by an enclosing batch, for: {}"
        base = scan([shape.format(1, 4, "sh a")])
        for capacity, command in ((5, "sh a"), (4, "sh b")):
            with self.subTest(capacity=capacity, command=command):
                self.assertNotEqual(base, scan([shape.format(2, capacity, command)]))

    def test_timings_are_masked_and_nothing_else(self) -> None:
        """#1436: the three timing forms compare without their wall-clock figure, and only it."""
        key = mergebuild._literal  # pyright: ignore[reportPrivateUsage]
        for first, second in (
            ("--- 0.412s: ludics.tests.test_x", "--- 12.905s: ludics.tests.test_x"),
            ("Ran 3 tests in 0.412s", "Ran 3 tests in 61.000s"),
            ("Ran 1 test in 0.000s", "Ran 1 test in 9.999s"),
            ("run-python-tests.py: 1 of 8 shards failed (31.7s): 2/8 (exit 1)",
             "run-python-tests.py: 1 of 8 shards failed (148.2s): 2/8 (exit 1)"),
            ("run-python-tests.py: 2 of 8 shards failed (31.7s): 2/8 (exit 1), 5/8 (exit 137)",
             "run-python-tests.py: 2 of 8 shards failed (9.0s): 2/8 (exit 1), 5/8 (exit 137)"),
            ("--- 0.412s: ludics.tests.test_caf\u00e9", "--- 3.000s: ludics.tests.test_caf\u00e9"),
        ):
            with self.subTest(first=first):
                self.assertEqual(key(first), key(second))
                self.assertEqual(key(first)[0], "timing")
        for first, second in (
            ("--- 0.412s: ludics.tests.test_x", "--- 0.412s: ludics.tests.test_y"),
            ("Ran 3 tests in 0.412s", "Ran 4 tests in 0.412s"),
            ("run-python-tests.py: 1 of 8 shards failed (31.7s): 2/8 (exit 1)",
             "run-python-tests.py: 1 of 8 shards failed (31.7s): 3/8 (exit 1)"),
            ("run-python-tests.py: 1 of 8 shards failed (31.7s): 2/8 (exit 1)",
             "run-python-tests.py: 2 of 8 shards failed (31.7s): 2/8 (exit 1)"),
        ):
            with self.subTest(kept=second):
                self.assertNotEqual(key(first), key(second))
        for near_miss in (
            "--- 0.41s: ludics.tests.test_x",
            "--- 0.412s: ludics.tests.test_x extra",
            "--- 0.412s: ",
            " --- 0.412s: ludics.tests.test_x",
            "Ran 3 tests in 0.412s.",
            "Ran 3 tests in 0.4s",
            "--- 0.412s: ludics.tests.test-x",
            "--- 0.412s: ludics..test_x",
            "run-python-tests.py: 1 of 8 shards failed (31.75s): 2/8 (exit 1)",
            "run-python-tests.py: 1 of 8 shards failed (31.7s): 2/8 (exit 1) and more",
            "run-python-tests.py: 1 of 8 shards failed (31.7s): 2/8 (exit 1),",
            "run-python-tests.py: 1 of 8 shards failed (31.7s): see above",
            "All 8 Python shards passed (120 modules, 31.7s)",
            "took 0.412s",
        ):
            with self.subTest(near_miss=near_miss):
                self.assertEqual(key(near_miss), ("", near_miss))
        scan = mergebuild._failure_evidence  # pyright: ignore[reportPrivateUsage]
        failed = "FAIL  shared check"
        self.assertEqual(scan([failed, "--- 0.412s: ludics.tests.test_x"]),
                         scan([failed, "--- 7.000s: ludics.tests.test_x"]))
        self.assertEqual(key("--- <secs>s: ludics.tests.test_x"), ("", "--- <secs>s: ludics.tests.test_x"),
                         "a literal mask spelling is no timing: it never matches a masked one")

    def test_runner_reports_read_closed_runs_as_their_failing_tests(self) -> None:
        """#1536: a closed run is its failing tests; anything else stays a line."""
        tok, oth = "0123456789abcdef", "fedcba9876543210"
        owners = [f"Python shard 0/2: 1 modules, run {tok}", f"Python shard 1/2: 1 modules, run {oth}"]

        def scopes(lines: list[str]) -> tuple[list[str], Counter[tuple[str, str]], int]:
            """Read with --all's headers naming both tokens (they stay first in the rest)."""
            runs = mergebuild._runner_scopes([*owners, *lines])  # pyright: ignore[reportPrivateUsage]
            self.assertEqual(runs.rest[:2], owners)
            return runs.rest[2:], runs.failing, runs.closed

        mark, other = f"run-python-tests.py: unittest run {tok} ", f"run-python-tests.py: unittest run {oth} "
        begin, ends = f"{mark}begins", f"{mark}ends: {{}} failing"
        test, error = "FAIL AssertionError m.T.test_a", "ERROR builtins.KeyError setUpClass (m.T)"
        fail, erred = f"{mark}failing test: {test}", f"{mark}failing test: {error}"
        key = mergebuild.UNITTEST
        self.assertEqual(scopes(["before", begin, "x ... ok", "", fail, erred, ends.format(2), "after"]),
                         (["before", "after"], Counter({(key, test): 1, (key, error): 1}), 1))
        self.assertEqual(scopes([begin, ends.format(0), begin, fail, ends.format(1), begin, fail, ends.format(1)]),
                         ([], Counter({(key, test): 2}), 3), "runs counted, failures with multiplicity")
        self.assertEqual(
            scopes([begin, f"{other}begins", f"{other}failing test: {error}", f"{other}ends: 1 failing", "q " + ends.format(0),
                    f"{other}ends: 0 failing", fail, ends.format(1)]),
            ([], Counter({(key, test): 1}), 1), "another token's run and markers inside a run are its content",
        )
        for lines in (
            [begin, fail, fail, ends.format(1)],  # a failing line above the block
            [begin, "x", ends.format(1)],  # the count names a line that is no failing line
            [begin, ends.format(1)],  # the count reaches past the begin line
            [begin, fail],  # the log ends first
            [fail, ends.format(1)],  # no begin line
            [begin, fail, ends.format(1) + " "],  # a near miss of the end line
            [begin, fail, f"{mark}ends: 01 failing"],
            [begin, f"{mark}failing test: SKIP x m.T.test_a", ends.format(1)],
            [begin, f"{mark}failing test: FAIL AssertionError", ends.format(1)],
            [begin, f"{other}failing test: {test}", ends.format(1)],  # another token's failing line
            [begin, fail, f"{other}ends: 1 failing"],  # another token's end line
            ["run-python-tests.py: unittest run 0123456789ABCDEF begins", "run-python-tests.py: unittest run 0123456789ABCDEF ends: 0 failing"],
        ):
            with self.subTest(lines=lines):
                rest, failing, closed = scopes(lines)
                self.assertEqual((rest, failing, closed), (lines, Counter(), 0))
        self.assertEqual(scopes([begin, "x", begin, fail, ends.format(1)]), ([begin, "x"], Counter({(key, test): 1}), 1),
                         "a run whose token begins again first is no run; the later one closes")
        unowned = mergebuild._runner_scopes([begin, fail, ends.format(1)])  # pyright: ignore[reportPrivateUsage]
        self.assertEqual((unowned.closed, unowned.failing), (0, Counter()),
                         "a run no shard header names (--modules, --shard) is not read")
        failed0, failed1 = "run-python-tests.py: shard 0/2 failed (exit 1)", "run-python-tests.py: shard 1/2 failed (exit 1)"
        dead = mergebuild._runner_scopes([  # pyright: ignore[reportPrivateUsage]
            f"Python shard 0/2: 12 modules, run {tok}", begin, "Fatal Python error: Aborted", f"{failed0}, run {tok}",
            "run-python-tests.py: shard 0/2 failed (exit 1)",
        ])
        self.assertEqual(dead.literal(), Counter({
            ("shard", "Python shard 0/2: 12 modules, run <token>"): 1,
            ("run", "run-python-tests.py: unittest run <token> begins"): 1, ("", "Fatal Python error: Aborted"): 1,
            ("shard", f"{failed0}, run <token>"): 1, ("", failed0): 1,
        }), "with no closed run of its token, a record compares as its line, the token masked; a record"
            " without a token is a line")
        runs = mergebuild._runner_scopes([  # pyright: ignore[reportPrivateUsage]
            f"Python shard 0/2: 12 modules, run {tok}", "startup banner", begin, fail, erred, ends.format(2), "cleanup",
            f"{failed0}, run {tok}", f"Python shard 1/2: 4 modules, run {oth}", f"{other}begins", f"{other}ends: 0 failing",
            "shutdown", f"{failed1}, run {oth}",
        ])
        self.assertEqual(runs.literal(), Counter({
            ("count", "Python shard 0/2: <modules> modules, run <token>"): 1, ("", "startup banner"): 1, ("", "cleanup"): 1,
            ("shard", f"{failed0}: {test}"): 1, ("shard", f"{failed0}: {error}"): 1,
            ("count", "Python shard 1/2: <modules> modules, run <token>"): 1, ("", "shutdown"): 1,
            ("shard", f"{failed1}: no failing test"): 1,
        }), "a shard's records key by the closed run their token names, wherever they stand")
        self.assertEqual(runs.breaks, frozenset({2, 5}))
        legacy = mergebuild._runner_scopes(["Python shard 0/02: 12 modules, run " + tok, begin, ends.format(0)])  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(legacy.closed, 0, "a header off the one spelling names no run")
        evidence = mergebuild._failure_evidence  # pyright: ignore[reportPrivateUsage]
        detail = "      new diagnostic"
        split = mergebuild._runner_scopes([owners[0], "FAIL  check", begin, ends.format(0), detail])  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(evidence(split.rest, split), {
            ("count", "Python shard 0/2: <modules> modules, run <token>"): 1, ("", "FAIL  check"): 1, ("", detail): 1,
        }, "no detail line across a closed run")
        self.assertEqual(evidence(["FAIL  check", detail]), {("", "FAIL  check"): 1})
        key_of = mergebuild._literal  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(key_of("Python shard 0/8: 12 modules"), ("", "Python shard 0/8: 12 modules"),
                         "outside the runner's reports, a shard header is a line")
        for near_miss in (f"Python shard 0/2: 12 modules, run {tok.upper()}", f"Python shard 0/2: 12 modules, run {tok} ",
                          f"{failed0}, run {tok[:15]}"):
            self.assertEqual(mergebuild._runner_scopes([near_miss, begin, ends.format(0)]).key(0, near_miss),  # pyright: ignore[reportPrivateUsage]
                             (("", near_miss),))

    def test_overrun_keeps_middle_diagnostics(self) -> None:
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"ordinary\n" * 300 + b"HARNESS overrun exit: 1\n" + b"ordinary\n" * 300)
            handle.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mergebuild._say_progress("fixture", 10, 10, handle.name)  # pyright: ignore[reportPrivateUsage]
            self.assertIn("HARNESS overrun exit: 1", out.getvalue())

    def test_overrun_scans_diagnostics_once(self) -> None:
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"ordinary\n" * 20000 + b"HARNESS middle exit: 1\n" + b"ordinary\n" * 20000)
            handle.flush()
            with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                mergebuild, "_diagnostics", wraps=mergebuild._diagnostics  # pyright: ignore[reportPrivateUsage]
            ) as scan:
                mergebuild._say_progress("fixture", 10, 10, handle.name)  # pyright: ignore[reportPrivateUsage]
            self.assertEqual(scan.call_count, 1)

    def test_overrun_with_an_unreadable_log_reports_it(self) -> None:
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"output\n")
            handle.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch("builtins.open", side_effect=PermissionError("denied")):
                mergebuild._say_progress("fixture", 10, 10, handle.name)  # pyright: ignore[reportPrivateUsage]
            self.assertIn("the build log could not be read", out.getvalue())

    def test_a_huge_log_and_an_endless_line_are_read_bounded(self) -> None:
        lines = self.shown(b"start\n" + b"x" * (5 * 1024 * 1024) + b"\nend\n")
        self.assertEqual(lines[0], "start")
        self.assertEqual(lines[-1], "end")
        self.assertTrue(all(len(line) < mergebuild.LINE_CHARS + 40 for line in lines))
        self.assertIn("its middle is left out", "\n".join(lines))


class PastTheCap(Repo):
    """drift.py's PAST GITHUB'S CAP (#2414), from ``Merge.drift`` on: a compare cut at 300 files is read
    again in the merge's clone, and no failure of that read is an answer."""

    def setUp(self) -> None:
        super().setUp()
        Path(self.work, "zz-old.txt").write_text("".join(f"line {n}\n" for n in range(40)))
        Path(self.work, "zz-doc.md").write_text("doc\n")
        self.fork = self.commit("fork", "refs/heads/main")
        for n in range(COMPARE_CAP):
            Path(self.work, f"run-{n:03}").write_text(f"{n}\n")
        self.write([*API, "keep"])
        git(self.work, "mv", "zz-old.txt", "zz-new.txt")
        Path(self.work, "zz-doc.md").write_text("the PR's\n")
        with Path(self.work, "zz-new.txt").open("a") as f:
            f.write("the PR's\n")
        self.head = self.commit("pr", "refs/pull/7/head")
        git(self.work, "checkout", "-q", "--detach", self.fork)
        self.write(["seam() { :; }", *API[1:]])
        with Path(self.work, "zz-old.txt").open("a") as f:
            f.write("the base's\n")
        self.tip = self.commit("base", "refs/heads/main")
        self.failing = ""  # the compare that does not answer

    def commit(self, message: str, ref: str) -> str:
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", message)
        git(self.work, "push", "-q", self.remote, f"HEAD:{ref}")
        return git(self.work, "rev-parse", "HEAD")

    def compare(self, base: str, head: str) -> str:
        """GitHub's compare: the first 300 files by name, no rename paired. api.sh alone has a patch, the
        one whose hunks the cases judge."""
        names = git(self.work, "diff", "--name-only", "--no-renames", self.fork, head).split("\n")[:COMPARE_CAP]
        files: list[dict[str, object]] = []
        for name in names:
            entry: dict[str, object] = {"filename": name}
            if name == "api.sh":
                patch = git(self.work, "diff", self.fork, head, "--", name)
                patch = patch[patch.index("@@"):]
                signs = Counter(line[:1] for line in patch.split("\n"))
                entry |= {"patch": patch, "additions": signs["+"], "deletions": signs["-"]}
            files.append(entry)
        return json.dumps({"behind_by": 1, "ahead_by": 1, "merge_base_commit": {"sha": self.fork}, "files": files})

    def answer(self, _name: str, args: Sequence[str]) -> proc.Completed:
        path = args[1]
        if "/pulls/7" in path:
            return proc.Completed(0, f"main\t{self.head}\tclean\n", "")
        if "/commits/main" in path:
            return proc.Completed(0, f"{self.tip}\n", "")
        base, _, head = path.partition("/compare/")[2].partition("?")[0].partition("...")
        if self.failing == head:
            return proc.Completed(1, "", "gh: Bad Gateway (HTTP 502)\n")
        return proc.Completed(0, self.compare(base, head), "")

    def read(self, checkout: str | None = None, cwd: str = "") -> tuple[drift.Drift, str]:
        """``Merge.drift`` and what it said, the clone's refs and work tree as they were."""
        session = GhSession(load_config({"SHIP_PR_API_ATTEMPTS": "1"}), run=self.answer, sleep=lambda _: None)
        merge = Merge(session, "owner/repo", "7", load_gate_config({}), FuncClock(), Options("7", checkout=checkout))
        refs = self.refs()
        os.chdir(cwd or self.dir)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            found = merge.drift()
        self.assert_untouched(refs)
        return found, out.getvalue()

    def test_the_clone_names_the_overlap_past_the_cap(self) -> None:
        absent = subprocess.run(["git", "-C", self.clone, "cat-file", "-e", self.head], capture_output=True, check=False)
        self.assertNotEqual(absent.returncode, 0, "the fixture's clone lacks the head: the merge fetches it")
        for checkout, cwd in ((self.clone, ""), (None, self.clone)):
            with self.subTest(checkout=checkout):
                found, out = self.read(checkout, cwd)
                self.assertEqual(found.overlap, ["api.sh", "zz-old.txt"], out)
                assert found.pr_paths is not None
                self.assertEqual((len(found.pr_paths), found.base_paths), (304, ["api.sh", "zz-old.txt"]))
                self.assertEqual(found.renamed, {"zz-old.txt": ["zz-new.txt"], "zz-new.txt": ["zz-old.txt"]})
                self.assertEqual(found.rc, 1)
                self.assertNotIn("UNKNOWN", out)
                self.assertIn("base-drift file lists owner/repo#7: 304 path(s) changed by the PR and 2 by main, read with git", out)
                self.assertIn("(hunks unread for 1 of them", out)
                self.assertIn('counted as meeting: ["zz-old.txt"])', out, "GitHub's cut list has no hunks of it")
                self.assertIn('1 more path(s) in disjoint hunks only: ["api.sh"]', out)

    def test_an_unlisted_path_is_seen_by_the_build_trigger(self) -> None:
        config = BuildConfig("make", ("zz-new.*",))
        self.assertIn("1 build input(s) changed on both sides: zz-old.txt", build_reason(self.read(self.clone)[0], config)[0] or "")
        self.assertIsNone(build_reason(self.read(self.clone)[0], BuildConfig("make", ("zz-doc.md",)))[0],
                          "only the PR changed it: before, any PR this long was UNKNOWN and built")

    def test_a_base_past_the_cap_is_read_too(self) -> None:
        self.head, self.tip = self.tip, self.head
        git(self.work, "push", "-q", "-f", self.remote, f"{self.head}:refs/pull/7/head", f"{self.tip}:refs/heads/main")
        found, out = self.read(self.clone)
        self.assertEqual(found.overlap, ["api.sh", "zz-old.txt"], out)

    def test_the_clones_replacements_and_rename_limit_are_not_read(self) -> None:
        git(self.clone, "fetch", "-q", "origin", "refs/pull/7/head")
        git(self.clone, "replace", self.head, self.fork)
        git(self.clone, "config", "diff.renameLimit", "1")
        found, out = self.read(self.clone)
        self.assertEqual(found.overlap, ["api.sh", "zz-old.txt"], out)
        self.assertEqual(found.renamed, {"zz-old.txt": ["zz-new.txt"], "zz-new.txt": ["zz-old.txt"]})

    def test_a_submodule_the_checkout_ignores_still_counts(self) -> None:
        git(self.clone, "config", "diff.ignoreSubmodules", "all")
        self.fork = self.tip
        shas: list[str] = []
        for pinned, ref in ((self.head, "refs/pull/7/head"), (self.tip, "refs/heads/main")):
            git(self.work, "checkout", "-q", "--detach", self.fork)
            if not shas:
                for n in range(COMPARE_CAP):
                    Path(self.work, f"run-{n:03}").write_text(f"{n}\n")
                git(self.work, "add", "-A")
            git(self.work, "update-index", "--add", "--cacheinfo", f"160000,{pinned},vendor")
            git(self.work, "commit", "-q", "-m", ref)
            git(self.work, "push", "-q", "-f", self.remote, f"HEAD:{ref}")
            shas.append(git(self.work, "rev-parse", "HEAD"))
        self.head, self.tip = shas
        found, out = self.read(self.clone)
        self.assertEqual(found.overlap, ["vendor"], out)

    def test_no_answer_from_the_clone_stays_unknown(self) -> None:
        shallow = os.path.join(self.dir, "shallow")
        git(self.dir, "clone", "-q", "--depth", "1", f"file://{self.remote}", shallow)
        no_diff = mock.patch.object(mergebuild, "read_local_drift", return_value=None)
        no_git = mock.patch.object(mergebuild, "_history_gap", side_effect=OSError("no processes left"))
        cut = f"UNKNOWN — a compare file list reached GitHub's {COMPARE_CAP}-file cap and may be truncated; "
        for checkout, broken, why in (
            (None, None, f"{self.dir} is in no clone of owner/repo to read them from (name one with -C <clone>)"),
            (shallow, None, f" is not read in {shallow} ("),
            (shallow, None, "), and nothing is fetched into a shallow clone"),
            (self.clone, no_diff, f"git could not diff them in {self.clone}"),
            (self.clone, no_git, f"git could not be run in {self.clone} (no processes left)"),
        ):
            with self.subTest(why=why), broken or contextlib.nullcontext():
                found, out = self.read(checkout)
                self.assert_unknown(found, out, why)
                self.assertIn(cut, out)
        self.failing = self.tip
        self.assert_unknown(*self.read(self.clone), "UNKNOWN — the reverse compare call did not answer")
        self.failing = ""
        git(self.work, "push", "-q", self.remote, ":refs/pull/7/head")
        fresh = os.path.join(self.dir, "fresh")
        git(self.dir, "clone", "-q", f"file://{self.remote}", fresh)  # a path would bring every object along
        self.assert_unknown(*self.read(fresh), f"{cut}fetching the PR's head and main from origin in {fresh} failed (")
        git(self.work, "push", "-q", self.remote, f"{self.fork}:refs/pull/7/head")
        self.assert_unknown(*self.read(fresh), f"{cut}{self.head[:8]} is not read in {fresh} (")

    @unittest.skipIf(subprocess.run(["git", "--no-lazy-fetch", "version"], capture_output=True, check=False).returncode,
                     "git before 2.45 has no --no-lazy-fetch: such a clone is UNKNOWN there")
    def test_a_restricted_clone_answers_from_what_it_holds(self) -> None:
        git(self.remote, "config", "uploadpack.allowFilter", "true")
        git(self.work, "push", "-q", self.remote, f"{self.head}:refs/heads/topic")
        shallow, partial = os.path.join(self.dir, "shallow"), os.path.join(self.dir, "partial")
        url = f"file://{self.remote}"
        git(self.dir, "clone", "-q", "--depth=2", "--no-single-branch", url, shallow)
        self.assertEqual(git(shallow, "rev-parse", "--is-shallow-repository"), "true")
        found, out = self.read(shallow)
        self.assertEqual(found.overlap, ["api.sh", "zz-old.txt"], out)
        git(self.dir, "clone", "-q", "--no-checkout", "--filter=blob:none", url, partial)

        def lacking() -> int:
            return git(partial, "rev-list", "--objects", "--missing=print", "--all").count("?")

        before = lacking()
        self.assertGreater(before, 0, "the clone lacks blobs that pairing the PR's rename reads")
        self.assert_unknown(*self.read(partial), f"git could not diff them in {partial}")
        self.assertEqual(lacking(), before, "nothing was fetched into it")
        for side in (self.head, self.tip):
            git(partial, "diff", "--name-status", "-M", "-l0", self.fork, side)
        found, out = self.read(partial)
        self.assertEqual(found.overlap, ["api.sh", "zz-old.txt"], out)

    def assert_unknown(self, found: drift.Drift, out: str, why: str) -> None:
        self.assertIn(why, out)
        self.assertIn("BASE-DRIFT FILE OVERLAP UNKNOWN", out)
        self.assertEqual((found.rc, found.overlap, found.pr_paths, found.base_paths, found.renamed), (3, None, None, None, {}))
        self.assertIsNotNone(build_reason(found, BuildConfig("make", ("*.ml",)))[0], "an UNKNOWN side builds")


class Build(Repo):
    """``_build`` in a clone of a scratch remote whose path ends in owner/repo."""

    def test_a_clash_is_refused_with_the_build_output(self) -> None:
        head, _ = self.sides("hook", "seam() { :; }")
        rc, out = self.build(head)
        self.assertEqual(rc, 1, out)
        self.assertIn("FAILED", out)
        self.assertIn("  | ", out)
        self.assertIn("hook", out)
        self.assertIn("does not build", out)
        self.assertIn("main alone PASSED", out, "the base alone was built, and the failure is the merge's")
        self.assertIn("though each side is green on its own", out)

    def test_a_base_that_has_not_moved_builds_the_heads_own_tree(self) -> None:
        # THE FORCED BUILD's new case: the base's tip is the head's parent, so the merge commit's
        # tree is the head's, and the command still sees both parents (base first).
        self.write([*API, "keep"])
        git(self.work, "commit", "-q", "-a", "-m", "pr")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/pull/7/head")
        head = git(self.work, "rev-parse", "HEAD")
        self.tip = git(self.work, "rev-parse", "HEAD~1")
        rc, out = self.build(head, 'test "$(git rev-parse HEAD^{tree})" = "$(git rev-parse HEAD^2^{tree})"'
                                   ' && test "$(git rev-parse HEAD^1)" = "$SHIP_PR_MERGE_BASE_SHA" && sh ./api.sh')
        self.assertEqual(rc, 0, out)
        self.assertIn("PASSED", out)
        rc, out = self.build(head, "false")
        self.assertEqual(rc, 1, out)
        self.assertIn("FAILED", out)

    def test_a_merge_that_builds_passes(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head)
        self.assertEqual(rc, 0, out)
        self.assertIn("PASSED", out)
        self.assertIn("bare (this box has no run-time slots)", out)

    def test_merge_build_scratch_uses_state_unless_tmpdir_is_explicit(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        root = Path(self.dir)
        tmp = root / "explicit tmp"
        tmp.mkdir()
        # The first tempfile call may predate the environment in which the build runs.
        with mock.patch.object(tempfile, "tempdir", self.dir):
            for value, expected in (("", root / "state/merge-builds"), (str(tmp), tmp)):
                with self.subTest(tmpdir=value), mock.patch.dict(os.environ, {"TMPDIR": value}):
                    seen = root / f"seen-{expected.name}"
                    rc, out = self.build(head, f"pwd -P > {shlex.quote(str(seen))}")
                    self.assertEqual(rc, 0, out)
                    scratch = Path(seen.read_text().strip()).parent
                    self.assertEqual(scratch.parent, expected)
                    self.assertFalse(scratch.exists())

    def test_merge_build_scratch_refuses_a_missing_override(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        missing = os.path.join(self.dir, "absent tmp")
        with mock.patch.dict(os.environ, {"TMPDIR": missing}):
            rc, out = self.build(head)
        self.assertEqual(rc, 3, out)
        self.assertIn(f"{shlex.quote(missing)} cannot be written", out)
        self.assertFalse(os.path.exists(missing))

    def attempts(self) -> list[dict[str, Any]]:
        """The receipts of the commands run, without the rows that settle a passed candidate (#1723)."""
        rows = [json.loads(line) for line in
                (Path(self.dir) / "state/merge-builds/owner--repo.jsonl").read_text().splitlines()]
        return [row for row in rows if "outcome" in row]

    def test_log_and_status_survive_cleanup_on_pass_and_refusal(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        kept_head = Path(self.dir) / "state/merge-builds/logs/owner--repo/7" / head
        candidate = kept_head / self.tip
        seen = Path(self.dir) / "scratch-tree"
        for status in (0, 1):
            with self.subTest(status=status):
                command = f"pwd -P > {shlex.quote(str(seen))}; printf 'evidence {status}\\n'; exit {status}"
                rc, out = self.build(head, command)
                self.assertEqual(rc, status, out)
                receipts = self.attempts()
                receipt = receipts[-2] if status else receipts[-1]
                directory = Path(receipt["log_dir"])
                self.assertEqual(directory.parent, candidate / "build")
                with self.subTest(check="printed path"):
                    self.assertIn(f"retained log/status in {shlex.quote(str(directory))}", out)
                self.assertFalse(Path(seen.read_text().strip()).parent.exists(), "scratch was removed")
                with self.subTest(check="log survives"):
                    self.assertTrue((directory / "build.log").is_file())
                    self.assertEqual((directory / "build.log").read_text(), f"evidence {status}\n")
                with self.subTest(check="status survives"):
                    self.assertTrue((directory / "build.status").is_file())
                    self.assertEqual((directory / "build.status").read_text().strip(), str(status))
                self.assertEqual(receipt["outcome"], "passed" if status == 0 else "failed")
                self.assertEqual(list(kept_head.iterdir()), [candidate], "same-candidate retries reuse the candidate directory")
                self.assertEqual(list((candidate / "build").glob("*/build.log")), [directory / "build.log"])
                if status:
                    previous = Path(receipts[0]["log_dir"])
                    self.assertNotEqual(previous, directory)
                    self.assertFalse(previous.exists(), "the first receipt no longer resolves after replacement")
                    base = Path(receipts[-1]["log_dir"])
                    self.assertEqual(base.parent, candidate / "base")
                    self.assertEqual((base / "base.log").read_text(), "evidence 1\n")

    def test_interrupted_status_copy_leaves_the_previous_pair(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head, "printf 'first attempt\\n'")
        self.assertEqual(rc, 0, out)
        receipt = Path(self.dir) / "state/merge-builds/owner--repo.jsonl"
        first = receipt.read_text()
        directory = Path(self.attempts()[0]["log_dir"])
        copyfile = shutil.copyfile
        copied: list[str] = []

        def fail_status(source: str, destination: str | os.PathLike[str]) -> None:
            if Path(source).name == "build.status":
                raise OSError("status copy interrupted")
            copyfile(source, destination)
            copied.append(Path(source).name)

        with mock.patch.object(mergebuild.shutil, "copyfile", side_effect=fail_status):
            rc, out = self.build(head, "printf 'second attempt\\n'; exit 1")
        self.assertEqual(rc, 3, out)
        self.assertIn("status copy interrupted", out)
        self.assertEqual(copied, ["build.log"], "the new log copied before the status failed")
        self.assertEqual(receipt.read_text(), first)
        self.assertEqual((directory / "build.log").read_text(), "first attempt\n")
        self.assertEqual((directory / "build.status").read_text().strip(), "0")
        self.assertEqual(list(directory.parent.glob("*/build.log")), [directory / "build.log"])

    def test_never_started_attempts_have_a_distinct_receipt(self) -> None:
        subject = mergebuild._Subject("fixture", "NOT built", "REFUSED", "7", "owner/repo")  # pyright: ignore[reportPrivateUsage]
        head = "a" * 40
        for code in (1, 124):
            with self.subTest(wrapper_status=code), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(mergebuild, "_supervised", return_value=proc.Completed(code, "", "")), \
                    mock.patch.object(mergebuild.time, "monotonic", side_effect=[10.0, 17.0]):
                ran = mergebuild._run(  # pyright: ignore[reportPrivateUsage]
                    subject, BuildConfig("true", ("*",), 60), "unused-runner", None,
                    self.dir, self.dir, "build", "main", "b" * 40, head, "fixture",
                )
                self.assertFalse(ran.started)
                rows = [json.loads(line) for line in
                        (Path(self.dir) / "state/merge-builds/owner--repo.jsonl").read_text().splitlines()]
                self.assertEqual(rows[-1]["outcome"], "unstarted")
                self.assertEqual(rows[-1]["seconds"], 7, "explicitly the wrapper wait, not command duration")
                directory = Path(rows[-1]["log_dir"])
                self.assertEqual((directory / "build.log").read_bytes(), b"")
                self.assertEqual((directory / "build.status").read_bytes(), b"")
                self.assertEqual(buildhistory.read("owner/repo", "true"), [])

    def test_retention_error_refuses(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        with mock.patch.object(mergebuild.shutil, "copyfile", side_effect=OSError("disk full")):
            rc, out = self.build(head)
        self.assertEqual(rc, 3, out)
        self.assertIn("could not retain merge-build log/status", out)

    @unittest.skipUnless(os.name == "posix", "retention locking needs POSIX")
    def test_same_candidate_retry_waits_before_staging(self) -> None:
        import fcntl

        scratch = Path(self.dir)
        first_log, first_status = scratch / "first.log", scratch / "first.status"
        second_log, second_status = scratch / "second.log", scratch / "second.status"
        first_log.write_text("first attempt\n")
        first_status.write_text("0\n")
        second_log.write_text("second attempt\n")
        second_status.write_text("1\n")
        candidate = ("owner/repo", "7", "a" * 40, "b" * 40, "build")
        flock = fcntl.flock
        contended = threading.Event()

        def observe_lock(lock: io.BufferedWriter, operation: int) -> None:
            self.assertEqual(operation, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                flock(lock, operation | fcntl.LOCK_NB)
            contended.set()
            flock(lock, operation)

        def retry() -> str:
            with mergebuild._retain(*candidate, str(second_log), str(second_status)) as attempt:  # pyright: ignore[reportPrivateUsage]
                assert attempt is not None
                return attempt

        with concurrent.futures.ThreadPoolExecutor(1) as workers:
            with (
                mergebuild._retain(*candidate, str(first_log), str(first_status)) as attempt,  # pyright: ignore[reportPrivateUsage]
                mock.patch.object(fcntl, "flock", side_effect=observe_lock),
            ):
                assert attempt is not None
                first = Path(attempt)
                pending = workers.submit(retry)
                self.assertTrue(contended.wait(5), "the retry must contend on the first writer's lock")
                self.assertFalse((first.parent / ".pending").exists(), "the retry is waiting before either copy")
                self.assertEqual((first / "build.log").read_text(), "first attempt\n")
                self.assertEqual((first / "build.status").read_text(), "0\n")
            second = Path(pending.result(timeout=5))
        self.assertEqual((second / "build.log").read_text(), "second attempt\n")
        self.assertEqual((second / "build.status").read_text(), "1\n")
        self.assertFalse(first.exists(), "the retry retired only the previous attempt")

    @contextlib.contextmanager
    def retirement_failing(self) -> Generator[None]:
        """LOG RETENTION's removal of the earlier attempt fails."""
        rmtree = shutil.rmtree

        def fail_retirement(path: str | os.PathLike[str], ignore_errors: bool = False) -> None:
            if Path(path).name == ".retired":
                raise PermissionError("retired evidence is read-only")
            rmtree(path, ignore_errors=ignore_errors)

        with mock.patch.object(mergebuild.shutil, "rmtree", side_effect=fail_retirement):
            yield

    @contextlib.contextmanager
    def legacy_removal_failing(self) -> Generator[None]:
        """Its removal of the pair an older writer left in the candidate's directory fails."""
        with mock.patch.object(mergebuild.Path, "unlink", side_effect=PermissionError("legacy evidence is read-only")):
            yield

    def test_published_pair_has_a_receipt_when_retirement_fails(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head, "printf 'first attempt\\n'")
        self.assertEqual(rc, 0, out)
        first = Path(self.attempts()[0]["log_dir"])
        with self.retirement_failing():
            rc, out = self.build(head, "printf 'second attempt\\n'")
        self.assertEqual(rc, 3, out)
        self.assertIn("retired evidence is read-only", out)
        rows = self.attempts()
        self.assertEqual(len(rows), 2, "the receipt was written before retirement")
        second = Path(rows[-1]["log_dir"])
        self.assertFalse(first.exists(), "the older attempt was renamed before its deletion failed")
        self.assertIn(f"retained log/status in {shlex.quote(str(second))}", out)
        self.assertEqual((second / "build.log").read_text(), "second attempt\n")
        self.assertEqual((second / "build.status").read_text().strip(), "0")

        rc, out = self.build(head, "printf 'third attempt\\n'")
        self.assertEqual(rc, 0, out)
        kept, = first.parent.glob("*/build.log")
        self.assertEqual(kept.read_text(), "third attempt\n")

    def test_a_passed_build_names_its_merge_commit_and_both_parents_in_full(self) -> None:
        """PROVENANCE (#1024): the scratch repository goes with the build, so what the build
        tested survives only in its output -- the merge commit and both parents, all 40 hex."""
        head, tip = self.sides("keep", "seam() { :; }")
        seen = os.path.join(self.dir, "seen")
        rc, out = self.build(head, f'{{ git rev-parse HEAD; pwd -P; }} > {seen} && sh ./api.sh')
        self.assertEqual(rc, 0, out)
        self.assertIn("PASSED", out)
        with open(seen, encoding="utf-8") as f:
            merge_sha, tree = f.read().split("\n")[:2]
        self.assertRegex(merge_sha, r"\A[0-9a-f]{40}\Z")
        self.assertFalse(os.path.exists(tree), "the scratch repository is removed after the build")
        self.assertIn(
            f"merge build owner/repo#7: merge commit {merge_sha}, parents main at {tip} and the gated head {head}\n",
            out,
        )
        self.assertIn(f"({merge_sha[:8]}) bare (this box has no run-time slots)", out, "the abbreviated line stands")
        self.assertLess(out.index(merge_sha), out.index("; building "), "named before the build runs")

    def test_a_process_the_build_leaves_behind_is_ended(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        staying, said = self.staying("left-behind")
        os.chdir(self.clone)
        out = io.StringIO()
        command = f"{staying} & while [ ! -s {shlex.quote(said)} ]; do sleep 0.05; done; sh ./api.sh"
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                "owner/repo", "7", head, "main", self.tip, BuildConfig(command, ("*.sh",), 60), "test"
            )
        self.assertIn("PASSED", out.getvalue())
        self.assert_ended(said, "the group was ended after its leader exited")

    def test_the_command_is_told_both_sides_and_the_parent_order(self) -> None:
        """THE COMMAND'S CONTRACT (ludics-lite#635): HEAD's first parent is the base's tip, its
        second the gated head, and the environment names both."""
        head, tip = self.sides("keep", "seam() { :; }")
        command = (
            f'test "$SHIP_PR_MERGE_BASE_SHA" = {tip} && test "$SHIP_PR_MERGE_HEAD_SHA" = {head}'
            ' && test "$(git rev-parse HEAD^1)" = "$SHIP_PR_MERGE_BASE_SHA"'
            ' && test "$(git rev-parse HEAD^2)" = "$SHIP_PR_MERGE_HEAD_SHA"'
            ' && git merge-base "$SHIP_PR_MERGE_BASE_SHA" "$SHIP_PR_MERGE_HEAD_SHA" && sh ./api.sh'
        )
        os.environ[mergebuild.BASE_SHA_VAR] = "inherited"
        try:
            rc, out = self.build(head, command)
        finally:
            del os.environ[mergebuild.BASE_SHA_VAR]
        self.assertEqual(rc, 0, out)
        self.assertIn("PASSED", out)

    def test_first_build_sets_base_ref_and_refresh_for_plan_and_command(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        seen = os.path.join(self.dir, "seen")
        plan = (
            f'printf "plan %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)}'
            ' && echo "ship-pr-merge-plan: nothing-owed"'
        )
        command = (
            f'printf "command %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)}'
            ' && sh ./api.sh'
        )
        config = BuildConfig(command, ("*.sh",), 60, plan=plan)
        os.chdir(self.clone)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {mergebuild.BASE_REF_VAR: "inherited-branch", mergebuild.REFRESH_VAR: "1"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            verdict = mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                "owner/repo", "7", head, "main", self.tip, config, "test"
            )
        self.assertIsNotNone(verdict, out.getvalue())
        self.assertEqual(Path(seen).read_text().splitlines(), ["plan main 0", "command main 0"])

    def test_non_default_target_branch_reaches_plan_command_and_recheck(self) -> None:
        """A PR targeting a non-default branch (with a slash) passes that bare name to plan,
        command and recheck on both the first build and a disjoint refresh."""
        # Branch release/1.3 off the initial commit before advancing main elsewhere.
        git(self.work, "checkout", "-q", "-b", "release/1.3")
        self.write(["seam() { :; }", *API[1:]])
        git(self.work, "commit", "-q", "-a", "-m", "release base")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/release/1.3")
        base1 = git(self.work, "rev-parse", "HEAD")

        git(self.work, "checkout", "-q", "--detach", base1)
        self.write(["seam() { :; }", *API[1:], "keep"])
        git(self.work, "commit", "-q", "-a", "-m", "pr on release/1.3")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/pull/7/head")
        head = git(self.work, "rev-parse", "HEAD")

        git(self.work, "checkout", "-q", "release/1.3")
        Path(self.work, "sibling.md").write_text("disjoint\n")
        git(self.work, "add", "sibling.md")
        git(self.work, "commit", "-q", "-m", "disjoint release advance")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/release/1.3")
        base2 = git(self.work, "rev-parse", "HEAD")

        seen = os.path.join(self.dir, "seen")
        cfg_text = "\n".join([
            "trigger always",
            f'plan printf "plan %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)} && echo "ship-pr-merge-plan: nothing-owed"',
            f'command printf "command %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)} && sh ./api.sh',
            f'recheck printf "recheck %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)} && sh ./api.sh',
            "timeout 60",
            "",
        ])
        session = GhSession(
            load_config({"SHIP_PR_API_ATTEMPTS": "1"}),
            run=lambda _name, _args: proc.Completed(0, cfg_text, ""),
            sleep=lambda _: None,
        )
        os.chdir(self.clone)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {mergebuild.BASE_REF_VAR: "main", mergebuild.REFRESH_VAR: "9"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            initial = mergebuild.merge_build(
                session, "owner/repo", "7", head, drift.Drift(0, "release/1.3", head, base1),
                mergebuild.read_config(session, "owner/repo", 100),
            )
            assert initial is not None
            self.assertEqual(initial.base_ref, "release/1.3")
            refreshed = mergebuild.refresh_build(
                "owner/repo", "7", initial, base2,
                checkout=None, ceiling=None, prior_override_base=None, require_disjoint=True,
            )
        self.assertEqual(refreshed.base_ref, "release/1.3")
        self.assertEqual(
            Path(seen).read_text().splitlines(),
            ["plan release/1.3 0", "command release/1.3 0", "plan release/1.3 1", "recheck release/1.3 1"],
            out.getvalue(),
        )

    def test_base_alone_receives_base_ref_and_refresh_on_refresh_failure(self) -> None:
        head, base1 = self.sides("keep", "seam() { :; }")
        git(self.work, "checkout", "-q", "--detach", base1)
        Path(self.work, "sibling.md").write_text("disjoint\n")
        git(self.work, "add", "sibling.md")
        git(self.work, "commit", "-q", "-m", "advance")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        base2 = git(self.work, "rev-parse", "HEAD")

        seen = os.path.join(self.dir, "seen")
        recheck = (
            f'side=$(if git diff --quiet HEAD^1 HEAD; then echo base; else echo merge; fi); '
            f'printf "%s %s %s\\n" "$side" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)}; '
            'echo "shared red"; exit 1'
        )
        config = BuildConfig("true", ("*.sh",), 60, recheck=recheck)
        initial = mergebuild.BuildVerdict(head, "main", base1, config)
        os.chdir(self.clone)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {mergebuild.BASE_REF_VAR: "wrong", mergebuild.REFRESH_VAR: "0"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
            self.assertRaises(cli.Exit) as caught,
        ):
            mergebuild.refresh_build(
                "owner/repo", "7", initial, base2,
                checkout=None, ceiling=None, prior_override_base=None,
            )
        self.assertEqual(caught.exception.rc, 1, out.getvalue())
        self.assertEqual(Path(seen).read_text().splitlines(), ["merge main 1", "base main 1"])

    def test_context_independent_full_refresh_pass_is_reused_on_retry(self) -> None:
        """A project ignoring both variables (no recheck) keeps existing pass reuse after a full
        refresh when a failed merge call is re-armed on the same candidate."""
        head, base1 = self.sides("keep", "seam() { :; }")
        git(self.work, "checkout", "-q", "--detach", base1)
        Path(self.work, "sibling.md").write_text("disjoint\n")
        git(self.work, "add", "sibling.md")
        git(self.work, "commit", "-q", "-m", "advance")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        base2 = git(self.work, "rev-parse", "HEAD")

        seen = os.path.join(self.dir, "seen")
        command = f'echo ran >> {shlex.quote(seen)} && sh ./api.sh'
        config = BuildConfig(command, ("*.sh",), 60)
        os.chdir(self.clone)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            first = mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                "owner/repo", "7", head, "main", base1, config, "test"
            )
            assert first is not None
            refreshed = mergebuild.refresh_build(
                "owner/repo", "7", first, base2,
                checkout=None, ceiling=None, prior_override_base=None,
            )
            retried = mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                "owner/repo", "7", head, "main", base2, config, "test"
            )
            assert retried is not None
        self.assertEqual(refreshed.base_sha, base2)
        self.assertIn("NOT rebuilt", out.getvalue())
        self.assertEqual(Path(seen).read_text().splitlines(), ["ran", "ran"], out.getvalue())

    def test_the_builds_git_writes_stay_in_its_own_repository(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head, "git tag built && git branch built2 && git update-ref refs/remotes/origin/main HEAD && sh ./api.sh")
        self.assertEqual(rc, 0, out)
        self.assertIn("PASSED", out)

    def test_a_sparse_clone_still_builds_the_whole_merge(self) -> None:
        head, _ = self.sides("hook", "seam() { :; }")
        git(self.clone, "sparse-checkout", "set", "--no-cone", "/nothing-here")
        self.assertFalse(os.path.exists(os.path.join(self.clone, "api.sh")))
        rc, out = self.build(head)
        self.assertEqual(rc, 1, out)
        self.assertIn("hook", out)

    def test_a_shallow_clone_is_refused(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        shutil.rmtree(self.clone)
        git(self.dir, "clone", "-q", "--depth", "1", "file://" + self.remote, self.clone)
        rc, out = self.build(head)
        self.assertEqual(rc, 2, out)
        self.assertIn("is shallow", out)

    def test_a_clone_read_git_does_not_answer_is_exit_3(self) -> None:
        """#2104: a failed partial-clone read is no full clone, nor are remotes git does not list a
        clone of another repository."""
        head, _ = self.sides("keep", "seam() { :; }")
        self.clone = shutil.move(self.clone, os.path.join(self.dir, "a clone"))  # messages quote it
        for words, says in (
            ("partialclone", f"git could not say whether the clone this merge runs in ({self.clone}) is partial (timed out)"),
            ("--is-shallow-repository", f"git could not say whether the clone this merge runs in ({self.clone}) is shallow (timed out)"),
            (REMOTE_URLS, f"git could not list the remotes of {shlex.quote(self.clone)} (timed out)"),
            ("--show-toplevel", f"git could not say which checkout {shlex.quote(self.clone)} is in (timed out)"),
        ):
            with self.subTest(says=says):
                with failing_git(words):
                    rc, out = self.build(head)
                self.assertEqual(rc, 3, out)
                self.assertIn(says, out)
                self.assertNotIn("PASSED", out)

    def test_the_preflight_leaves_an_unread_clone_to_the_build_step(self) -> None:
        self.clone = shutil.move(self.clone, os.path.join(self.dir, "a clone"))  # messages quote it
        for words, says in ((REMOTE_URLS, "list the remotes of {}"), ("--show-toplevel", "say which checkout {} is in")):
            with self.subTest(says=says):
                said = io.StringIO()
                session = mock.Mock()
                session.retry.side_effect = AssertionError("the config was read")
                with failing_git(words), contextlib.redirect_stderr(said):
                    mergebuild.clone_preflight(session, "owner/repo", "7", self.clone)
                self.assertIn(f"git could not {says.format(shlex.quote(self.clone))} (timed out)", said.getvalue())
                self.assertIn("is unknown until its build step", said.getvalue())

    def test_only_gits_own_words_say_a_directory_is_in_no_checkout(self) -> None:
        """ludics#2191: git exits 128 for that and for every other fatal error."""
        outside, bare = os.path.join(self.dir, "out side"), os.path.join(self.dir, "bare.git")
        os.mkdir(outside)
        git(self.dir, "init", "-q", "--bare", bare)
        with mock.patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8", "LANGUAGE": "de"}):
            for where in (outside, bare, os.path.join(self.dir, "missing")):
                self.assertEqual(mergebuild.clone_of("owner/repo", where), (None, None), where)
        for status in (124, 128):
            with self.subTest(status=status), failing_git("--show-toplevel", status=status):
                with self.assertRaises(mergebuild.CloneUnread) as unread:
                    mergebuild.clone_of("owner/repo", outside)
                self.assertEqual((unread.exception.rc, unread.exception.message),
                                 (3, f"git could not say which checkout {shlex.quote(outside)} is in (timed out)."))
        Path(outside, ".git").write_text(f"gitdir: {self.dir}/gone\n", encoding="utf-8")
        # Git 2.55 says "not a git repository: (null)" of it, 2.56 "gitfile does not point to a valid repository".
        with self.assertRaisesRegex(mergebuild.CloneUnread, "out side' is in \\(fatal: (not a git repository: |gitfile )"):
            mergebuild.clone_of("owner/repo", outside)
        Path(self.clone, ".git", "config").write_text("[core\n", encoding="utf-8")
        for trace in ("0", "1"):  # its records come before git's fatal line
            with self.subTest(trace=trace), mock.patch.dict(os.environ, GIT_TRACE2=trace):
                with self.assertRaisesRegex(mergebuild.CloneUnread, "is in \\(fatal: bad config"):
                    mergebuild.clone_of("owner/repo", self.clone)

    def test_what_git_says_before_it_fails_does_not_hide_the_cause(self) -> None:
        """Review of ludics#2208: a warning or a trace record is no cause."""
        for status, said, cause in ((128, "a trace record\nfatal: bad config\n", "fatal: bad config"),
                                    (129, "usage: first\nfatal: second\n", "usage: first"), (3, "", "exit 3")):
            with self.subTest(status=status), failing_git(REMOTE_URLS, status=status, said=said):
                with self.assertRaises(mergebuild.CloneUnread) as unread:
                    mergebuild.remotes_of(self.clone, "owner/repo")
                self.assertTrue(unread.exception.message.endswith(f" ({cause})."), unread.exception.message)
        git_defaults = mergebuild._git.__kwdefaults__  # pyright: ignore[reportPrivateUsage]
        with FakeTool("git") as fake, mock.patch.dict(git_defaults, timeout=2):
            Path(fake.dir, "git").write_text("#!/bin/sh\necho 'warning: first' >&2\nexec sleep 60\n", encoding="utf-8")
            with self.assertRaisesRegex(mergebuild.CloneUnread, r"is in \(git: no answer in 2s\)\.$"):
                mergebuild.clone_of("owner/repo", self.clone)
            with self.assertRaisesRegex(mergebuild.CloneUnread, r"list the remotes of .* \(git: no answer in 2s\)\.$"):
                mergebuild.remotes_of(self.clone, "owner/repo")

    def test_a_timeout_is_the_cause_past_what_git_said_before_it(self) -> None:
        """ludics#2235."""
        head, _ = self.sides("keep", "seam() { :; }")
        real, path = mergebuild._git, shutil.which("git")  # pyright: ignore[reportPrivateUsage]
        assert path is not None
        for verb, says in (("fetch", "fetching its head and main from "), ("ls-remote", "could not be read back after the fetch"),
                           ("merge-tree", "git could not compute the merge of "), ("checkout", "could not be checked out (")):
            def bounded(args: list[str], cwd: str, *, verb: str = verb, **kw: Any) -> Any:
                if verb in args:
                    kw["timeout"] = 1
                return real(args, cwd, **kw)

            with self.subTest(verb=verb), FakeTool("git") as fake, mock.patch.object(mergebuild, "_git", bounded):
                Path(fake.dir, "git").write_text(
                    f"#!/bin/sh\nfor a; do\n  [ \"$a\" != {verb} ] || {{ printf 'warning: first' >&2; exec sleep 60; }}\ndone\n"
                    f'exec {shlex.quote(os.path.abspath(path))} "$@"\n', encoding="utf-8")
                rc, out = self.build(head)
                self.assertNotEqual(rc, 0, out)
                self.assertIn(says, out)
                self.assertIn("(git: no answer in 1s", out)  # a line of its own
                self.assertNotIn("warning: first", out)
        with failing_git("fetch", status=128, said="ssh: no route to host\nfatal: Could not read from remote repository.\n"):
            rc, out = self.build(head)
        self.assertEqual(rc, 3, out)
        self.assertIn(" failed (ssh: no route to host), so the merge commit was not built.", out)

    def test_a_textual_conflict_is_refused(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        # A second PR head that rewrites the first line too: the merge cannot be made.
        git(self.work, "checkout", "-q", "--detach", head)
        self.write(["other() { :; }", *API[1:], "keep"])
        git(self.work, "commit", "-q", "-a", "-m", "pr2")
        git(self.work, "push", "-q", "-f", self.remote, "HEAD:refs/pull/7/head")
        rc, out = self.build(git(self.work, "rev-parse", "HEAD"))
        self.assertEqual(rc, 1, out)
        self.assertIn("does not merge cleanly", out)

    def test_a_moved_head_is_superseded(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build("0" * 40)
        self.assertEqual(rc, 5, out)
        self.assertIn(f"its head on origin is {head[:8]}, not 00000000", out)

    def test_a_force_push_over_a_head_the_clone_holds_is_superseded(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        git(self.clone, "fetch", "-q", "origin", "refs/pull/7/head")  # the clone holds the gated head
        git(self.work, "checkout", "-q", "--detach", head)
        self.write([*API, "keep", "# amended"])
        git(self.work, "commit", "-q", "-a", "-m", "amended")
        git(self.work, "push", "-q", "-f", self.remote, "HEAD:refs/pull/7/head")
        rc, out = self.build(head)
        self.assertEqual(rc, 5, out)
        self.assertIn("SUPERSEDED", out)

    def test_an_inherited_git_dir_aims_nothing_at_the_clone(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        os.environ["GIT_DIR"] = os.path.join(self.clone, ".git")
        try:
            rc, out = self.build(head, "git tag built && sh ./api.sh")
        finally:
            del os.environ["GIT_DIR"]
        self.assertEqual(rc, 0, out)

    def test_a_partial_clone_is_refused(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        git(self.remote, "config", "uploadpack.allowFilter", "true")
        shutil.rmtree(self.clone)
        git(self.dir, "clone", "-q", "--filter=blob:none", "file://" + self.remote, self.clone)
        rc, out = self.build(head)
        self.assertEqual(rc, 2, out)
        self.assertIn("partial clone", out)

    def test_a_command_no_exec_takes_is_a_config_error(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head, "sh ./api.sh\0oops")
        self.assertEqual(rc, 2, out)
        self.assertIn("cannot be run", out)

    def test_a_timeout_is_no_verdict(self) -> None:
        head, _ = self.sides("sleep 30", "seam() { :; }")
        os.chdir(self.clone)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            with self.assertRaises(cli.Exit) as caught:
                mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", head, "main", self.tip, BuildConfig("sh ./api.sh", ("*.sh",), 2), "test"
                )
        self.assertEqual(caught.exception.rc, 4, out.getvalue())
        self.assertIn("did not finish within", caught.exception.message)

    def assert_deadline_overrun(self, rc: int, out: str) -> None:
        with self.subTest(check="verdict"):
            self.assertEqual(rc, 4, out)
            self.assertIn("did not finish within", out)
            self.assertNotIn("PASSED", out)
        with self.subTest(check="receipt"):
            path = Path(self.dir) / "state/merge-builds/owner--repo.jsonl"
            row, = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual((Path(row["log_dir"]) / "build.status").read_text().strip(), "0")
            self.assertEqual(row["outcome"], "overran")
        with self.subTest(check="build history"):
            self.assertEqual([r.outcome for r in buildhistory.read("owner/repo", "true")], ["overran"])

    def test_a_status_at_the_supervisor_build_deadline_is_an_overrun(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        communicate = subprocess.Popen[bytes].communicate

        def struck(child: subprocess.Popen[bytes], input: bytes | None = None,
                   timeout: float | None = None) -> tuple[bytes, bytes]:
            out, err = communicate(child, input, timeout)
            argv = child.args
            # The actual status write wins the race to disk, while the supervisor's wait expires.
            if timeout == 60 and isinstance(argv, list) and argv[3:4] == ["merge-build"]:
                status = argv[6]
                os.utime(f"{status}.started", (1000, 1000))
                os.utime(status, (1003, 1003))
                raise subprocess.TimeoutExpired(argv, timeout)
            return out, err

        with mock.patch.object(mergebuild, "_slot_runner", return_value=None), \
                mock.patch.object(subprocess.Popen, "communicate", new=struck):
            rc, out = self.build(head, "true")
        self.assert_deadline_overrun(rc, out)
        self.assertEqual([r.seconds for r in buildhistory.read("owner/repo", "true")], [3])

    def slot_script(self, command: str) -> str:
        path = Path(self.dir) / "fake-slot.sh"
        path.write_text(
            'while [ "$#" -gt 0 ] && [ "$1" != --deadline ]; do shift; done\n'
            '[ "$2" = 60 ] && [ "$3" = -- ] || exit 2\n'
            f"shift 3\n{command}\n"
        )
        return str(path)

    def test_a_status_at_the_slot_build_deadline_is_an_overrun(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        # Run the real status writer, then report the slot's independent deadline.
        runner = self.slot_script('"$@" && exit 124')
        with mock.patch.object(mergebuild, "_slot_runner", return_value=runner):
            rc, out = self.build(head, "true")
        self.assert_deadline_overrun(rc, out)

    def test_a_base_alone_status_at_the_slot_build_deadline_is_an_overrun(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        # The candidate differs from its first parent. Only the base-alone tree reaches status 0.
        command = "git diff --quiet HEAD^1 HEAD"
        runner = self.slot_script('"$@" && exit 124')
        with mock.patch.object(mergebuild, "_slot_runner", return_value=runner):
            rc, out = self.build(head, command, override="check whether the base shares the failure")
        with self.subTest(check="verdict"):
            self.assertEqual(rc, 4, out)
            self.assertIn("FAILED (exit 1)", out)
            self.assertIn("the build of main alone", out)
            self.assertIn("did not finish within", out)
        with self.subTest(check="receipts"):
            path = Path(self.dir) / "state/merge-builds/owner--repo.jsonl"
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual((Path(rows[-1]["log_dir"]) / "base.status").read_text().strip(), "0")
            self.assertEqual([row["outcome"] for row in rows], ["failed", "overran"])

    def test_a_build_that_exits_124_within_its_bound_reports_its_status(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        runner = self.slot_script('exec "$@"')
        with mock.patch.object(mergebuild, "_slot_runner", return_value=runner):
            rc, out = self.build(head, "exit 124")
        self.assertEqual(rc, 1, out)
        self.assertIn("FAILED (exit 124)", out)
        self.assertNotIn("did not finish within", out)
        rows = (Path(self.dir) / "state/merge-builds/owner--repo.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["outcome"] for line in rows], ["failed", "failed"])

    def overrun(self, head: str, bound: int) -> tuple[str, str]:
        """An overrunning build under ``bound``: (what it said, the refusal)."""
        os.chdir(self.clone)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            with self.assertRaises(cli.Exit) as caught:
                mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", head, "main", self.tip, BuildConfig("sh ./api.sh", ("*.sh",), bound), "test"
                )
        self.assertEqual(caught.exception.rc, 4, out.getvalue())
        return out.getvalue(), caught.exception.message

    def test_an_overrun_says_how_far_it_got_and_what_a_re_run_would_do(self) -> None:
        """#982: ahrefs/ocannl#1735's worker re-ran an overrun the refusal told it to re-run. The
        first overrun has nothing to compare; the second knows a re-run repeats."""
        head, _ = self.sides("echo the-shell-tier-started; sleep 30", "seam() { :; }")
        said, refusal = self.overrun(head, 1)
        self.assertIn("having written", said)
        self.assertIn("| the-shell-tier-started", said)
        self.assertNotIn("Re-run merge", refusal)
        self.assertIn("No earlier build of this command is on record", refusal)
        self.assertEqual([r.outcome for r in buildhistory.read("owner/repo", "sh ./api.sh")], ["overran"])
        _, refusal = self.overrun(head, 1)
        self.assertIn("A re-run will likely repeat this overrun (1 earlier overrun(s))", refusal)
        self.assertIn("raise `timeout` in .github/ship-pr-merge-build", refusal)

    def test_lost_receipt_warns_on_failure_and_overrun(self) -> None:
        head, _ = self.sides("sleep 30", "seam() { :; }")
        (Path(self.dir) / "state/merge-builds/owner--repo.jsonl").mkdir(parents=True)
        rc, out = self.build(head, "exit 3")
        self.assertEqual(rc, 1, out)
        self.assertIn("could not confirm the build receipt (failed)", out)
        self.assertIn("could not confirm the base receipt (failed)", out)
        risk = "A retry may still reuse an earlier local pass or, where enabled, a CI pass for this merge."
        self.assertEqual(out.count(risk), 1, out)
        said, _ = self.overrun(head, 1)
        self.assertIn("could not confirm the build receipt (overran)", said)
        self.assertIn(risk, said)

    def test_an_overrun_past_tight_passes_says_a_re_run_likely_repeats_it(self) -> None:
        """A pass within the bound's last fifth is the #1994 case: the bound was already tight."""
        head, _ = self.sides("sleep 30", "seam() { :; }")
        buildhistory.record("owner/repo", "sh ./api.sh", "passed", 1, 1)
        _, refusal = self.overrun(head, 1)
        self.assertIn("A re-run will likely repeat this overrun (the slowest pass took 100% of the bound)", refusal)

    def test_an_overrun_out_of_line_with_its_passes_says_so(self) -> None:
        head, _ = self.sides("sleep 30", "seam() { :; }")
        buildhistory.record("owner/repo", "sh ./api.sh", "passed", 0, 2)
        _, refusal = self.overrun(head, 2)
        self.assertIn("out of line for the command", refusal)
        self.assertNotIn("will likely repeat", refusal)

    def test_a_pass_goes_into_the_history_and_a_failure_does_not(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head)
        self.assertEqual(rc, 0, out)
        self.assertEqual([r.outcome for r in buildhistory.read("owner/repo", "sh ./api.sh")], ["passed"])
        rc, out = self.build(head, "sh -c 'exit 3'")
        self.assertEqual(rc, 1, out)
        self.assertEqual(buildhistory.read("owner/repo", "sh -c 'exit 3'"), [])

    def ran(self, seen: str) -> int:
        return len(Path(seen).read_text().splitlines()) if os.path.exists(seen) else 0

    def test_a_re_armed_merge_takes_the_same_candidates_pass(self) -> None:
        """#1723 (lukstafi/ludics#1718's run-20 and run-21): the two merge commits differ in their
        timestamp alone, and the second merge built the same candidate again."""
        head, tip = self.sides("keep", "seam() { :; }")
        seen = os.path.join(self.dir, "seen")
        command = f"echo ran >> {shlex.quote(seen)} && sh ./api.sh"
        rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 1), out)
        receipts = Path(self.dir) / "state/merge-builds/owner--repo.jsonl"
        row = self.attempts()[-1]
        with mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("a slot was probed")):
            rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 1), out)
        self.assertIn(f"NOT rebuilt — this head merged with this base tree already PASSED on this box at {row['at']}", out)
        self.assertIn(os.path.join(row["log_dir"], "build.log"), out)
        self.assertEqual(len(receipts.read_text().splitlines()), 2, "no attempt, so no new receipt")
        # The base's tree is the key, not its commit: an empty commit on the base is the same candidate.
        git(self.work, "checkout", "-q", "--detach", tip)
        git(self.work, "commit", "-q", "--allow-empty", "-m", "nothing")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 1), out)
        # Another command, or a base that changed a file, is another candidate.
        rc, out = self.build(head, command + " && true")
        self.assertEqual((rc, self.ran(seen)), (0, 2), out)
        Path(self.work, "other.md").write_text("other\n")
        git(self.work, "add", "other.md")
        git(self.work, "commit", "-q", "-m", "other")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 3), out)

    def test_a_pass_beside_a_failure_under_another_spelling_is_built_again(self) -> None:
        """Before names were in lower case, ``merge owner/repo#7`` could pass and then ``merge
        Owner/Repo#7`` fail into a file of its own, where the file system tells the two apart."""
        head, _ = self.sides("keep", "seam() { :; }")
        seen = os.path.join(self.dir, "seen")
        command = f"echo ran >> {shlex.quote(seen)}"
        rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 1), out)
        builds = os.path.join(self.dir, "state", "merge-builds")
        lower, upper = (os.path.join(builds, name) for name in ("owner--repo.jsonl", "Owner--Repo.jsonl"))
        rows = [json.loads(line) for line in Path(lower).read_text().splitlines()]
        real: Any = os.listdir

        def listed(path: str) -> list[str]:
            return [*real(path), "Owner--Repo.jsonl"] if path == builds else real(path)

        if os.path.exists(upper):  # one file here: list the directory as the other kind would
            with mock.patch.object(os, "listdir", listed):
                rc, out = self.build(head, command)
        else:
            Path(upper).write_text(json.dumps({**rows[0], "outcome": "failed"}) + "\n")
            rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 2), out)
        self.assertNotIn("NOT rebuilt", out)

    def test_a_candidate_that_failed_is_built_again(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        seen, red = os.path.join(self.dir, "seen"), os.path.join(self.dir, "red")
        command = f"echo ran >> {shlex.quote(seen)}; test ! -e {shlex.quote(red)}"
        Path(red).touch()
        rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (1, 2), out)  # the merge's build, then the base alone
        os.unlink(red)
        rc, out = self.build(head, command)
        self.assertEqual((rc, self.ran(seen)), (0, 3), out)

    def test_a_pass_whose_retention_failed_is_built_again(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head, "true")
        self.assertEqual(rc, 0, out)
        for name, failing in (("retired", self.retirement_failing), ("legacy", self.legacy_removal_failing)):
            with self.subTest(name):
                seen = os.path.join(self.dir, name)
                command = f"echo ran >> {shlex.quote(seen)}"
                with failing():
                    rc, out = self.build(head, command)
                self.assertEqual((rc, self.ran(seen)), (3, 1), out)
                rc, out = self.build(head, command)
                self.assertEqual((rc, self.ran(seen)), (0, 2), out)
                rc, out = self.build(head, command)
                self.assertEqual((rc, self.ran(seen)), (0, 2), out)

    def test_the_base_alones_pass_is_not_the_merges(self) -> None:
        head, _ = self.sides("hook", "seam() { :; }")
        for _ in range(2):
            rc, out = self.build(head)
            self.assertEqual(rc, 1, out)
            self.assertIn("main alone PASSED", out)
            self.assertNotIn("NOT rebuilt", out)

    def test_the_slot_record_names_the_pr_a_dry_run_none(self) -> None:
        """What `prs` reads (supervision.merge_builds): only `_run`'s own shape names a PR."""
        wrapper = ["sh", "-c", "x", "merge-build", "cmd", "log", "status"]
        self.assertEqual(mergebuild.build_of([*wrapper, "owner/repo#7"]), "owner/repo#7")
        for command in (wrapper, [*wrapper, "not a pr"], [*wrapper, "owner/repo#0"], [*wrapper, "owner/repo#7", "x"],
                        ["sh", "-c", "x", "other", "cmd", "log", "status", "owner/repo#7"],
                        ["bash", "-c", "x", "merge-build", "cmd", "log", "status", "owner/repo#7"]):
            self.assertIsNone(mergebuild.build_of(command), command)

    def test_the_slot_knows_the_recheck_by_its_whole_command(self) -> None:
        """THE CHECK BEFORE THE HOLD (#875): what ``_run`` gives the slot for ``--recheck-only``, and nothing near it."""
        head, _ = self.sides("keep", "seam() { :; }")
        git(self.clone, "fetch", "-q", "origin", "refs/pull/7/head", "main")  # a dry run fetches nothing
        given: list[list[str]] = []
        real = mergebuild._supervised  # pyright: ignore[reportPrivateUsage]

        def supervised(argv: list[str], *args: Any, **options: Any) -> proc.Completed:
            if argv[:2] != ["bash", "slot"]:
                return real(argv, *args, **options)  # git's calls
            given.append(argv[argv.index("--") + 1:])
            return proc.Completed(1, "", "")

        config = BuildConfig("true", ("*.sh",))
        with (mock.patch.object(mergebuild, "_slot_runner", return_value="slot"),
              mock.patch.object(mergebuild, "_supervised", supervised),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            for recheck in (True, False):
                with self.assertRaises(cli.Exit):
                    mergebuild.dry_build("owner/repo", head, "main", self.tip, config, "test", self.clone, recheck_only=recheck)
            with self.assertRaises(cli.Exit):
                mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", head, "main", self.tip, config, "test", checkout=self.clone)
        self.assertEqual([mergebuild.recheck_run(command) for command in given], [True, False, False], given)
        check = given[0]
        for near in (check[:-1], [*check, "owner/repo#7"], ["bash", *check[1:]], [*check[:2], "x", *check[3:]], ["make"]):
            self.assertFalse(mergebuild.recheck_run(near), near)

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_an_interrupted_merge_stops_its_build(self) -> None:
        """A SIGTERM or Ctrl-C to merge mid-build ends the build's process group before the
        worktree goes, so no build outlives the merge (local review of #611)."""
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig):
                if sig == signal.SIGTERM:
                    head, _ = self.sides("keep", "seam() { :; }")
                else:
                    head = git(self.remote, "rev-parse", "refs/pull/7/head")
                refs = self.refs()
                command, marker = self.staying(f"started-{sig}")
                # SIGINT's Python handler is put back first: a parent that runs detached (bg-run.sh)
                # can hand its children SIGINT ignored, and Python then installs none.
                code = (
                    "import os, signal\n"
                    "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
                    "from ludics.prreview.mergebuild import _build, BuildConfig\n"
                    "from ludics import cli, proc\n"
                    f"os.chdir({self.clone!r})\n"
                    "try:\n"
                    f"    _build('owner/repo', '7', {head!r}, 'main', {self.tip!r}, BuildConfig({command!r}, ('*.sh',), 60), 'test')\n"
                    "except cli.Exit as exc:\n"
                    "    raise SystemExit(exc.rc)\n"
                )
                lib = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
                child = subprocess.Popen(
                    [sys.executable, "-B", "-c", code],
                    env={**os.environ, "PYTHONPATH": lib},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    for _ in range(200):
                        if os.path.exists(marker) and os.path.getsize(marker):
                            break
                        time.sleep(0.05)
                    self.assertTrue(os.path.exists(marker), "the build started")
                    child.send_signal(sig)
                    rc = child.wait(timeout=20)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
                self.assertNotEqual(rc, 0)
                self.assert_ended(marker, "the build was stopped with the merge")
                self.assert_untouched(refs)

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_an_interrupt_during_the_setup_stops_its_git_call(self) -> None:
        """A SIGTERM or SIGHUP to merge while the setup's fetch runs ends that git call and removes
        the scratch (INTERRUPTS, ludics-lite#635): each child runs in a session of its own, so the
        signal reaches it only through merge."""
        head, _ = self.sides("keep", "seam() { :; }")
        real_git = shutil.which("git")
        assert real_git is not None
        bin_dir = os.path.join(self.dir, "bin")
        os.makedirs(bin_dir)
        fake = os.path.join(bin_dir, "git")
        with open(fake, "w", encoding="utf-8") as f:
            f.write(
                "#!/bin/sh\n"
                f'case " $* " in *" fetch "*) echo $$ > "{self.dir}/fetch.pid"; exec sleep 30 ;; esac\n'
                f'exec "{real_git}" "$@"\n'
            )
        os.chmod(fake, 0o755)
        lib = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig):
                pidfile = os.path.join(self.dir, "fetch.pid")
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(pidfile)
                tmp = os.path.join(self.dir, f"tmp-{sig}")
                os.makedirs(tmp)
                code = (
                    "import os\n"
                    "from ludics.prreview.mergebuild import _build, BuildConfig\n"
                    "from ludics import cli, proc\n"
                    f"os.chdir({self.clone!r})\n"
                    "try:\n"
                    f"    _build('owner/repo', '7', {head!r}, 'main', {self.tip!r}, BuildConfig('sh ./api.sh', ('*.sh',), 60), 'test')\n"
                    "except cli.Exit as exc:\n"
                    "    raise SystemExit(exc.rc)\n"
                )
                child = subprocess.Popen(
                    [sys.executable, "-B", "-c", code],
                    env={**os.environ, "PYTHONPATH": lib, "TMPDIR": tmp, "PATH": bin_dir + os.pathsep + os.environ["PATH"]},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    text = ""
                    for _ in range(400):
                        with contextlib.suppress(FileNotFoundError), open(pidfile, encoding="utf-8") as f:
                            text = f.read().strip()
                        if text:
                            break
                        time.sleep(0.05)
                    fetch = int(text)
                    self.assertTrue(any(n.startswith("pr-review-build.") for n in os.listdir(tmp)), "the scratch was made")
                    child.send_signal(sig)
                    rc = child.wait(timeout=20)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
                self.assertEqual(rc, 128 + sig)
                gone = False
                for _ in range(100):
                    try:
                        os.kill(fetch, 0)
                    except ProcessLookupError:
                        gone = True
                        break
                    time.sleep(0.05)
                self.assertTrue(gone, "the setup's git call was stopped with the merge")
                self.assertEqual(os.listdir(tmp), [], "the scratch was removed")


class Scratch(Repo):
    """THE SCRATCH (#1751): a scratch on a full quota or volume refuses the merge, naming it and what
    fills it. The full volume is stood in for by the error its write raises."""

    def setUp(self) -> None:
        # Cleanup runs after Repo.tearDown, so save the environment before Repo changes it.
        self.enterContext(mock.patch.dict(os.environ))
        super().setUp()
        self.temp = os.path.join(self.dir, "temp")
        os.makedirs(os.path.join(self.temp, "run-against-base.1.X"))
        with open(os.path.join(self.temp, "run-against-base.1.X", "big"), "wb") as f:
            f.write(os.urandom(256 * 1024))
            f.flush()
            os.fsync(f.fileno())
        os.environ["TMPDIR"] = self.temp

    def assert_names_it(self, rc: int, out: str, code: str) -> None:
        self.assertEqual(rc, 3, out)
        self.assertIn("NOT merging owner/repo#7", out)
        self.assertIn(f"{self.temp} is full ({code}: ", out)
        self.assertRegex(out, r"largest directories and files there: \d+ KiB \S*/temp/run-against-base\.1\.X\.")
        self.assertNotIn("command started", out)
        self.assertEqual(os.listdir(self.temp), ["run-against-base.1.X"], "only the build's own scratch is removed")

    def test_a_scratch_that_cannot_be_written_is_refused_before_the_fetch(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        for number, code in ((errno.EDQUOT, "EDQUOT"), (errno.ENOSPC, "ENOSPC")):
            with self.subTest(code=code), \
                    mock.patch.object(scratchspace, "probe", return_value=OSError(number, os.strerror(number))), \
                    mock.patch.object(mergebuild, "_fetch_gated", side_effect=AssertionError("fetched")):
                rc, out = self.build(head)
                self.assert_names_it(rc, out, code)

    def test_a_scratch_that_cannot_be_made_is_refused(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        with mock.patch.object(tempfile, "mkdtemp", side_effect=OSError(errno.EDQUOT, os.strerror(errno.EDQUOT))):
            rc, out = self.build(head)
        self.assert_names_it(rc, out, "EDQUOT")

    def test_a_later_write_that_fails_names_it_from_its_own_error(self) -> None:
        # The first write reserves nothing. Every probe here finds room, so only the error of the
        # failing write itself can be what is named.
        head, _ = self.sides("keep", "seam() { :; }")
        full = OSError(errno.EDQUOT, os.strerror(errno.EDQUOT))
        mkdir = os.mkdir
        opener: Any = open

        def hooks_fail(path: str, mode: int = 0o777) -> None:
            if os.path.basename(path) == "no-hooks":
                raise full
            mkdir(path, mode)

        def alternates_fail(path: object, *args: Any, **kwargs: Any) -> Any:
            if str(path).endswith("/info/alternates"):
                raise full
            return opener(path, *args, **kwargs)

        with self.subTest(step="hooks"), mock.patch.object(os, "mkdir", hooks_fail):
            self.assert_names_it(*self.build(head), "EDQUOT")
        with self.subTest(step="alternates"), mock.patch("builtins.open", alternates_fail):
            self.assert_names_it(*self.build(head), "EDQUOT")

        def second_fails(path: object, *args: Any, **kwargs: Any) -> Any:
            if str(path).endswith("/info/alternates") and "a" in args:
                raise full
            return opener(path, *args, **kwargs)

        with self.subTest(step="the plan's"), mock.patch("builtins.open", second_fails):
            scratch = tempfile.mkdtemp(prefix="pr-review-build.", dir=self.temp)
            wrong = mergebuild._separate_checkout(  # pyright: ignore[reportPrivateUsage]
                [], os.path.join(scratch, "plan"), scratch, "/none", head, os.path.join(scratch, "tree"))
            self.assertIn(f"its checkout could not be made: {self.temp} is full (EDQUOT: ", wrong)

    def test_a_checkout_that_fails_on_a_full_quota_names_it(self) -> None:
        # The first write fits and the checkout's do not, the 2026-12-10 shape: git says only
        # "unable to write file". Both errors are stood in for here.
        head, _ = self.sides("keep", "seam() { :; }")
        real = mergebuild._git  # pyright: ignore[reportPrivateUsage]

        def failing(args: list[str], cwd: str, **kwargs: object) -> proc.Completed:
            if "checkout" in args:
                return proc.Completed(128, "", "error: unable to write file CHANGES.md\n")
            return real(args, cwd, **kwargs)  # pyright: ignore[reportArgumentType]

        probes = iter([None, OSError(errno.EDQUOT, os.strerror(errno.EDQUOT))])

        def second(_scratch: str) -> OSError | None:
            return next(probes)

        with mock.patch.object(mergebuild, "_git", failing):
            with self.subTest(second="full"), mock.patch.object(scratchspace, "probe", second):
                rc, out = self.build(head)
                self.assertIn("could not be checked out (error: unable to write file CHANGES.md) ", out)
                self.assert_names_it(rc, out, "EDQUOT")
            with self.subTest(second="writable"):
                rc, out = self.build(head)
                self.assertEqual(rc, 3, out)
                self.assertIn("could not be checked out (error: unable to write file CHANGES.md).", out)
                self.assertNotIn("is full", out)


class Interrupts(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_a_signal_during_a_held_step_waits_for_it_to_end(self) -> None:
        guard = mergebuild._Interrupts()  # pyright: ignore[reportPrivateUsage]
        before = signal.getsignal(signal.SIGTERM)
        with guard.installed():
            with guard.held():
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(0.1)  # the handler has run, and held it
            with self.assertRaises(cli.Exit) as caught:
                guard.check()
            self.assertEqual(caught.exception.rc, 128 + signal.SIGTERM)
            guard.check()  # acted on once
            with self.assertRaises(cli.Exit):
                os.kill(os.getpid(), signal.SIGHUP)
                time.sleep(1)
        self.assertEqual(signal.getsignal(signal.SIGTERM), before, "the handlers are put back")


class _Clock:
    def __init__(self, now: int) -> None:
        self.at = now

    def time(self) -> float:
        return float(self.at)

    def now(self) -> int:
        return self.at

    def sleep(self, seconds: float, /) -> None:
        self.at += int(seconds)


class WindowAndNote(unittest.TestCase):
    """THE WINDOW WAIT's bound (ludics-lite#764) and THE CONFIG NOTE's reading (#730)."""

    def test_the_window_bound_is_what_is_left_of_the_ceiling_never_under_the_slot_wait(self) -> None:
        bound = mergebuild.window_bound
        self.assertEqual(bound(None), mergebuild.SLOT_WAIT, "no --wait: as before")
        clock = _Clock(1000)
        self.assertEqual(bound(mergebuild.Ceiling(clock, 1000 + 7200)), 7200)
        clock.sleep(2000)  # the gate's wait used some of it
        self.assertEqual(bound(mergebuild.Ceiling(clock, 1000 + 7200)), 5200)
        self.assertEqual(bound(mergebuild.Ceiling(clock, 1000 + 7200 + 600)), 5800, "a recovery's extension counts")
        clock.sleep(5000)
        self.assertEqual(bound(mergebuild.Ceiling(clock, 1000 + 7200)), mergebuild.SLOT_WAIT, "the floor")
        clock.sleep(5000)
        self.assertEqual(bound(mergebuild.Ceiling(clock, 1000 + 7200)), mergebuild.SLOT_WAIT, "past the ceiling too")

    def test_merge_hands_the_gates_own_deadline_to_the_build(self) -> None:
        """``Merge.ceiling``: the gate's deadline as it left it (a recovery's extension included),
        under --wait only."""
        from ludics.prreview import merge
        from ludics.prreview.core import GhSession, load_config
        from ludics.prreview.gate import load_gate_config

        env = {k: v for k, v in os.environ.items() if not k.startswith("SHIP_PR_")}
        clock = _Clock(1000)
        for wait, expected in ((0, None), (7200, 9000)):
            opts = merge.Options(pr="7", wait_for=wait)
            m = merge.Merge(GhSession(load_config(env)), "o/r", "7", load_gate_config(env), clock, opts)
            m.gate.deadline = 9000
            ceiling = m.ceiling()
            self.assertEqual(None if ceiling is None else ceiling.deadline, expected)

    def test_the_slot_wait_follows_the_ceiling_unless_overridden(self) -> None:
        """THE SLOT WAIT (#1724): the window wait's bound by default, the override outright."""
        bound = mergebuild.slot_bound
        self.assertEqual(bound(None, None), (mergebuild.SLOT_WAIT, "the default, with no --wait"))
        clock = _Clock(1000)
        ceiling = mergebuild.Ceiling(clock, 1000 + 7200)
        self.assertEqual(bound(ceiling, None)[0], 7200, "what is left of --wait, not a fixed 1800")
        self.assertIn("what is left of --wait", bound(ceiling, None)[1])
        clock.sleep(2000)
        self.assertEqual(bound(ceiling, None)[0], 5200)
        self.assertEqual(bound(mergebuild.Ceiling(clock, clock.now() + 100), None)[0], mergebuild.SLOT_WAIT,
                         "a short remainder (merge --wait=600, 500 s spent) takes the floor, never a 100 s wait")
        clock.sleep(6000)
        self.assertEqual(bound(ceiling, None)[0], mergebuild.SLOT_WAIT, "an exhausted ceiling: the floor, never 0")
        flag = mergebuild.SlotOverride(600, "--slot-wait")
        self.assertEqual(bound(ceiling, flag), (600, "--slot-wait"), "shorter than the floor too")
        self.assertEqual(bound(None, mergebuild.SlotOverride(9000, "SHIP_PR_MERGE_SLOT_WAIT")),
                         (9000, "SHIP_PR_MERGE_SLOT_WAIT"))
        # A day at most, a huge --wait included: the slot's registry poll takes no longer timeout.
        self.assertEqual(bound(mergebuild.Ceiling(clock, clock.now() + 10**9), None)[0], 86400)

    def test_the_flag_wins_over_the_variable(self) -> None:
        over = mergebuild.slot_override
        self.assertIsNone(over(None, None))
        self.assertEqual(over(None, 900), mergebuild.SlotOverride(900, "SHIP_PR_MERGE_SLOT_WAIT"))
        self.assertEqual(over(300, 900), mergebuild.SlotOverride(300, "--slot-wait"))

    def test_merge_and_its_environment_take_the_override(self) -> None:
        from ludics.prreview import knobs, merge
        from ludics.prreview.core import GhSession, load_config
        from ludics.prreview.gate import load_gate_config

        env = {k: v for k, v in os.environ.items() if not k.startswith("SHIP_PR_")}
        config = load_gate_config(env)
        self.assertIsNone(config.merge_slot_wait, "unset: the default")
        self.assertIsNone(load_gate_config({**env, "SHIP_PR_MERGE_SLOT_WAIT": ""}).merge_slot_wait, "empty: the default")
        self.assertEqual(merge.parse(["o/r#7", "--slot-wait", "600"], config).slot_wait, 600)
        self.assertEqual(merge.parse(["--slot-wait=4000", "o/r#7"], config).slot_wait, 4000)
        self.assertIsNone(merge.parse(["o/r#7", "--wait"], config).slot_wait)
        self.assertEqual(merge.parse(["o/r#7", "--slot-wait", "86400"], config).slot_wait, 86400)
        self.assertEqual(merge.parse(["o/r#7", "--slot-wait", "0600"], config).slot_wait, 600)
        self.assertEqual(load_gate_config({**env, "SHIP_PR_MERGE_SLOT_WAIT": "0000000600"}).merge_slot_wait, 600,
                         "padded: as the shell reads it")
        for bad in ("0", "000", "", "10m", "-5", "86401", str(knobs.INTMAX + 1), "9" * 5000):
            with self.assertRaises(cli.Exit) as caught:
                merge.parse(["o/r#7", "--slot-wait", bad], config)
            self.assertEqual(caught.exception.rc, 2, bad)
            self.assertIn("--slot-wait", caught.exception.message)
            with self.assertRaises(cli.Exit) as caught:
                load_gate_config({**env, "SHIP_PR_MERGE_SLOT_WAIT": bad or "x"})
            self.assertIn("SHIP_PR_MERGE_SLOT_WAIT must be whole seconds, at least 1 and at most 86400",
                          caught.exception.message)
            self.assertEqual(caught.exception.rc, 2, bad)
        by_env = load_gate_config({**env, "SHIP_PR_MERGE_SLOT_WAIT": "5400"})
        for args, expected in ((["o/r#7"], mergebuild.SlotOverride(5400, "SHIP_PR_MERGE_SLOT_WAIT")),
                               (["o/r#7", "--slot-wait", "60"], mergebuild.SlotOverride(60, "--slot-wait"))):
            m = merge.Merge(GhSession(load_config(env)), "o/r", "7", by_env, _Clock(0), merge.parse(args, by_env))
            self.assertEqual(m.slot_wait(), expected)
        m = merge.Merge(GhSession(load_config(env)), "o/r", "7", config, _Clock(0), merge.parse(["o/r#7"], config))
        self.assertIsNone(m.slot_wait())

    def test_the_shell_refuses_a_bad_variable_before_anything_runs(self) -> None:
        script = Path(__file__).resolve().parents[3] / "ship-pr" / "scripts" / "pr-review.sh"
        state = os.path.realpath(tempfile.mkdtemp(prefix="ludics-mergebuild-test."))
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("SHIP_PR_")} | {"SHIP_PR_STATE_DIR": state}
        for bad in ("0", "000", "10m", "86401", "000086401", "99999999999999999999"):
            done = subprocess.run(["bash", str(script), "merge-build"], env={**env, "SHIP_PR_MERGE_SLOT_WAIT": bad},
                                  capture_output=True, text=True, timeout=60)
            self.assertNotEqual(done.returncode, 0, bad)
            self.assertIn(f"SHIP_PR_MERGE_SLOT_WAIT must be whole seconds, at least 1 and at most 86400, got '{bad}'",
                          done.stderr)
        for good in ("600", "0000000600", "86400"):
            done = subprocess.run(["bash", str(script), "merge-build"], env={**env, "SHIP_PR_MERGE_SLOT_WAIT": good},
                                  capture_output=True, text=True, timeout=60)
            self.assertNotIn("SHIP_PR_MERGE_SLOT_WAIT", done.stderr, f"{good}: a good value passes to the subcommand")
            self.assertIn("--base and --head are both required", done.stderr)

    def test_the_note_reads_the_pr_side_by_either_name(self) -> None:
        touched = mergebuild.config_touched
        cfg = mergebuild.CONFIG_FILE
        self.assertTrue(touched(drift.Drift(0, pr_paths=["a.ml", cfg], base_paths=[])))
        self.assertTrue(touched(drift.Drift(0, pr_paths=["ci/build.cfg"], base_paths=[], renamed={"ci/build.cfg": [cfg]})))
        self.assertFalse(touched(drift.Drift(0, pr_paths=["a.ml"], base_paths=[cfg])), "the base's change is not the PR's")
        self.assertFalse(touched(drift.Drift(0)), "an UNKNOWN side says nothing")


# A stand-in for `fleet-worker.sh execution slot`: it records its arguments, names a measurement the
# way the slot's window wait does, and holds until the test releases it (or refuses, with REFUSE).
_FAKE_SLOT = """#!/bin/bash
printf '%s\n' "$@" >"$FAKE_DIR/argv"
printf '%s\n' "EXECUTION SLOT box: measurement window wave-x-m1 holds box (coordinator c; w for #1; reserved t)" >&2
printf '%s\n' "EXECUTION SLOT box: waiting up to 9s (--wait-window) for it to conclude, then for a slot" >&2
if [ -n "${REFUSE:-}" ]; then
  printf '%s\n' "EXECUTION SLOT REFUSED box: measurement wave-x-m1 still holds box after 9s (--wait-window)"
  exit 1
fi
for _ in $(seq 1 200); do [ -e "$FAKE_DIR/release" ] && break; sleep 0.05; done
while [ "$1" != -- ]; do shift; done
shift
exec "$@"
"""


class OwnMeasurement(Repo):
    """THE WINDOW WAIT's own-measurement refusal (#875): the slot gets ``--own-checkout <the clone>``,
    and its exit 5 (nothing run) ends the merge with exit 4, "conclude your EXECUTION_RESULT first"."""

    def runner(self, refusal: int) -> str:
        """A fake fleet-worker.sh slot: records its words, then refuses with ``refusal`` (nothing run)."""
        d = shlex.quote(self.dir)
        path = Path(self.dir) / "fake-own.sh"
        path.write_text(
            f'printf "%s\\n" "$@" > {d}/argv\n'
            'echo "EXECUTION SLOT REFUSED box: OWN MEASUREMENT m-1 is owed by w1 of wv (fixture)"\n'
            f"exit {refusal}\n"
        )
        return str(path)

    def test_the_slot_refusing_the_clones_own_measurement_ends_merge_conclude_first(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        with mock.patch.object(mergebuild, "_slot_runner", return_value=self.runner(mergebuild.OWN_STATUS)):
            rc, out = self.build(head, "true")
        self.assertEqual(rc, 4, out)  # the slot's own line is forwarded to the caller's stderr, uncaptured here
        self.assertIn("NOT merging owner/repo#7: the measurement holding this box is your own", out)
        self.assertIn("conclude your", out)
        argv = Path(self.dir, "argv").read_text().split("\n")
        self.assertEqual(argv[argv.index("--own-checkout") + 1], self.clone)
        self.assertLess(argv.index("--own-checkout"), argv.index("--"))

    def test_any_other_refusal_is_the_no_verdict_it_was(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        with mock.patch.object(mergebuild, "_slot_runner", return_value=self.runner(1)):
            rc, out = self.build(head, "true")
        self.assertEqual(rc, 3, out)
        self.assertIn("could not run (the wrapper exited 1 before the command did", out)
        self.assertIn("--slot-wait <seconds>", out, "a slot refusal names the override (#1724)")
        self.assertNotIn("is your own", out)
        self.assertNotIn("conclude your", out)

    def test_a_turns_refused_slot_says_what_to_run_again_and_its_waits_ignore_the_ceiling(self) -> None:
        """MERGE TURNS (#1921): one line to act on, for a first build and a refresh alike."""
        head, _ = self.sides("keep", "seam() { :; }")
        config = BuildConfig("true", ("*.sh",))
        again = "pr-review.sh merge -C /c owner/repo#7 --wait"

        def refused(turn: str, rc: int = 1, override: int | None = None, *, refresh: bool = False) -> cli.Exit:
            with (
                mock.patch.object(mergebuild, "_slot_runner", return_value=self.runner(rc)),
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(cli.Exit) as caught,
            ):
                mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", head, "main", self.tip, config, "test", checkout=self.clone, turn=turn, refresh=refresh,
                    ceiling=mergebuild.Ceiling(_Clock(1000), 1000 + 7200),
                    slot_wait=None if override is None else mergebuild.SlotOverride(override, "--slot-wait"),
                )
            return caught.exception

        def given() -> tuple[str, str]:
            argv = Path(self.dir, "argv").read_text().split("\n")
            return argv[argv.index("--wait") + 1], next(w for w in argv if w.startswith("--wait-window="))

        for rc, override, refresh, waits, source in (
            (1, None, False, "1800", "the default under a merge turn"), (4, None, True, "1800", "the default under a merge turn"),
            (1, 5, False, "5", "--slot-wait"), (1, 3600, False, "3600", "--slot-wait"),
        ):
            with self.subTest(rc=rc, override=override, refresh=refresh):
                exc = refused(again, rc, override, refresh=refresh)
                self.assertEqual(given(), (waits, "--wait-window=1800"))
                self.assertEqual(exc.rc, 3)
                self.assertNotIn("\n", exc.message)
                self.assertIn(f"did not start the build of its merge commit (exit {rc};", exc.message)
                self.assertIn(f"Run the same merge again: {again} -- the merge lease is free", exc.message)
                self.assertIn(f"{waits}s for a free slot ({source}) and 1800s for a measurement", exc.message)
                self.assertIn("--slot-wait <seconds> lengthens the wait for a free slot", exc.message)
        self.assertEqual(refused(again, mergebuild.OWN_STATUS).rc, 4, "the worker's own measurement is no turn's refusal")
        self.assertNotIn("merge lease", refused("").message)
        self.assertEqual(given(), ("7200", "--wait-window=7200"), "no turn: what is left of --wait, as before")


class RealSlot(Repo):
    """The real ``execution slot`` on a fixture box, testbox, that is its own anchor (no cases)."""

    def fleet_env(self) -> dict[str, str]:
        return {"FLEET_LOCAL_BOX": "testbox", "FLEET_ANCHOR": "testbox", "FLEET_BOXES": "testbox",
                "FLEET_ANCHOR_STATE": os.path.join(self.dir, "anchor"), "FLEET_STATE": os.path.join(self.dir, "state"),
                "FLEET_BOX_CORRECTNESS_SLOTS": "testbox=3", "FLEET_BOX_GPU_TOKENS": "",
                "FLEET_BOX_CPU_ON_TOKENS": "", "FLEET_SLOT_STATE": os.path.join(self.dir, "slots"),
                "FLEET_SYSTEMD_INHIBIT": "fleet-test-no-systemd-inhibit", "FLEET_CAFFEINATE": "fleet-test-no-caffeinate"}

    def await_release(self) -> None:
        """The real slot leaves a detached child behind that tells the registry its waiter is done
        (slot.release_waiter), and that call makes the registry's directories: after tearDown it
        would make this fixture's again. Removing the waiter's file is the last thing it writes."""
        deadline = time.monotonic() + 30
        while left := list(Path(self.dir, "anchor", "waiters").glob("*.json")):
            if time.monotonic() > deadline:
                self.fail(f"the slot's waiter is still registered: {left}")
            time.sleep(0.02)


class ShortLane(RealSlot):
    """THE SHORT LANE (#1749, fleetworker/slot.py's): a build whose ``timeout`` fits the short class
    declares ``--short``, its deadline its own ``timeout``; a longer one runs as an ordinary batch."""

    def run_build(self, head: str, timeout: int, runner: str, env: dict[str, str],
                  slot_wait: str = "None") -> tuple[int, str]:
        code = (
            "import sys\n"
            "from ludics.prreview import mergebuild\n"
            "from ludics import cli\n"
            f"mergebuild._slot_runner = lambda: {runner!r}\n"
            "try:\n"
            f"    mergebuild._build('owner/repo', '7', {head!r}, 'main', {self.tip!r},"
            # The timeout in the command: a second build of one candidate would take the first's pass (#1723).
            f" mergebuild.BuildConfig('sh ./api.sh # {timeout}', ('*.sh',), {timeout}), 'test', slot_wait={slot_wait})\n"
            "except cli.Exit as exc:\n"
            "    sys.stdout.write(exc.message + '\\n')\n"
            "    raise SystemExit(exc.rc)\n"
        )
        lib = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        # A slot or hold this test runs under, and the registry a far side pinned, are not the fixture's.
        base = {k: v for k, v in os.environ.items()
                if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD", "FLEET_REGISTRY_PIN")}
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.clone, capture_output=True, text=True,
                              env={**base, "PYTHONPATH": lib, **env}, timeout=120)
        self.await_release()
        return done.returncode, done.stdout + done.stderr

    def test_the_declaration_follows_the_timeout(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        fake = os.path.join(self.dir, "fake-slot.sh")
        with open(fake, "w", encoding="utf-8") as f:
            f.write(_FAKE_SLOT)
        open(os.path.join(self.dir, "release"), "w").close()
        for timeout, short in ((1200, True), (SHORT_BOUND, True), (SHORT_BOUND + 1, False)):
            with self.subTest(timeout=timeout):
                rc, out = self.run_build(head, timeout, fake, {"FAKE_DIR": self.dir})
                self.assertEqual(rc, 0, out)
                argv = Path(self.dir, "argv").read_text().split("\n")
                head_words = argv[: argv.index("--")]
                self.assertEqual("--short" in head_words, short, head_words)
                self.assertEqual(head_words[head_words.index("--deadline") + 1], str(timeout), "its own bound, unchanged")
                said = (f"the short class, so the box's short-batch lane may take it (timeout {timeout}s within"
                        f" {SHORT_BOUND}s)" if short else
                        f"an ordinary batch, not the short class (timeout {timeout}s exceeds its {SHORT_BOUND}s)")
                self.assertIn(said, out)

    def test_on_a_box_whose_ordinary_slots_long_legs_hold_the_build_takes_the_lane(self) -> None:
        """The saturation control (#1724), through the real slot: slots 1 and 3 of 3 held by legs."""
        head, _ = self.sides("keep", "seam() { :; }")
        slots = os.path.join(self.dir, "slots")
        os.makedirs(os.path.join(slots, "testbox"))
        for index in (1, 3):
            descriptor = os.open(os.path.join(slots, "testbox", f"slot.{index}"), os.O_CREAT | os.O_RDWR, 0o644)
            self.addCleanup(os.close, descriptor)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = self.fleet_env()
        runner = str(fleetpath.fleet_worker_path())
        rc, out = self.run_build(head, 1200, runner, env, "mergebuild.SlotOverride(2, '--slot-wait')")
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "anchor", "waiters")), "where await_release looks")
        self.assertIn("slot 2 of 3, the short-batch lane, held for:", out)
        self.assertIn("PASSED", out)
        # The negative control: the same build, ordinary (its timeout past the bound), is refused.
        rc, out = self.run_build(head, SHORT_BOUND + 1, runner, env, "mergebuild.SlotOverride(2, '--slot-wait')")
        self.assertEqual(rc, 3, out)
        self.assertIn("all 2 run-time correctness slots an ordinary batch may take (1, 3 of 3) busy after 2s", out)


class RecheckBeforeOwnHold(RealSlot):
    """THE CHECK BEFORE THE HOLD (#875, fleetworker/slot.py's), end to end: the real verb, slot and registry, and a
    measurement window assigned to the worker whose standing reservation is the clone."""

    def fleet(self, *args: str) -> tuple[int, str]:
        return self.ran(str(fleetpath.fleet_worker_path()), *args)

    def ran(self, *argv: str) -> tuple[int, str]:
        inherited = {k: v for k, v in os.environ.items() if not k.startswith(("FLEET_", "SHIP_PR_"))}
        env = {**inherited, **self.fleet_env(), "FLEET_COORDINATOR": "fixture", "HOME": self.dir,
               "ISSUE_WAVE_STATE": os.path.join(self.dir, "waves"),
               "WAKE_LAB_LOCK_DIR": os.path.join(self.dir, "lab"), "WAKE_LAB_HOSTS": os.path.join(self.dir, "no-lab"),
               "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state"), "REPO": ""}
        done = subprocess.run(argv, cwd=self.clone, env=env, capture_output=True, text=True, timeout=120, check=False)
        self.await_release()
        return done.returncode, done.stdout + done.stderr

    def request(self, identity: str, kind: str, **fields: object) -> str:
        path = Path(self.dir, f"{identity}.json")
        path.write_text(json.dumps({
            "request_id": identity, "wave": "w", "worker": "t1", "transport": "subagent", "issue": "o/r#1", "purpose": "fixture",
            "agent_host": "testbox", "execution_host": "testbox", "repository": "o/r", "requested_revision": "origin/main",
            "kind": kind, **fields}))
        return str(path)

    def test_a_worker_checks_a_rebased_head_until_its_own_hold_opens(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        git(self.clone, "fetch", "-q", "origin", "refs/pull/7/head", "main:refs/remotes/origin/main")
        for args in (("claim", "--repos", "o/r"),
                     ("execution", "run", self.request("iterate", "correctness", standing=True, checkout=self.clone)),
                     ("execution", "window", "--no-gap", "--deadline", "600", "testbox", self.request("measure", "measurement"))):
            rc, out = self.fleet(*args)
            self.assertEqual(rc, 0, out)
        full, checked, batch = (Path(self.dir, name) for name in ("full", "checked", "batch"))
        config = Path(self.dir, "merge-build.cfg")
        config.write_text(f"requires-grammar 4\ncommand touch {shlex.quote(str(full))}\ninput *.sh\ntrigger always\n"
                          f"recheck touch {shlex.quote(str(checked))}\n")
        verb = str(fleetpath.fleet_worker_path().parents[2] / "ship-pr" / "scripts" / "pr-review.sh")
        pair = ("--base", "origin/main", "--head", head, "--config", str(config))

        def refused(rc: int, out: str, expected: int, ran: Path) -> None:
            self.assertEqual(rc, expected, out)
            self.assertIn("EXECUTION SLOT REFUSED testbox: OWN MEASUREMENT measure is owed by t1 of w", out)
            self.assertFalse(ran.exists(), "nothing ran")

        rc, out = self.ran(verb, "merge-build", "--recheck-only", *pair)
        self.assertEqual(rc, 0, out)
        self.assertTrue(checked.exists(), "the recheck ran")
        self.assertIn("your own measurement's hold has not opened, so this merged-tree check may run before it", out)
        # Every other batch of that worker is refused as before: the full merge build, and an ordinary one.
        refused(*self.ran(verb, "merge-build", *pair), 4, full)
        refused(*self.fleet("execution", "slot", "--own-checkout", self.clone, "--", "touch", str(batch)), 5, batch)
        # The hold opens (and its command ends, the measurement not concluded): so is the check.
        rc, out = self.fleet("execution", "hold", "--request", "measure", "--deadline", "60", "--", "true")
        self.assertEqual(rc, 0, out)
        checked.unlink()
        refused(*self.ran(verb, "merge-build", "--recheck-only", *pair), 4, checked)


class Forwarded(Repo):
    """The slot's lines reach the caller while it waits, not after (#764)."""

    def run_build(
        self, head: str, ceiling: str, refuse: bool = False, slot_wait: str = "None",
    ) -> tuple[subprocess.Popen[bytes], str, str]:
        fake = os.path.join(self.dir, "fake-slot.sh")
        with open(fake, "w", encoding="utf-8") as f:
            f.write(_FAKE_SLOT)
        err = os.path.join(self.dir, "stderr")
        out = os.path.join(self.dir, "stdout")
        code = (
            "import sys\n"
            "from ludics.prreview import mergebuild\n"
            "from ludics import cli, proc\n"
            f"mergebuild._slot_runner = lambda: {fake!r}\n"
            "class C:\n"
            "    def now(self): return 1000\n"
            "    def sleep(self, s): pass\n"
            f"ceiling = {ceiling}\n"
            "try:\n"
            f"    mergebuild._build('owner/repo', '7', {head!r}, 'main', {self.tip!r}, mergebuild.BuildConfig('sh ./api.sh', ('*.sh',), 60), 'test', ceiling=ceiling, slot_wait={slot_wait})\n"
            "except cli.Exit as exc:\n"
            "    sys.stdout.write(exc.message + '\\n')\n"
            "    raise SystemExit(exc.rc)\n"
        )
        lib = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        env = {**os.environ, "PYTHONPATH": lib, "FAKE_DIR": self.dir}
        if refuse:
            env["REFUSE"] = "1"
        with open(out, "wb") as o, open(err, "wb") as e:
            child = subprocess.Popen([sys.executable, "-B", "-c", code], cwd=self.clone, env=env, stdout=o, stderr=e)
        return child, out, err

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_the_hold_is_named_before_the_build_runs(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        child, out, err = self.run_build(head, "mergebuild.Ceiling(C(), 1000 + 5000)")
        try:
            named = False
            for _ in range(200):
                if "measurement window wave-x-m1 holds box" in self.read(err):
                    named = True
                    break
                time.sleep(0.05)
            self.assertTrue(named, "the hold is named while the slot still waits")
            self.assertIsNone(child.poll(), "and the build has not run yet")
            self.assertIn("awaiting execution slot", self.read(err))
            self.assertNotIn("merge build: build.status command started", self.read(err))
            open(os.path.join(self.dir, "release"), "w").close()
            rc = child.wait(timeout=60)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        self.assertEqual(rc, 0, self.read(out) + self.read(err))
        self.assertIn("PASSED", self.read(out))
        self.assertIn("waited for up to 5000s", self.read(out))
        self.assertEqual(self.read(err).count("merge build: build.status command started"), 1)
        argv = self.read(os.path.join(self.dir, "argv")).split("\n")
        self.assertIn("--wait-window=5000", argv, "the rest of the ceiling")
        self.assertIn("--wait", argv)
        self.assertEqual(argv[argv.index("--wait") + 1], "5000", "the free-slot wait is the rest of the ceiling too (#1724)")
        self.assertIn("a free slot waited for up to 5000s, what is left of --wait", self.read(out))

    def test_command_start_is_said_after_slot_admission(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        open(os.path.join(self.dir, "release"), "w").close()
        child, out, err = self.run_build(head, "None")
        self.assertEqual(child.wait(timeout=60), 0, self.read(out) + self.read(err))
        progress = self.read(err)
        self.assertLess(progress.index("awaiting execution slot"),
                        progress.index("merge build: build.status command started"))

    def test_no_wait_keeps_the_slot_wait_and_a_refusal_is_said_once(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        child, out, err = self.run_build(head, "None", refuse=True)
        rc = child.wait(timeout=60)
        self.assertEqual(rc, 3, self.read(out) + self.read(err))
        argv = self.read(os.path.join(self.dir, "argv")).split("\n")
        self.assertIn("--wait-window=1800", argv, "no --wait: as before")
        both = self.read(out) + self.read(err)
        self.assertNotIn("command started", self.read(err))
        self.assertEqual(both.count("still holds box after 9s"), 1, both)
        self.assertIn("could not run", self.read(out))
        self.assertEqual(argv[argv.index("--wait") + 1], "1800", "no --wait: the default free-slot wait")
        # THE SLOT WAIT (#1724): the refusal names the wait it had and the override.
        self.assertIn("it waited 1800s (the default, with no --wait)", self.read(out))
        self.assertIn("--slot-wait <seconds>", self.read(out))
        self.assertIn("SHIP_PR_MERGE_SLOT_WAIT=<seconds>", self.read(out))

    def test_the_override_sets_the_free_slot_wait_alone_and_the_refusal_names_it(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        child, out, err = self.run_build(
            head, "mergebuild.Ceiling(C(), 1000 + 5000)", refuse=True,
            slot_wait="mergebuild.SlotOverride(240, '--slot-wait')",
        )
        rc = child.wait(timeout=60)
        self.assertEqual(rc, 3, self.read(out) + self.read(err))
        argv = self.read(os.path.join(self.dir, "argv")).split("\n")
        self.assertEqual(argv[argv.index("--wait") + 1], "240", "the override, under the floor and the ceiling")
        self.assertIn("--wait-window=5000", argv, "the window wait keeps its own bound")
        self.assertIn("a free slot waited for up to 240s, --slot-wait", self.read(out))
        self.assertIn("it waited 240s (--slot-wait)", self.read(out))



# THE BASE ALONE (#860): the base's first line marks a red (`red=1`) that the command reports
# after api.sh runs, failing with status 1 whatever api.sh did; `pwd` first, so the two builds
# compare as the same only when they ran at the same absolute path.
RED = "hook() { :; }; red=1"
RED_CHECK = 'pwd; sh ./api.sh; rc=$?; if grep -q red=1 api.sh; then echo "red: the scan fails"; exit 1; fi; exit $rc'
WHY = "base red, not this PR: the scan, red at the base's tip; owned by owner/repo#1"


class BaseAlone(Repo):
    """A failed merge build is compared with the same command on the base alone (THE BASE ALONE)."""

    def test_a_failure_the_base_shares_is_refused_naming_the_override(self) -> None:
        head, _ = self.sides("keep", RED)
        rc, out = self.build(head, RED_CHECK)
        self.assertEqual(rc, 1, out)
        self.assertIn("merge build owner/repo#7: FAILED (exit 1)", out)
        self.assertIn("does the base share the failure? building main at", out)
        self.assertIn("main alone FAILED the same way (exit 1, every line of the merge's output in its own)", out)
        self.assertIn("the failure is the base's, not the merge's", out)
        self.assertIn("--override", out)

    def test_a_slot_refusing_the_base_alone_build_names_the_override(self) -> None:
        """The merge's build is admitted and fails; the base-alone build's slot then refuses for want
        of a free slot (another batch took the freed one): exit 1 as before, naming the override."""
        head, _ = self.sides("keep", RED)
        d = shlex.quote(self.dir)
        fake = Path(self.dir) / "fake-busy.sh"
        fake.write_text(
            f'n=$(cat {d}/count 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > {d}/count\n'
            'if [ "$n" -ge 2 ]; then\n'
            '  echo "EXECUTION SLOT REFUSED box: all 5 run-time correctness slots busy after 1800s"\n'
            "  exit 1\n"
            "fi\n"
            'while [ "$1" != -- ]; do shift; done\n'
            "shift\n"
            'exec "$@"\n'
        )
        with mock.patch.object(mergebuild, "_slot_runner", return_value=str(fake)):
            rc, out = self.build(head, RED_CHECK)
        self.assertEqual(rc, 1, out)
        self.assertEqual(Path(self.dir, "count").read_text().strip(), "2", "the merge's build ran, the base's was refused")
        self.assertIn("merge build owner/repo#7: FAILED (exit 1)", out)
        self.assertIn("alone gave no verdict to compare", out)
        self.assertIn("it waited 1800s (the default, with no --wait)", out)
        self.assertIn("--slot-wait <seconds>", out)
        self.assertIn("SHIP_PR_MERGE_SLOT_WAIT=<seconds>", out)

    def test_under_override_a_shared_failure_is_gone_over(self) -> None:
        head, tip = self.sides("keep", RED)
        rc, out, shared = self.build_over(head, RED_CHECK, WHY)
        self.assertEqual(rc, 0, out)
        self.assertEqual(shared, f"a merge-build failure main at {tip[:8]} alone shares ({RED_CHECK}: exit 1)")
        self.assertIn("FAILED the same way", out)

    def test_an_extra_failure_is_refused_under_override(self) -> None:
        head, _ = self.sides("seam", RED)
        rc, out, shared = self.build_over(head, RED_CHECK, WHY)
        self.assertEqual(rc, 1, out)
        self.assertIsNone(shared)
        self.assertIn("not the same way: 1 line(s) of the merge's output are not in main's", out)
        # bash says `./api.sh: line 9: seam: command not found`, dash `./api.sh: 9: seam: not found`.
        self.assertRegex(out, r"\n  \+ \./api\.sh: (line )?9: seam: ", "the merge's own failure is shown")
        self.assertIn("its failure is not only main's", out)
        self.assertIn("--override goes over only a failure the base alone shares", out)

    def test_failing_checks_are_bound_to_their_harness_invocations(self) -> None:
        head, _ = self.sides("keep", RED)
        first_header = "HARNESS first.sh (shell; bash 3.2 /bin/bash)"
        for second_path in ("second.sh", "first.sh"):
            with self.subTest(second_path=second_path):
                second_header = f"HARNESS {second_path} --only 'alpha|beta' (shell; bash 5.2 /opt/bin/bash)"
                command = (
                    "if git diff --quiet HEAD^1 HEAD; then first=alpha; second=beta;"
                    " else first=beta; second=alpha; fi;"
                    f" printf '%s\n' '{first_header}' \"FAIL  $first\" 'HARNESS first.sh exit: 1'"
                    f" \"{second_header}\" \"FAIL  $second\" 'HARNESS {second_path} exit: 1'; exit 1"
                )
                rc, out, shared = self.build_over(head, command, WHY)
                self.assertEqual(rc, 1, out)
                self.assertIsNone(shared)
                self.assertIn(f"  + FAIL  beta [{first_header}]\n", out)
                self.assertIn(f"  + FAIL  alpha [{second_header}]\n", out)

    @staticmethod
    def unittest_log(merge_fails: str) -> str:
        """run-python-tests.py --all's failing log, in its timing forms (#1436). The base alone
        (`git diff --quiet HEAD^1 HEAD` holds only there) takes other wall-clock figures and fails
        test_shared; the merge fails ``merge_fails``."""
        return (
            "if git diff --quiet HEAD^1 HEAD; then t=0.412 e=31.7 name=test_shared;"
            f" else t=12.905 e=148.2 name={merge_fails}; fi;"
            " printf '%s\n' 'Python shard 0/2: 1 modules' \"$name (ludics.tests.test_x.T.$name) ... FAIL\""
            " \"--- ${t}s: ludics.tests.test_x\" '' \"FAIL: $name (ludics.tests.test_x.T.$name)\""
            " 'AssertionError: 1 != 2' \"Ran 3 tests in ${t}s\" 'FAILED (failures=1)'"
            " 'run-python-tests.py: shard 0/2 failed (exit 1)'"
            " \"run-python-tests.py: 1 of 2 shards failed (${e}s): 0/2 (exit 1)\"; exit 1"
        )

    def test_a_shared_unittest_failure_with_other_timings_is_gone_over(self) -> None:
        head, tip = self.sides("keep", RED)
        command = self.unittest_log("test_shared")
        rc, out, shared = self.build_over(head, command, WHY)
        self.assertEqual(rc, 0, out)
        self.assertEqual(shared, f"a merge-build failure main at {tip[:8]} alone shares ({command}: exit 1)")
        self.assertIn(
            "main alone FAILED the same way (exit 1, every line of the merge's output in its own,"
            " wall-clock timings masked (Timings))", out, "the verdict says what matched",
        )
        rc, out, shared = self.build_over(head, "printf '%s\n' 'FAIL  shared check'; " + command, WHY)
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "main alone FAILED the same way (exit 1, every failing check and remaining comparison line of the"
            " merge's output in its own, wall-clock timings masked (Timings))", out, "and so in harness mode",
        )

    def test_another_unittest_failure_is_refused_whatever_its_timings(self) -> None:
        head, _ = self.sides("keep", RED)
        rc, out, shared = self.build_over(head, self.unittest_log("test_other"), WHY)
        self.assertEqual(rc, 1, out)
        self.assertIsNone(shared)
        self.assertIn("not the same way: 2 line(s) of the merge's output are not in main's", out)
        self.assertIn("  + test_other (ludics.tests.test_x.T.test_other) ... FAIL\n", out)
        self.assertIn("  + FAIL: test_other (ludics.tests.test_x.T.test_other)\n", out)
        self.assertNotIn("<secs>", out, "no timing line is named as the difference")

    # Python runner reports (#1536): run-python-tests.py's failing-test summary is the identity.
    RUNNER = str(Path(__file__).resolve().parents[3] / "scripts" / "run-python-tests.py")
    tokens = 0

    def token(self) -> str:
        BaseAlone.tokens += 1
        return f"{BaseAlone.tokens:016x}"

    def runner_run(self, report: list[str], failing: list[str], token: str | None = None) -> list[str]:
        """One delimited unittest run: ``report`` stands for unittest's output."""
        mark = f"run-python-tests.py: unittest run {token or self.token()} "
        return [
            f"{mark}begins", *report, "", *(f"{mark}failing test: {line}" for line in failing),
            f"{mark}ends: {len(failing)} failing",
        ]

    def shard(
        self, index: int, modules: int, report: list[str], failing: list[str], *,
        before: list[str] | None = None, after: list[str] | None = None, failed: bool | None = None,
    ) -> list[str]:
        """Shard ``index`` of 2 as run-python-tests.py --all prints it: its header and failure line
        name its child's run by token; ``before``/``after``, the child's startup/shutdown output."""
        token = self.token()
        return [
            f"Python shard {index}/2: {modules} modules, run {token}", *(before or []),
            *self.runner_run(report, failing, token), *(after or []),
            *([f"run-python-tests.py: shard {index}/2 failed (exit 1), run {token}"] if (bool(failing) if failed is None else failed) else []),
        ]

    def runner_logs(self, merge: list[str], base: list[str] | None = None) -> str:
        """A command printing ``base`` on the base alone (`git diff --quiet HEAD^1 HEAD` holds only
        there) and ``merge`` on the merge, exiting 1 on both."""
        paths: list[str] = []
        for name, lines in (("base", base if base is not None else self.base_log()), ("merge", merge)):
            path = os.path.join(self.dir, f"{name}.log")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
            paths.append(shlex.quote(path))
        return f"if git diff --quiet HEAD^1 HEAD; then cat {paths[0]}; else cat {paths[1]}; fi; exit 1"

    SHARED = "FAIL AssertionError ludics.tests.test_x.T.test_shared"
    SECOND = "FAIL AssertionError ludics.tests.test_y.Y.test_two"  # a second shard the base fails too

    def zero_report(self, *, added: bool, nested: list[str] | None = None) -> list[str]:
        """Shard 0's unittest output, failing test_shared; ``added``: the PR's test, its new module and
        a docstring line, shifted traceback lines, another message, another tally."""
        new = [
            "test_new (ludics.tests.test_new.N.test_new)", "A docstring the PR wrote. ... ok", *(nested or []),
            "--- 0.020s: ludics.tests.test_new",
        ] if added else []
        line = 19 if added else 12
        return [
            *new, "test_shared (ludics.tests.test_x.T.test_shared) ... FAIL",
            f"--- {'1.250' if added else '0.412'}s: ludics.tests.test_x", "", "=" * 70,
            "FAIL: test_shared (ludics.tests.test_x.T.test_shared)", "-" * 70,
            "Traceback (most recent call last):",
            f'  File "/scratch/lib/ludics/tests/test_x.py", line {line}, in test_shared',
            f"AssertionError: {'/tmp/tmpq81 != 2' if added else '/tmp/tmpz0c != 2'}", "", "-" * 70,
            f"Ran {3 if added else 2} tests in {'1.270' if added else '0.412'}s", "", "FAILED (failures=1)",
        ]

    def shard_zero(
        self, *, added: bool, failing: list[str] | None = None, nested: list[str] | None = None,
        before: list[str] | None = None, after: list[str] | None = None,
    ) -> list[str]:
        return self.shard(0, 2 if added else 1, self.zero_report(added=added, nested=nested),
                          [self.SHARED] if failing is None else failing, before=before, after=after)

    def shard_one(self) -> list[str]:
        report = ["test_two (ludics.tests.test_y.Y.test_two) ... FAIL", "Ran 1 test in 0.100s", "", "FAILED (failures=1)"]
        return self.shard(1, 3, report, [self.SECOND])

    SUMMARY = "run-python-tests.py: 2 of 2 shards failed ({}s): 0/2 (exit 1), 1/2 (exit 1)"

    def base_log(self) -> list[str]:
        return [*self.shard_zero(added=False), *self.shard_one(), self.SUMMARY.format("31.7")]

    def refused(self, merge: list[str], *named: str, base: list[str] | None = None) -> str:
        """The merge printing ``merge`` (the base, ``base`` or ``base_log``) is refused under the
        override, naming each of ``named`` as a line of the merge's the base lacks."""
        head = self.__dict__.get("head") or self.sides("keep", RED)[0]
        self.head = head
        rc, out, shared = self.build_over(head, self.runner_logs(merge, base), WHY)
        self.assertEqual(rc, 1, out)
        self.assertIsNone(shared)
        self.assertNotIn("FAILED the same way", out)
        for line in named:
            self.assertIn(f"\n  + {line}\n", out)
        return out

    def gone_over(self, merge: list[str], base: list[str] | None = None) -> str:
        head = self.__dict__.get("head") or self.sides("keep", RED)[0]
        self.head = head
        command = self.runner_logs(merge, base)
        rc, out, shared = self.build_over(head, command, WHY)
        self.assertEqual(rc, 0, out)
        self.assertEqual(shared, f"a merge-build failure main at {self.tip[:8]} alone shares ({command}: exit 1)")
        return out

    def test_a_pr_that_adds_a_test_goes_over_the_same_failing_test(self) -> None:
        """A nested run of another token (a test that runs the runner) and a quoted marker inside a
        run are its content: neither closes it, and neither is read. The child's startup output
        between its header and its run moves nothing: the header names its run by token."""
        nested = [*self.runner_run(["OK"], []), "quoted: run-python-tests.py: unittest run 00ff00ff00ff00ff ends: 0 failing",
                  "run-python-tests.py: unittest run 00ff00ff00ff00ff begins"]
        for case, merge, base in (
            ("plain", self.shard_zero(added=True), None),
            ("nested", self.shard_zero(added=True, nested=nested), None),
            ("banner", self.shard_zero(added=True, before=["sitecustomize banner"]),
             [*self.shard_zero(added=False, before=["sitecustomize banner"]), *self.shard_one(), self.SUMMARY.format("31.7")]),
        ):
            with self.subTest(case=case):
                out = self.gone_over([*merge, *self.shard_one(), self.SUMMARY.format("148.2")], base)
                self.assertIn(
                    "main alone FAILED the same way (exit 1, every line of the merge's output in its own, 2 unittest"
                    " run(s) read as their failing tests (Python runner reports), wall-clock timings masked (Timings),"
                    " shard module counts masked (Python runner reports))", out, "the verdict says what it read",
                )

    def test_a_pr_that_fixes_one_of_two_shared_failures_goes_over_the_other(self) -> None:
        """Per shard, each failing test of the merge's needs a witness in the base's: a base shard
        may fail more."""
        both = [self.SHARED, "FAIL AssertionError ludics.tests.test_x.T.test_also"]
        base = [*self.shard_zero(added=False, failing=both), *self.shard_one(), self.SUMMARY.format("31.7")]
        self.gone_over([*self.shard_zero(added=True), *self.shard_one(), self.SUMMARY.format("148.2")], base)

    def test_another_failing_test_is_refused_beside_an_added_one(self) -> None:
        """The negative control: the same tally of failures, another test or another class."""
        for failing in ("FAIL AssertionError ludics.tests.test_x.T.test_other", "ERROR KeyError ludics.tests.test_x.T.test_shared"):
            with self.subTest(failing=failing):
                out = self.refused(
                    [*self.shard_zero(added=True, failing=[failing]), *self.shard_one(), self.SUMMARY.format("148.2")],
                    failing, f"run-python-tests.py: shard 0/2 failed (exit 1): {failing}",
                )
                self.assertIn("not the same way: 2 line(s) of the merge's output are not in main's", out)

    def test_a_shared_failure_in_another_shard_is_no_witness(self) -> None:
        """The base fails test_shared in shard 1; the merge fails it in shard 0."""
        report = ["Ran 1 test in 0.100s", "", "FAILED (failures=1)"]
        base = [*self.shard(0, 1, ["OK"], [], failed=False), *self.shard(1, 3, report, [self.SHARED]),
                "run-python-tests.py: 1 of 2 shards failed (31.7s): 1/2 (exit 1)"]
        merge = [*self.shard(0, 1, report, [self.SHARED]), *self.shard(1, 3, ["OK"], [], failed=False),
                 "run-python-tests.py: 1 of 2 shards failed (31.7s): 0/2 (exit 1)"]
        self.refused(merge, f"run-python-tests.py: shard 0/2 failed (exit 1): {self.SHARED}", base=base)

    def test_a_shard_that_dies_after_the_shared_red_is_refused(self) -> None:
        """The watchdog exits 1 with no end line, so the overall status is the same: the dead
        run does not close, its lines compare literally, and so does its shard's failure line."""
        token = self.token()
        dead = self.runner_run(["test_two (ludics.tests.test_y.Y.test_two) ... ok", "Fatal Python error: Aborted"], [], token)[:3]
        self.refused(
            [*self.shard_zero(added=True), f"Python shard 1/2: 3 modules, run {token}", *dead,
             f"run-python-tests.py: shard 1/2 failed (exit 1), run {token}", self.SUMMARY.format("148.2")],
            "run-python-tests.py: unittest run <token> begins",
        )

    def test_a_shard_that_dies_before_another_run_is_refused(self) -> None:
        """The dead run is not closed by the next shard's end line, another token's."""
        token = self.token()
        dead = self.runner_run(["test_shared (ludics.tests.test_x.T.test_shared) ... FAIL", "Fatal Python error: Aborted"], [], token)[:3]
        self.refused(
            [f"Python shard 0/2: 2 modules, run {token}", *dead, f"run-python-tests.py: shard 0/2 failed (exit 1), run {token}",
             *self.shard_one(), self.SUMMARY.format("148.2")],
            "run-python-tests.py: unittest run <token> begins",
        )

    def test_a_shard_failing_without_its_failing_test_is_refused(self) -> None:
        """Every other line is the base's (shard 1 fails test_two on both sides, the shutdown output
        is the same): shard 0's child exited 1 before its run began, or after a run that reported no
        failing test, wherever its failure line stands."""
        base = [*self.shard_zero(added=False, after=["cleanup"]), *self.shard_one(), self.SUMMARY.format("31.7")]
        token = self.token()
        for merge, named in (
            ([f"Python shard 0/2: 1 modules, run {token}", f"run-python-tests.py: shard 0/2 failed (exit 1), run {token}"],
             "run-python-tests.py: shard 0/2 failed (exit 1), run <token>"),
            (self.shard(0, 1, ["Ran 2 tests in 0.412s", "", "OK"], [], after=["cleanup"], failed=True),
             "run-python-tests.py: shard 0/2 failed (exit 1): no failing test"),
        ):
            with self.subTest(named=named):
                self.refused([*merge, *self.shard_one(), self.SUMMARY.format("148.2")], named, base=base)

    def test_a_run_whose_count_is_not_its_summary_is_not_read_as_one(self) -> None:
        merge = self.shard_zero(added=True)
        ends = next(at for at, line in enumerate(merge) if line.endswith(" ends: 1 failing"))
        merge[ends] = merge[ends].replace(" ends: 1 failing", " ends: 2 failing")
        self.refused([*merge, *self.shard_one(), self.SUMMARY.format("148.2")],
                     "run-python-tests.py: unittest run <token> begins", "run-python-tests.py: unittest run <token> ends: 2 failing")

    def test_a_run_no_all_shard_reported_is_refused(self) -> None:
        """A run with no --all exit record is not read, and the merge's log holding one is refused:
        run-python-tests.py --shard exits during discovery after its begin line, or shards chained
        with && pass and one exits 1 at shutdown; every line of either is in the base's log."""
        report = ["Ran 2 tests in 0.412s", "", "FAILED (failures=1)"]
        base = ["", "Python shard 0/6: 1 modules", *self.runner_run(report, [self.SHARED])]
        discovery = ["", "Python shard 0/6: 1 modules", "", self.runner_run([], [])[0]]
        passing = ["Ran 1 test in 0.100s", "", "OK"]
        chained = ["", "Python shard 0/2: 1 modules", *self.runner_run(passing, [])]
        for case, merge, base_log in (
            ("discovery", discovery, base),
            ("chained", chained, [*chained[:2], *self.runner_run(passing, []), "", "Python shard 1/2: 1 modules",
                                  *self.runner_run(report, [self.SHARED])]),
        ):
            with self.subTest(case=case):
                out = self.refused(merge, "run-python-tests.py: unittest run <token> begins", base=base_log)
                self.assertIn(f"not comparable: the merge's log holds {1 if case == 'discovery' else 2} unittest run"
                              f" marker(s) outside a closed run of run-python-tests.py --all (Python runner reports), so a run's outcome was not read", out)
                self.assertIn("no run-python-tests.py --all shard reported whole", out)

    def test_a_shard_header_outside_a_run_compares_literally(self) -> None:
        """No runner run, no mask: a header without its run's token compares as before #1536."""
        self.refused(["Python shard 0/1: 3 modules"], "Python shard 0/1: 3 modules", base=["Python shard 0/1: 2 modules"])

    def fixture_modules(self, side: str, files: dict[str, str]) -> str:
        root = os.path.join(self.dir, "fixtures", side)
        os.makedirs(os.path.join(root, "fx"))
        for name, text in {"__init__.py": "", **files}.items():
            with open(os.path.join(root, "fx", name), "w", encoding="utf-8") as handle:
                handle.write(text)
        return root

    def test_every_record_the_real_runner_writes_is_read_by_one_form(self) -> None:
        """#1647: the runner cannot share the reader's forms (it runs without the package), so the
        lines it really writes go through the reader's own regexes. Each has exactly one form, and
        each form is reached. The shards: failures of every kind, a pass, a child killed before it
        reports, and one that exits nonzero after a clean report. The lines the reader leaves
        literal on purpose are asserted as such: a passing --all's summary and the header of a shard
        run alone. (So is a child that could not start, which test-python-shards.py provokes.)"""
        passing = "import unittest\nclass T(unittest.TestCase):\n    def test_b(self):\n        pass\n"
        self.fixture_modules("passing/lib", {"test_b.py": passing})
        self.fixture_modules("failing/lib", {
            "test_a.py": (
                "import unittest\nclass Err(Exception):\n    pass\nclass T(unittest.TestCase):\n"
                "    def test_err(self):\n        raise Err\n"
                "    def test_sub(self):\n        with self.subTest(case='b\\n\\\\ \\u2028c'):\n            self.fail()\n"
                "    @unittest.expectedFailure\n    def test_unexpected(self):\n        pass\n"
            ),
            "test_b.py": passing,
            "test_c.py": "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n",
            "test_d.py": (
                "import atexit, os, unittest\natexit.register(os._exit, 5)\n"
                "class T(unittest.TestCase):\n    def test_d(self):\n        pass\n"
            ),
        })
        timings = set(mergebuild._TIMINGS)  # pyright: ignore[reportPrivateUsage]
        # Found by what they match, so that a form added to the reader is owed a record here.
        patterns = [cast(re.Pattern[str], value) for value in vars(mergebuild).values() if isinstance(value, re.Pattern)]
        forms = timings | {form for form in patterns if re.search("run-python-tests|Python shard", form.pattern)}
        reached: set[re.Pattern[str]] = set()

        def run(side: str, cuts: str, *argv: str) -> tuple[int, mergebuild._Runs, list[str]]:  # pyright: ignore[reportPrivateUsage]
            """The runner's exit status, its log as read, and its lines that no form reads."""
            scripts = os.path.join(self.dir, "fixtures", side, "scripts")
            os.makedirs(scripts, exist_ok=True)
            done = subprocess.run(
                [sys.executable, "-B", shutil.copy(self.RUNNER, scripts), *argv], stdout=subprocess.PIPE,
                # The killed child's own directory stays behind: in this fixture's, which goes.
                stderr=subprocess.STDOUT, check=False, env={**os.environ, "PYTHON_TEST_CUTS": cuts, "TMPDIR": self.dir},
            )
            lines = done.stdout.decode().splitlines()
            unread: list[str] = []
            for line in lines:
                if line.startswith(("run-python-tests.py: ", "Python shard ", "All ", "--- ", "Ran ")):
                    reads = [form for form in forms if form.fullmatch(line)]
                    self.assertLessEqual(len(reads), 1, line)
                    if timings.intersection(reads):  # its module name is checked past the regex
                        self.assertEqual(mergebuild._literal(line)[0], "timing", line)  # pyright: ignore[reportPrivateUsage]
                    reached.update(reads)
                    if not reads:
                        unread.append(line)
            return done.returncode, mergebuild._runner_scopes(lines), unread  # pyright: ignore[reportPrivateUsage]

        rc, runs, unread = run("failing", "fx.test_b|fx.test_c|fx.test_d", "--all")
        self.assertEqual((rc, unread), (1, []))
        self.assertEqual(forms - reached, set(), "a form no line of the runner's reached")
        failing = [
            "ERROR fx.test_a.Err fx.test_a.T.test_err",
            r"FAIL AssertionError fx.test_a.T.test_sub (case='b\\n\\\\ \\u2028c')",
            "UNEXPECTED-SUCCESS - fx.test_a.T.test_unexpected",
        ]
        self.assertEqual((runs.closed, runs.failing), (3, Counter((mergebuild.UNITTEST, test) for test in failing)))
        self.assertEqual(len(runs.stray), 1, "the killed child's begin line")
        keys = [(scope, line) for scope, line in runs.literal().elements() if line]
        self.assertEqual(
            Counter(scope for scope, _ in keys),
            # shard: shard 0's failing tests, shard 2's header and exit, shard 3's exit
            {"count": 3, "shard": len(failing) + 2 + 1, "run": 1, "timing": 1}, keys,
        )
        for named in (*failing, "no failing test"):
            self.assertEqual(sum(scope == "shard" and line.endswith(f": {named}") for scope, line in keys), 1, (named, keys))

        rc, runs, unread = run("passing", "", "--all")
        self.assertEqual((rc, runs.closed, runs.stray, len(unread)), (0, 1, [], 1))
        self.assertRegex(unread[0], r"\AAll 1 Python shards passed \(1 modules, [0-9]+\.[0-9]s\)\Z")

        # A shard run alone names no run in its header: no exit record follows it.
        rc, runs, unread = run("passing", "", "--shard", "0/01")
        self.assertEqual((rc, runs.closed, len(runs.stray)), (0, 0, 2))
        self.assertEqual(unread, ["Python shard 0/1: 1 modules"])

    def real_runner(self, merge: dict[str, str]) -> str:
        """The checkout's own run-python-tests.py --all over a fixture lib/: test_shared fails on
        both sides with a message naming the process, so no two runs print it alike."""
        base = self.fixture_modules("base", {"test_a.py": (
            "import os, unittest\nclass T(unittest.TestCase):\n"
            "    def test_shared(self):\n        self.assertEqual(os.getpid(), 0)\n"
            "    def test_kept(self):\n        pass\n"
        )})
        mine = self.fixture_modules("merge", merge)
        site = os.path.join(self.dir, "fixtures", "site")
        os.makedirs(site, exist_ok=True)
        with open(os.path.join(site, "sitecustomize.py"), "w", encoding="utf-8") as handle:
            # Every interpreter, parent and child, writes with no final newline as it starts and exits.
            handle.write(
                "import atexit, sys\nsys.stdout.write('banner')\nsys.stdout.flush()\n"
                "atexit.register(lambda: (sys.stdout.write('cleanup'), sys.stdout.flush()))\n"
            )
        return (
            f"mkdir -p rt/scripts && cp {shlex.quote(self.RUNNER)} rt/scripts/ && if git diff --quiet HEAD^1 HEAD;"
            f" then cp -R {shlex.quote(base)} rt/lib; else cp -R {shlex.quote(mine)} rt/lib; fi &&"
            f" PYTHON_TEST_CUTS= PYTHONPATH={shlex.quote(site)} exec {shlex.quote(sys.executable)} rt/scripts/run-python-tests.py --all"
        )

    def test_the_real_runner_adding_a_test_and_a_module_goes_over_the_shared_test(self) -> None:
        """The merge adds a docstring test, a module whose teardown prints with no newline, and a
        test that runs the runner itself (a nested run on the same stderr); on both sides every
        interpreter writes with no newline as it starts and exits (``real_runner``'s site), next to
        the parent's records and the child's begin line."""
        head, _ = self.sides("keep", RED)
        command = self.real_runner({
            "test_a.py": (
                "import os, unittest\nclass T(unittest.TestCase):\n"
                "    def test_added(self):\n        '''A docstring the PR wrote.'''\n"
                "    def test_shared(self):\n        self.assertEqual(os.getpid(), 0)\n"
                "    def test_kept(self):\n        pass\n"
            ),
            "test_b.py": (
                "import os, subprocess, sys, unittest\n"
                "RUNNER = os.path.join(os.path.dirname(__file__), '..', '..', 'scripts', 'run-python-tests.py')\n"
                "class B(unittest.TestCase):\n    def test_nested(self):\n"
                "        subprocess.run([sys.executable, RUNNER, '--modules', 'fx.test_c'], check=True)\n"
            ),
            "test_c.py": (
                "import sys, unittest\ndef tearDownModule():\n    sys.stdout.write('cleanup')\n"
                "class C(unittest.TestCase):\n    def test_c(self):\n        pass\n"
            ),
        })
        rc, out, shared = self.build_over(head, command, WHY)
        self.assertEqual(rc, 0, out)
        self.assertIsNotNone(shared)
        self.assertIn("1 unittest run(s) read as their failing tests (Python runner reports)", out)
        self.assertIn("shard module counts masked", out)

    def test_the_real_runner_failing_another_way_is_refused(self) -> None:
        head, _ = self.sides("keep", RED)
        fails, crashes = "self.assertEqual(os.getpid(), 0)", "{}['k']"
        for failing, shared_body, kept_body in (
            ("FAIL AssertionError fx.test_a.T.test_kept", fails, fails),
            ("ERROR KeyError fx.test_a.T.test_shared", crashes, "pass"),
        ):
            with self.subTest(failing=failing):
                shutil.rmtree(os.path.join(self.dir, "fixtures"), ignore_errors=True)
                command = self.real_runner({"test_a.py": (
                    "import os, unittest\nclass T(unittest.TestCase):\n"
                    f"    def test_shared(self):\n        {shared_body}\n"
                    f"    def test_kept(self):\n        {kept_body}\n"
                )})
                rc, out, shared = self.build_over(head, command, WHY)
                self.assertEqual(rc, 1, out)
                self.assertIsNone(shared)
                self.assertIn(f"\n  + {failing}\n", out)

    def test_another_status_is_refused_under_override(self) -> None:
        """No line differs (the PR's `false` prints nothing), only the status: not the same way."""
        head, _ = self.sides("false", RED)
        command = "sh ./api.sh; rc=$?; grep -q red=1 api.sh && exit $((rc + 5)); exit $rc"
        rc, out, shared = self.build_over(head, command, WHY)
        self.assertEqual(rc, 1, out)
        self.assertIsNone(shared)
        self.assertIn("main alone exits 5, the merge 6", out)

    def test_a_silent_build_is_refused_under_override(self) -> None:
        """#1382: the same nonzero status with no nonblank line on a side is no evidence of a shared
        failure. `git diff --quiet HEAD^1 HEAD` holds only in the base alone (its tree is the tip's)."""
        head, _ = self.sides("keep", RED)
        cases = (
            ("exit 1", "the merge's build and main's build alone"),
            ("printf ' \\n\\n\\t\\n'; exit 1", "the merge's build and main's build alone"),
            ("git diff --quiet HEAD^1 HEAD && echo 'red: the scan fails'; exit 1", "the merge's build"),
            ("git diff --quiet HEAD^1 HEAD || echo 'red: the scan fails'; exit 1", "main's build alone"),
        )
        for command, silent in cases:
            with self.subTest(command=command):
                rc, out, shared = self.build_over(head, command, WHY)
                self.assertEqual(rc, 1, out)
                self.assertIsNone(shared)
                self.assertIn(f"not comparable: {silent} printed no nonblank line, so no failure evidence was compared", out)
                self.assertIn(f"and {silent} printed no nonblank line, so whether main shares the failure", out)
                self.assertIn("--override goes over only a failure both builds show", out)
                self.assertNotIn("FAILED the same way", out)

    def test_a_silent_build_without_override_does_not_name_the_flag(self) -> None:
        head, _ = self.sides("keep", RED)
        rc, out = self.build(head, "exit 1")
        self.assertEqual(rc, 1, out)
        self.assertIn("printed no nonblank line, so whether main shares the failure", out)
        self.assertNotIn("--override", out)

    def test_the_base_alone_has_the_merges_parents_and_environment(self) -> None:
        """THE COMMAND'S CONTRACT holds for the base's build too: the same two parents and
        variables, the base tip's tree. Its log records them, and only the shared red fails."""
        head, tip = self.sides("keep", RED)
        command = (
            f'test "$SHIP_PR_MERGE_BASE_SHA" = {tip} && test "$SHIP_PR_MERGE_HEAD_SHA" = {head}'
            ' && test "$(git rev-parse HEAD^1)" = "$SHIP_PR_MERGE_BASE_SHA"'
            ' && test "$(git rev-parse HEAD^2)" = "$SHIP_PR_MERGE_HEAD_SHA" || exit 9;'
            ' if git diff --quiet HEAD^1 HEAD; then echo base; else echo merge; fi; ' + RED_CHECK
        )
        rc, out = self.build(head, command)
        self.assertEqual(rc, 1, out)
        # The merge's log says `merge`, the base's `base`: one line the base's lacks.
        self.assertIn("  + merge", out)

    def test_a_base_alone_with_no_verdict_under_override_is_no_verdict(self) -> None:
        """The base's build past the timeout: what decides the merge was not read (exit 4); without
        the override the merge's own failure refuses it (exit 1)."""
        head, _ = self.sides("keep", RED)
        command = 'if git diff --quiet HEAD^1 HEAD; then sleep 30; fi; ' + RED_CHECK
        os.chdir(self.clone)
        for override, want in ((WHY, 4), ("", 1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                with self.assertRaises(cli.Exit) as caught:
                    mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                        "owner/repo", "7", head, "main", self.tip, BuildConfig(command, ("*.sh",), 3), "test",
                        override=override,
                    )
            self.assertEqual(caught.exception.rc, want, out.getvalue() + caught.exception.message)
            self.assertIn("main alone", caught.exception.message)


RAN = "echo the build ran; exit 1"  # a build that runs is refused, so a merge that proceeds built nothing


class Plan(Repo):
    """THE PLAN (#1218): the configured plan runs before the slot probe; its ``unadmitted`` verdict
    refuses with nothing built and no slot taken, every other answer goes on to the build."""

    BUILD = "echo the build ran >&2; test ! -e planned && sh ./api.sh"

    def planned(self, gated: str, plan: str, command: str = BUILD, plan_timeout: int = 60) -> tuple[int, str]:
        refs = self.refs()
        os.chdir(self.clone)
        out = io.StringIO()
        rc = 0
        config = BuildConfig(command, ("*.sh",), 60, plan=plan, plan_timeout=plan_timeout)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", gated, "main", self.tip, config, "test",
                )
            except cli.Exit as exc:
                rc = exc.rc
                out.write(exc.message + "\n")
        self.assert_untouched(refs)
        return rc, out.getvalue()

    def test_an_unadmitted_owed_run_is_refused_before_any_slot(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        plan = 'echo "owed: the whole suite"; echo "ship-pr-merge-plan: unadmitted runtest train"'
        with mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("a slot was probed")):
            rc, out = self.planned(head, plan)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"REFUSING to merge owner/repo#7: the plan of {head[:8]} merged with {self.tip[:8]} owes runtest train", out)
        self.assertIn("(ship-pr-merge-plan: unadmitted runtest train)", out, "the plan's verdict is in the refusal")
        self.assertIn("Nothing was built and no slot was taken", out)
        self.assertIn("  | owed: the whole suite", out, "the plan's output is shown")
        self.assertNotIn("the build ran", out)
        candidate = Path(self.dir) / "state/merge-builds/logs/owner--repo/7" / head / self.tip
        log, = (candidate / "plan").glob("*/plan.log")
        self.assertIn("ship-pr-merge-plan: unadmitted", log.read_text())
        self.assertEqual(log.with_suffix(".status").read_text().strip(), "0")
        self.assertFalse((candidate / "build").exists(), "no build ran")
        self.assertEqual(buildhistory.read("owner/repo", self.BUILD), [], "no build went into the history")

    def test_a_record_that_admits_it_goes_on_to_the_build(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.planned(head, "touch planned; echo 'ship-pr-merge-plan: admitted runtest'")
        self.assertEqual(rc, 0, out)
        self.assertIn("the plan owes runtest, and a record admits it", out)
        self.assertIn("PASSED", out, "the build ran on the merged tree as checked out, the plan's file gone")
        # The build still owns admission: an admitted plan does not pass a failing build.
        rc, out = self.planned(head, "echo 'ship-pr-merge-plan: admitted runtest'", command="false")
        self.assertEqual(rc, 1, out)
        self.assertIn("FAILED", out)

    def test_nothing_owed_goes_on_to_the_build(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.planned(head, "echo 'ship-pr-merge-plan: nothing-owed'")
        self.assertEqual(rc, 0, out)
        self.assertIn("the plan owes nothing", out)
        self.assertIn("PASSED", out)

    def test_plan_only_stops_before_the_slot_probe(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        git(self.clone, "fetch", "-q", "--no-tags", "--refmap=", "origin", "refs/pull/7/head", "refs/heads/main")
        refs = self.refs()
        retained = Path(self.dir) / "state/merge-builds/logs/owner--repo/plan-only" / head / tip / "plan"
        for word in ("admitted runtest", "nothing-owed"):
            with self.subTest(word=word):
                verdict = f"ship-pr-merge-plan: {word}"
                config = BuildConfig(self.BUILD, ("*.sh",), 60, plan=f"printf '%s\\n' {shlex.quote(verdict)}")
                out = io.StringIO()
                with (
                    mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("a slot was probed")),
                    mock.patch.object(mergebuild, "_git", wraps=mergebuild._git) as git_calls,  # pyright: ignore[reportPrivateUsage]
                    contextlib.redirect_stdout(out),
                ):
                    mergebuild.dry_build("owner/repo", head, "main", tip, config, "test", self.clone, plan_only=True)
                self.assertIn(verdict, out.getvalue())
                self.assertEqual([Path(call.args[1]).name for call in git_calls.call_args_list if "checkout" in call.args[0]], ["plan"])
                log, = retained.glob("*/plan.log")
                self.assertEqual(log.read_text().strip(), verdict)
                self.assert_untouched(refs)

    def test_the_plan_runs_under_the_commands_contract(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        plan = ('test "$(git rev-parse HEAD^1)" = "$SHIP_PR_MERGE_BASE_SHA" && test "$(git rev-parse HEAD^2)" = "$SHIP_PR_MERGE_HEAD_SHA"'
                ' && test -f api.sh && echo "ship-pr-merge-plan: unadmitted x"')
        rc, out = self.planned(head, plan)
        self.assertEqual(rc, 1, out)
        self.assertIn("owes x, and no", out)

    def test_no_verdict_is_neither_a_refusal_nor_an_admission(self) -> None:
        """The closed list: each goes on to the build, which decides -- a passing one merges, a
        failing one refuses as without a plan."""
        head, _ = self.sides("keep", "seam() { :; }")
        for plan, said in (
            ("./tools/no-such-plan.sh", "it exited 127"),
            ("echo 'ship-pr-merge-plan: unadmitted x'; exit 3", "it exited 3"),
            ("echo planned nothing", "it printed no `ship-pr-merge-plan:` line"),
            ("echo 'ship-pr-merge-plan: nothing-owed'; echo 'ship-pr-merge-plan: unadmitted x'",
             "it printed 2 `ship-pr-merge-plan:` lines"),
            ("echo 'ship-pr-merge-plan: refused x'", "none of the verdict shapes"),
            ("echo 'ship-pr-merge-plan: nothing-owed x'", "none of the verdict shapes"),
            ("echo 'ship-pr-merge-plan:  unadmitted x'", "none of the verdict shapes"),
            ("echo ' ship-pr-merge-plan: unadmitted x'; echo 'ship-pr-merge-plan:unadmitted'", "none of the verdict shapes"),
            ("printf 'ship-pr-merge-plan: unadmitted \\001\\n'", "none of the verdict shapes"),
            ("sleep 30", "it did not finish within 1s (the plan-timeout)"),
        ):
            with self.subTest(plan=plan):
                rc, out = self.planned(head, plan, plan_timeout=1 if plan == "sleep 30" else 60)
                self.assertEqual(rc, 0, out)
                self.assertIn(f"the plan gave NO VERDICT after", out)
                self.assertIn(said, out)
                self.assertIn("PASSED", out)
        rc, out = self.planned(head, "exit 9", command="false")
        self.assertEqual(rc, 1, out)
        self.assertIn("it exited 9", out)
        self.assertIn("FAILED", out)

    def test_the_plans_checkout_is_its_own(self) -> None:
        """What the plan writes -- a file, a git write -- never reaches the build's tree."""
        head, _ = self.sides("keep", "seam() { :; }")
        plan = "touch planned && git tag planned && echo 'ship-pr-merge-plan: nothing-owed'"
        rc, out = self.planned(head, plan, command=f"{self.BUILD} && ! git rev-parse -q --verify planned")
        self.assertEqual(rc, 0, out)
        self.assertIn("PASSED", out)
        self.assertNotIn("NO VERDICT", out)

    def test_a_status_written_as_the_bound_struck_is_no_verdict(self) -> None:
        """A raced status cannot supply a verdict or the reason there was none."""
        head, _ = self.sides("keep", "seam() { :; }")
        communicate = subprocess.Popen[bytes].communicate

        def struck(child: subprocess.Popen[bytes], input: bytes | None = None,
                   timeout: float | None = None) -> tuple[bytes, bytes]:
            out, err = communicate(child, input, timeout)
            argv = child.args
            # Let the wrapper write its real status, then report the deadline to the supervisor.
            if timeout == 60 and isinstance(argv, list) and argv[3:4] == ["merge-plan"]:
                raise subprocess.TimeoutExpired(argv, timeout)
            return out, err

        retained = Path(self.dir) / "state/merge-builds/logs/owner--repo/7" / head / self.tip / "plan"
        for status in (0, 9):
            with self.subTest(status=status):
                with mock.patch.object(subprocess.Popen, "communicate", new=struck):
                    rc, out = self.planned(head, f"echo 'ship-pr-merge-plan: unadmitted x'; exit {status}")
                kept, = retained.glob("*/plan.status")
                self.assertEqual(kept.read_text().strip(), str(status))
                self.assertEqual(rc, 0, out)
                self.assertIn("the plan gave NO VERDICT", out)
                self.assertIn("it did not finish within 60s (the plan-timeout)", out)
                self.assertIn("PASSED", out)

    def test_a_plan_that_exits_124_within_its_bound_reports_its_status(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.planned(head, "echo 'ship-pr-merge-plan: unadmitted x'; exit 124")
        self.assertEqual(rc, 0, out)
        self.assertIn("the plan gave NO VERDICT", out)
        self.assertIn("it exited 124", out)
        self.assertNotIn("the plan-timeout", out)
        self.assertIn("PASSED", out)

    def test_a_passed_candidate_stands_only_behind_a_plan_verdict(self) -> None:
        """#1723: a plan with no verdict leaves admission to the build, which has to run."""
        head, _ = self.sides("keep", "seam() { :; }")
        seen, owed = os.path.join(self.dir, "seen"), os.path.join(self.dir, "owed")
        command = f"echo ran >> {shlex.quote(seen)}"
        plan = f"cat {shlex.quote(owed)}"
        for verdict, rc_wanted, runs in (("nothing-owed", 0, 1), ("nothing-owed", 0, 1), ("unreadable", 0, 2),
                                         ("unadmitted train", 1, 2)):
            with self.subTest(verdict=verdict, runs=runs):
                Path(owed).write_text(f"ship-pr-merge-plan: {verdict}\n")
                rc, out = self.planned(head, plan, command)
                self.assertEqual(rc, rc_wanted, out)
                self.assertEqual(Path(seen).read_text().count("ran"), runs, out)

    def test_a_verdict_line_past_the_read_bound_is_never_read_whole(self) -> None:
        log = os.path.join(self.dir, "plan.log")
        long = "ship-pr-merge-plan: unadmitted " + "x" * mergebuild.SHOWN_BYTES
        with open(log, "w", encoding="utf-8") as f:
            f.write(long + "\nafter\n")
        verdict = mergebuild.plan_verdict(log)
        self.assertIsInstance(verdict, str)
        self.assertIn("none of the verdict shapes", str(verdict))
        with open(log, "w", encoding="utf-8") as f:
            f.write("x" * (3 * mergebuild.SHOWN_BYTES) + "\nship-pr-merge-plan: unadmitted y\r\n")
        self.assertEqual(mergebuild.plan_verdict(log), mergebuild.PlanVerdict("unadmitted", "y", "ship-pr-merge-plan: unadmitted y"),
                         "a long line before it is drained, and a CRLF ending read as a line end")
        with open(log, "w", encoding="utf-8") as f:
            f.write("ship-pr-merge-plan: admitted")
        self.assertEqual(mergebuild.plan_verdict(log), mergebuild.PlanVerdict("admitted", "", "ship-pr-merge-plan: admitted"),
                         "a last line with no newline is whole")

    def test_no_plan_runs_none_and_says_nothing_of_one(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        rc, out = self.build(head)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("plan", out)


class Refresh(Repo):
    """``refresh_build`` falls back from ``recheck`` to full ``command`` where only the full
    command is fail-closed (#1314): after a plan with no verdict, and after an ``--override`` over
    a shared failure on the same head."""

    def advance_base(self, name: str) -> str:
        git(self.work, "checkout", "-q", "--detach", self.tip)
        with open(os.path.join(self.work, name), "w", encoding="utf-8") as handle:
            handle.write(name + "\n")
        git(self.work, "add", name)
        git(self.work, "commit", "-q", "-m", f"advance {name}")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        return self.tip

    def refresh(
        self, verdict: mergebuild.BuildVerdict, new_base: str, *,
        prior_override_base: str | None = None, require_disjoint: bool = False,
    ) -> tuple[int, str, mergebuild.BuildVerdict | None]:
        refs = self.refs()
        os.chdir(self.clone)
        out = io.StringIO()
        rc = 0
        refreshed: mergebuild.BuildVerdict | None = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                refreshed = mergebuild.refresh_build(
                    "owner/repo", "7", verdict, new_base,
                    checkout=None, ceiling=None, prior_override_base=prior_override_base,
                    require_disjoint=require_disjoint,
                )
            except cli.Exit as exc:
                rc = exc.rc
                out.write(exc.message + "\n")
        self.assert_untouched(refs)
        return rc, out.getvalue(), refreshed

    def test_guard_only_binds_the_tip_without_a_slot_and_refresh_can_add_the_build(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        config = BuildConfig("test ! -e guard-mark", ("*.sh",), guard="touch guard-mark", guard_inputs=("*.sh",),
                             recheck="exit 71")
        # Initially only the guard sees inputs on both sides (a different shell file on main).
        base = git(self.work, "rev-parse", "HEAD~1")
        git(self.work, "switch", "-q", "--detach", base)
        Path(self.work, "other.sh").write_text("true\n")
        git(self.work, "add", "other.sh")
        git(self.work, "commit", "-qm", "other")
        first = git(self.work, "rev-parse", "HEAD")
        git(self.clone, "fetch", "-q", self.work, first)
        sides = drift.Drift(0, "main", head, first, [], {}, ["api.sh"], ["other.sh"])
        with mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("guard took a slot")):
            verdict = mergebuild.merge_build(GhSession(load_config({})), "owner/repo", "7", head, sides, config, checkout=self.clone)
        assert verdict is not None
        self.assertEqual(verdict.base_sha, first)
        rc, out, refreshed = self.refresh(verdict, tip)
        self.assertEqual(rc, 0, out)
        self.assertIn("guard PASSED", out)
        self.assertIn("PASSED in", out)
        self.assertIsNotNone(refreshed)

    def test_skipped_guard_reconsiders_a_concurrent_merge(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        base = git(self.work, "rev-parse", "HEAD~1")
        config = BuildConfig("false", ("*.py",), guard="exit 18", guard_inputs=("*.sh",))
        sides = drift.Drift(0, "main", head, base, [], {}, ["api.sh"], [])
        with mock.patch.object(mergebuild, "_build", side_effect=AssertionError("one-sided change started a build")):
            verdict = mergebuild.merge_build(GhSession(load_config({})), "owner/repo", "7", head, sides, config, checkout=self.clone)
        assert verdict is not None
        self.assertEqual(verdict.base_sha, base)
        rc, out, _ = self.refresh(verdict, tip)
        self.assertEqual(rc, 1, out)
        self.assertIn("guard failed (exit 18)", out)

    def test_refresh_checks_both_steps_with_two_merge_bases(self) -> None:
        left, right = self.sides("keep", "seam() { :; }")
        tree = git(self.work, "merge-tree", "--write-tree", left, right)
        head = git(self.work, "commit-tree", tree, "-p", left, "-p", right, "-m", "head")
        tip = git(self.work, "commit-tree", tree, "-p", right, "-p", left, "-m", "tip")
        git(self.work, "push", "-q", self.remote, f"{tip}:refs/heads/main", f"{head}:refs/pull/7/head")
        config = BuildConfig("true", ("*.sh",), guard="true", guard_inputs=("*.md",))
        rc, out, _ = self.refresh(mergebuild.BuildVerdict(head, "main", right, config), tip)
        self.assertEqual(rc, 0, out)
        self.assertIn("guard PASSED", out)
        self.assertIn("PASSED in", out)

    def test_refresh_picks_up_a_new_guard_clash(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        config = BuildConfig("true", ("*.sh",), guard="exit 17", guard_inputs=("*.sh",))
        initial = mergebuild.BuildVerdict(head, "main", git(self.work, "rev-parse", "HEAD~1"), config)
        rc, out, _ = self.refresh(initial, tip)
        self.assertEqual(rc, 1, out)
        self.assertIn("guard failed (exit 17)", out)

    def test_refresh_runs_recheck_when_plan_gives_a_verdict_and_no_prior_override(self) -> None:
        head, base1 = self.sides("keep", "seam() { :; }")
        base2 = self.advance_base("sibling1.md")
        base3 = self.advance_base("sibling2.md")
        seen = os.path.join(self.dir, "seen")
        full = f"echo full >> {shlex.quote(seen)} && sh ./api.sh"
        cheap = f"echo recheck >> {shlex.quote(seen)} && sh ./api.sh"
        for plan_line in ("ship-pr-merge-plan: nothing-owed", "ship-pr-merge-plan: admitted runtest", None):
            with self.subTest(plan_line=plan_line):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(seen)
                plan = None if plan_line is None else f"printf '%s\\n' {shlex.quote(plan_line)}"
                config = BuildConfig(full, ("*.sh",), 60, plan=plan, recheck=cheap)
                initial = mergebuild.BuildVerdict(head, "main", base1, config)
                rc, out, refreshed = self.refresh(initial, base2)
                self.assertEqual(rc, 0, out)
                assert refreshed is not None
                self.assertEqual(refreshed.config, config, "original BuildConfig is preserved across refreshes")
                self.assertEqual(Path(seen).read_text().splitlines(), ["recheck"])
                self.assertNotIn("running full command instead of recheck", out)
                # Even with prior_override_base set (e.g. CLI --override for a CI red), a clean merge build
                # with no shared_failure still uses recheck.
                rc2, out2, refreshed2 = self.refresh(refreshed, base3, prior_override_base=base1, require_disjoint=True)
                self.assertEqual(rc2, 0, out2)
                assert refreshed2 is not None
                self.assertEqual(refreshed2.config, config)
                self.assertEqual(Path(seen).read_text().splitlines(), ["recheck", "recheck"])

    def test_refresh_falls_back_to_full_command_on_every_plan_no_verdict_shape(self) -> None:
        head, base1 = self.sides("keep", "seam() { :; }")
        base2 = self.advance_base("sibling1.md")
        seen = os.path.join(self.dir, "seen")
        full = f"echo full >> {shlex.quote(seen)} && sh ./api.sh"
        cheap = f"echo recheck >> {shlex.quote(seen)} && sh ./api.sh"
        for label, plan, plan_timeout in (
            ("nonzero-exit", "exit 2", 60),
            ("timeout", "sleep 30", 1),
            ("no-line", "echo no verdict line", 60),
            ("multiple-lines", "echo 'ship-pr-merge-plan: nothing-owed'; echo 'ship-pr-merge-plan: admitted x'", 60),
            ("malformed-line", "echo 'ship-pr-merge-plan: unknown-shape'", 60),
        ):
            with self.subTest(label=label):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(seen)
                config = BuildConfig(full, ("*.sh",), 60, plan=plan, plan_timeout=plan_timeout, recheck=cheap)
                initial = mergebuild.BuildVerdict(head, "main", base1, config)
                rc, out, refreshed = self.refresh(initial, base2)
                self.assertEqual(rc, 0, out)
                assert refreshed is not None
                self.assertEqual(Path(seen).read_text().splitlines(), ["full"])
                self.assertIn("the plan gave NO VERDICT", out)
                self.assertIn("the plan gave no verdict; running full command instead of recheck", out)
                self.assertEqual(refreshed.config, config)

    def test_refresh_falls_back_to_full_command_after_overridden_shared_failure(self) -> None:
        head, base1 = self.sides("keep", "seam() { :; }")
        base2 = self.advance_base("sibling1.md")
        base3 = self.advance_base("sibling2.md")
        seen = os.path.join(self.dir, "seen")
        full = f"echo full >> {shlex.quote(seen)} && sh ./api.sh"
        cheap = f"echo recheck >> {shlex.quote(seen)} && sh ./api.sh"
        shared = f"a merge-build failure main at {base1[:8]} alone shares ({full}: exit 1)"
        config = BuildConfig(full, ("*.sh",), 60, plan="echo 'ship-pr-merge-plan: nothing-owed'", recheck=cheap)
        initial = mergebuild.BuildVerdict(head, "main", base1, config, shared_failure=shared)

        # First refresh runs full command even though the plan emitted nothing-owed.
        rc, out, refreshed = self.refresh(initial, base2, prior_override_base=base1)
        self.assertEqual(rc, 0, out)
        assert refreshed is not None
        self.assertIsNone(refreshed.shared_failure)
        self.assertEqual(Path(seen).read_text().splitlines(), ["full"])
        self.assertIn("previous build was accepted with --override over a shared failure; running full command instead of recheck", out)

        # Once the full command passes cleanly (clearing shared_failure), a second disjoint refresh uses recheck.
        rc2, out2, refreshed2 = self.refresh(refreshed, base3, prior_override_base=base1, require_disjoint=True)
        self.assertEqual(rc2, 0, out2)
        assert refreshed2 is not None
        self.assertEqual(Path(seen).read_text().splitlines(), ["full", "recheck"])

        # An unadmitted plan still refuses before taking a slot even after a prior shared failure.
        unadmitted_cfg = BuildConfig(full, ("*.sh",), 60, plan="echo 'ship-pr-merge-plan: unadmitted train'", recheck=cheap)
        with mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("a slot was probed")):
            rc3, out3, refreshed3 = self.refresh(
                mergebuild.BuildVerdict(head, "main", base1, unadmitted_cfg, shared_failure=shared),
                base2, prior_override_base=base1,
            )
        self.assertEqual(rc3, 1, out3)
        self.assertIsNone(refreshed3)
        self.assertIn("owes train, and no", out3)

    def test_second_refresh_after_recheck_recovers_full_command_on_plan_no_verdict(self) -> None:
        head, base1 = self.sides("keep", "seam() { :; }")
        base2 = self.advance_base("sibling1.md")
        base3 = self.advance_base("sibling2.md")
        seen = os.path.join(self.dir, "seen")
        full = f"echo full >> {shlex.quote(seen)} && sh ./api.sh"
        cheap = f"echo recheck >> {shlex.quote(seen)} && sh ./api.sh"
        plan = (
            f'if [ "$SHIP_PR_MERGE_BASE_SHA" = {shlex.quote(base3)} ]; then exit 2; fi; '
            'echo "ship-pr-merge-plan: nothing-owed"'
        )
        config = BuildConfig(full, ("*.sh",), 60, plan=plan, recheck=cheap)
        initial = mergebuild.BuildVerdict(head, "main", base1, config)

        rc1, out1, after1 = self.refresh(initial, base2)
        self.assertEqual(rc1, 0, out1)
        assert after1 is not None
        rc2, out2, after2 = self.refresh(after1, base3, require_disjoint=True)
        self.assertEqual(rc2, 0, out2)
        assert after2 is not None
        self.assertEqual(Path(seen).read_text().splitlines(), ["recheck", "full"])

    def test_refresh_after_disjoint_move_sets_base_ref_and_refresh_for_plan_recheck_and_fallback(self) -> None:
        head, base1 = self.sides("keep", "seam() { :; }")
        base2 = self.advance_base("sibling1.md")
        base3 = self.advance_base("sibling2.md")
        seen = os.path.join(self.dir, "seen")
        rec = f'printf "%s %s %s\\n" "$1" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)}'
        full = f'sh -c {shlex.quote(rec)} _ full && sh ./api.sh'
        cheap = f'sh -c {shlex.quote(rec)} _ recheck && sh ./api.sh'
        plan = (
            f'sh -c {shlex.quote(rec)} _ plan; '
            f'if [ "$SHIP_PR_MERGE_BASE_SHA" = {shlex.quote(base3)} ]; then exit 2; fi; '
            'echo "ship-pr-merge-plan: nothing-owed"'
        )
        config = BuildConfig(full, ("*.sh",), 60, plan=plan, recheck=cheap)
        os.chdir(self.clone)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {mergebuild.BASE_REF_VAR: "inherited-ref", mergebuild.REFRESH_VAR: "1"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            initial = mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                "owner/repo", "7", head, "main", base1, config, "test"
            )
        assert initial is not None
        with mock.patch.dict(os.environ, {mergebuild.BASE_REF_VAR: "inherited-ref", mergebuild.REFRESH_VAR: "0"}):
            rc1, out1, after1 = self.refresh(initial, base2)
            self.assertEqual(rc1, 0, out1)
            assert after1 is not None
            rc2, out2, after2 = self.refresh(after1, base3, require_disjoint=True)
            self.assertEqual(rc2, 0, out2)
            assert after2 is not None
        self.assertEqual(
            Path(seen).read_text().splitlines(),
            ["plan main 0", "full main 0", "plan main 1", "recheck main 1", "plan main 1", "full main 1"],
        )


class _Actions:
    """GitHub as THE MERGE REF reads it, each answer already through its ``--jq`` (the shell suite
    runs the filters themselves). A read in ``refuse`` fails with that stderr."""

    def __init__(self, config: str, head: str, tested: str, commit: str) -> None:
        self.config = config
        self.run = ["2026-12-15T10:00:00Z", "50", "1", ".github/workflows/ci.yml", "pull_request", head, "completed", "success"]
        self.runs = [self.run]
        self.job: dict[str, object] = {"id": 900, "name": "unit tests, shard 0 of 1", "status": "completed",
                                       "conclusion": "success", "completed_at": "2026-12-15T11:00:00Z"}
        self.jobs: dict[str, list[dict[str, object]]] = {"50/attempts/1": [self.job]}
        self.checkout = ["[command]/usr/bin/git log -1 --format=%H", tested]
        self.logs: dict[str, list[str]] = {"900": self.checkout}
        self.commits = {tested: commit}
        self.refuse: dict[str, str] = {}
        self.old_gh = False
        self.reads: list[str] = []

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        assert name == "gh", name
        path = next(word for word in args if word.startswith("repos/")).lower().removeprefix("repos/owner/repo/")
        if path.startswith("contents/"):
            return proc.Completed(0, self.config, "")
        if path.endswith("/logs") and self.old_gh and "--allow-escape-sequences" in args:
            return proc.Completed(1, "", "unknown flag: --allow-escape-sequences\n\nUsage: gh api")
        self.reads.append(path)
        for part, error in self.refuse.items():
            if part in path:
                return proc.Completed(1, "", error)
        if path.startswith("actions/runs?"):
            return proc.Completed(0, "".join("\t".join(row) + "\n" for row in self.runs), "")
        if m := re.fullmatch(r"actions/runs/([0-9]+/attempts/[0-9]+)/jobs\?per_page=100", path):
            return proc.Completed(0, "".join(json.dumps(job) + "\n" for job in self.jobs[m.group(1)]), "")
        if m := re.fullmatch(r"actions/jobs/([0-9]+)/logs", path):
            lines = ["Runner Image", "\x1b[36;1mmake test\x1b[0m", *self.logs[m.group(1)], "ok"]
            return proc.Completed(0, "".join(f"2026-12-15T10:01:00.1234567Z {line}\n" for line in lines), "")
        if m := re.fullmatch(r"git/commits/([0-9a-f]{40})", path):
            return proc.Completed(0, self.commits[m.group(1)], "")
        raise AssertionError(path)


class MergeRef(Repo):
    """THE MERGE REF (#1726): named jobs that passed on this very candidate leave only the rest
    command to run; every near miss runs the whole command."""

    NOW = 1797336000  # 2026-12-15T12:00:00Z
    JOBS = "merge-ref-job ci.yml unit tests, shard 0 of 1\n"
    NOT_IN = "the PR's merge ref does not stand in for the build: "

    def setUp(self) -> None:
        super().setUp()
        os.makedirs(os.path.join(self.work, ".github", "workflows"))
        Path(self.work, ".github", "workflows", "ci.yml").write_text("on: pull_request\n")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", "workflows")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.head, self.base = self.sides("keep", "seam() { :; }")
        self.seen = os.path.join(self.dir, "seen")

    def merge_of(self, base: str, head: str, tree: str = "") -> tuple[str, str]:
        """A merge commit as GitHub would have made it, and its projection."""
        tree = tree or git(self.work, "merge-tree", "--write-tree", base, head)
        sha = git(self.work, "commit-tree", tree, "-p", base, "-p", head, "-m", "GitHub's merge")
        return sha, f"{sha}\t{tree}\t{base} {head}"

    def actions(self, case: str, *, jobs: str = JOBS, rest: str = "nothing", more: str = "") -> _Actions:
        """The fixture in which the PR's run tested this candidate. ``case`` names the command, so
        that no case takes another's pass."""
        directives = f"{jobs}merge-ref-rest {rest}\n" if jobs else ""
        config = (f"requires-grammar 2\ncommand {self.command(case)}\ntrigger always\ntimeout 60\n{directives}{more}")
        return _Actions(config, self.head, *self.merge_of(self.base, self.head))

    def command(self, case: str) -> str:
        return f"echo full >> {shlex.quote(self.seen)} # {case}"

    def merge(self, actions: _Actions, *, override: str = "", repo: str = "owner/repo") -> tuple[int, str, mergebuild.BuildVerdict | None]:
        """``merge_build``, the command's runs left in ``self.ran()``."""
        refs = self.refs()
        Path(self.seen).write_text("")
        os.chdir(self.clone)
        out, rc, verdict = io.StringIO(), 0, None
        session = GhSession(load_config({"SHIP_PR_API_ATTEMPTS": "1"}), run=actions, sleep=lambda _: None)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                verdict = mergebuild.merge_build(
                    session, repo, "7", self.head, drift.Drift(0, "main", self.head, self.tip),
                    mergebuild.read_config(session, repo, 100),
                    override=override, clock=FuncClock(time=lambda: self.NOW),
                )
            except cli.Exit as exc:
                rc = exc.rc
                out.write(exc.message + "\n")
        self.assert_untouched(refs)
        return rc, out.getvalue(), verdict

    def ran(self) -> list[str]:
        return Path(self.seen).read_text().split()

    def no_slot(self) -> Any:
        return mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("a slot was probed"))

    def assert_builds(self, case: str, actions: _Actions, why: str) -> None:
        rc, out, verdict = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, ["full"]), f"{case}: {out}")
        self.assertIn(self.NOT_IN, out)
        self.assertIn(why, out)
        self.assertNotIn("NOT re-tested", out)
        assert verdict is not None

    def test_a_green_merge_ref_on_this_candidate_takes_no_slot(self) -> None:
        actions = self.actions("skip")
        tested = next(iter(actions.commits))
        with self.no_slot():
            rc, out, verdict = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, []), out)
        tree = git(self.work, "rev-parse", f"{tested}^{{tree}}")
        self.assertIn(f"NOT re-tested — the PR's merge ref already PASSED this merge (tree {tree}):"
                      f" https://github.com/owner/repo/actions/runs/50/attempts/1 at {tested[:8]}, 1 job(s);"
                      " nothing is left to run", out)
        assert verdict is not None
        self.assertEqual((verdict.head_sha, verdict.base_sha, verdict.shared_failure, verdict.log_paths),
                         (self.head, self.tip, None, ()), "the verdict binds the tip as read now")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "state/merge-builds/owner--repo.jsonl")), "no receipt")
        # A base commit that changed no file is the same candidate, under another merge commit.
        git(self.work, "commit", "-q", "--allow-empty", "-m", "nothing")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        with self.no_slot():
            rc, out, verdict = self.merge(actions)
        self.assertEqual((rc, self.ran(), verdict and verdict.base_sha), (0, [], self.tip), out)

    def test_repository_shards_spare_only_the_python_build(self) -> None:
        """Unknown drift calls for both steps. Only the command can take the CI pass."""
        text = (Path(__file__).resolve().parents[3] / mergebuild.CONFIG_FILE).read_text()
        config, err = parsed(text)
        assert config is not None, err
        self.assertEqual(config.command, "scripts/py scripts/run-python-tests.py --all")
        self.assertTrue(config.merge_ref_jobs)
        self.assertIsNone(config.merge_ref_rest)
        actions = _Actions(text, self.head, *self.merge_of(self.base, self.head))
        actions.run[3] = ".github/workflows/skill-scripts.yml"
        jobs = actions.jobs["50/attempts/1"]
        jobs.clear()
        for i, job in enumerate(config.merge_ref_jobs, 900):
            jobs.append({**actions.job, "id": i, "name": job.name})
            actions.logs[str(i)] = actions.checkout
        with self.no_slot(), mock.patch.object(mergebuild, "_guard") as guard:
            rc, out, verdict = self.merge(actions)
        self.assertEqual(rc, 0, out)
        self.assertIsNotNone(verdict)
        guard.assert_called_once()
        self.assertEqual(guard.call_args.args[1], "scripts/check-prompts.sh")
        self.assertIn("https://github.com/owner/repo/actions/runs/50/attempts/1", out)
        self.assertIn(f"{len(jobs)} job(s); nothing is left to run", out)

    def test_jobs_of_two_workflows_stand_in_together(self) -> None:
        actions = self.actions("two", jobs=self.JOBS + "merge-ref-job lint.yaml lint\n")
        actions.runs.append(["2026-12-15T10:00:01Z", "51", "2", ".github/workflows/lint.yaml", *actions.run[4:]])
        actions.jobs["51/attempts/2"] = [{**actions.job, "id": 901, "name": "lint"}]
        actions.logs["901"] = actions.checkout
        with self.no_slot():
            rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, []), out)
        self.assertIn("/runs/50/attempts/1 at ", out)
        self.assertIn("/runs/51/attempts/2 at ", out)
        self.assertEqual(out.count("NOT re-tested"), 1)
        self.assertEqual(len([r for r in actions.reads if r.startswith("git/commits/")]), 1, "one read a commit")

    def test_a_merge_ref_that_tested_another_merge_builds(self) -> None:
        def older(actions: _Actions) -> None:
            """A re-run replays the merge commit made before the base moved (#1793)."""
            sha, commit = self.merge_of(git(self.work, "rev-parse", f"{self.base}~1"), self.head)
            actions.run[2] = "2"
            actions.jobs = {"50/attempts/2": [actions.job]}
            actions.logs["900"], actions.commits = [actions.checkout[0], sha], {**actions.commits, sha: commit}

        def same_tree_on_another_base(actions: _Actions) -> None:
            tree = git(self.work, "merge-tree", "--write-tree", self.base, self.head)
            sha, commit = self.merge_of(git(self.work, "rev-parse", f"{self.base}~1"), self.head, tree)
            actions.logs["900"], actions.commits = [actions.checkout[0], sha], {sha: commit}

        def another_tree(actions: _Actions) -> None:
            sha, commit = self.merge_of(self.base, self.head, git(self.work, "rev-parse", f"{self.base}^{{tree}}"))
            actions.logs["900"], actions.commits = [actions.checkout[0], sha], {sha: commit}

        def unknown_base(actions: _Actions) -> None:
            sha, commit = next(iter(actions.commits.items()))
            actions.commits = {sha: commit.replace(self.base, "0" * 39 + "1")}

        for change in (older, same_tree_on_another_base, another_tree, unknown_base):
            with self.subTest(change.__name__):
                actions = self.actions(change.__name__)
                change(actions)
                self.assert_builds(change.__name__, actions, "tested another merge")
        for name, parents in (("another head", f"{self.base} {self.base}"), ("one parent", self.base),
                              ("the head first", f"{self.head} {self.base}"),
                              ("three parents", f"{self.base} {self.head} {self.head}")):
            with self.subTest(name):
                actions = self.actions(name)
                sha, commit = next(iter(actions.commits.items()))
                actions.commits = {sha: "\t".join([*commit.split("\t")[:2], parents])}
                self.assert_builds(name, actions, "is not a merge of")

    def test_a_base_that_moved_since_the_run_builds(self) -> None:
        actions = self.actions("moved")
        Path(self.work, "other.md").write_text("other\n")
        git(self.work, "add", "other.md")
        git(self.work, "commit", "-q", "-m", "other")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        self.assert_builds("moved", actions, "tested another merge")

    def test_a_run_that_is_not_complete_and_successful_builds(self) -> None:
        green = self.actions("x").run
        for name, runs, why in (
            ("none", [], "ci.yml has no pull_request run"),
            ("running", [[*green[:6], "in_progress", "-"]], "is in_progress/-"),
            ("failed", [[*green[:7], "failure"]], "is completed/failure"),
            ("cancelled", [[*green[:7], "cancelled"]], "is completed/cancelled"),
            ("skipped", [[*green[:7], "skipped"]], "is completed/skipped"),
            ("a push", [[*green[:4], "push", *green[5:]]], "ci.yml has no pull_request run"),
            ("another head", [[*green[:5], self.base, *green[6:]]], "ci.yml has no pull_request run"),
            ("another workflow", [[*green[:3], ".github/workflows/other-ci.yml", *green[4:]]], "ci.yml has no pull_request run"),
            ("a newer red", [green, ["2026-12-15T10:00:02Z", "52", *green[2:7], "failure"]], "newest run 52 is completed/failure"),
            ("two readings", [green, [*green[:6], "in_progress", "-"]], "listed twice, differently"),
            ("no attempt", [[*green[:2], "0", *green[3:]]], "a row of another shape"),
            ("a short row", [green[:5]], "a row of another shape"),
            # Unordered, a newer red with no time would sort behind the green.
            ("no time", [green, ["-", "52", *green[2:7], "failure"]], "a row of another shape"),
            ("another reading's path", [green, [*green[:3], "-", *green[4:]]], "listed twice, differently"),
        ):
            with self.subTest(name):
                actions = self.actions(name)
                actions.runs = runs
                self.assert_builds(name, actions, why)

    def test_a_run_that_does_not_cover_the_tier_builds(self) -> None:
        job = self.actions("x").job
        for name, jobs, why in (
            ("absent", [{**job, "name": "unit tests, shard 0 of 2"}], "has no job(s) named 'unit tests, shard 0 of 1'"),
            ("twice", [job, job], "has 2 job(s) named"),
            ("skipped", [{**job, "conclusion": "skipped"}], "is completed/skipped, not completed/success"),
            ("neutral", [{**job, "conclusion": "neutral"}], "is completed/neutral"),
            ("failed", [{**job, "conclusion": "failure"}], "is completed/failure"),
            ("running", [{**job, "status": "in_progress", "conclusion": None}], "is in_progress/None"),
            ("old", [{**job, "completed_at": "2026-12-14T11:59:59Z"}], "not within the last 24 h"),
            ("future", [{**job, "completed_at": "2026-12-15T12:00:01Z"}], "not within the last 24 h"),
            ("no time", [{**job, "completed_at": None}], "not within the last 24 h"),
            ("no time read", [{**job, "completed_at": "yesterday"}], "not within the last 24 h"),
            ("no id", [{**job, "id": None}], "has no id"),
        ):
            with self.subTest(name):
                actions = self.actions(name)
                actions.jobs = {"50/attempts/1": list(jobs)}
                self.assert_builds(name, actions, why)
        with self.subTest("one of two jobs"):
            self.assert_builds("one of two", self.actions("one of two", jobs=self.JOBS + "merge-ref-job ci.yml docs\n"),
                               "has no job(s) named docs")

    def test_a_log_that_does_not_name_the_commit_builds(self) -> None:
        command, sha = self.actions("x").checkout
        for name, lines, why in (
            ("no checkout", [], "names no checked-out commit(s), not one"),
            ("two checkouts", [command, sha, command, sha], "names 2 checked-out commit(s), not one"),
            ("a failed one first", [command, "fatal: bad object", command, sha], "names 2 checked-out commit(s)"),
            ("no sha", [command, "fatal: bad object"], "in a form not read here"),
            ("a short sha", [command, sha[:12]], "in a form not read here"),
            ("Windows", ['[command]"C:\\Program Files\\Git\\bin\\git.exe" log -1 --format=%H', sha], "in a form not read here"),
            ("quoted", ["[command]/usr/bin/git log -1 --format='%H'", f"'{sha}'"], "in a form not read here"),
        ):
            with self.subTest(name):
                actions = self.actions(name)
                actions.logs["900"] = lines
                self.assert_builds(name, actions, why)

    def test_a_read_that_does_not_answer_builds(self) -> None:
        for part, what in (("actions/runs?", "the head's pull_request runs could not be read"),
                           ("/jobs?", "the jobs of run 50 could not be read"), ("/logs", "the log of job 900"),
                           ("git/commits/", "the tested commit")):
            for error in ("gh: Not Found (HTTP 404)", "gh: Bad Gateway (HTTP 502)"):
                with self.subTest(part=part, error=error):
                    case = f"{part} {error[-4:-1]}".replace("?", "")
                    actions = self.actions(case)
                    actions.refuse = {part: error}
                    self.assert_builds(case, actions, f"{what}")

    def test_an_older_gh_reads_the_log_without_the_flag(self) -> None:
        actions = self.actions("old gh")
        actions.old_gh = True
        with self.no_slot():
            rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, []), out)

    def test_a_config_without_the_lines_reads_nothing_and_builds(self) -> None:
        actions = self.actions("no tier", jobs="")
        rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran(), actions.reads), (0, ["full"], []), out)
        self.assertNotIn("merge ref", out)

    def test_a_merge_that_changes_the_workflows_builds_without_a_read(self) -> None:
        git(self.work, "checkout", "-q", "--detach", self.head)
        for name, change in (("edited", "echo '# no tests' >> .github/workflows/ci.yml"), ("gone", "git rm -rq .github")):
            with self.subTest(name):
                subprocess.run(["sh", "-c", change], cwd=self.work, check=True)
                git(self.work, "commit", "-q", "-a", "-m", name)
                git(self.work, "push", "-q", "-f", self.remote, "HEAD:refs/pull/7/head")
                self.head = git(self.work, "rev-parse", "HEAD")
                actions = self.actions(name)
                self.assert_builds(name, actions, "the merge changes .github")
                self.assertEqual(actions.reads, [])

    def test_a_base_with_no_workflows_builds(self) -> None:
        # Absent on both sides is equal too, and vouches for nothing.
        git(self.work, "checkout", "-q", "--detach", f"{self.base}~1")
        git(self.work, "rm", "-rq", ".github")
        git(self.work, "commit", "-q", "-m", "no workflows")
        self.base = self.tip = git(self.work, "rev-parse", "HEAD")
        git(self.work, "push", "-q", "-f", self.remote, "HEAD:refs/heads/main")
        self.write([*API, "keep"])
        git(self.work, "commit", "-q", "-a", "-m", "pr")
        git(self.work, "push", "-q", "-f", self.remote, "HEAD:refs/pull/7/head")
        self.head = git(self.work, "rev-parse", "HEAD")
        self.assert_builds("no workflows", self.actions("no workflows"), "the merge changes .github")

    def test_the_plan_decides_before_the_merge_ref(self) -> None:
        actions = self.actions("unadmitted", more="plan echo 'ship-pr-merge-plan: unadmitted runtest'\n")
        for override in ("", "a red we know"):
            with self.subTest(override=override), self.no_slot():
                rc, out, _ = self.merge(actions, override=override)
                self.assertEqual((rc, self.ran(), actions.reads), (1, [], []), out)
                self.assertIn("owes runtest", out)
        # No verdict leaves admission to the command, which then has to run.
        actions = self.actions("no verdict", more="plan exit 1\n")
        rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran(), actions.reads), (0, ["full"], []), out)
        self.assertNotIn("NOT re-tested", out)
        for line in ("nothing-owed", "admitted runtest"):
            with self.subTest(line), self.no_slot():
                rc, out, _ = self.merge(self.actions(line, more=f"plan echo 'ship-pr-merge-plan: {line}'\n"))
                self.assertEqual((rc, self.ran()), (0, []), out)
                self.assertIn("NOT re-tested", out)

    def test_the_rest_command_runs_alone_and_decides(self) -> None:
        rest = f"echo rest >> {shlex.quote(self.seen)}"
        actions = self.actions("rest", rest=rest)
        rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, ["rest"]), out)
        self.assertIn(f"left to run: {rest}", out)
        self.assertIn(f"PASSED in 0s ({rest})", out)
        # Its pass stands for it alone, and only beside the jobs' evidence.
        with self.no_slot():
            rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, []), out)
        self.assertIn("NOT rebuilt", out)
        actions.run[7] = "failure"
        self.assert_builds("rest after a red", actions, "is completed/failure")
        # The command's own pass goes first: nothing is read.
        reads = len(actions.reads)
        with self.no_slot():
            rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran(), len(actions.reads)), (0, [], reads), out)
        rc, out, _ = self.merge(self.actions("red rest", rest='test "$(git show -s --format=%s)" = main'))
        self.assertEqual((rc, self.ran()), (1, []), out)
        self.assertIn("FAILED (exit 1)", out)

    def test_a_failure_on_this_box_is_not_gone_over(self) -> None:
        """A read that failed once let the command run and fail; the next merge must not take the
        older CI green over that red (local review of #1726)."""
        red = os.path.join(self.dir, "red")
        Path(red).touch()
        actions = self.actions("red here")
        actions.config = actions.config.replace(" # red here", f"; test ! -e {shlex.quote(red)}")
        actions.refuse = {"/logs": "gh: Bad Gateway (HTTP 502)"}
        rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (1, ["full", "full"]), out)  # the merge's, then the base alone
        actions.refuse = {}
        rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (1, ["full", "full"]), out)
        self.assertIn(f"{self.NOT_IN}this box's latest build of this very merge is recorded as failed", out)
        os.unlink(red)
        rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, ["full"]), out)

    def failed_here(self, case: str, repo: str = "owner/repo") -> _Actions:
        """A build this box recorded as failed, with the PR's green readable again and the command
        passing from now on."""
        red = os.path.join(self.dir, "red")
        Path(red).touch()
        actions = self.actions(case)
        actions.config = actions.config.replace(f" # {case}", f"; test ! -e {shlex.quote(red)} # {case}")
        actions.refuse = {"/logs": "gh: Bad Gateway (HTTP 502)"}
        rc, out, _ = self.merge(actions, repo=repo)
        self.assertEqual((rc, self.ran()), (1, ["full", "full"]), out)
        actions.refuse = {}
        os.unlink(red)
        return actions

    def test_a_failure_past_the_tail_of_the_history_still_builds(self) -> None:
        actions = self.failed_here("truncated")
        receipts = os.path.join(self.dir, "state", "merge-builds", "owner--repo.jsonl")
        while os.path.getsize(receipts) < 2 * buildhistory.READ_BYTES:
            buildhistory.record("owner/repo", "another command", "passed", 7, 60, log_dir="/x" * 1000)
        self.assert_builds("truncated", actions, "this box's latest build of this very merge is recorded as failed")

    def test_a_history_that_could_not_be_read_builds(self) -> None:
        receipts = os.path.join(self.dir, "state", "merge-builds", "owner--repo.jsonl")
        actions = self.failed_here("unread")
        real: Any = open

        def unreadable(path: Any, *args: Any, **kwargs: Any) -> Any:
            if path == receipts and args[:1] == ("rb",):
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(path, *args, **kwargs)

        with mock.patch.object(buildhistory, "open", unreadable, create=True):
            self.assert_builds("unread", actions, f"this box's build history could not be read ({receipts}: Permission denied)")
        # Nor does a box that keeps none know of no failure.
        with mock.patch.dict(os.environ, {"SHIP_PR_STATE_DIR": "", budget.ENV_BUDGET_DIR: ""}):
            self.assert_builds("no state", self.actions("no state"), "this box keeps no build history")

    def test_a_failure_under_another_spelling_of_the_repository_builds(self) -> None:
        actions = self.failed_here("spelled", "Owner/Repo")
        self.assertEqual([n for n in os.listdir(os.path.join(self.dir, "state", "merge-builds")) if n.endswith(".jsonl")],
                         ["owner--repo.jsonl"], "one name, whatever file system")
        self.assert_builds("spelled", actions, "this box's latest build of this very merge is recorded as failed")

    def test_the_same_trees_from_another_merge_base_build(self) -> None:
        """The base takes an empty commit of the PR's: both trees stay, the PR's side of a diff moves."""
        git(self.work, "checkout", "-q", "--detach", f"{self.base}~1")
        git(self.work, "commit", "-q", "--allow-empty", "-m", "shared")
        shared = git(self.work, "rev-parse", "HEAD")
        self.write([*API, "keep"])
        git(self.work, "commit", "-q", "-a", "-m", "pr")
        self.head = git(self.work, "rev-parse", "HEAD")
        git(self.work, "push", "-q", "-f", self.remote, "HEAD:refs/pull/7/head")
        actions = self.actions("merge base")
        git(self.work, "checkout", "-q", "--detach", self.base)
        git(self.work, "merge", "-q", "--no-ff", "-m", "takes it", shared)
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        trees = [git(self.work, "rev-parse", f"{rev}^{{tree}}") for rev in (self.base, self.tip)]
        merged = [git(self.work, "merge-tree", "--write-tree", rev, self.head) for rev in (self.base, self.tip)]
        self.assertEqual((trees[0], merged[0]), (trees[1], merged[1]), "the fixture: equal trees")
        self.assert_builds("merge base", actions, "tested another merge")

    def test_a_dry_run_runs_the_command(self) -> None:
        """It names no PR, so there is no merge ref to read, and it says nothing of one."""
        Path(self.seen).write_text("")
        config = BuildConfig(self.command("dry"), (), 60, "always", merge_ref_jobs=(mergeref.Job("ci.yml", "unit"),))
        with (contextlib.redirect_stdout(io.StringIO()) as out,
              mock.patch.object(mergeref, "tested", side_effect=AssertionError("CI was read"))):
            mergebuild.dry_build("owner/repo", self.head, "main", self.tip, config, "test", self.work)
        self.assertEqual(self.ran(), ["full"], out.getvalue())
        self.assertNotIn("merge ref", out.getvalue())

    def test_an_attempt_that_never_started_is_no_failure(self) -> None:
        actions = self.actions("unstarted")
        actions.refuse = {"/logs": "gh: Bad Gateway (HTTP 502)"}
        refusing = Path(self.dir, "refusing.sh")
        refusing.write_text("exit 1\n")
        with mock.patch.object(mergebuild, "_slot_runner", return_value=str(refusing)):
            rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (3, []), out)
        actions.refuse = {}
        with self.no_slot():
            rc, out, _ = self.merge(actions)
        self.assertEqual((rc, self.ran()), (0, []), out)

    def test_a_refresh_takes_no_merge_ref_and_an_overridden_rest_failure_runs_the_command(self) -> None:
        actions = self.actions("shared", rest="echo bad format; exit 1", more="recheck echo recheck; exit 9\n")
        rc, out, verdict = self.merge(actions, override="the base shares it")
        self.assertEqual((rc, self.ran()), (0, []), out)
        assert verdict is not None
        self.assertIsNotNone(verdict.shared_failure, "the base alone failed the rest command the same way")
        reads = len(actions.reads)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            refreshed = mergebuild.refresh_build("owner/repo", "7", verdict, self.tip, checkout=None, ceiling=None,
                                                 prior_override_base=self.tip)
        self.assertEqual((self.ran(), refreshed.shared_failure, len(actions.reads)), (["full"], None, reads), said.getvalue())


class CommentsOnly(Repo):
    """COMMENTS ONLY (#861): a build input one side changed in comments alone does not count for
    that side, where a ``comments`` glob names it."""

    def setUp(self) -> None:
        super().setUp()
        self.commit_ml()

    def run_build(
        self, head: str, config: BuildConfig, cand: mergebuild.Candidates | None
    ) -> tuple[int, str]:
        refs = self.refs()
        os.chdir(self.clone)
        out = io.StringIO()
        rc = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                mergebuild._build(  # pyright: ignore[reportPrivateUsage]
                    "owner/repo", "7", head, "main", self.tip, config, "test", candidates=cand,
                )
            except cli.Exit as exc:
                rc = exc.rc
                out.write(exc.message + "\n")
        self.assert_untouched(refs)
        return rc, out.getvalue()

    SAME = BuildConfig(RAN, ("*.ml",), 60, comments=("*.ml",))
    SHARED = mergebuild.Candidates(("lib.ml",), (), (), frozenset())

    def test_a_comment_only_side_merges_without_a_build(self) -> None:
        head = self.ml_sides("let b = 3 (* two *)", "(* The library, reworded\n   over two lines. *)")
        rc, out = self.run_build(head, self.SAME, self.SHARED)
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "no build — each of the 1 build input(s) changed on both sides (lib.ml) changed in comments only"
            " on one side (comments *.ml)", out,
        )
        self.assertNotIn("the build ran", out)
        self.assertNotIn("building", out)

    def test_code_on_both_sides_still_builds(self) -> None:
        head = self.ml_sides("let b = 3 (* two *)", "let z = 0")
        rc, out = self.run_build(head, self.SAME, self.SHARED)
        self.assertEqual(rc, 1, out)
        self.assertIn("changed in code on both sides: lib.ml", out)
        self.assertIn("the build ran", out)

    def test_without_a_comments_glob_on_the_path_it_builds(self) -> None:
        head = self.ml_sides("let b = 3 (* two *)", "(* Reworded. *)")
        rc, out = self.run_build(head, BuildConfig(RAN, ("*.ml",), 60, comments=("*.mli",)), self.SHARED)
        self.assertEqual(rc, 1, out)
        self.assertIn("the build ran", out)
        # The control: a glob that matches it, and the language is read.
        rc, out = self.run_build(head, BuildConfig(RAN, ("*.ml",), 60, comments=("*",)), self.SHARED)
        self.assertEqual(rc, 0, out)
        # No comments line at all: nothing is read again.
        rc, out = self.run_build(head, BuildConfig(RAN, ("*.ml",), 60), None)
        self.assertEqual(rc, 1, out)

    def test_a_language_it_does_not_read_builds(self) -> None:
        head, _ = self.sides("keep", "# a comment, in shell")
        config = BuildConfig(RAN, ("*.sh",), 60, comments=("*",))
        rc, out = self.run_build(head, config, mergebuild.Candidates(("api.sh",), (), (), frozenset()))
        self.assertEqual(rc, 1, out)
        self.assertIn("the build ran", out)

    def test_a_renamed_path_builds(self) -> None:
        head = self.ml_sides("let b = 3 (* two *)", "(* Reworded. *)", rename=True)
        cand = mergebuild.Candidates(("lib.ml",), (), (), frozenset({"lib.ml", "lib2.ml"}))
        rc, out = self.run_build(head, self.SAME, cand)
        self.assertEqual(rc, 1, out)
        self.assertIn("the build ran", out)

    def test_comment_delimiters_moved_over_duplicated_code_still_build(self) -> None:
        """The base moves comment delimiters so the commented-out copy of a binding is the live one
        (its code reads unchanged), while the PR edits the first copy: a clean merge whose code is
        neither side's, the PR's edit gone. The merge's code is checked, so it builds."""
        fill = ["(* f2 *)", "(* f3 *)", "(* f4 *)"]
        after = ["(* f6 *)", "(* f7 *)", "(* f8 *)"]

        def text(first: str, live: str, opener: str, last: str) -> str:
            return "\n".join([first, *fill, live, *after, opener, "let x = 1", last, ""])

        with open(os.path.join(self.work, "lib.ml"), "w", encoding="utf-8") as f:
            f.write(text("(* head *)", "let x = 1", "(*", "*)"))
        git(self.work, "commit", "-q", "-a", "-m", "merge base")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        with open(os.path.join(self.work, "lib.ml"), "w", encoding="utf-8") as f:
            f.write(text("(* head *)", "let x = 2", "(*", "*)"))
        git(self.work, "commit", "-q", "-a", "-m", "pr")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/pull/7/head")
        head = git(self.work, "rev-parse", "HEAD")
        git(self.work, "checkout", "-q", "--detach", "HEAD~1")
        with open(os.path.join(self.work, "lib.ml"), "w", encoding="utf-8") as f:
            f.write(text("(*", "let x = 1", "*)", "(* tail *)"))
        git(self.work, "commit", "-q", "-a", "-m", "base")
        git(self.work, "push", "-q", self.remote, "HEAD:refs/heads/main")
        self.tip = git(self.work, "rev-parse", "HEAD")
        rc, out = self.run_build(head, self.SAME, self.SHARED)
        self.assertEqual(rc, 1, out)
        self.assertIn("merged into code that is not the code-changing side's: lib.ml", out)
        self.assertIn("the build ran", out)
        anyi = BuildConfig(RAN, ("*.ml",), 60, "any-input", ("*.ml",))
        rc, out = self.run_build(head, anyi, mergebuild.Candidates((), ("lib.ml",), ("lib.ml",), frozenset()))
        self.assertEqual(rc, 1, out)
        self.assertIn("the build ran", out)

    def test_any_input_needs_code_on_each_side(self) -> None:
        anyi = BuildConfig(RAN, ("*.ml",), 60, "any-input", ("*.ml",))
        both = mergebuild.Candidates((), ("lib.ml",), ("lib.ml",), frozenset())
        head = self.ml_sides("let b = 3 (* two *)", "(* Reworded. *)")
        rc, out = self.run_build(head, anyi, both)
        self.assertEqual(rc, 0, out)
        self.assertIn("trigger any-input, and the base changed its build input(s) in comments only (lib.ml; comments *.ml)", out)

    def test_the_candidates_are_read_off_the_drift(self) -> None:
        d = drift.Drift(0, "main", "h", "t", ["a.ml", "x"], {"a.ml": ["b.ml"]}, ["a.ml", "c.ml", "x"], ["a.ml", "x"])
        self.assertIsNone(mergebuild.comment_candidates(d, BuildConfig("make", ("*.ml",))), "no comments line")
        unknown = drift.Drift(0, "main", "h", "t", None, {}, None, None)
        self.assertIsNone(mergebuild.comment_candidates(unknown, self.SAME), "an UNKNOWN side is not read again")
        self.assertEqual(
            mergebuild.comment_candidates(d, self.SAME),
            mergebuild.Candidates(("a.ml",), (), (), frozenset({"a.ml"})),
        )
        anyi = BuildConfig("make", ("*.ml",), trigger="any-input", comments=("*.ml",))
        self.assertEqual(
            mergebuild.comment_candidates(d, anyi),
            mergebuild.Candidates((), ("a.ml", "c.ml"), ("a.ml",), frozenset({"a.ml"})),
        )


class PostMerge(Repo):
    """AFTER THE LANDING (#1864): the config's command runs at the merge commit, in a scratch
    repository, and whatever stops it is a warning -- only a signal to merge raises."""

    def setUp(self) -> None:
        super().setUp()
        self.head, _ = self.sides("keep", "seam() { :; }")
        self.land(self.head)
        self.temp = os.path.join(self.dir, "scratch")
        os.makedirs(self.temp)
        self.seen = os.path.join(self.dir, "seen")

    def land(self, head: str) -> None:
        """GitHub's merge of ``head``, on the remote's main and not in the clone."""
        tree = git(self.work, "merge-tree", "--write-tree", self.tip, head)
        self.landed = git(self.work, "commit-tree", tree, "-p", self.tip, "-p", head, "-m", "Merge pull request #7")
        git(self.work, "push", "-q", self.remote, f"{self.landed}:refs/heads/main")

    def after(self, command: str, *, landed: str | None = None, checkout: str | None = None, cwd: str = "", **env: str) -> str:
        """``post_merge``'s output, its command's included; the clone and the scratch directory are as
        they were."""
        refs = self.refs()
        os.chdir(cwd or self.clone)
        text = io.StringIO()
        with (
            tempfile.TemporaryFile("w+") as said, mock.patch.dict(os.environ, {"TMPDIR": self.temp, **env}),
            mock.patch.object(mergebuild, "_slot_runner", side_effect=AssertionError("a slot was probed")),
            contextlib.redirect_stdout(text), contextlib.redirect_stderr(text),
        ):
            kept = os.dup(2)  # the command writes to the descriptor, not to sys.stderr
            os.dup2(said.fileno(), 2)
            try:
                mergebuild.post_merge("owner/repo", "7", self.head, self.landed if landed is None else landed, command, checkout)
            finally:
                os.dup2(kept, 2)
                os.close(kept)
            said.seek(0)
            text.write(said.read())
        self.assert_untouched(refs)
        self.assertEqual(os.listdir(self.temp), [], "the scratch is gone")
        return text.getvalue()

    def test_it_runs_at_the_merge_commit_with_the_merged_pr_named(self) -> None:
        command = (
            f'{{ git rev-parse HEAD; git status --porcelain; echo "$SHIP_PR_MERGE_HEAD_SHA $SHIP_PR_MERGE_PR'
            f' ${{SHIP_PR_MERGE_BASE_SHA-unset}} ${{SHIP_PR_MERGE_BASE_REF-unset}} ${{SHIP_PR_MERGE_REFRESH-unset}}";'
            f' git merge-base --is-ancestor "$SHIP_PR_MERGE_HEAD_SHA" HEAD && echo merged; cat; }} >{shlex.quote(self.seen)};'
            " git update-ref refs/heads/mine HEAD; echo dirty >>api.sh; echo pruned"
        )
        out = self.after(command, **{v: "inherited" for v in (
            mergebuild.BASE_SHA_VAR, mergebuild.BASE_REF_VAR, mergebuild.REFRESH_VAR, mergebuild.PR_VAR, mergebuild.HEAD_SHA_VAR)})
        self.assertEqual(Path(self.seen).read_text().splitlines(),
                         [self.landed, f"{self.head} 7 unset unset unset", "merged"], out)
        self.assertIn("pruned", out, "the command's output is shown")
        self.assertIn("after the merge, owner/repo#7's post-merge command finished", out)
        self.assertNotIn("WARNING", out)

    def test_a_named_clone_serves_from_elsewhere(self) -> None:
        out = self.after(f"git rev-parse HEAD >{shlex.quote(self.seen)}", checkout=self.clone, cwd=self.dir)
        self.assertEqual(Path(self.seen).read_text().strip(), self.landed, out)

    def test_whatever_stops_it_is_one_warning(self) -> None:
        shallow = os.path.join(self.dir, "shallow")
        git(self.dir, "clone", "-q", "--depth", "1", f"file://{self.remote}", shallow)
        partial = os.path.join(self.dir, "partial")
        git(self.dir, "clone", "-q", self.remote, partial)
        git(partial, "config", "remote.origin.promisor", "true")
        mark = f"echo ran >{shlex.quote(self.seen)}"
        absent = "0" * 39 + "1"
        by_hand = f"{mergebuild.HEAD_SHA_VAR}={self.head} {mergebuild.PR_VAR}=7 sh -c "
        for command, landed, checkout, cwd, named, ran in (
            (f"{mark}; echo no ref >&2; exit 3", self.landed, None, "", "FAILED (exit 3), its output above", True),
            (mark, "-", None, "", "did not run: GitHub's answer named no merge commit", False),
            (mark, absent, None, "", f"did not run: fetching the merge commit {absent} from origin failed (", False),
            (mark, self.landed, None, self.dir, "is in no clone of owner/repo (name one with -C <clone>)", False),
            (mark, self.landed, shallow, "", f"the clone {shallow} is shallow, and it needs a full one", False),
            (mark, self.landed, partial, "", f"the clone {partial} is partial, and it needs a full one", False),
            (f"{mark}\0", self.landed, None, "", "could not run (", False),
        ):
            with self.subTest(named=named):
                Path(self.seen).unlink(missing_ok=True)
                out = self.after(command, landed=landed, checkout=checkout, cwd=cwd)
                self.assertEqual(os.path.exists(self.seen), ran, out)
                self.assertEqual(out.count("WARNING: after the merge, owner/repo#7's post-merge command "), 1, out)
                self.assertIn(named, out)
                at = "its merge commit" if landed == "-" else landed
                self.assertIn("The PR stays merged and this exit is the merge's; to run it by hand, in a full checkout"
                              f" of {at}: {by_hand}{shlex.quote(command)}", out)
                self.assertNotIn("command finished", out)
                self.assertEqual("no ref\n" in out, ran)
        staying, said = self.staying("left-running")
        with mock.patch.object(mergebuild, "POST_MERGE_TIMEOUT", 2):
            out = self.after(f"{staying} & sleep 30")
        self.assertIn("post-merge command did not finish within 2s", out)
        self.assert_ended(said, "what it left running was ended with it")

    def test_a_clone_read_git_does_not_answer_stops_it(self) -> None:
        """#2104: it neither runs in a clone that may be partial nor changes merge's exit."""
        self.clone = shutil.move(self.clone, os.path.join(self.dir, "a clone"))  # messages quote it
        clone = shlex.quote(self.clone)
        for words, says in (
            ("partialclone", f"did not run: git could not say whether the clone {clone} is partial (timed out)"),
            ("--is-shallow-repository", f"did not run: git could not say whether the clone {clone} is shallow (timed out)"),
            (REMOTE_URLS, f"did not run: git could not list the remotes of {clone} (timed out)"),
            ("--show-toplevel", f"did not run: git could not say which checkout {clone} is in (timed out)"),
        ):
            with self.subTest(says=says):
                with failing_git(words):
                    out = self.after(f"echo ran >{shlex.quote(self.seen)}")
                self.assertIn(says, out)
                self.assertFalse(os.path.exists(self.seen), out)

    def test_windows_is_a_warning_before_any_signal_handler(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(os, "name", "nt"), contextlib.redirect_stderr(err),
            mock.patch.object(mergebuild._INTERRUPTS, "installed", side_effect=AttributeError("SIGHUP")),  # pyright: ignore[reportPrivateUsage]
        ):
            mergebuild.post_merge("owner/repo", "7", self.head, self.landed, "true", None)
        self.assertIn("post-merge command did not run: it needs a POSIX host. The PR stays merged", err.getvalue())

    def test_a_signal_to_merge_says_the_pr_is_merged(self) -> None:
        # A detached parent can leave SIGINT ignored, and then no handler of merge's takes it.
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        signal.signal(signal.SIGINT, signal.default_int_handler)
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig):
                staying, said = self.staying(f"signalled-{int(sig)}")
                with self.assertRaises(cli.Exit) as caught:
                    self.after(f"{staying} & while [ ! -s {shlex.quote(said)} ]; do sleep 0.05; done; kill -{int(sig)} {os.getpid()}; wait")
                self.assertEqual(caught.exception.rc, 128 + sig)
                self.assertIn(f"post-merge command was interrupted by signal {int(sig)}; it was stopped and its scratch"
                              " removed, and owner/repo#7 stays MERGED", caught.exception.message)
                self.assertEqual(os.listdir(self.temp), [], "the scratch is gone")
                self.assert_ended(said, "the command was ended")


if __name__ == "__main__":
    unittest.main()

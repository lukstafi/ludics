"""ludics.fleetworker.graces: THE GRACES (ludics#827), each stopping layer's TERM-to-KILL strictly
longer than the one inside it, from one input -- the ladder, its readers in the slot, the leg and
the transport, and bg-run.sh's shell spelling of its rung, run here and pinned to the module's."""

import contextlib
import fcntl
import io
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import graces, group, leg, slot
from ludics.fleetworker.config import load_config
from ludics.fleetworker.farside import GIT_REPO_VARS, HELPERS
from ludics.fleetworker.transport import Done, forwarded
from ludics.tests.farwords import sent

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
BG_RUN = os.path.join(ROOT, "issue-wave", "scripts", "bg-run.sh")
SCRIPT = os.path.join(ROOT, "issue-wave", "scripts", "fleet-worker.sh")
BASH = shutil.which("bash") or "bash"
LINE = "requires-grammar 8\nstop-grace 40\n"


class Ladder(unittest.TestCase):
    def test_the_input_defaults_to_the_old_grace_and_reads_whole_seconds(self) -> None:
        self.assertEqual(graces.runner({}), 10)
        self.assertEqual(graces.runner({graces.ENV: ""}), 10)
        self.assertEqual(graces.runner({graces.ENV: "35"}), 35)
        self.assertEqual(graces.runner({graces.ENV: "0"}), 0)
        self.assertEqual(graces.runner({graces.ENV: "010"}), 10)

    def test_anything_but_a_whole_number_is_refused(self) -> None:
        for value in ("x", "-1", "1.5", " 5", "5s", "٣"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "FLEET_RUNNER_GRACE must be a whole number"):
                graces.runner({graces.ENV: value})

    def test_each_rung_is_strictly_longer_than_the_one_inside_it(self) -> None:
        for env in ({}, {graces.ENV: "0"}, {graces.ENV: "35"}):
            ladder = [graces.runner(env)] + [graces.seconds(rung, env) for rung in
                                             (graces.NESTED, graces.WRAPPER, graces.FAR_SHELL, graces.LEG, graces.BG_RUN)]
            with self.subTest(env=env):
                self.assertTrue(all(inner < outer for inner, outer in zip(ladder, ladder[1:])), ladder)
        self.assertEqual(graces.seconds(graces.WRAPPER, {graces.ENV: "35"}), 45)


class Project(unittest.TestCase):
    """THE PROJECT'S LINE (ludics#935): a checkout whose ``.github/fleet-leg`` is committed, this process in it."""

    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(os.chdir, os.getcwd())
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, ".github"))
        self.git("init", "-q")
        os.chdir(self.repo)
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in (graces.ENV, graces.SETTLED, "FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD"):
            os.environ.pop(name, None)

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True)

    def write(self, text: str) -> None:
        with open(os.path.join(self.repo, ".github", "fleet-leg"), "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def lose(self) -> None:
        """Take away the committed file's content, which the commit still lists: a partial clone's, offline."""
        shown = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD:.github/fleet-leg"], check=True, capture_output=True, text=True)
        blob = shown.stdout.strip()
        os.unlink(os.path.join(self.repo, ".git", "objects", blob[:2], blob[2:]))

    def commit(self, text: str) -> None:
        self.write(text)
        self.git("add", ".github")
        self.git("commit", "-q", "-m", "c")


class ProjectLine(Project):
    def test_the_committed_line_is_the_figure(self) -> None:
        self.assertIsNone(graces.project(os.environ), "no commit")
        self.commit("requires-grammar 8\nstop-grace 40\n")
        self.assertEqual(graces.project(os.environ), 40)
        self.write("requires-grammar 8\nstop-grace 50\n")
        self.assertEqual(graces.project(os.environ), 40, "an uncommitted edit counted")
        os.mkdir("sub")
        os.chdir("sub")
        self.assertEqual(graces.project(os.environ), 40)
        # A repository the environment names (a git hook's) is not the one this process stands in.
        os.chdir(self.tmp)
        self.assertIsNone(graces.project({**os.environ, "GIT_DIR": os.path.join(self.repo, ".git")}))

    def test_a_file_without_the_line_is_not_judged(self) -> None:
        for text in ("pin-flag --x\n", "no such directive\n", "requires-grammar 999\npin-flag --x\n", "# stop-grace 5\n", "x\0y\n"):
            with self.subTest(text=text):
                self.commit(text)
                self.assertIsNone(graces.project(os.environ))

    def test_a_file_with_the_line_is_refused_as_a_leg_refuses_it(self) -> None:
        for text, why in (("requires-grammar 8\nstop-grace soon\n", r"line 2 is not one the fleet reads \(stop-grace soon\)"),
                          ("requires-grammar 8\nstop-grace\n", r"line 2 is not one the fleet reads \(stop-grace\)"),
                          ("requires-grammar 8\nstop-grace 5\nbad line\n", r"line 3 is not one the fleet reads \(bad line\)"),
                          ("stop-grace 5\n", "open it with requires-grammar 8"),
                          ("requires-grammar 999\nstop-grace 5\n", "requires grammar 999"),
                          ("requires-grammar 8\nstop-grace 5\n#\0\n", "holds NUL bytes")):
            with self.subTest(text=text):
                self.commit(text)
                with self.assertRaisesRegex(ValueError, why):
                    graces.project(os.environ)

    def test_whatever_git_call_fails_the_file_is_refused_and_never_taken_for_absent(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        run, failed = graces.proc.run_tool, 0
        for nth in range(10):
            calls = 0

            def flaky(name: str, args: Any, **kwargs: Any) -> Any:
                nonlocal calls
                calls += 1
                return graces.proc.Completed(128, "", "fatal: input/output error") if calls == nth + 1 else run(name, args, **kwargs)

            with self.subTest(nth=nth), mock.patch.object(graces.proc, "run_tool", flaky):
                try:
                    self.assertEqual((graces.project(os.environ), calls), (40, nth))
                    break
                except ValueError as exc:
                    self.assertIn("input/output error", str(exc))
                    failed += 1
        self.assertEqual(failed, 4, "HEAD, the list, the one read of the content, the grammar")

    def test_a_head_git_cannot_read_is_no_branch_without_a_commit(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        ref = subprocess.run(["git", "symbolic-ref", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        def put(path: str, text: str) -> None:
            with open(os.path.join(".git", path), "w", encoding="utf-8") as f:
                f.write(text)

        with open(os.path.join(".git", ref), encoding="utf-8") as f:
            sha = f.read()
        for path, broken, whole in ((ref, "", sha), (ref, "a" * 40 + "\n", sha), ("HEAD", "junk\n", f"ref: {ref}\n")):
            with self.subTest(path=path, broken=broken):
                put(path, broken)
                with self.assertRaisesRegex(ValueError, "cannot (read HEAD of the checkout|list)"):
                    graces.project(os.environ)
                put(path, whole)
        self.assertEqual(graces.project(os.environ), 40)
        # A branch whose commit is known from packed-refs alone, with no file of its own, is no new one either.
        self.git("pack-refs", "--all")
        run = graces.proc.run_tool

        def lost(name: str, args: Any, **kwargs: Any) -> Any:
            return graces.proc.Completed(128, "", "") if "--verify" in args else run(name, args, **kwargs)

        with mock.patch.object(graces.proc, "run_tool", lost), self.assertRaisesRegex(ValueError, "cannot read HEAD of the checkout"):
            graces.project(os.environ)
        put("HEAD", "ref: refs/heads/new\n")
        self.assertIsNone(graces.project(os.environ))
        if os.geteuid():  # root reads it all the same
            heads = os.path.join(".git", "refs", "heads")
            os.chmod(heads, 0)
            self.addCleanup(os.chmod, os.path.join(self.repo, heads), 0o755)
            with self.assertRaisesRegex(ValueError, "cannot read HEAD of the checkout"):
                graces.project(os.environ)


class Settlement(Project):
    """THE SETTLEMENT, by the module and by bg-run.sh: one figure and source from one environment and one checkout."""

    # The project's file, FLEET_RUNNER_GRACE, FLEET_GRACE_SETTLED -> what the command finds in the two, None for a refusal.
    CASES: tuple[tuple[str | None, str, str, tuple[str, str] | None], ...] = (
        (None, "", "", ("", "default:10")),
        ("pin-flag --x\n", "", "", ("", "default:10")),
        (LINE, "", "", ("40", "line:40")),
        ("requires-grammar 8\nstop-grace 10\n", "", "", ("10", "line:10")),
        ("requires-grammar 8\nstop-grace 0010\n", "", "", ("10", "line:10")),
        (LINE, "7", "", ("7", "given:7")),
        (LINE, "40", "", ("40", "given:40")),
        (LINE, "0" * 4096 + "10", "", ("10", "given:10")),
        # What a layer around this one settled is used, and this checkout's own file is not read.
        (LINE, "", "default:10", ("", "default:10")),
        (LINE, "60", "line:60", ("60", "line:60")),
        (LINE, "", "line:60", ("60", "line:60")),
        (LINE, "60", "given:60", ("60", "given:60")),
        (LINE, "7", "line:60", ("7", "given:7")),
        (LINE, "10", "default:10", ("10", "given:10")),
        ("requires-grammar 8\nstop-grace soon\n", "", "line:60", ("60", "line:60")),
        # Refused, the variable hiding neither.
        ("requires-grammar 8\nstop-grace soon\n", "", "", None),
        ("requires-grammar 8\nstop-grace soon\n", "7", "", None),
        (LINE, "soon", "", None),
        (LINE, "soon", "line:60", None),
        *((LINE, "", word, None) for word in ("1", "line:", "line:x", "other:5", "line:5:5", ":5")),
    )

    def cases(self) -> Iterator[tuple[dict[str, str], tuple[str, str] | None]]:
        for text, given, settled, want in self.CASES:
            if text is not None:
                self.commit(text)
            with self.subTest(text=text, given=given[-9:], settled=settled):
                yield {graces.ENV: given, graces.SETTLED: settled}, want

    def commit(self, text: str) -> None:
        self.write(text)
        self.git("add", ".github")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def test_the_module_settles_and_hands_on(self) -> None:
        for env, want in self.cases():
            env = {**os.environ, **env}
            if want is None:
                self.assertRaises(ValueError, graces.settle, env)
                continue
            env.update(graces.handed(graces.settle(env)))
            self.assertEqual((env[graces.ENV], env[graces.SETTLED]), want)
            self.assertEqual(graces.handed(graces.settle(env)), {k: v for k, v in zip((graces.ENV, graces.SETTLED), want) if v},
                             "a layer inside settles on another figure or source")

    def test_bg_run_settles_alike_and_records_its_rung(self) -> None:
        for env, want in self.cases():
            parent = os.path.join(self.tmp, "runs")
            done = subprocess.run([BASH, BG_RUN, "spawn", parent, "--", "sh", "-c", f'echo "${graces.ENV} ${graces.SETTLED}"'],
                                  env={**os.environ, **env}, capture_output=True, text=True, timeout=60)
            if want is None:
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("nothing was allocated or run", done.stderr)
                continue
            self.assertEqual(done.returncode, 0, done.stderr)
            run = done.stdout.strip()
            subprocess.run([BASH, BG_RUN, "wait", run, "--within", "30"], env={**os.environ, "BG_RUN_POLL": "1"}, check=True, capture_output=True)
            with open(os.path.join(run, "log"), encoding="utf-8") as log, open(os.path.join(run, "pid"), encoding="utf-8") as pid:
                self.assertEqual(log.read(), " ".join(want) + "\n")
                self.assertEqual(pid.read().split("\n")[2], str(graces.seconds(graces.BG_RUN, {graces.ENV: want[0]})))

    def test_a_file_git_cannot_read_and_a_broken_head_are_refused_by_bg_run_too(self) -> None:
        self.commit(LINE)
        self.lose()
        parent = os.path.join(self.tmp, "none")
        for why in ("cannot read .github/fleet-leg at ", "cannot read HEAD of the checkout at "):
            with self.subTest(why=why):
                done = subprocess.run([BASH, BG_RUN, "spawn", parent, "--", "true"], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, os.path.exists(parent)), (2, False))
                self.assertIn(why, done.stderr)
            with open(os.path.join(".git", "HEAD"), "w", encoding="utf-8") as f:
                f.write("junk\n")

    def test_a_slot_and_a_hold_settle_for_their_command_before_they_take_anything(self) -> None:
        def source(*_args: object, **_kwargs: object) -> None:
            raise cli.Exit(9)

        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox"}, host="h")
        for env, want in self.cases():
            for verb, command in (("slot", slot.cmd_slot), ("hold", slot.cmd_hold)):
                found = ("", "")
                with mock.patch.dict(os.environ, env), mock.patch.object(slot, "registry_source", source), \
                        mock.patch.object(slot, "hold", source), self.assertRaises(cli.Exit) as raised:
                    try:
                        command(cfg, ["--", "true"])
                    finally:
                        found = os.environ[graces.ENV], os.environ[graces.SETTLED]
                if want is None:
                    self.assertEqual(raised.exception.rc, 2)
                    self.assertIn(f"execution {verb}: ", str(raised.exception))
                else:
                    self.assertEqual((raised.exception.rc, found), (9, want))

    def test_the_slots_queries_answer_over_a_malformed_line_and_a_batch_does_not(self) -> None:
        """ludics#2337: ``--holders``, ``--idle-leg`` and ``--probe`` stop nothing, so they settle no grace."""
        self.commit("requires-grammar 8\nstop-grace soon\n")
        state = os.path.join(self.tmp, "slots")
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": state}, host="h")
        os.makedirs(os.path.join(state, "testbox"))

        def ask(*args: str) -> tuple[int, str]:
            out = io.StringIO()
            with mock.patch.object(slot, "registry_source"), mock.patch.object(slot, "read_registry", return_value=[]), \
                    contextlib.redirect_stdout(out):
                return slot.cmd_slot(cfg, list(args)), out.getvalue()

        with open(os.path.join(state, "testbox", "slot.1"), "w", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            rc, out = ask("--holders")
        self.assertEqual((rc, json.loads(out)["slot"]), (0, 1))
        rc, out = ask("--idle-leg", self.tmp)
        self.assertEqual(rc, 0)
        self.assertIn("EXECUTION SLOT testbox: no standing leg of yours", out)
        self.assertEqual(ask("--probe"), (0, "EXECUTION SLOT PROBE testbox 1 1\n"))
        # The shell answers a probe but inside a measurement's hold, where it takes a failed one for no measurement.
        with open(os.path.join(state, "testbox", "measurement.lock"), "w", encoding="utf-8") as lock, \
                mock.patch.dict(os.environ, FLEET_MEASUREMENT_HELD="testbox m"):
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.assertEqual(ask("--probe"), (0, "EXECUTION SLOT PROBE testbox 1 1 measurement m\n"))
        for args in (["--", "true"], ["--bg", os.path.join(self.tmp, "runs"), "--", "true"]):
            with self.subTest(args=args), mock.patch.object(slot.os, "execv", side_effect=AssertionError("spawned")), \
                    mock.patch.object(slot, "take_slot", side_effect=AssertionError("took a slot")), \
                    self.assertRaises(cli.Exit) as raised:
                ask(*args)
            self.assertEqual(raised.exception.rc, 2)
            self.assertIn("execution slot: .github/fleet-leg", str(raised.exception))

    def test_only_a_figure_the_operator_gave_is_forwarded_to_a_far_side(self) -> None:
        for env, want in (({graces.ENV: "35"}, "35"), ({graces.ENV: ""}, ""), ({graces.ENV: "35", graces.SETTLED: "given:35"}, "35"),
                          ({graces.ENV: "35", graces.SETTLED: "line:35"}, ""), ({graces.ENV: "7", graces.SETTLED: "line:35"}, "7"),
                          ({graces.SETTLED: "default:10"}, "")):
            cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", "FLEET_BOXES": "hub far", **env}, host="h")
            with self.subTest(env=env):
                self.assertIn((graces.ENV, want), forwarded(cfg, "far"))
                # ...and a far side on this box, which inherits the caller's environment, drops the rest.
                kept = subprocess.run([BASH, "-c", HELPERS.partition("tmux_exe=")[0] + f'printf "%s" "${{{graces.ENV}:-}} ${{{graces.SETTLED}-unset}}"'],
                                      env={"PATH": os.environ["PATH"], "HOME": self.tmp, **env}, check=True, capture_output=True, text=True)
                self.assertEqual(kept.stdout, f"{want} unset")


class SlotGrace(unittest.TestCase):
    """The slot's wrapper hands group.run its rung's grace: WRAPPER's, or NESTED's for a nested batch."""

    def grace_of(self, nested: bool, env: dict[str, str]) -> float:
        seen: list[float] = []

        def run(*args: object, **kwargs: object) -> group.Outcome:
            grace = kwargs.get("grace")
            assert isinstance(grace, (int, float))
            seen.append(grace)
            return group.Exited(0)

        with mock.patch.dict(os.environ, env), mock.patch.object(slot.group, "run", run), \
                self.assertRaises(cli.Exit):
            slot.run_command("EXECUTION SLOT", "box", ["true"], None, "", 60, nested=nested)
        return seen[0]

    def test_a_top_level_wrapper_takes_the_wrapper_rung(self) -> None:
        self.assertEqual(self.grace_of(False, {graces.ENV: "35"}), 45)

    def test_a_nested_deadline_batch_takes_the_rung_inside_it(self) -> None:
        self.assertEqual(self.grace_of(True, {graces.ENV: "35"}), 40)

    def test_a_bad_input_is_refused_before_the_slot_takes_anything(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "testbox"}, host="h")
        self.enterContext(mock.patch.dict(os.environ, {graces.ENV: "soon"}))
        with mock.patch.object(slot, "registry_source", side_effect=AssertionError("reached the registry")), \
                self.assertRaises(cli.Exit) as raised:
            slot.cmd_slot(cfg, ["--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("execution slot: FLEET_RUNNER_GRACE must be a whole number", str(raised.exception))
        with self.assertRaises(cli.Exit) as raised:
            slot.cmd_hold(cfg, ["--", "true"])
        self.assertEqual(raised.exception.rc, 2)


class LegGrace(Project):
    ARGS = ("--request", "r", "--rev", "HEAD", "--checkout", "/c", "--worktree", "/w", "--", "true")

    def test_a_bad_input_is_refused_before_anything_reaches_the_box(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", graces.ENV: "soon"}, host="h")
        with mock.patch.object(leg.subprocess, "Popen", side_effect=AssertionError("started something")), \
                mock.patch.object(leg.subprocess, "run", side_effect=AssertionError("ran something")), \
                self.assertRaises(cli.Exit) as raised:
            leg.cmd_leg(cfg, list(self.ARGS))
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("execution leg: FLEET_RUNNER_GRACE must be a whole number", str(raised.exception))

    def test_a_leg_settles_where_it_is_started_before_it_reaches_the_box(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        for env, want in (({}, "line:40"), ({graces.ENV: "7"}, "given:7"), ({graces.SETTLED: "default:10"}, "default:10")):
            cfg = load_config(SCRIPT, {**os.environ, "FLEET_LOCAL_BOX": "hub", **env}, host="h")
            seen = mock.Mock(side_effect=cli.Exit(9))
            with self.subTest(env=env), mock.patch.object(leg, "replace", seen), self.assertRaises(cli.Exit):
                leg.cmd_leg(cfg, list(self.ARGS))
            self.assertEqual(seen.call_args.kwargs["env"][graces.SETTLED], want)

    def test_both_sides_of_a_leg_are_built_on_the_settled_input(self) -> None:
        for env, settled, rungs in (({}, "''", (25, 30)), ({graces.SETTLED: "line:40", graces.ENV: "40"}, "line:40", (55, 60))):
            cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", "FLEET_BOXES": "hub far", **env}, host="h")
            streamed = mock.Mock(return_value=0)
            record = {"request_id": "it", "state": "launching", "request": {"execution_host": "far", "kind": "correctness"}}
            with self.subTest(env=env), mock.patch.object(leg, "stream", streamed), \
                    contextlib.redirect_stdout(io.StringIO()), mock.patch.object(leg, "put_file", return_value=Done(0, "")):
                leg.run_leg(cfg, "it", record, [], ["t"], "far", "/h/co", "/h/wt", "origin", "main", "", "300")
                self.assertIn(f"grace_settled={settled}\n", streamed.call_args.args[1])
                told = streamed.call_args.kwargs
                command = shlex.split(told["stop"]("123")[0][-1])  # ssh's last word: bash -s -- <words>
                self.assertEqual(sent(command[command.index("--") + 1:])[0]["bound"], str(rungs[0]))
                self.assertEqual(told["stop_wait"], rungs[1])


class BgRunRung(Project):
    """bg-run.sh spells BG_RUN's rung in shell: what its start records is what the module derives."""

    def bg(self, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([BASH, BG_RUN, *args], env={**os.environ, **env, "BG_RUN_POLL": "1"}, capture_output=True, text=True, timeout=60)

    def recorded(self, env: dict[str, str]) -> str:
        spawned = self.bg(env, "spawn", os.path.join(self.tmp, "runs"), "--", "true")
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        self.assertTrue(self.bg({}, "wait", spawned.stdout.strip(), "--within", "30").stdout.startswith("rc=0"))
        with open(os.path.join(spawned.stdout.strip(), "pid"), encoding="utf-8") as pid:
            return pid.read().split("\n")[2]

    def test_the_recorded_stop_grace_is_the_modules_bg_run_rung(self) -> None:
        for env in ({}, {graces.ENV: "0"}, {graces.ENV: "37"}):
            with self.subTest(env=env):
                self.assertEqual(self.recorded(env), str(graces.seconds(graces.BG_RUN, env)))

    def test_a_repository_the_environment_names_is_not_the_one_it_reads(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        other = os.path.join(self.tmp, "other")
        subprocess.run(["git", "clone", "-q", self.repo, other], check=True)
        subprocess.run(["git", "-C", other, "rm", "-q", ".github/fleet-leg"], check=True)
        subprocess.run(["git", "-C", other, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c"], check=True)
        for name in GIT_REPO_VARS:  # which outrank the directory, where a hook exports them
            with self.subTest(name=name):
                self.assertEqual(self.recorded({name: os.path.join(other, ".git")}), "65")

    def git_shim(self, before: str, after: str) -> dict[str, str]:
        """An environment whose git counts its calls in ``$n`` and runs ``before`` and ``after`` around each."""
        real, shim, count = shutil.which("git"), os.path.join(self.tmp, "bin"), os.path.join(self.tmp, "calls")
        os.makedirs(shim, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(count)
        with open(os.path.join(shim, "git"), "w", encoding="utf-8") as f:
            f.write(f'#!{BASH}\necho x >> "{count}"; n=$(grep -c x "{count}")\n{before}\n"{real}" "$@"; rc=$?\n{after}\nexit $rc\n')
        os.chmod(f.name, 0o755)
        return {"PATH": shim + os.pathsep + os.environ["PATH"]}

    def test_a_git_call_that_fails_once_is_refused_whatever_the_next_would_say(self) -> None:
        for text in (LINE, "pin-flag --x\n"):
            self.commit(text)
            for nth in (1, 2, 3):
                with self.subTest(text=text, nth=nth):
                    parent = os.path.join(self.tmp, "once")
                    env = self.git_shim(f'[ "$n" != {nth} ] || {{ echo "fatal: input/output error" >&2; exit 128; }}', "")
                    done = self.bg(env, "spawn", parent, "--", "true")
                    self.assertEqual((done.returncode, os.path.exists(parent)), (2, False), done.stderr)
                    self.assertIn("cannot settle this project's stop grace: cannot ", done.stderr)

    def test_a_head_that_moves_during_the_lookup_is_read_at_one_commit(self) -> None:
        self.commit(LINE)
        old = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.commit("requires-grammar 8\nstop-grace 50\n")
        new = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.git("rm", "-q", ".github/fleet-leg")
        self.git("commit", "-q", "-m", "none")
        none = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        for start, moved, want in ((old, new, "65"), (old, none, "65"), (none, old, "35")):
            with self.subTest(start=start, moved=moved):
                self.git("update-ref", "HEAD", start)
                env = self.git_shim("", f'[ "$n" != 1 ] || "{shutil.which("git")}" update-ref HEAD {moved}')
                self.assertEqual(self.recorded(env), want)

    def test_with_no_working_python_a_spawn_and_a_start_refuse_unless_a_settlement_is_handed_to_them(self) -> None:
        os.chdir(self.tmp)  # outside a checkout, where there is no line to miss
        parent, broken = os.path.join(self.tmp, "nopy"), {"LUDICS_PY_CANDIDATES": os.path.join(self.tmp, "absent")}
        run = self.bg({}, "new", os.path.join(self.tmp, "made")).stdout.strip()
        for args in (("spawn", parent, "--", "true"), ("start", run, "--", "true")):
            with self.subTest(args=args):
                done = self.bg(broken, *args)
                self.assertEqual(done.returncode, 2)
                self.assertIn("no Python >= 3.12 found", done.stderr)
                self.assertRegex(done.stderr, "cannot settle this project's stop grace: .*/scripts/py failed, its reason above; ")
        self.assertEqual((os.path.exists(parent), os.path.exists(os.path.join(run, "pid"))), (False, False))
        self.assertEqual(self.recorded({**broken, graces.SETTLED: "default:10"}), "35")

    def test_the_run_has_the_figure_its_spawn_settled_though_head_has_moved(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        gate = os.path.join(self.tmp, "gate")  # bg-run.sh's seam: its start waits there, before its claim

        def move() -> None:
            for _ in range(100):
                if any(name.startswith("gate.") for name in os.listdir(self.tmp)):
                    break
                time.sleep(0.1)
            self.commit("requires-grammar 8\nstop-grace soon\n")
            open(gate, "w", encoding="utf-8").close()

        mover = threading.Thread(target=move)
        mover.start()
        self.assertEqual(self.recorded({"BG_RUN_CLAIM_GATE": gate}), "65")
        mover.join()

    def test_a_bad_input_is_refused_by_spawn_with_nothing_allocated(self) -> None:
        parent = os.path.join(self.tmp, "bad")
        done = self.bg({graces.ENV: "soon"}, "spawn", parent, "--", "true")
        self.assertEqual(done.returncode, 2)
        self.assertIn("FLEET_RUNNER_GRACE must be a whole number", done.stderr)
        self.assertFalse(os.path.exists(parent))


if __name__ == "__main__":
    unittest.main()

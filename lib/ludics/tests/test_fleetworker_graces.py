"""ludics.fleetworker.graces: THE GRACES (ludics#827), each stopping layer's TERM-to-KILL strictly
longer than the one inside it, from one input -- the ladder, its readers in the slot, the leg and
the transport, and bg-run.sh's shell spelling of its rung, run here and pinned to the module's."""

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import graces, group, leg, slot
from ludics.fleetworker.config import load_config
from ludics.fleetworker.farside import GIT_REPO_VARS
from ludics.fleetworker.transport import Done, forwarded

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
BG_RUN = os.path.join(ROOT, "issue-wave", "scripts", "bg-run.sh")
SCRIPT = os.path.join(ROOT, "issue-wave", "scripts", "fleet-worker.sh")
BASH = shutil.which("bash") or "bash"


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
        for name in (graces.ENV, "FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD"):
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
        self.assertEqual(graces.project({**os.environ}), "", "no commit")
        self.commit("requires-grammar 8\nstop-grace 40\n")
        self.assertEqual(graces.project({**os.environ}), "40")
        self.write("requires-grammar 8\nstop-grace 50\n")
        self.assertEqual(graces.project({**os.environ}), "40", "an uncommitted edit counted")
        # A repository the environment names (a git hook's) is not the one this process stands in.
        os.chdir(self.tmp)
        self.assertEqual(graces.project({**os.environ, "GIT_DIR": os.path.join(self.repo, ".git")}), "")

    def test_a_file_without_the_line_is_not_judged(self) -> None:
        for text in ("pin-flag --x\n", "no such directive\n", "requires-grammar 999\npin-flag --x\n", "# stop-grace 5\n", "x\0y\n"):
            with self.subTest(text=text):
                self.commit(text)
                self.assertEqual(graces.project({**os.environ}), "")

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
                    graces.project({**os.environ})


    def test_a_file_git_cannot_read_is_refused(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        self.lose()
        with self.assertRaisesRegex(ValueError, "cannot read .github/fleet-leg at "):
            graces.project({**os.environ})


class ProjectSlot(Project):
    """The slot and the hold settle the input before they take anything, for themselves and for their command."""

    def settle(self, *args: str) -> str:
        seen: list[str] = []

        def source(*_args: object, **_kwargs: object) -> None:
            seen.append(os.environ.get(graces.ENV, "unset"))
            raise cli.Exit(9)

        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox"}, host="h")
        with mock.patch.object(slot, "registry_source", source), mock.patch.object(slot, "hold", source), \
                self.assertRaises(cli.Exit) as raised:
            (slot.cmd_slot if args[0] == "slot" else slot.cmd_hold)(cfg, [*args[1:], "--", "true"])
        return seen[0] if seen else f"{raised.exception.rc}: {raised.exception}"

    def test_the_line_is_the_figure_of_the_wrapper_and_its_command(self) -> None:
        for verb in ("slot", "hold"):
            with self.subTest(verb=verb):
                os.environ.pop(graces.ENV, None)
                self.commit("pin-flag --x\n")
                self.assertEqual(self.settle(verb), "unset")
                self.commit("requires-grammar 8\nstop-grace 40\n")
                self.assertEqual(self.settle(verb), "40")
                self.assertEqual(graces.seconds(graces.WRAPPER, os.environ), 50)
                os.environ[graces.ENV] = "7"
                self.assertEqual(self.settle(verb), "7", "the variable does not win")

    def test_what_a_layer_around_it_settled_is_not_read_again(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 60\n")  # HEAD as it stands now, moved since bg-run.sh read it
        run = os.path.join(self.tmp, "run")
        os.mkdir(run)
        for rung, figure in (("35", "unset"), ("65", "40")):
            for name, text in (("cpid", f"{os.getpid()}\n"), ("pid", f"1\n2\n{rung}\n")):
                with open(os.path.join(run, name), "w", encoding="utf-8") as f:
                    f.write(text)
            for verb in ("slot", "hold"):
                with self.subTest(rung=rung, verb=verb), mock.patch.dict(os.environ, {"BG_RUN_DIR": run}):
                    self.assertEqual(self.settle(verb), figure)
        with mock.patch.dict(os.environ, {graces.SETTLED: "1"}):  # a leg's wrapper
            self.assertEqual(self.settle("slot"), "unset")
            self.assertNotIn(graces.SETTLED, os.environ)

    def test_a_refused_line_takes_nothing(self) -> None:
        self.commit("requires-grammar 8\nstop-grace soon\n")
        for verb, given in (("slot", ""), ("hold", ""), ("slot", "7"), ("hold", "7")):  # the variable hides no refusal
            with self.subTest(verb=verb, given=given), mock.patch.dict(os.environ, {graces.ENV: given}):
                said = self.settle(verb)
                self.assertIn(f"2: execution {verb}: .github/fleet-leg line 2 is not one the fleet reads", said.replace("fleet-worker.sh: ", ""))

    def test_inside_a_slot_or_a_hold_the_environment_alone_is_read(self) -> None:
        self.commit("requires-grammar 8\nstop-grace 40\n")
        for marker in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD"):
            with self.subTest(marker=marker), mock.patch.dict(os.environ, {marker: "x"}):
                slot.settle_grace("slot")
                self.assertNotIn(graces.ENV, os.environ)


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
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "testbox", graces.ENV: "soon"}, host="h")
        with mock.patch.object(slot, "registry_source", side_effect=AssertionError("reached the registry")), \
                self.assertRaises(cli.Exit) as raised:
            slot.cmd_slot(cfg, ["--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("execution slot: FLEET_RUNNER_GRACE must be a whole number", str(raised.exception))
        with self.assertRaises(cli.Exit) as raised:
            slot.cmd_hold(cfg, ["--", "true"])
        self.assertEqual(raised.exception.rc, 2)


class LegGrace(unittest.TestCase):
    def test_a_bad_input_is_refused_before_anything_reaches_the_box(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", graces.ENV: "soon"}, host="h")
        with mock.patch.object(leg.subprocess, "Popen", side_effect=AssertionError("started something")), \
                mock.patch.object(leg.subprocess, "run", side_effect=AssertionError("ran something")), \
                self.assertRaises(cli.Exit) as raised:
            leg.cmd_leg(cfg, ["--request", "r", "--rev", "HEAD", "--checkout", "/c", "--worktree", "/w", "--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("execution leg: FLEET_RUNNER_GRACE must be a whole number", str(raised.exception))

    def test_the_far_side_reads_the_callers_input(self) -> None:
        for value in ("35", ""):
            cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", "FLEET_BOXES": "hub far", graces.ENV: value}, host="h")
            with self.subTest(value=value):
                self.assertIn((graces.ENV, value), forwarded(cfg, "far"))


    def test_the_figure_the_far_side_reports_is_that_of_the_legs_two_rungs_and_bg_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for value, given, before in (("", "''", 30), ("7", "7", 27)):
                run = os.path.join(tmp, f"run-{given}")
                os.mkdir(run)
                with open(os.path.join(run, "cpid"), "w", encoding="utf-8") as f:
                    f.write(f"{os.getpid()}\n")
                cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", "FLEET_BOXES": "hub far", graces.ENV: value, "BG_RUN_DIR": run}, host="h")
                streamed = mock.Mock(return_value=0)
                record = {"request_id": "it", "state": "launching", "request": {"execution_host": "far", "kind": "correctness"}}
                with self.subTest(value=value), mock.patch.object(leg, "stream", streamed), \
                        contextlib.redirect_stdout(io.StringIO()), mock.patch.object(leg, "put_file", return_value=Done(0, "")):
                    leg.run_leg(cfg, "it", record, [], ["t"], "far", "/h/co", "/h/wt", "origin", "main", "", "300")
                    script = streamed.call_args.args[1]
                    self.assertIn(f"grace_given={given}\n", script)
                    self.assertTrue(script.endswith(leg.LEG_SETUP), "what starts the wrappers went out before the graces were settled")
                    self.assertIn('"${wrap[@]}" -- ', leg.LEG_RUNS)
                    self.assertNotIn('"${wrap[@]}" -- ', leg.LEG_SETUP)
                    told = streamed.call_args.kwargs
                    self.assertEqual(told["stop_wait"](), before)
                    with mock.patch.object(leg, "place_run_file", side_effect=OSError("No space left on device")):
                        self.assertRegex(told["settled"]("40"), r"^refuse 'cannot record the run.*No space left on device; nothing ran'\n$")
                    self.assertEqual(told["stop_wait"](), before)
                    self.assertEqual(told["settled"]("40"), leg.LEG_RUNS)
                    self.assertEqual(told["stop_wait"](), 60)
                    self.assertIn(" 55", " ".join(told["stop"]("123")[0]))
                    with open(os.path.join(run, "grace"), encoding="utf-8") as f:
                        self.assertEqual(f.read(), "65\n")
                    os.unlink(os.path.join(run, "grace"))
                    with open(os.path.join(run, "pid"), "w", encoding="utf-8") as f:
                        f.write("1\n2\n65\n")
                    self.assertEqual(told["settled"]("40"), leg.LEG_RUNS)
                    self.assertFalse(os.path.exists(os.path.join(run, "grace")), "written over a record that holds it")


class BgRunRung(Project):
    """bg-run.sh spells BG_RUN's rung in shell: what its start records is what the module derives."""

    def bg(self, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        full = {k: v for k, v in os.environ.items() if k != graces.ENV} | env | {"BG_RUN_POLL": "1"}
        return subprocess.run([BASH, BG_RUN, *args], env=full, capture_output=True, text=True, timeout=60)

    def test_the_recorded_stop_grace_is_the_modules_bg_run_rung(self) -> None:
        for env in ({}, {graces.ENV: "0"}, {graces.ENV: "37"}):
            with self.subTest(env=env):
                spawned = self.bg(env, "spawn", os.path.join(self.tmp, "runs"), "--", "true")
                self.assertEqual(spawned.returncode, 0, spawned.stderr)
                run = spawned.stdout.strip()
                self.assertTrue(self.bg({}, "wait", run, "--within", "30").stdout.startswith("rc=0"))
                with open(os.path.join(run, "pid"), encoding="utf-8") as pid:
                    lines = pid.read().split("\n")
                self.assertEqual(lines[2], str(graces.seconds(graces.BG_RUN, env)))

    def recorded(self, env: dict[str, str]) -> str:
        spawned = self.bg(env, "spawn", os.path.join(self.tmp, "runs"), "--", "true")
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        self.assertTrue(self.bg({}, "wait", spawned.stdout.strip(), "--within", "30").stdout.startswith("rc=0"))
        with open(os.path.join(spawned.stdout.strip(), "pid"), encoding="utf-8") as pid:
            return pid.read().split("\n")[2]

    def test_the_projects_line_is_recorded_and_the_variable_wins_over_it(self) -> None:
        self.commit("no such directive\n")
        self.assertEqual(self.recorded({}), "35")
        self.commit("requires-grammar 8\nstop-grace 40\n")
        self.assertEqual(self.recorded({}), "65")
        self.assertEqual(self.recorded({graces.ENV: "7"}), "32")
        for name in GIT_REPO_VARS:  # which outrank the directory, where a hook exports them
            with self.subTest(name=name):
                self.assertEqual(self.recorded({name: self.tmp}), "65")

    def test_a_refused_line_is_refused_by_spawn_with_nothing_allocated(self) -> None:
        parent = os.path.join(self.tmp, "bad")
        for lost, why in ((False, "line 2 is not one the fleet reads (stop-grace soon)"), (True, "cannot read .github/fleet-leg at ")):
            self.commit("requires-grammar 8\nstop-grace soon\n" + "#\n" * lost)
            if lost:
                self.lose()
            for given in ("", "7"):
                with self.subTest(lost=lost, given=given):
                    done = self.bg({graces.ENV: given}, "spawn", parent, "--", "true")
                    self.assertEqual(done.returncode, 2)
                    self.assertIn(why, done.stderr)
                    self.assertIn("nothing was allocated or run", done.stderr)
                    self.assertFalse(os.path.exists(parent))

    def test_the_start_has_the_figure_its_spawn_settled_though_head_has_moved(self) -> None:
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

    def test_a_stop_takes_the_grace_a_leg_wrote_before_the_record(self) -> None:
        run = self.bg({}, "spawn", os.path.join(self.tmp, "runs"), "--", "sh", "-c", "trap '' TERM; : > \"$BG_RUN_DIR/up\"; while :; do sleep 1; done")
        run_dir = run.stdout.strip()
        for _ in range(100):
            if os.path.exists(os.path.join(run_dir, "up")):
                break
            time.sleep(0.1)
        # Written once the TERM is sent: the leg may have taken its figure while the stop read the run.
        writer = threading.Thread(target=self.write_grace, args=(run_dir,))
        writer.start()
        self.addCleanup(writer.join)
        self.assertIn("(TERM, then KILL after 1 s)", self.bg({}, "stop", run_dir).stdout)

    def write_grace(self, run_dir: str) -> None:
        for _ in range(100):
            if os.path.exists(os.path.join(run_dir, "stopped")):
                break
            time.sleep(0.1)
        time.sleep(0.5)
        with open(os.path.join(run_dir, "grace.new"), "w", encoding="utf-8") as f:
            f.write("1\n")
        os.rename(os.path.join(run_dir, "grace.new"), os.path.join(run_dir, "grace"))

    def test_a_bad_input_is_refused_by_spawn_with_nothing_allocated(self) -> None:
        parent = os.path.join(self.tmp, "bad")
        done = self.bg({graces.ENV: "soon"}, "spawn", parent, "--", "true")
        self.assertEqual(done.returncode, 2)
        self.assertIn("FLEET_RUNNER_GRACE must be a whole number", done.stderr)
        self.assertFalse(os.path.exists(parent))


if __name__ == "__main__":
    unittest.main()

"""ludics.fleetworker.farside's TURN_LOCK (ludics#1789): the lock every process of a gemini turn
inherits, and THE RULE a resume after --interrupt or --kill asks of it. Real processes; the CLI stop is
test-fleet-worker.sh's *gemini workers*. The module's name puts it in the last python-unit shard, not
in test_fleetworker_workers's, which is near its watchdog."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import farside


class TurnLock(unittest.TestCase):
    NO_NAPS = 'sleep() { [ "$1" = 0.5 ] || command sleep "$1"; }\n'  # turn_clear's alone

    def setUp(self) -> None:
        # The record under a name that reads as a glob, through a symlink: both as a state path may be.
        top = os.path.realpath(tempfile.mkdtemp(prefix="ludics-turn-lock."))
        self.addCleanup(shutil.rmtree, top)
        os.mkdir(os.path.join(top, "st[1]"))
        self.neighbour = os.path.join(top, "st1")
        os.mkdir(self.neighbour)
        self.dir = os.path.join(top, "state")
        os.symlink("st[1]", self.dir)
        self.lock, self.marker = os.path.join(self.dir, "turn.lock"), os.path.join(self.dir, "interrupted")

    def far(self, script: str) -> subprocess.CompletedProcess[str]:
        facts = f"STATE=/none\nBOX=far\nname=w\nTMUX_SOCKET=x\nFEEDER_WAIT=1\nd={shlex.quote(self.dir)}\n"
        return subprocess.run(["/bin/bash", "-s"], input=facts + farside.HELPERS + farside.TURN_LOCK + script, text=True,
                              capture_output=True, check=False, timeout=60)

    def clear(self, naps: str = NO_NAPS) -> tuple[int, str]:
        done = self.far(naps + "turn_clear\n")
        return done.returncode, done.stdout

    def run_sh(self, agy: str) -> tuple[str, dict[str, str]]:
        """The run.sh of one turn, ``agy`` the text of its CLI, and the environment to run it in."""
        os.makedirs(os.path.join(self.dir, "bin"), exist_ok=True)
        with open(os.path.join(self.dir, "bin", "agy"), "w") as f:
            f.write("#!/bin/bash\n" + agy)
        os.chmod(f.name, 0o755)
        open(os.path.join(self.dir, "in"), "w").close()
        run = self.far('agy_run "$d" "$d" "$d/in"\n').stdout
        return run, {**os.environ, "PATH": f"{self.dir}/bin:{os.environ['PATH']}"}

    def turn(self, agy: str) -> subprocess.CompletedProcess[str]:
        """One turn, run to its end."""
        run, env = self.run_sh(agy)
        return subprocess.run(["/bin/bash", "-c", run], env=env, text=True, capture_output=True, check=False, timeout=60)

    def exit(self) -> str:
        with open(os.path.join(self.dir, "exit")) as f:
            return f.read().strip()

    def test_only_a_gemini_stop_marks_the_record(self) -> None:
        for kind, kill in (("claude", 1), ("codex", 1), ("gemini", 0)):
            self.assertEqual(self.far(f"kind={kind} kill={kill} turn_mark\n").returncode, 0)
            self.assertFalse(os.path.lexists(self.marker))
        mark = "kind=gemini kill=1 turn_mark\n"
        self.assertEqual(self.far(mark).returncode, 0)
        before = os.stat(self.marker)
        self.assertEqual(self.far(mark).returncode, 0)
        self.assertTrue(os.path.samestat(before, os.stat(self.marker)))

    def test_a_stop_cannot_follow_a_marker_link(self) -> None:
        os.symlink(self.lock, self.marker)
        done = self.far("kind=gemini kill=1 turn_mark\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("nothing was stopped", done.stdout)
        self.assertFalse(os.path.exists(self.lock))

    def test_a_resume_is_clear_only_when_the_lock_is_free(self) -> None:
        # agy has ended; what it detached twice over, under no run of any kind, holds the lock.
        self.turn("perl -MPOSIX -e 'fork and exit; POSIX::setsid(); exec @ARGV' sleep 300\n")
        self.assertEqual(self.exit(), "0")
        with open(os.path.join(self.neighbour, "turn.lock"), "w") as other:  # what the path as a glob would match
            near = subprocess.Popen(["/bin/bash", "-c", f"exec 7>&{other.fileno()}; exec sleep 300"], pass_fds=(other.fileno(),))
        self.addCleanup(near.wait)
        self.addCleanup(near.kill)
        self.assertEqual(self.clear(), (0, ""), "no interrupt: an ended turn's own run holds nothing")
        open(self.marker, "w").close()
        holder = ""
        for _ in range(2):
            rc, said = self.clear()
            self.assertEqual(rc, 1)
            found = re.search(r"^UNSTICK REFUSED far/w: .* something it started still runs: pid ([0-9]+) \(sleep 300\) -- .*: rm (.*)$", said)
            assert found is not None, said
            self.assertEqual(found.group(2), self.marker)
            self.assertNotIn("; pid ", said, "the one holder")
            holder = found.group(1)
        subprocess.run(["kill", holder], check=True)
        self.assertEqual(self.clear(naps=""), (0, ""))
        self.assertEqual((os.path.exists(self.marker), os.path.exists(self.lock)), (False, True))

    def test_a_lock_that_does_not_answer_refuses(self) -> None:
        open(self.marker, "w").close()
        rc, said = self.clear()
        self.assertEqual(rc, 1)
        self.assertIn(f"cannot be told: {self.lock} cannot be opened: No such file or directory -- ", said)
        open(self.lock, "w").close()
        os.chmod(self.lock, 0)
        self.assertIn("cannot be opened: Permission denied -- ", self.clear()[1])
        os.chmod(self.lock, 0o644)
        self.assertIn(f"{self.lock} cannot be tested -- ", self.clear("perl() { return 127; }\n")[1])
        self.assertTrue(os.path.exists(self.marker))
        self.assertEqual(self.clear(), (0, ""))

    def test_a_marker_that_cannot_be_looked_up_or_removed_refuses(self) -> None:
        open(self.marker, "w").close()
        open(self.lock, "w").close()
        self.addCleanup(os.chmod, self.dir, 0o755)
        os.chmod(self.dir, 0)
        rc, said = self.clear()
        self.assertEqual((rc, f"cannot be told: {self.marker} cannot be looked up: Permission denied -- " in said), (1, True), said)
        os.chmod(self.dir, 0o555)
        rc, said = self.clear()
        self.assertEqual((rc, f"nothing holds {self.lock}, but {self.marker} cannot be removed: Permission denied -- " in said), (1, True), said)
        os.chmod(self.dir, 0o755)
        self.assertEqual(self.clear(), (0, ""))
        self.assertFalse(os.path.exists(self.marker))

    def test_holders_that_cannot_be_listed_still_refuse(self) -> None:
        self.turn("perl -MPOSIX -e 'fork and exit; POSIX::setsid(); exec @ARGV' sleep 2\n")
        open(self.marker, "w").close()
        rc, said = self.clear(self.NO_NAPS + "lock_holders() { :; }\n")
        self.assertEqual((rc, f"its processes could not be listed, but they hold {self.lock} -- " in said), (1, True), said)

    def test_only_a_listed_holder_below_the_cli_is_signalled(self) -> None:
        # The CLI has a tool command, one that closed the descriptor, and a detached one out of its tree.
        pids = os.path.join(self.dir, "pids")
        run, env = self.run_sh("sleep 300 & a=$!; sleep 301 7>&- & b=$!\n"
                               "c=$(perl -MPOSIX -e '$p = fork and do { print $p; exit }; POSIX::setsid(); open STDOUT, q(>/dev/null); exec @ARGV' sleep 302)\n"
                               f"echo $$ $a $b $c > {shlex.quote(pids)}.new; mv {shlex.quote(pids)}.new {shlex.quote(pids)}; wait\n")
        with subprocess.Popen(["/bin/bash", "-c", run], env=env) as pane:
            for _ in range(100):
                if os.path.exists(pids):
                    break
                time.sleep(0.1)
            with open(pids) as f:
                cli, tool, closed, detached = f.read().split()
            try:
                stop = f"tm() {{ echo {pane.pid}; }}\n"
                self.assertEqual(self.far(stop + "lock_pids() { return 1; }\nturn_stop\n").stdout, "", "no holder listed")
                self.assertEqual(self.far("tm() { printf '%s\\n' 1 2; }\nturn_stop\n").stdout, "", "two panes")
                os.rename(self.lock, self.lock + ".mine")
                open(self.lock, "w").close()
                self.assertEqual(self.far(stop + "turn_stop\n").stdout, "", "a pane of a worker that holds another record's lock")
                os.rename(self.lock + ".mine", self.lock)
                self.assertEqual(self.far(stop + "turn_stop\n").stdout, f"INTERRUPT STOPPING far/w pid {tool}: sleep 300\n")
            finally:
                subprocess.run(["kill", "-9", cli, tool, closed, detached], stderr=subprocess.DEVNULL, check=False)

    def test_a_turn_that_cannot_take_its_lock_does_not_start(self) -> None:
        os.mkdir(self.lock)
        self.turn(f"touch {shlex.quote(self.dir)}/ran\n")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "ran")))
        self.assertEqual(self.exit(), "96")

    def test_a_slots_batch_inherits_the_lock(self) -> None:
        # `execution slot` starts its batch through group.run.
        code = "import sys; from ludics.fleetworker import group; group.run(sys.argv[1:], None, 'x', print)"
        self.turn(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)} sh -c 'echo held >&7'\n")
        with open(self.lock) as f:
            self.assertEqual(f.read(), "held\n")


if __name__ == "__main__":
    unittest.main()

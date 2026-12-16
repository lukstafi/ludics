"""ludics.fleetworker.farside's TURN_LOCK (ludics#1789): the lock every process of a gemini turn
inherits, and THE RULE a resume after an interrupt asks of it. Real processes; the interrupt itself is
test-fleet-worker.sh's *gemini workers*. The module's name puts it in the last python-unit shard, not
in test_fleetworker_workers's, which is near its watchdog."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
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

    def turn(self, agy: str) -> subprocess.CompletedProcess[str]:
        """The run.sh of one turn, ``agy`` the text of its CLI."""
        os.makedirs(os.path.join(self.dir, "bin"), exist_ok=True)
        with open(os.path.join(self.dir, "bin", "agy"), "w") as f:
            f.write("#!/bin/bash\n" + agy)
        os.chmod(f.name, 0o755)
        open(os.path.join(self.dir, "in"), "w").close()
        run = self.far('agy_run "$d" "$d" "$d/in"\n').stdout
        return subprocess.run(["/bin/bash", "-c", run], env={**os.environ, "PATH": f"{self.dir}/bin:{os.environ['PATH']}"},
                              text=True, capture_output=True, check=False, timeout=60)

    def exit(self) -> str:
        with open(os.path.join(self.dir, "exit")) as f:
            return f.read().strip()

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

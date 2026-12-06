"""proc.run_tool's bound with a descendant that escapes the kill and keeps writing (ludics#1550).

Its own module, since ``test_proc`` imports the fake-tool harness, which is POSIX-only: this one
runs under Git Bash too (windows-git-bash.yml), where the escaped descendant is real -- an MSYS
background job that ``taskkill /T`` does not reach, still writing for half a minute after each
timeout. On POSIX the process group kill takes it, so there the case shows the bound and that
nothing is left reading.
"""

import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ludics import proc

# A background job that writes a first record, then lines as fast as it can while the sentinel file
# $1 is there, then a sleep: a writer that is writing at the moment the capture is read. The job
# EXECS its writer: under Git Bash an exec'd program leaves the Windows process tree that
# taskkill /T walks (a writer loop in the subshell itself stays in it, and is killed). The case
# ends a surviving writer by removing the sentinel, never by a signal to a pid that may since name
# another process.
TOOL = """#!/bin/sh
(exec perl -e '$| = 1; print "first\\n"; for (1 .. 5000000) { last unless -e $ARGV[0]; print "x\\n" }' "$1") &
exec sleep 60
"""


class Bound(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="ludics-bound-test."))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tool = self.dir / "never-answers"
        with open(self.tool, "w", encoding="utf-8", newline="\n") as f:
            f.write(TOOL)
        self.tool.chmod(0o755)
        self.sentinel = self.dir / "writers-live"
        self.sentinel.write_text("")
        # Runs before the directory's removal (cleanups go last-in first-out): the writers stop.
        self.addCleanup(self.sentinel.unlink, True)

    def test_repeated_timeouts_return_in_bound_and_leave_nothing_reading(self) -> None:
        threads = threading.active_count()
        for _ in range(3):
            began = time.monotonic()
            done = proc.run_tool(str(self.tool), [str(self.sentinel)], stdin=subprocess.DEVNULL, timeout=2)
            self.assertLess(time.monotonic() - began, 15, done)
            self.assertEqual(done.rc, 124, done)
            self.assertTrue(done.stderr.endswith("no answer in 2s\n"), done.stderr)
            # What was written by the deadline, from its first byte: under Windows the escaped
            # writer is still writing through a handle that shares the capture's file position.
            self.assertTrue(done.stdout.startswith("first\nx\n"), done.stdout[:40])
            self.assertEqual(set(done.stdout.splitlines()[1:]), {"x"}, done.stdout[:200])
            # Under Windows communicate's reader threads would still be reading the escaped
            # writer's pipes here, and each timeout would leave two more.
            self.assertEqual(threading.active_count(), threads)

    def test_a_tool_that_answers_in_time_is_read_whole(self) -> None:
        tool = self.dir / "answers"
        with open(tool, "w", encoding="utf-8", newline="\n") as f:
            f.write('#!/bin/sh\nprintf \'out %s\\n\' "$1"; cat; echo err >&2; exit 3\n')
        tool.chmod(0o755)
        done = proc.run_tool(str(tool), ["a b"], stdin=b"fed\n", timeout=30)
        self.assertEqual(done, proc.Completed(3, "out a b\nfed\n", "err\n"))


if __name__ == "__main__":
    unittest.main()

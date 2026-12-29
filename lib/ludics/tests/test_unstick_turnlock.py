"""ludics.fleetworker.farside's TURN_LOCK (ludics#1789): the lock every process of a gemini turn
inherits, THE CODEX and THE CLAUDE SIGNS (ludics#1927, #2119), THE RULE a resume after --interrupt or --kill asks of them, and
THE CRASH (ludics#2185), which asks it of a plain resume. Real processes; the CLI stop is
test-fleet-worker.sh's *gemini workers*. The module's name puts it in the last python-unit shard, not
in test_fleetworker_workers's, which is near its watchdog."""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import farside


class TurnLock(unittest.TestCase):
    NO_NAPS = 'sleep() { [ "${FUNCNAME[2]:-}" = turn_clear ] || command sleep "$1"; }\n'  # turn_clear's alone, through nap

    def setUp(self) -> None:
        # The record under a name that reads as a glob, through a symlink: both as a state path may be.
        top = os.path.realpath(tempfile.mkdtemp(prefix="ludics-turn-lock."))
        self.addCleanup(shutil.rmtree, top)
        os.mkdir(os.path.join(top, "st[1]"))
        self.neighbour = os.path.join(top, "st1")
        os.mkdir(self.neighbour)
        self.dir = os.path.join(top, "state")
        os.symlink("st[1]", self.dir)
        self.sid = str(uuid.uuid4())  # the signs are read over the whole box, another run of this module included
        self.lock, self.marker = os.path.join(self.dir, "turn.lock"), os.path.join(self.dir, "interrupted")

    def far(self, script: str) -> subprocess.CompletedProcess[str]:
        facts = f"STATE=/none\nBOX=far\nname=w\nkind=gemini\nkill=0\nTMUX_SOCKET=x\nFEEDER_WAIT=1\nd={shlex.quote(self.dir)}\n"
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

    def test_only_a_stop_marks_the_record(self) -> None:
        for kind, kill in (("claude", 0), ("codex", 0), ("gemini", 0)):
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

    def codex(self, script: str, cli: str = "no such cli") -> tuple[int, str]:
        """``script`` for a stopped codex worker of session ``self.sid`` whose CLI's command line is ``cli``."""
        return self.stopped("codex", script, cli)

    def stopped(self, kind: str, script: str, cli: str = "no such cli") -> tuple[int, str]:
        done = self.far(f"kind={kind} kill=1 sid={self.sid}\nlive_pat() {{ printf '%s' {shlex.quote(cli)}; }}\n" + self.NO_NAPS + script)
        return done.returncode, done.stdout

    # Python, not sleep: macOS shows no environment of a program it ships.
    NAP = (sys.executable, "-c", "import time; time.sleep(300)")

    def sleeper(self, *argv: str, **env: str) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(argv, env={**os.environ, **env})
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def group(self, *argv: str, cwd: str | None = None, **env: str) -> subprocess.Popen[bytes]:
        """A ``sleeper`` that leads a process group, for one whose children must end with it."""
        def end() -> None:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()

        proc = subprocess.Popen(argv, env={**os.environ, **env}, cwd=cwd, start_new_session=True)
        self.addCleanup(end)
        return proc

    def test_a_codex_tool_listed_before_the_stop_refuses_until_it_ends(self) -> None:
        # Below a CLI, with neither variable in its environment.
        cli = subprocess.Popen(["/bin/bash", "-c", "sleep 300 & echo $!; wait", self.dir], stdout=subprocess.PIPE, text=True)
        assert cli.stdout is not None
        tool = cli.stdout.readline().strip()
        try:
            self.assertEqual(self.codex("turn_mark\n", self.dir.replace("[", ".")), (0, ""))
        finally:
            cli.kill()
            cli.wait()
            cli.stdout.close()
        try:
            for _ in range(2):  # a later unstick, in a shell of another zone, reads the same listing
                rc, said = self.codex("export TZ=Asia/Tokyo\nturn_clear\n")
                self.assertEqual((rc, f"something it started still runs: pid {tool} (sleep 300) -- " in said), (1, True), said)
        finally:
            subprocess.run(["kill", tool], check=True)
        self.assertEqual(self.codex("unset -f sleep\nturn_clear\n"), (0, ""))
        self.assertFalse(os.path.exists(self.marker))

    def test_a_reused_pid_is_no_tool_of_the_turn(self) -> None:
        other = self.sleeper("sleep", "300")
        with open(self.marker, "w") as f:
            f.write(f"{other.pid} Thu Jan 1 00:00:00 1970\n{other.pid} 1\n")
        self.assertEqual(self.codex("turn_clear\n"), (0, ""))

    def test_a_listed_tool_that_ended_unreaped_is_not_running(self) -> None:
        tool = self.sleeper(*self.NAP, self.dir)
        self.assertEqual(self.codex("turn_mark\n", self.dir), (0, ""))
        self.assertEqual(self.codex("turn_clear\n")[0], 1)
        tool.kill()
        self.assertEqual(self.codex("unset -f sleep\nturn_clear\n"), (0, ""))

    def test_a_process_that_carries_the_workers_session_refuses(self) -> None:
        self.sleeper(*self.NAP, CODEX_SESSION_ID=self.sid + "0", CODEX_THREAD_ID=self.sid + "0")
        for carried in ({"CODEX_THREAD_ID": self.sid}, {"CODEX_SESSION_ID": self.sid, "CODEX_THREAD_ID": "a sub-agent's"}):
            tool = self.sleeper(*self.NAP, **carried)
            self.assertEqual(self.codex("turn_clear\n"), (0, ""), "no stop marked: nothing is asked")
            self.assertEqual(self.codex("turn_mark\n"), (0, ""))
            rc, said = self.codex("turn_clear\n")
            self.assertEqual((rc, f"still runs: pid {tool.pid} (" in said, "; pid " in said), (1, True, False), said)
            tool.kill()
            tool.wait()
            self.assertEqual(self.codex("turn_clear\n"), (0, ""))

    def test_a_kinds_session_is_read_under_its_own_name(self) -> None:
        for kind, name, other in (("claude", "CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID"), ("codex", "CODEX_SESSION_ID", "CLAUDE_CODE_SESSION_ID")):
            with self.subTest(kind=kind):
                neighbour = self.sleeper(*self.NAP, **{other: self.sid, name: self.sid + "0"})
                self.assertEqual(self.stopped(kind, "turn_mark\nturn_clear\n"), (0, ""))
                tool = self.sleeper(*self.NAP, **{name: self.sid})
                self.assertEqual(self.stopped(kind, "turn_mark\n"), (0, ""))
                rc, said = self.stopped(kind, "turn_clear\n")
                self.assertEqual((rc, f"still runs: pid {tool.pid} (" in said, "; pid " in said), (1, True, False), said)
                for proc in (tool, neighbour):
                    proc.kill()
                    proc.wait()
                self.assertEqual(self.stopped(kind, "turn_clear\n"), (0, ""))

    BG_RUN = os.path.join(os.path.dirname(farside.__file__), "../../../issue-wave/scripts/bg-run.sh")

    def bg_run(self, *how: str, **env: str) -> str:
        """A live `bg-run.sh` run started with ``env``, by default a tool command's of session ``self.sid``: its directory."""
        env = env or {"CLAUDE_CODE_SESSION_ID": self.sid, "CODEX_SESSION_ID": self.sid}
        done = subprocess.run(["/bin/bash", self.BG_RUN, "spawn", os.path.join(self.dir, "its runs"), "--", *how],
                              env={**os.environ, **env},
                              text=True, capture_output=True, check=True, timeout=60)
        run = done.stdout.strip()
        self.addCleanup(subprocess.run, ["/bin/bash", self.BG_RUN, "stop", run], capture_output=True, check=False, timeout=60)
        for _ in range(100):
            if os.path.exists(os.path.join(run, "cpid")):
                break
            time.sleep(0.1)
        return run

    def pid_of(self, run: str, file: str) -> int:
        with open(os.path.join(run, file)) as f:
            return int(f.readline())

    def test_a_claude_workers_own_run_is_no_tool_of_the_turn(self) -> None:
        run = self.bg_run("/bin/sh", "-c", '"$@" & wait', "sh", *self.NAP)
        wrapper = self.pid_of(run, "pid")
        listed = "turn_mark\n", re.escape(os.path.basename(self.dir) + "/its runs/run-")  # as a run still below the CLI is
        self.assertEqual(self.stopped("claude", *listed), (0, ""))
        with open(self.marker) as f:
            self.assertIn(f"{wrapper} ", f.read())
        self.assertEqual(self.stopped("claude", "turn_clear\n"), (0, ""))
        # Beside it a tool still refuses, named alone.
        tool = self.sleeper(*self.NAP, CLAUDE_CODE_SESSION_ID=self.sid)
        self.assertEqual(self.stopped("claude", *listed), (0, ""))
        rc, said = self.stopped("claude", "turn_clear\n")
        self.assertEqual((rc, f"still runs: pid {tool.pid} (" in said, "; pid " in said), (1, True, False), said)
        rc, said = self.stopped("codex", "turn_clear\n")
        self.assertEqual((rc, f"pid {wrapper} (" in said), (1, True), said)  # a codex turn's run is asked for (#1927)

    def test_a_run_the_unstick_is_below_hides_no_tool(self) -> None:
        ask, said_at = os.path.join(self.dir, "ask"), os.path.join(self.dir, "said")
        with open(ask, "w") as f:
            f.write(f"kind=claude kill=1 sid={self.sid} STATE=/none BOX=far name=w TMUX_SOCKET=x d={shlex.quote(self.dir)}\n"
                    + farside.HELPERS + farside.TURN_LOCK + "live_pat() { printf 'no such cli'; }\n" + self.NO_NAPS + "turn_mark\nturn_clear\n")
        self.bg_run("/bin/sh", "-c", 'at=$1 ask=$2; shift 2; "$@" & /bin/bash "$ask" > "$at.new"; echo "tool $!" >> "$at.new"; mv "$at.new" "$at"; wait',
                    "sh", said_at, ask, "env", f"CLAUDE_CODE_SESSION_ID={self.sid}", *self.NAP, CLAUDE_CODE_SESSION_ID="the caller's")
        for _ in range(300):
            if os.path.exists(said_at):
                break
            time.sleep(0.1)
        with open(said_at) as f:
            said = f.read()
        self.assertIn(f"still runs: pid {said.split()[-1]} (", said)

    def test_a_run_no_live_wrapper_holds_is_a_tool(self) -> None:
        run = self.bg_run(*self.NAP)
        wrapper, command = self.pid_of(run, "pid"), self.pid_of(run, "cpid")
        self.assertEqual(self.stopped("claude", "turn_mark\n"), (0, ""))
        with self.subTest("a command line that the run's record does not name"):
            fifo = os.path.join(self.dir, "fifo")  # a reader of it would never return, so one is let go, and told
            os.mkdir(fifo)
            os.mkfifo(os.path.join(fifo, "pid"))
            read, done = threading.Event(), threading.Event()

            def let_go() -> None:
                while not done.wait(0.05):
                    try:
                        os.close(os.open(os.path.join(fifo, "pid"), os.O_WRONLY | os.O_NONBLOCK))
                        read.set()
                    except OSError:  # ENXIO: nobody reads it
                        pass

            watcher = threading.Thread(target=let_go)
            watcher.start()
            self.addCleanup(watcher.join)
            self.addCleanup(done.set)
            for where in (run, fifo):
                like = self.sleeper(*self.NAP, "bg-run.sh", "start", where, "--", "x", CLAUDE_CODE_SESSION_ID=self.sid)
                rc, said = self.stopped("claude", "turn_clear\n")
                self.assertEqual((rc, f"still runs: pid {like.pid} (" in said, "; pid " in said), (1, True, False), said)
                like.kill()
                like.wait()
            self.assertFalse(read.is_set(), "the FIFO was opened")
        record = os.path.join(run, "pid")
        with open(record) as f:
            was = f.read()
        with self.subTest("a record of the pid's earlier process"):
            with open(record, "w") as f:
                f.write(f"{wrapper}\n1\n10\n")
            rc, said = self.stopped("claude", "turn_clear\n")
            self.assertEqual((rc, f"pid {command} (" in said), (1, True), said)
        with open(record, "w") as f:
            f.write(was)
        with self.subTest("a wrapper killed alone"):
            os.kill(wrapper, signal.SIGKILL)
            rc, said = self.stopped("claude", "turn_clear\n")
            self.assertEqual((rc, f"still runs: pid {command} (" in said), (1, True), said)
            os.kill(command, signal.SIGKILL)
        self.assertEqual(self.stopped("claude", "unset -f sleep\nturn_clear\n"), (0, ""))

    SESSION = {"claude": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_SESSION_ID"}
    STARTED, ENDED = '{"type":"turn.started"}', '{"type":"turn.completed"}'
    INIT, RESULT = '{"type":"system","subtype":"init"}', '{"type":"result","is_error":false}'
    TASKS = '{"type":"system","subtype":"background_tasks_changed","tasks":[{"task_id":"b1"}]}'
    OPEN = {"claude": (RESULT, INIT, '{"type":"assistant"}'), "codex": (ENDED, STARTED, '{"type":"item.started"}')}

    def record(self, *events: str, **meta: str) -> None:
        with open(os.path.join(self.dir, "stream.jsonl"), "w") as f:
            f.write("".join(e + "\n" for e in events))
        with open(os.path.join(self.dir, "meta"), "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in ({"resumes": "3", "turn_offset": "0", "proc_offset": "0"} | meta).items() if v))

    def resumed(self, kind: str, before: str = "", kill: int = 0) -> tuple[int, str]:
        """What a plain resume asks of a ``kind`` worker whose CLI is gone, off its ``record``."""
        return self.stopped(kind, f"{before}\nWORKERS={shlex.quote(os.path.dirname(self.dir))} name=state kill={kill}\nturn_mark\nturn_crash\nturn_clear\n")

    def test_a_crashed_workers_plain_resume_waits_for_its_tool(self) -> None:
        for kind, sign in self.SESSION.items():
            with self.subTest(kind=kind):
                self.record(*self.OPEN[kind])
                tool = self.sleeper(*self.NAP, **{sign: self.sid})
                for _ in range(2):
                    rc, said = self.resumed(kind)
                    self.assertRegex(said, rf"^UNSTICK REFUSED far/state: its CLI ended without finishing its turn, and something that turn started still runs: pid {tool.pid} \(.*"
                                           rf"\(still running: pids {tool.pid}\); .*: rm {re.escape(self.marker)}\n$")
                    self.assertEqual((rc, said.count("\n")), (1, 1))
                tool.kill()
                tool.wait()
                self.assertEqual(self.resumed(kind), (0, ""))
                self.assertFalse(os.path.exists(self.marker))

    def test_a_turn_not_shown_open_asks_nothing(self) -> None:
        for kind, sign in self.SESSION.items():
            self.sleeper(*self.NAP, **{sign: self.sid})  # what the worker left running on purpose
        no_scan = "turn_procs() { echo SCANNED; }"
        failed = '{"type":"turn.failed"}'
        for kind, what, events, meta in (
            ("codex", "completed", (self.STARTED, self.ENDED), {}),
            ("codex", "failed", (self.STARTED, '{"type":"error"}', failed), {}),
            ("codex", "no turn event", ('{"type":"thread.started"}',), {}),
            ("codex", "open before the offset alone", (self.STARTED, '{"type":"thread.started"}'), {"turn_offset": "1"}),
            ("codex", "no offset", (self.STARTED,), {"turn_offset": ""}),
            ("claude", "ended", (self.INIT, self.RESULT), {}),
            ("claude", "ended in an error", (self.INIT, '{"type":"result","is_error":true}'), {}),
            ("claude", "ended with tasks listed", (self.INIT, self.TASKS, self.RESULT), {}),
            ("claude", "no turn event", (), {}),
            ("claude", "no offset", (self.INIT,), {"proc_offset": ""}),
            ("gemini", "ended", ('{"event":"init"}', '{"event":"result"}'), {}),
            ("gemini", "open", ('{"event":"init"}',), {}),
        ):
            with self.subTest(kind=kind, what=what):
                self.record(*events, **meta)
                self.assertEqual(self.resumed(kind, no_scan), (0, ""))
                self.assertFalse(os.path.lexists(self.marker))
        for kind, finished in (("codex", (self.STARTED, self.ENDED)), ("claude", (self.INIT, self.RESULT))):
            with self.subTest(kind=kind, what="a read that failed before the turn's end"):
                self.record(*finished)
                self.assertEqual(self.resumed(kind, no_scan + "\ntail() { command tail \"$@\" | head -n 1; return 1; }"), (0, ""))
                self.assertFalse(os.path.lexists(self.marker))
        for kind in self.SESSION:
            with self.subTest(kind=kind, what="an unreadable stream"):
                self.record(*self.OPEN[kind])
                os.chmod(os.path.join(self.dir, "stream.jsonl"), 0)
                self.assertEqual(self.resumed(kind, no_scan), (0, ""))
                os.chmod(os.path.join(self.dir, "stream.jsonl"), 0o644)
                self.assertIn("SCANNED", self.resumed(kind, no_scan)[1], "the same record, read")
                os.unlink(self.marker)

    def test_the_way_past_a_refusal_holds_for_that_cli_alone(self) -> None:
        for kind, sign in self.SESSION.items():
            for kill in (0, 1):
                with self.subTest(kind=kind, kill=kill):
                    self.record(*self.OPEN[kind])
                    tool = self.sleeper(*self.NAP, **{sign: self.sid})
                    self.assertEqual(self.resumed(kind, kill=kill)[0], 1)
                    os.unlink(self.marker)  # what the refusal prints
                    self.assertEqual(self.resumed(kind), (0, ""))
                    self.record(*self.OPEN[kind], resumes="4", asked="3")
                    self.assertEqual(self.resumed(kind)[0], 1, "the next CLI's crash")
                    os.unlink(self.marker)
                    tool.kill()
                    tool.wait()

    def test_a_question_that_came_back_clear_is_asked_again(self) -> None:
        for kind, sign in self.SESSION.items():
            for kill in (0, 1):
                with self.subTest(kind=kind, kill=kill):  # the resume then failed, and the record stands as it was
                    self.record(*self.OPEN[kind])
                    self.assertEqual(self.resumed(kind, kill=kill), (0, ""))
                    tool = self.sleeper(*self.NAP, **{sign: self.sid})
                    self.assertEqual(self.resumed(kind)[0], 1)
                    os.unlink(self.marker)
                    tool.kill()
                    tool.wait()

    def test_a_stop_after_a_crash_asks_the_stops_question(self) -> None:
        run = self.bg_run(*self.NAP)
        self.record(*self.OPEN["codex"])
        tool = self.sleeper(*self.NAP, CODEX_SESSION_ID=self.sid)
        self.assertEqual(self.resumed("codex")[0], 1)
        tool.kill()
        tool.wait()
        for kill in (1, 0):  # the plain retry after the refused stop too
            rc, said = self.resumed("codex", kill=kill)
            self.assertEqual((rc, "its turn was interrupted" in said, f"pid {self.pid_of(run, 'cpid')} (" in said), (1, True, True), said)

    def test_a_crashed_workers_run_and_wait_hold_nothing(self) -> None:
        run = self.bg_run(*self.NAP)
        command = self.pid_of(run, "cpid")
        wait = ("bash", self.BG_RUN, "wait", run, "--within", "300")
        scripts = os.path.dirname(os.path.realpath(self.BG_RUN))
        os.symlink(scripts, os.path.join(self.dir, "my scripts"))
        for kind, sign in self.SESSION.items():
            with self.subTest(kind=kind):
                self.record(*self.OPEN[kind])
                waiters = [self.group("bash", script, *wait[2:], cwd=scripts, **{sign: self.sid})
                           for script in (self.BG_RUN, os.path.join(self.dir, "my scripts/bg-run.sh"), "bg-run.sh")]
                time.sleep(1)  # past its start, into its own sleep
                self.assertEqual(self.resumed(kind), (0, ""))
                rc, said = self.stopped("codex", "turn_mark\nturn_clear\n")
                self.assertEqual((rc, f"pid {command} (" in said), (1, True), f"a codex turn that was stopped, as before: {said}")
                os.unlink(self.marker)
                for waiter in waiters:
                    self.assertIsNone(waiter.poll(), "a wait that had ended shows nothing")
                    os.killpg(waiter.pid, signal.SIGKILL)  # its own sleep with it
                    waiter.wait()
                # What called a wait goes on to its next command, so it counts, and so does a tool beside the run.
                caller = self.group(sys.executable, "-c", "import subprocess, sys; subprocess.call(sys.argv[1:])", *wait, **{sign: self.sid})
                self.record(*self.OPEN[kind])
                rc, said = self.resumed(kind)
                self.assertEqual((rc, f"(still running: pids {caller.pid})" in said), (1, True), said)
                os.unlink(self.marker)
                os.killpg(caller.pid, signal.SIGKILL)
                caller.wait()

    def test_a_crash_marker_that_cannot_be_written_resumes_nothing(self) -> None:
        self.record(*self.OPEN["codex"])
        os.chmod(self.dir, 0o555)
        self.addCleanup(os.chmod, self.dir, 0o755)
        rc, said = self.resumed("codex")
        self.assertEqual((rc, "nothing was resumed" in said), (1, True), said)

    # A perl module that gets between turn_procs and one read about one process, $BREAK_PID: `open` of its
    # file $BREAK under /proc, or macOS's sysctl. $BREAK_AS says what the read meets.
    BREAK = r"""package Break;
use strict; no strict "refs"; no warnings;
sub meets {  # true: the read goes on
  $ENV{BREAK_AS} eq "handover" or $! = 23, return 0;  # ENFILE
  if (kill 0, $ENV{BREAK_PID}) { kill USR1 => $ENV{BREAK_PID}; select(undef, undef, undef, 0.05) while kill 0, $ENV{BREAK_PID} }
  return 1;
}
BEGIN {
  *CORE::GLOBAL::open = sub (*;$@) {
    return CORE::open($_[0], $_[1]) if @_ == 2;
    if ($_[2] eq "/proc/$ENV{BREAK_PID}/$ENV{BREAK}") {
      return CORE::open($_[0], "<", "/") if $ENV{BREAK_AS} eq "read";  # opens, and does not read
      meets() or return 0;
    }
    return CORE::open($_[0], $_[1], @_[2 .. $#_]);
  };
  *CORE::GLOBAL::syscall = sub ($@) {
    my $ours = (unpack "i3", $_[1])[2] == $ENV{BREAK_PID};
    !$ours or $ENV{BREAK_AS} =~ /^block-/ or meets() or return -1;
    my $got = CORE::syscall($_[0], $_[1], $_[2], $_[3], $_[4], $_[5], $_[6]);
    substr($_[3], 4) =~ s/^([^\0]*\0)\0+/$1/ if $ours && $ENV{BREAK_AS} eq "block-unpadded";
    substr($_[3], 0, 4) = pack("i", 1 << 30) if $ours && $ENV{BREAK_AS} eq "block-argc";
    return $got;
  } if $^O eq "darwin";
}
1;
"""

    def broken(self, pid: int, file: str, how: str) -> str:
        with open(os.path.join(self.dir, "Break.pm"), "w") as f:
            f.write(self.BREAK)
        return f"export PERL5LIB={shlex.quote(self.dir)} PERL5OPT=-MBreak BREAK_PID={pid} BREAK={file} BREAK_AS={how}\n"

    def test_a_codex_listing_that_does_not_read_stops_nothing(self) -> None:
        cli = self.sleeper(*self.NAP, self.dir)
        broken = ["pgrep() { return 2; }\n"]
        if sys.platform == "linux":
            broken += [self.broken(cli.pid, "stat", how) for how in ("error", "read")]
        else:
            os.mkdir(os.path.join(self.dir, "bin"))
            with open(os.path.join(self.dir, "bin", "ps"), "w") as f:
                f.write('#!/bin/bash\n/bin/ps "$@"; exit 1\n')
            os.chmod(f.name, 0o755)
            broken.append(f"PATH={shlex.quote(self.dir)}/bin:$PATH\n")
        for how in broken:
            with self.subTest(how=how):
                rc, said = self.codex(how + "turn_mark\n", self.dir)
                self.assertEqual((rc, "cannot list its processes in " in said, "nothing was stopped" in said), (1, True, True), said)

    def test_a_codex_scan_that_does_not_read_refuses(self) -> None:
        refused = "cannot be told: its processes cannot be listed -- "
        tool = self.sleeper(*self.NAP, self.dir, CODEX_SESSION_ID=self.sid)
        self.assertEqual(self.codex("turn_mark\n", self.dir), (0, ""))
        for file, how in (("stat", "error"), ("stat", "read"), ("environ", "error"), ("environ", "read")):
            if sys.platform == "linux" or (file, how) == ("environ", "error"):
                with self.subTest(file=file, how=how):
                    rc, said = self.codex(self.broken(tool.pid, file, how) + "turn_clear\n")
                    self.assertEqual((rc, refused in said), (1, True), said)
        tool.kill()
        tool.wait()
        os.chmod(self.marker, 0)
        self.assertIn(refused, self.codex("turn_clear\n")[1])
        os.chmod(self.marker, 0o644)
        self.assertEqual(self.codex("turn_clear\n"), (0, ""))

    def test_the_session_in_an_argument_or_another_variable_is_no_sign(self) -> None:
        sign = f"CODEX_SESSION_ID={self.sid}"
        self.sleeper(*self.NAP, sign, NOTE=f"a {sign} b")
        self.assertEqual(self.codex("turn_mark\nturn_clear\n"), (0, ""))

    @unittest.skipUnless(sys.platform == "darwin", "macOS's argument block")
    def test_empty_leading_arguments_hide_no_session(self) -> None:
        # The framework's own binary: the `python3` before it puts a path in place of an empty argv[0]. With
        # no argument to run, it sleeps as it starts.
        app = os.path.join(sys.base_prefix, "Resources/Python.app/Contents/MacOS/Python")
        with open(os.path.join(self.dir, "sitecustomize.py"), "w") as f:
            f.write("import time\ntime.sleep(300)\n")
        for argv in ([""], ["", "300"], ["", "", ""]):
            with self.subTest(argv=argv):
                tool = subprocess.Popen(argv, executable=app if os.path.exists(app) else sys.executable, stdin=subprocess.DEVNULL,
                                        env={"CODEX_SESSION_ID": self.sid, "PYTHONPATH": self.dir})
                self.addCleanup(tool.wait)
                self.addCleanup(tool.kill)
                self.assertEqual(self.codex("turn_mark\n"), (0, ""))
                rc, said = self.codex("turn_clear\n")
                self.assertEqual((rc, f"still runs: pid {tool.pid} (" in said), (1, True), said)
                tool.kill()
                tool.wait()
                self.assertEqual(self.codex("turn_clear\n"), (0, ""))

    @unittest.skipUnless(sys.platform == "darwin", "macOS's argument block")
    def test_an_argument_block_of_another_layout_refuses(self) -> None:
        # /bin/sleep's path does not end at an 8-byte boundary: without padding its arguments begin before one.
        tool = self.sleeper("/bin/sleep", "300")
        self.assertEqual(self.codex("turn_mark\nturn_clear\n"), (0, ""))
        self.assertEqual(self.codex("turn_mark\n"), (0, ""))
        for how in ("block-unpadded", "block-argc"):
            with self.subTest(how=how):
                rc, said = self.codex(self.broken(tool.pid, "environ", how) + "turn_clear\n")
                self.assertEqual((rc, "cannot be told: its processes cannot be listed -- " in said), (1, True), said)

    def test_a_tool_that_hands_over_during_the_scan_refuses(self) -> None:
        # Below no CLI and reaped by init, it forks and exits after the scan listed it and before its
        # environment is read: the first scan sees neither process.
        said_at = os.path.join(self.dir, "pid")
        tool = ("import os, signal, sys, time\n"
                "def say(): open(sys.argv[1] + '.new', 'w').write(str(os.getpid())); os.rename(sys.argv[1] + '.new', sys.argv[1])\n"
                "def over(*_):\n    if os.fork(): os._exit(0)\n    say()\n"
                "signal.signal(signal.SIGUSR1, over); say()\n"
                "for _ in range(600): time.sleep(0.1)\n")
        subprocess.run(["/bin/sh", "-c", '"$@" > /dev/null 2>&1 &', "sh", sys.executable, "-c", tool, said_at],
                       env={**os.environ, "CODEX_SESSION_ID": self.sid}, check=True)

        def pid() -> int:
            for _ in range(100):
                if os.path.exists(said_at):
                    break
                time.sleep(0.1)
            with open(said_at) as f:
                return int(f.read())

        first = pid()
        self.addCleanup(lambda: subprocess.run(["kill", str(pid())], check=False))
        self.assertEqual(self.codex("turn_mark\n"), (0, ""))
        rc, said = self.codex(self.broken(first, "environ", "handover") + "turn_clear\n")
        self.assertNotEqual(pid(), first)
        self.assertEqual((rc, f"still runs: pid {pid()} (" in said), (1, True), said)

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

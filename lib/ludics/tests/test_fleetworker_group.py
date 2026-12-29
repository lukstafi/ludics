"""ludics.fleetworker.group: the command of an ``execution slot`` or ``hold`` leads a process group
of its own, and a deadline, a signal to the wrapper, or the wrapper's death ends the whole group
(ludics-lite#566).

Every fixture's ``sleep`` carries an argument of this run's own (``600.566<pid><n>``), so a check
for leftovers cannot see a sibling's processes, nor another case's."""

import fcntl
import os
import resource
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import group

MARK = f"600.566{os.getpid()}"

# A wrapper that gets one signal at the moment it is told (#2333). It is a process of its own, so a wait
# that never returns fails its case at a time limit instead of holding the run.
WRAPPER = """
import os, signal, subprocess, sys, time
from ludics.fleetworker import group

moment, signum, deadline, script = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]) or None, sys.argv[4]
unsent = [signum]
for each in group.FORWARDED:  # a script's `&` or a nohup around this run leaves one ignored, and so would the wrapper
    signal.signal(each, signal.SIG_DFL)

def send(*_):
    if unsent:
        os.kill(os.getpid(), unsent.pop())

class Lock:  # Popen's wait lock: the signal comes when it is taken and nothing would release it yet
    def __init__(self, real):
        self.real = real
    def acquire(self, *args):
        taken = self.real.acquire(*args)
        if taken:
            send()
        return taken
    def release(self):
        self.real.release()
    def __enter__(self):
        return self.acquire()
    def __exit__(self, *_):
        self.release()

class Popen(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._waitpid_lock = Lock(self._waitpid_lock)

def blocking(*args, wait=group._await_exit):  # after the last look at what was received, before the wait blocks
    send()
    return wait(*args)

def passing(*, now=time.monotonic, looks=[]):  # with the look at the clock that finds the deadline passed
    looks.append(1)
    if len(looks) != 2:
        return now()
    send()
    return now() + 3600

if moment == "passing":
    time.monotonic = passing
if moment == "lock":
    subprocess.Popen = Popen
if moment == "blocking":
    group._await_exit = blocking
lines = []
outcome = group.run(["bash", "-c", script], deadline, "T", lines.append, 1.0, started=send if moment == "started" else None)
assert moment == "command" or not unsent, "the signal was never sent"
print(outcome, *lines, sep="\\n")
"""


@dataclass(frozen=True)
class Case:
    """One WRAPPER: when it gets ``signum``, and its command, whose MARK is the case's own. ``taken`` and
    ``said`` are the signal it dies of and the reason it gives, where they are not that signal."""

    moment: str
    signum: signal.Signals
    deadline: int | None
    script: str
    taken: signal.Signals | None = None
    said: str = ""


def running(mark: str) -> bool:
    return subprocess.run(["pgrep", "-f", f"sleep {mark}"], capture_output=True, check=False).returncode == 0


def gone(mark: str, within: float = 5.0) -> bool:
    until = time.monotonic() + within
    while running(mark):
        if time.monotonic() > until:
            return False
        time.sleep(0.05)
    return True


class Group(unittest.TestCase):
    def setUp(self) -> None:
        self.lines: list[str] = []
        self.marks: list[str] = []

    def tearDown(self) -> None:
        for mark in self.marks:
            self.kill(mark)

    def kill(self, mark: str) -> None:
        """Every process whose command line holds the mark: the sleep, and a shell or a WRAPPER told of it."""
        subprocess.run(["pkill", "-KILL", "-f", f"sleep {mark}"], capture_output=True, check=False)

    def mark(self) -> str:
        mark = f"{MARK}{len(self.marks) + 1:03d}"  # one width, so none is the start of another
        self.marks.append(mark)
        return mark

    def run_group(self, script: str, deadline: int | None, grace: float = 2.0) -> group.Outcome:
        return group.run(["bash", "-c", script], deadline, "T", self.lines.append, grace)

    def test_a_deadline_ends_the_tree_at_the_bound_and_says_so(self) -> None:
        mark = self.mark()
        start = time.monotonic()
        self.assertEqual(self.run_group(f"sleep {mark} & wait", 1), group.Expired())
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(gone(mark), "the deadline left the grandchild running")
        self.assertIn("T: --deadline 1s reached: ending the command's process group", self.lines[0])

    def test_a_deadline_reaches_an_orphan_in_the_group(self) -> None:
        # The #1192 shape: the process that started the worker is gone, and the worker, reparented
        # away from every wrapper, still runs. Only the group still names it.
        orphan, leader = self.mark(), self.mark()
        script = f"sh -c 'sleep {orphan} >/dev/null 2>&1 &'; exec sleep {leader}"
        self.assertEqual(self.run_group(script, 1), group.Expired())
        self.assertTrue(gone(orphan) and gone(leader), "the deadline missed the orphan")

    def test_a_group_that_ignores_sigterm_is_killed_after_the_grace(self) -> None:
        mark = self.mark()
        start = time.monotonic()
        self.assertEqual(self.run_group(f"trap '' TERM; sleep {mark} & wait", 1, grace=1), group.Expired())
        self.assertGreaterEqual(time.monotonic() - start, 1.9)
        self.assertTrue(gone(mark), "SIGKILL never followed the ignored SIGTERM")

    def test_the_command_status_is_its_own(self) -> None:
        self.assertEqual(self.run_group("exit 3", None), group.Exited(3))
        self.assertEqual(self.run_group("kill -TERM $$", 5), group.Killed(signal.SIGTERM))
        self.assertEqual(self.lines, [])

    def test_without_a_deadline_what_the_command_left_runs_on(self) -> None:
        mark = self.mark()
        self.assertEqual(self.run_group(f"sleep {mark} >/dev/null 2>&1 &", None), group.Exited(0))
        time.sleep(0.3)  # a guardian that killed it would have done so by now
        self.assertTrue(running(mark), "the leftover was ended though no deadline bounds it")

    def test_with_a_deadline_what_the_command_left_is_ended_with_it(self) -> None:
        mark = self.mark()
        start = time.monotonic()
        self.assertEqual(self.run_group(f"sleep {mark} >/dev/null 2>&1 &", 60), group.Exited(0))
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(gone(mark), "the leftover outlived its command under a deadline")
        self.assertIn("still runs: ending it (--deadline)", self.lines[0])

    def test_a_reaped_leftover_is_said_with_the_callers_reason_a_deadline_or_not(self) -> None:
        for deadline in (None, 60):
            with self.subTest(deadline=deadline):
                mark = self.mark()
                self.lines.clear()
                self.assertEqual(group.run(["bash", "-c", f"sleep {mark} >/dev/null 2>&1 &"], deadline, "T",
                                           self.lines.append, 2.0, reap="the caller's reason"), group.Exited(0))
                self.assertTrue(gone(mark), "the leftover outlived its command under reap")
                self.assertEqual(len(self.lines), 1)
                self.assertIn("still runs: ending it (the caller's reason)", self.lines[0])

    def test_a_signal_to_the_wrapper_ends_the_group(self) -> None:
        mark = self.mark()
        before = signal.getsignal(signal.SIGTERM)
        # From another process, not a thread: the wrapper forks its guardian, and a fork beside a
        # live thread is what Python warns of.
        sender = subprocess.Popen(["sh", "-c", f"sleep 1; kill -TERM {os.getpid()}"])
        try:
            self.assertEqual(self.run_group(f"sleep {mark} & wait", None), group.Interrupted(signal.SIGTERM))
        finally:
            sender.wait()
        self.assertTrue(gone(mark), "a signalled wrapper left its group running")
        self.assertIn("T: SIGTERM received: ending the command's process group", self.lines[0])
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)

    def signalled(self, cases: list[Case]) -> None:
        """Run a WRAPPER for each case, all at once, and hold each to its outcome, its one line and an
        ended group."""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        started = [subprocess.Popen([sys.executable, "-c", WRAPPER, case.moment, str(int(case.signum)), str(case.deadline or 0),
                                     case.script.replace("MARK", self.mark())], env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True) for case in cases]
        marks, until = self.marks[-len(cases):], time.monotonic() + 30
        for case, wrapper, mark in zip(cases, started, marks, strict=True):
            with self.subTest(case=case):
                try:
                    out, err = wrapper.communicate(timeout=max(0.1, until - time.monotonic()))
                except subprocess.TimeoutExpired:
                    self.kill(mark)  # the command too: it holds the pipes, and may have outlived its wrapper
                    wrapper.communicate(timeout=10)
                    self.fail("the wrapper hung")
                self.assertEqual(wrapper.returncode, 0, err)
                self.assertNotIn("its guardian killed", err)
                outcome, *lines = out.splitlines()
                self.assertEqual(outcome, f"Interrupted(signum={int(case.taken or case.signum)})")
                self.assertEqual(len(lines), 1, lines)
                said = case.said or f"{case.signum.name} received"
                self.assertIn(f"T: {said}: ending the command's process group", lines[0])
                self.assertTrue(gone(mark), "a signalled wrapper left its group running")

    def test_a_signal_at_any_moment_of_the_wait_ends_the_group(self) -> None:
        # #2333: a handler that raised out of Popen's wait left its lock held, and the wrapper hung.
        moments = (("started", ""), ("lock", ""), ("blocking", ""), ("command", "sleep 0.3; kill -{} $PPID; "))
        self.signalled([Case(moment, signum, deadline, tell.format(int(signum)) + "sleep MARK & wait")
                        for moment, tell in moments for deadline in (None, 60) for signum in group.FORWARDED]
                       + [Case("passing", signum, 60, "sleep MARK & wait") for signum in group.FORWARDED])

    def test_a_signal_to_the_wrapper_kills_a_command_that_ignores_sigterm(self) -> None:
        self.signalled([Case(moment, signal.SIGTERM, deadline, f"trap '' TERM; {tell}sleep MARK & wait")
                        for moment, tell in (("lock", ""), ("command", "kill -TERM $PPID; ")) for deadline in (None, 60)])

    def test_a_signal_while_the_group_is_being_ended_does_not_cut_it_short(self) -> None:
        # The command answers each SIGTERM with a signal to its wrapper and runs on, so SIGKILL ends it.
        cases: list[Case] = []
        for signum in group.FORWARDED:
            script = f"trap 'kill -{int(signum)} $PPID' TERM; sleep MARK & "
            on = "while :; do sleep 0.1; done"
            cases += [Case("command", signum, 1, script + on, said="--deadline 1s reached"),
                      Case("command", signum, None, f"{script}kill -HUP $PPID; {on}", signal.SIGHUP, "SIGHUP received")]
        self.signalled(cases)

    def test_the_callers_wakeup_descriptor_is_put_back(self) -> None:
        reader, writer = os.pipe()
        os.set_blocking(writer, False)
        before = signal.set_wakeup_fd(writer)
        try:
            self.assertEqual(self.run_group("exit 3", None), group.Exited(3))
            with self.assertRaises(OSError):
                group.run(["/nonexistent/runner"], None, "T", self.lines.append)
        finally:
            after = signal.set_wakeup_fd(before)
            os.close(reader)
            os.close(writer)
        self.assertEqual(after, writer)

    @unittest.skipUnless(sys.platform == "linux", "a pidfd is Linux's")
    def test_a_system_without_a_pidfd_still_reads_the_end_and_the_deadline(self) -> None:
        for missing in (OSError("no pidfd"), AttributeError("pidfd_open")):  # the kernel's, the Python build's
            with self.subTest(missing=missing), mock.patch.object(group.os, "pidfd_open", create=True, side_effect=missing):
                self.assertEqual(self.run_group("sleep 0.3; exit 3", None), group.Exited(3))
                self.assertEqual(self.run_group(f"exec sleep {self.mark()}", 1), group.Expired())

    def allow_descriptors(self, needed: int) -> None:
        """Let this process open descriptors up to ``needed`` for its case, or skip it where it may not."""
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        if limits[0] == resource.RLIM_INFINITY or limits[0] >= needed:
            return
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (needed, limits[1]))
        except (OSError, ValueError) as exc:
            self.skipTest(f"no {needed} descriptors here: {exc}")
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, limits)

    def test_a_wrapper_with_over_1024_descriptors_open_still_reads_the_status(self) -> None:
        self.allow_descriptors(2048)
        held = [os.open(os.devnull, os.O_RDONLY)]
        try:
            while held[-1] < 1024:
                held.append(os.dup(held[0]))
            self.assertEqual(self.run_group("sleep 0.3; exit 3", None), group.Exited(3))
        finally:
            for descriptor in held:
                os.close(descriptor)

    def test_an_alarm_armed_before_the_wrapper_is_kept_when_it_comes_first(self) -> None:
        mark = self.mark()
        signal.setitimer(signal.ITIMER_REAL, 1)
        try:
            self.assertEqual(self.run_group(f"sleep {mark} & wait", 60), group.Interrupted(signal.SIGALRM))
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
        self.assertTrue(gone(mark), "the caller's alarm left the group running")
        self.assertIn("T: SIGALRM received", self.lines[0])

    def test_a_signal_during_the_cleanup_of_leftovers_still_ends_the_wrapper(self) -> None:
        # PR #584 review, round 1: the leader is gone, its leftover ignores SIGTERM, and the wrapper
        # is signalled while it waits out the grace. It must report the signal, not the status.
        mark = self.mark()
        sender = subprocess.Popen(["sh", "-c", f"sleep 1; kill -TERM {os.getpid()}"])
        try:
            outcome = self.run_group(f"trap '' TERM; sleep {mark} >/dev/null 2>&1 &", 60, grace=3)
        finally:
            sender.wait()
        self.assertEqual(outcome, group.Interrupted(signal.SIGTERM))
        self.assertTrue(gone(mark), "the leftover outlived the cleanup")

    def test_an_ignored_alarm_armed_before_the_wrapper_stays_ignored(self) -> None:
        # PR #584 review, round 1: an alarm the caller both armed and ignored ends nothing, and the
        # deadline still does.
        mark = self.mark()
        before = signal.signal(signal.SIGALRM, signal.SIG_IGN)
        signal.setitimer(signal.ITIMER_REAL, 1)
        start = time.monotonic()
        try:
            self.assertEqual(self.run_group(f"sleep {mark} & wait", 3), group.Expired())
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, before)
        self.assertGreaterEqual(time.monotonic() - start, 2.9)
        self.assertTrue(gone(mark))

    def test_a_masked_alarm_does_not_hold_the_deadline(self) -> None:
        # PR #584 review, round 2: the deadline is the wrapper's own bounded wait, not a SIGALRM a
        # caller's mask could hold pending.
        mark = self.mark()
        signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGALRM])
        try:
            self.assertEqual(self.run_group(f"sleep {mark} & wait", 1), group.Expired())
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGALRM])
        self.assertTrue(gone(mark))

    def test_an_ignored_alarm_stays_ignored_for_the_command_under_a_deadline(self) -> None:
        # PR #584 review, round 2: no handler is installed for it, so the exec keeps it ignored.
        before = signal.signal(signal.SIGALRM, signal.SIG_IGN)
        try:
            self.assertEqual(self.run_group("kill -ALRM $$; exit 7", 5), group.Exited(7))
        finally:
            signal.signal(signal.SIGALRM, before)

    def test_an_ignored_sigchld_still_reads_the_status(self) -> None:
        # PR #584 review, round 2: under an ignored SIGCHLD the kernel reaps every child at once.
        before = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
        try:
            self.assertEqual(self.run_group("exit 3", 5), group.Exited(3))
            self.assertEqual(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)
        finally:
            signal.signal(signal.SIGCHLD, before)

    def test_a_guardian_that_cannot_start_refuses_with_nothing_started(self) -> None:
        # PR #584 review, round 2: fail closed. The middle process cannot make its session, so no
        # guardian says it is up, and the command is never started.
        mark = self.mark()
        with mock.patch.object(group.os, "setsid", side_effect=OSError("no session")):
            with self.assertRaises(OSError):
                self.run_group(f"sleep {mark}", None)
        time.sleep(0.3)
        self.assertFalse(running(mark), "the command started without a guardian")

    def test_a_signal_the_caller_ignores_stays_ignored_for_the_command(self) -> None:
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            self.assertEqual(self.run_group("kill -HUP $$; exit 7", None), group.Exited(7))
        finally:
            signal.signal(signal.SIGHUP, before)

    def test_the_guardian_ends_the_group_of_a_wrapper_killed_outright(self) -> None:
        self.killed_outright()

    def test_the_guardian_sees_the_wrapper_die_whatever_the_number_of_its_pipe(self) -> None:
        # PR #2356 review: past the range the guardian closes, its own copy of the write end hid the EOF.
        self.allow_descriptors(65600)

        def high(pipe: Callable[[], tuple[int, int]] = os.pipe) -> tuple[int, int]:
            read, write = pipe()
            moved = fcntl.fcntl(write, fcntl.F_DUPFD_CLOEXEC, 65536)
            os.close(write)
            return read, moved

        with mock.patch.object(group.os, "pipe", high):
            self.killed_outright()

    def killed_outright(self) -> None:
        mark = self.mark()
        told, tell = os.pipe()
        child = os.fork()
        if child == 0:
            session = os.setsid

            def setsid() -> None:  # the guardian's session, and so its process group
                session()
                os.write(tell, b"%d" % os.getpid())

            try:
                os.setsid = setsid
                group.run(["bash", "-c", f"sleep {mark} & wait"], None, "T", lambda _: None)
            finally:
                os._exit(0)
        until = time.monotonic() + 10
        while not running(mark) and time.monotonic() < until:
            time.sleep(0.05)
        self.assertTrue(running(mark), "the fixture never started")
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
        ended = gone(mark)
        if not ended:  # a guardian that missed the death would wait for ever, holding this run's stderr
            os.killpg(int(os.read(told, 64)), signal.SIGKILL)
        os.close(told)
        os.close(tell)
        self.assertTrue(ended, "a SIGKILLed wrapper left its group running")

    def test_a_command_that_cannot_start_raises_and_restores_the_handlers(self) -> None:
        before: list[Callable[[int, FrameType | None], object] | int | None] = [
            signal.getsignal(s) for s in group.FORWARDED
        ]
        with self.assertRaises(OSError):
            group.run(["/nonexistent/runner"], 5, "T", self.lines.append)
        self.assertEqual([signal.getsignal(s) for s in group.FORWARDED], before)


if __name__ == "__main__":
    unittest.main()

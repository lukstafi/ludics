"""ludics.fleetworker.leg: the near side's reading of a leg's far side (the shell suite's `execution
leg` section drives the whole verb against a fake remote)."""

import contextlib
import errno
import fcntl
import io
import json
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, grammar
from ludics.fleetworker import execution, farside, farsideclose, leg, slot
from ludics.fleetworker.config import load_config
from ludics.fleetworker.farargs import NAMED_ARGS
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.tests.fake import git_warning_once, half_made_worktree
from ludics.tests.farwords import sent, words


REFUSED = "Could not resolve hostname box: Name or service not known"


def fake_ssh(directory: str, body: str) -> str:
    """An ssh whose own messages (``say <line>``) go to its ``-E`` log, as the real one's do; ``debug`` is
    what a user's LogLevel adds to them, where the command sets none."""
    path = os.path.join(directory, "ssh")
    Path(path).write_text("#!/bin/sh\nlog=/dev/stderr\ncase $1 in -E*) log=${1#-E}; shift ;; esac\n"
                          f"say() {{ printf '%s\\r\\n' \"$1\" >> \"$log\"; }}\n"
                          "case \" $* \" in *' LogLevel=INFO '*) debug() { :; } ;; *) debug() { say 'debug1: x'; } ;; esac\n"
                          f"{body}\n")
    os.chmod(path, 0o755)
    return path


class Stream(unittest.TestCase):
    """The leg's status is the sentinel's when it came, else the far side's own, and ssh's 255 with
    no sentinel is UNREACHABLE (4), since a runner's 255 always comes with one."""

    def run_far(self, script: str, *, local: bool, ran: mock.Mock | None = None) -> tuple[int | leg.Held, str, str]:
        out, said, err = io.BytesIO(), io.StringIO(), io.StringIO()

        class Out:
            """The leg's stdout: the far side's bytes through ``buffer``, its own lines through ``write``."""

            buffer = out

            def write(self, text: str) -> int:
                return said.write(text)

            def flush(self) -> None:
                pass

        bash = shutil.which("bash") or "/bin/bash"
        with contextlib.redirect_stderr(err), mock.patch.object(leg.sys, "stdout", Out()):
            rc = leg.stream([bash, "-s"], script, "box", "t0k", local=local, ran=ran)
        return rc, out.getvalue().decode(), said.getvalue() + err.getvalue()

    def test_the_sentinel_is_the_status_and_every_line_passes_through(self) -> None:
        rc, out, _ = self.run_far("echo one\nprintf 'execution-leg t0k: exit: 125\\n'\nexit 0\n", local=False)
        self.assertEqual((rc, out), (125, "one\nexecution-leg: exit: 125\n"))

    def test_a_sentinel_after_output_with_no_newline_gets_a_line_of_its_own(self) -> None:
        rc, out, _ = self.run_far("printf partial; printf 'execution-leg t0k: exit: 255\\n'; exit 255\n", local=False)
        self.assertEqual((rc, out), (255, "partial\nexecution-leg: exit: 255\n"))

    def test_what_the_status_line_says_of_the_runner_is_told_and_never_costs_the_status(self) -> None:
        # THE RUN'S FACTS (ludics#2291).
        sha, long = "a" * 40, "b" * 64
        for suffix, want in (("", []), (f" 0 {sha} clean", [(0, sha, "clean")]), (f" 255 {long} UNREAD", [(255, long, "UNREAD")]),
                             (f" 0 {sha} cle", []), (f" 0 {sha[:7]} clean", []), (" ", []), (f" 0 {sha} clean more", [])):
            with self.subTest(suffix=suffix):
                line = f"execution-leg {'0' * 16}: exit: 255{suffix}"
                self.assertLess(len(line) + 2, leg.HELD_BACK)
                ran = mock.Mock()
                rc, out, _ = self.run_far(f"printf partial; printf 'execution-leg f00: exit: 0 0 {sha} clean\\n'\n"
                                          f"printf 'execution-leg t0k: exit: 3{suffix}\\n'\n", local=False, ran=ran)
                self.assertEqual((rc, out), (3, f"partialexecution-leg f00: exit: 0 0 {sha} clean\nexecution-leg: exit: 3\n"))
                self.assertEqual([call.args for call in ran.call_args_list], want)

    def test_a_status_line_with_no_end_does_not_take_the_last_ones_place(self) -> None:
        sha, ran = "a" * 40, mock.Mock()
        rc, out, _ = self.run_far("printf 'execution-leg t0k: exit: 0 '\n"
                                  f"printf 'execution-leg t0k: exit: 3 3 {sha} clean\\n'\n", local=False, ran=ran)
        self.assertEqual((rc, out), (3, "execution-leg t0k: exit: 0 \nexecution-leg: exit: 3\n"))
        ran.assert_called_once_with(3, sha, "clean")

    def test_output_with_no_newline_passes_through_as_it_comes(self) -> None:
        rc, out, _ = self.run_far("head -c 300000 /dev/zero | tr '\\0' 'z'; echo 'execution-leg t0k: exit: 3'\n", local=True)
        self.assertEqual(rc, 3)
        self.assertEqual(out, "z" * 300000 + "\nexecution-leg: exit: 3\n")

    def test_only_the_far_sides_own_token_reports_a_status(self) -> None:
        # A nested leg's line, or a runner's, is output: with the connection gone before the far
        # side reported, the leg is UNREACHABLE, not the status a runner line named.
        rc, out, err = self.run_far("echo 'execution-leg: exit: 0'; echo 'execution-leg f00: exit: 0'; exit 255\n", local=False)
        self.assertEqual(rc, 4)
        self.assertEqual(out, "execution-leg: exit: 0\nexecution-leg f00: exit: 0\n")
        self.assertIn("EXECUTION LEG UNREACHABLE box:", err)

    def test_no_sentinel_is_the_far_sides_own_status_or_unreachable(self) -> None:
        self.assertEqual(self.run_far("exit 1\n", local=False)[0], 1)
        self.assertEqual(self.run_far("exit 255\n", local=True)[0], 255)
        rc, _, err = self.run_far("exit 255\n", local=False)
        self.assertEqual(rc, 4)
        self.assertIn("EXECUTION LEG UNREACHABLE box:", err)

    def test_a_script_longer_than_a_pipe_is_fed_while_the_far_side_writes(self) -> None:
        filler = "".join(f": {'x' * 70}\n" for _ in range(2000))  # ~150 KB of no-ops after the output
        script = "head -c 200000 /dev/zero | tr '\\0' 'y'; echo\n" + filler + "echo 'execution-leg t0k: exit: 0'\n"
        self.assertEqual(self.run_far(script, local=True)[0], 0)

    def test_the_far_sides_pid_line_is_consumed(self) -> None:
        # THE STOP (ludics-lite#767): the stub's pid line is kept by the leg, never output; another
        # token's is output, and so is a second line of this token's (the body's, a runner's).
        rc, out, _ = self.run_far("echo 'execution-leg t0k: far: 4242'\necho 'execution-leg f00: far: 1'\n"
                                  "echo 'execution-leg t0k: exit: 0'\n", local=True)
        self.assertEqual((rc, out), (0, "execution-leg t0k: far: 4242\nexecution-leg f00: far: 1\nexecution-leg: exit: 0\n"))


class Acknowledgement(unittest.TestCase):
    """THE ACKNOWLEDGEMENT (ludics#1530): nothing but the stub reaches the far side before its pid line
    is read and the anchor releases the body; a far shell that starts at any time after a give-up
    reads the stub and ends."""

    bash = shutil.which("bash") or "/bin/bash"

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-ack."))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.witness = os.path.join(self.dir, "witness")
        self.capture = os.path.join(self.dir, "stdin")
        self.body = f"touch {shlex.quote(self.witness)}\nprintf 'execution-leg t0k: exit: 0\\n'\n"
        self.receipts: list[str] = []
        self.ends: list[bytes] = []

    def run_far(self, argv: list[str], *, release: Done = Done(0, ""), local: bool = False,
                ack_wait: float = leg.ACK_WAIT, can_yield: bool = False) -> tuple[int | leg.Held, str, str]:
        out, said, err = io.BytesIO(), io.StringIO(), io.StringIO()

        class Out:
            buffer = out

            def write(self, text: str) -> int:
                return said.write(text)

            def flush(self) -> None:
                pass

        gate = leg.Gate(lambda _spawn: release, self.receipts.append, lambda: self.ends.append(out.getvalue()))
        with contextlib.redirect_stderr(err), mock.patch.object(leg.sys, "stdout", Out()):
            rc = leg.stream(argv, self.body, "box", "t0k", local=local, gate=gate, ack_wait=ack_wait, can_yield=can_yield)
        return rc, out.getvalue().decode(), said.getvalue() + err.getvalue()

    def test_only_an_unambiguous_yield_can_replay(self) -> None:
        sha = "a" * 64
        message = f"execution-leg t0k: held: {sha}"
        for line, status, wanted in ((message, 3, leg.Held(sha)), (message, 255, 4),
                                     (message.replace("t0k", "another"), 3, 3), (message[:-1], 3, 3),
                                     (message + "\n" + message, 3, 3), (message + "\nafter", 3, 3),
                                     ("execution-leg t0k: exit: 75\n" + message, 3, 75)):
            with self.subTest(line=line, status=status):
                self.body = f"printf '%s\\n' {shlex.quote(line)}\nexit {status}\n"
                rc, out, _ = self.run_far([self.bash, "-s"], can_yield=True)
                self.assertEqual(rc, wanted)
                if isinstance(wanted, leg.Held):
                    self.assertEqual(out, "")

    def silent_far(self, then: str = "exit 255") -> list[str]:
        # A transport that keeps every byte it is sent (until the leg closes its stdin) and never
        # runs it: the far shell that has not started, or starts after the connection dropped. The
        # background job reads the real stdin (`<&0`: without it, bash gives it /dev/null).
        script = f'{{ cat > "$1"; : > "$1.done"; }} <&0 > /dev/null & {then}'
        return [self.bash, "-c", script, "far", self.capture]

    def captured(self) -> bytes:
        for _ in range(100):
            if os.path.exists(self.capture + ".done"):
                break
            time.sleep(0.05)
        return Path(self.capture).read_bytes()

    def late_shell(self, script: bytes) -> str:
        done = subprocess.run([self.bash, "-s"], input=script, capture_output=True, timeout=60, check=True)
        return done.stdout.decode()

    def test_a_far_shell_that_never_acknowledged_gets_the_stub_and_runs_nothing(self) -> None:
        rc, out, said = self.run_far(self.silent_far())
        self.assertEqual(rc, 4)
        self.assertIn("EXECUTION LEG UNREACHABLE box: ssh failed or the connection dropped before the far shell"
                      " acknowledged its start; nothing that runs was sent to it, so nothing ran", said)
        self.assertEqual((out, self.receipts), ("", ["ack"]))
        sent = self.captured()
        # The base (ludics#1530's negative control) sent the whole script here: the body ran late.
        self.assertEqual(sent, leg.ack_stub("t0k").encode())
        self.assertRegex(self.late_shell(sent), r"\Aexecution-leg t0k: far: [0-9]+\n\Z")
        self.assertFalse(os.path.exists(self.witness), "a late far shell ran the body it was never sent")
        # Positive control: the same late shell, given the body too, runs it -- the oracle can fail.
        self.late_shell(sent + self.body.encode())
        self.assertTrue(os.path.exists(self.witness))

    def test_an_acknowledged_and_released_body_runs(self) -> None:
        rc, out, said = self.run_far([self.bash, "-s"])
        self.assertEqual((rc, out, self.receipts), (0, "execution-leg: exit: 0\n", []))
        self.assertTrue(os.path.exists(self.witness), said)
        self.assertEqual(self.ends, [out.encode()])

    def test_only_the_released_legs_own_status_reports_its_end(self) -> None:
        self.body = "printf 'execution-leg: exit: 0\\nexecution-leg other: exit: 0\\n'\n"
        self.run_far([self.bash, "-s"])
        self.assertEqual(self.ends, [])
        self.body += "printf 'execution-leg t0k: exit: 125\\n'\n"
        rc, out, _ = self.run_far([self.bash, "-s"])
        self.assertEqual(rc, 125)
        self.assertTrue(out.endswith("execution-leg: exit: 125\n"))
        self.assertEqual(self.ends, [out.encode()])

    def test_a_refused_release_sends_nothing_and_is_refused(self) -> None:
        rc, out, said = self.run_far([self.bash, "-s"], release=Done(1, "EXECUTION REFUSED: assignment already concluded"))
        self.assertEqual((rc, out, self.receipts, self.ends), (1, "", [], []))
        self.assertIn("EXECUTION LEG REFUSED: the anchor did not release the leg's body (EXECUTION REFUSED: assignment"
                      " already concluded); nothing that runs was sent to the far shell, so nothing ran", said)
        self.assertFalse(os.path.exists(self.witness))

    def test_an_anchor_that_does_not_answer_the_release_sends_nothing(self) -> None:
        rc, _, said = self.run_far([self.bash, "-s"], release=Done(UNREACHABLE, ""))
        self.assertEqual((rc, self.receipts, self.ends), (4, ["release"], []))
        self.assertIn("EXECUTION LEG UNREACHABLE box: the anchor did not answer the release of the leg's body;"
                      " nothing that runs was sent to it, so nothing ran", said)
        self.assertFalse(os.path.exists(self.witness))

    def test_a_name_ssh_refused_is_named_at_either_connection_and_keeps_the_receipt(self) -> None:
        rc, out, said = self.run_far(self.ssh(f"ssh: {REFUSED}"))
        self.assertEqual((rc, out, self.receipts), (4, "", ["ack"]))
        self.assertIn("EXECUTION LEG UNRESOLVED box: ssh refused the box's name before connecting; nothing that runs was"
                      f" sent to it, so nothing ran (ssh: {REFUSED}; ", said)
        self.assertNotIn("UNREACHABLE", said)
        # The anchor's name at the release: the box answered, and the line's reason names the anchor.
        self.receipts.clear()
        rc, _, said = self.run_far([self.bash, "-s"], release=Done(UNREACHABLE, "", unresolved=REFUSED))
        self.assertEqual((rc, self.receipts, self.ends), (4, ["release"], []))
        self.assertIn("EXECUTION LEG UNRESOLVED box: ssh refused the anchor's name when the leg asked it to release the"
                      f" leg's body; nothing that runs was sent to it, so nothing ran (ssh: {REFUSED}; ", said)
        self.assertFalse(os.path.exists(self.witness))
        # The control: ssh's own timeout, through the same log.
        self.receipts.clear()
        rc, _, said = self.run_far(self.ssh("ssh: connect to host box port 22: Operation timed out"))
        self.assertEqual((rc, self.receipts), (4, ["ack"]))
        self.assertRegex(said, r"EXECUTION LEG UNREACHABLE box: ssh failed or the connection dropped .*, so nothing ran\n")

    def ssh(self, line: str) -> list[str]:
        return [fake_ssh(self.dir, f"say {shlex.quote(line)}; exit 255"), "box"]

    def test_no_pid_line_within_the_wait_gives_the_body_up(self) -> None:
        started = time.monotonic()
        rc, _, said = self.run_far(self.silent_far("exec sleep 30"), ack_wait=1)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((rc, self.receipts), (4, ["ack"]))
        self.assertIn("the far shell did not acknowledge its start within 1s; nothing that runs was sent", said)
        self.assertEqual(self.captured(), leg.ack_stub("t0k").encode())

    def test_the_wait_is_bounded_even_when_a_stray_process_holds_the_pipe(self) -> None:
        # A process the far login started before the stub keeps stdout open past the client's kill:
        # the give-up does not wait for its EOF.
        pids = os.path.join(self.dir, "stray")
        far = f'sleep 30 2>/dev/null & echo $! > {shlex.quote(pids)}; exec sleep 30'
        started = time.monotonic()
        try:
            rc, _, _ = self.run_far([self.bash, "-c", far], ack_wait=1)
        finally:
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(Path(pids).read_text()), signal.SIGKILL)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual((rc, self.receipts), (4, ["ack"]))

    def test_a_far_side_that_ends_unacknowledged_with_success_is_refused(self) -> None:
        # ssh with StdinNull runs the far shell on empty input: it exits 0 having run nothing, and the
        # leg says so, never 0.
        rc, out, said = self.run_far([self.bash, "-c", "exit 0"])
        self.assertEqual((rc, out, self.receipts), (1, "", []))
        self.assertIn("EXECUTION LEG REFUSED: the far side on box ended without acknowledging its start (exit 0);"
                      " nothing that runs was sent to it, so nothing ran", said)

    def test_an_early_end_of_output_does_not_unbound_the_wait(self) -> None:
        # A startup hook that closes stdout and goes on: the output ends at once, and the transport's
        # end is still bounded by the wait.
        started = time.monotonic()
        rc, _, said = self.run_far([self.bash, "-c", "exec >&-; exec sleep 30"], ack_wait=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(rc, 1, said)
        self.assertFalse(os.path.exists(self.witness))

    def test_a_late_end_of_output_leaves_only_what_is_left_of_the_wait(self) -> None:
        # No real process: the far side is a fake whose output is a pipe already at its end and whose
        # bounded wait records its timeout and expires; the clock is the test's (the wait starts at
        # 100.0, the end is read at 100.9), so the transport is given what is left, 0.1 s.
        waits: list[float | None] = []

        class Fake:
            pid = 0

            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                r, w = os.pipe()
                os.close(w)
                self.stdout = open(r, "rb", buffering=0)
                self.stdin = open(os.devnull, "wb", buffering=0)

            def wait(self, timeout: float | None = None) -> int:
                waits.append(timeout)
                if timeout is not None:
                    raise subprocess.TimeoutExpired("far", timeout)
                return -signal.SIGKILL

            def kill(self) -> None:
                pass

        clock = iter([100.0])
        with mock.patch.object(leg.subprocess, "Popen", Fake), \
                mock.patch.object(leg.time, "monotonic", lambda: next(clock, 100.9)):
            rc, _, said = self.run_far(["far"], ack_wait=1)
        self.assertEqual(rc, 1, said)
        self.assertEqual(len(waits), 2, waits)  # the bounded wait, then the reap after its kill
        assert waits[0] is not None
        self.assertAlmostEqual(waits[0], 0.1, places=6)
        self.assertIsNone(waits[1])

    def test_a_banner_before_the_pid_line_passes_through_and_the_line_still_releases(self) -> None:
        rc, out, _ = self.run_far([self.bash, "-c", "printf motd; exec bash -s"])
        self.assertEqual((rc, out), (0, "motd\nexecution-leg: exit: 0\n"))
        self.assertTrue(os.path.exists(self.witness))

    def test_a_pid_line_split_across_reads_releases(self) -> None:
        far = 'IFS= read -r _; printf "execution-leg t0k: f"; sleep 0.3; printf "ar: %s\\n" "$$"; exec bash -s'
        rc, out, _ = self.run_far([self.bash, "-c", far])
        self.assertEqual((rc, out), (0, "execution-leg: exit: 0\n"))
        self.assertTrue(os.path.exists(self.witness))

    def test_another_token_or_an_unfinished_line_releases_nothing(self) -> None:
        for line in ("execution-leg f00: far: 12\\n", "execution-leg t0k: far: 12"):
            with self.subTest(line=line):
                self.receipts.clear()
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.capture + ".done")
                rc, _, said = self.run_far(self.silent_far(f"printf '{line}'; exit 255"))
                self.assertEqual((rc, self.receipts), (4, ["ack"]), said)
                self.assertEqual(self.captured(), leg.ack_stub("t0k").encode())
                self.assertFalse(os.path.exists(self.witness))

    def test_a_drop_after_the_release_may_have_started_the_runner_and_writes_no_receipt(self) -> None:
        self.body = "exit 255\n"
        rc, _, said = self.run_far([self.bash, "-s"])
        self.assertEqual((rc, self.receipts, self.ends), (4, [], []))
        self.assertIn("before the leg reported; the runner may have started there", said)


class Stop(unittest.TestCase):
    """THE STOP (ludics-lite#767): a signal to the leg while it streams ends the far side through the
    far stop, for the pid the far side reported, and the leg then raises LegStopped."""

    bash = shutil.which("bash") or "/bin/bash"

    def stream(self, script: str, argv: list[str] | None = None, gate: Any = None,
               err: io.StringIO | None = None) -> tuple[int | None, list[str], str]:
        asked: list[str] = []

        def stop(pid: str) -> tuple[list[str], str]:
            asked.append(pid)
            return [self.bash, "-s"], "echo 'far stop ran' >&2\n"

        said, err = io.StringIO(), err or io.StringIO()

        class Out:
            buffer = io.BytesIO()

            def write(self, text: str) -> int:
                return said.write(text)

            def flush(self) -> None:
                pass

        before = signal.getsignal(signal.SIGTERM)
        got: int | None = None
        with contextlib.redirect_stderr(err), mock.patch.object(leg.sys, "stdout", Out()):
            try:
                leg.stream(argv or [self.bash, "-s"], script, "box", "t0k", local=True, stop=stop, gate=gate)
            except leg.LegStopped as why:
                got = why.signum
        self.assertEqual(signal.getsignal(signal.SIGTERM), before, "the leg's handler outlived the stream")
        return got, asked, said.getvalue() + err.getvalue()

    def spawned(self) -> tuple[list[Any], Any]:
        real = subprocess.Popen
        children: list[Any] = []

        def popen(*args: Any, **kwargs: Any) -> Any:
            child = real(*args, **kwargs)
            children.append(child)
            return child

        return children, mock.patch.object(leg.subprocess, "Popen", popen)

    def test_a_term_while_streaming_runs_the_far_stop_for_the_reported_pid(self) -> None:
        children, popen = self.spawned()
        with popen:
            got, asked, said = self.stream("sleep 0.5\nkill -TERM $PPID\nsleep 2\n")
        pid = str(children[0].pid)
        self.assertEqual((got, asked), (signal.SIGTERM, [pid]))
        self.assertIn(f"EXECUTION LEG STOPPING box: SIGTERM; ending the far side (pid {pid})", said)

    def stop_by_ssh(self, body: str, wait: float, *, full: bool = False) -> tuple[str, str]:
        """``end_far`` with this ssh as its stop: what the leg and its stop said on stdout, in order, and
        what reached stderr, once both have ended. ``full``: stderr is a full pipe nobody reads until then."""
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="ludics-far-stop."))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        filled = 0
        os.set_blocking(read, False)
        if full:
            os.set_blocking(write, False)
            with contextlib.suppress(BlockingIOError):
                while True:
                    filled += os.write(write, b"." * 512)
            os.set_blocking(write, True)
        saved = os.dup(1), os.dup(2)
        children, popen = self.spawned()
        try:
            with open(os.path.join(tmp, "stdout"), "wb") as f:
                os.dup2(f.fileno(), 1)
            os.dup2(write, 2)
            os.close(write)
            with open(os.dup(1), "w", buffering=1) as said, contextlib.redirect_stdout(said), popen, \
                    mock.patch.dict(os.environ, TMPDIR=tmp):
                leg.end_far("box", "42", signal.SIGTERM, lambda _pid: ([fake_ssh(tmp, body), "box"], "true\n"),
                            local=False, wait=wait)
        finally:
            for fd, was in zip((1, 2), saved, strict=True):
                os.dup2(was, fd)
                os.close(was)
        children[0].wait(timeout=10)  # it ends whatever stderr does
        err = b""
        with contextlib.suppress(BlockingIOError):
            while chunk := os.read(read, 65536):
                err += chunk
        self.assertEqual(list(Path(tmp).glob("fleet-ssh-*")), [])
        return Path(tmp, "stdout").read_text(), err[filled:].decode()

    def test_a_stop_starts_at_once_with_a_stderr_nobody_reads(self) -> None:
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="ludics-far-stop."))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        far = fake_ssh(tmp, "say 'a line'; echo 'execution-leg t0k: far: 4242'; sleep 0.5; kill -TERM $PPID; exec sleep 5")
        read, write = os.pipe()
        os.set_blocking(write, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(write, b"." * 512)
        os.set_blocking(write, True)
        asked: list[float] = []

        def stop(_pid: str) -> tuple[list[str], str]:
            asked.append(time.monotonic())
            return ["true"], ""

        # A write to that stderr is let through after 20 s, so a stop that waits for one fails here, not hangs.
        drain = threading.Timer(20, lambda: os.read(read, 1 << 20))
        drain.start()
        children, popen = self.spawned()  # held: a warning about one still running is a write to that stderr
        saved, began = os.dup(2), time.monotonic()
        os.dup2(write, 2)
        os.close(write)
        try:
            with (open(os.dup(2), "w", buffering=1) as full, contextlib.redirect_stderr(full),
                  contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())), mock.patch.dict(os.environ, TMPDIR=tmp), popen,
                  self.assertRaises(leg.LegStopped)):
                leg.stream([far, "box"], "", "box", "t0k", local=False, stop=stop)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
            drain.cancel()
            drain.join()
            os.close(read)
        for child in children:
            child.wait(timeout=10)
        self.assertEqual(len(asked), 1)
        self.assertLess(asked[0] - began, 15)

    def test_a_stop_says_its_verdict_once_however_slow_ssh_or_the_reader_of_stderr_is(self) -> None:
        verdict = "EXECUTION LEG STOP UNRESOLVED box: ssh failed; the far side (pid 42) may still run and hold its"
        why = f"debug; say 'ssh: {REFUSED}'; debug; exit 255"
        for name, body, wait, full, goes_on in (
            ("a full stderr", why, 30, True, False),
            ("a slow resolver", f"sleep 1; {why}", 0.3, False, True),
            ("both", f"sleep 1; {why}", 0.3, True, True),
        ):
            with self.subTest(name):
                began = time.monotonic()
                said, err = self.stop_by_ssh(body, wait, full=full)
                self.assertLess(time.monotonic() - began, 10)
                self.assertEqual(said.count(verdict), 1, said)
                self.assertIn(f"pkill -TERM -P 42 -f 'execution (slot|hold)' (ssh: {REFUSED}; ", said)
                self.assertEqual("the far stop goes on after" in said, goes_on, said)
                self.assertEqual(err, "")

    def test_a_stop_ssh_failed_names_its_last_message_and_still_gives_the_pid_to_end(self) -> None:
        for word, body, why in (
            ("UNRESOLVED", f"say 'ssh: {REFUSED}'; exit 255", f"{REFUSED}; "),
            ("UNREACHABLE", "debug; say 'ssh: connect to host box port 22: Operation timed out'; debug; exit 255",
             "connect to host box port 22: Operation timed out)"),
            ("UNREACHABLE", "say 'debug@box: Permission denied (publickey).'; debug; exit 255",
             "debug@box: Permission denied (publickey).)"),
        ):
            with self.subTest(why):
                said, err = self.stop_by_ssh(body, 30)
                self.assertIn(f"EXECUTION LEG STOP {word} box: ssh failed; the far side (pid 42) may still run and hold its"
                              f" worktree's lock: ssh box pkill -TERM -P 42 -f 'execution (slot|hold)' (ssh: {why}", said)
                self.assertEqual((said.count("pkill"), err), (1, ""))

    def test_a_stop_that_died_before_it_could_say_its_line_leaves_the_remedy_to_the_leg(self) -> None:
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="ludics-far-stop."))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        said = io.StringIO()
        with mock.patch.dict(os.environ, TMPDIR=tmp), contextlib.redirect_stdout(said):
            leg.end_far("box", "42", signal.SIGTERM, lambda _pid: ([fake_ssh(tmp, "kill -KILL $PPID"), "box"], "true\n"),
                        local=False, wait=30)
        self.assertIn("EXECUTION LEG STOPPING box: the far stop exit -9 (above); if the far side still runs: ssh box"
                      " pkill -TERM -P 42 -f 'execution (slot|hold)'", said.getvalue())

    def test_a_signal_before_the_pid_came_is_said_stops_nothing_and_sends_nothing(self) -> None:
        # THE ACKNOWLEDGEMENT: a far side that has not acknowledged when the stop lands was sent the
        # stub alone, and its stdin is closed, so it can never read the body.
        with tempfile.TemporaryDirectory() as tmp:
            capture = os.path.join(tmp, "stdin")
            far = (f'{{ cat > {shlex.quote(capture)}; : > {shlex.quote(capture)}.done; }} <&0 > /dev/null &'
                   ' sleep 0.5; kill -INT $PPID; sleep 2')
            got, asked, said = self.stream("echo body ran\n", [self.bash, "-c", far])
            for _ in range(100):
                if os.path.exists(capture + ".done"):
                    break
                time.sleep(0.05)
            self.assertEqual(Path(capture).read_bytes(), leg.ack_stub("t0k").encode())
        self.assertEqual((got, asked), (signal.SIGINT, []))
        self.assertIn("EXECUTION LEG STOPPED box: SIGINT before the far side reported its pid", said)

    def test_a_signal_while_the_far_side_starts_is_caught(self) -> None:
        # The handlers are in before the far side is spawned: a TERM in that instant is the leg's to
        # handle, never the default disposition's. It is raised once the child is held and before
        # the script is fed, so the child is killed having run nothing.
        real = subprocess.Popen

        def popen(*args: Any, **kwargs: Any) -> Any:
            os.kill(os.getpid(), signal.SIGTERM)
            return real(*args, **kwargs)

        with mock.patch.object(leg.subprocess, "Popen", popen):
            got, asked, said = self.stream("echo 'execution-leg t0k: far: 4242'\nsleep 2\n")
        self.assertEqual((got, asked), (signal.SIGTERM, []))
        self.assertIn("EXECUTION LEG STOPPED box: SIGTERM before the far side reported its pid", said)

    def test_a_signal_inside_popen_after_the_spawn_ends_the_unfed_child(self) -> None:
        # The child exists, Popen has not returned: the signal is noted, raised once the leg holds the
        # child, before even the stub is written, and the child ends, never left to run the leg.
        real = subprocess.Popen
        spawned: list[Any] = []

        def popen(*args: Any, **kwargs: Any) -> Any:
            child = real(*args, **kwargs)
            spawned.append(child)
            os.kill(os.getpid(), signal.SIGTERM)
            return child

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(leg.subprocess, "Popen", popen):
            witness = os.path.join(tmp, "witness")
            got, asked, _ = self.stream(f"touch {shlex.quote(witness)}\nsleep 2\n")
            self.assertIn(spawned[0].wait(timeout=10), (0, -signal.SIGKILL))
            self.assertFalse(os.path.exists(witness))
        self.assertEqual((got, asked), (signal.SIGTERM, []))

    @staticmethod
    def gone(pid: int) -> bool:
        """No process ``pid`` runs (a zombie awaiting its reap counts as gone), within five seconds."""
        for _ in range(50):
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            if not stat or stat.startswith("Z"):
                return True
            time.sleep(0.1)
        return False

    def anchored(self, stop_at: str) -> tuple[int | None, list[str], list[Any], list[int], BaseException | None]:
        """A stream whose release's anchor -- a shell that starts a descendant in its own group, says
        its pid, and blocks on it (the descendant blocks reading a pipe it inherits already open, whose
        one writer is this test's, closed at teardown: nothing outlives the test, and no saved pid is
        ever signalled) -- meets, once that descendant is ready, a TERM ``stop_at``: inside
        its spawn, just after the spawn returned it, as its timeout's diagnostic is written; or its
        timeout alone (``timeout``), or a diagnostic that cannot be written (``enospc``). Whatever
        ends the release, the stream owns the anchor and ends its whole session: the leader and its
        descendant are gone, and the body was never sent. No outcome waits on a real deadline."""
        real = subprocess.Popen
        spawned: list[Any] = []
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="ludics-anchor."))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        body, ready = os.path.join(tmp, "body"), os.path.join(tmp, "ready")
        descendants: list[int] = []

        def reap_all() -> None:
            # At teardown, after the assertions and after the pipe's writer has closed (cleanups run
            # last-first): every process the test started ends with it -- the far shell's stdin
            # closed (an error can leave the stream before its own close), then each one reaped.
            for child in spawned:
                if child.stdin is not None:
                    with contextlib.suppress(OSError):
                        child.stdin.close()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()

        self.addCleanup(reap_all)
        reader, writer = os.pipe()  # the reader goes to the anchor already open (pass_fds); the writer is ours
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)

        def await_ready() -> None:
            for _ in range(100):
                if os.path.exists(ready) and Path(ready).read_text().endswith("\n"):
                    descendants.append(int(Path(ready).read_text()))
                    return
                time.sleep(0.05)
            self.fail("the fake anchor never became ready")

        class Anchor(real):  # type: ignore[valid-type, misc]
            def communicate(self, *args: Any, **kwargs: Any) -> Any:
                await_ready()
                raise subprocess.TimeoutExpired(self.args, 0.5)  # its deadline, at once: no real wait

        def popen(*args: Any, **kwargs: Any) -> Any:
            if len(spawned) == 1:
                kwargs["pass_fds"] = (reader,)
            child = (Anchor if len(spawned) == 1 else real)(*args, **kwargs)
            spawned.append(child)
            if len(spawned) == 2 and stop_at == "spawn":
                await_ready()
                os.kill(os.getpid(), signal.SIGTERM)
            return child

        def far_argv(_cfg: object, _box: str, _args: object) -> list[str]:
            return [self.bash, "-c", f"( read -r _ <&{reader} ) & echo $! > {shlex.quote(ready)}; wait"]

        class Diagnostics(io.StringIO):
            def write(self, text: str) -> int:
                if "no answer in" in text:
                    if stop_at == "deadline":
                        os.kill(os.getpid(), signal.SIGTERM)
                    elif stop_at == "enospc":
                        raise OSError(errno.ENOSPC, "No space left on device")
                return super().write(text)

        def release(spawn: Any) -> Done:
            def handed(argv: list[str], **kwargs: Any) -> Any:
                child = spawn(argv, **kwargs)
                if stop_at == "handoff":
                    await_ready()
                    os.kill(os.getpid(), signal.SIGTERM)
                return child
            return execution.release_leg(cfg, "r", "box", 30.0, spawn=handed)

        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent"}, host="agent")
        raised: BaseException | None = None
        with mock.patch.object(leg.subprocess, "Popen", popen), mock.patch.object(execution, "far_argv", far_argv):
            try:
                got, asked, _ = self.stream(f"touch {shlex.quote(body)}\n", gate=leg.Gate(release, lambda _stage: None),
                                            err=Diagnostics())
            except OSError as exc:
                got, asked, raised = None, [], exc
        self.assertEqual(len(descendants), 1, "the anchor's descendant was never ready")
        self.assertIsNotNone(spawned[1].returncode, "the anchor's leader was left running")
        self.assertTrue(self.gone(descendants[0]), "the anchor's descendant outlived the release: its session was not ended")
        self.assertFalse(os.path.exists(body), "the body was sent")
        return got, asked, spawned, descendants, raised

    def test_a_signal_at_any_point_of_the_release_ends_the_anchors_session(self) -> None:
        for stop_at in ("spawn", "handoff", "deadline"):
            with self.subTest(stop_at):
                got, asked, spawned, _, _ = self.anchored(stop_at)
                self.assertEqual(len(spawned), 3, "the far side, the anchor, the far stop")
                self.assertEqual((got, asked), (signal.SIGTERM, [str(spawned[0].pid)]))

    def test_a_release_that_ends_at_its_deadline_or_in_error_ends_the_anchors_session(self) -> None:
        got, asked, spawned, _, raised = self.anchored("timeout")
        self.assertEqual((got, asked, len(spawned), raised), (None, [], 2, None))
        # The timeout's diagnostic cannot be written (a full disk under the run log): the error goes
        # on, and the anchor ends all the same.
        _, _, _, _, raised = self.anchored("enospc")
        self.assertIsInstance(raised, OSError)

    def test_a_pid_line_still_in_the_pipe_is_read_before_the_stop_and_releases_nothing(self) -> None:
        # The far side has written its pid, but the leg has not read the line yet when the signal
        # lands: the stop still names that pid, never kills the far shell alone -- and the read that
        # finds it is the stop's, which never releases the body (THE ACKNOWLEDGEMENT).
        real = select.select
        fired: list[bool] = []

        def late(*args: Any) -> Any:
            if not fired:
                fired.append(True)
                time.sleep(0.5)
                os.kill(os.getpid(), signal.SIGTERM)
            return real(*args)

        children, popen = self.spawned()
        with tempfile.TemporaryDirectory() as tmp, popen, mock.patch.object(leg.select, "select", late):
            witness = os.path.join(tmp, "witness")
            got, asked, said = self.stream(f"touch {shlex.quote(witness)}\nsleep 2\n")
            children[0].wait(timeout=10)
            self.assertFalse(os.path.exists(witness), "the stop's read released the body")
        pid = str(children[0].pid)
        self.assertEqual((got, asked), (signal.SIGTERM, [pid]))
        self.assertIn(f"ending the far side (pid {pid})", said)

    def far_stop(self, pid: int, token: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([self.bash, "-s", "--", *words(leg.STOP_ARGS, pid=str(pid), token=token, bound="10")],
                              input="BOX=box\n" + NAMED_ARGS + leg.STOP,
                              capture_output=True, text=True, timeout=60)

    def test_far_stop_during_queued_reader_publication(self) -> None:
        # Stall just before/after the guardian gets the pid, until the actual far stop's
        # TERM has reached group.run. A pipe or a sleep alone cannot prove that ordering.
        for stage in ("before", "after", "legacy"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fw = root / "fw"
                fw.write_text(f"""#!/bin/sh
if [ ! -f first ]; then touch first; printf '%s\\n' '{json.dumps([running()])}'; exit; fi
sleep 30 &
echo "$$ $!" > reader
wait
""")
                fw.chmod(0o755)
                (root / "testbox").mkdir()
                script = root / "judge"
                script.write_text("""import signal, sys, time, pathlib
from ludics.fleetworker import group, slot
if sys.argv[-1] == 'legacy':
    current = slot.cmd_slot
    slot.cmd_slot = lambda cfg, args: current(cfg, args)
invoke = group.run
def budget(command, deadline, *args, **kwargs):
    if list(pathlib.Path('testbox').glob('waiting.*')):
        pathlib.Path('budget').write_text(str(deadline))
    return invoke(command, deadline, *args, **kwargs)
group.run = budget
end = group.end_group
def finish(pgid, grace, leader):
    end(pgid, grace, leader)
    if leader.returncode is not None: pathlib.Path('reaped').touch()
group.end_group = finish
tell, install = group._tell, signal.signal
received = False
def observe(sig, handler):
    def handle(*args):
        global received
        received = True
        return handler(*args)
    return install(sig, handle if sig == signal.SIGTERM and callable(handler) else handler)
signal.signal = observe
def barrier(fd, message):
    if message == b'D' or not list(pathlib.Path('testbox').glob('waiting.*')):
        return tell(fd, message)
    if sys.argv[-1] == 'after':
        tell(fd, message)
    for _ in range(500):
        if pathlib.Path('reader').exists():
            pathlib.Path('paused').touch()
        if received: break
        time.sleep(.02)
    if received: pathlib.Path('stopped').touch()
    if sys.argv[-1] != 'after':
        tell(fd, message)
group._tell = barrier
""" + leg.GATE_PY)
                env = {k: v for k, v in os.environ.items() if not k.startswith(("FLEET_", "ISSUE_WAVE_"))}
                env.update(FLEET_LOCAL_BOX="testbox", FLEET_BOXES="testbox", FLEET_SLOT_STATE=tmp, ISSUE_WAVE_STATE=tmp)
                shell = """trap 'stopped=1' TERM
"$1" "$2" verdict "$3" it '' testbox correctness /h/wt 25 0.1 "$3" execution slot --wait 20 -- true "$4"
echo "$?" > status
"""
                with (root / "testbox/slot.1").open("w") as lock, (root / "log").open("w") as log:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    proc = subprocess.Popen([self.bash, "-c", shell, "far", PY, str(script), str(fw), stage, "token=t0kfar"],
                                            cwd=tmp, env=env, stdout=log, stderr=log)
                    try:
                        for _ in range(200):
                            if proc.poll() is not None or (root / "paused").exists():
                                break
                            time.sleep(.05)
                        self.assertTrue((root / "paused").exists(), (root / "log").read_text())
                        pids = [int(n) for n in (root / "reader").read_text().split()]
                        done = self.far_stop(proc.pid, "t0kfar")
                        self.assertEqual(done.returncode, 0, done.stderr)
                        proc.wait(timeout=10)
                        self.assertTrue((root / "stopped").exists())
                        self.assertTrue((root / "reaped").exists())
                        self.assertLessEqual(float((root / "budget").read_text()), slot.QUEUE_STALE / 2)
                        self.assertEqual((root / "status").read_text().strip(), "143")
                        self.assertFalse(any(running_pid(pid) for pid in pids))
                        self.assertNotIn("its run left process", done.stderr)
                        self.assertEqual(list((root / "testbox").glob("waiting.*")), [])
                    finally:
                        if proc.poll() is None:
                            self.far_stop(proc.pid, "t0kfar")
                            proc.wait(timeout=15)

    def test_the_far_stop_ends_the_wrapper_and_the_far_shell_winds_down(self) -> None:
        # A far shell as LEG runs it: TERM deferred by its trap while its `execution slot` child runs.
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            far = ("trap 's=1' TERM\n"
                   "bash -c 'trap \"exit 143\" TERM; while :; do sleep 0.1; done' wrapper execution slot\n"
                   'echo "wrapper=$? s=$s" > "$1"\n')
            proc = subprocess.Popen([self.bash, "-c", far, "far", out, "token=t0kfar"])
            try:
                time.sleep(0.5)
                done = self.far_stop(proc.pid, "t0kfar")
                proc.wait(timeout=30)
            finally:
                if proc.poll() is None:
                    subprocess.run(["pkill", "-P", str(proc.pid)], check=False)
                    proc.kill()
                    proc.wait()
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("SIGTERM to the leg's wrapper", done.stderr)
            self.assertIn(f"the leg (pid {proc.pid}) has ended", done.stderr)
            self.assertEqual(Path(out).read_text(), "wrapper=143 s=1\n")

    def test_the_far_stop_ends_what_left_the_wrappers_group(self) -> None:
        # THE ESCAPED (ludics-lite#816): the runner's child in a group of its own, as test-run.sh
        # runs dune, survives the wrapper's end; the far stop ends it once the far shell has ended.
        with tempfile.TemporaryDirectory() as tmp:
            esc = os.path.join(tmp, "esc")
            wrapper = ("perl -e 'setpgrp(0, 0); exec qw(sleep 120)' & echo $! > \"$0\"; "
                       "trap 'exit 143' TERM; while :; do sleep 0.1; done")
            far = ("trap 's=1' TERM\n"
                   f"bash -c {shlex.quote(wrapper)} {shlex.quote(esc)} execution slot\n"
                   "echo \"wrapper=$?\"\n")
            proc = subprocess.Popen([self.bash, "-c", far, "far", "token=t0kesc"])
            pid = 0
            try:
                for _ in range(100):
                    if os.path.exists(esc) and os.path.getsize(esc):
                        break
                    time.sleep(0.1)
                pid = int(Path(esc).read_text())
                time.sleep(0.3)
                done = self.far_stop(proc.pid, "t0kesc")
                proc.wait(timeout=30)
                gone = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(f"its run left process(es) {pid} running, which the wrapper's group kill did not reach",
                              done.stderr)
                self.assertIn(f"the leg's run has ended: process(es) {pid} too (TERM)", done.stderr)
                self.assertFalse(gone.stdout.strip() and not gone.stdout.strip().startswith("Z"),
                                 f"the escaped {pid} still runs: {done.stderr}")
            finally:
                if proc.poll() is None:
                    subprocess.run(["pkill", "-P", str(proc.pid)], check=False)
                    proc.kill()
                    proc.wait()
                if pid:
                    with contextlib.suppress(OSError):
                        os.kill(pid, signal.SIGKILL)

    def test_a_pid_that_no_longer_carries_the_token_is_left_alone(self) -> None:
        proc = subprocess.Popen(["sleep", "5"])
        try:
            done = self.far_stop(proc.pid, "t0kfar")
            self.assertEqual(done.returncode, 0)
            self.assertIn("nothing was signalled", done.stderr)
            self.assertIsNone(proc.poll())
        finally:
            proc.kill()
            proc.wait()


class RecordCheckout(unittest.TestCase):
    """THE RECORD'S CHECKOUT (ludics-lite#749): a record that names a checkout refuses another
    --worktree, lexically, before anything reaches the box."""

    def run_leg(self, worktree: str, checkout: str | None) -> tuple[int, str, mock.Mock]:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent", "FLEET_BOXES": "agent testbox"},
                          host="agent")
        record = standing(state="launching")
        if checkout is not None:
            record["checkout"] = checkout
        out = io.StringIO()
        streamed = mock.Mock(return_value=0)
        with mock.patch.object(leg, "stream", streamed), contextlib.redirect_stdout(out):
            rc = leg.run_leg(cfg, "it", record, [], ["tools/check.sh"], "testbox", "/h/co", worktree, "origin", "main", "", "300")
        assert isinstance(rc, int)
        return rc, out.getvalue(), streamed

    def test_another_worktree_is_refused_naming_the_recorded_one(self) -> None:
        # THE PATHS (execution.py): the path is printed as one shell word, quoted where it needs it.
        for worktree, shown in [("/h/wts/other", "/h/wts/other"), ("/h/wts/w1/..", "/h/wts/w1/.."),
                                ("~/wts/w1", "'~/wts/w1'"), ("/h/wts/w1\\", "'/h/wts/w1\\'"),
                                ("/h/wts/w 1", "'/h/wts/w 1'")]:
            with self.subTest(worktree=worktree):
                rc, said, streamed = self.run_leg(worktree, "/h/wts/w1")
                self.assertEqual(rc, 1)
                self.assertEqual(said, f"EXECUTION LEG REFUSED: --worktree {shown} is not it's recorded checkout /h/wts/w1"
                                       " on testbox (ludics-lite#749: a leg moves only its own record's worktree); nothing ran\n")
                streamed.assert_not_called()

    def test_the_recorded_one_or_no_record_checkout_runs(self) -> None:
        for worktree, checkout in [("/h/wts/w1", "/h/wts/w1"), ("/h/wts/w1/", "/h/wts/w1"), ("/h/wts/w1", "/h/wts/w1//"),
                                   ("/anywhere", None)]:
            with self.subTest(worktree=worktree, checkout=checkout):
                rc, _, streamed = self.run_leg(worktree, checkout)
                self.assertEqual(rc, 0)
                streamed.assert_called_once()


class HoldInWorktree(unittest.TestCase):
    def test_the_default_checkout_is_the_current_directorys_under_a_callers_git_dir(self) -> None:
        root = os.path.realpath(tempfile.mkdtemp(prefix="leg-hold-"))
        self.addCleanup(shutil.rmtree, root)
        for name in ("repo", "other"):
            subprocess.run(["git", "init", "-q", os.path.join(root, name)], check=True)
        os.mkdir(os.path.join(root, "repo", "sub"))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(os.path.join(root, "repo", "sub"))
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with (mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(root, "other", ".git")}),
              mock.patch.object(leg, "cmd_leg", return_value=0) as ran):
            self.assertEqual(leg.hold_in_worktree(cfg, "m", "main", "", "/w", None, ["true"]), 0)
        args = ran.call_args.args[1]
        self.assertEqual(args[args.index("--checkout") + 1], os.path.join(root, "repo"))


class LegBudget(unittest.TestCase):
    """THE HOLD'S DEADLINE (registry.py, ludics#1755): a measurement leg's release carries its runs' bounds."""

    def test_the_release_carries_a_measurements_deadline_once_per_run(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent", "FLEET_BOXES": "agent testbox"},
                          host="agent")
        cases: tuple[tuple[str, list[str], str, int | None], ...] = (
            ("measurement", ["--deadline", "900"], "", 900), ("measurement", ["--deadline", "900"], "/p.patch", 1800),
            ("measurement", [], "", None), ("correctness", ["--deadline", "900"], "", None))
        for kind, flags, control, want in cases:
            with self.subTest(kind=kind, flags=flags, control=control):
                record = standing(state="launching")
                record["request"] = {**record["request"], "kind": kind}
                streamed, released = mock.Mock(return_value=0), mock.Mock(return_value=Done(0, ""))
                with mock.patch.object(leg, "stream", streamed), mock.patch.object(execution, "release_leg", released), \
                        mock.patch.object(leg, "put_file", return_value=Done(0, "")), contextlib.redirect_stdout(io.StringIO()):
                    leg.run_leg(cfg, "it", record, flags, ["tools/check.sh"], "testbox", "/h/co", "/h/wt", "origin", "main",
                                control, "300")
                    streamed.call_args.kwargs["gate"].release(mock.Mock())
                self.assertEqual(released.call_args.kwargs["deadline"], want)

    def test_only_window_legs_report_and_a_failed_report_preserves_the_status(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent", "FLEET_BOXES": "agent testbox"},
                          host="agent")
        for kind, window in (("correctness", False), ("measurement", False), ("measurement", True)):
            record = standing(state="launching")
            record["request"] = {**record["request"], "kind": kind}
            if window:
                record["window"] = True

            def stream(*args: Any, gate: leg.Gate, **kwargs: Any) -> int:
                gate.release(mock.Mock())
                if gate.ended is not None:
                    gate.ended()
                return 125

            with self.subTest(kind=kind, window=window), mock.patch.object(leg, "stream", stream), \
                    mock.patch.object(execution, "release_leg") as released, mock.patch.object(execution, "end_leg", return_value=124) as end, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                rc = leg.run_leg(cfg, "it", record, [], ["tools/check.sh"], "testbox", "/h/co", "/h/wt", "origin", "main", "", "300")
                self.assertEqual(rc, 125)
                if window:
                    attempt = released.call_args.kwargs["attempt"]
                    self.assertRegex(attempt, r"^[0-9a-f]{16}$")
                    end.assert_called_once_with(cfg, "it", "testbox", attempt)
                    self.assertIn("WARNING", err.getvalue())
                else:
                    end.assert_not_called()
                    self.assertEqual(err.getvalue(), "")


class LegSlotWait(unittest.TestCase):
    """A correctness leg's slot --wait defaults to LEG_SLOT_WAIT, not the slot's 600 s (ludics#1620)."""

    def wrap(self, flags: list[str]) -> list[str]:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent", "FLEET_BOXES": "agent testbox"},
                          host="agent")
        streamed = mock.Mock(return_value=0)

        def far_argv(_cfg: object, _box: str, words: list[str]) -> list[str]:
            return words

        with mock.patch.object(leg, "stream", streamed), mock.patch.object(leg, "far_argv", far_argv), \
                contextlib.redirect_stdout(io.StringIO()):
            leg.run_leg(cfg, "it", standing(state="launching"), flags, ["tools/check.sh"], "testbox", "/h/co", "/h/wt",
                        "origin", "main", "", "300")
        argv: list[str] = streamed.call_args.args[0]
        given, rest = sent(argv)
        return rest[: int(given["nwrap"])]

    def test_no_wait_given_waits_an_hour_and_a_given_one_stands(self) -> None:
        # --wait-window is the leg's own, never its far slot's (THE YIELD): the slot would wait out a
        # window holding the worktree.
        self.assertEqual(self.wrap(["--wait-window"]), ["execution", "slot", "--wait", leg.LEG_SLOT_WAIT])
        self.assertEqual(self.wrap(["--wait-window=30", "--cpu"]), ["execution", "slot", "--wait", leg.LEG_SLOT_WAIT, "--cpu"])
        self.assertEqual(self.wrap(["--wait", "60", "--cpu"]), ["execution", "slot", "--wait", "60", "--cpu"])


class BackendPin(unittest.TestCase):
    """THE BACKEND PIN (ludics-lite#766): .github/fleet-leg's grammar, and which argv pins."""

    bash = shutil.which("bash") or "/bin/bash"
    PINS = "# pins\n\npin-flag --expect-backend\npin-env OCANNL_BACKEND\n"

    def pin(self, text: str, gpu: str, *argv: str) -> tuple[int, str]:
        done = subprocess.run([self.bash, "-c", leg.PIN + 'backend_pin "$@"', "x", text, gpu, *argv],
                              capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_a_pinned_or_cpu_leg_runs(self) -> None:
        for gpu, argv in [("0", ["tools/t.sh", "run"]),
                          ("1", ["tools/t.sh", "run", "--expect-backend", "cuda"]),
                          ("1", ["tools/t.sh", "run", "--expect-backend=hip", "@runtest"]),
                          ("1", ["env", "OCANNL_BACKEND=cuda", "tools/t.sh", "bisect", "a", "b"]),
                          ("1", ["env", "X=1", "OCANNL_BACKEND=metal", "tools/t.sh"]),
                          ("1", ["env", "OTHER=", "OCANNL_BACKEND=cuda", "tools/t.sh"]),
                          ("1", ["env", "OCANNL_BACKEND=", "OCANNL_BACKEND=hip", "tools/t.sh"]),
                          # ludics#864: a leading env pin carries a shell composite.
                          ("1", ["env", "OCANNL_BACKEND=cuda", "bash", "-c", "tools/t.sh run $(cat list)"])]:
            with self.subTest(gpu=gpu, argv=argv):
                self.assertEqual(self.pin(self.PINS, gpu, *argv), (0, ""))

    def test_an_unpinned_gpu_leg_is_refused_naming_the_pins(self) -> None:
        for argv in [["tools/t.sh", "run"], ["tools/t.sh", "run", "--expect-backend"],
                     ["tools/t.sh", "run", "--expect-backend="], ["tools/t.sh", "--", "--expect-backend", "cuda"],
                     ["tools/t.sh", "OCANNL_BACKEND=cuda"], ["env", "OCANNL_BACKEND=", "tools/t.sh"],
                     ["env", "tools/t.sh", "OCANNL_BACKEND=cuda"],
                     ["env", "OCANNL_BACKEND=cuda", "OCANNL_BACKEND=", "tools/t.sh"],
                     ["env", "OCANNL_BACKEND=cuda"], ["env", "X=1", "OCANNL_BACKEND=cuda"],
                     ["env", "OCANNL_BACKEND=cuda", "1=x"], ["env", "OCANNL_BACKEND=cuda", "a-b=c", "=d"]]:
            with self.subTest(argv=argv):
                rc, why = self.pin(self.PINS, "1", *argv)
                self.assertEqual(rc, 1)
                self.assertEqual(why, "this leg may hold the GPU (no --cpu), but its runner pins no backend, and"
                                      " .github/fleet-leg asks for one of: --expect-backend <backend>,"
                                      " env OCANNL_BACKEND=<backend>; pin it (as words of the runner's own argv)."
                                      ' In a runner request, use {"leg_options":["--cpu"]} for a correctness leg that'
                                      ' holds no GPU (replacing any --gpu), or {"leg_options":["--reads-no-config"]}'
                                      " for a runner that reads no project configuration. Keep other entries in leg_options."
                                      " In a full leg command, put the option before --."
                                      " Send the refusal log to the coordinator before resubmitting an assignment."
                                      " To reassign the same correctness request, the coordinator reconciles it to reserved"
                                      " after verifying that nothing ran and no process remains")

    def test_a_shell_composite_is_refused_naming_the_form_that_carries_its_pin(self) -> None:
        # ludics#864 (gh-ocannl-1687): the pin inside the -c string is one word to the reader.
        for argv, shell in [(["bash", "-c", "OCANNL_BACKEND=cuda tools/t.sh run --expect-backend cuda"], "bash"),
                            (["/bin/sh", "-ec", "tools/t.sh run --expect-backend cuda"], "sh"),
                            (["zsh", "-c", "tools/t.sh"], "zsh")]:
            with self.subTest(argv=argv):
                rc, why = self.pin(self.PINS, "1", *argv)
                self.assertEqual(rc, 1)
                self.assertIn(f"; pin it (as words of the runner's own argv); a pin inside a {shell} -c string is no"
                              f" word of the argv: lead with it, env OCANNL_BACKEND=<backend> {shell} -c '...', or"
                              " keep that leading env pin and give the runner a list or script as a file,"
                              " --file <local file> and the runner word {file}.", why)
        rc, why = self.pin("pin-flag --expect-backend\n", "1", "bash", "-c", "tools/t.sh --expect-backend cuda")
        self.assertEqual(rc, 1)
        self.assertIn("a pin inside a bash -c string is no word of the argv: run the runner itself, its pin among its"
                      " words, and give it a list or script as a file", why)
        # A shell given a script file, or a long option, is no -c composite: the plain refusal.
        for argv in [["bash", "tools/t.sh"], ["bash", "--norc", "tools/t.sh"]]:
            with self.subTest(argv=argv):
                self.assertNotIn(" -c string", self.pin(self.PINS, "1", *argv)[1])

    def test_a_file_with_no_pin_asks_for_none(self) -> None:
        self.assertEqual(self.pin("# nothing yet\n", "1", "tools/t.sh"), (0, ""))
        self.assertEqual(self.pin("", "1", "tools/t.sh"), (0, ""))

    def test_a_slot_plan_line_is_read_and_asks_for_no_pin(self) -> None:
        for line in ["slot-plan tools/fleet-slot-plan.sh", "slot-plan plan", "slot-plan a.b/c-d_e/f"]:
            with self.subTest(line=line):
                self.assertEqual(self.pin(f"{line}\n", "1", "tools/t.sh"), (0, ""))
                self.assertEqual(self.pin(f"{self.PINS}{line}\n", "0", "tools/t.sh"), (0, ""))
        done = subprocess.run([self.bash, "-c", leg.PIN + 'pin_grammar "$1" && printf "[%s]" "$pin_plan"', "x",
                               f"{self.PINS}slot-plan tools/p.sh\n"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, "[tools/p.sh]"))

    def test_a_run_report_line_is_read_and_asks_for_no_pin(self) -> None:
        """ludics#829: THE RUN REPORT's path, by the slot plan's grammar, at most one."""
        self.assertEqual(self.pin("run-report tools/report.sh\n", "1", "tools/t.sh"), (0, ""))
        done = subprocess.run([self.bash, "-c", leg.PIN + 'pin_grammar "$1" && printf "[%s][%s]" "$pin_plan" "$pin_report"', "x",
                               f"{self.PINS}slot-plan tools/p.sh\nrun-report tools/r.sh\n"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, "[tools/p.sh][tools/r.sh]"))
        for line in ["run-report", "run-report /abs/r", "run-report ../r", "run-report a/./r", "run-report -r",
                     "run-report a b", "run-report a$b"]:
            with self.subTest(line=line):
                rc, why = self.pin(f"# ok\n{line}", "0", "tools/t.sh")
                self.assertEqual(rc, 1)
                self.assertTrue(why.startswith(f".github/fleet-leg line 2 is not one the fleet reads ({line})"), why)
        rc, why = self.pin("run-report p\nrun-report q\n", "0", "tools/t.sh")
        self.assertEqual(rc, 1)
        self.assertIn("line 2 is not one the fleet reads (run-report q)", why)

    def test_owed_record_uses_the_run_report_path_grammar(self) -> None:
        self.assertEqual(self.pin("run-report tools/report.sh\nowed-record tools/owed.sh\n", "1", "tools/t.sh"), (0, ""))
        for suffix in ("", " /abs", " ../up", " a/./b", " -option", " a b", " a$b"):
            with self.subTest(suffix=suffix):
                line = f"owed-record{suffix}"
                rc, why = self.pin(f"# fixture\n{line}", "0", "tools/t.sh")
                self.assertEqual(rc, 1)
                self.assertIn(f"line 2 is not one the fleet reads ({line})", why)
        rc, why = self.pin("owed-record a\nowed-record b\n", "0", "tools/t.sh")
        self.assertEqual(rc, 1)
        self.assertIn("line 2 is not one the fleet reads (owed-record b)", why)

    def test_a_fail_lines_line_is_one_command_as_written(self) -> None:
        """ludics#1040: THE FAILING LINES' command, the rest of its line, at most one."""
        def read(text: str) -> tuple[int, str]:
            done = subprocess.run([self.bash, "-c", leg.PIN + 'pin_grammar "$1" && printf "[%s]" "$pin_fail"', "x", text],
                                  capture_output=True, text=True)
            return done.returncode, done.stdout
        cmd = """grep -E 'FAIL:|: false'  "$(tools/t.sh paths run last)/log" # its   own"""
        for line in [f"fail-lines {cmd}", f"  fail-lines \t {cmd} \t ", f"fail-lines\t{cmd}"]:
            with self.subTest(line=line):
                self.assertEqual(read(f"{self.PINS}{line}\nrun-report tools/r.sh\n"), (0, f"[{cmd}]"))
                self.assertEqual(self.pin(f"{line}\n", "1", "tools/t.sh"), (0, ""))
        self.assertEqual(read(self.PINS), (0, "[]"))
        # (A CR comes back as a newline: the output is read in text mode.)
        for text, bad in [("fail-lines\n", "(fail-lines): "), ("fail-lines   \n", "(fail-lines): "),
                          ("fail-lines a\nfail-lines b\n", "line 2 is not one the fleet reads (fail-lines b): "),
                          ("fail-lines grep x log\r\n", "(fail-lines grep x log\n): "), ("fail-linesx y\n", "(fail-linesx y): ")]:
            with self.subTest(text=text):
                rc, why = self.pin(text, "0", "tools/t.sh")
                self.assertEqual(rc, 1)
                self.assertIn(bad, why)

    def test_project_floor_is_whole_unique_and_parsed_even_for_cpu(self) -> None:
        for value in ["0", "30", "00030", "999999999999999999999999"]:
            self.assertEqual(self.pin(f"min-free-gib {value}\n", "0", "true"), (0, ""))
        for line in ["min-free-gib", "min-free-gib -1", "min-free-gib 1.5", "min-free-gib lots",
                     "min-free-gib 30 extra", "min-free-gib 30 # comment", "min-free-gib 0\nmin-free-gib 30"]:
            with self.subTest(line=line):
                rc, why = self.pin(line, "0", "true")
                self.assertEqual(rc, 1)
                self.assertIn("not one the fleet reads", why)

    def test_a_line_the_leg_cannot_read_refuses_even_a_cpu_leg(self) -> None:
        for line in ["pin-flagg --x", "pin-flag", "pin-flag x", "pin-flag --", "pin-flag --x=y", "pin-flag --x # c",
                     "pin-env 9X", "pin-env A-B", "pin-env", "slot-plan", "slot-plan /abs/p", "slot-plan ../p",
                     "slot-plan a/../p", "slot-plan ./p", "slot-plan a/./p", "slot-plan a//p", "slot-plan a/",
                     "slot-plan -p", "slot-plan a b", "slot-plan a$b", "slot-plan ..", "slot-plan a/.."]:
            with self.subTest(line=line):
                rc, why = self.pin(f"# ok\n{line}", "0", "tools/t.sh")
                self.assertEqual(rc, 1)
                self.assertTrue(why.startswith(f".github/fleet-leg line 2 is not one the fleet reads ({line})"), why)
        rc, why = self.pin("slot-plan p\nslot-plan q\n", "0", "tools/t.sh")
        self.assertEqual(rc, 1)
        self.assertEqual(why, ".github/fleet-leg line 2 is not one the fleet reads (slot-plan q): pin-flag <option>,"
                              " pin-env <NAME>, one slot-plan <path in the worktree>, one run-report <path in the worktree>,"
                              " one owed-record <path in the worktree>, one fail-lines <shell command>, one min-free-gib <GiB>, one run-writes-gib <GiB> (1-9 digits),"
                              " one stop-grace <seconds> (1-4 digits), one merge-check <need> <shell command> a need,"
                              f" requires-grammar <N> as the first of them (this reader reads grammar {grammar.VERSION}), a # comment or a blank line")


class GrammarFloor(unittest.TestCase):
    """THE GRAMMAR FLOOR (grammar.py, ludics#936) in .github/fleet-leg: a file requiring a grammar
    above the sending checkout's is refused on that floor, never on a line the reader cannot read."""

    bash = shutil.which("bash") or "/bin/bash"
    # A reader one version on, for which min-free-gib is grammar 2's directive: the shape of the
    # next directive's PR, rendered over this checkout's PIN as grammar.py's tables would render it.
    NEXT = "FLEET_LEG_GRAMMAR=2 FLEET_LEG_SINCE='min-free-gib=2'\n"

    def pin(self, text: str, gpu: str = "0", reader: str = "") -> tuple[int, str]:
        done = subprocess.run([self.bash, "-c", leg.PIN + reader + 'backend_pin "$@"', "x", text, gpu, "tools/t.sh"],
                              capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_disk_policy_uses_the_leg_grammar(self) -> None:
        header = "requires-grammar 3\n"
        self.assertEqual(leg.disk_policy(header + "min-free-gib 42\nrun-writes-gib 031"), leg.DiskPolicy("42", 31))
        self.assertEqual(leg.disk_policy(header + "run-writes-gib 0"), leg.DiskPolicy())
        self.assertIn("requires-grammar 3", leg.disk_policy("run-writes-gib 1").problem)
        for value in ("1\nrun-writes-gib 1", "-1", "1234567890", "1 extra", "1.5", "1\0", ""):
            with self.subTest(value=value):
                self.assertTrue(leg.disk_policy(header + "run-writes-gib " + value).problem)

    def test_a_merge_check_is_one_shell_command_for_each_need(self) -> None:
        """mergecheck.py's THE DECLARATION: the rest of the line as written, and a leg that reads it does nothing with it."""
        header = "requires-grammar 7\n"
        text = header + " merge-check\tcc-full   tools/c.sh  \"$@\" || exit 2; echo 'a  b' \nmerge-check cc x cc\npin-flag --b\n"
        self.assertEqual(leg.merge_checks(text), {"cc-full": "tools/c.sh  \"$@\" || exit 2; echo 'a  b'", "cc": "x cc"})
        self.assertEqual(leg.disk_policy(text), leg.DiskPolicy())
        self.assertEqual(self.pin(text)[0], 0)
        self.assertEqual(leg.merge_checks("pin-flag --b\n"), {})
        self.assertIn("open it with requires-grammar 7", leg.disk_policy("merge-check cc x").problem)
        for line in ("merge-check", "merge-check cc", "merge-check -x y", "merge-check a/b y", "merge-check cc x\r",
                     "merge-check cc x\nmerge-check cc y"):
            with self.subTest(line=line):
                self.assertIn("is not one the fleet reads (merge-check", leg.disk_policy(header + line).problem)
                self.assertEqual(leg.merge_checks(header + line), {})

    def test_the_pin_renders_this_checkouts_version_and_table(self) -> None:
        since = " ".join(f"{d}={v}" for d, v in sorted(grammar.FLEET_LEG_SINCE.items()))
        self.assertTrue(leg.PIN.startswith(f"FLEET_LEG_GRAMMAR={grammar.VERSION} FLEET_LEG_SINCE='{since}'\n"), leg.PIN[:80])
        self.assertTrue(all(1 < v <= grammar.VERSION for v in [*grammar.FLEET_LEG_SINCE.values(), *grammar.MERGE_BUILD_SINCE.values()]))

    def test_an_older_reader_refuses_a_new_directive_on_the_floor(self) -> None:
        later = grammar.VERSION + 1  # the live reader is the older one
        for text in [f"requires-grammar {later}\nstop-grace 30\n", "# c\n\nrequires-grammar 999\nstop-grace 30\npin-flag --x\n"]:
            for gpu in ["0", "1"]:
                with self.subTest(text=text, gpu=gpu):
                    rc, why = self.pin(text, gpu)
                    self.assertEqual(rc, 1)
                    self.assertRegex(why, rf"^\.github/fleet-leg requires grammar ({later}|999) \(line [13]\), and the skills checkout"
                                          rf" that sent this leg or run reads fleet-leg grammar {grammar.VERSION}: refresh it \(fleet-worker\.sh refresh")
                    self.assertNotIn("stop-grace", why)

    def test_a_met_floor_reads_the_file_as_before(self) -> None:
        self.assertEqual(self.pin("requires-grammar 1\npin-flag --x\nmin-free-gib 30\n", "1"),
                         (1, self.pin("pin-flag --x\nmin-free-gib 30\n", "1")[1]))
        done = subprocess.run([self.bash, "-c", leg.PIN + 'pin_grammar "$1" && printf "[%s][%s]" "$pin_owed" "$pin_floor"',
                               "x", "# c\nrequires-grammar 1\nowed-record tools/o.sh\nmin-free-gib 30\n"],
                              capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, "[tools/o.sh][30]"))
        # A met floor is no licence: a line this reader cannot read still refuses, as without one.
        rc, why = self.pin("requires-grammar 1\nstart-grace 30\n")
        self.assertEqual(rc, 1)
        self.assertTrue(why.startswith(".github/fleet-leg line 2 is not one the fleet reads (start-grace 30)"), why)

    def test_a_file_the_commit_lists_and_git_cannot_read_is_no_absent_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run([*git, "init", "-q"], check=True)
            os.mkdir(os.path.join(tmp, ".github"))
            Path(tmp, ".github", "fleet-leg").write_text("requires-grammar 8\nstop-grace 5\n", encoding="utf-8")
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "c"], check=True)
            blob = subprocess.run([*git, "rev-parse", "HEAD:.github/fleet-leg"], check=True, capture_output=True, text=True).stdout.strip()

            def read(sha: str) -> tuple[int, str]:
                done = subprocess.run([self.bash, "-c", leg.PIN + 'fleet_leg_read "$@"', "x", tmp, sha], capture_output=True, text=True)
                return done.returncode, done.stdout

            self.assertEqual(read("HEAD"), (0, "requires-grammar 8\nstop-grace 5"))
            os.unlink(os.path.join(tmp, ".git", "objects", blob[:2], blob[2:]))
            self.assertEqual(read("HEAD"), (1, f"cannot read .github/fleet-leg at HEAD in {tmp} (above)"))
            subprocess.run([*git, "rm", "-q", "--cached", ".github/fleet-leg"], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
            self.assertEqual(read("HEAD"), (2, ""))

    def test_a_stop_grace_is_one_whole_number_of_at_most_four_digits(self) -> None:
        """graces.py's THE PROJECT'S LINE."""
        header = "requires-grammar 8\n"
        for value in ("0", "35", "9999"):
            done = subprocess.run([self.bash, "-c", leg.PIN + 'pin_grammar "$1" && printf "[%s]" "$pin_grace"', "x",
                                   f"{header}pin-flag --x\n stop-grace\t{value} \n"], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout), (0, f"[{value}]"))
        for line in ("stop-grace", "stop-grace x", "stop-grace -1", "stop-grace 1.5", "stop-grace 5s", "stop-grace 5 s", "stop-grace 12345",
                     "stop-grace 5\r", "stop-grace 5\nstop-grace 5"):
            with self.subTest(line=line):
                rc, why = self.pin(header + line)
                self.assertEqual(rc, 1)
                self.assertIn("is not one the fleet reads (stop-grace", why)
        self.assertIn("open it with requires-grammar 8", self.pin("stop-grace 5")[1])

    def test_a_tested_commit_whose_stop_grace_is_not_the_settled_one_refuses(self) -> None:
        """graces.py's THE LEG'S CHECK, and what the wrappers are handed."""
        start = leg.LEG.index("# THE LEG'S CHECK")
        check = leg.LEG[start:leg.LEG.index("# With no site override", start)]
        ten, sixty = ["FLEET_GRACE_SETTLED=line:10", "FLEET_RUNNER_GRACE=10"], ["FLEET_GRACE_SETTLED=line:60", "FLEET_RUNNER_GRACE=60"]
        for settled, line, want in (("default:10", "", ["FLEET_GRACE_SETTLED=default:10"]), ("line:60", "", sixty),
                                    ("line:60", "60", sixty), ("line:60", "0060", sixty), ("default:10", "10", ten),
                                    ("given:7", "60", ["FLEET_GRACE_SETTLED=given:7", "FLEET_RUNNER_GRACE=7"]),
                                    ("default:10", "60", None), ("default:10", "08", None), ("line:60", "20", None), ("line:60", "10", None)):
            with self.subTest(settled=settled, line=line):
                done = subprocess.run([self.bash, "-c", 'refuse() { printf "%s" "$1"; exit 1; }; FLEET_FORWARD=(); sha=abc grace_settled=$1 pin_grace=$2\n' + check + 'printf "%s\\n" "${FLEET_FORWARD[@]}"', "x", settled, line], capture_output=True, text=True)
                self.assertEqual(done.stderr, "")
                if want is not None:
                    self.assertEqual((done.returncode, done.stdout.splitlines()), (0, want))
                    continue
                self.assertEqual(done.returncode, 1)
                for part in (f"abc states stop-grace {line} ", f"settled on {settled.partition(':')[2]} s", "from a checkout at that commit",
                             f"or give FLEET_RUNNER_GRACE={int(line)}; nothing ran"):
                    self.assertIn(part, done.stdout)

    def test_a_newer_reader_accepts_its_directive_under_the_floor_and_asks_for_it_without(self) -> None:
        self.assertEqual(self.pin("requires-grammar 2\nmin-free-gib 30\n", reader=self.NEXT), (0, ""))
        for text in ["min-free-gib 30\n", "requires-grammar 1\nmin-free-gib 30\n"]:
            with self.subTest(text=text):
                rc, why = self.pin(text, reader=self.NEXT)
                self.assertEqual(rc, 1)
                self.assertIn("uses min-free-gib, which fleet-leg grammar 2 introduced, but the file requires grammar 1:"
                              " open it with requires-grammar 2", why)
        rc, why = self.pin("requires-grammar 3\nmin-free-gib 30\n", reader=self.NEXT)
        self.assertEqual(rc, 1)
        self.assertIn("reads fleet-leg grammar 2: refresh it", why)

    def refresh_grammar(self, repo: str) -> str:
        start = farside.REFRESH.index("grammar=unversioned")
        script = 'repo="$1"\n' + farside.REFRESH[start:farside.REFRESH.index('\nif [ "$before"', start)] + '\nprintf %s "$grammar"'
        return subprocess.run([self.bash, "-c", script, "x", repo], capture_output=True, text=True, check=True).stdout

    def test_refresh_reports_the_boxs_own_version(self) -> None:
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(grammar.__file__))))
        self.assertEqual(self.refresh_grammar(here), str(grammar.VERSION))
        with tempfile.TemporaryDirectory(prefix="ludics-grammar.") as tmp:
            self.assertEqual(self.refresh_grammar(tmp), "unversioned")
            os.makedirs(os.path.join(tmp, "lib", "ludics"))
            for body in ["", "VERSION = 01\n", "VERSION = x\n", "VERSION = 1\nVERSION = 2\n"]:
                with self.subTest(body=body):
                    with open(os.path.join(tmp, "lib", "ludics", "grammar.py"), "w", encoding="utf-8") as handle:
                        handle.write(body)
                    self.assertEqual(self.refresh_grammar(tmp), "unavailable")

    def test_a_malformed_late_or_repeated_floor_is_refused(self) -> None:
        for text in ["requires-grammar", "requires-grammar 0", "requires-grammar 01", "requires-grammar -1",
                     "requires-grammar +1", "requires-grammar 1000", "requires-grammar 99999999999999999999",
                     "requires-grammar x", "requires-grammar 1 2", "requires-grammar 1 # c",
                     "requires-grammar 1\nrequires-grammar 1", "pin-flag --x\nrequires-grammar 1",
                     "pin-flag --x\nrequires-grammar 99"]:
            with self.subTest(text=text):
                rc, why = self.pin(text)
                self.assertEqual(rc, 1)
                self.assertRegex(why, r"^\.github/fleet-leg line [12] is not a grammar floor the fleet reads \(requires-grammar")


RUNS_SCRIPT = leg.LEG.split("<<'FLEET_LEG_RUNS'", 1)[1].split("\n", 1)[1].split("\nFLEET_LEG_RUNS\n", 1)[0]
RUNS_BASH = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS


def runs_command(wt: Path, *runner: str, **given: str) -> list[str]:
    """The runs script over the worktree ``wt``, each argument a case does not give empty."""
    nest = ("--deadline", "30")
    return [RUNS_BASH, "-c", RUNS_SCRIPT, "x",
            *words(leg.RUNS_ARGS, *nest, *runner,
                   **{"py": PY, "co": str(wt.parent), "wt": str(wt), "box": "testbox", "request": "req", "nnest": str(len(nest)), **given})]


class DiskWatch(unittest.TestCase):
    def watch(self, blocks: int, code: int, affected: str) -> subprocess.CompletedProcess[str]:
        # Stand in for statvfs on just one mount. A failed reading on another cannot mask it.
        probe = f"""import os, types
def sample(path):
    if path == 'work tree' and path != {affected!r}:
        raise OSError('unreadable')
    return types.SimpleNamespace(f_bavail={blocks} if path == {affected!r} else 1)
os.statvfs = sample
"""
        with tempfile.TemporaryDirectory() as d:
            status = Path(d, "status")
            done = subprocess.run([RUNS_BASH, "-c", 'exec "$@" 0>&1 >"$0"', str(status), PY, "-c",
                                   probe + leg.DISK_WATCH_PY, "box", "main", "clone", "work tree", "scratch",
                                   RUNS_BASH, "-c", f'printf "No space left on device\\n"; exit {code}'],
                                  capture_output=True, text=True, timeout=15)
            self.assertEqual(done.stdout, "No space left on device\n")
            self.assertEqual(status.read_text(), "" if done.returncode else f"{code}\n")
            return done

    def test_full_at_runner_exit_even_without_a_project_verdict(self) -> None:
        for path, code in (("work tree", 137), ("clone", 0), ("scratch", 4)):
            with self.subTest(path=path):
                done = self.watch(0, code, path)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("DISK FULL during main run", done.stderr)
                self.assertIn(f"of {shlex.quote(path)} (runner exit {code})", done.stderr)

    def test_one_block_or_an_unreadable_sample_keeps_the_actual_status(self) -> None:
        for code in (0, 1, 137):
            with self.subTest(code=code):
                done = self.watch(1, code, "scratch")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertNotIn("DISK FULL", done.stderr)


class FailingLines(unittest.TestCase):
    """THE FAILING LINES (ludics#1040): the far side's runs script copies a failed run's fail-lines
    output back, bounded by bytes and lines; a passing run, and a project that declares none, copy
    nothing. The script is LEG's own, cut out of it, with an `execution slot` that runs its command."""

    def runs(self, fail: str, *runner: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d, "fw")
            # The nested slot, for this test: its own words dropped through `--`, the command exec'd.
            fw.write_text('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift; exec "$@"\n')
            fw.chmod(0o755)
            wt = Path(d, "wt")
            wt.mkdir()
            Path(wt, "log").write_text("ok: true\nFAIL: claim one\nnoise\nx: false\n")
            results = Path(d, "results")
            results.write_text("")
            done = subprocess.run(runs_command(wt, *runner, results=str(results), fw=str(fw), head="h", fail=fail,
                                               run_record="/the/run file" if fail else ""),
                                  capture_output=True, text=True)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["fw", "results", "wt"])
            return done.returncode, done.stderr

    def block(self, err: str) -> list[str]:
        lines = err.splitlines()
        start = [i for i, x in enumerate(lines) if x.startswith("EXECUTION LEG testbox: failing lines ")]
        end = [i for i, x in enumerate(lines) if x.startswith("EXECUTION LEG testbox: end of the failing lines ")]
        self.assertEqual((len(start), len(end)), (1, 1), err)
        return lines[start[0]:end[0] + 1]

    def test_a_failed_run_copies_back_its_declared_lines(self) -> None:
        rc, err = self.runs("""grep -E 'FAIL:|: false' log; printf 'argv:'; printf ' [%s]' "$@"; echo; echo to-stderr >&2""",
                            "sh", "-c", "exit 3", "a b")
        self.assertEqual(rc, 3)
        self.assertEqual(self.block(err), [
            "EXECUTION LEG testbox: failing lines (fail-lines in .github/fleet-leg) after the main run (exit 3),"
            " their command exit 0, 4 line(s):",
            "FAIL: claim one", "x: false", "argv: [sh] [-c] [exit 3] [a b]", "to-stderr",
            "EXECUTION LEG testbox: end of the failing lines (main run)"])

    def test_fail_lines_gets_the_failed_main_runners_record(self) -> None:
        rc, err = self.runs('cat runner; printf "hook [%s]\\n" "$FLEET_LEG_RUN_RECORD"', "sh", "-c",
                            'printf "runner [%s]\\n" "$FLEET_LEG_RUN_RECORD" >runner; exit 75')
        self.assertEqual(rc, 75)
        self.assertEqual(self.block(err)[1:-1], ["runner [/the/run file]", "hook [/the/run file]"])

    def test_its_command_status_is_said_and_the_runs_stands(self) -> None:
        rc, err = self.runs("grep -E 'no such claim' log", "false")
        self.assertEqual(rc, 1)
        self.assertIn("after the main run (exit 1), their command exit 1, 0 line(s):", err)

    def test_a_passing_run_or_no_declaration_copies_nothing(self) -> None:
        for fail, runner in [("grep FAIL log", ["true"]), ("", ["false"]), ("", ["true"])]:
            with self.subTest(fail=fail, runner=runner):
                rc, err = self.runs(fail, *runner)
                self.assertEqual(rc, 0 if runner == ["true"] else 1)
                self.assertNotIn("failing lines", err)

    def test_a_runner_that_never_started_copies_nothing(self) -> None:
        rc, err = self.runs("grep FAIL log", "no-such-runner-1040")
        self.assertEqual(rc, 127)
        self.assertNotIn("failing lines", err)

    def test_the_copy_is_bounded_by_lines_and_bytes_and_says_so(self) -> None:
        rc, err = self.runs("i=0; while [ $i -lt 250 ]; do i=$((i + 1)); echo \"FAIL: claim $i\"; done", "false")
        self.assertEqual(rc, 1)
        got = self.block(err)
        total = sum(len(f"FAIL: claim {i}\n") for i in range(1, 251))
        shown = sum(len(f"FAIL: claim {i}\n") for i in range(1, 101))
        self.assertEqual(got[0], "EXECUTION LEG testbox: failing lines (fail-lines in .github/fleet-leg) after the main"
                                 f" run (exit 1), their command exit 0, TRUNCATED to the first 100 of its 250 line(s),"
                                 f" {shown} of its {total} bytes:")
        self.assertEqual(got[1:-1], [f"FAIL: claim {i}" for i in range(1, 101)])
        self.assertEqual(got[-1], f"EXECUTION LEG testbox: end of the failing lines (main run; TRUNCATED: {total - shown}"
                                  " byte(s) not copied)")
        # One line past the byte bound is cut there, and the closing line still stands on its own.
        rc, err = self.runs("printf 'FAIL: %s\\n' \"$(head -c 20000 /dev/zero | tr '\\0' x)\"; echo 'FAIL: after'", "false")
        got = self.block(err)
        self.assertEqual(got[0].rsplit(", ", 2)[1:], ["TRUNCATED to the first 1 of its 2 line(s)", "16384 of its 20019 bytes:"])
        self.assertEqual(got[1:-1], ["FAIL: " + "x" * (16384 - 6)])
        self.assertEqual(got[-1], "EXECUTION LEG testbox: end of the failing lines (main run; TRUNCATED: 3635 byte(s) not copied)")


class RunReportRecord(unittest.TestCase):
    """THE RUN REPORT's run file (#1768): the main runner and its report get one FLEET_LEG_RUN_RECORD;
    the control's runner, report and fail-lines command get it unset."""

    def test_only_the_main_run_and_its_report_get_the_run_file(self) -> None:
        self.control(lose_marker=False)

    @unittest.skipIf(os.geteuid() == 0, "root can write a read-only results file")
    def test_unwritable_applied_marker_reverts_before_control(self) -> None:
        self.control(lose_marker=True)

    def control(self, *, lose_marker: bool) -> None:
        show = 'printf "%s %s [%s]\\n" "${0##*/}" "$(cat state)" "${FLEET_LEG_RUN_RECORD-unset}"'
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wt, fw = root / "wt", root / "fw"
            wt.mkdir()
            fw.write_text('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift; exec "$@"\n')
            after = "chmod 400 ../results\n" if lose_marker else ""
            (wt / "report").write_text(f"#!/bin/sh\n{show}\n{after}")
            (wt / "run").write_text(f'#!/bin/sh\n{show} >&2\ngrep -q whole state\n')
            for tool in (fw, wt / "report", wt / "run"):
                tool.chmod(0o755)
            (wt / "state").write_text("whole\n")
            subprocess.run(["git", "init", "-q", str(wt)], check=True)
            subprocess.run(["git", "add", "-A"], cwd=wt, check=True)
            subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                            "commit", "-q", "-m", "run"], cwd=wt, check=True)
            head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt, text=True).strip()
            (wt / "state").write_text("broken\n")
            patch = root / "patch"
            patch.write_bytes(subprocess.check_output(["git", "diff"], cwd=wt))
            subprocess.run(["git", "checkout", "-q", "--", "state"], cwd=wt, check=True)
            results = root / "results"
            results.write_text("")
            env = {k: v for k, v in os.environ.items() if k != "FLEET_LEG_RUN_RECORD"}
            done = subprocess.run(runs_command(wt, "./run", patch=str(patch), results=str(results), fw=str(fw), head=head,
                                               report="report", fail=show, run_record="/the/run file"), capture_output=True, text=True, env=env)
            if lose_marker:
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("NO CONTROL: cannot record the applied patch", done.stderr)
                self.assertNotIn("run broken", done.stderr)
                self.assertEqual((wt / "state").read_text(), "whole\n")
                return
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("control=1\nrevert=ok\n", results.read_text())
            self.assertEqual([x for x in done.stderr.splitlines() if x.endswith("]")], [
                "run whole [/the/run file]", "report whole [/the/run file]",
                "run broken [unset]", "report broken [unset]", "fail-lines broken [unset]"])


class ControlVerdict(unittest.TestCase):
    def test_a_slot_refusal_inside_a_started_control_is_no_control(self) -> None:
        # The far side's verdict after a clean revert. Only the runner knows its own slot was refused.
        verdict = leg.LEG[leg.LEG.index('if [ -z "$crc" ]; then'):]
        script = 'say() { printf "%s\\n" "$*"; }; finish() { exit "$1"; }; results=$1; crc=$2\n' + verdict
        with tempfile.TemporaryDirectory() as d:
            results = Path(d, "results")
            results.write_text("control-started\n")
            for rc in (74, 75, 76):
                with self.subTest(rc=rc):
                    done = subprocess.run([RUNS_BASH, "-c", script, "x", str(results), str(rc)],
                                          capture_output=True, text=True)
                    self.assertEqual(done.returncode, int(rc == 75), done.stdout + done.stderr)
                    self.assertIn("NO CONTROL" if rc == 75 else "control failed as required", done.stdout)


class OwedReceipt(unittest.TestCase):
    def _setup_repo(self, root: Path) -> tuple[Path, Path, Path, str]:
        wt = root / "wt"
        wt.mkdir()
        fw = root / "issue-wave" / "scripts" / "fleet-worker.sh"
        fw.parent.mkdir(parents=True)
        fw.write_text('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift; exec "$@"\n')
        fw.chmod(0o755)
        py = root / "scripts" / "py"
        py.parent.mkdir(parents=True)
        py.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
        py.chmod(0o755)
        hook = wt / "hook"
        hook.write_text(
            '#!/bin/sh\n'
            'printf "%s\\n" "hook invoked"\n'
            '[ "${FLEET_LEG_RECEIPT_DIR-unset}" = "$EXPECTED" ] || exit 1\n'
            'printf "%s\\n" "hook received expected value"\n'
        )
        hook.chmod(0o755)
        subprocess.run(["git", "init", "-q", str(wt)], check=True)
        subprocess.run(["git", "add", "hook"], cwd=wt, check=True)
        subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                        "commit", "-q", "-m", "hook"], cwd=wt, check=True)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt, text=True).strip()
        return wt, fw, py, head

    def _write_injected_py(self, py: Path, patch_attr: str, target_path: Path, err_no: int, err_msg: str) -> None:
        wrapper = (
            "import errno, os, sys\n"
            f"target = {str(target_path)!r}\n"
            f"orig = os.{patch_attr}\n"
            "def wrapped(path, *args, **kwargs):\n"
            "    if os.fspath(path) == target:\n"
            f"        raise OSError({err_no}, {err_msg!r}, path)\n"
            "    return orig(path, *args, **kwargs)\n"
            f"os.{patch_attr} = wrapped\n"
            "assert sys.argv[1] == '-c'\n"
            "code = sys.argv[2]\n"
            "sys.argv = ['-c', *sys.argv[3:]]\n"
            "exec(compile(code, '<receipt-link>', 'exec'), {'__name__': '__main__'})\n"
        )
        py.write_text(f"#!{sys.executable}\n{wrapper}")
        py.chmod(0o755)

    def test_callback_receives_only_a_valid_pointer_target(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wt, fw, _py, head = self._setup_repo(root)
            target = root / "receipt with trailing newline\n"
            target.mkdir()
            not_a_dir = root / "receipt-file"
            not_a_dir.write_text("not a directory\n")
            dangling_mid = root / "dangling-mid"
            dangling_mid.symlink_to(root / "no-such-dir")
            enotdir_alias = root / "enotdir-alias"
            enotdir_alias.symlink_to(f"{not_a_dir}/child")
            enotdir_slash_alias = root / "enotdir-slash-alias"
            enotdir_slash_alias.symlink_to(f"{not_a_dir}/")
            record = root / "record"
            pointer = root / "pointer"
            results = root / "results"
            cases: tuple[tuple[str, str, str | None, str | None], ...] = (
                ("absent", "true", "unset", None),
                ("clean", 'ln -s "$1" "$FLEET_LEG_RECEIPT_LINK"', str(target), None),
                ("non-symlink file", 'printf "%s\\n" "$1" >"$FLEET_LEG_RECEIPT_LINK"', None,
                 "skipped: receipt pointer is not a symlink\n"),
                ("non-symlink dir", 'mkdir "$FLEET_LEG_RECEIPT_LINK"', None,
                 "skipped: receipt pointer is not a symlink\n"),
                ("malformed relative", 'ln -s "${1##*/}" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is malformed (must be an absolute path)\n"),
                ("dangling missing", 'ln -s "$1/missing" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is missing or inaccessible (dangling symlink:"),
                ("dangling chained", 'ln -s "$3" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is missing or inaccessible (dangling symlink:"),
                ("non-directory target", 'ln -s "$2" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is not a directory\n"),
                ("non-directory target trailing slash", 'ln -s "$2/" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is not a directory\n"),
                ("non-directory target child", 'ln -s "$2/child" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is not a directory\n"),
                ("non-directory target via symlink", 'ln -s "$4" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is not a directory\n"),
                ("non-directory target trailing slash via symlink", 'ln -s "$5" "$FLEET_LEG_RECEIPT_LINK"', None,
                 "is not a directory\n"),
            )
            for label, runner, expected, diagnostic in cases:
                with self.subTest(case=label):
                    results.write_text("")
                    if pointer.is_symlink() or pointer.is_file():
                        pointer.unlink()
                    elif pointer.is_dir():
                        pointer.rmdir()
                    done = subprocess.run(
                        runs_command(wt, RUNS_BASH, "-ec", runner, "x", str(target), str(not_a_dir), str(dangling_mid),
                                     str(enotdir_alias), str(enotdir_slash_alias),
                                     results=str(results), fw=str(fw), head=head, owed="hook",
                                     run_record=str(record), receipt_link=str(pointer)),
                        capture_output=True, text=True, env={**os.environ, "EXPECTED": expected or ""},
                    )
                    self.assertEqual(done.returncode, 0, done.stderr)
                    if diagnostic is not None:
                        self.assertIn("WARNING: owed-record hook skipped: receipt pointer", done.stderr)
                        self.assertIn(diagnostic, done.stderr)
                        self.assertNotIn("hook invoked", done.stderr)
                    else:
                        self.assertEqual(done.stderr, "hook invoked\nhook received expected value\n")

    def test_lstat_eio_skips_publication_while_absent_pointer_runs_hook(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wt, fw, py, head = self._setup_repo(root)
            record = root / "record"
            pointer = root / "pointer"
            results = root / "results"
            # Control: genuinely absent pointer in the same searchable directory invokes the hook.
            results.write_text("")
            control = subprocess.run(
                runs_command(wt, RUNS_BASH, "-ec", "true",
                             results=str(results), fw=str(fw), head=head, owed="hook",
                             run_record=str(record), receipt_link=str(pointer)),
                capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
            )
            self.assertEqual(control.returncode, 0, control.stderr)
            self.assertEqual(control.stderr, "hook invoked\nhook received expected value\n")
            # Injected EIO on lstat(pointer) must skip publication rather than calling the hook with unset dir.
            self._write_injected_py(py, "lstat", pointer, errno.EIO, "Input/output error")
            results.write_text("")
            done = subprocess.run(
                runs_command(wt, RUNS_BASH, "-ec", "true",
                             results=str(results), fw=str(fw), head=head, owed="hook",
                             run_record=str(record), receipt_link=str(pointer)),
                capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WARNING: owed-record hook skipped: receipt pointer lookup failed (Input/output error)\n", done.stderr)
            self.assertNotIn("hook invoked", done.stderr)

    def test_unreadable_pointer_skips_publication_with_readlink_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wt, fw, py, head = self._setup_repo(root)
            target = root / "receipt-dir"
            target.mkdir()
            record = root / "record"
            pointer = root / "pointer"
            results = root / "results"
            self._write_injected_py(py, "readlink", pointer, errno.EACCES, "Permission denied")
            results.write_text("")
            done = subprocess.run(
                runs_command(wt, RUNS_BASH, "-ec", 'ln -s "$1" "$FLEET_LEG_RECEIPT_LINK"', "x", str(target),
                             results=str(results), fw=str(fw), head=head, owed="hook",
                             run_record=str(record), receipt_link=str(pointer)),
                capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WARNING: owed-record hook skipped: receipt pointer is unreadable (readlink failed: Permission denied)\n", done.stderr)
            self.assertNotIn("hook invoked", done.stderr)

    def test_missing_or_unsearchable_pointer_directory_skips_publication(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wt, fw, _py, head = self._setup_repo(root)
            ptr_dir = root / "ptr-dir"
            ptr_dir.mkdir()
            record = root / "record"
            pointer = ptr_dir / "pointer"
            results = root / "results"
            results.write_text("")
            done = subprocess.run(
                runs_command(wt, RUNS_BASH, "-ec", 'rmdir "$1"', "x", str(ptr_dir),
                             results=str(results), fw=str(fw), head=head, owed="hook",
                             run_record=str(record), receipt_link=str(pointer)),
                capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WARNING: owed-record hook skipped: receipt pointer directory", done.stderr)
            self.assertIn("is missing or unsearchable", done.stderr)
            self.assertNotIn("hook invoked", done.stderr)
            if os.geteuid() != 0:
                ptr_dir.mkdir()
                results.write_text("")
                try:
                    done = subprocess.run(
                        runs_command(wt, RUNS_BASH, "-ec", 'chmod 000 "$1"', "x", str(ptr_dir),
                                     results=str(results), fw=str(fw), head=head, owed="hook",
                                     run_record=str(record), receipt_link=str(pointer)),
                        capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
                    )
                finally:
                    ptr_dir.chmod(0o700)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("WARNING: owed-record hook skipped: receipt pointer directory", done.stderr)
                self.assertIn("is missing or unsearchable", done.stderr)
                self.assertNotIn("hook invoked", done.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root opens every directory")
    def test_a_worktree_git_reads_only_in_part_skips_publication_and_the_control(self) -> None:
        """#2104: git exits 0 and lists no path of a directory it cannot open."""
        for patch, beside in (("", ""), ("a patch", ""), ("a patch", ": >seen; ")):
            with self.subTest(patch=patch, beside=beside), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                wt, fw, _py, head = self._setup_repo(root)
                results = root / "results"
                results.write_text("")
                done = subprocess.run(
                    runs_command(wt, RUNS_BASH, "-ec", beside + "mkdir shut; : >shut/new; chmod 000 shut",
                                 patch=patch and str(root / patch), results=str(results), fw=str(fw), head=head, owed="hook",
                                 run_record=str(root / "record"), receipt_link=str(root / "pointer")),
                    capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
                )
                (wt / "shut").chmod(0o700)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertRegex(done.stderr, "warning: .*shut")
                self.assertIn("WARNING: owed-record hook skipped: git could not read the whole worktree (above)\n", done.stderr)
                self.assertNotIn("hook invoked", done.stderr)
                self.assertEqual("dirty=unreadable" in results.read_text().splitlines(), bool(patch), results.read_text())

    def test_a_warning_in_the_one_read_of_the_worktree_counts(self) -> None:
        """#2104: git warned in the first read alone, which is the only one each check makes."""
        for owed, patch in (("hook", ""), ("", "a patch")):
            with self.subTest(owed=owed), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                wt, fw, _py, head = self._setup_repo(root)
                results = root / "results"
                results.write_text("")
                with git_warning_once() as reads:
                    done = subprocess.run(
                        runs_command(wt, RUNS_BASH, "-ec", "true",
                                     patch=patch and str(root / patch), results=str(results), fw=str(fw), head=head, owed=owed,
                                     run_record=str(root / "record"), receipt_link=str(root / "pointer")),
                        capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
                    )
                    self.assertEqual((done.returncode, reads()), (0, 1), done.stderr)
                self.assertIn("git exit 0: warning: could not open directory 'shut/'\n", done.stderr)
                self.assertEqual("owed-record hook skipped: git could not read" in done.stderr, bool(owed), done.stderr)
                self.assertNotIn("hook invoked", done.stderr)
                self.assertEqual("dirty=unreadable" in results.read_text().splitlines(), bool(patch), results.read_text())

    def test_helper_failure_skips_publication(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wt, fw, py, head = self._setup_repo(root)
            py.write_text("#!/bin/sh\nexit 7\n")
            py.chmod(0o755)
            record = root / "record"
            pointer = root / "pointer"
            results = root / "results"
            results.write_text("")
            done = subprocess.run(
                runs_command(wt, RUNS_BASH, "-ec", "true",
                             results=str(results), fw=str(fw), head=head, owed="hook",
                             run_record=str(record), receipt_link=str(pointer)),
                capture_output=True, text=True, env={**os.environ, "EXPECTED": "unset"},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WARNING: owed-record hook skipped: receipt pointer inspection failed (exit 7)\n", done.stderr)
            self.assertNotIn("hook invoked", done.stderr)


class BackendPinTo(unittest.TestCase):
    """backend_pin_to (ludics-lite#793, tip-run's GPU-loop check): the same file and argv reading as
    backend_pin, but the command must pin the named backend and nothing else."""

    bash = shutil.which("bash") or "/bin/bash"
    PINS = BackendPin.PINS

    def pin(self, text: str, backend: str, *argv: str) -> tuple[int, str]:
        done = subprocess.run([self.bash, "-c", leg.PIN + 'backend_pin_to "$@"', "x", text, backend, *argv],
                              capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_a_command_pinning_the_backend_runs(self) -> None:
        for argv in [["env", "OCANNL_BACKEND=cuda", "tools/t.sh", "run", "build", "@runtest"],
                     ["tools/t.sh", "run", "--expect-backend", "cuda"],
                     ["tools/t.sh", "run", "--expect-backend=cuda"],
                     ["env", "OCANNL_BACKEND=cuda", "tools/t.sh", "run", "--expect-backend", "cuda"],
                     ["env", "OCANNL_BACKEND=hip", "OCANNL_BACKEND=cuda", "tools/t.sh"],
                     ["tools/t.sh", "--expect-backend", "cuda", "--", "--expect-backend", "hip"]]:
            with self.subTest(argv=argv):
                self.assertEqual(self.pin(self.PINS, "cuda", *argv), (0, ""))

    def test_an_unpinned_command_is_refused_naming_the_pins(self) -> None:
        for argv in [["tools/t.sh", "run", "--test-cap", "0", "build", "@runtest", "@train"],
                     ["sh", "-c", "OCANNL_BACKEND=cuda tools/t.sh"], ["env", "OCANNL_BACKEND=cuda"],
                     ["env", "OCANNL_BACKEND=cuda", "OCANNL_BACKEND=", "tools/t.sh"]]:
            with self.subTest(argv=argv):
                self.assertEqual(self.pin(self.PINS, "cuda", *argv),
                                 (1, "this run is the cuda backend's, but its command pins no backend, and .github/fleet-leg"
                                     " asks for one of: --expect-backend <backend>, env OCANNL_BACKEND=<backend>; pin cuda"
                                     " (as words of the command's own argv)"))

    def test_a_command_pinning_another_backend_is_refused_naming_it(self) -> None:
        for argv, how in [(["env", "OCANNL_BACKEND=hip", "tools/t.sh"], "OCANNL_BACKEND=hip"),
                          (["env", "OCANNL_BACKEND=cc", "tools/t.sh"], "OCANNL_BACKEND=cc"),
                          (["env", "OCANNL_BACKEND=CUDA", "tools/t.sh"], "OCANNL_BACKEND=CUDA"),
                          (["tools/t.sh", "--expect-backend", "hip"], "--expect-backend hip"),
                          (["env", "OCANNL_BACKEND=cuda", "tools/t.sh", "--expect-backend=hip"], "--expect-backend=hip"),
                          (["tools/t.sh", "--expect-backend", "cuda", "--expect-backend", "cc"], "--expect-backend cc")]:
            with self.subTest(argv=argv):
                self.assertEqual(self.pin(self.PINS, "cuda", *argv),
                                 (1, f"this run is the cuda backend's, but its command pins another ({how})"))

    def test_a_file_with_no_pin_cannot_check_it(self) -> None:
        for text in ["", "# nothing yet\n"]:
            with self.subTest(text=text):
                rc, why = self.pin(text, "hip", "env", "OCANNL_BACKEND=hip", "tools/t.sh")
                self.assertEqual(rc, 1)
                self.assertIn("names no pin-flag or pin-env, so whether its command selects hip cannot be checked", why)

    def test_a_line_it_cannot_read_refuses(self) -> None:
        rc, why = self.pin("pin-env 9X", "cuda", "env", "OCANNL_BACKEND=cuda", "tools/t.sh")
        self.assertEqual(rc, 1)
        self.assertTrue(why.startswith(".github/fleet-leg line 1 is not one the fleet reads (pin-env 9X)"), why)



def standing(state: str = "suspended", by: str = "w1") -> dict[str, Any]:
    record: dict[str, Any] = {
        "request_id": "it", "coordinator": "coord", "state": state, "created_at": "2026-10-18T00:00:00+00:00",
        "request": {"execution_host": "testbox", "kind": "correctness", "standing": True, "worker": "w", "issue": "o/r#1"},
    }
    if state == "suspended":
        record.update(suspended_by=by, suspended_from="launching")
    return record


def window(identity: str, state: str = "launching") -> dict[str, Any]:
    return {"request_id": identity, "coordinator": "coord", "state": state, "window": True,
            "created_at": "2026-10-18T00:00:00+00:00",
            "request": {"execution_host": "testbox", "kind": "measurement", "wave": "mw", "worker": "m", "issue": "o/r#2"}}


class WindowWait(unittest.TestCase):
    """THE WINDOW WAIT (ludics-lite#666): a leg whose standing record a window suspended waits for it
    under --wait-window in the slot's own wait, the registry re-reads stubbed in order."""

    def wait(self, reads: list[Any], flags: list[str], first: list[dict[str, Any]] | None = None
             ) -> tuple[dict[str, Any] | int, str, str, int]:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "agent", "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="agent")
        records = first if first is not None else [standing(), window("w1")]
        out, err = io.StringIO(), io.StringIO()
        reader = mock.Mock(side_effect=reads)
        with mock.patch.object(slot, "read_registry", reader), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = leg.await_window(cfg, "it", records[0], records, flags, ["tools/check.sh"])
        return result, out.getvalue(), err.getvalue(), reader.call_count

    def test_a_registry_unread_at_the_bound_is_a_refusal_and_only_an_unreached_anchor_is_4(self) -> None:
        """Every read before the last succeeds, so only the end of the wait can say on stderr what a 1 hides."""
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent"}, host="agent")
        held = Done(0, json.dumps([standing(), window("w1")]))
        for flag, final in (("--wait-window", True), ("--wait-window=20", False)):
            for answer, status, why in ((Done(1, ""), 1, "registry read failed (exit 1)"),
                                        (Done(0, "torn {"), 1, "registry data did not parse"),
                                        (Done(124, ""), 1, "registry read failed (exit 124)"), (Done(255, ""), 4, "")):
                clock, asked = [0.0], [0]

                def nap(seconds: float) -> None:
                    clock[0] += seconds

                def read(*_: object, timeout: float | None = None, **__: object) -> Done:
                    asked[0] += 1
                    if final:  # the bounded check at a pending window's deadline
                        return held if timeout is None else answer
                    clock[0] += 30  # a poll that crosses the bound
                    return answer

                records = [standing(), window("w1")]
                err = io.StringIO()
                with self.subTest(flag=flag, answer=answer), mock.patch.object(slot, "listing", side_effect=read), \
                        mock.patch.object(slot.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(slot.time, "sleep", side_effect=nap), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    self.assertEqual(leg.await_window(cfg, "it", records[0], records, [flag], ["tools/check.sh"]), status)
                    self.assertGreater(asked[0], 1 if final else 0)
                    self.assertNotIn("asking again", err.getvalue())
                    said = [line for line in err.getvalue().splitlines() if "unread at the end of the wait" in line]
                    self.assertEqual(said, [f"EXECUTION LEG testbox: exit 1 for a registry unread at the end of the wait: {why}"]
                                     if why else [])

    def test_fractional_remainder_includes_the_post_yield_listing(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.1"}, host="testbox")
        for prior, delay, held, expected in ((0, .1, True, 0), (.4, .1, True, 0), (.4, .7, False, 1),
                                             (0, 1.2, False, 1), (0, .1, False, 0)):
            with self.subTest(prior=prior, delay=delay, held=held):
                now = [0.0]
                ids: list[str] = []
                attempts: list[str] = []
                polls: list[str] = []
                late: list[tuple[float, float]] = []  # each bounded read's timeout, and what the bound had left
                spent: list[float] = []  # the window time used before the retry's

                def sleep(seconds: float) -> None:
                    now[0] += seconds

                def bounded(timeout: float | None, owned: bool) -> None:
                    self.assertTrue(owned)
                    self.assertEqual(timeout is None, not attempts)  # the first attempt's reads have no bound
                    if timeout is not None:
                        late.append((timeout, 1 - prior - (now[0] - spent[0])))

                def listing(_cfg: object, waiter: dict[str, Any], *, timeout: float | None, owned: bool) -> Done:
                    ids.append(waiter["id"])
                    bounded(timeout, owned)
                    if attempts:
                        now[0] += delay
                    busy = held if attempts else bool(prior)
                    return Done(0, json.dumps([standing(), window("w1")] if busy else [running()]))

                def run(*args: Any, **kwargs: Any) -> Any:
                    attempts.append(args[9])
                    now[0] += 5  # time on the box is separate
                    spent.append(now[0])
                    return leg.Held("a" * 40) if len(attempts) == 1 else 0

                def poll(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
                    polls.append(args[3]["id"])
                    bounded(kwargs["timeout"], kwargs["owned"])
                    if attempts:
                        now[0] += .1
                    else:
                        now[0] = prior
                    return [running()]

                def release(*_: Any) -> None:
                    if len(attempts) == 1:
                        now[0] += .05  # letting the first waiter go is the window's time too

                # These modules' clock alone: a subprocess's wait may poll on the process's time.sleep.
                clock = mock.Mock(wraps=time, monotonic=lambda: now[0], sleep=sleep)
                with mock.patch.object(execution, "listing", listing), \
                        mock.patch.object(slot, "read_registry", poll), \
                        mock.patch.object(slot, "release_waiter", release), mock.patch.object(leg, "run_leg", run), \
                        mock.patch.object(leg, "time", clock), mock.patch.object(slot, "time", clock), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc = leg.leg_command(cfg, ["--request", "it", "--rev", "main", "--checkout", "/c", "--worktree",
                                               "/w", "--wait-window=1", "--", "true"])
                self.assertEqual(rc, expected)
                self.assertEqual(attempts, ["main"] if expected else ["main", "a" * 40])
                self.assertEqual(len(set(ids)), 2)
                self.assertEqual(polls, ids[:int(bool(prior))] + (ids[1:] if held else []))
                self.assertEqual(len(late), 1 + held)
                for timeout, left in late:
                    self.assertAlmostEqual(timeout, left)

    def test_no_window_wait_inside_the_slot_that_must_drain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                              {"FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SLOT_STATE": tmp,
                               "FLEET_SLOT_HELD": "testbox 1 1 gpu"}, host="testbox")
            Path(tmp, "testbox").mkdir()
            with Path(tmp, "testbox/slot.1").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                reads = [Done(0, json.dumps(records)) for records in ([running()], [standing(), window("w1")])]
                with mock.patch.object(execution, "listing", side_effect=reads), \
                        mock.patch.object(leg, "run_leg", return_value=leg.Held("a" * 40)) as run, \
                        mock.patch.object(slot, "release_waiter"), mock.patch.object(leg, "await_window", return_value=1) as wait, \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    rc = leg.leg_command(cfg, ["--request", "it", "--rev", "main", "--checkout", "/c", "--worktree",
                                               "/w", "--wait-window", "--", "true"])
                self.assertEqual((rc, run.call_count, wait.call_count), (1, 1, 0))
                self.assertIn("inside a slot on testbox", out.getvalue())

    def test_a_stopped_caller_ends_its_reader_on_either_attempt(self) -> None:
        verb = """
slot.release_waiter = lambda *_: None
runs = []
def run_leg(*_, **__):
    runs.append(1)
    return leg.Held('a' * 40) if len(runs) == 1 else 0
leg.run_leg = run_leg
cfg = load_config('/x/issue-wave/scripts/fleet-worker.sh',
                  {'FLEET_LOCAL_BOX': 'testbox', 'FLEET_SLOT_WINDOW_POLL': '0.05'}, host='testbox')
sys.exit(leg.leg_command(cfg, ['--request', 'it', '--rev', 'main', '--checkout', '/c', '--worktree', '/w',
                               '--wait-window=50', '--', 'true']))
"""
        held, free = [standing(), window("w1")], [running()]
        stopped_caller_ends_its_reader(self, verb, (("first listing", []), ("first poll", [held]),
                                                    ("retry listing", [free]), ("retry poll", [free, held])))

    def in_hold(self, listings: list[list[dict[str, Any]]], *, marker: str = "testbox w1", lock: str = "held",
                local: str = "testbox") -> tuple[int, int, int, str, str]:
        """``leg_command`` with ``marker`` in its environment and ``local``'s measurement lock in state
        ``lock`` (a real flock): its status, its runs (the first one yields when a second listing is
        given), its polls, stdout and stderr. A wait's first poll finds the box free."""
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                              {"FLEET_LOCAL_BOX": local, "FLEET_BOXES": "testbox other", "FLEET_SLOT_STATE": tmp,
                               "FLEET_MEASUREMENT_HELD": marker, "FLEET_SLOT_WINDOW_POLL": "0.01"}, host=local)
            Path(tmp, local).mkdir()
            if lock != "missing":
                file = stack.enter_context(Path(tmp, local, "measurement.lock").open("w"))
                if lock == "held":
                    fcntl.flock(file, fcntl.LOCK_SH)
            runs = [leg.Held("a" * 40), 0] if len(listings) > 1 else [0]
            with mock.patch.object(execution, "listing", side_effect=[Done(0, json.dumps(r)) for r in listings]), \
                    mock.patch.object(slot, "read_registry", return_value=[running()]) as polls, \
                    mock.patch.object(slot, "release_waiter"), mock.patch.object(leg, "run_leg", side_effect=runs) as run, \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                rc = leg.leg_command(cfg, ["--request", "it", "--rev", "main", "--checkout", "/c", "--worktree", "/w",
                                           "--wait-window=30", "--", "true"])
            return rc, run.call_count, polls.call_count, out.getvalue(), err.getvalue()

    def test_no_window_wait_inside_the_hold_it_would_wait_for(self) -> None:
        held = [standing(), window("w1")]
        unlisted = [standing()]  # its window is in no record of this read: the live hold still holds the box
        for name, listings, runs in (("first attempt", [held], 0), ("after a yield", [[running()], held], 1),
                                     ("window unlisted", [unlisted], 0)):
            with self.subTest(name):
                rc, ran, polls, out, err = self.in_hold(listings)
                self.assertEqual((rc, ran, polls), (1, runs, 0))
                self.assertIn("EXECUTION LEG REFUSED: it cannot wait for a measurement inside the hold of w1 on testbox,"
                              " which must end first; nothing ran", out)
                self.assertNotIn("waiting up to", err)

    def test_a_marker_that_does_not_enclose_the_leg_waits_and_runs(self) -> None:
        held = [standing(), window("w1")]
        for name, where, said in (
            ("no lock", {"lock": "missing"}, "no `execution hold --request` has run on testbox"),
            ("lock not held", {"lock": "free"}, "no `execution hold --request` is live on testbox"),
            ("another measurement's hold", {"marker": "testbox w0"}, "the registry has no outstanding measurement w0"),
            ("a hold on another box", {"marker": "other w1", "local": "other"}, ""),
        ):
            with self.subTest(name):
                rc, ran, polls, out, err = self.in_hold([held], **where)
                self.assertEqual((rc, ran, polls, out), (0, 1, 1, ""))
                self.assertIn("measurement window w1 holds testbox", err)
                self.assertIn(said, err)
                self.assertEqual("does not cover this caller" in err, bool(said))

    def test_rebound_while_waiting_or_held_twice(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.1"}, host="testbox")
        first = running()
        first["request"].update(standing=False, requested_revision="a" * 40)
        for rebound in (False, True):
            with self.subTest(rebound=rebound):
                reads = [Done(0, json.dumps(records)) for records in ([first], [first, window("w1")])]
                restored = dict(first, rebound_revision="b" * 40) if rebound else first
                with mock.patch.object(execution, "listing", side_effect=reads), mock.patch.object(slot, "release_waiter"), \
                        mock.patch.object(slot, "read_registry", return_value=[restored]), \
                        mock.patch.object(leg, "run_leg", return_value=leg.Held("a" * 40)) as run, \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    rc = leg.leg_command(cfg, ["--request", "it", "--rev", "a" * 40, "--checkout", "/c", "--worktree",
                                               "/w", "--wait-window", "--", "true"])
                self.assertEqual(rc, 1)
                self.assertIn("changed" if rebound else "held again", out.getvalue())
                self.assertEqual([c.kwargs["can_yield"] for c in run.call_args_list], [True] if rebound else [True, False])

    def test_a_window_before_suspension_names_the_real_holder(self) -> None:
        rc, out, _, _ = self.wait([], [], first=[running(), window("w1")])
        self.assertEqual(rc, 1)
        self.assertIn("measurement window w1 of wave mw", out)
        self.assertNotIn("null", out)

    def test_without_wait_window_it_is_refused_at_once_naming_the_window(self) -> None:
        result, out, _, reads = self.wait([], ["--cpu"])
        self.assertEqual((result, reads), (1, 0))
        # THE HOLDER'S FACTS (registry.py, ludics#1698): the window's wave, task and deadline, after the words.
        self.assertEqual(out, "EXECUTION LEG REFUSED: it is suspended by measurement window w1; run the leg once that"
                              " window concludes, or give it --wait-window, which waits for it; measurement window w1 of wave mw, task m, with no deadline recorded\n")

    def test_a_long_window_refuses_the_leg_before_any_wait(self) -> None:
        restored = [standing("launching"), window("w1", "concluded")]
        for flags, wait in (([], 3600), (["--wait", "60"], 60)):
            with self.subTest(wait=wait):
                held = dict(window("w1"), deadline_at="2026-10-18T05:00:00+00:00", deadline_left=wait + 1)
                result, out, err, reads = self.wait([restored], ["--wait-window", *flags], first=[standing(), held])
                self.assertEqual((result, reads, err), (1, 0, ""))
                self.assertIn(f"EXECUTION LEG REFUSED testbox: LONG WINDOW: measurement w1 needs longer than this leg's"
                              f" --wait {wait}, so it is not waited for; nothing ran: run the batch on another box", out)
                self.assertNotIn("standing leg", out)
                self.assertIn(f"--wait-window={wait + 2}; measurement window w1 of wave mw, task m", out)

    def test_a_raise_past_the_legs_wait_refuses_only_a_bare_wait(self) -> None:
        held = dict(window("w1"), deadline_at="2026-10-18T01:01:00+00:00", deadline_left=3660,
                    hold_opened_at=None, deadline=60)
        raised = dict(held, deadline=18000, deadline_left=21600, deadline_at="2026-10-18T06:00:00+00:00")
        restored = [standing("launching"), window("w1", "concluded")]
        reads = [[standing(), raised], restored]
        result, out, _, count = self.wait(reads, ["--wait", "60", "--wait-window"], first=[standing(), held])
        self.assertEqual((result, count), (1, 1))
        self.assertIn("EXECUTION LEG REFUSED testbox: LONG WINDOW", out)
        result, out, _, count = self.wait(reads, ["--wait", "60", "--wait-window=90"], first=[standing(), held])
        self.assertEqual((result, out, count), (restored[0], "", 2))

    def test_a_window_that_closes_inside_the_bound_lets_the_leg_run(self) -> None:
        restored = [standing("launching"), window("w1", "concluded")]
        held = [standing(), dict(window("w1"), deadline_at="2026-10-18T05:00:00+00:00", deadline_left=18000)]
        result, out, err, _ = self.wait([held, restored], ["--cpu", "--wait-window=30", "--wait", "0"], first=held)
        assert isinstance(result, dict)
        self.assertEqual((result["state"], out), ("launching", ""))
        self.assertIn("EXECUTION LEG testbox: measurement window w1 holds testbox (coordinator coord; m for o/r#2;", err)
        self.assertIn("EXECUTION LEG testbox: waiting up to 30s (--wait-window) for it to conclude, then for a slot,"
                      " for: tools/check.sh", err)
        self.assertIn("EXECUTION LEG testbox: no measurement holds testbox after 0s; running the leg", err)

    def test_a_window_opened_mid_wait_is_waited_for_too(self) -> None:
        # The coordinator's back-to-back windows: w1 concludes and w2 suspends the record again
        # between two reads, so the leg never sees it restored until w2 concludes.
        second = [standing(by="w2"), window("w1", "concluded"), window("w2")]
        restored = [standing("launching"), window("w1", "concluded"), window("w2", "concluded")]
        result, out, err, reads = self.wait([[standing(), window("w1")], second, second, restored], ["--wait-window"])
        assert isinstance(result, dict)
        self.assertEqual((result["state"], out, reads), ("launching", "", 4))
        self.assertIn("measurement window w1 holds testbox", err)
        self.assertIn("measurement window w2 holds testbox", err)

    def test_a_window_that_outlasts_the_bound_is_refused_as_the_slot_refuses_naming_it(self) -> None:
        result, out, err, reads = self.wait([[standing(), window("w1")]], ["--wait-window=0"])
        self.assertEqual((result, reads), (1, 0))
        self.assertEqual(out, "EXECUTION LEG REFUSED testbox: measurement w1 still holds testbox after 0s"
                              " (--wait-window); nothing ran; measurement window w1 of wave mw, task m, with no deadline recorded\n")
        self.assertIn("measurement window w1 holds testbox", err)

    def test_a_read_torn_by_the_conclusion_is_waited_past(self) -> None:
        # The conclusion restores the record, then concludes the window, file by file: a listing
        # between the two shows the window concluded beside the record still suspended.
        torn = [standing(), window("w1", "concluded")]
        restored = [standing("launching"), window("w1", "concluded")]
        result, out, err, reads = self.wait([torn, restored], ["--wait-window=30"])
        assert isinstance(result, dict)
        self.assertEqual((result["state"], out, reads), ("launching", "", 2))
        self.assertEqual(err.count("measurement window w1 holds testbox"), 1)

    def test_a_concluded_windows_unused_time_does_not_refuse_the_leg(self) -> None:
        ended = dict(window("w1", "concluded"), deadline_at="2026-10-18T05:00:00+00:00", deadline_left=18000)
        restored = [standing("launching"), ended]
        result, out, _, reads = self.wait([restored], ["--wait-window"], first=[standing(), ended])
        self.assertEqual((result, out, reads), (restored[0], "", 1))

    def test_a_record_the_registry_never_restores_is_refused_at_the_bound_naming_its_window(self) -> None:
        stuck = [standing(), window("w1", "concluded")]
        result, out, _, _ = self.wait([stuck] * 10000, ["--wait-window=1"])
        self.assertEqual(result, 1)
        self.assertEqual(out, "EXECUTION LEG REFUSED testbox: measurement w1 still holds testbox after 1s"
                              " (--wait-window); nothing ran; measurement window w1 of wave mw, task m, with no deadline recorded\n")

    def test_a_suspending_window_absent_from_a_read_is_waited_for_by_its_id(self) -> None:
        # The opening's torn read: the record already suspended, the window not yet listed.
        unlisted = [standing(by="w2"), window("w1", "concluded")]
        restored = [standing("launching"), window("w1", "concluded"), window("w2", "concluded")]
        result, out, err, reads = self.wait([unlisted, [standing(by="w2"), window("w2")], restored],
                                            ["--wait-window=30"], first=unlisted)
        assert isinstance(result, dict)
        self.assertEqual((result["state"], out, reads), ("launching", "", 3))
        self.assertIn("EXECUTION LEG testbox: measurement window w2 holds testbox (its record is not in this read of"
                      " the registry)\nEXECUTION LEG testbox: window facts: w2: no recorded window facts\n"
                      "EXECUTION LEG testbox: waiting up to 30s (--wait-window) for it to conclude, then for a slot, for:"
                      " tools/check.sh\n", err)

    def test_a_suspension_the_registry_never_ends_is_refused_at_the_bound_naming_its_window(self) -> None:
        orphan = [standing(by="w9"), window("w1", "concluded")]
        result, out, _, _ = self.wait([orphan] * 10000, ["--wait-window=1"], first=orphan)
        self.assertEqual(result, 1)
        self.assertEqual(out, "EXECUTION LEG REFUSED testbox: measurement w9 still holds testbox after 1s"
                              " (--wait-window); nothing ran\n")

    def test_a_reservation_concluded_mid_window_ends_the_wait_at_once(self) -> None:
        # A worker handing back mid-window: the window is still open, but nothing will restore
        # the record, so the wait ends and the leg refuses it as not dispatched.
        handed_back = [standing("concluded"), window("w1")]
        result, out, err, reads = self.wait([handed_back], ["--wait-window=30"])
        assert isinstance(result, dict)
        self.assertEqual((result["state"], out, reads), ("concluded", "", 1))
        # ludics#710: the window still holds the box and the leg will not run, so the wait never
        # says the box is free and the leg runs.
        self.assertIn("measurement window w1 holds testbox", err)
        self.assertNotIn("no measurement holds", err)
        self.assertNotIn("running the leg", err)

    def test_a_concluded_reservation_is_refused_by_the_leg_after_the_wait(self) -> None:
        # The whole verb, from the read that finds the record suspended to its refusal (ludics#710).
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "testbox", "FLEET_SLOT_WINDOW_POLL": "0.01"}, host="testbox")
        first = json.dumps([standing(), window("w1")])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(execution, "listing", mock.Mock(return_value=Done(0, first))), \
                mock.patch.object(slot, "read_registry", mock.Mock(side_effect=[[standing("concluded"), window("w1")]])), \
                mock.patch.object(slot, "release_waiter"), mock.patch.object(leg, "run_leg", wraps=leg.run_leg) as ran, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = leg.leg_command(cfg, ["--request", "it", "--rev", "main", "--checkout", "/c", "--worktree", "/w",
                                       "--wait-window=30", "--", "tools/check.sh"])
        self.assertEqual((rc, out.getvalue()), (1, "EXECUTION LEG REFUSED: it is concluded, not dispatched (launching,"
                                                   " running or uncertain); nothing ran\n"))
        self.assertEqual(ran.call_count, 1)
        self.assertNotIn("running the leg", err.getvalue())

    def test_an_unreachable_anchor_is_said_in_the_legs_voice(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh",
                          {"FLEET_LOCAL_BOX": "agent", "FLEET_ANCHOR": "far-anchor"}, host="agent")
        with mock.patch.object(slot, "listing", mock.Mock(return_value=Done(UNREACHABLE, ""))):
            unread = slot.read_registry(cfg, "testbox", leg.LEG_VOICE)
        assert isinstance(unread, slot.Unread)
        self.assertEqual(unread.rc, 4)
        self.assertEqual(unread.lines[0], "EXECUTION LEG UNREACHABLE far-anchor: registry unread, nothing ran")
        self.assertTrue(unread.lines[1].startswith("EXECUTION LEG UNREACHABLE far-anchor: a box woken"))
        # The ssh that failed is the agent host's own, never the execution host's.
        self.assertIn("wake-lab.sh --wait agent waits", unread.lines[1])

    def test_a_record_gone_from_the_registry_after_the_wait_is_refused(self) -> None:
        result, out, err, _ = self.wait([[window("w1", "concluded")]], ["--wait-window=30"])
        self.assertEqual(result, 1)
        self.assertIn("EXECUTION LEG REFUSED: unknown request_id it after waiting for window w1", out)
        self.assertNotIn("running the leg", err)  # ludics#710

    def test_the_bound_is_the_last_wait_window_given(self) -> None:
        self.assertIsNone(leg.window_bound(["--cpu", "--wait", "5"]))
        # A bare flag is the window's own deadline (ludics-lite#737), never a fixed hour.
        self.assertEqual(leg.window_bound(["--wait-window"]), slot.BY_DEADLINE)
        self.assertEqual(leg.window_bound(["--wait-window=90", "--wait-window=7"]), 7)
        self.assertEqual(leg.window_bound(["--wait-window=7", "--wait-window"]), slot.BY_DEADLINE)
        self.assertEqual(leg.window_bound(["--wait-window", "--wait-window=3600"]), 3600)


HINT = ": a ~ expanded by the caller's shell? spell far-side paths absolutely, or quote '~/...'"


def leg_args(co: str, wt: str, *, wrap: tuple[str, ...] = (), nest: tuple[str, ...] = (), runner: tuple[str, ...] = ("true",),
             **given: str) -> list[str]:
    """The far side's words, with a test's defaults for the arguments that cannot be empty."""
    return words(leg.LEG_ARGS, *wrap, *nest, *runner, **{
        "co": co, "wt": wt, "wgiven": wt, "remote": "origin", "rev": "main", "request": "req", "fetch_timeout": "5", "token": "t0k",
        "no_config": "0", "min_free": "0", "lock_wait": "0", "rkind": "correctness", "host": "box", "poll": "15", "can_yield": "0",
        "nwrap": str(len(wrap)), "nnest": str(len(nest)), **given})


class ForeignHome(unittest.TestCase):
    """A far-side path under a home directory that is not the box's (ludics-lite#669): the trace of
    a `~` the caller's shell expanded on another box, which the refusal names as such."""

    bash = shutil.which("bash") or "/bin/bash"

    def hint(self, home: str, path: str) -> str:
        script = "BOX=box\n" + leg.NOT_HOME + 'not_home "$1"\n'
        done = subprocess.run([self.bash, "-c", script, "x", path], env={**os.environ, "HOME": home},
                              capture_output=True, text=True, check=True)
        return done.stdout

    def test_a_checkout_under_another_boxs_home_is_refused_saying_why(self) -> None:
        # The whole far side, to its first refusal: rog's /home/<user> reaching a box whose home is
        # /Users/<user>. The refusal's first words are unchanged; the hint follows them.
        root = Path(leg.__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as state:
            script = f"STATE={shlex.quote(state)}\nSKILLS_REPO={shlex.quote(str(root))}\nBOX=box\n" + farside.HELPERS + leg.LEG
            done = subprocess.run(
                [self.bash, "-s", "--", *leg_args("/home/leg669/ludics", "/home/leg669/wt")],
                input=script, env={**os.environ, "HOME": "/Users/leg669"}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stderr, "EXECUTION LEG REFUSED box: --checkout /home/leg669/ludics is not a git checkout"
                                      " on box; /home/leg669 is not box's home directory (/Users/leg669)" + HINT + "\n")

    def test_another_boxs_home_either_way_round_gets_the_hint(self) -> None:
        self.assertEqual(self.hint("/Users/u", "/home/u/ludics"), "; /home/u is not box's home directory (/Users/u)" + HINT)
        self.assertEqual(self.hint("/home/u", "/Users/u/wts/w 1"), "; /Users/u is not box's home directory (/home/u)" + HINT)
        self.assertEqual(self.hint("/home/u", "/home/v"), "; /home/v is not box's home directory (/home/u)" + HINT)

    def test_a_path_under_the_boxs_own_home_or_outside_any_home_gets_none(self) -> None:
        for home, path in [("/home/u", "/home/u/ludics"), ("/home/u/", "/home/u"), ("/Users/u/deep", "/Users/u/deep/x"),
                           ("/home/u", "/opt/ludics"), ("/home/u", "/home/"), ("", "/home/u/x")]:
            with self.subTest(home=home, path=path):
                self.assertEqual(self.hint(home, path), "")

    def test_a_home_reached_through_a_symlink_is_the_boxs_own(self) -> None:
        real = os.path.expanduser("~")
        if not real.startswith(("/home/", "/Users/")) or real.count("/") != 2 or not os.path.isdir(real):
            self.skipTest(f"this account's home {real} is under neither /home nor /Users")
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "home")
            os.symlink(real, link)
            self.assertEqual(self.hint(link, os.path.join(real, "ludics-lite")), "")


class Base(unittest.TestCase):
    """THE BASE (ludics#1042): the far side's refresh of the base branch's remote-tracking ref in a
    checkout whose ``origin/main`` lags the remote by a commit. The leg's line, its refusal and their
    place before the worktree moves are the shell suite's."""

    bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        src, self.remote, self.co = self.tmp / "src", self.tmp / "remote.git", self.tmp / "co"
        self.git("init", "-q", "-b", "main", str(src))
        for args in (["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
                     ["commit", "-q", "--allow-empty", "-m", "A"]):
            self.git("-C", str(src), *args)
        self.git("init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git("-C", str(src), "push", "-q", str(self.remote), "main")
        self.git("clone", "-q", str(self.remote), str(self.co))
        self.stale = self.git("-C", str(self.co), "rev-parse", "origin/main")
        # The remote moves on, by a commit on main and a branch the checkout never fetched.
        self.git("-C", str(src), "commit", "-q", "--allow-empty", "-m", "B")
        self.git("-C", str(src), "push", "-q", str(self.remote), "main", "main:dev")
        self.tip = self.git("-C", str(src), "rev-parse", "HEAD")

    def refresh(self, base: str = "") -> tuple[int, str, str]:
        script = (f"STATE={shlex.quote(str(self.tmp / 'state'))}\nBOX=box\n" + farside.HELPERS + leg.BASE
                  + 'refresh_base "$@"\n')
        done = subprocess.run([self.bash, "-c", script, "x", str(self.co), "origin", base, "30"],
                              capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr

    def test_a_stale_default_branch_is_fetched_to_the_remotes_tip(self) -> None:
        self.assertNotEqual(self.stale, self.tip)
        rc, out, err = self.refresh()
        self.assertEqual((rc, out), (0, f"main origin/HEAD {self.stale} {self.tip}\n"), err)
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "origin/main"), self.tip)
        # The checkout itself never moves: its branch and HEAD are the clone's.
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "HEAD"), self.stale)
        self.assertEqual(self.git("-C", str(self.co), "symbolic-ref", "HEAD"), "refs/heads/main")

    def test_a_named_base_is_fetched_even_when_the_checkout_never_had_it(self) -> None:
        rc, out, err = self.refresh("dev")
        self.assertEqual((rc, out), (0, f"dev --base unset {self.tip}\n"), err)
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "origin/dev"), self.tip)
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "origin/main"), self.stale)

    def test_no_remote_head_and_no_named_base_fetches_nothing(self) -> None:
        self.git("-C", str(self.co), "remote", "set-head", "origin", "--delete")
        rc, out, _ = self.refresh()
        self.assertEqual((rc, out), (3, ""))
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "origin/main"), self.stale)

    def test_a_failed_fetch_is_retried_once_and_lands_nothing(self) -> None:
        rc, out, err = self.refresh("no-such-1042")
        self.assertNotIn(rc, (0, 3, 124))
        self.assertEqual(out, "no-such-1042 --base unset -\n")
        self.assertEqual(err.count("no-such-1042"), 2, err)
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "origin/main"), self.stale)


class FreeSpaceFloor(unittest.TestCase):
    """THE FREE-SPACE FLOOR (ludics#981): the far side's reading of a filesystem. The refusal, its
    place before the leg's first write and the failed read's note are the shell suite's."""

    def read(self, floor: int, *paths: str, writes: int = 0, others: int = 0, locks: tuple[str, ...] = (),
             free: int | None = None) -> subprocess.CompletedProcess[str]:
        stub = "" if free is None else (
            f"import shutil, types\nshutil.disk_usage = lambda path: types.SimpleNamespace(free={free})\n")
        return subprocess.run([sys.executable, "-I", "-c", stub + leg.FLOOR_PY, str(floor), str(writes), str(others),
                               str(len(locks)), "", *locks, *paths], capture_output=True, text=True)

    def test_a_filesystem_over_the_floor_passes_and_one_under_it_exits_3_naming_the_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            free = shutil.disk_usage(tmp).free / 2**30
            self.assertEqual(self.read(0, tmp).returncode, 0)
            done = self.read(int(free) + 1000, tmp)
            self.assertEqual(done.returncode, 3)
            self.assertAlmostEqual(float(done.stdout.split()[1]), free, delta=2)
            self.assertIn(f"filesystem of {tmp}, under the floor", done.stdout)

    def test_a_worktree_not_made_yet_is_read_at_its_nearest_existing_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "not", "yet")
            done = self.read(999999999, path)
            self.assertEqual(done.returncode, 3, done.stderr)
            self.assertIn(path, done.stdout)

    def test_a_path_with_a_space_survives_the_reading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a b")
            os.mkdir(path)
            self.assertIn(shlex.quote(path), self.read(999999999, path, writes=31).stdout)

    def test_other_runs_raise_the_threshold_by_their_writes(self) -> None:
        for floor, writes, others, need in [(20, 31, 2, 93), (40, 31, 2, 102), (0, 31, 0, 31), (20, 0, 3, 20)]:
            with self.subTest(need=need):
                enough = need * 2**30
                self.assertEqual(self.read(floor, "/", writes=writes, others=others, free=enough).returncode, 0)
                short = self.read(floor, "/", writes=writes, others=others, free=enough - 1)
                self.assertEqual(short.returncode, 3)
                self.assertIn(f"need {need} GiB" if writes else "under the floor of 20 GiB", short.stdout)

    def test_only_held_standing_locks_consume_room_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, open(os.path.join(tmp, "lock"), "w") as lock:
            missing = os.path.join(tmp, "unused")
            locks = (missing, lock.name, lock.name)
            self.assertEqual(self.read(20, tmp, writes=31, free=31 << 30, locks=locks).returncode, 0)
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("need 62 GiB", self.read(20, tmp, writes=31, free=31 << 30, locks=locks).stdout)
            self.assertFalse(os.path.exists(missing))

    def test_disk_claims_exclude_self_and_idle_reservations(self) -> None:
        def run(name: str, state: str = "running", box: str = "x", **fields: Any) -> dict[str, Any]:
            return {"request_id": name, "state": state, "checkout": "/" + name,
                    "request": {"execution_host": box, "kind": "correctness", **fields}}

        records = [run("own"), run("done", "concluded"), run("far", box="y"), run("slot", standing=True),
                   run("standing leg", standing=True), run("pending", "reserved"), run("live"), run("starting", "launching")]
        records[3]["slot_reservation"] = True
        self.assertIn("floor_others=3\nfloor_standing=('/standing leg')\n", leg.disk_claims(records, "x", "own"))

    def test_suspended_leg_lock_counts_until_drained_and_an_alias_counts_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            (path / "leg-locks").mkdir()
            script = f"STATE={shlex.quote(str(path))}\n" + leg.WORKTREE + leg.FLOOR
            key = subprocess.check_output(["bash", "-c", script + 'leg_lock_file "$1"', "x", str(path)], text=True)
            records: list[dict[str, Any]] = [{"request_id": "standing", "state": "suspended", "checkout": str(path),
                                             "request": {"execution_host": "x", "standing": True}}]
            with open(key, "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                for alias in (False, True):
                    if alias:
                        records.append({"request_id": "other", "state": "running", "checkout": str(path) + "/.",
                                        "request": {"execution_host": "x", "kind": "correctness"}})
                    check = 'min_free=1 pin_writes=999999999\ndisk_room "$1" "" /'
                    done = subprocess.run(["bash", "-c", script + leg.disk_claims(records, "x", "me") + check,
                                           "x", sys.executable], capture_output=True, text=True)
                    self.assertEqual(done.returncode, 3, done.stderr)
                    self.assertIn("need 1999999998 GiB", done.stdout)

    def test_site_zero_can_have_leading_zeros(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LEG_MIN_FREE_GIB": "00"}, host="agent")
        self.assertEqual(leg.min_free_gib(cfg), "0")

    def test_a_path_that_cannot_be_read_exits_1_with_nothing_printed(self) -> None:
        done = self.read(0, "relative/nowhere/at/all")
        self.assertEqual((done.returncode, done.stdout), (1, ""))

    def test_a_floor_that_is_no_whole_number_is_a_usage_error_before_anything_is_read(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent", "FLEET_LEG_MIN_FREE_GIB": "lots"}, host="agent")
        with mock.patch.object(execution, "listing") as listing, self.assertRaises(cli.Exit) as raised:
            leg.cmd_leg(cfg, ["--request", "r", "--rev", "main", "--checkout", "/c", "--worktree", "/w", "--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("FLEET_LEG_MIN_FREE_GIB must be a whole number", str(raised.exception))
        listing.assert_not_called()


class Sweep(unittest.TestCase):
    """THE SWEEP (ludics#715): what earlier legs left on the box -- a staged file over the grace no
    process holds, a private ref whose far shell is gone -- is removed; a claimed, young or foreign
    file and a live leg's ref are kept; a claim that finds its own file swept is refused (3)."""

    bash = shutil.which("bash") or "/bin/bash"
    root = Path(leg.__file__).resolve().parents[3]
    OLD = time.time() - leg.STAGED_GRACE - 60

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name, "state")
        self.co = Path(tmp.name, "co")
        for sub in ("leg-control", "leg-files"):
            (self.state / sub).mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.co)], check=True)
        subprocess.run(["git", "-C", str(self.co), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "c"], check=True)

    def staged(self, sub: str, name: str, *, old: bool = True) -> Path:
        path = self.state / sub / name
        path.write_text("patch\n")
        if old:
            os.utime(path, (self.OLD, self.OLD))
        return path

    def ref(self, name: str) -> str:
        ref = f"refs/fleet-leg/{name}"
        subprocess.run(["git", "-C", str(self.co), "update-ref", ref, "HEAD"], check=True)
        return ref

    def refs(self) -> list[str]:
        out = subprocess.run(["git", "-C", str(self.co), "for-each-ref", "--format=%(refname)", "refs/fleet-leg/"],
                             capture_output=True, text=True, check=True).stdout
        return out.split()

    def sweep(self, body: str = 'sweep_staged "$@"', *args: str, pass_fds: tuple[int, ...] = ()) -> tuple[int, str]:
        script = (f"STATE={shlex.quote(str(self.state))}\nSKILLS_REPO={shlex.quote(str(self.root))}\n"
                  + leg.SWEEP + body + "\n")
        done = subprocess.run([self.bash, "-c", script, "x", str(self.co), *args], capture_output=True, text=True,
                              pass_fds=pass_fds)
        return done.returncode, done.stdout

    def dead_pid(self) -> int:
        child = subprocess.Popen(["true"])
        child.wait()
        return child.pid

    def test_a_stale_file_and_a_gone_shells_ref_are_swept(self) -> None:
        patch = self.staged("leg-control", "w-1.0123456789abcdef.patch")
        shipped = self.staged("leg-files", "w-1.0123456789abcdef.targets.txt")
        gone = self.ref(str(self.dead_pid()))
        rc, out = self.sweep()
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), [str(patch), str(shipped), gone])
        self.assertFalse(patch.exists() or shipped.exists())
        self.assertEqual(self.refs(), [])

    def test_a_young_a_held_or_a_foreign_file_and_a_live_ref_are_kept(self) -> None:
        young = self.staged("leg-control", "w-1.0123456789abcdef.patch", old=False)
        held = self.staged("leg-control", "w-2.0123456789abcdef.patch")
        foreign = self.staged("leg-control", "notes.txt")
        untokened = self.staged("leg-files", "w-3.0123.patch")
        link = self.state / "leg-files" / "w-4.0123456789abcdef.patch"
        link.symlink_to(foreign)
        live, odd = self.ref(str(os.getpid())), self.ref("x12")
        with open(held, "rb") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            rc, out = self.sweep()
        self.assertEqual((rc, out), (0, ""))
        for path in (young, held, foreign, untokened, link):
            self.assertTrue(os.path.lexists(path), path)
        self.assertEqual(sorted(self.refs()), sorted([live, odd]))

    def test_a_claimed_file_outlives_the_grace_in_a_later_sweep(self) -> None:
        mine = self.staged("leg-control", "w-1.0123456789abcdef.patch", old=False)
        old = f"touch -t 200001010000 {shlex.quote(str(mine))}"
        rc, out = self.sweep(f'exec 7<"$2"; sweep_staged "$1" 7 "$2" || exit; {old}; sweep_staged "$1"', str(mine))
        self.assertEqual((rc, out), (0, ""))
        self.assertTrue(mine.exists())

    def test_a_claim_whose_file_was_swept_first_is_refused(self) -> None:
        mine = self.staged("leg-control", "w-1.0123456789abcdef.patch")
        with open(mine, "rb") as f:
            os.unlink(mine)
            rc, _ = self.sweep(f'sweep_staged "$1" {f.fileno()} "$2"', str(mine), pass_fds=(f.fileno(),))
        self.assertEqual(rc, 3)

    def test_the_far_shell_s_own_ref_is_kept(self) -> None:
        rc, out = self.sweep('git -C "$1" update-ref "refs/fleet-leg/$$" HEAD; sweep_staged "$1"; git -C "$1" for-each-ref refs/fleet-leg/ | wc -l')
        self.assertEqual((rc, out.split()), (0, ["1"]))


class WorktreeReading(unittest.TestCase):
    """``common`` and ``gitdir`` (leg.WORKTREE) under the /bin/bash a Mac's far side has. Bash 3.2's
    ``cd ""`` succeeds and stays put, so a ``git rev-parse`` that failed must never reach the ``cd``:
    a plain directory would read as its own git directory, and the leg's ``--checkout ... is not a
    git checkout`` refusal, on a Mac, would never fire. Bash 5 fails that ``cd``, so only a macOS run
    of these cases can catch the shape coming back."""

    bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS

    def setUp(self) -> None:
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.tmp = Path(made.name).resolve()
        self.plain = self.tmp / "plain"
        self.plain.mkdir()
        self.co = self.tmp / "co"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(self.co)]
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.co)], capture_output=True, check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "a"], capture_output=True, check=True)
        self.wt = self.tmp / "wt"
        subprocess.run([*git, "worktree", "add", "-q", str(self.wt), "-b", "topic"], capture_output=True, check=True)

    def read(self, function: str, path: Path) -> str:
        done = subprocess.run([self.bash, "-c", leg.WORKTREE + f'{function} "$1"\n', "x", str(path)],
                              capture_output=True, text=True, cwd="/")
        return done.stdout.rstrip("\n")

    def test_a_plain_directory_reads_empty(self) -> None:
        self.assertEqual((self.read("common", self.plain), self.read("gitdir", self.plain)), ("", ""))

    def test_a_main_checkout_reads_absolute_though_git_prints_it_relative(self) -> None:
        sub = self.co / "sub"
        sub.mkdir()
        dotgit = str(self.co / ".git")
        self.assertEqual((self.read("common", self.co), self.read("gitdir", self.co)), (dotgit, dotgit))
        self.assertEqual(self.read("common", sub), dotgit)

    def test_a_linked_worktree_reads_the_checkouts_common_and_its_own_gitdir(self) -> None:
        self.assertEqual(self.read("common", self.wt), str(self.co / ".git"))
        self.assertEqual(self.read("gitdir", self.wt), str(self.co / ".git" / "worktrees" / "wt"))

    def test_a_plain_directory_as_checkout_is_the_legs_first_refusal(self) -> None:
        # The whole far side, as ForeignHome runs it. Past this line it would go on to the fetch.
        root = Path(leg.__file__).resolve().parents[3]
        script = f"STATE={shlex.quote(str(self.tmp / 'state'))}\nSKILLS_REPO={shlex.quote(str(root))}\nBOX=box\n" + farside.HELPERS + leg.LEG
        done = subprocess.run(
            [self.bash, "-s", "--", *leg_args(str(self.plain), str(self.tmp / "new"))],
            input=script, env={**os.environ, "HOME": str(self.tmp)}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stderr, f"EXECUTION LEG REFUSED box: --checkout {self.plain} is not a git checkout on box\n")


class DirtyWorktree(unittest.TestCase):
    """THE DIRTY WORKTREE (ludics#1742): the whole far side against real git, up to a control patch that applies
    nowhere, the first refusal past the worktree. A run on the fresh tree is the shell suite's."""

    bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS
    PAST = "the control patch does not apply to"

    def git(self, where: Path, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(where), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def setUp(self) -> None:
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.tmp = Path(made.name).resolve()
        self.co, remote = self.tmp / "co", self.tmp / "r.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(remote))
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.co))
        self.git(self.co, "remote", "add", "origin", str(remote))
        (self.co / ".gitignore").write_text("*.out\n")
        (self.co / "golden").write_text("a\n")
        self.git(self.co, "add", "-A")
        self.git(self.co, "commit", "-q", "-m", "A")
        self.a = self.git(self.co, "rev-parse", "HEAD")
        (self.co / ".gitignore").write_text("")
        self.git(self.co, "commit", "-q", "-am", "B: ignores nothing")
        self.b = self.git(self.co, "rev-parse", "HEAD")
        self.git(self.co, "push", "-q", "origin", "main")

    def leg(self, wt: Path | str, rev: str, **env: str) -> str:
        """The far side's stderr."""
        root = Path(leg.__file__).resolve().parents[3]
        staged = self.tmp / "state" / "leg-control"
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "p.patch").write_text("no patch\n")
        script = f"STATE={shlex.quote(str(self.tmp / 'state'))}\nSKILLS_REPO={shlex.quote(str(root))}\nBOX=box\n" + farside.HELPERS + leg.LEG
        done = subprocess.run(
            [self.bash, "-s", "--", *leg_args(str(self.co), str(wt), rev=rev, pname="p.patch", wrap=("execution", "slot"))],
            input=script, env={**os.environ, "HOME": str(self.tmp), **env}, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 1, done.stderr)
        return done.stderr

    def made(self, name: str = "wt") -> Path:
        wt = self.tmp / name
        self.assertIn(self.PAST, self.leg(wt, self.a))
        return wt

    def test_a_worktree_is_made_over_another_adds_empty_commondir(self) -> None:
        with half_made_worktree(str(self.co)) as adds:
            wt = self.made()
            self.assertEqual((self.git(wt, "rev-parse", "HEAD"), len(adds())), (self.a, 2))

    def aside(self, wt: Path, k: int) -> Path:
        return wt.parent / f".fleet-leg-aside.{wt.name}.{k}"

    def test_a_dirty_worktree_is_set_aside_whole_and_the_leg_goes_on_in_a_fresh_one(self) -> None:
        # The two kinds: a placed run's path (placement.py) and a wave's leg's (waveprep.py), both used again.
        for name in ("co-placed/w-1", "co-worktrees/w-gpu"):
            with self.subTest(name=name):
                wt = self.made(name)
                left = self.aside(wt, 1)
                (wt / "golden").write_text("promoted\n")
                (wt / "stray").write_text("s\n")
                (wt / "log.out").write_text("ignored\n")
                said = self.leg(wt, self.b)
                self.assertIn(self.PAST, said)
                self.assertIn(f"--worktree {wt} has uncommitted changes (2 path(s):  M golden;?? stray;): set aside whole as {left},", said)
                self.assertEqual([(left / f).read_text() for f in ("golden", "stray", "log.out")], ["promoted\n", "s\n", "ignored\n"])
                self.assertEqual(self.git(left, "rev-parse", "HEAD"), self.a)
                self.assertEqual((self.git(wt, "rev-parse", "HEAD"), self.git(wt, "status", "--porcelain", "--ignored")), (self.b, ""))

    def test_each_goes_to_the_first_free_path_and_nothing_there_is_replaced(self) -> None:
        wt = self.made()
        self.aside(wt, 1).symlink_to("nowhere")
        self.aside(wt, 2).write_text("mine\n")
        for k in (3, 4):
            (wt / "stray").write_text(f"{k}\n")
            self.assertIn(f"set aside whole as {self.aside(wt, k)},", self.leg(wt, self.a))
            self.assertEqual((self.aside(wt, k) / "stray").read_text(), f"{k}\n")
        self.assertEqual((os.readlink(self.aside(wt, 1)), self.aside(wt, 2).read_text()), ("nowhere", "mine\n"))

    def test_no_worktree_a_leg_takes_is_where_another_is_set_aside(self) -> None:
        # Names one of which is the other's and a number, and a hidden one: each keeps to its own.
        trees = [self.made(name) for name in ("w.1", "w.1.1", ".worker")]
        for wt in trees:
            (wt / "stray").write_text(f"{wt.name}\n")
            self.assertIn(f"set aside whole as {self.aside(wt, 1)},", self.leg(wt, self.a))
        self.assertEqual([(self.aside(wt, 1) / "stray").read_text() for wt in trees], ["w.1\n", "w.1.1\n", ".worker\n"])
        # A second reservation of such a path, there or yet to be, below it, or by a link, is refused.
        one = trees[0]
        (self.tmp / "link").symlink_to(self.aside(one, 1))
        for taken in (self.aside(one, 1), self.aside(one, 2), self.aside(one, 1) / "in", self.tmp / ".Fleet-Leg-Aside.x.1", self.tmp / "link"):
            self.assertIn(f"--worktree {taken} is at or under a .fleet-leg-aside.*,", self.leg(taken, self.a))
        self.assertFalse(self.aside(one, 2).exists())

    def test_a_link_beside_a_worktree_sends_nothing_into_another_reservation(self) -> None:
        # The other worker's worktree, at what `.fleet-leg-aside/<name>.<k>/<name>` and the next free path link to.
        other = self.made("scratch/w.1/w")
        (self.tmp / "h").mkdir()
        (self.tmp / "h" / ".fleet-leg-aside").symlink_to(self.tmp / "scratch")
        wt = self.made("h/w")
        self.aside(wt, 1).symlink_to(other)
        (wt / "stray").write_text("h\n")
        self.assertIn(f"set aside whole as {self.aside(wt, 2)},", self.leg(wt, self.a))
        self.assertEqual((self.aside(wt, 2) / "stray").read_text(), "h\n")
        self.assertEqual((self.git(other, "status", "--porcelain"), sorted(p.name for p in (self.tmp / "scratch").rglob("w*"))), ("", ["w", "w.1"]))

    def test_a_close_out_beside_it_as_a_leg_sets_a_tree_aside_stops_neither(self) -> None:
        # Two worktrees of one parent, each under its own lock: `v`'s last tree set aside is removed just before
        # the leg on `w` moves its own.
        v, w = self.made("v"), self.made("w")
        for wt in (v, w):
            (wt / "stray").write_text(f"{wt.name}\n")
        self.assertIn("set aside whole as ", self.leg(v, self.a))
        root = Path(leg.__file__).resolve().parents[3]
        (self.tmp / "close").write_text(f"STATE={shlex.quote(str(self.tmp / 'state'))}\nSKILLS_REPO={shlex.quote(str(root))}\nBOX=box\n"
                                        + farside.HELPERS + farsideclose.CLOSE)
        real, shims, said = shutil.which("git"), self.tmp / "bin", self.tmp / "closed"
        shims.mkdir()
        (shims / "git").write_text(
            f"#!{self.bash}\ncase \"$*\" in *\" worktree move \"*)\n"
            f"  PATH={shlex.quote(os.environ['PATH'])} {self.bash} -s -- {shlex.quote(str(self.aside(v, 1)))} origin 30 0 t0k '' 1"
            f" <{shlex.quote(str(self.tmp / 'close'))} >{shlex.quote(str(said))} 9>&- ;;\nesac\nexec {shlex.quote(str(real))} \"$@\"\n")
        (shims / "git").chmod(0o755)
        out = self.leg(w, self.b, PATH=f"{shims}:{os.environ['PATH']}")
        self.assertTrue(said.read_text().startswith("REMOVED\t"), said.read_text())
        self.assertIn(self.PAST, out)
        self.assertIn(f"set aside whole as {self.aside(w, 1)},", out)
        self.assertEqual((self.aside(v, 1).exists(), (self.aside(w, 1) / "stray").read_text()), (False, "w\n"))

    def test_output_only_the_old_commit_ignored_is_set_aside_too(self) -> None:
        wt = self.made()
        (wt / "log.out").write_text("x\n")
        said = self.leg(wt, self.b)
        self.assertIn(self.PAST, said)
        self.assertIn(f"is not clean at {self.b} (1 path(s): ?? log.out;): set aside whole as {self.aside(wt, 1)},", said)
        self.assertTrue((self.aside(wt, 1) / "log.out").exists())
        # farside-close reads the mark against HEAD, which this leg had moved.
        marks = Path(self.git(self.aside(wt, 1), "rev-parse", "--git-dir"))
        self.assertEqual([(marks / f).read_text() for f in ("fleet-leg", "fleet-leg-aside")], [f"{self.b}\n", f"{wt}\n"])

    def test_a_dirty_worktree_past_the_boundary_is_refused_as_it_stands(self) -> None:
        def branch(wt: Path) -> None:
            self.git(wt, "checkout", "-q", "-b", "mine")

        def unmarked(wt: Path) -> None:
            (Path(self.git(wt, "rev-parse", "--git-dir")) / "fleet-leg").unlink()

        def locked(wt: Path) -> None:
            self.git(wt, "worktree", "lock", str(wt))

        def linked(wt: Path) -> None:
            wt.rename(self.tmp / "real")
            wt.symlink_to("real")
            self.git(self.tmp / "real", "worktree", "repair")

        for n, (change, why) in enumerate(((branch, "a branch is checked out there"), (unmarked, "no leg's mark is on it"),
                                           (locked, "git worktree move: fatal: "), (linked, "it is a symlink"))):
            with self.subTest(why=why):
                wt = self.made(f"wt{n}")
                change(wt)
                (wt / "stray").write_text("s\n")
                for end in ("", "/", "//", "/."):  # a path ending in `/` or `/.` follows a link
                    said = self.leg(f"{wt}{end}", self.b)
                    self.assertIn(f"--worktree {wt}{end.strip('/') and '/.'} has uncommitted changes (1 path(s): ?? stray;), and a leg never overwrites it", said)
                    if end != "/.":
                        self.assertIn(f"(not set aside: {why}", said)
                self.assertEqual((wt / "stray").read_text(), "s\n")
                self.assertEqual(self.git(wt, "rev-parse", "HEAD"), self.a)
                self.assertEqual(list(self.tmp.glob(".fleet-leg-aside*")), [])

    def test_a_worktree_no_leg_made_gets_no_mark_from_a_leg_that_moves_it(self) -> None:
        wt = self.tmp / "own"
        self.git(self.co, "worktree", "add", "-q", "--detach", str(wt), self.a)
        self.assertIn(self.PAST, self.leg(wt, self.b))
        (wt / "stray").write_text("s\n")
        self.assertIn("(not set aside: no leg's mark is on it)", self.leg(wt, self.a))

    def test_a_status_git_cannot_read_is_set_aside_or_refused_never_run_on(self) -> None:
        wt = self.made()
        index = Path(self.git(wt, "rev-parse", "--git-dir")) / "index"
        index.write_bytes(b"not an index")
        said = self.leg(wt, self.b)
        self.assertNotIn(self.PAST, said)
        self.assertIn(f"--worktree {wt} has a status git cannot read (exit 128), and a leg never", said)
        self.assertIn("(not set aside: git worktree move: ", said)

    @unittest.skipIf(os.geteuid() == 0, "root opens every directory")
    def test_a_worktree_git_reads_only_in_part_is_set_aside_or_refused_never_run_on(self) -> None:
        def shut(path: Path) -> None:
            path.mkdir()
            (path / "new").write_text("s\n")
            path.chmod(0)
            self.addCleanup(lambda: [p.chmod(0o700) for p in self.tmp.rglob("shut")])

        wt = self.made()
        shut(wt / "shut")
        said = self.leg(wt, self.b)
        self.assertIn(self.PAST, said)
        self.assertRegex(said, r"--worktree \S+/wt cannot be read whole: UNREAD \(git exit 0: warning: .*shut.*\): set aside whole as ")
        self.assertFalse((wt / "shut").exists())
        kept = self.aside(wt, 1) / "shut"
        kept.chmod(0o700)
        self.assertEqual((kept / "new").read_text(), "s\n")
        own = self.tmp / "own"
        self.git(self.co, "worktree", "add", "-q", "--detach", str(own), self.a)
        shut(own / "shut")
        said = self.leg(own, self.b)
        self.assertNotIn(self.PAST, said)
        self.assertRegex(said, r"cannot be read whole: UNREAD .*\(not set aside: no leg's mark is on it\)")
        self.assertEqual(self.git(own, "rev-parse", "HEAD"), self.a)
        # One the new commit no longer ignores, so only the read after the checkout warns.
        wt = self.made("late")
        shut(wt / "shut.out")
        said = self.leg(wt, self.b)
        self.assertIn(self.PAST, said)
        self.assertRegex(said, r"--worktree \S+/late cannot be read whole: .*set aside whole as ")


class BoxPath(unittest.TestCase):
    """``box_path``: the two paths a leg or a hold is given, before anything reaches the box."""

    def test_a_dot_dot_component_is_refused_and_a_name_that_holds_two_dots_is_not(self) -> None:
        cfg = load_config("fleet-worker.sh", {})
        given = {"--checkout": "/h/co", "--worktree": "/h/w"}
        for flag in given:
            for path in ("/h/link/../w", "/h/link/..", "/../w", "~/../w", "/h/link/..//w/"):
                with self.subTest(flag=flag, path=path):
                    err = io.StringIO()
                    words = [word for pair in {**given, flag: path}.items() for word in pair]
                    with contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as raised:
                        leg.leg_command(cfg, ["--request", "r", "--rev", "main", *words, "--", "true"])
                    self.assertEqual(raised.exception.rc, 2)
                    self.assertIn(f"{flag} must have no .. component, not {path!r}", f"{raised.exception}{err.getvalue()}")
        for path in ("/h/a..b", "/h/..a/w", "~/a../w", "/h/./w"):
            self.assertEqual(leg.box_path(path, "--worktree"), path)


class CopyReceipts(unittest.TestCase):
    """THE RECEIPT on each copy branch of ``run_leg``: a staged file that could not reach the box."""

    def test_a_failed_retry_copy_is_no_unreached_leg(self) -> None:
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with mock.patch.object(leg, "put_file", return_value=Done(UNREACHABLE, "")), \
                mock.patch.object(leg, "publish_run_file") as publish, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(leg.run_leg(cfg, "it", running(), [], ["true"], "testbox", "/co", "/wt", "origin",
                                         "a" * 40, "patch", "30", retry=True), 4)
        publish.assert_not_called()

    def test_each_copy_that_did_not_reach_the_box_leaves_its_receipt(self) -> None:
        for stage, control, shipped, word in (("control-copy", True, False, "UNREACHABLE"), ("file-copy", False, True, "UNREACHABLE"),
                                              ("control-copy", True, False, "UNRESOLVED"), ("file-copy", False, True, "UNRESOLVED")):
            with self.subTest(stage, word=word), tempfile.TemporaryDirectory() as tmp:
                run_dir = os.path.realpath(tmp)
                Path(run_dir, "cpid").write_text(f"{os.getpid()}\nsometime\n")
                staged = os.path.join(run_dir, "staged")
                Path(staged).write_text("x\n")
                cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh",
                                  {"FLEET_LOCAL_BOX": "agent", "FLEET_BOXES": "agent rog", "BG_RUN_DIR": run_dir}, host="agent")
                record = {"request_id": "req-1", "state": "launching",
                          "request": {"execution_host": "rog", "kind": "correctness", "requested_revision": "origin/main"}}
                put = mock.Mock(return_value=Done(UNREACHABLE, "", unresolved=REFUSED if word == "UNRESOLVED" else ""))
                with mock.patch.object(leg, "put_file", put), mock.patch.object(leg, "stream") as stream, \
                        contextlib.redirect_stdout(io.StringIO()) as said:
                    rc = leg.run_leg(cfg, "req-1", record, ["--cpu"], ["true"], "rog", "/co", "/wt", "origin", "main",
                                     staged if control else "", "300", shipped=staged if shipped else "")
                self.assertEqual(rc, 4, said.getvalue())
                self.assertEqual(stream.call_count, 0, "a leg whose copy failed started its far shell")
                self.assertEqual(Path(run_dir, "unsent").read_text(), f"v1 req-1 rog {stage}\n")
                self.assertRegex(said.getvalue(), rf"EXECUTION LEG {word} rog: the .* copy is not confirmed; nothing ran")


class RunRequest(unittest.TestCase):
    """ludics#1063, THE RUN'S REQUEST: a leg that is its bg-run.sh directory's own command writes
    the request it runs for there, once; anything else writes nothing."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-run-request."))
        self.addCleanup(shutil.rmtree, self.dir)

    def cpid(self, pid: int) -> None:
        with open(os.path.join(self.dir, "cpid"), "w") as f:
            f.write(f"{pid}\nsometime\n")

    def written(self) -> str | None:
        try:
            with open(os.path.join(self.dir, "request")) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def test_the_receipt_is_written_as_the_request_is_once_and_only_by_the_directorys_command(self) -> None:
        # THE RECEIPT (ludics#1530): the same publication as the request's, under its own name.
        self.cpid(os.getpid() + 1)
        leg.publish_run_file({"BG_RUN_DIR": self.dir}, "unsent", "v1 req-1 rog ack\n", "the unsent receipt")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "unsent")), "a nested leg wrote its enclosing run's receipt")
        self.cpid(os.getpid())
        leg.publish_run_file({"BG_RUN_DIR": self.dir}, "unsent", "v1 req-1 rog ack\n", "the unsent receipt")
        leg.publish_run_file({"BG_RUN_DIR": self.dir}, "unsent", "v1 req-1 rog release\n", "the unsent receipt")
        self.assertEqual(Path(self.dir, "unsent").read_text(), "v1 req-1 rog ack\n")
        self.assertEqual(sorted(os.listdir(self.dir)), ["cpid", "unsent"])

    def test_the_directorys_own_command_writes_it_once(self) -> None:
        self.cpid(os.getpid())
        leg.mark_run_request({"BG_RUN_DIR": self.dir}, "req-1")
        self.assertEqual(self.written(), "req-1\n")
        leg.mark_run_request({"BG_RUN_DIR": self.dir}, "req-2")  # never over one already there
        self.assertEqual(self.written(), "req-1\n")
        self.assertEqual(sorted(os.listdir(self.dir)), ["cpid", "request"])  # no temporary left

    def test_anything_else_writes_nothing(self) -> None:
        leg.mark_run_request({"BG_RUN_DIR": self.dir}, "req-1")  # no cpid
        self.cpid(os.getpid() + 1)
        for env in ({"BG_RUN_DIR": self.dir}, {}, {"BG_RUN_DIR": ""}, {"BG_RUN_DIR": os.path.relpath(self.dir)},
                    {"BG_RUN_DIR": os.path.join(self.dir, "nope")}):
            leg.mark_run_request(env, "req-1")
        self.assertIsNone(self.written())

    def test_a_refused_write_is_a_warning(self) -> None:
        self.cpid(os.getpid())
        os.chmod(self.dir, 0o500)
        self.addCleanup(os.chmod, self.dir, 0o700)
        if os.access(self.dir, os.W_OK):
            self.skipTest("the directory stays writable (root)")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            leg.mark_run_request({"BG_RUN_DIR": self.dir}, "req-1")
        self.assertIsNone(self.written())
        self.assertIn(f"execution leg: warning: cannot record request req-1 in {self.dir}", err.getvalue())

    def test_the_leg_writes_it_before_the_registry_is_read(self) -> None:
        self.cpid(os.getpid())
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "agent", "BG_RUN_DIR": self.dir},
                          host="agent")
        with mock.patch.object(execution, "listing", mock.Mock(return_value=Done(UNREACHABLE, ""))), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = leg.leg_command(cfg, ["--request", "it", "--rev", "main", "--checkout", "/c", "--worktree", "/w", "--", "true"])
        self.assertEqual((rc, self.written()), (4, "it\n"))



ROOT = Path(leg.__file__).resolve().parents[3]
PY = str(ROOT / "scripts" / "py")


class WorktreeWait(unittest.TestCase):
    """THE WORKTREE WAIT (ludics#1662): ``leg_flock <bound> <line>`` on descriptor 9 of its shell,
    against a holder in another process (another open of the lock's file, as another leg's is)."""

    # A shell that keeps fd 9 open once it has said the helper's status, until the test closes its stdin.
    KEEP = 'echo "rc=$?"\nread -r _\n'

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lock = self.tmp / "lock"
        self.lock.touch()

    def hold(self, seconds: float) -> "subprocess.Popen[bytes]":
        # A holder that releases after ``seconds`` (by exiting), and says when it holds.
        holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\n"
                                   "f = open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True)\n"
                                   "time.sleep(float(sys.argv[2]))", str(self.lock), str(seconds)], stdout=subprocess.PIPE)
        assert holder.stdout is not None
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), b"held\n")
        return holder

    def shell(self, bound: str, *, after: str = "", stderr: Any = subprocess.PIPE,
              line: str = "waiting for it") -> "subprocess.Popen[bytes]":
        # The far shell's own use: fd 9 opened on the lock, the helper, its status on stdout.
        script = (f"LEG_FLOCK_PY={shlex.quote(leg.LEG_FLOCK_PY)}\nSKILLS_REPO={shlex.quote(str(ROOT))}\n"
                  + leg.WORKTREE + f'exec 9>>"$1"\nleg_flock {bound} {shlex.quote(line)}; echo "rc=$?"\n' + after)
        return subprocess.Popen(["bash", "-c", script, "x", str(self.lock)], stdout=subprocess.PIPE, stderr=stderr)

    def signal_pipe(self) -> tuple[int, int]:
        # A pipe for the helper to signal on, its write end never fd 9 (the lock's, which the fixture's
        # `exec 9>>` would take over) nor any low descriptor the shell uses.
        read_end, write_end = os.pipe()
        high = fcntl.fcntl(write_end, fcntl.F_DUPFD, 20)
        os.close(write_end)
        return read_end, high

    def probe(self) -> bool:
        # An independent try at the lock: True when it is free.
        with open(self.lock, "a") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(file, fcntl.LOCK_UN)
            return True

    def test_a_free_lock_is_taken_at_once_and_a_held_one_without_a_bound_refused(self) -> None:
        out, _ = self.shell("5").communicate(timeout=30)
        self.assertEqual(out, b"rc=0\n")
        self.hold(30)
        out, err = self.shell("0").communicate(timeout=30)
        self.assertEqual((out, err), (b"rc=3\n", b""))

    def test_a_lock_held_past_the_bound_is_refused_at_it_and_said_once(self) -> None:
        self.hold(30)
        start = time.monotonic()
        out, err = self.shell("1").communicate(timeout=30)
        self.assertEqual((out, err), (b"rc=3\n", b"waiting for it\n"))
        self.assertLess(time.monotonic() - start, 10)

    def test_a_release_inside_the_bound_is_taken_on_release(self) -> None:
        # Released once the helper has said it waits, so it is the waiting path whatever its startup.
        holder = self.hold(60)
        shell = self.shell("20")
        assert shell.stderr is not None
        self.assertEqual(shell.stderr.readline(), b"waiting for it\n")
        start = time.monotonic()
        holder.kill()
        holder.wait()
        out, _ = shell.communicate(timeout=30)
        self.assertEqual(out, b"rc=10\n")
        self.assertLess(time.monotonic() - start, 5)

    def test_a_stalled_output_pipe_cannot_carry_the_wait_past_its_bound(self) -> None:
        # The confirm checkpoint's finding 1 on #1672: the waiting line's write blocks on a full pipe
        # while the holder releases; the lock is free again before the bound has passed, but the
        # helper may not report a contended acquisition after it. Its shell keeps fd 9 (the open
        # file, and so the lock) after the helper exits, until the probe is over: a lock taken late must be
        # released by the helper itself.
        # Synchronized on the contended write itself (findings 8 and 4 on #1720): the helper's stderr is
        # wrapped so that it signals a separate pipe right before each write, and that write -- made
        # only once the lock was found held -- goes to a pipe filled until not one more byte fits.
        read_end, write_end = os.pipe()
        os.set_blocking(write_end, False)
        for chunk in (4096, 1):
            try:
                while True:
                    os.write(write_end, b"x" * chunk)
            except BlockingIOError:
                pass
        os.set_blocking(write_end, True)
        told_r, told_w = self.signal_pipe()
        tell = ("import os, sys\n"
                "class Told:\n"
                "    def __init__(self, stream):\n"
                "        self.stream = stream\n"
                "    def write(self, text):\n"
                f"        os.write({told_w}, b'!')\n"
                "        return self.stream.write(text)\n"
                "    def flush(self):\n"
                "        return self.stream.flush()\n"
                "sys.stderr = Told(sys.stderr)\n")
        holder = self.hold(60)
        script = (f"SKILLS_REPO={shlex.quote(str(ROOT))}\n" + leg.WORKTREE
                  + f"LEG_FLOCK_PY={shlex.quote(tell + leg.LEG_FLOCK_PY)}\n"
                  + 'exec 9>>"$1"\nleg_flock 4 "waiting for it" "$$"; ' + self.KEEP)
        shell = subprocess.Popen(["bash", "-c", script, "x", str(self.lock)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=write_end, pass_fds=(told_w,))
        os.close(told_w)
        told, _, _ = select.select([told_r], [], [], 30)
        signalled = os.read(told_r, 1) if told else b""
        os.close(told_r)
        self.assertEqual(signalled, b"!", "the helper never came to write its waiting line")  # EOF is no write
        holder.kill()
        holder.wait()
        os.close(write_end)
        assert shell.stdout is not None
        ready, _, _ = select.select([shell.stdout], [], [], 15)
        self.assertTrue(ready, "the helper did not end at its bound")
        line = shell.stdout.readline()
        self.assertTrue(self.probe(), "the helper left the lock held after reporting")
        os.close(read_end)
        shell.communicate(timeout=30)
        self.assertEqual(line, b"rc=3\n")

    def test_a_late_acquisition_is_released_and_refused_with_the_shells_fd_still_open(self) -> None:
        # Synchronized right after the blocking flock succeeds (finding 2 on b0a6578f): the helper's
        # fcntl is wrapped, in the test only, so that once its wait's LOCK_EX returns -- the lock held,
        # its shell's fd 9 open -- it signals a separate pipe and is held there past the deadline.
        # Whatever ends it then must leave the lock free while the shell still holds fd 9.
        told_r, told_w = self.signal_pipe()
        held_past = ("import fcntl, os, time\n"
                     "_flock = fcntl.flock\n"
                     "def flock(fd, op):\n"
                     "    _flock(fd, op)\n"
                     "    if op == fcntl.LOCK_EX:\n"
                     f"        os.write({told_w}, b'!')\n"
                     "        time.sleep(5)\n"
                     "fcntl.flock = flock\n")
        holder = self.hold(60)
        script = (f"SKILLS_REPO={shlex.quote(str(ROOT))}\n" + leg.WORKTREE
                  + f"LEG_FLOCK_PY={shlex.quote(held_past + leg.LEG_FLOCK_PY)}\n"
                  + 'exec 9>>"$1"\nleg_flock 2 "waiting for it" "$$"; ' + self.KEEP)
        shell = subprocess.Popen(["bash", "-c", script, "x", str(self.lock)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(told_w,))
        os.close(told_w)
        assert shell.stdout is not None and shell.stderr is not None
        self.assertEqual(shell.stderr.readline(), b"waiting for it\n")
        holder.kill()
        holder.wait()
        self.assertEqual(os.read(told_r, 1), b"!", "the helper never took the lock after waiting")
        os.close(told_r)
        self.assertEqual(shell.stdout.readline(), b"rc=3\n")
        self.assertTrue(self.probe(), "the helper kept a late lock")
        shell.communicate(timeout=30)

    def test_the_shell_it_waits_for_is_the_pid_it_is_given(self) -> None:
        # A pid that is gone ends the wait within a second, whoever the helper's parent is.
        self.hold(60)
        gone = subprocess.Popen(["true"])
        gone.wait()
        script = (f"SKILLS_REPO={shlex.quote(str(ROOT))}\n" + leg.WORKTREE
                  + f'exec 9>>"$1"\nleg_flock 60 "" {gone.pid}; echo "rc=$?"\n')
        start = time.monotonic()
        done = subprocess.run(["bash", "-c", script, "x", str(self.lock)], capture_output=True, timeout=30)
        self.assertEqual(done.stdout, b"rc=3\n")
        self.assertLess(time.monotonic() - start, 10)

    def test_a_waiter_whose_shell_is_gone_gives_up(self) -> None:
        self.hold(60)
        # The far shell killed (a stop, a dropped connection) while its helper waits in the foreground.
        script = (f"LEG_FLOCK_PY={shlex.quote(leg.LEG_FLOCK_PY)}\nSKILLS_REPO={shlex.quote(str(ROOT))}\n"
                  + leg.WORKTREE + 'exec 9>>"$1"\nleg_flock 60 waiting\n')
        shell = subprocess.Popen(["bash", "-c", script, "x", str(self.lock)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert shell.stderr is not None
        self.assertEqual(shell.stderr.readline(), b"waiting\n")
        found = subprocess.run(["pgrep", "-P", str(shell.pid)], capture_output=True, text=True, check=True)
        pid = int(found.stdout.split()[0])
        shell.kill()
        shell.communicate(timeout=30)
        for _ in range(100):
            if not running_pid(pid):  # a zombie a container's PID 1 never reaps is gone too
                break
            time.sleep(0.1)
        else:
            self.fail("the waiter outlived its shell by 10s")


def gate(records: Any, *, want: str = "", kind: str = "correctness", host: str = "testbox", worktree: str = "/h/wt",
         raw: str | None = None, status: int = 0) -> str:
    """THE GATE's judge on a listing a fake fleet-worker.sh prints: its verdict line."""
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp, "listing")
        listing.write_text(raw if raw is not None else json.dumps(records))
        fw = Path(tmp, "fw")
        fw.write_text(f'#!/bin/sh\necho chatter >&2\ncat {shlex.quote(str(listing))}\nexit {status}\n')
        fw.chmod(0o755)
        verdict = Path(tmp, "verdict")
        done = subprocess.run([PY, "-c", leg.GATE_PY, str(verdict), str(fw), "it", want, host, kind, worktree, "5"],
                              capture_output=True, text=True, timeout=60)
        line = verdict.read_text()
        assert line.endswith("\n") and line.count("\n") == 1, line
        assert (done.returncode == 0) == line.startswith("go"), (done.returncode, line)
        return line.rstrip("\n")


def running(**fields: Any) -> dict[str, Any]:
    record = standing("launching")
    record.update(fields)
    return record


class Gate(unittest.TestCase):
    """THE GATE (ludics#1662): the one read after the leg's last wait, judged before the runner."""

    def test_a_dispatched_record_on_a_free_box_goes(self) -> None:
        self.assertEqual(gate([running(), window("w0", "concluded")]), "go")

    def test_both_listings_of_a_window_hold_a_correctness_leg(self) -> None:
        # A window published beside the record it has not yet suspended, and a suspension whose
        # window this read does not list (the confirm checkpoint's finding 2 on #1672).
        self.assertTrue(gate([running(), window("w1")]).startswith("held measurement w1 is outstanding on testbox"))
        self.assertTrue(gate([standing()]).startswith("held it is suspended by measurement window w1"))
        # A measurement on another box is not this one's.
        other = window("w2")
        other["request"]["execution_host"] = "rog"
        self.assertEqual(gate([running(), other]), "go")

    def test_a_measurement_is_not_held_by_the_box_it_holds(self) -> None:
        measured = window("it")
        self.assertEqual(gate([measured, window("w1")], kind="measurement"), "go")

    def test_a_record_that_changed_is_refused(self) -> None:
        sha, other = "a" * 40, "b" * 40
        self.assertEqual(gate([window("w1")]), "changed its record is gone from the registry")
        self.assertEqual(gate([running(state="concluded"), window("w1")]),
                         "changed its record is concluded, no longer dispatched (launching, running, uncertain)")
        moved = running()
        moved["request"]["execution_host"] = "rog"
        self.assertEqual(gate([moved]), "changed it is now reserved on rog, not testbox")
        self.assertEqual(gate([running(checkout="/h/other")]), "changed its recorded checkout is now /h/other, not --worktree /h/wt")
        self.assertEqual(gate([running(checkout="/h/wt/")]), "go")
        bound = running(rebound_revision=other)
        bound["request"] = {**bound["request"], "standing": False, "requested_revision": sha}
        self.assertEqual(gate([bound], want=sha), f"changed it was rebound to {other}, not {sha}: run the leg with --rev {other}")
        self.assertEqual(gate([bound], want=other), "go")

    def test_its_binding_is_registry_bound_commit(self) -> None:
        from ludics.fleetworker import registry

        sha, other = "c" * 40, "d" * 40
        base = {"execution_host": "testbox", "kind": "correctness"}
        corpus = [
            {"request": {**base, "standing": True}, "resolved_revision": sha},
            {"request": {**base, "requested_revision": sha}},
            {"request": {**base, "requested_revision": "head-of:b"}, "resolved_revision": sha},
            {"request": {**base, "requested_revision": sha}, "rebound_revision": other},
            {"request": {**base, "requested_revision": "main"}},
            {"request": {**base, "requested_revision": sha.upper()}},
        ]
        for fields in corpus:
            record = {"request_id": "it", "state": "running", **fields}
            want = registry.bound_commit(record) or ""
            with self.subTest(record=record):
                self.assertEqual(gate([record], want=want), "go")
                self.assertTrue(gate([record], want="e" * 40).startswith("changed it "))

    def test_an_unread_listing_is_said_and_never_goes(self) -> None:
        self.assertEqual(gate(None, raw="not json"), "unread the registry listing is not JSON")
        self.assertEqual(gate(None, raw="{}"), "unread the registry listing is not a list of records")
        self.assertEqual(gate([running()], status=4), "unread execution list exit 4: chatter")


class JudgeOwnsItsRead(unittest.TestCase):
    """THE GATE's judge reads in its own process group, so the reap of its wrapper's command group (a
    stop, a slot's deadline: group.py's kill of the command's group) ends a stalled read with it (the
    at-open checkpoint's finding 5 on #1720)."""

    def test_real_slot_guardian_kills_the_stalled_gate_reader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reader, fw = root / "reader", root / "fw"
            fw.write_text('#!/bin/sh\nsleep 30 &\necho "$$ $!" > reader\nwait\n')
            fw.chmod(0o755)
            (root / "gate.py").write_text(leg.GATE_PY)
            wrapper = subprocess.Popen([PY, "-c", """import sys
from ludics.fleetworker import slot
slot.run_command(slot.SLOT_PREFIX, "testbox", sys.argv[1:], None, "", None)
""", "bash", "-c", leg.GATE_SH, "_", *words(
                leg.GATE_ARGS, "true", py=PY, prog="gate.py", gated="verdict", fw=str(fw), request="it", host="testbox",
                rkind="correctness", wgiven="/h/wt", fetch_timeout="25")], cwd=tmp)
            try:
                for _ in range(100):
                    if reader.exists() and reader.read_text().strip():
                        break
                    time.sleep(.05)
                pids = [int(p) for p in reader.read_text().split()]
            finally:
                wrapper.kill()
                wrapper.wait(timeout=5)
            for _ in range(50):
                if not any(running_pid(pid) for pid in pids):
                    return
                time.sleep(.05)
            for pid in pids:
                if running_pid(pid):
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
            self.fail("the reader survived the real guardian")

    def test_a_killed_judges_group_takes_its_stalled_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = Path(tmp, "reader")
            fw = Path(tmp, "fw")
            fw.write_text(f'#!/bin/sh\necho $$ > {shlex.quote(str(reader))}\nexec sleep 60\n')
            fw.chmod(0o755)
            judge = subprocess.Popen([PY, "-c", leg.GATE_PY, str(Path(tmp, "verdict")), str(fw), "it", "", "testbox",
                                      "correctness", "/h/wt", "120"], start_new_session=True)
            for _ in range(100):
                if reader.exists() and reader.read_text().strip():
                    break
                time.sleep(0.1)
            pid = int(reader.read_text())
            os.killpg(judge.pid, signal.SIGKILL)  # the group, as the slot's reap kills its command's
            judge.wait(timeout=30)
            for _ in range(50):
                if not running_pid(pid):
                    break
                time.sleep(0.1)
            else:
                self.fail("the judge's read outlived its group")

    def test_a_read_past_its_bound_is_ended_with_everything_it_started(self) -> None:
        # The reader's transport (here, a child it forks) goes with it at the judge's bound.
        with tempfile.TemporaryDirectory() as tmp:
            kid = Path(tmp, "kid")
            fw = Path(tmp, "fw")
            fw.write_text(f'#!/bin/sh\nsleep 60 &\necho $! > {shlex.quote(str(kid))}\nwait\n')
            fw.chmod(0o755)
            verdict = Path(tmp, "verdict")
            done = subprocess.run([PY, "-c", leg.GATE_PY, str(verdict), str(fw), "it", "", "testbox", "correctness",
                                   "/h/wt", "1"], capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 3)
            self.assertTrue(verdict.read_text().startswith("unread execution list did not answer in 1s"))
            pid = int(kid.read_text())
            for _ in range(50):
                if not running_pid(pid):
                    break
                time.sleep(0.1)
            else:
                self.fail("the reader's child outlived the judge's bound")


class AdmissionLookup(unittest.TestCase):
    """THE LOOKUP RETRY (slot.py, ludics#2432) through a leg's own slot entry and its probe."""

    REFUSED = "EXECUTION LEG REFUSED: cannot read the registry at slot admission"

    def started(self, root: Path, fails: int, patch: str, answer: str = "", bound: str = "25") -> subprocess.Popen[str]:
        """The leg's slot around ``echo ran``, its first ``fails`` registry reads failing at the lookup, and
        the later ones answered with ``answer``."""
        fw, script = root / "fw", root / "judge"
        fw.write_text(f"""#!/bin/sh
echo read >> {shlex.quote(str(root / "reads"))}
if [ "$(grep -c read {shlex.quote(str(root / "reads"))})" -le {fails} ]; then
  echo 'EXECUTION UNREACHABLE hub: outcome unknown'; echo '{execution.LOOKUP_FAILED} hub: no address'; exit 4
fi
{answer or f"printf '%s{chr(92)}n' '{json.dumps([running()])}'"}
""")
        fw.chmod(0o755)
        script.write_text(f"from ludics.fleetworker import slot\n{patch}\n{leg.GATE_PY}")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FLEET_", "ISSUE_WAVE_")) and k != "BG_RUN_DIR"}
        env.update(FLEET_LOCAL_BOX="testbox", FLEET_BOXES="testbox", FLEET_ANCHOR="hub",
                   FLEET_SLOT_STATE=str(root / "slots"), ISSUE_WAVE_STATE=str(root / "state"))
        return subprocess.Popen([PY, str(script), "verdict", str(fw), "it", "", "testbox", "correctness", "/h/wt", bound, "0.1",
                                 str(fw), "execution", "slot", "--wait", "5", "--", "echo", "ran"],
                                cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def ended(self, fails: int, patch: str, answer: str = "", bound: str = "25") -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.started(Path(tmp), fails, patch, answer, bound)
            out, err = proc.communicate(timeout=60)
            return proc.returncode, out, err

    def test_a_failed_lookup_is_asked_again_and_the_leg_runs(self) -> None:
        status, out, err = self.ended(2, "slot.LOOKUP_POLL = .1")
        self.assertEqual((status, out), (0, "ran\n"), err)
        self.assertIn("asking again for up to 25s", err)

    def test_one_that_goes_on_failing_is_refused_in_the_same_words_with_how_long_it_tried(self) -> None:
        status, out, err = self.ended(1000, "slot.LOOKUP_POLL, slot.LOOKUP_WAIT = .1, .5")
        said = err.splitlines()
        self.assertEqual((status, out, said[1], len(said)), (4, "", self.REFUSED, 3), err)
        self.assertRegex(said[2], r"^EXECUTION SLOT testbox: tried for \d+s \(\d+ reads?\), since no address was found")

    def test_an_answer_about_anything_else_refuses_at_once_with_its_status(self) -> None:
        for answer, status in (("echo 'EXECUTION UNREACHABLE hub: outcome unknown'; exit 4", 4), ("echo torn; exit 1", 1)):
            for fails in (0, 1):
                with self.subTest(answer=answer, fails=fails):
                    got, out, err = self.ended(fails, "slot.LOOKUP_POLL = .1", answer)
                    self.assertEqual((got, out, err.splitlines()[fails], len(err.splitlines())),
                                     (status, "", self.REFUSED, 1 + 2 * fails), err)
                    self.assertEqual("(2 reads)" in err, fails == 1)

    def test_the_legs_own_read_bound_holds_over_the_retry(self) -> None:
        # FLEET_FETCH_TIMEOUT 6: four lookups fail over four seconds, and the read after them stalls. It gets
        # the two seconds left, where a bound of its own would end it at ten.
        status, _, err = self.ended(4, "", "exec sleep 60", "6")
        self.assertEqual(status, 1, err)
        self.assertIn("asking again for up to 6s", err)
        self.assertRegex(err.splitlines()[-1], r"tried for [678]s \(5 reads\)")

    def test_a_box_whose_slot_cannot_ask_again_refuses_at_once(self) -> None:
        older = "del slot.past_lookup\nslot.cmd_slot = lambda cfg, args, *, leg_read: leg_read(None)"
        status, out, err = self.ended(1000, older)
        self.assertEqual((status, out), (4, ""))
        self.assertIn(self.REFUSED, err)

    def test_a_stop_ends_the_wait_with_nothing_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = self.started(root, 1000, "slot.LOOKUP_POLL = 60.")
            try:
                assert proc.stderr is not None
                self.assertIn("asking again", proc.stderr.readline())
                self.assertFalse((root / "slots").exists(), "a slot or a queue record is held")
                proc.terminate()
                proc.communicate(timeout=10)
            finally:
                proc.kill()
                proc.communicate()
            self.assertEqual(proc.returncode, -signal.SIGTERM)


def running_pid(pid: int) -> bool:
    """A process that exists and is no zombie: a container's PID 1 may never reap an orphan."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


# A caller over a stand-in transport: the read after its <answers> starts a descendant, publishes
# both pids and hangs; the reads before it answer.
STALLED_READER = """import json, sys
from ludics.fleetworker import execution, leg, slot, transport
from ludics.fleetworker.config import load_config
pids, answers, state = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]
count = 0
def far(*_):
    global count
    count += 1
    if count > len(answers):
        return ['bash', '-c', 'sleep 60 & echo "$$ $!" > "$1.new"; mv "$1.new" "$1"; wait', '_', pids]
    return ['bash', '-c', 'cat > /dev/null; printf %s "$1"', '_', json.dumps(answers[count - 1])]
for module in (execution, slot, transport):  # wherever a reader takes its transport from
    if hasattr(module, 'far_argv'):
        module.far_argv = far
"""


def stopped_caller_ends_its_reader(test: unittest.TestCase, verb: str, stages: Sequence[tuple[str, list[Any]]]) -> None:
    """``verb``, the Python that calls a waiting verb after ``STALLED_READER`` (its ``state`` is a
    scratch directory), leaves no process of its registry reader when it is stopped mid-read: at each
    stage, named with the registry reads answered before the one that stalls, by SIGTERM and by
    SIGKILL. The caller alone is signalled."""
    env = {k: v for k, v in os.environ.items() if k not in ("FLEET_SLOT_HELD", "FLEET_MEASUREMENT_HELD")}
    for stage, answers in stages:
        for signum in (signal.SIGTERM, signal.SIGKILL):
            with test.subTest(stage=stage, signum=signum), tempfile.TemporaryDirectory() as tmp:
                pidfile = Path(tmp, "reader")
                pids: list[int] = []
                caller = subprocess.Popen([PY, "-c", STALLED_READER + verb, str(pidfile), json.dumps(answers), tmp],
                                          env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    for _ in range(400):
                        if pidfile.exists():
                            break
                        time.sleep(.05)
                    pids = [int(n) for n in pidfile.read_text().split()]
                    test.assertTrue(all(running_pid(pid) for pid in pids))
                    caller.send_signal(signum)
                    test.assertEqual(caller.wait(timeout=10), -signum)
                    for _ in range(100):  # a killed caller's guardian ends the group just after it
                        if not any(running_pid(pid) for pid in pids):
                            break
                        time.sleep(.05)
                    test.assertEqual([pid for pid in pids if running_pid(pid)], [])
                finally:
                    caller.kill()
                    caller.wait(timeout=10)
                    for pid in pids:
                        with contextlib.suppress(ProcessLookupError):
                            os.kill(pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()

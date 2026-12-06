"""``fleet-worker.sh gate``: the reader of the checker's ``--advisory-red`` file (ludics-lite#651).

The gate's whole flow -- the checker's call, the file staged for it, the ADVISORY-RED lines and
every refusal -- is pinned end to end in issue-wave/scripts/test-fleet-worker.sh's "base gate"
section; what is here is the reader's allowlist one input at a time, the verdict line a ``--wait``
that ran out names, and the wait's deadline against a clock the suite cannot move (#872).
"""

import contextlib
import io
import types
import os
import re
import subprocess
import tempfile
import unittest
from typing import cast
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import gate, lease
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.gate import Read, advisory_red_jobs, verdict_line
from ludics.fleetworker.transport import Done

SHA = "0123456789abcdef0123456789abcdef01234567"


class HaltUnread(unittest.TestCase):
    def test_dangling_halt_refuses_all_three_readers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ludics-halt.") as tmp:
            marker = os.path.join(tmp, "HALT")
            os.symlink("missing", marker)
            os.makedirs(os.path.join(tmp, "leases", "l1"))
            with open(os.path.join(tmp, "leases", "l1", "lease"), "w", encoding="utf-8") as f:
                f.write("host=test\ntoken=mine\nsince=now\nrepo=o/r\n")
            for script, args in (
                (lease.HALTED, ["mine"]),
                (lease.ANCHOR_GATE, ["LAUNCH", "test", "0", "mine", "1", "o/r"]),
                (lease.HALT, ["fleet", "reason", "id"]),
            ):
                with self.subTest(script=script):
                    done = subprocess.run(["/bin/bash", "-c", script, "bash", *args],
                                          env={**os.environ, "ANCHOR_STATE": tmp, "BOX": "test"},
                                          capture_output=True, text=True, check=False)
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertIn("cannot read", done.stdout)
                    self.assertTrue(os.path.islink(marker))
                    self.assertFalse(os.path.exists(os.path.join(tmp, "missing")))


class TriagePin(unittest.TestCase):
    """registry.py's THE APPOINTED TRIAGE at the anchor gate (ludics#1476): a triage halt admits past
    the halt of that generation only, and the triage read names the standing halt's generation."""

    def anchor(self, tmp: str, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["/bin/bash", "-c", script, "bash", *args], env={**os.environ, "ANCHOR_STATE": tmp, "BOX": "test"},
                              capture_output=True, text=True, check=False)

    def test_the_pin_and_the_read(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ludics-halt.") as tmp:
            os.makedirs(os.path.join(tmp, "leases", "l1"))
            with open(os.path.join(tmp, "leases", "l1", "lease"), "w", encoding="utf-8") as f:
                f.write("host=test\ntoken=mine\nsince=now\nrepo=o/r\n")
            wave_halt = os.path.join(tmp, "leases", "l1", "HALT")
            gate_args = ["LAUNCH", "test", "0", "mine", "1", "o/r"]
            read = lease.ANCHOR_GATE + lease.TRIAGE_READ
            read_args = ["WAVE PREP", "t1", "1", "mine", "1", "o/r"]
            # No halt: the pin passes as an unpinned gate does -- unless strict (a launch admitted on the
            # halt's red-base override) -- and the read refuses.
            self.assertEqual(self.anchor(tmp, lease.ANCHOR_GATE, *gate_args, "h1").returncode, 0)
            done = self.anchor(tmp, lease.ANCHOR_GATE, *gate_args, "h1", "1")
            self.assertEqual((done.returncode, "the triage's halt h1 no longer stands" in done.stdout), (1, True), done.stdout)
            done = self.anchor(tmp, read, *read_args)
            self.assertEqual((done.returncode, "no halt stands" in done.stdout), (1, True), done.stdout)
            with open(wave_halt, "w", encoding="utf-8") as f:
                f.write("2026-12-05T00:00:00Z id=h1 cc red at abc\n")
            done = self.anchor(tmp, read, *read_args)
            self.assertEqual((done.returncode, done.stdout), (0, "TRIAGE HALT h1\n"))
            self.assertEqual(self.anchor(tmp, lease.ANCHOR_GATE, *gate_args, "h1").returncode, 0, "its own halt admits it")
            self.assertEqual(self.anchor(tmp, lease.ANCHOR_GATE, *gate_args, "h1", "1").returncode, 0, "strict or not")
            for pin, why in (("", "launches halted --"), ("h0", "appointed under halt h0, not this one")):
                with self.subTest(pin=pin):
                    done = self.anchor(tmp, lease.ANCHOR_GATE, *gate_args, pin)
                    self.assertEqual((done.returncode, why in done.stdout), (1, True), done.stdout)
            # A fleet-wide halt over the wave's is another generation: the pin refuses it.
            with open(os.path.join(tmp, "HALT"), "w", encoding="utf-8") as f:
                f.write("2026-12-05T01:00:00Z id=f1 anchor down\n")
            done = self.anchor(tmp, lease.ANCHOR_GATE, *gate_args, "h1")
            self.assertEqual((done.returncode, "halted fleet-wide, and the triage was appointed under halt h1" in done.stdout),
                             (1, True), done.stdout)
            self.assertEqual(self.anchor(tmp, read, *read_args).stdout, "TRIAGE HALT f1\n")
            generation = self.anchor(tmp, lease.HALT_GENERATION, "mine")
            self.assertEqual(generation.stdout, "halt present f1\n", "the halt that stops the caller: the fleet-wide one")
            # A legacy marker names no generation a triage can pin.
            with open(os.path.join(tmp, "HALT"), "w", encoding="utf-8") as f:
                f.write("2026-01-01T00:00:00Z legacy reason\n")
            done = self.anchor(tmp, read, *read_args)
            self.assertEqual((done.returncode, "has no id (a legacy marker)" in done.stdout), (1, True), done.stdout)
            self.assertEqual(self.anchor(tmp, lease.HALT_GENERATION, "mine").stdout, "halt present \n")
            os.remove(os.path.join(tmp, "HALT"))
            os.remove(wave_halt)
            self.assertEqual(self.anchor(tmp, lease.HALT_GENERATION, "mine").stdout, "halt absent\n")


class PinnedRedReason(unittest.TestCase):
    """lease.pinned_red_reason: the reason only for a successfully read, present halt of the pinned
    generation; no status word (absent, unread) is ever a generation a caller's pin can match."""

    def test_only_a_present_halt_of_the_pin_keeps_the_reason(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(anchor="anchor"))
        cases = (("halt present h1\n", 0, "h1", "red"), ("halt present h2\n", 0, "h1", ""),
                 ("halt absent\n", 0, "absent", ""), ("halt absent\n", 0, "none", ""), ("halt unread\n", 0, "unread", ""),
                 ("halt present \n", 0, "", ""), ("halt present h1\n", 4, "h1", ""), ("", 0, "h1", ""))
        for out, rc, pin, want in cases:
            with (self.subTest(out=out, rc=rc, pin=pin), mock.patch.object(lease, "run_on", return_value=Done(rc, out)),
                  mock.patch.object(lease, "prelude", return_value=""), mock.patch.object(lease, "my_token", return_value="t"),
                  mock.patch.object(lease, "err") as said):
                self.assertEqual(lease.pinned_red_reason(cfg, "LAUNCH", "box/w", pin, "red"), want)
                self.assertEqual(said.call_count, 0 if want else 1)


class GateRepository(unittest.TestCase):
    """lease.anchor_gate and lease.triage_gate refuse a non-empty repository that is not an
    owner/repo (exit 1, before the anchor is asked) instead of widening it to the any-lease gate
    (ludics#1547); an owner/repo reaches the anchor lower-cased, and no repository reaches it as ""."""

    MALFORMED = ("not a repo", "owner", "o/r/x", "/r", "o/", "o/r;x", "o/r\n", "\no/r")

    def fakes(self, out: str = "") -> tuple[mock.MagicMock, contextlib.ExitStack]:
        stack = contextlib.ExitStack()
        run_on = stack.enter_context(mock.patch.object(lease, "run_on", return_value=Done(0, out)))
        for name, value in (("prelude", ""), ("my_token", "t"), ("check_identity", "me")):
            stack.enter_context(mock.patch.object(lease, name, return_value=value))
        return run_on, stack

    def test_anchor_gate(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(anchor="anchor", lease_loss_status=6))
        for repo in self.MALFORMED:
            run_on, stack = self.fakes()
            with self.subTest(repo=repo), stack, contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(lease.anchor_gate(cfg, "LAUNCH", "box/w", False, repo=repo), 1)
                run_on.assert_not_called()
                self.assertEqual(out.getvalue(), f"LAUNCH REFUSED box/w: the repository {repo!r} is not an"
                                                 " owner/repo, so no lease can be told to hold it\n", "one line")
        for repo, word in (("Example/Project", "example/project"), ("", "")):
            run_on, stack = self.fakes()
            with self.subTest(repo=repo), stack, contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(lease.anchor_gate(cfg, "LAUNCH", "box/w", False, repo=repo), 0)
                self.assertEqual(run_on.call_args.args[3][5], word)
                self.assertEqual(out.getvalue(), "")

    def test_triage_gate(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(anchor="anchor", lease_loss_status=6))
        for repo in self.MALFORMED:
            run_on, stack = self.fakes("TRIAGE HALT h1\n")
            with self.subTest(repo=repo), stack, contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(lease.triage_gate(cfg, "WAVE PREP", "t1", repo=repo), (1, ""))
                run_on.assert_not_called()
                self.assertRegex(out.getvalue(), rf"\AWAVE PREP REFUSED t1: the repository {re.escape(repr(repo))} is not an owner/repo[^\n]*\n\Z")
        for repo, word in (("Example/Project", "example/project"), ("", "")):
            run_on, stack = self.fakes("TRIAGE HALT h1\n")
            with self.subTest(repo=repo), stack, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(lease.triage_gate(cfg, "WAVE PREP", "t1", repo=repo), (0, "h1"))
                self.assertEqual(run_on.call_args.args[3][5], word)

    def test_the_gate_verb_dies_on_its_usage_before_the_lease_is_read(self) -> None:
        cfg = load_config("/x/fleet-worker.sh", {"HOME": "/nowhere"})
        for repo in self.MALFORMED:
            with (self.subTest(repo=repo), mock.patch.object(gate, "anchor_gate", return_value=0) as anchor,
                  self.assertRaises(cli.Exit) as died):
                gate.cmd_gate(cfg, ["--target-repo", repo, "--no-wait"])
            self.assertEqual((died.exception.rc, died.exception.message), (2, "base gate: --target-repo <owner/repo> required"))
            anchor.assert_not_called()


class TriageGateWait(unittest.TestCase):
    """gate --triage-halt: a red base admitted on the triage's override is admitted only while the
    pinned halt still stands at the final read, though it was lifted while the gate waited."""

    def test_the_final_gate_is_strict_only_after_an_override(self) -> None:
        cfg = load_config("/x/fleet-worker.sh", {"HOME": "/nowhere", gate.REREAD: "0"})
        args = ["--target-repo", "o/r", "--force", "--allow-red-base", "red", "--triage-halt", "h1", "--wait", "60"]
        for reads, strict in (([Read(4, pending=True, why="no verdict"), Read(0, overridden=True)], True),
                              ([Read(4, pending=True, why="no verdict"), Read(0)], False)):
            with (self.subTest(strict=strict), mock.patch.object(gate, "anchor_gate", return_value=0) as anchor,
                  mock.patch.object(gate, "base_read", side_effect=reads),
                  mock.patch.object(gate, "pinned_red_reason", return_value="red"), mock.patch.object(gate.time, "sleep"),
                  mock.patch.object(gate, "err")):
                self.assertEqual(gate.cmd_gate(cfg, args), 0)
                self.assertEqual([c.kwargs.get("strict", False) for c in anchor.call_args_list], [False, False, strict])
                self.assertEqual({c.kwargs["triage_halt"] for c in anchor.call_args_list}, {"h1"})


class TriageGateHaltLift(unittest.TestCase):
    """The race the strict final read closes, through the real base read (gate.base_read over a fake
    checker): ``gate --wait`` reads no verdict, the triage's halt is lifted, the next verdict is red
    and admitted on the override -- and the final read refuses it. A halt still standing admits it."""

    def test_a_halt_lifted_while_the_gate_waits_refuses_the_override(self) -> None:
        checkout = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        cfg = load_config(os.path.join(checkout, "issue-wave", "scripts", "fleet-worker.sh"), {"HOME": "/nowhere", gate.REREAD: "0"})
        args = ["--target-repo", "o/r", "--force", "--allow-red-base", "red", "--triage-halt", "h1", "--wait", "60"]
        for lift, want in ((True, 1), (False, 0)):
            halt = {"standing": True}

            def anchor(_cfg: object, _verb: str, _label: str, force: bool, lost: object = None, repo: str = "",
                       triage_halt: str = "", strict: bool = False) -> int:
                # lease.py's ANCHOR_GATE, for a pinned caller: its own halt admits; none admits unless strict.
                return 1 if not force and not halt["standing"] and triage_halt and strict else 0

            def checker(*_args: object, **_kwargs: object) -> tuple[int, str | None, str]:
                checker_calls.append(1)
                if len(checker_calls) == 1:
                    return 4, None, "no verdict yet"
                halt["standing"] = not lift  # resume-launches while the gate waited
                return 1, None, "red at the tip"

            checker_calls: list[int] = []
            with (self.subTest(lift=lift), mock.patch.object(gate, "anchor_gate", side_effect=anchor),
                  mock.patch.object(gate, "pinned_red_reason", return_value="red"),
                  mock.patch.object(gate, "integration_records", return_value="[]"),
                  mock.patch.object(gate, "checker_read", side_effect=checker), mock.patch.object(gate.time, "sleep"),
                  mock.patch.object(gate, "err")):
                self.assertEqual(gate.cmd_gate(cfg, args), want)
                self.assertEqual(len(checker_calls), 2)


class AdvisoryRedFile(unittest.TestCase):
    def test_the_jobs_and_their_commits_in_the_checkers_order(self) -> None:
        text = (
            '[{"workflow":"skill scripts","sha":"%s","run":"7","job":"bash 3.2 suites, a (macos)","conclusion":"failure"},'
            ' {"job":"bash 3.2 suites, b (macos)","sha":"%s"}]\n' % (SHA, SHA)
        )
        self.assertEqual(
            advisory_red_jobs(text), [("bash 3.2 suites, a (macos)", SHA), ("bash 3.2 suites, b (macos)", SHA)]
        )

    def test_none_is_an_empty_array(self) -> None:
        self.assertEqual(advisory_red_jobs("[]\n"), [])

    def test_anything_else_refuses(self) -> None:
        for text in (
            "",
            "\n",
            "not json",
            "{}",
            "null",
            '["x"]',
            '[{"job":"x"}]',
            '[{"sha":"%s"}]' % SHA,
            '[{"job":"","sha":"%s"}]' % SHA,
            '[{"job":7,"sha":"%s"}]' % SHA,
            '[{"job":"x","sha":"%s"}]' % SHA.upper(),
            '[{"job":"x","sha":"%s"}]' % SHA[:8],
            '[{"job":"x","sha":"%s"}, 1]' % SHA,
        ):
            with self.subTest(text=text):
                self.assertIsNone(advisory_red_jobs(text))


class VerdictLine(unittest.TestCase):
    """The reason a ``gate --wait`` that ran out names (#872): shown, never classified by."""

    def test_the_first_line_that_begins_with_the_target(self) -> None:
        report = (
            "(--wait ceiling of 6 min reached with a run still unfinished or the tip unjudged)\n"
            "o/r master: NO VERDICT for the tip abcdef12 — pending\n"
            "  ci-env  in flight\n"
            "o/r master: a later line\n"
        )
        self.assertEqual(verdict_line(report, "o/r"), "o/r master: NO VERDICT for the tip abcdef12 — pending")

    def test_none_is_empty(self) -> None:
        for report in ("", "o/rr master: another repository\n", "  o/r master: indented\n"):
            with self.subTest(report=report):
                self.assertEqual(verdict_line(report, "o/r"), "")


class SingleRead(unittest.TestCase):
    def test_no_wait_reaches_the_checker_without_a_polling_wait(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(checkout=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")), env={}))
        for no_wait, result in ((True, 4), (True, 0), (False, 0), (False, 4)):
            with (self.subTest(no_wait=no_wait, result=result),
                  mock.patch.object(gate, "anchor_gate", return_value=0) as anchor,
                  mock.patch.object(gate, "integration_records", return_value=""),
                  mock.patch.object(gate, "_read", return_value="[]"),
                  mock.patch.object(gate, "base_checker", return_value=(result, "NO VERDICT YET")) as checker):
                args = ["--target-repo", "o/r"] + (["--no-wait"] if no_wait else [])
                self.assertEqual(gate.cmd_gate(cfg, args), (4 if no_wait else 1) if result else 0)
                self.assertEqual(checker.call_count, 1)
                self.assertIn("--wait=0" if no_wait else "--wait=360", checker.call_args.args[1])
                self.assertEqual("--snapshot" in checker.call_args.args[1], no_wait)
                self.assertEqual(anchor.call_count, 1 if result else 2, "green still rechecks the lease and halt")

    def test_launch_reads_a_fresh_snapshot_and_confirms_its_fetched_sha(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(checkout=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")), env={}))
        for verdict, tip, expected in ((0, SHA, 0), (0, "a" * 40, 1), (0, None, 1), (3, SHA, 1), (4, SHA, 1)):
            with (self.subTest(verdict=verdict, tip=tip),
                  mock.patch.object(gate, "integration_records", return_value=""),
                  mock.patch.object(gate, "_read", return_value="[]"),
                  mock.patch.object(gate, "base_checker", return_value=(verdict, "fresh verdict")) as checker,
                  mock.patch.object(gate, "base_checker_read", return_value=tip) as confirm):
                self.assertEqual(gate.base_gate(cfg, "o/r", "main", False, "", SHA), expected)
                self.assertEqual(checker.call_count, 1)
                self.assertIn("--snapshot", checker.call_args.args[1])
                self.assertIn("--wait=0", checker.call_args.args[1])
                self.assertEqual(confirm.call_count, 0 if verdict else 1)

    def test_no_wait_cannot_start_an_outer_polling_loop(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(env={}))
        for args in (["--no-wait", "--wait", "2"], ["--wait", "2", "--no-wait"]):
            with self.subTest(args=args), self.assertRaises(cli.Exit) as caught:
                gate.cmd_gate(cfg, list(args))
            self.assertEqual(caught.exception.message, "gate: --no-wait cannot be combined with --wait")


class WaitDeadline(unittest.TestCase):
    """``gate --wait``'s deadline bounds when a re-read may start (#872, THE WAIT): the clock is read
    again after the pause, so a late wake (a suspended host, a busy scheduler) refuses rather than
    starting a read past the deadline, and the shell suite cannot delay a sleep to show it."""

    def gate(self, clock: list[float], reads: list[Read]) -> tuple[int, int, list[str]]:
        cfg = cast(Config, types.SimpleNamespace(env={"FLEET_GATE_REREAD_INTERVAL": "1"}))
        lines: list[str] = []
        with mock.patch.object(gate, "anchor_gate", return_value=0), \
                mock.patch.object(gate, "base_read", side_effect=reads) as read, \
                mock.patch.object(gate.time, "monotonic", side_effect=clock), \
                mock.patch.object(gate.time, "sleep"), \
                mock.patch.object(gate, "err", side_effect=lines.append):
            rc = gate.cmd_gate(cfg, ["--target-repo", "o/r", "--wait", "2"])
        return rc, read.call_count, lines

    def test_a_late_wake_starts_no_read(self) -> None:
        rc, made, lines = self.gate([0.0, 0.5, 3.0], [Read(1, True, "o/r master: NO VERDICT YET"), Read(0)])
        self.assertEqual((rc, made), (1, 1))
        self.assertEqual(
            lines[-1],
            "GATE REFUSED native-worker: o/r default branch: --wait 2s ran out after 1 read(s);"
            " the last refused: o/r master: NO VERDICT YET",
        )

    def test_a_wake_in_time_reads_again(self) -> None:
        rc, made, _ = self.gate([0.0, 0.5, 1.5], [Read(1, True, "pending"), Read(0)])
        self.assertEqual((rc, made), (0, 2))


if __name__ == "__main__":
    unittest.main()

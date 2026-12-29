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
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import cast
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import gate, lease, registry, tiprun, wavedrive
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


class HaltScope(unittest.TestCase):
    """lease.py's THE HALT'S SCOPE (ludics#807), on the far side's own scripts: what ``halt`` writes, which of
    two halts is read, and that a scope moves neither ``halted``'s form nor a launch's refusal."""

    LAUNCHES = "2026-12-29T00:00:00Z,scope=launches id=w1 scan red at abc, no run reads it\n"
    ALL = "2026-12-29T00:00:00Z id=w1 cc red at abc\n"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="ludics-halt-scope.")
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.wave_halt = os.path.join(self.tmp, "leases", "l1", "HALT")
        self.fleet_halt = os.path.join(self.tmp, "HALT")
        os.makedirs(os.path.dirname(self.wave_halt))
        with open(os.path.join(self.tmp, "leases", "l1", "lease"), "w", encoding="utf-8") as f:
            f.write("host=test\ntoken=mine\nsince=now\nrepo=o/r\n")

    def anchor(self, script: str, *args: str) -> tuple[int, str]:
        done = subprocess.run(["/bin/bash", "-c", script, "bash", *args], env={**os.environ, "ANCHOR_STATE": self.tmp, "BOX": "test"},
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    def write(self, path: str, text: str | None) -> None:
        if text is None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
            return
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def halt(self, *args: str) -> str:
        """One ``halt`` far side over the wave's marker (the mutation prelude's ``mine`` given): its output."""
        rc, out = self.anchor(f"mine={shlex.quote(os.path.dirname(self.wave_halt))}\n" + lease.HALT, "wave", *args)
        self.assertEqual(rc, 0, out)
        return out

    def marker(self) -> str:
        """The wave's marker, the time in its first word written ``T``."""
        with open(self.wave_halt, encoding="utf-8") as f:
            return re.sub(r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", "T", f.read())

    def test_both_readers_take_the_one_exact_form_for_launches(self) -> None:
        stamp = "2026-12-29T00:00:00Z"
        narrow = f"{stamp},scope=launches"
        cases = ((f"{narrow} id=h1 scan red\n", True), (f"{narrow} id=h1 \nsecond line\n", True), (f"{stamp} id=h1 scan red\n", False),
                 (f"{stamp},scope=all id=h1 red\n", False), (f"{stamp},scope=launches-x id=h1 red\n", False),
                 (f"{stamp},x,scope=launches id=h1 red\n", False), (",scope=launches id=h1 red\n", False),
                 (f"{narrow} legacy red\n", False), (f"{narrow} id= red\n", False), (f"{narrow}  id=h1 red\n", False),
                 # What an older ``halt`` writes of a reason that copies the mark, its id kept, minted or (the oldest) none.
                 (f"{stamp} id=h1 {narrow} id=h1 red\n", False), (f"{stamp} {narrow} id=h1 red\n", False),
                 (f"{stamp} id=h1 red\n{narrow} id=h1 red\n", False), (f"{stamp} legacy\nupdate {narrow} id=h1 x\n", False), ("", False))
        for text, launches in cases:
            with self.subTest(text=text):
                self.write(self.fleet_halt, text)
                rc, _ = self.anchor(lease.HALT_STATE + 'read_halt "$ANCHOR_STATE" && launches_only')
                self.assertEqual((rc == 0, registry.LAUNCHES_ONLY.match(text) is not None), (launches, launches))

    def test_a_halt_writes_its_scope_and_the_wider_one_stands(self) -> None:
        self.assertEqual(self.halt("cc red", "h1", "all"), "HALTED: launches refused until resume-launches -- cc red\n")
        self.assertEqual(self.marker(), "T id=h1 cc red\n", "no scope: the marker every older copy writes")
        self.assertIn("\nscope all: the standing halt refuses runs too, and the wider scope stands", self.halt("scan red", "h2", "launches"))
        self.assertEqual(self.marker(), "T id=h1 scan red\n")
        self.write(self.wave_halt, None)
        self.assertIn("\nscope launches: this halt refuses new workers only", self.halt("scan red", "h3", "launches"))
        self.halt("scan red, owner t1", "h4", "launches")
        self.assertEqual(self.marker(), "T,scope=launches id=h3 scan red, owner t1\n", "repeated, it stays")
        with open(self.wave_halt, encoding="utf-8") as f:
            copied = f.read().rstrip("\n")
        self.assertIn("\nscope all: widened from launches", self.halt("not only a scan", "h5", "all"))
        self.assertEqual(self.marker(), "T id=h3 not only a scan\n", "the same halt, wider")
        self.halt(copied, "h6", "all")
        self.assertEqual(self.marker(), f"T id=h3 {copied}\n", "a copied marker is a reason")
        self.write(self.wave_halt, "2026-01-01T00:00:00Z legacy reason\n")
        self.assertIn("\nscope all: the standing halt has no id", self.halt("scan red", "h7", "launches"))
        self.assertRegex(self.marker(), r"\AT legacy reason\nupdate \S+ scan red\n\Z")

    def test_the_reason_read_back_is_the_one_given(self) -> None:
        reason = "scan red at abc1234, test=foo.bar, no run reads it"
        for scope in ("launches", "all"):
            self.write(self.wave_halt, None)
            self.halt(reason, "0a1b2c3d-1111-4222-8333-44445555aaaa", scope)
            with open(self.wave_halt, encoding="utf-8") as f:
                read = registry.halt_reason(f.read())
            self.assertEqual((read, tiprun.halt_shapes(read)), (reason, (["abc1234"], ["foo.bar"])), "its commit and test, none of the id's")

    def test_a_scoped_halt_reads_as_any_halt_to_whoever_does_not_know_the_scope(self) -> None:
        gate_args = ["LAUNCH", "test", "0", "mine", "1", "o/r"]
        for path, said in ((self.wave_halt, "HALTED "), (self.fleet_halt, "HALTED fleet-wide ")):
            with self.subTest(said):
                self.write(path, self.LAUNCHES)
                rc, out = self.anchor(lease.HALTED, "mine")
                self.assertEqual((rc, out), (1, said + self.LAUNCHES))
                found = wavedrive.HALT_LINE.match(out)
                self.assertEqual(found and found.group(1), "w1", "the driver's read of the halt's id")
                self.assertEqual(registry.halt_generation(self.LAUNCHES), "w1")
                self.assertEqual(self.anchor(lease.HALT_GENERATION, "mine"), (0, "halt present w1\n"))
                self.assertEqual(self.anchor(lease.ANCHOR_GATE + lease.TRIAGE_READ, "WAVE PREP", "t1", "1", "mine", "1", "o/r"),
                                 (0, "TRIAGE HALT w1\n"))
                rc, out = self.anchor(lease.ANCHOR_GATE, *gate_args)
                self.assertEqual((rc, "LAUNCH REFUSED test: launches halted" in out), (1, True), "no new worker under either scope")
                self.assertEqual(self.anchor(lease.ANCHOR_GATE, *gate_args, "w1"), (0, ""), "but its own triage owner")
                self.write(path, None)

    def test_the_wider_of_two_halts_is_read_the_fleet_wide_one_on_a_tie(self) -> None:
        fleet_launches, fleet_all = (text.replace("w1", "f1") for text in (self.LAUNCHES, self.ALL))
        for fleet, wave, read in ((fleet_launches, self.ALL, "HALTED " + self.ALL + "HALTED fleet-wide " + fleet_launches), (fleet_launches, self.LAUNCHES, "HALTED fleet-wide " + fleet_launches),
                                  (fleet_all, self.LAUNCHES, "HALTED fleet-wide " + fleet_all), (fleet_all, self.ALL, "HALTED fleet-wide " + fleet_all),
                                  (fleet_launches, None, "HALTED fleet-wide " + fleet_launches)):
            with self.subTest(fleet=fleet, wave=wave):
                self.write(self.fleet_halt, fleet)
                self.write(self.wave_halt, wave)
                self.assertEqual(self.anchor(lease.HALTED, "mine"), (1, read))
        # A caller whose lease cannot be read is still told of the fleet-wide halt.
        os.mkdir(os.path.join(self.tmp, "leases", "odd"))
        os.mkdir(os.path.join(self.tmp, "leases", "odd", "lease"))
        self.assertEqual(self.anchor(lease.HALTED, "nobody"), (1, "HALTED fleet-wide " + fleet_launches))

    def test_a_wave_s_triage_owner_is_not_launched_past_a_fleet_wide_halt(self) -> None:
        self.write(self.fleet_halt, self.LAUNCHES.replace("w1", "f1"))
        self.write(self.wave_halt, self.ALL)
        for pin, why in (("w1", "halted fleet-wide, and the triage was appointed under halt w1, not this one -- 2026-12-29T00:00:00Z,scope=launches id=f1"),
                         ("f1", "halted, and the triage was appointed under halt f1, not this one -- 2026-12-29T00:00:00Z id=w1")):
            rc, out = self.anchor(lease.ANCHOR_GATE, "LAUNCH", "test", "0", "mine", "1", "o/r", pin)
            self.assertEqual((rc, why in out), (1, True), out)
        self.write(self.fleet_halt, None)
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, "LAUNCH", "test", "0", "mine", "1", "o/r", "w1"), (0, ""))

    def test_the_command_line(self) -> None:
        cfg = cast(Config, types.SimpleNamespace(lock_wait="1"))
        sent: list[list[str]] = []

        def far(_cfg: object, _script: str, args: list[str], *_rest: object) -> int:
            sent.append(args[3:5] + args[6:])
            return 0

        with (mock.patch.object(lease, "_anchor", side_effect=far), mock.patch.object(lease, "check_identity"),
              mock.patch.object(lease, "my_token", return_value="t")):
            for args, want in ((["red"], ["wave", "red", "all"]), (["launches", "are", "red"], ["wave", "launches are red", "all"]),
                               (["--scope", "launches", "scan", "red"], ["wave", "scan red", "launches"]),
                               (["--scope", "all", "red"], ["wave", "red", "all"]),
                               (["--fleet", "--scope", "launches", "r"], ["fleet", "r", "launches"]),
                               (["--scope", "launches", "--fleet", "r"], ["fleet", "r", "launches"]),
                               # After --fleet the rest was always the reason, one that begins with -- included.
                               (["--fleet", "--wait is broken on every box"], ["fleet", "--wait is broken on every box", "all"]),
                               (["--fleet", "--wait", "is", "broken"], ["fleet", "--wait is broken", "all"])):
                self.assertEqual((lease.cmd_halt(cfg, args), sent.pop()), (0, want))
            for args, why in ((["--scope", "runs", "r"], "halt: one --scope, launches"), (["--scope"], "halt: one --scope, launches"),
                              (["--scope", "all", "--scope", "launches", "r"], "halt: one --scope, launches"),
                              (["--fleet", "--scope", "launches", "--scope", "all", "r"], "halt: one --scope, launches"),
                              (["--wide", "r"], "unknown option --wide"), (["--scope", "launches"], "halt: give the reason"),
                              (["--scope", "launches", " "], "a reason that says why no run depends on the red")):
                with self.subTest(args=args), self.assertRaises(cli.Exit) as died:
                    lease.cmd_halt(cfg, args)
                self.assertIn(why, died.exception.message)
            with self.assertRaises(cli.Exit):
                lease.cmd_resume_launches(cfg, ["--scope", "launches"])
        self.assertEqual(sent, [], "nothing halted on a usage error")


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


STUDIO, MACBOOK = "Lukaszs-Mac-Studio", "Lukaszs-MacBook-Pro"
SKILLS = "lukstafi/ludics"


class OneMachine(unittest.TestCase):
    """lease.py's THE ONE-MACHINE RULE (ludics#1562), end to end through ANCHOR_GATE's far side on
    real lease files in a temporary anchor state: same machine and either set holding the skills
    repository refuses, naming the other lease and its holder; distinct machines warn on stderr and
    admit; neither set holding it is silent; a lone lease is silent."""

    MAP = "*mac-studio*=mac-studio *macbook-pro*=macbook-pro studio-a*=studio studio-b=studio"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ludics-one-machine.")
        self.addCleanup(self.tmp.cleanup)
        self.map = self.MAP
        lease._NOTED.clear()  # pyright: ignore[reportPrivateUsage]

    def plant(self, lease_id: str, host: str, *repos: str) -> None:
        os.makedirs(os.path.join(self.tmp.name, "leases", lease_id), exist_ok=True)
        with open(os.path.join(self.tmp.name, "leases", lease_id, "lease"), "w", encoding="utf-8") as f:
            f.write(f"host={host}\ntoken=tok-{lease_id}\nsince=2026-12-08T00:00:00Z\n")
            f.write("".join(f"repo={repo}\n" for repo in repos))

    def gate(self, mine: str = "m", repo: str = "", force: bool = False, triage_halt: str = "",
             cotenancy: bool = True) -> tuple[int, str, str]:
        cfg = cast(Config, types.SimpleNamespace(anchor="anchor", lease_loss_status=1, skills_repository=SKILLS,
                                                 hostname_map=self.map))

        def run_on(_cfg: object, _box: str, script: str, args: list[str], capture: bool = False,
                   stdout_to_stderr: bool = False) -> Done:
            done = subprocess.run(["/bin/bash", "-c", script, "bash", *args], capture_output=True, text=True, check=False,
                                  env={**os.environ, "ANCHOR_STATE": self.tmp.name, "BOX": "anchor"})
            self.assertEqual(done.stderr, "")
            if not capture:
                (sys.stderr if stdout_to_stderr else sys.stdout).write(done.stdout)
            return Done(done.returncode, done.stdout if capture else "")

        with (mock.patch.object(lease, "run_on", side_effect=run_on), mock.patch.object(lease, "prelude", return_value=""),
              mock.patch.object(lease, "my_token", return_value=f"tok-{mine}"),
              mock.patch.object(lease, "check_identity", return_value="me"),
              contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as said):
            rc = lease.anchor_gate(cfg, "GATE", "native-worker", force, repo=repo, triage_halt=triage_halt,
                                   cotenancy=cotenancy)
        return rc, out.getvalue(), said.getvalue()

    def test_a_lone_lease_passes_silently(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", "o/r", SKILLS)
        self.assertEqual(self.gate(repo="o/r"), (0, "", ""))
        self.assertEqual(self.gate(repo=SKILLS), (0, "", ""))

    def test_same_machine_refuses_whichever_set_holds_it(self) -> None:
        # The skills repository second in the caller's set, the target its first; then the roles reversed.
        for mine_repos, peer_repos, who in ((("o/r", SKILLS), ("x/y",), "your set holds"),
                                            (("o/r",), (SKILLS,), "its set holds"),
                                            (("o/r",), ("x/y", "Lukstafi/Ludics"), "its set holds"),
                                            (("o/r", SKILLS), ("x/y", SKILLS), "both sets hold")):
            with self.subTest(who=who, peer=peer_repos):
                shutil.rmtree(os.path.join(self.tmp.name, "leases"), ignore_errors=True)
                self.plant("m", f"{STUDIO}/session-1", *mine_repos)
                self.plant("p", f"{STUDIO.lower()}/session-2", *peer_repos)
                rc, out, said = self.gate(repo="o/r")
                self.assertEqual((rc, said), (1, ""))
                self.assertRegex(out, rf"\AGATE REFUSED native-worker: lease p of {STUDIO.lower()}/session-2 since"
                                      rf" 2026-12-08T00:00:00Z \[[^]]*\] is held on mac-studio, this coordinator's"
                                      rf" machine too, and {who} the skills repository {SKILLS} -- [^\n]*\n\Z")

    def test_distinct_machines_warn_from_either_side_and_admit(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", SKILLS)
        self.plant("p", f"{MACBOOK}/session-2", "ahrefs/ocannl")
        for mine, other, there, here in (("m", "p", "macbook-pro", "mac-studio"), ("p", "m", "mac-studio", "macbook-pro")):
            target = SKILLS if mine == "m" else "ahrefs/ocannl"
            with self.subTest(mine=mine):
                rc, out, said = self.gate(mine=mine, repo=target)
                self.assertEqual((rc, out), (0, ""))
                self.assertRegex(said, rf"\AGATE NOTE native-worker: lease {other} of [^ ]+/session-[12] since [^\n]* is"
                                       rf" held on {there}, another machine than this coordinator's \({here}\), and"
                                       rf" [^\n]* -- allowed across machines \(ludics#1562\)\n\Z")
                self.assertEqual(self.gate(mine=mine, repo=target), (0, "", ""),
                                 "a second read in one process repeats no identical NOTE")

    def test_neither_set_holding_it_is_silent(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", "o/r")
        self.plant("p", f"{STUDIO}/session-2", "lukstafi/ludics-lite", "x/lukstafi", "ludics/lukstafi")
        self.assertEqual(self.gate(), (0, "", ""))

    def test_a_remote_peer_read_first_cannot_mask_a_local_one(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", SKILLS)
        self.plant("a-remote", f"{MACBOOK}/session-2", "x/y")
        self.plant("z-local", f"{STUDIO}/session-3", "q/r")
        rc, out, said = self.gate(repo=SKILLS)
        self.assertEqual((rc, said), (1, ""), "a refusal says no NOTE")
        self.assertRegex(out, r"\AGATE REFUSED native-worker: lease z-local of [^\n]*this coordinator's machine too[^\n]*\n\Z")

    def test_hostname_aliases_join_through_the_map_only(self) -> None:
        self.plant("m", "Studio-A1/session-1", SKILLS)
        self.plant("p", "STUDIO-B/session-2", "x/y")
        rc, out, _ = self.gate()
        self.assertEqual(rc, 1)
        self.assertIn("is held on studio, this coordinator's machine too", out)
        self.map = "old-studio=Studio"  # a box named in another case meets its own hostname (checkpoint, #1677)
        shutil.rmtree(os.path.join(self.tmp.name, "leases"))
        self.plant("m", "old-studio/session-1", SKILLS)
        self.plant("p", "Studio/session-2", "x/y")
        rc, out, _ = self.gate()
        self.assertEqual(rc, 1)
        self.assertIn("is held on studio, this coordinator's machine too", out)
        shutil.rmtree(os.path.join(self.tmp.name, "leases"))
        self.plant("m", "Studio-A1/session-1", SKILLS)
        self.plant("p", "STUDIO-B/session-2", "x/y")
        self.map = ""  # control: with no map entry to join them they are two machines
        rc, out, said = self.gate()
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("is held on studio-b, another machine than this coordinator's (studio-a1)", said)

    def test_no_force_or_triage_pin_lifts_it(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", SKILLS)
        self.plant("p", f"{STUDIO}/session-2", "x/y")
        self.assertEqual(self.gate(force=True)[0], 1)
        with open(os.path.join(self.tmp.name, "leases", "m", "HALT"), "w", encoding="utf-8") as f:
            f.write("2026-12-08T00:00:00Z id=h1 red\n")
        rc, out, _ = self.gate(triage_halt="h1")
        self.assertEqual(rc, 1)
        self.assertIn("lease p of", out)
        os.remove(os.path.join(self.tmp.name, "leases", "p", "lease"))
        self.assertEqual(self.gate(triage_halt="h1"), (0, "", ""), "the pin's own admission, the peer released")
        rc, out, _ = self.gate()
        self.assertEqual((rc, "launches halted" in out), (1, True), "the halt's own refusal passes through")

    def test_what_cannot_be_read_refuses(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", "o/r")
        os.makedirs(os.path.join(self.tmp.name, "leases", "broken"))
        with open(os.path.join(self.tmp.name, "leases", "broken", "lease"), "w", encoding="utf-8") as f:
            f.write("not a lease\n")
        rc, out, _ = self.gate()
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"\AGATE REFUSED native-worker: lease entry 'broken' on the anchor cannot be read, [^\n]*"
                              r"\(fail-closed\)[^\n]*\n\Z")
        shutil.rmtree(os.path.join(self.tmp.name, "leases", "broken"))
        self.plant("p", "/session-2", SKILLS)
        rc, out, _ = self.gate()
        self.assertEqual(rc, 1)
        self.assertIn("lease p of /session-2 since", out)
        self.assertIn("names no machine", out)

    def test_the_lifecycle_gate_and_a_malformed_knob(self) -> None:
        self.plant("m", f"{STUDIO}/session-1", SKILLS)
        self.plant("p", f"{STUDIO}/session-2", "x/y")
        self.assertEqual(self.gate(cotenancy=False), (0, "", ""), "the lifecycle verbs' gate reads no one-machine rule")
        for knob in ("ludics", "a/b/c", "o/r;x"):
            cfg = cast(Config, types.SimpleNamespace(anchor="anchor", lease_loss_status=1, skills_repository=knob,
                                                     hostname_map=""))
            with (self.subTest(knob=knob), mock.patch.object(lease, "run_on") as never,
                  mock.patch.object(lease, "check_identity", return_value="me"),
                  mock.patch.object(lease, "my_token", return_value="tok-m"),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                self.assertEqual(lease.anchor_gate(cfg, "LAUNCH", "box/w", False, cotenancy=True), 1)
                never.assert_not_called()
                self.assertIn("FLEET_SKILLS_REPOSITORY", out.getvalue())

    def test_the_block_reads_fail_closed(self) -> None:
        good = "MINE\tm\nlive\tm\th/s\tnow\to/r\nunread\t\nEND\n"
        self.assertEqual(lease.parse_cotenancy(good), ("m", [lease.Held("m", "h/s", "now", ("o/r",))], [""]))
        for bad in ("", "END\n", "MINE\tm\n", "MINE\tm\nEND", "MINE\t\nEND\n", "MINE\tm\nstray\nEND\n",
                    "MINE\tm\nlive\tm\th\tnow\nEND\n", "MINE\tm\nlive\t\th\tnow\to/r\nEND\n",
                    "MINE\tm\nunread\ta\tb\nEND\n", "GATE REFUSED x\nMINE\tm\nEND\n"):
            with self.subTest(bad=bad):
                self.assertIsNone(lease.parse_cotenancy(bad))
        refused, warned = lease.one_machine("gone", [], [], SKILLS, "")
        self.assertEqual((len(refused), warned), (1, []), "the caller's own lease missing from the read refuses")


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
                       triage_halt: str = "", strict: bool = False, cotenancy: bool = False) -> int:
                self.assertTrue(cotenancy, "every gate read applies THE ONE-MACHINE RULE (lease.py)")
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
        # A NO VERDICT (4) reads the tip too: on the fetched base it stays pending, past it it is a
        # refusal no wait lifts (gate.py's header, launch --wait).
        for verdict, tip, expected in ((0, SHA, 0), (0, "a" * 40, 1), (0, None, 1), (3, SHA, 1), (4, SHA, 1), (4, "a" * 40, 1)):
            with (self.subTest(verdict=verdict, tip=tip),
                  mock.patch.object(gate, "integration_records", return_value=""),
                  mock.patch.object(gate, "_read", return_value="[]"),
                  mock.patch.object(gate, "base_checker", return_value=(verdict, "fresh verdict")) as checker,
                  mock.patch.object(gate, "base_checker_read", return_value=tip) as confirm):
                self.assertEqual(gate.base_gate(cfg, "o/r", "main", False, "", SHA), expected)
                self.assertEqual(checker.call_count, 1)
                self.assertIn("--snapshot", checker.call_args.args[1])
                self.assertIn("--wait=0", checker.call_args.args[1])
                self.assertEqual(confirm.call_count, 0 if verdict == 3 else 1)
                if verdict == 4:
                    self.assertEqual(gate.base_check(cfg, "o/r", "main", False, "", SHA).pending, tip == SHA)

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

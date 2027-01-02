"""ludics.fleetworker.transport: the coordinator's fleet configuration on the far side (ludics-lite#632),
the registry pin a fleet-worker.sh started there checks (config.pin_refusal), and a shipped program's
payload on its fd 3 (ludics-lite#636)."""

import contextlib
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from collections.abc import Mapping
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import __main__ as fleet_main
from ludics.fleetworker import assign, board, boardstore, execution, farside, leg, registry, tiprun
from ludics.fleetworker.config import REGISTRY_PIN, Config, load_config, pin_refusal, registry_pin
from ludics.fleetworker import sshlog, transport
from ludics.fleetworker.transport import (
    FORWARDED,
    PAYLOAD_ON_FD,
    BoxRefused,
    Done,
    far_argv,
    forwarded,
    prelude,
    put_file,
    run_on,
)

SCRIPT = "/repo/issue-wave/scripts/fleet-worker.sh"
BG_RUN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "issue-wave", "scripts", "bg-run.sh")
# A box's own ~/.config/fleet/env.sh, every forwarded knob set to something else.
BOX_ENV = {
    "FLEET_BOXES": "elsewhere",
    "FLEET_HOSTNAME_MAP": "*=elsewhere",
    "FLEET_ANCHOR": "nowhere",
    "FLEET_ANCHOR_STATE": "/not/the/registry",
    "FLEET_LAB_HOST": "nowhere",
    "FLEET_BOX_CORRECTNESS_SLOTS": "elsewhere=1",
    "FLEET_BOX_GPU_TOKENS": "elsewhere=1",
    "FLEET_BOX_CPU_ON_TOKENS": "elsewhere",
    "FLEET_SKILLS_REPO": "/elsewhere/skills",
}


def coordinator(**env: str) -> Config:
    return load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", **env}, host="h")


def far_config(cfg: Config, box: str, box_env: Mapping[str, str]) -> Config:
    """What a fleet-worker.sh started by ``fleet_worker`` on the box reads: the box's environment,
    the forwarded pairs over it."""
    return load_config(SCRIPT, {**box_env, **dict(forwarded(cfg, box))}, host="far")


def run_far(cfg: Config, box: str, tail: str, env: Mapping[str, str],
            *, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """The far side's prelude and ``tail``, run here by bash as ``bash -s`` would run it on the box."""
    bash = shutil.which("bash") or "/bin/bash"
    return subprocess.run([bash, "-s"], input=prelude(cfg, box) + tail, capture_output=True, text=True,
                          env={"PATH": os.environ.get("PATH", ""), "HOME": "/home/far", **env},
                          check=False, timeout=timeout)


class CallersGit(unittest.TestCase):
    def test_no_far_side_command_sees_the_callers_repository_variables(self) -> None:
        planted = {name: "/caller" for name in (
            "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX")}
        kept = {"GIT_CONFIG_COUNT": "0"}  # names no repository, and may carry a box's credentials
        done = run_far(coordinator(FLEET_BOXES="hub far"), "hub", "env\n", {**planted, **kept})
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = dict(line.split("=", 1) for line in done.stdout.splitlines() if line.startswith("GIT_"))
        self.assertEqual(seen, kept)


    def test_only_the_callers_own_command_gets_them_from_the_entry(self) -> None:
        planted = {name: "/caller" for name in farside.GIT_REPO_VARS}
        kept = {"GIT_CONFIG_COUNT": "0"}
        for argv, passed in (
            (["execution", "slot", "--cpu", "--", "git", "status"], True),
            (["execution", "hold", "--", "git", "status"], True),
            (["execution", "leg", "--", "git", "status"], False),
            (["execution", "assign"], False),
            (["--lease-status", "--own-refreshed", "launch", "hub"], False),
            (["wave", "drive"], False),
            (["sibling-scan", "o/r", "--", "true"], False),
            (["last-pushed"], False),
            ([], False),
        ):
            with self.subTest(argv=argv), mock.patch.dict(os.environ, {**planted, **kept}):
                seen: dict[str, str] = {}

                def verb(_cfg: Config, _verb: str, _rest: list[str], seen: dict[str, str] = seen) -> int:
                    seen.update((name, value) for name, value in os.environ.items() if name in planted or name in kept)
                    return 0

                with (mock.patch.object(fleet_main, "run_verb", side_effect=verb),
                      mock.patch.object(fleet_main, "load_config", return_value=coordinator(FLEET_BOXES="hub"))):
                    self.assertEqual(fleet_main.dispatch([SCRIPT, *argv]), 0)
                self.assertEqual(seen, {**planted, **kept} if passed else kept)


class Forwarded(unittest.TestCase):
    def test_a_far_fleet_worker_resolves_every_fact_as_the_coordinator_does(self) -> None:
        cfg = coordinator(FLEET_BOXES="hub far", FLEET_ANCHOR="hub", FLEET_ANCHOR_STATE="/srv/registry",
                          FLEET_BOX_CORRECTNESS_SLOTS="far=2", FLEET_BOX_GPU_TOKENS="far=1", FLEET_LAB_HOST="far",
                          FLEET_BOX_CPU_ON_TOKENS="far",
                          FLEET_HOSTNAME_MAP="far*=far", FLEET_SKILLS_REPO="/opt/skills")
        far = far_config(cfg, "far", BOX_ENV)
        for name in ("boxes", "hostname_map", "anchor", "anchor_state", "lab_host", "slots", "gpu_tokens", "cpu_on_tokens",
                     "skills_repo"):
            self.assertEqual(getattr(far, name), getattr(cfg, name), name)
        self.assertEqual(pin_refusal(far), "")

    def test_the_defaults_travel_resolved_and_unexpanded(self) -> None:
        # The default roster's slot spec is the coordinator's resolution, and an unset anchor state
        # is ISSUE_WAVE_STATE's literal $HOME path: it names a directory ON THE ANCHOR, so the box in
        # between never expands it with its own HOME.
        cfg = coordinator()
        pairs = dict(forwarded(cfg, "far"))
        self.assertEqual(list(pairs), [*FORWARDED, REGISTRY_PIN])
        self.assertEqual(pairs["FLEET_ANCHOR_STATE"], "$HOME/.local/state/issue-wave")
        self.assertEqual(pairs["FLEET_SKILLS_REPO"], "$HOME/ludics")
        far = far_config(cfg, "far", BOX_ENV)
        self.assertEqual((far.slots, far.gpu_tokens, far.anchor_state), (cfg.slots, cfg.gpu_tokens, cfg.anchor_state))
        self.assertEqual(pin_refusal(far), "")

    def test_an_empty_spec_is_a_value_and_stays_one(self) -> None:
        cfg = coordinator(FLEET_BOX_CORRECTNESS_SLOTS="", FLEET_BOX_GPU_TOKENS="", FLEET_BOX_CPU_ON_TOKENS="")
        far = far_config(cfg, "far", BOX_ENV)
        self.assertEqual((far.slots, far.gpu_tokens, far.cpu_on_tokens), ("", "", ""))

    def test_the_boxes_own_knobs_never_travel(self) -> None:
        cfg = coordinator(FLEET_SLOT_STATE="/hub/slots", ISSUE_WAVE_STATE="/hub/state", FLEET_SYSTEMD_INHIBIT="x",
                          FLEET_CAFFEINATE="y", FLEET_TMUX_SOCKET="s", FLEET_COORDINATOR="c", FLEET_FETCH_TIMEOUT="1")
        names = {name for name, _ in forwarded(cfg, "far")}
        for own in ("FLEET_LOCAL_BOX", "FLEET_SLOT_STATE", "ISSUE_WAVE_STATE", "FLEET_SYSTEMD_INHIBIT",
                    "FLEET_CAFFEINATE", "FLEET_TMUX_SOCKET", "FLEET_COORDINATOR", "FLEET_FETCH_TIMEOUT"):
            self.assertNotIn(own, names)
        # ISSUE_WAVE_STATE reaches the far side only as the anchor state it defaults.
        self.assertEqual(dict(forwarded(cfg, "far"))["FLEET_ANCHOR_STATE"], "/hub/state")

    def test_a_local_anchor_travels_as_the_coordinators_box_name(self) -> None:
        cfg = coordinator(FLEET_ANCHOR="local", FLEET_LAB_HOST="local")
        pairs = dict(forwarded(cfg, "far"))
        self.assertEqual((pairs["FLEET_ANCHOR"], pairs["FLEET_LAB_HOST"]), ("hub", "hub"))
        self.assertEqual(pairs[REGISTRY_PIN], registry_pin("hub", cfg.anchor_state))
        # To the coordinator's own box, `local` means what it says.
        self.assertEqual(dict(forwarded(cfg, "hub"))["FLEET_ANCHOR"], "local")
        self.assertEqual(pin_refusal(load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub", **dict(forwarded(cfg, "hub"))}, host="h")), "")


class FleetWorker(unittest.TestCase):
    def test_only_the_started_process_gets_the_coordinators_knobs(self) -> None:
        cfg = coordinator(FLEET_ANCHOR="hub", FLEET_BOXES="hub far")
        done = run_far(cfg, "far", 'fleet_worker sh -c \'echo "$FLEET_ANCHOR|$FLEET_BOXES"\'\nprintf "shell=%s\\n" "$(printenv FLEET_ANCHOR)"\n',
                       BOX_ENV)
        self.assertEqual(done.returncode, 0, done.stderr)
        # The far shell keeps the box's own: a launch's tmux server started from it never holds them.
        self.assertEqual(done.stdout, "hub|hub far\nshell=nowhere\n")

    def test_a_local_anchor_with_no_name_to_give_refuses_the_start(self) -> None:
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "", "FLEET_ANCHOR": "local"}, host="h")
        done = run_far(cfg, "far", "fleet_worker echo started\necho \"after=$?\"\n", BOX_ENV)
        self.assertEqual(done.stdout, "after=2\n", "nothing starts, the far side goes on to say so")
        self.assertIn("fleet-worker.sh not started on far: the coordinator's FLEET_ANCHOR is local", done.stderr)
        # Its own box still runs it: `local` is the same box there.
        self.assertEqual(run_far(cfg, "local", "fleet_worker echo started\n", {}).stdout, "started\n")


    def test_the_far_sides_that_start_fleet_worker_go_through_it(self) -> None:
        # The leg's slot or hold (its nested slots inherit from it) and tip-run's slot --bg: the two
        # far sides that start a fleet-worker.sh (the shell suite drives the leg's over ssh).
        wrap = 'fleet_worker ${entry[@]+"${entry[@]}"} "${wrap[@]}"'
        self.assertIn(wrap + ' --cpu --short --deadline "$plan_bound" -- "${gate[@]}" observed= -- "./$pin_plan"', leg.LEG)
        self.assertIn(wrap + ' -- "${gate[@]}" observed="$gated.say" -- bash "$results.sh"', leg.LEG)
        self.assertIn('dir=$(fleet_worker "$fw" execution slot --bg', tiprun.FAR)


class LocalScript(unittest.TestCase):
    """What a local far side reads its script from: a file with no name, and the pipe where there is none."""

    # Jobs in the background, a line read by the shell and one by a process it starts, and a function longer than the block bash
    # reads: each moves or shares the script's offset, and a shell that lost its place skips or repeats a line.
    TAIL = ("[ -f /dev/stdin ] && echo file || echo pipe\n"
            + "".join(f'( sleep 0.01; /bin/echo job >/dev/null ) &\n/bin/echo {i}\n' for i in range(40))
            + "long() {\n" + ": a line of a function that spans blocks\n" * 3000 + "}\nlong\n"
            + "wait\nIFS= read -r line; echo \"$line\"\nthe line the shell reads itself\n"
            + "sh -c 'IFS= read -r line; echo \"child $line\"'\nreads one line\necho \"args=$*\"\n")

    def said(self, *, execs_reader: bool = False) -> list[str]:
        done = run_on(coordinator(), "hub", self.TAIL, ["a b", "c"], capture=True, execs_reader=execs_reader)
        self.assertEqual(done.rc, 0)
        return done.out.splitlines()

    @unittest.skipUnless(os.path.exists("/dev/stdin"), "no /dev/stdin to look at")
    def test_the_file_and_the_pipe_run_the_same_script(self) -> None:
        rest = [*map(str, range(40)), "the line the shell reads itself", "child reads one line", "args=a b c"]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(tempfile, "tempdir", d):
            self.assertEqual(self.said(), ["file", *rest])
            self.assertEqual(os.listdir(d), [])
        with mock.patch.object(tempfile, "TemporaryFile", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.said(), ["pipe", *rest])
        self.assertEqual(self.said(execs_reader=True), ["pipe", *rest])

    def test_a_file_that_cannot_be_written_whole_is_not_used(self) -> None:
        full = mock.Mock()
        full.write.side_effect = OSError(28, "No space left on device")
        with mock.patch.object(tempfile, "TemporaryFile", return_value=full):
            self.assertEqual(self.said()[-1], "args=a b c")
        full.close.assert_called_once_with()


HOLD_LOCK_GUARD = r"""
hold_lock_guard() {
  perl -MFcntl=:flock -e '
    open my $dir, "<", $ARGV[0] or exit 1;
    flock($dir, LOCK_EX) or exit 2;
    open my $ready, ">", $ARGV[1] or exit 3;
    close $ready;
    sleep 8;
  ' "$1" "$1.ready" >/dev/null 2>&1 &
  guard=$!
  for _ in $(seq 40); do [ -f "$1.ready" ] && return 0; sleep 0.1; done
  return 1
}
"""


class TakeLock(unittest.TestCase):
    def test_release_after_failed_mkdir_is_retried_with_zero_wait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            os.mkdir(lock)
            done = run_far(coordinator(), "far", r"""
mkdir() {
  command mkdir "$@" && return 0
  rmdir "$1" || exit 2
  return 1
}
take_lock "$LOCK" 0 fixture || exit $?
test -f "$LOCK/pid" && test -f "$LOCK/start"
""", {"LOCK": lock}, timeout=5)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")

    def test_uncreatable_lock_exhausts_three_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = os.path.join(tmp, "file")
            with open(parent, "w", encoding="utf-8"):
                pass
            done = run_far(coordinator(), "far", r"""
attempts=0
mkdir() {
  attempts=$((attempts + 1))
  command mkdir "$@"
}
take_lock "$LOCK" 0 fixture
rc=$?
printf 'attempts=%s\n' "$attempts"
exit "$rc"
""", {"LOCK": os.path.join(parent, "lock")}, timeout=5)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"^fixture: cannot create lock .* \(unwritable\?\)\n")
        self.assertTrue(done.stdout.endswith("\nattempts=4\n"), done.stdout)

    def test_rechecks_an_ownerless_lock_that_becomes_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            os.mkdir(lock)
            done = run_far(coordinator(), "far", r"""
mtime() {
  if [ ! -e "$LOCK.observed" ]; then
    # The directory changes after this read snapshots its old age.
    touch "$LOCK" "$LOCK.observed" || return 1
    printf '1\n'
  else
    now
  fi
}
take_lock "$LOCK" 0 fixture
rc=$?
test -f "$LOCK.observed" && test ! -e "$LOCK/pid" && test ! -e "$LOCK/start" || exit 8
exit "$rc"
""", {"LOCK": lock}, timeout=5)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("held for 0s", done.stdout)

    def test_guard_failure_preserves_a_stale_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            done = run_far(coordinator(), "far", r"""
mkdir "$LOCK" || exit 8
printf '%s\n' "$$" > "$LOCK/pid"
printf '%s\n' 'stale start' > "$LOCK/start"
perl() { return 1; }
take_lock "$LOCK" 0 fixture
rc=$?
test "$(cat "$LOCK/pid")" = "$$" && test "$(cat "$LOCK/start")" = 'stale start' || exit 8
exit "$rc"
""", {"LOCK": lock}, timeout=5)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("directory flock or metadata write failed", done.stdout)

    def test_busy_guard_charges_the_contenders_wait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            done = run_far(coordinator(), "far", HOLD_LOCK_GUARD + r"""
mkdir "$LOCK" || exit 8
printf '%s\n' "$$" > "$LOCK/pid"
printf '%s\n' 'stale start' > "$LOCK/start"
hold_lock_guard "$LOCK" || exit 8
take_lock "$LOCK" 0 reclaim; reclaim_rc=$?
# The uutils mkdir race can send a contender directly to registration.
mkdir() { return 0; }
take_lock "$LOCK" 0 register; register_rc=$?
alive=0; kill -0 "$guard" 2>/dev/null && alive=1
kill "$guard" 2>/dev/null
wait "$guard" 2>/dev/null
[ "$reclaim_rc" = 1 ] && [ "$register_rc" = 1 ] && [ "$alive" = 1 ] || exit 8
test "$(cat "$LOCK/pid")" = "$$" && test "$(cat "$LOCK/start")" = 'stale start'
""", {"LOCK": lock}, timeout=15)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^reclaim: .* held by pid [0-9]+ for 0s")
        self.assertRegex(done.stdout, r"(?m)^register: .* held by pid [0-9]+ for 0s")

    def test_busy_guard_does_not_leave_a_successful_mkdir_behind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            done = run_far(coordinator(), "far", HOLD_LOCK_GUARD + r"""
mkdir() {
  command mkdir "$@" || return 1
  hold_lock_guard "$1" || exit 8
  trap 'kill "$guard" 2>/dev/null; wait "$guard" 2>/dev/null' EXIT
}
take_lock "$LOCK" 0 first; first_rc=$?
test "$first_rc" = 1 && test ! -e "$LOCK" || exit 8
unset -f mkdir
# The next claimant can use a new inode even while the guard on the old inode is held.
kill -0 "$guard" && take_lock "$LOCK" 0 successor || exit 8
test -s "$LOCK/pid" && test -s "$LOCK/start" && release_lock "$LOCK"
""", {"LOCK": lock}, timeout=15)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"^first: .* held for 0s")

    def test_relative_paths_work_for_registration_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = run_far(coordinator(), "far", r"""
CDPATH= cd "$WORK" && mkdir "relative state" || exit 8
lock="relative state/lock"
take_lock "$lock" 0 fixture || exit $?
test -s "$lock/pid" && test -s "$lock/start" || exit 8
release_lock "$lock" && test ! -e "$lock"
""", {"WORK": tmp}, timeout=5)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")


class Pin(unittest.TestCase):
    def test_a_box_that_resolves_another_registry_refuses(self) -> None:
        pin = registry_pin("hub", "/srv/registry")
        self.assertEqual(pin_refusal(load_config(SCRIPT, {REGISTRY_PIN: pin, "FLEET_ANCHOR": "hub", "FLEET_ANCHOR_STATE": "/srv/registry"}, host="h")), "")
        moved = pin_refusal(load_config(SCRIPT, {REGISTRY_PIN: pin, "FLEET_ANCHOR": "nowhere", "FLEET_ANCHOR_STATE": "/srv/registry"}, host="h"))
        self.assertIn("as anchor nowhere, state /srv/registry, but the coordinator that started it reads anchor hub, state /srv/registry", moved)
        restated = pin_refusal(load_config(SCRIPT, {REGISTRY_PIN: pin, "FLEET_ANCHOR": "hub", "ISSUE_WAVE_STATE": "/other"}, host="h"))
        self.assertIn("state /other, but", restated)

    def test_no_pin_is_no_check(self) -> None:
        self.assertEqual(pin_refusal(load_config(SCRIPT, {"FLEET_ANCHOR": "anything"}, host="h")), "")

    def test_a_local_anchor_on_the_named_box_is_that_box(self) -> None:
        env = {REGISTRY_PIN: registry_pin("hub", "$HOME/.local/state/issue-wave"), "FLEET_ANCHOR": "local", "FLEET_LOCAL_BOX": "hub"}
        self.assertEqual(pin_refusal(load_config(SCRIPT, env, host="h")), "")

    def test_an_unreadable_pin_refuses(self) -> None:
        for pin in ("", "not json", '["hub"]', '["hub", 1]', '{"a": "b"}', '["a", "b", "c"]'):
            refusal = pin_refusal(load_config(SCRIPT, {REGISTRY_PIN: pin}, host="h"))
            self.assertIn("an unreadable pin", refusal, pin)


class BoxWord(unittest.TestCase):
    """ludics#1528: the transport's one box-word check (a fail-closed allowlist: local, this box's own
    name, a FLEET_BOXES word, the anchor, the lab host), and a name ssh refused before connecting told
    from a box that does not answer (sshlog.py). Every refusal has its control beside it."""

    # ssh [-E<log>] -o K=V... HOST CMD, as ssh answers each of these hosts, its own messages (``say``) in
    # its log when it was given one: `far` runs CMD here; `unnamed` is a name no resolver knows;
    # `tempdns` is a resolver that may yet answer; `mid` meets a refusal, then ends on another line;
    # `denied` refuses the login `debug`; `held` leaves a process holding its stderr; any other host never
    # answers. `nested` runs CMD, then its FAR SIDE prints ssh's own sentence on stderr and ends 255.
    # `debug` is what a user's LogLevel adds to the log, where the command sets none.
    FAKE_SSH = """#!/bin/sh
log=/dev/stderr
case $1 in -E*) log=${1#-E}; shift ;; esac
say() { printf '%s\\r\\n' "$1" >> "$log"; }
case " $* " in *" LogLevel=INFO "*) debug() { :; } ;; *) debug() { say "debug1: a line of the user's LogLevel"; } ;; esac
while [ "$1" = -o ]; do shift 2; done
host=$1; shift
no="ssh: Could not resolve hostname $host: nodename nor servname provided, or not known"
case $host in
  far) exec sh -c "$*" ;;
  unnamed) debug; say "$no"; debug; exit 255 ;;
  denied) say "Warning: a line before"; say "debug@$host: Permission denied (publickey)."; debug; exit 255 ;;
  held) sleep 60 > /dev/null & echo $! > "$0.held"; say "$no"; exit 255 ;;
  mid) say "$no"; say "Connection closed by UNKNOWN port 65535"; exit 255 ;;
  tempdns) say "ssh: Could not resolve hostname $host: Temporary failure in name resolution"; exit 255 ;;
  nested) sh -c "$*"; echo "$no" >&2; exit 255 ;;
  *) say "ssh: connect to host $host port 22: Operation timed out"; exit 255 ;;
esac
"""
    WHY = "Could not resolve hostname unnamed: nodename nor servname provided, or not known"

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-boxword-test."))
        self.addCleanup(shutil.rmtree, self.root, True)
        ssh = os.path.join(self.root, "ssh")
        with open(ssh, "w") as f:
            f.write(self.FAKE_SSH)
        os.chmod(ssh, 0o755)
        patcher = mock.patch.object(transport, "_ssh", return_value=ssh)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = coordinator(FLEET_BOXES="hub far asleep unnamed denied held mid tempdns nested",
                               FLEET_ANCHOR="anchor-alias", FLEET_LAB_HOST="lab-alias")

    def far(self, box: str, script: str = "echo ran\n") -> tuple[Done, str]:
        """run_on with fd 2 caught: the Done, and what reached our stderr."""
        caught = os.path.join(self.root, "stderr")
        saved = os.dup(2)
        try:
            with open(caught, "wb") as f:
                os.dup2(f.fileno(), 2)
            done = run_on(self.cfg, box, script, [], capture=True)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        with open(caught, encoding="utf-8", newline="") as f:
            return done, f.read()

    def test_a_word_off_the_allowlist_is_refused_by_name_and_nothing_starts(self) -> None:
        for word, hint in (("fra", False), ("far --codex", True), ("-oProxyCommand=x", False), ("", False)):
            with self.subTest(word=word), mock.patch.object(transport, "run") as ran, \
                    mock.patch.object(transport.subprocess, "Popen") as started:
                with self.assertRaises(BoxRefused) as refused:
                    run_on(self.cfg, word, "echo ran\n", [])
                self.assertEqual(refused.exception.rc, 2)
                self.assertIn(f"{shlex.quote(word)} is no box of this fleet (FLEET_BOXES: hub far", refused.exception.message)
                self.assertIn("anchor anchor-alias; lab host lab-alias", refused.exception.message)
                self.assertEqual("a box and its options go as separate words" in refused.exception.message, hint)
                with self.assertRaises(BoxRefused):
                    far_argv(self.cfg, word, [])
                with self.assertRaises(BoxRefused):
                    put_file(self.cfg, word, __file__, "$HOME/x")
                ran.assert_not_called()
                started.assert_not_called()

    def test_the_allowlist_reaches_local_its_own_name_the_roster_the_anchor_and_the_lab_host(self) -> None:
        self.assertEqual(far_argv(self.cfg, "local", ["a"])[1:], ["-s", "--", "a"])
        self.assertEqual(far_argv(self.cfg, "hub", ["a"])[1:], ["-s", "--", "a"])
        for box in ("far", "asleep", "anchor-alias", "lab-alias"):
            with self.subTest(box=box):
                self.assertEqual(far_argv(self.cfg, box, ["a b"])[-2:], [box, "bash -s -- 'a b'"])

    def test_an_option_shaped_word_is_refused_even_where_the_configuration_names_it(self) -> None:
        cfg = coordinator(FLEET_BOXES="hub far -oProxyCommand=x", FLEET_ANCHOR="-oAnchor=x", FLEET_LAB_HOST="-oLab=x")
        for word in ("-oProxyCommand=x", "-oAnchor=x", "-oLab=x"):
            with self.subTest(word=word), self.assertRaises(BoxRefused):
                far_argv(cfg, word, [])
        self.assertEqual(far_argv(cfg, "far", [])[-2], "far")

    def test_a_refresh_refuses_a_word_on_its_line_and_names_an_ssh_refusal_on_its_line(self) -> None:
        # A name ssh refused keeps the exit of a box that does not answer (4) and has its own word.
        # A word off the allowlist is the box-word refusal, on the box's line.
        from ludics.fleetworker import preflight

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(preflight.refresh_box(self.cfg, "unnamed"), 4)
            self.assertEqual(preflight.refresh_box(self.cfg, "asleep"), 4)
            self.assertEqual(preflight.refresh_box(self.cfg, "fra"), 1)
        self.assertEqual(out.getvalue().splitlines(), [
            f"REFRESH UNRESOLVED unnamed: the state of its skills checkout is unknown (ssh: {self.WHY}; {sshlog.ADVICE})",
            "REFRESH UNREACHABLE asleep: the state of its skills checkout is unknown",
            f"REFRESH REFUSED fra: {transport.box_refusal(self.cfg, 'fra')}",
        ])

    def test_a_refresh_of_an_unknown_name_still_asks_every_known_box(self) -> None:
        from ludics.fleetworker import preflight

        for words in (["fra", "asleep"], ["asleep", "fra"]):
            out = io.StringIO()
            with self.subTest(words=words), contextlib.redirect_stdout(out):
                self.assertEqual(preflight.cmd_refresh(self.cfg, words), 1, "not refreshed outranks no answer")
            line = {"asleep": "REFRESH UNREACHABLE asleep: the state of its skills checkout is unknown",
                    "fra": f"REFRESH REFUSED fra: {transport.box_refusal(self.cfg, 'fra')}"}
            self.assertEqual(out.getvalue().splitlines(), [line[word] for word in words])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(preflight.cmd_refresh(self.cfg, ["fra\nREFRESH OK far"]), 1)
        self.assertEqual(out.getvalue().count("\n"), 1, "one line per word, whatever the word holds")

    def test_a_name_ssh_refuses_carries_sshs_reason_beside_the_status_of_no_answer(self) -> None:
        source = os.path.join(self.root, "source")
        with open(source, "w") as f:
            f.write("x")
        done, err = self.far("unnamed")
        self.assertEqual((done, err), (Done(255, "", unresolved=self.WHY, lookup_failed=True), f"ssh: {self.WHY}\n"))
        self.assertEqual(put_file(self.cfg, "unnamed", source, "$HOME/x").unresolved, self.WHY)
        sent: list[bytes] = []
        self.assertEqual(put_file(self.cfg, "asleep", source, "$HOME/x", sent.append), self.far("asleep")[0])
        self.assertEqual(sent, [b"x"])

    def test_everything_else_that_ends_255_is_a_box_that_did_not_answer_with_sshs_last_message(self) -> None:
        for box, past, why in (("asleep", True, "ssh: connect to host asleep port 22: Operation timed out"),
                               ("tempdns", False, "ssh: Could not resolve hostname tempdns: Temporary failure in name resolution"),
                               ("denied", False, "debug@denied: Permission denied (publickey)."),
                               ("mid", False, "Connection closed by UNKNOWN port 65535")):
            with self.subTest(box=box):
                done, err = self.far(box)
                self.assertEqual((done, err), (Done(255, "", past_name=past, lookup_failed=box == "tempdns"), f"{why}\n"))
                self.assertEqual(sshlog.not_reached(done, "V", box, ": x"), f"V UNREACHABLE {box}: x")
                self.assertEqual(sshlog.no_answer(done, box, "; x"), f"{box} did not answer; x")
        # The far side's own stderr is no evidence, whatever it says: a relay could not tell it from ssh's.
        done, err = self.far("nested", "echo out; echo far-said >&2\n")
        self.assertEqual((done, err), (Done(255, "out\n"), f"far-said\nssh: {self.WHY}\n".replace("unnamed", "nested")))
        done, err = self.far("far", "echo out; echo far-said >&2; exit 3\n")
        self.assertEqual((done, err), (Done(3, "out\n"), "far-said\n"))

    def test_only_the_last_line_ssh_wrote_at_255_and_a_permanent_answer_is_a_refusal(self) -> None:
        said = "Could not resolve hostname a.b: "
        for why in sshlog.PERMANENT:
            for log in (f"ssh: {said}{why}\r\n", f"ssh: {said}{why}", f"warning\nssh: {said}{why}\n\n"):
                with self.subTest(log=log):
                    self.assertEqual(sshlog.said_of(255, log),
                                     {"unresolved": said + why, "past_name": False, "lookup_failed": True})
        known = f"ssh: {said}{sshlog.PERMANENT[0]}"
        for rc, log in (
            (1, known), (0, known), (-15, known), (255, ""), (255, f"{known}\ndebug: a line\n"),
            (255, f"{known}\nssh: another line\n"), (255, f"x {known}"),
        ):
            with self.subTest(rc=rc, log=log):
                self.assertEqual(sshlog.said_of(rc, log), {"unresolved": "", "past_name": False, "lookup_failed": False})
        for why in ("Temporary failure in name resolution", "Non-recoverable failure in name resolution",
                    f"{sshlog.PERMANENT[0]}."):
            with self.subTest(why=why):
                self.assertEqual(sshlog.said_of(255, f"ssh: {said}{why}\r\n"),
                                 {"unresolved": "", "past_name": False, "lookup_failed": True})

    def test_the_preflights_far_side_reads_a_refusal_as_said_of_does(self) -> None:
        said = "ssh: Could not resolve hostname a.b: "
        known = said + sshlog.PERMANENT[0]
        for rc, log in (
            *((255, f"{before}{said}{why}{end}") for why in sshlog.PERMANENT for before in ("", "warning\n") for end in ("", "\r\n", "\n\n")),
            (1, known), (0, known), (255, ""), (255, f"{known}\nConnection closed by UNKNOWN port 65535"), (255, f"x {known}"), (255, f"{known}."),
            (255, f"{said}Temporary failure in name resolution"), (255, "ssh: connect to host a.b port 22: Operation timed out"),
        ):
            with self.subTest(rc=rc, log=log):
                ran = subprocess.run(["bash", "-c", f'set -uo pipefail\n{farside.SSH_REFUSED}ssh_refused "$@"', "_", str(rc), log],
                                     capture_output=True, text=True, check=False)
                refused = sshlog.said_of(rc, log)["unresolved"]
                self.assertEqual((ran.returncode, ran.stdout, ran.stderr), (0 if refused else 1, refused, ""))

    def test_the_preflight_and_assign_read_the_same_credential_refusals(self) -> None:
        """ludics#2180: one list, ssh's last message alone, whole."""
        key, host_key = "me@a.b: Permission denied (publickey).", "Host key verification failed."
        down = "ssh: connect to host a.b port 22: Operation timed out"
        load = 'Load key "/k": Permission denied\n'
        for log, denied in (
            (key, True), (f"{load}{key}\r\n", True), ("Jane Doe@a.b: Permission denied ().\n\n", True),
            (host_key, True), (f"Host key for a.b has changed and you have requested strict checking.\r\n{host_key}\r\n", True),
            ("ssh: connect to host a.b port 22: Permission denied", False), (f"{load}{down}", False), (load, False),
            ("me@jump: Permission denied (publickey).\nConnection closed by UNKNOWN port 65535", False),
            (f"{host_key} x", False), (f"x {host_key}", False), (f"{key} x", False), ("", False),
        ):
            with self.subTest(log=log):
                ran = subprocess.run(["bash", "-c", f'set -uo pipefail\n{farside.SSH_REFUSED}ssh_denied "$@"', "_", log],
                                     capture_output=True, text=True, check=False)
                last = log.rstrip().rpartition("\n")[2]
                self.assertEqual((ran.returncode, ran.stdout, ran.stderr), (0, last, "") if denied else (1, "", ""))
                self.assertEqual(assign.ssh_word(255, log)[0], "unprobed" if denied else "asleep")

    def test_a_large_log_is_read_at_its_end(self) -> None:
        log = sshlog.SshLog(["ssh", "h"])
        with open(log.path, "w") as f:
            f.write("a line that LogVerbose forces.\n" * (2 * sshlog.TAIL // 31) + f"ssh: {self.WHY}\r\n")
        self.assertEqual(log.ended(255)["unresolved"], self.WHY)

    def test_a_done_from_an_older_transport_reads_as_no_answer(self) -> None:
        # A process that started before the field was there may load sshlog's callers after it.
        older = SimpleNamespace(rc=255, out="", unreachable=True)
        self.assertEqual(sshlog.not_reached(older, "V", "box", ": x"), "V UNREACHABLE box: x")
        self.assertEqual(sshlog.no_answer(older, "box"), "box did not answer")

    def test_the_log_is_removed_and_with_none_to_be_had_ssh_runs_unclassified(self) -> None:
        logs = os.path.join(self.root, "logs")
        os.mkdir(logs)
        with mock.patch.object(sshlog.tempfile, "tempdir", logs):
            for box in ("unnamed", "asleep", "far"):
                self.far(box)
            self.assertEqual(os.listdir(logs), [])
        with mock.patch.object(sshlog.tempfile, "tempdir", os.path.join(self.root, "none")):
            done, err = self.far("unnamed")
        self.assertEqual(done, Done(255, ""))
        self.assertIn(f"ssh: {self.WHY}\r\ndebug1: ", err, "with the user's own LogLevel")

    def test_only_a_line_from_after_the_lookup_shows_ssh_got_past_the_name(self) -> None:
        for line, past in (
            ("ssh: connect to host h port 22: No route to host", True),
            ("Connection closed by 10.0.0.1 port 22", True),
            ("Connection to h closed by remote host.", True),
            ("client_loop: send disconnect: Broken pipe", True),
            ("Timeout, server h not responding.", True),
            ("Connection closed by UNKNOWN port 65535", False),
            ("ssh: Could not resolve hostname h: Temporary failure in name resolution", False),
            ("kex_exchange_identification: Connection closed by remote host", False),
        ):
            with self.subTest(line=line):
                log = sshlog.SshLog(["ssh", "h"])
                with open(log.path, "w") as f:
                    f.write(f"{line}\r\n")
                self.assertEqual(log.ended(255)["past_name"], past)

    def test_no_state_of_our_stderr_changes_the_verdict_or_outlives_ssh(self) -> None:
        # The two relays that failed (PR #1586) did so here: a reader that pauses, a process left
        # holding ssh's stderr, a reader that is gone.
        read, write = os.pipe()
        os.set_blocking(write, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(write, b"." * 512)
        os.set_blocking(write, True)
        saved = os.dup(2)
        os.dup2(write, 2)
        try:
            got: list[Done] = []
            full = threading.Thread(target=lambda: got.append(run_on(self.cfg, "unnamed", "", [], capture=True)), daemon=True)
            began = time.monotonic()
            full.start()
            full.join(30)
            took = time.monotonic() - began
            self.assertEqual([done.unresolved for done in got], [self.WHY], "with a pipe nobody reads")
            self.assertTrue(sshlog.SAY_WAIT <= took < sshlog.SAY_WAIT + 9, took)
            with contextlib.suppress(OSError):
                os.read(read, 1 << 20)  # lets the held write through, so its thread ends here

            began = time.monotonic()
            done = run_on(self.cfg, "held", "", [], capture=True)
            took = time.monotonic() - began
            with open(os.path.join(self.root, "ssh.held")) as f:
                holder = int(f.read())
            os.kill(holder, 0)  # it still holds our stderr
            os.kill(holder, signal.SIGKILL)
            self.assertEqual(done.unresolved, self.WHY.replace("unnamed", "held"))
            self.assertLess(took, 30)

            os.close(read)
            self.assertEqual(run_on(self.cfg, "unnamed", "", [], capture=True).unresolved, self.WHY)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
            os.close(write)

    def test_a_command_ends_with_its_status_though_nobody_reads_its_stderr(self) -> None:
        # The whole process: a write still held must keep neither the next line nor the exit.
        code = ("import sys; from ludics.fleetworker import sshlog\n"
                "log = sshlog.SshLog(['ssh', 'h'])\n"
                "open(log.path, 'w').write('ssh: why\\r\\n')\n"
                "log.ended(255); print('VERDICT', flush=True); sys.exit(4)")
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        os.set_blocking(write, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(write, b"." * 512)
        os.set_blocking(write, True)
        try:
            done = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=write, timeout=20, check=False,
                                  env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "TMPDIR": self.root})
        finally:
            os.close(write)
        self.assertEqual((done.returncode, done.stdout), (4, b"VERDICT\n"))

    def said(self, log: str, rc: int = 255, *, quiet: bool = False) -> str:
        """What ``ended`` writes on descriptor 2 for an ssh that left this log."""
        with tempfile.TemporaryFile() as caught:
            saved = os.dup(2)
            try:
                os.dup2(caught.fileno(), 2)
                started = sshlog.SshLog(["ssh", "h"], quiet=quiet)
                with open(started.path, "w", encoding="utf-8") as f:
                    f.write(log)
                started.ended(rc)
            finally:
                os.dup2(saved, 2)
                os.close(saved)
            caught.seek(0)
            return caught.read().decode("utf-8", "replace")

    def test_the_reason_is_one_bounded_line_and_only_of_a_failed_ssh(self) -> None:
        log = f"Warning: a line before\r\nssh: {self.WHY}\r\n \r\n"
        self.assertEqual(self.said(log), f"ssh: {self.WHY}\n")
        self.assertEqual(self.said(log, 1), "", "the far side's status")
        self.assertEqual(self.said("\r\n"), "")
        self.assertEqual(self.said(log, quiet=True), "")
        long = self.said("ssh: " + "x" * 9999)
        self.assertEqual((len(long), long[-1], long.count("\n")), (sshlog.SAID_MAX, "\n", 1))
        with mock.patch.object(sys, "__stderr__", None):
            self.assertEqual(self.said(log), "", "started with no stderr: descriptor 2 is another file's")

    def test_a_stderr_nobody_reads_changes_no_outcome_the_line_is_beside(self) -> None:
        # The dispatch's refresh, and the tallies after a delivered unstick and a replacing launch.
        from ludics.fleetworker import tally

        record = json.dumps({"state": "launching", "request": {"execution_host": "unnamed"}})
        refused = Done(255, "", unresolved=self.WHY)
        for name, call in (
            ("dispatch", lambda: execution.execution_refresh(self.cfg, record)),
            ("unstick", lambda: tally.after_unstick(self.cfg, "far", "w", "", kill=False, interrupt=True)),
            ("replace", lambda: tally.after_replace(self.cfg, "unnamed", "w", "s")),
        ):
            with self.subTest(name), mock.patch.object(tally, "mutate", return_value=refused):
                read, write = os.pipe()
                os.close(read)
                saved = os.dup(2)
                os.dup2(write, 2)
                os.close(write)
                try:
                    with open(os.dup(2), "w", buffering=1) as gone, contextlib.redirect_stderr(gone):
                        call()
                finally:
                    os.dup2(saved, 2)
                    os.close(saved)

    def test_a_word_with_a_character_no_host_has_is_refused_before_ssh(self) -> None:
        cfg = coordinator(FLEET_BOXES="hub a;b user@c$d me@far x,y", FLEET_ANCHOR="far", FLEET_LAB_HOST="far")
        for word, bad in (("a;b", "';'"), ("user@c$d", "'$'"), ("x,y", "','")):
            with self.subTest(word=word), self.assertRaises(BoxRefused) as refused:
                far_argv(cfg, word, [])
            self.assertIn(f"holds {bad}, which ssh takes in no host name; nothing was run", refused.exception.message)
        self.assertEqual(far_argv(cfg, "me@far", [])[-2], "me@far")
        # A host that starts with a hyphen, behind a user: the word itself does not.
        cfg = coordinator(FLEET_BOXES="user@-bad user@good-", FLEET_ANCHOR="far", FLEET_LAB_HOST="far")
        with self.assertRaises(BoxRefused) as refused:
            far_argv(cfg, "user@-bad", [])
        self.assertIn("user@-bad names a host that starts with '-', which ssh takes for none; nothing was run", refused.exception.message)
        self.assertEqual(far_argv(cfg, "user@good-", [])[-2], "user@good-")

    def test_put_file_refuses_the_box_before_it_opens_the_source(self) -> None:
        missing = os.path.join(self.root, "no-such-source")
        with self.assertRaises(BoxRefused):
            put_file(self.cfg, "fra", missing, "$HOME/x")
        with mock.patch("builtins.open") as opened, self.assertRaises(BoxRefused):
            put_file(self.cfg, "fra", __file__, "$HOME/x")
        opened.assert_not_called()

    def test_board_takeover_says_each_sections_refusal_and_reads_the_next_host(self) -> None:
        from ludics.fleetworker import takeover

        # A word off the allowlist is that section's refusal, a name ssh refused its own line, a box
        # that does not answer the no-answer one; the next host is read.
        for host, said in (("unnamed", "- unnamed was not reached, its name does not resolve (ssh: "),
                           ("asleep", "- asleep did not answer"), ("fra", "- not read: fra is no box of this fleet")):
            with self.subTest(host=host):
                lines = takeover.worktree_lines(self.cfg, {"worktree": "/nowhere/wt", "agent_host": host})
                self.assertTrue(lines[0].startswith(said), lines)
                with mock.patch.object(takeover, "bg_run_path", return_value=BG_RUN):
                    lines = takeover.run_lines(self.cfg, {"runs": "/nowhere/runs", "agent_host": host})
                self.assertTrue(lines[0].startswith(said), lines)
                text, why = takeover.brief_text(self.cfg, {"brief": "/nowhere/brief.md", "brief_host": host}, {"brief_host": host})
                self.assertIsNone(text)
                self.assertIn({"unnamed": "does not resolve for the brief", "asleep": "did not answer for", "fra": "is no box of this fleet"}[host], why)
        lines = takeover.worktree_lines(self.cfg, {"worktree": "/nowhere/wt", "agent_host": "far"})
        self.assertFalse(lines[0].startswith("- not read"), lines)
        self.assertNotIn("did not answer", lines[0])



class ShippedPayload(unittest.TestCase):
    """ludics-lite#636: a shipped program's payload rides the far-side script to its fd 3, never one
    argv word, so a payload past Linux's 128 KiB single-argument cap reaches the anchor whole."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-shipped-test."))
        self.cfg = coordinator(FLEET_ANCHOR="local", FLEET_ANCHOR_STATE=self.root)
        # The far side's interpreter is this one, whatever the box's PATH offers.
        self.env = mock.patch.dict(os.environ, {"LUDICS_PY_CANDIDATES": sys.executable})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        shutil.rmtree(self.root)

    def registry(self, action: str, payload: object) -> Done:
        script = prelude(self.cfg, "local") + "shift 3\n" + execution.registry_command(execution.registry_source(), json.dumps(payload))
        args = ["EXECUTION", "x", "x", action, "owner", "token", PAYLOAD_ON_FD, "mac"]
        self.assertLess(max(len(a) for a in args), 64)
        return run_on(self.cfg, "local", script, args, capture=True)

    def test_a_200_kib_evidence_concludes_a_record_through_the_far_side(self) -> None:
        reserve = dict(request_id="big", wave="w", worker="big", transport="subagent", issue="o/r#1", purpose="unit",
                       agent_host="mac", execution_host="mac", repository="o/r", requested_revision="origin/main",
                       kind="correctness")
        self.assertEqual(self.registry("reserve", reserve).rc, 0)
        evidence = "x" * (200 * 1024)
        done = self.registry("conclude", dict(request_id="big", verdict="not-launched", log="/dev/null", evidence=evidence))
        self.assertEqual(done.rc, 0, done.out[-400:])
        record = json.loads(done.out)
        self.assertEqual((record["state"], record["history"][-1]["data"]["evidence"]), ("concluded", evidence))

    def test_hostile_payload_text_round_trips_and_nothing_in_it_runs(self) -> None:
        # Every line the far side's here-documents end at, a line break, the shell's metacharacters
        # and text past ASCII, inside one board value of over 128 KiB.
        hostile = "\nFLEET_BOARD_PY_PAYLOAD\nFLEET_BOARD_PY\n'q' \"dq\" $(touch pwned) `touch pwned` \\ ü\n" * 2000
        self.assertGreater(len(hostile), 128 * 1024)
        raw = json.dumps({"wave": "w", "create": True, "fields": [["k", hostile]]})
        script = prelude(self.cfg, "local") + "shift 3\n" + board.store_command(raw)
        done = run_on(self.cfg, "local", script, ["BOARD", "x", "x", "note", "coord", PAYLOAD_ON_FD], capture=True)
        self.assertEqual(done.rc, 0, done.out)
        with open(os.path.join(self.root, "boards", "w.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["notes"]["k"], hostile)
        self.assertFalse(os.path.exists("pwned") or os.path.exists(os.path.join(self.root, "pwned")))

    def test_the_payload_word_with_no_fd_3_is_a_refusal(self) -> None:
        calls = (([registry.__file__, self.root, "list", "o", "t", PAYLOAD_ON_FD, "mac"], "EXECUTION"),
                 ([boardstore.__file__, self.root, "show", "o", PAYLOAD_ON_FD], "BOARD"))
        for argv, label in calls:
            # subprocess closes every descriptor past stderr, so fd 3 is not open in the child.
            done = subprocess.run([sys.executable, *argv], capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertIn(f"{label} REFUSED: payload `-` names file descriptor 3, which cannot be read", done.stderr)

    def test_the_callers_put_only_the_payload_word_on_argv(self) -> None:
        with mock.patch.object(board, "run_on", return_value=Done(0, "")) as sent, \
                mock.patch.object(board, "check_identity"), mock.patch.object(board, "my_token", return_value="t"), \
                mock.patch.object(board, "coordinator_id", return_value="c"):
            board.cmd_board(self.cfg, ["log", "w", "y" * 200_000])
        _, _, script, argv = sent.call_args.args
        self.assertEqual(argv[-1], PAYLOAD_ON_FD)
        self.assertIn("y" * 200_000, script)
        with mock.patch.object(execution, "run_on", return_value=Done(0, "[]")) as sent:
            execution.listing(self.cfg)
        self.assertEqual(sent.call_args.args[3][6], PAYLOAD_ON_FD)

    def test_coordinator_identity_recognizes_antigravity_conversation_id(self) -> None:
        from ludics.fleetworker import identity

        cfg = load_config(SCRIPT, {"ANTIGRAVITY_CONVERSATION_ID": "conv-abc-123"}, host="mac")
        self.assertEqual(identity.coordinator_id(cfg), "agy-conv-abc-123")
        cfg_override = load_config(SCRIPT, {"FLEET_COORDINATOR": "custom", "ANTIGRAVITY_CONVERSATION_ID": "conv-abc-123"}, host="mac")
        self.assertEqual(identity.coordinator_id(cfg_override), "custom")
        cfg_codex = load_config(SCRIPT, {"CODEX_THREAD_ID": "th-1", "ANTIGRAVITY_CONVERSATION_ID": "conv-abc-123"}, host="mac")
        self.assertEqual(identity.coordinator_id(cfg_codex), "codex-th-1")
        # A running coordinator's token file is named after this: another prefix would lose it its lease.
        cfg_claude = load_config(SCRIPT, {"CLAUDE_CODE_SESSION_ID": "abc", "CODEX_THREAD_ID": "th-1"}, host="mac")
        self.assertEqual(identity.coordinator_id(cfg_claude), "session-abc")

    def test_an_identity_is_read_from_the_listed_variables_and_no_other(self) -> None:
        """#2338: IDENTITY is also what run-python-tests.py --foreign-env unsets, so one read past it
        would be left to the tests."""
        from ludics import cli
        from ludics.fleetworker import identity

        with mock.patch.object(identity, "IDENTITY", (*identity.IDENTITY, ("ADDED_LATER", "new-"))):
            self.assertEqual(identity.coordinator_id(load_config(SCRIPT, {"ADDED_LATER": "x"}, host="mac")), "new-x")
            with self.assertRaises(cli.Exit) as refused:
                identity.check_identity(load_config(SCRIPT, {}, host="mac"))
        self.assertIn(
            "harness supplied none of CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID, ANTIGRAVITY_CONVERSATION_ID or "
            "ADDED_LATER -- set FLEET_COORDINATOR=<name>", str(refused.exception))


if __name__ == "__main__":
    unittest.main()

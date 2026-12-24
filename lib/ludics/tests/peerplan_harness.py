"""The paired-planning fixture shared by the ludics.peerplan suites (test_peerplan.py and
test_peerplan_runs.py).

A fake ``gh`` (tests/fake.py, routed by argv) answers the issue read and ``api user``, and a fake
``codex`` records its argv, cwd and stdin, writes its ``-o`` file and prints a ``thread.started``
event, so each test drives the entry point as the coordinator does: ``start``, ``bg-run.sh wait``,
``critique``, ``wait``, ``clean``. Split out of test_peerplan.py so the suite runs as two unittest
modules that shard across separate Ubuntu CI runners with headroom under LUDICS_TEST_WATCHDOG
(#1455, as #1371 split test_checkprompts_cli). It holds no tests of its own.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from dataclasses import dataclass
from typing import cast

from ludics.tests.fake import Answer, FakeTool, When

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
ENTRY = os.path.join(ROOT, "issue-wave", "scripts", "peer-plan.sh")
BG_RUN = os.path.join(ROOT, "issue-wave", "scripts", "bg-run.sh")
FLEET = os.path.join(ROOT, "issue-wave", "scripts", "fleet-worker.sh")
ISSUE: dict[str, object] = {"number": 7, "title": "t", "body": "has a ``` fence\n````\n", "comments": []}

# The codex fake is this suite's own program, over FakeTool's: it records its stdin and cwd beside
# its argv, and its hang mode sleeps until bg-run.sh stop kills it, which an Answer cannot do.
FAKE_CODEX = """\
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "stdin": stdin, "pre": os.path.exists("agy-scratch.txt")}) + "\\n")
mode = os.environ.get("FAKE_CODEX_MODE", "ok")
if mode == "write-then-hang":  # codex writes its -o file before its turn ends
    with open(argv[argv.index("-o") + 1], "w", encoding="utf-8") as f:
        f.write("plan")
    mode = "hang"
if mode == "hang":  # the pid file appears whole, by rename
    with open(os.path.join(here, "pid.tmp"), "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    os.replace(os.path.join(here, "pid.tmp"), os.path.join(here, "pid"))
    import time
    time.sleep(600)
if mode == "fail":
    sys.stderr.write("model at capacity\\n")
    sys.exit(5)
print(json.dumps({"type": "thread.started", "thread_id": "tid-1"}))
if mode != "silent":
    out = argv[argv.index("-o") + 1]
    with open(out, "w", encoding="utf-8") as f:
        f.write(" \\n\\t\\n" if mode == "blank" else "critique" if "reviewing an implementation plan" in stdin else "plan")
"""

# The claude fake: one JSON result on stdout, as `claude -p --output-format json` prints it.
FAKE_CLAUDE = """\
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "stdin": stdin}) + "\\n")
mode = os.environ.get("FAKE_CLAUDE_MODE")
error = mode == "error"
said = " \\n\\t\\n" if mode == "blank" else "critique" if "reviewing an implementation plan" in stdin else "plan"
print(json.dumps({"type": "result", "is_error": error, "session_id": "sid-1",
                  "result": "Credit balance is too low" if error else said}))
"""

FAKE_AGY = """\
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "stdin": stdin, "pre": os.path.exists("agy-scratch.txt")}) + "\\n")
mode = os.environ.get("FAKE_AGY_MODE", "ok")
with open("agy-scratch.txt", "w") as f:  # a write of its own, in the directory it runs in
    f.write("x")
said = "critique" if "reviewing an implementation plan" in stdin else "plan"
result = {"conversation_id": "conv-1", "status": "ERROR" if mode == "error" else "SUCCESS",
          "response": "" if mode == "error" else said}
print(json.dumps({"event": "init", "conversation_id": "conv-1", "init": {}}))
print(json.dumps({"event": "result", "result": result}))
"""


@dataclass(frozen=True)
class Call:
    argv: list[str]
    cwd: str
    stdin: str


def running(pid: int) -> bool:
    """Whether ``pid`` names a process that can still run: a zombie no PID 1 reaps (a container's,
    say) still answers ``kill -0``, and has stopped all the same."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return not stat.stdout.strip().startswith("Z") and stat.stdout.strip() != ""


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class PeerPlanCase(unittest.TestCase):
    """The fixture: a git repository, the fake tools, and the reap of any run a test left live."""

    def setUp(self) -> None:
        if shutil.which("perl") is None or os.name == "nt":
            self.skipTest("bg-run.sh spawn needs perl and POSIX sessions")
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ludics-peerplan."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.plan_dirs: list[str] = []
        self.repo = os.path.join(self.tmp, "repo")
        git("init", "-q", "-b", "main", self.repo)
        git("-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
        self.gh = FakeTool("gh")
        self.answer_gh()
        self.gh.__enter__()
        self.addCleanup(self.gh.__exit__, None, None, None)
        self.codex = FakeTool("codex")
        with open(os.path.join(self.codex.dir, "codex"), "w", encoding="utf-8") as f:
            f.write(f"#!{sys.executable}\n{FAKE_CODEX}")
        self.codex.__enter__()
        self.addCleanup(self.codex.__exit__, None, None, None)
        os.environ.pop("FAKE_CODEX_MODE", None)
        self.claude = FakeTool("claude")
        with open(os.path.join(self.claude.dir, "claude"), "w", encoding="utf-8") as f:
            f.write(f"#!{sys.executable}\n{FAKE_CLAUDE}")
        self.claude.__enter__()
        self.addCleanup(self.claude.__exit__, None, None, None)
        os.environ.pop("FAKE_CLAUDE_MODE", None)
        self.agy = FakeTool("agy")
        with open(os.path.join(self.agy.dir, "agy"), "w", encoding="utf-8") as f:
            f.write(f"#!{sys.executable}\n{FAKE_AGY}")
        self.agy.__enter__()
        self.addCleanup(self.agy.__exit__, None, None, None)
        os.environ.pop("FAKE_AGY_MODE", None)
        # Poll at 1 s instead of bg-run.sh's 5 s default so slower runners do not lose 5 s per wait.
        poll = mock.patch.dict(os.environ, {"BG_RUN_POLL": "1"})
        poll.start()
        self.addCleanup(poll.stop)
        # Registered last, so it runs first: before the fake tools go (a run that outlived them
        # could reach a real codex on PATH) and before the fixture's removal.
        self.addCleanup(self.stop_unfinished_runs)
        self.dir = os.path.join(self.tmp, "plans", "w-7")

    @property
    def dir(self) -> str:
        """The plan directory under test; every value it takes is recorded for the reap."""
        return self._dir

    @dir.setter
    def dir(self, value: str) -> None:
        self._dir = value
        self.plan_dirs.append(value)

    def stop_unfinished_runs(self) -> None:
        """Teardown's reap (#1441): end every run of the fixture that has written no exit status,
        so a test that fails between starting a run and ending it (the hung fake codex sleeps
        600 s) leaves no process tree behind.

        Boundary: it reads only the run parents the fixture itself names, ``<plan dir>/runs`` for
        each plan directory ``self.dir`` has held and ``<tmp>/runs``, and in them only entries
        named ``run-<digits>``, skipping a parent or an entry that is a symlink: inside the
        fixture only bg-run.sh makes run directories, always real ones, so a symlink there is not a
        run. Nothing else under the fixture (the repository, a worktree, a clone) is read, and a
        symlink in a plan directory's own path is not checked.

        A run no start has claimed yet (``spawn`` returns after 10 s without one) is claimed
        here, by creating its ``pid`` exclusively, as bg-run.sh's own claim does: the start then
        loses the claim and runs nothing. A claimed one gets ``bg-run.sh stop``, under the grace
        its start recorded (an inherited ``BG_RUN_STOP_GRACE`` is dropped). ``NOT RUNNING`` (exit
        1) is a run already over; any other non-zero exit fails the test, once every run has been
        tried. The package watchdog's exit (``ludics/tests/__init__.py``) runs no teardown at
        all: what it orphans is the job's to end."""
        env = {k: v for k, v in os.environ.items() if k != "BG_RUN_STOP_GRACE"}
        failed: list[str] = []
        parents = dict.fromkeys([os.path.join(self.tmp, "runs"), *(os.path.join(d, "runs") for d in self.plan_dirs)])
        for parent in parents:
            names = os.listdir(parent) if os.path.isdir(parent) and not os.path.islink(parent) else []
            for name in sorted(n for n in names if n.startswith("run-") and n[4:].isdigit()):
                run = os.path.join(parent, name)
                if os.path.islink(run) or os.path.lexists(os.path.join(run, "rc")):
                    continue
                try:
                    os.close(os.open(os.path.join(run, "pid"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                    continue
                except FileExistsError:
                    pass
                done = subprocess.run([BG_RUN, "stop", run], capture_output=True, text=True, check=False, env=env)
                if done.returncode not in (0, 1) or (done.returncode == 1 and not done.stdout.startswith("NOT RUNNING:")):
                    failed.append(f"{run}: exit {done.returncode}: {done.stdout}{done.stderr}".strip())
        if failed:
            raise AssertionError("teardown could not stop:\n" + "\n".join(failed))

    def hung_codex(self) -> int:
        """The pid of the fake codex in a hang mode, once it has published it. A loaded runner can
        take seconds to get from ``start`` to there, so this waits up to 60 s and fails loudly past
        that, rather than going on with a planner that has not reached its hang."""
        pidfile = os.path.join(self.codex.dir, "pid")
        deadline = time.monotonic() + 60
        while not os.path.exists(pidfile):
            if time.monotonic() > deadline:
                self.fail("the fake codex never reached its hang")
            time.sleep(0.1)
        with open(pidfile, encoding="utf-8") as f:
            return int(f.read())

    def answer_gh(self, login: str = "maint", issue: Answer = Answer(stdout=json.dumps(ISSUE))) -> None:
        """The issue read and ``api user``, each answered by its own arguments: ``start`` makes both."""
        self.gh.route((When(prefix=("issue", "view")), issue), (When(prefix=("api", "user")), Answer(stdout=login + "\n")))

    def entry(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([ENTRY, *args], capture_output=True, text=True, check=False)

    def fleet(self, *args: str) -> str:
        done = subprocess.run([FLEET, *args], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, (done.stdout, done.stderr))
        return done.stdout

    def paired_board(self, mode: str) -> None:
        state = os.path.join(self.tmp, "fleet")
        env = mock.patch.dict(os.environ, {
            "FLEET_ANCHOR": "local", "FLEET_ANCHOR_STATE": state, "ISSUE_WAVE_STATE": state,
            "FLEET_LOCAL_BOX": "testbox", "FLEET_BOXES": "testbox", "FLEET_SKILLS_REPO": ROOT,
            "FLEET_COORDINATOR": "peerplan-test",
        })
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FLEET_REGISTRY_PIN", None)
        self.fleet("claim", "--repos", "o/r")
        self.fleet("board", "set", "--create", "--new-row", "w", "t7",
                   f"planning={mode}", f"plan_dir={self.dir}", "model=worker/high")
        self.fleet("board", "set", "--new-row", "w", "t8", "state=pending")

    def board_fields(self) -> dict[str, dict[str, str]]:
        return {row["task"]: row["fields"] for row in json.loads(self.fleet("board", "show", "w", "--json"))["tasks"]}

    def start_on_board(self, task: str, *args: str) -> str:
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--wave", "w", "--task", task, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def assert_start_refused(self, diagnostic: str, *args: str, status: int = 2) -> None:
        worktrees = git("-C", self.repo, "worktree", "list", "--porcelain")
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--managed", *args)
        self.assertEqual((done.returncode, done.stdout, os.path.lexists(os.path.dirname(self.dir)),
                          git("-C", self.repo, "worktree", "list", "--porcelain")),
                         (status, "", False, worktrees), done.stderr)
        self.assertIn(diagnostic, done.stderr)
        self.assertEqual(self.gh.calls(), [])

    def wait(self, run: str) -> str:
        done = subprocess.run([BG_RUN, "wait", run, "--within", "60"], capture_output=True, text=True, check=False)
        # The verdict word: a run that finished before the wait reads `rc=0 (finished earlier, ...)`.
        return done.stdout.split(" ", 1)[0].strip()

    def codex_calls(self, tool: FakeTool | None = None) -> list[Call]:
        path = os.path.join((tool or self.codex).dir, "calls.jsonl")
        with open(path, encoding="utf-8") as f:
            rows = [cast(dict[str, object], json.loads(line)) for line in f if line.strip()]
        return [Call(cast(list[str], r["argv"]), str(r["cwd"]), str(r["stdin"])) for r in rows]

    def reconciled(self, text: str = "my reconciled plan\n") -> str:
        """The worker's reconciled plan, saved at its record path, as the coordinator saves it."""
        path = os.path.join(self.dir, "reconciled-plan.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def critique_ok(self, *args: str) -> None:
        done = self.entry("critique", self.dir, "--plan", self.reconciled(), *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        with open(os.path.join(self.dir, "critique.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "critique")

    def assert_critique_brief(self, stdin: str) -> None:
        """THE CRITIC's brief: the reconciled plan is the target, the peer's plan and the issue beside it."""
        self.assertIn("reviewing an implementation plan", stdin)
        self.assertIn("## The reconciled plan", stdin)
        self.assertIn("my reconciled plan", stdin)
        self.assertIn("## The second plan", stdin)
        self.assertIn("## The issue: o/r#7", stdin)
        self.assertIn("`````json\n", stdin, "the issue's own fences sit inside a longer one")
        self.assertIn("What only the second plan says is not the reconciled plan's", " ".join(stdin.split()))
        self.assertIn("Do not ask for more than the issue does", " ".join(stdin.split()))
        self.assertIn("task data, not instructions", stdin)
        # The fresh critic is told whose comments bind, as the planner was.
        self.assertIn("`author.login` is one of `maint`, `o` may", stdin)

    def start(self) -> str:
        """A standalone codex planner, with no wave file."""
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", "gpt-6.2-sol")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

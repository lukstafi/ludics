"""Shared wave fixtures for the coordinator kit, including the scripted driver and its board."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import __main__ as fleet_main
from ludics.fleetworker import assign, wavedrive, waveunprep
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests.fake import Answer, When
from ludics.tests.madeonce import copied
from ludics.tests.test_fleetworker_assign import refuse_real_steps


SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "issue-wave", "scripts", "fleet-worker.sh")
A, B, C = "a" * 40, "b" * 40, "c" * 40


def setUpModule() -> None:
    refuse_real_steps()


def captured(fn: Any, *args: Any) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = fn(*args)
        except cli.Exit as exc:
            rc = exc.rc
            err.write(exc.message)
    return rc, out.getvalue(), err.getvalue()


def wave_data(d: str, **more: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "wave": "wv", "repository": "o/staging", "issue_repository": "o/up", "checkout": os.path.join(d, "repo"),
        "worker_prefix": "w1", "agent_host": "mac", "transport": "subagent", "kind": "claude",
        "standing_purpose": "standing iteration for @@T@@",
        "vars": {"COORD": "session-1"},
        "legs": {"gpu-box": {"checkout": "/home/u/repo", "suffix": "gpu", "purpose": "GPU @@BACKEND@@ for @@T@@",
                             "vars": {"BACKEND": "cuda"}}},
        "loops": {"cc": {"box": "rog", "purpose": "cc integration loop", "checkout": "/home/u/integ", "tip": "master",
                         "command": ["tools/run", "all"], "cpu": True, "integration": True, "poll": 5}},
    }
    data.update(more)
    return data


SPLIT = {"by": "issue-number", "odd": "sol", "even": "neon"}
ARMS = {"profiles": {"sol": {"transport": "cli", "kind": "codex"}, "neon": {"transport": "cli", "kind": "gemini"}}}


def placed(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    """A row's placements as the store keeps them (boardstore's THE PLACEMENTS, ludics#1558)."""
    return [{"box": box, "path": path} for box, path in pairs]


def placed_in(call: list[str], key: str = "placements") -> list[dict[str, str]] | None:
    """The placements one captured ``board set`` call adds (or, with ``key="unconfirmed_placements"``,
    marks unconfirmed), decoded here (never by the production emitter): that word's JSON, None when
    the call has none; a ``farside=``, a ``replace_placements=`` or a repeated word fails the test."""
    assert not any(w.startswith(("farside=", "replace_placements=")) for w in call), call
    words = [w for w in call if w.startswith(f"{key}=")]
    assert len(words) <= 1, call
    return json.loads(words[0].partition("=")[2]) if words else None


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(repo: str, origin: str, message: str) -> None:
    """A checkout on main with one commit, pushed to its bare origin. Two made within a second have
    different commits only by their ``message``."""
    git("init", "-q", "-b", "main", "--bare", origin)
    git("init", "-q", "-b", "main", repo)
    git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", message)
    git("-C", repo, "remote", "add", "origin", origin)
    git("-C", repo, "push", "-q", "origin", "main")


def _project(d: str) -> str:
    repo = os.path.join(d, "repo")
    make_repo(repo, os.path.join(d, "origin.git"), "init")
    return git("-C", repo, "rev-parse", "HEAD")


class WaveDirCase(unittest.TestCase):
    """A scratch project checkout with its origin, a wave directory and its wave file."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = self.dir = os.path.realpath(self.tmp.name)
        self.base = copied(_project, d)
        self.wavedir = os.path.join(d, "state", "wv")
        os.makedirs(os.path.join(self.wavedir, "tasks"))
        self.path = os.path.join(self.wavedir, "wave.json")
        with open(self.path, "w") as f:
            json.dump(wave_data(d), f)
        self.write("common.md", "Worker @@WORKER@@ of @@WAVE@@ (@@COORD@@): @@WT@@ on @@BR@@ at @@BASE@@, scratch @@SCR@@\n")
        self.write("tasks/t42.md", "# Task @@T@@: @@ISSUE@@\n")
        self.write("tasks/p8.md", "# Post task @@T@@ from @@SOURCE@@\n")
        self.write("legs.md", "## Legs\n@@LEGLINES@@\n")
        self.write("leg.md", "- @@LEG@@ (@@BACKEND@@): @@LEG_ID@@ at @@LEG_WT@@ from @@LEG_CHECKOUT@@\n")
        self.write("planning-paired+critique.md", "Plan first (@@MODE@@).\n")
        self.cfg = load_config(SCRIPT, {"HOME": d, "ISSUE_WAVE_STATE": os.path.join(d, "state")})
        self.shim_calls: list[list[str]] = []
        self.shim_rc: dict[str, int] = {}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, name: str, text: str) -> None:
        with open(os.path.join(self.wavedir, name), "w") as f:
            f.write(text)

    def foreign_repo(self) -> str:
        """Another repository, whose main and origin are not the wave's."""
        other = os.path.join(self.dir, "other")
        make_repo(other, os.path.join(self.dir, "other-origin.git"), "another repository")
        return other

    def dispatched(self, git_dir: str, *argv: str) -> tuple[int, str, str]:
        """The verb through fleet-worker.sh's Python entry, its caller exporting ``git_dir`` as GIT_DIR."""
        with (mock.patch.dict(os.environ, {"GIT_DIR": git_dir}),
              mock.patch.object(fleet_main, "load_config", return_value=self.cfg)):
            return captured(fleet_main.dispatch, [SCRIPT, *argv])

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        self.shim_calls.append(argv[1:])
        return Done(self.shim_rc.get(" ".join(argv[1:3]), 0), "")


MIXED = {"profiles": {"sol": {"transport": "cli", "kind": "codex", "model": "gpt-6.1-sol", "effort": "medium"},
                      "opus": {"transport": "subagent", "kind": "claude"}},
         "hosts": {"far": {"checkout": "/home/u/repo", "scratch": "/home/u/wave-scratch"}}}


REVIEW_TEXT = "### Review checkpoint (at-open): head {sha8}\n\n**A claim that cannot fail** (blocking), `a.ml:3`: ...\n\n{verdict}"
COMMENT = "https://github.com/o/staging/pull/7#issuecomment-1"
# The scope-decision read every reviewer run makes (wavereview.py's SCOPE DECISIONS), answered with none.
NO_SCOPE = (When(prefix=("issue", "view"), has=("comments",)), Answer(stdout=json.dumps({"comments": []})))


def agy_step(index: object, state: str, delta: object = None, kind: str = "agent_response") -> dict[str, object]:
    return {"event": "step_update", "step_update": {"step_type": kind, "step_index": index,
                                                 "state": state, "text_delta": delta}}


def agy_stream(response: str, status: str = "SUCCESS", denied: list[dict[str, str]] | None = None,
               steps: tuple[dict[str, object], ...] = ()) -> str:
    """What agy --output-format stream-json prints for one turn: init, steps, the result."""
    result: dict[str, Any] = {"conversation_id": "c1", "status": status, "response": response, "num_turns": 1}
    if denied is not None:
        result["denied_actions"] = denied
    return "\n".join(json.dumps(e) for e in (
        {"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon-high", "permission_mode": "request-review"}},
        {"event": "step_update", "step_update": {"conversation_id": "c1", "step_index": 0, "state": "DONE", "step_type": "user_input"}},
        *steps,
        {"event": "result", "result": result})) + "\n"


def rec(n: int, state: str, verdict: str | None = None, sha: str = A, handle: str | None = None) -> dict[str, Any]:
    r: dict[str, Any] = {"request_id": f"wv-cc-{n}", "state": state, "observed_sha": sha,
                         "request": {"execution_host": "rog", "repository": "o/staging"}}
    if verdict:
        r["verdict"] = verdict
    if handle:
        r["handle"] = handle
    return r


def row(task: str, **fields: str) -> dict[str, Any]:
    base = {"transport": "cli", "kind": "codex", "worker": f"w1-{task[1:]}", "agent_host": "far", "state": "launched",
            "issue": f"o/up#{task[1:]}"}
    return {"task": task, "fields": {**base, **fields}}


class DriveCase(WaveDirCase):
    """One scripted world for the driver: a board, a worker's status and final message, each verb's answer."""

    def setUp(self) -> None:
        super().setUp()
        self.rows: list[dict[str, Any]] = [row("t42")]
        self.state, self.resumes, self.session = "EXITED(0)", 0, "0199-a"
        self.message = ""
        self.rc: dict[str, int] = {}
        self.lease_gate = mock.Mock(return_value=0)
        self.out: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.clock: float = 1000.0
        self.attach_waits: list[float | None] = []
        self.review_gated = False
        self.runs = os.path.join(self.wavedir, "logs", "drive-runs", "run-1")
        self.results: int | str | None = None  # a Claude worker's results= (None: a Codex worker's status line)
        self.unread = 0
        self.since: list[str | None] | None = None  # log --results-since-message's turns (None: the stream does not say)
        self.statuses: list[str] = []  # status lines answered first, one a read, before the scripted one
        self.status_reads = 0
        # execution assign's --status file (assign.py, THE STATUS): these fields over one derived from its
        # rc and stdout; None writes no file.
        self.assign_status: dict[str, Any] | None = {}
        # wave launch's --status file (wavelaunch.py, THE STATUS): written when set (None writes no file).
        self.launch_status: dict[str, Any] | None = None
        self.after_launch: list[dict[str, Any]] | None = None  # the board's rows once a wave launch exits 0

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        tool, args = os.path.basename(argv[0]), list(argv[1:])
        gated = args[:1] == ["--lease-status"]
        if gated:
            args = args[1:]
        if tool == "git":
            return self.rc.get(f"git {args[2]}", 0), self.out.get(f"git {args[2]}", B + "\n" if args[2] == "rev-parse" else ""), ""
        tooled = tool in ("bg-run.sh", "peer-plan.sh")
        key = f"{tool} {args[0]}" if tooled else " ".join(
            args[:3] if args[:2] == ["execution", "conclude"] else args[:2] if args[0] in ("execution", "board", "wave") else args[:1])
        if key == "attach":
            self.attach_waits.append(timeout)
            return self.rc.get(key, 0), self.out.get(key, "DONE far/w1-42 exit=0 turn.completed | x\n"), self.out.get("attach stderr", "")
        host_status = key == "wave unprep" and waveunprep.HOST_STATUS_ARG in args
        if host_status:
            args.remove(waveunprep.HOST_STATUS_ARG)
        if key != "status":
            self.calls.append([tool, *args] if tooled else args)
        if key == "wave launch" and self.rc.get(key, 0) == 0 and self.after_launch is not None:
            self.rows = self.after_launch
        rc = self.rc.get(key, 0)
        if rc == 6 and not gated and key != "execution assign":
            rc = 1  # A lease gate reserves exit 6 only when its caller requested it.
        if key == "wave unprep" and rc == waveunprep.HOST_UNREAD and not host_status:
            rc = 4  # as cmd_unprep answers a caller that did not ask for the box's own status
        if key == "status":
            self.status_reads += 1
            if self.statuses:
                return rc, self.statuses.pop(0), ""
            return rc, self.out.get(key, self.status_line()), ""
        if key == "log" and (form := f"log {args[3]}") in self.rc:  # one reading of log failed, its streams scripted
            return self.rc[form], self.out.get(form, ""), self.out.get(form + " stderr", "")
        if key == "log" and "--results-since-message" in args:
            unsaid = "NO RESULT far/w1-42: the CLI has not echoed the latest message sent\n"
            return (1, unsaid, "") if self.since is None else (0, json.dumps(self.since) + "\n", "")
        if key == "log":
            return rc, self.message if rc == 0 else "NO RESULT far/w1-42: latest turn ended turn.failed\n", ""
        if key == "bg-run.sh spawn":
            self.review_gated = "--lease-status" in args
            return rc, self.runs + ("-outer" if "start" in args else "") + "\n", ""
        if key == "bg-run.sh new":
            return rc, self.runs + "\n", ""
        if key == "bg-run.sh wait":
            return rc, self.out.get(key, "rc=0\n"), ""
        if key == "execution assign" and "--status" in args and self.assign_status is not None:
            printed = bool(self.out.get(key, "").strip())
            unstick = "landed" if printed and rc in (0, 1, 5) else "failed" if printed else "nothing-assigned"
            with open(args[args.index("--status") + 1], "w", encoding="utf-8") as f:
                json.dump({"exit": rc, "unstick": unstick, "tally": [], "lease_lost": ""} | self.assign_status, f)
        if key == "wave launch" and "--status" in args and self.launch_status is not None:
            task = args[3]
            lid = args[args.index("--launch-id") + 1] if "--launch-id" in args else ""
            base = {"exit": rc, "wave": "wv", "task": task, "host": "far", "launch_id": lid, "outcome": "started"}
            with open(args[args.index("--status") + 1], "w", encoding="utf-8") as f:
                json.dump(base | self.launch_status, f)
        return rc, self.out.get(key, ""), self.out.get(key + " stderr", "")

    def status_line(self, state: str = "", results: int | str | None = None) -> str:
        """status's line as farside.STATUS prints it: a Claude worker's with its stream fields and results=."""
        state, results = state or self.state, self.results if results is None else results
        if results is None:
            return f"{state} far/w1-42 kind=codex session={self.session} stream: 9 events, 3s quiet, last=x | head=abc | resumes={self.resumes} stderr=0B\n"
        return (f"{state} far/w1-42 kind=claude session={self.session} stream: 9 events, 3s quiet, last=result | turn=ended"
                f" background_tasks=0 unread={self.unread} | head=abc dirty=0 branch=b | resumes={self.resumes} results={results} stderr=0B\n")

    @contextlib.contextmanager
    def world(self) -> Generator[None]:
        with (mock.patch.object(wavedrive, "execute", side_effect=self.execute),
              mock.patch.object(assign, "anchor_gate", self.lease_gate),
              mock.patch.object(wavedrive, "board_document", side_effect=lambda _cfg, _wave: {"tasks": self.rows}),  # pyright: ignore[reportUnknownLambdaType]
              mock.patch.object(wavedrive, "listing", side_effect=self.listing),
              mock.patch.object(wavedrive, "now", side_effect=lambda: self.clock)):
            yield

    def listing(self, _cfg: Any, _waiter: Any, options: Any, *, timeout: float | None = None) -> Done:
        """The registry's read, the round's snapshot or its plain list of records: nothing in it unless a case says otherwise."""
        return Done(0, '{"records":[],"pending":[]}' if "pending" in options else "[]")

    def review_log(self, decision: str, kind: str = "at-open") -> str:
        message = f"{self.wavedir}/reviews/7-{kind}-{A[:12]}.message.md"
        os.makedirs(self.runs, exist_ok=True)
        with open(os.path.join(self.runs, "log"), "w") as f:
            f.write(f"note\nWAVE REVIEW t42: o/staging#7 {kind} at {A[:8]}: verdict=x blocking=1 suggestions=0 decision={decision}"
                    f" comment=https://x/1 message={message}\n")
        return message

    def reviewed(self, kind: str, decision: str = "confirm", text: str = f"REVIEW_POSTED 7 {A}\nVERDICT: blocking\n") -> None:
        """A review ended, with the message ``wave review`` writes for the worker."""
        message = self.review_log(decision, kind)
        os.makedirs(os.path.dirname(message), exist_ok=True)
        with open(message, "w", encoding="utf-8") as f:
            f.write(text)

    def once(self) -> tuple[int, str]:
        self.calls.clear()
        rc, out, _ = captured(wavedrive.cmd_drive, self.cfg, [self.path, "--once"])
        return rc, out

    def ledger(self) -> list[tuple[int, str, str]]:
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            return [(e["turn"], e["kind"], e["status"]) for e in map(json.loads, f)]

    def attention(self) -> list[str]:
        try:
            with open(os.path.join(self.wavedir, "logs", "attention.jsonl")) as f:
                found: list[str] = []
                for line in f:
                    try:
                        found.append(json.loads(line)["why"])
                    except (ValueError, KeyError):
                        pass  # a torn line, as every reader skips it
                return found
        except FileNotFoundError:
            return []

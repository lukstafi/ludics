"""ludics.fleetworker.waveabjudge (``wave ab judge``, ludics#1546)."""

import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.fleetworker import wave, waveabjudge, waveabpairs, wavereview
from ludics.fleetworker.config import load_config

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(CHECKOUT, "issue-wave", "scripts", "fleet-worker.sh")

# A judge CLI that records each run and answers it. It records its argv, cwd, stdin and environment.
# It matches the template's two input lines for the DIR it expects as literal strings in its prompt
# (agy's is a stream-json message), then opens the four paths and records their contents, so a wrong
# DIR, a wrong file name or a swapped file shows; a line it cannot find fails the run. The expected
# DIR is <pairs>/<PAIR> (expect.json, the test's) for codex and claude, and the copy beside agy's
# clone, <cwd>/../<PAIR>, for agy. With "plant", it writes a file before it answers: another writer
# while the judge runs. It answers from <name>.answer.json (rc, stdout, stderr, and
# with "o" the text written to codex's -o file), or with "by_pair" from the entry of the pair its
# prompt names.
FAKE = """\
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
name = os.path.basename(sys.argv[0])
argv = sys.argv[1:]
data = sys.stdin.buffer.read().decode("utf-8", "surrogateescape")
prompt = json.loads(data)["message"]["content"] if name == "agy" else data
cwd = os.getcwd()
pid = re.search(r'"pair":"(P[0-9]+)"', prompt).group(1)
with open(os.path.join(here, "expect.json"), encoding="utf-8") as f:
    pairs = json.load(f)["pairs"]
d = os.path.join(os.path.dirname(cwd), pid) if name == "agy" else os.path.join(pairs, pid)
inputs, dirs = {}, [d]
for a_name, b_name in (("A-task.md", "A.diff"), ("B-task.md", "B.diff")):
    line = f"- {d}/{a_name} and {d}/{b_name} : "
    if line not in prompt:
        sys.exit(f"fake {name}: the prompt has no input line {line!r}")
    for f_name in (a_name, b_name):
        with open(os.path.join(d, f_name), encoding="utf-8") as fh:
            inputs[f_name] = fh.read()
seen = {"argv": argv, "cwd": cwd, "stdin": data, "git_dir": os.environ.get("GIT_DIR"),
        "marked": os.path.exists(os.path.join(cwd, ".git", "ludics-clone")), "inputs": inputs, "dirs": dirs}
with open(os.path.join(here, name + ".calls.jsonl"), "a", encoding="utf-8") as log:
    log.write(json.dumps(seen) + "\\n")
with open(os.path.join(here, name + ".answer.json"), encoding="utf-8") as f:
    a = json.load(f)
if "by_pair" in a:
    a = a["by_pair"][pid]
if a.get("plant"):
    with open(a["plant"]["path"], "x", encoding="utf-8") as out:
        out.write(a["plant"]["text"])
if a.get("o") is not None and "-o" in argv:
    with open(argv[argv.index("-o") + 1], "w", encoding="utf-8") as out:
        out.write(a["o"])
sys.stdout.write(a.get("stdout", ""))
sys.stderr.write(a.get("stderr", ""))
sys.exit(a.get("rc", 0))
"""


def verdict(pair: str = "P01", prefer: str = "A") -> dict[str, Any]:
    side = {"correctness": 4, "design": 4, "tests": 3, "clarity": 4, "debt": 4, "scope": 5,
            "strengths": ["x.py:1"], "weaknesses": [], "debt_items": []}
    return {"pair": pair, "A": side, "B": side, "prefer": prefer, "margin": "slight", "why": "Because."}


def agy_stream(text: str) -> str:
    return "\n".join(json.dumps(e) for e in (
        {"event": "init", "conversation_id": "c1"},
        {"event": "step_update", "step_update": {"step_type": "agent_response", "step_index": 1,
                                                 "text_delta": text, "state": "DONE"}},
        {"event": "result", "result": {"status": "SUCCESS", "response": text, "conversation_id": "c1"}})) + "\n"


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True).stdout.strip()


class JudgeBase(unittest.TestCase):
    def setUp(self) -> None:
        # " and " and " : " in the pairs' and the verb's temporary directories' paths, a space in every
        # path: the rendered paths must reach a judge whole (PATH, which a ":" splits, stays clear of it).
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics waveabjudge and test."))
        self.scratch = os.path.join(self.root, "judge scratch and : more")
        os.makedirs(self.scratch)
        self.pairs = os.path.join(self.root, "pairs and : more")
        self.out = os.path.join(self.root, "judges")
        self.co = os.path.join(self.root, "co")
        self.bin = os.path.join(self.root, "bin")
        for d in (self.pairs, self.co, self.bin):
            os.makedirs(d)
        git(self.co, "init", "-q")
        with open(os.path.join(self.co, "x.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        git(self.co, "add", "x.py")
        git(self.co, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
        git(self.co, "remote", "add", "origin", "https://example.invalid/o/p.git")
        self.write_pairs({"P01": "o/p", "P02": "o/p"})
        with open(os.path.join(self.bin, "expect.json"), "w", encoding="utf-8") as f:
            json.dump({"pairs": self.pairs}, f)
        for tool in ("codex", "claude", "agy"):
            path = os.path.join(self.bin, tool)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"#!{sys.executable}\n{FAKE}")
            os.chmod(path, 0o755)
        self.env = {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": self.root,
                    "FLEET_ANCHOR": "local", "FLEET_ANCHOR_STATE": self.root, "FLEET_SKILLS_REPO": CHECKOUT,
                    "FLEET_BOXES": "local"}

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def write_pairs(self, repos: dict[str, str], *, files: tuple[str, ...] = waveabjudge.PAIR_FILES) -> None:
        for pid in repos:
            os.makedirs(os.path.join(self.pairs, pid), exist_ok=True)
            for name in files:
                with open(os.path.join(self.pairs, pid, name), "w", encoding="utf-8") as f:
                    f.write(f"{pid} {name}\n")
        manifest = {"version": 1, "pairs": [{"pair": pid, "repository": repo, "group": "D2", "dir": pid}
                                            for pid, repo in repos.items()]}
        with open(os.path.join(self.pairs, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f)

    def answer(self, tool: str, **a: Any) -> None:
        with open(os.path.join(self.bin, f"{tool}.answer.json"), "w", encoding="utf-8") as f:
            json.dump(a, f)

    def calls(self, tool: str) -> list[dict[str, Any]]:
        path = os.path.join(self.bin, f"{tool}.calls.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def run_judge(self, family: str, *extra: str, out: str = "",
                  asked: tuple[str, ...] = ("--model", "m-1")) -> tuple[int, str, str]:
        args = ["ab", "judge", family, "--pairs", self.pairs, "--out", out or self.out, "--checkout", self.co,
                *asked, *extra]
        cfg = load_config(SCRIPT, self.env, host="testbox")
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with (mock.patch.dict(os.environ, self.env, clear=False), mock.patch.object(tempfile, "tempdir", self.scratch),
              contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf)):
            try:
                rc = wave.cmd_wave(cfg, args)
            except cli.Exit as exc:
                err_buf.write(exc.message + "\n")
                rc = exc.rc
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def fixture(self, pid: str) -> dict[str, str]:
        return {name: f"{pid} {name}\n" for name in waveabjudge.PAIR_FILES}

    def pair_out(self, family: str, pid: str, name: str) -> str:
        return os.path.join(self.out, family, pid, name)

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()


class TestJudges(JudgeBase):
    def test_codex_judge_argv_cwd_stdin_and_verdict(self) -> None:
        self.answer("codex", o=json.dumps(verdict("P01")), stdout="")
        rc, out, err = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        [call] = self.calls("codex")
        answer = call["argv"][call["argv"].index("-o") + 1]
        self.assertEqual(call["argv"], ["exec", "--json", "-m", "m-1", "-c", "model_reasoning_effort=high", "-s", "read-only",
                                        "-C", self.co, "--ephemeral", "-o", answer, "-"])
        self.assertEqual(wavereview.codex_argv("m-1", "high", self.co, answer), call["argv"], "wave review shares the argv")
        self.assertEqual(call["cwd"], self.co)
        self.assertEqual((call["inputs"], call["dirs"]), (self.fixture("P01"), [os.path.join(self.pairs, "P01")]))
        self.assertFalse(answer.startswith(self.out + os.sep), "codex's -o never lies under --out")
        self.assertFalse(os.path.exists(answer), "the -o file's directory is removed after the turn")
        prompt = self.read(self.pair_out("codex", "P01", "prompt.md"))
        self.assertEqual(call["stdin"], prompt)
        self.assertIn(f"{os.path.join(self.pairs, 'P01')}/A.diff", prompt)
        self.assertIn('{"pair":"P01"', prompt)
        self.assertEqual(json.loads(self.read(self.pair_out("codex", "P01", "verdict.json"))), verdict("P01"))
        self.assertIn("WAVE AB JUDGE codex P01: judged", out)

    def test_codex_falls_back_to_its_last_agent_message(self) -> None:
        events = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(verdict("P02", "tie"))}})
        self.answer("codex", stdout=events + "\n")  # what codex exec --json prints, with no -o file written
        rc, out, err = self.run_judge("codex", "--pair", "P02", "--effort", "medium")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("model_reasoning_effort=medium", self.calls("codex")[0]["argv"])
        self.assertEqual(json.loads(self.read(self.pair_out("codex", "P02", "verdict.json")))["prefer"], "tie")

    def test_claude_judge_is_read_only_and_reads_the_pair_dir(self) -> None:
        self.answer("claude", stdout=json.dumps({"is_error": False, "result": "```json\n" + json.dumps(verdict()) + "\n```"}))
        rc, out, err = self.run_judge("claude", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        [call] = self.calls("claude")
        self.assertEqual(call["argv"], ["-p", "--model", "m-1", "--output-format", "json", "--no-session-persistence",
                                        "--strict-mcp-config", "--settings", '{"disableAllHooks":true}',
                                        "--tools", "Read,Grep,Glob", "--add-dir", os.path.join(self.pairs, "P01")])
        self.assertEqual(call["cwd"], self.co)
        self.assertEqual((call["inputs"], call["dirs"]), (self.fixture("P01"), [os.path.join(self.pairs, "P01")]))
        self.assertEqual(call["stdin"], self.read(self.pair_out("claude", "P01", "prompt.md")))
        self.assertTrue(os.path.isfile(self.pair_out("claude", "P01", "verdict.json")))

    def test_the_record_names_the_model_asked_for_and_the_one_that_ran(self) -> None:
        self.answer("claude", stdout=json.dumps({"is_error": False, "result": json.dumps(verdict()),
                                                 "modelUsage": {"claude-opus-5-6": {}}}))
        self.answer("codex", o=json.dumps(verdict()))
        self.answer("agy", stdout=agy_stream(json.dumps(verdict())))
        for family, effort, ran in (("claude", "", "claude-opus-5-6"), ("codex", "high", ""), ("gemini", "", "")):
            with self.subTest(family=family):
                rc, out, err = self.run_judge(family, "--pair", "P01")
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(json.loads(self.read(self.pair_out(family, "P01", "judge.json"))),
                                 {"family": family, "model": "m-1", "effort": effort, "model_ran": ran})
                self.assertIn(f"verdict.json) by m-1, ran {ran or 'unknown'}", out)

    def test_a_template_naming_another_file_fails_every_judge(self) -> None:
        templates = os.path.join(self.root, "templates")
        os.makedirs(os.path.join(templates, "ab"))
        with open(os.path.join(waveabjudge.TEMPLATES, "ab", "judge.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("@@DIR@@/B.diff :", text)
        with open(os.path.join(templates, "ab", "judge.md"), "w", encoding="utf-8") as f:
            f.write(text.replace("@@DIR@@/B.diff :", "@@DIR@@/B.diff.bak :"))
        self.answer("codex", o=json.dumps(verdict("P01")))
        self.answer("claude", stdout=json.dumps({"is_error": False, "result": json.dumps(verdict())}))
        self.answer("agy", stdout=agy_stream(json.dumps(verdict())))
        for family in ("codex", "claude", "gemini"):
            with self.subTest(family=family), mock.patch.object(waveabjudge, "TEMPLATES", templates):
                rc, out, _ = self.run_judge(family, "--pair", "P01")
                self.assertEqual(rc, 3, out)
                self.assertIn("the prompt has no input line", self.read(self.pair_out(family, "P01", "run.err")))
                self.assertIn("B.diff.bak", self.read(self.pair_out(family, "P01", "prompt.md")))
                shutil.rmtree(os.path.join(self.out, family))

    def test_claude_error_result_is_no_verdict(self) -> None:
        self.answer("claude", stdout=json.dumps({"is_error": True, "result": json.dumps(verdict())}))
        rc, out, _ = self.run_judge("claude", "--pair", "P01")
        self.assertEqual(rc, 3)
        self.assertIn("P01: NO VERDICT: claude gave no answer", out)
        self.assertFalse(os.path.exists(self.pair_out("claude", "P01", "verdict.json")))

    def test_gemini_judge_runs_in_a_removed_clone_with_a_copy_of_the_pair(self) -> None:
        self.answer("agy", stdout=agy_stream(json.dumps(verdict("P01", "B"))))
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(self.root, "elsewhere")}):
            rc, out, err = self.run_judge("gemini", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        [call] = self.calls("agy")
        self.assertNotEqual(call["cwd"], self.co)
        self.assertTrue(call["marked"], "agy runs in a marked clone")
        self.assertIsNone(call["git_dir"], "the turn's environment drops GIT_DIR")
        self.assertEqual(call["inputs"], self.fixture("P01"), "the prompt's DIR holds a faithful copy of the pair")
        [staged] = call["dirs"]
        self.assertEqual(os.path.dirname(staged), os.path.dirname(call["cwd"]), "the copy sits beside the clone")
        self.assertFalse(os.path.exists(call["cwd"]), "the clone is removed after the turn")
        self.assertEqual(json.loads(call["stdin"])["event"], "user")
        prompt = json.loads(call["stdin"])["message"]["content"]
        self.assertIn(f"checked out at {call['cwd']}", prompt)
        self.assertNotIn(self.pairs, prompt)
        self.assertEqual(call["argv"], ["--model", "m-1", "--input-format", "stream-json", "--output-format", "stream-json",
                                        "--dangerously-skip-permissions"])
        self.assertEqual(json.loads(self.read(self.pair_out("gemini", "P01", "verdict.json")))["prefer"], "B")


class TestStaleOutput(JudgeBase):
    def plant_earlier_run(self, family: str, pid: str, *, digest: str | None = None, saved: str | None = None,
                          judge: str | None = '{"family": "codex", "model": "m-1", "effort": "high"}') -> None:
        where = os.path.join(self.out, family, pid)
        os.makedirs(where)
        pair = waveabjudge.Pair(pid, "o/p", os.path.join(self.pairs, pid))
        for name, text in (("verdict.json", json.dumps(verdict(pid, "A")) if saved is None else saved), ("answer.txt", json.dumps(verdict(pid, "A"))),
                           ("run.out", "earlier\n"), ("inputs.sha256", waveabjudge.inputs_digest(pair) if digest is None else digest)):
            with open(os.path.join(where, name), "w", encoding="utf-8") as f:
                f.write(text)
        if judge is not None:
            with open(os.path.join(where, "judge.json"), "w", encoding="utf-8") as f:
                f.write(judge)

    def assert_left_whole(self, where: str, before: dict[str, str], out: str, why: str) -> None:
        self.assertIn(why, out)
        self.assertIn("it is left whole: judge this pair into a fresh --out", out)
        self.assertEqual({n: self.read(os.path.join(where, n)) for n in os.listdir(where)}, before, "nothing is removed or rewritten")

    def contents(self, where: str) -> dict[str, str]:
        return {n: self.read(os.path.join(where, n)) for n in os.listdir(where)}

    def test_an_earlier_run_is_never_read_as_this_one(self) -> None:
        # A failed earlier run (no verdict) and a verdict of another export's P01: neither is judged
        # over, read, or removed; the judge never starts.
        self.plant_earlier_run("codex", "P01", saved="", digest="")
        os.remove(self.pair_out("codex", "P01", "verdict.json"))
        self.plant_earlier_run("codex", "P02", digest="0" * 64)
        before = {pid: self.contents(os.path.join(self.out, "codex", pid)) for pid in ("P01", "P02")}
        self.answer("codex", o=json.dumps(verdict("P01")))
        rc, out, _ = self.run_judge("codex")
        self.assertEqual(rc, 3, out)
        self.assertEqual(self.calls("codex"), [])
        self.assert_left_whole(os.path.join(self.out, "codex", "P01"), before["P01"], out, "holds no verdict of this run's making")
        self.assert_left_whole(os.path.join(self.out, "codex", "P02"), before["P02"], out, "holds a verdict of other inputs")
        shutil.rmtree(os.path.join(self.out, "codex", "P01"))
        rc, out, _ = self.run_judge("codex", "--pair", "P01")
        self.assertEqual((rc, "P01: judged" in out), (0, True), out)

    def test_a_saved_verdict_that_does_not_read_is_left_whole(self) -> None:
        self.plant_earlier_run("codex", "P01")
        with open(self.pair_out("codex", "P01", "verdict.json"), "w", encoding="utf-8") as f:
            f.write("")
        before = self.contents(os.path.join(self.out, "codex", "P01"))
        rc, out, _ = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 3, out)
        self.assert_left_whole(os.path.join(self.out, "codex", "P01"), before, out, "does not read as P01's")

    def test_a_judged_pair_is_kept_and_an_empty_directory_is_judged(self) -> None:
        self.plant_earlier_run("codex", "P01")
        os.makedirs(os.path.join(self.out, "codex", "P02"))
        self.answer("codex", o=json.dumps(verdict("P02")))
        rc, out, err = self.run_judge("codex")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("P01: already judged", out)
        self.assertIn("verdict.json) by m-1, ran unknown; a fresh --out", out)
        self.assertEqual(len(self.calls("codex")), 1, "only P02 is judged")
        self.assertIn("1 judged, 1 already judged, 0 without a verdict", out)

    def test_another_judges_verdict_is_left_whole_and_not_counted(self) -> None:
        self.answer("codex", o=json.dumps(verdict("P01")))
        rc, out, err = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        where = os.path.join(self.out, "codex", "P01")
        before = self.contents(where)
        for asked in (("--model", "m-2"), ("--model", "m-1", "--effort", "xhigh")):
            with self.subTest(asked=asked):
                rc, out, _ = self.run_judge("codex", "--pair", "P01", asked=asked)
                self.assertEqual(rc, 3, out)
                self.assert_left_whole(where, before, out, "NO VERDICT: " + where + " holds another judge's verdict"
                                       ' ({"family": "codex", "model": "m-1", "effort": "high"}, not {"family": "codex", "model": "m-')
                self.assertIn("0 judged, 0 already judged, 1 without a verdict (P01)", out)
        self.assertEqual(len(self.calls("codex")), 1, "no second judge runs")
        rc, out, _ = self.run_judge("codex", "--pair", "P01")
        self.assertEqual((rc, "P01: already judged" in out), (0, True), "the same judge's rerun still skips it")

    def test_no_new_pair_is_judged_beside_another_judges_verdict(self) -> None:
        self.answer("codex", by_pair={pid: {"o": json.dumps(verdict(pid))} for pid in ("P01", "P02")})
        self.assertEqual(self.run_judge("codex", "--pair", "P01")[0], 0)
        rc, out, _ = self.run_judge("codex", "--pair", "P02", asked=("--model", "m-2"))
        self.assertEqual(rc, 3, out)
        self.assertIn(f"P02: NO VERDICT: {os.path.join(self.out, 'codex', 'P01')} holds another judge's verdict", out)
        self.assertFalse(os.path.exists(os.path.join(self.out, "codex", "P02")), "nothing is made")
        self.assertEqual(self.run_judge("codex", "--pair", "P02")[0], 0, "the same judge goes on")

    def test_an_earlier_judge_under_another_case_or_in_an_unsearchable_directory_is_not_missed(self) -> None:
        self.answer("codex", by_pair={pid: {"o": json.dumps(verdict(pid))} for pid in ("P01", "P02")})
        family = os.path.join(self.out, "codex")
        where = os.path.join(family, "P01")
        with self.subTest("a lower-case directory"):
            os.makedirs(os.path.join(family, "p01"))
            self.assertEqual(self.run_judge("codex", "--pair", "P01")[0], 0)
            rc, out, _ = self.run_judge("codex", "--pair", "P02", asked=("--model", "m-2"))
            # On a case-sensitive volume P01 is a directory of its own, beside the empty p01.
            self.assertEqual(rc, 3, out)
            self.assertIn(f"P02: NO VERDICT: {where} holds another judge's verdict", out)
        with self.subTest("an unsearchable directory"):
            if os.geteuid() == 0:
                self.skipTest("root searches every directory")
            os.chmod(where, 0)
            try:
                rc, out, _ = self.run_judge("codex", "--pair", "P02", asked=("--model", "m-2"))
            finally:
                os.chmod(where, 0o755)
            self.assertEqual(rc, 3, out)
            self.assertIn(f"P02: NO VERDICT: {where} could not be read (PermissionError", out)
        self.assertFalse(os.path.exists(os.path.join(family, "P02")), "nothing is made")

    def test_a_verdict_whose_judge_is_unknown_is_left_whole(self) -> None:
        for judge in (None, "", "[]", "{"):
            with self.subTest(judge=judge):
                shutil.rmtree(self.out, ignore_errors=True)
                self.plant_earlier_run("codex", "P01", judge=judge)
                where = os.path.join(self.out, "codex", "P01")
                before = self.contents(where)
                rc, out, _ = self.run_judge("codex", "--pair", "P01")
                self.assertEqual(rc, 3, out)
                self.assert_left_whole(where, before, out, "holds a verdict whose judge is unknown (no judge.json that reads)")
        self.assertEqual(self.calls("codex"), [])

    def test_a_key_put_in_a_pair_directory_survives_the_first_run(self) -> None:
        # wave ab-pairs takes any --key path outside its --out, a judge's pair directory included,
        # under a name this verb also writes or one it might take for its own leftovers.
        for name in ("answer.txt", ".wave-key.json", "verdict.json"):
            with self.subTest(name=name):
                shutil.rmtree(self.out, ignore_errors=True)
                where = os.path.join(self.out, "codex", "P01")
                os.makedirs(where)
                with open(os.path.join(where, name), "wb") as f:
                    f.write(b'{"seed": 1, "pairs": []}\n')
                self.answer("codex", o=json.dumps(verdict("P02")))
                calls = len(self.calls("codex"))
                rc, out, _ = self.run_judge("codex")
                self.assertEqual(rc, 3, out)
                self.assertIn("P01: NO VERDICT", out)
                self.assertIn("P02: judged", out, "the key stops its own pair alone")
                self.assertEqual(len(self.calls("codex")), calls + 1)
                self.assertEqual(os.listdir(where), [name])
                with open(os.path.join(where, name), "rb") as f:
                    self.assertEqual(f.read(), b'{"seed": 1, "pairs": []}\n')

    def test_a_key_another_writer_puts_there_while_the_judge_runs_is_never_replaced(self) -> None:
        where = os.path.join(self.out, "codex", "P01")
        key = os.path.join(where, "answer.txt")
        self.answer("codex", by_pair={"P01": {"o": json.dumps(verdict("P01")), "plant": {"path": key, "text": '{"seed": 7}\n'}},
                                      "P02": {"o": json.dumps(verdict("P02"))}})
        rc, out, _ = self.run_judge("codex")
        self.assertEqual(rc, 3, out)
        self.assertIn(f"P01: NO VERDICT: OSError: {key} appeared while the judge ran, and is left whole", out)
        self.assertIn("judge this pair into a fresh --out", out)
        self.assertIn("P02: judged", out)
        self.assertEqual(self.read(key), '{"seed": 7}\n')
        self.assertFalse(os.path.exists(os.path.join(where, "verdict.json")))
        self.assertEqual(sorted(os.listdir(where)), ["answer.txt", "inputs.sha256", "prompt.md", "run.err", "run.out"],
                         "no temporary file is left")

    def test_an_unreadable_pair_directory_is_one_pair_and_left_whole(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads every directory")
        where = os.path.join(self.out, "codex", "P01")
        os.makedirs(where)
        with open(os.path.join(where, "key.json"), "w", encoding="utf-8") as f:
            f.write("{}\n")
        os.chmod(where, 0o311)  # searchable and writable, not listable
        try:
            self.answer("codex", o=json.dumps(verdict("P02")))
            rc, out, err = self.run_judge("codex")
        finally:
            os.chmod(where, 0o755)
        self.assertEqual(rc, 3, out + err)
        self.assertIn(f"P01: NO VERDICT: {where} could not be read (PermissionError", out)
        self.assertIn("P02: judged", out)
        self.assertEqual(os.listdir(where), ["key.json"])

    def test_a_pair_path_that_is_no_directory_is_left_whole(self) -> None:
        os.makedirs(os.path.join(self.out, "codex"))
        os.symlink(os.path.join(self.pairs, "P01"), os.path.join(self.out, "codex", "P01"))
        rc, out, _ = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 3, out)
        self.assertIn("is no directory", out)
        self.assertEqual(self.calls("codex"), [])

    def test_an_answer_that_is_no_strict_json_is_one_pair_without_a_verdict(self) -> None:
        deep = json.dumps(verdict("P01"))[:-1] + ', "x": ' + "[" * 200000 + "]" * 200000 + "}"
        for bad, why in ('{"pair":"P01","prefer":"A","score":1e400}', "does not write back as strict JSON"), (deep, "RecursionError"):
            with self.subTest(why=why):
                shutil.rmtree(self.out, ignore_errors=True)
                self.answer("codex", by_pair={"P01": {"o": bad}, "P02": {"o": json.dumps(verdict("P02"))}})
                rc, out, err = self.run_judge("codex")
                self.assertEqual(rc, 3, out + err)
                self.assertIn("P01: NO VERDICT", out)
                self.assertIn(why, out)
                self.assertIn("P02: judged", out)
                self.assertEqual(self.read(self.pair_out("codex", "P01", "answer.txt")), bad)
                self.assertFalse(os.path.exists(self.pair_out("codex", "P01", "verdict.json")))
                rc, out, _ = self.run_judge("codex")
                self.assertIn("P02: already judged", out)

    def test_a_lone_surrogate_in_a_verdict_is_written_escaped(self) -> None:
        self.answer("codex", o=json.dumps(verdict("P01")).replace('"Because."', '"\\ud800"'))
        rc, out, err = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        self.assertIn('"why": "\\ud800"', self.read(self.pair_out("codex", "P01", "verdict.json")))

    def test_an_unreadable_answer_is_kept_and_is_no_verdict(self) -> None:
        self.answer("codex", o="I prefer A.\n" + json.dumps(verdict("P01")))
        rc, out, _ = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 3)
        self.assertIn("not one JSON object", out)
        self.assertTrue(self.read(self.pair_out("codex", "P01", "answer.txt")).startswith("I prefer A."))
        self.assertFalse(os.path.exists(self.pair_out("codex", "P01", "verdict.json")))


class TestReadVerdict(unittest.TestCase):
    def test_shapes(self) -> None:
        good = json.dumps(verdict("P03"))
        self.assertIsNotNone(waveabjudge.read_verdict(good, "P03")[0])
        self.assertIsNotNone(waveabjudge.read_verdict(f"\n```json\n{good}\n```\n", "P03")[0])
        self.assertIsNotNone(waveabjudge.read_verdict(f"```\n{good}\n```", "P03")[0])
        for text, pair, why in ((good, "P04", "names pair 'P03', not P04"),
                                (json.dumps(verdict("P03", "both")), "P03", "prefer is 'both'"),
                                (good.replace('"margin": "slight"', '"margin": NaN'), "P03", "NaN is not JSON"),
                                (f"Here it is: {good}", "P03", "not one JSON object"),
                                (f"{good}\n{good}", "P03", "not one JSON object"),
                                ("[1]", "P03", "not an object")):
            with self.subTest(why=why):
                found, said = waveabjudge.read_verdict(text, pair)
                self.assertIsNone(found)
                self.assertIn(why, said)


class TestRefusals(JudgeBase):
    def test_usage(self) -> None:
        for args, want in ((("bogus",), "name the judge's family first"),
                           (("codex", "--pairs", "p", "--out", "o", "--checkout", "c"), "--model is required"),
                           (("codex", "--pairs", "p", "--out", "o", "--checkout", "c", "--model", "m", "--pair", "1"),
                            "a pair is its ID"),
                           (("codex", "--pairs", "p", "--out", "o", "--checkout", "c", "--model", "m", "--timeout", "0"),
                            "--timeout is a positive"),
                           (("codex", "--pairs", "p", "--pairs", "q"), "--pairs given twice"),
                           (("codex", "--key", "k"), "unknown option --key")):
            with self.subTest(want=want), self.assertRaises(cli.Exit) as stop:
                waveabjudge.parse_args(list(args))
            self.assertEqual(stop.exception.rc, 2)
            self.assertIn(want, stop.exception.message)

    def test_refused_before_any_judge(self) -> None:
        rc, _, err = self.run_judge("codex", out=os.path.join(self.pairs, "judges"))
        self.assertEqual((rc, "overlaps --pairs" in err), (1, True), err)
        linked = os.path.join(self.root, "linked")
        os.makedirs(linked)
        os.symlink(self.pairs, os.path.join(linked, "codex"))
        rc, _, err = self.run_judge("codex", out=linked)
        self.assertEqual((rc, "overlaps --pairs" in err), (1, True), err)
        rc, _, err = self.run_judge("codex", out=self.root)
        self.assertEqual((rc, "overlaps --pairs" in err), (1, True), "--out holding --pairs is refused too")
        # On a case-insensitive volume, --out spelled in another case inside --pairs is inside it.
        if waveabpairs.dir_is_case_insensitive(self.root):
            rc, _, err = self.run_judge("codex", out=os.path.join(self.root, "PAIRS AND : MORE", "judges"))
            self.assertEqual((rc, "overlaps --pairs" in err), (1, True), err)
        for name, text in self.fixture("P01").items():
            self.assertEqual(self.read(os.path.join(self.pairs, "P01", name)), text)
        self.assertEqual(self.calls("codex"), [])
        self.write_pairs({"P01": "o/p", "P02": "o/q"})
        rc, _, err = self.run_judge("codex")
        self.assertEqual((rc, "span o/p, o/q" in err), (1, True), err)
        self.answer("codex", o=json.dumps(verdict("P02")))
        rc, out, err = self.run_judge("codex", "--repository", "o/q")
        self.assertEqual(rc, 0, out + err)
        rc, _, err = self.run_judge("codex", "--pair", "P09")
        self.assertEqual((rc, "has no pair P09" in err), (1, True), err)
        os.remove(os.path.join(self.pairs, "P01", "B.diff"))
        rc, _, err = self.run_judge("codex", "--pair", "P01")
        self.assertEqual((rc, "pair P01 has no B.diff" in err), (1, True), err)
        with open(os.path.join(self.pairs, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "pairs": [{"pair": "../x", "repository": "o/p", "dir": "../x"}]}, f)
        rc, _, err = self.run_judge("codex")
        self.assertEqual((rc, "an entry wave ab-pairs does not write" in err), (1, True), err)
        self.assertEqual(len(self.calls("codex")), 1, "only the --repository o/q run reached a judge")

    def test_a_missing_cli_or_a_held_family_dir_refuses(self) -> None:
        os.remove(os.path.join(self.bin, "agy"))
        rc, _, err = self.run_judge("gemini")
        self.assertEqual((rc, "(agy) is not on PATH" in err), (1, True), err)
        os.makedirs(os.path.join(self.out, "codex"))
        with open(os.path.join(self.out, "codex", ".lock"), "w", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            rc, _, err = self.run_judge("codex")
        self.assertEqual((rc, "another run holds" in err), (1, True), err)
        self.assertEqual(self.calls("codex"), [])


if __name__ == "__main__":
    unittest.main()

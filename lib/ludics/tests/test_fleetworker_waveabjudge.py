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
from ludics import agy, cli
from ludics.fleetworker import wave, waveabjudge, wavereview
from ludics.fleetworker.config import load_config

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(CHECKOUT, "issue-wave", "scripts", "fleet-worker.sh")

# A judge CLI that records each run (argv, cwd, stdin, what its working directory holds) and answers
# from <name>.answer.json: rc, stdout, stderr, and with "o" the text written to codex's -o file.
FAKE = """\
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
name = os.path.basename(sys.argv[0])
argv = sys.argv[1:]
data = sys.stdin.buffer.read().decode("utf-8", "surrogateescape")
cwd = os.getcwd()
staged = os.path.join(os.path.dirname(cwd), "P01")
seen = {"argv": argv, "cwd": cwd, "stdin": data, "git_dir": os.environ.get("GIT_DIR"),
        "marked": os.path.exists(os.path.join(cwd, ".git", "ludics-clone")),
        "staged": sorted(os.listdir(staged)) if os.path.isdir(staged) else None}
with open(os.path.join(here, name + ".calls.jsonl"), "a", encoding="utf-8") as log:
    log.write(json.dumps(seen) + "\\n")
with open(os.path.join(here, name + ".answer.json"), encoding="utf-8") as f:
    a = json.load(f)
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
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-waveabjudge-test."))
        self.pairs = os.path.join(self.root, "pairs")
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

    def run_judge(self, family: str, *extra: str, out: str = "") -> tuple[int, str, str]:
        args = ["ab", "judge", family, "--pairs", self.pairs, "--out", out or self.out, "--checkout", self.co,
                "--model", "m-1", *extra]
        cfg = load_config(SCRIPT, self.env, host="testbox")
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with (mock.patch.dict(os.environ, self.env, clear=False), contextlib.redirect_stdout(out_buf),
              contextlib.redirect_stderr(err_buf)):
            try:
                rc = wave.cmd_wave(cfg, args)
            except cli.Exit as exc:
                err_buf.write(exc.message + "\n")
                rc = exc.rc
        return rc, out_buf.getvalue(), err_buf.getvalue()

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
        self.assertEqual(call["argv"], wavereview.codex_argv("m-1", "high", self.co, answer))
        self.assertEqual(call["cwd"], self.co)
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
        self.answer("codex", stdout=events + "\n")
        rc, out, err = self.run_judge("codex", "--pair", "P02", "--effort", "medium")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("model_reasoning_effort=medium", self.calls("codex")[0]["argv"])
        self.assertEqual(json.loads(self.read(self.pair_out("codex", "P02", "verdict.json")))["prefer"], "tie")

    def test_claude_judge_is_read_only_and_reads_the_pair_dir(self) -> None:
        self.answer("claude", stdout=json.dumps({"is_error": False, "result": "```json\n" + json.dumps(verdict()) + "\n```"}))
        rc, out, err = self.run_judge("claude", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        [call] = self.calls("claude")
        argv = call["argv"]
        self.assertEqual(argv[-2:], ["--add-dir", os.path.join(self.pairs, "P01")])
        for word in ("--strict-mcp-config", '{"disableAllHooks":true}', "--no-session-persistence"):
            self.assertIn(word, argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
        self.assertEqual(call["cwd"], self.co)
        self.assertEqual(call["stdin"], self.read(self.pair_out("claude", "P01", "prompt.md")))
        self.assertTrue(os.path.isfile(self.pair_out("claude", "P01", "verdict.json")))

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
        self.assertEqual(call["staged"], sorted(waveabjudge.PAIR_FILES))
        self.assertFalse(os.path.exists(call["cwd"]), "the clone is removed after the turn")
        self.assertEqual(json.loads(call["stdin"])["event"], "user")
        prompt = json.loads(call["stdin"])["message"]["content"]
        self.assertIn(f"checked out at {call['cwd']}", prompt)
        self.assertNotIn(self.pairs, prompt)
        self.assertEqual(call["argv"], agy.argv("m-1"))
        self.assertEqual(json.loads(self.read(self.pair_out("gemini", "P01", "verdict.json")))["prefer"], "B")


class TestStaleOutput(JudgeBase):
    def plant_earlier_run(self, family: str, pid: str, *, digest: str | None = None, saved: str = "") -> None:
        where = os.path.join(self.out, family, pid)
        os.makedirs(where)
        pair = waveabjudge.Pair(pid, "o/p", os.path.join(self.pairs, pid))
        for name, text in (("verdict.json", saved or json.dumps(verdict(pid, "A"))), ("answer.txt", json.dumps(verdict(pid, "A"))),
                           ("run.out", "earlier\n"), ("inputs.sha256", waveabjudge.inputs_digest(pair) if digest is None else digest)):
            with open(os.path.join(where, name), "w", encoding="utf-8") as f:
                f.write(text)

    def test_an_earlier_verdict_is_never_read_as_a_new_one(self) -> None:
        self.plant_earlier_run("codex", "P01")
        self.answer("codex", stdout="")  # exits 0 and writes no -o: no answer at all
        rc, out, _ = self.run_judge("codex", "--pair", "P01", "--again")
        self.assertEqual(rc, 3, out)
        self.assertIn("P01: NO VERDICT: codex gave no answer", out)
        for name in ("verdict.json", "answer.txt"):
            self.assertFalse(os.path.exists(self.pair_out("codex", "P01", name)), name)
        self.assertEqual(self.read(self.pair_out("codex", "P01", "run.out")), "")

    def test_a_failed_earlier_run_is_cleared_before_the_judge(self) -> None:
        where = os.path.join(self.out, "gemini", "P01")
        os.makedirs(where)
        with open(os.path.join(where, "answer.txt"), "w", encoding="utf-8") as f:
            f.write(json.dumps(verdict()))
        self.answer("agy", rc=1, stderr="not signed in")
        rc, out, _ = self.run_judge("gemini", "--pair", "P01")
        self.assertEqual(rc, 3)
        self.assertIn("agy exited 1 (not signed in)", out)
        self.assertEqual(sorted(os.listdir(where)), ["inputs.sha256", "prompt.md", "run.err", "run.out"])

    def test_a_judged_pair_is_kept_unless_again(self) -> None:
        self.plant_earlier_run("codex", "P01")
        self.answer("codex", o=json.dumps(verdict("P02")))
        rc, out, err = self.run_judge("codex")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("P01: already judged", out)
        self.assertEqual(len(self.calls("codex")), 1, "only P02 is judged")
        self.assertIn("1 judged, 1 already judged, 0 without a verdict", out)

    def test_a_saved_verdict_that_does_not_read_is_judged_again(self) -> None:
        self.plant_earlier_run("codex", "P01", saved="")
        with open(self.pair_out("codex", "P01", "verdict.json"), "w", encoding="utf-8") as f:
            f.write("")
        self.answer("codex", o=json.dumps(verdict("P01", "B")))
        rc, out, err = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("P01: judged", out)
        self.assertEqual(json.loads(self.read(self.pair_out("codex", "P01", "verdict.json")))["prefer"], "B")

    def test_a_verdict_of_other_inputs_is_kept_and_not_counted(self) -> None:
        self.plant_earlier_run("codex", "P01", digest="0" * 64)
        rc, out, _ = self.run_judge("codex", "--pair", "P01")
        self.assertEqual(rc, 3, out)
        self.assertIn("holds a verdict of other inputs", out)
        self.assertEqual(self.calls("codex"), [])
        self.assertEqual(json.loads(self.read(self.pair_out("codex", "P01", "verdict.json")))["prefer"], "A")
        self.answer("codex", o=json.dumps(verdict("P01", "tie")))
        rc, out, err = self.run_judge("codex", "--pair", "P01", "--again")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(self.read(self.pair_out("codex", "P01", "verdict.json")))["prefer"], "tie")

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
        moved = os.path.join(self.root, "codex")
        os.rename(self.pairs, moved)
        self.pairs = moved
        rc, _, err = self.run_judge("codex", out=self.root)
        self.assertEqual((rc, "its codex directory overlaps --pairs" in err), (1, True), err)
        self.assertEqual(sorted(os.listdir(os.path.join(moved, "P01"))), sorted(waveabjudge.PAIR_FILES))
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

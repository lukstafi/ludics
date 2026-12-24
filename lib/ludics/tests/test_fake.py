"""tests/fake.py's FakeTool: the order script, the argv routes four suites answer through, and the
log as read after the block.

Also the test modules' own shape: a module's `if __name__ == "__main__":` guard is its last top-level
statement, so direct execution defines every class before unittest.main() runs (#1435).
"""

import ast
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from ludics.tests.fake import Answer, FakeTool, When


class Routes(unittest.TestCase):
    def setUp(self) -> None:
        self.tool = FakeTool("tool")
        self.addCleanup(shutil.rmtree, self.tool.dir, True)

    def run_tool(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([os.path.join(self.tool.dir, "tool"), *args], capture_output=True, text=True,
                              check=False)

    def test_the_order_script_ignores_the_arguments(self) -> None:
        self.tool.script(Answer(stdout="one\n"), Answer(rc=3, stdout="two\n"))
        self.assertEqual(self.run_tool("api", "user").stdout, "one\n")
        self.assertEqual(self.run_tool("issue", "view").returncode, 3)
        self.assertEqual(self.run_tool("anything").stdout, "two\n", "the last answer repeats")

    def test_the_first_route_whose_conditions_all_hold_answers(self) -> None:
        self.tool.route(
            (When(prefix=("api", "user")), Answer(stdout="login\n")),
            (When(prefix=("api",), has=("repos/o/r/pulls/7",)), Answer(stdout="pull\n")),
            (When(text=("--jq .x", "pulls")), Answer(stdout="filtered\n")),
            (When(prefix=("issue",)), Answer(rc=4, stderr="nope\n")),
        )
        self.assertEqual(self.run_tool("api", "user", "--jq", ".login").stdout, "login\n")
        self.assertEqual(self.run_tool("api", "repos/o/r/pulls/7").stdout, "pull\n")
        self.assertEqual(self.run_tool("api", "repos/o/r/pulls/7/reviews", "--jq", ".x").stdout, "filtered\n",
                         "has is one whole argument, not a prefix of one")
        self.assertEqual(self.run_tool("user", "api").returncode, 99, "a prefix is where argv starts")
        done = self.run_tool("issue", "view", "7")
        self.assertEqual((done.returncode, done.stderr), (4, "nope\n"))
        done = self.run_tool("pr", "merge", "7")
        self.assertEqual((done.returncode, done.stderr), (99, "fake tool: no route for: pr merge 7\n"))
        self.assertEqual(self.tool.calls()[0], ["api", "user", "--jq", ".login"])
        self.assertEqual(len(self.tool.calls()), 6)
        self.tool.route(otherwise=Answer(rc=1, stderr="404\n"))
        self.assertEqual(self.tool.calls(), [], "a new script resets the log")
        self.assertEqual(self.run_tool("pr", "merge").returncode, 1)

    def test_a_jq_answer_prints_through_the_calls_filter(self) -> None:
        if shutil.which("jq") is None:
            self.skipTest("no jq")
        self.tool.route((When(), Answer(stdout='{"a": {"b": "x"}}\n', jq=True)))
        self.assertEqual(self.run_tool("api", "e", "--jq", ".a.b").stdout, "x\n")
        self.assertEqual(self.run_tool("api", "e").stdout, '{"a": {"b": "x"}}\n', "no --jq, no filter")
        self.assertNotEqual(self.run_tool("api", "e", "--jq", ".[").returncode, 0, "jq's refusal fails the run")

    def test_through_runs_the_real_binary_when_no_route_answers(self) -> None:
        real = shutil.which("echo")
        assert real is not None
        self.tool.route((When(has=("fail",)), Answer(rc=128, stderr="injected\n")), through=real)
        self.assertEqual(self.run_tool("hello", "there").stdout, "hello there\n")
        self.assertEqual(self.run_tool("please", "fail").returncode, 128)
        self.assertEqual(self.tool.calls(), [["hello", "there"], ["please", "fail"]])
        for bad in ("echo", os.path.join(self.tool.dir, "tool")):
            with self.subTest(through=bad), self.assertRaises(ValueError):
                self.tool.route(through=bad)
        with self.assertRaises(ValueError):
            self.tool.route(otherwise=Answer(), through=real)


class AfterTheBlock(unittest.TestCase):
    def test_calls_answers_from_the_log_the_block_left(self) -> None:
        with FakeTool("tool") as tool, FakeTool("idle") as idle:
            tool.script(Answer(), Answer(rc=3))
            for args in (["one"], ["two", "2"]):
                subprocess.run(["tool", *args], check=False)
            inside = tool.calls()
        self.assertFalse(os.path.exists(tool.dir))
        self.assertEqual(inside, [["one"], ["two", "2"]])
        self.assertEqual(tool.calls(), inside, "never [], which would pass a 'never called' assertion")
        self.assertEqual(idle.calls(), [], "a fake nothing ran")

    def test_a_block_left_by_an_exception_keeps_its_log_too(self) -> None:
        tool = FakeTool("tool")
        with self.assertRaises(KeyError), tool:
            subprocess.run(["tool", "one"], check=True)
            raise KeyError
        self.assertEqual(tool.calls(), [["one"]])


GUARDS = ("__name__ == '__main__'", "'__main__' == __name__")


class MainGuards(unittest.TestCase):
    def test_a_main_guard_is_the_last_top_level_statement(self) -> None:
        """Reads only top-level `if __name__ == "__main__"` statements (either operand order) of this directory's test_*.py."""
        for path in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
            body = ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body
            for i, node in enumerate(body):
                if isinstance(node, ast.If) and ast.unparse(node.test) in GUARDS:
                    with self.subTest(module=path.name):
                        self.assertEqual(i, len(body) - 1, f"line {node.lineno}: statements follow the __main__ guard")


if __name__ == "__main__":
    unittest.main()

"""ludics.proc: a tool is the binary on PATH, or a forwarding shell's function through the bridge."""

import os
import shutil
import struct
import tempfile
import unittest

from ludics import proc
from ludics.tests.fake import Answer, FakeTool

BASH = shutil.which("bash") or "/bin/bash"


def pe_file(libraries: list[bytes], *, wide: bool = True) -> bytes:
    """The least of a PE file an import table is read through: one section at 0x1000, stored at
    0x200, holding the descriptors and then the names they point at."""
    table, names = b"", b""
    for library in libraries:
        table += struct.pack("<IIIII", 0, 0, 0, 0x1000 + 20 * (len(libraries) + 1) + len(names), 0)
        names += library + b"\0"
    section = table + bytes(20) + names
    directories = struct.pack("<I", 16) + bytes(8) + struct.pack("<II", 0x1000 if libraries else 0, len(table)) + bytes(112)
    optional = struct.pack("<H", 0x20B if wide else 0x10B).ljust(108 if wide else 92, b"\0") + directories
    coff = struct.pack("<HHIIIHH", 0x8664 if wide else 0x14C, 1, 0, 0, 0, len(optional), 0)
    header = b".idata\0\0" + struct.pack("<IIII", len(section), 0x1000, len(section), 0x200) + bytes(16)
    return (b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x40) + b"PE\0\0" + coff + optional + header).ljust(0x200, b"\0") + section


class RunTool(unittest.TestCase):
    def test_the_binary_on_path_is_run_with_the_arguments_verbatim(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(0, "out\n\n", "warn\n"))
            done = proc.run_tool("gh", ["api", "a b", "", "é"])
            self.assertEqual(done, proc.Completed(0, "out\n\n", "warn\n"))
            self.assertEqual(gh.calls(), [["api", "a b", "", "é"]])

    def test_the_exit_status_is_the_tools(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(4, "", "gh: Not Found (HTTP 404)\n"))
            self.assertEqual(proc.run_tool("gh", ["api", "x"]).rc, 4)

    def test_a_tool_not_on_path_completes_127_as_the_shell_would(self) -> None:
        done = proc.run_tool("no-such-tool-ludics", [], env={"PATH": tempfile.gettempdir()})
        self.assertEqual(done.rc, 127)
        self.assertIn("command not found", done.stderr)

    def test_the_windows_lookup_finds_a_bare_script_before_a_later_exe(self) -> None:
        # Git Bash's own search: a fake `gh` (#!, no suffix) first on PATH wins over the real
        # gh.exe further along it, which shutil.which (suffixes only) picked instead -- the run
        # that reached the real CLI and its "gh auth login" (windows git bash run 37377447173).
        with tempfile.TemporaryDirectory() as root:
            fake, real, plain = (os.path.join(root, d) for d in ("fake", "real", "plain"))
            for d in (fake, real, plain):
                os.mkdir(d)
            with open(os.path.join(fake, "gh"), "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\n")
            with open(os.path.join(real, "gh.exe"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(plain, "gh"), "w", encoding="utf-8") as f:
                f.write("not a script\n")
            env = {"PATH": os.pathsep.join([fake, real]), "PATHEXT": os.pathsep.join([".COM", ".EXE"])}
            self.assertEqual(proc.windows_lookup("gh", env), os.path.join(fake, "gh"))
            env["PATH"] = os.pathsep.join([plain, real])
            self.assertEqual(proc.windows_lookup("gh", env), os.path.join(real, "gh.exe"))

    def test_the_windows_lookup_takes_a_path_as_the_command(self) -> None:
        # The budget's liveness probe runs the bridge's bash by its full native path; looked up
        # as a NAME on PATH it was never found, so every MSYS holder read as dead and a second
        # base --wait took the branch's observer lock (windows git bash run 37414686215).
        with tempfile.TemporaryDirectory() as root:
            bash = os.path.join(root, "bash.exe")
            with open(bash, "wb") as f:
                f.write(b"MZ")
            env = {"PATH": tempfile.gettempdir(), "PATHEXT": os.pathsep.join([".COM", ".EXE"])}
            self.assertEqual(proc.windows_lookup(bash, env), bash)
            self.assertEqual(proc.windows_lookup(os.path.join(root, "bash"), env), bash)
            self.assertIsNone(proc.windows_lookup(os.path.join(root, "sh"), env))

    def test_every_word_of_a_windows_command_line_is_quoted(self) -> None:
        # Unquoted, Git Bash's runtime brace-expanded a space-free GraphQL query into two words.
        self.assertEqual(
            proc.windows_command_line(["gh", "query={a(b:1,c:2){id}}", 'q"t', "end\\"]),
            '"gh" "query={a(b:1,c:2){id}}" "q\\"t" "end\\\\"',
        )

    def test_an_msys_program_gets_each_backslash_doubled(self) -> None:
        # Git Bash's runtime reads `\\` in a quoted word as one backslash, the C runtime as two:
        # a probe of both on windows-latest, run 49553987621 (ludics#1661).
        words = ['test("\\\\.ya?ml$")', "a\\b", "\\\\srv\\x", "end\\"]
        doubled = '"test(\\"\\\\\\\\.ya?ml$\\")" "a\\\\b" "\\\\\\\\srv\\\\x" "end\\\\"'
        plain = '"test(\\"\\\\.ya?ml$\\")" "a\\b" "\\\\srv\\x" "end\\\\"'
        for program in ("bash", "C:\\Program Files\\Git\\bin\\bash.EXE", "C:/Git/bin/sh.exe"):
            with self.subTest(program=program):
                # The program's own word is read by Windows, not by the program.
                self.assertEqual(proc.windows_command_line([program, *words]), f'"{program}" {doubled}')
        for program in ("gh.exe", "C:\\Git\\mingw64\\bin\\git.exe", "C:\\bash\\codex.exe", "bash.cmd"):
            with self.subTest(program=program):
                self.assertEqual(proc.windows_command_line([program, *words]), f'"{program}" {plain}')

    def test_the_import_table_says_which_runtime_reads_the_line(self) -> None:
        # Both layouts of PR #1794's review: where the file lies says nothing.
        words, doubled, plain = ["a\\\\b"], '"a\\\\\\\\b"', '"a\\\\b"'
        kernel, runtime = b"KERNEL32.dll", b"msys-2.0.dll"
        with tempfile.TemporaryDirectory() as root:

            def rendered(name: str, data: bytes) -> str:
                path = os.path.join(root, name)
                with open(path, "wb") as f:
                    f.write(data)
                line = proc.windows_command_line([path, *words])
                self.assertTrue(line.startswith(f'"{path}" '))
                return line[len(f'"{path}" ') :]

            self.assertEqual(rendered("grep.exe", pe_file([kernel, runtime])), doubled, "a copy with no runtime beside it")
            self.assertEqual(rendered("ssh.exe", pe_file([b"CYGWIN1.dll"], wide=False)), doubled, "PE32, Cygwin's runtime")
            rendered("msys-2.0.dll", pe_file([kernel]))
            self.assertEqual(rendered("gh.exe", pe_file([kernel])), plain, "a native program beside the runtime")
            self.assertEqual(rendered("git.exe", pe_file([kernel]) + runtime), plain, "a mention is no import")
            self.assertEqual(rendered("static.exe", pe_file([])), plain, "no import table")
            whole = pe_file([runtime])
            for size in (0, 2, 0x50, 0x98, 0x210):
                self.assertEqual(rendered("cut.exe", whole[:size]), plain, f"cut at {size}: it cannot tell, so native")

    def test_substitution_drops_trailing_newlines_only(self) -> None:
        self.assertEqual(proc.substitution("\na\n\nb\n\n"), "\na\n\nb")


class Bridge(unittest.TestCase):
    """The suites define gh as a shell FUNCTION; the forwarder hands its definitions over."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-bridge-test."))
        self.state = os.path.join(self.dir, "state")
        with open(self.state, "w", encoding="utf-8") as f:
            f.write(
                "declare -- FIXTURE_WORD=\"from the suite\"\n"
                "gh () {\n"
                "  printf 'bridged %s:' \"$FIXTURE_WORD\"; printf ' [%s]' \"$@\"; echo\n"
                "  echo 'a fixture error' >&2\n"
                "  return 3\n"
                "}\n"
            )

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def bridge_env(self, funcs: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {proc.BRIDGE_FUNCS: funcs, proc.BRIDGE_STATE: self.state, proc.BRIDGE_SHELL: BASH}
        )
        return env

    def test_a_bridged_tool_is_the_shells_function_with_its_variables(self) -> None:
        done = proc.run_tool("gh", ["a b", "", "c"], env=self.bridge_env("git gh"))
        self.assertEqual(done.rc, 3)
        self.assertEqual(done.stdout, "bridged from the suite: [a b] [] [c]\n")
        self.assertEqual(done.stderr, "a fixture error\n")

    def test_a_tool_not_named_in_the_bridge_is_still_the_binary(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(0, "binary\n"))
            env = self.bridge_env("git")
            env["PATH"] = os.environ["PATH"]
            self.assertEqual(proc.run_tool("gh", ["x"], env=env).stdout, "binary\n")

    def test_the_states_own_errors_do_not_reach_the_tools_stderr(self) -> None:
        with open(self.state, "a", encoding="utf-8") as f:
            f.write("declare -r BASH_VERSINFO=nope\nreadonly_assignment_fails=1; UID=0\n")
        done = proc.run_tool("gh", [], env=self.bridge_env("gh"))
        self.assertEqual(done.stderr, "a fixture error\n")


if __name__ == "__main__":
    unittest.main()

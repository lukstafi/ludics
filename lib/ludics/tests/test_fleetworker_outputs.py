"""fleetworker/outputs.py: THE OUTPUT RULE (ludics#1686). Each verb's own use is tested beside that verb."""

import os
import shutil
import socket
import tempfile
import unittest

from ludics import cli
from ludics.fleetworker.outputs import resolve_outputs


class OutputRule(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="outputs-test."))
        self.addCleanup(shutil.rmtree, self.dir)
        os.makedirs(self.path("b", "c"))
        os.symlink(self.path("b", "c"), self.path("link"))
        self.input = self.path("input.md")
        with open(self.input, "w", encoding="utf-8") as f:
            f.write("input\n")

    def path(self, *names: str) -> str:
        return os.path.join(self.dir, *names)

    def refused(self, words: str, *paths: str, inputs: tuple[str, ...] = ()) -> None:
        with self.subTest(paths=paths, inputs=inputs), self.assertRaises(cli.Exit) as caught:
            resolve_outputs("verb", [("--out", path) for path in paths], inputs)
        self.assertEqual(caught.exception.rc, 2)
        self.assertIn("verb: --out ", caught.exception.message)
        self.assertIn(words, caught.exception.message)

    def test_a_new_or_a_regular_file_is_resolved_through_its_directory(self) -> None:
        for name in ("new.json", "input.md"):
            self.assertEqual(resolve_outputs("verb", [("--out", self.path(name))], ()), [self.path(name)])
        self.assertEqual(resolve_outputs("verb", [("--a", ""), ("--b", self.path("link", "n.json"))], ("",)),
                         ["", self.path("b", "c", "n.json")], "an option not given stays empty")
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.dir)
        self.assertEqual(resolve_outputs("verb", [("--out", "bare.json")], ()), [self.path("bare.json")])

    def test_a_path_outside_the_recognised_forms_refuses(self) -> None:
        self.refused("no '..'", self.path("link", "..", "n.json"))
        for name in ("caf\u00e9.json", "a b", ".", "", "x\n"):
            self.refused("a file name of [A-Za-z0-9._-] only", self.path(name))
        os.symlink(self.path("gone", "..", "b"), self.path("stale"))
        os.symlink("loop", self.path("loop"))
        for parent in ("absent", "stale", "loop", "input.md"):
            self.refused("only into an existing directory", self.path(parent, "n.json"))

    def test_only_an_absent_path_or_a_regular_file_is_a_destination(self) -> None:
        os.symlink(self.input, self.path("to-file"))
        os.symlink(self.path("nothing"), self.path("dangling"))
        os.mkfifo(self.path("fifo"))
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.dir)  # a socket's path has a short limit
        with socket.socket(socket.AF_UNIX) as bound, open(self.input, encoding="utf-8") as held:
            bound.bind("socket")
            for path in (*(self.path(n) for n in ("to-file", "dangling", "fifo", "socket", "b")),
                         "/dev/null", "/dev/stdout", f"/dev/fd/{held.fileno()}"):
                self.refused("names a new file or a regular one", path)

    def test_no_output_is_another_output_or_an_input(self) -> None:
        own = "names a file of its own"
        self.refused(own, self.path("a.json"), self.path("a.json"))
        self.refused(own, self.path("a.json"), self.path("A.json"))
        self.refused(own, self.path("b", "c", "a.json"), self.path("link", "a.json"))
        self.refused(own, self.input, inputs=(self.input,))
        os.link(self.input, self.path("hard.md"))
        self.refused(own, self.path("hard.md"), inputs=(self.input,))
        os.symlink(self.input, self.path("soft.md"))
        self.refused(own, self.input, inputs=(self.path("soft.md"),))
        # An input made later (a lock, a report) is the place it would be made at.
        self.refused(own, self.path("link", "t.lock"), inputs=(self.path("b", "c", "t.lock"),))
        self.assertEqual(resolve_outputs("verb", [("--out", self.path("n"))], (self.path("absent", "n"),)), [self.path("n")])

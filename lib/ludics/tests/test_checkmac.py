"""Unit tests for ``ludics.checkmac`` (ludics#2110): the closed form of a hardware address. The command
line and the file selection are test_trackedfiles.py's. Every address is joined at run time, so this
file, which the guard judges too, holds none."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import checkmac

DOCUMENTATION = ("00", "00", "5E", "00", "53", "01")  # RFC 7042's range for documentation


class Form(unittest.TestCase):
    def test_every_spelling_of_the_form_is_refused(self) -> None:
        for name, text in (
            ("colons", ":".join(DOCUMENTATION)),
            ("hyphens, as Windows prints it", "-".join(DOCUMENTATION)),
            ("lower case", ":".join(DOCUMENTATION).lower()),
            ("mixed separators", ":".join(DOCUMENTATION[:2]) + "-" + ":".join(DOCUMENTATION[2:4]) + "-" + ":".join(DOCUMENTATION[4:])),
            ("after a placeholder on its line", ":".join(["00"] * 6) + " " + ":".join(DOCUMENTATION)),
            ("in a run a placeholder heads", ":".join(["00"] * 3 + ["de", "ad", "be", "ef"])),
            ("against other text", "mac=x" + ":".join(DOCUMENTATION) + "z"),
            ("among bytes that are no text", "\0\udcff" + ":".join(DOCUMENTATION)),
        ):
            with self.subTest(name):
                data = b"first\n" + text.encode("utf-8", "surrogateescape") + b"\nlast\n"
                self.assertEqual([line for line, _ in checkmac.places(data)], [2])

    def test_what_the_header_leaves_out_passes(self) -> None:
        for name, text in (
            ("a zero placeholder", ":".join(["00"] * 5 + ["2a"])),
            ("a lettered placeholder", "-".join(["AA", "BB", "CC", "dd", "ee", "ff"])),
            ("five pairs", ":".join(DOCUMENTATION[:5])),
            ("no separator", "".join(DOCUMENTATION)),
            ("dotted", "0000.5E00.5301"),
            ("split over lines", ":".join(DOCUMENTATION[:3]) + ":\n" + ":".join(DOCUMENTATION[3:])),
            ("no hex digit", ":".join(["0g"] * 6)),
        ):
            with self.subTest(name):
                self.assertEqual(checkmac.places(text.encode()), [])

    def test_a_refusal_names_the_place_and_never_the_address(self) -> None:
        address = ":".join(DOCUMENTATION)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a,b.conf")
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"ok\neth = {address} {address}\n")
            for actions, want in (("false", "check-mac-addresses.sh: a,b.conf:2:7: refused hardware address"),
                                  ("true", "::error file=a%2Cb.conf,line=2,col=7::a,b.conf:2:7: refused hardware address")):
                out, err = io.StringIO(), io.StringIO()
                with self.subTest(actions), mock.patch.dict(os.environ, {"GITHUB_ACTIONS": actions}), \
                        redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(checkmac.judge([(path, "a,b.conf")]), 1)
                self.assertEqual(out.getvalue().count("\n"), 1)
                self.assertIn(want, out.getvalue())
                self.assertNotIn(address, out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()

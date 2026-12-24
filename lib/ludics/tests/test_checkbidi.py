"""Unit tests for ``ludics.checkbidi`` (ludics#1404)."""

import io
import os
import shlex
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.checkbidi import __main__ as entry
from ludics.checkbidi.scanner import BINARY_PROBE_BYTES, REFUSED, WARNED, Hit, scan_bytes
from ludics.trackedfiles import git_env

EXPECTED_REFUSED = (
    0x202A,
    0x202B,
    0x202C,
    0x202D,
    0x202E,
    0x2066,
    0x2067,
    0x2068,
    0x2069,
)


def _git(cwd: str, *args: str) -> None:
    subprocess.run(
        ["git", "-C", cwd, *args],
        check=True,
        env=git_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class ScanBytes(unittest.TestCase):
    def test_closed_tables_match_spec(self) -> None:
        self.assertEqual(tuple(sorted(REFUSED)), EXPECTED_REFUSED)
        self.assertEqual(tuple(sorted(WARNED)), (0xFFFD,))

    def test_every_refused_codepoint_detected_with_location(self) -> None:
        for cp in EXPECTED_REFUSED:
            with self.subTest(codepoint=f"U+{cp:04X}"):
                payload = ("line1\npre" + chr(cp) + "post\n").encode("utf-8")
                res = scan_bytes("probe.py", payload)
                self.assertFalse(res.binary)
                self.assertEqual(len(res.hits), 1)
                hit = res.hits[0]
                self.assertEqual(hit.path, "probe.py")
                self.assertEqual(hit.line, 2)
                self.assertEqual(hit.col, 4)
                self.assertEqual(hit.codepoint, cp)
                self.assertEqual(hit.name, REFUSED[cp])
                self.assertEqual(hit.severity, "refused")

    def test_literal_fffd_warned_not_refused(self) -> None:
        payload = ("ok\nval=" + chr(0xFFFD) + "\n").encode("utf-8")
        res = scan_bytes("notes.md", payload)
        self.assertFalse(res.binary)
        self.assertEqual(
            res.hits,
            (Hit("notes.md", 2, 5, 0xFFFD, "REPLACEMENT CHARACTER", "warning"),),
        )

    def test_escapes_and_non_refused_unicode_pass(self) -> None:
        text = (
            r's = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufffd"'
            "\n"
            r'js = "\u{202E}" html = "&#x202e;" bytes = b"\xe2\x80\xae" doc = "U+202E"'
            "\n"
            # Out-of-boundary Unicode (marks, ZWSP, BOM, ordinary non-ASCII) passes.
            + chr(0x200B)
            + chr(0x200E)
            + chr(0x200F)
            + chr(0x061C)
            + chr(0xFEFF)
            + "caf\u00e9 \u05e9\u05dc\u05d5\u05dd\n"
        )
        res = scan_bytes("clean.py", text.encode("utf-8"))
        self.assertFalse(res.binary)
        self.assertEqual(res.hits, ())

    def test_invalid_utf8_does_not_fabricate_fffd_or_hide_bidi(self) -> None:
        # Invalid UTF-8 byte alone must not trigger a U+FFFD warning.
        res = scan_bytes("latin1.txt", b"caf\xe9\n")
        self.assertFalse(res.binary)
        self.assertEqual(res.hits, ())

        # Invalid UTF-8 earlier on the line must not hide a literal U+202E later on the line.
        res2 = scan_bytes("mixed.txt", b"caf\xe9 " + chr(0x202E).encode("utf-8") + b"\n")
        self.assertFalse(res2.binary)
        self.assertEqual(len(res2.hits), 1)
        self.assertEqual(res2.hits[0].codepoint, 0x202E)
        self.assertEqual(res2.hits[0].line, 1)
        self.assertEqual(res2.hits[0].col, 6)

    def test_line_numbers_split_strictly_on_lf(self) -> None:
        # Form feed (\f) and Unicode line separator (U+2028) must not shift line numbers.
        payload = ("a\fb" + chr(0x2028) + "c\r\n" + chr(0x202E) + "\n").encode("utf-8")
        res = scan_bytes("lines.txt", payload)
        self.assertEqual(len(res.hits), 1)
        self.assertEqual(res.hits[0].line, 2)
        self.assertEqual(res.hits[0].col, 1)

    def test_binary_heuristic_first_8000_bytes(self) -> None:
        bidi = chr(0x202E).encode("utf-8")
        res = scan_bytes("img.bin", b"\x89PNG\r\n\x1a\n\x00" + bidi)
        self.assertTrue(res.binary)
        self.assertEqual(res.hits, ())

        # A NUL byte past BINARY_PROBE_BYTES does not suppress scanning earlier text.
        padded = bidi + (b"a" * BINARY_PROBE_BYTES) + b"\x00"
        res2 = scan_bytes("tail_nul.txt", padded)
        self.assertFalse(res2.binary)
        self.assertEqual(len(res2.hits), 1)
        self.assertEqual(res2.hits[0].codepoint, 0x202E)

    def test_multiple_hits_on_one_line(self) -> None:
        payload = (chr(0x202E) + "x" + chr(0x202C) + chr(0xFFFD)).encode("utf-8")
        res = scan_bytes("multi.txt", payload)
        self.assertEqual([(h.col, h.codepoint, h.severity) for h in res.hits], [
            (1, 0x202E, "refused"),
            (3, 0x202C, "refused"),
            (4, 0xFFFD, "warning"),
        ])


class CliAndRepoSweep(unittest.TestCase):
    def _run_cli(self, argv: list[str], *, actions: bool = False) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env_patch = {"GITHUB_ACTIONS": "true"} if actions else {}
        with mock.patch.dict(os.environ, env_patch, clear=False):
            if not actions:
                os.environ.pop("GITHUB_ACTIONS", None)
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main_guard(entry.PROG, entry.run, argv)
        return rc, out.getvalue(), err.getvalue()

    def test_help(self) -> None:
        rc, out, err = self._run_cli(["--help"])
        self.assertEqual(rc, 0)
        self.assertIn("Usage: check-bidi-controls.sh", out)
        self.assertEqual(err, "")

    def test_explicit_files_refuse_warn_pass_and_annotations(self) -> None:
        with tempfile.TemporaryDirectory(prefix="checkbidi-") as tmp:
            clean = "clean.py"
            bad = "bad $(x)'q.py"
            special = "a%b,c:d.py"
            warn = "warn.md"
            binary = "blob.bin"
            for name, content in (
                (clean, b"plain = '\\u202e'\n"),
                (bad, ("ok\n" + chr(0x2066) + "\n").encode("utf-8")),
                (special, (chr(0x202E) + "\n").encode("utf-8")),
                (warn, ("w " + chr(0xFFFD) + "\n").encode("utf-8")),
                (binary, b"\x00\x01" + chr(0x202E).encode("utf-8")),
            ):
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(content)
            # Also verify repo-relative display when an explicit path is inside this_checkout().
            sub_root = os.path.realpath(os.path.join(tmp, "checkout"))
            os.makedirs(os.path.join(sub_root, "pkg"))
            in_repo = os.path.join(sub_root, "pkg", "mod.py")
            with open(in_repo, "wb") as f:
                f.write((chr(0x202A) + "\n").encode("utf-8"))

            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                with mock.patch.dict(os.environ, {entry.HERE_ENV: os.path.join(sub_root, "scripts")}):
                    rc, out, err = self._run_cli([clean, binary])
                    self.assertEqual(rc, 0)
                    self.assertIn("1 text file(s) scanned, 1 binary skipped, 0 warning(s)", out)
                    self.assertEqual(err, "")

                    rc, out, err = self._run_cli([warn])
                    self.assertEqual(rc, 0)
                    self.assertIn(
                        "check-bidi-controls.sh: warn.md:1:3: warning: literal U+FFFD (REPLACEMENT CHARACTER)",
                        out,
                    )
                    self.assertIn("1 warning(s)", out)
                    self.assertEqual(err, "")

                    rc, out, err = self._run_cli([warn], actions=True)
                    self.assertEqual(rc, 0)
                    self.assertIn("::warning file=warn.md,line=1,col=3::warn.md:1:3:", out)

                    rc, out, err = self._run_cli([bad])
                    self.assertEqual(rc, 1)
                    self.assertIn(
                        f"check-bidi-controls.sh: {shlex.quote(bad)}:2:1: refused literal U+2066 (LEFT-TO-RIGHT ISOLATE)",
                        out,
                    )
                    self.assertIn("refused (1 refused", err)

                    rc, out, err = self._run_cli([bad], actions=True)
                    self.assertEqual(rc, 1)
                    self.assertIn(f"::error file={bad},line=2,col=1::", out)

                    rc, out, err = self._run_cli([special], actions=True)
                    self.assertEqual(rc, 1)
                    self.assertIn("::error file=a%25b%2Cc%3Ad.py,line=1,col=1::", out)

                    rc, out, err = self._run_cli([in_repo], actions=True)
                    self.assertEqual(rc, 1)
                    self.assertIn("::error file=pkg/mod.py,line=1,col=1::pkg/mod.py:1:1:", out)
            finally:
                os.chdir(cwd)

    def test_repo_sweep_tracked_scope(self) -> None:
        with tempfile.TemporaryDirectory(prefix="checkbidi-repo-") as tmp:
            root = os.path.realpath(tmp)
            _git(root, "init", "-q")

            # Untracked file with bidi is ignored; tracked clean file passes.
            with open(os.path.join(root, "ok.txt"), "wb") as f:
                f.write(b"hello \\u202e\n")
            with open(os.path.join(root, "untracked.txt"), "wb") as f:
                f.write(chr(0x202E).encode("utf-8"))
            # Tracked symlink pointing to the bad untracked file is skipped without following.
            os.symlink("untracked.txt", os.path.join(root, "link.txt"))
            _git(root, "add", "ok.txt", "link.txt")

            rc, out, err = self._run_cli(["--root", root])
            self.assertEqual(rc, 0, out + err)
            self.assertIn("1 text file(s) scanned", out)

            # Staging untracked.txt brings it into scope and fails immediately.
            _git(root, "add", "untracked.txt")
            rc, out, err = self._run_cli(["--root", root])
            self.assertEqual(rc, 1)
            self.assertIn("untracked.txt:1:1: refused literal U+202E (RIGHT-TO-LEFT OVERRIDE)", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)

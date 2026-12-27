"""tests/madeonce.py: what a case may take for granted of the repositories it was given a copy of."""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.tests.madeonce import copied


def git(where: str, *args: str) -> str:
    return subprocess.run(["git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def pair(top: str) -> str:
    origin, work = os.path.join(top, "origin.git"), os.path.join(top, "work")
    git(top, "init", "-q", "--bare", "-b", "main", origin)
    git(top, "clone", "-q", origin, work)
    with open(os.path.join(work, "a"), "w", encoding="utf-8") as f:
        f.write("a\n")
    git(work, "add", "a")
    git(work, "commit", "-q", "-m", "a")
    git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
    return git(work, "rev-parse", "HEAD")


class Copied(unittest.TestCase):
    def test_each_copy_is_its_own_and_reads_as_made_in_place(self) -> None:
        made: list[str] = []

        def make(top: str) -> str:  # this call's own, so nothing is held for it yet
            made.append(top)
            return pair(top)

        # Under /tmp whatever the caller's TMPDIR is: a path of PLAIN characters, which is copied to.
        with tempfile.TemporaryDirectory(prefix="ludics made ", dir="/tmp") as scratch, \
                mock.patch.object(tempfile, "tempdir", scratch):
            for case in ("the first", "the second"):
                with self.subTest(case):
                    into = tempfile.mkdtemp()
                    sha = copied(make, into)
                    origin, work = os.path.join(os.path.realpath(into), "origin.git"), os.path.join(into, "work")
                    self.assertEqual(git(work, "rev-parse", "HEAD"), sha)
                    self.assertEqual(git(work, "remote", "get-url", "origin"), origin)
                    # Reads the index alone: diff-files compares each entry's inode and times, and refreshes none.
                    self.assertEqual(git(work, "diff-files"), "")
                    git(work, "commit", "-q", "--allow-empty", "-m", "the case's own")
                    git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
                    self.assertNotEqual(git(origin, "rev-parse", "main"), sha)
        self.assertEqual(len(made), 1)

    def test_a_path_git_escapes_leaves_no_case_with_anothers_remote(self) -> None:
        for name in ('a"quote', "a\\backslash", "a;semicolon", "a#hash"):
            with self.subTest(name), tempfile.TemporaryDirectory(prefix="ludics-made-") as scratch:
                odd = os.path.join(scratch, name)
                os.mkdir(odd)
                # The key is a new function each time, so that what is held would be held in this TMPDIR.
                def make(top: str) -> str:
                    return pair(top)
                with mock.patch.object(tempfile, "tempdir", odd):
                    first, second = tempfile.mkdtemp(), tempfile.mkdtemp()
                    shas = [copied(make, into) for into in (first, second)]
                work = os.path.join(first, "work")
                self.assertEqual(git(work, "remote", "get-url", "origin"), os.path.join(os.path.realpath(first), "origin.git"))
                git(work, "commit", "-q", "--allow-empty", "-m", "the case's own")
                git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
                self.assertNotEqual(git(os.path.join(first, "origin.git"), "rev-parse", "main"), shas[0])
                self.assertEqual(git(os.path.join(second, "origin.git"), "rev-parse", "main"), shas[1])


if __name__ == "__main__":
    unittest.main()

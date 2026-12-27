"""tests/madeonce.py: what a case may take for granted of the repositories it was given a copy of."""

import os
import subprocess
import tempfile
import unittest

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.tests.madeonce import copied


def git(where: str, *args: str) -> str:
    return subprocess.run(["git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


MADE: list[str] = []


def pair(top: str) -> str:
    MADE.append(top)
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
        for case in ("the first", "the second"):
            with self.subTest(case), tempfile.TemporaryDirectory(prefix="ludics made ") as into:
                sha = copied(pair, into)
                origin, work = os.path.join(os.path.realpath(into), "origin.git"), os.path.join(into, "work")
                self.assertEqual(git(work, "rev-parse", "HEAD"), sha)
                self.assertEqual(git(work, "remote", "get-url", "origin"), origin)
                # Reads the index alone: diff-files compares each entry's inode and times, and refreshes none.
                self.assertEqual(git(work, "diff-files"), "")
                git(work, "commit", "-q", "--allow-empty", "-m", "the case's own")
                git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
                self.assertNotEqual(git(origin, "rev-parse", "main"), sha)
        self.assertEqual(len(MADE), 1)


if __name__ == "__main__":
    unittest.main()

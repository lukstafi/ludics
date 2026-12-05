"""The test package's initializer clears git's repository-local variables (#1437).

A git hook or ``git rebase --exec`` exports ``GIT_INDEX_FILE`` (and ``GIT_DIR`` ...) as absolute
paths. A case's scratch ``git init``/``git add`` under them stages its fixture files into the
caller's index and leaves its own empty. Each leg here plants the caller's real index (and, in the
second, its repository) in a child interpreter's environment, has the child import ``ludics.tests``
the way every unit module does and then run a scratch fixture, and checks the caller's index bytes
and the scratch index afterwards. Without the clearing the caller's index takes the fixture's file.
A third runs one scratch-repository module by path, where unittest imports no package: such a
module imports ``ludics.tests`` itself.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ludics.tests as package

LIB = str(Path(package.__file__).resolve().parents[2])

CHILD = """
import sys
import ludics.tests
import subprocess
root = sys.argv[1]
subprocess.run(["git", "init", "-q", root], check=True)
with open(root + "/scratch.txt", "w") as f:
    f.write("scratch\\n")
subprocess.run(["git", "-C", root, "add", "scratch.txt"], check=True)
"""


def _git(env: dict[str, str], *args: str) -> str:
    return subprocess.run(["git", *args], env=env, check=True, capture_output=True, text=True).stdout


class GitLocalEnvironment(unittest.TestCase):
    def test_the_list_covers_what_git_names(self) -> None:
        names = _git(dict(os.environ), "rev-parse", "--local-env-vars").split()
        self.assertTrue(names)
        self.assertEqual(sorted(set(names) - set(package.GIT_LOCAL_ENV)), [])

    def test_a_scratch_fixture_leaves_the_caller_index_alone(self) -> None:
        # Every GIT_* dropped here, not by the list under test: should the initializer regress,
        # this fixture's own git must still not reach a caller's index.
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        base.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for leg in ("GIT_INDEX_FILE", "GIT_DIR and GIT_INDEX_FILE"):
            with self.subTest(leg=leg), tempfile.TemporaryDirectory(prefix="tests-git-env-") as tmp:
                tmp = os.path.realpath(tmp)
                caller, scratch = os.path.join(tmp, "caller"), os.path.join(tmp, "scratch")
                _git(base, "init", "-q", caller)
                Path(caller, "caller.txt").write_text("caller\n")
                _git(base, "-C", caller, "add", "caller.txt")
                index = os.path.join(caller, ".git", "index")
                before = Path(index).read_bytes()
                planted = dict(base, PYTHONPATH=LIB, GIT_INDEX_FILE=index)
                if leg.startswith("GIT_DIR"):
                    planted["GIT_DIR"] = os.path.join(caller, ".git")
                done = subprocess.run([sys.executable, "-B", "-c", CHILD, scratch], env=planted,
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(Path(index).read_bytes(), before, "the caller's index was rewritten")
                self.assertEqual(_git(base, "-C", caller, "ls-files"), "caller.txt\n")
                self.assertEqual(_git(base, "-C", scratch, "ls-files"), "scratch.txt\n")

    def test_a_module_run_by_path_leaves_the_caller_index_alone(self) -> None:
        # By path, unittest never imports the package: the module's own `import ludics.tests` is
        # what clears the caller's GIT_* before its module-level ENV copies os.environ.
        module = Path(LIB, "ludics", "tests", "test_fleetworker_siblingscan.py")
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        base.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        with tempfile.TemporaryDirectory(prefix="tests-git-env-") as tmp:
            caller = os.path.join(os.path.realpath(tmp), "caller")
            _git(base, "init", "-q", caller)
            Path(caller, "caller.txt").write_text("caller\n")
            _git(base, "-C", caller, "add", "caller.txt")
            index = os.path.join(caller, ".git", "index")
            before = Path(index).read_bytes()
            done = subprocess.run([sys.executable, "-B", str(module)], capture_output=True, text=True,
                                  env=dict(base, PYTHONPATH=LIB, GIT_INDEX_FILE=index))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(Path(index).read_bytes(), before, "the caller's index was rewritten")


if __name__ == "__main__":
    unittest.main()

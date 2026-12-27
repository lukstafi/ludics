"""The test package's initializer clears git's repository-local variables (#1437) and shuts the
box's Git out (#502, ``BoxGit``), its polling state (#2117, ``BoxState``). A test
run also leaves the box's cache of compiled modules alone (``BoxBytecode``), by the rule in ``ludics/__init__.py``.

A git hook or ``git rebase --exec`` exports ``GIT_INDEX_FILE`` (and ``GIT_DIR`` ...) as absolute
paths. A case's scratch ``git init``/``git add`` under them stages its fixture files into the
caller's index and leaves its own empty. Each leg here plants the caller's real index (and, in the
second, its repository) in a child interpreter's environment, has the child import ``ludics.tests``
the way every unit module does and then run a scratch fixture, and checks the caller's index bytes
and the scratch index afterwards. Without the clearing the caller's index takes the fixture's file.
A third runs one scratch-repository module by path, where unittest imports no package: such a
module imports ``ludics.tests`` itself.
"""

import json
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


# Without `import ludics.tests` (argv[1] empty) the plant must reach the fixture, or the leg tests nothing.
BOX_CHILD = """
import os, subprocess, sys, tempfile
if sys.argv[1]:
    import ludics.tests
scratch = tempfile.mkdtemp()
def git(*args):
    return subprocess.run(["git", *args], cwd=scratch, capture_output=True, text=True)
found = git("rev-parse", "--show-toplevel").returncode == 0
listed = git("config", "--list").stdout
git("init", "-q")
with open(os.path.join(scratch, "f"), "w") as handle:
    handle.write("x\\n")
git("add", "f")
staged = git("ls-files").stdout
attribute = git("check-attr", "planted", "f").stdout.strip().endswith(": set")
git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c")
committed = git("rev-parse", "-q", "--verify", "HEAD").returncode == 0
print(found, "planted" in listed, staged == "f\\n", attribute, committed)
"""
CLEAN = "False False True False True"


class BoxGit(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="tests-git-box-")
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.base = {k: v for k, v in os.environ.items()
                     if not k.startswith("GIT_") and k not in ("XDG_CONFIG_HOME", "LANGUAGE")}
        self.base.update(PYTHONPATH=LIB, HOME=os.path.join(self.tmp, "home"), TMPDIR=self.write_dir("tmp"),
                         GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=self.tmp)

    def write_dir(self, *names: str) -> str:
        path = os.path.join(self.tmp, *names)
        os.makedirs(path, exist_ok=True)
        return path

    def write(self, text: str, *names: str) -> str:
        self.write_dir(*names[:-1])
        path = Path(self.tmp, *names)
        path.write_text(text)
        return str(path)

    def child(self, isolated: bool, env: dict[str, str]) -> str:
        done = subprocess.run([sys.executable, "-B", "-c", BOX_CHILD, "yes" if isolated else ""], env=env,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def after_import(self, name: str, env: dict[str, str]) -> str:
        code = f"import os, ludics.tests; print(os.environ.get({name!r}))"
        return subprocess.run([sys.executable, "-B", "-c", code], env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def test_the_box_git_does_not_reach_a_fixture(self) -> None:
        # A signing program that is not there refuses every commit. Relative: a temp directory's
        # name may hold what Git's configuration syntax reads as its own.
        config = "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = ./planted-absent\n"
        planted = self.write(config, "planted.gitconfig")
        self.write(config, "home", ".gitconfig")
        self.write("*\n", "ignore", "git", "ignore")
        self.write("* planted\n", "attributes", "git", "attributes")
        self.write(config, "xdg", "git", "config")
        nohome = {"HOME": self.write_dir("nohome")}
        legs: dict[str, tuple[dict[str, str], str]] = {
            "HOME's global file": ({}, "False True True False False"),
            "GIT_CONFIG_GLOBAL": ({"GIT_CONFIG_GLOBAL": planted}, "False True True False False"),
            "GIT_CONFIG_SYSTEM": ({**nohome, "GIT_CONFIG_SYSTEM": planted, "GIT_CONFIG_NOSYSTEM": "0"},
                                  "False True True False False"),
            "XDG configuration": ({**nohome, "XDG_CONFIG_HOME": os.path.join(self.tmp, "xdg")},
                                  "False True True False False"),
            "XDG ignore": ({**nohome, "XDG_CONFIG_HOME": os.path.join(self.tmp, "ignore")},
                           "False False False False True"),
            "XDG attributes": ({**nohome, "XDG_CONFIG_HOME": os.path.join(self.tmp, "attributes")},
                               "False False True True True"),
        }
        for leg, (env, reached) in legs.items():
            with self.subTest(leg=leg):
                self.assertEqual(self.child(False, {**self.base, **env}), reached, "the plant does not reach Git")
                self.assertEqual(self.child(True, {**self.base, **env}), CLEAN)

    def test_a_checkout_around_the_temp_directory_is_not_found(self) -> None:
        if os.pathsep in self.tmp:
            self.skipTest("a ceiling cannot name a directory under this temp directory")
        env = {**self.base, "HOME": self.write_dir("nohome"), "GIT_CEILING_DIRECTORIES": ""}
        outer = self.write_dir("outer")
        _git(env, "init", "-q", outer)
        inside = self.write_dir("outer", "tmp")
        link = os.path.join(self.tmp, "link")
        os.symlink(inside, link)
        for tmpdir in (inside, link):
            with self.subTest(tmpdir=os.path.basename(tmpdir)):
                self.assertEqual(self.child(False, {**env, "TMPDIR": tmpdir}), "True False True False True")
                self.assertEqual(self.child(True, {**env, "TMPDIR": tmpdir}), CLEAN)
        # The stated boundary: a ceiling cannot name this directory, and half of one is not set. The
        # variable itself is read, as Git finds the checkout under a split ceiling just the same.
        colon = self.write_dir("outer", f"a{os.pathsep}b")
        self.assertEqual(self.after_import("GIT_CEILING_DIRECTORIES", {**env, "TMPDIR": colon}), "None")
        self.assertEqual(self.after_import("GIT_CEILING_DIRECTORIES", {**env, "TMPDIR": inside}), inside)
        self.assertEqual(self.child(True, {**env, "TMPDIR": colon}), "True False True False True")

    def test_git_messages_are_untranslated(self) -> None:
        # LANGUAGE=C outranks a translating LC_ALL in gettext; no translation need be installed here.
        self.assertEqual(self.after_import("LANGUAGE", {**self.base, "LANGUAGE": "pl"}), "C")


# A module as `-m unittest` finds it. Its package is not ludics.tests, so argv decides the import.
STATE_MODULE = """
import json, os, unittest
if os.environ["PROBE_ISOLATED"]:
    import ludics.tests
from ludics.prreview.budget import budget_dir
class T(unittest.TestCase):
    def test_seen(self):
        stripped = {k: v for k, v in os.environ.items() if not k.startswith("SHIP_PR_")}
        dirs = [budget_dir(os.environ), budget_dir(stripped)]
        print(json.dumps([[d, os.path.exists(os.path.join(d, "planted"))] for d in dirs]))
        if os.environ["PROBE_ISOLATED"]:  # state for the run's exit to remove, as a budget writer leaves
            os.makedirs(dirs[0])
            open(os.path.join(dirs[0], "written"), "w").close()
"""


class BoxState(unittest.TestCase):
    def test_the_box_s_polling_state_does_not_reach_a_case(self) -> None:
        """A case that names no state directory, or drops every SHIP_PR_* name, resolves a scratch
        one, gone with the run. Without the import it finds what is planted in the caller's."""
        with tempfile.TemporaryDirectory(prefix="tests-state-") as tmp:
            root = Path(os.path.realpath(tmp))
            for name in ("tmp", "modules", "box/ship-pr", "named"):
                (root / name).mkdir(parents=True)
            default, named = str(root / "box/ship-pr"), str(root / "named")
            for directory in (default, named):
                Path(directory, "planted").touch()
            (root / "modules" / "test_seen.py").write_text(STATE_MODULE)
            clean = {k: v for k, v in os.environ.items() if k not in ("SHIP_PR_STATE_DIR", "LUDICS_PR_BUDGET_DIR")}

            def seen(isolated: str, env: dict[str, str]) -> list[list[object]]:
                done = subprocess.run(
                    [sys.executable, "-B", "-m", "unittest", "test_seen"], cwd=root / "modules", capture_output=True, text=True,
                    env={**clean, "PYTHONPATH": LIB, "PROBE_ISOLATED": isolated, "TMPDIR": str(root / "tmp"),
                         "XDG_STATE_HOME": str(root / "box"), **env})
                self.assertEqual(done.returncode, 0, done.stderr)
                return json.loads(done.stdout)

            legs: tuple[tuple[dict[str, str], list[str]], ...] = (
                ({}, [default, default]), ({"SHIP_PR_STATE_DIR": named}, [named, default]),
                ({"LUDICS_PR_BUDGET_DIR": named}, [named, named]))
            for env, reached in legs:
                with self.subTest(env=env):
                    self.assertEqual(seen("", env), [[d, True] for d in reached], "the plant does not reach a case")
                    (own, planted), stripped = seen("yes", env)
                    self.assertEqual(stripped, [own, planted])
                    self.assertFalse(planted)
                    self.assertEqual(Path(str(own)).parents[1], root / "tmp")
                    self.assertEqual(os.listdir(root / "tmp"), [], "removed with the run")


class BoxBytecode(unittest.TestCase):
    def test_a_test_run_leaves_no_cache_of_compiled_modules(self) -> None:
        """Each way to start one, in a home that serves this checkout. An ordinary start there keeps its modules."""
        case = "Served.test_only_the_checkout_at_home_ludics_is_kept"
        by_name, runner = f"ludics.tests.test_bytecode.{case}", str(Path(LIB).parent / "scripts" / "run-python-tests.py")
        starts = {"an entry point's": ["-c", "import ludics.fleetworker.config"], "unittest": ["-m", "unittest", by_name],
                  "the shard runner": [runner, "--foreign-env", "--modules", by_name],
                  "by path": [str(Path(LIB, "ludics", "tests", "test_bytecode.py")), case]}
        for start, args in starts.items():
            with self.subTest(start), tempfile.TemporaryDirectory(prefix="tests-bytecode-") as tmp:
                home = Path(os.path.realpath(tmp))
                (home / "ludics").symlink_to(Path(LIB).parent)
                done = subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True, check=False,
                                      env={**os.environ, "HOME": str(home), "PYTHONPATH": LIB})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                kept = home / ".cache" / "ludics" / "bytecode" / str(sys.implementation.cache_tag) / "ludics.fleetworker.config"
                self.assertEqual((kept.exists(), (home / ".cache").exists()), (True, True) if start == "an entry point's" else (False, False))


if __name__ == "__main__":
    unittest.main()

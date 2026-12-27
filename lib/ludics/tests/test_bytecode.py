"""ludics.bytecode: the served checkout's compiled modules, kept in the user's cache (#2225).

Each case starts Python as scripts/py does on a package of this checkout's ``__init__.py`` and ``bytecode.py``
and one small module, standing at ``~/ludics`` of a scratch home. The same start with another home, which
has no ``ludics``, is the start without a cache that the outputs are compared with. scripts/test-py.sh runs
scripts/py itself over a whole served checkout.
"""

import ast
import marshal
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
from collections.abc import Callable
from pathlib import Path
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import bytecode

PACKAGE = Path(bytecode.__file__).parent
SAYS = 'print("one")\n'


class Served(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="bytecode.")
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.home, self.other = self.top / "home", self.top / "other"
        self.package = self.home / "ludics" / "lib" / "ludics"
        self.package.mkdir(parents=True)
        self.other.mkdir()
        for name in ("__init__.py", "bytecode.py"):
            shutil.copy(PACKAGE / name, self.package)
        self.module = self.package / "probe.py"
        self.module.write_text(SAYS)
        self.cache = self.home / ".cache" / "ludics" / "bytecode" / str(sys.implementation.cache_tag)
        self.kept = self.cache / "ludics.probe"

    def command(self) -> list[str]:
        return [sys.executable, "-B", "-X", "utf8", "-P", "-m", "ludics.probe"]

    def env(self, home: Path) -> dict[str, str]:
        """The caller's, its Python settings too: they are in the seal, and this process seals and reads files."""
        return {**os.environ, "HOME": str(home), "PYTHONPATH": str(self.package.parent)}

    def start(self, home: Path | None = None, before: Callable[[], None] | None = None,
              extra: dict[str, str] | None = None) -> tuple[int, str, str]:
        done = subprocess.run(self.command(), env=self.env(home or self.home) | (extra or {}), capture_output=True, text=True,
                              check=False, timeout=60, preexec_fn=before)
        return done.returncode, done.stdout, done.stderr

    def expect(self, says: str = "one") -> None:
        self.assertEqual(self.start(), (0, says + "\n", ""))

    def make_cache(self) -> None:
        for level in (*reversed(self.cache.parents[:3]), self.cache):  # each 0700, whatever the umask
            level.mkdir(mode=0o700, exist_ok=True)

    def plant(self, source: str, *, version: str = sys.version) -> None:
        """A kept file for the module as it stands, whose code says something else: only a start that
        reads the file says it."""
        body = marshal.dumps(compile(source, str(self.module), "exec"))
        with mock.patch.object(sys, "version", version):
            seal = bytecode.Store("").seal(str(self.module), self.module.read_bytes(), body)
        self.make_cache()
        self.kept.write_bytes(seal + body)
        self.kept.chmod(0o600)

    def test_a_second_start_reads_the_kept_file(self) -> None:
        self.expect()
        self.assertEqual([p.name for p in self.cache.iterdir()], ["ludics.probe"])
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.kept.stat().st_mode), 0o600)
        self.plant('print("kept")')
        self.expect("kept")

    def test_only_the_checkout_at_home_ludics_is_kept(self) -> None:
        self.assertEqual(self.start(self.other), (0, "one\n", ""))
        self.assertEqual(list(self.other.iterdir()), [])
        self.assertFalse((self.home / ".cache").exists())

    def test_an_edit_of_the_same_size_and_time_runs_the_new_source(self) -> None:
        self.expect()
        before = self.module.stat()
        self.module.write_text(SAYS.replace("one", "two"))
        os.utime(self.module, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = self.module.stat()
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.expect("two")
        self.expect("two")

    def test_a_damaged_file_is_compiled_again_and_replaced(self) -> None:
        self.expect()
        whole = self.kept.read_bytes()
        middle = len(whole) // 2
        for name, data in {
            "empty": b"", "half a seal": whole[:4], "a seal alone": whole[:bytecode.SEAL], "cut short": whole[:-1],
            "cut in half": whole[:middle], "one byte changed": whole[:middle] + bytes([whole[middle] ^ 1]) + whole[middle + 1:],
            "zeros": bytes(len(whole)), "longer": whole + b"x",
        }.items():
            with self.subTest(name):
                self.kept.write_bytes(data)
                self.expect()
                self.assertEqual(self.kept.read_bytes(), whole)

    def test_no_more_than_the_limit_of_a_file_is_read(self) -> None:
        self.plant('print("kept")')
        store, source = bytecode.Store(str(self.cache)), self.module.read_bytes()
        size = self.kept.stat().st_size
        for limit, read in ((size, True), (size - 1, False)):
            with self.subTest(limit - size), mock.patch.object(bytecode, "LIMIT", limit):
                self.assertEqual(store.load("ludics.probe", str(self.module), source) is not None, read)

    @unittest.skipUnless(sys.platform == "linux", "only Linux bounds the address space")
    def test_a_file_larger_than_memory_starts_as_before(self) -> None:
        def bounded() -> None:
            import resource

            resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))

        self.expect()
        os.truncate(self.kept, 8 << 30)  # sparse
        self.assertEqual(self.start(before=bounded), (0, "one\n", ""))
        self.assertLess(self.kept.stat().st_size, 10000)

    def test_a_file_of_another_python_is_not_run(self) -> None:
        self.plant('print("kept")', version="3.99.0 (another build)")
        self.expect()
        self.plant('print("kept")')
        self.expect("kept")

    @unittest.skipIf(os.geteuid() == 0, "root writes to a read-only directory")
    def test_a_read_only_home_or_cache_starts_as_before(self) -> None:
        self.home.chmod(0o500)
        self.addCleanup(self.home.chmod, 0o700)
        self.expect()
        self.assertFalse((self.home / ".cache").exists())
        self.home.chmod(0o700)
        self.plant('print("kept")')
        self.cache.chmod(0o500)
        self.addCleanup(self.cache.chmod, 0o700)
        self.expect("kept")  # still read
        self.module.write_text(SAYS.replace("one", "two"))
        self.expect("two")

    def test_a_write_that_fails_part_way_starts_as_before_and_leaves_nothing(self) -> None:
        def full() -> None:  # as a full disk: the write itself fails, after the file was made
            import resource

            resource.setrlimit(resource.RLIMIT_FSIZE, (16, 16))

        self.assertEqual(self.start(before=full), (0, "one\n", ""))
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_a_cache_directory_others_can_write_or_that_is_no_directory_is_not_used(self) -> None:
        self.plant('print("kept")')
        for level in (self.cache, *self.cache.parents[:3]):
            for mode in (0o770, 0o702):
                with self.subTest(level.name, mode=oct(mode)):
                    level.chmod(mode)
                    self.expect()
            level.chmod(0o700)
            self.expect("kept")
            with self.subTest(level.name, at="a symlink"):
                moved = self.top / "moved"
                level.rename(moved)
                level.symlink_to(moved)
                self.expect()
                level.unlink()
                level.write_text("in the way")
                self.expect()
                self.assertEqual(level.read_text(), "in the way")
                level.unlink()
                moved.rename(level)

    def test_a_symlink_into_the_checkout_makes_nothing_there(self) -> None:
        (self.home / ".cache").mkdir(mode=0o700)
        (self.home / ".cache" / "ludics").symlink_to(self.home / "ludics")
        self.expect()
        self.assertEqual([p.name for p in (self.home / "ludics").iterdir()], ["lib"])

    def test_a_checkout_that_is_or_holds_the_cache_directory_gets_nothing_new(self) -> None:
        for place in (".cache", ".cache/ludics", ".cache/ludics/bytecode"):
            with self.subTest(place):
                home = self.top / place.replace("/", "-")
                clone = home / place
                clone.parent.mkdir(mode=0o700, parents=True)
                shutil.copytree(self.home / "ludics", clone)
                for level in (clone, *clone.parents):
                    if level == home:
                        break
                    level.chmod(0o700)
                (home / "ludics").symlink_to(clone)
                env = {**self.env(home), "PYTHONPATH": str(clone / "lib")}
                done = subprocess.run(self.command(), env=env, capture_output=True, text=True, check=False, timeout=60)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "one\n", ""))
                self.assertEqual([p.name for p in clone.iterdir()], ["lib"])

    def test_a_directory_or_file_of_another_user_is_not_used(self) -> None:
        self.plant('print("kept")')
        store, source = bytecode.Store(str(self.cache)), self.module.read_bytes()
        self.assertEqual(bytecode.directory(str(self.home)), str(self.cache))
        self.assertIsNotNone(store.load("ludics.probe", str(self.module), source))
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assertIsNone(bytecode.directory(str(self.home)))
            self.assertIsNone(store.load("ludics.probe", str(self.module), source))

    def test_what_stands_at_a_files_name_is_never_read_and_is_replaced_unless_a_directory(self) -> None:
        self.plant('print("kept")')
        planted = self.top / "planted"
        self.kept.rename(planted)

        def writable() -> None:
            shutil.copy(planted, self.kept)
            self.kept.chmod(0o620)

        for name, make in {"a symlink": lambda: self.kept.symlink_to(planted), "a FIFO": lambda: os.mkfifo(self.kept),
                           "a file others can write": writable}.items():
            with self.subTest(name):
                self.kept.unlink(missing_ok=True)
                make()
                self.expect()
                st = self.kept.lstat()
                self.assertTrue(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600)
        self.kept.unlink()
        self.kept.mkdir()
        self.expect()
        self.assertEqual([p.name for p in self.cache.iterdir()], ["ludics.probe"])

    def test_starts_at_once_all_run_and_leave_one_whole_file(self) -> None:
        self.module.write_text(SAYS + "x = [" + "'some text', " * 20000 + "]\n")
        for _ in range(3):
            running = [subprocess.Popen(self.command(), env=self.env(self.home), stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True) for _ in range(8)]
            self.assertEqual([(p.communicate(timeout=60)[0], p.returncode) for p in running], [("one\n", 0)] * 8)
            self.assertEqual([p.name for p in self.cache.iterdir()], ["ludics.probe"])
            self.assertIsNotNone(bytecode.Store(str(self.cache)).load(
                "ludics.probe", str(self.module), self.module.read_bytes()))
            self.kept.unlink()

    def test_a_name_left_by_a_killed_start_is_taken_over(self) -> None:
        self.make_cache()
        left, linked = self.cache / f"ludics.probe.{os.getpid()}", self.top / "linked"
        linked.write_bytes(b"left" * 10000)
        os.link(linked, left)
        store, source = bytecode.Store(str(self.cache)), self.module.read_bytes()
        store.save("ludics.probe", str(self.module), source, compile(source, str(self.module), "exec"))
        self.assertFalse(left.exists())
        self.assertEqual(linked.read_bytes(), b"left" * 10000)
        self.assertIsNotNone(store.load("ludics.probe", str(self.module), source))

    def test_a_failure_reads_the_same_from_a_kept_file(self) -> None:
        for name, source in {"a traceback": "def f():\n    return [][0]\n\n\nf()\n", "an exit": "raise SystemExit(7)\n"}.items():
            with self.subTest(name):
                self.module.write_text(source)
                without = self.start(self.other)
                self.assertNotEqual(without[0], 0)
                self.assertEqual((self.start(), self.start()), (without, without))

    def test_a_traceback_has_its_columns_as_this_start_is_set(self) -> None:
        self.module.write_text("def f():\n    return 1 + [][0] + 2\n\n\nf()\n")
        settings = {"on": {"PYTHONNODEBUGRANGES": ""}, "off": {"PYTHONNODEBUGRANGES": "1"}}
        without = {name: self.start(self.other, extra=extra) for name, extra in settings.items()}
        self.assertNotEqual(without["on"], without["off"])
        # Off first: Python drops the columns of a kept file as it loads one, and cannot make them.
        for name in ("off", "on", "on", "off", "off", "on"):
            self.assertEqual(self.start(extra=settings[name]), without[name], name)

    def test_the_package_compiles_with_no_warning(self) -> None:
        """What a kept file would keep from being printed again."""
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            for path in PACKAGE.rglob("*.py"):
                with self.subTest(path.relative_to(PACKAGE)):
                    compile(path.read_bytes(), str(path), "exec", dont_inherit=True)

    def test_the_package_itself_loads_under_python_3_9(self) -> None:
        """cache-misses.py's shim imports ludics.winargs with whatever python3 started it."""
        tree = ast.parse((PACKAGE / "__init__.py").read_text(), feature_version=(3, 9))
        for node in ast.walk(tree):
            self.assertFalse(isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr),
                             "X | Y between types is evaluated, and fails, before 3.10")
        shutil.copy(PACKAGE / "winargs.py", self.package)
        old = "/usr/bin/python3"  # a Mac's is 3.9
        if sys.platform == "darwin" and os.access(old, os.X_OK):
            done = subprocess.run([old, "-B", "-c", "import ludics.winargs; print('ran')"], env=self.env(self.home),
                                  capture_output=True, text=True, check=False, timeout=60)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "ran\n", ""))

    def test_a_module_that_does_not_compile_ends_the_start_with_the_same_error(self) -> None:
        self.module.write_text("def f(:\n")
        without, with_cache = self.start(self.other), self.start()
        error = [line for line in without[2].splitlines() if not line.startswith("  ")][-1]
        self.assertRegex(error, "^SyntaxError: ")
        self.assertEqual((with_cache[0], with_cache[2].splitlines()[-1]), (without[0], error))
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_a_program_a_module_runs_sees_the_same_environment_and_arguments(self) -> None:
        child = "import os; print(sorted((k, v) for k, v in os.environ.items() if k != 'HOME'))"
        self.module.write_text("import subprocess, sys\nprint(sys.orig_argv, flush=True)\n"
                               f"subprocess.run([sys.executable, '-c', {child!r}], check=True)\n")
        without = self.start(self.other)
        self.assertEqual(without[0], 0, without)
        self.assertEqual((self.start(), self.start()), (without, without))


if __name__ == "__main__":
    unittest.main()

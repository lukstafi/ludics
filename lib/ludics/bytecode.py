"""Keep the served checkout's compiled modules outside it, so a start does not compile them again (#2225).

``scripts/py`` runs Python with ``-B``, since a ``__pycache__`` in a served checkout makes that box's
preflights refuse (#585). ``ludics/__init__.py`` calls ``keep`` at every import of the package, and the
modules imported after it are then loaded from ``~/.cache/ludics/bytecode/<Python's cache tag>/``.

SCOPE. The checkout at ``~/ludics`` alone, on POSIX: every wave starts its commands there, and one file
for each module and Python minor version is all the cache can hold. A worktree, a clone elsewhere and
native Windows (Git Bash's interpreter) import as before. So does a process that has loaded ``unittest``
before the package, as every way to start the unit tests does: a test run neither reads nor writes the
cache, even where a change under test widens this scope. Boundary: a program a test starts is a start like
any other, so it is the test that gives it a scratch home. Only this interpreter is told: no variable, no
argument, so a program it runs and a reader of ``ps`` see what they saw. ``PYTHONDONTWRITEBYTECODE`` is
about ``__pycache__`` and does not stop it.

A FILE IS USED ONLY WHEN IT IS THIS SOURCE'S. It opens with a hash over the interpreter's version and the two
settings that change what it compiles (the optimization level, and whether code keeps its columns for a
traceback), the module's path, its source as read at this start, and the compiled code. So a stale file, one
cut short or garbled, and another build's are each a miss, with no modification time read: Python's own check
would take an edit within the second that keeps the size, and would end the start on a garbled file. No more
than ``LIMIT`` of a file is read, so one grown past any module's size is a miss too. The hash
finds accidents. Against another user stand the directories and the file, which must all belong to this
user and be writable by nobody else.

A MISS IS A START WITHOUT THE CACHE: the source is compiled, and nothing is printed whatever went wrong
with the cache. Two texts differ: the traceback of a module that does not compile names this loader too, and
a SyntaxWarning, of which the package has none, is printed by the start that compiles and by no later one.

DESTINATIONS (closed). Each directory from ``.cache`` down is made, 0700, when absent, and must be a real
directory as above: a symlink or anything else means no cache. Nor is there one, and nothing is made, when
the served checkout is the place itself or holds it, as when ``~/ludics`` links to a clone in the cache.
A module's file is written whole to a new file beside its name, named by this process's pid, and renamed
over it, so two starts that write at once each leave a whole file. What a killed start left under the
pid's name is unlinked first, never opened. The rename replaces a regular file, a symlink itself, a FIFO,
a socket or a device, and a read opens only a regular file. A directory in the way stays, and its module
is compiled at each start. After one failed write (a full disk, a read-only home) the start writes no more.
"""

import marshal
import os
import stat
import sys
from collections.abc import Sequence
from contextlib import suppress
from importlib.machinery import ModuleSpec, PathFinder, SourceFileLoader
from importlib.util import source_hash
from types import CodeType, ModuleType

SEAL = 8  # bytes of source_hash
LIMIT = 8 << 20  # bytes read of a file; the package's largest is under 1 MiB
CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def ours(st: os.stat_result) -> bool:
    return st.st_uid == os.geteuid() and not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def in_checkout(path: str) -> bool:
    """Is this path, which need not exist yet, the served checkout or below it? By device and inode, so
    that no link or spelling hides it."""
    checkout, path = os.stat(CHECKOUT), os.path.realpath(path)
    while True:
        with suppress(FileNotFoundError):
            if os.path.samestat(os.stat(path), checkout):
                return True
        above = os.path.dirname(path)
        if above == path:
            return False
        path = above


def directory(home: str) -> str | None:
    """The cache directory under this home, made if absent; None when it is not this user's alone."""
    parts = (".cache", "ludics", "bytecode", str(sys.implementation.cache_tag))
    if in_checkout(os.path.join(home, *parts)):
        return None
    path = home
    for part in parts:
        path = os.path.join(path, part)
        if not os.path.lexists(path):
            with suppress(FileExistsError):  # another start made it
                os.mkdir(path, 0o700)
        st = os.lstat(path)
        if not (stat.S_ISDIR(st.st_mode) and ours(st)):
            return None
    return path


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self.writes = True
        # Asked of the compiler: PYTHONNODEBUGRANGES and -X no_debug_ranges both turn them off.
        self.columns = any(p[2] is not None for p in compile("0", "", "eval").co_positions())

    def file(self, name: str) -> str:
        return os.path.join(self.path, name)

    def seal(self, path: str, source: bytes, body: bytes) -> bytes:
        made_for = f"{sys.version}\0{sys.flags.optimize}\0{self.columns}\0{path}\0{len(source)}\0"
        return source_hash(made_for.encode("utf-8", "surrogateescape") + source + body)

    def load(self, name: str, path: str, source: bytes) -> CodeType | None:
        try:
            fd = os.open(self.file(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with open(fd, "rb") as f:
                st = os.fstat(fd)
                # One byte past the size: a file growing now fails the seal, as one cut at the limit does.
                data = f.read(min(st.st_size + 1, LIMIT)) if stat.S_ISREG(st.st_mode) and ours(st) else b""
        except OSError:
            return None
        body = data[SEAL:]
        return marshal.loads(body) if body and data[:SEAL] == self.seal(path, source, body) else None

    def save(self, name: str, path: str, source: bytes, code: CodeType) -> None:
        if not self.writes:
            return
        body = marshal.dumps(code)
        new = f"{self.file(name)}.{os.getpid()}"
        try:
            with suppress(FileNotFoundError):  # a start killed below leaves it
                os.unlink(new)
            fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with open(fd, "wb") as f:
                    f.write(self.seal(path, source, body) + body)
                os.replace(new, self.file(name))
            except OSError:
                os.unlink(new)
                raise
        except OSError:
            self.writes = False


class Loader(SourceFileLoader):
    def __init__(self, fullname: str, path: str, store: Store) -> None:
        super().__init__(fullname, path)
        self.store = store

    def get_code(self, fullname: str) -> CodeType | None:
        path = self.get_filename(fullname)
        source = self.get_data(path)
        code = self.store.load(fullname, path, source)
        if code is None:
            code = self.source_to_code(source, path)
            self.store.save(fullname, path, source, code)
        return code


class Finder:
    """The path finder's answer for a module of the package, with the loader above in it."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def find_spec(self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None) -> ModuleSpec | None:
        if not fullname.startswith("ludics."):
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is not None and type(spec.loader) is SourceFileLoader:
            spec.loader = Loader(fullname, spec.loader.path, self.store)
        return spec


def keep(home: str) -> None:
    try:
        path = directory(home)
    except OSError:
        return
    if path is not None:
        sys.meta_path.insert(0, Finder(Store(path)))

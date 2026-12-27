"""Keep the served checkout's compiled modules outside it, so a start does not compile them again (#2225).

``scripts/py`` runs Python with ``-B``, since a ``__pycache__`` in a served checkout makes that box's
preflights refuse (#585). ``ludics/__init__.py`` calls ``keep`` at every import of the package, and the
modules imported after it are then loaded from ``~/.cache/ludics/bytecode/<Python's cache tag>/``.

SCOPE. The checkout at ``~/ludics`` alone, on POSIX: every wave starts its commands there, and one file
for each module and Python minor version is all the cache can hold. A worktree, a clone elsewhere and
native Windows (Git Bash's interpreter) import as before. Only this interpreter is told: no variable, no
argument, so a program it runs and a reader of ``ps`` see what they saw. ``PYTHONDONTWRITEBYTECODE`` is
about ``__pycache__`` and does not stop it.

A FILE IS USED ONLY WHEN IT IS THIS SOURCE'S. It opens with a hash over the interpreter's version, the
module's path, its source as read at this start, and the compiled code. So a stale file, one cut short or
garbled, and another build's are each a miss, with no modification time read: Python's own check would
take an edit within the second that keeps the size, and would end the start on a garbled file. The hash
finds accidents. Against another user stand the directory and the file, which must both belong to this
user and be writable by nobody else.

A MISS IS A START WITHOUT THE CACHE: the source is compiled, and nothing is printed whatever went wrong
with the cache. One text differs: the traceback of a module that does not compile names this loader too.

DESTINATIONS (closed). A directory of the path that is absent is made, 0700. The last one must be a real
directory as above; a symlink there, or anything else, means no cache. A module's file is written whole
beside its name, under this process's pid, and renamed over it, so two starts that write at once each
leave a whole file. The rename replaces a regular file, a symlink itself, a FIFO, a socket or a device,
and a read opens only a regular file. A directory in the way stays, and its module is compiled at each
start. After one failed write (a full disk, a read-only home) the start writes no more.
"""

import marshal
import os
import stat
import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec, PathFinder, SourceFileLoader
from importlib.util import source_hash
from types import CodeType, ModuleType

SEAL = 8  # bytes of source_hash


def ours(st: os.stat_result) -> bool:
    return st.st_uid == os.geteuid() and not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def directory(home: str) -> str | None:
    """The cache directory under this home, made if absent; None when it is not this user's alone."""
    path = home
    for part in (".cache", "ludics", "bytecode", str(sys.implementation.cache_tag)):
        path = os.path.join(path, part)
        if not os.path.lexists(path):
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass  # another start made it
    st = os.lstat(path)
    return path if stat.S_ISDIR(st.st_mode) and ours(st) else None


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self.writes = True

    def file(self, name: str) -> str:
        return os.path.join(self.path, name)

    def seal(self, path: str, source: bytes, body: bytes) -> bytes:
        made_for = f"{sys.version}\0{sys.flags.optimize}\0{path}\0{len(source)}\0"
        return source_hash(made_for.encode("utf-8", "surrogateescape") + source + body)

    def load(self, name: str, path: str, source: bytes) -> CodeType | None:
        try:
            fd = os.open(self.file(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with open(fd, "rb") as f:
                st = os.fstat(fd)
                data = f.read() if stat.S_ISREG(st.st_mode) and ours(st) else b""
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
            # Not O_EXCL: a start killed here leaves this name, and a later one with its pid takes it over.
            fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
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

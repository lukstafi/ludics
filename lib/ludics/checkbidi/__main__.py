"""``scripts/py -m ludics.checkbidi [--root DIR | [--] file...]``: CLI for check-bidi-controls.sh."""

import os
import shlex
import stat
import subprocess
import sys
from dataclasses import dataclass
from typing import assert_never

from ludics import cli, proc
from ludics.checkbidi.scanner import REFUSED, WARNED, Hit, SweepResult, scan_bytes

PROG = "check-bidi-controls.sh"
HERE_ENV = "LUDICS_CHECK_BIDI_HERE"
USAGE = (
    "Usage: check-bidi-controls.sh [--root DIR]\n"
    "       check-bidi-controls.sh [--] <file>...\n"
    "       check-bidi-controls.sh -h | --help\n"
    "\n"
    "Refuse literal Trojan Source bidi controls (U+202A-U+202E, U+2066-U+2069) and warn on\n"
    "literal U+FFFD in tracked UTF-8 text files (or explicit file paths).\n"
    "Exit: 0 clean (including U+FFFD warnings only), 1 refused code point found, 2 usage/IO error."
)


@dataclass(frozen=True)
class Help:
    pass


@dataclass(frozen=True)
class Sweep:
    root: str  # empty: this checkout


@dataclass(frozen=True)
class Files:
    paths: tuple[str, ...]


type Mode = Help | Sweep | Files


def parse(argv: list[str]) -> Mode:
    root = ""
    paths: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            paths.extend(argv[i + 1 :])
            break
        if arg in ("-h", "--help"):
            if i == 0 and len(argv) == 1:
                return Help()
            raise cli.Exit(2, USAGE, raw=True)
        if arg == "--root":
            if i + 1 >= len(argv) or not argv[i + 1]:
                raise cli.Exit(2, "--root needs a directory")
            if root:
                raise cli.Exit(2, "--root may be given only once")
            root = argv[i + 1]
            i += 2
            continue
        if arg.startswith("-"):
            raise cli.Exit(2, f"unknown option: {shlex.quote(arg)}")
        paths.append(arg)
        i += 1
    if root and paths:
        raise cli.Exit(2, "--root cannot be combined with explicit file paths")
    if paths:
        return Files(tuple(paths))
    return Sweep(root)


def this_checkout() -> str:
    here = os.environ.get(HERE_ENV, "")
    if here:
        return os.path.realpath(os.path.join(here, ".."))
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.realpath(os.path.dirname(os.path.dirname(os.path.dirname(here))))


_GIT_STRIP_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
)


def _git_env() -> dict[str, str]:
    """Strip repo-overriding git env vars so ``git -C <root>`` always judges ``<root>``."""
    return {k: v for k, v in os.environ.items() if k not in _GIT_STRIP_ENV}


def resolve_git_root(given: str) -> str:
    if not os.path.isdir(given):
        raise cli.Exit(2, f"no such directory: {shlex.quote(given)}")
    real = os.path.realpath(given)
    done = proc.run_tool(
        "git", ["-C", real, "rev-parse", "--show-toplevel"], env=_git_env(), stdin=subprocess.DEVNULL
    )
    if done.rc != 0:
        detail = done.stderr.strip() or f"git exited {done.rc}"
        raise cli.Exit(2, f"not the root of a git work tree: {shlex.quote(given)} ({detail})")
    toplevel = done.stdout.rstrip("\r\n")
    if not toplevel or os.path.realpath(toplevel) != real:
        raise cli.Exit(2, f"not the root of a git work tree: {shlex.quote(given)}")
    return real


def tracked_paths(root: str) -> list[str]:
    done = proc.run_tool("git", ["-C", root, "ls-files", "-z"], env=_git_env(), stdin=subprocess.DEVNULL)
    if done.rc != 0:
        detail = done.stderr.strip() or f"git exited {done.rc}"
        raise cli.Exit(2, f"git ls-files failed under {shlex.quote(root)}: {detail}")
    seen: set[str] = set()
    out: list[str] = []
    for rel in done.stdout.split("\0"):
        if not rel or rel in seen:
            continue
        seen.add(rel)
        out.append(rel)
    return out


def read_file_bytes(disk_path: str, display: str) -> bytes:
    try:
        with open(disk_path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise cli.Exit(2, f"cannot read {format_path(display)}: {exc.strerror or exc}") from None


def _regular_tracked_path(root: str, rel: str, dir_cache: dict[str, bool]) -> str | None:
    """Return disk path if every parent of ``rel`` under ``root`` is a real directory and the
    leaf is a regular file (never following symlinks); return None when absent or non-regular."""
    parts = rel.split("/")
    cur = root
    prefix = ""
    for part in parts[:-1]:
        prefix = f"{prefix}/{part}" if prefix else part
        cur = os.path.join(cur, part)
        ok = dir_cache.get(prefix)
        if ok is None:
            try:
                st = os.lstat(cur)
                ok = stat.S_ISDIR(st.st_mode)
            except (FileNotFoundError, NotADirectoryError):
                ok = False
            except OSError as exc:
                raise cli.Exit(2, f"cannot stat {format_path(rel)}: {exc.strerror or exc}") from None
            dir_cache[prefix] = ok
        if not ok:
            return None
    full = os.path.join(cur, parts[-1])
    try:
        st = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise cli.Exit(2, f"cannot stat {format_path(rel)}: {exc.strerror or exc}") from None
    if not stat.S_ISREG(st.st_mode):
        return None
    return full


def sweep_repo(root: str) -> SweepResult:
    rel_paths = tracked_paths(root)
    if not rel_paths:
        raise cli.Exit(2, f"no tracked files under {shlex.quote(root)}")
    scanned = 0
    skipped_binary = 0
    skipped_nonregular = 0
    refused: list[Hit] = []
    warnings: list[Hit] = []
    dir_cache: dict[str, bool] = {}
    for rel in rel_paths:
        full = _regular_tracked_path(root, rel, dir_cache)
        if full is None:
            skipped_nonregular += 1
            continue
        data = read_file_bytes(full, rel)
        res = scan_bytes(rel, data)
        if res.binary:
            skipped_binary += 1
            continue
        scanned += 1
        for hit in res.hits:
            if hit.severity == "refused":
                refused.append(hit)
            else:
                warnings.append(hit)
    if scanned == 0 and skipped_binary == 0:
        raise cli.Exit(2, f"no readable regular tracked files under {shlex.quote(root)}")
    return SweepResult(
        scanned=scanned,
        skipped_binary=skipped_binary,
        skipped_nonregular=skipped_nonregular,
        refused=tuple(refused),
        warnings=tuple(warnings),
    )


def display_for_explicit(path: str, checkout_root: str) -> str:
    real = os.path.realpath(path)
    prefix = checkout_root + os.sep
    if real.startswith(prefix):
        return os.path.relpath(real, checkout_root).replace(os.sep, "/")
    return path


def sweep_files(paths: tuple[str, ...], checkout_root: str) -> SweepResult:
    scanned = 0
    skipped_binary = 0
    refused: list[Hit] = []
    warnings: list[Hit] = []
    for path in paths:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            raise cli.Exit(2, f"no such file: {format_path(path)}") from None
        except OSError as exc:
            raise cli.Exit(2, f"cannot stat {format_path(path)}: {exc.strerror or exc}") from None
        if not stat.S_ISREG(st.st_mode):
            raise cli.Exit(2, f"not a regular file: {format_path(path)}")
        display = display_for_explicit(path, checkout_root)
        data = read_file_bytes(path, display)
        res = scan_bytes(display, data)
        if res.binary:
            skipped_binary += 1
            continue
        scanned += 1
        for hit in res.hits:
            if hit.severity == "refused":
                refused.append(hit)
            else:
                warnings.append(hit)
    return SweepResult(
        scanned=scanned,
        skipped_binary=skipped_binary,
        skipped_nonregular=0,
        refused=tuple(refused),
        warnings=tuple(warnings),
    )


def format_path(path: str) -> str:
    cleaned = "".join(
        f"\\u{ord(ch):04x}" if (ord(ch) in REFUSED or ord(ch) in WARNED or ch in "\r\n") else ch
        for ch in path
    )
    return shlex.quote(cleaned)


def gh_escape_property(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def gh_escape_data(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def format_hit(hit: Hit, *, actions: bool) -> str:
    loc = f"{format_path(hit.path)}:{hit.line}:{hit.col}"
    code = f"U+{hit.codepoint:04X}"
    if hit.severity == "refused":
        detail = f"{loc}: refused literal {code} ({hit.name})"
        if actions:
            return f"::error file={gh_escape_property(hit.path)},line={hit.line},col={hit.col}::{gh_escape_data(detail)}"
        return f"{PROG}: {detail}"
    detail = f"{loc}: warning: literal {code} ({hit.name})"
    if actions:
        return f"::warning file={gh_escape_property(hit.path)},line={hit.line},col={hit.col}::{gh_escape_data(detail)}"
    return f"{PROG}: {detail}"


def emit_report(result: SweepResult, *, actions: bool) -> int:
    for hit in result.refused:
        cli.say(format_hit(hit, actions=actions))
    for hit in result.warnings:
        cli.say(format_hit(hit, actions=actions))
    if result.refused:
        cli.note(
            PROG,
            f"refused ({len(result.refused)} refused, {len(result.warnings)} warning(s), "
            f"{result.scanned} text file(s) scanned, {result.skipped_binary} binary skipped)",
        )
        return 1
    cli.say(
        f"{PROG}: clean ({result.scanned} text file(s) scanned, "
        f"{result.skipped_binary} binary skipped, {len(result.warnings)} warning(s))"
    )
    return 0


def run(argv: list[str]) -> int:
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    match parse(argv):
        case Help():
            cli.say(USAGE)
            return 0
        case Sweep(given):
            root = resolve_git_root(given or this_checkout())
            return emit_report(sweep_repo(root), actions=actions)
        case Files(paths):
            return emit_report(sweep_files(paths, this_checkout()), actions=actions)
        case _ as unreachable:
            assert_never(unreachable)


def main() -> int:
    return cli.main(PROG, run)


if __name__ == "__main__":
    sys.exit(main())

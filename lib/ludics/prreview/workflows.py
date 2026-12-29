"""The paths-ignore recognition: can any workflow of this repository still create a run for a PR head?

Ported from pr-review.sh's ``head_within_paths_ignore`` (ludics-lite#176) and the helpers it shares
with ``base``: the narrow workflow-YAML readers (``WORKFLOW_YAML_FILTER``, ``WORKFLOW_KEYS``, awk
state machines in the shell), the glob translation, the per-commit first-parent walk, the
workflow-directory inventory and the provider sample. The shell's comments above each of those
carry the review history (eleven rounds); every refusal there is a refusal here, in the same order,
because a refusal costs the run-creation grace and a guess settles an absence a run is about to
contradict.

WHAT THE BASE GAINED (ludics#552). A ``pull_request`` run reads its workflow file from the PR's merge
commit, and ``range_files`` refuses a head that changed any workflow file since the merge base, so for
every other head that file is the base's copy. GitHub starts no run when the base alone moves, so a
workflow the base added or changed after the head's last event never ran on it. ``base_copy_reach`` reads
such a copy, as "none" (it starts nothing for this head), "runs" (merging the base in, or reopening the PR,
starts it) or "unread". Closed lists:
* "none": every event is one of ``BASE_INERT_EVENTS``, or a ``pull_request`` whose ``paths:`` as
  ``positive_paths`` reads it match no changed path, or whose ``paths-ignore:`` as ``workflow_filter`` reads
  it covers them all. The inert ones start nothing here from the base's copy: GitHub reads the workflow
  files present at the event's own commit
  (https://docs.github.com/en/actions/concepts/workflows-and-actions/workflows), which for a push or a
  dispatch is the pushed or chosen ref's, and for a schedule the default branch's.
* "runs": a ``pull_request`` with no key but such a filter, read, and not excluding the head.
* "unread", taken as covering: anything else -- ``branches:``, ``types:``, any other event, any filter
  outside workflow_yaml.py's closed lists.
``Gained`` is what a gate asks about a head: the refusal names both covering kinds.

BOUNDARY. A gain is a difference from the merge base, and when it reached the base is not read. So the
base's copy settles nothing inside the run-creation grace, where a run of an older copy may still be on its
way; and a gain older than the head's last push, whose run is overdue instead, is named like any other: what
gets a run is the same. Not a gain: a workflow the base DELETED, and any gain under a head that itself
changed a workflow file. A workflow that ran for the pull request on this head is evidence, not a gain,
though the base has changed it since.

Every gh call is the shell's, argument for argument (``--jq`` filters included), and its output is
read the way the shell read it (see ``shtext``). The two YAML readers were checked against the
shell's awk programs on 6,000 generated workflow texts, each read four ways: identical answers.

COMMIT FILE-LIST CACHE (ludics#1948). A commit's changed file list and its first parent are
immutable, so ``commit_files`` caches valid API answers (WIDE AND EMPTY COMMITS, a full first-parent SHA)
under the ship-pr state directory
(``session.budget.dir`` when non-empty) at ``commit-files/<sha[:2]>/<sha>.json``, keyed by full
40-char lowercase hex commit SHA, with no expiry. Only valid JSON objects
``{"v": 3, "sha": "<sha>", "parent": "<sha>", "files": ["..."], "sha256": "<hex>"}`` (0 < len < 6000,
each entry a non-empty string with no NUL/CR/LF/TAB, no duplicate keys, and ``sha256`` matching the
SHA-256 of canonical ``[v, sha, parent, files]``) are trusted; any other content, truncation, checksum
mismatch, or read error is treated as absent and re-read from GitHub. So is an entry of another version,
which a checkout of another age wrote: version 1 has no parent, and version 2 was written without a
check that the list was whole (WIDE AND EMPTY COMMITS). Cache failures never change a verdict. ``MAX_CACHED_PATHS`` fits the longest list
accepted, with both names of every rename. An entry past ``MAX_COMMIT_CACHE_BYTES`` (such a list at
some 170 bytes a name) is not written, and each process reads that commit again.

LONG RANGES (ludics#1950). A merge-commit repository adds several commits per first-parent step, so
the range's total says little about the proof's cost. ``range_files`` asks for one compare page: a
range it lists whole is walked on its rows, any other on each commit's own first parent.
``ignore_max_commits`` bounds the commit reads one walk sends to GitHub, each page of a wide commit's list
counted as one (a commit begun is read whole); a cached commit costs none, nor does one this process has
read, so a walk the cap or a failed read stopped goes further the next time. Reaching the judged commit
by first parents is what proves the range; the cap only stops the proof, and says so.

GitHub runs a workflow for a push of more than 1000 commits whatever its path filter says, and such a
run may not be listed yet, so a range of more than 1000 is refused: a shorter one holds no such push.
Boundary: the branch's history was not rewritten inside the range, and every push started on its
first-parent chain. ``behind_by`` refuses a rewrite that dropped the judged commit; one that kept it,
or a push that fast-forwarded the branch from a merge's second parent, is not seen.

WIDE AND EMPTY COMMITS (ludics#2037). A commit with ``MAX_COMMIT_FILES`` listed files or more stops the
proof, and so does one with none, which gives a filter nothing to be compared with. Either refusal names
the commit. The bound is GitHub's: its path filter reads the first 3,000 files of a diff
(https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#git-diff-comparisons)
and its commit endpoint lists no more, with nothing to mark a list cut there. So 2,999 files are a whole
list and 3,000 may not be. The maintainer decided to accept every whole one (ludics#2111).

A shorter list is whole only when its pages show it, since a read that lost its further pages looks like
a narrower commit. Every page but the last holds ``COMMIT_PAGE`` files and the last one fewer; after a
full last page the next is asked for, and must list none. Any other list is a failed read, which proves
nothing and may be asked again. A commit of n files costs n // 100 + 1 requests, 30 at most.

DESTINATION-KIND BOUNDARY (closed list) for ``commit-files/<sha[:2]>/<sha>.json``:
  - absent path: creates real ``commit-files`` and ``<sha[:2]>`` directories (refusing symlinked
    cache subdirectories via ``lstat``) and atomically renames a sibling temp file into place
    (``tempfile.mkstemp`` + ``os.replace``).
  - regular file: read via ``lstat`` + ``O_NOFOLLOW``/``O_NONBLOCK`` + ``fstat`` (capped at
    ``MAX_COMMIT_CACHE_BYTES``), and atomically replaced on write via temp file + ``os.replace``
    (healing corrupt regular files and keeping concurrent writers whole).
  - symlink, directory, FIFO, device, socket, descriptor path, or any other non-regular entry:
    treated as absent without opening on read, and left untouched (not replaced) on write.
The instant between ``lstat`` and ``os.replace`` on write is not closed; ``os.replace`` replaces
only the directory entry and never opens or follows the destination.
"""

import contextlib
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Literal, NamedTuple, cast

from ludics.prreview.core import GhOk, GhSession, GhUnanswered, shell_quote
from ludics.prreview.knobs import ENV_IGNORE_MAX_COMMITS, IGNORE_MAX_COMMITS
from ludics.prreview.workflow_yaml import (
    UnsupportedPaths, glob_ere, paths_ignore_covers, paths_miss, positive_paths, workflow_filter, workflow_keys,
)
from ludics.prreview.shtext import (
    after_line,
    count_nonempty,
    encode_ref,
    head_line,
    is_digits,
    nonempty_lines,
    tab_fields,
)

CONTENTS_DIR_CAP_DEFAULT = 1000
IGNORE_MAX_COMMITS_DEFAULT = IGNORE_MAX_COMMITS
WORKFLOW_DIR = ".github/workflows/"
# Ends each refusal over a changed workflow file: a run after the change starts a range without it.
CLEARED_BY = "the proven workflow's next push run, or a full manual run of it, clears this"
HEAD_INERT_EVENTS = ("workflow_call", "merge_group")
# Inert in the base's copy alone (WHAT THE BASE GAINED); in the head's own, a push or a dispatch runs it.
BASE_INERT_EVENTS = (*HEAD_INERT_EVENTS, "push", "schedule", "workflow_dispatch")
# The rows ``range_files`` asks a compare for. GitHub serves them though it documents 100; a shorter
# page costs the walk nothing but the commits' own parents.
COMPARE_PAGE = 250
# A push of more commits than this runs every push workflow, path filter or not.
FILTERED_PUSH_MAX = 1000

COMMIT_CACHE_DIR = "commit-files"
COMMIT_CACHE_VERSION = 3
MAX_COMMIT_CACHE_BYTES = 1_048_576
MAX_COMMIT_FILES = 3000  # WIDE AND EMPTY COMMITS
COMMIT_PAGE = 100  # the most files GitHub serves a page of a commit's list for
MAX_CACHED_PATHS = 2 * MAX_COMMIT_FILES
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


class CommitFiles(NamedTuple):
    """One commit's diff against its first parent: that parent ("" when the answer named none, as a
    root commit's does) and the changed paths, both names of a rename."""

    parent: str
    files: list[str]


def _cache_digest(version: int, sha: str, commit: CommitFiles) -> str:
    canonical = json.dumps([version, sha, commit.parent, commit.files], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key: {key}")
        out[key] = value
    return out


def _is_real_dir(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode)


def _ensure_real_dir(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return False
    return _is_real_dir(path)


@dataclass(frozen=True)
class RecognitionLimits:
    contents_dir_cap: int = CONTENTS_DIR_CAP_DEFAULT
    ignore_max_commits: int = IGNORE_MAX_COMMITS_DEFAULT


# --- the reads ----------------------------------------------------------------------------------


class Reads:
    """The recognition's gh reads for one repository."""

    def __init__(
        self,
        session: GhSession,
        repo: str,
        limits: RecognitionLimits,
        is_advisory: Callable[[str], bool],
    ) -> None:
        self.session = session
        self.repo = repo
        self.limits = limits
        self.is_advisory = is_advisory
        # The first read that went unanswered (ludics#1658): transport, or the polling budget.
        # Every failed read ends the recognition at once with None, so a None with this set is
        # unread rather than an answer, which the gate past the run-creation grace tells apart. A
        # refusal (a 404 for a file one end lacks) is GitHub's answer, and is not recorded.
        self.unanswered: GhUnanswered | None = None
        # Why the most recent ``range_files`` call refused its range, when the reason is one a
        # reader can act on: the read cap (ludics#1948), a workflow file the range changed
        # (ludics#1951), a range too long to hold only filtered pushes (ludics#1950), or a commit
        # whose file list proves nothing (ludics#2037). "" otherwise; cleared on every call.
        # ``range_capped`` is whether it was the cap, which says nothing about the range and which
        # reading again may get past.
        self.range_refusal = ""
        self.range_capped = False
        # The read that failed under the most recent ``range_files`` call, with gh's line, or "". No
        # refusal: it says nothing about the range, and reading again may answer (ludics#2107).
        self.range_failed = ""
        # The commits this process has read, for a second walk of a wait with no state directory.
        self._commits: dict[str, CommitFiles] = {}
        # What was wrong with ``commit_files``' last answer when it is None though GitHub answered.
        self.commit_unread = ""
        # The pages of commits' file lists read so far, which ``range_files``' cap counts.
        self._commit_pages = 0
        # The workflow files the most recent ``range_files`` call saw changed, each with the
        # newest commit that changed it.
        self.range_edits: dict[str, str] = {}
        # ``check_apps``'s answers, by commit.
        self._apps: dict[str, list[str] | None] = {}

    @property
    def range_unproven(self) -> str:
        """Why the most recent ``range_files`` call proved nothing, for a reader: its refusal, or the
        read that failed, or ""."""
        return self.range_refusal or (f"{self.range_failed}; reading again may answer" if self.range_failed else "")

    def _commit_cache_paths(self, sha: str) -> tuple[str, str, str] | None:
        budget = self.session.budget
        state_dir = budget.dir if budget is not None else ""
        if not state_dir or _COMMIT_SHA.fullmatch(sha) is None:
            return None
        cache_root = os.path.join(state_dir, COMMIT_CACHE_DIR)
        shard_dir = os.path.join(cache_root, sha[:2])
        return cache_root, shard_dir, os.path.join(shard_dir, f"{sha}.json")

    def _read_commit_cache(self, sha: str) -> CommitFiles | None:
        if sha in self._commits:
            return self._commits[sha]
        paths = self._commit_cache_paths(sha)
        if paths is None:
            return None
        cache_root, shard_dir, dest = paths
        if not (_is_real_dir(cache_root) and _is_real_dir(shard_dir)):
            return None
        try:
            st = os.lstat(dest)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        try:
            fd = os.open(dest, flags)
        except OSError:
            return None
        try:
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                fst = os.fstat(handle.fileno())
                if not stat.S_ISREG(fst.st_mode) or fst.st_size > MAX_COMMIT_CACHE_BYTES:
                    return None
                raw_bytes = handle.read(MAX_COMMIT_CACHE_BYTES + 1)
        except OSError:
            return None
        finally:
            if fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd)
        if len(raw_bytes) > MAX_COMMIT_CACHE_BYTES:
            return None
        try:
            loaded: object = json.loads(
                raw_bytes.decode("utf-8"),
                object_pairs_hook=_no_duplicate_keys,
            )
        except (ValueError, RecursionError):
            return None
        if not isinstance(loaded, dict):
            return None
        doc = cast(dict[object, object], loaded)
        if set(doc.keys()) != {"v", "sha", "parent", "files", "sha256"}:
            return None
        version = doc["v"]
        if type(version) is not int or version != COMMIT_CACHE_VERSION:
            return None
        if doc["sha"] != sha:
            return None
        parent = doc["parent"]
        if not isinstance(parent, str) or _COMMIT_SHA.fullmatch(parent) is None:
            return None
        digest = doc["sha256"]
        if not isinstance(digest, str):
            return None
        files_obj = doc["files"]
        if not isinstance(files_obj, list):
            return None
        files_list = cast(list[object], files_obj)
        if not 0 < len(files_list) < MAX_CACHED_PATHS:
            return None
        out: list[str] = []
        for item in files_list:
            if not isinstance(item, str) or not item or any(c in item for c in ("\n", "\r", "\t", "\0")):
                return None
            out.append(item)
        commit = CommitFiles(parent, out)
        try:
            expected = _cache_digest(version, sha, commit)
        except UnicodeEncodeError:
            return None
        if digest != expected:
            return None
        return commit

    def _write_commit_cache(self, sha: str, commit: CommitFiles) -> None:
        paths = self._commit_cache_paths(sha)
        if paths is None or _COMMIT_SHA.fullmatch(commit.parent) is None:
            return
        cache_root, shard_dir, dest = paths
        if not (_ensure_real_dir(cache_root) and _ensure_real_dir(shard_dir)):
            return
        try:
            st = os.lstat(dest)
        except FileNotFoundError:
            pass
        except OSError:
            return
        else:
            if not stat.S_ISREG(st.st_mode):
                return
        try:
            payload = (
                json.dumps(
                    {
                        "v": COMMIT_CACHE_VERSION,
                        "sha": sha,
                        "parent": commit.parent,
                        "files": commit.files,
                        "sha256": _cache_digest(COMMIT_CACHE_VERSION, sha, commit),
                    },
                    separators=(",", ":"),
                    ensure_ascii=False,
                )
                + "\n"
            )
            encoded = payload.encode("utf-8")
        except UnicodeEncodeError:
            return
        if len(encoded) > MAX_COMMIT_CACHE_BYTES:
            return
        fd = -1
        tmp = ""
        try:
            fd, tmp = tempfile.mkstemp(prefix=f".{sha}.", suffix=".tmp", dir=shard_dir)
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                handle.write(encoded)
            os.replace(tmp, dest)
            tmp = ""
        except OSError:
            pass
        finally:
            if fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd)
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)

    def read(self, args: list[str]) -> str | None:
        result = self.session.retry("read", args)
        if isinstance(result, GhOk):
            return result.stdout
        if isinstance(result, GhUnanswered) and self.unanswered is None:
            self.unanswered = result
        return None

    def workflow_path(self, wid: str) -> str | None:
        wpath = self.read(["api", f"repos/{self.repo}/actions/workflows/{wid}", "--jq", '.path // ""'])
        if wpath is None:
            return None
        if wpath == "" or "\n" in wpath or "/../" in wpath or wpath.startswith(("../", "/")):
            return None
        return wpath

    def workflow_body(self, path: str, ref: str) -> str | None:
        body = self.read(
            [
                "api",
                "-H",
                "Accept: application/vnd.github.raw",
                f"repos/{self.repo}/contents/{encode_ref(path)}?ref={ref}",
            ]
        )
        return body if body else None

    def workflow_files_at(self, ref: str) -> list[str] | None:
        return self._workflow_listing(ref) or None

    def workflow_inventory(self, ref: str) -> list[str] | None:
        """``workflow_files_at``, telling a ref proven to hold no workflow file ([]: the directory lists
        none, or is established missing) from one that did not read (None)."""
        files = self._workflow_listing(ref)
        if files is None and "HTTP 404" in self.session.err_line() and self.absent_at(".github", "workflows", ref):
            return []
        return files

    def _workflow_listing(self, ref: str) -> list[str] | None:
        raw = self.read(
            [
                "api",
                f"repos/{self.repo}/contents/.github/workflows?ref={ref}",
                "--jq",
                'if type == "array" then (((. | length) | tostring),\n'
                '                                   (.[] | select(.type == "file") | .path))\n'
                "          else empty end",
            ]
        )
        if not raw:
            return None
        count = head_line(raw)
        raw = after_line(raw)
        if not is_digits(count) or int(count) >= self.limits.contents_dir_cap:
            return None
        return [line for line in raw.split("\n") if re.search(r"\.ya?ml$", line)]

    def absent_at(self, directory: str, leaf: str, ref: str) -> bool:
        """Whether ``<directory>/<leaf>`` is established not to be at the ref, for a file whose read
        answered 404 (also GitHub's answer to a token without Contents access): a listing that
        answered leaves it out, the directory's own or, where that is missing, the root's."""
        for path, name in ((f"/{directory}", leaf), ("", directory)):
            raw = self.read(["api", f"repos/{self.repo}/contents{path}?ref={ref}", "--jq",
                             'if type == "array" then ((length | tostring), (.[].name)) else empty end'])
            if raw:
                count, names = head_line(raw), after_line(raw).split("\n")
                return is_digits(count) and int(count) < self.limits.contents_dir_cap and name not in names
            if "HTTP 404" not in self.session.err_line():
                return False
        return False

    def _commit_rows(self, sha: str, page: int = 0) -> str | None:
        """The rows of every page of the commit's file list, or of the one named."""
        return self.read(
            [
                "api",
                *([] if page else ["--paginate"]),
                f"repos/{self.repo}/commits/{sha}?per_page={COMMIT_PAGE}" + (f"&page={page}" if page else ""),
                "--jq",
                # Each page opens with the parent, on a row no file can have: its name is empty. A page
                # with no file array is no empty one: jq fails on it, and so does the read.
                '["", (.parents[0].sha // "")],\n'
                '          (.files[] | [.filename, (.previous_filename // "")]) | @tsv',
            ]
        )

    def commit_files(self, sha: str) -> CommitFiles | str | None:
        """The commit's files and first parent as GitHub has them, kept for ``_read_commit_cache``;
        or, for a list that proves nothing (WIDE AND EMPTY COMMITS), a line saying so; or None when
        the read failed or did not answer the whole list (``commit_unread``)."""
        self.commit_unread = "it answered no commit"
        raw = self._commit_rows(sha)
        if raw is None:
            return None
        parents: list[str] = []
        named: list[str] = []
        pages: list[int] = []  # how many files each lists
        for row in nonempty_lines(raw):
            if row.startswith("\t"):
                parents.append(row[1:])
                pages.append(0)
            elif not pages:
                return None
            else:
                named.append(row)
                pages[-1] += 1
        if not parents:
            return None
        self._commit_pages += len(pages)
        if not named:
            return f"GitHub lists no changed file for {sha[:8]}, so nothing shows that a path filter excludes it"
        if len(named) >= MAX_COMMIT_FILES:
            return f"{sha[:8]} changed {MAX_COMMIT_FILES} files or more, too many for this proof to take as whole"
        whole = all(n == COMMIT_PAGE for n in pages[:-1]) and pages[-1] <= COMMIT_PAGE
        if whole and pages[-1] == COMMIT_PAGE:
            beyond = self._commit_rows(sha, len(pages) + 1)
            if not beyond:
                return None
            self._commit_pages += 1
            whole = all(row.startswith("\t") for row in nonempty_lines(beyond))
        if not whole:
            self.commit_unread = "its file list may lack some of its pages"
            return None
        commit = CommitFiles(parents[0], nonempty_lines("\n".join(named).replace("\t", "\n")))
        self._commits[sha] = commit
        self._write_commit_cache(sha, commit)
        return commit

    def range_files(self, vsha: str, tip: str, workflow: str = "") -> list[str] | None:
        """Every path the first-parent commits after ``vsha`` up to ``tip`` changed, both names of
        a rename, or None when the range cannot be read whole or its filters may have moved.

        ``workflow`` is the path of the one workflow the caller's proof is about (ludics#1951): a
        push is judged by the filter as that file stood then, so a commit touching the file
        refuses. No other file can move that filter: another workflow, or a reusable workflow or
        action this one calls, is a changed path like any other, for the caller to match (and to ask
        whether it may have a run of its own coming, ``Base.uncovered_workflow``). With no
        ``workflow`` the question is about every workflow, one the range adds included, so any
        path under ``.github/workflows/`` refuses.

        Boundary: a workflow file that is a symlink is not followed, so an edit to its target is
        only a changed path."""
        self.range_refusal = self.range_failed = ""
        self.range_capped = False
        self.range_edits = {}
        # Only a push has a proven workflow to wait for: a PR's range is cleared by nothing here.
        cleared = f"; {CLEARED_BY}" if workflow else ""
        started = " (a merge touching that workflow's own paths starts a push run)" if workflow else ""
        cap = self.limits.ignore_max_commits
        cmp = self.read(
            [
                "api",
                f"repos/{self.repo}/compare/{vsha}...{tip}?per_page={COMPARE_PAGE}",
                "--jq",
                "(.total_commits // 0 | tostring), ((.behind_by // -1) | tostring),\n"
                '          ((.commits // [])[] | [.sha, ((.parents // [])[0].sha // "-")] | @tsv)',
            ]
        )
        if cmp is None:
            self.range_failed = (f"the commits from {vsha[:8]} to {tip[:8]} could not be read"
                                 f" ({self.session.err_line() or 'it did not answer'})")
            return None
        count = head_line(cmp)
        cmp = after_line(cmp)
        behind = head_line(cmp)
        rows = after_line(cmp)
        if not is_digits(count):
            return None
        if behind != "0":
            return None
        n = int(count)
        if n <= 0:
            return None
        listed = [line.split("\t") for line in rows.split("\n") if re.match(r"[0-9a-f]{7,}\t", line)]
        if n > FILTERED_PUSH_MAX:
            self.range_refusal = (f"a range of {n} commits is past {FILTERED_PUSH_MAX}, and GitHub ignores path"
                                  f" filters for a push that long{cleared}{started}")
            return None
        parents = {cols[0]: cols[1] for cols in listed} if len(listed) == n else None
        sha = tip
        steps = 0
        read_before = self._commit_pages
        out: list[str] = []
        while sha != vsha:
            steps += 1
            if steps > n:
                return None
            commit = self._read_commit_cache(sha)
            if commit is None:
                if self._commit_pages - read_before >= cap:
                    self.range_refusal = (
                        f"the cap of {cap} commit reads ({ENV_IGNORE_MAX_COMMITS}) stopped it at {sha[:8]}, in a range"
                        f" of {n} commits; reading again resumes from the commits cached so far{cleared}{started}")
                    self.range_capped = True
                    return None
                answer = self.commit_files(sha)
                if isinstance(answer, str):
                    self.range_refusal = f"{answer}{cleared}{started}"
                    return None
                if answer is None:
                    self.range_failed = (f"commit {sha[:8]} could not be read"
                                         f" ({self.session.err_line() or self.commit_unread})")
                    return None
                commit = answer
            parent = commit.parent if parents is None else parents.get(sha, "")
            if parent in ("", "-"):
                return None
            files = commit.files
            for f in files:
                # The list is @tsv's: an escaped name cannot be compared with ``workflow``.
                if f == workflow or (f.startswith(WORKFLOW_DIR) and (not workflow or "\\" in f)):
                    self.range_refusal = f"{shell_quote(f)} changed at {sha[:8]}{cleared}"
                    return None
                if f.startswith(WORKFLOW_DIR):
                    self.range_edits.setdefault(f, sha)
            out.extend(files)
            sha = parent
        if steps == 0 or not out:
            return None
        return [f for f in out if f]

    @cached_property
    def merged_heads(self) -> tuple[str, str]:
        """Two picks from one page of the closed pull requests, which lists those updated last:
        - the head of the first one merged, the paths-ignore recognition's sample;
        - the head of the one merged last, for ``no_check_provider`` alone: "none" when none ever was,
          "-" when the page does not establish which. Merge times are to the second, and no pull
          request below a full page was merged later than that page's oldest update, so only a merge
          strictly after it, alone in its second, is the last one.
        Apart on purpose: an uncertain last merge costs the early settle its grace, but the
        recognition, which is asked past the grace too, its verdict."""
        raw = self.read(
            [
                "api",
                f"repos/{self.repo}/pulls?state=closed&sort=updated&direction=desc&per_page=20",
                "--jq",
                "map(select(.merged_at != null)) as $merged | ($merged | max_by(.merged_at)) as $last\n"
                '          | [($merged[0].head.sha // "-"),\n'
                '             (if length == 20 and ($last == null or $last.merged_at <= .[-1].updated_at) then "-"\n'
                '              elif $last == null then "none"\n'
                '              elif ($merged | map(select(.merged_at == $last.merged_at)) | length) > 1 then "-"\n'
                '              else ($last.head.sha // "-") end)] | @tsv',
            ]
        )
        first, last = tab_fields(raw or "", 2)
        return first, last

    def check_apps(self, sha: str) -> list[str] | None:
        """The app of each build check run (an advisory one is none) on the commit, or None when it is
        no SHA or its check runs were not read whole. Read once a commit: the two samples of
        ``merged_heads`` are mostly one."""
        if sha not in self._apps:
            self._apps[sha] = self._read_check_apps(sha)
        return self._apps[sha]

    def _read_check_apps(self, sha: str) -> list[str] | None:
        if not sha or re.search(r"[^0-9a-f]", sha):
            return None
        raw = self.read(
            [
                "api",
                f"repos/{self.repo}/commits/{sha}/check-runs?filter=latest&per_page=100",
                "--jq",
                "((.total_count // 0) | tostring),\n"
                '          (.check_runs[] | [(.name // "-"), (.app.slug // "-")] | @tsv)',
            ]
        )
        if raw is None:
            return None
        # Not ``after_line``, which answers a count alone, a commit with no check run, with the count.
        total, _, listed = raw.partition("\n")
        if not is_digits(total) or count_nonempty(listed) != int(total):
            return None
        rows = [tab_fields(line, 2) for line in listed.split("\n")]
        return [slug for name, slug in rows if name and not self.is_advisory(name)]

    def providers_are_actions_only(self) -> bool:
        apps = self.check_apps(self.merged_heads[0])
        return bool(apps) and all(app == "github-actions" for app in apps)

    def no_check_provider(self, base: str) -> bool:
        """Is there no sign that any app posts build checks here (ludics#2023)? For a repository with
        no workflow, where a check could only be another app's, which no workflow read speaks for.
        True only when the PR's base commit, and the pull request merged last where there is one,
        were each read whole and carry none. Unlike ``providers_are_actions_only`` an empty sample
        is the answer here: with no workflow, no Actions check is missing from it. BOUNDARY: an app
        installed since those commits, or one that skipped both, is not seen."""
        last = self.merged_heads[1]
        return (last == "none" or self.check_apps(last) == []) and self.check_apps(base) == []


def base_copy_reach(body: str, files: list[str]) -> Literal["none", "runs", "unread"]:
    """What the base's copy of a workflow starts for a pull request that changes ``files``
    (WHAT THE BASE GAINED)."""
    events = workflow_keys(body)
    if events is None:
        return "unread"
    reach: Literal["none", "runs", "unread"] = "none"
    for event in events:
        if event in BASE_INERT_EVENTS:
            continue
        keys = workflow_keys(body, event)
        if event != "pull_request" or keys is None:
            return "unread"
        try:
            patterns = positive_paths(body, event)
        except UnsupportedPaths:
            return "unread"
        ignored = workflow_filter(body, event, "paths-ignore") if "paths-ignore" in keys else []
        if ignored is None or any(glob_ere(p) is None for p in ignored):
            return "unread"
        if patterns is not None and paths_miss(patterns, files) or paths_ignore_covers(ignored, files):
            continue
        if set(keys) - {"paths", "paths-ignore"}:
            return "unread"
        reach = "runs"
    return reach


@dataclass(frozen=True)
class Gained:
    """The workflow files the base added or changed since the head left it that cover the head's diff:
    those whose trigger is read (``runs``) and those taken as covering (``unread``). ``none_for_head``:
    the head holds no workflow, and none that the repository lists or the base holds can run for it."""

    runs: tuple[str, ...] = ()
    unread: tuple[str, ...] = ()
    none_for_head: bool = False

    @property
    def covering(self) -> tuple[str, ...]:
        return (*self.runs, *self.unread)


def _merge_base(reads: Reads, head: str, base: str) -> str | None:
    """The merge base of two whole SHAs, or None where it is unread or is the head itself."""
    if not head or re.search(r"[^0-9a-f]", head) or not base or re.search(r"[^0-9a-f]", base):
        return None
    mbase = reads.read(["api", f"repos/{reads.repo}/compare/{base}...{head}", "--jq", '.merge_base_commit.sha // ""'])
    return mbase if mbase and mbase != head and not re.search(r"[^0-9a-f]", mbase) else None


def base_gained(reads: Reads, head: str, base: str) -> Gained | None:
    """WHAT THE BASE GAINED for this head, or None where that is not established. Unlike the recognition it
    asks nothing about other providers, so it answers for a repository's first workflow too."""
    mbase = _merge_base(reads, head, base)
    files = reads.range_files(mbase, head) if mbase else None
    at_base = reads.workflow_inventory(base) if files else None
    at_head = reads.workflow_inventory(head) if at_base is not None else None
    if files is None or at_base is None or at_head is None:
        return None
    runs: list[str] = []
    unread: list[str] = []
    for path in at_base:
        body = reads.workflow_body(path, base)
        if body is None:
            return None
        if path in at_head:
            own = reads.workflow_body(path, head)
            if own is None:
                return None
            if own == body:
                continue
        reach = base_copy_reach(body, files)
        if reach != "none":
            (runs if reach == "runs" else unread).append(path)
    bare = not at_head and not runs and not unread and _lists_only(reads, at_base)
    return Gained(tuple(runs), tuple(unread), bare)


def _lists_only(reads: Reads, paths: list[str]) -> bool:
    """Does the repository's workflow list name no file but these? One with no file, such as a code
    scanning default setup, can run on any head."""
    raw = reads.read(["api", f"repos/{reads.repo}/actions/workflows?per_page=100", "--jq",
                      '((.total_count // 0) | tostring), (.workflows[] | (.path // "-"))'])
    total, _, listed = (raw or "").partition("\n")
    names = nonempty_lines(listed)
    return is_digits(total) and int(total) == len(names) and set(names) <= set(paths)


def head_within_paths_ignore(
    reads: Reads, pr: str, head: str, base: str, ref: str, *, base_copies: Callable[[], bool] = lambda: False,
) -> str | None:
    """``head_within_paths_ignore``: the names of the workflows that explain why NO run can be
    created for this PR head (the settle line's PATHS_IGNORE_WHY), or None when that is not
    established -- every trigger of every workflow is inert here, unreachable, or a
    ``pull_request`` whose paths-ignore covers every commit from the merge base up (or, where
    ``base_copies`` allows it, a copy the base alone holds that WHAT THE BASE GAINED reads as none), and the head,
    the base and the head ref were the same at the end of the read as at its start."""
    repo = reads.repo
    if not ref:
        return None
    mbase = _merge_base(reads, head, base)
    if mbase is None:
        return None
    if not reads.providers_are_actions_only():
        return None
    wf = reads.read(
        [
            "api",
            f"repos/{repo}/actions/workflows?per_page=100",
            "--jq",
            "((.total_count // 0) | tostring),\n"
            '          (.workflows[] | [(.id | tostring), (.name // "-"), (.state // "-")] | @tsv)',
        ]
    )
    if wf is None:
        return None
    total = head_line(wf)
    rows = after_line(wf)
    if not is_digits(total) or int(total) <= 0:
        return None
    if sum(1 for line in rows.split("\n") if re.match(r"[0-9][0-9]*\t", line)) != int(total):
        return None
    rfiles = reads.range_files(mbase, head)
    if rfiles is None:
        return None
    declared = reads.workflow_files_at(head)
    if declared is None:
        return None
    bdeclared = reads.workflow_files_at(base)
    if bdeclared is None:
        return None
    ends = set(declared) | set(bdeclared)
    # The files only the base holds, judged on its copy. The repository's list may not carry them yet.
    added = [path for path in bdeclared if path not in declared]
    for path in added:
        gained = reads.workflow_body(path, base)
        if gained is None or base_copy_reach(gained, rfiles) != "none" or not base_copies():
            return None
    listed: list[str] = list(added)
    why = ""
    for row in rows.split("\n"):
        wid, wname, wstate = tab_fields(row, 3)
        if not wid:
            continue
        wpath = reads.workflow_path(wid)
        if wpath is None:
            return None
        if wpath in added:
            continue
        listed.append(wpath)
        if wstate != "active" and wpath not in ends:
            continue
        body = reads.workflow_body(wpath, head)
        if body is None:
            return None
        bbody = reads.workflow_body(wpath, base)
        if bbody is None:
            return None
        if body != bbody and (base_copy_reach(bbody, rfiles) != "none" or not base_copies()):
            return None
        evs = workflow_keys(body, "")
        if not evs:
            return None
        for ev in evs:
            if ev == "pull_request":
                pats = workflow_filter(body, "pull_request", "paths-ignore")
                if not pats:
                    return None
                if not paths_ignore_covers(pats, rfiles):
                    return None
            elif ev not in HEAD_INERT_EVENTS:
                return None
        why = f"{why}, {wname}" if why else wname
    if not why:
        return None
    if any(f and f not in listed for f in [*declared, *bdeclared]):
        return None
    why = ", ".join([why, *(f"{shell_quote(path)} (on the base alone)" for path in added)])
    confirm = reads.read(
        [
            "api",
            f"repos/{repo}/pulls/{pr}",
            "--jq",
            '[(.head.sha // "-"), (.base.sha // "-"), (.head.ref // "-")]\n'
            '          | map(if type == "string" and length > 0 then . else "-" end) | @tsv',
        ]
    )
    if confirm != f"{head}\t{base}\t{ref}":
        return None
    return why

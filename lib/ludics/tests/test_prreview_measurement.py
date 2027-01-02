"""measurement.py, merge's MEASUREMENT INPUTS (ludics#1695): which records are candidates, what a
pattern matches, whose PR is a measurement's own, and the outcomes of the gate over a stubbed
GitHub -- the PR read before and after its files, so a move during the read is UNKNOWN, never clear.
The end-to-end refusal and release through ``pr-review.sh merge`` and a real local registry are
test_prreview_mergeholds.py's ``Holds``."""

import json
import os
import subprocess
import sys
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.prreview import measurement as m
from ludics.prreview.core import GhFailed, GhOk, GhResult, GhUnanswered

HEAD = "1" * 40
BASE = "b" * 40  # pr()'s base.sha, and the live tip of its base unless a case moves that


def record(rid: str = "wv-t1-m", *, repo: str = "o/r", state: str = "running", kind: str = "measurement",
           inputs: list[str] | None = None, owner: str | None = "claude/w1-1", **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "request_id": rid, "state": state, "coordinator": "c1", "window": True,
        "request": {"request_id": rid, "wave": "wv", "worker": "w1-1", "kind": kind, "repository": repo,
                    "execution_host": "box", "issue": "o/r#1", "purpose": "tables"},
        **extra,
    }
    if inputs is not None:
        out["inputs"] = inputs
    if owner is not None:
        out["owner_branch"] = owner
    return out


def pr(*, head: str = HEAD, ref: str = "topic", head_repo: str = "o/r", base_repo: str = "o/r", base_ref: str = "main",
       base_sha: str = BASE, changed: int = 1) -> dict[str, Any]:
    return {"head": {"sha": head, "ref": ref, "repo": {"full_name": head_repo}},
            "base": {"ref": base_ref, "sha": base_sha, "repo": {"full_name": base_repo}}, "changed_files": changed}


class Session:
    """A GhSession's ``retry`` by the path it asks: each path's answers in order, the last repeating. Unless a
    case answers OWN, the PR's comparison with its base's tip fails and the stored list FILES stands."""

    def __init__(self, answers: dict[str, Sequence[GhResult]]) -> None:
        self.answers = {COMPARE: [renamed()], TIP: [GhOk(BASE + "\n")], OWN: [GhFailed()], **{k: list(v) for k, v in answers.items()}}
        self.asked: list[str] = []

    def retry(self, mode: str, args: Sequence[str], **_: Any) -> GhResult:
        path = next(a for a in args if a.startswith("repos/"))
        self.asked.append(path)
        queue = self.answers[path]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def err_line(self) -> str:
        return "gh: boom"


def ok(doc: Any) -> GhOk:
    return GhOk(json.dumps(doc))


OPEN = "repos/o/r/pulls?state=open&per_page=100"
HISTORY = "repos/o/r/pulls?state=all&head=o:claude/w1-1&per_page=100"
FILES = "repos/o/r/pulls/7/files?per_page=100"
PULL = "repos/o/r/pulls/7"
TIP = "repos/o/r/git/ref/heads/main"
COMPARE = f"repos/o/r/compare/{HEAD}...{BASE}"  # the base's changes up to its tip
OWN = f"repos/o/r/compare/{BASE}...{HEAD}?per_page=1"  # the PR's own


def renamed(*pairs: tuple[str, str], n: int | None = None, fork: str = BASE) -> GhOk:
    """The base's compare as the gate's --jq leaves it: ``n`` files, the renames ``pairs``, the merge base."""
    return ok({"n": len(pairs) if n is None else n, "r": [list(p) for p in pairs], "m": fork})


def compared(*rows: dict[str, str]) -> GhOk:
    return ok({"merge_base_commit": {"sha": "d" * 40}, "files": list(rows)})


def files(*rows: dict[str, str]) -> GhOk:
    return GhOk("".join(json.dumps(list(rows[i:i + 2])) for i in range(0, len(rows), 2)))  # two rows a page


class Candidates(unittest.TestCase):
    def test_only_active_measurements_and_passes_with_owners_in_this_repository(self) -> None:
        keep = record("keep", inputs=["bench/"])
        records = [
            keep,
            record("concluded", state="concluded", inputs=["bench/"]),
            record("correctness", kind="correctness", inputs=["bench/"]),
            record("no-inputs"),
            record("empty", inputs=[]),
            record("elsewhere", repo="o/other", inputs=["bench/"]),
        ]
        for verdict in ("fail", "timeout", "cancelled", "not-launched"):
            records.append(record(state="concluded", inputs=["bench/"], verdict=verdict))
        records.append(record(state="concluded", inputs=["bench/"], verdict="pass", owner=None))
        passed = record("pass", state="concluded", inputs=["bench/"], verdict="pass")
        self.assertEqual(m.candidates([*records, passed], "O/R"), [keep, passed])
        for state in ("reserved", "launching", "running", "uncertain", "suspended"):
            self.assertEqual(len(m.candidates([record(state=state, inputs=["x"])], "o/r")), 1, state)
            self.assertEqual(len(m.candidates([record(state=state, inputs=["x"], settings_only=True)], "o/r")), 1, state)
        self.assertEqual(m.candidates([record(state="concluded", inputs=["x"], verdict="pass", settings_only=True)], "o/r"), [])

    def test_measures_reads_kind_and_repository_alone(self) -> None:
        self.assertTrue(m.measures(record(state="concluded"), "O/R"))
        self.assertFalse(m.measures(record(kind="correctness"), "o/r"))
        self.assertFalse(m.measures(record(repo="o/other"), "o/r"))
        self.assertFalse(m.measures({"request": None}, "o/r"))

    def test_a_pattern_matches_the_whole_path_and_a_slash_is_a_directory(self) -> None:
        self.assertTrue(m.matches("bench/a/x.ml", "bench/"))
        self.assertFalse(m.matches("benchmark/x.ml", "bench/"))
        self.assertFalse(m.matches("src/bench/x", "bench/"))
        self.assertTrue(m.matches("src/a/b.ml", "src/*.ml"))
        self.assertTrue(m.matches("evaluate.py", "evaluate.py"))
        self.assertFalse(m.matches("tools/evaluate.py", "evaluate.py"))
        self.assertFalse(m.matches("Bench/x", "bench/"))

    def test_hits_read_both_names_of_a_rename_and_name_the_one_that_matched(self) -> None:
        rows = [("docs/x",), ("moved/out.py", "bench/old.py")]
        self.assertEqual(m.hits(rows, ["bench/"]), (("bench/old.py", "bench/", "moved/out.py"),))
        self.assertEqual(m.hits(rows, ["nothing/"]), ())

    def test_the_own_pr_is_its_branch_in_the_requests_repository(self) -> None:
        mine = record(inputs=["bench/"])
        self.assertTrue(m.owns(mine, pr(ref="claude/w1-1", head_repo="O/R")))
        self.assertFalse(m.owns(mine, pr(ref="claude/w1-1", head_repo="fork/r")), "a fork's same-named branch")
        self.assertFalse(m.owns(mine, pr(ref="claude/w1-1", base_repo="o/other")))
        self.assertFalse(m.owns(mine, pr(ref="claude/w1-2")), "a sibling, stacked or not")
        self.assertFalse(m.owns(record(inputs=["bench/"], owner=None), pr(ref="claude/w1-1")), "no owner, no own PR")

    def test_a_measured_branch_is_the_tasks_own_beside_its_first(self) -> None:
        """ludics#2379: with two stacked PRs of one task open, neither waits for the other's measurement."""
        both = record(inputs=["bench/"], measured_branch="claude/w1-1-b")
        for ref, own in (("claude/w1-1", True), ("claude/w1-1-b", True), ("claude/w1-1-c", False)):
            self.assertEqual(m.owns(both, pr(ref=ref)), own, ref)
        self.assertFalse(m.owns(both, pr(ref="claude/w1-1-b", head_repo="fork/r")), "a fork's same-named branch")


class Gate(unittest.TestCase):
    def outcome(self, records: list[dict[str, Any]] | m.NotRead, session: Session) -> m.Outcome:
        return m.gate(session, "o/r", "7", HEAD, records)  # type: ignore[arg-type]

    def test_no_candidate_reads_nothing_from_github(self) -> None:
        for records in ([], [record(inputs=None)], [record(state="concluded", inputs=["bench/"])]):
            session = Session({})
            self.assertEqual(self.outcome(records, session), m.Clear())
            self.assertEqual(session.asked, [])

    def test_unread_registry_is_said_and_never_a_hold(self) -> None:
        session = Session({})
        self.assertEqual(self.outcome(m.NotRead("anchor down"), session), m.NotRead("anchor down"))
        self.assertEqual(session.asked, [])

    def test_passing_inputs_follow_the_open_owner_across_pages_and_exempt_only_it(self) -> None:
        done = record(state="concluded", inputs=["bench/"], verdict="pass")
        owner = {**pr(ref="claude/w1-1"), "state": "open", "number": 8}
        fork = {**pr(ref="claude/w1-1", head_repo="fork/r"), "state": "open", "number": 9}
        session = Session({PULL: [ok(pr())], OPEN: [GhOk(json.dumps([fork]) + json.dumps([owner]))],
                           FILES: [files({"filename": "bench/x"})]})
        out = self.outcome([done], session)
        assert isinstance(out, m.Held)
        self.assertIn("owner PR #8", m.said(out.holds[0]))
        self.assertNotIn("due to conclude", m.said(out.holds[0]))
        self.assertEqual(self.outcome([done], Session({PULL: [ok(pr())], OPEN: [ok([fork])]})), m.Clear())
        mine = Session({OPEN: [ok([owner])], PULL: [ok(owner)]})
        self.assertEqual(self.outcome([done], mine), m.Clear(("wv-t1-m",)))
        self.assertEqual(mine.asked, [OPEN, PULL])
        session = Session({PULL: [ok(pr())], OPEN: [ok([owner])], FILES: [GhFailed()]})
        self.assertIsInstance(self.outcome([done], session), m.Unknown)

    def test_passing_inputs_before_a_pr_release_at_handback_or_closure(self) -> None:
        done = record(state="concluded", inputs=["bench/"], verdict="pass", created_at="2026-12-20T12:00:00.123+00:00")
        live = record("standing", kind="correctness", owner=None, state="suspended")
        live["request"]["standing"] = True
        routes = {PULL: [ok(pr())], OPEN: [ok([])], FILES: [files({"filename": "bench/x"})]}
        session = Session({**routes, HISTORY: [ok([])]})
        out = self.outcome([done, {**done, "request_id": "second"}, live], session)
        assert isinstance(out, m.Held)
        self.assertEqual(len(out.holds), 2)
        self.assertIn("awaiting the first PR", m.said(out.holds[0]))
        self.assertEqual((session.asked.count(OPEN), session.asked.count(HISTORY)), (1, 1))
        old = {**pr(ref="claude/w1-1"), "state": "closed", "number": 7, "closed_at": "2026-12-19T13:00:00Z"}
        self.assertIsInstance(self.outcome([done, live], Session({**routes, HISTORY: [ok([old])]})), m.Held)
        for merged in (True, False):
            closed = {**old, "number": 8, "merged": merged, "closed_at": "2026-12-20T12:00:00Z"}
            self.assertEqual(self.outcome([done, live], Session({**routes, HISTORY: [ok([old, closed])]})), m.Clear())
        reopened = {**old, "state": "open", "closed_at": None}
        self.assertIsInstance(self.outcome([done, live], Session({**routes, HISTORY: [ok([reopened])]})), m.Held)
        for changes in ({"repository": "o/other"}, {"wave": "old"}, {"worker": "another"}, {"standing": False}):
            other = {**live, "request": {**live["request"], **changes}}
            session = Session({PULL: [ok(pr())], OPEN: [ok([])]})
            self.assertEqual(self.outcome([done, {**live, "state": "concluded"}, other], session), m.Clear())
            self.assertNotIn(HISTORY, session.asked)

    def test_a_pass_with_a_measured_branch_awaits_that_branchs_pr(self) -> None:
        """ludics#2379: the first PR closed since, and what was measured has yet to land."""
        done = record(state="concluded", inputs=["bench/"], verdict="pass", created_at="2026-12-20T12:00:00+00:00",
                      measured_branch="claude/w1-1-b")
        live = record("standing", kind="correctness", owner=None)
        live["request"]["standing"] = True
        history = HISTORY.replace("claude/w1-1", "claude/w1-1-b")
        shipped = {**pr(ref="claude/w1-1-b"), "state": "closed", "number": 9, "closed_at": "2026-12-20T13:00:00Z"}
        routes: dict[str, Sequence[GhResult]] = {PULL: [ok(pr())], OPEN: [ok([])], FILES: [files({"filename": "bench/x"})]}
        out = self.outcome([done, live], Session({**routes, history: [ok([])]}))
        assert isinstance(out, m.Held)
        self.assertIn("awaiting the first PR on claude/w1-1-b", m.said(out.holds[0]))
        self.assertEqual(self.outcome([done, live], Session({**routes, history: [ok([shipped])]})), m.Clear())
        self.assertEqual(self.outcome([done], Session(routes)), m.Clear(), "the hand-back releases it as before")

    def test_released_pass_never_requires_a_gated_pr_read(self) -> None:
        done = record(state="concluded", inputs=["bench/"], verdict="pass")
        for owners in (ok([]), GhFailed()):
            session = Session({OPEN: [owners], PULL: [GhFailed()]})
            out = self.outcome([done], session)
            assert isinstance(out, m.Clear)
            self.assertEqual(bool(out.unread), isinstance(owners, GhFailed))
            self.assertEqual(session.asked, [OPEN])

    def test_unread_owners_skip_only_dependent_holds(self) -> None:
        done = record(state="concluded", inputs=["bench/"], verdict="pass")
        active = record("active", inputs=["bench/"])
        for answer in (GhFailed(), GhOk(""), GhOk("[{"), ok({"message": "error"}), ok([{}])):
            session = Session({PULL: [ok(pr())], OPEN: [answer], FILES: [files({"filename": "bench/x"})]})
            out = self.outcome([done, active], session)
            assert isinstance(out, m.Held)
            self.assertEqual([h.record for h in out.holds], [active])
            self.assertIn("open PRs unread", out.unread[0])
        for reply in (GhFailed(), ok(pr())):
            session = Session({OPEN: [GhFailed()], PULL: [reply], FILES: [GhFailed()]})
            unknown = self.outcome([done, active], session)
            assert isinstance(unknown, m.Unknown)
            self.assertIn("open PRs unread", unknown.unread[0])
        live = record("standing", kind="correctness", owner=None)
        live["request"]["standing"] = True
        owner = {**pr(ref="other"), "state": "open", "number": 10}
        session = Session({PULL: [ok(pr())], OPEN: [ok([owner])], HISTORY: [GhFailed()],
                           FILES: [files({"filename": "bench/x"})]})
        out = self.outcome([done, live, {**done, "owner_branch": "other", "request_id": "other"}], session)
        assert isinstance(out, m.Held)
        self.assertEqual([h.owner_pr for h in out.holds], [10])
        self.assertIn("claude/w1-1 PRs unread", out.unread[0])

    def test_a_touched_input_holds_and_an_untouched_one_does_not(self) -> None:
        rec = record(inputs=["bench/"])
        held = self.outcome([rec], Session({PULL: [ok(pr(changed=3))], FILES: [files(
            {"filename": "docs/a"}, {"filename": "README.md"}, {"filename": "bench/run.py", "status": "removed"})]}))
        self.assertIsInstance(held, m.Held)
        assert isinstance(held, m.Held)
        self.assertEqual(held.holds[0].hits, (("bench/run.py", "bench/", "bench/run.py"),), "a match on page two, a deletion")
        clear = self.outcome([rec], Session({PULL: [ok(pr(changed=1))], FILES: [files({"filename": "docs/a"})]}))
        self.assertEqual(clear, m.Clear())

    def test_a_base_side_rename_counts_the_new_name(self) -> None:
        """The base renamed tools/run.py to bench/run.py: the PR's edit of tools/run.py lands there.
        The rename is read against the base's tip, as the PR's files are."""
        session = Session({PULL: [ok(pr())], FILES: [files({"filename": "tools/run.py"})],
                           COMPARE: [renamed(("tools/run.py", "bench/run.py"))]})
        out = self.outcome([record(inputs=["bench/"])], session)
        assert isinstance(out, m.Held)
        self.assertEqual(out.holds[0].hits, (("bench/run.py", "bench/", "tools/run.py"),))
        self.assertIn("bench/run.py (bench/; the PR's tools/run.py)", m.said(out.holds[0]))
        self.assertIn(COMPARE, session.asked)

    def test_the_listing_cap_admits_a_whole_list_and_refuses_past_it(self) -> None:
        rec = [record(inputs=["bench/"])]
        docs = [{"filename": f"docs/{i}.md"} for i in range(m.FILES_CAP)]
        self.assertEqual(self.outcome(rec, Session({PULL: [ok(pr(changed=m.FILES_CAP))], FILES: [files(*docs)]})), m.Clear())
        touched = [*docs[:-1], {"filename": "bench/x"}]
        self.assertIsInstance(self.outcome(rec, Session({PULL: [ok(pr(changed=m.FILES_CAP))], FILES: [files(*touched)]})), m.Held)
        self.assertIsInstance(self.outcome(rec, Session({PULL: [ok(pr(changed=m.FILES_CAP + 1))]})), m.Unknown)

    def test_the_own_pr_passes_only_its_own_record(self) -> None:
        mine, theirs = record("mine", inputs=["bench/"]), record("theirs", inputs=["bench/"], owner="claude/w1-9")
        session = Session({PULL: [ok(pr(ref="claude/w1-1"))], FILES: [files({"filename": "bench/x"})]})
        out = self.outcome([mine, theirs], session)
        assert isinstance(out, m.Held)
        self.assertEqual([h.record["request_id"] for h in out.holds], ["theirs"])
        session = Session({PULL: [ok(pr(ref="claude/w1-1"))]})
        self.assertEqual(self.outcome([mine], session), m.Clear(("mine",)))
        self.assertEqual(session.asked, [PULL], "the own PR reads no files")

    def test_a_move_or_a_short_list_during_the_read_is_unknown(self) -> None:
        rec = [record(inputs=["bench/"])]
        cases: dict[str, Session] = {
            "head moved": Session({PULL: [ok(pr()), ok(pr(head="2" * 40))], FILES: [files({"filename": "docs/a"})]}),
            "retargeted, same count": Session({PULL: [ok(pr()), ok(pr(base_ref="release"))], FILES: [files({"filename": "docs/a"})]}),
            "base moved": Session({PULL: [ok(pr()), ok(pr(base_sha="c" * 40))], FILES: [files({"filename": "docs/a"})]}),
            "short list": Session({PULL: [ok(pr(changed=2))], FILES: [files({"filename": "docs/a"})]}),
            "renames are one row each": Session({PULL: [ok(pr(changed=2))],
                                                 FILES: [files({"filename": "docs/a", "previous_filename": "docs/b"})]}),
            "not the gated head": Session({PULL: [ok(pr(head="3" * 40))]}),
            "over the listing cap": Session({PULL: [ok(pr(changed=m.FILES_CAP + 1))]}),
            "files unread": Session({PULL: [ok(pr())], FILES: [GhFailed()]}),
            "files unparsed": Session({PULL: [ok(pr())], FILES: [GhOk("[{")]}),
            "a row names no file": Session({PULL: [ok(pr())], FILES: [GhOk(json.dumps([{"status": "added"}]))]}),
            "pr unread": Session({PULL: [GhFailed()]}),
            "base compare capped": Session({PULL: [ok(pr())], FILES: [files({"filename": "docs/a"})],
                                            COMPARE: [renamed(n=m.COMPARE_CAP)]}),
            "base compare names no merge base": Session({PULL: [ok(pr())], FILES: [files({"filename": "docs/a"})],
                                                         COMPARE: [renamed(fork="")]}),
            "base compare unread": Session({PULL: [ok(pr())], FILES: [files({"filename": "docs/a"})], COMPARE: [GhFailed()]}),
        }
        for name, session in cases.items():
            with self.subTest(name):
                self.assertIsInstance(self.outcome(rec, session), m.Unknown)

    def test_the_count_reads_an_open_pr_as_the_gate_would(self) -> None:
        """ludics#1923: Git's own merge answers the first two otherwise (a rename/delete conflict changes no
        file, a file/directory one displaces ``bench``), and GitHub's caps leave the last two unknown."""
        docs = files({"filename": "docs/a"})
        cases: dict[str, tuple[str, dict[str, Any], GhOk, GhOk, type[m.Held | m.Clear | m.Unknown]]] = {
            "a deletion of a file the base renamed": ("bench/", pr(), files({"filename": "tools/run.py", "status": "removed"}),
                                                      renamed(("tools/run.py", "bench/run.py")), m.Held),
            "a directory where the base added a file": ("bench", pr(), files({"filename": "bench/run.py", "status": "added"}),
                                                        renamed(n=1), m.Clear),
            "more files than GitHub lists": ("bench/", pr(changed=m.FILES_CAP + 1), docs, renamed(), m.Unknown),
            "a base compare at its cap": ("bench/", pr(), docs, renamed(n=m.COMPARE_CAP), m.Unknown),
        }
        for name, (pattern, pull, listed, changes, want) in cases.items():
            with self.subTest(name):
                answers: dict[str, Sequence[GhResult]] = {
                    PULL: [ok(pull)], FILES: [listed], COMPARE: [changes],
                    OPEN: [ok([{**pull, "state": "open", "number": 7}])]}
                self.assertIsInstance(self.outcome([record(inputs=[pattern])], Session(answers)), want)
                read = m.open_rows(Session(answers), "o/r", {"topic"})  # type: ignore[arg-type]
                assert isinstance(read, dict)
                rows = read[7]
                counted = m.Unknown if isinstance(rows, str) else m.Held if m.hits(rows, [pattern]) else m.Clear
                self.assertIs(counted, want)

    def test_the_count_reads_only_the_named_branches_of_this_repository(self) -> None:
        rows = [{**pr(ref=ref, head_repo=origin), "state": "open", "number": n}
                for n, ref, origin in ((7, "topic", "O/R"), (8, "other", "o/r"), (9, "topic", "fork/r"))]
        session = Session({OPEN: [ok(rows)], PULL: [ok(pr())], FILES: [files({"filename": "docs/a"})]})
        self.assertEqual(m.open_rows(session, "o/r", {"topic"}), {7: [("docs/a",)]})  # type: ignore[arg-type]
        self.assertEqual(m.open_rows(Session({OPEN: [GhFailed()]}), "o/r", {"topic"}), "gh: boom")  # type: ignore[arg-type]


class AgainstTheLiveBase(unittest.TestCase):
    """What the gate and THE COUNT read (ludics#2435): the PR's own files and the base's renames, both against
    the live tip ``LIVE`` of a base whose ``base.sha`` (BASE) GitHub left behind."""

    LIVE = "c" * 40
    FORK = "d" * 40  # the merge base with LIVE: the base commit the PR merged in, later than BASE
    OWN = f"repos/o/r/compare/{LIVE}...{HEAD}?per_page=1"
    RENAMES = f"repos/o/r/compare/{HEAD}...{LIVE}"
    SINCE = f"repos/o/r/compare/{BASE}...{FORK}?per_page=1"
    CUT = compared(*({"filename": f"docs/{i}"} for i in range(m.COMPARE_CAP)))

    def read(self, want: type[m.Held | m.Clear | m.Unknown], answers: dict[str, Sequence[GhResult]], *, changed: int = 1
             ) -> tuple[Any, list[str]]:
        """The gate's outcome against a measurement of ``bench/``, and what it asked. THE COUNT must agree."""
        pull = pr(changed=changed)
        routes: dict[str, Sequence[GhResult]] = {
            PULL: [ok(pull)], OPEN: [ok([{**pull, "state": "open", "number": 7}])], TIP: [GhOk(self.LIVE)],
            self.RENAMES: [renamed(fork=self.FORK)], FILES: [files({"filename": "docs/a"})], **answers}
        session = Session(routes)
        out = m.gate(session, "o/r", "7", HEAD, [record(inputs=["bench/"])])  # type: ignore[arg-type]
        self.assertIsInstance(out, want)
        counted = m.open_rows(Session(routes), "o/r", {"topic"})  # type: ignore[arg-type]
        assert isinstance(counted, dict)
        rows = counted[7]
        self.assertIs(m.Unknown if isinstance(rows, str) else m.Held if m.hits(rows, ["bench/"]) else m.Clear, want)
        return out, session.asked

    def test_a_pr_that_merged_its_base_in_is_held_only_for_its_own_files(self) -> None:
        """The stored list names the base's bench/x too, and in the second case is longer than GitHub lists."""
        stale = files({"filename": "docs/a"}, {"filename": "bench/x"})
        for changed in (2, m.FILES_CAP + 1):
            with self.subTest(changed=changed):
                _, asked = self.read(m.Clear, {FILES: [stale], self.OWN: [compared({"filename": "docs/a"})]}, changed=changed)
                self.assertEqual(asked, [PULL, TIP, self.RENAMES, self.OWN, PULL, TIP])
        self.read(m.Held, {self.OWN: [compared({"filename": "bench/y"})]})

    def test_a_rename_on_the_base_after_the_prs_base_sha_holds(self) -> None:
        """The failure to avoid: up to base.sha nothing was renamed, and the merge edits the measured file."""
        later = {COMPARE: [renamed()], self.RENAMES: [renamed(("tools/run.py", "bench/run.py"), fork=self.FORK)]}
        out, _ = self.read(m.Held, {**later, self.OWN: [compared({"filename": "tools/run.py"})]})
        self.assertEqual(out.holds[0].hits, (("bench/run.py", "bench/", "tools/run.py"),))

    def test_a_pr_past_the_compares_cap_is_not_held_for_its_size(self) -> None:
        """Nor is one whose comparison does not answer: the stored list stands, and holds what it names."""
        many = [{"filename": f"docs/{i}"} for i in range(m.COMPARE_CAP + 1)]
        for case, own in (("cut", self.CUT), ("unanswered", GhUnanswered())):
            for want, last in ((m.Clear, "docs/z"), (m.Held, "bench/x")):
                with self.subTest(case, want=want):
                    self.read(want, {self.OWN: [own], self.SINCE: [compared()],
                                     FILES: [files(*many[1:], {"filename": last})]}, changed=len(many))

    def test_a_base_change_the_pr_put_back_is_added_to_the_stored_list(self) -> None:
        """The stored list compares with base.sha, where the file reads as the PR leaves it, and misses it."""
        out, _ = self.read(m.Held, {self.OWN: [self.CUT], self.SINCE: [compared({"filename": "bench/x"})]})
        self.assertEqual(out.holds[0].hits, (("bench/x", "bench/", "bench/x"),))
        for case, answers in {
            "cut": {self.SINCE: [self.CUT]}, "unread": {self.SINCE: [GhFailed()]},
        }.items():
            with self.subTest(case):
                out, _ = self.read(m.Unknown, {self.OWN: [self.CUT], **answers})
                self.assertIn(m.refresh_advice("o/r", "7"), out.why)

    def test_neither_list_is_unknown(self) -> None:
        for case, own in (("cut", self.CUT), ("unanswered", GhUnanswered())):
            with self.subTest(case):
                out, _ = self.read(m.Unknown, {self.OWN: [own]}, changed=m.FILES_CAP + 1)
                self.assertIn("the PR changes 3001 files", out.why)
                self.read(m.Unknown, {self.OWN: [own], FILES: [GhFailed()]})

    def test_a_moved_tip_has_both_read_again_and_one_that_keeps_moving_is_unknown(self) -> None:
        """Files against one tip and renames against another prove nothing."""
        newer = "e" * 40
        own = {self.OWN: [compared({"filename": "tools/run.py"})],
               f"repos/o/r/compare/{newer}...{HEAD}?per_page=1": [compared({"filename": "tools/run.py"})],
               f"repos/o/r/compare/{HEAD}...{newer}": [renamed(("tools/run.py", "bench/run.py"), fork=self.FORK)]}
        self.read(m.Held, {**own, TIP: [GhOk(self.LIVE), GhOk(newer)]})
        out, asked = self.read(m.Unknown, {**own, TIP: [GhOk(t) for t in (self.LIVE, newer) * m.TIP_READS]})
        self.assertIn("tip of the PR's base moved", out.why)
        self.assertEqual(asked.count(TIP), 2 * m.TIP_READS)
        for tips in ([GhFailed()], [GhOk("-")]):
            self.read(m.Unknown, {**own, TIP: tips})

    def test_a_push_or_a_retarget_during_the_comparison_is_unknown(self) -> None:
        for after in (pr(head="2" * 40), pr(base_ref="release")):
            for own in (compared({"filename": "docs/a"}), self.CUT):
                session = Session({PULL: [ok(pr()), ok(after)], TIP: [GhOk(self.LIVE)], self.RENAMES: [renamed(fork=self.FORK)],
                                   self.OWN: [own], self.SINCE: [compared()], FILES: [files({"filename": "docs/a"})]})
                out = m.gate(session, "o/r", "7", HEAD, [record(inputs=["bench/"])])  # type: ignore[arg-type]
                assert isinstance(out, m.Unknown)
                self.assertIn("moved while", out.why)
                self.assertEqual(session.asked[-1], PULL, "the PR is read again after every comparison")

    def test_comparisons_from_two_merge_bases_are_unknown(self) -> None:
        """One of them can lack a change that the other has and the PR put back. A cut list names its merge base
        too, and the stored list, whole and disjoint here, does not stand in for the disagreement."""
        for own in (compared({"filename": "docs/a"}), self.CUT):
            for other in ("f" * 40, BASE):
                out, asked = self.read(m.Unknown, {self.OWN: [own], self.RENAMES: [renamed(fork=other)]})
                self.assertIn("two merge bases", out.why)
                self.assertNotIn(FILES, asked)


class OwnRows(unittest.TestCase):
    """``own_rows``: the PR's difference from its base's live tip, else GitHub's stored list, whole or a
    reason (#1966, #2412)."""

    LIVE = "c" * 40  # not pr()'s base.sha, which GitHub leaves behind
    OWN = f"repos/o/r/compare/{LIVE}...{HEAD}?per_page=1"
    STALE = ({"filename": "sched/a.ml", "status": "modified"}, {"filename": "tools/x.sh", "status": "modified"})

    def read(self, own: GhResult, *, stored: Sequence[Any] = STALE, changed: int = 2, head: str = HEAD,
             tips: Sequence[GhResult] = (GhOk(LIVE + "\n"),), pulls: Sequence[dict[str, Any]] = ()) -> tuple[Any, list[str]]:
        session = Session({PULL: [ok(p) for p in pulls or [pr(changed=changed)]], FILES: [ok(list(stored))],
                           TIP: tips, self.OWN: [own]})
        return m.own_rows(session, "o/r", "7", head), session.asked  # pyright: ignore[reportArgumentType]

    def test_a_pr_that_merged_its_base_in_has_only_its_own_files(self) -> None:
        """#2412: the stored list names the base's file too, and here is longer than GitHub lists at all."""
        for changed in (2, m.FILES_CAP + 1):
            with self.subTest(changed=changed):
                found, asked = self.read(compared({"filename": "tools/x.sh"}), changed=changed)
                self.assertEqual(found, m.OwnRows([("tools/x.sh",)]))
                self.assertEqual(asked, [PULL, TIP, self.OWN, PULL, TIP])

    def test_a_retarget_or_a_moved_tip_during_the_comparison_is_a_reason(self) -> None:
        """Another base can make a path the PR's that neither list names, such as a revert of what it brings."""
        own = compared({"filename": "tools/x.sh"})
        live, moved = GhOk(self.LIVE), GhOk("e" * 40)
        for case, found in {
            "a retarget": self.read(own, pulls=[pr(), pr(base_ref="release")])[0],
            "a push": self.read(own, pulls=[pr(), pr(head="2" * 40)])[0],
            "the base advanced": self.read(own, tips=[live, moved])[0],
            "the tip unread": self.read(own, tips=[live, GhFailed()])[0],
        }.items():
            with self.subTest(case):
                self.assertIn("while the two were compared", found)

    def test_both_names_of_a_rename_are_read_from_either_list(self) -> None:
        row = {"filename": "b.ml", "previous_filename": "a.ml", "status": "renamed"}
        self.assertEqual(self.read(compared(row))[0].rows, [("b.ml", "a.ml")])
        self.assertEqual(self.read(GhFailed(), stored=[row], changed=1)[0].rows, [("b.ml", "a.ml")])

    def test_a_comparison_that_is_cut_or_unread_leaves_the_stored_list(self) -> None:
        def own(count: int) -> GhOk:
            return compared(*({"filename": f"f{i}"} for i in range(count)))
        self.assertEqual(self.read(own(m.COMPARE_CAP - 1))[0].stored, "")
        live = GhOk(self.LIVE)
        cases: dict[str, tuple[GhResult, GhResult, str]] = {
            "at its cap": (live, own(m.COMPARE_CAP), "lists 300 files"),
            "failed": (live, GhFailed(), "could not be read"),
            "unanswered": (live, GhUnanswered(), "could not be read"),
            "no JSON": (live, GhOk("<html>"), "is not a file list"),
            "no list": (live, ok({"message": "Not Found"}), "is not a file list"),
            "a row with no name": (live, compared({"filename": "docs/a"}, {}), "is not a file list"),
            "no tip": (GhFailed(), own(1), "the tip of its base could not be read"),
            "a tip that is no commit": (GhOk("-"), own(1), "the tip of its base could not be read"),
        }
        for case, (tip, answer, why) in cases.items():
            with self.subTest(case):
                found = self.read(answer, tips=[tip])[0]
                self.assertEqual(found.rows, [("sched/a.ml",), ("tools/x.sh",)])
                self.assertIn(why, found.stored)

    def test_both_lists_past_their_caps_name_the_change_of_base(self) -> None:
        cut = compared(*({"filename": f"f{i}"} for i in range(m.COMPARE_CAP)))
        found = self.read(cut, changed=m.FILES_CAP + 1)[0]
        for want in ("the PR changes 3001 files", "lists 300 files", m.refresh_advice("o/r", "7")):
            self.assertIn(want, found)

    def test_another_head_or_a_short_stored_list_is_a_reason(self) -> None:
        found, asked = self.read(compared(), head="2" * 40)
        self.assertIn("not the gated", found)
        self.assertEqual(asked, [PULL], "no comparison is asked about another head")
        self.assertIn("2 of the PR's 3", self.read(GhFailed(), changed=3)[0])

    def test_a_retarget_between_two_pages_refuses_though_the_count_holds(self) -> None:
        session = Session({PULL: [ok(pr()), ok(pr(base_ref="release"))], FILES: [files({"filename": "docs/a"})],
                           TIP: [GhFailed()]})
        self.assertEqual(m.own_rows(session, "o/r", "7", HEAD),  # pyright: ignore[reportArgumentType]
                         "the PR's head, base or file count moved while its files were read")


class Wording(unittest.TestCase):
    def test_a_hold_names_the_record_its_owner_and_its_deadline(self) -> None:
        hold = m.Hold(record(inputs=["bench/"], deadline_at="2026-12-10T13:00:00+00:00", deadline_left=0),
                      (("bench/run.py", "bench/", "bench/run.py"),))
        text = m.said(hold)
        for want in ("measurement window wv-t1-m", "wave wv", "worker w1-1 for o/r#1", "on box", "running",
                     "due to conclude by 2026-12-10T13:00:00+00:00 (overdue)", "bench/run.py (bench/)"):
            self.assertIn(want, text)
        self.assertIn("no deadline recorded", m.describe(record(inputs=["x"])))


class LauncherImports(unittest.TestCase):
    def test_a_fleet_worker_call_does_not_load_the_merge_build(self) -> None:
        """``fleetworker`` loads this module on every call, so a module it imports is an input of every
        launcher section. ``prs`` alone loads mergebuild.py, inside ``supervision.merge_builds``."""
        probe = "import sys, ludics.fleetworker.__main__; print(*sorted(k for k in sys.modules if k.startswith('ludics.prreview.')))"
        lib = str(Path(__file__).resolve().parents[2])
        done = subprocess.run([sys.executable, "-B", "-X", "utf8", "-P", "-c", probe], capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": lib}, check=True)
        loaded = done.stdout.split()
        self.assertIn("ludics.prreview.measurement", loaded)
        self.assertNotIn("ludics.prreview.mergebuild", loaded)


class Reader(unittest.TestCase):
    def test_a_fleet_box_with_a_malformed_setting_says_so(self) -> None:
        """Eligibility is read before validation: a fleet box's bad FLEET_ANCHOR_STATE is said, not silence."""
        env = {"FLEET_LOCAL_BOX": "box", "FLEET_BOXES": "box", "FLEET_ANCHOR_STATE": "relative/state",
               "HOME": os.environ.get("HOME", "/")}
        out = m.read_records(env)
        assert isinstance(out, m.NotRead)
        self.assertIn("the fleet configuration was refused", out.why)
        self.assertFalse(m.on_the_fleet({"FLEET_LOCAL_BOX": "other", "FLEET_BOXES": "box"}))
        self.assertTrue(m.on_the_fleet({"FLEET_LOCAL_BOX": "other", "FLEET_ANCHOR": "box"}))

    def test_generated_text_is_mention_safe(self) -> None:
        self.assertNotIn("@codex", m.unmentioned("docs/@codex.md for @Codex review"))

    def test_an_anchor_the_transport_refuses_is_not_read(self) -> None:
        env = {"FLEET_ANCHOR": "-oProxyCommand=x", "FLEET_LOCAL_BOX": "not-a-fleet-box", "HOME": os.environ.get("HOME", "/")}
        with mock.patch.object(m.proc, "run_tool") as run:
            out = m.read_records(env)
            run.assert_not_called()
        assert isinstance(out, m.NotRead)
        self.assertIn("refused by the transport", out.why)

    def test_no_fleet_box_and_no_anchor_reads_nothing(self) -> None:
        with mock.patch.object(m.proc, "run_tool") as run:
            self.assertEqual(m.read_records({"FLEET_LOCAL_BOX": "not-a-fleet-box", "HOME": os.environ.get("HOME", "/")}),
                             m.NotRead(""))
            run.assert_not_called()

    def test_an_unreachable_anchor_is_not_read_and_says_why(self) -> None:
        env = {"FLEET_ANCHOR": "far", "FLEET_LOCAL_BOX": "not-a-fleet-box", "HOME": os.environ.get("HOME", "/")}
        for rc, said in ((255, "was not reached"), (124, "did not answer"), (1, "answered exit 1")):
            with self.subTest(rc=rc), mock.patch.object(m.proc, "run_tool",
                                                         return_value=m.proc.Completed(rc, "", "ssh: no route\n")):
                out = m.read_records(env)
                assert isinstance(out, m.NotRead)
                self.assertIn(said, out.why)
        with mock.patch.object(m.proc, "run_tool", return_value=m.proc.Completed(0, "{}", "")):
            self.assertIsInstance(m.read_records(env), m.NotRead)


if __name__ == "__main__":
    unittest.main()

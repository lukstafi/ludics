"""``pr-review.sh base``: the pieces that decide a verdict, in process, and the production path
end to end (``scripts/py`` and the shell script's ``main``) with a fake gh BINARY on PATH.

The fixture suites (ship-pr/scripts/test-pr-review-base-*.sh) pin the command through the sourced
function and the shell bridge; what is here pins what they cannot reach: the readers' boundaries
one input at a time, the wait loop on a fake clock (no real sleeping), and the source-(a) gate
(gate.Gate) reading through the gh on PATH, which is how production runs it.
"""

import hashlib
import io
import itertools
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable, Mapping, Sequence
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

from ludics import cli, proc
from ludics.fleetworker import gate as fleet_gate
from ludics.prreview import base
from ludics.prreview.ere import Matcher
from ludics.prreview.workflows import Reads, RecognitionLimits
from ludics.prreview.workflow_yaml import glob_ere, paths_ignore_covers, workflow_filter, workflow_keys
from ludics.prreview.checkruns import newest_first
from ludics.prreview.shtext import encode_ref, tab_fields
from ludics.prreview.clock import FuncClock
from ludics.prreview.budget import Budget
from ludics.prreview.core import Config, GhRefusedOwn, GhSession, shell_quote
from ludics.tests import fake

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
PY = os.path.join(ROOT, "scripts", "py")
PR_REVIEW = os.path.join(ROOT, "ship-pr", "scripts", "pr-review.sh")

C = "c" * 40
B = "b" * 40
A = "a" * 40
H = "e" * 40

DOCS_IGNORED = """name: ci
on:
  push:
    branches: [main]
    paths-ignore:
      - "docs/**"
      - "**.md"
jobs:
  build:
    runs-on: ubuntu-latest
"""

PUSHLESS = """name: ci
on:
  pull_request:
    paths-ignore:
      - "docs/**"
  # Sunday and Wednesday.
  schedule:
    - cron: "0 3 * * 0,3"
  workflow_dispatch:
jobs:
  build:
    runs-on: ubuntu-latest
"""


class Readers(unittest.TestCase):
    def test_encode_ref_keeps_the_unreserved_set_and_slashes(self) -> None:
        self.assertEqual(encode_ref("claude/topic-1.x_~"), "claude/topic-1.x_~")
        self.assertEqual(encode_ref("rel#1&x"), "rel%231%26x")
        self.assertEqual(encode_ref("a b+é"), "a%20b%2B%C3%A9")

    def test_the_filter_reader_reads_both_sequence_forms_and_refuses_the_rest(self) -> None:
        self.assertEqual(workflow_filter(DOCS_IGNORED, "push", "paths-ignore"), ["docs/**", "**.md"])
        flow = "on:\n  push:\n    paths-ignore: ['docs/**', \"*.md\"]\n"
        self.assertEqual(workflow_filter(flow, "push", "paths-ignore"), ["docs/**", "*.md"])
        refused = {
            "a tab in the block": DOCS_IGNORED.replace("      - \"**.md\"", "\t- \"**.md\""),
            "a tab before on:": "# a\tcomment\n" + DOCS_IGNORED,
            "an alias": "on:\n  push:\n    paths-ignore: *docs\n",
            "an include filter only": "on:\n  push:\n    paths:\n      - src/**\n",
            "no such event": "on:\n  pull_request:\n    paths-ignore:\n      - docs/**\n",
            "an empty flow": "on:\n  push:\n    paths-ignore: []\n",
            "an empty item": "on:\n  push:\n    paths-ignore:\n      - \"\"\n",
            "a scalar on": "on: push\n",
            "a dash folded into a plain item": "on:\n  push:\n    paths-ignore:\n      - release\n        - notes.md\n",
            "a dash folded into a quoted item": "on:\n  push:\n    paths-ignore:\n    - 'docs/**\n      - notes.md'\n",
            "a dash off the list, with a comment between":
                "on:\n  push:\n    paths-ignore:\n    - release\n    # c\n      - notes.md\n",
        }
        for why, text in refused.items():
            with self.subTest(why):
                self.assertIsNone(workflow_filter(text, "push", "paths-ignore"))

    def test_a_tab_is_refused_only_on_a_line_the_readers_reach(self) -> None:
        # awk's `/\t/ { bad = 1; exit }` runs per record, and both programs `exit` once they leave
        # what they read, so a tab under jobs: (a <<-EOF heredoc) is never seen. Refusing it would
        # read a retired workflow as a push one (the #401 false green).
        tail = "    steps:\n      - run: |\n          cat <<-EOF\n\t\tx\n\t\tEOF\n"
        self.assertEqual(workflow_filter(DOCS_IGNORED + tail, "push", "paths-ignore"),
                         ["docs/**", "**.md"])
        self.assertEqual(workflow_keys(DOCS_IGNORED + tail), ["push"])
        self.assertEqual(workflow_keys(DOCS_IGNORED + tail, "push"), ["branches", "paths-ignore"])
        self.assertEqual(workflow_keys(PUSHLESS + tail), ["pull_request", "schedule", "workflow_dispatch"])
        self.assertIsNone(workflow_keys(PUSHLESS.replace("  workflow_dispatch", "\tworkflow_dispatch")))
        self.assertIsNone(workflow_keys("on:\n  push:\n# a\ttab\n  pull_request:\n"),
                          "a tab on a comment line inside the block is still reached")

    def test_a_bare_carriage_return_is_refused_and_crlf_is_not(self) -> None:
        for name, text in (("after a key", "on:\n  workflow_dispatch:\r  push:\njobs:\n"),
                           ("after a comment", "on:\n  workflow_dispatch:\n  # by hand\r  push:\njobs:\n"),
                           ("before on:", "name: ci\ron: push\non:\n  workflow_dispatch:\n"),
                           ("before a CRLF", "on:\r\n  workflow_dispatch:\r  push:\r\njobs:\r\n")):
            with self.subTest(name):
                self.assertIsNone(workflow_keys(text))
        self.assertIsNone(workflow_filter(DOCS_IGNORED.replace('docs/**"\n', 'docs/**"\r'), "push", "paths-ignore"))
        for name, text in (("CRLF", DOCS_IGNORED.replace("\n", "\r\n")),
                           ("CRLF, its last LF dropped", "on:\r\n  push:\r\n    branches: [main]\r\n    paths-ignore:\r\n"
                                                         "      - docs/**\r\n      - '**.md'\r"),
                           ("one past the triggers", DOCS_IGNORED + "    steps:\r      - run: x\n")):
            with self.subTest(name):
                self.assertEqual(workflow_keys(text), ["push"])
                self.assertEqual(workflow_keys(text, "push"), ["branches", "paths-ignore"])
                self.assertEqual(workflow_filter(text, "push", "paths-ignore"), ["docs/**", "**.md"])

    def test_the_real_workflows_read_as_their_triggers_say(self) -> None:
        # ludics#974 moved the macOS suites to a workflow with no push trigger, and the base gate
        # reads such a workflow by its file at the tip: `pushless` releases it, while a file the
        # narrow reader refuses (`unparsed`) is read as a push workflow and holds the interim. So
        # the real file must read as its triggers, and skill-scripts.yml must still read as push.
        def keys(name: str) -> list[str] | None:
            with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as f:
                return workflow_keys(f.read())

        self.assertEqual(keys("macos-weekly.yml"), ["schedule", "workflow_dispatch"])
        self.assertIn("push", keys("skill-scripts.yml") or [])

    def test_the_keys_reader_reads_three_forms_and_tells_absent_from_unread(self) -> None:
        self.assertEqual(workflow_keys(PUSHLESS), ["pull_request", "schedule", "workflow_dispatch"])
        self.assertEqual(workflow_keys(DOCS_IGNORED), ["push"])
        self.assertEqual(workflow_keys(DOCS_IGNORED, "push"), ["branches", "paths-ignore"])
        self.assertEqual(workflow_keys("on: push\n"), ["push"])
        self.assertEqual(workflow_keys("on: [push, 'pull_request']\n"), ["push", "pull_request"])
        self.assertEqual(workflow_keys("on: [push]\n", "push"), [], "declared with no keys is an answer")
        self.assertIsNone(workflow_keys(PUSHLESS, "push"), "a mapping that never reached it is not")
        self.assertIsNone(workflow_keys("on: []\n"), "no trigger at all is a misread")
        self.assertIsNone(workflow_keys("on:\n  - push\n"), "a sequence under on: is refused")
        self.assertIsNone(workflow_keys("name: x\njobs: {}\n"), "no on: at all")

    def test_glob_translation_carries_two_stars_and_refuses_the_rest(self) -> None:
        self.assertEqual(glob_ere("docs/**"), "^docs/.*$")
        self.assertEqual(glob_ere("*.md"), "^[^/]*\\.md$")
        for pattern in ("", "!docs/**", "docs/?.md", "[ab].md", "docs/+"):
            self.assertIsNone(glob_ere(pattern), pattern)
        self.assertTrue(paths_ignore_covers(["docs/**", "**.md"], ["docs/a/b.txt", "src/README.md"]))
        self.assertFalse(paths_ignore_covers(["docs/**"], ["docs/a", "src/main.ml"]))
        self.assertFalse(paths_ignore_covers(["**", "[x]"], ["a"]),
                         "an untranslatable pattern fails the whole question, even beside a match")

    def test_the_advisory_ere_reads_posix_classes(self) -> None:
        adv = Matcher("^(claude|Claude Code|github pages docs)$")
        self.assertTrue(adv("Claude Code"))
        self.assertFalse(adv("ci"))
        self.assertTrue(Matcher("^[[:alpha:]]+ docs$")("pages docs"))
        self.assertFalse(Matcher("(unclosed")("anything"), "an ERE grep refuses matches nothing")

    def test_the_advisory_ere_reads_grep_word_anchors(self) -> None:
        # grep -E (BSD and GNU) reads \< and \> as word anchors; Python's re reads literal < and >.
        self.assertTrue(Matcher("\\<claude\\>")("claude review"))
        self.assertTrue(Matcher("^claude\\>")("claude"))
        self.assertFalse(Matcher("\\<claude\\>")("xclaude review"))
        self.assertFalse(Matcher("^claude\\>")("claudex"))


def row(wid: str, concl: str, sha: str, rid: str, created: str = "2026-09-10T00:00:00Z",
        status: str = "completed") -> base.RunRow:
    return base.RunRow(wid, "ci", status, concl, sha, created, f"https://x/{rid}", rid)


class Folding(unittest.TestCase):
    def test_newest_first_breaks_a_same_second_tie_on_the_higher_id(self) -> None:
        rows = [row("1", "success", C, "71"), row("1", "failure", C, "72"),
                row("1", "success", A, "70", "2026-09-09T00:00:00Z")]
        ordered = newest_first(rows, lambda r: r.created_at, lambda r: r.run_id, lambda r: r.line())
        self.assertEqual([r.run_id for r in ordered], ["72", "71", "70"])

    def test_the_fold_keeps_newest_completed_and_newest_judged_apart(self) -> None:
        rows = [row("1", "pending", C, "3", status="in_progress"), row("1", "cancelled", B, "2"),
                row("1", "failure", A, "1"), row("2", "success", C, "9")]
        f1, f2 = base.fold(rows)
        self.assertEqual((f1.status, f1.sha, f1.concl, f1.csha, f1.vconcl, f1.vsha),
                         ("in_progress", C, "cancelled", B, "failure", A))
        self.assertEqual((f2.wfid, f2.vconcl), ("2", "success"))

    def test_records_are_read_as_bash_read_them(self) -> None:
        self.assertEqual(tab_fields("\ta\t\tb\tc\td\te\t", 4), ["a", "b", "c", "d\te"])
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".tsv") as f:
            f.write(f"\n{C}\tpass\tw-1\t2026-09-26T09:00:00Z\n\n{C}\tfail\tw-2\t2026-09-26T10:00:00Z")
        try:
            self.assertEqual([r.rid for r in base.load_records(f.name)], ["w-1", "w-2"])
        finally:
            os.remove(f.name)


# --- in process: the gh calls answered by endpoint, on a fake clock ----------------------------


type Answer = str | tuple[int, str] | list[str] | list[str | tuple[int, str]]


class Endpoints:
    """A gh stand-in for GhSession: answers by the endpoint (the first argument after ``api`` that
    is not an option or an option's value), applies a ``--jq`` filter with jq as gh does, and
    records every endpoint asked. A list answers its items one call at a time, its last from then on:
    a feed that changes between rounds."""

    def __init__(self, answers: dict[str, Answer]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        assert name == "gh" and args[0] == "api", args
        endpoint = ""
        jq = ""
        skip = False
        for i, arg in enumerate(args[1:], 1):
            if skip:
                skip = False
                continue
            if arg in ("-H", "--jq", "-X"):
                if arg == "--jq":
                    jq = args[i + 1]
                skip = True
                continue
            if arg.startswith("-") or endpoint:
                continue
            endpoint = arg
        self.asked.append(endpoint)
        answer = self.answers.get(endpoint)
        if isinstance(answer, list):
            answer = answer[min(self.asked.count(endpoint), len(answer)) - 1]
        if answer is None:
            return proc.Completed(1, "", f"gh: no fixture for {endpoint} (HTTP 404)\n")
        if isinstance(answer, str):
            if jq:
                done = subprocess.run(["jq", "-r", jq], input=answer, capture_output=True, text=True,
                                      check=False)
                return proc.Completed(done.returncode, done.stdout, done.stderr)
            return proc.Completed(0, answer + "\n", "")
        rc, err = answer
        return proc.Completed(rc, "", err)


class FakeClock(FuncClock):
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.t = start
        self.slept: list[float] = []
        super().__init__(time=lambda: self.t, sleep=self._sleep)

    def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds


class _AsClock:
    """A FakeClock as the budget's Clock protocol takes one."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock

    def time(self) -> float:
        return self.clock.time()

    def now(self) -> int:
        return self.clock.now()

    def sleep(self, seconds: float, /) -> None:
        self.clock.sleep(seconds)


def runs(*items: dict[str, object]) -> str:
    out: list[dict[str, object]] = []
    for i, item in enumerate(items):
        r: dict[str, object] = {"workflow_id": 1, "id": 1000 + i, "name": "ci", "status": "completed",
                                "head_sha": "0" * 40,
                                "created_at": f"2026-09-10T00:{59 - i:02d}:00Z",
                                "html_url": f"https://x/{1000 + i}"}
        r.update(item)
        out.append(r)
    return json.dumps({"workflow_runs": out})


def config(repo: str = "o/r", repo_flag: bool = False) -> Config:
    return Config(repo=repo, reviewer="x", round_threshold=None, round_gap=0, api_attempts=1,
                  api_backoff=0, repo_flag=repo_flag)


def fork_of(answers: dict[str, Answer], branch: str) -> dict[str, Answer]:
    """``answers`` (o/r's, branch main) as the fork x/y's answers for ``branch`` (#1526): the
    wrong target, answering as well as the right one would."""
    return {k.replace("repos/o/r", "repos/x/y").replace("commits/main", f"commits/{branch}")
            .replace("branch=main", f"branch={branch}"): v for k, v in answers.items()}


KNOBS = {"SHIP_PR_BASE_ABSENT_GRACE": "300", "SHIP_PR_CHECKS_INTERVAL": "60",
         "SHIP_PR_CHECKS_WAIT": "7200", "SHIP_PR_CHECKS_HEARTBEAT": "600"}


def base_run(answers: dict[str, Answer], args: list[str], *, clock: FakeClock | None = None,
             gate: base.GateRunner | None = None,
             knobs: dict[str, str] | None = None,
             state: str = "", repo: str = "o/r",
             repo_flag: bool = False) -> tuple[int, str, str, Endpoints]:
    gh = Endpoints(answers)
    clock = clock or FakeClock()
    session = GhSession(config(repo, repo_flag), run=gh, sleep=lambda _s: None,
                        budget=Budget(state, _AsClock(clock)) if state else None)
    out, err = io.StringIO(), io.StringIO()
    env = dict(KNOBS, **(knobs or {}))
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main_guard("pr-review.sh", lambda a: base.run(session, a, clock=clock,
                                                                gate=gate, env=env), args)
    return rc, out.getvalue(), err.getvalue(), gh


def world(tip: str, runs_page: str, **more: Answer) -> dict[str, Answer]:
    answers: dict[str, Answer] = {
        "repos/o/r/commits/main": json.dumps({"sha": tip}),
        "repos/o/r/actions/workflows?per_page=100": json.dumps({"workflows": [{"id": 1, "name": "ci"}]}),
        "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10": runs_page,
        "repos/o/r/actions/workflows/1": json.dumps({"path": ".github/workflows/ci.yml"}),
        f"repos/o/r/contents/.github/workflows/ci.yml?ref={tip}": DOCS_IGNORED,
    }
    answers.update(more)
    return answers


class WaitLoop(unittest.TestCase):
    def test_a_covered_tip_is_green_on_the_first_round(self) -> None:
        rc, out, _, gh = base_run(world(C, runs({"conclusion": "success", "head_sha": C})), ["main"])
        self.assertEqual(rc, 0)
        self.assertEqual(out, f"o/r main: green (tip {C[:8]})\n  tip      {C}\n  green    ci — success at {C[:8]}\n")
        self.assertNotIn("repos/o/r/actions/workflows/1", gh.asked, "a covered tip reads no file")

    def test_snapshot_needs_the_waiting_gates_admission_proof_without_polling(self) -> None:
        for shape, page, expected in (
            ("covered", runs({"conclusion": "success", "head_sha": C}), 0),
            ("absent", runs({"conclusion": "success", "head_sha": A}), 4),
            ("pending", runs({"status": "queued", "conclusion": None, "head_sha": C},
                             {"conclusion": "success", "head_sha": A}), 4),
            ("red", runs({"conclusion": "failure", "head_sha": C}), 1),
        ):
            with self.subTest(shape=shape), tempfile.TemporaryDirectory() as state:
                clock = FakeClock()
                answers = world(C, page)
                answers.update({f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                    {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                    f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "src/x.ml"}]})})
                # Even a live coordinator observer must not refuse this one-shot read.
                holder = Budget(state, _AsClock(clock), pid=os.getppid())
                holder.base_claim("o/r", "main")
                try:
                    blocked, _, refusal, unread = base_run(answers, ["main", "--wait=1"], clock=clock, state=state)
                    self.assertEqual(blocked, 2, refusal)
                    self.assertIn("already has a base observer", refusal)
                    self.assertEqual(unread.asked, [], "the control proves this is a foreign live observer")
                    rc, out, err, gh = base_run(answers, ["main", "--snapshot"], clock=clock, state=state)
                    self.assertEqual(rc, expected, out + err)
                    self.assertEqual(clock.slept, [])
                    self.assertEqual(gh.asked.count("repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"), 1)
                finally:
                    holder.release()

    def test_snapshot_preserves_the_paths_ignore_proof(self) -> None:
        answers = world(C, runs({"conclusion": "success", "head_sha": A}),
                        **{f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                            {"total_commits": 1, "behind_by": 0,
                             "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                           f"repos/o/r/commits/{C}?per_page=100": json.dumps(
                               {"files": [{"filename": "docs/notes.md"}]})})
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--snapshot"], clock=clock)
        self.assertEqual(rc, 0, out)
        self.assertIn("paths-ignore of ci", out)
        self.assertEqual(clock.slept, [])

    def test_snapshot_refuses_a_folded_paths_ignore_item(self) -> None:
        # The folded filter ignores the one path "release - notes.md", so notes.md is owed a run (#1930).
        for indent, expected in (("      ", 0), ("        ", 4)):
            with self.subTest(indent=indent):
                answers = world(C, runs({"conclusion": "success", "head_sha": A}), **{
                    f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}":
                        f"on:\n  push:\n    paths-ignore:\n      - release\n{indent}- notes.md\n",
                    f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                        {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                    f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "notes.md"}]})})
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, expected, out + err)
                self.assertEqual("within the paths-ignore of ci" in out, expected == 0, out)

    def test_snapshot_positive_paths(self) -> None:
        direct = "on:\n  push:\n    paths: "
        alias = "on:\n  pull_request:\n    paths: &inputs [lean/**, 'src/*.ml']\n  push:\n    paths: *inputs"
        for text, path, expected, note in (
            (direct + "[lean/**, 'src/*.ml']", "src/sub/a.ml", 0, "outside the paths filter of ci"),
            (direct.replace("on:", "on: # triggers") + "[src/**]", "docs/a", 0, "outside the paths filter"),
            (direct + "\n      - release\n        - notes.md", "release - notes.md", 4, "one path per list item"),
            (direct + "&inputs\n      - lean/**\n      - lakefile.toml", "lakefile.toml", 4, ""),
            (alias, "docs/index.md", 0, "outside the paths filter of ci"),
            (alias, "src/a.ml", 4, ""),
            (alias.replace("&inputs", "&other"), "docs/a", 4, "unresolved or ambiguous paths alias"),
            (alias.replace("  push:", "  push:\n    branches: &inputs [main]"), "docs/a", 4, "ambiguous"),
            (direct + "*inputs\n  pull_request:\n    paths: &inputs [src/**]", "docs/a", 4, "alias"),
            (direct + "[*inputs]", "docs/a", 4, "alias"),
            (direct + "[]", "docs/a", 4, "empty paths"),
            (direct + "['**/*.lean']", "Root.lean", 4, ""),
            (direct + "[src/**/*.ml]", "src/a.ml", 4, ""),
            (direct + "[src/**/*.ml]", "src/a/b.ml", 4, ""),
            (direct + "[src/**/*.ml]", "docs/a.ml", 0, "outside the paths filter of ci"),
            (direct + "[src/**]", ".github/workflows/other.yml", 0, "outside the paths filter of ci"),
            (direct + "[.github/workflows/*.yml]", ".github/workflows/other.yml", 4, ""),
            (direct + "[src/**]", "docs/a\nb", 4, ""),
            (direct + "[src/**, '!src/tmp/**']", "docs/a", 4, "! negation"),
            (direct + "[src/**, 'test/?']", "docs/a", 4, "unsupported paths pattern"),
        ):
            with self.subTest(text=text, path=path):
                answers = world(C, runs({"conclusion": "success", "head_sha": A}), **{
                    "repos/o/r/actions/workflows?per_page=100": json.dumps({"workflows": [
                        {"id": 1, "name": "ci"},
                        {"id": 2, "name": "other", "path": ".github/workflows/other.yml",
                         "state": "disabled_manually"}]}),
                    f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}": text,
                    f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                        {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                    f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": path}]})})
                clock = FakeClock()
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"], clock=clock)
                self.assertEqual(rc, expected, out + err)
                self.assertEqual(clock.slept, [])
                if note:
                    self.assertIn(note, out + err)

    def test_snapshot_mixed_filters_need_both_proofs(self) -> None:
        answers = world(C, runs({"conclusion": "success", "head_sha": A}), **{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/lint.yml"}),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": runs(
                {"workflow_id": 2, "name": "lint", "conclusion": "success", "head_sha": A}),
            f"repos/o/r/contents/.github/workflows/lint.yml?ref={C}": "on:\n  push:\n    paths: [docs/*.md]",
            f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]})})
        for path, expected in (("docs/a.txt", 0), ("docs/a.md", 4), ("src/a.ml", 4)):
            with self.subTest(path=path):
                answers[f"repos/o/r/commits/{C}?per_page=100"] = json.dumps({"files": [{"filename": path}]})
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, expected, out + err)
                if expected == 0:
                    self.assertIn("within the paths-ignore of ci", out)
                    self.assertIn("outside the paths filter of lint", out)

    def test_only_active_workflows_hold_a_snapshot_paths_ignore_proof(self) -> None:
        # A second workflow with no push run on the branch: disabled, it can create no run, so it
        # is no newcomer and the paths-ignore proof settles; active, it still holds the read; with
        # no state key at all, it is listed (and so holds) as before.
        for shape, extra, expected in (
            ("disabled", {"state": "disabled_manually"}, 0),
            ("active", {"state": "active"}, 4),
            ("no state", {}, 4),
        ):
            with self.subTest(shape=shape):
                answers = world(C, runs({"conclusion": "success", "head_sha": A}),
                                **{f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                                    {"total_commits": 1, "behind_by": 0,
                                     "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                                   f"repos/o/r/commits/{C}?per_page=100": json.dumps(
                                       {"files": [{"filename": "docs/notes.md"}]}),
                                   "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10":
                                       json.dumps({"workflow_runs": []})})
                answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps(
                    {"workflows": [{"id": 1, "name": "ci", "state": "active"},
                                   dict({"id": 2, "name": "stale"}, **extra)]})
                clock = FakeClock()
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"], clock=clock)
                self.assertEqual(rc, expected, out + err)
                self.assertEqual(clock.slept, [])
                asked = "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10" in gh.asked
                self.assertEqual(asked, shape != "disabled", gh.asked)
                if expected == 0:
                    self.assertIn("paths-ignore of ci", out)
                    self.assertNotIn("stale", out)

    def test_snapshot_cannot_poll(self) -> None:
        rc, _, err, gh = base_run({}, ["main", "--snapshot", "--wait=3"])
        self.assertEqual(rc, 2)
        self.assertIn("cannot be combined", err)
        self.assertEqual(gh.asked, [])

    def test_the_positional_words_name_repo_and_branch_by_count(self) -> None:
        # #1526: (words, configured repo, from --repo?) -> (repo, branch). The first rows are the
        # negative controls the fix must keep: with no repo configured the first slashed word is
        # the repo, and a slashed branch after a named repo, or alone after --repo, is the branch.
        for words, repo, flag, expected in (
            ([], "", False, ("", "")),
            (["o/r"], "", False, ("o/r", "")),
            (["o/r", "main"], "", False, ("o/r", "main")),
            (["main", "o/r"], "", False, ("o/r", "main")),
            (["o/r", "claude/x"], "", False, ("o/r", "claude/x")),
            (["main"], "o/r", True, ("o/r", "main")),
            (["claude/x"], "o/r", True, ("o/r", "claude/x")),
            (["o/r"], "o/r", True, ("o/r", "o/r")),
            (["O/R", "main"], "o/r", True, ("O/R", "main")),
            (["o/r", "claude/x"], "o/r", True, ("o/r", "claude/x")),
            (["o/r", ""], "o/r", True, ("o/r", "")),
            # REPO= in the environment is a default the command's own word overrides.
            (["main"], "o/r", False, ("o/r", "main")),
            (["x/y"], "o/r", False, ("x/y", "")),
            (["x/y", "main"], "o/r", False, ("x/y", "main")),
            (["main", "x/y"], "o/r", False, ("x/y", "main")),
            (["x/y", "o/r"], "o/r", False, ("x/y", "o/r")),
        ):
            with self.subTest(words=words, repo=repo, flag=flag):
                self.assertEqual(base.positional_target(words, repo, flag), expected)
        for words, repo, flag, said in (
            (["x/y", "main"], "o/r", True, "x/y names the repository and --repo names o/r"),
            (["main", "x/y"], "o/r", True, "x/y names the repository and --repo names o/r"),
            (["x/y", ""], "o/r", True, "x/y names the repository and --repo names o/r"),
            # Position alone names the repo: --repo matching the second word does not swap them.
            (["x/y", "o/r"], "o/r", True, "x/y names the repository and --repo names o/r"),
            (["main", "dev"], "", False, "main and dev are two branches"),
            (["o/r", "main", "dev"], "", False, "at most [owner/name] [branch], got 3 words"),
        ):
            with self.subTest(words=words, repo=repo, flag=flag), self.assertRaises(cli.Exit) as caught:
                base.positional_target(words, repo, flag)
            self.assertEqual(caught.exception.rc, 2)
            self.assertIn(said, caught.exception.message)

    def test_an_explicit_repo_is_never_read_as_a_branch_of_the_configured_one(self) -> None:
        # #1526: under REPO=x/y, `base o/r main` read x/y's main. After --repo the disagreement is
        # refused before any read; the configured repo named again beside a branch is that repo.
        rc, out, err, gh = base_run({}, ["x/y", "main"], repo_flag=True)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("base: x/y names the repository and --repo names o/r", err)
        self.assertEqual(gh.asked, [])
        rc, out, _, gh = base_run(world(C, runs({"conclusion": "success", "head_sha": C})), ["o/r", "main"],
                                  repo_flag=True)
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith(f"o/r main: green (tip {C[:8]})"), out)
        self.assertIn("repos/o/r/commits/main", gh.asked)

    def test_a_repo_word_overrides_repo_from_the_environment(self) -> None:
        # #1526, the integration loop's `base o/r [--wait]` under an exported REPO=x/y: x/y answers
        # green for a branch called o/r at tip C, o/r's main is green at tip B. The verdict is
        # o/r's, and x/y is never read.
        answers = dict(fork_of(world(C, runs({"conclusion": "success", "head_sha": C})), "o/r"),
                       **world(B, runs({"conclusion": "success", "head_sha": B})),
                       **{"repos/o/r": json.dumps({"default_branch": "main"})})
        for args in (["o/r"], ["o/r", "main"], ["main", "o/r"]):
            with self.subTest(args=args):
                rc, out, err, gh = base_run(answers, args, repo="x/y")
                self.assertEqual((rc, err), (0, ""), out)
                self.assertTrue(out.startswith(f"o/r main: green (tip {B[:8]})"), out)
                self.assertFalse([e for e in gh.asked if e.startswith("repos/x/y")], gh.asked)

    def test_the_absence_grace_settles_on_the_clock_and_not_before(self) -> None:
        answers = world(C, runs({"conclusion": "success", "head_sha": A}),
                        **{f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                            {"total_commits": 1, "behind_by": 0,
                             "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                           f"repos/o/r/commits/{C}?per_page=100": json.dumps(
                               {"files": [{"filename": "src/main.ml"}]})})
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900"], clock=clock,
                                 knobs={"SHIP_PR_BASE_ABSENT_GRACE": "120", "SHIP_PR_CHECKS_INTERVAL": "30"})
        self.assertEqual(rc, 0, out)
        self.assertIn("(waited 2 min: no run for the tip appeared", out)
        self.assertEqual(clock.slept, [30, 30, 30, 30], "four rounds of thirty seconds spend the grace")

    def test_a_pause_ends_with_the_absence_grace(self) -> None:
        """A round the absence grace alone holds is read again at its end, not a backoff step past it
        (its third pause was 240 s)."""
        green: dict[str, object] = {"conclusion": "success", "id": 1}
        stopped: dict[str, object] = {"conclusion": "cancelled", "head_sha": C, "id": 9}
        going: dict[str, object] = {"status": "in_progress", "conclusion": None, "head_sha": C, "id": 9}
        unproven: dict[str, Answer] = {f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
            {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
            f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "src/main.ml"}]})}
        # The clock starts at 08:00:00Z: this run of the tip dates it 20 s old.
        dated = runs({**green, "head_sha": C, "created_at": "2027-01-15T07:59:40Z"})
        for name, answers, wait, code, slept, says in (
            ("no run for the tip", world(C, runs({**green, "head_sha": A}), **unproven), 900, 0, [60, 120, 120],
             "(waited 5 min: no run for the tip appeared"),
            ("the tip's own run stopped", world(C, runs(stopped, {**green, "head_sha": A})), 900, 4, [60, 120, 120],
             "no replacement appeared within the grace"),
            ("a workflow with no run yet", world(C, dated, **newcomer()), 900, 0, [60, 120, 100], "green (tip"),
            ("the wait's own end is sooner", world(C, runs({**green, "head_sha": A}), **unproven), 200, 4, [60, 120, 20],
             "ceiling of 3 min reached"),
            ("control: a run in flight is not held by the grace", world(C, runs(going)), 600, 4, [60, 120, 240, 180],
             "ceiling of 10 min reached"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as state:
                clock = FakeClock()
                rc, out, err, _ = base_run(answers, ["main", f"--wait={wait}"], clock=clock, state=state)
                self.assertEqual((rc, clock.slept), (code, slept), out + err)
                self.assertIn(says, out)

    def test_a_ceiling_just_past_the_grace_promises_no_round(self) -> None:
        """Which round settles depends on what else holds the wait, so the warning names the margin alone."""
        def at(sha: str, rid: int, day: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": f"2027-01-{day}:00:00Z", **more}
        green = at(A, 5, "15T06")
        going = at(B, 6, "15T07", status="in_progress", conclusion=None)
        unproven: dict[str, Answer] = {f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "src/x.ml"}]})}
        for sha in (A, B):
            unproven[f"repos/o/r/compare/{sha}...{C}?per_page=250"] = json.dumps(
                {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": sha}]}]})
        for name, pages, slept in (
            ("nothing else holds it", [runs(green)], [60, 120, 120]),
            ("an older run finishes during the last pause", [runs(going, green)] * 3 + [runs(at(B, 6, "15T07"), green)], [60, 120, 121]),
            ("a stale page at the grace's end", [runs(green)] * 3 + [runs(at(H, 2, "10T06")), runs(green)], [60, 120, 120, 1]),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as state:
                answers = world(C, "", **unproven)
                answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = pages
                clock = FakeClock()
                rc, out, err, _ = base_run(answers, ["main", "--wait=301"], clock=clock, state=state)
                self.assertEqual((rc, clock.slept), (0, slept), out + err)
                self.assertIn("base: --wait=301 is inside the 300s absence grace's own round"
                              " (SHIP_PR_BASE_ABSENT_GRACE=300, SHIP_PR_CHECKS_INTERVAL=60). That leaves less than one"
                              " poll interval of margin after the grace, and a tip that moves restamps the grace, which can"
                              " use the margin up. Size it from the two knobs instead: --wait=360 or more", err)

    def test_a_docs_only_tip_settles_without_the_clock(self) -> None:
        answers = world(C, runs({"conclusion": "success", "head_sha": A}),
                        **{f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                            {"total_commits": 1, "behind_by": 0,
                             "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                           f"repos/o/r/commits/{C}?per_page=100": json.dumps(
                               {"files": [{"filename": "docs/notes.md"}]})})
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900"], clock=clock)
        self.assertEqual(rc, 0, out)
        self.assertIn("paths-ignore of ci, so no run for it is coming", out)
        self.assertEqual(clock.slept, [])

    def test_the_ceiling_caps_the_last_sleep(self) -> None:
        clock = FakeClock()
        page = runs({"status": "in_progress", "conclusion": None, "head_sha": C})
        with tempfile.TemporaryDirectory() as state:
            rc, out, err, _ = base_run(world(C, page), ["main", "--wait=70"], clock=clock, state=state)
        self.assertEqual(rc, 4)
        self.assertIn("NO VERDICT for the tip", out)
        self.assertEqual(clock.slept, [60, 10], "the last sleep is what is left of the ceiling")
        self.assertEqual(
            [line for line in err.splitlines() if "next poll" in line],
            ["pr-review.sh: base o/r main: next poll at 08:01:10Z (polling backoff while push CI is in flight)"],
        )

    def test_a_stale_page_between_rounds_is_read_again(self) -> None:
        """ludics-lite#550: round one sees the tip's run in flight, round two's page holds only a
        weeks-old green, round three the tip's own green. Round two is not settled on."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, **more}
        fly = at(C, 9, "2026-10-05T10:30:00Z", status="in_progress", conclusion=None)
        prev = at(B, 8, "2026-10-05T10:00:00Z")
        stale = at(A, 4, "2026-09-24T09:00:00Z")
        answers = world(C, "", **{
            f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
            f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "src/x.ml"}]})})
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
            runs(fly, prev), runs(stale), runs(at(C, 9, "2026-10-05T10:30:00Z"), prev)]
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900"], clock=clock,
                                 knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, f"o/r main: green (tip {C[:8]})\n  tip      {C}\n  green    ci — success at {C[:8]}\n")
        self.assertEqual(len(clock.slept), 2, "three rounds")

    def test_a_judged_run_older_than_an_earlier_rounds_contradicts_it(self) -> None:
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, **more}
        answers = world(C, "")
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
            runs(at(B, 9, "2026-10-05T10:30:00Z", status="queued", conclusion=None),
                 at(A, 8, "2026-10-05T10:00:00Z")),
            runs(at(H, 4, "2026-09-24T09:00:00Z"))]
        rc, out, _, _ = base_run(answers, ["main", "--wait=200"], knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 4, out)
        self.assertIn("(this round's runs page contradicts an earlier round's: ci's newest judged run is"
                      f" run 4 at {H[:8]}, older than run 8 at {A[:8]}, which an earlier round judged by"
                      " — a stale read", out)
        # The same rows, at the same instant, re-read: the same judged run, and no contradiction.
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
            runs(at(B, 9, "2026-10-05T10:30:00Z", status="queued", conclusion=None),
                 at(A, 8, "2026-10-05T10:00:00Z"))]
        rc, out, _, _ = base_run(answers, ["main", "--wait=200"], knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertNotIn("contradicts", out)

    def test_a_tip_run_gone_from_the_page_alone_contradicts_it(self) -> None:
        """ludics-lite#550, the tip-run half on its own: round two's page drops only the tip's run
        in flight while its newest judged run stays the same, so only the lost run tells the stale
        page apart. Settled on, round two would be an absence green trailing the tip."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, **more}
        fly = at(C, 9, "2026-10-05T10:30:00Z", status="in_progress", conclusion=None)
        prev = at(B, 8, "2026-10-05T10:00:00Z")
        answers = world(C, "", **{
            f"repos/o/r/compare/{B}...{C}?per_page=250": json.dumps(
                {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": B}]}]}),
            f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "src/x.ml"}]})})
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
            runs(fly, prev), runs(prev), runs(at(C, 9, "2026-10-05T10:30:00Z"), prev)]
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900"], clock=clock,
                                 knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, f"o/r main: green (tip {C[:8]})\n  tip      {C}\n  green    ci — success at {C[:8]}\n")
        self.assertEqual(len(clock.slept), 2, "three rounds")

    def test_a_page_with_no_judged_run_where_one_was_contradicts_it(self) -> None:
        """ludics-lite#550, the empty half: a second workflow's page comes back empty after a round
        that judged on it. Settled on as that workflow's absence, it would be a green that never
        names it; its run in flight is a red."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, **more}

        def lint(*items: dict[str, object]) -> str:
            return runs(*[dict(i, workflow_id=2, name="lint") for i in items])
        answers = world(C, runs(at(C, 20, "2026-10-05T11:00:00Z")), **{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/lint.yml"}),
            f"repos/o/r/contents/.github/workflows/lint.yml?ref={C}": DOCS_IGNORED.replace(
                "name: ci", "name: lint")})
        answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = [
            lint(at(B, 9, "2026-10-05T10:30:00Z", status="queued", conclusion=None),
                 at(A, 8, "2026-10-05T10:00:00Z")),
            lint(),
            lint(at(B, 9, "2026-10-05T10:30:00Z", conclusion="failure"), at(A, 8, "2026-10-05T10:00:00Z"))]
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900"], clock=clock,
                                 knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 1, out)
        self.assertIn(f"RED      lint — failure at {B[:8]}", out)
        self.assertEqual(len(clock.slept), 2, "three rounds")

    def test_a_rerun_of_a_judged_run_is_not_a_stale_page(self) -> None:
        """A run an earlier round judged by, re-run (its ``run_attempt`` up) and the re-run
        cancelled, leaves an older run the newest judged one. That is the branch's history moving,
        not a stale page: the docs-only tip settles through paths-ignore as it would have on a
        first read, rather than waiting out its ceiling. The re-run seen at its OLD attempt is
        still a contradiction."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, **more}

        def lint(*items: dict[str, object]) -> str:
            return runs(*[dict(i, workflow_id=2, name="lint") for i in items])
        judged = at(B, 9, "2026-10-05T10:30:00Z", run_attempt=1)
        rerun = at(B, 9, "2026-10-05T10:30:00Z", run_attempt=2, conclusion="cancelled")
        prev = at(A, 8, "2026-10-05T10:00:00Z", run_attempt=1)
        answers = world(C, "", **{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/lint.yml"}),
            f"repos/o/r/contents/.github/workflows/lint.yml?ref={C}": DOCS_IGNORED.replace(
                "name: ci", "name: lint"),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": [
                lint(at(C, 20, "2026-10-05T11:00:00Z", status="in_progress", conclusion=None)),
                lint(at(C, 20, "2026-10-05T11:00:00Z"))],
            f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
            f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "docs/x.md"}]})})
        page = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        answers[page] = [runs(judged, prev), runs(rerun, prev)]
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900"], clock=clock)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("contradicts", out)
        self.assertIn(f"green    ci — success at {A[:8]}", out)
        self.assertIn("paths-ignore of ci, so no run for it is coming", out)
        self.assertEqual(len(clock.slept), 1, "two rounds")
        # The same run at its earlier attempt, after its re-run was seen in flight: a stale page,
        # which would otherwise settle on the absence grace.
        running = dict(rerun, status="in_progress", conclusion=None)
        answers[page] = [runs(judged, prev), runs(running, prev), runs(judged, prev)]
        answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = [
            lint(at(C, 20, "2026-10-05T11:00:00Z", status="in_progress", conclusion=None)),
            lint(at(C, 20, "2026-10-05T11:00:00Z"))]
        rc, out, _, _ = base_run(answers, ["main", "--wait=200"], knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 4, out)
        self.assertIn(f"ci's run 9 at {B[:8]} reads at attempt 1, where an earlier round read attempt 2", out)

    def test_a_deeper_page_staler_than_the_page_of_ten_keeps_the_ten(self) -> None:
        """A full page of ten with no green row is read a hundred deep. When the deeper read is
        the staler one (the tip's red run missing from it, an older green below), the page of ten
        stands: its red is not traded for the green, and the round says it is a stale read."""
        red: list[dict[str, object]] = [{"conclusion": "failure", "head_sha": C if i == 0 else A}
                                        for i in range(10)]
        older: list[dict[str, object]] = [{"conclusion": "failure", "head_sha": A} for _ in range(11)]
        ten = runs(*red)
        deeper = json.loads(runs(*older, {"conclusion": "success", "head_sha": B}))
        for row in deeper["workflow_runs"]:
            row["id"] += 1
        answers = world(C, ten, **{
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": json.dumps(deeper)})
        rc, out, _, _ = base_run(answers, ["main"])
        self.assertEqual(rc, 1, out)
        self.assertIn(f"RED      ci — failure at {C[:8]}", out)
        self.assertIn("ci's run 1000 on the page of ten is not on the deeper page", out)
        # A deeper page holding every run of the ten reads as before: deeper.
        fresh = json.loads(ten)
        fresh["workflow_runs"] += deeper["workflow_runs"][10:]
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100"] = json.dumps(fresh)
        rc, out, _, _ = base_run(answers, ["main"])
        self.assertEqual(rc, 1, out)
        self.assertNotIn("deeper page", out)

    def test_a_round_that_waited_a_quota_hold_out_is_read_again(self) -> None:
        """A quota hold waited out between a round's reads makes its pages older than its end: a
        red read before the hold, re-run green during it, is not the verdict. The round is read
        again whole, as the checks gate reads its own."""
        state = os.path.realpath(tempfile.mkdtemp(prefix="ludics-base-state."))
        self.addCleanup(shutil.rmtree, state, True)
        page = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        answers = world(C, "")
        answers[page] = [runs({"conclusion": "failure", "head_sha": C, "id": 9, "run_attempt": 1}),
                         runs({"conclusion": "success", "head_sha": C, "id": 9, "run_attempt": 2})]
        gh = Endpoints(answers)
        clock = FakeClock()
        budget = Budget(state, _AsClock(clock))

        def run(name: str, args: Sequence[str]) -> proc.Completed:
            done = gh(name, args)
            if page in args and gh.asked.count(page) == 1:
                budget.waited = True  # the hold this read waited out
            return done
        session = GhSession(config(), run=run, sleep=lambda _s: None, budget=budget)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main_guard("pr-review.sh", lambda a: base.run(session, a, clock=clock, env=dict(KNOBS)),
                                ["main", "--wait=900"])
        self.assertEqual(rc, 0, out.getvalue() + err.getvalue())
        self.assertEqual(out.getvalue(), f"o/r main: green (tip {C[:8]})\n  tip      {C}\n  green    ci — success at {C[:8]}\n")
        self.assertIn("a quota hold was waited out inside this round's reads; reading the round again",
                      err.getvalue())
        self.assertEqual(gh.asked.count(page), 2)

    def test_a_settle_on_absence_keeps_its_pages_and_only_the_newest(self) -> None:
        state = os.path.realpath(tempfile.mkdtemp(prefix="ludics-base-state."))
        self.addCleanup(shutil.rmtree, state, True)
        pages = os.path.join(state, "base-pages")
        os.makedirs(pages)
        for i in range(base.KEPT_PAGES + 3):
            with open(os.path.join(pages, f"{1_700_000_000 + i}.1.o~r.txt"), "w", encoding="utf-8") as f:
                f.write("old\n")
        with open(os.path.join(pages, "notes"), "w", encoding="utf-8") as f:
            f.write("not ours\n")
        page = runs({"conclusion": "success", "head_sha": A, "id": 77})
        answers = world(C, page, **{
            f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
            f"repos/o/r/commits/{C}?per_page=100": json.dumps({"files": [{"filename": "src/x.ml"}]})})
        rc, out, err, _ = base_run(answers, ["main", "--wait=900"], state=state,
                                   knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 0, out + err)
        kept = sorted(n for n in os.listdir(pages) if n.endswith(".txt"))
        self.assertEqual(len(kept), base.KEPT_PAGES, "the newest are kept")
        self.assertIn("notes", os.listdir(pages), "a file not of this shape is left alone")
        newest = os.path.join(pages, kept[-1])
        self.assertIn(f"kept the runs pages it read in {newest} (ludics-lite#550)", err)
        with open(newest, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("## repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10\n" + page, text)
        self.assertIn(f"tip {C}", text)

    def test_an_unknown_read_is_exit_three_with_the_reason(self) -> None:
        answers = world(C, runs())
        answers["repos/o/r/actions/workflows?per_page=100"] = (1, "gh: Server Error (HTTP 500)\n")
        rc, _, err, _ = base_run(answers, ["main"])
        self.assertEqual(rc, 3)
        self.assertIn("could not read o/r's workflow list (gh: Server Error (HTTP 500));", err)


PULL = json.dumps([{"number": 7, "merged_at": "2026-09-26T08:00:53Z", "merge_commit_sha": C,
                    "head": {"sha": H, "ref": "claude/topic"}, "base": {"ref": "main"}}])
MERGE = json.dumps({"parents": [{"sha": B}, {"sha": H}],
                    "commit": {"committer": {"email": "noreply@github.com"},
                               "verification": {"verified": True}}})


def pushless_world() -> dict[str, Answer]:
    return world(C, runs({"conclusion": "success", "head_sha": A}), **{
        f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}": PUSHLESS,
        f"repos/o/r/commits/{C}": MERGE,
        f"repos/o/r/commits/{C}/pulls?per_page=100": PULL,
        f"repos/o/r/actions/runs?head_sha={H}&per_page=100": json.dumps({"workflow_runs": [
            {"created_at": "2026-09-26T07:41:00Z", "id": 8001, "workflow_id": 1, "status": "completed",
             "conclusion": "success"}]}),
        "repos/o/r/actions/runs/8001/jobs?per_page=100": json.dumps(
            {"jobs": [{"name": "build", "conclusion": "success"}]}),
    })


def gate_stub(verdict: str, line: str, *, refuse: str = "") -> base.GateRunner:
    """Source (a)'s gate, answered: its VERDICT and build-signal line, or a refusal of its own gh
    call (which ends the command, as it ends the gate)."""
    def gate(_num: str) -> base.GateSignal | None:
        if refuse:
            raise GhRefusedOwn(refuse)
        return base.GateSignal(verdict, line)
    return gate


ADVISORY = "# comments aside\n^(claude|Claude Code|github pages docs)$\n^bash 3\\.2 suites, .* \\(macos\\)$\n"


class AdvisoryRed(unittest.TestCase):
    """``--advisory-red`` (the fleet-worker gate's, ludics-lite#651): a run red only in jobs the
    repository's advisory list names is out of the verdict."""

    def test_advisory_only_needs_a_red_every_red_advisory_and_every_other_job_passed(self) -> None:
        def mac(name: str) -> bool:
            return name.endswith("(macos)")
        self.assertEqual(base.advisory_only([("a (macos)", "failure"), ("b (macos)", "cancelled"),
                                             ("u", "success"), ("v", "skipped")], mac),
                         ([("a (macos)", "failure")], ""))
        self.assertEqual(base.advisory_only([("a (macos)", "failure"), ("u", "timed_out")], mac),
                         ([], "u (timed_out) is not advisory"))
        self.assertEqual(base.advisory_only([("a (macos)", "failure"), ("u", "cancelled")], mac),
                         ([], "u (cancelled) did not pass"))
        self.assertEqual(base.advisory_only([("a (macos)", "success")], mac),
                         ([], "no job in its run concluded red"))
        self.assertEqual(base.advisory_only([("", "failure")], lambda _n: True),
                         ([], "a job with no name (failure) is not advisory"))

    def _world(self) -> dict[str, Answer]:
        """ci red at the tip only in a macOS job; lint's tip run in flight on round one and green
        from round two on."""
        def lint(**more: object) -> str:
            return runs({"workflow_id": 2, "id": 2000, "name": "lint", "head_sha": C, **more})
        return world(C, runs({"conclusion": "failure", "head_sha": C}), **{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": [
                lint(status="in_progress", conclusion=None), lint(conclusion="success")],
            "repos/o/r/actions/runs/1000/jobs?per_page=100": json.dumps({"jobs": [
                {"name": "bash 3.2 suites, a (macos)", "conclusion": "failure"},
                {"name": "fixtures (ubuntu)", "conclusion": "success"}]}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY,
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/lint.yml"}),
            f"repos/o/r/contents/.github/workflows/lint.yml?ref={C}": DOCS_IGNORED,
        })

    def test_an_advisory_only_red_at_the_tip_does_not_end_the_wait(self) -> None:
        """Why it is ``base``'s flag and not the gate's reading of the red: a red at the tip ends
        the wait at once, before lint's own run has judged the tip. Under the flag the wait goes
        on to lint's verdict, and the green carries the job in the file."""
        clock = FakeClock()
        rc, out, _, gh = base_run(self._world(), ["main", "--wait=900"], clock=clock)
        self.assertEqual(rc, 1, out)
        self.assertEqual(clock.slept, [], "the red at the tip ended the wait on round one")
        self.assertNotIn("repos/o/r/contents/.github/ship-pr-advisory-checks", gh.asked)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "advisory-red.json")
            clock = FakeClock()
            rc, out, _, gh = base_run(self._world(), ["main", "--wait=900", "--advisory-red", path], clock=clock)
            self.assertEqual(rc, 0, out)
            self.assertEqual(clock.slept, [60], "the wait went on to lint's verdict")
            self.assertIn(f"  advisory-red  ci — failure at {C[:8]}", out)
            self.assertIn("only in advisory job(s): bash 3.2 suites, a (macos) (failure)", out)
            self.assertIn(f"  green    lint — success at {C[:8]}", out)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), [{"workflow": "ci", "sha": C, "run": "1000",
                                                 "job": "bash 3.2 suites, a (macos)", "conclusion": "failure"}])
            self.assertEqual(gh.asked.count("repos/o/r/contents/.github/ship-pr-advisory-checks"), 1,
                             "the list is read once, the first time a red needs it")

    def test_a_rerun_is_judged_by_its_own_attempts_jobs(self) -> None:
        """A re-run keeps the run id and raises ``run_attempt``: round one's advisory-only attempt
        is no evidence for round two's attempt, which failed a required job (the local review's
        finding: jobs remembered by run id alone admitted it)."""
        world = self._world()
        world["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
            runs({"conclusion": "failure", "head_sha": C, "run_attempt": 1}),
            runs({"conclusion": "failure", "head_sha": C, "run_attempt": 2})]
        world["repos/o/r/actions/runs/1000/attempts/1/jobs?per_page=100"] = world.pop(
            "repos/o/r/actions/runs/1000/jobs?per_page=100")
        world["repos/o/r/actions/runs/1000/attempts/2/jobs?per_page=100"] = json.dumps({"jobs": [
            {"name": "bash 3.2 suites, a (macos)", "conclusion": "success"},
            {"name": "fixtures (ubuntu)", "conclusion": "failure"}]})
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "advisory-red.json")
            rc, out, _, gh = base_run(world, ["main", "--wait=900", "--advisory-red", path], clock=FakeClock())
        self.assertEqual(rc, 1, out)
        self.assertIn("failed job(s): fixtures (ubuntu) (failure)", out)
        self.assertIn("not an advisory-only red: fixtures (ubuntu) (failure) is not advisory", out)
        self.assertIn("repos/o/r/actions/runs/1000/attempts/2/jobs?per_page=100", gh.asked)

    def test_an_older_advisory_only_red_does_not_hold_the_interim(self) -> None:
        """Under ``--interim`` (the gate's read) the tip's own run is in flight over an older run
        red only in an advisory job: the interim's own read of the older runs takes the same
        reading as the fold (review round 1: it counted the raw failure and held the gate to its
        ceiling). Without the flag the older red holds the interim, as before."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created,
                    "run_attempt": 1, **more}
        fly = at(C, 10, "2026-10-05T10:30:00Z", status="in_progress", conclusion=None)
        red = at(B, 9, "2026-10-05T10:20:00Z", conclusion="failure")
        prev = at(A, 8, "2026-10-05T10:00:00Z")
        answers = pushless_world()
        answers.update({
            f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}": DOCS_IGNORED,
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10": runs(fly, red, prev),
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": runs(fly, red, prev),
            "repos/o/r/actions/runs/10": json.dumps({"status": "in_progress"}),
            "repos/o/r/actions/runs/9/attempts/1/jobs?per_page=100": json.dumps({"jobs": [
                {"name": "bash 3.2 suites, a (macos)", "conclusion": "failure"},
                {"name": "fixtures (ubuntu)", "conclusion": "success"}]}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY,
        })
        head = gate_stub("green", "o/r#7 @eeeeeeee: green — 1 build checks passed")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "advisory-red.json")
            rc, out, _, _ = base_run(answers, ["main", "--wait=900", "--interim", "--advisory-red", path],
                                     clock=FakeClock(), gate=head, knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
            self.assertEqual(rc, 0, out)
            self.assertIn(f"green, interim (tip {C[:8]}", out)
            self.assertIn(f"  advisory-red  ci — failure at {B[:8]}", out)
            with open(path, encoding="utf-8") as f:
                self.assertEqual([(r["job"], r["sha"], r["run"]) for r in json.load(f)],
                                 [("bash 3.2 suites, a (macos)", B, "9")], "named once, not once per read")
            self.assertEqual(out.count("  advisory-red  "), 1, out)
            # The tip's own green over it is the fold's verdict, so the interim's read alone meets the red.
            page = runs(fly, at(C, 7, "2026-10-05T10:25:00Z"), red, prev)
            for size in (10, 100):
                answers[f"repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page={size}"] = page
            rc, out, _, _ = base_run(answers, ["main", "--wait=900", "--interim", "--advisory-red", path],
                                     clock=FakeClock(), gate=head, knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
            self.assertEqual(rc, 0, out)
            self.assertIn(f"  green    ci — success at {C[:8]}", out)
            self.assertIn(f"  advisory-red  ci — failure at {B[:8]} (2026-10-05T10:20:00Z), its newest judged push run"
                          " at an older commit, only in advisory job(s): bash 3.2 suites, a (macos) (failure)  ", out)
            with open(path, encoding="utf-8") as f:
                self.assertEqual([(r["sha"], r["run"]) for r in json.load(f)], [(B, "9")])
        rc, out, _, _ = base_run(answers, ["main", "--wait=120", "--interim"], clock=FakeClock(), gate=head,
                                 knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertNotEqual(rc, 0, out)
        self.assertNotIn("green, interim", out)

    def test_the_flag_takes_a_file(self) -> None:
        rc, _, err, _ = base_run(self._world(), ["main", "--advisory-red"])
        self.assertEqual(rc, 2)
        self.assertIn("base: --advisory-red takes a file", err)

    def test_a_path_in_a_work_tree_or_a_file_it_never_wrote_is_refused_before_any_read(self) -> None:
        """#704: a coordinator passed the checkout's own ``.github/ship-pr-advisory-checks`` and the
        green replaced it with ``[]``. The flag names an OUTPUT; such a path is exit 2, unwritten,
        with nothing asked of the API."""
        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "checkout")
            os.makedirs(os.path.join(tree, ".github"))
            os.makedirs(os.path.join(tree, ".git"))
            listed = os.path.join(tree, ".github", "ship-pr-advisory-checks")
            os.makedirs(os.path.join(d, "linked", "sub"))
            with open(os.path.join(d, "linked", ".git"), "w", encoding="utf-8") as f:
                f.write("gitdir: /elsewhere\n")  # a linked worktree's or a submodule's .git is a file
            other = os.path.join(d, "notes.txt")
            os.symlink(os.path.join(d, "fresh.json"), os.path.join(d, "link.json"))
            cases = [(listed, ADVISORY, "inside the git work tree"),
                     (os.path.join(tree, "new.json"), None, "inside the git work tree"),
                     (os.path.join(tree, "old.json"), "[]\n", "inside the git work tree"),
                     (os.path.join(d, "linked", "sub", "out.json"), None, "inside the git work tree"),
                     (other, "keep me\n", "other than a JSON array"),
                     (os.path.join(d, "obj.json"), '{"a": 1}', "other than a JSON array"),
                     (os.path.join(d, "bin.json"), b"\xff\xfe", "not UTF-8 text"),
                     (d, None, "not a regular file"),
                     (os.path.join(d, "link.json"), None, "not a regular file")]
            for path, text, why in cases:
                if isinstance(text, bytes):
                    with open(path, "wb") as fb:
                        fb.write(text)
                elif text is not None:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(text)
                with self.subTest(path=os.path.relpath(path, d)):
                    rc, out, err, gh = base_run(self._world(), ["main", "--wait=900", "--advisory-red", path])
                    self.assertEqual(rc, 2, out + err)
                    self.assertIn("--advisory-red names the file base WRITES", err)
                    self.assertIn(why, err)
                    self.assertEqual(gh.asked, [], "refused before any read")
                    if isinstance(text, str):
                        with open(path, encoding="utf-8") as f:
                            self.assertEqual(f.read(), text, "left as it was")
                    elif text is None and path not in (d, os.path.join(d, "link.json")):
                        self.assertFalse(os.path.lexists(path), "not created")
            self.assertFalse(os.path.lexists(os.path.join(d, "fresh.json")), "the symlink's target untouched")

    def test_a_blank_or_array_file_outside_a_work_tree_is_written(self) -> None:
        """What the gate stages (a blank line) and what this flag wrote before (an array) are taken."""
        for prior in ("\n", '[{"workflow": "ci"}]\n'):
            with self.subTest(prior=prior), tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "advisory-red.json")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(prior)
                rc, out, err, _ = base_run(self._world(), ["main", "--wait=900", "--advisory-red", path],
                                           clock=FakeClock())
                self.assertEqual(rc, 0, out + err)
                with open(path, encoding="utf-8") as f:
                    self.assertEqual([r["job"] for r in json.load(f)], ["bash 3.2 suites, a (macos)"])

    def test_a_path_that_turned_bad_during_the_wait_is_not_written(self) -> None:
        """Checked again at the write: the wait can last minutes, and something else may have put
        a file there meanwhile. Exit 3 -- the green is not taken -- and the file is left alone."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "advisory-red.json")
            class Meddled(FakeClock):
                def _sleep(self, seconds: float) -> None:
                    super()._sleep(seconds)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("not ours\n")
            rc, out, err, _ = base_run(self._world(), ["main", "--wait=900", "--advisory-red", path],
                                       clock=Meddled())
            self.assertEqual(rc, 3, out + err)
            self.assertIn("refusing to write --advisory-red's file", err)
            self.assertIn("NOT 'green'", err)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "not ours\n")


def job(name: str, concl: str | None) -> dict[str, object]:
    """A job as the API serves it: an unfinished one has no conclusion and no completion time."""
    return {"name": name, "conclusion": concl, "created_at": "2026-10-18T13:00:00Z",
            "completed_at": None if concl is None else "2026-10-18T13:10:00Z"}


MAC = "bash 3.2 suites, a (macos)"
UBUNTU = "fixtures (ubuntu)"


class RepositoryAdvisoryInterim(unittest.TestCase):
    """ludics-lite#659: under ``--advisory-red`` the interim judges by the repository's advisory list
    where it judged by the default -- the merged PR head's build signal (source (a)), and an older
    run still in flight whose only unfinished jobs the list names. The live shape (2026-10-18): the
    previous merge's push run was going only on its two macOS jobs, and every launch waited for
    the macOS queue. Without the flag (the base watch, and ``base --wait`` alone) nothing changes."""

    def _world(self, *, head_status: str = "completed", head_concl: str | None = "success",
               head_jobs: Sequence[dict[str, object]] = (), older: dict[str, object] | None = None,
               older_jobs: Sequence[dict[str, object]] = ()) -> dict[str, Answer]:
        """The tip C (GitHub's merge of PR #7, head H) with its own ci run in flight, a green at A
        under it, and optionally a run at B in flight between them. The head is read through the
        real checks gate (gate.Gate), not a stub: which list it judges by is the subject."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created,
                    "run_attempt": 1, **more}
        rows = [at(C, 10, "2026-10-18T14:30:00Z", status="pending", conclusion=None)]
        if older is not None:
            rows.append(at(B, 9, "2026-10-18T13:00:00Z", **older))
        rows.append(at(A, 8, "2026-10-18T12:00:00Z"))
        mac_check = head_jobs[1]["conclusion"] if len(head_jobs) > 1 else "success"
        answers = pushless_world()
        answers.update({
            f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}": DOCS_IGNORED,
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10": runs(*rows),
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": runs(*rows),
            "repos/o/r/actions/runs/10": json.dumps({"status": "pending"}),
            "repos/o/r/actions/runs/9/jobs?per_page=100": json.dumps({"jobs": list(older_jobs)}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY,
            "repos/o/r/pulls/7": json.dumps({"head": {"sha": H, "ref": "claude/topic"},
                                             "base": {"sha": B}, "updated_at": "2026-10-18T13:40:00Z"}),
            f"repos/o/r/commits/{H}/check-runs?filter=latest&per_page=100": json.dumps({"check_runs": [
                {"name": UBUNTU, "conclusion": "success", "html_url": "https://x/check/1",
                 "check_suite": {"id": 5}},
                {"name": MAC, "conclusion": mac_check, "html_url": "https://x/check/2",
                 "check_suite": {"id": 5}}]}),
            f"repos/o/r/actions/runs?head_sha={H}&per_page=100": json.dumps({"workflow_runs": [
                {"created_at": "2026-10-18T13:41:00Z", "id": 8001, "workflow_id": 1, "run_attempt": 1,
                 "event": "pull_request", "name": "ci", "status": head_status, "conclusion": head_concl,
                 "check_suite_id": 5}]}),
            "repos/o/r/actions/runs/8001/jobs?per_page=100": json.dumps(
                {"jobs": list(head_jobs) or [job(UBUNTU, "success"), job(MAC, "success")]}),
            "repos/o/r/actions/runs/8001/attempts/1/jobs?per_page=100": json.dumps(
                {"jobs": list(head_jobs) or [job(UBUNTU, "success"), job(MAC, "success")]}),
        })
        return answers

    def _base(self, answers: dict[str, Answer], advisory: bool = False, *, snapshot: bool = False) -> tuple[int, str, list[dict[str, str]] | None]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "advisory-red.json")
            args = ["main", "--snapshot" if snapshot else "--wait=120", "--interim"] + (["--advisory-red", path] if advisory else [])
            clock = FakeClock()
            rc, out, err, _ = base_run(answers, args, clock=clock,
                                       knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
            if snapshot:
                self.assertEqual(clock.slept, [], "snapshot interim proofs never poll")
            record = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    record = json.load(f)
        return rc, out + err, record

    def test_a_run_active_under_another_workflows_stop_holds_the_interim(self) -> None:
        """Review of PR #2147, at the interim, whose named source (PR #7's head) is green throughout:
        ``lint``'s older success is not its last word at the tip while a run over it is active there."""
        lint: dict[str, object] = {"workflow_id": 2, "name": "lint", "head_sha": C}
        going: dict[str, object] = {"status": "in_progress", "conclusion": None}
        passed: dict[str, object] = {**lint, "conclusion": "success", "id": 27}
        for stop_at in (C, B):
            stop = {**lint, "head_sha": stop_at, "conclusion": "cancelled", "id": 29}
            for name, rows, expected in (
                ("active over the success", (stop, {**lint, **going, "id": 28}, passed), 4),
                ("it has ended green", (stop, {**passed, "id": 28}, passed), 0),
                ("the success is over it", (stop, passed, {**lint, **going, "id": 26}), 0),
            ):
                with self.subTest(name, stop_at=stop_at):
                    answers = self._world()
                    answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps(
                        {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]})
                    answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = runs(*rows)
                    for snapshot in (True, False):
                        rc, out, _ = self._base(answers, snapshot=snapshot)
                        self.assertEqual(rc, expected, out)
                        self.assertEqual("green, interim" in out and "judged meanwhile by PR #7's head" in out, expected == 0, out)
        with self.subTest("two of the tip's runs of one workflow are that workflow's one count"):
            answers = self._world()
            for per_page in (10, 100):
                key = f"repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page={per_page}"
                rows_read = json.loads(str(answers[key]))["workflow_runs"]
                answers[key] = json.dumps({"workflow_runs": [rows_read[0], {**rows_read[0], "id": 9}, *rows_read[1:]]})
            rc, out, _ = self._base(answers, snapshot=True)
            self.assertEqual(rc, 0, out)
            self.assertIn("green, interim", out)

    def test_snapshot_keeps_waiting_interim_admission_with_an_older_green(self) -> None:
        for shape, answers, advisory, expected in (
            ("green head", self._world(), False, 0),
            ("advisory-only head", self._world(head_status="in_progress", head_concl=None,
                head_jobs=[job(UBUNTU, "success"), job(MAC, None)]), True, 0),
            ("required red", self._world(head_concl="failure",
                head_jobs=[job(UBUNTU, "failure"), job(MAC, "success")]), True, 4),
        ):
            with self.subTest(shape=shape):
                waited, out, _ = self._base(answers, advisory)
                self.assertEqual(waited, expected, out)
                snapshot, out, _ = self._base(answers, advisory, snapshot=True)
                self.assertEqual(snapshot, expected, out)
                if expected == 0:
                    self.assertIn("green, interim", out)
                else:
                    self.assertNotIn("green, interim", out)

    def test_a_head_still_running_only_advisory_jobs_is_green_meanwhile(self) -> None:
        """`merge` does not wait for the macOS jobs, so the merged head's run is usually still going
        on them: by the repository's list that head is green, as `merge` read it."""
        answers = self._world(head_status="in_progress", head_concl=None,
                              head_jobs=[job(UBUNTU, "success"), job(MAC, None)])
        rc, out, record = self._base(answers, advisory=True)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"green, interim (tip {C[:8]}", out)
        self.assertIn("ci still running there only in jobs the repository's advisory list names", out)
        self.assertEqual(record, [])
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out, "without the flag the default list holds it, as before")

    def test_a_head_cancelled_only_in_advisory_jobs_is_green_meanwhile(self) -> None:
        """#873: `merge` cancels the merged head's run left going only on the macOS jobs, so the
        head read above is then completed `cancelled`: under the repository's list it stays green,
        as the run in flight was; a required job stopped, or no flag, keeps it from the interim."""
        answers = self._world(head_concl="cancelled", head_jobs=[job(UBUNTU, "success"), job(MAC, "cancelled")])
        rc, out, record = self._base(answers, advisory=True)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"green, interim (tip {C[:8]}", out)
        self.assertIn("ci cancelled there only in jobs the repository's advisory list names", out)
        self.assertEqual(record, [])
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out, "without the flag a stopped run judges nothing, as before")
        answers = self._world(head_concl="cancelled", head_jobs=[job(UBUNTU, "cancelled"), job(MAC, "cancelled")])
        rc, out, _ = self._base(answers, advisory=True)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out, "a required job stopped is no advisory stop")

    def test_a_head_red_only_in_advisory_jobs_is_green_meanwhile(self) -> None:
        answers = self._world(head_concl="failure", head_jobs=[job(UBUNTU, "success"), job(MAC, "failure")])
        rc, out, _ = self._base(answers, advisory=True)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"green, interim (tip {C[:8]}", out)
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)

    def test_a_head_red_in_a_required_job_has_no_interim(self) -> None:
        answers = self._world(head_concl="failure", head_jobs=[job(UBUNTU, "failure"), job(MAC, "failure")])
        rc, out, _ = self._base(answers, advisory=True)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out)

    def test_an_older_run_going_only_on_advisory_jobs_is_not_in_flight(self) -> None:
        """The live shape: the previous merge's run at B has passed every required job and is
        going only on the macOS ones. Under the flag the interim answers and names that run;
        without it, the run holds the interim as before."""
        answers = self._world(older={"status": "in_progress", "conclusion": None},
                              older_jobs=[job(UBUNTU, "success"), job(MAC, None)])
        rc, out, _ = self._base(answers, advisory=True)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"green, interim (tip {C[:8]}", out)
        self.assertIn(f"(run 9 of ci at {B[:8]} is still running, but only jobs the repository's advisory"
                      " list names — not waited for)", out)
        self.assertNotIn("holds the interim:", out, "a released run is not also named as holding")
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out)
        self.assertNotIn("holds the interim:", out, "without the flag there is no release to explain")

    def test_an_older_run_still_owing_a_required_job_holds_the_interim(self) -> None:
        """#930 on base's side: the run that holds is named with the job that kept it and why,
        once per run though the interim reads it twice (the page and the deeper read)."""
        for name, jobs, why in (
                ("a required job running", [job(UBUNTU, None), job(MAC, None)],
                 "job 'fixtures (ubuntu)' is still running (or queued) and is not advisory"),
                ("a required job red", [job(UBUNTU, "failure"), job(MAC, None)],
                 "job 'fixtures (ubuntu)' concluded failure, red and not waived"),
                ("no job yet", [], "it lists no jobs yet")):
            with self.subTest(name):
                answers = self._world(older={"status": "in_progress", "conclusion": None}, older_jobs=jobs)
                rc, out, _ = self._base(answers, advisory=True)
                self.assertEqual(rc, 4, out)
                self.assertNotIn("green, interim", out)
                line = f"           (run 9 of ci at {B[:8]} holds the interim: {why})\n"
                self.assertIn(line, out)
                rounds = out.count("(run 9 of ci at")
                self.assertEqual(rounds, out.count(line), "every note on the run is that one line")
                self.assertNotIn("not waited for", out)

    def test_an_unreadable_list_holds_the_interim(self) -> None:
        """Fail closed: a list that cannot be read releases nothing and judges no head -- and the
        run it held says that is why."""
        answers = self._world(older={"status": "in_progress", "conclusion": None},
                              older_jobs=[job(UBUNTU, "success"), job(MAC, None)])
        answers["repos/o/r/contents/.github/ship-pr-advisory-checks"] = (1, "gh: Forbidden (HTTP 403)")
        rc, out, _ = self._base(answers, advisory=True)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out)
        self.assertIn(f"(run 9 of ci at {B[:8]} holds the interim: the repository's advisory list could"
                      " not be read, so it releases nothing)", out)

    def test_a_merged_head_re_run_on_a_required_job_names_the_job(self) -> None:
        """The source's other in-flight read (``tip_pr_head_verdict``): the head judged green, a
        run of ci at the head still going on a required job (a re-run) leaves the source pending,
        and under the flag the line says which run, which job and why (#930's reason); without
        it, as before."""
        answers = pushless_world()
        answers.update({
            f"repos/o/r/actions/runs?head_sha={H}&per_page=100": json.dumps({"workflow_runs": [
                {"created_at": "2026-09-26T09:00:00Z", "id": 8009, "workflow_id": 1, "run_attempt": 1,
                 "status": "in_progress", "conclusion": None}]}),
            "repos/o/r/actions/runs/8009/jobs?per_page=100": json.dumps(
                {"jobs": [job(UBUNTU, None), job(MAC, None)]}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY,
        })
        green = gate_stub("green", "o/r#7 @eeeeeeee: green — 1 build checks passed")
        for advisory, line in ((True, "is being re-run by ci (run 8009 held: job 'fixtures (ubuntu)' is"
                                      " still running (or queued) and is not advisory)\n"),
                               (False, "is being re-run by ci\n")):
            with self.subTest(advisory=advisory), tempfile.TemporaryDirectory() as d:
                args = ["main"] + (["--advisory-red", os.path.join(d, "a.json")] if advisory else [])
                rc, out, _, _ = base_run(answers, args, gate=green)
                self.assertEqual(rc, 4, out)
                self.assertIn(line, out)

    def test_a_merged_head_the_gate_holds_pending_names_the_held_run(self) -> None:
        """#930 through the gate itself: the merged head's run is in flight on a required job no
        check row shows yet (a dependent job, queued) beside the advisory macOS leg, so the real
        gate is pending on that run, and the source line base prints carries the gate's own
        ``held`` line -- in the interim's note, and in a retired workflow's "not yet" line."""
        answers = self._world(head_status="in_progress", head_concl=None,
                              head_jobs=[job(UBUNTU, "success"), job(MAC, None), job("deploy (ubuntu)", None)])
        held = ("1 workflow run(s) for this head have no conclusion yet (queued, running, or completed with"
                " none recorded) — their check runs may not exist yet (1 build check(s) have passed so far);"
                " held     workflow run 8001 (ci):"
                " job 'deploy (ubuntu)' is still running (or queued) and is not advisory")
        rc, out, _ = self._base(answers, advisory=True)
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out)
        self.assertIn(f"(no interim verdict for ci: source (a): PR #7's head {H[:8]}, which GitHub merged"
                      f" cleanly as the tip {C[:8]} (roll-forward rule): o/r#7 @{H[:8]}: NO VERDICT YET —"
                      f" {held})\n", out)
        answers.update({
            f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}": PUSHLESS,
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10":
                runs({"conclusion": "success", "head_sha": A}),
        })
        with tempfile.TemporaryDirectory() as d:
            rc, out, _, _ = base_run(answers, ["main", "--advisory-red", os.path.join(d, "a.json")])
        self.assertEqual(rc, 4, out)
        self.assertIn(f"  no verdict  ci — not yet: source (a): PR #7's head {H[:8]}, which GitHub merged"
                      f" cleanly as the tip {C[:8]} (roll-forward rule): o/r#7 @{H[:8]}: NO VERDICT YET —"
                      f" {held}\n", out)


# A run by what its jobs say: its conclusion, its Ubuntu job's, its advisory macOS job's.
RUN_STATES: dict[str, tuple[str | None, str | None, str | None]] = {
    "green": ("success", "success", "success"), "required": ("failure", "failure", "success"),
    "advisory": ("failure", "success", "failure"), "stopped": ("cancelled", "success", "cancelled"),
    "flying": (None, None, None)}


def push_listing(newest_first: Sequence[tuple[str, str]]) -> tuple[list[dict[str, object]], dict[str, Answer]]:
    """One workflow's push runs, each a commit and a RUN_STATES name, as rows with ids from 50 down,
    and the answers for the advisory list and every run's jobs."""
    rows: list[dict[str, object]] = []
    answers: dict[str, Answer] = {"repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY}
    for n, (sha, state) in enumerate(newest_first):
        concl, ubuntu, mac = RUN_STATES[state]
        rows.append({"head_sha": sha, "id": 50 - n, "run_attempt": 1, "conclusion": concl,
                     **({} if concl else {"status": "in_progress"})})
        for of in ("", "/attempts/1"):
            answers[f"repos/o/r/actions/runs/{50 - n}{of}/jobs?per_page=100"] = json.dumps(
                {"jobs": [job(UBUNTU, ubuntu), job(MAC, mac)]})
    return rows, answers


class AdvisoryStopped(unittest.TestCase):
    """#967: under ``--advisory-red`` the tip's own run, cancelled only in jobs the repository's
    advisory list names (the macOS legs of ``skill scripts`` at their ``timeout-minutes`` cap), is
    the tip's verdict, green, as ``checks``/``merge`` release it (``Gate.run_stopped_hold``, #958).
    Without the flag, and for every other cancel, ``base --wait`` ends with no tip verdict as before."""

    def _world(self, jobs: list[dict[str, object]] | tuple[int, str], concl: str = "cancelled",
               older: bool = True) -> dict[str, Answer]:
        rows: list[dict[str, object]] = [{"conclusion": concl, "head_sha": C}]
        if older:
            rows.append({"conclusion": "success", "head_sha": A})
        return world(C, runs(*rows), **{
            "repos/o/r/actions/runs/1000/jobs?per_page=100":
                json.dumps({"jobs": jobs}) if isinstance(jobs, list) else jobs,
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY,
        })

    def _base(self, answers: dict[str, Answer], *flags: str,
              advisory: bool = True) -> tuple[int, str, Endpoints, object]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "advisory-red.json")
            args = ["main", *flags] + (["--advisory-red", path] if advisory else [])
            rc, out, err, gh = base_run(answers, args, clock=FakeClock(), knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
            record: object = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    record = json.load(f)
        return rc, out + err, gh, record

    def test_a_tip_run_cancelled_only_in_advisory_jobs_settles_green(self) -> None:
        line = (f"  advisory-stopped  ci — cancelled at {C[:8]} (2026-09-10T00:59:00Z), stopped only in jobs"
                " the repository's advisory list names, every other job of it passed  https://x/1000\n")
        stopped = [job(UBUNTU, "success"), job("classify the diff", "skipped"), job(MAC, "cancelled")]
        for older in (True, False):
            with self.subTest(older=older):
                answers = self._world(stopped, older=older)
                rc, out, _, record = self._base(answers, "--wait=900")
                self.assertEqual(rc, 0, out)
                self.assertIn(f"o/r main: green (tip {C[:8]})", out)
                self.assertIn(line, out)
                self.assertNotIn("stopped-not-judged", out)
                self.assertNotIn("stopped not judged", out)
                self.assertEqual(record, [], "a green writes the file, and a stopped job is no red")
                # The read without --wait takes the same reading.
                rc, out, _, _ = self._base(answers)
                self.assertEqual(rc, 0, out)
                self.assertIn(line, out)
        # Without the flag: today's end, and neither the list nor the jobs are read.
        rc, out, gh, _ = self._base(self._world(stopped), "--wait=900", advisory=False)
        self.assertEqual(rc, 4, out)
        self.assertIn("stopped-not-judged and no replacement appeared", out)
        self.assertIn(f"NO VERDICT for the tip {C[:8]}", out)
        self.assertNotIn("advisory-stopped", out)
        self.assertNotIn("repos/o/r/contents/.github/ship-pr-advisory-checks", gh.asked)
        self.assertNotIn("repos/o/r/actions/runs/1000/jobs?per_page=100", gh.asked)

    def test_a_released_tip_needs_no_judged_history(self) -> None:
        """A hundred runs cancelled in the macOS legs judge nothing, so without the release the read
        stops at them, no verdict (the local review's finding: the exhausted-history hold outlived
        the release)."""
        cancelled: list[dict[str, object]] = [{"conclusion": "cancelled", "head_sha": C if i == 0 else B} for i in range(100)]
        answers = world(C, runs(*cancelled[:10]), **{
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": runs(*cancelled),
            "repos/o/r/actions/runs/1000/jobs?per_page=100": json.dumps(
                {"jobs": [job(UBUNTU, "success"), job(MAC, "cancelled")]}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY})
        rc, out, _, _ = self._base(answers)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"  advisory-stopped  ci — cancelled at {C[:8]}", out)
        self.assertNotIn("none of its newest 100 push runs", out)
        rc, out, _, _ = self._base(answers, advisory=False)
        self.assertEqual(rc, 4, out)
        self.assertIn("none of its newest 100 push runs", out)

    def test_a_released_stop_excuses_its_own_run_alone(self) -> None:
        """#2043: the tip's own judged run under the released stop is read, wherever it stands in the
        rows; its red is the tip's unless advisory jobs alone explain it. An older commit's red is
        answered by the released run, whose required jobs passed, as by a green one."""
        def page(*under: tuple[str, str]) -> dict[str, Answer]:
            rows, answers = push_listing([(C, "stopped"), *under])
            return world(C, runs(*rows), **answers)

        stopped_line = f"  advisory-stopped  ci — cancelled at {C[:8]}"
        for name, under in (("next", [(C, "required")]),
                            ("under a second stop", [(C, "stopped"), (C, "required")]),
                            ("under another commit's green", [(A, "green"), (C, "required")]),
                            ("under another commit's red", [(A, "advisory"), (C, "required"), (A, "green")])):
            for flags in ((), ("--snapshot",), ("--wait=900",)):
                with self.subTest(name, flags=flags):
                    rc, out, _, record = self._base(page(*under), *flags)
                    self.assertEqual(rc, 1, out)
                    self.assertIn("1 workflow(s) failed", out)
                    self.assertIn(stopped_line, out)
                    self.assertIn(f"  RED      ci — failure at {C[:8]}", out)
                    self.assertIn(f"failed job(s): {UBUNTU} (failure)\n", out)
                    self.assertNotIn(f"{MAC} (failure)", out, "the detail is the tip's run's, not a newer commit's")
                    self.assertIn(f"(not an advisory-only red: {UBUNTU} (failure) is not advisory)", out)
                    self.assertIsNone(record, "the file is written at a green alone")
        with self.subTest("without the flag"):
            rc, out, _, _ = self._base(page((C, "required")), advisory=False)
            self.assertEqual(rc, 1, out)
            self.assertIn(f"failed job(s): {UBUNTU} (failure)\n", out)
        with self.subTest("an advisory failure of the tip's"):
            rc, out, _, record = self._base(page((C, "advisory")), "--wait=900")
            self.assertEqual(rc, 0, out)
            self.assertIn(stopped_line, out)
            self.assertIn(f"  advisory-red  ci — failure at {C[:8]}", out)
            self.assertEqual(record, [{"workflow": "ci", "sha": C, "run": "49", "job": MAC, "conclusion": "failure"}])
        for name, under in (("the tip's own green", [(C, "green"), (C, "required")]), ("an older red", [(A, "required")]),
                            ("a second stop", [(C, "stopped")])):
            with self.subTest(name):
                rc, out, _, record = self._base(page(*under), "--wait=900")
                self.assertEqual(rc, 0, out)
                self.assertNotIn("  RED  ", out)
                self.assertEqual(record, [])
        with self.subTest("the red run's jobs unread"):
            answers = page((C, "advisory"))
            answers["repos/o/r/actions/runs/49/attempts/1/jobs?per_page=100"] = (1, "gh: Bad Gateway (HTTP 502)")
            rc, out, _, _ = self._base(answers)
            self.assertEqual(rc, 1, out)
            self.assertIn("which job failed is UNKNOWN", out)

    def test_any_other_cancel_keeps_the_no_tip_verdict_end(self) -> None:
        """The release is not widened: a required job cancelled, red or unfinished, no advisory job
        stopped, a jobs or list read that fails, or a stop that is not ``cancelled``."""
        unread: tuple[int, str] = (1, "gh: Bad Gateway (HTTP 502)")
        for name, jobs, concl, why in (
                ("a required job cancelled", [job(UBUNTU, "cancelled"), job(MAC, "cancelled")], "cancelled",
                 "job 'fixtures (ubuntu)' concluded cancelled and is not advisory"),
                ("a required job red", [job(UBUNTU, "failure"), job(MAC, "cancelled")], "cancelled",
                 "job 'fixtures (ubuntu)' concluded failure and is not advisory"),
                ("a required job unfinished", [job(UBUNTU, None), job(MAC, "cancelled")], "cancelled",
                 "job 'fixtures (ubuntu)' concluded pending and is not advisory"),
                ("no advisory job stopped", [job(UBUNTU, "success"), job(MAC, "success")], "cancelled",
                 "no advisory job of it was stopped, so its cancel is not theirs"),
                ("the jobs unread", unread, "cancelled", "its job list could not be read ("),
                ("stale, not cancelled", [job(UBUNTU, "success"), job(MAC, "cancelled")], "stale", "")):
            with self.subTest(name):
                rc, out, gh, _ = self._base(self._world(jobs, concl), "--wait=900")
                self.assertEqual(rc, 4, out)
                self.assertIn("stopped-not-judged and no replacement appeared", out)
                self.assertNotIn("advisory-stopped", out)
                if why:
                    self.assertIn(f"           (the tip's cancelled run is not stopped only in advisory jobs: {why}",
                                  out)
                else:
                    self.assertNotIn("repos/o/r/actions/runs/1000/jobs?per_page=100", gh.asked)
        answers = self._world([job(UBUNTU, "success"), job(MAC, "cancelled")])
        answers["repos/o/r/contents/.github/ship-pr-advisory-checks"] = (1, "gh: Forbidden (HTTP 403)")
        rc, out, _, _ = self._base(answers, "--wait=900")
        self.assertEqual(rc, 4, out)
        self.assertIn("(the tip's cancelled run is not stopped only in advisory jobs: the repository's advisory"
                      " list could not be read, so it releases nothing)", out)

    def test_a_cancel_below_the_tip_is_not_read(self) -> None:
        """Only the tip's own run: a cancelled run at an older commit -- under the tip's green, or
        the newest run when the tip has none -- is context, as before, and its jobs are not asked
        for."""
        stopped = json.dumps({"jobs": [job(UBUNTU, "success"), job(MAC, "cancelled")]})
        cases: list[tuple[str, list[dict[str, object]], str]] = [
                ("under the tip's green", [{"conclusion": "success", "head_sha": C},
                                           {"conclusion": "cancelled", "head_sha": B}],
                 f"  green    ci — success at {C[:8]}\n"),
                ("the tip has no run", [{"conclusion": "cancelled", "head_sha": B},
                                        {"conclusion": "success", "head_sha": A}],
                 f"(that verdict is about {A[:8]}, not the tip {C[:8]})")]
        for name, rows, verdict in cases:
            with self.subTest(name):
                answers = world(C, runs(*rows), **{
                    "repos/o/r/actions/runs/1000/jobs?per_page=100": stopped,
                    "repos/o/r/actions/runs/1001/jobs?per_page=100": stopped,
                    "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY})
                rc, out, gh, _ = self._base(answers, "--wait=900")
                self.assertEqual(rc, 0, out)
                self.assertIn(verdict, out)
                self.assertNotIn("advisory-stopped", out)
                self.assertFalse(any("/jobs" in a for a in gh.asked), gh.asked)
        # A later run at the tip in flight over the cancelled one: that run is the answer to come.
        answers = world(C, runs({"status": "in_progress", "conclusion": None, "head_sha": C},
                                {"conclusion": "cancelled", "head_sha": C},
                                {"conclusion": "success", "head_sha": A}), **{
            "repos/o/r/actions/runs/1001/jobs?per_page=100": stopped,
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY})
        rc, out, gh, _ = self._base(answers)
        self.assertNotIn("advisory-stopped", out)
        self.assertIn(f"(ci is running now at {C[:8]})", out)
        self.assertFalse(any("/jobs" in a for a in gh.asked), gh.asked)


    def test_a_cancelled_tip_names_its_rerun(self) -> None:
        """#1489: a workflow whose newest run is the tip's own, completed cancelled and not
        released, names the budgeted whole-run re-run of it -- with or without an older commit's
        judged run under it, with or without --wait. A stop that is not ``cancelled``, a cancel
        below the tip, a later run in flight, a judged run of the tip under the cancel and a
        released cancel name none."""
        advice = (f"           (the tip's own run was cancelled; put the tip back in line with:"
                  f" pr-review.sh rerun tip o/r main 1000 --all)\n")
        named = [job(UBUNTU, "cancelled"), job(MAC, "cancelled")]
        for older in (True, False):
            for flags in (("--wait=900",), ()):
                with self.subTest(older=older, flags=flags):
                    rc, out, _, _ = self._base(self._world(named, older=older), *flags, advisory=False)
                    # The plain read keeps its reading: an older judged green is the branch's.
                    self.assertEqual(rc, 0 if older and not flags else 4, out)
                    self.assertIn(advice, out)
        stopped = [job(UBUNTU, "success"), job(MAC, "cancelled")]
        quiet: list[tuple[str, dict[str, Answer], bool]] = [
            ("stale, not cancelled", self._world(named, "stale"), False),
            ("released by --advisory-red", self._world(stopped), True),
            ("a cancel below the tip", world(C, runs({"conclusion": "cancelled", "head_sha": B},
                                                     {"conclusion": "success", "head_sha": A})), False),
            ("a later run in flight", world(C, runs({"status": "in_progress", "conclusion": None, "head_sha": C},
                                                    {"conclusion": "cancelled", "head_sha": C})), False),
            ("a judged run of the tip under it", world(C, runs({"conclusion": "cancelled", "head_sha": C},
                                                               {"conclusion": "success", "head_sha": C})), False),
            # The branch reset back to C: another commit's judged run sits between.
            ("a judged run of the tip further down", world(C, runs({"conclusion": "cancelled", "head_sha": C},
                                                                   {"conclusion": "success", "head_sha": B},
                                                                   {"conclusion": "success", "head_sha": C})), False)]
        for name, answers, advisory in quiet:
            with self.subTest(name):
                _, out, _, _ = self._base(answers, advisory=advisory)
                self.assertNotIn("rerun tip", out)

    def test_a_stopped_tip_names_an_older_run_still_active_there(self) -> None:
        """#1929: the fold reads the newest run of a workflow, so a stop at the tip reported the same
        with an older run of the tip still going as without one. The one difference is its line."""
        def page(concl: str, *under: dict[str, object]) -> dict[str, Answer]:
            return world(C, runs({"conclusion": concl, "head_sha": C}, *under))

        active: dict[str, object] = {"status": "in_progress", "conclusion": None, "head_sha": C}
        queued = {**active, "status": "queued"}
        done: dict[str, object] = {"conclusion": "cancelled", "head_sha": C}
        for flags in (("--snapshot",), ()):
            for concl in ("cancelled", "stale", "action_required"):
                with self.subTest(flags=flags, concl=concl):
                    alone = self._base(page(concl, done, done), *flags, advisory=False)
                    both = self._base(page(concl, active, queued), *flags, advisory=False)
                    lines = "".join(f"           (older run {rid} of ci, under the {concl} run 1000,"
                                    f" is running now at {C[:8]})\n" for rid in (1001, 1002))
                    self.assertEqual((alone[0], both[0]), (4, 4), both[1])
                    self.assertNotIn("running now", alone[1])
                    self.assertIn(lines, both[1])
                    # #2037: the re-run's own note, a cancel's alone, sends the reader to those runs first.
                    rerun = "pr-review.sh rerun tip o/r main 1000 --all)\n"
                    wait = (" wait first for every older run named above, since any may still judge the tip; if"
                            " none does,")
                    self.assertEqual(both[1].count(f"was cancelled;{wait} put the tip back in line with: {rerun}"),
                                     int(concl == "cancelled"), both[1])
                    said = [f"  activity {word} {C}\n" if flags else "" for word in ("none", "tip")]
                    self.assertIn(said[0], alone[1])
                    self.assertIn(said[1], both[1])
                    # The first line says why the read ended, and a stopped tip ends none under such a run (#2107).
                    rest = both[1].replace(lines, "").replace(wait, "").replace(said[1], said[0])
                    if flags:
                        self.assertIn("no replacement appeared within the grace", alone[1].splitlines()[0])
                        self.assertEqual(rest.splitlines()[0], "(snapshot: no admission proof for the tip; waiting for ci; not polling)")
                        rest, alone = rest.partition("\n")[2], (alone[0], alone[1].partition("\n")[2], *alone[2:])
                    self.assertEqual(rest, alone[1])
        with self.subTest("the older run is of another commit"):
            _, out, _, _ = self._base(page("cancelled", {**active, "head_sha": B}), "--snapshot", advisory=False)
            self.assertNotIn("older run", out)
        # A released stop is the tip's green, and still says nothing of the run under it.
        named = {"name": "ci (a); b"}
        released = world(C, runs({"conclusion": "cancelled", "head_sha": C, **named}, {**active, **named}), **{
            "repos/o/r/actions/runs/1000/jobs?per_page=100":
                json.dumps({"jobs": [job(UBUNTU, "success"), job(MAC, "cancelled")]}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY})
        rc, out, _, _ = self._base(released, "--snapshot")
        self.assertEqual(rc, 0, out)
        self.assertIn("  advisory-stopped  ci (a); b — cancelled", out)
        self.assertIn("           (older run 1001 of ci\\ \\(a\\)\\;\\ b, under the cancelled run 1000,"
                      f" is running now at {C[:8]})\n", out)
        self.assertNotIn("rerun tip", out)

    def test_a_wait_goes_on_for_an_older_run_still_active_under_a_stopped_tip(self) -> None:
        """ludics#2107: that run may still judge the tip, and the wait used to end at the grace over the
        stopped one with "re-run the workflow". The grace here is 300 s."""
        stop: dict[str, object] = {"conclusion": "cancelled", "head_sha": C, "id": 9}
        going: dict[str, object] = {"status": "in_progress", "conclusion": None, "head_sha": C, "id": 8}
        page = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        for conclusion, code in (("success", 0), ("failure", 1)):
            with self.subTest(judged=conclusion):
                # Eight reads of it running, 420 s of waiting; then it judges the tip.
                answers = world(C, "", **{page: [*[runs(stop, going)] * 8, runs(stop, {"conclusion": conclusion, "head_sha": C, "id": 8})]})
                clock = FakeClock()
                rc, out, err, _ = base_run(answers, ["main", "--wait=900"], clock=clock)
                self.assertEqual(rc, code, out + err)
                self.assertGreater(sum(clock.slept), 300, "past the grace that ended it")
                self.assertNotIn("no replacement appeared", out)
        for name, rows, ends in (("it never ends", [stop, going], 900), ("control: no older run is active", [stop], 300),
                                 ("control: the active one is another commit's", [stop, {**going, "head_sha": A}], 300)):
            with self.subTest(name):
                clock = FakeClock()
                rc, out, err, _ = base_run(world(C, runs(*rows)), ["main", "--wait=900"], clock=clock)
                self.assertEqual(rc, 4, out + err)
                self.assertEqual(sum(clock.slept), ends, out)
                self.assertEqual("no replacement appeared" in out, ends == 300, out)
                self.assertEqual("--wait ceiling of 15 min reached" in out, ends == 900, out)
                self.assertEqual("still waiting on o/r main: 1 run(s) in flight, 1 workflow(s)" in err, ends == 900, err)

    def test_a_run_active_under_a_stop_holds_the_verdict_it_can_supersede(self) -> None:
        """Review of PR #2147: the tip's older success read as its verdict, at once, over a
        run between that and the stop, which can still fail."""
        stop: dict[str, object] = {"conclusion": "cancelled", "head_sha": C, "id": 9}
        going: dict[str, object] = {"status": "in_progress", "conclusion": None, "head_sha": C, "id": 8}
        passed: dict[str, object] = {"conclusion": "success", "head_sha": C, "id": 7}
        page = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        held, below = runs(stop, going, passed), runs(stop, passed, {**going, "id": 6})
        for conclusion, code in (("failure", 1), ("success", 0)):
            with self.subTest(ends=conclusion):
                done = runs(stop, {"conclusion": conclusion, "head_sha": C, "id": 8}, passed)
                clock = FakeClock()
                rc, out, err, _ = base_run(world(C, "", **{page: [held, held, done]}), ["main", "--wait=900"], clock=clock)
                self.assertEqual((rc, clock.slept), (code, [60, 60]), out + err)
        for name, listing, flags, code in (
            ("it never ends", held, ("--wait=900",), 4), ("a snapshot", held, ("--snapshot",), 4),
            ("control: the success is newer than it", below, ("--wait=900",), 0),
            ("control: the same, a snapshot", below, ("--snapshot",), 0),
            ("control: a red stands at once", runs(stop, going, {**passed, "conclusion": "failure"}), ("--wait=900",), 1),
        ):
            with self.subTest(name):
                clock = FakeClock()
                rc, out, err, _ = base_run(world(C, listing), ["main", *flags], clock=clock)
                self.assertEqual((rc, sum(clock.slept)), (code, 900 if name == "it never ends" else 0), out + err)
                self.assertIn("(older run ", out)
        # Another commit's success between: that is the fold's verdict, and the tip's own is still the newer.
        between: dict[str, object] = {**passed, "head_sha": B, "id": 8}
        for name, rows, slept in (("newer than the tip's own success", (stop, between, {**going, "id": 7}, {**passed, "id": 6}), 900),
                                  ("older than it: the stopped tip's grace ends the wait", (stop, between, passed, {**going, "id": 6}), 300)):
            with self.subTest(name):
                clock = FakeClock()
                rc, out, err, _ = base_run(world(C, runs(*rows)), ["main", "--wait=900"], clock=clock)
                self.assertEqual((rc, sum(clock.slept)), (4, slept), out + err)

    def test_nothing_settles_over_a_run_that_can_replace_the_tips_verdict(self) -> None:
        """Review of PR #2147: the settle beside a workflow the tip never ran, by its filter or at the grace, was
        green over such a run, and so was every settle where the stop over it was another commit's."""
        going: dict[str, object] = {"status": "in_progress", "conclusion": None, "head_sha": C, "id": 8}
        passed: dict[str, object] = {"conclusion": "success", "head_sha": C, "id": 7}
        page = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        lint_page = page.replace("/1/", "/2/")

        def beside(lint: str, *ci: str) -> dict[str, Answer]:
            answers = world(C, "", **{page: list(ci)})
            if lint == "none":
                return answers
            answers.update({
                "repos/o/r/actions/workflows?per_page=100": json.dumps({"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
                "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/lint.yml"}),
                lint_page: runs({"workflow_id": 2, "name": "lint", "conclusion": "success", "head_sha": A}),
                f"repos/o/r/contents/.github/workflows/lint.yml?ref={C}":
                    "on:\n  push:\n    paths: [docs/*.md]\n" if lint == "filtered" else "on: push\n",
                f"repos/o/r/compare/{A}...{C}?per_page=250": json.dumps(
                    {"total_commits": 1, "behind_by": 0, "commits": [{"sha": C, "parents": [{"sha": A}]}]}),
                f"repos/o/r/commits/{C}?per_page=100": json.dumps({"parents": [{"sha": A}], "files": [{"filename": "src/a.ml"}]})})
            return answers

        for stop_at in (C, B):
            stop: dict[str, object] = {"conclusion": "cancelled", "head_sha": stop_at, "id": 9}
            over = "the cancelled run 9" if stop_at == C else f"a newer run at {B[:8]}"
            held = runs(stop, going, passed)
            for lint in ("none", "filtered", "unfiltered"):
                with self.subTest(stop_at=stop_at, lint=lint, ends="failure at 360 s"):
                    clock = FakeClock()
                    failed = runs(stop, {**going, "status": "completed", "conclusion": "failure"}, passed)
                    rc, out, err, _ = base_run(beside(lint, *[held] * 6, failed), ["main", "--wait=900"], clock=clock)
                    self.assertEqual((rc, sum(clock.slept)), (1, 360), out + err)
                with self.subTest(stop_at=stop_at, lint=lint, ends="never"):
                    clock = FakeClock()
                    rc, out, err, _ = base_run(beside(lint, held), ["main", "--wait=900"], clock=clock)
                    self.assertEqual((rc, sum(clock.slept)), (4, 900), out + err)
                    self.assertIn("still waiting on o/r main: 1 run(s) in flight", err)
                with self.subTest(stop_at=stop_at, lint=lint, ends="a snapshot"):
                    rc, out, err, _ = base_run(beside(lint, held), ["main", "--snapshot"])
                    self.assertEqual(rc, 4, out + err)
                    self.assertIn(f"  activity tip {C}\n", out)
                    self.assertIn(f"           (older run 8 of ci, under {over}, is running now at {C[:8]})\n", out)
                # What holds nothing: a run the tip's success is newer than, and THE BOUNDARY, another commit's.
                for name, rows in (("superseded", (stop, passed, {**going, "id": 6})), ("another commit's", (stop, {**going, "head_sha": A}, passed))):
                    with self.subTest(stop_at=stop_at, lint=lint, control=name):
                        clock = FakeClock()
                        rc, out, err, _ = base_run(beside(lint, runs(*rows)), ["main", "--wait=900"], clock=clock)
                        self.assertEqual((rc, sum(clock.slept)), (0, 300 if lint == "unfiltered" else 0), out + err)

    def test_the_tips_own_red_is_reported_under_another_commits_newer_green(self) -> None:
        """ludics#2107: a branch reset to a commit whose own run failed read green (plain), or as no verdict
        (--snapshot), with no word of that failure."""
        green: dict[str, object] = {"conclusion": "success", "head_sha": B, "id": 9}
        red: dict[str, object] = {"conclusion": "failure", "head_sha": C, "id": 5, "run_attempt": 1}
        line = f"  RED      ci — failure at {C[:8]} (2026-09-10T00:58:00Z), under another commit's newer run  https://x/1001\n"
        for flags in ((), ("--snapshot",), ("--wait=900",), ("--snapshot", "--interim")):
            with self.subTest(flags=flags):
                rc, out, err, _ = base_run(world(C, runs(green, red)), ["main", *flags])
                self.assertEqual(rc, 1, out + err)
                self.assertIn(line, out)
                self.assertIn("1 workflow(s) failed", out)
        with self.subTest("the newer commit's run failed too: one workflow, two runs named"):
            rc, out, err, _ = base_run(world(C, runs({**green, "conclusion": "failure"}, red)), ["main"])
            self.assertEqual(rc, 1, out + err)
            self.assertIn("— 1 workflow(s) failed", out)
            self.assertIn(line, out)
            self.assertIn(f"  RED      ci — failure at {B[:8]}", out)
        for name, rows, code in (
            ("the tip's own green under it", [green, {**red, "conclusion": "success"}], 0),
            ("the tip's newer green over its red", [green, {**red, "conclusion": "success", "id": 6}, red], 0),
            ("the red is a third commit's", [green, {**red, "head_sha": A}], 0),
        ):
            with self.subTest(control=name):
                rc, out, err, _ = base_run(world(C, runs(*rows)), ["main"])
                self.assertEqual(rc, code, out + err)
                self.assertNotIn("RED", out)
        # Under --advisory-red a run red in advisory jobs alone is no red here either, and is written down.
        for jobs, code in (([job(UBUNTU, "success"), job(MAC, "failure")], 0), ([job(UBUNTU, "failure"), job(MAC, "failure")], 1)):
            with self.subTest(jobs=jobs):
                rc, out, _, rows = self._base(world(C, runs(green, red), **{
                    "repos/o/r/actions/runs/5/attempts/1/jobs?per_page=100": json.dumps({"jobs": jobs}),
                    "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY}))
                self.assertEqual(rc, code, out)
                self.assertEqual(line in out, code == 1, out)
                self.assertEqual(
                    f"  advisory-red  ci — failure at {C[:8]} (2026-09-10T00:58:00Z), under another commit's newer run,"
                    f" only in advisory job(s): {MAC} (failure)  https://x/1001\n" in out, code == 0, out)
                if code == 0:
                    self.assertEqual(rows, [{"workflow": "ci", "sha": C, "run": "5", "job": MAC, "conclusion": "failure"}])


class ActivityLine(unittest.TestCase):
    """THE ACTIVITY LINE (ludics#2032): what may still settle an unjudged tip, for ``wave drive`` to read."""

    def test_each_word_on_a_snapshots_no_verdict_and_on_nothing_else(self) -> None:
        going: dict[str, object] = {"status": "in_progress", "conclusion": None}
        stop: dict[str, object] = {"conclusion": "cancelled", "head_sha": C}
        tip = world(C, runs({**going, "head_sha": C}))
        cases: list[tuple[str, dict[str, Answer], str]] = [
            ("the tip's own run", tip, "tip"),
            ("an older run under the tip's stopped one", world(C, runs(stop, {**going, "head_sha": C})), "tip"),
            ("one under another commit's stopped run", world(C, runs({**stop, "head_sha": B}, {**going, "head_sha": C})), "tip"),
            ("one under another commit's judged run", world(C, runs({"conclusion": "success", "head_sha": B}, {**going, "head_sha": C})), "tip"),
            ("one under another commit's active run", world(C, runs({**going, "head_sha": B}, {**going, "head_sha": C})), "tip"),
            ("a run at another commit alone", world(C, runs({**going, "head_sha": A})), "older"),
            ("another commit's run under the tip's stopped one", world(C, runs(stop, {**going, "head_sha": A})), "none"),
            ("a named source", pushless_world(), "source"),
            ("nothing", world(C, runs(stop)), "none"),
        ]
        for name, answers, word in cases:
            with self.subTest(name):
                gate = gate_stub("pending", "checks still running")
                rc, out, err, _ = base_run(answers, ["main", "--snapshot", "--interim"], gate=gate)
                self.assertEqual(rc, 4, out + err)
                self.assertEqual([line for line in out.splitlines() if "activity" in line], [f"  activity {word} {C}"])
                self.assertEqual(base.read_activity(out, C), base.Activity(word))
                self.assertEqual("(older run " in out, name.startswith(("one under", "an older run")), out)
                _, out, _, _ = base_run(answers, ["main", "--interim"], gate=gate)
                self.assertNotIn("activity", out, "the line is the snapshot's alone")
        for conclusion, code in (("success", 0), ("failure", 1)):
            rc, out, _, _ = base_run(world(C, runs({"conclusion": conclusion, "head_sha": C})), ["main", "--snapshot"])
            self.assertEqual(rc, code, out)
            self.assertNotIn("activity", out)

    def test_passed_legs_whose_last_read_did_not_hold_are_no_pending_source(self) -> None:
        """PR #2086's review: admission is held all the same, and nothing that runs would end it."""
        unread = undated_tip_world()
        unread[f"repos/o/r/contents/.github/workflows/other.yml?ref={C}"] = (1, "gh: HTTP 502")
        for answers, why in ((undated_tip_world(), "the tip's age could not be read"), (unread, "runs on push could not be read")):
            with self.subTest(why):
                rc, out = undated_tip_report(answers)
                self.assertEqual(rc, 4, out)
                self.assertIn(why, out)
                self.assertTrue(fleet_gate.verdict_line(out, "o/r").endswith("— waiting for other"), out)
                self.assertIs(base.read_activity(out, C), base.Activity.NONE, out)

    def test_a_snapshots_refusal_says_what_holds_it_on_every_route(self) -> None:
        """WHAT A SNAPSHOT WAITS FOR: the line the launch gate shows, by the route to it, and the unnamed line
        an older driver matches whole after it."""
        going: dict[str, object] = {"status": "in_progress", "conclusion": None}
        good: dict[str, object] = {"conclusion": "success"}
        stop: dict[str, object] = {"conclusion": "cancelled"}
        now = "2027-01-15T07:59:40Z"
        red: list[dict[str, object]] = [{"conclusion": "failure", "head_sha": A, "id": 2000 - i} for i in range(11)]
        contradictory = world(C, runs(*red[:10]), **{
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": runs(*red[1:])})
        moved = world(C, runs({**good, "head_sha": C}), **{
            "repos/o/r/commits/main": [json.dumps({"sha": C}), json.dumps({"sha": B})]})
        gone = dict(moved, **{"repos/o/r/commits/main": [json.dumps({"sha": C}), (1, "gh: HTTP 502")]})
        cases: list[tuple[str, dict[str, Answer], str]] = [
            ("a run in flight at another commit", world(C, runs({**going, "head_sha": A})), "waiting for ci"),
            ("the tip's newest run stopped", world(C, runs({**stop, "head_sha": C})), "waiting for ci"),
            ("the tip's stopped run under another commit's newer one",
             world(C, runs({**good, "head_sha": B}, {**stop, "head_sha": C})), "waiting for ci"),
            ("contradictory pages", contradictory, "waiting for ci"),
            ("a pending source", pushless_world(), "waiting for ci"),
            ("a first run window", world(C, runs({**good, "head_sha": C, "created_at": now}), **newcomer()), "waiting for other"),
            ("a proof over a workflow with no run", world(C, runs({**good, "head_sha": A}), **newcomer()), "waiting for other"),
            ("a proof that fails", world(C, runs({**good, "head_sha": A})), "waiting for ci"),
            ("the tip moved", moved, f"the tip moved to {B[:8]} while it was read"),
            ("the tip did not read again", gone, "the tip could not be read again"),
        ]
        for name, answers, said in cases:
            with self.subTest(name):
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"], gate=gate_stub("pending", "checks still running"))
                self.assertEqual(rc, 4, out + err)
                self.assertTrue(out.startswith(f"(snapshot: no admission proof for the tip; {said}"), out)
                self.assertEqual(fleet_gate.verdict_line(out, "o/r"), f"o/r main: NO VERDICT for the tip {C[:8]} — {said}")
                self.assertIn(f"\no/r main: NO VERDICT for the tip {C[:8]} — not green, not red (see above)\n", out)
        with self.subTest("the tip's own run in flight, named on the line it always had"):
            _, out, _, _ = base_run(world(C, runs({**going, "head_sha": C})), ["main", "--snapshot"])
            self.assertEqual(fleet_gate.verdict_line(out, "o/r"), f"o/r main: NO VERDICT for the tip {C[:8]} — pending: its own run"
                             " of ci is still in flight; not green, not red (see above)")

    def test_a_tip_no_run_dates_names_the_way_out(self) -> None:
        """ludics#2107: it holds on every read, so its line says what ends it; a run at the tip whose time
        does not read is dated by no push, and says only that."""
        out = undated_tip_report(undated_tip_world())[1]
        self.assertIn("other may run on push and has no run on main, and the tip's age could not be read:"
                      f" no push run at {C[:8]} dates it. A push to main that starts a run clears this, and so does"
                      " disabling other if it is not meant to run there", out)
        # The first way out, taken: a run at the tip, older than the grace, dates it.
        dated = undated_tip_world()
        page = runs({"conclusion": "cancelled", "head_sha": C, "id": 9}, {"conclusion": "success", "head_sha": A, "id": 1})
        for per_page in (10, 100):
            dated[f"repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page={per_page}"] = page
        rc, out = undated_tip_report(dated)
        self.assertEqual(rc, 0, out)
        # The second: the workflow disabled.
        off = undated_tip_world()
        off["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
            {"id": 1, "name": "ci", "path": CI_YML},
            {"id": 2, "name": "other", "path": ".github/workflows/other.yml", "state": "disabled_manually"}]})
        rc, out = undated_tip_report(off)
        self.assertEqual(rc, 0, out)

    def test_the_legs_green_waits_no_window_for_a_workflow_that_is_not_on_the_branch(self) -> None:
        # ludics#2418. A tip no run dates holds all the same.
        for dated, gone, expected in ((True, True, 0), (True, False, 4), (False, True, 4)):
            with self.subTest(dated=dated, gone=gone):
                answers = undated_tip_world()
                if dated:
                    page = runs({"conclusion": "cancelled", "head_sha": C, "id": 9, "created_at": "2027-01-15T07:59:40Z"},
                                {"conclusion": "success", "head_sha": A, "id": 1})
                    for per_page in (10, 100):
                        answers[f"repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page={per_page}"] = page
                if gone:
                    answers[f"repos/o/r/contents/.github/workflows/other.yml?ref={C}"] = (1, "gh: Not Found (HTTP 404)\n")
                    answers[f"repos/o/r/contents/.github/workflows?ref={C}"] = json.dumps([{"type": "file", "path": CI_YML}])
                rc, out = undated_tip_report(answers)
                self.assertEqual((rc, out.count("  off-branch other")), (expected, int(gone)), out)

    def test_the_reader_takes_the_last_line_about_the_tip_and_no_other_words(self) -> None:
        none, older = f"  activity none {C}\n", f"  activity older {C}\n"
        cases: list[tuple[str, base.Activity | None]] = [
            (none, base.Activity.NONE), (none + "(ci is running now)\n" + older, base.Activity.OLDER), (older + none, base.Activity.NONE),
            ("", None), (none.replace(C, B), None), (older + none.replace(C, B), None), (f"  activity later {C}\n", None),
            (f"           (ci is running now at {C[:8]})\n", None), (f"note:{none}", None)]
        for report, word in cases:
            with self.subTest(report=report):
                self.assertIs(base.read_activity(report, C), word)
        self.assertIsNone(base.read_activity(none, ""), "an unread tip sample matches nothing")


class NamedSources(unittest.TestCase):
    def test_a_clean_merge_of_a_green_head_judges_a_retired_workflow(self) -> None:
        rc, out, _, _ = base_run(pushless_world(), ["main"],
                                 gate=gate_stub("green", "o/r#7 @eeeeeeee: green — 1 build checks passed"))
        self.assertEqual(rc, 0, out)
        self.assertIn(f"o/r main: green (tip {C[:8]}; ci judged by PR #7's head run (roll-forward rule))", out)
        self.assertIn("(roll-forward rule): o/r#7 @eeeeeeee: green — 1 build checks passed", out)

    def test_no_interim_green_on_a_round_that_contradicts_an_earlier_one(self) -> None:
        """ludics-lite#550 under --interim (the gate's ``base --wait --interim``): round one reads an
        older red beside the tip's run in flight, round two a stale page (and a stale deeper read)
        that drops the red, round three the tip's own red. The interim is not taken on round two."""
        def at(sha: str, rid: int, created: str, **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, **more}
        fly = at(C, 10, "2026-10-05T10:30:00Z", status="in_progress", conclusion=None)
        red = at(B, 9, "2026-10-05T10:20:00Z", conclusion="failure")
        prev = at(A, 8, "2026-10-05T10:00:00Z")
        answers = pushless_world()
        answers.update({
            f"repos/o/r/contents/.github/workflows/ci.yml?ref={C}": DOCS_IGNORED,
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10": [
                runs(fly, red, prev), runs(fly, prev),
                runs(at(C, 10, "2026-10-05T10:30:00Z", conclusion="failure"), red, prev)],
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": runs(fly, prev),
            "repos/o/r/actions/runs/10": json.dumps({"status": "in_progress"}),
        })
        clock = FakeClock()
        rc, out, _, _ = base_run(answers, ["main", "--wait=900", "--interim"], clock=clock,
                                 gate=gate_stub("green", "o/r#7 @eeeeeeee: green — 1 build checks passed"),
                                 knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 1, out)
        self.assertNotIn("interim (tip", out)
        self.assertIn(f"RED      ci — failure at {C[:8]}", out)
        self.assertEqual(len(clock.slept), 2, "three rounds")

    def test_a_gate_verdict_outside_the_vocabulary_is_unknown(self) -> None:
        rc, _, err, _ = base_run(pushless_world(), ["main"], gate=gate_stub("superseded", "x"))
        self.assertEqual(rc, 3)
        self.assertIn("could not read a verdict source for o/r main's tip", err)

    def test_a_refusal_inside_the_gate_ends_the_command_with_two(self) -> None:
        message = "pr-review.sh: the installed gh refused this script's own call"
        with self.assertRaises(GhRefusedOwn):
            gh = Endpoints(pushless_world())
            b = base.Base(GhSession(config(), run=gh), base.load_knobs(KNOBS), "o/r",
                          gate=gate_stub("green", "x", refuse=message))
            b.tip_pr_head_verdict("main", C, [])
        rc, _, err, _ = base_run(pushless_world(), ["main"], gate=gate_stub("green", "x", refuse=message))
        self.assertEqual((rc, err), (2, message + "\n"))


# --- the interim's chain (#1016) ---------------------------------------------------------------
# The tip C (PR #7, head H) with its own ci run in flight; below it the merges B (PR #6, head F)
# and A (PR #5, head G), each a GitHub merge with its own run in flight; and a green at Z.
F, G, Z = "f" * 40, "8" * 40, "0" * 40
HEAD_OF = {C: (7, H, B), B: (6, F, A), A: (5, G, Z)}


# The refusal of a green that rests on no push run of ``weekly``, where an answer of the command had one.
DISAGREE = "waiting for weekly: GitHub's answers disagree about its push runs on main, so read again"


def gate_by(verdicts: dict[str, str]) -> base.GateRunner:
    """Source (a)'s gate per PR number: each link's head is judged as itself."""
    def gate(num: str) -> base.GateSignal | None:
        return base.GateSignal(verdicts.get(num, "green"), f"o/r#{num}: {verdicts.get(num, 'green')}")
    return gate


def merge(first: str, head: str) -> str:
    return json.dumps({"parents": [{"sha": first}, {"sha": head}],
                       "commit": {"committer": {"email": "noreply@github.com"},
                                  "verification": {"verified": True}}})


class InterimChain(unittest.TestCase):
    """#1016: under --interim, an older run in flight no longer refuses when every merge from the
    tip's first parent down to its commit is a green roll-forward of its own and none of their push
    runs is red. Every link is named on the verdict line; anything unreadable is no chain."""

    def _world(self, page: list[dict[str, object]] | None = None, *, deeper: list[dict[str, object]] | None = None,
               wids: Sequence[tuple[int, str]] = ((1, "ci"),)) -> dict[str, Answer]:
        def at(sha: str, rid: int, created: str, wid: int = 1, name: str = "ci", **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created,
                    "run_attempt": 1, "workflow_id": wid, "name": name, **more}
        fly: dict[str, object] = {"status": "in_progress", "conclusion": None}
        answers = world(C, "")
        answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps(
            {"workflows": [{"id": w, "name": n} for w, n in wids]})
        for w, n in wids:
            rows = page if page is not None else [
                at(C, 10 * w, "2026-11-10T10:30:00Z", w, n, **fly),
                at(B, 10 * w + 1, "2026-11-10T10:20:00Z", w, n, **fly),
                at(A, 10 * w + 2, "2026-11-10T10:10:00Z", w, n, **fly),
                at(Z, 10 * w + 3, "2026-11-10T10:00:00Z", w, n)]
            answers[f"repos/o/r/actions/workflows/{w}/runs?branch=main&event=push&per_page=10"] = runs(*rows[:10])
            answers[f"repos/o/r/actions/workflows/{w}/runs?branch=main&event=push&per_page=100"] = runs(
                *(deeper if deeper is not None else rows))
            answers[f"repos/o/r/actions/workflows/{w}"] = json.dumps({"path": f".github/workflows/{n}.yml"})
            answers[f"repos/o/r/contents/.github/workflows/{n}.yml?ref={C}"] = DOCS_IGNORED
            for r in [*rows, *(deeper or [])]:
                answers[f"repos/o/r/actions/runs/{r['id']}"] = json.dumps(
                    {"status": r.get("status", "completed"), "run_attempt": 1})
        for sha, (num, head, first) in HEAD_OF.items():
            answers[f"repos/o/r/commits/{sha}"] = merge(first, head)
            answers[f"repos/o/r/commits/{sha}/pulls?per_page=100"] = json.dumps([
                {"number": num, "merged_at": "2026-11-10T08:00:53Z", "merge_commit_sha": sha,
                 "head": {"sha": head, "ref": "claude/topic"}, "base": {"ref": "main"}}])
            answers[f"repos/o/r/actions/runs?head_sha={head}&per_page=100"] = json.dumps({"workflow_runs": [
                {"created_at": "2026-11-10T07:41:00Z", "id": 8000 + 10 * num + w, "workflow_id": w,
                 "status": "completed", "conclusion": "success", "run_attempt": 1} for w, _ in wids]})
            for w, _ in wids:
                answers[f"repos/o/r/actions/runs/{8000 + 10 * num + w}/jobs?per_page=100"] = json.dumps(
                    {"jobs": [{"name": "build", "conclusion": "success"}]})
            answers[self.at(sha)] = json.dumps({"workflow_runs": [
                r for w, _ in wids for r in json.loads(str(
                    answers[f"repos/o/r/actions/workflows/{w}/runs?branch=main&event=push&per_page=100"]
                ))["workflow_runs"] if r["head_sha"] == sha]})
        return answers

    @staticmethod
    def at(sha: str) -> str:
        return f"repos/o/r/actions/runs?head_sha={sha}&event=push&branch=main&per_page=100"

    def _base(self, answers: dict[str, Answer], *flags: str, verdicts: dict[str, str] | None = None,
              records: str = "") -> tuple[int, str, Endpoints]:
        with tempfile.TemporaryDirectory() as d:
            args = ["main", "--wait=120", "--interim", *flags]
            if records:
                # No commit declares integration legs, unless the case answers for one.
                answers = {**{f"repos/o/r/contents/.github?ref={sha}": '[{"name": "workflows"}]' for sha in (A, B, C)}, **answers}
                path = os.path.join(d, "records")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(records)
                args += ["--integration-records", path]
            args = [a.replace("@DIR@", d) for a in args]
            rc, out, err, gh = base_run(answers, args, clock=FakeClock(), gate=gate_by(verdicts or {}),
                                        knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        return rc, out + err, gh

    def test_a_pause_ends_with_a_newcomers_window_behind_the_interims_green(self) -> None:
        """The absence grace again (``WaitLoop``'s case), held by the last read before the interim's green."""
        page: list[dict[str, object]] = [
            {"status": "in_progress", "conclusion": None, "head_sha": C, "id": 10, "created_at": "2027-01-15T07:59:40Z"},
            {"conclusion": "success", "head_sha": Z, "id": 1}]
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as state:
            rc, out, err, _ = base_run({**self._world(page), **newcomer()},
                                       ["main", "--wait=900", "--interim"], clock=clock, state=state, gate=gate_by({}))
        self.assertEqual((rc, clock.slept), (0, [60, 120, 100]), out + err)
        self.assertIn("green, interim", out)

    def test_a_chain_of_green_roll_forwards_is_green_and_names_every_link(self) -> None:
        rc, out, _ = self._base(self._world())
        self.assertEqual(rc, 0, out)
        self.assertIn(f"o/r main: green, interim (tip {C[:8]}; ci still running at the tip, judged meanwhile by"
                      " PR #7's head run (roll-forward rule); older runs in flight, every merge below the tip to"
                      f" them a green roll-forward: {A[:8]} (PR #5, head {G[:8]}), {B[:8]} (PR #6, head {F[:8]}))",
                      out)
        self.assertEqual(out.count("  chain    "), 2, out)

    def test_a_report_the_gate_can_pass_names_the_full_tip_and_no_other_does(self) -> None:
        """GO_IMPLEMENT and a launch name the full SHA, so the gate's report carries it on a line of its
        own under the verdict; a snapshot's NO VERDICT has it on its activity line alone."""
        tip_line = f"  tip      {C}"
        done: dict[str, object] = {"conclusion": "success", "head_sha": C}
        for name, answers, flags, expected in (
            ("green", world(C, runs(done)), (), 0),
            ("interim", self._world(), ("--wait=0", "--snapshot", "--interim"), 0),
            ("red", world(C, runs({**done, "conclusion": "failure"})), (), 1),
            ("no verdict", self._world(), ("--wait=0", "--snapshot"), 4),
        ):
            with self.subTest(name):
                rc, out, _, _ = base_run(answers, ["main", *flags], clock=FakeClock(), gate=gate_by({}),
                                         knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
                self.assertEqual(rc, expected, out)
                self.assertEqual(out.splitlines()[1:2] == [tip_line], expected != 4, out)
                self.assertEqual(out.count(C), 1, out)

    def test_a_push_run_the_chain_read_counts_in_the_round_after_it(self) -> None:
        """PR #2344's confirm: the chain's branch-wide answer shows a push run of ``weekly``, whose own page is
        stale and empty, and then the tip's run finishes, so the round after it reads ``lint``'s trailing proof."""
        def at(sha: str, rid: int, created: str, wid: int = 1, name: str = "ci", **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, "workflow_id": wid,
                    "name": name, "run_attempt": 1, **more}
        fly: dict[str, Any] = {"status": "in_progress", "conclusion": None}
        first = [at(C, 10, "2026-11-10T10:30:00Z", **fly), at(B, 11, "2026-11-10T10:20:00Z", **fly), at(Z, 13, "2026-11-10T10:00:00Z")]
        lint, weekly = ".github/workflows/lint.yml", ".github/workflows/weekly.yml"
        for case, seen, expected in (("the control: no answer has a run of it", [], 0),
                                     ("the chain read one", [at(B, 31, "2026-11-10T10:20:00Z", 3, "weekly")], 4)):
            with self.subTest(case):
                answers = self._world(first)
                answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
                    {"id": 1, "name": "ci", "path": CI_YML}, {"id": 2, "name": "lint", "path": lint},
                    {"id": 3, "name": "weekly", "path": weekly}]})
                answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
                    runs(*first), runs(at(C, 10, "2026-11-10T10:30:00Z"), at(B, 11, "2026-11-10T10:20:00Z"), first[2])]
                answers["repos/o/r/actions/runs/10"] = json.dumps({"status": "completed", "run_attempt": 1})
                answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = [
                    runs(), runs(at(A, 21, "2026-11-10T10:10:00Z", 2, "lint"))]
                answers["repos/o/r/actions/workflows/3/runs?branch=main&event=push&per_page=10"] = runs()
                for wid, path, body in ((2, lint, 'on:\n  push:\n    paths: ["lint/**"]\n'), (3, weekly, "on: workflow_dispatch\n")):
                    answers[f"repos/o/r/actions/workflows/{wid}"] = json.dumps({"path": path})
                    answers[f"repos/o/r/contents/{path}?ref={C}"] = body
                answers[f"repos/o/r/compare/{A}...{C}?per_page=250"] = json.dumps({"total_commits": 2, "behind_by": 0, "commits": [
                    {"sha": B, "parents": [{"sha": A}]}, {"sha": C, "parents": [{"sha": B}]}]})
                for sha, path in ((B, "src/x.ml"), (C, weekly)):
                    answers[f"repos/o/r/commits/{sha}?per_page=100"] = json.dumps({"files": [{"filename": path}]})
                answers[f"repos/o/r/contents/.github/workflows?ref={C}"] = json.dumps(
                    [{"type": "file", "path": path} for path in (CI_YML, lint, weekly)])
                answers[self.at(B)] = runs(first[1], *seen)
                rc, out, err, gh = base_run(answers, ["main", "--snapshot", "--interim"], clock=FakeClock(), gate=gate_by({}))
                self.assertEqual((rc, gh.asked.count(self.at(B))), (expected, 1), out + err)
                self.assertEqual("NO VERDICT for the tip cccccccc — waiting for lint\n" in out, expected == 4, out)
                self.assertEqual("  pushless weekly" in out, expected == 0, out)

    def test_no_green_past_the_chain_rests_on_no_push_run_where_the_chain_read_one(self) -> None:
        """PR #2344's second confirm: ``weekly``'s own page is empty and its file declares no push, or is not at the tip, but the chain's
        answer at B shows a push run of it. The interim refuses, and so does the covered tip of the round after it."""
        def at(sha: str, rid: int, created: str, wid: int = 1, name: str = "ci", **more: object) -> dict[str, object]:
            return {"conclusion": "success", "head_sha": sha, "id": rid, "created_at": created, "workflow_id": wid,
                    "name": name, "run_attempt": 1, **more}
        fly: dict[str, Any] = {"status": "in_progress", "conclusion": None}
        first = [at(C, 10, "2026-11-10T10:30:00Z", **fly), at(B, 11, "2026-11-10T10:20:00Z", **fly), at(Z, 13, "2026-11-10T10:00:00Z")]
        ended = [at(C, 10, "2026-11-10T10:30:00Z"), at(B, 11, "2026-11-10T10:20:00Z"), first[2]]
        weekly, page = ".github/workflows/weekly.yml", "repos/o/r/actions/workflows/%d/runs?branch=main&event=push&per_page=10"
        for path, pages, green in (("the interim", [runs(*first)], "green, interim (tip cccccccc;"),
                                   ("a covered tip after a reround", [runs(*first), runs(*ended)], "green (tip cccccccc)")):
            for flag, seen, gone in itertools.product(("--snapshot", "--wait=120"), (False, True), (False, True)):
                with self.subTest(path, flag=flag, seen=seen, gone=gone):
                    answers = self._world(first)
                    answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
                        {"id": 1, "name": "ci", "path": CI_YML}, {"id": 3, "name": "weekly", "path": weekly},
                        {"id": 4, "name": "probe", "path": ".github/workflows/probe.yml"}]})
                    answers[page % 1], answers[page % 3], answers[page % 4] = list(pages), runs(), runs()
                    answers["repos/o/r/actions/workflows/4"] = json.dumps({"path": ".github/workflows/probe.yml"})
                    if len(pages) > 1:
                        answers["repos/o/r/actions/runs/10"] = json.dumps({"status": "completed", "run_attempt": 1})
                    answers["repos/o/r/actions/workflows/3"] = json.dumps({"path": weekly})
                    answers[f"repos/o/r/contents/{weekly}?ref={C}"] = (1, "gh: HTTP 404\n") if gone else "on: workflow_dispatch\n"
                    answers[f"repos/o/r/contents/.github/workflows?ref={C}"] = json.dumps([{"type": "file", "path": CI_YML}])
                    answers[self.at(B)] = runs(first[1], *([at(B, 31, "2026-11-10T10:20:00Z", 3, "weekly")] if seen else []))
                    rc, out, err, _ = base_run(answers, ["main", flag, "--interim"], clock=FakeClock(), gate=gate_by({}))
                    self.assertEqual(rc, 4 if seen else 0, out + err)
                    said = "NO VERDICT for the tip cccccccc — " + DISAGREE if seen else green
                    self.assertTrue(str(fleet_gate.verdict_line(out, "o/r")).startswith(f"o/r main: {said}"), out)
                    self.assertFalse(seen and ("main: green" in out or "  pushless" in out), out)
                    self.assertEqual("  off-branch weekly" in out, gone and not seen, out)
                    # What the answers say of ``weekly`` is no doubt about ``probe``.
                    self.assertEqual(out.count("  off-branch probe"), 1, out)

    def test_every_reader_of_the_branchs_push_runs_records_them(self) -> None:
        # ``older_runs`` is asked only of a workflow with a run at the tip, so no report can show its record alone.
        page = runs({"workflow_id": 7, "head_sha": C, "conclusion": "cancelled"})
        readers: dict[str, Callable[[base.Base], object]] = {
            "repos/o/r/actions/workflows/7/runs?branch=main&event=push&per_page=10": lambda b: b.runs_page("7", "main", 10),
            self.at(C): lambda b: b.runs_at(C, "main"),
            "repos/o/r/actions/workflows/7/runs?branch=main&event=push&per_page=100": lambda b: b.older_runs("7", "main", C)}
        for endpoint, read in readers.items():
            with self.subTest(endpoint):
                b = base.Base(GhSession(config(), run=Endpoints({endpoint: page}), sleep=lambda _s: None), base.load_knobs(KNOBS), "o/r")
                self.assertIsNotNone(read(b))
                self.assertEqual(b.ran, {"7"})

    def test_without_interim_nothing_of_the_chain_is_read(self) -> None:
        rc, out, _, gh = base_run(self._world(), ["main", "--wait=120"], clock=FakeClock(), gate=gate_by({}),
                                  knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
        self.assertEqual(rc, 4, out)
        self.assertNotIn("green, interim", out)
        self.assertFalse([e for e in gh.asked if "/pulls" in e or "head_sha=" in e or e.startswith(f"repos/o/r/commits/{B}")])

    def test_two_workflows_each_merge_named_once(self) -> None:
        rc, out, _ = self._base(self._world(wids=((1, "ci"), (2, "lint"))))
        self.assertEqual(rc, 0, out)
        line = next(ln for ln in out.split("\n") if "green, interim" in ln)
        self.assertEqual((line.count(A[:8]), line.count(B[:8])), (1, 1), line)
        self.assertIn(f"  chain    {B[:8]} — ci, lint in flight there;", out)

    def test_a_run_past_the_page_of_ten_and_merges_whose_runs_ended(self) -> None:
        """The run at A off the page (only the deeper read holds it); B's runs cancelled, or never
        made: B is a link all the same, judged by its own head."""
        def row(sha: str, rid: int, minute: int, **more: object) -> dict[str, object]:
            return {"conclusion": "cancelled", "head_sha": sha, "id": rid,
                    "created_at": f"2026-11-10T10:{minute:02d}:00Z", "run_attempt": 1, **more}
        page = [row(C, 50, 59, status="in_progress", conclusion=None)] + [row(B, 40 + i, 50 - i) for i in range(9)]
        deeper = page + [row(A, 30, 20, status="in_progress", conclusion=None), row(Z, 29, 10, conclusion="success")]
        answers = self._world(page, deeper=deeper)
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"  chain    {B[:8]} — no run in flight there;", out)
        answers[self.at(B)] = json.dumps({"workflow_runs": []})
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 0, out)
        answers[f"repos/o/r/commits/{B}/pulls?per_page=100"] = "[]"
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertIn(f"(no interim verdict for ci: the merge {B[:8]} between the tip and the run(s) in flight is"
                      " not a green roll-forward:", out)

    def test_a_link_whose_head_is_not_green_holds(self) -> None:
        for verdict in ("red", "pending", "absent"):
            with self.subTest(verdict):
                rc, out, _ = self._base(self._world(), verdicts={"5": verdict})
                self.assertEqual(rc, 4, out)
                self.assertNotIn("green, interim", out)
                self.assertIn(f"(no interim verdict for ci: ci in flight at the merge {A[:8]} is not a green"
                              f" roll-forward: ", out)

    def test_a_red_in_the_span_holds_even_under_a_newer_green(self) -> None:
        answers = self._world()
        answers[self.at(B)] = runs({"head_sha": B, "id": 11, "status": "in_progress", "conclusion": None},
                                   {"head_sha": B, "id": 99, "conclusion": "failure", "run_attempt": 2})
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertIn(f"(no interim verdict for ci: ci in flight at the merge {B[:8]}: its push run 99 of ci"
                      " concluded failure, a red in the span)", out)

    def test_an_advisory_only_red_in_the_span_is_released_under_the_flag(self) -> None:
        answers = self._world()
        answers[self.at(B)] = runs({"head_sha": B, "id": 11, "status": "in_progress", "conclusion": None},
                                   {"head_sha": B, "id": 99, "conclusion": "failure", "run_attempt": 1})
        answers["repos/o/r/contents/.github/ship-pr-advisory-checks"] = ADVISORY
        answers["repos/o/r/actions/runs/99/attempts/1/jobs?per_page=100"] = json.dumps(
            {"jobs": [job(UBUNTU, "success"), job(MAC, "failure")]})
        for rid in (11, 12):
            answers[f"repos/o/r/actions/runs/{rid}/jobs?per_page=100"] = json.dumps({"jobs": [job(UBUNTU, None)]})
        for num, _head, _first in HEAD_OF.values():
            answers[f"repos/o/r/actions/runs/{8000 + 10 * num + 1}/jobs?per_page=100"] = json.dumps(
                {"jobs": [job(UBUNTU, "success")]})
        rc, out, _ = self._base(answers, "--advisory-red", "@DIR@/adv.json")
        self.assertEqual(rc, 0, out)
        self.assertIn(f"(run 11 of ci at {B[:8]} is still running (job 'fixtures (ubuntu)' is still running (or"
                      " queued) and is not advisory) — excused by the chain of green roll-forwards below)", out)
        self.assertNotIn("holds the interim:", out, "an excused run is not also named as holding")
        self.assertIn(f"  advisory-red  ci — failure at {B[:8]} (2026-09-10T00:58:00Z), in the chain below the tip,"
                      f" only in advisory job(s): {MAC} (failure)  https://x/1001\n", out)
        rc, out, _ = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertIn("its push run 99 of ci concluded failure, a red in the span)", out)

    def test_an_integration_record_at_a_link(self) -> None:
        """A failed record at a link holds; a passed one does not stand in for the link's head."""
        rc, out, _ = self._base(self._world(), records=f"{B}\tfail\treq-1\t2026-11-10T09:00:00Z\n")
        self.assertEqual(rc, 4, out)
        self.assertIn(f"ci in flight at the merge {B[:8]}: integration record req-1 judged the merge {B[:8]} and concluded fail", out)
        rc, out, _ = self._base(self._world(), verdicts={"6": "red"},
                                records=f"{B}\tpass\treq-1\t2026-11-10T09:00:00Z\n")
        self.assertEqual(rc, 4, out)
        self.assertIn(f"ci in flight at the merge {B[:8]} is not a green roll-forward", out)

    def test_a_link_whose_integration_legs_passed_needs_no_green_head(self) -> None:
        """#964: a complete set at B stands in for B's head and for A's below it; an incomplete one,
        or a red leg, does not; and a red push run at B still holds."""
        both = "".join(leg_row(leg, sha=B) for leg in ("linux", "macos"))
        legs: dict[str, Answer] = {f"repos/o/r/contents/.github/integration-legs?ref={B}": LEGS}
        listed: dict[str, Answer] = {"repos/o/r/actions/workflows?per_page=100": json.dumps(
            {"workflows": [{"id": 1, "name": "ci", "path": CI_YML}]})}
        red_heads = {"5": "red", "6": "red"}
        rc, out, gh = self._base({**self._world(), **legs, **listed}, verdicts=red_heads, records=both)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"{A[:8]} (below {B[:8]}'s legs), {B[:8]} (integration legs linux w-linux-9 on tuf,"
                      " macos w-macos-9 on mac-studio))", out)
        self.assertNotIn(f"repos/o/r/commits/{A}/pulls?per_page=100", gh.asked)
        with self.subTest("two merges below the legs"):
            page: list[dict[str, object]] = [
                {"head_sha": sha, "id": rid, "created_at": f"2026-11-10T10:{30 - rid}:00Z", "run_attempt": 1, "workflow_id": 1,
                 "name": "ci", "status": "completed" if sha == H else "in_progress", "conclusion": "success" if sha == H else None}
                for rid, sha in enumerate((C, B, A, Z, H), 10)]
            deep: dict[str, Answer] = {**self._world(page), **legs, **listed, self.at(Z): runs(page[3]),
                                       f"repos/o/r/contents/.github?ref={Z}": '[{"name": "workflows"}]'}
            rc, out, _ = self._base(deep, verdicts=red_heads, records=both)
            self.assertEqual(rc, 0, out)
            self.assertIn(f"{Z[:8]} (below {B[:8]}'s legs), {A[:8]} (below {B[:8]}'s legs), {B[:8]} (integration legs", out)
        cases: list[tuple[str, str, dict[str, Answer], str]] = [
            ("one leg", leg_row("linux", sha=B), {}, "is not a green roll-forward"),
            ("a red leg", both + leg_row("macos", "fail", sha=B, hour=10), {}, "macos w-macos-10 on mac-studio judged the merge"),
            ("a red push run there", both, {self.at(B): runs({"head_sha": B, "id": 99, "conclusion": "failure"})}, "a red in the span"),
            ("a workflow they do not speak for", both, {f"repos/o/r/contents/.github/integration-legs?ref={B}":
                                                       LEGS.replace("ci.yml", "other.yml")}, "is not a green roll-forward"),
            ("legs that cannot be read", both, {f"repos/o/r/contents/.github/integration-legs?ref={B}": (1, "gh: HTTP 502")},
             "could not be read"),
        ]
        for name, records, more, why in cases:
            with self.subTest(name):
                answers: dict[str, Answer] = {**self._world(), **legs, **listed, **more}
                rc, out, _ = self._base(answers, verdicts=red_heads, records=records)
                self.assertEqual(rc, 4, out)
                self.assertIn(why, out)

    def test_a_red_below_a_link_whose_legs_passed_holds(self) -> None:
        """The checkpoint's finding on ludics#2025: B's passes spare A its PR head, not its reds."""
        both = "".join(leg_row(leg, sha=B) for leg in ("linux", "macos"))
        world: dict[str, Answer] = {
            **self._world(), "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci", "path": CI_YML}]}),
            **{f"repos/o/r/contents/.github/integration-legs?ref={sha}": LEGS for sha in (A, B)}}
        red_run: dict[str, Answer] = {self.at(A): runs({"head_sha": A, "id": 12, "status": "in_progress", "conclusion": None},
                                    {"head_sha": A, "id": 99, "conclusion": "failure", "run_attempt": 1})}
        red_heads = {"5": "red", "6": "red"}
        cases: list[tuple[str, str, dict[str, Answer], str]] = [
            ("a red leg", both + leg_row("macos", "fail", sha=A), {}, f"judged the merge {A[:8]} and concluded fail"),
            ("a red push run", both, red_run, "its push run 99 of ci concluded failure, a red in the span"),
            ("an unread listing", both, {self.at(A): (1, "gh: HTTP 502")}, "its push runs could not be read"),
        ]
        for name, records, more, why in cases:
            with self.subTest(name):
                rc, out, _ = self._base({**world, **more}, verdicts=red_heads, records=records)
                self.assertEqual(rc, 4, out)
                self.assertIn(f"ci in flight at the merge {A[:8]}: ", out)
                self.assertIn(why, out)
        with self.subTest("an advisory-only red push run"):
            advisory: dict[str, Answer] = {
                "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY,
                "repos/o/r/actions/runs/99/attempts/1/jobs?per_page=100": json.dumps(
                    {"jobs": [job(UBUNTU, "success"), job(MAC, "failure")]}),
                **{f"repos/o/r/actions/runs/{rid}/jobs?per_page=100": json.dumps({"jobs": [job(UBUNTU, None)]}) for rid in (11, 12)},
                f"repos/o/r/actions/runs/{8000 + 71}/jobs?per_page=100": json.dumps({"jobs": [job(UBUNTU, "success")]})}
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "adv.json")
                rc, out, _ = self._base({**world, **red_run, **advisory}, "--advisory-red", path, verdicts=red_heads, records=both)
                self.assertEqual(rc, 0, out)
                with open(path, encoding="utf-8") as f:
                    self.assertEqual([(row["sha"], row["run"], row["job"]) for row in json.load(f)], [(A, "99", MAC)])

    def test_the_walk_fails_closed(self) -> None:
        cases: list[tuple[str, dict[str, Answer], str]] = [
            ("a parent unreadable", {f"repos/o/r/commits/{B}": (1, "gh: HTTP 502")},
             f"ci in flight at the merge {B[:8]}: its PR head could not be judged"),
            # B itself a green merge (its head is its second parent) whose first parent is no SHA.
            ("a parent not a SHA", {f"repos/o/r/commits/{B}": merge("x", F)},
             f"the first parent of {B[:8]} could not be read"),
            ("a cycle", {f"repos/o/r/commits/{B}": merge(C, F)}, f"meets {C[:8]} twice"),
            ("the link's runs unreadable", {self.at(B): (1, "gh: HTTP 502")},
             f"ci in flight at the merge {B[:8]}: its push runs could not be read"),
            ("a page not a runs page", {self.at(B): json.dumps({"message": "x"})},
             f"ci in flight at the merge {B[:8]}: its push runs could not be read"),
        ]
        for name, more, why in cases:
            with self.subTest(name):
                answers = self._world()
                answers.update(more)
                rc, out, _ = self._base(answers)
                self.assertEqual(rc, 4, out)
                self.assertNotIn("green, interim", out)
                self.assertIn(why, out)

    def test_a_partial_set_at_the_tip_does_not_make_a_red_head_the_tips_red(self) -> None:
        """#964: one leg's pass is no verdict, so the merged head's red only holds the interim."""
        legs: dict[str, Answer] = {f"repos/o/r/contents/.github/integration-legs?ref={C}": LEGS}
        for records in ("", leg_row("linux")):
            with self.subTest(records=records):
                rc, out, _ = self._base({**self._world(), **legs}, verdicts={"7": "red"}, records=records)
                self.assertEqual(rc, 4, out)
                self.assertNotIn("RED", out)

    def test_each_commit_of_the_walk_is_read_once(self) -> None:
        """#1037: the tip's source (a) and each link's judge parse the first parent the walk steps
        to, so no commit is read twice; a tip judged by a record has its parent read by the walk,
        and a parsed parent that is not a SHA is read again through first_parent and still refuses
        (twice per round: it waits through rounds, each reading the tip once)."""
        commits = [f"repos/o/r/commits/{s}" for s in (C, B, A)]
        rc, out, gh = self._base(self._world())
        self.assertEqual(rc, 0, out)
        self.assertEqual([gh.asked.count(e) for e in commits], [1, 1, 1], gh.asked)
        rc, out, gh = self._base(self._world(), records=f"{C}\tpass\treq-1\t2026-11-10T09:00:00Z\n")
        self.assertEqual(rc, 0, out)
        self.assertEqual([gh.asked.count(e) for e in commits], [1, 1, 1], gh.asked)
        answers = self._world()
        answers[f"repos/o/r/commits/{B}"] = merge("x", F)
        rc, out, gh = self._base(answers)
        self.assertEqual(rc, 4, out)
        self.assertIn(f"the first parent of {B[:8]} could not be read", out)
        rounds = gh.asked.count(f"repos/o/r/commits/{C}")
        self.assertGreater(rounds, 0, gh.asked)
        self.assertEqual(gh.asked.count(f"repos/o/r/commits/{B}"), 2 * rounds, gh.asked)

    def test_mixed_workflows_share_the_tip_proof_only_within_a_round(self) -> None:
        """#1094: judge's pushless proof and interim's push proof share only the common reads.
        A second round at the same tip must judge the head again."""
        for rounds in (1, 2):
            with self.subTest(rounds=rounds):
                answers = self._world(wids=((1, "ci"), (2, "nightly")))
                answers[f"repos/o/r/contents/.github/workflows/nightly.yml?ref={C}"] = PUSHLESS
                # Only the tip's push run is in flight; no older chain needs judging.
                page = runs({"head_sha": C, "id": 10, "workflow_id": 1,
                             "status": "in_progress", "conclusion": None,
                             "created_at": "2026-11-10T10:30:00Z", "run_attempt": 1})
                for size in (10, 100):
                    answers[f"repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page={size}"] = page
                if rounds == 2:
                    # The confirmation forces one immediate re-round, whose feed still has the
                    # run in flight. Both rounds therefore exercise judge AND interim.
                    answers["repos/o/r/actions/runs/10"] = [
                        json.dumps({"status": "completed", "run_attempt": 1}),
                        json.dumps({"status": "in_progress", "run_attempt": 1})]
                gates: list[str] = []
                def gate(num: str) -> base.GateSignal:
                    gates.append(num)
                    return base.GateSignal("green", "green")
                rc, out, err, gh = base_run(answers, ["main", "--wait=120", "--interim"],
                                            gate=gate, knobs={"SHIP_PR_BASE_ABSENT_GRACE": "0"})
                self.assertEqual(rc, 0, out + err)
                num, head, _ = HEAD_OF[C]
                self.assertEqual(gates, [str(num)] * rounds)
                for endpoint in (f"repos/o/r/commits/{C}",
                                 f"repos/o/r/commits/{C}/pulls?per_page=100"):
                    self.assertEqual(gh.asked.count(endpoint), rounds, gh.asked)
                # The workflow-dependent run and job reads are still separate for each source.
                self.assertEqual(gh.asked.count(
                    f"repos/o/r/actions/runs?head_sha={head}&per_page=100"), 2 * rounds)
                for wid in (1, 2):
                    self.assertEqual(gh.asked.count(
                        f"repos/o/r/actions/runs/{8000 + 10 * num + wid}/jobs?per_page=100"), rounds)

    def test_the_depth_bound(self) -> None:
        saved = base.INTERIM_CHAIN_DEPTH
        base.INTERIM_CHAIN_DEPTH = 1
        try:
            rc, out, _ = self._base(self._world())
        finally:
            base.INTERIM_CHAIN_DEPTH = saved
        self.assertEqual(rc, 4, out)
        self.assertIn(f"the run(s) in flight at {A[:8]} are not within 1 first-parent commits of the tip", out)

    def test_an_excused_run_that_finished_or_was_re_run_is_read_as_itself(self) -> None:
        for name, doc in (("finished", {"status": "completed", "run_attempt": 1}),
                          ("re-run", {"status": "in_progress", "run_attempt": 2})):
            with self.subTest(name):
                answers = self._world()
                answers["repos/o/r/actions/runs/12"] = json.dumps(doc)
                rc, out, _ = self._base(answers)
                self.assertEqual(rc, 4, out)
                self.assertIn(f"the run 12 of ci at {A[:8]} finished or was re-run while the chain was read", out)


# --- end to end: a fake gh binary that answers by endpoint and applies --jq ----------------------

# --last-green (ludics-lite#602). The red tip R is a merge: first parent P1, second parent X (a PR
# head, an ancestor OFF the first-parent chain); P1 -> P2 -> P3 -> root. D is a merge that landed
# during the rerun, a DESCENDANT of R whose push run went green -- the newest successful push run,
# which the old recipe (`gh run list --status success --limit 1`) took as the last green.
R, P1, P2, P3, X, D = ("1" * 40, "2" * 40, "3" * 40, "4" * 40, "5" * 40, "6" * 40)
CI_YML = ".github/workflows/ci.yml"
LEGS = f"workflow {CI_YML}\nleg linux run linux\nleg macos run macos\n"


def leg_row(leg: str, verdict: str = "pass", sha: str = C, hour: int = 9, rid: str = "") -> str:
    box = {"linux": "tuf", "macos": "mac-studio"}.get(leg, "box")
    return f"{sha}\t{verdict}\t{rid or f'w-{leg}-{hour}'}\t2026-11-10T{hour:02d}:00:00Z\t{leg}\t{box}\n"


BOTH = leg_row("linux") + leg_row("macos")


def newcomer() -> dict[str, Answer]:
    """``other``, a push workflow with no run on the branch, beside ``ci``."""
    other = ".github/workflows/other.yml"
    return {
        "repos/o/r/actions/workflows?per_page=100": json.dumps({"workflows": [
            {"id": 1, "name": "ci", "path": CI_YML}, {"id": 2, "name": "other", "path": other}]}),
        "repos/o/r/actions/workflows/2": json.dumps({"path": other}),
        "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": runs(),
        f"repos/o/r/contents/{other}?ref={C}": "on: push\n"}


def undated_tip_world() -> dict[str, Answer]:
    """A tip whose declared legs all passed, beside a push workflow with no run on the branch and no run at the
    tip to date it by."""
    older = runs({"conclusion": "success", "head_sha": A, "id": 1})
    return world(C, older, **newcomer(), **{
        "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100": older,
        f"repos/o/r/contents/.github/integration-legs?ref={C}": LEGS})


def undated_tip_report(answers: dict[str, Answer]) -> tuple[int, str]:
    """The launch gate's snapshot over ``answers`` with both legs' passes recorded."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "records")
        with open(path, "w", encoding="utf-8") as f:
            f.write(BOTH)
        rc, out, err, _ = base_run(answers, ["main", "--integration-records", path, "--snapshot", "--interim"],
                                   gate=gate_stub("red", "o/r#7: red"))
    return rc, out + err


class IntegrationLegs(unittest.TestCase):
    """THE INTEGRATION LEGS (ludics#964): every declared leg's pass at the tip stands in for a push
    run of the declared workflow that has not judged it; any leg's fail is red whatever else is."""

    OLDER: dict[str, object] = {"conclusion": "success", "head_sha": A, "id": 1}
    FLYING: dict[str, object] = {"status": "in_progress", "conclusion": None}
    UNJUDGED = "; no push run of it has judged the tip"

    def _world(self, *read: Mapping[str, object], legs: str = LEGS, more: Mapping[str, Answer] | None = None) -> dict[str, Answer]:
        rows = [dict(r) for r in read]
        answers = world(C, runs(*rows))
        answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps(
            {"workflows": [{"id": 1, "name": "ci", "path": CI_YML}]})
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=100"] = runs(*rows)
        for r in rows:
            answers[f"repos/o/r/actions/runs/{r.get('id')}"] = json.dumps({"status": r.get("status", "completed"), "run_attempt": 1})
        # The tip is a direct push, so no merged PR's head judges it either.
        answers[f"repos/o/r/commits/{C}"] = json.dumps({"parents": [{"sha": B}]})
        answers[f"repos/o/r/commits/{C}/pulls?per_page=100"] = "[]"
        if legs:
            answers[f"repos/o/r/contents/.github/integration-legs?ref={C}"] = legs
        else:
            answers[f"repos/o/r/contents/.github?ref={C}"] = '[{"name": "workflows"}]'
        answers.update(more or {})
        return answers

    def _base(self, answers: dict[str, Answer], records: str, *flags: str, clock: FakeClock | None = None,
              state: str = "") -> tuple[int, str, Endpoints]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "records")
            with open(path, "w", encoding="utf-8") as f:
                f.write(records)
            args = ["main", "--integration-records", path, *(flags or ("--wait=0", "--snapshot", "--interim"))]
            rc, out, err, gh = base_run(answers, [a.replace("@DIR@", d) for a in args], clock=clock or FakeClock(),
                                        gate=gate_stub("red", "o/r#7: red"), state=state)
        return rc, out + err, gh

    def test_a_pause_ends_with_a_newcomers_window_behind_the_legs_green(self) -> None:
        """The absence grace again (``WaitLoop``'s case), held by the last read before the legs' green."""
        now = "2027-01-15T07:59:40Z"
        flying: dict[str, object] = {**self.FLYING, "head_sha": C, "id": 9, "created_at": now}
        # A third workflow, stopped over its own green at the tip, is held by the grace from the wait's start.
        third: dict[str, object] = {"workflow_id": 3, "name": "third", "head_sha": C}
        stopped: dict[str, Answer] = {
            "repos/o/r/actions/workflows?per_page=100": json.dumps({"workflows": [
                {"id": 1, "name": "ci", "path": CI_YML}, {"id": 2, "name": "other", "path": ".github/workflows/other.yml"},
                {"id": 3, "name": "third", "path": ".github/workflows/third.yml"}]}),
            "repos/o/r/actions/workflows/3/runs?branch=main&event=push&per_page=10": runs(
                {**third, "conclusion": "cancelled", "id": 31, "created_at": now},
                {**third, "conclusion": "success", "id": 30, "created_at": "2027-01-15T07:00:00Z"})}
        for name, more in (("alone", {}), ("beside a stopped workflow, whose grace ends later", stopped)):
            with self.subTest(name), tempfile.TemporaryDirectory() as state:
                clock = FakeClock()
                rc, out, _ = self._base(self._world(flying, self.OLDER, more={**newcomer(), **more}), BOTH, "--wait=900",
                                        clock=clock, state=state)
                self.assertEqual((rc, clock.slept), (0, [60, 120, 100]), out)
                self.assertIn("ci judged by integration legs", out)

    def test_both_legs_stand_in_for_a_push_run_that_has_not_judged_the_tip(self) -> None:
        line = (f"o/r main: green (tip {C[:8]}; ci judged by integration legs linux w-linux-9 on tuf,"
                " macos w-macos-9 on mac-studio)")
        for shape, rows in (
            ("absent", [self.OLDER]),
            ("queued", [{"status": "queued", "conclusion": None, "head_sha": C, "id": 9}, self.OLDER]),
            ("in flight behind an older run", [{**self.FLYING, "head_sha": C, "id": 9}, {**self.FLYING, "head_sha": B, "id": 8}, self.OLDER]),
            ("cancelled", [{"conclusion": "cancelled", "head_sha": C, "id": 9}, self.OLDER]),
        ):
            for order in (BOTH, leg_row("macos") + leg_row("linux")):
                for flags in ((), ("--wait=0",), ("--wait=120",)):
                    with self.subTest(shape, flags=flags):
                        rc, out, _ = self._base(self._world(*rows), order, *flags)
                        self.assertEqual(rc, 0, out)
                        self.assertIn(line, out)
                        self.assertIn(self.UNJUDGED, out)
            with self.subTest(shape, records="none"):
                rc, out, _ = self._base(self._world(*rows), leg_row("linux", sha=A) + leg_row("macos", sha=B))
                self.assertEqual(rc, 4, f"legs at other commits judge nothing here: {out}")

    def test_an_incomplete_set_judges_nothing(self) -> None:
        rows = [{**self.FLYING, "head_sha": C, "id": 9}, self.OLDER]
        for name, records in (("one leg", leg_row("linux")), ("the other", leg_row("macos")),
                              ("an unmarked pass", f"{C}\tpass\treq-1\t2026-11-10T09:00:00Z\n"),
                              ("one leg and an unmarked pass", leg_row("linux") + f"{C}\tpass\treq-1\t2026-11-10T09:00:00Z\n"),
                              ("one leg twice", leg_row("linux") + leg_row("linux", hour=10))):
            with self.subTest(name):
                rc, out, _ = self._base(self._world(*rows), records)
                self.assertEqual(rc, 4, out)
                self.assertNotIn("green (tip", out)
        rc, out, _ = self._base(self._world(*rows), leg_row("linux"))
        self.assertIn(f"no integration record judged the tip {C[:8]} for its leg(s) macos, and", out)

    def test_a_red_leg_is_red_whatever_else_passed(self) -> None:
        green = {"conclusion": "success", "head_sha": C, "id": 9}
        for name, records, said in (
            ("a later pass of the other leg", leg_row("macos", "fail") + leg_row("linux", hour=11), "macos w-macos-9 on mac-studio"),
            ("a timeout", leg_row("macos", "timeout") + leg_row("linux", hour=11), "concluded timeout"),
            ("one leg alone", leg_row("linux", "fail"), "linux w-linux-9 on tuf"),
            ("a tie in time", leg_row("macos") + leg_row("macos", "fail", rid="w-z") + leg_row("linux"), "macos w-z"),
            ("a tie, the other order", leg_row("macos", "fail", rid="w-a") + leg_row("macos") + leg_row("linux"), "macos w-a"),
            ("an unmarked fail", BOTH + f"{C}\tfail\treq-1\t2026-11-10T01:00:00Z\n", "integration record req-1"),
        ):
            for rows in ([green], [self.OLDER], [{**self.FLYING, "head_sha": C, "id": 9}, self.OLDER]):
                with self.subTest(name, rows=rows):
                    rc, out, _ = self._base(self._world(*rows), records)
                    self.assertEqual(rc, 1, out)
                    self.assertIn("RED      integration legs — ", out)
                    self.assertIn(said, out)
                    self.assertIn("1 workflow(s) failed", out)
        rc, out, _ = self._base(self._world(green), leg_row("macos", "fail") + BOTH.replace("T09", "T10"))
        self.assertEqual(rc, 0, f"a leg's later pass answers its own red: {out}")

    def test_a_judged_push_red_holds_whatever_the_legs_say(self) -> None:
        red = {"conclusion": "failure", "id": 5}
        for name, rows in (("at the tip", [{**red, "head_sha": C}]),
                           ("at an older commit", [{**red, "head_sha": B}, self.OLDER]),
                           ("at an older commit, the tip's run in flight", [{**self.FLYING, "head_sha": C, "id": 9}, {**red, "head_sha": B}]),
                           ("under the tip's newer run", [{**self.FLYING, "head_sha": C, "id": 9}, {**red, "head_sha": C}])):
            with self.subTest(name):
                rc, out, _ = self._base(self._world(*rows), BOTH)
                self.assertNotEqual(rc, 0, out)
                self.assertIn("  RED      ci — failure at ", out)
                rc, out, _ = self._base(self._world(*rows), BOTH, "--wait=0")
                self.assertEqual(rc, 1, out)

    def test_the_tips_own_red_holds_under_another_commits_newer_green(self) -> None:
        """The automated reviewer's finding on ludics#2025: a branch reset to a commit its push run had
        failed. The interim's source is the same set of legs, so a re-run in flight changes nothing."""
        red = {"conclusion": "failure", "head_sha": C, "id": 5, "run_attempt": 1}
        for name, rows in (("no run in flight", [self.OLDER, red]),
                           ("the tip's re-run in flight", [{**self.FLYING, "head_sha": C, "id": 9}, self.OLDER, red])):
            for flags in ((), ("--wait=0",), ("--wait=120", "--interim")):
                with self.subTest(name, flags=flags):
                    rc, out, _ = self._base(self._world(*rows), BOTH, *flags)
                    self.assertEqual(rc, 1, out)
                    self.assertIn(f"  RED      ci — failure at {C[:8]}", out)
                    self.assertNotIn("  green    ci", out, "the legs' line would say no push run judged the tip")
            answers = self._world(*rows)
            answers["repos/o/r/contents/.github/ship-pr-advisory-checks"] = ADVISORY
            answers["repos/o/r/actions/runs/5/attempts/1/jobs?per_page=100"] = json.dumps(
                {"jobs": [job(UBUNTU, "success"), job(MAC, "failure")]})
            with self.subTest(name, only="advisory jobs"):
                rc, out, _ = self._base(answers, BOTH, "--wait=0", "--snapshot", "--interim", "--advisory-red", "@DIR@/adv.json")
                self.assertEqual(rc, 0, out)
                self.assertIn("  green    ci — source (b): ", out)
                self.assertNotIn(self.UNJUDGED, out)
        with self.subTest("the tip's own green there"):
            rc, out, _ = self._base(self._world(self.OLDER, {**red, "conclusion": "success"}), BOTH)
            self.assertEqual(rc, 0, out)
            self.assertIn("  green    ci — source (b): ", out)
            self.assertNotIn(self.UNJUDGED, out)

    def _listed(self, runs_newest_first: Sequence[tuple[str, str]], *flags: str) -> tuple[int, str]:
        """``base`` over that push listing with both legs passing at the tip."""
        rows, more = push_listing(runs_newest_first)
        rc, out, _ = self._base(self._world(*rows, more=more), BOTH, "--wait=0", "--snapshot", "--interim", *flags)
        return rc, out

    def test_an_advisory_release_at_the_tip_excuses_no_other_run(self) -> None:
        """The checkpoint's two cases on ludics#2025: the tip's runs, however released, never stand for
        another commit's newer required failure."""
        for name, older in (("an advisory failure", ["advisory"]), ("a stop over an advisory failure", ["stopped", "advisory"]),
                            ("a stop over a required failure", ["stopped", "required"])):
            with self.subTest(name):
                rc, out = self._listed([(A, "required"), *((C, state) for state in older)], "--advisory-red", "@DIR@/adv.json")
                self.assertNotEqual(rc, 0, out)
                self.assertIn(f"  RED      ci — failure at {A[:8]}", out)

    def test_no_listing_of_two_runs_is_green_over_a_standing_red(self) -> None:
        """Every listing of one or two push runs over the tip and another commit. A red stands when the
        newest judged run, of the branch or of the tip, failed and no advisory release excuses it.
        Under ``--advisory-red`` a listing that opens with the tip's own run stopped only in advisory
        jobs is judged at the tip, so the tip's next judged run alone is asked (#2043)."""
        kinds = [(sha, state) for sha in (A, C) for state in RUN_STATES]
        greens = 0
        for flags in ((), ("--advisory-red", "@DIR@/adv.json")):
            for listing in [(run,) for run in kinds] + [(run, under) for run in kinds for under in kinds]:
                released = bool(flags) and listing[0] == (C, "stopped")
                judged = [run for run in listing if run[1] in ("green", "required", "advisory")]
                newest = [*([] if released else judged[:1]), *[run for run in judged if run[0] == C][:1]]
                standing = any(state == "required" or (state == "advisory" and not flags) for _, state in newest)
                rc, out = self._listed(listing, *flags)
                greens += rc == 0
                if standing:
                    self.assertNotEqual(rc, 0, f"{listing} {flags}\n{out}")
                else:
                    self.assertNotIn("  RED  ", out, f"{listing} {flags}")
        self.assertGreater(greens, 50)

    def test_an_older_red_in_advisory_jobs_alone_does_not_hold(self) -> None:
        answers = self._world({"conclusion": "failure", "head_sha": B, "id": 5, "run_attempt": 1})
        answers["repos/o/r/contents/.github/ship-pr-advisory-checks"] = ADVISORY
        for mac, linux, expected in (("failure", "success", 0), ("success", "failure", 4)):
            answers["repos/o/r/actions/runs/5/attempts/1/jobs?per_page=100"] = json.dumps(
                {"jobs": [job(UBUNTU, linux), job(MAC, mac)]})
            with self.subTest(expected=expected):
                rc, out, _ = self._base(answers, BOTH, "--wait=0", "--snapshot", "--advisory-red", "@DIR@/adv.json")
                self.assertEqual(rc, expected, out)
                self.assertEqual(
                    f"  advisory-red  ci — failure at {B[:8]} (2026-09-10T00:59:00Z), its newest judged push run,"
                    f" only in advisory job(s): {MAC} (failure)  https://x/1000\n" in out, expected == 0, out)

    def test_the_tips_run_is_read_again_before_the_legs_are_taken(self) -> None:
        """A run that finished while the source was read is the tip's verdict: one more round reads it."""
        flying = [{**self.FLYING, "head_sha": C, "id": 9}, self.OLDER]
        done = json.dumps({"status": "completed", "run_attempt": 1})
        for conclusion, expected in (("failure", 1), ("success", 0)):
            answers = self._world(*flying)
            answers["repos/o/r/actions/runs/9"] = done
            answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = [
                runs(*flying), runs({"conclusion": conclusion, "head_sha": C, "id": 9}, self.OLDER)]
            with self.subTest(conclusion):
                rc, out, _ = self._base(answers, BOTH)
                self.assertEqual(rc, expected, out)
                self.assertIn(f"  {'green   ' if expected == 0 else 'RED     '} ci — {conclusion} at {C[:8]}", out)
        # A list that never catches up is no green either, and nor is a run that cannot be read.
        for answer in (done, (1, "gh: HTTP 502")):
            answers = self._world(*flying)
            answers["repos/o/r/actions/runs/9"] = answer
            rc, out, _ = self._base(answers, BOTH)
            self.assertEqual(rc, 4, out)
            self.assertIn("  no verdict  ci — not yet: ", out)

    def test_a_tip_that_moved_is_not_green(self) -> None:
        answers = self._world(self.OLDER)
        answers["repos/o/r/commits/main"] = [json.dumps({"sha": C}), json.dumps({"sha": D})]
        answers[f"repos/o/r/contents/.github/workflows/ci.yml?ref={D}"] = DOCS_IGNORED
        rc, out, _ = self._base(answers, BOTH)
        self.assertEqual(rc, 4, out)

    def test_an_undeclared_push_workflow_needs_its_own_verdict(self) -> None:
        for conclusion, sha, expected in (("success", C, 0), ("success", A, 4), ("failure", C, 1)):
            answers = self._world(self.OLDER)
            answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
                {"id": 1, "name": "ci", "path": CI_YML}, {"id": 2, "name": "ci", "path": ".github/workflows/other.yml"}]})
            answers["repos/o/r/actions/workflows/2"] = json.dumps({"path": ".github/workflows/other.yml"})
            answers[f"repos/o/r/contents/.github/workflows/other.yml?ref={C}"] = "on: push\n"
            answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = runs(
                {"workflow_id": 2, "conclusion": conclusion, "head_sha": sha, "id": 7})
            with self.subTest(conclusion, sha=sha[:8]):
                rc, out, _ = self._base(answers, BOTH)
                self.assertEqual(rc, expected, out)
        # One with no run on the branch yet may still get its first.
        answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = runs()
        rc, out, _ = self._base(answers, BOTH)
        self.assertEqual(rc, 4, out)
        self.assertIn("may run on push and has no run on main", out)
        answers[f"repos/o/r/contents/.github/workflows/other.yml?ref={C}"] = "on: workflow_dispatch\n"
        self.assertEqual(self._base(answers, BOTH)[0], 0)

    def test_what_the_commit_declares_must_be_read(self) -> None:
        path = f"repos/o/r/contents/.github/integration-legs?ref={C}"
        rows = {"conclusion": "success", "head_sha": C, "id": 9}
        cases: list[tuple[str, dict[str, Answer]]] = [("a failed read", {path: (1, "gh: HTTP 502")}),
                           ("a 404 the listing does not confirm", {path: (1, "gh: Not Found (HTTP 404)"),
                                                                   f"repos/o/r/contents/.github?ref={C}": '[{"name": "integration-legs"}]'}),
                           ("a malformed file", {path: "workflow ci.yml\n"})]
        for name, more in cases:
            with self.subTest(name):
                rc, out, _ = self._base(self._world(rows, more=more), BOTH)
                self.assertEqual(rc, 3, out)
                self.assertIn("UNKNOWN", out)
        rc, out, gh = self._base(self._world(rows), leg_row("linux", sha=A))
        self.assertEqual(rc, 0, out)
        self.assertNotIn(path, gh.asked, "it is read only where a record stands")

    def test_a_commit_that_declares_none_reads_as_before(self) -> None:
        flying = [{**self.FLYING, "head_sha": C, "id": 9}, self.OLDER]
        one = f"{C}\tpass\treq-1\t2026-11-10T09:00:00Z\n"
        rc, out, _ = self._base(self._world(*flying, legs=""), one)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"green, interim (tip {C[:8]}; ci still running at the tip, judged meanwhile by integration record req-1", out)
        rc, out, _ = self._base(self._world(self.OLDER, legs=""), one)
        self.assertEqual(rc, 4, f"a record still stands in for no absent push run there: {out}")
        rc, out, _ = self._base(self._world(*flying, legs=""), BOTH)
        self.assertEqual(rc, 4, f"legs nobody declared judge nothing: {out}")

    def test_a_row_of_neither_shape_is_refused_whole(self) -> None:
        good = {"conclusion": "success", "head_sha": C, "id": 9}
        for row in (f"{C}\ttimeout\treq-1\t2026-11-10T09:00:00Z", f"{C}\tpass\treq-1\t2026-11-10T09:00:00Z\tlinux",
                    leg_row("linux").rstrip() + "\tmore", leg_row("Linux").rstrip(), leg_row("linux", "cancelled").rstrip()):
            with self.subTest(row):
                rc, out, _ = self._base(self._world(good), BOTH + row + "\n")
                self.assertEqual(rc, 2, out)
                self.assertIn("a row is not", out)

    def test_the_gates_own_rows_are_read(self) -> None:
        """The registry's records through ``gate.integration_rows``, as the gate stages them."""
        def record(leg: str, verdict: str) -> dict[str, object]:
            return {"request_id": f"w-{leg}-1", "state": "concluded", "verdict": verdict, "observed_sha": C,
                    "updated_at": "2026-11-10T09:00:00+00:00", "tip_run": True, "integration_leg": leg,
                    "request": {"transport": "coordinator", "kind": "correctness", "repository": "O/r",
                                "integration": True, "execution_host": f"{leg}-box"}}
        for verdict, expected in (("pass", 0), ("fail", 1), ("timeout", 1), ("cancelled", 4)):
            rows = fleet_gate.integration_rows([record("macos", verdict), record("linux", "pass")], "o/r")
            with self.subTest(verdict):
                rc, out, _ = self._base(self._world(self.OLDER), rows + "\n")
                self.assertEqual(rc, expected, out)


RED_AT = "2026-09-10T01:00:00Z"
RED_PAGE = f"repos/o/r/actions/workflows/1/runs?branch=main&event=push&head_sha={R}&per_page=100"
GREEN_PAGE = ("repos/o/r/actions/workflows/1/runs?branch=main&event=push&status=success"
              f"&created=%3C{RED_AT}&per_page=100")


def commit(*parents: str) -> str:
    return json.dumps({"parents": [{"sha": p} for p in parents]})


def chain_world(**more: Answer) -> dict[str, Answer]:
    answers: dict[str, Answer] = {
        "repos/o/r/actions/workflows?per_page=100": json.dumps({"workflows": [{"id": 1, "name": "ci"}]}),
        RED_PAGE: runs({"id": 2000, "conclusion": "failure", "head_sha": R, "created_at": RED_AT}),
        # The server's created filter is checked, not trusted: D is answered anyway.
        GREEN_PAGE: runs({"id": 2001, "conclusion": "success", "head_sha": D, "created_at": "2026-09-10T01:30:00Z"},
                         {"id": 1999, "conclusion": "success", "head_sha": X, "created_at": "2026-09-10T00:50:00Z"},
                         {"id": 1998, "conclusion": "success", "head_sha": P2, "created_at": "2026-09-10T00:40:00Z"},
                         {"id": 1997, "conclusion": "success", "head_sha": P3, "created_at": "2026-09-10T00:30:00Z"}),
        f"repos/o/r/git/commits/{R}": commit(P1, X),
        f"repos/o/r/git/commits/{P1}": commit(P2),
        f"repos/o/r/git/commits/{P2}": commit(P3),
        f"repos/o/r/git/commits/{P3}": commit(),
    }
    answers.update(more)
    return answers


class LastGreen(unittest.TestCase):
    def test_the_nearest_first_parent_green_not_the_newest_green(self) -> None:
        rc, out, err, gh = base_run(chain_world(), ["main", "--last-green", R])
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(out, f"o/r main: last green for ci: {P2} (run 1998, created 2026-09-10T00:40:00Z),"
                              f" 2 first-parent commit(s) below the red tip {R[:8]} (red run 2000, created"
                              f" {RED_AT})\n")
        self.assertNotIn(D, out, "a descendant of the red tip is never its last green")
        self.assertNotIn(X, out, "an ancestor off the first-parent chain is not on bisect's line")
        self.assertNotIn(f"repos/o/r/git/commits/{P2}", gh.asked, "the walk stops at the first hit")

    def test_the_default_branch_is_read_when_none_is_named(self) -> None:
        answers = chain_world(**{"repos/o/r": json.dumps({"default_branch": "main"})})
        rc, out, _, _ = base_run(answers, ["--last-green", R])
        self.assertEqual(rc, 0)
        self.assertIn(f"last green for ci: {P2}", out)

    def test_no_red_run_at_the_sha_is_nothing_to_attribute(self) -> None:
        answers = chain_world(**{RED_PAGE: runs({"id": 2000, "conclusion": "success", "head_sha": R,
                                                 "created_at": RED_AT, "run_attempt": 2})})
        rc, out, _, _ = base_run(answers, ["main", "--last-green", R])
        self.assertEqual(rc, 4)
        self.assertIn("nothing to attribute", out)

    def test_a_chain_with_no_green_on_it_is_four_never_the_newest_green(self) -> None:
        answers = chain_world(**{GREEN_PAGE: runs(
            {"id": 2001, "conclusion": "success", "head_sha": D, "created_at": "2026-09-10T00:59:00Z"},
            {"id": 1999, "conclusion": "success", "head_sha": X, "created_at": "2026-09-10T00:50:00Z"})})
        rc, out, _, _ = base_run(answers, ["main", "--last-green", R])
        self.assertEqual(rc, 4)
        self.assertIn("among 2 successful push run(s) created before it: the chain reached its root", out)

    def test_the_walk_is_bounded(self) -> None:
        answers = chain_world()
        answers[f"repos/o/r/git/commits/{P1}"] = commit(P1)  # a self-loop stands for a long chain
        rc, out, _, gh = base_run(answers, ["main", "--last-green", R])
        self.assertEqual(rc, 4)
        self.assertIn(f"none within {base.LAST_GREEN_DEPTH} first-parent commits", out)
        self.assertEqual(len(gh.asked), 3 + base.LAST_GREEN_DEPTH, "workflows, red page, green page, then the walk")

    def test_a_failed_read_is_unknown_not_absent(self) -> None:
        for broken in (f"repos/o/r/git/commits/{P1}", GREEN_PAGE, RED_PAGE,
                       "repos/o/r/actions/workflows?per_page=100"):
            with self.subTest(broken=broken):
                answers = chain_world(**{broken: (1, "HTTP 502\n")})
                rc, out, err, _ = base_run(answers, ["main", "--last-green", R])
                self.assertEqual(rc, 3, out + err)
                self.assertIn("UNKNOWN", err)
                self.assertEqual(out, "")

    def test_a_disabled_workflows_red_is_still_attributed(self) -> None:
        answers = chain_world(**{"repos/o/r/actions/workflows?per_page=100": json.dumps(
            {"workflows": [{"id": 1, "name": "ci", "state": "disabled_manually"}]})})
        rc, out, _, _ = base_run(answers, ["main", "--last-green", R])
        self.assertEqual(rc, 0, out)
        self.assertIn(f"last green for ci: {P2}", out)

    def test_two_red_workflows_print_only_once_both_are_read(self) -> None:
        answers = chain_world(**{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
            RED_PAGE.replace("workflows/1/", "workflows/2/"): runs(
                {"workflow_id": 2, "id": 2002, "conclusion": "failure", "head_sha": R, "created_at": RED_AT}),
            GREEN_PAGE.replace("workflows/1/", "workflows/2/"): runs(
                {"workflow_id": 2, "id": 1996, "conclusion": "success", "head_sha": P3,
                 "created_at": "2026-09-10T00:20:00Z"})})
        rc, out, _, _ = base_run(answers, ["main", "--last-green", R])
        self.assertEqual(rc, 0)
        self.assertIn(f"last green for ci: {P2}", out)
        self.assertIn(f"last green for lint: {P3} (run 1996,", out)
        answers[f"repos/o/r/git/commits/{P2}"] = (1, "HTTP 502\n")
        rc, out, err, _ = base_run(answers, ["main", "--last-green", R])
        self.assertEqual((rc, out), (3, ""), "ci's SHA is not printed when lint's walk failed")
        self.assertIn("UNKNOWN", err)

    def test_greens_name_the_candidates(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(f"{D}\n\n{X}\n{P3}\n{R}\n")
        try:
            rc, out, err, gh = base_run(chain_world(), ["--last-green", R, "--greens", f.name])
            self.assertEqual((rc, err), (0, ""), out)
            self.assertEqual(out, f"o/r: last green {P3}, 3 first-parent commit(s) below the red tip"
                                  f" {R[:8]} (of the 4 SHA(s) given)\n")
            self.assertFalse(any("actions" in e for e in gh.asked), "no run is read for --greens")
            with open(f.name, "a", encoding="utf-8") as more:
                more.write("abc123\n")
            rc, _, err, _ = base_run(chain_world(), ["--last-green", R, "--greens", f.name])
            self.assertEqual(rc, 2)
            self.assertIn("not a full lowercase SHA: abc123", err)
        finally:
            os.unlink(f.name)

    def test_greens_walk_the_named_repo_not_repo_from_the_environment(self) -> None:
        # #1526, the attribution step's `base o/r --last-green <red> --greens <file>` under an
        # exported REPO=x/y, a fork holding the same commits: the walk is o/r's, x/y is never read.
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(f"{P3}\n")
        try:
            answers = dict(chain_world(), **fork_of(chain_world(), "o/r"))
            rc, out, err, gh = base_run(answers, ["o/r", "--last-green", R, "--greens", f.name], repo="x/y")
            self.assertEqual((rc, err), (0, ""), out)
            self.assertTrue(out.startswith(f"o/r: last green {P3}"), out)
            self.assertFalse([e for e in gh.asked if e.startswith("repos/x/y")], gh.asked)
        finally:
            os.unlink(f.name)

    def test_no_candidate_is_four_with_nothing_read(self) -> None:
        for given in ("", "\n", f"{R}\n"):
            with self.subTest(given=given):
                with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
                    f.write(given)
                try:
                    rc, out, err, gh = base_run(chain_world(), ["--last-green", R, "--greens", f.name])
                    self.assertEqual((rc, err, gh.asked), (4, "", []), out)
                    self.assertEqual(out, f"o/r: no last green below {R[:8]}: no SHA was given but the red tip's own\n")
                finally:
                    os.unlink(f.name)

    def test_usage_refusals(self) -> None:
        for args in (["--last-green", R[:12]], ["--last-green", R, "--wait"],
                     ["--last-green", R, "--interim"], ["--last-green", R, "--advisory-red", "f"],
                     ["--last-green", R, "--integration-records", "f"], ["--greens", "f"],
                     ["--last-green"], ["--last-green", R, "--greens="]):
            with self.subTest(args=args):
                rc, _, err, gh = base_run(chain_world(), ["main", *args])
                self.assertEqual(rc, 2, err)
                self.assertEqual(gh.asked, [])


class EndToEnd(unittest.TestCase):
    """tests/fake.py's gh, routed by the endpoint after ``api`` (one whole argument) and printing
    each answer through the call's ``--jq``, as gh does; an endpoint with no answer is a 404."""

    def setUp(self) -> None:
        self.gh = fake.FakeTool("gh")
        self.dir = self.gh.dir
        self.answer({})

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def answer(self, answers: dict[str, Answer]) -> None:
        self.gh.route(*((fake.When(prefix=("api",), has=(endpoint,)), fake.Answer(stdout=body + "\n", jq=True))
                        for endpoint, body in answers.items() if isinstance(body, str)),
                      otherwise=fake.Answer(rc=1, stderr="gh: no fixture (HTTP 404)\n"))

    def run_cmd(self, entry: list[str], *args: str, stdin: str | None = None, repo: str = "o/r",
                pre: Sequence[str] = ()) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("LUDICS_BRIDGE", "SHIP_PR_", "LUDICS_PR_"))}
        env.update({"PATH": self.dir + os.pathsep + env.get("PATH", ""), "REPO": repo,
                    "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0",
                    "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state")})
        return subprocess.run([*entry, *pre, "base", *args], capture_output=True, text=True, env=env,
                              cwd=self.dir, check=False, input=stdin)

    def entries(self) -> list[list[str]]:
        return [[PY, "-m", "ludics.prreview"], [PR_REVIEW]]

    def test_a_green_tip_through_both_entries(self) -> None:
        self.answer(world(C, runs({"conclusion": "success", "head_sha": C})))
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "main")
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(done.stdout.splitlines()[0], f"o/r main: green (tip {C[:8]})")

    def test_a_repo_word_against_the_flag_and_the_environment_through_both_entries(self) -> None:
        # #1526: each entry tells its own --repo from an exported REPO=, the shell's through the
        # forward. Against --repo x/y the word o/r is refused; against REPO=x/y it is the repo.
        answers = dict(fork_of(world(C, runs({"conclusion": "success", "head_sha": C})), "o/r"),
                       **world(B, runs({"conclusion": "success", "head_sha": B})))
        for entry in self.entries():
            for pre in (["--repo", "x/y"], ["--repo=x/y"]):
                with self.subTest(entry=entry[0], pre=pre):
                    self.answer(answers)
                    done = self.run_cmd(entry, "o/r", "main", repo="", pre=pre)
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn("base: o/r names the repository and --repo names x/y", done.stderr)
                    self.assertEqual(self.gh.calls(), [])
                    # The gate's form: after --repo, a lone slashed word is the branch.
                    done = self.run_cmd(entry, "o/r", repo="", pre=pre)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertTrue(done.stdout.startswith(f"x/y o/r: green (tip {C[:8]})"), done.stdout)
            with self.subTest(entry=entry[0], pre="REPO=x/y"):
                done = self.run_cmd(entry, "o/r", "main", repo="x/y")
                self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
                self.assertTrue(done.stdout.startswith(f"o/r main: green (tip {B[:8]})"), done.stdout)

    def test_last_green_through_both_entries(self) -> None:
        self.answer(chain_world())
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "main", "--last-green", R)
                self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
                self.assertIn(f"last green for ci: {P2} (run 1998,", done.stdout)
                done = self.run_cmd(entry, "--last-green", R, "--greens", "-", stdin=f"{D}\n{P3}\n")
                self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
                self.assertIn(f"last green {P3}, 3 first-parent commit(s)", done.stdout)

    def test_source_a_runs_the_checks_gate_through_the_gh_on_path(self) -> None:
        answers = pushless_world()
        answers.update({
            "repos/o/r/pulls/7": json.dumps({"head": {"sha": H, "ref": "claude/topic"},
                                             "base": {"sha": B}, "updated_at": "2026-09-26T07:40:00Z"}),
            f"repos/o/r/commits/{H}/check-runs?filter=latest&per_page=100": json.dumps(
                {"check_runs": [{"name": "build", "conclusion": "success",
                                 "html_url": "https://x/check/1", "check_suite": {"id": 5}}]}),
            f"repos/o/r/actions/runs?head_sha={H}&per_page=100": json.dumps({"workflow_runs": [
                {"created_at": "2026-09-26T07:41:00Z", "id": 8001, "workflow_id": 1,
                 "event": "pull_request", "name": "ci", "status": "completed",
                 "conclusion": "success", "check_suite_id": 5}]}),
        })
        self.answer(answers)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "main")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"o/r main: green (tip {C[:8]}; ci judged by PR #7's head run"
                              " (roll-forward rule))", done.stdout)
                self.assertTrue(any(f"repos/o/r/commits/{H}/check-runs" in " ".join(c) for c in self.gh.calls()),
                                "the gate read the head's checks through the gh on PATH")
                self.assertIn(f"(roll-forward rule): o/r#7 @{H[:8]}: green", done.stdout)


class LongRangePathFilterCache(unittest.TestCase):
    """ludics#1948: snapshot path-filter proof over long commit ranges, on-disk commit-files
    cache, corrupt/non-regular entry handling, and named cap refusal."""

    LEAN_YAML = (
        "name: Lean proofs\n"
        "on:\n"
        "  push:\n"
        "    branches: [main]\n"
        "    paths:\n"
        '      - "lean/**"\n'
        '      - ".github/workflows/lean.yml"\n'
        "jobs:\n"
        "  proofs:\n"
        "    runs-on: ubuntu-latest\n"
    )

    @staticmethod
    def _chain(n: int, *, base_sha: str = A) -> list[str]:
        return [f"{i + 1:08x}{0:032x}" for i in range(n)]

    def _range_world(
        self,
        commits: Sequence[str],
        *,
        base_sha: str = A,
        total_commits: int | None = None,
        file_overrides: dict[str, list[dict[str, str]]] | None = None,
    ) -> dict[str, Answer]:
        tip = commits[-1]
        entries: list[dict[str, object]] = []
        prev = base_sha
        for sha in commits:
            entries.append({"sha": sha, "parents": [{"sha": prev}]})
            prev = sha
        answers: dict[str, Answer] = {
            "repos/o/r/commits/main": json.dumps({"sha": tip}),
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "Lean proofs", "state": "active"}]}
            ),
            "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10": runs(
                {"workflow_id": 1, "name": "Lean proofs", "conclusion": "success", "head_sha": base_sha}
            ),
            "repos/o/r/actions/workflows/1": json.dumps({"path": ".github/workflows/lean.yml"}),
            f"repos/o/r/contents/.github/workflows/lean.yml?ref={tip}": self.LEAN_YAML,
            f"repos/o/r/compare/{base_sha}...{tip}?per_page=250": json.dumps(
                {
                    "total_commits": len(commits) if total_commits is None else total_commits,
                    "behind_by": 0,
                    "commits": entries[:250],
                }
            ),
        }
        overrides = file_overrides or {}
        for idx, sha in enumerate(commits):
            files = overrides.get(sha, [{"filename": f"src/mod_{idx}.ml"}])
            answers.update(self._commit_answers(sha, commits[idx - 1] if idx else base_sha, files))
        return answers

    @staticmethod
    def _commit_answers(sha: str, parent: str, files: Sequence[dict[str, str]], *, served: int | None = None,
                        size: int = 100) -> dict[str, Answer]:
        """A commit's file list as GitHub serves it, in pages of ``size``: all of them under
        --paginate, or only the first ``served``, and the page after them by its number."""
        pages = [json.dumps({"parents": [{"sha": parent}], "files": files[i:i + size]})
                 for i in range(0, max(len(files), 1), size)]
        served = served or len(pages)
        none = json.dumps({"parents": [{"sha": parent}], "files": []})
        return {f"repos/o/r/commits/{sha}?per_page=100": "\n".join(pages[:served]),
                f"repos/o/r/commits/{sha}?per_page=100&page={served + 1}": (*pages, none)[served]}

    def _merges_world(self, total: int, merges: int, *, judged: str = A,
                      page: int = 250, file_overrides: dict[int, str] | None = None,
                      ) -> tuple[list[str], dict[str, Answer]]:
        """A range as a merge-commit repository grows it: ``merges`` merge commits on the first-parent
        chain, the rest of its ``total`` commits on the merged branches. Only the merge commits have a
        file-list answer, so a proof that asks for another fails. The compare serves its ``page``
        oldest. ``file_overrides`` gives merge ``i``'s one changed path."""
        chain = self._chain(merges)
        entries: list[dict[str, object]] = []
        prev, side = A, total - merges
        for i, sha in enumerate(chain):
            branch = [f"{i:08x}{j:04x}{'d' * 28}" for j in range(side // merges + (i < side % merges))]
            for below, commit in zip([prev, *branch], branch):
                entries.append({"sha": commit, "parents": [{"sha": below}]})
            entries.append({"sha": sha, "parents": [{"sha": p} for p in (prev, *branch[-1:])]})
            prev = sha
        self.assertEqual(len(entries), total)
        overrides = {chain[i]: [{"filename": path}] for i, path in (file_overrides or {}).items()}
        answers = self._range_world(chain, file_overrides=overrides)
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = runs(
            {"workflow_id": 1, "name": "Lean proofs", "conclusion": "success", "head_sha": judged})
        answers[f"repos/o/r/compare/{judged}...{chain[-1]}?per_page=250"] = json.dumps(
            {"total_commits": total, "behind_by": 0, "commits": entries[:page]})
        return chain, answers

    @staticmethod
    def _commit_reads(asked: Sequence[str]) -> list[str]:
        return [e for e in asked if e.startswith("repos/o/r/commits/") and e.endswith("?per_page=100")]

    @staticmethod
    def _cache_file(state: str, sha: str) -> str:
        return os.path.join(state, "commit-files", sha[:2], f"{sha}.json")

    def test_snapshot_admits_77_commit_range_outside_filter(self) -> None:
        commits = self._chain(77)
        answers = self._range_world(commits)
        with tempfile.TemporaryDirectory() as state:
            clock = FakeClock()
            rc, out, err, gh = base_run(answers, ["main", "--snapshot"], clock=clock, state=state)
            self.assertEqual(rc, 0, out + err)
            self.assertIn("outside the paths filter of Lean\\ proofs", out)
            self.assertEqual(clock.slept, [])
            self.assertEqual(len(self._commit_reads(gh.asked)), 77)

    def test_snapshot_refuses_77_commit_range_with_one_commit_inside_filter(self) -> None:
        commits = self._chain(77)
        answers = self._range_world(commits, file_overrides={commits[38]: [{"filename": "lean/Proof.lean"}]})
        with tempfile.TemporaryDirectory() as state:
            clock = FakeClock()
            rc, out, err, _ = base_run(answers, ["main", "--snapshot"], clock=clock, state=state)
            self.assertEqual(rc, 4, out + err)
            self.assertIn("NO VERDICT for the tip", out)
            self.assertNotIn("outside the paths filter", out)
            self.assertEqual(clock.slept, [])

    def test_second_read_uses_disk_cache_and_growing_range_fetches_only_new_commits(self) -> None:
        commits = self._chain(77)
        answers = self._range_world(commits)
        with tempfile.TemporaryDirectory() as state:
            rc1, out1, err1, gh1 = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc1, 0, out1 + err1)
            self.assertEqual(len(self._commit_reads(gh1.asked)), 77)
            # Second read in a fresh Base/Reads instance makes zero per-commit API calls.
            rc2, out2, err2, gh2 = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc2, 0, out2 + err2)
            self.assertEqual(self._commit_reads(gh2.asked), [])
            # A growing range fetches only the one new commit.
            grown = self._chain(78)
            grown_answers = self._range_world(grown)
            rc3, out3, err3, gh3 = base_run(grown_answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc3, 0, out3 + err3)
            self.assertEqual(
                self._commit_reads(gh3.asked),
                [f"repos/o/r/commits/{grown[-1]}?per_page=100"],
            )

    def test_corrupt_and_nonregular_cache_entries_are_reread_not_trusted(self) -> None:
        commits = self._chain(7)
        answers = self._range_world(commits)
        with tempfile.TemporaryDirectory() as state:
            rc0, out0, err0, _ = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc0, 0, out0 + err0)
            # Each defect is put into the entry the cache wrote, so that nothing else can refuse it.
            whole: list[str] = []
            for sha in commits:
                with open(self._cache_file(state, sha), encoding="utf-8") as f:
                    whole.append(f.read())
            # 1) Truncated JSON regular file.
            with open(self._cache_file(state, commits[1]), "w", encoding="utf-8") as f:
                f.write('{"v":1,"sha":')
            # 2) Duplicate-key JSON claiming an innocent second files list while API says lean/Proof.lean.
            with open(self._cache_file(state, commits[2]), "w", encoding="utf-8") as f:
                f.write(
                    whole[2].replace('"files":', '"files":["lean/Proof.lean"],"files":', 1)
                )
            # 3) Deeply nested JSON triggering RecursionError must be treated as a cache miss.
            with open(self._cache_file(state, commits[4]), "w", encoding="utf-8") as f:
                f.write("[" * 5000 + "]" * 5000)
            # 4) Wrong SHA in valid JSON must not be trusted.
            with open(self._cache_file(state, commits[5]), "w", encoding="utf-8") as f:
                f.write(whole[5].replace(f'"sha":"{commits[5]}"', f'"sha":"{commits[0]}"', 1))
            # 5) Escaped lone surrogate in files triggers UnicodeEncodeError in digest: treat as miss.
            with open(self._cache_file(state, commits[6]), "w", encoding="utf-8") as f:
                f.write(
                    f'{{"v":3,"sha":"{commits[6]}","parent":"{commits[5]}","files":["src/\\ud800.ml"],'
                    f'"sha256":"{"0" * 64}"}}\n'
                )
            # 6) Symlink pointing at a valid JSON file: must neither be trusted nor replaced.
            decoy = os.path.join(state, "decoy.json")
            with open(decoy, "w", encoding="utf-8") as f:
                f.write(whole[3])
            link_path = self._cache_file(state, commits[3])
            os.unlink(link_path)
            os.symlink(decoy, link_path)

            bad_answers = self._range_world(commits, file_overrides={commits[2]: [{"filename": "lean/Proof.lean"}]})
            rc1, out1, err1, gh1 = base_run(bad_answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc1, 4, out1 + err1)
            self.assertEqual(
                set(self._commit_reads(gh1.asked)),
                {
                    f"repos/o/r/commits/{commits[1]}?per_page=100",
                    f"repos/o/r/commits/{commits[2]}?per_page=100",
                    f"repos/o/r/commits/{commits[3]}?per_page=100",
                    f"repos/o/r/commits/{commits[4]}?per_page=100",
                    f"repos/o/r/commits/{commits[5]}?per_page=100",
                    f"repos/o/r/commits/{commits[6]}?per_page=100",
                },
            )
            self.assertTrue(os.path.islink(link_path), "a symlink destination must not be replaced")
            # Now commits[1], [2], [4], [5], [6] were atomically healed; only the symlink re-reads.
            rc2, out2, err2, gh2 = base_run(bad_answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc2, 4, out2 + err2)
            self.assertEqual(
                self._commit_reads(gh2.asked),
                [f"repos/o/r/commits/{commits[3]}?per_page=100"],
            )

    def test_valid_json_filename_corruption_is_caught_by_checksum(self) -> None:
        commits = self._chain(3)
        answers = self._range_world(commits, file_overrides={commits[1]: [{"filename": "lean/Proof.lean"}]})
        with tempfile.TemporaryDirectory() as state:
            # First read populates the cache with the real matching path and refuses.
            rc0, out0, err0, _ = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc0, 4, out0 + err0)
            # Flip one character in the cached filename while preserving valid JSON syntax.
            path = self._cache_file(state, commits[1])
            with open(path, encoding="utf-8") as f:
                original = f.read()
            self.assertIn("lean/Proof.lean", original)
            with open(path, "w", encoding="utf-8") as f:
                f.write(original.replace("lean/Proof.lean", "mean/Proof.lean", 1))
            # Must reject the corrupted entry, re-read commits[1] from the API, and still refuse.
            rc1, out1, err1, gh1 = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc1, 4, out1 + err1)
            self.assertEqual(
                self._commit_reads(gh1.asked),
                [f"repos/o/r/commits/{commits[1]}?per_page=100"],
            )
            # And the entry on disk was healed back to lean/Proof.lean.
            with open(path, encoding="utf-8") as f:
                self.assertIn("lean/Proof.lean", f.read())

    def test_an_entry_without_a_parent_and_a_changed_parent_are_reread(self) -> None:
        commits = self._chain(3)
        answers = self._range_world(commits)
        with tempfile.TemporaryDirectory() as state:
            base_run(answers, ["main", "--snapshot"], state=state)
            files = ["src/mod_0.ml"]
            digest = hashlib.sha256(json.dumps([1, commits[0], files], separators=(",", ":")).encode()).hexdigest()
            with open(self._cache_file(state, commits[0]), "w", encoding="utf-8") as f:
                json.dump({"v": 1, "sha": commits[0], "files": files, "sha256": digest}, f)
            with open(self._cache_file(state, commits[1]), encoding="utf-8") as f:
                entry = f.read()
            self.assertIn(f'"parent":"{commits[0]}"', entry)
            with open(self._cache_file(state, commits[1]), "w", encoding="utf-8") as f:
                f.write(entry.replace(f'"parent":"{commits[0]}"', f'"parent":"{A}"'))
            rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(self._commit_reads(gh.asked),
                             [f"repos/o/r/commits/{sha}?per_page=100" for sha in (commits[1], commits[0])])

    # --- ranges past one compare page (ludics#1950) ---

    def test_a_merge_commit_range_costs_its_first_parents(self) -> None:
        # ocannl-staging's Lean proofs on 2026-12-24, one night short of 250; then past one page.
        # GitHub documents a page of 100 and serves 250: neither may matter.
        for total, merges, page in ((229, 66, 250), (229, 66, 100), (251, 70, 250), (920, 200, 250)):
            with self.subTest(total=total, page=page), tempfile.TemporaryDirectory() as state:
                chain, answers = self._merges_world(total, merges, page=page)
                for expected in ([f"repos/o/r/commits/{sha}?per_page=100" for sha in reversed(chain)], []):
                    rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state)
                    self.assertEqual(rc, 0, out + err)
                    self.assertIn("outside the paths filter of Lean\\ proofs", out)
                    self.assertEqual(self._commit_reads(gh.asked), expected)

    def test_a_long_range_still_refuses_on_what_its_merges_changed(self) -> None:
        # Merge 1 is in the compare's page, merge 198 is past it.
        for at in (1, 198):
            for path, named in (("lean/Proof.lean", False), (self.LEAN, True)):
                with self.subTest(at=at, path=path):
                    chain, answers = self._merges_world(920, 200, file_overrides={at: path})
                    rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                    self.assertEqual(rc, 4, out + err)
                    self.assertEqual(f"{self.LEAN} changed at {chain[at][:8]}" in out, named, out)

    def test_a_long_range_reached_through_a_second_parent_refuses(self) -> None:
        # The judged commit is one a merge brought in: no first-parent diff says what the branch
        # gained over it, and the walk ends at a commit GitHub gives no parent.
        _, answers = self._merges_world(920, 200, judged=f"{0:08x}{0:04x}{'d' * 28}")
        answers[f"repos/o/r/commits/{A}?per_page=100"] = json.dumps({"files": [{"filename": "src/x.ml"}]})
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertNotIn("outside the paths filter", out)

    def test_the_read_cap_names_itself_and_the_next_command_resumes(self) -> None:
        for merges, knobs, cap in ((251, {}, 250), (11, {"LUDICS_PR_IGNORE_MAX_COMMITS": "4"}, 4)):
            with self.subTest(cap=cap), tempfile.TemporaryDirectory() as state:
                commits = self._chain(merges)
                answers = self._range_world(commits)
                left = merges
                while left > cap:
                    rc, out, err, gh = base_run(answers, ["main", "--snapshot"], knobs=knobs, state=state)
                    self.assertEqual(rc, 4, out + err)
                    self.assertEqual(len(self._commit_reads(gh.asked)), cap)
                    left -= cap
                    self.assertIn(
                        f"path-filter proof for Lean\\ proofs not attempted: the cap of {cap} commit reads"
                        f" (LUDICS_PR_IGNORE_MAX_COMMITS) stopped it at {commits[left - 1][:8]}, in a range of"
                        f" {merges} commits; reading again resumes from the commits cached so far; the proven"
                        " workflow's next push run, or a full manual run of it, clears this (a merge touching"
                        " that workflow's own paths starts a push run)", out)
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"], knobs=knobs, state=state)
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(len(self._commit_reads(gh.asked)), left)

    def test_a_range_past_1000_commits_refuses_before_reading_any(self) -> None:
        # GitHub runs a workflow for a push of more than 1000 commits whatever its filter says, and a
        # range that long may hold one whose run is not listed yet.
        refused = "a range of 1001 commits is past 1000, and GitHub ignores path filters for a push that long"
        for total, expected in ((1000, 0), (1001, 4)):
            with self.subTest(total=total):
                chain, answers = self._merges_world(total, 240)
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, expected, out + err)
                self.assertEqual(len(self._commit_reads(gh.asked)), 240 if expected == 0 else 0)
        self.assertIn(f"path-filter proof for Lean\\ proofs not attempted: {refused}; the proven workflow's next"
                      " push run, or a full manual run of it, clears this (a merge touching that workflow's own"
                      " paths starts a push run)", out)
        # A PR is told why, and is sent for no push run.
        reads = Reads(GhSession(config(), run=Endpoints(answers), sleep=lambda _s: None), "o/r",
                      RecognitionLimits(), lambda _name: False)
        self.assertIsNone(reads.range_files(A, chain[-1]))
        self.assertEqual((reads.range_refusal, reads.range_capped), (refused, False))

    def test_a_commit_whose_list_proves_nothing_stops_the_proof_by_name(self) -> None:
        # ludics#2111: GitHub may cut a list at 3,000 files, so 2,999 prove the range and 3,000 stop it.
        commits = self._chain(5)
        at = commits[2]
        cleared = ("; the proven workflow's next push run, or a full manual run of it, clears this (a merge touching"
                   " that workflow's own paths starts a push run)")
        none = f"GitHub lists no changed file for {at[:8]}, so nothing shows that a path filter excludes it"
        wide = f"{at[:8]} changed 3000 files or more, too many for this proof to take as whole"
        for count, refused in ((0, none), (299, ""), (300, ""), (394, ""), (2999, ""), (3000, wide)):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as state:
                # Renames: a list one short of the limit is twice as many paths, and is still cached.
                files = [{"filename": f"src/{i}.ml", "previous_filename": f"old/{i}.ml"} for i in range(count)]
                answers = self._range_world(commits, file_overrides={at: files})
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state)
                self.assertEqual(rc, 4 if refused else 0, out + err)
                # A full last page is no end: the one after it is asked for, unless the count refuses.
                self.assertEqual(gh.asked.count(f"repos/o/r/commits/{at}?per_page=100&page={count // 100 + 1}"),
                                 count == 300)
                if refused:
                    self.assertIn(f"path-filter proof for Lean\\ proofs not attempted: {refused}{cleared}", out)
                    # A PR is told why, and is sent for no push run.
                    reads = Reads(GhSession(config(), run=Endpoints(answers), sleep=lambda _s: None), "o/r",
                                  RecognitionLimits(), lambda _name: False)
                    self.assertIsNone(reads.range_files(A, commits[-1]))
                    self.assertEqual((reads.range_refusal, reads.range_capped), (refused, False))
                _, _, _, again = base_run(answers, ["main", "--snapshot"], state=state)
                self.assertEqual(self._commit_reads(again.asked),
                                 [f"repos/o/r/commits/{at}?per_page=100"] if refused else [])

    def test_a_list_read_without_its_further_pages_never_passes_as_whole(self) -> None:
        # What each answer leaves out is a file inside the filter, so taking it as whole is a false green.
        commits = self._chain(3)
        at = commits[1]
        files = [*({"filename": f"src/{i}.ml"} for i in range(449)), {"filename": "lean/Proof.lean"}]
        cut = f"commit {at[:8]} could not be read (its file list may lack some of its pages); reading again may answer"
        page = f"repos/o/r/commits/{at}?per_page=100"
        whole = self._commit_answers(at, commits[0], files)[page]
        assert isinstance(whole, str)
        docs = whole.split("\n")
        short = json.dumps({"parents": [{"sha": commits[0]}], "files": files[:50]})
        for name, answers in (
            ("the first page alone", self._commit_answers(at, commits[0], files, served=1)),
            ("the last page missing", self._commit_answers(at, commits[0], files, served=4)),
            ("one default page of 300", self._commit_answers(at, commits[0], files, served=1, size=300)),
            ("a short page before the last", {page: "\n".join([docs[0], short, short])}),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as state:
                world = {**self._range_world(commits), **answers}
                rc, out, err, _ = base_run(world, ["main", "--snapshot"], state=state)
                self.assertEqual(rc, 4, out + err)
                self.assertIn(f"path-filter proof for Lean\\ proofs not attempted: {cut}", out)
                self.assertFalse(os.path.exists(self._cache_file(state, at)), "nor is it kept for a later proof")
        # The page past a full one is a read like any other: one that fails proves nothing, and is named.
        for lost in ((1, "gh: Not Found (HTTP 404)"), "", json.dumps({"parents": [{"sha": commits[0]}]})):
            with self.subTest(lost=lost):
                world = {**self._range_world(commits, file_overrides={at: files[:200]}), f"{page}&page=3": lost}
                rc, out, err, _ = base_run(world, ["main", "--snapshot"])
                self.assertEqual(rc, 4, out + err)
                self.assertIn(f"commit {at[:8]} could not be read", out)

    def test_an_older_checkouts_entry_is_read_again_as_its_list_may_be_cut(self) -> None:
        # Version 2 was written from any list of under 300 files, a first page alone included.
        commits = self._chain(3)
        at = commits[1]
        files = [*({"filename": f"src/{i}.ml"} for i in range(449)), {"filename": "lean/Proof.lean"}]
        answers = self._range_world(commits, file_overrides={at: files})
        for kept in (100, 200):
            with self.subTest(kept=kept), tempfile.TemporaryDirectory() as state:
                dest = self._cache_file(state, at)
                os.makedirs(os.path.dirname(dest))
                cut = [f["filename"] for f in files[:kept]]
                digest = hashlib.sha256(json.dumps([2, at, commits[0], cut], separators=(",", ":")).encode()).hexdigest()
                with open(dest, "w", encoding="utf-8") as f:
                    json.dump({"v": 2, "sha": at, "parent": commits[0], "files": cut, "sha256": digest}, f)
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state)
                self.assertEqual(rc, 4, out + err)
                self.assertNotIn("outside the paths filter", out)
                self.assertIn(f"repos/o/r/commits/{at}?per_page=100", gh.asked)

    def test_a_wide_commits_pages_count_against_the_read_cap(self) -> None:
        commits = self._chain(4)
        files = [{"filename": f"src/{i}.ml"} for i in range(250)]
        answers = self._range_world(commits, file_overrides={commits[2]: files})
        with tempfile.TemporaryDirectory() as state:
            for reads, code in ((2, 4), (2, 0)):  # the tip and 3 pages, past the cap of 3; then the rest
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state,
                                            knobs={"LUDICS_PR_IGNORE_MAX_COMMITS": "3"})
                self.assertEqual((rc, len(self._commit_reads(gh.asked))), (code, reads), out + err)

    def test_a_list_too_long_for_the_cache_is_read_again(self) -> None:
        commits = self._chain(2)
        for width, kept in ((60, True), (400, False)):
            with self.subTest(width=width), tempfile.TemporaryDirectory() as state:
                files = [{"filename": f"src/{i:0{width}}.ml"} for i in range(2999)]
                answers = self._range_world(commits, file_overrides={commits[0]: files})
                for asked in (2, 0 if kept else 1):
                    rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state)
                    self.assertEqual((rc, len(self._commit_reads(gh.asked))), (0, asked), out + err)
                self.assertEqual(os.path.exists(self._cache_file(state, commits[0])), kept)

    def test_a_wait_that_settles_on_the_grace_names_the_cap(self) -> None:
        # One read a round, so the walk each round takes up again (below) is still short at the grace.
        rc, out, err, _ = base_run(self._range_world(self._chain(251)), ["main", "--wait=900"], clock=FakeClock(),
                                   knobs={"LUDICS_PR_IGNORE_MAX_COMMITS": "1"})
        self.assertEqual(rc, 0, out + err)
        self.assertIn("no run for the tip appeared", out)
        self.assertEqual(out.count("the cap of 1 commit reads (LUDICS_PR_IGNORE_MAX_COMMITS) stopped it at"), 1, out)

    def test_a_wait_asks_again_only_what_may_answer_differently(self) -> None:
        """ludics#2107: one failed read ended the proof for the rest of the wait, and no line named it. Each
        read fails once, then answers, with a state directory and without."""
        commits = self._chain(3)
        compare = f"repos/o/r/compare/{A}...{commits[-1]}?per_page=250"
        middle = f"repos/o/r/commits/{commits[1]}?per_page=100"
        lost = (1, "gh: Not Found (HTTP 404)")
        page = json.dumps({"parents": [{"sha": commits[0]}], "files": [{"filename": "src/x.ml"}]})
        for name, endpoint, bad in (("a commit", middle, lost), ("the compare", compare, lost),
                                    ("a commit answered as none", middle, ""),
                                    ("a commit's list with a gap", middle, f"{page}\n{page}"),
                                    ("a page with no file array", middle, page.replace("files", "file"))):
            for kept in (False, True):
                with self.subTest(name, state=kept), tempfile.TemporaryDirectory() as state:
                    answers = self._range_world(commits)
                    good = answers[endpoint]
                    assert isinstance(good, str)
                    answers[endpoint] = [bad, good]
                    clock = FakeClock()
                    rc, out, err, gh = base_run(answers, ["main", "--wait=900"], clock=clock, state=state if kept else "")
                    self.assertEqual(rc, 0, out + err)
                    self.assertIn("outside the paths filter of Lean\\ proofs", out)
                    self.assertEqual(clock.slept, [60], "the next round proves it")
                    self.assertEqual(gh.asked.count(endpoint), 2)
                    self.assertEqual(len(self._commit_reads(gh.asked)), 3 + (endpoint == middle), "no commit read is asked twice")
        # One that never answers is named, by a wait at its end and by a snapshot.
        for flags, code in (("--wait=900", 0), ("--snapshot", 4)):
            for endpoint, said in ((middle, f"commit {commits[1][:8]} could not be read"),
                                   (compare, f"the commits from {A[:8]} to {commits[-1][:8]} could not be read")):
                with self.subTest(flags, said=said):
                    answers = {**self._range_world(commits), endpoint: lost}
                    rc, out, err, _ = base_run(answers, ["main", flags], clock=FakeClock())
                    self.assertEqual(rc, code, out + err)
                    self.assertNotIn("outside the paths filter", out)
                    self.assertEqual(out.count(f"path-filter proof for Lean\\ proofs not attempted: {said} (gh: Not Found"
                                               " (HTTP 404)); reading again may answer"), 1, out)
        # The cap's stop is taken up again too, as its line says.
        rc, out, err, gh = base_run(self._range_world(commits), ["main", "--wait=900"], clock=FakeClock(),
                                    knobs={"LUDICS_PR_IGNORE_MAX_COMMITS": "2"})
        self.assertEqual((rc, len(self._commit_reads(gh.asked))), (0, 3), out + err)
        self.assertIn("outside the paths filter of", out)
        # What reading again cannot change is asked once: a commit inside the filter, or one with no file.
        for files in ([{"filename": "lean/Proof.lean"}], []):
            with self.subTest(files=files):
                clock = FakeClock()
                rc, out, err, gh = base_run(self._range_world(commits, file_overrides={commits[1]: files}),
                                            ["main", "--wait=900"], clock=clock)
                self.assertEqual(rc, 0, out + err)
                self.assertIn("no run for the tip appeared", out)
                self.assertGreater(len(clock.slept), 1)
                self.assertEqual((gh.asked.count(compare), gh.asked.count(middle)), (1, 1))

    # --- which workflow file moves the filter being proven (ludics#1951) ---

    LEAN = ".github/workflows/lean.yml"
    CI = ".github/workflows/ci.yml"
    # A filter that does not list the workflow's own file, so only the own-file rule can refuse.
    BARE_YAML = 'on:\n  push:\n    paths: ["lean/**"]\n'

    def _edited(self, files: dict[int, list[dict[str, str]]], text: str = LEAN_YAML,
                ) -> tuple[list[str], dict[str, Answer]]:
        """A 5-commit range whose commits at the given indexes change the given files. ``ci`` ran
        at the tip, so ``Lean proofs`` alone trails it."""
        commits = self._chain(5)
        answers = self._range_world(commits, file_overrides={commits[i]: f for i, f in files.items()})
        answers[f"repos/o/r/contents/{self.LEAN}?ref={commits[-1]}"] = text
        answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
            {"id": 1, "name": "Lean proofs", "state": "active", "path": self.LEAN},
            {"id": 2, "name": "ci", "state": "active", "path": self.CI}]})
        answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = runs(
            {"workflow_id": 2, "name": "ci", "conclusion": "success", "head_sha": commits[-1]})
        return commits, answers

    def test_another_workflows_edit_keeps_the_proof(self) -> None:
        ignoring = f'on:\n  push:\n    paths-ignore: ["src/**", "{self.CI}"]\n'
        action = ".github/actions/setup"
        calling = (self.BARE_YAML + f"jobs:\n  a:\n    uses: ./{self.CI}\n"
                   f"  b:\n    runs-on: x\n    steps:\n      - uses: ./{action}\n")
        for text, path, reason in (
            (self.LEAN_YAML, self.CI, "outside the paths filter of"),
            (ignoring, self.CI, "within the paths-ignore of"),
            # A called file is no part of the caller's trigger: only its paths can list it.
            (calling, self.CI, "outside the paths filter of"),
            (calling, f"{action}/action.yml", "outside the paths filter of"),
        ):
            with self.subTest(text=text, path=path):
                _, answers = self._edited({2: [{"filename": path}]}, text)
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, 0, out + err)
                self.assertIn(f"{reason} Lean\\ proofs", out)
        listed = calling.replace('["lean/**"]', f'["lean/**", "{self.CI}"]')
        _, answers = self._edited({2: [{"filename": self.CI}]}, listed)
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertNotIn("not attempted", out)

    def test_the_workflows_own_edit_refuses_by_name(self) -> None:
        moved = ".github/workflows/old.yml"
        escaped = ".github/workflows/a\\b.yml"
        for case, files, at, named in (
            ("edited", {2: [{"filename": self.LEAN}]}, 2, self.LEAN),
            ("edited, then reverted", {1: [{"filename": self.LEAN}], 3: [{"filename": self.LEAN}]}, 3, self.LEAN),
            ("renamed here", {2: [{"filename": self.LEAN, "previous_filename": moved}]}, 2, self.LEAN),
            ("renamed away", {2: [{"filename": moved, "previous_filename": self.LEAN}]}, 2, self.LEAN),
            ("a name @tsv escaped", {2: [{"filename": escaped}]}, 2, escaped.replace("\\", "\\\\")),
        ):
            with self.subTest(case=case):
                commits, answers = self._edited(files, self.BARE_YAML)
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, 4, out + err)
                self.assertIn("path-filter proof for Lean\\ proofs not attempted:"
                              f" {shell_quote(named)} changed at {commits[at][:8]};"
                              " the proven workflow's next push run, or a full manual run of it, clears this", out)

    def _unjudged(self, path: str, sha: str) -> str:
        return (f"path-filter proof for Lean\\ proofs not attempted: {path} changed at {sha[:8]}, and its"
                " push runs are not judged here; the proven workflow's next push run, or a full manual run of it, clears this")

    def test_a_changed_workflow_this_round_did_not_judge_refuses(self) -> None:
        # A disabled workflow, or a file gone at the tip, is excused without a verdict (a judged one:
        # test_another_workflows_edit_keeps_the_proof), and the file's text alone is no excuse (one with
        # the run list beside it: test_a_changed_workflow_that_never_runs_on_a_push_keeps_the_proof).
        path = ".github/workflows/other.yml"
        build = "name: build\non: [push]\n"
        for case, row, body, expected in (
            ("not listed", None, build, 4),
            ("deleted on the default branch, kept here", ("build", "deleted"), build, 4),
            ("advisory on the default branch, build here", ("claude", "active"), build, 4),
            ("in a state this does not know", ("build", "paused"), build, 4),
            ("advisory", ("claude", "active"), "name: claude\non: push\n", 4),
            ("no push", None, "name: build\non:\n  workflow_call:\n", 4),
            ("a bare CR hides its push from a line reader", None,
             "name: build\non:\n  workflow_dispatch:\r  push:\njobs:\n", 4),
            ("disabled", ("build", "disabled_manually"), build, 0),
            ("gone at the tip", ("build", "deleted"), None, 0),
        ):
            with self.subTest(case=case):
                commits, answers = self._edited({1: [{"filename": path}], 2: [{"filename": path}]})
                tip = commits[-1]
                if row is not None:
                    answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
                        {"id": 1, "name": "Lean proofs", "state": "active", "path": self.LEAN},
                        {"id": 3, "name": row[0], "state": row[1], "path": path}]})
                at_tip = [self.LEAN, self.CI]
                if body is not None:
                    at_tip.append(path)
                    answers[f"repos/o/r/contents/{path}?ref={tip}"] = body
                answers[f"repos/o/r/contents/.github/workflows?ref={tip}"] = json.dumps(
                    [{"type": "file", "path": p} for p in at_tip])
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, expected, out + err)
                self.assertEqual(self._unjudged(path, commits[2]) in out, expected == 4, out)

    # --- a workflow that never runs on a push (ludics#2343) ---

    WEEKLY = ".github/workflows/weekly.yml"
    WEEKLY_RUNS = "repos/o/r/actions/workflows/3/runs?branch=main&event=push&per_page=10"
    SCHEDULED = "name: weekly\non:\n  schedule:\n    - cron: '17 13 * * 6'\n  workflow_dispatch:\njobs:\n"
    HIDDEN = SCHEDULED.replace("  workflow_dispatch:\n", "  workflow_dispatch:\r  push:\n")

    def _weekly(self, body: Answer = SCHEDULED, *, name: str = "weekly", changed: bool = False,
                ) -> tuple[list[str], dict[str, Answer]]:
        """lukstafi/ocannl-staging's stop: ``ci`` ran at the tip, ``Lean proofs`` trails it by its path filter,
        and ``weekly``, whose file reads ``body``, has no push run. ``changed``: the range added that file."""
        commits, answers = self._edited({2: [{"filename": self.WEEKLY}]} if changed else {})
        answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
            {"id": 1, "name": "Lean proofs", "state": "active", "path": self.LEAN},
            {"id": 2, "name": "ci", "state": "active", "path": self.CI},
            {"id": 3, "name": name, "state": "active", "path": self.WEEKLY}]})
        answers["repos/o/r/actions/workflows/3"] = json.dumps({"path": self.WEEKLY})
        answers[self.WEEKLY_RUNS] = answers[self.MANUAL_PAGE] = runs()
        answers[f"repos/o/r/contents/{self.WEEKLY}?ref={commits[-1]}"] = body
        answers["repos/o/r/actions/workflows/2"] = json.dumps({"path": self.CI})
        answers[f"repos/o/r/contents/{self.CI}?ref={commits[-1]}"] = self.BARE_YAML
        answers[f"repos/o/r/contents/.github/workflows?ref={commits[-1]}"] = json.dumps(
            [{"type": "file", "path": p} for p in (self.LEAN, self.CI, self.WEEKLY)])
        return commits, answers

    PUSHLESS_LINE = "  pushless weekly — never runs on a push: no push trigger at the tip, and no push run on main\n"

    def test_a_workflow_that_never_runs_on_a_push_holds_no_snapshot(self) -> None:
        for changed in (False, True):
            with self.subTest(changed=changed):
                _, answers = self._weekly(changed=changed)
                clock = FakeClock()
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"], clock=clock)
                self.assertEqual((rc, clock.slept), (0, []), out + err)
                self.assertIn("outside the paths filter of Lean\\ proofs", out)
                self.assertIn(self.PUSHLESS_LINE, out)
        # A tip that every other workflow judged names it too.
        commits, answers = self._weekly()
        answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = runs(
            {"name": "Lean proofs", "conclusion": "success", "head_sha": commits[-1]})
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 0, out + err)
        self.assertIn(self.PUSHLESS_LINE, out)

    def _shown(self, out: str, waits: str) -> None:
        """The launch gate shows a line that names ``waits``, and an older driver still finds its own."""
        tip = self._chain(5)[-1][:8]
        self.assertEqual(fleet_gate.verdict_line(out, "o/r"), f"o/r main: NO VERDICT for the tip {tip} — waiting for {waits}")
        self.assertIn(f"\no/r main: NO VERDICT for the tip {tip} — not green, not red (see above)\n", out)

    def test_a_workflow_that_may_run_on_a_push_holds_the_snapshot_by_name(self) -> None:
        unread: Answer = (1, "gh: Server Error (HTTP 502)\n")
        for case, body, why in (
            ("a push trigger", "on: [push, workflow_dispatch]\n", "its file at the tip declares a push trigger"),
            ("a file the reader refuses", "on:\n  - workflow_dispatch\n", "its file at the tip could not be parsed for its triggers"),
            ("a bare CR hides its push", self.HIDDEN, "its file at the tip could not be parsed for its triggers"),
            ("a file that did not read", unread, "whether it runs on a push could not be read (gh: Server Error (HTTP 502))"),
            ("a 404 the listing does not confirm", (1, "gh: Not Found (HTTP 404)\n"),
             "whether it runs on a push could not be read ("),
        ):
            with self.subTest(case):
                _, answers = self._weekly(body)
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, 4, out + err)
                self.assertIn("(snapshot: no admission proof for the tip; waiting for weekly; path-filter proof not"
                              f" attempted: weekly has no push run on main, and {why}", out.splitlines()[0])
                self.assertNotIn("never runs on a push", out)
                self._shown(out, "weekly")

    # --- a workflow that is not on the branch (ludics#2418) ---

    OFF_LINE = "  off-branch weekly — not on main: no workflow file at the tip, and no push run on main\n"

    def _off_branch(self) -> tuple[list[str], dict[str, Answer], str]:
        """``_weekly``, whose file a listing that read leaves out of the tip, and that listing's endpoint."""
        commits, answers = self._weekly((1, "gh: Not Found (HTTP 404)\n"))
        listing = f"repos/o/r/contents/.github/workflows?ref={commits[-1]}"
        answers[listing] = json.dumps([{"type": "file", "path": p} for p in (self.LEAN, self.CI)])
        return commits, answers, listing

    def test_a_workflow_that_is_not_on_the_branch_holds_no_verdict(self) -> None:
        trailing = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        ci = "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"
        # FakeClock starts at 08:00:00Z.
        for age, at in (("past the window", "2027-01-15T07:00:00Z"), ("inside the window", "2027-01-15T07:59:40Z")):
            for covered, flag in itertools.product((False, True), ("--snapshot", "--wait=900", "--wait=0")):
                with self.subTest(age, covered=covered, flag=flag), tempfile.TemporaryDirectory() as state:
                    commits, answers, _ = self._off_branch()
                    answers[ci] = runs({"workflow_id": 2, "conclusion": "success", "head_sha": commits[-1], "created_at": at})
                    if covered:
                        answers[trailing] = runs({"name": "Lean proofs", "conclusion": "success", "head_sha": commits[-1], "created_at": at})
                    clock = FakeClock()
                    rc, out, err, _ = base_run(answers, ["main", flag], clock=clock, state=state)
                    self.assertEqual((rc, clock.slept), (0, []), out + err)
                    self.assertEqual((out.count("weekly"), out.count(self.OFF_LINE)), (1, 1), out)

    def test_an_undated_tip_holds_for_a_workflow_that_is_not_on_the_branch(self) -> None:
        commits, answers, _ = self._off_branch()
        answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = runs(
            {"workflow_id": 2, "conclusion": "success", "head_sha": A})
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertIn("weekly has no push run on main, and the tip's age could not be read: no push run at"
                      f" {commits[-1][:8]} dates it", out.splitlines()[0])
        self.assertEqual(out.count(self.OFF_LINE), 1, out)
        self._shown(out, "weekly")

    def test_an_absence_that_was_not_read_holds_the_snapshot(self) -> None:
        unread: Answer = (1, "gh: Server Error (HTTP 502)\n")
        unknown = "whether it runs on a push could not be read ("
        dynamic = "dynamic/pages/pages-build-deployment"
        for case, change, why in (
            ("the file's read failed", {"file": unread}, unknown),
            ("the listing's read failed", {"listing": unread}, unknown),
            ("the listing has the file", {"listing": json.dumps([{"type": "file", "path": self.WEEKLY}])}, unknown),
            ("the listing is empty", {"listing": "[]"}, unknown),
            ("a dynamic workflow, which has a file on no branch", {"path": json.dumps({"path": dynamic})}, "its file is not at the tip"),
        ):
            for window in (False, True):
                with self.subTest(case, window=window):
                    commits, answers, listing = self._off_branch()
                    keys = {"file": f"repos/o/r/contents/{self.WEEKLY}?ref={commits[-1]}", "listing": listing,
                            "path": "repos/o/r/actions/workflows/3"}
                    answers.update({keys[k]: v for k, v in change.items()})
                    if window:
                        for wid, name in ((1, "Lean proofs"), (2, "ci")):
                            answers[f"repos/o/r/actions/workflows/{wid}/runs?branch=main&event=push&per_page=10"] = runs(
                                {"workflow_id": wid, "name": name, "conclusion": "success", "head_sha": commits[-1],
                                 "created_at": "2027-01-15T07:59:40Z"})
                    rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                    self.assertEqual(rc, 4, out + err)
                    self.assertIn("weekly: no push run on main yet, and the tip is 20s old" if window else
                                  f"weekly has no push run on main, and {why}", out.splitlines()[0])
                    self.assertNotIn("  off-branch", out)
                    self._shown(out, "weekly")

    def test_a_file_that_did_not_read_is_not_asked_for_after_the_last_check(self) -> None:
        # A read that failed is made again when asked for, and could wait a quota hold out past ``held_over``. The
        # file's read here fails once: aged, the settle asks once and names nothing; young, the next round reads it.
        for case, at, flag, asked, slept in (("aged", "2027-01-15T07:00:00Z", "--snapshot", 1, []),
                                             ("young", "2027-01-15T07:59:40Z", "--wait=900", 2, [60])):
            with self.subTest(case), tempfile.TemporaryDirectory() as state:
                commits, answers, _ = self._off_branch()
                file = f"repos/o/r/contents/{self.WEEKLY}?ref={commits[-1]}"
                answers[file] = [(1, "gh: Server Error (HTTP 502)\n"), (1, "gh: Not Found (HTTP 404)\n")]
                for wid, name in ((1, "Lean proofs"), (2, "ci")):
                    answers[f"repos/o/r/actions/workflows/{wid}/runs?branch=main&event=push&per_page=10"] = runs(
                        {"workflow_id": wid, "name": name, "conclusion": "success", "head_sha": commits[-1], "created_at": at})
                clock = FakeClock()
                rc, out, err, gh = base_run(answers, ["main", flag], clock=clock, state=state)
                self.assertEqual((rc, clock.slept, gh.asked[-1]), (0, slept, "repos/o/r/commits/main"), out + err)
                self.assertEqual((gh.asked.count(file), out.count(self.OFF_LINE)), (asked, asked - 1), out)

    def test_only_the_workflow_at_the_tip_waits_its_window(self) -> None:
        commits, answers, _ = self._off_branch()
        other = ".github/workflows/other.yml"
        listed = json.loads(str(answers["repos/o/r/actions/workflows?per_page=100"]))
        listed["workflows"].append({"id": 4, "name": "other", "path": other})
        answers.update({"repos/o/r/actions/workflows?per_page=100": json.dumps(listed),
                        "repos/o/r/actions/workflows/4": json.dumps({"path": other}),
                        "repos/o/r/actions/workflows/4/runs?branch=main&event=push&per_page=10": runs(),
                        f"repos/o/r/contents/{other}?ref={commits[-1]}": "on: push\n"})
        for wid, name in ((1, "Lean proofs"), (2, "ci")):
            answers[f"repos/o/r/actions/workflows/{wid}/runs?branch=main&event=push&per_page=10"] = runs(
                {"workflow_id": wid, "name": name, "conclusion": "success", "head_sha": commits[-1], "created_at": "2027-01-15T07:59:40Z"})
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual((rc, out.count(self.OFF_LINE)), (4, 1), out + err)
        self._shown(out, "other")
        with tempfile.TemporaryDirectory() as state:
            clock = FakeClock()
            rc, out, err, _ = base_run(answers, ["main", "--wait=900"], clock=clock, state=state)
        self.assertEqual((rc, clock.slept), (0, [60, 120, 100]), out + err)
        self.assertIn(self.OFF_LINE, out)

    def test_a_changed_workflow_that_never_runs_on_a_push_keeps_the_proof(self) -> None:
        # ``claude`` is advisory, so no round reads its runs and only the changed file asks about it.
        # The rows that hold differ from the first in one fact each.
        ran = runs({"workflow_id": 3, "name": "claude", "conclusion": "success", "head_sha": A})
        unread: Answer = (1, "gh: Server Error (HTTP 502)\n")
        for case, body, page, expected, clause in (
            ("no push trigger, no push run", self.SCHEDULED, runs(), 0, ""),
            ("a push trigger, no run yet", "on: push\n", runs(), 4, "; not polling)"),
            ("a file the reader refuses", "on:\n  - workflow_dispatch\n", runs(), 4, "; not polling)"),
            ("a bare CR hides its push", self.HIDDEN, runs(), 4, "; not polling)"),
            ("a file that did not read", unread, runs(), 4,
             "; whether it runs on a push could not be read (gh: Server Error (HTTP 502)); not polling)"),
            ("a push run on the branch", self.SCHEDULED, ran, 4, "; not polling)"),
            ("a runs page that did not read", self.SCHEDULED, unread, 4,
             "; whether it has run on a push could not be read (gh: Server Error (HTTP 502)); not polling)"),
        ):
            with self.subTest(case):
                commits, answers = self._weekly(body, name="claude", changed=True)
                answers[self.WEEKLY_RUNS] = page
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, expected, out + err)
                if expected:
                    self.assertIn(f"waiting for Lean\\ proofs; {self._unjudged(self.WEEKLY, commits[2])}{clause}", out.splitlines()[0])
                else:
                    self.assertIn("outside the paths filter of Lean\\ proofs", out)

    def test_no_proof_from_a_manual_run_rests_on_no_push_run_where_an_answer_had_one(self) -> None:
        # PR #2344's second confirm: ``weekly``'s page is empty as the round reads it, and has a push run when the
        # changed file asks again. A full manual run of the proven workflow clears that refusal, not this one.
        ran = runs({"workflow_id": 3, "name": "weekly", "conclusion": "success", "head_sha": A})
        for at, flag, seen in itertools.product((3, 4), ("--snapshot", "--wait=60"), (False, True)):
            with self.subTest(manual_run_at=at, flag=flag, seen=seen):
                commits, answers = self._weekly(changed=True)
                started = self._manual(at)[1]
                answers.update({k: v for k, v in started.items() if k not in answers or v == self.MANUAL_YAML or k == self.MANUAL_PAGE})
                answers[self.WEEKLY_RUNS] = [runs(), ran if seen else runs()]
                rc, out, err, _ = base_run(answers, ["main", flag], clock=FakeClock())
                self.assertEqual(rc, 4 if seen else 0, out + err)
                self.assertEqual(self.PUSHLESS_LINE in out, not seen, out)
                self.assertEqual(f"  manual   Lean proofs — success at {commits[at][:8]} " in out, seen, out)
                if seen:
                    self._shown(out, DISAGREE.removeprefix("waiting for "))
                    self.assertTrue(out.startswith("o/r main: NO VERDICT"), out)

    def test_the_run_list_of_a_changed_workflow_is_read_whole_afresh_and_kept(self) -> None:
        ran = runs({"workflow_id": 3, "name": "claude", "conclusion": "success", "head_sha": A})
        with self.subTest("a run this round read, under an advisory name, outlives a later empty page"):
            commits, answers = self._weekly(changed=True)
            answers[self.WEEKLY_RUNS] = [ran, runs()]
            rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
            self.assertEqual(rc, 4, out + err)
            self.assertIn(self._unjudged(self.WEEKLY, commits[2]), out)
        with self.subTest("a run that appears after a round that did not settle"), tempfile.TemporaryDirectory() as state:
            commits, answers = self._weekly(name="claude", changed=True)
            answers[self.WEEKLY_RUNS] = [runs(), ran]
            tip = json.dumps({"sha": commits[-1]})
            answers["repos/o/r/commits/main"] = [tip, json.dumps({"sha": B}), tip]
            rc, out, err, gh = base_run(answers, ["main", "--wait=60"], clock=FakeClock(), state=state)
            self.assertEqual((rc, gh.asked.count(self.WEEKLY_RUNS)), (4, 2), out + err)
            self.assertIn(self._unjudged(self.WEEKLY, commits[2]), out)
        # A manual Lean run from before weekly's edit starts a second proof, whose range has that edit too.
        started = self._manual(1)[1]
        ci = "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"
        for case, pages, flag in (("the manual run's proof", [started[self.MANUAL_PAGE]], "--snapshot"),
                                  ("a later round's", [runs(), started[self.MANUAL_PAGE]], "--wait=60")):
            with self.subTest("a run read for the first proof stands", against=case), tempfile.TemporaryDirectory() as state:
                _, answers = self._weekly(name="claude", changed=True)
                answers.update({k: v for k, v in started.items() if k not in answers or k == self.MANUAL_PAGE})
                answers[self.MANUAL_PAGE] = [str(page) for page in pages]
                answers[self.WEEKLY_RUNS] = [ran, runs()]
                rc, out, err, gh = base_run(answers, ["main", flag], clock=FakeClock(), state=state)
                self.assertEqual(rc, 4, out + err)
                self.assertGreaterEqual(gh.asked.count(self.MANUAL_PAGE), len(pages))
        with self.subTest("two trailing workflows ask once a round"):
            commits, answers = self._weekly(name="claude", changed=True)
            listed = json.loads(str(answers["repos/o/r/actions/workflows?per_page=100"]))
            listed["workflows"].append({"id": 4, "name": "env", "path": ".github/workflows/env.yml"})
            answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps(listed)
            answers["repos/o/r/actions/workflows/4/runs?branch=main&event=push&per_page=10"] = runs(
                {"workflow_id": 4, "name": "env", "conclusion": "success", "head_sha": commits[-1]})
            answers[ci] = runs({"workflow_id": 2, "name": "ci", "conclusion": "success", "head_sha": A})
            rc, out, err, gh = base_run(answers, ["main", "--snapshot"])
            self.assertEqual((rc, gh.asked.count(self.WEEKLY_RUNS)), (0, 1), out + err)
        with self.subTest("the empty page is kept"), tempfile.TemporaryDirectory() as state:
            _, answers = self._weekly(name="claude", changed=True)
            rc, out, err, _ = base_run(answers, ["main", "--snapshot"], state=state)
            self.assertEqual(rc, 0, out + err)
            pages = os.path.join(state, "base-pages")
            kept = [n for n in os.listdir(pages) if n.endswith(".txt")]
            self.assertEqual(len(kept), 1, err)
            with open(os.path.join(pages, kept[0]), encoding="utf-8") as f:
                self.assertIn(f"## {self.WEEKLY_RUNS}\n", f.read())

    def test_the_first_run_window_holds_a_workflow_that_never_runs_on_a_push(self) -> None:
        # The run list says nothing before a first run has had its time, and FakeClock starts at 08:00:00Z.
        ci = "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"
        for name in ("weekly", "claude"):
            for case, at, sha, expected, why in (
                ("over", "2027-01-15T07:55:00Z", "", 0, ""),
                ("running", "2027-01-15T07:55:01Z", "", 4, "the tip is 299s old, inside the 300s window a first run may still appear in"),
                ("undated", "2027-01-15T07:00:00Z", A, 4, "the tip's age could not be read: no push run at {tip} dates it"),
                ("unreadable", "soon", "", 4, "the tip's age could not be read"),
            ):
                with self.subTest(case, name=name):
                    commits, answers = self._weekly(name=name, changed=True)
                    # Undated: ci's docs-only tip has no run, and its own filter proves none is coming.
                    answers[ci] = runs({"workflow_id": 2, "name": "ci", "conclusion": "success",
                                        "head_sha": sha or commits[-1], "created_at": at})
                    rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                    self.assertEqual(rc, expected, out + err)
                    if not expected:
                        continue
                    said = (f"waiting for weekly; path-filter proof not attempted: weekly has no push run on main, and"
                            f" {why.format(tip=commits[-1][:8])}; not polling)" if name == "weekly" else
                            self._unjudged(self.WEEKLY, commits[2]))
                    self.assertIn(said, out.splitlines()[0])

    def test_a_workflow_that_never_runs_on_a_push_makes_no_green(self) -> None:
        # Each other workflow still needs its own verdict or proof, and the refusal names that one.
        trailing = "repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"
        ci = "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"
        for case, page, expected, said in (
            ("a run in flight at the tip", {"status": "in_progress", "conclusion": None}, 4, "pending: its own run of ci is still in flight"),
            ("a red at the tip", {"conclusion": "failure"}, 1, "ci — failure"),
            ("a stopped run at the tip", {"conclusion": "cancelled"}, 4, "waiting for Lean\\ proofs, ci"),
        ):
            with self.subTest(case):
                commits, answers = self._weekly()
                answers[ci] = runs({"workflow_id": 2, "name": "ci", "head_sha": commits[-1], **page})
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, expected, out + err)
                self.assertIn(said, fleet_gate.verdict_line(out, "o/r") if expected == 4 else out)
        with self.subTest("a path the filter matches"):
            commits, answers = self._weekly()
            answers[f"repos/o/r/commits/{commits[3]}?per_page=100"] = json.dumps(
                {"parents": [{"sha": commits[2]}], "files": [{"filename": "lean/A.lean"}]})
            rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
            self.assertEqual(rc, 4, out + err)
            self.assertEqual(out.splitlines()[0], "(snapshot: no admission proof for the tip; waiting for Lean\\ proofs; not polling)")
            self._shown(out, "Lean\\ proofs")
        # The lines about a workflow with no run judge nothing, however the wait ends.
        for flag in ("--snapshot", "--wait=900"):
            for body in (self.SCHEDULED, "on: push\n"):
                with self.subTest("no workflow has run at all", flag=flag, body=body), tempfile.TemporaryDirectory() as state:
                    _, answers = self._weekly(body)
                    answers[trailing] = answers[ci] = runs()
                    rc, out, err, _ = base_run(answers, ["main", flag], clock=FakeClock(), state=state)
                    self.assertEqual(rc, 4, out + err)
        with self.subTest("only runs under an old advisory name"):
            commits, answers = self._weekly()
            answers["repos/o/r/actions/workflows?per_page=100"] = json.dumps({"workflows": [
                {"id": 2, "name": "ci", "path": self.CI}, {"id": 3, "name": "weekly", "path": self.WEEKLY}]})
            answers[ci] = runs({"workflow_id": 2, "name": "claude", "conclusion": "success", "head_sha": commits[-1]})
            rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
            self.assertEqual(rc, 4, out + err)
            self.assertIn("no build workflow has run on it", out)

    def test_a_snapshots_own_reads_spend_no_grace(self) -> None:
        # Each look at this clock is 200 s after the one before, so the reads outlast the 300 s grace.
        class Slow(FakeClock):
            def __init__(self) -> None:
                super().__init__()
                FuncClock.__init__(self, time=self._look, sleep=self._sleep)

            def _look(self) -> float:
                self.t += 200
                return self.t

        ci = "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"
        unread: Answer = (1, "gh: Server Error (HTTP 502)\n")
        for case, body, dated in (("undated", self.SCHEDULED, False), ("a push trigger", "on: push\n", True),
                                  ("a file that did not read", unread, True), ("a file the reader refuses", self.HIDDEN, True)):
            with self.subTest(case):
                _, answers = self._weekly(body)
                if not dated:
                    answers[ci] = runs({"workflow_id": 2, "name": "ci", "conclusion": "success", "head_sha": A})
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"], clock=Slow())
                self.assertEqual(rc, 4, out + err)
                self._shown(out, "weekly")

    def test_a_covered_tip_inside_the_window_names_the_workflow_it_waits_for(self) -> None:
        answers = world(C, runs({"conclusion": "success", "head_sha": C, "created_at": "2027-01-15T07:59:40Z"}), **newcomer())
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertEqual(out.splitlines()[0], "(snapshot: no admission proof for the tip; waiting for other; other: no push run"
                         " on main yet, and the tip is 20s old, inside the 300s window a first run may still appear in; not polling)")

    def test_a_wait_takes_the_proof_past_a_workflow_that_never_runs_on_a_push(self) -> None:
        for case, body, slept, said in (
            ("no push trigger", self.SCHEDULED, [], "outside the paths filter of Lean\\ proofs"),
            ("a push trigger: the grace settles it, as before", "on: push\n", [60, 120, 120], "(waited 5 min: no run for the tip appeared"),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as state:
                _, answers = self._weekly(body, changed=True)
                clock = FakeClock()
                rc, out, err, _ = base_run(answers, ["main", "--wait=900"], clock=clock, state=state)
                self.assertEqual((rc, clock.slept), (0, slept), out + err)
                self.assertIn(said, out)

    def test_a_changed_workflow_whose_runs_are_skipped_by_name_refuses(self) -> None:
        # Renamed from ``claude`` to ``ci``: the list has the new name, its one run the old, so it
        # is read and not judged.
        commits, answers = self._edited({2: [{"filename": self.CI}]})
        tip = commits[-1]
        answers["repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10"] = runs(
            {"workflow_id": 2, "name": "claude", "conclusion": "success", "head_sha": A})
        answers[f"repos/o/r/contents/.github/workflows?ref={tip}"] = json.dumps(
            [{"type": "file", "path": p} for p in (self.LEAN, self.CI)])
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertIn(self._unjudged(self.CI, commits[2]), out)

    def test_a_changed_workflow_refuses_when_the_tips_directory_did_not_read(self) -> None:
        path = ".github/workflows/other.yml"
        commits, answers = self._edited({2: [{"filename": path}]})
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertIn(self._unjudged(path, commits[2]) + "; whether the tip still has that file could not be read (gh:", out)
        # A wait asks again (ludics#2107), and the listing that then answers has no such file.
        listing = f"repos/o/r/contents/.github/workflows?ref={commits[-1]}"
        answers[listing] = [(1, "gh: HTTP 502"), json.dumps([{"type": "file", "path": self.LEAN}])]
        rc, out, err, gh = base_run(answers, ["main", "--wait=900"], clock=FakeClock())
        self.assertEqual((rc, gh.asked.count(listing)), (0, 2), out + err)
        self.assertIn("outside the paths filter of Lean\\ proofs", out)

    def test_no_refusal_is_carried_into_the_next_call(self) -> None:
        commits, answers = self._edited({2: [{"filename": self.LEAN}]})
        reads = Reads(GhSession(config(), run=Endpoints(answers), sleep=lambda _s: None), "o/r",
                      RecognitionLimits(), lambda _name: False)
        self.assertIsNone(reads.range_files(A, commits[-1], self.LEAN))
        self.assertEqual(reads.range_refusal, f"{self.LEAN} changed at {commits[2][:8]};"
                         " the proven workflow's next push run, or a full manual run of it, clears this")
        self.assertIsNone(reads.range_files(A, B, self.LEAN))
        self.assertEqual(reads.range_refusal, "")

    def test_one_cached_range_answers_each_workflow_by_its_own_file(self) -> None:
        # Lean proofs passes over the range first; lint, whose file it changed, is then named.
        commits, answers = self._edited({2: [{"filename": ".github/workflows/lint.yml"}]}, self.BARE_YAML)
        answers.update({
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "Lean proofs", "path": self.LEAN},
                               {"id": 2, "name": "lint", "path": ".github/workflows/lint.yml"}]}),
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/lint.yml"}),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": runs(
                {"workflow_id": 2, "name": "lint", "conclusion": "success", "head_sha": A}),
            f"repos/o/r/contents/.github/workflows/lint.yml?ref={commits[-1]}": self.BARE_YAML,
        })
        with tempfile.TemporaryDirectory() as state:
            for reads in (5, 0):
                rc, out, err, gh = base_run(answers, ["main", "--snapshot"], state=state)
                self.assertEqual(rc, 4, out + err)
                self.assertIn("path-filter proof for lint not attempted: .github/workflows/lint.yml"
                              f" changed at {commits[2][:8]}", out)
                self.assertNotIn("proof for Lean", out)
                self.assertEqual(len(self._commit_reads(gh.asked)), reads)

    # --- a manual run starts the proof ---

    MANUAL_PAGE = "repos/o/r/actions/workflows/1/runs?branch=main&event=workflow_dispatch&per_page=10"
    MANUAL_YAML = LEAN_YAML.replace("jobs:\n", "  workflow_dispatch:\njobs:\n")

    def _manual(self, at: int, *, files: dict[int, str] | None = None, text: str = "",
                jobs: Sequence[tuple[str, str]] = (("proofs", "success"),), **run: object,
                ) -> tuple[list[str], dict[str, Answer]]:
        """A 5-commit range whose commit 1 changes the workflow's own file, so its push run at A
        proves nothing, and a manual run at commit ``at``. ``files``: more changed paths by index."""
        changed = {1: self.LEAN, **(files or {})}
        commits, answers = self._edited({i: [{"filename": f}] for i, f in changed.items()})
        row: dict[str, object] = {"id": 77, "name": "Lean proofs", "conclusion": "success", "run_attempt": 1,
                                  "head_sha": commits[at], "event": "workflow_dispatch", "head_branch": "main"}
        answers[self.MANUAL_PAGE] = runs({**row, **run})
        answers[f"repos/o/r/contents/{self.LEAN}?ref={commits[at]}"] = text or self.MANUAL_YAML
        answers["repos/o/r/actions/runs/77/attempts/1/jobs?per_page=100"] = json.dumps(
            {"total_count": len(jobs), "jobs": [{"name": name, "conclusion": concl} for name, concl in jobs]})
        rows = [{"sha": c, "parents": [{"sha": p}]} for p, c in zip([A, *commits], commits)][at + 1:]
        answers[f"repos/o/r/compare/{commits[at]}...{commits[-1]}?per_page=250"] = json.dumps(
            {"total_commits": len(rows), "behind_by": 0, "commits": rows})
        return commits, answers

    def test_a_full_manual_run_starts_the_proof(self) -> None:
        for at, said in ((2, "outside the paths filter of Lean\\ proofs"), (4, "a manual run judged the tip itself")):
            for args in (["main", "--snapshot"], ["main", "--wait=60"]):
                with self.subTest(at=at, args=args):
                    commits, answers = self._manual(at)
                    rc, out, err, _ = base_run(answers, args)
                    self.assertEqual(rc, 0, out + err)
                    self.assertIn(said, out)
                    self.assertIn(f"  manual   Lean proofs — success at {commits[at][:8]} ", out)
                    self.assertNotIn("not attempted", out)

    def test_a_proof_the_push_run_gives_reads_no_manual_run(self) -> None:
        commits = self._chain(3)
        rc, out, err, gh = base_run(self._range_world(commits), ["main", "--snapshot"])
        self.assertEqual(rc, 0, out + err)
        self.assertFalse([e for e in gh.asked if "workflow_dispatch" in e])

    def test_a_manual_run_that_is_not_full_or_not_the_branchs_starts_nothing(self) -> None:
        narrowed = self.MANUAL_YAML.replace("  workflow_dispatch:\n", "  workflow_dispatch: {inputs: {part: {}}}\n")
        cases: tuple[tuple[str, dict[str, Any], str], ...] = (
            ("red", {"conclusion": "failure"}, "it concluded failure"),
            ("a job skipped", {"jobs": (("proofs", "success"), ("publish", "skipped"))}, "its job publish concluded skipped"),
            ("no job read", {"jobs": ()}, "its jobs could not be read whole"),
            ("inputs", {"text": narrowed}, "its workflow file names inputs, which can narrow a run"),
            ("no manual trigger", {"text": self.LEAN_YAML}, "could not be read for a manual trigger"),
            ("cancelled", {"conclusion": "cancelled"}, ""),
            ("still running", {"status": "in_progress", "conclusion": None}, "it is still running"),
            ("another branch", {"head_branch": "side"}, ""),
            ("another event", {"event": "schedule"}, ""),
        )
        for case, change, said in cases:
            for at in (2, 4):
                with self.subTest(case=case, at=at):
                    commits, answers = self._manual(at, **change)
                    rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                    self.assertEqual(rc, 4, out + err)
                    self.assertIn(f"{self.LEAN} changed at {commits[1][:8]}", out)
                    self.assertEqual("does not stand in" in out, bool(said), out)
                    self.assertIn(said, out)

    def test_a_newer_red_manual_run_hides_an_older_green_one(self) -> None:
        commits, answers = self._manual(2)
        green: dict[str, object] = {"id": 77, "conclusion": "success", "run_attempt": 1, "head_sha": commits[2],
                                    "event": "workflow_dispatch", "head_branch": "main"}
        answers[self.MANUAL_PAGE] = runs({**green, "id": 78, "conclusion": "failure"}, green)
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertIn("its manual run 78", out)

    def test_a_page_older_than_an_earlier_rounds_starts_nothing(self) -> None:
        # Round one reads a newer manual run, red or going, or a later attempt; round two's page lacks it.
        for case, newer in (("red", {"id": 78, "conclusion": "failure"}), ("going", {"id": 78, "status": "queued"}),
                            ("a later attempt", {"conclusion": "failure", "run_attempt": 2})):
            with self.subTest(case=case):
                commits, answers = self._manual(4)
                green: dict[str, object] = {"id": 77, "conclusion": "success", "run_attempt": 1,
                                            "head_sha": commits[4], "event": "workflow_dispatch",
                                            "head_branch": "main", "created_at": "2026-09-10T00:58:00Z"}
                first: dict[str, object] = {**green, **newer}
                if first["id"] == 78:
                    first["created_at"] = "2026-09-10T00:59:00Z"
                answers[self.MANUAL_PAGE] = [runs(first, green) if first["id"] == 78 else runs(first), runs(green)]
                rc, out, err, gh = base_run(answers, ["main", "--wait=120"], clock=FakeClock())
                self.assertEqual(rc, 4, out + err)
                self.assertIn("an earlier round read a newer one", out)
                self.assertGreater(gh.asked.count(self.MANUAL_PAGE), 1)

    def test_a_job_list_not_read_whole_starts_nothing(self) -> None:
        one = {"name": "proofs", "conclusion": "success"}
        for pages in ([{"total_count": 2, "jobs": [one]}], [{"jobs": [one]}],
                      [{"total_count": 1, "jobs": [one]}, {"message": "x"}]):
            with self.subTest(pages=pages):
                _, answers = self._manual(4)
                answers["repos/o/r/actions/runs/77/attempts/1/jobs?per_page=100"] = "\n".join(map(json.dumps, pages))
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, 4, out + err)
                self.assertIn("its jobs could not be read whole", out)

    def test_the_range_past_a_manual_run_keeps_the_same_rules(self) -> None:
        for path, named in (("lean/Proof.lean", False), (self.LEAN, True)):
            with self.subTest(path=path):
                commits, answers = self._manual(2, files={3: path})
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, 4, out + err)
                self.assertNotIn("  manual ", out)
                self.assertEqual(f"{self.LEAN} changed at {commits[3][:8]}" in out, named, out)
        # A commit off the tip's first-parent chain: the compare says the tip lacks it.
        commits, answers = self._manual(2, head_sha=B)
        answers[f"repos/o/r/contents/{self.LEAN}?ref={B}"] = self.MANUAL_YAML
        answers[f"repos/o/r/compare/{B}...{commits[-1]}?per_page=250"] = json.dumps(
            {"total_commits": 2, "behind_by": 1, "commits": []})
        rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)

    def test_a_manual_run_that_proves_nothing_hides_no_failed_read(self) -> None:
        """Review of PR #2147: the manual range's refusal replaced the push range's, a failed read included."""
        lost = (1, "gh: Not Found (HTTP 404)")
        commits, answers = self._manual(2, files={3: self.LEAN})
        push = f"repos/o/r/compare/{A}...{commits[-1]}?per_page=250"
        manual = f"repos/o/r/compare/{commits[2]}...{commits[-1]}?per_page=250"
        first = f"path-filter proof for Lean\\ proofs not attempted: the commits from {A[:8]} to {commits[-1][:8]} could not be read"
        for name, more, second in (
            ("its range is refused", {push: lost}, f"{self.LEAN} changed at {commits[3][:8]}"),
            ("its range does not read either", {push: lost, manual: lost}, f"the commits from {commits[2][:8]} to"),
        ):
            for flags, code in (("--snapshot", 4), ("--wait=900", 0)):
                with self.subTest(name, flags=flags):
                    rc, out, err, _ = base_run({**answers, **more}, ["main", flags], clock=FakeClock())
                    self.assertEqual(rc, code, out + err)
                    self.assertEqual(out.count(first), 1, out)
                    self.assertEqual(out.count("; from its manual run 77 at"), 1, out)
                    self.assertIn(second, out.partition("; from its manual run 77 at")[2])
        with self.subTest("the page of its manual runs"):
            rc, out, err, _ = base_run({**answers, push: lost, self.MANUAL_PAGE: lost}, ["main", "--snapshot"])
            self.assertEqual(rc, 4, out + err)
            self.assertIn(first, out)
            self.assertIn("its manual runs could not be read (gh: Not Found (HTTP 404))", out)

    def test_a_manual_green_clears_no_push_red(self) -> None:
        for at in (2, 4):
            with self.subTest(at=at):
                _, answers = self._manual(at)
                answers["repos/o/r/actions/workflows/1/runs?branch=main&event=push&per_page=10"] = runs(
                    {"workflow_id": 1, "name": "Lean proofs", "conclusion": "failure", "head_sha": A})
                rc, out, err, _ = base_run(answers, ["main", "--snapshot"])
                self.assertEqual(rc, 1, out + err)

    def test_a_manual_run_stands_in_for_no_unfiltered_workflow(self) -> None:
        commits, answers = self._manual(4)
        answers[f"repos/o/r/contents/{self.LEAN}?ref={commits[4]}"] = "on:\n  push:\n  workflow_dispatch:\njobs:\n"
        rc, out, err, gh = base_run(answers, ["main", "--snapshot"])
        self.assertEqual(rc, 4, out + err)
        self.assertNotIn(self.MANUAL_PAGE, gh.asked)


if __name__ == "__main__":
    unittest.main()

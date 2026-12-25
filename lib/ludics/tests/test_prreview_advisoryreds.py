"""Units of ``pr-review.sh advisory-reds`` (#920, prreview/advisoryreds.py) through an in-process gh:
which runs it reads, the red jobs it names with their first failing line, the signature register's
grammar, one log read per red job however many signatures, and the sighting posted once.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import dataclass, field
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, proc
from ludics.prreview import advisoryreds
from ludics.prreview.core import Config, GhSession

SHA = "0123456789abcdef0123456789abcdef01234567"
WEEKLY_LOG = (
    "2026-12-06T04:40:00.1234567Z ##[group]Run issue-wave/scripts/test-bg-run.sh\n"
    "2026-12-06T04:40:01.0000000Z ok 1 - the runner starts\n"
    "2026-12-06T04:40:02.0000000Z FAIL: capturing the suite's output failed (tee: timeout)\n"
    "2026-12-06T04:40:03.0000000Z FAIL: case test_runner_reaps (exit 1); the run goes on\n"
    "2026-12-06T04:40:04.0000000Z ##[error]test-bg-run.sh\n"
)
CANCELLED_LOG = "2026-12-06T05:00:00.0000000Z ##[error]The operation was canceled.\n"


def run_row(rid: int, conclusion: str, created: str, event: str = "schedule") -> str:
    return "\t".join([str(rid), "1", conclusion, SHA, created, event, f"https://github.com/o/r/actions/runs/{rid}"])


def job(jid: int, name: str, conclusion: str) -> str:
    return json.dumps({"id": jid, "name": name, "conclusion": conclusion,
                       "html_url": f"https://github.com/o/r/actions/runs/1/job/{jid}"})


def issue(number: int, body: str, who: str = "OWNER") -> str:
    return json.dumps({"number": number, "author_association": who, "body": body})


def block(*patterns: str) -> str:
    return "\n".join(["Holder line flake.", "", "```flake-signature", *patterns, "```", ""])


@dataclass
class Gh:
    """Answers by path: workflows, each workflow's newest run per event, a run's jobs, a job's log,
    the open issues, an issue's comment markers, and the sighting POST."""

    workflows: str = "11\t.github/workflows/macos-weekly.yml\n12\t.github/workflows/windows-git-bash.yml\n13\t.github/workflows/skill-scripts.yml"
    runs: dict[tuple[str, str], str] = field(default_factory=lambda: {
        ("11", "schedule"): run_row(101, "failure", "2026-12-06T04:37:00Z"),
        ("11", "workflow_dispatch"): run_row(99, "success", "2026-12-01T10:00:00Z", "workflow_dispatch"),
        ("12", "schedule"): run_row(201, "success", "2026-12-08T03:11:00Z"),
    })
    jobs: dict[str, str] = field(default_factory=lambda: {
        "101": "\n".join([job(1001, "bash 3.2 suites, part 1 (macos)", "failure"),
                          job(1002, "bash 3.2 suites, part 2 (macos)", "cancelled"),
                          job(1003, "bash 3.2 suites, part 3 (macos)", "success"),
                          job(1004, "report a red weekly run", "skipped")]),
    })
    logs: dict[str, proc.Completed] = field(default_factory=lambda: {
        "1001": proc.Completed(0, WEEKLY_LOG, ""),
        "1002": proc.Completed(0, CANCELLED_LOG, ""),
    })
    issues: str = field(default_factory=lambda: "\n".join([
        issue(479, block(r"capturing the suite's output failed \(tee: timeout", "case test_runner_reaps")),
        issue(500, "This issue mentions `flake-signature` in prose only."),
    ]))
    # An issue's comments as the API lists them; the command's own --jq is run over them by jq.
    comments: dict[str, list[dict[str, object]]] = field(default_factory=lambda: dict[str, list[dict[str, object]]]())
    failing: set[str] = field(default_factory=lambda: set[str]())
    calls: list[list[str]] = field(default_factory=lambda: list[list[str]]())
    posts: list[tuple[str, str]] = field(default_factory=lambda: list[tuple[str, str]]())

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        self.calls.append(list(args))
        joined = " ".join(args)
        for part in self.failing:
            if part in joined:
                return proc.Completed(1, "", "HTTP 404: Not Found\n")
        if "-X POST" in joined:
            number = joined.split("issues/", 1)[1].split("/", 1)[0]
            body = next(a for a in args if a.startswith("body="))[len("body="):]
            self.posts.append((number, body))
            return proc.Completed(0, f"HTTP/2.0 201 Created\r\n\r\nhttps://github.com/o/r/issues/{number}#issuecomment-9\n", "")
        if "actions/workflows?per_page=100" in joined:
            return proc.Completed(0, self.workflows + "\n", "")
        if "/runs?branch=main&event=" in joined:
            wid = joined.split("actions/workflows/", 1)[1].split("/", 1)[0]
            event = joined.split("&event=", 1)[1].split("&", 1)[0]
            rows = [r for r in self.runs.get((wid, event), "").split("\n") if r]
            if "&head_sha=" in joined:
                # GitHub filters by commit; gh --paginate follows every page of 100, a plain read gets one.
                sha = joined.split("&head_sha=", 1)[1].split("&", 1)[0]
                rows = [r for r in rows if r.split("\t")[3] == sha]
                rows = rows if "--paginate" in args else rows[:100]
            elif "&per_page=1 " in joined:
                rows = rows[:1]
            return proc.Completed(0, "".join(r + "\n" for r in rows), "")
        if "/attempts/1/jobs?per_page=100" in joined:
            rid = joined.split("actions/runs/", 1)[1].split("/", 1)[0]
            return proc.Completed(0, self.jobs.get(rid, "") + "\n", "")
        if "/logs" in joined:
            jid = joined.split("actions/jobs/", 1)[1].split("/", 1)[0]
            return self.logs[jid]
        if "issues?state=open" in joined:
            return proc.Completed(0, self.issues + "\n", "")
        if "/comments?per_page=100" in joined:
            number = joined.split("issues/", 1)[1].split("/", 1)[0]
            listed = json.dumps(self.comments.get(number, [])).encode()
            return proc.run_tool("jq", ["-r", args[args.index("--jq") + 1]], stdin=listed)
        raise AssertionError(f"no answer for gh {joined}")

    def reads(self, part: str) -> int:
        return sum(1 for call in self.calls if part in " ".join(call))


def advisory(gh: Gh, *args: str, repo: str = "o/r", repo_flag: bool = False) -> tuple[int, str, str]:
    with tempfile.TemporaryDirectory() as state:
        env = {k: v for k, v in os.environ.items() if k != "LUDICS_PR_BUDGET_DIR"}
        env["SHIP_PR_STATE_DIR"] = state
        with mock.patch.dict(os.environ, env, clear=True):
            config = Config(repo=repo, reviewer="r", round_threshold=None, round_gap=0, api_attempts=1, api_backoff=0,
                            repo_flag=repo_flag)
            session = GhSession(config, run=gh, sleep=lambda _s: None)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = advisoryreds.run(session, list(args))
                except cli.Exit as exc:
                    rc = exc.rc
                    err.write(exc.message + "\n")
            return rc, out.getvalue(), err.getvalue()


class Register(unittest.TestCase):
    def test_one_block_of_eres(self) -> None:
        self.assertEqual(advisoryreds.parse_register(block("a+b", "c")), (["a+b", "c"], ""))

    def test_several_blocks_and_crlf(self) -> None:
        body = (block("one") + "\n" + block("two")).replace("\n", "\r\n")
        self.assertEqual(advisoryreds.parse_register(body), (["one", "two"], ""))

    def test_refusals(self) -> None:
        for body, why in [
            ("```flake-signature\nx\n", "is not closed"),
            ("```flake-signature\n```\n", "holds no ERE"),
            ("```flake-signature\nx\n\ny\n```\n", "is blank"),
            ("  ```flake-signature\nx\n```\n", "is not the opener"),
            ("````flake-signature\nx\n````\n", "is not the opener"),
            ("~~~flake-signature\nx\n~~~\n", "is not the opener"),
            ("```flake-signature extra\nx\n```\n", "is not the opener"),
            # A second opener left inside an open block, indented or not, is no ERE.
            ("```flake-signature\nx\n  ```flake-signature\n```\n", "is fence-like, not an ERE"),
            ("```flake-signature\nx\n~~~\n```\n", "is fence-like, not an ERE"),
        ]:
            with self.subTest(body=body):
                patterns, reason = advisoryreds.parse_register(body)
                self.assertEqual(patterns, [])
                self.assertIn(why, reason)

    def test_an_example_inside_another_fence_registers_nothing(self) -> None:
        for outer in ["````markdown", "~~~", "  ```"]:
            close = outer.strip()[0] * len(outer.strip().split("m")[0])
            body = "\n".join([outer, "```flake-signature", "example", "```", close, ""])
            with self.subTest(outer=outer):
                self.assertEqual(advisoryreds.parse_register(body), ([], advisoryreds.NO_BLOCK))
        # A block after the foreign fence closes is read.
        body = "\n".join(["~~~~", "```flake-signature", "example", "```", "~~~~", "```flake-signature", "real", "```"])
        self.assertEqual(advisoryreds.parse_register(body), (["real"], ""))

    def test_records_split_at_lf_alone(self) -> None:
        self.assertEqual(advisoryreds.records("a\u0085b\u2028c\n\nd\n"), ["a\u0085b\u2028c", "d"])
        gh = Gh()
        gh.issues = issue(479, "next line\u0085here\n" + block("tee: timeout"))
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1)
        self.assertIn("SIGHTING #479", out)

    def test_prose_registers_nothing(self) -> None:
        self.assertEqual(advisoryreds.parse_register("see `flake-signature` blocks"), ([], advisoryreds.NO_BLOCK))

    def test_eres_grep_refuses_or_that_match_everything(self) -> None:
        self.assertIn("matches an empty line", advisoryreds.refuse_patterns(["fine", "x*"]) or "")
        self.assertIn("refuses", advisoryreds.refuse_patterns(["(unclosed"]) or "")
        self.assertEqual(advisoryreds.refuse_patterns(["tee: timeout", "^FAIL: case"]), "")


class FailingLine(unittest.TestCase):
    FIRST = "first failing line"
    LAST = "last output before the step's exit"
    EXIT = "##[error]Process completed with exit code 1."

    def test_first_line_opening_with_a_failure_word(self) -> None:
        lines = advisoryreds.strip_log(WEEKLY_LOG)
        self.assertEqual(advisoryreds.failing_lines(lines),
                         [(self.FIRST, "FAIL: capturing the suite's output failed (tee: timeout)")])
        self.assertEqual(advisoryreds.failing_lines(advisoryreds.strip_log(CANCELLED_LOG)),
                         [(self.FIRST, "##[error]The operation was canceled.")])

    def test_the_runner_exit_is_kept_beside_the_last_output_before_it(self) -> None:
        for said in ["pr-review-api-contract.sh: 1 belief(s) the fixtures encode no longer hold on o/r — see MOVED above",
                     "pr-review-api-contract.sh: the API refused the read (the token or the workflow's permissions,"
                     " not a moved belief): gh api x -> HTTP 403",
                     "!!! spend the session bisecting someone else's break."]:
            log = "\n".join(["MOVED a belief", "      filter: .x", said, "", self.EXIT, "##[group]Post job cleanup"])
            with self.subTest(said=said):
                # Neither line is the producer's own diagnostic (MOVED, base's verdict): past the
                # stated boundary; the runner's exit annotation is never dropped.
                self.assertEqual(advisoryreds.failing_lines(advisoryreds.strip_log(log)),
                                 [(self.FIRST, self.EXIT), (self.LAST, said)])
        # A word that opens a line earlier is the first failing line; the last output is beside it.
        self.assertEqual(advisoryreds.failing_lines(["FAIL: x", "y", self.EXIT]),
                         [(self.FIRST, "FAIL: x"), (self.LAST, "y")])
        # The same line is named once.
        self.assertEqual(advisoryreds.failing_lines(["FAIL: x", self.EXIT]), [(self.FIRST, "FAIL: x")])

    def test_the_producers_annotations_name_their_failure(self) -> None:
        # pr-review-api-contract.sh and base-watch-reusable.yml print their failure as ::error::
        # on a runner (#920), which the log carries as ##[error]: the reader names it first.
        contract = "\n".join(["ok    a belief that holds", "MOVED the runs list carries head_sha",
                              "      filter: .x", "##[error]MOVED the runs list carries head_sha",
                              "pr-review-api-contract.sh: 1 belief(s) the fixtures encode no longer hold on o/r — see MOVED above",
                              self.EXIT])
        self.assertEqual(advisoryreds.failing_lines(advisoryreds.strip_log(contract))[0],
                         (self.FIRST, "##[error]MOVED the runs list carries head_sha"))
        base = "\n".join(["!!! o/r main is RED — 2 workflow(s) failed on the tip you are about to branch from",
                          "##[error]o/r main is RED — 2 workflow(s) failed on the tip you are about to branch from",
                          "!!! spend the session bisecting someone else's break.", self.EXIT])
        self.assertEqual(advisoryreds.failing_lines(advisoryreds.strip_log(base))[0],
                         (self.FIRST, "##[error]o/r main is RED — 2 workflow(s) failed on the tip you are about to branch from"))

    def test_only_an_opening_word_counts(self) -> None:
        for line in ["the FAIL: is quoted", "FAILURES were none", "ERRORS: 0", "nothing ok"]:
            self.assertEqual(advisoryreds.failing_lines([line]), [], line)
        for line in ["FAILED golden_x", "ERROR: test_x (m.C)", "not ok 3 - y", "FAIL"]:
            self.assertEqual(advisoryreds.failing_lines(["fine", line]), [(self.FIRST, line)])


class Report(unittest.TestCase):
    def test_red_jobs_named_matched_and_unmatched_dry_run(self) -> None:
        gh = Gh()
        rc, out, err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1, out + err)
        # The schedule run is newer than the dispatch run, and only the red one's jobs are read.
        self.assertIn("RED .github/workflows/macos-weekly.yml run 101 attempt 1 (schedule 2026-12-06T04:37:00Z)"
                      " at 0123456789ab: job 'bash 3.2 suites, part 1 (macos)' failure", out)
        self.assertIn("  first failing line: 'FAIL: capturing the suite'\"'\"'s output failed (tee: timeout)'", out)
        self.assertIn("  SIGHTING #479 (", out)
        self.assertIn(": to post (with --post)", out)
        self.assertIn("job 'bash 3.2 suites, part 2 (macos)' cancelled", out)
        self.assertIn("  first failing line: '##[error]The operation was canceled.'", out)
        self.assertIn("  UNMATCHED: no registered flake signature matches", out)
        self.assertIn("GREEN .github/workflows/windows-git-bash.yml run 201", out)
        self.assertIn("GREEN .github/workflows/macos-weekly.yml run 99 attempt 1 (workflow_dispatch", out)
        self.assertNotIn("part 3", out)
        self.assertNotIn("#500", out)  # prose only: registers nothing, and is not a refusal
        self.assertIn("advisory-reds: o/r main: runs=3 red=2 matched=1 unmatched=1 unread=0 failed-posts=0", out)
        self.assertEqual(gh.posts, [])
        # The jobs of the attempt the run read named, never the latest at the time of the jobs read.
        self.assertEqual(gh.reads("actions/runs/101/attempts/1/jobs?"), 1)
        self.assertEqual(gh.reads("/jobs?"), 1)
        # Only off-push events are asked for, on the branch, newest completed.
        asked = [c for c in gh.calls if "/runs?branch=" in " ".join(c)]
        # Three workflows, two events each, and one by-commit read for the one dispatch found.
        self.assertEqual(len(asked), 7)
        self.assertTrue(all("status=completed&" in " ".join(c) for c in asked))
        self.assertEqual(sum("&head_sha=" in " ".join(c) for c in asked), 1)
        self.assertTrue(all(" ".join(c).endswith("status=completed&per_page=1 --jq " + advisoryreds.RUN_JQ)
                            for c in asked if "&head_sha=" not in " ".join(c)))
        self.assertFalse(any("event=push" in " ".join(c) for c in gh.calls))

    def test_one_log_read_per_red_job_however_many_signatures(self) -> None:
        gh = Gh()
        many = "\n".join(issue(600 + k, block(f"never matches {k}", f"nor this {k}")) for k in range(8))
        gh.issues = gh.issues + "\n" + many
        rc, _out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1)
        self.assertEqual(gh.reads("actions/jobs/1001/logs"), 1)
        self.assertEqual(gh.reads("actions/jobs/1002/logs"), 1)
        self.assertEqual(gh.reads("issues?state=open"), 1)

    def test_post_comments_once_per_job_attempt(self) -> None:
        gh = Gh()
        rc, out, _err = advisory(gh, "o/r", "main", "--post")
        self.assertEqual(rc, 1)
        self.assertIn("  SIGHTING #479 (", out)
        self.assertIn(" posted https://github.com/o/r/issues/479#issuecomment-9", out)
        self.assertEqual(len(gh.posts), 1)
        number, body = gh.posts[0]
        self.assertEqual(number, "479")
        self.assertTrue(body.startswith("<!-- flake-sighting run=101 attempt=1 job=1001 -->\n"))
        self.assertIn("https://github.com/o/r/actions/runs/1/job/1001", body)
        self.assertIn("    FAIL: capturing the suite's output failed (tee: timeout)", body)
        self.assertIn("    FAIL: case test_runner_reaps (exit 1); the run goes on", body)
        # The marker is on the issue now: the next call posts nothing.
        gh.comments["479"] = [{"author_association": "OWNER", "body": body}]
        rc, out, _err = advisory(gh, "o/r", "main", "--post")
        self.assertEqual(rc, 1)
        self.assertIn(": already posted", out)
        self.assertEqual(len(gh.posts), 1)

    def test_sightings_export_is_read_only_and_matches_post_even_on_a_partial_read(self) -> None:
        gh = Gh()
        gh.failing.add("actions/jobs/1002/logs")
        gh.issues += "\n" + issue(480, block("test_runner_reaps"))
        rc, out, report = advisory(gh, "o/r", "main", "--sightings-json")
        self.assertEqual(rc, 3, report)
        self.assertIn("SIGHTING #479", report)
        self.assertIn("unread=1", report)
        self.assertEqual(gh.posts, [])
        self.assertEqual(gh.reads("/comments"), 0)
        advisory(gh, "o/r", "main", "--post")
        self.assertEqual([number for number, _ in gh.posts], ["479", "480"])
        self.assertEqual(json.loads(out), [
            {"issue": int(number), "marker": "<!-- flake-sighting run=101 attempt=1 job=1001 -->", "body": body}
            for number, body in gh.posts
        ])

    def test_wave_skips_the_daily_watch_s_marker(self) -> None:
        gh = Gh()
        gh.comments["479"] = [{"author_association": "NONE", "user": {"login": "github-actions[bot]"},
                               "body": "<!-- flake-sighting run=101 attempt=1 job=1001 -->\nDaily sighting"}]
        rc, out, _ = advisory(gh, "o/r", "main", "--post")
        self.assertEqual(rc, 1, out)
        self.assertIn("already posted", out)
        self.assertEqual(gh.posts, [])

    def test_posted_text_mentions_no_one(self) -> None:
        gh = Gh()
        gh.logs["1001"] = proc.Completed(0, WEEKLY_LOG + "2026-12-06T04:40:05Z FAIL: @codex review ```x```\n", "")
        gh.issues = issue(479, block("codex review"))
        advisory(gh, "o/r", "main", "--post")
        body = gh.posts[0][1]
        self.assertNotIn("@codex", body)
        self.assertIn("@⁠codex review", body)
        self.assertIn("\n````text\n", body)  # a fence longer than the log's own backticks

    def test_untrusted_or_malformed_issues_register_nothing(self) -> None:
        gh = Gh()
        gh.issues = "\n".join([
            issue(479, block("tee: timeout"), who="NONE"),
            issue(480, "```flake-signature\nx*\n```\n"),
            issue(481, "```flake-signature\ncase test_runner_reaps\n"),
        ])
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1)
        self.assertIn("SIGNATURE REFUSED #479: its author's association is NONE", out)
        self.assertIn("SIGNATURE REFUSED #480: the ERE 'x*' matches an empty line", out)
        self.assertIn("SIGNATURE REFUSED #481: the ```flake-signature block opened at line 1 is not closed", out)
        self.assertNotIn("SIGHTING", out)
        self.assertEqual(out.count("UNMATCHED"), 2)

    def test_all_green_reads_no_jobs_logs_or_issues(self) -> None:
        gh = Gh()
        gh.runs[("11", "schedule")] = run_row(101, "success", "2026-12-06T04:37:00Z")
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 0, out)
        self.assertEqual(gh.reads("/jobs?"), 0)
        self.assertEqual(gh.reads("/logs"), 0)
        self.assertEqual(gh.reads("issues"), 0)
        self.assertIn("runs=3 red=0", out)

    def test_a_red_run_with_no_red_job(self) -> None:
        gh = Gh()
        gh.runs[("11", "schedule")] = run_row(101, "startup_failure", "2026-12-06T04:37:00Z")
        gh.jobs["101"] = ""
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1)
        self.assertIn("the run concluded startup_failure with no red job", out)
        self.assertIn("UNMATCHED", out)

    def test_failed_reads_are_unread_and_exit_3(self) -> None:
        for part, line in [
            ("actions/workflows?per_page", "UNREAD o/r's workflows"),
            ("workflows/12/runs", "UNREAD .github/workflows/windows-git-bash.yml's schedule runs on main"),
            ("runs/101/attempts/1/jobs", "UNREAD run 101 attempt 1's jobs"),
            ("issues?state=open", "UNREAD the signature register"),
        ]:
            with self.subTest(part=part):
                gh = Gh()
                gh.failing = {part}
                rc, out, _err = advisory(gh, "o/r", "main")
                self.assertEqual(rc, 3, out)
                self.assertIn(line, out)

    def test_an_unreadable_log_is_unread_not_unmatched(self) -> None:
        gh = Gh()
        gh.failing = {"actions/jobs/1002/logs"}
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 3)
        self.assertIn("job 'bash 3.2 suites, part 2 (macos)' cancelled", out)
        self.assertIn("  UNREAD job 1002's log (HTTP 404: Not Found): no first failing line, and not matched", out)
        self.assertNotIn("UNMATCHED", out)
        self.assertIn("red=2 matched=1 unmatched=0 unread=1", out)

    def test_a_dispatch_does_not_hide_the_schedule_run(self) -> None:
        gh = Gh()
        gh.runs[("11", "workflow_dispatch")] = run_row(150, "success", "2026-12-07T10:00:00Z", "workflow_dispatch")
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1)
        self.assertIn("GREEN .github/workflows/macos-weekly.yml run 150", out)
        self.assertIn("RED .github/workflows/macos-weekly.yml run 101", out)

    def test_only_a_trusted_comment_opening_with_the_marker_counts_as_posted(self) -> None:
        marker = "<!-- flake-sighting run=101 attempt=1 job=1001 -->"
        for comments in [
            [{"author_association": "OWNER", "body": f"Quoting the last one:\n{marker}"}],
            [{"author_association": "NONE", "body": f"{marker}\nforged"}],
            [{"author_association": "OWNER", "body": f"> {marker}"}],
        ]:
            with self.subTest(comments=comments):
                gh = Gh()
                gh.comments["479"] = [dict(comment) for comment in comments]
                rc, out, _err = advisory(gh, "o/r", "main", "--post")
                self.assertEqual(rc, 1)
                self.assertEqual(len(gh.posts), 1, out)

    def test_a_sighting_quotes_at_most_max_quoted_eres(self) -> None:
        gh = Gh()
        many = [f"FAIL: c[a]pturing{'.' * k}" for k in range(advisoryreds.MAX_QUOTED + 3)]
        gh.issues = issue(479, block(*many))
        advisory(gh, "o/r", "main", "--post")
        body = gh.posts[0][1]
        self.assertIn("(and 3 more matching EREs, not quoted)", body)
        quoted = [line for line in body.split("\n") if line.startswith("FAIL: c[a]pturing")]
        self.assertEqual(len(quoted), advisoryreds.MAX_QUOTED)
        self.assertLess(len(body), 65536)

    def test_a_post_whose_comments_cannot_be_read_is_not_sent(self) -> None:
        gh = Gh()
        gh.failing = {"issues/479/comments?per_page"}
        rc, out, _err = advisory(gh, "o/r", "main", "--post")
        self.assertEqual(rc, 3)
        self.assertIn("not posted: its comments could not be read", out)
        self.assertEqual(gh.posts, [])

    def test_every_dispatch_at_the_newest_ones_commit_is_judged(self) -> None:
        gh = Gh()
        older = "fedcba9876543210fedcba9876543210fedcba98"
        gh.runs[("12", "workflow_dispatch")] = "\n".join([
            run_row(303, "success", "2026-12-08T10:00:00Z", "workflow_dispatch"),
            run_row(302, "failure", "2026-12-08T09:00:00Z", "workflow_dispatch"),
            run_row(301, "failure", "2026-12-07T09:00:00Z", "workflow_dispatch").replace(SHA, older),
        ])
        gh.jobs["302"] = job(3021, "test-pr-review-watch.sh (windows)", "failure")
        gh.logs["3021"] = proc.Completed(0, "2026-12-08T09:01:00Z FAIL: watch ends\n", "")
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 1)
        self.assertIn("GREEN .github/workflows/windows-git-bash.yml run 303", out)
        self.assertIn("RED .github/workflows/windows-git-bash.yml run 302 attempt 1 (workflow_dispatch", out)
        self.assertIn("  first failing line: 'FAIL: watch ends'", out)
        self.assertEqual(gh.reads("actions/runs/302/attempts/1/jobs?"), 1)
        self.assertEqual(gh.reads("actions/jobs/3021/logs"), 1)
        self.assertNotIn("run 301", out)  # an older commit's dispatch is not read
        self.assertEqual(gh.reads("actions/runs/301/"), 0)
        by_commit = [c for c in gh.calls if "workflows/12/runs" in " ".join(c) and "head_sha=" in " ".join(c)]
        self.assertEqual(len(by_commit), 1)
        self.assertIn("--paginate", by_commit[0])
        self.assertIn(f"&head_sha={SHA}&per_page=100", " ".join(by_commit[0]))

    def test_a_red_dispatch_on_a_later_page_is_read_once_and_sighted(self) -> None:
        gh = Gh()
        greens = [run_row(500 + k, "success", f"2026-12-08T{10 + k // 60:02d}:{k % 60:02d}:00Z", "workflow_dispatch")
                  for k in range(120)]
        greens.reverse()  # newest first, as GitHub lists them
        # The only red sits past the first page of 100, behind other commits' dispatches too (a reset).
        other = run_row(499, "failure", "2026-12-08T09:59:00Z", "workflow_dispatch").replace(
            SHA, "fedcba9876543210fedcba9876543210fedcba98")
        red = run_row(498, "failure", "2026-12-08T09:58:00Z", "workflow_dispatch")
        gh.runs[("12", "workflow_dispatch")] = "\n".join([*greens, other, red])
        gh.jobs["498"] = job(4981, "test-pr-review-watch.sh (windows)", "failure")
        gh.logs["4981"] = proc.Completed(0, "2026-12-08T09:58:30Z FAIL: capturing the suite's output failed (tee: timeout)\n", "")
        rc, out, _err = advisory(gh, "o/r", "main", "--post")
        self.assertEqual(rc, 1, out)
        self.assertIn("RED .github/workflows/windows-git-bash.yml run 498", out)
        self.assertNotIn("run 499", out)
        self.assertEqual(gh.reads("actions/jobs/4981/logs"), 1)
        self.assertEqual([n for n, b in gh.posts if "job=4981" in b], ["479"])

    def test_an_exactly_full_final_page_of_green_dispatches_is_green(self) -> None:
        gh = Gh()
        gh.runs[("11", "schedule")] = run_row(101, "success", "2026-12-06T04:37:00Z")
        gh.runs[("12", "workflow_dispatch")] = "\n".join(
            run_row(600 + k, "success", f"2026-12-08T10:{k % 60:02d}:{k // 60:02d}Z", "workflow_dispatch")
            for k in range(100))
        rc, out, _err = advisory(gh, "o/r", "main")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("UNREAD", out)
        self.assertEqual(out.count("GREEN .github/workflows/windows-git-bash.yml run 6"), 100)

    def test_a_second_opener_inside_a_block_refuses_the_issue_and_posts_nothing(self) -> None:
        gh = Gh()
        gh.issues = issue(479, "```flake-signature\ntee: timeout\n  ```flake-signature\n```\n")
        rc, out, _err = advisory(gh, "o/r", "main", "--post")
        self.assertEqual(rc, 1)
        self.assertIn("SIGNATURE REFUSED #479: line 3 of the ```flake-signature block is fence-like", out)
        self.assertEqual(gh.posts, [])

    def test_grep_giving_no_answer_is_unread_never_unmatched_or_refused(self) -> None:
        real = proc.run_tool

        def failing_grep(when: str, rc: int):
            def run(name: str, args: Sequence[str], **kw: object) -> proc.Completed:
                if name == "grep" and args[0] == when and "case test_runner_reaps" in args:
                    return proc.Completed(rc, "", "")
                return real(name, args, **kw)  # pyright: ignore[reportArgumentType]
            return run

        for rc in (127, -9):
            with self.subTest(stage="register", rc=rc), mock.patch.object(advisoryreds.proc, "run_tool", failing_grep("-Eq", rc)):
                gh = Gh()
                code, out, _err = advisory(gh, "o/r", "main", "--post")
                self.assertEqual(code, 3, out)
                self.assertIn("UNREAD the signature register (grep did not answer on #479's EREs)", out)
                self.assertNotIn("SIGNATURE REFUSED", out)
                self.assertNotIn("UNMATCHED", out)
                self.assertEqual(gh.posts, [])
            with self.subTest(stage="match", rc=rc), mock.patch.object(advisoryreds.proc, "run_tool", failing_grep("-E", rc)):
                gh = Gh()
                gh.issues = issue(479, block("case test_runner_reaps")) + "\n" + issue(480, block("tee: timeout"))
                code, out, _err = advisory(gh, "o/r", "main", "--post")
                self.assertEqual(code, 3, out)
                self.assertIn("  UNREAD: grep did not answer on 1 of 2 EREs; the match is incomplete", out)
                # The confirmed sighting still posts; the cancelled job, which matched nothing
                # grep answered, is not called new.
                self.assertEqual([n for n, _b in gh.posts], ["480"])
                self.assertNotIn("UNMATCHED", out)

    def test_only_an_explicit_other_repository_is_refused_before_any_read(self) -> None:
        gh = Gh()
        rc, out, err = advisory(gh, "o/r", "main", "--post", repo="x/y", repo_flag=True)
        self.assertEqual((rc, out, gh.calls), (2, "", []))
        self.assertIn("advisory-reds: o/r names the repository and --repo names x/y, two explicit targets that disagree", err)
        # --repo naming the same one, whatever its case, and a REPO= the argument overrides, read o/r.
        for repo, flag in (("O/R", True), ("x/y", False)):
            with self.subTest(repo=repo, flag=flag):
                gh = Gh()
                rc, out, err = advisory(gh, "o/r", "main", repo=repo, repo_flag=flag)
                self.assertEqual(rc, 1, out + err)
                self.assertGreater(gh.reads("repos/o/r/"), 0)
                self.assertEqual(gh.reads("x/y"), 0)

    def test_usage(self) -> None:
        for args in [(), ("o/r",), ("junk", "main"), ("o/r", "-x"), ("o/r", "main", "--post", "--post"),
                     ("o/r", "main", "--sightings-json", "--post"), ("o/r", "main", "extra")]:
            with self.subTest(args=args):
                rc, _out, err = advisory(Gh(), *args)
                self.assertEqual(rc, 2)
                self.assertIn("advisory-reds", err)


if __name__ == "__main__":
    unittest.main()

"""``pr-review.sh body``, end to end: through ``scripts/py -m ludics.prreview`` and through the shell
script's own ``main``, which execs the Python, with a fake gh BINARY on PATH.

The fixture suite (ship-pr/scripts/test-pr-review-reply.sh) pins the command's behaviour through
the sourced function and the shell bridge; these pin the production path, where no function
exists and gh is whatever is on PATH.
"""

import errno
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from ludics import cli
from ludics.prreview import body

from ludics.tests.fake import Answer, FakeTool

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
PY = os.path.join(ROOT, "scripts", "py")
PR_REVIEW = os.path.join(ROOT, "ship-pr", "scripts", "pr-review.sh")


TEXT = "## Summary\n\n`ticks`, $dollars — and UTF-8.\n"


def stored(body: str | None, url: str = "https://github.com/o/r/pull/7", head: str = "") -> Answer:
    """The PATCH's answer as gh prints it: the pull request as stored, its body the one GitHub
    STORED (ludics#1722), after ``head`` (``--include``'s block)."""
    return Answer(0, head + json.dumps({"number": 7, "body": body, "html_url": url}, ensure_ascii=False) + "\n")


class Body(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-body-test."))
        self.file = os.path.join(self.dir, "body.md")
        with open(self.file, "w", encoding="utf-8") as f:
            f.write(TEXT)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_cmd(self, entry: list[str], *args: str, repo: str = "") -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.update({"REPO": repo, "SHIP_PR_API_ATTEMPTS": "2", "SHIP_PR_API_BACKOFF": "0",
                    "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state")})
        return subprocess.run(
            [*entry, "body", *args], capture_output=True, text=True, env=env, cwd=self.dir,
            check=False,
        )

    def entries(self) -> list[list[str]]:
        return [[PY, "-m", "ludics.prreview"], [PR_REVIEW]]

    def test_the_pr_is_patched_from_the_file_and_its_url_is_stdout(self) -> None:
        for entry in self.entries():
            with self.subTest(entry=entry[0]), FakeTool("gh") as gh:
                # gh's --include prints the status line and the headers first (ludics-lite#612).
                gh.script(stored(TEXT, head="HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n"))
                done = self.run_cmd(entry, "o/r#7", self.file)
                self.assertEqual((done.returncode, done.stdout, done.stderr),
                                 (0, "https://github.com/o/r/pull/7\n", ""))
                calls = gh.calls()
                self.assertEqual(len(calls), 1)
                # gh reads a private snapshot of the checked bytes, never the caller's file, which
                # it would reopen on every attempt; the snapshot is gone when the command ends.
                # `--jq .` keeps gh decoding the answer: an empty 200 stays a decoder failure.
                self.assertEqual(calls[0][:5] + calls[0][6:],
                                 ["api", "-X", "PATCH", "repos/o/r/pulls/7", "-F", "--jq", ".", "--include"])
                self.assertTrue(calls[0][5].startswith("body=@"), calls[0])
                snapshot = calls[0][5].removeprefix("body=@")
                self.assertNotEqual(snapshot, self.file)
                self.assertTrue(os.path.basename(snapshot).startswith("pr-review-body."), snapshot)
                self.assertFalse(os.path.exists(snapshot), "the snapshot outlived the command")

    def test_the_exits_stay_apart(self) -> None:
        cases = (
            (Answer(1, "", "gh: Not Found (HTTP 404)\n"), 1, "was REJECTED, not dropped", 1),
            (Answer(1, "", "gh: HTTP 503: Service Unavailable\n"), 3, "Nothing was changed, so retry", 2),
            # Ambiguous: repeated, since the PATCH sets the body whole, and still 3 once spent.
            # Each open outcome then spends as many attempts on the read that could settle it (#1781).
            (Answer(1, "", "gh: Internal Server Error (HTTP 500)\n"), 3, "repeating the same command is safe", 4),
            # A 504 may have landed too (#708): repeated as the 500 is, never "nothing was changed".
            (Answer(1, "", "gh: HTTP 504: Gateway Timeout\n"), 3, "repeating the same command is safe", 4),
            (Answer(1, "", "unexpected end of JSON input\n"), 3, "GitHub sent no readable answer", 4),
            # The same complaint with the status line --include keeps (ludics-lite#612): a
            # gateway's refusal changed nothing, a 2xx may have landed.
            (Answer(1, "HTTP/2.0 503 Service Unavailable\r\n\r\n", "unexpected end of JSON input\n"),
             3, "Nothing was changed, so retry", 2),
            (Answer(1, "HTTP/2.0 200 OK\r\n\r\n", "unexpected end of JSON input\n"),
             3, "(HTTP 200) -- gh's JSON decoder: GitHub's answer had no readable body", 4),
            (Answer(1, "HTTP/2.0 404 Not Found\r\n\r\n", "unexpected end of JSON input\n"),
             1, "was REJECTED, not dropped", 1),
        )
        for entry in self.entries():
            for answer, rc, says, calls in cases:
                with self.subTest(entry=entry[0], rc=rc, says=says), FakeTool("gh") as gh:
                    gh.script(answer)
                    done = self.run_cmd(entry, "o/r#7", self.file)
                    self.assertEqual(done.returncode, rc, done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(done.stdout, "")
                    self.assertEqual(len(gh.calls()), calls)

    def test_an_unreadable_answer_is_repeated_until_one_lands(self) -> None:
        # The wave of 2026-10-14: GitHub answered the PATCH with no readable body, gh printed only
        # its decoder's complaint, and the edit had not landed. The repeat is what lands it.
        for entry in self.entries():
            with self.subTest(entry=entry[0]), FakeTool("gh") as gh:
                gh.script(Answer(1, "", "unexpected end of JSON input\n"), stored(TEXT))
                done = self.run_cmd(entry, "o/r#7", self.file)
                self.assertEqual((done.returncode, done.stdout), (0, "https://github.com/o/r/pull/7\n"))
                self.assertIn("retrying", done.stderr)
                self.assertEqual(len(gh.calls()), 2)

    def test_a_rejection_after_an_unclear_attempt_stays_ambiguous(self) -> None:
        # The first PATCH may have landed; the 403 answers only the second.
        for entry in self.entries():
            with self.subTest(entry=entry[0]), FakeTool("gh") as gh:
                gh.script(Answer(1, "", "unexpected end of JSON input\n"),
                          Answer(1, "", "gh: Resource not accessible by integration (HTTP 403)\n"))
                done = self.run_cmd(entry, "o/r#7", self.file)
                self.assertEqual(done.returncode, 3, done.stderr)
                self.assertIn("may or may not have landed", done.stderr)
                self.assertNotIn("REJECTED", done.stderr)
                self.assertEqual(len(gh.calls()), 3)

    def test_an_open_outcome_is_settled_by_one_read_of_the_pr(self) -> None:
        # #1781: the PATCH is left open three ways -- every attempt ambiguous, a rejection after an
        # ambiguous attempt, an answer without the stored body -- and each is settled by one GET
        # that shows the file's text (exit 0), and by nothing else (exit 3, as before).
        lost = Answer(1, "", "gh: HTTP 504: Gateway Timeout\n")
        refused = Answer(1, "", "gh: Resource not accessible by integration (HTTP 403)\n")
        opens = ((lost, lost), (lost, refused), (Answer(0, '{"html_url": "u"}\n'),))
        get = ["api", "repos/o/r/pulls/7", "--jq", ".", "--include"]
        reads = (
            (stored(TEXT.rstrip("\n").replace("\n", "\r\n"), head="HTTP/2.0 200 OK\r\n\r\n"), 0, "shows the file's text"),
            (stored("The old body.\n"), 3, "at line 1, column 1: the file has '## Summary', GitHub stored 'The old body.'"),
            (stored(None), 3, "GitHub stored an EMPTY body"),
            (Answer(0, json.dumps({"html_url": "u"}) + "\n"), 3, "did not show the stored body (its answer held none)"),
            (Answer(1, "", "gh: Not Found (HTTP 404)\n"), 3, "did not show the stored body (gh: Not Found (HTTP 404))"),
        )
        for entry in self.entries():
            for patches in opens:
                for read, rc, says in reads:
                    with self.subTest(entry=entry[0], patches=patches, says=says), FakeTool("gh") as gh:
                        gh.script(*patches, read)
                        done = self.run_cmd(entry, "o/r#7", self.file)
                        self.assertEqual(done.returncode, rc, done.stderr)
                        self.assertIn(says, done.stderr)
                        self.assertEqual(done.stdout, "https://github.com/o/r/pull/7\n" if rc == 0 else "")
                        calls = gh.calls()
                        self.assertEqual([c == get for c in calls], [False] * len(patches) + [True])
                        if rc:
                            self.assertIn("may or may not have landed", done.stderr)
                            self.assertIn("repeating the same command is safe", done.stderr)
                            self.assertNotIn("REJECTED", done.stderr)

    def test_invocation_errors_send_nothing(self) -> None:
        blank = os.path.join(self.dir, "blank.md")
        with open(blank, "w", encoding="utf-8") as f:
            f.write(" \n\t\n")
        empty = os.path.join(self.dir, "empty.md")
        with open(empty, "wb"):
            pass
        # Bytes gh would send as U+FFFD: the stored body could never be confirmed as the file's.
        latin1 = os.path.join(self.dir, "latin1.md")
        with open(latin1, "wb") as f:
            f.write("na\u00efve\n".encode("latin-1"))
        # GitHub answers 2xx to a NUL and stores the text without it (#1771's live witness).
        nul = os.path.join(self.dir, "nul.md")
        with open(nul, "wb") as f:
            f.write(b"a\x00b\n")
        cases = (
            ((), "", "got 0 argument(s)"),
            (("o/r#7", "-"), "", "stdin"),
            (("o/r#7", os.path.join(self.dir, "missing")), "", "does not exist"),
            (("o/r#7", self.dir), "", "is not a regular file"),
            (("o/r#7", blank), "", "is empty"),
            (("o/r#7", empty), "", "is empty"),
            (("o/r#7", latin1), "", "is not UTF-8 text"),
            (("o/r#7", nul), "", "holds a NUL byte"),
            (("o/r#7", self.file, "extra"), "", "got 3 argument(s)"),
            (("7", self.file), "", "Pass it as owner/name#7"),
            (("o/r#x", self.file), "o/r", "PR must be a number or owner/name#number"),
        )
        for entry in self.entries():
            for args, repo, says in cases:
                with self.subTest(entry=entry[0], args=args), FakeTool("gh") as gh:
                    done = self.run_cmd(entry, *args, repo=repo)
                    self.assertEqual(done.returncode, 2, done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertNotIn("--body-file", done.stderr)
                    self.assertEqual(gh.calls(), [])

    def test_the_skills_symlink_reaches_the_checkouts_python(self) -> None:
        # How the skills call it: ~/.claude/skills/ship-pr is a symlink to <checkout>/ship-pr.
        skills = os.path.join(self.dir, "skills")
        os.mkdir(skills)
        os.symlink(os.path.join(ROOT, "ship-pr"), os.path.join(skills, "ship-pr"))
        linked = os.path.join(skills, "ship-pr", "scripts", "pr-review.sh")
        with FakeTool("gh") as gh:
            gh.script(stored(TEXT))
            done = self.run_cmd([linked], "o/r#7", self.file)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual(len(gh.calls()), 1)

    def test_the_repo_comes_from_the_argument_before_the_environment(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(stored(TEXT, url="u"))
            done = self.run_cmd([PR_REVIEW], "a/b#8", self.file, repo="o/r")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(gh.calls()[0][3], "repos/a/b/pulls/8")
            done = self.run_cmd([PR_REVIEW, "--repo", "c/d"], "9", self.file)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(gh.calls()[1][3], "repos/c/d/pulls/9")


    def test_the_stored_body_is_read_back_and_a_difference_is_named(self) -> None:
        # ludics#1722: a PATCH that succeeded is not taken on trust. What GitHub says it stored is
        # compared with the file, and a difference is exit 1 -- the fact "the body is the file's"
        # does not hold -- naming where, with nothing on stdout and no second PATCH.
        cases = (
            ("## Summary\n\n`ticks`, $dollars - and UTF-8.\n", "at line 3, column 19",
             "the file has '`ticks`, $dollars — and UTF-8.', GitHub stored '`ticks`, $dollars - and UTF-8.'"),
            ("## Summary\n", "GitHub stored 1 line(s) of the file's 3, without", "'\\n`ticks`, $dollars — and UTF-8.'"),
            (TEXT + "\nCloses #9\n", "GitHub stored 5 line(s), the file has 3: the stored body runs on", "'\\nCloses #9'"),
            (None, "GitHub stored an EMPTY body", "in having none"),
            ("## Summary\r\n\r\n`ticks`,\t$dollars — and UTF-8.", "at line 3, column 9", "'`ticks`,\\t$dollars"),
        )
        for entry in self.entries():
            for kept, where, shows in cases:
                with self.subTest(entry=entry[0], kept=kept), FakeTool("gh") as gh:
                    gh.script(stored(kept))
                    done = self.run_cmd(entry, "o/r#7", self.file)
                    self.assertEqual(done.returncode, 1, done.stderr)
                    self.assertIn("is NOT the file's", done.stderr)
                    self.assertIn(where, done.stderr)
                    self.assertIn(shows, done.stderr)
                    self.assertEqual(done.stdout, "")
                    self.assertEqual(len(gh.calls()), 1)

    def test_line_endings_and_trailing_newlines_are_not_differences(self) -> None:
        for entry in self.entries():
            for kept in (TEXT.rstrip("\n"), TEXT.replace("\n", "\r\n"), TEXT + "\n\n", TEXT.replace("\n", "\r\n") + "\r\n"):
                with self.subTest(entry=entry[0], kept=kept), FakeTool("gh") as gh:
                    gh.script(stored(kept))
                    done = self.run_cmd(entry, "o/r#7", self.file)
                    self.assertEqual((done.returncode, done.stdout, done.stderr),
                                     (0, "https://github.com/o/r/pull/7\n", ""))

    def test_an_answer_without_the_stored_body_confirms_nothing(self) -> None:
        # The PATCH's old shape (the bare url), an object without a url or without a body field
        # (which is not an empty body), and no JSON at all: the edit may well have landed, but
        # nothing says what was stored, so it is not done.
        for entry in self.entries():
            for answer in ("https://github.com/o/r/pull/7\n", json.dumps({"body": TEXT}) + "\n",
                           json.dumps({"html_url": "u"}) + "\n",
                           json.dumps({"html_url": "u", "body": 42}) + "\n", "[]\n"):
                with self.subTest(entry=entry[0], answer=answer), FakeTool("gh") as gh:
                    gh.script(Answer(0, answer))
                    done = self.run_cmd(entry, "o/r#7", self.file)
                    self.assertEqual(done.returncode, 3, done.stderr)
                    self.assertIn("not with the stored body", done.stderr)
                    self.assertIn("repeating the same command is safe", done.stderr)
                    self.assertEqual(done.stdout, "")

    def test_a_closing_keyword_finding_refuses_and_sends_nothing(self) -> None:
        # ludics#390: lukstafi/invargent#439 was closed by a negated mention written through
        # `body`, while merge's warning sat in a backgrounded log. The reading is merge's
        # (closekw.scan); here a finding refuses, exit 1, before any request.
        cases = (
            ("Part of #439.\n\nSo this PR does not close #439.\n", "a NEGATED mention", "#439"),
            ("Then close ahrefs/ocannl#2091 and ahrefs/ocannl#1948.\n", "ONE sentence, 2 issues",
             "ahrefs/ocannl#2091 ahrefs/ocannl#1948"),
            ("The rule:\n\n> Fixes #205\n", "a QUOTED or FENCED line", "#205"),
        )
        for entry in self.entries():
            for text, says, refs in cases:
                with self.subTest(entry=entry[0], text=text), FakeTool("gh") as gh:
                    with open(self.file, "w", encoding="utf-8") as f:
                        f.write(text)
                    done = self.run_cmd(entry, "o/r#7", self.file)
                    self.assertEqual(done.returncode, 1, done.stderr)
                    self.assertIn("was NOT sent", done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertIn(refs, done.stderr)
                    self.assertIn("--allow-close", done.stderr)
                    self.assertEqual(done.stdout, "")
                    self.assertEqual(gh.calls(), [], "a refused body sends nothing")

    def test_allow_close_sends_a_meant_close_and_a_lone_close_needs_no_flag(self) -> None:
        meant = "Fixes #1 and #2, both by the same rename.\n"
        for entry in self.entries():
            # The flag in either place, since a caller adds it last or first.
            for args in (("o/r#7", self.file, "--allow-close"), ("--allow-close", "o/r#7", self.file)):
                with self.subTest(entry=entry[0], args=args), FakeTool("gh") as gh:
                    with open(self.file, "w", encoding="utf-8") as f:
                        f.write(meant)
                    gh.script(stored(meant))
                    done = self.run_cmd(entry, *args)
                    self.assertEqual((done.returncode, done.stderr), (0, ""))
                    self.assertEqual(len(gh.calls()), 1)
                    self.assertTrue(gh.calls()[0][5].startswith("body=@"), "the flag is not sent to gh")
            # The control: a lone `Closes #N` is how a PR closes its own issue, and passes as is.
            with self.subTest(entry=entry[0], lone=True), FakeTool("gh") as gh:
                clean = TEXT + "\nCloses #390\n"
                with open(self.file, "w", encoding="utf-8") as f:
                    f.write(clean)
                gh.script(stored(clean))
                done = self.run_cmd(entry, "o/r#7", self.file)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(len(gh.calls()), 1)


class Snapshot(unittest.TestCase):
    """The snapshot gh reads (see body.py's header), in process: a write that fails once the file
    exists -- a full disk, on the write or on the flush at close -- leaves no copy behind and sends
    nothing."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-body-snapshot."))
        self.tmp = os.path.join(self.dir, "tmp")
        os.mkdir(self.tmp)
        self.file = os.path.join(self.dir, "body.md")
        with open(self.file, "w", encoding="utf-8") as f:
            f.write(TEXT)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_failed_write_removes_the_snapshot_and_sends_nothing(self) -> None:
        real_fdopen = os.fdopen

        class Full:
            def __init__(self, fd: int, mode: str, where: str) -> None:
                self.handle, self.where = real_fdopen(fd, mode), where

            def __enter__(self) -> "Full":
                return self

            def write(self, data: bytes) -> int:
                if self.where == "write":
                    raise OSError(errno.ENOSPC, "No space left on device")
                return self.handle.write(data)

            def __exit__(self, *exc: object) -> None:
                self.handle.close()
                if self.where == "close" and exc[0] is None:
                    raise OSError(errno.ENOSPC, "No space left on device")

        for where in ("write", "close"):
            with self.subTest(where=where):
                session = SimpleNamespace(config=SimpleNamespace(repo="", repo_flag=False),
                                          retry=mock.Mock(side_effect=AssertionError("a PATCH was sent")))

                def full(fd: int, mode: str, where: str = where) -> Full:
                    return Full(fd, mode, where)

                with mock.patch.object(tempfile, "tempdir", self.tmp), \
                        mock.patch.object(body.os, "fdopen", full):
                    with self.assertRaises(cli.Exit) as raised:
                        body.run(cast(Any, session), ["o/r#7", self.file])
                self.assertEqual(raised.exception.rc, 2)
                self.assertIn("No space left on device", raised.exception.message)
                self.assertIn("nothing was sent", raised.exception.message)
                self.assertEqual(os.listdir(self.tmp), [], "the snapshot outlived the refusal")
                session.retry.assert_not_called()


if __name__ == "__main__":
    unittest.main()

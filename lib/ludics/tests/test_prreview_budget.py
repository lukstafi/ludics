"""ludics.prreview.budget: the polling budget's pieces no command line reaches.

ship-pr/scripts/test-pr-review-budget.sh drives the budget through the commands. What is pinned here
is what no command of pr-review.sh can show from outside: the endpoint parse of call shapes the
script never makes itself (a run view whose options precede its id, a job-only view, GH_REPO), the
reap's race, and a write made inside an observer's ceiling (watch's re-request).
"""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
from collections.abc import Sequence
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, proc
from ludics.prreview import budget, checks, core, retry, rounds, runwatch
from ludics.prreview.budget import Budget, Hold, endpoint, pause
from ludics.prreview.core import GhOk, GhSession, GhUnanswered
from ludics.tests.fake import Answer, FakeTool, When

T0 = 1_800_000_000


class FakeClock:
    """Whole seconds; a sleep is recorded and advances the clock."""

    def __init__(self, start: int = T0) -> None:
        self.t = start
        self.slept: list[float] = []

    def now(self) -> int:
        return self.t

    def time(self) -> float:
        return float(self.t)

    def sleep(self, seconds: float, /) -> None:
        self.slept.append(seconds)
        self.t += int(seconds)


class Gh:
    """A gh that records its calls and answers each with the next scripted completion. Its version
    asks GitHub nothing: it is answered and not recorded."""

    def __init__(self, *answers: proc.Completed) -> None:
        self.answers = list(answers) or [proc.Completed(0, "", "")]
        self.calls: list[list[str]] = []

    def __call__(self, name: str, args: Sequence[str]) -> proc.Completed:
        if list(args) == ["--version"]:
            return proc.Completed(0, "gh version 2.46.0 (2025-12-13)\n", "")
        self.calls.append([name, *args])
        return self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]


def headers(status: str, *lines: str, body: str = "{}") -> proc.Completed:
    return proc.Completed(0, "\r\n".join([status, *lines]) + "\r\n\r\n" + body + "\n", "")


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-budget-test."))
        self.clock = FakeClock()
        self.gh = Gh()

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def budget(self, *, env: dict[str, str] | None = None, alive: bool = False) -> Budget:
        return Budget(self.dir, self.clock, env=env or {}, run=self.gh, pid=4242,
                      alive=lambda _pid: alive)

    def plant(self, until: int, ep: str, length: int, name: str = "planted") -> None:
        holds = os.path.join(self.dir, "quota-holds")
        os.makedirs(holds, exist_ok=True)
        with open(os.path.join(holds, f"{until}.{name}"), "w", encoding="utf-8") as f:
            f.write(f"{ep}\t{length}\tits headers\n")


class Endpoint(unittest.TestCase):
    def test_a_run_view_s_option_values_are_not_its_id(self) -> None:
        self.assertEqual(endpoint(["run", "view", "--json", "status", "123", "--repo", "o/r"]),
                         "repos/o/r/actions/runs/123")
        self.assertEqual(endpoint(["run", "view", "-R", "o/r", "--jq", ".status", "--attempt", "2", "-t",
                                   "x", "456"]), "repos/o/r/actions/runs/456")

    def test_a_job_only_view_reads_the_job(self) -> None:
        self.assertEqual(endpoint(["run", "view", "--job", "456", "--repo", "o/r"]),
                         "repos/o/r/actions/jobs/456")
        self.assertEqual(endpoint(["run", "view", "--job=7", "--repo=o/r"]), "repos/o/r/actions/jobs/7")

    def test_gh_repo_names_the_repository_when_no_flag_does(self) -> None:
        self.assertEqual(endpoint(["run", "view", "123"], "o/r"), "repos/o/r/actions/runs/123")
        self.assertEqual(endpoint(["run", "view", "123", "-R", "github.com/a/b"], "o/r"),
                         "repos/a/b/actions/runs/123")

    def test_a_rerun_and_a_cancel_are_probed_on_their_runs_rest_endpoint(self) -> None:
        # ludics#1111: both ride REST, so a GraphQL probe would answer while the quota that
        # refused them is still spent. The flags of each are not read as the id.
        self.assertEqual(endpoint(["run", "rerun", "123", "--failed", "--repo", "o/r"]), "repos/o/r/actions/runs/123")
        self.assertEqual(endpoint(["run", "rerun", "--failed", "-R", "o/r", "123"]), "repos/o/r/actions/runs/123")
        self.assertEqual(endpoint(["run", "cancel", "123", "--repo", "o/r"]), "repos/o/r/actions/runs/123")
        self.assertEqual(endpoint(["run", "rerun", "123", "--failed"]), "", "no repository named: no endpoint")
        self.assertEqual(endpoint(["run", "watch", "123", "--repo", "o/r"]), "graphql", "every other run command")

    def test_an_endpoint_that_cannot_be_told_is_empty(self) -> None:
        self.assertEqual(endpoint(["run", "view", "123"]), "")
        self.assertEqual(endpoint(["api", "-X", "GET"]), "")

    def test_api_and_everything_else(self) -> None:
        self.assertEqual(endpoint(["api", "-H", "Accept: x", "/repos/o/r/pulls/7", "--jq", ".x"]),
                         "repos/o/r/pulls/7")
        self.assertEqual(endpoint(["api", "--paginate", "repos/o/r/issues"]), "repos/o/r/issues")
        self.assertEqual(endpoint(["pr", "merge", "7"]), "graphql")
        self.assertEqual(endpoint(["run", "list"]), "graphql")


class Pause(unittest.TestCase):
    def test_doubling_to_the_cap(self) -> None:
        seq: list[int] = []
        prev: int | None = None
        for _ in range(6):
            prev = pause(60, 600, prev, False)
            seq.append(prev)
        self.assertEqual(seq, [60, 120, 240, 480, 600, 600])
        self.assertEqual(pause(60, 600, 480, True), 60, "a change resets it")
        self.assertEqual(pause(90, 30, 90, False), 90, "a cap under the interval keeps it fixed")


class Classification(unittest.TestCase):
    def test_a_quota_refusal_is_no_answer(self) -> None:
        line = "gh: API rate limit exceeded for user ID 1. (HTTP 403)"
        self.assertTrue(core.quota_failure(line))
        self.assertFalse(core.api_rejection(line))
        self.assertTrue(core.api_rejection("gh: Not Found (HTTP 404)"))
        self.assertTrue(core.quota_failure("GraphQL: API rate limit already exceeded for user ID 1."))
        self.assertTrue(core.quota_failure("You have exceeded a secondary rate limit"))
        self.assertFalse(core.quota_failure("gh: Resource not accessible by integration (HTTP 403)"))

    def test_go_gh_s_bodiless_403_and_429_are_the_quota_s(self) -> None:
        # gh's own commands (`pr merge`), on an error status whose body they could not read
        # (ludics-lite#612): the whole line, and a worded 403 is still the API's answer.
        self.assertTrue(core.quota_failure("HTTP 403 (https://api.github.com/graphql)"))
        self.assertTrue(core.quota_failure("HTTP 429 (https://api.github.com/graphql)"))
        self.assertFalse(core.quota_failure("HTTP 403: 403 Forbidden (https://api.github.com/graphql)"))
        self.assertFalse(core.quota_failure("HTTP 404 (https://api.github.com/graphql)"))
        self.assertFalse(core.quota_failure("failed: HTTP 403 (https://api.github.com/graphql)"))
        self.assertTrue(core.gateway_failure("HTTP 502 (https://api.github.com/graphql)"))


class Probe(Scratch):
    def probe(self, answer: proc.Completed) -> str:
        self.gh = Gh(answer)
        return self.budget().probe("repos/o/r/pulls/7")

    def test_the_answers(self) -> None:
        self.assertEqual(self.probe(headers("HTTP/2.0 429 Too Many", "Retry-After: 30")), f"quota {T0 + 30}")
        self.assertEqual(self.probe(headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0",
                                            f"X-Ratelimit-Reset: {T0 + 900}")), f"quota {T0 + 900}")
        self.assertEqual(self.probe(headers("HTTP/2.0 200 OK", "X-Ratelimit-Remaining: 0",
                                            f"X-Ratelimit-Reset: {T0 + 5}")), f"quota {T0 + 5}")
        self.assertEqual(self.probe(headers("HTTP/2.0 200 OK", body='{"message":"a secondary rate limit"}')),
                         "quota 0")
        self.assertEqual(self.probe(headers("HTTP/2.0 200 OK", "X-Ratelimit-Remaining: 4999")), "ok")
        self.assertEqual(self.probe(headers("HTTP/2.0 404 Not Found")), "down")
        self.assertEqual(self.probe(headers("HTTP/2.0 404 Not Found", "X-Ratelimit-Remaining: 12")), "ok")
        self.assertEqual(self.probe(headers("HTTP/2.0 502 Bad Gateway")), "down")
        self.assertEqual(self.probe(proc.Completed(1, "", "gh: connection refused")), "down")

    def test_it_names_github_com_and_the_endpoint(self) -> None:
        self.probe(headers("HTTP/2.0 200 OK"))
        self.assertEqual(self.gh.calls[0], ["gh", "api", "-i", "--hostname", "github.com", "repos/o/r/pulls/7"])
        self.gh = Gh(headers("HTTP/2.0 200 OK"))
        self.budget().probe("graphql")
        self.assertEqual(self.gh.calls[0][:6], ["gh", "api", "-i", "--hostname", "github.com", "graphql"])


class Holds(Scratch):
    def test_unread_holds_refuse_before_any_call_or_sleep(self) -> None:
        b = self.budget()
        os.symlink("missing", b.holds_dir)
        b.wait_until = T0 + 3600
        why = b.gate("read")
        self.assertIsNotNone(why)
        self.assertIn("cannot read", why or "")
        self.assertEqual((self.gh.calls, self.clock.slept), ([], []))

    def test_unlistable_holds_refuse(self) -> None:
        b = self.budget()
        os.mkdir(b.holds_dir)
        with mock.patch.object(budget.os, "listdir", side_effect=PermissionError(13, "denied")):
            self.assertIsNotNone(b.gate("read"))
        self.assertEqual((self.gh.calls, self.clock.slept), ([], []))

    def test_unread_hold_entry_refuses(self) -> None:
        b = self.budget()
        os.mkdir(b.holds_dir)
        os.symlink("missing", os.path.join(b.holds_dir, f"{T0 + 60}.x"))
        self.assertIsNotNone(b.gate("write"))
        self.assertEqual(self.gh.calls, [])

    def test_missing_child_of_dangling_state_is_unread(self) -> None:
        link = os.path.join(self.dir, "state")
        os.symlink("missing", link)
        b = Budget(link, self.clock, env={}, run=self.gh)
        self.assertIsNotNone(b.gate("read"))
        self.assertEqual(self.gh.calls, [])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO needs POSIX")
    def test_fifo_hold_refuses_without_opening_it(self) -> None:
        b = self.budget()
        os.mkdir(b.holds_dir)
        os.mkfifo(os.path.join(b.holds_dir, f"{T0 + 60}.fifo"))
        with mock.patch("builtins.open", side_effect=AssertionError("FIFO opened: would block")):
            self.assertIsNotNone(b.gate("read"))
        self.assertEqual((self.gh.calls, self.clock.slept), ([], []))

    def test_a_later_refusal_never_shortens_the_hold(self) -> None:
        b = self.budget()
        self.plant(T0 + 3600, "graphql", 3600)
        self.assertTrue(b.hold_set("repos/o/r/pulls/7", f"quota {T0 + 60}"))
        self.assertEqual(b.hold_read(), Hold(T0 + 3600, "graphql", 3600, "its headers"))
        self.assertTrue(b.hold_set("repos/o/r/pulls/7", f"quota {T0 + 5400}"))
        self.assertEqual(b.hold_read(), Hold(T0 + 5400, "repos/o/r/pulls/7", 5400, "its headers"))

    def test_the_backoff_doubles_from_the_last_lift_up_to_an_hour(self) -> None:
        b = self.budget()
        self.assertTrue(b.hold_set("graphql", "down"))
        standing = b.hold_read()
        assert standing is not None
        self.assertEqual((standing.length, standing.src), (60, "the probe got no reading; backing off"))
        self.clock.t = standing.until
        b.hold_lift("graphql", self.clock.t)
        self.assertIsNone(b.hold_read())
        self.assertTrue(b.hold_set("graphql", "ok"))
        again = b.hold_read()
        assert again is not None
        self.assertEqual(again.length, 120)
        self.plant(self.clock.t + 3000, "graphql", 3000, "long")
        self.assertTrue(b.hold_set("graphql", "unprobed"))
        top = b.hold_read()
        assert top is not None
        self.assertEqual(top.length, 3600)

    def test_a_lift_keeps_another_endpoint_and_a_later_entry(self) -> None:
        b = self.budget()
        self.plant(T0 - 5, "graphql", 600, "a")
        self.plant(T0 - 1, "repos/o/r/pulls/7", 600, "b")
        self.plant(T0 + 900, "graphql", 900, "c")
        b.hold_lift("graphql", T0)
        names = sorted(os.listdir(os.path.join(self.dir, "quota-holds")))
        self.assertEqual(names, sorted([f"{T0 + 900}.c", f"{T0 - 1}.b"]))
        with open(os.path.join(self.dir, "quota-last"), encoding="utf-8") as f:
            self.assertEqual(f.read(), f"{T0}\t600\n")

    def test_a_refusal_in_the_lift_doubles_from_the_lifted_hold(self) -> None:
        # ludics-lite#551: the lift removed the last entry before writing quota-last, so a refusal
        # landing in between found neither and held for a minute instead of doubling.
        b = self.budget()
        self.plant(T0 - 1, "graphql", 600)
        landed: list[Hold | None] = []
        real_remove = os.remove

        def remove_then_refuse(path: str) -> None:
            real_remove(path)
            if not landed:
                b.hold_set("repos/o/r/pulls/7", "unprobed")
                landed.append(b.hold_read())

        with mock.patch.object(budget.os, "remove", remove_then_refuse):
            b.hold_lift("graphql", T0)
        self.assertEqual(len(landed), 1)
        refusal = landed[0]
        assert refusal is not None
        self.assertEqual(refusal.length, 1200, "doubled from the hold just lifted")

    def test_quota_hit_says_when_the_hold_cannot_be_recorded(self) -> None:
        with open(os.path.join(self.dir, "quota-holds"), "w", encoding="utf-8"):
            pass
        self.gh = Gh(headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0", f"X-Ratelimit-Reset: {T0 + 60}"))
        why = self.budget().quota_hit(["api", "repos/o/r/pulls/7"])
        assert why is not None
        self.assertIn("SHIP_PR_STATE_DIR", why)
        self.assertIsNone(self.budget().quota_hit(["run", "view", "5"]), "nothing to record is no error")

    def test_an_entry_this_did_not_write_is_no_hold(self) -> None:
        holds = os.path.join(self.dir, "quota-holds")
        os.makedirs(holds)
        with open(os.path.join(holds, f"{T0 + 60}.x"), "w", encoding="utf-8") as f:
            f.write("graphql\tsixty\tits headers\n")
        self.assertIsNone(self.budget().hold_read())


class Locks(Scratch):
    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO needs POSIX")
    def test_fifo_owner_refuses_without_opening_it(self) -> None:
        lock = os.path.join(self.dir, "lock")
        os.mkdir(lock)
        os.mkfifo(os.path.join(lock, "owner"))
        with mock.patch("builtins.open", side_effect=AssertionError("FIFO opened: would block")):
            self.assertEqual(self.budget().lock_take(lock).rc, 2)
        self.assertEqual(self.clock.slept, [])

    def test_unread_owner_never_reaps_or_waits(self) -> None:
        lock = os.path.join(self.dir, "lock")
        os.mkdir(lock)
        os.symlink("missing", os.path.join(lock, "owner"))
        self.assertEqual(self.budget().lock_take(lock).rc, 2)
        self.assertTrue(os.path.islink(os.path.join(lock, "owner")))
        self.assertEqual(self.clock.slept, [])

    def test_reap_restores_an_owner_it_cannot_read(self) -> None:
        lock = os.path.join(self.dir, "lock")
        os.mkdir(lock)
        os.symlink("missing", os.path.join(lock, "owner"))
        self.assertFalse(self.budget().lock_reap(lock, ""))
        self.assertTrue(os.path.islink(os.path.join(lock, "owner")))

    def test_a_reap_keeps_a_lock_retaken_meanwhile(self) -> None:
        lock = os.path.join(self.dir, "lock")
        os.makedirs(lock)
        with open(os.path.join(lock, "owner"), "w", encoding="utf-8") as f:
            f.write(f"77\n{T0}\n")
        b = self.budget()
        b.lock_reap(lock, "999999")
        with open(os.path.join(lock, "owner"), encoding="utf-8") as f:
            self.assertEqual(f.readline(), "77\n", "a lock judged by another owner is put back")
        b.lock_reap(lock, "77")
        self.assertEqual([n for n in os.listdir(self.dir) if "lock" in n], [],
                         "the judged one is removed, nothing left aside")

    def test_a_lock_that_cannot_be_made_is_status_2_at_once(self) -> None:
        with open(os.path.join(self.dir, "a-file"), "w", encoding="utf-8"):
            pass
        self.assertEqual(self.budget().lock_take(os.path.join(self.dir, "a-file", "lock")).rc, 2)
        self.assertEqual(self.clock.slept, [])

    def test_an_owner_that_cannot_be_written_is_status_2_and_no_lock(self) -> None:
        # A lock left ownerless is reaped by the next claimant a second later, while its taker
        # still acts on it: the take fails instead, and gives the directory back.
        lock = os.path.join(self.dir, "lock")
        real_open = open

        def refuse(path: str, *args: object, **kwargs: object) -> object:
            if path == os.path.join(lock, "owner"):
                raise OSError(28, "No space left on device")
            return real_open(path, *args, **kwargs)  # type: ignore[call-overload]
        with mock.patch("builtins.open", refuse):
            self.assertEqual(self.budget().lock_take(lock).rc, 2)
        self.assertFalse(os.path.exists(lock))

    def test_a_live_holder_is_named_and_a_dead_one_replaced(self) -> None:
        lock = os.path.join(self.dir, "lock")
        os.makedirs(lock)
        with open(os.path.join(lock, "owner"), "w", encoding="utf-8") as f:
            f.write(f"77\n{T0 - 5}\n")
        taken = self.budget(alive=True).lock_take(lock)
        self.assertEqual((taken.rc, taken.holder, taken.since), (1, "77", str(T0 - 5)))
        self.assertEqual(self.budget(alive=False).lock_take(lock).rc, 0)
        with open(os.path.join(lock, "owner"), encoding="utf-8") as f:
            self.assertEqual(f.read(), f"4242\n{T0}\n")

    def test_a_lock_names_the_pid_the_shells_kill_reads(self) -> None:
        # Under Git Bash that is the MSYS pid scripts/py noted, not the interpreter's Windows pid.
        lock = os.path.join(self.dir, "lock")
        with mock.patch.object(proc, "_shell_pid", 2380):
            self.assertEqual(Budget(self.dir, self.clock, env={}, run=self.gh).lock_take(lock).rc, 0)
        with open(os.path.join(lock, "owner"), encoding="utf-8") as f:
            self.assertEqual(f.readline(), "2380\n")

    def test_under_git_bash_only_the_shell_reads_a_pid(self) -> None:
        # MSYS numbers its processes apart from Windows: a Windows process of the lock's number is
        # an unrelated one, and os.kill there would terminate it.
        with (
            mock.patch.object(budget.sys, "platform", "win32"),
            mock.patch.object(budget, "_bash_pid_alive", return_value=False) as bash,
            mock.patch.object(budget.os, "kill") as kill,
        ):
            self.assertFalse(budget.pid_alive(str(os.getpid())))
        bash.assert_called_once_with(str(os.getpid()))
        kill.assert_not_called()


class Session(Scratch):
    def session(self, b: Budget) -> GhSession:
        config = core.load_config({"SHIP_PR_API_ATTEMPTS": "4", "SHIP_PR_API_BACKOFF": "5"})
        return GhSession(config, run=self.gh, sleep=self.clock.sleep, budget=b)

    def test_observer_unread_hold_after_quota_is_unknown(self) -> None:
        b = self.budget()
        b.wait_until = T0 + 600
        self.gh = Gh(proc.Completed(1, "", "gh: API rate limit exceeded for user\n"))
        s = self.session(b)
        with (
            mock.patch.object(b, "gate", return_value=None),
            mock.patch.object(b, "quota_hit", return_value=None),
            mock.patch.object(b, "hold_read", side_effect=PermissionError(13, "denied")),
        ):
            self.assertEqual(s.retry("read", ["api", "repos/o/r/pulls/7"]), GhUnanswered())
        self.assertIn("cannot read", s.err_line())
        self.assertTrue(s.quota_stopped())
        self.assertEqual((len(self.gh.calls), self.clock.slept), (1, []))

    def test_a_write_never_waits_a_hold_inside_an_observer(self) -> None:
        # The one write an observer makes is watch's re-request, sent with the window's ceiling set.
        b = self.budget()
        b.wait_until = T0 + 7200
        self.plant(T0 + 600, "repos/o/r/pulls/7", 600)
        s = self.session(b)
        with contextlib.redirect_stderr(io.StringIO()):
            result = s.retry("write", ["api", "-X", "POST", "repos/o/r/issues/7/comments", "-f", "body=x"])
        self.assertEqual(result, GhUnanswered())
        self.assertEqual((self.gh.calls, self.clock.slept), ([], []))
        self.assertIn("quota hold until", s.err_line())
        # A read in the same observer waits it out.
        self.gh.answers = [headers("HTTP/2.0 200 OK", "X-Ratelimit-Remaining: 9"), proc.Completed(0, "sha\n", "")]
        with contextlib.redirect_stderr(io.StringIO()):
            read = s.retry("read", ["api", "repos/o/r/pulls/7", "--jq", ".head.sha"])
        self.assertEqual(read, GhOk("sha"))
        self.assertEqual(self.clock.slept, [600])

    def test_quota_hold_reports_the_ceiling_when_it_precedes_the_reset(self) -> None:
        b = self.budget()
        b.wait_until = T0 + 30
        self.plant(T0 + 600, "repos/o/r/pulls/7", 600)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNotNone(b.gate("read"))
        self.assertIn("no call to GitHub until 08:10:00Z", err.getvalue())
        self.assertIn("next poll at 08:00:30Z (rechecking the shared GitHub quota hold)", err.getvalue())
        self.assertEqual((self.gh.calls, self.clock.slept), ([], [30]))

    def test_a_quota_probe_in_another_process_reports_its_recheck(self) -> None:
        b = self.budget(alive=True)
        self.plant(T0, "repos/o/r/pulls/7", 600)
        os.mkdir(b.probe_lock)
        with open(os.path.join(b.probe_lock, "owner"), "w", encoding="utf-8") as owner:
            owner.write(f"4243\n{T0}\n")
        for remaining, sleeps in ((15, [5, 5, 5]), (1, [1])):
            with self.subTest(remaining=remaining):
                self.clock.t = T0
                self.clock.slept.clear()
                b.wait_until = T0 + remaining
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertIsNotNone(b.gate("read"))
                self.assertEqual((self.gh.calls, self.clock.slept), ([], sleeps))
                lines = err.getvalue().splitlines()
                self.assertEqual(len(lines), 1, lines)
                self.assertEqual(lines[0], f"pr-review.sh: quota hold: next poll at 08:00:{sleeps[0]:02d}Z "
                                 "(another process is probing GitHub, rechecking every 5s)")

    def test_a_hold_waited_out_then_transport_is_not_quota_stopped(self) -> None:
        # ludics-lite#795: the gate reads quota_stopped() to tell a read the budget stopped (3 at
        # once) from transport (read again within the wait). A read refused on quota, whose hold an
        # observer then waits out, and whose later attempts all fail on a 503, is transport.
        fail = proc.Completed(1, "", "gh: HTTP 503\n")
        self.gh = Gh(proc.Completed(1, "", "gh: API rate limit exceeded for user\n"),
                     headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0", f"X-Ratelimit-Reset: {T0 + 300}"),
                     headers("HTTP/2.0 200 OK", "X-Ratelimit-Remaining: 9"),
                     fail, fail, fail, fail)
        b = self.budget()
        b.wait_until = T0 + 7200
        s = self.session(b)
        with contextlib.redirect_stderr(io.StringIO()):
            result = s.retry("read", ["api", "repos/o/r/pulls/7", "--jq", ".head.sha"])
        self.assertEqual(result, GhUnanswered())
        self.assertEqual(len(self.gh.calls), 7, "the refusal, its probe, the lifting probe, four attempts")
        self.assertFalse(s.quota_stopped())
        # The same refusal with no observer's wait to hold it out in is the budget's.
        self.gh = Gh(proc.Completed(1, "", "gh: API rate limit exceeded for user\n"),
                     headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0", f"X-Ratelimit-Reset: {T0 + 300}"))
        s = self.session(self.budget())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(s.retry("read", ["api", "repos/o/r/pulls/8", "--jq", ".head.sha"]), GhUnanswered())
        self.assertTrue(s.quota_stopped())

    def test_an_empty_bodied_403_sets_the_hold_from_the_endpoint_s_headers(self) -> None:
        # ludics-lite#612: a write gh could not read the answer to, whose --include status line
        # says 403, is the quota's: not re-sent, and the hold is the probed endpoint's.
        self.gh = Gh(proc.Completed(1, "HTTP/2.0 403 Forbidden\r\nX-Ratelimit-Remaining: 0\r\n\r\n",
                                    "unexpected end of JSON input\n"),
                     headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0",
                             f"X-Ratelimit-Reset: {T0 + 900}"))
        b = self.budget()
        s = self.session(b)
        with contextlib.redirect_stderr(io.StringIO()):
            result = s.retry("write", ["api", "-X", "POST", "repos/o/r/issues/7/comments", "-f", "body=x"],
                             include=True)
        self.assertEqual(result, GhUnanswered())
        self.assertEqual(len(self.gh.calls), 2, "the write once, then the probe")
        self.assertEqual(self.gh.calls[1], ["gh", "api", "-i", "--hostname", "github.com",
                                            "repos/o/r/issues/7/comments"])
        hold = b.hold_read()
        self.assertIsNotNone(hold)
        assert hold is not None
        self.assertEqual((hold.until, hold.ep), (T0 + 900, "repos/o/r/issues/7/comments"))

    def test_a_merge_s_bodiless_429_sets_the_hold(self) -> None:
        self.gh = Gh(proc.Completed(1, "", "HTTP 429 (https://api.github.com/graphql)\n"),
                     headers("HTTP/2.0 429 Too Many", "Retry-After: 120"))
        b = self.budget()
        s = self.session(b)
        with contextlib.redirect_stderr(io.StringIO()):
            result = s.retry("write", ["pr", "merge", "7", "--repo", "o/r", "--match-head-commit", "abc"])
        self.assertEqual(result, GhUnanswered())
        hold = b.hold_read()
        assert hold is not None
        self.assertEqual((hold.until, hold.ep), (T0 + 120, "graphql"))

    def test_a_forwarded_merge_is_still_gated(self) -> None:
        self.plant(T0 + 600, "graphql", 600)
        s = self.session(self.budget())
        args = ["pr", "merge", "7", "--repo", "o/r", "--squash"]
        self.assertEqual(s.retry_caller("write", args, listed=False, budgeted=True), GhUnanswered())
        self.assertEqual(self.gh.calls, [])
        # A retry caller's call is outside the budget: the hold does not stop it.
        self.assertEqual(s.retry_caller("write", args, listed=False), GhOk(""))
        self.assertEqual(len(self.gh.calls), 1)


class BudgetedRetry(Scratch):
    """``retry --read --budgeted``: a caller's read inside the budget (#1628)."""

    def retry(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        config = core.load_config({"SHIP_PR_API_ATTEMPTS": "4", "SHIP_PR_API_BACKOFF": "5"})
        session = GhSession(config, run=self.gh, sleep=self.clock.sleep, budget=self.budget(env=env))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = retry.run(session, list(args))
            except cli.Exit as stopped:
                return stopped.rc, out.getvalue(), str(stopped)
        return rc, out.getvalue(), err.getvalue()

    def test_a_standing_hold_stops_it_and_stdout_says_why(self) -> None:
        self.plant(T0 + 600, "graphql", 600)
        rc, out, why = self.retry("--read", "--budgeted", "pr", "list", "--repo", "o/r")
        self.assertEqual((rc, self.gh.calls, self.clock.slept), (3, [], []), "no call, no wait")
        self.assertRegex(out, r"\Aretry: held: quota hold until \S+, set when graphql .*; no call was made\n\Z")
        self.assertIn("UNKNOWN", why)
        rc, out, _ = self.retry("--read", "pr", "list", "--repo", "o/r")
        self.assertEqual((rc, out, len(self.gh.calls)), (0, "", 1), "without the flag the hold does not stop it")

    def test_its_quota_refusal_sets_the_hold(self) -> None:
        refused = proc.Completed(1, "", "gh: API rate limit exceeded for user\n")
        self.gh = Gh(refused, headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0", f"X-Ratelimit-Reset: {T0 + 900}"))
        rc, out, _ = self.retry("--read", "--budgeted", "api", "repos/o/r/commits/c7")
        self.assertEqual((rc, out), (3, "retry: held: gh: API rate limit exceeded for user\n"))
        hold = self.budget().hold_read()
        assert hold is not None
        self.assertEqual((hold.until, hold.ep), (T0 + 900, "repos/o/r/commits/c7"))

    def test_an_answer_and_an_outage_read_as_without_the_flag(self) -> None:
        self.gh = Gh(proc.Completed(0, "[]\n", ""))
        self.assertEqual(self.retry("--read", "--budgeted", "pr", "list", "--repo", "o/r")[:2], (0, "[]\n"))
        self.gh = Gh(proc.Completed(1, "", "gh: HTTP 502\n"))
        rc, out, why = self.retry("--read", "--budgeted", "pr", "list", "--repo", "o/r")
        self.assertEqual((rc, out, len(self.gh.calls)), (3, "", 4))
        self.assertIn("did not go through after 4 attempts", why)

    def test_only_a_read_takes_it(self) -> None:
        for args in (["--budgeted", "api", "x/y"], ["--write", "--budgeted", "api", "x/y"],
                     ["--read", "--budgeted", "--budgeted", "api", "x/y"]):
            with self.subTest(args=args):
                rc, _, why = self.retry(*args)
                self.assertEqual((rc, self.gh.calls), (2, []))
                self.assertIn("right after --read", why)

    def test_only_the_listed_forms_join_the_shared_hold(self) -> None:
        """A hold is github.com's, and its endpoint is probed from any directory: a call for another
        server, or one gh completes from the cwd or GH_REPO, would hold every caller on a false end."""
        for args in (["api", "graphql", "--paginate", "-f", "query=q"], ["api", "repos/o/r/commits/c7", "--jq", ".a"],
                     ["pr", "list", "--repo", "o/r", "--state", "open"], ["gh", "api", "graphql"]):
            with self.subTest(args=args):
                self.assertEqual(self.retry("--read", "--budgeted", *args)[0], 0)
        self.gh.calls.clear()
        for args in (["pr", "list"], ["pr", "list", "--state", "open", "--repo", "o/r"], ["pr", "list", "--repo", "ghe/o/r"],
                     ["pr", "list", "--repo", "o/r", "--repo", "ghe/o/r"], ["pr", "list", "--repo", "o/r", "--repo=ghe/o/r"],
                     ["pr", "list", "--repo", "o/r", "-dR", "ghe/o/r"], ["api", "repos/{owner}/{repo}/issues"],
                     ["api", "--hostname", "ghe", "repos/o/r"], ["api", "repos/o/r", "--hostname=ghe"],
                     ["api", "https://ghe/api/v3/repos/o/r"], ["api"], ["pr", "view", "7", "--repo", "o/r"],
                     ["run", "watch", "o/r#7"], ["run", "watch", "7", "-R", "o/r"]):
            with self.subTest(args=args), mock.patch.object(runwatch, "run", return_value=0):  # else it waits
                rc, _, why = self.retry("--read", "--budgeted", *args)
                self.assertEqual((rc, self.gh.calls), (2, []))
                self.assertIn("--budgeted takes", why)
        rc, _, why = self.retry("--read", "--budgeted", "api", "repos/o/r", env={"GH_HOST": "ghe.example.com"})
        self.assertEqual((rc, self.gh.calls), (2, []))
        self.assertIn("GH_HOST names ghe.example.com", why)

    def test_it_is_sent_to_github_com_whatever_server_gh_defaults_to(self) -> None:
        """With no GH_HOST, a gh signed in to one other server sends a call there (#2041), and its
        refusal would hold github.com's callers. A caller's unbudgeted call keeps gh's default."""
        config = core.load_config({})
        environ = {k: v for k, v in os.environ.items() if k != "GH_HOST"}
        with mock.patch.dict(os.environ, environ, clear=True), FakeTool("gh") as gh:
            gh.route((When(env=(("GH_HOST", "github.com"),)), Answer(stdout="github.com\n")),
                     (When(), Answer(stdout="gh's default\n")))
            for words, server in ((["--read", "--budgeted"], "github.com\n"), (["--read"], "gh's default\n")):
                session = GhSession(config, sleep=self.clock.sleep, budget=self.budget())
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(retry.run(session, [*words, "api", "repos/o/r"]), 0)
                self.assertEqual(out.getvalue(), server)


class HeldReadsAreSaid(Scratch):
    """``rounds`` and ``checks`` say a read the budget stopped, above the trailers their readers
    match by place from the end (#1628)."""

    REFUSED = proc.Completed(1, "", "gh: API rate limit exceeded for user\n")

    def session(self) -> GhSession:
        config = core.load_config({"REPO": "o/r", "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0"})
        return GhSession(config, run=self.gh, sleep=self.clock.sleep, budget=self.budget())

    def reset(self) -> proc.Completed:
        return headers("HTTP/2.0 403 Forbidden", "X-Ratelimit-Remaining: 0", f"X-Ratelimit-Reset: {T0 + 900}")

    def test_the_session_keeps_the_first_stop_past_the_hold(self) -> None:
        self.plant(T0 + 600, "graphql", 600)
        self.gh = Gh(headers("HTTP/2.0 200 OK"), proc.Completed(0, "{}\n", ""))
        session = self.session()
        self.assertEqual(session.held(), "")
        self.assertEqual(session.retry("read", ["api", "repos/o/r"]), GhUnanswered())
        why = session.held()
        self.assertRegex(why, r"\Aquota hold until ")
        self.clock.t += 700
        self.assertEqual(session.retry("read", ["api", "repos/o/r"]), GhOk("{}"))
        self.assertEqual((session.quota_stopped(), session.held()), (False, why))

    def test_a_transport_failure_is_no_hold(self) -> None:
        self.gh = Gh(proc.Completed(1, "", "gh: HTTP 502\n"))
        session = self.session()
        self.assertEqual(session.retry("read", ["api", "repos/o/r"]), GhUnanswered())
        self.assertEqual(session.held(), "")

    def test_rounds_says_it_above_its_confirm_line(self) -> None:
        self.gh = Gh(self.REFUSED, self.reset())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rounds.run(self.session(), ["o/r#7"]), 3)
        self.assertEqual(out.getvalue().splitlines()[1:], [
            "rounds: held: gh: API rate limit exceeded for user", "confirms: n=unknown",
            "rounds: n=unknown threshold=6 first=unknown"])

    def test_a_green_build_whose_branch_read_was_held_says_it_above_the_trailer(self) -> None:
        self.gh = Gh(proc.Completed(0, "open\tc7\ttopic\to/r\n", ""), self.REFUSED, self.reset())
        with mock.patch.object(checks, "Gate") as gate_type, contextlib.redirect_stdout(io.StringIO()) as out:
            gate = gate_type.return_value
            gate.advisory_policy.return_value = gate.check.return_value = 0
            gate.verdict, gate.check_sha, gate.orphans = "green", "c7", []
            self.assertEqual(checks.run(self.session(), ["o/r#7"]), 0)
        self.assertEqual(out.getvalue().splitlines()[-2:], [
            "checks: held: gh: API rate limit exceeded for user", "checks: verdict=green branch=unread"])


class Environment(unittest.TestCase):
    def test_the_state_directory(self) -> None:
        self.assertEqual(budget.budget_dir({budget.ENV_BUDGET_DIR: "", "SHIP_PR_STATE_DIR": "/x"}), "")
        self.assertEqual(budget.budget_dir({"SHIP_PR_STATE_DIR": "/x"}), "/x")
        self.assertEqual(budget.budget_dir({"XDG_STATE_HOME": "/s", "HOME": "/h"}), "/s/ship-pr")
        self.assertEqual(budget.budget_dir({"HOME": "/h"}), "/h/.local/state/ship-pr")


if __name__ == "__main__":
    unittest.main()

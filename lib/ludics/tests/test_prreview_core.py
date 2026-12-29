"""ludics.prreview.core: the pr-review.sh prelude, driven through a fake gh on PATH."""

import contextlib
import io
import os
import unittest
from collections.abc import Sequence
from unittest import mock

from ludics import cli, proc, shellquote
from ludics.prreview import core
from ludics.prreview.budget import Budget
from ludics.prreview.core import (
    Config,
    GhArgsRefused,
    GhFailed,
    GhOk,
    GhOutputWithheld,
    GhRefusedOwn,
    GhSession,
    GhUnanswered,
    ListOk,
    ListUnparsed,
    Ref,
)
from ludics.tests.fake import Answer, FakeTool, When

GATEWAY = Answer(1, "", "gh: HTTP 503: No server is currently available to service your request\n")
NOT_FOUND = Answer(1, "", "gh: Not Found (HTTP 404)\n")
SERVER_ERROR = Answer(1, "", "gh: Internal Server Error (HTTP 500)\n")


def config(**overrides: str) -> Config:
    env = {"SHIP_PR_API_ATTEMPTS": "4", "SHIP_PR_API_BACKOFF": "5", "REPO": "o/r"}
    env.update(overrides)
    return core.load_config(env)


class Session:
    """A GhSession whose sleeps are recorded, not slept, and whose warnings are captured."""

    def __init__(self, **overrides: str) -> None:
        self.sleeps: list[float] = []
        self.session = GhSession(config(**overrides), sleep=self.sleeps.append)
        self.stderr = io.StringIO()

    def retry(self, mode: core.Mode, args: Sequence[str], *, include: bool = False) -> core.GhResult:
        with contextlib.redirect_stderr(self.stderr):
            return self.session.retry(mode, args, include=include)


class LoadConfig(unittest.TestCase):
    def test_defaults(self) -> None:
        c = core.load_config({})
        self.assertEqual(
            c, Config("", "chatgpt-codex-connector", 6, 900, 4, 5)
        )

    def test_empty_is_unset_and_off_is_none(self) -> None:
        c = core.load_config({"SHIP_PR_ROUND_THRESHOLD": "off", "SHIP_PR_ROUND_GAP": "",
                              "REPO": "a/b"})
        self.assertEqual((c.round_threshold, c.round_gap, c.repo), (None, 900, "a/b"))
        self.assertEqual(core.load_config({"SHIP_PR_ROUND_THRESHOLD": "0"}).round_threshold, 0)

    def test_a_typo_is_a_usage_error_not_off(self) -> None:
        for name, value, want in (
            ("SHIP_PR_ROUND_THRESHOLD", "12x", "must be a number of rounds or 'off', got '12x'"),
            ("SHIP_PR_ROUND_THRESHOLD", "012", "got '012'"),
            ("SHIP_PR_ROUND_GAP", "true", "must be a nonnegative number of seconds, got 'true'"),
            ("SHIP_PR_API_ATTEMPTS", "x", "SHIP_PR_API_ATTEMPTS must be a whole number"),
            ("SHIP_PR_API_BACKOFF", "-1", "SHIP_PR_API_BACKOFF must be a whole number"),
        ):
            with self.subTest(name=name, value=value):
                with self.assertRaises(cli.Exit) as caught:
                    core.load_config({name: value})
                self.assertEqual(caught.exception.rc, 2)
                self.assertIn(want, caught.exception.message)


class Classification(unittest.TestCase):
    def test_gateway_and_rejection(self) -> None:
        self.assertTrue(core.gateway_failure("gh: HTTP 502: Bad gateway (https://x)"))
        self.assertTrue(core.gateway_failure("503 No server is currently available"))
        self.assertFalse(core.gateway_failure("gh: Internal Server Error (HTTP 500)"))
        # A 504 is no refusal (#708): the backend may have run it, even beside a refusal's marker.
        for timeout in ("gh: HTTP 504: Gateway Timeout", "HTTP 504 (https://api.github.com/graphql)",
                        "non-200 OK status code: 504 Gateway Timeout body: x",
                        "gh: HTTP 504 (HTTP 502)"):
            with self.subTest(timeout=timeout):
                self.assertTrue(core.gateway_timeout(timeout))
                self.assertFalse(core.gateway_failure(timeout))
                self.assertTrue(core.transient_failure(timeout))
        self.assertFalse(core.gateway_timeout("gh: HTTP 503: Service Unavailable"))
        self.assertTrue(core.transient_failure("gh: Gateway Timeout (HTTP 404)"))
        self.assertTrue(core.api_rejection("gh: Not Found (HTTP 404)"))
        self.assertFalse(core.api_rejection("gh: HTTP 4xx"))
        self.assertTrue(core.transient_failure("gh: Internal Server Error (HTTP 500)"))
        self.assertTrue(core.transient_failure("connection reset"))
        self.assertFalse(core.transient_failure("gh: Not Found (HTTP 404)"))
        self.assertTrue(core.transient_failure("gh: Bad gateway (HTTP 404)"))

    def test_graphql_fixed_answers_verbatim(self) -> None:
        # The bodies test-pr-review-retry.sh pins, under both prefixes. The pathed lines (#707) are
        # go-gh's GraphQLError.Error over the `path` of the error document a real `gh api graphql`
        # call printed (gh 2.101.0): `{ viewer { nosuchfield } }` answered ["query","viewer",
        # "nosuchfield"], a named query ["query Q","node","... on User","nosuchfield"], a fragment
        # ["fragment F","nosuchfield"], a mutation ["mutation M","addStar","nosuchfield"]. The
        # node limit's line is `gh pr list --json commits --limit 1000`'s own: its error has no path.
        for line in (
            "GraphQL: By the time this query traverses to the authors connection, it is requesting"
            " up to 1,000,000 possible nodes which exceeds the maximum limit of 500,000.",
            "gh: Field 'nosuchfield' doesn't exist on type 'User'",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User' (query.viewer.nosuchfield)",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User'"
            " (query Q.node.... on User.nosuchfield)",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User' (fragment F.nosuchfield)",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'AddStarPayload'"
            " (mutation M.addStar.nosuchfield)",
            'gh: Expected NAME, actual: (none) ("") at [1, 12]',
            'gh: Expected NAME, actual: STRING ("Bad gateway") at [1, 18]',
        ):
            self.assertTrue(core.graphql_fixed_answer(line), line)
            self.assertFalse(core.graphql_ran_fixed(line), line)
        for line in (
            "gh: proxy: By the time this query traverses to the comments connection, it is"
            " requesting up to 1,000,000 possible nodes which exceeds the maximum limit of 500,000.",
            "Field 'nosuchfield' doesn't exist on type 'User'",
            # A path where gh prints none: under `gh: `, or on a shape whose error carries none.
            "gh: Field 'nosuchfield' doesn't exist on type 'User' (query.viewer.nosuchfield)",
            "GraphQL: By the time this query traverses to the authors connection, it is requesting"
            " up to 1,000,000 possible nodes which exceeds the maximum limit of 500,000. (query)",
            'GraphQL: Expected NAME, actual: (none) ("") at [1, 12] (query)',
            # No path under `GraphQL: `, where every unknown field carries one; a suffix outside
            # the document-path grammar (a response path, an HTTP status, a bare inline fragment).
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User'",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User' (viewer.nosuchfield)",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User' (HTTP 502)",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User' (query.node....nosuchfield)",
            "GraphQL: Field 'nosuchfield' doesn't exist on type 'User' (query.viewer.nosuchfield),"
            " Field 'other' doesn't exist on type 'User' (query.viewer.other)",
            # The page limit ran, so it is the other reader's.
            "gh: Requesting 101 records on the `issues` connection exceeds the `first` limit of"
            " 100 records.",
        ):
            self.assertFalse(core.graphql_fixed_answer(line), line)

    def test_graphql_ran_fixed_verbatim(self) -> None:
        # NOT_FOUND (ludics-lite#663), verbatim from gh 2.101.0: `gh api graphql` prints the bare
        # message, gh's own commands append the error's ` (<path>)`. The page limit (#707): the bare
        # lines are `gh api graphql`'s own, and the pathed ones go-gh's GraphQLError.Error over the
        # document that call printed: `repository { issues(first:101) }` answered ["repository",
        # "issues"], and `pullRequests(first:1) { nodes { comments(first:101) } }` ["repository",
        # "pullRequests","nodes",0,"comments"].
        for line in (
            "gh: Could not resolve to an Issue with the number of 99999.",
            "gh: Could not resolve to a Repository with the name 'lukstafi/no-such-repo-xyz'.",
            "gh: Could not resolve to a node with the global id of 'MDU6SXNzdWUxMjM0NTY3ODk5OTk5'.",
            "gh: Could not resolve to a User with the login of 'no-such-user-xyzzy-1234567'.",
            "GraphQL: Could not resolve to an issue or pull request with the number of 99999."
            " (repository.issue)",
            "GraphQL: Could not resolve to a PullRequest with the number of 99999."
            " (repository.pullRequest)",
            "gh: Requesting 101 records on the `issues` connection exceeds the `first` limit of"
            " 100 records.",
            "gh: Requesting 101 records on the `pullRequests` connection exceeds the `last` limit"
            " of 100 records.",
            "GraphQL: Requesting 101 records on the `issues` connection exceeds the `first` limit"
            " of 100 records. (repository.issues)",
            "GraphQL: Requesting 101 records on the `comments` connection exceeds the `first`"
            " limit of 100 records. (repository.pullRequests.nodes.0.comments)",
        ):
            self.assertTrue(core.graphql_ran_fixed(line), line)
            # Not a validation refusal: the document ran.
            self.assertFalse(core.graphql_fixed_answer(line), line)
        for line in (
            # The path suffix belongs to `GraphQL: ` alone, and is required there.
            "gh: Could not resolve to an Issue with the number of 99999. (repository.issue)",
            "GraphQL: Could not resolve to an Issue with the number of 99999.",
            "gh: Requesting 101 records on the `issues` connection exceeds the `first` limit of"
            " 100 records. (repository.issues)",
            "GraphQL: Requesting 101 records on the `issues` connection exceeds the `first` limit"
            " of 100 records.",
            # A suffix outside the response-path grammar: a status, a document path, an index first.
            "GraphQL: Requesting 101 records on the `issues` connection exceeds the `first` limit"
            " of 100 records. (HTTP 502)",
            "GraphQL: Requesting 101 records on the `issues` connection exceeds the `first` limit"
            " of 100 records. (query Q.repository.issues)",
            "GraphQL: Could not resolve to an Issue with the number of 99999. (0.issue)",
            # Two errors gh joined onto one line; another prefix; no prefix; a reworded tail.
            "GraphQL: Could not resolve to an Issue with the number of 1. (repository.a),"
            " Could not resolve to an Issue with the number of 2. (repository.b)",
            "gh: proxy: Could not resolve to an Issue with the number of 99999.",
            "Could not resolve to an Issue with the number of 99999.",
            "gh: Could not resolve to an Issue with the number of 99999 yet, try again.",
            "gh: Could not resolve to an Issue with the number of 99999. (HTTP 502)",
        ):
            self.assertFalse(core.graphql_ran_fixed(line), line)

    def test_client_refusals_verbatim(self) -> None:
        for line in (
            'Unknown JSON field: "a b"',
            "Specify one or more comma-separated fields for `--json`:",
            "unknown flag: --foo.bar",
            "unknown shorthand flag: '_' in -_",
            "flag needs an argument: 'X' in -X",
            'invalid argument "abc" for "-L, --limit" flag: strconv.ParseInt: parsing "abc"',
            "accepts at most 1 arg(s), received 2",
            "requires at least 2 arg(s), only received 0",
            "bad flag syntax: ---x",
            'unknown command "nosuchcmd" for "gh pr"',
        ):
            self.assertTrue(core.gh_client_refusal(line), line)
        for line in (
            "gh: unknown flag: --x",
            "unknown flag: --a b",
            "flags required when not running interactively",
            "accepts between 1 and 2 arg(s), received 3",
        ):
            self.assertFalse(core.gh_client_refusal(line), line)

    def test_withheld_escapes_is_the_whole_line(self) -> None:
        line = (
            "the response contains terminal escape sequences;"
            " pass --allow-escape-sequences to output it anyway"
        )
        self.assertTrue(core.gh_withheld_escapes(line))
        for near in (f"gh: {line}", f"{line} (HTTP 502)", line[:-1], ""):
            self.assertFalse(core.gh_withheld_escapes(near), near)

    def test_api_only_commands(self) -> None:
        self.assertTrue(core.gh_api_only_command(["api", "x"]))
        self.assertTrue(core.gh_api_only_command(["pr", "view", "1"]))
        self.assertFalse(core.gh_api_only_command(["pr", "merge", "1"]))
        self.assertFalse(core.gh_api_only_command(["discussion", "list"]))
        self.assertFalse(core.gh_api_only_command([]))

    def test_every_api_only_command_is_built_into_the_minimum_gh(self) -> None:
        # gh 2.46.0's own commands, from its `gh help reference`: the groups the list reads, each
        # with every subcommand, and the commands that take none.
        self.assertEqual(core.GH_MINIMUM, (2, 46, 0), "another minimum needs its own reference read here")
        built_in = {
            "api": "", "status": "",
            "cache": "delete list",
            "gist": "clone create delete edit list rename view",
            "gpg-key": "add delete list",
            "issue": "close comment create delete develop edit list lock pin reopen status transfer unlock unpin view",
            "label": "clone create delete edit list",
            "org": "list",
            "pr": "checkout checks close comment create diff edit list lock merge ready reopen review status unlock view",
            "project": "close copy create delete edit field-create field-delete field-list item-add item-archive"
                       " item-create item-delete item-edit item-list link list mark-template unlink view",
            "release": "create delete delete-asset download edit list upload view",
            "repo": "archive clone create delete deploy-key edit fork list rename set-default sync unarchive view",
            "repo deploy-key": "add delete list",
            "ruleset": "check list view",
            "run": "cancel delete download list rerun view watch",
            "search": "code commits issues prs repos",
            "secret": "delete list set",
            "ssh-key": "add delete list",
            "variable": "delete list set",
            "workflow": "disable enable list run view",
        }
        subs = {f"{group} {sub}" for group, names in built_in.items() for sub in names.split()} - built_in.keys()
        self.assertEqual(core.API_ONLY_WHOLE, {name for name, names in built_in.items() if not names})
        self.assertEqual(core.API_ONLY_SUB - subs, set())
        # Built into gh 2.101.0, and on 2.46.0 a name an alias can take.
        for later in ("pr update-branch", "repo autolink", "repo gitignore", "repo license", "repo read-dir",
                      "repo read-file", "release verify", "release verify-asset"):
            self.assertFalse(core.gh_api_only_command(later.split()), later)
        for group in built_in.keys() - core.API_ONLY_WHOLE:
            self.assertFalse(core.gh_api_only_command([*group.split(), "mine"]), f"an alias can be named `{group} mine`")


class Retry(unittest.TestCase):
    def test_success_returns_stdout_as_a_substitution_keeps_it(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(0, "https://x\n\n"))
            s = Session()
            self.assertEqual(s.retry("read", ["api", "x"]), GhOk("https://x"))
            self.assertEqual(s.session.err_line(), "")

    def test_without_a_budget_gh_is_asked_of_github_com_whatever_gh_host_names(self) -> None:
        elsewhere = "ghe.example.com"
        with FakeTool("gh") as gh, mock.patch.dict(os.environ, {"GH_HOST": elsewhere}):
            gh.route((When(env=(("GH_HOST", "github.com"),)), Answer(0, "github.com\n")),
                     (When(env=(("GH_HOST", elsewhere),)), Answer(0, "another server\n")))
            self.assertEqual(Session().retry("read", ["api", "x"]), GhOk("github.com"))
            # With a budget, a caller's own `retry` call, which the budget does not gate, may name
            # another server.
            budget = mock.Mock(spec=Budget)
            session = GhSession(config(), sleep=lambda _s: None, budget=budget)
            self.assertEqual(session.retry_caller("read", ["api", "x"], listed=True), GhOk("another server"))
            budget.require_github.assert_not_called()

    def test_a_gateway_failure_is_retried_with_doubling_backoff_capped_at_20(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(GATEWAY, GATEWAY, GATEWAY, GATEWAY, Answer(0, "ok\n"))
            s = Session(SHIP_PR_API_ATTEMPTS="5")
            self.assertEqual(s.retry("write", ["api", "-X", "POST", "x"]), GhOk("ok"))
            self.assertEqual(len(gh.calls()), 5)
            self.assertEqual(s.sleeps, [5, 10, 20, 20])
            self.assertIn(
                "pr-review.sh: gh api failed (attempt 1/5), retrying in 5s: gh: HTTP 503",
                s.stderr.getvalue(),
            )

    def test_a_gateway_resend_can_revalidate_after_backoff(self) -> None:
        write = ["pr", "merge", "7", "--repo", "o/r"]
        read = ["api", "repos/o/r/commits/main"]
        with FakeTool("gh") as gh:
            gh.script(GATEWAY, SERVER_ERROR, Answer(0, "tip\n"), SERVER_ERROR)
            s = Session()

            def revalidate() -> None:
                self.assertEqual(s.sleeps, [5], "the backoff preceded revalidation")
                self.assertEqual(s.retry("read", read), GhOk("tip"))

            with contextlib.redirect_stderr(s.stderr):
                self.assertEqual(s.session.retry("write", write, before_retry=revalidate), GhFailed())
            self.assertEqual(gh.calls(), [write, read, read, write])
            self.assertEqual(s.session.unclear_attempts(), 1, "only the last write could have landed")

    def test_a_gateway_resend_respects_a_hold_that_starts_during_revalidation(self) -> None:
        write = ["pr", "merge", "7", "--repo", "o/r"]
        budget = mock.Mock(spec=Budget)
        budget.gate.return_value = None
        with FakeTool("gh") as gh:
            gh.script(GATEWAY)
            session = GhSession(config(), sleep=lambda _s: None, budget=budget)

            def revalidate() -> None:
                budget.gate.return_value = "standing quota hold"

            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(session.retry("write", write, before_retry=revalidate), GhUnanswered())
            self.assertEqual(gh.calls(), [write])
            self.assertTrue(session.quota_stopped())

    def test_a_504_repeats_a_read_and_never_a_write(self) -> None:
        # The gateway stopped waiting on a backend that may have finished the POST (#708).
        timeout = Answer(1, "", "gh: HTTP 504: Gateway Timeout\n")
        with FakeTool("gh") as gh:
            gh.script(timeout)
            s = Session()
            self.assertEqual(s.retry("write", ["api", "-X", "POST", "x"]), GhFailed())
            self.assertEqual(len(gh.calls()), 1)
            self.assertFalse(core.api_rejection(s.session.err_line()))
            self.assertEqual(s.session.unclear_attempts(), 1, "it may have landed")
            gh.script(timeout, Answer(0, "ok\n"))
            s = Session()
            self.assertEqual(s.retry("read", ["api", "x"]), GhOk("ok"))
            self.assertEqual(len(gh.calls()), 2)
            self.assertEqual(s.session.unclear_attempts(), 1)

    def test_exhausted_retries_are_unanswered(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(SERVER_ERROR)
            s = Session(SHIP_PR_API_ATTEMPTS="2")
            self.assertEqual(s.retry("read", ["api", "x"]), GhUnanswered())
            self.assertEqual(len(gh.calls()), 2)
            self.assertEqual(s.session.err_line(), "gh: Internal Server Error (HTTP 500)")

    def test_a_4xx_is_the_api_answering_and_is_not_retried(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(NOT_FOUND)
            s = Session()
            self.assertEqual(s.retry("read", ["api", "x"]), GhFailed())
            self.assertEqual(len(gh.calls()), 1)
            self.assertTrue(core.api_rejection(s.session.err_line()))

    def test_a_write_stops_on_an_ambiguous_failure(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(SERVER_ERROR)
            s = Session()
            self.assertEqual(s.retry("write", ["api", "-X", "POST", "x"]), GhFailed())
            self.assertEqual(len(gh.calls()), 1)
            self.assertFalse(core.api_rejection(s.session.err_line()))

    def test_unclear_attempts_count_the_failures_that_leave_landing_open(self) -> None:
        # gh's own line when GitHub's answer has no readable body: no `gh:`, no HTTP status.
        unreadable = Answer(1, "", "unexpected end of JSON input\n")
        patch = ["api", "-X", "PATCH", "x"]
        with FakeTool("gh") as gh:
            # Under the read policy (an idempotent mutation's) every one of them is repeated.
            gh.script(unreadable)
            s = Session(SHIP_PR_API_ATTEMPTS="3")
            self.assertEqual(s.retry("read", patch), GhUnanswered())
            self.assertEqual(len(gh.calls()), 3)
            self.assertEqual(s.session.unclear_attempts(), 3)
            self.assertEqual(s.session.err_line(), "unexpected end of JSON input")
            # A gateway refusal never reached a backend; a 500 may have.
            gh.script(GATEWAY, GATEWAY)
            s = Session(SHIP_PR_API_ATTEMPTS="2")
            self.assertEqual(s.retry("read", patch), GhUnanswered())
            self.assertEqual(s.session.unclear_attempts(), 0)
            gh.script(SERVER_ERROR, GATEWAY)
            self.assertEqual(s.retry("read", patch), GhUnanswered())
            self.assertEqual(s.session.unclear_attempts(), 1)
            # A 4xx is the API answering, and the write policy's stop is counted as what it is.
            gh.script(NOT_FOUND)
            self.assertEqual(s.retry("read", patch), GhFailed())
            self.assertEqual(s.session.unclear_attempts(), 0)
            gh.script(unreadable)
            self.assertEqual(s.retry("write", patch), GhFailed())
            self.assertEqual(s.session.unclear_attempts(), 1)
            # Each call starts the count again.
            gh.script(Answer(0, "ok\n"))
            self.assertEqual(s.retry("write", patch), GhOk("ok"))
            self.assertEqual(s.session.unclear_attempts(), 0)

    def test_a_fixed_graphql_answer_is_not_retried_under_either_policy(self) -> None:
        for mode in ("read", "write"):
            with FakeTool("gh") as gh:
                gh.script(Answer(1, "{}", 'gh: Expected NAME, actual: STRING ("Bad gateway") at [1, 18]\n'))
                s = Session()
                self.assertEqual(s.retry(mode, ["api", "graphql"]), GhFailed())
                self.assertEqual(len(gh.calls()), 1)

    def test_a_graphql_not_found_is_not_retried_under_either_policy(self) -> None:
        # ludics-lite#663: a wave issue that does not exist was read four times over ~35s and
        # reported as the API never answering. The document and the line are gh 2.101.0's own.
        document = (
            '{"data":{"repository":{"issue":null}},"errors":[{"type":"NOT_FOUND",'
            '"path":["repository","issue"],"locations":[{"line":1,"column":50}],'
            '"message":"Could not resolve to an Issue with the number of 99999."}]}'
        )
        for mode in ("read", "write"):
            with FakeTool("gh") as gh:
                gh.script(Answer(1, document, "gh: Could not resolve to an Issue with the number of 99999.\n"))
                s = Session()
                self.assertEqual(s.retry(mode, ["api", "graphql"]), GhFailed())
                self.assertEqual(len(gh.calls()), 1)
                # The document ran, so another field of a mutation may have landed.
                self.assertEqual(s.session.unclear_attempts(), 1)

    def test_a_page_limit_is_not_retried_and_leaves_a_landing_open(self) -> None:
        # #707: the page limit is checked as its connection resolves, after the fields above it
        # did (the document is the real call's), so like a NOT_FOUND it is never re-sent but rules
        # no landing out. The line is gh's own commands' form, with the error's path.
        document = (
            '{"data":{"repository":null},"errors":[{"type":"EXCESSIVE_PAGINATION",'
            '"path":["repository","issues"],"locations":[{"line":1,"column":49}],'
            '"message":"Requesting 101 records on the `issues` connection exceeds the `first`'
            ' limit of 100 records."}]}'
        )
        line = (
            "GraphQL: Requesting 101 records on the `issues` connection exceeds the `first` limit"
            " of 100 records. (repository.issues)\n"
        )
        for mode in ("read", "write"):
            with FakeTool("gh") as gh:
                gh.script(Answer(1, document, line))
                s = Session()
                self.assertEqual(s.retry(mode, ["api", "graphql"]), GhFailed())
                self.assertEqual(len(gh.calls()), 1)
                self.assertEqual(s.session.unclear_attempts(), 1)

    def test_a_later_success_clears_the_error_line(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(NOT_FOUND, Answer(0, ""))
            s = Session()
            s.retry("read", ["api", "x"])
            self.assertNotEqual(s.session.err_line(), "")
            s.retry("read", ["api", "x"])
            self.assertEqual(s.session.err_line(), "")

    def test_gh_refusing_our_own_call_ends_the_command_with_2(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(1, "", "unknown flag: --nosuch\n\nUsage: ...\n"))
            s = Session()
            with self.assertRaises(GhRefusedOwn) as caught:
                s.retry("write", ["api", "--nosuch", "-f", "body=a secret reply", "-F", "x=@f"])
            self.assertEqual(len(gh.calls()), 1)
            end = caught.exception
            self.assertEqual(end.rc, 2)
            self.assertTrue(end.raw)
            self.assertIn(
                "pr-review.sh: the installed gh refused this script's own call, which sent nothing:"
                " gh api --nosuch -f body=... -F x=... -> unknown flag: --nosuch. That is a version"
                " mismatch between pr-review.sh and the installed gh",
                end.message,
            )
            self.assertNotIn("secret", end.message)

    def test_main_prints_an_own_refusal_once_and_exits_2(self) -> None:
        def run(_argv: list[str]) -> int:
            raise GhRefusedOwn("pr-review.sh: the installed gh refused ...")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cli.main_guard(core.PROG, run, [])
        self.assertEqual(rc, 2)
        self.assertEqual(err.getvalue(), "pr-review.sh: the installed gh refused ...\n")

    def test_a_callers_refused_arguments_return_2_when_listed(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(1, "", 'Unknown JSON field: "x"\nAvailable fields:\n'))
            s = Session(SHIP_PR_API_ATTEMPTS="3")
            self.assertEqual(
                s.session.retry_caller("read", ["pr", "view", "1"], listed=True), GhArgsRefused()
            )
            self.assertEqual(len(gh.calls()), 1)
            # Unlisted: the stderr is not read as gh's, so the read policy retries it.
            gh.script(Answer(1, "", 'Unknown JSON field: "x"\n'))
            with contextlib.redirect_stderr(io.StringIO()):
                result = s.session.retry_caller("read", ["ext", "x"], listed=False)
            self.assertEqual(result, GhUnanswered())
            self.assertEqual(len(gh.calls()), 3)


    def test_a_withheld_answer_returns_on_the_first_attempt_when_listed(self) -> None:
        refusal = (
            "the response contains terminal escape sequences;"
            " pass --allow-escape-sequences to output it anyway\n"
        )
        logs = ["api", "repos/o/r/actions/jobs/7/logs"]
        with FakeTool("gh") as gh:
            s = Session(SHIP_PR_API_ATTEMPTS="3")
            for mode in ("read", "write"):
                gh.script(Answer(1, "", refusal))
                self.assertEqual(
                    s.session.retry_caller(mode, logs, listed=True), GhOutputWithheld(), mode
                )
                self.assertEqual(len(gh.calls()), 1, mode)
            # Unlisted: the stderr is not read as gh's, so the read policy retries it.
            gh.script(Answer(1, "", refusal))
            with contextlib.redirect_stderr(io.StringIO()):
                result = s.session.retry_caller("read", ["ext", "x"], listed=False)
            self.assertEqual(result, GhUnanswered())
            self.assertEqual(len(gh.calls()), 3)


def included(status: str, *headers: str, body: str = "") -> str:
    """What ``gh api --include`` prints on stdout: the status line, the headers, a blank line, and
    the body (gh 2.101.0's processResponse, CRLF and all)."""
    return "".join(f"{line}\r\n" for line in (status, *headers)) + "\r\n" + body


EMPTY = "unexpected end of JSON input\n"
POST = ["api", "-X", "POST", "repos/o/r/issues/7/comments", "-f", "body=x", "--jq", ".html_url"]


class UnreadableAnswer(unittest.TestCase):
    """ludics-lite#612: an answer whose body gh could not read, classified by the status line
    ``--include`` keeps."""

    def test_the_decoder_complaints_are_matched_whole(self) -> None:
        for line in (
            "unexpected end of JSON input",
            "invalid character '<' looking for beginning of value",
            "invalid character 'H' looking for beginning of value",
            "invalid character '\\'' after top-level value",
            "invalid character '\\x00' in string literal",
            "invalid character 'r' in literal true (expecting 'u')",
            "invalid character 'x' in \\u hexadecimal character escape",
        ):
            with self.subTest(line=line):
                self.assertTrue(core.gh_unreadable_answer(line))
        for line in (
            "gh: unexpected end of JSON input",
            "unexpected end of JSON input (HTTP 500)",
            "unexpected EOF",
            "invalid character",
            "invalid character '<<' looking for beginning of value",
            "gh: Bad Gateway (HTTP 502)",
        ):
            with self.subTest(line=line):
                self.assertFalse(core.gh_unreadable_answer(line))

    def test_the_header_block_is_read_only_in_gh_s_shape(self) -> None:
        got = core.split_included(included("HTTP/2.0 502 Bad Gateway", "Content-Type: application/json",
                                           "X-Github-Request-Id: AB:CD", body="u\n"))
        self.assertEqual(got, core.Included(502, (("content-type", "application/json"),
                                                  ("x-github-request-id", "AB:CD")), "u\n"))
        self.assertEqual(core.split_included("HTTP/1.1 200 OK\n\n"), core.Included(200, (), ""))
        self.assertEqual(core.split_included("HTTP/2.0 204\r\n\r\n"), core.Included(204, (), ""))
        for stdout in ("", "https://github.com/o/r/pull/7\n", "HTTP/2.0 502 Bad Gateway\r\nA: b\r\n",
                       "HTTP/2.0 5022 x\r\n\r\n", "HTTP/2.0 502\r\nnot a header\r\n\r\n",
                       "x HTTP/2.0 502\r\n\r\n"):
            with self.subTest(stdout=stdout):
                self.assertIsNone(core.split_included(stdout))

    def test_a_success_s_header_block_never_reaches_stdout(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(0, included("HTTP/2.0 201 Created", "X-Ratelimit-Remaining: 9",
                                         body="https://github.com/o/r/pull/7#issuecomment-1\n")))
            s = Session()
            self.assertEqual(s.retry("write", POST, include=True),
                             GhOk("https://github.com/o/r/pull/7#issuecomment-1"))
            self.assertEqual(gh.calls()[0], [*POST, "--include"])
            # A stdout not in that shape is the body whole (a fixture's, or a gh that changed it).
            gh.script(Answer(0, "u\n"))
            self.assertEqual(s.retry("write", POST, include=True), GhOk("u"))

    def test_an_empty_bodied_gateway_refusal_is_re_sent(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(1, included("HTTP/2.0 502 Bad Gateway", "Content-Type: application/json",
                                         "X-Github-Request-Id: AB:CD", "Set-Cookie: no"), EMPTY),
                      Answer(1, included("HTTP/2.0 503 Service Unavailable"), EMPTY),
                      Answer(0, included("HTTP/2.0 201 Created", body="u\n")))
            s = Session()
            self.assertEqual(s.retry("write", POST, include=True), GhOk("u"))
            self.assertEqual(len(gh.calls()), 3)
            self.assertEqual(s.session.unclear_attempts(), 0, "a gateway refusal leaves nothing open")
            note = s.stderr.getvalue()
            self.assertIn("gh api got an answer gh could not read (unexpected end of JSON input): HTTP 502;"
                          " headers: content-type=application/json x-github-request-id=AB:CD\n", note)
            self.assertNotIn("set-cookie", note, "only the evidence headers are named")
            self.assertIn("retrying in 5s: unexpected end of JSON input (HTTP 502)", note)
            self.assertIn("(none of the quota or request headers)", note)
            # Every attempt refused: unanswered, and nothing was posted.
            gh.script(Answer(1, included("HTTP/2.0 503 Service Unavailable"), EMPTY))
            s = Session(SHIP_PR_API_ATTEMPTS="2")
            self.assertEqual(s.retry("write", POST, include=True), GhUnanswered())
            self.assertEqual(s.session.err_line(), "unexpected end of JSON input (HTTP 503)")
            self.assertEqual(s.session.recovered_status(), 503)

    def test_a_2xx_a_500_or_a_504_stays_ambiguous_and_is_never_re_sent(self) -> None:
        for status in ("HTTP/2.0 200 OK", "HTTP/2.0 201 Created", "HTTP/2.0 500 Internal Server Error",
                       "HTTP/2.0 504 Gateway Timeout"):
            with self.subTest(status=status), FakeTool("gh") as gh:
                gh.script(Answer(1, included(status), EMPTY))
                s = Session()
                self.assertEqual(s.retry("write", POST, include=True), GhFailed())
                self.assertEqual(len(gh.calls()), 1)
                self.assertFalse(core.api_rejection(s.session.err_line()))
                self.assertFalse(core.gateway_failure(s.session.err_line()))
                self.assertEqual(s.session.unclear_attempts(), 1)

    def test_an_empty_bodied_4xx_is_the_api_answering(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(1, included("HTTP/2.0 422 Unprocessable Entity"), EMPTY))
            s = Session()
            self.assertEqual(s.retry("write", POST, include=True), GhFailed())
            self.assertTrue(core.api_rejection(s.session.err_line()))
            self.assertEqual(s.session.unclear_attempts(), 0)

    def test_an_empty_bodied_403_or_429_is_the_quota_s(self) -> None:
        for status in ("HTTP/2.0 403 Forbidden", "HTTP/2.0 429 Too Many Requests"):
            for mode in ("read", "write"):
                with self.subTest(status=status, mode=mode), FakeTool("gh") as gh:
                    gh.script(Answer(1, included(status, "Retry-After: 60"), EMPTY))
                    s = Session()
                    self.assertEqual(s.retry(mode, POST, include=True), GhUnanswered())
                    self.assertEqual(len(gh.calls()), 1, "not retried on the backoff")
                    self.assertIn("retry-after=60", s.stderr.getvalue())

    def test_gh_s_own_line_is_the_classification_when_it_read_the_answer(self) -> None:
        # The status line is read only behind a decoder complaint: gh's own words win otherwise.
        with FakeTool("gh") as gh:
            gh.script(Answer(1, included("HTTP/2.0 502 Bad Gateway", body='{"message":"Not Found"}'),
                             "gh: Not Found (HTTP 404)\n"))
            s = Session()
            self.assertEqual(s.retry("write", POST, include=True), GhFailed())
            self.assertEqual(s.session.err_line(), "gh: Not Found (HTTP 404)")
            self.assertIsNone(s.session.recovered_status())
            self.assertEqual(s.stderr.getvalue(), "")

    def test_without_include_or_a_header_block_the_status_stays_unknown(self) -> None:
        with FakeTool("gh") as gh:
            # No --include: stdout is not read as headers, whatever it holds.
            gh.script(Answer(1, included("HTTP/2.0 502 Bad Gateway"), EMPTY))
            s = Session()
            self.assertEqual(s.retry("write", POST), GhFailed())
            self.assertEqual(gh.calls()[0], POST)
            self.assertEqual(s.session.err_line(), "unexpected end of JSON input")
            # --include, but no header block: the classification a call without it had.
            gh.script(Answer(1, "", EMPTY))
            self.assertEqual(s.retry("write", POST, include=True), GhFailed())
            self.assertEqual(s.session.err_line(), "unexpected end of JSON input")
            self.assertIsNone(s.session.recovered_status())
            self.assertEqual(s.session.unclear_attempts(), 1)


class ShellQuote(unittest.TestCase):
    def test_like_printf_q(self) -> None:
        for word, want in (
            ("", "''"),
            ("plain-word_1.2/x:y=z@%", "plain-word_1.2/x:y=z@%"),
            ("a b", "a\\ b"),
            ("x,y", "x\\,y"),
            ("#c", "\\#c"),
            ("d#", "d#"),
            ("e\nf", "$'e\\nf'"),
            ("$(x)'\"", "\\$\\(x\\)\\'\\\""),
        ):
            self.assertEqual(core.shell_quote(word), want, word)

    def test_a_tilde_a_shell_would_expand_is_escaped_whichever_bash_answers(self) -> None:
        for word, want in (
            ("~", "\\~"), ("~/x", "\\~/x"), ("~~", "\\~~"), ("a=~/x", "a=\\~/x"), ("--f=~/x y", "--f=\\~/x\\ y"),
            ("a:~/x:~/y", "a:\\~/x:\\~/y"),
            # Nowhere else, as bash 5 has it.
            ("a~", "a~"), ("a ~b", "a\\ ~b"), ("#~", "\\#~"), ("=\\~", "=\\\\~"), ("~/a\nb", "$'~/a\\nb'"),
        ):
            self.assertEqual(core.shell_quote(word), want, word)
        # A non-ASCII word is quoted by the bash that runs: 3.2 leaves the tilde bare, 5 escapes it.
        for said, want in (("~/é=~", "\\~/é=\\~"), ("\\~/é=\\~", "\\~/é=\\~"), ("$'~/\\303\\251=~'", "$'~/\\303\\251=~'")):
            with mock.patch.object(shellquote, "_bash_printf_q", return_value=said):
                self.assertEqual(core.shell_quote("~/é=~"), want, said)

    def test_non_ascii_is_bash_s_own_under_every_locale(self) -> None:
        # printf %q of non-ASCII depends on the locale and the C library: under a UTF-8 locale
        # macOS's bash leaves "naïve" alone, which a fixed $'...' table quoted (#403 review).
        words = ("docs/naïve.md", "a b/ï.md", "#ï", "x$y€", "tab\tï", "é'q", "é")
        saved = os.environ.get("LC_ALL")
        try:
            for locale in ("C", "en_US.UTF-8", "C.UTF-8"):
                os.environ["LC_ALL"] = locale
                for word in words:
                    want = proc.run_tool("bash", ["-c", 'printf %q "$1"', "bash", word]).stdout
                    self.assertEqual(core.shell_quote(word), want, f"{locale}: {word}")
        finally:
            if saved is None:
                os.environ.pop("LC_ALL", None)
            else:
                os.environ["LC_ALL"] = saved


class Refs(unittest.TestCase):
    def test_parse_ref_accepts_exactly_two_shapes(self) -> None:
        self.assertEqual(core.parse_ref("7"), Ref("", "7"))
        self.assertEqual(core.parse_ref("007"), Ref("", "007"))
        self.assertEqual(core.parse_ref("o.x/r-y_z#12"), Ref("o.x/r-y_z", "12"))
        for bad in ("", "#7", "o/r#", "o/r#7#8", "junk#123", "a/b/c#1", "/r#1", "o/#1",
                    "o r/x#1", "7a", "o/r#-1", "o/r#١"):
            self.assertIsNone(core.parse_ref(bad), bad)

    def test_repositories_disagree_case_blind_and_only_when_both_are_named(self) -> None:
        for named, other, want in (("a/b", "x/y", True), ("a/b", "a/b", False), ("a/B", "A/b", False),
                                   ("", "x/y", False), ("a/b", "", False), ("", "", False)):
            self.assertIs(core.repos_disagree(named, other), want, (named, other))

    def test_pr_arg_takes_the_repo_from_the_argument_first(self) -> None:
        self.assertEqual(core.pr_arg("a/b#7", "o/r"), core.PrTarget("a/b", "7"))
        self.assertEqual(core.pr_arg("7", "o/r"), core.PrTarget("o/r", "7"))

    def test_a_bare_number_with_no_repo_is_refused(self) -> None:
        with self.assertRaises(cli.Exit) as caught:
            core.pr_arg("7", "")
        self.assertEqual(caught.exception.rc, 2)
        self.assertIn("Pass it as owner/name#7 (or --repo owner/name", caught.exception.message)
        with self.assertRaises(cli.Exit) as caught:
            core.pr_arg("o/r#x", "o/r")
        self.assertEqual(caught.exception.message, "PR must be a number or owner/name#number, got 'o/r#x'")

    def test_pr_arg_with_a_session_reads_nothing_when_a_repo_is_named(self) -> None:
        calls: list[tuple[str, list[str]]] = []

        def run(name: str, args: Sequence[str]) -> proc.Completed:
            calls.append((name, list(args)))
            return proc.Completed(1, "", "unexpected")

        session = GhSession(config(), run=run, sleep=lambda _s: None)
        self.assertEqual(core.pr_arg("a/b#7", "", session), core.PrTarget("a/b", "7"))
        self.assertEqual(core.pr_arg("7", "o/r", session), core.PrTarget("o/r", "7"))
        self.assertEqual(calls, [])


class CheckoutPr(unittest.TestCase):
    """#863: a bare number resolves to the checkout's own PR, whose head is the checked-out
    branch, or is refused naming the qualified form, with nothing written."""

    def setUp(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.branch = proc.Completed(0, "claude/w-863\n", "")
        self.view = proc.Completed(0, "o/r\n", "")
        self.pulls = proc.Completed(0, "claude/w-863\no/r\no/r\n", "")

    def run_tool(self, name: str, args: Sequence[str]) -> proc.Completed:
        self.calls.append((name, list(args)))
        if name == "git":
            return self.branch if args[0] == "symbolic-ref" else proc.Completed(1, "", "no remote")
        if list(args[:2]) == ["repo", "view"]:
            return self.view
        if args[0] == "api":
            return self.pulls
        raise AssertionError(f"unexpected call {name} {args}")

    def resolve(self, arg: str = "7") -> tuple[core.PrTarget | None, cli.Exit | None, str]:
        session = GhSession(config(REPO="", SHIP_PR_API_ATTEMPTS="2"), run=self.run_tool,
                            sleep=lambda _s: None)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                return core.pr_arg(arg, session.config.repo, session), None, err.getvalue()
            except cli.Exit as end:
                return None, end, err.getvalue()

    def api_calls(self) -> list[list[str]]:
        return [args for name, args in self.calls if name == "gh" and args[0] == "api"]

    def test_the_checkouts_own_pr_resolves_and_says_so(self) -> None:
        got, end, err = self.resolve()
        self.assertIsNone(end)
        self.assertEqual(got, core.PrTarget("o/r", "7"))
        self.assertIn("PR 7 is o/r#7, the PR whose head is this checkout's branch claude/w-863", err)
        self.assertEqual(self.api_calls()[0][:2], ["api", "repos/o/r/pulls/7"])

    def test_a_renamed_repository_resolves_to_the_name_the_api_gives(self) -> None:
        self.view = proc.Completed(0, "o/old\n", "")
        self.pulls = proc.Completed(0, "claude/w-863\no/new\no/new\n", "")
        got, end, _err = self.resolve()
        self.assertIsNone(end)
        self.assertEqual(got, core.PrTarget("o/new", "7"))

    def test_no_branch_is_refused_before_any_github_read(self) -> None:
        self.branch = proc.Completed(128, "", "fatal: not a git repository")
        got, end, _err = self.resolve()
        self.assertIsNone(got)
        assert end is not None
        self.assertEqual(end.rc, 2)
        self.assertIn("not a checkout on a branch", end.message)
        self.assertIn("Pass it as owner/name#7 (or --repo", end.message)
        self.assertEqual([n for n, _a in self.calls], ["git"])

    def test_a_checkout_with_no_github_repository_is_refused(self) -> None:
        self.view = proc.Completed(1, "", "none")
        got, end, _err = self.resolve()
        self.assertIsNone(got)
        assert end is not None
        self.assertEqual(end.rc, 2)
        self.assertIn("names no GitHub repository", end.message)
        self.assertEqual(self.api_calls(), [])

    def test_another_branchs_pr_is_refused_with_nothing_written(self) -> None:
        # The #92 collision: the checkout's repository HAS a PR 7, and the read says so. What it
        # also says is whose branch PR 7 is, and that is the claim that can fail.
        self.pulls = proc.Completed(0, "someone-else\no/r\no/r\n", "")
        got, end, _err = self.resolve()
        self.assertIsNone(got)
        assert end is not None
        self.assertEqual(end.rc, 2)
        self.assertIn("o/r#7's head is someone-else, not this checkout's branch claude/w-863", end.message)
        self.assertIn("owner/name#7", end.message)
        self.assertEqual(len(self.api_calls()), 1)
        self.assertNotIn("-X", self.api_calls()[0])

    def test_a_fork_pr_is_refused_even_on_a_matching_branch_name(self) -> None:
        self.pulls = proc.Completed(0, "claude/w-863\nfork/r\no/r\n", "")
        got, end, _err = self.resolve()
        self.assertIsNone(got)
        assert end is not None
        self.assertEqual(end.rc, 2)
        self.assertIn("its head is in fork/r", end.message)
        self.pulls = proc.Completed(0, "claude/w-863\n\no/r\n", "")
        _got, end, _err = self.resolve()
        assert end is not None
        self.assertIn("a deleted repository", end.message)

    def test_no_such_pr_is_refused_and_no_answer_is_exit_3(self) -> None:
        self.pulls = proc.Completed(1, "", "gh: Not Found (HTTP 404)\n")
        _got, end, _err = self.resolve()
        assert end is not None
        self.assertEqual(end.rc, 2)
        self.assertIn("answered no PR 7", end.message)
        self.pulls = proc.Completed(1, "", "gh: HTTP 503: No server is currently available\n")
        _got, end, _err = self.resolve()
        assert end is not None
        self.assertEqual(end.rc, 3)
        self.assertIn("never got an answer", end.message)

    def test_a_malformed_argument_is_still_refused_first(self) -> None:
        _got, end, _err = self.resolve("7x")
        assert end is not None
        self.assertEqual(end.message, "PR must be a number or owner/name#number, got '7x'")
        self.assertEqual(self.calls, [])


class RepoFromCwd(unittest.TestCase):
    def test_repo_from_cwd(self) -> None:
        def runner(gh: proc.Completed, git: proc.Completed):
            def run(name: str, args: Sequence[str]) -> proc.Completed:
                return gh if name == "gh" else git
            return run

        ok = proc.Completed(0, "", "")
        failed = proc.Completed(1, "", "boom")
        self.assertEqual(core.repo_from_cwd(runner(proc.Completed(0, "a/b\n", ""), failed)), "a/b")
        for url in (
            "https://github.com/o/r.git",
            "https://github.com/o/r",
            "https://github.com/o/r/",
            "https://GitHub.com:443/o/r.git",
            "https://user:token@github.com/o/r.git",
            "ssh://git@github.com/o/r.git",
            "ssh://github.com:22/o/r",
            "git@github.com:o/r.git",
            "git@github.com:o/r",
            "org-1@GITHUB.COM:/o/r.git",
            "github.com:o/r.git",
        ):
            with self.subTest(url=url), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(core.repo_from_cwd(runner(failed, proc.Completed(0, url + "\n", ""))), "o/r")
                self.assertEqual(err.getvalue(), "")
        self.assertEqual(
            core.repo_from_cwd(runner(failed, proc.Completed(0, "git@github.com:o-1/r.git.x_y.git\n", ""))),
            "o-1/r.git.x_y")

        for url in (
            # Another server's, whatever its URL holds.
            "https://gitlab.com/o/r.git",
            "https://notgithub.com/o/r.git",
            "https://mirror.example.com/github.com/o/r.git",
            "https://github.com.example.com/o/r.git",
            "https://github.com@example.com/o/r.git",
            "https://example.com\\@github.com/o/r.git",
            "https://example.com?@github.com/o/r.git",
            "https://token@example.com/github.com/o/r.git",
            "ssh://git@example.com/github.com/o/r.git",
            "git@notgithub.com:o/r.git",
            "https://g\u0131thub.com/o/r.git",
            "git@g\u0131thub.com:o/r.git",
            "ssh://example.com%2Fuser@github.com/o/r.git",
            "ssh://[example.com]@github.com/o/r.git",
            "[example.com]@github.com:o/r.git",
            "git@example.com:github.com/o/r.git",
            "/srv/mirrors/github.com/o/r.git",
            # Forms that are not read.
            "work:o/r.git",
            "git@github.com-work:o/r.git",
            "ssh://git@ssh.github.com:443/o/r.git",
            "ssh://git@github.com:2222/o/r.git",
            "https://github.com:8443/o/r.git",
            "https://www.github.com/o/r.git",
            "http://github.com/o/r.git",
            "git://github.com/o/r.git",
            # github.com, and no repository.
            "https://github.com/o",
            "https://github.com/o/r/tree",
            "https://github.com//r",
            "git@github.com:r.git",
            "",
        ):
            with self.subTest(url=url), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertIsNone(core.repo_from_cwd(runner(failed, proc.Completed(0, url + "\n", ""))))
                self.assertIn("--repo owner/name", err.getvalue())
                self.assertNotIn("token", err.getvalue())
        self.assertIsNone(core.repo_from_cwd(runner(ok, failed)))

    def test_gh_is_asked_of_github_com_whatever_server_it_defaults_to(self) -> None:
        """The name is then read on github.com, so gh's other default server must not give it."""
        environ = {k: v for k, v in os.environ.items() if k != "GH_HOST"}
        with mock.patch.dict(os.environ, environ, clear=True), FakeTool("gh") as gh:
            gh.route((When(env=(("GH_HOST", "github.com"),)), Answer(0, "o/r\n")),
                     (When(), Answer(0, "elsewhere/r\n")))
            self.assertEqual(core.repo_from_cwd(), "o/r", "base's call")
            session = GhSession(config(), budget=mock.Mock(spec=Budget))
            self.assertEqual(core.repo_from_cwd(session.tool), "o/r", "a bare PR number's call")


class Feeds(unittest.TestCase):
    def test_api_list_splices_every_pages_array(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(0, '[{"id":1},{"id":2}]\n[{"id":3}][]\n'))
            s = Session()
            got = core.api_list(s.session, "issues/7/comments?per_page=100", "o/r")
            self.assertEqual(got, ListOk([{"id": 1}, {"id": 2}, {"id": 3}]))
            self.assertEqual(gh.calls(), [["api", "--paginate", "repos/o/r/issues/7/comments?per_page=100"]])

    def test_a_page_that_is_no_array_is_never_a_short_feed(self) -> None:
        """#2104: the items of that page would read as absent."""
        for raw in ('[{"id":1}]\n{"message":"x"}\n[{"id":3}]\n', '{"message":"x"}', "null", '[{"id":1}] "x"'):
            with self.subTest(raw=raw), FakeTool("gh") as gh:
                gh.script(Answer(0, raw))
                self.assertEqual(core.api_list(Session().session, "x", "o/r"), ListUnparsed())

    def test_a_failed_read_is_never_an_empty_feed(self) -> None:
        with FakeTool("gh") as gh:
            gh.script(Answer(0, "<html>oops</html>"))
            self.assertEqual(core.api_list(Session().session, "x", "o/r"), ListUnparsed())
            gh.script(NOT_FOUND)
            self.assertEqual(core.api_list(Session().session, "x", "o/r"), GhFailed())
            gh.script(Answer(0, ""))
            self.assertEqual(core.api_list(Session().session, "x", "o/r"), ListOk([]))

    def test_mark_of_reads_one_feeds_watermark(self) -> None:
        self.assertEqual(core.mark_of("10,20,30", 2), 20)
        self.assertEqual(core.mark_of("10,20,30", 4), 0)
        self.assertEqual(core.mark_of("10,x,30", 2), 0)
        self.assertEqual(core.mark_of("", 1), 0)
        # cut -d, prints a line with no comma whole, for any field.
        self.assertEqual(core.mark_of("55", 3), 55)


if __name__ == "__main__":
    unittest.main()

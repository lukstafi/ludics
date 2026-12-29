"""The fixture shared by the suites that run ``pr-review.sh`` end to end: test_prreview_merge.py,
test_prreview_mergeholds.py and test_prreview_mergeline.py.

``MergeCase`` runs a command through ``scripts/py -m ludics.prreview`` and through the shell script,
with a gh BINARY on PATH that answers by route (tests/fake.py's ``When``); ``GREEN`` is the routes of
one green, clean merge. It holds no tests of its own. It is a module of its own so that the suites
fall in different shards of CI's python-unit job (#2160).
"""

import json
import os
import shutil
import subprocess
import sys
import unittest
from collections.abc import Sequence
from pathlib import Path

from ludics.tests.fake import Answer, FakeTool, When

LIB = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ROOT = os.path.dirname(LIB)
PY = os.path.join(ROOT, "scripts", "py")
PR_REVIEW = os.path.join(ROOT, "ship-pr", "scripts", "pr-review.sh")

COMPARE = json.dumps({"behind_by": 0, "ahead_by": 1, "merge_base_commit": {"sha": "mb"}, "files": []})
THREADS = json.dumps({"totalCount": 0, "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []})

# A route's matcher: a ``When``, or text needles (``When(text=...)``) that all appear in the call.
Route = tuple[When | list[str], int, str, str]
# The merge call itself, by argv prefix: a read whose arguments merely hold the substrings "pr"
# and "merge" (the merge-build config's path, .github/ship-pr-merge-build) never matches it.
MERGE = When(prefix=("pr", "merge"))

# The reads of one green, clean merge, most specific first (the first route that holds for the
# call answers it): the output each would have printed after its --jq.
GREEN: list[Route] = [
    (MERGE, 0, "", ""),
    # The branch-tip read (branchtip.py, #960): the PR, then the refs API on its head repository.
    ([".state // ", ".head.repo.full_name"], 0, "open\theadsha\ttopic\to/r\n", ""),
    (["repos/o/r/git/ref/heads/topic"], 0, "headsha\n", ""),
    # A --wait's conflict preflight (ludics-lite#729), before the drift read its projection shares
    # a field with.
    (["\\(.mergeable)"], 0, "true\tclean\tmain\n", ""),
    (["mergeable_state"], 0, "main\theadsha\tclean\n", ""),
    (["merged=\\(.merged)"], 0, "merged=true state=closed\theadsha\n", ""),
    ([".updated_at"], 0, "headsha\t2026-09-01T00:00:00Z\tbasesha\ttopic\to/r\t-\n", ""),
    (['.base.ref // ""'], 0, "main\n", ""),
    ([".default_branch"], 0, "main\n", ""),
    ([".body"], 0, "Nothing to close.\n", ""),
    ([".commits|tostring"], 0, "1\theadsha\n", ""),
    (["pulls/7/commits"], 0, "headsha\tA commit.\n", ""),
    # No merge-build config: a --wait from a directory that is no clone of o/r reads it (#944).
    (["ship-pr-merge-build"], 1, "", "gh: Not Found (HTTP 404)\n"),
    (["ship-pr-merge-turns"], 1, "", "gh: Not Found (HTTP 404)\n"),
    (["ship-pr-advisory-checks"], 1, "", "gh: Not Found (HTTP 404)\n"),
    (["contents/.github"], 0, "1\nworkflows\n", ""),
    (["check-runs"], 0, "ci\tsuccess\thttps://u\t1\n", ""),
    (["actions/runs?head_sha=headsha"], 0, "2026-09-01T00:00:00Z\t100\t1\tpull_request\tci\tcompleted\tsuccess\t1\n", ""),
    (["(.head.sha", "(.base.sha", "(.head.ref"], 0, "headsha\tbasesha\ttopic\n", ""),
    (["commits/main"], 0, "tipsha\n", ""),
    (["compare/"], 0, COMPARE + "\n", ""),
    (["reviewThreads"], 0, THREADS + "\n", ""),
    # The review checkpoint's posts (checkpoint.py, #1242): none.
    (["issues/7/comments?per_page=100"], 0, "[]\n", ""),
]


class MergeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeTool("gh")
        self.gh.route()  # until a test routes, every call is refused
        self.dir = self.gh.dir

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def route(self, routes: Sequence[Route]) -> None:
        self.gh.route(*((w if isinstance(w, When) else When(text=tuple(w)), Answer(rc, out, err))
                        for w, rc, out, err in routes))

    def calls(self) -> list[list[str]]:
        return self.gh.calls()

    def run_cmd(self, entry: list[str], *args: str, cwd: str | None = None, **env: str) -> subprocess.CompletedProcess[str]:
        # No fleet unless a case names one: merge's MEASUREMENT INPUTS read no developer's registry.
        environ = {k: v for k, v in os.environ.items() if not k.startswith(("SHIP_PR_", "LUDICS_", "FLEET_"))}
        environ.update({"PATH": self.dir + os.pathsep + os.environ.get("PATH", ""), "REPO": "",
                        "FLEET_LOCAL_BOX": "not-a-fleet-box",
                        "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0",
                        "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state"), **env})
        return subprocess.run([*entry, *args], capture_output=True, text=True, env=environ, cwd=cwd or self.dir, check=False)

    def before_gh(self, code: str) -> None:
        """Run ``code`` (whole lines, with os and sys imported) before each answer of the fake gh, until
        ``plain_gh``. A later call replaces this one, as ``route`` does: wrapped twice, gh would exec
        itself for ever."""
        self.plain_gh()
        gh = Path(self.dir, "gh")
        plain = gh.rename(gh.with_name("gh-plain"))
        gh.write_text(f"#!{sys.executable}\nimport os, sys\n{code}"
                      f"os.execv(sys.executable, [sys.executable, {str(plain)!r}, *sys.argv[1:]])\n", encoding="utf-8")
        gh.chmod(0o755)

    def plain_gh(self) -> None:
        """Undo ``before_gh``, where one stands."""
        plain = Path(self.dir, "gh-plain")
        if plain.exists():
            plain.replace(plain.with_name("gh"))

    def entries(self) -> list[list[str]]:
        return [[PY, "-m", "ludics.prreview"], [PR_REVIEW]]

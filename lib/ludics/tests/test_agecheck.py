"""``scripts/age-check.sh`` run whole, against a stand-in for ``gh`` that keeps GitHub's side in a file."""

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import agecheck
from ludics.tests.fake import FakeTool

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(ROOT, "scripts", "age-check.sh")

# GitHub, as far as the script asks it: the state is github.json beside the program. A call whose
# words contain an entry of "fail" fails as a refused read does, and every write is logged.
GH = r'''
import json, os, re, sys, urllib.parse
here = os.path.dirname(os.path.abspath(__file__))
store = os.path.join(here, "github.json")
argv = sys.argv[1:]
with open(store, encoding="utf-8") as f:
    hub = json.load(f)
if any(word in " ".join(argv) for word in hub["fail"]):
    sys.exit("gh: secret-detail (HTTP 404)")
assert argv.pop(0) == "api", argv
assert os.environ["GH_HOST"] == "github.com"
method, fields, path = "GET", {}, None
while argv:
    word = argv.pop(0)
    if word == "-X":
        method = argv.pop(0)
    elif word == "-f":
        key, _, value = argv.pop(0).partition("=")
        if key == "labels[]":
            fields.setdefault("labels", []).append(value)
        else:
            fields[key] = value
    elif word == "--jq":
        assert argv.pop(0) == ".html_url"
    else:
        path = word
path, _, query = path.partition("?")
query = dict(urllib.parse.parse_qsl(query))
if method != "GET":
    hub["writes"].append([method, path, fields])
    if path == "repos/o/report/labels":
        issue = {"number": 0}
        hub["labels"].append(fields["name"])
    elif method == "POST":
        assert set(fields["labels"]) <= set(hub["labels"]), fields
        issue = {"number": 100 + len(hub["issues"]), "user": {"login": "me"}, "state": "open"}
        hub["issues"].append(issue)
    else:
        issue = next(i for i in hub["issues"] if path == f"repos/o/report/issues/{i['number']}")
    issue.update(fields)
    with open(store, "w", encoding="utf-8") as f:
        json.dump(hub, f)
    if method == "POST" and hub["gateway"]:
        sys.exit("gh: HTTP 502: Bad gateway")
    print(f"https://github.test/{issue['number']}")
    sys.exit(0)
if path == "user":
    answer = {"login": "me"}
elif path == "repos/o/plans/contents/plans":
    answer = [{"name": name} for name in hub["listing"]]
elif path == "repos/o/plans/commits":
    answer = [{"commit": {"message": m}} for m in hub["commits"][query["path"]]]
elif found := re.fullmatch("repos/o/report/labels/(.*)", path):
    if found[1] not in hub["labels"]:
        sys.exit("gh: Not Found (HTTP 404)")
    answer = {"name": found[1]}
elif path == "repos/o/report/issues" and query["state"] == "open":
    answer = [i for i in hub["issues"] if i["state"] == "open" and i["user"]["login"] == query["creator"]
              and query.get("labels") in (None, *i.get("labels", []))]
    # Work goes on: the first of the listed issues is closed as soon as this page is read.
    if hub["busy"]:
        next(i for i in hub["issues"] if i["state"] == "open")["state"] = "closed"
        with open(store, "w", encoding="utf-8") as f:
            json.dump(hub, f)
    answer = hub["open_answer"] or answer
elif found := re.fullmatch("repos/([^/]+/[^/]+)/issues", path):
    own = hub["issues"] if found[1] == "o/report" else []
    answer = [i for i in [*own, *hub["moves"].get(found[1], [])] if i.get("updated_at", "9") >= query["since"]
              and query.get("creator", i["user"]["login"]) == i["user"]["login"]]
elif found := re.fullmatch("repos/([^/]+/[^/]+)/activity", path):
    assert query["ref"] == "refs/heads/trunk+1", query
    answer = [{"timestamp": t} for t in hub["pushes"].get(found[1], [])]
elif re.fullmatch("repos/[^/]+/[^/]+", path):
    answer = {"default_branch": "trunk+1"}
else:
    sys.exit(f"gh stand-in: no answer for {path}")
if isinstance(answer, list) and "per_page" in query:
    size, page = int(query["per_page"]), int(query.get("page", 1))
    answer = answer[(page - 1) * size:page * size]
print(json.dumps(answer))
'''

CONFIG = """\
# a comment
report o/report
plans o/plans plans
sweep {state} cc hip
boxes mac mini laptop new-box
project alpha o/alpha o/report
project beta o/beta:issues o/fork:prs-by=me
"""


def ago(days: float, form: str = "%Y-%m-%dT%H:%M:%SZ") -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime(form)


def day(days: float) -> str:
    return ago(days, "%Y-%m-%d")


def row(days: float, box: str, backend: str, **other: str) -> str:
    cells = {"when": ago(days, "%Y%m%dT%H%M%SZ"), "machine": box, "backend": backend, "ref": "abc", "outcome": "pass",
             "seconds": "9", "target": "<all>", "slow": "1", "log": "/x", "execution": "forced", **other}
    return "\t".join(cells[key] for key in agecheck.HEADER.split("\t"))


class AgeCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeTool("gh")
        self.addCleanup(self.gh.__exit__, None, None, None)
        self.gh.__enter__()
        with open(os.path.join(self.gh.dir, "gh"), "a", encoding="utf-8") as f:
            f.truncate(0)
            f.write(f"#!{sys.executable}\n{GH}")
        scratch = tempfile.TemporaryDirectory(prefix="ludics-agecheck.")
        self.addCleanup(scratch.cleanup)
        self.dir = os.path.realpath(scratch.name)
        self.state = os.path.join(self.dir, "sweep")
        os.makedirs(os.path.join(self.state, "logs"))
        self.lock = os.path.join(self.dir, "state", "lock")
        self.config(CONFIG.format(state=self.state))
        self.record("schema\t6", "run\tx", "backend\tcc\tmac", "backend\thip\tmini", "backend\thip\tlaptop",
                    "backend\tcc-extra\tmac")
        # Fresh everywhere: beta's plan is old, and nothing of beta's has moved since.
        self.history(row(30, "mac", "cc"), row(2, "mac", "cc"), row(2, "mini", "hip"), row(9.9, "laptop", "hip"),
                     row(1, "mac", "cc-extra", slow="0"))
        self.hub: dict[str, Any] = {
            "fail": [], "writes": [], "issues": [], "labels": [agecheck.LABEL],
            "open_answer": None, "busy": False, "gateway": False,
            "listing": ["alpha.md", "beta.md", "README"],
            "commits": {"plans/alpha.md": ["Plans: by hand", self.planned(9.9)], "plans/beta.md": [self.planned(20)]},
            "pushes": {"o/alpha": [ago(0.1)], "o/beta": [ago(0.1)], "o/fork": [ago(0.1)]},
            "moves": {"o/beta": [self.issue(21)], "o/fork": [self.issue(1, login="somebody", pull_request={}), self.issue(1)]},
        }

    # --- the fixture ---

    def config(self, text: str) -> None:
        with open(os.path.join(self.dir, "conf"), "w", encoding="utf-8") as f:
            f.write(text)

    def record(self, *lines: str, stamp: str = "20260101T000000Z") -> None:
        with open(os.path.join(self.state, "logs", f"{stamp}-run.tsv"), "w", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in lines))

    def history(self, *rows: str, header: str = agecheck.HEADER) -> None:
        with open(os.path.join(self.state, "history.tsv"), "w", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in (header, *rows)))

    def planned(self, days: float) -> str:
        return f"Plans: rebuild\n\nsecret-narrative\n\nPlans-checked: {ago(days)}\nCo-Authored-By: x"

    def issue(self, updated: float, login: str = "me", body: str = "text", number: int = 1, **more: Any) -> dict[str, Any]:
        return {"number": number, "user": {"login": login}, "body": body, "updated_at": ago(updated), "state": "open", **more}

    def report(self, number: int) -> dict[str, Any]:
        """An issue this script opened earlier."""
        return self.issue(1, body=agecheck.MARK + "\nold", number=number, labels=[agecheck.LABEL])

    def stale_sweep(self) -> None:
        self.history(row(2, "mac", "cc"), row(2, "mini", "hip"), row(10.1, "laptop", "hip"))

    def stale_plan(self) -> None:
        self.hub["moves"]["o/beta"] = [self.issue(1)]

    def run_check(self, *args: str, rc: int = 0, attempts: int = 1) -> subprocess.CompletedProcess[str]:
        """One run, its writes in ``self.writes`` and GitHub's state after it in ``self.hub``."""
        store = os.path.join(self.gh.dir, "github.json")
        self.hub["writes"] = []
        with open(store, "w", encoding="utf-8") as f:
            json.dump(self.hub, f)
        env = dict(os.environ, GH_HOST="ghe.example", AGE_CHECK_LOCK=self.lock, SHIP_PR_API_ATTEMPTS=str(attempts), SHIP_PR_API_BACKOFF="0")
        done = subprocess.run([SCRIPT, "--config", os.path.join(self.dir, "conf"), *args], env=env, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, check=False)
        self.assertEqual(done.returncode, rc, done.stderr)
        with open(store, encoding="utf-8") as f:
            self.hub = json.load(f)
        self.writes: list[Any] = self.hub["writes"]
        return done

    def opened(self) -> str:
        """The body of the one issue this run opened, with nothing else written."""
        self.assertEqual([(method, path) for method, path, _ in self.writes], [("POST", "repos/o/report/issues")])
        body = self.writes[0][2]["body"]
        self.assertTrue(body.startswith(agecheck.MARK + "\n"))
        self.assertNotIn("secret", body)
        return body

    # --- the two ages ---

    def test_neither_is_silent(self) -> None:
        done = self.run_check()
        self.assertEqual((done.stdout, done.stderr, self.writes), ("", "", []))

    def test_a_stale_sweep(self) -> None:
        self.stale_sweep()
        self.run_check()
        body = self.opened()
        self.assertIn(f"- `hip` on `laptop`: last ran on {day(10.1)}\n", body)
        self.assertEqual(body.count("\n- "), 1, body)

    def test_a_stale_plan(self) -> None:
        self.stale_plan()
        self.run_check()
        body = self.opened()
        self.assertIn(f"- `beta`: last planned on {day(20)}\n", body)
        self.assertEqual(body.count("\n- "), 1, body)

    def test_both(self) -> None:
        self.stale_sweep()
        self.stale_plan()
        self.run_check()
        body = self.opened()
        self.assertIn("- `hip` on `laptop`", body)
        self.assertIn("- `beta`", body)
        self.assertEqual(body.count("\n- "), 2, body)

    def test_what_counts_as_a_slow_sweep(self) -> None:
        for name, other in {"a narrower target": {"target": "test/x"}, "no slow tests": {"slow": "0"},
                            "cache hits": {"execution": "incremental"}, "a skip": {"outcome": "skip"},
                            "a timeout": {"outcome": "timeout"}, "another box": {"machine": "old"}}.items():
            with self.subTest(name):
                self.hub["issues"] = []
                self.history(row(11, "mac", "cc"), row(1, "mac", "cc", **other), row(1, "mini", "hip"), row(1, "laptop", "hip"))
                self.run_check()
                self.assertIn(f"- `cc` on `mac`: last ran on {day(11)}\n", self.opened())

    def test_a_red_slow_sweep_ran(self) -> None:
        self.history(row(1, "mac", "cc", outcome="fail"), row(1, "mini", "hip"), row(1, "laptop", "hip"))
        self.run_check()
        self.assertEqual(self.writes, [])

    def test_a_backend_that_moved_or_never_ran_slow(self) -> None:
        self.record("schema\t6", "backend\tcc\tnew-box", "backend\thip\tmini", stamp="20260102T000000Z")
        self.run_check()
        self.assertIn("- `cc` on `new-box`: none on record\n", self.opened())

    def test_a_unit_the_configuration_does_not_name(self) -> None:
        self.history(row(2, "mini", "hip"), row(2, "laptop", "hip"), row(11, "mac", "cc-extra"))
        self.record("schema\t6", "backend\tcc\tsecret-box", "backend\thip\tmini", "backend\thip\tlaptop",
                    "backend\tcc-extra\tmac", stamp="20260102T000000Z")
        done = self.run_check()
        body = self.opened()
        self.assertIn("- `cc` on a box the configuration does not name: none on record\n", body)
        self.assertIn(f"- a backend the configuration does not name on `mac`: last ran on {day(11)}\n", body)
        self.assertIn("slow sweep of cc on secret-box", done.stderr)

    def test_what_moves_a_project(self) -> None:
        self.hub["commits"]["plans/alpha.md"] = [self.planned(20)]
        self.hub["commits"]["plans/beta.md"] = [self.planned(1)]
        for name, repo, pushes, moves in (
            ("a push", "o/alpha", [ago(19)], []),
            ("an issue", "o/alpha", [ago(21)], [self.issue(19)]),
            ("a quoted mark", "o/alpha", [], [self.issue(19, body=f"see {agecheck.MARK}")]),
            ("the mark of another account", "o/alpha", [], [self.issue(19, "x", agecheck.MARK)]),
        ):
            with self.subTest(name):
                self.hub["issues"] = []
                self.hub["pushes"], self.hub["moves"] = {repo: pushes}, {repo: moves}
                self.run_check()
                self.assertIn("- `alpha`: last planned", self.opened())

    def test_a_narrowed_repository_counts_one_kind(self) -> None:
        excluded = {"o/beta": self.issue(1, pull_request={}), "o/fork": self.issue(1)}
        counted = {"o/beta": self.issue(1), "o/fork": self.issue(1, pull_request={})}
        for repo in excluded:
            for name, moves, moved in (("excluded alone", [excluded[repo]] * 101, False),
                                       ("counted on a later page", [*[excluded[repo]] * 101, counted[repo]], True)):
                with self.subTest(repo=repo, moves=name):
                    self.hub["issues"], self.hub["moves"] = [], {repo: moves}
                    self.run_check()
                    if moved:
                        self.assertIn("- `beta`: last planned", self.opened())
                    else:
                        self.assertEqual(self.writes, [])

    def test_this_scripts_own_issues_are_no_movement(self) -> None:
        self.hub["commits"]["plans/alpha.md"] = [self.planned(20)]
        self.hub["pushes"] = {}
        self.hub["issues"] = [dict(self.issue(1, body=agecheck.MARK + "\nold"), state="closed")]
        self.run_check()
        self.assertEqual(self.writes, [])

    # --- what did not read ---

    def test_an_unreadable_source_is_said(self) -> None:
        def broken(line: str) -> None:
            self.history(row(1, "mac", "cc"), row(1, "mini", "hip"), row(1, "laptop", "hip"), line)

        def no_history() -> None:
            os.remove(os.path.join(self.state, "history.tsv"))

        sweeps, beta = "the slow sweeps: ", "the plan of `beta`"
        cases: dict[str, tuple[Any, str]] = {
            "no history": (no_history, sweeps),
            "another header": (lambda: self.history(header="when\tmachine"), sweeps),
            "a cut row": (lambda: broken("20260101T000000Z\tmac"), sweeps),
            "a row that is no time": (lambda: broken(row(1, "mac", "cc", when="today")), sweeps),
            "a row ahead of now": (lambda: broken(row(-2, "mac", "cc")), sweeps),
            "a run record of another form": (lambda: self.record("backend\tcc\tmac", stamp="20260103T000000Z"), sweeps),
            "a backend with no box": (lambda: self.record("schema\t6", "backend\thip\tmini", stamp="20260103T000000Z"),
                                      "the slow sweep of `cc`"),
            "the list of plans": (lambda: self.hub["fail"].append("contents/plans"), "the list of plans"),
            "a plan that is not listed": (lambda: self.hub["listing"].remove("beta.md"), beta),
            "a plan's commits": (lambda: self.hub["fail"].append("beta.md"), beta),
            "no trailer": (lambda: self.hub["commits"].update({"plans/beta.md": ["Plans: by hand"]}), beta),
            "a trailer that is no time": (
                lambda: self.hub["commits"].update({"plans/beta.md": ["x\n\nPlans-checked: soon", self.planned(1)]}), beta),
            "a trailer ahead of now": (lambda: self.hub["commits"].update({"plans/beta.md": [self.planned(-2)]}), beta),
            "a repository": (lambda: self.hub["fail"].append("repos/o/beta/"), f"{beta}, last made on {day(20)}"),
        }
        pristine = json.dumps(self.hub)
        for name, (breaks, said) in cases.items():
            with self.subTest(name):
                self.hub = json.loads(pristine)
                self.history(row(2, "mac", "cc"), row(2, "mini", "hip"), row(2, "laptop", "hip"))
                late = os.path.join(self.state, "logs", "20260103T000000Z-run.tsv")
                if os.path.exists(late):
                    os.remove(late)
                breaks()
                done = self.run_check()
                body = self.opened()
                self.assertIn("**Not checked**", body)
                self.assertIn(said, body)
                self.assertIn("age-check.sh: not checked: ", done.stderr)

    def test_a_plan_the_configuration_lacks_is_counted_and_not_named(self) -> None:
        self.hub["listing"].append("secret-project.md")
        done = self.run_check()
        self.assertIn("`scripts/age-check.conf`: 1\n", self.opened())
        self.assertIn("secret-project", done.stderr)

    def test_movement_seen_beside_a_failed_read_is_overdue(self) -> None:
        self.stale_plan()
        self.hub["fail"] = ["repos/o/fork"]
        self.run_check()
        self.assertIn("- `beta`: last planned", self.opened())

    def test_an_unread_source_keeps_the_issue_open(self) -> None:
        self.stale_sweep()
        self.run_check()
        self.setup_fresh_sweep()
        self.hub["fail"] = ["beta.md"]
        self.run_check()
        self.assertEqual([(method, "state" in fields) for method, _, fields in self.writes], [("PATCH", False)])
        self.assertIn("**Not checked**", self.hub["issues"][0]["body"])

    def test_github_that_does_not_answer_is_an_error(self) -> None:
        self.stale_sweep()
        for failing, said in (("api user", "no issue was written"), ("state=open", "not known to say this"),
                              ("POST", "not known to say this")):
            with self.subTest(failing):
                self.hub["fail"] = [failing]
                done = self.run_check(rc=1)
                self.assertIn(said, done.stderr)
                self.assertIn("overdue: slow sweep of hip on laptop", done.stderr)
                self.assertEqual(self.writes, [])

    def test_a_page_that_is_no_list_opens_nothing(self) -> None:
        self.stale_sweep()
        self.hub["open_answer"] = {"message": "x"}
        self.assertIn("not known to say this", self.run_check(rc=1).stderr)
        self.assertEqual(self.writes, [])

    # --- the one issue ---

    def setup_fresh_sweep(self) -> None:
        self.history(row(1, "mac", "cc"), row(1, "mini", "hip"), row(1, "laptop", "hip"))

    def test_the_life_of_the_issue(self) -> None:
        self.stale_sweep()
        self.assertIn("opened https://github.test/100", self.run_check().stdout)
        self.opened()
        self.assertEqual((self.run_check().stdout, self.writes), ("", []), "a repeated run writes nothing")
        self.stale_plan()
        self.run_check()
        self.assertEqual([(method, path) for method, path, _ in self.writes], [("PATCH", "repos/o/report/issues/100")])
        self.assertIn("- `beta`", self.hub["issues"][0]["body"])
        self.setup_fresh_sweep()
        self.run_check()
        self.assertNotIn("- `hip`", self.hub["issues"][0]["body"])
        self.hub["commits"]["plans/beta.md"] = [self.planned(0.5)]
        self.run_check()
        self.assertEqual(self.hub["issues"][0]["state"], "closed")
        self.assertEqual((self.run_check().stdout, self.writes), ("", []))

    def test_an_overlapping_run_leaves_the_day_to_the_other(self) -> None:
        self.stale_sweep()
        os.makedirs(os.path.dirname(self.lock))
        with open(self.lock, "w", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertIn("another run is at work", self.run_check().stderr)
            self.assertEqual(self.writes, [])
        self.run_check()
        self.opened()

    def test_issues_closed_during_the_look_hide_nothing(self) -> None:
        self.stale_sweep()
        self.run_check()
        ours = self.hub["issues"][0]
        self.hub["issues"] = [*(self.issue(1, number=n) for n in range(300, 180, -1)), ours]
        self.hub["busy"] = True
        self.assertEqual((self.run_check().stdout, self.writes), ("", []))

    def test_a_creation_the_gateway_refused_is_not_repeated(self) -> None:
        self.stale_sweep()
        self.hub["gateway"] = True
        self.assertIn("HTTP 502", self.run_check(rc=1, attempts=3).stderr)
        self.opened()
        self.hub["gateway"] = False
        self.assertEqual((self.run_check(attempts=3).stdout, self.writes), ("", []))
        self.assertEqual(len(self.hub["issues"]), 1)

    def test_the_label_is_made_before_the_first_issue(self) -> None:
        self.stale_sweep()
        self.hub["labels"] = []
        self.run_check()
        self.assertEqual([path for _, path, _ in self.writes], ["repos/o/report/labels", "repos/o/report/issues"])

    def test_two_open_issues_become_one(self) -> None:
        self.stale_sweep()
        self.hub["issues"] = [self.report(9), self.report(7)]
        self.run_check()
        self.assertEqual([(i["number"], i["state"]) for i in self.hub["issues"]], [(9, "closed"), (7, "open")])

    def test_an_issue_that_only_quotes_the_mark_is_left_alone(self) -> None:
        self.stale_sweep()
        self.hub["issues"] = [self.issue(1, body=f"about `{agecheck.MARK}`", labels=[agecheck.LABEL])]
        self.run_check()
        self.opened()

    def test_a_dry_run_writes_nothing(self) -> None:
        self.stale_sweep()
        done = self.run_check("--dry-run")
        self.assertIn("dry run: open an issue in o/report", done.stdout)
        self.assertIn("- `hip` on `laptop`", done.stdout)
        self.assertEqual(self.writes, [])
        self.assertFalse(os.path.lexists(self.lock))

    # --- refusals ---

    def test_a_lock_that_is_no_regular_file(self) -> None:
        os.makedirs(os.path.dirname(self.lock))
        target = os.path.join(self.dir, "target")
        for name, make, unmake in (("a symlink", lambda: os.symlink(target, self.lock), os.remove),
                                   ("a FIFO", lambda: os.mkfifo(self.lock), os.remove),
                                   ("a directory", lambda: os.mkdir(self.lock), os.rmdir)):
            with self.subTest(name):
                make()
                self.assertIn("cannot use the lock", self.run_check(rc=2).stderr)
                unmake(self.lock)
        self.assertFalse(os.path.exists(target))

    def test_a_configuration_line_of_another_form(self) -> None:
        good = CONFIG.format(state=self.state)
        for name, text in {"an unknown word": good + "limit 9\n", "a second report": good + "report o/other\n",
                           "a repository of another form": good + "project gamma o/gamma:pushes\n",
                           "a project given twice": good + "project alpha o/alpha\n",
                           "a sweep with no backend": good.replace(" cc hip", ""),
                           "no projects": "\n".join(line for line in good.split("\n") if "project" not in line)}.items():
            with self.subTest(name):
                self.config(text)
                self.run_check(rc=2)

    def test_the_shipped_configuration_reads(self) -> None:
        settings = agecheck.read_settings(agecheck.CONFIG)
        self.assertEqual((settings.report, settings.plans), ("lukstafi/ludics", "lukstafi/self-improve"))
        self.assertIn(agecheck.Watched("lukstafi/self-improve", "issues"), settings.projects["ludics"])

    def test_the_shipped_projects_are_the_planning_skills(self) -> None:
        with open(os.path.join(ROOT, "issue-planning", "SKILL.md"), encoding="utf-8") as f:
            rows = re.findall(r"^\| `([^`]+)` \| (.*) \|$", f.read(), re.MULTILINE)
        # The row says this fork has no issues: it is where the pull requests come from.
        table = {core: set(agecheck.REPO.findall(text)) - {"lukstafi/notty-community"} for core, text in rows}
        projects = agecheck.read_settings(agecheck.CONFIG).projects
        self.assertEqual({core: {w.repo for w in watched} for core, watched in projects.items()}, table)


if __name__ == "__main__":
    unittest.main()

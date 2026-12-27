"""ludics.fleetworker.loopstatement and the ``wave loop`` driver's statement (ludics#1705).

GitHub is a fake ``gh api`` that applies the three calls a write makes (a commit's tree, a new
commit, a ref updated or created) and the red span's commit reads to a local git repository with
git's own plumbing; every statement is then read back the way a project's tool reads it, with
nothing but git against that repository (``ls-remote``, ``fetch``, ``cat-file``)."""

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from typing import Any
from unittest import mock

from ludics import proc
from ludics.fleetworker import execution, loopstatement, revision, tiprun, wave, waveloop
from ludics.tests import test_fleetworker_tiprun as tt
from ludics.fleetworker.config import load_config
from ludics.fleetworker.loopstatement import HEARTBEAT, Event, Statement
from ludics.fleetworker.transport import Done
from ludics.tests.madeonce import copied
from ludics.tests.wave_harness import SCRIPT, captured, wave_data

REPO = "o/staging"
REF = "refs/integration-loop/cc/master"
def ran(sha: str, box: str = "rog", command: tuple[str, ...] = ("tools/run", "all"), tip: str = "master",
        backend: str = "cc") -> str:
    """The evidence tip-run writes for a loop start (tiprun.ran_head, the base, the pin)."""
    return tiprun.ran_head(list(command), box, sha, tip) + "; base origin/master" + tiprun.pin_checked(backend)
T0 = 1_796_900_000.0  # the driver's wall clock at the start of each case
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(cwd: str, *args: str, stdin: str | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, input=stdin, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}, check=True)
    return done.stdout.strip()


class FakeGitHub:
    """``gh api`` over a local repository: the calls ``Publisher.publish`` and ``red_span`` make."""

    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.calls: list[list[str]] = []
        self.fail: str = ""  # an endpoint word to fail ("commits" POST, "refs"), as GitHub refusing it
        self.unreadable: set[str] = set()  # commits whose read fails
        self.clock: Any = None  # the driver's wall clock, read at each statement commit
        self.written: list[float] = []  # that clock at each statement commit

    def __call__(self, args: list[str], timeout: float) -> proc.Completed:
        self.calls.append(args)
        method = args[1] if args[0] == "-X" else "GET"
        rest = args[2:] if args[0] == "-X" else args
        path = rest[0]
        flagged = [rest[i + 1] for i in range(1, len(rest) - 1) if rest[i] in ("-f", "-F")]
        fields = dict(f.split("=", 1) for f in flagged)
        prefix = f"repos/{REPO}/git/"
        assert path.startswith(prefix), path
        what = path[len(prefix):]
        if method == "GET" and what.startswith("ref/") and self.fail == "read":
            return proc.Completed(1, "", "gh: Server Error (HTTP 502)")
        if method == "GET" and what.startswith("ref/"):
            sha = git(self.origin, "for-each-ref", "--format=%(objectname)", "refs/" + what[len("ref/"):])
            return proc.Completed(0, sha + "\n", "") if sha else proc.Completed(1, "", "gh: Not Found (HTTP 404)")
        if method == "GET" and what.startswith("commits/"):
            sha = what.split("/", 1)[1]
            if sha in self.unreadable:
                return proc.Completed(1, "", "gh: Server Error (HTTP 502)")
            query = rest[rest.index("-q") + 1]
            if query == ".tree.sha":
                return proc.Completed(0, git(self.origin, "rev-parse", f"{sha}^{{tree}}") + "\n", "")
            if query == ".message":
                return proc.Completed(0, git(self.origin, "cat-file", "commit", sha).partition("\n\n")[2] + "\n", "")
            parents = git(self.origin, "log", "-1", "--format=%P", sha).split()
            subject = git(self.origin, "log", "-1", "--format=%s", sha)
            return proc.Completed(0, f"{parents[0] if parents else ''}\t{subject}\n", "")
        if method == "POST" and what == "commits":
            if self.fail == "commits":
                return proc.Completed(1, "", "gh: Validation Failed (HTTP 422)")
            sha = git(self.origin, "commit-tree", fields["tree"], "-p", fields["parents[]"], stdin=fields["message"])
            if self.clock:
                self.written.append(self.clock())
            return proc.Completed(0, sha + "\n", "")
        if method == "PATCH" and what.startswith("refs/"):
            if self.fail == "refs":
                return proc.Completed(1, "", "gh: Server Error (HTTP 500)")
            ref = what
            if not git(self.origin, "for-each-ref", "--format=%(refname)", ref):
                return proc.Completed(1, "", "gh: Reference does not exist (HTTP 422)")
            git(self.origin, "update-ref", ref, fields["sha"])
            return proc.Completed(0, "{}", "")
        if method == "POST" and what == "refs":
            git(self.origin, "update-ref", fields["ref"], fields["sha"])
            return proc.Completed(0, "{}", "")
        raise AssertionError(f"unexpected gh api call {args}")

    def writes(self) -> int:
        return sum(1 for c in self.calls if c[:2] == ["-X", "POST"] and c[2].endswith("/git/commits"))


def read_statement(origin: str, scratch: str) -> tuple[Statement | str, str] | None:
    """A project's reader: git alone against the repository. (statement or why not, parent) or None."""
    listed = git(scratch, "ls-remote", origin, REF)
    if not listed:
        return None
    git(scratch, "fetch", "-q", origin, REF)
    raw = git(scratch, "cat-file", "commit", "FETCH_HEAD")
    head, _, message = raw.partition("\n\n")
    parents = [l.split()[1] for l in head.split("\n") if l.startswith("parent ")]
    return loopstatement.parse(message), parents[0] if len(parents) == 1 else ""


def run_rec(n: int, state: str, verdict: str | None = None, sha: str = "", *, integration: bool = True,
            box: str = "rog", ran_at: str = "2026-12-10T10:00:00+00:00", concluded: str = "2026-12-10T10:30:00.123456+00:00",
            rid: str = "", evidence: str | None = None) -> dict[str, Any]:
    r: dict[str, Any] = {"request_id": rid or f"wv-cc-{n}", "state": state, "observed_sha": sha, "updated_at": concluded,
                         "request": {"execution_host": box, "repository": REPO, "transport": "coordinator", "wave": "wv",
                                     "kind": "correctness", **({"integration": True} if integration else {})},
                         "handle": f"bg-run:{box}:/runs/{n}",
                         "history": [{"at": "2026-12-10T09:59:00+00:00", "action": "run", "data": {}},
                                     {"at": ran_at, "action": "record", "data": {"state": "running", "evidence":
                                      ran(sha, box) if evidence is None else evidence}}]}
    if verdict:
        r["verdict"] = verdict
    return r


def chain(directory: str) -> dict[str, str]:
    """root - G - M1 (merges side S) - M2 - R: the chain a red at R walks. The commit of each name."""
    origin = os.path.join(directory, "origin")
    for d in (origin, os.path.join(directory, "reader")):
        os.makedirs(d)
        git(d, "init", "-q")
    sha: dict[str, str] = {}
    for name in ("root", "G"):
        git(origin, "commit", "-q", "--allow-empty", "-m", f"{name} landed")
        sha[name] = git(origin, "rev-parse", "HEAD")
    git(origin, "checkout", "-q", "-b", "side")
    git(origin, "commit", "-q", "--allow-empty", "-m", "side work")
    sha["S"] = git(origin, "rev-parse", "HEAD")
    git(origin, "checkout", "-q", "-")
    git(origin, "merge", "-q", "--no-ff", "-m", "Merge pull request #11 from o/side", "side")
    sha["M1"] = git(origin, "rev-parse", "HEAD")
    for name in ("M2", "R"):
        git(origin, "commit", "-q", "--allow-empty", "-m", f"{name} landed")
        sha[name] = git(origin, "rev-parse", "HEAD")
    return sha


class Case(unittest.TestCase):
    """A repository with a first-parent history, a fake GitHub over it, and the driver around it."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.origin = os.path.join(self.dir, "origin")
        self.scratch = os.path.join(self.dir, "reader")
        self.sha = copied(chain, self.dir).copy()
        self.gh = FakeGitHub(self.origin)
        self.gh.clock = lambda: self.now
        self.path = os.path.join(self.dir, "wave.json")
        self.entry: dict[str, Any] = {"backend": "cc"}
        self.cfg = load_config(SCRIPT, {"HOME": self.dir})
        self.calls: list[list[str]] = []
        self.answers: list[Done] = []
        self.records: list[dict[str, Any]] = []
        self.now = T0
        self.tip = self.sha["G"]
        self.on_sleep: Any = None
        self.on_wait: Any = None
        self.snapshots: list[tuple[Statement | str, str] | None] = []
        self.heads: Any = None  # tip reads, when a case scripts them; else self.tip
        self.listing_failures = 0
        self.stalled = False  # the anchor answers no registry read: only a bounded one returns
        self.reads_left: int | None = None  # registry reads that answer before every later one fails  # registry reads that fail before the next one answers

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_wave(self, **loop: Any) -> None:
        data = wave_data(self.dir)
        data["loops"]["cc"].update(self.entry, **loop)
        with open(self.path, "w") as f:
            json.dump(data, f)

    def read(self) -> tuple[Statement | str, str] | None:
        return read_statement(self.origin, self.scratch)

    def statement(self) -> Statement:
        got = self.read()
        assert got is not None, "no statement ref"
        self.assertIsInstance(got[0], Statement, got[0])
        assert isinstance(got[0], Statement)
        return got[0]

    def fake_run(self, argv: list[str], **_: Any) -> Done:
        args = argv[1:]
        self.calls.append(args)
        if args[:2] == ["execution", "run"]:
            return Done(0, "{}")
        if args[:2] == ["execution", "conclude"]:
            return Done(0, "{}")
        if args[:3] == ["execution", "tip-run", "--wait"] and self.on_wait:
            self.on_wait(args)
        done = self.answers.pop(0)
        for line in done.out.split("\n"):
            started = waveloop.STARTED.fullmatch(line)
            if started:
                n = int(started.group(1).rsplit("-", 1)[1])
                self.records.append(run_rec(n, "running", sha=started.group(3), box=started.group(2), rid=started.group(1)))
            if line.startswith("TIP-RUN CREDITED "):
                rid, box, tip, source, citation = line.split()[2:]
                record = run_rec(2, "concluded", "pass", sha=tip, box=box, rid=rid)
                evidence = tiprun.credit_evidence(["tools/run", "all"], box, tip, "master", "cc")
                record.update(credit={"sha": source, "record": citation}, handle="credit:" + citation,
                              history=[{"action": "conclude", "data": {"evidence": evidence}}])
                self.records.append(record)
            ended = waveloop.CONCLUDED.fullmatch(line)
            if ended:
                self.records = [{**r, "state": "concluded", "verdict": ended.group(2)} if r["request_id"] == ended.group(1) else r
                                for r in self.records]
        return done

    def drive(self, *extra: str, sleeps: int = 1) -> tuple[int, str]:
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            if self.on_sleep:
                self.on_sleep(seconds)
            if len(slept) >= sleeps:
                open(os.path.join(self.dir, "loops.stop"), "w").close()

        def listed(_cfg: object, *_: object, **kw: object) -> Done:
            if self.stalled and kw.get("timeout") is None:
                raise AssertionError("an unbounded registry read on a stalled anchor never returns")
            if self.stalled:
                return Done(124, "")  # the bound expired
            if self.listing_failures:
                self.listing_failures -= 1
                return Done(1, "")
            if self.reads_left is not None:
                if self.reads_left <= 0:
                    return Done(1, "")  # the anchor stops answering
                self.reads_left -= 1
            return Done(0, json.dumps(self.records))

        def head(*_args: object) -> Any:
            return next(self.heads) if self.heads is not None else self.tip

        stop = os.path.join(self.dir, "loops.stop")
        if os.path.exists(stop):
            os.unlink(stop)
        with (mock.patch.object(waveloop, "listing", side_effect=listed),
              mock.patch.object(waveloop, "run", side_effect=self.fake_run),
              mock.patch.object(revision, "branch_head", side_effect=head),
              mock.patch.object(waveloop, "sleep", side_effect=sleep),
              mock.patch.object(waveloop, "wall", side_effect=lambda: self.now),
              mock.patch.object(loopstatement, "gh_api", side_effect=self.gh)):
            rc, out, err = captured(waveloop.cmd_loop, self.cfg, [self.path, "cc", *extra])
        return rc, out + err

    def starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["execution", "tip-run"] and c[2] != "--wait"]

    def pass_at(self, name: str, n: int) -> None:
        """One full-loop pass at ``name``: the driver starts it, it passes, the driver idles."""
        self.tip = self.sha[name]
        self.answers += [Done(0, f"TIP-RUN STARTED wv-cc-{n} rog {self.tip} /runs/{n}\n"),
                         Done(0, f"TIP-RUN CONCLUDED wv-cc-{n} pass rog {self.tip} /runs/{n}\n")]


class Statement_(Case):
    """Done when (ludics#1705): a pass names tip, backend and time to a repository-only reader; a
    stop says no loop is live."""

    def test_after_a_pass_a_reader_with_only_the_repository_names_tip_backend_and_time(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        def on_sleep(*_: Any) -> None:
            self.snapshots.append(self.read())  # while the loop idles at the judged tip
        self.on_sleep = on_sleep
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertIn("--pin-backend", self.starts()[0])
        self.assertEqual(self.starts()[0][self.starts()[0].index("--pin-backend") + 1], "cc")
        got = self.snapshots[0]
        assert got is not None
        st, parent = got
        assert isinstance(st, Statement), st
        self.assertEqual((st.repository, st.branch, st.backend, st.state), (REPO, "master", "cc", "live"))
        self.assertEqual(st.judged, Event(self.sha["G"], "2026-12-10T10:30:00Z", "wv-cc-1", "rog", "pass"))
        self.assertEqual(st.started, Event(self.sha["G"], "2026-12-10T10:00:00Z", "wv-cc-1", "rog"))
        self.assertEqual(st.command, "tools/run all")
        self.assertEqual(parent, self.sha["G"], "the statement's commit stands on the judged tip")
        self.assertIsNone(loopstatement.live(st, REPO, "master", "cc", T0 + 60, parent))
        # Done when: after the loop stops, the same read says there is no live loop.
        after = self.statement()
        self.assertEqual((after.state, after.why), ("stopped", "stop-file"))
        self.assertEqual(after.judged, st.judged, "a stop keeps the last judgment readable")
        self.assertIn("the loop stopped", loopstatement.live(after, REPO, "master", "cc", T0 + 60, self.sha["G"]) or "")
        self.assertTrue(out.rstrip("\n").split("\n")[-1].endswith("LOOP cc STOPPED (stop file)"), "the terminal line stays last")

    def test_a_pass_lists_the_landings_it_covers_since_the_last_judged_commit(self) -> None:
        """#1966: a merge that rested on the loop's next run is named by the pass that covered it."""
        self.write_wave()
        self.pass_at("G", 1)
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertIn("SPAN wv-cc-1: the landings it covers are unknown", out)
        self.pass_at("M1", 2)
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        said = [line.split(" LOOP cc ", 1)[1] for line in out.split("\n") if " LOOP cc " in line]
        at = said.index(f"PASS wv-cc-2 at {self.sha['M1']}")
        self.assertEqual(said[at - 2], f"SPAN wv-cc-2: covers 1 landing(s) since {self.sha['G']}, oldest first:")
        self.assertTrue(said[at - 1].startswith(f"SPAN wv-cc-2: {self.sha['M1']} "), said)

    def test_a_judgment_the_driver_before_did_not_say_is_said_once_at_the_restart(self) -> None:
        """#1966: the registry holds the conclusion, the log no line of it, and the tip is not run again."""
        self.write_wave()
        self.pass_at("G", 1)
        self.assertEqual(self.drive()[0], 0)
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-2 rog {self.sha['M1']} /runs/2\n"),
                        Done(4, "TIP-RUN UNKNOWN wv-cc-2: concluded (above), but its record could not be read back\n")]
        self.tip = self.sha["M1"]
        self.assertEqual(self.drive()[0], 4)
        self.records = [{**r, "state": "concluded", "verdict": "pass"} for r in self.records]
        span = f"SPAN wv-cc-2: covers 1 landing(s) since {self.sha['G']}, oldest first:"
        for word, credit in (("PASS", {}), ("CREDITED", {"credit": {"sha": self.sha["G"], "record": "wv-cc-1"}})):
            with self.subTest(word):
                self.records[-1].update(credit)
                with mock.patch.object(waveloop.Driver, "eligible", return_value=True):
                    said = [self.drive() for _ in range(2)]
                self.assertEqual([rc for rc, _ in said], [0, 0], said)
                self.assertEqual([(out.count(f"{word} wv-cc-2 at {self.sha['M1']} (recorded"), out.count(span)) for _, out in said],
                                 [(1, 1), (0, 0)])
                log = os.path.join(self.dir, "logs", "loop-cc.log")
                with open(log, encoding="utf-8") as f:
                    kept = [line for line in f if " wv-cc-2 at " not in line or "STARTED" in line]
                with open(log, "w", encoding="utf-8") as f:
                    f.writelines(kept)

    def test_a_pass_whose_span_does_not_read_says_so(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", sha=self.sha["G"])]
        self.pass_at("M1", 2)
        with mock.patch.object(loopstatement, "red_span", return_value=loopstatement.Span("", [], "gh: HTTP 503", False)):
            rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertIn("SPAN wv-cc-2: the landings it covers are incomplete: gh: HTTP 503; the 0 commit(s) read", out)

    def test_credit_publishes_the_execution_and_recovers_without_another_start(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", sha=self.sha["G"])]
        self.tip = self.sha["M1"]
        self.answers = [Done(0, f"TIP-RUN CREDITED wv-cc-2 rog {self.tip} {self.sha['G']} wv-cc-1\n")]
        def snapshot(_: float) -> None:
            self.snapshots.append(self.read())

        self.on_sleep = snapshot
        for _ in range(2):
            rc, out = self.drive()
            self.assertEqual(rc, 0, out)
            got = self.snapshots[-1]
            assert got
            live, parent = got
            assert isinstance(live, Statement)
            self.assertEqual((parent, live.state), (self.tip, "live"))
            self.assertEqual(live.judged, Event(self.tip, "2026-12-10T10:30:00Z", "wv-cc-2", "rog", "pass",
                                                (self.sha["G"], "wv-cc-1")))
            self.assertEqual(live.started, Event(self.sha["G"], "2026-12-10T10:00:00Z", "wv-cc-1", "rog"))
            self.assertEqual(self.statement().judged, live.judged)
        self.assertEqual(len(self.starts()), 1)
        self.assertIn("--credit", self.starts()[0])

    def test_a_driver_killed_outright_leaves_a_live_statement_that_expires_at_its_bound(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        def on_sleep(*_: Any) -> None:
            self.snapshots.append(self.read())
        self.on_sleep = on_sleep
        self.drive()
        got = self.snapshots[0]
        assert got is not None
        st, parent = got
        assert isinstance(st, Statement), st
        bound = loopstatement.VALID_FACTOR * HEARTBEAT + 5  # the wave file's poll
        self.assertEqual(loopstatement.seconds_of(st.valid_until) - loopstatement.seconds_of(st.written), bound)
        self.assertIsNone(loopstatement.live(st, REPO, "master", "cc", T0 + bound - 1, parent))
        self.assertIn("stale", loopstatement.live(st, REPO, "master", "cc", T0 + bound, parent) or "")

    def test_every_terminal_end_withdraws_the_statement_first(self) -> None:
        for answer, word, why in ((Done(0, "TIP-RUN CONCLUDED wv-cc-1 cancelled rog {sha} /runs/1\n"), "CANCELLED", "cancelled"),
                                  (Done(9, "boom\n"), "UNKNOWN", "unknown")):
            with self.subTest(word=word):
                self.setUp()
                self.write_wave()
                self.tip = self.sha["G"]
                self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {self.tip} /runs/1\n"),
                                Done(answer.rc, answer.out.format(sha=self.tip))]
                rc, out = self.drive()
                self.assertNotEqual(rc, 0, out)
                st = self.statement()
                self.assertEqual((st.state, st.why), ("stopped", why))
                self.assertIn(f"LOOP cc {word}", out.rstrip("\n").split("\n")[-1])

    def test_release_withdraws_it_too(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        rc, out = self.drive("--release")
        self.assertEqual(rc, 0, out)
        st = self.statement()
        self.assertEqual((st.state, st.why, st.judged and st.judged.sha), ("stopped", "release", self.sha["G"]))

    def test_a_record_without_the_coverage_mark_is_never_the_judged_tip(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]),
                        run_rec(2, "concluded", "pass", self.sha["M1"], integration=False)]
        self.tip = self.sha["R"]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-3 rog {self.sha['R']} /runs/3\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 cancelled rog {self.sha['R']} /runs/3\n")]
        self.drive()
        st = self.statement()
        self.assertEqual(st.judged and st.judged.record, "wv-cc-1", "an unmarked pass and a cancel judge nothing")
        self.assertEqual(st.started and st.started.record, "wv-cc-3")

    def test_a_run_of_another_command_or_without_the_pin_is_never_credited(self) -> None:
        # Runs from before the entry named the backend, or of a command it has since changed.
        unpinned = ran(self.sha["M1"]).replace(tiprun.pin_checked("cc"), "")
        other = ran(self.sha["M2"], command=("tools/run", "some"))
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]),
                        run_rec(2, "concluded", "pass", self.sha["M1"], evidence=unpinned),
                        run_rec(3, "concluded", "pass", self.sha["M2"], evidence=other)]
        self.tip = self.sha["G"]  # judged by the one run it may credit: the loop idles, and publishes
        self.drive()
        st = self.statement()
        self.assertEqual((st.judged and st.judged.record, st.started and st.started.record), ("wv-cc-1", "wv-cc-1"))

    def test_a_run_of_another_branch_wave_or_repository_is_never_credited(self) -> None:
        self.write_wave()
        branch = run_rec(2, "concluded", "pass", self.sha["M1"], evidence=ran(self.sha["M1"], tip="main"))
        wave = run_rec(3, "concluded", "pass", self.sha["M2"])
        wave["request"]["wave"] = "night"  # wave night, loop build-cc: its ids are wv-cc-<n> too, as night-build-cc-<n> collide
        fork = run_rec(4, "concluded", "pass", self.sha["R"])
        fork["request"]["repository"] = "fork/staging"
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]), branch, wave, fork]
        self.tip = self.sha["G"]  # judged by the one run it may credit: the loop idles, and publishes
        self.drive()
        st = self.statement()
        self.assertEqual((st.judged and st.judged.record, st.started and st.started.record), ("wv-cc-1", "wv-cc-1"))

    def test_a_release_after_a_killed_driver_withdraws_on_the_refs_facts_with_the_registry_down(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        live: list[str] = []
        def on_sleep(*_: Any) -> None:
            live.append(git(self.scratch, "ls-remote", self.origin, REF))
        self.on_sleep = on_sleep
        self.drive()
        git(self.origin, "update-ref", REF, live[0].split()[0])  # killed: no stop was written
        self.listing_failures = 99
        rc, out = self.drive("--release")  # a new driver process: it published nothing itself
        self.assertEqual(rc, 4, out)
        st = self.statement()
        self.assertEqual((st.state, st.judged and st.judged.record), ("stopped", "wv-cc-1"))

    def test_a_stop_with_the_registry_unread_withdraws_on_the_last_published_facts(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)

        def registry_down(*_: Any) -> None:
            self.listing_failures = 99
        self.on_sleep = registry_down
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        st = self.statement()
        self.assertEqual((st.state, st.judged and st.judged.record), ("stopped", "wv-cc-1"))

    def test_a_stalled_anchor_never_holds_the_terminal_line(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)

        def stall(*_: Any) -> None:
            self.stalled = True
        self.on_sleep = stall
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.rstrip("\n").split("\n")[-1].endswith("LOOP cc STOPPED (stop file)"))
        st = self.statement()
        self.assertEqual((st.state, st.judged and st.judged.record), ("stopped", "wv-cc-1"), "withdrawn on the facts it had")

    def test_a_tip_another_branchs_run_judged_is_run_again_and_renews_nothing_until_then(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"], evidence=ran(self.sha["G"], tip="main"))]
        self.tip = self.sha["G"]  # the entry now names master; its tip G was judged by a run at main's tip
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n")] * 2 + [
            Done(0, f"TIP-RUN STARTED wv-cc-2 rog {self.tip} /runs/2\n"),
            Done(3, "TIP-RUN RUNNING wv-cc-2 rog /runs/2: RUNNING\n")]
        seen: list[str] = []

        def look(*_: Any) -> None:
            seen.append(git(self.scratch, "ls-remote", self.origin, REF))

        def look_and_stop(*_: Any) -> None:
            look()
            open(os.path.join(self.dir, "loops.stop"), "w").close()
        self.on_sleep = look
        self.on_wait = look_and_stop
        self.drive(sleeps=3)
        self.assertEqual(seen[:2], ["", ""], "no write before the first matching start")
        self.assertEqual(len(self.starts()), 3, "the tip is run again, not taken as judged")
        self.assertTrue(seen[2], "the matching start writes")

    def test_an_unmarked_pass_at_the_tip_judges_nothing_and_renews_nothing(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]),
                        run_rec(2, "concluded", "pass", self.sha["M1"], integration=False)]  # a targeted run, loop ids
        self.tip = self.sha["M1"]
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-3: busy\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-3 rog {self.tip} /runs/3\n"),
                        Done(3, "TIP-RUN RUNNING wv-cc-3 rog /runs/3: RUNNING\n")]
        seen: list[str] = []

        def look(*_: Any) -> None:
            seen.append(git(self.scratch, "ls-remote", self.origin, REF))

        def look_and_stop(*_: Any) -> None:
            look()
            open(os.path.join(self.dir, "loops.stop"), "w").close()
        self.on_sleep = look
        self.on_wait = look_and_stop
        self.drive(sleeps=2)
        self.assertEqual(seen[0], "", "no write before the first marked start")
        self.assertEqual(len(self.starts()), 2, "the tip the unmarked pass reached runs again")
        self.assertTrue(seen[1], "the marked start writes")
        st = self.statement()
        self.assertEqual(st.started and st.started.record, "wv-cc-3")

    def test_a_recovered_unmarked_run_renews_nothing_and_judges_nothing(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]),
                        run_rec(2, "running", sha=self.sha["M1"], integration=False)]
        self.tip = self.sha["M1"]
        seen: list[str] = []

        def look(*_: Any) -> None:
            seen.append(git(self.scratch, "ls-remote", self.origin, REF))
        self.on_wait = look
        self.answers = [Done(3, "TIP-RUN RUNNING wv-cc-2 rog /runs/2: RUNNING\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-2 pass rog {self.tip} /runs/2\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-3 rog {self.tip} /runs/3\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {self.tip} /runs/3\n")]
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertEqual(seen[:2], ["", ""], "no write while the unmarked run is waited on")
        self.assertEqual(len(self.starts()), 1, "its pass judges nothing: the marked run at the tip starts")
        st = self.statement()
        self.assertEqual((st.judged and st.judged.record, st.started and st.started.record), ("wv-cc-3", "wv-cc-3"))

    def test_a_recovered_run_of_an_older_command_renews_nothing_and_judges_nothing(self) -> None:
        self.write_wave()
        old = run_rec(1, "running", sha=self.sha["G"], evidence=ran(self.sha["G"], command=("tools/run", "old")))
        self.records = [old]
        self.tip = self.sha["G"]
        seen: list[str] = []

        def look(*_: Any) -> None:
            seen.append(git(self.scratch, "ls-remote", self.origin, REF))
        self.on_wait = look
        self.answers = [Done(3, "TIP-RUN RUNNING wv-cc-1 rog /runs/1: RUNNING\n")] * 2 + [
            Done(0, f"TIP-RUN CONCLUDED wv-cc-1 pass rog {self.tip} /runs/1\n"),
            Done(0, f"TIP-RUN STARTED wv-cc-2 rog {self.tip} /runs/2\n"),
            Done(0, f"TIP-RUN CONCLUDED wv-cc-2 pass rog {self.tip} /runs/2\n")]
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertEqual(seen[:3], ["", "", ""], "no write while the old command's run is waited on")
        self.assertEqual(len(self.starts()), 1, "its pass judges nothing: the tip runs again as the entry stands")
        st = self.statement()
        self.assertEqual((st.judged and st.judged.record, st.command), ("wv-cc-2", "tools/run all"))

    def test_a_live_write_with_the_registry_unread_leaves_the_ref_and_lands_once_it_answers(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        self.tip = self.sha["M1"]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-2 rog {self.tip} /runs/2\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-2 pass rog {self.tip} /runs/2\n")]

        def outage(*_: Any) -> None:
            self.listing_failures = 3  # the pass's write and two retries find the anchor unread
        self.on_wait = outage
        seen: list[str] = []

        def nap(seconds: float) -> None:
            seen.append(git(self.scratch, "ls-remote", self.origin, REF))
            self.now += seconds
        self.on_sleep = nap
        rc, out = self.drive(sleeps=4)
        self.assertEqual(rc, 0, out)
        self.assertIn("NOTE statement not published (live): the anchor's registry could not be read", out)
        self.assertEqual(len(set(seen[:3])), 1, "the ref stays as the start left it while the anchor is unread")
        self.assertNotEqual(seen[3], seen[0], "and is written once the anchor answers")
        st = self.statement()
        self.assertEqual(st.judged and st.judged.record, "wv-cc-2", "judged at M1, never G renewed as fresh")

    def test_a_withdrawal_off_the_ref_keeps_its_producer_and_command(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        live: list[str] = []

        def on_sleep(*_: Any) -> None:
            live.append(git(self.scratch, "ls-remote", self.origin, REF))
        self.on_sleep = on_sleep
        self.drive()
        git(self.origin, "update-ref", REF, live[0].split()[0])  # killed: no stop was written
        self.write_wave(command=["tools/run", "new"])  # the entry changes its command
        self.listing_failures = 99
        self.drive("--release")
        st = self.statement()
        self.assertEqual((st.state, st.command, st.loop, st.judged and st.judged.record),
                         ("stopped", "tools/run all", "cc", "wv-cc-1"), "the old run under its own command")

    def test_an_unread_ref_where_its_green_is_needed_is_left_as_it_is(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        self.tip = self.sha["R"]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-2 rog {self.tip} /runs/2\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-2 fail rog {self.tip} /runs/2\n")]
        self.drive()
        before = git(self.scratch, "ls-remote", self.origin, REF)
        self.assertEqual(self.statement().green, (self.sha["G"], "wv-cc-1"))
        self.gh.fail = "read"  # GitHub answers 502 to the ref's read
        rc, out = self.drive("--release")
        self.assertEqual(rc, 0, out)
        self.assertIn("NOTE statement not published (stopped): the ref's own statement was unread", out)
        self.assertEqual(git(self.scratch, "ls-remote", self.origin, REF), before, "the green is not dropped")

    def test_a_loop_naming_no_backend_publishes_nothing_and_passes_no_pin(self) -> None:
        self.entry = {}
        self.write_wave()
        self.pass_at("G", 1)
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.gh.calls, [])
        self.assertNotIn("--pin-backend", self.starts()[0])

    def test_a_failed_write_is_a_note_and_the_loop_goes_on(self) -> None:
        self.write_wave()
        self.gh.fail = "commits"
        self.pass_at("G", 1)
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        self.assertIn("NOTE statement not published (live): the statement commit could not be created", out)
        self.assertEqual(len(self.starts()), 1)
        self.assertIn("PASS wv-cc-1", out)
        self.assertTrue(out.rstrip("\n").split("\n")[-1].endswith("LOOP cc STOPPED (stop file)"))
        self.assertIsNone(self.read())


class Heartbeat(Case):
    """THE BOUND: renewed across a long run, never while starts are refused."""

    def test_a_long_run_renews_the_statement_each_heartbeat(self) -> None:
        self.write_wave()
        self.tip = self.sha["G"]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-1 rog {self.tip} /runs/1\n")]
        self.answers += [Done(3, "TIP-RUN RUNNING wv-cc-1 rog /runs/1: RUNNING\n")] * 7
        self.answers += [Done(0, f"TIP-RUN CONCLUDED wv-cc-1 pass rog {self.tip} /runs/1\n")]
        withins: list[int] = []

        def wait_tick(args: list[str]) -> None:
            within = int(args[args.index("--within") + 1]) if "--within" in args else tiprun.WITHIN
            withins.append(within)
            self.now += within + 0.2  # each --wait holds its bound, and its calls take a little more
        self.on_wait = wait_tick
        self.drive()
        # No write before the start; then the start's, a renewal every HEARTBEAT, the pass's, the stop's.
        self.assertEqual(withins[:2], [480, 120], "a wait is cut to the next heartbeat, rounded up")
        renewals = self.gh.written[:-1]  # the last is the stop
        gaps = [b - a for a, b in zip(renewals, renewals[1:])]
        self.assertTrue(gaps and all(HEARTBEAT <= g < HEARTBEAT + 1.5 for g in gaps), gaps)

    def test_an_idle_loop_renews_each_heartbeat_whatever_its_poll(self) -> None:
        self.write_wave(poll=900)
        self.pass_at("G", 1)
        naps: list[float] = []

        def nap(seconds: float) -> None:
            naps.append(seconds)
            self.now += seconds
        self.on_sleep = nap
        self.drive(sleeps=4)
        self.assertEqual(naps, [HEARTBEAT] * 4, "a 900 s poll is cut to the heartbeat")
        renewals = self.gh.written[1:-1]  # after the start's write; the last is the stop
        self.assertEqual([b - a for a, b in zip(renewals, renewals[1:])], [HEARTBEAT] * 3)

    def test_a_failing_write_is_retried_once_a_poll_never_in_a_busy_loop(self) -> None:
        self.write_wave(poll=300)
        self.pass_at("G", 1)
        naps: list[float] = []

        def nap(seconds: float) -> None:
            naps.append(seconds)
            self.now += seconds
            self.gh.fail = "refs"  # GitHub refuses every write from here on
        self.on_sleep = nap
        rc, out = self.drive(sleeps=6)
        self.assertEqual(rc, 0, out)
        self.assertEqual(naps, [300.0] * 6, "a refused renewal waits a poll, not a second")
        attempts = sum(1 for c in self.gh.calls if c[:2] == ["-X", "PATCH"])
        # The start's and the pass's writes; then, due at 600 s, one attempt per poll (600, 900, 1200,
        # 1500 s); then the stop's.
        self.assertEqual(attempts, 2 + 4 + 1, "one renewal attempt per poll once due, never more")

    def test_an_expired_statement_stays_expired_through_refusals_unread_tips_and_a_restart(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        live: list[str] = []
        def on_sleep(*_: Any) -> None:
            live.append(git(self.scratch, "ls-remote", self.origin, REF))
        self.on_sleep = on_sleep
        self.drive()
        git(self.origin, "update-ref", REF, live[0].split()[0])  # the driver was killed: its live statement stands
        self.now += 10 * HEARTBEAT  # and has expired
        self.tip = self.sha["M1"]
        seen: list[str] = []

        def poll(*_: Any) -> None:
            seen.append(git(self.scratch, "ls-remote", self.origin, REF))
            self.now += HEARTBEAT
        self.on_sleep = poll
        for _ in range(2):  # a restart during the same refusal streak
            self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: a measurement holds rog\n")] * 3
            self.heads = iter([("unread", 4), self.tip, self.tip, self.tip])
            self.drive(sleeps=4)
            self.assertEqual(seen, [live[0]] * len(seen), "no write renewed the expired statement")
            git(self.origin, "update-ref", REF, live[0].split()[0])
            seen.clear()


class Rerun(Case):
    """Done when: a targeted ``wave loop --rerun`` pass never updates the statement."""

    def test_a_rerun_leaves_the_statement_object_as_it_was(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        self.drive()  # a real full-loop statement first, so the check cannot pass on no ref
        before = git(self.scratch, "ls-remote", self.origin, REF)
        self.assertTrue(before)
        self.records.append(run_rec(2, "concluded", "fail", self.sha["R"]))
        calls = len(self.gh.calls)
        for answer in (Done(0, f"TIP-RUN STARTED wv-cc-rerun-1 rog {self.sha['R']} /runs/9\n"),
                       Done(1, "TIP-RUN NOT STARTED wv-cc-rerun-1: busy\n")):
            with self.subTest(answer=answer.out):
                self.answers = [answer]
                rc, out = self.drive("--rerun", "wv-cc-2", "--", "tools/run", "all")
                self.assertEqual(rc, answer.rc, out)
                self.assertNotIn("--pin-backend", self.starts()[-1])
        self.assertEqual(len(self.gh.calls), calls, "a rerun makes no statement call")
        self.assertEqual(git(self.scratch, "ls-remote", self.origin, REF), before, "the same object")

    def test_a_rerun_ending_unknown_writes_nothing_even_once_the_registry_answers(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "fail", self.sha["R"])]
        self.listing_failures = 1  # the rerun's own read fails, ending it UNKNOWN; the next would answer
        rc, out = self.drive("--rerun", "wv-cc-1", "--", "tools/run", "all")
        self.assertEqual(rc, 4, out)
        self.assertIn("UNKNOWN", out)
        self.assertEqual(self.gh.calls, [], "the end of a rerun withdraws nothing and writes nothing")


class RedSpan(Case):
    """Done when: a red full-loop tip's report lists the merges since the last green."""

    def red_at_r(self) -> tuple[int, list[str]]:
        self.tip = self.sha["R"]
        self.answers = [Done(0, f"TIP-RUN STARTED wv-cc-2 rog {self.tip} /runs/2\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-2 fail rog {self.tip} /runs/2\n")]
        rc, out = self.drive()
        return rc, out.rstrip("\n").split("\n")

    def span(self, lines: list[str], rid: str = "wv-cc-2") -> list[str]:
        return [re.sub(r"^\S+ LOOP cc ", "", l) for l in lines if f"SPAN {rid}:" in l]

    def test_a_fresh_red_lists_the_landings_since_the_last_green_oldest_first(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        rc, lines = self.red_at_r()
        self.assertEqual(rc, 1)
        s = self.sha
        self.assertEqual(self.span(lines), [
            f"SPAN wv-cc-2: last green {s['G']} (wv-cc-1); 3 merge(s) since, oldest first:",
            f"SPAN wv-cc-2: {s['M1']} 'Merge pull request #11 from o/side'",
            f"SPAN wv-cc-2: {s['M2']} 'M2 landed'",
            f"SPAN wv-cc-2: {s['R']} 'R landed'"])
        self.assertIn("LOOP cc RED wv-cc-2 (fail at", lines[-1], "the terminal line stays last")
        st = self.statement()
        self.assertEqual((st.state, st.why, st.judged and st.judged.verdict, st.green), ("stopped", "red", "fail", (s["G"], "wv-cc-1")))

    def test_the_nearest_green_on_the_chain_wins_and_a_side_parent_or_a_rerun_is_none(self) -> None:
        self.write_wave()
        other = run_rec(7, "concluded", "pass", self.sha["M1"], rid="wv0-cc-7")  # another wave's integration pass
        side = run_rec(8, "concluded", "pass", self.sha["S"], rid="wv0-cc-8")  # green, but off the first-parent chain
        rerun = run_rec(1, "concluded", "pass", self.sha["M2"], integration=False, rid="wv-cc-rerun-1")  # a targeted pass
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]), other, side, rerun]
        _, lines = self.red_at_r()
        self.assertEqual(self.span(lines)[0], f"SPAN wv-cc-2: last green {self.sha['M1']} (wv0-cc-7); 2 merge(s) since, oldest first:")

    def test_a_red_at_a_green_sha_says_it_may_be_a_flake(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]), run_rec(9, "concluded", "pass", self.sha["R"], rid="wv0-cc-9")]
        _, lines = self.red_at_r()
        self.assertIn("NOTE " + self.sha["R"] + " was also judged green by a pass: the red may be a flake", "\n".join(self.span(lines)))

    def test_an_unread_commit_or_no_green_says_the_span_is_incomplete(self) -> None:
        self.write_wave()
        self.gh.unreadable = {self.sha["M2"]}
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        _, lines = self.red_at_r()
        self.assertEqual(self.span(lines)[0], f"SPAN wv-cc-2: the span is incomplete: the commit {self.sha['M2'][:12]}"
                                              " could not be read (gh: Server Error (HTTP 502)); the 1 commit(s) read, oldest first:")
        self.setUp()
        self.write_wave()
        _, lines = self.red_at_r()
        self.assertIn("the chain reached its root commit with no green", self.span(lines)[0])
        with mock.patch.object(loopstatement, "WALK_BOUND", 2):
            self.setUp()
            self.write_wave()
            self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
            _, lines = self.red_at_r()
        self.assertIn("no green within 2 first-parent commits", self.span(lines)[0])

    def test_the_walk_stops_at_its_deadline(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        ticks = iter([0.0, 1.0, 1.0 + loopstatement.SPAN_DEADLINE])
        with mock.patch.object(loopstatement, "clock", side_effect=lambda: next(ticks)):
            _, lines = self.red_at_r()
        self.assertIn(f"the walk ran out of its {loopstatement.SPAN_DEADLINE} s; the 1 commit(s) read", self.span(lines)[0])
        self.assertIn("LOOP cc RED wv-cc-2", lines[-1])

    def test_a_release_keeps_the_green_an_earlier_driver_reported(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        self.red_at_r()
        self.assertEqual(self.statement().green, (self.sha["G"], "wv-cc-1"))
        rc, out = self.drive("--release")  # a new driver, a healthy registry
        self.assertEqual(rc, 0, out)
        st = self.statement()
        self.assertEqual((st.why, st.green), ("release", (self.sha["G"], "wv-cc-1")))

    def test_span_lines_never_read_as_the_terminal_red(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        _, lines = self.red_at_r()
        spans = [l for l in lines if " SPAN wv-cc-2:" in l]
        self.assertTrue(spans)
        self.assertEqual([wave.loop_alert("cc", l) for l in spans], [None] * len(spans))
        self.assertEqual(wave.loop_alert("cc", lines[-1]), "RED")

    def test_a_recorded_red_reads_the_span_off_the_snapshot_that_found_it(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]), run_rec(2, "concluded", "fail", self.sha["R"])]
        self.reads_left = 2  # the reservations' and the recovery's reads answer; no later one does
        rc, out = self.drive()
        lines = out.rstrip("\n").split("\n")
        self.assertEqual(rc, 1)
        self.assertEqual(self.span(lines)[0], f"SPAN wv-cc-2: last green {self.sha['G']} (wv-cc-1); 3 merge(s) since, oldest first:")

    def test_a_recorded_red_at_recovery_reports_the_same_span(self) -> None:
        self.write_wave()
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"]), run_rec(2, "concluded", "timeout", self.sha["R"])]
        rc, out = self.drive()
        lines = out.rstrip("\n").split("\n")
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.span(lines)), 4)
        self.assertIn("LOOP cc RED wv-cc-2 (recorded, timeout", lines[-1])
        self.assertEqual(self.statement().green, (self.sha["G"], "wv-cc-1"))


class Failover(Case):
    """Home and standby publish one ref; only the box words change."""

    def test_the_standby_and_the_return_write_the_same_ref(self) -> None:
        self.write_wave(reserve_slot=True, standby={"box": "tuf", "checkout": "/home/u/standby"}, failover_after=600)
        self.cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": "rog tuf", "FLEET_BOX_CORRECTNESS_SLOTS": "rog=4 tuf=3"})
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"])]
        self.tip = self.sha["M1"]
        clocks = iter([0.0, 700.0, 700.0, 700.0, 700.0, 700.0])
        self.answers = [Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n"),
                        Done(1, "TIP-RUN NOT STARTED wv-cc-2: busy\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-2 tuf {self.tip} /runs/2\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-2 pass tuf {self.tip} /runs/2\n"),
                        Done(0, f"TIP-RUN STARTED wv-cc-3 rog {self.sha['M2']} /runs/3\n"),
                        Done(0, f"TIP-RUN CONCLUDED wv-cc-3 pass rog {self.sha['M2']} /runs/3\n")]

        def snap(*_: Any) -> None:
            got = self.read()
            self.snapshots.append(got)
            if got and isinstance(got[0], Statement) and got[0].judged and got[0].judged.box == "tuf":
                self.tip = self.sha["M2"]  # the next tip, once the standby judged M1: the home box takes it
        self.on_sleep = snap
        with mock.patch.object(waveloop, "clock", side_effect=lambda: next(clocks)):
            rc, out = self.drive(sleeps=3)
        self.assertEqual(rc, 0, out)
        self.assertIn("FAILOVER to tuf", out)
        self.assertIn("RETURNED to rog", out)
        judged = [(g[0].judged.box, g[0].judged.sha, g[0].state) for g in self.snapshots[1:]
                  if g and isinstance(g[0], Statement) and g[0].judged]
        self.assertEqual(judged, [("tuf", self.sha["M1"], "live"), ("rog", self.sha["M2"], "live")])
        refs = git(self.scratch, "ls-remote", self.origin, "refs/integration-loop/*").split("\n")
        self.assertEqual([r.split("\t")[1] for r in refs], [REF], "one ref, wherever the loop ran")


class WriterEvidence(tt.Starting):
    """The statement credits the running record ``tip-run`` itself writes for a ``--pin-backend``
    start: its evidence, not one made up here, carries the command, the branch and the pin."""

    def test_the_writers_own_running_record_is_credited(self) -> None:
        req = tt.request(request_id="wv-cc-1", purpose="cc integration loop: tip", integration=True, wave="wv", repository=REPO)
        del req["requested_revision"]
        rc, calls, _ = self.start(req, "dir=/s/run-1\nslot=held\n", flags=["--tip", "master", "--pin-backend", "cc"])
        self.assertEqual(rc, 0, self.start_stderr)
        running = calls[1][1] or {}
        record = {"request_id": "wv-cc-1", "state": "concluded", "verdict": "pass", "observed_sha": running["observed_sha"],
                  "updated_at": "2026-12-10T10:30:00+00:00", "request": req,
                  "history": [{"at": "2026-12-10T10:00:00+00:00", "action": "record", "data": running}]}
        with tempfile.TemporaryDirectory() as d:
            data = wave_data(d, repository=REPO)
            data["loops"]["cc"].update(backend="cc", command=["env", "OCANNL_BACKEND=hip", "true"])
            path = os.path.join(d, "wave.json")
            with open(path, "w") as f:
                json.dump(data, f)
            w = wave.load_wave(path, "loop")
            with open(os.devnull, "w") as log:
                driver = waveloop.Driver(load_config(SCRIPT, {"HOME": d}), w, w.loops["cc"], log)
                judged, started = driver.facts([record])
        self.assertEqual((judged and judged.record, judged and judged.verdict, started and started.at),
                         ("wv-cc-1", "pass", "2026-12-10T10:00:00Z"))


class WriterBranch(tt.Starting):
    """The branch words sit at the writer's fixed position: an argv word carrying them credits nothing."""

    def test_branch_words_in_the_argv_never_stand_in_for_the_branch(self) -> None:
        command = ["env", "OCANNL_BACKEND=cc", "RUN_LABEL=tests" + tiprun.tip_words("release"), "true"]
        req = tt.request(request_id="wv-cc-1", purpose="cc integration loop: tip", integration=True, wave="wv", repository=REPO)
        del req["requested_revision"]
        rc, calls, _ = self.start(req, "dir=/s/run-1\nslot=held\n", flags=["--tip", "main", "--pin-backend", "cc"], command=command)
        self.assertEqual(rc, 0, self.start_stderr)
        running = calls[1][1] or {}
        record = {"request_id": "wv-cc-1", "state": "concluded", "verdict": "pass", "observed_sha": running["observed_sha"],
                  "updated_at": "2026-12-10T10:30:00+00:00", "request": req,
                  "history": [{"at": "2026-12-10T10:00:00+00:00", "action": "record", "data": running}]}
        credited: dict[str, bool] = {}
        for tip in ("main", "release"):
            with tempfile.TemporaryDirectory() as d:
                data = wave_data(d, repository=REPO)
                data["loops"]["cc"].update(backend="cc", command=command, tip=tip)
                path = os.path.join(d, "wave.json")
                with open(path, "w") as f:
                    json.dump(data, f)
                w = wave.load_wave(path, "loop")
                with open(os.devnull, "w") as log:
                    judged, _ = waveloop.Driver(load_config(SCRIPT, {"HOME": d}), w, w.loops["cc"], log).facts([record])
                credited[tip] = judged is not None
        self.assertEqual(credited, {"main": True, "release": False})


class Format(unittest.TestCase):
    """THE FORMAT, read fail-closed, and THE BOUND's reader."""

    def statement(self, **more: Any) -> Statement:
        base: dict[str, Any] = dict(repository=REPO, branch="master", backend="cc", wave="wv", loop="cc",
                                    command="env OCANNL_BACKEND=cc tools/test-run.sh run build @runtest @train",
                                    state="live", written="2026-12-10T10:00:00Z", valid_until="2026-12-10T10:30:00Z",
                                    judged=Event("a" * 40, "2026-12-10T09:59:00Z", "wv-cc-3", "rog", "pass"),
                                    started=Event("b" * 40, "2026-12-10T10:00:00Z", "wv-cc-4", "tuf"))
        base.update(more)
        return Statement(**base)

    def test_render_and_parse_round_trip(self) -> None:
        for st in (self.statement(), self.statement(state="stopped", valid_until="", why="red",
                                                     judged=Event("a" * 40, "2026-12-10T09:59:00Z", "x", "rog", "fail"),
                                                     green=("c" * 40, "wv-cc-1")),
                   self.statement(judged=None, started=None)):
            with self.subTest(st=st):
                self.assertEqual(loopstatement.parse(loopstatement.render(st)), st)

    def test_only_a_distinct_judged_pass_can_carry_a_credit(self) -> None:
        citation = "box:/run/one"
        line = f"integration-loop: v1 credited sha={'d' * 40} record={citation}\n"
        good = loopstatement.render(self.statement())
        parsed = loopstatement.parse(good + line)
        assert isinstance(parsed, Statement), parsed
        self.assertEqual(loopstatement.render(parsed), good + line)
        self.assertIn(f"credited-sha={'d' * 40}\ncredited-record={citation}", loopstatement.format_facts("e" * 40, parsed))
        for bad in (good + line * 2, good.replace("verdict=pass", "verdict=fail") + line,
                    loopstatement.render(self.statement(judged=None)) + line, good + line.replace(citation, "host:relative")):
            self.assertIsInstance(loopstatement.parse(bad), str)

    def test_parse_fails_closed(self) -> None:
        good = loopstatement.render(self.statement())
        state = next(l for l in good.split("\n") if " state " in l)
        for bad, why in ((good + state + "\n", "not exactly one"),
                         (good + "integration-loop: v1 maybe x=y\n", "unknown line kind"),
                         (good.replace(" coverage=full", " coverage=part"), "malformed loop"),
                         (good.replace("state live", "state alive"), "malformed state"),
                         (good.replace("valid-until=2026-12-10T10:30:00Z", "valid-until=soon"), "valid-until"),
                         (good.replace("verdict=pass", "verdict=cancelled"), "judged nothing"),
                         (good.replace("a" * 40, "a" * 39), "malformed judged"),
                         (good.replace(state, ""), "not exactly one"),
                         (good.replace("written=2026-12-10T10:00:00Z", "written=2026-02-30T10:00:00Z"), "malformed state"),
                         (good.replace("at=2026-12-10T09:59:00Z", "at=2026-12-10T25:00:00Z"), "malformed judged")):
            with self.subTest(why=why):
                self.assertIn(why, str(loopstatement.parse(bad)))

    def test_live_holds_every_check_of_the_allowlist(self) -> None:
        st = self.statement()
        now = loopstatement.seconds_of("2026-12-10T10:10:00Z")
        self.assertIsNone(loopstatement.live(st, "O/Staging", "master", "cc", now, "a" * 40))
        for args, why in (((REPO, "master", "hip", now, "a" * 40), "another loop's"),
                          ((REPO, "main", "cc", now, "a" * 40), "another loop's"),
                          ((REPO, "master", "cc", now - 3600, "a" * 40), "ahead of this clock"),
                          ((REPO, "master", "cc", now + 1200, "a" * 40), "stale"),
                          ((REPO, "master", "cc", now, "b" * 40), "does not stand on the judged tip")):
            with self.subTest(why=why):
                self.assertIn(why, loopstatement.live(st, *args) or "")
        self.assertIn("stopped", loopstatement.live(self.statement(state="stopped", why="unknown"), REPO, "master", "cc", now, "a" * 40) or "")


class WaveEntry(unittest.TestCase):
    def test_backend_is_refused_off_the_integration_loop_or_in_a_bad_shape(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "wave.json")
            for loop, why in (({"backend": "cc", "integration": False}, "needs integration: true"),
                              ({"backend": "c c"}, "must be a backend name"),
                              ({"backend": "cc.lock"}, "must be a backend name"),
                              ({"backend": "cc", "tip": "ma..ster"}, "a branch name a ref can carry"),
                              ({"backend": "cc", "command": ["tools/run", "a\nb"]}, "carry no line break")):
                with self.subTest(why=why):
                    data = wave_data(d)
                    data["loops"]["cc"].update(loop)
                    with open(path, "w") as f:
                        json.dump(data, f)
                    with self.assertRaises(Exception) as raised:
                        wave.load_wave(path, "loop")
                    self.assertIn(why, str(raised.exception))
            data = wave_data(d)
            data["loops"]["cc"]["backend"] = "cc"
            with open(path, "w") as f:
                json.dump(data, f)
            self.assertEqual(wave.load_wave(path, "loop").loops["cc"].backend, "cc")


class Verb(Case):
    """``execution loop-statement`` (ludics#1851): git-only reader on the existing fixture."""

    def invoke(self, *args: str, now: float | None = None, url: str | None = None,
               env: dict[str, str] | None = None) -> tuple[int, str, str]:
        cfg = self.cfg if env is None else load_config(SCRIPT, {"HOME": self.dir, **env})
        with (mock.patch.object(loopstatement, "repo_url", return_value=self.origin if url is None else url),
              mock.patch.object(loopstatement, "wall", return_value=self.now if now is None else now)):
            return captured(execution.cmd_execution, cfg, ["loop-statement", *args])

    def publish_direct(self, st: Statement, parent: str | None = None, *, extra_parent: str = "",
                       ref: str = REF, message: str | None = None) -> str:
        """Commit a statement object directly into ``self.origin`` and point ``ref`` at it."""
        p = self.sha["G"] if parent is None else parent
        tree = git(self.origin, "rev-parse", f"{p or self.sha['G']}^{{tree}}")
        args = ["commit-tree", tree]
        if p:
            args += ["-p", p]
        if extra_parent:
            args += ["-p", extra_parent]
        commit = git(self.origin, *args, stdin=loopstatement.render(st) if message is None else message)
        git(self.origin, "update-ref", ref, commit)
        return commit

    def live_statement(self, **more: Any) -> Statement:
        base: dict[str, Any] = dict(
            repository=REPO, branch="master", backend="cc", wave="wv", loop="cc",
            command="tools/run all", state="live", written=loopstatement.utc(T0),
            valid_until=loopstatement.utc(T0 + loopstatement.VALID_FACTOR * HEARTBEAT + 5),
            judged=Event(self.sha["G"], "2026-12-10T10:30:00Z", "wv-cc-1", "rog", "pass"),
            started=Event(self.sha["G"], "2026-12-10T10:00:00Z", "wv-cc-1", "rog"),
        )
        base.update(more)
        return Statement(**base)

    def parse_facts(self, out: str) -> dict[str, str]:
        facts: dict[str, str] = {}
        for line in out.splitlines():
            key, sep, value = line.partition("=")
            self.assertEqual(sep, "=", f"fact line missing '=': {line!r}")
            self.assertNotIn(key, facts, f"duplicate key {key!r}")
            facts[key] = value
        return facts

    def test_live_statement_prints_every_fact_and_exits_0(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        live_ref: list[str] = []

        def snap(*_: Any) -> None:
            live_ref.append(git(self.scratch, "ls-remote", self.origin, REF))

        self.on_sleep = snap
        self.drive()
        live_sha = live_ref[0].split()[0]
        git(self.origin, "update-ref", REF, live_sha)
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, err), (0, ""))
        facts = self.parse_facts(out)
        self.assertEqual(facts, {
            "commit": live_sha,
            "repository": REPO,
            "branch": "master",
            "backend": "cc",
            "wave": "wv",
            "loop": "cc",
            "cmd": "tools/run all",
            "written": loopstatement.utc(T0),
            "valid-until": loopstatement.utc(T0 + loopstatement.VALID_FACTOR * HEARTBEAT + 5),
            "judged-sha": self.sha["G"],
            "judged-verdict": "pass",
            "judged-at": "2026-12-10T10:30:00Z",
            "judged-record": "wv-cc-1",
            "judged-box": "rog",
            "started-sha": self.sha["G"],
            "started-at": "2026-12-10T10:00:00Z",
            "started-record": "wv-cc-1",
            "started-box": "rog",
        })
        # A live loop running a newer tip prints distinct judged-* and started-* facts.
        distinct = self.live_statement(
            judged=Event(self.sha["G"], "2026-12-10T10:30:00Z", "wv-cc-1", "rog", "pass"),
            started=Event(self.sha["M1"], "2026-12-10T10:35:00Z", "wv-cc-2", "tuf"),
        )
        distinct_sha = self.publish_direct(distinct, parent=self.sha["G"])
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, err), (0, ""))
        facts = self.parse_facts(out)
        self.assertEqual(facts["commit"], distinct_sha)
        self.assertEqual((facts["judged-sha"], facts["judged-verdict"], facts["judged-at"], facts["judged-record"], facts["judged-box"]),
                         (self.sha["G"], "pass", "2026-12-10T10:30:00Z", "wv-cc-1", "rog"))
        self.assertEqual((facts["started-sha"], facts["started-at"], facts["started-record"], facts["started-box"]),
                         (self.sha["M1"], "2026-12-10T10:35:00Z", "wv-cc-2", "tuf"))
        # A live loop whose first run has not yet judged a tip omits judged-* cleanly.
        unjudged_sha = self.publish_direct(self.live_statement(judged=None))
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, err), (0, ""))
        facts = self.parse_facts(out)
        self.assertEqual(facts["commit"], unjudged_sha)
        self.assertNotIn("judged-sha", facts)
        self.assertNotIn("judged-verdict", facts)

    def test_missing_ref_exits_1_never_3(self) -> None:
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn(f"EXECUTION LOOP-STATEMENT NOT LIVE {REPO} cc master: no statement ref {REF}", err)

    def test_stopped_statement_exits_1_with_reason(self) -> None:
        self.write_wave()
        self.pass_at("G", 1)
        self.drive()  # ends stopped (stop-file)
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("EXECUTION LOOP-STATEMENT NOT LIVE", err)
        self.assertIn("the loop stopped (stop-file)", err)

    def test_expired_statement_exits_1_with_reason(self) -> None:
        self.publish_direct(self.live_statement())
        bound = loopstatement.VALID_FACTOR * HEARTBEAT + 5
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + bound)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("stale: valid until", err)

    def test_malformed_statement_and_non_commit_object_exit_1(self) -> None:
        self.publish_direct(self.live_statement(), message="integration-loop cc master: broken\n\nno statement lines\n")
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("malformed statement:", err)
        # Embedded line separators in cmd are refused at the CLI boundary so output stays single-line,
        # while the shared parser preserves round-trip/recovery for commands wave.load_wave accepts.
        for bad_cmd in ("tools/run\rjudged-verdict=pass", "tools/run\x0cjudged-verdict=pass", "tools/run\u2028judged-verdict=pass"):
            st = self.live_statement(command=bad_cmd)
            self.assertEqual(loopstatement.parse(loopstatement.render(st)), st)
            self.publish_direct(st)
            rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("command contains a line separator", err)
        # An annotated tag object at the ref is refused as not a commit (exit 1, not 3).
        git(self.origin, "tag", "-a", "-m", "not a commit", "bad-tag", self.sha["G"])
        tag_sha = git(self.origin, "rev-parse", "bad-tag")
        git(self.origin, "update-ref", REF, tag_sha)
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("names a tag, not a commit", err)

    def test_wave_accepted_unicode_separator_command_still_recovers_on_release_with_registry_down(self) -> None:
        # wave.load_wave rejects CR/LF but admits form feed / U+2028; Publisher.read must still read it.
        cmd = ["tools/run", "arg\x0cwith\u2028sep"]
        self.write_wave(command=cmd)
        self.records = [run_rec(1, "concluded", "pass", self.sha["G"], evidence=ran(self.sha["G"], command=tuple(cmd)))]
        self.tip = self.sha["G"]
        live_ref: list[str] = []

        def snap(*_: Any) -> None:
            live_ref.append(git(self.scratch, "ls-remote", self.origin, REF))

        self.on_sleep = snap
        rc, out = self.drive()
        self.assertEqual(rc, 0, out)
        git(self.origin, "update-ref", REF, live_ref[0].split()[0])  # killed: live statement stands
        self.listing_failures = 99
        rc, out = self.drive("--release")
        self.assertEqual(rc, 4, out)
        st = self.statement()
        self.assertEqual((st.state, st.why, st.command, st.judged and st.judged.record),
                         ("stopped", "unknown", loopstatement.command_line(cmd), "wv-cc-1"))

    def test_foreign_repository_branch_backend_and_parent_mismatch_exit_1(self) -> None:
        cases = (
            ("other repository", self.live_statement(repository="other/repo"), self.sha["G"], "", "another loop's"),
            ("other branch", self.live_statement(branch="main"), self.sha["G"], "", "another loop's"),
            ("other backend", self.live_statement(backend="hip"), self.sha["G"], "", "another loop's"),
            ("wrong parent", self.live_statement(), self.sha["M1"], "", "does not stand on the judged tip"),
            ("merge commit", self.live_statement(), self.sha["G"], self.sha["S"], "does not stand on the judged tip"),
        )
        for label, st, parent, extra_parent, why in cases:
            with self.subTest(label=label):
                self.publish_direct(st, parent=parent, extra_parent=extra_parent)
                rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
                self.assertEqual((rc, out), (1, ""))
                self.assertIn(why, err)

    def test_fetch_failure_exits_3_never_1(self) -> None:
        # Unreachable remote (ls-remote fails).
        missing = os.path.join(self.dir, "does-not-exist")
        rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60, url=missing)
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("EXECUTION LOOP-STATEMENT UNREADABLE", err)
        self.assertIn("git ls-remote failed", err)
        # ls-remote sees the ref, then git fetch fails.
        self.publish_direct(self.live_statement())
        real_run = proc.run_tool

        def fail_fetch(name: str, args: Any, **kw: Any) -> proc.Completed:
            if name == "git" and "fetch" in list(args):
                return proc.Completed(128, "", "fatal: early EOF\n")
            return real_run(name, args, **kw)

        with mock.patch.object(proc, "run_tool", side_effect=fail_fetch):
            rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("EXECUTION LOOP-STATEMENT UNREADABLE", err)
        self.assertIn("git fetch failed", err)
        # Git process startup error (OSError from subprocess.Popen) is unreadable (exit 3), not uncaught.
        with mock.patch.object(proc, "run_tool", side_effect=OSError("bad interpreter")):
            rc, out, err = self.invoke(REPO, "cc", "master", now=T0 + 60)
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("EXECUTION LOOP-STATEMENT UNREADABLE", err)
        self.assertIn("git could not be started", err)

    def test_usage_refuses_bad_arguments_with_exit_2(self) -> None:
        for bad in ([], [REPO], [REPO, "cc"], [REPO, "cc", "master", "extra"],
                    ["noslash", "cc", "master"], ["../bad", "cc", "master"], ["a/..", "cc", "master"],
                    [REPO, "cc.lock", "master"], [REPO, "c c", "master"],
                    [REPO, "cc", "ma..ster"], [REPO, "cc", "-bad"], [REPO, "cc", "HEAD"]):
            with self.subTest(bad=bad):
                rc, out, err = self.invoke(*bad)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(loopstatement.VERB_USAGE, err)
        rc, out, err = self.invoke(REPO, "cc", "master", env={"FLEET_FETCH_TIMEOUT": "0"})
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("FLEET_FETCH_TIMEOUT", err)

    def _install_git_wrapper(self, fake_bin: str, target_url: str, local_origin: str) -> None:
        """A fixture ``git`` wrapper that redirects ``target_url`` explicitly to ``local_origin``."""
        real_git = shutil.which("git")
        assert real_git is not None
        wrapper = os.path.join(fake_bin, "git")
        with open(wrapper, "w") as f:
            f.write(
                "#!/bin/sh\n"
                "set -eu\n"
                f"real_git={shlex.quote(real_git)}\n"
                f"target={shlex.quote(target_url)}\n"
                f"local_origin={shlex.quote(local_origin)}\n"
                'for arg in "$@"; do\n'
                '  if [ "$arg" = "$target" ]; then set -- "$@" "$local_origin"; else set -- "$@" "$arg"; fi\n'
                '  shift\n'
                "done\n"
                'exec "$real_git" "$@"\n'
            )
        os.chmod(wrapper, stat.S_IRWXU)

    def test_shim_works_from_any_directory_without_coordinator_state_gh_or_repo_side_effects(self) -> None:
        now = time.time()
        st = self.live_statement(
            command="env OCANNL_BACKEND=cc tools/test-run.sh run @runtest",
            written=loopstatement.utc(now - 30),
            valid_until=loopstatement.utc(now + 1800),
        )
        live_sha = self.publish_direct(st)
        fake_bin = os.path.join(self.dir, "fake-bin")
        empty_home = os.path.join(self.dir, "empty-home")
        non_git_cwd = os.path.join(self.dir, "non-git")
        caller_repo = os.path.join(self.dir, "caller-repo")
        for d in (fake_bin, empty_home, non_git_cwd, caller_repo):
            os.makedirs(d)
        self._install_git_wrapper(fake_bin, f"https://github.com/{REPO}.git", self.origin)
        for tool in ("gh", "ssh"):
            path = os.path.join(fake_bin, tool)
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\necho 'must not call {tool}' >&2\nexit 99\n")
            os.chmod(path, stat.S_IRWXU)
        git(caller_repo, "init", "-q")
        git(caller_repo, "commit", "-q", "--allow-empty", "-m", "caller work")
        refs_before = git(caller_repo, "for-each-ref")
        objs_before = sorted(os.path.join(r, fn) for r, _, fs in os.walk(os.path.join(caller_repo, ".git", "objects")) for fn in fs)

        base_env = {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "HOME": empty_home,
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "GIT_DEFAULT_HASH": "sha256",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "safe.bareRepository",
            "GIT_CONFIG_VALUE_0": "explicit",
        }
        # 1. From a non-git directory with zero coordinator state, no gh and no ssh.
        done = subprocess.run(
            [SCRIPT, "execution", "loop-statement", REPO, "cc", "master"],
            cwd=non_git_cwd, env=base_env, capture_output=True, text=True, check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stderr)
        facts = self.parse_facts(done.stdout)
        self.assertEqual(facts["commit"], live_sha)
        self.assertEqual(facts["cmd"], "env OCANNL_BACKEND=cc tools/test-run.sh run @runtest")
        self.assertEqual((facts["wave"], facts["loop"], facts["judged-sha"], facts["judged-verdict"]),
                         ("wv", "cc", self.sha["G"], "pass"))
        self.assertEqual(os.listdir(non_git_cwd), [], "no file left in non-git cwd")

        # 2. From inside a caller's git repository (even with GIT_DIR/GIT_WORK_TREE exported):
        # leaves no ref, no FETCH_HEAD, no object and no file in the caller's repository.
        repo_env = {**base_env, "GIT_DIR": os.path.join(caller_repo, ".git"), "GIT_WORK_TREE": caller_repo}
        done2 = subprocess.run(
            [SCRIPT, "execution", "loop-statement", REPO, "cc", "master"],
            cwd=caller_repo, env=repo_env, capture_output=True, text=True, check=False,
        )
        self.assertEqual((done2.returncode, done2.stderr), (0, ""), done2.stderr)
        self.assertEqual(done2.stdout, done.stdout)
        self.assertEqual(git(caller_repo, "for-each-ref"), refs_before)
        self.assertFalse(os.path.exists(os.path.join(caller_repo, ".git", "FETCH_HEAD")))
        self.assertEqual(git(caller_repo, "status", "--porcelain"), "")
        objs_after = sorted(os.path.join(r, fn) for r, _, fs in os.walk(os.path.join(caller_repo, ".git", "objects")) for fn in fs)
        self.assertEqual(objs_after, objs_before, "no object added to caller's repository")

    def test_inherited_git_config_rewrites_cannot_redirect_to_stale_live_mirror(self) -> None:
        now = time.time()
        # Real remote has a withdrawn (stopped) statement.
        stopped = self.live_statement(state="stopped", valid_until="", why="release", written=loopstatement.utc(now - 10))
        self.publish_direct(stopped)
        # Stale local mirror holds an unexpired live statement.
        mirror = os.path.join(self.dir, "stale-mirror")
        git(self.dir, "clone", "-q", "--bare", self.origin, mirror)
        live_st = self.live_statement(written=loopstatement.utc(now - 30), valid_until=loopstatement.utc(now + 1800))
        tree = git(mirror, "rev-parse", f"{self.sha['G']}^{{tree}}")
        live_commit = git(mirror, "commit-tree", tree, "-p", self.sha["G"], stdin=loopstatement.render(live_st))
        git(mirror, "update-ref", REF, live_commit)

        fake_bin = os.path.join(self.dir, "mirror-bin")
        empty_home = os.path.join(self.dir, "mirror-home")
        os.makedirs(fake_bin)
        os.makedirs(empty_home)
        self._install_git_wrapper(fake_bin, f"https://github.com/{REPO}.git", self.origin)
        global_cfg = os.path.join(empty_home, ".gitconfig")
        with open(global_cfg, "w") as f:
            f.write(f"[url \"{mirror}\"]\n\tinsteadOf = {self.origin}\n\tinsteadOf = https://github.com/{REPO}.git\n")
        env = {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "HOME": empty_home,
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "GIT_CONFIG_GLOBAL": global_cfg,
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": f"url.{mirror}.insteadOf",
            "GIT_CONFIG_VALUE_0": self.origin,
            "GIT_CONFIG_KEY_1": f"url.{mirror}.insteadOf",
            "GIT_CONFIG_VALUE_1": f"https://github.com/{REPO}.git",
            "GIT_CONFIG_PARAMETERS": f"'url.{mirror}.insteadOf={self.origin}'",
        }
        done = subprocess.run(
            [SCRIPT, "execution", "loop-statement", REPO, "cc", "master"],
            cwd=empty_home, env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertIn("the loop stopped (release)", done.stderr)


if __name__ == "__main__":
    unittest.main()

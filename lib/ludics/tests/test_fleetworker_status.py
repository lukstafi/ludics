"""ludics.fleetworker.status (``status --json``, ludics#1165), the board store's ``scan``, lease.py's
``ANCHOR_FACTS`` and takeover's THE PHASE. End to end on this box: the anchor ``local`` over a scratch
state root."""

import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import __main__ as entry
from ludics.fleetworker import boardstore, farside, lease, status, takeover, tiprun, transport
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import UNREACHABLE, Done
from ludics.tests.farwords import words
from ludics.tests.test_fleetworker_registry import plant

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(CHECKOUT, "issue-wave", "scripts", "fleet-worker.sh")
TOKEN = "SEKRIT-6f1c2e9a-token"
TASK_KEYS = ["task", "updated_at", "state", "state_word", "phase", "issue", "repository", "pr", "merge", "branch",
             "worker", "agent", "agent_host", "exec_hosts", "worktree", "kind", "model", "transport"]


class Phase(unittest.TestCase):
    """THE PHASE (takeover's header): a row's state word, and nothing else of the row."""

    def test_live_words_are_active_and_done_words_are_themselves(self) -> None:
        for word in takeover.LIVE_STATES:
            self.assertEqual(takeover.phase_of({"state": f"{word.upper()}; round 2"}), "active", word)
        for word in takeover.DONE_STATES:
            self.assertEqual(takeover.phase_of({"state": f"{word.capitalize()}."}), word, word)
        self.assertEqual(takeover.phase_of({"state": "MERGED 37a9539b; issue closed;"}), "merged")
        self.assertEqual(takeover.phase_of({"state": "merged #1137 at 9d68"}), "merged")
        self.assertEqual(takeover.PHASES, ("active", "merged", "done", "closed", "dropped", "unknown"))

    def test_anything_else_is_unknown_never_a_guess(self) -> None:
        for fields in ({"state": "done-merged"}, {"state": "not launched (cutoff)"}, {"state": ""},
                       {"state": "dropped…"}, {"pr": "4"}, {},
                       {"state": "done-merged", "merge": "afff7322" * 5}):  # a merge SHA moves nothing
            self.assertEqual(takeover.phase_of(fields), "unknown", fields)

    def test_status_is_read_only_on_a_row_with_no_state(self) -> None:
        self.assertEqual(takeover.phase_of({"status": "done"}), "done")
        self.assertEqual(takeover.phase_of({"state": "reviewing", "status": "merged"}), "active")
        self.assertEqual(takeover.phase_of({"state": "", "status": "merged"}), "unknown")


class Anchor(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-status-test."))
        self.env = {"FLEET_ANCHOR": "local", "FLEET_ANCHOR_STATE": self.root, "FLEET_SKILLS_REPO": CHECKOUT,
                    "FLEET_BOXES": "local", "PATH": os.environ.get("PATH", ""), "HOME": self.root}
        self.cfg = load_config(SCRIPT, self.env, host="testbox")

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def row(self, wave: str, task: str, **fields: str) -> None:
        payload = {"wave": wave, "create": True, "new_row": True, "task": task,
                   "fields": [[k, v] for k, v in fields.items()]}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(boardstore.run(["-", self.root, "set", "coord", json.dumps(payload)]), 0)

    def stamp(self, wave: str, at: str) -> None:
        path = os.path.join(self.root, "boards", f"{wave}.json")
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        doc["updated_at"] = at
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def write(self, name: str, text: str) -> None:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def status(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):  # HOME is the scratch root: no coordinator identity
            try:
                rc = status.cmd_status_json(self.cfg, ["--json", *args])
            except cli.Exit as exc:
                rc = exc.rc
        return rc, out.getvalue()

    def document(self, *args: str, rc: int = 0) -> dict[str, Any]:
        got, out = self.status(*args)
        self.assertEqual(got, rc, out)
        return json.loads(out)

    def scan(self, payload: dict[str, Any]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = boardstore.run(["-", self.root, "scan", "x", json.dumps(payload)])
        return rc, out.getvalue(), err.getvalue()


class Scan(Anchor):
    """The board store's ``scan`` action (boardstore's header)."""

    def test_every_board_in_name_order_and_a_corrupt_one_is_refused_not_fatal(self) -> None:
        self.row("w2", "t", state="merged")
        self.row("w1", "t", status="done")  # a legacy row
        self.write("boards/bad.json", "{")
        self.write("boards/.board-tmp123", "{")         # a writer's temporary
        self.write("boards/notes.txt", "x")
        self.write("boards/-x.json", "{}")               # outside the wave grammar
        os.mkfifo(os.path.join(self.root, "boards", "fifo.json"))  # read, it would block the scan
        os.symlink("w1.json", os.path.join(self.root, "boards", "link.json"))  # a link to a board is read
        rc, out, err = self.scan({"since_hours": None})
        self.assertEqual((rc, err), (0, ""))
        got = json.loads(out)
        self.assertEqual([b["wave"] for b in got["boards"]], ["w1", "w2"])
        self.assertEqual([r["wave"] for r in got["refused"]], ["bad", "fifo", "link"])
        self.assertIn("is not a valid board", got["refused"][0]["why"])
        self.assertIn("fifo.json is no regular file", got["refused"][1]["why"])
        self.assertIn("not board version 1 of wave link", got["refused"][2]["why"])  # its wave names the file
        self.assertEqual(out.count("\n"), 1)

    def test_the_window_is_inclusive_against_the_anchors_clock(self) -> None:
        for wave, at in (("before", "2026-11-17T09:59:59Z"), ("at", "2026-11-17T10:00:00Z"), ("after", "2026-11-17T10:00:01Z")):
            self.row(wave, "t", state="launched")
            self.stamp(wave, at)
        now = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)
        with mock.patch.object(boardstore, "now_utc", return_value=now):
            got = json.loads(self.scan({"since_hours": 2})[1])
            self.assertEqual([b["wave"] for b in got["boards"]], ["after", "at"])
            got = json.loads(self.scan({"since_hours": 2.0 + 1 / 3600})[1])  # fractional hours
            self.assertEqual([b["wave"] for b in got["boards"]], ["after", "at", "before"])
            self.assertEqual(len(json.loads(self.scan({"since_hours": 1e300})[1])["boards"]), 3)
            self.stamp("at", "yesterday")
            got = json.loads(self.scan({"since_hours": 2})[1])
            self.assertEqual([b["wave"] for b in got["boards"]], ["after"])
            self.assertEqual([r["wave"] for r in got["refused"]], ["at"])
            self.assertIn("no %Y-%m-%dT%H:%M:%SZ stamp", got["refused"][0]["why"])
            got = json.loads(self.scan({"since_hours": None})[1])  # no window reads no stamp
            self.assertEqual(len(got["boards"]), 3)

    def test_no_boards_is_none_and_a_root_or_boards_that_is_no_directory_refuses(self) -> None:
        self.assertEqual(self.scan({"since_hours": None})[:2], (0, '{"boards": [], "refused": []}\n'))
        self.write("boards", "a file")
        self.assertEqual(self.scan({"since_hours": None})[0], 1)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = boardstore.run(["-", os.path.join(self.root, "boards"), "scan", "x", '{"since_hours": null}'])
        self.assertEqual(rc, 1, "a root that is a file")
        self.assertIn("is not a directory", err.getvalue())

    def test_the_window_must_be_a_positive_finite_number(self) -> None:
        for since in (0, -1, True, "2", float("inf"), [1]):
            rc, _, err = self.scan({"since_hours": since})
            self.assertEqual(rc, 1, since)
            self.assertIn("since_hours must be a positive finite number", err)


class Document(Anchor):
    """THE DOCUMENT (status.py's header) end to end."""

    def fixture(self) -> None:
        self.row("wave-old", "#603", status="merged #12")  # a board before #810
        self.row("wave-new", "t1", state="implementing", issue="o/r#1", repository="o/r", pr="5", branch="b",
                 worker="w1", agent="a1", agent_host="mac-studio", exec_hosts="mac-studio, rog none", worktree="/w",
                 kind="claude", model="opus", transport="native", standing="x", brief="/b")
        self.row("wave-new", "t2", state="done-merged", merge="0123abc")
        self.write("leases/l1/lease", f"host=box/session-1\ntoken={TOKEN}\nsince=2026-11-17T09:48:55Z\nrepo=o/r\nrepo=o/s\n")

    def test_the_documents_shape(self) -> None:
        self.fixture()
        doc = self.document()
        self.assertEqual(list(doc), ["version", "anchor", "generated_at", "since_hours", "leases", "halt",
                                     "waves", "executions", "errors"])
        self.assertEqual((doc["version"], doc["anchor"], doc["since_hours"]), (2, "local", None))
        self.assertEqual(doc["leases"], [{"host": "box/session-1", "since": "2026-11-17T09:48:55Z",
                                          "repositories": ["o/r", "o/s"], "halt": None}])
        self.assertEqual((doc["halt"], doc["executions"], doc["errors"]), (None, [], []))
        self.assertEqual([w["wave"] for w in doc["waves"]], ["wave-new", "wave-old"])
        new = doc["waves"][0]
        self.assertEqual(list(new), ["wave", "created_at", "created_by", "updated_at", "notes", "tasks"])
        self.assertEqual(new["created_by"], "coord")
        t1, t2 = new["tasks"]
        self.assertEqual(list(t1), [*TASK_KEYS, "interventions", "routine_answers", "relaunches"])
        self.assertEqual({k: t1[k] for k in ("state", "state_word", "phase", "exec_hosts", "agent", "pr")},
                         {"state": "implementing", "state_word": "implementing", "phase": "active",
                          "exec_hosts": [], "agent": "a1", "pr": "5"})  # the row's stored hosts are not read
        self.assertNotIn("standing", t1)  # a closed projection
        self.assertEqual({k: t2[k] for k in ("state", "state_word", "phase", "merge", "issue", "exec_hosts")},
                         {"state": "done-merged", "state_word": None, "phase": "unknown", "merge": "0123abc",
                          "issue": None, "exec_hosts": []})
        old = doc["waves"][1]["tasks"][0]
        self.assertEqual((old["state"], old["state_word"], old["phase"]), ("merged #12", "merged", "merged"))

    def test_exec_hosts_are_the_placements_and_the_open_records_never_the_stored_text(self) -> None:
        """ludics#1646 (takeover's THE EXECUTION HOSTS): a stored host whose leg reservation failed is not
        listed; a held one is, once its record is open; the registry unread leaves the placements alone."""
        def pairs(*boxes: str) -> str:
            return json.dumps([{"box": box, "path": f"/{box}"} for box in boxes])

        def record(host: str, wave: str = "w", worker: str = "w1", state: str = "running") -> dict[str, Any]:
            return {"request_id": f"{wave}-{worker}-{host}", "state": state,
                    "request": {"wave": wave, "worker": worker, "execution_host": host}}

        self.row("w", "t1", worker="w1", exec_hosts="mac, rog, stale", placements=pairs("mac"))
        self.row("w", "t1", unconfirmed_placements=pairs("rog", "tuf"))
        self.row("w", "t2", exec_hosts="stale")
        records = [record("tuf"), record("minix"), record("mac"), record("a", wave="x"), record("b", worker="w2"),
                   record("c", state="concluded")]
        for done, rc, want in ((Done(0, json.dumps(records)), 0, ["mac", "tuf", "minix"]), (Done(1, ""), 3, ["mac"])):
            with self.subTest(rc=rc), mock.patch.object(status, "listing", return_value=done):
                tasks = self.document(rc=rc)["waves"][0]["tasks"]
                self.assertEqual([task["exec_hosts"] for task in tasks], [want, []])

    def test_the_comparison_fields_read_as_stored(self) -> None:
        fields = {
            "tier": "D2", "source": "o/r#17", "model": "sol", "reassignment_reason": "Needs a local checkout", "launched_at": "2026-11-17T09:48:55Z",
            "planner": "fable", "planner_effort": "high",
            "interventions": "2", "routine_answers": "5", "relaunches": "1",
            "counted_from": "2026-11-17T10:00:00Z", "interventions_from": "2026-11-17T10:01:00Z",
            "routine_answers_from": "2026-11-17T10:02:00Z", "relaunches_from": "2026-11-17T10:03:00Z",
        }
        self.row("w", "t1", planning="paired", plan_dir="/plans/w-1")
        self.row("w", "t1", plan_dir="/plans/w-1", **fields)
        self.row("w", "t2", state="pending")
        doc = self.document()
        self.assertEqual(doc["version"], 2)
        counted, fresh = doc["waves"][0]["tasks"]
        self.assertEqual({key: counted[key] for key in fields if key in counted}, fields)
        self.assertEqual({key: fresh[key] for key in ("interventions", "routine_answers", "relaunches")},
                         {"interventions": "0", "routine_answers": "0", "relaunches": "0"})
        self.assertEqual(set(fresh) - set(TASK_KEYS), {"interventions", "routine_answers", "relaunches"})

    def test_the_comparison_fields_are_absent_on_a_legacy_row(self) -> None:
        at = "2026-11-17T09:48:55Z"
        self.write("boards/w.json", json.dumps({
            "board": 1, "wave": "w", "created_at": at, "created_by": "coord", "updated_at": at, "notes": {},
            "tasks": [{"task": "t1", "fields": {"status": "merged"}, "updated_at": at}], "log": [],
        }))
        task = self.document()["waves"][0]["tasks"][0]
        self.assertEqual(list(task), TASK_KEYS)

    def test_since_selects_boards(self) -> None:
        self.fixture()
        self.stamp("wave-old", "2026-01-01T00:00:00Z")
        doc = self.document("--since", "24")
        self.assertEqual((doc["since_hours"], [w["wave"] for w in doc["waves"]]), (24.0, ["wave-new"]))

    def test_halt_absent_empty_text_and_unread(self) -> None:
        self.assertIsNone(self.document()["halt"])
        self.assertEqual(self.document()["leases"], [])  # no lease
        self.write("HALT", "")
        self.assertEqual(self.document()["halt"], "")
        legacy = "2026-11-01T00:00:00Z regressed: x | y $(z)\nupdate 2026-11-02T00:00:00Z more\n"
        self.write("HALT", legacy)
        self.assertEqual(self.document()["halt"], legacy.rstrip("\n"))  # $(cat)'s text, verbatim
        os.unlink(os.path.join(self.root, "HALT"))
        os.makedirs(os.path.join(self.root, "HALT"))
        doc = self.document(rc=3)
        self.assertIsNone(doc["halt"])
        self.assertEqual([e["source"] for e in doc["errors"]], ["halt"])

    def test_each_lease_carries_its_own_halt_beside_the_fleet_wide_one(self) -> None:
        self.fixture()
        self.write("leases/l2/lease", f"host=box/session-2\ntoken={TOKEN}2\nsince=2026-11-18T00:00:00Z\nrepo=o/t\n")
        wave = "2026-11-18T01:00:00Z id=g1 o/t red\nupdate 2026-11-18T02:00:00Z still red"
        self.write("leases/l2/HALT", wave + "\n")
        self.write("HALT", "2026-11-18T03:00:00Z id=g2 anchor disk full\n")
        doc = self.document()
        self.assertEqual(doc["halt"], "2026-11-18T03:00:00Z id=g2 anchor disk full")
        self.assertEqual([(held["repositories"], held["halt"]) for held in doc["leases"]], [(["o/r", "o/s"], None), (["o/t"], wave)])
        os.unlink(os.path.join(self.root, "leases", "l2", "HALT"))
        os.makedirs(os.path.join(self.root, "leases", "l2", "HALT"))
        doc = self.document(rc=3)
        self.assertEqual([(e["source"], "o/t" in e["why"]) for e in doc["errors"]], [("halt", True)])
        self.assertNotIn(TOKEN, json.dumps(doc))

    def test_an_unreadable_lease_and_a_corrupt_board_are_errors_and_exit_3(self) -> None:
        self.fixture()
        os.makedirs(os.path.join(self.root, "boards", "dir.json"))
        shutil.rmtree(os.path.join(self.root, "leases"))
        self.write("leases", "")
        doc = self.document(rc=3)
        self.assertIsNone(doc["leases"])
        self.assertEqual([(e["source"], e.get("wave")) for e in doc["errors"]], [("lease", None), ("board", "dir")])
        self.assertEqual(len(doc["waves"]), 2, "the scan went on past the refused board")

    def test_executions_are_the_compact_active_listing_and_carry_no_token(self) -> None:
        record = {"request_id": "r1", "state": "running", "lease_token": TOKEN, "history": [{"t": TOKEN}],
                  "request": {"wave": "w", "execution_host": "rog"}}
        with mock.patch.object(status, "listing", return_value=Done(0, json.dumps([record]))) as listed:
            doc = self.document()
        listed.assert_called_once_with(self.cfg, options={"active": True, "compact": True})
        self.assertEqual(doc["executions"], [{"request_id": "r1", "state": "running",
                                              "request": {"wave": "w", "execution_host": "rog"}}])
        with mock.patch.object(status, "listing", return_value=Done(1, "")):
            doc = self.document(rc=3)
        self.assertIsNone(doc["executions"])
        self.assertEqual(doc["errors"], [{"source": "executions", "why": "the registry listing exited 1"}])

    def records(self) -> None:
        """Two records through the registry's own writer (``plant``): ``open`` reserved, ``shut``
        concluded, each holding the coordinator's token as its ``lease_token``."""
        plant(self.root, TOKEN)
        with open(os.path.join(self.root, "executions", "open.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["lease_token"], TOKEN, "the fixture holds the token the listing must drop")

    def test_the_real_registry_lists_open_records_without_their_token(self) -> None:
        self.records()
        doc = self.document()
        self.assertEqual([r["request_id"] for r in doc["executions"]], ["open"])  # the concluded one is not
        self.assertFalse({"lease_token", "history"} & set(doc["executions"][0]))
        self.assertEqual(doc["executions"][0]["state"], "reserved")

    def test_three_anchor_calls_whatever_the_number_of_boards(self) -> None:
        def calls() -> int:
            with mock.patch.object(transport, "run", wraps=transport.run) as run:
                self.document()
            return run.call_count

        self.row("w0", "t", state="merged")
        self.assertEqual(calls(), 3)
        for n in range(1, 6):
            self.row(f"w{n}", "t", state="merged")
        self.assertEqual(calls(), 3)

    def test_an_anchor_that_does_not_answer_prints_nothing_and_exits_4(self) -> None:
        err = io.StringIO()
        with mock.patch.object(transport, "run", return_value=Done(UNREACHABLE, "")), contextlib.redirect_stderr(err):
            rc, out = self.status()
        self.assertEqual((rc, out, err.getvalue()), (4, "", "STATUS UNREACHABLE local\n"))
        refused = Done(UNREACHABLE, "", unresolved="Could not resolve hostname hub: why")
        with mock.patch.object(status.lease, "run_on", return_value=refused), contextlib.redirect_stderr(err):
            self.assertEqual(self.status(), (4, ""))
        self.assertIn("\nSTATUS UNRESOLVED local (ssh: Could not resolve hostname hub: why; ", err.getvalue())

    def test_the_token_appears_nowhere_end_to_end(self) -> None:
        """Through fleet-worker.sh's own entry (scripts/py -m ludics.fleetworker), stdout and stderr."""
        self.fixture()
        self.records()
        self.write("HALT", "halted\n")
        done = subprocess.run([os.path.join(CHECKOUT, "scripts", "py"), "-m", "ludics.fleetworker", SCRIPT,
                               "status", "--json"], env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        doc = json.loads(done.stdout)
        self.assertEqual(doc["leases"][0]["host"], "box/session-1")
        self.assertEqual([r["request_id"] for r in doc["executions"]], ["open"])
        self.assertNotIn(TOKEN, done.stdout + done.stderr)
        self.assertNotIn("token", done.stdout)


class AnchorFacts(unittest.TestCase):
    """lease.py's ``ANCHOR_FACTS`` protocol, read fail-closed."""

    def test_the_protocol(self) -> None:
        parse = lease.parse_anchor_facts
        self.assertEqual(parse("halt=absent\nleases=absent\n"), lease.AnchorFacts(lease.Halt("absent"), []))
        got = parse("halt=present 2\nline 1\nleases=absent\nleases=present\n"
                    "lease\nhost=h/s\nsince=\nrepos=o/a o/b\nhalt=present 1\n\nlease\nhost=\nsince=now\nrepos=o/c\nhalt=unread\n")
        self.assertEqual(got.halt, lease.Halt("present", "line 1\nleases=absent"))  # a halt's text is its counted lines
        self.assertEqual(got.leases, [lease.LeaseFacts("h/s", None, ["o/a", "o/b"], lease.Halt("present", "")),
                                      lease.LeaseFacts(None, "now", ["o/c"], lease.Halt("unread"))])
        self.assertIsNone(parse("halt=unread\nleases=unread\n").leases)
        for off in ("", "leases=absent\n", "halt=absent\n", "halt=absent\nleases=absent\nmore", "halt=maybe\nleases=absent\n",
                    "halt=present 2\none\n", "halt=absent\nleases=present\nlease\nhost=h\nsince=s\ntoken=x\nhalt=absent\n",
                    "halt=absent\nleases=present\nlease\nhost=h\nsince=s\nrepos=o/a\n", "halt=absent\nleases=absent\nlease\n"):
            got = parse(off)
            self.assertEqual((got.leases, got.halt.state), (None, "unread"), off)
            self.assertIn("not the lease/halt protocol", got.why)


def lease_scan(root: str, token: str = "") -> list[str]:
    """lease.py's ``lease_scan`` over the state root ``root``, under every bash this box has (they must
    agree): its status, THE LEASE FACTS' lines, the caller's lease id (``mine=``), then
    ``leases_read``'s status."""
    script = (f"ANCHOR_STATE={shlex.quote(root)}\n" + lease.LEASES
              + 'lease_scan "$1"; echo "scan=$?"; printf %s "$lease_facts_out"; echo "mine=${lease_mine##*/}"\n'
              + 'leases_read; echo "read=$?"\n')
    outs = {subprocess.run([bash, "-c", script, "lease-scan", token], capture_output=True, text=True,
                           check=True, errors="surrogateescape").stdout
            for bash in ("bash", "/bin/bash") if shutil.which(bash)}
    if len(outs) != 1:
        raise AssertionError(outs)
    return outs.pop().splitlines()


class LeaseFactsShell(unittest.TestCase):
    """lease.py's THE ABSENCE RULE and THE LEASE FACTS (``lease_scan``, ludics#1462), the shell itself
    over a scratch state root."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-lease-facts."))
        self.leases = os.path.join(self.root, "leases")

    def tearDown(self) -> None:
        for path, dirs, _ in os.walk(self.root):
            for name in dirs:
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(path, name), 0o755)
        os.chmod(self.root, 0o755)
        shutil.rmtree(self.root)

    def lease(self, name: str, text: str | bytes) -> None:
        os.makedirs(os.path.join(self.leases, name), exist_ok=True)
        with open(os.path.join(self.leases, name, "lease"), "wb") as f:
            f.write(text.encode() if isinstance(text, str) else text)

    def test_each_entry_reads_is_unread_or_is_nothing(self) -> None:
        self.assertEqual(lease_scan(self.root), ["scan=0", "mine=", "read=0"], "no leases directory is no leases")
        self.lease("a", "host=h one\ntoken=SEKRIT\nsince=2026-12-05T00:00:00Z\nrepo=o/a\nrepo=o/b\n")
        os.makedirs(os.path.join(self.leases, "b"))
        os.symlink("../a/lease", os.path.join(self.leases, "b", "lease"))   # a link to a readable lease reads
        os.makedirs(os.path.join(self.leases, "empty"))
        with open(os.path.join(self.leases, ".claim.1"), "w"):                 # a claim's staging file is no lease
            pass
        live = ["live\ta\th one\t2026-12-05T00:00:00Z\to/a\to/b", "live\tb\th one\t2026-12-05T00:00:00Z\to/a\to/b"]
        self.assertEqual(lease_scan(self.root, "SEKRIT"), ["scan=0", *live, "mine=a", "read=0"],
                         "the token never leaves the file, an empty directory is nothing")
        self.assertEqual(lease_scan(self.root, "other")[-2], "mine=", "a token no lease holds is no lease")
        os.makedirs(os.path.join(self.leases, "dangling"))
        os.symlink("nowhere", os.path.join(self.leases, "dangling", "lease"))
        os.makedirs(os.path.join(self.leases, "dir", "lease"))
        with open(os.path.join(self.leases, "file"), "w"):                     # an entry that is no directory
            pass
        os.symlink("nowhere", os.path.join(self.leases, "link"))
        self.lease("crlf", "host=h\r\ntoken=t\r\nrepo=o/c\r\n")              # what splitlines() read, the shell cannot
        self.lease("cr", "host=h\rrepo=o/c\r")
        self.lease("sep", "host=h\nrepo=o/c\u2028repo=o/d\n")
        self.lease("bad", b"host=\xff\nrepo=o/c\n")
        self.lease("nul", b"host=h\ntoken=t\nsince=s\nrepo=o/a\x00b\n")       # the shell's read drops a NUL unseen
        # THE LEASE GRAMMAR is a closed list: each spelling off it is unread, never read leniently.
        off = {"tab": "host=h\tone\ntoken=t\nsince=s\nrepo=o/c\n", "twohosts": "host=h\nhost=g\ntoken=t\nsince=s\nrepo=o/c\n",
               "twotokens": "host=h\ntoken=A\ntoken=B\nsince=s\nrepo=o/c\n", "notoken": "host=h\ntoken=\nsince=s\nrepo=o/c\n",
               "blanktoken": "host=h\ntoken=\ntoken=B\nsince=s\nrepo=o/c\n", "nosince": "host=h\ntoken=t\nrepo=o/c\n",
               "norepo": "host=h\ntoken=t\nsince=s\n", "spaced": "host=h\ntoken=t\nsince=s\nrepo=o/a o/b\n",
               "glob": "host=h\ntoken=t\nsince=s\nrepo=o/*\n", "deep": "host=h\ntoken=t\nsince=s\nrepo=o/a/b\n",
               "half": "host=h\ntoken=t\nsince=s\nrepo=o/\n", "key": "host=h\ntoken=t\nsince=s\nrepo=o/c\nowner=x\n",
               "blankline": "host=h\ntoken=t\n\nsince=s\nrepo=o/c\n", "zero": ""}
        for name, text in off.items():
            self.lease(name, text)
        unread = sorted(["bad", "cr", "crlf", "dangling", "dir", "file", "link", "nul", "sep", *off])
        self.assertEqual(lease_scan(self.root, "SEKRIT"),
                         ["scan=0", *live, *[f"unread\t{name}" for name in unread], "mine=a", "read=1"])

    def test_a_name_that_is_no_lease_id_frames_nothing(self) -> None:
        for name in ("old\tcopy", "old\ncopy", "-x", "_x", "\u00e9"):
            self.lease(name, "host=h\ntoken=t\nsince=s\nrepo=o/c\n")
        self.assertEqual(lease_scan(self.root, "t"), ["scan=0", *["unread\t"] * 5, "mine=", "read=1"])

    def test_what_cannot_be_searched_is_unread_never_nothing(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root searches every directory")
        self.lease("a", "host=h\ntoken=t\nsince=s\nrepo=o/a\n")
        self.lease("u", "host=h\ntoken=u\nsince=s\nrepo=o/u\n")
        os.makedirs(os.path.join(self.leases, "closed"))
        os.chmod(os.path.join(self.leases, "u", "lease"), 0)
        os.chmod(os.path.join(self.leases, "closed"), 0)
        self.assertEqual(lease_scan(self.root, "u"), ["scan=0", "live\ta\th\ts\to/a", "unread\tclosed", "unread\tu",
                                                       "mine=", "read=1"], "the caller's own lease unread is no lease of it")
        os.chmod(self.leases, 0)
        self.assertEqual(lease_scan(self.root, "t"), ["scan=1", "mine=", "read=1"], "a leases directory that cannot be searched")
        os.chmod(self.leases, 0o755)
        os.chmod(os.path.join(self.leases, "closed"), 0o755)
        shutil.rmtree(self.leases)
        os.chmod(self.root, 0o600)
        self.assertEqual(lease_scan(self.root, "t"), ["scan=1", "mine=", "read=1"],
                         "nothing at the leases path of a state root that cannot be searched is not nothing")
        os.chmod(self.root, 0o755)
        gone = os.path.join(self.root, "gone")
        self.assertEqual(lease_scan(gone, "t"), ["scan=0", "mine=", "read=0"], "a state root absent from a searchable parent")
        self.assertEqual(lease_scan(gone + "//", "t"), ["scan=0", "mine=", "read=0"], "...its trailing slashes dropped")
        os.chmod(self.root, 0o600)
        self.assertEqual(lease_scan(gone, "t"), ["scan=1", "mine=", "read=1"], "...but not from one that cannot be searched")
        os.chmod(self.root, 0o755)
        self.assertEqual(lease_scan("gone", "t"), ["scan=1", "mine=", "read=1"],
                         "a relative state root has no parent to trust: with no leases directory it is unread")

    def anchor(self, script: str, *args: str, bashes: tuple[str, ...] = ("bash", "/bin/bash"),
               bindir: str = "") -> tuple[int, str]:
        """``script`` over this state root after the far side's helpers, under every bash this box has
        (they must agree; a script that changes the state names one), ``bindir`` first on its PATH:
        its status and output."""
        path = (bindir + os.pathsep if bindir else "") + os.environ["PATH"]
        outs = {(done.returncode, done.stdout + done.stderr)
                for bash in bashes if shutil.which(bash)
                for done in [subprocess.run([bash, "-c", farside.HELPERS + script, "anchor", *args],
                                            env={**os.environ, "STATE": self.root, "ANCHOR_STATE": self.root, "BOX": "test",
                                                 "PATH": path},
                                            capture_output=True, text=True, check=False, errors="surrogateescape")]}
        if len(outs) != 1:
            raise AssertionError(outs)
        return outs.pop()

    def test_every_reader_takes_the_scans_facts(self) -> None:
        """THE ONE LEASE READER (ludics#1549): the caller's lease, a repository's holder, a set and the
        listings, each from ``lease_scan``."""
        self.lease("a", "host=h one\ntoken=SEKRIT\nsince=s1\nrepo=o/a\nrepo=o/b\n")
        self.lease("b", "host=h2\ntoken=other\nsince=s2\nrepo=o/c\n")
        self.assertEqual(self.anchor(lease.COORDINATOR, "SEKRIT"),
                         (0, "COORDINATOR: you, h one since s1 [o/a o/b]\nCOORDINATOR: h2 since s2 [o/c] (not you)\n"))
        self.assertEqual(self.anchor(lease.COORDINATOR, "nobody")[0], 1)
        gate = ("LAUNCH", "t", "0", "SEKRIT", "6")
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, *gate, "o/b"), (0, ""))
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, *gate, "o/c"),
                         (1, "LAUNCH REFUSED t: o/c is in the lease of h2 since s2 [o/c] -- adopt that lease with"
                             " `fleet-worker.sh claim --take --repos o/c` only if its coordinator is gone\n"))
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, *gate, "o/a/x")[1].split(" -- ")[0],
                         "LAUNCH REFUSED t: o/a/x is not in your lease [o/a o/b]", "a repository matches a whole field")
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, "LAUNCH", "t", "0", "nobody", "6", "o/c")[0], 6)
        facts = self.anchor(lease.ANCHOR_FACTS)
        self.assertEqual(facts[0], 0)
        self.assertEqual(lease.parse_anchor_facts(facts[1]).leases,
                         [lease.LeaseFacts("h one", "s1", ["o/a", "o/b"], lease.Halt("absent")),
                          lease.LeaseFacts("h2", "s2", ["o/c"], lease.Halt("absent"))])
        self.assertNotIn("SEKRIT", facts[1])
        self.assertEqual(self.anchor(lease.RELEASE, "SEKRIT", "5", bashes=("/bin/bash",)),
                         (0, "RELEASED coordinator lease on test: [o/a o/b]\n"))
        self.assertEqual(self.anchor(lease.RELEASE, "SEKRIT", "5"), (0, "RELEASE: you hold no lease\n"))

    def test_named_release_preserves_identity_and_order(self) -> None:
        header = "host=h one\ntoken=T\nsince=s1\n"
        self.lease("a", header + "repo=O/A\nrepo=o/Ab\nrepo=o/c\n")

        def release_one(repo: str) -> int:
            return self.anchor(lease.RELEASE, "T", "5", repo, bashes=("/bin/bash",))[0]

        self.assertEqual(release_one("o/missing"), 1)
        self.assertEqual(release_one("o/a"), 0)
        with open(os.path.join(self.leases, "a", "lease"), encoding="utf-8") as f:
            self.assertEqual(f.read(), header + "repo=o/Ab\nrepo=o/c\n")
        self.assertEqual(release_one("o/c"), 0)
        self.assertEqual(release_one("o/ab"), 0)
        self.assertEqual(os.listdir(self.leases), [])

    def test_named_release_keeps_the_lease_if_rename_fails(self) -> None:
        before = "host=h\ntoken=T\nsince=s1\nrepo=o/a\nrepo=o/b\n"
        self.lease("a", before)
        bindir = os.path.join(self.root, "bin")
        os.mkdir(bindir)
        mv = os.path.join(bindir, "mv")
        with open(mv, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nprintf "%s\\n" "${2%/*}" > "$STATE/staged-in"\nexit 1\n')
        os.chmod(mv, 0o755)
        done = self.anchor(lease.RELEASE, "T", "5", "o/a", bashes=("/bin/bash",), bindir=bindir)
        self.assertEqual(done[0], 1)
        self.assertIn("RELEASE FAILED: could not write the lease", done[1])
        with open(os.path.join(self.root, "staged-in"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), os.path.join(self.leases, "a"))
        with open(os.path.join(self.leases, "a", "lease"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(self.leases), ["a"])
        self.assertEqual(os.listdir(os.path.join(self.leases, "a")), ["lease"])

    def test_coordinator_names_each_unread_entry_without_listing_partial_ownership(self) -> None:
        self.lease("a", "host=h\ntoken=SEKRIT\nsince=s\nrepo=o/a\n")
        self.lease("bad-1", "token=BAD\n")
        self.lease("bad\nunread fake", "")
        os.symlink("gone", os.path.join(self.leases, "dangling"))
        rc, out = self.anchor(lease.COORDINATOR, "SEKRIT")
        self.assertEqual(rc, 1)
        heading, *entries = out.splitlines()
        self.assertEqual(heading, f"COORDINATOR: cannot read every lease under {self.leases} on test")
        self.assertCountEqual(entries, ["unread bad-1", r"unread $'bad\nunread fake'", "unread dangling"])

    def test_an_unread_lease_is_no_caller_and_no_holder(self) -> None:
        """A lease the scan cannot read is nobody's known lease: whoever's token it holds, the halt
        readers and release refuse it as unknown, and the gate does not name it as a repository's
        holder or say the repository is free (ludics#1549)."""
        self.lease("a", "host=h\ntoken=SEKRIT\nsince=s\nrepo=o/a\n")
        self.lease("bad", b"host=\xff\ntoken=BAD\nsince=s\nrepo=o/x\n")
        with open(os.path.join(self.leases, "bad", "HALT"), "w", encoding="utf-8") as f:
            f.write("2026-12-06T00:00:00Z id=w1 red\n")
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, "LAUNCH", "t", "0", "SEKRIT", "6", "o/x"),
                         (1, f"LAUNCH REFUSED t: o/x is not in your lease [o/a], and a lease under {self.leases} on test"
                             " cannot be read, so whether another holds it is unknown\n"))
        self.assertEqual(self.anchor(lease.ANCHOR_GATE, "LAUNCH", "t", "0", "SEKRIT", "6", "o/a"), (0, ""))
        for token in ("BAD", "nobody"):
            with self.subTest(token=token):
                self.assertEqual(self.anchor(lease.HALTED, token),
                                 (1, f"HALTED: cannot read every lease under {self.leases} on test, so whether your wave's"
                                     " halt stops you is unknown; launches refused\n"))
                self.assertEqual(self.anchor(lease.HALT_GENERATION, token), (0, "halt unread\n"))
                self.assertEqual(self.anchor(tiprun.HALT_READ, *words(tiprun.HALT_READ_ARGS, token=token)), (0, "halt=unread\n"))
                self.assertEqual(self.anchor(lease.RELEASE, token, "5"),
                                 (1, f"RELEASE FAILED: cannot read every lease under {self.leases} on test, so whether"
                                     " you hold one is unknown\n"))
        self.assertEqual(self.anchor(lease.HALTED, "SEKRIT"), (0, "launches open\n"), "the caller's own lease reads")
        self.assertTrue(os.path.isfile(os.path.join(self.leases, "bad", "lease")))
        # The fleet-wide halt stops every caller, so whose lease it is need not be known to read it.
        with open(os.path.join(self.root, "HALT"), "w", encoding="utf-8") as f:
            f.write("2026-12-06T01:00:00Z id=f1 anchor down\n")
        for token in ("BAD", "nobody"):
            with self.subTest(token=token, halt="fleet-wide"):
                self.assertEqual(self.anchor(lease.HALTED, token), (1, "HALTED fleet-wide 2026-12-06T01:00:00Z id=f1 anchor down\n"))
                self.assertEqual(self.anchor(lease.HALT_GENERATION, token), (0, "halt present f1\n"))
                self.assertEqual(self.anchor(tiprun.HALT_READ, *words(tiprun.HALT_READ_ARGS, token=token)), (0, "halt=1\n2026-12-06T01:00:00Z id=f1 anchor down\n"))

    def test_a_token_is_compared_as_written_or_not_at_all(self) -> None:
        """No reader folds or joins a token (ludics#1549): a tab in it, or a second or empty token line,
        puts the lease off THE LEASE GRAMMAR, so no caller's token matches it -- neither a foreign one
        that the folded or joined spelling would equal, nor the writer's own -- and every caller is
        refused as unknown, never "no lease" or "launches open"."""
        self.lease("tab", "host=h\ntoken=A\tB\nsince=s\nrepo=o/t\n")
        self.lease("two", "host=h\ntoken=C\ntoken=D\nsince=s\nrepo=o/u\n")
        self.lease("blank", "host=h\ntoken=\ntoken=E\nsince=s\nrepo=o/v\n")
        before = {name: open(os.path.join(self.leases, name, "lease"), "rb").read() for name in ("tab", "two", "blank")}
        tokens = ("A B", "A\tB", "C D", "C", "D", "E")
        # No halt stands, so nothing but the lease read stops a release: a folded or joined token
        # would remove the lease (dc19d724 released `A<TAB>B`'s to a caller `A B`).
        for token in tokens:
            with self.subTest(token=token, read="release"):
                self.assertEqual(self.anchor(lease.RELEASE, token, "5", bashes=("/bin/bash",)),
                                 (1, f"RELEASE FAILED: cannot read every lease under {self.leases} on test, so whether"
                                     " you hold one is unknown\n"))
        self.assertEqual({name: open(os.path.join(self.leases, name, "lease"), "rb").read() for name in before}, before)
        # Each wave's halt is unknown to any caller, its own writer's included: never "launches open".
        for name in before:
            with open(os.path.join(self.leases, name, "HALT"), "w", encoding="utf-8") as f:
                f.write("2026-12-06T00:00:00Z id=w1 red\n")
        for token in tokens:
            with self.subTest(token=token, read="halted"):
                self.assertEqual(self.anchor(lease.HALTED, token),
                                 (1, f"HALTED: cannot read every lease under {self.leases} on test, so whether your wave's"
                                     " halt stops you is unknown; launches refused\n"))

    def fake_tr(self, fail_on: str = "") -> str:
        """A ``tr`` that prints the real one's whole output and then fails -- an I/O error after a
        valid read, so only the status check can catch it: always, or for an input holding ``fail_on``."""
        bindir = os.path.join(self.root, "bin")
        os.makedirs(bindir, exist_ok=True)
        real = shutil.which("tr") or "/usr/bin/tr"
        test = (f"grep -q {shlex.quote(fail_on)} \"$out\" && {{ cat \"$out\"; rm -f \"$out\"; exit 1; }}\n" if fail_on
                else "cat \"$out\"; rm -f \"$out\"; exit 1\n")
        with open(os.path.join(bindir, "tr"), "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nout=$(mktemp) || exit 1\n{shlex.quote(real)} \"$@\" > \"$out\" || {{ rm -f \"$out\"; exit 1; }}\n"
                    + test + "cat \"$out\"; rm -f \"$out\"\n")
        os.chmod(os.path.join(bindir, "tr"), 0o755)
        return bindir

    def test_a_failed_read_is_unread(self) -> None:
        """``lease_parse`` opens a lease once, by a ``tr`` whose status it checks: a read that fails
        is unread, never an empty or clean lease (ludics#1549)."""
        self.lease("a", "host=h\ntoken=SEKRIT\nsince=s\nrepo=o/a\n")
        script = lease.LEASES + 'lease_scan "$1"; printf "%s|%s|%s\\n" "$?" "$lease_facts_out" "$lease_unread"\n'
        self.assertEqual(self.anchor(script, "SEKRIT"), (0, "0|live\ta\th\ts\to/a\n|\n"))
        self.assertEqual(self.anchor(script, "SEKRIT", bindir=self.fake_tr()), (0, "0|unread\ta\n|1\n"))

    def test_claim_checks_the_staged_lease_before_it_replaces_one(self) -> None:
        """CLAIM's ``publish`` reads the staged record back through ``lease_parse`` before the rename:
        a read-back that fails replaces nothing, the holder's lease byte for byte as it was, and an
        adoption off THE LEASE GRAMMAR -- a field a word split or a glob would multiply -- refuses
        before anything is staged (ludics#1549)."""
        self.lease("a", "host=old\ntoken=OLD\nsince=s\nrepo=o/a\n")
        held = os.path.join(self.leases, "a", "lease")
        before = open(held, "rb").read()
        claim = ("new/host", "NEW", "1", "5", "fresh-id", "o/a")
        done = self.anchor(lease.CLAIM, *claim, bashes=("/bin/bash",), bindir=self.fake_tr("token=NEW"))
        self.assertEqual(done, (1, f"CLAIM FAILED: the lease staged for {os.path.join(self.leases, 'a')}/lease on test does"
                                   " not read back as this coordinator's lease; nothing changed\n"))
        self.assertEqual(open(held, "rb").read(), before)
        self.assertEqual(sorted(os.listdir(self.leases)), ["a"], "no staged file left behind")
        for name, repo in (("spaced", "o/m o/a"), ("glob", "o/*")):
            with self.subTest(field=repo):
                self.lease(name, f"host=h\ntoken=T\nsince=s\nrepo=o/m\nrepo={repo}\n")
                odd = open(os.path.join(self.leases, name, "lease"), "rb").read()
                done = self.anchor(lease.CLAIM, "new/host", "NEW", "1", "5", "fresh-id", "o/m", bashes=("/bin/bash",))
                self.assertEqual(done[0], 1)
                self.assertIn("CLAIM FAILED: cannot read every lease under", done[1])
                self.assertEqual((open(held, "rb").read(), open(os.path.join(self.leases, name, "lease"), "rb").read()),
                                 (before, odd))
                shutil.rmtree(os.path.join(self.leases, name))
        done = self.anchor(lease.CLAIM, *claim, bashes=("/bin/bash",))
        self.assertEqual(done[0], 0, done[1])
        self.assertEqual(open(held, encoding="utf-8").read().split("\n")[1:2], ["token=NEW"], "the adoption itself still goes through")

    def test_an_unreadable_own_lease_is_never_no_lease(self) -> None:
        """The negative control (ludics#1549): before every reader took the scan's facts, a caller
        whose own lease could not be read was told it held none -- launches open past its wave's
        halt, and a release that removed nothing said so with exit 0."""
        if os.geteuid() == 0:
            self.skipTest("root reads every file")
        self.lease("u", "host=h\ntoken=U\nsince=s\nrepo=o/u\n")
        with open(os.path.join(self.leases, "u", "HALT"), "w", encoding="utf-8") as f:
            f.write("2026-12-06T00:00:00Z id=w1 red\n")
        os.chmod(os.path.join(self.leases, "u", "lease"), 0)
        self.assertEqual(self.anchor(lease.HALTED, "U")[0], 1)
        self.assertEqual(self.anchor(lease.HALT_GENERATION, "U"), (0, "halt unread\n"))
        self.assertEqual(self.anchor(tiprun.HALT_READ, *words(tiprun.HALT_READ_ARGS, token="U")), (0, "halt=unread\n"))
        self.assertEqual(self.anchor(lease.RELEASE, "U", "5")[0], 1)
        self.assertTrue(os.path.exists(os.path.join(self.leases, "u", "lease")))

    def test_claim_refuses_a_host_a_lease_cannot_hold(self) -> None:
        """A lease is printable ASCII lines, so a claim from a host outside that refuses before it is
        written: published, it would read as unread to every reader, its own gate included."""
        sent: list[list[str]] = []
        cfg: Any = mock.Mock()

        def anchor(_cfg: object, _script: str, argv: list[str], _unreachable: str) -> int:
            sent.append(argv)
            return 0
        for host, token, status in (("m\u00fcnchen", "token", 1), ("tab\there", "token", 1), ("munchen", "token", 0),
                                    ("munchen", "to\tken", 1), ("munchen", "token\nmore", 1), ("munchen", "", 1)):
            out = io.StringIO()
            with mock.patch.object(lease, "short_hostname", return_value=host), \
                    mock.patch.object(lease, "check_identity", return_value="session"), \
                    mock.patch.object(lease, "_nonempty_file", return_value=True), \
                    mock.patch.object(lease.identity, "token_file", return_value="/tok"), \
                    mock.patch.object(lease, "my_token", return_value=token), \
                    mock.patch.object(lease, "_anchor", side_effect=anchor), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(lease.cmd_claim(cfg, ["--repos", "o/a"]), status, (host, token))
            if status and token == "token":
                self.assertIn(f"CLAIM REFUSED: this coordinator's host {host + '/session'!r} is not printable ASCII", out.getvalue())
            elif status:
                # A token a lease cannot hold reads back unequal: the lease written, an adopted one
                # included, would be no one's (ludics#1549).
                self.assertIn("CLAIM REFUSED: this coordinator's token at /tok is not one non-empty printable ASCII line",
                              out.getvalue())
        self.assertEqual([argv[0] for argv in sent], ["munchen/session"], "only the plain host and token reached the anchor")


class CommandLine(unittest.TestCase):
    def test_lease_help_and_errors_are_local(self) -> None:
        cfg = load_config(SCRIPT, {"PATH": os.environ.get("PATH", ""), "HOME": "/nonexistent"}, host="testbox")
        with mock.patch.object(lease, "check_identity") as identity, mock.patch.object(lease, "_anchor") as anchor:
            for verb in ("release", "coordinator"):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(entry.run_verb(cfg, verb, ["--help"]), 0)
                self.assertIn(f"usage: fleet-worker.sh {verb}", out.getvalue())
                for args in (["--bogus"], ["o/a"], ["--help", "o/a"], ["--repos"], ["--repos", ""],
                             ["--repos", "a"], ["--repos", "o/a,o/b"], ["--repos", "o/a", "--repos", "o/b"]):
                    with self.subTest(verb=verb, args=args):
                        with self.assertRaises(cli.Exit) as caught:
                            entry.run_verb(cfg, verb, args)
                        self.assertEqual(caught.exception.rc, 2)
            identity.assert_not_called()
            anchor.assert_not_called()

    def refused(self, *args: str) -> str:
        with self.assertRaises(cli.Exit) as caught:
            status.since_of(list(args))
        self.assertEqual(caught.exception.rc, 2)
        return caught.exception.message

    def test_the_window(self) -> None:
        self.assertIsNone(status.since_of(["--json"]))
        self.assertEqual(status.since_of(["--json", "--since", "0.5"]), 0.5)
        for bad in ("0", "-1", "nan", "inf", "1e3", "abc", "", "0.0"):
            self.assertIn("--since takes a positive number of hours", self.refused("--json", "--since", bad), bad)
        for args in (["--json", "--since"], ["--json", "--bogus"], ["--json", "--since", "1", "--since", "2"],
                     ["--json", "rog"]):
            self.assertIn("expected [--since <hours>]", self.refused(*args), args)

    def test_dispatch_keeps_status_box_name(self) -> None:
        cfg = load_config(SCRIPT, {"PATH": os.environ.get("PATH", ""), "HOME": "/nonexistent"}, host="testbox")
        with mock.patch.object(status, "cmd_status_json", return_value=0) as observed, \
                mock.patch("ludics.fleetworker.workers.cmd_status", return_value=0) as worker:
            entry.run_verb(cfg, "status", ["--json", "--since", "2"])
            entry.run_verb(cfg, "status", ["rog", "w1"])
        observed.assert_called_once_with(cfg, ["--json", "--since", "2"])
        worker.assert_called_once_with(cfg, ["rog", "w1"])
        # The box alone is THE BOX'S WINDOW (ludics#1698); no word is still the worker read's usage.
        with mock.patch.object(status, "cmd_status_box", return_value=0) as box, \
                mock.patch("ludics.fleetworker.workers.cmd_status", return_value=0) as worker:
            entry.run_verb(cfg, "status", ["rog"])
            entry.run_verb(cfg, "status", [])
        box.assert_called_once_with(cfg, ["rog"])
        worker.assert_called_once_with(cfg, [])


class BoxWindow(Anchor):
    """THE BOX'S WINDOW (ludics#1698): ``status <box>`` names what holds the box, through the real registry."""

    def box(self, name: str = "local", lane: str = "STATUS local: no short-batch lane (1 slot)\n") -> tuple[int, str]:
        """``status <name>``'s exit and output, its last line, THE SHORT LANE's (ludics#1749), checked
        to be ``lane`` and left off."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = status.cmd_status_box(self.cfg, [name])
            except cli.Exit as exc:
                return exc.rc, exc.message
        text = out.getvalue()
        self.assertTrue(text.endswith(lane), text)
        return rc, text[: len(text) - len(lane)]

    def test_the_short_lane_line(self) -> None:
        """THE SHORT LANE (slot.py, ludics#1749): the box's policy, from its slot count and the reservations."""
        loop = {"request_id": "w-cc-slot-local-1", "state": "launching", "slot_reservation": True,
                "request": {"execution_host": "local", "kind": "correctness", "standing": True}}
        free = "STATUS local: no measurement holds local, and no window is pending there\n"
        for slots, tokens, records, lane in (
                ("local=3", "", [], "short-batch lane slot 2 of 3 (only a batch declaring --short, bounded 1800s, takes it)"),
                ("local=4", "", [loop], "short-batch lane slot 3 of 4 (only a batch declaring --short, bounded 1800s, takes it)"),
                ("local=2", "", [], "short-batch lane slot 2 of 2 (only a batch declaring --short, bounded 1800s, takes it)"),
                ("local=2", "", [loop], "no short-batch lane (2 slots, one reserved for the integration loop by"
                                        " w-cc-slot-local-1)"),
                # Where GPU tokens bind, the lane never takes an ordinary --cpu batch's only slot (#1750).
                ("local=4", "local=2", [], "short-batch lane slot 3 of 4 (only a batch declaring --short, bounded"
                                           " 1800s, takes it)"),
                ("local=4", "local=2", [loop], "no short-batch lane (4 slots, 2 of them GPU tokens, one reserved for"
                                               " the integration loop by w-cc-slot-local-1)"),
                ("local=1", "", [loop], "no short-batch lane (1 slot)")):
            with self.subTest(slots=slots, tokens=tokens, records=len(records)):
                self.cfg = load_config(SCRIPT, self.env | {"FLEET_BOX_CORRECTNESS_SLOTS": slots,
                                                           "FLEET_BOX_GPU_TOKENS": tokens}, host="testbox")
                with mock.patch.object(status, "listing", return_value=Done(0, json.dumps(records))), \
                        mock.patch.object(status, "pending_windows", return_value=Done(0, "[]")):
                    self.assertEqual(self.box(lane=f"STATUS local: {lane}\n"), (0, free))
        for slots, tokens in (("local=2", ""), ("local=4", "local=2")):
            self.cfg = load_config(SCRIPT, self.env | {"FLEET_BOX_CORRECTNESS_SLOTS": slots,
                                                       "FLEET_BOX_GPU_TOKENS": tokens}, host="testbox")
            with self.subTest(slots=slots, tokens=tokens), \
                    mock.patch.object(status, "listing", return_value=Done(1, "")), \
                    mock.patch.object(status, "pending_windows", return_value=Done(0, "[]")):
                rc, _ = self.box(lane="STATUS local: the short-batch lane is unknown: a slot reservation would take it,"
                                      " and the registry was not read\n")
                self.assertEqual(rc, 1)

    def test_the_lane_stays_where_cpu_batches_take_the_tokens(self) -> None:
        # slot.py's THE SHARED TOKENS: a reservation moves nothing, so an unread registry leaves the lane known.
        self.cfg = load_config(SCRIPT, self.env | {"FLEET_BOX_CORRECTNESS_SLOTS": "local=5", "FLEET_BOX_GPU_TOKENS": "local=3",
                                                   "FLEET_BOX_CPU_ON_TOKENS": "local"}, host="testbox")
        self.assertIn("short-batch lane slot 4 of 5", status.lane_line(self.cfg, "local", None))

    def registry(self, action: str, payload: object) -> int:
        from ludics.tests.test_fleetworker_registry import registry_call
        rc, _, err = registry_call(self.root, action, payload, boxes="local", slots="local=4")
        self.assertIn(rc, (0, 3), err)
        return rc

    def request(self, identity: str, **extra: object) -> dict[str, object]:
        from ludics.tests.test_fleetworker_registry import request
        return request(identity, agent_host="local", execution_host="local", **extra)

    def test_a_free_box_an_open_window_and_a_pending_one(self) -> None:
        self.assertEqual(self.box(), (0, "STATUS local: no measurement holds local, and no window is pending there\n"))
        self.registry("window", {"box": "local", "request": self.request("m-1", kind="measurement", wave="ow", worker="t9"),
                                 "deadline": 3600})
        rc, out = self.box()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"\ASTATUS local: held by measurement window m-1 of wave ow, task t9, due by \S+"
                              r" \(in (120|119) min\); its hold has not opened yet, and its budget starts when it does\n\Z")
        self.registry("conclude", {"request_id": "m-1", "verdict": "not-launched", "log": "-", "evidence": "unit"})
        self.registry("run", self.request("run-1"))
        self.assertEqual(self.registry("window", {"box": "local", "request": self.request("m-2", kind="measurement",
                                                                                           wave="ow", worker="t8"),
                                                  "deadline": 600}), 3)
        rc, out = self.box()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"\ASTATUS local: pending window m-2 of wave ow, task t8, not open yet, so no deadline runs;"
                              r" once its hold opens it is due within 10 min; its mark lapses in (30|29) min unless it is"
                              r" asked again\n\Z")

    def test_a_window_that_opened_between_the_reads_is_said_once_as_open(self) -> None:
        # The review checkpoint: the mark read first, then the window opened and its record listed.
        mark = {"box": "local", "id": "m-1", "worker": "t9", "wave": "ow", "deadline": 600, "expires_left": 1700}
        record = {"request_id": "m-1", "state": "launching", "window": True,
                  "request": {"execution_host": "local", "kind": "measurement", "wave": "ow", "worker": "t9"}}
        with mock.patch.object(status, "pending_windows", return_value=Done(0, json.dumps([mark]))), \
                mock.patch.object(status, "listing", return_value=Done(0, json.dumps([record]))):
            self.assertEqual(self.box(), (0, "STATUS local: held by measurement window m-1 of wave ow, task t9, with no"
                                             " deadline recorded\n"))

    def test_a_mark_is_hidden_only_by_its_own_window_open_on_the_box(self) -> None:
        # The confirm checkpoint: a correctness request sharing the mark's id on another box hides
        # nothing, and an unreadable mark is always said, whatever its file is named.
        mark = {"box": "local", "id": "m", "worker": "t9", "wave": "ow", "deadline": 600, "expires_left": 1700}
        elsewhere = {"request_id": "m", "state": "launching",
                     "request": {"execution_host": "other", "kind": "correctness", "wave": "ow", "worker": "t9"}}
        unreadable = {"id": "m", "unreadable": True}
        with mock.patch.object(status, "pending_windows", return_value=Done(0, json.dumps([mark, unreadable]))), \
                mock.patch.object(status, "listing", return_value=Done(0, json.dumps([elsewhere]))):
            self.assertEqual(self.box(), (0, "STATUS local: pending window m of wave ow, task t9, not open yet, so no"
                                             " deadline runs; once its hold opens it is due within 10 min; its mark"
                                             " lapses in 29 min unless it is asked again\n"
                                             "STATUS local: pending-window mark m is unreadable, so a window may wait"
                                             " for local\n"))

    def test_a_mark_beside_an_ordinary_measurement_of_its_id_is_said_with_it(self) -> None:
        # The confirm checkpoint: only a window of the mark's id hides it; the registry holds both.
        mark = {"box": "local", "id": "m", "worker": "t9", "wave": "ow", "deadline": 600, "expires_left": 1700}
        ordinary = {"request_id": "m", "state": "launching",
                    "request": {"execution_host": "local", "kind": "measurement", "wave": "ow", "worker": "t9"}}
        with mock.patch.object(status, "pending_windows", return_value=Done(0, json.dumps([mark]))), \
                mock.patch.object(status, "listing", return_value=Done(0, json.dumps([ordinary]))):
            self.assertEqual(self.box(), (0, "STATUS local: held by measurement m of wave ow, task t9, with no deadline"
                                             " recorded\nSTATUS local: pending window m of wave ow, task t9, not open yet,"
                                             " so no deadline runs; once its hold opens it is due within 10 min; its mark"
                                             " lapses in 29 min unless it is asked again\n"))

    def test_the_marks_are_read_before_the_records(self) -> None:
        # An opening publishes its record before it removes its mark (the local review's round 1).
        order: list[str] = []

        def marks(_cfg: object) -> Done:
            order.append("marks")
            return Done(0, "[]")

        def records(_cfg: object, *_args: object, **_kwargs: object) -> Done:
            order.append("records")
            return Done(0, "[]")

        with mock.patch.object(status, "pending_windows", side_effect=marks), \
                mock.patch.object(status, "listing", side_effect=records):
            self.assertEqual(self.box()[0], 0)
        self.assertEqual(order, ["marks", "records"])

    def test_a_box_off_the_roster_is_usage_and_an_unread_registry_is_said(self) -> None:
        rc, out = self.box("rog")
        self.assertEqual(rc, 2)
        self.assertIn("status: rog is not a FLEET_BOXES entry", out)
        with mock.patch.object(status, "listing", return_value=Done(1, "")), \
                mock.patch.object(status, "pending_windows", return_value=Done(0, "[]")):
            rc, out = self.box()
        self.assertEqual((rc, out), (1, "STATUS local: the anchor's registry could not be read (exit 1), so what holds"
                                        " local is unknown\n"))


if __name__ == "__main__":
    unittest.main()

"""ludics.fleetworker.registry: the shipped registry, imported (main does not run on import)."""

import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections.abc import Generator
from typing import Any, cast
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import registry


def request(identity: str, **extra: object) -> dict[str, object]:
    base: dict[str, object] = dict(
        request_id=identity, wave="w", worker=identity, transport="subagent", issue="o/r#1",
        purpose="unit", agent_host="mac", execution_host="mac", repository="o/r",
        requested_revision="origin/main", kind="correctness",
    )
    if extra.get("standing"):
        base["checkout"] = f"/wt/{identity}"  # THE CHECKOUT, which a new standing request must name
    base.update(extra)
    if base.get("checkout") is None:
        base.pop("checkout", None)  # checkout=None: a payload naming none
    if not base.get("standing", True):
        base.pop("standing")  # standing=False: a non-standing request (the registry refuses a false one)
    return base


def registry_call(root: str, action: str, payload: object, token: str = "token", boxes: str = "mac",
                  slots: str = "", map_spec: str = "", *, assignment: bool = False) -> tuple[int, str, str]:
    """One registry action in process, as coordinator ``owner`` holding ``token``: its exit status, stdout
    and stderr."""
    out, err = io.StringIO(), io.StringIO()
    argv = ["-", root, action, "owner", token, json.dumps(payload), boxes, slots, map_spec]
    if assignment:
        argv.extend(["", "", "--assignment-status"])
    supply_facts()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = registry.run(argv)
    finally:
        # A program holds waiters/.lock until it exits; in process, this call is its exit.
        while registry.WAITER_LOCKS:
            os.close(registry.WAITER_LOCKS.pop())
    return rc, out.getvalue(), err.getvalue()


def plant(root: str, token: str) -> None:
    """A reader test's ledger, through the registry's own writer: ``shut`` reserved and concluded, then
    ``open`` reserved (one outstanding reservation per box), each holding ``token`` as its ``lease_token``."""
    for action, payload in (("reserve", request("shut")),
                            ("conclude", {"request_id": "shut", "verdict": "not-launched", "log": "l",
                                          "evidence": "never launched"}),
                            ("reserve", request("open"))):
        rc, _, err = registry_call(root, action, payload, token)
        if rc != 0:
            raise AssertionError(f"plant: {action} exited {rc}: {err}")


_FACTS: list[str] = []  # the facts ``as_lease`` hands each store run, while it stands


def supply_facts() -> None:
    """Before one in-process store run: THE LEASE FACTS ``as_lease`` holds on a fresh file descriptor
    4, as ``transport.shipped_python`` opens it for each far-side run (the store reads and closes it)."""
    if _FACTS:
        with tempfile.TemporaryFile() as stream:
            stream.write(_FACTS[-1].encode("utf-8", "surrogateescape"))
            stream.flush()
            copy = os.dup(stream.fileno())   # outlives the stream, whose own descriptor may be 4
        os.lseek(copy, 0, os.SEEK_SET)
        if copy != 4:
            os.dup2(copy, 4)
            os.close(copy)


@contextlib.contextmanager
def as_lease(lease_dir: str | None, facts: str | None) -> Generator[None]:
    """Store runs as the mutation prelude makes them (lease.py's LEASE_MUTATION): FLEET_LEASE set to
    ``lease_dir`` (unset for None, a direct call), and ``facts`` -- THE LEASE FACTS -- on file
    descriptor 4 of each run (``supply_facts``; nothing open there for None). fd 4 is restored after."""
    env = {key: value for key, value in os.environ.items() if key != "FLEET_LEASE"}
    if lease_dir is not None:
        env["FLEET_LEASE"] = lease_dir
    saved = None
    with contextlib.suppress(OSError):
        saved = os.dup(4)
    if saved is not None and facts is None:
        os.close(4)
    _FACTS.clear()
    _FACTS.extend([] if facts is None else [facts])
    try:
        with mock.patch.dict(os.environ, env, clear=True):
            yield
    finally:
        _FACTS.clear()
        if saved is not None:
            os.dup2(saved, 4)
            os.close(saved)
        else:
            with contextlib.suppress(OSError):
                os.close(4)


class RegistryCase(unittest.TestCase):
    """A scratch registry root and the call into it; no tests of its own."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-registry-test."))

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def call(self, action: str, payload: object, boxes: str = "mac", slots: str = "",
             map_spec: str = "", *, assignment: bool = False) -> tuple[int, Any, str]:
        rc, out, err = registry_call(self.root, action, payload, boxes=boxes, slots=slots, map_spec=map_spec,
                                     assignment=assignment)
        return rc, json.loads(out) if out else None, err


class Registry(RegistryCase):
    def test_fleet_configuration_refusals_need_action_only_during_assignment(self) -> None:
        correctness = request("bad-slots")
        measurement = {"box": "mac", "request": request("bad-anchor", kind="measurement")}
        cases: tuple[tuple[str, object, str, str, str], ...] = (
            ("run", correctness, "mac=bad", "", "FLEET_BOX_CORRECTNESS_SLOTS entry must be"),
            ("window", measurement, "", "rog mac", "anchor's and lab host's names were not passed"),
        )
        for verb, payload, slots, map_spec, diagnostic in cases:
            with self.subTest(verb=verb):
                stand_alone, _, err = self.call(verb, payload, slots=slots, map_spec=map_spec)
                assignment, out, assign_err = self.call(verb, payload, slots=slots, map_spec=map_spec, assignment=True)
                self.assertEqual((stand_alone, assignment, out), (1, 5, None))
                self.assertEqual(assign_err, err)
                self.assertIn(diagnostic, err)
        self.assertEqual(self.call("list", {})[:2], (0, []))

    def test_conclude_names_all_missing_fields_together(self) -> None:
        self.assertEqual(self.call("reserve", request("a"))[0], 0)
        rc, _, err = self.call("conclude", {"request_id": "a", "verdict": "pass", "evidence": "terminal"})
        self.assertEqual(rc, 1)
        self.assertIn("log, observed_sha, remote_checkout, handle must be nonempty strings", err)
        rc, _, err = self.call("conclude", {"request_id": "a"})
        self.assertEqual(rc, 1)
        self.assertIn("evidence, verdict, log, observed_sha, remote_checkout, handle", err)

    def test_conclude_checks_identity_and_immutability_before_missing_fields(self) -> None:
        for payload, message in (({}, "request_id must be a nonempty string"),
                                 ({"request_id": "typo"}, "unknown request_id")):
            rc, _, err = self.call("conclude", payload)
            self.assertEqual(rc, 1)
            self.assertIn(message, err)
        self.assertEqual(self.call("reserve", request("a"))[0], 0)
        terminal = dict(request_id="a", verdict="not-launched", log="l", evidence="never launched")
        self.assertEqual(self.call("conclude", terminal)[0], 0)
        rc, _, err = self.call("conclude", {"request_id": "a", "evidence": "new payload"})
        self.assertEqual(rc, 1)
        self.assertIn("assignment already concluded", err)

    def test_an_identical_conclusions_answer_says_it_was_a_retry_and_no_record_does(self) -> None:
        self.assertEqual(self.call("reserve", request("a"))[0], 0)
        terminal = dict(request_id="a", verdict="not-launched", log="l", evidence="never launched")
        rc, first, _ = self.call("conclude", terminal)
        self.assertEqual((rc, registry.RETRIED in first), (0, False))
        self.assertEqual(self.call("conclude", terminal)[:2], (0, first | {registry.RETRIED: True}))
        self.assertEqual(self.call("list", {})[1], [first])

    def test_conclude_inherits_only_dispatch_run_fields(self) -> None:
        self.assertEqual(self.call("reserve", request("a"))[0], 0)
        dispatched = dict(request_id="a", evidence="launched", observed_sha="a" * 40,
                          remote_checkout="/wt/a", handle="runner", log="dispatch.log")
        self.assertEqual(self.call("dispatch", dispatched)[0], 0)
        rc, _, err = self.call("conclude", {"request_id": "a", "verdict": "pass"})
        self.assertEqual(rc, 1)
        self.assertIn("evidence, log must be nonempty strings", err)
        self.assertEqual(self.call("conclude", dict(request_id="a", verdict="pass",
                                                   evidence="done", log="terminal.log"))[0], 0)

    def test_import_runs_nothing(self) -> None:
        self.assertEqual(registry.LANE_LOCKS, [])

    def test_a_correctness_slot_is_capped_and_a_standing_record_takes_none(self) -> None:
        self.assertEqual(self.call("run", request("a"))[0], 0)
        rc, _, err = self.call("run", request("b"))
        self.assertEqual(rc, 1)
        self.assertEqual(err, "EXECUTION REFUSED: correctness slots 1/1 on mac taken; held by a request=a coordinator=owner\n")
        self.assertEqual(self.call("run", request("c", standing=True))[0], 0)
        self.assertEqual(self.call("run", request("b"), slots="mac=2")[0], 0)

    def test_a_full_boxs_refusal_names_its_slot_holders_and_counts_the_standing_records(self) -> None:
        # ludics#1706: a standing record holds no slot, so naming it among the holders misleads.
        self.assertNotIn("standing", request("a", standing=False))  # a falsy standing is popped, as checkout=None is
        for identity in ("iter-1", "a", "iter-2", "b", "iter-3"):
            # standing=False runs a and b as non-standing requests: they take the two slots below.
            self.assertEqual(self.call("run", request(identity, standing=identity.startswith("iter")),
                                       slots="mac=2")[0], 0)
        rc, _, err = self.call("run", request("c"), slots="mac=2")
        self.assertEqual(rc, 1)
        self.assertEqual(err, "EXECUTION REFUSED: correctness slots 2/2 on mac taken; held by a request=a"
                              " coordinator=owner, b request=b coordinator=owner; 3 standing records hold no slot\n")
        self.assertEqual(self.call("conclude", dict(request_id="iter-1", verdict="not-launched", log="l",
                                                   evidence="hand-back"))[0], 0)
        self.assertEqual(self.call("conclude", dict(request_id="iter-2", verdict="not-launched", log="l",
                                                   evidence="hand-back"))[0], 0)
        self.assertTrue(self.call("run", request("c"), slots="mac=2")[2].endswith("; 1 standing record holds no slot\n"))

    def test_a_measurement_refusal_still_names_every_outstanding_record(self) -> None:
        # Every outstanding record, standing or not, keeps a measurement off the box.
        self.assertEqual(self.call("run", request("iter-1", standing=True))[0], 0)
        self.assertEqual(self.call("run", request("a"))[0], 0)
        rc, _, err = self.call("reserve", request("m", kind="measurement"))
        self.assertEqual(rc, 1)
        self.assertIn("box owned by a request=a coordinator=owner, iter-1 request=iter-1 coordinator=owner"
                      " (measurement needs mac to itself)", err)

    def test_a_refusal_is_one_line_on_stderr_and_exit_1(self) -> None:
        rc, out, err = self.call("reserve", request("bad", kind="other"))
        self.assertEqual((rc, out, err), (1, None, "EXECUTION REFUSED: kind must be correctness or measurement\n"))

    def test_an_unknown_transport_is_refused_naming_the_accepted_values(self) -> None:
        # ludics#869 (quirk 37): the skill says "native workers"; the refusal says which word that is.
        rc, out, err = self.call("reserve", request("n", transport="native"))
        self.assertEqual((rc, out), (1, None))
        self.assertIn('invalid transport "native": one of subagent, app, cli, coordinator (a native worker', err)

    def test_list_validates_the_whole_ledger_before_filtering(self) -> None:
        self.call("reserve", request("a"))
        rc, listed, _ = self.call("list", {"active": True, "compact": True})
        self.assertEqual((rc, [r["request_id"] for r in listed]), (0, ["a"]))
        self.assertNotIn("history", listed[0])
        with open(os.path.join(self.root, "executions", "a.json"), "w") as f:
            f.write("{}")
        self.assertEqual(self.call("list", {"active": True, "compact": True})[0], 1)

    def test_no_listing_form_prints_the_lease_token(self) -> None:
        # THE LEASE TOKEN (ludics#1204): every lease-free form drops it, the full ones keeping history.
        token = "SEKRIT-1204-lease-token"
        plant(self.root, token)
        with open(os.path.join(self.root, "executions", "open.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["lease_token"], token, "the record on file keeps it")
        waiter = {"box": "mac", "id": "r-1204", "command": "x", "ttl": 30}
        for action, payload, ids, compact in (
                ("list", {}, ["open", "shut"], False), ("list", {"active": True}, ["open"], False),
                ("list", {"compact": True}, ["open", "shut"], True),
                ("list", {"active": True, "compact": True}, ["open"], True),
                ("list", {"host": "mac"}, ["open", "shut"], False),
                ("wait", {"waiter": waiter}, ["open", "shut"], False),
                ("wait", {"waiter": waiter, "active": True, "compact": True}, ["open"], True)):
            with self.subTest(action=action, payload=payload):
                rc, out, err = registry_call(self.root, action, payload, token)
                self.assertEqual(rc, 0, err)
                self.assertFalse(token in out, f"{action} printed the lease token")  # not the whole listing
                listed = json.loads(out)
                self.assertEqual(sorted(r["request_id"] for r in listed), ids)
                self.assertTrue(all("lease_token" not in r and ("history" in r) != compact for r in listed), listed)

    def test_no_action_answer_prints_the_lease_token(self) -> None:
        # THE LEASE TOKEN (ludics#1232): every action's answer drops it, a retry's included, while the
        # record on file keeps it. One box, one slot: each record is concluded before the next is taken.
        token = "SEKRIT-1232-lease-token"
        sha, new = "a" * 40, "c" * 40
        not_launched = {"verdict": "not-launched", "log": "/l", "evidence": "never launched"}
        window: dict[str, object] = {"box": "mac", "request": request("w", kind="measurement"), "deadline": 60}
        steps: tuple[tuple[str, dict[str, object]], ...] = (
            ("reserve", request("r")), ("reserve", request("r")),
            ("dispatch", {"request_id": "r", "evidence": "go"}),
            ("record", {"request_id": "r", "state": "running", "evidence": "batch"}),
            ("reconcile", {"request_id": "r", "state": "reserved", "evidence": "nothing ran"}),
            ("conclude", {"request_id": "r", **not_launched}), ("conclude", {"request_id": "r", **not_launched}),
            ("run", request("e", requested_revision=sha)),
            ("rebind", {"request_id": "e", "evidence": "rebased", "rebound_revision": new}),
            ("rebind", {"request_id": "e", "evidence": "rebased", "rebound_revision": new}),
            ("conclude", {"request_id": "e", **not_launched}),
            ("window", window), ("hold-open", {"request_id": "w", "execution_host": "mac", "evidence": "drained"}),
            ("hold-open", {"request_id": "w", "execution_host": "mac", "evidence": "drained"}),
            ("conclude", {"request_id": "w", **not_launched}), ("window", window))
        for index, (action, payload) in enumerate(steps):
            with self.subTest(step=index, action=action):
                rc, out, err = registry_call(self.root, action, payload, token)
                self.assertEqual(rc, 0, err)
                self.assertFalse(token in out, f"{action}'s answer printed the lease token")  # not the whole record
                answered = json.loads(out)
                self.assertEqual(answered["request_id"], payload.get("request_id", "w"))
                self.assertFalse("lease_token" in answered, f"{action}'s answer has a lease_token")
                with open(os.path.join(self.root, "executions", f"{answered['request_id']}.json"), encoding="utf-8") as f:
                    self.assertEqual(json.load(f)["lease_token"], token, "the record on file keeps it")

    def test_list_host_selects_one_box_an_alias_its_roster_entry(self) -> None:
        roster, endpoints = "mac rog-nv-linux", "rog rog-nv-linux rog-nv-wsl\n"
        self.assertEqual(self.call("reserve", request("m", standing=True), boxes=roster)[0], 0)
        self.assertEqual(self.call("reserve", request("r", standing=True, execution_host="rog-nv-linux"),
                                   boxes=roster)[0], 0)

        def listed(host: str) -> tuple[int, list[str], str]:
            rc, out, err = self.call("list", {"active": True, "compact": True, "host": host}, boxes=roster,
                                     map_spec=endpoints)
            records: list[dict[str, Any]] = out or []
            return rc, [r["request_id"] for r in records], err

        self.assertEqual(listed("mac")[:2], (0, ["m"]))
        for alias in ("rog-nv-linux", "rog", "ROG", "rog-nv-wsl"):
            self.assertEqual(listed(alias)[:2], (0, ["r"]), alias)
        rc, _, err = listed("rgo")
        self.assertEqual(rc, 1)
        self.assertIn("list --host rgo: no FLEET_BOXES entry (mac rog-nv-linux) is that box", err)
        # Without a map an alias is its own name: refused, never an empty list read as an idle box.
        rc, _, _ = self.call("list", {"host": "rog"}, boxes=roster)
        self.assertEqual(rc, 1)
        for bad in ({"host": ""}, {"host": 3}, {"active": "yes"}, {"box": "mac"}):
            self.assertEqual(self.call("list", bad, boxes=roster)[0], 1, bad)


class LeaseFacts(RegistryCase):
    """ANOTHER WAVE'S RECORD and the integration run's lease from THE LEASE FACTS alone (ludics#1462):
    the leases directory is there and empty, so a registry that read lease files would find no wave."""

    FACTS = "live\tmine\tme\t2026-12-01\to/a\to/b\nlive\ttheirs\tthem\t2026-12-02\to/c"

    def setUp(self) -> None:
        super().setUp()
        os.mkdir(os.path.join(self.root, "leases"))

    def as_lease(self, lease: str | None, facts: str | None) -> Any:
        return as_lease(None if lease is None else os.path.join(self.root, "leases", lease), facts)

    def test_another_live_leases_repository_is_refused_however_cased(self) -> None:
        with self.as_lease("mine", self.FACTS):
            rc, _, err = self.call("reserve", request("c-1", repository="O/C", issue="O/C#1"))
            self.assertEqual(self.call("reserve", request("a-1", repository="o/a", issue="o/a#1"))[0], 0)
        self.assertEqual((rc, err), (1, "EXECUTION REFUSED: request c-1 is O/C's, which is in the lease of them since"
                                        " 2026-12-02 [o/c]: that wave's coordinator owns it\n"))

    def test_an_unread_lease_refuses_what_it_might_hold(self) -> None:
        with self.as_lease("mine", "live\tmine\tme\ts\to/a\nunread\todd"):
            rc, _, err = self.call("reserve", request("z-1", repository="o/z", issue="o/z#1"))
        self.assertEqual(rc, 1, err)
        self.assertIn("the lease at leases/odd/lease is there and cannot be read, so o/z cannot be shown", err)

    def test_an_integration_run_is_admitted_for_the_callers_repositories_alone(self) -> None:
        def integration(identity: str, repository: str) -> dict[str, object]:
            return request(identity, repository=repository, issue=None, transport="coordinator", integration=True)
        with self.as_lease("mine", self.FACTS):
            admitted = self.call("reserve", {k: v for k, v in integration("b-int", "O/B").items() if v is not None})
            refused = self.call("reserve", {k: v for k, v in integration("z-int", "o/z").items() if v is not None})
        self.assertEqual(admitted[0], 0, admitted[2])
        self.assertEqual(refused[0], 1)
        self.assertIn("an integration run is its repository's verdict, and o/z is not in your lease [o/a o/b]", refused[2])

    def test_a_foreign_lease_the_shell_cannot_read_fences_its_repository(self) -> None:
        """Producer and consumer together: lease.py's ``lease_scan`` over the real files, its facts the
        registry's. A lease whose lines end in CR (which ``splitlines()`` read as `repo=o/c`) is unread,
        so o/c is not admitted; a trailing slash on FLEET_LEASE checks all the same."""
        os.mkdir(os.path.join(self.root, "leases", "mine"))
        with open(os.path.join(self.root, "leases", "mine", "lease"), "w") as f:
            f.write("host=me\ntoken=tok\nsince=s\nrepo=o/a\n")
        os.mkdir(os.path.join(self.root, "leases", "theirs"))
        with open(os.path.join(self.root, "leases", "theirs", "lease"), "wb") as f:
            f.write(b"host=them\r\ntoken=t2\r\nsince=s\r\nrepo=o/c\r\n")
        from ludics.tests.test_fleetworker_status import lease_scan
        scanned = lease_scan(self.root, "tok")
        self.assertEqual(scanned[0], "scan=0")
        facts = "\n".join(line for line in scanned[1:] if line.startswith(("live\t", "unread\t"))) + "\n"
        with as_lease(os.path.join(self.root, "leases", "mine") + "/", facts):
            rc, _, err = self.call("reserve", request("c-1", repository="o/c", issue="o/c#1"))
        self.assertEqual(rc, 1, err)
        self.assertIn("the lease at leases/theirs/lease is there and cannot be read, so o/c cannot be shown", err)

    def test_an_entry_that_names_no_lease_refuses_what_it_might_hold(self) -> None:
        with self.as_lease("mine", self.FACTS + "\nunread\t\nunread\t"):
            rc, _, err = self.call("reserve", request("z-1", repository="o/z", issue="o/z#1"))
        self.assertEqual(rc, 1, err)
        self.assertIn("an entry under leases/ whose name is no lease id is there and cannot be read", err)

    def test_a_snapshot_that_does_not_decode_refuses_and_a_direct_call_checks_nothing(self) -> None:
        for facts in (None, "", "live\ttheirs\tthem\ts\to/c", "live\tmine", "live\tmine\tme\ts\nlive\tmine\tme\ts"):
            with self.subTest(facts=facts), self.as_lease("mine", facts):
                rc, _, err = self.call("reserve", request("a-1", repository="o/a", issue="o/a#1"))
                self.assertEqual(rc, 1, err)
                self.assertIn("the lease facts ", err)
        with self.as_lease(None, "not a snapshot at all"):
            self.assertEqual(self.call("reserve", request("c-1", repository="o/c", issue="o/c#1"))[0], 0)


class HeadOf(RegistryCase):
    """ludics-lite#558: a head-of:<branch> request is resolved at its dispatch, never at reserve."""

    SHA = "c" * 40

    def test_the_branch_grammar_is_fail_closed(self) -> None:
        for good in ("main", "claude/w1015-558", "release-1.2", "a_b/c.d"):
            self.assertEqual(registry.head_of_branch("head-of:" + good), good, good)
        for bad in ("head-of:", "head-of:-x", "head-of:/x", "head-of:.x", "head-of:a..b", "head-of:a//b",
                    "head-of:a/.b", "head-of:a@{1}", "head-of:a/", "head-of:a.", "head-of:a.lock",
                    "head-of:a b", "head-of:a~1", "head-of:a^", "head-of:a:b", "main", "head-of:release.lock/topic",
                    "head-of:a/.hidden/b", "head-of:a./b", "head-of:HEAD"):
            self.assertIsNone(registry.head_of_branch(bad), bad)
        rc, _, err = self.call("reserve", request("bad", requested_revision="head-of:main plus edits"))
        self.assertEqual(rc, 1)
        self.assertIn("is not head-of:<one branch name>", err)

    def test_reserve_records_no_commit_and_dispatch_requires_one(self) -> None:
        rc, rec, _ = self.call("reserve", request("h", requested_revision="head-of:topic"))
        self.assertEqual((rc, "resolved_revision" in rec), (0, False))
        rc, _, err = self.call("dispatch", {"request_id": "h", "evidence": "go"})
        self.assertEqual(rc, 1)
        self.assertIn("head-of:topic is resolved at assignment", err)
        for bad in ("C" * 40, "c" * 39, 7):
            self.assertEqual(self.call("dispatch", {"request_id": "h", "evidence": "go", "resolved_revision": bad})[0], 1)
        rc, rec, _ = self.call("dispatch", {"request_id": "h", "evidence": "go", "resolved_revision": self.SHA})
        self.assertEqual((rc, rec["state"], rec["resolved_revision"]), (0, "launching", self.SHA))
        self.assertEqual(rec["history"][-1]["data"]["resolved_revision"], self.SHA)

    def test_an_unresolved_head_of_record_is_never_made_active_by_reconcile(self) -> None:
        self.call("reserve", request("h", requested_revision="head-of:topic"))
        rc, _, err = self.call("reconcile", {"request_id": "h", "state": "running", "evidence": "recovered"})
        self.assertEqual(rc, 1)
        self.assertIn("head-of:topic was never resolved (no dispatch)", err)
        self.assertEqual(self.call("reconcile", {"request_id": "h", "state": "reserved", "evidence": "nothing ran"})[0], 0)

    def test_evidence_of_a_resolved_record_is_about_the_assigned_commit(self) -> None:
        self.call("run", request("h", requested_revision="head-of:topic", resolved_revision=self.SHA))
        other = "d" * 40
        rc, _, err = self.call("record", {"request_id": "h", "state": "running", "evidence": "x", "observed_sha": other})
        self.assertEqual(rc, 1)
        self.assertIn(f"observed_sha {other} is not {self.SHA}, the commit head-of:topic was resolved to", err)
        done = {"request_id": "h", "verdict": "pass", "log": "/l", "evidence": "x", "handle": "h", "remote_checkout": "/w"}
        self.assertEqual(self.call("conclude", {**done, "observed_sha": other})[0], 1)
        self.assertEqual(self.call("conclude", {**done, "observed_sha": self.SHA})[0], 0)

    def test_run_takes_the_resolution_beside_the_request_and_only_for_head_of(self) -> None:
        rc, rec, _ = self.call("run", request("h", requested_revision="head-of:topic", resolved_revision=self.SHA))
        self.assertEqual((rc, rec["resolved_revision"]), (0, self.SHA))
        self.assertNotIn("resolved_revision", rec["request"])
        self.assertEqual(rec["history"][-1]["data"]["resolved_revision"], self.SHA)
        rc, _, err = self.call("run", request("o", resolved_revision=self.SHA, standing=True))
        self.assertEqual(rc, 1)
        self.assertIn("resolved_revision is only for a head-of:<branch> request", err)
        self.assertEqual(self.call("reserve", request("r", requested_revision="head-of:topic", resolved_revision=self.SHA))[0], 1)
        rc, _, err = self.call("record", {"request_id": "h", "state": "running", "evidence": "x", "resolved_revision": self.SHA})
        self.assertEqual(rc, 1)
        self.assertIn("resolved_revision is only valid for dispatch", err)

    def test_an_issue_is_one_owner_name_number_or_absent_on_a_new_request(self) -> None:
        # ludics-lite#664: a post-wave placeholder named no issue, so `prs --wave` could not find its PR.
        no_issue = request("bare")
        del no_issue["issue"]
        self.assertEqual(self.call("reserve", no_issue, slots="mac=9")[0], 0)
        self.assertEqual(self.call("run", request("ok", issue="a.b/c_d-e#10"), slots="mac=9")[0], 0)
        for i, bad in enumerate(("lukstafi/ludics-lite#post-1", "o/r integration", "o/r#0", "#7", "o/r#7 x", "o/r#1,#2")):
            for action in ("reserve", "run"):
                rc, out, err = self.call(action, request(f"bad{i}{action}", issue=bad), slots="mac=9")
                self.assertEqual((rc, out), (1, None), bad)
                self.assertIn(f"EXECUTION REFUSED: issue {bad!r} is not one issue spelled owner/name#N", err)
        self.assertEqual(self.call("reserve", request("empty", issue=""))[0], 1)
        self.assertEqual(sorted(r["request_id"] for r in self.call("list", {})[1]), ["bare", "ok"])

    def test_a_free_text_issue_already_in_the_ledger_still_validates_and_retries(self) -> None:
        legacy = request("old", issue="o/r#1", standing=True)
        self.call("reserve", legacy)
        path = os.path.join(self.root, "executions", "old.json")
        with open(path) as f:
            data = json.load(f)
        data["request"]["issue"] = legacy["issue"] = "o/r integration"
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.call("list", {})[0], 0)
        rc, out, _ = self.call("reserve", legacy)
        self.assertEqual((rc, out["request"]["issue"]), (0, "o/r integration"), "the retry answers with the record")

    def test_a_record_holding_a_resolution_for_another_revision_is_invalid(self) -> None:
        self.call("run", request("h", requested_revision="head-of:topic", resolved_revision=self.SHA))
        path = os.path.join(self.root, "executions", "h.json")
        with open(path) as f:
            data = json.load(f)
        data["request"]["requested_revision"] = "origin/main"
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _, err = self.call("list", {})
        self.assertEqual(rc, 1)
        self.assertIn("invalid resolved revision", err)


class Binding(RegistryCase):
    """ludics-lite#634: a non-standing request for exactly one commit is concluded only at it."""

    SHA, OTHER = "a" * 40, "b" * 40
    DONE = {"verdict": "pass", "log": "/l", "evidence": "x", "handle": "h", "remote_checkout": "/w"}

    def test_what_binds_is_fail_closed(self) -> None:
        def bound(**extra: object) -> str | None:
            return registry.bound_commit({"request_id": "r", "request": request("r", **extra)})

        self.assertEqual(bound(requested_revision=self.SHA), self.SHA)
        self.assertEqual(bound(requested_revision="e" * 64), "e" * 64)
        for free in (f"{self.SHA} plus working diff", f" {self.SHA}", f"{self.SHA}\n", self.SHA.upper(),
                     self.SHA[:39], "origin/main", f"origin/{self.SHA}", f"{self.SHA}^"):
            self.assertIsNone(bound(requested_revision=free), repr(free))
        self.assertIsNone(bound(requested_revision=self.SHA, standing=True), "a standing record is exempt")
        resolved: dict[str, object] = {"request_id": "h", "resolved_revision": self.OTHER,
                                       "request": request("h", requested_revision="head-of:topic")}
        self.assertEqual(registry.bound_commit(resolved), self.OTHER, "a resolution binds a non-standing record")
        resolved["request"] = request("h", requested_revision="head-of:topic", standing=True)
        self.assertIsNone(registry.bound_commit(resolved), "a standing record's resolution binds nothing (ludics#703)")
        self.assertEqual(registry.bound_commit({"resolved_revision": self.OTHER, "request": "not an object"}), self.OTHER,
                         "a malformed request still binds by its record's resolution")
        self.assertIsNone(registry.bound_commit({"request": "not an object"}))

    def test_every_payload_naming_another_commit_is_refused_and_the_reserved_one_passes(self) -> None:
        self.call("reserve", request("e", requested_revision=self.SHA))
        payloads = [
            ("dispatch", {"request_id": "e", "evidence": "go", "observed_sha": self.OTHER}),
            ("reconcile", {"request_id": "e", "state": "running", "evidence": "x", "observed_sha": self.OTHER}),
        ]
        for action, payload in payloads:
            rc, _, err = self.call(action, payload)
            self.assertEqual(rc, 1, action)
            self.assertIn(f"observed_sha {self.OTHER} is not {self.SHA}, the exact commit non-standing request e"
                          " reserved (ludics-lite#634)", err)
            self.assertIn("reserve that run under a new request id (a deliberate re-pin)", err)
        self.assertEqual(self.call("dispatch", {"request_id": "e", "evidence": "go", "observed_sha": self.SHA})[0], 0)
        rc, _, err = self.call("record", {"request_id": "e", "state": "running", "evidence": "x", "observed_sha": self.OTHER})
        self.assertEqual(rc, 1)
        self.assertIn("is not " + self.SHA, err)
        rc, _, err = self.call("conclude", {"request_id": "e", **self.DONE, "observed_sha": self.OTHER})
        self.assertEqual(rc, 1)
        self.assertEqual(self.call("list", {})[1][0]["state"], "launching", "a refusal changes nothing")
        rc, rec, _ = self.call("conclude", {"request_id": "e", **self.DONE, "observed_sha": self.SHA})
        self.assertEqual((rc, rec["verdict"], rec["observed_sha"]), (0, "pass", self.SHA))

    def test_an_inherited_observed_sha_is_bound_and_not_launched_names_none(self) -> None:
        self.call("run", request("e", requested_revision=self.SHA))
        path = os.path.join(self.root, "executions", "e.json")
        with open(path) as f:
            data = json.load(f)
        data["observed_sha"] = self.OTHER  # recorded before the binding existed
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _, err = self.call("conclude", {"request_id": "e", **self.DONE})
        self.assertEqual(rc, 1)
        self.assertIn(f"the recorded observed_sha {self.OTHER}, which this conclusion inherits, is not {self.SHA}", err)
        rc, rec, _ = self.call("conclude", {"request_id": "e", "verdict": "not-launched", "log": "/l", "evidence": "x"})
        self.assertEqual((rc, rec["verdict"]), (0, "not-launched"))

    def test_standing_free_text_and_concluded_retries_are_not_bound(self) -> None:
        self.call("run", request("s", requested_revision=self.SHA, standing=True))
        self.assertEqual(self.call("conclude", {"request_id": "s", **self.DONE, "observed_sha": self.OTHER})[0], 0)
        self.call("run", request("f", requested_revision=f"{self.SHA} plus working diff"))
        self.assertEqual(self.call("conclude", {"request_id": "f", **self.DONE, "observed_sha": self.OTHER})[0], 0)
        # A record concluded at another commit before the binding existed answers its identical retry.
        self.call("run", request("old", requested_revision=self.SHA))
        done = {"request_id": "old", **self.DONE, "observed_sha": self.SHA}
        self.assertEqual(self.call("conclude", done)[0], 0)
        path = os.path.join(self.root, "executions", "old.json")
        with open(path) as f:
            data = json.load(f)
        data["observed_sha"] = data["history"][-1]["data"]["observed_sha"] = self.OTHER
        with open(path, "w") as f:
            json.dump(data, f)
        rc, rec, _ = self.call("conclude", {**done, "observed_sha": self.OTHER})
        self.assertEqual((rc, rec["observed_sha"]), (0, self.OTHER))

    def test_a_standing_head_of_record_is_concluded_at_the_workers_head(self) -> None:
        # ludics#703: a standing head-of:main record was bound to main's launch commit, so its own
        # hand-back at the worker's head was refused. Its resolution is kept, and binds nothing.
        rc, rec, _ = self.call("run", request("si", requested_revision="head-of:main", resolved_revision=self.SHA,
                                              standing=True))
        self.assertEqual((rc, rec["resolved_revision"]), (0, self.SHA), "the dispatch still records the base")
        self.assertIsNone(registry.bound_commit(rec))
        rc, _, _ = self.call("record", {"request_id": "si", "state": "running", "evidence": "batch", "observed_sha": self.OTHER})
        self.assertEqual(rc, 0)
        rc, rec, _ = self.call("conclude", {"request_id": "si", **self.DONE, "observed_sha": "e" * 40})
        self.assertEqual((rc, rec["state"], rec["observed_sha"]), (0, "concluded", "e" * 40))

    def test_a_resolved_head_of_conclusion_inheriting_another_commit_is_refused(self) -> None:
        self.call("run", request("h", requested_revision="head-of:topic", resolved_revision=self.SHA))
        self.call("record", {"request_id": "h", "state": "running", "evidence": "x", "observed_sha": self.SHA})
        self.call("reconcile", {"request_id": "h", "state": "reserved", "evidence": "nothing ran"})
        self.call("dispatch", {"request_id": "h", "evidence": "go", "resolved_revision": self.OTHER})
        rc, _, err = self.call("conclude", {"request_id": "h", **self.DONE})
        self.assertEqual(rc, 1)
        self.assertIn(f"the recorded observed_sha {self.SHA}, which this conclusion inherits, is not {self.OTHER},"
                      " the commit head-of:topic was resolved to at assignment", err)


class Release(RegistryCase):
    """THE RELEASE (ludics#1530): a leg's body is released once per record, never after a conclusion,
    and an unreached-leg conclusion is refused, under the same lock, for a record that was released
    or carries run evidence -- a plain not-launched is not."""

    MARK = "unreached_leg"
    AN = "an"
    STATES = "launching"

    @staticmethod
    def marked(mark: str) -> dict[str, Any]:
        return {"verdict": "not-launched", "log": "mac-studio:/runs/7/log", "evidence": "nothing ran: x", mark: True}

    def setUp(self) -> None:
        super().setUp()
        self.UNREACHED = self.marked(self.MARK)

    def release(self, identity: str = "e", host: str = "mac") -> tuple[int, Any, str]:
        return self.call("release", {"request_id": identity, "execution_host": host, "evidence": "acknowledged"})

    def stored(self, identity: str = "e") -> dict[str, Any]:
        with open(os.path.join(self.root, "executions", f"{identity}.json")) as f:
            return json.load(f)

    def test_a_release_is_stamped_once_with_no_history_event(self) -> None:
        self.call("run", request("e"))
        before = self.stored()["history"]
        rc, rec, _ = self.release()
        self.assertEqual(rc, 0)
        stamped = rec["released_at"]
        self.assertEqual((self.stored()["released_at"], self.stored()["history"]), (stamped, before))
        self.assertEqual(self.release()[:2], (0, rec), "a second leg's release leaves the stamp as it was")
        self.assertNotIn("lease_token", rec)

    def test_a_release_is_refused_off_its_host_undispatched_or_concluded(self) -> None:
        self.call("reserve", request("e"))
        rc, _, err = self.release()
        self.assertEqual(rc, 1)
        self.assertIn("e is reserved, not dispatched: no leg of it is released", err)
        self.call("dispatch", {"request_id": "e", "evidence": "go"})
        self.assertEqual(self.release(host="rog")[0], 1)
        rc, _, err = self.call("release", {"request_id": "e", "evidence": "acknowledged"})
        self.assertEqual(rc, 1)
        self.assertIn("release requires execution_host", err)
        self.assertEqual(self.call("conclude", {"request_id": "e", **self.UNREACHED})[0], 0)
        rc, _, err = self.release()
        self.assertEqual(rc, 1)
        self.assertIn("assignment already concluded", err)
        self.assertNotIn("released_at", self.stored())

    def test_an_unreached_leg_concludes_a_record_no_leg_was_released_for(self) -> None:
        self.call("run", request("e"))
        rc, rec, err = self.call("conclude", {"request_id": "e", **self.UNREACHED})
        self.assertEqual((rc, rec["verdict"]), (0, "not-launched"), err)
        self.assertNotIn(self.MARK, rec)
        self.assertEqual(self.call("conclude", {"request_id": "e", **self.UNREACHED})[0], 0, "the identical retry")
        rc, _, err = self.call("conclude", {"request_id": "e", **self.UNREACHED, "log": "rog:/runs/8/log"})
        self.assertEqual(rc, 1)
        self.assertIn("assignment already concluded", err)

    def test_run_evidence_landed_before_the_commit_refuses_it_and_stays(self) -> None:
        # The near side read a clean record; then, before its payload commits, a leg was released,
        # or a dispatch or record carried run evidence (a dispatch leaves it launching).
        cases: list[tuple[str, list[tuple[str, dict[str, Any]]], str]] = [
            ("released", [("release", {"execution_host": "mac", "evidence": "acknowledged"})], "was released to its box"),
            ("handle", [("dispatch", {"evidence": "go", "handle": "h"})], "records handle h: evidence of a run"),
            ("sha", [("dispatch", {"evidence": "go", "observed_sha": "a" * 40})], "records observed_sha"),
            ("running", [("dispatch", {"evidence": "go"}), ("record", {"state": "running", "evidence": "seen"})],
             f"is running, not {self.STATES}"),
        ]
        for identity, steps, why in cases:
            with self.subTest(identity):
                self.call("reserve" if steps[0][0] == "dispatch" else "run", request(identity))
                for action, data in steps:
                    self.assertEqual(self.call(action, {"request_id": identity, **data})[0], 0)
                before = self.stored(identity)
                rc, _, err = self.call("conclude", {"request_id": identity, **self.UNREACHED})
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
                self.assertEqual(self.stored(identity), before, "the intervening evidence stays, and no conclusion is written")
                # Control: the plain not-launched, the coordinator's own word, is not checked.
                plain = {k: v for k, v in self.UNREACHED.items() if k != self.MARK}
                self.assertEqual(self.call("conclude", {"request_id": identity, **plain})[0], 0)

    def test_a_standing_record_and_a_misplaced_mark_are_refused(self) -> None:
        self.call("run", request("s", standing=True))
        rc, _, err = self.call("conclude", {"request_id": "s", **self.UNREACHED})
        self.assertEqual(rc, 1)
        self.assertIn("is a standing reservation", err)
        self.call("run", request("e"))
        for data in ({**self.UNREACHED, self.MARK: "yes"},
                     {**self.UNREACHED, "verdict": "fail", "observed_sha": "a" * 40, "handle": "h", "remote_checkout": "/w"}):
            rc, _, err = self.call("conclude", {"request_id": "e", **data})
            self.assertEqual(rc, 1)
            self.assertIn(f"{self.MARK} is true, and only beside a not-launched conclusion", err)
        rc, _, err = self.call("record", {"request_id": "e", "state": "running", "evidence": "x", self.MARK: True})
        self.assertEqual(rc, 1)
        self.assertIn(f"{self.MARK} is true, and only beside", err)

    def test_a_marked_conclusion_carries_no_run_evidence_of_its_own(self) -> None:
        # `conclude <json> --observed-from` adds observed_sha and remote_checkout; a payload may name a
        # handle: none of them stands beside the mark, on a record that is clean.
        self.call("run", request("e"))
        for extra in ({"observed_sha": "a" * 40, "remote_checkout": "/wt"}, {"handle": "h"}, {"remote_checkout": "/wt"}):
            with self.subTest(extra=extra):
                rc, _, err = self.call("conclude", {"request_id": "e", **self.UNREACHED, **extra})
                self.assertEqual(rc, 1)
                self.assertIn(f"{self.AN} {self.MARK} conclusion carries request_id, verdict, log and evidence only", err)
                self.assertEqual(self.stored()["state"], "launching")

    def test_a_coordinators_launcher_request_is_never_an_unreached_legs(self) -> None:
        # tip-run (its mark) and windows-witness (a coordinator request) run their command with no leg:
        # a second leg's receipt under the same id proves nothing about it. A worker's request is the control.
        for identity, extra, req in (("t", {"tip_run": True}, {"transport": "coordinator"}),
                                     ("w", {}, {"transport": "coordinator"})):
            with self.subTest(identity):
                self.assertEqual(self.call("run", {**request(identity, **req), **extra})[0], 0)
                rc, _, err = self.call("conclude", {"request_id": identity, **self.UNREACHED})
                self.assertEqual(rc, 1)
                self.assertIn(f"{identity} is a coordinator request, whose launcher runs it with no leg to release", err)
                plain = {k: v for k, v in self.UNREACHED.items() if k != self.MARK}
                self.assertEqual(self.call("conclude", {"request_id": identity, **plain})[0], 0)  # frees the box's slot
        rc, _, err = self.call("run", request("e"))
        self.assertEqual(rc, 0, err)
        rc, _, err = self.call("conclude", {"request_id": "e", **self.UNREACHED})
        self.assertEqual(rc, 0, err)


class NeverStarted(Release):
    """``never_started`` (ludics#1752): THE RELEASE's clauses under the same lock, inherited whole (every
    case of ``Release`` runs under this mark), but a record never dispatched is concluded too."""

    MARK = "never_started"
    AN = "a"
    STATES = "reserved or launching"

    def test_a_reserved_record_is_concluded_under_this_mark_alone(self) -> None:
        self.call("reserve", request("e"))
        rc, _, err = self.call("conclude", {"request_id": "e", **Release.marked("unreached_leg")})
        self.assertEqual(rc, 1)
        self.assertIn("e is reserved, not launching", err)
        rc, _, err = self.call("conclude", {"request_id": "e", **self.marked(self.MARK), "unreached_leg": True})
        self.assertEqual(rc, 1, "two marks are no conclusion's")
        rc, rec, err = self.call("conclude", {"request_id": "e", **self.marked(self.MARK)})
        self.assertEqual((rc, rec["verdict"]), (0, "not-launched"), err)
        self.assertNotIn(self.MARK, rec)


class Rebind(RegistryCase):
    """ludics#829: the coordinator rebinds a bound record to a rebased head it confirms."""

    SHA, NEW, OTHER = "a" * 40, "c" * 40, "b" * 40
    DONE = {"verdict": "pass", "log": "/l", "evidence": "x", "handle": "h", "remote_checkout": "/w"}

    def rebind(self, identity: str, sha: str, **extra: object) -> tuple[int, Any, str]:
        return self.call("rebind", {"request_id": identity, "evidence": "rebased onto main", "rebound_revision": sha, **extra})

    def test_an_exact_request_concludes_at_the_rebound_commit_only(self) -> None:
        self.call("run", request("e", requested_revision=self.SHA))
        rc, rec, _ = self.rebind("e", self.NEW)
        self.assertEqual((rc, rec["state"], rec["rebound_revision"]), (0, "launching", self.NEW))
        self.assertEqual(rec["request"]["requested_revision"], self.SHA, "the request stands as it was asked")
        self.assertEqual(rec["history"][-1]["action"], "rebind")
        self.assertEqual(registry.bound_commit(rec), self.NEW)
        rc, _, err = self.call("conclude", {"request_id": "e", **self.DONE, "observed_sha": self.SHA})
        self.assertEqual(rc, 1)
        self.assertIn(f"observed_sha {self.SHA} is not {self.NEW}, the commit non-standing request e was rebound to"
                      f" (reserved at {self.SHA})", err)
        rc, rec, _ = self.call("conclude", {"request_id": "e", **self.DONE, "observed_sha": self.NEW})
        self.assertEqual((rc, rec["observed_sha"]), (0, self.NEW))
        self.assertEqual(self.rebind("e", self.OTHER)[2], "EXECUTION REFUSED: assignment already concluded\n")

    def test_a_head_of_record_is_rebound_through_its_resolution(self) -> None:
        self.call("run", request("h", requested_revision="head-of:topic", resolved_revision=self.SHA))
        rc, rec, _ = self.rebind("h", self.NEW)
        self.assertEqual((rc, rec["resolved_revision"]), (0, self.NEW))
        self.assertNotIn("rebound_revision", rec, "a head-of record keeps one binding field, which older copies read")
        rc, _, err = self.call("conclude", {"request_id": "h", **self.DONE, "observed_sha": self.SHA})
        self.assertIn("the commit head-of:topic was resolved to at assignment or rebind", err)

    def test_the_same_commit_again_writes_nothing(self) -> None:
        self.call("run", request("e", requested_revision=self.SHA))
        before = len(self.call("list", {})[1][0]["history"])
        rc, rec, _ = self.rebind("e", self.SHA)
        self.assertEqual((rc, len(rec["history"])), (0, before))
        self.assertEqual(self.rebind("e", self.NEW)[0], 0)
        rc, rec, _ = self.rebind("e", self.NEW)
        self.assertEqual((rc, len(rec["history"])), (0, before + 1), "a retry is answered with the record")

    def test_what_is_refused(self) -> None:
        self.call("run", request("s", requested_revision=self.SHA, standing=True))
        self.call("run", request("f", requested_revision=f"{self.SHA} plus working diff"), slots="mac=4")
        self.call("reserve", request("u", requested_revision="head-of:topic"), slots="mac=4")
        self.call("run", request("sh", requested_revision="head-of:topic", resolved_revision=self.SHA, standing=True))
        for identity in ("s", "f", "u", "sh"):
            rc, _, err = self.rebind(identity, self.NEW)
            self.assertEqual(rc, 1, identity)
            self.assertIn(f"{identity} binds no commit", err)
        self.call("run", request("e", requested_revision=self.SHA), slots="mac=4")
        for bad, why in [
            ({"rebound_revision": self.NEW[:39]}, "rebound_revision must be an exact Git object ID"),
            ({"rebound_revision": self.NEW.upper()}, "rebound_revision must be an exact Git object ID"),
            ({"rebound_revision": self.NEW, "observed_sha": self.NEW}, "rebind takes request_id, evidence and rebound_revision only"),
            ({"rebound_revision": self.NEW, "state": "running"}, "state is only valid for record or reconcile"),
        ]:
            rc, _, err = self.call("rebind", {"request_id": "e", "evidence": "x", **bad})
            self.assertEqual(rc, 1, bad)
            self.assertIn(why, err)
        rc, _, err = self.call("rebind", {"request_id": "e", "rebound_revision": self.NEW})
        self.assertEqual(rc, 1, "a rebind says why")
        rc, _, err = self.call("reconcile", {"request_id": "e", "state": "running", "evidence": "x", "rebound_revision": self.NEW})
        self.assertIn("rebound_revision is required for rebind, and only valid for it", err)
        # Another coordinator's lease.
        argv = ["-", self.root, "rebind", "other", "other-token",
                json.dumps({"request_id": "e", "evidence": "x", "rebound_revision": self.NEW}), "mac", "", ""]
        out, err_io = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err_io):
            self.assertEqual(registry.run(argv), 1)
        self.assertIn("adopted assignment must be reconciled before rebind", err_io.getvalue())
        # A run recorded at the old commit is that commit's evidence.
        self.call("record", {"request_id": "e", "state": "running", "evidence": "x", "observed_sha": self.SHA})
        rc, _, err = self.rebind("e", self.NEW)
        self.assertEqual(rc, 1)
        self.assertIn(f"e records observed_sha {self.SHA}, evidence of a run at that commit: conclude it there", err)
        stored = [r for r in self.call("list", {})[1] if r["request_id"] == "e"]
        self.assertNotIn("rebound_revision", stored[0], "a refusal changes nothing")

    def test_a_stored_rebound_revision_is_validated(self) -> None:
        self.call("run", request("e", requested_revision=self.SHA))
        self.rebind("e", self.NEW)
        path = os.path.join(self.root, "executions", "e.json")
        with open(path) as f:
            data = json.load(f)
        for bad in ("C" * 40, 3, ""):
            with self.subTest(bad=bad):
                with open(path, "w") as f:
                    json.dump({**data, "rebound_revision": bad}, f)
                rc, _, err = self.call("list", {})
                self.assertEqual(rc, 1)
                self.assertIn("invalid rebound revision", err)
        with open(path, "w") as f:
            json.dump({**data, "request": {**data["request"], "requested_revision": "origin/main"}}, f)
        self.assertIn("invalid rebound revision", self.call("list", {})[2], "only a record its request binds")


class Checkout(RegistryCase):
    """ludics-lite#731: THE CHECKOUT -- beside the request, fixed at reserve, required of a new
    standing request."""

    def test_a_new_standing_request_must_name_an_absolute_checkout(self) -> None:
        for action in ("reserve", "run"):
            rc, out, err = self.call(action, request(f"s{action}", standing=True, checkout=None))
            self.assertEqual((rc, out), (1, None))
            self.assertIn("EXECUTION REFUSED: a standing reservation must name its checkout", err)
            for bad in ("wt/r", "", "  ", 7, "~/wt"):
                rc, _, err = self.call(action, request(f"b{action}", standing=True, checkout=bad))
                self.assertEqual(rc, 1, bad)
                self.assertIn("must be an absolute path on the execution host", err)
        self.assertEqual(self.call("list", {})[1], [])
        self.assertEqual(self.call("run", request("ok", standing=True, checkout="C:\\wt\\ok"))[0], 0)
        self.assertEqual(self.call("run", request("plain"), slots="mac=9")[0], 0, "a non-standing request may name none")

    def test_a_new_record_refuses_a_dotdot_component_whoever_asks(self) -> None:
        for action in ("reserve", "run"):
            for bad in ("/wt/../r", "/wt/..", "C:\\wt\\..\\r", "C:/wt/../r"):
                rc, out, err = registry_call(self.root, action, request("s", standing=True, checkout=bad), assignment=True)
                self.assertEqual((rc, out), (registry.ASSIGN_ACTION_REQUIRED, ""), "no retry admits it: " + bad)
                self.assertIn(f"checkout {json.dumps(bad)} must have no .. component", err)
            rc, _, err = self.call(action, request("n", checkout="/wt/../r"))
            self.assertEqual(rc, 1, "a non-standing request's too")
            self.assertIn("must have no .. component", err)
        self.assertEqual(self.call("list", {})[1], [])
        for n, good in enumerate(("/wt/a..b", "/wt/..b", "/wt/a\\..\\b")):  # a backslash is a POSIX filename character
            self.assertEqual(self.call("run", request(f"ok{n}", checkout=good), slots="mac=9")[0], 0, good)

    def test_an_older_record_with_a_dotdot_component_is_still_read_retried_and_concluded(self) -> None:
        self.assertEqual(self.call("reserve", request("old", standing=True))[0], 0)
        path = os.path.join(self.root, "executions", "old.json")
        with open(path) as f:
            data = json.load(f)
        data["checkout"] = data["history"][0]["data"]["checkout"] = "/wt/../old"
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertEqual([r["checkout"] for r in self.call("list", {})[1]], ["/wt/../old"])
        self.assertEqual(self.call("run", request("old", standing=True, checkout="/wt/../old"))[0], 0, "its retry")
        done = {"request_id": "old", "verdict": "pass", "log": "/l", "evidence": "x", "handle": "h",
                "remote_checkout": "/w", "observed_sha": "a" * 40}
        self.assertEqual(self.call("conclude", done)[0], 0)

    def test_the_checkout_is_a_top_level_field_never_a_request_field(self) -> None:
        rc, rec, _ = self.call("run", request("s", standing=True, evidence="go"))
        self.assertEqual((rc, rec["checkout"]), (0, "/wt/s"))
        # What an older registry, which refuses an unknown request field, reads of this record.
        self.assertNotIn("checkout", rec["request"])
        self.assertLessEqual(set(rec["request"]), registry.REQUEST_FIELDS | registry.OPTIONAL_FIELDS)
        self.assertEqual(rec["history"][0]["data"]["checkout"], "/wt/s")
        self.assertEqual(rec["history"][-1]["data"]["evidence"], "go")
        rc, rec, _ = self.call("reserve", request("n", checkout="/wt/n"), slots="mac=9")
        self.assertEqual((rc, rec["checkout"], "checkout" in rec["request"]), (0, "/wt/n", False))

    def test_a_retry_names_the_same_checkout_or_is_refused(self) -> None:
        self.assertEqual(self.call("reserve", request("s", standing=True))[0], 0)
        self.assertEqual(self.call("reserve", request("s", standing=True))[0], 0, "the identical retry")
        rc, _, err = self.call("reserve", request("s", standing=True, checkout="/wt/other"))
        self.assertEqual(rc, 1)
        self.assertIn('request_id already names a different checkout ("/wt/s")', err)
        self.assertEqual(self.call("reserve", request("n"), slots="mac=9")[0], 0)
        rc, _, err = self.call("reserve", request("n", checkout="/wt/n"), slots="mac=9")
        self.assertEqual(rc, 1)
        self.assertIn("request_id already names a different checkout (null)", err)

    def test_an_older_record_naming_none_still_validates_and_concludes(self) -> None:
        self.assertEqual(self.call("run", request("old", standing=True))[0], 0)
        path = os.path.join(self.root, "executions", "old.json")
        with open(path) as f:
            data = json.load(f)
        del data["checkout"]
        del data["history"][0]["data"]["checkout"]
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.call("list", {})[0], 0)
        done = {"request_id": "old", "verdict": "pass", "log": "/l", "evidence": "x", "handle": "h",
                "remote_checkout": "/w", "observed_sha": "a" * 40}
        self.assertEqual(self.call("conclude", done)[0], 0)

    def test_a_malformed_checkout_in_the_ledger_is_refused(self) -> None:
        self.call("run", request("s", standing=True))
        path = os.path.join(self.root, "executions", "s.json")
        with open(path) as f:
            data = json.load(f)
        data["checkout"] = "relative"
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _, err = self.call("list", {})
        self.assertEqual(rc, 1)
        self.assertIn("invalid checkout", err)

    def test_an_evidence_payload_cannot_carry_one(self) -> None:
        self.call("run", request("s", standing=True))
        rc, _, err = self.call("record", {"request_id": "s", "state": "running", "evidence": "x", "checkout": "/wt/x"})
        self.assertEqual(rc, 1)
        self.assertIn("unknown evidence fields", err)


class MeasurementInputs(RegistryCase):
    """ludics#1695: THE MEASUREMENT'S INPUTS -- beside a measurement's request, fixed for the record's
    life, listed compact for ``pr-review.sh merge``."""

    def window(self, identity: str = "m", **extra: object) -> tuple[int, Any, str]:
        payload = request(identity, kind="measurement")
        return self.call("window", {"box": "mac", "request": {**payload, **extra}})

    def test_a_windows_inputs_and_owner_are_top_level_and_listed_compact(self) -> None:
        rc, rec, err = self.window(inputs=["bench/", "src/*.ml"], owner_branch="claude/w1-1")
        self.assertEqual(rc, 0, err)
        self.assertEqual((rec["inputs"], rec["owner_branch"]), (["bench/", "src/*.ml"], "claude/w1-1"))
        self.assertFalse({"inputs", "owner_branch"} & set(rec["request"]), "never request fields")
        self.assertEqual(rec["history"][0]["data"]["inputs"], ["bench/", "src/*.ml"])
        rc, listed, _ = self.call("list", {"active": True, "compact": True})
        self.assertEqual((rc, listed[0]["inputs"], listed[0]["owner_branch"]), (0, ["bench/", "src/*.ml"], "claude/w1-1"))

    def test_merge_listing_adds_only_concluded_declarations(self) -> None:
        for identity, fields in (("plain", {}), ("declared", {"inputs": ["src/"]})):
            self.assertEqual(self.window(identity, **fields)[0], 0)
            self.assertEqual(self.call("conclude", {"request_id": identity, "verdict": "not-launched",
                                                    "log": "/dev/null", "evidence": "unit"})[0], 0)
        self.assertEqual(self.call("reserve", request("live"))[0], 0)
        for flag, expected in ((False, {"live"}), (True, {"live", "declared"})):
            rc, rows, err = self.call("list", {"active": True, "inputs": flag, "compact": True})
            self.assertEqual(rc, 0, err)
            self.assertEqual({r["request_id"] for r in rows}, expected)
            self.assertTrue(all("history" not in r and "lease_token" not in r for r in rows))
        self.assertEqual(self.call("list", {"inputs": 1})[0], 1)

    def test_bad_inputs_and_a_correctness_request_are_refused(self) -> None:
        for bad, said in (([], "nonempty JSON list"), ("bench/", "nonempty JSON list"), ([""], "1 to 200"),
                          (["/abs"], "relative to the repository root"), (["a/../b"], "no .. component"),
                          (["a", "a"], "named twice"), (["x\ny"], "control character"), ([7], "1 to 200"),
                          ([f"p{i}" for i in range(65)], "at most 64")):
            with self.subTest(bad=bad):
                rc, _, err = self.window("b", inputs=bad)
                self.assertEqual(rc, 1)
                self.assertIn(said, err)
        rc, _, err = self.call("run", request("c", inputs=["bench/"]), slots="mac=9")
        self.assertEqual(rc, 1)
        self.assertIn("a correctness request declares none", err)
        rc, _, err = self.window("o", owner_branch="claude/w1-1")
        self.assertEqual(rc, 1)
        self.assertIn("owner_branch names the PR that may change a measurement's inputs: it needs inputs", err)
        rc, _, err = self.window("o2", inputs=["x"], owner_branch="bad..branch")
        self.assertEqual(rc, 1)
        self.assertIn("must be one branch name", err)
        self.assertEqual(self.call("list", {})[1], [])

    def test_a_retry_names_the_same_inputs_or_is_refused(self) -> None:
        self.assertEqual(self.window(inputs=["bench/"])[0], 0)
        self.assertEqual(self.window(inputs=["bench/"])[0], 0, "the identical retry")
        rc, _, err = self.window(inputs=["bench/", "src/"])
        self.assertEqual(rc, 1)
        self.assertIn('request_id already names another inputs (["bench/"])', err)
        rc, _, err = self.window(inputs=["bench/"], owner_branch="claude/w1-1")
        self.assertEqual(rc, 1)
        self.assertIn("request_id already names another owner_branch (null)", err)

    def test_a_measured_branch_rides_beside_the_owner_and_a_retry_does_not_change_it(self) -> None:
        """ludics#2379: the task's other branch, read off a checkout that may have moved by the retry."""
        owned: dict[str, Any] = {"inputs": ["bench/"], "owner_branch": "claude/w1-1"}
        rc, rec, err = self.window(**owned, measured_branch="claude/w1-1-b")
        self.assertEqual((rc, rec["owner_branch"], rec["measured_branch"], "measured_branch" in rec["request"]),
                         (0, "claude/w1-1", "claude/w1-1-b", False), err)
        for retry in ({}, {"measured_branch": "claude/w1-1-c"}):
            rc, rec, err = self.window(**owned, **retry)
            self.assertEqual((rc, rec["measured_branch"]), (0, "claude/w1-1-b"), err)
        rc, listed, _ = self.call("list", {"active": True, "inputs": True, "compact": True})
        self.assertEqual((rc, listed[0]["measured_branch"]), (0, "claude/w1-1-b"))
        lone: dict[str, Any] = {"inputs": ["x"], "measured_branch": "b"}
        for bad, said in ((lone, "it needs owner_branch"), ({**owned, "measured_branch": "bad..branch"}, "must be one branch name")):
            rc, _, err = self.window("o", **bad)
            self.assertEqual((rc, said in err), (1, True), err)

    def test_settings_only_is_true_beside_inputs_fixed_and_listed(self) -> None:
        """ludics#1923: the mark merge reads to release a measurement's inputs at its conclusion."""
        rc, rec, err = self.window(inputs=["bench/"], settings_only=True)
        self.assertEqual((rc, rec["settings_only"], "settings_only" in rec["request"]), (0, True, False), err)
        rc, listed, _ = self.call("list", {"active": True, "inputs": True, "compact": True})
        self.assertEqual((rc, listed[0]["settings_only"]), (0, True))
        rc, _, err = self.window(inputs=["bench/"])
        self.assertEqual(rc, 1)
        self.assertIn("request_id already names another settings_only (true)", err)
        for fields, said in (({"settings_only": True}, "it needs inputs"),
                             ({"inputs": ["x"], "settings_only": False}, "must be true, or absent")):
            rc, _, err = self.window("n", **fields)
            self.assertEqual(rc, 1)
            self.assertIn(said, err)

    def test_the_merge_listing_shows_the_bound_commit_and_whether_the_halt_stands(self) -> None:
        """ludics#1964: derived for merge's listing alone, never stored nor shown in another one."""
        old, new = "a" * 40, "b" * 40
        self.assertEqual(self.call("run", request("e", requested_revision=old))[0], 0)
        self.assertEqual(self.call("run", request("t", requested_revision="a note"), slots="mac=2")[0], 0)
        def facts(**options: bool) -> dict[str, tuple[Any, Any]]:
            rc, rows, err = self.call("list", {"active": True, "compact": True, **options})
            self.assertEqual(rc, 0, err)
            return {r["request_id"]: (r.get("bound_revision"), r.get("halt_stands")) for r in rows}
        self.assertEqual(facts(inputs=True), {"e": (old, None), "t": (None, None)})
        self.assertEqual(self.call("rebind", {"request_id": "e", "evidence": "rebased", "rebound_revision": new})[0], 0)
        path = os.path.join(self.root, "executions", "t.json")
        with open(path, encoding="utf-8") as f:
            stored = json.load(f)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({**stored, "halt_identity": "h1"}, f)
        lease = os.path.join(self.root, "leases", "c9")
        os.makedirs(lease)
        for where in (self.root, lease):
            for generation, stands in (("h1", True), ("h2", False)):
                with open(os.path.join(where, "HALT"), "w", encoding="utf-8") as f:
                    f.write(f"2026-12-24T00:00:00Z id={generation} master is red\n")
                self.assertEqual(facts(inputs=True), {"e": (new, None), "t": (None, stands)}, (where, generation))
            os.unlink(os.path.join(where, "HALT"))
        self.assertEqual(facts(inputs=True)["t"], (None, False), "the halt was lifted")
        self.assertEqual(facts(), {"e": (None, None), "t": (None, None)})

    def test_malformed_stored_inputs_refuse_the_ledger(self) -> None:
        self.assertEqual(self.window(inputs=["bench/"])[0], 0)
        path = os.path.join(self.root, "executions", "m.json")
        with open(path) as f:
            data = json.load(f)
        data["inputs"] = ["/abs"]
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _, err = self.call("list", {})
        self.assertEqual(rc, 1)
        self.assertIn("invalid measurement inputs", err)


class StoredRequest(RegistryCase):
    """ludics#806: THE STORED REQUEST -- the request allowlist is strict on a new request, open on a
    stored one, so a ledger a newer copy wrote still serves an older copy."""

    FUTURE = {"future_field": ["any", {"shape": 1}]}   # a request field this copy does not know

    def store_future(self, identity: str) -> None:
        """What a newer copy wrote: the record's request, and its reserve event, carry FUTURE."""
        path = os.path.join(self.root, "executions", f"{identity}.json")
        with open(path) as f:
            data = json.load(f)
        data["request"].update(self.FUTURE)
        data["history"][0]["data"].update(self.FUTURE)
        with open(path, "w") as f:
            json.dump(data, f)

    def test_a_stored_unknown_field_lists_dispatches_records_and_concludes_kept_as_written(self) -> None:
        self.assertEqual(self.call("reserve", request("r"))[0], 0)
        self.store_future("r")
        rc, out, _ = self.call("list", {})
        self.assertEqual((rc, out[0]["request"]["future_field"]), (0, self.FUTURE["future_field"]))
        self.assertEqual(self.call("dispatch", {"request_id": "r", "evidence": "go"})[0], 0)
        self.assertEqual(self.call("record", {"request_id": "r", "state": "running", "evidence": "x"})[0], 0)
        done = {"request_id": "r", "verdict": "pass", "log": "/l", "evidence": "x", "handle": "h",
                "remote_checkout": "/w", "observed_sha": "a" * 40}
        rc, out, _ = self.call("conclude", done)
        self.assertEqual((rc, out["state"], out["request"]["future_field"]),
                         (0, "concluded", self.FUTURE["future_field"]))

    def test_a_new_request_carrying_it_is_refused_on_every_admitting_action(self) -> None:
        refusal = "EXECUTION REFUSED: unknown reservation fields or invalid request\n"
        for action in ("reserve", "run"):
            rc, out, err = self.call(action, request(f"n{action}", **self.FUTURE), slots="mac=9")
            self.assertEqual((rc, out, err), (1, None, refusal), action)
        rc, out, err = self.call("window", {"box": "mac", "request": request("w", kind="measurement", **self.FUTURE)})
        self.assertEqual((rc, out, err), (1, None, refusal), "window")
        self.assertEqual(self.call("list", {})[1], [], "nothing was written")

    def test_a_retry_is_compared_whole_and_known_fields_stay_validated(self) -> None:
        self.assertEqual(self.call("reserve", request("r"))[0], 0)
        self.store_future("r")
        rc, _, err = self.call("reserve", request("r"))
        self.assertEqual(rc, 1)
        self.assertIn("request_id already names a different assignment", err)
        rc, _, err = self.call("reserve", request("r", **self.FUTURE))
        self.assertEqual((rc, err), (1, "EXECUTION REFUSED: unknown reservation fields or invalid request\n"))
        # Open to an unknown field, not to a malformed known one.
        path = os.path.join(self.root, "executions", "r.json")
        with open(path) as f:
            data = json.load(f)
        data["request"]["kind"] = "benchmark"
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _, err = self.call("list", {})
        self.assertEqual(rc, 1)
        self.assertIn("kind must be correctness or measurement", err)


class LoopCredit(RegistryCase):
    def launch(self, n: int, **extra: Any) -> str:
        identity = f"w-cc-{n}"
        req = request(identity, transport="coordinator", worker="coordinator", integration=True, tip_run=True,
                      requested_revision=str(n) * 40)
        rc, _, why = self.call("run", {**req, **extra})
        self.assertEqual(rc, 0, why)
        return identity

    def credit(self, n: int, source: str, sha: str = "1" * 40, **extra: Any) -> tuple[int, Any, str]:
        return self.call("conclude", {"request_id": f"w-cc-{n}", "verdict": "pass", "log": "citation", "evidence": "checked",
                                      "observed_sha": str(n) * 40, "remote_checkout": "/co", "handle": "credit:" + source,
                                      "credit": {"sha": sha, "record": source}, **extra})

    def test_pass_is_direct_and_credit_is_never_a_source(self) -> None:
        source = self.launch(1)
        self.assertEqual(self.call("record", {"request_id": source, "state": "running", "handle": "bg-run:mac:/run",
                                              "observed_sha": "1" * 40, "remote_checkout": "/co", "evidence": "started"})[0], 0)
        self.assertEqual(self.call("conclude", {"request_id": source, "verdict": "pass", "log": "/log", "evidence": "ok"})[0], 0)
        credited = self.launch(2)
        for citation, sha in [(source, "3" * 40), ("missing", "1" * 40), ("box:relative", "1" * 40)]:
            self.assertEqual(self.credit(2, citation, sha)[0], 1)
        rc, record, why = self.credit(2, source)
        self.assertEqual(rc, 0, why)
        self.assertEqual(record["credit"], {"sha": "1" * 40, "record": source})
        self.assertEqual(self.credit(2, source)[0], 0, "identical retry")
        self.launch(3)
        rc, _, why = self.credit(3, credited, "2" * 40)
        self.assertEqual(rc, 1)
        self.assertIn("executed pass", why)

    def test_owed_citation_needs_no_request_id_and_no_start(self) -> None:
        self.launch(2)
        for bad in ("waiver", "host:/", "a:/x b:/y", "host:/../log"):
            self.assertEqual(self.credit(2, bad)[0], 1)
        self.assertEqual(self.credit(2, "host:/runs/one", verdict="fail")[0], 1)
        rc, record, why = self.credit(2, "host:/runs/one")
        self.assertEqual(rc, 0, why)
        self.assertEqual(record["credit"]["record"], "host:/runs/one")
        self.assertEqual(self.call("list", {"active": True})[:2], (0, []))

    def test_halt_needs_an_execution(self) -> None:
        self.launch(2)
        with open(os.path.join(self.root, "HALT"), "w") as halt:
            halt.write("red\n")
        rc, _, why = self.credit(2, "host:/runs/one")
        self.assertEqual(rc, 1)
        self.assertIn("outside a halt", why)
        with open(os.path.join(self.root, "HALT"), "w") as halt:
            halt.write("2026-12-29T00:00:00Z,scope=launches id=h1 scan red\n")
        self.assertIn("outside a halt", self.credit(2, "host:/runs/one")[2], "a narrow halt waits for an executed run too")


class BackendMark(RegistryCase):
    """THE BACKEND MARK: `pinned_backend`, top-level, written by a record alone, the backend the
    purpose names."""

    SHA = "a" * 40
    GPU = "GPU integration loop, hip: tip"

    def start(self, identity: str, purpose: str = GPU) -> None:
        self.assertEqual(self.call("run", request(identity, purpose=purpose, requested_revision=self.SHA), slots="mac=9")[0], 0)

    def running(self, identity: str, **extra: object) -> tuple[int, Any, str]:
        return self.call("record", {"request_id": identity, "state": "running", "evidence": "started",
                                    "observed_sha": self.SHA, "handle": "h", "remote_checkout": "/co", **extra})

    def test_a_record_writes_it_beside_the_request_and_a_conclusion_keeps_it(self) -> None:
        self.start("g")
        rc, rec, _ = self.running("g", pinned_backend="hip", full_loop=True)
        self.assertEqual((rc, rec["pinned_backend"], "pinned_backend" in rec["request"]), (0, "hip", False))
        self.assertEqual(rec["history"][-1]["data"]["pinned_backend"], "hip")
        self.assertEqual(self.running("g", pinned_backend="hip", full_loop=True)[0], 0, "the same mark again")
        rc, rec, _ = self.call("conclude", {"request_id": "g", "verdict": "pass", "log": "/l", "evidence": "x"})
        self.assertEqual((rc, rec["pinned_backend"]), (0, "hip"))
        self.assertEqual(self.call("list", {})[0], 0)

    def test_only_the_purposes_backend_by_a_record(self) -> None:
        self.start("g")
        self.start("cc", purpose="integration loop, cc: tip")
        for identity, value, why in (("g", "cuda", "is not the backend this request's purpose names"),
                                     ("g", "", "must be a backend name"), ("g", ["hip"], "must be a backend name"),
                                     ("g", "hip ", "must be a backend name"),
                                     ("cc", "cc", "is not the backend this request's purpose names")):
            with self.subTest(identity=identity, value=value):
                rc, _, err = self.running(identity, pinned_backend=value, full_loop=True)
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        rc, _, err = self.call("dispatch", {"request_id": "g", "evidence": "x", "pinned_backend": "hip", "full_loop": True})
        self.assertEqual(rc, 1)
        self.assertIn("pinned_backend and full_loop are only valid for record", err)
        rc, _, err = self.call("conclude", {"request_id": "g", "verdict": "pass", "log": "/l", "evidence": "x",
                                            "observed_sha": self.SHA, "handle": "h", "remote_checkout": "/co",
                                            "pinned_backend": "hip", "full_loop": True})
        self.assertEqual(rc, 1)
        self.assertIn("pinned_backend and full_loop are only valid for record", err)
        self.assertEqual(self.running("g")[0], 0)
        listed = {r["request_id"]: r for r in self.call("list", {})[1]}
        self.assertNotIn("pinned_backend", listed["g"], "neither a refusal nor a record naming none writes one")
        self.assertNotIn("pinned_backend", listed["cc"])

    def test_a_malformed_mark_in_the_ledger_is_refused(self) -> None:
        self.start("g")
        self.running("g", pinned_backend="hip", full_loop=True)
        path = os.path.join(self.root, "executions", "g.json")
        with open(path) as f:
            data = json.load(f)
        data["pinned_backend"] = "cuda"
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _, err = self.call("list", {})
        self.assertEqual(rc, 1)
        self.assertIn("invalid pinned backend", err)

class LoopCoverage(RegistryCase):
    """THE LOOP'S COVERAGE (ludics#1158): `full_loop`, a boolean written with the mark and never
    without it, never changed; a stored mark without it is a record from before the field."""

    SHA, GPU, start, running = BackendMark.SHA, BackendMark.GPU, BackendMark.start, BackendMark.running

    def test_a_targeted_pass_keeps_its_pin_and_says_it_was_not_the_full_loop(self) -> None:
        self.start("g")
        rc, rec, _ = self.running("g", pinned_backend="hip", full_loop=False)
        self.assertEqual((rc, rec["pinned_backend"], rec["full_loop"], "full_loop" in rec["request"]), (0, "hip", False, False))
        self.assertIs(rec["history"][-1]["data"]["full_loop"], False)
        self.assertEqual(self.running("g", pinned_backend="hip", full_loop=False)[0], 0, "the same marks again")
        self.assertEqual(self.running("g")[0], 0, "a record naming neither keeps them")
        rc, rec, _ = self.call("conclude", {"request_id": "g", "verdict": "pass", "log": "/l", "evidence": "x"})
        self.assertEqual((rc, rec["pinned_backend"], rec["full_loop"]), (0, "hip", False))
        listed = {r["request_id"]: r for r in self.call("list", {})[1]}
        self.assertIs(listed["g"]["full_loop"], False)

    def test_the_two_marks_are_written_together_once_and_only_by_a_record(self) -> None:
        self.start("g")
        for extra, why in (({"pinned_backend": "hip"}, "written together"),
                           ({"full_loop": True}, "written together"),
                           ({"pinned_backend": "hip", "full_loop": "true"}, "must be true or false"),
                           ({"pinned_backend": "hip", "full_loop": 1}, "must be true or false"),
                           ({"pinned_backend": "hip", "full_loop": None}, "must be true or false")):
            with self.subTest(extra=extra):
                rc, _, err = self.running("g", **extra)
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        rc, _, err = self.call("dispatch", {"request_id": "g", "evidence": "x", "full_loop": True})
        self.assertEqual(rc, 1)
        self.assertIn("pinned_backend and full_loop are only valid for record", err)
        self.assertEqual(self.running("g", pinned_backend="hip", full_loop=True)[0], 0)
        rc, _, err = self.running("g", pinned_backend="hip", full_loop=False)
        self.assertEqual(rc, 1)
        self.assertIn("is never changed", err)
        listed = {r["request_id"]: r for r in self.call("list", {})[1]}
        self.assertIs(listed["g"]["full_loop"], True, "a refused change leaves the mark as written")

    def test_a_stored_mark_without_coverage_is_an_old_record_and_a_malformed_one_is_refused(self) -> None:
        self.start("g")
        self.running("g", pinned_backend="hip", full_loop=True)
        path = os.path.join(self.root, "executions", "g.json")
        with open(path) as f:
            data = json.load(f)
        del data["full_loop"]
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.call("list", {})[0], 0, "a pinned record from before the field reads")
        for broken in ({"full_loop": "yes"}, {"full_loop": True, "pinned_backend": None}):
            with self.subTest(broken=broken):
                stored = {k: v for k, v in {**data, **broken}.items() if v is not None}
                with open(path, "w") as f:
                    json.dump(stored, f)
                rc, _, err = self.call("list", {})
                self.assertEqual(rc, 1)
                self.assertIn("invalid full_loop mark", err)


class WindowGap(RegistryCase):
    """ludics-lite#667, #719: a new window inside the gap after its box's last measurement, while a
    batch is waiting for the box, is answered exit 3 with the seconds to wait, and nothing written."""

    def window(self, identity: str, gap: int | None = 60, boxes: str = "mac") -> tuple[int, Any, str]:
        payload: dict[str, object] = {"box": "mac", "request": request(identity, kind="measurement")}
        if gap is not None:
            payload["gap"] = gap
        return self.call("window", payload, boxes=boxes)

    def beat(self, identity: str = "rog-7", box: str = "mac", ttl: int = 60, boxes: str = "mac") -> tuple[int, Any, str]:
        return self.call("wait", {"waiter": {"box": box, "id": identity, "command": "make test", "ttl": ttl}},
                         boxes=boxes)

    def conclude(self, identity: str) -> None:
        self.assertEqual(self.call("conclude", {"request_id": identity, "verdict": "not-launched", "log": "/dev/null",
                                                "evidence": "unit"})[0], 0)

    def age(self, identity: str, at: str, kind: str = "executions", key: str = "updated_at") -> None:
        path = os.path.join(self.root, kind, f"{identity}.json")
        with open(path) as f:
            data = json.load(f)
        data[key] = at
        with open(path, "w") as f:
            json.dump(data, f)

    def test_the_first_window_opens_and_the_next_one_waits_out_the_gap_while_a_batch_waits(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.assertEqual(self.window("w1")[0], 0, "no measurement concluded on the box: no gap")
        self.assertEqual(self.beat()[0], 0)
        self.conclude("w1")
        rc, out, err = self.window("w2")
        self.assertEqual(rc, 3)
        gap = out["gap"]
        self.assertEqual((gap["box"], gap["after"], gap["gap"], gap["waiting"]), ("mac", "w1", 60, ["rog-7"]))
        self.assertTrue(0 < gap["wait"] <= 60 and gap["ago"] >= 0, gap)
        self.assertRegex(err, r"\AEXECUTION WINDOW mac: measurement w1 concluded on mac [0-9]+s ago, and batches are"
                              r" waiting for mac \(rog-7\): they get 60s to take its slots before the next window"
                              r" \(ludics-lite#667, #719\); [0-9]+s to go\n\Z")
        self.assertFalse(os.path.exists(os.path.join(self.root, "executions", "w2.json")), "nothing written")
        self.assertEqual(self.call("list", {"active": True})[1][0]["state"], "launching", "s is not suspended")

    def test_nobody_waiting_opens_at_once_whatever_is_standing(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.window("w1", gap=None)
        self.conclude("w1")
        self.assertEqual(self.window("w2")[0], 0, "a standing record is no waiter (#719)")
        self.conclude("w2")
        self.beat()
        self.age("rog-7", "2026-01-01T00:00:00+00:00", kind="waiters", key="expires")
        self.assertEqual(self.window("w3")[0], 0, "an expired heartbeat is no waiter")
        self.conclude("w3")
        self.assertEqual(self.beat(box="rog", boxes="mac rog")[0], 0)
        self.assertEqual(self.window("w4", boxes="mac rog")[0], 0, "a waiter on another box is not this one's")

    def test_no_gap_asked_or_a_gap_already_past_opens_at_once(self) -> None:
        self.beat(ttl=3600)
        self.window("w1", gap=None)
        self.conclude("w1")
        self.assertEqual(self.window("w2", gap=0)[0], 0, "--no-gap")
        self.conclude("w2")
        self.assertEqual(self.window("w3", gap=None)[0], 0, "an old client's payload: no gap")
        self.conclude("w3")
        self.age("w3", "2026-01-01T00:00:00+00:00")
        self.age("w2", "2026-01-01T00:00:01")  # naive, as UTC
        self.age("w1", "2026-01-01T00:00:00+00:00")
        self.assertEqual(self.window("w4")[0], 0, "the last measurement concluded long ago")

    def test_any_measurement_on_the_box_starts_the_gap_and_another_boxs_does_not(self) -> None:
        self.assertEqual(self.call("run", request("plain", kind="measurement"))[0], 0)
        self.conclude("plain")
        self.beat()
        rc, out, _ = self.window("w1")
        self.assertEqual((rc, out["gap"]["after"]), (3, "plain"))
        self.age("plain", "2026-01-01T00:00:00+00:00")
        self.assertEqual(self.call("run", request("r", kind="measurement", execution_host="rog"), boxes="mac rog")[0], 0)
        self.conclude("r")
        self.assertEqual(self.window("w2", boxes="mac rog")[0], 0)

    def test_a_waiter_file_that_does_not_parse_counts_as_waiting_on_every_box(self) -> None:
        self.window("w1", gap=0)
        self.conclude("w1")
        os.makedirs(os.path.join(self.root, "waiters"), exist_ok=True)
        with open(os.path.join(self.root, "waiters", "torn.json"), "w") as f:
            f.write("{")
        rc, out, _ = self.window("w2")
        self.assertEqual((rc, out["gap"]["waiting"]), (3, ["torn.json (unreadable)"]))
        self.assertEqual(self.beat()[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.root, "waiters", "torn.json")), "a heartbeat leaves it")

    def test_every_other_admission_check_comes_before_the_gap(self) -> None:
        self.beat()
        self.window("w1")
        self.conclude("w1")
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write("2026-10-18T00:00:00Z id=h1 unit\n")
        rc, _, err = self.window("w2")
        self.assertEqual(rc, 1)
        self.assertIn("launches halted", err)

    def test_a_conclusion_is_stamped_after_the_records_it_restores(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.window("w1")
        self.conclude("w1")
        records = {r["request_id"]: r for r in self.call("list", {})[1]}
        concluded, restored = records["w1"], records["s"]
        self.assertGreaterEqual(concluded["updated_at"], restored["updated_at"])
        self.assertEqual(concluded["history"][-1]["at"], concluded["updated_at"])

    def test_a_retried_window_never_waits(self) -> None:
        self.beat()
        self.window("w1")
        self.conclude("w1")
        self.assertEqual(self.window("w2", gap=0)[0], 0)
        rc, out, _ = self.window("w2")
        self.assertEqual((rc, out["request_id"], out["state"]), (0, "w2", "launching"))

    def test_a_gap_is_a_whole_number_and_a_corrupt_conclusion_time_refuses(self) -> None:
        for bad in (True, -1, "60", 1.5):
            rc, _, err = self.window("w", gap=bad)  # type: ignore[arg-type]
            self.assertEqual((rc, err), (1, "EXECUTION REFUSED: a window's gap must be a whole number of seconds\n"), bad)
        rc, _, err = self.call("window", {"box": "mac", "request": request("w", kind="measurement"), "wait": 1})
        self.assertEqual((rc, err), (1, "EXECUTION REFUSED: window payload must be {box, request}, with an optional gap"
                                        " and deadline\n"))
        self.beat()
        self.window("w1", gap=0)
        self.conclude("w1")
        self.age("w1", "yesterday")
        rc, _, err = self.window("w2")
        self.assertEqual(rc, 1)
        self.assertIn("w1: updated_at 'yesterday' is no ISO 8601 time, so the gap after it cannot be measured", err)


class SlotReservation(RegistryCase):
    """THE SLOT RESERVATION (ludics#1187): the cc loop's standing record, its mark's shape, one per
    box, and the cap it leaves the box's other non-standing work."""

    SLOTS = "mac=4 rog=1"
    BOXES = "mac rog"

    def reserve(self, identity: str = "w-cc-slot-mac-1", host: str = "mac", mark: object = True, action: str = "run",
                **extra: object) -> tuple[int, Any, str]:
        payload = request(identity, worker="coordinator", transport="coordinator", execution_host=host,
                          standing=True, **extra)
        payload["slot_reservation"] = mark
        return self.call(action, payload, boxes=self.BOXES, slots=self.SLOTS)

    def run_(self, identity: str, tip_run: bool = False, reserved_by: str = "", **extra: object) -> tuple[int, Any, str]:
        payload = request(identity, **extra)
        if tip_run:
            payload.update(worker="coordinator", transport="coordinator", tip_run=True)
        if reserved_by:
            payload["reserved_by"] = reserved_by
        return self.call("run", payload, boxes=self.BOXES, slots=self.SLOTS)

    def test_the_reservation_is_kept_on_its_record_fixed_and_one_per_box(self) -> None:
        rc, record, err = self.reserve()
        self.assertEqual(rc, 0, err)
        self.assertEqual((record["slot_reservation"], record["request"]["standing"]), (True, True))
        self.assertNotIn("slot_reservation", record["request"], "beside the request, never in it")
        rc, _, err = self.reserve("w-cc-slot-mac-2")
        self.assertEqual(rc, 1)
        self.assertIn("mac already holds the slot reservation w-cc-slot-mac-1 (one per box)", err)
        rc, _, err = self.call("run", request("w-cc-slot-mac-1", worker="coordinator", transport="coordinator",
                                              standing=True), boxes=self.BOXES, slots=self.SLOTS)
        self.assertEqual(rc, 1)
        self.assertIn("request_id already names a different slot_reservation mark", err)

    def test_the_marks_shape(self) -> None:
        for kwargs, why in (({"mark": "yes"}, "slot_reservation must be true"),
                            ({"action": "reserve"}, "made by execution run only"),
                            ({"host": "rog"}, "rog has 1 correctness slot")):
            with self.subTest(kwargs=kwargs):
                rc, _, err = self.reserve(**kwargs)
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        rc, _, err = self.call("run", {**request("x", standing=True), "slot_reservation": True},
                               boxes=self.BOXES, slots=self.SLOTS)
        self.assertIn("only a coordinator's standing correctness reservation", err)
        rc, _, err = self.call("run", {**request("y", worker="coordinator", transport="coordinator"), "slot_reservation": True},
                               boxes=self.BOXES, slots=self.SLOTS)
        self.assertIn("only a coordinator's standing correctness reservation", err)

    def test_the_box_takes_one_fewer_ordinary_assignment_and_the_loop_run_past_the_count(self) -> None:
        # Base: four non-standing assignments fill mac=4, and the loop's run is refused at 4/4.
        self.assertEqual(self.reserve()[0], 0)
        for n in (1, 2, 3):
            self.assertEqual(self.run_(f"leg-{n}")[0], 0)
        rc, _, err = self.run_("leg-4")
        self.assertEqual(rc, 1)
        self.assertIn("correctness slots 3/3 on mac taken; one more is reserved for the integration loop by w-cc-slot-mac-1", err)
        rc, record, err = self.run_("w-cc-1", tip_run=True, reserved_by="w-cc-slot-mac-1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(record["reserved_by"], "w-cc-slot-mac-1", "kept beside the request")
        # ludics#1706: the reason first, then only the records it counted (not the loop's run in the
        # reserved slot), then the standing ones but the reservation as a count.
        self.assertEqual(self.run_("iter-1", standing=True)[0], 0)
        rc, _, err = self.run_("leg-4")
        self.assertEqual(err, "EXECUTION REFUSED: correctness slots 3/3 on mac taken; one more is reserved for the"
                              " integration loop by w-cc-slot-mac-1; held by leg-1 request=leg-1 coordinator=owner,"
                              " leg-2 request=leg-2 coordinator=owner, leg-3 request=leg-3 coordinator=owner;"
                              " 1 standing record holds no slot\n")
        self.assertEqual(self.run_("w-gpu-1", tip_run=True)[0], 1, "a loop run in an ordinary slot is counted as ever")

    def test_a_cap_the_reservation_fills_names_no_holder(self) -> None:
        # The local review's finding: a spec lowered under a standing reservation leaves 0/0, held by nobody.
        self.assertEqual(self.reserve()[0], 0)
        _, _, err = self.call("run", request("leg-1"), boxes=self.BOXES, slots="mac=1")
        self.assertEqual(err, "EXECUTION REFUSED: correctness slots 0/0 on mac taken; one more is reserved for the"
                              " integration loop by w-cc-slot-mac-1\n")

    def test_a_gpu_loops_run_counts_against_the_workers_slots(self) -> None:
        # The at-open review's finding: a tip-run without reserved_by takes an ordinary slot at run time.
        self.assertEqual(self.reserve()[0], 0)
        self.assertEqual(self.run_("w-gpu-1", tip_run=True)[0], 0)
        for n in (1, 2):
            self.assertEqual(self.run_(f"leg-{n}")[0], 0)
        rc, _, err = self.run_("leg-3")
        self.assertEqual(rc, 1, "cap - 2 ordinary records beside the GPU loop's run")
        self.assertIn("correctness slots 3/3 on mac taken", err)
        self.assertEqual(self.run_("w-cc-1", tip_run=True, reserved_by="w-cc-slot-mac-1")[0], 0)

    def test_reserved_by_names_the_boxs_reservation_beside_the_tip_run_mark(self) -> None:
        self.assertEqual(self.reserve()[0], 0)
        for kwargs, why in (({"tip_run": True, "reserved_by": "w-other"}, "reserved_by names w-other, which is no outstanding"),
                            ({"reserved_by": "w-cc-slot-mac-1"}, "goes with the tip_run mark only"),
                            ({"tip_run": True, "reserved_by": "-x"}, "must be the slot reservation's request id")):
            with self.subTest(kwargs=kwargs):
                rc, _, err = self.run_("w-cc-9", **kwargs)  # pyright: ignore[reportArgumentType]
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        with self.subTest(box="empty"):
            # Nothing outstanding on rog, so the capacity check's early return admitted it before (#1210).
            rc, _, err = self.run_("w-cc-8", tip_run=True, reserved_by="w-cc-slot-mac-1", execution_host="rog")
            self.assertEqual(rc, 1)
            self.assertIn("reserved_by names w-cc-slot-mac-1, which is no outstanding slot reservation on rog"
                          " (the box holds none)", err)
        self.assertIn("(the box holds w-cc-slot-mac-1)", self.run_("w-cc-9", tip_run=True, reserved_by="w-other")[2])

    def test_an_integration_leg_is_kept_beside_the_request_of_a_tip_run_integration_run_only(self) -> None:
        rc, record, err = self.run_("w-mac-1", tip_run=True, integration=True, integration_leg="macos")
        self.assertEqual(rc, 0, err)
        self.assertEqual(record["integration_leg"], "macos")
        self.assertNotIn("integration_leg", record["request"], "beside the request, never in it")
        for kwargs, why in (({"integration": True, "integration_leg": "linux"}, "different integration_leg"),
                            ({"integration": True}, "different integration_leg")):
            self.assertIn(why, self.run_("w-mac-1", tip_run=True, **kwargs)[2])  # pyright: ignore[reportArgumentType]
        for kwargs, why in (({"tip_run": True, "integration": True, "integration_leg": "Mac OS"}, "must be a leg's name"),
                            ({"tip_run": True, "integration": True, "integration_leg": True}, "must be a leg's name"),
                            ({"tip_run": True, "integration_leg": "macos"}, "and integration: true only"),
                            ({"worker": "coordinator", "transport": "coordinator", "integration": True,
                              "integration_leg": "macos"}, "goes with the tip_run mark")):
            with self.subTest(kwargs=kwargs):
                rc, _, err = self.run_("w-mac-2", **kwargs)  # pyright: ignore[reportArgumentType]
                self.assertEqual(rc, 1)
                self.assertIn(why, err)

    def test_without_a_reservation_the_cap_is_as_before(self) -> None:
        for n in (1, 2, 3, 4):
            self.assertEqual(self.run_(f"leg-{n}")[0], 0)
        rc, _, err = self.run_("w-cc-1", tip_run=True)
        self.assertEqual(rc, 1)
        self.assertIn("correctness slots 4/4 on mac taken", err)

    def test_it_is_admitted_under_a_halt(self) -> None:
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write("2026-11-11T00:00:00Z id=h1 cc red at abc\n")
        rc, record, err = self.reserve()
        self.assertEqual(rc, 0, err)
        self.assertIn("as the integration loop's slot reservation", record["history"][-1]["data"]["evidence"])
        self.assertEqual(self.run_("leg-1")[0], 1, "an ordinary reservation is refused as before")


class CapacityRefusal(RegistryCase):
    """THE CAPACITY REFUSAL (ludics#1694): the three refusals a request may be placed past exit 7 under
    --assignment-status alone, their text unchanged; every other refusal keeps its status."""

    def test_each_capacity_site_is_seven_for_assign_and_one_for_everyone_else(self) -> None:
        def full_slots() -> None:
            self.assertEqual(self.call("run", request("held"))[0], 0)

        def reserved_slot() -> None:
            reservation = request("w-cc-slot-mac-1", worker="coordinator", transport="coordinator", standing=True)
            self.assertEqual(self.call("run", {**reservation, "slot_reservation": True}, slots="mac=2")[0], 0)
            self.assertEqual(self.call("run", request("held"), slots="mac=2")[0], 0)

        def measuring() -> None:
            self.assertEqual(self.call("run", request("m", kind="measurement"))[0], 0)

        for plant, slots, said in ((full_slots, "", "correctness slots 1/1 on mac taken"),
                                   (reserved_slot, "mac=2", "correctness slots 1/1 on mac taken; one more is reserved"),
                                   (measuring, "", "a measurement holds mac exclusively")):
            with self.subTest(said=said):
                self.tearDown()
                self.setUp()
                plant()
                alone, _, err = self.call("run", request("next"), slots=slots)
                assigned, out, assign_err = self.call("run", request("next"), slots=slots, assignment=True)
                self.assertEqual((alone, assigned), (1, 7))
                self.assertEqual([h["id"] for h in out["held"]] if out else [], ["m"] if plant is measuring else [],
                                 "THE HELD BOX: only a measurement's refusal answers with its holder")
                self.assertEqual(assign_err, err)
                self.assertIn(said, err)

    def test_a_measurements_own_refusal_and_other_refusals_keep_their_status(self) -> None:
        self.assertEqual(self.call("run", request("held"))[0], 0)
        rc, _, err = self.call("run", request("m", kind="measurement"), assignment=True)
        self.assertEqual(rc, 1, "a measurement's box is its result: never placed")
        self.assertIn("measurement needs mac to itself", err)
        self.assertEqual(self.call("run", request("bad", kind="other"), assignment=True)[0], 5)

    def test_a_held_box_answers_assign_with_its_holders_deadline(self) -> None:
        """THE HELD BOX (ludics#1962): a run and a window refused behind an open window, until when, past it included."""
        def window(identity: str, *, assignment: bool = False) -> tuple[int, Any, str]:
            return self.call("window", {"box": "mac", "request": request(identity, kind="measurement"), "deadline": 600},
                             assignment=assignment)

        self.assertEqual(window("m")[0], 0)
        path = os.path.join(self.root, "executions", "m.json")
        for ago, low, high in ((0, 4190, 4200), (5000, -810, -800)):  # WINDOW_START_WAIT + 600, less the age
            with open(path, encoding="utf-8") as f:
                record = json.load(f)
            for key in ("created_at", "deadline_at", "hold_deadline_at"):
                record[key] = (datetime.fromisoformat(record[key]) - timedelta(seconds=ago)).isoformat()
            with open(path, "w", encoding="utf-8") as f:
                json.dump(record, f)
            for what, status in (("run", 7), ("window", 1)):
                with self.subTest(what=what, ago=ago):
                    def ask(assignment: bool, what: str = what) -> tuple[int, Any, str]:
                        return window("next", assignment=assignment) if what == "window" else self.call(
                            "run", request("next"), assignment=assignment)

                    rc, out, err = ask(True)
                    self.assertEqual((rc, list(out)), (status, ["held"]), err)
                    held, = out["held"]
                    self.assertEqual(held["id"], "m")
                    self.assertTrue(low <= held["left"] <= high, held)
                    self.assertIn(held["facts"].split(" (")[0], err)
                    self.assertEqual(ask(False)[:2], (1, None), "every other caller's stdout and exit are as before")


class NeedLimit(RegistryCase):
    """THE NEED (ludics#2377): a box takes at most ``need_limit`` runs of the need its records name."""

    BOXES, SLOTS = "mac rog", "mac=4 rog=4"

    def ask(self, identity: str, limit: int | None = 1, need: str | None = "cc", *, slots: str = SLOTS, **extra: Any) -> tuple[int, Any, str]:
        beside = {**({"need": need} if need else {}), **({"need_limit": limit} if limit else {})}
        return self.call("run", {**request(identity), **beside, **extra}, boxes=self.BOXES, slots=slots, assignment=True)

    def test_a_run_over_the_limit_is_a_capacity_refusal_that_names_it(self) -> None:
        rc, record, err = self.ask("a", wave="other", movable=True)
        self.assertEqual((rc, record["need"], "need" in record["request"], "need_limit" in record), (0, "cc", False, False), err)
        self.assertEqual(record["history"][0]["data"]["need"], "cc")
        rc, out, err = self.ask("b")
        self.assertEqual((rc, out), (7, {"limit": {"need": "cc", "limit": 1, "runs": ["a"]}}))
        self.assertEqual(err, "EXECUTION REFUSED: mac has 1 of the 1 runs of need cc it takes at once; held by a request=a coordinator=owner\n")
        self.assertEqual(self.call("run", {**request("b"), "need": "cc", "need_limit": 1}, slots="mac=4")[:2], (1, None),
                         "every other caller's stdout and exit are as for a full box")
        self.assertEqual([r["request_id"] for r in self.call("list", {})[1]], ["a"], "a refused run is no record")
        self.assertEqual(self.ask("b", 2)[0], 0)
        self.assertEqual(self.ask("c", 2)[1]["limit"]["runs"], ["a", "b"])
        self.assertEqual(self.ask("c", None)[0], 0, "a call that carries no limit is not limited")

    def test_what_counts(self) -> None:
        done = {"request_id": "x", "verdict": "not-launched", "log": "l", "evidence": "never launched"}
        cases: tuple[tuple[str, dict[str, Any], bool], ...] = (
            ("the need", {"need": "cc"}, True), ("the repository in another case", {"need": "cc", "repository": "O/R"}, True),
            ("another wave's", {"need": "cc", "wave": "v"}, True), ("only reserved", {"need": "cc", "action": "reserve"}, True),
            ("an older assign's, movable", {"movable": True}, True), ("an older assign's, placed", {"placed_for": "y"}, True),
            ("another need", {"need": "cuda", "movable": True}, False), ("another repository", {"need": "cc", "repository": "o/s"}, False),
            ("another box", {"need": "cc", "execution_host": "rog"}, False), ("no need told", {}, False),
            ("a standing reservation", {"standing": True}, False), ("concluded", {"need": "cc", "concluded": True}, False))
        for name, fields, counts in cases:
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                action, over = fields.pop("action", "run"), fields.pop("concluded", False)
                rc, _, err = self.call(action, request("x", **fields), boxes=self.BOXES, slots=self.SLOTS)
                self.assertEqual(rc, 0, err)
                if over:
                    self.assertEqual(self.call("conclude", done)[0], 0)
                self.assertEqual(self.ask("n")[0], 7 if counts else 0)

    def test_a_measurement_is_said_before_the_limit_and_the_limit_before_the_slots(self) -> None:
        self.assertEqual(self.ask("a", slots="mac=1")[0], 0)
        self.assertEqual(list(self.ask("b", slots="mac=1")[1]), ["limit"], "a full box at its limit names the limit")
        self.assertIn("correctness slots 1/1 on mac taken", self.ask("b", 2, slots="mac=1")[2])
        self.tearDown()
        self.setUp()
        self.assertEqual(self.call("run", request("m", kind="measurement"))[0], 0)
        self.assertEqual(list(self.ask("b")[1]), ["held"])

    def test_a_retry_keeps_its_need_and_its_place(self) -> None:
        self.assertEqual(self.call("reserve", {**request("a"), "need": "cc"})[0], 0)
        for need in ("cuda", None):
            rc, _, err = self.ask("a", None, need=need)
            self.assertEqual(rc, 5)
            self.assertIn('request_id already names a different need ("cc")', err)
        rc, record, err = self.ask("a")
        self.assertEqual((rc, record["state"], record["need"]), (0, "launching", "cc"), err)

    def test_a_reserved_record_that_did_not_count_is_judged_when_its_dispatch_makes_it(self) -> None:
        self.assertEqual(self.ask("a")[0], 0)
        self.assertEqual(self.call("reserve", request("b"), slots="mac=4")[0], 0)
        self.assertEqual(self.ask("b")[:2], (7, {"limit": {"need": "cc", "limit": 1, "runs": ["a"]}}))
        b = next(r for r in self.call("list", {})[1] if r["request_id"] == "b")
        self.assertEqual((b["state"], "need" in b), ("reserved", False), "the reservation stands as it was")
        done = {"request_id": "a", "verdict": "not-launched", "log": "l", "evidence": "never launched"}
        self.assertEqual(self.call("conclude", done)[0], 0)
        rc, record, err = self.ask("b")
        self.assertEqual((rc, record["state"], record["need"]), (0, "launching", "cc"), err)
        self.assertEqual(self.ask("c")[1]["limit"]["runs"], ["b"])
        # One that counted already, though from before the field, holds its place.
        self.assertEqual(self.call("reserve", {**request("d"), "movable": True}, slots="mac=4")[0], 0)
        self.assertEqual(self.ask("d")[0], 0)

    def test_a_limit_is_said_before_a_worktree_two_calls_chose(self) -> None:
        def placed(identity: str, limit: int | None) -> tuple[int, Any, str]:
            return self.ask(f"{identity}.on-mac", limit, placed_for=identity, checkout="/r-placed/w-1")

        self.assertEqual(placed("a", 1)[0], 0)
        self.assertEqual(placed("b", 1)[:2], (7, {"limit": {"need": "cc", "limit": 1, "runs": ["a.on-mac"]}}))
        rc, _, err = placed("b", 2)
        self.assertEqual(rc, 5, "with room under the limit the worktree is still no second run's")
        self.assertIn("a.on-mac holds the checkout /r-placed/w-1 on mac", err)
        self.assertEqual(placed("a.on-mac", 1)[0], 5, "an id's collision is said first, limit or none")

    def test_without_a_limit_a_held_worktree_is_said_before_a_full_box(self) -> None:
        mine = {"placed_for": "a", "checkout": "/r-placed/w-1"}
        self.assertEqual(self.ask("a.on-mac", None, slots="mac=1", **mine)[0], 0)
        for what, limit, extra in (("another call's choice", None, {"placed_for": "b"}), ("a worker's own checkout", None, {}),
                                   ("under a limit it is not over", 2, {"placed_for": "b"})):
            with self.subTest(what=what):
                rc, out, err = self.ask("b.on-mac", limit, slots="mac=1", **{"checkout": "/r-placed/w-1", **extra})
                self.assertEqual((rc, out), (5, None), err)
                self.assertIn("a.on-mac holds the checkout /r-placed/w-1 on mac", err)
        self.assertEqual(self.ask("b.on-mac", None, slots="mac=1", placed_for="b", checkout="/r-placed/w-2")[0], 7, "the box is full")

    def test_the_shape(self) -> None:
        for fields in ({"need": "c c"}, {"need": 1}, {"need": "cc", "standing": True, "checkout": "/w"}, {"need": "cc", "kind": "measurement"}):
            with self.subTest(fields=fields):
                rc, _, err = self.call("run", request("a", **fields))
                self.assertEqual(rc, 1)
                self.assertIn("need, one plain word, names a non-standing correctness run's class", err)
        for fields in ({"need_limit": 1}, *({"need": "cc", "need_limit": n} for n in (0, True, "1", 1.0))):
            with self.subTest(fields=fields):
                rc, _, err = self.call("run", request("a", **fields))
                self.assertEqual(rc, 1)
                self.assertIn("need_limit, a whole number >= 1, bounds the runs of the need beside it", err)

    def test_two_calls_never_both_take_the_last_place(self) -> None:
        """The first call stops inside the lock, its record not yet published; the second, a program, is started there."""
        second = json.dumps({**request("b"), "need": "cc", "need_limit": 1})
        argv = ["registry", self.root, "run", "owner", "token", second, "mac", "mac=4", "", "", "", "--assignment-status"]
        started: list[subprocess.Popen[str]] = []
        real = os.replace

        def replace(source: str, target: str) -> None:
            if not started and os.path.basename(os.path.dirname(str(target))) == "executions":
                started.append(subprocess.Popen([sys.executable, "-c", CALLER, os.path.abspath(registry.__file__ or ""), json.dumps(argv)],
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
                assert started[0].stdout is not None
                self.assertEqual(started[0].stdout.readline(), "started\n")
                with contextlib.suppress(subprocess.TimeoutExpired):
                    started[0].wait(2)
            real(source, target)

        with mock.patch("os.replace", side_effect=replace):
            self.assertEqual(self.ask("a")[0], 0)
        out, err = started[0].communicate(timeout=60)
        self.assertEqual((started[0].returncode, out), (7, '{"limit":{"need":"cc","limit":1,"runs":["a"]}}\n'), err)
        self.assertEqual([r["request_id"] for r in self.call("list", {})[1]], ["a"])


CALLER = """import json, runpy, sys
print("started", flush=True)
path, sys.argv = sys.argv[1], json.loads(sys.argv[2])
runpy.run_path(path)
"""


class PlacedRequest(RegistryCase):
    """THE PLACED REQUEST (ludics#1694): ``placed_for`` beside the request, fixed, and one record per
    request in every state, however the callers raced."""

    BOXES = "mac rog"

    def placed(self, identity: str, original: object, **extra: object) -> tuple[int, Any, str]:
        return self.call("run", {**request(identity, worker="w-1", **extra), "placed_for": original}, boxes=self.BOXES)

    def test_it_is_kept_beside_the_request_and_fixed(self) -> None:
        payload = {**request("a.on-rog", worker="w-1", execution_host="rog"), "placed_for": "a"}
        rc, record, err = self.call("reserve", payload, boxes=self.BOXES)
        self.assertEqual(rc, 0, err)
        self.assertEqual(record["placed_for"], "a")
        self.assertNotIn("placed_for", record["request"], "beside the request, never in it")
        rc, _, err = self.call("run", request("a.on-rog", worker="w-1", execution_host="rog"), boxes=self.BOXES)
        self.assertEqual(rc, 1)
        self.assertIn("request_id already names a different placed_for", err)
        self.assertEqual(self.call("reserve", payload, boxes=self.BOXES)[0], 0, "the same again is a retry")
        for assignment, status in ((False, 1), (True, 5)):
            rc, _, err = self.call("run", payload, boxes=self.BOXES, assignment=assignment)
            self.assertEqual(rc, status, "a reserved placed run is never dispatched, a stale caller's listing notwithstanding")
            self.assertIn("a.on-rog is a run placed for a and is reserved, not dispatched", err)

    def test_a_movable_mark_is_kept_and_no_part_of_a_retry(self) -> None:
        plain = request("a", worker="w-1", execution_host="rog")
        rc, record, err = self.call("reserve", {**plain, "movable": True}, boxes=self.BOXES)
        self.assertEqual((rc, record["movable"], "movable" in record["request"]), (0, True, False), err)
        rc, record, err = self.call("run", plain, boxes=self.BOXES)
        self.assertEqual((rc, record["state"], record["movable"]), (0, "launching", True), err)
        for value, extra in ((False, {}), ("yes", {}), (True, {"standing": True}), (True, {"kind": "measurement"})):
            with self.subTest(value=value, extra=extra):
                rc, _, err = self.call("run", {**request("b", worker="w-1", execution_host="rog", **extra), "movable": value}, boxes=self.BOXES)
                self.assertEqual(rc, 1)
                self.assertIn("movable, true or absent, marks a non-standing correctness run", err)

    def test_its_shape(self) -> None:
        cases: tuple[tuple[str, dict[str, object], str], ...] = (("-x", {}, "placed_for must be the request id"),
                                     ("A.ON-ROG", {}, "so it is another request id"),
                                     ("a", {"kind": "measurement"}, "only a non-standing correctness reservation"),
                                     ("a", {"standing": True}, "only a non-standing correctness reservation"))
        for original, extra, why in cases:
            with self.subTest(why=why):
                rc, _, err = self.placed("a.on-rog", original, execution_host="rog", **extra)
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        rc, _, err = self.call("window", {"box": "mac", "request": request("w", kind="measurement"), "placed_for": "x"})
        self.assertNotEqual(rc, 0)

    def test_one_request_is_dispatched_once_in_any_state(self) -> None:
        # The original first: its placed run on another box is refused, as AssignmentInput (5 for assign).
        self.assertEqual(self.call("run", request("a", worker="w-1"), boxes=self.BOXES)[0], 0)
        rc, _, err = self.placed("a.on-rog", "a", execution_host="rog")
        self.assertEqual(rc, 1)
        self.assertIn("a already answers or names request a (state launching)", err)
        self.assertEqual(self.call("run", {**request("b.on-rog", worker="w-1", execution_host="rog"), "placed_for": "b"},
                                   boxes=self.BOXES, assignment=True)[0], 0)
        # ... and the placed run first: the original, and a second placement, are refused, even concluded.
        concluded = {"request_id": "b.on-rog", "verdict": "not-launched", "log": "l", "evidence": "never launched"}
        self.assertEqual(self.call("conclude", concluded, boxes=self.BOXES)[0], 0)
        for payload in (request("b", worker="w-1"), {**request("b.on-mac", worker="w-1"), "placed_for": "B"}):
            with self.subTest(request_id=payload["request_id"]):
                rc, _, err = self.call("run", payload, boxes=self.BOXES, assignment=True)
                self.assertEqual(rc, 5)
                self.assertIn("b.on-rog already answers or names request", err)
        # The other insertion order: a worker's own `d.on-rog` placed on mac first, then `d` placed on rog.
        roomy = "mac=4 rog=4"
        self.assertEqual(self.call("run", {**request("d.on-rog.on-mac", worker="w-1"), "placed_for": "d.on-rog"},
                                   boxes=self.BOXES, slots=roomy)[0], 0)
        rc, _, err = self.call("run", {**request("d.on-rog", worker="w-1", execution_host="rog"), "placed_for": "d"},
                               boxes=self.BOXES, slots=roomy)
        self.assertEqual(rc, 1)
        self.assertIn("d.on-rog.on-mac already answers or names request d", err)
        # A placed record's own id is no request another placement answers (a call placing `c` and `c.on-rog`).
        self.assertEqual(self.placed("c.on-rog", "c", execution_host="rog")[0], 0)
        rc, _, err = self.placed("c.on-rog.on-mac", "c.on-rog")
        self.assertEqual(rc, 1)
        self.assertIn("c.on-rog already answers or names request c.on-rog", err)

    def test_two_placements_never_share_an_outstanding_worktree(self) -> None:
        self.assertEqual(self.call("run", {**request("a.on-rog", worker="w-1", execution_host="rog", checkout="/r-placed/w-1-1"),
                                           "placed_for": "a"}, boxes=self.BOXES, slots="rog=2")[0], 0)
        rc, _, err = self.call("run", {**request("b.on-rog", worker="w-1", execution_host="rog", checkout="/r-placed/w-1-1"),
                                       "placed_for": "b"}, boxes=self.BOXES, slots="rog=2")
        self.assertEqual(rc, 1)
        self.assertIn("a.on-rog holds the checkout /r-placed/w-1-1 on rog", err)
        concluded = {"request_id": "a.on-rog", "verdict": "not-launched", "log": "l", "evidence": "never launched"}
        self.assertEqual(self.call("conclude", concluded, boxes=self.BOXES)[0], 0)
        self.assertEqual(self.call("run", {**request("b.on-rog", worker="w-1", execution_host="rog", checkout="/r-placed/w-1-1"),
                                           "placed_for": "b"}, boxes=self.BOXES, slots="rog=2")[0], 0, "a concluded run's is reused")

    def test_a_live_placed_worktree_is_held_whichever_came_second_and_however_spelled(self) -> None:
        slots = "rog=4"
        self.assertEqual(self.call("run", request("plain", worker="w-1", execution_host="rog", checkout="/r-placed/w-1/"),
                                   boxes=self.BOXES, slots=slots)[0], 0)
        rc, _, err = self.call("run", {**request("a.on-rog", worker="w-1", execution_host="rog", checkout="/R-placed/w-1"),
                                       "placed_for": "a"}, boxes=self.BOXES, slots=slots)
        self.assertEqual(rc, 1)
        self.assertIn("plain holds the checkout /r-placed/w-1/ on rog", err)
        self.assertEqual(self.call("run", {**request("b.on-rog", worker="w-1", execution_host="rog", checkout="/r-placed/w-2"),
                                           "placed_for": "b"}, boxes=self.BOXES, slots=slots)[0], 0)
        rc, _, err = self.call("run", request("late", worker="w-1", execution_host="rog", checkout="/r-placed/./w-2"),
                               boxes=self.BOXES, slots=slots)
        self.assertEqual(rc, 1, "a plain request arriving second is refused a live placed worktree too")
        self.assertIn("b.on-rog holds the checkout /r-placed/w-2 on rog", err)
        self.assertEqual(self.call("run", request("other", worker="w-1", execution_host="rog", checkout="/r-placed/w-1/"),
                                   boxes=self.BOXES, slots=slots)[0], 0, "two plain records keep today's rule")
        # A `//` root is the same directory on POSIX: held in both arrival orders.
        self.assertEqual(self.call("run", request("root2", worker="w-1", execution_host="rog", checkout="//r-placed/w-3"),
                                   boxes=self.BOXES, slots="rog=6")[0], 0)
        rc, _, err = self.call("run", {**request("c.on-rog", worker="w-1", execution_host="rog", checkout="/r-placed/w-3"),
                                       "placed_for": "c"}, boxes=self.BOXES, slots="rog=6")
        self.assertEqual(rc, 1)
        self.assertIn("root2 holds the checkout //r-placed/w-3 on rog", err)
        self.assertEqual(self.call("run", {**request("d.on-rog", worker="w-1", execution_host="rog", checkout="/r-placed/w-4"),
                                           "placed_for": "d"}, boxes=self.BOXES, slots="rog=6")[0], 0)
        rc, _, err = self.call("run", request("root4", worker="w-1", execution_host="rog", checkout="///r-placed/w-4"),
                               boxes=self.BOXES, slots="rog=6")
        self.assertEqual(rc, 1)
        self.assertIn("d.on-rog holds the checkout /r-placed/w-4 on rog", err)


class PendingWindow(RegistryCase):
    """THE PENDING WINDOW (ludics#1187): a window non-standing correctness records keep from opening is
    answered pending with a mark, renewed by a retry and removed when it opens."""

    def window(self, identity: str = "m-1") -> tuple[int, Any, str]:
        return self.call("window", {"box": "mac", "request": request(identity, kind="measurement")}, slots="mac=4")

    def marks(self) -> list[dict[str, Any]]:
        rc, out, _ = self.call("pending-windows", {})
        self.assertEqual(rc, 0)
        return cast(list[dict[str, Any]], out)

    def test_a_window_beside_a_loop_run_is_pending_then_opens_once_it_concludes(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.assertEqual(self.call("run", request("run-1"), slots="mac=4")[0], 0)
        rc, out, err = self.window()
        self.assertEqual(rc, 3, err)
        self.assertEqual((out["pending"]["box"], out["pending"]["id"], out["pending"]["blockers"]), ("mac", "m-1", ["run-1"]))
        self.assertIn("EXECUTION WINDOW mac: window m-1 pending: run-1 outstanding on mac", err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "executions", "m-1.json")), "no record")
        self.assertEqual([r["state"] for r in self.call("list", {})[1] if r["request_id"] == "s"], ["launching"], "no suspension")
        marks = self.marks()
        self.assertEqual([(m["box"], m["id"], m["worker"]) for m in marks], [("mac", "m-1", "m-1")])
        self.assertTrue(0 < marks[0]["expires_left"] <= registry.PENDING_TTL)
        self.assertEqual(self.window()[0], 3, "a retry renews it")
        self.assertEqual(len(self.marks()), 1)
        self.assertEqual(self.call("conclude", {"request_id": "run-1", "verdict": "not-launched", "log": "-",
                                                "evidence": "unit"})[0], 0)
        self.assertEqual(self.window()[0], 0, "the box is free: the window opens")
        self.assertEqual(self.marks(), [], "and its mark is gone")

    def test_an_expired_mark_is_no_mark_and_the_next_write_sweeps_it(self) -> None:
        self.assertEqual(self.call("run", request("run-1"), slots="mac=4")[0], 0)
        self.window("m-1")
        path = os.path.join(self.root, "pending-windows", "m-1.json")
        with open(path) as f:
            mark = json.load(f)
        with open(path, "w") as f:
            json.dump({**mark, "expires": "2026-01-01T00:00:00+00:00"}, f)
        self.assertEqual(self.marks(), [])
        self.window("m-2")
        self.assertFalse(os.path.exists(path), "swept")
        with open(os.path.join(self.root, "pending-windows", "bad.json"), "w") as f:
            f.write("nonsense")
        self.assertIn({"id": "bad", "unreadable": True}, self.marks())
        # A directory it cannot list is no empty one (the review's round 1): fail-closed, as the waiters are.
        directory = os.path.join(self.root, "pending-windows")
        with mock.patch.object(registry.os, "listdir", side_effect=PermissionError(13, "denied")):
            self.assertEqual(registry.live_pending(registry.Path(directory), datetime.now(timezone.utc)),
                             [{"id": f"{directory} (unlistable)", "unreadable": True}])

    def test_other_refusals_write_no_mark(self) -> None:
        # Behind another measurement: refused as before. Under a halt: the halt's refusal.
        self.assertEqual(self.window("m-1")[0], 0)
        rc, _, err = self.window("m-2")
        self.assertEqual(rc, 1)
        self.assertIn("measurement window m-1 is already open on mac", err)
        self.assertEqual(self.call("conclude", {"request_id": "m-1", "verdict": "not-launched", "log": "-",
                                                "evidence": "unit"})[0], 0)
        self.assertEqual(self.call("run", request("run-1"), slots="mac=4")[0], 0)
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write("2026-11-11T00:00:00Z id=h1 red\n")
        rc, _, err = self.window("m-3")
        self.assertEqual(rc, 1)
        self.assertIn("launches halted", err)
        self.assertEqual(self.marks(), [])
        # The local review's finding: a triage window the halt's triage refuses (another owner) is
        # refused as before, the box's records notwithstanding, and holds no loop back.
        self.assertEqual(self.call("run", request("tri-1", triage_reason="red"), slots="mac=4")[0], 0)
        rc, _, err = self.call("window", {"box": "mac", "request": request("tri-m", kind="measurement", triage_reason="red")},
                               slots="mac=4")
        self.assertEqual(rc, 1, err)
        self.assertIn("the halt's triage has one owner", err)
        self.assertEqual(self.marks(), [])
        self.assertEqual(self.call("pending-windows", {"x": 1})[0], 1, "the reader takes the empty payload")


class Waiters(RegistryCase):
    """ludics-lite#719: ``wait`` records a heartbeat outside the executions and answers as ``list``."""

    def waiter(self, **change: object) -> dict[str, object]:
        base: dict[str, object] = {"box": "mac", "id": "rog-7", "command": "make test", "ttl": 45}
        base.update(change)
        return base

    def read(self, identity: str = "rog-7") -> dict[str, Any]:
        with open(os.path.join(self.root, "waiters", f"{identity}.json")) as f:
            return json.load(f)

    def test_a_heartbeat_answers_with_the_listing_and_records_the_waiter_until_its_expiry(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        rc, out, err = self.call("wait", {"waiter": self.waiter(), "active": True, "compact": True})
        self.assertEqual((rc, err, [r["request_id"] for r in out]), (0, "", ["s"]))
        self.assertNotIn("history", out[0], "the list options apply")
        data = self.read()
        self.assertEqual((data["box"], data["id"], data["command"]), ("mac", "rog-7", "make test"))
        seen, expires = (datetime.fromisoformat(data[key]) for key in ("seen", "expires"))
        self.assertEqual((expires - seen).total_seconds(), 45)
        self.assertEqual(os.listdir(os.path.join(self.root, "executions")), ["s.json"], "no record written")

    def test_a_heartbeat_removes_the_expired_waiters_and_keeps_the_rest(self) -> None:
        self.call("wait", {"waiter": self.waiter(id="old")})
        self.call("wait", {"waiter": self.waiter(id="live", ttl=3600)})
        path = os.path.join(self.root, "waiters", "old.json")
        with open(path) as f:
            data = json.load(f)
        data["expires"] = "2026-01-01T00:00:00+00:00"
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.call("wait", {"waiter": self.waiter()})[0], 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, "waiters"))), [".lock", "live.json", "rog-7.json"])

    def test_a_waiter_is_validated_whole(self) -> None:
        cases: list[tuple[object, str]] = [
            ({}, "a wait payload is {waiter, ...list options}"),
            ({"waiter": self.waiter(extra=1)}, "a waiter is {box or request, id, command, ttl}"),
            ({"waiter": self.waiter(request="s")}, "a waiter is {box or request, id, command, ttl}"),
            ({"waiter": {"id": "x", "command": "c", "ttl": 9}}, "a waiter is {box or request, id, command, ttl}"),
            ({"waiter": self.waiter(id="../x")}, "invalid waiter id"),
            ({"waiter": self.waiter(command=" ")}, "command must be a nonempty string"),
            ({"waiter": self.waiter(ttl=0)}, "a waiter's ttl must be a whole number of seconds from 1 to 3600"),
            ({"waiter": self.waiter(ttl=True)}, "a waiter's ttl must be a whole number of seconds from 1 to 3600"),
            ({"waiter": self.waiter(box="rgo")}, "waiter box rgo: no FLEET_BOXES entry (mac) is that box"),
            ({"waiter": self.waiter(), "verbose": True}, "list options must be active/compact/inputs booleans and a host"),
        ]
        for payload, why in cases:
            rc, _, err = self.call("wait", payload)
            self.assertEqual(rc, 1, payload)
            self.assertIn(why, err, payload)
        self.assertEqual(self.call("wait", {"waiter": self.waiter(box="MAC")})[0], 0, "a roster entry by case")

    def test_removal_and_renewal_are_serialized_under_the_waiters_lock(self) -> None:
        # Local review of #719: a removal racing a renewal could delete the renewed heartbeat.
        os.makedirs(os.path.join(self.root, "waiters"))
        lock = os.open(os.path.join(self.root, "waiters", ".lock"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        results: list[int] = []
        thread = threading.Thread(target=lambda: results.append(self.call("wait", {"waiter": self.waiter()})[0]))
        thread.start()
        thread.join(0.5)
        self.assertEqual((results, os.listdir(os.path.join(self.root, "waiters"))), ([], [".lock"]), "it waits")
        fcntl.flock(lock, fcntl.LOCK_UN)
        thread.join(10)
        self.assertEqual(results, [0])
        self.assertTrue(os.path.exists(os.path.join(self.root, "waiters", "rog-7.json")))

    def test_a_leg_names_its_request_and_waits_for_that_records_box(self) -> None:
        # Round 1 of #736: a leg learns its box from the read that finds its record suspended.
        self.assertEqual(self.call("run", request("s", standing=True, execution_host="rog"), boxes="mac rog")[0], 0)
        waiter = {"request": "s", "id": "agent-9", "command": "tools/check.sh", "ttl": 45}
        rc, out, _ = self.call("wait", {"waiter": waiter}, boxes="mac rog")
        self.assertEqual((rc, [r["request_id"] for r in out]), (0, ["s"]))
        self.assertEqual(self.read("agent-9")["box"], "rog")
        rc, out, _ = self.call("wait", {"waiter": {**waiter, "request": "nobody", "id": "agent-10"}}, boxes="mac rog")
        self.assertEqual(rc, 0, "an unknown request is the leg's to refuse, on the listing")
        self.assertFalse(os.path.exists(os.path.join(self.root, "waiters", "agent-10.json")), "and nobody waits")

    def test_a_waiter_that_is_done_removes_its_heartbeat(self) -> None:
        # Round 2 of #736: a batch that holds its slot, or was refused, no longer needs the gap.
        self.call("wait", {"waiter": self.waiter()})
        self.call("wait", {"waiter": self.waiter(id="other")})
        rc, out, _ = self.call("wait", {"waiter": {"id": "rog-7", "done": True}})
        self.assertEqual((rc, out), (0, []))
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, "waiters"))), [".lock", "other.json"])
        self.assertEqual(self.call("wait", {"waiter": {"id": "rog-7", "done": True}})[0], 0, "a repeat is no error")
        for bad in ({"id": "rog-7", "done": False}, {"id": "../x", "done": True}, {"id": 7, "done": True}):
            rc, _, err = self.call("wait", {"waiter": bad})
            self.assertEqual((rc, err), (1, "EXECUTION REFUSED: a waiter that is done is {id, done: true}\n"), bad)

    def test_a_fresh_anchor_with_no_state_root_answers_a_heartbeat(self) -> None:
        # Round 5 of #736: `wait` takes no lease, so nothing has created the state root yet.
        shutil.rmtree(self.root)
        rc, out, _ = self.call("wait", {"waiter": self.waiter()})
        self.assertEqual((rc, out), (0, []))
        self.assertEqual(self.read()["id"], "rog-7")
        shutil.rmtree(self.root)
        self.assertEqual(self.call("wait", {"waiter": {"id": "rog-7", "done": True}})[0], 0)
        os.makedirs(self.root, exist_ok=True)

    def test_a_waiter_file_gone_mid_scan_is_nobody_waiting(self) -> None:
        # Round 5 of #736: a release between the listing and the read is not an unreadable file.
        self.call("wait", {"waiter": self.waiter()})
        directory = registry.Path(self.root) / "waiters"
        real = registry.Path.read_text

        def vanishing(path: registry.Path, *args: Any, **kwargs: Any) -> str:
            if path.name == "rog-7.json":
                path.unlink()
            return real(path, *args, **kwargs)

        with mock.patch.object(registry.Path, "read_text", vanishing):
            self.assertEqual(registry.fresh_waiters(directory, "mac", "", datetime.now(timezone.utc)), [])

    def test_a_heartbeat_and_a_windows_admission_cannot_pass_each_other(self) -> None:
        # Round 6 of #736: both take waiters/.lock -- the window from its waiter check through its
        # publication, the heartbeat through the listing it answers with, read after it.
        self.assertEqual(self.call("run", request("m", kind="measurement"))[0], 0)
        self.assertEqual(self.call("conclude", {"request_id": "m", "verdict": "not-launched", "log": "/dev/null",
                                                "evidence": "unit"})[0], 0)
        os.makedirs(os.path.join(self.root, "waiters"), exist_ok=True)
        lock = os.open(os.path.join(self.root, "waiters", ".lock"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        answers: list[tuple[int, Any, str]] = []
        window = threading.Thread(target=lambda: answers.append(self.call(
            "window", {"box": "mac", "request": request("w", kind="measurement"), "gap": 60})))
        window.start()
        window.join(0.5)
        self.assertEqual(answers, [], "the window waits for the lock before it reads the waiters")
        fcntl.flock(lock, fcntl.LOCK_UN)
        window.join(10)
        self.assertEqual(answers[0][0], 0, "nobody was waiting: it opened")
        rc, out, _ = self.call("wait", {"waiter": self.waiter(), "active": True})
        self.assertEqual((rc, [r["request_id"] for r in out]), (0, ["w"]), "the heartbeat's listing sees the window")

    def test_a_long_command_is_cut_to_300_characters(self) -> None:
        self.call("wait", {"waiter": self.waiter(command="x" * 400)})
        self.assertEqual(len(self.read()["command"]), 300)


class WindowDeadline(RegistryCase):
    """A legacy stored deadline plus separate pending/opened hold timing for current waiters."""

    def window(self, identity: str = "w", extra: dict[str, object] | None = None) -> tuple[int, Any, str]:
        return self.call("window", {"box": "mac", "request": request(identity, kind="measurement"), **(extra or {})})

    def test_a_pending_window_records_its_provisional_deadline(self) -> None:
        before = datetime.now(timezone.utc)
        rc, out, _ = self.window(extra={"deadline": 7200})
        self.assertEqual((rc, out["deadline"]), (0, 7200))
        due = datetime.fromisoformat(out["hold_deadline_at"])
        self.assertEqual(datetime.fromisoformat(out["deadline_at"]),
                         datetime.fromisoformat(out["created_at"]) + timedelta(seconds=7200))
        provisional = registry.WINDOW_START_WAIT + 7200
        self.assertLessEqual(abs((due - before).total_seconds() - provisional), 5)
        self.assertNotIn("deadline", out["request"], "beside the request, never in it")
        rc, listed, _ = self.call("list", {"active": True, "compact": True})
        self.assertEqual((rc, listed[0]["deadline_at"]), (0, out["hold_deadline_at"]))
        # The listing gives the time left by the anchor's clock (round 1 of #771); the record keeps none.
        self.assertTrue(provisional - 10 <= listed[0]["deadline_left"] <= provisional, listed[0]["deadline_left"])
        self.assertNotIn("deadline_left", out)
        with open(os.path.join(self.root, "executions", "w.json")) as f:
            self.assertNotIn("deadline_left", json.load(f))
        rc, waited, _ = self.call("wait", {"waiter": {"box": "mac", "id": "r-1", "command": "x", "ttl": 30}})
        self.assertTrue(provisional - 10 <= waited[0]["deadline_left"] <= provisional)
        # A window without one records neither field.
        self.assertEqual(self.call("conclude", {"request_id": "w", "verdict": "not-launched", "log": "/dev/null",
                                                "evidence": "unit"})[0], 0)
        rc, out, _ = self.window("w2")
        self.assertEqual((rc, {"deadline", "deadline_at"} & set(out)), (0, set()))

    def opening(self) -> tuple[int, Any, str]:
        return self.call("hold-open", {"request_id": "w", "execution_host": "mac", "evidence": "drained"})

    def test_only_the_current_leg_can_report_its_end_and_the_anchor_ages_it(self) -> None:
        self.window(extra={"deadline": 1800})
        first = {"request_id": "w", "execution_host": "mac", "evidence": "leg", "leg_attempt": "a" * 16}
        self.assertEqual(self.call("leg-end", first)[0], 1, "no release")
        self.assertEqual(self.call("release", first)[0], 0)
        _, opened, _ = self.opening()
        rc, ended, err = self.call("leg-end", first)
        self.assertEqual(rc, 0, err)
        at = datetime.fromisoformat(ended["leg_ended_at"])
        self.assertEqual(ended, {**opened, "leg_ended_at": at.isoformat()})
        self.assertNotIn("lease_token", ended)
        path = Path(self.root, "executions", "w.json")
        stored: dict[str, Any] = json.loads(path.read_text())
        self.assertNotIn("leg_ended_ago", stored)
        for bad in ({"leg_ended_at": "bad"}, {"leg_attempt": False}, {"window": False}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid leg_"):
                registry.validate_record({**stored, **bad}, path)
        with mock.patch.object(registry, "datetime", wraps=datetime) as clock:
            for seconds, age in [(-1, 0), (599.9, 599), (600, 600)]:
                clock.now.return_value = at + timedelta(seconds=seconds)
                _, [listed], _ = self.call("list", {"active": True, "compact": True})
                self.assertEqual(listed["leg_ended_ago"], age)
                self.assertIn("deadline_left", listed)
                self.assertEqual(self.call("leg-end", first)[1], ended, "a retry cannot restart the grace")
        second = {**first, "leg_attempt": "b" * 16}
        _, released, _ = self.call("release", second)
        self.assertEqual(released, {**opened, "leg_attempt": second["leg_attempt"]})
        self.assertEqual(self.call("leg-end", first)[0], 1, "a late report for the previous release")
        self.assertEqual(self.call("leg-end", second)[0], 0)
        self.assertNotIn("leg_ended_at", self.opening()[1], "a later hold clears the stamp even on a running window")
        self.assertEqual(self.call("leg-end", second)[0], 1)

    def test_holds_opening_in_reverse_release_order_report_the_last_exit(self) -> None:
        self.window()
        first = {"request_id": "w", "execution_host": "mac", "evidence": "leg", "leg_attempt": "a" * 16}
        second = {**first, "leg_attempt": "b" * 16}
        for payload in (first, second):
            self.assertEqual(self.call("release", payload)[0], 0)
        for payload in (second, first):
            rc, opened, err = self.call("hold-open", payload)
            self.assertEqual(rc, 0, err)
            self.assertEqual(opened["leg_attempt"], payload["leg_attempt"])
            self.assertNotIn("leg_ended_at", opened)
            self.assertIn("leg_ended_at", self.call("leg-end", payload)[1])
        self.assertEqual(self.call("leg-end", second)[0], 1)

    def test_a_leg_end_is_bound_to_its_open_window_and_host(self) -> None:
        payload = {"request_id": "w", "execution_host": "mac", "evidence": "leg", "leg_attempt": "a" * 16}
        self.assertEqual(self.call("run", request("other", standing=True))[0], 0)
        for action in ("release", "leg-end"):
            self.assertEqual(self.call(action, {**payload, "request_id": "other"})[0], 1)
        self.window()
        self.assertEqual(self.call("release", {**payload, "leg_attempt": "bad"})[0], 1)
        self.assertEqual(self.call("release", payload)[0], 0)
        for bad in ({"execution_host": "rog"}, {"log": "l"}, {"deadline": 60}, {"leg_attempt": None}):
            with self.subTest(bad=bad):
                self.assertEqual(self.call("leg-end", {**payload, **bad})[0], 1)
        self.assertEqual(self.call("leg-end", {k: v for k, v in payload.items() if k != "execution_host"})[0], 1)
        _, records, _ = self.call("list", {"active": True})
        self.assertFalse(any("leg_ended_at" in record for record in records))
        self.assertEqual(self.call("conclude", {"request_id": "w", "verdict": "not-launched", "log": "l", "evidence": "done"})[0], 0)
        self.assertEqual(self.call("leg-end", payload)[0], 1)

    def test_a_hold_opens_its_budget_after_waiting_longer_than_that_budget(self) -> None:
        _, assigned, _ = self.window(extra={"deadline": 60})
        opened = datetime.fromisoformat(assigned["created_at"]) + timedelta(minutes=20)
        with mock.patch.object(registry, "datetime", wraps=datetime) as clock:
            clock.now.return_value = opened
            rc, held, err = self.opening()
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(datetime.fromisoformat(held["hold_deadline_at"]), opened + timedelta(seconds=60))
            clock.now.return_value = opened + timedelta(seconds=30)
            again = self.opening()[1]
            self.assertEqual(again["hold_deadline_at"], held["hold_deadline_at"], "a retry cannot renew it")
            # Lease-free, so its answer carries no lease token, the first or a retry (THE LEASE TOKEN).
            self.assertFalse("lease_token" in held or "lease_token" in again)
            self.assertEqual(self.call("list", {})[1][0]["deadline_left"], 30)
            clock.now.return_value = opened + timedelta(seconds=61)
            self.assertEqual(self.call("list", {})[1][0]["deadline_left"], 0, "a crashed hold stays bounded")

    def test_a_waiter_is_not_refused_while_a_delayed_hold_is_within_budget(self) -> None:
        from ludics.fleetworker import slot
        from ludics.fleetworker.config import load_config

        _, assigned, _ = self.window(extra={"deadline": 60})
        opened = datetime.fromisoformat(assigned["created_at"]) + timedelta(minutes=20)
        with mock.patch.object(registry, "datetime", wraps=datetime) as clock:
            clock.now.return_value = opened
            self.opening()
            clock.now.return_value = opened + timedelta(seconds=30)
            first = self.call("list", {})[1]
        cfg = load_config("/x/issue-wave/scripts/fleet-worker.sh", {"FLEET_LOCAL_BOX": "mac"}, host="mac")
        with mock.patch.object(slot, "read_registry", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(slot.await_measurements(cfg, "mac", first, slot.BY_DEADLINE, ["true"]), [])

    def test_opening_requires_the_windows_host_and_never_reopens_a_conclusion(self) -> None:
        self.window(extra={"deadline": 60})
        for host in (None, "other"):
            payload = {"request_id": "w", "evidence": "drained"}
            if host is not None:
                payload["execution_host"] = host
            self.assertEqual(self.call("hold-open", payload)[0], 1)
        self.call("conclude", {"request_id": "w", "verdict": "not-launched", "log": "/dev/null", "evidence": "unit"})
        self.assertEqual(self.opening()[0], 1)

    def on_file(self, identity: str = "w") -> Any:
        """The record as written, lease token and all: an answer is lease-free (THE LEASE TOKEN), so a
        test that plants a record builds it from the file, never from the answer."""
        with open(os.path.join(self.root, "executions", f"{identity}.json"), encoding="utf-8") as stream:
            return json.load(stream)

    def test_historical_windows_without_a_hold_opening_still_validate(self) -> None:
        self.assertEqual(self.window(extra={"deadline": 60})[0], 0)
        record = self.on_file()
        del record["hold_opened_at"]
        del record["hold_deadline_at"]
        record["deadline_at"] = (datetime.fromisoformat(record["created_at"]) + timedelta(seconds=60)).isoformat()
        with open(os.path.join(self.root, "executions", "w.json"), "w") as stream:
            json.dump(record, stream)
        self.assertEqual(self.call("list", {})[0], 0)
        rc, again, _ = self.opening()
        self.assertEqual((rc, again["deadline_at"]), (0, record["deadline_at"]))
        self.assertNotIn("hold_opened_at", again, "upgrading cannot renew a historical window")

    def test_legacy_deadline_stays_readable_pending_opened_and_concluded(self) -> None:
        _, pending, _ = self.window(extra={"deadline": 60})
        _, opened, _ = self.opening()
        _, concluded, _ = self.call("conclude", {"request_id": "w", "verdict": "not-launched",
                                                "log": "/dev/null", "evidence": "unit"})
        for record in (pending, opened, concluded):
            with self.subTest(state=record["state"], opened=record["hold_opened_at"]):
                # The exact invariant checked by callers that ship the parent registry.
                self.assertEqual(datetime.fromisoformat(record["deadline_at"]),
                                 datetime.fromisoformat(record["created_at"]) + timedelta(seconds=record["deadline"]))

    def test_hold_timing_fields_are_validated_as_one_pair(self) -> None:
        self.assertEqual(self.window(extra={"deadline": 60})[0], 0)
        good = self.on_file()
        path = os.path.join(self.root, "executions", "w.json")
        for key, value in (("hold_deadline_at", "soon"), ("hold_opened_at", "soon")):
            for corrupt in ({**good, key: value}, {k: v for k, v in good.items() if k != key}):
                with open(path, "w") as stream:
                    json.dump(corrupt, stream)
                self.assertEqual(self.call("list", {})[0], 1)
        with open(path, "w") as stream:
            json.dump(good, stream)
        self.assertEqual(self.call("list", {})[0], 0)

    def raised(self, seconds: int, action: str = "hold-open") -> tuple[int, Any, str]:
        return self.call(action, {"request_id": "w", "execution_host": "mac", "evidence": "x", "deadline": seconds})

    def test_a_hold_opening_runs_the_record_and_raises_its_deadline(self) -> None:
        """THE HOLD'S DEADLINE (ludics#1755): raised, never lowered, and only before the first opening."""
        for asked, held, want in ((3600, 18000, 18000), (3600, 600, 3600), (None, 18000, 18000), (None, None, None)):
            with self.subTest(asked=asked, held=held):
                window: dict[str, object] = {} if asked is None else {"deadline": asked}
                rc, opened, _ = self.window(extra=window)
                self.assertEqual((rc, opened["state"]), (0, "launching"))
                rc, record, err = self.opening() if held is None else self.raised(held)
                self.assertEqual((rc, record["state"], record.get("deadline")), (0, "running", want), err)
                if want is not None:
                    self.assertEqual(datetime.fromisoformat(record["hold_deadline_at"]),
                                     datetime.fromisoformat(record["hold_opened_at"]) + timedelta(seconds=want))
                    # The invariant a caller shipping the parent registry checks of every record.
                    self.assertEqual(datetime.fromisoformat(record["deadline_at"]),
                                     datetime.fromisoformat(record["created_at"]) + timedelta(seconds=want))
                    self.assertEqual(self.raised(90000)[1], record, "a later hold never moves it")
                    self.assertEqual(self.raised(90000, "release")[1]["hold_deadline_at"], record["hold_deadline_at"])
                # A retried window names what it was opened with, whatever the hold raised it to.
                self.assertEqual(self.window(extra=window)[0], 0)
                self.assertEqual(self.window(extra={"deadline": 77})[0], 1)
                self.assertEqual(self.call("conclude", {"request_id": "w", "verdict": "not-launched", "log": "/dev/null",
                                                        "evidence": "unit"})[0], 0)
                os.unlink(os.path.join(self.root, "executions", "w.json"))

    def test_a_window_with_no_deadline_gets_its_first_from_the_first_hold_that_names_one(self) -> None:
        self.window()
        self.assertNotIn("deadline", self.opening()[1])
        rc, record, err = self.raised(900)
        self.assertEqual((rc, record["state"], record["deadline"], record["asked_deadline"]), (0, "running", 900, None), err)
        self.assertEqual(self.raised(90000)[1], record, "and that bound then stands")

    def test_a_measurement_legs_release_raises_the_pending_budget(self) -> None:
        self.window(extra={"deadline": 3600})
        rc, record, err = self.raised(18000, "release")
        self.assertEqual((rc, record["state"], record["deadline"], record["asked_deadline"]), (0, "launching", 18000, 3600), err)
        self.assertIsNone(record["hold_opened_at"])
        rc, again, _ = self.raised(20000, "release")
        self.assertEqual((again["deadline"], again["released_at"]), (20000, record["released_at"]), "stamped once, raised again")
        rc, held, _ = self.opening()
        self.assertEqual((rc, held["deadline"], held["state"]), (0, 20000, "running"))

    def test_a_raised_deadline_is_refused_malformed_or_on_another_action(self) -> None:
        self.window(extra={"deadline": 3600})
        for bad in (0, True, "60", 7 * 24 * 3600 + 1):
            self.assertEqual(self.raised(bad)[0], 1, bad)   # pyright: ignore[reportArgumentType]
        rc, _, err = self.call("record", {"request_id": "w", "state": "running", "evidence": "x", "deadline": 60})
        self.assertEqual(rc, 1)
        self.assertIn("deadline is only valid for hold-open or release", err)
        self.assertEqual(self.on_file()["state"], "launching")
        corrupt = {**self.on_file(), "asked_deadline": "soon"}
        with open(os.path.join(self.root, "executions", "w.json"), "w") as stream:
            json.dump(corrupt, stream)
        self.assertIn("invalid asked deadline", self.call("list", {})[2])

    def test_a_retry_names_the_same_deadline_and_never_moves_it(self) -> None:
        _, first, _ = self.window(extra={"deadline": 600})
        rc, again, _ = self.window(extra={"deadline": 600})
        self.assertEqual((rc, again["deadline_at"]), (0, first["deadline_at"]))
        others: tuple[dict[str, object], ...] = ({"deadline": 900}, {})
        for other in others:
            rc, _, err = self.window(extra=other)
            self.assertEqual(rc, 1, other)
            self.assertIn("request_id already names a window with a different deadline (600)", err)
        self.assertEqual(self.window("w2")[0], 1, "one window per box, as ever")

    def test_the_displaced_workers_are_the_records_the_window_then_suspends(self) -> None:
        """assign.py's THE LONG WINDOW previews what `window` does, off the same listing (ludics#1715)."""
        root = tempfile.mkdtemp(dir=self.root)
        for payload in (request("a", standing=True), request("b", standing=True, wave="v"), request("own", standing=True),
                        request("far", standing=True, execution_host="rog")):
            self.assertEqual(registry_call(root, "run", payload, boxes="mac rog")[0], 0)

        def listed() -> list[dict[str, Any]]:
            return json.loads(registry_call(root, "list", {}, boxes="mac rog")[1])

        def displaced() -> list[str]:
            return sorted(r["request_id"] for r in registry.displaced_workers(listed(), "mac", "w", "own"))

        self.assertEqual(displaced(), ["a", "b"])
        rc, _, err = registry_call(root, "window", {"box": "mac", "request": request("m", kind="measurement", worker="own")}, boxes="mac rog")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(r["request_id"] for r in listed() if r["state"] == "suspended"), ["a", "b", "own"])
        self.assertEqual(displaced(), ["a", "b"], "a suspended reservation is still a worker's")

    def test_a_deadline_is_a_positive_whole_number_and_only_a_windows(self) -> None:
        # A week at most (round 1 of #771): a larger one overflowed the datetime, a traceback.
        for bad in (True, 0, -1, "60", 1.5, None, 7 * 24 * 3600 + 1, 10**12):
            rc, _, err = self.window(extra={"deadline": bad})
            self.assertEqual(rc, 1, bad)
            self.assertRegex(err, r"\AEXECUTION REFUSED: a window's deadline must be a whole number of seconds from 1"
                                  r" to 604800, not \S+\n\Z")
        rc, _, err = self.call("run", {**request("m", kind="measurement"), "deadline": 60})
        self.assertEqual(rc, 1)
        self.assertEqual(err, "EXECUTION REFUSED: unknown reservation fields or invalid request\n", "only a window's")
        self.assertEqual(self.window(extra={"deadline": 7 * 24 * 3600})[0], 0)

    def test_a_corrupt_deadline_blocks_the_ledger(self) -> None:
        self.window(extra={"deadline": 60})
        path = os.path.join(self.root, "executions", "w.json")
        # Round 2 of #771: deadline_at is exactly created_at + deadline, so no ledger edit lists past the cap.
        for corrupt in ({"deadline_at": "soon"}, {"deadline_at": "2099-01-01T00:00:00"}, {"deadline": 0},
                        {"deadline": None}, {"deadline_at": "9999-12-31T23:59:59+00:00"}, {"deadline": 61}):
            with open(path) as f:
                data = json.load(f)
            good = dict(data)
            data.update(corrupt)
            data = {key: value for key, value in data.items() if value is not None}
            with open(path, "w") as f:
                json.dump(data, f)
            rc, _, err = self.call("list", {})
            self.assertEqual(rc, 1, corrupt)
            self.assertIn("invalid window deadline", err)
            with open(path, "w") as f:
                json.dump(good, f)
        self.assertEqual(self.call("list", {})[0], 0)


READER = """import runpy, sys
print("started", flush=True)
path, root = sys.argv[1], sys.argv[2]
sys.argv = ["registry", root, "list", "x", "x", '{"compact": true}', "mac"]
runpy.run_path(path)
"""


class Snapshot(RegistryCase):
    """THE SNAPSHOT (ludics-lite#711): a listing never sees a window's opening or conclusion half done.
    The writer runs here, in process, and pauses after the first record it publishes; a reader
    PROGRAM started there gets two seconds to answer. Without the lock it answers mid-write, and its
    listing shows the window open beside the standing record not suspended."""

    def write_and_read_between(self, action: str, payload: object) -> list[dict[str, Any]]:
        readers: list[subprocess.Popen[str]] = []
        real = os.replace

        program = os.path.abspath(registry.__file__ or "")

        def replace(source: str, target: str) -> None:
            real(source, target)
            if readers or os.path.basename(os.path.dirname(str(target))) != "executions":
                return
            reader = subprocess.Popen([sys.executable, "-c", READER, program, self.root],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            readers.append(reader)
            assert reader.stdout is not None
            self.assertEqual(reader.stdout.readline(), "started\n")
            with contextlib.suppress(subprocess.TimeoutExpired):
                reader.wait(2)   # the torn moment: a reader that does not wait for the write answers now

        with mock.patch("os.replace", side_effect=replace):
            self.assertEqual(self.call(action, payload)[0], 0)
        self.assertEqual(len(readers), 1, "the write published a record")
        out, err = readers[0].communicate(timeout=60)
        self.assertEqual(readers[0].returncode, 0, err)
        return json.loads(out)

    def assert_whole(self, listed: list[dict[str, Any]]) -> None:
        records = {record["request_id"]: record for record in listed}
        window_open = records["w"]["state"] != "concluded"
        suspended = records["s"]["state"] == "suspended" and records["s"].get("suspended_by") == "w"
        self.assertEqual(window_open, suspended,
                         f"a torn listing: window w {records['w']['state']}, standing record s {records['s']['state']}")

    def test_a_listing_never_sees_a_window_half_open(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.assert_whole(self.write_and_read_between(
            "window", {"box": "mac", "request": request("w", kind="measurement")}))

    def test_a_listing_never_sees_a_window_half_concluded(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.assertEqual(self.call("window", {"box": "mac", "request": request("w", kind="measurement")})[0], 0)
        self.assert_whole(self.write_and_read_between(
            "conclude", {"request_id": "w", "verdict": "not-launched", "log": "/dev/null", "evidence": "unit"}))

    def hold(self, mode: int) -> None:
        descriptor = os.open(os.path.join(self.root, "executions.lock"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, mode)

    def test_readers_share_it_and_a_writer_waits_for_them_boundedly(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.hold(fcntl.LOCK_SH)
        with mock.patch.object(registry, "LOCK_WAIT", 0.2):
            self.assertEqual(self.call("list", {})[0], 0, "a listing shares it with another")
            self.assertEqual(self.call("wait", {"waiter": {"box": "mac", "id": "r-1", "command": "x", "ttl": 30}})[0], 0)
            rc, _, err = self.call("run", request("t", standing=True))
        self.assertEqual(rc, 1)
        self.assertRegex(err, r"\AEXECUTION REFUSED: the registry is busy: another action has held \S+executions.lock"
                              r" for 0.2s \(ludics-lite#711\)")
        self.assertFalse(os.path.exists(os.path.join(self.root, "executions", "t.json")), "nothing written")

    def test_a_writer_keeps_readers_out_and_releases_on_every_outcome(self) -> None:
        self.hold(fcntl.LOCK_EX)
        with mock.patch.object(registry, "LOCK_WAIT", 0.2):
            rc, _, err = self.call("list", {})
        self.assertEqual(rc, 1)
        self.assertIn("the registry is busy", err)
        self.assertEqual(registry.SNAPSHOT_LOCKS, [])

    def test_the_time_left_rounds_up_until_the_deadline_passes(self) -> None:
        # Round 3 of #771: truncation let a waiter give up up to a second before the deadline.
        now = datetime(2026, 10, 22, 12, 0, 0, tzinfo=timezone.utc)
        for at, left in (("2026-10-22T12:00:00.100000+00:00", 1), ("2026-10-22T12:00:01+00:00", 1),
                         ("2026-10-22T12:00:01.000001+00:00", 2), ("2026-10-22T12:00:00+00:00", 0),
                         ("2026-10-22T11:59:00+00:00", 0)):
            self.assertEqual(registry.time_left(at, now), left, at)

    def test_nothing_is_said_while_the_lock_is_held(self) -> None:
        # Round 2 of #771: a caller that stops reading its pipe must stall only its own action, so
        # every line -- a listing, a written record, a refusal -- is written once the lock is free.
        held_at_write: list[bool] = []

        class Watching(io.StringIO):
            def write(self, text: str) -> int:
                # Round 3 of #771: the heartbeat's waiters/.lock is released before anything is said too.
                held_at_write.append(bool(registry.SNAPSHOT_LOCKS) or bool(registry.WAITER_LOCKS))
                return super().write(text)

        argv = ["-", self.root, "", "owner", "token", "", "mac", "", ""]
        for action, payload in (("run", request("s", standing=True)), ("list", {}),
                                ("wait", {"waiter": {"box": "mac", "id": "r-1", "command": "x", "ttl": 30}}),
                                ("window", {"box": "mac", "request": request("w", kind="measurement"), "gap": 60}),
                                ("reserve", request("bad", kind="other"))):
            argv[2], argv[5] = action, json.dumps(payload)
            with contextlib.redirect_stdout(Watching()), contextlib.redirect_stderr(Watching()):
                registry.run(argv)
        self.assertTrue(held_at_write, "something was said")
        self.assertNotIn(True, held_at_write)

    def test_the_lock_is_released_after_a_refusal(self) -> None:
        self.assertEqual(self.call("reserve", request("bad", kind="other"))[0], 1)
        self.assertEqual(registry.SNAPSHOT_LOCKS, [])
        probe = os.open(os.path.join(self.root, "executions.lock"), os.O_RDWR)
        self.addCleanup(os.close, probe)
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)   # raises if anything still held it
        fcntl.flock(probe, fcntl.LOCK_UN)

    def test_the_snapshot_is_taken_before_the_waiters_lock(self) -> None:
        # The lock order (the header): `wait` and a window with a gap both take executions.lock first.
        order: list[str] = []
        snapshot, waiters = registry.lock_snapshot, registry.lock_waiters

        def take_snapshot(root: Any, shared: bool) -> None:
            order.append("snapshot shared" if shared else "snapshot exclusive")
            snapshot(root, shared)

        def take_waiters(directory: Any) -> None:
            order.append("waiters")
            waiters(directory)

        with mock.patch.object(registry, "lock_snapshot", take_snapshot), \
                mock.patch.object(registry, "lock_waiters", take_waiters):
            self.call("wait", {"waiter": {"box": "mac", "id": "r-1", "command": "x", "ttl": 30}})
            self.call("window", {"box": "mac", "request": request("w", kind="measurement"), "gap": 60})
        self.assertEqual(order, ["snapshot shared", "waiters", "snapshot exclusive", "waiters"])


class HaltTriage(RegistryCase):
    """THE HALT'S TRIAGE (ludics-lite#796): one owner's records on several boxes under a halt."""

    BOXES = "mac rog tuf"

    def halt(self, generation: str = "h1") -> None:
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write(f"2026-10-25T00:00:00Z id={generation} unit red\n")

    def resume(self) -> None:
        os.remove(os.path.join(self.root, "HALT"))

    def triage(self, identity: str, host: str, worker: str = "t1", boxes: object = ("rog", "tuf"),
               action: str = "run", **extra: object) -> tuple[int, Any, str]:
        payload = request(identity, worker=worker, execution_host=host, triage_reason="red at abc", standing=True,
                          **extra)
        if boxes is not None:
            payload["triage_boxes"] = list(cast(tuple[str, ...], boxes)) if isinstance(boxes, tuple) else boxes
        return self.call(action, payload, boxes=self.BOXES)

    def records(self) -> dict[str, Any]:
        return {r["request_id"]: r for r in self.call("list", {})[1]}

    def test_one_owner_holds_a_record_on_each_named_box(self) -> None:
        self.halt()
        self.assertEqual(self.triage("t-rog", "rog")[0], 0)
        rc, out, err = self.triage("t-tuf", "tuf")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["state"], out["halt_identity"], out["triage_boxes"]), ("launching", "h1", ["rog", "tuf"]))
        self.assertNotIn("triage_boxes", out["request"], "beside the request, never in it")
        self.assertEqual(out["history"][0]["data"]["triage_boxes"], ["rog", "tuf"])
        # A retry answers with its record; the same list in another order is the same set for a sibling.
        self.assertEqual(self.triage("t-tuf", "tuf", action="reserve")[0], 0)

    def test_everyone_else_is_refused(self) -> None:
        self.halt()
        self.assertEqual(self.triage("t-rog", "rog")[0], 0)
        cases = {
            "an ordinary request": (self.call("run", request("o", execution_host="tuf"), boxes=self.BOXES),
                                    "launches halted; ordinary reservations refused"),
            "another worker": (self.triage("x-tuf", "tuf", worker="t2"),
                               "the halt's triage has one owner, so worker t2 is refused"),
            "a third box, outside the list": (self.triage("t-mac", "mac"),
                                              "execution_host mac is not one of its triage_boxes rog, tuf"),
            "a third box, by a wider list": (self.triage("t-mac2", "mac", boxes=("rog", "tuf", "mac")),
                                             "fixed by its first record"),
            "a narrower list": (self.triage("t-tuf", "tuf", boxes=("tuf",)), "fixed by its first record"),
            "a second record on one box": (self.triage("t-rog2", "rog"), "already holds t-rog on rog"),
            "a list with no request host": (self.triage("t-tuf", "tuf", boxes=("rog",)), "not one of its triage_boxes"),
            "a box twice": (self.triage("t-tuf", "tuf", boxes=("tuf", "tuf")), "names a box twice"),
            "a non-canonical box": (self.triage("t-tuf", "tuf", boxes=("tuf", "rog-nv")),
                                    "triage_boxes entry rog-nv must exactly match a canonical FLEET_BOXES entry"),
            "a non-list": (self.triage("t-tuf", "tuf", boxes="rog tuf"), "must be a nonempty list of box names"),
            "an empty list": (self.triage("t-tuf", "tuf", boxes=[]), "must be a nonempty list of box names"),
        }
        for name, ((rc, _, err), why) in cases.items():
            with self.subTest(name):
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        self.assertEqual(sorted(self.records()), ["t-rog"], "a refusal writes nothing")

    def measure(self, identity: str, host: str, worker: str = "t1",
                boxes: tuple[str, ...] = ("rog", "tuf")) -> tuple[int, Any, str]:
        payload = request(identity, worker=worker, execution_host=host, kind="measurement",
                          triage_reason="red at abc") | {"triage_boxes": list(boxes)}
        return self.call("window", {"box": host, "request": payload}, boxes=self.BOXES)

    def test_the_owners_window_suspends_its_own_standing_record(self) -> None:
        # ludics#1551: the per-box rule leaves out the standing records the owner's window suspends.
        self.halt()
        self.assertEqual(self.triage("t-rog", "rog")[0], 0)
        rc, out, err = self.measure("t-rog-m", "rog")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["window"], out["halt_identity"], out["triage_boxes"]), (True, "h1", ["rog", "tuf"]))
        held = self.records()["t-rog"]
        self.assertEqual((held["state"], held["suspended_by"], held["suspended_from"]),
                         ("suspended", "t-rog-m", "launching"))
        self.assertEqual(self.measure("t-rog-m", "rog")[0], 0, "a retry answers with its record")
        self.assertEqual([e["action"] for e in self.records()["t-rog"]["history"]].count("suspend"), 1,
                         "a retry suspends nothing twice")
        rc, _, err = self.triage("t-rog2", "rog")
        self.assertEqual((rc, "(one triage record per box)" in err), (1, True), "the box still takes no second record")
        self.assertEqual(self.call("conclude", dict(request_id="t-rog-m", verdict="not-launched", log="-",
                                                    evidence="unit"), boxes=self.BOXES)[0], 0)
        held = self.records()["t-rog"]
        self.assertEqual(held["state"], "launching", "the window's conclusion restores the standing record")
        self.assertFalse({"suspended_by", "suspended_from"} & set(held))

    def test_the_window_pass_is_the_owners_over_its_standing_records_only(self) -> None:
        self.halt()
        self.assertEqual(self.triage("t-rog", "rog")[0], 0)
        ordinary = request("t-rog-r", worker="t1", execution_host="rog",
                           triage_reason="red at abc") | {"triage_boxes": ["rog", "tuf"]}
        cases = {
            # Asked while the standing record is the only member: the owner rule reads it.
            "another owner's window": (self.measure("x-rog-m", "rog", worker="t2"),
                                       "the halt's triage has one owner, so worker t2 is refused"),
            "the owner's window with another box set": (self.measure("t-rog-m", "rog", boxes=("rog",)),
                                                        "fixed by its first record"),
            "the owner's second standing record": (self.triage("t-rog2", "rog"), "already holds t-rog on rog"),
            "the owner's correctness run": (self.call("run", ordinary, boxes=self.BOXES), "already holds t-rog on rog"),
        }
        for name, ((rc, _, err), why) in cases.items():
            with self.subTest(name):
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        self.assertEqual(sorted(self.records()), ["t-rog"], "a refusal writes nothing")
        self.assertEqual(self.records()["t-rog"]["state"], "launching", "and suspends nothing")

    def test_a_non_standing_record_of_the_owner_still_refuses_its_window(self) -> None:
        self.halt()
        payload = request("t-rog", worker="t1", execution_host="rog",
                          triage_reason="red at abc") | {"triage_boxes": ["rog", "tuf"]}
        self.assertEqual(self.call("run", payload, boxes=self.BOXES)[0], 0)
        rc, _, err = self.measure("t-rog-m", "rog")
        self.assertEqual(rc, 1)
        self.assertIn("already holds t-rog on rog (one triage record per box)", err)
        self.assertEqual(sorted(self.records()), ["t-rog"])
        self.assertEqual(self.call("pending-windows", {})[1], [], "a triage refusal, not a pending answer")

    def test_a_non_standing_record_beside_the_standing_one_still_refuses_the_window(self) -> None:
        # The mixed ledger the registry itself never writes (one record per box), planted: the
        # owner's standing record and a non-standing run on one box. A window passing on finding any
        # standing record there would open; this one is refused, naming the non-standing record.
        self.halt()
        self.assertEqual(self.triage("t-rog", "rog")[0], 0)
        run = request("u-rog-run", worker="t1", execution_host="tuf",
                      triage_reason="red at abc") | {"triage_boxes": ["rog", "tuf"]}
        self.assertEqual(self.call("run", run, boxes=self.BOXES)[0], 0)
        path = os.path.join(self.root, "executions", "u-rog-run.json")
        with open(path) as f:
            data = json.load(f)
        data["request"]["execution_host"] = "rog"
        with open(path, "w") as f:
            json.dump(data, f)
        before = self.records()
        self.assertEqual({r["request"]["execution_host"] for r in before.values()}, {"rog"}, "the mixed ledger")
        rc, _, err = self.measure("t-rog-m", "rog")
        self.assertEqual(rc, 1)
        self.assertIn("already holds u-rog-run on rog (one triage record per box)", err)
        self.assertEqual(self.records(), before, "the standing record keeps its state; nothing written")
        self.assertEqual(self.call("pending-windows", {})[1], [], "a triage refusal, not a pending answer")

    def test_a_list_without_a_triage_reason_is_refused(self) -> None:
        self.halt()
        payload = request("pre", execution_host="rog") | {"triage_boxes": ["rog"]}
        rc, _, err = self.call("reserve", payload, boxes=self.BOXES)
        self.assertEqual(rc, 1)
        self.assertIn("triage_boxes is only for a triage_reason reservation", err)

    def test_a_record_without_a_list_is_a_triage_of_its_own_host(self) -> None:
        self.halt()
        self.assertEqual(self.triage("legacy", "rog", boxes=None)[0], 0)
        rc, _, err = self.triage("t-tuf", "tuf")
        self.assertEqual(rc, 1)
        self.assertIn("boxes rog;", err)
        self.assertIn("fixed by its first record", err)

    def test_concluding_one_member_keeps_the_owner_and_list(self) -> None:
        self.halt()
        self.triage("t-rog", "rog")
        self.triage("t-tuf", "tuf")
        self.assertEqual(self.call("conclude", dict(request_id="t-rog", verdict="not-launched", log="-",
                                                    evidence="unit"), boxes=self.BOXES)[0], 0)
        self.assertIn("one owner", self.triage("x-rog", "rog", worker="t2")[2])
        self.assertEqual(self.triage("t-rog2", "rog")[0], 0, "the freed box takes the owner's next record")
        for name in ("t-rog2", "t-tuf"):
            self.call("conclude", dict(request_id=name, verdict="not-launched", log="-", evidence="unit"), boxes=self.BOXES)
        self.assertEqual(self.triage("x-mac", "mac", worker="t2", boxes=("mac",))[0], 0,
                         "with every record concluded, the next triage request founds a new triage")

    def test_the_halts_end_releases_the_triage(self) -> None:
        self.halt()
        self.triage("t-rog", "rog")
        self.triage("t-tuf", "tuf", action="reserve")
        self.resume()
        rc, _, err = self.triage("t-mac", "mac", boxes=("mac", "rog", "tuf"))
        self.assertEqual((rc, "triage reservations require an active halt" in err), (1, True))
        rc, _, err = self.call("dispatch", dict(request_id="t-tuf", evidence="unit"), boxes=self.BOXES)
        self.assertEqual((rc, "different or ended halt" in err), (1, True))
        self.assertEqual(self.call("run", request("o", execution_host="rog"), boxes=self.BOXES)[0], 0,
                         "an ordinary run beside the standing triage record")
        self.halt("h2")
        rc, out, err = self.triage("y-rog", "rog", worker="t2")
        self.assertEqual(rc, 0, "a later halt's triage ignores the old one's records: " + err)
        self.assertEqual(out["halt_identity"], "h2")

    def test_an_adopter_dispatches_the_triage_under_the_same_halt(self) -> None:
        self.halt()
        self.triage("t-rog", "rog", action="reserve")
        argv = ["-", self.root, "reconcile", "adopter", "token2",
                json.dumps(dict(request_id="t-rog", state="reserved", evidence="unit: no launch")), self.BOXES]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(registry.run(argv), 0)
            argv[2:5] = ["dispatch", "adopter", "token2"]
            argv[5] = json.dumps(dict(request_id="t-rog", evidence="unit: adopted"))
            self.assertEqual(registry.run(argv), 0)
        rc, _, err = self.triage("t-tuf", "tuf")
        self.assertEqual(rc, 0, err)


class AppointedTriage(RegistryCase):
    """THE APPOINTED TRIAGE (ludics#1476): a triage pinned to the halt it was appointed under, resolved
    at each reservation against the halt standing then."""

    BOXES = "mac rog tuf"

    def halt(self, generation: str = "h1") -> None:
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write(f"2026-12-05T00:00:00Z id={generation} cc red at abc, owner t1\n")

    def resume(self) -> None:
        os.remove(os.path.join(self.root, "HALT"))

    def appointed(self, identity: str, host: str, worker: str = "t1", halt: object = "h1",
                  action: str = "run", boxes: tuple[str, ...] = ("mac", "rog"), **extra: object) -> tuple[int, Any, str]:
        payload = request(identity, worker=worker, execution_host=host, triage_reason="owner of red abc", **extra)
        payload["triage_boxes"] = list(boxes)
        payload["triage_halt"] = halt
        return self.call(action, {"box": host, "request": payload} if action == "window" else payload, boxes=self.BOXES)

    def test_under_its_halt_it_is_the_halts_triage(self) -> None:
        self.halt()
        rc, out, err = self.appointed("t1-mac", "mac", standing=True)
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["halt_identity"], out["triage_boxes"], out["request"]["triage_reason"]),
                         ("h1", ["mac", "rog"], "owner of red abc"))
        self.assertNotIn("triage_halt", out, "the mark resolves to THE HALT'S TRIAGE's shapes; nothing of it is stored")
        self.assertNotIn("triage_halt", out["request"])
        rc, out, err = self.appointed("t1-rog", "rog")
        self.assertEqual((rc, out and out["halt_identity"]), (0, "h1"), err)
        # The halt still refuses everyone else: an ordinary request, and another appointee.
        rc, _, err = self.call("run", request("o", execution_host="tuf"), boxes=self.BOXES)
        self.assertEqual((rc, "launches halted; ordinary reservations refused" in err), (1, True))
        rc, _, err = self.appointed("t2-tuf", "tuf", worker="t2", boxes=("tuf",))
        self.assertEqual((rc, "the halt's triage has one owner, so worker t2 is refused" in err), (1, True))

    def test_the_owners_window_over_its_appointed_standing_record(self) -> None:
        # ludics#1551, in the form assign's base sends: triage_halt beside the window's request.
        self.halt()
        self.assertEqual(self.appointed("t1-mac", "mac", standing=True)[0], 0)
        rc, _, err = self.appointed("t2-mac-m", "mac", worker="t2", action="window", kind="measurement")
        self.assertEqual((rc, "the halt's triage has one owner, so worker t2 is refused" in err), (1, True), err)
        rc, out, err = self.appointed("t1-mac-m", "mac", action="window", kind="measurement")
        self.assertEqual((rc, out and out["halt_identity"]), (0, "h1"), err)
        held = {r["request_id"]: r for r in self.call("list", {})[1]}
        self.assertEqual(sorted(held), ["t1-mac", "t1-mac-m"])
        self.assertEqual((held["t1-mac"]["state"], held["t1-mac"]["suspended_by"]), ("suspended", "t1-mac-m"))

    def test_with_no_halt_it_is_an_ordinary_request(self) -> None:
        rc, out, err = self.appointed("t1-rog", "rog")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("triage_reason", out["request"])
        for key in ("halt_identity", "triage_boxes", "triage_halt"):
            self.assertNotIn(key, out)
        self.assertNotIn("triage_boxes", out["history"][0]["data"])
        # A retry follows its record: an ordinary one stays ordinary once a halt stands.
        self.halt()
        self.assertEqual(self.appointed("t1-rog", "rog", action="reserve")[0], 0)

    def test_after_the_lift_the_owners_work_goes_on(self) -> None:
        self.halt()
        self.assertEqual(self.appointed("t1-mac", "mac", standing=True)[0], 0)
        self.resume()
        rc, out, err = self.appointed("t1-rog", "rog")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("halt_identity", out)
        # A retry of the triage record keeps its triage, its halt ended or not.
        self.assertEqual(self.appointed("t1-mac", "mac", standing=True, action="reserve")[0], 0)

    def test_under_another_halt_it_is_refused(self) -> None:
        self.halt("h2")
        rc, _, err = self.appointed("t1-rog", "rog")
        self.assertEqual(rc, 1)
        self.assertIn("the triage was appointed under halt h1, but the standing halt is h2", err)
        self.assertEqual(self.call("list", {})[1], [], "a refusal writes nothing")

    def test_a_retry_of_another_halts_triage_is_refused(self) -> None:
        self.halt()
        self.assertEqual(self.appointed("t1-rog", "rog", action="reserve")[0], 0)
        rc, _, err = self.appointed("t1-rog", "rog", halt="h0", action="reserve")
        self.assertEqual(rc, 1)
        self.assertIn("already names a triage of halt h1, not of halt h0", err)

    def test_a_stale_triage_is_refused_for_good(self) -> None:
        # ludics#1965: no retry admits either while another halt stands, so assign calls for action.
        self.halt()
        self.assertEqual(self.appointed("t1-rog", "rog", action="reserve")[0], 0)
        self.halt("h2")
        for identity, why in (("t1-rog", "belongs to a different or ended halt"), ("t1-mac", "appointed under halt h1")):
            with self.subTest(identity):
                payload = request(identity, worker="t1", execution_host=identity[3:], triage_reason="owner of red abc")
                rc, _, err = self.call("run", payload | {"triage_boxes": ["mac", "rog"], "triage_halt": "h1"},
                                       boxes=self.BOXES, assignment=True)
                self.assertEqual((rc, why in err), (registry.ASSIGN_ACTION_REQUIRED, True), err)

    def test_the_marks_shape(self) -> None:
        self.halt()
        payload = request("bare", execution_host="rog") | {"triage_halt": "h1"}
        rc, _, err = self.call("run", payload, boxes=self.BOXES)
        self.assertEqual((rc, "triage_halt is only for a triage_reason reservation" in err), (1, True))
        for bad in ("", " ", 7, None):
            with self.subTest(bad=bad):
                rc, _, err = self.appointed("t1-rog", "rog", halt=bad)
                self.assertEqual((rc, "must be a halt generation" in err), (1, True))


class LoopRunUnderHalt(RegistryCase):
    """THE LOOP RUN UNDER A HALT (ludics#1044): a halt admits `execution tip-run`'s marked loop runs,
    the verdict it waits for, and nothing else it refused before."""

    BOXES = "mac rog tuf"
    REASON = "cuda red at abc, rerun pending"

    def halt(self, generation: str = "h1") -> None:
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write(f"2026-11-11T00:00:00Z id={generation} {self.REASON}\n")

    def loop(self, identity: str, host: str = "rog", action: str = "run", mark: object = True,
             **extra: object) -> tuple[int, Any, str]:
        payload = request(identity, worker="coordinator", transport="coordinator", execution_host=host,
                          purpose="GPU integration loop, cuda: tip", **extra)
        if mark is not None:
            payload["tip_run"] = mark
        return self.call(action, payload, boxes=self.BOXES)

    def records(self) -> dict[str, Any]:
        return {r["request_id"]: r for r in self.call("list", {})[1]}

    def test_a_tip_run_is_admitted_under_a_halt_and_its_evidence_names_the_halt(self) -> None:
        self.halt()
        for identity, host in (("gpu-1", "rog"), ("cc-1", "mac")):
            with self.subTest(identity):
                rc, out, err = self.loop(identity, host) if identity == "gpu-1" else self.loop(identity, host, integration=True)
                self.assertEqual(rc, 0, err)
                self.assertEqual((out["state"], out["tip_run"]), ("launching", True))
                self.assertNotIn("tip_run", out["request"], "beside the request, never in it")
                self.assertNotIn("halt_identity", out, "a loop run is no member of the halt's triage")
                self.assertTrue(out["history"][0]["data"]["tip_run"])
                evidence = out["history"][-1]["data"]["evidence"]
                self.assertTrue(evidence.startswith("reserved and dispatched in one step (execution run); admitted under"
                                                    " halt h1 as an execution tip-run loop run"), evidence)
                self.assertTrue(evidence.endswith(f"the halt's reason: {self.REASON}"), evidence)

    def test_without_a_halt_the_mark_changes_nothing_but_the_record(self) -> None:
        rc, out, err = self.loop("gpu-1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["history"][-1]["data"]["evidence"], "reserved and dispatched in one step (execution run)")
        self.assertTrue(out["tip_run"])
        rc, _, err = self.loop("gpu-1", mark=None)
        self.assertEqual((rc, "different tip_run mark" in err), (1, True), "a retry carries the same mark")

    def test_everything_else_the_halt_refused_it_still_refuses(self) -> None:
        self.halt()
        worker = request("w-rog", execution_host="rog", tip_run=True)
        cases = {
            "an ordinary coordinator run, unmarked": (self.loop("o-rog", mark=None),
                                                      "launches halted; ordinary reservations refused"),
            "a worker's ordinary run": (self.call("run", request("w-tuf", execution_host="tuf"), boxes=self.BOXES),
                                        "launches halted; ordinary reservations refused"),
            "a worker's run, marked": (self.call("run", worker, boxes=self.BOXES),
                                       "only a coordinator's non-standing correctness reservation"),
            "a standing coordinator reservation, marked": (self.loop("s-rog", standing=True, checkout="/wt/s"),
                                                          "only a coordinator's non-standing correctness reservation"),
            "a measurement, marked": (self.loop("m-rog", kind="measurement"),
                                      "only a coordinator's non-standing correctness reservation"),
            "a mark on reserve": (self.loop("r-rog", action="reserve"), "made by execution run only"),
            "a mark that is not true": (self.loop("f-rog", mark="yes"), "tip_run must be true when present"),
        }
        window = {"box": "rog", "request": request("m-win", worker="coordinator", transport="coordinator",
                                                   execution_host="rog", kind="measurement", tip_run=True)}
        cases["a mark on a window"] = (self.call("window", window, boxes=self.BOXES), "made by execution run only")
        for name, ((rc, _, err), why) in cases.items():
            with self.subTest(name):
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
        self.assertEqual(self.records(), {}, "a refusal writes nothing")

    def test_a_loop_run_neither_joins_nor_blocks_the_triage(self) -> None:
        self.halt()
        self.assertEqual(self.loop("gpu-1")[0], 0)
        triage = request("t-rog", worker="t1", execution_host="rog", triage_reason="red at abc", standing=True)
        rc, out, err = self.call("run", triage, boxes=self.BOXES)
        self.assertEqual(rc, 0, "the loop run's record is not a triage the owner must match: " + err)
        self.assertEqual(out["halt_identity"], "h1")
        other = request("x-tuf", worker="t2", execution_host="tuf", triage_reason="red at abc", standing=True)
        rc, _, err = self.call("run", other, boxes=self.BOXES)
        self.assertEqual((rc, "the halt's triage has one owner, so worker t2 is refused" in err), (1, True))

    def test_the_dispatch_side_check_admits_only_a_marked_record(self) -> None:
        self.assertEqual(self.call("reserve", request("o-tuf", worker="coordinator", transport="coordinator",
                                                      execution_host="tuf"), boxes=self.BOXES)[0], 0)
        self.assertEqual(self.loop("gpu-1")[0], 0)
        self.assertEqual(self.call("reconcile", dict(request_id="gpu-1", state="reserved", evidence="unit: no launch"),
                                   boxes=self.BOXES)[0], 0)
        self.halt()
        rc, _, err = self.call("dispatch", dict(request_id="o-tuf", evidence="unit"), boxes=self.BOXES)
        self.assertEqual((rc, "launches halted; ordinary dispatch refused" in err), (1, True))
        rc, out, err = self.call("dispatch", dict(request_id="gpu-1", evidence="unit: redispatched"), boxes=self.BOXES)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["state"], "launching")
        self.assertTrue(out["history"][-1]["data"]["evidence"].startswith(
            "unit: redispatched; admitted under halt h1 as an execution tip-run loop run"))

    def test_the_halts_reason_is_its_current_one(self) -> None:
        self.assertEqual(registry.halt_reason("2026-11-11T00:00:00Z id=h1 cuda red at abc\n"), "cuda red at abc")
        self.assertEqual(registry.halt_reason("2026-11-11T00:00:00Z id=h1 cuda red at abc\nupdate: owner t42\n"),
                         "cuda red at abc\nupdate: owner t42", "every line of a reason lease.py wrote")
        legacy = "2026-09-01T00:00:00Z legacy reason\nupdate 2026-09-02T00:00:00Z newer reason\n"
        self.assertEqual(registry.halt_reason(legacy), "newer reason")
        self.assertEqual(registry.halt_reason("2026-09-01T00:00:00Z legacy reason\n"), "2026-09-01T00:00:00Z legacy reason")
        self.assertEqual(registry.halt_reason("2026-12-29T00:00:00Z,scope=launches id=h1 cuda red at abc\n"), "cuda red at abc")


class OwedRun(RegistryCase):
    """THE OWED RUN (ludics#1965): under a halt, `execution assign --owed`'s marked correctness run is
    admitted and names the halt; any other ordinary request is refused once, naming that route."""

    BOXES = "mac rog"

    def halt(self, generation: str = "h1") -> None:
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write(f"2026-12-24T00:00:00Z id={generation} cc red at abc\n")

    def owed(self, identity: str = "a", mark: object = True, action: str = "run", **extra: object) -> tuple[int, Any, str]:
        return self.call(action, request(identity, **extra) | {"owed_run": mark}, boxes=self.BOXES)

    def test_it_is_admitted_and_its_record_names_the_halt(self) -> None:
        self.halt()
        rc, out, err = self.owed()
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["state"], out["owed_halt"]), ("launching", "h1"))
        self.assertNotIn("owed_run", {**out, **out["request"]}, "the mark is the call's, never stored")
        self.assertNotIn("halt_identity", out, "no member of the halt's triage")
        self.assertTrue(out["history"][-1]["data"]["evidence"].endswith(
            "admitted under halt h1 as a run an open PR in review already owes (THE OWED RUN); the halt's reason: cc red at abc"))
        self.assertEqual(self.call("list", {})[1][0]["owed_halt"], "h1", "a stored record reads back")
        rc, _, err = self.call("run", request("t", worker="t1", execution_host="rog", triage_reason="red"), boxes=self.BOXES)
        self.assertEqual(rc, 0, "the triage is still free for its owner: " + err)

    def test_its_evidence_keeps_every_line_of_the_halts_reason(self) -> None:
        with open(os.path.join(self.root, "HALT"), "w") as f:
            f.write("2026-12-24T00:00:00Z id=h1 CUDA regression at abc\nowner t42\n")
        rc, out, err = self.owed()
        self.assertEqual(rc, 0, err)
        self.assertTrue(out["history"][-1]["data"]["evidence"].endswith("the halt's reason: CUDA regression at abc\nowner t42"))

    def test_without_a_halt_the_mark_changes_nothing(self) -> None:
        rc, out, err = self.owed()
        self.assertEqual(rc, 0, err)
        self.assertNotIn("owed_halt", out)
        self.assertEqual(out["history"][-1]["data"]["evidence"], "reserved and dispatched in one step (execution run)")

    def test_it_takes_a_slot_as_any_run_does(self) -> None:
        self.halt()
        self.assertEqual(self.owed("a")[0], 0)
        rc, _, err = self.call("run", request("b") | {"owed_run": True}, boxes=self.BOXES, assignment=True)
        self.assertEqual((rc, "correctness slots 1/1 on mac taken" in err), (registry.ASSIGN_CAPACITY, True), err)

    def test_the_marks_shape(self) -> None:
        self.halt()
        cases = {
            "not true": (self.owed(mark="yes"), "owed_run must be true when present"),
            "on reserve": (self.owed(action="reserve"), "made by execution run only"),
            "a standing record": (self.owed(standing=True), "only a non-standing correctness reservation"),
            "a measurement": (self.owed(kind="measurement"), "only a non-standing correctness reservation"),
        }
        for name, ((rc, _, err), why) in cases.items():
            with self.subTest(name):
                self.assertEqual((rc, why in err), (1, True), err)
        self.assertEqual(self.call("list", {})[1], [], "a refusal writes nothing")

    def test_any_other_request_is_refused_for_good_naming_the_route_where_it_has_one(self) -> None:
        # The box is held by a measurement: a halted request is not told to wait for that.
        self.assertEqual(self.call("run", request("m", kind="measurement"), boxes=self.BOXES)[0], 0)
        self.halt()
        route = "execution assign --owed {}; any other waits for resume-launches"
        window = {"box": "mac", "request": request("w", kind="measurement"), "deadline": 600}
        cases = (("run", request("a"), route.format("a")),
                 ("run", request("a.on-rog", execution_host="rog", checkout="/c-placed/x-1") | {"placed_for": "a"}, route.format("a")),
                 ("run", request("s", standing=True), "are admitted): it waits for resume-launches"),
                 ("window", window, "are admitted): it waits for resume-launches"))
        for action, payload, said in cases:
            with self.subTest(said, action=action):
                rc, out, err = self.call(action, payload, boxes=self.BOXES, assignment=True)
                self.assertEqual((rc, out), (registry.ASSIGN_ACTION_REQUIRED, None), err)
                self.assertIn("launches halted; ordinary reservations refused", err)
                self.assertTrue(err.endswith(said + "\n"), err)

    def appointed(self, identity: str, appointed: str = "h1", **extra: object) -> dict[str, object]:
        """A triage owner's reservation, as assign's base sends it."""
        return request(identity, worker="t1", triage_reason="owner of red abc", **extra) | {
            "triage_boxes": ["mac", "rog"], "triage_halt": appointed}

    def test_a_triage_owners_owed_run_goes_beside_its_standing_record(self) -> None:
        """ludics#2038: the run its fix-forward PR owes is an owed run, not a second triage record on the box."""
        self.halt()
        self.assertEqual(self.call("run", self.appointed("t1-mac", standing=True), boxes=self.BOXES)[0], 0)
        rc, _, err = self.call("run", self.appointed("a"), boxes=self.BOXES)
        self.assertEqual((rc, "(one triage record per box)" in err), (1, True), "unmarked, it is the triage's: " + err)
        rc, out, err = self.call("run", self.appointed("a") | {"owed_run": True}, boxes=self.BOXES)
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["state"], out["owed_halt"]), ("launching", "h1"))
        self.assertFalse({"halt_identity", "triage_boxes", "triage_halt"} & set(out) or "triage_reason" in out["request"], out)
        self.assertEqual({r["request_id"]: r["state"] for r in self.call("list", {})[1]}, {"a": "launching", "t1-mac": "launching"})
        # The triage is still the owner's, and it still holds one record per box.
        rc, _, err = self.call("run", self.appointed("t1-rog", execution_host="rog"), boxes=self.BOXES)
        self.assertEqual(rc, 0, err)

    def test_a_triage_owners_owed_run_does_not_depend_on_its_appointment(self) -> None:
        self.halt("h2")
        rc, out, err = self.call("run", self.appointed("a") | {"owed_run": True}, boxes=self.BOXES)
        self.assertEqual((rc, out and out["owed_halt"]), (0, "h2"), err)
        # A retry follows its record: a triage record the mark finds reserved stays the triage's.
        self.assertEqual(self.call("reserve", self.appointed("t", "h2", execution_host="rog"), boxes=self.BOXES)[0], 0)
        rc, out, err = self.call("run", self.appointed("t", "h2", execution_host="rog") | {"owed_run": True}, boxes=self.BOXES)
        self.assertEqual((rc, out and (out["halt_identity"], "owed_halt" in out)), (0, ("h2", False)), err)

    def test_halted_answers_as_the_reservations_do_and_writes_nothing(self) -> None:
        """ludics#2038: what assign asks before it probes a box is each reservation's own refusal."""
        self.assertEqual(self.call("reserve", request("held", execution_host="rog"), boxes=self.BOXES)[0], 0)
        asked: list[dict[str, object]] = [
            request("a"), request("a.on-rog", execution_host="rog") | {"placed_for": "a"}, request("m", kind="measurement"),
            request("s", standing=True), request("held", execution_host="rog"), self.appointed("stale", "h0"),
            request("owed") | {"owed_run": True}, self.appointed("tri"), self.appointed("both", "h0") | {"owed_run": True}]
        self.assertEqual(self.call("halted", {"requests": asked}, boxes=self.BOXES)[:2], (0, {}), "no halt refuses nothing")
        self.halt()
        rc, refused, err = self.call("halted", {"requests": asked}, boxes=self.BOXES)
        self.assertEqual((rc, list(refused)), (0, ["a", "a.on-rog", "m", "s", "held", "stale"]), err)
        before = self.call("list", {})[1]
        self.assertEqual([r["request_id"] for r in before], ["held"], "nothing reserved")
        for payload in asked[:6]:
            with self.subTest(payload["request_id"]):
                action, sent = ("window", {"box": "mac", "request": payload}) if payload["kind"] == "measurement" else ("run", payload)
                rc, _, err = self.call(action, sent, boxes=self.BOXES, assignment=True)
                self.assertEqual((rc, err), (registry.ASSIGN_ACTION_REQUIRED, f"EXECUTION REFUSED: {refused[payload['request_id']]}\n"))
        self.assertEqual(self.call("list", {})[1], before)

    def test_halted_judges_the_request_id_first_as_run_does(self) -> None:
        self.assertEqual(self.call("run", request("Held"), boxes=self.BOXES)[0], 0)
        want = {"run 1": "invalid request_id", "a;x": "invalid request_id",
                "held": "request_id collides with an existing identity by case"}
        for halt in (False, True):
            if halt:
                self.halt()
            self.assertEqual(self.call("halted", {"requests": [request(name) for name in want]})[:2], (0, want))
            for name, why in want.items():
                rc, _, err = self.call("run", request(name), boxes=self.BOXES, assignment=True)
                self.assertEqual((rc, err), (registry.ASSIGN_ACTION_REQUIRED, f"EXECUTION REFUSED: {why}\n"))

    def test_halted_offers_no_owed_retry_of_a_record_run_would_not_dispatch(self) -> None:
        """ludics#2038, round 1: a refusal no --owed would lift is run's own, not the halt's."""
        for name, extra in (("other", {}), ("moved", {"checkout": "/w/a"}), ("adopted", {}), ("m", {"kind": "measurement"})):
            self.assertEqual(self.call("reserve", request(name, execution_host="rog" if name == "m" else "mac", **extra),
                                       boxes="mac rog", slots="mac=4")[0], 0)
        path = os.path.join(self.root, "executions", "adopted.json")
        with open(path) as f:
            data = json.load(f)
        with open(path, "w") as f:
            json.dump({**data, "lease_token": "an earlier coordinator's"}, f)
        cases = (("run", request("other", requested_revision="b" * 40), "already names a different assignment"),
                 ("run", request("moved", checkout="/w/b"), "already names a different checkout"),
                 ("run", request("adopted"), "adopted assignment must be reconciled before dispatch"),
                 ("window", request("m", execution_host="rog", kind="measurement"), "opened no window"))
        self.halt()
        rc, refused, err = self.call("halted", {"requests": [{**sent, "evidence": "e"} for _, sent, _ in cases]})
        self.assertEqual((rc, sorted(refused)), (0, ["adopted", "m", "moved", "other"]), err)
        for action, sent, why in cases:
            with self.subTest(sent["request_id"]):
                payload = {"box": "rog", "request": sent} if action == "window" else sent
                rc, _, err = self.call(action, payload, boxes=self.BOXES, assignment=True)
                self.assertEqual((rc, err), (registry.ASSIGN_ACTION_REQUIRED, f"EXECUTION REFUSED: {refused[sent['request_id']]}\n"))
                self.assertIn(why, err)
                self.assertNotIn("--owed", err)

    def test_halted_takes_only_its_own_payload_and_judges_no_dispatched_record(self) -> None:
        self.assertEqual(self.call("run", request("a"), boxes=self.BOXES)[0], 0)
        self.halt()
        self.assertEqual(self.call("halted", {"requests": [request("a")]})[:2], (0, {}))
        malformed: tuple[object, ...] = ({}, [], {"requests": {}}, {"requests": ["a"]}, {"requests": [], "box": "mac"},
                                         {"requests": [{"kind": "correctness"}]})
        for payload in malformed:
            with self.subTest(payload=payload):
                self.assertEqual(self.call("halted", payload)[:2], (1, None))

    def test_a_reserved_record_is_dispatched_on_the_mark_and_a_later_dispatch_forgets_the_halt(self) -> None:
        self.assertEqual(self.call("reserve", request("a"), boxes=self.BOXES)[0], 0)
        self.halt()
        rc, _, err = self.call("run", request("a"), boxes=self.BOXES, assignment=True)
        self.assertEqual((rc, "ordinary dispatch refused" in err and "--owed a" in err), (registry.ASSIGN_ACTION_REQUIRED, True), err)
        rc, out, err = self.owed()
        self.assertEqual((rc, out and out["owed_halt"]), (0, "h1"), err)
        self.assertEqual(self.call("reconcile", dict(request_id="a", state="reserved", evidence="unit: no launch"),
                                   boxes=self.BOXES)[0], 0)
        self.assertEqual(self.call("run", request("a"), boxes=self.BOXES)[0], 1, "the mark is one call's, not the record's")
        os.unlink(os.path.join(self.root, "HALT"))
        rc, out, err = self.call("run", request("a"), boxes=self.BOXES)
        self.assertEqual((rc, "owed_halt" in out), (0, False), err)


class LaunchesHalt(RegistryCase):
    """A halt of scope ``launches`` (ludics#807; WHAT A HALT ADMITS): runs go on as with no halt, and the halt's
    one triage owner is still marked."""

    BOXES = "mac rog"
    PLAIN = "reserved and dispatched in one step (execution run)"

    NARROW = ",scope=launches"

    def halt(self, scope: str = NARROW, generation: str = "h1", where: str = "", reason: str = "scan red at abc, no run reads it") -> None:
        with open(os.path.join(self.root, where, "HALT"), "w") as f:
            f.write(f"2026-12-29T00:00:00Z{scope} id={generation} {reason}\n")

    def run_it(self, payload: dict[str, object], action: str = "run") -> tuple[int, Any, str]:
        return self.call(action, {"box": payload["execution_host"], "request": payload} if action == "window" else payload,
                         boxes=self.BOXES, slots="mac=4 rog=4")

    def appointed(self, identity: str, halt: str = "h1", worker: str = "t1", **extra: object) -> dict[str, object]:
        return request(identity, worker=worker, triage_reason="owner of red abc", **extra) | {
            "triage_boxes": ["mac", "rog"], "triage_halt": halt}

    def test_every_run_goes_on_and_its_record_is_as_with_no_halt(self) -> None:
        self.halt()
        loop = request("loop", worker="coordinator", transport="coordinator", purpose="cc integration loop") | {"tip_run": True}
        for payload in (request("a"), request("owed") | {"owed_run": True}, loop, request("s", standing=True)):
            with self.subTest(payload["request_id"]):
                rc, out, err = self.run_it(payload)
                self.assertEqual(rc, 0, err)
                self.assertEqual((out["state"], out["history"][-1]["data"]["evidence"]), ("launching", self.PLAIN))
                self.assertFalse({"owed_halt", "halt_identity"} & set(out), out)
        self.assertTrue({r["request_id"]: r for r in self.call("list", {})[1]}["loop"]["tip_run"], "the mark is still the record's")
        self.assertEqual(self.run_it(request("r", execution_host="rog"), "reserve")[0], 0)
        rc, _, err = self.call("dispatch", {"request_id": "r", "evidence": "unit"}, boxes=self.BOXES)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.call("conclude", {"request_id": "r", "verdict": "not-launched", "log": "l", "evidence": "unit"})[0], 0)
        rc, out, err = self.run_it(request("w", kind="measurement", execution_host="rog"), "window")
        self.assertEqual((rc, out and out["window"]), (0, True), err)

    def test_the_same_requests_are_refused_once_the_halt_is_widened(self) -> None:
        self.halt()
        self.assertEqual(self.run_it(request("held"), "reserve")[0], 0)
        asked: list[dict[str, object]] = [request("a"), request("held"), request("m", kind="measurement")]
        self.assertEqual(self.call("halted", {"requests": asked}, boxes=self.BOXES)[:2], (0, {}))
        # The last is an older copy's update given the narrow marker itself as its reason.
        for scope, reason in (("", "red"), (",scope=all", "red"), (",scope=some", "red"),
                              ("", "2026-12-29T00:00:00Z,scope=launches id=h1 scan red")):
            with self.subTest(scope=scope, reason=reason):
                self.halt(scope, reason=reason)
                self.assertEqual(list(self.call("halted", {"requests": asked}, boxes=self.BOXES)[1]), ["a", "held", "m"])
                self.assertIn("ordinary dispatch refused", self.run_it(request("held"))[2])
                self.assertIn("ordinary reservations refused", self.run_it(request("a"))[2])

    def test_the_halt_s_triage_still_has_one_owner(self) -> None:
        self.halt()
        rc, out, err = self.run_it(self.appointed("t1-mac", standing=True))
        self.assertEqual((rc, out and (out["halt_identity"], out["triage_boxes"])), (0, ("h1", ["mac", "rog"])), err)
        for payload in (self.appointed("t2-rog", worker="t2", standing=True, execution_host="rog"),
                        request("bare", worker="t2", triage_reason="mine too", execution_host="rog")):
            self.assertIn("the halt's triage has one owner, so worker t2 is refused", self.run_it(payload)[2])
        self.assertIn("(one triage record per box)", self.run_it(request("t1-bare", worker="t1", triage_reason="again")
                                                                 | {"triage_boxes": ["mac", "rog"]})[2])
        # The same halt, widened: the triage is the one it was, and everyone else is now refused.
        self.halt("")
        rc, out, err = self.run_it(self.appointed("t1-rog", execution_host="rog"))
        self.assertEqual((rc, out and out["halt_identity"]), (0, "h1"), err)

    def test_an_appointed_owner_s_other_requests_are_ordinary(self) -> None:
        self.halt()
        self.assertEqual(self.run_it(self.appointed("t1-mac", standing=True))[0], 0)
        for payload in (self.appointed("one"), self.appointed("two"), self.appointed("stale", "h0", standing=True)):
            rc, out, err = self.run_it(payload)
            self.assertEqual(rc, 0, err)
            self.assertFalse({"halt_identity", "triage_boxes"} & set(out) or "triage_reason" in out["request"], out)
        self.halt("", "h2")
        self.assertIn("appointed under halt h1, but the standing halt is h2", self.run_it(self.appointed("late", standing=True))[2])

    def test_a_triage_record_of_an_ended_halt_is_not_dispatched(self) -> None:
        self.halt()
        self.assertEqual(self.run_it(request("t", triage_reason="red"), "reserve")[0], 0)
        self.halt(generation="h2")
        self.assertIn("belongs to a different or ended halt", self.run_it(request("t", triage_reason="red"))[2])

    def test_the_wider_of_two_halts_decides(self) -> None:
        own = os.path.join("leases", "mine")
        os.makedirs(os.path.join(self.root, own))
        for n, (fleet, wave, owner) in enumerate(((self.NARROW, "", "w1"), ("", self.NARROW, "f1"), ("", "", "f1"),
                                                  (self.NARROW, self.NARROW, None))):
            with self.subTest(fleet=fleet, wave=wave), as_lease(os.path.join(self.root, own), "live\tmine\tme\t2026-12-29\to/r"):
                self.halt(fleet, "f1")
                self.halt(wave, "w1", own)
                refused = self.call("halted", {"requests": [request("a")]}, boxes=self.BOXES)[1]
                self.assertEqual(bool(refused), owner is not None)
                if owner is not None:   # the halt that refuses runs is the one an admitted run's record names
                    rc, out, err = self.run_it(request(f"owed-{n}") | {"owed_run": True})
                    self.assertEqual((rc, out and out["owed_halt"]), (0, owner), err)
        self.halt(self.NARROW, "f1")
        self.halt("", "w1", own)
        with as_lease(os.path.join(self.root, own), "live\tmine\tme\t2026-12-29\to/r"):
            rc, out, err = self.run_it(self.appointed("t1-rog", "w1", execution_host="rog"))
            self.assertEqual((rc, out and out["halt_identity"]), (0, "w1"), "the wave's owner runs on: " + err)


@unittest.skipIf(os.geteuid() == 0, "root reads past a mode: the EACCES cases need an unprivileged user")
class NotAbsent(RegistryCase):
    """#1076: a path the registry cannot look up or read is never "nothing there". Only ``lstat``'s
    ENOENT is absent; an unreadable ledger or halt refuses, and an unlistable waiters directory
    counts against the gap (THE WAITERS' fail-closed rule). A lane lock that cannot be opened stays
    free, as the header and wake-lab.sh say: no lane can hold what it cannot open."""

    def setUp(self) -> None:
        super().setUp()
        self.denied: list[str] = []

    def tearDown(self) -> None:
        for path in self.denied:  # before the scratch root goes: rmtree cannot enter a mode-0 directory
            if os.path.lexists(path):
                os.chmod(path, 0o700)
        super().tearDown()

    def unreadable(self, path: str, mode: int = 0) -> None:
        os.chmod(path, mode)
        self.denied.append(path)

    def test_an_unreadable_ledger_is_refused_never_read_as_no_records(self) -> None:
        self.assertEqual(self.call("run", request("m1", kind="measurement"))[0], 0)
        executions = os.path.join(self.root, "executions")
        self.unreadable(executions, 0o300)  # writable and searchable, not listable
        rc, out, err = self.call("list", {})
        self.assertEqual((rc, out), (1, None), "a listing that cannot read the ledger is no empty listing")
        self.assertIn("EXECUTION REFUSED: [Errno 13] Permission denied", err)
        rc, _, err = self.call("run", request("m2", kind="measurement"))
        self.assertEqual(rc, 1, "m1 holds the box: an unreadable ledger must not make it free")
        self.assertIn("Permission denied", err)
        self.assertFalse(os.path.exists(os.path.join(executions, "m2.json")), "nothing written")
        self.unreadable(executions, 0)
        self.assertEqual(self.call("list", {})[0], 1)

    def test_a_halt_that_cannot_be_looked_up_or_read_halts(self) -> None:
        halt = os.path.join(self.root, "HALT")
        os.symlink("HALT", halt)  # ELOOP: os.stat fails, so Path.exists() said "not halted"
        rc, _, err = self.call("run", request("a"))
        self.assertEqual(rc, 1, "a looping HALT link must not read as no halt")
        self.assertIn("Too many levels of symbolic links", err)
        os.unlink(halt)
        os.symlink("nowhere", halt)  # dangling: a link is there, so this is no absent halt
        self.assertEqual(self.call("run", request("a"))[0], 1)
        os.unlink(halt)
        with open(halt, "w") as f:
            f.write("2026-11-11T00:00:00Z id=h1 unit\n")
        self.unreadable(halt)
        rc, _, err = self.call("run", request("a"))
        self.assertEqual((rc, "Permission denied" in err), (1, True))
        os.chmod(halt, 0o600)
        os.unlink(halt)
        # EACCES on the lookup itself needs an unsearchable state root, which `executions.lock`
        # (opened in it first) rules out on a plain mode; an ACL or a mount can still deny it.
        def denied(real: Any) -> Any:
            def lookup(path: Any, *args: Any, **kwargs: Any) -> Any:
                if os.fspath(path) == halt:
                    raise PermissionError(13, "Permission denied", halt)
                return real(path, *args, **kwargs)
            return lookup

        with mock.patch("os.lstat", side_effect=denied(os.lstat)), mock.patch("os.stat", side_effect=denied(os.stat)):
            rc, _, err = self.call("run", request("a"))
        self.assertEqual((rc, "Permission denied" in err), (1, True), err)
        self.assertEqual(self.call("run", request("a"))[0], 0, "no HALT at all: not halted")

    def test_an_unlistable_waiters_directory_counts_as_waiting(self) -> None:
        window: dict[str, object] = {"box": "mac", "request": request("w1", kind="measurement"), "gap": 60}
        self.assertEqual(self.call("window", window)[0], 0)
        self.assertEqual(self.call("conclude", {"request_id": "w1", "verdict": "not-launched", "log": "/dev/null",
                                                "evidence": "unit"})[0], 0)
        waiters = os.path.join(self.root, "waiters")  # the first window's lock_waiters made it
        self.unreadable(waiters, 0o300)
        rc, out, _ = self.call("window", {**window, "request": request("w2", kind="measurement")})
        self.assertEqual(rc, 3, "a waiter it cannot list may be waiting: the gap is paid")
        self.assertEqual(out["gap"]["waiting"], [f"{waiters} (unreadable)"])


class HolderFacts(RegistryCase):
    """THE HOLDER'S FACTS (ludics#1698): a refusal behind a measurement names its wave, task and deadline."""

    def window(self, extra: dict[str, object] | None = None, **request_extra: object) -> tuple[int, Any, str]:
        fields: dict[str, object] = {"kind": "measurement", "wave": "other-wave", "worker": "t9", **request_extra}
        payload = {"box": "mac", "request": request("m-1", **fields), **(extra or {})}
        return self.call("window", payload, slots="mac=4")

    def test_a_correctness_block_behind_another_waves_window_names_its_wave_task_and_deadline(self) -> None:
        rc, opened, err = self.window({"deadline": 3600})
        self.assertEqual(rc, 0, err)
        rc, _, err = self.call("run", request("leg-1", wave="w"), slots="mac=4")
        self.assertEqual(rc, 1)
        # The words it had come first, unchanged (t1694 may read them); the facts are a clause of their own.
        self.assertIn("(a measurement holds mac exclusively); measurement window m-1 of wave other-wave, task t9,"
                      f" due by {opened['hold_deadline_at']} (in ", err)
        # Not opened yet: the provisional bound is the start allowance plus the budget, from the anchor's clock.
        minutes = (registry.WINDOW_START_WAIT + 3600) // 60
        self.assertRegex(err, rf"\(in ({minutes}|{minutes - 1}) min\); its hold has not opened yet, and its budget"
                              r" starts when it does\n")
        with mock.patch.object(registry, "datetime", wraps=datetime) as clock:
            at = datetime.fromisoformat(opened["created_at"]) + timedelta(minutes=5)
            clock.now.return_value = at
            rc, held, err = self.call("hold-open", {"request_id": "m-1", "execution_host": "mac", "evidence": "drained"})
            self.assertEqual(rc, 0, err)
            clock.now.return_value = at + timedelta(minutes=18, seconds=30)
            rc, _, err = self.call("run", request("leg-1", wave="w"), slots="mac=4")
        self.assertEqual(rc, 1)
        self.assertIn(f"task t9, due by {held['hold_deadline_at']} (in 42 min)\n", err)
        self.assertNotIn("has not opened", err)
        with mock.patch.object(registry, "datetime", wraps=datetime) as clock:
            clock.now.return_value = at + timedelta(hours=2)
            err = self.call("run", request("leg-1", wave="w"), slots="mac=4")[2]
        self.assertIn(f"due by {held['hold_deadline_at']} (past due)\n", err)

    def test_a_measurement_with_no_deadline_and_a_second_window_say_so(self) -> None:
        self.assertEqual(self.window()[0], 0)
        rc, _, err = self.call("run", request("leg-1"), slots="mac=4")
        self.assertEqual(rc, 1)
        self.assertIn("exclusively); measurement window m-1 of wave other-wave, task t9, with no deadline recorded\n", err)
        rc, _, err = self.call("window", {"box": "mac", "request": request("m-2", kind="measurement")}, slots="mac=4")
        self.assertEqual(rc, 1)
        self.assertIn("measurement window m-1 is already open on mac; open the next one when it concludes;"
                      " measurement window m-1 of wave other-wave, task t9", err)

    def test_a_suspended_record_names_its_windows_facts(self) -> None:
        self.assertEqual(self.call("run", request("s", standing=True))[0], 0)
        self.assertEqual(self.window({"deadline": 600})[0], 0)
        rc, _, err = self.call("record", {"request_id": "s", "state": "running", "evidence": "unit"})
        self.assertEqual(rc, 1)
        self.assertIn("s is suspended by measurement window m-1, which restores it when it concludes; conclude it only"
                      " once its worker has handed back; measurement window m-1 of wave other-wave, task t9, due by ", err)

    def test_a_reserved_record_a_window_suspended_is_refused_run_by_its_windows_facts(self) -> None:
        # The review checkpoint: reserve -> window -> run said "already dispatched", which it never was.
        self.assertEqual(self.call("reserve", request("s", standing=True))[0], 0)
        self.assertEqual(self.window({"deadline": 600})[0], 0)
        rc, _, err = self.call("run", request("s", standing=True))
        self.assertEqual(rc, 1)
        self.assertNotIn("already dispatched", err)
        self.assertIn("s is suspended by measurement window m-1, which restores it when it concludes; conclude it only"
                      " once its worker has handed back; measurement window m-1 of wave other-wave, task t9, due by ", err)

    def test_owner_text_never_splits_the_line(self) -> None:
        # The review checkpoint: a wave or worker holding a line break is one line, escaped.
        record = {"request_id": "m", "request": {"wave": "release\ncandidate", "worker": "t\u20289"}}
        self.assertEqual(registry.holder_facts(record),
                         "measurement m of wave release\\u000acandidate, task t\\u20289, with no deadline recorded")
        self.assertEqual(registry.pending_facts({"id": "p", "wave": "a\rb", "worker": "w"}),
                         "pending window p of wave a\\u000db, task w, not open yet, so no deadline runs; it records no budget")
        self.assertEqual(self.window({"deadline": 600}, wave="release\ncandidate")[0], 0)
        rc, _, err = self.call("run", request("leg-1"), slots="mac=4")
        self.assertEqual(rc, 1)
        self.assertEqual([line for line in err.splitlines() if line.startswith("EXECUTION REFUSED")], err.splitlines(),
                         "one refusal line")
        self.assertIn("of wave release\\u000acandidate, task t9, due by ", err)

    def test_a_pending_mark_carries_its_wave_and_budget(self) -> None:
        self.assertEqual(self.call("run", request("run-1"), slots="mac=4")[0], 0)
        self.assertEqual(self.window({"deadline": 5400})[0], 3)
        marks = self.call("pending-windows", {})[1]
        self.assertEqual([(m["wave"], m["worker"], m["deadline"]) for m in marks], [("other-wave", "t9", 5400)])
        self.assertRegex(registry.pending_facts(marks[0]),
                         r"\Apending window m-1 of wave other-wave, task t9, not open yet, so no deadline runs; once its"
                         r" hold opens it is due within 90 min; its mark lapses in (30|29) min unless it is asked again\Z")
        # A mark written before the facts names neither (THE HOLDER'S FACTS).
        self.assertEqual(registry.pending_facts({"id": "old", "worker": "t1", "expires_left": 0}),
                         "pending window old of wave None, task t1, not open yet, so no deadline runs; it records no budget")

    def test_a_listing_record_reads_its_minutes_off_deadline_left_and_compares_no_clock(self) -> None:
        listed = {"request_id": "m", "window": True, "request": {"wave": "x", "worker": "t2"},
                  "deadline_at": "2026-12-10T17:00:00+00:00", "deadline_left": 61, "hold_opened_at": "2026-12-10T16:00:00+00:00"}
        self.assertEqual(registry.holder_facts(listed),
                         "measurement window m of wave x, task t2, due by 2026-12-10T17:00:00+00:00 (in 2 min)")
        self.assertEqual(registry.holder_facts({k: v for k, v in listed.items() if k != "deadline_left"}),
                         "measurement window m of wave x, task t2, due by 2026-12-10T17:00:00+00:00")
        self.assertEqual(registry.holder_facts({"request_id": "n", "deadline_at": "soon"}),
                         "measurement n of wave None, task None, with no deadline recorded")


if __name__ == "__main__":
    unittest.main()

"""Unit tests for ``wave deliver`` and ``wavedrive`` deferred delivery (ludics#1410)."""

import contextlib
import dataclasses
import json
import os
import subprocess
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from ludics.fleetworker import farside, wave, wavedeliver, wavedrive
from ludics.fleetworker.farargs import NAMED_ARGS
from ludics.tests.farwords import words
from ludics.tests.wave_harness import DriveCase, captured, row

SHA_A = "1" * 40
SHA_B = "2" * 40
SHA64_A = "a" * 64
SHA64_B = "b" * 64


def exec_record(
    req_id: str,
    *,
    state: str = "launching",
    kind: str = "correctness",
    box: str = "rog-nv-linux",
    wave_name: str = "wv",
    worker: str = "w1-42",
    requested_revision: str = SHA_A,
    rebound_revision: str | None = None,
    resolved_revision: str | None = None,
    observed_sha: str | None = None,
    standing: bool = False,
) -> dict[str, Any]:
    req: dict[str, Any] = {
        "wave": wave_name,
        "worker": worker,
        "execution_host": box,
        "kind": kind,
        "requested_revision": requested_revision,
        "repository": "o/r",
    }
    if standing:
        req["standing"] = True
    rec: dict[str, Any] = {"request_id": req_id, "state": state, "request": req}
    if rebound_revision is not None:
        rec["rebound_revision"] = rebound_revision
    if resolved_revision is not None:
        rec["resolved_revision"] = resolved_revision
    if observed_sha is not None:
        rec["observed_sha"] = observed_sha
    return rec


class DeliverCase(DriveCase):
    """Harness for ``wave deliver`` + ``wave drive`` tests (Codex and Claude CLI workers)."""

    def setUp(self) -> None:
        super().setUp()
        self.cfg = dataclasses.replace(self.cfg, boxes="mac-studio rog-nv-linux tuf-amd-linux far")
        self.registry: list[dict[str, Any]] = [
            exec_record("blocker-1", state="running", worker="w1-99", box="rog-nv-linux"),
            exec_record("req-rog-1", state="launching", worker="w1-42", box="rog-nv-linux", requested_revision=SHA_A),
        ]
        self.msg_path = os.path.join(self.dir, "reply.md")
        with open(self.msg_path, "w", encoding="utf-8") as f:
            f.write(f"EXECUTION_ASSIGNED req-rog-1\nrevision: {SHA_A}\n")
        self.sent_payloads: list[bytes] = []

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        tool, args = os.path.basename(argv[0]), list(argv[1:])
        if args[:1] == ["--lease-status"]:
            args = args[1:]
        if tool != "bg-run.sh" and args[:2] == ["execution", "list"]:
            self.calls.append(args)
            rc = self.rc.get("execution list", 0)
            return rc, self.out.get("execution list", json.dumps(self.registry) + "\n"), ""
        if tool != "bg-run.sh" and args[:1] == ["unstick"] and "--message" in args:
            mpath = args[args.index("--message") + 1]
            if os.path.isfile(mpath):
                with open(mpath, "rb") as f:
                    self.sent_payloads.append(f.read())
        return super().execute(argv, timeout)

    @contextlib.contextmanager
    def world(self) -> Generator[None]:
        with super().world(), mock.patch.object(wavedeliver, "anchor_gate", return_value=0):
            yield

    def park_at_attention(self, message: str = "NEEDS_DESIGN waiting on rog\n") -> None:
        self.message = message
        rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertIn("DRIVE ATTENTION t42 ", out)

    def deliver(self, *args: str) -> tuple[int, str, str]:
        return captured(wavedeliver.cmd_deliver, self.cfg, [self.path, *args])

    def load_delivery(self, did: str) -> dict[str, Any]:
        with open(os.path.join(self.wavedir, "deliveries", f"{did}.json"), encoding="utf-8") as f:
            return json.load(f)


class WaveDeliver(DeliverCase):
    def test_normal_after_execution_deferred_delivery_and_guarded_unstick(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver(
                "t42", "--turn", "0", "--message", self.msg_path,
                "--after-execution", "blocker-1",
                "--for-request", f"req-rog-1={SHA_A}",
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("WAVE DELIVER t42: queued t42-1", out)
            # Mutating or removing the caller's source file must not affect the immutable snapshot.
            with open(self.msg_path, "w", encoding="utf-8") as f:
                f.write("MUTATED AFTER QUEUE\n")

            # While blocker-1 is still running, wave drive does not deliver.
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(out, "")
            self.assertEqual(self.load_delivery("t42-1")["status"], "pending")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

            # Once blocker-1 concludes, wave drive delivers via guarded unstick with original snapshot bytes.
            self.registry[0]["state"] = "concluded"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 deliver: deliver answered: delivered t42-1", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "delivered")
            unsticks = [c for c in self.calls if c[0] == "unstick"]
            self.assertEqual(len(unsticks), 1, unsticks)
            self.assertIn("--expect-session", unsticks[0])
            self.assertIn(self.session, unsticks[0])
            self.assertIn("--expect-resumes", unsticks[0])
            self.assertIn("0", unsticks[0])
            self.assertNotIn("--expect-results", unsticks[0])
            self.assertEqual(len(self.sent_payloads), 1)
            self.assertIn(SHA_A.encode("utf-8"), self.sent_payloads[0])

            # A subsequent tick / fresh driver does not re-deliver.
            rc, out = self.once()
            self.assertEqual((rc, out), (0, ""))
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_rebind_turn_between_queue_and_delivery_supersedes_stale_message(self) -> None:
        """Issue #1410 core race: worker emits EXECUTION_REBIND before delivery; stale message is NOT sent."""
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver(
                "t42", "--turn", "0", "--message", self.msg_path,
                "--after-execution", "blocker-1",
                "--for-request", f"req-rog-1={SHA_A}",
            )
            self.assertEqual(rc, 0, out + err)

            # Worker advances to turn 1 and emits EXECUTION_REBIND for SHA_B; blocker-1 also concludes.
            self.resumes = 1
            self.message = f"EXECUTION_REBIND req-rog-1 {SHA_B}\n"
            self.registry[0]["state"] = "concluded"

            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: no marker this driver answers; the last line starts 'EXECUTION_REBIND'", out)
            self.assertIn(f"DRIVE ATTENTION t42 deliver session={self.session}: deferred delivery t42-1 superseded:", out)
            self.assertIn("EXECUTION_REBIND", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls), "stale message must never reach unstick")

            # Heartbeat renders turn=-2 as `deliver`, not `turn -2`.
            open(os.path.join(self.wavedir, "logs", "drive.lock"), "a").close()
            _, att = wave.driver_lines(wave.load_wave(self.path, "heartbeat"), consume=True)
            self.assertTrue(any(line.startswith(f"HEARTBEAT attention t42 deliver session={self.session}: deferred delivery t42-1 superseded:") for line in att), att)

    def test_registry_rebind_on_same_turn_supersedes_stale_message_and_allows_fresh_reply(self) -> None:
        """Same-turn execution rebind in registry catches stale SHA even when worker turn did not advance."""
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver(
                "t42", "--turn", "0", "--message", self.msg_path,
                "--after-execution", "blocker-1",
                "--for-request", f"req-rog-1={SHA_A}",
            )
            self.assertEqual(rc, 0, out + err)

            # Registry rebinds req-rog-1 from SHA_A to SHA_B while worker stays parked at turn 0.
            self.registry[1]["rebound_revision"] = SHA_B
            self.registry[0]["state"] = "concluded"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn(f"DRIVE ATTENTION t42 deliver session={self.session}: deferred delivery t42-1 superseded:", out)
            self.assertIn("bound commit changed", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

            # Coordinator can now queue a fresh delivery t42-2 pinned to SHA_B on the same parked turn 0.
            fresh_msg = os.path.join(self.dir, "reply-b.md")
            with open(fresh_msg, "w", encoding="utf-8") as f:
                f.write(f"EXECUTION_ASSIGNED req-rog-1\nrevision: {SHA_B}\n")
            rc, out, err = self.deliver(
                "t42", "--turn", "0", "--message", fresh_msg,
                "--when-ready",
                "--for-request", f"req-rog-1={SHA_B}",
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("queued t42-2", out)
            rc, out, err = self.deliver("--ready", "t42-2")
            self.assertEqual(rc, 0, out + err)
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 deliver: deliver answered: delivered t42-2", out)
            self.assertEqual(self.load_delivery("t42-2")["status"], "delivered")

    def test_enqueue_refuses_stale_turn_running_unsettled_duplicate_and_bad_requests(self) -> None:
        with self.world():
            # Unread turn 0 (not yet handed off as attention).
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("not an attention turn", out)

            self.park_at_attention()

            # Wrong --turn (e.g. coordinator saw turn 0 but worker moved to turn 1).
            self.resumes = 1
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("worker is at turn 1, not --turn 0", out)
            self.resumes = 0

            # Worker currently RUNNING.
            self.state = "RUNNING"
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("currently RUNNING", out)
            self.state = "EXITED(0)"

            # Wrong SHA pin or wrong worker on --for-request.
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready",
                                      "--for-request", f"req-rog-1={SHA_B}")
            self.assertEqual(rc, 1)
            self.assertIn(f"is bound to {SHA_A}, not {SHA_B}", out)

            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready",
                                      "--for-request", "blocker-1")
            self.assertEqual(rc, 1)
            self.assertIn("belongs to wave='wv' worker='w1-99'", out)

            # Unknown --when-no-measurement box.
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-no-measurement", "ghostbox")
            self.assertEqual(rc, 1)
            self.assertIn("not in FLEET_BOXES", out)

            # Queue one valid delivery, then verify duplicate is refused.
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("already has active deferred delivery t42-1", out)

    def test_after_task_and_when_no_measurement_conditions(self) -> None:
        self.rows = [row("t42"), row("t41", state="launched")]
        self.registry.append(exec_record("meas-1", state="running", kind="measurement", box="rog-nv-linux", worker="w1-77"))
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver(
                "t42", "--turn", "0", "--message", self.msg_path,
                "--after-task", "t41",
                "--when-no-measurement", "rog-nv-linux",
            )
            self.assertEqual(rc, 0, out + err)

            # Neither condition met.
            self.assertEqual(self.once(), (0, ""))
            # Only t41 merged; measurement still active on rog-nv-linux.
            self.rows = [row("t42"), row("t41", state="merged")]
            self.assertEqual(self.once(), (0, ""))
            self.assertEqual(self.load_delivery("t42-1")["status"], "pending")

            # Measurement concludes -> both conditions met -> delivered!
            self.registry[-1]["state"] = "concluded"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 deliver: deliver answered: delivered t42-1", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "delivered")

    def test_dropped_after_task_supersedes_delivery(self) -> None:
        self.rows = [row("t42"), row("t41", state="launched")]
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--after-task", "t41")
            self.assertEqual(rc, 0, out + err)
            self.rows = [row("t42"), row("t41", state="dropped")]
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("prerequisite task t41 (dropped) ended without a merge", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")

    def test_cancel_list_and_claim_before_cancel(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)

            rc, out, _ = self.deliver("--list")
            self.assertEqual(rc, 0)
            self.assertIn("WAVE DELIVER t42-1 task=t42 status=pending", out)

            # Cancel before claim -> idempotent retry, never delivered even if ready file appears.
            rc, out, _ = self.deliver("--cancel", "t42-1")
            self.assertEqual(rc, 0)
            self.assertIn("cancelled t42-1", out)
            rc, out, _ = self.deliver("--cancel", "t42-1")
            self.assertEqual(rc, 0)
            self.assertIn("already cancelled", out)
            open(os.path.join(self.wavedir, "deliveries", "t42-1.ready"), "w").close()
            self.assertEqual(self.once(), (0, ""))

            # Queue t42-2, simulate crash in delivering state: cancel refuses (may be in flight),
            # and next driver marks uncertain without retrying unstick.
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            p2 = os.path.join(self.wavedir, "deliveries", "t42-2.json")
            rec2 = self.load_delivery("t42-2")
            rec2["status"] = "delivering"
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(rec2, f)

            rc, out, _ = self.deliver("--cancel", "t42-2")
            self.assertEqual(rc, 1)
            self.assertIn("already delivering", out)
            self.assertIn("may be in flight", out)

            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("may have been sent before the driver stopped", out)
            self.assertEqual(self.load_delivery("t42-2")["status"], "uncertain")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_far_side_basis_refusal_marks_superseded_and_other_failure_marks_failed(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            rc, _, _ = self.deliver("--ready", "t42-1")
            self.assertEqual(rc, 0)

            self.rc["unstick"] = 1
            self.out["unstick"] = "UNSTICK REFUSED far/w1-42: worker state moved past expected basis (resumes=1, expected 0); nothing was sent\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("deferred delivery t42-1 superseded at worker:", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")

            # Another delivery whose unstick fails for a non-basis reason becomes failed (never auto-retried).
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            rc, _, _ = self.deliver("--ready", "t42-2")
            self.assertEqual(rc, 0)
            self.rc["unstick"] = 4
            self.out["unstick"] = "UNSTICK UNREACHABLE far/w1-42\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("deferred delivery t42-2 failed (unstick exit 4", out)
            self.assertEqual(self.load_delivery("t42-2")["status"], "failed")

    def test_transient_unreachable_does_not_supersede_and_corrupt_files_fail_closed(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--after-execution", "blocker-1")
            self.assertEqual(rc, 0, out)

            # Box unreachable on status -> stays pending, no attention.
            self.rc["status"] = 4
            self.assertEqual(self.once(), (0, ""))
            self.assertEqual(self.load_delivery("t42-1")["status"], "pending")
            self.rc.pop("status")

            # Anchor unreachable on execution list -> stays pending, no attention.
            self.rc["execution list"] = 4
            self.assertEqual(self.once(), (0, ""))
            self.assertEqual(self.load_delivery("t42-1")["status"], "pending")
            self.rc.pop("execution list")

            # Corrupt JSON file raises DRIVE ATTENTION once per signature, never blocks valid delivery.
            bad_path = os.path.join(self.wavedir, "deliveries", "broken.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                f.write("{not valid json\n")
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            self.registry[0]["state"] = "concluded"
            rc, out, _ = captured(driver.round)
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE ATTENTION deliveries deliver: unreadable or invalid delivery record broken.json", out)
            self.assertIn("DRIVE t42 deliver: deliver answered: delivered t42-1", out)
            # Same corrupt signature is not repeated on the next tick.
            rc, out, _ = captured(driver.round)
            self.assertEqual((rc, out), (0, ""))

    def test_a_delivery_with_a_key_the_driver_does_not_know_is_not_sent_and_the_refusal_names_it(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready", "--for-request", "req-rog-1")
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.deliver("--ready", "t42-1")[0], 0)
            kept = self.load_delivery("t42-1")
            path = os.path.join(self.wavedir, "deliveries", "t42-1.json")
            snap = kept["basis"]["requests"]["req-rog-1"]
            for where, record, said in (
                ("record", {**kept, "until": "noon"}, 'unknown key(s) "until"'),
                ("conditions", {**kept, "conditions": {**kept["conditions"], "until": "noon"}}, 'conditions has unknown key(s) "until"'),
                ("basis", {**kept, "basis": {**kept["basis"], "until": "noon"}}, 'basis has unknown key(s) "until"'),
                ("request", {**kept, "basis": {**kept["basis"], "requests": {"req-rog-1": {**snap, "until": "noon"}}}},
                 "basis.requests snapshot for 'req-rog-1' has unknown key(s) \"until\""),
            ):
                with self.subTest(where=where):
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(record, f)
                    rc, out = self.once()
                    self.assertEqual(rc, 0, out)
                    self.assertIn("DRIVE ATTENTION deliveries deliver: unreadable or invalid delivery record t42-1.json", out)
                    self.assertIn(said, out)
                    self.assertEqual(self.sent_payloads, [])
            with open(path, "w", encoding="utf-8") as f:
                json.dump(kept, f)
            rc, out = self.once()
            self.assertIn("deliver answered: delivered t42-1", out)

    def test_tampered_snapshot_fails_closed_without_sending(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            rc, _, _ = self.deliver("--ready", "t42-1")
            self.assertEqual(rc, 0)
            snap = self.load_delivery("t42-1")["message"]
            with open(snap, "w", encoding="utf-8") as f:
                f.write("TAMPERED\n")
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("SHA-256 mismatch", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "failed")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_claude_worker_guards_results_and_resumes_and_flags_turn_that_died(self) -> None:
        self.rows = [row("t42", kind="claude")]
        self.state = "IDLE"
        self.results = 1
        self.resumes = 0
        self.out["attach"] = "IDLE far/w1-42 success is_error=false turns=1 x | awaiting input\n"
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver("t42", "--turn", "1", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)

            # Claude restart bumps resumes=1 while results stays 1 -> superseded!
            self.resumes = 1
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("worker moved from session=0199-a turn=1 resumes=0 to session=0199-a turn=1 resumes=1", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

            # Queue t42-2 at resumes=1, results=1, mark ready, deliver -> passes --expect-results 1 --expect-resumes 1.
            rc, out, err = self.deliver("t42", "--turn", "1", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)
            rc, _, _ = self.deliver("--ready", "t42-2")
            self.assertEqual(rc, 0)
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 deliver: deliver answered: delivered t42-2", out)
            unsticks = [c for c in self.calls if c[0] == "unstick"]
            self.assertEqual(len(unsticks), 1)
            self.assertIn("--expect-results", unsticks[0])
            self.assertIn("--expect-resumes", unsticks[0])

            # If Claude process now dies (EXITED(1)) before advancing results=1 -> A TURN THAT DIED fires once!
            self.state = "EXITED(1)"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("the worker is EXITED(1) on far after turn 1 was answered, and no turn has ended since", out)
            # Reported once, not repeated.
            self.assertEqual(self.once(), (0, ""))

    def test_claude_unread_input_supersedes_delivery(self) -> None:
        self.rows = [row("t42", kind="claude")]
        self.state = "IDLE"
        self.results = 1
        self.resumes = 0
        self.out["attach"] = "IDLE far/w1-42 success is_error=false turns=1 x | awaiting input\n"
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver("t42", "--turn", "1", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)
            self.unread = 1
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("is no longer settled with turn=ended background_tasks=0 unread=0", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_lease_lost_during_delivery_leaves_delivering_for_uncertain_recovery(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            rc, _, _ = self.deliver("--ready", "t42-1")
            self.assertEqual(rc, 0)
            self.rc["unstick"] = wavedrive.LEASE_LOST_STATUS
            rc, out = self.once()
            self.assertEqual(rc, 1)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "delivering")

            # After lease recovery, next driver marks uncertain rather than re-sending.
            self.rc.pop("unstick")
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("may have been sent before the driver stopped", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "uncertain")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_exited_claude_stream_with_unread_input_supersedes_delivery(self) -> None:
        self.rows = [row("t42", kind="claude")]
        self.state = "IDLE"
        self.results = 1
        self.resumes = 0
        self.out["attach"] = "IDLE far/w1-42 success is_error=false turns=1 x | awaiting input\n"
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver("t42", "--turn", "1", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)
            # Coordinator appended a manual message and Claude exited before producing a result:
            # session, resumes, and results are unchanged, but unread=1!
            self.state = "EXITED(1)"
            self.unread = 1
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("is no longer settled with turn=ended background_tasks=0 unread=0", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_board_refresh_and_registry_recheck_before_send_and_case_folding_ids(self) -> None:
        # 1. Case-insensitive ID allocation: t42-1 exists -> T42 gets T42-2 (no overwrite on APFS/HFS+).
        ddir = os.path.join(self.wavedir, "deliveries")
        os.makedirs(ddir, exist_ok=True)
        open(os.path.join(ddir, "t42-1.json"), "w").close()
        self.assertEqual(wavedeliver._next_id(ddir, "T42"), "T42-2")  # pyright: ignore[reportPrivateUsage]
        os.remove(os.path.join(ddir, "t42-1.json"))

        # 2. Board dropped between Driver.round()'s initial read and pre-send refresh -> superseded, not sent.
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            rc, _, _ = self.deliver("--ready", "t42-1")
            self.assertEqual(rc, 0)
            board_reads = 0

            def changing_board(_cfg: Any, _wave: str) -> dict[str, Any]:
                nonlocal board_reads
                board_reads += 1
                if board_reads == 1:
                    return {"tasks": self.rows}
                return {"tasks": [row("t42", state="dropped")]}

            with mock.patch.object(wavedrive, "board_document", side_effect=changing_board):
                rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("is no longer a live CLI worker on the board", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_wave_turn_reconciles_delivery_for_dropped_task_and_recovers_answered_journal(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            # Drop t42 on the board; `wave turn` must supersede its pending delivery rather than refusing early.
            self.rows = [row("t42", state="dropped")]
            rc, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
            self.assertEqual(rc, 0, out)
            self.assertIn(f"DRIVE ATTENTION t42 deliver session={self.session}: deferred delivery t42-1 superseded:", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")

            # Interrupted success journal: drive.jsonl has answered for t42-2 while JSON is still `delivering`.
            self.rows = [row("t42")]
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            p2 = os.path.join(self.wavedir, "deliveries", "t42-2.json")
            rec2 = self.load_delivery("t42-2")
            rec2["status"] = "delivering"
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(rec2, f)
            wavedrive.append_line(
                os.path.join(self.wavedir, "logs", "drive.jsonl"),
                {"at": "2026-11-30T04:00:00Z", "task": "t42", "worker": "w1-42", "session": self.session,
                 "turn": wavedrive.DELIVER, "kind": "deliver", "status": "answered", "note": "delivered t42-2",
                 "delivery_id": "t42-2", "basis_turn": 0, "file": rec2["message"]},
            )
            rc, out = self.once()
            self.assertEqual((rc, out), (0, ""))
            self.assertEqual(self.load_delivery("t42-2")["status"], "delivered")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_registry_is_refreshed_between_two_deliveries_in_one_tick(self) -> None:
        self.rows = [row("t41", worker="w1-41"), row("t42", worker="w1-42")]
        self.registry.append(exec_record("req-t42", state="launching", worker="w1-42", box="rog-nv-linux", requested_revision=SHA_A))
        with self.world():
            self.message = "NEEDS_DESIGN waiting\n"
            reg_reads = 0

            def multi_exec(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
                nonlocal reg_reads
                tool, args = os.path.basename(argv[0]), list(argv[1:])
                if args[:1] == ["--lease-status"]:
                    args = args[1:]
                if tool != "bg-run.sh" and args[:1] == ["status"]:
                    wname = args[2]
                    return 0, f"EXITED(0) far/{wname} kind=codex session={self.session} stream: 9 events, 3s quiet, last=x | head=abc | resumes=0 stderr=0B\n", ""
                if tool != "bg-run.sh" and args[:2] == ["execution", "list"]:
                    reg_reads += 1
                    # On the 2nd read in the tick (for t42, after t41 stayed pending without calling unstick),
                    # req-t42 has been rebound to SHA_B!
                    if reg_reads == 4:
                        self.registry[-1]["rebound_revision"] = SHA_B
                return self.execute(argv, timeout)

            with mock.patch.object(wavedrive, "execute", side_effect=multi_exec):
                rc, out = self.once()
                self.assertEqual(rc, 0, out)
                # Read 1: enqueue t41 with registry-backed condition (blocker-1 stays running -> t41 stays pending).
                rc, out, err = self.deliver("t41", "--turn", "0", "--message", self.msg_path, "--after-execution", "blocker-1")
                self.assertEqual(rc, 0, out + err)
                # Read 2: enqueue t42 with --when-ready + --for-request req-t42=SHA_A.
                rc, out, err = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready", "--for-request", f"req-t42={SHA_A}")
                self.assertEqual(rc, 0, out + err)
                rc, _, _ = self.deliver("--ready", "t42-1")
                self.assertEqual(rc, 0)

                # Tick: Read 3 is for t41 (stays pending, no unstick); Read 4 is fresh for t42 (sees rebind -> superseded!).
                rc, out = self.once()
                self.assertEqual(rc, 0, out)
                self.assertEqual(reg_reads, 4, "each candidate must read the registry afresh")
                self.assertEqual(self.load_delivery("t41-1")["status"], "pending")
                self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
                self.assertIn("bound commit changed", out)
                self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_open_claude_review_holds_ready_delivery_until_review_supersedes(self) -> None:
        self.rows = [row("t42", kind="claude")]
        self.state = "IDLE"
        self.results = 0
        self.resumes = 0
        self.out["attach"] = "IDLE far/w1-42 success is_error=false turns=1 x | awaiting input\n"
        self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
        with self.world():
            # Turn 0 requests a review -> reviewing (OPEN_REVIEW).
            self.message = f"PR ready.\n\nREVIEW_REQUEST 7 {SHA_A}\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("review reviewing", out)

            # Claude self-wakes and finishes turn 1 while review on turn 0 still runs (REVIEW OUTRUN -> turn 1 attention).
            self.results = 1
            self.message = "Self-woke while review runs.\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("ended while the review turn 0 asked for still runs", out)

            # Enqueue refuses while turn 0 review is still open.
            rc, out, _ = self.deliver("t42", "--turn", "1", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("earlier review or peer plan relay on turn 0", out)

            # Even if a ready delivery record for turn 1 exists on disk, the driver MUST hold it while review runs.
            ddir = os.path.join(self.wavedir, "deliveries")
            os.makedirs(ddir, exist_ok=True)
            snap = os.path.join(ddir, "t42-1.message.md")
            with open(self.msg_path, "rb") as src, open(snap, "wb") as dst:
                raw = src.read()
                dst.write(raw)
            import hashlib
            ledger_len = len(self.ledger())
            rec: dict[str, Any] = {
                "version": 1, "id": "t42-1", "wave": "wv", "task": "t42", "status": "pending",
                "created_at": "2026-11-30T04:00:00Z", "message": snap,
                "message_sha256": hashlib.sha256(raw).hexdigest(),
                "basis": {"worker": "w1-42", "box": "far", "kind": "claude", "count": "results",
                          "session": self.session, "turn": 1, "resumes": 0, "ledger_count": ledger_len, "requests": {}},
                "conditions": {"after_execution": [], "after_task": [], "when_no_measurement": [], "when_ready": True},
            }
            with open(os.path.join(ddir, "t42-1.json"), "w", encoding="utf-8") as f:
                json.dump(rec, f)
            open(os.path.join(ddir, "t42-1.ready"), "w").close()

            rc, out = self.once()
            self.assertEqual((rc, out), (0, ""))
            self.assertEqual(self.load_delivery("t42-1")["status"], "pending")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

            # Once the review finishes, Driver.tick collects and resumes Claude -> delivery t42-1 is superseded!
            os.makedirs(self.runs, exist_ok=True)
            rev_msg = os.path.join(self.wavedir, "reviews", "7-at-open-111111111111.message.md")
            os.makedirs(os.path.dirname(rev_msg), exist_ok=True)
            with open(rev_msg, "w", encoding="utf-8") as f:
                f.write("REVIEW_POSTED 7 " + SHA_A + "\n")
            with open(os.path.join(self.runs, "log"), "w", encoding="utf-8") as f:
                f.write(f"WAVE REVIEW t42: ok decision=merge comment=https://x/1 message={rev_msg}\n")
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=0\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("review answered", out)
            self.assertIn("deferred delivery t42-1 superseded:", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            unsticks = [c for c in self.calls if c[0] == "unstick"]
            self.assertEqual(len(unsticks), 1, "only the review's own resume may run")
            self.assertEqual(unsticks[0][unsticks[0].index("--message") + 1], rev_msg)

    def test_pre_enqueue_same_name_replacement_requires_explicit_session(self) -> None:
        with self.world():
            # Session A reaches attention on turn 0.
            self.session = "sess-A"
            self.park_at_attention("NEEDS_DESIGN from A\n")
            # Same-name replacement launches as Session B and reaches attention on turn 0 BEFORE enqueue!
            self.session = "sess-B"
            self.park_at_attention("NEEDS_DESIGN from B\n")

            # Bare --turn 0 is now ambiguous across sess-A and sess-B -> refused!
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("appears in multiple sessions (sess-A, sess-B)", out)

            # Naming the old session A refuses against live sess-B!
            rc, out, _ = self.deliver("t42", "--turn", "0", "--session", "sess-A", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("worker is in session sess-B, not --session sess-A", out)

            # Naming live session B explicitly succeeds and pins sess-B!
            rc, out, err = self.deliver("t42", "--turn", "0", "--session", "sess-B", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(self.load_delivery("t42-1")["basis"]["session"], "sess-B")

    def test_crash_between_tell_and_note_still_blocks_ambiguous_turn_after_replacement(self) -> None:
        """If the driver crashes after tell() and before note() on session A turn 0, replacing A with B
        leaves only B in drive.jsonl, but attention.jsonl holds A so bare --turn 0 must refuse."""
        with self.world():
            # Session A publishes attention via tell(), then crashes before note() writes drive.jsonl.
            self.session = "sess-A"
            self.message = "NEEDS_DESIGN from A\n"
            real_append = wavedrive.append_line

            def crash_on_ledger(path: str, record: dict[str, Any]) -> None:
                if path.endswith("drive.jsonl"):
                    raise KeyboardInterrupt("simulated crash between tell() and note()")
                real_append(path, record)

            with mock.patch.object(wavedrive, "append_line", side_effect=crash_on_ledger):
                with self.assertRaises(KeyboardInterrupt):
                    self.once()
            # Confirm drive.jsonl has no entry for sess-A while attention.jsonl published sess-A.
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))

            # Replacement session B reaches attention on turn 0 cleanly.
            self.session = "sess-B"
            self.park_at_attention("NEEDS_DESIGN from B\n")

            # Bare --turn 0 must refuse because attention.jsonl carries sess-A beside sess-B!
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("appears in multiple sessions (sess-A, sess-B)", out)

            # A's reply with --session sess-A refuses against live sess-B; --session sess-B succeeds.
            rc, out, _ = self.deliver("t42", "--turn", "0", "--session", "sess-A", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("worker is in session sess-B, not --session sess-A", out)
            rc, out, err = self.deliver("t42", "--turn", "0", "--session", "sess-B", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(self.load_delivery("t42-1")["basis"]["session"], "sess-B")

    def test_legacy_untagged_attention_filename_substring_requires_explicit_session(self) -> None:
        """An untagged legacy attention record whose filename contains '.<live session>.' as a substring
        (e.g. session 'sess-B.old' -> 't42.w1-42.sess-B.old.0.md') must never match replacement 'sess-B'."""
        with self.world():
            os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
            wavedrive.append_line(
                os.path.join(self.wavedir, "logs", "attention.jsonl"),
                {
                    "task": "t42",
                    "turn": 0,
                    "why": "legacy driver crashed after tell() before note()",
                    "file": os.path.join(self.wavedir, "turns", "t42.w1-42.sess-B.old.0.md"),
                },
            )
            self.session = "sess-B"
            self.park_at_attention("NEEDS_DESIGN from B\n")

            # Bare --turn 0 must refuse — never match ".sess-B." inside "t42.w1-42.sess-B.old.0.md".
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 1)
            self.assertIn("untagged attention record without a session field", out)

            # Explicit --session sess-B succeeds.
            rc, out, err = self.deliver("t42", "--turn", "0", "--session", "sess-B", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(self.load_delivery("t42-1")["basis"]["session"], "sess-B")

    def test_64_hex_bound_commit_queues_lists_and_delivers(self) -> None:
        self.registry.append(exec_record("req-sha256", state="launching", worker="w1-42", box="rog-nv-linux", requested_revision=SHA64_A))
        with self.world():
            self.park_at_attention()
            rc, out, err = self.deliver(
                "t42", "--turn", "0", "--message", self.msg_path,
                "--when-ready", "--for-request", f"req-sha256={SHA64_A}",
            )
            self.assertEqual(rc, 0, out + err)
            rc, out, err = self.deliver("--list")
            self.assertEqual(rc, 0, out + err)
            self.assertIn("WAVE DELIVER t42-1 task=t42 status=pending", out)
            rc, _, _ = self.deliver("--ready", "t42-1")
            self.assertEqual(rc, 0)
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 deliver: deliver answered: delivered t42-1", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "delivered")

            # Also verify a 64-hex rebind to SHA64_B supersedes without corrupting the record.
            self.resumes = 1
            self.park_at_attention()
            rc, out, err = self.deliver("t42", "--turn", "1", "--message", self.msg_path, "--when-ready", "--for-request", "req-sha256")
            self.assertEqual(rc, 0, out + err)
            self.registry[-1]["rebound_revision"] = SHA64_B
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("bound commit changed", out)
            self.assertEqual(self.load_delivery("t42-2")["status"], "superseded")

    def test_uncertain_recovery_survives_second_crash_without_becoming_failed(self) -> None:
        with self.world():
            self.park_at_attention()
            rc, out, _ = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-ready")
            self.assertEqual(rc, 0, out)
            p1 = os.path.join(self.wavedir, "deliveries", "t42-1.json")
            rec1 = self.load_delivery("t42-1")
            rec1["status"] = "delivering"
            with open(p1, "w", encoding="utf-8") as f:
                json.dump(rec1, f)
            # Simulate a driver crash AFTER writing the recovery attention line with delivery_status="uncertain"
            # and BEFORE flipping t42-1.json from "delivering" to "uncertain".
            wavedrive.append_line(
                os.path.join(self.wavedir, "logs", "drive.jsonl"),
                {"at": "2026-11-30T04:00:00Z", "task": "t42", "worker": "w1-42", "session": self.session,
                 "turn": wavedrive.DELIVER, "kind": "deliver", "status": "attention",
                 "note": "deferred delivery t42-1 may have been sent before the driver stopped",
                 "delivery_id": "t42-1", "delivery_status": "uncertain", "basis_turn": 0, "file": rec1["message"]},
            )
            rc, out = self.once()
            self.assertEqual((rc, out), (0, ""), "recovery must not emit a duplicate attention line")
            self.assertEqual(self.load_delivery("t42-1")["status"], "uncertain")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls))

    def test_farside_unstick_rechecks_claude_wakeup_at_append_boundary(self) -> None:
        """Directly exercise real Bash 3.2 farside.UNSTICK when Claude wakes IDLE -> RUNNING before append."""
        state_dir = os.path.join(self.dir, "far-state")
        wdir = os.path.join(state_dir, "workers", "wk-cl")
        os.makedirs(os.path.join(state_dir, "incoming"), exist_ok=True)
        os.makedirs(wdir, exist_ok=True)
        cwd = os.path.join(self.dir, "wt")
        os.makedirs(cwd, exist_ok=True)
        with open(os.path.join(wdir, "meta"), "w", encoding="utf-8") as f:
            f.write(f"kind=claude\ncwd={cwd}\nsession=sid-cl\nresumes=0\nchannel=stream-json\nproc_offset=0\ninput_from=1\n")
        with open(os.path.join(wdir, "stream.jsonl"), "w", encoding="utf-8") as f:
            f.write('{"type":"result","uuid":"r1"}\n')
        with open(os.path.join(wdir, "input.jsonl"), "w", encoding="utf-8") as f:
            f.write("")
        staged = os.path.join(state_dir, "incoming", "wk-cl-1234.md")
        with open(staged, "w", encoding="utf-8") as f:
            f.write("deferred reply\n")
        counter_file = os.path.join(self.dir, "state-calls")
        with open(counter_file, "w", encoding="utf-8") as f:
            f.write("0\n")

        stub_prelude = f"""set -uo pipefail
BOX=far
STATE={state_dir!r}
WORKERS={os.path.join(state_dir, 'workers')!r}
meta_get() {{ sed -n "s/^$2=//p" "$1/meta" | head -n1; }}
meta_num() {{ local v; v=$(meta_get "$1" "$2"); case "$v" in ''|*[!0-9]*) printf '%s' "${{3:-0}}" ;; *) printf '%s' "$v" ;; esac; }}
session_of() {{ meta_get "$1" session; }}
take_lock() {{ return 0; }}
release_lock() {{ return 0; }}
alive() {{ return 0; }}
is_stream() {{ return 0; }}
feeder_of() {{ echo 99999; return 0; }}
user_line() {{ printf '{{"type":"user","uuid":"%s"}}' "$2"; }}
state_of() {{
  local n
  n=$(cat {counter_file!r})
  n=$((n + 1))
  echo "$n" > {counter_file!r}
  if [ "$n" -eq 1 ]; then echo IDLE; else echo RUNNING; fi
}}
turn_state() {{
  local n
  n=$(cat {counter_file!r})
  if [ "$n" -le 1 ]; then echo "ended 0 1"; else echo "working 0 0"; fi
}}
"""
        done = subprocess.run(
            ["/bin/bash", "-s", "--", *words(farside.UNSTICK_ARGS, name="wk-cl", kill="0", stamp="1234", mid="mid-1", dwait="5", given="0",
                                              exp_sid="sid-cl", exp_res="0", exp_cnt="1")],
            input=stub_prelude + NAMED_ARGS + farside.UNSTICK,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("UNSTICK REFUSED far/wk-cl: worker state moved past expected basis (state=RUNNING turn=working", done.stdout)
        self.assertIn("nothing was sent", done.stdout)
        with open(os.path.join(wdir, "input.jsonl"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "", "nothing may be appended to input.jsonl after append-boundary refusal")
        self.assertFalse(os.path.exists(os.path.join(wdir, "messages", "1234.md")), "placed message must be removed on append-boundary refusal")


if __name__ == "__main__":
    unittest.main()

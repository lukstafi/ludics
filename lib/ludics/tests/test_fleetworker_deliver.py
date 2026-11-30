"""Unit tests for ``wave deliver`` and ``wavedrive`` deferred delivery (ludics#1410)."""

import contextlib
import dataclasses
import json
import os
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from ludics.fleetworker import wave, wavedeliver, wavedrive
from ludics.tests.test_fleetworker_wave import DriveCase, captured, row

SHA_A = "1" * 40
SHA_B = "2" * 40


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
            self.assertIn("DRIVE ATTENTION t42 turn 1: no marker this driver answers; the last line starts 'EXECUTION_REBIND'", out)
            self.assertIn("DRIVE ATTENTION t42 deliver: deferred delivery t42-1 superseded:", out)
            self.assertIn("EXECUTION_REBIND", out)
            self.assertEqual(self.load_delivery("t42-1")["status"], "superseded")
            self.assertFalse(any(c[0] == "unstick" for c in self.calls), "stale message must never reach unstick")

            # Heartbeat renders turn=-2 as `deliver`, not `turn -2`.
            open(os.path.join(self.wavedir, "logs", "drive.lock"), "a").close()
            _, att = wave.driver_lines(wave.load_wave(self.path, "heartbeat"), consume=True)
            self.assertTrue(any(line.startswith("HEARTBEAT attention t42 deliver: deferred delivery t42-1 superseded:") for line in att), att)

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
            self.assertIn("DRIVE ATTENTION t42 deliver: deferred delivery t42-1 superseded:", out)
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
            self.assertIn("DRIVE ATTENTION t42 deliver: deferred delivery t42-1 superseded:", out)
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
        with self.world():
            # Park both workers at attention turn 0.
            self.message = "NEEDS_DESIGN waiting\n"
            def multi_status(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
                tool, args = os.path.basename(argv[0]), list(argv[1:])
                if args[:1] == ["--lease-status"]:
                    args = args[1:]
                if tool != "bg-run.sh" and args[:1] == ["status"]:
                    wname = args[2]
                    return 0, f"EXITED(0) far/{wname} kind=codex session={self.session} stream: 9 events, 3s quiet, last=x | head=abc | resumes=0 stderr=0B\n", ""
                if tool != "bg-run.sh" and args[:1] == ["unstick"] and args[2] == "w1-41":
                    # Simulate a measurement opening on rog-nv-linux while t41's unstick runs!
                    self.registry.append(exec_record("meas-late", state="running", kind="measurement", box="rog-nv-linux", worker="w1-99"))
                return self.execute(argv, timeout)

            with mock.patch.object(wavedrive, "execute", side_effect=multi_status):
                rc, out = self.once()
                self.assertEqual(rc, 0, out)
                rc, out, err = self.deliver("t41", "--turn", "0", "--message", self.msg_path, "--when-ready")
                self.assertEqual(rc, 0, out + err)
                rc, out, err = self.deliver("t42", "--turn", "0", "--message", self.msg_path, "--when-no-measurement", "rog-nv-linux")
                self.assertEqual(rc, 0, out + err)
                rc, _, _ = self.deliver("--ready", "t41-1")
                self.assertEqual(rc, 0)

                rc, out = self.once()
                self.assertEqual(rc, 0, out)
                self.assertIn("delivered t41-1", out)
                self.assertEqual(self.load_delivery("t41-1")["status"], "delivered")
                self.assertEqual(self.load_delivery("t42-1")["status"], "pending", "t42-1 must see measurement opened during t41-1 unstick")


if __name__ == "__main__":
    unittest.main()

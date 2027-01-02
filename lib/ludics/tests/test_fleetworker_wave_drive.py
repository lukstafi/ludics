"""Driver turns, assignments, review, handback and paired planning."""

import fcntl
import glob
import io
import itertools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any
from unittest import mock

from ludics.fleetworker import assign, execution, farside, gate, tally, wave, wavedrive, wavelaunch, wavereview
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.transport import Done
from ludics.peerplan import plan
from ludics.tests.fake import Answer, FakeTool, When
from ludics.tests.test_fleetworker_assign import check_real_steps_refused
from ludics.tests.test_fleetworker_execution import bg_conclude, bg_text, run_record
from ludics.tests.test_fleetworker_registry import registry_call, request
from ludics.tests.wave_harness import (
    A, B, C, DriveCase, MIXED, NO_SCOPE, REVIEW_TEXT, SCRIPT, captured, git, row, wave_data,
)
from ludics.tests.wave_harness import setUpModule as setUpModule


REAL_EXECUTE = wavedrive.execute


class Execute(unittest.TestCase):
    """The driver's one way to run a command, on real processes."""

    def test_a_commands_stderr_is_passed_on_while_it_runs_and_kept(self) -> None:
        """ludics#2032: the child ends only once its first line was passed on, so a driver that waits for its end fails."""
        with tempfile.TemporaryDirectory() as scratch:
            seen = os.path.join(scratch, "seen")

            class Relay(io.StringIO):
                def write(self, text: str, /) -> int:
                    if "HOLD" in text:
                        open(seen, "w").close()
                    return super().write(text)

            script = ('echo "ASSIGN INPUTS HOLD a" >&2; n=0; while [ ! -e "$1" ]; do n=$((n + 1)); [ "$n" -lt 100 ] || exit 9;'
                      ' sleep 0.1; done; echo answer; printf "last \\377" >&2; exit 3')
            with mock.patch.object(sys, "stderr", Relay()) as relayed:
                got = wavedrive.execute(["sh", "-c", script, "sh", seen])
        self.assertEqual(got, (3, "answer\n", "ASSIGN INPUTS HOLD a\nlast \ufffd"))
        self.assertEqual(relayed.getvalue(), got[2])

    def test_the_no_record_line_is_kept_for_the_driver_and_not_passed_on(self) -> None:
        with mock.patch.object(sys, "stderr", io.StringIO()) as relayed:
            got = wavedrive.execute(["sh", "-c", 'printf "%s\\n" one "$1" two >&2', "sh", execution.NO_RECORD])
        self.assertEqual((got[2], relayed.getvalue()), (f"one\n{execution.NO_RECORD}\ntwo\n", "one\ntwo\n"))

    def test_a_large_stdout_and_a_command_that_does_not_start(self) -> None:
        rc, out, err = wavedrive.execute(["sh", "-c", "head -c 300000 /dev/zero | tr '\\0' x"])
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue(out == "x" * 300000, f"{len(out)} characters: {out[:40]!r}")
        self.assertEqual(wavedrive.execute(["/nonexistent/verb"]), (127, "", "/nonexistent/verb: No such file or directory\n"))

    def test_a_timeout_ends_the_read_even_with_the_pipe_held_open(self) -> None:
        """The grandchild keeps the stderr pipe past the killed child, and a steady writer never lets a read wait."""
        for what, script in (("held", 'sleep 20 & echo $! >"$1"; echo started >&2; wait'), ("exited", 'sleep 20 & echo $! >"$1"'),
                             ("steady", "while :; do echo x >&2; done")):
            with (self.subTest(what), tempfile.TemporaryDirectory() as scratch, mock.patch.object(sys, "stderr", io.StringIO())):
                left, started = os.path.join(scratch, "pid"), time.monotonic()
                got = wavedrive.execute(["sh", "-c", script, "sh", left], 1)
                took = time.monotonic() - started
                if what != "steady":
                    with open(left) as f:
                        os.kill(int(f.read()), signal.SIGKILL)
                self.assertEqual(got, (124, "", "sh: no answer in 1s\n"))
                self.assertLess(took, 10)


ASKED = ["--asked", "1970-01-01T00:16:37Z"]  # the harness's clock, 1000, less its status line's 3s quiet


class Drive(DriveCase):
    """wave drive: each returned turn answered once, by its marker, and everything else handed up."""

    def test_t1357_a_quoted_request_is_not_forwarded_with_the_real_request(self) -> None:
        self.message = ("EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
                        "\n```json\nEXECUTION_REQUEST\n{\"example\":true}\nEND_EXECUTION_REQUEST\n```\n")
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with self.world():
            self.assertIn("request answered", self.once()[1])
        call = next(c for c in self.calls if c[:2] == ["execution", "assign"])
        with open(call[3], encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST")
        with open(os.path.join(self.wavedir, "msgs", "t42.w1-42.0199-a.0.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), self.message)

    def test_t1357_assign_preserves_invalid_payload_and_names_its_recovery_input(self) -> None:
        from ludics.fleetworker.assign import read_blocks

        self.message = ("EXECUTION_REQUEST\n{}\n> invalid JSON\nEND_EXECUTION_REQUEST\n"
                        "\n```json\nEXECUTION_REQUEST\n{\"example\":true}\nEND_EXECUTION_REQUEST\n```\n")
        self.rc["execution assign"] = 2
        with self.world():
            _, out = self.once()
        call = next(c for c in self.calls if c[:2] == ["execution", "assign"])
        with open(call[3], encoding="utf-8") as f:
            staged = f.read()
        self.assertEqual(read_blocks(staged), "block 1 is not one JSON object")
        self.assertNotIn("example", staged)
        self.assertIn(f"({call[3]})", out)

    def test_t1357_a_gemini_markerless_final_gets_one_reprompt_across_restarts(self) -> None:
        self.rows = [row("t42", kind="gemini")]
        self.message = "Implementation and tests are complete."
        with self.world():
            self.assertIn("reprompt answered", self.once()[1])
            sent = next(c for c in self.calls if c[0] == "unstick")
            with open(sent[-1], encoding="utf-8") as f:
                prompt = f.read()
            self.assertIn("resend the same final message with its handoff marker on the first line", prompt)
            self.assertIn("If your final is a question for the coordinator, resend the question as written.", prompt)
            for marker in ("WINDOWS_WITNESS_REQUEST", "EXECUTION_REQUEST", "EXECUTION_RESULT", "REVIEW_REQUEST", "CONFIRM_REQUEST", "HANDBACK"):
                self.assertIn(marker, prompt)
            self.assertEqual(self.ledger(), [(0, "reprompt", "reprompting"), (0, "reprompt", "answered")])
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.resumes += 1
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: no marker this driver answers", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])
            self.assertEqual(len(self.attention()), 1)
            self.assertEqual((self.once()[1], self.calls), ("", []))

    def test_an_attention_line_names_the_workers_session_when_it_has_one(self) -> None:
        """ludics#1452: the line carries what `wave deliver --session` takes, beside the task and turn."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        out = captured(lambda: driver.tell(wavedrive.Worker("t42", "w1-42", "far", {}, session="0199-b"), 1, "why", "/m/f.md"))[1]
        self.assertEqual(out, "DRIVE ATTENTION t42 turn 1 session=0199-b: why (/m/f.md)\n")
        out = captured(lambda: driver.tell(wavedrive.Worker("t42", "w1-42", "far", {}, session="0199-b"), wavedrive.DELIVER, "why"))[1]
        self.assertEqual(out, "DRIVE ATTENTION t42 deliver session=0199-b: why\n")
        out = captured(lambda: driver.tell(wavedrive.Worker("t50", "", "", {}), wavedrive.LAUNCH, "t50 is due"))[1]
        self.assertEqual(out, "DRIVE ATTENTION t50 launch: t50 is due\n", "a worker with no session prints none")

    def test_t1357_an_interrupted_reprompt_is_never_sent_again(self) -> None:
        self.rows = [row("t42", kind="gemini")]
        self.message = "The checks are green."
        self.rc["unstick"] = 6
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 1)
            self.assertIn("coordinator lease lost (unstick exit 6)", out)
            self.assertEqual(self.ledger(), [(0, "reprompt", "reprompting")])
            self.rc["unstick"] = 0
            self.assertIn("the re-prompt may have been sent before the driver stopped", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])

    def test_t1357_a_gemini_plan_escalation_goes_straight_to_attention(self) -> None:
        self.rows = [row("t42", kind="gemini")]
        self.message = "PLAN_ESCALATION\nWhich approach should I take?\nA or B."
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])

    def test_a_returned_turn_is_answered_in_the_tick_with_no_gate_verdict(self) -> None:
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
        with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
            json.dump({"capacity": {"far": 2}, "tasks": [
                {"task": "t50", "profile": "sol", "host": "far"}]}, f)
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with (mock.patch.object(gate, "base_read", return_value=gate.Read(1, pending=True)),
              mock.patch.object(gate, "anchor_gate", return_value=0)):
            self.rc["gate"] = gate.cmd_gate(self.cfg, ["--target-repo", "o/staging", "--no-wait"])
        self.out["gate stderr"] = "BASE REFUSED: NO VERDICT YET\n"
        for directory in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, directory), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            first = captured(lambda: driver.round())[1]
            self.assertEqual(self.ledger(), [(0, "request", "answered")], "answered in the first pending tick")
            self.assertNotIn("DRIVE ATTENTION", first)
            self.assertEqual((driver.gate_next, driver.gate_refusal), (0, ""))
            self.clock += 1
            self.out["gate stderr"] = "BASE REFUSED: NO VERDICT for another tip\n"
            second = captured(lambda: driver.round())[1]
            self.assertNotIn("DRIVE ATTENTION", second)
            self.assertEqual((driver.gate_next, driver.gate_refusal), (0, ""))
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 2, "pending is read next tick, not after RETRY")
        self.assertEqual(self.attention(), [])
        self.assertEqual(self.ledger(), [(0, "request", "answered")])
        gate_call = next(c for c in self.calls if c[0] == "gate")
        self.assertIn("--no-wait", gate_call, "the tick must never enter the base polling wait")
        self.assertFalse(any(c[:2] == ["wave", "prep"] for c in self.calls))

    def test_an_assign_call_with_no_fake_never_reaches_the_real_step_or_unstick(self) -> None:
        check_real_steps_refused(self)

    def test_a_long_windows_request_is_attention_on_the_first_tick_naming_the_workers(self) -> None:
        """ludics#1715's first case: assign's own answer, through the driver."""
        self.message = "EXECUTION_REQUEST\n" + json.dumps({
            "request_id": "wv-t42-m-1", "execution_host": "far", "kind": "measurement", "requested_revision": A,
            "purpose": "the table", "command": "bench", "deadline": 18000}) + "\nEND_EXECUTION_REQUEST\n"
        asked, base = os.path.join(self.dir, "asked.txt"), os.path.join(self.dir, "base.json")
        with open(asked, "w") as f:
            f.write(self.message)
        with open(base, "w") as f:
            json.dump({"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far", "repository": "o/staging"}, f)
        standing = [{"request_id": f"wv-{w}-iterate", "state": "launching", "request": {
            "wave": "wv", "worker": w, "transport": "cli", "execution_host": "far", "standing": True}} for w in ("w1-42", "w1-7", "w1-8")]
        step, sent = mock.Mock(return_value=assign.StepResult(0, "{}")), mock.Mock(return_value=Done(0, ""))
        with mock.patch.object(execution, "listing", return_value=Done(0, json.dumps(standing))):
            rc, out, err = captured(lambda: assign.cmd_assign(self.cfg, [
                base, asked, "--wave", self.path, "--message", os.path.join(self.dir, "m.md"), "--unstick", "far", "w1-42"],
                call=step, resend=sent, reach=mock.Mock(return_value=("up", ""))))
        step.assert_not_called()
        self.assertEqual((rc, out), (5, ""), err)
        self.rc["execution assign"], self.out["execution assign stderr"] = rc, err
        with self.world():
            self.once()
            [said] = self.attention()
            self.assertIn("wv-t42-m-1: its measurement window on far, deadline 18000s", said)
            self.assertIn("w1-7 of wv (wv-w1-7-iterate), w1-8 of wv (wv-w1-8-iterate)", said)
            self.assertEqual(self.ledger(), [(0, "request", "attention")], "no retry is spent on it")
            [call] = [c for c in self.calls if c[:2] == ["execution", "assign"]]
            self.assertNotIn("--allow-suspend", call)

    def test_windows_witness_goes_to_coordinator_on_first_tick_without_assignment(self) -> None:
        self.message = 'WINDOWS_WITNESS_REQUEST\n{"request_id":"win-1"}\nEND_WINDOWS_WITNESS_REQUEST\n'
        self.rc["execution assign"] = 1
        with self.world():
            self.assertIn("Windows witness needs the coordinator; no execution assign attempted", self.once()[1])
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])
            self.assertEqual(self.ledger(), [(0, "windows", "attention")])
            self.clock += wavedrive.RETRY * 7
            self.assertEqual((self.once()[1], self.calls), ("", []))
        with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.md") as f:
            self.assertEqual(f.read(), self.message)
        self.assertEqual(len(self.attention()), 1)
        for other in ("EXECUTION_REQUEST", "EXECUTION_RESULT {}", f"REVIEW_REQUEST 7 {A}", "HANDBACK"):
            message = other + "\n" + self.message if other == "HANDBACK" else self.message + other
            self.assertEqual(wavedrive.classify(message).kind, "other", other)

    def test_a_request_is_assigned_and_resumed_in_one_call_and_never_twice(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            msg = f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.md"
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"],
                                          ["execution", "assign", f"{self.wavedir}/reserve/t42-base.json", msg, "--wave", self.path, "--message",
                                           f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md", "--unstick", "far", "w1-42",
                                           "--status", f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assign-status.json", "--queue"]])
            with open(msg) as f:
                self.assertEqual(f.read(), self.message)
            self.assertIn("DRIVE t42 turn 0: request answered: assigned and resumed", out)
            self.assertEqual((self.once()[0], self.calls), (0, []), "a final turn is not read again")
            self.state = "RUNNING"
            self.resumes = 1
            self.assertEqual((self.once()[0], self.calls), (0, []), "a running worker is left alone")
            self.state = "EXITED(0)"
            self.assertEqual((self.once()[0], [c[0] for c in self.calls]), (0, ["log", "execution"]), "the next turn is a new turn")
        self.assertEqual(self.ledger(), [(0, "request", "answered"), (1, "request", "answered")])

    def test_a_worker_launched_in_a_tasks_place_does_not_inherit_its_predecessors_turns(self) -> None:
        self.message = "NEEDS_DESIGN x\n"
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.session = "0199-b"  # launch --replace: the same name, a new session, counting from 0 again
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1], "the replacement's turn 0 is its own")
            self.rows = [row("t42", worker="w1-42b")]  # a finisher under another name, its session reused by chance
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
            # A confirm the predecessor was answered at turn 0 is another turn than the replacement's turn 0: asked later.
            self.rows, self.session, self.message = [row("t42")], "0199-c", f"CONFIRM_REQUEST 7 {A}\n"
            self.once()
            self.assertEqual(self.calls[1][-2:], ASKED)
            self.review_log("findings", "confirm")
            self.assertIn("confirm answered", self.once()[1])
            self.session, self.clock = "0199-d", self.clock + 60
            self.once()
            self.assertEqual(self.calls[1][-2:], ["--asked", "1970-01-01T00:17:37Z"], "the replacement's own request")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            self.assertEqual([(e["worker"], e["session"], e["turn"]) for e in map(json.loads, f)][:3],
                             [("w1-42", "0199-a", 0), ("w1-42", "0199-b", 0), ("w1-42b", "0199-b", 0)])

    def test_an_assignment_that_mixes_an_earlier_dispatch_with_a_new_one_is_handed_up(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED b\n"
        self.out["execution assign stderr"] = ("ASSIGN ALREADY a: the registry holds it launching; an earlier call dispatched it\n"
                                               "ASSIGN ASSIGNED b correctness far abc\n")
        with self.world():
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the worker was resumed with part of its assignments", out)
            self.assertIn("an earlier call had dispatched a and its message is not in this one", out)
        self.assertEqual(self.ledger(), [(0, "request", "attention")])

    def test_a_workers_own_words_are_never_a_lease_refusal(self) -> None:
        refusal = "EXECUTION REFUSED fleet: coordinator lease held by session-other -- not you (adopted since your gate?)"
        self.message = f"NEEDS_DESIGN my unstick printed:\n{refusal}\n"
        self.out["attach"] = f"DONE far/w1-42 exit=0 turn.completed | {refusal}\n"
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: no marker this driver answers", out)
            # Quoted words remain diagnostic even on a failed call.
            self.resumes, self.message = 1, f"REVIEW_REQUEST 7 {A}\n"
            self.out = {"execution assign": f"quoted: {refusal}\n"}
            self.assertEqual(self.once()[0], 0)
            # assign's stdout is the assignment message, built from the worker's request: its words too.
            self.resumes, self.message = 2, "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
            self.rc["execution assign"], self.out["execution assign"] = 1, f"EXECUTION_ASSIGNED x\ncommand: echo '{refusal}'\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("refused some of the turn's blocks", out)

    def test_assigns_lost_lease_is_its_status_and_never_its_words(self) -> None:
        """ludics#1234: assign's stderr relays its steps' lines, so the driver stops on its LEASE_LOST_STATUS
        alone: a failure whose diagnostic carries the refusal's words is a refusal, and a reworded refusal
        under that status still stops it."""
        refusal = "EXECUTION REFUSED fleet: coordinator lease held by session-other -- not you (adopted since your gate?)"
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        with self.world():
            for turn, rc in enumerate((1, 4, 5)):
                self.resumes, self.rc["execution assign"] = turn, rc
                self.out = {"execution assign stderr": f"step said: {refusal}\n{refusal}\nASSIGN REFUSED a: the run exited 1 (above)\n"}
                got, out = self.once()
                with self.subTest(rc=rc):
                    self.assertEqual(got, 0, out)
                    self.assertNotIn("DRIVE STOPPED", out)
                    self.assertIn("request retry: execution assign refused a block" if rc == 1 else f"DRIVE ATTENTION t42 turn {turn} session={self.session}:", out)
            self.resumes, self.rc["execution assign"] = 3, wavedrive.LEASE_LOST_STATUS
            self.out = {"execution assign stderr": "the anchor says this coordinator no longer leads the fleet\n"}
            self.assign_status = {"lease_lost": "the run of a"}
            got, out = self.once()
            self.assertEqual(got, 1, out)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost (execution assign exit 6: the lease refused the run of a)", out)
            # No readable status: the exit alone still stops it.
            self.assign_status = None
            got, out = self.once()
            self.assertEqual(got, 1, out)
            self.assertIn("(execution assign exit 6: the lease refused one of its calls)", out)

    def test_the_coordinator_is_told_before_a_turn_is_made_final(self) -> None:
        self.message = "NEEDS_DESIGN x\n"
        real = wavedrive.append_line
        died: list[str] = []

        def dying(path: str, record: dict[str, Any]) -> None:
            if path.endswith("drive.jsonl") and not died:
                died.append(path)
                raise KeyboardInterrupt  # the driver is killed between the notification and the ledger line
            real(path, record)

        with self.world(), mock.patch.object(wavedrive, "append_line", side_effect=dying):
            with self.assertRaises(KeyboardInterrupt):
                self.once()
            self.assertEqual(len(self.attention()), 1, "the notification is written first")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1], "the restart reads the turn again and tells again")
            self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual((len(self.attention()), self.ledger()), (2, [(0, "turn", "attention")]))

    def test_a_ledger_line_cut_short_never_swallows_the_record_after_it(self) -> None:
        self.message = "NEEDS_DESIGN x\n"
        os.makedirs(os.path.join(self.wavedir, "logs"))
        for name in ("drive.jsonl", "attention.jsonl"):
            with open(os.path.join(self.wavedir, "logs", name), "w") as f:
                f.write('{"task": "t1", "turn": 0, "status": "answered"}\n{"task": "t42", "tu')  # killed mid-line
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 0", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []), "the record written after the torn line is read back")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            lines = f.read().split("\n")
        self.assertEqual((lines[1], json.loads(lines[2])["status"], lines[3]), ('{"task": "t42", "tu', "attention", ""))
        self.assertEqual(self.attention(), ["no marker this driver answers; the last line starts 'NEEDS_DESIGN'"])

    def test_a_replacement_is_never_resumed_with_its_predecessors_saved_assignment(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        os.makedirs(os.path.join(self.wavedir, "msgs"))
        with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md", "w") as f:
            f.write("EXECUTION_ASSIGNED old-request\n")
        self.session = "0199-b"  # the task's worker was replaced; its turn 0 asks for something else
        with self.world():
            out = self.once()[1]  # assign: exit 0, nothing printed (dispatched earlier, no message saved for THIS turn)
            self.assertNotIn("unstick", [c[0] for c in self.calls])
            self.assertIn("no assignment message was saved", out)

    def test_only_a_turn_that_completed_is_read_and_never_the_turn_before_it(self) -> None:
        """log --last-result skips a turn that never completed and prints the one before: a resumed
        worker that died at startup must not be answered with its previous handoff again."""
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.rc["attach"], self.out["attach"] = 1, "FAILED far/w1-42 exit=137 no terminal event in the stream killed\n"
            out = self.once()[1]
            self.assertEqual(self.calls, [], "neither the message is read nor anything answered")
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the turn did not complete: FAILED far/w1-42 exit=137 no terminal event", out)
            self.assertEqual(self.attach_waits, [wavedrive.ATTACH_WAIT], "attach is bounded: a worker running again is next tick's")
            self.resumes = 1
            for rc in (4, 124):
                self.rc["attach"] = rc
                self.assertEqual((self.once()[1], self.calls), ("", []), rc)
            self.rc["attach"], self.out["attach"] = 3, "VANISHED far/w1-42: no exit record\n"
            self.assertIn("the turn did not complete: VANISHED far/w1-42", self.once()[1])
            self.resumes, self.rc, self.out = 2, {}, {}
            self.assertEqual([c[0] for c in (self.once(), self.calls)[1]], ["log", "bg-run.sh"], "a DONE turn is read and answered")
        self.assertEqual([e[:2] for e in self.ledger()], [(0, "turn"), (1, "turn"), (2, "review")])

    def test_an_assignment_dispatched_earlier_and_never_resumed_is_resumed_with_its_saved_message(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        saved = f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md"
        with self.world():
            # assign exits 0 and prints nothing: every block ALREADY, its unstick skipped.
            out = self.once()[1]
            self.assertIn("every block was dispatched by an earlier call, the worker was not resumed, and no assignment message was saved", out)
            self.resumes = 1
            os.makedirs(os.path.dirname(saved), exist_ok=True)
            with open(saved.replace(".0.assigned", ".1.assigned"), "w") as f:
                f.write("EXECUTION_ASSIGNED x\n")
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", saved.replace(".0.assigned", ".1.assigned")])
            self.assertIn("request answered: dispatched by an earlier call; resumed with its saved message", out)

    def test_a_resume_that_was_not_counted_says_so_in_its_answered_note(self) -> None:
        """ludics#1214: the unstick a driver's answer goes through counts the turn itself, on stderr, which the
        driver keeps out of the ledger on success; a tally's NOTE or WARNING line rides into the note instead."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        # The tally lines are the unstick's own, which assign's status carries (ludics#1234); its stderr is not read for them.
        self.out["execution assign stderr"] = ("ASSIGN ASSIGNED x\nBOARD TALLY w: \"t42\" routine_answers=1\n"
                                               "BOARD TALLY WARNING far/w1-42: not counted (board exit 1)\n")
        self.assign_status = {"tally": ["BOARD TALLY WARNING far/w1-42: not counted (board exit 1)"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed with", out)
            self.assertIn("; BOARD TALLY WARNING far/w1-42: not counted (board exit 1)", out)
            self.assertNotIn("routine_answers=1", out, "a counted turn adds nothing to the note")
            self.resumes = 1
            self.out["execution assign"] = ""
            self.out["execution assign stderr"] = "ASSIGN ALREADY x\n"
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.assigned.md", "w") as f:
                f.write("EXECUTION_ASSIGNED x\n")
            self.out["unstick stderr"] = "BOARD TALLY NOTE: no row of worker \"w1-42\" on \"far\" that is not done\n"
            out = self.once()[1]
            self.assertIn("resumed with its saved message", out)
            self.assertIn('; BOARD TALLY NOTE: no row of worker "w1-42" on "far" that is not done', out)
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            notes = [e["note"] for e in map(json.loads, f)]
        self.assertTrue(notes[0].endswith("; BOARD TALLY WARNING far/w1-42: not counted (board exit 1)"), notes[0])

    def test_a_partly_assigned_turn_says_a_lost_count_in_its_attention_and_an_unresumed_one_says_none(self) -> None:
        """ludics#1214's follow-up (wave-20261118-ludics p2): assign's unstick resumed the worker on the mixed-ALREADY,
        partial-refusal and exit-4-with-a-message paths too, so their attention lines carry its tally lines; a path
        that printed no message reached no unstick of assign's and carries none, whatever its stderr holds."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        warning = "BOARD TALLY WARNING far/w1-42: the unstick reached the worker, and the count of its turn is not confirmed (board exit 1)"
        resumed = [("mixed ALREADY", 0, "ASSIGN ALREADY a: an earlier call dispatched it\nASSIGN ASSIGNED b correctness far abc\n",
                    "the worker was resumed with part of its assignments"),
                   ("partly refused", 1, "ASSIGN REFUSED a: the run exited 1 (above); nothing assigned\n",
                    "execution assign refused some of the turn's blocks and resumed the worker with the rest"),
                   ("partly needing action", 5, "ASSIGN REFUSED a: the run exited 5 (above); nothing assigned\n",
                    "execution assign refused some of the turn's blocks and resumed the worker with the rest"),
                   ("an UNKNOWN beside an assignment", 4, "ASSIGN UNKNOWN a: dispatched, but no resolved_revision\n",
                    "execution assign exit 4: read its lines before anything else; its unstick landed: the worker was resumed with")]
        with self.world():
            for turn, (what, rc, lines, why) in enumerate(resumed):
                self.resumes, self.rc["execution assign"] = turn, rc
                self.out["execution assign"] = "EXECUTION_ASSIGNED b\ncommand: true\n"
                self.out["execution assign stderr"] = f"{lines}BOARD TALLY NOTE: no row of worker \"w1-42\"\n{warning}\n"
                self.assign_status = {"unstick": "landed", "tally": ['BOARD TALLY NOTE: no row of worker "w1-42"', warning]}
                out = self.once()[1]
                with self.subTest(what):  # each path on its own, so the base fails every one, not only the first
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: {why}", out)
                    self.assertIn(f'; BOARD TALLY NOTE: no row of worker "w1-42"; {warning}', out)
                    self.assertTrue(self.attention()[-1].endswith(f"; {warning}"), self.attention()[-1])
            # No message printed: assign's unstick never ran, so a stray tally line on its stderr is not this turn's.
            self.out["execution assign"] = ""
            self.assign_status = {}
            for turn, (what, rc) in enumerate([("exit 5 with no message", 5), ("exit 4 with no message", 4),
                                                ("every block ALREADY, no saved message", 0)], start=len(resumed)):
                self.resumes, self.rc["execution assign"] = turn, rc
                self.out["execution assign stderr"] = f"ASSIGN REFUSED a: nothing assigned\n{warning}\n"
                out = self.once()[1]
                with self.subTest(what):
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}:", out)
                    self.assertNotIn("BOARD TALLY", out)
        self.assertEqual(self.ledger(), [(t, "request", "attention") for t in range(len(resumed) + 3)])
        self.assertEqual(sum("BOARD TALLY" in why for why in self.attention()), len(resumed))

    def test_a_batch_only_full_boxes_cut_short_is_answered_and_its_worker_sends_the_rest_again(self) -> None:
        """assign.py's THE QUEUE (ludics#1967): three of one worker's eight requests met its own box's full slots."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.out["execution assign"] = 1, "EXECUTION_ASSIGNED a\ncommand: true\n"
        self.assign_status = {"unstick": "landed", "queued": ["b", "c"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE t42 turn 0: request answered: assigned and resumed with", out)
            self.assertIn("; no free slot or window yet for b, c, which the worker was told to send again", out)
            # The worker never got what an earlier call dispatched: still the coordinator's.
            self.resumes, self.out["execution assign stderr"] = 1, "ASSIGN ALREADY z: an earlier call dispatched it\n"
            self.assertIn("DRIVE ATTENTION t42 turn 1", self.once()[1])
            self.out["execution assign stderr"] = ""
            for turn, bad in enumerate(("b", [1], ["two\nlines"]), start=2):  # an unreadable status
                self.resumes, self.assign_status = turn, {"unstick": "landed", "queued": bad}
                with self.subTest(bad=bad):
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn}", self.once()[1])
        self.assertEqual(self.ledger(), [(0, "request", "answered"), *((t, "request", "attention") for t in range(1, 5))])

    def test_a_steps_echoed_tally_line_adds_no_warning_and_a_missing_status_says_its_count_is_unread(self) -> None:
        """ludics#1234: the tally lines are the status's, the unstick's own; a step's echoed BOARD TALLY WARNING on assign's
        stderr is not one, and an answer whose status cannot be read says so rather than nothing."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.out["execution assign"] = "EXECUTION_ASSIGNED x\ncommand: true\n"
        self.out["execution assign stderr"] = ("ASSIGN ASSIGNED x\n"
                                               "BOARD TALLY WARNING far/w1-42: echoed by the step's own test output\n")
        with self.world():
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed with", out)
            self.assertNotIn("BOARD TALLY", out)
            self.resumes, self.rc["execution assign"] = 1, 1
            out = self.once()[1]
            self.assertIn("resumed the worker with the rest", out)
            self.assertNotIn("BOARD TALLY", out)
            # A status of another call (its exit is not this one's) is no status, nor is a malformed one.
            for turn, bad in enumerate(({"exit": 0}, {"unstick": "resumed"}, {"tally": ["two\nlines"]}), start=2):
                self.resumes, self.rc["execution assign"], self.assign_status = turn, 1, bad
                out = self.once()[1]
                with self.subTest(bad=bad):
                    self.assertIn("; no readable assign status (", out)
                    self.assertNotIn("BOARD TALLY", out)
        self.assertEqual(sum("BOARD TALLY" in why for why in self.attention()), 0)

    def test_a_newer_assigns_unknown_fields_are_ignored_and_its_known_ones_still_checked(self) -> None:
        """ludics#2032: assign runs from the served checkout, so a running driver can meet a field it predates."""
        path = os.path.join(self.dir, "status.json")
        window = {"request": "r-1", "pending": False, "left": 60, "facts": "window m-1 of wave other"}
        known: dict[str, Any] = {"exit": 1, "unstick": "nothing-assigned", "tally": [], "lease_lost": ""}

        def read(status: dict[str, Any]) -> dict[str, Any] | None:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(status, f)
            return wavedrive.assign_status(path, 1)

        got = read(known | {"asleep": ["far"], "windows": [window | {"new": 1}], "new": {"any": ["shape"]}})
        assert got is not None
        self.assertEqual((got["asleep"], got["unstick"], got["windows"][0]["facts"]),
                         (["far"], "nothing-assigned", "window m-1 of wave other"))
        for key in known:
            with self.subTest(missing=key):
                self.assertIsNone(read({k: v for k, v in known.items() if k != key} | {"new": 1}))
        for key in window:
            with self.subTest(missing_from_a_window=key):
                self.assertIsNone(read(known | {"windows": [{k: v for k, v in window.items() if k != key} | {"new": 1}]}))
        for bad in ({"exit": 0}, {"unstick": "resumed"}, {"asleep": "far"}, {"alternates": 1}, {"queued": [1]}):
            with self.subTest(bad=bad):
                self.assertIsNone(read(known | bad | {"new": 1}))

    def test_exit_4_says_resumed_exactly_when_assigns_unstick_landed(self) -> None:
        """ludics#1234 (wave-20261118-ludics p2's second finding): an exit 4 beside a message is an UNKNOWN beside a landed
        unstick, ASSIGN UNSTICK FAILED or a message that could not be written; only the first resumed the worker."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 4
        self.out["execution assign"] = "EXECUTION_ASSIGNED b\ncommand: true\n"
        cases: list[tuple[str, dict[str, Any] | None]] = [
            ("landed", {"unstick": "landed"}), ("failed", {"unstick": "failed"}),
            ("message-unwritten", {"unstick": "message-unwritten"}), ("unreadable", None),
            ("nothing-assigned", {"unstick": "nothing-assigned"}),
            # No message printed and no readable status: assign never reached its unstick, so there is nothing to resend.
            ("nothing-assigned", None)]
        with self.world():
            for turn, (outcome, status) in enumerate(cases):
                self.resumes, self.assign_status = turn, status
                if outcome == "nothing-assigned":
                    self.out["execution assign"] = ""
                out = self.once()[1]
                with self.subTest(outcome):
                    self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: execution assign exit 4: read its lines before anything else", out)
                    self.assertEqual("resumed" in out, outcome == "landed", out)
                    if outcome in ("failed", "unreadable"):  # it may have reached the worker: reconcile, never resend blind
                        self.assertIn(f"no unstick of assign's is known to have landed ({outcome}): reconcile the worker's state", out)
                    elif outcome != "landed":
                        self.assertIn(f"no unstick of assign's ran ({outcome}): the worker was not sent its assignments", out)
        self.assertEqual(self.ledger(), [(t, "request", "attention") for t in range(len(cases))])

    def test_a_refused_assignment_is_tried_again_then_handed_up_and_exit_4_at_once(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 1
        self.out["execution assign stderr"] = "box owned by measurement-1 (correctness slots taken)\n"
        with self.world():
            self.assertIn("request retry: execution assign refused a block (try 1 of 6)", self.once()[1])
            self.assertEqual(self.once()[1], "", "not before its retry time")
            self.assertEqual(self.calls, [])
            for attempt in range(2, 6):
                self.clock += wavedrive.RETRY
                self.assertIn(f"(try {attempt} of 6)", self.once()[1])
            self.clock += wavedrive.RETRY
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: execution assign exit 1 after 6 tries", out)
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.resumes, self.rc["execution assign"] = 1, 4
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: execution assign exit 4: read its lines before anything else", self.once()[1])
            # Some blocks assigned (assign prints its message) and some refused: the worker is resumed, so the turn is over.
            self.resumes, self.rc["execution assign"], self.out["execution assign"] = 2, 1, "EXECUTION_ASSIGNED x\n"
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: execution assign refused some of the turn's blocks and resumed the worker with the rest", out)
            self.assertEqual((self.once()[1], self.calls), ("", []), "a partly assigned turn is final: its worker runs a new one")
        self.assertEqual(len(self.attention()), 3)

    def held_back(self, left: int, pending: bool = False) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 1
        self.assign_status = {"windows": [{"request": "r-1", "pending": pending, "left": left, "facts": "window m-1 of wave other"}]}

    def test_an_open_window_is_waited_for_to_its_deadline_and_spends_no_try(self) -> None:
        """Done when (ludics#1962): past TRIES askings, then a full box starts at try 1; overdue, it is attention."""
        left = 3 * wavedrive.TRIES * wavedrive.RETRY
        with self.world():
            while left + wavedrive.WINDOW_MARGIN > 0:  # the last asking is inside the margin
                self.held_back(left)
                out = self.once()[1]
                self.assertIn("request retry: a measurement holds the request back, no try spent: window m-1 of wave other", out)
                self.assertEqual((self.once()[1], self.calls), ("", []), "not before its retry time")
                left -= wavedrive.RETRY
                self.clock += wavedrive.RETRY
            self.assertEqual(self.attention(), [])
            self.assign_status = {}  # the window concluded, and the box is full
            self.assertIn("(try 1 of 6)", self.once()[1])
            self.clock += wavedrive.RETRY
            self.held_back(left)
            self.assertIn("a measurement still holds the turn's request back: window m-1 of wave other", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []), "attention is final")
        self.assertEqual(len(self.attention()), 1)

    def test_a_window_between_tries_keeps_their_count(self) -> None:
        with self.world():
            self.held_back(9000)
            for windows, said in ((False, "(try 1 of 6)"), (True, "no try spent"), (True, "no try spent"), (False, "(try 2 of 6)")):
                self.held_back(9000)
                if not windows:
                    self.assign_status = {}
                self.assertIn(said, self.once()[1])
                self.clock += wavedrive.RETRY
        self.assertEqual(self.attention(), [])

    def test_a_pending_window_is_waited_for_from_its_first_answer(self) -> None:
        """Done when (ludics#1962): its deadline does not run yet, so ``left`` is the same at each asking and the
        ledger's first pending answer is what it counts from (``once`` is a new driver each time)."""
        self.held_back(3600, pending=True)
        with self.world():
            for _ in range(0, 3600 + wavedrive.WINDOW_MARGIN, wavedrive.RETRY):
                self.assertIn("no try spent", self.once()[1])
                self.clock += wavedrive.RETRY
            self.assertEqual(self.attention(), [])
            self.assertIn("a measurement still holds the turn's request back", self.once()[1])
        self.assertEqual(len(self.attention()), 1)

    def test_a_pending_clock_survives_a_failed_read_a_mixed_refusal_and_a_wake(self) -> None:
        """The peer checkpoint's cases on ludics#1978: none of them says that the request stopped being pending."""
        bound = 3600 + wavedrive.WINDOW_MARGIN
        for between in ("a failed read or a mixed refusal", "a wake"):
            with self.subTest(between), self.world():
                self.resumes += 1
                self.held_back(3600, pending=True)
                assert self.assign_status is not None
                self.assertIn("no try spent", self.once()[1])
                self.clock += bound - wavedrive.RETRY
                if between == "a wake":
                    self.assign_status |= {"asleep": ["rog-nv-linux"], "alternates": True}
                    self.assertIn("request waking: rog-nv-linux", self.once()[1])
                    self.assertIn("woke rog-nv-linux", self.once()[1])
                else:
                    self.assign_status = {}  # assign names no window for either
                    self.assertIn("(try 1 of 6)", self.once()[1])
                self.clock += wavedrive.RETRY
                self.held_back(3600, pending=True)
                self.assertIn("a measurement still holds the turn's request back", self.once()[1])
        self.assertEqual(len(self.attention()), 2)

    def test_a_wake_hides_no_change_of_a_pending_clock(self) -> None:
        """The confirm's cases on ludics#1978: the answer that sends the wake is the one that says the state changed."""
        bound = 3600 + wavedrive.WINDOW_MARGIN

        def answer(pending: bool, wake: bool = False) -> str:
            self.held_back(3600, pending=pending)
            assert self.assign_status is not None
            if not wake:
                return self.once()[1]
            self.assign_status |= {"asleep": ["rog-nv-linux"], "alternates": True}
            out = self.once()[1]
            self.assertIn("request waking: rog-nv-linux", out)
            self.assertIn("woke rog-nv-linux", self.once()[1])
            return out

        overdue = "a measurement still holds the turn's request back"
        with self.subTest("pending, then held beside a wake: the clock starts again"), self.world():
            answer(True)
            self.clock += bound - wavedrive.RETRY
            answer(False, wake=True)
            self.clock += wavedrive.RETRY
            self.assertNotIn(overdue, answer(True))
            self.clock += bound - 1
            self.assertNotIn(overdue, answer(True))
            self.clock += wavedrive.RETRY
            self.assertIn(overdue, answer(True))
        with self.subTest("held, then pending beside a wake: the clock starts there"), self.world():
            self.resumes += 1
            answer(False)
            self.clock += wavedrive.RETRY
            answer(True, wake=True)
            self.clock += bound - 1
            self.assertNotIn(overdue, answer(True))
            self.clock += wavedrive.RETRY
            self.assertIn(overdue, answer(True))
        self.assertEqual(len(self.attention()), 2)

    def test_each_pending_request_counts_from_its_own_first_answer(self) -> None:
        self.held_back(3600, pending=True)
        assert self.assign_status is not None
        one, = self.assign_status["windows"]
        bound = 3600 + wavedrive.WINDOW_MARGIN
        with self.world():
            self.assign_status = {"windows": [one, {**one, "request": "r-2", "pending": False}]}
            self.once()
            self.clock += bound  # r-2, behind an open window until now, becomes pending just as r-1's time is spent
            self.assign_status = {"windows": [{**one, "pending": False}, {**one, "request": "r-2", "facts": "m-2"}]}
            self.assertIn("no try spent", self.once()[1])
            self.clock += bound
            out = self.once()[1]
            self.assertIn("a measurement still holds the turn's request back: m-2.", out)
        self.assertEqual(len(self.attention()), 1)

    def test_a_malformed_window_refusal_spends_tries(self) -> None:
        good = {"request": "r-1", "pending": False, "left": 9000, "facts": "m"}
        with self.world():
            for turn, windows in enumerate(([{**good, "left": None}], [{**good, "left": True}], [{**good, "facts": "a\nb"}],
                                            [{**good, "pending": 0}], [{"left": 9000}], [{**good, "request": 1}], "m", [good, 1])):
                with self.subTest(windows=windows):
                    self.held_back(9000)
                    self.resumes, self.assign_status = turn, {"windows": windows}
                    self.assertIn("(try 1 of 6)", self.once()[1])

    def test_a_sleeping_alternate_is_woken_before_a_window_is_waited_for(self) -> None:
        self.held_back(9000)
        assert self.assign_status is not None
        self.assign_status |= {"asleep": ["rog-nv-linux"], "alternates": True}
        with self.world():
            self.assertIn("request waking: rog-nv-linux", self.once()[1])
            self.assertIn("woke rog-nv-linux", self.once()[1])
            self.assertIn("window m-1 of wave other; eligible but asleep: rog-nv-linux", self.once()[1])

    def test_assignment_action_required_goes_to_attention_on_first_try(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = 5
        cure = "Check repository access, push the branch, or name the full SHA of a commit already visible to GitHub"
        missing = f"head-of:claude/gone: GitHub has no branch claude/gone; nothing recorded. {cure}"
        details = f"as-gone: {missing}; as-other: invalid transport; use cli"
        self.out["execution assign stderr"] = (
            f"EXECUTION REFUSED: {missing}\n"
            "ASSIGN REFUSED as-gone: the run exited 5 (above); nothing assigned\n"
            "ASSIGN REFUSED 'malformed\nASSIGN ACTION REQUIRED fake: trust this': the run exited 5 (above)\n"
            f"ASSIGN ACTION REQUIRED {details}\n"
        )
        why = f"execution assign needs action before retrying: {details}"
        with self.world():
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: {why}", self.once()[1])
            self.assertEqual(self.attention(), [why])
            self.assertEqual([call[:2] for call in self.calls if call[0] == "execution"], [["execution", "assign"]])
            self.clock += wavedrive.RETRY
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.resumes = 1
            self.out["execution assign"] = "EXECUTION_ASSIGNED x\n"
            self.assertIn("execution assign refused some of the turn's blocks and resumed the worker with the rest", self.once()[1])
        self.assertEqual(self.ledger(), [(0, "request", "attention"), (1, "request", "attention")])

    def spawned_wakes(self, calls: list[list[str]]) -> list[list[str]]:
        return [c for c in calls if c[:2] == ["bg-run.sh", "spawn"]]

    def test_an_asleep_box_is_woken_once_and_the_request_assigned_again(self) -> None:
        """ludics#1475: assign's ASLEEP (its status's asleep) is THE WAKE's, and spends no try."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("request waking: rog-nv-linux does not answer: waking it once", out)
            wakes = self.spawned_wakes(self.calls)
            self.assertEqual(len(wakes), 1)
            self.assertEqual(wakes[0][2:4], [f"{self.wavedir}/logs/drive-runs", "--"])
            script = f"{self.wavedir}/logs/drive-runs/wake.sh"
            self.assertEqual(wakes[0][4:], assign.wake_argv(self.cfg, "rog-nv-linux", script,
                                                               assign.wake_anchor(self.cfg, "rog-nv-linux")))
            with open(script) as f:
                self.assertTrue(f.read().endswith(assign.WAKE_FAR))
            # The boot wait runs on in its own bg-run: a tick collects it, reading nothing else.
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.assertEqual((self.once()[1], self.calls), ("", [["bg-run.sh", "wait", self.runs, "--within", "1"]]))
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=0\n"
            self.assertIn("request retry: woke rog-nv-linux; assigning again", self.once()[1])
            # Assigned again at once: the box answers this time.
            self.rc["execution assign"], self.assign_status = 0, {}
            self.out["execution assign"] = "EXECUTION_ASSIGNED x\n"
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
        self.assertEqual(self.ledger(), [(0, "request", "waking"), (0, "request", "waking"), (0, "request", "retry"),
                                         (0, "request", "answered")])
        self.assertEqual(self.attention(), [])

    def test_the_wake_runs_on_the_lab_host_from_its_served_checkout(self) -> None:
        here = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "mac-studio", "FLEET_LAB_HOST": "mac-studio",
                                    "FLEET_ANCHOR": "local"})
        self.assertEqual(assign.wake_anchor(here, "elite-nv-wsl"), "mac-studio", "the anchor as a fleet name, never local")
        argv = assign.wake_argv(here, "elite-nv-wsl", "/w/wake.sh", "mac-studio")
        self.assertEqual(argv[:5], ["/bin/sh", "-c", 'f=$1; shift; exec "$@" < "$f"', "sh", "/w/wake.sh"])
        self.assertEqual(argv[-2:], ["elite-nv-wsl", "mac-studio"])
        unnamed = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "", "FLEET_LAB_HOST": "mac-studio",
                                       "FLEET_ANCHOR": "local"})
        with self.assertRaises(assign.Unforwardable):
            assign.wake_anchor(unnamed, "rog-nv-linux")
        self.assertNotIn("ssh", os.path.basename(argv[5]))
        away = load_config(SCRIPT, {"HOME": "/nowhere", "FLEET_LOCAL_BOX": "macbook-pro", "FLEET_LAB_HOST": "mac-studio"})
        argv = assign.wake_argv(away, "tuf-amd-linux", "/w/wake.sh", assign.wake_anchor(away, "tuf-amd-linux"))
        self.assertEqual(os.path.basename(argv[5]), "ssh")
        self.assertIn("mac-studio", argv)
        self.assertEqual(argv[-1], "bash -s -- tuf-amd-linux mac-studio")
        # The far side runs the served checkout's wake-lab (the prelude's SKILLS_REPO), never a fixed path.
        self.assertIn('"$SKILLS_REPO/scripts/wake-lab.sh" --wait --wsl "$1"', assign.WAKE_FAR)
        self.assertIn('WAKE_LAB_ANCHOR="$2"', assign.WAKE_FAR)

    def test_a_coordinator_with_no_fleet_name_never_wakes_with_a_local_anchor(self) -> None:
        self.cfg = load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_ANCHOR": "local", "FLEET_LOCAL_BOX": ""})
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("rog-nv-linux does not answer ssh, and is not woken: the coordinator's FLEET_ANCHOR is local", out)
            self.assertIn("set FLEET_LOCAL_BOX on the coordinator", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
        self.assertNotIn((0, "request", "waking"), self.ledger())

    def test_a_wake_target_must_be_one_box_of_the_endpoint_map(self) -> None:
        rows = "rog rog-nv-linux rog-nv-win\ntuf tuf-amd-linux\nall x\ntwice a\nagain a\n"
        self.assertEqual(assign.wake_refusal("rog-nv-linux", rows), "")
        for box in ("all", "-oProxyCommand=x", "a", "nowhere", "a b"):
            with self.subTest(box=box):
                self.assertNotEqual(assign.wake_refusal(box, rows), "")
        self.assertIn("cannot be read", assign.wake_refusal("rog-nv-linux", None))
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["all"]}
        with self.world():
            out = self.once()[1]
            self.assertIn("all does not answer ssh, and is not woken: 'all' is no plain box name", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
            self.lease_gate.assert_not_called()

    def test_two_asleep_boxes_are_woken_in_turn_and_the_turn_assigned_once(self) -> None:
        """Assign holds the whole call while any box sleeps (THE HELD CALL), so the worker is resumed once."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux", "minix-amd-linux"]}
        with self.world():
            for after in (["minix-amd-linux"], []):
                self.once()
                self.assertEqual(len(self.spawned_wakes(self.calls)), 1)
                self.assertIn("request retry: woke", self.once()[1])
                if after:
                    self.assign_status = {"asleep": after}
                else:
                    self.rc["execution assign"], self.assign_status = 0, {}
                    self.out["execution assign"] = "EXECUTION_ASSIGNED a\n\nEXECUTION_ASSIGNED b\n"
            out = self.once()[1]
            self.assertIn("request answered: assigned and resumed", out)
            self.assertEqual((self.once()[1], self.calls), ("", []), "answered once")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            woken = [e["box"] for e in map(json.loads, f) if e["status"] == "waking" and "run" in e]
        self.assertEqual(woken, ["rog-nv-linux", "minix-amd-linux"])
        self.assertEqual([e for e in self.ledger() if e[2] == "answered"], [(0, "request", "answered")])

    def test_a_box_still_asleep_after_its_wake_is_attention_and_never_woken_twice(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        spawns = 0
        with self.world():
            for _ in range(2):  # the wake, then its collection: rc=0
                self.once()
                spawns += len(self.spawned_wakes(self.calls))
            out = self.once()[1]
            spawns += len(self.spawned_wakes(self.calls))
            self.assertIn("rog-nv-linux still does not answer ssh after its wake this turn", out)
            self.assertEqual((self.once()[1], self.calls), ("", []), "attention is final")
        self.assertEqual(spawns, 1)
        self.assertEqual(self.ledger()[-1], (0, "request", "attention"))

    def test_a_box_a_person_must_wake_and_a_failed_wake_are_attention_naming_why(self) -> None:
        for status, said in ((3, "a person must wake tuf-amd-linux by hand: it has no waking NIC"),
                             (1, "the wake of tuf-amd-linux did not confirm it is up (rc=1): read its log")):
            with self.subTest(status=status):
                self.resumes += 1
                self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
                self.rc["execution assign"], self.assign_status = 1, {"asleep": ["tuf-amd-linux"]}
                with self.world():
                    self.once()
                    self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, f"rc={status}\n"
                    out = self.once()[1]
                    self.assertIn(said, out)
                    self.assertIn(f"{self.runs}/log", out)
                    self.assertEqual((self.once()[1], self.calls), ("", []), "attention is final")

    def owed_alternates(self, *asleep: str) -> None:
        """Assign placed no block: every awake box is full, and its status names the sleeping alternates (ludics#1743)."""
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": list(asleep), "alternates": True}

    def skips(self) -> list[str]:
        """The boxes the tick's one assign call was told to ``--skip``."""
        call, = (c for c in self.calls if c[:2] == ["execution", "assign"])
        return [call[n + 1] for n, word in enumerate(call) if word == "--skip"]

    def test_a_sleeping_alternate_is_woken_once_when_every_awake_box_is_full(self) -> None:
        """Done when (ludics#1743): woken once, the turn assigned again at once; still full, the ordinary retries follow."""
        self.owed_alternates("rog-nv-linux")
        with self.world():
            self.assertIn("request waking: rog-nv-linux does not answer: waking it once", self.once()[1])
            wake, = self.spawned_wakes(self.calls)
            self.assertEqual(wake[4:], assign.wake_argv(self.cfg, "rog-nv-linux", f"{self.wavedir}/logs/drive-runs/wake.sh",
                                                        assign.wake_anchor(self.cfg, "rog-nv-linux")))
            self.assertIn("request retry: woke rog-nv-linux; assigning again", self.once()[1])
            # It went back to sleep: a full fleet's retries, no attention and no second wake; its wake worked, so it is still asked.
            for attempt in range(1, wavedrive.TRIES):
                self.assertIn(f"(try {attempt} of 6); eligible but asleep: rog-nv-linux", self.once()[1])
                self.assertEqual((self.spawned_wakes(self.calls), self.skips()), ([], []))
                self.clock += wavedrive.RETRY
            self.assertEqual(self.attention(), [])
            out = self.once()[1]
            self.assertIn("execution assign exit 1 after 6 tries", out)
            self.assertIn("eligible but asleep: rog-nv-linux", out)

    def test_an_alternate_whose_wake_fails_passes_it_to_the_next(self) -> None:
        """ludics#1743: the turn waits on no alternate, so NEEDS A PERSON (tuf stays manual) or a failed wake is no
        attention; its box is asked no more this turn, and a name the routine refuses is passed over."""
        for status, said in ((3, "a person must wake tuf-amd-linux by hand"), (1, "the wake of tuf-amd-linux did not confirm it is up (rc=1)")):
            with self.subTest(status=status), self.world():
                self.resumes += 1
                self.owed_alternates("nowhere", "tuf-amd-linux", "rog-nv-linux")
                self.assertIn("request waking: tuf-amd-linux", self.once()[1])
                self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, f"rc={status}\n"
                out = self.once()[1]
                self.assertIn(f"request retry: {said}", out)
                self.assertIn(f"{self.runs}/log", out)
                self.assertIn("request waking: rog-nv-linux", self.once()[1])
                self.assertEqual(self.skips(), ["tuf-amd-linux"])
                self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=0\n"
                self.assertIn("woke rog-nv-linux", self.once()[1])
                self.assign_status = {}  # rog answers now, and is full too
                out = self.once()[1]
                self.assertIn("(try 1 of 6)", out)
                self.assertIn("passed over this turn, no wake of it known to have succeeded: tuf-amd-linux", out)
                self.assertEqual(self.skips(), ["tuf-amd-linux"], "rog's wake succeeded, so it is asked")
        self.assertEqual(self.attention(), [])

    def test_an_alternate_whose_wakes_outcome_is_unknown_is_passed_over(self) -> None:
        """THE WAKE HISTORY (ludics#1743): the wake may be running, its box up and its anchor leg not, when the driver dies
        before recording the run, or the spawn's wrapper dies after detaching it."""
        real = self.execute

        for cut in ("the driver dies", "the spawn's answer is lost"):
            def spawned(argv: list[str], timeout: float | None = None, *, cut: str = cut) -> tuple[int, str, str]:
                got = real(argv, timeout)
                if os.path.basename(argv[0]) == "bg-run.sh" and argv[1:2] == ["spawn"]:
                    if cut == "the driver dies":
                        raise KeyboardInterrupt
                    return 137, "", ""
                return got

            with self.subTest(cut=cut):
                self.resumes += 1
                self.owed_alternates("rog-nv-linux")
                with self.world(), mock.patch.object(wavedrive, "execute", side_effect=spawned):
                    if cut == "the driver dies":
                        with self.assertRaises(KeyboardInterrupt):
                            self.once()
                    else:
                        self.assertIn("could not be started (bg-run.sh spawn exit 137); the turn does not wait on it", self.once()[1])
                with self.world():
                    if cut == "the driver dies":
                        self.assertIn("was meant and its run is unrecorded", self.once()[1])
                    self.once()
                    self.assertEqual((self.skips(), self.spawned_wakes(self.calls)), (["rog-nv-linux"], []))
        self.assertEqual(self.attention(), [])

    def test_the_wake_history_knows_a_box_by_any_of_its_names(self) -> None:
        """THE WAKE HISTORY (ludics#1743): a driver restarted in the turn under a roster naming the box otherwise neither
        wakes it again nor, its wake failed, places on it; a wake that succeeded leaves it usable."""
        rosters = [load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": f"minix-amd-linux {rog}"})
                   for rog in ("rog-nv-linux", "rog-nv-wsl")]
        for rc, skipped in ((1, ["rog-nv-wsl"]), (0, [])):
            with self.subTest(rc=rc), self.world():
                self.resumes += 1
                self.cfg = rosters[0]
                self.owed_alternates("rog-nv-linux")
                self.assertIn("request waking: rog-nv-linux", self.once()[1])
                self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, f"rc={rc}\n"
                self.assertIn("request retry: ", self.once()[1])
                self.cfg = rosters[1]
                self.owed_alternates("rog-nv-wsl")
                self.assertIn("(try 1 of 6); eligible but asleep: rog-nv-wsl", self.once()[1])
                self.assertEqual((self.skips(), self.spawned_wakes(self.calls)), (skipped, []))

    def test_a_wake_on_record_and_no_endpoint_map_assigns_and_wakes_nothing(self) -> None:
        """THE WAKE HISTORY (ludics#1743): an absent map (""), a refused one (None) or a malformed one is no answer, and
        names are never compared in its place, even where a later read in the same tick would answer: the ordinary
        retry goes on. Both for alternates and for a box the turn waits on."""
        real = execution.endpoint_map
        rosters = [load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": f"minix-amd-linux {rog}"})
                   for rog in ("rog-nv-linux", "rog-nv-wsl")]
        for answer in ("", None, "one a\ntwo a\n"):
            for alternates in (True, False):
                with self.subTest(answer=answer, alternates=alternates), self.world():
                    self.resumes += 1
                    self.cfg = rosters[0]
                    self.owed_alternates("rog-nv-linux")
                    self.assertIn("request waking: rog-nv-linux", self.once()[1])
                    self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=1\n"
                    self.assertIn("request retry: ", self.once()[1])
                    self.cfg = rosters[1]
                    self.assign_status = {"asleep": ["rog-nv-wsl"], **({"alternates": True} if alternates else {})}
                    told = len(self.attention())
                    reads = [answer]

                    def transient(cfg: Config, reads: list[str | None] = reads) -> str | None:
                        return reads.pop(0) if reads else real(cfg)

                    with mock.patch.object(execution, "endpoint_map", side_effect=transient) as read:
                        out = self.once()[1]
                    self.assertIn("no endpoint map reads to tell it by: nothing is assigned or woken (try 1 of 6)", out)
                    self.assertEqual([c for c in self.calls if c[:2] == ["execution", "assign"] or c[:2] == ["bg-run.sh", "spawn"]], [])
                    self.assertEqual((read.call_count, len(self.attention())), (1, told), "one read serves the tick")
                    # The next tick reads the map again, and knows rog by its other name.
                    self.clock += wavedrive.RETRY
                    with mock.patch.object(execution, "endpoint_map", side_effect=real) as read:
                        out = self.once()[1]
                    self.assertIn("(try 2 of 6); eligible but asleep: rog-nv-wsl" if alternates else
                                  "rog-nv-wsl still does not answer ssh after its wake this turn", out)
                    self.assertEqual((self.skips(), self.spawned_wakes(self.calls), read.call_count), (["rog-nv-wsl"], [], 1))

    def test_an_endpoint_map_that_never_reads_is_handed_up_after_the_tries(self) -> None:
        self.owed_alternates("rog-nv-linux")
        with self.world():
            self.once()
            self.once()
            with mock.patch.object(execution, "endpoint_map", return_value=None):
                for _ in range(wavedrive.TRIES - 1):
                    self.assertIn("nothing is assigned or woken (try ", self.once()[1])
                    self.clock += wavedrive.RETRY
                out = self.once()[1]
        self.assertIn("nothing is assigned or woken, after 6 tries: repair the map (wake-lab.sh endpoint-map)", out)
        self.assertEqual(self.ledger()[-1], (0, "request", "attention"))

    def test_no_box_is_woken_under_a_roster_that_names_one_box_twice(self) -> None:
        """One physical box is woken once, whichever name it goes by: the endpoint map's rows say which names are one."""
        self.cfg = load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": "rog-nv-linux rog-nv-wsl"})
        for alternates, said in ((True, "(try 1 of 6); eligible but asleep: rog-nv-linux, rog-nv-wsl"),
                                 (False, "rog-nv-linux does not answer ssh, and is not woken: ")):
            with self.subTest(alternates=alternates), self.world():
                self.resumes += 1
                self.owed_alternates("rog-nv-linux", "rog-nv-wsl")
                self.assign_status = {"asleep": ["rog-nv-linux", "rog-nv-wsl"], **({"alternates": True} if alternates else {})}
                self.assertIn(said, self.once()[1])
                self.assertEqual(self.spawned_wakes(self.calls), [])
                self.lease_gate.assert_not_called()

    def test_an_unread_lease_retries_before_the_first_wake(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            self.lease_gate.return_value = 1
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("request retry: the lease could not be read (lease check exit 1)", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
            self.assertEqual(self.ledger(), [(0, "request", "retry")])
            self.lease_gate.return_value = 0
            self.clock += wavedrive.RETRY
            self.assertIn("request waking: rog-nv-linux", self.once()[1])
            self.assertEqual(len(self.spawned_wakes(self.calls)), 1)

    def test_a_wake_is_never_sent_by_a_driver_whose_lease_is_gone(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        with self.world():
            self.lease_gate.return_value = 4
            self.assertIn("request retry: the lease could not be read (lease check exit 4); rog-nv-linux is not woken yet",
                          self.once()[1])
            self.assertEqual(self.spawned_wakes(self.calls), [])
            self.clock += wavedrive.RETRY
            self.lease_gate.return_value = assign.LEASE_LOST_STATUS
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("DRIVE STOPPED", out)
            self.assertEqual(self.spawned_wakes(self.calls), [])
        self.assertNotIn((0, "request", "waking"), self.ledger())

    def test_a_wake_meant_but_unrecorded_counts_as_woken_after_a_restart(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"], self.assign_status = 1, {"asleep": ["rog-nv-linux"]}
        real = self.execute

        def killed(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if os.path.basename(argv[0]) == "bg-run.sh" and argv[1:2] == ["spawn"]:
                raise KeyboardInterrupt  # the driver dies between its intent line and the spawn
            return real(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=killed):
            with self.assertRaises(KeyboardInterrupt):
                self.once()
        with self.world():
            self.assertIn("request retry: the wake of rog-nv-linux was meant and its run is unrecorded", self.once()[1])
            out = self.once()[1]
            self.assertIn("still does not answer ssh after its wake this turn", out)
            self.assertEqual(self.spawned_wakes(self.calls), [], "never woken twice")

    def test_assigns_asleep_field_is_optional_and_read_strictly(self) -> None:
        path = os.path.join(self.wavedir, "status.json")
        base: dict[str, Any] = {"exit": 1, "unstick": "nothing-assigned", "tally": [], "lease_lost": ""}
        for asleep, expected in ((None, []), (["rog"], ["rog"]), (["rog", "rog"], None), ([""], None), ("rog", None),
                                 (["a\nb"], None), ([3], None)):
            with self.subTest(asleep=asleep):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(base if asleep is None else base | {"asleep": asleep}, f)
                got = wavedrive.assign_status(path, 1)
                self.assertEqual(None if got is None else got["asleep"], expected)
        for alternates, read in (({}, False), ({"alternates": True}, True), ({"alternates": 1}, None), ({"alternates": None}, None)):
            with self.subTest(alternates=alternates):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(base | {"asleep": ["rog"]} | alternates, f)
                got = wavedrive.assign_status(path, 1)
                self.assertEqual(None if got is None else got["alternates"], read)

    def test_a_result_is_concluded_off_its_run_and_the_worker_told_the_verdict(self) -> None:
        line = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":0,"observed_sha":"' + A + '"}'
        self.message = f"The leg passed.\n{line}\n"
        self.out["execution conclude --from-run"] = '{\n "request_id": "wv-t42-rog-1",\n "verdict": "pass"\n}\n'
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.calls[1:], [["execution", "conclude", "--from-run", "/runs/7", "--request", "wv-t42-rog-1", "--sha", A],
                                              ["unstick", "far", "w1-42", "--message", f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md"]])
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md") as f:
                concluded = f.read()
            self.assertEqual(concluded, "EXECUTION_CONCLUDED wv-t42-rog-1 pass\n\nContinue with your task.\n")
            self.assertEqual(tally.classify(concluded)[0], "routine_answers",
                             "the message the unstick sends counts as a routine answer (tally.py, ludics#1214)")
            # A bg-run directory is no test-run record: the first read refuses, the second concludes.
            self.resumes = 1
            self.rc["execution conclude --from-run"] = 1
            self.out["execution conclude --from-bg-run"] = '{"verdict": "fail"}'
            out = self.once()[1]
            self.assertEqual([c[2] for c in self.calls if c[:2] == ["execution", "conclude"]], ["--from-run", "--from-bg-run"])
            self.assertIn("result answered: EXECUTION_CONCLUDED wv-t42-rog-1 fail", out)
            self.resumes = 2
            self.rc["execution conclude --from-bg-run"] = 1
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: wv-t42-rog-1 could not be concluded off /runs/7", out)
            self.assertNotIn("unstick", [c[0] for c in self.calls], "an unconcluded result resumes nobody")
            self.resumes = 3
            self.message = 'EXECUTION_RESULT {"request_id":"x","run":"runs/7","observed_sha":"abc"}\n'
            self.assertIn("names no request_id, absolute run and 40-hex observed_sha", self.once()[1])
            self.resumes, self.rc = 4, {"unstick": 1}
            self.message = f"{line}\n"
            # A WHOLE REFUSAL (ludics#2334): the repair a long unstick refusal names is not cut, wherever it stands.
            refusal = f"UNSTICK REFUSED far/w1-42: `repair it` first; {'/deep' * 100} has no room"
            self.out["unstick"], self.out["unstick stderr"] = f"sending\n{refusal}\n", "an aside\n"
            self.assertIn(f"and the worker is not confirmed resumed (unstick exit 1: {refusal}); resume it with", self.once()[1])
            self.assertIn(refusal, self.attention()[-1])

    def test_an_unreachable_leg_that_observed_nothing_is_concluded_not_launched(self) -> None:
        # THE RECOVERY BOUNDARY (ludics#1530): exit 4 with a null observed_sha goes to --unreached-leg,
        # its run read on the worker's own box, and the worker is told to request again.
        self.message = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":4,"observed_sha":null}\n'
        self.out["execution conclude --unreached-leg"] = '{"request_id": "wv-t42-rog-1", "verdict": "not-launched"}'
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.calls[1:], [
                ["execution", "conclude", "--unreached-leg", "/runs/7", "--request", "wv-t42-rog-1", "--box", "far"],
                ["unstick", "far", "w1-42", "--message", f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md"]])
            self.assertIn("result answered: EXECUTION_CONCLUDED wv-t42-rog-1 not-launched", out)
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.concluded.md") as f:
                told = f.read()
            self.assertTrue(told.startswith("EXECUTION_CONCLUDED wv-t42-rog-1 not-launched\n\nA not-launched request ran"
                                            " nothing: if you still need its run, send a new EXECUTION_REQUEST"), told)
            # The key absent reads as null; an answer naming another id or verdict, or a refusal, is attention.
            for rc, answer in ((0, '{"request_id": "other", "verdict": "not-launched"}'),
                               (0, '{"request_id": "wv-t42-rog-1", "verdict": "fail"}'),
                               (1, "UNREACHED-LEG REFUSED: a leg of wv-t42-rog-1 was released to its box; nothing concluded")):
                with self.subTest(answer=answer):
                    self.resumes += 1
                    self.message = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":4}\n'
                    self.rc["execution conclude --unreached-leg"] = rc
                    self.out["execution conclude --unreached-leg"] = answer
                    out = self.once()[1]
                    self.assertIn("wv-t42-rog-1's leg ended unreachable (exit 4, no observed_sha), and `execution conclude"
                                  " --unreached-leg` did not conclude it not-launched", out)
                    if rc:
                        self.assertIn("released to its box", out)
                    self.assertNotIn("unstick", [c[0] for c in self.calls])

    def test_an_unreached_leg_beside_a_review_request_keeps_its_advice(self) -> None:
        self.message = f'EXECUTION_RESULT {{"request_id":"r","run":"/runs/7","exit":4,"observed_sha":null}}\nREVIEW_REQUEST 7 {A}\n'
        self.out["execution conclude --unreached-leg"] = '{"request_id": "r", "verdict": "not-launched"}'
        with self.world():
            self.once()
            self.reviewed("at-open", text="the review\n")
            self.once()
            with open(self.calls[-1][4]) as f:
                self.assertEqual(f.read(), "EXECUTION_CONCLUDED r not-launched\n\nA not-launched request ran nothing: if you still need its run,"
                                           " send a new EXECUTION_REQUEST under a new request id.\n\nthe review\n")

    def test_only_an_integer_exit_4_with_no_observed_sha_is_read_as_unreached(self) -> None:
        # A runner that really exited 4 reports its SHA and is concluded off its run, as before; a
        # string exit, another status with a null SHA, and a malformed SHA keep today's readings.
        self.out["execution conclude --from-run"] = '{"verdict": "fail"}'
        with self.world():
            self.message = f'EXECUTION_RESULT {{"request_id":"r","run":"/runs/7","exit":4,"observed_sha":"{A}"}}\n'
            self.once()
            self.assertEqual(self.calls[1][:3], ["execution", "conclude", "--from-run"])
            for line in ('{"request_id":"r","run":"/runs/7","exit":"4","observed_sha":null}',
                         '{"request_id":"r","run":"/runs/7","exit":1,"observed_sha":null}',
                         '{"request_id":"r","run":"/runs/7","exit":4,"observed_sha":"abc"}',
                         '{"request_id":"r","run":"runs/7","exit":4,"observed_sha":null}'):
                with self.subTest(line=line):
                    self.resumes += 1
                    self.message = f"EXECUTION_RESULT {line}\n"
                    self.assertIn("names no request_id, absolute run and 40-hex observed_sha", self.once()[1])
                    self.assertNotIn("--unreached-leg", [w for c in self.calls for w in c])

    def test_a_mixed_turn_concludes_up_to_its_first_refusal_and_resumes_nobody(self) -> None:
        self.message = ('EXECUTION_RESULT {"request_id":"a","run":"/runs/7","exit":4,"observed_sha":null}\n'
                        f'EXECUTION_RESULT {{"request_id":"b","run":"/runs/8","exit":0,"observed_sha":"{A}"}}\n')
        self.out["execution conclude --unreached-leg"] = '{"request_id": "a", "verdict": "not-launched"}'
        self.rc["execution conclude --from-run"] = 1
        self.rc["execution conclude --from-bg-run"] = 1
        with self.world():
            out = self.once()[1]
        self.assertEqual([c[:3] for c in self.calls[1:]], [["execution", "conclude", "--unreached-leg"],
                                                          ["execution", "conclude", "--from-run"],
                                                          ["execution", "conclude", "--from-bg-run"]])
        self.assertIn("b could not be concluded off /runs/8", out)
        self.assertNotIn("unstick", [c[0] for c in self.calls])

    def test_an_unreached_conclusion_that_loses_the_lease_stops_the_driver(self) -> None:
        self.message = 'EXECUTION_RESULT {"request_id":"x","run":"/runs/7","exit":4,"observed_sha":null}\n'
        self.rc["execution conclude --unreached-leg"] = 6
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 1, out)
        self.assertIn("DRIVE STOPPED", out)

    def test_result_lease_loss_stops_at_conclusion_or_resume(self) -> None:
        self.message = f'EXECUTION_RESULT {{"request_id":"x","run":"/runs/7","observed_sha":"{A}"}}\n'
        self.out["execution conclude --from-run"] = '{"verdict":"pass"}'
        with self.world():
            for step in ("execution conclude --from-run", "unstick"):
                with self.subTest(step=step):
                    self.resumes += 1
                    self.rc = {step: 6}
                    rc, out = self.once()
                    self.assertEqual(rc, 1, out)
                    self.assertIn("DRIVE STOPPED", out)
                    self.assertEqual(self.calls[-1][:len(step.split())], step.split())

    def refuse(self, form: str, refusal: execution.Refusal | None) -> None:
        """The next ``conclude <form>`` refused as the real one is: its text on stdout, NO RUN RECORD on stderr."""
        assert refusal is not None
        key = f"execution conclude {form}"
        self.rc[key], self.out[key] = refusal.rc, refusal.text + "\n"
        self.out[key + " stderr"] = execution.NO_RECORD + "\n" if refusal.no_record else ""

    def test_four_with_a_sha_and_no_end_leaves_the_worker_at_attention(self) -> None:
        self.message = f'EXECUTION_RESULT {{"request_id":"req-1","run":"/runs/run-3","exit":4,"observed_sha":"{A}"}}\n'
        self.refuse("--from-run", execution.Refusal("no test record", 1, True))
        refusal = bg_conclude(bg_text(said="rc=4"))
        assert isinstance(refusal, execution.Refusal)
        self.refuse("--from-bg-run", refusal)
        with self.world():
            out = self.once()[1]
            self.assertIn(refusal.text, out)
            self.assertIn("worker was NOT resumed", out)
            self.assertNotIn("unstick", [c[0] for c in self.calls])

    def test_a_refused_record_keeps_its_reason_and_no_directory_is_blamed(self) -> None:
        """#2299, the sighting: the worker named the hold's record, sound but for its dirty tree."""
        where = "/scratch/t20b/runs/run-4/confirmation"
        self.message = f'EXECUTION_RESULT {{"request_id":"wv-t42-rog-1","run":"{where}","exit":0,"observed_sha":"{A}"}}\n'
        held = run_record(held="1", runner="none", outcome="exited", hrequest="-", dirty="1", launched=A)
        self.refuse("--from-run", execution.from_run_refusal(held, where, "rog", A))
        inner = execution.bg_run_facts(bg_text(wait="5", said="DIED", hold="self"))
        assert inner is not None
        self.refuse("--from-bg-run", execution.hold_record_refusal(inner, where))
        with self.world():
            out = self.once()[1]
            with open(f"{self.wavedir}/logs/attention.jsonl") as f:
                told = json.loads(f.read().splitlines()[-1])
        self.assertEqual(set(told), {"at", "task", "turn", "session", "why", "file"})
        self.assertIn(told["why"], out)
        self.assertEqual(told["why"], (
            f"wv-t42-rog-1 could not be concluded off {where} (--from-run exit 1: FROM-RUN REFUSED: {where}/dirty lists 1"
            f" uncommitted path(s) at launch: the run tested {A} plus those edits, so it is not evidence for {A}; conclude it"
            f" with a JSON payload whose evidence says so; --from-bg-run exit 1: FROM-BG-RUN REFUSED: {where} is an `execution"
            " hold --record` record, not a bg-run.sh directory: --from-run reads it); worker was NOT resumed: reconcile this"
            " completed run and conclude it by hand; do not rerun this completed command"))

    def test_only_two_readers_that_find_no_record_blame_the_directory(self) -> None:
        self.message = 'EXECUTION_RESULT {"request_id":"r","run":"/runs/7","exit":0,"observed_sha":"' + A + '"}\n'
        no, other = execution.Refusal("X REFUSED: no record", 1, True), execution.Refusal("X REFUSED: another cause", 1)
        with self.world():
            for first, second, blamed in ((no, no, True), (no, other, False), (other, no, False), (other, other, False)):
                with self.subTest(first=first, second=second):
                    self.resumes += 1
                    self.refuse("--from-run", first)
                    self.refuse("--from-bg-run", second)
                    out = self.once()[1]
                    self.assertIn(f"(--from-run exit 1: {first.text}; --from-bg-run exit 1: {second.text})", out)
                    self.assertEqual("report that record's directory as run" in out, blamed)

    def test_a_run_not_started_yet_is_no_wrong_directory(self) -> None:
        """#2299: `bg-run.sh spawn` can answer before the pid is published; only a plain directory is blamed."""
        self.message = 'EXECUTION_RESULT {"request_id":"r","run":"/runs/7","exit":0,"observed_sha":"' + A + '"}\n'
        self.refuse("--from-run", execution.run_unfinished({"dir": "1", "missing": "exit", "part": "0"}, "/runs/7", "rog"))
        with self.world():
            for made, blamed in (("1", False), ("0", True)):
                self.resumes += 1
                facts = execution.bg_run_facts(bg_text(wait="4", said="STARTING", made=made))
                assert facts is not None
                verdict = execution.bg_run_verdict(facts, "/runs/7", "rog")
                assert isinstance(verdict, execution.Refusal)
                self.refuse("--from-bg-run", verdict)
                out = self.once()[1]
                self.assertIn("bg-run.sh wait: STARTING", out)
                self.assertEqual("report that record's directory as run" in out, blamed, made)

    def test_an_answer_with_no_verdict_is_not_quoted_as_a_refusal(self) -> None:
        self.message = 'EXECUTION_RESULT {"request_id":"r","run":"/runs/7","exit":0,"observed_sha":"' + A + '"}\n'
        self.out["execution conclude --from-run"] = '{"state": "concluded"}\n'
        with self.world():
            out = self.once()[1]
        self.assertIn("(--from-run exit 0: its answer names no verdict)", out)
        self.assertNotIn("report that record's directory as run", out)

    def test_a_refusal_is_one_whole_line_of_the_readers_own(self) -> None:
        def of(out: str, err: str) -> str:
            return wavedrive.refusal_of(wavedrive.Answer(1, out, err))

        self.assertEqual(of("FROM-RUN REFUSED: /r/head holds 'a\nb', no\n\n", "noise\n"), "FROM-RUN REFUSED: /r/head holds 'a b', no")
        self.assertEqual(of("", f"warned\nEXECUTION REFUSED: assignment already concluded\n{execution.NO_RECORD}\n"),
                         "EXECUTION REFUSED: assignment already concluded")
        self.assertEqual(of("\n", ""), "it said nothing")
        # The registry's reply cut off by a dropped connection, then what it means.
        partial = json.dumps([{"request_id": f"r-{i}", "state": "launching"} for i in range(200)], indent=2)[:9000] + "\n"
        lost = "EXECUTION UNREACHABLE rog: outcome unknown; reconcile before retrying dispatch"
        self.assertEqual(of(partial + lost + "\n", ""), lost)
        self.assertEqual(of(partial, f"noise\n{lost}\n"), lost)
        # Whole, whichever side of the reason a long path stands on.
        where = "/s" + "/long" * 800
        dirty = execution.from_run_refusal(run_record(dirty="1", launched=A), where, "rog", A)
        assert dirty is not None
        for text in (dirty.text, f"FROM-BG-RUN UNREACHABLE rog: nothing concluded (no --box: {where} is looked for on rog and mac)"):
            self.assertEqual(of(text, ""), text)
        self.assertEqual(of("a\tb", ""), "a\\u0009b")

    def test_a_plain_result_directory_tells_the_coordinator_what_to_relay(self) -> None:
        self.message = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/scratch/runs","exit":0,"observed_sha":"' + A + '"}\n'
        self.refuse("--from-run", execution.run_unfinished({"dir": "1", "missing": "exit", "part": "0"}, "/scratch/runs", "rog"))
        plain = execution.bg_run_facts(bg_text(wait="4", said="STARTING", made="0"))
        assert plain is not None
        verdict = execution.bg_run_verdict(plain, "/scratch/runs", "rog")
        assert isinstance(verdict, execution.Refusal)
        self.refuse("--from-bg-run", verdict)
        with self.world():
            out = self.once()[1]
            self.assertIn("worker was NOT resumed", out)
            self.assertIn("reconcile this completed run and conclude it by hand", out)
            self.assertIn("relay to the worker", out)
            self.assertIn("bg-run.sh new/start", out)
            self.assertIn("report that record's directory as run", out)
            self.assertIn("tools/test-run.sh paths run last when the assignment itself is the project runner", out)
            self.assertNotIn("unstick", [c[0] for c in self.calls])

    def test_a_review_runs_beside_the_driver_and_its_message_resumes_the_worker(self) -> None:
        self.message = f"The PR is open.\n\nREVIEW_REQUEST 7 {A}\n"
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.calls[1], ["bg-run.sh", "spawn", f"{self.wavedir}/logs/drive-runs", "--", wavedrive.shim(self.cfg), "--lease-status",
                                             "wave", "review", self.path, "t42", "7", A, "--kind", "at-open", "--issue", "42", *ASKED])
            self.assertIn(f"review reviewing: wave review at-open of #7 at {A[:8]} started in {self.runs}", out)
            self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "RUNNING after 1 s of --within 1\n", 3
            self.assertEqual((self.once()[1], self.calls), ("", [["bg-run.sh", "wait", self.runs, "--within", "1"]]))
            message = self.review_log("confirm")
            self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "rc=0 (finished earlier, at 12:00)\n", 0
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", message])
            self.assertIn("review answered: decision=confirm, resumed with", out)
            self.assertEqual((self.once()[1], self.calls), ("", []))
            # The worker rebuts and asks for a confirm at the same head, twice: each says when it asked.
            self.message = f"Rebutted.\nCONFIRM_REQUEST 7 {A}\n"
            for turn, asked in ((1, "1970-01-01T00:17:37Z"), (2, "1970-01-01T00:18:37Z")):
                self.resumes, self.clock = turn, self.clock + 60
                self.once()
                self.assertEqual(self.calls[1][-2:], ["--asked", asked])
                self.assertIn("confirm", self.calls[1])
                self.review_log("findings", "confirm")
                self.assertIn("confirm answered: decision=findings", self.once()[1])
        self.assertEqual(self.attention(), [])

    def test_a_marker_that_links_the_waves_pull_request_is_answered_as_its_number_is(self) -> None:
        """ludics#2258. GitHub reads an owner and a repository without case, so the driver does too."""
        with self.world():
            for turn, (word, link, kind) in enumerate((("REVIEW", "https://github.com/o/staging/pull/7", "at-open"),
                                                       ("CONFIRM", "https://github.com/O/Staging/pull/7", "confirm"))):
                self.resumes, self.message = turn, f"The PR is open.\n\n{word}_REQUEST {link} {A}\n"
                out = self.once()[1]
                self.assertEqual(self.calls[1], ["bg-run.sh", "spawn", f"{self.wavedir}/logs/drive-runs", "--", wavedrive.shim(self.cfg),
                                                 "--lease-status", "wave", "review", self.path, "t42", "7", A, "--kind", kind, "--issue", "42", *ASKED])
                self.assertIn(f"{word.lower()} reviewing: wave review {kind} of #7 at {A[:8]} started in {self.runs}", out)
                self.review_log("findings", kind)
                self.assertIn(f"{word.lower()} answered: decision=findings", self.once()[1])
        self.assertEqual(self.attention(), [])

    def test_a_marker_that_links_another_repositorys_pull_request_is_the_coordinators(self) -> None:
        """ludics#2258: its number is another pull request in the wave's repository. The issues' repository is no exception."""
        with self.world():
            for turn, (word, repository) in enumerate((("REVIEW", "o/other"), ("CONFIRM", "o/up"))):
                self.resumes, self.message = turn, f"{word}_REQUEST https://github.com/{repository}/pull/7 {A}\n"
                kind = word.lower()
                out = self.once()[1]
                self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"]])
                self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: the {kind} marker links pull request 7 of"
                              f" {repository}, and this wave's repository is o/staging: no review started", out)
                self.assertEqual(self.ledger()[-1], (turn, kind, "attention"))
                self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual(len(self.attention()), 2)

    def test_a_review_that_ends_unreadable_or_not_at_all_is_handed_up(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            message = self.review_log("unreadable")
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", message], "the worker is resumed, confirm-first")
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the review ended on no verdict line", out)
            for turn, line, status in ((1, "rc=4\n", 0), (2, "DIED\n", 5), (3, "rc=0\n", 0)):
                self.resumes = turn
                self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "rc=0\n", 0
                self.once()
                self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = line, status
                if turn == 3:
                    os.remove(os.path.join(self.runs, "log"))  # exit 0 and no line of its own
                out = self.once()[1]
                self.assertIn(f"DRIVE ATTENTION t42 turn {turn} session={self.session}: the review did not end with a verdict", out)
                self.assertNotIn("unstick", [c[0] for c in self.calls])
            self.resumes, self.rc["bg-run.sh spawn"] = 4, 1
            self.assertIn("the review could not be started (bg-run.sh spawn exit 1)", self.once()[1])

    def test_failed_review_quoting_lease_words_does_not_stop_the_driver(self) -> None:
        """ludics#1259 / #1297: a failed review log quoting former lease-loss words is attention, not LeaseLost."""
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.out["bg-run.sh wait"] = "rc=0\n"
            self.once()
            os.makedirs(self.runs, exist_ok=True)
            with open(os.path.join(self.runs, "log"), "w") as f:
                f.write("WAVE REVIEW REFUSED fleet: coordinator lease held by session-other\n")
            self.out["bg-run.sh wait"] = "rc=1\n"
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("the review did not end with a verdict", out)

    def test_review_lease_loss_uses_the_completed_command_status(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            self.out["bg-run.sh wait"] = "rc=6 (finished earlier, at 12:00)\n"
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("wave review exit 6", out)
            self.assertTrue(self.review_gated)
            self.assertEqual(self.ledger()[-1], (0, "review", "review-interrupted"))

    def test_restarting_after_review_lease_loss_replays_the_same_round(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            self.review_log("confirm")
            self.once()
            self.resumes = 1
            self.once()
            first = self.calls[-1]
            self.assertEqual(first[-2:], ASKED)
            self.out["bg-run.sh wait"] = "rc=6\n"
            self.assertEqual(self.once()[0], 1)
            self.clock += 600  # a late stream write since: the status line would now name another time
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.calls[-1], first, "the same request, asked when it was asked")
            self.out["bg-run.sh wait"] = "rc=0\n"
            self.assertIn("resumed with", self.once()[1])
            self.assertEqual(self.ledger()[-1], (1, "review", "answered"))

    def test_an_interrupted_review_of_an_older_driver_is_replayed_as_it_was(self) -> None:
        """It kept no time of the request, and this driver has none to give: no flag is a plain replay."""
        self.message = f"CONFIRM_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            first, path = self.calls[-1], os.path.join(self.wavedir, "logs", "drive.jsonl")
            with open(path) as f:
                line = json.loads(f.read())
            os.remove(os.path.join(self.wavedir, "msgs", "t42.w1-42.0199-a.0.asked"))
            with open(path, "w") as f:
                f.write(json.dumps({**line, "status": "review-interrupted"}) + "\n")
            self.once()
            self.assertEqual(self.calls, [first[:-2]])

    def test_a_request_is_dated_by_a_line_that_shows_its_turn_returned_and_its_quiet_time(self) -> None:
        """Any other line is the next tick's: nothing is started on a time it does not say."""
        self.results, self.message, self.rows = 1, f"CONFIRM_REQUEST 7 {A}\n", [row("t42", kind="claude")]
        good = self.status_line()
        with self.world():
            for bad in (good.replace("3s quiet", "?s quiet"), good.replace("IDLE", "RUNNING").replace("EXITED(0)", "RUNNING"),
                        self.status_line(results=2), good.replace("0199-a", "0199-b"), "ssh: no route\n"):
                with self.subTest(bad):
                    self.statuses = [good, good, bad]  # the tick's, its message's, the date's
                    self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["log"]))
            self.statuses = [good.replace("3s quiet", "900s quiet"), good]  # the first line's is the turn's before
            self.once()
            self.assertEqual(self.calls[1][-2:], ASKED)

    def test_no_pr_handback_uses_only_absolute_run_lines(self) -> None:
        with self.world():
            self.message = "HANDBACK t42\nRUN /absolute/run with spaces\nRUN /second\n"
            self.out["board close"] = "BOARD CLOSE done, no PR\n"
            self.assertIn("handback answered", self.once()[1])
            kept = f"{self.wavedir}/handbacks/t42.md"
            self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--no-pr", "--run", "/absolute/run with spaces",
                                             "--run", "/second", "--evidence", f"hand-back {kept}"])
            for turn, text in enumerate(("No run", "RUN relative/path", "text RUN /path"), 1):
                self.resumes, self.message = turn, f"HANDBACK t42\n{text}\n"
                self.assertIn("the hand-back names no PR", self.once()[1])
                self.assertFalse(any(c[:2] == ["board", "close"] for c in self.calls))

    def test_no_pr_handback_trims_trailing_whitespace_on_run_lines(self) -> None:
        with self.world():
            self.message = (
                "HANDBACK t42\n"
                "RUN /abs/path  \n"
                "RUN /absolute/run with spaces  \t\r\n"
                "RUN /kept/backslash\\  \n"
            )
            self.out["board close"] = "BOARD CLOSE done, no PR\n"
            self.assertIn("handback answered", self.once()[1])
            kept = f"{self.wavedir}/handbacks/t42.md"
            self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--no-pr",
                                             "--run", "/abs/path",
                                             "--run", "/absolute/run with spaces",
                                             "--run", "/kept/backslash\\",
                                             "--evidence", f"hand-back {kept}"])
            for turn, text in enumerate(("  RUN /leading", "RUN  /extra", "RUN /  ", "RUN relative/path  "), 1):
                self.resumes, self.message = turn, f"HANDBACK t42\n{text}\n"
                self.assertIn("the hand-back names no PR", self.once()[1])
                self.assertFalse(any(c[:2] == ["board", "close"] for c in self.calls))

    def test_t1357_no_pr_handback_skips_quoted_runs(self) -> None:
        self.message = "HANDBACK t42\nRUN /actual  \t\n```text\nRUN /example\nSee /pull/8\n```\n> RUN /quoted\n"
        self.out["board close"] = "BOARD CLOSE done, no PR\n"
        with self.world():
            self.assertIn("handback answered", self.once()[1])
        kept = f"{self.wavedir}/handbacks/t42.md"
        self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--no-pr", "--run", "/actual",
                                         "--evidence", f"hand-back {kept}"])
        with open(kept, encoding="utf-8") as f:
            self.assertEqual(f.read(), self.message)

    def test_a_hand_back_closes_the_task_and_an_unconfirmed_blocking_review_is_said(self) -> None:
        self.message = "HANDBACK t42\nMerged https://github.com/o/staging/pull/7 at abc. Proposals: ...\n"
        self.out["board close"] = 'BOARD CLOSE wv: "t42" merged o/staging#7 at aaaaaaaaaaaa; 1 standing concluded, 0 already; row set\n'
        with self.world():
            out = self.once()[1]
            kept = f"{self.wavedir}/handbacks/t42.md"
            self.assertEqual(self.calls[1], ["board", "close", "wv", "t42", "--pr", "7", "--evidence", f"hand-back {kept}"])
            with open(kept) as f:
                self.assertEqual(f.read(), self.message)
            self.assertIn('handback answered: BOARD CLOSE wv: "t42" merged o/staging#7', out)
            self.resumes = 1
            self.rc["board close"] = 6
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("board close exit 6", out)
            self.assertEqual([e[0] for e in self.ledger()], [0], "a takeover is no verdict on the turn")
            self.rows = [row("t42", pr="9")]
            self.rc["board close"], self.out["board close"] = 1, "BOARD CLOSE REFUSED wv: \"t42\": o/staging#9 is OPEN, not merged; nothing closed\n"
            out = self.once()[1]
            self.assertEqual(self.calls[1][4:6], ["--pr", "9"], "the row's PR is read before the message's")
            self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: board close refused: BOARD CLOSE REFUSED", out)
            self.rc, self.rows = {}, [row("t42")]
            self.out["board close"] = "BOARD CLOSE wv: closed\n"
            os.makedirs(os.path.join(self.wavedir, "reviews"))

            def record(kind: str, sha: str, decision: str, at: str, comment: str = "https://x/c") -> None:
                with open(os.path.join(self.wavedir, "reviews", f"7-{kind}-{sha[:12]}.json"), "w") as f:
                    json.dump({"decision": decision, "at": at, "sha": sha, "comment": comment}, f)

            def closed(turn: int) -> str:
                self.resumes = turn
                return self.once()[1]

            said = "the hand-back reports #7 merged, with a blocking review and no cleared confirm of the merged head on record"
            record("at-open", A, "confirm", "2026-11-11T10:00:00Z", comment="")
            self.assertIn("handback answered", closed(2), "a dry run's review is no review")
            record("at-open", A, "confirm", "2026-11-11T10:00:00Z")
            out = closed(3)
            self.assertIn(said, out)
            self.assertEqual([c[:2] for c in self.calls if c[0] in ("board", "pr")][-1], ["board", "close"],
                             "the coordinator is told, then the row is closed: a closed row is served no more")
            # A driver killed after the close has told already: the notification does not depend on the ledger.
            self.assertEqual(self.attention()[-1][:len(said)], said)
            self.out["pr"] = B + "\n"
            for turn, (at, comment, sha) in enumerate((("2026-11-11T09:00:00Z", "https://x/c", B),   # cleared before the blocking review
                                                       ("2026-11-11T11:00:00Z", "", B),              # a dry run's clearance
                                                       ("2026-11-11T11:00:00Z", "https://x/c", C)),  # cleared at another head than merged
                                                      start=4):
                for path in glob.glob(os.path.join(self.wavedir, "reviews", "7-confirm-*.json")):
                    os.remove(path)
                record("confirm", sha, "cleared", at, comment)
                self.assertIn(said, closed(turn), (at, comment, sha))
            os.remove(os.path.join(self.wavedir, "reviews", f"7-confirm-{C[:12]}.json"))
            record("confirm", B, "cleared", "2026-11-11T11:00:00Z")
            self.rc["pr"] = 1
            self.assertIn(said, closed(7), "a head GitHub does not answer for is not covered")
            self.rc = {}
            out = closed(8)
            self.assertIn("handback answered", out)
            self.assertIn(["pr", "view", "7", "--repo", "o/staging", "--json"], [c[:6] for c in self.calls])
            record("at-open", C, "merge", "2026-11-11T12:00:00Z")
            self.out["pr"] = "unrelated\n"
            self.assertIn("handback answered", closed(9), "the newest at-open review does not block: nothing to confirm")
            # A blocking round --again set aside is still on the PR: a new round that never posted does not hide it.
            reviews = os.path.join(self.wavedir, "reviews")
            for path in glob.glob(os.path.join(reviews, "7-*.json")):
                os.remove(path)
            with open(os.path.join(reviews, f"7-at-open-{A[:12]}.r1.json"), "w") as f:
                json.dump({"decision": "confirm", "at": "2026-11-11T13:00:00Z", "sha": A, "comment": "https://x/c"}, f)
            record("at-open", A, "merge", "2026-11-11T14:00:00Z", comment="")
            self.assertIn(said, closed(10), "the archived blocking round is the newest posted one")
            # A later confirm round takes an earlier clearance back, at the same head too.
            self.out["pr"] = B + "\n"
            with open(os.path.join(reviews, f"7-confirm-{B[:12]}.r1.json"), "w") as f:
                json.dump({"decision": "cleared", "at": "2026-11-11T15:00:00Z", "sha": B, "comment": "https://x/c"}, f)
            self.assertIn("handback answered", closed(11))
            record("confirm", B, "findings", "2026-11-11T16:00:00Z")
            self.assertIn(said, closed(12), "the newest confirm withholds the clearance")
            self.resumes, self.message = 13, "HANDBACK t42\nNo PR: a measurement task.\n"
            self.assertIn("the hand-back names no PR", self.once()[1])

    def test_measurement_hand_back_enforces_head_bound_clearance_and_forwards_review_flag(self) -> None:
        self.rows = [row("t42", acceptance="measurement")]
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            spawn = [c for c in self.calls if len(c) >= 2 and c[:2] == ["bg-run.sh", "spawn"]]
            self.assertEqual(len(spawn), 1)
            self.assertIn("--acceptance", spawn[0])
            self.assertEqual(spawn[0][spawn[0].index("--acceptance") + 1], "measurement")
        # Hand-back audit for measurement-accepted task:
        self.message = "HANDBACK t42\nMerged https://github.com/o/staging/pull/7.\n"
        self.out["board close"] = "BOARD CLOSE wv: closed\n"
        os.makedirs(os.path.join(self.wavedir, "reviews"), exist_ok=True)
        flag = "the hand-back reports #7 merged (acceptance: measurement)"

        next_id = [10]

        def write_rec(kind: str, sha: str, decision: str, at: str, acceptance: str = "measurement",
                      comment: str = "", suffix: str = "") -> None:
            if not comment:
                next_id[0] += 1
                comment = f"https://github.com/o/staging/pull/7#issuecomment-{next_id[0]}"
            payload: dict[str, Any] = {"decision": decision, "at": at, "sha": sha, "comment": comment}
            if acceptance:
                payload["acceptance"] = acceptance
            with open(os.path.join(self.wavedir, "reviews", f"7-{kind}-{sha[:12]}{suffix}.json"), "w") as f:
                json.dump(payload, f)

        def clear_reviews() -> None:
            for p in glob.glob(os.path.join(self.wavedir, "reviews", "7-*.json")):
                os.remove(p)

        with self.world():
            def closed(turn: int) -> str:
                self.resumes = turn
                return self.once()[1]

            # 1. Zero posted checkpoints -> flagged before board close.
            self.out["pr"] = A + "\n"
            out = closed(1)
            self.assertIn(flag, out)
            self.assertIn("no measurement review checkpoint", out)
            self.assertEqual([c[:2] for c in self.calls if c[0] in ("board", "pr")][-1], ["board", "close"])
            # 2. Ordinary (non-measurement) clean at-open -> flagged.
            write_rec("at-open", A, "merge", "2026-11-29T10:00:00Z", acceptance="")
            self.assertIn(flag, closed(2))
            # 3. Clean measurement at-open at A, PR merged at B (head moved) -> flagged.
            clear_reviews()
            write_rec("at-open", A, "merge", "2026-11-29T10:00:00Z")
            self.out["pr"] = B + "\n"
            out = closed(3)
            self.assertIn(flag, out)
            self.assertIn("moved past the clearing at-open review", out)
            # 4. Clean measurement at-open at A, GitHub unread -> flagged.
            self.rc["pr"] = 1
            out = closed(4)
            self.assertIn(flag, out)
            self.assertIn("could not be read from GitHub", out)
            self.rc = {}
            # 5. Clean measurement at-open at A, PR merged at exact A -> closes cleanly.
            self.out["pr"] = A + "\n"
            self.assertIn("handback answered", closed(5))
            # 6. Clean measurement confirm at B, PR merged at C -> flagged.
            write_rec("confirm", B, "cleared", "2026-11-29T11:00:00Z")
            self.out["pr"] = C + "\n"
            self.assertIn(flag, closed(6))
            # 7. Clean measurement confirm at B, PR merged at B -> closes cleanly.
            self.out["pr"] = B + "\n"
            self.assertIn("handback answered", closed(7))
            # 8. Later blocking confirm at B withdraws clearance -> flagged.
            write_rec("confirm", B, "cleared", "2026-11-29T11:00:00Z", suffix=".r1")
            write_rec("confirm", B, "findings", "2026-11-29T12:00:00Z")
            self.assertIn(flag, closed(8))
            # 9. Manifest alone (board row lacks acceptance) still enforces measurement gate.
            clear_reviews()
            self.rows = [row("t42")]
            os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
            with open(os.path.join(self.wavedir, "prep", "t42.json"), "w") as f:
                json.dump({"task": "t42", "wave": "wv", "acceptance": "measurement"}, f)
            self.assertIn(flag, closed(9))
            # 10. Astra #3: same-second (or --posted recovery) clean confirm posted BEFORE blocking at-open
            # must preserve GitHub comment order (#issuecomment-ID) and flag the merge.
            clear_reviews()
            self.out["pr"] = B + "\n"
            write_rec("confirm", B, "cleared", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-101")
            self.assertIn(flag, closed(10))
            # Even when --posted recovery gave the earlier confirm a later local `at` timestamp:
            clear_reviews()
            write_rec("confirm", B, "cleared", "2026-11-29T10:05:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("at-open", B, "confirm", "2026-11-29T10:01:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-101")
            self.assertIn(flag, closed(11))
            # Control: when the clearing confirm has the higher GitHub comment ID, it clears even in the same second.
            clear_reviews()
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "cleared", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-101")
            self.assertIn("handback answered", closed(12))
            # 11. Astra confirm #3: mixed canonical HTML URL + GitHub REST comment URL at the same timestamp
            # (clean at-open followed by blocking confirm recorded with REST URL) must stay blocked.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://api.github.com/repos/o/staging/issues/comments/101")
            self.assertIn(flag, closed(13))
            # Control: blocking HTML at-open followed by clean REST confirm at the same timestamp clears cleanly.
            clear_reviews()
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "cleared", "2026-11-29T10:00:00Z", comment="https://api.github.com/repos/o/staging/issues/comments/101")
            self.assertIn("handback answered", closed(14))
            # 12. Mixed canonical URL + non-ID URL cannot verify order -> flagged as unverified (fail closed).
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7")
            out = closed(15)
            self.assertIn(flag, out)
            self.assertIn("checkpoint comment order could not be verified", out)
            # 13. Non-ID URLs on a multi-post measurement PR (same or distinct timestamps) -> unverified.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://x/c1")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://x/c2")
            self.assertIn("checkpoint comment order could not be verified", closed(16))
            clear_reviews()
            write_rec("at-open", B, "confirm", "2026-11-29T10:00:00Z", comment="https://x/c1")
            write_rec("confirm", B, "cleared", "2026-11-29T11:00:00Z", comment="https://x/c2")
            self.assertIn("checkpoint comment order could not be verified", closed(17))
            # 14. Duplicate comment IDs -> unverified.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            write_rec("confirm", B, "findings", "2026-11-29T10:00:00Z", comment="https://api.github.com/repos/o/staging/issues/comments/100")
            self.assertIn("checkpoint comment order could not be verified", closed(18))
            # 15. Astra confirm round 3 #6: clean measurement at-open on B followed by an unresolved
            # blocking confirm publication (post_attempted=True, comment="") must flag clearance as unverified.
            clear_reviews()
            write_rec("at-open", B, "merge", "2026-11-29T10:00:00Z", comment="https://github.com/o/staging/pull/7#issuecomment-100")
            with open(os.path.join(self.wavedir, "reviews", f"7-confirm-{B[:12]}.json"), "w") as f:
                json.dump({"decision": "findings", "at": "2026-11-29T10:01:00Z", "sha": B,
                           "comment": "", "acceptance": "measurement", "post_attempted": True}, f)
            out = closed(19)
            self.assertIn(flag, out)
            self.assertIn("an unposted review publication is unresolved", out)
            # Control: a pure dry-run / unattempted confirm (post_attempted absent) does not flag clearance.
            with open(os.path.join(self.wavedir, "reviews", f"7-confirm-{B[:12]}.json"), "w") as f:
                json.dump({"decision": "findings", "at": "2026-11-29T10:01:00Z", "sha": B,
                           "comment": "", "acceptance": "measurement", "dry_run": True}, f)
            self.assertIn("handback answered", closed(20))

    def test_dry_run_cannot_erase_unresolved_confirm_and_hand_back_stays_unverified(self) -> None:
        # Astra confirm round 4 #6: measurement at-open on A -> posted clean confirm on B ->
        # `confirm --again` on B posts a blocker and loses the response (exit 3) -> `at-open --dry-run`
        # on B -> `confirm --dry-run` on B must NOT overwrite the unresolved confirm or its review text,
        # and wavedrive hand-back on B must still flag clearance as unverified.
        repo = os.path.join(self.dir, "repo")
        git("init", "-q", "-b", "main", repo)
        commit = ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m")
        with open(os.path.join(repo, "f.txt"), "w") as f:
            f.write("a\n")
        git("-C", repo, "add", "f.txt")
        git("-C", repo, *commit, "base")
        ha = git("-C", repo, "rev-parse", "HEAD")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "head-b")
        hb = git("-C", repo, "rev-parse", "HEAD")
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"},
                                review={"kind": "claude", "model": "opus", "label": "Claude Opus 5.5"}), f)
        self.rows = [row("t42", acceptance="measurement")]

        def run_rev(verdict: str, head: str, kind: str, *extra: str, post_url: str = "", comment_rc: int = 0) -> tuple[int, str, str]:
            said = REVIEW_TEXT.format(sha8=head[:8], verdict=verdict)
            with (FakeTool("gh") as gh, FakeTool("claude") as cl,
                  mock.patch.object(wavereview, "anchor_gate", return_value=0)):
                gh.route((When(prefix=("pr", "view")), Answer(stdout=json.dumps({"state": "OPEN", "headRefOid": head}))), NO_SCOPE,
                         (When(prefix=("api", "--method", "GET")), Answer(stdout="[]\n")))
                cl.script(Answer(stdout=json.dumps({"type": "result", "is_error": False, "result": said})))

                def helper_run(argv: list[str], **_: Any) -> Done:
                    if len(argv) >= 2 and argv[1] == "comment":
                        return Done(comment_rc, post_url + "\n" if comment_rc == 0 else "")
                    return Done(0, "")

                with mock.patch.object(wavereview, "run", side_effect=helper_run):
                    return captured(wavereview.cmd_review, self.cfg,
                                    [self.path, "t42", "7", head, "--kind", kind, "--acceptance", "measurement", *extra])

        # 1. Measurement at-open on A (#100) and posted clean confirm on B (#101).
        rc, out, err = run_rev("VERDICT: clean", ha, "at-open", post_url="https://github.com/o/staging/pull/7#issuecomment-100")
        self.assertEqual(rc, 0, out + err)
        rc, out, err = run_rev("VERDICT: clean", hb, "confirm", post_url="https://github.com/o/staging/pull/7#issuecomment-101")
        self.assertEqual(rc, 0, out + err)
        # 2. `confirm --again` on B hits exit 3 with a blocking verdict (archived clean confirm is `.r1.json`).
        rc, out, err = run_rev("VERDICT: blocking (1 blocking, 0 suggestions)", hb, "confirm", "--again", comment_rc=3)
        self.assertEqual(rc, 4, out + err)
        confirm_json = os.path.join(self.wavedir, "reviews", f"7-confirm-{hb[:12]}.json")
        confirm_md = os.path.join(self.wavedir, "reviews", f"7-confirm-{hb[:12]}.md")
        with open(confirm_md, encoding="utf-8") as f:
            before_md = f.read()
        with open(confirm_json, encoding="utf-8") as f:
            before_rec = json.load(f)
        self.assertTrue(before_rec.get("post_attempted"))
        self.assertEqual(before_rec.get("comment"), "")
        self.assertIn("VERDICT: blocking (1 blocking, 0 suggestions)", before_md)
        # 3. `at-open --dry-run` on B, then `confirm --dry-run` on B -> must refuse without overwriting.
        rc, out, err = run_rev("VERDICT: clean", hb, "at-open", "--dry-run")
        self.assertEqual(rc, 0, out + err)
        rc, out, err = run_rev("VERDICT: clean", hb, "confirm", "--dry-run")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("has an ambiguous publication", out)
        with open(confirm_md, encoding="utf-8") as f:
            self.assertEqual(f.read(), before_md, "unresolved blocking confirm review text must be preserved")
        with open(confirm_json, encoding="utf-8") as f:
            after_rec = json.load(f)
        self.assertTrue(after_rec.get("post_attempted"))
        self.assertEqual(after_rec.get("comment"), "")
        # 4. Hand-back on B must still flag clearance as unverified (not cleared by archived `.r1.json`).
        self.message = "HANDBACK t42\nMerged https://github.com/o/staging/pull/7.\n"
        self.out["board close"] = "BOARD CLOSE wv: closed\n"
        self.out["pr"] = hb + "\n"
        with self.world():
            hb_out = self.once()[1]
        self.assertIn("the hand-back reports #7 merged (acceptance: measurement)", hb_out)
        self.assertIn("an unposted review publication is unresolved", hb_out)

    def test_what_no_marker_answers_is_attention_and_what_is_not_a_state_is_read_again(self) -> None:
        with self.world():
            self.message = "NEEDS_DESIGN the solver needs a replay search; options A, B, C\n"
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: no marker this driver answers; the last line starts 'NEEDS_DESIGN'"
                          f" ({self.wavedir}/msgs/t42.w1-42.0199-a.0.md)", out)
            self.assertEqual([c[0] for c in self.calls], ["log"], "nothing is answered")
            self.resumes, self.rc["log"] = 1, 1
            self.assertIn("the turn ended with no final message (NO RESULT far/w1-42", self.once()[1])
            self.resumes, self.rc, self.state = 2, {}, "ORPHANED"
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: the worker is ORPHANED on far, no returned turn", self.once()[1])
            self.resumes = 3
            transients: list[tuple[dict[str, int], dict[str, str]]] = [({"status": 4}, {}), ({}, {"status": "ssh: connection reset\n"}),
                                                                       ({}, {"status": ""}), ({"log": 4}, {})]
            for codes, said in transients:
                self.rc, self.out, self.state = dict(codes), dict(said), "EXITED(0)"
                self.assertEqual(self.once(), (0, ""), (codes, said))
        self.assertEqual([e[0] for e in self.ledger()], [0, 1, 2], "a transient read records nothing")

    def test_a_lost_lease_ends_the_driver_and_a_stop_file_or_a_second_driver_too(self) -> None:
        self.message = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
        self.rc["execution assign"] = wavedrive.LEASE_LOST_STATUS
        self.out["execution assign stderr"] = "EXECUTION REFUSED fleet: coordinator lease held by session-other\n"
        self.assign_status = {"lease_lost": "the run of x"}
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 1)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost (execution assign exit 6: the lease refused the run of x)", out)
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "a takeover is no turn's verdict")
            self.rc, self.out = {}, {"execution assign": "EXECUTION_ASSIGNED x\n"}
            naps: list[float] = []

            def nap(seconds: float) -> None:
                naps.append(seconds)
                open(os.path.join(self.wavedir, "drive.stop"), "w").close()

            with mock.patch.object(wavedrive, "sleep", side_effect=nap):
                rc, out, _ = captured(wavedrive.cmd_drive, self.cfg, [self.path, "--poll", "7"])
            self.assertEqual((rc, naps), (0, [7]))
            self.assertTrue(out.endswith(f"DRIVE STOPPED wv: stop file {self.wavedir}/drive.stop\n"), out)
            os.remove(os.path.join(self.wavedir, "drive.stop"))
            with open(os.path.join(self.wavedir, "logs", "drive.lock"), "a") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX)
                for verb, args in ((wavedrive.cmd_drive, [self.path, "--once"]), (wavedrive.cmd_turn, [self.path, "t42"])):
                    rc, out, _ = captured(verb, self.cfg, args)
                    self.assertEqual(rc, 1)
                    self.assertIn("DRIVE REFUSED wv: another driver holds", out)
            self.resumes = 1
            rc, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE t42 turn 1: request answered", out)
            rc, out, _ = captured(wavedrive.cmd_turn, self.cfg, [self.path, "t9"])
            self.assertEqual(rc, 1)
            self.assertIn("DRIVE REFUSED wv: t9 is no live CLI worker's task on the board", out)
        for verb, args, why in ((wavedrive.cmd_drive, [self.path, "--poll", "0"], "takes --poll <whole seconds> and --once"),
                                (wavedrive.cmd_drive, [], "name the wave file"), (wavedrive.cmd_turn, [self.path], "name the wave file and the task")):
            rc, _, err = captured(verb, self.cfg, args)
            self.assertEqual(rc, 2)
            self.assertIn(why, err)


class DriveConcluded(DriveCase):
    """A RECORD ALREADY CONCLUDED (ludics#2372): the driver's conclusions and its read of a record, on a real registry."""

    class Killed(BaseException):
        """The driver's process ends here."""

    def setUp(self) -> None:
        super().setUp()
        self.root = tempfile.mkdtemp(dir=self.dir)
        self.found: dict[str, str] = {}  # what a run's own record reads as, by request (else pass)
        self.kill = ""  # the command (or the request it names) the driver is killed at, once
        self.evidence = "read off the run"
        self.plain: Done | None = None  # the plain listing's answer in place of the registry's

    def anchor(self, action: str, payload: object) -> tuple[int, str, str]:
        return registry_call(self.root, action, payload, boxes="far", slots="far=20")

    def outstanding(self, *requests: str, at: str = A, wave: str = "wv", worker: str = "w1-42") -> None:
        for name in requests:
            rc, _, err = self.anchor("run", request(name, wave=wave, worker=worker, agent_host="far", execution_host="far", requested_revision=at))
            self.assertEqual(rc, 0, err)

    def reading(self, name: str, sha: str = A) -> dict[str, str]:
        """The payload ``conclude --from-run`` composes off the run's own record."""
        verdict, log = self.found.get(name, "pass"), f"/runs/{name}/log"
        ran = {} if verdict == "not-launched" else {"observed_sha": sha, "remote_checkout": "/w", "handle": f"test-run:/runs/{name}"}
        return {"request_id": name, "verdict": verdict, "log": log, "evidence": self.evidence, **ran}

    def by_hand(self, name: str, verdict: str, sha: str = A, same: bool = False) -> None:
        """The coordinator's own conclusion of a run, off another form of it, or (``same``) just as the driver reads it."""
        if same:
            self.found[name] = verdict
            self.assertEqual(self.anchor("conclude", self.reading(name, sha))[0], 0)
            return
        ran = {} if verdict == "not-launched" else {"observed_sha": sha, "remote_checkout": "/w", "handle": f"bg-run:far:/bg/{name}"}
        rc, _, err = self.anchor("conclude", {"request_id": name, "verdict": verdict, "log": "far:/bg/log", "evidence": "by hand", **ran})
        self.assertEqual(rc, 0, err)

    def state_of(self, name: str) -> tuple[str, str]:
        [record] = [r for r in json.loads(self.anchor("list", {})[1]) if r["request_id"] == name]
        return record["state"], record.get("verdict", "")

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        got = super().execute(argv, timeout)
        call = self.calls[-1] if self.calls else []
        if call[:2] == ["execution", "conclude"] and "conclude" in argv:
            form, name, sha = call[2], call[5], call[7]
            if name == self.kill:
                self.kill = ""
                raise self.Killed
            if form == "--from-bg-run":
                return 1, "FROM-BG-RUN REFUSED: a test-run record\n", ""
            return self.anchor("conclude", self.reading(name, sha))
        if call[:1] == ["unstick"] and "unstick" in argv and self.kill == "unstick" or call[:2] == ["bg-run.sh", "spawn"] and self.kill == "spawn":
            self.kill = ""
            raise self.Killed
        return got

    def listing(self, _cfg: Any, _waiter: Any, options: Any, *, timeout: float | None = None) -> Done:
        if "pending" in options:
            return super().listing(_cfg, _waiter, options, timeout=timeout)
        self.assertEqual((options, timeout), ({"compact": True}, wavedrive.REGISTRY_WAIT))
        return self.plain or Done(*self.anchor("list", options)[:2])

    @staticmethod
    def result(name: str, status: str = '"exit":0,') -> str:
        return f'EXECUTION_RESULT {{"request_id":"{name}","run":"/runs/{name}",{status}"observed_sha":"{A}"}}\n'

    def told(self) -> list[str]:
        """The message of each unstick since the last ``once`` began."""
        texts: list[str] = []
        for call in self.calls:
            if call[0] == "unstick":
                with open(call[4], encoding="utf-8") as f:
                    texts.append(f.read())
        return texts

    def test_a_record_concluded_at_the_answers_commit_gives_its_verdict(self) -> None:
        cases = (("pass", '"exit":0,'), ("fail", '"exit":1,'), ("timeout", '"exit":124,'), ("cancelled", '"exit":1,'), ("pass", ""), ("fail", '"exit":null,'))
        with self.world():
            for (verdict, status), same in itertools.product(cases, (False, True)):
                with self.subTest(verdict=verdict, status=status, same=same):
                    self.resumes += 1
                    name = f"r{self.resumes}"
                    self.outstanding(name)
                    self.by_hand(name, verdict, same=same)
                    self.message = self.result(name, status)
                    self.assertIn(f"result answered: EXECUTION_CONCLUDED {name} {verdict}", self.once()[1])
                    self.assertEqual(self.told(), [f"EXECUTION_CONCLUDED {name} {verdict}\n\nContinue with your task.\n"])
        self.assertEqual(self.attention(), [])

    def test_a_turn_with_one_result_already_concluded_concludes_the_other_and_resumes_once(self) -> None:
        with self.world():
            for order in ((0, 1), (1, 0)):
                with self.subTest(order=order):
                    self.resumes += 1
                    shut, open_ = f"shut{self.resumes}", f"open{self.resumes}"
                    self.outstanding(shut, open_)
                    self.by_hand(shut, "pass")
                    self.found[open_] = "fail"
                    turn = [(self.result(shut), f"EXECUTION_CONCLUDED {shut} pass"),
                            (self.result(open_, '"exit":2,'), f"EXECUTION_CONCLUDED {open_} fail")]
                    self.message = "".join(turn[k][0] for k in order)
                    self.once()
                    self.assertEqual(self.told(), ["\n".join(turn[k][1] for k in order) + "\n\nContinue with your task.\n"])
                    self.assertEqual(self.state_of(open_), ("concluded", "fail"))
        self.assertEqual(self.attention(), [])

    def test_a_record_that_does_not_answer_the_result_is_attention_naming_both(self) -> None:
        """Whichever way the record was concluded: with other evidence (refused), or as the driver reads it (a retry)."""
        mine = ("wv", "w1-42")
        cases = (("pass", B, 0, mine), ("fail", A, 0, mine), ("timeout", A, 0, mine), ("cancelled", A, 0, mine), ("pass", A, 1, mine),
                 ("not-launched", A, 1, mine), ("pass", A, 0, ("wv", "w1-43")), ("pass", A, 0, ("other", "w1-42")))
        with self.world():
            for (verdict, sha, status, (wave_name, worker)), same in itertools.product(cases, (False, True)):
                if same and sha != A:
                    continue  # the driver's payload names the answer's commit, so no retry is at another
                with self.subTest(verdict=verdict, sha=sha, status=status, wave=wave_name, worker=worker, same=same):
                    self.resumes += 1
                    name = f"r{self.resumes}"
                    self.outstanding(name, at=sha, wave=wave_name, worker=worker)
                    self.outstanding(f"{name}-next")
                    self.by_hand(name, verdict, sha, same)
                    self.message = self.result(name, f'"exit":{status},') + self.result(f"{name}-next")
                    self.once()
                    said, at = self.attention()[-1], "no commit" if verdict == "not-launched" else sha
                    self.assertIn("(--from-run exit 0: this conclusion was already on record)" if same else
                                  "(--from-run exit 1: EXECUTION REFUSED: assignment already concluded; --from-bg-run exit 1: ", said)
                    self.assertIn(f"); its record is already concluded {verdict} at {at} (worker {worker} of wave {wave_name}), and the answer says exit"
                                  f" {status} at {A}; worker was NOT resumed: a concluded record does not change, so find out which of the two holds,"
                                  " conclude the turn's results after it, and resume the worker by hand with every result's verdict;", said)
                    self.assertEqual((self.told(), self.state_of(f"{name}-next")[0]), ([], "launching"))

    def test_a_record_that_cannot_be_read_is_attention(self) -> None:
        self.outstanding("r", "next")
        self.by_hand("r", "pass")
        self.message = self.result("r") + self.result("next")
        with self.world():
            for answer in (Done(4, ""), Done(124, ""), Done(0, "not json"), Done(0, '{"records":[]}')):
                with self.subTest(answer=answer):
                    self.resumes, self.plain = self.resumes + 1, answer
                    self.once()
                    said = self.attention()[-1]
                    self.assertIn(f"; its record could not be read either, and the answer says exit 0 at {A}; worker was NOT resumed: read its record"
                                  " once the registry answers (fleet-worker.sh execution list); if it is concluded, hold it against that answer,"
                                  " else reconcile this completed run and conclude it by hand", said)
                    self.assertIn("; then conclude the turn's results after it, and resume the worker by hand with every result's verdict;", said)
                    self.assertEqual((self.told(), self.state_of("next")[0]), ([], "launching"))

    def test_the_drivers_own_conclusion_keeps_the_runs_verdict_and_is_on_record_after_a_stop(self) -> None:
        """A runner's sentinel can fail a run whose worker saw exit 0; a restarted driver cannot tell who concluded it."""
        with self.world():
            for stopped in (False, True):
                with self.subTest(stopped=stopped):
                    self.resumes += 1
                    name, after = f"r{self.resumes}", f"after{self.resumes}"
                    self.outstanding(name, after)
                    self.found[name] = "fail"
                    self.message = self.result(name) + self.result(after)
                    if stopped:
                        self.kill = after
                        with self.assertRaises(self.Killed):
                            self.once()
                    self.once()
                    self.assertEqual(len(self.told()), 0 if stopped else 1)
        [said] = self.attention()
        self.assertIn(f"its record is already concluded fail at {A}", said)

    def test_a_driver_stopped_between_two_results_loses_none_and_resumes_once(self) -> None:
        with self.world():
            for evidence in ("read off the run", "read again, worded otherwise"):
                with self.subTest(evidence=evidence):
                    self.resumes += 1
                    one, two = f"one{self.resumes}", f"two{self.resumes}"
                    self.outstanding(one, two)
                    self.message = self.result(one) + self.result(two)
                    self.evidence, self.kill = "read off the run", two
                    with self.assertRaises(self.Killed):
                        self.once()
                    self.assertEqual((self.state_of(one)[0], self.state_of(two)[0], self.told()), ("concluded", "launching", []))
                    self.evidence = evidence
                    self.once()
                    self.assertEqual(self.told(), [f"EXECUTION_CONCLUDED {one} pass\nEXECUTION_CONCLUDED {two} pass\n\nContinue with your task.\n"])
                    self.once()
                    self.assertEqual(self.calls, [], "answered: read no more")
        self.assertEqual(self.attention(), [])

    # THE PAIR (the header, ludics#2415): results, then one review request.
    ASKS = (("REVIEW", "review", "at-open"), ("CONFIRM", "confirm", "confirm"))

    def verbs(self) -> list[str]:
        return [" ".join(c[:2]) if c[0] in ("execution", "bg-run.sh") else c[0] for c in self.calls]

    def test_results_then_a_review_request_are_answered_in_order_by_one_message(self) -> None:
        answer = f"REVIEW_POSTED 7 {A}\nVERDICT: blocking\n"
        with self.world():
            for word, name, kind in self.ASKS:
                with self.subTest(word=word):
                    self.resumes += 1
                    one, two = f"one{self.resumes}", f"two{self.resumes}"
                    self.outstanding(one, two)
                    self.found[two] = "fail"  # a run's verdict stops nothing
                    self.message = f"Both ended.\n{self.result(one)}{self.result(two, '"exit":1,')}\nThe PR cites them.\n{word}_REQUEST 7 {A}\n\n"
                    out = self.once()[1]
                    self.assertEqual(self.verbs(), ["log", "execution conclude", "execution conclude", "bg-run.sh new", "bg-run.sh spawn"])
                    self.assertEqual(self.calls[-1][2:7], ["--in", self.runs, "--", wavedrive.shim(self.cfg), "--lease-status"])
                    self.assertEqual(self.calls[-1][7:], ["wave", "review", self.path, "t42", "7", A, "--kind", kind, "--issue", "42", *ASKED])
                    self.assertEqual(self.ledger()[-2:], [(self.resumes, name, "concluded"), (self.resumes, name, "concluded-reviewing")], out)
                    self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"] = "RUNNING after 1 s of --within 1\n", 3
                    self.assertEqual((self.once()[1], self.verbs()), ("", ["bg-run.sh wait"]))
                    del self.out["bg-run.sh wait"], self.rc["bg-run.sh wait"]
                    self.reviewed(kind)
                    self.assertIn(f"{name} answered: decision=confirm, resumed with", self.once()[1])
                    self.assertEqual(self.told(), [f"EXECUTION_CONCLUDED {one} pass\nEXECUTION_CONCLUDED {two} fail\n\n{answer}"])
                    self.assertEqual(tally.classify(self.told()[0])[0], "routine_answers")
                    self.assertEqual((self.once()[1], self.calls), ("", []), "answered: read no more")
        self.assertEqual(self.attention(), [])

    def test_a_pair_not_dated_yet_is_the_next_ticks_with_nothing_concluded(self) -> None:
        self.outstanding("r")
        self.message = f"{self.result('r')}REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.statuses = [self.status_line(), self.status_line().replace("3s quiet", "? quiet")]
            self.once()
            self.assertEqual((self.verbs(), self.state_of("r")[0]), (["log"], "launching"))
            self.once()
            self.assertEqual((self.verbs()[-1], self.state_of("r")[0]), ("bg-run.sh spawn", "concluded"))

    def test_a_driver_stopped_inside_the_pair_concludes_nothing_twice_and_still_reviews(self) -> None:
        """Killed between the results, and between the last conclusion and the review's start."""
        with self.world():
            for (word, name, kind), at in itertools.product(self.ASKS, ("two", "spawn")):
                with self.subTest(word=word, at=at):
                    self.resumes += 1
                    one, two = f"one{self.resumes}", f"two{self.resumes}"
                    self.outstanding(one, two)
                    if at == "spawn":
                        self.found[two] = "fail"  # against the answer's exit 0: read again, it would be attention
                    self.message, self.kill = f"{self.result(one)}{self.result(two)}{word}_REQUEST 7 {A}\n", two if at == "two" else at
                    with self.assertRaises(self.Killed):
                        self.once()
                    self.assertEqual(self.state_of(two)[0], "launching" if at == "two" else "concluded")
                    self.once()
                    self.assertEqual(self.verbs(), [*(["log", "execution conclude", "execution conclude", "bg-run.sh new"] if at == "two" else []),
                                                    "bg-run.sh spawn"])
                    self.assertEqual(self.calls[-1][2:4], ["--in", self.runs], "the directory on record")
                    self.assertEqual(self.ledger()[-1], (self.resumes, name, "concluded-reviewing"))
                    self.reviewed(kind, text="the review\n")
                    self.once()
                    self.assertEqual(self.told(), [f"EXECUTION_CONCLUDED {one} pass\nEXECUTION_CONCLUDED {two} {self.found.get(two, 'pass')}\n\nthe review\n"])
        self.assertEqual(self.attention(), [])

    def test_a_review_started_by_a_driver_that_died_before_recording_it_is_the_one_collected(self) -> None:
        """The real bg-run.sh: the review outlives its driver, and the restart neither starts a second nor loses its answer."""
        helper = os.path.join(self.cfg.here, "bg-run.sh")
        for ended in (False, True):
            with self.subTest(ended=ended), self.world():
                self.resumes += 1
                name, ran, go = f"r{self.resumes}", os.path.join(self.dir, f"ran{self.resumes}"), os.path.join(self.dir, f"go{self.resumes}")
                self.outstanding(name)
                self.message, self.kill = f"{self.result(name)}CONFIRM_REQUEST 7 {A}\n", "spawn"
                self.reviewed("confirm", text="the review\n")
                with open(os.path.join(self.runs, "log"), encoding="utf-8") as f:
                    line = f.read()
                review = ["sh", "-c", 'echo ran >> "$1"; n=0; while [ ! -e "$2" ] && [ "$n" -lt 300 ]; do sleep 0.1; n=$((n + 1)); done; printf "%s" "$3"',
                          "sh", ran, go, line]

                def real(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
                    if argv[0] != helper:
                        return self.execute(argv, timeout)
                    got = REAL_EXECUTE([*argv[:argv.index(wavedrive.shim(self.cfg))], *review] if argv[1] == "spawn" else argv)
                    self.calls.append(["bg-run.sh", *argv[1:]])
                    if argv[1] == "spawn" and self.kill:
                        self.kill = ""
                        if ended:
                            open(go, "w").close()
                            REAL_EXECUTE([helper, "wait", argv[3], "--within", "30"])
                        raise self.Killed
                    return got

                with mock.patch.object(wavedrive, "execute", side_effect=real):
                    with self.assertRaises(self.Killed):
                        self.once()
                    self.assertEqual(self.ledger()[-1], (self.resumes, "confirm", "concluded"))
                    self.once()
                    self.assertEqual((self.verbs(), self.ledger()[-1]), (["bg-run.sh spawn"], (self.resumes, "confirm", "concluded-reviewing")))
                    self.once()
                    self.assertEqual(self.verbs(), ["bg-run.sh wait", *(["unstick"] if ended else [])])
                    if not ended:
                        open(go, "w").close()
                        for _ in range(30):
                            if "unstick" in self.verbs():
                                break
                            self.once()
                self.assertEqual(self.told(), [f"EXECUTION_CONCLUDED {name} pass\n\nthe review\n"])
                with open(ran) as f:
                    self.assertEqual(f.read(), "ran\n", "one review ran")
        self.assertEqual(self.attention(), [])

    def test_a_pairs_review_that_loses_the_lease_is_replayed_with_its_conclusions(self) -> None:
        self.outstanding("r")
        self.message = f"{self.result('r')}REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.once()
            self.out["bg-run.sh wait"] = "rc=6\n"
            self.clock += 60
            self.assertEqual(self.once()[0], 1)
            self.assertEqual(self.ledger()[-1], (0, "review", "concluded-review-interrupted"))
            self.once()
            self.assertEqual(self.verbs(), ["bg-run.sh new", "bg-run.sh spawn"], "a directory of its own")
            self.assertEqual(self.calls[-1][-2:], ASKED, "the same request")
            del self.out["bg-run.sh wait"]
            self.reviewed("at-open", text="the review\n")
            self.once()
            self.assertEqual(self.told(), ["EXECUTION_CONCLUDED r pass\n\nthe review\n"])

    def test_a_result_that_is_not_concluded_starts_no_review(self) -> None:
        with self.world():
            for first, done in ((True, "nothing"), (False, "EXECUTION_CONCLUDED good2 pass")):
                with self.subTest(first=first):
                    self.resumes += 1
                    good, bad = f"good{self.resumes}", f"bad{self.resumes}"
                    self.outstanding(good, bad)
                    self.by_hand(bad, "fail")  # against the answer's exit 0
                    self.message = "".join(map(self.result, (bad, good) if first else (good, bad))) + f"CONFIRM_REQUEST 7 {A}\n"
                    self.once()
                    self.assertEqual({"bg-run.sh spawn", "unstick"} & set(self.verbs()), set())
                    self.assertIn(f"{bad} could not be concluded off /runs/{bad}", self.attention()[-1])
                    self.assertTrue(self.attention()[-1].endswith(f"; concluded before it: {done}; the confirm the same message asks for, of #7 at {A},"
                                                                  " was NOT started"), self.attention()[-1])
                    self.assertEqual(self.ledger()[-1], (self.resumes, "result", "attention"))
                    self.assertEqual((self.once()[1], self.calls), ("", []))

    def test_a_pairs_review_with_no_answer_tells_the_coordinator_what_was_concluded(self) -> None:
        link = "https://github.com/o/other/pull/"
        with self.world():
            for why, ask in (("links pull request 7 of o/other", link), ("could not be started (bg-run.sh spawn exit 1)", ""),
                             ("did not end with a verdict", ""), ("and its message does not read", "")):
                with self.subTest(why=why):
                    self.resumes += 1
                    name = f"r{self.resumes}"
                    self.outstanding(name)
                    self.message = f"{self.result(name)}REVIEW_REQUEST {ask}7 {A}\n"
                    self.rc["bg-run.sh spawn"] = int("spawn" in why)
                    self.once()
                    if "verdict" in why:
                        self.out["bg-run.sh wait"] = "rc=4\n"
                        self.once()
                        del self.out["bg-run.sh wait"]
                    elif "read" in why:
                        self.review_log("merge")  # its message file never written
                        self.once()
                    self.assertEqual(len(self.attention()), self.resumes)
                    self.assertIn(why, self.attention()[-1])
                    self.assertTrue(self.attention()[-1].endswith("; its results are concluded, and the worker has not been told:"
                                                                  f" EXECUTION_CONCLUDED {name} pass"), self.attention()[-1])
                    self.assertEqual((self.told(), self.ledger()[-1]), ([], (self.resumes, "review", "attention")))

    def test_a_driver_stopped_after_its_resume_does_not_send_it_again(self) -> None:
        """The message went out and no ledger line says so: the worker's status shows it, by A TURN's count."""
        for kind, results in (("codex", None), ("claude", 1)):
            with self.subTest(kind=kind), self.world():
                self.rows, self.results, self.state = [row("t42", kind=kind)], results, "EXITED(0)" if results is None else "IDLE"
                name = f"{kind}-run"
                self.outstanding(name)
                self.by_hand(name, "pass")
                self.message, self.kill = self.result(name), "unstick"
                with self.assertRaises(self.Killed):
                    self.once()
                self.assertEqual(len(self.told()), 1)
                self.resumes += 1
                sent = [self.status_line("RUNNING")]
                if results is not None:
                    sent.insert(0, self.status_line("IDLE").replace("unread=0", "unread=1"))
                for line in sent:
                    self.out["status"] = line
                    self.once()
                    self.assertEqual(self.calls, [])
                del self.out["status"]
        self.assertEqual(self.attention(), [])


class DriveClaude(DriveCase):
    """wave drive and a Claude CLI worker: one process, many turns, each named by its results= count."""

    REQUEST = "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
    IDLE = "IDLE far/w1-42 success is_error=false turns=3 x | awaiting input: `unstick --message` continues it\n"

    def setUp(self) -> None:
        super().setUp()
        self.rows = [row("t42", kind="claude")]
        self.state, self.results, self.message = "IDLE", 1, self.REQUEST
        self.out = {"attach": self.IDLE, "execution assign": "EXECUTION_ASSIGNED x\n"}

    def tagged(self) -> list[tuple[int, str, str, str]]:
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            return [(e["turn"], e.get("count", "-"), e["kind"], e["status"]) for e in map(json.loads, f)]

    def test_two_turns_of_one_process_are_each_answered_once(self) -> None:
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.calls, [["log", "far", "w1-42", "--last-result"],
                                          ["execution", "assign", f"{self.wavedir}/reserve/t42-base.json", f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.md",
                                           "--wave", self.path, "--message", f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.assigned.md", "--unstick", "far", "w1-42",
                                           "--status", f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.assign-status.json", "--queue"]])
            self.assertIn("DRIVE t42 turn 1: request answered", out)
            self.assertEqual(self.status_reads, 2, "the status is read again around the message")
            self.assertEqual((self.once()[1], self.calls), ("", []), "an idle worker whose turn was answered is not read again")
            self.state = "RUNNING"  # the answer was appended: the same process works, resumes and results unmoved
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.state, self.results, self.message = "IDLE", 2, f"REVIEW_REQUEST 7 {A}\n"
            out = self.once()[1]
            self.assertIn("DRIVE t42 turn 2: review reviewing", out)
            self.assertEqual(self.calls[0], ["log", "far", "w1-42", "--last-result"])
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["bg-run.sh"]), "the review is collected, not read again")
        self.assertEqual(self.resumes, 0)
        self.assertEqual(self.tagged()[:2], [(1, "results", "request", "answered"), (2, "results", "review", "reviewing")])

    def test_what_the_status_line_does_not_show_is_the_next_ticks(self) -> None:
        with self.world():
            for results, unread, why in (("?", 0, "an unreadable count"), (1, 1, "a message not echoed yet")):
                self.results, self.unread = results, unread
                self.assertEqual((self.once()[1], self.calls), ("", []), why)
            self.unread, self.out["status"] = 0, self.status_line().replace(" results=1", "")
            self.assertEqual((self.once()[1], self.calls), ("", []), "a Claude line with no results= names no turn")
            self.out["status"] = "EXITED(0) far/w1-42 something STATUS does not read\n"
            self.assertEqual((self.once()[1], self.calls), ("", []), "nor does a line STATUS cannot read: no guessed turn 0")
            del self.out["status"]
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1])
        self.assertFalse(self.attention())

    def test_a_reading_the_re_read_does_not_confirm_is_the_next_ticks(self) -> None:
        with self.world():
            for second, why in ((self.status_line(results=2), "a turn ended between the reads"),
                                (self.status_line(state="RUNNING"), "the worker began a turn of its own between the reads"),
                                (self.status_line().replace("unread=0", "unread=1"), "a message arrived between the reads"),
                                (self.status_line().replace("turn=ended", "turn=working"),
                                 "a turn began after the far side read IDLE: its later fields show it")):
                self.statuses = [self.status_line(), second]
                self.once()
                self.assertEqual([c[0] for c in self.calls], ["log"], why)
                self.assertFalse(os.path.exists(f"{self.wavedir}/msgs/t42.w1-42.0199-a.1.md"), "no message is kept for an unconfirmed turn")
            self.results = 2
            self.assertIn("DRIVE t42 turn 2: request answered", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual(self.tagged(), [(2, "results", "request", "answered")])

    def test_a_turn_that_died_with_no_result_is_attention_once(self) -> None:
        with self.world():
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1])
            self.state = "ORPHANED"
            out = self.once()[1]
            self.assertIn("the worker is ORPHANED on far after turn 1 was answered, and no turn has ended since: its CLI outlived"
                          " its tmux session", out)
            self.assertIn("`unstick --kill`", out)
            self.session, self.state = "0199-c", "IDLE"  # the same story in another session, for the states that died
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1])
            for state in ("EXITED(1)", "VANISHED"):
                self.state = state
                out = self.once()[1]
                if state == "EXITED(1)":
                    self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: the worker is {state} on far after turn 1 was answered", out)
                else:
                    self.assertEqual(out, "", "told once")
                self.assertEqual(self.calls, [])
            # A worker that died at startup has written no result: its turn 0, read and handed up as any failed turn.
            self.session, self.results, self.state = "0199-b", 0, "EXITED(1)"
            self.rc["attach"], self.out["attach"] = 1, "FAILED far/w1-42 exit=1 no terminal event in the stream\n"
            self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the turn did not complete", self.once()[1])
        self.assertEqual(self.tagged(), [(1, "results", "request", "answered"), (1, "results", "state", "attention"),
                                         (1, "results", "request", "answered"), (1, "results", "state", "attention"),
                                         (0, "results", "turn", "attention")])
        self.assertEqual(len(self.attention()), 3)

    def test_a_relaunch_counts_from_zero_and_a_codex_line_is_no_claude_turn(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"))
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:  # a Codex turn 1 of the same task, worker, session
            f.write(json.dumps({"task": "t42", "worker": "w1-42", "session": "0199-a", "turn": 1, "kind": "request", "status": "answered"}) + "\n")
        with self.world():
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1], "the untagged line is a Codex turn's")
            self.session = "0199-b"  # launch --replace: a new session, its stream emptied
            self.assertIn("DRIVE t42 turn 1: request answered", self.once()[1], "the replacement's turn 1 is its own")
            self.assertEqual((self.once()[1], self.calls), ("", []))

    def test_a_review_the_count_moved_past_is_still_collected_and_the_newer_turn_handed_up(self) -> None:
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.assertIn("DRIVE t42 turn 1: review reviewing", self.once()[1])
            # A turn the worker began on its own (a ScheduleWakeup) ended while the review runs.
            self.results, self.message = 2, "EXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\n"
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.statuses = [self.status_line(), self.status_line(results=3)]
            self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["log"]), "a message the re-read does not confirm is not kept")
            out = self.once()[1]
            kept = f"{self.wavedir}/msgs/t42.w1-42.0199-a.2.md"
            self.assertIn(f"DRIVE ATTENTION t42 turn 2 session={self.session}: turn 2 ended while the review turn 1 asked for still runs: the review's answer"
                          f" is still sent; turn 2's message is kept, and is yours ({kept})", out)
            with open(kept) as f:
                self.assertEqual(f.read(), self.message, "kept before the review's answer can move the worker on")
            self.assertEqual([c[0] for c in self.calls], ["log", "bg-run.sh"], "the review is still collected, the newer turn not answered")
            self.assertEqual((self.once()[1], [c[0] for c in self.calls]), ("", ["bg-run.sh"]), "told once")
            message = f"{self.wavedir}/reviews/7-at-open-{A[:12]}.message.md"
            os.makedirs(self.runs, exist_ok=True)
            with open(os.path.join(self.runs, "log"), "w") as f:
                f.write(f"WAVE REVIEW t42: o/staging#7 at-open at {A[:8]}: verdict=x blocking=0 suggestions=0 decision=merge"
                        f" comment=https://x/1 message={message}\n")
            del self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"]
            self.assertIn(f"DRIVE t42 turn 1: review answered: decision=merge, resumed with {message}", self.once()[1])
            self.assertEqual((self.once()[1], self.calls), ("", []))
        self.assertEqual(self.tagged(), [(1, "results", "review", "reviewing"), (2, "results", "turn", "attention"),
                                         (1, "results", "review", "answered")])

    def test_a_pair_stopped_before_its_review_and_outrun_still_starts_it(self) -> None:
        """ludics#2415: the concluded line is an open review, so a newer turn does not hide it."""
        self.message = f'EXECUTION_RESULT {{"request_id":"x","run":"/r","exit":0,"observed_sha":"{A}"}}\nREVIEW_REQUEST 7 {A}\n'
        self.out["execution conclude --from-run"] = '{"verdict":"pass"}'
        with self.world():
            with mock.patch.object(wavedrive.Driver, "review", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.once()
            self.assertEqual(self.tagged(), [(1, "results", "review", "concluded")])
            self.results, self.message = 2, "A leftover notice.\n"
            self.assertIn("turn 2 ended while the review turn 1 asked for still runs", self.once()[1])
            self.assertEqual([c[:2] for c in self.calls if c[0] != "log"], [["bg-run.sh", "spawn"]])
            self.assertEqual(self.tagged()[-1], (1, "results", "review", "concluded-reviewing"))

    def test_a_pairs_answer_that_may_have_been_sent_is_never_sent_again(self) -> None:
        """Killed after the unstick's append and before its ledger line; the worker has ended its next turn, or none."""
        for results, said in ((2, True), (1, False)):
            with self.subTest(results=results), self.world():
                self.session, self.results = f"0199-{results}", 1
                self.message = (f'EXECUTION_RESULT {{"request_id":"x","run":"/r","exit":0,"observed_sha":"{A}"}}\nCONFIRM_REQUEST 7 {A}\n')
                self.out["execution conclude --from-run"] = '{"verdict":"pass"}'
                self.once()
                self.reviewed("confirm", "findings")
                with mock.patch.object(wavedrive.Driver, "resume", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    self.once()
                self.assertEqual(self.tagged()[-1], (1, "results", "confirm", "concluded-relaying"))
                self.clock = 1060.0
                self.results, self.message = results, f"Rebutted.\nCONFIRM_REQUEST 7 {A}\n"
                out = self.once()[1]
                self.assertIn(f"DRIVE ATTENTION t42 turn 1 session={self.session}: the one message with the results' conclusions", out)
                self.assertIn(".1.answered.md)", out)
                self.assertNotIn("unstick", [c[0] for c in self.calls])
                # The newer turn is a turn as any, its request its own.
                self.assertEqual([c[-1] for c in self.calls if c[:2] == ["bg-run.sh", "spawn"]], ["1970-01-01T00:17:37Z"] if said else [])
                self.assertEqual(len(self.attention()), 1 if said else 2)

    # THE BURIED MARKER (the header, ludics#2311).
    LATE = "That notification was a leftover wait on `run-1`.\n\nNothing changes: the `PLAN_READY` block in my previous message is my handoff.\n"
    SAID = LATE.rstrip("\n")  # the same message as --results-since-message lists it
    LAST, SINCE = ["log", "far", "w1-42", "--last-result"], ["log", "far", "w1-42", "--results-since-message"]

    def bury(self, *earlier: str | None, late: str = LATE) -> None:
        """Turn 3 returned with ``late``, after ``earlier`` turns and no message to the worker between."""
        self.results, self.message, self.since = 3, late, [*earlier, late.rstrip("\n")]

    def kept(self, suffix: str) -> str:
        with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.3.{suffix}") as f:
            return f.read()

    def test_a_failure_said_on_stderr_alone_is_told_by_every_caller(self) -> None:
        """A WHOLE REFUSAL (ludics#2334): a verb that never ran says why on stderr, its stdout empty."""
        why = "fleet-worker.sh: No such file or directory"
        result = 'EXECUTION_RESULT {"request_id":"wv-t42-rog-1","run":"/runs/7","exit":%s}\n'
        ran, unreached = result % f'0,"observed_sha":"{A}"', result % '4,"observed_sha":null'
        cases: tuple[tuple[str, tuple[str, ...], int | None, str, str], ...] = (
            ("unstick", ("unstick",), None, ran, f"(unstick exit 127: {why})"),
            ("conclude", ("execution conclude --from-run", "execution conclude --from-bg-run"), None, ran,
             f"(--from-run exit 127: {why}; --from-bg-run exit 127: {why})"),
            ("conclude an unreached leg", ("execution conclude --unreached-leg",), None, unreached, f"(exit 127: {why})"),
            ("board close", ("board close",), None, "HANDBACK t42\nRUN /absolute/run\n", f"board close refused: {why}"),
            ("attach", ("attach",), None, "", f"the turn did not complete: {why}"),
            ("log", ("log --last-result",), None, "", f"the turn ended with no final message ({why})"),
            ("log, its turn read again after it", ("log --last-result",), 1, "", f"the turn ended with no final message ({why})"),
            ("log of the turns since", ("log --results-since-message",), 3, self.LATE, f"message sent were not read ({why})"))
        for what, verbs, results, message, told in cases:
            with self.subTest(what), self.world():
                self.results, self.message = results, message
                self.rows = [row("t42", **({} if results is None else {"kind": "claude"}))]
                self.rc = dict.fromkeys(verbs, 127)
                self.out = {verb: "" for verb in verbs} | {f"{verb} stderr": f"{why}\n" for verb in verbs}
                if "conclude" not in what:
                    self.out["execution conclude --from-run"] = '{"verdict": "pass"}'
                self.once()
                [said] = self.attention()
                self.assertIn(told, said)
            for log in ("drive.jsonl", "attention.jsonl"):
                os.unlink(os.path.join(self.wavedir, "logs", log))

    def test_t2311_a_marker_a_late_notice_buried_is_answered_in_the_returned_turn(self) -> None:
        cases = ((self.REQUEST, "request answered"), (f"REVIEW_REQUEST 7 {A}\n", "review reviewing"),
                 (f"CONFIRM_REQUEST 7 {A}\n", "confirm reviewing"), ("HANDBACK t42\nDone: https://github.com/o/staging/pull/7\n", "handback answered"))
        for late in (self.LATE, "\n"):
            for marker, answer in cases:
                with self.subTest(answer=answer, late=late), self.world():
                    self.bury(marker.rstrip("\n"), late=late)
                    out = self.once()[1]
                    self.assertEqual(self.calls[:2], [self.LAST, self.SINCE])
                    self.assertIn(f"DRIVE t42 turn 3: no marker in its message ({self.wavedir}/msgs/t42.w1-42.0199-a.3.late.md);"
                                  " reading turn 2's, the only one since the last message sent", out)
                    self.assertIn(f"DRIVE t42 turn 3: {answer}", out)
                    self.assertEqual((self.kept("md"), self.kept("late.md")), (marker, late))
                    self.assertEqual({turn for turn, *_ in self.tagged()}, {3})
                self.assertEqual(self.attention(), [])
                os.unlink(os.path.join(self.wavedir, "logs", "drive.jsonl"))

    def test_t2311_a_buried_plan_is_read_as_a_plan(self) -> None:
        self.rows = [row("t42", kind="claude", plan_gate="waiting")]
        self.bury("PLAN_READY\n## Approach\nA.\nEND_PLAN_READY")
        with self.world():
            self.assertIn("the worker waits for GO", self.once()[1])
        self.assertEqual(self.tagged(), [(3, "results", "plan", "attention")])
        self.assertEqual(self.kept("md"), "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n")

    def test_t2311_a_buried_handoff_of_the_coordinators_is_handed_up(self) -> None:
        self.bury("PLAN_ESCALATION\nA or B?")
        with self.world():
            self.assertIn("the last line starts 'A' ", self.once()[1])
        self.assertEqual((self.tagged(), self.kept("md")), ([(3, "results", "turn", "attention")], "PLAN_ESCALATION\nA or B?\n"))

    def test_t2311_without_exactly_one_marker_since_the_message_the_turn_is_attention(self) -> None:
        plain = "no marker this driver answers; the last line starts 'Nothing'"
        unread = "; the turns since the last message sent were not read ("
        cases: tuple[tuple[str, list[str | None] | None, str], ...] = (
            ("none", ["Still at it.", None, self.SAID], plain),
            ("a marker from before the last message: the stream's list starts after it", [self.SAID], plain),
            ("two", [self.REQUEST, f"REVIEW_REQUEST 7 {A}", self.SAID], plain + "; turn 1, turn 2 each had one, with no message sent between"),
            ("the stream does not say", None, plain + unread + "NO RESULT far/w1-42: the CLI has not echoed the latest message sent)"),
            ("no turn at all", [], plain + unread + "the 0 listed do not end with this turn's message)"),
            ("a result written again last: the message read is not the last turn's", [self.REQUEST, "NEEDS_DESIGN 7 the reader"], plain + unread),
            ("a last turn with no text", [self.REQUEST, None], plain + unread),
            ("more turns than the count", [self.REQUEST, None, None, self.SAID], plain + unread))
        for what, since, why in cases:
            with self.subTest(what), self.world():
                self.bury()
                self.since = since
                self.once()
                self.assertEqual(self.calls, [self.LAST, self.SINCE])
                self.assertEqual(self.tagged(), [(3, "results", "turn", "attention")])
                [said] = self.attention()
                (self.assertIn if why.endswith("(") else self.assertEqual)(why, said)
                self.assertEqual(self.kept("md"), self.LATE)
            for log in ("drive.jsonl", "attention.jsonl"):
                os.unlink(os.path.join(self.wavedir, "logs", log))

    def test_t2311_a_marked_message_and_a_codex_one_are_read_as_before(self) -> None:
        self.bury(f"REVIEW_REQUEST 7 {A}", late=self.REQUEST)
        with self.world():
            self.assertIn("DRIVE t42 turn 3: request answered", self.once()[1])
            self.assertNotIn(self.SINCE, self.calls)
            self.bury(self.REQUEST, late="NEEDS_DESIGN 7 the reader")
            self.session = "0199-b"
            self.assertIn("DRIVE ATTENTION t42 turn 3", self.once()[1], "a handoff line the driver does not answer is still the last word")
            self.assertNotIn(self.SINCE, self.calls)
            self.rows, self.results, self.resumes, self.state = [row("t42")], None, 3, "EXITED(0)"
            self.out.pop("attach")
            self.message = self.LATE
            self.assertIn("DRIVE ATTENTION t42 turn 3", self.once()[1])
            self.assertEqual(self.calls, [self.LAST])

    def test_t2311_a_marker_the_driver_has_taken_up_is_never_answered_again(self) -> None:
        """An attention sends nothing, so the earlier turn is still since the last message."""
        asked = f"REVIEW_REQUEST https://github.com/o/other/pull/7 {A}\n"
        self.results, self.message = 2, asked
        with self.world():
            self.assertIn("no review started", self.once()[1])
            self.bury(asked)
            self.assertIn("turn 2 had one, and this driver has already taken it up", self.once()[1])
            self.assertEqual(self.calls, [self.LAST, self.SINCE])
            self.results, self.since = 4, [asked, self.SAID, self.SAID]
            self.assertIn("turn 2 had one, and this driver has already taken it up", self.once()[1])
        self.assertEqual([(turn, status) for turn, _, _, status in self.tagged()], [(2, "attention"), (3, "attention"), (4, "attention")])

    def test_t2311_a_buried_marker_answered_at_a_later_turn_is_not_answered_at_the_next(self) -> None:
        """Turn 2's hand-back is answered as turn 3's: turn 2 itself has no ledger line."""
        handback = "HANDBACK t42\nDone.\n"
        self.bury(handback)
        with self.world():
            self.assertIn("DRIVE ATTENTION t42 turn 3", self.once()[1], "a hand-back with no PR and no run line is attention")
            self.assertEqual(self.tagged(), [(3, "results", "handback", "attention")])
            self.results, self.since = 4, [handback, self.SAID, self.SAID]
            self.assertIn("turn 2 had one, and this driver has already taken it up", self.once()[1])
            self.assertEqual(self.calls, [self.LAST, self.SINCE])

    def test_t2311_a_running_review_of_the_buried_marker_is_a_review_outrun(self) -> None:
        self.bury(f"REVIEW_REQUEST 7 {A}\n")
        with self.world():
            self.assertIn("DRIVE t42 turn 3: review reviewing", self.once()[1])
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.results, self.since = 4, [f"REVIEW_REQUEST 7 {A}", self.SAID, self.SAID]
            self.assertIn("turn 4 ended while the review turn 3 asked for still runs", self.once()[1])
            self.assertEqual([c[0] for c in self.calls], ["log", "bg-run.sh"], "one review, collected")

    def test_an_outrun_turns_unread_log_is_told_from_stderr(self) -> None:
        self.bury(f"REVIEW_REQUEST 7 {A}\n")
        with self.world():
            self.once()
            self.results, self.rc["log --last-result"] = 4, 127
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.out["log --last-result stderr"] = "fleet-worker.sh: No such file or directory\n"
            self.assertIn("turn 4 has no final message (fleet-worker.sh: No such file or directory)", self.once()[1])

    def test_t2311_a_retried_request_is_read_again_and_said_once(self) -> None:
        self.bury(self.REQUEST)
        self.rc["execution assign"], self.out["execution assign"] = 1, ""
        with self.world():
            self.assertIn("reading turn 2's", self.once()[1])
            self.assertEqual(self.tagged(), [(3, "results", "request", "retry")])
            self.clock += wavedrive.RETRY + 1
            self.rc["execution assign"], self.out["execution assign"] = 0, "EXECUTION_ASSIGNED x\n"
            out = self.once()[1]
            self.assertIn("DRIVE t42 turn 3: request answered", out)
            self.assertNotIn("reading turn 2's", out)

    def test_t2311_a_second_reading_the_re_read_does_not_confirm_is_the_next_ticks(self) -> None:
        self.bury(self.REQUEST)
        with self.world():
            self.statuses = [self.status_line(), self.status_line(), self.status_line(results=4)]
            self.assertEqual((self.once()[1], self.calls), ("", [self.LAST, self.SINCE]))
            self.assertIn("DRIVE t42 turn 3: request answered", self.once()[1])

    def test_a_crashed_worker_whose_tool_still_runs_is_handed_up_once(self) -> None:
        """ludics#2185: the CLI died in a turn it began itself while its review ran, and the far side refuses the answer."""
        with open(f"{self.wavedir}/interrupted", "w") as f:
            f.write("crash\n")
        refusal = subprocess.run(  # the far side's own line, a tool's long command in it
            ["/bin/bash", "-s"], text=True, capture_output=True, check=False, input=f"STATE=/none BOX=far name=w1-42 kind=claude kill=0 TMUX_SOCKET=x"
            f" FEEDER_WAIT=1 d={shlex.quote(self.wavedir)}\n{farside.HELPERS}{farside.TURN_LOCK}sleep() {{ :; }}\nturn_left() {{ echo 4242; }}\n"
            f"lock_holders() {{ echo 'pid 4242 ({'x' * 300}); '; }}\nturn_clear\n")
        self.assertEqual((refusal.returncode, refusal.stdout.count("\n")), (1, 1), refusal.stderr)
        self.message = f"REVIEW_REQUEST 7 {A}\n"
        with self.world():
            self.assertIn("DRIVE t42 turn 1: review reviewing", self.once()[1])
            self.state = "EXITED(137)"
            message = f"{self.wavedir}/reviews/7-at-open-{A[:12]}.message.md"
            os.makedirs(self.runs, exist_ok=True)
            with open(os.path.join(self.runs, "log"), "w") as f:
                f.write(f"WAVE REVIEW t42: o/staging#7 at-open at {A[:8]}: verdict=x blocking=0 suggestions=0 decision=merge"
                        f" comment=https://x/1 message={message}\n")
            self.rc["unstick"], self.out["unstick"] = 1, refusal.stdout
            out = self.once()[1]
            self.assertEqual(self.calls[-1], ["unstick", "far", "w1-42", "--message", message])
            self.assertRegex(out, r"DRIVE ATTENTION t42 turn 1 .*decision=merge, .*the worker is not confirmed resumed \(unstick exit 1:.*"
                                  rf"\(still running: pids 4242\); .*: rm {re.escape(self.wavedir)}/interrupted\); resume it with {re.escape(message)}")
            self.assertEqual((self.once()[1], [c for c in self.calls if c[0] == "unstick"]), ("", []), "not sent again")
        self.assertEqual(self.tagged(), [(1, "results", "review", "reviewing"), (1, "results", "review", "attention")])

    def test_a_restarted_driver_answers_nothing_twice(self) -> None:
        real = wavedrive.append_line

        def dying(path: str, record: dict[str, Any]) -> None:
            if path.endswith("drive.jsonl"):
                raise KeyboardInterrupt  # killed after the answer was appended, before its ledger line
            real(path, record)

        with self.world():
            with mock.patch.object(wavedrive, "append_line", side_effect=dying), self.assertRaises(KeyboardInterrupt):
                self.once()
            self.unread = 1  # the answer is on the worker's input, not echoed yet
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.state, self.unread = "RUNNING", 0
            self.assertEqual((self.once()[1], self.calls), ("", []))
            self.state, self.results = "IDLE", 2
            self.assertIn("DRIVE t42 turn 2: request answered", self.once()[1])
        self.assertEqual(self.tagged(), [(2, "results", "request", "answered")])


class DrivePlanGate(DriveCase):
    """A PLAN GATE (wavedrive.py's header, ludics#2040): a worker whose row says plan_gate=waiting."""

    PLAN = "PLAN_READY\n## Approach\nA.\nEND_PLAN_READY\n"
    RECONCILED = "Posted.\n\nPENDING PLAN_RECONCILED https://github.com/o/up/issues/42#issuecomment-1\n"

    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
        self.rows = [row("t42", plan_gate="waiting")]
        self.message = self.PLAN

    def acts(self) -> list[list[str]]:
        """The calls of a round that change something (its reads left out)."""
        return [c for c in self.calls if c[0] not in ("log", "halted", "gate")]

    def reads(self) -> list[str]:
        return [c[0] for c in self.calls if c[0] in ("halted", "gate")]

    def test_a_waiting_worker_is_answered_launched_and_closed_by_no_round(self) -> None:
        """What a driver older than A PLAN GATE does too: this case passes on one."""
        paired = {"planning": "paired", "plan_dir": os.path.join(self.dir, "plans")}
        for kind in ("codex", "gemini"):
            for name, fields, message, turn in (("plan", {}, self.PLAN, "plan"), ("reconciled", paired, self.RECONCILED, "turn")):
                with self.subTest(kind=kind, name=name), self.world():
                    self.rows, self.session = [row("t42", kind=kind, plan_gate="waiting", **fields)], f"0199-{kind}-{name}"
                    self.message = message
                    for _ in range(3):
                        self.assertEqual(self.once()[0], 0)
                        self.assertEqual(self.acts(), [])
                    self.assertEqual(self.ledger()[-1], (0, turn, "attention"))

    def test_the_open_gate_is_told_once_and_no_go_is_sent(self) -> None:
        paired = {"planning": "paired", "plan_dir": os.path.join(self.dir, "plans")}
        for name, fields, message, why in (
                ("unpaired", {}, self.PLAN, "the plan is ready"),
                ("reconciled", paired, self.RECONCILED, "the plan is reconciled"),
                ("gemini", {**paired, "kind": "gemini"}, self.RECONCILED, "the plan is reconciled"),
                ("bare", {**paired, "kind": "gemini"}, self.RECONCILED.replace("PENDING ", ""), "the plan is reconciled")):
            with self.subTest(name), self.world():
                self.rows, self.message, self.session = [row("t42", plan_gate="waiting", **fields)], message, f"0199-{name}"
                before = len(self.attention())
                self.rc["gate"] = 1
                self.once()
                self.assertIn(f"{why}, and the worker waits for GO (plan_gate=waiting)", self.attention()[before])
                self.assertEqual((len(self.attention()), self.reads(), self.acts()), (before + 1, [], []))
                self.once()
                self.assertIn("the launch gate refuses", self.attention()[before + 1])
                self.assertEqual((len(self.attention()), self.reads(), self.acts()), (before + 2, ["halted", "gate"], []))
                self.rc["gate"] = 0
                _, out = self.once()
                told = self.attention()[before + 2:]
                self.assertEqual((len(told), self.reads(), self.acts()), (1, ["halted", "gate"], []))
                self.assertIn("the launch gate is open, and the plan-first worker waits for GO", told[0])
                self.assertIn("gate --target-repo o/staging --base-branch main`, `GO_IMPLEMENT <the SHA of its tip line>` to far w1-42", told[0])
                self.assertIn("board set wv t42 plan_gate=go", told[0])
                self.assertIn(f"DRIVE ATTENTION t42 turn 0 session={self.session}: the launch gate is open", out)
                self.once()  # each round is a new driver, so the record alone says it was told
                self.assertEqual((len(self.attention()), self.reads(), self.acts()), (before + 3, [], []))

    def test_a_wait_an_older_driver_handed_up_is_told_when_the_gate_opens(self) -> None:
        """The ledger lines and saved finals the driver before A PLAN GATE left, its lines carrying no field of it."""
        paired = {"planning": "paired", "plan_dir": os.path.join(self.dir, "plans")}
        for name, fields, message, more, told in (
                ("plan", {}, self.PLAN, {"kind": "plan", "stage": "unpaired"}, True),
                ("reconciled", paired, self.RECONCILED, {"kind": "turn"}, True),
                ("question", {}, "NEEDS_DESIGN which lease?\n", {"kind": "turn"}, False),
                ("a paired worker's refused plan", paired, self.PLAN, {"kind": "plan", "stage": "first-held"}, False)):
            with self.subTest(name), self.world():
                self.rows, self.session = [row("t42", plan_gate="waiting", **fields)], f"0199-{len(name)}"
                file = os.path.join(self.wavedir, "msgs", f"t42.w1-42.{self.session}.0.md")
                for path, text in ((file, message), (os.path.join(self.wavedir, "logs", "drive.jsonl"), json.dumps(
                        {"at": "x", "task": "t42", "worker": "w1-42", "session": self.session, "turn": 0, "status": "attention",
                         "note": "x", "file": file, **more}) + "\n")):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "a") as f:
                        f.write(text)
                before = len(self.attention())
                self.once()
                self.once()
                self.assertEqual([line.startswith("the launch gate is open") for line in self.attention()[before:]], [True] * told)
                self.assertEqual(self.acts(), [])

    def test_a_plan_sent_back_and_returned_is_a_new_wait(self) -> None:
        with self.world():
            self.once()
            self.once()
            self.resumes = 1
            self.once()
            self.once()
            self.assertEqual([line.startswith("the launch gate is open") for line in self.attention()], [False, True, False, True])

    def test_no_line_where_the_worker_does_not_wait_or_launches_are_halted(self) -> None:
        with self.world():
            self.once()
            for name, change in (("GO on the row", {"rows": [row("t42", plan_gate="go")]}), ("no gate on the row", {"rows": [row("t42")]}),
                                 ("running", {"state": "RUNNING"}), ("gone", {"state": "VANISHED"})):
                kept = {key: getattr(self, key) for key in change}
                with self.subTest(name):
                    for key, value in change.items():
                        setattr(self, key, value)
                    self.once()
                    self.assertEqual((len(self.attention()), self.reads()), (1, []))
                for key, value in kept.items():
                    setattr(self, key, value)
            captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
            self.assertEqual(len(self.attention()), 1, "wave turn does not look")
            self.rc["halted"] = 1
            self.once()
            self.assertEqual((len(self.attention()), self.reads()), (1, ["halted"]), "a halt is waited out, silently")
            self.rc["halted"] = 0
            self.once()
            self.assertEqual(len(self.attention()), 2)
            self.resumes, self.message = 1, "NEEDS_DESIGN which lease?\n"
            self.once()
            self.once()
            self.assertEqual((len(self.attention()), self.reads()), (3, []), "a question is no wait for GO")

    def test_a_claude_worker_with_a_message_on_its_way_does_not_wait(self) -> None:
        self.rows = [row("t42", kind="claude", plan_gate="waiting")]
        self.state, self.results = "IDLE", 1
        self.out["attach"] = "IDLE far/w1-42 turn answered\n"
        with self.world():
            self.once()
            self.assertIn("the plan is ready", self.attention()[-1])
            self.unread = 1  # the coordinator's GO, sent and not echoed yet
            self.once()
            self.assertEqual((len(self.attention()), self.reads()), (1, []))
            self.unread = 0
            self.once()
            self.assertIn("the launch gate is open", self.attention()[-1])

    def test_a_delivery_that_answered_the_turn_this_round_ends_the_wait(self) -> None:
        with self.world():
            self.once()

            def deliver(driver: wavedrive.Driver, _doc: Any, only: str = "") -> None:
                driver.note(wavedrive.Worker("t42", "w1-42", "far", {}, session=self.session), wavedrive.DELIVER, "deliver",
                            "answered", "sent", basis_turn=0)

            with mock.patch.object(wavedrive.Driver, "deliveries", autospec=True, side_effect=deliver):
                self.once()
            self.assertEqual((len(self.attention()), self.reads()), (1, []), "the worker has its message: it waits for none")

    def test_a_task_prepared_for_another_gate_is_told_of_its_own(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "prep"))
        self.rc["gate"] = 1
        for n, (repository, main, other) in enumerate((("o/staging", "release/$USER", True), ("o/fork", "main", True), ("o/staging", "main", False))):
            with self.subTest(repository=repository, main=main), self.world():
                self.session = f"0199-{n}"
                record: dict[str, Any] = {**{key: "x" for key in wavelaunch.TEXTS}, "repository": repository, "main": main,
                                          "remote": True, "allow_rival": [], "legs": []}
                with open(os.path.join(self.wavedir, "prep", "t42.json"), "w") as f:
                    json.dump({"launch": record, "done": ["ready", "launched far/w1-42"]}, f)
                self.once()
                self.once()
                self.assertEqual(self.reads(), [] if other else ["halted", "gate"])
                if other:
                    self.assertIn("this driver does not read the launch gate the task was prepared for (it reads main of o/staging)",
                                  self.attention()[-1])
                    self.assertIn(f"gate --target-repo {repository} --base-branch {shlex.quote(main)}`", self.attention()[-1])
                else:
                    self.assertIn("the launch gate refuses", self.attention()[-1])

    def test_the_queue_and_the_wait_share_one_gate_read_a_round(self) -> None:
        with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
            json.dump({"capacity": {"far": 3}, "tasks": [{"task": "t50", "profile": "sol", "host": "far"}]}, f)
        self.rc["gate"] = 4  # pending: the queue's task stays due
        with self.world():
            self.once()
            self.once()
            self.assertEqual(self.reads().count("gate"), 1)
            self.rc["gate"] = 0
            self.once()
            self.assertEqual(self.reads().count("gate"), 1)
            self.assertIn(["wave", "launch"], [c[:2] for c in self.calls])
            self.assertFalse([c for c in self.calls if "--plan-only" in c], "the driver starts no plan-only worker")

    def test_the_queue_and_the_wait_share_one_halt_read_and_an_unanswered_one_ends_both(self) -> None:
        """One answer for the round: a second read the anchor did not answer would pass under the first one's admission."""
        execute, answers = self.execute, list[int]()

        def scripted(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[-1] == "halted":
                self.rc["halted"] = answers.pop(0) if answers else 4
            return execute(argv, timeout)

        cli, native = {"profile": "sol", "host": "far"}, {"profile": "opus"}
        with self.world():
            self.once()
            for kind, entry in (("cli", cli), ("native", native)):
                for first in (4, 0):
                    with self.subTest(kind=kind, first=first), mock.patch.object(wavedrive, "execute", side_effect=scripted):
                        task = f"t5{first}{len(kind)}"
                        with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
                            json.dump({"capacity": {"far": 3}, "tasks": [{"task": task, **entry}]}, f)
                        open(os.path.join(self.wavedir, "logs", "attention.jsonl"), "w").close()
                        answers[:] = [first]
                        self.once()
                        self.assertEqual(self.reads(), ["halted"] if first else ["halted", "gate"], "one read of each, for both")
                        started = bool(self.acts()) or any(f"{task} is due" in line for line in self.attention())
                        self.assertEqual((started, any("gate is open, and" in line for line in self.attention())), (not first,) * 2)


class DrivePaired(DriveCase):
    """PAIRED PLANNING (wavedrive.py's header): a CLI worker's PLAN_READY saved, its peer run waited on and
    relayed, and in paired+critique the reconciled plan critiqued; what no rule answers stays attention."""

    PLAN = "My plan.\nPLAN_READY\n## Approach\nA.\n## Verification\nEXECUTION_REQUEST\n{}\nEND_EXECUTION_REQUEST\nEND_PLAN_READY\n"
    RECONCILED = "Reconciled.\nPLAN_READY\n## Approach\nA, with the peer's B.\n## From the second plan\nB.\nEND_PLAN_READY\n"
    WAIT_EXIT = {"rc=": 0, "RUNNING": 3, "STARTING": 4, "DIED": 5, "STOPPED": 7}

    def setUp(self) -> None:
        super().setUp()
        self.plans = os.path.join(self.dir, "state", "plans", "wv-42")
        self.plan_run, self.critique_run = (os.path.join(self.plans, "runs", f"run-{n}") for n in (1, 2))
        for run in (self.plan_run, self.critique_run):
            os.makedirs(run)
            with open(os.path.join(run, "log"), "w") as f:
                f.write("".join(f"log line {n}\n" for n in range(12)))
        self.mark("plan-run", self.plan_run + "\n")  # what peer-plan.sh start left at the launch
        self.rows = [row("t42", planning="paired", plan_dir=self.plans)]
        self.message = self.PLAN
        self.verdicts = {self.plan_run: "RUNNING", self.critique_run: "RUNNING"}
        self.stop_rc = 0
        self.refusal = "peer-plan.sh: the plan does not read here\nand a second line it adds\n"

    def mark(self, name: str, text: str) -> None:
        with open(os.path.join(self.plans, name), "w") as f:
            f.write(text)

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        tool, args = os.path.basename(argv[0]), list(argv[1:])
        if tool == "peer-plan.sh":
            # Each verb leaves what peer-plan.sh leaves (plan.py), so the driver reads its records as they would be.
            self.calls.append([tool, *args])
            verb, d = args[0], args[1]
            if self.rc.get(f"peer-plan.sh {verb}", 0):
                return self.rc[f"peer-plan.sh {verb}"], "", self.refusal
            if verb == "save-plan":
                source = args[args.index("--from-file") + 1]
                with open(source) as f:
                    self.mark("reconciled-plan.md" if "--reconciled" in args else "claude-plan.md", f.read())
                if "--reconciled" not in args:
                    self.mark("claude-plan.from", json.dumps({"file": os.path.realpath(source), "sha256": "0" * 64}) + "\n")
            elif verb == "critique":
                self.mark("critique-run", self.critique_run + "\n")
                return 0, self.critique_run + "\n", ""
            return 0, f"{verb} {d}\n", ""
        if tool == "bg-run.sh" and args[0] in ("wait", "stop") and args[1] in self.verdicts:
            self.calls.append([tool, *args])
            if args[0] == "stop":
                if self.verdicts[args[1]].startswith("STARTING"):
                    return 1, "NOT RUNNING: STARTING\n", ""  # bg-run.sh stop leaves a run with no pid alone
                if self.stop_rc == 0:
                    self.verdicts[args[1]] = "STOPPED"
                return self.stop_rc, "STOPPED x\n" if self.stop_rc == 0 else "NOT RUNNING: rc=0\n", ""
            line = self.verdicts[args[1]]
            return self.WAIT_EXIT["rc=" if line.startswith("rc=") else line], line + "\n", ""
        return super().execute(argv, timeout)

    def peer(self) -> list[list[str]]:
        return [c[:2] + [a for a in c[3:]] for c in self.calls if c[0] in ("peer-plan.sh", "unstick") or c[:2] == ["bg-run.sh", "stop"]]

    def sent(self) -> list[str]:
        out: list[str] = []
        for c in self.calls:
            if c[0] == "unstick":
                with open(c[-1], newline="") as f:
                    out.append(f.read())
        return out

    def msg(self, turn: int) -> str:
        return os.path.join(self.wavedir, "msgs", f"t42.w1-42.0199-a.{turn}.md")

    def finish(self, run: str, name: str, text: str) -> None:
        self.mark(name, text)
        self.verdicts[run] = "rc=0"

    def test_paired_the_plan_is_saved_waited_on_relayed_and_the_planning_cleaned(self) -> None:
        with self.world():
            _, out = self.once()
            self.assertEqual(self.peer(), [["peer-plan.sh", "save-plan", "--from-file", self.msg(0)]])
            self.assertEqual(self.ledger(), [(0, "plan", "planning")])
            with open(os.path.join(self.plans, "claude-plan.md")) as f:
                self.assertEqual(f.read(), self.PLAN, "the saved final message is what save-plan reads")
            self.assertEqual((self.attention(), self.sent()), ([], []), "a planner still running is the next tick's")
            self.assertEqual(self.once()[1], "")
            self.assertEqual(self.calls, [["bg-run.sh", "wait", self.plan_run, "--within", "1"]] * 2,
                             "a later tick only reads the run: the sweep's read, then the turn's")
            self.finish(self.plan_run, "peer-plan.md", "## Peer plan\nUse `B`.\n")
            _, out = self.once()
            self.assertEqual(self.peer(), [["peer-plan.sh", "clean"], ["unstick", "far", "--expect-session", "0199-a", "--expect-resumes", "0",
                                                                       "--message", self.calls[-1][-1]]],
                             "paired: cleaned at its last stage, before the relay, which goes to the session and count read")
            self.assertEqual(self.sent(), ["PEER_PLAN\n\n## Peer plan\nUse `B`.\n"], "the peer plan verbatim, never a path")
            self.assertEqual(tally.classify(self.sent()[0])[0], "routine_answers", "a routine answer, counted by the unstick")
            self.assertEqual(self.ledger()[-1], (0, "plan", "answered"))
            self.assertIn("PEER_PLAN relayed from", out)
            self.assertEqual((self.attention(), self.once()[1], self.calls), ([], "", []), "answered once")

    def test_a_planner_done_before_the_handoff_is_relayed_in_the_same_tick(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
        self.assertEqual([c[1] for c in self.peer()], ["save-plan", "clean", "far"])
        self.assertEqual(self.ledger(), [(0, "plan", "planning"), (0, "plan", "relaying"), (0, "plan", "answered")])

    def test_paired_critique_relays_the_plan_then_critiques_the_reconciled_one(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "far"], "the worktree stays for the critic")
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.assertEqual(self.peer(), [
                ["peer-plan.sh", "save-plan", "--from-file", self.msg(1), "--reconciled"],
                ["peer-plan.sh", "critique", "--plan", os.path.join(self.plans, "reconciled-plan.md"), "--wave-file", self.path]])
            self.assertEqual(self.ledger()[-1], (1, "plan", "critiquing"))
            self.assertEqual((self.once()[1], [c[1] for c in self.calls]), ("", ["wait", "wait"]), "a running critic is waited on")
            self.finish(self.critique_run, "critique.md", "One error: C.\n")
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["clean", "far"])
            self.assertEqual(self.sent(), ["PEER_CRITIQUE\n\nOne error: C.\n"])
            self.assertEqual(tally.classify(self.sent()[0])[0], "routine_answers")
            self.assertEqual(self.attention(), [])
            self.resumes, self.message = 2, self.RECONCILED
            self.once()
            self.assertIn("one more PLAN_READY than paired+critique takes", self.attention()[-1])
            self.assertEqual(self.sent(), [], "a third plan is the coordinator's")

    def test_a_critique_already_started_is_adopted_never_started_twice(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.mark("critique-run", self.critique_run + "\n")  # a driver stopped after starting it, before its line
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
        self.assertEqual(self.peer(), [], "neither saved again nor critiqued again")
        self.assertEqual(self.ledger()[-1], (1, "plan", "critiquing"))

    def test_a_second_plan_in_paired_mode_and_unpaired_plans_are_attention(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.assertIn("one more PLAN_READY than paired takes", self.attention()[-1])
            self.assertEqual(self.peer(), [])
        for fields, why in (({}, "the board pairs no planning for the task (planning='', plan_dir='')"),
                            ({"planning": "paired", "plan_dir": "rel/dir"}, "plan_dir='rel/dir'"),
                            ({"planning": "paired", "plan_dir": os.path.join(self.dir, "elsewhere")}, "no peer planner run is recorded")):
            with self.subTest(fields=fields):
                self.rows = [row("t42", **fields)]
                self.session = f"0199-{len(why)}"  # a new session: a first plan again
                with self.world():
                    self.once()
                self.assertIn("a PLAN_READY the driver cannot pair: ", self.attention()[-1])
                self.assertIn(why, self.attention()[-1])
                self.assertEqual(self.peer(), [], "nothing saved, nothing sent")

    def test_a_gemini_workers_plans_are_paired_as_any_cli_workers(self) -> None:
        # #1754: since #1735 agy's step selection keeps an earlier step's handoff, so a Gemini worker's
        # PLAN_READY is the driver's: its first plan relayed, its reconciled plan critiqued.
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans, kind="gemini")]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "far"])
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
        self.assertEqual(self.attention(), [])

    def test_a_gemini_plan_beside_an_escalation_is_the_coordinators(self) -> None:
        # What log --last-result now keeps of a Gemini turn whose earlier step escalated (#1735).
        self.rows = [row("t42", planning="paired", plan_dir=self.plans, kind="gemini")]
        self.message = "PLAN_ESCALATION A or B? I recommend A.\n" + self.PLAN
        with self.world():
            self.once()
        self.assertIn("a PLAN_READY plan beside another marker (PLAN_ESCALATION)", self.attention()[-1])
        self.assertEqual(self.peer(), [], "nothing saved, nothing relayed")

    def test_a_stage_advances_only_on_a_plan_the_driver_saved(self) -> None:
        """A PLAN_READY with no planner run, or over a first plan saved from elsewhere, holds its stage."""
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        os.remove(os.path.join(self.plans, "plan-run"))
        with self.world():
            self.once()
            self.assertIn("no peer planner run is recorded", self.attention()[-1])
            self.assertIn("a PLAN_READY it sends next is read as its first plan again", self.attention()[-1])
            # The coordinator started the planner by hand and asked for the plan again: the first, again.
            self.mark("plan-run", self.plan_run + "\n")
            self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
            self.resumes = 1
            self.once()
            self.assertEqual(self.peer()[0], ["peer-plan.sh", "save-plan", "--from-file", self.msg(1)])
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
        # A first plan saved by hand (no ledger line of this driver's) is not overwritten by the next PLAN_READY.
        self.session = "0199-b"
        self.mark("claude-plan.from", json.dumps({"file": "/elsewhere/plan.md", "sha256": "0" * 64}) + "\n")
        with self.world():
            self.once()
        self.assertIn(f"{self.plans} already holds a first plan saved from /elsewhere/plan.md", self.attention()[-1])
        self.assertEqual(self.peer(), [], "nothing saved over it, nothing sent")

    def test_a_refused_save_or_critique_is_attention_quoting_its_first_line(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.rc["peer-plan.sh save-plan"] = 1
        with self.world():
            self.once()
            self.assertIn("peer-plan.sh save-plan refused (exit 1): peer-plan.sh: the plan does not read here; the worker waits for"
                          " PEER_PLAN", self.attention()[-1])
            self.assertNotIn("second line", self.attention()[-1])
            self.assertEqual(self.ledger(), [(0, "plan", "attention")])
            self.assertEqual(self.sent(), [])
            self.assertIn("a PLAN_READY it sends next is read as its first plan again", self.attention()[-1])
            # The coordinator asked for a resend: a refused save advances no stage.
            del self.rc["peer-plan.sh save-plan"]
            self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
            self.resumes = 1
            self.once()
            self.assertEqual(self.peer()[0], ["peer-plan.sh", "save-plan", "--from-file", self.msg(1)], "its first plan again")
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
            self.rc["peer-plan.sh critique"] = 1
            self.resumes, self.message = 2, self.RECONCILED
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
            self.assertIn("peer-plan.sh critique refused (exit 1): peer-plan.sh: the plan does not read here; the worker waits for"
                          " PEER_CRITIQUE", self.attention()[-1])
            self.assertEqual(self.sent(), [])
            # The coordinator cleared what refused (a live planner, stopped) and asked again: reconciled, again.
            del self.rc["peer-plan.sh critique"]
            self.resumes = 3
            self.once()
            self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
            self.assertEqual(self.ledger()[-1], (3, "plan", "critiquing"))

    def test_a_peer_run_that_gave_no_plan_is_attention_with_the_unavailable_message_ready(self) -> None:
        for verdict, output, said in (("rc=1", False, "ended rc=1"), ("DIED", False, "ended DIED"), ("STOPPED", False, "ended STOPPED"),
                                      ("rc=0", False, "ended rc=0 with no peer-plan.md"), ("rc=1", True, "ended rc=1")):
            with self.subTest(verdict=verdict, output=output):
                self.session = f"0199-{verdict}-{output}"
                for name in ("peer-plan.md", "claude-plan.md", "claude-plan.from"):
                    if os.path.exists(os.path.join(self.plans, name)):
                        os.remove(os.path.join(self.plans, name))
                if output:
                    self.mark("peer-plan.md", "a plan a failed run left\n")
                self.verdicts[self.plan_run] = verdict
                with self.world():
                    self.once()
                why = self.attention()[-1]
                self.assertIn(f"the peer planner's run {self.plan_run} {said}; the worker waits", why)
                self.assertIn(f"`peer-plan.sh clean {self.plans}`, step 6", why, "paired: the failed planner ends the planning")
                self.assertEqual(self.sent(), [], "no relay: the run's verdict decides, never the file")
                ready = self.attention_file()
                self.assertEqual(shlex.split(why.split("`")[1]), ["unstick", "far", "w1-42", "--expect-session", self.session,
                                                                 "--expect-resumes", "0", "--message", ready])
                with open(ready) as f:
                    text = f.read()
                self.assertTrue(text.startswith(f"PEER_PLAN_UNAVAILABLE the peer planner's run {self.plan_run} {said}."), text)
                self.assertIn("    log line 11\n", text)
                self.assertEqual(tally.classify(text)[0], "routine_answers")
                self.assertEqual(self.ledger()[-1], (0, "plan", "attention"))

    def test_a_peer_run_past_the_wait_is_expired_and_handed_up(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        with self.world():
            self.once()
            self.clock += wavedrive.PLAN_WAIT - 1
            self.assertEqual((self.once()[1], [c[1] for c in self.calls]), ("", ["wait", "wait"]), "not before 30 minutes")
            self.clock += 1
            self.stop_rc = 2  # a refused stop (a --managed run): its answer is not read
            self.once()
            self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "the mark, then one stop")
            self.assertEqual(self.ledger()[-2:], [(0, "plan", "expired"), (0, "plan", "attention")])
            self.assertIn(f"the peer planner's run {self.plan_run} was not relayed within 30m of the PLAN_READY and is expired", self.attention()[-1])
            self.assertNotIn("clean it", self.attention()[-1], "the critic still needs the worktree")
            with open(self.attention_file()) as f:
                self.assertIn("PEER_PLAN_UNAVAILABLE", f.read())
            # The coordinator resumed it by hand; the critic expires the same way, from its own PLAN_READY.
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.clock += wavedrive.PLAN_WAIT
            self.once()
            self.assertIn(f"the critic's run {self.critique_run} was not relayed within 30m of the PLAN_READY and is expired", self.attention()[-1])
            with open(self.attention_file()) as f:
                self.assertIn("PEER_CRITIQUE_UNAVAILABLE", f.read())
            self.assertEqual(self.sent(), [])

    def attention_file(self) -> str:
        with open(os.path.join(self.wavedir, "logs", "attention.jsonl")) as f:
            return json.loads(f.readlines()[-1])["file"]

    def test_the_relay_is_the_file_byte_for_byte_and_an_empty_one_is_attention(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "A\r\nB `c`\r\n")
        with self.world():
            self.once()
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nA\r\nB `c`\r\n"], "line endings as the run wrote them")
        for session, blank in (("0199-b", "\n\n"), ("0199-c", "")):
            with self.subTest(blank=blank), self.world():
                self.session = session
                self.finish(self.plan_run, "peer-plan.md", blank)
                for name in ("claude-plan.md", "claude-plan.from"):
                    os.remove(os.path.join(self.plans, name))
                _, out = self.once()
                self.assertIn("ended rc=0, but its peer-plan.md was blank", out)
                self.assertEqual(self.sent(), [])

    def test_a_peer_output_read_error_is_distinct_from_a_blank_plan(self) -> None:
        with self.world():
            self.once()
            self.finish(self.plan_run, "peer-plan.md", "A plan.\n")
            original: Any = open

            def unreadable(path: str, *args: Any, **kwargs: Any) -> Any:
                if path == os.path.join(self.plans, "peer-plan.md"):
                    raise OSError("read failed")
                return original(path, *args, **kwargs)

            with mock.patch.object(plan, "open", unreadable, create=True):
                self.once()
        self.assertIn("peer-plan.md did not read", self.attention()[-1])
        self.assertEqual(self.sent(), [])

    def test_the_peer_deadline_holds_while_the_worker_runs_or_is_gone(self) -> None:
        """One outcome per recorded run: expired at the wait whatever the worker's state, the stop's answer
        unread, and nothing from it relayed, whatever it does after (a refused stop, a run finishing late)."""
        self.stop_rc = 2  # refused: the run goes on
        with self.world():
            self.once()
            self.state = "RUNNING"  # a turn of its own, begun after the PLAN_READY
            self.clock += wavedrive.PLAN_WAIT - 1
            self.once()
            self.assertEqual(self.peer(), [])
            self.clock += 1
            self.once()
            self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "expired at the deadline, the worker still running")
            self.once()
            self.assertEqual(self.peer(), [], "marked once: the mark is on the ledger, not in a process")
            self.finish(self.plan_run, "peer-plan.md", "A plan finished after the wait.\n")  # rc=0, past the deadline
            self.state = "EXITED(0)"
            self.once()
        self.assertIn(f"the peer planner's run {self.plan_run} was not relayed within 30m of the PLAN_READY and is expired", self.attention()[-1])
        self.assertEqual(self.sent(), [], "no late plan relayed")
        # A worker gone, and one replaced under another name: their recorded runs expire all the same.
        for name in ("claude-plan.md", "claude-plan.from"):
            os.remove(os.path.join(self.plans, name))
        self.session, self.state, self.stop_rc = "0199-b", "EXITED(0)", 0
        self.verdicts[self.plan_run] = "RUNNING"
        with self.world():
            self.once()
            self.state = "ORPHANED"
            self.once()
            self.assertIn("is still open", self.attention()[-1])
            self.rows = [row("t42", worker="w2-42", planning="paired", plan_dir=self.plans)]  # the replacement
            self.state = "RUNNING"
            self.clock += wavedrive.PLAN_WAIT
            self.once()
        self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "the predecessor's open run is expired, its worker served no more")
        self.assertEqual(self.ledger()[-1], (0, "plan", "expired"))
        self.assertIn(f"the peer run {self.plan_run} of t42 is still running 30m after its PLAN_READY", self.attention()[-1])
        self.assertIn(f"stop {self.plan_run}`", self.attention()[-1], "the coordinator holds the run and its stop command")

    def start_pending_plan(self, case: str) -> None:
        self.session = "s-" + case.replace(" ", "-")
        self.verdicts[self.plan_run] = "RUNNING"
        for name in ("claude-plan.md", "claude-plan.from"):
            if os.path.exists(os.path.join(self.plans, name)):
                os.remove(os.path.join(self.plans, name))
        self.message = self.PLAN
        self.once()
        self.assertEqual(self.ledger()[-1], (self.results or self.resumes, "plan", "planning"))

    def test_only_the_recorded_returned_claude_turn_gets_a_failure_command(self) -> None:
        self.rows = [row("t42", kind="claude", planning="paired", plan_dir=self.plans)]
        self.state, self.results, self.resumes = "IDLE", 3, 1
        with self.world():
            self.once()
            self.verdicts[self.plan_run] = "rc=1"
            _, out = self.once()
        ready = self.attention_file()
        self.assertEqual(shlex.split(out.split("`")[1]), ["unstick", "far", "w1-42", "--expect-session", "0199-a",
                                                         "--expect-resumes", "1", "--expect-results", "3", "--message", ready])
        self.assertEqual(self.sent(), [])

    def test_t2311_a_buried_plan_is_saved_and_its_peer_plan_relayed_once(self) -> None:
        """The sighting: a paired worker's PLAN_READY, then a late notice's turn with no marker."""
        self.rows = [row("t42", kind="claude", planning="paired", plan_dir=self.plans)]
        self.state, self.results, self.message = "IDLE", 2, "Nothing changes: the `PLAN_READY` block in my previous message stands.\n"
        self.since = [self.PLAN.rstrip("\n"), self.message.rstrip("\n")]
        with self.world():
            self.once()
            self.assertEqual(self.peer(), [["peer-plan.sh", "save-plan", "--from-file", self.msg(2)]])
            with open(os.path.join(self.plans, "claude-plan.md")) as f:
                self.assertEqual(f.read(), self.PLAN, "turn 1's plan, under the returned turn's name")
            self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
            self.once()
            self.assertEqual(self.peer(), [["peer-plan.sh", "clean"], ["unstick", "far", "--expect-session", "0199-a", "--expect-resumes", "0",
                                                                       "--expect-results", "2", "--message", self.calls[-1][-1]]])
            self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
            self.assertEqual((self.attention(), self.once()[1], self.calls), ([], "", []), "relayed once")

    def test_a_failure_never_instructs_a_resume_of_a_later_or_unsettled_turn(self) -> None:
        self.rows = [row("t42", kind="claude", planning="paired", plan_dir=self.plans)]
        for case in ("wakeup", "unread", "running", "unreachable", "missing resumes"):
            with self.subTest(case=case), self.world():
                self.results, self.state, self.unread = 1, "IDLE", 0
                self.rc.clear()
                self.out.clear()
                self.start_pending_plan(case)
                self.verdicts[self.plan_run] = "rc=1"
                if case == "wakeup":
                    self.results, self.message = 2, "The next turn."
                elif case == "unread":
                    self.unread = 1
                elif case == "running":
                    self.state = "RUNNING"
                elif case == "unreachable":
                    self.rc["status"] = 4
                else:
                    self.out["status"] = self.status_line().replace("resumes=0", "resumes=")
                _, out = self.once()
                self.assertIn(f"turn 1 session={self.session}", out)
                self.assertIn(f"{self.session}.1.unavailable.md", out)
                self.assertNotIn("unstick", out)
                self.assertNotIn("the worker waits", out)
                self.assertEqual(self.sent(), [])

    def test_a_hung_receiver_probe_is_bounded_and_cannot_supply_a_command(self) -> None:
        with self.world():
            self.once()
            self.verdicts[self.plan_run] = "rc=1"
            self.rc["status"] = 124  # even the fake's matching stdout cannot establish a receiver
            with mock.patch.object(wavedrive, "execute", side_effect=self.execute) as calls:
                _, out = self.once()
        probes = [c.args[1] for c in calls.call_args_list if c.args[0][1:] == ["status", "far", "w1-42"]]
        self.assertEqual(probes, [15.0])
        self.assertIn("ended rc=1", out)
        self.assertNotIn("unstick", out)
        self.assertEqual(self.ledger()[-1], (0, "plan", "attention"))

    def test_a_replacement_during_save_plan_gets_no_immediate_failure_instruction(self) -> None:
        self.statuses = [self.status_line()]
        self.session = "replacement"
        self.verdicts[self.plan_run] = "rc=1"
        with self.world():
            _, out = self.once()
        self.assertIn("turn 0 session=0199-a", out)
        self.assertIn("the worker's session changed", out)
        self.assertNotIn("unstick", out)
        self.assertIn(f"`peer-plan.sh clean {self.plans}`, step 6", out)

    def test_a_failed_run_no_turn_will_read_is_reported_once_by_the_sweep(self) -> None:
        """The sweep reports a terminal failure against its recorded turn, whatever worker could take a relay: a
        same-name replacement (a new session), another name, or a dropped row. Once, across rounds."""
        paired = {"planning": "paired", "plan_dir": self.plans}
        for name, session, after in (("same name, new session", "0199-z", [row("t42", **paired)]),
                                     ("another name", "0199-a", [row("t42", worker="w2-42", **paired)]),
                                     ("dropped row", "0199-a", [row("t42", state="dropped", **paired)])):
            with self.subTest(name=name):
                for f in ("drive.jsonl", "attention.jsonl"):
                    if os.path.exists(os.path.join(self.wavedir, "logs", f)):
                        os.remove(os.path.join(self.wavedir, "logs", f))
                for f in ("claude-plan.md", "claude-plan.from"):
                    if os.path.exists(os.path.join(self.plans, f)):
                        os.remove(os.path.join(self.plans, f))
                self.session, self.state, self.resumes = "0199-a", "EXITED(0)", 0
                self.rows = [row("t42", planning="paired", plan_dir=self.plans)]
                self.verdicts[self.plan_run] = "RUNNING"
                with self.world():
                    self.once()
                    self.assertEqual(self.ledger(), [(0, "plan", "planning")])
                    self.session, self.rows = session, after
                    self.state, self.message = "EXITED(0)", "The replacement's own message."
                    self.verdicts[self.plan_run] = "rc=1"
                    _, out = self.once()
                    self.once()
                    self.message = self.PLAN
                told = [why for why in self.attention() if self.plan_run in why]
                self.assertEqual(len(told), 1, told)
                self.assertIn(f"the peer planner's run {self.plan_run} ended rc=1", told[0])
                self.assertIn(f"turn 0 session=0199-a: {told[0]}", out)
                self.assertNotIn("unstick", out)
                self.assertNotIn("the worker waits", told[0])
                self.assertIn(f"`peer-plan.sh clean {self.plans}`, step 6", told[0])
                self.assertNotIn("after the resume", told[0])
                ready = self.msg(0).removesuffix(".md") + ".unavailable.md"
                self.assertIn(ready, out)
                with open(ready) as f:
                    self.assertTrue(f.read().startswith("PEER_PLAN_UNAVAILABLE "))
                self.assertEqual(self.sent(), [])

    def test_a_completed_run_without_a_receiver_is_handed_up_and_never_waited_on_again(self) -> None:
        for case in ("session", "name", "dropped", "resumed", "gone", "state attention", "blank"):
            with self.subTest(case=case), self.world():
                self.state, self.resumes = "EXITED(0)", 0
                self.rows = [row("t42", planning="paired", plan_dir=self.plans)]
                self.start_pending_plan(case)
                old = self.session
                self.state = "RUNNING"
                if case == "session":
                    self.session = "replacement"
                elif case == "name":
                    self.rows = [row("t42", worker="w2-42", planning="paired+critique", plan_dir="/replacement")]
                elif case in ("dropped", "blank"):
                    self.rows = [row("t42", state="dropped")]
                elif case == "resumed":
                    self.resumes = 1
                else:
                    self.state = "ORPHANED"
                    if case == "state attention":
                        self.once()
                        self.state = "EXITED(0)"
                self.finish(self.plan_run, "peer-plan.md", "\n\n" if case == "blank" else "A finished plan.\n")
                _, out = self.once()
                self.assertEqual(self.peer(), [])
                again = self.once()[1]
                self.assertNotIn(["bg-run.sh", "wait", self.plan_run, "--within", "1"], self.calls)
                self.assertEqual(again, "")
                self.assertIn(f"turn 0 session={old}", out)
                self.assertIn(self.plan_run, out)
                self.assertNotIn("unstick", out)
                self.assertIn(f"`peer-plan.sh clean {self.plans}`, step 6", out)
                self.assertNotIn("If this was paired", out)
                self.assertEqual(self.ledger()[-1], (0, "plan", "attention"))
                if case == "blank":
                    self.assertIn("peer-plan.md was blank", out)
                    with open(self.attention_file()) as f:
                        self.assertTrue(f.read().startswith("PEER_PLAN_UNAVAILABLE "))
                else:
                    self.assertEqual(self.attention_file(), os.path.join(self.plans, "peer-plan.md"))
                    self.assertIn(self.attention_file(), out)

    def test_an_older_run_uses_the_dropped_rows_mode_only_for_its_own_directory(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        for mode, directory, clean, conditional in (("paired", self.plans, True, False),
                                                    ("paired+critique", self.plans, False, False),
                                                    ("paired+critique", "/replacement", True, True)):
            with self.subTest(mode=mode, directory=directory), self.world():
                self.rows = [row("t42", state="dropped", planning=mode, plan_dir=directory)]
                with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
                    f.write(json.dumps({"task": "t42", "worker": "w1-42", "session": "old", "turn": 0, "kind": "plan",
                                        "status": "planning", "run": self.plan_run, "stage": "first", "plan_dir": self.plans}) + "\n")
                self.verdicts[self.plan_run] = "rc=1"
                _, out = self.once()
                self.assertIn("ended rc=1", out)
                self.assertEqual(f"`peer-plan.sh clean {self.plans}`, step 6" in out, clean)
                self.assertEqual("If this was paired" in out, conditional)
                self.assertNotIn("unstick", out)

    def test_a_mode_edited_after_the_plan_changes_neither_the_clean_nor_the_notice(self) -> None:
        for recorded, edited, ends in (("paired", "paired+critique", True), ("paired+critique", "paired", False)):
            for ended in ("relayed", "rc=1"):
                with self.subTest(recorded=recorded, ended=ended), self.world():
                    self.session = f"0199-{recorded}-{ended}"
                    for name in ("claude-plan.md", "claude-plan.from"):
                        if os.path.exists(os.path.join(self.plans, name)):
                            os.remove(os.path.join(self.plans, name))
                    self.verdicts[self.plan_run] = "RUNNING"
                    self.rows = [row("t42", planning=recorded, plan_dir=self.plans)]
                    self.once()
                    self.assertEqual(self.ledger()[-1], (0, "plan", "planning"))
                    self.rows = [row("t42", planning=edited, plan_dir=self.plans)]
                    if ended == "relayed":
                        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
                        self.once()
                        self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
                        self.assertEqual(["peer-plan.sh", "clean"] in self.peer(), ends)
                    else:
                        self.verdicts[self.plan_run] = ended
                        self.once()
                        self.assertEqual("so clean it after the resume" in self.attention()[-1], ends)
                        self.assertEqual("peer-plan.sh clean" in self.attention()[-1], ends)

    def test_a_mode_edited_after_the_first_plan_does_not_change_which_plan_is_next(self) -> None:
        """ludics#2032: the second PLAN_READY is read by the mode the first one's ledger line recorded."""
        for recorded, edited in (("paired", "paired+critique"), ("paired+critique", "paired"), ("paired+critique", "")):
            with self.subTest(recorded=recorded, edited=edited), self.world():
                self.session = f"0199-{recorded}-{edited}"
                for name in ("claude-plan.md", "claude-plan.from", "critique-run"):
                    if os.path.exists(os.path.join(self.plans, name)):
                        os.remove(os.path.join(self.plans, name))
                self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
                self.rows = [row("t42", planning=recorded, plan_dir=self.plans)]
                self.resumes, self.message = 0, self.PLAN
                self.once()
                self.assertEqual(self.ledger()[-1], (0, "plan", "answered"))
                told = len(self.attention())
                self.rows = [row("t42", planning=edited, plan_dir=self.plans)]
                self.resumes, self.message = 1, self.RECONCILED
                self.once()
                if recorded == "paired":
                    self.assertIn("one more PLAN_READY than paired takes", self.attention()[-1])
                    self.assertEqual(self.peer(), [], "no critique on a worktree the first relay cleaned")
                else:
                    self.assertEqual([c[1] for c in self.peer()], ["save-plan", "critique"])
                    self.assertEqual((self.ledger()[-1], len(self.attention())), ((1, "plan", "critiquing"), told))

    def test_an_older_runs_relay_cleans_by_the_rows_mode_only_for_its_own_directory(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        for mode, directory, clean, told in (("paired", self.plans, True, False),
                                             ("paired+critique", self.plans, False, False),
                                             ("paired", "/replacement", False, True)):
            with self.subTest(mode=mode, directory=directory), self.world():
                self.rows = [row("t42", planning=mode, plan_dir=directory)]
                with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
                    f.write(json.dumps({"task": "t42", "worker": "w1-42", "session": self.session, "turn": 0, "kind": "plan",
                                        "status": "planning", "run": self.plan_run, "stage": "first", "plan_dir": self.plans}) + "\n")
                _, out = self.once()
                self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
                self.assertEqual(["peer-plan.sh", "clean"] in self.peer(), clean)
                self.assertEqual("If this was paired without critique" in out, told, "unknown: asked, never removed")

    def test_only_the_critique_ends_paired_with_critique_when_the_row_is_gone(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        with self.world():
            self.once()
            self.verdicts[self.plan_run] = "rc=1"
            self.state = "RUNNING"
            _, out = self.once()
            self.assertIn("ended rc=1", out)
            self.assertNotIn("peer-plan.sh clean", out)
            self.state, self.resumes, self.message = "EXITED(0)", 1, self.RECONCILED
            self.once()
            self.finish(self.critique_run, "critique.md", "Critique.\n")
            self.rows = []
            _, out = self.once()
        self.assertEqual(self.attention_file(), os.path.join(self.plans, "critique.md"))
        self.assertIn(f"`peer-plan.sh clean {self.plans}`, step 6", out)
        self.assertNotIn("unstick", out)
        self.assertEqual(self.peer(), [])

    def test_a_claude_wakeup_can_still_collect_a_valid_plan(self) -> None:
        self.rows = [row("t42", kind="claude", planning="paired", plan_dir=self.plans)]
        self.state, self.results = "IDLE", 1
        with self.world():
            self.once()
            self.results, self.message = 2, "The next turn."
            self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
            self.once()
        self.assertIn("turn 2 ended while the peer plan relay", self.attention()[-1])
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
        self.assertEqual(self.ledger()[-1], (1, "plan", "answered"))

    def test_a_finished_critique_with_a_transient_status_failure_can_still_be_relayed(self) -> None:
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        with self.world():
            self.once()
            self.resumes, self.message = 1, self.RECONCILED
            self.once()
            self.finish(self.critique_run, "critique.md", "Critique.\n")
            self.rc["status"] = 4
            self.once()
            self.assertEqual(self.attention(), [])
            self.assertEqual(self.ledger()[-1], (1, "plan", "critiquing"))
            self.rc["status"] = 0
            self.once()
        self.assertEqual(self.sent(), ["PEER_CRITIQUE\n\nCritique.\n"])

    def test_a_driver_stopped_between_the_record_and_the_stop_leaves_the_coordinator_the_run(self) -> None:
        with self.world():
            self.once()
            self.clock += wavedrive.PLAN_WAIT
            real = self.execute

            def dies_at_stop(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
                if os.path.basename(argv[0]) == "bg-run.sh" and argv[1] == "stop":
                    raise KeyboardInterrupt  # the driver stopped before its stop ran
                return real(argv, timeout)
            with mock.patch.object(wavedrive, "execute", side_effect=dies_at_stop):
                with self.assertRaises(KeyboardInterrupt):
                    self.once()
            self.assertEqual(self.ledger()[-1], (0, "plan", "expired"))
            self.assertIn(f"stop {self.plan_run}`", self.attention()[-1], "told before the record and the stop")
            self.once()  # the restarted driver: the turn reads expired, and the run is the coordinator's
        self.assertIn("is expired", self.attention()[-1])
        self.assertEqual(self.sent(), [])

    def test_a_first_plan_with_no_provenance_for_this_turn_is_never_overwritten(self) -> None:
        self.mark("claude-plan.md", "The first plan, saved by a save cut before its record.\n")
        with self.world():
            self.once()
        self.assertIn("already holds a first plan saved from a source claude-plan.from does not name", self.attention()[-1])
        self.assertEqual(self.peer(), [])
        with open(os.path.join(self.plans, "claude-plan.md")) as f:
            self.assertEqual(f.read(), "The first plan, saved by a save cut before its record.\n")

    def test_a_worker_gone_with_its_peer_run_open_names_the_run(self) -> None:
        with self.world():
            self.once()
            self.state = "ORPHANED"
            self.once()
        self.assertIn(f"the worker is ORPHANED on far, no returned turn; its peer run {self.plan_run} is still open",
                      self.attention()[-1])

    def test_a_refused_clean_is_told_and_the_relay_still_sent(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        self.rc["peer-plan.sh clean"] = 1
        with self.world():
            self.once()
        self.assertIn(f"peer-plan.sh clean {self.plans} refused (exit 1): peer-plan.sh: the plan does not read here", self.attention()[-1])
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nPeer.\n"])
        self.assertEqual(self.ledger()[-1], (0, "plan", "answered"))

    def test_plan_escalation_stays_the_coordinators(self) -> None:
        for message in ("PLAN_ESCALATION\nWhich of A or B?\n", self.PLAN + "\nPLAN_ESCALATION\nWhich of A or B?\n"):
            with self.subTest(message=message):
                self.session = f"0199-{len(message)}"
                self.message = message
                with self.world():
                    self.once()
                self.assertEqual((self.peer(), self.ledger()[-1]), ([], (0, "turn", "attention")))
        self.assertIn("a PLAN_READY plan beside another marker (PLAN_ESCALATION)", self.attention()[-1])

    def test_a_relay_the_driver_stopped_inside_is_never_sent_again(self) -> None:
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        self.rc["unstick"] = 6  # the lease lost inside the unstick: whether it landed is unknown
        with self.world():
            self.assertEqual(self.once()[0], 1)
            self.assertEqual(self.ledger()[-1], (0, "plan", "relaying"))
            self.rc["unstick"] = 0
            self.once()
        self.assertIn("a peer plan relay may have been sent before the driver stopped", self.attention()[-1])
        self.assertEqual([c[0] for c in self.calls if c[0] == "unstick"], [], "never a second relay")

    def test_a_run_finished_inside_the_wait_is_relayed_not_expired(self) -> None:
        """Step 3's deadline stops a planner STILL running: one that finished at minute 29 while its worker ran a
        turn of its own is relayed when the worker returns at minute 31, never expired."""
        with self.world():
            self.once()
            self.state = "RUNNING"
            self.clock += wavedrive.PLAN_WAIT - 60
            self.finish(self.plan_run, "peer-plan.md", "On time.\n")
            self.once()
            self.clock += 120
            self.once()
            self.assertEqual(self.peer(), [], "no stop: the run had finished")
            self.state = "EXITED(0)"
            self.once()
        self.assertEqual(self.sent(), ["PEER_PLAN\n\nOn time.\n"])
        self.assertNotIn("expired", [status for _, kind, status in self.ledger() if kind == "plan"])

    def test_wave_turn_expires_only_its_own_tasks_runs(self) -> None:
        """`wave turn <wave.json> t42` is a one-worker command: the deadline sweep touches no other task's run."""
        other = os.path.join(self.plans, "runs", "run-9")
        self.verdicts[other] = "RUNNING"
        self.rows = [row("t42", planning="paired", plan_dir=self.plans), row("t43", planning="paired", plan_dir=self.plans)]
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
            for task, worker, run in (("t42", "w1-42", self.plan_run), ("t43", "w1-43", other)):
                f.write(json.dumps({"task": task, "worker": worker, "session": "s-old", "turn": 0, "kind": "plan", "status": "planning",
                                    "run": run, "stage": "first", "plan_dir": self.plans, "since": 0}) + "\n")
        self.clock = wavedrive.PLAN_WAIT
        with self.world():
            self.calls.clear()
            captured(wavedrive.cmd_turn, self.cfg, [self.path, "t42"])
        self.assertEqual([c[2] for c in self.calls if c[:2] == ["bg-run.sh", "stop"]], [self.plan_run], "t42's run alone")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
            self.assertEqual([e["task"] for e in map(json.loads, f) if e["status"] == "expired"], ["t42"])
        with self.world():
            self.once()  # wave drive sweeps the whole wave
        self.assertEqual([c[2] for c in self.calls if c[:2] == ["bg-run.sh", "stop"]], [other])

    def test_a_run_still_starting_at_the_wait_is_expired(self) -> None:
        self.verdicts[self.plan_run] = "STARTING"
        with self.world():
            self.once()
            self.clock += wavedrive.PLAN_WAIT
            self.once()
        self.assertIn(f"was not relayed within 30m of the PLAN_READY and is expired: the coordinator was told, with its stop command", self.attention()[-1])
        self.assertIn("so clean it after the resume", self.attention()[-1], "paired: that ended its planning")
        self.assertEqual(self.peer(), [["bg-run.sh", "stop"]], "the deadline's stop, which a run with no pid answers NOT RUNNING")

    def test_a_pending_relay_is_an_open_run_for_an_outrun_and_for_deliver(self) -> None:
        worker = wavedrive.Worker("t42", "w1-42", "far", {}, session="s", count="results")
        line = {"task": "t42", "worker": "w1-42", "session": "s", "count": "results", "turn": 1, "kind": "plan", "status": "planning"}
        self.assertEqual(wavedrive.open_review_in([line], worker, 2), line)
        self.assertIsNone(wavedrive.open_review_in([{**line, "status": "answered"}], worker, 2))

    def test_the_driver_calls_each_verb_with_flags_its_usage_names(self) -> None:
        """The fakes accept any argv: each flag the driver passes must be one peer-plan.sh's usage gives its verb."""
        lines: dict[str, str] = {}
        verb = ""
        for line in plan.USAGE.replace("usage:", "").splitlines():
            if "peer-plan.sh" in line:
                verb = line.split()[1]
            lines[verb] = lines.get(verb, "") + line  # a verb's usage continues on its indented lines
        self.rows = [row("t42", planning="paired+critique", plan_dir=self.plans)]
        self.finish(self.plan_run, "peer-plan.md", "Peer.\n")
        calls: list[list[str]] = []
        with self.world():
            for step in range(3):
                if step == 1:
                    self.resumes, self.message = 1, self.RECONCILED
                if step == 2:
                    self.finish(self.critique_run, "critique.md", "C.\n")
                self.once()
                calls += self.calls
            os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            queued = wavedrive.Queued("t42", "sol", "far", (), "paired+critique", (), "", "")
            self.calls.clear()
            captured(lambda: driver.start_planner(wavedrive.Worker("t42", "", "far", {}), queued, "paired+critique", B))
            calls += self.calls
        verbs: set[str] = set()
        for call in (c for c in calls if c[0] == "peer-plan.sh"):
            verbs.add(call[1])
            for flag in (a for a in call[2:] if a.startswith("--")):
                self.assertRegex(lines[call[1]], re.escape(flag) + r"(?![\w-])", call)
        self.assertEqual(verbs, {"start", "save-plan", "critique", "clean"})


if __name__ == "__main__":
    unittest.main()

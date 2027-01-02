"""closeout.py (#982), its readers one input at a time. The verb's whole flow -- the steps, the one
line, the refusals before any write and a re-run resuming a partial close -- is pinned end to end
in issue-wave/scripts/test-fleet-worker.sh's "execution conclude --standing-handback" section."""

import contextlib
import io
import json
import os
import subprocess
import unittest
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import closeout, execution as ex
from ludics.fleetworker.config import load_config
from ludics.fleetworker.transport import Done
from ludics.tests.test_fleetworker_execution import bg_text, run_record

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
CFG = load_config(os.path.join(CHECKOUT, "issue-wave", "scripts", "fleet-worker.sh"), {"FLEET_ANCHOR": "local"}, host="testbox")
OID = "a" * 40


def record(identity: str, state: str = "running", standing: bool = True, worker: str = "w1", wave: str = "w",
           checkout: str | None = "/wt", repository: str = "o/r") -> dict[str, Any]:
    made: dict[str, Any] = {"request_id": identity, "state": state, "request": {
        "wave": wave, "worker": worker, "repository": repository, **({"standing": True} if standing else {})}}
    return {**made, "checkout": checkout} if checkout else made


class Refusing(unittest.TestCase):
    def refuses(self, rc: int, text: str, call: Any, *args: Any) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(cli.Exit) as caught:
            call(*args)
        self.assertEqual(caught.exception.rc, rc, out.getvalue())
        self.assertIn(text, out.getvalue())
        return out.getvalue()


class TheRecords(Refusing):
    def test_an_open_record_is_to_conclude_off_its_own_checkout_a_concluded_one_is_not(self) -> None:
        records = [record("a", checkout="/a"), record("b", checkout="/b"), record("c", state="concluded")]
        todo, others = closeout.to_conclude("w", "t", records, ["a", "b", "c"], "o/r", "w1")
        self.assertEqual((todo, others), ([("a", "/a"), ("b", "/b")], []))

    def test_each_refusal(self) -> None:
        self.refuses(1, "x, which the registry does not hold", closeout.to_conclude, "w", "t", [], ["x"], "o/r", "")
        self.refuses(1, "which is no standing reservation", closeout.to_conclude, "w", "t", [record("x", standing=False)], ["x"], "o/r", "")
        self.refuses(1, "x records no checkout", closeout.to_conclude, "w", "t", [record("x", checkout=None)], ["x"], "o/r", "")

    def test_a_named_record_of_another_task_is_refused(self) -> None:
        """A wrong id must not conclude another live worker's reservation as passing (the local
        review of the close-out)."""
        call = closeout.to_conclude
        self.refuses(1, "x, whose wave is other, not w", call, "w", "t", [record("x", wave="other")], ["x"], "o/r", "w1")
        self.refuses(1, "x, whose worker is w2, not w1", call, "w", "t", [record("x", worker="w2")], ["x"], "o/r", "w1")
        self.refuses(1, "x, whose repository is o/q, not o/r", call, "w", "t", [record("x", repository="o/q")], ["x"], "o/r", "w1")

    def test_a_repository_compares_without_case_and_a_row_with_no_worker_reads_none(self) -> None:
        records = [record("x", repository="O/R", worker="anyone")]
        self.assertEqual(closeout.to_conclude("w", "t", records, ["x"], "o/r", ""), ([("x", "/wt")], []))

    def test_the_rows_silence_is_no_licence(self) -> None:
        """An open standing record of the worker the row does not name: board and registry disagree."""
        self.refuses(1, "does not name: y", closeout.to_conclude, "w", "t", [record("x"), record("y")], ["x"], "o/r", "w1")

    def test_another_wave_or_worker_is_not_this_workers(self) -> None:
        records = [record("x"), record("y", worker="w2"), record("z", wave="other")]
        self.assertEqual(closeout.to_conclude("w", "t", records, ["x"], "o/r", "w1"), ([("x", "/wt")], []))

    def test_with_no_worker_on_the_row_only_the_named_are_read(self) -> None:
        self.assertEqual(closeout.to_conclude("w", "t", [record("x"), record("y")], ["x"], "o/r", ""), ([("x", "/wt")], []))

    def test_any_other_open_request_is_named_never_concluded(self) -> None:
        records = [record("x"), record("leg", standing=False), record("old", standing=False, state="concluded")]
        self.assertEqual(closeout.to_conclude("w", "t", records, ["x"], "o/r", "w1"), ([("x", "/wt")], ["leg"]))


def shell_words(line: str) -> list[str]:
    """The words Bash reads ``line`` as, each printed NUL-terminated."""
    done = subprocess.run(["bash", "-c", f"printf '%s\\0' {line}"], capture_output=True, check=True)
    return done.stdout.decode("utf-8", "surrogateescape").split("\0")[:-1]


class NoPR(Refusing):
    def setUp(self) -> None:
        self.records = [record("a")]
        self.records[0]["request"]["execution_host"] = "box"
        self.doc: dict[str, Any] = {"tasks": [{"task": "t", "fields": {
            "repository": "o/r", "standing": "a", "worker": "w1"}}], "log": []}
        self.calls: list[list[str]] = []
        self.code = "0"
        self.stop = ""
        self.run_over: dict[str, str] = {}
        self.valid_runs: set[str] = {"/run"}
        self.seen_runs: list[str] = []
        self.last_out = ""
        self.head: str | ex.Refusal = OID

    def read_run(self, _cfg: Any, _host: str, directory: str, _head: str) -> dict[str, str]:
        self.seen_runs.append(directory)
        if directory in self.valid_runs:
            return run_record(**{"wt": "/wt", "whead": OID, "launched": OID, "exit": self.code, **self.run_over})
        return {"dir": "0"}

    def write(self, _cfg: Any, args: list[str]) -> tuple[int, str]:
        self.calls.append(args)
        if args[:2] == ["execution", "conclude"]:
            data = json.loads(ex.read_payload("conclude", args[1:]))
            target = next(r for r in self.records if r["request_id"] == data["request_id"])
            target.update(data, state="concluded", history=[{"data": data}])
            return 0, json.dumps(target)
        if args[:2] == ["board", "log"]:
            if self.stop == "log":
                return 1, "interrupted"
            self.doc["log"].append({"text": args[3]})
        if args[:2] == ["board", "set"]:
            for arg in args[4:]:
                key, _, value = arg.partition("=")
                self.doc["tasks"][0]["fields"][key] = value
        return 0, "ok"

    def listed(self, _cfg: Any) -> Done:
        return Done(0, json.dumps(self.records))

    def unused(self, _cfg: Any, _record: Any, request: str, *_args: Any) -> str | None:
        return json.dumps({"request_id": request, "verdict": "not-launched"}) if request == "unused" else None

    def close(self, *runs: str, cancelled: bool = False, extra: tuple[str, ...] = ()) -> int:
        out = io.StringIO()
        with (mock.patch.object(closeout, "board_document", return_value=self.doc),
              mock.patch.object(closeout, "listing", side_effect=self.listed),
              mock.patch.object(closeout, "stepped", side_effect=self.write),
              mock.patch.object(ex, "observed_sha_of", return_value=self.head),
              mock.patch.object(ex, "read_run", side_effect=self.read_run),
              mock.patch.object(ex, "read_bg_run", return_value={"dir": "0"}),
              mock.patch.object(ex, "unused_leg", side_effect=self.unused),
              contextlib.redirect_stdout(out)):
            try:
                return closeout.cmd_close(CFG, ["w", "t", "--no-pr", *[a for r in runs for a in ("--run", r)],
                                                *extra, *(["--cancelled"] if cancelled else [])])
            finally:
                self.last_out = out.getvalue()

    def assert_run_closes(self, code: str, verdict: str) -> None:
        self.code = code
        self.assertEqual(self.close("/run"), 0)
        self.assertEqual(self.seen_runs, ["/run"])
        self.assertEqual(self.records[0]["verdict"], verdict)
        self.assertEqual(self.doc["tasks"][0]["fields"]["state"], "done, no PR")
        self.assertNotIn("pr", self.doc["tasks"][0]["fields"])
        self.assertFalse(os.path.exists(self.calls[0][2]), "staged payload removed after conclude returns")

    def test_a_passed_run_closes_with_pass(self) -> None:
        self.assert_run_closes("0", "pass")

    def test_run_with_trailing_whitespace_closes_against_record(self) -> None:
        self.assertEqual(self.close("/run  "), 0)
        self.assertEqual(self.seen_runs, ["/run"])
        self.assertEqual(self.records[0]["verdict"], "pass")
        self.assertEqual(self.doc["tasks"][0]["fields"]["state"], "done, no PR")

    def test_unknown_run_path_refuses_in_close_harness(self) -> None:
        """Negative control (#1388): NoPR.close() must check the directory passed to ex.read_run
        rather than returning run_record(...) unconditionally."""
        with self.assertRaises(cli.Exit) as caught:
            self.close("/nonexistent")
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("run /nonexistent matches 0 standing records", self.last_out)
        self.assertIn("give --run the project's test-run directory for that checkout or a bg-run.sh directory"
                      " whose request file names the standing record", self.last_out)
        self.assertIn("no run directory /nonexistent on box", self.last_out)
        self.assertEqual(self.seen_runs, ["/nonexistent"])
        self.assertEqual(self.calls, [])

    def test_multiple_runs_for_one_record_ask_for_just_the_final_run(self) -> None:
        self.valid_runs.add("/smoke")
        with self.assertRaises(cli.Exit) as caught:
            self.close("/smoke", "/run")
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("multiple runs name standing record a; keep only the final verification's --run for this record"
                      " (one RUN line in the hand-back); nothing closed", self.last_out)
        self.assertEqual(self.calls, [])

    def test_a_failed_run_closes_with_fail(self) -> None:
        self.assert_run_closes("1", "fail")

    def test_a_hold_record_of_another_request_closes_nothing(self) -> None:
        """#870: a hold's record names the request it ran under; the board close reads the same
        binding as --from-run, so another request's measurement cannot close this standing one."""
        self.run_over = {"held": "1", "runner": "none", "outcome": "exited", "hrequest": "measurement-other"}
        with self.assertRaises(cli.Exit) as caught:
            self.close("/run")
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("records the hold's request measurement-other, not a", self.last_out)
        self.assertEqual([c for c in self.calls if c[:2] == ["execution", "conclude"]], [])
        self.assertNotEqual(self.doc["tasks"][0]["fields"].get("state"), "done, no PR")

    def test_a_hold_record_of_this_request_closes_with_its_outcome(self) -> None:
        self.run_over = {"held": "1", "runner": "none", "outcome": "exited", "hrequest": "a"}
        self.assert_run_closes("0", "pass")

    def test_standing_runs_record_dirty_edits_and_a_changed_revision(self) -> None:
        self.run_over = {"dirty": "2", "launched": "b" * 40, "rel": "ancestor"}
        self.assert_run_closes("1", "fail")
        self.assertIn("2 uncommitted", self.records[0]["evidence"])
        self.assertIn("b" * 40, self.records[0]["evidence"])
        self.assertEqual(self.records[0]["observed_sha"], OID)

    def test_one_run_never_lends_its_verdict_to_another_record(self) -> None:
        other = record("unused", checkout="/other")
        other["request"]["execution_host"] = "otherbox"
        self.records.append(other)
        self.doc["tasks"][0]["fields"]["standing"] = "a unused"
        self.assertEqual(self.close("/run"), 0)
        self.assertEqual(other["verdict"], "not-launched")
        self.setUp()
        other = record("used", checkout="/other")
        other["request"]["execution_host"] = "otherbox"
        self.records.append(other)
        self.doc["tasks"][0]["fields"]["standing"] = "a used"
        with self.assertRaises(cli.Exit):
            self.close("/run")
        self.assertEqual(self.calls, [], "all evidence is checked before any write")

    def test_bg_run_needs_its_own_request_binding(self) -> None:
        for binding in ("a", "other", ""):
            with (self.subTest(binding=binding),
                  mock.patch.object(ex, "read_run", return_value=ex.Refusal("absent", 1)),
                  mock.patch.object(ex, "read_bg_run", return_value=ex.bg_run_facts(bg_text(request=f":{binding}" if binding else ""))),
                  mock.patch.object(ex, "observed_sha_of", return_value=OID)):
                if binding == "a":
                    payloads = closeout.no_pr_payloads(CFG, "w", "t", self.records, ["a"], ["/bg"], "evidence")
                    data = json.loads(payloads["a"])
                    self.assertEqual((data["verdict"], data["remote_checkout"], data["handle"]), ("pass", "/wt", "bg-run:box:/bg"))
                else:
                    self.refuses(1, "matches 0 standing records", closeout.no_pr_payloads,
                                 CFG, "w", "t", self.records, ["a"], ["/bg"], "evidence")

    def test_an_ambiguous_four_is_not_a_host_outage(self) -> None:
        facts = ex.bg_run_facts(bg_text(said="rc=4", request=":a"))
        with (mock.patch.object(ex, "read_run", return_value=ex.Refusal("absent", 1)),
              mock.patch.object(ex, "read_bg_run", return_value=facts),
              mock.patch.object(ex, "observed_sha_of", return_value=OID)):
            self.refuses(1, "a runner may still be live on box", closeout.no_pr_payloads,
                         CFG, "w", "t", self.records, ["a"], ["/bg"], "evidence")

    def test_request_bound_admission_refusal_and_its_retry_need_no_checkout_in_the_payload(self) -> None:
        self.records[0]["request"]["agent_host"] = "testbox"
        facts = ex.bg_run_facts(bg_text(said="rc=1", request=":a", refusal="EXECUTION SLOT REFUSED box: busy"))
        cfg = load_config(CFG.script, {"FLEET_BOXES": "box testbox", "FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with (mock.patch.object(ex, "read_run", return_value=ex.Refusal("absent", 1)) as read,
              mock.patch.object(ex, "read_bg_run", side_effect=[{"dir": "0"}, facts]) as bg_read,
              mock.patch.object(ex, "observed_sha_of", return_value=OID) as head):
            payloads = closeout.no_pr_payloads(cfg, "w", "t", self.records, ["a"], ["/bg"], "evidence")
            data = json.loads(payloads["a"])
            self.assertEqual((data["verdict"], data["log"]), ("not-launched", "testbox:/bg/log"))
            self.assertNotIn("remote_checkout", data)
            self.records[0].update(state="concluded", history=[{"data": data}])
            read.reset_mock()
            bg_read.reset_mock()
            head.reset_mock()
            self.assertEqual(json.loads(closeout.no_pr_payloads(cfg, "w", "t", self.records, ["a"], ["/bg"], "evidence")["a"]), data)
            read.assert_not_called()
            bg_read.assert_not_called()
            head.assert_not_called()

    def test_matching_keeps_each_records_read_refusal_and_exit_code(self) -> None:
        for refusal in (ex.Refusal("checkout is missing", 1), ex.Refusal("execution host did not answer", 4),
                        ex.Refusal("two\nlines", 1)):
            output = io.StringIO()
            with (mock.patch.object(ex, "observed_sha_of", return_value=refusal),
                  contextlib.redirect_stdout(output), self.assertRaises(cli.Exit) as caught):
                closeout.no_pr_payloads(CFG, "w", "t", self.records, ["a"], ["/run"], "evidence")
            self.assertEqual(caught.exception.rc, refusal.rc)
            self.assertIn("record a: " + " ".join(refusal.text.splitlines()), output.getvalue())
            self.assertEqual(len(output.getvalue().splitlines()), 1)

    def test_unreachable_run_reader_stays_exit_four(self) -> None:
        output = io.StringIO()
        with (mock.patch.object(ex, "observed_sha_of", return_value=OID),
              mock.patch.object(ex, "read_run", return_value=ex.Refusal("test-run host unreachable", 4)),
              mock.patch.object(ex, "read_bg_run", return_value=ex.Refusal("bg-run host unreachable", 4)),
              contextlib.redirect_stdout(output), self.assertRaises(cli.Exit) as caught):
            closeout.no_pr_payloads(CFG, "w", "t", self.records, ["a"], ["/run"], "evidence")
        self.assertEqual(caught.exception.rc, 4)
        self.assertIn("record a: bg-run host unreachable", output.getvalue())
        self.assertIn("retry board close when the host answers", output.getvalue())
        self.assertNotIn("give --run", output.getvalue())

    def test_unreachable_test_run_read_stays_exit_four_with_an_ambiguous_bg_run(self) -> None:
        self.records[0]["request"]["agent_host"] = "testbox"
        facts = ex.bg_run_facts(bg_text(request=":a"))
        cfg = load_config(CFG.script, {"FLEET_BOXES": "box testbox", "FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        with (mock.patch.object(ex, "observed_sha_of", return_value=OID),
              mock.patch.object(ex, "read_run", return_value=ex.Refusal("test-run host unreachable", 4)),
              mock.patch.object(ex, "read_bg_run", return_value=facts)):
            self.refuses(4, "test-run host unreachable; FROM-BG-RUN REFUSED: a run directory /bg is on both",
                         closeout.no_pr_payloads, cfg, "w", "t", self.records, ["a"], ["/bg"], "evidence")

    def test_two_bg_run_copies_refuse_even_when_only_one_binds_the_record(self) -> None:
        self.records[0]["request"]["agent_host"] = "testbox"
        cfg = load_config(CFG.script, {"FLEET_BOXES": "box testbox", "FLEET_LOCAL_BOX": "testbox"}, host="testbox")
        facts = [ex.bg_run_facts(bg_text(request=binding)) for binding in ("", ":a")]
        with (mock.patch.object(ex, "observed_sha_of", return_value=OID),
              mock.patch.object(ex, "read_run", return_value=ex.Refusal("absent", 1)),
              mock.patch.object(ex, "read_bg_run", side_effect=facts)):
            refusal = self.refuses(1, "then retry board close", closeout.no_pr_payloads,
                                   cfg, "w", "t", self.records, ["a"], ["/bg"], "evidence")
        self.assertNotIn("give --run", refusal)

    def test_one_match_does_not_hide_an_unreachable_second_record(self) -> None:
        other = record("b", checkout="/other")
        other["request"]["execution_host"] = "otherbox"
        self.records.append(other)

        def observed(_cfg: Any, _record: Any, host: str, _checkout: str) -> str | ex.Refusal:
            return OID if host == "box" else ex.Refusal("second host unreachable", 4)

        output = io.StringIO()
        with (mock.patch.object(ex, "observed_sha_of", side_effect=observed),
              mock.patch.object(ex, "read_run", return_value=run_record(wt="/wt", whead=OID, launched=OID)),
              contextlib.redirect_stdout(output), self.assertRaises(cli.Exit) as caught):
            closeout.no_pr_payloads(CFG, "w", "t", self.records, ["a", "b"], ["/run"], "evidence")
        self.assertEqual(caught.exception.rc, 4)
        self.assertIn("matches 1 standing records", output.getvalue())
        self.assertIn("record b: second host unreachable", output.getvalue())

    def test_standing_none_needs_no_run(self) -> None:
        self.records = []
        self.doc["tasks"][0]["fields"]["standing"] = "none"
        self.assertEqual(self.close(), 0)
        self.assertEqual([c[:2] for c in self.calls], [["board", "log"], ["board", "set"]])

    def test_no_run_to_cite_refuses_naming_the_close_with_cancelled(self) -> None:
        """#1697: an open standing record no run is cited for refuses, before any write, and the
        refusal is this close with --cancelled appended, ready to run once the coordinator decides."""
        with self.assertRaises(cli.Exit) as caught:
            self.close()
        self.assertEqual(caught.exception.rc, 1)
        self.assertIn("standing record(s) a need their own --run: give --run <dir> for each one a batch ran under;"
                      " only if no batch ran under any of them, this concludes every one cancelled:"
                      " fleet-worker.sh board close w t --no-pr --cancelled; nothing closed", self.last_out)
        self.assertEqual(self.calls, [])
        self.assertNotEqual(self.records[0]["state"], "concluded")

    def test_the_refusal_names_every_record_the_retry_would_cancel_and_stays_one_line(self) -> None:
        """The local review: --cancelled reaches every uncited record, so the refusal names each,
        not the first; and an --evidence with a newline keeps the retry on the refusal's one line."""
        for identity, host in (("unused", "otherbox"), ("c", "box"), ("d", "box")):
            other = record(identity, checkout="/" + identity)
            other["request"]["execution_host"] = host
            self.records.append(other)
        self.doc["tasks"][0]["fields"]["standing"] = "a unused c d"
        with self.assertRaises(cli.Exit):
            self.close("/run", extra=("--evidence", "two\nlines"))
        self.assertEqual(len(self.last_out.splitlines()), 1, self.last_out)
        self.assertIn("standing record(s) c d need their own --run: give --run <dir> for each one a batch ran under;"
                      " only if no batch ran under any of them", self.last_out)
        line = self.last_out.split("concludes every one cancelled: ", 1)[1].removesuffix("; nothing closed\n")
        self.assertEqual(shell_words(line), ["fleet-worker.sh", "board", "close", "w", "t", "--no-pr", "--run", "/run",
                                             "--evidence", "two\nlines", "--cancelled"])
        self.assertEqual(self.calls, [])

    def test_one_line_is_one_line_bash_reads_back_word_for_word(self) -> None:
        words = ["a b", "x\ny'z\\", "\x01\u2028ok", "$(touch x)", ""]
        line = closeout.one_line(words)
        self.assertEqual(len(line.splitlines()), 1, line)
        self.assertEqual(shell_words(line), words)

    def test_cancelled_concludes_a_record_with_no_run_to_cite_and_a_rerun_writes_nothing(self) -> None:
        self.assertEqual(self.close(cancelled=True), 0)
        data = self.records[0]
        self.assertEqual((data["state"], data["verdict"], data["observed_sha"], data["remote_checkout"], data["handle"],
                          data["log"]), ("concluded", "cancelled", OID, "/wt", "standing-handback:a", "none: no run record named"))
        self.assertNotIn("hand-back's", data["log"])
        self.assertIn("else cancelled with no run to cite (--cancelled)", data["evidence"])
        self.assertIn("verdict cancelled as board close --cancelled reports it, no run record named", data["evidence"])
        self.assertEqual(self.doc["tasks"][0]["fields"]["state"], "done, no PR")
        self.assertIn("1 standing concluded (1 cancelled: no run cited), 0 already; row set", self.last_out)
        self.calls.clear()
        self.assertEqual(self.close(cancelled=True), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("already closed", self.last_out)

    def test_cancelled_leaves_a_cited_run_and_an_unused_leg_their_own_verdicts(self) -> None:
        for identity, host, checkout in (("unused", "otherbox", "/other"), ("c", "box", "/c")):
            other = record(identity, checkout=checkout)
            other["request"]["execution_host"] = host
            self.records.append(other)
        self.doc["tasks"][0]["fields"]["standing"] = "a unused c"
        self.code = "1"
        self.assertEqual(self.close("/run", cancelled=True), 0)
        self.assertEqual([r["verdict"] for r in self.records], ["fail", "not-launched", "cancelled"])
        self.assertIn("3 standing concluded (1 never used: not-launched) (1 cancelled: no run cited)", self.last_out)

    def test_cancelled_refuses_before_writing_when_the_checkout_cannot_be_read(self) -> None:
        for refusal in (ex.Refusal("OBSERVED-FROM REFUSED: no checkout /wt on box", 1), ex.Refusal("unreachable", 4)):
            self.setUp()
            self.head = refusal
            with self.subTest(rc=refusal.rc), self.assertRaises(cli.Exit) as caught:
                self.close(cancelled=True)
            self.assertEqual(caught.exception.rc, refusal.rc)
            self.assertIn(f"standing record a: {refusal.text}; conclude it by hand, then re-run; nothing closed", self.last_out)
            self.assertEqual(self.calls, [])

    def test_partial_close_resumes_and_finished_close_writes_nothing(self) -> None:
        self.stop = "log"
        with self.assertRaises(cli.Exit):
            self.close("/run")
        self.assertEqual(self.records[0]["state"], "concluded")
        self.stop = ""
        self.calls.clear()
        self.assertEqual(self.close("/run"), 0)
        self.assertEqual([c[:2] for c in self.calls], [["board", "log"], ["board", "set"]])
        self.calls.clear()
        self.assertEqual(self.close("/run"), 0)
        self.assertEqual(self.calls, [])

    def test_ambiguous_or_unmatched_run_refuses_before_writing(self) -> None:
        for checkout in ("/wt", "/elsewhere"):
            self.setUp()
            other = record("b", checkout=checkout)
            other["request"]["execution_host"] = "box"
            self.records.append(other)
            self.doc["tasks"][0]["fields"]["standing"] = "b" if checkout != "/wt" else "a b"
            if checkout != "/wt":
                self.records = [other]
            with self.assertRaises(cli.Exit):
                self.close("/run")
            self.assertEqual(self.calls, [])


class TheMerge(Refusing):
    def read(self, answer: Any, fields: dict[str, str] | None = None) -> tuple[str, str]:
        with mock.patch.object(closeout, "gh_json", return_value=answer) as asked:
            try:
                return closeout.merge_of(CFG, "w", "t", "o/r", "7", fields or {})
            finally:
                args = asked.call_args.args[1]
                self.assertEqual(args[:-1], ["pr", "view", "7", "--repo", "o/r", "--json"])
                self.assertLessEqual({"state", "mergeCommit", "mergedAt", "headRefName"}, set(args[-1].split(",")),
                                     "gh gives only the fields it is asked for")

    def test_the_sha_and_the_time_are_githubs(self) -> None:
        merged = {"state": "MERGED", "mergeCommit": {"oid": OID}, "headRefName": "b"}
        self.assertEqual(self.read({**merged, "mergedAt": MERGED_AT}, {"branch": "b"}), (OID, MERGED_AT))
        self.assertEqual(self.read({**merged, "mergedAt": None}), (OID, ""), "a time GitHub does not give refuses no close")

    def test_split_task_remedy_quotes_the_exact_command(self) -> None:
        self.refuses(1, "fleet-worker.sh board set w t 'branch=split;$x'", self.read,
                     {"state": "MERGED", "mergeCommit": {"oid": OID}, "headRefName": "split;$x"}, {"branch": "b"})
        self.assertEqual(self.read({"state": "MERGED", "mergeCommit": {"oid": OID}, "headRefName": "split;$x"},
                                  {"branch": "split;$x"}), (OID, ""))

    def test_each_refusal(self) -> None:
        self.refuses(4, "could not be read", self.read, "gh exit 1")
        self.refuses(1, "is OPEN, not merged", self.read, {"state": "OPEN"})
        self.refuses(1, "is None, not merged", self.read, [])
        self.refuses(1, "the row's branch b", self.read, {"state": "MERGED", "mergeCommit": {"oid": OID}, "headRefName": "x"}, {"branch": "b"})
        for merge in (None, {}, {"oid": "abc"}, {"oid": 7}, "x"):
            self.refuses(1, "names no merge commit", self.read, {"state": "MERGED", "mergeCommit": merge})


class TheFlags(unittest.TestCase):
    def test_the_flags(self) -> None:
        self.assertEqual(closeout.parsed(["w", "t"]), ("w", "t", {}))
        self.assertEqual(closeout.parsed(["w", "t", "--pr", "7", "--agent", "a", "--evidence", "e f"]),
                         ("w", "t", {"pr": "7", "agent": "a", "evidence": "e f"}))

    def test_no_pr_flags_are_explicit_and_runs_repeat(self) -> None:
        self.assertEqual(closeout.parsed(["w", "t", "--no-pr", "--run", "/a", "--run", "/b"]),
                         ("w", "t", {"no-pr": "true", "runs": '["/a", "/b"]'}))
        self.assertEqual(closeout.parsed(["w", "t", "--no-pr", "--cancelled"]), ("w", "t", {"no-pr": "true", "cancelled": "true"}))
        for args in (["--no-pr", "--pr", "7"], ["--run", "/a"], ["--no-pr", "--run", "relative"], ["--cancelled"],
                     ["--pr", "7", "--cancelled"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises((cli.Exit, SystemExit)):
                    closeout.parsed(["w", "t", *args])

    def test_run_flag_trims_trailing_whitespace_only(self) -> None:
        self.assertEqual(closeout.parsed(["w", "t", "--no-pr", "--run", "/a  ", "--run", "/dir with spaces\t \r\n"]),
                         ("w", "t", {"no-pr": "true", "runs": '["/a", "/dir with spaces"]'}))
        for args in (["--no-pr", "--run", " /a"], ["--no-pr", "--run", "relative  "]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises((cli.Exit, SystemExit)):
                    closeout.parsed(["w", "t", *args])

    def test_a_usage_error(self) -> None:
        for args in ([], ["w"], ["w", "--pr"], ["w", "t", "--pr"], ["w", "t", "--pr", "x"], ["w", "t", "--pr", "0"],
                     ["w", "t", "--sha", "abc"], ["w", "t", "--agent", " "], ["w", "t", "extra"]):
            with self.subTest(args=args), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises((cli.Exit, SystemExit)):
                    closeout.parsed(args)


class NeverRan(unittest.TestCase):
    """#1109: a conclusion's output, the registry's record, says whether the leg ever ran."""

    def test_only_a_not_launched_record_reads_as_never_run(self) -> None:
        self.assertTrue(closeout.never_ran('{\n  "request_id": "l",\n  "verdict": "not-launched"\n}'))
        for out in ('{"verdict": "pass"}', '{"request_id": "l"}', '["not-launched"]', "", "EXECUTION REFUSED: not-launched",
                    'NOTE\n{"verdict": "not-launched"}'):
            self.assertFalse(closeout.never_ran(out), out)


WT = [("box", "/wt")]
MERGED_AT = "2026-11-24T12:00:00Z"


class WorktreeClose(unittest.TestCase):
    """#1310: merged ``board close`` removes the row's placements (far-side worktrees, ludics#1558) through
    ``farside-close --task``; any refusal becomes a NOTE and never fails the close; ``--no-pr`` and
    unmerged closes remove nothing."""

    def run_merged(
        self,
        placed: list[tuple[str, str]] | None,
        farside_result: tuple[int, str, str] = (0, "FARSIDE REMOVED box:/wt (t): ok\nFARSIDE CLOSE w: 1 removed", ""),
        *,
        extra_fields: dict[str, str] | None = None,
        status_results: list[tuple[int, str, str]] | None = None,
        close_result: tuple[int, str, str] = (0, "DONE box/w1", ""),
        merged_at: str = MERGED_AT,
        args: tuple[str, ...] = (),
    ) -> tuple[int, str, list[list[str]]]:
        fields: dict[str, str] = {"repository": "o/r", "pr": "7", "standing": "none", "transport": "subagent"}
        if extra_fields is not None:
            for k, v in extra_fields.items():
                if v == "":
                    fields.pop(k, None)
                else:
                    fields[k] = v
        row: dict[str, Any] = {"task": "t", "fields": fields}
        if placed is not None:
            row["placements"] = [{"box": box, "path": path} for box, path in placed]
        doc: dict[str, Any] = {"tasks": [row], "log": []}
        calls: list[list[str]] = []
        statuses = list(status_results or [(0, "EXITED(0) box/w1 codex", "")])

        def fake_both(_cfg: Any, args: list[str]) -> tuple[int, str, str]:
            calls.append(args)
            if args[:1] == ["status"]:
                return statuses.pop(0) if len(statuses) > 1 else statuses[0]
            if args[:1] == ["close"]:
                return close_result
            if args[:1] == ["farside-close"]:
                return farside_result
            return 0, "ok", ""

        out = io.StringIO()
        with (mock.patch.object(closeout, "board_document", return_value=doc),
              mock.patch.object(closeout, "merge_of", return_value=(OID, merged_at)),
              mock.patch.object(closeout, "listing", return_value=Done(0, "[]")),
              mock.patch.object(closeout, "stepped_both", side_effect=fake_both),
              contextlib.redirect_stdout(out)):
            rc = closeout.cmd_close(CFG, ["w", "t", *args])
        return rc, out.getvalue(), calls

    def test_the_row_gets_the_merge_time_and_a_close_run_again_writes_nothing(self) -> None:
        """ludics#2120: in the one set that closes the row, so no reader sees a merged row without it."""
        def sets(calls: list[list[str]]) -> list[list[str]]:
            return [call[4:] for call in calls if call[:2] == ["board", "set"]]

        closed = {"state": f"merged #7 at {OID[:12]}", "merge": OID}
        self.assertEqual(sets(self.run_merged(None)[2]),
                         [[f"state={closed['state']}", f"merge={OID}", f"merged_at={MERGED_AT}"]])
        self.assertEqual(sets(self.run_merged(None, extra_fields={**closed, "merged_at": MERGED_AT})[2]), [])
        self.assertEqual(sets(self.run_merged(None, extra_fields=closed)[2]), [[f"merged_at={MERGED_AT}"]],
                         "a row closed before the field gets it from a close run again")
        self.assertEqual(sets(self.run_merged(None, extra_fields=closed, merged_at="")[2]), [], "no time, no empty field")
        self.assertEqual(sets(self.run_merged(None, extra_fields={**closed, "merged_at": MERGED_AT}, args=("--pr", "9"))[2]),
                         [[f"state=merged #9 at {OID[:12]}", "pr=9", f"merged_at={MERGED_AT}"]],
                         "another PR merged in the same second: the store keeps the time only when the set names it")

    def test_merged_close_with_farside_runs_farside_close_and_reports_cleared(self) -> None:
        rc, said, calls = self.run_merged(WT)
        self.assertEqual(rc, 0)
        self.assertEqual(calls[-1], ["farside-close", "w", "--task", "t"])
        self.assertIn("; worktrees: 1 removed", said)
        self.assertNotIn("NOTE", said)

    def test_kept_unreachable_or_refused_farside_close_is_a_note_never_a_failed_close(self) -> None:
        cases = [
            (3, "FARSIDE KEPT box:/wt (t): outstanding reservation: r1\nFARSIDE CLOSE w: 1 kept", "",
             "NOTE farside-close w --task t (1 kept): FARSIDE KEPT box:/wt (t): outstanding reservation: r1"),
            (3, "FARSIDE REMOVED box:/a (t): ok\nFARSIDE KEPT box:/b (t): ignored data that --regenerable does not name: x.log\nFARSIDE CLOSE w: 1 kept, 1 removed", "",
             "NOTE farside-close w --task t (1 kept, 1 removed): FARSIDE KEPT box:/b (t): ignored data that --regenerable does not name: x.log"),
            (4, "FARSIDE UNREACHABLE box:/wt (t): box did not answer\nFARSIDE CLOSE w: 1 unreachable", "",
             "NOTE farside-close w --task t (1 unreachable): FARSIDE UNREACHABLE box:/wt (t): box did not answer"),
            (6, "FARSIDE CLOSE REFUSED w: coordinator lease held by other", "",
             "NOTE farside-close w --task t (exit 6: FARSIDE CLOSE REFUSED w: coordinator lease held by other)"),
            (1, "", "FARSIDE CLOSE REFUSED w: the registry could not be read; nothing removed",
             "NOTE farside-close w --task t (exit 1: FARSIDE CLOSE REFUSED w: the registry could not be read; nothing removed)"),
            (1, "", "", "NOTE farside-close w --task t (exit 1)"),
        ]
        for far_rc, far_out, far_err, expected in cases:
            with self.subTest(rc=far_rc, out=far_out, err=far_err):
                rc, said, _ = self.run_merged(WT, (far_rc, far_out, far_err))
                self.assertEqual(rc, 0)
                self.assertIn(expected, said)

    def test_cli_row_closes_idle_worker_and_requires_exited_status_for_explicit_or_absent_transport(self) -> None:
        for label, extra in (
            ("explicit-cli", {"transport": "cli", "agent_host": "box", "worker": "w1"}),
            ("absent-transport", {"transport": "", "agent_host": "box", "worker": "w1"}),
        ):
            with self.subTest(label=label):
                # Already exited (Codex/Gemini/closed Claude) -> proceeds straight to farside-close.
                rc, said, calls = self.run_merged(WT, extra_fields=extra, status_results=[(0, "EXITED(0) box/w1 codex", "")])
                self.assertEqual(rc, 0)
                self.assertEqual(calls[-2:], [["status", "box", "w1"], ["farside-close", "w", "--task", "t"]])
                self.assertIn("; worktrees: 1 removed", said)
                # IDLE Claude worker -> closes input, re-reads EXITED(0), then removes worktree.
                rc, said, calls = self.run_merged(
                    WT, extra_fields=extra,
                    status_results=[(0, "IDLE box/w1 claude", ""), (0, "EXITED(0) box/w1 claude", "")],
                )
                self.assertEqual(rc, 0)
                self.assertEqual(calls[-4:], [
                    ["status", "box", "w1"], ["close", "box", "w1"],
                    ["status", "box", "w1"], ["farside-close", "w", "--task", "t"],
                ])
                self.assertIn("; worktrees: 1 removed", said)
                # IDLE whose close refuses -> stays IDLE -> NOTE naming close refusal, no farside-close.
                rc, said, calls = self.run_merged(
                    WT, extra_fields=extra,
                    status_results=[(0, "IDLE box/w1 claude", ""), (0, "IDLE box/w1 claude", "")],
                    close_result=(1, "CLOSE REFUSED box/w1: background tasks", ""),
                )
                self.assertEqual(rc, 0)
                self.assertFalse(any(c[:1] == ["farside-close"] for c in calls), calls)
                self.assertIn("not exited (IDLE; close: CLOSE REFUSED box/w1: background tasks)", said)
                for status_result, expected in (
                    ((0, "RUNNING box/w1 codex", ""), "not exited (RUNNING)"),
                    ((0, "ORPHANED box/w1 claude", ""), "not exited (ORPHANED)"),
                    ((0, "VANISHED box/w1 codex", ""), "not exited (VANISHED)"),
                    ((3, "UNKNOWN box/w1: never launched here", ""), "not exited (UNKNOWN box/w1: never launched here)"),
                    ((4, "STATUS UNREACHABLE box/w1", ""), "not exited (STATUS UNREACHABLE box/w1)"),
                ):
                    with self.subTest(status=status_result):
                        rc, said, calls = self.run_merged(WT, extra_fields=extra, status_results=[status_result])
                        self.assertEqual(rc, 0)
                        self.assertFalse(any(c[:1] in (["close"], ["farside-close"]) for c in calls), calls)
                        self.assertIn(expected, said)
                        self.assertIn("farside-close w --task t", said)
        for missing in ({"transport": "cli", "worker": "w1"}, {"transport": ""}):
            with self.subTest(missing=missing):
                rc, said, calls = self.run_merged(WT, extra_fields=missing)
                self.assertEqual(rc, 0)
                self.assertFalse(any(c[:1] == ["farside-close"] for c in calls), calls)
                self.assertIn("CLI worker identity missing", said)

    def test_no_placements_or_an_old_none_never_calls_farside_close(self) -> None:
        none: list[tuple[str, str]] = []
        cases: list[tuple[list[tuple[str, str]] | None, dict[str, str]]] = [
            (None, {}), (none, {}), (None, {"farside": "none"}), (none, {"farside": "  none "}), (None, {"farside": " "})]
        for placed, extra in cases:
            with self.subTest(placed=placed, extra=extra):
                rc, said, calls = self.run_merged(placed, extra_fields=extra)
                self.assertEqual(rc, 0)
                self.assertFalse(any(c[:1] == ["farside-close"] for c in calls), calls)
                self.assertNotIn("worktrees", said)

    def test_an_unconverted_row_notes_its_repair_and_closes_no_worker_for_it(self) -> None:
        """ludics#1558: a row from before the placements (an old ``farside`` text) would keep everything in
        farside-close, so its merged close NOTEs the repair and runs neither status, close nor farside-close,
        an IDLE CLI worker included; the close itself still lands."""
        cli_row = {"transport": "cli", "agent_host": "box", "worker": "w1", "farside": "box:/h/a b box:/h/c"}
        for placed in (None, WT):
            with self.subTest(placed=placed):
                rc, said, calls = self.run_merged(placed, extra_fields=cli_row, status_results=[(0, "IDLE box/w1 claude", "")])
                self.assertEqual(rc, 0)
                self.assertFalse(any(c[:1] in (["status"], ["close"], ["farside-close"]) for c in calls), calls)
                self.assertIn("; NOTE far-side worktrees in a farside field from before ludics#1558", said)
                self.assertIn("board set w t 'replace_placements=[...]'", said)
                # The removal after the repair goes back through board close, so the CLI exit gate still stands.
                self.assertIn("then run board close w t", said)
                self.assertTrue(any(c[:2] == ["board", "set"] for c in calls), "the row is still set merged")
        # The re-run after the repair: the row converted, the exit gate runs before farside-close.
        rc, said, calls = self.run_merged(WT, extra_fields={**cli_row, "farside": ""},
                                          status_results=[(0, "IDLE box/w1 claude", ""), (0, "IDLE box/w1 claude", "")])
        self.assertEqual(rc, 0)
        self.assertEqual(calls[-3:], [["status", "box", "w1"], ["close", "box", "w1"], ["status", "box", "w1"]])
        self.assertIn("not exited (IDLE)", said)

    def test_no_pr_close_with_farside_removes_nothing_and_keeps_note(self) -> None:
        doc: dict[str, Any] = {"tasks": [{"task": "t", "fields": {
            "repository": "o/r", "standing": "none", "transport": "subagent"}, "placements": [{"box": "box", "path": "/wt"}]}], "log": []}
        calls: list[list[str]] = []

        def fake_both(_c: Any, args: list[str]) -> tuple[int, str, str]:
            calls.append(args)
            return 0, "ok", ""

        out = io.StringIO()
        with (mock.patch.object(closeout, "board_document", return_value=doc),
              mock.patch.object(closeout, "listing", return_value=Done(0, "[]")),
              mock.patch.object(closeout, "stepped_both", side_effect=fake_both),
              contextlib.redirect_stdout(out)):
            rc = closeout.cmd_close(CFG, ["w", "t", "--no-pr"])
        self.assertEqual(rc, 0)
        self.assertFalse(any(c[:1] == ["farside-close"] for c in calls), calls)
        self.assertIn("NOTE 1 far-side worktree(s): farside-close w --task t", out.getvalue())

    def test_unmerged_pr_refuses_before_writing_or_calling_farside_close(self) -> None:
        doc: dict[str, Any] = {"tasks": [{"task": "t", "fields": {
            "repository": "o/r", "pr": "7", "standing": "none", "transport": "subagent"},
            "placements": [{"box": "box", "path": "/wt"}]}], "log": []}
        calls: list[list[str]] = []

        def fake_both(_c: Any, args: list[str]) -> tuple[int, str, str]:
            calls.append(args)
            return 0, "ok", ""

        out = io.StringIO()
        with (mock.patch.object(closeout, "board_document", return_value=doc),
              mock.patch.object(closeout, "gh_json", return_value={"state": "OPEN"}),
              mock.patch.object(closeout, "stepped_both", side_effect=fake_both),
              contextlib.redirect_stdout(out), self.assertRaises(cli.Exit) as caught):
            closeout.cmd_close(CFG, ["w", "t"])
        self.assertEqual(caught.exception.rc, 1)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

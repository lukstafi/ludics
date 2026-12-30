"""ludics.fleetworker.tiprun: the readers behind ``execution tip-run`` (the shell suite's "execution
tip-run" section drives the verb end to end, far side included)."""

import contextlib
import dataclasses
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli, proc
from ludics.fleetworker import batchlog, farside, gate, lease, leg, tiprun
from ludics.fleetworker.config import load_config
from ludics.fleetworker.farargs import NAMED_ARGS
from ludics.fleetworker.tiprun import (concluded_line, far_facts, loop_backend, next_id, parse, parse_wait, request_problem,
                                       started_run, yielding_to)
from ludics.fleetworker.transport import UNREACHABLE, Done, bg_run_source
from ludics.tests.fake import git_warning_once
from ludics.tests.farwords import sent, words
from ludics.tests.wave_harness import captured, wave_data

SHA = "a" * 40
# The repository's own fleet-worker.sh, so --wait finds the bg-run.sh beside it.
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "issue-wave", "scripts", "fleet-worker.sh")


def request(**fields: object) -> dict[str, Any]:
    base: dict[str, Any] = {"request_id": "w-gpu-rog-1", "execution_host": "rog-nv-linux", "repository": "o/r",
                            "kind": "correctness", "transport": "coordinator", "requested_revision": SHA}
    base.update(fields)
    return base


def outstanding(request_id: str, state: str = "launching", host: str = "rog-nv-linux", **req: object) -> dict[str, Any]:
    return {"request_id": request_id, "state": state, "request": {"execution_host": host, **req}}


class Parse(unittest.TestCase):
    def refused(self, args: list[str]) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
            parse(args)
        self.assertEqual(caught.exception.rc, 2)
        return caught.exception.message

    def test_the_whole_command_line(self) -> None:
        got = parse(["/p.json", "--checkout", "/co", "--runs", "/r", "--cpu", "--", "tools/test-run.sh", "run", "--cpu"])
        self.assertEqual((got.payload, got.checkout, got.runs, got.cpu), ("/p.json", "/co", "/r", True))
        self.assertEqual(got.command, ["tools/test-run.sh", "run", "--cpu"], "words after -- are the command's, flags included")

    def test_defaults_a_gpu_run_under_the_default_runs_parent(self) -> None:
        got = parse(["/p.json", "--checkout", "/co", "--", "true"])
        self.assertEqual((got.runs, got.cpu), ("", False))

    def test_refusals(self) -> None:
        self.assertIn("--checkout must be absolute", self.refused(["/p.json", "--checkout", "co", "--", "true"]))
        self.assertIn("--runs must be absolute", self.refused(["/p.json", "--checkout", "/co", "--runs", "r", "--", "true"]))
        self.assertIn("a command to run is required", self.refused(["/p.json", "--checkout", "/co", "--"]))
        for args in (["/p.json", "--", "true"], ["--checkout", "/co", "--", "true"], ["/p.json", "--checkout", "/co", "true"],
                     ["/p.json", "--checkout", "/co", "--oops", "--", "true"], ["/p.json", "/q.json", "--checkout", "/co", "--", "true"]):
            self.assertIn("execution tip-run <json-file> [--tip <branch>] [--base <branch>] --checkout <dir>", self.refused(args), args)


class ParseTipAndWait(unittest.TestCase):
    def refused(self, call: Any, args: list[str]) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(cli.Exit) as caught:
            call(args)
        self.assertEqual(caught.exception.rc, 2)
        return caught.exception.message

    def test_tip_names_the_branch(self) -> None:
        self.assertEqual(parse(["/p.json", "--tip", "main", "--checkout", "/co", "--", "true"]).tip, "main")
        self.assertEqual(parse(["/p.json", "--checkout", "/co", "--", "true"]).tip, "")
        for args in (["/p.json", "--tip", "--checkout", "/co", "--", "true"], ["/p.json", "--checkout", "/co", "--tip"]):
            self.assertIn("expected a branch for --tip", self.refused(parse, args), args)

    def test_base_names_the_branch_and_the_base_is_a_branch_name(self) -> None:
        got = parse(["/p.json", "--base", "dev", "--tip", "main", "--checkout", "/co", "--", "true"])
        self.assertEqual((got.base, got.tip), ("dev", "main"))
        self.assertEqual(parse(["/p.json", "--checkout", "/co", "--", "true"]).base, "")
        self.assertIn("expected a branch for --base", self.refused(parse, ["/p.json", "--base", "--checkout", "/co", "--", "true"]))
        # THE BASE: --tip names the base too when --base does not, so either must be a branch name.
        for flag in ("--base", "--tip"):
            for bad in ("a..b", "HEAD", "a b"):
                with self.subTest(flag=flag, bad=bad):
                    self.assertIn(f"{flag} names the base, so it must be a branch name of origin",
                                  self.refused(parse, ["/p.json", flag, bad, "--checkout", "/co", "--", "true"]))

    def test_id_prefix_names_the_ids_leading_part(self) -> None:
        self.assertEqual(parse(["/p.json", "--id-prefix", "w-gpu-rog", "--checkout", "/co", "--", "true"]).id_prefix, "w-gpu-rog")
        self.assertEqual(parse(["/p.json", "--checkout", "/co", "--", "true"]).id_prefix, "")
        for args in (["/p.json", "--id-prefix", "--checkout", "/co", "--", "true"], ["/p.json", "--checkout", "/co", "--id-prefix"],
                     ["/p.json", "--id-prefix", "", "--checkout", "/co", "--", "true"],
                     ["/p.json", "--id-prefix", "w gpu", "--checkout", "/co", "--", "true"],
                     ["/p.json", "--id-prefix", "-w", "--checkout", "/co", "--", "true"]):
            self.assertIn("--id-prefix takes a request id's leading part", self.refused(parse, args), args)

    def test_wait_takes_the_id_and_a_bound(self) -> None:
        self.assertEqual(parse_wait(["--wait", "w-gpu-rog-1"]), tiprun.WaitArgs("w-gpu-rog-1", tiprun.WITHIN))
        self.assertEqual(parse_wait(["--wait", "w-gpu-rog-1", "--within", "0"]), tiprun.WaitArgs("w-gpu-rog-1", 0))
        self.assertEqual(parse_wait(["--wait", "w-gpu-rog-1", "--tip", "main", "--within", "9"]), tiprun.WaitArgs("w-gpu-rog-1", 9, "main"))
        self.assertLess(tiprun.WITHIN, 600, "one --wait fits a foreground tool call")
        for args in (["--wait"], ["--wait", "--within", "5"], ["--wait", "x", "--within"], ["--wait", "x", "--within", "-1"],
                     ["--wait", "x", "--within", "5s"], ["--wait", "x", "y"], ["--wait", "x", "--within", "5", "--cpu"],
                     ["--wait", "x", "--tip"], ["--wait", "x", "--tip", "--within"]):
            self.refused(parse_wait, args)


class RequestShape(unittest.TestCase):
    def test_a_loop_request_passes(self) -> None:
        self.assertIsNone(request_problem(request()))
        self.assertIsNone(request_problem(request(integration=True)), "the cc loop's request is a loop request too")
        self.assertIsNone(request_problem(request(triage_reason="rerun of a red")), "a triage-owner run is one too")

    def test_what_a_loop_run_is_not(self) -> None:
        cases: list[tuple[Any, str]] = [
            ([], "not a JSON object"),
            (request(kind="measurement"), "kind must be correctness"),
            (request(transport="subagent"), "transport must be coordinator"),
            (request(standing=True), "never standing"),
            (request(requested_revision=SHA[:12]), "exactly one full 40-hex"),
            (request(requested_revision=f"{SHA} plus working diff"), "exactly one full 40-hex"),
            (request(requested_revision="origin/main"), "exactly one full 40-hex"),
            (request(requested_revision=SHA.upper()), "exactly one full 40-hex"),
            (request(execution_host=""), "execution_host must be a nonempty string"),
            (request(request_id=None), "request_id must be a nonempty string"),
        ]
        for value, want in cases:
            problem = request_problem(value)
            self.assertIsNotNone(problem, value)
            self.assertIn(want, problem or "", value)


    def test_tip_reads_the_revision_so_the_payload_names_none(self) -> None:
        bare = request()
        del bare["requested_revision"]
        self.assertIsNone(request_problem(bare, tip=True))
        self.assertIn("names no requested_revision", request_problem(request(), tip=True) or "")
        self.assertIn("names no requested_revision", request_problem(request(requested_revision=None), tip=True) or "")
        self.assertIn("transport must be coordinator", request_problem({**bare, "transport": "cli"}, tip=True) or "",
                      "the rest of the shape is checked as without --tip")
        self.assertIn("or --tip <branch>", request_problem(bare) or "", "without --tip a revision is required")

    def test_id_prefix_allocates_the_id_so_the_payload_names_none(self) -> None:
        bare = request()
        del bare["request_id"]
        self.assertIsNone(request_problem(bare, allocate=True))
        self.assertIn("names no request_id", request_problem(request(), allocate=True) or "")
        self.assertIn("names no request_id", request_problem(request(request_id=None), allocate=True) or "")
        self.assertIn("request_id must be a nonempty string", request_problem(bare) or "", "without --id-prefix an id is required")

    def test_a_gpu_loop_purpose_names_its_backend(self) -> None:
        self.assertEqual(loop_backend(request(purpose="GPU integration loop, cuda: tip of main")), "cuda")
        self.assertEqual(loop_backend(request(purpose="GPU integration loop, hip: rerun")), "hip")
        for purpose in ("o/r integration, GPU integration loop, cuda: x", "cc integration loop", None, 7):
            self.assertEqual(loop_backend(request(purpose=purpose)), "", purpose)
            self.assertIsNone(request_problem(request(purpose=purpose)), purpose)
        for purpose in ("GPU integration loop: cuda", "GPU integration loop, cuda tip", "GPU integration loop,cuda:",
                        "GPU integration loop, : x", "GPU integration loops, cuda: x"):
            self.assertIn("names its backend, as 'GPU integration loop, <backend>: ...'", request_problem(request(purpose=purpose)) or "", purpose)


class NextId(unittest.TestCase):
    """--id-prefix (ludics-lite#714): one past the highest number the registry holds under the prefix."""

    def ids(self, *ids: str) -> list[dict[str, Any]]:
        return [outstanding(i, "concluded") for i in ids]

    def test_the_first_is_one(self) -> None:
        self.assertEqual(next_id([], "w-gpu-rog"), "w-gpu-rog-1")
        self.assertEqual(next_id(self.ids("w-gpu-tuf-4", "w-gpu-rog-nv-2", "w-gpu-rog-x", "w-gpu-rog-", "xw-gpu-rog-5"), "w-gpu-rog"),
                         "w-gpu-rog-1", "only <prefix>-<digits> counts")

    def test_one_past_the_highest_held_never_a_gap(self) -> None:
        self.assertEqual(next_id(self.ids("w-gpu-rog-1", "w-gpu-rog-3"), "w-gpu-rog"), "w-gpu-rog-4")
        self.assertEqual(next_id(self.ids("w-gpu-rog-10", "w-gpu-rog-9"), "w-gpu-rog"), "w-gpu-rog-11", "numbers, not strings")
        self.assertEqual(next_id(self.ids("w-gpu-rog-007"), "w-gpu-rog"), "w-gpu-rog-8")

    def test_an_id_held_by_another_case_is_held(self) -> None:
        self.assertEqual(next_id(self.ids("W-GPU-ROG-2"), "w-gpu-rog"), "w-gpu-rog-3")

    def test_the_prefix_is_literal(self) -> None:
        self.assertEqual(next_id(self.ids("w.gpu.rog-5", "wxgpu-rog-6"), "w.gpu.rog"), "w.gpu.rog-6")


class Coverage(unittest.TestCase):
    """THE COVERAGE (ludics#941), over a wave whose file names a loop for each of three backends."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.cfg = load_config(SCRIPT, {"HOME": self.dir})

    def loop(self, backend: str, box: str) -> dict[str, Any]:
        return {"box": box, "purpose": f"GPU integration loop, {backend}: tip", "checkout": "/c", "tip": "main", "command": ["x"]}

    def ran(self, backend: str, n: int, minute: int, box: str = "rog", verdict: str = "pass", **more: Any) -> dict[str, Any]:
        req = request(wave="wv", repository="O/staging", execution_host=box)
        return {"request_id": f"wv-{backend}-{n}", "request": req, "state": "concluded", "verdict": verdict, "observed_sha": SHA,
                "created_at": f"2026-12-25T10:{minute:02}:00+00:00", "pinned_backend": backend, "full_loop": True, **more}

    def coverage(self, records: list[dict[str, Any]] | None, loops: dict[str, Any] | None = None,
                 merged: list[str] | str = ["2026-12-25T10:00:30Z"]) -> tuple[int, list[str]]:
        path = os.path.join(self.dir, "wave.json")
        cc = {**self.loop("cc", "tuf"), "purpose": "cc integration loop", "cpu": True, "integration": True}
        loops = {"a": self.loop("cuda", "rog"), "b": self.loop("metal", "studio"), "c": self.loop("multidev_cc", "minix")} if loops is None else loops
        Path(path).write_text(json.dumps(wave_data(self.dir, loops={"cc": cc, **loops})))
        listed = Done(1, "") if records is None else Done(0, json.dumps(records))
        with mock.patch("ludics.fleetworker.gate.listing", return_value=listed), \
                mock.patch.object(gate, "github", return_value=merged) as asked:
            rc, out, _ = captured(tiprun.cmd_tip_run, self.cfg, ["--coverage", path])
        self.asked = [call.args[0] for call in asked.call_args_list]
        return rc, out.splitlines()

    def overdue(self, records: list[dict[str, Any]]) -> dict[str, str]:
        rows = [line.split() for line in self.coverage(records)[1]]
        return {row[2]: row[3] for row in rows if row[3].startswith("overdue=")}

    def test_each_backend_and_box_has_its_newest_run_and_the_others_since(self) -> None:
        records = [self.ran("metal", 1, 5, "studio", "fail"), self.ran("cuda", 2, 9), self.ran("cuda", 1, 1),
                   self.ran("cuda", 3, 7, "far"), self.ran("hip", 1, 6, "tuf")]
        facts = f"sha={SHA} reserved=2026-12-25T10"
        self.assertEqual(self.coverage(records), (0, [
            f"TIP-RUN COVERAGE cuda overdue=no newest=wv-cuda-2 verdict=pass {facts}:09:00+00:00 since=metal:0,multidev_cc:0,hip:0",
            f"TIP-RUN COVERAGE cuda box=rog newest=wv-cuda-2 verdict=pass {facts}:09:00+00:00 since=metal:0,multidev_cc:0,hip:0",
            f"TIP-RUN COVERAGE cuda box=far newest=wv-cuda-3 verdict=pass {facts}:07:00+00:00 since=metal:0,multidev_cc:0,hip:0",
            f"TIP-RUN COVERAGE metal overdue=yes newest=wv-metal-1 verdict=fail {facts}:05:00+00:00 since=cuda:2,multidev_cc:0,hip:1",
            f"TIP-RUN COVERAGE metal box=studio newest=wv-metal-1 verdict=fail {facts}:05:00+00:00 since=cuda:2,multidev_cc:0,hip:1",
            "TIP-RUN COVERAGE multidev_cc overdue=yes newest=- verdict=- sha=- reserved=- since=cuda:3,metal:1,hip:1",
            "TIP-RUN COVERAGE multidev_cc box=minix newest=- verdict=- sha=- reserved=- since=cuda:3,metal:1,hip:1",
            f"TIP-RUN COVERAGE hip overdue=yes newest=wv-hip-1 verdict=pass {facts}:06:00+00:00 since=cuda:2,metal:0,multidev_cc:0",
            f"TIP-RUN COVERAGE hip box=tuf newest=wv-hip-1 verdict=pass {facts}:06:00+00:00 since=cuda:2,metal:0,multidev_cc:0"]))

    def test_overdue_is_two_runs_of_one_other_backend_never_two_across_them(self) -> None:
        one_each = [self.ran("cuda", 1, 2), self.ran("metal", 1, 3)]
        self.assertEqual(self.overdue(one_each), {"cuda": "overdue=no", "metal": "overdue=no", "multidev_cc": "overdue=no"})
        self.assertEqual(self.overdue([*one_each, self.ran("cuda", 2, 4)])["multidev_cc"], "overdue=yes")

    def test_a_loops_own_overdue_after_is_its_backends_bound_alone(self) -> None:
        # A long run's backend: the others' runs start while its own is running.
        slow, own = {**self.loop("multidev_cc", "minix"), "overdue_after": 3}, self.ran("multidev_cc", 1, 1, "minix")
        loops = {"a": self.loop("cuda", "rog"), "b": self.loop("metal", "studio"), "c": slow}
        def rows(loops: dict[str, Any], runs: int) -> dict[str, tuple[str, str]]:
            lines = self.coverage([own, *(self.ran("cuda", n, 1 + n) for n in range(1, runs + 1))], loops)[1]
            return {row[2]: (row[3], row[-1]) for row in map(str.split, lines) if row[3].startswith("overdue=")}
        self.assertEqual(rows(loops, 2)["multidev_cc"], ("overdue=no", "overdue_after=3"))
        self.assertEqual(rows(loops, 2)["metal"], ("overdue=yes", "since=cuda:2,multidev_cc:1"), "the default stands, unsaid")
        self.assertEqual(rows(loops, 3)["multidev_cc"], ("overdue=yes", "overdue_after=3"))
        for both in ({**loops, "d": self.loop("multidev_cc", "tuf")}, {"d": self.loop("multidev_cc", "tuf"), **loops}):
            self.assertEqual(rows(both, 2)["multidev_cc"][0], "overdue=yes", "of two loops of one backend, the sooner, in either order")

    def test_a_backend_never_covered_counts_from_the_waves_first_merge(self) -> None:
        before, after, second = self.ran("cuda", 1, 2), self.ran("cuda", 2, 6), self.ran("cuda", 3, 9)
        def metal(records: list[dict[str, Any]], merged: list[str]) -> str:
            row = next(line for line in self.coverage(records, merged=merged)[1] if line.startswith("TIP-RUN COVERAGE metal overdue="))
            return f"{row.split()[3]} {row.split()[-1]}"
        at = ["2026-12-25T10:05:00Z"]
        self.assertEqual(metal([before, after], at), "overdue=no since=cuda:1,multidev_cc:0")
        self.assertEqual(metal([before, after, second], at), "overdue=yes since=cuda:2,multidev_cc:0")
        same_second = {**after, "created_at": "2026-12-25T10:05:00.750000+00:00"}
        self.assertEqual(metal([before, same_second, second], at), "overdue=yes since=cuda:2,multidev_cc:0",
                         "a fraction of the merge's own second is after it")
        self.assertEqual(metal([before, after, second], [""]), "overdue=no since=cuda:0,multidev_cc:0", "nothing merged, nothing to cover")
        self.assertEqual(metal([self.ran("metal", 1, 1, "studio"), before, after], at), "overdue=yes since=cuda:2,multidev_cc:0",
                         "a backend that ran counts from its own run")
        self.assertEqual([urllib.parse.unquote(path) for path in self.asked], [
            "search/issues?q=repo:o/staging is:pr is:merged head:claude/w1- head:codex/w1- head:gemini/w1-&sort=created&order=asc&per_page=100"])

    def test_a_standby_is_listed_before_its_first_run_and_after(self) -> None:
        loops = {"m": {**self.loop("multidev_cc", "rog"), "cpu": True, "reserve_slot": True, "standby": {"box": "minix", "checkout": "/s"}}}
        row = "TIP-RUN COVERAGE multidev_cc box=minix newest="
        self.assertIn(row + "- verdict=- sha=- reserved=- since=-", self.coverage([], loops)[1])
        rows = self.coverage([self.ran("multidev_cc", 1, 4, "minix")], loops)[1]
        self.assertEqual([line.split(" verdict=")[0] for line in rows if line.startswith(row)], [row + "wv-multidev_cc-1"])

    def test_only_a_full_run_of_this_wave_that_judged_counts(self) -> None:
        foreign = self.ran("cuda", 8, 9)
        foreign["request"] = {**foreign["request"], "wave": "other"}
        cc = self.ran("cuda", 9, 9)
        del cc["pinned_backend"], cc["full_loop"]
        cc["request"] = {**cc["request"], "integration": True}
        covered_nothing = [self.ran("cuda", 2, 4, verdict="cancelled"), self.ran("cuda", 3, 5, verdict="timeout"),
                           self.ran("cuda", 4, 6, full_loop=False), foreign, cc]
        self.assertEqual(self.overdue([self.ran("cuda", 1, 2), *covered_nothing])["metal"], "overdue=no")

    def test_a_backend_whose_run_is_outstanding_is_not_overdue(self) -> None:
        running = self.ran("metal", 1, 4, "studio", state="running")
        del running["verdict"]
        records = [self.ran("cuda", 1, 2), self.ran("cuda", 2, 3), running]
        row = next(line for line in self.coverage(records)[1] if line.startswith("TIP-RUN COVERAGE metal overdue="))
        self.assertTrue(row.startswith("TIP-RUN COVERAGE metal overdue=no newest=- ") and row.endswith(" running=wv-metal-1"), row)
        del running["full_loop"]  # a record from before the field is the loop's full run, as gate.loop_records reads it
        self.assertEqual(self.overdue(records)["metal"], "overdue=no")
        running["full_loop"] = False
        self.assertEqual(self.overdue(records)["metal"], "overdue=yes", "a narrowed rerun is no coverage on its way")

    def test_a_box_whose_runs_covered_nothing_is_listed(self) -> None:
        rows = self.coverage([self.ran("metal", 1, 4, "other", verdict="cancelled")])[1]
        self.assertIn("TIP-RUN COVERAGE metal box=other newest=- verdict=- sha=- reserved=- since=cuda:0,multidev_cc:0", rows)

    def test_nothing_to_cover_is_said_and_an_unread_registry_is_unknown(self) -> None:
        self.assertEqual(self.coverage([], {}), (0, ["TIP-RUN COVERAGE none: wv names no GPU loop and has no run of one"]))
        rc, out = self.coverage(None)
        self.assertEqual((rc, out[0].startswith("TIP-RUN UNKNOWN coverage of wv: ")), (4, True), out)
        self.assertEqual(self.coverage([], merged="gh: HTTP 502"),
                         (4, ["TIP-RUN UNKNOWN coverage of wv: its first merge in o/staging could not be read (gh: HTTP 502)"]))
        for args in ([], ["--x"], ["/a", "/b"]):
            with self.subTest(args):
                self.assertEqual(captured(tiprun.cmd_tip_run, self.cfg, ["--coverage", *args])[0], 2)


class Yield(unittest.TestCase):
    def test_only_standing_reservations_and_its_own_record_are_passed_over(self) -> None:
        records = [
            outstanding("iterate", standing=True),
            outstanding("leg"),
            outstanding("measure", state="reserved", kind="measurement"),
            outstanding("suspended-iterate", state="suspended", standing=True),
            outstanding("done", state="concluded"),
            outstanding("elsewhere", host="minix-amd-linux"),
            outstanding("w-gpu-rog-1"),
        ]
        self.assertEqual(yielding_to(records, "rog-nv-linux", "w-gpu-rog-1"), ["leg (launching)", "measure (reserved)"])
        self.assertEqual(yielding_to(records, "tuf-amd-linux", "w-gpu-rog-1"), [])


class FarFacts(unittest.TestCase):
    def test_the_first_of_each_known_key(self) -> None:
        text = "base=origin/main at x (--tip)\ndir=/r/run-1\nslot=ended\nsaid=EXECUTION SLOT REFUSED x: a=b\nslot=held\nother=1\nnoise"
        self.assertEqual(far_facts(text), {"base": "origin/main at x (--tip)", "dir": "/r/run-1", "slot": "ended",
                                           "said": "EXECUTION SLOT REFUSED x: a=b"})


class Race(unittest.TestCase):
    """The yield is read again once the reservation is published: a leg (or a second loop run)
    reserved between the first read and ours turns the run away, concluded not-launched, before
    anything touches the box (the local review's finding: two concurrent runs both started)."""

    def test_a_record_reserved_beside_the_run_turns_it_away(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(request(), f)
            ours = outstanding("w-gpu-rog-1")
            reads = iter([json.dumps([]), json.dumps([ours, outstanding("w-gpu-rog-2")])])
            calls: list[tuple[list[str], dict[str, Any] | None]] = []

            def listing(_cfg: object) -> Done:
                return Done(0, next(reads))

            def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
                calls.append((args, body))
                return 0

            out = io.StringIO()
            with mock.patch.object(tiprun, "listing", side_effect=listing), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    mock.patch.object(tiprun, "run_on", side_effect=AssertionError("the box was touched")), \
                    contextlib.redirect_stdout(out):
                rc = tiprun.cmd_tip_run(cfg, [payload, "--checkout", "/co", "--", "true"])
        self.assertEqual(rc, 1)
        self.assertEqual([c[0] for c in calls], [["execution", "run"], ["execution", "conclude"]])
        self.assertEqual(calls[0][1], {**request(), "tip_run": True},
                         "the payload's request, marked beside it as tip-run's (registry.py, THE LOOP RUN UNDER A HALT)")
        conclusion = calls[1][1] or {}
        self.assertEqual(conclusion.get("verdict"), "not-launched")
        self.assertIn("w-gpu-rog-2 (launching) outstanding, reserved beside this run", conclusion.get("evidence", ""))
        self.assertIn("TIP-RUN NOT STARTED w-gpu-rog-1: rog-nv-linux has w-gpu-rog-2 (launching) outstanding", out.getvalue())


    def test_a_remote_box_whose_refresh_fails_starts_nothing(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(request(), f)
            calls: list[tuple[list[str], dict[str, Any] | None]] = []

            def listing(_cfg: object) -> Done:
                return Done(0, json.dumps([outstanding("w-gpu-rog-1")]) if calls else "[]")

            def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
                calls.append((args, body))
                return 0

            def refresh(_cfg: object, box: str, *, to_stderr: bool = False) -> int:
                self.assertEqual((box, to_stderr), ("rog-nv-linux", True))
                return 1

            out = io.StringIO()
            with mock.patch.object(tiprun, "listing", side_effect=listing), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    mock.patch.object(tiprun, "refresh_box", side_effect=refresh), \
                    mock.patch.object(tiprun, "run_on", side_effect=AssertionError("the box was touched")), \
                    contextlib.redirect_stdout(out):
                rc = tiprun.cmd_tip_run(cfg, [payload, "--checkout", "/co", "--", "true"])
        self.assertEqual(rc, 1)
        self.assertEqual([c[0] for c in calls], [["execution", "run"], ["execution", "conclude"]])
        self.assertEqual((calls[1][1] or {}).get("verdict"), "not-launched")
        self.assertIn("the skills checkout on rog-nv-linux is not confirmed fresh", out.getvalue())


def reservation(request_id: str = "w-cc-slot-macbook-pro-1", state: str = "launching",
                host: str = "macbook-pro", **extra: object) -> dict[str, Any]:
    return {**outstanding(request_id, state, host, standing=True, kind="correctness"), "slot_reservation": True, **extra}


class ReservedRun(unittest.TestCase):
    """THE RESERVED RUN (ludics#1187): the conformance cases of the maintainer's decision -- the box's
    slots full but the reserved one, a held window, a pending window at the loop's next start -- and
    the GPU loops' yield beside it, unchanged."""

    BOX = "macbook-pro"
    RID = "w-cc-7"

    def go(self, before: list[dict[str, Any]], pending: str = "[]", after: list[dict[str, Any]] | None = None,
           reserved: str = "w-cc-slot-macbook-pro-1", pending_rc: int = 0, run_rc: int = 0, said: str = "",
           ) -> tuple[int, str, list[list[str]], list[str], list[dict[str, Any]]]:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        calls: list[list[str]] = []
        bodies: list[dict[str, Any]] = []
        far_args: list[str] = []
        mine = outstanding(self.RID, host=self.BOX)

        def listing(_cfg: object) -> Done:
            return Done(0, json.dumps(before if not calls else (after if after is not None else [*before, mine])))

        def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
            calls.append(args)
            bodies.append(body or {})
            if refusal is not None and said and args[:2] == ["execution", "run"]:
                refusal.append(said)  # the registry's EXECUTION REFUSED text, as relayed() reads it
            return run_rc if args[:2] == ["execution", "run"] else 0

        def on_box(_cfg: object, _box: str, _script: str, args: list[str], capture: bool = False) -> Done:
            far_args.extend(args)
            return Done(0, "dir=/s/run-1\nslot=held\n")

        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(request(request_id=self.RID, execution_host=self.BOX), f)
            out = io.StringIO()
            with mock.patch.object(tiprun, "listing", side_effect=listing), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(pending_rc, pending)), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    mock.patch.object(tiprun, "refresh_box", return_value=0), \
                    mock.patch.object(tiprun, "run_on", side_effect=on_box), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                flags = ["--reserved", reserved] if reserved else []
                rc = tiprun.cmd_tip_run(cfg, [payload, *flags, "--checkout", "/co", "--cpu", "--", "true"])
        return rc, out.getvalue(), calls, far_args, bodies

    def busy_box(self) -> list[dict[str, Any]]:
        """Every other slot's worth of work on the box: a worker's leg, an assigned suite, iterating workers."""
        return [reservation(), outstanding("leg-1", host=self.BOX), outstanding("suite-2", "running", self.BOX),
                outstanding("iterate-3", host=self.BOX, standing=True), outstanding("iterate-4", host=self.BOX, standing=True)]

    def test_slots_full_but_the_reserved_one_the_reserved_run_starts_and_takes_it(self) -> None:
        rc, out, calls, far, bodies = self.go(self.busy_box())
        self.assertEqual(rc, 0, out)
        self.assertIn(f"TIP-RUN STARTED {self.RID} {self.BOX}", out)
        self.assertEqual([c[:2] for c in calls], [["execution", "run"], ["execution", "record"]])
        given, command = sent(far)
        self.assertEqual((given["reserved"], given["request"], command), ("w-cc-slot-macbook-pro-1", self.RID, ["true"]),
                         "the far side's slot takes the reserved slot")
        self.assertEqual(bodies[0].get("reserved_by"), "w-cc-slot-macbook-pro-1", "the registry counts it in its slot")

    def test_without_the_reservation_the_same_box_is_yielded_as_ever(self) -> None:
        # The GPU loops' rule, and a reserved loop's before #1187: every non-standing record turns it away.
        rc, out, calls, _, _ = self.go(self.busy_box(), reserved="")
        self.assertEqual((rc, calls), (1, []))
        self.assertIn("leg-1 (launching), suite-2 (running) outstanding; a loop run yields to it", out)

    def test_a_held_window_turns_it_away_before_anything_is_reserved(self) -> None:
        for held in ([reservation(), outstanding("measure-1", "running", self.BOX, kind="measurement")],
                     [reservation(state="suspended", suspended_by="measure-1")]):
            with self.subTest(held=held):
                rc, out, calls, _, _ = self.go(held)
                self.assertEqual((rc, calls), (1, []))
                self.assertIn("measure-1", out)

    def test_a_held_window_names_its_wave_task_and_deadline(self) -> None:
        # THE HOLDER'S FACTS (registry.py, ludics#1698): the loop's NOT STARTED line carries them.
        window = {**outstanding("measure-1", "running", self.BOX, kind="measurement", wave="other-wave", worker="t9"),
                  "window": True, "deadline_at": "2026-12-10T17:00:00+00:00", "deadline_left": 2520,
                  "hold_opened_at": None}
        for held in ([reservation(), window], [reservation(state="suspended", suspended_by="measure-1"), window]):
            with self.subTest(held=held[0]["state"]):
                rc, out, calls, _, _ = self.go(held)
                self.assertEqual((rc, calls), (1, []))
                self.assertRegex(out, r"TIP-RUN NOT STARTED w-cc-7: .*; measurement window measure-1 of wave other-wave,"
                                      r" task t9, due by 2026-12-10T17:00:00\+00:00 \(in 42 min\); its hold has not"
                                      r" opened yet, and its budget starts when it does; nothing reserved\n")
        rc, out, _, _, _ = self.go([window], reserved="")
        self.assertIn("measure-1 (running) outstanding; a loop run yields to it; measurement window measure-1 of wave"
                      " other-wave, task t9, due by ", out)
        # A window reserved between the read and the reservation (the local review, the checkpoint):
        # the line the loop keeps is the registry's own refusal, naming the window it refused for,
        # whatever the registry holds by the time tip-run could read it again.
        refused = ("box owned by ... (a measurement holds macbook-pro exclusively); measurement window measure-1 of"
                   " wave other-wave, task t9, due by 2026-12-10T17:00:00+00:00 (in 42 min)")
        later = {**window, "request_id": "measure-2"}
        for after in ([reservation()], [reservation(), later]):
            with self.subTest(after=len(after)):
                rc, out, calls, _, _ = self.go([reservation()], after=after, run_rc=1, said=refused)
                self.assertEqual((rc, [c[:2] for c in calls]), (1, [["execution", "run"]]))
                self.assertIn(f"TIP-RUN NOT STARTED w-cc-7: the reservation was refused (above): {refused}\n", out)
                self.assertNotIn("measure-2", out)
        rc, out, _, _, _ = self.go([reservation()], run_rc=1)
        self.assertIn("TIP-RUN NOT STARTED w-cc-7: the reservation was refused (above)\n", out, "no refusal line, no clause")

    def test_relayed_keeps_the_registrys_refusal_and_passes_its_stderr_on(self) -> None:
        refusal: list[str] = []
        err = io.StringIO()
        script = ("echo record; printf 'EXECUTION REFUSED: box owned by x; measurement window m of wave w, task t\\n' >&2;"
                  " echo note >&2; exit 1")
        with mock.patch.object(tiprun.sys, "stderr", err):
            rc = tiprun.relayed(["sh", "-c", script], refusal)
        self.assertEqual((rc, refusal), (1, ["box owned by x; measurement window m of wave w, task t"]))
        self.assertEqual(err.getvalue(), "record\nEXECUTION REFUSED: box owned by x; measurement window m of wave w, task t\n"
                                         "note\n", "both streams passed on, stdout first")

    def test_a_pending_window_blocks_the_next_start(self) -> None:
        mark = {"box": self.BOX, "id": "measure-2", "worker": "t9", "expires_left": 900}
        rc, out, calls, _, _ = self.go(self.busy_box(), pending=json.dumps([mark]))
        self.assertEqual((rc, calls), (1, []))
        self.assertIn("pending window measure-2 (t9, 900s left) waits for macbook-pro", out)
        # THE HOLDER'S FACTS (ludics#1698): the mark's wave and budget, after the words above.
        rc, out, _, _, _ = self.go(self.busy_box(), pending=json.dumps([{**mark, "wave": "other-wave", "deadline": 3600}]))
        self.assertIn("(registry.py, THE PENDING WINDOW); pending window measure-2 of wave other-wave, task t9, not open"
                      " yet, so no deadline runs; once its hold opens it is due within 60 min; its mark lapses in 15 min"
                      " unless it is asked again; nothing reserved", out)
        elsewhere = {**mark, "box": "tuf-amd-linux"}
        self.assertEqual(self.go(self.busy_box(), pending=json.dumps([elsewhere]))[0], 0, "another box's window")

    def test_an_unread_or_unreadable_pending_window_turns_it_away(self) -> None:
        for pending, rc_read in (("[]", 1), ("nonsense", 0), (json.dumps([{"id": "x", "unreadable": True}]), 0)):
            with self.subTest(pending=pending, rc=rc_read):
                rc, out, calls, _, _ = self.go(self.busy_box(), pending=pending, pending_rc=rc_read)
                self.assertEqual((rc, calls), (1, []), out)

    def test_it_yields_to_a_loop_run_in_its_checkout_or_still_starting_and_to_no_other(self) -> None:
        here = {**outstanding("w-cc-6", "running", self.BOX), "tip_run": True, "remote_checkout": "/co"}
        starting = {**outstanding("w-hip-2", "launching", self.BOX), "tip_run": True}
        there = {**outstanding("w-hip-1", "running", self.BOX), "tip_run": True, "remote_checkout": "/hip"}
        self.assertEqual(self.go([reservation(), here])[0], 1)
        slashed = {**here, "remote_checkout": "/co/"}
        self.assertEqual(self.go([reservation(), slashed])[0], 1, "the same checkout spelled with a trailing separator")
        self.assertEqual(self.go([reservation(), starting])[0], 1)
        self.assertEqual(self.go([reservation(), there])[0], 0)

    def test_no_reservation_of_its_box_refuses_it(self) -> None:
        for records in ([], [reservation(state="concluded")], [reservation(host="tuf-amd-linux")],
                        [{**reservation(), "slot_reservation": None}]):
            with self.subTest(records=records):
                rc, out, calls, _, _ = self.go(records)
                self.assertEqual((rc, calls), (1, []))
                self.assertIn("is no outstanding slot reservation on macbook-pro", out)

    def test_a_measurement_reserved_beside_it_is_read_again_and_concluded_not_launched(self) -> None:
        mine = outstanding(self.RID, host=self.BOX)
        rc, out, calls, far, bodies = self.go(
            [reservation()], after=[reservation(), mine, outstanding("measure-3", "launching", self.BOX, kind="measurement")])
        self.assertEqual((rc, far), (1, []))
        self.assertEqual([c[:2] for c in calls], [["execution", "run"], ["execution", "conclude"]])
        self.assertEqual(bodies[1].get("verdict"), "not-launched")
        self.assertIn("read once this run was reserved", out)


class GpuPendingWindow(unittest.TestCase):
    """ludics#1356: an unreserved (GPU) loop run yields to a live pending measurement window on its box."""

    BOX = "rog-nv-linux"
    RID = "w-gpu-rog-7"

    def go(self, before: list[dict[str, Any]], pending: str = "[]", pending_rc: int = 0,
           ) -> tuple[int, str, list[list[str]], mock.MagicMock]:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        calls: list[list[str]] = []
        mine = outstanding(self.RID, host=self.BOX)

        def listing(_cfg: object) -> Done:
            return Done(0, json.dumps(before if not calls else [*before, mine]))

        def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
            calls.append(args)
            return 0

        def on_box(_cfg: object, _box: str, _script: str, _args: list[str], capture: bool = False) -> Done:
            return Done(0, "dir=/s/run-1\nslot=held\n")

        req = request(request_id=self.RID, execution_host=self.BOX, purpose="GPU integration loop, cuda: tip")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(req, f)
            out = io.StringIO()
            with mock.patch.object(tiprun, "listing", side_effect=listing), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(pending_rc, pending)) as read_pending, \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    mock.patch.object(tiprun, "refresh_box", return_value=0), \
                    mock.patch.object(tiprun, "run_on", side_effect=on_box), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                rc = tiprun.cmd_tip_run(cfg, [payload, "--checkout", "/co", "--full-loop", "--", "env", "OCANNL_BACKEND=cuda", "true"])
        return rc, out.getvalue(), calls, read_pending

    def test_a_gpu_loop_yields_to_a_live_pending_window_on_its_box(self) -> None:
        mark = {"box": self.BOX, "id": "measure-9", "worker": "t2429", "expires_left": 900}
        rc, out, calls, read_pending = self.go([outstanding("iterate", host=self.BOX, standing=True)], pending=json.dumps([mark]))
        self.assertEqual((rc, calls), (1, []))
        read_pending.assert_called_once()
        self.assertIn("TIP-RUN NOT STARTED w-gpu-rog-7: pending window measure-9 (t2429, 900s left) waits for rog-nv-linux;"
                      " a loop run starts no new run before it opens (registry.py, THE PENDING WINDOW); pending window"
                      " measure-9 of wave None, task t2429, not open yet, so no deadline runs; it records no budget; its"
                      " mark lapses in 15 min unless it is asked again; nothing reserved", out)

    def test_a_gpu_loop_starts_with_no_live_pending_mark_or_one_on_another_box(self) -> None:
        elsewhere = {"box": "minix-amd-linux", "id": "measure-9", "worker": "t2429", "expires_left": 900}
        for pending in ("[]", json.dumps([elsewhere])):
            with self.subTest(pending=pending):
                rc, out, calls, _ = self.go([outstanding("iterate", host=self.BOX, standing=True)], pending=pending)
                self.assertEqual(rc, 0, out)
                self.assertIn(f"TIP-RUN STARTED {self.RID} {self.BOX}", out)
                self.assertEqual([c[:2] for c in calls], [["execution", "run"], ["execution", "record"]])

    def test_a_gpu_loop_yields_fail_closed_on_unread_or_unreadable_pending_window(self) -> None:
        for pending, rc_read in (("[]", 1), ("[]", 255), ("nonsense", 0), (json.dumps([{"id": "bad", "unreadable": True}]), 0)):
            with self.subTest(pending=pending, rc=rc_read):
                rc, out, calls, _ = self.go([], pending=pending, pending_rc=rc_read)
                self.assertEqual((rc, calls), (1, []), out)
                self.assertIn(f"TIP-RUN NOT STARTED {self.RID}: ", out)
                self.assertIn("; nothing reserved", out)

    def test_an_outstanding_non_standing_record_short_circuits_before_reading_pending_windows(self) -> None:
        rc, out, calls, read_pending = self.go([outstanding("leg-1", host=self.BOX)])
        self.assertEqual((rc, calls), (1, []))
        read_pending.assert_not_called()
        self.assertIn("rog-nv-linux has leg-1 (launching) outstanding; a loop run yields to it; nothing reserved", out)


class Turn(unittest.TestCase):
    """THE TURN (ludics#2121): one start of the loop ``w-hip`` on rog, beside other loops' marks."""

    NOW = 1_800_000_000.0

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "logs"
        self.dir.mkdir()
        self.own = self.dir / "w-hip.waiting"

    def ran(self, *loops: str, box: str = "rog", wave: str = "w") -> list[dict[str, Any]]:
        """Concluded runs, a minute apart in this order, each numbered in its loop."""
        return [{"request_id": f"w-{loop}-{n}", "state": "concluded", "created_at": f"2026-12-26T10:{n:02}:00+00:00",
                 "request": {"wave": wave, "execution_host": box},
                 "history": [{"at": "2026-12-26T10:00:00+00:00", "data": {"state": "running"}}]} for n, loop in enumerate(loops)]

    def waits(self, loop: str = "multidev", **fields: Any) -> Path:
        path = self.dir / f"w-{loop}.waiting"
        path.write_text(json.dumps({"wave": "w", "loop": f"w-{loop}", "box": "rog", "at": self.NOW - 60, "poll": 300,
                                    "overdue_after": 2, **fields}), encoding="utf-8")
        return path

    def start(self, records: list[dict[str, Any]], *extra: str, allocate: bool = True, beside: list[dict[str, Any]] | None = None,
              far: str = "dir=/r\nslot=held\n", name: str = "loop-hip.json") -> tuple[int, str, str]:
        """``beside``: what the registry also holds once this run is reserved."""
        asked: list[str] = []

        def worker(_cfg: object, args: list[str], *_: object, **__: object) -> int:
            asked.append(args[1])
            return 0

        def listing(_cfg: object) -> Done:
            return Done(0, json.dumps([*records, *(beside or [] if asked else [])]))

        body = request(wave="w", execution_host="rog", purpose="GPU integration loop, hip: tip")
        for key in ("requested_revision", *(["request_id"] if allocate else [])):
            del body[key]
        payload = self.dir / name
        payload.write_text(json.dumps(body), encoding="utf-8")
        with mock.patch.object(tiprun, "listing", side_effect=listing), \
                mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                mock.patch.object(tiprun, "refresh_box", return_value=0), \
                mock.patch.object(tiprun, "run_on", return_value=Done(0, far)), \
                mock.patch.object(tiprun.revision, "branch_head", return_value=SHA), \
                mock.patch.object(tiprun, "wall", return_value=self.NOW):
            return captured(tiprun.cmd_tip_run, load_config(SCRIPT, {}, host="h"),
                            [str(payload), "--tip", "main", *(["--id-prefix", "w-hip"] if allocate else []),
                             "--checkout", "/co", *extra, "--", "true"])

    def test_a_start_gives_way_to_an_overdue_loop_that_waits_and_then_waits_itself(self) -> None:
        self.waits()
        rc, out, _ = self.start(self.ran("multidev", "hip", "hip"))
        self.assertEqual(rc, 1, out)
        self.assertIn("TIP-RUN NOT STARTED w-hip-3: it is w-multidev's turn on rog: 2 run(s) of w-hip started there since its newest,"
                      " it is overdue after 2, and the box is kept for its next try for at most 360s (tiprun.py, THE TURN);"
                      " nothing reserved\n", out)
        self.assertEqual(json.loads(self.own.read_text(encoding="utf-8")),
                         {"wave": "w", "loop": "w-hip", "box": "rog", "at": self.NOW, "poll": 300, "overdue_after": 2})
        rc, out, _ = self.start(self.ran("hip", "hip"))
        self.assertEqual(rc, 1, "a loop with no run there yet is overdue too: " + out)

    def test_its_mark_says_the_wave_files_own_poll_and_bound(self) -> None:
        def entry(**fields: Any) -> dict[str, Any]:
            return {"box": "rog", "purpose": "GPU integration loop, hip: tests", "checkout": "/co", "tip": "main",
                    "command": ["true"], **fields}

        def wave_file(name: str, *more: str, **fields: Any) -> None:
            data = wave_data(str(self.dir.parent), wave="w", loops={"hip": entry(**fields), "multidev": entry(poll=7)})
            (self.dir.parent / name).write_text("".join(more) or json.dumps(data), encoding="utf-8")

        leg = outstanding("leg-1", host="rog")
        for name, texts, fields, said in (("other.json", ["{}"], {}, (300, 2)), ("w.json", [], {"poll": 900, "overdue_after": 6}, (900, 6)),
                                          ("moved.json", [], {"box": "minix", "poll": 5000}, (900, 6)),
                                          ("copy.json", [], {"poll": 60, "overdue_after": 3}, (900, 3))):
            with self.subTest(name):
                wave_file(name, *texts, **fields)
                rc, out, err = self.start([leg])
                self.assertEqual((rc, "wave file" in out + err), (1, False), err)
                mark = json.loads(self.own.read_text(encoding="utf-8"))
                self.assertEqual((mark["poll"], mark["overdue_after"]), said)

    def test_a_start_goes_on_where_no_other_loop_is_both_overdue_and_waiting(self) -> None:
        overdue = self.ran("multidev", "hip", "hip")
        cases: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = [
            ("not overdue yet", {}, self.ran("hip", "multidev", "hip")),
            ("by its own overdue_after", {"overdue_after": 3}, overdue),
            ("its next try is past", {"at": self.NOW - 421}, overdue),
            ("a mark from the future", {"at": self.NOW + 1}, overdue),
            ("it waits for another box", {"box": "minix"}, overdue),
            ("another wave's", {"wave": "v"}, overdue),
            ("no mark's shape", {"poll": "300"}, overdue),
            ("a time past any float", {"at": 10**400}, overdue),
            ("runs on another box", {}, self.ran("hip", "hip", box="minix")),
            ("runs that never started", {}, [{**r, "history": []} for r in self.ran("hip", "hip")]),
        ]
        for name, fields, records in cases:
            with self.subTest(name):
                self.waits(**fields)
                self.own.write_text("a mark of an earlier try", encoding="utf-8")
                rc, out, _ = self.start(records)
                self.assertEqual(rc, 0, out)
                self.assertFalse(self.own.exists(), "a start that is reserved waits no longer")

    def test_only_a_loops_start_waits_or_gives_way(self) -> None:
        self.waits()
        overdue, busy = self.ran("multidev", "hip", "hip"), outstanding("leg-1", host="rog")
        self.assertEqual(self.start(overdue, allocate=False)[0], 0)
        slot = {**outstanding("w-slot", host="rog", standing=True), "slot_reservation": True}
        self.assertEqual(self.start([*overdue, slot], "--cpu", "--reserved", "w-slot")[0], 0)
        self.assertEqual(self.start([*overdue, busy], allocate=False)[0], 1)
        self.assertFalse(self.own.exists())
        for name in ("w-hip.waiting", "linked.json"):
            for records, rc in (([busy], 1), ([], 0)):
                with self.subTest(name, rc=rc):
                    self.assertEqual(self.start(records, name=name)[0], rc)
                    self.assertIn("purpose", json.loads(self.own.read_text(encoding="utf-8")), "the payload is kept")
            if name != "linked.json":
                (self.dir / "linked.json").symlink_to(self.own)  # the next round's payload is written, and read, through it

    def test_a_loop_waits_wherever_the_box_was_taken_and_not_where_its_own_run_failed(self) -> None:
        leg = outstanding("leg-1", host="rog")
        self.assertEqual(self.start([leg])[0], 1)
        self.assertTrue(self.own.exists(), "taken before the reservation")
        self.own.unlink()
        self.assertEqual(self.start([], beside=[leg])[0], 1)
        self.assertTrue(self.own.exists(), "taken beside it")
        rc, out, _ = self.start([], far="dir=/r\nslot=ended\nsaid=no slot\n")
        self.assertEqual((rc, self.own.exists()), (1, False), out)

    def test_no_kind_of_file_at_a_marks_path_refuses_or_is_written_through(self) -> None:
        overdue, leg = self.ran("multidev", "hip", "hip"), outstanding("leg-1", host="rog")
        target = self.waits("elsewhere")
        target.rename(self.dir / "target")
        theirs = self.dir / "w-multidev.waiting"

        def link(path: Path) -> None:
            path.symlink_to(self.dir / "target")

        for name, make in (("a symlink", link), ("a FIFO", os.mkfifo)):
            with self.subTest(name):
                make(theirs)
                self.assertEqual(self.start(overdue)[0], 0, "another loop's is passed over")
                theirs.unlink()
                make(self.own)
                before = (self.dir / "target").read_text(encoding="utf-8")
                self.assertEqual(self.start([leg])[0], 1)
                self.assertTrue(self.own.is_file() and not self.own.is_symlink(), "its own is replaced")
                self.assertEqual((self.dir / "target").read_text(encoding="utf-8"), before)
                self.own.unlink()
        self.own.mkdir()
        rc, out, err = self.start([leg])
        self.assertEqual(rc, 1, out)
        self.assertIn("TIP-RUN NOTE w-hip-?: ", err)
        self.assertEqual(self.start([])[0], 0)


class Tip(unittest.TestCase):
    """--tip: the branch's head on GitHub becomes the request's one SHA before anything is reserved."""

    def payload(self, tmp: str) -> str:
        bare = request()
        del bare["requested_revision"]
        path = os.path.join(tmp, "req.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(bare, f)
        return path

    def test_the_resolved_request_is_the_one_reserved(self) -> None:
        cfg = load_config(SCRIPT, {}, host="h")
        calls: list[tuple[list[str], dict[str, Any] | None]] = []

        def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
            calls.append((args, body))
            return 1  # refused: the test stops at the reservation

        with tempfile.TemporaryDirectory() as tmp:
            payload = self.payload(tmp)
            with mock.patch.object(tiprun.revision, "branch_head", return_value=SHA) as head, \
                    mock.patch.object(tiprun, "listing", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                rc = tiprun.cmd_tip_run(cfg, [payload, "--tip", "main", "--checkout", "/co", "--", "true"])
        self.assertEqual(rc, 1)
        self.assertEqual(head.call_args.args[:2], ("o/r", "main"))
        self.assertEqual(calls, [(["execution", "run"], {**request(), "requested_revision": SHA, "tip_run": True})])
        self.assertIn(f"TIP-RUN TIP w-gpu-rog-1: main is {SHA} in o/r on GitHub now", err.getvalue())

    def test_an_unread_tip_reserves_nothing(self) -> None:
        cfg = load_config(SCRIPT, {}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            payload = self.payload(tmp)
            out = io.StringIO()
            with mock.patch.object(tiprun.revision, "branch_head", return_value=("EXECUTION UNVERIFIED github.com: x", 4)), \
                    mock.patch.object(tiprun, "listing", side_effect=AssertionError("the anchor was asked")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=AssertionError("something was reserved")), \
                    contextlib.redirect_stdout(out):
                rc = tiprun.cmd_tip_run(cfg, [payload, "--tip", "main", "--checkout", "/co", "--", "true"])
        self.assertEqual(rc, 1, "nothing was reserved, so nothing is left to reconcile")
        self.assertIn("EXECUTION UNVERIFIED github.com: x", out.getvalue())
        self.assertIn("TIP-RUN NOT STARTED w-gpu-rog-1: the tip of main in o/r could not be read (above); nothing reserved", out.getvalue())


class Leg(unittest.TestCase):
    """THE LEG (ludics#964): --leg starts only the command the tested commit declares for that leg."""

    LEGS = "workflow .github/workflows/ci.yml\nleg linux run --all linux\nleg macos run --all macos\n"

    def drive(self, answer: proc.Completed, leg_name: str, *command: str, **fields: object) -> tuple[int, str, list[dict[str, Any]], mock.Mock]:
        cfg = load_config(SCRIPT, {}, host="h")
        bodies: list[dict[str, Any]] = []

        def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, **_: object) -> int:
            bodies.append(body or {})
            return 1  # refused: the test stops at the reservation

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "req.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(request(**{"integration": True, **fields}), f)
            with mock.patch.object(tiprun.proc, "run_tool", return_value=answer) as gh, \
                    mock.patch.object(tiprun, "listing", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                rc = tiprun.cmd_tip_run(cfg, [path, "--leg", leg_name, "--checkout", "/co", "--", *command])
        return rc, out.getvalue(), bodies, gh

    def test_the_declared_command_is_reserved_with_its_leg_beside_the_request(self) -> None:
        _, _, bodies, gh = self.drive(proc.Completed(0, self.LEGS, ""), "macos", "run", "--all", "macos")
        self.assertEqual(bodies, [{**request(integration=True), "tip_run": True, "integration_leg": "macos"}])
        self.assertIn(f"repos/o/r/contents/.github/integration-legs?ref={SHA}", gh.call_args.args[1])

    def test_anything_else_reserves_nothing(self) -> None:
        good = proc.Completed(0, self.LEGS, "")
        for answer, name, command, why in (
            (good, "macos", ("run", "--all", "linux"), "the command is not leg macos's"),  # the other leg's
            (good, "macos", ("run", "macos"), "the command is not leg macos's"),
            (good, "windows", ("run", "--all", "macos"), "declares no leg windows (it has linux, macos)"),
            (proc.Completed(0, "leg macos run\n", ""), "macos", ("run",), "names no workflow"),
            (proc.Completed(1, "", "gh: Not Found (HTTP 404)\n"), "macos", ("run",), "could not be read (gh: Not Found (HTTP 404))"),
        ):
            with self.subTest(why, command=command):
                rc, out, bodies, _ = self.drive(answer, name, *command)
                self.assertEqual((rc, bodies), (1, []), out)
                self.assertIn("TIP-RUN NOT STARTED w-gpu-rog-1: ", out)
                self.assertIn(f"{why}", out)
                self.assertTrue(out.endswith("; nothing reserved\n"), out)

    def test_the_payload_cannot_name_a_leg_itself(self) -> None:
        """The mark is the flag's alone: a payload's own would credit a leg whose command never ran."""
        problem = request_problem(request(integration=True, integration_leg="macos"))
        self.assertIn("the payload names no integration_leg", str(problem))

    def test_it_is_an_integration_runs_and_pins_nothing(self) -> None:
        with self.assertRaises(cli.Exit) as caught:
            self.drive(proc.Completed(0, self.LEGS, ""), "macos", "run", integration=False)
        self.assertIn("--leg requires an integration request", caught.exception.message)
        for more in (["--pin-backend", "cc"], ["--full-loop"]):
            with self.assertRaises(cli.Exit) as caught:
                parse(["p", "--checkout", "/co", "--leg", "macos", *more, "--", "x"])
            self.assertEqual(caught.exception.rc, 2)
        with self.assertRaises(cli.Exit):
            parse(["p", "--checkout", "/co", "--leg", "Mac OS", "--", "x"])


class Allocate(unittest.TestCase):
    """--id-prefix through cmd_tip_run: the allocated id is the one reserved, chosen off the registry read."""

    def test_the_allocated_id_is_the_one_reserved(self) -> None:
        cfg = load_config(SCRIPT, {}, host="h")
        calls: list[tuple[list[str], dict[str, Any] | None]] = []

        def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
            calls.append((args, body))
            return 1  # refused: the test stops at the reservation

        held = [outstanding("w-gpu-rog-1", "concluded"), outstanding("w-gpu-rog-3", "concluded")]
        with tempfile.TemporaryDirectory() as tmp:
            bare = request()
            del bare["request_id"]
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(bare, f)
            out = io.StringIO()
            with mock.patch.object(tiprun, "listing", return_value=Done(0, json.dumps(held))), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()) as err:
                rc = tiprun.cmd_tip_run(cfg, [payload, "--id-prefix", "w-gpu-rog", "--checkout", "/co", "--", "true"])
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [(["execution", "run"], {**bare, "request_id": "w-gpu-rog-4", "tip_run": True})])
        self.assertIn("TIP-RUN ID w-gpu-rog-4: allocated under w-gpu-rog-", err.getvalue())
        self.assertIn("TIP-RUN NOT STARTED w-gpu-rog-4: the reservation was refused", out.getvalue())

    def test_before_the_allocation_the_run_is_prefix_question_mark(self) -> None:
        cfg = load_config(SCRIPT, {}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            bare = request()
            del bare["request_id"]
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(bare, f)
            out = io.StringIO()
            with mock.patch.object(tiprun, "listing", return_value=Done(1, "")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=AssertionError("something was reserved")), \
                    contextlib.redirect_stdout(out):
                rc = tiprun.cmd_tip_run(cfg, [payload, "--id-prefix", "w-gpu-rog", "--checkout", "/co", "--", "true"])
        self.assertEqual(rc, 4)
        self.assertIn("TIP-RUN UNKNOWN w-gpu-rog-?: the anchor's registry could not be read", out.getvalue())


class Starting(unittest.TestCase):
    """A run started with a far side's canned answer; the reservation and the record are mocks."""

    def start(self, req: dict[str, Any], far: str, env: dict[str, str] | None = None,
              flags: list[str] | None = None,
              command: list[str] | None = None, credit_rc: int = 0) -> tuple[int, list[tuple[list[str], dict[str, Any] | None]], list[str]]:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", env or {}, host="h")
        calls: list[tuple[list[str], dict[str, Any] | None]] = []
        far_args: list[str] = []

        def listing(_cfg: object) -> Done:
            dispatched = calls[0][1] if calls else None
            return Done(0, json.dumps([outstanding(dispatched["request_id"], requested_revision=SHA)]) if dispatched else "[]")

        def worker(_cfg: object, args: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
            calls.append((args, body))
            if body and "credit" in body and credit_rc:
                if credit_rc == 1 and refusal is not None:
                    refusal.append("halt")
                return credit_rc
            return 0

        def on_box(_cfg: object, _box: str, _script: str, args: list[str], capture: bool = False) -> Done:
            if far_args and credit_rc:
                self.assertEqual([sent(args)[0][name] for name in ("credit_branch", "tested", "tested_run")], ["", "", ""])
                return Done(0, "dir=/runs/one\nslot=held\n")
            far_args.extend(args)
            return Done(1 if far.startswith("TIP-RUN REFUSED") else 0, far)

        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(req, f)
            with mock.patch.object(tiprun, "listing", side_effect=listing), \
                    mock.patch.object(tiprun, "pending_windows", return_value=Done(0, "[]")), \
                    mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                    mock.patch.object(tiprun, "refresh_box", return_value=0), \
                    mock.patch.object(tiprun, "run_on", side_effect=on_box), \
                    mock.patch.object(tiprun.revision, "branch_head", return_value=SHA), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                rc = tiprun.cmd_tip_run(cfg, [payload, *(flags or []), "--checkout", "/co", "--",
                                              *(command or ["env", "OCANNL_BACKEND=hip", "true"])])
        self.start_stdout, self.start_stderr = out.getvalue(), err.getvalue()
        return rc, calls, far_args


class Credits(Starting):
    flags = ["--tip", "main", "--id-prefix", "w-cc", "--pin-backend", "cc", "--credit"]

    def test_first_tip_accepts_one_owed_run_without_starting(self) -> None:
        req = request(wave="w", purpose="cc loop", integration=True)
        del req["request_id"], req["requested_revision"]
        tested = "b" * 40
        rc, calls, far = self.start(req, f"credit={tested} worker:/runs/one\n", flags=self.flags, command=["cc"])
        self.assertEqual(rc, 0, self.start_stderr)
        given, command = sent(far)
        self.assertEqual((given["credit_branch"], given["tested"], given["tested_run"], given["request"], command),
                         ("main", "", "", "w-cc-1", ["cc"]))
        self.assertEqual([c[0][-1] for c in calls], ["run", "conclude"])
        self.assertEqual((calls[1][1] or {})["credit"], {"sha": tested, "record": "worker:/runs/one"})

    def test_only_a_definite_refusal_retries_the_start(self) -> None:
        req = request(wave="w", purpose="cc loop", integration=True)
        del req["request_id"], req["requested_revision"]
        answer = f"credit={'b' * 40} worker:/runs/one\n"
        for status, want, last in ((1, 0, "record"), (4, 4, "conclude")):
            rc, calls, _ = self.start(req, answer, flags=self.flags, command=["cc"], credit_rc=status)
            self.assertEqual((rc, calls[-1][0][-1]), (want, last))

    def test_refusal_after_rebind_does_not_start_the_superseded_suite(self) -> None:
        req = request(wave="w", purpose="cc loop", integration=True)
        del req["request_id"], req["requested_revision"]
        rebound = outstanding("w-cc-1", requested_revision=SHA) | {"rebound_revision": "c" * 40}
        with mock.patch.object(tiprun, "read_record", return_value=rebound):
            rc, calls, _ = self.start(req, f"credit={'b' * 40} worker:/runs/one\n", flags=self.flags, command=["cc"], credit_rc=1)
        self.assertEqual((rc, len(calls)), (4, 2))

    def test_ineligible_and_credited_passes_are_not_offered_and_red_forces_a_run(self) -> None:
        parsed = parse(["p", *self.flags, "--checkout", "/co", "--", "cc"])
        req = request(wave="w", purpose="cc loop", integration=True)
        evidence = tiprun.ran_head(["cc"], "rog-nv-linux", SHA, "main") + tiprun.pin_checked("cc")
        good: dict[str, Any] = dict(request=req, request_id="w-cc-1", state="concluded", verdict="pass", observed_sha=SHA,
                                    tip_run=True, handle="bg-run:rog-nv-linux:/run",
                                    history=[{"data": {"state": "running", "evidence": evidence}}])
        for ignored in (dict(credit={"sha": "b" * 40, "record": "w-cc-1"}), dict(request={**req, "wave": "x"}),
                        dict(request={**req, "repository": "o/other"}), dict(history=[]), dict(request={**req, "integration": False})):
            newer = {**good, **ignored, "request_id": "w-cc-2"}
            self.assertEqual(tiprun.candidates(parsed, req, [newer, good]), ["main", SHA, "w-cc-1"])
        for verdict in ("fail", "timeout", "cancelled"):
            red = {**good, "request_id": "w-cc-2", "verdict": verdict}
            self.assertEqual(tiprun.candidates(parsed, req, [good, red]), ["", "", ""])

class Mark(Starting):
    """THE BACKEND PIN's mark: a started GPU-loop run's running record carries ``pinned_backend``,
    the backend the far side checked; no other record does, and nothing not started is marked."""

    def test_a_started_gpu_loop_run_is_marked_with_the_backend_the_far_side_checked(self) -> None:
        rc, calls, far = self.start(request(purpose="GPU integration loop, hip: tip"), "dir=/s/run-1\nslot=held\n")
        self.assertEqual(rc, 0)
        self.assertEqual(sent(far)[0]["backend"], "hip", "the far side checks the pin of the backend the mark names")
        self.assertEqual([c[0] for c in calls], [["execution", "run"], ["execution", "record"]])
        self.assertEqual((calls[1][1] or {}).get("pinned_backend"), "hip")

    def test_the_coverage_is_the_callers_full_loop_flag_and_false_without_it(self) -> None:
        # THE LOOP'S COVERAGE (ludics#1158): the pin and the coverage are two marks.
        for flags, full in (([], False), (["--full-loop"], True)):
            with self.subTest(flags=flags):
                rc, calls, far = self.start(request(purpose="GPU integration loop, hip: tip"), "dir=/s/run-1\nslot=held\n", flags=flags)
                self.assertEqual(rc, 0)
                self.assertEqual(sent(far)[0]["backend"], "hip", "a targeted run's pin is checked all the same")
                self.assertEqual(sent(far)[1], ["env", "OCANNL_BACKEND=hip", "true"], "the flag is not the command's")
                marks = {k: (calls[1][1] or {}).get(k) for k in ("pinned_backend", "full_loop")}
                self.assertEqual(marks, {"pinned_backend": "hip", "full_loop": full})

    def test_only_a_started_targeted_gpu_run_gets_the_informational_note(self) -> None:
        for purpose, flags, targeted in (
            ("GPU integration loop, hip: tip", [], True),
            ("GPU integration loop, hip: tip", ["--full-loop"], False),
            ("cc integration loop: tip", [], False),
        ):
            with self.subTest(purpose=purpose, flags=flags):
                rc, _, _ = self.start(request(purpose=purpose), "dir=/s/run-1\nslot=held\n", flags=flags)
                self.assertEqual(rc, 0)
                expected = ("TIP-RUN NOTE w-gpu-rog-1: targeted GPU-loop run (full_loop: false); "
                            "not a last-green candidate\n") if targeted else ""
                self.assertEqual(self.start_stderr, expected)

    def test_full_loop_on_a_purpose_naming_no_backend_is_a_usage_error_before_anything_is_asked(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(request(purpose="integration loop, cc: tip", integration=True), f)
            with mock.patch.object(tiprun, "listing", side_effect=AssertionError("the anchor was asked")), \
                    mock.patch.object(tiprun.revision, "branch_head", side_effect=AssertionError("GitHub was asked")), \
                    self.assertRaises(cli.Exit) as raised:
                tiprun.cmd_tip_run(cfg, [payload, "--full-loop", "--checkout", "/co", "--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("--full-loop says a GPU-loop run is the loop's full command", str(raised.exception))

    def test_a_cc_loop_run_is_not_marked(self) -> None:
        rc, calls, far = self.start(request(purpose="integration loop, cc: tip", integration=True), "dir=/s/run-1\nslot=held\n")
        self.assertEqual(rc, 0)
        self.assertEqual(sent(far)[0]["backend"], "", "nothing is checked")
        self.assertNotIn("pinned_backend", calls[1][1] or {})
        self.assertNotIn("full_loop", calls[1][1] or {})

    def test_pin_backend_checks_a_cc_loop_runs_pin_and_marks_nothing(self) -> None:
        # THE PINNED CC LOOP (ludics#1705): the far side checks the pin; the record stays unmarked.
        rc, calls, far = self.start(request(purpose="integration loop, cc: tip", integration=True), "dir=/s/run-1\nslot=held\n",
                                    flags=["--pin-backend", "cc"])
        self.assertEqual(rc, 0)
        self.assertEqual(sent(far)[0]["backend"], "cc", "the far side checks the named backend's pin")
        self.assertNotIn("pinned_backend", calls[1][1] or {})
        self.assertNotIn("full_loop", calls[1][1] or {})
        rc, calls, _ = self.start(request(purpose="integration loop, cc: tip", integration=True),
                                  "TIP-RUN REFUSED: this run is the cc backend's, but its command pins no backend\n",
                                  flags=["--pin-backend", "cc"])
        self.assertEqual(rc, 1, "a command that does not pin it starts nothing")
        self.assertEqual((calls[-1][1] or {}).get("verdict"), "not-launched")

    def test_pin_backend_on_a_gpu_purpose_names_the_purposes_own_backend(self) -> None:
        rc, calls, far = self.start(request(purpose="GPU integration loop, hip: tip"), "dir=/s/run-1\nslot=held\n",
                                    flags=["--pin-backend", "hip"])
        self.assertEqual((rc, sent(far)[0]["backend"], (calls[1][1] or {}).get("pinned_backend")), (0, "hip", "hip"))
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(request(purpose="GPU integration loop, hip: tip"), f)
            with mock.patch.object(tiprun, "listing", side_effect=AssertionError("the anchor was asked")), \
                    self.assertRaises(cli.Exit) as raised:
                tiprun.cmd_tip_run(cfg, [payload, "--pin-backend", "cuda", "--checkout", "/co", "--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("--pin-backend cuda is not the backend this request's purpose names (hip)", str(raised.exception))
        for bad in ([], ["-x"], [".cc"]):
            with self.subTest(bad=bad), self.assertRaises(cli.Exit):
                tiprun.parse(["p.json", "--pin-backend", *bad, "--checkout", "/co", "--", "true"])

    def test_a_run_refused_on_its_pin_is_concluded_unmarked(self) -> None:
        rc, calls, _ = self.start(request(purpose="GPU integration loop, hip: tip"),
                                  "TIP-RUN REFUSED: this run is the hip backend's, but its command pins no backend\n")
        self.assertEqual(rc, 1)
        self.assertEqual([c[0] for c in calls][1:], [["execution", "conclude"]])
        self.assertEqual((calls[1][1] or {}).get("verdict"), "not-launched")
        self.assertNotIn("pinned_backend", calls[1][1] or {})
        self.assertNotIn("full_loop", calls[1][1] or {})


def running(**fields: object) -> dict[str, Any]:
    record: dict[str, Any] = {"request_id": "w-gpu-rog-1", "state": "running", "observed_sha": SHA,
                              "handle": "bg-run:rog-nv-linux:/s/tip-runs/run-3", "request": {"execution_host": "rog-nv-linux"}}
    record.update(fields)
    return record


class Floor(Starting):
    """THE FREE-SPACE FLOOR: the knob reaches the far side as its argument, a value that is no whole
    number is a usage refusal before anything is asked, and a far-side refusal is concluded as any
    other. The reading itself is ``test_fleetworker_leg``'s, and the far side's order the shell suite's."""

    def test_the_far_side_takes_the_leg_s_floor_and_its_default(self) -> None:
        for env, floor in (({}, ""), ({"FLEET_LEG_MIN_FREE_GIB": "7"}, "7"), ({"FLEET_LEG_MIN_FREE_GIB": "0"}, "0")):
            with self.subTest(env=env):
                rc, _, far = self.start(request(), "dir=/s/run-1\nslot=held\n", env)
                self.assertEqual(rc, 0)
                given, command = sent(far)
                self.assertEqual((given["min_free"], given["reserved"], given["request"], command),
                                 (floor, "", "w-gpu-rog-1", ["env", "OCANNL_BACKEND=hip", "true"]),
                                 "the floor, the base, the fetch bound, the run's id, then the command")

    def test_the_far_side_carries_the_one_floor_program(self) -> None:
        self.assertIn(leg.FLOOR, tiprun.FAR)

    def test_a_refusal_under_the_floor_is_concluded_not_launched(self) -> None:
        why = "only 3.00 GiB free on the filesystem of /co on rog-nv-linux, under the floor of 20 GiB (FLEET_LEG_MIN_FREE_GIB); nothing ran"
        rc, calls, _ = self.start(request(), f"TIP-RUN REFUSED: {why}\n")
        self.assertEqual(rc, 1)
        conclusion = calls[-1]
        self.assertEqual(conclusion[0], ["execution", "conclude"])
        self.assertEqual((conclusion[1] or {}).get("verdict"), "not-launched")
        self.assertEqual((conclusion[1] or {}).get("evidence"), f"tip-run: {why}")

    def test_a_floor_that_is_no_whole_number_is_a_usage_error_before_anything_is_asked(self) -> None:
        cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {"FLEET_LEG_MIN_FREE_GIB": "lots"}, host="h")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "req.json")
            with open(payload, "w", encoding="utf-8") as f:
                json.dump(request(), f)
            with mock.patch.object(tiprun, "listing", side_effect=AssertionError("the anchor was asked")), \
                    self.assertRaises(cli.Exit) as raised:
                tiprun.cmd_tip_run(cfg, [payload, "--checkout", "/co", "--", "true"])
        self.assertEqual(raised.exception.rc, 2)
        self.assertIn("FLEET_LEG_MIN_FREE_GIB must be a whole number", str(raised.exception))


class LostResult(Starting):
    """THE LOST RESULT (ludics#1926) at the start: no slot answer, and what bg-run.sh's wait says of it."""

    def test_an_unsettled_start_repeats_the_wait_s_line(self) -> None:
        line = "STARTING after 0 s of --within 0 (the run directory is on a full volume (0 KiB available))"
        rc, calls, _ = self.start(request(purpose="cc integration loop"), f"dir=/runs/one\nslot=unsettled\nsaid={line}\n")
        self.assertEqual((rc, len(calls)), (4, 1))
        self.assertIn(f"within {tiprun.SETTLE}s (bg-run.sh wait: {line}); read its log", self.start_stdout)


class FetchBound(Starting):
    """THE FETCH BOUND: FLEET_FETCH_TIMEOUT reaches the far side as its argument, 300 by default, and a
    value that is no positive whole number of seconds is a usage refusal before GitHub or the anchor is
    asked. The far side's use of it is ``FarBase``'s."""

    def test_the_far_side_takes_the_knob_and_its_default(self) -> None:
        for env, bound in (({}, "300"), ({"FLEET_FETCH_TIMEOUT": "45"}, "45")):
            with self.subTest(env=env):
                rc, _, far = self.start(request(), "dir=/s/run-1\nslot=held\n", env)
                self.assertEqual(rc, 0)
                given, command = sent(far)
                self.assertEqual((given["fetch_timeout"], given["reserved"], given["request"], command),
                                 (bound, "", "w-gpu-rog-1", ["env", "OCANNL_BACKEND=hip", "true"]),
                                 "the fetch bound, no reservation, the run's id, then the command")

    def test_a_bound_that_is_no_whole_number_of_seconds_is_a_usage_error_before_anything_is_asked(self) -> None:
        tip = {k: v for k, v in request().items() if k != "requested_revision"}
        for value in ("soon", "0", "-5", "1.5", " 30"):
            with self.subTest(value=value):
                cfg = load_config("/nonexistent/issue-wave/scripts/fleet-worker.sh", {"FLEET_FETCH_TIMEOUT": value}, host="h")
                with tempfile.TemporaryDirectory() as tmp:
                    payload = os.path.join(tmp, "req.json")
                    with open(payload, "w", encoding="utf-8") as f:
                        json.dump(tip, f)
                    with mock.patch.object(tiprun.revision, "branch_head", side_effect=AssertionError("GitHub was asked")), \
                            mock.patch.object(tiprun, "listing", side_effect=AssertionError("the anchor was asked")), \
                            self.assertRaises(cli.Exit) as raised:
                        tiprun.cmd_tip_run(cfg, [payload, "--tip", "main", "--checkout", "/co", "--", "true"])
                self.assertEqual(raised.exception.rc, 2)
                self.assertIn("FLEET_FETCH_TIMEOUT must be a positive whole number of seconds", str(raised.exception))


class BaseNamed(Starting):
    """THE BASE, near side: which branch the far side fetches and why, the started record's evidence
    naming the base it saw, and a far-side base refusal concluded as any other. The far side's own
    fetch is ``FarBase``'s."""

    def test_the_base_is_base_s_branch_else_tip_s_else_none(self) -> None:
        tip = {k: v for k, v in request().items() if k != "requested_revision"}
        for req, flags, named in ((request(), [], ["", ""]), (tip, ["--tip", "main"], ["main", "--tip"]),
                                  (tip, ["--tip", "main", "--base", "dev"], ["dev", "--base"]),
                                  (request(), ["--base", "dev"], ["dev", "--base"])):
            with self.subTest(flags=flags):
                rc, _, far = self.start(req, "dir=/s/run-1\nslot=held\n", flags=flags)
                self.assertEqual(rc, 0)
                given = sent(far)[0]
                self.assertEqual([given["base"], given["base_how"]], named)

    def test_a_started_run_s_evidence_names_the_base_it_saw(self) -> None:
        said = f"origin/main at {SHA} (--tip), fetched from origin before the run; was unset"
        rc, calls, _ = self.start(request(), f"base={said}\ndir=/s/run-1\nslot=held\n")
        self.assertEqual(rc, 0)
        self.assertEqual(calls[-1][0], ["execution", "record"])
        self.assertTrue(str((calls[-1][1] or {}).get("evidence")).endswith(f"; base {said}"), calls[-1][1])

    def test_a_base_fetch_refused_on_the_box_is_concluded_not_launched_and_nothing_recorded_running(self) -> None:
        why = "git fetch origin main (the base, --tip) in /co on rog-nv-linux failed (above), retried once: ..."
        rc, calls, _ = self.start(request(), f"TIP-RUN REFUSED: {why}\n")
        self.assertEqual(rc, 1)
        self.assertEqual([c[0] for c in calls], [["execution", "run"], ["execution", "conclude"]])
        self.assertEqual((calls[-1][1] or {}).get("verdict"), "not-launched")
        self.assertEqual((calls[-1][1] or {}).get("evidence"), f"tip-run: {why}")


class FarBase(unittest.TestCase):
    """THE BASE (ludics#1067), the far side itself, under bash, in a checkout that holds the commit
    under test and whose ``origin/main`` lags the remote by a commit (the trap: a commit already there
    fetched nothing before). A stand-in fleet-worker.sh plays the slot and notes what ``origin/main``
    read when the command would start. The helper's own cases are ``test_fleetworker_leg``'s."""

    bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"  # 3.2 on macOS

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        src, remote, self.co = self.tmp / "src", self.tmp / "remote.git", self.tmp / "co"
        self.git("init", "-q", "-b", "main", str(src))
        for args in (["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
                     ["commit", "-q", "--allow-empty", "-m", "A"]):
            self.git("-C", str(src), *args)
        self.git("init", "-q", "--bare", "-b", "main", str(remote))
        self.git("-C", str(src), "push", "-q", str(remote), "main")
        self.git("clone", "-q", str(remote), str(self.co))
        self.sha = self.stale = self.git("-C", str(self.co), "rev-parse", "origin/main")
        self.git("-C", str(src), "commit", "-q", "--allow-empty", "-m", "B")
        self.git("-C", str(src), "push", "-q", str(remote), "main")
        self.tip = self.git("-C", str(src), "rev-parse", "HEAD")
        self.seen = self.tmp / "seen"
        self.fw = self.tmp / "fleet-worker.sh"
        # `execution slot --bg <runs> --wait 0 [--cpu] -- <command...>`, run in the checkout.
        self.fw.write_text("#!/bin/sh\n"
                           f"git rev-parse origin/main > {shlex.quote(str(self.seen))}\n"
                           'd="$4/run-1"; mkdir -p "$d"\n'
                           "printf 'EXECUTION SLOT box: slot 1 of 1 held for: x\\n' > \"$d/log\"\n"
                           'printf \'%s\\n\' "$d"\n', encoding="utf-8")
        self.fw.chmod(0o755)

    def far(self, base: str = "", how: str = "", bound: str = "300", stub: str = "", credit: str = "") -> subprocess.CompletedProcess[str]:
        script = (f"STATE={shlex.quote(str(self.tmp / 'state'))}\nBOX=box\n" + farside.HELPERS + stub
                  + 'fleet_worker() { "$@"; }\n' + tiprun.FAR)
        args = words(tiprun.FAR_ARGS, "true", co=str(self.co), sha=self.sha, runs=str(self.tmp / "runs"), fw=str(self.fw), kind="cpu",
                     settle="5", min_free="0", base=base, base_how=how, fetch_timeout=bound, credit_branch=credit, request="w-hip-1")
        return subprocess.run([self.bash, "-c", script, "x", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def test_a_checkout_git_does_not_read_whole_is_refused_at_each_check(self) -> None:
        """ludics#2191: a path git could not list may be a change, and a failed read is no clean tree."""
        with contextlib.chdir(self.co):
            hook = Path(".github/fleet-loop-credit")
            hook.parent.mkdir()
            hook.write_text("#!/bin/sh\n", encoding="utf-8")
            hook.chmod(0o755)
            self.git("add", str(hook))
            self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "hook")
            self.sha = self.git("rev-parse", "HEAD")
        warned = f"TIP-RUN REFUSED: {self.co} on box has a status git cannot read whole (git exit 0: warning: could not open directory 'shut/')"
        for nth, after in enumerate((": a run over uncommitted changes verifies nothing", f" after checking out {self.sha}\n",
                                     " after the credit query\n"), 1):
            with self.subTest(nth=nth), git_warning_once(nth) as reads:
                done = self.far("main", "--tip", credit="main")
                self.assertEqual((done.returncode, reads()), (1, nth), done.stdout + done.stderr)
                self.assertIn(warned + after, done.stdout)
                self.assertFalse(self.seen.exists(), "the slot was never asked")
        with git_warning_once(4) as reads:
            done = self.far("main", "--tip", credit="main")
            self.assertEqual((done.returncode, reads()), (0, 3), done.stdout + done.stderr)
        self.seen.unlink()
        (self.co / "stray").touch()
        self.assertIn(f"{self.co} on box has uncommitted changes (1 path(s)): ", self.far("main", "--tip").stdout)
        (self.co / ".git" / "index").write_bytes(b"not an index")
        done = self.far("main", "--tip")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertRegex(done.stdout, r"has a status git cannot read whole \(git exit 128: .*index")

    def test_nested_project_cannot_supply_the_root_hook(self) -> None:
        from ludics.fleetworker import loopcredit

        nested = self.co / "inner"
        hook = nested / loopcredit.HOOK
        hook.parent.mkdir(parents=True)
        hook.write_text(f"#!/bin/sh\necho 'loop {self.sha} w-1'\n", encoding="utf-8")
        hook.chmod(0o755)
        with contextlib.chdir(nested):
            self.git("add", loopcredit.HOOK)
            self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "nested hook")
            self.assertIsNone(loopcredit.ask(self.git("rev-parse", "HEAD"), "main", "cc", self.sha, "w-1", ["cc"]))

    def test_credit_hook_accepts_only_a_bound_execution_with_exact_stdout(self) -> None:
        from ludics.fleetworker import loopcredit

        with contextlib.chdir(self.co):
            hook = Path(loopcredit.HOOK)
            hook.parent.mkdir()
            hook.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
            hook.chmod(0o755)
            self.git("add", str(hook))
            self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "hook")
            head = self.git("rev-parse", "HEAD")
            self.git("switch", "-qc", "side", self.sha)
            self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "--allow-empty", "-qm", "side")
            side = self.git("rev-parse", "HEAD")
            self.git("switch", "-q", "main")
            self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "merge", "-q", "--no-ff", "-m", "merge", "side")
            tip = self.git("rev-parse", "HEAD")

            def query(script: str) -> str | None:
                return loopcredit.ask(tip, "main", "cc", self.sha, "w-1", ["sh", "-c", script])

            line = f"loop {self.sha} w-1"
            self.assertEqual(query(f"echo '{line}'"), f"{self.sha} w-1")
            self.assertEqual(query(f"echo 'owed {side} worker:/runs/1'"), f"{side} worker:/runs/1")
            for script in ("true", f"echo '{line}'; exit 1", f"echo '{line}'; echo", f"printf '{line}'",
                           f"printf '{line}\\000\\n'", f"echo 'loop {self.sha} w-2'", f"echo 'owed {head} worker:/runs/1'",
                           f"echo 'owed {side} waiver'", f"echo 'owed {side} a:/run/1 b:/run/2'"):
                self.assertIsNone(query(script), script)
            with mock.patch.object(loopcredit, "BOUND", 0.1):
                self.assertIsNone(query(f"echo '{line}'; sleep 5"))
            self.git("replace", self.sha, tip)
            with mock.patch.dict(os.environ):
                os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
                self.assertIsNone(query(f"git diff --quiet {self.sha} {tip} && echo '{line}'"))
            hook.write_text(f"#!/bin/sh\necho '{line}'\n", encoding="utf-8")
            self.assertIsNone(query("true"), "a substitute hook cannot attest the tip")

    def test_an_unanswered_start_carries_the_wait_s_line_on_an_unwritable_run_directory(self) -> None:
        # THE LOST RESULT (ludics#1926): a slot whose log and pid could not be written answers nothing.
        shutil.copy(os.path.join(os.path.dirname(SCRIPT), "bg-run.sh"), self.tmp / "bg-run.sh")
        self.fw.write_text('#!/bin/sh\nd="$4/run-1"; mkdir -p "$d"; chmod 555 "$d"\nprintf \'%s\\n\' "$d"\n', encoding="utf-8")
        run_dir = self.tmp / "runs" / "run-1"
        done = self.far("main", "--base")
        self.addCleanup(run_dir.chmod, 0o755)
        if os.access(run_dir, os.W_OK):
            self.skipTest("a mode-555 directory is still writable here (root)")
        facts = tiprun.far_facts(done.stdout)
        self.assertEqual((facts["dir"], facts["slot"]), (str(run_dir), "unsettled"), done.stderr)
        self.assertRegex(facts["said"], r"^STARTING after [01] s of --within 0 \(the run directory is not writable, so")

    def test_a_stale_base_is_fetched_before_the_run_starts(self) -> None:
        self.assertNotEqual(self.stale, self.tip)
        done = self.far("main", "--tip")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.seen.read_text(encoding="utf-8").strip(), self.tip, "the command reads the remote's base")
        said = f"origin/main at {self.tip} (--tip), fetched from origin before the run; was {self.stale}"
        self.assertEqual(far_facts(done.stdout).get("base"), said)
        self.assertIn(f"TIP-RUN BASE box: {said}", done.stderr)
        self.assertEqual(far_facts(done.stdout).get("slot"), "held")
        self.assertEqual(self.git("-C", str(self.co), "rev-parse", "HEAD"), self.sha)

    def test_the_slot_is_told_whose_it_is(self) -> None:
        # ludics#2121: as batchlog.py reads it, with the slot's own flags before the command.
        told = self.tmp / "told"
        self.fw.write_text(self.fw.read_text(encoding="utf-8").replace("#!/bin/sh\n", "#!/bin/sh\n"
                           f"printf '%s' \"$FLEET_SLOT_LEG\" > {shlex.quote(str(told))}\n"), encoding="utf-8")
        done = self.far("main", "--tip")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with mock.patch.dict(os.environ, {batchlog.LEG_ENV: told.read_text(encoding="utf-8")}):
            line = batchlog.BatchLine("/x", "box", ["true"], "cpu", "", "")
        self.assertEqual(line.identity(), {"request": "w-hip-1", "command": "true", "checkout": str(self.co), "cwd": str(self.co),
                                           "kind": "cpu"})
        self.assertTrue(line.ran(), "the command is the run: no mark says whether it started")

    def test_with_no_base_named_origin_head_s_branch_is_fetched(self) -> None:
        done = self.far()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(far_facts(done.stdout).get("base"),
                         f"origin/main at {self.tip} (origin/HEAD), fetched from origin before the run; was {self.stale}")
        self.assertEqual(self.seen.read_text(encoding="utf-8").strip(), self.tip)

    def test_no_origin_head_and_no_base_named_warns_and_runs(self) -> None:
        self.git("-C", str(self.co), "remote", "set-head", "origin", "--delete")
        done = self.far()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(far_facts(done.stdout).get("base", "").startswith("WARNING: no base fetched: "), done.stdout)
        self.assertEqual(self.seen.read_text(encoding="utf-8").strip(), self.stale)

    def test_a_failed_base_fetch_refuses_before_anything_runs(self) -> None:
        self.git("-C", str(self.co), "checkout", "-q", "-b", "other")  # HEAD stays a branch: no checkout moved it
        for base in ("no-such-1067", "main"):
            with self.subTest(base=base):
                if base == "main":
                    self.git("-C", str(self.co), "remote", "set-url", "origin", str(self.tmp / "gone.git"))
                done = self.far(base, "--base")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                refused = [line for line in done.stdout.split("\n") if line.startswith("TIP-RUN REFUSED: ")]
                self.assertEqual(len(refused), 1, done.stdout)
                self.assertIn(f"git fetch origin {base} (the base, --base) in {self.co} on box failed", refused[0])
                self.assertNotIn("dir=", done.stdout)
                self.assertFalse(self.seen.exists(), "the slot was never asked")
                self.assertFalse((self.tmp / "runs").exists())
                self.assertEqual(self.git("-C", str(self.co), "symbolic-ref", "HEAD"), "refs/heads/other")
                self.assertEqual(self.git("-C", str(self.co), "rev-parse", "origin/main"), self.stale)


    def test_both_fetches_are_bounded_by_the_knob_and_a_cut_one_names_it(self) -> None:
        bounds = self.tmp / "bounds"
        # `bounded`, recording its bound: the commit is not in the checkout yet, so both fetches run.
        record = f'bounded() {{ printf \'%s\\n\' "$1" >> {shlex.quote(str(bounds))}; shift; "$@"; }}\n'
        cut = 'bounded() { return 124; }\n'  # every fetch reaches its bound
        for sha, words in ((self.tip, f"git fetch origin in {self.co} on box did not finish in 7s (FLEET_FETCH_TIMEOUT)"),
                           (self.stale, f"git fetch origin main (the base, --tip) in {self.co} on box did not finish in 7s"
                                        " (FLEET_FETCH_TIMEOUT)")):
            with self.subTest(sha=sha):
                self.sha = sha
                done = self.far("main", "--tip", "7", cut)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"TIP-RUN REFUSED: {words}", done.stdout)
                self.assertFalse(self.seen.exists(), "the slot was never asked")
        self.sha = self.tip
        done = self.far("main", "--tip", "7", record)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(bounds.read_text(encoding="utf-8").split(), ["7", "7"], "the commit's fetch, then the base's")
        self.assertEqual(self.seen.read_text(encoding="utf-8").strip(), self.tip)


class Wait(unittest.TestCase):
    """--wait <id>: the run's box, directory and SHA come off the record, never from the caller."""

    def test_only_the_record_a_start_writes_is_a_run_to_wait_on(self) -> None:
        self.assertEqual(started_run(running()), ("rog-nv-linux", "/s/tip-runs/run-3", SHA))
        for record, want in [
            (running(handle="bg-run:minix-amd-linux:/s/run-3"), "not bg-run:rog-nv-linux:<dir>"),
            (running(handle="bg-run:rog-nv-linux:s/run-3"), "not bg-run:rog-nv-linux:<dir>"),
            (running(handle="test-run:run-3"), "not bg-run:rog-nv-linux:<dir>"),
            (running(handle=None), "null"),
            (running(observed_sha=SHA[:12]), "not one full SHA"),
        ]:
            self.assertIn(want, str(started_run(record)), record)

    def test_the_concluded_line(self) -> None:
        self.assertEqual(concluded_line(running(state="concluded", verdict="fail")),
                         f"TIP-RUN CONCLUDED w-gpu-rog-1 fail rog-nv-linux {SHA} /s/tip-runs/run-3")
        bare = {"request_id": "w-gpu-rog-2", "state": "concluded", "verdict": "not-launched", "request": {"execution_host": "h"}}
        self.assertEqual(concluded_line(bare), "TIP-RUN CONCLUDED w-gpu-rog-2 not-launched h - -")

    def wait(self, records: list[list[dict[str, Any]]], far: Done | None, conclude_rc: int = 0,
             args: tuple[str, ...] = ()) -> tuple[int, str, list[list[str]], list[list[str]]]:
        cfg = load_config(SCRIPT, {}, host="h")
        reads = iter(records)
        far_calls: list[list[str]] = []
        worker_calls: list[list[str]] = []

        def far_side(_cfg: object, box: str, script: str, argv: list[str], *, capture: bool = False,
                     execs_reader: bool = False) -> Done:
            self.assertEqual(box, "rog-nv-linux")
            self.assertIn("bash -s -- wait", script)
            far_calls.append(argv)
            assert far is not None, "the box was read"
            return far

        def worker(_cfg: object, argv: list[str], body: dict[str, Any] | None = None, *, verb: str = "TIP-RUN",
                   refusal: list[str] | None = None) -> int:
            worker_calls.append(argv)
            return conclude_rc

        def listing(_cfg: object) -> Done:
            return Done(0, json.dumps(next(reads)))

        out = io.StringIO()
        with mock.patch.object(tiprun, "listing", side_effect=listing), \
                mock.patch.object(tiprun, "run_on", side_effect=far_side), \
                mock.patch.object(tiprun, "fleet_worker", side_effect=worker), \
                mock.patch.object(tiprun, "read_halt", return_value=None), \
                contextlib.redirect_stdout(out):
            rc = tiprun.cmd_tip_run(cfg, ["--wait", "w-gpu-rog-1", *args])
        return rc, out.getvalue(), far_calls, worker_calls

    def test_a_finished_run_is_concluded_from_its_record(self) -> None:
        rc, out, far, worker = self.wait([[running()], [running(state="concluded", verdict="pass")]], Done(0, "rc=0\n"),
                                         args=("--within", "30"))
        self.assertEqual(rc, 0)
        [given] = [sent(args)[0] for args in far]
        self.assertEqual((given["dir"], given["within"]), ("/s/tip-runs/run-3", "30"))
        self.assertEqual(worker, [["execution", "conclude", "--from-bg-run", "/s/tip-runs/run-3", "--request", "w-gpu-rog-1",
                                   "--sha", SHA, "--box", "rog-nv-linux"]])
        self.assertEqual(out, f"TIP-RUN CONCLUDED w-gpu-rog-1 pass rog-nv-linux {SHA} /s/tip-runs/run-3\n")

    def test_a_run_that_finished_earlier_is_concluded_too(self) -> None:
        # A re-issued wait on a run long done says so after the word (ludics-lite#816); the word decides.
        rc, out, _, worker = self.wait([[running()], [running(state="concluded", verdict="pass")]],
                                       Done(0, "rc=0 (finished earlier, at 2026-10-28T15:04:05Z)\n"))
        self.assertEqual((rc, len(worker)), (0, 1))
        self.assertIn("TIP-RUN CONCLUDED w-gpu-rog-1 pass", out)

    def test_a_stopped_run_is_concluded_too(self) -> None:
        rc, out, _, worker = self.wait([[running()], [running(state="concluded", verdict="cancelled")]],
                                       Done(7, "STOPPED /s/tip-runs/run-3\n"))
        self.assertEqual((rc, len(worker)), (0, 1))
        self.assertIn("TIP-RUN CONCLUDED w-gpu-rog-1 cancelled", out)

    def test_a_running_run_is_reissued_and_concludes_nothing(self) -> None:
        rc, out, far, worker = self.wait([[running()]], Done(3, "RUNNING after 480 s of --within 480\n"))
        self.assertEqual((rc, worker), (3, []))
        [given] = [sent(args)[0] for args in far]
        self.assertEqual((given["dir"], given["within"]), ("/s/tip-runs/run-3", str(tiprun.WITHIN)))
        self.assertEqual(out, "TIP-RUN RUNNING w-gpu-rog-1 rog-nv-linux /s/tip-runs/run-3: RUNNING after 480 s of --within 480\n")

    def test_the_far_side_reads_bg_run_from_the_script_with_no_here_document(self) -> None:
        # THE LOST RESULT: bash may keep a here-document in a file, which a full disk denies.
        self.assertNotIn("<<", tiprun.WAIT_HEAD)
        with tempfile.TemporaryDirectory() as d:
            Path(d, "rc").write_text("7\n")
            script = NAMED_ARGS + tiprun.WAIT_HEAD + bg_run_source(os.path.join(os.path.dirname(SCRIPT), "bg-run.sh"))
            done = subprocess.run([FarBase.bash, "-s", "--", *words(tiprun.WAIT_ARGS, dir=d, within="0")], input=script, capture_output=True, text=True)
        self.assertRegex(done.stdout, r"\Arc=7 \(finished earlier.*\)\n\Z")
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    @unittest.skipUnless(os.path.exists("/dev/stdin"), "no /dev/stdin to look at")
    def test_a_local_far_side_reads_the_script_from_a_pipe(self) -> None:
        # Bash 3.2 loses its place in a file at WAIT_HEAD's exec, and a newer bash does not: so the case asks
        # what the exec'd bash reads, which no bash version hides.
        cfg = load_config(SCRIPT, {"FLEET_LOCAL_BOX": "hub"}, host="h")
        with tempfile.TemporaryDirectory() as d:
            probe = Path(d, "bg-run.sh")
            probe.write_text("[ -f /dev/stdin ] && echo file || echo pipe\n")
            record = running(handle=f"bg-run:hub:{d}")
            record["request"]["execution_host"] = "hub"
            with mock.patch.object(tiprun, "listing", return_value=Done(0, json.dumps([record]))), \
                    mock.patch.object(tiprun, "bg_run_path", return_value=str(probe)), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(tiprun.cmd_tip_run(cfg, ["--wait", "w-gpu-rog-1"]), 4)
        self.assertIn(f"bg-run.sh wait on {d} on hub said 'pipe' (exit 0)", out.getvalue())

    def test_an_unread_registry_names_the_anchor_s_full_volume(self) -> None:
        # The far side itself, over a stand-in df: its device name holds a blank.
        cfg = load_config(SCRIPT, {"FLEET_ANCHOR": "local"}, host="h")
        with tempfile.TemporaryDirectory() as d:
            df = Path(d, "df")
            df.write_text('#!/bin/sh\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
                          'case "$2" in /tmp) room=$ROOM ;; *) room=99999 ;; esac\necho "map disk 9 5 $room 100% /a b"\n')
            df.chmod(0o755)
            for room, want in (("0", "the volume of /tmp on local is full (0 KiB available)"), ("-8", "(0 KiB available)"),
                               ("1023", "(1023 KiB available)"), ("1024", ""), ("-", "")):
                with self.subTest(room=room), \
                        mock.patch.dict(os.environ, {"PATH": f"{d}:{os.environ['PATH']}", "ROOM": room}), \
                        mock.patch.object(tiprun, "listing", return_value=Done(1, "")), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(tiprun.cmd_tip_run(cfg, ["--wait", "w-gpu-rog-1"]), 4)
                said = "TIP-RUN UNKNOWN w-gpu-rog-1: the anchor's registry could not be read (exit 1)"
                self.assertTrue(out.getvalue().startswith(said), out.getvalue())
                if want:
                    self.assertIn(want, out.getvalue())
                    # What df read and what it may mean, never that it is why the read failed.
                    self.assertTrue(out.getvalue().endswith(
                        " KiB available), and a run whose directory is on it may have lost its result; nothing waited on\n"))
                else:
                    self.assertEqual(out.getvalue(), said + "; nothing waited on\n")

    def test_a_lost_result_is_passed_on_with_its_reason(self) -> None:
        why = "DIED (the run directory is on a full volume (0 KiB available), so)"
        rc, out, _, worker = self.wait([[running()]], Done(5, why + "\n"))
        self.assertEqual((rc, worker), (4, []))
        self.assertIn(why, out)

    def test_any_other_answer_concludes_nothing(self) -> None:
        # A line whose first word is no verdict, or not the exit's, is read by ludics.bgrun as none
        # (ludics-lite#826): an `rc=` with no status, a word that only starts like one.
        for far in (Done(5, "DIED: pid 4 gone\n"), Done(4, "STARTING after 0 s\n"), Done(255, ""), Done(0, "RUNNING\n"),
                    Done(0, "rc=x\n"), Done(0, "rc=\n"), Done(3, "RUNNING: after 1 s\n"), Done(7, "STOPPEDX\n"),
                    Done(1, "TIP-RUN REFUSED: no run directory /s/tip-runs/run-3 on rog-nv-linux\n")):
            rc, out, _, worker = self.wait([[running()]], far)
            self.assertEqual((rc, worker), (4, []), far)
            self.assertIn("TIP-RUN UNKNOWN w-gpu-rog-1: ", out, far)

    def test_a_conclusion_that_did_not_land_is_unknown(self) -> None:
        rc, out, _, worker = self.wait([[running()]], Done(0, "rc=1\n"), conclude_rc=4)
        self.assertEqual((rc, len(worker)), (4, 1))
        self.assertIn("its conclusion is not confirmed (above); re-issue the wait", out)

    def test_a_concluded_record_is_read_again_and_no_box_is(self) -> None:
        rc, out, far, worker = self.wait([[running(state="concluded", verdict="fail")]], None)
        self.assertEqual((rc, far, worker), (0, [], []))
        self.assertIn("TIP-RUN CONCLUDED w-gpu-rog-1 fail", out)

    def test_tip_adds_the_loops_next_move(self) -> None:
        done = running(state="concluded", verdict="pass", request={"execution_host": "rog-nv-linux", "repository": "o/r"})
        other = "b" * 40
        for head, want in [(other, f"TIP-RUN TIP main {other} moved"), (SHA, f"TIP-RUN TIP main {SHA} current"),
                           (("EXECUTION UNVERIFIED github.com: x", 4), "TIP-RUN TIP main - unread: EXECUTION UNVERIFIED github.com: x")]:
            with mock.patch.object(tiprun.revision, "branch_head", return_value=head) as read:
                rc, out, far, _ = self.wait([[done]], None, args=("--tip", "main"))
            self.assertEqual((rc, far), (0, []), head)
            self.assertEqual(read.call_args.args[:2], ("o/r", "main"))
            self.assertEqual(out.splitlines()[-1], want)
        with mock.patch.object(tiprun.revision, "branch_head", side_effect=AssertionError("GitHub was asked")):
            rc, out, _, _ = self.wait([[running()]], Done(3, "RUNNING after 1 s of --within 1\n"), args=("--tip", "main"))
        self.assertEqual(rc, 3, "a run still going has no next move")

    def test_records_no_start_wrote_are_refused(self) -> None:
        for records, want in [
            ([], "the registry holds no such request"),
            ([running(state="uncertain")], "it is uncertain, not a run tip-run started"),
            ([running(handle="bg-run:minix-amd-linux:/s/run-3")], "not bg-run:rog-nv-linux:<dir>"),
        ]:
            rc, out, far, worker = self.wait([records], None)
            self.assertEqual((rc, far, worker), (1, [], []), records)
            self.assertIn(want, out, records)


class HaltNote(unittest.TestCase):
    """THE HALT NOTE (ludics#1064): a red --wait concludes under a halt says how it matches the halt's
    reason, and nothing else changes; what is not read notes nothing."""

    OTHER = "b" * 40
    reads = 0  # how many times the last wait read the halt

    def red(self, verdict: str = "fail") -> dict[str, Any]:
        return running(state="concluded", verdict=verdict,
                       request={"execution_host": "rog-nv-linux", "repository": "o/r"})

    def wait(self, record: dict[str, Any], halt: Any, named: Any = frozenset(), compare: Any = (0, "diverged"),
             args: tuple[str, ...] = ()) -> tuple[int, str, str, list[list[str]], list[list[str]]]:
        """--wait on a concluded record: the halt read, the log read and GitHub's compare stand in."""
        cfg = load_config(SCRIPT, {}, host="h")
        logs: list[list[str]] = []
        gh: list[list[str]] = []

        def log_names(_cfg: object, box: str, run_dir: str, names: list[str]) -> Any:
            logs.append([box, run_dir, *names])
            return set(named) if not isinstance(named, str) else named

        def run_tool(name: str, argv: list[str], **_: object) -> Any:
            self.assertEqual(name, "gh")
            gh.append(argv)
            rc, said = compare
            return tiprun.proc.Completed(rc, said + "\n" if rc == 0 else "", "" if rc == 0 else said + "\n")

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tiprun, "listing", return_value=Done(0, json.dumps([record]))), \
                mock.patch.object(tiprun, "run_on", side_effect=AssertionError("a box was read")), \
                mock.patch.object(tiprun, "read_halt", return_value=halt) as read, \
                mock.patch.object(tiprun, "log_names", side_effect=log_names), \
                mock.patch.object(tiprun.proc, "run_tool", side_effect=run_tool), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tiprun.cmd_tip_run(cfg, ["--wait", "w-gpu-rog-1", *args])
        self.reads = read.call_count
        return rc, out.getvalue(), err.getvalue(), logs, gh

    def test_the_reason_s_two_shapes_and_no_other_words(self) -> None:
        reason = ("cc red at 67203021, rerun pending; test=golden_einsum stale (owned by t1904),"
                  " (test=test/ops/foo.ml. xtest=no test=golden_einsum origin/abcdef12 deadbeefcafe0123x 1234567")
        self.assertEqual(tiprun.halt_shapes(reason),
                         (["67203021", "abcdef12", "1234567"], ["golden_einsum", "test/ops/foo.ml"]))
        self.assertEqual(tiprun.halt_shapes("ABCDEF12 abcdef1 " + "a" * 41 + " test= test=."), (["abcdef1"], []))

    def test_a_red_whose_log_names_the_halt_s_test_is_noted(self) -> None:
        reason = f"cuda red at {self.OTHER[:8]}, test=golden_einsum stale, owned by t1904"
        rc, out, _, logs, gh = self.wait(self.red(), reason, named={"golden_einsum"})
        self.assertEqual(rc, 0, "a note changes no exit status")
        self.assertEqual(logs, [["rog-nv-linux", "/s/tip-runs/run-3", "golden_einsum"]], "the log is read on the run's box")
        self.assertEqual(gh, [["api", "--hostname", "github.com", f"repos/o/r/compare/{self.OTHER[:8]}...{SHA}", "-q", ".status"]])
        self.assertEqual(out.splitlines(), [
            f"TIP-RUN CONCLUDED w-gpu-rog-1 fail rog-nv-linux {SHA} /s/tip-runs/run-3",
            "TIP-RUN HALT w-gpu-rog-1 matches the standing halt: its log names test=golden_einsum, which the reason names;"
            f" the halt's reason: {reason}"])

    def test_a_red_at_or_past_the_halt_s_commit_is_noted(self) -> None:
        rc, out, _, _, gh = self.wait(self.red("timeout"), f"red at {SHA[:8]}, rerun pending")
        self.assertEqual((rc, gh), (0, []), "a red at the commit asks GitHub nothing")
        self.assertIn(f"matches the standing halt: its commit {SHA} is {SHA[:8]}, which the reason names; the halt's", out)
        rc, out, _, _, _ = self.wait(self.red(), f"red at {self.OTHER[:8]}, test=gold", named=set(), compare=(0, "ahead"))
        self.assertEqual(out.splitlines()[-1],
                         f"TIP-RUN HALT w-gpu-rog-1 matches the standing halt: its commit {SHA} descends from {self.OTHER[:8]},"
                         " which the reason names (inside the halt's span); its log does not name test=gold;"
                         f" the halt's reason: red at {self.OTHER[:8]}, test=gold")

    def test_a_reason_of_several_lines_is_read_whole_and_noted_on_one_line(self) -> None:
        out = self.wait(self.red(), f"red at {SHA[:8]}\nowner t42")[1]
        self.assertIn(f"its commit {SHA} is {SHA[:8]}, which the reason names; the halt's reason: red at {SHA[:8]}\\u000aowner t42\n", out)

    def test_a_red_outside_the_halt_s_match_is_not_noted(self) -> None:
        for compare in ((0, "diverged"), (0, "behind")):
            rc, out, err, logs, _ = self.wait(self.red(), f"red at {self.OTHER[:8]}, test=golden_einsum", compare=compare)
            self.assertEqual(rc, 0)
            self.assertEqual(len(logs), 1)
            self.assertNotIn("TIP-RUN HALT", out, compare)
            self.assertEqual(err, "", compare)
        rc, out, _, _, _ = self.wait(self.red(), "a red with no commit and no test=")
        self.assertNotIn("TIP-RUN HALT", out)

    def test_a_green_is_never_noted(self) -> None:
        for verdict in ("pass", "cancelled", "not-launched"):
            record = {**self.red(), "verdict": verdict}
            rc, out, _, logs, gh = self.wait(record, f"red at {SHA[:8]}, test=golden_einsum", named={"golden_einsum"})
            self.assertEqual((rc, logs, gh, self.reads), (0, [], [], 0), verdict)
            self.assertNotIn("TIP-RUN HALT", out, verdict)

    def test_no_halt_or_an_unreadable_one_gives_no_note(self) -> None:
        rc, out, err, logs, _ = self.wait(self.red(), None)
        self.assertEqual((rc, logs, err), (0, [], ""))
        self.assertNotIn("TIP-RUN HALT", out)
        rc, out, err, logs, _ = self.wait(self.red(), ("the anchor mac-studio did not answer",))
        self.assertEqual((rc, logs), (0, []))
        self.assertNotIn("TIP-RUN HALT", out)
        self.assertIn("TIP-RUN NOTE w-gpu-rog-1: the halt could not be read (the anchor mac-studio did not answer)", err)

    def test_what_is_not_read_notes_nothing_of_that_shape(self) -> None:
        reason = f"red at {self.OTHER[:8]}, test=golden_einsum"
        rc, out, err, _, _ = self.wait(self.red(), reason, named="rog-nv-linux did not answer", compare=(1, "HTTP 502"))
        self.assertEqual(rc, 0)
        self.assertNotIn("TIP-RUN HALT", out)
        self.assertIn(f"whether {SHA} descends from {self.OTHER[:8]} (the halt's reason names it) is unread: GitHub's compare"
                      " answered 'HTTP 502'", err)
        self.assertIn("whether its log names test=golden_einsum (the halt's reason does) is unread: rog-nv-linux did not answer", err)
        rc, out, _, _, _ = self.wait(self.red(), reason, named={"golden_einsum"}, compare=(1, "HTTP 502"))
        self.assertIn("matches the standing halt: its log names test=golden_einsum", out, "the other shape still matches")
        rc, out, err, logs, _ = self.wait({**self.red(), "handle": "test-run:x"}, reason, named={"golden_einsum"})
        self.assertEqual(logs, [])
        self.assertNotIn("TIP-RUN HALT", out)
        self.assertIn('is unread: its handle is "test-run:x", not bg-run:<box>:<dir>', err)
        rc, out, err, _, gh = self.wait({**self.red(), "observed_sha": None}, f"red at {SHA[:8]}")
        self.assertEqual((rc, gh), (0, []))
        self.assertNotIn("TIP-RUN HALT", out)
        self.assertIn("its observed_sha is null, not one full SHA", err)

    def test_the_note_precedes_the_loop_s_next_move(self) -> None:
        with mock.patch.object(tiprun.revision, "branch_head", return_value=SHA):
            rc, out, _, _, _ = self.wait(self.red(), f"red at {SHA[:8]}", args=("--tip", "main"))
        self.assertEqual(rc, 0)
        self.assertEqual([line.split(" ")[1] for line in out.splitlines()], ["CONCLUDED", "HALT", "TIP"])

    def test_the_halt_is_read_as_the_registry_reads_its_marker(self) -> None:
        cfg = dataclasses.replace(load_config(SCRIPT, {}, host="h"), anchor="mac-studio")
        for done, want in [
            (Done(0, "halt=0\n"), None),
            (Done(0, "halt=1\n2026-11-11T00:00:00Z id=g1 cc red at 67203021, rerun pending\n"), "cc red at 67203021, rerun pending"),
            (Done(0, "halt=1\nlegacy first line\nupdate 2026-11-11T00:00:00Z test=x owned\n"), "test=x owned"),
            (Done(255, ""), ("the anchor mac-studio did not answer",)),
            (Done(0, "halt=1\n\n"), ("the marker on the anchor mac-studio states no halt the registry would read",)),
            (Done(0, "halt=unread\n"), ("the marker on the anchor mac-studio is there but cannot be read",)),
            (Done(2, "halt=0\n"), ("an unreadable answer from the anchor mac-studio (exit 2)",)),
            (Done(0, "launches open\n"), ("an unreadable answer from the anchor mac-studio (exit 0)",)),
        ]:
            with mock.patch.object(tiprun, "run_on", return_value=done) as far:
                got = tiprun.read_halt(cfg)
            self.assertEqual(got, want, done)
            self.assertEqual(far.call_args.args[1], "mac-studio")
            self.assertIn(tiprun.HALT_READ, far.call_args.args[2])

    def test_the_anchor_s_marker_is_absent_only_when_nothing_is_there(self) -> None:
        # Exercise both consumers with the same filesystem shapes. Kill the process group on
        # timeout: a regressed FIFO read can leave cat running beneath a command substitution.
        marker = "2026-11-11T00:00:00Z id=g1 red at 67203021\n"
        bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"
        for shape in ("absent", "valid", "fifo", "directory", "dangling", "looping", "unreadable"):
            if shape == "unreadable" and os.geteuid() == 0:
                continue  # root can read mode-000 files; ordinary CI and fleet users cannot
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                halt = state / "HALT"
                # Record cat calls: cat(directory) already fails, so output alone cannot prove
                # the regular-file guard ran before attempting to open a special file.
                bindir = state / "bin"
                bindir.mkdir()
                called = state / "cat-called"
                cat = bindir / "cat"
                cat.write_text("#!/bin/sh\nprintf '%s\\n' called > " + shlex.quote(str(called)) +
                               "\nexec " + shlex.quote(shutil.which("cat") or "/bin/cat") + ' "$@"\n', encoding="utf-8")
                cat.chmod(0o755)
                if shape in ("valid", "unreadable"):
                    halt.write_text(marker, encoding="utf-8")
                    if shape == "unreadable":
                        halt.chmod(0)
                elif shape == "fifo":
                    os.mkfifo(halt)
                elif shape == "directory":
                    halt.mkdir()
                elif shape in ("dangling", "looping"):
                    halt.symlink_to("nowhere" if shape == "dangling" else "HALT")
                try:
                    for consumer, script in (("tiprun", NAMED_ARGS + tiprun.HALT_READ), ("lease", lease.HALTED)):
                        with self.subTest(shape=shape, consumer=consumer):
                            called.unlink(missing_ok=True)
                            with subprocess.Popen(
                                [bash, "-c", script, "x", *(words(tiprun.HALT_READ_ARGS) if consumer == "tiprun" else [])],
                                env={**os.environ, "ANCHOR_STATE": str(state), "BOX": "test",
                                                             "PATH": str(bindir) + os.pathsep + os.environ["PATH"]},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                            ) as proc:
                                try:
                                    out, err = proc.communicate(timeout=2)
                                except subprocess.TimeoutExpired:
                                    os.killpg(proc.pid, signal.SIGKILL)
                                    proc.communicate()
                                    self.fail("HALT read blocked past its two-second bound")
                                if shape in ("fifo", "directory"):
                                    self.assertFalse(called.exists(), "non-regular HALT must be refused before cat")
                                if consumer == "tiprun":
                                    want = ("halt=0\n" if shape == "absent" else
                                            "halt=1\n" + marker if shape == "valid" else "halt=unread\n")
                                    self.assertEqual((proc.returncode, out, err), (0, want, ""))
                                else:
                                    want = ("launches open\n" if shape == "absent" else
                                            "HALTED fleet-wide " + marker if shape == "valid" else
                                            "HALTED: cannot read HALT on test; launches refused\n")
                                    self.assertEqual((proc.returncode, out, err), (0 if shape == "absent" else 1, want, ""))
                finally:
                    if shape == "unreadable":
                        halt.chmod(0o644)

    def test_the_log_is_read_for_whole_names(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = Path(tmp.name) / "log"
        log.write_text("EXECUTION SLOT box: slot 1 of 1 held for: x\nFAILED golden_einsum (diff in test/ops/foo.ml)\n"
                       "ok golden_einsum2\nexit: 1\n", encoding="utf-8")
        bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"
        names = ["golden_einsum", "test/ops/foo.ml", "golden_einsum2x", "einsum", "golden"]
        done = subprocess.run([bash, "-c", NAMED_ARGS + tiprun.LOG_NAMES, "x", *words(tiprun.LOG_NAMES_ARGS, *names, log=str(log))], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        self.assertEqual(done.stdout.splitlines(), ["log=1", "named=golden_einsum", "named=test/ops/foo.ml"])
        done = subprocess.run([bash, "-c", NAMED_ARGS + tiprun.LOG_NAMES, "x",
                               *words(tiprun.LOG_NAMES_ARGS, "golden_einsum", log=str(log) + ".gone")], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        self.assertEqual(done.stdout, "log=0\n")

    def test_the_lines_a_loops_pattern_names_are_read_off_the_log(self) -> None:
        """waveloop.py's THE RED LINES (ludics#1967): the real far-side read, the box a local bash."""
        bash = "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "bash"

        def far(_cfg: object, _box: str, script: str, args: list[str], **_: Any) -> Done:
            ran = subprocess.run([bash, "-c", script, "x", *args], capture_output=True, stdin=subprocess.DEVNULL)
            return Done(ran.returncode, ran.stdout.decode())  # no text mode, which rewrites a CR

        with (tempfile.TemporaryDirectory() as tmp, mock.patch.object(tiprun, "run_on", side_effect=far),
              mock.patch.object(tiprun, "prelude", return_value=NAMED_ARGS)):
            cfg = load_config(SCRIPT, {"HOME": tmp})
            self.assertEqual(tiprun.red_lines(cfg, "rog", tmp, "^FAIL"), f"no log {tmp}/log on rog")
            Path(tmp, "log").write_text("ok a\nFAIL:  b\nFAIL: b\n  FAIL inner\n1/9\r2/9\r3/9 done\nFAIL: c (x.ml)\n", encoding="utf-8", newline="")
            self.assertEqual(tiprun.red_lines(cfg, "rog", tmp, "^FAIL: "), ["FAIL: b", "FAIL: c (x.ml)"])
            self.assertEqual(tiprun.red_lines(cfg, "rog", tmp, "done$"), ["1/9 2/9 3/9 done"])
            self.assertEqual(tiprun.red_lines(cfg, "rog", tmp, "-none|^never"), [])
            self.assertIn("grep could not read the log or the pattern on rog", tiprun.red_lines(cfg, "rog", tmp, "("))
        with mock.patch.object(tiprun, "run_on", return_value=Done(UNREACHABLE, "")):
            self.assertEqual(tiprun.red_lines(cfg, "rog", "/r", "x"), "rog did not answer")


if __name__ == "__main__":
    unittest.main()

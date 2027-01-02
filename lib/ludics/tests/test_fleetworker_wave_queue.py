"""Driver placement and launch queue."""

import contextlib
import dataclasses
import io
import json
import os
import shutil
import subprocess
import unittest
from collections.abc import Callable, Sequence
from typing import Any
from unittest import mock

from ludics.fleetworker import (
    assign, batchlog, boardstore, execution, placement, registry, revision, runtimes, sshlog, wave, wavedrive, wavelaunch, waveprep, waveunprep,
)
from ludics.fleetworker.config import Config, load_config
from ludics.fleetworker.transport import Done
from ludics.tests.test_fleetworker_registry import registry_call, request
from ludics.tests.test_prreview_base import ADVISORY, MAC, UBUNTU, base_run, gate_stub, job, pushless_world, runs, undated_tip_report, undated_tip_world, world
from ludics.tests.wave_harness import A, B, C, DriveCase, MIXED, SCRIPT, WaveDirCase, captured, git, row, wave_data
from ludics.tests.wave_harness import setUpModule as setUpModule


class Places(WaveDirCase):
    """THE PLACEMENT's facts (ludics#1694): the wave file's ``places`` and the project's
    ``.github/fleet-placement`` at origin/<MAIN>."""

    def test_places_resolve_each_boxs_one_clone(self) -> None:
        good = wave_data("/tmp/x")
        parsed = wave.parse_wave("/tmp/x/wave.json", {**good, "places": {
            "gpu-box": {"needs": ["cc", "cuda"]}, "mac": {"needs": ["cc"]},
            "minix": {"needs": ["cc"], "checkout": "/srv/m/"}, "rog": {"needs": ["cc"], "checkout": "/tmp/x/repo"}}})
        self.assertEqual({box: (p.needs, p.checkout) for box, p in parsed.places.items()},
                         {"gpu-box": (("cc", "cuda"), "/home/u/repo"), "mac": (("cc",), "/tmp/x/repo"),
                          "minix": (("cc",), "/srv/m"), "rog": (("cc",), "/tmp/x/repo")})
        cases: list[tuple[dict[str, Any], str]] = [({"minix": {"needs": ["cc"]}}, "places.minix.checkout is required"),
                             ({"gpu-box": {"needs": ["cc"], "checkout": "/other"}}, "names two clones for gpu-box"),
                             ({"mac": {"needs": ["cc"], "checkout": "/other"}}, "names two clones for mac"),
                             ({"minix": {"needs": [], "checkout": "/m"}}, "non-empty list of need names"),
                             ({"minix": {"needs": ["c c"], "checkout": "/m"}}, "non-empty list of need names"),
                             ({"minix": {"needs": ["cc", "cc"], "checkout": "/m"}}, "names a need twice"),
                             ({"minix": {"needs": ["cc"], "checkout": "/m", "order": 1}}, "unknown key(s) order"),
                             ({"minix": {"needs": ["cc"], "checkout": "/srv/./m"}}, "is not spelled canonically"),
                             ({"minix": {"needs": ["cc"], "checkout": "//srv/m"}}, "is not spelled canonically")]
        for places, word in cases:
            with self.subTest(word):
                with self.assertRaises(ValueError) as caught:
                    wave.parse_wave("/tmp/x/wave.json", {**good, "places": places})
                self.assertIn(word, str(caught.exception))

    def commit(self, text: str | None, *, push: bool = True, mode: str = "file") -> None:
        repo = os.path.join(self.dir, "repo")
        target = os.path.join(repo, ".github", "fleet-placement")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if mode == "link":
            os.symlink("elsewhere", target)
        else:
            with open(target, "w", newline="") as f:
                f.write(text or "")
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "order")
        if push:
            git("-C", repo, "push", "-q", "origin", "main")

    def order(self) -> placement.Order:
        return placement.project_order(os.path.join(self.dir, "repo"), "main")

    def test_the_project_order_is_read_at_origin_main_alone(self) -> None:
        absent = self.order()
        self.assertEqual((absent.needs, absent.problem), ({}, ""))
        self.assertIn("no .github/fleet-placement at origin/main", absent.source)
        self.commit("# OCANNL's full cc suite: tuf last\n\n  need cc-full rog minix mac-studio tuf\nneed cuda rog\n")
        self.assertEqual(self.order().needs, {"cc-full": ["rog", "minix", "mac-studio", "tuf"], "cuda": ["rog"]})
        self.commit("need cc-full tuf rog\n", push=False)  # a branch's edit: never read
        self.assertEqual(self.order().needs["cc-full"], ["rog", "minix", "mac-studio", "tuf"])
        self.assertIn("name no MAIN", placement.project_order(os.path.join(self.dir, "repo"), "").problem)

    def test_a_malformed_order_is_a_problem_never_an_absent_file(self) -> None:
        for text, word in (("need cc\n", "line 1 is not `need <name> <box>...`"),
                           ("prefer cc rog\n", "line 1 is not"),
                           ("need cc rog # tuf last\n", "line 1 is not"),
                           ("need cc rog\nneed cc tuf\n", "line 2 names need cc a second time"),
                           ("need cc rog rog\n", "names a box twice"),
                           ("need cc rog\r\n", "a NUL or CR byte"),
                           ("\u00a0\n", "line 1 is not"), ("need\u00a0cc rog\n", "line 1 is not")):
            with self.subTest(text=text):
                got = placement.parse_order(text, "the file")
                self.assertEqual(got.needs, {})
                self.assertIn(word, got.problem)
        self.commit(None, mode="link")
        self.assertIn("is no regular file (mode 120000", self.order().problem)

    def test_a_placed_worktree_index_skips_every_spelling_of_a_held_one(self) -> None:
        held = [{"state": "running", "checkout": "/srv/r-placed/root-w869-1/", "request": {"execution_host": "rog"}},
                {"state": "launching", "checkout": "/SRV/r-placed/root-w869-2", "request": {"execution_host": "rog"}},
                {"state": "concluded", "checkout": "/srv/r-placed/root-w869-3", "request": {"execution_host": "rog"}},
                {"state": "running", "checkout": "/srv/r-placed/root-w869-3", "request": {"execution_host": "tuf"}}]
        self.assertEqual(placement.worktree_index(held, "rog", "/srv/r", "/root/w869", []), 3)
        self.assertEqual(placement.placed_worktree("/srv/r/", "/root/w869", 3), "/srv/r-placed/root-w869-3")

    def test_candidates_rank_the_eligible_boxes_by_the_order_then_the_roster(self) -> None:
        places = {"mac": ("metal",), "rog": ("cc", "cuda"), "minix": ("cc",), "tuf": ("cc",), "off": ("cc",)}
        order = placement.Order({"cc": ["tuf", "off", "elsewhere", "minix"]})
        roster = ["mac", "rog", "minix", "tuf"]
        self.assertEqual(placement.candidates("cc", places, order, roster), ["tuf", "minix", "rog"])
        self.assertEqual(placement.candidates("cc", places, placement.Order(), roster), ["rog", "minix", "tuf"])
        self.assertEqual(placement.candidates("cc", places, order, roster, skip=["tuf"], within=["tuf", "rog"]), ["rog"])
        self.assertEqual(placement.candidates("hip", places, order, roster), [])


class DrivePlacement(DriveCase):
    """THE PLACEMENT through the driver (ludics#1694): its fake ``execution assign`` runs the real
    ``cmd_assign``, so one tick shows what the worker, the board and the registry are told."""

    ROSTER = "mac rog minix tuf"

    def setUp(self) -> None:
        super().setUp()
        repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(repo, ".github"))
        with open(os.path.join(repo, ".github", "fleet-placement"), "w") as f:
            f.write("need cc minix rog tuf\n")  # the project ranks minix before rog, against the roster
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "order")
        git("-C", repo, "push", "-q", "origin", "main")
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "session-1", "MAIN": "main"}, places={
                "mac": {"needs": ["metal"]}, "rog": {"needs": ["cc"], "checkout": "/srv/rog/r"},
                "minix": {"needs": ["cc"], "checkout": "/srv/minix/r"}, "tuf": {"needs": ["cc"], "checkout": "/srv/tuf/r"}}), f)
        os.makedirs(os.path.join(self.wavedir, "reserve"), exist_ok=True)
        with open(os.path.join(self.wavedir, "reserve", "t42-base.json"), "w") as f:
            json.dump({"wave": "wv", "worker": "w1-42", "transport": "cli", "agent_host": "far", "repository": "o/staging",
                       "issue": "o/up#42"}, f)
        self.assign_cfg = load_config(SCRIPT, {"HOME": self.dir, "FLEET_BOXES": self.ROSTER})
        self.answers: dict[str, list[tuple[int, str]]] = {}
        self.payloads: list[dict[str, Any]] = []
        self.placements: list[tuple[str, str, str, str]] = []
        self.boxes: dict[str, runtimes.Box] = {}  # THE RANKING's read of each box
        self.asleep: set[str] = set()  # the boxes assign's probe finds not answering
        self.boards = os.path.join(self.dir, "board-store")
        with contextlib.redirect_stdout(io.StringIO()):
            boardstore.main(["-", self.boards, "set", "coord", json.dumps({"wave": "wv", "create": True, "new_row": True,
                             "task": "t42", "fields": [["worker", "w1-42"], ["exec_hosts", "far"]]})])

    def board_row(self) -> dict[str, Any]:
        with open(os.path.join(self.boards, "boards", "wv.json")) as f:
            return json.load(f)["tasks"][0]

    def step(self, _cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> assign.StepResult:
        self.payloads.append({**payload, "verb": verb[1]})
        rc, out = self.answers[payload["request_id"]].pop(0)
        return assign.StepResult(rc, out)

    def execute(self, argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
        args = list(argv[1:])
        if args[:2] != ["execution", "assign"]:
            return super().execute(argv, timeout)
        self.calls.append(args)

        def place(_cfg: Config, wave_name: str, worker: str, host: str, checkout: str) -> int:
            self.placements.append((wave_name, worker, host, checkout))
            with contextlib.redirect_stdout(io.StringIO()):  # the shipped store, as assign's own write reaches it
                return boardstore.run(["-", self.boards, "placement", "coord", json.dumps(
                    {"wave": wave_name, "worker": worker, "host": host, "checkout": checkout})])

        def reach(_cfg: Config, box: str) -> tuple[str, str]:
            return ("asleep", "no answer") if box in self.asleep else ("up", "")

        head = subprocess.check_output(["git", "-C", os.path.join(self.dir, "repo"), "rev-parse", "HEAD"], text=True).strip()
        with (mock.patch.object(execution, "listing", return_value=Done(0, "[]")),
              mock.patch.object(revision, "branch_head", return_value=head),
              mock.patch.object(assign, "record_placement", side_effect=place),
              mock.patch.object(assign, "probe", side_effect=reach),
              mock.patch.object(assign, "read_box", side_effect=self.read_box)):
            return captured(lambda: assign.cmd_assign(self.assign_cfg, args[2:], call=self.step, resend=self.resend))

    def read_box(self, _cfg: Config, box: str) -> tuple[tuple[str, str] | None, runtimes.Box | str]:
        return None, self.boxes.get(box, "no fixture")

    @staticmethod
    def resend(_cfg: Config, _box: str, _name: str, _file: str) -> Done:
        return Done(0, "")

    def request(self, **fields: Any) -> str:
        block = {"request_id": "a", "execution_host": "tuf", "kind": "correctness", "requested_revision": "head-of:claude/w1-42",
                 "purpose": "owed full cc run", "runner": ["tools/test-run.sh", "run", "runtest"], "needs": "cc",
                 "clone": "/srv/tuf/r", "checkout": "/srv/tuf/r-worktrees/w1-42", **fields}
        block = {key: value for key, value in block.items() if value is not None}  # None: the field left out
        return f"Owed run.\nEXECUTION_REQUEST\n{json.dumps(block)}\nEND_EXECUTION_REQUEST\n"

    def test_the_box_expected_to_finish_first_is_where_the_tick_places(self) -> None:
        """THE RANKING (ludics#2055) through the driver: the project's order is minix, rog, tuf."""
        self.message = self.request(execution_host=None, clone=None, checkout=None)
        self.answers = {"a.on-tuf": [(0, json.dumps({"resolved_revision": C}))]}
        for box, minutes in (("minix", 50), ("rog", 40), ("tuf", 30)):
            batch = batchlog.batch_of({"started": "2026-12-25T01:00:00+00:00", "ended": f"2026-12-25T01:{minutes}:00+00:00", "exit": 0,
                                       "command": "tools/test-run.sh run runtest", "checkout": f"/srv/{box}/r-placed/w1-7-1"})
            assert batch is not None
            self.boxes[box] = runtimes.Box(runtimes.Log([batch], batch.ended.timestamp() + 60), [])
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md") as f:
            sent = f.read()
        self.assertIn("EXECUTION_ASSIGNED a.on-tuf\n", sent)
        self.assertIn(f"--request a.on-tuf --rev {C} --checkout /srv/tuf/r --worktree /srv/tuf/r-placed/w1-42-1", sent)
        self.assertIn("placed: tuf (request a; expected to finish first of the 3 boxes with an estimate, in about 30 min (median of 1 run 30 min, wait 0 min))", sent)
        self.assertEqual(self.board_row()["placements"], [{"box": "tuf", "path": "/srv/tuf/r-placed/w1-42-1"}])
        self.assertIn("DRIVE t42 turn 0: request answered", out)

    def test_a_full_box_is_placed_in_the_same_tick_and_its_result_concluded_by_the_placed_id(self) -> None:
        """Done when (ludics#1694), on the driver's fakes: one tick, one assignment, the board and the message
        naming the second box; then the worker's result for the placed id is concluded as any is."""
        self.message = self.request()
        self.answers = {"a": [(registry.ASSIGN_CAPACITY, "")], "a.on-minix": [(registry.ASSIGN_CAPACITY, "")],
                        "a.on-rog": [(0, json.dumps({"resolved_revision": C}))]}
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual([c[:2] for c in self.calls], [["log", "far"], ["execution", "assign"]])
            self.assertIn("--wave", self.calls[1])
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md") as f:
                sent = f.read()
            self.assertIn("EXECUTION_ASSIGNED a.on-rog\n", sent)
            self.assertIn(f"--request a.on-rog --rev {C} --checkout /srv/rog/r --worktree /srv/rog/r-placed/w1-42-1", sent)
            self.assertIn("placed: rog (request a; full: tuf minix; its batch log and slots were not read)", sent)
            row = self.board_row()
            self.assertEqual((row["placements"], row["fields"]["exec_hosts"]),
                             ([{"box": "rog", "path": "/srv/rog/r-placed/w1-42-1"}], "far,rog"), "persisted, the row's own")
            self.assertEqual([(p["request_id"], p["execution_host"], p.get("placed_for")) for p in self.payloads],
                             [("a", "tuf", None), ("a.on-minix", "minix", "a"), ("a.on-rog", "rog", "a")])
            self.assertIn("DRIVE t42 turn 0: request answered", out)
            self.resumes = 1
            self.message = 'Passed.\nEXECUTION_RESULT {"request_id":"a.on-rog","run":"/runs/7","exit":0,"observed_sha":"' + C + '"}\n'
            self.out["execution conclude --from-run"] = '{"request_id": "a.on-rog", "verdict": "pass"}'
            self.assertEqual(self.once()[0], 0)
            self.assertIn(["execution", "conclude", "--from-run", "/runs/7", "--request", "a.on-rog", "--sha", C], self.calls)
        self.assertEqual(self.ledger(), [(0, "request", "answered"), (1, "result", "answered")])

    def test_a_run_the_projects_check_refuses_is_answered_in_the_same_tick(self) -> None:
        """THE CHECK BEFORE THE SLOT (ludics#2257) through the driver, and through one from before the status had
        ``refused``, which reads only what it knows: the worker is told either way, and the turn is answered. The
        check's words name an earlier assignment, on one line and over two, and neither driver believes them, on a
        refusal or on a check that could not say."""
        repo = os.path.join(self.dir, "repo")
        with open(os.path.join(repo, ".github", "fleet-leg"), "w") as f:
            f.write("requires-grammar 7\nmerge-check cc printf '%s\\n' \"$1 cannot count\" 'ASSIGN ALREADY x: one' ASSIGN"
                    " 'ALREADY y: two' 'ASSIGN ALREADY z: last'; exit \"$4\"\n")
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "check")
        git("-C", repo, "push", "-q", "origin", "main")
        head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        known = wavedrive.assign_status

        def older(path: str, rc: int) -> dict[str, Any] | None:
            status = known(path, rc)
            assert status is not None
            return {**status, "refused": []}

        sent = "assigned and resumed with"
        for turn, (status, reader, said) in enumerate((
                (1, known, "the project's own check refuses a, and the worker was told why"), (1, older, sent),
                (2, known, sent), (2, older, sent))):
            with (self.subTest(status=status, reader=reader is older and "older"), self.world(),
                  mock.patch.object(wavedrive, "assign_status", side_effect=reader)):
                self.resumes = turn
                self.payloads.clear()
                self.answers = {"a": [(0, json.dumps({"resolved_revision": head}))]}
                self.message = self.request(requested_revision=head, runner=["tools/test-run.sh", "run", "runtest", str(status)])
                rc, out = self.once()
                self.assertEqual((rc, len(self.payloads)), (0, status - 1), out)
                with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.{turn}.assigned.md") as f:
                    self.assertIn("    tools/test-run.sh cannot count\n    ASSIGN ALREADY x: one\n" if status == 1
                                  else "EXECUTION_ASSIGNED a\n", f.read())
                self.assertRegex(out, f"DRIVE t42 turn {turn}: request answered.*{said}")
        self.assertEqual((self.ledger(), self.attention()), ([(turn, "request", "answered") for turn in range(4)], []))

    def test_a_runner_without_the_backend_pin_is_answered_without_the_coordinator(self) -> None:
        """THE BACKEND PIN at assignment (ludics#2410) uses the form a running driver knows: the worker is told the
        forms and the turn is answered, by a driver that reads ``refused`` and by one from before it."""
        repo = os.path.join(self.dir, "repo")
        with open(os.path.join(repo, ".github", "fleet-leg"), "w") as f:
            f.write("pin-env BACKEND\n")
        git("-C", repo, "add", "-A")
        git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "pin")
        git("-C", repo, "push", "-q", "origin", "main")
        head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        known = wavedrive.assign_status

        def older(path: str, rc: int) -> dict[str, Any] | None:
            status = known(path, rc)
            assert status is not None
            return {**status, "refused": []}

        for turn, (reader, said) in enumerate(((known, "the project's own check refuses a, and"), (older, "assigned and resumed with"))):
            with self.subTest(turn=turn), self.world(), mock.patch.object(wavedrive, "assign_status", side_effect=reader):
                self.resumes = turn
                self.payloads.clear()
                self.message = self.request(requested_revision=head)
                rc, out = self.once()
                self.assertEqual((rc, self.payloads), (0, []), out)
                with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.{turn}.assigned.md") as f:
                    self.assertIn("asks for one of: env BACKEND=<backend>;", f.read())
                self.assertRegex(out, f"DRIVE t42 turn {turn}: request answered.*{said}")
        self.assertEqual((self.ledger(), self.attention()), ([(0, "request", "answered"), (1, "request", "answered")], []))

    def run_step(self, cfg: Config, verb: Sequence[str], payload: dict[str, Any]) -> assign.StepResult:
        """Run the assignment step in process, sending its roster, map and status flag to a private registry."""
        def anchor(_cfg: Config, _box: str, _script: str, argv: list[str], *, capture: bool) -> Done:
            self.payloads.append(payload)
            rc, out, err = registry_call(self.dir, argv[3], payload, boxes=argv[7], map_spec=argv[9],
                                        assignment=argv[12:] == [registry.ASSIGN_STATUS_ARG])
            if err:
                execution.err(err.rstrip())
            return Done(rc, out)

        with (mock.patch.dict(os.environ, {execution.ASSIGN_STEP_ENV: "1"}),
              mock.patch.object(execution, "read_payload", return_value=json.dumps(payload)),
              mock.patch.object(execution, "check_identity"), mock.patch.object(execution, "checked_request"),
              mock.patch.object(execution, "my_token", return_value="token"),
              mock.patch.object(execution, "coordinator_id", return_value="owner"),
              mock.patch.object(execution, "execution_refresh"), mock.patch.object(execution, "run_on", side_effect=anchor)):
            rc, out, err = captured(execution.cmd_execution, cfg, list(verb[1:]))
        return assign.StepResult(rc, out, err.strip())

    def test_an_unread_endpoint_map_retries_and_assigns_on_the_next_tick(self) -> None:
        self.message = self.request(requested_revision=C, needs=None)
        with (self.world(), mock.patch.object(self, "step", side_effect=self.run_step),
              mock.patch.object(execution, "run", side_effect=[Done(1, ""), Done(0, "tuf tuf-linux\n")])):
            self.assertIn("execution assign refused a block (try 1 of 6)", self.once()[1])
            self.assertEqual(self.payloads, [], "nothing reached the registry")
            self.clock += wavedrive.RETRY
            self.assertIn("request answered: assigned and resumed", self.once()[1])
        self.assertEqual([p["request_id"] for p in self.payloads], ["a"])
        self.assertEqual(self.ledger(), [(0, "request", "retry"), (0, "request", "answered")])
        self.assertEqual(self.attention(), [])

    def test_a_map_rejected_by_wake_lab_needs_action_on_the_first_tick(self) -> None:
        """Both whole-map and per-row validation can refuse before the registry sees any rows."""
        self.message = self.request(requested_revision=C, needs=None)
        with open(os.path.join(self.assign_cfg.checkout, "scripts", "wake-lab.sh")) as f:
            script = f.read()
        self.assign_cfg = dataclasses.replace(self.assign_cfg, checkout=self.wavedir)
        os.makedirs(os.path.join(self.wavedir, "scripts"))
        cases = ['"one linux=x-linux" "two linux=x-linux"', '"one lnux=x-linux"', '"one mac=x" "one mac=y"']
        with self.world(), mock.patch.object(self, "step", side_effect=self.run_step):
            for turn, rows in enumerate(cases):
                with self.subTest(rows=rows):
                    self.resumes = turn
                    self.write("scripts/wake-lab.sh", script.replace("ENDPOINT_MAP=(\n", f"ENDPOINT_MAP=(\n  {rows}\n", 1))
                    out = self.once()[1]
                    self.assertIn("execution assign needs action before retrying", out)
                    self.assertIn("rejected its endpoint map", out)
        self.assertEqual(self.payloads, [])
        self.assertEqual(self.ledger(), [(turn, "request", "attention") for turn in range(len(cases))])

    def test_a_malformed_endpoint_map_or_aliased_roster_needs_action_on_the_first_tick(self) -> None:
        self.message = self.request(requested_revision=C, needs=None)
        with self.world(), mock.patch.object(self, "step", side_effect=self.run_step):
            cases = [("tuf shared\nrog shared\n", "the endpoint map puts shared on both tuf and rog"),
                     ("tuf rog\n", "two aliases of the one box tuf")]
            for turn, (rows, reason) in enumerate(cases):
                self.resumes = turn
                with mock.patch.object(execution, "run", return_value=Done(0, rows)):
                    out = self.once()[1]
                    self.assertIn("execution assign needs action before retrying", out)
                    self.assertIn(reason, out)
        self.assertEqual(self.ledger(), [(0, "request", "attention"), (1, "request", "attention")])

    def test_a_map_that_fails_after_an_alternates_wake_makes_no_turn_final(self) -> None:
        """ludics#1743, the real assign on fake steps: tuf (named) and minix full, rog asleep, so its status marks rog an
        alternate and the driver wakes it. After rog's wake fails the driver asks no step until the map reads again."""
        self.cfg = load_config(SCRIPT, {**dict(self.cfg.env), "FLEET_BOXES": self.ROSTER})
        self.message, self.asleep = self.request(), {"rog"}
        full = (registry.ASSIGN_CAPACITY, "")
        self.answers = {"a": [full, (0, json.dumps({"resolved_revision": C}))], "a.on-minix": [full]}

        with self.world():
            self.assertIn("request waking: rog does not answer: waking it once", self.once()[1])
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 0, "rc=1\n"
            self.assertIn("request retry: the wake of rog did not confirm it is up", self.once()[1])
            self.asleep = set()
            with mock.patch.object(execution, "endpoint_map", return_value=None):
                self.assertIn("nothing is assigned or woken (try 1 of 6)", self.once()[1])
            self.assertEqual([p["request_id"] for p in self.payloads], ["a", "a.on-minix"], "no step asked without a map")
            self.clock += wavedrive.RETRY
            self.assertIn("request answered: assigned and resumed", self.once()[1])
        self.assertEqual([p["request_id"] for p in self.payloads], ["a", "a.on-minix", "a"])
        self.assertEqual(self.attention(), [])

    def test_a_window_behind_its_turns_own_run_is_queued_with_the_worker_and_then_waits_as_any_window(self) -> None:
        """ludics#2032: one block assigned and a window pending behind it. The turn is answered, and the block sent
        again next turn is THE WINDOW'S WAIT's, then assigned; the coordinator is never asked."""
        run, window = self.request(needs=None), self.request(request_id="w", kind="measurement", needs=None)
        pending = (3, json.dumps({"pending": {"box": "tuf", "id": "w", "blockers": ["a"]}}))
        self.answers = {"a": [(0, json.dumps({"resolved_revision": C}))], "w": [pending, pending, (0, json.dumps({"resolved_revision": C}))]}
        self.message = run + window
        with self.world():
            self.assertIn("no free slot or window yet for w, which the worker was told to send again", self.once()[1])
            with open(f"{self.wavedir}/msgs/t42.w1-42.0199-a.0.assigned.md") as f:
                sent = f.read()
            self.assertIn("EXECUTION_ASSIGNED a\n", sent)
            self.assertIn("EXECUTION_QUEUED w: no slot or window is free for it yet", sent)
            self.resumes, self.message = 1, window
            self.assertIn("a measurement holds the request back, no try spent", self.once()[1])
            self.clock += wavedrive.RETRY
            self.assertIn("request answered: assigned and resumed", self.once()[1])
        self.assertEqual(self.ledger(), [(0, "request", "answered"), (1, "request", "retry"), (1, "request", "answered")])
        self.assertEqual(self.attention(), [])

    def test_a_measurement_refused_on_its_box_is_retried_there_and_never_moved(self) -> None:
        """Done when (ludics#1694): a free eligible box beside it changes nothing for a measurement."""
        self.message = self.request(kind="measurement", needs=None)
        self.answers = {"a": [(1, ""), (1, "")]}
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.clock += wavedrive.RETRY + 1
            self.assertEqual(self.once()[0], 0)
        self.assertEqual([(p["request_id"], p["execution_host"], p["verb"]) for p in self.payloads],
                         [("a", "tuf", "window"), ("a", "tuf", "window")])
        self.assertEqual(self.placements, [])
        self.assertEqual(self.ledger(), [(0, "request", "retry"), (0, "request", "retry")])

    def test_a_box_less_request_is_placed_in_the_projects_order(self) -> None:
        """Done when, widened: two free eligible boxes, and the project's order (minix first) beats the roster's (rog)."""
        self.message = self.request(execution_host=None, clone=None, checkout=None)
        self.answers = {"a.on-minix": [(0, json.dumps({"resolved_revision": C}))], "a.on-rog": [(0, json.dumps({"resolved_revision": C}))]}
        with self.world():
            self.assertEqual(self.once()[0], 0)
        self.assertEqual([p["request_id"] for p in self.payloads], ["a.on-minix"])
        self.assertEqual(self.board_row()["placements"], [{"box": "minix", "path": "/srv/minix/r-placed/w1-42-1"}])


class Queue(DriveCase):
    """wave drive launches what the coordinator queued: every due task, each on a box with room."""

    def setUp(self) -> None:
        super().setUp()
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
        self.rows = []
        self.out["wave launch"] = "LAUNCHED far/w1-50 kind=codex\nWAVE LAUNCH t50: launched far/w1-50 worktree /w standing wv-t50-far-iterate\n"

    def queue(self, *tasks: dict[str, Any], capacity: dict[str, int] | None = None) -> None:
        with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
            json.dump({"capacity": capacity or {"far": 2, "mac": 1}, "tasks": list(tasks)}, f)

    def legs(self, *boxes: str) -> None:
        """Add legs to the wave file on disk, as a coordinator's edit does."""
        with open(self.path) as f:
            data = json.load(f)
        data["legs"].update({box: {**data["legs"]["gpu-box"], "suffix": box} for box in boxes})
        with open(self.path, "w") as f:
            json.dump(data, f)

    def launched(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "wave"]

    def held(self, profile: str = "sol") -> list[str]:
        """The --driver-config a driver that loaded the wave file as it is now passes prep (THE DRIVER'S CONFIG)."""
        return ["--driver-config", json.dumps(waveprep.launch_config(wave.load_wave(self.path, "drive"), profile))]

    def manifest(self, task: str, host: str, base: str) -> None:
        """What wave prep left for a CLI task: its launch record, the host and the base being what a launch reads."""
        record: dict[str, Any] = {**{key: "x" for key in wavelaunch.TEXTS}, "host": host, "base": base, "remote": True, "allow_rival": [], "legs": []}
        os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
        with open(os.path.join(self.wavedir, "prep", f"{task}.json"), "w") as f:
            json.dump({"launch": record, "done": ["ready"]}, f)

    def test_the_first_due_task_is_prepared_at_the_fetched_tip_and_launched(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "legs": ["gpu-box"], "mode": "paired"},
                   {"task": "t51", "profile": "sol", "host": "mac", "issue": "777", "tier": "D1/D2",
                    "reassignment_reason": "Needs the agent host"})
        plans = os.path.join(self.dir, "state", "plans", "wv-50")
        self.after_launch = [row("t50", planning="paired", plan_dir=plans)]  # what prep wrote, read again after the launch
        self.out["peer-plan.sh start"] = f"{plans}/runs/run-1\n"
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.after_launch = None
            self.assertEqual([c for c in self.calls if c[0] == "peer-plan.sh"], [
                ["peer-plan.sh", "start", plans, "--issue", "o/up#50", "--checkout", os.path.join(self.dir, "repo"), "--base", B,
                 "--wave-file", self.path, "--task", "t50"]], "PAIRED PLANNING: the planner starts on the launched sha")
            self.assertLess(next(i for i, c in enumerate(self.calls) if c[:2] == ["wave", "launch"]),
                            next(i for i, c in enumerate(self.calls) if c[0] == "peer-plan.sh"), "after the worker launched")
            self.assertEqual([why[:28] for why in self.attention()], ["its entry gives issue 777, w"],
                             "a started planner is no coordinator's turn: t51's issue is told (A TAKEN NAME), and it launches")
            self.assertIn(f"its peer planner started on {B[:12]} in {plans}/runs/run-1", out)
            self.assertEqual(self.launched(), [
                ["wave", "prep", self.path, "t50", "--base", B, "--profile", "sol", "--host", "far", "--legs", "gpu-box", "--mode", "paired",
                 *self.held()],
                ["wave", "launch", self.path, "t50", "--status", self.launched()[1][5], "--launch-id", "wv-t50-1"],
                ["wave", "prep", self.path, "t51", "--base", B, "--profile", "sol", "--issue", "777",
                 "--tier", "D1/D2", *self.held(), "--reassignment-reason", "Needs the agent host"],
                ["wave", "launch", self.path, "t51", "--status", self.launched()[3][5], "--launch-id", "wv-t51-1"]],
                "THE FILL: every due task in one tick, in file order; the agent host takes no --host")
            self.assertEqual(self.calls[0], ["halted"])
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 1, "THE GATE is read once a tick, however many it starts")
            self.assertIn("DRIVE t50 launch: launch answered: WAVE LAUNCH t50: launched far/w1-50", out)
            self.assertEqual(out.count("peer planner"), 1, "an unpaired launch names no planner, and starts none")
            self.rows = [row("t50"), row("t51", agent_host="mac")]
            self.state = "RUNNING"
            self.assertEqual((self.once()[1], self.launched()), ("", []), "a task with a row is not started again")

    def test_a_prepared_task_is_paired_by_its_row_not_the_entry(self) -> None:
        """A task wave prep made paired before it was queued launches its paired brief: the row's planning decides."""
        plans = os.path.join(self.dir, "state", "plans", "wv-50")
        self.out["peer-plan.sh start"] = f"{plans}/runs/run-1\n"
        for planning, entry, started in (("paired", {}, True), ("", {"mode": "paired"}, False)):
            with self.subTest(planning=planning, entry=entry):
                self.queue({"task": "t50", "profile": "sol", "host": "far", **entry})
                self.manifest("t50", "far", B)
                for name in ("drive.jsonl", "attention.jsonl"):
                    if os.path.exists(os.path.join(self.wavedir, "logs", name)):
                        os.remove(os.path.join(self.wavedir, "logs", name))
                fields = {"planning": planning, "plan_dir": plans} if planning else {}
                self.rows = [row("t50", state="pending", **fields)]
                self.after_launch = [row("t50", **fields)]
                with self.world():
                    self.once()
                self.assertEqual([c[:2] for c in self.calls if c[:2] == ["wave", "launch"]], [["wave", "launch"]])
                self.assertEqual(any(c[:2] == ["peer-plan.sh", "start"] for c in self.calls), started)

    def test_a_planner_that_does_not_start_is_told_and_the_launch_stands(self) -> None:
        """PAIRED PLANNING: the worker launched, so its launch is answered whatever the planner's start says."""
        self.queue({"task": "t50", "profile": "sol", "host": "far", "mode": "paired+critique"})
        plans = os.path.join(self.dir, "state", "plans", "wv-50")
        self.rc["peer-plan.sh start"] = 1
        self.out["peer-plan.sh start stderr"] = "peer-plan.sh: cannot read o/up#50 (gh exit 1): HTTP 502\nmore detail\n"
        for rows, why in (([row("t50", planning="paired+critique", plan_dir=plans)],
                           "peer-plan.sh start exit 1: peer-plan.sh: cannot read o/up#50 (gh exit 1): HTTP 502;"),
                          ([], "its board row did not read after the launch;"),
                          ([row("t50", planning="paired+critique", plan_dir=plans, issue="")], "names no <owner/repo>#<n> issue")):
            with self.subTest(why=why):
                self.after_launch = rows
                for name in ("drive.jsonl", "attention.jsonl"):
                    if os.path.exists(os.path.join(self.wavedir, "logs", name)):
                        os.remove(os.path.join(self.wavedir, "logs", name))
                self.rows = []
                with self.world():
                    self.once()
                    self.assertIn(f"launched paired+critique at {B}, and its peer planner did not start: ", self.attention()[-1])
                    self.assertIn(why, self.attention()[-1])
                    self.assertIn("start it by hand on", self.attention()[-1])
                    self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "answered"))
                    self.rows = [row("t50", state="RUNNING")]
                    self.once()
                    self.assertEqual(self.launched(), [], "the launch is never made again")

    def test_sustained_pending_gate_notice_resets_without_changing_admission(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.rc["gate"] = 4
        self.out["git ls-remote"] = B + "\trefs/heads/main\n"
        slot = wavedrive.Worker("t50", "", "", {})
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            def pending() -> None:
                deadline = driver.gate_next
                self.assertFalse(driver.gate_open(slot))
                self.assertEqual(driver.gate_next, deadline, "no pending backoff")
                self.assertEqual(self.launched(), [], "a notice never prepares or launches")

            for reset in ("verdict", "red", "tip", "unreadable", "restart"):
                with self.subTest(reset=reset):
                    start = self.clock
                    pending()
                    count = len(self.attention())
                    self.clock = start + 599
                    pending()
                    self.assertEqual(len(self.attention()), count)
                    self.clock = start + 600
                    pending()
                    self.assertEqual(len(self.attention()), count + 1)
                    self.assertIn("stayed pending", self.attention()[-1])
                    self.clock += 600
                    pending()
                    self.assertEqual(len(self.attention()), count + 1, "once per continuous pending tip")
                    if reset in ("verdict", "red"):
                        self.rc["gate"] = 0 if reset == "verdict" else 1
                        self.assertEqual(driver.gate_open(slot), reset == "verdict")
                        self.rc["gate"] = 4
                        self.clock += wavedrive.RETRY
                    elif reset == "tip":
                        self.out["git ls-remote"] = A + "\trefs/heads/main\n"
                    elif reset == "unreadable":
                        self.rc["git ls-remote"] = 1
                        pending()
                        self.rc["git ls-remote"] = 0
                    else:
                        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    # Each reset starts a new interval, even after a notice was emitted.
                    self.clock += 1
                    pending()
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 28, "every call still reads the snapshot")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "attention is non-final")

    def test_pending_gate_repeats_only_after_runs_at_the_tip_finish(self) -> None:
        """Use the checker's actual reports, which gate forwards on stderr."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        slot = wavedrive.Worker("t50", "", "", {})
        driver = wavedrive.Driver(self.cfg, dataclasses.replace(wave.load_wave(self.path, "drive"), repository="o/r"))
        self.out["git ls-remote"] = B + "\trefs/heads/main\n"

        def snapshot(page: str) -> str:
            rc, report, err, _ = base_run(world(B, page), ["main", "--snapshot"])
            self.assertEqual(rc, 4, report + err)
            return report

        running = snapshot(runs({"head_sha": B, "status": "in_progress", "conclusion": None}))
        finished = snapshot(runs({"head_sha": B, "conclusion": "cancelled"}))
        self.rc["gate"] = 4
        with self.world():
            def pending(at: int, report: str, notices: int) -> None:
                self.clock = 1000 + at
                self.out["gate stderr"] = report
                self.assertFalse(driver.gate_open(slot))
                self.assertEqual(driver.gate_next, 0)
                self.assertEqual(len(self.attention()), notices, at)

            pending(0, running, 0)
            pending(600, running, 1)
            pending(3600, running, 1)
            self.assertIn("runs in flight at the tip", self.attention()[0])
            self.assertNotIn("cannot judge", self.attention()[0])
            pending(3700, finished, 1)
            pending(5499, finished, 1)
            pending(5500, finished, 2)
            pending(7299, finished, 2)
            pending(7300, finished, 3)
            for notice in self.attention()[1:]:
                self.assertIn(f"cannot judge this tip ({B})", notice)
                self.assertIn("no run in flight", notice)
            pending(7400, running, 3)
            pending(9200, finished, 3)
            pending(11000, finished, 4)

    def test_pending_gate_waits_for_an_older_run_under_a_cancelled_tip(self) -> None:
        """#1929: a cancelled tip run alone is reminded of; over an older run still active at the tip
        it is not, whichever NO VERDICT header the snapshot prints."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        slot = wavedrive.Worker("t50", "", "", {})
        config = dataclasses.replace(wave.load_wave(self.path, "drive"), repository="o/r")
        self.out["git ls-remote"] = C + "\trefs/heads/main\n"
        self.rc["gate"] = 4
        stop: dict[str, object] = {"head_sha": C, "conclusion": "cancelled"}
        active: dict[str, object] = {"head_sha": C, "status": "in_progress", "conclusion": None}
        # The tip judged by a run the active one cannot supersede, and another workflow that no source judges:
        # the settled header.
        settled = pushless_world()
        settled.update({
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "retired"}, {"id": 2, "name": "ci"}]}),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": runs(
                *({**r, "workflow_id": 2} for r in (stop, {"head_sha": C, "conclusion": "success"}, active))),
            f"repos/o/r/commits/{C}/pulls?per_page=100": "[]"})
        # Another workflow's run at an older commit, named before the tip's.
        mixed = world(C, runs({**active, "head_sha": A}), **{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "lint"}, {"id": 2, "name": "ci"}]}),
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/ci.yml"}),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": runs(
                *({**r, "workflow_id": 2} for r in (stop, active)))})
        # The launch gate's --advisory-red releases one workflow's stop, with a run active under it;
        # another's cancellation keeps the snapshot unjudged.
        released = world(C, runs(stop, active), **{
            "repos/o/r/actions/workflows?per_page=100": json.dumps(
                {"workflows": [{"id": 1, "name": "ci"}, {"id": 2, "name": "lint"}]}),
            "repos/o/r/actions/workflows/2": json.dumps({"path": ".github/workflows/ci.yml"}),
            "repos/o/r/actions/workflows/2/runs?branch=main&event=push&per_page=10": runs(
                {**stop, "workflow_id": 2, "name": "lint", "id": 2000}),
            "repos/o/r/actions/runs/1000/jobs?per_page=100": json.dumps(
                {"jobs": [job(UBUNTU, "success"), job(MAC, "cancelled")]}),
            "repos/o/r/actions/runs/2000/jobs?per_page=100": json.dumps({"jobs": [job(UBUNTU, "cancelled")]}),
            "repos/o/r/contents/.github/ship-pr-advisory-checks": ADVISORY})
        for answers, header, idle in ((world(C, runs(stop)), "for the tip", True),
                                      (released, "for the tip", False),
                                      (world(C, runs(stop, active)), "for the tip", False),
                                      (mixed, "for the tip", False),
                                      (settled, "(tip ", False)):
            with self.subTest(header=header, idle=idle), self.world():
                rc, report, err, _ = base_run(answers, ["main", "--snapshot", "--advisory-red",
                                                        os.path.join(self.wavedir, "advisory-red.json")])
                self.assertEqual(rc, 4, report + err)
                self.assertEqual("advisory-stopped" in report, answers is released, report)
                self.assertIn(f"o/r main: NO VERDICT {header}", report)
                self.assertEqual("is running now at" in report, not idle, report)
                self.out["gate stderr"] = report
                driver = wavedrive.Driver(self.cfg, config)
                before = len(self.attention())
                for elapsed in (0, 600, 1800, 3600):
                    self.clock = 1000 + elapsed
                    self.assertFalse(driver.gate_open(slot))
                told = self.attention()[before:]
                self.assertEqual(len(told), 3 if idle else 1, told)
                self.assertEqual("runs in flight at the tip" in told[0], not idle, told)

    def test_pending_gate_waits_for_older_runs_and_named_sources(self) -> None:
        """Both reports have the same unjudged-tip header as a quiet snapshot."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        slot = wavedrive.Worker("t50", "", "", {})
        config = dataclasses.replace(wave.load_wave(self.path, "drive"), repository="o/r")
        self.out["git ls-remote"] = C + "\trefs/heads/main\n"
        self.rc["gate"] = 4
        older = world(C, runs({"head_sha": A, "status": "in_progress", "conclusion": None}))
        for answers, why in ((older, "run in flight at an older commit"), (pushless_world(), "pending verdict source")):
            with self.subTest(why=why), self.world():
                rc, report, err, _ = base_run(answers, ["main", "--snapshot", "--interim"],
                                              gate=gate_stub("pending", "checks still running"))
                self.assertEqual(rc, 4, report + err)
                self.out["gate stderr"] = report
                driver = wavedrive.Driver(self.cfg, config)
                before = len(self.attention())
                for elapsed in (0, 600, 3600):
                    self.clock = 1000 + elapsed
                    self.assertFalse(driver.gate_open(slot))
                self.assertEqual(len(self.attention()), before + 1)
                self.assertIn(why, self.attention()[-1])

    def test_pending_gate_reminds_where_passed_legs_last_read_did_not_hold(self) -> None:
        """PR #2086's review: no run dates the tip, so the legs' passes cannot be used and nothing runs that would
        change that, unlike the pending source above."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        slot = wavedrive.Worker("t50", "", "", {})
        config = dataclasses.replace(wave.load_wave(self.path, "drive"), repository="o/r")
        self.out["git ls-remote"] = C + "\trefs/heads/main\n"
        self.rc["gate"] = 4
        rc, report = undated_tip_report(undated_tip_world())
        self.assertEqual(rc, 4, report)
        self.assertIn("the tip's age could not be read", report)
        self.out["gate stderr"] = report
        with self.world():
            driver = wavedrive.Driver(self.cfg, config)
            for elapsed, notices in ((0, 0), (600, 1), (1799, 1), (1800, 2)):
                self.clock = 1000 + elapsed
                self.assertFalse(driver.gate_open(slot))
                self.assertEqual(len(self.attention()), notices, elapsed)
        self.assertIn("snapshot reports no run in flight or pending verdict source", self.attention()[0])
        self.assertIn("cannot judge", self.attention()[-1])

    def test_pending_gate_needs_continuous_evidence_at_the_sampled_tip(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        slot = wavedrive.Worker("t50", "", "", {})
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.rc["gate"] = 4
        self.out["git ls-remote"] = B + "\trefs/heads/main\n"
        idle = f"o/staging main: NO VERDICT for the tip {B[:8]} — not green, not red (see above)\n  activity none {B}\n"
        with self.world():
            for elapsed, report in ((0, idle), (600, idle), (1799, "the anchor did not answer\n"),
                                    (1800, idle), (3599, idle.replace(B, A)), (3600, idle)):
                self.clock = 1000 + elapsed
                self.out["gate stderr"] = report
                self.assertFalse(driver.gate_open(slot))
            self.assertEqual(len(self.attention()), 1)
            self.assertIn("snapshot reports no run in flight", self.attention()[0])
            self.clock += 1800
            self.out["gate stderr"] = idle + f"  activity older {B}\n"  # a second report's: the last is read
            self.assertFalse(driver.gate_open(slot))
            self.assertEqual(len(self.attention()), 1, "an earlier run could still settle the tip")
            self.out["gate stderr"] = idle
            self.clock += 1
            self.assertFalse(driver.gate_open(slot))
            self.assertEqual(len(self.attention()), 1, "the quiet interval starts again")
            self.clock += 1800
            self.assertFalse(driver.gate_open(slot))
            self.assertIn("cannot judge", self.attention()[-1])
            self.clock += 1800
            self.out["git ls-remote"] = A + "\trefs/heads/main\n"
            self.out["gate stderr"] = idle.replace(B, A)
            self.assertFalse(driver.gate_open(slot))
            self.assertEqual(len(self.attention()), 2, "a new tip starts its own interval")

    def test_unreadable_tip_samples_still_notice_once_after_the_bound(self) -> None:
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.rc = {"gate": 4, "git ls-remote": 1}
        self.out["gate stderr"] = "the anchor did not answer\n"
        slot = wavedrive.Worker("t50", "", "", {})
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            for elapsed, notices in ((0, 0), (599, 0), (600, 1), (1200, 1)):
                self.clock = 1000 + elapsed
                self.assertFalse(driver.gate_open(slot))
                self.assertEqual(len(self.attention()), notices)
            self.assertIn("tip sample unreadable", self.attention()[0])
            self.assertIn("no verdict, or the anchor did not answer", self.attention()[0])
            self.assertEqual(driver.gate_next, 0)
            self.assertEqual(self.launched(), [])

    def test_a_task_waits_for_its_prerequisites_its_hosts_capacity_and_a_halt(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42", "t43"]}, capacity={"far": 1})
        self.state = "RUNNING"
        with self.world():
            for rows in ([], [row("t42", state="merged #7 at abc")], [row("t42", state="merged #7"), row("t43", state="reviewing")]):
                self.rows = rows
                out = self.once()[1]
                self.assertEqual(self.launched(), [], rows)
                self.assertEqual("no row or queue entry" in out, len(rows) < 2, rows)
            self.rows = [row("t42", state="merged #7"), row("t43", state="done: measured"), row("t44")]
            self.assertEqual(self.launched() if self.once() else [], [], "far has one worker live, and capacity for one")
            for other in (row("t45", kind="claude"), row("t46", kind="claude", state="no state word"), row("t47", worker="")):
                self.rows = [*self.rows[:2], other]
                self.assertEqual(self.launched() if self.once() else [], [], f"a CLI row holds a slot, served or not: {other}")
            self.rows = [*self.rows[:2], row("t48", transport="subagent"), row("t49", state="pending"), row("t40", agent_host="mac")]
            self.rc["halted"] = 1
            self.assertEqual((self.once()[1], self.launched()), ("", []), "a halt is waited out, silently")
            self.rc = {}
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "a native row, a pending one and another host's hold no slot here")
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.rows = self.rows[:2]
            self.rc["halted"] = 1
            self.assertEqual((self.once()[1], self.launched()), ("", []), "a halt is waited out, silently")
            self.rc["halted"] = 4
            self.assertEqual(self.launched() if self.once() else [], [])
            self.rc = {}
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"])

    def test_every_due_task_is_started_in_one_tick_within_each_boxs_capacity(self) -> None:
        """THE FILL (wavedrive.py): a tick fills every free place, and no box past its capacity."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": host} for n, host in enumerate(("far", "far", "far", "mac", "mac"))),
                   capacity={"far": 3, "mac": 1})
        self.rows = [row("t44")]  # far has one worker already
        self.state = "RUNNING"
        with self.world():
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t50", "t51", "t53"],
                             "two more on far and one on mac; t52 and t54 wait for a place")
            self.assertEqual(sum(c[0] == "gate" for c in self.calls), 1, "one gate read for the pass")
            self.rows += [row("t50"), row("t51"), row("t53", agent_host="mac")]
            self.assertEqual((self.once()[1], self.launched()), ("", []), "full boxes: nothing more")
            self.rows[1] = row("t50", state="merged #7")
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t52"], "a merge frees one place")

    def test_a_pass_starts_no_task_once_it_has_run_its_bound(self) -> None:
        """THE FILL's bound: the returned turns are answered before a pass that has run FILL seconds starts another task."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": "far"} for n in range(4)), capacity={"far": 9})
        execute = self.execute

        def slow(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[1:4] == ["--lease-status", "wave", "launch"]:
                self.clock += wavedrive.FILL / 2
            return execute(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=slow):
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t50", "t51"], "the third would start at the bound")
            self.rows = [row("t50"), row("t51")]
            self.state = "RUNNING"
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t52", "t53"], "the next tick goes on")

    def test_a_halt_raised_inside_a_pass_ends_it_before_the_next_prep(self) -> None:
        """Prep refuses under a halt, and a refused prep is final: the pass reads ``halted`` again before each further start."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": "far"} for n in range(3)), capacity={"far": 9})
        execute = self.execute

        def halting(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            done = execute(argv, timeout)
            if argv[1:4] == ["--lease-status", "wave", "launch"]:
                self.rc["halted"] = 1
            return done

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=halting):
            self.once()
            self.assertEqual([c[1:4:2] for c in self.launched()], [["prep", "t50"], ["launch", "t50"]], "no prep under the halt")
            self.assertEqual((self.calls.count(["halted"]), self.attention()), (2, []), "read again, and nothing made final")
        self.rc, self.rows = {}, [row("t50")]
        self.state = "RUNNING"
        with self.world():
            self.once()
            self.assertEqual([c[3] for c in self.launched() if c[1] == "launch"], ["t51", "t52"], "the halt over, the pass goes on")

    def test_the_bound_counts_a_starts_probes(self) -> None:
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 9})
        execute = self.execute

        def slow(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[-2:] == ["refresh", "far"]:
                self.clock += wavedrive.FILL
            return execute(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=slow):
            self.once()
            self.assertEqual(self.placed(), ["far"], "t50's probe spent the bound: t51 is the next tick's")

    def test_an_approved_re_prep_may_launch_on_its_approvals_box_alone(self) -> None:
        """A DRAINED BOX's line reads the same boxes the placement does: the approval's box, drained, is told."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.queue({"task": "t50", "profile": "sol", "hosts": ["mac", "far"]}, capacity={"far": 0, "mac": 1})
        read = wavedrive.read_queue(driver.wave)
        assert isinstance(read, tuple)
        [entry] = read[1]
        approved = {"status": "unprepared", "reassignment": {"host": "far"}}
        self.assertEqual(driver.launch_boxes(entry, [], None, approved), ["far"])
        self.assertEqual(driver.launch_boxes(entry, [], None, {"status": "retry"}), ["mac", "far"])
        self.assertEqual(driver.launch_boxes(entry, [], None, {**approved, "reassignment": {"host": "rog"}}),
                         ["mac", "far"], "an approval for a box the entry no longer names narrows nothing")
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
            f.write(json.dumps({"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", **approved}) + "\n")
        with self.world():
            self.assertIn("every box it may launch on is drained (capacity 0 in queue.json: far)", self.once()[1])
            self.assertEqual(self.launched(), [])

    def placed(self) -> list[str]:
        """Each prep's box: its --host, or the agent host with none."""
        return [c[c.index("--host") + 1] if "--host" in c else "mac" for c in self.launched() if c[1] == "prep"]

    def test_a_task_that_names_no_host_is_placed_on_the_box_with_the_most_free_places(self) -> None:
        """THE PLACEMENT AT LAUNCH (wavedrive.py): the choice is made at launch, from the places free then."""
        self.queue(*({"task": f"t5{n}", "profile": "sol"} for n in range(4)), capacity={"mac": 1, "far": 2})
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.placed(), ["far", "mac", "far"], "the most free places; on a tie, the capacity's order; t53 has no place")
            self.assertEqual(self.calls.count(["refresh", "far"]), 2, "THE PROBE: a placed task's box is asked first, the agent host never")
            self.assertEqual(out.count("launch launching: wave launch on far"), 2, out)
            self.assertEqual(self.attention(), [])
            self.rows = [row("t50"), row("t51", agent_host="mac"), row("t52", state="merged #7")]
            self.state = "RUNNING"
            self.once()
            self.assertEqual(self.placed(), ["far"], "the rows are counted: far has the one free place")

    def anchor(self, action: str, payload: object, expected: int = 0) -> Done:
        rc, out, err = registry_call(self.dir, action, payload, boxes="mac far", slots="mac=2 far=2")
        self.assertEqual(rc, expected, err)
        return Done(rc, out)

    def snapshot(self, _cfg: Config, _waiter: object, options: object, *, timeout: float) -> Done:
        self.assertEqual(timeout, wavedrive.REGISTRY_WAIT)
        return self.anchor("list", options)

    def window(self, identity: str, expected: int = 0) -> None:
        measure = request(identity, execution_host="far", worker="owner", kind="measurement")
        self.anchor("window", {"box": "far", "request": measure, "deadline": 600}, expected)

    def conclude(self, identity: str) -> None:
        self.anchor("conclude", {"request_id": identity, "verdict": "not-launched", "log": "-", "evidence": "unit"})

    def test_placement_skips_a_window_then_uses_its_box_on_the_next_tick(self) -> None:
        self.window("m1")
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol", "host": "far"})
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.snapshot) as reads:
            self.once()
            self.assertEqual(self.placed(), ["mac"])
            self.assertNotIn(["refresh", "far"], self.calls)
            self.assertEqual(reads.call_count, 2, "one snapshot, invalidated by launch, then one shared with A LONG WINDOW")
            [said] = self.attention()
            self.assertIn("waiting to launch on far: measurement window m1 of wave w, task owner, due by ", said)
            self.once()
            self.assertEqual((self.launched(), self.attention()), ([], [said]), "restart repeats nothing")
            self.conclude("m1")
            self.once()
            self.assertEqual(self.placed(), ["far"])

    def test_window_launch_advice_waits_until_the_task_is_otherwise_due(self) -> None:
        self.window("m1")
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42"]})
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.snapshot):
            self.assertIn("no row or queue entry: t42;", self.once()[1])
            self.rows = [row("t42", state="merged #7")]
            self.rc["halted"] = 1
            self.once()
            self.assertEqual(len(self.attention()), 1, "only the missing prerequisite, no launch advice under a halt")
            self.rc["halted"] = 0
            self.assertIn("waiting to launch on far: measurement window m1", self.once()[1])
            self.assertEqual(self.launched(), [])

    def test_prepared_and_single_choice_tasks_wait_through_pending_and_open_windows(self) -> None:
        self.manifest("t50", "far", B)
        self.rows = [row("t50", state="pending")]
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol", "hosts": ["far"]})
        self.anchor("run", request("busy", execution_host="far"))
        self.window("m1", 3)
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.snapshot) as reads:
            self.once()
            self.assertEqual(self.launched(), [])
            self.assertEqual(reads.call_count, 1)
            first = self.attention()
            self.assertEqual(len(first), 2)
            for said in first:
                self.assertIn("pending window m1 of wave w, task owner", said)
                self.assertIn("due within 10 min", said)
            self.conclude("busy")
            self.window("m1")
            self.once()
            self.assertEqual((self.launched(), self.attention()), ([], first), "one notice even across opening")
            self.conclude("m1")
            self.window("m2")
            self.once()
            self.assertEqual(len(self.attention()), 4, "another window earns another notice per task")
            self.conclude("m2")
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["launch", "prep", "launch"])
            self.assertEqual(self.placed(), ["far"])

    def test_placement_skips_a_live_mark_but_not_an_expired_one_or_its_blocker(self) -> None:
        self.anchor("run", request("busy", execution_host="far"))
        self.window("m1", 3)
        [busy] = json.loads(self.anchor("list", {"active": True, "compact": True}).out)
        self.assertEqual(busy["request_id"], "busy", "ordinary lists never include marks")
        self.queue(*({"task": task, "profile": "sol"} for task in ("t50", "t51")))
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.snapshot):
            self.once()
            self.assertEqual(self.placed(), ["mac"])
            self.assertEqual(self.attention(), [])
            path = os.path.join(self.dir, "pending-windows", "m1.json")
            with open(path) as f:
                mark = json.load(f)
            with open(path, "w") as f:
                json.dump({**mark, "expires": "2000-01-01T00:00:00+00:00"}, f)
            with open(os.path.join(self.dir, "pending-windows", "bad.json"), "w") as f:
                f.write("unreadable")
            self.once()
            self.assertEqual(self.placed(), ["far"])

    def test_a_malformed_pending_id_cannot_stop_the_driver_writing_a_notice(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        os.makedirs(os.path.join(self.dir, "pending-windows"))
        with open(os.path.join(self.dir, "pending-windows", "bad.json"), "w") as f:
            json.dump({"box": "far", "id": "m\udcff", "expires": "2099-01-01T00:00:00+00:00"}, f)
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.snapshot):
            self.once()
            self.assertEqual(self.placed(), ["far"])
            self.assertEqual(self.attention(), [])

    def test_an_unread_registry_does_not_block_placement(self) -> None:
        self.queue({"task": "t50", "profile": "sol"})
        with self.world(), mock.patch.object(wavedrive, "listing", return_value=Done(4, "")):
            self.once()
            self.assertEqual(self.placed(), ["far"])
            self.assertIn("launch", [c[1] for c in self.launched()])

    def test_hosts_names_the_boxes_a_task_may_be_placed_on_and_a_leg_is_never_its_host(self) -> None:
        self.legs("far")
        self.queue({"task": "t50", "profile": "sol", "hosts": ["mac", "far"]},
                   {"task": "t51", "profile": "sol", "hosts": ["mac", "far"], "legs": ["far"]},
                   {"task": "t52", "profile": "sol", "hosts": ["mac"]},
                   {"task": "t53", "profile": "sol", "legs": ["far"]}, capacity={"far": 2, "mac": 2})
        with self.world():
            self.once()
            self.assertEqual(self.placed(), ["mac", "mac"], "a tie goes to the first box its hosts name; t51's leg is not its host")
            self.assertEqual([c[3] for c in self.launched() if c[1] == "prep"], ["t50", "t51"],
                             "t52 and t53 may go to mac alone, which is full: far's free places are not theirs")

    def test_a_comma_joined_leg_is_refused_and_never_placed_on_its_own_leg(self) -> None:
        self.legs("far")
        for entry in ({"task": "t50", "profile": "sol"}, {"task": "t50", "profile": "sol", "hosts": ["far", "mac"]}):
            with self.subTest(entry=entry), self.world():
                self.calls.clear()
                self.queue({**entry, "legs": ["far,gpu-box"]}, capacity={"far": 2, "mac": 1})
                out = self.once()[1]
                self.assertEqual(self.placed(), [], "far has the most free places, and is a leg")
                self.assertIn("legs is a list of box names, one to an element, not 'far,gpu-box'", out)
        self.queue({"task": "t50", "profile": "sol", "legs": ["far", "gpu-box"]}, capacity={"far": 2, "mac": 1})
        with self.world():
            self.once()
            self.assertEqual(self.placed(), ["mac"], "the same legs, one to an element, leave the task mac")

    def test_a_leg_the_wave_file_gained_while_the_driver_runs_is_known(self) -> None:
        """ludics#2032: prep reads the file afresh for its legs, so the queue is judged by the file, not the driver's copy."""
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.queue({"task": "t50", "profile": "sol", "host": "far", "legs": ["rog"]})
        with self.world():
            self.assertIn("DRIVE QUEUE REFUSED wv: ", captured(lambda: driver.round())[1])
            self.assertEqual(self.launched(), [])
            self.legs("rog")
            captured(lambda: driver.round())
            self.assertEqual([c[c.index("--legs") + 1] for c in self.launched() if c[1] == "prep"], ["rog"])
        with open(self.path, "w") as f:
            f.write("{")
        self.assertEqual(list(wavedrive.wave_now(driver.wave).legs), ["gpu-box"], "a file that does not read is told elsewhere")

    def site(self, **specs: str) -> None:
        """far's slot specs, elite-nv-wsl's counts where none are given: three slots, one GPU token, no CPU batch on it."""
        self.cfg = dataclasses.replace(self.cfg, **{"boxes": "mac far", "slots": "far=3", "gpu_tokens": "far=1", "cpu_on_tokens": "", **specs})

    def started(self) -> list[tuple[str, str]]:
        """Each task prepared since the last call, with its box."""
        found = list(zip([c[3] for c in self.launched() if c[1] == "prep"], self.placed(), strict=True))
        self.calls.clear()
        return found

    def test_a_box_whose_gpu_tokens_bind_takes_as_many_unnamed_tasks_as_its_ordinary_cpu_slots(self) -> None:
        """THE CPU PLACES (wavedrive.py, ludics#2401). elite-nv-wsl runs one ordinary --cpu batch: its other slot past the token
        is the --short lane. The tasks that name the box fill its capacity beside that one, and are not counted against it."""
        unnamed = [{"task": f"t5{n}", "profile": "sol"} for n in range(3)]
        self.queue({"task": "t55", "profile": "sol", "host": "far"}, *unnamed, {"task": "t56", "profile": "sol", "hosts": ["far"]},
                   {"task": "t57", "profile": "sol", "host": "far"}, capacity={"far": 3, "mac": 1})
        for name, specs, far in (("elite", {}, ["t55", "t50", "t56"]),
                                 ("elite, its last slot a loop's", {"reserved": "far"}, ["t55", "t50", "t56"]),
                                 ("tuf: CPU batches take tokens", {"slots": "far=5", "gpu_tokens": "far=3", "cpu_on_tokens": "far"},
                                  ["t55", "t50", "t51"]),
                                 ("minix: a token a slot", {"slots": "far=4", "gpu_tokens": ""}, ["t55", "t50", "t51"])):
            with self.subTest(name), self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.listed(specs.pop("reserved", ""))):
                shutil.rmtree(os.path.join(self.wavedir, "logs"), ignore_errors=True)
                self.site(**specs)
                self.once()
                started = self.started()
                self.assertEqual([task for task, box in started if box == "far"], far, "never past far's capacity of 3")
                self.assertEqual([task for task, box in started if box == "mac"], ["t52" if "t51" in far else "t51"])
                self.assertEqual(self.attention(), [])

    def listed(self, reserved: str) -> Callable[..., Done]:
        """A registry whose one outstanding record is a loop's slot reservation on ``reserved`` ("": none)."""
        records = [{"request_id": "loop", "state": "launching", "slot_reservation": True,
                    "request": {"execution_host": reserved, "kind": "correctness"}}] if reserved else []
        return lambda *_args, **_options: Done(0, json.dumps({"records": records, "pending": {}}))

    def test_a_cpu_place_is_held_by_the_unnamed_task_on_the_box_until_it_is_done(self) -> None:
        """What counts against THE CPU PLACES across ticks: launched or only prepared, and an entry taken off the queue."""
        later = {"task": "t51", "profile": "sol"}
        held = {"launched": row("t50"), "prepared": row("t50", state="pending")}
        self.site()
        with self.world():
            for name, before, entries, ledger, box in (
                    ("launched", held["launched"], [{"task": "t50", "profile": "sol"}], [], None),
                    ("prepared", held["prepared"], [{"task": "t50", "profile": "sol", "after": ["t49"]}], [], None),
                    ("launched by the driver, its entry gone", held["launched"], [], [{"status": "answered"}], None),
                    ("a launch in doubt, its entry gone", held["launched"], [], [{"status": "attention", "holds": "far"}], None),
                    ("cued or its prep refused, its entry gone, launched by hand", held["launched"], [], [{"status": "attention"}], "far"),
                    ("named", held["launched"], [{"task": "t50", "profile": "sol", "hosts": ["far"]}], [], "far"),
                    ("launched by hand, no entry", held["launched"], [], [], "far"),
                    ("done", row("t50", state="merged #7"), [{"task": "t50", "profile": "sol"}], [{"status": "answered"}], "far")):
                with self.subTest(name):
                    shutil.rmtree(os.path.join(self.wavedir, "logs"), ignore_errors=True)
                    os.makedirs(os.path.join(self.wavedir, "logs"))
                    with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
                        f.writelines(json.dumps({"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch",
                                                 "note": "", **end}) + "\n" for end in ledger)
                    self.rows = [before, row("t49", agent_host="mac")]
                    self.state = "RUNNING"
                    self.queue(*entries, later, capacity={"far": 3, "mac": 1})
                    self.once()
                    self.assertEqual(self.started(), [("t51", box)] if box else [], "mac is full")

    def test_a_task_prepared_and_refused_its_launch_keeps_its_cpu_place_for_the_pass(self) -> None:
        self.site()
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, {"task": "t52", "profile": "sol", "host": "far"},
                   capacity={"far": 3})
        with self.world():
            self.rc["wave launch"], self.out["wave launch"] = 1, "WAVE LAUNCH REFUSED t50: unit\n"
            self.once()
            self.assertEqual(self.started(), [("t50", "far"), ("t52", "far")], "t50 stands prepared on far, whose one CPU place it has")

    def test_a_task_whose_prep_failed_leaves_its_cpu_place_in_the_same_pass(self) -> None:
        self.site()
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 3})
        self.rc["wave prep"], self.out["wave prep"] = 1, "WAVE PREP REFUSED t50: unit\n"
        for left in ("nothing", "a partial manifest"):
            with self.subTest(left), self.world():
                shutil.rmtree(os.path.join(self.wavedir, "logs"), ignore_errors=True)
                if left != "nothing":
                    self.manifest("t50", "far", B)  # with no row: the prep stopped between the two
                self.once()
                self.assertEqual(self.started(), [("t50", "far"), ("t51", "far")], "no launch of t50 was attempted")

    def test_an_interrupted_un_prepare_takes_no_cpu_place_on_another_box_than_its_own(self) -> None:
        """Its row is gone, so a fresh placement picks far; what it waits on is mac, which its manifest names."""
        self.site()
        self.manifest("t50", "mac", B)
        path = os.path.join(self.wavedir, "prep", "t50.json")
        with open(path, encoding="utf-8") as f:
            manifest = json.load(f)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({**manifest, "done": ["ready", waveunprep.FENCE]}, f)
        self.rc["wave unprep"] = waveunprep.HOST_UNREAD
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 3, "mac": 1})
        with self.world():
            self.once()
            self.assertEqual([c[1] for c in self.launched() if c[3] == "t50"], ["unprep"])
            self.assertEqual(self.started(), [("t51", "far")])

    def test_the_box_with_the_most_places_free_to_the_task_is_chosen(self) -> None:
        """THE CHOICE: far has a capacity of 3 and one CPU place, so mac's two places come first."""
        self.site()
        self.queue(*({"task": f"t5{n}", "profile": "sol"} for n in range(4)), capacity={"far": 3, "mac": 2})
        with self.world():
            self.once()
            self.assertEqual(self.started(), [("t50", "mac"), ("t51", "far"), ("t52", "mac")])

    def test_a_box_with_two_ordinary_cpu_slots_takes_two_unnamed_tasks(self) -> None:
        self.site(slots="far=4")
        self.queue(*({"task": f"t5{n}", "profile": "sol"} for n in range(4)), capacity={"far": 4})
        with self.world():
            self.once()
            self.assertEqual(self.started(), [("t50", "far"), ("t51", "far")], "slots 2 and 4: 1 is the token, 3 the --short lane")

    def test_the_cpu_places_follow_the_registry_read_within_one_pass(self) -> None:
        """A loop can take or free its slot between two starts of a pass, and each placement goes by its own read."""
        self.site(gpu_tokens="far=2")
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol"}, capacity={"far": 3})
        for name, before, after, started in (("taken", "", "far", ["t50"]), ("freed", "far", "", ["t50", "t51"])):
            def listing(*_args: object, before: str = before, after: str = after, **_options: object) -> Done:
                return self.listed(after if any(c[1] == "launch" for c in self.launched()) else before)()

            with self.subTest(name), self.world(), mock.patch.object(wavedrive, "listing", side_effect=listing):
                shutil.rmtree(os.path.join(self.wavedir, "logs"), ignore_errors=True)
                self.once()
                self.assertEqual([task for task, _ in self.started()], started)

    def test_a_task_prepared_on_a_drained_box_is_told_that_its_only_other_box_has_no_cpu_place(self) -> None:
        self.site(gpu_tokens="far=2")
        self.manifest("t50", "mac", B)
        self.rows = [row("t50", state="pending", agent_host="mac")]
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.listed("far")):
            for mac, told in ((0, 1), (1, 0)):
                with self.subTest(mac=mac):
                    self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 3, "mac": mac})
                    out = self.once()[1]
                    self.assertEqual(out.count("DRIVE ATTENTION t50 launch: far takes no task that names no box"), told, out)
                    self.assertEqual(out.count("name far in its hosts, beside mac, where it is prepared"), told, "a host alone would contradict the prep")

    def test_a_task_prepared_on_a_shut_box_is_told_that_its_only_other_box_has_no_cpu_place(self) -> None:
        """A shut home opens A MOVE as a drained one does, whether this pass found it shut or the ledger kept it."""
        self.site(slots="mac=3", gpu_tokens="mac=2")
        self.manifest("t50", "far", B)
        self.rows = [row("t50", state="pending")]
        self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 1, "mac": 3})
        kept = {"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", "status": "retry", "note": "",
                "shut": "far", "next": self.clock + 100}
        with self.world(), mock.patch.object(wavedrive, "listing", side_effect=self.listed("mac")):
            for name, ledger, refresh in (("found by the probe", [], 1), ("kept in the ledger", [kept], 0)):
                with self.subTest(name):
                    shutil.rmtree(os.path.join(self.wavedir, "logs"), ignore_errors=True)
                    os.makedirs(os.path.join(self.wavedir, "logs"))
                    with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
                        f.writelines(json.dumps(line) + "\n" for line in ledger)
                    self.rc["refresh"] = refresh
                    out = self.once()[1]
                    self.assertEqual(out.count("DRIVE ATTENTION t50 launch: mac takes no task that names no box"), 1, out)
                    self.assertEqual(self.launched(), [])

    def test_a_box_with_no_cpu_place_is_told_once_and_refuses_no_queue(self) -> None:
        """THE CPU PLACES: two tokens of three slots, the third a loop's reservation: an ordinary --cpu batch has no slot there."""
        self.site(gpu_tokens="far=2")
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 3})
        with self.world():
            with mock.patch.object(wavedrive, "listing", side_effect=self.listed("far")):
                out = self.tick(driver)
                self.assertEqual(out.count("DRIVE ATTENTION t50 launch: far takes no task that names no box"), 1, out)
                self.assertNotIn("DRIVE QUEUE REFUSED", out)
                self.assertEqual(self.started(), [("t51", "far")], "the task that names the box still goes there")
                self.rows = [row("t51")]
                self.state = "RUNNING"
                self.assertNotIn("names no box", self.tick(driver), "told once")
                self.assertEqual(self.started(), [])
            with mock.patch.object(wavedrive, "listing", side_effect=self.listed("")):
                self.tick(driver)
                self.assertEqual(self.started(), [("t50", "far")], "the reservation has ended, and its slot is a CPU place")

    def test_a_slot_spec_that_does_not_read_refuses_a_queue_with_an_unnamed_task(self) -> None:
        self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 5, "mac": 1})
        with self.world():
            self.site(gpu_tokens="far=0")
            out = self.once()[1]
            self.assertIn("DRIVE QUEUE REFUSED wv: ", out)
            self.assertIn("a task that names no host cannot be placed: FLEET_BOX_GPU_TOKENS entry must be <box>=<positive n>: far=0", out)
            self.site(gpu_tokens="", cpu_on_tokens="stale")
            self.assertIn("a task that names no host cannot be placed: FLEET_BOX_CPU_ON_TOKENS names stale, which is not in"
                          " FLEET_BOXES", self.once()[1])
            self.assertEqual(self.launched(), [])

    def launch_wakes(self) -> list[list[str]]:
        return [c[4:] for c in self.calls if c[:2] == ["bg-run.sh", "spawn"]]

    def test_launch_wake_waits_for_no_awake_place_and_probes_after_boot(self) -> None:
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"})
        self.rc["refresh"] = 4
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far alias\nmac"):
            self.once()
            self.assertEqual(self.placed(), ["mac"], "the first task takes the awake place")
            script = os.path.join(self.wavedir, "logs", "drive-runs", "wake.sh")
            self.assertEqual(self.launch_wakes(), [assign.wake_argv(self.cfg, "far", script, assign.wake_anchor(self.cfg, "far"))])
            self.assertEqual(self.ledger()[-2:], [(wave.WAKE, "wake", "waking")] * 2)
            self.state, self.rows = "RUNNING", [row("t50", agent_host="mac")]
            self.rc["bg-run.sh wait"], self.out["bg-run.sh wait"] = 3, "RUNNING after 1 s of --within 1\n"
            self.once()
            self.assertIn(["bg-run.sh", "wait", self.runs, "--within", "1"], self.calls)
            self.assertEqual((self.launch_wakes(), self.launched()), ([], []))
            self.assertNotIn(["refresh", "far"], self.calls)
            self.rc, self.out = {}, {}
            self.once()
            self.assertEqual(self.placed(), ["far"])
            self.assertLess(self.calls.index(["refresh", "far"]), self.calls.index(self.launched()[0]))
            self.assertEqual(self.ledger()[-3], (wave.WAKE, "wake", "woke"))

    def test_launch_wake_failures_and_lost_intent_spend_one_attempt_per_task(self) -> None:
        self.rc["refresh"] = 4
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far\nmac"):
            for i, (end, why) in enumerate(((3, "a person must wake far by hand"), (1, "did not confirm it is up"),
                                             (None, "run is unrecorded"), (0, "woke far"))):
                self.queue({"task": f"t5{i}", "profile": "sol", "hosts": ["far"]})
                self.once()
                self.assertEqual(len(self.launch_wakes()), 1)
                if end is None:
                    path = os.path.join(self.wavedir, "logs", "drive.jsonl")
                    with open(path) as f:
                        lines = f.readlines()
                    with open(path, "w") as f:
                        f.writelines(lines[:-1])
                self.out["bg-run.sh wait"] = f"rc={end}\n"
                self.assertIn(why, self.once()[1])
                self.assertEqual((self.launch_wakes(), self.launched()), ([], []), "even a zero still needs a passing probe")
                self.clock += wavedrive.RETRY
                self.once()
                self.assertEqual(self.launch_wakes(), [], "a restart and a fresh failed probe spend no second wake")

    def test_a_name_ssh_refuses_is_never_woken_and_is_told_to_be_checked(self) -> None:
        """ludics#2137: ``refresh`` exits 4 for both; its line alone tells a refused name from a box that does not answer."""
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far"]})
        self.rc["refresh"] = 4
        unknown = "far: the state of its skills checkout is unknown"
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far\nmac"):
            for line, woken, advice in (
                (f"REFRESH UNRESOLVED {unknown} (ssh: Could not resolve hostname far: Name or service not known; {sshlog.ADVICE})", 0,
                 "no wake mends a name: check it, or drain it"),
                (f"REFRESH UNREACHABLE {unknown}", 1, "wake or repair the box, or drain it"),
            ):
                with self.subTest(line=line):
                    self.out["refresh"] = line + "\n"
                    out = self.once()[1]
                    self.assertEqual((len(self.launch_wakes()), self.launched()), (woken, []))
                    self.assertIn(f"no task is placed on far (asked again every 300 s): {line}; {advice}", out)

    def test_launch_wake_requires_a_lease_and_an_unambiguous_box(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far"]})
        self.rc["refresh"] = 4
        self.cfg = dataclasses.replace(self.cfg, boxes="mac far")
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far mac") as endpoints:
            self.assertIn("is not woken", self.once()[1])
            self.assertEqual(self.launch_wakes(), [])
            endpoints.return_value = "far\nmac"
            self.lease_gate.return_value = 4
            self.once()
            self.assertEqual(self.launch_wakes(), [])
            self.lease_gate.return_value = 6
            self.assertIn("coordinator lease lost", self.once()[1])
            self.assertEqual(self.launch_wakes(), [])
            self.lease_gate.return_value = 0
            self.once()
            self.assertEqual(len(self.launch_wakes()), 1)

    def test_launch_wake_respects_windows_capacity_and_refusals(self) -> None:
        self.window("m1")
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far"]})
        self.rc["refresh"] = 4
        with (self.world(), mock.patch.object(execution, "endpoint_map", return_value="far\nmac"),
              mock.patch.object(wavedrive, "listing", side_effect=self.snapshot)):
            self.once()
            self.assertNotIn(["refresh", "far"], self.calls)
            self.assertEqual(self.launch_wakes(), [])
            self.conclude("m1")
            self.rc["refresh"] = 1
            self.once()
            self.assertEqual(self.launch_wakes(), [], "a checkout refusal is not sleep")
            self.rc["refresh"] = 4
            self.queue(*({"task": t, "profile": "sol", "hosts": ["far"]} for t in ("t50", "t51")))
            self.once()
            self.assertEqual(len(self.launch_wakes()), 1, "one wake for both waiting tasks")

    def test_launch_wake_after_a_window_still_exhausts_awake_places_first(self) -> None:
        self.window("m1")
        self.cfg = dataclasses.replace(self.cfg, lab_host="remote-lab", local_box="mac")
        data = wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED)
        data["hosts"] = {**data["hosts"], "other": {"checkout": "/other/repo", "scratch": "/other/scratch"}}
        self.write("wave.json", json.dumps(data))
        self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 3, "other": 2, "mac": 1})
        self.rc["refresh"] = 4
        with (self.world(), mock.patch.object(execution, "endpoint_map", return_value="far\nother\nmac"),
              mock.patch.object(wavedrive, "listing", side_effect=self.snapshot)):
            self.once()
            self.assertEqual((self.placed(), self.launch_wakes()), (["mac"], []))
            self.assertNotIn(["refresh", "far"], self.calls)
            self.rows, self.state = [row("t50", agent_host="mac")], "RUNNING"
            self.queue({"task": "t51", "profile": "sol"}, capacity={"far": 3, "other": 2, "mac": 1})
            self.once()
            self.assertNotIn(["refresh", "far"], self.calls)
            script = os.path.join(self.wavedir, "logs", "drive-runs", "wake.sh")
            self.assertEqual(self.launch_wakes(), [assign.wake_argv(self.cfg, "other", script, assign.wake_anchor(self.cfg, "other"))])

    def test_launch_wake_failed_spawn_is_spent_even_under_an_alias(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far"]})
        self.rc = {"refresh": 4, "bg-run.sh spawn": 1}
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far alias\nmac"):
            self.assertIn("could not be started", self.once()[1])
            data = wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED)
            data["hosts"] = {"alias": data["hosts"]["far"]}
            self.write("wave.json", json.dumps(data))
            self.queue({"task": "t50", "profile": "sol", "hosts": ["alias"]}, capacity={"alias": 1})
            self.once()
            self.assertIn(["refresh", "alias"], self.calls)
            self.assertEqual(self.launch_wakes(), [])

    def test_launch_wake_of_a_prepared_box_only_when_it_cannot_move_elsewhere(self) -> None:
        self.manifest("t50", "far", B)
        self.rows = [row("t50", state="pending")]
        self.queue({"task": "t50", "profile": "sol"})
        self.rc["refresh"] = 4
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far\nmac"):
            self.once()
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t50", "--host-away", "far"]])
            self.assertEqual(self.launch_wakes(), [])
            self.rows = [row("t51", state="pending")]
            self.manifest("t51", "far", B)
            self.queue({"task": "t51", "profile": "sol", "hosts": ["far"]})
            self.once()
            self.assertEqual((len(self.launch_wakes()), self.launched()), (1, []))
            self.rc = {}
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["launch"])

    def test_a_box_that_does_not_answer_takes_no_placed_task_and_is_told_once(self) -> None:
        """THE PROBE: a placed task never goes to a box that is asleep, where its launch would end unknown and final."""
        tasks: list[dict[str, Any]] = [{"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"},
                                       {"task": "t52", "profile": "sol", "host": "far"}]
        self.queue(*tasks, capacity={"far": 3, "mac": 2})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.rc["refresh"], self.out["refresh"] = 4, "REFRESH UNREACHABLE far: the state of its skills checkout is unknown\n"
        self.state = "RUNNING"
        told = ("no task is placed on far (asked again every 300 s): REFRESH UNREACHABLE far: the state of its skills checkout is unknown;"
                " wake or repair the box, or drain it (capacity 0 in queue.json)")
        with self.world(), mock.patch.object(execution, "endpoint_map", return_value="far\nmac"):
            self.tick(driver)
            self.assertEqual(self.launch_wakes(), [])
            self.assertEqual(self.placed(), ["mac", "mac", "far"], "the next box takes the placed tasks; a named host is the coordinator's")
            self.assertEqual((self.calls.count(["refresh", "far"]), self.attention()), (1, [told]), "asked once, told once")
            self.rows = [row("t50", agent_host="mac"), row("t51", state="merged #7", agent_host="mac"), row("t52")]
            self.lease_gate.return_value = 4  # no wake can be sent, so the ordinary probe clock applies
            self.queue(*tasks, {"task": "t53", "profile": "sol"}, {"task": "t54", "profile": "sol"}, capacity={"far": 3, "mac": 2})
            self.tick(driver)
            self.assertEqual((self.placed(), self.calls.count(["refresh", "far"])), (["mac"], 0), "not asked again before its time")
            self.rows.append(row("t53", agent_host="mac"))
            self.clock += wavedrive.RETRY
            self.tick(driver)
            self.assertEqual((self.placed(), self.calls.count(["refresh", "far"]), self.attention()), ([], 1, [told]),
                             "asked again, and an unchanged answer is not told again")
            self.clock += wavedrive.RETRY
            self.rc = {}
            self.tick(driver)
            self.assertEqual(self.placed(), ["far"], "a box that answers again takes the task")

    def test_a_box_whose_launch_gates_refused_takes_no_placed_task_until_the_retry(self) -> None:
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 5, "mac": 1})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.rc, self.out = {"wave launch": 1}, {"wave launch": "LAUNCH REFUSED far/w1-50: preflight: no claude login\n"}
        with self.world():
            self.tick(driver)
            self.assertEqual((self.placed(), driver.ledger[-1]["status"]), (["far"], "retry"), "the refusal ends the pass")
            self.manifest("t50", "far", B)
            self.rows = [row("t50", state="pending")]
            self.rc, self.out = {}, {}
            self.out["wave launch"] = "WAVE LAUNCH t51: launched mac/w1-51 worktree /w standing x\n"
            self.once()
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t50", "--host-away", "far"]],
                             "the retry survives restart and t50 keeps mac's place for this pass")
            self.rows = []
            self.once()
            self.assertEqual(self.placed(), ["mac"], "the next prep moves inside the backoff")
            self.assertEqual(self.launched()[0][3], "t50")

    def test_a_launch_refused_for_the_coordinators_own_checkout_shuts_no_box_and_is_told_once(self) -> None:
        """ludics#2179: no other box can mend that checkout, so the refusal says nothing of the box it named."""
        own = "the coordinator's own checkout /srv/ludics is not at main, and the box was not asked: REFRESH FAILED mac: "
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol"}, capacity={"far": 5, "mac": 1})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))

        def refused(task: str, why: str) -> None:
            self.rc, self.out = {"wave launch": 1}, {"wave launch": f"LAUNCH REFUSED far/w1-{task[1:]}: {why}\n"}

        def told(task: str, why: str) -> bool:
            """Whether one tick raised it: the retry's own line, which is no attention, quotes the refusal every time."""
            refused(task, own + why)
            return f"DRIVE ATTENTION {task} launch: every queued launch is refused until this checkout is repaired" in self.tick(driver)

        with self.world():
            self.assertTrue(told("t50", "main does not fast-forward"))
            self.assertIn("/srv/ludics is not at main", self.attention()[0])
            self.assertEqual((self.placed(), driver.shut), (["far"], {}))
            self.manifest("t50", "far", B)
            self.rows = [row("t50", state="pending")]
            self.assertFalse(told("t51", "main does not fast-forward"), "one checkout is told once, whichever task meets it")
            self.assertEqual((self.placed(), driver.shut), (["far"], {}), "the box stays open to the next task")
            self.manifest("t51", "far", B)
            self.rows.append(row("t51", state="pending"))
            self.assertEqual((self.tick(driver), self.launched()), ("", []), "each task still waits for its own retry, and none moves")
            self.assertEqual(len(self.attention()), 1)
            self.clock += wavedrive.RETRY
            self.assertTrue(told("t50", "2 local changes"), "another reason is told")
            refused("t51", "preflight: no claude login")
            self.assertIn("DRIVE ATTENTION t51 launch: the queued launch was refused and is tried again", self.tick(driver),
                          "t51's first refusal of its own is told, though its launch was refused before")
            self.assertEqual(list(driver.shut), ["far"], "a box's own refusal shuts it as before")
            self.clock += wavedrive.RETRY
            self.assertTrue(told("t50", "2 local changes"), "a checkout refused again after a launch got past it is told again")
            self.rc, self.out = {"wave launch": 3}, {"wave launch": "WAVE LAUNCH t51: launched far/w1-51 worktree /w standing x\n"}
            self.assertIn("DRIVE ATTENTION t51 launch: wave launch exit 3", self.tick(driver))
            self.clock += wavedrive.RETRY
            self.assertTrue(told("t50", "2 local changes"), "...as after one that started a worker and left a NOTE")

    def test_an_ended_codex_login_is_attention_once_for_its_box_and_stops_no_launch(self) -> None:
        """ludics#2446, each tick a driver of its own: what was told is read from the attention records."""
        def launch(task: str, box: str, login: str, rc: int = 0, said: str = "") -> list[str]:
            """The attention one launch of ``task`` on ``box`` raised about a login."""
            self.queue({"task": task, "profile": "sol", "host": box}, capacity={"far": 5, "mac": 5})
            self.rows, before = [], len(self.attention())
            self.rc = {"wave launch": rc}
            self.launch_status = {"host": box, "outcome": "pre-start" if rc else "started", **({"codex_login": login} if login else {})}
            self.out = {"wave launch": f"WAVE LAUNCH {task}: launched\n" if rc == 0 else f"LAUNCH REFUSED {box}/w1: a halt\n",
                        "wave launch stderr": said}
            self.once()
            self.assertEqual(self.ledger()[-1], (-1, "launch", "answered" if rc == 0 else "retry"))
            return [line for line in self.attention()[before:] if "CODEX LOGIN ENDED" in line]

        quoted = ("preflight note for far/w1: (changes outside the served tree, ignored: .claude/draft\n"
                  f"{wavedrive.CODEX_ENDED.format(box='far')} )\n")
        with self.world():
            self.assertEqual(launch("t49", "far", "ok", said=quoted), [], "nothing launch prints is read for it")
            self.assertEqual(launch("t48", "far", "", said=quoted), [], "nor where the status says nothing of a login")
            [line] = launch("t50", "far", "ended")
            self.assertIn(wavedrive.CODEX_ENDED.format(box="far"), line)
            self.assertEqual(launch("t51", "far", "ended"), [], "once for the box, not at every launch")
            self.assertEqual(len(launch("t52", "mac", "ended")), 1, "another box is told")
            self.assertEqual(launch("t53", "far", "unknown"), [])
            self.assertEqual(launch("t54", "far", "ended", rc=1), [], "no later answer re-arms it")

    def test_an_own_checkout_refusal_names_the_whole_checkout_whatever_the_workers_name(self) -> None:
        self.queue({"task": "t50", "profile": "sol"})
        checkout = "/srv/" + "deep/" * 80 + "ludics"
        self.rc["wave launch"] = 1
        self.out["wave launch"] = (f"LAUNCH REFUSED far/{'w' * 235}-50: the coordinator's own checkout {checkout} is not at main, and the"
                                   " box was not asked: REFRESH FAILED mac: main does not fast-forward\n")
        with self.world():
            self.once()
        self.assertEqual(len(self.attention()), 1)
        self.assertIn(f"{checkout} is not at main, and the box was not asked: REFRESH FAILED mac: main does not fast-forward", self.attention()[0])

    def records(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The last ledger line and the last attention record, each read as one line of its file."""
        lines: list[dict[str, Any]] = []
        for name in ("drive.jsonl", "attention.jsonl"):
            with open(os.path.join(self.wavedir, "logs", name)) as f:
                lines.append(json.loads(f.read().splitlines()[-1]))
        return lines[0], lines[1]

    def test_a_refused_launch_keeps_every_joined_refusal_and_its_repair(self) -> None:
        """A WHOLE REFUSAL (ludics#2334): preflight joins what its checks found, over several lines where a tool said several."""
        notes = "; ".join(f"check {n} found /srv/{'deep/' * 20}{n} stale\n  (git said so)" for n in range(12))
        text = f"LAUNCH REFUSED far/w1-50: PREFLIGHT REFUSED far: {notes}; repair it: `tmux set-environment -gu GH_TOKEN`"
        whole = " ".join(text.split("\n"))
        self.assertGreater(len(whole), wavedrive.LINE_WIDTH)
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rc["wave launch"], self.out["wave launch"], self.launch_status = 1, "preparing\n" + text + "\n", {"outcome": "pre-start"}
        with self.world():
            out = self.once()[1]
        ledger, told = self.records()
        self.assertEqual((ledger["status"], ledger["note"]), ("retry", whole))
        self.assertEqual(told["why"], f"the queued launch was refused and is tried again every {wavedrive.RETRY} s: {whole}")
        self.assertIn(f"DRIVE ATTENTION t50 launch: {told['why']}\n", out)
        self.assertIn(f"DRIVE t50 launch: launch retry: {whole[:wavedrive.LINE_WIDTH]} ... (whole in {self.wavedir}/logs/drive.jsonl)\n", out)
        # The heartbeat, which can be newer or older than the driver, prints one line per record.
        own, lines = wave.driver_lines(wave.load_wave(self.path, "drive"))
        self.assertEqual(lines, [f"HEARTBEAT attention t50 launch: {told['why']}"])
        self.assertNotIn("\n", own[0])

    def end_of_launch(self, rc: int, status: dict[str, Any] | None, out: str, err: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """The records one tick leaves of a launch that ended so."""
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rc["wave launch"], self.out["wave launch"], self.out["wave launch stderr"], self.launch_status = rc, out, err, status
        with self.world():
            self.once()
        records = self.records()
        os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
        return records

    def test_a_launch_refused_past_its_reservation_is_final_whatever_its_lines_say(self) -> None:
        """Each layout is a producer's in workers.py: a retry would find the reservation spent, so THE STATUS vetoes it. The
        attention has the cause, which is on stderr, and the outcome, which is on stdout."""
        record = json.dumps({"state": "concluded", "request_id": "wv-t50-far-iterate", "request": {"wave": "wv"}}, indent=2) + "\n"
        halted = "LAUNCH REFUSED far/w1-50: launches are halted"
        tmux = "LAUNCH REFUSED far/w1-50: tmux on far has a stale environment -- `fleet-worker.sh preflight far` names the repair"
        unstarted = "LAUNCH NOT STARTED wv-t50-far-iterate: far-side startup refused before starting anything"
        spent = "EXECUTION REFUSED: assignment already dispatched (state dispatched); reconcile, never run twice"
        kept = "LAUNCH REFUSED far/w1-50: standing reservation failed; worktree kept"
        ran = "LAUNCH REFUSED far/w1-50: tmux failed after the worker's run.sh had started: `fleet-worker.sh status far w1-50` reads what ran"
        unknown = "LAUNCH UNKNOWN far/w1-50: reservation wv-t50-far-iterate remains dispatched"
        for name, rc, status, out, err, why in (
                ("the gate past the reservation", 1, {"outcome": "not-started"}, f"{halted}\n{unstarted}\n", record, f"{halted} {unstarted}"),
                ("the far side's start", 1, {"outcome": "not-started"}, unstarted + "\n", f"{tmux}\n{record}", f"{tmux} {unstarted}"),
                ("the reservation itself", 1, {"outcome": "uncertain"}, kept + "\n", spent + "\n", f"{spent} {kept}"),
                ("a worker that may run", 4, {"outcome": "uncertain"}, unknown + "\n", ran + "\n", f"{ran} {unknown}"),
                ("another launch's status", 1, {"outcome": "pre-start", "launch_id": "another"}, f"{halted}\n{unstarted}\n", "",
                 f"{halted} {unstarted}"),
                ("no status", 1, None, f"{halted}\n{unstarted}\n", "", f"{halted} {unstarted}")):
            with self.subTest(name):
                ledger, told = self.end_of_launch(rc, status, out, err)
                self.assertEqual((ledger["status"], ledger.get("holds")), ("attention", "far"))
                self.assertEqual(told["why"], f"wave launch exit {rc}: {why}; the task is yours from here")
                self.assertEqual(ledger["note"], told["why"])

    def test_a_launch_refused_on_stderr_before_its_reservation_is_retried_with_its_own_reason(self) -> None:
        """workers.fetch_base's refusal, behind the harmless NOTE of waveprep.check_rivals on stdout."""
        fetch = "LAUNCH REFUSED: fetch failed in /srv/repo"
        ledger, told = self.end_of_launch(1, {"outcome": "pre-start"}, "WAVE LAUNCH NOTE t50: open PR #9 mentions issue number #50\n",
                                          f"reading\n{fetch}\n")
        self.assertEqual((ledger["status"], ledger["note"], ledger["shut"]), ("retry", fetch, "far"))
        self.assertEqual(told["why"], f"the queued launch was refused and is tried again every {wavedrive.RETRY} s: {fetch}")

    def test_a_started_worker_with_notes_is_told_with_them(self) -> None:
        lines = ["WAVE LAUNCH NOTE t50: the row is not confirmed set (board set exit 4)", "WAVE LAUNCH t50: launched far/w1-50 worktree /w standing x"]
        lost = "BOARD SET UNREACHABLE wv: the anchor did not answer"
        ledger, told = self.end_of_launch(3, {"outcome": "started"}, "\n".join(lines) + "\n", f"writing\n{lost}\n")
        self.assertEqual((ledger["status"], ledger["holds"]), ("attention", "far"))
        self.assertEqual(told["why"], f"wave launch exit 3: {lost} {' '.join(lines)}; the task is yours from here")

    def test_a_refused_prep_or_unprep_is_told_from_its_reason_on(self) -> None:
        """A WHOLE REFUSAL (ludics#2334): a prep that failed midway says why first, and what it had made after."""
        why = "WAVE PREP FAILED t50: " + "/deep" * 80 + ": No space left on device"
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rc["wave prep"], self.out["wave prep"] = 1, f"WAVE PREP t50: project part x\n{why}\nWAVE PREP MADE t50: nothing\n"
        self.rc["refresh"], self.out["refresh"] = 1, "REFRESH FAILED mac: " + "x" * 400 + " end\n"
        with self.world():
            self.once()
            self.assertIn(f"was not prepared: {why} WAVE PREP MADE t50: nothing; launch it by hand (the refresh of mac's skills checkout"
                          f" before it: REFRESH FAILED mac: {'x' * 400} end)", self.attention()[0])
            self.queue({"task": "t51", "profile": "sol", "host": "far"})
            self.manifest("t51", "far", A)
            self.rows = [row("t51", state="pending")]
            why = "WAVE UNPREP FAILED t51 at branch: " + "/deep" * 80 + ": in use"
            self.rc["wave unprep"], self.out["wave unprep"] = 1, f"{why}\nWAVE UNPREP t51: nothing removed\n"
            self.once()
        ledger, told = self.records()
        self.assertIn(f"its un-prepare refused: {why} WAVE UNPREP t51: nothing removed; it is yours", told["why"])
        self.assertEqual(ledger["note"], told["why"])

    def test_a_queue_failure_said_on_stderr_alone_is_told_by_every_caller(self) -> None:
        """A WHOLE REFUSAL (ludics#2334): a verb that never ran says why on stderr, its stdout empty."""
        why = "fleet-worker.sh: No such file or directory"
        for verb, rc, told in (("wave prep", 127, f"the queued task was not prepared: {why}; launch it by hand (the refresh of mac's"
                                         f" skills checkout before it: {why})"),
                           ("wave prep", waveprep.CONFIG_CHANGED, why),
                           ("wave unprep", 127, f"its un-prepare refused: {why}; it is yours"),
                           ("wave launch", 127, f"wave launch exit 127: {why}; the task is yours from here")):
            with self.subTest(verb, rc=rc), self.world():
                self.queue({"task": "t50", "profile": "sol", "host": "far"})
                self.rows = []
                if verb == "wave unprep":
                    self.manifest("t50", "far", A)
                    self.rows = [row("t50", state="pending")]
                self.rc = {verb: rc, "refresh": 127}
                self.out = {f"{key} stderr": f"{why}\n" for key in self.rc}
                self.once()
                [said] = self.attention()
                self.assertIn(told, said)
            for log in ("drive.jsonl", "attention.jsonl"):
                if os.path.exists(path := os.path.join(self.wavedir, "logs", log)):  # a non-final line is on no ledger
                    os.unlink(path)

    def test_a_refresh_is_told_from_stdout_and_from_stderr_when_that_is_blank(self) -> None:
        unresolved = "REFRESH UNRESOLVED far: ssh does not know the name"
        wake, check = "wake or repair the box", "no wake mends a name: check it"
        for rc, out, err, told, act in (
                (127, "", "fleet-worker.sh: No such file or directory", "fleet-worker.sh: No such file or directory", wake),
                (4, "REFRESH UNREACHABLE far: no answer", "LEASE UNKNOWN x: an aside", "REFRESH UNREACHABLE far: no answer", wake),
                (4, unresolved, "LEASE UNKNOWN x: an aside", unresolved, check),
                (4, "", unresolved, unresolved, wake), (4, "", "", "refresh exit 4", wake)):
            with self.subTest(rc=rc, out=out, err=err), self.world():
                self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 1})
                self.rc["refresh"], self.out["refresh"], self.out["refresh stderr"] = rc, out + "\n" * bool(out), err + "\n" * bool(err)
                self.once()
                said = self.attention()[0]
                self.assertIn(f"no task is placed on far (asked again every 300 s): {told}; {act}, or drain it", said)
            os.unlink(os.path.join(self.wavedir, "logs", "attention.jsonl"))

    def test_a_runaway_text_is_cut_where_it_says_and_kept_whole_in_a_file(self) -> None:
        said = "WAVE PREP REFUSED t50: " + "".join(f"{n} " for n in range(2 * wavedrive.TEXT_BOUND)) + "end"
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rc["wave prep"], self.out["wave prep"] = 1, said + "\n"
        with self.world():
            self.once()
        ledger, told = self.records()
        self.assertEqual(ledger["note"], told["why"])
        kept = os.listdir(os.path.join(self.wavedir, "logs", "drive-texts"))
        self.assertEqual(len(kept), 1, "the attention record and the ledger line name one file")
        path = os.path.join(self.wavedir, "logs", "drive-texts", kept[0])
        self.assertIn(f"the whole text is {path} ...]", told["why"])
        self.assertTrue(told["why"].endswith(" end; launch it by hand"), "what to do is at the end, and is kept")
        self.assertLess(len(told["why"]), wavedrive.TEXT_BOUND + 500)
        with open(path) as f:
            self.assertEqual(f.read(), f"the queued task was not prepared: {said}; launch it by hand")

    def refused_preparation(self) -> None:
        self.queue({"task": "t50", "profile": "sol"})
        self.rc["wave launch"] = 1
        self.out["wave launch"] = "LAUNCH REFUSED far/w1-50: preflight refused"
        self.once()
        self.assertEqual(self.placed(), ["far"])
        self.rc, self.out = {}, {}
        self.manifest("t50", "far", B)
        self.rows = [row("t50", state="pending")]

    def test_move_recovery_retries_a_reusable_checkout_on_its_original_host(self) -> None:
        with self.world():
            self.refused_preparation()
            self.rc["wave unprep"] = 5
            self.once()
            self.assertEqual(self.ledger()[-1], (-1, "launch", "retry"))
            self.once()
            self.assertEqual(self.launched(), [])
            self.clock += wavedrive.RETRY
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["launch"])

    def test_kept_checkout_on_a_drained_box_needs_one_manual_inspection(self) -> None:
        with self.world():
            self.refused_preparation()
            self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 0, "mac": 1})
            self.rc["wave unprep"] = waveunprep.KEEP_PREP
            before = len(self.attention())
            self.once()
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t50", "--host-away", "far"]])
            for _ in range(2):
                self.clock += wavedrive.RETRY
                self.once()
                self.assertEqual(self.launched(), [])
            self.assertEqual(self.ledger()[-1], (-1, "launch", "attention"))
            [notice] = self.attention()[before:]
            self.assertIn("far is drained", notice)
            self.assertIn("Inspect it by hand", notice)

    def test_kept_checkout_on_a_shut_box_retries_without_repeating_notices(self) -> None:
        with self.world():
            self.refused_preparation()
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            self.rc = {"refresh": 1, "wave unprep": waveunprep.KEEP_PREP}
            self.out["wave unprep"] = "checkout kept"
            for _ in range(3):
                self.tick(driver)
                self.assertEqual([c[1] for c in self.launched()], ["unprep"])
                self.clock += wavedrive.RETRY
            self.assertEqual(sum("checkout kept" in line for line in self.attention()), 1)
            self.rc = {"wave launch": 1, "wave unprep": waveunprep.KEEP_PREP}
            self.out["wave launch"] = "LAUNCH REFUSED far/w1-50: preflight refused"
            self.once()
            self.once()
            self.assertEqual(sum("checkout kept" in line for line in self.attention()), 1)
            self.assertEqual(sum("the queued launch was refused" in line for line in self.attention()), 1)
            self.clock += wavedrive.RETRY
            self.rc = {}
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["launch"])

    def test_move_recovery_finishes_after_a_lost_row_ack_inside_the_backoff(self) -> None:
        with self.world():
            self.refused_preparation()
            self.rc["wave unprep"] = 4
            self.once()
            self.rows = []
            path = os.path.join(self.wavedir, "prep", "t50.json")
            with open(path) as f:
                manifest = json.load(f)
            with open(path, "w") as f:
                json.dump({**manifest, "done": ["ready", waveunprep.FENCE], "moving_from": "far"}, f)
            self.rc = {}
            self.once()
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t50", "--host-away", "far"]])

    def test_move_recovery_keeps_a_host_refusal_past_the_tasks_launch(self) -> None:
        with self.world():
            self.refused_preparation()
            self.once()
            self.rows = []
            self.once()
            self.assertEqual(self.placed(), ["mac"])
            self.queue({"task": "t51", "profile": "sol", "hosts": ["far"]})
            self.once()
            self.assertEqual(self.launched(), [])
            self.clock += wavedrive.RETRY
            self.once()
            self.assertEqual(self.placed(), ["far"])

    def test_move_recovery_rechecks_capacity_when_the_manifest_host_differs(self) -> None:
        self.manifest("t50", "mac", B)
        self.rows = [row("t50", state="pending")]
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far", "mac"]},
                   {"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 1})
        with self.world():
            self.assertIn("queue.json gives that box no capacity", self.once()[1])
            self.assertEqual(self.launched()[0][3], "t51")

    def test_a_task_prepared_on_a_box_no_placement_would_choose_still_launches_there(self) -> None:
        """A prepared task is placed no second time: its box is asked for a capacity, and for nothing a new placement asks.
        (PR #1861, round 1: with the one capacity box token-bound, the prepared task refused the whole queue.)"""
        self.legs("far")
        self.cfg = dataclasses.replace(self.cfg, boxes="mac far", slots="far=3", gpu_tokens="far=1", cpu_on_tokens="")
        self.manifest("t50", "far", B)
        self.manifest("t52", "far", B)
        self.rows = [row("t50", state="pending"), row("t52", state="pending")]
        self.queue({"task": "t50", "profile": "sol"}, {"task": "t51", "profile": "sol", "host": "far"},
                   {"task": "t52", "profile": "sol", "legs": ["far"]}, capacity={"far": 3})
        with self.world():
            out = self.once()[1]
            self.assertNotIn("DRIVE QUEUE REFUSED", out)
            self.assertEqual([c[1:4:2] for c in self.launched()],
                             [["launch", "t50"], ["prep", "t51"], ["launch", "t51"], ["launch", "t52"]],
                             "the prepared tasks launch on far, token-bound or a leg of theirs, and the named one beside them")
            self.rows = []
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.assertIn("task \"t52\" names no host, and no box with a capacity is open to it", self.once()[1],
                          "not yet prepared, the entry whose leg is far has no box")

    def test_a_placed_task_is_told_when_every_box_it_may_launch_on_is_drained(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "hosts": ["far", "mac"]}, {"task": "t51", "profile": "sol"}, capacity={"far": 0, "mac": 0})
        drained = ("launch: the queued task is due, and every box it may launch on is drained (capacity 0 in queue.json: far,mac), so it"
                   " is not launched; it waits until a capacity is raised")
        with self.world():
            out = self.once()[1]
            self.assertEqual([out.count(f"DRIVE ATTENTION {task} {drained}") for task in ("t50", "t51")], [1, 1], out)
            self.assertEqual(self.launched(), [])
            self.queue({"task": "t50", "profile": "sol", "hosts": ["far", "mac"]}, {"task": "t51", "profile": "sol"}, capacity={"far": 0, "mac": 1})
            out = self.once()[1]
            self.assertEqual((self.placed(), "drained" in out), (["mac"], False), "one box with a capacity is where it goes")

    def test_a_placed_task_that_is_prepared_launches_where_it_was_prepared(self) -> None:
        self.manifest("t50", "far", B)
        self.rows = [row("t50", state="pending")]
        with self.world():
            self.queue({"task": "t50", "profile": "sol", "hosts": ["mac"]}, capacity={"far": 1, "mac": 5})
            self.assertIn("DRIVE ATTENTION t50 launch: the task is prepared on far, and the queue names mac for it: a prepared task"
                          " launches where it was prepared", self.once()[1])
            self.assertEqual(self.launched(), [])
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.queue({"task": "t50", "profile": "sol"}, capacity={"mac": 5})
            self.assertIn("DRIVE QUEUE REFUSED wv: ", self.once()[1])
            self.assertIn("task \"t50\" is prepared on 'far', which has no capacity", self.attention()[-1],
                          "as a host with no capacity refuses the file for a task that names it")
            self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 1, "mac": 5})
            self.once()
            self.assertEqual([c[1:4] for c in self.launched()], [["launch", self.path, "t50"]], "no second placement, no prep")
            self.assertIn(["refresh", "far"], self.calls, "probe before risking an unknown launch")

    def test_a_drained_preparation_moves_only_if_the_host_was_not_approved(self) -> None:
        self.manifest("t50", "far", B)
        self.queue({"task": "t50", "profile": "sol"}, capacity={"far": 0, "mac": 1})
        with self.world():
            self.rows = [row("t50", state="pending", reassignment_reason="approved on far")]
            self.assertIn("every box it may launch on is drained", self.once()[1])
            self.assertEqual(self.launched(), [])
            self.rows = [row("t50", state="pending")]
            self.assertNotIn("every box", self.once()[1])
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t50", "--host-away", "far"]])
            self.rows = []
            self.once()
            self.assertEqual(self.placed(), ["mac"])

    def test_a_due_task_is_refused_on_a_drained_box_with_one_line_and_launches_when_it_is_raised(self) -> None:
        """A DRAINED BOX (wavedrive.py): capacity 0 reads, holds its box's launches alone, and is no final refusal."""
        tasks = [{"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far", "after": ["t42"]},
                 {"task": "t52", "profile": "sol", "host": "mac"}]
        self.queue(*tasks, capacity={"far": 0, "mac": 1})
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        tick = lambda: captured(lambda: driver.round())[1]  # noqa: E731
        drained = "launch: the queued task is due, and its host far is drained (capacity 0 in queue.json), so it is not launched there"
        self.state = "RUNNING"
        with self.world():
            self.rows = [row("t42", state="reviewing")]  # a worker the drained box already has
            out = tick()
            self.assertNotIn("DRIVE QUEUE REFUSED", out, "0 is a capacity")
            self.assertEqual((out.count(f"DRIVE ATTENTION t50 {drained}"), out.count("DRIVE ATTENTION")), (1, 1), out)
            self.assertEqual([c[3] for c in self.launched()], ["t52", "t52"], "the drained box takes no launch, and holds up no other box's")
            self.calls.clear()
            self.rows = [row("t42", state="merged #7"), row("t52", agent_host="mac")]
            out = tick()
            self.assertEqual((out.count(f"DRIVE ATTENTION t51 {drained}"), out.count("DRIVE ATTENTION")), (1, 1),
                             "a dependent is told when it comes due, and t50 not again")
            self.assertEqual((tick(), self.launched()), ("", []))
            self.queue(*tasks, capacity={"far": 1, "mac": 1})
            tick()
            self.assertEqual([c[3] for c in self.launched()], ["t50", "t50"], "the refusal was not final: a raised capacity launches it")
            self.calls.clear()
            self.rows.append(row("t50"))
            self.queue(*tasks, capacity={"far": 0, "mac": 1})
            self.assertEqual(tick().count(f"DRIVE ATTENTION t51 {drained}"), 1, "a box drained again is told again")
            self.assertEqual(self.launched(), [])

    def test_drained_leg_warns_once_and_prep_keeps_the_leg_even_without_a_capacity(self) -> None:
        self.legs("other")
        self.queue({"task": "t50", "profile": "sol", "host": "far", "legs": ["gpu-box"]},
                   {"task": "t51", "profile": "sol", "host": "far", "legs": ["other"]},
                   capacity={"far": 2, "gpu-box": 0})
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertIn("DRIVE ATTENTION t50 launch: its leg gpu-box is drained (capacity 0 in queue.json)", out)
        self.assertEqual(len(self.attention()), 1, out)
        self.assertEqual([(c[1], c[3]) for c in self.launched()],
                         [("prep", "t50"), ("launch", "t50"), ("prep", "t51"), ("launch", "t51")])
        self.assertEqual([c[c.index("--legs") + 1] for c in self.launched() if c[1] == "prep"], ["gpu-box", "other"])

    def test_drained_legs_are_told_per_due_task_and_box_across_ticks(self) -> None:
        self.legs("mac")
        tasks = [{"task": "t50", "profile": "sol", "host": "far", "legs": ["mac", "gpu-box"]},
                 {"task": "t51", "profile": "sol", "host": "far", "legs": ["mac"], "after": ["t42"]}]
        self.queue(*tasks, capacity={"far": 2, "mac": 0, "gpu-box": 0})
        self.rc["halted"] = 1
        self.state = "RUNNING"
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))

        def warnings() -> list[str]:
            out = captured(lambda: driver.round())[1]
            return [line.split(" is drained")[0] for line in out.splitlines() if " is drained" in line]

        with self.world():
            self.rows = [row("t42", state="reviewing")]
            self.assertEqual(warnings(), ["DRIVE ATTENTION t50 launch: its leg gpu-box", "DRIVE ATTENTION t50 launch: its leg mac"])
            self.rows = [row("t42", state="merged #7")]
            self.assertEqual(warnings(), ["DRIVE ATTENTION t51 launch: its leg mac"])
            self.queue(*tasks, capacity={"far": 2, "mac": 0, "gpu-box": 1})
            self.assertEqual(warnings(), [])
            self.queue(*tasks, capacity={"far": 2, "mac": 0, "gpu-box": 0})
            self.assertEqual(warnings(), ["DRIVE ATTENTION t50 launch: its leg gpu-box"])
            self.assertEqual(self.launched(), [])

    def test_a_drained_box_is_told_behind_a_closed_gate_and_under_a_halt(self) -> None:
        """The launch scan ends at the first task the gate turns away; the drained box's line does not wait for it."""
        self.queue({"task": "t50", "profile": "sol", "host": "mac"}, {"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 0, "mac": 1})
        with self.world():
            for rc in ({"gate": 4}, {"gate": 1}, {"halted": 1}, {"halted": 4}):
                with self.subTest(rc=rc):
                    self.rc = rc
                    self.assertEqual(self.once()[1].count("DRIVE ATTENTION t51 launch: the queued task is due, and its host far is drained"), 1)
                    self.assertEqual(self.launched(), [])

    def test_a_prepared_task_is_not_launched_on_a_drained_box(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, capacity={"far": 0})
        self.manifest("t50", "far", B)
        with self.world():
            self.rows = [row("t50", state="pending")]
            self.assertIn("its host far is drained", self.once()[1])
            self.assertEqual(self.launched(), [])

    def test_a_drained_entry_that_disagrees_with_its_prep_is_told_the_drain_alone(self) -> None:
        """The drain is judged before the prepared record, so no mismatch is made final, or told, while the box is drained."""
        entry = {"task": "t50", "profile": "sol", "host": "far"}
        logs = os.path.join(self.wavedir, "logs")
        os.makedirs(logs, exist_ok=True)
        cases: list[tuple[str, str, dict[str, str], str]] = [
            ("host", "mac", {}, "the task is prepared on mac, and the queue names far for it"),
            ("acceptance", "far", {"acceptance": "measurement"}, "prepared with acceptance 'measurement', and the queue names no acceptance"),
            ("stage", "far", {"stage": "s1"}, "prepared with stage 's1', and the queue names no stage"),
        ]
        with self.world():
            for why, host, recorded, mismatch in cases:
                for agrees in (False, True):
                    with self.subTest(why=why, agrees=agrees):
                        for name in os.listdir(logs):
                            os.remove(os.path.join(logs, name))
                        self.manifest("t50", host, B)
                        path = os.path.join(self.wavedir, "prep", "t50.json")
                        with open(path) as f:
                            prepared = {**json.load(f), **recorded}
                        with open(path, "w") as f:
                            json.dump(prepared, f)
                        self.rows = [row("t50", state="pending", agent_host=host)]
                        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                        self.queue(entry, capacity={"far": 0, "mac": 1})
                        self.calls.clear()
                        captured(lambda d=driver: d.round() + d.round())
                        self.assertEqual(len(self.attention()), 1, self.attention())
                        self.assertIn("its host far is drained", self.attention()[0])
                        self.assertEqual((driver.ledger, self.launched()), ([], []), "nothing is final")
                        if agrees:  # raised, with the entry put right: the task launches
                            self.manifest("t50", "far", B)
                        self.queue(entry, capacity={"far": 1, "mac": 1})
                        captured(lambda d=driver: d.round())
                        self.assertEqual([c[1] for c in self.launched()], ["launch"] if agrees else [])
                        self.assertEqual([mismatch in a for a in self.attention()[1:]], [] if agrees else [True])

    def test_only_a_task_not_yet_launched_needs_its_hosts_capacity(self) -> None:
        """A finished, launched or handed-over task names a box the queue no longer lists; a pending one refuses the file."""
        tasks = [{"task": "t50", "profile": "sol", "host": "rog"}, {"task": "t51", "profile": "sol", "host": "far"}]
        ledger = os.path.join(self.wavedir, "logs", "drive.jsonl")
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        self.state = "RUNNING"

        def line(status: str) -> dict[str, Any]:
            return {"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", "status": status}
        cases: list[tuple[str, list[dict[str, Any]], dict[str, Any] | None, bool]] = [
            ("merged", [row("t50", state="merged #7", agent_host="rog")], None, True),
            ("live", [row("t50", agent_host="rog")], None, True),
            ("launched, no row yet", [], line("answered"), True),
            ("handed to the coordinator", [row("t50", state="pending", agent_host="rog")], line("attention"), True),
            ("a launch begun", [row("t50", state="pending", agent_host="rog")], {**line("launching"), "holds": "rog"}, True),
            ("never launched", [], None, False),
            ("prepared", [row("t50", state="pending", agent_host="rog")], None, False),
            ("refused before it started", [row("t50", state="pending", agent_host="rog")], {**line("retry"), "next": 0}, False),
        ]
        with self.world():
            for why, rows, entry, served in cases:
                with self.subTest(why=why):
                    self.rows = rows
                    with open(ledger, "w") as f:
                        f.write(json.dumps(entry) + "\n" if entry else "")
                    self.queue(*tasks, capacity={"far": 1})
                    out = self.once()[1]
                    self.assertEqual("task \"t50\": host 'rog' has no capacity; nothing is launched" in out, not served, out)
                    self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"] if served else [])

    def test_missing_after_is_told_once_per_list_and_is_not_final(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t43", "t42"]})
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.state = "RUNNING"
        with self.world():
            out = captured(lambda: driver.round())[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task waits only on after tasks with no row or queue entry: t42, t43;", out)
            self.assertEqual(self.launched(), [])
            self.assertEqual(driver.ledger, [], "the notice does not finalize the launch")
            self.calls.clear()
            self.assertEqual(captured(lambda: driver.round())[1], "", "the same missing list is told once")
            self.assertEqual(self.calls, [], "an already-reported missing list needs no more potentially blocking gate reads")
            self.rows = [row("t42", state="merged #7")]
            self.assertIn("no row or queue entry: t43;", captured(lambda: driver.round())[1])
            self.assertEqual(captured(lambda: driver.round())[1], "")
            self.rows.append(row("t43", state="done: measured"))
            captured(lambda: driver.round())
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "the task still starts after its prerequisites appear and land")
        self.assertEqual(len(self.attention()), 2, "only the two distinct missing lists were told")
        self.assertEqual(self.ledger(), [(-1, "launch", "launching"), (-1, "launch", "answered")])

    def test_missing_after_is_told_again_after_the_list_clears(self) -> None:
        task: dict[str, Any] = {"task": "t50", "profile": "sol", "host": "far", "after": ["t42"]}
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        self.state = "RUNNING"
        with self.world():
            for presence in ("row", "queue"):
                with self.subTest(presence=presence):
                    self.rows = []
                    self.queue(task)
                    driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    self.assertIn("no row or queue entry: t42;", captured(lambda: driver.round())[1])
                    if presence == "row":
                        self.rows = [row("t42", state="reviewing", transport="subagent")]
                    else:
                        self.rows = [row("t44", transport="subagent")]
                        self.queue({"task": "t42", "profile": "sol", "host": "far", "after": ["t44"]}, task)
                    self.assertEqual(captured(lambda: driver.round())[1], "", "a known prerequisite clears the missing list and waits silently")
                    self.rows = []
                    self.queue(task)
                    self.assertIn("no row or queue entry: t42;", captured(lambda: driver.round())[1], "the same names are told again after the list clears")
                    self.assertEqual(captured(lambda: driver.round())[1], "", "the renewed notice is still once per unchanged list")
                    self.assertEqual(driver.ledger, [])

    def test_missing_after_stays_silent_when_not_otherwise_due(self) -> None:
        task: dict[str, Any] = {"task": "t50", "profile": "sol", "host": "far", "after": ["t42", "t43"]}
        self.state = "RUNNING"
        cases: list[tuple[str, list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]] = [
            ("capacity", [row("t44")], {}, [task]),
            ("halt", [], {"halted": 1}, [task]),
            ("unreachable halt", [], {"halted": 4}, [task]),
            ("gate", [], {"gate": 1}, [task]),
            ("unreachable gate", [], {"gate": 4}, [task]),
            ("prerequisite with a row", [row("t42", state="reviewing", transport="subagent")], {}, [task]),
            ("queued prerequisite", [], {}, [{"task": "t42", "profile": "sol", "host": "far", "after": ["t43"]}, task]),
            # A native row: a CLI row past pending would hold far's one slot (slots_held), and the
            # capacity skip would then hide whether the row-not-pending guard skipped the task.
            ("already launched", [row("t50", transport="subagent")], {}, [task]),
        ]
        with self.world():
            for why, rows, rc, tasks in cases:
                with self.subTest(why=why):
                    self.rows, self.rc = rows, rc
                    self.queue(*tasks, capacity={"far": 1})
                    out = self.once()[1]
                    self.assertNotIn("DRIVE ATTENTION t50 launch: the queued task waits only", out)
                    self.assertEqual(self.launched(), [])

    def test_missing_after_does_not_hold_up_another_due_task(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42"]},
                   {"task": "t51", "profile": "sol", "host": "far", "after": ["t43"]},
                   {"task": "t52", "profile": "sol", "host": "far"})
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task waits only", out)
            self.assertIn("DRIVE ATTENTION t51 launch: the queued task waits only", out)
            self.assertEqual([c[3] for c in self.launched()], ["t52", "t52"])

    def test_a_native_entry_is_cued_once_when_due_and_never_prepared_launched_or_counted(self) -> None:
        # t53 names a native profile, t54 none in a wave whose own workers are native; t55 is a CLI task after t53.
        self.queue({"task": "t53", "profile": "opus", "after": ["t42"], "tier": "D2/D3"}, {"task": "t54", "after": ["t42"]},
                   {"task": "t55", "profile": "sol", "host": "far", "after": ["t53"]}, capacity={"far": 1})
        self.state = "RUNNING"
        gates = lambda: [c for c in self.calls if c[0] == "gate"]  # noqa: E731
        with self.world():
            self.rows = [row("t42", state="reviewing")]
            self.assertEqual((self.once()[1], self.calls, self.attention()), ("", [], []), "not while its after task is unmerged")
            self.rows = [row("t42", state="merged #7")]
            for rc, why in (({"halted": 1}, "under a halt"), ({"gate": 4}, "under a pending gate snapshot"), ({"gate": 1}, "under a refusing gate")):
                self.rc = rc
                self.once()
                self.assertEqual([a for a in self.attention() if "is due" in a], [], why)
            self.rc = {}
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t53 launch: t53 is due: launch it (its after tasks t42 merged, launches not halted, the launch"
                          " gate open): wave prep --tier D2/D3, then gate --wait right before the spawn", out)
            self.assertIn("DRIVE ATTENTION t54 launch: t54 is due: launch it (its after tasks t42 merged, launches not halted, the launch"
                          " gate open): wave prep, then gate --wait right before the spawn", out, "an entry with no tier names none")
            self.assertNotIn("no row or queue entry", out, "a CLI task after a native entry waits on its row, untold")
            self.assertEqual((self.launched(), len(gates())), ([], 1), "nothing prepared or launched, and one gate read for both cues")
            for rows in ([row("t42", state="merged #7")], [row("t42", state="merged #7"), row("t54", state="pending", transport="subagent")]):
                self.rows = rows
                self.assertNotIn("is due", self.once()[1], "a cue is told once, by a driver restarted too (each --once is a new driver)")
            self.assertEqual(self.ledger(), [(-1, "launch", "cued"), (-1, "launch", "cued")])
            self.rows = [row("t42", state="merged #7"), row("t53", transport="subagent", state="merged #9"),
                         row("t54", transport="subagent", kind="claude", state="reviewing")]
            self.once()
            self.assertEqual([c[1:4] for c in self.launched()], [["prep", self.path, "t55"], ["launch", self.path, "t55"]],
                             "once the native row merged its CLI dependent starts, and a native row holds no slot of far's one")

    def test_a_cue_takes_no_ticks_launch_and_a_native_entry_whose_after_ended_is_final(self) -> None:
        self.queue({"task": "t53", "profile": "opus"}, {"task": "t54", "profile": "opus", "after": ["t42"]},
                   {"task": "t56", "profile": "opus", "after": ["t99"]}, {"task": "t50", "profile": "sol", "host": "far"})
        self.rows = [row("t42", state="closed")]
        self.state = "RUNNING"
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t53 launch: t53 is due: launch it (it waits on no task, ", out)
            self.assertIn("DRIVE ATTENTION t54 launch: the queued task cannot come due: t42, which it comes after, ended without a merge", out)
            self.assertIn("DRIVE ATTENTION t56 launch: the queued native task waits only on after tasks with no row or queue entry: t99;"
                          " check their names, or launch them when ready; it is cued when they merge", out)
            self.assertEqual([c[1:4] for c in self.launched()], [["prep", self.path, "t50"], ["launch", self.path, "t50"]],
                             "the cue and the missing-after line took no launch: the CLI task below them started this tick")
            self.assertEqual(len([c for c in self.calls if c[0] == "gate"]), 1, "the halt and the gate are read once a tick")
            self.rows = [row("t42", state="closed"), row("t50")]
            out = self.once()[1]
            self.assertNotIn("t53", out)
            self.assertNotIn("t54", out, "the ended after is final: told once")
        self.assertEqual(self.ledger(), [(-1, "launch", "cued"), (-1, "launch", "attention"), (-1, "launch", "launching"),
                                         (-1, "launch", "answered")])

    # A TRIAGE ENTRY (wavedrive.py's header; ludics#1552): cued under a halt with an id, never prepared or launched.
    REASON = "main red at abc in test-x: t51 owns the fix"
    HALT = "HALTED 2026-12-06T10:00:00Z id=H1 t42's merge turned main red\n"

    def triage_queue(self) -> None:
        """Ordinary entries above the triage entries, native and CLI, all otherwise due on far."""
        self.queue({"task": "t53", "profile": "opus"}, {"task": "t50", "profile": "sol", "host": "far"},
                   {"task": "t51", "profile": "sol", "host": "far", "tier": "D2", "triage": self.REASON,
                    "triage_boxes": ["gpu-box", "far"], "inputs": ["src/*"]},
                   {"task": "t54", "profile": "opus", "triage": "native red"})

    def test_a_triage_entrys_cue_names_the_task_its_halt_reason_and_boxes_and_no_command(self) -> None:
        self.triage_queue()
        self.state = "RUNNING"
        self.rc["halted"], self.out["halted"] = 1, self.HALT
        with self.world():
            out = self.once()[1]
        cues = [f"t51 is due as the triage owner of halt H1: its triage reason {self.REASON!r}, its triage boxes gpu-box,far, prep with --input 'src/*'",
                "t54 is due as the triage owner of halt H1: its triage reason 'native red'"]
        self.assertEqual(self.attention(), cues, "one cue each, CLI and native, and nothing for the ordinary entries above them")
        for cue in cues:
            self.assertIn(f"DRIVE ATTENTION {cue[:3]} launch: {cue}", out)
        self.assertEqual(self.ledger(), [(-1, "launch", "attention"), (-1, "launch", "attention")], "final: each told once")

    def test_a_launches_halt_holds_the_queue_and_cues_its_triage_owner(self) -> None:
        self.triage_queue()
        self.state = "RUNNING"
        self.rc["halted"], self.out["halted"] = 1, self.HALT.replace(" id=H1 ", ",scope=launches id=H1 ")
        with self.world():
            self.once()
        self.assertEqual(self.launched(), [])
        self.assertEqual([cue[:48] for cue in self.attention()], [f"{task} is due as the triage owner of halt H1: its tr" [:48] for task in ("t51", "t54")])

    def test_drained_legs_and_triage_boxes_warn_once_per_box_only_at_the_cue(self) -> None:
        self.legs("mac")
        self.queue({"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON,
                    "legs": ["gpu-box", "mac"], "triage_boxes": ["gpu-box", "other"]},
                   {"task": "t54", "profile": "opus", "triage": "native red", "triage_boxes": ["gpu-box"]},
                   capacity={"far": 1, "gpu-box": 0, "mac": 0})
        with self.world():
            self.assertNotIn("drained", self.once()[1])
            self.rc["halted"], self.out["halted"] = 1, self.HALT
            out = self.once()[1]
            self.assertEqual(out.count("DRIVE ATTENTION"), 5, out)
            self.assertIn("DRIVE ATTENTION t51 launch: its triage box gpu-box is drained", out)
            self.assertIn("DRIVE ATTENTION t51 launch: its leg mac is drained", out)
            self.assertIn("DRIVE ATTENTION t54 launch: its triage box gpu-box is drained", out)
            self.assertEqual(out.count("is due as the triage owner of halt H1"), 2, out)
            self.assertEqual(self.launched(), [])
            self.assertEqual(self.ledger(), [(-1, "launch", "attention")] * 2, "only the cues are final")
            self.assertNotIn("DRIVE ATTENTION", self.once()[1])

    def test_a_triage_entry_after_an_unknown_task_is_told_it_is_cued_and_is_cued_once_it_merges(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far", "after": ["t42"], "triage": self.REASON})
        self.state = "RUNNING"
        self.rows = []
        self.rc["halted"], self.out["halted"] = 1, self.HALT
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            out = captured(lambda: driver.round())[1]
            self.assertIn("DRIVE ATTENTION t51 launch: the queued triage task waits only on after tasks with no row or queue entry: t42;"
                          " check their names, or launch them when ready; it is cued when they merge, if a halt with an id still stands", out)
            self.rows = [row("t42", state="merged #7")]
            self.calls.clear()
            out = captured(lambda: driver.round())[1]
            self.assertIn(f"DRIVE ATTENTION t51 launch: t51 is due as the triage owner of halt H1: its triage reason {self.REASON!r}", out)
            self.assertEqual(self.calls, [["halted"]], "cued: nothing prepared or launched")

    def test_a_triage_entry_is_never_prepared_or_launched_and_ordinary_ones_resume_after_the_halt(self) -> None:
        self.triage_queue()
        self.state = "RUNNING"
        self.rows = [row("t51", state="pending")]  # prepared by hand, its launch not made yet: still the coordinator's
        self.manifest("t51", "far", B)
        self.rc["halted"], self.out["halted"] = 1, self.HALT
        with self.world():
            self.once()
            self.assertEqual(self.calls, [["halted"]], "the halt read alone: no gate read, no prep, no launch")
            self.once()
            self.assertEqual((self.calls, self.launched()), ([["halted"]], []), "a next tick under the halt: nothing again")
            del self.rc["halted"], self.out["halted"]
            out = self.once()[1]
            self.assertIn("t53 is due: launch it (it waits on no task, launches not halted", out, "the ordinary native entry is cued")
            self.assertEqual([c[1:4] for c in self.launched()], [["prep", self.path, "t50"], ["launch", self.path, "t50"]],
                             "the ordinary CLI entry starts; the triage ones, told once, are final")
        self.assertEqual(len(self.attention()), 3)

    def test_a_triage_entry_waits_told_once_without_a_halt_it_can_name(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON},
                   {"task": "t50", "profile": "sol", "host": "far"})
        self.state = "RUNNING"
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))

        def tick() -> str:
            self.calls.clear()
            return captured(lambda: driver.round())[1]

        with self.world():
            self.assertIn("DRIVE ATTENTION t51 launch: the queued triage entry waits: no halt stands;", tick())
            self.assertEqual([c[3] for c in self.launched()], ["t50", "t50"], "the ordinary entry behind it goes on")
            self.rows = [row("t50")]
            self.assertEqual((tick(), self.launched()), ("", []), "told once per reason")
            # An ordinary entry due above it is held by any halt, not the scan's end: the owner is still told why it waits.
            self.queue({"task": "t52", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON})
            for line in ("HALTED 2026-12-06T10:00:00Z red at abc, a legacy marker\n",
                         "HALTED: cannot read HALT on anchor; launches refused\n"):
                self.rc["halted"], self.out["halted"] = 1, line
                tick()
                self.assertEqual(self.calls, [["halted"]], line)
            self.assertEqual(len([a for a in self.attention() if "the standing halt has no id" in a]), 1)
            self.rc["halted"] = 4
            self.assertEqual((tick(), self.calls), ("", [["halted"]]), "a halted that did not answer ends the scan")
            self.queue({"task": "t51", "profile": "sol", "host": "far", "triage": self.REASON})
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            self.assertEqual(tick(), "", "...and tells a triage entry nothing: it is no halt, with an id or without")
        self.assertEqual(len(self.attention()), 2, "non-final notices only")
        self.assertEqual(self.ledger(), [(-1, "launch", "launching"), (-1, "launch", "answered")], "no line of t51's")

    def test_nothing_is_prepared_while_the_launch_gate_refuses_and_the_coordinator_is_told_once(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        red = "BASE REFUSED: o/staging main: red at abc (base checker exit 1); dispatch blocked\n"
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))

        def tick() -> str:
            self.calls.clear()
            return captured(lambda: driver.round())[1]

        with self.world():
            self.rc, self.out = {"gate": 1}, {"gate stderr": "reading\n" + red}
            out = tick()
            self.assertEqual(self.calls, [["halted"], ["gate", "--target-repo", "o/staging", "--base-branch", "main", "--no-wait"]], "the gate, and nothing prepared")
            self.assertIn("DRIVE ATTENTION t50 launch: the launch gate refuses, so no queued task is prepared or launched until it passes"
                          " (read again every 300 s): BASE REFUSED: o/staging main: red at abc", out)
            self.assertEqual((tick(), self.calls), ("", [["halted"]]), "not read again before its time: one base read each RETRY")
            self.clock += wavedrive.RETRY
            self.assertEqual((tick(), [c[0] for c in self.calls]), ("", ["halted", "gate"]), "the same refusal is told once")
            self.clock += wavedrive.RETRY
            self.out["gate stderr"] = "BASE REFUSED: o/staging main: red at def (base checker exit 1); dispatch blocked\n"
            self.assertIn("red at def", tick(), "another refusal is told")
            self.rc = {"gate": 4}
            self.clock += wavedrive.RETRY
            self.assertEqual((tick(), self.launched()), ("", []), "an anchor that does not answer is the next tick's")
            self.rc = {}
            tick()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "the gate passed: prepared at the tip as it is now, and launched")
        self.assertEqual(len(self.attention()), 2)
        self.assertEqual(self.ledger(), [(-1, "launch", "launching"), (-1, "launch", "answered")],
                         "a closed gate is no line of the task's: nothing of it was made")

    def test_restarting_on_a_refused_gate_or_queue_repeats_only_the_notice(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rc["gate"] = 1
        self.out["gate stderr"] = "BASE REFUSED: red head\n"
        with self.world():
            for _ in range(2):
                self.assertIn("the launch gate refuses", self.once()[1])
                self.assertEqual([call[0] for call in self.calls], ["halted", "gate"])
            self.queue({"task": "t50", "profile": "sol", "host": "unknown"})
            for _ in range(2):
                self.assertIn("DRIVE QUEUE REFUSED", self.once()[1])
                self.assertEqual(self.calls, [])
        self.assertEqual((len(self.attention()), len(self.queue_alerts())), (4, 2))
        self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))

    def test_a_prepared_task_is_launched_by_its_own_record_or_left_to_the_coordinator(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "mac"}, {"task": "t51", "profile": "sol", "host": "far"},
                   {"task": "t52", "profile": "sol", "host": "far"}, capacity={"far": 1, "mac": 1})
        self.rows = [row("t50", state="pending"), row("t51", state="pending"), row("t52", state="pending"), row("t44")]
        self.state = "RUNNING"
        self.manifest("t50", "far", B)
        self.manifest("t51", "far", A)
        self.manifest("t52", "far", B)
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the task is prepared on far, and the queue names mac for it: a prepared task launches"
                          " where it was prepared; launch it by hand", out)
            self.assertEqual(self.launched(), [], "far is full, and mac's free slot is not the one this task would take")
            self.rows = self.rows[:3]
            out = self.once()[1]
            self.assertIn(f"DRIVE ATTENTION t51 launch: main moved since the task was prepared at {A[:12]} (now {B[:12]}): un-prepared,"
                          " to be prepared again at the tip under its own id", out)
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]],
                             "a stale base is un-prepared, never sent to a launch that can only refuse it; and it keeps its place:"
                             " t52, below it in the file, does not take far's one free place in this pass")
            self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "unprepared"), "a non-final line: the task can come due again")
            self.rows = [self.rows[0], self.rows[2]]  # what wave unprep removed: t51's row and manifest
            os.remove(os.path.join(self.wavedir, "prep", "t51.json"))
            self.once()
            self.assertEqual(self.launched(), [["wave", "prep", self.path, "t51", "--base", B, "--profile", "sol", "--host", "far", *self.held()],
                                               ["wave", "launch", self.path, "t51", "--status", self.launched()[1][5], "--launch-id", "wv-t51-1"]],
                             "...prepared again at the tip under its own id")
            self.assertIn(["refresh", "mac"], self.calls, "the agent host's served checkout is refreshed before the prep")
            self.rows.append(row("t51", state="merged #9"))
            self.once()
            self.assertEqual(self.launched(), [["wave", "launch", self.path, "t52", "--status", self.launched()[0][5], "--launch-id", "wv-t52-1"]],
                             "a task prepared at the tip is launched, not prepared again")
        self.assertEqual(len(self.attention()), 2)

    def reassigned_prep(self) -> str:
        data = wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, split="issue-number", **MIXED)
        data["profiles"] = {**MIXED["profiles"], "neon": {"transport": "cli", "kind": "gemini"}}
        self.write("wave.json", json.dumps(data))
        path, task, opts = waveprep.parse([self.path, "t50", "--base", A, "--profile", "sol",
                                           "--host", "far", "--reassignment-reason", "Needs the far host"])
        prep = waveprep.build(self.cfg, path, task, opts)
        waveprep.record(prep, "ready")
        fields = dict(field.split("=", 1) for field in waveprep.board_fields(prep, "/brief"))
        self.rows = [{"task": task, "fields": fields}]
        self.queue({"task": task, "profile": "sol", "host": "far"})
        return prep.manifest

    def test_stale_reprep_keeps_the_approval_after_a_driver_restart(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual([call[:4] for call in self.launched()], [["wave", "unprep", self.path, "t50"]], out)
            [unprep] = self.launched()
            self.assertEqual(unprep[:-1], ["wave", "unprep", self.path, "t50", "--reassignment-approval"], out)
            self.rows = []
            os.remove(path)  # unprep removed the row and archived the manifest
            with open(self.path) as f:
                edited = json.load(f)
            edited["profiles"]["alias"] = edited["profiles"]["sol"]
            with open(self.path, "w") as f:
                json.dump(edited, f)
            self.queue({"task": "t50", "profile": "alias", "host": "far", "issue": "50"})
            rc, out = self.once()  # a fresh driver reads the ledger
            self.assertEqual(rc, 0, out)
            prep, launch = self.launched()
            self.assertEqual(prep[:-1], ["wave", "prep", self.path, "t50", "--base", B, "--profile", "alias", "--host", "far",
                                         "--issue", "50", *self.held("alias"), "--reassignment-approval"])
            self.assertEqual(json.loads(prep[-1])["reason"], "Needs the far host")
            self.assertEqual(prep[-1], unprep[-1])
            self.assertEqual(launch[:4], ["wave", "launch", self.path, "t50"])
        self.assertEqual(self.attention(), [])

    def test_stale_reprep_refuses_an_approval_with_a_key_the_driver_does_not_know_and_names_it(self) -> None:
        path = self.reassigned_prep()
        with open(path) as f:
            manifest = json.load(f)
        approval = {**manifest["reassignment"], "until": "noon"}
        checkpoint = {"task": "t50", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", "status": "unpreparing",
                      "reassignment": approval}
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        for where, prepared, ledger in (("manifest", {**manifest, "reassignment": approval}, ""),
                                        ("the ledger's checkpoint", manifest, json.dumps(checkpoint) + "\n")):
            with self.subTest(where=where):
                self.write("prep/t50.json", json.dumps(prepared))
                self.write("logs/drive.jsonl", ledger)
                with self.world():
                    rc, out = self.once()
                self.assertEqual(rc, 0, out)
                self.assertEqual(self.launched(), [])
                self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)
                self.assertIn('(the saved one has unknown key(s) "until")', out)

    def test_a_stale_launch_record_with_a_key_the_driver_does_not_know_is_still_un_prepared(self) -> None:
        """ludics#2114: a driver that read no record would not see the old base. It asked for the launch, which
        ``wave launch`` or the base gate then refused, where it had to un-prepare the task."""
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rows = [row("t50", state="pending")]
        self.manifest("t50", "far", A)
        with open(os.path.join(self.wavedir, "prep", "t50.json")) as f:
            manifest = json.load(f)
        manifest["launch"]["extra"] = 1
        self.write("prep/t50.json", json.dumps(manifest))
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t50"]], out)

    def test_stale_reprep_can_restart_before_recording_the_result_of_unprep(self) -> None:
        path = self.reassigned_prep()
        execute = self.execute

        def interrupted(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if "unprep" in argv:
                self.rows = []
                os.remove(path)
                raise RuntimeError("driver stopped after unprep")
            return execute(argv, timeout)

        with mock.patch.object(self, "execute", side_effect=interrupted), self.world():
            with self.assertRaisesRegex(RuntimeError, "driver stopped after unprep"):
                self.once()
        with self.world():
            self.assertEqual(self.once()[0], 0)
        self.assertEqual(json.loads(self.launched()[0][-1])["reason"], "Needs the far host")
        self.assertEqual(self.attention(), [])

    def test_stale_reprep_leaves_conflicting_queue_inputs_for_the_coordinator(self) -> None:
        for change in ({"profile": "neon"}, {"host": "mac"}, {"issue": "51"}, {"source": "50"},
                       {"reassignment_reason": "Different reason"}):
            with self.subTest(change=change):
                path = self.reassigned_prep()
                entry = {"task": "t50", "profile": "sol", "host": "far", "reassignment_reason": "Needs the far host"}
                self.queue({**entry, **change})
                with self.world():
                    rc, out = self.once()
                self.assertEqual(rc, 0, out)
                why = ("the task is prepared on far, and the queue names mac" if "host" in change
                       else "the stale re-prep has no matching reassignment approval")
                self.assertIn(f"DRIVE ATTENTION t50 launch: {why}", out)
                self.assertEqual(self.launched(), [])
                self.assertTrue(os.path.isfile(path))
                os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))

    def test_stale_reprep_checks_the_profile_again_after_unprep(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.rows = []
            os.remove(path)
            with open(self.path) as f:
                edited = json.load(f)
            edited["profiles"]["sol"]["effort"] = "high"
            with open(self.path, "w") as f:
                json.dump(edited, f)
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_checks_the_board_profile_before_unprep(self) -> None:
        self.reassigned_prep()
        self.queue({"task": "t50", "profile": "sol", "host": "far", "reassignment_reason": "Needs the far host"})
        self.rows[0]["fields"]["model"] = "gpt-6.1-sol/high"
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_checks_the_host_again_after_unprep(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.rows = []
            os.remove(path)
            self.queue({"task": "t50", "profile": "sol", "host": "mac"})
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_does_not_reuse_a_checkpoint_from_another_wave(self) -> None:
        path = self.reassigned_prep()
        with self.world():
            self.assertEqual(self.once()[0], 0)
            self.rows = []
            os.remove(path)
            with open(self.path) as f:
                edited = json.load(f)
            edited["wave"] = "other"
            self.write("wave.json", json.dumps(edited))
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.launched(), [])
        self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)

    def test_stale_reprep_leaves_a_legacy_board_only_reason_for_the_coordinator(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        self.rows = [row("t50", state="pending", reassignment_reason="Needs the far host")]
        self.manifest("t50", "far", A)
        with self.world():
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("DRIVE ATTENTION t50 launch: the stale re-prep has no matching reassignment approval", out)
            self.assertEqual(self.launched(), [])
            self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "attention"))

    def test_stale_reprep_accepts_an_explicit_matching_queue_reason_for_legacy_prep(self) -> None:
        path = self.reassigned_prep()
        with open(path) as f:
            manifest = json.load(f)
        approval = manifest.pop("reassignment")
        self.write("prep/t50.json", json.dumps(manifest))
        self.queue({"task": "t50", "profile": "sol", "host": "far", "reassignment_reason": approval["reason"]})
        with self.world():
            rc, out = self.once()
        self.assertEqual(rc, 0, out)
        [unprep] = self.launched()
        self.assertEqual(unprep[:-1], ["wave", "unprep", self.path, "t50", "--reassignment-approval"])
        self.assertEqual(json.loads(unprep[-1]), approval)
        self.assertEqual(self.attention(), [])

    def test_a_stale_prepared_task_whose_unprep_refuses_is_final_and_an_unknown_one_is_the_next_ticks(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        self.rows = [row("t51", state="pending")]
        self.manifest("t51", "far", A)
        with self.world():
            self.rc["wave unprep"], self.out["wave unprep"] = 4, "WAVE UNPREP UNKNOWN t51: the anchor's registry could not be read; nothing removed\n"
            self.assertEqual(self.once()[1], "", "an unknown un-prepare is said nowhere")
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]])
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "and leaves no ledger line")
            self.rc["wave unprep"] = 1
            self.out["wave unprep"] = "WAVE UNPREP REFUSED t51: the registry holds wv-t51-far-iterate (concluded): a launch reserved it\n"
            out = self.once()[1]
            self.assertIn("its un-prepare refused: WAVE UNPREP REFUSED t51: the registry holds wv-t51-far-iterate (concluded)", out)
            self.assertEqual(self.ledger(), [(wavedrive.LAUNCH, "launch", "attention")])
            self.assertEqual((self.once()[1], self.launched()), ("", []), "final: said once, nothing called again")

    def test_a_stale_task_on_a_silent_box_waits_there_while_the_pass_goes_on(self) -> None:
        """THE FILL (ludics#1940): t51's box does not answer its un-prepare. t52, stale there too, and t53, new
        there, wait with it unasked; t54 launches on a box that answers; the next tick asks for t51 again."""
        self.queue(*({"task": f"t5{n}", "profile": "sol", "host": host} for n, host in ((1, "far"), (2, "far"), (3, "far"), (4, "mac"))),
                   capacity={"far": 4, "mac": 1})
        self.rows = [row("t51", state="pending"), row("t52", state="pending")]
        self.manifest("t51", "far", A)
        self.manifest("t52", "far", A)
        self.rc["wave unprep"] = waveunprep.HOST_UNREAD
        self.out["wave unprep"] = "WAVE UNPREP UNKNOWN t51: the worktree path /w on far could not be read (exit 4); nothing removed\n"
        path = os.path.join(self.wavedir, "prep", "t51.json")
        with open(path) as f:
            before = f.read()
        with self.world():
            self.once()
            self.assertEqual([c[1:4:2] for c in self.launched()], [["unprep", "t51"], ["prep", "t54"], ["launch", "t54"]])
            with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
                self.assertEqual({json.loads(line)["task"] for line in f}, {"t54"}, "t51 has no line: nothing final, no retry clock")
            with open(path) as f:
                self.assertEqual(f.read(), before)
            self.rows.append(row("t54", agent_host="mac"))
            self.rc, self.out = {}, {}
            self.state = "RUNNING"
            self.once()
            self.assertEqual(self.launched()[0], ["wave", "unprep", self.path, "t51"], "asked again on the host it names")

    def test_a_wait_on_a_silent_box_is_told_once_until_the_box_answers(self) -> None:
        """ludics#2032: the wait writes no ledger line, so the coordinator's one line is all that shows it."""
        self.queue({"task": "t51", "profile": "sol", "host": "far"}, {"task": "t52", "profile": "sol", "host": "mac"},
                   capacity={"far": 1, "mac": 1})
        self.rows = [row("t51", state="pending"), row("t52", state="pending", agent_host="mac")]
        self.manifest("t51", "far", A)
        self.manifest("t52", "mac", A)
        os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        said = "WAVE UNPREP UNKNOWN: the worktree path /w could not be read (exit 4); nothing removed"

        def ticks(rc: int, *, times: int = 1, read: str = "") -> list[tuple[str, str]]:
            """The tasks and boxes the ticks told a wait of; each task's un-prepare is asked at every tick."""
            before = len(self.attention())
            self.rc["wave unprep"], self.out["wave unprep"] = rc, read + said + "\n"
            for _ in range(times):
                self.tick(driver)
                self.assertEqual([c[1:4:2] for c in self.launched()], [["unprep", "t51"], ["unprep", "t52"]][:1 if rc == 4 else 2])
            return [(e["task"], e["why"].partition(", which its un-prepare cannot read")[0].rpartition(" on ")[2])
                    for e in driver.attention_records()[before:] if "cannot read" in e["why"]]

        both = [("t51", "far"), ("t52", "mac")]

        with self.world():
            self.assertEqual(ticks(waveunprep.HOST_UNREAD, times=2), both, "two ticks, one line a task and box")
            self.assertIn(said, self.attention()[0], "with the verb's own line")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "nothing final, no retry clock")
            self.assertEqual(ticks(4), [], "a shared read that failed is no word from the box")
            self.assertEqual(ticks(waveunprep.HOST_UNREAD), [], "...so the wait is still the one told")
            self.assertEqual(ticks(0), [])
            self.assertEqual(ticks(waveunprep.HOST_UNREAD, times=2), both, "the box answered: a new silence is told, once")
            self.assertEqual(ticks(4, read=waveunprep.HOST_READ_LINE + "t51\n"), [])
            self.assertEqual(ticks(waveunprep.HOST_UNREAD), both[:1], "t51's box answered, then the anchor did not")
            self.manifest("t51", "far", B)  # un-prepared and prepared again by hand, and its launch refused
            self.rc["wave launch"], self.out["wave launch"] = 1, "BASE REFUSED: main is red\n"
            self.tick(driver)
            self.manifest("t51", "far", A)
            self.clock += wavedrive.RETRY
            self.assertEqual(ticks(waveunprep.HOST_UNREAD), both[:1], "t52 waited throughout, t51 waits anew")

    def test_a_shared_read_that_failed_in_an_un_prepare_still_ends_the_pass(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far"}, {"task": "t54", "profile": "sol", "host": "mac"},
                   capacity={"far": 1, "mac": 1})
        self.rows = [row("t51", state="pending")]
        self.manifest("t51", "far", A)
        self.rc["wave unprep"] = 4
        with self.world():
            self.once()
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]])

    def test_a_stale_task_on_a_silent_box_keeps_its_place_there(self) -> None:
        """t52 may go to either box, and far has the one place t51 waits for: it takes mac's."""
        self.queue({"task": "t51", "profile": "sol", "host": "far"}, {"task": "t52", "profile": "sol", "hosts": ["far", "mac"]},
                   capacity={"far": 1, "mac": 1})
        self.rows = [row("t51", state="pending")]
        self.manifest("t51", "far", A)
        self.rc["wave unprep"] = waveunprep.HOST_UNREAD
        with self.world():
            self.once()
            self.assertEqual([c[1:4:2] for c in self.launched()], [["unprep", "t51"], ["prep", "t52"], ["launch", "t52"]])
            self.assertNotIn("--host", self.launched()[1], "the agent host, mac")

    def test_a_silent_agent_host_takes_no_open_entry_for_the_pass(self) -> None:
        """The agent host is placed on unprobed, so the un-prepare's silence is all this pass knows of it."""
        self.queue({"task": "t51", "profile": "sol", "host": "mac"}, {"task": "t52", "profile": "sol", "hosts": ["mac", "far"]},
                   capacity={"far": 1, "mac": 3})
        self.rows = [row("t51", state="pending", agent_host="mac")]
        self.manifest("t51", "mac", A)
        self.rc["wave unprep"] = waveunprep.HOST_UNREAD
        with self.world():
            self.once()
            self.assertEqual([c[1:4:2] for c in self.launched()], [["unprep", "t51"], ["prep", "t52"], ["launch", "t52"]])
            self.assertEqual(self.placed(), ["far"], "mac has more free places, and did not answer")

    def test_a_silent_box_under_an_approved_re_prep_does_not_end_the_pass(self) -> None:
        """The approval's checkpoint is a ledger line of this pass, and is no answer from the box."""
        self.reassigned_prep()
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t54", "profile": "sol", "host": "mac"},
                   capacity={"far": 1, "mac": 1})
        self.rc["wave unprep"] = waveunprep.HOST_UNREAD
        with self.world():
            self.once()
            self.assertEqual([c[1:4:2] for c in self.launched()], [["unprep", "t50"], ["prep", "t54"], ["launch", "t54"]])

    def test_an_unprep_that_stopped_past_the_row_is_finished_before_any_prep(self) -> None:
        """The row's removal landed and its acknowledgement was lost: no row, and a fenced manifest."""
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        self.manifest("t51", "far", A)
        path = os.path.join(self.wavedir, "prep", "t51.json")
        with open(path) as f:
            fenced = json.load(f)
        with open(path, "w") as f:
            json.dump({**fenced, "done": ["ready", "unprepare"]}, f)
        with self.world():
            out = self.once()[1]
            self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]], "never a prep that would refuse on the manifest")
            self.assertIn("DRIVE ATTENTION t51 launch: an un-prepare of the task stopped before it ended", out)
            self.assertEqual(self.ledger()[-1], (wavedrive.LAUNCH, "launch", "unprepared"))
            os.remove(path)
            self.once()
            self.assertEqual([c[:2] for c in self.launched()], [["wave", "prep"], ["wave", "launch"]])

    def test_a_fenced_manifest_with_its_pending_row_is_un_prepared_never_launched(self) -> None:
        """A hand unprep wrote its fence and stopped at the row: the row is still pending, the base still the tip."""
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        self.rows = [row("t51", state="pending")]
        self.manifest("t51", "far", B)
        path = os.path.join(self.wavedir, "prep", "t51.json")
        with open(path) as f:
            fenced = json.load(f)
        with open(path, "w") as f:
            json.dump({**fenced, "done": ["ready", "unprepare"]}, f)
        with self.world():
            out = self.once()[1]
        self.assertEqual(self.launched(), [["wave", "unprep", self.path, "t51"]], "never a launch that would refuse on the fence")
        self.assertIn("DRIVE ATTENTION t51 launch: an un-prepare of the task stopped before it ended", out)

    def test_unprep_reads_the_drivers_launch_turn(self) -> None:
        self.assertEqual(waveunprep.LAUNCH_TURN, wavedrive.LAUNCH)

    def test_a_refresh_that_fails_never_stops_a_prep_and_is_beside_a_prep_that_refuses(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far", "after": ["t50"]})
        with self.world():
            self.rc["refresh"], self.out["refresh"] = 1, "REFRESH REFUSED mac: the skills checkout has diverged from origin/main\n"
            self.once()
            self.assertEqual([c[:2] for c in self.calls if c[0] in ("refresh", "wave")],
                             [["refresh", "mac"], ["wave", "prep"], ["wave", "launch"]], "the prep goes on")
            self.rows = [row("t50", state="merged #7")]
            self.rc["wave prep"], self.out["wave prep"] = 1, "WAVE PREP REFUSED t51: the template part tasks/t51.md does not exist\n"
            out = self.once()[1]
            self.assertIn("launch it by hand (the refresh of mac's skills checkout before it: REFRESH REFUSED mac: the skills checkout"
                          " has diverged from origin/main)", out)

    def test_a_task_whose_prerequisite_ended_without_a_merge_is_told_once_and_the_next_is_served(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far", "after": ["t42", "t43"]}, {"task": "t51", "profile": "sol", "host": "far"})
        self.rows = [row("t42", state="closed: superseded"), row("t43", state="dropped")]
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task cannot come due: t42, t43, which it comes after, ended without a"
                          " merge (closed); launch it by hand, or take it off the queue", out)
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"], "a task that cannot come due does not hold the queue")
            self.rows.append(row("t51"))
            self.state = "RUNNING"
            self.assertEqual((self.once()[1], self.launched()), ("", []), "final: said once")
        self.assertEqual(len(self.attention()), 1)

    def edit_wave(self, change: Callable[[dict[str, Any]], None]) -> None:
        with open(self.path) as f:
            data = json.load(f)
        change(data)
        with open(self.path, "w") as f:
            json.dump(data, f)

    def tick(self, driver: wavedrive.Driver) -> str:
        """One tick of a driver that keeps running, as wave drive's loop runs it: its startup wave file held."""
        self.calls.clear()
        rc, out, err = captured(driver.round)
        self.assertEqual(rc, 0, out + err)
        return out

    def test_box_rules_that_come_and_go_mid_drive_are_no_drift(self) -> None:
        """assign.py's THE BOX RULES: a driver that keeps running never sees the file, whatever is in it."""
        self.queue({"task": "t50", "profile": "sol", "host": "mac"})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            for text in ('{"limits": {"mac": {"cc": 1}}}', '{"closed": {"mac": {"*": "kept"}}}', "{"):
                with self.subTest(text), open(os.path.join(self.wavedir, "box-rules.json"), "w") as f:
                    f.write(text)
                    f.flush()
                    self.rows = []
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
                    self.tick(driver)
                    self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"])
                    self.assertEqual(self.attention(), [])

    def test_a_wave_file_edited_mid_drive_prepares_nothing_and_is_told_once_until_it_agrees(self) -> None:
        def model(data: dict[str, Any]) -> None:
            data["profiles"]["sol"]["model"] = "gpt-7-sol"

        def default_host(data: dict[str, Any]) -> None:
            data["agent_host"] = "mini"

        def no_hosts(data: dict[str, Any]) -> None:
            data["hosts"] = {}

        drifts = {"profile": (model, "profiles.sol.model is \"gpt-6.1-sol\" in the driver's config and \"gpt-7-sol\" in the file", ["t50"]),
                  "default host": (default_host, "agent_host is \"mac\" in the driver's config and \"mini\" in the file", ["t50", "t51"]),
                  # THE PLACEMENT AT LAUNCH reads the hosts' names, so a box taken out of the file is no final prep refusal.
                  "hosts": (no_hosts, "hosts is \"far\" in the driver's config and \"\" in the file", ["t50", "t51"])}
        for made in ("logs", "msgs"):  # what wave drive's lock makes before its first tick
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        for name, (change, said, drifted) in drifts.items():
            for resolution in ("revert", "restart"):
                with self.subTest(change=name, resolution=resolution):
                    self.edit_wave(lambda data: data.update(profiles={**MIXED["profiles"], "neon": {"transport": "cli", "kind": "gemini"}},
                                                            agent_host="mac", hosts=MIXED["hosts"]))
                    for log in ("drive.jsonl", "attention.jsonl"):
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(os.path.join(self.wavedir, "logs", log))
                    self.rows, self.state = [], "RUNNING"  # a launched t51's worker is mid-turn: nothing of its own to answer
                    self.queue({"task": "t50", "profile": "sol", "host": "mac"}, {"task": "t51", "profile": "neon", "host": "far"})
                    driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    started = self.held()
                    self.edit_wave(change)
                    with self.world():
                        for again in (False, True):
                            out = self.tick(driver)
                            self.assertFalse(any(c[:4] == ["wave", "prep", self.path, "t50"] for c in self.calls), out)
                            if "t51" in drifted:
                                self.assertEqual(self.calls, [], "no refresh, gate read or prep while the file differs")
                            elif not again:
                                self.assertEqual([c[:4] for c in self.launched()], [["wave", "prep", self.path, "t51"],
                                                                                    ["wave", "launch", self.path, "t51"]],
                                                 "a task whose keys agree is prepared as before, past the drifted one")
                                self.rows = [row("t51")]
                            self.assertEqual(self.attention(), [f"the wave file changed since this driver started, so no queued task it"
                                                                f" differs for is prepared: {said}; revert the edit, or restart the driver"
                                                                " to take it"], "told once per difference, whichever tasks it holds")
                        if resolution == "revert":
                            self.edit_wave(lambda data: data["profiles"]["sol"].update(model="gpt-6.1-sol")
                                           or data.update(agent_host="mac", hosts=MIXED["hosts"]))
                            self.tick(driver)
                            expected = started
                        else:
                            self.once()  # a fresh driver loads the edited file
                            expected = self.held()
                    prep = self.launched()[0]
                    self.assertEqual(prep[:4] + prep[-2:], ["wave", "prep", self.path, "t50", *expected], resolution)
                    self.assertEqual(self.ledger(), [(wavedrive.LAUNCH, "launch", status)
                                                     for status in ["launching", "answered"] * 2],
                                     "no final line: the drift never took a task from the driver")

    def test_a_box_the_wave_file_gained_since_the_start_is_refused_with_the_restart_that_takes_it(self) -> None:
        """A BOX ADDED SINCE (wavedrive.py, ludics#2349): the driver keeps its copy, and only the refusal's words change."""
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        with open(self.path) as f:
            before = f.read()
        named, unnamed = {"task": "t50", "profile": "sol", "hosts": ["rog"]}, {"task": "t50", "profile": "sol"}
        today = {"hosts": "hosts names 'rog', which is neither the wave file's agent host nor one of its hosts (it has: far)",
                 "none": "names no host, and no box with a capacity is open to it"}
        stop = os.path.join(self.wavedir, "drive.stop")
        restart = ("which the wave file has now and had not when this driver started: restart the driver to take it"
                   f" (touch {stop}, and once the driver has exited, remove that file and start wave drive again)")
        added = {"hosts": f"hosts names 'rog', {restart}", "none": f"names no host, and the only box open to it is 'rog', {restart}"}

        def add(data: dict[str, Any]) -> None:
            data["hosts"]["rog"] = data["hosts"]["far"]

        with self.world():
            for kind, entry in (("hosts", named), ("none", unnamed)):
                with self.subTest(kind=kind):
                    with open(self.path, "w") as f:
                        f.write(before)
                    driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                    self.queue(entry, capacity={"rog": 1})
                    out = self.tick(driver)
                    self.assertIn(today[kind], out)
                    self.assertNotIn("restart the driver", out, "a box neither copy has")
                    self.edit_wave(add)
                    self.assertIn(f"DRIVE QUEUE REFUSED wv: {self.wavedir}/queue.json: task \"t50\"", out := self.tick(driver))
                    self.assertIn(added[kind], out)
                    self.assertIn(added[kind], self.attention()[-1])
                    self.assertEqual((self.tick(driver), self.launched()), ("", []), "said once, and the copy it started with stands")
                    with open(self.path, "w") as f:
                        f.write("{")
                    out = self.tick(driver)
                    self.assertIn(today[kind], out)
                    self.assertNotIn("restart the driver", out, "a file that does not read names no box")
            # A single host refuses no queue: THE DRIVER'S CONFIG tells its box, with the restart.
            with open(self.path, "w") as f:
                f.write(before)
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            self.edit_wave(add)
            self.queue({"task": "t50", "profile": "sol", "host": "rog"}, capacity={"rog": 1})
            self.assertIn("restart the driver to take it", self.tick(driver))
            self.assertEqual(self.launched(), [])
            # The restarted driver takes the box.
            self.queue(named, capacity={"rog": 1})
            self.tick(wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive")))
            self.assertEqual(self.placed(), ["rog"])

    def test_a_wave_file_that_no_longer_parses_mid_drive_is_one_non_final_line(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with open(self.path) as f:
            kept = f.read()
        with open(self.path, "w") as f:
            f.write("{")
        with self.world():
            for _ in range(2):
                self.tick(driver)
                self.assertEqual(self.calls, [], "nothing refreshed, read or prepared")
            [line] = self.attention()
            self.assertRegex(line, r"^the wave file changed since this driver started, so no queued task it differs for is prepared:"
                                   r" the wave file cannot be read as a wave file \(.+\); revert the edit")
            with open(self.path, "w") as f:
                f.write(kept)
            self.tick(driver)
        self.assertEqual([c[:4] for c in self.launched()], [["wave", verb, self.path, task] for task in ("t50", "t51")
                                                            for verb in ("prep", "launch")])
        self.assertEqual(len(self.attention()), 1)

    def test_prep_classifies_an_edit_during_its_read_and_the_driver_reads_no_file_after_it(self) -> None:
        refusal = ("WAVE PREP REFUSED t50: the wave file changed under the driver: profiles.sol.effort is \"medium\" in the"
                   " driver's config and \"high\" in the file; nothing made\n")
        rival = "WAVE PREP REFUSED t50: open rival PR(s) #9 Fix #50\n"
        execute = self.execute
        answer: tuple[int, str] = (0, "")
        edit: Callable[[dict[str, Any]], None] = lambda _data: None

        def prep_while_edited(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if "prep" in argv and "wave" in argv:
                self.calls.append(argv[argv.index("wave"):])
                self.edit_wave(edit)  # the coordinator's edit lands while prep runs, and stays or is undone at once
                return *answer, ""
            return execute(argv, timeout)

        def high(data: dict[str, Any]) -> None:
            data["profiles"]["sol"]["effort"] = "high"

        for logs in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, logs), exist_ok=True)
        with self.subTest("prep saw the edit, and it was reverted before prep's exit was read"):
            self.queue({"task": "t50", "profile": "sol", "host": "far"})
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            answer = (waveprep.CONFIG_CHANGED, refusal)
            with mock.patch.object(self, "execute", side_effect=prep_while_edited), self.world():
                self.tick(driver)
            self.assertEqual(self.attention(), ["the wave file changed since this driver started, so no queued task it differs for is prepared:"
                                                " profiles.sol.effort is \"medium\" in the driver's config and \"high\" in the file;"
                                                " revert the edit, or restart the driver to take it"])
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")), "non-final: nothing on the ledger")
            with self.world():
                self.tick(driver)
            self.assertEqual([c[:4] for c in self.launched()], [["wave", "prep", self.path, "t50"], ["wave", "launch", self.path, "t50"]],
                             "the file agrees, so the next tick prepares the task")
        with self.subTest("a refusal of another kind, with an edit made meanwhile, stays final"):
            for log in ("drive.jsonl", "attention.jsonl"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.wavedir, "logs", log))
            self.rows = []
            driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
            answer, edit = (1, rival), high
            with mock.patch.object(self, "execute", side_effect=prep_while_edited), self.world():
                out = self.tick(driver)
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task was not prepared: WAVE PREP REFUSED t50: open rival PR(s) #9", out)
            self.assertEqual(self.ledger(), [(wavedrive.LAUNCH, "launch", "attention")])

    def test_a_callers_git_dir_names_no_other_repository(self) -> None:
        git_dir, repo = os.path.join(self.foreign_repo(), ".git"), os.path.join(self.dir, "repo")
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        clone = os.path.join(self.dir, "clone")  # main moves on origin, which only a fetch in the wave's checkout shows it
        git("clone", "-q", os.path.join(self.dir, "origin.git"), clone)
        git("-C", clone, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved")
        git("-C", clone, "push", "-q", "origin", "main")
        tip = git("-C", clone, "rev-parse", "HEAD")
        real, scripted = wavedrive.execute, self.execute

        def with_real_git(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            return (real if argv[0] == "git" else scripted)(argv, timeout)

        with mock.patch.object(self, "execute", side_effect=with_real_git), self.world():
            rc, out, err = self.dispatched(git_dir, "wave", "drive", self.path, "--once")
        self.assertEqual(rc, 0, out + err)
        prep = self.launched()[0]
        self.assertEqual(prep[prep.index("--base") + 1], tip)
        self.assertEqual(git("-C", repo, "rev-parse", "refs/remotes/origin/main"), tip)

    def test_a_refused_prep_is_final_a_refused_launch_is_told_once_and_retried(self) -> None:
        tasks = [{"task": name, "profile": "sol", "host": "far"} for name in ("t50", "t51", "t52")]
        self.queue(tasks[0])
        with self.world():
            self.rc["wave prep"], self.out["wave prep"] = 1, "WAVE PREP REFUSED t50: open rival PR(s) #9 Fix #50\n"
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: the queued task was not prepared: WAVE PREP REFUSED t50: open rival PR(s) #9", out)
            self.assertEqual([c[1] for c in self.launched()], ["prep"])
            self.queue(*tasks, capacity={"far": 9})
            self.rc, self.out = {"wave launch": 1}, {"wave launch": "LAUNCH REFUSED far/w1-51: base red at abc\n"}
            out = self.once()[1]
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"],
                             "t50 is final: the next task is the first due; and a refusal that may clear ends the pass, t52 not tried")
            self.queue(*tasks[:2])
            self.assertIn("DRIVE ATTENTION t51 launch: the queued launch was refused and is tried again every 300 s: LAUNCH REFUSED far/w1-51: base red", out)
            self.rows = [row("t51", state="pending")]
            self.assertEqual((self.once()[1], self.launched()), ("", []), "not before its retry time")
            self.clock += wavedrive.RETRY
            self.out = {"wave launch stderr": "fetching\nBASE REFUSED: o/up main: red at abc (base checker exit 1); dispatch blocked\n"}
            out = self.once()[1]
            self.assertEqual([c[1] for c in self.launched()], ["launch"], "a prepared task is launched, not prepared again")
            self.assertNotIn("ATTENTION", out, "told once")
            self.assertEqual(self.ledger()[-1], (-1, "launch", "retry"), "the base gate's refusal is on stderr, and is retried like the launch's own")
            with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
                self.assertIn("BASE REFUSED: o/up main: red at abc", f.read().splitlines()[-1])
            self.clock += wavedrive.RETRY
            self.rc, self.out["wave launch"] = {}, "WAVE LAUNCH t51: launched far/w1-51 worktree /w standing x\n"
            self.assertIn("launch answered", self.once()[1])
        self.assertEqual(len(self.attention()), 2)

    def test_any_other_end_of_a_launch_is_final_and_transient_reads_are_the_next_ticks(self) -> None:
        tasks = [{"task": name, "profile": "sol", "host": "far"} for name in ("t50", "t51", "t52")]
        self.queue(*tasks, capacity={"far": 9})
        with self.world():
            for transient in ({"git fetch": 1}, {"git rev-parse": 1}, {"wave prep": 4}):
                self.rc = dict(transient)
                self.assertEqual(self.once()[1], "", transient)
                self.assertLessEqual(sum(c[:2] == ["wave", "prep"] for c in self.calls), 1,
                                     "a read that did not answer ends the pass: the next task does not ask it again")
            self.assertFalse(os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")))
            for n, (task, rc, said, why) in enumerate((
                    ("t50", 3, "WAVE LAUNCH t50: launched far/w1-50 worktree /w standing x\n", "wave launch exit 3"),
                    ("t51", 4, "LAUNCH UNKNOWN far/w1-51: reservation remains dispatched\n", "wave launch exit 4"),
                    ("t52", 1, "WAVE LAUNCH REFUSED t52: its prep did not finish\n", "wave launch exit 1: WAVE LAUNCH REFUSED t52")), 1):
                self.queue(*tasks[:n], capacity={"far": 9})  # queued one a tick: THE FILL would give all three one end
                self.rc, self.out["wave launch"] = {"wave launch": rc}, said
                out = self.once()[1]
                self.assertIn(f"DRIVE ATTENTION {task} launch: {why}", out)
            self.assertEqual((self.once()[1], self.launched()), ("", []))

    def test_failed_prep_quoting_lease_words_does_not_stop_the_driver(self) -> None:
        """ludics#1259 / #1297: a failed prep stderr quoting former lease-loss words is attention, not LeaseLost."""
        self.queue({"task": "t50", "profile": "sol", "host": "far"})
        with self.world():
            self.rc, self.out = {"wave prep": 1}, {"wave prep stderr": "WAVE PREP REFUSED fleet: coordinator lease held by session-other\n"}
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertIn("the queued task was not prepared", out)

    def test_queue_lease_loss_stops_at_each_gated_verb(self) -> None:
        self.queue({"task": "t51", "profile": "sol", "host": "far"})
        with self.world():
            for step in ("gate", "wave prep", "wave unprep", "wave launch"):
                with self.subTest(step=step):
                    if step.startswith("wave ") and step != "wave prep":
                        self.rows = [row("t51", state="pending")]
                        self.manifest("t51", "far", A if step == "wave unprep" else B)
                    self.rc = {step: 6}
                    rc, out = self.once()
                    self.assertEqual(rc, 1, out)
                    self.assertIn(f"({step} exit 6)", out)
                    self.assertEqual(self.calls[-1][:len(step.split())], step.split())

    def test_pre_start_launch_lease_loss_releases_the_host_hold(self) -> None:
        """ludics#1290: only a proven pre-start exit-6 status releases the launching slot hold."""
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"},
                   capacity={"far": 1})
        self.rows = [row("t50", state="pending")]
        self.manifest("t50", "far", B)
        with self.world():
            self.rc = {"wave launch": 6}
            self.launch_status = {"outcome": "pre-start", "extra": 1}  # a field a newer wave launch writes (ludics#2114)
            rc, out = self.once()
            self.assertEqual(rc, 1, out)
            self.assertIn("DRIVE t50 launch: launch lease-lost:", out)
            self.assertIn("DRIVE STOPPED wv: coordinator lease lost (wave launch exit 6)", out)
            with open(os.path.join(self.wavedir, "logs", "drive.jsonl")) as f:
                entries = [json.loads(line) for line in f if line.strip()]
            self.assertEqual([(e["status"], e.get("holds"), e.get("launch_id")) for e in entries],
                             [("launching", "far", "wv-t50-1"), ("lease-lost", None, "wv-t50-1")])
            # Next tick with t50 still pending and off the queue: t51 takes far's 1 slot because the hold is released.
            self.queue({"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 1})
            self.rc, self.launch_status = {}, None
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual([c[:4] for c in self.launched()], [["wave", "prep", self.path, "t51"], ["wave", "launch", self.path, "t51"]])
            # And t50 itself can launch on a later tick once far has capacity, with a new launch_id.
            self.rows = [row("t50", state="pending"), row("t51", state="merged #9")]
            self.queue({"task": "t50", "profile": "sol", "host": "far"}, capacity={"far": 1})
            rc, out = self.once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.launched()[0][self.launched()[0].index("--launch-id") + 1], "wv-t50-2")

    def test_post_start_reserved_and_uncertain_launch_lease_loss_keep_the_host_hold(self) -> None:
        """ludics#1290: post-start, post-reservation, missing, or mismatched exit-6 answers keep the slot hold."""
        bad_statuses: list[tuple[str, dict[str, Any] | None]] = [
            ("post-start", {"outcome": "started"}),
            ("post-reservation", {"outcome": "reserved"}),
            ("uncertain", {"outcome": "uncertain"}),
            ("missing-status", None),
            ("wrong-exit", {"exit": 1, "outcome": "pre-start"}),
            ("wrong-wave", {"wave": "other", "outcome": "pre-start"}),
            ("wrong-task", {"task": "t99", "outcome": "pre-start"}),
            ("wrong-host", {"host": "mac", "outcome": "pre-start"}),
            ("wrong-launch-id", {"launch_id": "wv-t50-99", "outcome": "pre-start"}),
            ("unknown-outcome", {"outcome": "new-outcome", "extra": 1}),
        ]
        for name, status in bad_statuses:
            with self.subTest(case=name):
                ledger_file = os.path.join(self.wavedir, "logs", "drive.jsonl")
                if os.path.exists(ledger_file):
                    os.remove(ledger_file)
                self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"},
                           capacity={"far": 1})
                self.rows = [row("t50", state="pending")]
                self.manifest("t50", "far", B)
                with self.world():
                    self.rc = {"wave launch": 6}
                    # Even when stdout quotes pre-start lease refusal prose, the driver never infers pre-start.
                    self.out["wave launch"] = "LAUNCH REFUSED far/w1-50: coordinator lease held by session-other\n"
                    self.launch_status = status
                    rc, out = self.once()
                    self.assertEqual(rc, 1, out)
                    self.assertEqual(self.ledger(), [(-1, "launch", "launching")])
                    # Next tick: t50 becomes attention holding far's 1 slot, so t51 cannot launch.
                    self.rc, self.launch_status = {}, None
                    rc, out = self.once()
                    self.assertEqual(rc, 0, out)
                    self.assertIn("DRIVE ATTENTION t50 launch: a launch of the task was begun and its end was not recorded", out)
                    self.assertEqual(self.launched(), [], f"{name}: t51 must not launch while t50 holds far")

    def test_a_launch_that_may_have_started_a_worker_holds_its_hosts_slot_until_its_row_says(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"},
                   {"task": "t52", "profile": "sol", "host": "far"}, capacity={"far": 1})
        with self.world():
            self.rc, self.out = {"wave launch": 3}, {"wave launch": "WAVE LAUNCH NOTE t50: the row is not confirmed set (board set exit 1)\n"
                                                                    "WAVE LAUNCH t50: launched far/w1-50 worktree /w standing x\n"}
            self.assertIn("DRIVE ATTENTION t50 launch: wave launch exit 3", self.once()[1])
            self.rc, self.out = {}, {}
            for rows in ([], [row("t50", state="pending")]):
                self.rows = rows
                self.assertEqual((self.once()[1], self.launched()), ("", []), f"t50's worker may be running, and its row does not say so: {rows}")
            self.rows = [row("t50", state="launched")]
            self.state = "RUNNING"
            self.assertEqual((self.once()[1], self.launched()), ("", []), "the coordinator set the row: it holds the slot itself, once")
            self.rows = [row("t50", state="merged #9")]
            self.rc, self.out = {"wave launch": 1}, {"wave launch": "WAVE LAUNCH REFUSED t51: its prep did not finish\n"}
            self.assertIn("DRIVE ATTENTION t51 launch: wave launch exit 1: WAVE LAUNCH REFUSED t51", self.once()[1])
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51", "t52", "t52"],
                             "the verb's own refusal started nothing, and holds no slot: t52 is tried in the same pass")

    def test_a_launch_a_stopped_driver_left_unfinished_is_told_and_holds_its_slot(self) -> None:
        self.queue({"task": "t50", "profile": "sol", "host": "far"}, {"task": "t51", "profile": "sol", "host": "far"}, capacity={"far": 1})

        def dies(argv: list[str], timeout: float | None = None) -> tuple[int, str, str]:
            if argv[1:4] == ["--lease-status", "wave", "launch"]:
                raise KeyboardInterrupt
            return self.execute(argv, timeout)

        with self.world(), mock.patch.object(wavedrive, "execute", side_effect=dies), self.assertRaises(KeyboardInterrupt):
            self.once()
        self.assertEqual(self.ledger(), [(-1, "launch", "launching")], "the launch is on record before it is made")
        self.rows = [row("t50", state="pending")]
        with self.world():
            out = self.once()[1]
            self.assertIn("DRIVE ATTENTION t50 launch: a launch of the task was begun and its end was not recorded (the driver stopped"
                          " meanwhile): read its worker's status on far; the task is yours from here", out)
            self.assertEqual(self.launched(), [], "not launched again, and its slot is held: t51 waits")
            self.assertEqual((self.once()[1], self.launched()), ("", []))
            self.rows = [row("t50", state="dropped")]
            self.once()
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"])

    def queue_alerts(self) -> list[dict[str, Any]]:
        """The attention records a refused queue file wrote (task ``queue.json``)."""
        try:
            with open(os.path.join(self.wavedir, "logs", "attention.jsonl"), encoding="utf-8") as f:
                records = [json.loads(line) for line in f if line.strip()]
        except FileNotFoundError:
            return []
        return [r for r in records if r.get("task") == "queue.json"]

    def test_the_queue_file_is_a_fail_closed_allowlist_said_once(self) -> None:
        self.legs("far")
        good = {"task": "t50", "profile": "sol", "host": "far"}
        with self.world():
            self.assertEqual(self.once()[1], "", "no queue file: nothing is launched")
            for tasks, capacity, why in (([{"profile": "sol"}], None, "takes task, profile and optionally host, hosts, legs,"),
                                         # A HELD ENTRY's own task id is still read, as others name it.
                                         ([{**good, "task": "5x", "extra": 1}], None, 'or is queued twice; it has unknown key(s) "extra"'),
                                         ([{"taks": "t50", "profile": "sol"}], None, 'or is queued twice; it has unknown key(s) "taks"'),
                                         ([good, {**good, "extra": 1}], None, 'or is queued twice; it has unknown key(s) "extra"'),
                                         ([{**good, "extra": 1}, good], None, "is queued twice"),
                                         ([{"task": "t49", "profile": "sol", "after": ["t50"]}, {**good, "extra": 1}], None,
                                          'prerequisites are above it; it has unknown key(s) "extra"'),
                                         # THE PLACEMENT AT LAUNCH: one named box, a list of them, or neither.
                                         ([{**good, "hosts": ["mac"]}], None, "hosts is a nonempty list of distinct box names, in place of host"),
                                         ([{"task": "t50", "profile": "sol", "hosts": list[str]()}], None, "hosts is a nonempty list"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far", "far"]}], None, "hosts is a nonempty list"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["-x"]}], None, "hosts is a nonempty list"),
                                         ([{"task": "t50", "profile": "sol", "hosts": "far"}], None, "triage_boxes and hosts lists of text"),
                                         ([{**good, "legs": ["mac,gpu-box"]}], None, "legs is a list of box names, one to an element, not"
                                                                                     " 'mac,gpu-box'"),
                                         ([{**good, "legs": ["gpu-box", " mac"]}], None, "one to an element, not ' mac'"),
                                         ([{**good, "legs": ["gpu-box", "gpu-box"]}], None, "legs names a box twice"),
                                         ([{**good, "legs": ["gpu-box", "rog"]}], None, "legs names 'rog', which the wave file's legs"
                                                                                       " do not (it has: gpu-box, far)"),
                                         ([{**good, "host": ""}], None, "host is a box name; leave it out for the driver to place the task"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far", "rog"]}], None, "host 'rog' has no capacity"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far", "rog"]}], {"far": 1, "rog": 1},
                                          "hosts names 'rog', which is neither the wave file's agent host nor one of its hosts (it has: far)"),
                                         ([{"task": "t50", "profile": "sol", "hosts": ["far"], "legs": ["far"]}], None,
                                          "its hosts are all legs of it"),
                                         ([{"task": "t50", "profile": "sol", "legs": ["far"]}], {"far": 1},
                                          "names no host, and no box with a capacity is open to it"),
                                         ([{"task": "t50", "profile": "sol"}], {"rog": 1}, "names no host, and no box with a capacity is open"),
                                         ([good, good], None, "is queued twice"), ([{**good, "task": "5x"}], None, "is no task id"),
                                         ([{**good, "tier": "D4"}], None, "tier is one of D1, D1/D2, D2, D2/D3, D3, not 'D4'"),
                                         ([{**good, "tier": ""}], None, "tier is one of"),
                                         ([{**good, "tier": 2}], None, "its values are text"),
                                         ([{**good, "reassignment_reason": " "}], None, "reassignment_reason needs a nonblank single line"),
                                         ([{**good, "reassignment_reason": "line\nline"}], None, "reassignment_reason needs a nonblank single line"),
                                         ([{**good, "reassignment_reason": True}], None, "its values are text"),
                                         ([{"task": "t53", "profile": "opus", "tier": "d2"}], None, "tier is one of"),
                                         ([{**good, "profile": "astra"}], None, "profile 'astra' is no profile of the wave file"),
                                         ([{**good, "host": "rog"}], None, "host 'rog' has no capacity"),
                                         ([{**good, "issue": "1", "source": "2"}], None, "names both an issue and a source"),
                                         ([{**good, "after": "t42"}], None, "legs, after, triage_boxes and hosts lists of text"),
                                         # A TRIAGE ENTRY: prep's --triage reason, and its boxes only beside one.
                                         ([{**good, "triage": " "}], None, "triage (the triage reason wave prep --triage takes) needs a"
                                                                          " nonblank single line"),
                                         ([{**good, "triage": "red\nred"}], None, "triage (the triage reason"),
                                         ([{**good, "triage": True}], None, "its values are text"),
                                         ([{**good, "triage_boxes": ["far"]}], None, "triage_boxes is a nonempty list of distinct box"
                                                                                  " names, beside a triage reason only"),
                                         ([{**good, "triage": "red", "triage_boxes": list[str]()}], None, "triage_boxes is a nonempty list"),
                                         ([{**good, "triage": "red", "triage_boxes": ["far", "far"]}], None, "triage_boxes is a nonempty"),
                                         ([{**good, "triage": "red", "triage_boxes": ["-x"]}], None, "triage_boxes is a nonempty"),
                                         ([{**good, "triage": "red", "triage_boxes": "far"}], None, "triage_boxes and hosts lists of text"),
                                         ([{"task": "t53", "profile": "opus", "triage_boxes": ["far"]}], None, "triage_boxes is a nonempty"),
                                         ([{**good, "after": ["42"]}], None, "after takes task ids"),
                                         ([{**good, "after": ["t50"]}], None, "comes after itself"),
                                         ([{**good, "task": "t49", "after": ["t50"]}, good], None, "is queued after a task that waits on it"),
                                         ([good], {"far": -1}, "capacity.far must be a whole number of workers, at least 0 (0 drains the box)"),
                                         ([good], dict[str, int](far=False), "capacity.far must be a whole number of workers")):
                self.queue(*tasks, capacity=capacity)
                driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                os.makedirs(os.path.join(self.wavedir, "logs"), exist_ok=True)
                self.calls.clear()
                before = self.queue_alerts()
                _, out, _ = captured(lambda d=driver: d.round() + d.round() + d.round())
                self.assertEqual(out.count("DRIVE QUEUE REFUSED wv: "), 1, "a driver says a refused queue once")
                self.assertIn(why, out)
                told = self.queue_alerts()[len(before):]
                self.assertEqual(len(told), 1, "and writes one attention record for it, which ends the heartbeat's sleep")
                self.assertEqual((told[0]["task"], told[0]["turn"]), ("queue.json", wavedrive.LAUNCH))
                self.assertIn(why, told[0]["why"])
                self.assertEqual(self.launched(), [], "and launches nothing")
            with open(os.path.join(self.wavedir, "queue.json"), "w") as f:
                f.write('{"tasks": [], "queue": 1}')
            self.assertIn('has unknown key(s) "queue": it is one object with the keys capacity, tasks and no other', self.once()[1])
            self.queue(good)
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s"}, **MIXED), f)
            self.calls.clear()
            self.assertIn("names no vars.MAIN, the branch a queued task is prepared at", self.once()[1])
            self.assertEqual(self.launched(), [])
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, **MIXED), f)
            self.queue(good)
            self.once()
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "a queue that reads again is served")
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, transport="cli", kind="codex", **MIXED), f)
            self.queue({"task": "t53"})
            self.assertIn("takes task, profile and optionally", self.once()[1], "with no profile, a CLI wave's entry is a CLI one")

    def test_an_entry_with_an_unknown_key_holds_itself_and_the_tasks_after_it_alone(self) -> None:
        """A HELD ENTRY (wavedrive.py, ludics#2179): the key may be a condition on that task, and on no other."""
        def entry(task: str, **more: Any) -> dict[str, Any]:
            return {"task": task, "profile": "sol", "host": "far", **more}

        self.state = "RUNNING"
        # The held entry's box has no capacity: nothing but its task id is read. t53 names no box, so one is open to any entry.
        rest = [entry("t51", after=["t50"]), entry("t52", after=["t51"]), {"task": "t53", "profile": "sol"}]
        self.queue(entry("t50", host="rog", only_when=1, budget=2), *rest, capacity={"far": 9})
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            out = self.tick(driver)
            self.assertIn('DRIVE ATTENTION t50 launch: its queue entry has unknown key(s) "budget", "only_when"', out)
            self.assertNotIn("DRIVE QUEUE REFUSED", out)
            self.assertEqual([c[3] for c in self.launched()], ["t53", "t53"], "what does not wait for it goes on")
            self.assertEqual(len(self.attention()), 1, "and nothing else is said of it")
            self.rows = [row("t53")]
            self.assertEqual((self.tick(driver), self.launched()), ("", []), "told once")
            self.queue(entry("t50", budget=2), *rest, capacity={"far": 9})
            self.assertIn('unknown key(s) "budget"', self.tick(driver), "another set of keys is told")
            self.queue(entry("t50", budget=2), capacity={"rog": 1})
            self.assertEqual(self.tick(driver), "", "with no box open to it, it still refuses no file")
            self.queue(entry("t50"), *rest, capacity={"far": 9})
            self.assertNotIn("ATTENTION", self.tick(driver))
            self.assertEqual([c[3] for c in self.launched()], ["t50", "t50"], "a corrected entry is launched")
            # Launched by hand instead, a held entry's row lets the tasks after it start.
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.queue(entry("t50", budget=2), *rest, capacity={"far": 9})
            self.rows = [row("t50", state="merged"), row("t53")]
            self.assertNotIn("unknown key", self.tick(driver), "a launched entry's keys govern nothing")
            self.assertEqual([c[3] for c in self.launched()], ["t51", "t51"])

    def test_entries_that_share_an_issues_name_are_held_and_the_rest_goes_on(self) -> None:
        """A TAKEN NAME (wavedrive.py, ludics#2312): a tracker's number given as ``issue`` in several entries."""
        def entry(task: str, **more: Any) -> dict[str, Any]:
            return {"task": task, "profile": "sol", "host": "far", **more}

        def prepared() -> list[str]:
            return [c[3] for c in self.launched() if c[1] == "prep"]

        self.state = "RUNNING"
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        rows, right = [entry("g1", issue="2666"), entry("g2", issue="2666")], [entry("t51"), entry("t2666")]
        with self.world():
            self.queue(*rows, right[0], entry("t52", after=["g1"]), capacity={"far": 9})
            out = self.tick(driver)
            self.assertEqual(prepared(), ["t51"], "neither row is prepared: the first would have run as the tracker's own task")
            for task, other in (("g1", "g2"), ("g2", "g1")):
                self.assertIn(f"DRIVE ATTENTION {task} launch: its worker would be w1-2666, also that of the queued {other}, and wave prep"
                              " refuses a second task of that name.", out)
            self.assertIn("Give source in place of issue if its PR does not close issue 2666", out)
            self.assertEqual(out.count("ATTENTION"), 2)
            self.rows = [row("t51", state="merged")]
            self.assertEqual((self.tick(driver), prepared()), ("", []), "told once, and it is not final")
            # Corrected to what the coordinator meant: both launch on the next tick, with nothing more to say.
            self.queue(*[{"task": q["task"], "profile": "sol", "host": "far", "source": "2666"} for q in rows], capacity={"far": 9})
            self.assertNotIn("ATTENTION", self.tick(driver))
            self.assertEqual(prepared(), ["g1", "g2"])
            # The issue's own task keeps its place beside a row that took its number, which its row then holds too.
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.queue(rows[0], right[1], capacity={"far": 9})
            self.assertIn("ATTENTION g1 launch: its worker would be w1-2666, also that of the queued t2666,", self.tick(driver))
            self.assertEqual(prepared(), ["t2666"])
            self.rows = [row("t2666", worker="W1-2666", state="merged")]
            self.assertIn("ATTENTION g1 launch: its worker would be w1-2666, task t2666's on the board,", self.tick(driver))
            self.assertEqual(prepared(), [])

    def test_a_queue_that_prep_takes_is_not_held_for_its_issue_numbers(self) -> None:
        """A TAKEN NAME's other side (ludics#2312): stages, sources, an entry past its launch and one the coordinator prepares."""
        def entry(task: str, **more: Any) -> dict[str, Any]:
            return {"task": task, "profile": "sol", "host": "far", **more}

        self.state = "RUNNING"
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        refused = {"task": "g0", "worker": "", "session": "", "turn": wavedrive.LAUNCH, "kind": "launch", "status": "attention", "note": "x"}
        with open(os.path.join(self.wavedir, "logs", "drive.jsonl"), "w") as f:
            f.write(json.dumps(refused) + "\n")
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            # g0's prep was refused, so it has no row and will not be prepared again: r9, its second try, is free to go.
            self.queue(entry("g0", issue="9"), entry("r9", issue="9"), entry("t147"), entry("t147b", issue="147", stage="b"),
                       entry("p1", source="147"), entry("p2", source="147"), {"task": "t50", "profile": "opus"},
                       entry("n50", issue="50", stage="x"), entry("q1", issue="147", triage="red"), capacity={"far": 9})
            out = self.tick(driver)
            self.assertEqual([c[3] for c in self.launched() if c[1] == "prep"], ["r9", "t147", "t147b", "p1", "p2", "n50"])
            self.assertNotIn("its worker would be", out)
            self.assertNotIn("its id does not name", out)

    def test_a_task_that_can_never_come_due_holds_no_name(self) -> None:
        """A TAKEN NAME (ludics#2312): g1's prerequisite was dropped, so r9 is the one task of issue 9."""
        self.state = "RUNNING"
        self.queue({"task": "g1", "profile": "sol", "host": "far", "issue": "9", "after": ["t42"]},
                   {"task": "r9", "profile": "sol", "host": "far", "issue": "9"}, capacity={"far": 9})
        self.rows = [row("t42", state="dropped")]
        with self.world():
            out = self.once()[1]
        self.assertIn("DRIVE ATTENTION g1 launch: the queued task cannot come due: t42", out)
        self.assertNotIn("its worker would be", out)
        self.assertEqual([c[3] for c in self.launched() if c[1] == "prep"], ["r9"])

    def test_the_names_compared_have_the_wave_files_prefix_as_it_stands(self) -> None:
        """A TAKEN NAME (ludics#2312): prep reads the file afresh, and an edited worker_prefix is no drift that holds a task."""
        self.state = "RUNNING"
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.edit_wave(lambda data: data.update(worker_prefix="w2"))
        self.queue({"task": "r9", "profile": "sol", "host": "far", "issue": "9"}, capacity={"far": 9})
        with self.world():
            self.rows = [row("t42", worker="w2-9", state="merged")]
            self.assertIn("ATTENTION r9 launch: its worker would be w2-9, task t42's on the board", self.tick(driver))
            self.assertEqual(self.launched(), [])
            self.rows = [row("t42", worker="w1-9", state="merged")]
            self.assertNotIn("its worker would be", self.tick(driver))
            self.assertEqual([c[3] for c in self.launched() if c[1] == "prep"], ["r9"])

    def test_an_entry_prep_cannot_resolve_is_held_and_told_at_once_and_the_rest_goes_on(self) -> None:
        """AN UNRESOLVED ENTRY (wavedrive.py, ludics#2334): told when it is queued, not at its launch."""
        def entry(task: str, **more: Any) -> dict[str, Any]:
            return {"task": task, "profile": "sol", "host": "far", **more}

        def prepared() -> list[str]:
            return [c[3] for c in self.launched() if c[1] == "prep"]

        self.state = "RUNNING"
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        with self.world():
            for bad, why in ((entry("g1"), "task g1 is no t<N>"), (entry("g1", issue="#9"), "an issue number is digits, not '#9'"),
                             (entry("g1", source="o/up#9"), "an issue number is digits, not 'o/up#9'")):
                with self.subTest(why=why):
                    self.rows = [row("t42", state="launched")]
                    # Not due itself: it is told all the same.
                    self.queue({**bad, "after": ["t42"]}, entry("t52", after=["g1"]), entry("t51"), capacity={"far": 9})
                    out = self.tick(driver)
                    self.assertIn(f"DRIVE ATTENTION g1 launch: wave prep cannot tell what its entry is about: {why}", out)
                    self.assertEqual((out.count("ATTENTION"), prepared()), (1, ["t51"]), "what does not wait for it goes on")
                    self.rows.append(row("t51"))
                    self.assertEqual((self.tick(driver), prepared()), ("", []), "told once, and not final")
                    # Due now, and as wrong as before: no prep is asked, and an independent task due with it goes on.
                    self.rows = [row("t42", state="merged"), row("t51")]
                    self.queue({**bad, "after": ["t42"]}, entry("t52", after=["g1"]), entry("t53", after=["t42"]), capacity={"far": 9})
                    self.assertNotIn("ATTENTION", self.tick(driver))
                    self.assertEqual(prepared(), ["t53"], "neither the held entry nor the task after it reaches prep")
                    self.queue(entry("g1", source="9", after=["t42"]), entry("t52", after=["g1"]), capacity={"far": 9})
                    self.assertNotIn("ATTENTION", self.tick(driver))
                    self.assertEqual(prepared(), ["g1"], "a corrected entry is prepared on the next tick, and t52 waits for its merge")
                    os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))

    def test_an_issue_the_tasks_id_does_not_name_is_told_once_and_launched(self) -> None:
        self.state = "RUNNING"
        for made in ("logs", "msgs"):
            os.makedirs(os.path.join(self.wavedir, made), exist_ok=True)
        driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
        self.queue({"task": "g24", "profile": "sol", "host": "far", "issue": "2666"}, capacity={"far": 9})
        with self.world():
            self.rc["halted"] = 1
            self.assertIn("ATTENTION g24 launch: its entry gives issue 2666, which its id does not name", self.tick(driver))
            self.assertNotIn("does not name", self.tick(driver), "once a task")
            self.rc["halted"] = 0
            self.tick(driver)
            self.assertEqual([c[1] for c in self.launched()], ["prep", "launch"], "a warning holds nothing")

    def test_a_native_entry_with_a_key_it_does_not_take_is_held_and_never_cued(self) -> None:
        self.queue({"task": "t50", "profile": "opus", "host": "far"}, {"task": "t51", "legs": ["gpu-box"]}, {"task": "t52", "profile": "opus"})
        with self.world():
            out = self.once()[1]
            for task, key in (("t50", "host"), ("t51", "legs")):
                self.assertIn(f'DRIVE ATTENTION {task} launch: its queue entry has unknown key(s) "{key}" (a native entry takes task and'
                              " optionally profile, after, tier, acceptance, stage, triage, triage_boxes, inputs, evidence", out)
                self.assertNotIn(f"{task} is due", out)
            self.assertIn("t52 is due: launch it", out)

    def test_coordinator_inputs_forwarded_cued_and_checked_against_pending_prep(self) -> None:
        good = {"task": "t50", "profile": "sol", "host": "far"}
        with self.world():
            self.queue({**good, "inputs": ["../src"]})
            self.assertIn("relative to the repository root", self.once()[1])
            self.queue({"task": "t51", "profile": "opus", "inputs": ["a b/*.ml"]},
                       {**good, "inputs": ["a b/*.ml", "bench/"]})
            self.assertIn("wave prep --input 'a b/*.ml'", self.once()[1])
            prep, = [c for c in self.launched() if c[:2] == ["wave", "prep"]]
            start = prep.index("--input")
            self.assertEqual(prep[start:start + 4], ["--input", "a b/*.ml", "--input", "bench/"])
            os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
            with open(os.path.join(self.wavedir, "prep", "t52.json"), "w") as f:
                json.dump({"task": "t52", "wave": "wv", "done": ["manifest", "unprepare"]}, f)
            self.queue({**good, "task": "t52", "inputs": ["src/"]})
            self.calls.clear()
            self.assertIn("prepared with no inputs, and the queue names inputs ['src/']", self.once()[1])
            self.assertEqual(self.launched(), [])

    def test_owed_evidence_is_forwarded_cued_and_checked_against_a_pending_prep(self) -> None:
        good = {"task": "t50", "profile": "sol", "host": "far"}
        with self.world():
            self.queue({**good, "evidence": ["Compare"]})
            self.assertIn("evidence is a nonempty list of distinct names", self.once()[1])
            self.queue({**good, "evidence": ["compare"]})
            self.assertIn("evidence needs a configured reviewer", self.once()[1])
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"},
                                    review={"kind": "claude", "model": "opus"}, **MIXED), f)
            self.queue({"task": "t51", "profile": "opus", "evidence": ["compare"]}, {**good, "inputs": ["src/"], "evidence": ["a", "b"]})
            self.assertIn("wave prep --evidence compare", self.once()[1])
            prep, = [c for c in self.launched() if c[:2] == ["wave", "prep"]]
            start = prep.index("--input")
            self.assertEqual(prep[start:start + 6], ["--input", "src/", "--evidence", "a", "--evidence", "b"])
            os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
            with open(os.path.join(self.wavedir, "prep", "t52.json"), "w") as f:
                json.dump({"task": "t52", "wave": "wv", "evidence": ["a"], "done": ["manifest", "unprepare"]}, f)
            self.queue({**good, "task": "t52", "evidence": ["b"]})
            self.calls.clear()
            self.assertIn("prepared with evidence ['a'], and the queue names evidence ['b']", self.once()[1])
            self.assertEqual(self.launched(), [])

    def test_a_queued_task_prepared_with_the_plan_gate_is_the_coordinators_to_launch(self) -> None:
        """No entry says the gate, so a stale re-prep would launch a worker that waits for no GO (ludics#2109).
        The attention is final, so its advice is a launch by hand: un-prepared, the queue still skips the task."""
        path = os.path.join(self.wavedir, "prep", "t52.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with self.world():
            with open(path, "w") as f:
                json.dump({"task": "t52", "wave": "wv", "plan_gate": True, "done": ["manifest", "unprepare"]}, f)
            self.queue({"task": "t52", "profile": "sol", "host": "far"})
            out = self.once()[1]
            self.assertIn("the task is prepared with --plan-gate", out)
            self.assertIn("to drop the gate, wave unprep, prep it without --plan-gate and launch it by hand too", out)
            self.assertEqual(self.launched(), [])
            os.unlink(path)
            self.once()
            self.assertEqual(self.launched(), [], "a final attention: only a launch by hand starts it")

    def test_queue_acceptance_measurement_forwarding_cues_refusals_and_manifest_mismatch(self) -> None:
        good = {"task": "t50", "profile": "sol", "host": "far"}
        with self.world():
            # Invalid acceptance value refused.
            self.queue({**good, "acceptance": "fast"})
            self.assertIn("acceptance is one of measurement", self.once()[1])
            # Measurement acceptance without reviewer in wave.json refused.
            self.queue({**good, "acceptance": "measurement"})
            self.assertIn("acceptance 'measurement' needs a configured reviewer", self.once()[1])
            # Configure reviewer and verify CLI forwarding + native cue.
            with open(self.path, "w") as f:
                json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"},
                                    review={"kind": "claude", "model": "opus"}, **MIXED), f)
            self.queue({"task": "t51", "profile": "opus", "tier": "D2", "acceptance": "measurement"},
                       {**good, "acceptance": "measurement"})
            out = self.once()[1]
            self.assertIn("wave prep --tier D2 --acceptance measurement", out)
            preps = [c for c in self.launched() if c[:2] == ["wave", "prep"]]
            self.assertEqual(len(preps), 1)
            self.assertIn("--acceptance", preps[0])
            self.assertEqual(preps[0][preps[0].index("--acceptance") + 1], "measurement")
            # Pending row whose manifest acceptance disagrees with queue.json raises attention and launches nothing.
            self.rows = [row("t52", state="pending")]
            os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
            manifest_path = os.path.join(self.wavedir, "prep", "t52.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({
                    "task": "t52", "wave": "wv", "acceptance": "measurement", "done": ["manifest", "ready"],
                    "launch": {
                        "wave": "wv", "repository": "o/staging", "main": "main", "transport": "cli", "kind": "codex",
                        "model": "gpt-6.1-sol", "effort": "medium", "host": "far", "remote": True,
                        "host_checkout": "/home/u/repo", "scratch": "/home/u/wave-scratch/wv/t52",
                        "worker": "w1-52", "branch": "codex/w1-52", "base": A,
                        "worktree": "/home/u/repo-worktrees/w1-52", "number": "52", "issue_ref": "o/up#52",
                        "allow_rival": [], "standing": "wv-t52-far-iterate", "legs": [],
                    },
                }, f)
            self.queue({"task": "t52", "profile": "sol", "host": "far"})
            self.calls.clear()
            out = self.once()[1]
            self.assertIn("prepared with acceptance 'measurement', and the queue names no acceptance", out)
            self.assertEqual(self.launched(), [])
            # Rowless fenced unprep manifest whose acceptance disagrees with queue.json also raises attention.
            self.rows = []
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({"task": "t52", "wave": "wv", "acceptance": "measurement", "done": ["manifest", "unprepare"]}, f)
            os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
            self.calls.clear()
            out = self.once()[1]
            self.assertIn("prepared with acceptance 'measurement', and the queue names no acceptance", out)
            self.assertEqual(self.launched(), [])

    def test_a_prepared_task_whose_entry_disagrees_launches_once_the_entry_is_corrected(self) -> None:
        """ludics#2179: the line tells the coordinator to correct the entry, so it must not be final."""
        with open(self.path, "w") as f:
            json.dump(wave_data(self.dir, vars={"COORD": "s", "MAIN": "main"}, review={"kind": "claude", "model": "opus"}, **MIXED), f)
        self.rows = [row("t52", state="pending")]
        self.state = "RUNNING"
        path = os.path.join(self.wavedir, "prep", "t52.json")
        for key, prepared, other in (("inputs", ["src/"], ["bench/"]), ("evidence", ["a"], ["b"]), ("acceptance", "measurement", None)):
            with self.subTest(key=key), self.world():
                def queue(value: Any, name: str = key) -> None:
                    self.queue({"task": "t52", "profile": "sol", "host": "far", **({name: value} if value else {})})
                shutil.rmtree(os.path.join(self.wavedir, "logs"), ignore_errors=True)
                os.makedirs(os.path.join(self.wavedir, "logs"))
                os.makedirs(os.path.join(self.wavedir, "msgs"), exist_ok=True)
                self.manifest("t52", "far", B)
                with open(path, encoding="utf-8") as f:
                    manifest = json.load(f)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({**manifest, key: prepared}, f)
                driver = wavedrive.Driver(self.cfg, wave.load_wave(self.path, "drive"))
                queue(other)
                self.assertIn(f"DRIVE ATTENTION t52 launch: the task is prepared with {key} {prepared!r}", self.tick(driver))
                self.assertEqual((self.tick(driver), self.launched()), ("", []), "told once, and not launched")
                queue(prepared)
                self.assertNotIn("ATTENTION", self.tick(driver))
                self.assertEqual([c[:4] for c in self.launched()], [["wave", "launch", self.path, "t52"]])

    def test_queue_stage_forwarding_cues_refusals_and_manifest_mismatch(self) -> None:
        """waveprep.py's THE STAGE through the queue (ludics#1491): two stages of one issue, each its own
        prep; a bad stage refuses the file; a prepared stage the entry no longer names is attention."""
        with self.world():
            for entry, why in (({"issue": "147", "stage": "S1"}, "stage is lowercase letters and digits"),
                               ({"issue": "147", "stage": 1}, "its values are text"),
                               ({"source": "147", "stage": "s1"}, "stage is for an issue task")):
                self.queue({"task": "t147a", "profile": "sol", "host": "far", **entry})
                self.assertIn(why, self.once()[1])
            self.queue({"task": "t147a", "profile": "sol", "host": "far", "issue": "147", "stage": "s1"},
                       {"task": "t147c", "profile": "opus", "after": ["t147a"], "stage": "s3"},
                       {"task": "t147b", "profile": "sol", "host": "far", "issue": "147", "stage": "s2", "after": ["t147a"]})
            self.once()
            self.assertEqual(self.launched()[0], ["wave", "prep", self.path, "t147a", "--base", B, "--profile", "sol", "--host", "far",
                                                  "--issue", "147", "--stage", "s1", *self.held()])
            self.rows = [row("t147a", state="merged")]
            self.calls.clear()
            out = self.once()[1]
            self.assertIn("t147c is due: launch it (its after tasks t147a merged, launches not halted, the launch gate open):"
                          " wave prep --stage s3, then gate --wait", out)
            self.assertEqual(self.launched()[0], ["wave", "prep", self.path, "t147b", "--base", B, "--profile", "sol", "--host", "far",
                                                  "--issue", "147", "--stage", "s2", *self.held()])
            # A prepared task whose recorded stage is not its entry's is told and not launched; it is no
            # final line, so the entry corrected to the prepared stage launches on the next tick, same ledger.
            self.rows = [row("t52", state="pending")]
            self.state = "RUNNING"
            for recorded, queued, said in (("s1", {}, "prepared with stage 's1', and the queue names no stage"),
                                           ("", {"stage": "none"}, "prepared with no stage, and the queue names stage 'none'")):
                with self.subTest(recorded=recorded, queued=queued):
                    if os.path.exists(os.path.join(self.wavedir, "logs", "drive.jsonl")):
                        os.remove(os.path.join(self.wavedir, "logs", "drive.jsonl"))
                    self.manifest("t52", "far", B)
                    path = os.path.join(self.wavedir, "prep", "t52.json")
                    with open(path, encoding="utf-8") as f:
                        manifest = json.load(f)
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump({**manifest, **({"stage": recorded} if recorded else {})}, f)
                    self.queue({"task": "t52", "profile": "sol", "host": "far", **queued})
                    out = self.once()[1]
                    self.assertIn(f"DRIVE ATTENTION t52 launch: the task is {said}", out)
                    self.assertEqual(self.launched(), [])
                    self.queue({"task": "t52", "profile": "sol", "host": "far", **({"stage": recorded} if recorded else {})})
                    out = self.once()[1]
                    self.assertNotIn("prepared with", out)
                    self.assertEqual(self.launched()[0][:4], ["wave", "launch", self.path, "t52"], out)


if __name__ == "__main__":
    unittest.main()

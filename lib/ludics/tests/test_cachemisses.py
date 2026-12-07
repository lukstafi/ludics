"""cachemisses: the --agy reader's call to fleet-worker.sh stream, with ``proc.run_tool`` faked.

issue-wave/scripts/test-cache-misses.py drives the whole command through its shim on every
platform; these cases pin the one call in the package's own shards (ludics#1550).
"""

import json
import unittest
from typing import Any
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cachemisses, proc


def record(worker: str, text: str | None = None, archive: str | None = None, why: str | None = None) -> str:
    rec: dict[str, Any] = {"worker": worker, "archive": archive, "path": f"workers/{worker}/stream.jsonl"}
    rec.update({"read": True, "text": text} if why is None else {"read": False, "why": why})
    return json.dumps(rec)


class ReadHost(unittest.TestCase):
    def test_the_call_is_bounded_and_names_the_host_and_workers(self) -> None:
        with mock.patch.object(proc, "run_tool", return_value=proc.Completed(0, "", "")) as run:
            cachemisses.read_host("box", ["w-1", "-w"], None, 7)
        run.assert_called_once()
        self.assertEqual(run.call_args.args, (cachemisses.FLEET_WORKER, ["stream", "box", "--archives", "--", "w-1", "-w"]))
        self.assertEqual(run.call_args.kwargs["timeout"], 7)

    def test_a_timeout_reads_as_no_answer(self) -> None:
        late = proc.Completed(124, "partial", "fleet-worker.sh: no answer in 7s\n")
        with mock.patch.object(proc, "run_tool", return_value=late):
            self.assertEqual(cachemisses.read_host("box", ["w-1"], None, 7), proc.Completed(124, "", "no answer in 7 s"))

    def test_a_call_that_cannot_start_reads_as_a_failure_not_an_exception(self) -> None:
        with mock.patch.object(proc, "run_tool", side_effect=OSError(7, "Argument list too long")):
            done = cachemisses.read_host("box", ["w-1"], None, 7)
        self.assertEqual(done.rc, 127)
        self.assertIn("cannot start fleet-worker.sh: [Errno 7] Argument list too long", done.stderr)


class WorkerStreams(unittest.TestCase):
    def test_each_host_is_one_call_and_a_failed_one_leaves_its_workers_unread(self) -> None:
        answers = {
            "a": proc.Completed(1, "\n".join([record("w-1", "s1"), record("w-1", "s0", archive="w-1-20261203T120000Z-1"),
                                               record("w-2", why="absent")]), ""),
            "b": proc.Completed(0, "", ""),
        }
        calls: list[str] = []

        def run_tool(_name: str, args: list[str], **_kw: object) -> proc.Completed:
            calls.append(args[1])
            if args[1] == "b":
                raise OSError(7, "Argument list too long")
            return answers[args[1]]

        rows = [("t1", "w-1", "a"), ("t2", "w-2", "a"), ("t3", "w-3", "b")]
        with mock.patch.object(proc, "run_tool", side_effect=run_tool):
            found, unread = cachemisses.worker_streams(rows, None, 5)
        self.assertEqual(calls, ["a", "b"])
        self.assertEqual(found, [("t1 w-1", "worker", "s1"), ("t1 w-1 (w-1-20261203T120000Z-1)", "worker", "s0")])
        self.assertEqual(unread, [("t2 w-2", "no stream on a"),
                                  ("t3 w-3", "stream b: cannot start fleet-worker.sh: [Errno 7] Argument list too long")])


if __name__ == "__main__":
    unittest.main()

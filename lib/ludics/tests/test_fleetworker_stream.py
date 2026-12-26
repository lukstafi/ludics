"""ludics.fleetworker.stream (``stream``, ludics#1474): a worker's stream.jsonl whole, through
fleet-worker.sh, on this box (``local`` and FLEET_LOCAL_BOX) and on a fake far box reached by run_on's
own ssh argv, over scratch state roots."""

import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from typing import Any

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import stream, workers

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(CHECKOUT, "issue-wave", "scripts", "fleet-worker.sh")

# ssh -o K=V... HOST CMD: CMD runs here under HOST's fixture home, as the remote login shell would run
# it; a HOST with no fixture home never answers (exit 255, as ssh does), and HOST `unnamed` is a name
# ssh refuses before connecting (exit 255 too, ludics#1528).
FAKE_SSH = """#!/bin/sh
log=/dev/stderr
case $1 in -E*) log=${1#-E}; shift ;; esac
while [ "$1" = -o ]; do shift 2; done
host=$1; shift
[ "$host" != unnamed ] || { echo "ssh: Could not resolve hostname $host: nodename nor servname provided, or not known" >> "$log"; exit 255; }
[ -d "$FAKE_HOMES/$host" ] || { echo "ssh: connect to host $host port 22: Operation timed out" >> "$log"; exit 255; }
HOME="$FAKE_HOMES/$host" exec sh -c "$*"
"""


class StampShape(unittest.TestCase):
    def test_a_stamp_is_the_shape_the_archives_are_matched_by(self) -> None:
        self.assertRegex(workers.stamp(), "^" + workers.STAMP_ERE + "$")
        for other in ("followup-20261203T120000Z-7", "20261203T120000Z", "20261203T120000Z-", "2026120T120000Z-7"):
            self.assertIsNone(re.fullmatch(workers.STAMP_ERE, other), other)


def frame(name: str, archive: str, path: str, data: bytes, status: str = "0") -> str:
    return f"# stream {name} {archive} {path}\n" + base64.encodebytes(data).decode() + f"\n# end {status}\n"


class Wire(unittest.TestCase):
    """THE WIRE, parsed: each frame becomes THE OUTPUT's record, whatever arrives whole or not."""

    def test_frames_become_records_in_order(self) -> None:
        out = (frame("w-1", "-", "workers/w-1/stream.jsonl", b'{"a":1}\n\xff\n')
               + "# absent w-2\n"
               + frame("w-1", "w-1-20261203T120000Z-7", "replaced/w-1-20261203T120000Z-7/stream.jsonl", b"")
               + frame("w-3", "-", "workers/w-3/stream.jsonl", b"x", status="1"))
        self.assertEqual(stream.records(out), [
            {"worker": "w-1", "archive": None, "path": "workers/w-1/stream.jsonl", "read": True, "text": '{"a":1}\n�\n'},
            {"worker": "w-2", "archive": None, "path": "workers/w-2/stream.jsonl", "read": False, "why": "absent"},
            {"worker": "w-1", "archive": "w-1-20261203T120000Z-7", "path": "replaced/w-1-20261203T120000Z-7/stream.jsonl",
             "read": True, "text": ""},
            {"worker": "w-3", "archive": None, "path": "workers/w-3/stream.jsonl", "read": False, "why": "read exit 1"},
        ])

    def test_a_frame_that_did_not_arrive_whole_is_not_read(self) -> None:
        cut = frame("w-1", "-", "workers/w-1/stream.jsonl", b"abcdef" * 40).rsplit("# end", 1)[0]
        self.assertEqual(stream.records(cut)[0]["why"], "cut short")
        garbled = "# stream w-1 - workers/w-1/stream.jsonl\nnot*base64\n# end 0\n"
        self.assertEqual(stream.records(garbled)[0]["why"], "garbled")
        self.assertEqual(stream.records("noise\n# nothing\n"), [])


class Verb(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-stream-test."))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.homes = os.path.join(self.root, "homes")
        self.here = os.path.join(self.homes, "here", ".local", "state", "issue-wave")
        self.far = os.path.join(self.homes, "far", ".local", "state", "issue-wave")
        bin_dir = os.path.join(self.root, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "ssh"), "w") as f:
            f.write(FAKE_SSH)
        os.chmod(os.path.join(bin_dir, "ssh"), 0o755)
        self.env = {**os.environ, "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""), "FAKE_HOMES": self.homes,
                    "HOME": os.path.join(self.homes, "here"), "ISSUE_WAVE_STATE": "$HOME/.local/state/issue-wave",
                    "FLEET_LOCAL_BOX": "here", "FLEET_BOXES": "here far gone unnamed"}

    def put(self, state: str, rel: str, data: bytes) -> str:
        path = os.path.join(state, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def run_verb(self, *args: str) -> tuple[int, list[dict[str, Any]], str]:
        done = subprocess.run([SCRIPT, "stream", *args], capture_output=True, text=True, env=self.env)
        return done.returncode, [json.loads(line) for line in done.stdout.splitlines()], done.stderr

    def test_current_and_own_archives_in_time_order_and_no_longer_names(self) -> None:
        for state, box in ((self.here, "here"), (self.here, "local"), (self.far, "far")):
            with self.subTest(box=box):
                self.put(state, "workers/w-1/stream.jsonl", b'{"now":1}\n\xe2\x80\xa8\n')
                self.put(state, "replaced/w-1-20261203T120000Z-42/stream.jsonl", b'{"second":1}\n')
                self.put(state, "replaced/w-1-20261201T090000Z-7/stream.jsonl", b'{"first":1}\n')
                self.put(state, "replaced/w-1-followup-20261203T120000Z-42/stream.jsonl", b"other")
                self.put(state, "replaced/w-1-20261203T120000Z/stream.jsonl", b"no pid")
                rc, recs, errs = self.run_verb(box, "w-1", "--archives")
                self.assertEqual(rc, 0, errs)
                self.assertEqual([(r["archive"], r["text"]) for r in recs], [
                    (None, '{"now":1}\n \n'),
                    ("w-1-20261201T090000Z-7", '{"first":1}\n'),
                    ("w-1-20261203T120000Z-42", '{"second":1}\n'),
                ])
                rc, recs, errs = self.run_verb(box, "w-1")
                self.assertEqual((rc, [r["archive"] for r in recs]), (0, [None]), errs)

    def test_an_absent_or_unreadable_stream_is_a_record_and_exit_1(self) -> None:
        self.put(self.far, "workers/w-1/stream.jsonl", b"{}\n")
        locked = self.put(self.far, "replaced/w-1-20261203T120000Z-42/stream.jsonl", b"{}\n")
        os.chmod(locked, 0)
        if os.access(locked, os.R_OK):
            self.skipTest("a mode-0 file is still readable here (running as root)")
        rc, recs, errs = self.run_verb("far", "w-1", "w-2", "w-1", "--archives")
        self.assertEqual(rc, 1, errs)
        self.assertEqual([(r["worker"], r["archive"], r["read"], r.get("why")) for r in recs], [
            ("w-1", None, True, None),
            ("w-1", "w-1-20261203T120000Z-42", False, "read exit 1"),
            ("w-2", None, False, "absent"),
        ])

    def on_first_read(self, action: str) -> None:
        """A base64 that runs ``action`` (sh, the state root in ``$S``) before its first read only:
        the file it encodes is already open on its stdin. Every path travels in the environment."""
        fake = os.path.join(self.root, "bin", "base64")
        self.env.update({"FIRST_READ_FLAG": os.path.join(self.root, "first read done"), "S": self.here,
                         "REAL_BASE64": shutil.which("base64", path=self.env["PATH"]) or "base64"})
        with open(fake, "w") as f:
            f.write('#!/bin/sh\nif [ ! -e "$FIRST_READ_FLAG" ]; then : > "$FIRST_READ_FLAG"; ' + action
                    + '; fi\nexec "$REAL_BASE64" "$@"\n')
        os.chmod(fake, 0o755)

    def test_a_record_replaced_while_it_is_read_is_not_read_twice(self) -> None:
        # The first base64 (the current stream's, its file already open) runs `launch --replace`'s
        # move first: the old bytes are read as current and would be read again as the new archive.
        self.put(self.here, "workers/w-1/stream.jsonl", b'{"old":1}\n')
        self.put(self.here, "workers/w-2/stream.jsonl", b'{"other":1}\n')
        self.on_first_read('mkdir -p "$S/replaced" && mv "$S/workers/w-1" "$S/replaced/w-1-20261205T000000Z-9" && '
                           'mkdir "$S/workers/w-1" && printf \'{"new":1}\\n\' > "$S/workers/w-1/stream.jsonl"')
        rc, recs, errs = self.run_verb("here", "--archives", "w-1", "w-2")
        self.assertEqual(rc, 1, errs)
        self.assertEqual([(r["worker"], r["archive"], r["read"], r.get("why")) for r in recs], [
            ("w-1", None, False, "replaced during the read"),
            ("w-2", None, True, None),
        ])
        rc, recs, errs = self.run_verb("here", "--archives", "w-1")   # read again, after the move
        self.assertEqual(rc, 0, errs)
        self.assertEqual([(r["archive"], r["text"]) for r in recs],
                         [(None, '{"new":1}\n'), ("w-1-20261205T000000Z-9", '{"old":1}\n')])

    def test_an_archive_directory_that_cannot_be_listed_is_not_taken_for_none(self) -> None:
        self.put(self.here, "workers/w-1/stream.jsonl", b"{}\n")
        self.put(self.here, "replaced/w-1-20261203T120000Z-42/stream.jsonl", b"{}\n")
        replaced = os.path.join(self.here, "replaced")
        os.chmod(replaced, 0)
        self.addCleanup(os.chmod, replaced, 0o755)
        if os.access(replaced, os.R_OK):
            self.skipTest("a mode-0 directory is still readable here (running as root)")
        rc, recs, errs = self.run_verb("here", "w-1", "--archives")
        self.assertEqual(rc, 1, errs)
        self.assertEqual([(r["archive"], r["read"], r.get("why")) for r in recs], [
            (None, True, None), ("*", False, "the archive directory could not be listed"),
        ])
        rc, recs, errs = self.run_verb("here", "w-1")   # without --archives, nothing is asked of it
        self.assertEqual((rc, len(recs)), (0, 1), errs)

    def test_an_archive_directory_that_turns_unlistable_mid_call_is_not_taken_for_none(self) -> None:
        # w-1 has no archive; while its stream is read, replaced/ loses its permissions: w-2's
        # listings fail, and w-2's archive is not silently dropped.
        self.put(self.here, "workers/w-1/stream.jsonl", b"{}\n")
        self.put(self.here, "workers/w-2/stream.jsonl", b"{}\n")
        self.put(self.here, "replaced/w-2-20261203T120000Z-42/stream.jsonl", b"{}\n")
        replaced = os.path.join(self.here, "replaced")
        self.addCleanup(os.chmod, replaced, 0o755)
        self.on_first_read('chmod 0 "$S/replaced"')
        rc, recs, errs = self.run_verb("here", "--archives", "w-1", "w-2")
        if os.access(replaced, os.R_OK):
            self.skipTest("a mode-0 directory is still readable here (running as root)")
        self.assertEqual(rc, 1, errs)
        self.assertEqual([(r["worker"], r["archive"], r["read"], r.get("why")) for r in recs], [
            ("w-1", None, True, None), ("w-1", "*", False, "the archive directory could not be listed"),
            ("w-2", None, True, None), ("w-2", "*", False, "the archive directory could not be listed"),
        ])

    def test_a_box_with_no_state_or_no_answer_prints_no_record(self) -> None:
        os.makedirs(os.path.join(self.homes, "far"))
        rc, recs, errs = self.run_verb("far", "w-1")
        self.assertEqual((rc, recs), (3, []))
        self.assertIn(f"STREAM UNKNOWN far: no state directory {self.far}", errs)
        rc, recs, errs = self.run_verb("gone", "w-1")
        self.assertEqual((rc, recs), (4, []))
        self.assertEqual(errs.splitlines()[-1], "STREAM UNREACHABLE gone")

    def test_a_word_that_names_no_box_is_refused_and_an_ssh_refusal_is_unresolved(self) -> None:
        # ludics#1528: the transport's one box-word check, and ssh's own refusal before connecting.
        # `gone` above (a roster box that does not answer) is the control: still UNREACHABLE, exit 4.
        for word in ("far w-1", "nowhere"):
            with self.subTest(word=word):
                rc, recs, errs = self.run_verb(word, "w-1")
                self.assertEqual((rc, recs), (2, []), errs)
                self.assertIn(f"{shlex.quote(word)} is no box of this fleet (FLEET_BOXES: here far gone unnamed;", errs)
                self.assertNotIn("UNREACHABLE", errs)
        # A name ssh refuses before connecting has its own word, the no-answer exit (4) and ssh's reason.
        rc, recs, errs = self.run_verb("unnamed", "w-1")
        self.assertEqual((rc, recs), (4, []), errs)
        self.assertIn("ssh: Could not resolve hostname unnamed: nodename nor servname provided, or not known\n", errs)
        self.assertRegex(errs.splitlines()[-1], r"^STREAM UNRESOLVED unnamed \(ssh: Could not resolve hostname unnamed: ")

    def test_after_dashes_every_word_is_a_name(self) -> None:
        self.put(self.here, "workers/-w/stream.jsonl", b"{}\n")
        rc, recs, errs = self.run_verb("here", "--archives", "--", "-w", "--archives")
        self.assertEqual(rc, 1, errs)
        self.assertEqual([(r["worker"], r["read"]) for r in recs], [("-w", True), ("--archives", False)])

    def test_usage(self) -> None:
        for args, why in ((["here"], "<box> <name> required"), (["here", "a b"], "name must be"),
                          (["here", ".x"], "name must be"), (["here", "w-1", "--all"], "unknown option --all"),
                          (["here", "-w"], "unknown option -w"),
                          (["-oProxyCommand=x", "w-1"], "unknown option -oProxyCommand=x"),
                          (["--", "-oProxyCommand=x", "w-1"], "is no box")):
            rc, recs, errs = self.run_verb(*args)
            self.assertEqual((rc, recs), (2, []), args)
            self.assertIn(why, errs, args)


if __name__ == "__main__":
    unittest.main()

"""Units of prreview/scratchspace.py (ludics#1751): the probe write, the listing of what this user
has beside the scratch, and the refusal's text. The refusals merge makes of them are
test_prreview_mergebuild.py's ``Scratch``. A full volume is stood in for by the error its write
raises: no quota is made here."""

import errno
import itertools
import os
import shutil
import tempfile
import unittest
from unittest import mock

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.prreview import scratchspace


class ScratchSpace(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="ludics-scratchspace-test."))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def put(self, path: str, kib: int) -> str:
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(os.urandom(kib * 1024))
            handle.flush()
            os.fsync(handle.fileno())  # st_blocks counts a delayed allocation only once it is made
        return full

    def test_a_writable_directory_passes_and_keeps_nothing(self) -> None:
        self.assertIsNone(scratchspace.probe(self.dir))
        self.assertEqual(os.listdir(self.dir), [])

    def test_the_probe_returns_the_error_of_the_write_itself(self) -> None:
        # The file is made and its write fails, as on a quota with an inode to spare.
        for number in (errno.EDQUOT, errno.ENOSPC):
            with self.subTest(errno=number):
                failing = mock.mock_open()
                failing.return_value.write.side_effect = OSError(number, os.strerror(number))
                with mock.patch("builtins.open", failing):
                    exc = scratchspace.probe(self.dir)
                assert exc is not None
                self.assertEqual(exc.errno, number)
        self.assertEqual(os.listdir(self.dir), [])

    def test_an_error_that_only_the_flush_to_disk_shows_is_found(self) -> None:
        with mock.patch.object(os, "fsync", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            exc = scratchspace.probe(self.dir)
        assert exc is not None
        self.assertEqual(exc.errno, errno.EDQUOT)
        self.assertEqual(os.listdir(self.dir), [])

    def test_another_volume_mounted_there_is_not_listed(self) -> None:
        self.put("mounted/a", 64)
        real = os.stat(self.dir)
        other = os.stat_result((*real[:2], real.st_dev + 1, *real[3:]))
        with mock.patch.object(os, "stat", return_value=other):
            self.assertEqual(scratchspace.largest(self.dir), ([], ""))

    def test_the_deadline_holds_inside_one_directory(self) -> None:
        for name in ("a", "b", "c", "d"):
            self.put(f"large/{name}", 64)
        # Readings: the start, the parent, `large` in it, `large` itself, its first two files.
        clock = itertools.chain([0.0, 1.0, 2.0, 3.0, 4.0, 5.0], itertools.repeat(99.0))
        with mock.patch.object(scratchspace.time, "monotonic", lambda: next(clock)):
            found, why = scratchspace.largest(self.dir, seconds=10)
        self.assertEqual(why, "read for 10s only")
        self.assertEqual([path for path, _ in found], [os.path.join(self.dir, "large")])
        self.assertGreaterEqual(found[0][1], 128 * 1024)
        self.assertLess(found[0][1], 192 * 1024)

    def test_the_deadline_holds_over_queued_empty_directories(self) -> None:
        for name in ("a", "b", "c", "d"):
            os.makedirs(os.path.join(self.dir, "large", name))
        # As above, then the four empty directories as they are listed: none of them is opened.
        clock = itertools.chain([float(n) for n in range(8)], itertools.repeat(99.0))
        with mock.patch.object(scratchspace.time, "monotonic", lambda: next(clock)), \
                mock.patch.object(os, "scandir", side_effect=os.scandir) as opened:
            _, why = scratchspace.largest(self.dir, seconds=10)
        self.assertEqual(why, "read for 10s only")
        self.assertEqual(opened.call_count, 2)

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 directory")
    def test_what_cannot_be_read_makes_the_listing_incomplete(self) -> None:
        self.put("tree/seen", 64)
        shut = os.path.dirname(self.put("tree/shut/a", 64))
        os.chmod(shut, 0)
        self.addCleanup(os.chmod, shut, 0o700)
        found, why = scratchspace.largest(self.dir)
        self.assertEqual(([path for path, _ in found], why),
                         ([os.path.join(self.dir, "tree")], "part of it could not be read"))
        self.assertEqual(scratchspace.largest(shut), ([], "part of it could not be read"), "the parent itself")
        text = scratchspace.refusal(OSError(errno.ENOSPC, "No space left on device"), shut)
        self.assertIn("files there (incomplete: part of it could not be read): none.", text)

    def test_the_largest_come_first_by_everything_below_them(self) -> None:
        self.put("small/a", 64)
        self.put("large/deep/er/a", 256)
        self.put("large/b", 256)
        file = self.put("file", 128)
        mine = self.put("scratch/a", 1024)
        os.symlink(mine, os.path.join(self.dir, "link"))
        found, why = scratchspace.largest(self.dir, os.path.join(self.dir, "scratch"))
        self.assertEqual(why, "")
        self.assertEqual([path for path, _ in found], [os.path.join(self.dir, "large"), file, os.path.join(self.dir, "small")])
        self.assertGreaterEqual(found[0][1], 512 * 1024)
        self.assertLess(found[0][1], 1024 * 1024)

    def test_another_users_entry_is_not_listed(self) -> None:
        self.put("theirs/a", 64)
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assertEqual(scratchspace.largest(self.dir), ([], ""))

    def test_a_listing_cut_short_says_so(self) -> None:
        self.put("large/deep/a", 64)
        self.assertEqual(scratchspace.largest(self.dir, seconds=0), ([], "read for 0s only"))
        with mock.patch.object(scratchspace, "largest", return_value=([("/t/x", 3 << 30)], "read for 10s only")):
            text = scratchspace.refusal(OSError(errno.ENOSPC, "No space left on device"), "/t")
        self.assertIn("(incomplete: read for 10s only): 3.0 GiB /t/x.", text)

    def test_the_refusal_names_the_quota_and_quotes_the_largest(self) -> None:
        self.put("run a/x", 64)
        text = scratchspace.refusal(OSError(errno.EDQUOT, "Disk quota exceeded"), self.dir)
        self.assertIn(f"{self.dir} is full (EDQUOT: Disk quota exceeded): this user's disk quota there is used up", text)
        self.assertRegex(text, r"largest directories and files there: \d+ KiB '[^']*/run a'\.")
        self.assertIn("TMPDIR", text)

    def test_any_other_error_is_its_own_text_with_no_listing(self) -> None:
        self.put("a/x", 64)
        text = scratchspace.refusal(OSError(errno.EACCES, "Permission denied"), self.dir)
        self.assertEqual(text, f"{self.dir} cannot be written (EACCES: Permission denied)")


if __name__ == "__main__":
    unittest.main()

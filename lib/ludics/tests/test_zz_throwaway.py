"""Throwaway for ludics#2255: a unit module that passes in its unit shard and fails under the trace."""

import unittest

import ludics

from ludics.shellquote import shell_quote


class Gap(unittest.TestCase):
    def test_the_package_defines_no_function(self) -> None:
        self.assertFalse(hasattr(ludics, "_suite_trace"), "passes in the unit shards, and fails under the trace")

    def test_quotes(self) -> None:
        self.assertEqual(shell_quote("a"), "a")


if __name__ == "__main__":
    unittest.main()

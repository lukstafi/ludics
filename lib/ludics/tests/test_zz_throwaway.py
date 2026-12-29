"""Throwaway for ludics#2255: a unit module that no line of the suite map lists, though it calls what it imports."""

import unittest

from ludics.shellquote import shell_quote


class Gap(unittest.TestCase):
    def test_quotes(self) -> None:
        self.assertEqual(shell_quote("a"), "a")


if __name__ == "__main__":
    unittest.main()

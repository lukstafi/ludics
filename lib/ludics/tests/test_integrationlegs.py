"""The grammar of ``.github/integration-legs`` (ludics#964), and this repository's own file."""

import unittest
from pathlib import Path

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import integrationlegs, localci
from ludics.fleetworker import registry

ROOT = Path(__file__).resolve().parents[3]
HEAD = "workflow .github/workflows/ci.yml\n"


class Grammar(unittest.TestCase):
    def test_a_declaration(self) -> None:
        legs = integrationlegs.parse(f"# why\n\n{HEAD}leg linux run all\n  leg mac-os   scripts/x --y=1\n")
        self.assertEqual(legs, integrationlegs.Legs(".github/workflows/ci.yml",
                                                    {"linux": ["run", "all"], "mac-os": ["scripts/x", "--y=1"]}))

    def test_anything_else_is_refused_whole(self) -> None:
        for text, why in (
            ("", "names no workflow"),
            (HEAD, "names no leg"),
            ("leg linux run\n", "names no workflow"),
            (HEAD + HEAD + "leg linux run\n", "line 2"),
            ("workflow ci.yml\nleg linux run\n", "line 1"),
            ("workflow .github/workflows/../ci.yml\nleg linux run\n", "line 1"),
            (HEAD + "leg linux\n", "line 2"),
            (HEAD + "leg Linux run\n", "line 2"),
            (HEAD + "leg linux run\nleg linux other\n", "line 3"),
            # One command under two names: the check of a leg's command could not tell them apart.
            (HEAD + "leg linux run\nleg macos run\n", "line 3"),
            (HEAD + "leg linux run 'a b'\n", "line 2"),
            (HEAD + "leg linux run $X\n", "line 2"),
            (HEAD + "legs linux run\n", "line 2"),
        ):
            with self.subTest(text):
                read = integrationlegs.parse(text)
                self.assertIsInstance(read, str)
                self.assertIn(why, str(read))

    def test_the_registrys_copy_of_the_name(self) -> None:
        self.assertEqual(registry.LEG_NAME.pattern, integrationlegs.NAME.pattern)

    def test_this_repositorys_legs_run_every_platform_of_the_runner(self) -> None:
        legs = integrationlegs.parse((ROOT / integrationlegs.PATH).read_text(encoding="utf-8"))
        assert isinstance(legs, integrationlegs.Legs)
        self.assertEqual(legs.workflow, localci.WORKFLOWS["ubuntu"])
        self.assertEqual({leg: words[-4:] for leg, words in legs.commands.items()},
                         {"linux": ["-m", "ludics.localci", "--platform", "ubuntu"],
                          "macos": ["-m", "ludics.localci", "--platform", "macos"]})
        self.assertEqual(legs.commands["macos"][0], "scripts/run-bash32.sh")


if __name__ == "__main__":
    unittest.main()

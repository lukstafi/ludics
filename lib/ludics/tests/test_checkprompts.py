"""Unit tests for ludics.checkprompts: the readers whose edge cases the review rounds were about.

The conformance suite is test_checkprompts_cli.py, which drives the command line over scratch
trees; these pin the readers one at a time, where a regression names the function that moved.
"""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.checkprompts import __main__ as entry
from ludics.checkprompts.bytes_view import awk_records, lat, records, u
from ludics.checkprompts.cleanup import invocation_options, lex
from ludics.checkprompts.frontmatter import Refused, Resolved, frontmatter, value_of, well_formed_bytes
from ludics.checkprompts.links import heading_slugs, md_links, render_spans, resolve, slug, split_links
from ludics.checkprompts.registers import fixture_command, indexed, platforms_of
from ludics.checkprompts import brieftemplate, ceilings, links, sectionrefs, suitemap
from ludics.checkprompts.roster import roster_of, stated_boxes
from ludics.checkprompts.slots import (
    BadPair,
    Count,
    DigitMention,
    NoCount,
    WordMention,
    as_number,
    awk_assigned,
    code_of,
    numerals_before,
    slot_default,
    slot_mentions,
    unquote,
    word_end,
)
from ludics.checkprompts.tree import Report, Tree
from ludics.prreview import drift, mergebuild


class BytesViewTest(unittest.TestCase):
    def test_round_trip_keeps_bytes(self) -> None:
        self.assertEqual(u(lat("café \udcff")), "café \udcff")
        self.assertEqual(len(lat("é")), 2)  # two bytes, two characters

    def test_records_are_awks(self) -> None:
        self.assertEqual(records(""), [])
        self.assertEqual(records("a\n\n"), ["a", ""])
        self.assertEqual(records("a\nb"), ["a", "b"])

    def test_awk_records_stop_at_a_nul(self) -> None:
        self.assertEqual(awk_records("ab\0cd\ngh\0\nij"), ["ab", "gh", "ij"])


class ValueGrammarTest(unittest.TestCase):
    def test_resolved(self) -> None:
        cases = {
            '"Quoted, with a # inside." # note': "Quoted, with a # inside.",
            "'It''s quoted, with: a colon'": "It's quoted, with: a colon",
            '"a \\"q\\" and \\\\"': 'a "q" and \\',
            "Text - with - dashes # trailing": "Text - with - dashes",
            "Runs checks:quickly": "Runs checks:quickly",
            "null": "",
            "~": "",
            "# only a comment": "",
            '""': "",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(value_of(raw), Resolved(want))

    def test_refused(self) -> None:
        cases = {
            '"bad \\q"': "may escape only",
            "'open": "single-quoted value must close",
            "[a, b]": "indicator '['",
            "- item": "starts with '- '",
            "Runs: x": "contains ': '",
            "Ends:": "contains ': '",
            "42": "'42' does not start with a letter",
            "Yes": "'Yes' is a boolean or null",
        }
        for raw, reason in cases.items():
            with self.subTest(raw=raw):
                match value_of(raw):
                    case Refused(got):
                        self.assertIn(reason, got)
                    case other:
                        self.fail(f"{raw!r} was accepted as {other}")

    def test_frontmatter_shape(self) -> None:
        self.assertIsNone(frontmatter("---\r\nname: a\r\n---\r\n"))
        self.assertIsNone(frontmatter("---"))
        self.assertIsNone(frontmatter("---\nname: a\n"))
        self.assertEqual(frontmatter("---\nname: a\n\n\n---\nbody"), ["name: a"])
        self.assertEqual(frontmatter("---\n---\n"), [""])

    def test_bytes(self) -> None:
        self.assertTrue(well_formed_bytes(b"---\nname: a\n---\nbody \xe2\x80\xa8 here\n"))
        self.assertFalse(well_formed_bytes(b"---\nname: a\xe2\x80\xa8\n---\n"))
        self.assertFalse(well_formed_bytes(b"---\nname: \xc2\x85\n---\n"))
        self.assertFalse(well_formed_bytes(b"a\0b"))
        self.assertFalse(well_formed_bytes(b"\xff"))


class RegistersTest(unittest.TestCase):
    def test_indexed(self) -> None:
        self.assertTrue(indexed(["| `beta` | x |"], "beta"))
        self.assertTrue(indexed(["`beta` | pipeless"], "beta"))
        self.assertFalse(indexed(["| `betas` | x |"], "beta"))
        self.assertFalse(indexed(["| `v1x2` | x |"], "v1.2"))
        self.assertFalse(indexed(["The `beta` skill."], "beta"))

    def test_fixture_command(self) -> None:
        readme = ["intro", "a/test-x.sh", "## Tests", "python3 a/test-y.py", "./a/test-z.sh", "scripts/py a/test-w.py",
                  "## Next"]
        self.assertFalse(fixture_command(readme, "a/test-x.sh"))
        self.assertTrue(fixture_command(readme, "a/test-y.py"))
        self.assertTrue(fixture_command(readme, "a/test-z.sh"))
        self.assertTrue(fixture_command(readme, "a/test-w.py"))
        workflow = [
            "jobs:",
            "  git-bash:",
            "    runs-on: windows-latest",
            "      - run: s/test-a.sh || exit 1",
            "  other:",
            "    runs-on: windows-latest",
            "      - run: s/test-b.sh",
        ]
        self.assertTrue(fixture_command(workflow, "s/test-a.sh", "git-bash"))
        self.assertFalse(fixture_command(workflow, "s/test-b.sh", "git-bash"))
        self.assertTrue(fixture_command(workflow, "s/test-b.sh", "windows"))

    def test_platforms_of(self) -> None:
        both = ("ubuntu", "macos")
        self.assertEqual(platforms_of("ship-pr/scripts/test-pr-review-lib.sh"), (*both, "git-bash"))
        self.assertEqual(platforms_of("issue-wave/scripts/test-cache-misses.py"), (*both, "git-bash"))
        self.assertEqual(platforms_of("issue-wave/scripts/test-fleet-execution.py"), both)
        self.assertEqual(platforms_of("ship-pr/scripts/test-pr-review-hostile.py"), ("ubuntu",))


class ShellWordsTest(unittest.TestCase):
    def test_word_end(self) -> None:
        line = 'X="a b" c'
        self.assertEqual(word_end(line, 2), 7)  # through the closing quote
        self.assertEqual(word_end("X=a\\ b c", 2), 6)  # an escaped blank is in the word
        self.assertEqual(word_end("X=don't stop", 2), 7)  # an unclosed quote was not quoting

    def test_code_of_keeps_length_and_heredoc_words(self) -> None:
        for line in ["a 'b' # c", "cat <<'EOF' x", 'x "<<Y"', "a\\b"]:
            self.assertEqual(len(code_of(line)), len(line))
        # A trailing backslash blanks the character after it too, as the shell checker's did.
        self.assertEqual(code_of("ab\\"), "ab  ")
        self.assertIn("<<'EOF'", code_of("cat <<'EOF' x"))
        self.assertNotIn("<<", code_of('x "<<Y"'))

    def test_unquote(self) -> None:
        self.assertEqual(unquote("\"a b\"'c'\\ d"), "a bc d")


class SlotsTest(unittest.TestCase):
    def test_default(self) -> None:
        cases: dict[str, Count | BadPair | NoCount] = {
            'SLOTS="${X-$(f || echo mac-studio=6)}"\n': Count("6"),
            "SLOTS=mac-studio=6\nSLOTS=mac-studio=7\n": Count("7"),
            "SLOTS=mac-studio=6\nSLOTS=mac-studio=7 true\n": Count("6"),
            "SLOTS=mac-studio=6\ncat <<A <<B\nx\nA\nSLOTS=mac-studio=7\nB\n": Count("6"),
            "SLOTS=mac-studio=6\nf() {\nSLOTS=mac-studio=7\n}\n": Count("6"),
            "SLOTS=mac-studio=6\nread -r x <<<\"$S\"\nSLOTS=mac-studio=7\n": Count("7"),
            'SLOTS="a=oops mac-studio=6"\n': BadPair("a=oops"),
            'SLOTS="mac-studio=oops mac-studio=6"\n': BadPair("mac-studio=oops"),
            'SLOTS="${X-}" # old mac-studio=6\n': NoCount(),
            "SLOTS=not_mac-studio=6\n": NoCount(),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(slot_default(text), want)

    def test_numerals(self) -> None:
        def before(text: str) -> str:
            return numerals_before(text, len(text) + 1)

        self.assertEqual(before(" (twenty six"), "twenty six")
        self.assertEqual(before(" one hundred and six"), "one hundred and six")
        self.assertEqual(before(" a slot and six"), "six")
        self.assertEqual(before(" have one. six"), "six")
        self.assertEqual(before(" is done"), "")

    def test_mentions(self) -> None:
        text = (
            "Run X_SLOTS=\"t=2 mac-studio=2\" now; mac-studio=7 is not it.\n"
            "(six on\nmac-studio) and [MAC-STUDIO=06]\n"
        )
        self.assertEqual(
            slot_mentions(text),
            [
                DigitMention("7", "mac-studio=7"),
                DigitMention("06", "MAC-STUDIO=06"),
                WordMention("six"),
            ],
        )
        # A comment shaped like an assignment is prose, and held.
        self.assertEqual(slot_mentions("# was: SLOTS=mac-studio=3\n"), [DigitMention("3", "mac-studio=3")])
        # preflight's SLOTS line annotates a count in parentheses: the count is what precedes them.
        self.assertEqual(slot_mentions("SLOTS mac-studio=6(lane=5) x\n"), [DigitMention("6", "mac-studio=6")])


    def test_as_number_is_bash_arithmetic(self) -> None:
        self.assertEqual(as_number("006"), "6")
        self.assertEqual(as_number("18446744073709551622"), "6")
        self.assertEqual(as_number("18446744073709551616"), "0")
        self.assertEqual(as_number("9223372036854775808"), "-9223372036854775808")
        self.assertEqual(as_number("99999999999999999999999"), "200376420520689663")
        self.assertEqual(as_number("6oops"), "6oops")

    def test_awk_assigned_is_escape_processed(self) -> None:
        self.assertEqual(awk_assigned("/a/b/"), "/a/b/")
        self.assertEqual(awk_assigned("a\\qb\\101\\\\c\\\"d\\/e"), 'aqbA\\c"d/e')
        self.assertEqual(awk_assigned("[\\n][\\t][\\777][\\89]"), "[\n][\t][\xff][I]")
        self.assertEqual(awk_assigned("a\\0b"), "a")
        self.assertEqual(awk_assigned("a\\"), "a\\")
        self.assertIsNone(awk_assigned("a\nb"))


class RosterTest(unittest.TestCase):
    def test_the_roster_line(self) -> None:
        cases: dict[str, list[str] | None] = {
            'DEFAULT_BOXES = "a b  c"\n': ["a", "b", "c"],
            'x = 1\nDEFAULT_BOXES = "a b" \n': ["a", "b"],
            'DEFAULT_BOXES = "a"\nDEFAULT_BOXES = "b"\n': None,  # two: which one is ambiguous
            '    DEFAULT_BOXES = "a"\n': None,  # not top level
            '# DEFAULT_BOXES = "a"\n': None,
            'DEFAULT_BOXES = "a \\"b"\n': None,  # not a plain literal
            'DEFAULT_BOXES = " "\n': None,
            'DEFAULT_BOXES="a"\n': None,  # the shell spelling is not this file's
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(roster_of(text), want)

    def test_the_sentence(self) -> None:
        cases: dict[str, list[str] | str] = {
            " `a`, `b` (C, `c1`), and `d`. Then `e`.": ["a", "b", "d"],
            " `a`,\n  `b` and\n  `d` wrapped. `e`": ["a", "b", "d"],
            " `a` (one. two) `b`.\n`e`": ["a", "b"],  # a period in parentheses ends nothing
            " `a` and `b.c` here": ["a", "b.c"],  # nor one in a code span, nor one not before a blank
            " `a`, `b`\n\n`e`.": ["a", "b"],  # a blank line ends it
            " `a`, `b`\n \t\n`e`.": ["a", "b"],
            " `a`.": ["a"],
            " `a`, `b": "a code span that never closes",
            " `a`, `b\n\n` x": "a code span that never closes",
            " `a` (and `b`": "a '(' that never closes",
            " `a`) `b`.": "a ')' with no '(' before it",
            " nothing here.": [],
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(stated_boxes(text, 0), want)


class CleanupTest(unittest.TestCase):
    def test_lex(self) -> None:
        lexed = lex('h.sh a "b; c" --x 2>&1 --y; gh --z')
        self.assertEqual(lexed.words, ["h.sh", "a", "b; c", "--x", "2", "--y"])
        self.assertTrue(lexed.term)
        self.assertEqual(lexed.rest, " gh --z")
        self.assertTrue(lex("h.sh --a \\").cont)

    def test_invocations(self) -> None:
        prompt = "\n".join(
            [
                "Prose post-merge-cleanup.sh --nope",
                "````bash",
                "```",
                "~/x/post-merge-cleanup.sh a --base --weird --flag \\",
                "  --cont # --commented",
                "gh pr view --json x; (post-merge-cleanup.sh --second)",
                "test-post-merge-cleanup.sh --list",
                "````",
                "post-merge-cleanup.sh --outside",
            ]
        )
        self.assertEqual(
            invocation_options(prompt, "--base "), ["--base", "--flag", "--cont", "--second"]
        )


class LinksTest(unittest.TestCase):
    def test_resolve(self) -> None:
        self.assertEqual(resolve("a/references", "../SKILL.md"), "a/SKILL.md")
        self.assertEqual(resolve("a", "../../x.md"), "../x.md")
        self.assertEqual(resolve(".", "./x.md"), "x.md")

    def test_md_links(self) -> None:
        text = (
            "Token ]( prose [g](gone.md).) [t](x.md \"T\") [n](a_(b).md#h) \\[e](e.md)"
            " [u](https://x/y.md) [p](my%20n.md)\n"
        )
        got = [(link.target, link.resolved, link.anchor) for link in md_links("s/S.md", "s", text)]
        self.assertEqual(got, [("gone.md", "s/gone.md", ""), ("a_(b).md#h", "s/a_(b).md", "h")])

    def test_split_links(self) -> None:
        cases: dict[str, tuple[str, list[int]]] = {
            "a label": ("See [the\nnotes](n.md).\n", [2]),
            "a label over three lines": ("[the\nlong\nnotes](n.md)\n", [3]),
            "a label whose first line carries a whole link": ("[a](a.md) and [b\nc](c.md)\n", [2]),
            "a second label, after a whole link": ("[a\nb](b.md) [c](c.md) [d\ne](e.md)\n", [2, 3]),
            "a label with a bracket pair inside": ("[the [x]\n[y] notes](n.md)\n", [2]),
            "a target on the next line": ("See [notes](\nn.md).\n", [1]),
            "a title on the next line": ('See [notes](n.md\n"T").\n', [1]),
            "a target that is never read": ("[the\nsite](https://x/) [the\npart](#p)\n", [2, 3]),
            "whole links": ("[a](a.md)\n[b](b_(c).md) [![i](i.png)](c.md)\n", []),
            "a paren inside a title": ('[a](a.md "Use ( here")\n', []),
            "an escaped paren in a destination": ("[a](a\\(b.md)\n", []),
            "an angle-bracket destination holding a paren": ("[a](<a(b.md>)\n", []),
            "...and one before a title that is a paren": ('[a](<a.md> "(")\n', []),
            "...holding a closing paren, then split": ("[a](<a)b.md>\n)\n", [1]),
            "...holding a blank, then split": ("[a](<my notes.md>\n)\n", [1]),
            "...holding an escaped angle bracket, then split": ("[a](<a\\>) b.md>\n)\n", [1]),
            "a label the blank line ended": ("An open [bracket\n \nand ](prose).\n", []),
            "a pair closed above": ("A [pair]\nand ](prose).\n", []),
            "an escaped opener": ("An \\[escaped\nopener](n.md)\n", []),
            "an escaped closer": ("An [escaped\ncloser\\](n.md)\n", []),
            "a reference-style link": ("[the\nnotes][n]\n", []),
        }
        for label, (text, want) in cases.items():
            with self.subTest(label):
                self.assertEqual(split_links(text), want)

    def test_slug(self) -> None:
        cases: dict[str, str | None] = {
            "Supervision, recovery and evidence": "supervision-recovery-and-evidence",
            lat("Close — out"): "close--out",
            "` padded `": "padded",
            "` foo`": "-foo",
            "`_lit_` and ` padded `": "_lit_-and-padded",
            "FLEET_BOX_CORRECTNESS_SLOTS": "fleet_box_correctness_slots",
            "Foo\tBar": "foobar",
            "Use <Type": "use-type",
            "Rock &bogus; Roll": "rock-bogus-roll",
            "Token ](literal)": "token-literal",
            "_Foo_": None,
            "[Foo](https://x)": None,
            "<em>Foo</em>": None,
            "A &amp; B": None,
            "\\`_foo_\\`": None,
            lat("Café"): None,
        }
        for heading, want in cases.items():
            with self.subTest(heading=heading):
                self.assertEqual(slug(heading), want)

    def test_render_spans_is_one_walk(self) -> None:
        self.assertEqual(render_spans("`\\`_foo_`"), ("\\_foo_`", "._foo_`"))

    def test_heading_numbering(self) -> None:
        text = "## Notes\n## Notes-1\n## Notes\n## !!!\n## !!!\n> ## Quoted\n    > ## Code\n#tag\n####### seven\n"
        slugs = heading_slugs("\xef\xbb\xbf# Marked\r\n" + text)
        self.assertEqual(slugs.anchors, {"marked", "notes", "notes-1", "notes-2", "-1", "quoted"})
        self.assertFalse(slugs.unspelled)
        self.assertTrue(heading_slugs("## [F](x)\n## F\n").unspelled)


class SectionRefsTest(unittest.TestCase):
    """ludics#1488: the two shapes of a named-section reference, and what each name is held to."""

    def names(self, text: str, *, py: bool = False) -> list[tuple[str, str]]:
        gram = sectionrefs.PYTHON if py else sectionrefs.MARKDOWN
        refs, bad = sectionrefs.references(text, gram, "issue-wave/references/x.md")
        self.assertEqual([(b.at, b.name) for b in bad], [])
        return [(r.name, r.target.rsplit("/", 1)[-1]) for r in refs]

    def test_the_forward_shapes(self) -> None:
        cases = {
            "SKILL.md's *Base gate*.": [("Base gate", "SKILL.md")],
            "(SKILL.md, *Wave\n  mode*)": [("Wave mode", "SKILL.md")],
            "SKILL.md: *The brief*": [("The brief", "SKILL.md")],
            "SKILL.md *Open*": [("Open", "SKILL.md")],
            "(SKILL.md, Supervise: *A returned turn*)": [("Supervise", "SKILL.md"), ("A returned turn", "SKILL.md")],
            "SKILL.md's (*Vocabulary*, *Launch*)": [("Vocabulary", "SKILL.md"), ("Launch", "SKILL.md")],
            "SKILL.md's *Supervise* (*Roll-forward*)": [("Supervise", "SKILL.md"), ("Roll-forward", "SKILL.md")],
            "integration-loop.md, *On a red* and *The GPU loop*": [("On a red", "integration-loop.md"), ("The GPU loop", "integration-loop.md")],
            "[integration-loop.md](integration-loop.md#x)'s *On a\nred*": [("On a red", "integration-loop.md")],
            "``issue-wave/SKILL.md`` (*Codex model choice*)": [("Codex model choice", "SKILL.md")],
            "issue-wave's references/integration-loop.md, *Gone.*": [("Gone", "integration-loop.md")],
            "[SKILL.md](../SKILL.md#supervise), *Launch*": [("Launch", "SKILL.md")],
            "(Supervise: *Verify externally*)": [("Supervise", "SKILL.md"), ("Verify externally", "SKILL.md")],
            "SKILL.md's (Supervise: *Stay alive*)": [("Supervise", "SKILL.md"), ("Stay alive", "SKILL.md")],
            # Overlapping shapes: the file written right before a span, else the one right after it.
            "SKILL.md's *Base gate* and *On a red* (references/integration-loop.md)":
                [("Base gate", "SKILL.md"), ("On a red", "integration-loop.md")],
            "SKILL.md's *Base gate* (integration-loop.md)": [("Base gate", "SKILL.md")],
            "integration-loop.md (Supervise: *Base gate*)":
                [("Supervise", "integration-loop.md"), ("Base gate", "integration-loop.md")],
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.names(text), want)

    def test_the_reverse_shape(self) -> None:
        self.assertEqual(self.names("the *On a red* (references/integration-loop.md), then"), [("On a red", "integration-loop.md")])
        self.assertEqual(self.names("*Launch* (issue-wave's SKILL.md)"), [("Launch", "SKILL.md")])

    def test_a_python_comment_carries_a_reference_across_lines(self) -> None:
        text = "# the trigger (issue-wave SKILL.md,\n# *Converge long\n#   reviews*; x)\n"
        self.assertEqual(self.names(text, py=True), [("Converge long reviews", "SKILL.md")])

    def test_what_is_not_read(self) -> None:
        for text in (
            "ship-pr/SKILL.md, *Open*",
            "[x](../SKILL.md) *Open*",
            "SKILL.md's pairing rule, *Planning mode*",
            "SKILL.md's _Launch_",
            "SKILL.md's **Launch**",
            "*Inputs* in `issue-wave/SKILL.md`",
            "SKILL.md's: a worker *requests*",
            "integration-loop.md's\n\n*Paragraph after*",
            "[SKILL.md](../../ship-pr/SKILL.md)'s *After it lands*",
            "[integration-loop.md](other.md), *Elsewhere*",
            "(OCANNL: *Windows verification placement*)",
            "Supervise: *No opening parenthesis*",
            "(Launch: *Base gate*)",
            "[SKILL.md](../../ship-pr/SKILL.md)'s (Supervise: *After it lands*)",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.names(text), [])

    def test_a_span_that_cannot_be_read_is_refused(self) -> None:
        for text, why in (
            ("SKILL.md's *Base gate and more", "never closes"),
            ("SKILL.md's *Base\n\ngate*", "never closes"),
            ("SKILL.md's *Base gate**", "closed by a ** run"),
            ("SKILL.md's (Supervise: *Gone", "never closes"),
        ):
            with self.subTest(text=text):
                _refs, bad = sectionrefs.references(text, sectionrefs.MARKDOWN)
                self.assertEqual([b.target for b in bad], [sectionrefs.SKILL])
                self.assertIn(why, bad[0].name)

    def test_sections(self) -> None:
        text = (
            "# Top\n\n## Wave mode: regular or sprint\n\n### Converge long reviews.\n\nText **mid**.\n"
            "#### Trailing blanks   \n"
            "```\n## Fenced heading\n```\n"
        )
        self.assertEqual(
            sectionrefs.sections(text), {"Top", "Wave mode: regular or sprint", "Converge long reviews", "Trailing blanks"}
        )
        # Headings alone (#1525): a bold lead of any form, well-formed or broken, opens no section.
        for line in (
            "- **Converge long reviews.** A bullet lead.",
            "**Paragraph lead.** x",
            "1. **Numbered** y",
            "**Coordinator**: x",
            "- **End of line**",
            "- **Converge long reviews. ** A blank before the closing pair.",
            "- **Converge long reviews.**An automated reviewer: a closing pair run into a word.",
        ):
            with self.subTest(line=line):
                self.assertEqual(sectionrefs.sections("# Top\n\n" + line + "\n"), {"Top"})
        # The negative control: a citation of a bold lead that is not a heading is refused, and the
        # same text as a heading resolves.
        lead = "# Top\n\n- **Converge long reviews.** An automated reviewer keeps finding.\n"
        self.assertFalse(sectionrefs.names_a_section("Converge long reviews", sectionrefs.sections(lead)))
        heading = "# Top\n\n### Converge long reviews\n\nAn automated reviewer keeps finding.\n"
        self.assertTrue(sectionrefs.names_a_section("Converge long reviews", sectionrefs.sections(heading)))

    def test_names_a_section(self) -> None:
        known = {"Wave mode: regular or sprint", "Intervene through the transport", "Supervise"}
        for name, want in (("Wave mode", True), ("Intervene", True), ("Supervise", True), ("Supervis", False),
                           ("Wave mode: regular or sprint", True), ("Wave modes", False), ("Close out", False)):
            with self.subTest(name=name):
                self.assertEqual(sectionrefs.names_a_section(name, known), want)

    def test_the_check(self) -> None:
        root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-checkprompts."))
        self.addCleanup(shutil.rmtree, root)

        def write(rel: str, text: str) -> None:
            os.makedirs(os.path.join(root, os.path.dirname(rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write(text)

        def check() -> tuple[int, str]:
            report = Report(actions=False)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                sectionrefs.check_section_refs(report, Tree(root))
            return report.failed, out.getvalue()

        write("issue-wave/references/a.md", "See SKILL.md's *Base gate*.\n\nAnd *On a red* (integration-loop.md).\n")
        write("issue-wave/references/c.md", "An unclosed integration-loop.md, *span\n")
        write("lib/ludics/fleetworker/b.py", '"""Per (SKILL.md, *Gone*)."""\n')
        self.assertEqual(check(), (0, ""))  # no target in the root: no obligation
        write("issue-wave/SKILL.md", "## Base gate\n")
        failed, out = check()
        self.assertEqual(failed, 1, out)  # c.md's unreadable span names the absent loop file: no obligation
        self.assertIn("FAIL: lib/ludics/fleetworker/b.py: line 1: names *Gone* of issue-wave/SKILL.md, which opens no heading there", out)
        write("issue-wave/SKILL.md", "## Base gate\n\n- **Gone, for good.** x\n")
        failed, out = check()
        self.assertEqual(failed, 1, out)  # a bold lead is no section (#1525): *Gone* is still refused
        self.assertIn("FAIL: lib/ludics/fleetworker/b.py: line 1: names *Gone* of issue-wave/SKILL.md, which opens no heading there", out)
        write("issue-wave/SKILL.md", "## Base gate\n\n### Gone, for good\n\nx\n")
        write("issue-wave/references/integration-loop.md", "### On a red at the tip\n")
        failed, out = check()
        self.assertEqual(failed, 1, out)  # ...and with the loop file present, it is refused
        self.assertIn("FAIL: issue-wave/references/c.md: line 1: a named-section reference cannot be read:"
                      " an italic span that never closes in its paragraph", out)
        write("issue-wave/references/c.md", "")
        self.assertEqual(check(), (0, "ok: the 3 named-section references to issue-wave/SKILL.md and"
                                      " issue-wave/references/integration-loop.md name their headings\n"))
        write("issue-wave/references/integration-loop.md", "### On a regression\n")
        write("issue-wave/references/.dotted.md", "x\n(integration-loop.md, *On a red*)\n")
        failed, out = check()
        self.assertEqual(failed, 2, out)
        self.assertIn("FAIL: issue-wave/references/a.md: line 3: names *On a red* of issue-wave/references/integration-loop.md", out)
        self.assertIn("FAIL: issue-wave/references/.dotted.md: line 2: names *On a red*", out)
        # A file that exists but cannot be read is refused, never read as empty.
        for rel in ("issue-wave/references/a.md", "issue-wave/references/integration-loop.md"):
            path = os.path.join(root, rel)
            os.chmod(path, 0)
            try:
                if os.access(path, os.R_OK):
                    self.skipTest("this user reads a mode-0 file")
                failed, out = check()
                self.assertIn(f"FAIL: {rel}: cannot be read", out)
                self.assertNotIn("ok:", out)
            finally:
                os.chmod(path, 0o644)


class MergeGuardTest(unittest.TestCase):
    def test_the_merge_guard_is_due_for_what_the_checker_judges(self) -> None:
        """Each file the checker names as one it judges, changed on one side, against the module that
        pins template sentences changed on the other: each head is green alone (ludics#2110)."""
        root = Path(__file__).resolve().parents[3]
        config = mergebuild.parse_config((root / mergebuild.CONFIG_FILE).read_text(encoding="utf-8"), "the config")
        assert isinstance(config, mergebuild.BuildConfig)
        self.assertEqual(config.guard, "scripts/check-prompts.sh")
        tree = Tree(str(root))
        templates = [p.relative_to(root).as_posix() for p in (root / brieftemplate.TEMPLATES).rglob("*.md")]
        judged = [*tree.files(*links.LINK_FILE_GLOBS), *templates, ceilings.CEILINGS, suitemap.README,
                  # Present or not: a PR that only adds one skips the shards that run this test.
                  brieftemplate.PROJECT_PART, brieftemplate.REVIEW_PROJECT_PART]
        self.assertLessEqual({"README.md", "routines/README.md", ".github/wave-brief.md",
                              "issue-wave/templates/shared/checkpoint.md"}, {*judged})
        pins = ["lib/ludics/checkprompts/brieftemplate.py", "lib/ludics/fleetworker/briefparts.py"]
        def due(mine: str, theirs: str) -> bool:
            return mergebuild.select_steps(drift.Drift(0, overlap=[], pr_paths=[mine], base_paths=[theirs]), config)[0].guard
        for path in [*judged, *pins]:
            with self.subTest(path):
                self.assertTrue(due(path, pins[0]))
                self.assertTrue(due(pins[0], path))
        self.assertFalse(due("scripts/wake-lab.sh", pins[0]))


class EntryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ludics-checkprompts."))

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def run_checker(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = entry.run(list(argv))
        return rc, out.getvalue()

    def test_a_well_formed_tree_passes_and_a_blank_in_a_name_is_one_directory(self) -> None:
        self.write("a b/SKILL.md", "---\nname: a b\ndescription: Spaced.\n---\n")
        self.write("README.md", "| `a b` | x |\n")
        self.write("routines/README.md", "")
        rc, out = self.run_checker(self.root)
        self.assertEqual(rc, 0, out)
        self.assertIn("ok: a b/SKILL.md: frontmatter names 'a b'", out)
        self.assertTrue(out.endswith("\ncheck-prompts: 3 passed, 0 failed\n"), out)

    def test_only_the_default_root_requires_a_register(self) -> None:
        self.write("alpha/SKILL.md", "---\nname: alpha\ndescription: A skill.\n---\n")
        self.write("README.md", "| `alpha` | x |\n")
        self.write("routines/README.md", "")
        with unittest.mock.patch.object(entry, "this_checkout", return_value=self.root):
            self.assertEqual(self.run_checker(self.root)[0], 0)
            rc, out = self.run_checker()
            self.assertEqual(rc, 1, out)
            self.assertIn("FAIL: scripts/prompt-word-ceilings.txt: missing word-ceiling register", out)
            self.write("scripts/prompt-word-ceilings.txt", "# alpha/SKILL.md\n12 alpha/SKILL.md\n\n")
            rc, out = self.run_checker()
            self.assertEqual(rc, 0, out)
            self.assertIn("within its word ceiling in scripts/prompt-word-ceilings.txt", out)
            self.assertEqual(self.run_checker("--ceilings"), self.run_checker("--ceilings", self.root))

    def test_brieftemplate_imports_lazily_only_when_waveprep_exists(self) -> None:
        self.write("alpha/SKILL.md", "---\nname: alpha\ndescription: A skill.\n---\n")
        self.write("README.md", "| `alpha` | x |\n")
        self.write("routines/README.md", "")
        lib_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        probe = (
            "import json, sys; "
            "from ludics.checkprompts import __main__ as m; "
            "rc = m.run([sys.argv[1]]); "
            "loaded = sorted(k for k in sys.modules if k == 'ludics.checkprompts.brieftemplate' or k.startswith('ludics.fleetworker')); "
            "print('LOADED=' + json.dumps({'rc': rc, 'loaded': loaded}))"
        )
        env = {**os.environ, "PYTHONPATH": lib_dir}
        without_prep = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-P", "-c", probe, self.root],
            capture_output=True, text=True, env=env, check=True,
        )
        self.assertIn('LOADED={"rc": 0, "loaded": []}', without_prep.stdout)

        # Adding waveprep.py activates brieftemplate and reports missing templates/.
        self.write("lib/ludics/fleetworker/waveprep.py", "")
        with_prep = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-P", "-c", probe, self.root],
            capture_output=True, text=True, env=env, check=True,
        )
        self.assertIn("issue-wave/templates/ is missing", with_prep.stdout)
        self.assertIn('"rc": 1', with_prep.stdout)
        # The wave itself stays unloaded: the check reads the leaf module alone (#1625).
        self.assertIn('"loaded": ["ludics.checkprompts.brieftemplate", "ludics.fleetworker", "ludics.fleetworker.briefparts"]',
                      with_prep.stdout)


if __name__ == "__main__":
    unittest.main()

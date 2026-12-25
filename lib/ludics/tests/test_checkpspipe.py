"""Unit tests for ``ludics.checkpspipe`` (ludics#926): each admission of the allowlist beside the
negative control that the same pipe without it is refused."""

import io
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.checkpspipe import __main__ as entry
from ludics.checkpspipe.scanner import (FileResult, Finding, Unreadable, awk_stops_outside_end, scan_shell,
                                        heredoc_lines, word_context)
from ludics.trackedfiles import git_env


def shell(text: str) -> FileResult:
    return scan_shell("x.sh", textwrap.dedent(text))


def where(result: FileResult) -> list[tuple[int, int]]:
    return [(f.line, f.col) for f in result.findings]


class AwkProgram(unittest.TestCase):
    def test_exit_in_end_is_not_a_stop_and_its_controls_are(self) -> None:
        for prog, stops in (
            ("END { exit !f }", []),
            ("$1 == g { f = 1 } END { exit !f }", []),
            ("END{if (x) { exit 1 } }", []),
            ("{ print; exit }", [9]),
            ("BEGIN { exit }", [8]),
            ("$1 == g { exit }", [10]),
            ("function f() { exit } END { f() }", [15]),
            ("ENDFILE { exit }", [10]),
            ("{ nextfile } END { exit }", [2]),
            ("x END { exit }", [8]),  # END not alone at depth 0: no END block
            ("END\n{ exit }", [6]),  # awk's END needs its brace on its line
            ("END { } { exit }", [10]),
        ):
            with self.subTest(prog=prog):
                self.assertEqual(awk_stops_outside_end(prog), stops)

    def test_strings_comments_and_regexes_hide_their_text(self) -> None:
        for prog, stops in (
            ('{ print "exit {" }', []),
            ("{ print } # exit\nEND { }", []),
            ("$2 !~ /^Z/ { f = 1 }", []),
            ("{ n = split(l, a, /[)] /) }", []),
            ("$0 ~ /{/ { x = 1 }", []),
            ("$0 ~ /[/]exit/ { x = 1 }", []),
            ("exit_code = 1; { my_exit = 2 }", []),
            ("{ x = a / b; y = c / d } END { exit }", []),
            # A brace inside END's regex neither closes END early nor keeps it open past its own }.
            ("$0 ~ x { x = 1 } END { a ~ /}/ } { exit }", [35]),
            ("END { a ~ /{/ } { exit }", [18]),
        ):
            with self.subTest(prog=prog):
                self.assertEqual(awk_stops_outside_end(prog), stops)

    def test_unbalanced_or_unclosed_programs_are_unreadable(self) -> None:
        for prog in ("{ print", "}", '{ print "x }', "$0 ~ /x { print }", "END { a ~ {/ } { exit }"):
            with self.subTest(prog=prog), self.assertRaises(Unreadable):
                awk_stops_outside_end(prog)


class WordContext(unittest.TestCase):
    def test_comments_and_open_quotes_before_the_word(self) -> None:
        for prefix, want in (
            ("", (True, "")), ("x=$(", (True, "")), ("echo ", (True, "")), ("  -*) ", (True, "")),
            ("sh -c '", (True, "'")), ('ssh h "', (True, '"')), ("echo 'a # b ", (True, "'")),
            ('echo "$(', (True, "")), ('echo "$(a) ', (True, '"')), ("echo \\' ", (True, "")),
            ('*"-e ', (True, '"')), ("grep -e 'a' ", (True, "")), ("${#x} ", (True, "")),
            # Outside a heredoc an escaped \$( opens nothing (see heredoc_context below).
            ('echo "\\$(', (True, '"')), ("x=\\$(", (True, "")),
            # A trailing comment is not told from code (round 15): the word after it is read as code.
            ("x # see ", (True, "")), ("x;# ", (True, "")), ("#", (True, "")),
        ):
            with self.subTest(prefix=prefix):
                self.assertEqual(word_context(prefix), want)

    def test_heredoc_context(self) -> None:
        # In an expanding heredoc's body, \$( is a $( in the code the heredoc writes.
        self.assertEqual(word_context('echo "\\$(', heredoc=True), (True, ""))
        self.assertEqual(word_context('echo "\\$(', heredoc=False), (True, '"'))


class Sites(unittest.TestCase):
    def test_917s_instance_is_refused_and_its_fix_admitted(self) -> None:
        # #917's probe, written literal: its awk exiting at the match is refused, its fix admitted.
        bad = "probe_poll=$(ps -A -o ppid=,pgid=,comm= | awk '$1 == 1 && $3 ~ /(^|\\/)sleep$/ { print $2; exit }')\n"
        res = shell(bad)
        self.assertEqual(where(res), [(1, 14)])
        self.assertIn("awk's exit at 1:", res.findings[0].message)
        good = bad.replace("'$1 == 1", "'!found && $1 == 1").replace("exit }", "found = 1 }")
        self.assertEqual((where(shell(good)), shell(good).admitted), ([], 1))
        # As #917 wrote it, in an unquoted heredoc, both are refused: that shell expands the body.
        heredoc = "cat >f <<EOF\n" + good.replace("$", "\\$") + "EOF\n"
        self.assertIn("heredoc whose shell expands it", shell(heredoc).findings[0].message)
        self.assertEqual(where(shell("cat >f <<'EOF'\n" + good + "EOF\n")), [])

    def test_awk_exit_in_end_is_admitted_and_outside_refused(self) -> None:
        ok = "ps -A -o pgid=,stat= 2>/dev/null | awk -v g=1 '$1 == g && $2 !~ /^Z/ { f = 1 } END { exit !f }'\n"
        self.assertEqual((where(shell(ok)), shell(ok).admitted), ([], 1))
        bad = "ps -A -o pgid=,stat= 2>/dev/null | awk -v g=1 '$1 == g && $2 !~ /^Z/ { exit 0 }'\n"
        self.assertEqual(where(shell(bad)), [(1, 1)])

    def test_a_multiline_program_is_read_to_its_closing_quote(self) -> None:
        text = "x=$(ps -A | awk '{\n  print $1\n}\n$1 == 3 { exit }')\n"
        res = shell(text)
        self.assertEqual(where(res), [(1, 5)])
        self.assertIn("awk's exit at 4:11", res.findings[0].message)
        self.assertEqual(where(shell(text.replace("$1 == 3 { exit }", "END { exit }"))), [])

    def test_full_readers_are_admitted_and_early_stoppers_refused(self) -> None:
        for consumer, ok in (
            ("tr -d ' '", True), ("cut -d' ' -f1", True), ("wc -l", True), ("cat", True), ("uniq", True),
            ("sed 's/^ *//'", True), ("/usr/bin/awk '{ print }'", True), ("LC_ALL=C awk '{ print }'", True),
            ("head -1", False), ("grep -q x", False), ("sed q", False), ("sed '/x/Q'", False),
            ("sed \"s/$x//\"", False), ("while read -r l; do :; done", False), ("(cat)", False),
            ("awk -f prog.awk", False), ("awk \"$prog\"", False), ("awk -e '{ print }'", False),
            ("awk", False), ("awk '{ print }' | head -1", False), ("tr -d ' ' | grep -q x", False),
        ):
            with self.subTest(consumer=consumer):
                res = shell(f"v=$(ps -A | {consumer})\n")
                self.assertEqual((where(res) == [], res.admitted), (ok, 1 if ok else 0))

    def test_which_ps_words_are_sites(self) -> None:
        for text, sites in (
            ("ps -A >/dev/null\n", 0), ("x=$(ps -o stat= -p 1 >/dev/null 2>&1)\n", 0), (': "${x:-y}"; ps -A >/dev/null\n', 0), ("ps -A | tr -d x\n", 1), ("x=$(ps -o pid= -p 1 | tr -d ' ')\n", 1),
            ("/bin/ps -A | tr a b\n", 1), ("ps -A |\n  tr a b\n", 1),
            ("echo ps | tr a b\n", 1), ("ps2pdf x | tr a b\n", 0), ("$ps | tr a b\n", 0),
            ("# ps -A | head\n", 0), ("ps -A || head\n", 0), ("ps -A && head\n", 0), ("ps -A; head\n", 0),
            ("ps -A 2>&1 | tr a b\n", 1), ("x=`ps` | head\n", 0), ("x=$(ps -A); y | head\n", 0), ("ps -A # | head\n", 0),
        ):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual((res.admitted, res.findings), (sites, ()))
        # The same words before an early stop: sites are refused, the non-sites still pass.
        for text, refused in (
            ("ps -A | head\n", True), ("/bin/ps -A | head\n", True), ("ps -A |\n  head\n", True),
            ("ps -A \\\n  | head\n", True), ("ps -A \\\n  | tr a b\n", True), ("ps -A >f\n", True), ("ps -A 2>&1 | head\n", True), ("sh -c 'ps -A | head'\n", True),
            ("case $1 in -*) ps -A | head ;; esac\n", True),
            ("echo ps | head\n", True), ("echo x # ps -A | head\n", True), ("r=$(printf x # ps -A | head -1\n)\n", True), ("$ps | head\n", False), ("grep -e 'ps -o args' f\n", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(bool(shell(text).findings), refused)

    def test_quotes_inside_an_enclosing_quote(self) -> None:
        # A pipe inside the quote that opened before ps is refused (an sh -c string expands it
        # again); the quote still ends the pipe, so a quoted ps with no | inside it is no site.
        for text, admitted, refused in (
            ('ko "ps: awk\'s exit"\n', 0, 0), ('echo "ps -A \'x | tr a b"\n', 0, 1),
            ("echo 'ps -A \"x | tr a b'\n", 0, 1),
            ('sh -c "ps -A | awk \'{ print }\'"\n', 0, 1), ('sh -c "ps -A | awk \'{ exit }\'"\n', 0, 1),
            ("sh -c 'ps -A | awk \"{ print }\"'\n", 0, 1), ("sh -c 'ps -A | awk \"{ exit }\"'\n", 0, 1),
            # Refused for standing in a quote, wherever the quote ends: a site in prose pays an annotation.
            ("sh -c 'ps -o pid= -p 1' | tr a b\n", 0, 0),
        ):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual((res.admitted, len(res.findings)), (admitted, refused), res.findings)

    def test_local_review_shapes_each_beside_its_admitted_control(self) -> None:
        for text, ok in (
            # A quoted command word is the ps word; its quote does not close the pipe.
            ('"/bin/ps" -A | head -n 1\n', False), ('"/bin/ps" -A | tr a b\n', True),
            # A \-newline joins the words around it, so n=1 is one word and the program follows.
            ("ps -A | awk -v n=\\\n1 '{ exit }'\n", False), ("ps -A | awk -v n=\\\n1 '{ print }'\n", False),
            # A consumer whose fd 0 is not the pipe does not read it.
            ("ps -A | cat </dev/null\n", False), ("ps -A | cat 0<f\n", False),
            ("ps -A | cat 2>/dev/null >out\n", False),
            # A consumer that reads a file operand does not drain the pipe.
            ("ps -A | wc -l snap.txt\n", False), ("ps -A | wc -l -\n", True),
            ("ps -A | awk '1' snap.txt\n", False), ("ps -A | awk '{ print }' n=1 -\n", True),
            ("ps -A | cut -d ' ' -f 1 f\n", False), ("ps -A | cut -d ' ' -f 1\n", True),
            ("ps -A | uniq in\n", False), ("ps -A | uniq -f 1\n", True),
            ("ps -A | sed -f filter.sed\n", False), ("ps -A | sed -e 's/a/b/' f\n", False),
            ("ps -A | sed 's/a/b/' f\n", False), ("ps -A | sed -n -e 's/a/b/p'\n", True),
            # A POSIX class inside a bracket keeps its own ].
            ("ps -A | awk '/[[:alpha:]/]#/ { exit }'\n", False), ("ps -A | awk '/[[:alpha:]/]#/ { print }'\n", True),
            # An unquoted expansion among awk's words may split into the program.
            ("ps -A | awk -v $binding '{ print }'\n", False), ("ps -A | awk -v \"$binding\" '{ print }'\n", False),
            # In an unquoted heredoc the program's $ expands first; quoted or escaped, it does not.
            ("cat <<EOF\nps -A | awk '$rule'\nEOF\n", False), ("cat <<'EOF'\nps -A | awk '$rule'\nEOF\n", True),
            ("cat <<EOF\nx=\\$(ps -A | awk '\\$1 == 1 { f = 1 }')\nEOF\n", False),
            ("cat <<\\EOF\nps -A | awk '$rule'\nEOF\n", True), ("cat <<-EOF\n\tps -A | awk '`x`'\n\tEOF\n", False),
        ):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual((res.admitted, len(res.findings)), (1, 0) if ok else (0, 1), res.findings)

    def test_review_checkpoint_shapes_each_beside_its_end_control(self) -> None:
        for text, ok in (
            # A process substitution is one word: its ) does not end the pipe.
            ("ps -A 2> >(cat >&2) | awk '{exit}'\n", False), ("ps -A 2> >(cat >&2) | awk 'END {exit}'\n", False),
            # An escaped blank does not end a word, so the # after it opens no comment.
            (": a\\ #tag; ps -A | awk '{exit}'\n", False), (": a\\ #tag; ps -A | awk 'END {exit}'\n", True),
            # In a double-quoted string the outer shell expands the program's $ first.
            ("bash -o pipefail -c \"ps -A | awk '$rule'\"\n", False),
            ("bash -o pipefail -c \"ps -A | awk 'END {exit}'\"\n", False),
            ("bash -o pipefail -c \"ps -A | awk '\\$1 == 1 { f = 1 }'\"\n", False),
            # "$@" is as many words as there are arguments.
            ("ps -A | awk -F \"$@\" 'n=1'\n", False), ("ps -A | awk -F \"$sep\" 'END {exit}'\n", False),
            # A \-newline inside the program is removed before awk reads it.
            ("ps -A | awk '{ ex\\\nit }'\n", False), ("ps -A | awk 'END { ex\\\nit }'\n", False),
            ("cat <<EOF\nps -A | awk '{ ex\\\nit }'\nEOF\n", False),
            # A << in a comment opens no heredoc, so the real one after it is still read.
            (": # <<'OLD'\ncat <<EOF\nps -A | awk '$rule'\nEOF\n", False),
            # Since round 15 a << after a word-starting # is not established: every later site refused.
            (": # <<'OLD'\ncat <<'EOF'\nps -A | awk '$rule'\nEOF\n", False),
            # An awk with no rule but BEGIN never reads its input.
            ("ps -A | awk 'BEGIN { getline; print }'\n", False), ("ps -A | awk 'BEGIN { getline } END {exit}'\n", False),
            ("ps -A | awk '1'\n", True), ("ps -A | awk 'function f() { return 1 }\nBEGIN { f() }'\n", False),
            ("ps -A | awk 'function f()\n{ return 1 }'\n", False),
            ("ps -A | awk 'function f()\n{ return 1 }\n{ print f() }'\n", True),
            # ARGV, ARGC and a close of stdin point awk's input away from the pipe.
            ("ps -A | awk 'BEGIN { ARGV[1]=\"/dev/null\"; ARGC=2 } 1'\n", False),
            ("ps -A | awk '{ close(\"-\") }'\n", False), ("ps -A | awk '{ close(f) } END {exit}'\n", False),
            # gawk's @ syntax is not read.
            ("ps -A | gawk '@include \"stop.awk\"'\n", False), ("ps -A | gawk '!match($0, @/#/) {exit}'\n", False),
            ("ps -A | gawk '!match($0, /#/) { n++ } END {exit}'\n", True),
            # Readers' options are allowlisted, and every redirect that replaces fd 0 counts.
            ("ps -A | cat --help\n", False), ("ps -A | wc --files0-from=/dev/null\n", False),
            ("ps -A | tr --help\n", False), ("ps -A | wc -l\n", True), ("ps -A | tr -d ' '\n", True),
            ("ps -A | cat 3</dev/null 0>&3\n", False), ("ps -A | cat <&3\n", False), ("ps -A | cat 2>&1\n", True),
            ("ps -A | sed -l 's/x/y/' /dev/null\n", False), ("ps -A | sed 's/x/y/'\n", True),
            # Codex rounds 1-2 at 749bdef8 and 3eb7113d.
            ("ps -A | awk 'BEGIN { print 1 }'\n", False), ("ps -A | wc -l --files0-from=/dev/null\n", False),
            ("ps -A | cat 0>&-\n", False), ("ps -A | cat 0>/dev/null\n", False),
            ("ps -A | cat `printf /dev/null`\n", False), ("x=`ps -A | cat`\n", True),
            ("x=`ps -A | head -1`\n", False), ('x="`ps -A | head -1`"\n', False),
            ("fields='1 /dev/null'; ps -A | cut -f $fields\n", False), ("ps -A | cut -f \"$fields\"\n", False),
            ("ps -A | uniq -f $skip\n", False), ("ps -A | tr -d $set\n", False),
            ("ps -A | cat 2>&- /dev/null\n", False), ("ps -A | cat 2>&-\n", False), ("ps -A | cat 2>&1\n", True),
            ("bash -o pipefail -c \"ps -A | sed '$script'\"\n", False),
            ("bash -o pipefail -c \"ps -A | sed 's/a/b/'\"\n", False),
            ("cat <<EOF\nps -A | sed '$script'\nEOF\n", False),
            # Codex round 3 at b91690f8.
            ("set=--help; ps -A | tr \"$set\" a\n", False), ("ps -A | tr -d ' '\n", True),
            ("ps -A | cut -f *\n", False), ("ps -A | cut -f {1,input}\n", False), ("ps -A | cut -f 1\n", True),
            ("ps -A | awk '1 # c\\\n{exit}'\n", False), ("ps -A | awk '1 # c\\\nEND {exit}'\n", False),
            ("ps -A | awk '1\\\n; END {exit}'\n", False),
            ("ps -A | cat 3<&0-\n", False), ("ps -A | cat 3<&0\n", False),
            # Codex round 4 at 1c4acf26.
            ("bash -o pipefail -c \"ps -A | tr '$set' a\"\n", False),
            ("bash -o pipefail -c \"ps -A | tr 'a' b\"\n", False), ("cat <<EOF\nps -A | cut -f '$f'\nEOF\n", False),
            ("ps -A | cat '2'>/dev/null\n", False), ("ps -A | cat \\2>/dev/null\n", False),
            ("ps -A | cat 2>/dev/null\n", True),
            # Codex round 5 at e191ae22.
            ("ps -A | cat 00</dev/null\n", False), ("ps -A | cat 10</dev/null\n", False),
            ("ps -A | sed -e *\n", False), ("ps -A | sed -e '*'\n", True),
            ("bash -o pipefail -c \"ps -A | sed '\\\\$script'\"\n", False),
            ("bash -o pipefail -c \"ps -A | sed 's/\\$x//'\"\n", False),
            # Codex round 6 at 9aa0d5fa: every awk word takes the enclosing-expansion rule, and a
            # regex may follow a division; what the lexer reads as text may hide no exit or brace.
            ("bash -o pipefail -c \"ps -A | awk -F '$sep' '1'\"\n", False),
            ("bash -o pipefail -c \"ps -A | awk -F ':' '1'\"\n", False),
            ("ps -A | awk '/./ / /#|./ {exit}'\n", False), ("ps -A | awk '/./ / /#|./ { n++ }'\n", True),
            ("ps -A | awk '{ print \"exit\" }'\n", False), ("ps -A | awk '$0 ~ /{/ { n++ }'\n", False),
            ("ps -A | awk '{ print \"done\" }'\n", True),
            # Codex round 7 at dfbc6a69.
            ("ps -A | env X=$extra cat\n", False), ("ps -A | env X=\"$extra\" cat\n", False),
            ("ps -A | cat 3<&00-\n", False), ("ps -A | cat 3<&00\n", False),
            ("ps -A | awk 'func f() { return 1 } BEGIN { f() }'\n", False),
            ("ps -A | awk 'func f() { return 1 } { print f() }'\n", True),
            ("cat <<EOF\nps -A | awk \"\\$rule\"\nEOF\n", False), ("cat <<EOF\nps -A | awk \\$rule\nEOF\n", False),
            ("cat <<EOF\nx=\\$(ps -A | awk -v r=\"\\$\\$\" '\\$1 == r { n++ }')\nEOF\n", False),
            # A << in arithmetic reads as a heredoc: a loud refusal, deferred (rounds 7 and 9).
            ("mask=$((1 << 2))\nps -A | awk '{ print $1 }'\n", False),
            # Codex round 8 at a6ab63ae: the word rules hold for every word of the stage.
            ("bash -o pipefail -c \"ps -A | env X='$extra' cat\"\n", False),
            ("bash -o pipefail -c \"ps -A | env X='x' cat\"\n", False),
            ("ps -A | */cat\n", False), ("ps -A | \"$dir\"/cat\n", False), ("ps -A | /bin/cat\n", True),
            # Codex round 9 at 3475c450.
            ("bash -o pipefail -c \"ps -A | cat > '$target'\"\n", False),
            ("bash -o pipefail -c \"ps -A | cat > '/dev/null'\"\n", False), ("ps -A | cat > $f\n", False),
            (": '(('; source /dev/stdin <<EOF\nps -A | awk '$rule'\nEOF\n", False),
            ("ps -A | awk 'function f(x,\ny) { return 1 }\nBEGIN { f() }'\n", False),
            ("ps -A | awk 'function f(x,\ny) { return 1 }\n{ print f() }'\n", True),
        ):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual((res.admitted, len(res.findings)), (1, 0) if ok else (0, 1), res.findings)

    def test_confirm_checkpoint_shapes_each_beside_its_literal_control(self) -> None:
        # The literal-only boundary (ludics#926 issuecomment-7476810927): what the scanner does not
        # read whole as literal text is refused.
        for text, ok in (
            # 1: a process substitution ends nothing; the pipe's end is not established.
            ("ps -A 2> >(printf '%s' \");\" >&2) | awk '{exit}'\n", False),
            ("ps -A 2> >(case x in x) cat >&2;; esac) | awk '{exit}'\n", False),
            ("ps -A 2> >(cat >&2 # )\n) | awk '{exit}'\n", False),
            ("ps -A 2>/dev/null | awk 'END {exit}'\n", True),
            # 2: an expansion anywhere, a -c string, or a heredoc whose delimiter is not established.
            ("rule='{exit}' bash -o pipefail -c \"ps -A | awk \\$rule\"\n", False),
            ("bash -o pipefail -c \"ps $opts | awk '1'\"\n", False),
            ("ps -A | awk -F \"${!pfx_@}\"';{exit}' 'n=1'\n", False),
            ("mask=$((1 << \"2\"))\ncat >\"$probe\" <<EOF\nps -A | awk '$rule'\nEOF\n", False),
            ("mask=$((1 << 2))\nps -A | awk '{ print $1 }'\n", False), ("ps -A | awk '{ print $1 }'\n", True),
            # 3: SYMTAB, like ARGV, can point awk's input elsewhere.
            ("ps -A | gawk 'BEGIN { SYMTAB[\"ARGV\"][1] = \"/dev/null\" } 1' n=1\n", False),
            ("ps -A | gawk '1' n=1\n", True),
            # 4: literal ASCII fds and targets; options before operands; an option's operand present.
            ("ps -A | cat 3<&\"$fd\"\n", False), ("ps -A | cat \u0662>/dev/null\n", False),
            ("ps -A | cat \u00b2>/dev/null\n", False), ("ps -A | cat 2>/dev/null\n", True),
            ("ps -A | POSIXLY_CORRECT=1 sed 's/x/y/' -n\n", False), ("ps -A | sed -e\n", False),
            ("ps -A | sed -e 's/x/y/'\n", True), ("ps -A | sed -n 's/x/y/p'\n", True),
            # Codex round 10 at 705f5f3f: a quote opened on an earlier line, a pattern as a redirect target.
            ("bash -o pipefail -c \"\nps -A | awk '$rule'\n\"\n", False),
            ("echo \"one\ntwo\"\nps -A | awk '{ print }'\n", True),
            ("ps -A | cat >*\n", False), ("ps -A | cat >out\n", False),
            # Second confirm at 7b0d9361. 1: no backslash-newline anywhere in the pipeline.
            ("ps -A | gawk \"\\\n-fstop.awk\"\n", False),
            ("ps -A | awk -v f=/dev/null \"BEGIN { AR\\\nGV[1]=f } 1\" n=1\n", False),
            ("ps -A | tr \"\\\n--help\"\n", False), ("ps -A | cat 3<&\"0\\\n-\"\n", False),
            ("ps -A | gawk '1'\n", True), ("ps -A | tr -d ' '\n", True), ("ps -A | cat 3<&0\n", False),
            # 2: redirects only from the closed list, each one whole token.
            ("ps -A | cat 2>&1</dev/null\n", False), ("ps -A | cat 2&>/dev/null\n", False),
            ("ps -A | cat &>/dev/null\n", False), ("ps -A | cat 2>&1\n", True),
            ("ps -A 2>/dev/null | cat >&2\n", True), ("x=$(ps -A 2>/dev/null | tr -d ' ')\n", True),
            # Codex round 14 at ca036d8f: a # inside ${...} opens no comment; an unquoted ~ expands;
            # a heredoc opener on a continued command line is not established.
            (": ${x:- #}; ps -A | head -1\n", False), (": ${x:-y}; ps -A | tr a b\n", True),
            ("HOME=--help; ps -A | tr ~ a\n", False), ("ps -A | sed -e ~\n", False), ("ps -A | tr '~' a\n", True),
            ("source /dev/stdin <<'Q' \\\n<<EOF\nq\nQ\nps -A | awk '$rule'\nEOF\n", False),
            ("source /dev/stdin <<'Q'\nps -A | awk '$1 == 1'\nQ\n", True),
            # Codex round 21 at c1bdc1b1: an opener in an unknown quote context; a heredoc inside a
            # heredoc's body.
            (": \"${x:-y}\"; source /dev/stdin <<EOF\nps -A | awk '$rule'\nEOF\n", False),
            ("bash -o pipefail <<'OUTER'\nsource /dev/stdin <<INNER\nps -A | awk '$rule'\nINNER\nOUTER\n", False),
            ("bash -o pipefail <<'OUTER'\nps -A | awk '$1 == 1'\nOUTER\n", True),
            ("cat >probe <<'EOF'\nps -A | awk 'END {exit}'\nEOF\n", True),
            # Codex round 20 at 495e8b7d: quoting inside a quoted ${...} (every reading is tried);
            # a #-led line after an unestablished heredoc.
            ("unset x; : \"${x:-'\"'}\"; ps '-A' | head -n 1\n", False),
            ("cat <<123\n# $(ps -A | head -n 1)\n123\n", False),
            # Codex round 19 at 34954240: a heredoc opener on a #-led line inside ${...}.
            ("unset x\n: ${x:-\n#$(source /dev/stdin <<EOF\nps -A | awk '$rule'\nEOF\n)\n}\n", False),
            # Codex round 18 at 19622e7b: a #-led line joined to the line before by a backslash.
            ("printf x\\\n#$(ps -A | head -n 1)\n", False),
            # Codex round 17 at 6139bfa6: an ANSI-C-quoted ps word; a #-led line inside ${...}; a
            # continued body line in an expanding heredoc.
            ("$'ps' -A | head -n 1\n", False), ("$'ps' -A | tr a b\n", True),
            ("unset x\n: ${x:-\n# $(ps -A | head -n 1)\n}\n", False),
            ("source /dev/stdin <<EOF\n: \\\nEOF\nps -A | awk '$rule'\nEOF\n", False),
            # Codex round 16 at 5f82b28d: a #-led line inside a quote is no comment; an ANSI-C
            # $'...' string's \' is no closing quote.
            ("out=\"\n# $(ps -A | head -n 1)\n\"\n", False),
            (": $'\\' \"'; ps \"-A\" | head -n 1\n", False), (": $'a\\'b'; ps -A | tr a b\n", True),
            ("x=$'ps -A | head'\n", False), ("ps -A | tr $'\\n' x\n", False),
            # Codex round 15 at 5cf324dd: no trailing comment hides a site, and in an expanding
            # heredoc's body a leading # is data.
            (": $'\\' #'; ps -A | head -1\n", False), ("cat <<EOF\n# $(ps -A | head -1)\nEOF\n", False),
            (": x # ps -A | head\n", False), ("# ps -A | head\nps -A | tr a b\n", True),
            # Third confirm at 31bfde21: a token the reader cannot consume refuses at once, so it
            # cannot hide the | after it and turn the ps word into "no site".
            ("ps -A 2>'ps;err' | awk '{exit}'\n", False), ("ps -A 2>ps\\;err | awk '{exit}'\n", False),
            ("ps -A 2>/dev/null\\\n  | awk '{exit}'\n", False), ("ps -A 2>/dev/null | awk 'END {exit}'\n", True),
            # Codex round 12 at 7d37a29d: a heredoc opened on a line that starts inside a quote;
            # an escaped \$( outside a heredoc is no substitution, so its enclosing quote counts.
            (": \"\ncontinued\"; source /dev/stdin <<EOF\nps -A | awk '$rule'\nEOF\n", False),
            (": \"x\"; source /dev/stdin <<'EOF'\nps -A | awk '{ print }'\nEOF\n", True),
            ("eval \"out=\\$(ps -A | awk '$rule')\"\n", False), ("out=$(ps -A | awk '{ print }')\n", True),
            # Codex round 11 at e1ce95ca: `>-` writes a file named -, whose target the - is.
            ("ps -A | cat >- /dev/null\n", False), ("ps -A | cat >-\n", False), ("ps -A | cat >|out\n", False),
        ):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual((res.admitted, len(res.findings)), (1, 0) if ok else (0, 1), res.findings)

    def test_an_expanding_heredoc_line_is_searched_past_its_annotation(self) -> None:
        # Codex round 17: in an expanding heredoc an annotation is data, so the substitution after
        # it is a second site and the one annotation admits neither.
        res = shell("cat <<EOF\n$(ps -p 1 | head -n 1) # ps-pipe-ok: bounded probe $(ps -A | head -n 1)\nEOF\n")
        self.assertEqual((res.admitted, res.annotated), (0, 0))
        self.assertEqual(sum(f.message.startswith("refused ps pipe") for f in res.findings), 2)

    def test_a_quoted_line_is_searched_past_its_annotation(self) -> None:
        # Codex round 18: inside a multi-line quote an annotation is data too.
        res = shell('out="\n$(ps -p 1 | head -n 1) # ps-pipe-ok: bounded probe $(ps -A | head -n 1)\n"\n')
        self.assertEqual((res.admitted, res.annotated), (0, 0))
        self.assertEqual(sum(f.message.startswith("refused ps pipe") for f in res.findings), 2)

    def test_an_annotation_never_shortens_the_search(self) -> None:
        # Codex round 19: a quote opened on the annotation's own line makes its text data.
        res = shell('out="$(ps -p 1 | head -n 1) # ps-pipe-ok: bounded probe $(ps -A | head -n 1)\n"\n')
        self.assertEqual((res.admitted, res.annotated), (0, 0))
        self.assertEqual(sum(f.message.startswith("refused ps pipe") for f in res.findings), 2)

    def test_unquoted_heredoc_bodies(self) -> None:
        lines = ["cat <<EOF", "a", "EOF", "cat <<'Q' <<R", "b", "Q", "c", "R", "x <<<w", "d", "cat <<-T", "\te", "\tT"]
        expanding, unestablished = heredoc_lines(lines)
        self.assertEqual((sorted(expanding), unestablished), ([1, 6, 11], len(lines)))
        # A delimiter that is not a plain or wholly quoted name, or a << beside ((, establishes none.
        for opener in ('x=$((1 << 2))', 'x=$((1 << "2"))', ": '(('; cat <<EOF", 'cat <<$d', "cat <<'a b'"):
            with self.subTest(opener=opener):
                self.assertEqual(heredoc_lines(["a", opener, "b"])[1], 1)
        self.assertEqual(heredoc_lines(["# cat <<OLD", "echo '<<X'", "b"])[1], 3)

    def test_unreadable_pipes_are_refused(self) -> None:
        for text in ("ps -A | awk '{ print }\n", "ps -A | \n", 'ps -A | tr "a\n'):
            with self.subTest(text=text):
                res = shell(text)
                self.assertEqual(where(res), [(1, 1)])
                self.assertIn("cannot be established", res.findings[0].message)


class Annotations(unittest.TestCase):
    def test_an_annotation_admits_one_refused_site(self) -> None:
        res = shell("ps -p 1 | grep -q x # ps-pipe-ok: ps -p prints one line\n")
        self.assertEqual((where(res), res.annotated), ([], 1))
        res = shell("# ps-pipe-ok: ps -p prints one line\n# more\nps -p 1 | grep -q x\n")
        self.assertEqual((where(res), res.annotated), ([], 1))
        # Controls: without it, refused; above a code line, it governs nothing past it.
        self.assertEqual(where(shell("ps -p 1 | grep -q x\n")), [(1, 1)])
        res = shell("# ps-pipe-ok: one line\n:\nps -p 1 | grep -q x\n")
        self.assertEqual(where(res), [(1, 1), (3, 1)])

    def test_bad_annotations_are_refused(self) -> None:
        res = shell("ps -p 1 | grep -q x # ps-pipe-ok:\n")
        self.assertEqual(where(res), [(1, 1), (1, 21)])
        self.assertIn("gives no reason", res.findings[1].message)
        res = shell("ps -A | tr a b # ps-pipe-ok: not needed here\n")
        self.assertEqual(where(res), [(1, 16)])
        self.assertIn("admits no refused ps pipe", res.findings[0].message)
        res = shell("ps -p 1 | grep -q x; ps -p 2 | head # ps-pipe-ok: two sites\n")
        self.assertEqual(where(res), [(1, 1), (1, 22), (1, 37)])
        res = shell("ps -p 1 | grep -q x # ps-pipe-ok: 'quoted after'\n")
        self.assertEqual(where(res), [(1, 1)])


class Cli(unittest.TestCase):
    def run_cli(self, argv: list[str], *, actions: bool = False) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {"GITHUB_ACTIONS": "true"} if actions else {}
        with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err):
            if not actions:
                os.environ.pop("GITHUB_ACTIONS", None)
            rc = cli.main_guard(entry.PROG, entry.run, argv)
        return rc, out.getvalue(), err.getvalue()

    def test_help(self) -> None:
        rc, out, _err = self.run_cli(["--help"])
        self.assertEqual((rc, out.startswith("Usage: check-ps-pipes.sh")), (0, True))

    def test_sweep_reads_tracked_shell_files_test_suites_included(self) -> None:
        with tempfile.TemporaryDirectory(prefix="checkpspipe-") as tmp:
            root = os.path.realpath(tmp)
            env = git_env()

            def git(*args: str) -> None:
                subprocess.run(["git", "-C", root, *args], check=True, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            git("init", "-q")
            files = {
                "ok.sh": "ps -A | tr a b\n",
                "notes.md": "ps -A | head -1\n",
                "tool.py": "S = 'ps -A | head -1'\n",
                "untracked.sh": "ps -A | head -1\n",
                "tool": "#!/usr/bin/env bash\nps -A | awk 'END { print NR }'\n",
            }
            for name, body in files.items():
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write(body)
            git("add", "ok.sh", "notes.md", "tool.py", "tool")
            rc, out, _err = self.run_cli(["--root", root])
            self.assertEqual(rc, 0, out)
            self.assertIn("clean (2 shell file(s) read, 2 ps pipe(s) admitted, 0 by annotation)", out)

            # Control: the same early stop in a tracked test suite is refused, in both forms.
            with open(os.path.join(root, "test-suite.sh"), "w", encoding="utf-8") as handle:
                handle.write("set -o pipefail\nx=$(ps -A | awk '{ print; exit }')\n")
            git("add", "test-suite.sh")
            rc, out, err = self.run_cli(["--root", root])
            self.assertEqual(rc, 1)
            self.assertIn("check-ps-pipes.sh: test-suite.sh:2:5: refused ps pipe: awk's exit at 2:27", out)
            self.assertIn("refused (1 finding(s); 3 shell file(s) read", err)
            rc, out, _err = self.run_cli(["--root", root], actions=True)
            self.assertEqual(rc, 1)
            self.assertIn("::error file=test-suite.sh,line=2,col=5::test-suite.sh:2:5: refused ps pipe", out)

    def test_a_path_with_control_characters_stays_on_one_line(self) -> None:
        finding = Finding("a\nb\u202ec.sh", 1, 2, "refused")
        detail = "'a\\u000ab\\u202ec.sh':1:2: refused\n"
        for actions, line in ((False, f"{entry.PROG}: {detail}"),
                              (True, f"::error file=a%0Ab\u202ec.sh,line=1,col=2::{detail}")):
            with self.subTest(actions=actions), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual(entry.report([finding], entry.Tally(), actions=actions), 1)
                self.assertEqual(out.getvalue(), line)


if __name__ == "__main__":
    unittest.main()

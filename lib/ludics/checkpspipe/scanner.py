"""Refuse a ``ps`` pipe whose consumer may stop reading while ``ps`` still writes (ludics#926).

An awk that ``exit``s at its first match closes the pipe's read end; once the process table
outgrows the pipe buffer, ``ps`` is still writing, dies of SIGPIPE, and ``set -o pipefail`` turns
the pipeline's status into 141. It shows only on a busy box: #917 fixed the one instance, a probe
that ``test-post-merge-cleanup.sh`` sources into its pipefail runner.

This scanner does not model Bash (the maintainer's ruling, ludics#926 issuecomment-7476810927): it
admits only a pipeline it reads whole as literal text, and refuses everything else, unless a
reviewed annotation admits it.

RECOGNISED FORMS (CLOSED). A fail-closed allowlist: every ``ps`` pipe (below) in a judged file is a
SITE, and it is refused unless ALL of these hold:

  - The whole pipeline is literal: from ``ps`` to the end of its last stage there is no ``$`` and
    no backquote outside single quotes (escaped or not: single-quoted text is the only literal
    ``$``, awk's ``$1``), no ``<(`` or ``>(``, no non-ASCII character, and no unquoted ``*``,
    ``?``, ``[``, ``{`` or ``~`` (a pathname, brace or tilde pattern), and no backslash-newline anywhere, quoted
    or not (no joining is modelled).
  - Every redirect in the pipeline, in any stage, is one whole token from the closed list
    ``2>/dev/null``, ``>/dev/null``, ``2>&1`` and ``>&2`` (read raw from its word's start to a blank, ``|``, ``;``,
    ``(``, ``)`` or the line's end). None of them touches fd 0 or takes a target word; any other
    form -- ``<file``, ``>out``, ``&>``, another fd, a redirect glued to another -- is refused.
  - The site is not inside a quoted string (an ``sh -c`` string, or prose): neither one left open
    before ``ps`` on its line nor one its line starts inside, opened on an earlier line (the file's
    code read left to right, heredoc bodies skipped); and not in the body of a heredoc whose
    delimiter is unquoted (its shell expands the body before running it).
  - Every stage after ``ps`` is one of these consumers -- each reads its input to the end -- after
    any ``NAME=value`` words and ``command``/``env``/``exec`` (and no word of the stage an unquoted
    pattern):

    1. ``awk`` (``gawk``, ``mawk``, ``nawk``) whose options are only ``-v``/``-F`` (attached, or
       with their operand present) and ``--``; whose program operand never mentions ``ARGV``,
       ``ARGC``, ``SYMTAB``, ``getline`` or ``close`` (as a whole word) or ``@``, anywhere in its
       text; holds a rule other than ``BEGIN`` (a main rule or ``END``: with none awk never
       reads); and has no ``exit`` and no ``nextfile`` outside an ``END`` block. The program is
       lexed for its strings, comments, regex literals and bracket expressions to find the
       ``END`` blocks, and an ``exit``, ``nextfile`` or brace the lexer read as text (a string,
       regex or comment) refuses it, so a misreading can hide nothing. Later operands are
       ``NAME=value`` assignments or ``-``.
    2. ``cat``, ``cut``, ``uniq`` and ``wc`` with no operand but ``-``, and ``tr``, which reads no
       file, each with only its allowlisted short options: ``cat -u``; ``cut -n -s`` and ``-b -c
       -d -f`` with their operand; ``tr -c -C -d -s``; ``uniq -c -d -i -u`` and ``-f -s -w`` with
       their operand; ``wc -c -l -m -w``.
    3. ``sed`` with only ``-n``, ``-E``, ``-r`` and ``-e`` with its script, whose words hold no
       ``q`` and no ``Q`` character at all, and that gives no file operand after its script.

    For 2 and 3 the options come before the operands (an option word after an operand is
    refused), an option that takes an operand has it, and a long option is refused.

  Any other consumer -- ``head``, ``grep`` (``-q``, ``-m``, ``-l`` stop reading), ``sort -c``, a
  ``while read`` loop, a subshell, a function -- is refused, and so is a site whose pipe's end the
  scanner cannot establish (a quote that never closes, a ``$(`` or backquote substitution after
  ``ps``, a ``|`` with no command after it). A heredoc whose delimiter cannot be established (a
  ``<<`` not followed by a plain or wholly quoted name, one after a ``#`` that starts a word (it may
  or may not be a comment), one on a line holding ``((``, or one on a
  line that starts inside a quote opened earlier, the quotes read with no heredoc body skipped, or
  one on a line that ends in, or follows one that ends in, a backslash; or an expanding heredoc
  whose body line ends in a backslash, which the shell joins to the next; one in an unknown quote
  context; or a ``<<`` inside any heredoc's body, a nested boundary not read) makes
  every later ``ps`` word in its file refused. The reviewed escape is an annotation
  ``# ps-pipe-ok: <reason>`` on the site's line or in the run of whole-line comments directly
  above it, with no quote character after it on its line and a reason of a word of two letters or
  more. It admits ONE refused site: over a line with two refused sites it admits neither, and an
  annotation that admits no site, or gives no reason, is itself refused. Another safe spelling is
  the annotation's to admit, not a reason to widen the grammar.

What is a site. Every ``ps`` word -- ``ps`` (or ``/path/ps``) after the line's start, a blank or
one of ``;&|(){}``, a backtick, a quote or ``!``, and before a blank, ``;&|)``, a backtick, a quote
or the line's end -- in command position or not (``echo ps | head`` is a site, the annotation's to
admit), with a ``|`` after it in its pipe, or whose pipe's end cannot be established. Every line
but a whole-line comment is searched, and only on a PLAIN line -- one that starts in no open
context (a quote, ``$(``, ``(`` or ``${``), is in no expanding heredoc's body, and follows no line
ending in a backslash -- is a leading ``#`` a comment (elsewhere it is data, and a substitution
after it runs; a heredoc opener on such a line counts too); an annotation never shortens the search,
its line being searched whole, heredoc bodies and quoted strings
included (#917's instance was in a heredoc). A trailing comment is NOT told from code: a ``ps``
word in one is a site like any other (telling them apart let a misread context -- ``${x:- #}``,
``$'\\' #'`` -- hide a real pipe). The line before the word is read for its quotes, backslashes and
``$(``...``)`` (an ANSI-C ``$'...'`` quote read with its backslash escapes, so ``\\'`` closes
nothing; a ``${`` inside double quotes makes the context unknown, and the word is then judged under
every reading -- unquoted, double- and single-quoted -- and refused if any reading finds a site): a quote or backtick left open before ``ps`` on its line closes the pipe, unless a
quote quotes the ``ps`` word alone (``"/bin/ps"``, ``$'ps'``). From the word the pipe is
lexed as literal shell: blanks split words, quotes are removed (a quote may span lines; inside the
quote that closes the pipe, the other quote character quotes only when it closes first), a
newline after a ``|`` continues the pipe, redirect tokens from the closed list are set aside, and
``||``, ``&&``, ``;``, ``&``, ``)``, an enclosing quote or backtick, a comment or a newline ends it.

THE INVARIANT: a ``ps`` word yields a verdict (admitted or refused) or a refusal, and "no site" only
when the lexer read its pipeline to one of those ends and found no ``|`` after the ``ps``. Anything
the lexer cannot consume -- a redirect token not on the closed list (``2>'ps;err'``, ``2>ps\\;err``),
a backslash-newline (quoted or not), a ``$(`` or backquote substitution, a process substitution, a
quote that does not close -- refuses the word at once, before the stage count is read, so no
unread token can hide the ``|`` after it.

Judged: every judged shell file, whether or not it sets pipefail itself (a sourced file runs
under its sourcer's pipefail, as #917's probe did), test suites included (#917's instance was in
one). Deliberately not read: Python (no ``ps`` pipe through a shell there today), Markdown, YAML
(a workflow ``run:`` step), PowerShell; a pipe that reaches ``ps`` through a function or a
variable (``procs | awk``); ``ps`` output read back from a file or a variable; and whether a
consumer's early stop is reachable at all (a ``ps -p PID`` prints a line or two) -- that is the
annotation's reason to give.
"""

import re
from dataclasses import dataclass, field

ANNOTATION = "# ps-pipe-ok:"

PS_WORD = re.compile(r"(?<![^ \t;&|(){}`'\"!])(?:[\w.+-]*/)*ps(?=[ \t;&|)`'\"]|$)")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^ \t;&|()<>`'\"]*")
# The only redirects a ps pipeline may carry, each one whole token: none touches fd 0, and none
# takes a separate target word (what the tree writes; anything else takes the annotation).
REDIRECTS = frozenset(("2>/dev/null", ">/dev/null", "2>&1", ">&2"))
NOT_LITERAL = re.compile(r"[^\x00-\x7f]")

ANNOTATION_AT = re.compile(r"(?:^|(?<=[ \t]))" + re.escape(ANNOTATION) + r"([^'\"`]*)$")
REASON = re.compile(r"[A-Za-z]{2,}")

AWKS = frozenset(("awk", "gawk", "mawk", "nawk"))
AWK_STOPS = frozenset(("exit", "nextfile"))
AWK_FUNCTION = frozenset(("function", "func"))  # gawk reads `func` as `function`
AWK_STOP_WORD = re.compile(r"(?<![A-Za-z0-9_])(?:exit|nextfile)(?![A-Za-z0-9_])")
# Mentioned anywhere in the program's text, each can point awk's input away from the pipe.
AWK_INPUT_WORD = re.compile(r"(?<![A-Za-z0-9_])(?:ARGV|ARGC|SYMTAB|getline|close)(?![A-Za-z0-9_])|@")
AWK_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
AWK_NUMBER = re.compile(r"[0-9.]+(?:[eE][-+]?[0-9]+)?")
# After one of these an awk `/` opens a regex; after anything else (an operand) it divides.
AWK_REGEX_AFTER = frozenset(("", "(", ",", "{", "}", ";", "\n", "!", "~", "&&", "||", "?", ":", "=",
                             "==", "!=", "<", "<=", ">", ">=", "+", "-", "*", "/", "%", "^", "in"))
AWK_REGEX_KEYWORDS = frozenset(("print", "printf", "return"))


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    col: int
    message: str


@dataclass(frozen=True)
class FileResult:
    findings: tuple[Finding, ...]
    admitted: int  # sites the grammar admits
    annotated: int  # refused sites an annotation admits


@dataclass(frozen=True)
class Word:
    text: str  # quotes removed
    start: int  # offset of its first character in the file
    end: int
    glob: bool = False  # an unquoted * ? [ or {: a pattern that may become several words


@dataclass
class Stage:
    words: list[Word] = field(default_factory=lambda: [])


class Unreadable(Exception):
    pass


def word_context(prefix: str, heredoc: bool = False) -> tuple[bool, str]:
    """(True, the quote or backtick left open before a word after ``prefix``, its line before it;
    empty for none). A trailing comment is not told from code (ludics#926: telling it kept letting a
    misread context hide a site), so the first element is always True. ``heredoc``: the line is an
    expanding heredoc's body, whose ``\\$(`` is a ``$(`` in the code the heredoc writes."""
    stack: list[str] = []  # open contexts: "'", '"', "`", "(" (a subshell or a $( ))
    i, n = 0, len(prefix)
    while i < n:
        ch = prefix[i]
        top = stack[-1] if stack else ""
        if heredoc and ch == "\\" and prefix[i + 1 : i + 3] == "$(" and top != "'":
            i += 1
            ch = "$"
        opens_subst = ch == "$" and prefix[i + 1 : i + 2] == "("
        if top == "'":
            if ch == "'":
                stack.pop()
        elif top == "$'":  # ANSI-C: a backslash escapes, so \' is no closing quote
            if ch == "\\":
                i += 1
            elif ch == "'":
                stack.pop()
        elif ch == "\\":
            i += 1
        elif top == '"':
            if ch == '"':
                stack.pop()
            elif opens_subst:
                stack.append("(")
                i += 1
            elif ch == "`":
                stack.append(ch)
            elif prefix[i : i + 2] == "${":
                return True, "?"  # quoting inside a quoted ${...}: not read, so the context is unknown
        elif ch == "$" and prefix[i + 1 : i + 2] == "'":
            stack.append("$'")
            i += 1
        elif ch in "'\"":
            stack.append(ch)
        elif ch == "`":
            if top == "`":
                stack.pop()
            else:
                stack.append(ch)
        elif opens_subst or ch == "(":
            stack.append("(")
            i += 1 if opens_subst else 0
        elif ch == ")" and top == "(":
            stack.pop()
        i += 1
    top = stack[-1] if stack else ""
    return True, top if top in ("'", '"', "`", "$'") else ""


def _dq_end(text: str, i: int) -> int:
    """The offset of the double quote that closes the one at ``text[i]``, or -1. A ``$(`` or
    backquote inside makes the end unknown (its own quotes may hold the closing one): -2."""
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "`" or text[j : j + 2] == "$(":
            return -2
        if text[j] == '"':
            return j
        j += 1
    return -1


def _sq_end(text: str, i: int) -> int:
    """The offset of the next single quote after ``text[i]``, or the text's length."""
    j = text.find("'", i + 1)
    return len(text) if j < 0 else j


def read_pipeline(text: str, pos: int, enclose: str) -> tuple[list[Stage], int, str]:
    """The stages of the pipe whose ``ps`` word ends at ``pos`` (stage 0 holds ``ps``'s own
    arguments), the offset where the pipe ends, the first expansion outside single quotes (a ``$``
    or backquote; empty when there is none). Raises Unreadable at the first thing it cannot consume
    (a redirect not on the closed list, a backslash-newline, a substitution, a quote that does not
    close): the pipe's end is then not established, so the ``ps`` word is a refused site."""
    stages: list[Stage] = [Stage()]
    n = len(text)
    i = pos
    buf: list[str] | None = None
    start = 0
    glob = False
    expansion = ""

    def begin() -> None:
        nonlocal buf, start, glob
        if buf is None:
            buf, start, glob = [], i, False

    def add(piece: str) -> None:
        begin()
        assert buf is not None
        buf.append(piece)

    def flush() -> None:
        nonlocal buf
        if buf is None:
            return
        stages[-1].words.append(Word("".join(buf), start, i, glob))
        buf = None

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in " \t":
            flush()
            i += 1
        elif ch == "\\":
            if nxt == "\n":
                raise Unreadable("a backslash-newline, which this scanner does not join")
            add(nxt)
            if nxt in "$`" and not expansion:
                expansion = nxt  # escaped or not: no literal `$` but single-quoted
            i += 2
        elif ch == "\n":
            flush()
            if len(stages) > 1 and not stages[-1].words:
                i += 1  # a newline after `|` continues the pipe
                continue
            break
        elif ch == "#" and buf is None:
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif ch == "'":
            if enclose in ("'", "$'"):
                break
            j = text.find("'", i + 1)
            if enclose == '"' and not 0 <= j < _dq_end(text, i):
                add(ch)  # inside the enclosing double quote, an apostrophe that closes nothing
                i += 1
                continue
            if j < 0:
                raise Unreadable("a single quote that does not close")
            if "\\\n" in text[i + 1 : j]:
                raise Unreadable("a backslash-newline, which this scanner does not join")
            add(text[i + 1 : j])
            i = j + 1
        elif ch == '"':
            if enclose == '"':
                break
            j = _dq_end(text, i)
            if enclose == "'" and not 0 <= j < _sq_end(text, i):
                add(ch)  # inside the enclosing single quote, a lone " is a character
                i += 1
                continue
            if j == -2:
                raise Unreadable("a double quote holding a $( or backquote substitution")
            if j < 0:
                raise Unreadable("a double quote that does not close")
            if "\\\n" in text[i + 1 : j]:
                raise Unreadable("a backslash-newline, which this scanner does not join")
            live = re.search(r"[$`]", text[i + 1 : j])  # escaped or not: no literal `$` but single-quoted
            if live and not expansion:
                expansion = live.group(0)
            add(re.sub(r"\\([$`\"\\])", r"\1", text[i + 1 : j]))
            i = j + 1
        elif ch == "`":
            if enclose == "`":
                break
            raise Unreadable("a backquote substitution")
        elif ch == "$" and nxt == "(":
            raise Unreadable("a $( substitution")
        elif ch == "$" and nxt == "'":
            j = i + 2  # ANSI-C: a backslash escapes, so \' is no closing quote
            while j < n and text[j] != "'":
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                raise Unreadable("an ANSI-C quote that does not close")
            expansion = expansion or "$"
            add(text[i + 2 : j])
            i = j + 1
        elif ch in "<>" and nxt == "(":
            raise Unreadable("a process substitution")
        elif ch == "$":
            expansion = expansion or "$"
            add(ch)
            i += 1
        elif ch == "|":
            flush()
            if nxt == "|":
                break
            if not stages[-1].words and len(stages) > 1:
                raise Unreadable("a | with no command before it")
            stages.append(Stage())
            i += 2 if nxt == "&" else 1
        elif ch in "<>" or (ch == "&" and nxt == ">"):
            # A redirect is one whole token from the closed list, read raw from its word's start
            # to a blank, | ; ( ) or the line's end; anything else is noted and refuses the site.
            j = i
            while j < n and text[j] not in " \t\n|;()":
                j += 1
            token = text[start if buf is not None else i : j]
            if token not in REDIRECTS:
                # Refused at once: a token this reader does not consume may hide where the pipe
                # ends (`2>'ps;err' | ...`, `2>/dev/null\` + newline), so no "no site" is read past it.
                raise Unreadable(f"the redirect {token!r} is not one of {' '.join(sorted(REDIRECTS))}")
            buf = None
            i = j
        elif ch in ";&)":
            break
        elif ch == "(":
            flush()
            stages[-1].words.append(Word("(", i, i + 1))
            i += 1
        else:
            add(ch)
            if ch in "*?[{~":
                glob = True
            i += 1
    flush()
    if len(stages) > 1 and not stages[-1].words:
        raise Unreadable("a | with no command after it")
    return stages, i, expansion


@dataclass(frozen=True)
class AwkScan:
    stops: list[int]  # offsets of each exit/nextfile outside an END block
    reads: bool  # a rule other than BEGIN (a main rule or END) makes awk read its input
    why: str  # another reason the program may not read the pipe to its end, or empty


def scan_awk(prog: str) -> AwkScan:
    """Read an awk program for what may stop it reading its input. Raises Unreadable.

    A block is END's when the tokens at depth 0 since the last block, newline or ``;`` are the one
    identifier ``END``; a block nested in one is END's too. A rule is a main rule or END when its
    head is neither ``BEGIN`` nor a ``function`` header."""
    stops: list[int] = []
    blocks: list[bool] = []  # per open brace: inside END
    head: list[str] = []  # the tokens at depth 0 since the last block, newline or `;`
    prev = ""  # the last significant token, for the regex/division call
    reads = False
    why = ""
    seen_stops = 0  # exit/nextfile words read as code
    seen_braces = 0  # braces read as code
    n = len(prog)
    i = 0

    def token(tok: str, after: str) -> None:
        nonlocal prev
        if not blocks:
            head.append(tok)
        prev = after

    def end_head() -> None:
        """A depth-0 head ends with no block of its own: a pattern-only rule. A function header is
        kept whole, across newlines, until its body's brace."""
        nonlocal reads
        if head and head[0] in AWK_FUNCTION:
            return
        if head and head != ["BEGIN"]:
            reads = True
        head.clear()

    while i < n:
        ch = prog[i]
        if ch in " \t\r":
            i += 1
            continue
        if ch == "\\" and i + 1 < n and prog[i + 1] == "\n":
            i += 2
            continue
        if ch == "#":
            j = prog.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == '"':
            j = i + 1
            while j < n and prog[j] != '"':
                if prog[j] == "\n":
                    raise Unreadable("an awk string that does not close on its line")
                j += 2 if prog[j] == "\\" else 1
            if j >= n:
                raise Unreadable("an awk string that does not close")
            i = j + 1
            token("string", "operand")
            continue
        if ch == "/" and (prev in AWK_REGEX_AFTER or prev in AWK_REGEX_KEYWORDS):
            j = i + 1
            bracket = False
            while j < n:
                c = prog[j]
                if c == "\n":
                    raise Unreadable("an awk regex that does not close on its line")
                if c == "\\":
                    j += 2
                    continue
                if bracket:
                    if c == "[" and prog[j + 1 : j + 2] in (":", ".", "="):
                        # A [:class:], [.coll.] or [=equiv=] inside the bracket: its ] is its own.
                        close = prog.find(prog[j + 1] + "]", j + 2)
                        if close < 0:
                            raise Unreadable("an awk bracket class that does not close")
                        j = close + 2
                        continue
                    if c == "]":
                        bracket = False
                elif c == "[":
                    bracket = True
                    j += 1
                    if j < n and prog[j] == "^":
                        j += 1
                    if j < n and prog[j] == "]":
                        j += 1  # a leading ] is a member
                    continue
                elif c == "/":
                    break
                j += 1
            if j >= n:
                raise Unreadable("an awk regex that does not close")
            i = j + 1
            token("regex", "operand")
            continue
        ident = AWK_IDENT.match(prog, i)
        if ident:
            word = ident.group(0)
            if word in AWK_STOPS:
                seen_stops += 1
                if not (blocks and blocks[-1]):
                    stops.append(i)
            i = ident.end()
            token(word, "in" if word == "in" else word if word in AWK_REGEX_KEYWORDS else "operand")
            continue
        number = AWK_NUMBER.match(prog, i)
        if number and number.group(0) != ".":
            i = number.end()
            token("number", "operand")
            continue
        if ch in "{}":
            seen_braces += 1
        if ch == "{":
            if not blocks:
                if head and head[0] in AWK_FUNCTION:
                    pass  # a function's body
                elif head != ["BEGIN"]:
                    reads = True
            blocks.append(blocks[-1] if blocks else head == ["END"])
            head.clear()
            i, prev = i + 1, "{"
            continue
        if ch == "}":
            if not blocks:
                raise Unreadable("unbalanced braces in the awk program")
            blocks.pop()
            head.clear()
            i, prev = i + 1, "}"
            continue
        if ch in "\n;":
            if not blocks:
                end_head()
            i, prev = i + 1, ch
            continue
        two = prog[i : i + 2]
        if two in ("&&", "||", "==", "!=", "<=", ">=", "++", "--"):
            i += 2
            token(two, "operand" if two in ("++", "--") else two)
            continue
        i += 1
        token(ch, "operand" if ch in ")]" else ch)
    if blocks:
        raise Unreadable("unbalanced braces in the awk program")
    end_head()
    # The lexer's calls are checked against the raw text, so that a string, regex or comment it
    # misreads cannot hide what decides the verdict: every exit/nextfile word and every brace of
    # the program must have been read as code.
    if len(AWK_STOP_WORD.findall(prog)) > seen_stops:
        why = "an exit or nextfile stands in what this scanner reads as a string, regex or comment"
    elif prog.count("{") + prog.count("}") > seen_braces:
        why = "a brace stands in what this scanner reads as a string, regex or comment"
    return AwkScan(stops, reads, why)


def awk_stops_outside_end(prog: str) -> list[int]:
    """Offsets in ``prog`` of each ``exit``/``nextfile`` outside an END block. Raises Unreadable."""
    return scan_awk(prog).stops


def _line_col(starts: list[int], offset: int) -> tuple[int, int]:
    lo, hi = 0, len(starts) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if starts[mid] <= offset:
            lo = mid
        else:
            hi = mid - 1
    return lo + 1, offset - starts[lo] + 1


def _read_options(name: str, args: list[Word], flags: str, with_operand: str) -> tuple[str, list[str], list[Word]]:
    """(a refusal or empty, the option letters given, the operands) of a reader's arguments, read
    against its allowlist: short options only, before every operand, each letter in ``flags`` or
    ``with_operand`` (whose letter takes the rest of its word or else the next word, which must be
    there); ``--`` ends the options. A long option, another letter, or an option word after an
    operand is refused."""
    letters: list[str] = []
    operands: list[Word] = []
    i = 0
    while i < len(args):
        word = args[i].text
        i += 1
        if word == "--" and not operands:
            operands.extend(args[i:])
            break
        if not word.startswith("-") or word == "-":
            operands.append(args[i - 1])
            continue
        if operands:
            return f"{name} option {word!r} comes after an operand", letters, operands
        if word.startswith("--"):
            return f"{name} option {word!r} is not one this scanner reads", letters, operands
        for k, letter in enumerate(word[1:], start=1):
            if letter in with_operand:
                letters.append(letter)
                if k == len(word) - 1:
                    if i >= len(args):
                        return f"{name} option -{letter} has no operand", letters, operands
                    i += 1
                break
            if letter not in flags:
                return f"{name} option -{letter} is not one this scanner reads", letters, operands
            letters.append(letter)
    return "", letters, operands


def _stdin_only(name: str, operands: list[Word]) -> str:
    """Empty when every operand is ``-`` (the pipe); else why the stage reads something else."""
    other = next((w for w in operands if w.text != "-"), None)
    if other is None:
        return ""
    return f"{name} reads the operand {other.text!r}, not only the pipe"


def judge_awk(text: str, starts: list[int], args: list[Word]) -> str:
    """Empty when the awk stage is admitted (form 1); else why not."""
    i = 0
    while i < len(args):
        opt = args[i].text
        if opt == "--":
            i += 1
            break
        if opt in ("-v", "-F", "--assign", "--field-separator"):
            if i + 1 >= len(args):
                return f"awk option {opt} has no operand"
            i += 2
            continue
        if opt.startswith(("-v", "-F", "--assign=", "--field-separator=")):
            i += 1
            continue
        if opt.startswith("-") and opt != "-":
            return f"awk option {opt!r} is not one this scanner reads"
        break
    if i >= len(args):
        return "awk has no program operand"
    prog = args[i]
    rest = next((w for w in args[i + 1 :] if not (w.text == "-" or ASSIGNMENT.fullmatch(w.text))), None)
    if rest is not None:
        return f"awk reads the operand {rest.text!r}, not only the pipe"
    mention = AWK_INPUT_WORD.search(prog.text)
    if mention:
        return f"awk's program mentions {mention.group(0)}, which can point its input away from the pipe"
    source = prog.text  # a pipeline holding a backslash-newline is refused before this
    try:
        scan = scan_awk(source)
    except Unreadable as exc:
        return f"awk's program cannot be read: {exc}"
    if scan.stops:
        where = ""
        if text[prog.start : prog.end] == "'" + prog.text + "'":
            line, col = _line_col(starts, prog.start + 1 + scan.stops[0])
            where = f" at {line}:{col}"
        word = "nextfile" if source.startswith("nextfile", scan.stops[0]) else "exit"
        return f"awk's {word}{where} stands outside END, so awk may stop reading while ps writes"
    if scan.why:
        return scan.why
    if not scan.reads:
        return "awk's program has no rule but BEGIN, so awk never reads its input"
    return ""


def judge_sed(args: list[Word]) -> str:
    why, letters, operands = _read_options("sed", args, "nEr", "e")
    if why:
        return why
    if any("q" in w.text or "Q" in w.text for w in args):
        return "sed's arguments hold a q or Q, which may stop it reading"
    if "e" not in letters and not operands:
        return "sed has no script"
    return _stdin_only("sed", operands if "e" in letters else operands[1:])


# The consumers that read their input to its end (form 2): each one's allowlisted option letters,
# as (flags, letters that take an operand).
FULL_READERS: dict[str, tuple[str, str]] = {
    "cat": ("u", ""),
    "cut": ("ns", "bcdf"),
    "tr": ("cdsC", ""),
    "uniq": ("cdiu", "fsw"),
    "wc": ("clmw", ""),
}


def judge_stage(text: str, starts: list[int], stage: Stage) -> str:
    """Empty when the stage reads all of its input (a recognised form); else why not. The
    pipeline is already known literal."""
    words = stage.words
    pattern = next((w for w in words if w.glob), None)
    if pattern is not None:
        return f"the word {pattern.text!r} is a pathname, brace or tilde pattern, which the shell expands"
    k = 0
    while k < len(words) and (words[k].text in ("command", "env", "exec") or ASSIGNMENT.fullmatch(words[k].text)):
        k += 1
    if k >= len(words):
        return "a stage with no command"
    name = words[k].text.rsplit("/", 1)[-1]
    args = words[k + 1 :]
    if name in AWKS:
        return judge_awk(text, starts, args)
    if name == "sed":
        return judge_sed(args)
    if name in FULL_READERS:
        flags, with_operand = FULL_READERS[name]
        why, _letters, operands = _read_options(name, args, flags, with_operand)
        if why or name == "tr":
            return why  # tr reads no file: its operands are sets
        return _stdin_only(name, operands)
    return f"{name!r} is not a consumer this scanner knows to read all of its input"


HEREDOC_AT = re.compile(r"(?<!<)<<(?!<)")
HEREDOC_DELIMITER = re.compile(r"(-?)[ \t]*(?:'([A-Za-z_][A-Za-z0-9_]*)'|\"([A-Za-z_][A-Za-z0-9_]*)\"|(\\?)"
                               r"([A-Za-z_][A-Za-z0-9_]*))(?=[ \t;&|)<>]|$)")


def heredoc_lines(raw_lines: list[str], bodies: set[int] | None = None,
                  quoted_starts: set[int] | None = None, opened_starts: set[int] | None = None
                  ) -> tuple[set[int], int]:
    """(the indexes of the lines in the body of a heredoc whose delimiter is unquoted, so that its
    shell expands them; the index of the first line holding a ``<<`` whose delimiter cannot be
    established, or the number of lines when there is none). A ``<<`` in a quote left open before it
    on its line opens nothing; one after a ``#`` that starts a word (perhaps a comment) is not
    established."""
    expanding: set[int] = set()
    bodies = set() if bodies is None else bodies
    pending: list[tuple[str, bool, bool]] = []  # (delimiter, strip tabs, expands)
    idx = 0
    while idx < len(raw_lines):
        line = raw_lines[idx]
        idx += 1
        joined = idx >= 2 and raw_lines[idx - 2].endswith("\\")
        if not line.lstrip(" \t").startswith("#") or joined or (opened_starts and idx - 1 in opened_starts):
            for m in HEREDOC_AT.finditer(line):
                before = line[: m.start()]
                if quoted_starts and idx - 1 in quoted_starts:
                    return expanding, idx - 1  # its line starts inside a quote: not read
                if line.endswith("\\") or (idx >= 2 and raw_lines[idx - 2].endswith("\\")):
                    return expanding, idx - 1  # a command continued across lines: its redirects not read
                if re.search(r"(?:^|[ \t;&|()])#", before):
                    # Perhaps in a trailing comment, perhaps not (``$'\\' #'``): either reading
                    # could hide a real opener, so the heredoc is not established.
                    return expanding, idx - 1
                context = word_context(before)[1]
                if context == "?":
                    return expanding, idx - 1  # an unknown quote context: the opener not read
                if context:
                    continue  # in a quote: no heredoc opens here
                d = HEREDOC_DELIMITER.match(line, m.end())
                if d is None or "((" in before:
                    return expanding, idx - 1  # an arithmetic shift, or a delimiter not read
                quoted = d.group(2) is not None or d.group(3) is not None or d.group(4) == "\\"
                word = d.group(2) or d.group(3) or d.group(5)
                pending.append((word, d.group(1) == "-", not quoted))
        while pending:
            word, strip, expands = pending.pop(0)
            while idx < len(raw_lines):
                body = raw_lines[idx]
                idx += 1
                if (body.lstrip("\t") if strip else body) == word:
                    break
                if expands and body.endswith("\\"):
                    return expanding, idx - 1  # the shell joins this line to the next: the delimiter not read
                if HEREDOC_AT.search(body):
                    return expanding, idx - 1  # a heredoc inside a heredoc's body: its boundary not read
                bodies.add(idx - 1)
                if expands:
                    expanding.add(idx - 1)
    return expanding, len(raw_lines)


def quoted_line_starts(raw_lines: list[str], bodies: set[int]) -> tuple[set[int], set[int]]:
    """The indexes of the lines that start inside a quote opened on an earlier line: the file's
    code read left to right for quotes, backslashes, backquotes, ``$(`` and comments (as
    word_context reads a line), heredoc bodies (``bodies``) skipped; and those that start inside
    any context still open (a quote, ``$(``, ``(`` or ``${``), where a leading ``#`` is no comment."""
    inside: set[int] = set()
    opened: set[int] = set()
    stack: list[str] = []
    for idx, line in enumerate(raw_lines):
        if any(q in stack for q in ("'", '"', "`", "$'")):
            inside.add(idx)
        if stack:
            opened.add(idx)
        if idx in bodies:
            continue
        i, n = 0, len(line)
        word_start = True
        while i < n:
            ch = line[i]
            top = stack[-1] if stack else ""
            starts = word_start
            word_start = (not stack or top == "(") and ch in " \t;&|()"
            if top == "'":
                if ch == "'":
                    stack.pop()
            elif top == "$'":  # ANSI-C: a backslash escapes
                if ch == "\\":
                    i += 1
                elif ch == "'":
                    stack.pop()
            elif ch == "\\":
                i += 1
            elif top == '"':
                if ch == '"':
                    stack.pop()
                elif line[i : i + 2] == "$(":
                    stack.append("(")
                    i += 1
                elif ch == "`":
                    stack.append(ch)
            elif line[i : i + 2] == "$'":
                stack.append("$'")
                i += 1
            elif ch in "'\"":
                stack.append(ch)
            elif ch == "`":
                if top == "`":
                    stack.pop()
                else:
                    stack.append(ch)
            elif ch == "(":
                stack.append("(")
            elif line[i : i + 2] == "${":
                stack.append("{")
                i += 1
            elif ch == "}" and top == "{":
                stack.pop()
            elif ch == ")" and top == "(":
                stack.pop()
            elif ch == "#" and starts:
                break
            i += 1
    return inside, opened


@dataclass
class _Line:
    comment: bool  # a whole-line comment
    ann_start: int  # where an annotation on this line starts
    annotation: str | None  # the annotation's reason text, when the line holds one
    refused: list[Finding] = field(default_factory=lambda: [])


def judge_site(text: str, starts: list[int], ps_start: int, ps_end: int, enclose: str,
               expanding: bool, continued: bool = False) -> str | None:
    """None when the ``ps`` word is no site (nothing piped after it); else empty when the site is
    admitted, or why it is refused."""
    try:
        stages, end, expansion = read_pipeline(text, ps_end, enclose)
    except Unreadable as exc:
        return f"the pipe's end cannot be established: {exc}"
    if len(stages) < 2:
        return None
    if expanding:
        return "it stands in the body of a heredoc whose shell expands it before running it"
    if enclose in ("'", '"', "$'") or continued:
        return "it stands in a quoted string (an sh -c string runs it after another expansion)"
    if expansion:
        return f"the pipeline is not literal (a {expansion} outside single quotes)"
    found = NOT_LITERAL.search(text, ps_start, end)
    if found:
        return f"the pipeline is not literal ({found.group(0)!r})"
    return next((w for w in (judge_stage(text, starts, s) for s in stages[1:]) if w), "")


def scan_shell(path: str, text: str) -> FileResult:
    raw_lines = text.split("\n")
    starts: list[int] = []
    offset = 0
    for raw in raw_lines:
        starts.append(offset)
        offset += len(raw) + 1
    # Quote state and heredoc bodies depend on each other: a first reading of the quotes, with no
    # bodies skipped, makes a << on a line that starts inside a quote unestablished.
    bodies: set[int] = set()
    first_quoted, first_opened = quoted_line_starts(raw_lines, set())
    expanding, unestablished = heredoc_lines(raw_lines, bodies, first_quoted, first_opened)
    continued, opened = quoted_line_starts(raw_lines, bodies)
    lines: list[_Line] = []
    for idx, raw in enumerate(raw_lines):
        # In an expanding heredoc's body a leading # is data, and a substitution on it runs.
        # A line is plain when it starts in no open context, in no expanding heredoc's body, and
        # joined to no previous line by a backslash; only on a plain line is a leading # a comment
        # (elsewhere it is data, and what follows it runs). An annotation never shortens the
        # search: its line is searched whole, its own reason text included.
        plain = (idx not in expanding and idx not in opened and idx < unestablished
                 and not (idx and raw_lines[idx - 1].endswith("\\")))
        comment = plain and raw.lstrip(" \t").startswith("#")
        ann = ANNOTATION_AT.search(raw)
        lines.append(_Line(comment, ann.start() if ann else 0, ann.group(1) if ann else None))

    admitted = 0
    for idx, raw in enumerate(raw_lines):
        line = lines[idx]
        if line.comment:
            continue
        code = raw
        for match in PS_WORD.finditer(code):
            is_code, enclose = word_context(code[: match.start()], idx in expanding)
            if not is_code:
                continue
            end = match.end()
            if enclose in ("'", '"', "$'") and code[match.start() - len(enclose) : match.start()] == enclose \
                    and code[end : end + 1] == enclose[-1]:
                # A quoted command word ("/bin/ps", $'ps'), not a quoted script: its quote closes the word.
                is_code, enclose = word_context(code[: match.start() - len(enclose)], idx in expanding)
                end += 1
            if enclose == "?":
                # The quote context is unknown: a site under any reading of it is refused.
                readings = [judge_site(text, starts, starts[idx] + match.start(), starts[idx] + end, e,
                                       idx in expanding, idx in continued) for e in ("", '"', "'")]
                why: str | None = None
                if any(r is not None for r in readings):
                    why = "a ${...} inside double quotes before it on its line makes its quote context unknown"
            elif idx >= unestablished:
                why = (f"it follows a heredoc (line {unestablished + 1}) whose delimiter cannot be"
                                   " established")
            else:
                why = judge_site(text, starts, starts[idx] + match.start(), starts[idx] + end, enclose,
                                 idx in expanding, idx in continued)
            if why is None:
                continue  # nothing piped: no site
            if not why:
                admitted += 1
                continue
            line.refused.append(Finding(path, idx + 1, match.start() + 1, f"refused ps pipe: {why} (ludics#926)"))

    findings: list[Finding] = []
    annotated = 0
    governs: dict[int, int] = {}  # annotation line -> the line it governs
    for idx, line in enumerate(lines):
        if line.annotation is None:
            continue
        target = idx
        if line.comment:
            target = idx + 1
            while target < len(lines) and lines[target].comment:
                target += 1
        governs[idx] = target
    used: set[int] = set()
    for idx, line in enumerate(lines):
        if not line.refused:
            continue
        marks = [a for a, t in governs.items() if t == idx and REASON.search(lines[a].annotation or "")]
        if len(line.refused) == 1 and marks:
            used.add(marks[-1])
            annotated += 1
            continue
        findings.extend(line.refused)
    for a in sorted(governs):
        if a in used:
            continue
        col = lines[a].ann_start + 1
        if not REASON.search(lines[a].annotation or ""):
            findings.append(Finding(path, a + 1, col, f"refused annotation: {ANNOTATION} gives no reason"))
        else:
            findings.append(Finding(path, a + 1, col,
                                    f"refused annotation: {ANNOTATION} admits no refused ps pipe (one per line)"))
    findings.sort(key=lambda f: (f.line, f.col))
    return FileResult(tuple(findings), admitted, annotated)

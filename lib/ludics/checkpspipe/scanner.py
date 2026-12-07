"""Refuse a ``ps`` pipe whose consumer may stop reading while ``ps`` still writes (ludics#926).

An awk that ``exit``s at its first match closes the pipe's read end; once the process table
outgrows the pipe buffer, ``ps`` is still writing, dies of SIGPIPE, and ``set -o pipefail`` turns
the pipeline's status into 141. It shows only on a busy box: #917 fixed the one instance, a probe
that ``test-post-merge-cleanup.sh`` sources into its pipefail runner.

RECOGNISED FORMS (CLOSED). A fail-closed allowlist: every ``ps`` pipe (below) in a judged file is a
SITE, and it is refused unless every stage after ``ps`` is one of these consumers -- each reads
its input to the end -- with no redirect that replaces its fd 0 (any redirect of an explicit fd
0 -- an unquoted number, ``'2'>f`` being a word -- and ``<``, ``<<``, ``<&`` and ``<>`` with
none, and a move ``N<&0-``, fd numbers read by value), no file operand (only ``-``, the pipe,
where the command takes files), a literal command word, and the word rules over EVERY word of
the stage (the assignments and ``command``/``env``/``exec`` before the command, the command word,
its arguments, its redirect targets): no word that may split (an unquoted expansion, ``"$@"``, a
pathname or brace pattern), and, in an unquoted heredoc's body or a double-quoted string, no ``$``
expansion or backtick in any word after an even run of
backslashes, since the enclosing shell expands those first. In an unquoted heredoc's body an
escaped ``\\$`` or ``\\``` outside single quotes is live too, in the code the heredoc writes:
its word counts as an expansion (unquoted, one that may split):

  1. ``awk`` (``gawk``, ``mawk``, ``nawk``) whose options are only ``-v``/``-F`` (attached or with
     their operand, or ``--assign``/``--field-separator``) and ``--``, no word of them an unquoted
     expansion or a ``"$@"`` (either may become several words), whose program operand is one
     literal word -- quoted pieces with no ``$`` or backtick expansion outside single quotes --
     and whose later operands are literal ``NAME=value`` assignments or ``-``. The program, read
     both as written and with its ``\\``-newlines removed (each reading must pass), must hold a
     rule other than ``BEGIN`` (a main rule or ``END``: with none awk never reads), no ``exit``
     and no ``nextfile`` outside an ``END`` block, no ``ARGV``/``ARGC`` and no ``close("-")``/
     ``close("/dev/stdin")`` (each points the input elsewhere), and no gawk ``@`` syntax
     (``@include``, ``@load``, ``@/regex/``), which is not read. It is lexed for its strings,
     comments and regex literals (a ``/`` starts one where an operand cannot end: after nothing,
     an operator, ``/`` included, ``(``, ``,``, ``{``, ``}``, ``;``, a newline or ``print``/
     ``printf``/``return``; a bracket expression, with its ``[:class:]``s, is read whole), and its
     braces must balance. The lexer cannot hide what decides the verdict: an ``exit`` or
     ``nextfile`` word, or a brace, anywhere in the program's text that it did not read as code
     (in a string, regex or comment, ``print "exit"`` too) refuses the program. An ``exit`` in
     ``BEGIN``, in a pattern's action, in a ``function`` (or gawk's ``func``) or in ``ENDFILE`` is
     refused, ``exit`` read as a whole identifier.
  2. ``cat``, ``cut``, ``uniq`` and ``wc`` with no operand but ``-``, and ``tr``, which reads no
     file, each with only its allowlisted short options: ``cat -u``; ``cut -n -s`` and ``-b -c
     -d -f`` with their operand; ``tr -c -C -d -s``; ``uniq -c -d -i -u`` and ``-f -s -w`` with
     their operand; ``wc -c -l -m -w``. A long option (``--help``, ``--files0-from=``), any other
     letter, and any expansion among the words -- quoted (it may become an option) or unquoted,
     a pathname or brace pattern included (it may become several words) -- are refused.
  3. ``sed`` whose argument words are literal, hold no ``q`` and no ``Q`` character at all (a
     ``q`` in a regex is refused with the command: the annotation admits it), whose options are
     only ``-n``, ``-E``, ``-r`` and ``-e`` with its script (no ``-f`` script file, no ``-l``,
     ``-i`` or long option), that give no file operand after the script, and that hold no
     unescaped ``$`` expansion or backtick when they stand in an unquoted heredoc or a
     double-quoted string (form 1's expansion rule).

  Any other consumer -- ``head``, ``grep`` (``-q``, ``-m``, ``-l`` stop reading), ``sort -c``, a
  ``while read`` loop, a subshell, a function -- is refused, and so is a pipe the lexer cannot
  read (a quote that never closes, a ``|`` with no command after it). The reviewed escape is an
  annotation ``# ps-pipe-ok: <reason>`` on the site's line or in the run of whole-line comments
  directly above it, with no quote character after it on its line and a reason of a word of two
  letters or more. It admits ONE refused site: over a line with two refused sites it admits
  neither, and an annotation that admits no site, or gives no reason, is itself refused. Another
  safe spelling is the annotation's to admit, not a reason to widen the grammar.

What is a site. Every ``ps`` word -- ``ps`` (or ``/path/ps``) after the line's start, a blank or
one of ``;&|(){}``, a backtick, a quote or ``!``, and before a blank, ``;&|)``, a backtick, a quote
or the line's end -- outside a comment, in command position or not (``echo ps | head`` is a site,
the annotation's to admit), with a ``|`` after it in its pipe. A quoted string or a heredoc body
is code once something runs it (#917's instance was in a heredoc), so every line but a whole-line
comment (first non-blank ``#``) is searched, and the line before the word is read for its quotes,
backslashes, ``$(``...``)`` (``\\$(`` too, a heredoc's spelling of it) and a ``#`` that starts a
word (after an unescaped, unquoted blank or operator): a word in a trailing comment is no site,
and a quote or backtick left open before ``ps`` on its line closes the pipe (one opened on an
earlier line is not seen), unless a quote quotes the ``ps`` word alone (``"/bin/ps"``). Inside the quote that
closes the pipe, the other quote character quotes only when it closes first (an ``sh -c`` string's
program), and is a character otherwise (an apostrophe in prose). From the word the pipe is lexed
as shell: blanks split words, quotes are removed (a quote may span lines), a ``\\``-newline is
removed (joining the words around it), a newline after a ``|`` continues the pipe, ``$(...)``,
``${...}``, ``<(...)``, ``>(...)`` and a backtick substitution that opens in the pipe are one
opaque expansion each, redirections and their targets are dropped (the fd 0 ones noted; ``>&-``
has no target), and ``||``, ``&&``, ``;``, ``&``, ``)``, an enclosing backtick, a comment or a
newline ends it. A heredoc opens (for the expansion rule of form 1) at a ``<<`` in code: not in a
comment, nor in a quote left open before it on its line. A ``<<`` in arithmetic
(``$((1 << 2))``) reads as one too, which can only refuse more (the annotation's to admit).

Judged: every judged shell file, whether or not it sets pipefail itself (a sourced file runs
under its sourcer's pipefail, as #917's probe did), test suites included (#917's instance was in
one). Deliberately not read: Python (no ``ps`` pipe through a shell there today), Markdown, YAML
(a workflow ``run:`` step), PowerShell; a pipe that reaches ``ps`` through a function or a
variable (``procs | awk``); ``ps`` output read back from a file or a variable; and whether a
consumer's early stop is reachable at all (a ``ps -p PID`` prints a line or two) -- that is the
annotation's reason to give.
"""

import re
import shlex
from dataclasses import dataclass, field

ANNOTATION = "# ps-pipe-ok:"

PS_WORD = re.compile(r"(?<![^ \t;&|(){}`'\"!])(?:[\w.+-]*/)*ps(?=[ \t;&|)`'\"]|$)")
MANY_WORDS = re.compile(r"\$@|\$\{@|\[@\]")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^ \t;&|()<>`'\"]*")

ANNOTATION_AT = re.compile(r"(?:^|(?<=[ \t]))" + re.escape(ANNOTATION) + r"([^'\"`]*)$")
REASON = re.compile(r"[A-Za-z]{2,}")

AWKS = frozenset(("awk", "gawk", "mawk", "nawk"))
AWK_STOPS = frozenset(("exit", "nextfile"))
AWK_CLOSES_STDIN = re.compile(r"[ \t]*\([ \t]*\"(?:-|/dev/stdin)\"")
AWK_FUNCTION = frozenset(("function", "func"))  # gawk reads `func` as `function`
AWK_STOP_WORD = re.compile(r"(?<![A-Za-z0-9_])(?:exit|nextfile)(?![A-Za-z0-9_])")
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
    literal: bool  # no $ or backtick expansion outside single quotes
    bare: bool = False  # an unquoted expansion, or "$@": it may become zero or several words


@dataclass
class Stage:
    words: list[Word] = field(default_factory=lambda: [])
    targets: list[Word] = field(default_factory=lambda: [])  # redirect targets: no argument, same word rules
    stdin_elsewhere: bool = False  # a redirect gives fd 0 something other than the pipe


class Unreadable(Exception):
    pass


def word_context(prefix: str) -> tuple[bool, str]:
    """Whether a word after ``prefix`` (its line before it) stands outside a comment, and the quote
    or backtick left open before it on its line (empty for none)."""
    stack: list[str] = []  # open contexts: "'", '"', "`", "(" (a subshell or a $( ))
    i, n = 0, len(prefix)
    word_start = True  # after an unescaped, unquoted blank or operator (or the line's start)
    while i < n:
        ch = prefix[i]
        top = stack[-1] if stack else ""
        starts = word_start
        word_start = (not stack or stack[-1] == "(") and ch in " \t;&|()"
        if ch == "\\" and prefix[i + 1 : i + 3] == "$(" and top != "'":
            i += 1  # a heredoc's \$( is a $( once the heredoc runs
            ch = "$"
        opens_subst = ch == "$" and prefix[i + 1 : i + 2] == "("
        if top == "'":
            if ch == "'":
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
        elif ch == "#" and starts:
            return False, ""
        i += 1
    top = stack[-1] if stack else ""
    return True, top if top in ("'", '"', "`") else ""


def _skip_opaque(text: str, i: int, open_ch: str, close_ch: str) -> int:
    """From ``text[i]`` (an ``open_ch`` after ``$``), the offset just past its matching ``close_ch``."""
    depth = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "'" and open_ch == "(":
            j = text.find("'", i + 1)
            if j < 0:
                break
            i = j + 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise Unreadable(f"a ${open_ch}...{close_ch} that does not close")


def _dq_end(text: str, i: int) -> int:
    """The offset of the double quote that closes the one at ``text[i]``, or -1."""
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == '"':
            return j
        j += 1
    return -1


def _sq_end(text: str, i: int) -> int:
    """The offset of the next single quote after ``text[i]``, or the text's length."""
    j = text.find("'", i + 1)
    return len(text) if j < 0 else j


def read_pipeline(text: str, pos: int, enclose: str, heredoc: bool = False) -> list[Stage]:
    """The stages of the pipe whose ``ps`` word ends at ``pos`` (stage 0 holds ``ps``'s own
    arguments). Raises Unreadable. ``heredoc``: the pipe is an unquoted heredoc's body, whose
    ``\\$`` and ``\\``` become a live ``$`` and backtick in the code the heredoc writes, outside
    single quotes."""
    stages: list[Stage] = [Stage()]
    n = len(text)
    i = pos
    buf: list[str] | None = None
    start = 0
    literal = True
    bare = False
    drop_next = False
    dup_target = False  # the word to drop is a descriptor duplication's (`3<&0-` moves fd 0)

    def begin() -> None:
        nonlocal buf, start, literal, bare
        if buf is None:
            buf, start, literal, bare = [], i, True, False

    def flush() -> None:
        nonlocal buf, drop_next
        if buf is None:
            return
        if drop_next:
            if dup_target and re.fullmatch(r"0+-", "".join(buf)):
                stages[-1].stdin_elsewhere = True  # fd 0 moved away, and closed
            stages[-1].targets.append(Word("".join(buf), start, i, literal, bare))
            drop_next = False
        else:
            stages[-1].words.append(Word("".join(buf), start, i, literal, bare))
        buf = None

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in " \t":
            flush()
            i += 1
        elif ch == "\\":
            if nxt != "\n":  # a \-newline is removed, joining the words around it
                begin()
                assert buf is not None
                buf.append(nxt)
                if heredoc and nxt in "$`":
                    literal, bare = False, True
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
            if enclose == "'":
                break
            j = text.find("'", i + 1)
            if enclose == '"' and not 0 <= j < _dq_end(text, i):
                # Inside the enclosing double quote a ' that does not close before it is an
                # apostrophe, not a quote.
                begin()
                assert buf is not None
                buf.append(ch)
                i += 1
                continue
            if j < 0:
                raise Unreadable("a single quote that does not close")
            begin()
            assert buf is not None
            buf.append(text[i + 1 : j])
            i = j + 1
        elif ch == '"':
            if enclose == '"':
                break
            j = _dq_end(text, i)
            if enclose == "'" and not 0 <= j < _sq_end(text, i):
                begin()  # inside the enclosing single quote: a lone " is a character
                assert buf is not None
                buf.append(ch)
                i += 1
                continue
            if j < 0:
                raise Unreadable("a double quote that does not close")
            begin()
            assert buf is not None
            k = i + 1
            while k < j:
                if text[k] == "\\" and k + 1 < j:
                    if heredoc and text[k + 1] in "$`":
                        literal = False  # live in the double quotes the heredoc writes
                    if text[k + 1] in '$`"\\':
                        buf.append(text[k + 1])
                    elif text[k + 1] != "\n":
                        buf.append(text[k : k + 2])
                    k += 2
                    continue
                if text[k] in "$`":
                    literal = False
                buf.append(text[k])
                k += 1
            if MANY_WORDS.search(text[i + 1 : j]):
                bare = True  # "$@" and "${a[@]}" are as many words as there are elements
            i = j + 1
        elif ch == "`":
            if enclose == "`":
                break
            j = i + 1  # it opens a substitution: one opaque word up to its closing backtick
            while j < n and text[j] != "`":
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                raise Unreadable("a backtick that does not close")
            begin()
            assert buf is not None
            buf.append(text[i : j + 1])
            literal, bare = False, True
            i = j + 1
        elif ch == "$" and nxt in "({":
            begin()
            assert buf is not None
            j = _skip_opaque(text, i + 1, nxt, ")" if nxt == "(" else "}")
            buf.append(text[i:j])
            literal, bare = False, True
            i = j
        elif ch == "$":
            begin()
            assert buf is not None
            buf.append(ch)
            literal, bare = False, True
            i += 1
        elif ch == "|":
            flush()
            if nxt == "|":
                break
            if not stages[-1].words and len(stages) > 1:
                raise Unreadable("a | with no command before it")
            stages.append(Stage())
            i += 2 if nxt == "&" else 1
        elif ch in "<>" and nxt == "(":
            begin()  # a process substitution <(...) or >(...): one opaque word
            assert buf is not None
            j = _skip_opaque(text, i + 1, "(", ")")
            buf.append(text[i:j])
            literal, bare = False, True
            i = j
        elif ch in "<>" or (ch == "&" and nxt == ">"):
            fd = ""
            if buf is not None and text[start:i].isdigit():
                fd = text[start:i]
                buf = None  # the redirect's file descriptor (unquoted digits only: '2'>f is a word)
            flush()
            if (fd and int(fd) == 0) or (ch == "<" and not fd):
                stages[-1].stdin_elsewhere = True  # <file, <&3, 0>&3, 0<>f: fd 0 is not the pipe
            i += 1
            while i < n and text[i] in "<>&":
                i += 1
            closes = i < n and text[i] == "-" and text[i - 1] == "&"
            if i < n and text[i] in "|-" and text[i - 1] in ">&":
                i += 1
            drop_next = not closes  # `>&-` closes the fd: no target word follows
            dup_target = text[i - 1] == "&"
        elif ch in ";&)":
            break
        elif ch == "(":
            flush()
            stages[-1].words.append(Word("(", i, i + 1, True))
            i += 1
        else:
            begin()
            assert buf is not None
            buf.append(ch)
            if ch in "*?[{":
                bare = True  # a pathname or brace expansion may become several words
            i += 1
    else:
        flush()
    flush()
    if len(stages) > 1 and not stages[-1].words:
        raise Unreadable("a | with no command after it")
    return stages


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
        if ch == "@":
            raise Unreadable("gawk's @ syntax (@include, @load, @/regex/) is not read")
        ident = AWK_IDENT.match(prog, i)
        if ident:
            word = ident.group(0)
            if word in AWK_STOPS:
                seen_stops += 1
                if not (blocks and blocks[-1]):
                    stops.append(i)
            if word in ("ARGV", "ARGC") and not why:
                why = f"awk's program names {word}, which can point its input away from the pipe"
            if word == "close" and AWK_CLOSES_STDIN.match(prog, ident.end()) and not why:
                why = "awk's program closes its standard input"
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
    against its allowlist: short options only, each letter in ``flags`` or ``with_operand`` (whose
    letter takes the rest of its word or else the next word); ``--`` ends the options. Any long
    option (``--help``, ``--files0-from=``) or other letter is refused, before an operand or after
    it (GNU reads options there too)."""
    letters: list[str] = []
    operands: list[Word] = []
    i = 0
    while i < len(args):
        word = args[i].text
        i += 1
        if word == "--":
            operands.extend(args[i:])
            break
        if not word.startswith("-") or word == "-":
            operands.append(args[i - 1])
            continue
        if word.startswith("--") or not args[i - 1].literal:
            return f"{name} option {shlex.quote(word)} is not one this scanner reads", letters, operands
        for k, letter in enumerate(word[1:], start=1):
            if letter in with_operand:
                letters.append(letter)
                i += 1 if k == len(word) - 1 else 0
                break
            if letter not in flags:
                return f"{name} option -{letter} is not one this scanner reads", letters, operands
            letters.append(letter)
    return "", letters, operands


def _stdin_only(name: str, operands: list[Word]) -> str:
    """Empty when every operand is ``-`` (the pipe); else why the stage reads something else."""
    other = next((w for w in operands if w.text != "-" or not w.literal), None)
    if other is None:
        return ""
    return f"{name} reads the operand {shlex.quote(other.text)}, not only the pipe"


EXPANSION_AT = re.compile(r"\$[A-Za-z0-9_{(@*#?$!-]|`")


def expands_in_enclosing(raw: str) -> bool:
    """Whether ``raw`` (a word's source text) holds a ``$`` expansion or backtick that an
    enclosing heredoc or double-quoted string expands: one after an even run of backslashes."""
    for m in EXPANSION_AT.finditer(raw):
        k = m.start()
        while k > 0 and raw[k - 1] == "\\":
            k -= 1
        if (m.start() - k) % 2 == 0:
            return True
    return False



def judge_awk(text: str, starts: list[int], args: list[Word]) -> str:
    """Empty when the awk stage is admitted (form 1); else why not."""
    i = 0
    while i < len(args):
        opt = args[i].text
        if opt == "--":
            i += 1
            break
        if opt in ("-v", "-F", "--assign", "--field-separator"):
            i += 2
            continue
        if opt.startswith(("-v", "-F", "--assign=", "--field-separator=")):
            i += 1
            continue
        if opt.startswith("-") and opt != "-":
            return f"awk option {shlex.quote(opt)} is not one this scanner reads"
        break
    if i >= len(args):
        return "awk has no program operand"
    bare = next((w for w in args[: i + 1] if w.bare), None)
    if bare is not None:
        return f"awk's word {shlex.quote(bare.text)} is an unquoted expansion, which may split into the program"
    prog = args[i]
    if not prog.literal:
        return "awk's program is not a literal (an expansion outside single quotes)"
    rest = next((w for w in args[i + 1 :] if w.bare or not (w.text == "-" or ASSIGNMENT.fullmatch(w.text))), None)
    if rest is not None:
        return f"awk reads the operand {shlex.quote(rest.text)}, not only the pipe"
    # Read both as written and with its \-newlines removed, and admitted only when both admit it:
    # a heredoc writes `ex\<newline>it` as `exit`, while a \-newline in an awk comment does not
    # continue the comment.
    for source in (prog.text, prog.text.replace("\\\n", "")):
        why = _judge_awk_source(text, starts, prog, source)
        if why:
            return why
    return ""


def _judge_awk_source(text: str, starts: list[int], prog: Word, source: str) -> str:
    try:
        scan = scan_awk(source)
    except Unreadable as exc:
        return f"awk's program cannot be read: {exc}"
    if scan.stops:
        where = ""
        if source == prog.text and text[prog.start : prog.end] == "'" + prog.text + "'":
            line, col = _line_col(starts, prog.start + 1 + scan.stops[0])
            where = f" at {line}:{col}"
        word = "nextfile" if source.startswith("nextfile", scan.stops[0]) else "exit"
        return f"awk's {word}{where} stands outside END, so awk may stop reading while ps writes"
    if scan.why:
        return scan.why
    if not scan.reads:
        return "awk's program has no rule but BEGIN, so awk never reads its input"
    return ""


def judge_sed(text: str, args: list[Word], expands: bool) -> str:
    if any(not w.literal or w.bare for w in args):
        return "sed's arguments are not literal (an expansion, or a pathname or brace pattern)"
    if expands and any(expands_in_enclosing(text[w.start : w.end]) for w in args):
        return ("sed's arguments stand in an unquoted heredoc or a double-quoted string, whose $ or"
                " backtick expands before sed reads them")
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


def judge_stage(text: str, starts: list[int], stage: Stage, expands: bool) -> str:
    """Empty when the stage reads all of its input (a recognised form); else why not.

    The word rules hold for EVERY word of the stage -- the assignments and ``command``/``env``/
    ``exec`` before the command, the command word, its arguments -- so that no word decides the
    command or its operands behind the scanner's back: none may split (an unquoted expansion,
    ``"$@"``, a pathname or brace pattern), none may hold an enclosing shell's expansion, and the
    command word is literal."""
    words = stage.words
    split = next((w for w in [*words, *stage.targets] if w.bare), None)
    if split is not None:
        return f"the word {shlex.quote(split.text)} may become several words"
    if expands:
        # Form 1's expansion rule for every word: the enclosing shell expands these first.
        expanded = next((w for w in [*words, *stage.targets] if expands_in_enclosing(text[w.start : w.end])), None)
        if expanded is not None:
            return (f"the word {shlex.quote(expanded.text)} stands in an unquoted heredoc or a"
                    " double-quoted string, whose $ or backtick expands before the command runs")
    k = 0
    while k < len(words) and (words[k].text in ("command", "env", "exec") or ASSIGNMENT.fullmatch(words[k].text)):
        k += 1
    if k >= len(words):
        return "a stage with no command"
    if not words[k].literal:
        return f"the command word {shlex.quote(words[k].text)} is an expansion"
    name = words[k].text.rsplit("/", 1)[-1]
    args = words[k + 1 :]
    shown = shlex.quote(name)
    if stage.stdin_elsewhere:
        return f"{shown} has its input redirected away from the pipe"
    if name in AWKS:
        return judge_awk(text, starts, args)
    if name == "sed":
        return judge_sed(text, args, expands)
    if name in FULL_READERS:
        dynamic = next((w for w in args if w.bare or not w.literal), None)
        if dynamic is not None:
            return (f"{name}'s word {shlex.quote(dynamic.text)} is an expansion, which may become an option"
                    " or several words")
        flags, with_operand = FULL_READERS[name]
        why, _letters, operands = _read_options(name, args, flags, with_operand)
        if why or name == "tr":
            return why  # tr reads no file: its operands are sets
        return _stdin_only(name, operands)
    return f"{shown} is not a consumer this scanner knows to read all of its input"


HEREDOC_OP = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|(\\?)([^ \t;&|()<>'\"\n]+))")


def unquoted_heredoc_lines(raw_lines: list[str]) -> set[int]:
    """The indexes of the lines in the body of a heredoc whose delimiter is unquoted (so ``$``
    and backticks expand in it). An operator counts only in code: not in a comment, and not in a
    quote left open before it on its line (a quote opened on an earlier line is not seen)."""
    out: set[int] = set()
    pending: list[tuple[str, bool, bool]] = []  # (delimiter, strip tabs, expands)
    idx = 0
    while idx < len(raw_lines):
        line = raw_lines[idx]
        idx += 1
        if not line.lstrip(" \t").startswith("#"):
            for m in HEREDOC_OP.finditer(line):
                if word_context(line[: m.start()]) != (True, ""):
                    continue  # in a comment or a quote: no heredoc opens here
                quoted = m.group(2) is not None or m.group(3) is not None or m.group(4) == "\\"
                word = m.group(2) if m.group(2) is not None else m.group(3) if m.group(3) is not None else m.group(5)
                pending.append((word, m.group(1) == "-", not quoted))
        while pending:
            word, strip, expands = pending.pop(0)
            while idx < len(raw_lines):
                body = raw_lines[idx]
                idx += 1
                if (body.lstrip("\t") if strip else body) == word:
                    break
                if expands:
                    out.add(idx - 1)
    return out


@dataclass
class _Line:
    comment: bool  # a whole-line comment
    code_end: int  # where an annotation on this line starts (its length when none)
    annotation: str | None  # the annotation's reason text, when the line holds one
    refused: list[Finding] = field(default_factory=lambda: [])


def scan_shell(path: str, text: str) -> FileResult:
    raw_lines = text.split("\n")
    starts: list[int] = []
    offset = 0
    for raw in raw_lines:
        starts.append(offset)
        offset += len(raw) + 1
    lines: list[_Line] = []
    for raw in raw_lines:
        comment = raw.lstrip(" \t").startswith("#")
        ann = ANNOTATION_AT.search(raw)
        lines.append(_Line(comment, ann.start() if ann else len(raw), ann.group(1) if ann else None))

    expanding = unquoted_heredoc_lines(raw_lines)
    admitted = 0
    for idx, raw in enumerate(raw_lines):
        line = lines[idx]
        if line.comment:
            continue
        code = raw[: line.code_end]
        for match in PS_WORD.finditer(code):
            is_code, enclose = word_context(code[: match.start()])
            if not is_code:
                continue
            end = match.end()
            if enclose in ("'", '"') and code[match.start() - 1 : match.start()] == enclose == code[end : end + 1]:
                # A quoted command word ("/bin/ps"), not a quoted script: its quote closes the word.
                is_code, enclose = word_context(code[: match.start() - 1])
                end += 1
            try:
                stages = read_pipeline(text, starts[idx] + end, enclose, idx in expanding)
                if len(stages) < 2:
                    continue  # nothing piped: no site
                expands = idx in expanding or enclose == '"'
                why = next((w for w in (judge_stage(text, starts, s, expands) for s in stages[1:]) if w), "")
            except Unreadable as exc:
                why = f"the pipe cannot be read: {exc}"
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
        col = lines[a].code_end + 1
        if not REASON.search(lines[a].annotation or ""):
            findings.append(Finding(path, a + 1, col, f"refused annotation: {ANNOTATION} gives no reason"))
        else:
            findings.append(Finding(path, a + 1, col,
                                    f"refused annotation: {ANNOTATION} admits no refused ps pipe (one per line)"))
    findings.sort(key=lambda f: (f.line, f.col))
    return FileResult(tuple(findings), admitted, annotated)

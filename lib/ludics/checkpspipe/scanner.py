"""Refuse a ``ps`` pipe whose consumer may stop reading while ``ps`` still writes (ludics#926).

An awk that ``exit``s at its first match closes the pipe's read end; once the process table
outgrows the pipe buffer, ``ps`` is still writing, dies of SIGPIPE, and ``set -o pipefail`` turns
the pipeline's status into 141. It shows only on a busy box: #917 fixed the one instance, a probe
that ``test-post-merge-cleanup.sh`` sources into its pipefail runner.

RECOGNISED FORMS (CLOSED). A fail-closed allowlist: every ``ps`` pipe (below) in a judged file is a
SITE, and it is refused unless every stage after ``ps`` is one of these consumers -- each reads
its input to the end -- with no redirect of its fd 0 (``<``, ``0<``, ``<<``, ``<&``) and no file
operand (only ``-``, the pipe, where the command takes files):

  1. ``awk`` (``gawk``, ``mawk``, ``nawk``) whose options are only ``-v``/``-F`` (attached or with
     their operand, or ``--assign``/``--field-separator``) and ``--``, no word of them an unquoted
     expansion (which may split), whose program operand is one literal word -- quoted pieces with
     no ``$`` or backtick expansion outside single quotes; in an unquoted heredoc's body, no
     unescaped ``$`` expansion or backtick in it at all, since the heredoc expands those first --
     in which no ``exit`` and no ``nextfile`` stands outside an ``END`` block, and whose later
     operands are literal ``NAME=value`` assignments or ``-``. The program is lexed for its
     strings, comments and regex literals (a ``/`` starts one where an operand cannot end: after
     nothing, an operator, ``(``, ``,``, ``{``, ``}``, ``;``, a newline or ``print``/``printf``/
     ``return``; a bracket expression, with its ``[:class:]``s, is read whole), and its braces must
     balance. An ``exit`` in ``BEGIN``, in a pattern's action, in a ``function`` or in ``ENDFILE``
     is refused, ``exit`` read as a whole identifier.
  2. ``cat``, ``cut``, ``uniq`` and ``wc`` with no operand but ``-`` (their operand-taking options
     ``cut -b/-c/-d/-f`` and ``uniq -f/-s/-w`` read as such), and ``tr``, which reads no file.
  3. ``sed`` whose argument words are literal, hold no ``q`` and no ``Q`` character at all (a
     ``q`` in a regex is refused with the command: the annotation admits it), name no script
     file (``-f``, ``--file``), and give no file operand after the script.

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
word: a word in a trailing comment is no site, and a quote left open before ``ps`` on its line
closes the pipe (a quote opened on an earlier line is not seen). From the word the pipe is lexed
as shell: blanks split words, quotes are removed (a quote may span lines), ``\\``-newline joins
lines, a newline after a ``|`` continues the pipe, ``$(...)`` and ``${...}`` are one opaque
expansion, redirections and their targets are dropped, and ``||``, ``&&``, ``;``, ``&``, ``)``, a
backtick, a comment or a newline ends it.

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
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^ \t;&|()<>`'\"]*")

ANNOTATION_AT = re.compile(r"(?:^|(?<=[ \t]))" + re.escape(ANNOTATION) + r"([^'\"`]*)$")
REASON = re.compile(r"[A-Za-z]{2,}")

AWKS = frozenset(("awk", "gawk", "mawk", "nawk"))
AWK_STOPS = frozenset(("exit", "nextfile"))
AWK_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
AWK_NUMBER = re.compile(r"[0-9.]+(?:[eE][-+]?[0-9]+)?")
# After one of these an awk `/` opens a regex; after anything else (an operand) it divides.
AWK_REGEX_AFTER = frozenset(("", "(", ",", "{", "}", ";", "\n", "!", "~", "&&", "||", "?", ":", "=",
                             "==", "!=", "<", "<=", ">", ">=", "+", "-", "*", "%", "^", "in"))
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
    bare: bool = False  # an expansion outside every quote: it may split into words or glob


@dataclass
class Stage:
    words: list[Word] = field(default_factory=lambda: [])
    stdin_elsewhere: bool = False  # a redirect gives fd 0 something other than the pipe


class Unreadable(Exception):
    pass


def word_context(prefix: str) -> tuple[bool, str]:
    """Whether a word after ``prefix`` (its line before it) stands outside a comment, and the quote
    left open before it on its line (empty for none)."""
    stack: list[str] = []  # open contexts: "'", '"', "(" (a subshell or a $( ))
    i, n = 0, len(prefix)
    while i < n:
        ch = prefix[i]
        top = stack[-1] if stack else ""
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
        elif ch in "'\"":
            stack.append(ch)
        elif opens_subst or ch == "(":
            stack.append("(")
            i += 1 if opens_subst else 0
        elif ch == ")" and top == "(":
            stack.pop()
        elif ch == "#" and (i == 0 or prefix[i - 1] in " \t;&|()"):
            return False, ""
        i += 1
    top = stack[-1] if stack else ""
    return True, top if top in ("'", '"') else ""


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


def read_pipeline(text: str, pos: int, enclose: str) -> list[Stage]:
    """The stages of the pipe whose ``ps`` word ends at ``pos`` (stage 0 holds ``ps``'s own
    arguments). Raises Unreadable."""
    stages: list[Stage] = [Stage()]
    n = len(text)
    i = pos
    buf: list[str] | None = None
    start = 0
    literal = True
    bare = False
    drop_next = False

    def begin() -> None:
        nonlocal buf, start, literal, bare
        if buf is None:
            buf, start, literal, bare = [], i, True, False

    def flush() -> None:
        nonlocal buf, drop_next
        if buf is None:
            return
        if drop_next:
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
            i = j + 1
        elif ch == "`":
            break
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
        elif ch in "<>" or (ch == "&" and nxt == ">"):
            fd = ""
            if buf is not None and "".join(buf).isdigit():
                fd = "".join(buf)
                buf = None  # the redirect's file descriptor
            flush()
            if ch == "<" and fd in ("", "0"):
                stages[-1].stdin_elsewhere = True
            i += 1
            while i < n and text[i] in "<>&":
                i += 1
            if i < n and text[i] in "|-" and text[i - 1] in ">&":
                i += 1
            drop_next = True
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
            i += 1
    else:
        flush()
    flush()
    if len(stages) > 1 and not stages[-1].words:
        raise Unreadable("a | with no command after it")
    return stages


def awk_stops_outside_end(prog: str) -> list[int]:
    """Offsets in ``prog`` of each ``exit``/``nextfile`` outside an END block. Raises Unreadable.

    A block is END's when the tokens at depth 0 since the last block, newline or ``;`` are the one
    identifier ``END``; a block nested in one is END's too."""
    stops: list[int] = []
    blocks: list[bool] = []  # per open brace: inside END
    head: list[str] = []  # the tokens at depth 0 since the last block, newline or `;`
    prev = ""  # the last significant token, for the regex/division call
    n = len(prog)
    i = 0

    def token(tok: str, after: str) -> None:
        nonlocal prev
        if not blocks:
            head.append(tok)
        prev = after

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
            if word in AWK_STOPS and not (blocks and blocks[-1]):
                stops.append(i)
            i = ident.end()
            token(word, "in" if word == "in" else word if word in AWK_REGEX_KEYWORDS else "operand")
            continue
        number = AWK_NUMBER.match(prog, i)
        if number and number.group(0) != ".":
            i = number.end()
            token("number", "operand")
            continue
        if ch == "{":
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
                head.clear()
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
    return stops


def _line_col(starts: list[int], offset: int) -> tuple[int, int]:
    lo, hi = 0, len(starts) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if starts[mid] <= offset:
            lo = mid
        else:
            hi = mid - 1
    return lo + 1, offset - starts[lo] + 1


def _split_args(args: list[Word], short_with: str, long_with: frozenset[str]) -> tuple[list[str], list[Word]]:
    """(the options named, the operands) of a command's arguments: a short option letter in
    ``short_with`` takes the rest of its word or else the next word, a long option in ``long_with``
    its ``=value`` or else the next word, and after ``--`` every word is an operand."""
    opts: list[str] = []
    operands: list[Word] = []
    i = 0
    while i < len(args):
        word = args[i].text
        i += 1
        if word == "--":
            operands.extend(args[i:])
            break
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            opts.append(name)
            i += 1 if name in long_with and "=" not in word else 0
        elif word.startswith("-") and len(word) > 1:
            for k, letter in enumerate(word[1:], start=1):
                opts.append("-" + letter)
                if letter in short_with:
                    i += 1 if k == len(word) - 1 else 0
                    break
        else:
            operands.append(args[i - 1])
    return opts, operands


def _stdin_only(name: str, operands: list[Word]) -> str:
    """Empty when every operand is ``-`` (the pipe); else why the stage reads something else."""
    other = next((w for w in operands if w.text != "-" or not w.literal), None)
    if other is None:
        return ""
    return f"{name} reads the operand {shlex.quote(other.text)}, not only the pipe"


HEREDOC_EXPANSION = re.compile(r"(?<!\\)(?:\$[A-Za-z0-9_{(@*#?$!-]|`)")


def judge_awk(text: str, starts: list[int], args: list[Word], expands: bool) -> str:
    """Empty when the awk stage is admitted (form 1); else why not. ``expands``: the pipe stands
    in an unquoted heredoc body, where a ``$`` in the program expands before awk reads it."""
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
    if expands and HEREDOC_EXPANSION.search(text[prog.start : prog.end]):
        return "awk's program stands in an unquoted heredoc, whose $ or backtick expands before awk reads it"
    rest = next((w for w in args[i + 1 :] if w.bare or not (w.text == "-" or ASSIGNMENT.fullmatch(w.text))), None)
    if rest is not None:
        return f"awk reads the operand {shlex.quote(rest.text)}, not only the pipe"
    try:
        stops = awk_stops_outside_end(prog.text)
    except Unreadable as exc:
        return f"awk's program cannot be read: {exc}"
    if not stops:
        return ""
    where = ""
    if text[prog.start : prog.end] == "'" + prog.text + "'":
        line, col = _line_col(starts, prog.start + 1 + stops[0])
        where = f" at {line}:{col}"
    word = "nextfile" if prog.text.startswith("nextfile", stops[0]) else "exit"
    return f"awk's {word}{where} stands outside END, so awk may stop reading while ps writes"


def judge_sed(args: list[Word]) -> str:
    if any(not w.literal for w in args):
        return "sed's arguments are not literal"
    opts, operands = _split_args(args, "efl", frozenset(("--expression", "--file", "--line-length")))
    if "-f" in opts or "--file" in opts:
        return "sed reads its script from a file, which this scanner does not read"
    if any("q" in w.text or "Q" in w.text for w in args):
        return "sed's arguments hold a q or Q, which may stop it reading"
    scripted = "-e" in opts or "--expression" in opts
    return _stdin_only("sed", operands if scripted else operands[1:])


# The operand-taking options of the consumers that read their input to its end (form 2).
FULL_READERS: dict[str, tuple[str, frozenset[str]]] = {
    "cat": ("", frozenset()),
    "cut": ("bcdf", frozenset(("--bytes", "--characters", "--delimiter", "--fields", "--output-delimiter"))),
    "tr": ("", frozenset()),
    "uniq": ("fsw", frozenset(("--skip-fields", "--skip-chars", "--check-chars"))),
    "wc": ("", frozenset()),
}


def judge_stage(text: str, starts: list[int], stage: Stage, expands: bool) -> str:
    """Empty when the stage reads all of its input (a recognised form); else why not."""
    words = stage.words
    k = 0
    while k < len(words) and (words[k].text in ("command", "env", "exec") or ASSIGNMENT.fullmatch(words[k].text)):
        k += 1
    if k >= len(words):
        return "a stage with no command"
    name = words[k].text.rsplit("/", 1)[-1]
    args = words[k + 1 :]
    shown = shlex.quote(name)
    if stage.stdin_elsewhere:
        return f"{shown} has its input redirected away from the pipe"
    if name in AWKS:
        return judge_awk(text, starts, args, expands)
    if name == "sed":
        return judge_sed(args)
    if name in FULL_READERS:
        if name == "tr":
            return ""  # tr reads no file: its operands are sets
        short_with, long_with = FULL_READERS[name]
        return _stdin_only(name, _split_args(args, short_with, long_with)[1])
    return f"{shown} is not a consumer this scanner knows to read all of its input"


HEREDOC_OP = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|(\\?)([^ \t;&|()<>'\"\n]+))")


def unquoted_heredoc_lines(raw_lines: list[str]) -> set[int]:
    """The indexes of the lines in the body of a heredoc whose delimiter is unquoted (so ``$``
    and backticks expand in it). Read per line: an operator in a quote or comment counts too."""
    out: set[int] = set()
    pending: list[tuple[str, bool, bool]] = []  # (delimiter, strip tabs, expands)
    idx = 0
    while idx < len(raw_lines):
        line = raw_lines[idx]
        idx += 1
        if not line.lstrip(" \t").startswith("#"):
            for m in HEREDOC_OP.finditer(line):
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
            if enclose and code[match.start() - 1 : match.start()] == enclose and code[end : end + 1] == enclose:
                # A quoted command word ("/bin/ps"), not a quoted script: its quote closes the word.
                is_code, enclose = word_context(code[: match.start() - 1])
                end += 1
            try:
                stages = read_pipeline(text, starts[idx] + end, enclose)
                if len(stages) < 2:
                    continue  # nothing piped: no site
                expands = idx in expanding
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

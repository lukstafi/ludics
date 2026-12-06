"""Refuse a shell ``mkdir`` without ``-p`` unless the source says why it is not a racy claim (ludics#973).

Under uutils coreutils (Ubuntu's since 25.10) ``mkdir`` can report success to both of two racers
for one name (#921), so ``mkdir`` alone is no lock and no exclusive name. #954 and #968 converted
the sites found by hand; this keeps a new one from landing unread.

RECOGNISED FORMS (CLOSED). A fail-closed allowlist: every ``mkdir`` word (below) in a judged file is
a SITE, and a site is refused unless exactly one of these admits it. Any other spelling of a safe
form -- a ``{ set -C; ...; }`` group, a create in a function, a ``-p`` the grammar does not see -- is
refused, and the reviewed escape (3) is the answer, not a wider grammar:

  1. ``-p``/``--parents`` among its leading options on its line. Options are split on blanks
     (space, tab) up to the first ``;&|)<>`` or backtick, and end at the first word that is not a
     literal option: a short cluster of ASCII letters (``-pv``), ``--parents``, another ``--name``
     without ``=``, or ``-m``/``--mode`` with a literal mode (``0700``, ``u+rwx,go=``) attached or
     as the next word. ``-m $mode -p``, ``-v${p:+p}``, ``"-p"`` and a ``-p`` after an operand are
     not seen.
  2. The noclobber create of #968, ``( set -C; : > FILE )`` whole -- ``set -C`` or ``set -o
     noclobber``, ``;``, then ``:`` with a plain ``>`` redirect (not ``>>``, ``>|`` or ``>&``) to one
     FILE word (quoted, or with no blank, quote or ``;&|()<>``), then the closing ``)`` --
     OPENING one of the next two lines after the site's (source lines, and in a Python string also
     its next two logical lines): only blanks and ``if``/``elif``/``then``/``!``/``&&``/``||`` words
     before its ``(``, as bg-run.sh's ``if ( set -C; : > "$d/.made" ) ...; then``. Anchored so that
     nothing before it on its line can quote it, print it or make it a function's body; the same
     line as the ``mkdir`` never counts. A heredoc body line is not told from code.
  3. An escape annotation ``# mkdir-not-a-claim: <reason>`` -- a reviewed site whose ``mkdir`` is
     not the claim -- on the site's line or in the run of whole-line comments directly above it.
     Its ``#`` is at line start or after a blank, nothing after it on its line is a quote
     character (``'``, ``"`` or a backtick: a quote that closes after it may have opened before
     it), and its reason holds a word of two
     letters or more, and it admits ONE site: an annotation over a line with two sites admits
     neither. The annotation and the rest of its line are never read as a site, and an annotation
     that admits no site, or that has no reason, is itself refused. In Python an annotation is
     read from a comment token or from a string's evaluated text (an interpolation is no reason),
     never from the raw line around it, and from a string line only when it stands on its own
     source line (an escaped newline folds the lines after it onto the string's last source line,
     where an annotation would sit beside sites above it); a source line a docstring touches holds
     none. A string's annotation on the same row as a site in ANOTHER string admits nothing (the
     strings may be joined into lines in either order): give it its own line above the site.

Whole files are skipped, never judged, only as TEST FIXTURES: a basename ``test-*`` or ``test_*``,
or a path under ``lib/ludics/tests/``; and this scanner's own package, whose strings describe
``mkdir``.

What is read. A ``mkdir`` word is ``mkdir`` not preceded by a word character, ``.``, ``$`` or ``-``
and not followed by one, ``.`` or ``=``, and not a function definition ``mkdir()``; so ``command
mkdir``, ``/bin/mkdir`` and ``\\mkdir`` are sites. In a shell file every line is code except a
whole-line comment (first non-blank ``#``): quotes, heredocs and trailing comments are not parsed
for sites, so a ``mkdir`` in them is a site. In a Python file every string constant is read as
shell text, as Python evaluates it -- escapes decoded, adjacent literals joined, an f-string's or
t-string's interpolations standing as one NUL character (which separates no word and starts no
comment) -- except docstrings; each line of that text whose first non-blank character is ``#`` is
a shell comment. A Python site is reported at the constant's first source line plus the newlines
before it, which is exact for a raw multi-line string and approximate otherwise.

What is deliberately not read: Markdown, YAML (workflow ``run:`` steps), PowerShell and every other
kind of file; Python code outside string constants (``os.mkdir`` is the kernel's call, which is
exclusive); a quote that spans lines; and whether the noclobber create is actually conditioned on
the ``mkdir`` or names its directory -- admission 2 is a proximity rule for a reviewer, not a
proof. Placement (3) is read on source lines: in a Python string, an annotation on the opening
quote's line is no whole-line comment above the next line, so it admits nothing there.
"""

import ast
import io
import re
import tokenize
from dataclasses import dataclass, field

ANNOTATION = "# mkdir-not-a-claim:"
NOCLOBBER_WINDOW = 2  # lines after the site's own line
HOLE = "\0"  # an f-string interpolation, in the shell text read from it

MKDIR_WORD = re.compile(r"(?<![\w.$-])mkdir(?![\w.=-])")
FUNCTION_DEF = re.compile(r"[ \t]*\([ \t]*\)")
OPTIONS_END = re.compile(r"[;&|)<>`]")
BLANKS = re.compile(r"[ \t]+")
MODE = re.compile(r"[0-7]{1,4}|[ugoa]*[-+=][rwxXst]*(?:,[ugoa]*[-+=][rwxXst]*)*")
LONG_OPTION = re.compile(r"--[a-z][a-z-]*")
SHORT_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
# Form 2 opens its line: blanks, then at most `if`/`elif`/`then`/`!`/`&&`/`||` words, then the subshell.
NOCLOBBER = re.compile(r"[ \t]*(?:(?:if|elif|then|!|&&|\|\|)[ \t]+)*"
                       r"\([ \t]*set[ \t]+(?:-C|-o[ \t]+noclobber)[ \t]*;[ \t]*:[ \t]*>(?![>|&])[ \t]*"
                       r"(?:\"[^\"]*\"|'[^']*'|[^ \t;&|()<>'\"]+)[ \t]*\)")  # whole: one FILE word, then )
# No quote character after it: the annotation is the line's last word, never text a quote opened
# before it and closes after it (quote parsing kept drawing findings; this reads no quotes at all).
ANNOTATION_AT = re.compile(r"(?:^|(?<=[ \t]))" + re.escape(ANNOTATION) + r"([^'\"`]*)$")
REASON = re.compile(r"[A-Za-z]{2,}")
STRING_OPEN = re.compile(r"[A-Za-z]*(?:'''|\"\"\"|'|\")")

FIXTURE_DIRS = ("lib/ludics/tests/", "lib/ludics/checkmkdir/")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    col: int
    message: str


@dataclass(frozen=True)
class FileResult:
    findings: tuple[Finding, ...]
    admitted: int


def is_fixture(path: str) -> bool:
    base = path.rsplit("/", 1)[-1]
    return base.startswith(("test-", "test_")) or path.startswith(FIXTURE_DIRS)


def has_parents_option(rest: str) -> bool:
    """Whether the leading options of ``mkdir<rest>`` include -p/--parents (form 1)."""
    cut = OPTIONS_END.search(rest)
    words = [w for w in BLANKS.split(rest[: cut.start()] if cut else rest) if w]
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if word == "--parents":
            return True
        if word == "--mode" or word.startswith("--mode="):
            value = word[len("--mode="):] if "=" in word else (words[i] if i < len(words) else "")
            i += 0 if "=" in word else 1
            if not MODE.fullmatch(value):
                return False
            continue
        if LONG_OPTION.fullmatch(word):
            continue
        if len(word) < 2 or word[0] != "-" or word[1] == "-":
            return False  # an operand, `--`, or a long option this grammar does not read
        for k, ch in enumerate(word[1:], start=1):
            if ch == "p":
                return True
            if ch == "m":
                value = word[k + 1:] or (words[i] if i < len(words) else "")
                i += 0 if word[k + 1:] else 1
                if not MODE.fullmatch(value):
                    return False
                break
            if ch not in SHORT_LETTERS:
                return False  # an expansion, a quote or another character: what it holds is unseen
    return False


def _is_comment(text: str) -> bool:
    return text.lstrip(" \t").startswith("#")


def _code(text: str) -> str:
    """``text`` without an annotation and the rest of its line, which name no site."""
    m = ANNOTATION_AT.search(text)
    return text if m is None else text[: m.start()]


def _annotation_reason(line: str) -> str | None:
    """The reason of an annotation on this line (possibly empty), or None for none."""
    m = ANNOTATION_AT.search(line)
    return None if m is None else m.group(1).strip()


def _noclobber_in(text: str) -> bool:
    """Form 2 opening ``text``, a line: nothing before it on the line can quote it, print it or
    make it a function's body."""
    return NOCLOBBER.match(text) is not None


def _valid(reason: str | None) -> bool:
    return reason is not None and REASON.search(reason) is not None


@dataclass
class _Site:
    row: int
    col: int  # 0-based
    following: list[str]  # the logical lines after it in its own Python string, if any
    segment: int | None  # the Python string it came from; None in a shell file


@dataclass
class _Judge:
    """One file: ``add`` its shell text segment by segment, then ``close`` judges every site."""

    path: str
    lines: list[str]
    quiet_rows: set[int] = field(default_factory=lambda: set[int]())  # docstrings: no annotations
    sites: list[_Site] = field(default_factory=lambda: list[_Site]())
    code: dict[int, list[str]] = field(default_factory=lambda: dict[int, list[str]]())
    annotations: dict[int, str] = field(default_factory=lambda: dict[int, str]())  # row -> reason
    owners: dict[int, int | None] = field(default_factory=lambda: dict[int, int | None]())  # row -> string

    def note_annotation(self, row: int, text: str, segment: int | None = None) -> None:
        """Record an annotation in ``text`` (shell text, or a Python comment) on ``row``; its reason
        is read from that text alone. A valid one on a row wins over one without a reason.
        ``segment``: the Python string it sits in, if any, which owns it."""
        reason = _annotation_reason(text)
        if reason is not None and row not in self.quiet_rows and not _valid(self.annotations.get(row)):
            self.annotations[row] = reason
            self.owners[row] = segment

    def add(self, row: int, col: int, text: str, following: list[str] | None = None, *,
            exact: bool = True, segment: int | None = None) -> None:
        """Shell text starting at ``row``/``col`` of the file; a whole-line comment is dropped.
        ``following``: the next logical lines of the same Python string, which an escaped newline
        can keep on this source row. ``exact``: ``row`` is this text's own source line, not one an
        escaped newline folded it onto -- only then can an annotation in it admit a site."""
        if exact:
            self.note_annotation(row, text, segment)
        if _is_comment(text):
            return
        text = _code(text)
        self.code.setdefault(row, []).append(text)
        after = [t for t in following or [] if not _is_comment(t)]
        for m in MKDIR_WORD.finditer(text):
            rest = text[m.end():]
            if not FUNCTION_DEF.match(rest) and not has_parents_option(rest):
                self.sites.append(_Site(row, col + m.start(), after, segment))

    def annotation_for(self, row: int) -> int | None:
        """The line of a valid annotation for a site on ``row``: on it, or in the comments above.
        A line a docstring touches holds no annotation: a docstring documents, it does not escape."""
        if _valid(self.annotations.get(row)):
            return row
        above = row - 1
        while above >= 1 and _is_comment(self.lines[above - 1]):
            if _valid(self.annotations.get(above)):
                return above
            above -= 1
        return None

    def noclobber_after(self, site: _Site) -> bool:
        texts = [*site.following[:NOCLOBBER_WINDOW]]
        texts += [t for nxt in range(site.row + 1, site.row + NOCLOBBER_WINDOW + 1) for t in self.code.get(nxt, [])]
        return any(_noclobber_in(t) for t in texts)

    def close(self) -> FileResult:
        findings: list[Finding] = []
        admitted = 0
        by_annotation: dict[int, list[_Site]] = {}
        for site in self.sites:
            annotated = self.annotation_for(site.row) if site.row <= len(self.lines) else None
            owner = self.owners.get(site.row) if annotated == site.row else None
            if owner is not None and owner != site.segment:
                findings.append(Finding(
                    self.path, site.row, site.col + 1,
                    "refused mkdir without -p: the annotation on its row is in another string, which"
                    " the shell may receive after it; give the annotation its own line above the mkdir",
                ))
            elif annotated is not None:
                by_annotation.setdefault(annotated, []).append(site)
            elif self.noclobber_after(site):
                admitted += 1
            else:
                findings.append(Finding(
                    self.path, site.row, site.col + 1,
                    "refused mkdir without -p: uutils's mkdir is no exclusive claim (#921); follow it"
                    f" with ( set -C; : > FILE ) within {NOCLOBBER_WINDOW} lines, or mark a reviewed"
                    f" non-claim '{ANNOTATION} <reason>'",
                ))
        for row, sites in by_annotation.items():
            if len(sites) == 1:
                admitted += 1
                continue
            for site in sites:
                findings.append(Finding(
                    self.path, site.row, site.col + 1,
                    f"refused mkdir without -p: the annotation on line {row} covers {len(sites)} sites,"
                    " and one annotation admits one site",
                ))
        for row, reason in sorted(self.annotations.items()):
            line = self.lines[row - 1] if row <= len(self.lines) else ""
            col = line.index(ANNOTATION) + 1 if ANNOTATION in line else 1
            if not _valid(reason):
                findings.append(Finding(self.path, row, col,
                                        "refused mkdir-not-a-claim annotation without a reason"))
            elif row not in by_annotation:
                findings.append(Finding(self.path, row, col,
                                        "refused mkdir-not-a-claim annotation that admits no mkdir site"))
        findings.sort(key=lambda f: (f.line, f.col))
        return FileResult(tuple(findings), admitted)


def scan_shell(path: str, text: str) -> FileResult:
    """Every line is ``add``ed: its annotation, if any, is recorded whether or not it is a comment."""
    judge = _Judge(path, text.splitlines())
    for row, line in enumerate(judge.lines, start=1):
        judge.add(row, 0, line)
    return judge.close()


# A t-string (Python 3.14) is read as an f-string is; on an older Python there is none to read.
_JOINED: tuple[type[ast.AST], ...] = tuple(
    t for t in (ast.JoinedStr, getattr(ast, "TemplateStr", None)) if isinstance(t, type)
)


def _docstrings(tree: ast.AST) -> list[ast.Constant]:
    out: list[ast.Constant] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                out.append(first.value)
    return out


def _joined_text(node: ast.AST) -> str:
    parts: list[str] = []
    for part in getattr(node, "values", ()):
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            parts.append(part.value)
        else:
            parts.append(HOLE)
    return "".join(parts)


def _char_col(line: str, byte_col: int) -> int:
    return len(line.encode("utf-8", errors="surrogateescape")[:byte_col].decode("utf-8", errors="replace"))


def scan_python(path: str, text: str) -> FileResult:
    text = text.removeprefix("\ufeff")
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as exc:
        return FileResult((Finding(path, 1, 1, f"refused: cannot read as Python, so its shell strings"
                                               f" cannot be judged ({type(exc).__name__})"),), 0)
    docs = _docstrings(tree)
    skip: set[int] = {id(d) for d in docs}
    quiet = {row for d in docs for row in range(d.lineno, (d.end_lineno or d.lineno) + 1)}
    judge = _Judge(path, lines, quiet_rows=quiet)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                judge.note_annotation(tok.start[0], tok.string)
    except (SyntaxError, tokenize.TokenError):
        pass  # ast parsed it; an annotation tokenize cannot reach is simply not seen (fail-closed)
    for node in ast.walk(tree):
        if isinstance(node, _JOINED):
            skip.update(id(part) for part in getattr(node, "values", ()))
            for part in getattr(node, "values", ()):
                spec = getattr(part, "format_spec", None)
                if spec is not None:
                    skip.add(id(spec))
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            value = node.value
            body = value if isinstance(value, str) else value.decode("utf-8", errors="replace")
        elif isinstance(node, _JOINED):
            body = _joined_text(node)
        else:
            continue
        start = getattr(node, "lineno", 1)
        end = getattr(node, "end_lineno", None) or start
        source = lines[start - 1] if start <= len(lines) else ""
        col = _char_col(source, getattr(node, "col_offset", 0))
        opened = STRING_OPEN.match(source, col)
        col = opened.end() if opened else col
        parts = body.split("\n")
        for k, part in enumerate(parts):
            judge.add(min(start + k, end), col if k == 0 else 0, part, parts[k + 1:k + 1 + NOCLOBBER_WINDOW],
                      exact=start + k <= end, segment=id(node))
    return judge.close()

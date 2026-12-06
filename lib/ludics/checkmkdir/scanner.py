"""Refuse a shell ``mkdir`` without ``-p`` unless the source says why it is not a racy claim (ludics#973).

Under uutils coreutils (Ubuntu's since 25.10) ``mkdir`` can report success to both of two racers
for one name (#921), so ``mkdir`` alone is no lock and no exclusive name. #954 and #968 converted
the sites found by hand; this keeps a new one from landing unread.

BOUNDARY: a fail-closed allowlist. Every ``mkdir`` word (below) in a judged file is a SITE, and a
site is refused unless one of these admits it:

  1. ``-p``/``--parents`` among its leading options on the same line (``-pv``, ``-m 700 -p``);
  2. a noclobber create after it: ``set -C`` or ``set -o noclobber`` followed later on one line by a
     plain ``>`` (not ``>>``, ``>|``, ``>&`` or an fd's ``2>``), on the site's own line after the
     ``mkdir`` or on one of the next two lines (#968's ``( set -C; : > "$d/.made" )``);
  3. an escape annotation ``# mkdir-not-a-claim: <reason>`` -- a reviewed site whose ``mkdir`` is
     not the claim -- on the site's line, or in the run of whole-line comments directly above it.

An annotation that admits no site, or that gives no reason, is refused too, so escapes do not
outlive their sites. Whole files are skipped, never judged, only as TEST FIXTURES: a basename
``test-*`` or ``test_*``, or a path under ``lib/ludics/tests/``; and this scanner's own package,
whose strings describe ``mkdir``.

What is read: a ``mkdir`` word is ``mkdir`` not preceded by a word character, ``.``, ``$`` or ``-``
and not followed by one, ``.`` or ``=``, and not a function definition ``mkdir()``; so
``command mkdir``, ``/bin/mkdir`` and ``\\mkdir`` are sites. In a shell file every line is code
except a whole-line comment (first non-blank ``#``): quotes, heredocs and trailing comments are
not parsed, so a ``mkdir`` in them is a site. In a Python file only string literals are read, as
shell text, docstrings excepted, with each string line whose first non-blank character is ``#``
read as a shell comment. Options are read up to the first ``;&|)<>`` or backtick on the line; a
line continuation, an option in a variable, a later argv element (``["mkdir", "-p"]``) or a ``-p``
after an operand is not seen, so such a site is refused.

What is deliberately not read: Markdown, YAML (workflow ``run:`` steps), PowerShell and every other
kind of file; Python code outside string literals (``os.mkdir`` is the kernel's call, which is
exclusive); and whether the noclobber create is actually conditioned on the ``mkdir`` or names its
directory -- admission 2 is a proximity rule for a reviewer, not a proof.
"""

import ast
import io
import re
import tokenize
from dataclasses import dataclass

ANNOTATION = "# mkdir-not-a-claim:"
NOCLOBBER_WINDOW = 2  # lines after the site's own line

MKDIR_WORD = re.compile(r"(?<![\w.$-])mkdir(?![\w.=-])")
FUNCTION_DEF = re.compile(r"\s*\(\s*\)")
OPTIONS_END = re.compile(r"[;&|)<>`]")
NOCLOBBER = re.compile(r"\bset\s+(?:-C|-o\s+noclobber)\b.*?(?<![>&|0-9])>(?![>|&])")
ANNOTATION_AT = re.compile(r"(?:^|\s)" + re.escape(ANNOTATION) + r"(.*)$")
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
    """Whether the leading options of ``mkdir<rest>`` include -p/--parents."""
    cut = OPTIONS_END.search(rest)
    words = (rest[: cut.start()] if cut else rest).split()
    skip = False
    for word in words:
        if skip:
            skip = False
            continue
        if word == "--" or not word.startswith("-") or word == "-":
            return False
        if word.startswith("--"):
            if word == "--parents":
                return True
            skip = word == "--mode"
            continue
        for i, ch in enumerate(word[1:], start=1):
            if ch == "p":
                return True
            if ch == "m":
                skip = i == len(word) - 1
                break
    return False


def _is_comment(text: str) -> bool:
    return text.lstrip().startswith("#")


def _annotation_reason(line: str) -> str | None:
    """The reason of an annotation on this line (possibly empty), or None for no annotation."""
    m = ANNOTATION_AT.search(line)
    return None if m is None else m.group(1).strip()


class _Judge:
    def __init__(self, path: str, lines: list[str]) -> None:
        self.path = path
        self.lines = lines
        self.findings: list[Finding] = []
        self.used_annotations: set[int] = set()
        self.admitted = 0

    def annotation_for(self, row: int) -> int | None:
        """The 1-based line of the annotation admitting a site on ``row``, if a valid one does."""
        if _annotation_reason(self.lines[row - 1]):
            return row
        above = row - 1
        while above >= 1 and _is_comment(self.lines[above - 1]):
            if _annotation_reason(self.lines[above - 1]):
                return above
            above -= 1
        return None

    def noclobber_after(self, row: int, after: str) -> bool:
        if NOCLOBBER.search(after):
            return True
        for nxt in range(row + 1, min(row + NOCLOBBER_WINDOW, len(self.lines)) + 1):
            text = self.lines[nxt - 1]
            if not _is_comment(text) and NOCLOBBER.search(text):
                return True
        return False

    def judge(self, row: int, col: int, rest: str) -> None:
        """A ``mkdir`` word at 1-based ``row``, 0-based ``col``; ``rest`` is its text after the word."""
        if FUNCTION_DEF.match(rest) or has_parents_option(rest):
            return
        annotated = self.annotation_for(row)
        if annotated is not None:
            self.used_annotations.add(annotated)
            self.admitted += 1
            return
        if self.noclobber_after(row, rest):
            self.admitted += 1
            return
        self.findings.append(Finding(
            self.path, row, col + 1,
            "refused mkdir without -p: uutils's mkdir is no exclusive claim (#921); follow it with a"
            f" noclobber create within {NOCLOBBER_WINDOW} lines, or mark a reviewed non-claim"
            f" '{ANNOTATION} <reason>'",
        ))

    def scan_text(self, row: int, col: int, text: str) -> None:
        """Judge every mkdir word in ``text``, which starts at ``row``/``col`` of the file."""
        for m in MKDIR_WORD.finditer(text):
            self.judge(row, col + m.start(), text[m.end():])

    def close(self) -> FileResult:
        for row, line in enumerate(self.lines, start=1):
            reason = _annotation_reason(line)
            if reason is None:
                continue
            if not reason:
                self.findings.append(Finding(self.path, row, line.index(ANNOTATION) + 1,
                                             "refused mkdir-not-a-claim annotation without a reason"))
            elif row not in self.used_annotations:
                self.findings.append(Finding(self.path, row, line.index(ANNOTATION) + 1,
                                             "refused mkdir-not-a-claim annotation that admits no mkdir site"))
        self.findings.sort(key=lambda f: (f.line, f.col))
        return FileResult(tuple(self.findings), self.admitted)


def scan_shell(path: str, text: str) -> FileResult:
    judge = _Judge(path, text.splitlines())
    for row, line in enumerate(judge.lines, start=1):
        if not _is_comment(line):
            judge.scan_text(row, 0, line)
    return judge.close()


def _docstring_starts(tree: ast.AST) -> set[tuple[int, int]]:
    starts: set[tuple[int, int]] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                starts.add((first.value.lineno, first.value.col_offset))
    return starts


# A t-string (Python 3.14) is read as an f-string is; on an older Python there is none to read.
_TSTRING_MIDDLE: int | None = getattr(tokenize, "TSTRING_MIDDLE", None)
_STRING_PARTS: frozenset[int] = frozenset(
    {tokenize.STRING, tokenize.FSTRING_MIDDLE} | ({_TSTRING_MIDDLE} if _TSTRING_MIDDLE is not None else set())
)


def scan_python(path: str, text: str) -> FileResult:
    judge = _Judge(path, text.splitlines())
    try:
        docstrings = _docstring_starts(ast.parse(text))
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (SyntaxError, tokenize.TokenError, ValueError) as exc:
        return FileResult((Finding(path, 1, 1, f"refused: cannot read as Python, so its shell strings"
                                               f" cannot be judged ({type(exc).__name__})"),), 0)
    for tok in tokens:
        if tok.type not in _STRING_PARTS or tok.start in docstrings:
            continue
        row, col = tok.start
        body = tok.string
        if tok.type == tokenize.STRING:
            opened = STRING_OPEN.match(body)
            skip = opened.end() if opened else 0
            body, col = body[skip:], col + skip
        for k, part in enumerate(body.split("\n")):
            start = col if k == 0 else 0
            if not _is_comment(part):
                judge.scan_text(row + k, start, part)
    return judge.close()

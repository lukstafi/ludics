"""``pr-review.sh scan <file>|- [--plain]``: the closing-keyword reading ``merge`` runs, over a text
before it is posted (ludics#390).

``merge`` reads the PR body and the commit series for closing keywords, but only at merge time,
and only to warn: a native worker runs ``merge --wait`` in the background, so the warning sat in a
log read after the close (ahrefs/ocannl#2091 closed by an instruction sentence on ludics#1029,
lukstafi/invargent#439 by a negated mention written through ``body``). This reads the text where it
is still a file: the first body handed to ``gh pr create --body-file``, a commit message before the
commit or the push, and -- through ``body``, which refuses on a finding -- every body written after.

THE READING, and its boundary: exactly ``closekw.scan``, the function ``merge`` warns with, over
the whole file -- as a PR body (Markdown: a four-column-indented code block is skipped), or with
``--plain`` as a commit message (plain text: an indented line is read, as a quote). A finding is
one of closekw's three classes, and nothing else: a closing keyword binding two or more references
in one sentence unit, a keyword with a reference in a quoted, fenced (or, plain, indented) line,
and a negation right before a keyword with a reference after it. A lone ``Closes #N`` is no
finding: that is how a PR closes its own issue. What closekw's header leaves unread stays unread
here -- a close through a full URL, a sentence wrapped across a line break, a word between the
negation and the keyword, paraphrase -- so silence is not a clean text. The repository (``--repo``
or ``REPO=``, optional) only folds its own qualified spelling into the bare one, as ``merge`` does.

Stdout: one line per finding and its sentence, then what to do; nothing on a clean text. Exit: 0
no finding; 1 a finding; 2 usage, or a file that cannot be read. Nothing is read from GitHub.
"""

import sys

from ludics import cli
from ludics.prreview.closekw import Finding, scan
from ludics.prreview.core import GhSession, die


def finding_lines(findings: list[Finding], plain: bool) -> list[str]:
    """Each finding as ``merge`` names it, then its sentence, indented."""
    out: list[str] = []
    for f in findings:
        if f.cls == "quoted":
            if plain:
                out.append(f"  a QUOTED, FENCED or INDENTED line, which closes all the same, {f.count} issue(s): {f.refs}")
            else:
                out.append(f"  a QUOTED or FENCED line, which may close as a statement does, {f.count} reference(s): {f.refs}")
        elif f.cls == "negated":
            out.append(f"  a NEGATED mention, which GitHub closes all the same, {f.count} issue(s): {f.refs}")
        else:
            out.append(f"  ONE sentence, {f.count} issues: {f.refs}")
        out.append(f"      {f.sentence}")
    return out


ADVICE = (
    "A closing keyword binds EVERY reference after it in its sentence, GitHub does not read"
    " negation (\"does not close #N\" closes #N), and a quoted copy of an example can close as a"
    " statement does (ludics-lite#205 was closed a second time that way)."
    " Keep one `Closes #N` per line for each issue that closes, and say `Refs #N` for the rest."
)
# A commit message lands on the default branch whatever the PR says, so it closes nothing on purpose.
PLAIN_ADVICE = (
    "A commit message reaching the default branch applies every closing keyword in it, a quoted,"
    " indented or negated one included. Write no closing keyword with an issue number in a commit"
    " message: say `Refs #N`, and leave the closing line to the PR body."
)


def _read(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.buffer.read().decode("utf-8", errors="replace")
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", errors="replace")
    except OSError as error:
        die(f"scan: '{path}' is not a readable file ({error.strerror})")


def run(session: GhSession, args: list[str]) -> int:
    plain = False
    rest: list[str] = []
    for arg in args:
        if arg == "--plain":
            plain = True
        else:
            rest.append(arg)
    if len(rest) != 1 or (rest[0].startswith("-") and rest[0] != "-"):
        die(f"usage: scan <file>|- [--plain] — got {' '.join(args) or 'no arguments'}")
    findings = scan(_read(rest[0]), session.config.repo, plain)
    if not findings:
        return 0
    what = "commit message" if plain else "PR body"
    cli.say(f"CLOSING-KEYWORD FINDING: this {what} closes issues it does not look like it closes:")
    for line in finding_lines(findings, plain):
        cli.say(line)
    cli.say(f"  {PLAIN_ADVICE if plain else ADVICE}")
    return 1

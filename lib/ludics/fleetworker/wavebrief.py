"""``wave render``: a brief rendered from template parts, refusing an unrendered placeholder (ludics#1047).

Every wave's coordinator rendered its briefs with a ``sed -e "s|@@X@@|$val|g"`` chain: a value
holding ``|`` or ``&`` broke it, the check for a leftover placeholder ran after the worktree and the
reservations already existed, and a post-wave variant rewrote the issue language with regexes and
hoped nothing survived. This is that renderer, once, and ``wave prep`` (waveprep.py) renders
through it before it makes anything.

THE GRAMMAR, a fail-closed allowlist: a placeholder is ``@@NAME@@`` with NAME ``[A-Z][A-Z0-9_]*``,
and nothing else is one. Any other ``@@`` (``@@ -1,4 +1,5 @@`` in a diff, ``@@x@@``) is text and
passes through untouched. The parts are joined in the order given, each stripped of trailing
newlines and separated by one blank line, the result ending in one newline. Substitution is one
literal pass over the parts: a value is inserted as text, never read as a pattern, a shell word or
a template, so backticks, ``$()``, ``|``, ``&``, ``\\1`` and newlines arrive as written.

What refuses (exit 1, and nothing is written):
  - a placeholder left in the result, named by its part and line: the part names a NAME no value
    was given for;
  - a value that itself holds a placeholder, since a single pass would leave it in the result
    unrendered (a deliberate choice: the result never holds the grammar, so the leftover check is
    exact);
  - a NAME given twice, and a NAME outside the grammar.

The boundary: the renderer reads the parts' placeholders and nothing else of them. It does not
read the prose, check that every given NAME is used, or know what any NAME means; the values are
the caller's (``wave prep`` names its own in waveprep.py's header). ``--out`` is under THE OUTPUT
RULE (outputs.py), read against the parts and the ``--set-file`` files.

The grammar and ``render`` themselves are in briefparts.py, which imports nothing of the package, so
that check-prompts can render a part without loading the wave.
"""

import os
import sys
import tempfile
from collections.abc import Sequence

from ludics import cli
from ludics.fleetworker.briefparts import NAME as NAME, PLACEHOLDER as PLACEHOLDER, Part, render
from ludics.fleetworker.identity import die
from ludics.fleetworker.outputs import resolve_outputs

USAGE = "wave render [--set NAME=VALUE]... [--set-file NAME=<path>]... [--out <file>] <part>..."


def read_part(path: str) -> Part:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return Part(path, f.read())
    except OSError as exc:
        die(f"wave render: cannot read {path} ({exc.strerror})")


def write_atomically(path: str, text: str) -> None:
    """``path`` replaced whole, or left as it was: a temporary file beside it, renamed over it."""
    directory = os.path.dirname(os.path.abspath(path))
    descriptor, temporary = tempfile.mkstemp(prefix=".wave-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def refuse(verb: str, problems: Sequence[str]) -> int:
    for problem in problems:
        sys.stderr.write(f"{verb} REFUSED: {problem}\n")
    return 1


def cmd_render(args: list[str]) -> int:
    values: dict[str, str] = {}
    out = ""
    parts: list[str] = []
    value_files: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word in ("--set", "--set-file", "--out"):
            if i + 1 >= len(args):
                die(f"wave render: {word} needs a value; usage: {USAGE}")
            given = args[i + 1]
            i += 2
            if word == "--out":
                if not given:
                    die(f"wave render: --out needs a path (leave it out for stdout); usage: {USAGE}")
                out = given
                continue
            name, sep, value = given.partition("=")
            if not sep:
                die(f"wave render: {word} takes NAME={'<path>' if word == '--set-file' else 'VALUE'}, not {given!r}")
            if name in values:
                return refuse("WAVE RENDER", [f"{name} is given twice"])
            if word == "--set-file":
                value_files.append(value)
                value = read_part(value).text.rstrip("\n")
            values[name] = value
            continue
        if word.startswith("--"):
            die(f"wave render: unknown option {word}; usage: {USAGE}")
        parts.append(word)
        i += 1
    if not parts:
        die(f"wave render: name at least one part; usage: {USAGE}")
    [destination] = resolve_outputs("wave render", [("--out", out)], (*parts, *value_files))
    result = render([read_part(p) for p in parts], values)
    if isinstance(result, list):
        return refuse("WAVE RENDER", result)
    if out:
        try:
            write_atomically(destination, result)
        except OSError as exc:
            die(f"wave render: cannot write {out} ({exc.strerror})")
        cli.say(f"WAVE RENDER {out}: {len(parts)} part(s), {len(values)} value(s)")
    else:
        sys.stdout.write(result)
    return 0

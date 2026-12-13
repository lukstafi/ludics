"""THE HANDOFF GRAMMAR (ludics#1760): the one source of the line grammar a worker's final message
is read by, in Python (``wavedrive.marker_lines``/``classify``) and in jq (``farside.LOG_LAST_RESULT``'s
gemini step selection, generated from the constants here when that script is assembled).

A leaf module: it imports nothing from the package, because ``farside`` (imported by ``transport``,
so by every verb) imports it.

  HANDOFF_TOKENS  every line-leading token a turn hands off with, the driver's markers
                  (MARKER_TOKENS) and the coordinator's handoffs (COORDINATOR_TOKENS) alike, with
                  the request block's closing line
  HANDOFF_LINE    a handoff line, matched at the start of a line ``str.strip`` has stripped: a
                  token as a whole word, no ASCII letter, digit or underscore after it, so
                  ``PENDING_TTL`` in progress text is no handoff (#1735); ``handoff_token`` names
                  the token, and classify reads every marker it takes from a line through it
  LEADING_SPACE   what ``str.strip`` removes before a token, LF excepted (the line break): every
                  character ``str.isspace`` accepts in the Basic Multilingual Plane, where every
                  one of them lies today; ``test_fleetworker_wave.py``'s differential corpus tries
                  every code point's ``str.isspace``, so a later Unicode's astral space fails there
  MARKER_FENCE    a fence line (``marker_lines``' closed list, #1381): up to three spaces, three or
                  more backticks or tildes, and the info string; FENCE_TAIL is what a closing fence
                  may have after its run
  MARKER_QUOTE    a ``>`` line, up to three spaces before it
  JQ_HANDOFF_LINE, JQ_FENCE, JQ_FENCE_TAIL
                  the same three rules as jq string literals for ``test``/``match``, anchored as
                  jq reads one line; written inside a single-quoted shell word, so no ``'``

What is not generated stays in each reader by hand and is pinned only by the differential corpus
(``Markers.test_the_gemini_guard_and_classify_read_one_handoff_grammar``): the fence state machine
(open on a fence whose info string has no backtick, or on any tilde fence; close on the same
character at least as long), the ``>`` rule (jq needs none: ``>`` is no space, so a quoted line
never matches JQ_HANDOFF_LINE), and the request block that ``marker_lines`` reads verbatim (jq
needs none: its opening line is a handoff line, which keeps the whole response).
"""

import re

REQUEST_OPEN, REQUEST_CLOSE = "EXECUTION_REQUEST", "END_EXECUTION_REQUEST"
# Canonical line-leading marker tokens of THE MARKERS (wavedrive.py).
MARKER_TOKENS = (
    "PLAN_READY", "END_PLAN_READY", "WINDOWS_WITNESS_REQUEST",
    REQUEST_OPEN, "EXECUTION_RESULT", "REVIEW_REQUEST", "CONFIRM_REQUEST", "HANDBACK",
)
COORDINATOR_TOKENS = ("NEEDS_DESIGN", "PLAN_ESCALATION", "PENDING", "EXECUTION_REBIND")
HANDOFF_TOKENS = (*MARKER_TOKENS, *COORDINATOR_TOKENS, REQUEST_CLOSE)
# Each token is spelled into both regexes unescaped: an upper-case word, or the module refuses to load.
if not all(re.fullmatch(r"[A-Z][A-Z_]*", token) for token in HANDOFF_TOKENS):
    raise ValueError(f"a handoff token that is no upper-case word: {HANDOFF_TOKENS}")
_WORD = "(?:" + "|".join(HANDOFF_TOKENS) + ")(?![A-Za-z0-9_])"
HANDOFF_LINE = re.compile(_WORD)
LEADING_SPACE = "".join(c for c in map(chr, range(0x10000)) if c.isspace() and c != "\n")


def handoff_token(line: str) -> str | None:
    """The token a stripped line hands off with (HANDOFF_LINE), or None: every token classify reads
    from a line, its markers included, is read through this, so none is a mere identifier's head."""
    match = HANDOFF_LINE.match(line)
    return match[0] if match else None


MARKER_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
MARKER_QUOTE = re.compile(r" {0,3}>")
FENCE_TAIL = " \t\r"


def _ranges(chars: str) -> str:
    """A regex bracket class body for <chars>, consecutive code points as ranges. None of them may be
    a class metacharacter."""
    if not chars or set(chars) & set("\\]^-["):
        raise ValueError(f"no bracket class body: {chars!r}")
    points = sorted(set(map(ord, chars)))
    out: list[str] = []
    start = prev = points[0]
    for point in [*points[1:], -1]:
        if point == prev + 1:
            prev = point
            continue
        out.append(chr(start) if start == prev else chr(start) + (chr(prev) if prev == start + 1 else "-" + chr(prev)))
        start = prev = point
    return "".join(out)


def jq_string(text: str) -> str:
    """<text> as a jq string literal: a backslash and a double quote escaped, every character outside
    printable ASCII as ``\\uXXXX`` (BMP only). It goes inside a single-quoted shell word, so it holds
    no ``'``."""
    if "'" in text or any(ord(c) >= 0x10000 for c in text):
        raise ValueError(f"no jq string literal for a single-quoted shell word: {text!r}")
    body = "".join("\\" + c if c in '\\"' else c if " " <= c <= "~" else f"\\u{ord(c):04x}" for c in text)
    return '"' + body + '"'


JQ_HANDOFF_LINE = jq_string("^[" + _ranges(LEADING_SPACE) + "]*" + _WORD)
JQ_FENCE = jq_string("^" + MARKER_FENCE.pattern + "$")
JQ_FENCE_TAIL = jq_string("^[" + _ranges(FENCE_TAIL) + "]*$")

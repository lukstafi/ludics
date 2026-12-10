"""The worker's ``PLAN_READY`` block, read from a native Claude worker's transcript (#1048).

A native Claude worker hands its plan back as the ``PLAN_READY`` ... ``END_PLAN_READY`` block of
its final report, and the coordinator sees that report only in a task notification. The report
comes in one of two shapes: a plain assistant text message, or (since early December 2026) the
``message`` of the worker's ``SubagentHandback`` tool call, with or without text before the block
(#1532). The notification's "output file" (``<tmp>/<project>/<session>/tasks/<agent-id>.output``) is a symlink
to the worker's Claude Code transcript, ``~/.claude/projects/<project>/<session>/subagents/
agent-<agent-id>.jsonl``: one JSON object per line. ``save-plan`` reads the plan from there.

What the reader accepts, as a fail-closed allowlist: everything not named here is not read.

- The file: UTF-8, every non-blank line one JSON object. Anything else (a background Bash
  command's plain-text ``.output``, a line still being written) refuses the whole file.
- The records: only those with ``type`` ``"assistant"`` whose ``isApiErrorMessage`` is not
  ``true``, and whose ``message`` is an object with ``role`` ``"assistant"`` and a ``content``
  list. User records (the brief, coordinator messages, tool results), ``api-request-blob`` copies
  of the request, attachments and every other type are not read for plans: they quote the brief
  and the files the worker read, ``PLAN_READY`` included.
- The resumes, a closed grammar: a ``user`` record's message text (its ``message.content`` when
  that is a string, or the ``text`` of the list's first item when that item is a ``text`` one) is
  one resume when, past an optional first line that is exactly Claude Code's envelope
  ``The coordinator sent a message while you were working:``, its first non-blank line's first
  word is ``PEER_PLAN`` or ``PEER_PLAN_UNAVAILABLE``, the word whole: the coordinator's relay of
  paired planning's second plan, classified by its first line as a protocol answer is
  (``fleetworker/tally.py``). A marker on any later line (a quoted command, a resend request),
  ``tool_result`` items, later list items and every other record are not resumes. Only
  ``--reconciled`` reads them.
- The blocks: only ``content`` items with ``type`` ``"text"`` and a string ``text``, and
  ``tool_use`` items with ``name`` ``"SubagentHandback"`` whose ``input`` is an object with a
  string ``message``, read as that message's text. Thinking blocks, every other tool call (a
  ``Write`` or ``SendMessage`` quotes plans too), any other ``input`` field (the record's
  ``wireToolInputs`` copy included), a string ``content``, and any other shape are not read. The
  hand-back's ``tool_result`` (whether delivery succeeded) is not read either: the report is the
  worker's word as written.
- The markers: a line that is exactly ``PLAN_READY`` or ``END_PLAN_READY`` from its first column,
  trailing blanks allowed. An indented or mid-sentence mention is plan text, not a marker.

Which block: the text blocks (a hand-back message counting as one) are taken in file order
(Claude Code writes one content block per line, and the lines of one API message share
``message.id`` and keep their order), and the last text block holding a marker line decides.
Its markers must pair up, each ``PLAN_READY`` closed by an ``END_PLAN_READY`` before the next
opens, and its last pair is the plan, which must not be blank. A decisive block that is
unterminated, nested or stray refuses: an earlier complete block is never taken in its place,
since it is not the worker's last word.

Which block is a reconciled plan: one with a resume between it and the first plan's block. Block
order alone does not tell, since a worker's one turn can carry its first plan twice, as text and
again in its report (t1447), and a resumed worker can do the same with its reconciled plan.

Where an unread marker sits (#1644): when no allowlisted block holds a marker line, the refusal
names the shapes on the last line whose ``assistant`` record holds one anywhere else, so the next
change to Claude Code's format is a one-line diagnosis, not a worker task (#1532). Each shape is
the record (an API-error one, or one whose ``message.role`` is missing or not ``assistant``, says
so), the content item's type and tool name, and the field's path within it, or the field's path
within the record outside ``message.content``'s items. A name is never printed whole: a string
that is not a plain word is quoted and cut at 40 characters, any other value is its JSON type. The
scan reads, as a closed list: records with ``type`` ``"assistant"``, every string anywhere in
them, object keys included, tested with the marker rule above (a key holding one is named as a
key of its field, never echoed). It reads no other record type: those carry what the
worker read (the brief, tool results, request copies, attachments) and quote markers as a matter
of course, so a report moved out of ``assistant`` records entirely gets the plain refusal. The
scan reads no plan: the refusal stands, and the allowlist above stays closed.
"""

import json
from collections.abc import Iterator, Sequence
from typing import NamedTuple, cast

OPEN = "PLAN_READY"
CLOSE = "END_PLAN_READY"
HANDBACK = "SubagentHandback"  # Claude Code's tool for a subagent's final report to its caller
RESUMES = ("PEER_PLAN", "PEER_PLAN_UNAVAILABLE")
ENVELOPE = "The coordinator sent a message while you were working:"  # Claude Code's, before the message


class Block(NamedTuple):
    """One allowlisted text block: its text, whether it is a hand-back report's message, and how
    many resumes precede it in the transcript."""

    text: str
    handback: bool
    resumes: int


class Refused(Exception):
    """The transcript holds no plan this reader takes; the message says why."""


def text_blocks(lines: list[str]) -> list[Block]:
    """The allowlisted assistant text blocks and hand-back messages of a transcript's lines, in
    file order."""
    texts: list[Block] = []
    resumes = 0
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record: object = json.loads(line)
        except ValueError:
            raise Refused(f"line {number} is not JSON: not a Claude Code transcript, or one still being written") from None
        if not isinstance(record, dict):
            raise Refused(f"line {number} is not a JSON object: not a Claude Code transcript")
        fields = cast(dict[str, object], record)
        if fields.get("type") == "user" and is_resume(fields.get("message")):
            resumes += 1
        if fields.get("type") != "assistant" or fields.get("isApiErrorMessage") is True:
            continue
        message = fields.get("message")
        if not isinstance(message, dict):
            continue
        body = cast(dict[str, object], message)
        content = body.get("content")
        if body.get("role") != "assistant" or not isinstance(content, list):
            continue
        for item in cast(list[object], content):
            if not isinstance(item, dict):
                continue
            block = cast(dict[str, object], item)
            text = block.get("text")
            if block.get("type") == "text" and isinstance(text, str):
                texts.append(Block(text, False, resumes))
            elif block.get("type") == "tool_use" and block.get("name") == HANDBACK:
                report = handback_message(block.get("input"))
                if report is not None:
                    texts.append(Block(report, True, resumes))
    return texts


def is_resume(message: object) -> bool:
    """Whether a user record's ``message`` is a paired-planning resume (the module docstring)."""
    if not isinstance(message, dict):
        return False
    content = cast(dict[str, object], message).get("content")
    text: object = content
    if isinstance(content, list):
        items = cast(list[object], content)
        first = cast(dict[str, object], items[0]) if items and isinstance(items[0], dict) else {}
        text = first.get("text") if first.get("type") == "text" else None
    if not isinstance(text, str):
        return False
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if lines and lines[0] == ENVELOPE:
        lines = lines[1:]
    return bool(lines) and lines[0].split()[0] in RESUMES


def handback_message(tool_input: object) -> str | None:
    """The report text of a ``SubagentHandback`` call's ``input``, or None for any other shape."""
    if not isinstance(tool_input, dict):
        return None
    message = cast(dict[str, object], tool_input).get("message")
    return message if isinstance(message, str) else None


def marker(line: str) -> str:
    """``OPEN``, ``CLOSE`` or "" for one line of a text block."""
    word = line.rstrip(" \t\r")
    return word if word in (OPEN, CLOSE) else ""


def last_plan(lines: list[str]) -> str:
    """The plan of the decisive text block (the module docstring), newline-terminated."""
    return last_plan_block(lines)[1]


def extract_plan(text: str) -> str:
    """Extract the last ``PLAN_READY`` ... ``END_PLAN_READY`` block from a single text message."""
    lines = text.split("\n")
    if not any(marker(line) for line in lines):
        raise Refused(f"no {OPEN} block in the worker's message")
    return _extract_from_lines(lines)


def comparable(plan: str) -> str:
    """A plan body as two copies of one plan agree on it: line endings made LF, then the blank
    lines at either edge trimmed (a CR-ended blank line survives the extractor's trim)."""
    return plan.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _extract_from_lines(decisive: list[str]) -> str:
    plan: list[str] | None = None
    body: list[str] | None = None
    for line in decisive:
        word = marker(line)
        if word == OPEN:
            if body is not None:
                raise Refused(f"the last {OPEN} block opens again before its {CLOSE}")
            body = []
        elif word == CLOSE:
            if body is None:
                raise Refused(f"the worker's last message with a marker has a {CLOSE} with no {OPEN} before it")
            plan, body = body, None
        elif body is not None:
            body.append(line)
    if body is not None:
        raise Refused(f"the last {OPEN} block is unterminated: no {CLOSE} line closes it")
    assert plan is not None
    text = "\n".join(plan).strip("\n")
    if not text.strip():
        raise Refused(f"the last {OPEN} block is empty")
    return text + "\n"


def decisive(blocks: list[Block], lines: Sequence[str]) -> tuple[int, str]:
    """The decisive block's position among ``blocks`` (a later handoff in the same transcript has
    a larger one) and its plan. ``lines`` are the transcript's that ``blocks`` were read from: a
    refusal for want of a marker names where one sits unread (the module docstring)."""
    position = -1
    for index, block in enumerate(blocks):
        if any(marker(line) for line in block.text.split("\n")):
            position = index
    if position < 0:
        raise Refused(f"no {OPEN} block in the worker's messages{unread_marker(lines)}")
    return position, _extract_from_lines(blocks[position].text.split("\n"))


def last_plan_block(lines: list[str]) -> tuple[int, str]:
    """``decisive`` over a transcript's lines."""
    return decisive(text_blocks(lines), lines)


def unread_marker(lines: Sequence[str]) -> str:
    """The refusal's tail naming the shapes of the last ``assistant`` record that holds a marker
    line, with its line number, or "" when none does (the module docstring). Called only when no
    allowlisted block holds one, so every shape it finds is one the reader skips."""
    at, shapes = 0, list[str]()
    for number, line in enumerate(lines, 1):
        try:
            record: object = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(record, dict) and cast(dict[str, object], record).get("type") == "assistant":
            found = list(dict.fromkeys(_record_shapes(cast(dict[str, object], record))))
            if found:
                at, shapes = number, found
    if not shapes:
        return ""
    return f"; a marker line sits in a shape this reader does not read, on line {at}: " + "; ".join(shapes)


def _record_shapes(fields: dict[str, object]) -> Iterator[str]:
    record = "assistant API-error record" if fields.get("isApiErrorMessage") is True else "assistant record"
    message = fields.get("message")
    body = cast(dict[str, object], message) if isinstance(message, dict) else {}
    if "role" not in body:
        record += " with no message.role"
    elif body.get("role") != "assistant":
        record += f" with message.role {_name(body.get('role'))}"
    # In the record's own field order; an absent, empty or non-object message is one more field.
    for key, value in fields.items():
        if key != "message" or not body:
            yield from (f"{record}, {where}" for where in _marker_paths({key: value}, "", "the record"))
            continue
        for part, inner in body.items():
            if part != "content" or not isinstance(inner, list):
                yield from (f"{record}, {where}" for where in _marker_paths({part: inner}, "message", ""))
                continue
            for item in cast(list[object], inner):
                if not isinstance(item, dict):
                    yield from (f"{record}, {where}" for where in _marker_paths(item, "message.content[]", ""))
                    continue
                block = cast(dict[str, object], item)
                name = block.get("name")
                shape = f"{record}, {_word(block.get('type'))} item" + (f" {_name(name)}" if isinstance(name, str) else "")
                yield from (f"{shape}, {where}" for where in _marker_paths(block, "", "the item"))


def _marker_paths(value: object, path: str, owner: str) -> Iterator[str]:
    """Where below ``value`` a marker line sits: ``field a.b[].c`` for a string holding one, and
    ``a key of field a.b`` (or ``a key of <owner>`` at the top, ``path`` empty) for an object key
    holding one, never echoed: a path through such a key spells it ``(a marker key)``."""
    if isinstance(value, str):
        if _holds_marker(value) and path:
            yield f"field {path}"
    elif isinstance(value, dict):
        for key, inner in cast(dict[str, object], value).items():
            if _holds_marker(key):
                yield f"a key of field {path}" if path else f"a key of {owner}"
            word = "(a marker key)" if _holds_marker(key) else _word(key)
            yield from _marker_paths(inner, f"{path}.{word}" if path else word, owner)
    elif isinstance(value, list):
        for inner in cast(list[object], value):
            yield from _marker_paths(inner, f"{path}[]", owner)


def _holds_marker(text: str) -> bool:
    return any(marker(line) for line in text.split("\n"))


def _word(value: object) -> str:
    """A key or item type as a diagnostic names it: bare when an identifier, else as ``_name``."""
    return value if isinstance(value, str) and value.isidentifier() else _name(value)


def _name(value: object) -> str:
    """A transcript value as a diagnostic names it, never whole: a string JSON-quoted and cut at 40
    characters, anything else its JSON type, so a plan held in one never reaches the
    refusal whole."""
    if isinstance(value, str):
        return json.dumps(value if len(value) <= 40 else value[:40] + "...")
    kinds = ((bool, "boolean"), (int, "number"), (float, "number"), (dict, "object"), (list, "array"))
    return next((f"({kind})" for cls, kind in kinds if isinstance(value, cls)), "(null)")

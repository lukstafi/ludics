"""The worker's ``PLAN_READY`` block, read from a native Claude worker's transcript (#1048).

A native Claude worker hands its plan back as the ``PLAN_READY`` ... ``END_PLAN_READY`` block of
its final report, and the coordinator sees that report only in a task notification. The report
comes in one of two shapes: a plain assistant text message, or (since early December 2026) the
``message`` of the worker's ``SubagentHandback`` tool call, with or without text before the block
(#1532). The
notification's "output file" (``<tmp>/<project>/<session>/tasks/<agent-id>.output``) is a symlink
to the worker's Claude Code transcript, ``~/.claude/projects/<project>/<session>/subagents/
agent-<agent-id>.jsonl``: one JSON object per line. ``save-plan`` reads the plan from there.

What the reader accepts, as a fail-closed allowlist: everything not named here is not read.

- The file: UTF-8, every non-blank line one JSON object. Anything else (a background Bash
  command's plain-text ``.output``, a line still being written) refuses the whole file.
- The records: only those with ``type`` ``"assistant"`` whose ``isApiErrorMessage`` is not
  ``true``, and whose ``message`` is an object with ``role`` ``"assistant"`` and a ``content``
  list. User records (the brief, coordinator messages, tool results), ``api-request-blob`` copies
  of the request, attachments and every other type are not read: they quote the brief and the
  files the worker read, ``PLAN_READY`` included.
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
``message.id`` and keep their order), and the last text block holding a marker line decides. Its markers must pair up, each ``PLAN_READY`` closed by
an ``END_PLAN_READY`` before the next opens, and its last pair is the plan, which must not be
blank. A decisive block that is unterminated, nested or stray refuses: an earlier complete block
is never taken in its place, since it is not the worker's last word.
"""

import json
from typing import cast

OPEN = "PLAN_READY"
CLOSE = "END_PLAN_READY"
HANDBACK = "SubagentHandback"  # Claude Code's tool for a subagent's final report to its caller


class Refused(Exception):
    """The transcript holds no plan this reader takes; the message says why."""


def text_blocks(lines: list[str]) -> list[tuple[str, bool]]:
    """The allowlisted assistant text blocks and hand-back messages of a transcript's lines, in
    file order, each with whether it is a hand-back message."""
    texts: list[tuple[str, bool]] = []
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
                texts.append((text, False))
            elif block.get("type") == "tool_use" and block.get("name") == HANDBACK:
                report = handback_message(block.get("input"))
                if report is not None:
                    texts.append((report, True))
    return texts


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
    return plan_block(lines)[2]


def extract_plan(text: str) -> str:
    """Extract the last ``PLAN_READY`` ... ``END_PLAN_READY`` block from a single text message."""
    lines = text.split("\n")
    if not any(marker(line) for line in lines):
        raise Refused(f"no {OPEN} block in the worker's message")
    return _extract_from_lines(lines)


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


def plan_block(lines: list[str]) -> tuple[int, int | None, str]:
    """The decisive text block's position among the transcript's allowlisted text blocks (a later
    handoff in the same transcript has a larger one), its position among the plain text blocks
    alone (what a reader before #1532 counted; None when it is a hand-back message, which that
    reader did not see), and its plan."""
    decisive: list[str] | None = None
    position = text_only = -1
    text_position: int | None = None
    for index, (text, from_handback) in enumerate(text_blocks(lines)):
        if not from_handback:
            text_only += 1
        split = text.split("\n")
        if any(marker(line) for line in split):
            decisive, position = split, index
            text_position = None if from_handback else text_only
    if decisive is None:
        raise Refused(f"no {OPEN} block in the worker's messages")
    return position, text_position, _extract_from_lines(decisive)

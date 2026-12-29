"""Bash's ``printf %q`` for the text guards, the wave driver and ``pr-review.sh``, which reads it as
``core.shell_quote``.

A module of its own because check-prompts needs this and nothing else of ``prreview``: read from
``prreview/core.py``, it made that whole import chain an input of every prompt guard.

``postmergecleanup/shellquote.py``'s ``bash_q`` is not this function. It computes bash 5's answer
for a non-ASCII word, which its suite compares with, where this one asks the bash that runs.
"""

import os
import re
import shlex
from collections.abc import Iterable

from ludics import proc

_Q_SPECIAL = frozenset(" \t\n'\"\\|&;()<>!{}*[]?^$`,")
_TILDE = re.compile(r"(^|[=:])~")  # the places a shell expands one


def shell_quote(word: str) -> str:
    """bash's ``printf '%q'``, for a refused call's message and the paths of the open threads the
    `unresolved` state names (which the shell's merge gate names with printf %q too). ASCII is
    quoted here: ``''`` for empty, ``$'...'`` when a control character is in it, otherwise
    backslashes before the characters bash quotes. A word with non-ASCII in it is quoted by bash
    itself: what printf %q makes of it depends on the locale and the platform's C library (under
    a UTF-8 locale on macOS ``naïve`` stays as is and ``€`` turns the word into ``$'...'``), which
    no table here would track. The bash is the one the forwarding shell ran (the bridge's), else
    the one on PATH, as pr-review.sh's ``#!/usr/bin/env bash`` finds it; without one, the C
    locale's form below.

    A ``~`` that opens the word or follows ``=`` or ``:`` is escaped whichever bash answers, as bash 5
    does: these commands are printed to be pasted. Here it leaves bash 3.2, whose ``printf %q`` prints
    such a ``~`` bare."""
    if word == "":
        return "''"
    if any(ord(c) >= 128 for c in word):
        quoted = _bash_printf_q(word)
        if quoted is not None:
            return quoted if quoted.startswith("$'") else _TILDE.sub(r"\1\~", quoted)
    if any(ord(c) < 32 or ord(c) >= 127 for c in word):
        return _ansi_c(word)
    quoted = _TILDE.sub(r"\1\~", "".join("\\" + c if c in _Q_SPECIAL else c for c in word))
    return "\\" + quoted if quoted.startswith("#") else quoted


def _ansi_c(word: str) -> str:
    """``word`` as bash's ``$'...'``, in ASCII."""
    out: list[str] = []
    named = {"\n": "\\n", "\t": "\\t", "\r": "\\r", "\a": "\\a", "\b": "\\b", "\f": "\\f",
             "\v": "\\v", "\x1b": "\\E", "'": "\\'", "\\": "\\\\"}
    for c in word:
        if c in named:
            out.append(named[c])
        elif 32 <= ord(c) < 127:
            out.append(c)
        else:
            out.extend(f"\\{b:03o}" for b in c.encode("utf-8", "surrogateescape"))
    return "$'" + "".join(out) + "'"


def shell_line(words: Iterable[str]) -> str:
    """``words`` on one line that bash and zsh read back as them: ``shlex.join``, but ``$'...'`` for a word
    with an unprintable character, whose newline would end the line. It starts no process."""
    return " ".join(shlex.quote(word) if word.isprintable() else _ansi_c(word) for word in words)


def _bash_printf_q(word: str) -> str | None:
    bash = os.environ.get(proc.BRIDGE_SHELL, "") or "bash"
    try:
        done = proc.run_tool(bash, ["-c", 'printf %q "$1"', "bash", word])
    except (OSError, ValueError):  # ValueError: a NUL, which no argv (and no bash word) holds
        return None
    return done.stdout if done.rc == 0 and done.stdout else None

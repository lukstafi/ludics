"""The coordinator's identity and lease token (fleet-worker.sh's ``coordinator_id``, ``check_identity``,
``token_file``, ``my_token``, ``gen_uuid``).

The identity is per SESSION, not per box: FLEET_COORDINATOR if set, else the harness identity
inherited as CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID or ANTIGRAVITY_CONVERSATION_ID. Nothing is
guessed from the process tree --
a parent pid is shared by sibling tabs and changes under command substitution. Its token lives
under that identity, so a second coordinator session on the same box holds a token of its own,
never the first's lease, and a restarted coordinator (new session id) must adopt explicitly with
``claim --take``.
"""

import re
import uuid
from typing import NoReturn

from ludics import cli
from ludics.fleetworker.config import Config

PROG = "fleet-worker.sh"

# Every variable an identity is read from, the first one set deciding, with what goes before its value.
# scripts/run-python-tests.py --foreign-env unsets them all, so that no test borrows its caller's.
IDENTITY = (
    ("FLEET_COORDINATOR", ""),
    ("CLAUDE_CODE_SESSION_ID", "session-"),
    ("CODEX_THREAD_ID", "codex-"),
    ("ANTIGRAVITY_CONVERSATION_ID", "agy-"),
)


def die(*parts: str) -> NoReturn:
    """``die``: ``fleet-worker.sh: <message>`` on stderr, exit 2."""
    cli.exit_with(2, *parts)


def coordinator_id(cfg: Config) -> str:
    return next((prefix + cfg.env[name] for name, prefix in IDENTITY if cfg.env.get(name)), "")


def check_identity(cfg: Config) -> str:
    """The identity, which is used verbatim as the token file's name, so it must be injective: no
    folding of characters. Refuses (exit 2) when there is none or it is unsafe."""
    ident = coordinator_id(cfg)
    if not ident:
        *harness, last = (name for name, _ in IDENTITY[1:])
        die(
            f"no coordinator identity: harness supplied none of {', '.join(harness)} or {last}",
            "-- set FLEET_COORDINATOR=<name> for this coordinator session",
        )
    if ident in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]+", ident):
        die(f"coordinator identity '{ident}' must be [A-Za-z0-9._-]+ (set FLEET_COORDINATOR)")
    return ident


def token_file(cfg: Config) -> str:
    return f"{cfg.path(cfg.state)}/tokens/{coordinator_id(cfg)}"


def my_token(cfg: Config) -> str:
    """``cat "$(token_file)"``: the token, trailing newlines dropped; empty when unreadable."""
    try:
        with open(token_file(cfg), encoding="utf-8", errors="surrogateescape") as f:
            return f.read().rstrip("\n")
    except OSError:
        return ""


def gen_uuid() -> str:
    """A fresh lowercase UUID: a halt's identity, a lease token."""
    return str(uuid.uuid4())

"""The words a test hands a far-side script or reads off its caller (farargs.py's THE NAMED ARGUMENTS).

``words`` gives every argument a case does not name as empty, so an argument added to a script edits no
case that is not about it."""

from collections.abc import Sequence

from ludics.fleetworker.farargs import NamedArgs


def words(args: NamedArgs, /, *rest: str, **given: str) -> list[str]:
    """``args``' words with ``given`` and the others empty, then ``rest``; a name it does not declare raises."""
    return [*args.words(**{**dict.fromkeys(args.names, ""), **given}), *rest]


def sent(argv: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """What a caller sent: its named arguments, and the words past their ``--``."""
    end = list(argv).index("--") if "--" in argv else len(argv)
    pairs = [word.partition("=") for word in argv[:end]]
    return {name: value for name, _, value in pairs}, list(argv[end + 1:])

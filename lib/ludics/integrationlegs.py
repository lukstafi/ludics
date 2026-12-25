"""``.github/integration-legs``: which local runs together judge a commit for a push workflow (ludics#964).

    # comment
    workflow .github/workflows/skill-scripts.yml
    leg linux scripts/py -m ludics.localci --platform ubuntu
    leg macos scripts/run-bash32.sh scripts/py -m ludics.localci --platform macos

Read at the commit judged, never from a default branch or a box's checkout: a merge that changes the
legs is judged by its own declaration. Two readers: ``execution tip-run --leg`` starts a leg's run only
when its command is exactly the one declared (fleetworker/tiprun.py), and ``pr-review.sh base`` takes a
pass of every leg as that workflow's verdict (prreview/base.py, THE INTEGRATION LEGS). Neither names a
project, a box or a leg.

BOUNDARY: one ``workflow`` line and one or more ``leg`` lines, blank and ``#`` lines aside, each a
keyword and its words split at blanks. A command's words are of WORD, so nothing is quoted or expanded.
Anything else is refused whole (``parse`` returns why): another keyword, a workflow that is not a file
of ``.github/workflows/``, a leg or a command named twice.
"""

import re
from dataclasses import dataclass

DIRECTORY, LEAF = ".github", "integration-legs"
PATH = f"{DIRECTORY}/{LEAF}"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
WORD = re.compile(r"[A-Za-z0-9_./=:@%+,-]+")
WORKFLOW = re.compile(r"\.github/workflows/[A-Za-z0-9._-]+\.ya?ml")


@dataclass(frozen=True)
class Legs:
    workflow: str
    commands: dict[str, list[str]]  # by leg, in the file's order


def parse(text: str) -> Legs | str:
    """The declaration, or why the text is none."""
    workflow = ""
    commands: dict[str, list[str]] = {}
    for number, line in enumerate(text.split("\n"), 1):
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if words[0] == "workflow" and len(words) == 2 and WORKFLOW.fullmatch(words[1]) and not workflow:
            workflow = words[1]
        elif (words[0] == "leg" and len(words) > 2 and NAME.fullmatch(words[1]) and words[1] not in commands
              and all(WORD.fullmatch(word) for word in words[2:]) and words[2:] not in commands.values()):
            commands[words[1]] = words[2:]
        else:
            return f"{PATH} line {number} is outside its grammar: {line.strip()!r}"
    if not workflow or not commands:
        return f"{PATH} names no {'leg' if workflow else 'workflow'}"
    return Legs(workflow, commands)

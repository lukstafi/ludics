"""The brief template's part names, the NAMEs each part may use, and the pure ``render`` (ludics#1625).

checkprompts/brieftemplate.py reads the shipped template with the very tables and renderer the wave
verbs use. It imports this module alone, and this module imports nothing of the ``ludics`` package:
an import added here joins check-prompts' import closure, and scripts/guard-import-closure.py then
refuses preflight's prompt guards until their triggers name it. wavebrief.py's header states the
placeholder grammar and what ``render`` refuses; waveprep.py's (THE PARTS) says what each part is.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

NAME = re.compile(r"[A-Z][A-Z0-9_]*")
PLACEHOLDER = re.compile(r"@@([A-Z][A-Z0-9_]*)@@")
# The NAMEs wave prep gives every part (waveprep.py's header says what each is); a wave's own vars
# may not shadow one.
BUILTIN = frozenset({"WAVE", "T", "N", "ISSUE", "SOURCE", "REPO", "ISSUE_REPO", "CHECKOUT", "WAVE_DIR", "WT", "BR",
                     "BASE", "BASE_ORIGIN", "SCR", "SCR_PARENT", "WORKER", "HOST", "MODE", "ACCEPTANCE", "EVIDENCE", "PROJECT",
                     "SLOT_WAIT", "SHORT_BOUND", "LEGLINES", "LEG", "LEG_ID", "LEG_WT", "LEG_CHECKOUT"})
# THE COMMON PARTS, in the brief's order; OWN are a kind's own, the rest are shipped once, shared.
COMMON = ("who.md", "where.md", "startup.md", "task.md", "tests.md", "requests.md", "blocking.md", "context.md",
          "landing.md", "checkpoint.md", "after-merge.md")
OWN = ("who.md", "tests.md", "blocking.md", "context.md")
SHARED = tuple(name for name in COMMON if name not in OWN)
PLAN_GATE = "plan-gate.md"  # wave prep --plan-gate's
PLANNING = ("planning-paired.md", "planning-paired+critique.md", PLAN_GATE)
SHIPPED_VARS = ("COORDINATOR", "MAIN")
# The parts under issue-wave/templates/review/ (wavereview.py) and the NAMEs each may use.
REVIEW_NAMES = frozenset({"WAVE", "KIND", "REPO", "PR", "SHA", "SHA8", "CHECKOUT", "MAIN"})
REVIEW_PART_NAMES: dict[str, frozenset[str]] = {
    "checkpoint.md": REVIEW_NAMES | {"BRIEF"},
    "ceilings.md": REVIEW_NAMES | {"FORK", "CEILING_RAISES"},
    "clone.md": REVIEW_NAMES | {"FORK"},
    "codex.md": REVIEW_NAMES | {"FORK", "PR_FILE", "CONTEXT_FILES"},
    "issue.md": REVIEW_NAMES | {"ISSUE", "ISSUE_N", "ISSUE_REPO"},
    "source.md": REVIEW_NAMES | {"SOURCE", "BRIEF"},
    "scope.md": REVIEW_NAMES | {"SCOPE_HEADING", "SCOPE_ISSUE", "SCOPE_DECISIONS"},
    "owed.md": REVIEW_NAMES | {"EVIDENCE_OWED"},
    "findings.md": REVIEW_NAMES | {"EVIDENCE_FINDINGS"},
    "confirm.md": REVIEW_NAMES | {"REVIEWED_SHA", "REVIEW_FILE", "INLINE_COMMENTS", "CONFIRM_SUMMARY", "CONFIRM_ROUND"},
    "measurement.md": REVIEW_NAMES | {"MEASURED_INPUTS_DIFF"},
    "verdict.md": REVIEW_NAMES | {"HEADING"},
}
# The part under issue-wave/templates/ab/ (waveabjudge.py) and its NAMEs.
AB_PART_NAMES: dict[str, frozenset[str]] = {
    "judge.md": frozenset({"REPO", "CHECKOUT", "DIR", "PAIR"}),
}
# The parts under issue-wave/templates/critique-audit/ (wavecritiques.py) and the NAMEs each may use.
CRITIQUE_AUDIT_PART_NAMES: dict[str, frozenset[str]] = {
    "prompt.md": frozenset({"REPO", "CHECKOUT", "DIR", "DIRECTION", "ID"}),
    "direction.md": frozenset(),
    "scope.md": frozenset(),
}


@dataclass(frozen=True)
class Part:
    name: str  # how a refusal names it: its path
    text: str


def value_problems(values: Mapping[str, str]) -> list[str]:
    problems: list[str] = []
    for name, value in values.items():
        if not NAME.fullmatch(name):
            problems.append(f"{name!r} is no placeholder name ([A-Z][A-Z0-9_]*)")
        found = PLACEHOLDER.search(value)
        if found:
            problems.append(f"the value of {name} holds the placeholder {found.group(0)}; a value is inserted as text,"
                            " never rendered, so it would reach the brief unrendered")
    return problems


def substitute(values: Mapping[str, str], found: re.Match[str]) -> str:
    return values.get(found.group(1), found.group(0))


def render(parts: Sequence[Part], values: Mapping[str, str]) -> str | list[str]:
    """The rendered text, or every reason it refuses."""
    problems = value_problems(values)
    if problems:
        return problems
    rendered: list[str] = []

    def fill(found: re.Match[str]) -> str:
        return substitute(values, found)

    for part in parts:
        for number, line in enumerate(part.text.split("\n"), 1):
            for found in PLACEHOLDER.finditer(line):
                if found.group(1) not in values:
                    problems.append(f"{part.name}:{number}: {found.group(0)} is not rendered (no value for {found.group(1)})")
        rendered.append(PLACEHOLDER.sub(fill, part.text).rstrip("\n"))
    if problems:
        return problems
    return "\n\n".join(rendered) + "\n"

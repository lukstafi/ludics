"""The reference brief template that ``wave prep`` renders (ludics#1072).

Every wave's brief used to come from the newest wave's private ``common-*.md``, copied forward
outside the repository, so a step a PR retired lived on in it: #1078 retired the worker's Auto-fix
step from SKILL.md and native-claude.md, and its brief text survived only in the coordinator's
state directory, where no diff, review or check could see it. The template now ships in
``issue-wave/templates/`` (waveprep.py's header, THE PARTS, is its contract), and this check reads
it with the project part this repository renders into it, ``.github/wave-brief.md``.

WHAT IT READS, a fail-closed allowlist. The obligation exists when
``lib/ludics/fleetworker/waveprep.py``, the code that looks the template up, is a file (a tree
without it has no template to keep, as the suites' trees of copied prompts do not).
- THE FILES, by the part names in fleetworker/briefparts.py. ``issue-wave/templates/`` holds
  ``shared`` (the ``SHARED`` and ``PLANNING`` parts, exactly: the sections every transport's brief
  states once), directories ``native-<kind>`` and ``cli-<kind>`` for a kind wave.json takes (claude, codex, gemini), optionally ``review`` (the
  review checkpoint's prompt, wavereview.py), ``ab`` (the blind A/B judge prompt, waveabjudge.py),
  and ``critique-audit`` (the critique-audit prompt and direction brief, wavecritiques.py), and
  nothing else. A kind's directory holds exactly
  the ``OWN`` parts: half a brief is not shipped, and no kind restates a planning part.
  ``native-claude`` and ``shared`` are required. ``review`` holds exactly ``REVIEW_PART_NAMES``'
  parts, ``ab`` exactly ``AB_PART_NAMES``', and ``critique-audit`` exactly
  ``CRITIQUE_AUDIT_PART_NAMES``'. All
  are regular files; anything missing or extra fails.
- THE NAMES. Each shipped part, and the project part, renders through briefparts' ``render``, the
  wave verbs' own, with one value for each NAME it may use: a common part the built-ins every task is given (no
  ISSUE, no SOURCE, no leg NAME; BASE_ORIGIN describes the resolved base),
  ``SHIPPED_VARS`` and PROJECT; a planning part the same (no ISSUE either: a paired --source task
  renders it, ludics#1491); the project part those of a common
  part but PROJECT; a ``review`` part the NAMEs ``REVIEW_PART_NAMES`` gives it, an ``ab``
  part the NAMEs ``AB_PART_NAMES`` gives it, a ``critique-audit`` part the NAMEs
  ``CRITIQUE_AUDIT_PART_NAMES`` gives it, and this
  repository's own review part, ``.github/review-checkpoint.md`` when it has one,
  ``REVIEW_NAMES``. A placeholder outside its set fails, named by its part and line, as prep
  (or ``wave review`` / ``wave render``) would refuse it.
- THE REFERENCES. In a backticked span, each blank-separated word that begins ``~/.claude/skills/``
  or ``~/ludics/`` (both read as this tree's root) or with a top-level entry of the tree and a
  ``/``, and is made of ``[A-Za-z0-9_.+*/-]`` only, names an existing file or directory (a ``*``
  word: one match at least). Where such a ``.md`` word's span is followed by ``, *<heading>*``
  (blanks and line breaks read as one blank), the file has a Markdown heading line with exactly
  that text.
- RETIRED. No part holds a line containing one of ``RETIRED``'s strings: the worker steps a PR
  retired from the brief, each with that PR. The PR that retires a brief step adds its
  string here.
- RUNTIME NAMES (#1631). Every worker kind's brief renders the parts in ``shared/``, so what only one
  runtime's worker needs goes in that kind's own directory. No line of a shared part (planning parts
  included) holds one of ``RUNTIMES``, in any case and also inside a longer word (``CODEX_HOME``,
  ``claude/w1``), outside the exact strings of ``RUNTIME_ALLOWED``. Both lists are closed: an allowed
  string in another spelling, or broken across lines, is refused.
- REQUIRED. Each shipped part or project part named in ``REQUIRED`` that is present in the tree
  contains its exact pinned text after whitespace normalization. The allowlist covers handoff-marker
  rules, the checkpoint's detector exemptions, convergence and design handoff, Gemini's
  managed-task wakeup instruction, and the project brief's macOS Bash 3.2 helper
  prescription and PR body records. It reads presence only, regardless of Markdown context, and leaves other wording
  and runtime behavior to review.

What it deliberately does NOT read: the prose's meaning outside ``REQUIRED``; a runtime's name in any
part outside ``shared/`` (a kind's own parts, the project part, ``review``, ``ab``,
``critique-audit``); in a shared part, a vendor or model name, a name split by markup or a line break,
or a sentence that fits one runtime without naming it; whether the template
states each other rule a worker needs (the template is where those rules live, and SKILL.md's *The
brief* only says what a task part adds: that is the review of the diff that changes either); a word
of any other shape (an absolute path, a relative ``../``, a placeholder-built path); a heading named
in any other form; wave directories, which are not in the repository.
"""

import re

from ludics.checkprompts.tree import Report, Tree
from ludics.fleetworker.briefparts import (
    AB_PART_NAMES, BUILTIN, CRITIQUE_AUDIT_PART_NAMES, OWN, PLANNING, REVIEW_NAMES, REVIEW_PART_NAMES, SHARED, SHIPPED_VARS,
    Part, render,
)

TEMPLATES = "issue-wave/templates"
KINDS = ("claude", "codex", "gemini")
PROJECT_PART = ".github/wave-brief.md"
REVIEW = "review"
AB_DIR = "ab"
CRITIQUE_AUDIT_DIR = "critique-audit"
EXTRA_DIRS: dict[str, tuple[str, dict[str, frozenset[str]]]] = {
    REVIEW: ("wave review", REVIEW_PART_NAMES),
    AB_DIR: ("wave ab judge", AB_PART_NAMES),
    CRITIQUE_AUDIT_DIR: ("wave audit-critiques", CRITIQUE_AUDIT_PART_NAMES),
}
SHARED_DIR = "shared"
REQUIRED_KIND = "native-claude"
REVIEW_PROJECT_PART = ".github/review-checkpoint.md"
NOT_COMMON = frozenset({"ISSUE", "SOURCE", "LEGLINES", "LEG", "LEG_ID", "LEG_WT", "LEG_CHECKOUT"})
COMMON_NAMES = (BUILTIN - NOT_COMMON) | frozenset(SHIPPED_VARS)
PLANNING_NAMES = COMMON_NAMES  # a paired --source task renders the planning parts too (ludics#1491)
PROJECT_NAMES = COMMON_NAMES - {"PROJECT"}
RETIRED: tuple[tuple[str, str], ...] = (
    ("set_monitor", "#1078 retired the worker's Auto-fix step"),
    ("auto_fix", "#1078 retired the worker's Auto-fix step"),
    ("FLEET_AUTOFIX_OFF", "#1078 retired the worker's Auto-fix step"),
    ("Auto-fix off", "#1078 retired the worker's Auto-fix step"),
)
# The runtimes that run a worker: each kind, and the names the gemini kind's CLI goes by.
RUNTIMES = (*KINDS, "antigravity", "agy")
RUNTIME = re.compile("|".join(RUNTIMES), re.IGNORECASE)
RUNTIME_ALLOWED: tuple[str, ...] = (
    "~/.claude/skills/",  # where every kind's worker finds the skills
    '"Local Codex review"',  # the PR body section named after the reviewer, whoever the worker is
    "'@codex review'",  # the comment that asks the PR's reviewer for a round
)
REQUIRED: tuple[tuple[str, str, str], ...] = (
    (f"{TEMPLATES}/cli-gemini/who.md",
     "Start every final message with its handoff marker on the first line.",
     "#1357 pins the Gemini final-message first-line rule"),
    (f"{TEMPLATES}/cli-gemini/who.md",
     "Start every hand-back turn's final message with `HANDBACK @@T@@` on its first line, with nothing before it",
     "#1308 pins the Gemini hand-back first-line rule"),
    (f"{TEMPLATES}/cli-gemini/blocking.md",
     "When `run_command` returns a managed task, stop calling tools and wait for agy's reactive wakeup without polling.",
     "#1351 pins the Gemini managed-task wakeup rule"),
    (f"{TEMPLATES}/cli-gemini/tests.md",
     "When `run_command` returns a managed task, stop calling tools and wait for agy's reactive wakeup without polling.",
     "#1351 pins the Gemini managed-task wakeup rule"),
    (f"{TEMPLATES}/{SHARED_DIR}/after-merge.md",
     "Start your final reply with the plain line `HANDBACK @@T@@`, before any heading or prose.",
     "#1308 pins the shared hand-back first-line rule"),
    (f"{TEMPLATES}/{REVIEW}/checkpoint.md",
     "When requesting a detector exemption, name what ends it and what evidence the state's owner provides to justify"
     " suppressing the alert. Failing toward the alert with a documented boundary is an acceptable answer.",
     "#1736 pins the reviewer's detector exemption rule"),
    (f"{TEMPLATES}/{REVIEW}/confirm.md",
     "For each new finding, cite any confirm since the latest at-open that requested the machinery or whose fix"
     " introduced it, or say none did. Check the last confirm since that at-open. If its last nonblank line before"
     " the footer is a valid `VERDICT: blocking` with a positive blocking count, a finding with such a citation"
     " blocks only on one of ship-pr's after-round-six grounds below, even across invariants."
     " Name that ground or mark the finding a suggestion.",
     "#1736 pins the confirm threshold and provenance"),
    (f"{TEMPLATES}/{REVIEW}/confirm.md",
     "The PR introduces or materially worsens a defect that materially impairs intended use, causes a consequential"
     " regression in supported behaviour, or substantially risks data loss, corruption or unauthorized access in"
     " intended use, foreseeable mistakes or abuse. - The finding invalidates the central claim or its evidence."
     " - The PR body, comments or reviews show a failing non-advisory check on this head. Exclude a documented"
     " owned base red (same check and test failing at the base tip, launches halted and owner named by the"
     " coordinator). Do not query CI.",
     "#1736 pins the blocking grounds"),
    (f"{TEMPLATES}/{SHARED_DIR}/checkpoint.md",
     "Accept a detector exemption only with a bound and evidence from the state's owner."
     " You may decline it and fail toward the alert with a documented boundary.",
     "#1736 pins the worker's detector exemption rule"),
    (f"{TEMPLATES}/{SHARED_DIR}/checkpoint.md",
     "the last two confirms since the latest at-open both have positive blocking counts and the finding concerns machinery"
     " any earlier confirm since that at-open requested or its fix added. Propose one design, considering removal first.",
     "#1736 pins the worker's design handoff"),
    (f"{TEMPLATES}/{SHARED_DIR}/checkpoint.md",
     "Before every `CONFIRM_REQUEST`, here and in the items below, fetch @@MAIN@@ and run the `merge-build --recheck-only`"
     " of *Requests* on the head you will name, and send the request only on its exit 0.",
     "#2030 pins the merged-tree check before a confirm"),
    (f"{TEMPLATES}/{SHARED_DIR}/checkpoint.md",
     "before the request, put on the PR what `~/.claude/skills/ship-pr/scripts/pr-review.sh run-evidence <run dir>...`"
     " prints for that check and for each run the PR cites, and supply every fact it names as `MISSING`.",
     "#2275 pins the evidence lines before a confirm"),
    (f"{TEMPLATES}/{SHARED_DIR}/checkpoint.md",
     "run the `merge-build` of *Requests* with `--plan-only` in place of `--recheck-only`: each `evidence owed` line is"
     " a run to make or request.",
     "#2434 pins the owed evidence before a review"),
    (PROJECT_PART,
     "So before merging, run via `scripts/run-bash32.sh` (which prepends `/bin` to `PATH` and verifies `env bash --version` is 3.2), slot-wrapped, every suite your change reaches:",
     "#1385 pins the macOS Bash 3.2 helper prescription in the project brief"),
    (PROJECT_PART,
     "a `run-evidence` line for each local check, Pyright included. A `CONFIRM_REQUEST`, or the merge where there is none,"
     " also needs the table that `scripts/py -m ludics.bash5 lukstafi/ludics#<pr>` prints once CI is green.",
     "#2434 pins the records before a confirm in the project brief"),
)
SPAN = re.compile(r"`([^`\n]+)`")
WORD = re.compile(r"[A-Za-z0-9_.+*/-]+")
HEADING_AFTER = re.compile(r"\A, \*([^*]+)\*")
HEADING_LINE = re.compile(r"#+[ \t]+(.*?)[ \t]*#*[ \t]*")


def check_brief_template(report: Report, tree: Tree, *, prep: str) -> None:
    parts = template_files(report, tree, prep)
    if parts is None:
        return
    if tree.is_file(PROJECT_PART):
        parts.append((PROJECT_PART, PROJECT_NAMES))
    if tree.is_file(REVIEW_PROJECT_PART):
        parts.append((REVIEW_PROJECT_PART, REVIEW_NAMES))
    bad = False
    for rel, allowed in parts:
        text = tree.read(rel)
        if text is None:
            report.ko(rel, "cannot be read")
            bad = True
            continue
        for problem in (name_problems(rel, text, allowed) + reference_problems(tree, text)
                        + retired_problems(text) + runtime_problems(rel, text) + required_problems(rel, text)):
            report.ko(rel, problem)
            bad = True
    if not bad:
        report.ok(f"the brief template ({len(parts)} parts) renders, its references exist, it holds no retired step,"
                  " and its shared parts name no runtime")


def template_files(report: Report, tree: Tree, prep: str) -> list[tuple[str, frozenset[str]]] | None:
    listed = tree.names(TEMPLATES)
    if listed is None:
        report.ko(prep, f"{TEMPLATES}/ is missing: wave prep's shipped brief template lives there (waveprep.py, THE PARTS)")
        return None
    out: list[tuple[str, frozenset[str]]] = []
    bad = False
    kinds = {f"{transport}-{kind}" for transport in ("native", "cli") for kind in KINDS}
    for name in sorted(listed):
        if name not in kinds | {SHARED_DIR, *EXTRA_DIRS} or tree.is_link(f"{TEMPLATES}/{name}"):
            specials = (SHARED_DIR, *EXTRA_DIRS)
            special_text = f"{', '.join(specials[:-1])} or {specials[-1]}"
            report.ko(f"{TEMPLATES}/{name}", f"is no template directory: native-<kind> or cli-<kind> (kinds: {', '.join(KINDS)}),"
                                             f" {special_text}")
            bad = True
            continue
        inside = tree.names(f"{TEMPLATES}/{name}")
        if inside is None:
            report.ko(f"{TEMPLATES}/{name}", "is not a directory")
            bad = True
            continue
        extra_spec = EXTRA_DIRS.get(name)
        reader = extra_spec[0] if extra_spec is not None else "wave prep"
        allowed = tuple(extra_spec[1]) if extra_spec is not None else SHARED + PLANNING if name == SHARED_DIR else OWN
        for extra in sorted(set(inside) - set(allowed)):
            report.ko(f"{TEMPLATES}/{name}/{extra}", f"is no part {reader} reads there (it reads {', '.join(allowed)})")
            bad = True
        for part in allowed:
            rel = f"{TEMPLATES}/{name}/{part}"
            if not tree.is_file(rel) or tree.is_link(rel):
                report.ko(rel, f"is missing, or no regular file: {reader} looks this shipped part up")
                bad = True
                continue
            out.append((rel, extra_spec[1][part] if extra_spec is not None else PLANNING_NAMES if part in PLANNING else COMMON_NAMES))
    for needed, what in ((REQUIRED_KIND, "the reference native-Claude brief's own parts"),
                         (SHARED_DIR, "the parts every transport's brief shares")):
        if needed not in listed:
            report.ko(TEMPLATES, f"has no {needed}/: {what}")
            bad = True
    return None if bad else out


def name_problems(rel: str, text: str, allowed: frozenset[str]) -> list[str]:
    result = render([Part(rel, text)], {name: "x" for name in allowed})
    return result if isinstance(result, list) else []


def top_entries(tree: Tree) -> set[str]:
    return set(tree.names("") or [])


def reference_problems(tree: Tree, text: str) -> list[str]:
    problems: list[str] = []
    tops = top_entries(tree)
    for span in SPAN.finditer(text):
        for word in span.group(1).split():
            rel = referenced(word, tops)
            if rel is None:
                continue
            exists = bool(tree.glob(rel)) if "*" in rel else tree.is_file(rel) or tree.names(rel.rstrip("/")) is not None
            if not exists:
                problems.append(f"`{word}` names no file of this tree")
                continue
            if rel.endswith(".md") and span.group(1).strip() == word:
                after = HEADING_AFTER.match(" ".join(text[span.end():span.end() + 300].split()))
                if after and after.group(1) not in headings(tree, rel):
                    problems.append(f"`{word}`, *{after.group(1)}*: {rel} has no heading with that text")
    return problems


def referenced(word: str, tops: set[str]) -> str | None:
    for prefix in ("~/.claude/skills/", "~/ludics/"):
        if word.startswith(prefix):
            word = word[len(prefix):]
            break
    else:
        if word.split("/", 1)[0] not in tops or "/" not in word:
            return None
    if not WORD.fullmatch(word) or ".." in word.split("/"):
        return None
    return word


def headings(tree: Tree, rel: str) -> set[str]:
    found: set[str] = set()
    for line in (tree.read(rel) or "").split("\n"):
        match = HEADING_LINE.fullmatch(line)
        if match:
            found.add(match.group(1))
    return found


def retired_problems(text: str) -> list[str]:
    problems: list[str] = []
    for number, line in enumerate(text.split("\n"), 1):
        for needle, why in RETIRED:
            if needle in line:
                problems.append(f"line {number} holds {needle!r}, a retired brief step ({why})")
    return problems


def runtime_problems(rel: str, text: str) -> list[str]:
    if not rel.startswith(f"{TEMPLATES}/{SHARED_DIR}/"):
        return []
    problems: list[str] = []
    for number, line in enumerate(text.split("\n"), 1):
        for allowed in RUNTIME_ALLOWED:
            # Blanks, not nothing: the text around an allowed string must not join into a name.
            line = line.replace(allowed, " " * len(allowed))
        found = dict.fromkeys(match.group() for match in RUNTIME.finditer(line))
        if found:
            problems.append(f"line {number} names a runtime ({', '.join(found)}), but every worker kind's brief renders"
                            " this part: say it without the name, or in that kind's own parts (#1631)")
    return problems


def required_problems(rel: str, text: str) -> list[str]:
    normalized = " ".join(text.split())
    return [f"missing pinned sentence {needle!r} ({why})"
            for path, needle, why in REQUIRED if path == rel and needle not in normalized]

"""``wave decide`` and ``wave decisions``: a design decision recorded where the maintainer will read it.

A wave takes design decisions without the maintainer in the loop: a recommendation posted before
launch, a call made at night when a worker escalates. wave-20261111-ocannl merged a solver change
that way, on two independent plans and four backends, and the only trace was a comment on the
issue. The maintainer's rule (2026-11-13) is that the wave does not hold such a change, and that
every decision taken is surfaced: on the issue, by a label, and in a ledger the project keeps.

    wave decide <wave.json> <issue number> --tier 2|mid-wave|3 --call <one line> --body-file <file>
                --by <model> [--task <task> | --issue-wide] [--posted <url>]
    wave decisions <wave.json>

WHAT ``decide`` DOES, in this order:

1. Every call, including a retry or a ``--posted`` recovery, must supply a body that passes
   ``read_body_file`` before the lock: a readable regular file of nonblank UTF-8 text without NUL.
   THE TIER says whose decision it is, and the body's first line must agree, since a comment's
   heading is how the next wave's decision gate tells a wave's own post from a maintainer decision
   (issue-wave SKILL.md, *Decision gate*):
     2         the wave's recommendation before launch, veto-able
     mid-wave  a call the coordinator took during the wave (an escalation answered, a plan approved)
     3         the maintainer's answer, posted on their behalf
   A tier-3 body starts ``## Decision update (maintainer, via the wave coordinator)``. A body of any
   other tier that starts with ``## Decision`` is refused: it would read as the maintainer's.
   A SCOPE DECISION (ludics#1693), the coordinator's narrowing of one task's assignment, is a
   ``mid-wave`` call (a tier-2 recommendation is veto-able, and the review would read it as
   binding) whose body starts with exactly the line ``scope_heading`` gives, ``## Scope decision
   (<wave>, <task>)``, with ``--task`` naming that task: ``wave review`` quotes such comments to the
   task's reviewer as part of the assignment (wavereview.py, step 6), and reads no other spelling,
   so a body whose first line is a heading starting ``Scope decision`` (any case) in any other form
   or tier is refused rather than posted unread or misread. So is one that spells a placeholder
   (``@@NAME@@``), which the review's render refuses, and one on another issue than the task's prep
   record names (its launch record's issue, or a source task's source issue), which the review
   never reads. A posted one prints a NOTE: a decision that widens the scope again reaches the
   reviewer through a fresh at-open review only, since a confirm judges the change since its head.
2. Select the task with ``--task``, or the issue itself with ``--issue-wide``. Omit both to reuse
   the only target recorded for this issue and call (issue-wide for a new call). Several targets
   require an explicit choice. A record of this issue, call and target BY THE SAME AUTHORITY
   (the maintainer for tier 3, the wave for the other two) in ``<wave dir>/decisions.jsonl``
   is the decision already made: it is printed
   again, and nothing is posted twice. The maintainer's answer to a call the wave recorded is
   another decision, in the wave's own words or not: it is posted and recorded.
   A SCOPE DECISION is not matched by its call: the issue's comments, not the ledger, are what the
   review reads, and only a post makes a call the newest there, so a repeated call is posted again.
   What any call matches first is its ``--posted <url>``: a record of that URL is the recovery
   already made, so replaying a recovery records nothing twice.
   ONE CALL AT A TIME per wave: steps 2 to 6 run under an exclusive ``flock`` on
   ``<wave dir>/decisions.lock``, WAITED for, so a retry that overlaps the first call's post reads
   the record that call wrote instead of an empty ledger. The wait is bounded by the holder's own
   bounds (``pr-review.sh comment``'s retries, the ``gh`` timeout).
3. The lease (not the halt).
4. The comment, on ``<issue_repository>#<N>`` through ``pr-review.sh comment``: with
   ``--coordinator <model>``, whose footer marks the wave's own post, for tiers 2 and mid-wave;
   plain for tier 3, with the target inserted below the required heading. Every tier posts the
   text step 1 checked, from a fresh temporary regular file in the wave directory: ``--body-file``
   is read once and never rewritten, so replacing it during the wait for the lock changes nothing.
   An ambiguous post (exit 3) refuses with exit 4: read the issue, and re-run with the posted
   target and ``--posted <url>`` when the comment is there. Recovery trusts the supplied URL and
   target, without reading the remote comment.
5. The label ``design-joint`` on the issue (``gh issue edit --add-label``). A tracker without the
   label is a ``NOTE``, not a refusal: the record is what the ledger reads.
6. The record, appended to ``decisions.jsonl``: when, the issue, the tier, the task, the call, who
   decided (``maintainer``, or ``coordinator of <wave> (<model>)``), the comment's URL, and the
   status a ledger row starts with: ``ok`` for the maintainer's own, ``unreviewed`` for the wave's.

``decisions`` prints the wave's records as the rows of the project's ledger, newest first:
``| date | issue | the call | who decided | comment | status |``, under that header. A wave's own
record that the maintainer's record of the same issue, call and target answers is not printed: the
maintainer's row is the decision, and the wave's would stay ``unreviewed`` beside it. The coordinator
adds them to the project's ledger file in ONE close-out commit per wave, so the ledger is no file
every worker appends to. Which file that is, and its review, are the project's.

Old tier-3 records with no task take their target from preceding JSONL records alone, in append
order. An ambiguous answer is shown for reconciliation and answers no row. No history is rewritten.
The target comes only from flags and records, never free text. Only the first nonblank body line
is classified, apart from the scope placeholder check above. Neither verb reads the project ledger.

Exit: 0 recorded (or already); 1 refused; 2 usage; 4 the anchor or GitHub did not answer.
"""

import fcntl
import json
import os
import re
import tempfile
from typing import Any, cast

from ludics import cli, proc
from ludics.fleetworker.config import Config
from ludics.fleetworker.execution import gh_timeout
from ludics.fleetworker.identity import die
from ludics.fleetworker.lease import anchor_gate
from ludics.fleetworker.transport import run, substitution
from ludics.fleetworker.wave import REVIEW_NAME, USAGE, Wave, load_wave, utc_now
from ludics.fleetworker.wavebrief import PLACEHOLDER
from ludics.fleetworker.wavelaunch import record_of
from ludics.fleetworker.waveprep import TASK
from ludics.prreview.reply import read_body_file

TIERS = ("2", "mid-wave", "3")
MAINTAINER_HEADING = "## Decision update (maintainer, via the wave coordinator)"
LABEL = "design-joint"
HEADER = "| date | issue | the call | who decided | comment | status |\n| --- | --- | --- | --- | --- | --- |"


def scope_heading(wave: str, task: str) -> str:
    """A scope decision's first line (the header, step 1), the one ``wave review`` reads."""
    return f"## Scope decision ({wave}, {task})"


def ledger_path(wave: Wave) -> str:
    return os.path.join(wave.directory, "decisions.jsonl")


def target_of(records: list[dict[str, Any]], issue: str, call: str) -> str | None:
    """An empty string means issue-wide. None means the caller must disambiguate."""
    targets = {e["task"] for e in records if e.get("issue") == issue and e.get("call") == call and e["task"] is not None}
    return next(iter(targets), "") if len(targets) <= 1 else None


def records_of(wave: Wave) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        with open(ledger_path(wave), encoding="utf-8") as f:
            for line in f:
                try:
                    entry: Any = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    record = cast(dict[str, Any], entry)
                    if not record.get("task"):
                        # A task added later must never reopen a historical approval.
                        legacy = maintainers(record) and not record.get("issue_wide")
                        record["task"] = target_of(out, record.get("issue", ""), record.get("call", "")) if legacy else ""
                    out.append(record)
    except FileNotFoundError:
        pass
    return out


def maintainers(entry: dict[str, Any]) -> bool:
    """The record is the maintainer's own decision, not the wave's."""
    return entry.get("tier") == "3"


def refused(issue: str, why: str, rc: int = 1) -> int:
    cli.say(f"WAVE DECIDE {'REFUSED' if rc == 1 else 'UNKNOWN'} {issue}: {why}")
    return rc


def cmd_decide(cfg: Config, args: list[str]) -> int:
    if len(args) < 2 or args[0].startswith("--") or not args[1].lstrip("#").isdigit():
        die(f"wave decide: name the wave file and the issue's number; usage: {USAGE}")
    opts = {"--tier": "", "--call": "", "--body-file": "", "--by": "", "--task": "", "--posted": ""}
    issue_wide = False
    rest = args[2:]
    while rest:
        if rest[0] == "--issue-wide":
            issue_wide = True
            rest = rest[1:]
            continue
        if rest[0] not in opts or len(rest) < 2:
            die(f"wave decide: {'unknown option ' + rest[0] if rest[0] not in opts else rest[0] + ' needs a value'}; usage: {USAGE}")
        if rest[0] == "--task" and not rest[1]:
            die("wave decide: --task needs a value")
        opts[rest[0]] = rest[1]
        rest = rest[2:]
    wave = load_wave(args[0], "decide")
    tier, call, by, task = opts["--tier"], " ".join(opts["--call"].split()), opts["--by"], opts["--task"]
    if tier not in TIERS:
        die(f"wave decide: --tier is one of {', '.join(TIERS)}, not {tier!r}")
    if not call:
        die("wave decide: --call takes the decision in one line (the ledger's row)")
    if not REVIEW_NAME.fullmatch(by):
        die("wave decide: --by takes the coordinator's model, as letters, digits, spaces and . _ + / - (e.g. 'Claude Opus 5.5')")
    if task and not TASK.fullmatch(task):
        die(f"wave decide: --task {task!r} does not match {TASK.pattern}")
    if task and issue_wide:
        die("wave decide: choose either --task or --issue-wide")
    body = read_body_file("wave decide", opts["--body-file"])
    issue = f"{wave.issue_repository}#{args[1].lstrip('#')}"
    first = next((line.strip() for line in body.splitlines() if line.strip()), "")
    if tier == "3" and first != MAINTAINER_HEADING:
        return refused(issue, f"a tier-3 body starts with the line {MAINTAINER_HEADING!r}: the heading says whose decision it is")
    if tier != "3" and re.match(r"#+\s*Decision\b", first):
        return refused(issue, f"a tier-{tier} body starts {first[:60]!r}, which reads as the maintainer's decision; head it as the"
                              " wave's own (a recommendation, the coordinator's decision)")
    scope = bool(re.match(r"#+\s*scope decision", first, re.IGNORECASE))
    if scope:
        why = scope_refusal(wave, tier, task, first, body, args[1].lstrip("#"))
        if why:
            return refused(issue, why)
    with open(os.path.join(wave.directory, "decisions.lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        return decided(cfg, wave, issue, tier, call, by, task if task or issue_wide else None, body,
                       opts["--posted"], scope)


def scope_refusal(wave: Wave, tier: str, task: str, first: str, body: str, number: str) -> str:
    """Why a scope decision's body would never reach its task's reviewer (the header, step 1), or ""."""
    if tier != "mid-wave":
        return f"a scope decision is the coordinator's mid-wave call, not tier {tier}: the review reads it as binding scope"
    if not task or first != scope_heading(wave.wave, task):
        return (f"a scope decision starts with exactly the line {scope_heading(wave.wave, task or '<task>')!r}, with --task"
                f" naming that task, not {first[:80]!r}: wave review reads that heading only")
    found = PLACEHOLDER.search(body)
    if found:
        return f"a scope decision is quoted into the review's rendered prompt, which refuses the placeholder {found.group(0)}: write it otherwise"
    try:
        with open(os.path.join(wave.directory, "prep", f"{task}.json"), encoding="utf-8") as f:
            manifest: Any = json.load(f)
    except (OSError, ValueError):
        return ""
    launch = record_of(cast(dict[str, Any], manifest).get("launch")) if isinstance(manifest, dict) else None
    if launch is not None and launch.number != number:
        return (f"{task}'s review reads the scope decisions on {wave.issue_repository}#{launch.number}, the issue its prep"
                f" recorded, not #{number}")
    return ""


def decided(cfg: Config, wave: Wave, issue: str, tier: str, call: str, by: str, task: str | None, body: str,
            url: str, scope: bool) -> int:
    """Steps 2 to 6, under the wave's decisions lock."""
    records = records_of(wave)
    if url and any(e.get("url") == url for e in records):
        cli.say(f"WAVE DECIDE {issue}: already recorded ({url}); nothing posted")
        return 0
    if task is None:
        task = target_of(records, issue, call)
        if task is None:
            return refused(issue, "this call has several targets, select one with --task <task> or --issue-wide")
    for entry in records:
        if (not scope and entry.get("issue") == issue and entry.get("call") == call and entry["task"] == task
                and maintainers(entry) == (tier == "3")):
            cli.say(f"WAVE DECIDE {issue}: already recorded ({entry.get('url')}); nothing posted")
            return 0
    gated = anchor_gate(cfg, "WAVE DECIDE", issue, True)
    if gated != 0:
        return gated
    if not url:
        helper = os.path.join(cfg.checkout, "ship-pr", "scripts", "pr-review.sh")
        footer = ["--coordinator", by]
        if tier == "3":
            footer = []
            target = f"**Task** `{task}`" if task else "**Issue-wide**"
            answer = body.lstrip().removeprefix(MAINTAINER_HEADING).lstrip("\r\n")
            body = f"{MAINTAINER_HEADING}\n\n{target}\n\n{answer}"
        # The helper reads a path, and the caller's file may no longer hold the text the heading checks passed.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=wave.directory) as post:
            post.write(body)
            post.flush()
            done = run([helper, "comment", issue, "--body-file", post.name, *footer], capture=True)
        lines = substitution(done.out).splitlines()
        url = lines[-1].strip() if lines else ""
        if done.rc == 3:
            # Another task may record this call before recovery, changing what omission means.
            selection = f"--task {task}" if task else "--issue-wide"
            return refused(issue, "pr-review.sh comment exit 3: the comment may or may not be posted. Read the issue; when it is"
                                  f" there, re-run with --posted <its URL> and {selection}, else retry with {selection}", 4)
        if done.rc != 0 or not url.startswith("https://"):
            return refused(issue, f"pr-review.sh comment exit {done.rc}: nothing posted, nothing recorded")
    labelled = proc.run_tool("gh", ["issue", "edit", issue.rsplit("#", 1)[1], "--repo", wave.issue_repository, "--add-label", LABEL],
                             timeout=gh_timeout(cfg))
    if labelled.rc != 0:
        cli.say(f"WAVE DECIDE NOTE {issue}: the label {LABEL} was not added (gh exit {labelled.rc}: {labelled.stderr.strip()[-160:]})")
    record: dict[str, Any] = {
        "at": utc_now(), "issue": issue, "tier": tier, "task": task, "call": call,
        "who": "maintainer" if tier == "3" else f"coordinator of {wave.wave} ({by})", "url": url,
        "status": "ok" if tier == "3" else "unreviewed",
    }
    if tier == "3" and not task:
        record["issue_wide"] = True
    with open(ledger_path(wave), "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    cli.say(f"WAVE DECIDE {issue}: tier {tier} recorded as {record['status']}: {call} ({url})")
    if scope:
        cli.say(f"WAVE DECIDE NOTE {issue}: {task}'s reviewer reads this at its next review; a decision that widens the scope again"
                " reaches it through a fresh at-open review only (wave review ... --kind at-open, with --again on a head already"
                " reviewed), since a confirm judges the change since its reviewed head")
    return 0


def cell(text: str) -> str:
    """A table cell: one line, its pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def cmd_decisions(cfg: Config, args: list[str]) -> int:
    if len(args) != 1 or args[0].startswith("--"):
        die(f"wave decisions: name the wave file; usage: {USAGE}")
    wave = load_wave(args[0], "decisions")
    every = records_of(wave)
    answered = {(e.get("issue"), e.get("call"), e["task"]) for e in every if maintainers(e) and e["task"] is not None}
    kept = [e for e in every if maintainers(e) or (e.get("issue"), e.get("call"), e["task"]) not in answered]
    # Newest first; records of one second keep the file's order, its last line the newest.
    records = [e for _, _, e in sorted(((str(e.get("at", "")), n, e) for n, e in enumerate(kept)), key=lambda t: t[:2], reverse=True)]
    if not records:
        cli.say(f"WAVE DECISIONS {wave.wave}: none recorded")
        return 0
    cli.say(HEADER)
    for entry in records:
        task = entry["task"]
        prefix = "[ambiguous task] " if task is None else f"[`{task}`] " if task else ""
        cli.say(f"| {str(entry.get('at', ''))[:10]} | {cell(str(entry.get('issue', '')))} | {cell(prefix + str(entry.get('call', '')))} |"
                f" {cell(str(entry.get('who', '')))} | [comment]({entry.get('url', '')}) | {cell(str(entry.get('status', '')))} |")
    return 0

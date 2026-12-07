"""``wave ab judge``: one blind judge family over ``wave ab-pairs``'s pairs (ludics#1546).

issue-wave/references/ab-judging.md gave the Codex, Gemini and Claude judges as pasted shell and
``scripts/py -c`` snippets that no test ran. One of them let a Stop hook replace 15 verdicts
(#1434), and the codex one wrote its ``-o`` straight to ``verdict.json``, so a run that died
before writing left an earlier run's verdict to be read as its own. This verb is those snippets
once, with the argv, working directory and output handling unit-tested:

    fleet-worker.sh wave ab judge <claude|codex|gemini> --pairs <dir> --out <dir> --checkout <dir>
                    --model <model> [--effort <effort>] [--repository <owner/name>]
                    [--pair <P..>]... [--timeout <seconds>] [--again]

It runs judges and checks each verdict's shape; it tallies nothing and unblinds nothing. The
reading stays the human retrospective ab-judging.md describes.

WHAT IT READS, a fail-closed allowlist:
  ``--pairs <dir>``  ``manifest.json`` as ``wave ab-pairs`` writes it (``version`` 1, ``pairs``
                     entries with ``pair`` ``P<digits>``, ``repository`` ``<owner>/<name>`` and
                     ``dir`` equal to ``pair``), and whether each selected pair's ``A-task.md``,
                     ``A.diff``, ``B-task.md`` and ``B.diff`` are files. Their text is the judge's
                     to read, never this verb's. A manifest of another shape is refused whole.
  the template       ``issue-wave/templates/ab/judge.md``, rendered through ``wavebrief.render``
                     with ``AB_PART_NAMES`` (REPO the pair's repository, CHECKOUT and DIR what the
                     judge reads, PAIR its ID).
  ``--checkout``     the local checkout both PRs are merged in; only a gemini judge's clone reads
                     its HEAD.
  the answer         below. Nothing else: not the unblinding key (never named), not the prose.
The selected pairs (all, or each ``--pair``; ``--repository`` keeps one repository's) must share
one repository, since one checkout serves them; a manifest spanning several takes a run each.

THE JUDGE, headless, the rendered prompt on its stdin, under one of three bounds (``invocation``):
  codex   ``codex`` with ``wavereview.codex_argv``: ``exec --json -m <model> -c
          model_reasoning_effort=<effort, default high> -s read-only -C <checkout> --ephemeral -o
          <answer> -``, its working directory the checkout. The read-only sandbox is the bound.
  claude  ``claude`` with ``ludics.claude.readonly_argv(<model>, BuiltinTools("Read,Grep,Glob"),
          persist=False)`` plus ``--add-dir <pair dir>``, its working directory the checkout: no
          MCP server, no hook, no built-in tool that writes or runs a command.
  gemini  ``agy`` with ``ludics.agy.argv`` in a disposable clone of the checkout's HEAD
          (``agy.clone``: no remote, no hooks), with the pair's four files copied beside it and
          ``agy.environment()``; the clone is CHECKOUT, the copy DIR, and both are removed after
          the turn, a SIGTERM included. agy's permission rules cannot bound a turn (agy.py's
          header), so the clone is the bound: nothing a judge writes reaches the checkout or the
          pairs. A prompt past ``agy.MESSAGE_BOUND`` is not sent.
  A judge past ``--timeout`` (default 1800 s) is killed (``proc.run_tool``), and a CLI not on
  PATH refuses the run before any pair.

THE ANSWER AND THE VERDICT. The final message is ``wavereview.final_message``'s for codex (the
``-o`` file, else the last completed ``agent_message``) and claude (``result`` when ``is_error``
is false), and ``agy.result``'s ``response`` for gemini. It is a verdict when, stripped and with
one surrounding Markdown code fence (```` ``` ```` or ```` ```json ````) taken off, it is a single
JSON object (``NaN`` and ``Infinity`` refused) whose ``pair`` is the pair's ID and whose
``prefer`` is ``A``, ``B`` or ``tie``, and which writes back as strict JSON (``allow_nan=False``:
a number too large for a float, ``1e400``, reads as infinity and is refused; a nesting too deep
to decode or encode is refused). The scores, lists and ``why`` are not read: they are the human
reading's. Anything else is no verdict, the answer kept in ``answer.txt``.

WHAT IT WRITES, AND THE STALE-OUTPUT BOUNDARY. Each pair's outputs go to ``<out>/<family>/<PAIR>/``:
``inputs.sha256`` (the pair's four files' digest, ``inputs_digest``), ``prompt.md``, ``run.out``
and ``run.err`` (the judge's streams), ``answer.txt`` and, last and atomically, ``verdict.json``
(the verdict object, JSON-escaped), written only for a verdict. Unless ``--again``, a pair whose
``verdict.json`` reads as a verdict for it (the check above) is skipped as judged when
``inputs.sha256`` matches its files, and kept but counted without a verdict when it does not (a
reused ``--out`` from another export, whose IDs also start at P01). For any other pair, the files
this verb writes there (``ARTIFACTS``, and a ``write_atomically`` leftover ``.wave-*``) are removed
before its judge starts, ``--again``'s included, so no earlier run's prompt, stream, answer or
verdict survives to be read as this run's; codex's ``-o`` goes to a fresh temporary directory,
never under ``--out``. Nothing else is removed: a pair path holding any other entry (an unblinding
key put there, say), or that is no directory, is left whole and counted without a verdict. Neither
``--out`` nor ``<out>/<family>`` may overlap ``--pairs`` in either direction, decided by
``waveabpairs.is_inside`` (links resolved, filesystem identity, casefolded on a case-insensitive
volume), so no judge output and no clearing reaches the pairs. One run per family directory at a
time (a ``flock`` on ``<out>/<family>/.lock``, taken without waiting). What this does not stop: a judge that reads another family's verdicts or
the key against the prompt's blind rules (ab-judging.md's blinding residual), and a gemini judge's
writes outside its clone (agy has no working sandbox, agy.py's header). A SIGTERM during a turn
unwinds only once that judge exits: ``proc.run_tool`` kills a judge's process group on its
timeout, not on its caller's signal.

Exit: 0 every selected pair holds a verdict; 3 some do not (each named, with why); 1 refused, no
judge run (a manifest, pair file, checkout, template or CLI missing, ``--out`` overlapping ``--pairs``,
or the family directory held); 2 usage.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from typing import Any, cast

from ludics import agy, claude, proc
from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.transport import err
from ludics.fleetworker.wave import REPOSITORY, REVIEW_KINDS, REVIEW_NAME
from ludics.fleetworker.waveabpairs import is_inside
from ludics.fleetworker.wavebrief import Part, render, write_atomically
from ludics.fleetworker.waveprep import TEMPLATES
from ludics.fleetworker.wavereview import codex_argv, final_message

# Shipped prompt template under issue-wave/templates/ab/ (checked by checkprompts/brieftemplate.py).
AB_PART_NAMES: dict[str, frozenset[str]] = {
    "judge.md": frozenset({"REPO", "CHECKOUT", "DIR", "PAIR"}),
}
USAGE = ("wave ab judge <claude|codex|gemini> --pairs <dir> --out <dir> --checkout <dir> --model <model>"
         " [--effort <effort>] [--repository <owner/name>] [--pair <P..>]... [--timeout <seconds>] [--again]")
FAMILIES = REVIEW_KINDS
TOOLS = {"claude": "claude", "codex": "codex", "gemini": "agy"}
MANIFEST_VERSION = 1  # waveabpairs.VERSION, the manifest's
PAIR_ID = re.compile(r"P[0-9]+")
PAIR_FILES = ("A-task.md", "A.diff", "B-task.md", "B.diff")
PREFER = ("A", "B", "tie")
FENCE = re.compile(r"```(?:json)?[ \t]*\n(.*)\n```", re.DOTALL)
TIMEOUT = 1800
VERDICT = "verdict.json"
INPUTS = "inputs.sha256"
ARTIFACTS = frozenset({INPUTS, "prompt.md", "run.out", "run.err", "answer.txt", VERDICT})
PARTIAL = 3


@dataclass(frozen=True)
class Options:
    family: str
    pairs: str
    out: str
    checkout: str
    model: str
    effort: str
    repository: str
    selected: tuple[str, ...]
    timeout: float
    again: bool


@dataclass(frozen=True)
class Pair:
    id: str
    repository: str
    dir: str


class Refused(Exception):
    """A refusal of the whole run (exit 1): nothing judged."""


def parse_args(args: list[str]) -> Options:
    if not args or args[0] not in FAMILIES:
        die(f"wave ab judge: name the judge's family first, one of {', '.join(FAMILIES)}; usage: {USAGE}")
    values = dict.fromkeys(("--pairs", "--out", "--checkout", "--model", "--effort", "--repository", "--timeout"), "")
    selected: list[str] = []
    again = False
    rest = args[1:]
    i = 0
    while i < len(rest):
        word = rest[i]
        if word == "--again":
            again, i = True, i + 1
            continue
        if word not in values and word != "--pair":
            die(f"wave ab judge: unknown option {word}; usage: {USAGE}")
        if i + 1 >= len(rest) or not rest[i + 1]:
            die(f"wave ab judge: {word} needs a value; usage: {USAGE}")
        if word == "--pair":
            selected.append(rest[i + 1])
        elif values[word]:
            die(f"wave ab judge: {word} given twice")
        else:
            values[word] = rest[i + 1]
        i += 2
    for need in ("--pairs", "--out", "--checkout", "--model"):
        if not values[need]:
            die(f"wave ab judge: {need} is required; usage: {USAGE}")
    for name in ("--model", "--effort"):
        if values[name] and not REVIEW_NAME.fullmatch(values[name]):
            die(f"wave ab judge: {name} must match {REVIEW_NAME.pattern}, not {values[name]!r}")
    if values["--repository"] and not REPOSITORY.fullmatch(values["--repository"]):
        die(f"wave ab judge: --repository is <owner>/<name>, not {values['--repository']!r}")
    for pid in selected:
        if not PAIR_ID.fullmatch(pid):
            die(f"wave ab judge: a pair is its ID P<digits>, not {pid!r}")
    timeout = values["--timeout"] or str(TIMEOUT)
    if not (timeout.isascii() and timeout.isdigit() and int(timeout) > 0):
        die(f"wave ab judge: --timeout is a positive number of seconds, not {timeout!r}")
    family = args[0]
    effort = values["--effort"] or ("high" if family == "codex" else "")
    return Options(family, os.path.abspath(values["--pairs"]), os.path.abspath(values["--out"]),
                   os.path.abspath(values["--checkout"]), values["--model"], effort, values["--repository"],
                   tuple(dict.fromkeys(selected)), float(timeout), again)


def selected_pairs(opts: Options) -> list[Pair]:
    """The manifest's pairs this run judges (WHAT IT READS), or Refused."""
    path = os.path.join(opts.pairs, "manifest.json")
    try:
        with open(path, encoding="utf-8") as f:
            doc: Any = json.load(f)
    except (OSError, ValueError) as exc:
        raise Refused(f"cannot read {path} as wave ab-pairs' manifest ({exc})") from None
    if not isinstance(doc, dict) or cast(dict[str, Any], doc).get("version") != MANIFEST_VERSION:
        raise Refused(f"{path} is no version-{MANIFEST_VERSION} wave ab-pairs manifest")
    entries: Any = cast(dict[str, Any], doc).get("pairs")
    if not isinstance(entries, list):
        raise Refused(f"{path} holds no pairs list")
    pairs: dict[str, Pair] = {}
    for raw in cast(list[Any], entries):
        entry = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
        pid, repository = entry.get("pair"), entry.get("repository")
        if not (isinstance(pid, str) and PAIR_ID.fullmatch(pid) and entry.get("dir") == pid
                and isinstance(repository, str) and REPOSITORY.fullmatch(repository)) or pid in pairs:
            raise Refused(f"{path} has an entry wave ab-pairs does not write: {json.dumps(raw)[:200]}")
        pairs[pid] = Pair(pid, repository, os.path.join(opts.pairs, pid))
    missing = [pid for pid in opts.selected if pid not in pairs]
    if missing:
        raise Refused(f"{path} has no pair {', '.join(missing)}")
    chosen = [pairs[pid] for pid in opts.selected] if opts.selected else list(pairs.values())
    if opts.repository:
        chosen = [pair for pair in chosen if pair.repository == opts.repository]
    if not chosen:
        raise Refused(f"no pair of {path} is selected")
    repositories = sorted({pair.repository for pair in chosen})
    if len(repositories) > 1:
        raise Refused(f"the selected pairs span {', '.join(repositories)}; one checkout serves one: pass --repository")
    for pair in chosen:
        absent = [name for name in PAIR_FILES if not os.path.isfile(os.path.join(pair.dir, name))]
        if absent:
            raise Refused(f"pair {pair.id} has no {', '.join(absent)} in {pair.dir}")
    return chosen


def invocation(opts: Options, checkout: str, pair_dir: str, answer: str) -> tuple[str, list[str], Mapping[str, str] | None]:
    """The tool, its argv and its environment (None: this process's) for one judge (THE JUDGE)."""
    if opts.family == "codex":
        return "codex", codex_argv(opts.model, opts.effort, checkout, answer), None
    if opts.family == "claude":
        argv = claude.readonly_argv(opts.model, claude.BuiltinTools("Read,Grep,Glob"), effort=opts.effort, persist=False)
        return "claude", [*argv, "--add-dir", pair_dir], None
    if opts.family == "gemini":
        return "agy", agy.argv(opts.model, effort=opts.effort), agy.environment()
    raise AssertionError(f"no judge for family {opts.family}")


def _not_json(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def read_verdict(answer: str, pair: str) -> tuple[str | None, str]:
    """The verdict as the strict JSON ``verdict.json`` holds, or None and why the answer is none
    (THE ANSWER AND THE VERDICT)."""
    body = answer.strip()
    fenced = FENCE.fullmatch(body)
    if fenced:
        body = fenced.group(1)
    try:
        found: Any = json.loads(body, parse_constant=_not_json)
    except (ValueError, RecursionError) as exc:
        return None, f"the answer is not one JSON object ({type(exc).__name__}: {str(exc)[:200]})"
    if not isinstance(found, dict):
        return None, "the answer is JSON but not an object"
    verdict = cast(dict[str, Any], found)
    if verdict.get("pair") != pair:
        return None, f"the verdict names pair {verdict.get('pair')!r}, not {pair}"
    if verdict.get("prefer") not in PREFER:
        return None, f"the verdict's prefer is {verdict.get('prefer')!r}, not one of {', '.join(PREFER)}"
    try:
        return json.dumps(verdict, indent=2, allow_nan=False) + "\n", ""
    except (ValueError, RecursionError) as exc:
        return None, f"the verdict does not write back as strict JSON ({type(exc).__name__}: {str(exc)[:200]})"


def answer_of(family: str, stdout: str, answer_file: str) -> tuple[str, str]:
    """The judge's final message, or "" and why there is none."""
    if family == "gemini":
        text, _, why = agy.result(stdout)
        return text, why
    return final_message(family, stdout, answer_file)


@contextlib.contextmanager
def judge_place(opts: Options, pair: Pair, head: str) -> Generator[tuple[str, str, str]]:
    """The judge's CHECKOUT, DIR and codex answer path: the checkout and the pair directory, or for
    gemini a clone and a copy (THE JUDGE); all removed afterwards."""
    parent = os.path.realpath(tempfile.mkdtemp(prefix="wave-ab-judge-"))
    try:
        answer = os.path.join(parent, "answer.md")
        if opts.family != "gemini":
            yield opts.checkout, pair.dir, answer
            return
        clone = os.path.join(parent, "clone")
        why = agy.clone(opts.checkout, head, clone, f"wave-ab-judge:{pair.id}")
        if why:
            raise OSError(f"the judge's clone could not be made: {why}")
        staged = os.path.join(parent, pair.id)
        os.mkdir(staged)
        for name in PAIR_FILES:
            shutil.copyfile(os.path.join(pair.dir, name), os.path.join(staged, name))
        yield clone, staged, answer
    finally:
        shutil.rmtree(parent, ignore_errors=True)


def judge(opts: Options, part: Part, pair: Pair, where: str, head: str) -> str:
    """One pair's judge into ``where``, made afresh: "" when it wrote a verdict, else why not."""
    try:
        cleared = clear(where)
        if cleared:
            return cleared
        write_atomically(os.path.join(where, INPUTS), inputs_digest(pair) + "\n")
        with judge_place(opts, pair, head) as (checkout, pair_dir, answer):
            prompt = render([part], {"REPO": pair.repository, "CHECKOUT": checkout, "DIR": pair_dir, "PAIR": pair.id})
            if isinstance(prompt, list):
                return "the prompt does not render: " + "; ".join(prompt)
            write_atomically(os.path.join(where, "prompt.md"), prompt)
            if opts.family == "gemini" and agy.size(prompt) > agy.MESSAGE_BOUND:
                return f"the prompt is {agy.size(prompt)} bytes, past agy's one-message bound ({agy.MESSAGE_BOUND})"
            tool, argv, env = invocation(opts, checkout, pair_dir, answer)
            stdin = agy.message(prompt) if opts.family == "gemini" else prompt.encode("utf-8", "surrogateescape")
            done = proc.run_tool(tool, argv, cwd=checkout, stdin=stdin, env=env, timeout=opts.timeout)
            write_atomically(os.path.join(where, "run.out"), done.stdout)
            write_atomically(os.path.join(where, "run.err"), done.stderr)
            if done.rc != 0:
                return f"{tool} exited {done.rc} ({done.stderr.strip()[-200:]})"
            text, why = answer_of(opts.family, done.stdout, answer)
            if not text:
                return f"{tool} gave no answer: {why}"
            write_atomically(os.path.join(where, "answer.txt"), text)
            verdict, why = read_verdict(text, pair.id)
            if verdict is None:
                return why
            write_atomically(os.path.join(where, VERDICT), verdict)
            return ""
    except (OSError, UnicodeError, RecursionError) as exc:
        return f"{type(exc).__name__}: {str(exc)[:300]}"


def inputs_digest(pair: Pair) -> str:
    """The SHA-256 of the pair's four files, names and lengths included: what its verdict judged."""
    digest = hashlib.sha256()
    for name in PAIR_FILES:
        with open(os.path.join(pair.dir, name), "rb") as f:
            data = f.read()
        digest.update(f"{name}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()


def standing(where: str, pair: Pair) -> str:
    """What ``where`` holds for ``pair``: ``judged`` (a verdict that reads, of these inputs),
    ``other`` (a verdict that reads, of other or unrecorded inputs), or "" (no verdict to keep)."""
    try:
        with open(os.path.join(where, VERDICT), encoding="utf-8") as f:
            saved = f.read()
    except (OSError, UnicodeError):
        return ""
    if read_verdict(saved, pair.id)[0] is None:
        return ""
    try:
        with open(os.path.join(where, INPUTS), encoding="utf-8") as f:
            recorded = f.read().strip()
    except (OSError, UnicodeError):
        recorded = ""
    return "judged" if recorded == inputs_digest(pair) else "other"


def clear(where: str) -> str:
    """``where`` made, or emptied of this verb's own files: "" or why it is left whole (THE
    STALE-OUTPUT BOUNDARY)."""
    if not os.path.lexists(where):
        os.mkdir(where)
        return ""
    if os.path.islink(where) or not os.path.isdir(where):
        return f"{where} is no directory; it is left whole"
    names = os.listdir(where)
    foreign = sorted(n for n in names if n not in ARTIFACTS and not n.startswith(".wave-"))
    if foreign:
        return f"{where} holds {', '.join(foreign)[:200]}, which this verb never writes; it is left whole"
    for name in names:
        os.unlink(os.path.join(where, name))
    return ""


@contextlib.contextmanager
def family_lock(directory: str) -> Generator[bool]:
    """Whether this run holds ``<directory>/.lock``, taken without waiting."""
    fd = os.open(os.path.join(directory, ".lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


@contextlib.contextmanager
def sigterm_exits() -> Generator[None]:
    """A SIGTERM ends the run through every ``finally``, so a gemini clone is removed too."""
    def stopped(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, stopped)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def checked(opts: Options) -> tuple[list[Pair], Part, str]:
    """The pairs, the template and the gemini clone's revision, or Refused before any judge runs."""
    family_dir = os.path.join(opts.out, opts.family)
    for target in (opts.out, family_dir):
        if is_inside(opts.pairs, target) or is_inside(target, opts.pairs):
            raise Refused(f"--out ({opts.out}) or its {opts.family} directory overlaps --pairs ({opts.pairs});"
                          " judge outputs stay apart from the pairs")
    if not os.path.isdir(opts.checkout):
        raise Refused(f"--checkout {opts.checkout} is no directory")
    pairs = selected_pairs(opts)
    if proc.command_argv(TOOLS[opts.family]) is None:
        raise Refused(f"the {opts.family} judge's CLI ({TOOLS[opts.family]}) is not on PATH")
    path = os.path.join(TEMPLATES, "ab", "judge.md")
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            part = Part(path, f.read())
    except OSError as exc:
        raise Refused(f"cannot read the judge template {path} ({exc.strerror})") from None
    head = ""
    if opts.family == "gemini":
        done = proc.run_tool("git", ["-C", opts.checkout, "rev-parse", "--verify", "HEAD^{commit}"],
                             env=agy.environment(), stdin=subprocess.DEVNULL)
        if done.rc != 0:
            raise Refused(f"the HEAD of {opts.checkout} could not be read for the judge's clone ({done.stderr.strip()[-200:]})")
        head = done.stdout.strip()
    return pairs, part, head


def cmd_ab_judge(_cfg: Config, args: list[str]) -> int:
    opts = parse_args(args)
    try:
        pairs, part, head = checked(opts)
        family_dir = os.path.join(opts.out, opts.family)
        os.makedirs(family_dir, exist_ok=True)
    except (Refused, OSError) as exc:
        err(f"WAVE AB JUDGE REFUSED: {exc}")
        return 1
    judged = kept = 0
    without: list[str] = []
    with family_lock(family_dir) as held, sigterm_exits():
        if not held:
            err(f"WAVE AB JUDGE REFUSED: another run holds {family_dir}/.lock")
            return 1
        for pair in pairs:
            where = os.path.join(family_dir, pair.id)
            state = "" if opts.again else standing(where, pair)
            if state == "judged":
                print(f"WAVE AB JUDGE {opts.family} {pair.id}: already judged ({where}/{VERDICT}); --again judges it anew")
                kept += 1
                continue
            if state == "other":
                print(f"WAVE AB JUDGE {opts.family} {pair.id}: NO VERDICT: {where} holds a verdict of other inputs"
                      " (another export's pair?), kept; use another --out, or --again to replace it")
                without.append(pair.id)
                continue
            why = judge(opts, part, pair, where, head)
            if why:
                print(f"WAVE AB JUDGE {opts.family} {pair.id}: NO VERDICT: {why}; its outputs are in {where}")
                without.append(pair.id)
            else:
                print(f"WAVE AB JUDGE {opts.family} {pair.id}: judged ({where}/{VERDICT})")
                judged += 1
    print(f"WAVE AB JUDGE {opts.family}: {judged} judged, {kept} already judged, {len(without)} without a verdict"
          f"{' (' + ', '.join(without) + ')' if without else ''}; outputs under {family_dir}")
    return PARTIAL if without else 0

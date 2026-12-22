"""Report the turns of a wave's workers that missed the prompt cache: Claude Code subagents, or agy's.

    cache-misses.py [--since YYYY-MM-DD] [--projects DIR] [--session ID] [--list]
    cache-misses.py --agy --wave WAVE [--wave-dir DIR] [--board FILE] [--state DIR] [--list]

A subagent's requests cache for 5 minutes from its last request, where a main session's cache for
an hour, unless the host sets `subagentPromptCacheTtl` to `1h`; without it a worker whose blocking
call returns past ~300 s pays its whole context as a cache write on the next turn
(issue-wave/references/native-claude.md, *Blocking on a run*). This reads
the transcripts under DIR (default ~/.claude/projects), `<project>/<session>/subagents/*.jsonl`,
modified on or after --since (default: today), and counts as a MISS every assistant turn after a
transcript's first whose cache write exceeds both 2000 tokens and its cache read. --session ID reads
only that session's subagents, `<project>/ID/subagents/*.jsonl`: a coordinator's own workers, by its
session id, where the default reads every session's.

Each miss is put down to what started the turn:
  resume       a message to an idle worker (SendMessage): a turn after a reply that ended the turn
               (`stop_reason` `end_turn`; the runtime delivers the message as a meta entry, "The
               coordinator sent a message while you were working"), a user message, or the turn
               after its SubagentHandback: the coordinator's timing, not the worker's, so it does
               not alert; past an hour it is also a worker the harness did not compact first
               (native-claude.md, *Idle workers*);
  <cause>      the tool whose result started the turn -- `bg-run wait`, `test-run wait`,
               `execution slot/hold`, `pr-review`, `bash`, or `tool:<name>` for any other tool:
               a block that ran past the cache.

Output: one summary line, `cache-misses: <m> miss turns of <t> in <n> subagent transcripts,
<w> tokens written; <b> after a block`, then one line per cause, `  <cause>: <turns> turns,
<tokens> tokens, gaps <min>-<max> s`, the gap being the time from the turn before to the result
that started this one. A second line is what the transcripts' requests cost, by kind:
`cost: reads <r>, writes <w>, uncached <u>, output <o> tokens; reads <x>%, writes <y>%, uncached
<v>%, output <z>%`, each message's usage taken from its latest record, the shares weighted by the
input price's multiples (cache read by the message's model, ``READ_KINDS``: 0.025, 0.05, or 0.1 for
a model not named there; cache write 2 at the 1-hour TTL and 1.25 at 5 minutes, uncached input 1,
output 5); a write whose usage does not split it by TTL is weighed at 2. Reads are each request
re-reading the whole context, so their share says how much context size times requests is costing
(SKILL.md, *Wave mode*). A third line counts the transcripts' compactions, their
`compact_boundary` entries: `compactions: <c> (<p> precomputed), <b> tokens before, <a> after`, a
precomputed one being a summary the harness wrote in the background and swapped in at the next
turn, as it does for a session idle near the end of its cache. The turn after a compaction writes
the compacted context, so it is never a miss.
--list adds one line per miss, `<transcript> <timestamp> gap=<s> written=<tokens> <cause>`, and
one per compaction, `<transcript> <timestamp> compaction trigger=<trigger> precomputed=<yes|no>
before=<tokens> after=<tokens>`.

Exit 0 when no miss followed a block, 1 when one did (a wave's close-out reports it), 2 on a usage
error.

AGY (--agy): the Gemini arm of a wave, every stream Antigravity's `agy` wrote for it, in its
stream-json shape (fleet-worker.sh's header): lines with no `type` key, the usage on each
`step_update` whose `state` is `DONE` -- `input_tokens` the uncached part, `cache_read_tokens` the
cached part, the step's context their sum, `output_tokens` holding `thinking_tokens`. agy reports
NO cache-write field, so nothing here is a write. The streams:
  worker       each board row (`fleet-worker.sh board show WAVE --json`, or --board FILE, which
               must be WAVE's) of kind `gemini` with transport `cli`: `workers/<worker>/stream.jsonl`
               under the state directory of its `agent_host`, where every `unstick` appends its new
               process (one `init` event each, so the stream is the worker's whole life), plus each
               `replaced/<worker>-<stamp>-<pid>/` record a `launch --replace` archived (a fresh
               conversation, read as its own stream). Read through `fleet-worker.sh stream
               <agent_host> <worker>... --archives`, one call a host: which box is this one, where a
               box keeps its state (ISSUE_WAVE_STATE, which --state sets for the call) and which
               archives are a worker's own are that verb's rules, not restated here (ludics#1474).
               A host that has not answered in 300 s (CACHE_MISSES_STREAM_TIMEOUT, whole seconds) is
               unread;
  plan         a row's `plan_dir`'s `*.jsonl` (peer-plan.sh's planner and critique runs), on this
               box only, the coordinator's;
  review       `reviews/*.run.json` (`wave review`'s reviewer runs) in the wave directory, the one
               holding WAVE's wave.json: --wave-dir DIR (whose wave.json must name WAVE), else
               `<state>/<wave>`.
A plan or review file is taken only when it is agy's shape (a `step_update` usage); Codex and Claude
runs there are not read. Native Gemini workers (Antigravity subagents) record no stream and are not
covered. A step is a MISS when the step before it held over 20000 tokens of context and this step
read under half of it from the cache. A `checkpoint` step is agy's compaction (seen at ~510k
tokens): it reads the old context and the step after it starts a short summarised one, so that step
is never a miss. A miss is put down to `resume`, the first step of a new process (an `unstick`: the
conversation resumed with `--conversation`), or to the tool steps before it, as for Claude, with
their longest duration as its block. In 50 macbook-pro Gemini workers (2026-11-22..12-03) 185 of
190 resumes read >= 90% of the context before them from the cache, after idles to 2 h; 47 of 7288
in-turn steps missed, after blocks of 0-51 s, while blocks past an hour hit: a miss is the
backend's, not the coordinator's timing, so it does not set the exit code.

Output: `agy-cache: <m> miss steps of <t> in <n> agy streams (<w> worker, <p> plan, <r> review);
<x> after a resume`, `cost: reads <r>, uncached <u>, output <o> (thinking <h>) tokens; reads <x>%
of input; agy reports no cache-write field`, `compactions: <c> checkpoints, <b> tokens before,
<a> after`, one line per cause as above (`blocks <min>-<max> s`), then one line per stream:
`  <label>: <s> steps, <p> processes, read <x>%, uncached <u>, output <o>, peak context <k>,
<m> misses, <c> compactions`. --list adds `<label> step=<i> prev=<tokens> read=<tokens>
uncached=<tokens> <cause>` per miss. A stream that could not be read is an `unread: <label>:
<why>` line: a box whose `stream` read failed (its last stderr line), a file that could not be read
whole, a worker whose current stream is missing (whatever archives it has), a Gemini row naming no
worker or host, a worker two rows name on one host (read once, under both tasks: `<t1>,<t2>
<worker>`). Exit 0 when every stream the board names was read, 1 when one was not (or the board
or --wave-dir was not WAVE's, or not read), 2 on a usage error.

THE ENTRY POINT. ``issue-wave/scripts/cache-misses.py`` runs this module through ``scripts/py`` with
its whole command line (ludics#1550), so the bounded read of a host above is ``proc.run_tool``'s
(the process tree killed, the drain bounded at five seconds, ``taskkill /T`` under Windows), one
copy for the package, not a restatement of it.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

from ludics import cli, proc

PROG = "cache-misses.py"
DESCRIPTION = "Report the turns of a wave's workers that missed the prompt cache: Claude Code subagents, or agy's."

MIN_WRITE = 2000
# Multiples of the input price: a cache read at each rate, a cache write at each TTL, uncached input, output.
READ_WEIGHTS = {"reads": 0.1, "reads_5pct": 0.05, "reads_2.5pct": 0.025}
WEIGHTS = {**READ_WEIGHTS, "writes_1h": 2.0, "writes_5m": 1.25, "uncached": 1.0, "output": 5.0}
# The models whose cache reads cost less than the standard 0.1, by model id prefix
# (platform.claude.com/docs/en/about-claude/pricing, read 2026-12-22).
READ_KINDS = {
    "claude-opus-5-6": "reads_5pct",
    "claude-opus-5-5": "reads_5pct",
    "claude-sonnet-5-6": "reads_5pct",
    "claude-sonnet-5-5": "reads_5pct",
    "claude-fable-5-2": "reads_2.5pct",
    "claude-fable-5-1": "reads_2.5pct",
    "claude-mythos-5-2": "reads_2.5pct",
    "claude-mythos-5-1": "reads_2.5pct",
}

type Tool = tuple[str, str]
# A Claude miss: (timestamp, gap, written, cause); a compaction: (timestamp, trigger, precomputed, before, after).
type Miss = tuple[str, float | None, int, str]
type Compaction = tuple[str, str, bool, int, int]
# An agy miss: (step, prev context, read, uncached, cause, block).
type AgyMiss = tuple[Any, int, int, int, str, float | None]
type AgyScan = tuple[dict[str, int], list[AgyMiss], list[tuple[int, int | None]]]


def when(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def read_kind(model: object) -> str:
    """The READ_WEIGHTS key a cache read by ``model`` counts under."""
    return next((kind for prefix, kind in READ_KINDS.items() if str(model).startswith(prefix)), "reads")


def cause_of(tool: Tool) -> str:
    name, command = tool
    if name == "SubagentHandback":
        return "resume"
    if name != "Bash":
        return f"tool:{name}"
    for pattern, label in (
        (r"bg-run\.sh\s+wait\b", "bg-run wait"),
        (r"test-run\.sh\s+wait\b", "test-run wait"),
        (r"execution\s+(slot|hold)\b", "execution slot/hold"),
        (r"pr-review\.sh\b", "pr-review"),
    ):
        if re.search(pattern, command):
            return label
    return "bash"


def started_by_user(entry: dict[str, Any]) -> bool:
    """Whether a user entry is a message (a resume), not only tool results or a meta reminder."""
    if entry.get("isMeta"):
        return False
    message = entry.get("message")
    content = cast(dict[str, Any], message).get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return bool(content.strip())
    if not isinstance(content, list):
        return False
    return any(isinstance(b, dict) and cast(dict[str, Any], b).get("type") == "text" for b in cast(list[Any], content))


def scan(path: Path) -> tuple[int, list[Miss], dict[str, int], list[Compaction]]:
    """(turns, misses, cost, compactions) for one transcript: misses as (timestamp, gap, written,
    cause), cost as token counts by WEIGHTS key, compactions as (timestamp, trigger, precomputed,
    before, after)."""
    seen: set[Any] = set()
    turns = 0
    misses: list[Miss] = []
    compactions: list[Compaction] = []
    # message id -> its latest usage and its model: a streamed message's records repeat it
    usages: dict[Any, tuple[dict[str, Any], object]] = {}
    compacted = False  # a compaction since the latest counted turn: the next one writes its context
    last_reply: float | None = None  # timestamp of the latest assistant entry
    last_other: float | None = None  # timestamp of the latest other entry, the result that starts a turn
    tool: Tool | None = None  # the latest tool_use: (name, Bash command)
    resumed = False  # a user message since the latest assistant entry
    ended = False  # the latest assistant entry ended the turn: only a message starts the next
    # LF only: U+2028 can sit in a JSON string.
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            decoded = json.loads(line)
        except ValueError:
            continue
        if not isinstance(decoded, dict):
            continue
        entry = cast(dict[str, Any], decoded)
        stamp = entry.get("timestamp")
        if not stamp or not isinstance(stamp, str):
            continue
        if entry.get("subtype") == "compact_boundary":
            found = entry.get("compactMetadata")
            meta = cast(dict[str, Any], found) if isinstance(found, dict) else {}
            compactions.append((stamp, str(meta.get("trigger") or "-"), meta.get("precomputed") is True,
                                meta.get("preTokens") or 0, meta.get("postTokens") or 0))
            compacted = True
        if entry.get("type") != "assistant":
            last_other = when(stamp)
            if entry.get("type") == "user" and started_by_user(entry):
                resumed = True
            continue
        found = entry.get("message")
        message = cast(dict[str, Any], found) if isinstance(found, dict) else {}
        found = message.get("usage")
        usage = cast(dict[str, Any], found) if isinstance(found, dict) and found else {}
        real = bool(usage) and message.get("model") != "<synthetic>"
        if real:
            usages[message.get("id")] = usage, message.get("model")
        if real and message.get("id") not in seen:
            seen.add(message.get("id"))
            written: int = usage.get("cache_creation_input_tokens") or 0
            read: int = usage.get("cache_read_input_tokens") or 0
            if turns and not compacted and written > MIN_WRITE and written > read:
                gap = None
                if last_reply is not None and last_other is not None and last_other >= last_reply:
                    gap = last_other - last_reply
                cause = "resume" if resumed or ended or tool is None else cause_of(tool)
                misses.append((stamp, gap, written, cause))
            turns += 1
            compacted = False
        content = message.get("content")
        for block in cast(list[Any], content) if isinstance(content, list) else []:
            if isinstance(block, dict) and cast(dict[str, Any], block).get("type") == "tool_use":
                use = cast(dict[str, Any], block)
                given = use.get("input")
                command = cast(dict[str, Any], given).get("command") if isinstance(given, dict) else None
                tool = (str(use.get("name")), command or "")
        last_reply = when(stamp)
        resumed = False
        ended = message.get("stop_reason") == "end_turn"
    cost = dict.fromkeys(WEIGHTS, 0)
    for usage, model in usages.values():
        written = usage.get("cache_creation_input_tokens") or 0
        split = usage.get("cache_creation")
        five = cast(dict[str, Any], split).get("ephemeral_5m_input_tokens") if isinstance(split, dict) else None
        short = min(five or 0, written)
        cost[read_kind(model)] += usage.get("cache_read_input_tokens") or 0
        cost["writes_5m"] += short
        cost["writes_1h"] += written - short
        cost["uncached"] += usage.get("input_tokens") or 0
        cost["output"] += usage.get("output_tokens") or 0
    return turns, misses, cost, compactions


def cost_line(cost: dict[str, int]) -> str:
    weighed = {
        "reads": sum(cost[k] * w for k, w in READ_WEIGHTS.items()),
        "writes": cost["writes_1h"] * WEIGHTS["writes_1h"] + cost["writes_5m"] * WEIGHTS["writes_5m"],
        "uncached": cost["uncached"] * WEIGHTS["uncached"],
        "output": cost["output"] * WEIGHTS["output"],
    }
    total = sum(weighed.values()) or 1
    shares = ", ".join(f"{k} {round(100 * v / total)}%" for k, v in weighed.items())
    return (f"cost: reads {sum(cost[k] for k in READ_WEIGHTS)}, writes {cost['writes_1h'] + cost['writes_5m']}, "
            f"uncached {cost['uncached']}, output {cost['output']} tokens; {shares}")


MIN_CONTEXT = 20000
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# This checkout's fleet-worker.sh: lib/ludics/cachemisses.py is three levels under its root.
FLEET_WORKER = str(Path(__file__).resolve().parents[2] / "issue-wave" / "scripts" / "fleet-worker.sh")


def agy_cause(tool: Tool | None) -> str:
    if tool is None:
        return "no tool"
    name, command = tool
    return cause_of(("Bash", command)) if name == "run_command" else f"tool:{name}"


def scan_agy(text: str) -> AgyScan | None:
    """One agy stream's (stats, misses, compactions) or None when it is not agy's shape: stats by
    key, misses as (step, prev context, read, uncached, cause, block), compactions as (before, after)."""
    stats: dict[str, int] = dict.fromkeys(("steps", "processes", "reads", "uncached", "output", "thinking", "peak"), 0)
    misses: list[AgyMiss] = []
    compactions: list[tuple[int, int | None]] = []
    seen: set[tuple[Any, Any, Any]] = set()
    prev: int | None = None  # the latest counted step's context
    resumed = False  # an `init` past the first since that step
    compacted = False  # that step was a `checkpoint`
    tool: Tool | None = None  # the latest tool step since it: (name, CommandLine)
    block = 0.0  # the longest tool step since it
    for line in text.split("\n"):  # LF only, as for Claude
        try:
            decoded = json.loads(line)
        except ValueError:
            continue
        if not isinstance(decoded, dict):
            continue
        event = cast(dict[str, Any], decoded)
        if event.get("event") == "init":
            stats["processes"] += 1
            resumed = stats["processes"] > 1
            continue
        found = event.get("step_update")
        if not isinstance(found, dict):
            continue
        step = cast(dict[str, Any], found)
        if step.get("state") != "DONE":
            continue
        if step.get("step_type") == "tool":
            got = step.get("tool_info")
            info = cast(dict[str, Any], got) if isinstance(got, dict) else {}
            got = info.get("parameters")
            parameters = cast(dict[str, Any], got) if isinstance(got, dict) else {}
            tool = (str(step.get("tool_name") or info.get("name") or "?"), str(parameters.get("CommandLine") or ""))
            block = max(block, step.get("duration_seconds") or 0)
            continue
        found = step.get("usage")
        key = (step.get("conversation_id"), step.get("step_index"), step.get("step_type"))
        if not isinstance(found, dict) or key in seen:
            continue
        usage = cast(dict[str, Any], found)
        seen.add(key)
        read: int = usage.get("cache_read_tokens") or 0
        uncached: int = usage.get("input_tokens") or 0
        context = read + uncached
        stats["steps"] += 1
        stats["reads"] += read
        stats["uncached"] += uncached
        stats["output"] += usage.get("output_tokens") or 0
        stats["thinking"] += usage.get("thinking_tokens") or 0
        stats["peak"] = max(stats["peak"], context)
        if compacted:
            compactions[-1] = (compactions[-1][0], context)
        elif prev is not None and prev > MIN_CONTEXT and 2 * read < prev:
            misses.append((step.get("step_index"), prev, read, uncached,
                           "resume" if resumed else agy_cause(tool), None if resumed else block))
        compacted = step.get("step_type") == "checkpoint"
        if compacted:
            compactions.append((context, None))
        prev, resumed, tool, block = context, False, None, 0.0
    return (stats, misses, compactions) if stats["steps"] else None


def read_local(path: Path) -> tuple[str | None, str | None]:
    try:
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError as e:
        return None, f"cannot read {path}: {e.strerror or e}"


def read_host(host: str, names: list[str], env: dict[str, str] | None, timeout: int) -> proc.Completed:
    """One ``stream`` call, bounded by ``proc.run_tool``: past ``timeout`` seconds its process tree
    (the ssh under it included) is killed, and a descendant that left it holding the pipes is
    abandoned after five seconds, so one stalled box never holds the report. That host then reads
    as unanswered, and so does one whose call could not start (an argument list past the system's
    bound): its workers are unread, the other hosts still reported."""
    try:
        done = proc.run_tool(FLEET_WORKER, ["stream", host, "--archives", "--", *names], env=env,
                             stdin=subprocess.DEVNULL, timeout=timeout)
    except OSError as e:
        return proc.Completed(127, "", f"cannot start fleet-worker.sh: {e}")
    if done.rc == 124:
        return proc.Completed(124, "", f"no answer in {timeout} s")
    return done


type Stream = tuple[str, str, str]


def worker_streams(rows: list[tuple[str, str, str]], state: str | None,
                   timeout: int) -> tuple[list[Stream], list[tuple[str, str]]]:
    """(label, kind, text) for each Gemini worker's streams, and (label, why) for each unread one:
    one `fleet-worker.sh stream` call a host, its records (one JSON object a line) read as given.
    A worker two rows name on one host is read once, labelled with both tasks, and is unread too:
    its usage cannot be split between them."""
    found: list[Stream] = []
    unread: list[tuple[str, str]] = []
    hosts: dict[str, dict[str, list[str]]] = {}
    for task, worker, host in rows:
        hosts.setdefault(host, {}).setdefault(worker, []).append(task)
    for host, workers in sorted(hosts.items()):
        unread += [(f"{','.join(tasks)} {w}", f"{len(tasks)} board rows name this worker on {host}; its usage is "
                    "not split between them") for w, tasks in workers.items() if len(tasks) > 1]
    env = dict(os.environ, ISSUE_WAVE_STATE=state) if state else None
    for host, workers in sorted(hosts.items()):
        labels = {w: f"{','.join(tasks)} {w}" for w, tasks in workers.items()}
        done = read_host(host, list(labels), env, timeout)
        got: set[str] = set()
        for line in done.stdout.split("\n") if done.rc in (0, 1) else []:
            try:
                decoded = json.loads(line) if line else None
            except ValueError:
                decoded = None
            if not isinstance(decoded, dict):
                continue
            rec = cast(dict[str, Any], decoded)
            worker = rec.get("worker")
            if not isinstance(worker, str) or worker not in labels:
                continue
            archive = rec.get("archive")
            if archive is None:
                got.add(worker)
            sub = labels[worker] + (f" ({archive})" if archive else "")
            text = rec.get("text")
            if rec.get("read") is True and isinstance(text, str):
                found.append((sub, "worker", text))
            elif rec.get("why") == "absent":
                unread.append((sub, f"no stream on {host}"))
            else:
                unread.append((sub, f"{rec.get('path')} on {host}: {rec.get('why')}"))
        why = (done.stderr.strip().splitlines() or [f"fleet-worker.sh stream exit {done.rc}"])[-1]
        unread += [(label, f"stream {host}: {why}") for w, label in labels.items() if w not in got]
    return found, unread


def note(text: str) -> None:
    print(f"cache-misses: {text}", file=sys.stderr)


def agy_main(args: argparse.Namespace) -> int:
    wave: str | None = args.wave
    if not wave or not NAME.fullmatch(wave):
        note("--agy needs --wave <wave name>")
        return 2
    timeout = os.environ.get("CACHE_MISSES_STREAM_TIMEOUT") or "300"
    if not re.fullmatch(r"[1-9][0-9]*", timeout):
        note(f"CACHE_MISSES_STREAM_TIMEOUT must be a positive whole number of seconds, not {timeout!r}")
        return 2
    board_file: Path | None = args.board
    board: Any
    if board_file:
        try:
            board = json.loads(board_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            note(f"cannot read the board {board_file}: {e}")
            return 1
    else:
        done = proc.run_tool(FLEET_WORKER, ["board", "show", wave, "--json"])
        try:
            board = json.loads(done.stdout) if done.rc == 0 else None
        except ValueError:
            board = None
        if board is None:
            note(f"no board for {wave} (board show exit {done.rc}): "
                 f"{(done.stderr.strip() or done.stdout.strip())[-300:]}")
            return 1
    tasks = cast(dict[str, Any], board).get("tasks") if isinstance(board, dict) else None
    if not isinstance(board, dict) or cast(dict[str, Any], board).get("wave") != wave or not isinstance(tasks, list):
        note(f"{board_file} is not the board of {wave}")
        return 1
    # The wave directory is this box's own: --state, else ISSUE_WAVE_STATE, else the default, as a path here.
    given_state: str | None = args.state
    state = given_state or os.environ.get("ISSUE_WAVE_STATE") or "$HOME/.local/state/issue-wave"
    local_state = Path(os.path.expanduser("~") + state[len("$HOME"):] if state.startswith("$HOME/") else state)
    given_dir: Path | None = args.wave_dir
    wave_dir = given_dir or local_state / wave
    if given_dir:
        named: object
        try:
            named = cast(dict[str, Any], json.loads((wave_dir / "wave.json").read_text(encoding="utf-8"))).get("wave")
        except (OSError, ValueError, AttributeError) as e:
            named = e
        if named != wave:
            note(f"{wave_dir}/wave.json is not the wave file of {wave} ({named})")
            return 1
    rows: list[tuple[str, str, str]] = []
    plans: list[tuple[str, Path]] = []
    unread: list[tuple[str, str]] = []
    for row in cast(list[Any], tasks):
        if not isinstance(row, dict):
            continue
        found = cast(dict[str, Any], row).get("fields")
        if not isinstance(found, dict):
            continue
        fields = cast(dict[str, Any], found)
        task = str(cast(dict[str, Any], row).get("task"))
        worker, host = str(fields.get("worker") or ""), str(fields.get("agent_host") or "")
        if fields.get("kind") == "gemini" and fields.get("transport", "cli") == "cli":
            if NAME.fullmatch(worker) and NAME.fullmatch(host):
                rows.append((task, worker, host))
            else:
                unread.append((task, "no worker or agent_host on its row"))
        if fields.get("plan_dir"):
            plans.append((task, Path(fields["plan_dir"])))
    streams, missed = worker_streams(rows, given_state, int(timeout))
    unread += missed
    others = [(f"{task} plan {p.name}", "plan", p) for task, d in plans for p in sorted(d.glob("*.jsonl"))]
    others += [(f"review {p.name}", "review", p) for p in sorted((wave_dir / "reviews").glob("*.run.json"))]
    for label, kind, p in others:
        text, why = read_local(p)
        if text is None:
            unread.append((label, why or ""))
        else:
            streams.append((label, kind, text))
    scanned: list[tuple[str, str, AgyScan | None]] = []
    for label, kind, text in streams:
        got = scan_agy(text)
        if got or kind == "worker":
            scanned.append((label, kind, got))
    total = dict.fromkeys(("steps", "reads", "uncached", "output", "thinking"), 0)
    misses: list[tuple[str, Any, int, int, int, str, float | None]] = []
    compactions: list[tuple[int, int | None]] = []
    for label, _, got in scanned:
        if got:
            for k in total:
                total[k] += got[0][k]
            misses += [(label, *m) for m in got[1]]
            compactions += got[2]
    by = {k: sum(1 for s in scanned if s[1] == k) for k in ("worker", "plan", "review")}
    resumes = [m for m in misses if m[5] == "resume"]
    print(f"agy-cache: {len(misses)} miss steps of {total['steps']} in {len(scanned)} agy streams "
          f"({by['worker']} worker, {by['plan']} plan, {by['review']} review); {len(resumes)} after a resume")
    share = round(100 * total["reads"] / ((total["reads"] + total["uncached"]) or 1))
    print(f"cost: reads {total['reads']}, uncached {total['uncached']}, output {total['output']} "
          f"(thinking {total['thinking']}) tokens; reads {share}% of input; agy reports no cache-write field")
    print(f"compactions: {len(compactions)} checkpoints, {sum(c[0] for c in compactions)} tokens before, "
          f"{sum(c[1] or 0 for c in compactions)} after")
    for cause in sorted({m[5] for m in misses}, key=lambda c: -sum(m[4] for m in misses if m[5] == c)):
        mine = [m for m in misses if m[5] == cause]
        blocks = [round(b) for m in mine if (b := m[6]) is not None]
        span = f", blocks {min(blocks)}-{max(blocks)} s" if blocks else ""
        print(f"  {cause}: {len(mine)} steps, {sum(m[4] for m in mine)} uncached tokens{span}")
    for label, _, got in scanned:
        if not got:
            print(f"  {label}: no usage yet")
            continue
        st, ms, cs = got
        read = round(100 * st["reads"] / ((st["reads"] + st["uncached"]) or 1))
        print(f"  {label}: {st['steps']} steps, {st['processes']} processes, read {read}%, uncached "
              f"{st['uncached']}, output {st['output']}, peak context {st['peak']}, {len(ms)} misses, "
              f"{len(cs)} compactions")
    if args.list:
        for label, step, prev, read, uncached, cause, _ in misses:
            print(f"{label} step={step} prev={prev} read={read} uncached={uncached} {cause}")
    for label, why in unread:
        print(f"unread: {label}: {why}")
    return 1 if unread else 0


def session_id(parser: argparse.ArgumentParser, value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        parser.error(f"--session: not a session id: {value!r}")
    return value


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=PROG, description=DESCRIPTION)
    parser.add_argument("--since", type=date.fromisoformat, default=date.today())
    parser.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--session", type=lambda v: session_id(parser, v))
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--agy", action="store_true")
    parser.add_argument("--wave")
    parser.add_argument("--board", type=Path)
    parser.add_argument("--state")
    parser.add_argument("--wave-dir", type=Path)
    args = parser.parse_args(argv)
    if args.agy:
        return agy_main(args)
    since: date = args.since
    projects: Path = args.projects
    session: str | None = args.session
    floor = datetime.combine(since, datetime.min.time()).timestamp()
    paths = sorted(p for p in projects.glob(f"*/{session or '*'}/subagents/*.jsonl") if p.stat().st_mtime >= floor)
    total_turns = 0
    rows: list[tuple[Path, str, float | None, int, str]] = []
    total_cost = dict.fromkeys(WEIGHTS, 0)
    compactions: list[tuple[Path, str, str, bool, int, int]] = []
    for path in paths:
        turns, misses, cost, compacted = scan(path)
        total_turns += turns
        rows += [(path, *miss) for miss in misses]
        compactions += [(path, *c) for c in compacted]
        for key in total_cost:
            total_cost[key] += cost[key]
    blocks = [r for r in rows if r[4] != "resume"]
    print(f"cache-misses: {len(rows)} miss turns of {total_turns} in {len(paths)} subagent transcripts, "
          f"{sum(r[3] for r in rows)} tokens written; {len(blocks)} after a block")
    print(cost_line(total_cost))
    print(f"compactions: {len(compactions)} ({sum(1 for c in compactions if c[3])} precomputed), "
          f"{sum(c[4] for c in compactions)} tokens before, {sum(c[5] for c in compactions)} after")
    for cause in sorted({r[4] for r in rows}, key=lambda c: -sum(r[3] for r in rows if r[4] == c)):
        mine = [r for r in rows if r[4] == cause]
        gaps = [round(g) for r in mine if (g := r[2]) is not None]
        span = f"{min(gaps)}-{max(gaps)} s" if gaps else "unknown"
        print(f"  {cause}: {len(mine)} turns, {sum(r[3] for r in mine)} tokens, gaps {span}")
    if args.list:
        for path, stamp, gap, written, cause in rows:
            shown = "unknown" if gap is None else round(gap)
            print(f"{path} {stamp} gap={shown} written={written} {cause}")
        for path, stamp, trigger, precomputed, before, after in compactions:
            print(f"{path} {stamp} compaction trigger={trigger} precomputed={'yes' if precomputed else 'no'} "
                  f"before={before} after={after}")
    return 1 if blocks else 0


def main() -> int:
    return cli.main(PROG, run)


if __name__ == "__main__":
    sys.exit(main())

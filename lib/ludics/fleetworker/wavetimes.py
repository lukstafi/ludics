"""``board times <wave>`` (ludics#2055): what a wave's close-out reports of its time. How long its
batches waited for a slot, how much slot time stood idle on each box, and how long its tasks took from
launch to merge. It takes no lease, needs no identity, and changes no board, registry record or log. The
registry's listing takes its shared lock, as any ``execution list`` does, which makes the lock file on an
anchor that has none.

THE WINDOW is the wave's first ``launched_at`` (its board's ``created_at`` when no row has one) to its last
merge, or to now while a row is still open or a merged row's merge time is not known.

WHAT EACH FIGURE COUNTS

- ``slot waiting``: the ``waited`` of the wave's own batches that ended in the window, over every box's
  batch log (batchlog.py): what the slot's own process waited on that box, for a measurement to
  conclude and then for a free slot. A leg's waits on its caller's box come before that process and are
  not in it, so a leg held back there by a measurement can say 0. A batch is the wave's when it names a
  request the registry or the board gives the wave, or a checkout of the wave on that box (its rows'
  placements, its records' checkouts, the one a tip-run of its loops ran in), or ran in one. Any other
  batch is no wave's here: a merge build in a scratch tree, say. The wave's batches that were refused a slot
  in the window are counted beside it, with what they waited: most were asked again, and that wait is another.
- ``idle slots, <box>``: the box's correctness slots, as configured today, times the window, less the
  time its logged batches ran, whichever wave's they are. The time a measurement was outstanding on
  the box (its registry record, reserved to concluded, matched by the box's exact name as the slot
  matches it) is taken out first and named beside the figure, since its slots are closed then. A slot reserved for a loop counts like any other, and so does the
  time a box was asleep or halted: idle is a slot nobody used, whatever the reason.
- ``launch to merge``: for each merged task, when its row's PR merged less the row's ``launched_at``, its
  first launch (boardstore.py's THE LAUNCH STAMP), so a relaunch is inside it. The merge time is the row's
  ``merged_at``, which ``board close`` wrote from GitHub for the PR it closed (ludics#2120). GitHub is
  asked, once per row, only for one that has none it can read: a row closed before that, or by hand.

WHAT A MISSING LOG LINE DOES. batchlog.py has the closed list of batches that leave none. Such a batch
adds nothing to ``slot waiting``, which is then too low if it waited, and its time reads as idle, so
``idle slots`` is too high. No reader can see that a line is missing, so both are bounds, and only these gaps are found and said:

- a box that did not answer, or has no log: its idle time is ``not known``, never all or none of it;
- a log that begins inside the window (it is new there, or only its last MiB was read): the box's
  figure starts at the first end it has, since every batch that ended later is in it;
- a batch whose line has no ``waited``; a registry that could not be read; a task whose launch or merge
  time could not be read; the tasks still open.

Each is an ``INCOMPLETE:`` line naming the box or the tasks, and the exit is 3. Exit 0: all three figures,
none of those gaps; 1 no such board, or one that cannot be read; 2 usage; 4 the anchor did not answer.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field as made
from datetime import datetime, timezone
from typing import Any, cast

from ludics import cli
from ludics.fleetworker import batchlog
from ludics.fleetworker.boardstore import STAMP, placements_of
from ludics.fleetworker.config import Config, SpecError, box_correctness_slots
from ludics.fleetworker.cotenants import read_lines
from ludics.fleetworker.execution import field, listing, recorded_checkout, records_of, slot_record
from ludics.fleetworker.registry import one_line
from ludics.fleetworker.takeover import board_document, checked, gh_json, phase_of
from ludics.fleetworker.sshlog import not_reached
from ludics.fleetworker.transport import fleet_name

type Span = tuple[datetime, datetime]


def when_of(value: object) -> datetime | None:
    """A board's, the registry's or GitHub's time, or None for anything else."""
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return when if when is not None and when.tzinfo is not None else None


def at(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(STAMP)


def seconds(spans: Sequence[Span]) -> float:
    return sum((end - start).total_seconds() for start, end in spans)


def within(span: Span, spans: Sequence[Span]) -> list[Span]:
    """The parts of ``span`` inside ``spans``."""
    parts = [(max(span[0], start), min(span[1], end)) for start, end in spans]
    return [part for part in parts if part[0] < part[1]]


def without(span: Span, taken: Sequence[Span]) -> list[Span]:
    """``span`` less every span of ``taken``, which may overlap."""
    left: list[Span] = []
    begin = span[0]
    for start, end in sorted(taken):
        left.append((begin, start))
        begin = max(begin, end)
    left.append((begin, span[1]))
    return within(span, left)


def shown(length: float) -> str:
    if length < 120:
        return f"{length:.0f}s"
    return f"{length / 60:.0f} min" if length < 7200 else f"{length / 3600:.1f} h"


def spread(lengths: Sequence[float]) -> str:
    """The median, and with more than one length the middle half and the ends."""
    text = f"median {shown(statistics.median(lengths))}"
    if len(lengths) < 2:
        return text
    low, _, high = statistics.quantiles(lengths, n=4, method="inclusive")
    return f"{text}, middle half {shown(low)} to {shown(high)}, all {shown(min(lengths))} to {shown(max(lengths))}"


@dataclass
class Tasks:
    """The board's rows: launch and merge times, and what is missing of them."""

    launched: list[datetime] = made(default_factory=list[datetime])
    merged: list[datetime] = made(default_factory=list[datetime])
    took: list[float] = made(default_factory=list[float])
    unmerged: list[str] = made(default_factory=list[str])
    open: list[str] = made(default_factory=list[str])
    unread: bool = False  # a merge whose time is not known: it may be the last
    gaps: list[str] = made(default_factory=list[str])


def merge_time(cfg: Config, keys: dict[str, str]) -> datetime | str | None:
    """When the row's PR merged, asked of GitHub; None for a PR GitHub says is not merged; else why it is not known."""
    if "pr" not in keys or "repository" not in keys:
        return "its row names no PR"
    named = f"{keys['repository']}#{keys['pr']}"
    got = gh_json(cfg, ["pr", "view", keys["pr"], "--repo", keys["repository"], "--json", "state,mergedAt"])
    if not isinstance(got, dict):
        return f"{named} could not be read ({got if isinstance(got, str) else 'no object'})"
    data = cast(dict[str, Any], got)
    if data.get("state") != "MERGED":
        return None
    return when_of(data.get("mergedAt")) or f"GitHub gives no merge time for {named}"


def tasks_of(cfg: Config, rows: Sequence[dict[str, Any]]) -> Tasks:
    out = Tasks()
    for row in rows:
        fields = fields_of(row)
        task, phase = str(row.get("task")), phase_of(fields)
        launch = when_of(fields.get("launched_at"))
        if launch is not None:
            out.launched.append(launch)
        if phase in ("active", "unknown"):
            out.open.append(f"{task} ({phase})")
            continue
        keys, _ = checked(fields)
        if phase != "merged" and "pr" not in keys:
            out.unmerged.append(f"{task} ({phase})")
            continue
        merge = when_of(fields.get("merged_at")) or merge_time(cfg, keys)
        if merge is None:
            out.unmerged.append(f"{task} (its PR is not merged)")
        elif isinstance(merge, str):
            out.unread = True
            out.gaps.append(f"task {task} has no merge time: {merge}")
        else:
            out.merged.append(merge)
            if launch is None:
                out.gaps.append(f"task {task} has no launch time on the board")
            elif merge < launch:
                out.gaps.append(f"task {task} is left out: its PR merged before its launch time on the board")
            else:
                out.took.append((merge - launch).total_seconds())
    if out.open:
        out.gaps.insert(0, f"still open: {', '.join(out.open)}")
    return out


def fields_of(row: dict[str, Any]) -> dict[str, str]:
    raw: Any = row.get("fields")
    return {str(k): str(v) for k, v in cast(dict[Any, Any], raw).items()} if isinstance(raw, dict) else {}


@dataclass
class Wave:
    """What tells the wave's batches from another's, and the boxes it named."""

    boxes: set[str] = made(default_factory=set[str])
    requests: set[str] = made(default_factory=set[str])
    checkouts: dict[str, set[str]] = made(default_factory=dict[str, set[str]])

    def has(self, batch: batchlog.Batch | batchlog.Identity, box: str) -> bool:
        return batch.request in self.requests or any(
            batchlog.is_workers(batch, "", checkout) for checkout in self.checkouts.get(box, ()))


def wave_of(cfg: Config, wave: str, rows: Sequence[dict[str, Any]], records: Sequence[dict[str, Any]]) -> Wave:
    out = Wave()

    def placed(box: str, *checkouts: str) -> None:
        out.boxes.add(fleet_name(cfg, box))
        out.checkouts.setdefault(fleet_name(cfg, box), set()).update(filter(None, checkouts))

    for row in rows:
        keys, _ = checked(fields_of(row))
        for key in ("standing", "requests"):
            out.requests.update(word for word in keys.get(key, "").split() if word != "none")
        if "agent_host" in keys and "worktree" in keys:
            placed(keys["agent_host"], keys["worktree"])
        for box, path in placements_of(row):
            placed(box, path)
    for record in records:
        if field(record, "request", "wave") != wave:
            continue
        host = str(field(record, "request", "execution_host"))
        placed(host)
        # A measurement runs in a hold, which the batch log has no line for.
        if field(record, "request", "kind") != "measurement":
            out.requests.add(str(record.get("request_id")))
            placed(host, recorded_checkout(record))
            # A tip-run's slot logged before ludics#2121 names no request and no checkout: only where it ran tells it.
            if record.get("tip_run") is True and isinstance(ran := record.get("remote_checkout"), str):
                placed(host, ran)
    return out


def held_spans(cfg: Config, records: Sequence[dict[str, Any]], box: str, now: datetime) -> list[Span]:
    """When a measurement was outstanding on ``box``: a concluded record's ``updated_at`` is its conclusion."""
    spans: list[Span] = []
    for record in records:
        if (field(record, "request", "kind") != "measurement"
                or fleet_name(cfg, str(field(record, "request", "execution_host"))) != box):
            continue
        start = when_of(record.get("created_at"))
        end = when_of(record.get("updated_at")) if record.get("state") == "concluded" else now
        if start is not None and end is not None:
            spans.append((start, end))
    return spans


def box_batches(cfg: Config, box: str) -> tuple[list[batchlog.Batch], list[batchlog.Refused], str]:
    """The batches the box's log has, those refused a slot, and why there are none to go by, or ''."""
    read = slot_record(cfg, box, batchlog.NAME, "batch log")
    if isinstance(read, str):
        return [], [], read
    if read.text is None:
        return [], [], f"no batch log on {box} ({read.path})"
    logged = read_lines(read.text)
    batches = [batch for line in logged if (batch := batchlog.batch_of(line)) is not None]
    refused = [batch for line in logged if (batch := batchlog.refused_of(line)) is not None]
    return batches, refused, "" if batches else f"the batch log on {box} ({read.path}) holds no batch"


def idle(cfg: Config, box: str, batches: Sequence[batchlog.Batch], window: Span, held: Sequence[Span]) -> tuple[str, str]:
    """The box's idle figure over the part of the window its log covers, and the gap in it, or ''."""
    try:
        slots = box_correctness_slots(cfg, box)
    except SpecError as exc:
        return "not known", f"{box}'s slots are not known: {exc}"
    begins = min(batch.ended for batch in batches)
    if begins >= window[1]:
        return "not known", f"the batch log on {box} begins at {at(begins)}, after the window"
    covered = (max(window[0], begins), window[1])
    gap = f"the batch log on {box} begins at {at(begins)}; nothing is known of the box before" if begins > window[0] else ""
    free = without(covered, held)
    closed = seconds([covered]) - seconds(free)
    beside = f"; a measurement held the box {shown(closed)}" if closed else ""
    if not free:
        return f"none open{beside}", gap
    whole = slots * seconds(free)
    busy = sum(seconds(within((batch.started, batch.ended), free)) for batch in batches)
    unused = max(whole - busy, 0.0)
    return f"{unused / 3600:.1f} of {whole / 3600:.1f} slot-hours ({unused / whole:.0%}), {slots} slot{'s' if slots > 1 else ''}{beside}", gap


def cmd_times(cfg: Config, wave: str) -> int:
    doc = board_document(cfg, wave)
    if isinstance(doc, int):
        return doc
    rows = [cast(dict[str, Any], row) for row in cast(list[Any], doc.get("tasks")) if isinstance(row, dict)]
    done = listing(cfg, options={"compact": True})
    if done.unreachable:
        cli.say(not_reached(done, "BOARD", cfg.anchor))
        return 4
    records = records_of(done.out) if done.rc == 0 else None
    tasks = tasks_of(cfg, rows)
    gaps = list(tasks.gaps)
    if records is None:
        gaps.append("the registry could not be read, so a measurement's time counts as idle and a batch is known"
                    " as the wave's by the board alone")
    now = datetime.now(timezone.utc)
    started = min(tasks.launched, default=when_of(doc.get("created_at")) or now)
    closed = not tasks.open and not tasks.unread and bool(tasks.merged)
    window = (started, max(started, *tasks.merged) if closed else now)
    ours = wave_of(cfg, wave, rows, records or [])

    logged = 0
    waits: list[int] = []
    vain: list[int] = []  # what the wave's refused batches waited
    lines: list[str] = []
    for box in dict.fromkeys([*(fleet_name(cfg, box) for box in cfg.boxes.split()), *sorted(ours.boxes)]):
        batches, refused, why = box_batches(cfg, box)
        vain += [one.waited for one in refused if window[0] <= one.refused <= window[1] and ours.has(one.batch, box)]
        if why:
            lines.append(f"idle slots, {box}: not known")
            gaps.append(f"{why}, so its idle time and the wave's waits there are not known")
            continue
        text, gap = idle(cfg, box, batches, window, held_spans(cfg, records or [], box, now))
        lines.append(f"idle slots, {box}: {text}")
        if gap:
            gaps.append(gap)
        mine = [batch for batch in batches if window[0] <= batch.ended <= window[1] and ours.has(batch, box)]
        logged += len(mine)
        waits += [batch.waited for batch in mine if batch.waited is not None]
        if unsaid := sum(batch.waited is None for batch in mine):
            gaps.append(f"{unsaid} of the wave's batches on {box} do not say how long they waited")

    cli.say(f"WAVE TIMES {wave}: {at(window[0])} to {at(window[1])}, {shown(seconds([window]))}"
            f" (first launch to {'last merge' if closed else 'now'})")
    beside = f"; {len(vain)} more refused a slot after waiting {shown(sum(vain))} in all" if vain else ""
    if waits:
        cli.say(f"slot waiting: {logged} batches logged, {sum(wait > 0 for wait in waits)} of them waited,"
                f" {shown(sum(waits))} in all; {spread(waits)}{beside}")
    else:
        cli.say(f"slot waiting: not known, {logged or 'no'} batches of the wave logged{beside}")
        if not logged:
            gaps.append("no batch of the wave is in any log that was read")
    for line in lines:
        cli.say(one_line(line))
    cli.say(f"launch to merge: {spread(tasks.took) if tasks.took else 'not known'} ({len(tasks.took)} of {len(rows)} tasks)")
    if tasks.unmerged:
        cli.say(one_line(f"closed without a merge: {', '.join(tasks.unmerged)}"))
    for gap in gaps:
        cli.say(one_line(f"INCOMPLETE: {gap}"))
    return 3 if gaps else 0

---
name: cross-coordinator
description: Keep the issue waves of several projects going from one long-lived session - decide when a project gets its next wave and start it, set each wave's share of the fleet before launch, watch, and run the weekly pause. Use when asked to cross-coordinate waves, or to take over from the session that did.
---

# Cross-coordinator

You keep the schedule of every project and start their waves. Each wave is run by its project's own
coordinator, one long-lived session per project, with the [issue-wave](../issue-wave/SKILL.md) skill.
You launch no worker and hold no lease, so you may share a machine with any coordinator. You advise
and do not command: a coordinator may refuse a hint, and approvals come only from the maintainer.

Verbs below are `~/.claude/skills/issue-wave/scripts/fleet-worker.sh <verb>`.

## Take over

1. Read `schedule show` and `status --json --since 48`: the live leases, the halts, and the boards with
   their notes (long: select from it). Where they differ, the leases and boards are right.
2. Once the keeper that the schedule names is gone, or when there is no schedule, run `schedule take`,
   then correct the rows.
3. Find each project's coordinator session: the `session` note on its last wave's board, else your
   session list. Do not write to one that is resting after a close-out; when you cannot tell how long
   it has rested, give it a full hour.
4. Fetch, then read the last commit of `issue-wave/worker-defaults.json` on `origin/main`: a switch made
   for a usage limit is yours to undo.

## A project's next wave

A wave has closed when its lease is released, after its last post-wave round. Then:

1. **Leave its session alone for at least an hour**, so that it can compact while idle. Any message,
   from anyone, restarts the clock. (Seen on two sessions only: gaps of 60, 61 and 90 minutes
   compacted at 243,000 to 262,000 tokens; 81 minutes at 187,000 and 120 at 92,000 did not. The cutoff
   seems to be near 200,000, and a session under it starts the next wave with room to spare.)
2. **Meanwhile plan the project in a separate agent**, with the
   [issue-planning](../issue-planning/SKILL.md) skill.
3. **Start the wave when all of these hold**: the plan is current; the machines have room (at most
   three live waves and about 25 tasks in flight over all projects, until evidence says otherwise); no
   weekly pause is near (below); and the plan holds enough worthwhile work, not polish alone.

Start it by a message to that session, without asking for confirmation: the maintainer can veto from
the wave summary. What the maintainer holds stays held, and the plan's "ask" questions stay theirs. A
project with no session needs a new one, which the desktop app starts only on a turn that the
maintainer's own message began, so ask them to write to you. Never put a coordinator that holds the
skills repository on a machine with another project's.

The message says:

- reread the `issue-wave` skill and the new plan (pull its checkout first) before scoping, and do not
  rely on what compaction kept;
- launch without waiting for confirmation, the longest dependency chains first;
- its share, in slots per box, to be set before launch in `wave.json` (`places`: boxes for owed runs),
  `queue.json` (`capacity`: workers per box) and `tail.md`, which every brief carries (batches per box,
  the order of heavy runs, how timing windows are announced);
- the families the maintainer chose, where `wave defaults` gives others, and what this skill's
  *Model families* asks of a coordinator when a model refuses a task;
- when the next pause starts, and what is held;
- note its own session id, the one messages go to (`get_session "self"`), on the board (`board note
  <wave> session=<id>`), and write to you, at yours, with the wave's id at launch and again when it
  has released its lease.

Advice sent mid-run costs interventions. When a share has to change, change one wave's at a time, and
raise one only when the wave that gives the slots has agreed or closed; they go to waves with work
ready. The change reaches the tasks prepared after it; running workers keep their briefs.

## Watch

Three things, and otherwise stay quiet:

- **work piling up on a box**: `execution slot --holders`, run on that box, lists its holders and
  waiters;
- **boxes standing idle**: the same verb prints nothing, while `load` shows the box up;
- **a wave whose median launch-to-merge time is rising**: `board times <wave>` works on a live wave,
  where exit 3 is normal; compare it with the project's earlier ones.

Act, by a hint or a changed share, on two readings some minutes apart, never on one. Leave a box
alone while `status <box>` shows a measurement.

While a wave is live or a time you wait for is ahead, keep a background shell command running
whose end wakes you, a `sleep` say: the app pauses an idle session, and timers fire late or never
([Stay alive](../issue-wave/SKILL.md#stay-alive-but-design-for-dying)).

## Model families

Ask the maintainer ahead of time, while they are around, which families the coming waves use. The
question never blocks a launch: the current defaults apply until it is answered.

- **A usage limit is hit**: switch `issue-wave/worker-defaults.json` to another variant
  ([Worker defaults](../issue-wave/references/coordinator-kit.md#worker-defaults)), keeping each
  reviewer in another family than its workers. Commit it in a detached worktree at `origin/main` and
  push it straight to `main`. The commit message names the maintainer's own choice and when the limit
  resets; restore that choice then. After either, `refresh` each coordinator's box, since `wave
  defaults` reads the checkout there. A live wave keeps the lineup in its `wave.json`. Where no variant
  avoids the family in every role, reviewer and planner included, name the other models in the start
  message, for the wave's own file.
- **Only you edit that file.** A coordinator that sees a model refuse a task moves that one task to
  another family, with a reviewer in another family than the new worker, and reports it. When one family
  keeps refusing, change the default.
- **A refusal that raises a real objection to the work** goes to the maintainer, not to another model.

## The weekly pause

It starts on Tuesday morning; `next_pause` holds that date.

1. From about a day and a half before, start no wave that would run past it (OCANNL's run longest).
   Shorter waves fill the time.
2. On Tuesday morning, tell each live coordinator to finish its scope, add no task and start no
   further post-wave round. Start no wave.
3. When the last lease is released, at whatever hour, run the [ocannl-sweep](../ocannl-sweep/SKILL.md)
   skill.
4. While all is settled: fix or file the sweep's failures, land the changes that no wave may be live
   for, and do machine upkeep. The maintainer can review the week's `unreviewed` ledger rows.
5. Plan every project, set the next `next_pause`, and start waves again.

## The schedule

Write each change when it happens (`schedule set`), so that a fresh session can take over at any time.
The states: `running`, until the lease is released; `closing`, from then until the project is planned
and rested; `ready`, waiting for room; `held`, by the maintainer or for want of worthwhile work. When
a wave has closed, clear its `shares` and keep its `wave`, which leads to its board.

You record every planning run and sweep, also one that somebody started by hand, from the run's own
record: `planned_at` from the `Plans-checked` trailer of the published plan's commit, `last_sweep_at`
from the start time in the report of a complete sweep. No other session takes the schedule to record
one. When either is overdue, [age-check.sh](../scripts/age-check.sh) opens an issue, and closes it
when every check reads fresh.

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
   session list. Do not write to one that is resting after a close-out; when unsure how long it has
   rested, give it a full hour.
4. Fetch, then read the last commit on `origin/main` whose subject starts `Worker defaults:`. A
   temporary switch is yours to undo.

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

Message that session to start it, without asking: the maintainer can veto from the wave summary. What
they hold stays held; the plan's "ask" questions stay theirs. A project with no session needs one,
which the desktop app starts only on a turn the maintainer's own message began, so ask them to write
from that app: over Remote Control it refuses sessions on another folder or machine. Two
coordinators never share a machine when either holds the skills repository.

The message says:

- reread the `issue-wave` skill and the new plan (pull its checkout first) before scoping, and do not
  rely on what compaction kept;
- launch without waiting for confirmation, the longest dependency chains first;
- its share, in slots per box, to be set before launch in `wave.json` (`places`: boxes for owed runs),
  `queue.json` (`capacity`: workers per box) and `tail.md`, which every brief carries (batches per box,
  the order of heavy runs, how timing windows are announced);
- what this skill's *Model families* asks of a coordinator when a model refuses a task;
- when the next pause starts, and what is held;
- note its own session id (`get_session "self"`) on the board (`board note <wave> session=<id>`);
- write only when needed, to your session's name, not your `local_` id: its turn reports reach you by
  themselves, at launch and release too.

Advice sent mid-run costs interventions. When a share has to change, change one wave's at a time, and
raise one only when the wave that gives the slots has agreed or closed; they go to waves with work
ready. Running workers keep their briefs.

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
question never blocks a launch: the current defaults apply until it is answered. The answer, and every
temporary switch, goes into `issue-wave/worker-defaults.json`; a start message names no family.

- **To change the file**, copy a variant over it
  ([Worker defaults](../issue-wave/references/coordinator-kit.md#worker-defaults)). Where none fits,
  write one in `issue-wave/worker-defaults/` for the same commit. Each reviewer stays in another family
  than its workers. Commit in a detached worktree at `origin/main` and push straight to `main`; the
  subject starts `Worker defaults:`, and the message names the maintainer's own choice. Then `refresh`
  each coordinator's box, where `wave defaults` reads it. A live wave keeps its lineup.
- **A usage limit is hit**: switch to a variant without that family in any role, and say in the
  message when the limit resets. Restore the maintainer's choice then. An answer given during a switch
  is the new choice to restore: commit it the same way, empty if the file stays.
- **Only you edit that file.** A coordinator that sees a model refuse a task moves that one task to
  another family, with a reviewer in another family than the new worker, and reports it. When one family
  keeps refusing, change the default.
- **A refusal that raises a real objection to the work** goes to the maintainer, not to another model.

## The weekly pause

It starts on Tuesday morning; `next_pause` holds that date.

1. From about a day and a half before, start no wave that would run past it (OCANNL's run longest).
2. On Tuesday morning, tell each live coordinator to finish its scope, add no task and start no
   further post-wave round. Start no wave.
3. When the last lease is released, at whatever hour, run the [ocannl-sweep](../ocannl-sweep/SKILL.md)
   skill.
4. While all is settled: fix or file the sweep's failures, land the changes that no wave may be live
   for, and do machine upkeep.
5. Plan every project, set the next `next_pause`, and start waves again.

## The schedule

Write each change when it happens (`schedule set`), so that a fresh session can take over. The states:
`running`, until the lease is released; `closing`, then until planned and rested; `ready`, waiting for
room; `held`, by the maintainer or for want of worthwhile work. When a wave has closed, clear its
`shares` and keep its `wave`, which leads to its board.

You record every planning run and sweep, hand-started ones too, from the run's own record:
`planned_at` from the `Plans-checked` trailer of the published plan's commit, `last_sweep_at` from the
start time in the report of a complete sweep. No other session takes the schedule to record one. When
either is overdue, [age-check.sh](../scripts/age-check.sh) opens an issue, and closes it when every
check reads fresh.

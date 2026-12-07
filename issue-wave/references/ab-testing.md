# A/B waves: two worker profiles compared

Read this for a wave whose wave file has a `split`, or when the user asks for a comparison of
workers or for load balancing between them. A wave with one kind of worker needs none of it. The
split the site runs when the user leaves workers open is in
[`worker-defaults.json`](../worker-defaults.json).

## The split

```json
"split": {"by": "issue-number", "odd": "sol", "even": "neon"}
```

`odd` and `even` each name one of the wave file's `profiles`: the two arms. Every issue, of every
tier, goes to the arm of its issue number's parity. A post-wave task takes its source issue's arm,
and post-wave batching groups tasks by area within each arm. Name each task's tier and arm in the
wave summary, and give `wave prep` the tier (`--tier`, or the queue entry's `tier`), since the
comparison groups by both.

What keeps it a comparison:

- **Never pick the arm for fit.** That judgment is the selection bias the test exists to remove.
- **A task its arm cannot serve is reported**: no box whose CLI serves the model, or a capability
  the transport lacks. It changes arm only on the user's word, marked in the wave summary as a
  reassignment.
- **The arms differ in the worker alone**, as far as the site can arrange: the same transport and
  planning mode (it follows the tier, not the arm, so a D3 of either arm gets `paired+critique`),
  and one planner, critic and reviewer for both, the reviewer of a third family. Where no third
  family is at hand, each arm's are of the other's family (`by_kind`): say which it was in the
  reading.
- **A worker keeps its model.** Switching mid-task would leave neither arm's reading of the task.

`wave prep` checks the assignment and prints a NOTE for a worker that is off its issue's arm: a
profile of another kind, or of the arm's kind with another model or effort (`waveprep.py`, THE
ISSUE-NUMBER SPLIT). For an approved reassignment, pass `--reassignment-reason <reason>` to prep or
give the CLI entry in `queue.json` a `reassignment_reason`. A nonblank single line of printable
text marks the row as `reassignment_reason=<reason>` and suppresses the NOTE. The field also
appears in `status --json`. The driver carries the approval from the prep manifest across stale
re-prep and restart when the issue or source, effective profile and host match and any queue
reason agrees. Legacy preps need the reason explicitly in the queue. If the driver reports a
conflict, reconcile the inputs, use `wave unprep` if the task is still prepared, then prep at the
current base with the approved reason and launch by hand.

A wave file written before the object form says `"split": "issue-number"`, which names no profile:
its arms are a `codex` worker for odd issues and a `gemini` one for even.

## Load balancing is not a split

A wave that spreads its tasks over two profiles for capacity (a provider's rate limit, a box whose
CLI is busy) assigns by capacity and fit, and moves a task whenever that helps. Give its wave file
both profiles and no `split`: prep then checks nothing, and no move is a reassignment. Name each
task's profile in the wave summary. `wave ab` prints such a wave's split as `not declared`: leave
its rows out of a comparison, since their assignment was chosen.

## Reading the result

The A/B is how the site's defaults are judged. Compare the arms within a tier by review rounds
(the checkpoint's verdicts and the reviewer's findings), coordinator interventions and
launch-to-merge time, separating queueing, CI and dependency waits from active work where possible.
The 2026-11-13 split rested on qualitative observations. A retrospective of past waves could not
separate the model from its wave, project, box and era. Assigning both arms within the same waves
removes the wave, project and era. Arms of two providers still differ in the CLI that runs the
model (codex against agy), so read a result as a comparison of the two worker profiles, not of the
models alone. The issue number picks the arm and the placement table the box, so the arms' boxes
can differ: read `agent_host` first, and compare within a box or report the imbalance. Read it
within a tier group (D1 with D1/D2, D2, D2/D3 with D3) once each arm has ten merged tasks in the
group: a smaller count is a description. When a reading is in, the maintainer sets the default for
that group and its split ends. A `split` covers every tier, so while another group's runs on, a
settled group's off-arm tasks are prepared with a `--reassignment-reason` naming the reading, which
keeps their rows out of the sample.

```
fleet-worker.sh wave ab <wave.json>... [--json] [--no-github]
```

is the comparison, read-only (no lease, nothing written; `waveab.py`). It joins each named wave's
board rows, posted `reviews/*.json` checkpoint records and GitHub PRs, and prints per-wave `split`
and issue-number parity, per-arm `agent_host` counts, the three-group comparison table and the
ten-per-arm status. It marks a group ready once at least two complete arms reach ten merged tasks
(naming any arm still below ten), sets reassigned rows apart, and prints missing or partial data
without guessing. `--json` prints the joined document, and `--no-github` skips the PR reads.

A reading of the code itself pairs PRs by area before any diff is read and takes a blind judge of
each arm's family, since a judge of one family prefers its own (the 2026-11-20 retrospective).
Export blinded, area-matched pairs with `fleet-worker.sh wave ab-pairs` (`waveabpairs.py`) and
run each family's judge with `fleet-worker.sh wave ab judge` (`waveabjudge.py`), as
[ab-judging.md](ab-judging.md) describes.

## The row's fields

What the comparison reads off a board row:

- `tier` comes from prep's `--tier` or the queue entry, `model` from the profile or native launch,
  `planner` and `planner_effort` from the paired planner's invocation, and `launched_at` from the
  board's first launch stamp.
- `review` and `confirm` are the checkpoint verdicts. `pr` finds the review rounds and `merge`
  identifies the merged revision.
- `interventions` counts turns that needed judgment (an escalation's answer, a nudge, or `unstick
  --kill` or `--interrupt`), `routine_answers` the protocol's answers, and `relaunches` a CLI
  `launch --replace`, a native respawn, or a finisher from `board takeover` (ludics#1236). Each
  relaunch contributes to `relaunches` alone.

The counts start at zero on new rows. Older rows can lack fields or carry the partial-count
markers `counted_from` and `<counter>_from`. `unstick` and `launch --replace` count their own.
`board spawned` counts a native relaunch when the row already has `launched_at`. A message to a
native worker is counted by the `board tally` run beside it: its first non-blank line decides the
turn's counter by the closed list in `lib/ludics/fleetworker/tally.py`
([the native worker channel](native-claude.md#worker-channel)).

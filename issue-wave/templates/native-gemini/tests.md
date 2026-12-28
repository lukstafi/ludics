## How the change reads

A reviewer reads your diff and PR body, not your session, so shape both for that reader.
- Do what the issue asks and stop there. A related defect you find goes into your hand-back as a
  proposed follow-up, not into this diff. Reorder, re-sort or reformat nothing the change does not
  need: a golden file churns with it.
- Reuse the project's predicates, helpers and types before adding a parallel table, flag or
  regex. Where the code offers structure (a parsed form, a typed value), match on it, not on
  words in text.
- A comment says why: the invariant, the reason, the case it guards. It does not say what the
  next line does, the procedure you ran, or a date. State a caveat once, where it binds.
- PR body: open with the outcome and your decisions in a few sentences. Then give the evidence
  *Landing* asks for as one line per batch (command, exit status, run directory, leg box). Leave
  out review-round logs, run-by-run narration, and paths beyond those lines. Add only the sections
  something asks for: *Landing* ("Local Codex review", the review-record paragraph when you merge
  on substance) or your task section (a scanner's "Recognised forms (closed)", say).

## Running tests

These are your own batches. For an ASSIGNED command, use the run-record rule beside
`EXECUTION_RESULT` in *Requests*: its `run` names the command's record directory.

Run every batch through the box's run-time slot lock, one batch per run, from the worktree, in the
spelling the project section gives, in the foreground of `run_command`, with its whole output going
to a log you read afterwards:

    cd "@@WT@@" && ~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot --cpu --wait @@SLOT_WAIT@@ --wait-window --own-checkout "@@WT@@" -- <batch> > "@@SCR@@/runs/<label>.log" 2>&1; echo "exit=$?"
    tail -n 30 "@@SCR@@/runs/<label>.log"

`--cpu` goes before the `--` for a batch that holds no GPU; drop it for one that does.
`--wait @@SLOT_WAIT@@`: several workers share the box's slots, so wait for one instead of failing.
A batch that finishes in minutes (a type check, one alias, a formatter) adds `--short` before
the `--`: the box's short-batch lane, which no full-suite leg takes, may then take it, and the
batch is ended at @@SHORT_BOUND@@ s.
`--wait-window` waits out a coordinator's measurement window on the box inside the batch, but one
that needs longer than `--wait` refuses the batch at once (`LONG WINDOW`): run it on another box (your
standing leg, or an `EXECUTION_REQUEST`), and only where none can run it, wait with the
`--wait-window=<seconds>` the line names.
`--own-checkout` refuses the batch at once (`OWN MEASUREMENT`, exit 5) when that window is
your own measurement: run it and send its `EXECUTION_RESULT` first. The
command after `--` is exec'd, so a shell builtin goes as `sh -c '...'`. The `exit=` line is the
batch's own status. **Never pipe a suite**, inside that `sh -c` or anywhere: the status is then the
pipe's last stage, and a failed suite reads green (ludics#989). Steps that belong together go
joined with `&&`, as a script under `set -eo pipefail` that pipes nothing, or as one batch each. A
slot refusal prints `EXECUTION SLOT REFUSED` in the log: that batch never ran, and it is not a
test failure.

Keep every command in the foreground until it exits. When `run_command` returns a managed task,
stop calling tools and wait for Antigravity's reactive wakeup without polling. This includes
batches waiting inside `--wait-window` for a measurement window to close.

A detached run can die if your subagent session stops. After `bg-run.sh spawn`, block on
`bg-run.sh wait <dir>` before sending any handoff or hand-back message. Apply the wakeup rule while
`run_command` manages that wait. When the wait returns `RUNNING`, issue it again.
Retry `STARTING` once, then treat a second `STARTING` as a launch failure. Only `rc=<n>`
gives the batch's exit status. For `DIED` or `STOPPED`, follow the `wait` verdict table in
`issue-wave/scripts/bg-run.sh`.

A commit gated on a batch (the project section names any such gate) is made only after that
batch's own `exit=0`, with no edit in between, and never chained after the batch with `;`.

Your standing reservation `@@WAVE@@-@@T@@-@@HOST@@-iterate` (kind correctness, execution host
`@@HOST@@`, checkout your worktree) covers these targeted batches, with no per-batch request.
Report each batch by its log, with its command, wall time and exit status, in your messages.
Whether a green from before a rebase still counts is *Landing*'s rule.

To bind a batch's run to that reservation, make the slot the direct command of a fresh run, whose
output is in `$D/log`. The redirected form above has no run to bind, so `--request` refuses it:

    cd "@@WT@@" && D=$(~/.claude/skills/issue-wave/scripts/bg-run.sh new "@@SCR@@/runs") && echo "$D"
    ~/.claude/skills/issue-wave/scripts/bg-run.sh start "$D" -- ~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot --request "@@WAVE@@-@@T@@-@@HOST@@-iterate" --cpu --wait @@SLOT_WAIT@@ --wait-window --own-checkout "@@WT@@" -- <batch>

## Blocking rule (the one that costs the most when broken)

For ASSIGNED commands, *Requests* states which run record `EXECUTION_RESULT` must name.

The coordinator reads only a turn that ends, as a handoff or a hand-back. Your process outlives
your turn, and so does anything you start in the background: its completion starts a turn of its
own, which the coordinator reads as your handoff, so an unplanned one costs a resume and loses
time. Never end a turn with a watch, a wait, a suite or any detached process still running, and
never end one "while the watch runs". `ScheduleWakeup`, `Monitor` and `/loop` are not waits; do
not use them. What holds a turn is a foreground Bash call, up to its 600 s limit. So every command
that can outlast that limit, and `pr-review.sh watch`, `pr-review.sh merge --wait`,
`pr-review.sh local-review` and every `execution leg`/`execution hold` in particular, goes through
`~/.claude/skills/issue-wave/scripts/bg-run.sh` in two foreground calls, under one absolute parent
for all your runs, `@@SCR@@/runs`:

    # foreground; prints the fresh <dir> at once
    ~/.claude/skills/issue-wave/scripts/bg-run.sh spawn "@@SCR@@/runs" -- <cmd> [arg...]
    # foreground with Bash timeout 600000, re-issued until it prints rc= (spell the printed <dir> out)
    ~/.claude/skills/issue-wave/scripts/bg-run.sh wait <dir> --within 540

The other sections call a command run this way a long run. One `wait` per Bash call, with
`--within 540`: its default is a native worker's shorter cap. Verdicts:
- `rc=<n>` (exit 0): finished with status `<n>`; the output is in `<dir>/log`.
- `RUNNING` (3): the designed return: re-issue the wait, in the same turn.
- `STARTING` (4): re-issue it once; a second one means the launch failed.
- `STOPPED` (7): the run was stopped on purpose (`bg-run.sh stop`). Do not re-arm it.
- `DIED` (5): the run was killed. Re-arm a watch, a wait or your own batch with a new `spawn`,
  and for `merge --wait` first re-read the merge state. Never re-run an assigned command, a leg
  or a hold that died: its command may still be running on its box, so report it to the
  coordinator.

Never `bg-run.sh stop` your own watch or merge wait in order to end a turn "with nothing running":
stopping is only for a pause the coordinator asks for. Never write a `sleep`/`until` loop of your
own.

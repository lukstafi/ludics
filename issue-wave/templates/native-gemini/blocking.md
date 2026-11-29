## Blocking rule (the one that costs the most when broken)

For ASSIGNED commands, *Requests* states which run record `EXECUTION_RESULT` must name.

Never send a handoff or hand-back while a watch, a merge wait, a suite or any detached process is
still running. Run `pr-review.sh watch`, `pr-review.sh merge --wait`, `pr-review.sh local-review`,
`execution leg`, `execution hold` and every suite in `run_command` (with `IsDaemon: false`). The
other sections call a command run this way a long run. When `run_command` returns a managed task,
stop calling tools and wait for Antigravity's reactive wakeup without polling.

After `bg-run.sh spawn`, block on `bg-run.sh wait <dir>` before sending your handoff or hand-back.
Apply the wakeup rule while `run_command` manages that wait. When the wait returns `RUNNING`, issue
it again. Retry `STARTING` once, then treat a second `STARTING` as a launch failure. Only `rc=<n>`
gives the run's exit status. For `DIED` or `STOPPED`, follow the `wait` verdict table in
`issue-wave/scripts/bg-run.sh`. Check the PR state before re-arming a dead merge wait.

When a long run needs a run record, allocate a fresh directory and keep it in the foreground of
`run_command`, under one absolute parent for all your runs, `@@SCR@@/runs`:

    D=$(~/.claude/skills/issue-wave/scripts/bg-run.sh new "@@SCR@@/runs")   # prints a fresh directory
    ~/.claude/skills/issue-wave/scripts/bg-run.sh start "$D" -- <cmd> [arg...]
    cat "$D/rc"; tail -n 30 "$D/log"

Never wait with a sleep loop of your own.

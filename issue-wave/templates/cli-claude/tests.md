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
spelling the project section gives, always in the background form, and block on it inside your
turn. Several workers share the box's slots, so a batch may queue for one well past your 600 s
Bash limit: there is no "will this fit?" judgment to make.

    # foreground; prints <dir> at once
    cd "@@WT@@" && ~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot --bg "@@SCR@@/runs" --cpu --wait @@SLOT_WAIT@@ --wait-window --own-checkout "@@WT@@" -- <batch>
    # foreground, Bash timeout 600000, re-issued until it prints rc= (spell the printed <dir> out)
    ~/.claude/skills/issue-wave/scripts/bg-run.sh wait <dir> --within 540

`--cpu` goes before the `--` for a batch that holds no GPU; drop it for one that does.
`--wait @@SLOT_WAIT@@`: several workers share the box's slots, so wait for one instead of failing.
A batch that finishes in minutes (a type check, one alias, a formatter) adds `--short` before
the `--`: the box's short-batch lane, which no full-suite leg takes, may then take it, and the
batch is ended at @@SHORT_BOUND@@ s.
A batch still queued has `waiting up to` and no `held for:` in its log. Then, from the worktree,
`~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot --idle-leg "@@SCR@@/runs"`
names your standing leg on another box when no run of yours appears to hold it: advice, not a check
of that box. Only a batch that is safe to interrupt and rerun (tests or lint that write nothing
outside scratch) and whose exact source is already pushed may move: run `bg-run.sh stop <dir>`,
then `bg-run.sh wait <dir>`. Relaunch it as the leg at that SHA only when both read `STOPPED`; on
`NOT RUNNING: rc=...` it finished, so use that result; on anything else leave it where it is. Any
other batch, including one that gates uncommitted edits, stays here.
`--wait-window` waits out a coordinator's measurement window on the box inside the batch, but one
that needs longer than `--wait` refuses the batch at once (`LONG WINDOW`): run it on another box (your
standing leg, or an `EXECUTION_REQUEST`), and only where none can run it, wait with the
`--wait-window=<seconds>` the line names.
While a batch waits, keep re-issuing `bg-run.sh wait`.
`--own-checkout` refuses the batch at once (`OWN MEASUREMENT`, exit 5) when that window is
your own measurement: run it and send its `EXECUTION_RESULT` first.
The command after `--` is exec'd, so a shell builtin goes as `sh -c '...'`.
**Never pipe a suite**, inside that `sh -c` or anywhere: `rc=` is then the pipe's last stage, and a
failed suite reads green (ludics#989). Steps that belong together go joined with `&&`, as a script
under `set -eo pipefail` that pipes nothing, or as one batch each; read `<dir>/log` with `tail` or
`grep` in a later call. A slot refusal prints `EXECUTION SLOT REFUSED`: that batch never ran, and
it is not a test failure.

A commit gated on a batch (the project section names any such gate) reads that batch's own
published status once the wait has printed `rc=`, with no edit in between, and never chains the
commit after the batch with `;`:

    cd "@@WT@@" && [ "$(cat <dir>/rc)" = 0 ] && git commit ...; echo "gate exit=$?"; tail -n 20 <dir>/log

Your standing reservation `@@WAVE@@-@@T@@-@@HOST@@-iterate` (kind correctness, execution host
`@@HOST@@`, checkout your worktree) covers these targeted batches, with no per-batch request.
Report each batch by its run directory, with its command, wall time and exit status, in your
messages. Whether a green from before a rebase still counts is *Landing*'s rule.
To bind a batch's run to that reservation, add `--request "@@WAVE@@-@@T@@-@@HOST@@-iterate"` to the `--bg` form
above, before its `--`.

## Requests: anything beyond your standing reservations

A leg on another box not covered by your task section, a measurement (only for a timing-grade
claim or a run that needs the box to itself), a full suite (unless the project section says your
standing reservation covers it), or any batch that can hold a slot past about 20 minutes needs a
request first. End your turn with a final message carrying the block(s) below, back to back,
nothing after the last (do not start the run):

    EXECUTION_REQUEST
    {"request_id":"@@WAVE@@-@@T@@-<host>-<k>","execution_host":"<box>","kind":"correctness|measurement",
     "requested_revision":"<full 40-hex pushed SHA (git rev-parse), or head-of:@@BR@@>",
     "checkout":"<absolute path on the execution host: for a leg, its --worktree>",
     "purpose":"<what the run is for, in one line>",
     "command":"<one bounded command>","log":"-"}
    END_EXECUTION_REQUEST

Use the full commit SHA for a head whose branch has not been pushed. The commit itself must
already be visible to GitHub. Use `head-of:@@BR@@` only once that branch exists on GitHub.

Before you request a full suite, another long owed run or a measurement, and again before you rebind
one to a rebased head, check that the head still compiles merged with the current base, which a merge
without a textual conflict does not show. From your worktree, with the head committed, run
`git fetch origin +refs/heads/@@MAIN@@:refs/remotes/origin/@@MAIN@@`, then as a long run (*Blocking
rule*), which takes its own slot:

    ~/.claude/skills/ship-pr/scripts/pr-review.sh --repo @@REPO@@ merge-build --recheck-only --base refs/remotes/origin/@@MAIN@@ --head HEAD

It runs the project's `recheck` command on the merged tree, after its `guard` where both sides changed
what that guard reads. Only exit 0 lets you send the request or the rebind: `PASSED`, or a project with
neither to run (`no recheck`, `no build`). Exit 1 is a clash:
fix it and check again. Any other exit (the config unread, no free slot, a timeout) is no verdict:
clear its cause and run it again. Where you cannot, or where the output says @@MAIN@@ alone fails the
same way, end your turn with what it printed and no request: the coordinator decides.

A measurement also declares its inputs: add `"inputs":["<path pattern>",...]`, the paths whose
change on the base would make your numbers describe a tree that is no longer the base (`bench/programs/`, a
directory and everything below it; `src/*.ml`, `*` crossing `/`; `tools/evaluate.py`, one file).
Declare everything the measurement reads. Exclude files it writes and committed results.
Rebase before requesting if main changed an input. Results carry only while inputs stay unchanged
and every pattern names a measured file. An `EXACT HEAD ONLY` warning means they cannot carry.
Repeat your list on retry. Assignment adds coordinator inputs. `pr-review.sh merge` holds other
PRs changing either set during execution and after a pass until your @@BR@@ PR merges or closes
(or hand-back if none opens). For a measurement that only chooses a setting (a job count) and whose
numbers are no PR's evidence, add `"settings_only":true`: both sets are released when it concludes.

Always name a measurement's `"deadline":<seconds>`: its whole time from its hold's opening to its
conclusion. Size it from what your dry run, or an earlier run of the same commands, took: about half
as long again, every arm counted. Batches for that box wait on what you name, or go elsewhere.
1800 or less (the default bound; a wave file may set another) is assigned without
asking; a longer one may wait for the coordinator's approval, and a block without one counts as
3600. Do not understate it: your wait on it is read as a stall after that. A longer `--deadline` on
the hold or leg itself, `leg_options` included, raises it (`--control` doubles a leg's).

A correctness witness that needs an idle box (a deadline that must fire, say) is a `measurement` too:
a `correctness` run shares its box, whatever its `purpose` asks. It owes no timing result: the
command's exit status is the verdict. Give its `execution_host` (never `needs`) and `"deadline"`, and
no `--cpu`, `--gpu`, `--wait` or `--wait-window` in `leg_options`. Leave `inputs` out unless the result
must carry to a later head: with none from the coordinator either, assignment warns `EXACT HEAD
ONLY` and no other PR is held.

For a native Windows witness, use this separate block instead of an `EXECUTION_REQUEST` for a
`-win` host. Name `elite-nv-wsl` and `elite-nv-win`: `elite` boots Windows alone, so nothing
reboots; a dual-boot box's Linux fleet name works too, at the cost of rebooting it out of Linux.
End the turn; the driver hands it to coordinator attention immediately, without assignment
retries. The coordinator owns the measurement reservation, any boot and recovery (see *Bounded
native Windows verification* in `issue-wave/references/executions.md`). Supply the pushed
revision, the absolute local script path for the coordinator to review, and the cap. The site
supplies the Windows paths.

    WINDOWS_WITNESS_REQUEST
    {"request_id":"@@WAVE@@-@@T@@-windows-<k>","linux_host":"<the box's fleet name: elite-nv-wsl>",
     "windows_host":"<native Windows ssh alias>","requested_revision":"<full pushed 40-hex SHA>",
     "script":"<absolute local script path>","cap_seconds":120,"purpose":"<Windows witness needed>"}
    END_WINDOWS_WITNESS_REQUEST

Do not combine this block with other handoff markers. Wait for the coordinator's result or
repair instructions; an attention handoff is not authorization to run or retry the witness.

For a cross-box leg you may give `"runner":"<runner-executable> <runner-args>","clone":"<the box's checkout>"`
in place of `"command"`. Give the executable and arguments as an array or one line of shell words.
Use `"leg_options":["--reads-no-config"]` for a runner that reads no project configuration, or
`"leg_options":["--deadline","120"]` for a bounded correctness leg. Add `"--cpu"` only for a
runner that holds no GPU: a full suite on a GPU box may hold one, and the project's runner then
refuses the leg (lukstafi/ocannl-staging#2531). Assignment places
those words before the leg's `--` and defaults to `--wait-window` for correctness.
Keep `"checkout"` for the far-side worktree and `"clone"` for its Git checkout. Use a full
`"command"` for shell syntax such as redirection or to pass a runner's own literal
`--cpu`, `--gpu` or `--reads-no-config` after the leg's `--` (ludics#1262).
Read `issue-wave/references/executions.md`, *A leg on another box*,
before writing a leg yourself: it runs from `@@HOST@@` as `~/.claude/skills/issue-wave/scripts/fleet-worker.sh
execution leg --request <id> --rev <sha> --checkout <the box's clone> --worktree <that
clone>-worktrees/@@WORKER@@ -- <command>` as a long run (*Blocking rule*), itself the spawned command:
started from a script of yours, it leaves `run-evidence` no facts. The far-side worktree is yours;
the far-side clone is served to every session there and stays clean on its main branch. Spell
far-side paths absolutely (an unquoted `~` expands to YOUR home). A measurement holds its run only: the
build, the fixtures and a dry run go first under your standing reservation. A measurement on
`@@HOST@@` is `fleet-worker.sh execution hold --request <id> --record <a new directory under your
runs parent> -- <runner>` as a long run;
on another box an `execution leg` whose only timing or slot option is `--deadline <s>`.
An assigned correctness command on `@@HOST@@` runs from your worktree as
`fleet-worker.sh execution slot --cpu --wait @@SLOT_WAIT@@ --wait-window --own-checkout "@@WT@@" -- <command>` (use `--gpu` for a GPU batch).
A command already wrapped as `execution leg` runs as written: the leg selects slot or hold from
its record's kind. Follow the assignment's form; `execution hold --request` refuses correctness.

### Multi-command legs with `--file`

For several commands, put them in a local script under your scratch directory, starting with
`set -eu`. With `"clone"` and `"checkout"` set, include these fields in the request:

```json
{"leg_options":["--file","<absolute local script path>"],
 "runner":["env","<backend-variable>=<backend>","/bin/bash","{file}"]}
```

This example assumes the project supplies an environment pin (`pin-env`).
Replace `<backend-variable>` and `<backend>` with that pin from the project part (and quote
paths as needed). The pin must be a leading argv word after `env`; putting it inside a `sh -c`
or `bash -ec` string hides it from the guard. `--file` ships the local file to the execution box;
each runner word exactly equal to `{file}` becomes the shipped copy's absolute path. A word
merely containing `{file}` is not replaced. `--file` and the `{file}` word must occur together.
The copy lives outside the worktree and is removed when the leg ends. For a measurement with a
deadline, append `"--deadline","<seconds>"` to the array. Wait for assignment before running it.

### A correctness run placed by need

Where the project part names a need (a run class such as `cc-full`) for a long correctness run,
ask for the need rather than a box: give `"needs":"<need>"` with a `runner`, leave out
`execution_host`, `clone` and `checkout`, and name the request `@@WAVE@@-@@T@@-<need>-<k>`.
Assignment places it on a box the wave allows for that need that has a free slot: the one expected
to finish first by recorded times of that exact command, else the project's order decides. Giving `execution_host`, `clone` and `checkout` as well asks your box first; the
run moves when that box has no free slot, or when a leg that can run nowhere else waits there. A measurement always names its box. A placed run is
assigned under its own id, `<your id>.on-<box>`, with a `placed:` line naming the box: use that
assigned id in `EXECUTION_RESULT` and `EXECUTION_REBIND`. A project may refuse a form of run that
could not count for a merge; for a run that is no merge evidence, add `"merge_evidence":false`.

You will be resumed with one of:

- `EXECUTION_ASSIGNED <request_id>` with the exact command and revision: run only that, at that
  revision (after a rebase, first repeat the merged-tree check above on the new head, then end your
  turn with `EXECUTION_REBIND <id> <new pushed sha>`).
  Every assigned command needs its own run record: use the *Blocking rule*'s `bg-run.sh` recipe
  (`new` / `start` or `spawn` / `wait`, as it says), wrapping the entire assigned command, including
  its slot, hold or leg wrapper; its `log` retains a direct shell leg's transcript. A bg-run
  conclusion also reads the last runner sentinel in that log: a harness with intentionally red
  nested tests needs its own final `harness: exit: <status>` line as well as its returned status.
  The coordinator must include that in the assigned harness; wrapping alone does not override
  nested failure sentinels. An assigned plain harness or benchmark runs as `fleet-worker.sh
  execution hold --record <new dir> -- <command>` inside its slot (a measurement: its hold's own
  `--record`); name that directory as `run` when the hold ran (else the bg-run one), whose verdict
  is the command's own, never a sentinel.
  Alternatively, when the assigned command itself is the project's test runner, name the record
  returned by `tools/test-run.sh paths run last`. `run` below is that record's absolute directory,
  never the `runs/` parent, a plain log directory or a nested run with a different verdict.
  As soon as it ends, before any other work, end your turn with one line for each result:
  `EXECUTION_RESULT {"request_id":"<id>","run":"<run dir>","exit":<n>,"observed_sha":"<40-hex sha that ran>"}`.
  If a review or confirm request is already due then, a CLI worker may send it in the same message,
  below the results, as its last line.
  For an `EXECUTION LEG UNREACHABLE` or `UNRESOLVED` leg (exit 4), give the `observed_sha=` its log printed, or
  `null` when it printed none.
  An unreported finished run holds the box's reservation and blocks a sibling.
- `EXECUTION_QUEUED <request_id>...`, below assignments: no slot or window is free for those yet. Run what was
  assigned and report it. Once that is answered, send the queued blocks again, unchanged.
- `EXECUTION_REFUSED <reason>` (sometimes with an offer of another box): keep implementing, or send
  a new request built for the offered box.
- `EXECUTION_PENDING <request_id> <...>`: answer with the one line `PENDING <request_id>` and end
  your turn, starting nothing.
- `EXECUTION_DEFERRED <request_id> <reason>`: hand back early: commit and push what has passed its
  tests, stop a review watch or merge wait you left running (`bg-run.sh stop <dir>` for a spawned
  record; interrupt the running task for a foreground `bg-run.sh start` record), and end with a status
  block: head SHA, PR, the pending request verbatim, what its result decides, and the step after
  it. You will not be resumed after that.

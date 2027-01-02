# Coordinator kit

`fleet-worker.sh wave` is the per-wave tooling every coordinator used to rewrite under
`$ISSUE_WAVE_STATE/<wave>/` (ludics#1047). It has these verbs:

- a brief renderer;
- a worker's launch prep;
- a CLI worker's launch;
- a restartable integration-loop driver;
- a heartbeat;
- the review checkpoint;
- the handoff driver;
- the decision record;
- a project's default workers for a wave file;
- the read-only A/B comparison reading;
- the `paired+critique` close-out critique audit.

With the kit, the wave directory holds data only: no script is copied forward from the last
wave. The contracts are the module headers in `lib/ludics/fleetworker/`: `wave.py` for the wave
file and the heartbeat, `wavebrief.py`, `waveprep.py`, `wavelaunch.py`, `waveloop.py`,
`wavereview.py`, `wavedrive.py`, `wavedecide.py`, `wavedefaults.py`, `waveab.py`, `waveabpairs.py`,
`waveabjudge.py` and `wavecritiques.py`. This page covers what a coordinator puts in the wave directory and when it calls each verb.

## The wave directory

```
<wave>/wave.json              the wave's facts, the only place a project's facts enter the kit
<wave>/tasks/<task>.md        each task's section
<wave>/legs.md, leg.md        the GPU-home-box legs section; leg.md is rendered once per leg into @@LEGLINES@@
<wave>/tail.md                optional, last: e.g. "where the task section differs, it wins"
<wave>/common/<part>          optional: overrides one shipped common section (who.md, landing.md, ...)
<wave>/common.md              optional: the common sections whole, in place of every shipped one
<wave>/planning-<mode>.md, plan-gate.md   optional: overrides a shipped planning section (paired, paired+critique)
<wave>/project.md             optional: overrides the project part the wave file's project_part names
<wave>/queue.json             optional: the launches left to the handoff driver (step 9)
<wave>/review/<part>          optional: overrides a shipped review part; review/project.md overrides the
                              project's own review part (the wave file's review.project_part)
```

## The shipped brief template

A wave copies no brief text forward. The repository ships the reference template in
`issue-wave/templates/`, one section to a part, and a rule every transport follows is in one file:

- `shared/`: where the worker works, its startup check, the task, requests, landing through
  ship-pr, the review checkpoint (only for a wave file that names a `review`), the steps after
  the merge, the planning additions, `planning-paired.md` and
  `planning-paired+critique.md` ([paired-planning.md](paired-planning.md)), and `plan-gate.md`;
- `native-claude/`, `native-codex/`, `native-gemini/`, `cli-claude/`, `cli-codex/` and `cli-gemini/`:
  what differs by the worker's kind. That is who it is, how it runs tests, how it holds a long run, and how it
  keeps its context lean.

`wave prep` puts the common sections in a fixed order and takes each from the wave directory's
`common/<part>` when it has one, else from the worker's own kind, else from `shared/`
(waveprep.py's header, *THE COMMON PARTS*). A wave directory's `common.md` replaces all of them.
Native Codex uses managed foreground command sessions and messages its coordinator mid-turn. The shipped planning parts are not for it: under a Codex coordinator, pairing a Codex worker needs
the user's tier-3 confirmation (issue-wave SKILL.md's pairing rule,
[*Planning mode, per issue*](../SKILL.md#planning-mode-per-issue)); an approved paired wave
supplies its own planning parts.

The template holds no project fact. It takes them from three places:

- **Built-in values.** `REPO`, `ISSUE_REPO`, `CHECKOUT`, `HOST` and the task's own values come from
  the wave file and the task.
- **Two `vars`.** `COORDINATOR` is the coordinator's session id. `MAIN` is the main branch.
- **The project part.** `@@PROJECT@@` is the project's own section: its conventions, its test
  commands and traps, its formatter gate, its pre-merge coverage. The wave file's `project_part`
  names it, a path in the project's checkout read at the task's base. That way the project keeps
  its section in its own repository and reviews it there. A wave directory's `project.md`
  overrides it for one wave.

Write repository links in a project part, and in a task part, as absolute URLs (`https://github.com/<owner>/<repo>/blob/<ref>/<path>`).
The rendered brief lives in the wave directory, outside the checkout, so a relative link
resolves against nothing. wave-20261127-ocannl's p1g4 (lukstafi/ocannl-staging#2445) first
shipped one in `.github/wave-brief.md`.

This repository's own project part is `.github/wave-brief.md`.

The template is where a worker's rules live; issue-wave SKILL.md's *The brief* says what the
coordinator still writes into a task part and points here for the rest. A PR that changes a
worker's rule changes the template in the same diff. `scripts/check-prompts.sh` reads the
template (checkprompts/brieftemplate.py). It checks that every placeholder in it is one prep gives,
that every path and heading it names exists, and that no step a PR retired is still in it.

Prep writes these:

```
briefs/brief-<task>.md   the rendered brief
reserve/<task>*.json     the standing reservation payloads
reserve/<task>-base.json `execution assign`'s base
scratch/<task>/runs/     the worker's run parent
prep/<task>.json         prep's manifest
```

The loop driver writes `logs/loop-<name>.{json,log,lock}`. A review writes
`reviews/<pr>-<kind>-<sha12>.*`: the prompt, the reviewer's raw answer, the review as posted, the
message for the worker, and the record a re-run reads.

`wave.json` is a fail-closed allowlist (wave.py's header lists every key). A minimal ludics wave
on the shipped template:

```json
{"wave": "wave-20261111-ludics", "repository": "lukstafi/ludics", "checkout": "/Users/lukstafi/ludics",
 "worker_prefix": "w1111", "agent_host": "mac-studio", "transport": "subagent", "kind": "claude",
 "standing_purpose": "standing iteration: targeted ludics suites and lint for @@T@@, slot-wrapped (--cpu)",
 "project_part": ".github/wave-brief.md", "vars": {"COORDINATOR": "local_...", "MAIN": "main"}}
```

A native Claude wave with one GPU home box and three backend loops looks like this:

```json
{"wave": "wave-20261110-ocannl", "repository": "lukstafi/ocannl-staging", "issue_repository": "ahrefs/ocannl",
 "checkout": "/Users/lukstafi/ocannl-staging", "worker_prefix": "w1110", "agent_host": "mac-studio",
 "transport": "subagent", "kind": "claude",
 "standing_purpose": "standing iteration: targeted aliases for @@T@@, slot-wrapped",
 "vars": {"COORDINATOR": "local_...", "MAIN": "master"},
 "legs": {"rog-nv-linux": {"checkout": "/home/lukstafi/ocannl-staging", "suffix": "rog",
                           "purpose": "standing GPU home box for @@T@@ via execution leg", "vars": {"BACKEND": "cuda"}}},
 "loops": {"cuda-rog": {"box": "rog-nv-linux", "purpose": "GPU integration loop, cuda: @runtest @train at master tip",
                        "checkout": "/home/lukstafi/ocannl-staging-worktrees/integ", "tip": "master",
                        "command": ["env", "OCANNL_BACKEND=cuda", "tools/test-run.sh", "run", "--test-cap", "0", "build", "@runtest", "@train"]},
           "metal-studio": {"box": "mac-studio", "purpose": "GPU integration loop, metal: @runtest @train at master tip",
                            "checkout": "/Users/lukstafi/ocannl-staging-worktrees/integ", "tip": "master",
                            "command": ["env", "OCANNL_BACKEND=metal", "tools/test-run.sh", "run", "--test-cap", "0", "build", "@runtest", "@train"]},
           "multidev-minix": {"box": "minix-amd-linux", "purpose": "GPU integration loop, multidev_cc: @runtest @train at master tip",
                              "checkout": "/home/lukstafi/ocannl-staging-worktrees/integ", "tip": "master", "cpu": true, "overdue_after": 6,
                              "command": ["env", "OCANNL_BACKEND=multidev_cc", "tools/test-run.sh", "run", "--test-cap", "0", "build", "@runtest", "@train"]}}}
```

## Worker defaults

`fleet-worker.sh wave defaults --project <core>` prints, as JSON on stdout, the part of a wave file
that the project's waves take when the user leaves the workers open, and on stderr whether the
project has a lineup of its own (`wavedefaults.py`). It reads
[`worker-defaults.json`](../worker-defaults.json): a lineup per core project (the name in the wave
id), in the wave file's own keys and grammar, and `default` for the rest. A lineup is whole, with
nothing inherited, and names no transport: the verb fills in `cli`, and a native worker is the
coordinator's call, a profile with `"transport": "subagent"` in its own wave file. One wave's choice
goes in that wave's file.

The file is a copy of one of the variants in `worker-defaults/`, named by the families that
write the code: `gpt-claude`, `gemini-claude`, `claude`, `gpt` and `gemini`. Only the cross-coordinator
switches it, by direct commit: `cp issue-wave/worker-defaults/gpt-claude.json issue-wave/worker-defaults.json`. A
standing preference for one project goes in the variant, then in the copy: a unit test
refuses a copy that is no variant.

## Owed runs placed by need

`--wave` places correctness runs by need on free `places` boxes: earliest finish, else
`.github/fleet-placement`, else roster (assign.py, THE PLACEMENT).
Give the clone unless `hosts`, `legs` or `checkout` supplies it:

```json
"places": {"minix-amd-linux": {"needs": ["cc-full"]}, "macbook-pro": {"needs": ["cc-full"], "checkout": "/Users/lukstafi/ocannl-staging"}}
```

`box-rules.json` beside it limits or closes boxes (placement.py, THE BOX RULES):

```json
{"limits":{"minix-amd-linux":{"cc-full":1}},"closed":{"macbook-pro":{"*":"why"}}}
```

## A mixed wave

A wave file's `transport`, `kind` and `agent_host` describe its default worker. A wave that also
runs another kind of worker names each kind as a profile, and each other box a CLI worker lives on
as a host:

```json
"profiles": {"sol": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high"},
             "neon": {"transport": "cli", "kind": "gemini", "model": "gemini-4-neon-high"}},
"hosts": {"rog-nv-linux": {"checkout": "/home/lukstafi/ocannl-staging", "scratch": "/home/lukstafi/wave-scratch"}}
```

A profile may also carry an optional `"critic": {"model": "...", "effort": "..."}` override for
`paired+critique` tasks prepared under that profile (preceding `planning.by_kind` and
`planning.critic`, while explicit `peer-plan.sh critique --model` flags still win). `wave prep`
records the chosen profile name in `prep/<task>.json`, `peer-plan.sh --wave-file` resolves it
automatically, and `preflight --planner --mode paired+critique` probes each distinct configured
profile critic.

The optional `split` key names two of the profiles as the arms of an A/B, and `wave prep` then
notes a worker that is off its issue's arm: [ab-testing.md](ab-testing.md#the-split).

`wave prep <wave.json> <task> --base <sha> --profile sol [--host rog-nv-linux]` prepares such a
task. For a CLI task it makes nothing on the box and reserves nothing: `fleet-worker.sh launch`
makes a CLI worker's worktree and takes its standing reservation in one fenced step. `wave launch
<wave.json> <task>` runs that launch from what prep recorded, then reserves the task's legs and
sets its row. A Codex CLI worker's brief is the shipped one (`cli-codex/` with `shared/`), and so are
a Claude one's (`cli-claude/`; `{"transport": "cli", "kind": "claude", "model": "opus", "effort": "high"}` is
the whole profile) and a Gemini one's (`cli-gemini/`; the agy slug carries the effort, so the profile names none). A
Gemini worker's box needs agy signed
in for SSH sessions, whose token agy keeps apart from the desktop's: `ssh -t <box> agy` once;
`preflight <box> --gemini` probes a headless turn in a tmux session there and reports the SSH token
file's remaining lifetime (or `lifetime unknown`).

## Antigravity (no-Claude) wave files

Under an Antigravity (Neon) coordinator running without Claude agents, the reviewer and
paired-planning models go in `wave.json` (`review` and `planning`), so `wave review`, `wave drive`,
`peer-plan.sh --wave-file` and `preflight --planner` select every model automatically with no
`--model` overrides. Start from the project's lineup (*Worker defaults*) and replace every Claude
model in it, keeping the reviewer and the planner of another family than the worker: a Gemini
worker takes a Codex reviewer and planner, a Codex worker Gemini ones. A wave that runs both says
so by worker kind (`review.by_kind`, `planning.by_kind`):

```json
{
  "transport": "subagent",
  "kind": "gemini",
  "profiles": {
    "light": {"transport": "cli", "kind": "gemini", "model": "gemini-4-neon-high"},
    "strong": {"transport": "cli", "kind": "codex", "model": "gpt-6.3-astra", "effort": "high",
               "critic": {"model": "gpt-6.2-sol", "effort": "high"}}
  },
  "review": {"by_kind": {
    "codex": {"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"},
    "gemini": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "label": "GPT-6.3 Astra"}}},
  "planning": {"by_kind": {
    "codex": {"planner": {"model": "gemini-4-neon-high"}, "critic": {"model": "gpt-6.3-astra", "effort": "high"}},
    "gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"}, "critic": {"model": "gpt-6.3-astra", "effort": "high"}}}},
  "vars": {"COORDINATOR": "<ANTIGRAVITY_CONVERSATION_ID>", "MAIN": "master"}
}
```

A project that ships its own review part names it in `review`
(`"project_part": ".github/review-checkpoint.md"`). A Neon-only wave, the user's explicit choice,
is the same file without its `strong` profile and the `codex` entries of both
`by_kind` maps, which `preflight --planner` would otherwise probe: the `gemini` entries are then
the wave's one reviewer, planner and critic.

## Templates

A placeholder is `@@NAME@@`, where NAME is `[A-Z][A-Z0-9_]*`. Any other `@@` is text.

Prep gives every part a fixed set of built-in values (the list is in waveprep.py's header), plus
the wave file's `vars`. `leg.md` also gets the leg's own values.

A post-wave task (`--source <N>`) gets `SOURCE` and no `ISSUE`, so a template that says
`Closes @@ISSUE@@` refuses to render for it; the shipped planning parts name no `ISSUE`, so it can
pair. An issue split into tasks (one per stage, chained by `after`) gives each a `stage` (waveprep.py's
THE STAGE): worker, branch and plan directory `<prefix>-<N>-<s>`.

The template is also where a task can be given a sanctioned in-tree probe spot, with the
project's marker line (native-workers.md, *Scratch files*). The project supplies that line; the
kit invents none.

## When to call each verb

A queued CLI task needs only its part, its `queue.json` entry and a running driver (step 9): the
driver reads the launch gate, preps, launches and answers it. Steps 2, 4 and 8 are its calls, and
it launches through `wave launch` where step 3 would spawn. The steps below
are otherwise yours: for a native task, for a CLI task you launch yourself, and for any turn the
driver hands you as an attention line.

1. **Once per box per wave,** before the first prep, run the provider preflight: `fleet-worker.sh
   preflight <box> --native-claude|--native-codex|--native-gemini` for a native worker's box, and
   `preflight <box> --codex` or `--gemini` as the early check of a CLI host. `launch` runs the
   box's preflight itself on every CLI launch, so the early check only finds a refusal before a
   launch meets it.

   From the coordinator's session on the wave's agent host, also run
   `fleet-worker.sh preflight <box> --planner <wave.json>` before starting a wave with a review
   checkpoint or paired planning. It probes every configured reviewer (including `review.by_kind`
   and `codex` reviewers). Add `--mode paired` or `--mode paired+critique` to probe the peer
   planners and critics as well: when `wave.json` carries a `planning` section, those configured
   models are probed automatically without `--model` or `--critic-model` flags (explicit flags still
   override). Each turn is bounded by `FLEET_PROBE_TIMEOUT` (120 seconds by default). An absent CLI
   is reported as skipped and gives no readiness evidence. On a refusal, apply the reported repair
   and repeat the command in the same session before proceeding. The check records no readiness for
   later launches.

2. **Per task:**

   ```
   fleet-worker.sh wave prep <wave.json> <task> --base <sha> --tier <tier> [--profile <name>] [--mode ...] [--plan-gate] [--legs ...]
   ```

   `--profile` is the tier's (SKILL.md, *Launch*).

   `--tier` is the plan's difficulty tier for the task (`D1`, `D1/D2`, `D2`, `D2/D3` or `D3`),
   written to the row as `tier=` so model comparisons read it there and not from the task part.
   It runs every check before it writes anything: the lease and the halt, rival PRs, an existing
   worktree or branch, registry ids, the board row, and the brief render. Then it makes the
   worktree, the standing reservations, the brief, `base.json` and the pending row.

   When a write fails, the `WAVE PREP MADE` lines say what was made. What to keep is your call.
   A second prep of the same task refuses on the manifest.

   Under a halt it admits only the triage owner's, `--triage "<reason>" [--triage-boxes <box,...>]`
   (executions.md, *Adoption and halt*).

   CLI tasks (*A mixed wave*) start with `fleet-worker.sh wave launch <wave.json> <task>...`
   in place of step 3's spawn: one gate read for tasks prepared on one base.

   A CLI task prepared and not launched before the main branch moved, or whose prep failed part
   way, is taken back with `fleet-worker.sh wave unprep <wave.json> <task>`, then prepared again
   under its own id. It removes the row, the files and the manifest the prep recorded, and keeps
   the manifest as `prep/<task>.unprepared-<stamp>.json`. It refuses a native task, a launch on
   record, and a launch that may have started (waveunprep.py's header lists each). The driver
   does this itself for a stale task in its queue.
3. **Right before each spawn,** run `fleet-worker.sh gate --wait <seconds>`. Re-check for a
   rival PR by topic first: prep's check covers only the number and the branch. Then spawn the
   worker and record it with `fleet-worker.sh board spawned <wave> <task> --agent <id>
   --transport subagent [--model <m>] [--launch-id <id>]`. Supply the model when the runtime's
   choice differs from the prepared row, and pass a stable `--launch-id` per launch attempt —
   `<wave>-<task-slug>-<n>` (for example `w1123-t1294-1`, replacing characters outside
   `[A-Za-z0-9._-]` in task names such as `ll#1`, with `<n>` chosen before spawning and reused on
   every retry of that attempt) — so a lost acknowledgement can be retried safely. The board stamps
   `launched_at` on the first spawn, as it does for `wave launch`.
4. **Each worker's EXECUTION_REQUEST** is answered with one call, a CLI worker's in the
   [CLI form](executions.md#cli-reservation-handoff):

   ```
   fleet-worker.sh execution assign <wave>/reserve/<task>-base.json <saved final message> --wake --wave <wave>/wave.json
   ```

   A request wave drive hands over: its attention line names the file.

5. **Each loop:**

   ```
   fleet-worker.sh wave loop <wave.json> <name>
   ```

   A Claude coordinator runs it with Bash `run_in_background`, so its exit wakes you. A native
   Codex coordinator runs it in a managed foreground session (native-codex.md).

   The driver ends in one of three ways:
   - `LOOP RED`: take [integration-loop.md](integration-loop.md#on-a-red-at-the-tip)'s *On a red
     at the tip*, then restart the driver with
     `--resume-after <id>` to judge the current tip at once, even at the red SHA. For the targeted
     batch use `wave loop <wave.json> <name> --rerun <red id> -- <narrowed command>` and then
     `execution tip-run --wait <id>`; the verb derives the red SHA and a separate rerun prefix,
     using the configured loop's placement with no integration verdict. It requires a concluded
     fail/timeout record of that loop; the caller still judges the narrowed command and triage
     before restarting. A GPU loop's narrowed command must still pin its backend, and its pass
     is recorded `"full_loop": false`, never that backend's last green. Unknown or unfinished
     records must be reconciled first.
   - `LOOP UNKNOWN`: reconcile the record it names.
   - A stop file (`loops.stop`, or `loop-<name>.stop`) ends it with its run left running. The
     next driver resumes that run rather than starting another.
6. **The heartbeat:**

   ```
   fleet-worker.sh wave heartbeat <wave.json> --until-attention
   ```

   Run it with `run_in_background` and re-arm it after each wake. With `--until-attention`, it keeps
   ticking silently and exits only on the closed list
   in `wave.py`'s header (*UNTIL-ATTENTION MODE*)
   - a new attention line, a loop reaching `RED` or `UNKNOWN` or its driver stopping, a halt
   appearing or changing, a board row reaching a done state (not a native or app
   worker's), a PR newly due for convergence, a native worker quiet for `--worker-quiet`
   (30 min; one awaiting you too), or the handoff driver stopping - or after `--max-quiet` (default 4 h) of unchanged ticks. Each exit
   prints `HEARTBEAT wake <wave>: <causes>` first, then the full read (`prs` whole, `halted`, each
   loop's last line, the driver's lines, and its time last). Plain `fleet-worker.sh wave heartbeat
   <wave.json>` stays one tick: a tick that reads as the last full read (the board's rows, the PR
   lines but for the head's age and a merge build's elapsed time, `halted`, the loops, the driver,
   and no new attention line) prints one `HEARTBEAT <wave> <time> unchanged since <time> ...` line
   instead, naming the file that holds that read (`wave.py`'s header, *THE NO-CHANGE LINE*); a
   changed tick names up to five changed board rows with state transitions (or added/removed/fields
   changed), then counts the rest. Its default sleep is 20 minutes (`wave.py`'s header, *THE
   SLEEP*): when every remaining worker is either native (its hand-off returns to you on its own) or
   served by the driver, and every native task still to launch is in `queue.json` (its cue is an
   attention line), every wake that matters ends the sleep early. When a wake that matters sits
   outside `--until-attention`'s closed list — such as a CLI worker you answer yourself with no
   driver, or a native task you launch on a merge without queueing it unless you wait on its
   prerequisite's hand-back — run plain `fleet-worker.sh wave heartbeat <wave.json>
   --sleep 600` (single ticks, without `--until-attention`) instead.

7. **For a paired worker's plan** (a queued CLI task's is `wave drive`'s:
   [paired-planning.md](paired-planning.md#coordinator)), start the peer planner with `peer-plan.sh start <plan dir>
   --wave-file <wave.json> --task <task> --issue <owner/repo>#<n> --checkout <co> --base <sha>` (it
   picks `wave.json`'s `planning` models). Save the worker's plan with `peer-plan.sh save-plan <plan dir> --from-transcript
   <file>` (native Claude) or `--from-file <file>` (native Antigravity / CLI), and add
   `--reconciled` for a `paired+critique` worker's second `PLAN_READY`, the plan the critique reads
   ([paired-planning.md](paired-planning.md)).
8. **The review checkpoint.** A wave whose file names a reviewer (one default reviewer, or
   cross-family `by_kind` entries by worker kind) has a second model read each worker's PR:

   ```json
   "review": {"kind": "claude", "model": "opus", "effort": "high", "label": "Claude Opus 5.6",
              "project_part": ".github/review-checkpoint.md"}
   ```

   `project_part` is optional: it names a project's own review part in its checkout (OCANNL has
   `.github/review-checkpoint.md`; this repository has none); without it the shipped parts review
   alone.

   `label` signs the posts, unless a `claude` run reports its model id, which then signs.
   `"effort"` defaults to `"high"`. `"kind": "codex"` runs `codex exec -s read-only`, with no
   network: `wave review` snapshots its GitHub reads (`wavereview.py`'s header).

   `"kind": "gemini"` runs Antigravity's `agy` instead, the model an agy slug that carries its
   effort (`agy models` lists them): `{"kind": "gemini", "model": "gemini-4-neon-high", "label":
   "Gemini 4 Neon"}`. agy's permission rules cannot hold a reviewer to reading, so it runs with
   every tool approved in a disposable clone of the checkout at the head, with no remote, removed
   after the review: nothing it writes reaches the checkout, and the shipped `clone.md` part
   forbids posting, pushing and running suites. It reads the tree and GitHub itself, as a `claude`
   reviewer does. The box running `wave review` needs `agy` installed and signed in for the
   session it runs in (over SSH, agy keeps its own token file: sign in once with `ssh -t <box>
   agy`).

   A worker's request for its review, or for the confirm before it merges, is answered with one
   call, run in the background since a review takes minutes:

   ```
   fleet-worker.sh wave review <wave.json> <task> <pr> <head sha> --kind at-open|confirm [--acceptance measurement]
   ```

   It runs the read-only reviewer headless, posts on the PR and prints the verdict, decision and
   worker message path. Send that file unchanged. Read an unreadable verdict yourself
   (`decision=unreadable` blocks). After a blocking confirm, new findings in confirm-requested
   machinery face ship-pr's after-round-six criteria. With `--acceptance
   measurement` (prep's or this call's), `wave review` appends
   `issue-wave/templates/review/measurement.md`, posts a head-bound measurement checkpoint carrying
   the full 40-hex head SHA, and invokes the peer reviewer on `confirm` whenever the head advanced
   past a non-blocking `at-open` (instead of short-circuiting); `pr-review.sh merge` holds the
   merge until the exact head is cleared or `--over-checkpoint <reason>` is passed (ludics#1412).
   The verdict's grammar, the decisions
   and what a re-run recovers are `wavereview.py`'s header. Under the driver (step 9) this call
   is the driver's for a CLI worker, and yours for a native one. The same call run twice replays its
   record and buys no second review, so when a worker asks for a confirm again at the same head
   (it rebutted and pushed nothing), add `--again`. `--dry-run` posts nothing, for trying a
   reviewer or a project part on a PR that already merged.
9. **The handoff driver.** A CLI worker ends its turn for every handoff, and most of those turns
   need no judgment. Start one driver per wave, in the background, as soon as it has something to
   serve: with a `queue.json` that is before any worker exists, since the driver launches what is
   queued; without one, once the first CLI worker is launched. It serves CLI workers, Claude, Codex
   and Gemini (a Claude worker's turns are counted by `status`'s `results=`); a native worker's turns are
   yours to answer with the same verbs. Once it serves a worker, stop answering that worker's turns
   by hand: a hand answer and the driver's would be two answers to one turn.

   ```
   fleet-worker.sh wave drive <wave.json>
   ```

   It reads each such worker's returned turn by its final message's marker and answers it:
   a `WINDOWS_WITNESS_REQUEST` goes straight to coordinator attention, for `execution
   windows-witness` (see
   [executions.md, *Coordinator recipe for a worker's Windows witness*](executions.md#coordinator-recipe-for-a-workers-windows-witness)), an
   `EXECUTION_REQUEST` is assigned and the worker resumed, an `EXECUTION_RESULT` concluded, a
   `REVIEW_REQUEST` or `CONFIRM_REQUEST` reviewed (step 8) while it serves the other workers, and
   a `HANDBACK` saved under `handbacks/` and its task closed with `board close`. Without a PR, exact
   `RUN /absolute/path` lines select `board close --no-pr --run` (one flag per line); without either
   a PR or a run line the hand-back stays attention. `log --last-result` reads only the turn's last
   completed message.
   Each turn is answered once: the ledger is `logs/drive.jsonl`. Anything a marker does not answer becomes an
   attention line and is yours: design questions, plans, vanished workers, reviews with no
   verdict, merges without posted clearance for their head. An assignment that
   needs a change or reconciliation goes to attention on the first try, as does a partial one,
   unless full boxes alone kept the rest back (the worker sends those again). Other retryable
   refusals go after six tries. Relay the cure the diagnostics name.
   The heartbeat returns early on new attention. Answer by hand, deferred replies through the
   driver. A box rule or merge hold you lift reaches a live worker only in a message: a `note` in
   its `reserve/<task>-base.json` is on every assignment until removed.
   Passing results protect inputs until owner PR merge (`--after-task`), closure or hand-back
   without a PR (signal `--when-ready` for either). Execution conclusion alone cannot release them.
   Before clearing a merge with `--over-measurement`, trial-compile the measured head with every open
   sibling PR's fetched head: `pr-review.sh --repo <repository> merge-build --recheck-only --base
   <sibling head> --head <measured head>`. Clear only when each exits 0 (1 is a clash).

   ```
   fleet-worker.sh wave deliver <wave.json> <task> --turn <n> [--session <sid>] --message <file> \
       --after-execution <request_id> [--for-request <request_id>[=<sha>]]
   ```

   (`--after-task <task>`, `--when-no-measurement <box>`, and `--when-ready` are the other supported
   conditions; `--list`, `--ready <id>`, and `--cancel <id>` inspect, signal, and cancel queued
   deliveries; `--session` takes the `session=` the attention line names.) The driver re-checks the worker's turn, session, `resumes`/`results`, `drive.jsonl`,
   and `--for-request` bindings before sending through a guarded `unstick`, and supersedes the
   queued delivery with `DRIVE ATTENTION` if a later driver message such as `EXECUTION_REBIND` or a
   registry rebind changed the worker's state (`wavedeliver.py`'s header states the closed
   conditions, supersession rules, and recovery boundary). Before running a coordinator-initiated
   `execution rebind` for a request that may have a queued delivery, cancel that delivery first
   (`wave deliver <wave.json> --cancel <id>`), rebind, then queue the updated message.
   `wave turn <wave.json> <task>`
   answers one worker's turn, once, when no driver runs. The driver does not end when its queue is
   empty and every row is done: once the last hand-back is in and every attention line answered,
   `touch <wave dir>/drive.stop` ends it at its next tick.
   The markers, the answers and what is deliberately left to you are `wavedrive.py`'s header.

   When the Windows witness recipe calls for relaying a result, resume the worker by hand.
   Start the message with `WINDOWS_WITNESS_RESULT <request_id>` on its own line, then give the
   verdict and transcript. The first line identifies the reply for the board's routine tally.

   The driver also launches what you queue. Write each CLI task's part (`tasks/<task>.md`) and
   list the tasks in `queue.json`, in the order you want them started:

   ```json
   {"capacity": {"mac-studio": 4, "macbook-pro": 4, "rog-nv-linux": 2},
    "tasks": [{"task": "t2130", "profile": "sol", "tier": "D1"},
              {"task": "t2136", "profile": "sol", "after": ["t2130"]},
              {"task": "t2151", "profile": "sol", "host": "rog-nv-linux", "legs": ["minix-amd-linux"]},
              {"task": "t2140", "after": ["t2136"]}]}
   ```

   Each tick it starts every due task: its `after` tasks merged, a box with a free place, launches
   not halted, the launch gate open. A task names a box (`host`, or `hosts` for several) only
   where it needs one; any other goes to the box with the most free places, its `capacity` less
   the wave's CLI workers there, so size it to the workers the box's slots carry. A box
   whose tokens refuse CPU batches (default: `elite-nv-wsl`) takes no more such tasks than its
   ordinary CPU slots; one not answering is passed over and told. It reads the gate before preparing
   anything, with `gate --no-wait`, which holds no base observer; no verdict leaves the tasks for a later tick. Under a
   red base they wait unprepared (told once). Each is prepared at the main branch's tip as fetched then, so
   a dependent starts from its prerequisite's merge. A prep that
   refuses (a rival PR) is an attention line and that task is yours; a launch its own gates
   refuse (a preflight) is told once and tried again every five minutes. A task you prepared
   yourself on another host than its queue entry allows is an attention line and yours. A launch
   that ended in doubt (a NOTE, an unknown outcome, a driver stopped inside it) is an attention
   line too, and keeps its host's slot until you set its row `launched` or close it. An entry's
   `tier` is passed to prep as `--tier` (a native entry's cue names it for your own prep); give
   every entry one. Optional `"inputs": ["src/", "bench/*.py"]` adds paths to every measurement
   assigned for the task (manual prep takes repeated `--input <pattern>`). `"evidence": ["<name>"]` (`--evidence`)
   names a run owed at its merge, such as a comparison ending after the review (waveprep.py's THE
   EVIDENCE). Resolve any mismatch with pending prep before launch. Optional `"acceptance": "measurement"` marks a measurement-accepted task
   (passed as `--acceptance measurement`: it needs a configured reviewer for the worker kind, as evidence does, and hand-back flags a merge
   lacking head-bound measurement clearance). Under a halt the others wait, and an entry carrying `"triage": "<reason>"`
   is cued once as its triage owner, for you to prepare and launch (wavedrive.py's A TRIAGE ENTRY). You may add tasks to the file while the driver runs.
   Zero `capacity` drains a box. Workers run on. Tasks due only there wait, told once, until you raise it.
   A drained leg or triage box draws one warning per due task without holding it.
   Legs, triage boxes and launched tasks' hosts need no `capacity`. The driver keeps the
   `wave.json` it started with. When the file's `wave`, `repository`, `issue_repository`, `checkout`,
   `agent_host`, `vars.MAIN` or `hosts` boxes, or the profile a queued task names, no longer matches that copy, it prepares nothing
   for the task and writes one attention line naming each key with both values (one per edit). Revert the edit, or
   restart the driver to take it: `touch <wave dir>/drive.stop`, and once it has exited, remove
   that file and start `wave drive` again. A task's queued `after` tasks are above it in the file; an `after`
   task that is not queued is one you launch yourself (a native worker's).

   A native task is queued for its cue, not its launch: an entry under a native profile, or with
   no profile in a wave whose own workers are native (`t2140` above), taking only `task`,
   `profile`, `after`, `tier` and `acceptance`. The driver never prepares, launches or counts it. When it is due (its
   `after` tasks merged, launches not halted, the gate open), the driver writes one attention
   line, `<task> is due: launch it`, once: its ledger line `cued` keeps a restarted driver from
   repeating it. A cue takes no tick's launch. Launch the task yourself (steps 2 and 3); a CLI task
   `after` it waits on its row. A task whose `after`
   task ended without a merge is an attention line too, since it will never come due. The
   rival-PR check by topic stays yours, before you queue a task. When a task is otherwise due
   and waits only on `after` tasks with neither rows nor queue entries, you are told their names
   once per unchanged list per task (in memory, reset when none are missing); this is non-final,
   and it still starts when they merge.
10. **A design decision the wave takes** is surfaced with one call, whether it is a
    recommendation before launch, a call you make mid-wave, or the maintainer's answer you post
    for them:

    ```
    fleet-worker.sh wave decide <wave.json> <issue> --tier 2|mid-wave|3 --call '<the decision, one line>' \
      --body-file <the comment> --by '<your model>' [--task <task> | --issue-wide]
    ```

    It posts the comment, labels the issue `design-joint` and records the decision. For a
    maintainer answer, use `--tier 3` with the same `--call` and select `--task <task>` or
    `--issue-wide`. Omission reuses the sole target (issue-wide for a new call). Tier 3 prints
    the target under the maintainer heading. Its `ok` row replaces only that target's
    `unreviewed` row. At close-out, reconcile any ambiguous historical answers and add the rows
    from `fleet-worker.sh wave decisions <wave.json>` to the project's ledger in one commit.
    Record removal or scope narrowing here too (`--tier mid-wave --task <task>`, body headed
    `## Scope decision (<wave>, <task>)`). Checkpoints quote that decision as binding. A message alone
    does not reach them.
11. **Close-out worktrees.** Whenever `board close` verifies a task's PR merged (whether called by
    the driver or by you), it removes the row's `placements` through `farside-close <wave>
    --task <task>`, reading the project's `.github/fleet-regenerable` from `origin/<main>` and
    reporting any refusal as a `NOTE` without failing the close. At wave close-out, run
    `fleet-worker.sh farside-close <wave>` once to sweep any worktrees kept during the wave
    (open reservations, unlisted ignored files, unreachable boxes, or `--no-pr` rows).
12. **An A/B comparison across waves** is read with `fleet-worker.sh wave ab <wave.json>...`, one
    read-only verb (no lease, nothing written), and its blind code reading starts from
    `fleet-worker.sh wave ab-pairs`: [ab-testing.md](ab-testing.md#reading-the-result).
13. **A close-out critique audit** across `paired+critique` tasks runs with one verb (no lease;
    writes only its audit scratch directory and the running cross-wave ledger):

    ```
    fleet-worker.sh wave audit-critiques <wave.json> [--table <path>] [--dry-run] [--json]
    ```

    It gathers each merged `paired+critique` plan directory, posted reconciled-plan comment, and
    merged diff, selects a neutral-family judge per task, runs the shipped
    `issue-wave/templates/critique-audit/` prompt, appends scored critiques to the running
    cross-wave ledger, and freezes a 3-critique maintainer spot-check packet once every worker
    model reaches `>= 6` critiques (`wavecritiques.py`, [paired-planning.md](paired-planning.md#close-out)).
    Record the maintainer's agreement or disagreement with `--record-decision agree|disagree
    --reason '<why>'`.

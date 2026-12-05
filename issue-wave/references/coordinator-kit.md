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
- the read-only A/B comparison reading;
- the `paired+critique` close-out critique audit.

With the kit, the wave directory holds data only: no script is copied forward from the last
wave. The contracts are the module headers in `lib/ludics/fleetworker/`: `wave.py` for the wave
file and the heartbeat, `wavebrief.py`, `waveprep.py`, `wavelaunch.py`, `waveloop.py`,
`wavereview.py`, `wavedrive.py`, `wavedecide.py`, `waveab.py`, `waveabpairs.py` and
`wavecritiques.py`. This page covers what a coordinator puts in the wave directory and when it calls each verb.

## The wave directory

```
<wave>/wave.json              the wave's facts, the only place a project's facts enter the kit
<wave>/tasks/<task>.md        each task's section
<wave>/legs.md, leg.md        the GPU-home-box legs section; leg.md is rendered once per leg into @@LEGLINES@@
<wave>/tail.md                optional, last: e.g. "where the task section differs, it wins"
<wave>/common/<part>          optional: overrides one shipped common section (who.md, landing.md, ...)
<wave>/common.md              optional: the common sections whole, in place of every shipped one
<wave>/planning-<mode>.md     optional: overrides a shipped paired-planning section (paired, paired+critique)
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
  the merge, and the paired-planning additions, `planning-paired.md` and
  `planning-paired+critique.md` ([paired-planning.md](paired-planning.md));
- `native-claude/`, `native-codex/`, `native-gemini/`, `cli-codex/` and `cli-gemini/`: what differs
  by the worker's kind. That is who it is, how it runs tests, how it holds a long run, and how it
  keeps its context lean.

`wave prep` puts the common sections in a fixed order and takes each from the wave directory's
`common/<part>` when it has one, else from the worker's own kind, else from `shared/`
(waveprep.py's header, *THE COMMON PARTS*). A wave directory's `common.md` replaces all of them.
Nothing is shipped for a Claude CLI worker's own four parts, so such a wave writes them under
`common/`. Native Codex uses managed foreground command sessions and messages its coordinator
mid-turn. The shipped planning parts are not for it: under a Codex coordinator, pairing a Codex worker needs
the user's tier-3 confirmation (issue-wave SKILL.md's pairing rule, *Planning mode, per issue*
in its [Decision gate](../SKILL.md#decision-gate-before-launch-batched-fatigue-aware)); an approved paired wave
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

A native Claude wave with one GPU home box and one loop looks like this:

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
                        "command": ["env", "OCANNL_BACKEND=cuda", "tools/test-run.sh", "run", "--test-cap", "0", "build", "@runtest", "@train"]}}}
```

## A mixed wave

A wave file's `transport`, `kind` and `agent_host` describe its default worker. A wave that also
runs another kind of worker names each kind as a profile, and each other box a CLI worker lives on
as a host:

```json
"split": "issue-number",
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

The optional `split` key enables a prep NOTE when a worker's profile kind differs from the arm's
kind. Odd issue numbers use Sol (`codex`), even numbers use Neon (`gemini`), and a post-wave task
uses its source issue number. For an approved exception, pass `--reassignment-reason <reason>`
to prep or give the CLI entry in `queue.json` a `reassignment_reason`. A nonblank single line of
printable text marks the row as `reassignment_reason=<reason>` and suppresses the NOTE. The field
also appears in `status --json`. The driver carries the approval from the prep manifest across
stale re-prep and restart when the issue or source, effective profile and host match and any
queue reason agrees. Legacy preps need the reason explicitly in the queue. If the driver reports
a conflict, reconcile the inputs, use `wave unprep` if the task is still prepared, then prep at
the current base with the approved reason and launch by hand.

`wave prep <wave.json> <task> --base <sha> --profile sol [--host rog-nv-linux]` prepares such a
task. For a CLI task it makes nothing on the box and reserves nothing: `fleet-worker.sh launch`
makes a CLI worker's worktree and takes its standing reservation in one fenced step. `wave launch
<wave.json> <task>` runs that launch from what prep recorded, then reserves the task's legs and
sets its row. A Codex CLI worker's brief is the shipped one (`cli-codex/` with `shared/`), and so is
a Gemini one's (`cli-gemini/`; the agy slug carries the effort, so the profile names none). A
Gemini worker's box needs agy signed
in for SSH sessions, whose token agy keeps apart from the desktop's: `ssh -t <box> agy` once;
`preflight <box> --gemini` probes a headless turn in a tmux session there and reports the SSH token
file's remaining lifetime (or `lifetime unknown`). Keep SSH-launched Gemini workers off `mac-studio`
(observed on `agy` 1.5.16/1.5.17, local runs purge that file on their hourly Keychain refresh; local
launches on `mac-studio` under a desktop tmux server not started from an SSH session use Keychain
directly, ludics#1358).

## Antigravity (no-Claude) wave files

Under an Antigravity (Neon) coordinator running without Claude agents, put the reviewer and
paired-planning models in `wave.json` (`review` and `planning`) so `wave review`, `wave drive`,
`peer-plan.sh --wave-file` and `preflight --planner` select every model automatically with no
`--model` overrides:

**Mixed Sol + Neon with cross-family reviews and native Neon on the coordinator's box:**

```json
{
  "wave": "wave-20261129-ocannl",
  "repository": "lukstafi/ocannl-staging",
  "issue_repository": "ahrefs/ocannl",
  "checkout": "/Users/lukstafi/ocannl-staging",
  "worker_prefix": "w1129",
  "agent_host": "mac-studio",
  "transport": "subagent",
  "kind": "gemini",
  "standing_purpose": "standing iteration: targeted aliases for @@T@@, slot-wrapped",
  "project_part": ".github/wave-brief.md",
  "vars": {"COORDINATOR": "<ANTIGRAVITY_CONVERSATION_ID>", "MAIN": "master"},
  "split": "issue-number",
  "profiles": {
    "sol": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high"},
    "neon-native": {"transport": "subagent", "kind": "gemini", "model": "gemini-4-neon-high"},
    "neon": {"transport": "cli", "kind": "gemini", "model": "gemini-4-neon-high"}
  },
  "review": {
    "project_part": ".github/review-checkpoint.md",
    "by_kind": {
      "codex": {"kind": "gemini", "model": "gemini-4-neon-high", "label": "Gemini 4 Neon"},
      "gemini": {"kind": "codex", "model": "gpt-6.2-astra", "effort": "high", "label": "GPT-6.2 Astra"}
    }
  },
  "planning": {
    "by_kind": {
      "codex": {"planner": {"model": "gemini-4-neon-high"}, "critic": {"model": "gpt-6.2-astra", "effort": "high"}},
      "gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"}, "critic": {"model": "gpt-6.2-astra", "effort": "high"}}
    }
  }
}
```

**Neon-only sub-mode (native Neon on the coordinator's box + `agy` CLI on remote boxes, Codex cross-family review and paired planning):**

```json
{
  "wave": "wave-20261129-neon",
  "repository": "lukstafi/ocannl-staging",
  "issue_repository": "ahrefs/ocannl",
  "checkout": "/Users/lukstafi/ocannl-staging",
  "worker_prefix": "w1129n",
  "agent_host": "mac-studio",
  "transport": "subagent",
  "kind": "gemini",
  "standing_purpose": "standing iteration: targeted aliases for @@T@@, slot-wrapped",
  "project_part": ".github/wave-brief.md",
  "vars": {"COORDINATOR": "<ANTIGRAVITY_CONVERSATION_ID>", "MAIN": "master"},
  "profiles": {
    "neon": {"transport": "cli", "kind": "gemini", "model": "gemini-4-neon-high"}
  },
  "review": {
    "kind": "codex", "model": "gpt-6.2-astra", "effort": "high",
    "label": "GPT-6.2 Astra", "project_part": ".github/review-checkpoint.md"
  },
  "planning": {
    "planner": {"model": "gpt-6.2-sol", "effort": "high"},
    "critic": {"model": "gpt-6.2-astra", "effort": "high"}
  }
}
```

## Templates

A placeholder is `@@NAME@@`, where NAME is `[A-Z][A-Z0-9_]*`. Any other `@@` is text.

Prep gives every part a fixed set of built-in values (the list is in waveprep.py's header), plus
the wave file's `vars`. `leg.md` also gets the leg's own values.

A post-wave task (`--source <N>`) gets `SOURCE` and no `ISSUE`. A common template that still
says `Closes @@ISSUE@@` therefore refuses to render for that task, rather than give it a closing
keyword. The shipped planning parts name no `ISSUE`, so such a task can be paired.

An issue too big for one PR runs as several tasks, one per stage, in sequence with `after`. Give
each a `stage` (`wave prep --stage <s>`, or the queue entry's `"stage"`), so each gets its own
worker, branch and plan directory (`<prefix>-<N>-<s>`); prep refuses a second task whose worker
another row already names. A stage that does not close the issue can be a `source` task, and the
one that does an `issue` task. The task part states the stage's scope: the worker, the peer
planner and the review checkpoint all read it.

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
   fleet-worker.sh wave prep <wave.json> <task> --base <sha> --tier <tier> [--mode ...] [--legs ...]
   ```

   `--tier` is the plan's difficulty tier for the task (`D1`, `D1/D2`, `D2`, `D2/D3` or `D3`),
   written to the row as `tier=` so model comparisons read it there and not from the task part.
   It runs every check before it writes anything: the lease and the halt, rival PRs, an existing
   worktree or branch, registry ids, the board row, and the brief render. Then it makes the
   worktree, the standing reservations, the brief, `base.json` and the pending row.

   When a write fails, the `WAVE PREP MADE` lines say what was made. What to keep is your call.
   A second prep of the same task refuses on the manifest.

   Under a halt it admits only the triage owner's, `--triage "<reason>" [--triage-boxes <box,...>]`
   (executions.md, *Adoption and halt*).

   A CLI task (*A mixed wave*) is then started with `fleet-worker.sh wave launch <wave.json>
   <task>`, which runs the launch gate itself, in place of step 3's spawn.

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
4. **Each worker's EXECUTION_REQUEST** is answered with one call:

   ```
   fleet-worker.sh execution assign <wave>/reserve/<task>-base.json <saved final message>
   ```

   For a request handed to the coordinator by wave drive, use the request file named in its attention line.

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
   ticking silently (updating `logs/heartbeat.last` on each tick without waking you on quiet or
   routine ticks) and exits only on the closed list in `wave.py`'s header (*UNTIL-ATTENTION MODE*)
   - a new attention line, a loop reaching `RED` or `UNKNOWN` or its driver stopping, a halt
   appearing or changing its reason, a board row reaching a done state, or the handoff driver
   stopping - or after `--max-quiet <seconds>` (default 4 h, 14400 s) of unchanged ticks. Each exit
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
   prerequisite row reaching a done state — run plain `fleet-worker.sh wave heartbeat <wave.json>
   --sleep 600` (single ticks, without `--until-attention`) instead.

7. **For a paired worker's plan,** start the peer planner with `peer-plan.sh start <plan dir>
   --wave-file <wave.json> --task <task> --issue <owner/repo>#<n> --checkout <co> --base <sha>` (it
   picks the wave's configured planner and critic models automatically when `wave.json` defines
   `planning`). Save the worker's plan with `peer-plan.sh save-plan <plan dir> --from-transcript
   <file>` (native Claude) or `--from-file <file>` (native Antigravity / CLI), and add
   `--reconciled` for a `paired+critique` worker's second `PLAN_READY`, the plan the critique reads
   ([paired-planning.md](paired-planning.md)).
8. **The review checkpoint.** A wave whose file names a reviewer (either one default reviewer or
   cross-family `by_kind` entries mapped by worker kind) has a second model read each worker's PR:

   ```json
   "review": {"kind": "claude", "model": "opus", "label": "Claude Opus 5.5",
              "project_part": ".github/review-checkpoint.md"}
   ```

   `project_part` is optional: it names a project's own review part in its checkout (OCANNL has
   `.github/review-checkpoint.md`; this repository has none), and a wave file without the key
   reviews with the shipped parts alone.

   `"kind": "codex"` runs `codex exec -s read-only` (with optional `"effort"`, default `"high"`):
   because Codex's `read-only` sandbox disables network access, `wave review` pre-fetches PR
   metadata, issue JSON, and (for confirms) inline PR comments into local snapshot files beside the
   prompt and passes `codex.md` with the PR's fork SHA so the reviewer reads the exact diff locally.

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

   It runs the reviewer headless and read-only, posts the review on the PR, and prints one line
   with the verdict, the decision and the path of the message that resumes the worker. Send the
   worker that file as it is. `decision=unreadable` means the review ended on no verdict line: it
   is treated as blocking, and the review is yours to read. For a task prepared with `--acceptance
   measurement` (or invoked with `--acceptance measurement`), `wave review` appends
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

   It reads each such worker's returned turn by the marker in its final message and answers it:
   a `WINDOWS_WITNESS_REQUEST` goes straight to coordinator attention, for `execution
   windows-witness` (see [executions.md, *Coordinator recipe for a worker's Windows
   witness*](executions.md#coordinator-recipe-for-a-workers-windows-witness)), an
   `EXECUTION_REQUEST` is assigned and the worker resumed, an `EXECUTION_RESULT` concluded, a
   `REVIEW_REQUEST` or `CONFIRM_REQUEST` reviewed (step 8) while it serves the other workers, and
   a `HANDBACK` saved under `handbacks/` and its task closed with `board close`. Without a PR, exact
   `RUN /absolute/path` lines select `board close --no-pr --run` (one flag per line); without either
   a PR or a run line the hand-back stays attention. `log --last-result` reads only the turn's last
   completed message (Codex's last `agent_message`; Gemini's last completed `agent_response` step
   verified against `result.response`, falling back to `result.response` whole if an earlier step
   contains a marker), so mid-turn progress steps do not obscure a leading `HANDBACK`, while a
   malformed `EXECUTION_RESULT` stays attention naming the expected JSON form. Each turn is
   answered once: the ledger is `logs/drive.jsonl`. Anything a marker does not answer becomes an
   attention line and is yours. This includes design questions, plans, vanished workers, reviews
   with no verdict and merges without posted clearance for their head. An assignment that
   needs a change or reconciliation goes to attention on the first try, as does a partial
   assignment. A busy box or other retryable refusal goes to attention after six tries. Read
   the assignment diagnostics and relay the cure before asking the worker to try again.
   The heartbeat prints each new attention line and returns early when one arrives. Answer the
   turn by hand; the worker's next turn is the driver's again. When a reply to a parked attention
   turn must wait on an execution concluding, a prerequisite task landing, a measurement window
   clearing, or an explicit readiness signal, queue it through the driver instead of writing an
   ad-hoc background resume helper (`deliver-when.sh`):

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
   {"capacity": {"mac-studio": 4, "rog-nv-linux": 2},
    "tasks": [{"task": "t2130", "profile": "sol", "host": "mac-studio", "tier": "D1"},
              {"task": "t2136", "profile": "sol", "host": "mac-studio", "after": ["t2130"]},
              {"task": "t2151", "profile": "sol", "host": "rog-nv-linux", "legs": ["minix-amd-linux"]},
              {"task": "t2140", "after": ["t2136"]}]}
   ```

   Each tick it starts the first task that is due: its `after` tasks merged, its host under its
   capacity, launches not halted, and the launch gate open. It reads the gate before it prepares
   anything, using `gate --no-wait`: no polling pause or base observer held, and no verdict
   leaves the task for a later tick while returned turns are still answered. Your waiting native
   gate or integration-loop `base --wait` can keep the branch's one base observer: CLI launch
   also takes a fresh snapshot and refuses pending or unknown without claiming that observer.
   Launch confirms the fetched SHA again; no saved verdict admits it. Under a red base the queued tasks wait unprepared (you are told once) and none is
   left with a stale base. It then prepares the task at the main branch's tip as fetched then, so
   a dependent starts from the base its prerequisite merged into, and launches it. A prep that
   refuses (a rival PR, say) is an attention line and that task is yours; a launch its own gates
   refuse (a preflight) is told once and tried again every five minutes. A task you prepared
   yourself is launched where and at what its prep recorded: on another host than its queue
   entry's, or with the main branch moved since, it is an attention line and yours. A launch
   that ended in doubt (a NOTE, an unknown outcome, a driver stopped inside it) is an attention
   line too, and keeps its host's slot until you set its row `launched` or close it. An entry's
   `tier` is passed to prep as `--tier` (a native entry's cue names it for your own prep); give
   every entry one. An optional `"acceptance": "measurement"` marks a measurement-accepted task
   (passed as `--acceptance measurement`, persisted in the prep manifest and board row, requiring a
   configured reviewer for the worker kind; any disagreement between `queue.json` and a pending
   prep manifest raises attention before launch or re-prep, and hand-back flags any merge lacking
   head-bound measurement clearance). You may add tasks to the file while the driver runs. The driver keeps the
   `wave.json` it started with. When the file's `wave`, `repository`, `issue_repository`, `checkout`,
   `agent_host` or `vars.MAIN`, or the profile a queued task names, no longer matches that copy, it prepares nothing
   for the task and writes one attention line naming each key with both values (one per edit, not one a task). Revert the edit, or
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
      --body-file <the comment> --by '<your model>' [--task <task>]
    ```

    It posts the comment (with the wave's footer, or for tier 3 under the maintainer's heading),
    adds the `design-joint` label, and records the decision under the wave directory. At
    close-out, `fleet-worker.sh wave decisions <wave.json>` prints the records as rows for the
    project's decisions ledger: add them to that file in one commit. A wave's own decision starts
    `unreviewed` there, and the maintainer's `ok`. When the maintainer answers a call the wave
    recorded, record the answer with `--tier 3` and the same `--call`: its row replaces the wave's.
11. **Close-out worktrees.** Whenever `board close` verifies a task's PR merged (whether called by
    the driver or by you), it removes the row's `farside` worktrees through `farside-close <wave>
    --task <task>`, reading the project's `.github/fleet-regenerable` from `origin/<main>` and
    reporting any refusal as a `NOTE` without failing the close. At wave close-out, run
    `fleet-worker.sh farside-close <wave>` once to sweep any worktrees kept during the wave
    (open reservations, unlisted ignored files, unreachable boxes, or `--no-pr` rows).
12. **An A/B comparison across waves** is read with one read-only verb (no lease, nothing written):

    ```
    fleet-worker.sh wave ab <wave.json>... [--json] [--no-github]
    ```

    It joins each named wave's board rows, posted `reviews/*.json` checkpoint records, and GitHub
    PRs, prints per-wave `split` and issue-number parity, per-arm `agent_host` counts, the
    three-group comparison table, ten-per-arm readings, reassigned rows set apart, and any missing
    or partial data without guessing (`waveab.py`). For the blind code reading, export area-matched
    pairs with `fleet-worker.sh wave ab-pairs` (`waveabpairs.py`) and run the dual-family judging
    procedure in [ab-judging.md](ab-judging.md) using `issue-wave/templates/ab/judge.md`.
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

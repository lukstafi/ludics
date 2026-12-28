# The integration loop

Read this from SKILL.md's *Supervise* (*Roll-forward merges and the integration loop*) when you
write a wave file's `loops`, when a `base --wait` did not judge the current tip, when a loop ends
with `LOOP RED` or the merged tip's own CI run is red, on a regression, and at close-out for the
reserved slot's release and a GPU backend left uncovered. Two of its rules are stated there too:
the loop runs at the merged tip, never once per merge, and a red at the tip halts launches at once.
A shared library's update is [shared-library.md](shared-library.md).

## Roll-forward merges and the integration loop

The merge gate is ship-pr's (*How stale the base has grown*): a merge waits on a build verdict for
the PR's own head, never on the base's tip. The complement is the coordinator's **integration
loop**. **It runs at the merged tip, never
once per merge**: when an integration run finishes, the next one runs at the current tip, and its
verdict covers every merge since the last one as a span (`execution integration-records
<owner/repo> --covering <merge sha>` names the pass that first covered one). That holds for a CI-verdict repository (a
push workflow that keeps one running run and only the newest pending one) and for a local
integration run alike. A local loop starts
its next run as soon as the tip has moved past the last one judged, which is launch latency too,
since its record at the tip is a base-gate source (SKILL.md's *Base gate*); a CI-verdict loop writes
no record, so arming its `base --wait` sooner moves no verdict.

A local run goes on a quiet, strong box with the board in view (`fleet-worker.sh load`; one
running this wave's GPU measurement is NOT quiet whatever its CPU says; the maintainer's
default is macbook-pro). It runs the MERGED repository's own full integration suite to completion,
in a clean checkout at the merged master, under an execution reservation
carrying `"integration": true` (a record without the field is a targeted batch to the gate, not a
verdict source). `wave loop` does all of that from the loop's entry in the wave file (*One call per
run*, below), and it marks the reservation only when that entry says `"integration": true` itself:
the default is false. OCANNL's suite is in its AGENTS.md. For a repo whose CI is its fullest suite
(this one, ludics-classic, flotilla), the merged tip's CI run is the verdict, awaited with
`pr-review.sh base owner/repo --wait`, never `--interim`. A `base --wait` that settled on
absence (a tip with no run of its own, past the grace) reports an older commit's verdict, which
judges no merge the tip added.

**This repository's two legs** (#964) repeat that run, slower, and spare GitHub nothing: start them
only while GitHub is down or a tip's push run is unfinished after 40 minutes.
`.github/integration-legs` declares them, one `loops` entry each: `leg` `linux` on tuf-amd-linux
(standby minix-amd-linux) and `macos` on macbook-pro (standby mac-studio), both with `integration`,
`cpu`, `reserve_slot`, `wake` and `red_lines` `^local-ci: FAILED`. Both passes at the tip are the
gate's green without it; either red, its red.

Two pushes racing into a workflow's concurrency group can leave the
tip with only a `cancelled` run; `base --wait` reads that as no verdict, never green, and names
the `rerun tip` that puts the tip back in line.

**The advisory reds beside the verdict.** `base` reads push runs only. With each verdict, run
`pr-review.sh advisory-reds <owner/repo> <branch> --post` as a long run, green verdict or red,
and carry each `RED` line with the indented lines under it into the loop's report: a red matching
an open flake issue's signature is posted there as a sighting, an `UNMATCHED` one gets an owner,
and an `UNREAD` (exit 3) is read again. These gate nothing.

### The cc loop owns a slot of a pinned home box and yields only to measurement

Give the cc loop's entry in the wave file `"reserve_slot": true` (with `"cpu": true`), its `box` the
wave's home for it (the default box above; a box of at least two slots, so the reserved one costs
little), and a `"standby": {"box", "checkout"}` on another box, a clone of the project kept there
for it (mac-studio, unless it is the home). `wave loop` then holds one standing slot reservation on
the home box for the whole wave and runs in it beside workers' batches and legs, whatever they hold;
it fails over to the standby only after the home has refused every start for `failover_after`
seconds, and returns at the first start home succeeds (`lib/ludics/fleetworker/waveloop.py`'s
header, *THE RESERVED SLOT*). **The cost is one slot of the home box: workers there get one fewer,
and the registry queues one fewer assignment there; say so in the wave summary.** The loop yields
only to measurement, and its run is never stopped: reserve your own window with `execution window
--wait-pending <seconds>`, as a long run, and it opens after at most the loop's current run, where a
worker's leg on the box still holds it back as before
([executions.md](executions.md#exclusivity-and-the-run-time-slots), *The measurement window*).
The home slot survives stops, reds and restarts. At close-out stop the driver then run
`wave loop <wave.json> <name> --release`. To move home, stop, edit and restart.
A loop naming its pinned `"backend"` publishes a statement (`lib/ludics/fleetworker/loopstatement.py`).
Read it with `fleet-worker.sh execution loop-statement <owner/repo> <backend> <branch>`.
A pass credited via `.github/fleet-loop-credit` (`loopcredit.py`) names the execution it cites.

### On a red at the tip

**Halt launches at once** (`fleet-worker.sh halt "<red at <sha>, rerun
pending>"`): the rerun below puts the tip's run back in flight, where the base gate's interim
would admit a launch onto the red. Merges are not frozen (roll-forward: a merge never waits on
the base's tip); what lands meanwhile joins the span the next verdict covers. Nor does a PR whose
own head shows that red, once the red has an owner (below): its worker merges over it as
ship-pr's *The override* says. The reason names the red SHA, and each failing test as
`test=<name>` once known (`halt` again updates it): a loop's later red at or past that commit,
or whose log names that test, ends its `tip-run --wait` with `TIP-RUN HALT <id> matches the
standing halt: ...` (`wave loop`'s `LOOP RED` line carries it after ` -- `, and names the
failing tests when the entry has `red_lines`;
`lib/ludics/fleetworker/tiprun.py`'s header, *THE HALT NOTE*, says what it compares). That is
the owned red unless the line adds that its log does not name a
halt's test: then it may be a second red. One red skips all of it, checked before the halt: **a
red that a later merge fixed**. When `git log --first-parent <red sha>..<tip>` holds a merge
whose PR names that failing test (or its issue) as the failure it fixes, the red is attributed
to that fix and verified at the tip instead: no halt and no rerun at the red SHA. The loop's next
run, on that backend for a GPU red, judges the tip, and starts at once since the tip has moved.
Only a red there takes the path below: a run that predates the merged fix of a known flake is
not a regression to re-prove. Without such a merge, in order:
1. **Rerun the failed jobs once**, to rule out a flake. For a CI red: `pr-review.sh rerun tip
   <owner/repo> <branch> <run id>` (`--all` when the report names no failed job, a startup
   failure). Once its listing shows the new attempt, await it with `pr-review.sh retry run watch
   <owner/repo>#<run id>`. A tip that moves past the red, before the rerun or its new attempt,
   ends this step: `base --wait` judges the current tip, and launches stay halted. Green, it was a
   flake: `resume-launches` on the integration loop's next green verdict, which is about the
   CURRENT tip by the rule above (the tip's own run, or an integration record at it), so every
   merge landed meanwhile is in it. **A local cc-loop run reruns only what failed** (the GPU
   loop's rerun is its own, below): `wave loop <wave.json> <name> --rerun <red id> -- <narrowed
   command>`, concluded by `execution tip-run --wait <id>` (`waveloop.py`'s header, *THE
   TARGETED RERUN*, says where and under which ids it runs). It is a loop run the halt admits
   (executions.md, *Adoption and halt*), so the coordinator holds no triage record and
   the halt's triage stays free for its one owner, even mid-rerun; and it is a targeted batch,
   never a verdict at the red SHA. The command is yours: the loop's, narrowed to the failing
   aliases or tests and run three times, exiting on the first failure, with no pipe, through a
   runner that forces each run to execute. A build system reads a second `build` of a target
   that passed as up to date and runs nothing, so use the project's own repeat command, which
   its agent notes name. `NOT STARTED` is a busy box (a loop run queues for no slot, the
   reserved one included): re-issue it. Three passes mean a flake, typically load on a box
   shared with workers' batches: `resume-launches`, and restart `wave loop` with `--resume-after
   <red id>` to run at the current tip at once, even when that is still the red SHA. The base
   gate keeps reading the loop's fail record there, so nothing launches onto that tip until the
   new run passes. A red CI attempt, or one failure of the three, is a regression: the rest of
   stop-the-world (below) follows, and the next two steps are its owner's.
2. **Attribute** by the failing job (`pr-review.sh base` names it, and `red since` where its
   streak starts; a loop naming a `backend` lists it, and a pass's landings, in `SPAN` lines the
   heartbeat prints: tell their workers) against `git log
   --first-parent <last green>..<red tip>`. The last green is the
   nearest commit below the red tip on its first-parent chain that a green judged, never just the
   newest green: a merge that lands during the rerun and goes green descends from the red tip, so
   the range comes out empty and `git bisect` refuses the endpoints. `pr-review.sh base
   <owner/repo> <base> --last-green <red tip>` prints it for each workflow red there. A
   local integration run's candidates are the `pass` records the base gate reads (with `--leg <red
   leg>` for a leg), saved first, since a pipe would pass a failed read as empty:

       fleet-worker.sh execution integration-records <owner/repo> --verdict pass --shas > <greens>
       pr-review.sh base <owner/repo> --last-green <red tip> --greens <greens>

   Exit 3 (a read failed) prints nothing, and exit 4 (nothing red at that SHA,
   no candidate given, or a red workflow with no green on the chain) prints a SHA only for a
   workflow it found one for. A nonzero
   `integration-records` is unknown too: read it again. A
   merge in that range whose diff reaches the failing suite, alone, owns it.
3. **Bisect only when that is still ambiguous**: run the failing suite at the range's
   intermediate merges (`git bisect start --first-parent <red tip> <last green>`) in a detached
   worktree, locally, on a box of the failing job's OS - mac-studio under `/bin/bash` 3.2 for
   the macOS jobs, a Linux box for the Ubuntu ones - under an execution reservation, each step
   through the box's slot. Not a CI run on a temporary ref: that waits in the same macOS
   queue this rule exists to shorten.
4. **Verify the fix-forward under the halt**: once the owner's fix merges, the loop's next run
   at the tip is the verdict the halt waits for, and the halt admits it (`execution tip-run`'s
   runs, never a worker's reservation: executions.md, *Adoption and halt*), so
   `resume-launches` follows its green, never precedes it.

## The GPU integration loop

A local integration run covers one backend, so a
repository with backends that GitHub CI never builds (OCANNL: CUDA on rog-nv-linux, HIP on
minix-amd-linux and tuf-amd-linux, Metal on mac-studio, and `multidev_cc`, below) gets
opportunistic loops beside the cc one, whose
passes say nothing about a red of theirs. Such a loop keeps the cc loop's shape - no queue; when it can
next start it runs at the tip of that moment, and its verdict covers every merge since its
previous run *on that backend* as a span - and differs in four ways.
- **Where, and at what priority: a worker's or lower.** Among the GPU boxes free when it can
  start, the one whose backend was least recently covered at a tip, so CUDA and HIP
  alternate when both are free, and the HIP pick between tuf (discrete) and minix (unified
  memory) follows the same rule per box (`execution tip-run --coverage` prints both; a
  `not-launched` or `cancelled` record covered nothing). A box is free when it is up - tuf only while it
  already is: the loop never wakes a box - and no sweep lane holds it (`wake-lab.sh status
  <box>`). `execution tip-run` checks the rest, and starts nothing where it would take from a
  worker or a measurement
  ([executions.md](executions.md#reserve-launch-observe-conclude), *The yield* and
  *The start*). A run it does not start is not retried: the loop tries again when it can next start. A standing
  reservation, a worker's on its GPU home box included, does not turn it away, so a worker homed
  there finds one token fewer for at most that run. A worker's leg reserved on the box after
  the run started waits at most that run for a token, unless the coordinator, which reserved
  it, ends the run for it. A measurement asked for while a loop run holds its box always ends
  that run - `ssh <box> '~/ludics/issue-wave/scripts/bg-run.sh stop <dir>'`; the run then reads
  `STOPPED`, which `--from-bg-run` concludes `cancelled` - then open the window.
- **Informative, never a gate.** Its records never carry `"integration": true`, so the base
  gate never reads them (SKILL.md's *Base gate*): launch verdicts stay the tip's own push run and the cc
  loop's records. A GPU red reaches the wave through the loop itself, below. Its request ids
  are `<wave>-<loop name>-<n>`, and its `purpose` begins `GPU integration loop, <backend>:`
  (`cuda`, `hip`, `metal`, `multidev_cc`), the prefix the reads below select on.
- **One call per run**, in a checkout on the box that is the coordinator's own (never a
  worker's): `fleet-worker.sh wave loop <wave.json> <name>` drives one of the wave file's loops
  and is restartable - it waits on its own running run before it starts another. A run by hand
  is the two calls it makes, `execution tip-run` and `execution tip-run --wait <id>`
  ([executions.md](executions.md#reserve-launch-observe-conclude) states both, and
  their `TIP-RUN` lines). The command pins its backend, or `tip-run` refuses the run: for OCANNL
  it is `env OCANNL_BACKEND=<backend> tools/test-run.sh run --test-cap 0 build @runtest @train`,
  with `<backend>` the loop's own, since the runner
  otherwise takes OCANNL's test config, which pins cc. The cc loop's local run takes the same
  calls, in its reserved slot (above). `wave loop` ends on a red with `LOOP RED`, the cue for
  *On a red at the tip*; it never halts launches itself, since the later-merge check comes
  before the halt ([coordinator-kit.md](coordinator-kit.md#when-to-call-each-verb),
  step 5).
- **A red takes the cc loop's path, with the backend named:** `halt "<backend> red at <sha>,
  rerun pending"` (a red that gates nothing may skip it: *On a regression*, below); one rerun
  at the same SHA on a box of that backend (the same `tip-run` and pinned command, which the
  halt admits with no `triage_reason`, leaving the halt's triage to its one owner); green, a
  flake, `resume-launches` and restart the loop with `--resume-after <red id>`; red,
  attribution with one triage owner, as in the order above, and that backend's next loop run
  verifies the fix-forward under the halt before `resume-launches`. The last green is per
  backend: the nearest commit below the red tip on its first-parent chain that a full-loop pass
  of that backend's loop judged, never just the newest pass. `--pinned-backend` reads only the
  passes `tip-run` marked, so an unmarked pass and a `wave loop --rerun` pass are no green on
  any backend (`tiprun.py`'s header, *THE BACKEND PIN*):

      fleet-worker.sh execution integration-records <owner/repo> --pinned-backend hip --verdict pass --shas > <greens>
      pr-review.sh base <owner/repo> --last-green <red tip> --greens <greens>

  These records are every wave's, so an earlier wave's green serves. Only exit 4 falls back, to the
  OCANNL sweep's passes, all of them candidates for the same `--last-green` call: the newest may
  be the red tip itself, or off its chain. On the lab host, in bash:

      (set -o pipefail; awk -F '\t' '$3 == "hip" && $5 == "pass" && $7 == "<all>" { print $4 }' ~/.ocannl-sweep/history.tsv |
        sort -u | xargs -n1 git -C ~/ocannl-staging rev-parse --verify) > <greens>

  The sweep is weekly, so the span may be over a week of merges. Exit 4 again means no green is
  known: the triage owner runs the pinned command at older first-parent commits until one passes,
  and bisects from there. A nonzero list command, or exit 3, is unknown, not absent: read again
  rather than fall back.

The weekly cross-machine sweep stays the thorough check: every backend on every box, where the
loop covers one backend per run and only shortens the time to detection.

### Metal, and a backend that needs no GPU

Metal's loop is CUDA's on a Mac. `multidev_cc` runs on the CPU and is still a loop of this kind:
nothing else runs it, and its passes gate nothing. Its purpose begins `GPU integration loop,
multidev_cc:`, the prefix being the reads' key, not a claim about hardware. Its entry adds `"cpu":
true`: a run takes an ordinary slot, only when one is free at once, and needs no GPU token. Give it no
`reserve_slot`, which costs the box a slot all wave. Home it on minix: Linux, as its expected files
were made, and a box whose `--cpu` batches never take a GPU token (rog's and tuf's may).
Never home a backend's loop on the cc loop's box: it yields to every loop run outstanding on its
box, so a busier loop there shuts it out. Two that share a box (HIP and `multidev_cc` on minix) take
a checkout each and take turns (`tiprun.py`'s header, *THE TURN*).

**How often each is due.** A CUDA, HIP or Metal run takes about 15 minutes and keeps the default
below. `multidev_cc` takes up to 42, almost three of theirs, so its entry sets `"overdue_after": 6`.
[The kit's example](coordinator-kit.md#the-shipped-brief-template) has both entries.

### A backend the loop has not covered

Alternation needs the backends' boxes free at some start. When one backend's boxes stay down or
busy (outstanding workers' runs, which the loop yields to), the loop runs only the others, and that
backend's reds reach master unseen. `fleet-worker.sh execution tip-run --coverage <wave.json>`
prints `overdue=yes` for a backend once another has run twice (or `overdue_after` times) since its
newest run that ran (or since the wave's first merge), and the
coordinator makes room for its run. Down: it wakes that backend's box (`wake-lab.sh --wait <box>`:
rog for CUDA, minix for HIP or `multidev_cc`) and asks the user to wake tuf when only tuf would do.
The loop itself still wakes nothing. Busy: when the overdue backend's box next has no outstanding record but a
standing reservation (which the loop never yields to), the coordinator starts the loop run there
before assigning that box's next queued worker leg. That is the loop taking a worker's place in
line, not pre-empting one. A backend still uncovered at close-out goes in the wave summary with its
uncovered span (`<its newest pass>..<tip>`), for the next weekly sweep.

## On a regression, stop the world

**As a mechanism.** `fleet-worker.sh halt "<what regressed, who owns the fix>"` (already set by the
integration loop's red at the tip; repeating it updates the reason and keeps the halt) makes every
subsequent `launch` of this wave refuse until `resume-launches`; that is the "launch nothing new"
half, enforced rather than remembered. The halt is the wave's own: an adopter inherits it, and other
waves, whose repositories are not red, launch on. What should stop every wave (the anchor, GitHub, a
shared box failing) takes `halt --fleet "<reason>"`, which any lease holder sets and lifts
(`resume-launches --fleet`). The halt covers every merge in the red span until attribution (the
integration loop's order, above) names an owner. Then tell the running workers through the channel
they already read - a `pr-review.sh comment` on every open wave PR and a message to each native or
app worker, stating that master's red is established and owned and naming the red check and test,
the tip SHA it is red at and the owner's triage issue, so nobody bisects it independently and a head
showing that red can cite them to merge over it - and dispatch one triage worker, prepared with
`wave prep <wave.json> <task> --triage "<triage reason>" [--triage-boxes <box,...>]` and started
with `wave launch` (native: `gate --target-repo <owner/repo> --force --allow-red-base "<triage
reason>" --triage-halt <the row's triage_halt>`, then the runtime's spawn tool; the only launch the
halt admits), or queued with `"triage": "<triage reason>"` to be cued: fix directly when the fix is straightforward, file an issue when it
involves a trade-off with no clearly better option. The attribution and any bisect are that owner's,
done once; one owner for the fix-forward. The owner's reservations carry `triage_reason`, one record
per box the red reproduces on, its own agent host included when it iterates there, each with the
same `triage_boxes`, the full list named at the first; `wave prep --triage` writes them into its
payloads and assign base (executions.md, *Adoption and halt*); everyone else's are refused, save an open PR's owed run (`--owed`). `resume-launches` when master is verified again - by the loop's next run at a
tip holding the fix-forward, which the halt admits as the verdict it waits for, green before
anything launches - and the wave resumes with its remaining tasks. `fleet-worker.sh halted` is the
check for a coordinator resuming after an interruption.

### A red that gates nothing may skip the halt

The halt keeps launches off a red that a gate reads: a check in a PR's merge build, or a source of
the base gate's verdict. A red in a check neither reads, such as a GPU backend's test (GitHub CI
never builds it and the GPU loop's records are informative), holds no merge and no launch. A halt
for it would still refuse every reservation of the wave. The coordinator may then skip the halt and
keep the rest: the notice to every open wave PR, so a worker that meets the red cites it instead of
bisecting, and one triage owner launched as an ordinary worker. The base gate reads green, so it
takes no `--allow-red-base`, and its runs take ordinary reservations, since `triage_reason` needs a
halt. It halts once that stops holding: a worker reports a merge blocked on the red.
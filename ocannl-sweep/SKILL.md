---
name: ocannl-sweep
description: Run the weekly OCANNL cross-machine test sweep, `tools/sweep.sh --slow --force` on one commit over every backend and box, from the lab host, and report what changed. Use at the weekly pause, when asked to sweep OCANNL, or to run one part of a sweep on the boxes that are free.
---

Run the OCANNL cross-machine test sweep and report failures, especially what changed since the
previous sweep. It has one form: every test action re-executed, `@slow` included, on one commit. A
person or the cross-coordinator session starts it for the weekly pause, once the waves have settled,
so assume nothing from an earlier conversation. The call may name a commit on `master`, and the
boxes that are free. With neither, sweep everything at `origin/master` in one run, the form to
prefer; *A split sweep* in step 2 is for boxes that come free one after another.

GitHub CI covers exactly one backend — `test/config/ocannl_config` pins `backend=cc` and the runners have no GPU. Metal, CUDA,
HIP — and multidev_cc, which needs no hardware but is deliberately kept off CI to keep the per-PR
matrix fast (gh-ocannl-756; the decision is recorded at the runtest step in `.github/workflows/ci.yml`) —
have no automated CI coverage: between sweeps a wave's own integration loop may run one of them, with
less of the suite and on one box. This sweep is the only run that takes all five of those backends.
The sweep places them on three boxes: cc and metal on this Mac (`m4-max`), cuda on
rog, and hip then multidev_cc on minix. Use the destination that `kind_of` selects for each box
(`rog-nv-linux`/`minix-amd-linux` for Linux, or the corresponding `-wsl` alias for WSL). So minix
carries TWO backends: a minix that stays down leaves both hip and multidev_cc uncovered. Throughout
this text, "the box's backends" means all of them — rog: cuda; minix: hip AND multidev_cc — and
every outcome step 1 reports BEFORE the sweep (no wake, configured OS unreachable, a failed WSL
restart) is reported for each backend on that box. What happens DURING the sweep is per unit
instead: minix runs hip and then multidev_cc, so an endpoint can vanish after hip recorded a real
result; judge each backend by its own row (step 4 says which rows leave a unit uncovered). The CUDA
and HIP boxes are often sleeping, and sometimes powered off; step 1 tries to
wake them, but if that fails, "skip (unreachable)" is a normal outcome, not an error.

A fourth box, **tuf** (`tuf-amd-linux`, native Ubuntu only), runs hip AGAIN, and that is the point of
it: its RX 7700S (gfx1102) is the fleet's one DISCRETE-memory AMD GPU, where a missing or misplaced
host↔device transfer reads stale memory, while minix's gfx1151 is an iGPU whose device memory is
host memory and can read the right bytes anyway (ludics-lite#320, gh-ocannl-1035). tuf has no
Wake-on-LAN path, so nothing here can wake it: it is meant to stay up, and when it is down only a
person can start it. Its lane is therefore **gated**: the sweep asks `wake-lab.sh status
tuf` itself, runs the unit only when that reaches tuf's Linux, and otherwise records the unit as
`gate` — nothing tested, nothing failed, and nothing for you to repair. tuf is NOT one of
the five backends' gates: hip's gate stays minix, and tuf/hip is an additional unit reported on its
own line.

A fifth box, **elite** (`elite-nv-wsl`, a WSL guest only), runs cuda AGAIN (gh-ocannl-3034), on an
older GPU (`sm_86`) with 4 GB, where rog's is `sm_120`. rog stays cuda's gate. Step 1 wakes and holds
elite as it does rog and minix, but its lane is gated like tuf's: when it does not wake, it records
`gate`.

## 0. Before anything is woken

**This is the lab host.** The sweep reserves each box with a lock file on the machine it runs on, and
the fleet's registry reads those locks on the lab host alone (ludics#504), so this must print a path:

    ~/bin/wake-lab.sh lock-path rog

On a refusal, wake nothing and go to step 5: it names this machine, the lab host and the repair, which is to
run this skill on the lab host, or to export `FLEET_LOCAL_BOX` where that is not set. The sweep would
refuse too, but only at its start, with the boxes already awake and held. A missing
`~/bin/wake-lab.sh` is a missing setup (the top-level README of ludics, *The lab script*), and
ends the run the same way.

**This machine has its box ID.** The sweep refuses to run without `OCANNL_TOOL_SWEEP_LOCAL_BOX`, the
measurement-box ID of THIS host (one of the names on the `# measurement-boxes:` line of
`benchmarks/fixtures/DIGESTS.txt`), which it deliberately does not infer from the hostname. The
binding is per-host site configuration, one line in `~/.config/ocannl-sweep/local-box` (on this Mac,
`m4-max`). Do not hardcode a box name: read the file.

    cat ~/.config/ocannl-sweep/local-box

`<box ID>` below is what it prints. When it is missing or empty, launch nothing: go to step 5 and
report the missing site configuration as the finding, and notify in step 6.

**This text is current.** It is read from `~/ludics`, as `wake-lab.sh` is:

    ~/ludics/issue-wave/scripts/fleet-worker.sh refresh local

After `REFRESH OK ... (fast-forwarded from ...)`, read this file again and go on from the new text.
Any other line than `REFRESH OK` means the steps may be superseded ones: sweep all the same, since
the pause is the week's only window, quote the line in step 5 and notify on it in step 6. Never reset
that checkout.

## 1. Wake the GPU boxes

Read the execution registry first: `~/ludics/issue-wave/scripts/fleet-worker.sh execution list
--active --compact`. A box that an outstanding `measurement` reservation names, on any of its
endpoints (its row of `~/bin/wake-lab.sh endpoint-map`), is someone's exclusive timing run: leave
it out of this step entirely — drop it from the `for box in rog minix elite` loop, and from the checkout
refresh below, so it is neither woken, restarted, held nor fetched on — and report it as measured.
The sweep's own per-unit check then skips its units. wake-lab.sh refuses a measured box itself, but
that refusal would read as a failed wake, so leave the box out rather than lean on it. If the
registry or the map cannot be read, say so in the report and treat a WSL box as measured unless you
can tell otherwise (a skipped box can still be swept later in the pause; a restarted one costs the
measurement). A WSL box left out here is not held, so if its measurement concludes before the sweep reaches its
units they run in an unheld guest and may end `skip (unreachable)`: report those as the measured
box, not as a failed wake, and do not rerun for them. A box with an outstanding `correctness`
reservation is one a wave still uses: name it in the report, since a timeout there may be its load, and
leave a WSL box out of the wake loop, whose restart would end that batch.

Read the site file's `kind_of` for each GPU box, then wake each kind through its own path. For a
part of a split sweep, name only that part's boxes: rog, minix and elite in the wake loop, tuf too in
`status` and in the refresh. A part with none of the four skips the rest of this step.

    . ~/.config/wake-lab/hosts.sh
    linux_boxes=(); wsl_boxes=()
    for box in rog minix elite; do
      case "$(kind_of "$box")" in
        linux) linux_boxes+=("$box") ;;
        wsl) wsl_boxes+=("$box") ;;
        *) echo "unknown kind for $box" >&2; exit 1 ;;
      esac
    done
    [ ${#linux_boxes[@]} -eq 0 ] || ~/bin/wake-lab.sh --wait "${linux_boxes[@]}"
    held_file=$(mktemp "${TMPDIR:-/tmp}/ocannl-held-wsl.XXXXXX")
    if [ ${#wsl_boxes[@]} -gt 0 ]; then
      wsl_out=$(~/bin/wake-lab.sh --wait --restart-wsl --hold "${wsl_boxes[@]}" 2>&1)
      printf '%s\n' "$wsl_out"
      for box in "${wsl_boxes[@]}"; do  # the holder-file rule below
        grep -Fq "wsl holder already running for $box " <<<"$wsl_out" && continue
        grep -Fq -e "wsl holder observed on $box (" -e "'wake-lab.sh unhold $box'" <<<"$wsl_out" &&
          printf '%s\n' "$box" >>"$held_file"
      done
    fi
    printf 'holder list: %s\n' "$held_file"
    ~/bin/wake-lab.sh status rog minix tuf elite

tuf appears in `status` only, never in the wake commands (it `has no waking NIC`). Read its
`os=`/`linux=` fields for the report — `linux=UP` means this sweep will cover discrete-memory hip;
anything else means its unit will record `gate`: say so at once, since a person may start the box in
time — and do not `--hold` it (it is native Linux).

Then refresh the skills checkout on each GPU box (ludics-lite#362), at the endpoint `kind_of`
selects: this wake is where a box the fleet only executes on is kept current.

    . ~/.config/wake-lab/hosts.sh
    ~/ludics/issue-wave/scripts/fleet-worker.sh refresh \
      "rog-nv-$(kind_of rog)" "minix-amd-$(kind_of minix)" "tuf-amd-$(kind_of tuf)" \
      "elite-nv-$(kind_of elite)"

It prints one line per box, and no exit status changes anything below. `REFRESH OK` (already current,
or fast-forwarded) needs nothing. `REFRESH UNREACHABLE` is a box `status` already shows down or
booted into Windows. `REFRESH REFUSED` (a WSL alias outside `FLEET_BOXES`) means that
box was not refreshed: quote it in step 5. `REFRESH FAILED` is a finding for step 5, quoted: the checkout is divergent or
could not fetch, and it is left exactly as it is. Never reset it from here: a divergent local edit
may be a fix worth keeping.

Read `status`'s `os=` field: a dual-boot box can boot a different OS from the one the site file
expected. Do not sweep a box whose configured OS did not answer. The WSL-specific lines below apply
only to the boxes in `wsl_boxes`; for Linux boxes use `os=` and `linux=` from `status`.

`--hold` keeps each WSL box's VM alive for the whole lane, and takes that box's hold lock, so
another session's `restart-wsl` is refused instead of destroying the VM under the sweep. The sweep
takes each box's separate lane lock itself in step 2. `scripts/wake-lab.sh`'s header (the lock
section) and `scripts/wake-lab-wsl.sh`'s (the holder) state both. What is yours:

- **The holder file is the list of cleanups this run still owes** (keep the `holder list:` path).
  A box goes on it when this run acquires a holder there (`wsl holder observed on <box>`, but not
  over one `already running` that this run did not start) or keeps its own cleanup record (a line
  asking for `wake-lab.sh unhold <box>`), and comes off once an `unhold` released it (its output
  asks for no further `unhold`). The wake above and the re-kick below write it so; step 2's
  cleanup releases exactly what it lists, even when the sweep failed. Nothing but `unhold`
  ends a holder, and never `unhold` a box not on it: the record is per box and machine-wide.
- **An `unhold` that does not come back is the run's most urgent item.** Until it returns, the boxes
  stay held and locked; one denied by the permission classifier and then left waiting held both
  boxes for four hours. If an `unhold` is denied or does not return, say so in the run's report and
  chase it — a missing result is not a completed cleanup.
- **`skip (box <box> reserved by wake-lab --hold ...)`** means the run held the boxes against
  itself (the ludics-lite#224 regression): report it as the finding.

The wake command always terminates: every remote command it issues runs under a wall-clock cap. If
it has not returned in about a quarter of an hour, that is a bug in the script and not a slow box.

Read its last lines:

- `did NOT wake: <box>` is **not** an error: that box's backends go uncovered, which step 4
  reports. Do not send the wake command again.
- `wsl still down after 3 min` on a WSL box that woke: the machine is up but its backends are
  untestable — say so, as a different finding from a box that never woke.
- `no host table at ~/.config/wake-lab/hosts.sh`: nothing was woken and nothing will be. That file
  is this box's untracked site configuration for the script (the top-level README of ludics says how
  to install it); report the missing setup as the finding rather than the boxes as unreachable.
- `NOT all up: ...` with neither line above for the box: it answers, but another check failed. `no ssh
  to <anchor> yet` does not touch the sweep, which dials the boxes from here: sweep, and report the
  line. A box that `stopped answering` is one that did not wake.
- `all up`, `wsl up` and `wsl holder observed on <box>` for a WSL box: start the sweep promptly. A
  session inside a VM does not hold it; the holder does, until you `unhold`.
- `wsl HOLD FAILED on: <box>` means the VM started but nothing on the Windows side holds it. If the
  line says `...so it was shut down again: those units record no coverage`, you need do nothing by
  hand: report the box's backends as untestable. If it says `...the VM is up and UNHELD and
  was not shut down: do not sweep that box`, do not launch the sweep for that box (its units can die
  mid-run): report its backends as untestable, and say that an unheld guest was left running.
- `ACTIVE HOURS WARNING on <box>`: the box's Windows Update active hours do not cover the sweep
  window (7 to 11 unless the wake command is given `WAKE_LAB_SWEEP_HOURS=<start>-<end>`, the local
  hours this sweep will take: give it), so an update restart can take the VM, its holder and the
  unit mid-run (the values and
  where they live: `scripts/wake-lab-wsl.sh`'s header). Sweep anyway — it is a warning, not a
  refusal — and report it in step 5 as a risk to the next sweep, with a task chip to re-pin the
  values on that box.
- `wsl restart FAILED on: <box>` means no fresh VM there (the line says whether the shutdown was
  refused or the start failed after it), so that box's backends are untestable: report it as
  such rather than sweeping it. Each such line names only the boxes it applies to. The wake uses
  `--restart-wsl` to keep the GPU units on a VM of known age; it is no protection against dxg
  `vmbus_sendpacket` refusals, which concurrency decides (`scripts/wake-lab-wsl.sh`'s header).
- `wsl restart REFUSED on: <box>`: **another tool is using that box right now**, and the refusal
  names it — almost always another sweep that has not finished, or a `--hold` holder another session
  left behind. If what it names is a `measurement` reservation (one that started after the registry
  read at the top of this step), or it says the fleet's execution registry could not be read, apply
  that registry rule instead: leave the box out and report it as measured, or report the failed read
  and treat the box as measured. Otherwise wait for the holder, then run the wake command again for
  the refused box alone (a box this run already holds stays in the holder file); do **not** reach
  for `--force`, which is for a holder that has demonstrably gone (a crashed run whose ssh is still
  orphaned), not for one you are impatient with. If you wait, say in the report that the run started
  late and why.

`~/bin/wake-lab.sh status` prints the per-box picture (router-active, reached OS, native Linux,
`-lan`, `-win`, `-wsl`) if you need to say precisely what happened.

What a unit records when a box is busy:

- `skip (box <box> reserved by ...)`: ANOTHER run's lane held the box for longer than the sweep was
  willing to wait. Nothing was tested and nothing failed: report it the way `skip (unreachable)` is
  reported, naming the holder. (A holder reading `wake-lab --hold` is the regression above.)
- `skip (box <box> under an exclusive measurement: <request_id> (<state> on <host>))`: the fleet's
  execution registry has the box under an outstanding `measurement` reservation, and the lane
  deferred rather than contaminate someone's timings (ahrefs/ocannl#1097). Report it like the lock
  skip, naming the request id, and do not wake, kick or rerun for it. Correctness reservations never
  cause it. The header's `reservations:` line says whether the registry was consulted: `NOT
  CONSULTED` on this Mac is a setup finding for step 5, and a unit line `WARNING -- the fleet's
  execution registry could not be read` means that unit ran without the check.
- The header's `lab locks:` line checks that the sweep and `wake-lab.sh` agree on the lane-lock
  contract: `agree with ...` needs nothing; a broken one is a startup exit 2 (step 2).
- A `dxg` kernel window whose verdict is `vm-replaced` means the guest was destroyed and recreated
  while that unit ran: the result says nothing about the code, and the thing to investigate is who
  restarted the box. Step 3 says when such a unit is rerun.

For WSL boxes, the retry budget is exactly one re-kick and one rerun. If the sweep records cuda,
hip or multidev_cc as `skip (unreachable)` while `status` shows that box `win=UP`, the VM was up and
vanished: run `~/bin/wake-lab.sh kick-wsl --hold <box>` once — **with `--hold`**, or the rerun runs
an unheld VM that can die minutes in — read its last lines as for the wake, and record it in the
holder file under the rule above:

    out=$(~/bin/wake-lab.sh kick-wsl --hold "$box" 2>&1); printf '%s\n' "$out"
    grep -Fxq "$box" "$held_file" || grep -Fq "wsl holder already running for $box " <<<"$out" ||
      ! grep -Fq -e "wsl holder observed on $box (" -e "'wake-lab.sh unhold $box'" <<<"$out" ||
      printf '%s\n' "$box" >>"$held_file"

Rerun the units that skipped, once, as a part of the sweep (*A split sweep*, step 2), only when the
re-kick reports both `wsl holder observed on <box>` for a holder this run owns and `wsl up`. The
re-kick is the whole of that part's step 1: never run the wake above for it, since its
`--restart-wsl` would be refused by the holder the re-kick has just taken. Go to step 2 with the
same holder file; its cleanup runs again when the rerun finishes, or at once when there is no rerun.
A `wsl HOLD FAILED` or `wsl still down` means no rerun (the `UNHELD` shape is the one this recovery
can produce), and a holder already running that this run did not start is another session's: do not
rerun into it. If the rerun skips for `reserved by wake-lab --hold`, the ludics-lite#224 fix has
regressed rather than the box being busy. If the unit still skips, report it as "woken but `-wsl`
gone" (step 4 names this outcome) and do not kick or rerun again. For native Linux, inspect `os=`
and `linux=` instead; a Windows boot or lost sshd cannot be repaired by `kick-wsl`.

Everything else about these boxes (WoL, waking from a full shutdown, `router-active=1`) is in
`scripts/wake-lab.sh`'s header in ludics, which `~/bin/wake-lab.sh` links to, and the WSL holder's in
`scripts/wake-lab-wsl.sh`; do not spend the run rediscovering this setup.

Do not power the boxes back down afterwards — the next waves use them.

## 2. Run the sweep

**Fix the commit first**, once for the whole sweep. `<asked>` is the SHA the call named or an
earlier part handed on, and `origin/master` only when there is neither:

    git -C ~/ocannl-staging fetch -q origin master
    git -C ~/ocannl-staging rev-parse --verify '<asked>^{commit}'
    git -C ~/ocannl-staging merge-base --is-ancestor <ref> origin/master

`<ref>`, here and below, is the full SHA the second command prints. When that command fails, or the
third exits nonzero, sweep nothing and report it: the boxes fetch `master` alone, so they cannot
check out a commit that is not on it. Every part and every rerun of this sweep names this `<ref>`, so
that all the units test one tree however long the sweep takes.

Never run the checkout's own copy of the script: the checkout is sometimes on a WIP branch. The
script is NOT standalone either: it resolves siblings relative to its own directory (`tools/`,
`scripts/`, `benchmarks/`), so a lone copy of `tools/sweep.sh` dies with exit 2 before testing
anything. Extract the three directories together at `<ref>`, into a directory of this run's own, since
another sweep may be running out of the one it extracted:

    mkdir -p ~/.ocannl-sweep && mktemp -d ~/.ocannl-sweep/src.XXXXXX
    git -C ~/ocannl-staging archive <ref> tools benchmarks scripts | tar -x -C <src>

`<src>` is the directory the first line printed. Delete it, and no other, once step 3 is done.

If a future master grows a dependency outside those three directories, the failure is an exit 2 during startup,
where the shell's or interpreter's own error above the `sweep:` line can name the missing sibling
while the `sweep:` line itself names an unrelated cause, so read both. A missing
`scripts/process-group.sh` is refused by name (`sweep: cannot read .../scripts/process-group.sh
(extract scripts/ beside tools/)`); a missing `benchmarks/fixture_digest.py` shows as `cannot parse
measurement boxes at <sha>`. Widen the pathspec in
the `git archive` line above (that is the whole fix), then relaunch once.

A typo in `~/.config/ocannl-sweep/local-box` is caught by the script itself: a misspelled local ID
dies with `declared measurement box 'm4-max' has no sweep unit`, naming the declared box the typo
left without a unit (so fix the local file, not the declaration).

Then run it:

    OCANNL_TOOL_SWEEP_LOCAL_BOX=<box ID> <src>/tools/sweep.sh --slow --force --ref <ref>

Only `--force` makes a unit record `pass` with `execution=forced` (every test action genuinely
re-executes); a run without it may pass on cache hits, and covers nothing here. A `--slow` run gets a
longer per-unit cap from the script itself; set none of your own. Run it in the background and wait
for it to finish — a unit can take hours. Each box's units run as one lane and the lanes run
concurrently (gh-ocannl-976), so the run lasts as long as its longest lane, normally this Mac's. The
stdout header's `lanes:` line names each box's units. Units on different boxes finish in any order,
so their summary blocks and history rows appear in completion order.
The script deliberately exits 0 even when tests fail; its exit code tells you nothing about test
results. Read the results from the history file instead.

**A split sweep.** Where boxes come free one after another, run the same command in parts, all at one
`<ref>`, each naming its units with `--only <unit>` (repeatable):

- `... sweep.sh --only '?:?' --ref <ref>` tests nothing: it refuses the name and prints the `known:`
  units, each as `<box>:<unit>`, the list to cover. `--only` takes that form or the bare name:
  `--only tuf:hip` runs on tuf alone, `--only hip` on minix and tuf, `--only cuda` on rog and elite. A `<ref>` from before 2026-12-27
  knows bare names only: count hip twice.
- One sweep runs at a time on this host (`another sweep is running` otherwise), so a part starts when
  the last has ended. Put all the boxes that are free now into one part: their lanes run side by side.
- Each part does steps 1 and 2 again, its own wake, extraction, holds and `unhold` included, at the
  `<ref>` already fixed (step 1's one retry has the re-kick for its wake). Steps 3 to 6 are done once, over all the parts: note each part's stamp (the
  header's `sweep <stamp>`).
- Between parts, end your turn rather than wait for hours, unless the call says to wait. A later
  session starts at step 0 from what you give it: `<ref>`, the units still to run, and for each part
  so far its stamp and what no record holds: step 1's wake and refresh findings, any box left out, and
  what `unhold` printed, a lane it makes suspect and a cleanup still owed above all.
- A box is free when no wave runs batches on it. The call says which are; do not guess it from an
  idle moment.

The ONE exit code that does carry meaning is 2, and it comes in three kinds; tell them apart by the
`sweep:` line before doing anything else. The startup kind: the script found its launch environment
unusable (a `sweep: ...` line on stderr says why) and stopped BEFORE testing anything, on any
machine. A startup exit 2 is therefore non-coverage of every unit the run named, not a test result:
read the `sweep:` line first, and relaunch only if it names something you can correct from the
instructions above (a missing box ID, a stale or incomplete extraction, "another sweep is running"
once that one has ended). `sweep: the lab lock contract with <wake-lab.sh> is broken: ...` is NOT
one of those: step 0 has shown that this is the lab host, so it is a code fix on whichever side
moved (the line names what), and it is notify-worthy. Nor are the endpoint-map refusals
(`endpoint-map gave no map`, `has no row for <box>`, `lists no -<kind> alias for <box>`, `no
wake-lab.sh at <path>`): a finding about the installed wake-lab.sh or its site map, notify-worthy.
Do not retry the same command hoping for a different answer. Whatever the outcome of the single
corrected relaunch, a startup exit 2 is reported in step 5 as non-coverage and notified in step 6.

The lane-stopped kind comes AFTER testing: `sweep: lane(s) stopped before finishing: <box> (exit N)`
means a lane could not write a history row or unit state (the lane's own `sweep:` line above says
which) and stopped, while the other lanes ran to completion. This is a PARTIAL sweep, not an absent
one: the rows the run did write, the ones with its `when` stamp in the history file, are real
results, and steps 3–5 process them exactly as for a completed run — a failure in a lane that
finished is news like any other. Units without a row, which only the stopped lane can have, are
uncovered; any row the stopped lane did write is read like the rest, and no skip-coverage report was
written. Do not relaunch for it: an unwritable state directory is the finding, and it is
notify-worthy.

The third kind comes after every lane has finished: any other `sweep:` line below a printed `run:`
line, with `post-run-failed` as the last field of the record's `run` row. A summary step failed (skip
coverage, bypass rates or streaks; the line says which). Every unit's row stands and is processed as
for a completed run; the missing report is the finding, and notify-worthy.

When you leave this step — however that happens: the run finished, it died at startup, or one of
the refusals above sent you to step 5 without launching anything — release what the holder file
lists (step 1 states its rule):

    # Restore held_file from the "holder list:" path printed in step 1 if using a new shell.
    held_boxes=()
    while IFS= read -r held_box; do [ -z "$held_box" ] || held_boxes+=("$held_box"); done < "$held_file"
    for held_box in "${held_boxes[@]}"; do  # the holder-file rule, step 1
      out=$(~/bin/wake-lab.sh unhold "$held_box" 2>&1); printf 'unhold %s: exit %s\n%s\n' "$held_box" "$?" "$out"
      grep -Fq "'wake-lab.sh unhold $held_box'" <<<"$out" ||
        { grep -Fxv "$held_box" "$held_file" >"$held_file.new"; mv "$held_file.new" "$held_file"; }
    done

A lane never unheld leaves a `wsl.exe` pinning the VM until the box reboots. Read each box's
`unhold` output before anything else (`scripts/wake-lab.sh`'s header states its exits; 2 takes
precedence over 3, so a box can need the exit-3 handling under an exit 2):

- **`ANOMALY: wsl holder on <box> had already exited` (exit 2)**: the lane LOST its holder (the box
  slept or rebooted under it, the network dropped, something killed it), and with it the lock that
  kept other sessions' `restart-wsl` off the VM. `unhold` then tries to end any orphaned guest shell
  by pid, and its lines say whether it did. Treat it as a failed lane for that box: report it, quote
  the line (it carries the pid
  and how long the holder lived), treat that box's results as suspect, and do not call the run clean
  on the strength of green units. A box slept by hand or from Windows takes its holder with it, and
  this line is the only report of it.
- **A box the release could not leave demonstrably free (exit 3, or under the exit 2 above)**: a
  holder survived both its channel and a kill by pid, or contact with the box was lost. That box
  needs a human; its lane's results are fine only if no `ANOMALY` line names the same box. After a
  loss of contact, run `unhold` again once the box is reachable, and the release finishes the job
  off the record it kept. Only a survivor the release confirmed (an orphan it reported it could NOT
  end) justifies `restart-wsl`, which is host-global and destroys every other session on the box
  (`scripts/wake-lab.sh`'s `unhold` comment states the exit precedence).

Do the `unhold` before the retry budget's re-kick too, so that the re-kick takes a holder of its own.

## 3. Diff against the previous sweep

**First, the record's schema.** Every run that started a lane wrote a record,
`~/.ocannl-sweep/logs/<stamp>-run.tsv` (its path is the sweep's `run:` line). This text describes
**schema 6**. Compare it with the first line of each run's record:

    awk -F '\t' 'NR == 1 { if ($1 == "schema" && $2 ~ /^[0-9]+$/) n = $2 + 0; exit }
      END { if (n == 6) print "schema 6: as described"
            else if (n > 6) print "schema " n ": NEWER than this text (6)"
            else print "UNEXPECTED first line: not a record this text describes" }' <record>

`NEWER` (ludics#648) means the rows may hold fields, outcomes or counts that the lists below do not
explain, and nothing else would say so. Before you read a row, read what each number above 6 added,
in the schema comment of the script that ran (`grep -n 'Schema [0-9]' <src>/tools/sweep.sh`),
and never guess at a value neither text explains. Step 5 reports it as "`ocannl-sweep/SKILL.md` is
stale for the run record: it describes schema 6, the record is <n>", and step 6 notifies on it. On
`UNEXPECTED` (an older schema too, as an old `<ref>` writes), take the results from the history file
and the summary alone, and report and notify in the same way.

Then read `~/.ocannl-sweep/history.tsv` (columns: when, machine, backend, ref, outcome, seconds,
target, slow, log, execution). Passing outcomes are `pass` (forced execution), and in rows from
before this form `incremental-pass` (cache hits possible) and `legacy-pass` (rows migrated from
before the execution column existed).
For every unit in this sweep whose outcome is not one of those, compare
`~/.ocannl-sweep/logs/<stamp>-<machine>-<backend>.fingerprint` against the fingerprint of that
same unit's most recent non-pass run BEFORE this sweep. Only a DIFFERENCE is news.

The `machine` column holds the measurement-box ID, so rows and filenames from before 2026-09-05
spell the same units `local` (now `m4-max`) and `rog` (now `rog-nv`); `minix` is unchanged. When
looking for a unit's previous non-pass run, match on machine AND backend, accepting only those old
machine spellings of its fingerprint filename. Never match on backend alone: hip runs on two boxes
of different memory models (minix unified, tuf discrete), so the other box's hip fingerprint is a
different experiment, and matching it would invent news or hide a repeat. The same holds for cuda's
two boxes. multidev_cc runs on minix, so its rows from this Mac, from before it moved (gh-ocannl-976), never match.

A unit going from `pass` to `fail`, or a new entry appearing in a fingerprint, IS news.

Each run also writes `~/.ocannl-sweep/logs/<stamp>-skip-coverage.txt` — the intersection of
backend-scoped `Verdict.skipped` claims across every backend unit that recorded `pass`, or whose
every failure its serial rerun cleared (gh-ocannl-792). Read it: its `result:` line is the verdict
(`PASS`/`CLEAR` are green; `POTENTIAL` means some claim was skipped on every backend that completed,
with backends absent; `FAIL` means a claim was skipped on all five backends — that claim has ZERO
execution coverage anywhere; `NOT AGGREGATED` means fewer than two backends completed, so the
question could not be asked — report that as non-coverage of the coverage question itself, not as
green). The `environment result:` line asks the same of claims tied to a box: read it the same way,
with "every required sweep box" for "all five backends"; `skip coverage: FAIL` stands for either.
The sweep's stdout also quotes the `result:` line and each `FAIL:`/`POTENTIAL:` finding, indented
under its `skip coverage:` line. Compare the FAIL/POTENTIAL claim set against the previous sweep's
(the last commit before this one with `forced` rows, all its reports read together), the same way
fingerprints are diffed: a claim appearing or escalating (POTENTIAL → FAIL) is news.

In a split sweep, read the skip verdict for steps 5 and 6 from the last part that wrote a skip report:
the `joined ` lines under its `coverage streaks:` line, never one part's
own lines. They read as the plain ones do above, and their `joined FAIL:` and
`joined POTENTIAL:` claims are the set to compare with the previous sweep's;
`joined result: NOT CHECKED` is no verdict. When `joined skip reports: <n> (<files>)` misses a part,
run `<src>/tools/sweep-streaks.sh --skip-report <part's .tsv> --skip-report ...`.
A `<ref>` from before 2026-12-30 prints no such lines: join the reports by hand.

Streaks span several sweeps (gh-ocannl-2424). After writing a skip or bypass report, the sweep runs
`tools/sweep-streaks.sh` over the saved reports and prints `coverage streaks: <result> --
<stamp>-streaks.txt`. With an ALERT it then prints one indented `  STREAK: ` line per streak of at
least three consecutive sweeps. The line shapes are:

- `STREAK: skipped on every box (<n> consecutive sweeps): <claim>`
- `... skipped on every known backend ...`
- `... unit at 100% bypass ...: <unit> (...)`
- `... UNVERIFIED bypassed claim ...: <claim> (...)`

A streak is news at every sweep it persists, because it is coverage that silently stopped.
Consecutive reports at one commit count as one sweep. A run checks only the kinds of report it wrote:
in a split sweep, the last part with a skip report decides the skip streaks, the last with bypass rates
the others. Skip streaks grow when the consecutive parts at one commit together completed all five
backends (or required boxes); a part whose `.tsv` says `schema 1` counts only if it did so alone. A report
whose `.tsv` has no `commit` row (before 2026-12-27) counts alone: when an `UNVERIFIED` streak spans one,
count the commits its `*-bypass-rates.txt` name in their first lines, and leave it below three.
Keep ONE standing issue per streak, which the CI-red triage routine reads:

1. For each `STREAK:` line, search open ahrefs/ocannl issues for its claim or unit text:
   `gh issue list -R ahrefs/ocannl --state open --search '"<claim or unit>" in:title,body'`.
2. Read each hit before treating it as a match.
3. On a match, comment this sweep's streak length, the sha and the streaks report path.
4. Otherwise, file an issue titled `Sweep coverage streak: <the STREAK line without its count>`,
   with the label `wave-followup` and the `process` milestone. Its body quotes the line and the
   reports it spans.

For example, `cc_temp_library_sweep`'s two environment-scoped claims already have ahrefs/ocannl#2525.

The other result lines need no issue:

- `coverage streaks: not checked (...)` is normal, for a run that wrote no report.
- An indented `WARNING: malformed history <file> (...)` means an older report fails the parser and
  was left out; under `coverage streaks: NOT CHECKED` none was left, so streak detection is off until
  the report is fixed or removed. Report either in step 5 and notify on it in step 6.

The run record is the machine-readable form of the same run; read it rather than re-deriving facts
from the summary prose. Its `unit` rows carry, per unit, the kernel window's KIND and COUNT, the
unit's MEMORY model and its GPU-TOKEN readings; OCANNL's `tools/sweep.sh` states the schema (its
schema comment) and `tools/kernel-window.sh` and `tools/gpu-tokens.sh` what each field means. What
you do with them:

- Quote the window's kind with its count, so a reader knows which device it is about (`dxg` is a
  WSL boot's bridge, `native` a native-Ubuntu box's refused queues and driver faults). Only a number
  is a finding about the device; `unavailable` means the collection failed, not "the device was
  fine".
- A positive count, `vm-replaced` or `suspended` makes the unit environment-red: on a `fail` it buys
  the serial rerun, whose `still red:` / `all clean` lines are the verdict. On an `error` or
  `timeout` there is no rerun, and for the last two the sweep says the guest was REPLACED or the box
  SUSPENDED mid-unit: that unit tested nothing about the code, so ask who restarted or slept the box,
  not what the backend did.
- The memory field (`discrete/<arch>`, `unified/<arch>`, `-`) is how you tell tuf/hip's discrete
  coverage from minix/hip's unified one.
- An out-of-memory failure on elite is a finding about the test's footprint when its log's `device
  memory at start:` line shows nearly all 4096 MiB free and no other GPU holder is recorded.
- `vendor idents: TABLE STALE` with `0 missing` is expected on elite, whose toolkit is older: never
  regenerate the table there. A missing name is a finding.
- A token reading is `<event>=<GPU holders>/<tokens>` (`opened=1/2` at the unit's start: another
  batch held one of two tokens). A nonzero holder count beside a launch out-of-memory is contention
  until the serial rerun says otherwise. `skip (no GPU token on <box>: <holders>; <n>s)` means a
  token did not come free in
  time (each holder is in the `<log stem>.gpu-tokens` file beside the log): nothing was tested and
  nothing failed. Report it like the lock skip, attributing it to the holders it names (a worker's
  batch, the GPU integration loop), never as a test failure, and do not rerun into it.

## 4. Coverage

The sweep is complete when every unit of its list was tested at `<ref>`: every unit of the header's
`lanes:` line, or, over the parts of a split one, every `known:` unit (less the policy units, when a
run says `policy units left out`). A unit was tested when
its row says `pass`, `fail` or `timeout` with `target` = `<all>` and `execution` = `forced`, and its
record names neither `vm-replaced` nor `suspended`. `slow` is 1 for the five backends and 0 for the
variants, whose suites have no slow part. Everything else is **uncovered**: no row, `skip`, `gate`,
`error`. The two rows of hip, and of cuda, never stand in for each other, nor does a green from a
wave's loop for any unit.

The next sweep is a week away, so every uncovered unit is a finding, with no age to wait for. For
each, give:

- its last covering row in the history (when, commit, outcome), by the same test, `pass` or not, from
  the box that runs it NOW, normalizing only the historical renames of the same box (`local` →
  `m4-max`, `rog` → `rog-nv`): it says how long the backend has gone without;
- the command that would cover it as a part of its own at `<ref>` once its box is back, with the name
  `known:` gives it (a bare `hip` needs both its boxes). Run it yourself only when the box came back
  while you were still at work, or when you are asked to; step 1's retry budget still holds.

For cuda, hip or multidev_cc also report the step-1 outcome for its box: woken and swept; machine
reachable but the configured guest or native Linux endpoint unreachable when the unit probed it; or
wake failed. A unit that ran before an endpoint vanished keeps its result. For WSL boxes, a vanished
guest also means the holder failed or was never asked for; a re-kick with `--hold` plus a rerun of
its units usually recovers it. For native Linux, check the booted OS and sshd instead. A failed wake
with settled `router-active=1` means the NIC was powered and listening but ignored the magic packet;
check the OS-specific WoL settings. With settled `router-active=0`, check the cable, box power, and
BIOS setting that keeps the NIC powered while off.

## 5. Report

Open with one line on the sweep itself: `<ref>`, when it started and ended (UTC), whether it is
complete, and each run's stamp. Whoever keeps the fleet's schedule records the sweep from that line
(`last_sweep_at`, `fleet-worker.sh schedule`), which this skill does not write. Then quote step 0's
refresh line unless it was a plain `REFRESH OK`, and step 3's schema line unless it was `as
described`.

Print a short summary: one line per unit (machine/backend, outcome, duration), preceded by a line
on what step 1 did if any box needed waking, and by each line of step 1's refresh that was not `REFRESH OK`. Then
either "no change since the last sweep" or the
specific new failures with the relevant log excerpt (the full log path is in the history row —
quote a few lines, do not paste the whole thing). Also include the skip-coverage
`result:` line and every `FAIL:`/`POTENTIAL:` claim (`joined ` ones for a split sweep), plus the report path —
these are the zero-coverage findings this sweep is the only channel for. Then list step 4's
uncovered units.

Outcomes are `pass`, `fail`, `skip`, `gate`, `timeout` and `error`. `gate` is tuf's and elite's: the
box was not up (`gate (<box> not up: <its status fields>)`), or answered its status and then not the
unit (`gate (unreachable)`). It is non-coverage, not a failure: report it with the status fields.
`error` means the harness could not put that machine's worktree on the commit under test, or lost
the connection or the device before the suite was judged, so nothing there counts as tested: report
it as notify-worthy non-coverage, not as a test failure. Read the box's `switch check:` line first.
`OPAM SWITCH BEHIND` is the cause: quote the package and commits from its log, and point to "A
switch that lags the tree's version floors" in OCANNL's `docs/agent-notes/build-and-test.md`. Report
`could not run` and `compared nothing`: those units ran unchecked. For any other `error` (or a `skip
(unreachable)`) on a GPU box, check whether the box restarted under it before diagnosing the
harness. For a native Linux box, inspect its boot history and journal (`journalctl --list-boots`,
`journalctl -b -1`) and report whether a reboot or suspend interrupted the lane. For a WSL box,
System event 1074 on the `-win` side inside the unit's window, from `MoUsoCoreWorker.exe` or
`TrustedInstaller.exe`, is a Windows Update restart, which takes the VM and its holder with it
(raise the 12 hours for an older unit):

    ssh rog-nv-win "powershell -NoProfile -Command \"Get-WinEvent -FilterHashtable @{LogName='System';Id=1074;StartTime=(Get-Date).AddHours(-12)} | Format-List TimeCreated,Message\""

(`minix-amd-win` for minix — those two, and the `-lan` aliases, are the Windows destinations;
`wake-lab.sh` names the one that answered when it kicked the box.)

Report a WSL update restart as such, name the active-hours values step 1 read, and file the fix as
re-pinning active hours on that box. If the script exits 2 at startup, no sweep happened: report
that as the finding and do not read the history file as though the run had completed. The two kinds
that come after testing (step 2) are the exception. Report every row the run recorded as for a
completed run, the stopped lane's own included, since it may have finished a unit (minix's hip)
before stopping, with any new failures among them. Step 4 says which units are uncovered there too:
a `gate`, `skip` or `error` row is uncovered as in any run, and a stopped lane adds its units with
no row.

## 6. Notify

Send a PushNotification ONLY if there is (a) a new failure or timeout, (b) a unit left uncovered,
(c) a skip-coverage `FAIL` (`joined FAIL:` in a split sweep), or a FAIL/POTENTIAL claim set that differs from the previous sweep's,
(d) a run record whose schema is not the one this text describes, or a refresh in step 0 that did
not say `REFRESH OK`: either says this run may have followed superseded instructions, and nothing
else notices, (e) malformed streak history, or (f) an `error` outcome, a script exit of 2, or a
launch refused in step 0: nothing was tested there, and it must not go silent for not being a
failure.
A `FAIL` notifies even when unchanged: it means some claim has zero execution coverage on every
backend, which must keep reaching a human until fixed; an unchanged POTENTIAL set stays silent like
an unchanged fingerprint. A complete sweep that is green, or red but unchanged, stays silent: a
notification with nothing to act on teaches its reader to ignore the next. Between the parts of a split sweep,
notify only on what cannot wait for the last one.

Do NOT fix anything, do NOT commit, do NOT run `dune promote`. However, create a task chip for each failure/finding that has a diagnostic. The task is to fix the regression if the fix is localized, file an ahrefs/ocannl issue if the fix would involve design work.
If the sweep script itself errors out (missing repo, cannot resolve the ref), report that as the
finding and stop, once step 2's `unhold` is done.

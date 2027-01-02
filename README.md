# ludics

A small collection of agent skills for landing work through review and running
delegation waves over an issue backlog across a fleet of machines. They are the lightweight,
skill-only successor to [ludics-classic](https://github.com/lukstafi/ludics-classic): no binary,
no daemon, just Markdown and shell loaded by compatible agent harnesses from their skill
directories.

This repository was named `ludics-lite` until 2026-10-28, when it took the `ludics` name and the
original project became `ludics-classic`. A `ludics-lite#N` reference anywhere here, in the
skills, the code or the history, is this repository's issue or pull request `#N`; a reference to
the original project's `ludics#N` or `gh-ludics-N` from before that date is `ludics-classic#N`.

| Skill | What it does |
| --- | --- |
| `ship-pr` | Land finished work: decide between a direct push and a PR, then carry the PR through automated review to merge, with a watcher that survives reviewer delays. |
| `wait-and-proceed` | Block a task behind another branch or PR until it lands, then continue. |
| `after-merge` | Right after a merge, brainstorm what the experience suggests about the codebase and route each idea to an issue, a task chip, or the bin. |
| `cross-coordinator` | Keep the waves of several projects going from one long-lived session: decide when each project gets its next wave and start it, set its share of the fleet, watch, and run the weekly pause. |
| `issue-planning` | Update the sequencing plan of one project, named in the call, in the private `self-improve` checkout: what is open, what waits on what, and what a wave can start now. |
| `issue-wave` | Run a wave with one coordinator per set of repositories, several waves sharing the fleet: pick issues from a sequencing plan, launch one worker per issue in its own worktree on a chosen box, and supervise the wave to full merge. |
| `ocannl-sweep` | Run the weekly OCANNL test sweep over every backend and box, whole or in parts as boxes come free, from the lab host, and report what changed. |

The `routines/` directory holds the prompt of the one run that events start, the CI-red triage
cloud routine. See [routines/README.md](routines/README.md).

Design decisions a wave takes without the maintainer in the loop are listed, one row each, in
`docs/design/decisions.md`, the ledger issue-wave's close-out adds to and each plan's
"Decisions taken" section reads.

The skills were extracted from a private repository with their full history. Its issues were
cloned here and the references in the skills renumbered to `ludics-lite#N`; the few remaining
`self-improve#N` references, and the ones in older commit messages, are that repository's pull
requests, which were not cloned. They are kept as provenance.

## Installing

Clone the repository and symlink each skill into `~/.claude/skills`. Symlinks rather than copies
mean a skill edited mid-session lands in this working tree and shows up as a normal `git status`,
so there is no separate sync step to forget.

```sh
git clone https://github.com/lukstafi/ludics.git ~/ludics
mkdir -p "$HOME/.claude/skills"
for s in "$HOME"/ludics/*/; do
  case "$s" in */.git/|*/docs/|*/lib/|*/routines/|*/scripts/) continue ;; esac
  ln -sfn "${s%/}" "$HOME/.claude/skills/$(basename "$s")"
done
```

The loop skips `routines/`, whose contents are cloud-routine prompts rather than skills, and
`scripts/`, which holds the lab script and the native-Linux bootstrap
([scripts/install-linux.md](scripts/install-linux.md)); neither holds a skill to link, see the
Routines and Lab script sections. It skips `lib/` too: that is the Python package the scripts
run through `scripts/py` (ludics-lite#403), reached from the checkout, never as a skill, and
`docs/`, which holds the design decisions ledger. Rerun the loop after adding a skill. The
preflight below refuses a box that lacks the link of a skill a worker needs (`worker_skills` in
`lib/ludics/fleetworker/farside.py`), and one whose link to any skill points elsewhere. Replace
any pre-existing real directory in `~/.claude/skills/` by hand first, and diff it against this
copy, since a divergent local edit may be a fix worth keeping.

These loops are executed, not just quoted: the fleet launcher's test suite extracts them from
this README, runs them against a scratch clone of the checkout, and preflights the result, so a
loop that stops matching the layout the preflight expects fails the suite.

Keep these `~/.claude/skills` links even on a Codex-only box: command examples use them as the
canonical script paths. The `~/.codex/skills` links below are additionally required for Codex to
discover the skills.

On a machine that runs Codex workers (see the Native workers section of `issue-wave/SKILL.md`),
also link the skills Codex uses into `~/.codex/skills`. The issue-wave coordinator's per-launch
preflight (`issue-wave/scripts/fleet-worker.sh preflight <box> --native-codex`) refuses to launch a
Codex worker on a box where these links are missing:

```sh
mkdir -p "$HOME/.codex/skills"
for s in ship-pr wait-and-proceed after-merge; do
  ln -sfn "$HOME/ludics/$s" "$HOME/.codex/skills/$s"
done
```

A box that runs the `issue-wave` coordinator itself under Codex, or plans there, needs those skills
discoverable too:

```sh
mkdir -p "$HOME/.codex/skills"
for s in issue-wave issue-planning; do
  ln -sfn "$HOME/ludics/$s" "$HOME/.codex/skills/$s"
done
```

On a machine that runs Antigravity (`agy` CLI or Antigravity app) Gemini workers, link the worker
skills into `~/.gemini/config/skills`. `fleet-worker.sh preflight <box> --gemini` and
`--native-gemini` refuse a box where these links are missing:

```sh
mkdir -p "$HOME/.gemini/config/skills"
for s in ship-pr wait-and-proceed after-merge; do
  ln -sfn "$HOME/ludics/$s" "$HOME/.gemini/config/skills/$s"
done
```

A box that runs the `issue-wave` coordinator itself in the Antigravity app, or plans there, needs
those skills discoverable too:

```sh
mkdir -p "$HOME/.gemini/config/skills"
for s in issue-wave issue-planning; do
  ln -sfn "$HOME/ludics/$s" "$HOME/.gemini/config/skills/$s"
done
```

An optional [stop nudge](ship-pr/hooks/README.md) works with Claude Code and Codex to
remind a session to consider landing finished work. It requires a separate hook
registration and deliberately stays quiet during common exploratory workflows.

## Fleet configuration

`issue-wave` assumes a fleet of boxes reachable over ssh, with one anchor box that holds the
lease and halt files. Every site-specific value is an environment variable read by
`issue-wave/scripts/fleet-worker.sh`; the header comment of that script is the authoritative
list. The ones you will need to set for your own fleet:

| Variable | Meaning |
| --- | --- |
| `FLEET_BOXES` | Space-separated fleet box names. |
| `FLEET_ANCHOR` | The box where the coordinator leases and halts live. |
| `FLEET_LOCAL_BOX` | This box's fleet name, if hostname detection does not recognise it. |
| `FLEET_HOSTNAME_MAP` | How hostname detection reads: space-separated `<glob>=<box>` pairs, first match wins. |
| `FLEET_BASE_REF` | The ref a worker's worktree starts from when a launch names no `--base` (`origin/master` by default). |
| `FLEET_SKILLS_REPO` | Path of this checkout on each box, `~/ludics` by default (the preflight fast-forwards it). |
| `FLEET_FLOTILLA` | URL of the flotilla status service, if you run one. |
| `ISSUE_WAVE_STATE` | Local state directory for each coordinator. |
| `FLEET_ANCHOR_STATE` | State directory on the anchor for the leases and halts; every coordinator must resolve it to the same directory there. |

The defaults encode the author's fleet and will not work anywhere else. The prose of
`issue-wave/SKILL.md` names that fleet too, along with the sequencing plan files and the
project the waves run over; its opening "Site configuration" section lists what to edit.

`ship-pr` assumes the [Codex](https://github.com/openai/codex) GitHub app reviews every PR: its
watch waits for that reviewer's rounds and its 👍 reaction is the approval gate. Without it, the
watch reports that no review is coming and the merge gate has only the build signal to read.
Before the push that opens a PR it also runs one local `codex exec review` of the branch
(`pr-review.sh local-review`), skipped where the Codex CLI is missing or not logged in.

Before every launch the coordinator's checkout of this repository, whose preflight is sent, and then
the target box's are fast-forwarded to upstream main; a dirty or diverged one refuses, never reset. That pull-side step is what
propagates merged skill edits to boxes that slept through the merge. A headless worker also
needs the box's CLI logged in: `claude auth login` for Claude workers (an expired OAuth session
cannot refresh headless, and `claude auth status` does not notice) and `codex login` for Codex
CLI ones. The CLI preflight proves both with a live call, not a status read. Every worker, native
or CLI, also needs the box's `gh` authenticated for a non-interactive ssh session (it pushes and
opens the PR with it): every box uses one fleet PAT (per-box `gh auth login` OAuth tokens revoked
each other), distributed as `~/.config/fleet/gh-token.sh` (`export GH_TOKEN=ghp_...`, mode 0600)
and stored in gh itself, `(. ~/.config/fleet/gh-token.sh; printenv GH_TOKEN) | env -u GH_TOKEN -u
GITHUB_TOKEN gh auth login -h github.com --with-token --insecure-storage` (a 0600 `hosts.yml`,
which ssh and tmux sessions can read where a keyring may not). No session exports it: a token in
the environment reaches every process the session starts, and dune recorded it in its build trace
(ahrefs/ocannl#1280, ludics-lite#567). The preflight checks that gh's stored token is the file's
(a session, or a CLI worker's tmux server, that exports a token is refused, ludics#588) and calls `gh api user` from
that session kind. It refuses a rejected token with the repair, which is also the rotation
procedure: replace the box's file from the anchor's, `ssh <box> 'f=~/.config/fleet/gh-token.sh; umask 077; cat > "$f.new" && chmod 600 "$f.new" && mv "$f.new" "$f"' <
~/.config/fleet/gh-token.sh` (a fresh 0600 file, swapped in), then store it in gh with the command above on that box.
It also asks git for github.com's HTTPS credential the way a push does (`git credential fill`)
and tries it against GitHub, refusing with `gh auth setup-git` when none comes back or GitHub
refuses it, and for a CLI worker it runs the probe again as a tmux session of the server the
worker would start in, whose environment the worker inherits.
Provider/model, launch transport and execution placement are separate choices. Both Codex and
Claude Code support their own native subagents in coordinator-created external worktrees, or
CLI workers launched with `--kind codex`, `--kind claude` or `--kind gemini` (Antigravity's `agy`, one
process per turn as codex). Only the CLI route provides
cross-provider delegation, and it can place the agent directly on the best iteration box.
Native workers use their runtime tools and a shared anchor board; CLI workers use the launcher's
tracked process lifecycle. See [Native workers](issue-wave/references/native-workers.md) for placement and
recovery, [native-claude.md](issue-wave/references/native-claude.md) / [native-codex.md](issue-wave/references/native-codex.md)
for each coordinator's worker channel and tool discovery, [cli-claude.md](issue-wave/references/cli-claude.md)
for the CLI worker lifecycle, and the explicit separate-conversation alternative.
[Execution reservations](issue-wave/references/executions.md) apply to fleet test/experiment runs
for either transport, including host-local CLI work, and coordinator integration. Agent residence
does not confer ownership, and an issue may reserve checks on several boxes. Measurement is
exclusive per box; correctness runs share a box up to its `FLEET_BOX_CORRECTNESS_SLOTS` (six on
mac-studio), a run-time count a worker takes around each batch with `execution slot`,
so a standing iteration record gates no agent's start (ludics-lite#160). Every run on a native
Linux box also holds a logind block inhibitor on sleep for as long as it runs - `execution hold --
<command>`, which `execution slot` runs inside and an exclusive measurement uses alone, as `execution
hold --request <id>`, inside which its runner's own slot runs (ludics-lite#480) - so another
session's `wake-lab.sh sleep` is refused by the OS (ludics-lite#317). The native GPU boxes take
measured counts: four on rog-nv-linux, of which two may hold its GPU (`FLEET_BOX_GPU_TOKENS`),
four on minix-amd-linux, five on tuf-amd-linux, of which three may hold its GPU (ludics-lite#316, #344, #391).
elite-nv-wsl takes three provisionally, an estimate: one may hold its GPU, since WSL's
bridge refuses more than about two GPU processes at once (#2399).
A batch declared `execution slot --cpu` takes a slot that may not hold the GPU, and on rog-nv-linux and
tuf-amd-linux may take a free one that may (`FLEET_BOX_CPU_ON_TOKENS`, #1981, #2018).
One slot of a box of three or more is the
short-batch lane, which only a batch declaring `execution slot --short` (ended at 1800 s) takes, so
full-suite legs never hold every slot (#1749). The
usual coordinator shape is two calls per execution: `execution run <reserve.json>` (reserve and
dispatch) and `execution conclude --from-run <run-dir> --request <id> --sha <sha>` (verdict, log and
checkout read off a `test-run.sh` record on the reserved box; `--from-bg-run <dir>` reads a
`bg-run.sh` directory instead). The reservation helper requires Python 3 on the anchor, and `execution slot` requires it on every
box that runs batches (the per-box preflight checks it).

## Routines

`routines/` carries the prompts of Claude Code cloud routines, today one: the CI-red triage that
`ship-pr` defers OCANNL master's trailing failures to. The cloud holds the live copy, and it is
synced by hand: [routines/README.md](routines/README.md) says how. Planning and the OCANNL sweep are
skills, `issue-planning` and `ocannl-sweep`, which a session starts; `scripts/age-check.sh` (Tests,
below) tells when one is overdue.

## The lab script

`scripts/wake-lab.sh` drives the home-lab boxes' power state: wake-on-LAN over the router's TR-064
interface and as a direct magic packet, sleep/hibernate/shutdown, a WSL kick or restart, and a per-box
reachability table. The `ocannl-sweep` skill calls it to wake the GPU boxes before testing
them. It installs the way the skills do, as a symlink, so an edit made mid-run lands in this
checkout as a normal `git status` (ludics-lite#31):

```sh
mkdir -p "$HOME/bin"
ln -sfn "$HOME/ludics/scripts/wake-lab.sh" "$HOME/bin/wake-lab.sh"
```

The fleet's MAC and LAN IP addresses and each box's current `kind_of` are the site facts that are
not tracked. They live in a file the
script sources at startup and refuses to run without, so a box that has not been configured says
so instead of reporting every machine as unknown:

```sh
mkdir -p "$HOME/.config/wake-lab"
cp "$HOME/ludics/scripts/wake-lab-hosts.example.sh" "$HOME/.config/wake-lab/hosts.sh"
chmod 600 "$HOME/.config/wake-lab/hosts.sh"   # then fill in mac_of, eth_mac_of, ip_of and kind_of
```

The WSL boxes are shared, and `wsl.exe --shutdown` is host-global — it destroys the whole VM, so
every session on that box dies with it. Anything that uses a box for a while therefore reserves it,
with an `flock` under `~/.local/state/wake-lab/` (`WAKE_LAB_LOCK_DIR` overrides the directory).
There are two locks per box, because "in use" is two different claims:

- `<box>.lock`, the **lane** lock — "no other lane runs on this box". A harness that is about to
  work on a box takes this one, for as long as it is working; `wake-lab.sh lock-path <box>`
  answers its path. The contract is only the path and a one-line holder description, so the
  reserving tool needs nothing installed from here. The path is answered on the lab host alone:
  the fleet's registry reads lane locks in that machine's directory, so where `FLEET_LOCAL_BOX` is
  not `FLEET_LAB_HOST` (default `mac-studio`), or is not set, `lock-path` prints no path, says why
  on stderr and exits 1 (ludics#504). `FLEET_LAB_HOST=local` means whichever machine asks, so a
  configuration the whole fleet shares must name the lab host instead: with `local` there, every
  box that has a name would answer.
- `<box>.hold.lock`, the **hold** lock — "this box's VM must not be destroyed". `--hold` takes it
  and the Windows-side holder carries it until `unhold`, which `wake-lab-idle.sh` asks for itself
  once a box in its care has had no use of its guest for a whole quiet period.

The holder itself is `wsl.exe -d Ubuntu -e sh -s <token>`: a shell reading its commands off the ssh
channel. It ends when that channel does, which is not something sshd can be relied on to arrange —
on Windows it exits without reaping the command tree, so a holder that never read its stdin was
orphaned by every `unhold`, one `cmd.exe` and two `wsl.exe` per lane (ludics-lite#192). The token
is this lane's identity: `--hold` declares the VM up only once the holder has said that token back
from inside the guest, which no `tasklist` reading can substitute for (both lab boxes already show
a `wsl.exe` with nothing of ours running), and `unhold` uses it to ask the VM whether that exact
guest shell is gone before it claims anything. `unhold` exits 2 when the holder had already died
under the lane — its results are suspect — and 3 when it could not leave the box demonstrably
free: a holder of ours survived both its channel and a kill by pid, or the box never answered. An
unverified release keeps its record, because the guest pid and token in it are the only things a
later `unhold` could finish the job with; run it again when the box answers. `unhold
--if-held-by=<text>` ends only the hold whose lock line reads so, and exits 4 with nothing ended for
any other, or when it cannot mark the release; over a holder that had already died it ends nothing
either, and exits 2. A second `--hold` over a running holder renews the line's `since`, so a caller that judged
a hold unused cannot end one that somebody has asked for since (ludics#1727).

`restart-wsl` and the power verbs take **both** and refuse the box if either is held, until the
holder lets go or `--force` takes it anyway. A lock file's line outlives its holder (the kernel
drops the flock when the holder dies, and nothing rewrites the line), so reading the files cannot
say whether anything is using a box. `wake-lab.sh status` asks the flocks instead
(ludics-lite#359): `lane-lock=` and `hold-lock=` read `held` when a destroyer would be refused
now, with the holder's line and its age under the box, or `free`, with any leftover line shown as
stale text. The probe is a non-blocking shared take on a descriptor of its own, gone as it exits,
so it creates and writes nothing and is safe beside a running sweep. `reservations=` counts the
active `fleet-worker.sh execution list` records naming the box and lists them; it reads `?`, never
0, when that registry could not be read. Holding both locks, `restart-wsl`, `--restart-wsl` and the
power verbs read that registry too and refuse a box an outstanding `measurement` reservation names
(ludics-lite#445): an exclusive timing run holds no lab lock. `--as=<request_id>` spares the
caller's own, an unreadable registry refuses, and `--force` skips the check with the locks. The
other direction is the registry's: a measurement is refused on a box whose lane lock is held. The OCANNL cross-machine sweep reserves each box's
lane lock for the length of its lane — on 2026-09-16, before any of this existed, a restart issued
mid-sweep destroyed both GPU boxes' VMs and cost that run both GPU units. The split into two locks
came later, on 2026-09-18: while one lock said both things, the sweep session's own `--hold` in
step 1 reserved the boxes against its own sweep in step 2, and three backends went uncovered.

That interlock spans two repositories, and neither side enforces all of it: the sweep takes the
lane lock itself, reading only which box an ssh alias belongs to from `wake-lab.sh endpoint-map`, so four
facts must stay equal across the two — the directory, the `<box>.lock` name, the box name that lookup yields, and a negative
one, that the sweep must never take or honour the **hold** lock. The first three fail open (the two
sides quietly stop meeting and the interlock is gone) and the fourth fails closed (a held box can
no longer sweep itself). `test-wake-lab.sh` compares all four against the sweep's own code. It
reads the revision a sweep runs unless it is given another — `origin/master` of
`${OCANNL_STAGING:-$HOME/ocannl-staging}`, since that checkout is often on a WIP branch — as
`tools/sweep.sh` plus the `tools/lab-map.sh` it sources, when its source line says it does, and it
runs the sweep's own `take_lab_lock` under a HOME of its own rather than rebuilding the path,
so the comparison is against the lock file that really appears. It then holds each side's real
lock and checks the other side's real behaviour, since a lock file without a live `flock` stops
nothing: a restart is refused while the sweep's own `take_lab_lock` holds the box, and the sweep
still takes its lane lock while that box's hold lock is held. The checkout is read strictly
read-only. Where it is absent, as in CI, the case prints a named `SKIP:` line that the summary
counts, so a green run says what it did not check. The sweep checks part of the contract from
its side at startup: `lab_contract_check` in ocannl-staging's `tools/lab-map.sh` asks
`wake-lab.sh lock-path` for each lane box and refuses the run on a mismatch, a refused `lock-path`
included, so a sweep started off the lab host ends before any lane does. That covers the
directory and the `<box>.lock` name for the boxes a run selects; the hold-lock fact, and the
behaviour behind the files, are `test-wake-lab.sh`'s alone.

`WAKE_LAB_HOSTS` overrides that path. Everything else stays here and reviewable: the common lab
lore in `wake-lab.sh` and the Windows/WSL lessons in `wake-lab-wsl.sh`, the router endpoints, the
ssh aliases and all of the logic. `wake-lab.sh --help` prints the common header, and
`--help`, `--list`, `lock-path` and `endpoint-map` are the commands that work before the host
table exists. The box names
(`rog`, `minix`, `tuf`) and the ssh aliases are the author's and are edited in place. The aliases
live in one endpoint map, `ENDPOINT_MAP` in `wake-lab.sh`: one row per box, listing each OS it can
boot (`linux`, `win`, `wsl`, and a `lan` route to Windows). Validation, `status`, the waits and the
WSL adapter all read that row, and a row that is incomplete (a Windows endpoint with no guest, a
half-renamed alias, a misspelt key) is refused before anything is sent (ludics-lite#314). `all`
and a bare `status` expand to the map's rows, so adding or renaming a box is one row there plus
its entries in the site file. `wake-lab.sh endpoint-map` prints the map as data, one line per box
(the box, then its aliases), and only for a map every rule passes; `fleet-worker.sh execution`
reads it to refuse a `FLEET_BOXES` roster naming two aliases of one box (ludics-lite#395), and to
find the lab box whose lane lock a `measurement` reads (ludics-lite#445).
`status` is the only verb with a no-box default, and `endpoint-map` takes none: every other verb,
wake included, prints the usage and exits 2 when no box is named, so a bare `wake-lab.sh` never
wakes anything; name the boxes, or `all`.

`wake-lab.sh boot-windows <box>` reboots a dual-boot box into Windows for one boot, with nobody at
the keyboard, and waits until its native Git Bash answers (`uname -s` `MINGW*`, `git --version`
`.windows.`); `boot-linux <box>` restarts it back into Ubuntu, or wakes a dark box into it
(ludics-lite#353). The selection is UEFI BootNext, from the one `Windows Boot Manager` entry in
`efibootmgr`'s listing: the firmware boots it once and deletes the variable, so BootOrder (Ubuntu
first) and GRUB are never written, and coming back needs no selection at all. Both verbs reserve the
box's lane and hold locks for the whole switch and refuse either held, as the power verbs do
(`--force` skips them). Both also run only under the caller's own exclusive `fleet-worker.sh execution`
reservation, named with `--as=<request_id>`. It must be an active `measurement` reservation on one
of the box's endpoints, which the registry keeps any later reservation on that host from joining.
Any other active reservation naming any endpoint of the box refuses them, since a native Windows
run holds no inhibitor and need not take a lock, and an unreadable registry refuses too. `boot-windows` also refuses a box with a run's sleep block
inhibitor, which the lab locks do not see. Each is a real reboot, so whatever is open in the box's desktop session closes with it: the
live witness on rog closed its Firefox and VS Code windows. They take exactly one box, and refuse one with no Wake-on-LAN NIC in the site file (tuf), since
what cannot be woken remotely cannot be recovered remotely. `boot-windows` also refuses, `--force`
included, a box found in Ubuntu or dark whose optional site-file row `boots_into` leaves `windows`
out, before any wake or reboot: minix, whose firmware ignores BootNext and whose Windows is
BitLocker-gated (ludics#613). A person boots such a box into Windows, and `boot-windows` then
reboots nothing. The wait prints a line per poll for up
to 15 minutes in all (`WAKE_LAB_BOOT_WAIT_SECONDS`, one deadline for the old OS going down, which
takes two dark polls in a row, the new one answering and its Git Bash) and ends in 0 (reached), 1 (refused, or back in a
known OS: the firmware ignored BootNext, or Windows came back) or 3, `NEEDS A PERSON`: nothing
answers, or the old OS still answers at the deadline after accepting the reboot, and only someone at
the box can tell Windows updates from a BitLocker prompt or a hang. The locks are held until then.
The Linux side needs root for exactly this, installed once per box as
`/etc/sudoers.d/50-fleet-boot` (mode 0440, checked with `visudo -cf`), with that box's entry number
and user:

```
lukstafi ALL=(root) NOPASSWD: /usr/bin/efibootmgr "", /usr/bin/efibootmgr --bootnext 0000, /usr/bin/efibootmgr --delete-bootnext, /usr/bin/systemctl reboot
```

The bare listing is for a box whose EFI variables are not world-readable, and `--delete-bootnext`
takes the selection back when the reboot then fails, so the box's next unrelated reboot does not
land in Windows.

To repair the Windows-side NIC settings, copy `scripts/enable-wol-windows.ps1` to the Windows box
and run it from an elevated PowerShell (`powershell -ExecutionPolicy Bypass -File
.\enable-wol-windows.ps1`); BIOS/UEFI Wake-on-LAN still has to be enabled separately.
`scripts/enable-active-hours-windows.ps1` is its counterpart for the other way an unattended lane
loses a box: it writes back the Windows Update active hours (`ActiveHoursStart=6`,
`ActiveHoursEnd=0` — the 18-hour maximum — and `SmartActiveHoursState=0`, or a `-Start` / `-End`
pair of your own, refusing a span Windows cannot mean rather than writing it), printing the values
before and after. Nothing re-applies those, and a feature update can reset them, which is what
`wake-lab.sh status` warns about; this is the one-step repair for that warning.

## Tests

For a ludics wave, ignored Python caches are listed in `.github/fleet-regenerable`
(`**/__pycache__`), which `farside-close` reads from `origin/main` automatically (additional
directories may still be passed with `--regenerable`).

**Before every push, run `scripts/preflight.sh` from the checkout.** It is CI's `lint` job — the
same command the workflow runs, not a reconstruction of it: shell syntax, the two-way mode rule,
shellcheck at error severity, the PowerShell parse, and the parse, prompt, jq-shape and
scratch-directory guards with their fixtures, and the jq version, about 25 seconds for the lot. A
step whose interpreter this box lacks (`pwsh` on the macs) is a named SKIP rather than a failure;
CI passes `--require-tools`, where the same absence is red. The `jq-version` step is the fleet's
jq minor, 1.8 (ludics-lite#508), and names the jq it found and where: another minor is a named
WARN that leaves the exit status alone here, and red in CI, which pins the binary
(`.github/actions/setup-jq`). `preflight.sh steps` lists what it
runs, `preflight.sh globs` the file list every sweep here is spelled from, and a single step runs
alone (`preflight.sh shellcheck`) while you iterate. `--as-ci` exports `GITHUB_ACTIONS=true` for
the run, so a refusal prints the `::error file=` annotation the lint job prints and every step
script sees the variable CI sets: a control that reads it by accident goes red at your prompt
instead of on the push (PR #275). `git add` a new file before the run: most sweeps read tracked files
only, and an untracked one that is not ignored is a named `head: WARN` (ludics#2184). The workflow calls this script for those steps, so the two
cannot drift, and `scripts/test-preflight.sh` pins that they have not.

It also runs CI's small-guards suites, as its *guards* (`preflight.sh guards` lists them), because
a skill-text edit can pass every lint step and still fail one (ludics-lite#553). With no step
named, the guards a Markdown edit can break — the prompt checker's two suites, on any `*.md`,
the checker and the live scripts they read — and `test-suite-foot.sh` on any `test-*.sh`, run when a
tracked file matching them differs from the merge base with `origin/main` (`--base <ref>` for
another; a base that cannot be resolved runs them), adding a minute or two. `--jobs 4` runs steps and guards side by side, with the same verdicts, in
about the time of the longest one (ludics#2124). `--guards all` runs every small-guards suite, `--guards none` none,
and a guard named on the command line runs alone. `scripts/test-preflight.sh` pins the guard table
to the small-guards job's steps, and each trigger to the `ludics` import closure of the code its
guard runs (`scripts/guard-import-closure.py`, #1540). A file a guard's suite only reads as text goes
in its row's `reads`, which make it due and owe no closure (#1625).

To iterate on a few cases of a `ship-pr/scripts/test-pr-review-*.sh` suite, name them:
`ship-pr/scripts/test-pr-review-watch.sh test_a test_b` (or
`SHIP_PR_TEST_CASES="test_a test_b" ship-pr/scripts/test-pr-review-watch.sh`; naming cases both
ways is refused) runs only those, in the suite's order, and closes with `SUBSET: 2 of <m> cases` —
a line a full run never prints — then, when green, `PASSED: 2 of 2 cases, a SUBSET of <m>`. A full
green run's last line is `PASSED: <m> of <m> cases` (#989), so a read of the log's last line
gets a count. A name the suite does not run is refused, and so is any subset
under `GITHUB_ACTIONS=true`, so CI always runs the whole suite; the full run before a push still
stands. `SHIP_PR_TEST_SHARD=I/N` is the one partial run CI takes (ludics#515): part I (0-based) of N
contiguous parts of the case list, closing with `SHARD: part I of N, <n> of <m> cases`, for a
workflow that runs every I of the N. A suite hands its arguments to `run_tests "${tests[@]}" -- "$@"`, and a call without the
`--` is refused, so a new suite cannot silently run whole when given case names. Every case `run_tests` is
given must already be a defined function, or the run is refused before any case: PR #415 defined a
case inside another case's body, which a full run reached but a subset could never select. Every
`test_*` function the suite defines must be on that list, or the run is refused by its name: PR #1988
added a case without listing it, and the suite passed without running it. A failed
case does not end the run (#809): `run_tests` runs each case in a subshell of its own, so a failure
is tallied, the cases after it still run and report, and the run closes with `FAILED: <n> of <m>
cases: <case>...` on stderr and exits with the first failed case's status. Nothing a case sets in
the shell reaches the next one; a case whose state the next case reads is declared `chained
<case>`, runs in the suite's own shell, and its failure still ends the run there. Inside a case,
`assert_*` ends the whole case on its first failure, so a negative control (`run-against-base.sh`)
shows only a case's first failing refusal; put one refusal per case (#1267).

To show that new fixtures FAIL on the base code — the negative control every issue-wave brief
asks for — run `scripts/run-against-base.sh <suite-path> [options] [suite args...]`. It makes a
detached worktree of `origin/main` (or `--base <ref>`) under `RUN_AGAINST_BASE_DIR` (default
`~/.local/state/run-against-base`: a base tree with its build can fill a quota'd `/tmp`, #1751),
copies the working tree's version of that suite (and of any file named with `--also`) over the
base's, runs it from the base worktree, and reports its exit status and
pass/fail line (its own refusals exit 125, never the suite's status); the worktree is removed and
pruned on every exit path, INT and TERM included. Its last line names the full commit it ran on, the
working tree's HEAD and state, and the exit status, and `pr-review.sh run-evidence` reads that from
the bg-run.sh run directory (the helper's header, *THE CLOSING LINE*; #2438). Whatever the suite left running is stopped
with it (its process group: TERM, then KILL after a grace). The suite gets the caller's exported
variables as they were, whatever names the helper uses itself (#2238), but for `BG_RUN_DIR`. Started with SIGINT ignored, as a
script's `&` starts a program, it refuses (125; #2108): the suite would inherit that and fail for it. It is a suite run, so wrap it in
`~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot` like any other, in your
transport's form (`executions.md`, *Which form a caller uses*).
`scripts/test-run-against-base.sh` pins it against a scratch repo; it takes section names, so a
mutant of one part runs that part's cases (`--list` prints them; #2183). The helper's options come right after
the suite path, in any order (ludics-lite#501), or before it (#1449); the first other word after
the suite path, and everything after it, is the suite's. There is no `--` separator in suite mode
(`--` belongs in `--command [options] -- <program> [args...]`): passing a bare `--` as any
suite's first suite argument is refused with 125 and prints the corrected command without `--`,
plus the `--command` form to pass a literal `--` or a helper option name verbatim (#1296, #1338).
An argument that is an absolute path to a tracked file of the checkout is refused too, in every mode,
with the spelling from the root: it would read the live file (#2431; the header has the closed boundary):
- `--also <path>` (repeatable) carries a working-tree file the suite changed with — a fixture
  library — into the base too; everything not named stays the base's.
- `--mutate <file> <sed-expr>` (repeatable) is the control for a change the base cannot
  discriminate: a tests-only PR, or new "still holds" cases beside the one that changed. It applies
  the expression inside the throwaway worktree, which without `--base` is a snapshot of the working
  tree (tracked files only: name a new file with `--also` too), so the live tree is never edited
  and an interrupted run leaves nothing to restore. A mutant, here and in either batch below, gets a
  `TMPDIR` of its own, removed after it, and is stopped, exit 123, when its processes hold more than
  8192 MiB between them (`RUN_AGAINST_BASE_MEMORY=<MiB>`, 0 for no limit; #2108). A
  PR whose change is entirely in tests uses mutants of the code under test, not the base, as its
  negative control.
- `--revert <commit> <path>` (repeatable; ludics-lite#765) is the A/B or necessity control: in
  the throwaway worktree (without `--base`, the same working-tree snapshot), `<commit>`'s own
  change under `<path>` is undone with `git apply -R`, so the run is the head with only that change
  undone. `<path>` is literal; a directory takes its subtree, and `.` at the root the whole
  commit. A fix spread over several commits is undone by naming each, newest first. A merge, a root
  commit, a commit outside the run's history, a path the commit does not change, a symlink or
  submodule change, and a reverse patch that a later change overlaps are each refused (125).
  `--revert` is for a committed change; `--mutate` for a mutant that is no commit.
- `--timeout <s>` (or `RUN_AGAINST_BASE_TIMEOUT`) stops a hanging suite's process group and
  reports the base as failing, exit 124: a hang is a valid negative control for a fix that ends
  one. With neither, only a spec's mutants are capped (below).
- `--tally <ERE>` (or `RUN_AGAINST_BASE_TALLY`; #779) names the project's verdict line: the
  result line shows the last output line matching it, and says so when none does, rather than
  show the last line (a runner's trace row, say). Without it, the last `<n> passed, <m> failed`
  line, else the last non-blank line. The project states its pattern; none is built in here.
- `--mutants <file>` (#779) is the batch form of `--mutate`: one `<file> <sed-expr>` per line
  (`#` comments and blank lines skipped, every line checked before any run), each run exactly as
  its `--mutate` would be, all from one commit (one working-tree snapshot without `--base`; the
  suite and `--also` files are copied as each run starts, so leave them alone meanwhile). It
  then reports, per mutant, `killed` with the lines it turned red (`--red <ERE>`, repeatable: any of
  them makes a line red, #2325; default `^(FAIL|ERROR)[: ]`; at most 10 listed), `SURVIVED` (the finding: no case saw it), or `refused`,
  a closing count, and the same as a Markdown table for the PR body, headed by the commit, whether
  everything was committed as the batch started, and the run directory; it exits 125 on any
  refusal, else 1 on any survivor, else 0. The header's BOUNDARY states the report's lines.
- `--mutants <spec>.toml` (#1622) is the same batch from a spec, so no task writes a mutation script
  of its own: exact `old` and `new` text, which must stand once in the file, instead of sed; several
  such edits, in one file or more; or plain paths as an earlier commit had them (old code, this
  head's tests). Each mutant names the test it must turn `red`. The tree with no mutant runs first,
  must pass, and is where every mutant is checked to apply, before any of them runs. A run that
  fails without the named red line (a build error, a filter matching no test), or that the timeout or the memory limit stopped, is
  `MISSED`, and exits 1 as a survivor does. `--build-failed <ERE>` (or `RUN_AGAINST_BASE_BUILD_FAILED`;
  #2411), repeatable, names the line by which the project's runner says a build failed: the verdict of a
  mutant that does not compile then reads `exit 1 (the build failed)`, in either batch, and nothing else
  changes. With no timeout given, a mutant is stopped after 5 times
  what the run with no mutant took, 60 s at least (`--timeout 0` lifts that; #2027). The closed list
  of forms, with an example of each kind, is the head of `lib/ludics/mutants.py`. A mutant's optional
  `args = ["<section>"]` replaces the command line's suite arguments for it (in the command form, all
  the words after the program): each distinct list has its own run with no mutant, and so its own cap
  and its own lines that were red already (#2238). With no suite arguments, a batch says as it starts
  that the whole suite runs for every mutant. `--mutants` itself goes before those arguments: after one
  of them it is refused, with the corrected command (#2325).
- `--check-mutants <spec>.toml` (#2238), in place of `--mutants` in the same command, applies every
  mutant of the spec, each to a copy of the run's tree, and runs nothing: exit 0 when all apply, else
  125 with every one that does not named, so a spec is right before it is pushed for a leg.
- `--jobs <n>` (#2183) runs up to `<n>` mutants of either batch side by side, after the runs with no
  mutant, which go side by side too where there are several (#2325), for the same verdicts in one table, whose rows then name the commit each ran against:
  `scripts/run-against-base.sh --jobs 4 --mutants <spec>.toml <suite-path> [suite args...]`. It goes
  before the suite path (or before the command form's `--`): after the path it is the suite's own
  word. The count is lowered, and the batch says so, to what fits the box's memory at the limit of
  each mutant, and the batch refused where not one fits, so a suite that needs little takes a lower `RUN_AGAINST_BASE_MEMORY` to go wider.

In the run's tree the copies come first, then the reverts, then the mutations, whatever the
flags' order. A plain base run warns when every file the branch changes is carried into it (#501):
it is then the branch's own run, not a control, and takes `--mutate` or `--revert` instead.

A project whose tests are not one executable file takes the **command form**,
`scripts/run-against-base.sh --command [options] -- <program> [args...]` (ludics-lite#765). The
same options come before a required `--` (before `--command` too, #1449), and everything after it
is the command's argv, run from the root of the run's tree with only the `--also` files carried.
A bare `<program>` is looked up on PATH. One with a `/` is a file of the checkout, and runs as the
run tree's copy (the base's runner runs the base); an absolute executable outside the checkout
(such as `/bin/bash`) is refused with 125 and prints the corrected invocation (`-- env <path>
...`, or `sh -c` when the path holds `=`) (#1296).
To run a suite under macOS Bash 3.2 in command mode, wrap the run in `scripts/run-bash32.sh`
(which puts `/bin` first on `PATH` and verifies `env bash --version` is 3.2 so `#!/usr/bin/env bash`
child scripts run under 3.2 too, #1385), or select `/bin` first on `PATH` (#1237, #1296):
`scripts/run-bash32.sh scripts/run-against-base.sh --command --also scripts/test-py.sh -- scripts/test-py.sh`
or
`env PATH=/bin:"$PATH" scripts/run-against-base.sh --command --also scripts/test-py.sh -- bash scripts/test-py.sh`
(bare `-- env /bin/bash scripts/test-py.sh` runs only the outer suite under 3.2 when Bash 5
precedes `/bin` on `PATH`).
The project names its own runner, so none is built in here. OCANNL, from a worker's
OCANNL worktree:
`~/ludics/scripts/run-against-base.sh --command --revert <fix-commit> <src-path> --timeout 3600 -- tools/test-run.sh run @test/<dir>/runtest-<name>`.
The helper cannot tell a runner's own refusal or a build failure from a failing test, so read the
output, and show the same command passing on the head.

A suite (or script program) that cannot start never ran, so a missing interpreter is a 125, not
the base's 126/127. Behind an env shebang the helper looks the program up only in two shapes,
`#!/usr/bin/env <prog>` and `#!/usr/bin/env -S <prog> [args...]`, with `<prog>` a bare name or an
absolute path (ludics-lite#459). Every other env form (`-i`, `-u`, `PATH=`, a quoted or relative
program, `--split-string=`) runs unchecked, and a 126 or 127 from it carries a note on the result
line that env may not have found its program.

A `*.py` suite runs the way CI runs it. A file under `lib/` (a `lib/ludics/tests/test_*.py` unit
file) runs through the base's `scripts/py` as `scripts/py -m unittest <module>` (`ludics.tests.test_x`
for `lib/ludics/tests/test_x.py`, the name CI's discovery gives it), so `lib/` is on the path with
no `PYTHONPATH` of yours, the >= 3.12 gate applies, and package and relative imports resolve. The
suite args go to unittest after the module name without any `--` separator: `-v`, `-k <pattern>`
to pick cases (repeat `-k` for OR, not pytest's `"a or b"`) — for example,
`scripts/run-against-base.sh lib/ludics/tests/test_bgrun.py --base origin/main -v -k test_every_form`
(or in command mode by fully-qualified test name:
`scripts/run-against-base.sh --command --also lib/ludics/tests/test_bgrun.py -- scripts/py -m unittest ludics.tests.test_bgrun.Parse.test_every_form`).
When unittest exits 5 (`NO TESTS RAN`, e.g. a `-k` filter matched nothing), that is refused with
125 and the corrected command rather than reported as a base failure (#1338). So is a run, in either
form, naming a test that unittest cannot load, a misspelled one say (#1622); through `scripts/py -m
unittest`, in either form, before any test runs (#2027). There too a red test that ended in an import
error tested nothing: the lines after the result line name each one, and say whether any other test was
red; the exit status stays (#2027; the header's *AN IMPORT IS NO TEST* says what is read). A `lib/`
file that discovery never runs (not `test_*.py`, or below a directory with no `__init__.py`) is
refused, and so is a run whose `scripts/py` never started an interpreter (125, not a base failure). A base older
than `scripts/py` falls back to plain `python3 <file>` and says so. A `*.py` file outside `lib/`
(`issue-wave/scripts/test-fleet-execution.py`, say) runs as `python3 <file>`, as CI's steps run it.

The scripts carry their own test suites (Python fixtures use `python3`; PowerShell fixtures run on Windows):

```sh
issue-wave/scripts/test-fleet-worker.sh
python3 issue-wave/scripts/test-fleet-execution.py
issue-wave/scripts/test-bg-run.sh
python3 issue-wave/scripts/test-cache-misses.py
wait-and-proceed/scripts/test-wait-for.sh
./issue-wave/scripts/test-windows-driver.ps1
python3 ship-pr/hooks/test-ship-pr-nudge.py
python3 ship-pr/scripts/test-pr-review-hostile.py
python3 scripts/test-workflow-reporters.py
python3 scripts/test-install-linux.py
python3 scripts/test-fleet-peers.py
ship-pr/scripts/test-post-merge-cleanup.sh
ship-pr/scripts/test-pr-review-lib.sh
ship-pr/scripts/test-pr-review-base-lib.sh
ship-pr/scripts/test-pr-review-base-drift.sh
ship-pr/scripts/test-pr-review-base-red.sh
ship-pr/scripts/test-pr-review-base-settle.sh
ship-pr/scripts/test-pr-review-base-verdict.sh
ship-pr/scripts/test-pr-review-base-pushless.sh
ship-pr/scripts/test-pr-review-checks-absent.sh
ship-pr/scripts/test-pr-review-rounds.sh
ship-pr/scripts/test-pr-review-merge.sh
ship-pr/scripts/test-pr-review-status.sh
ship-pr/scripts/test-pr-review-watch.sh
ship-pr/scripts/test-pr-review-reply.sh
ship-pr/scripts/test-pr-review-retry.sh
ship-pr/scripts/test-pr-review-budget.sh
ship-pr/scripts/test-pr-review-api-contract.sh
scripts/test-wake-lab.sh
scripts/test-wake-lab-idle.sh
scripts/test-wake-lab-linux.sh
scripts/py -m unittest -v ludics.tests.test_fleetworker_winwitness_staging.StagedScripts.test_staging_line_endings_on_the_first_checkout
scripts/py -m unittest ludics.tests.test_checkprompts_cli
scripts/py -m unittest ludics.tests.test_checkprompts_cli_checks
scripts/test-check-jq-shapes.sh
scripts/test-check-scratch-dirs.sh
scripts/test-check-parse-guards.sh
scripts/test-check-bidi-controls.sh
scripts/test-check-mkdir-claims.sh
scripts/test-check-ps-pipes.sh
scripts/test-preflight.sh
scripts/test-run-against-base.sh
scripts/test-py.sh
scripts/test-run-bash32.sh
scripts/test-run-suites.sh
scripts/test-suite-foot.sh
python3 scripts/test-python-shards.py
```

Four conventions travel with that list. Each is held by a scanner that reads line shapes — a
register lookup, a line regex — and not by a parser, so a green check says a line of the required
shape is present and never that the thing it stands for is true: text crafted to carry the shape
without the substance passes every one of them. That is the design (ludics-lite#75, where a table
parser drew thirteen rounds of edge cases and was replaced by a scan), so the conventions below
state what each check establishes rather than enumerate the shapes that would fool it.

**A `test-*` name is a promise to run.** `check-prompts.sh`'s fixture check walks `scripts/test-*`,
`*/scripts/test-*` and `*/hooks/test-*`, and of every `.sh`, `.py` or `.ps1` it finds there it
requires a line in this Tests section that is that path once an optional `python3` or `./` prefix is
stripped — the two forms the register itself uses — and an inline `run:` line on each platform
the suite needs: Ubuntu in `.github/workflows/skill-scripts.yml` and macOS in
`.github/workflows/macos-weekly.yml` for a shell suite (a macOS job in skill-scripts.yml does not
count, ludics#974), and for one under `ship-pr/scripts/` a run line in the `git-bash` job of
`.github/workflows/windows-git-bash.yml` (not merely on a Windows runner, which the PowerShell job
shares), while a `.ps1` goes to Windows on its extension and the two Ubuntu-only Python fixtures are the
ones named by path in the checker. The lookup is the section and not the block — any such
line anywhere under `## Tests` satisfies it, so the register above is where those lines are kept by
convention rather than by enforcement. The glob asks the filename, not the file, so it cannot tell a
suite from a helper that is only ever sourced: such a helper either earns the name by carrying its
own controls and being run, as `ship-pr/scripts/test-pr-review-base-lib.sh` has since
ludics-lite#212 (executed rather than sourced, it proves the round counter, the grace and the tip
move straight off the fixture rather than through a `base` run, and the refusals it owes its three
callers), or it must not be named `test-*`. The third option, a register line and two CI steps for a
file nothing executes, is a green step that tests nothing.

**Every `test-*.sh` suite is one brace group.** Bash reads a script by OFFSET while it runs: it
parses one command, runs it, and comes back to the file for the next one — so a file rewritten
while a run of it is in flight resumes the shell in the middle of whatever text now sits at the
offset it left off at. The suites here take minutes and an agent iterating on one edits it during
exactly that window; it has cost two runs of `test-post-merge-cleanup.sh`, which removed the
scratch root under live cases (ludics-lite#10), and four minutes on `test-fleet-worker.sh`, which
died at a line whose text was fine (ludics-lite#247). So every suite's body is wrapped in one brace
group — two lines at the top, `exit "$?"` and `}` at the foot, the body's own indentation
untouched — and `scripts/check-parse-guards.sh` refuses one that is not, over the same
`scripts/`, `*/scripts/` and `*/hooks/` globs the fixture check above walks, plus the non-test
scripts named in its `ALSO_GUARDED` list. The group is parsed whole before its first line runs, and
the `exit` means the shell never returns to the file for a next command; both halves are needed,
and the shape was chosen over a `main() { … }` with `main "$@"` at the foot precisely because that
one hands the shell back to the file after the minutes the run took. A suite that is also SOURCED
by a sibling takes the same shape: the `[ "${BASH_SOURCE[0]}" = "$0" ] || return 0` dispatch in
`test-pr-review-lib.sh` and `test-pr-review-base-lib.sh` ends the sourcing inside the group, before
the foot is reached, so the caller survives with the definitions it came for. The long-running
non-test scripts in `ALSO_GUARDED` (`fleet-worker.sh`, `bg-run.sh`, `wake-lab.sh`, `wait-for.sh`)
take the shape too, because they run for hours from the checkout a deploy updates (ludics-lite#437),
and so do `run-against-base.sh`, which runs a suite for as long as the suite takes, and
`preflight.sh`, which runs for minutes in the worktree being edited (ludics#2184), and
`run-suites.sh`, which runs its steps under `--jobs`. `plan.sh` and `peer-plan.sh` are held to it as well.
What corrupts such a run is a writer that rewrites the file in place, through its inode (`cp` over
it, a `>` redirection, `rsync --inplace`); a git fast-forward does not, since checkout replaces the
file and a running shell keeps reading the old inode. `test-check-parse-guards.sh` rewrites each
listed script in place under a running copy.

A suite that SOURCES a sibling library does it in a preamble ABOVE the `{`, and that is the one
thing about the shape that is not free. Bash binds the location `declare -F` reports for a function
when it PARSES the definition, so with the sources inside the group every definition in the suite is
parsed before the libraries are read, the libraries' bindings land last, and the ludics-lite#46
shadow guard — which compares each protected function against the file and line its owner recorded
— reads every suite function as still the library's: it refuses a declared `stub`, and it accepts an
undeclared shadow in silence, which is the case that guard exists for. Above the group the
definitions are back where they were. What may stand up there is what forks nothing (`set` lines, an
`export NAME=value` with no substitution) plus what the sources need — one
`DIR=$(cd "$(dirname "$0")" && pwd -P)` and the `source "$DIR/…"` lines — with a source last; the
window it costs is those few commands, and the file is whole before the first case runs. What the
check establishes is those line shapes plus one thing a line shape cannot say: with the wrapper
lines deleted the body still parses, so a `{` that some `}` midway already closed is refused rather
than certified by a second group carrying the required foot. It is still a scan — another
arrangement of braces contrived to satisfy all of it says nothing, and a `source "$DIR/test-x.sh"`
quoted inside a heredoc is refused though it runs nothing — and the `.py` and `.ps1` suites are
outside it, since python and pwsh read a script whole before running any of it.

**Scratch directories have one house shape:** `VAR=$(mktemp -d …)`, then directly under it
`VAR=$(CDPATH= cd "$VAR" && pwd -P)`, and the cleanup `trap` under that. What
`scripts/check-scratch-dirs.sh` has enforced since ludics-lite#214 is the adjacency of the first
two: the next code line after the allocation must be the resolution — in the same function, at the
same block depth, whatever that line would otherwise be — because a line that already ran with the
environment's spelling does not get the physical one retroactively. Only comments and blank lines
may stand between them, which is where the `/var`-to-`/private/var` explanation goes, and that is
what places the `trap` the guard never reads: above the allocation or below the resolution, never
between, with the house order below, where the reading order matches the running order. The rest is
convention. `CDPATH=` is optional to the guard — a bare `cd "$VAR" && pwd -P` passes, as two suites
here still spell it — and is there against a nonempty `CDPATH`, under which a `cd` to a relative
target prints the directory it found and puts a second line inside the substitution. The resolution
itself is matched by shape, the same name on the left and a `cd … && pwd -P` on the right with the
`cd`'s own target unchecked, so resolving the wrong directory into the right variable passes. The
alternative to resolving is inheritance: `mktemp -d "$TEMP_ROOT/x.XXXXXX"` under a resolved
`TEMP_ROOT` needs no line of its own, which is what lets post-merge-cleanup.sh's scratch directories
pass, while `"$TEMP_ROOT/cache/x.XXXXXX"` is refused — the component `mktemp` creates cannot be a
symlink, an intermediate one can. That is one component per assignment and not one per chain:
`A="$ROOT/cache"` is resolved by the same rule, so `B="$A/work"` and a `mktemp -d "$B/x.XXXXXX"`
under it walk as far as they like. A root counts as resolved for a scope when every assignment to it
there matches one of the shapes the scanner reads as physical — its `cd … && pwd -P` idiom, a
resolver function defined in the same file, a `dirname` of a resolved variable, or inheritance from
one — and at least one of them stands at control depth zero. Depth there is keyword depth, so a
`then` arm cannot certify while a line inside `( … )` still does, and a non-resolving assignment
disqualifies from any depth, though only one that opens its own line is in the table to do it. A
shape it does not read is no resolution to it, however physical the path: a bare `ROOT=$(pwd -P)`
after a `cd` is refused. Line ORDER is not compared, so a root resolved below the allocation
satisfies the guard while the allocation itself ran unresolved: resolving it first is convention the
guard cannot verify.

**`routines/*/SKILL.md` are Markdown prompts read by an agent, not shell scripts.** Nothing execs
the file and no shell parses it: `bash -n`, shellcheck, `check-jq-shapes.sh` and
`check-scratch-dirs.sh` all sweep `*.sh`, and `check-prompts.sh` reads a routine prompt as text —
its frontmatter, its row in `routines/README.md`, and the correctness-slot count where a file states
it. So a finding whose consequence comes from parsing the whole document as a program describes
something nothing does: a `: <<'X'` … `X` pair around a line does not swallow it, and a trailing
backslash on the line above does not join it to the next. Both were rebutted in ludics-lite#211, two
rounds apart. The boundary is the file and not the commands in it — the agent is told to RUN the
commands in those indented blocks, one at a time, so a command malformed in itself is a real defect;
what does not apply is the reproduction that needs bash to read the prose around it.

**A suite passes only from its foot** (ludics#925, after #917's post-merge cleanup runner). An
`exit 0` before the last case, or bash 3.2 ending a shell on an unbound variable under errexit with
an EXIT trap (it keeps the previous command's status), used to read as a green run with cases unrun.
So a flat suite sets `SUITE_AT_FOOT=1` just above its `[ "$fail" -eq 0 ]` and its EXIT trap calls
`suite_foot`, which turns a 0 without it into a FAIL line and exit 1; test-pr-review-lib.sh's
`run_tests` passes a case only once it returned and the suite only once its green count printed;
and `test-fleet-worker.sh` marks its foot for the section watchdog, marks the end of a section it
runs in a subshell, and fails a missing tmux or jq
under `GITHUB_ACTIONS=true` instead of skipping. Unlike the four above, this one is held by a run:
`scripts/test-suite-foot.sh` plants an early exit in a copy of every flat suite and requires the
failure, and refuses a tracked `test-*.sh` it cannot classify.

The Python shard runner (`scripts/run-python-tests.py`) reads its cuts from
`scripts/python-test-cuts.txt` by default (overridable via `PYTHON_TEST_CUTS`). Within one slot,
`--all` runs up to two shards at once (#1836). Read that limit with
`scripts/py scripts/run-python-tests.py --print-jobs`. Each child gets a fresh
`LUDICS_TEST_WATCHDOG` (#1401). The parent replays each child's combined output on stderr
in shard order after it exits and returns the first failing status in that order.
`test-python-shards.py` checks overlap, whole logs and the merge build's shared-red reader.
It also checks that `.github/ship-pr-merge-build` names every Ubuntu unit shard in
`skill-scripts.yml` and no other job. Update both files when the shard count changes.
`--modules` takes `ludics.tests.test_x` or the bare `test_x`, optionally with
`.Class.test_method`, and exits 2 before loading anything on a module it does not find (#1733).
Add `--jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)"` to run each module in a process
and under a watchdog of its own, side by side, with one report and exit status for all (#2279).
`--foreign-env`, which CI's shards pass, runs the tests under the settings an execution leg
forwards, each naming a box no fixture has, and under a `TMPDIR` that is a link, as on macOS
(#2035), and without the coordinator identity of the session you run it from (#2338): add it to
`--modules` to reproduce a shard that is red only in CI.
Every run fills one directory of compiled modules and names it in `PYTHONPYCACHEPREFIX`, so what
the tests start does not compile the package again at each start (#2276). A module is used only
while its source hashes as it did.
Every run refuses a temp directory inside a checkout, exit 2, before loading anything (#2117), and
says the kind, owner and age of the `.git` it found (#2338); a
module run by `scripts/py -m unittest` does not. Either way `ludics.tests` gives the tests a scratch
polling-budget directory in place of this box's.
It prints `--- <seconds>s: <module>` after each loaded module suite,
using a monotonic clock. A module's final class/module teardown is counted in the next module's
line, and the last module's in none. Imports and `load_tests` are excluded. All modules still
load before any tests run, with one shared result and the same failure exit. The fake-clock
case in `test-python-shards.py` pins loading order, class fixtures, continued execution after an
import error, and elapsed lines. Each run is delimited on stderr under its own token and ends with
its failing tests, one line each, which ship-pr's merge build compares a shared red by (#1536).
`run-python-tests.py --check-headroom` (and `test-python-shards.py`)
also scales each shard's recorded Ubuntu baseline total by `1.4` and refuses any plan that leaves
less than 30 s headroom under `LUDICS_TEST_WATCHDOG` (#1336). A module with no recorded time is
charged 5 s, and a shard without one must leave room for that charge too, so the first new module
in a shard does not turn the check red (#1632).

Run `scripts/py scripts/python-timings.py --recent 5` to check the cuts against five recent
green main pushes, or supply run IDs instead of `--recent 5` to repeat a sample. This reads
GitHub Actions via `gh` (with `--allow-escape-sequences` for job logs). A module's median is over
the runs that ran it, and each run whose modules differ from the checkout's is printed with the
difference: after a split, choose runs from after it. The report prints a replacement
`MODULE_TIMINGS` table of medians rounded to tenths, the changes, and the headroom verdict
using those same values. It suggests contiguous cuts for the same shard count, minimizing the
largest load, then the next largest and so on. It edits nothing. Exit 0 means the current cuts
pass, 1 means they fail even if the suggestion passes, and 2 means no usable report.
With `--stale` it prints only the modules whose record is far off CI's median, and the current cut
where it fails at those medians. `.github/workflows/recorded-times-weekly.yml` runs that weekly and
opens or extends one issue (#2192); its header says how a report over other records joins it.
There, exit 3 means that something is far off.

`scripts/py scripts/fleet-cut-report.py skill-scripts.yml --recent 10` (or `macos-weekly.yml
--recent 3`) does the same for the fleet launcher's rows (#1649): each row's p90 against its job's
cap, each section's p90, and the most even `FLEET_WORKER_TEST_CUTS` for as many rows. `--cuts` times
a list you propose, from the same runs. It exits 3 when a row breaks THE CAPS (`skill-scripts.yml`'s
header), and the weekly workflow above runs it for both files; its header says which jobs count. For
`macos-weekly.yml`, `--stale` also names each suite whose time is far off `MAC_SECONDS` in
`lib/ludics/owed.py`, by which `ludics.owed` packs the suites a Mac runs (#2239).

The GitHub Actions workflow in `.github/workflows/skill-scripts.yml` runs the shell suites and
shared Python fixtures on Ubuntu, on every push to `main` and, for the jobs its change reaches, on
every pull request. No job there
runs past 30 minutes, and the target is a p90 of 20 (the maintainer's decision on ludics#974): a
job over that is split, not given a higher cap. The fleet launcher suite and the hostile pass run
as matrices of `--shard I/N` rows, each one contiguous part of the section or suite list cut at
names the job sets (`FLEET_WORKER_TEST_CUTS`, `PR_REVIEW_HOSTILE_CUTS`), and the plain pr-review
pass is three jobs: parts 1 and 2, and the merge suite's. The macOS suites (the fleet's bash is 3.2) run weekly and on dispatch, in
`.github/workflows/macos-weekly.yml`, not per push: remote CI does not repeat what local runs
cover, and per merge the macOS coverage is the merging worker's own `scripts/run-bash32.sh` run of
every suite its change reaches (`.github/wave-brief.md`; issue-wave's SKILL.md, *The brief*).
`scripts/run-bash32.sh` prepends `/bin` to `PATH`, asserts `env bash --version` reports Bash 3.2
(refusing with exit 2 otherwise), and execs the suite so both the outer file and every
`#!/usr/bin/env bash` child script run under 3.2 instead of picking up Homebrew Bash 5 ahead of
`/bin` on `PATH` (#1385); `scripts/test-run-bash32.sh` pins it and its negative control. With
`--jobs N` it runs several suites side by side, one argument each, through `scripts/run-suites.sh`
(call that one directly on Linux): each has a log, an exit status and a TMPDIR of its own, and any
red one fails the run (#217). The weekly run is what
catches image drift and a suite a change reached unnoticed, and a red there opens an
issue, since `base` reads push runs only. When a PR dispatches that workflow, and that `merge` does
not wait for it, is in its header's *WHEN TO DISPATCH*.

**While GitHub is slow or down, a wave can judge the merged tip locally, in two legs** (ludics#964);
otherwise `main`'s push run is the verdict and no leg runs, since they repeat it and take longer
(issue-wave's `references/integration-loop.md` says when). `.github/integration-legs` declares them: `scripts/py -m ludics.localci --platform ubuntu` runs `skill-scripts.yml`'s jobs on a Linux
box and `--platform macos` runs `macos-weekly.yml`'s on a mac, several jobs at once. The runner
reads the workflow files themselves at the commit, so a step added there is run here, and a step
form it does not know refuses the leg before anything runs; `--list` prints the plan with what only
the hosted run does. Both legs' passes at the tip are the base gate's green without `main`'s push
run, and one's failure is its red (`lib/ludics/prreview/base.py`, *THE INTEGRATION LEGS*);
`lib/ludics/tests/test_localci.py` holds the live workflows to the runner.

**The Bash 5 record is CI's Ubuntu jobs** (#754): each suite's job in `skill-scripts.yml` runs it
under the Ubuntu image's Bash 5. So a PR cites, for each suite its change reaches, the job that runs
it: by name when the PR opens, with the run's link once that job is green at the head. A skipped job
ran nothing and is no record. `scripts/py -m ludics.bash5 <owner/name#pr>`, run in a clean checkout of
the PR's head, prints that table with the links, or prints none and names each suite whose job is
missing, skipped, still running, stopped or red (#2123). A pull request skips each suite job that no path it changes reaches
by the suite map (#938): `scripts/py -m ludics.cijobs --base origin/main` prints which, and
`lib/ludics/cijobs.py`'s header has the rules. A path it cannot place runs every job, as every push
to `main` does. `.github/workflows/suite-map-weekly.yml` checks the map weekly against a trace of those suites, and
opens an issue when a line misses a job or a suite could not be traced (#2036). Where a skipped job's suite is owed all the same (a new top-level directory holding
only Markdown, which the launcher's suite judges), dispatch `gh workflow run skill-scripts.yml
--ref <branch>`, which runs them all, and cite that run's job at the head. `pr-review.sh rerun <pr>` lists the head's runs and `rerun <pr> jobs
<run-id>` a run's jobs; `test-fleet-worker.sh --list --shard I/N`, under the workflow's
`FLEET_WORKER_TEST_CUTS`, names the sections of one launcher shard. No local Bash 5 run is asked
for: where `/bin/bash` is the only bash, a run under plain `bash` is a second 3.2 run. A local run
counts as Bash 5 only with `env bash --version` from the same environment showing 5.

This repository also declares a merge build
(`.github/ship-pr-merge-build`, ludics-lite#721): when `main` has moved since a PR's head and both
sides changed a `lib/*.py` path, `pr-review.sh merge` runs the package's unit tests on the PR
merged with `main`'s tip and refuses the merge when they fail, as the merge of #700 and #698 would
have been refused. Independently, when each side changed a file that `scripts/check-prompts.sh`
judges (that file's `guard-input` lines), it runs `scripts/check-prompts.sh` on that merge before taking any slot (#1826), and
`merge-build --recheck-only`, which a wave's worker runs before it asks for a confirm, runs it too (#2030).
`.github/ship-pr-merge-turns` makes this repository's merges take turns: each holds the fleet merge
lease from its read of `main` to its merge call, so no other `pr-review.sh merge` lands during its
build (#1921).
The shell suites, pyright, the rest of lint and Python clashes across different files stay with
the integration loop on `main`. Alongside the suites runs the `lint` job, which is
`scripts/preflight.sh` step by step: `bash -n`, shellcheck at error severity, the mode bits, the
PowerShell parse, the parse guard (`scripts/check-parse-guards.sh`, with
`scripts/test-check-parse-guards.sh` beside it), and the jq
shape guard (`scripts/check-jq-shapes.sh`, with `scripts/test-check-jq-shapes.sh` beside it), the
scratch directory guard (`scripts/check-scratch-dirs.sh`, with `scripts/test-check-scratch-dirs.sh`
beside it), the bidi control guard (`scripts/check-bidi-controls.sh`, with
`scripts/test-check-bidi-controls.sh` beside it), the mkdir claim guard
(`scripts/check-mkdir-claims.sh`, with `scripts/test-check-mkdir-claims.sh` beside it), the ps
pipe guard (`scripts/check-ps-pipes.sh`, with `scripts/test-check-ps-pipes.sh` beside it), the
silent setup guard (`scripts/check-silent-setup.sh`, its cases in `scripts/test-preflight.sh`), and the
hardware address guard (`scripts/check-mac-addresses.sh`, likewise). The three shell guards print their `::error`
annotations through one escaping helper, `scripts/gh-annotation.sh` (#1541). The first four were inline `run:` shell in that job until ludics-lite#123 (the parse guard became
a script of its own in ludics-lite#247, and preflight runs it as one more step): nothing
but a push ran them, nothing probed them, and the file list they sweep was spelled three times in
the YAML and a fourth time by hand in whatever buffer the next worker pre-flighted a push in. The suites
run on every push to main and on a pull request that touches anything but Markdown, or Markdown
those suites read (this README, whose install loops the fleet suite executes,
`issue-wave/templates/`, `.github/wave-brief.md` and the others that `FILES` in
`lib/ludics/checkprompts/suitemap.py` lists); two jobs run on
every head regardless, the lint and the small guards, so every PR's merge gate reads a verdict
rather than `ABSENT`, a prompt-only PR included. The small guards job gathers the prompt hygiene
check (`scripts/check-prompts.sh`) and the Ubuntu suites short enough not to deserve a runner of
their own. Every job's `timeout-minutes` is sized from measured runs, by the rule the workflow
states at its head (ludics-lite#474), since a green job that crosses its cap concludes with no
verdict.

The reporter and hostile-runner Python controls run on Ubuntu; the driver fixture runs on Windows.
ship-pr's shell suites run a third time under Git Bash, in the `git-bash` job on `windows-latest`
(ludics-lite#318): Windows is a supported platform for those scripts, and since the fleet's GPU
boxes boot native Ubuntu a fleet leg there costs a reboot. That job is its own workflow,
`windows-git-bash.yml`, run nightly and on dispatch rather than per push, since its suites take
close to two hours of runner time (ludics-lite#339); since ludics#515 the job is a matrix of rows,
each under 25 minutes, and the merge, cleanup and watch suites run in two `SHIP_PR_TEST_SHARD` parts each. A PR does not dispatch it by default; one whose change needs Windows
evidence (it fixes a Windows failure, or changes behavior only Windows exercises) dispatches it,
`gh workflow run windows-git-bash.yml --ref <branch> [-f suite=<fixture filename>]`, and cites the run.
To loop a flake there, add `-f case='<case> <case>'`, `-f repeat=<n>` or both to a ship-pr shell suite:
the repetitions run four at a time, each with its own verdict (ludics#2124).
Select `test_fleetworker_winwitness_staging.py` to run the first-checkout case against Git for Windows.
A red scheduled run opens an issue. Its first step proves the platform from
inside the shell the suites run in (`uname -s` is `MINGW*`/`MSYS*` and `git --version` carries
`.windows.`), every suite is gated on that proof, and the job's header names what it does not
cover and why. `check-prompts.sh` checks each fixture file against this command register and the
inline CI run commands on its required platforms, so a new shell or Python suite cannot silently
miss either Unix platform, nor a new `ship-pr/scripts/test-*.sh` its Git Bash leg. One suite
outside ship-pr owes that leg too, `issue-wave/scripts/test-cache-misses.py` (ludics#1550): its
`--agy` cases run `fleet-worker.sh` through `ludics.proc.run_tool`'s Windows launcher.
Platform-specific fixtures have explicit exceptions in the checker.

`check-prompts.sh` (since ludics-lite#403 a forward to the Python in `lib/ludics/checkprompts/`) is
the prompt hygiene check itself: every skill and routine `SKILL.md` opens
with YAML frontmatter carrying one `name`, equal to its directory, and one single-line
`description`, and every directory carrying a `SKILL.md` is named, in backticks, in the first cell
of a row of the README that indexes it — the skill table above, the routine table in
`routines/README.md`. That second half is a lookup, one fixed scan per directory, not a table
parser: it claims only that the name is written down as a row, not that the row renders, and it no
longer reads the other direction, a row that outlived its directory. The scanner it replaced drew
thirteen rounds of table-syntax edge cases in one review and reopened on every new rule
(ludics-lite#75). It also reads the relative Markdown links in those prompts, in the reference
files they delegate to — a routine's as well as a skill's — and in both READMEs: the path half of
a `.md` link has to exist relative to the linking file, and an anchor on it has to be the GitHub
slug of a heading in the target.
ludics-lite#260 cut the wave prompt into sections addressed by anchor — `cli-claude.md#close-out`,
`native-workers.md#placement-and-launch` and six more — and verified them by hand, once; a renamed
file or a retitled heading leaves such a link rendering as a link and landing nowhere, which is a
defect a reader finds and a test never did. This is the same kind of lookup as the index one, over
one fixed shape, spelled out in the header of the checker's `links` module: a parenthesized target directly after a
bracketed label, on one line, with no blank in it, a path half ending in `.md`, and the whole
target spelled in ordinary path characters. Anything else — a URL, a title after the target, a
site-absolute path, a bare anchor, a percent escape or other spelling it would have to decode, a
reference-style link — is not checked rather than guessed at. A link split across lines, in its
label or its target, is not checked either, and in the prompts and their reference files (not in
the two READMEs) it is refused, so a reflow cannot take a link out of the check in silence. What it
will not do is answer about the machine instead of the prompts: a path that
spells its way out of the checkout, and one that walks out through a symbolic link, are both
refused on the path rather than probed, so no file beside the checkout can make an outside link
read as resolving; and a path is checked against the spelling the checkout actually has, since a
case-insensitive filesystem — the macOS default, and these suites run on macOS and Ubuntu both —
resolves a link GitHub serves as a 404. There is no
block scope either — no fences, no HTML blocks, no comments — deliberately, and at a cost paid in
this very paragraph: prose that spells a whole link in backticks is read as that link, so
documentation of the syntax has to describe it rather than write one. The other direction of that
gap is the mild one: a heading-shaped line GFM would not render, inside a fence or a comment,
still contributes an anchor, which can accept a link GitHub would not resolve but refuses none. On the other side, a heading whose rendered text differs
from its source — inline link syntax, an HTML tag, a character entity — or which carries a letter
past ASCII, is one whose anchor it will not spell: it reports no slug and says so, rather than
answering with the source reading, which would refuse the right anchor and accept one GitHub never
creates. It also holds `ship-pr/SKILL.md` to `post-merge-cleanup.sh`'s own option register: every
option the helper's usage text lists is named, verbatim, somewhere in the prompt, and every
`--option` the prompt's fenced command lines pass to the helper is one that text lists. The text is
read by running the helper with no arguments, its usage error; the helper prints its listing from
the same one option table its parse loop reads, so a listing and a parser that disagree on an
option's value (ludics-lite#302) have no second copy to drift in (ludics-lite#332). Which
`--flag` in the prompt is the helper's is a line shape — a fenced line naming
`post-merge-cleanup.sh`, plus the lines a trailing backslash continues it onto — so a flag of `gh`
or of the test runner is attributed to nothing, and an option the prompt only discusses is held
from the listing side alone. ludics-lite#276 added `--regenerable` to the helper and to the prompt
by hand, in the PR that found the prompt's prose about the base-owner gate had been false through
two earlier PRs; the name being present is what this pins, and whether the prose around it is true
stays the review question it was. And it refuses a shell, Python or skill-text reader that compares
`bg-run.sh wait`'s WHOLE verdict line (ludics-lite#826): the verdict is the line's first word, and
#816's finished-earlier marker turned a whole-line reader red in CI. The Python readers go through
`lib/ludics/bgrun.py`, one parser with a shell form generated from the same table; the scan holds the
rest to that, over a fail-closed allowlist of comparison shapes its `verdicts` module's header lists
(an `==`/`!=`, a `test` `=`, a `grep -x`, an anchored grep, a `case` arm, each against an exact
verdict token). A green scan says no line of those shapes is there, not that every reader reads the
first word: a comparison of another shape is outside it. It also holds the two prose lists of the
fleet roster, the planner's box-name sentence and issue-wave's fleet bullet, to
`DEFAULT_BOXES` in `lib/ludics/fleetworker/config.py` (#853): each names every default box and no
other, read as the backticked names at parenthesis depth zero in the one sentence after a fixed
anchor, the allowlist its `roster` module's header states. And it reads the reference worker
brief template `wave prep` renders, `issue-wave/templates/`, with this repository's project part
`.github/wave-brief.md` (#1072): the template directory holds exactly the parts prep looks up;
every placeholder is a NAME prep gives that part; every `~/.claude/skills/`, `~/ludics/` or
tree-rooted path in a backticked span exists, as does the heading a `.md` path followed by
`, *Heading*` names; no line holds a step a PR retired from SKILL.md's *The brief*; and no part in
`shared/`, which every worker kind's brief renders, names a runtime (#1631; the lists and the
boundary are in its `brieftemplate` module's header). It holds every `SKILL.md` and
`references/*.md` to a word ceiling, one line a file in `scripts/prompt-word-ceilings.txt`,
each between a comment naming its file and a blank line so that sibling branches' edits merge
(#1732, #2190), counted as
`LC_ALL=C wc -w` counts (#1479): a file over its line, or with none, is refused, so a PR that
adds words cuts or moves others, or raises its line where the diff shows it. Its CLI suite — split across
`lib/ludics/tests/test_checkprompts_cli.py` and `lib/ludics/tests/test_checkprompts_cli_checks.py`
(where the link, verdict, suite-map, brief-template and word-ceiling probes live) — runs it
against scratch trees, one per defect (native Codex own-part placeholders without planning
parts among them), with the well-formed tree as the control. Preflight's `prompts` step and CI's
small guards run it on the checkout. That default run requires the word-ceiling register even
though an explicit root may omit it.

`check-jq-shapes.sh` is the jq shape guard, run in the lint job on every head over every
`*/scripts/*.sh` and `scripts/*.sh` in the checkout — the lint job's own file list, less
`ship-pr/hooks`, whose shell shells out to no jq yet. The trap is a property of jq and not of any
one script, so the one-file default it opened with printed "every capture( is bracketed" over two
dozen files it had never read. Two are excluded, named one path at a time rather than matched by a
glob that would also cover a file nobody has written yet: the guard itself and its fixtures, which
quote and write the refused shapes on purpose and would otherwise have their documentation of the
rule reported as a breach of it. An explicit argument is read whatever its name. jq's `capture`
yields ZERO outputs when its pattern does not match — not null — and a zero-output sub-expression
deletes the value that contains it rather than falling back to a default: a string interpolation
loses the string, an object loses the object, and inside the update expression of a `reduce` the
whole accumulator goes, so a fold over ten hunks returns null and the path reads as "unread" on a
patch that parsed fine. Nothing errors, so nothing catches it. Five such sites have been fixed
across three PRs (ludics-lite#84 three, #104 a fourth, #89 a fifth) while `[capture(…)] | first`
was documented only in prose beside one of them. The guard is deliberately grep-shaped rather
than a jq parser: comments are removed first, with enough shell/jq quote state to know a `#`
that opens one from a `#` inside a string (without that, comment text read as code, and two
comments could fabricate the wrapper a bare capture was missing); a line beginning with `|`
continues the line above it; a `capture` left dangling at the end of an expression — its argument
list on the next line, which jq accepts — is refused rather than followed, since a line-shaped
scanner cannot certify a wrapper it cannot see; and then EACH `capture` call in the resulting expression is checked against its own brackets
— the nearest `[` before it with no `]` in between, the `]` that closes that `[` by depth read
back immediately with the zero-argument `| first` or `| last` (`first(f)` answers with an output
of `f`, hiding the miss), and the capture alone inside those brackets — one capture, and no comma
at the wrapper's own depth, since a second element answers `first` when the capture misses. Per
occurrence rather than per expression, because an existential test certifies
`([capture("a")] | first), capture("b")` on the first capture's brackets while the second is
bare; and one wrapper per capture, because `[ ("a" | capture("a")), ("x" | capture("b")) ] |
first` returns the first match and discards a miss by the second exactly as if it had never been
wrapped. A call is `capture` with optional whitespace before its argument list, since jq allows
`capture ("x")`, and a bracket count that a regex character class unbalanced refuses, which is
the direction that asks for a rewrite rather than passing a bare capture. The issue's second proposed rule — refuse a
`test(` and a `capture(` on one expression, the #104 shape — collapses into that one, since what
makes the pair dangerous is the unbracketed capture and not the pairing; a pair that satisfies
the rule passes, and one that does not is refused with #104 named in the message.
`test-check-jq-shapes.sh` runs the guard against a scratch file per shape, with the passing shape
beside each as the control; against scratch checkouts that pin the default sweep's scope, where a
bad shape in a second scripts directory and in the top-level one must each be refused and the two
excluded files must not be read; and then against pr-review.sh as it stood before ludics-lite#89,
where it must still find the site that PR fixed (skipped on the depth-1 Ubuntu checkout, run on
the macOS one, which fetches the full history).

`check-scratch-dirs.sh` is the scratch directory guard, run in the lint job over that job's own
file list, `ship-pr/hooks` included. `mktemp -d` answers with the path as the environment spells it, and on macOS both `/var` and
`/tmp` are symlinks into `/private`, while every script here computes its own root with `pwd -P`.
Unresolved, one directory has two spellings, so an assertion comparing a script's output against a
scratch path stops matching in silence and the ones phrased as "this must NOT appear" pass over
anything at all. The one-line fix, `TMP=$(cd "$TMP" && pwd -P)`, was independently rediscovered
three times, because the absence of the line is not visible in the file that lacks it: a suite with
it and a suite without it read identically at the `mktemp` call (ludics-lite#208). The guard
refuses a `mktemp -d` whose result is neither resolved before its first use nor rooted in a path
the file already resolved — a child of a physical path is physical, which is what lets
post-merge-cleanup.sh's two dozen scratch paths under its canonicalized `TEMP_ROOT` pass without a
line each. A comment and a `trap` body are not uses: the first is where the resolution gets
explained, the second runs at exit. `test-check-scratch-dirs.sh` runs it against a scratch file per
shape with the passing shape beside each, against scratch checkouts that pin the default sweep's
scope, and finally against two of the suites that rediscovered the fix, each with its resolution
line removed, where the guard must find what their authors found by accident.
Its second rule (#1538) is the scratch-git one: a test that names git clears git's
repository-local variables first, since a git hook or `git rebase --exec` exports `GIT_DIR`,
`GIT_INDEX_FILE` ..., and a fixture's scratch-repository git then writes into the caller's
repository and index. #1426 and #1437 were two hand sweeps for the missing line. A `test-*.sh`
needs the exact `unset ... $(git rev-parse --local-env-vars)` line among its opening statements,
and below it the exact `export GIT_CONFIG_NOSYSTEM=1 ... XDG_CONFIG_HOME=/dev/null` line (or a helper
sourced from its own directory that has both among its own), a `test-*.py` the house
`--local-env-vars` loop as a top-level statement, and a unit module runnable by path a top-level
`import ludics.tests` above its guard, each above the first trigger. The header states the
accepted shapes as a fail-closed allowlist.
That `export` line keeps the user's own Git configuration out (#502), as `lib/ludics/tests/__init__.py`
does for the unit modules: the system and global files, and `XDG_CONFIG_HOME`, where Git finds its
ignore and attributes files whatever `GIT_CONFIG_GLOBAL` names. The guard does not ask a `test-*.py`
for it.

`check-bidi-controls.sh` (a forward to `lib/ludics/checkbidi/`) is the Trojan Source bidirectional
control guard, run in the lint job on every head over tracked UTF-8 text files (`git ls-files -z`,
skipping binary files with a NUL byte in the first 8000 bytes and non-regular entries). It refuses
literal `U+202A`–`U+202E` and `U+2066`–`U+2069` naming file, line, column and code point, warns
without refusing on literal `U+FFFD`, and passes source-level escapes such as `\u202e` (ludics#1404).
`test-check-bidi-controls.sh` exercises every refused code point, `U+FFFD` warnings, escaped forms,
binary/symlink/tracked-scope rules, and this checkout.

`check-mkdir-claims.sh` (a forward to `lib/ludics/checkmkdir/`) is the mkdir claim guard, run in
the lint job on every head over the tracked shell scripts and the string literals of the tracked
Python files. uutils's `mkdir` (Ubuntu's coreutils since 25.10) can report success to both of two
racers for one name (#921), so a `mkdir` without `-p` is no claim; the guard refuses each one
unless #968's noclobber create, `( set -C; : > FILE )`, opens one of the next two lines, or a
`# mkdir-not-a-claim: <reason>` annotation marks one reviewed site, on its line or in the comments
directly above. Test fixtures are not judged; an annotation that admits no site is refused. Its
recognised forms, a closed fail-closed allowlist, head `lib/ludics/checkmkdir/scanner.py`
(ludics#973): another safe spelling is the annotation's to admit, not the grammar's.
`test-check-mkdir-claims.sh` runs it over this checkout and over bg-run.sh with #968's noclobber
create taken away, where it must find the claim #968 converted; the grammar's cases, each beside
its refused control, are `lib/ludics/tests/test_checkmkdir.py`'s.

`check-ps-pipes.sh` (a forward to `lib/ludics/checkpspipe/`) is the ps pipe guard, run in the lint
job on every head over the tracked shell scripts, test suites included. An awk that exits at its
first match while `ps` is still writing kills `ps` with SIGPIPE once the process table outgrows the
pipe buffer, and pipefail turns that into exit 141 (#917 fixed the one instance). Every `ps` word
with a `|` after it is a site. It models no shell: a site passes only when its whole pipeline is
literal (no `$` or backquote outside single quotes, no process substitution, no backslash-newline,
no `-c` string or expanding heredoc, and no redirect but `2>/dev/null`, `>/dev/null`, `2>&1` and `>&2`) and each
later stage reads all its input: an awk whose program has no `exit`
or `nextfile` outside `END` and never mentions `ARGV`, `ARGC`, `SYMTAB`, `getline`, `close` or
`@`, `cat`, `cut`, `tr`, `uniq`, `wc`, or a `sed` with no `q`. Anything else takes a
`# ps-pipe-ok: <reason>` annotation, which admits one reviewed site; one that admits none is
refused. Its recognised forms, a closed fail-closed allowlist, head
`lib/ludics/checkpspipe/scanner.py` (ludics#926). `test-check-ps-pipes.sh` runs it over this
checkout, over a literal site with an exit added to its awk, and over the annotated sites of
#917's probe, run-against-base.sh, bg-run.sh and wake-lab-wsl.sh with their annotations taken
away, where it must refuse at the `ps`; the grammar's cases, each beside its refused control,
are `lib/ludics/tests/test_checkpspipe.py`'s.

`check-silent-setup.sh` is the silent setup guard, run in the lint job on every head and by
`test-fleet-worker.sh`'s section `section call listing`: a fixture step of that suite that discards
both its streams before a `(setup` ko hides why the setup failed, so it goes through `setup_step`
instead (#1100). It is one `grep` over that one file, and its header states the closed grammar.

`check-mac-addresses.sh` (a forward to `lib/ludics/checkmac.py`) is the hardware address guard, run
in the lint job on every head over every tracked file: a MAC address belongs in the untracked site
file (#2110). Its header states the closed form and the placeholders it passes, and it names a hit's
place without printing the address. The form's cases are `lib/ludics/tests/test_checkmac.py`'s; the
step's, a planted address included, are `scripts/test-preflight.sh`'s.

`test-fleet-worker.sh 'coordinator lease'` pauses a stale contender's process-start check until
a successor enters its lease mutation. It checks the refusal and both files in the successor's lock.
It also checks that help and usage errors preserve a live lease and that a named release frees
only that repository, with the same halt protection as a full release (#1857).

The `test-fleet-worker.sh` sections `execution assign`, `execution leg (windows, floor, close-out)`
and `execution tip-run` check the declared disk budget before placement and launch (#1856).
The `execution leg` fixtures also exhaust simulated disk space during main and control runs.
The `execution leg (gate)` section checks that a worktree leg reports its end while its
measurement window stays open (#1637). It also drains the slots before a queued leg yields
its worktree and retries, including on a box predating `--own-checkout` (#1744).

`test-fleet-worker.sh board` drives no-PR close-out through the real conclude CLI and registry
(#1123): passed and failed runs conclude their own standing record and finish the row, and a
repeated close writes nothing. The fixtures use payload files rather than accepting JSON in argv.
A leg's bound bg-run on its agent host closes its execution record, while the same path on both
hosts refuses before writing either the board or the registry (#1355).
The same section records a first native spawn, a native respawn and a CLI-to-native finisher
through `board spawned`, checking the recorded facts, the relaunch counts, launch-attempt ID replay
idempotency and the lease (#1264, #1294), and pins `board tally` replay idempotency, by `--turn-id`
or by the message file's name, and conflict refusal (#1342). It also drives `schedule` (#2055) with no
lease held: its keeper, a takeover, the anchor's lock, and that keeping it writes no board; and
`board times` (#2055) over a box's real batch log, with the gaps in it said.

`test-fleet-worker.sh` launch cases also pin `--standing`: a refused reservation leaves the
prepared worktree, starts no worker, and a retry cannot silently adopt an outstanding dispatch;
a start refused before `run.sh` concludes its reservation `not-launched`, while one after which
`run.sh` had run stays `LAUNCH UNKNOWN` with its reservation and record kept (#1023).
The `gemini workers` section reuses a worker name on one tmux socket across two state directories.
It checks status, launch exclusion, refusal to stop the peer, and recovery for an untagged session.
The supervision fixtures keep closing-reference reads on paginated GraphQL for gh 2.46;
package cases refuse partial closing populations and preserve the open-PR cap (#1189).
The `execution tip-run` section counts actual suite starts across direct loop credits, an
owed-run credit at a merge and a later affected tip. It checks the credited base-gate row.
The `wave kit` section checks that the review prompt carries the prepared task's scope and
that a confirm can clear a finding rebutted only in an inline PR reply (#1235).
The `execution assign` section distinguishes requests that need action, including missing branches
and noncanonical hosts, from full boxes and pending windows. It checks that a missing branch's
`ASSIGN ACTION REQUIRED` summary carries the request ID and the cure. Driver unit cases pin
first-try attention and the six-try backoff. A measurement without declared inputs must warn both
the coordinator and the assigned worker.
The suite runs its ~1000 assertions top to bottom in one shell, which takes about
sixteen minutes on CI's Ubuntu runner, twenty-four on its macOS one, and up to sixteen on a mac
shared with other workers. Arguments
narrow that, and while iterating they are the lever: each one selects every section whose name
contains it (`test-fleet-worker.sh unstick`, `test-fleet-worker.sh 'real checkout'`), `--list`
prints the section names, and an argument matching none of them is refused before anything runs.
`test-fleet-worker.sh --sections-calling log` (or `--sections-calling execution rebind`)
lists sections containing recognised verb calls without running fixtures. Its closed lexical
boundary is the header of `lib/ludics/fleetworker/suitecalls.py`; it expands `need_worker` and
`settle`, reads wrapper-array call sites, and refuses a query with no recognised call. The
"section call listing" cases and package unit tests pin this listing, including a calling
section omitted from a scratch map still appearing in the source-derived output.
`test-fleet-worker.sh 'execution slot pipeline warning'` runs only the advisory pipeline-warning
checks (warning count, batch output and last-stage status, pipefail and quoted pipes), with the
shared lease and one-slot testbox setup. It does not run the broader slot ownership, process,
deadline or measurement cases. `test-fleet-worker.sh 'execution slot'` still selects it with both slot sections.
The `execution leg (reports, owed record, failing lines)` section also checks that `owed-record` receives the main runner's on-box
record path, request ID and observed SHA only on a clean pass, plus the parser refusal and the
warning if publication fails, and that the main run's `run-report`, never the control's, gets that
path too (#1768). A failed main run gives the same path to `fail-lines` even as the only hook.
The `execution leg` section checks that a control runner returning 75 (slot refused) leaves a
clean worktree and a `NO CONTROL` verdict (#1858).
The "wave kit" section also prepares a shipped CLI brief without a wave-local common.md:
a project part absent at the stacked base comes from the default tip, and the brief retains
the explicit base origin (#1099).
It also checks that a sibling's prose mention gets a NOTE and that a closing keyword or the task's head branch still refuses (#1347).
Which sections (and which other suites) a change to a `lib/ludics` module reaches is that
package's map, *Which suites drive each module* in `lib/ludics/README.md`, which check-prompts
keeps naming only modules, suites and sections that exist (#718).
The setup the sections share (the shim CLIs, the scratch skills checkout, the scratch project repo)
runs whatever is selected, and a section that needs more than that, such as the coordinator lease
or a finished worker to read, takes it itself, so every section also passes when it is the only one
selected. Each section prints its elapsed time when it ends (`--- 37s: unstick`), and the tally its
total. A section, or the setup before or between sections, still running after
`FLEET_WORKER_TEST_SECTION_TIMEOUT` seconds (default 600; `0` or `off` disables the watchdog) fails
the run by its name: the suite runs as the child of a supervisor, in a process group of its own,
which the supervisor stops (TERM, then KILL five seconds later) before removing what the stopped
run left, its tmux servers and scratch tree. A hang then names its section instead of running on to
the CI job's timeout (ludics-lite#640). The `section watchdog` section proves it on a copy of the
suite with a planted stall.

`wake-lab-idle.sh`, run every ten minutes by a launchd agent on the machine that drives
`wake-lab.sh`, parks a box once it has stayed quiet for the seconds its site row
`idle_sleep_after_of` gives: a native-Linux box is put to sleep, and a Windows + WSL box is powered
down, the one state such a box is sure to wake from. Quiet is a fail-closed allowlist read from
`wake-lab.sh status` and a probe on the box: no reservation or lock, and on Linux no sleep block,
other user session or load, on Windows no logged-in user, other ssh connection, running WSL guest
or load. A WSL guest that a hold keeps up is quiet too while nobody uses it (ludics#1727): no lane
lock on any box, and no process in the guest but its own services, WSL's and the holder's, under one
hold for the whole period. The script then runs `wake-lab.sh unhold`, waits for the guest to stop and
powers the box down; a hold that must outlast its idle time needs a reservation or the lane lock. An
ssh session holding only the Claude desktop app's idle connection processes is not
counted (the script's header lists the forms). The action is `wake-lab.sh sleep` or
`wake-lab.sh down`, with its refusals. Each run also writes what it found to
`~/.local/state/wake-lab/idle/<box>.json`: the verdict, the reason, the quiet clock and the user
sessions, with the fields in the script's header, for a dashboard to read.
`test-wake-lab-idle.sh` pins the quiet clock, every busy signal and that file against a fake
`wake-lab.sh` and a fake ssh that runs the script's own Linux probe under a fake `loginctl`, `/proc`
and cgroup tree, and its guest probe over a `/proc` of its own; the Windows probe is PowerShell no runner here can run, so a fake answers in its
place.

`age-check.sh`, run once a day by a launchd agent on the machine that keeps the sweep's records,
tells when no session has run the slow sweep on a backend and box, or planned a project that has
moved, for more than ten days. It opens one issue, keeps its text current, and closes it when
everything reads fresh; what it could not read is listed there too, never taken as fresh. The script's
header has the installation, `scripts/age-check.conf` what is watched, and
`lib/ludics/agecheck.py`'s header what is read. `ludics.tests.test_agecheck` runs it whole against a
stand-in for GitHub.

`issue-planning/scripts/plan.sh` does the git steps of a planning run: it holds one project's plan by
a ref on the plans repository, publishes it, gives it up, and checks that this box serves what was
published (`lib/ludics/planclaim.py`'s header is the contract). `ludics.tests.test_planclaim` runs it
whole on two clones of a scratch origin: a second claimant, a lost claim, a race inside the push (a
`pre-push` hook, which runs once origin's refs are read), an answer that is lost, a hand edit, and a
served copy that differs.

`test-wake-lab-linux.sh` exercises native Ubuntu status, wake and power handling with the WSL
adapter absent, including the lab-lock columns (a held lock, a free one with a stale line, and no
file at all, with status leaving every file and holder as it found them) and the reservation count
from a stub registry reader, and the endpoint map: a fixture box added to a copy of the script is
probed from its row alone, and each incomplete shape of that row is refused with nothing sent, and
`endpoint-map` prints the rows with no site table and nothing for a map or row it refuses. It
also drives `boot-windows` and `boot-linux` against a stub box whose booted OS the stub's reboot
rewrites: the single BootNext selection read from the listing (never BootOrder or GRUB), both lab
locks held at the moment of the reboot, the refusal on a held lane or hold lock and none on a stale
one, the sudoers, inhibitor, ambiguous-entry and wired-NIC refusals, the `boots_into` row's refusal
(the example table's minix row among them) and its pass for a box already in Windows, and a Windows that never
answers ending in `NEEDS A PERSON`. It pins the no-box refusal too: a bare invocation and each
acting verb given no box print the usage, exit 2 and send nothing. And it pins `--wait`'s anchor
leg (ludics-lite#617): a box is all up only once its own non-interactive ssh to the anchor works,
a leg that comes up late is waited for, one that never does ends in `NOT all up` naming that leg,
and an anchor name that is not a plain ssh destination is refused before anything is sent. `test-wake-lab.sh` runs the WSL path against shim `curl`, `python3` and `ssh` on PATH, so it
touches neither the router nor the network. It pins the split above from both sides: that every
MAC the script sends comes from the sourced host table and that a missing, incomplete or
short-a-target one is refused before any router traffic (that no MAC is tracked anywhere in the
repository is `check-mac-addresses.sh`'s to hold). It also pins `--help` to the whole header comment,
which was a hard-coded line range that truncated silently whenever the header grew; that the WSL
kick reaches the Windows side through whichever of the two aliases answers, since after a cold boot
that is the LAN one; and that the polling loops honour a wall-clock deadline against slow probes,
which an iteration budget did not (`WAKE_LAB_WAIT_SECONDS`, `WAKE_LAB_WSL_WAIT_SECONDS` and
`WAKE_LAB_DOWN_WAIT_SECONDS` are what let the suite ask for a one-second one). It also pins what
holds a kicked WSL VM up, which is a `wsl.exe` on the Windows side and nothing else: `--hold`
spawns that holder as an unsized shell reading the ssh channel, never inside the guest, and the VM
counts as up only once that holder has said its token back from inside the guest. Its shim models
the holder as TWO processes — a client and a remote with a channel between them, and no reach from
one to the other — because the teardown defect it now pins (ludics-lite#192) is precisely a remote
tree outliving its channel, which a one-process shim ends by killing and therefore cannot express;
so the cases cover the guest shell ending on EOF, `unhold` observing that before it claims a
release, a leaked holder being ended by its recorded guest pid, and one that survives even that
leaving rc 3 rather than the sentence the issue was filed about;
and it pins the Windows Update active-hours warning together with its quiet path, since a check
that warned under the 6-to-0 window the boxes pin is one nobody would read. Finally it compares
the lab lock contract against the ocannl sweep's code where that checkout is present, as described
under [The lab script](#the-lab-script), and prints a counted `SKIP:` line where it is not.

`test-pr-review-checks-absent.sh` drives the build gate against a canned Actions API, one answer
per polling round, and pins everything the check list alone cannot say about a head. Exit 4 (no
verdict): a queued or running workflow — including under a green check from a sibling workflow — a
run that completed stopped-not-judged with nothing behind it, a green check with no Actions run
behind it at all, and a checkless head still inside `SHIP_PR_BASE_ABSENT_GRACE`, measured from the
fresher of the head's push and the PR's `updated_at`, never from the commit's date (ludics#2034), and
past that grace a head with no run and no check that the paths-ignore recognition below does not
clear — an Actions outage or a startup failure created no run (ludics#1658), which is no path
filter. Exit 3, naming the read: a head whose push does not read and whose absence only that clock
would settle, unless the PR's `closed_at` bounds it. Exit 1: a run
that concluded red without producing a check to be red, over a green, pending or stopped check
alike. Exit 0: green over a finished, judged run list; a checkless head in a
repository with no workflow at all, past the grace or, where neither the base nor the last merged
pull request shows another app's check, inside it (ludics#2023); and, for a head with no run at all, inside the grace or past
it, the absence once no workflow of
the repository can create one for it (ludics-lite#176): every `pull_request` trigger's
`paths-ignore` covers every commit from the PR's merge base up, every declared `push` trigger refuses outright — nothing about a
push event is establishable from these feeds, which is most of the recognition's reach given away
deliberately — and every other trigger is one whose run can never carry this commit as its head
(`merge_group` and `workflow_call`, and nothing else). The cases pin the
refusals as much as the recognition — a trigger with no filter, a source path in the range, a path
under `.github/workflows/` anywhere in it (a filter that moved mid-range), a workflow file at
either end of the merge that the repository's list does not carry (that list is built from the
default branch plus whatever has run, so it is no inventory of the merge context's files), a
workflow-directory response at the Contents API's cap, a listed workflow the advisory NAME would
once have skipped (those names have no ref, so they describe the default branch's copy and not the
one that runs here), an unparseable workflow, a `paths-ignore` item that YAML folds into the one
above it (#1930), an unreadable or truncated workflow list,
a PR whose base SHA or branch did not come back, a declared `push` trigger in any form, a base
that moved under the recognition (a retarget moves the evidence without moving the head), an event outside the inert list
(`pull_request_target`, the review events, `schedule` and `workflow_dispatch` among them), a base-side edit to the workflow (a
`pull_request` run uses the merge context's copy, so the two sides must be identical), and a
sampled merged PR whose check runs show a provider other than Actions, none at all, or more than
its page holds — each of
which leaves the grace to answer as it did before, while the named inert events do not block the
recognition, because none of their runs is created at this head; and that the question costs no read at all where it cannot change the answer
(a head that already has a run, or one already past the grace). A read that fails is exit 3, never a reassuring 0. The run fold
keeps the newest finished run per workflow and event. Push and dispatch keep their separate
checks and in-flight holds. For `pull_request`, `test-pr-review-merge.sh` pins #1831's exception.
On the same head the newer run of that workflow replaces the older run and its suite, even
while pending. The fixtures cover a reopened PR's green, red and wait, including #1107's queued
predecessor. A run whose red is
explained entirely by advisory jobs is not a red build signal, since those checks were dropped on
purpose. A check run is named for its job, not its workflow, so the fold drops one by its run's
workflow name too, matched through the round's run read by check suite (ludics-lite#785: a
cancelled `build` job of ocannl's advisory `github pages docs` held the gate as no verdict); that
is the one run read a red check list makes. Nor does a run still in flight hold the gate once its every unfinished job is advisory
(ludics-lite#500), and the cases pin each way that release fails closed: a required job still
listed as running, a run with no jobs yet, a jobs read that failed, a run with nothing unfinished
(between jobs), a required job that finished red or stopped, a job with no timestamp, and a job
list that changed inside the settle (`ADVISORY_SETTLE`, whose reason is at
`run_inflight_hold`). Each of those holds prints a `held` line naming the run, the
first job that kept the release from applying, and why (ludics#930: a hold that named no cause got
#862 filed against the wrong one), and each case pins its line. A run that completed `cancelled`
releases the same way when an advisory job of it was stopped and every other job passed
(`run_stopped_hold`, ludics#958: the macOS legs of `skill scripts`, cancelled at their cap, held
the gate as a stopped run and `merge --wait` reran it to a 7); a required job stopped, red or
unfinished, no advisory job stopped, or a job list that did not answer keeps the stopped 4, with
its `held` line, and `merge --wait` does not rerun a run it released. A red `merge --override` waived releases the run as a green job
does (ludics#862: a queued macOS leg beside a waived master red held `merge --wait` past an hour);
its controls are the run in another check suite, a second red nobody waived, and a waived name two
jobs share. The `needs:` boundary the release leaves is stated once, in
`SHIP_PR_ADVISORY_CHECKS`'s entry in `pr-review.sh`'s usage text. The list itself can come from
the repository (ludics-lite#530): `checks` reads `.github/ship-pr-advisory-checks` from the default
branch, and its lines, one ERE each, replace the default list end to end. Only a 404 that a
directory listing confirms counts as no file, since a token without Contents access to a private
repository gets a 404 too. A read or listing that did not answer is exit 3. A refusal, an
unconfirmed 404, a file with no ERE line, a line grep refuses and a line with a backreference
(which the join would renumber) are each exit 2, and a set `SHIP_PR_ADVISORY_CHECKS` skips the
read. Four cases pin `checks --settle` (ludics#1039): a red beside a sibling still running is
answered at once without it and, with it, waited out to a report of both reds (exit 1 either way);
a sibling that outlasts the bound is named on the line before the trailer; an all-green head gets
the same report and exit as without it; and `--settle` with no `--wait`, or a zero one, is exit 2. One case pins `checks --head`
(ludics#2341): the head given is waited for past the old one and judged, one that never shows is exit 4
naming both, and one pushed and then replaced is exit 5. Three cases run
`merge` over the recognition (ludics-lite#523): an absent head whose base
advances between the gate's read and the merge call, adding a workflow whose `paths:` cover the
head's diff, is gated again on the new base and refused (exit 4, no merge call), a moved base that conflicts with
the head is refused with the advice to bring it in (ludics#2341), and a base that
moved without touching what the recognition reads merges after that second read;
`test-pr-review-merge.sh` holds the merge loop's other outcomes of the re-read (no read for a
green, an unread base, a head that moved with the base), and a `merge --wait` that rides out the
gate's failed head re-reads (ludics-lite#795): six of them, each four attempts spent, then an
answer, merges; none ever answering is exit 3 only once the wait is spent, naming the failures; a
404 is exit 3 at once, and so, the negative control, is any failure without `--wait`; the round's
check-run and workflow-run reads ride out the same way (ludics#808: two failed rounds of either,
then an answer, merge; runs never answering are 3 once the wait is spent; a refused check read is 3
at once, and any failure without `--wait`). Every case drives a command, never an
internal function (ludics-lite#403): the gate through `checks`, the override's waiver through
`merge --override`, and the advisory list through what the gate then counts.
`test-pr-review-merge.sh` pins that `merge` reads the list too, and does not merge when the read
did not answer.

`test-pr-review-merge.sh` also runs `merge`'s build of the would-be merge commit (ludics-lite#611)
in a real clone of a scratch remote, whose path ends in the repository's owner/name: two heads whose
hunks are disjoint (the drift read says so) and whose merge commit does not run are refused with the
build's output (exit 1, no merge call), and the same layout whose merge runs merges; a base that
moved with no build input among the paths both sides changed merges unbuilt, and with no path
changed on both sides the config is read and nothing is built, and with a side that changed nothing
it is read and nothing is built either; a clash across paths only one side changed merges unbuilt
under the default trigger and is built and refused under `trigger any-input` (ludics-lite#635);
under `trigger always` that clash is built and refused with no path changed on both sides, a base
that has not moved is built and merges, a failing build there refuses, and a trigger word outside
the three is exit 2. If the base moves during the build (#1241), the suite checks the refreshed
candidate's two parents, the full-command fallback, the configured `recheck` and refreshed plan,
and a compiler refusal for two individually green changes. The retained build log and status are
checked for each built base on a refused refresh and for the single candidate on a stable base. Two
disjoint moves require two fresh verdicts, a second move that overlaps the PR refuses with both
retained build logs, and a third move exhausts the refresh limit (#1269). The suite covers lease takeover after expiry,
an unread tip, a retarget and a stale gateway resend. The compiler witness uses `cc` on POSIX. A repository without
`.github/ship-pr-merge-build` merges the clash unbuilt, as before; a failed build whose failure the
base alone shares (the same command on the base tip's tree, the merge's parents) is refused naming
`--override` and merges under a cited one, and one with a failure of its own beside that red is
refused under the override too, its extra line shown (#860). The same harness check with different
details and extra passing checks can be overridden, while a new failing check or an unmatched
literal line refuses (#1359). A shared failure where either build prints nothing (no nonblank line) is
refused under the override (#1382). Under a `comments *.ml` line, a
build input both sides changed, one side in a comment alone, merges with no build, and a code change
there on both sides still builds (#861); a line outside the config's
grammar is exit 2, an unread config exit 3 and a merge outside a clone exit 2 -- under `--wait`
before the wait, naming `-C`, while with no config it merges and with an unread one it waits (#944). Each build case then
checks the clone: its working tree, its worktree list and its refs are as they were. Under Git Bash
the merge build is POSIX-only by design, so the cases that would build (the clash, its control, the
single-side clash under `any-input`, the first `trigger always` case, the base-red cases, the two `comments` cases and the merge outside a clone) assert its refusal there instead
(exit 2, why the merge needed a build and where to run it, nothing built or merged, the clone
untouched; ludics-lite#515). `lib/ludics/tests/test_prreview_mergebuild.py` pins the grammar, the
glob boundary, the trigger's decision on the two sides, the remote match, a textual conflict, a
moved head, a build past its bound, an interrupted merge and a process the build leaves behind
(neither outlives the merge), a SIGTERM or SIGHUP during the setup's fetch (the git call is stopped
and the scratch removed) and a signal held across a step no signal may cut, the command's contract
(the two SHAs in its environment, HEAD's parents in that order), a shallow or a partial clone (exit
2), a sparse one (the merge is still built whole), a force-push over a head the clone already holds
(exit 5), the build's own git writes, under an inherited `GIT_DIR` too (kept in its scratch
repository), a command no exec takes (exit 2), a rename across the input boundary (a build input by
its other name), a log of any size (read bounded), and COMMENTS ONLY's reading (#861): a side that
changed a shared input in comments alone builds nothing, while code on both sides, a path no
`comments` glob matches, a language it does not read and a rename each still build, and `any-input`
needs code on each side. A merge re-armed on a candidate whose build passed takes that pass with no
slot, and one that failed, or whose base changed a file, builds again (#1723). `MergeRef` pins THE MERGE
REF (#1726) from GitHub's answers down: named jobs that passed on this candidate leave the rest command
or nothing to run, and the full command runs on every near miss (another merge or base tree, a run or
job that is not green, recent and alone of its name, a log that does not name one checked-out commit, an
unanswered read, a changed `.github`, a failure this box recorded or a history it could not read whole,
a plan with no verdict). `lib/ludics/tests/test_prreview_watch.py` kills a merge-build retention writer and checks that `watch` sweeps old staging, preserving fresh staging, locked staging, and
published evidence.
`lib/ludics/tests/test_prreview_commentonly.py` pins the comment reader's
allowlist: OCaml's nested and doc comments, strings, quoted strings and character literals inside and
outside comments, dune's `;` comments and strings, and each form it gives up on (read as code).
`test-pr-review-merge.sh` takes a green merge ref (#1726) through `merge` and the real `--jq` filters: to
the merge call, to a checkpoint's hold, and to a base that moves after it. It also exercises
`merge-build --plan-only` with an owed run before and after a record admits it, a config with no plan line, and a malformed verdict. The plan-only
unit case refuses any slot probe. `merge-build --recheck-only` (#1963) is run on a clash the plan would hide behind an owed run.
Its closing line (#2275), and `--plan-only`'s (#2402), is read back by `run-evidence` (`lib/ludics/tests/test_prreview_runevidence.py`),
as the line `checks` leaves above its trailer in a bg-run.sh log is (#2365; `lib/ludics/tests/test_prreview_mergeline.py`).
The lease takeover case checks that `merge` logs acquisition and acknowledged release around
the refreshed build. The two merge turn cases (#1921) check that the first build already holds the lease,
taken over from a dead holder, and that a merge with no build takes and returns it. The `Turns` cases of
`lib/ludics/tests/test_prreview_merge.py` race two merges against the real anchor script, and wait on a fake clock for the config's own lease after a passed build (#2407). `lib/ludics/tests/test_prreview_mergelease.py` also covers the read-only
lease preflight, including a box that rejects the directive, resolves another anchor directory,
is unreachable, or has recognizable in-flight ship-pr merge processes.

`test-pr-review-retry.sh` drives `retry`: the plain retry's classification, and `retry run
watch`, which addresses its run as
`owner/name#<run-id>` like every other subcommand and no longer resolves the repository from the
cwd (ludics-lite#74): a background shell that had started in another project's worktree awaited a
run id from this one, the read 404'd against the repo the cwd named, and the await answered about
the run. So a bare run id with no `-R`/`REPO=` is refused, and its control runs from a scratch
checkout whose `origin` names a third repository with the fixture answering `gh repo view` too —
both halves of the removed inference armed, and nothing read. The suite pins the other exits
against that refusal: a 4xx on the pair is an invocation error (exit 2) and a run that concluded
`failure` is still the verdict (exit 1), with an unanswered read exit 3 and a run still going at
the deadline exit 4. It pins the plain `retry`'s line between a GraphQL answer and transport too
(ludics-lite#422): a query-cost rejection used to be retried four times and reported as "the API
never answered". Each GraphQL body on the fixed-answer allowlist, verbatim from a real `gh` call
(an unknown field under `GraphQL: ` with its error's path, #707), exits 1 on its first attempt. A
`Could not resolve to …` NOT_FOUND (ludics-lite#663: a mistyped wave issue read as unreachable)
and the page limit (#707: gh's own commands print it with its path, which the allowlist missed)
are not re-sent either, exit 1 for a read and 3 for a write: their document ran, so another of its
fields may have landed. A gateway failure, GraphQL's execution failure and the near-misses
(another prefix, a path suffix where gh prints none, none where it always prints one, or one
outside the path grammar, a second line, stdout) still retry to exit 3. And gh refusing a
caller's own arguments (ludics-lite#452: `gh pr view 1 --json nosuchfield` sends nothing, yet was
retried four times to exit 3): each refusal on that allowlist, verbatim from a real call that sent
no request, exits 2 on its first attempt under both policies; its near-misses (a prefix, a suffix,
a second line, an unquoted field, a jq parse error, a terminal-dependent refusal) still retry to
exit 3. So does the same line from any command path off the API-only allowlist: an alias or an
extension, which gh hands every argument, or a built-in subcommand that runs git after a write
(`repo fork --clone`, `pr merge`), or `discussion`, which an older gh hands to an extension.
Cobra's `bad flag syntax` and `requires at least <n> arg(s)` joined the list from real calls
(ludics-lite#468). And gh
refusing an argument the script itself sends (ludics-lite#471: a gh upgrade renaming a field)
stops the whole command with exit 2 and one message naming the refused call, its field values
left out: the run await, a merge write, a reply, and `watch`, `merge`, `checks --wait` and `retry
run watch` run as processes against a gh stub that refuses every call, each exiting 2 after that
one call. `watch` used to hold its window blind and exit 3, the code that says re-arm.
`test-pr-review-merge.sh` holds the merge call's half: the script's own flags refused is exit 2,
and with the caller's flags forwarded after `--` the same refusal stays the ambiguous exit 3.

`test-pr-review-budget.sh` also pins the #1112 heartbeat diagnostic: successful `Complete job`
steps leave the verdict pending, incomplete steps leave the heartbeat unchanged, and step reads
stay inside the budget at one per job per heartbeat. Only retained pending checks with this
repository's GitHub Actions job URLs are read; step evidence never enters the verdict.

`test-pr-review-budget.sh` also pins unread hold state: exit 3 before any request or observer
sleep, while a hold that becomes unrecordable after a refusal still reports its write failure.
It drives the polling budget (ludics-lite#543) on a clock kept in a file
(exported as `SHIP_PR_TEST_CLOCK`, with the suite's `sleep` bridged to the Python), so the hold's
end, its probes and the pauses are exact and nothing sleeps. Every case drives a command, and the
hold that stands is read off the state directory. A call GitHub refuses on
quota is UNKNOWN (exit 3) and never merges. Its hold ends where the failing endpoint's own
`X-RateLimit-Reset` says (never `/rate_limit`), and every caller during the hold, `merge` and
`checks` alike, sends no request at all. A quota answer to the run await is exit 3, not the "no
such run" exit 2. A `--wait` waits the hold out and repeats the refused read only after a probe of
that endpoint answers; a probe that still finds the quota out sets the next hold from its own
headers, and a probe that answers still sets the backoff hold (a secondary limit on the refused
operation need not show on the probe's GET), doubling from the last one. A later refusal never
shortens a standing hold, a write never waits one out, a hold at the start of a `--wait` counts
toward its ceiling even when a preflight read met it, a standing hold makes `base`'s repository
resolution exit 3 rather than guess from the remote, a refusal landing during a probe survives the
lift, a dead holder's lock is reaped with nothing left aside, a GraphQL 200 carrying
exhausted-quota headers is quota, and a GH_HOST or a run's `-R` naming another host is refused
with exit 2 before any request (ludics-lite#551). A first hold the state directory cannot record
is an error naming it, with no resend, and a run that moves before any check row exists resets
the pause. A second build
observer of a PR is refused naming the first's pid before any read (the advisory list and the
merge body included), a dead holder is replaced, while one process probes an ended hold the
others send nothing, and a probe lock left without an owner is replaced after a second. A still queue backs
off from the interval to the build cap with nothing printed per poll, a moving signal resets the
pause, and a red still ends the wait at once. `test-pr-review-watch.sh` pins the same pause for a
review window, reset by a new head inside one state, and `test-pr-review-base-verdict.sh` pins it
for `base --wait`, with its one observer per branch. What no command reaches (lock_reap's race, a
run view's options before its id, the lift writing `quota-last` first) is in
`lib/ludics/tests/test_prreview_budget.py`. A transport failure (a 502) stays exit 3 with no merge and sets no hold.

`test-pr-review-budget.sh` also pins `rerun`'s recovery readers (jobs, failed jobs and log
tails): each sends nothing under a hold, and its read-only run wait sleeps until completion
or its ceiling, sharing the build observer. `rerun`'s cancel and whole-run (`--all`) forms
(#1484) send nothing under a hold either, and a cancel of a completed run sends nothing. A finite hold is slept through before a probe
and resumed read, with no request before the hold ends.

`test-pr-review-status.sh` drives `status` and `watch` against canned reactions, reviews,
comments and PR reads, and pins the mergeability that rides on every state line: a PR whose merge
commit GitHub cannot build says `CONFLICTS` on every state and never "the next move is yours",
GitHub still computing is not a conflict, a failed PR read cannot hide a 👍 and is `unknown`
(exit 3) only where the head SHA decides the state, one PR read serves a whole `status`, and a
`watch` that returns on a round prints the base-drift read on stderr, against the base branch's
tip, leaving stdout byte-identical to `poll`'s. It also pins the round's ONE observation
(ludics-lite#95): a watch round reads the comments, the reviews and the PR once each, publishes
them, and the state reported beside that round is computed from those same bytes instead of a
second read a second later — the comments and reviews feeds, the PR, and a new review's own
comments endpoint each drop from three reads a window to two, one for the state the watch opens
with and one for the round (the third PR read on a landing round is the base-drift read, a
different question). Three things the second read was carrying are pinned with it: the round
reads its head AFTER its feeds, so a push landing on the round's feed read leaves the item
classified against the new head rather than matched to the one it named (the ludics-lite#47
ordering, now a property of the round); a push landing AFTER the round's head read cannot
re-anchor the state to a head the round classified nothing against (the P2 rebutted in the review
of ludics-lite#84); and a round that did not answer publishes nothing, so the state read after it
reads the feeds itself, as does a `status` asked after the watch has ended. And an approval is
reported only over closed threads (ludics-lite#289): one with an open review thread under it is
`unresolved`, naming each thread, on the one GraphQL `reviewThreads` read that only an approval
costs; that read pages to the end, and a connection whose stated count leads its rows, one still
paging at the cap, a row that did not parse and a GraphQL outage are each `unknown` (exit 3),
never a clean approval. A 👍 from before the head arrived is not an approval of it (ludics-lite#418):
one the reviewer's summary row gives another commit, or, with no Completed row to give it the head
(ludics#2101), one not later than the head's push or whose push does not read (ludics#2034), is set
aside with no feed read twice, and the head's other evidence decides: `expected`, a live 👀's
`reviewing`, or `failed` under a Failed row on the head when the push dates the 👍 before it.
`watch` does not end on it as an approval. A clean round the app left without a 👍 is one (ludics-lite#439): the summary's
Code Review row Completed on the head, newer than the 👀, with nothing posted since the 👀, reads
`approved` where ocannl-staging#828 read `stalled` — and its controls read as before: the row
naming an older head, a findings review inside the round (before the row flips, as the app posts
them, or after), a row older than the 👀 or no 👀 at all, a spent 👀 under a pending request, and
a status cell or table outside the allowlisted shape; the comments are read before the reviews,
and an open thread under it is `unresolved`. A run the summary marks Failed is one to re-request
(ludics-lite#453): ocannl-staging#633's verbatim row on the head, with no review, no 👍 and nothing
said inside the run, reads `failed` (kind `run`) where it read `expected`, and `watch` posts one
`@codex review` and waits out its grace; a `@codex review` already on the head makes it
`run-again`, which `watch` surfaces unposted, as it does a request that did not post. Its controls
keep the old reading: another head's row, a 👍 since the head's push, a review of the head or one inside the 👀, a 👀
above the row, a request after it, and a row outside the observed shape. ocannl-staging#1347's
Completed row naming no commit (an em dash, its record's `commit_sha` null; ludics-lite#787) reads
the same `failed` run, and `watch` posts the one request for it; since the row names no head, its
controls add a row older than the head's arrival, an arrival that does not read, a record that
names a commit or another status, and a newer row naming one. An initialization failure
(ludics-lite#792), the git-ref shape or the missing environment, is split the same way: kind `git`
or `env` draws the watch's one request, gated as the stall's is (any 👍, a verdict for the head,
the request record, the write gate) and by `--no-nudge`, whose advice reads the same gate, and a request on the head before it makes it `git-again`
or `env-again`, handed back with its move (a new head, the maintainer); a request after it is the
round it asked for, due. The failure comment is not a round (ludics#824): a watch round whose
only items about the head are that comment, over a first failure, prints it for the record and
posts the request, where it used to end on it unposted. `test-pr-review-watch.sh` runs PR #277's two-head shape through a watch
(findings on the previous head scrolled past as NOT about head, the 👍 on the head above it), and
`test-pr-review-merge.sh` pins `merge` refusing on an open thread (exit 1, no flag bypassing it)
and on an unread connection (exit 3), with one read per merge attempt and gateway resend, so a
thread opened during either gap refuses the next write. It also pins the pre-merge read order
on a resend and exit 3 before any write when a built merge's live head ref has a null target.
Each allowlisted merge refusal takes its existing route, and a near miss of each answer stays
ambiguous with one merge call.
It also pins the commit-series scan (ludics-lite#296): each
commit message read with the body's filter, a quoted closing sentence warned about by commit and
line, a commit closing the PR's own issue silent, the series read after the gate and before every
merge attempt for the gated head (a base can move between attempts), a repeated finding printed
once and a lost one withdrawn, whatever the base and the merge method, and a capped, short or
unread series saying the scan did not run.
`test-pr-review-base-drift.sh` pins the other half: the drift count is anchored on the base's tip and never on the PR's `base.sha` snapshot,
which stands still on a conflicted PR. It reads the drift where `merge` prints it, every such merge
landing (a warning is never a gate), and what the read concluded off its printed contract: UNKNOWN,
`!!!`, or neither.

`test-pr-review-watch.sh` drives what ends a `watch` (ludics-lite#72), against a fixture that
answers the feeds in sequence across polls — the round a final poll catches has to be absent from
the round before it. The wait ends only on reviewer activity about the head being watched: a
review, an inline finding or a summary about another commit is printed on stderr for the record
while the watermark advances past it and the window goes on, with the same item about the head as
each case's control. An inline finding is bound by the commit it was WRITTEN against, since
GitHub migrates `commit_id` forward to the current head; an item with no commit association at
all, and every item when the head could not be read, is acted on rather than swallowed. Each exit
names what it ends on, from the machine-readable `items:` line `poll` ends with rather than from
the rendered headers — a reviewer body that quotes one of those headers is not an item, and a
summary is stamped by its footer rather than by a commit it mentions above it. Inline threads at one anchor — same path, commit, author and every location
field the row carries — render as ONE entry naming every thread id and printing every distinct
body under its own thread id, with one item on that index; the body is deliberately not part of
the key, because the reviewer duplicates a finding by re-writing it (on the round the issue was
filed on, grouping by body finds zero duplicates among 51 findings while grouping by the anchor
finds the four the issue counted). A different place — line, path, commit, position, a `side` or
`start_line` nobody enumerated, or a field this script has never heard of — stays a separate
entry, each difference with its own case, because a fold that collapsed unrelated findings would
pass every other case here. The anchor is rendered as the field the feed actually served — a line
number, else the diff `position` as `@12`, else `?` — so a row from the per-review endpoint, which
carries no line at all, no longer prints the unknown place as `:0` and no longer reads like two
findings at one line. The rest of that anchor is on the line too (ludics-lite#113), since the key
separates on fields the header used to omit: the range of a multi-line comment (`a.sh:36-40`),
`side=LEFT` on the deletion side, `start_side=` when a range ends on the other side, and `was=`
when GitHub has migrated the anchor forward since it was written — the sibling case asserts that
two entries the fold kept apart render as two distinct headers, the id aside, and that rows
agreeing on every anchor field still fold and print that anchor once. Every verdict that
says nothing came polls once more first, and re-reads the state behind that poll: a 👍 landing in
the same gap is reported as the approval it is rather than answered with the nudge that would
clear it, a state that moved otherwise makes the window quiet, and a read that did not answer
withholds the verdict for a transport exit instead of claiming the reviewer said nothing — including
when that changes nothing, so the extra poll is not proved by the hit alone — and the round it
finds beats the nudge it would have recommended. Under `--no-nudge` the advice runs the automatic
nudge's own reads (ludics#1623): each thing that would bar the post is named with its move, and no
request is advised over it. Whose head a request was is read off the head's push, with controls for
a commit dated ahead of it, one pushed long after it was made, and a push that does not read. The `expected` clock is here too: it starts no
earlier than the PR's own creation, runs from the head's push on an older PR whatever the commit's
date, and has no age while the push does not read, when the watch counts from its first sight. The connector's "About Codex in GitHub" block at the tail
of a review or comment body renders as one line (ludics-lite#358), with the findings above it
intact; each way out of its exact-text boundary (a near-miss opener, an unterminated block, text
after it, a second `</details>`, an inline finding, an opener quoted above the real block) has its
own case rendering the body as-is.

`test-pr-review-reply.sh` covers the two WRITING commands, which had no fixture coverage at all
until it (ludics-lite#76): every other suite drives a read path, and a double-posted reply is not
something a test may risk against the live API. One invocation answers a whole folded entry — the
composed body to the anchor thread, a one-line pointer to that reply into each duplicate — and
`resolve` closes every thread the same token names, an already-resolved one costing no write. A
token that is not a comment id or several joined by single `+` is refused before anything is
posted, and so is an unquoted body (the arity, not `${3:?}`, which would post its first word), and
so is a body that is one option-shaped word (`--help`, #1739) or an existing file's path (#2226),
from `reply` and `comment` alike. A failure MID-batch never says "nothing was posted" once the
anchor has landed: it names what landed and which ids to retry with, with the same failure at the
anchor as the control, and the write exits stay apart inside a batch — a 4xx rejected (1), anything
else ambiguous (3). The suite also pins where a write is ALLOWED to land (ludics-lite#92):
`resolve_repo` verified a cached repo against `repos/<repo>/pulls/<n>` and trusted the cwd-inferred one above it outright, and cached it,
so a bare `reply 7` from a shell in another project's worktree posted into that project's PR 7 and
remembered the wrong repo for every later call. The repo is now NAMED or refused — neither the cwd nor
the per-PR cache is a source any longer, and verifying either would not have made it one, since
`repos/<repo>/pulls/7` answers "this repository has a seventh PR" and every active repository does.
The cases run the writing commands from a scratch checkout naming a third repository with
`gh repo view` answering a fourth, as in `run-watch`'s control, and nothing is read before the
refusal; a checkout that really *has* PR 7 gets its own case, since that is the invocation a
verification could not fail on, and so does a bare number following a call that named a repo, which
is the ambiguity the cache carried across checkouts and sessions. The control is a named repo
writing from that same wrong cwd.

Four suites cover the other `base` — the one that answers "is the branch I am about to work off
green" — over one shared fixture transport, `test-pr-review-base-lib.sh`. The first three were one
900-line, 33-case file until ludics-lite#179, where "which suite failed" said only "base". Its
`reset_fixture` clears the per-key answers by name pattern (`FIXTURE_KEYS`) and refuses a pattern
that matches a name in scope before any case ran: in PR #419 the prefix `WORKFLOW_YAML_` matched
`pr-review.sh`'s own `WORKFLOW_YAML_FILTER`, and the settle suite went red for a reason it does not
test.

`test-pr-review-base-red.sh` is the red REPORT: what the command says once the answer is no
(ludics-lite#73). A red names the
failing JOB and the commit the red starts at, and the cases pin the claims that could be quietly
wrong: a first red commit is named only when a judged run under the streak was not red (a window
red to its end says the red may start further back instead), a run that was cancelled or is still
going ends no streak because it judged nothing, two workflow files sharing a display name keep
their histories apart, a jobs read that fails prints UNKNOWN and leaves the red standing rather
than reporting no failing job, and a green base spends no call on any of it.

`test-pr-review-base-settle.sh` covers what `base --wait` does when the tip has no verdict of its
own (ludics-lite#156, where a docs-only default-branch tip parked a wave's dispatch at the ceiling
while the plain read settled for the older green on it). The grace that separates "never coming"
from "not yet" runs from the first READ of the tip rather than from the end of the round that read
it — re-stamping it there spent a round of API latency out of the grace, which is how a
`--wait=301` over a 300s grace reached its ceiling seconds before the clock it was sized against,
every time. The ceiling's own arithmetic is pinned here too (ludics-lite#175): a `--wait` in the band
between the grace and one poll interval past it draws a loud line — it leaves less than one interval
of margin after the grace, which a tip that moves can use up — while one at or below the grace is a bounded peek that reports
no verdict, and a zero grace is outside the question entirely. The absence is then read per workflow: a run that EXISTS for the tip and has not
judged it — queued, running, or stopped — keeps the refusal because only that run can answer, and
so does a run in flight anywhere on the branch, which is judging a tree the tip contains (waiting
for it does better than settling: its commit becomes the verdict the tip then trails). What ends
the wait with no clock at all is the workflow's own push filter. Every commit the tip adds over
the judged one must change only paths covered by `paths-ignore` or only paths outside `paths`.
The snapshot cases cover a push sharing its list with `pull_request` by alias, an earlier rename
out of that list and a pattern the reader refuses (#1859). Per commit,
because a filter is evaluated per PUSH and a range that nets out to docs can still contain a push
that touched source; a push's diff is a subset of the union of its commits', so a range whose
every commit is ignored contains no push that is not. The path walked is the FIRST-PARENT one from the tip
down to the judged commit, and it has to really reach it: a commit's file list is its diff against
its first parent, so a merge reached through its second parent would hide, behind a docs-only
first-parent diff, everything the push carried — and after a force-push the judged commit is not an
ancestor at all, which `behind_by` says. The one filter read has to be the one that applied, too —
so no commit on the path may touch that workflow's own file (the refusal names the file and the
commit; an edit to another workflow is a path like any other, unless that workflow may owe the tip a
push run this read does not judge, #1951), and each commit's files are read across every page, since
that endpoint serves 300 at a time by default. The cases pin both directions
— a source file in the range, a source change reverted inside it, a workflow file changed inside
it, a judged commit that is not an ancestor, a merge reached through its second parent, a range
past the commit cap or only partly in hand, a file list of 3,000 (the most GitHub serves), a
filter pattern the translation does not carry, a workflow file naming no filter, a workflow with
no run history whose filter nobody read — each costing the grace rather than a settle, and the tip
re-confirm, since a settle for an older verdict must not be handed to a tip that moved under the
round.

Some cases across those suites are on the CLOCK — a retuned grace, a `--wait` ceiling, a delay
inside the fixture — and they went red on a loaded machine twice and on the Git Bash runner once
before settling into one shape, which the shared transport now writes down and provides: the grace
is spent by an explicit delay inside the first round's own reads (`spend_grace`), the fixture's
events land on counted rounds (`at_round` moves the tip and `runs_from_round`, ludics-lite#426,
changes a workflow's runs, both counted on the runs-feed read, which is one per round by
construction), and a case that has to reach a round ENDS its wait on an event there, with a
ceiling (`EVENT_CEILING`) that only a broken case reaches. Counting ROUNDS against a clock was the
trap, twice: a round launches a fixture and several jq subprocesses, so under load four happened
where five were counted on and a tip move landed on the wrong side of the grace (ludics-lite#169),
and on the Git Bash runner one round outran the `--wait=2` that was counted on to hold two
(ludics-lite#375). A case that wants to know how far a wait got reads `rounds_polled` rather than
elapsed time, and a case whose subject is the ceiling asserts only what holds however few rounds
fit under it. A case that needs a run of a given AGE has the fixture stamp it as the feed is read
(`aged_at_read`) rather than compute it from its own clock before the run, since the gap between
the two is load; and `delay_after_runs_read` puts wall clock between round one's runs read and
everything the round checks after it, which tells a clock taken before the reads from one taken
after. Executed rather than sourced, the transport runs its own controls over those devices — read
a `gh` call at a time, with no `base` run around them, since a control driven through the wait
loop would be on the clock itself.

`test-pr-review-base-verdict.sh` pins what the wait loop DECIDES (ludics-lite#93). A red at the tip is the
tip's own verdict and ends the wait on the round that saw it; a red behind an unjudged tip is the
fix-in-progress shape and keeps it, so both breaks — the red one and the covered-green one —
re-confirm the tip before they trust the read that reached them, and at the ceiling `NO VERDICT`
headlines instead of an older tip's red. The absence grace restarts whenever the tip MOVES, so a
merge landing after it has already elapsed is not declared green on the spot. A listed workflow
with no push run at all is ambiguous — dispatch-only, or a newcomer the tip just added — and what
separates them is the tip's own age, read off the sibling runs at the tip rather than off the
wait's observation clock (an unreadable timestamp holds nothing). A run that completed
stopped-not-judged does not speak for the run under it: the newest JUDGED run carries the verdict,
so a red beneath a cancelled one still stands and a green beneath one still covers the tip. A burst
under a push group that keeps one running run and the newest pending one (skill-scripts.yml's main
since ludics-lite#597) is the case that leans on that: the merges between the running run and the
tip's have only `cancelled` runs, none reads red or holds the wait, the tip's own run is the
verdict. Runs
that overlap because nothing cancels them (no group, or one keyed on the commit, as main's was
from ludics-lite#511 to #597) are read by creation, not by finish: the
newest finished run is the verdict, an older merge's red that finishes after the tip's green does
not displace it, and one that finishes while the tip's run is going is that merge's red. And
under `--wait` the tip is the question, so a tip read that failed is UNKNOWN rather than something
to wait through; without `--wait` the same failure costs only the "not the tip" notes.

`test-pr-review-base-pushless.sh` covers a default branch whose CI no longer runs on push
(ludics-lite#401). A workflow that ran on pushes and whose file at the tip no longer declares
`push` keeps its last push runs forever, so the fold would present a months-old green as the
base's. Such a workflow's push rows are now history, and the tip's verdict for it
comes from a NAMED source or not at all: a coordinator's integration record (a registry record
marked `"integration": true`, including a credited pass) concluded at exactly the tip (`fleet-worker.sh gate` hands them in
as `--integration-records`; the legs' case, for a workflow still on push, is here too), else the merged PR's
head run under the roll-forward rule — the tip must be GitHub's own signed merge commit of one PR
into this branch, with that PR's head as its second parent, and the retired workflow's OWN run at
that head a success with at least one non-advisory job that succeeded (the head's aggregate green
can be another workflow's, on a PR the retired one filtered out). The cases pin each source and its refusals (a direct push, a merge made
elsewhere, a PR that did not make the tip, a head that never built the workflow, a malformed
records file), the red and still-running heads, the verdict line naming its source, and the other
direction: a workflow that still runs on push, whose file the trigger reader refuses, or whose file
the directory at the tip confirms absent reads exactly as before, and a covered tip never reads its
workflow file. A read of the file the API refuses (401, 403, an unconfirmed 404) is UNKNOWN, and
so is a plain read whose tip read failed while a workflow is retired. The same suite covers a push
repository's tip whose own run is in flight over a window of cancelled runs (ludics-lite#308): it
reads pending, not "never judged"; under the opt-in `--interim` the merged PR's green head is an
interim green the verdict line names, plain and under `--wait`, re-confirmed against the tip; and
it is never the default, never asked over a red or a run in flight at an older commit, and never
more than a green (a direct push, a red head, a head that never built the workflow stay pending).
Under the gate's `--advisory-red` the interim judges by the repository's advisory list
(ludics-lite#659): a merged head still going only on jobs the list names, and an older run going
only on them with every other job passed, do not hold it; each holds it without the flag. A run
the list does not release says why, as `checks` and `merge` do: the run, the first job that kept
the release from applying and the reason (`run_inflight_hold`, ludics#930), on a note line of its
own for an older run and inside the source's line for a merged head's re-run; cases pin both.
A tip's run that finished while the source was read, or a tip that moved, takes the round again
at once, and the next round's feed decides: the tip's own verdict, or the new tip's (#426); at
most twice per call, so a lagging feed stops on three rounds with its note. The hold for a
workflow the tip may have just added ages the tip on the round's snapshot clock, taken before its
runs were read, never at the later moment the hold is checked.

Each workflow's page of runs is sorted on `(created_at desc, id desc)` before the fold
(ludics-lite#90), as `run_signal`'s feed has been since #83: two pushes to the branch inside one
second give their runs the same `created_at`, GitHub documents no order between them, and the fold
and the streak walk both keep whichever row they see first — so the verdict was decided by luck. A
tie now goes to the higher run id, the later allocation. Sorting each page rather than the
assembled rows leaves the report's per-workflow lines in the order the workflow list gave them.

The `test-pr-review-*.sh` suites share a preamble, `test-pr-review-lib.sh`, which sources
`pr-review.sh` for them and carries the reporter, the assertions, the state line's field readers,
the scratch-directory cleanup and the fixture `gh`'s argument parsing. It also puts a refusing
`gh` first on every suite's PATH and sets `GIT_CEILING_DIRECTORIES` at the suite's TMPDIR: a child
process (`bash "$HELPER" ...`) does not inherit a suite's fixture `gh` function, and one read a
real PR that way (ludics#939). A refusing `ssh` stands beside it (under Git Bash an `ssh.cmd` too),
since a merge case with no local anchor took a lease on the live one (ludics#2135).
The guard is on PATH before `pr-review.sh` is first sourced. It sends nothing, and `run_tests` fails the case during which a child called it, even when the case
swallowed the child's status. A case's background jobs are ended first however it ends: waited
for after a pass, killed and reaped after a failure. A read that did not parse
must refuse instead of rendering a plausible value (ludics-lite#89): the suites reach every site a
feed can break from outside, and the package's own tests break the rest by hand
(`lib/ludics/tests/test_prreview_readers.py`) — the preamble's `jq` shim that broke one named
program of the shell's (ludics-lite#179) went with the shell half of `pr-review.sh`, which left it
nothing to break. The guard reaches one library further out too: the base
suites' shared fixture transport is sourced after the preamble, so its own helpers were outside
the snapshot and a suite colliding with one of them — `reset_fixture`, say, which every case
opens with — was accepted in silence. `protect_library <file>`, called by such a library from
inside itself, extends the snapshot over what it defines, and a call that would add nothing is
refused rather than protecting nothing. It also closes the trap that bit twice (ludics-lite#39, #45,
#46): `pr-review.sh` and the preamble put their unqualified functions in scope, and a suite helper
sharing a name — a reporter called `fail` — silently replaces the library's, turning every
refusal's exit code into the reporter's. So the preamble snapshots the function table when it is sourced, and
`run_tests` refuses, naming the function and where the suite redefined it, any library function
redefined without a `stub <fn>` declaration, and any declaration the suite never honoured. No
fixture suite declares one any more: a stub of an internal function cannot judge a subcommand
served by Python, so the merge, gate and drift suites drive `merge` and `checks` black-box
(ludics-lite#403), and the guard's own controls are what still exercise the declaration. It also carries `retune`, for
the constants `pr-review.sh` reads from the environment exactly once, when it is sourced (`GRACE`,
`STALL`, `ROUND_GAP`, `ABSENT_GRACE`, `CHECKS_INTERVAL`, …): a case that needs a different clock
cannot pass `SHIP_PR_REVIEW_GRACE` to it and has to assign the constant, and the restore is the
part that gets forgotten — a constant left retuned leaks into every case after it, which is a wrong
result rather than a failure. `retune GRACE=1` remembers the value as sourced, refuses a name the
script does not set, and `run_tests` puts every one of them back when the case ends (an isolated
case's die with its subshell; a `chained` case's are restored). Run directly,
`test-pr-review-lib.sh` is its own suite: throwaway suites that source it prove the guard refuses
what it must and passes what it must, and a pair of cases proves a retuned constant is restored for
the case after it. A control there has to be *shown* to fail, and the way to show it is to copy the
file and `pr-review.sh` into a scratch directory, revert the fix in the copy, and run the copy —
the tracked file is never touched, so an interrupted session leaves the repo clean. The copy may be
named anything (the file derives its own name rather than spelling it) and needs only `pr-review.sh`
beside it; the last case runs a renamed copy for real, so a name spelled instead of derived breaks
the suite rather than the next person's mutation (ludics-lite#101).

The fixture suites pin the gate's logic against canned answers, so the shapes those answers imitate
are a belief the suites cannot check — a renamed field, a changed default ordering or a new
conclusion string leaves every fixture green and the gate reading a head wrong (ludics-lite#41).
`ship-pr/scripts/pr-review-api-contract.sh` asks this repository's own live API the same questions,
one jq read per belief, and reports each on its own line (`ok`, `MOVED` with the filter and the
read, or `skip` with the reason it cannot be checked here), so a failure localizes to the field
that moved; its exit code separates a moved belief (1), an addressed endpoint answering 4xx (4) and
a read the token was refused (7) from the API not answering or throttling (3), and the reporter
files everything but the last, naming which: the fields `run_signal`, `build_checks`, `run_jobs` (both advisory job reads), `pr_head_read`,
`warn_base_drift` and `status_state` index; the workflow file `Base.push_trigger` reads under
the raw media type (the base64 envelope arriving instead would cost every paths-ignore recognition
silently); the newest-first order of `actions/runs`; the two feeds `base` reads and nothing checked until
ludics-lite#90 — the workflow list (`actions/workflows?per_page=100`: the id and name the fold
groups on, the path the filter read asks for, and that this repository fits the single page) and
the per-workflow, branch-and-event runs page (`actions/workflows/<id>/runs?branch=&event=push`: the
eight fields the fold projects, `.id` among them since #81, that the `branch=` and `event=` filters
really filter, and the newest-first order that makes `per_page=10` the newest TEN runs and not ten
arbitrary ones); the status,
conclusion, mergeable-state and review-state vocabularies; that a merged PR's `.base.sha` is a
snapshot standing behind the merge's first parent (anchored on #53); an open PR's mergeability and
clock fields, read on every open PR of the list's first page and on the long-lived draft #832
(`CONTRACT_OPEN_PR`, never merged), so they are checked on a day nothing else is open, and a closed
or ready anchor is a MOVED naming it (#825); and the reviewer feeds' shapes
(the `[bot]` suffix, the `+1` approval, `COMMENTED` rounds, the summary tag, 30-per-page
pagination) anchored on #39; and, over the newest 60 merged PRs, that every summary Code Review row
is a shape `status_state` reads (Completed, Failed, Running), that its Review trigger cell is a
word of the gate's `REVIEW_TRIGGERS` (the cell `_receipt_binding` reads, #825), and that a findings review is
submitted before its row flips to Completed, the order the #439 reading rests on (#453); the
`reviewThreads` connection the open-thread gate and `resolve` page through, asked with the
library's own `THREADS_QUERY` on #370, whose first-comment ids run past 2^31 (totalCount on every
page of a small-page walk and the pages adding up to it, the node `id`, `isResolved` a boolean,
`fullDatabaseId` a decimal string, and `databaseId` null or whole past 2^31, never clamped —
GitHub serves it whole today) (#389); and the commit-files paging `commit_files` rests on, on a
353-file commit of lukstafi/ocannl since this repository has none wider than one page (the
default page is 300 files, not the 30 the comments once said; `per_page=100` is honoured; the
paginated read joins to the whole diff, past 300) (#177); and the two shapes a diagnostic that
goes quiet by design rests on — a green job's check-run `html_url` is
`https://github.com/<R>/actions/runs/<run>/job/<job>` (the ids `images.py`'s `NEW IMAGE` line,
`jobsteps.py` and the cancellation notice take off it), and that job's log, read under the gate's
`Range` header, holds an `Image:` line inside its `##[group]Runner Image` group in the first 4 KiB,
parsed by the gate's own `image_of_log`, with gh withholding that head for an escape a MOVED, not
transport (#975). A GraphQL query it rejects inside an
HTTP 200 is exit 4, like a REST 4xx. The verdict line names the per-workflow wrapper claims, the
one part of the count that varies with nothing drifting, so two runs' totals compare.
`.github/workflows/api-contract.yml` runs it daily, on demand, and on a pull request that
changes the contract itself; a scheduled failure opens (or comments on) one issue rather than
failing silently, from a second job that checks nothing out, so the job that runs a pull request's
version of the script holds a read-only token. A belief that needs a state this repository does not
have, or a fact the API does not carry — a dirty PR pushed to under observation, a 300-file
compare, the push time behind `updated_at` — prints as `skip`, so the unpinned set is visible in
every run. Run it locally with `gh` auth: `ship-pr/scripts/pr-review-api-contract.sh lukstafi/ludics`.
`CONTRACT_SECTIONS='<name> ...'` runs only the named sections, as its fixture suite's doctored cases do.
A feed (a list it selects rows from, joins, or builds requests on) is read through its `read_feed`, which
pins the wrapper and the fields used before anything uses them, so drift there is a `MOVED` naming the
read, the row and the field, never a skip or a crashed `jq` (#1638); the `filter=all` against
`filter=latest` belief sets aside a suite with an attempt in flight.

`.github/workflows/base-watch.yml` gives main's own CI verdict an owner (ludics-lite#73). Every
worker's session starts by branching off main, and nothing read main's verdict between waves: main
was once red for a day, unnamed, until a pull request tripped over it. So the read a worker does at
session start, `pr-review.sh base lukstafi/ludics main`, runs after `skill scripts` completes a
push run on main, daily (06:47 UTC, away from the contract's slot), and on demand. An unattended
run that finds a red — or a tip with no verdict at all, or a check that broke — opens one issue
naming the workflow, the failing job and where the red starts, from a second job that checks nothing out and holds the only writing token. One issue per
red EPISODE, not per day: while it is open the next run comments on it, so closing it once main is
green is what lets the next red open a fresh one. On a pull request it reads and reports without
filing, and a red main does not redden the pull request: that verdict is about main, and a PR
carrying it as a failed check could not merge the fix. The two jobs live in
`base-watch-reusable.yml`, a `workflow_call` workflow that base-watch.yml calls with `branch: main`
and that another repository calls the same way from its own triggers, running ludics's
`pr-review.sh` against its own branch and filing in its own tracker (ludics-lite#349).

The daily run also reads `pr-review.sh advisory-reds` (#1687). Even on a green base, the
report job comments on each open flake issue whose signature matched a red advisory job.
It checks the same first-line marker as `--post`, including earlier Actions bot comments.
Dispatch previews the read in the job summary without writing to issues. Completion triggers
still read only the push verdict.

`test-post-merge-cleanup.sh` runs its cases concurrently, each in its own process group with a
deadline (`SHIP_PR_TEST_CASE_TIMEOUT`, five minutes by default): a stalled case is killed and
reported instead of holding the job until CI's own timeout. `SHIP_PR_TEST_LOG_DIR` keeps the
per-case logs where CI can collect them. `SHIP_PR_TEST_SHARD=I/N` runs every Nth case from the Ith,
which is how windows-git-bash.yml splits the suite across two rows (ludics#1529). Each case runs Git under its own scratch global config
and no system or environment config (ludics-lite#386), so a user's `core.hooksPath` cannot send
Git past a case's `.git/hooks` race fixture. A case that `set -e` ends writes an `ERREXIT:` line to
its log naming the failing command (a pipeline by its components' statuses), its function and
its line (ludics-lite#649; bash 3.2 gives no line). The runner also tests itself, from patched scratch
copies: refused arguments, the shard parts (on fakes), `--help` with an inherited pid list, a case log it cannot open, job control kept to a case's spawn, the deadline, an in-place rewrite
of both scripts mid-run (with a negative control that strips the parse guard), a
`core.hooksPath` planted through each config channel (with one that strips the isolation), and a
case that `set -e` ends after failing in each guarded shape that must stay quiet. A case passes
only by returning 0 with a PASS or SKIP line: under bash 3.2 a shell that an unbound variable ends
exits with the previous command's status, so a case shell that exits 0 before its case returned is
failed as such (ludics#705). The sentinel self-test covers absent process groups (`-1` and its
unsigned spellings): the `ps` reader and Cygwin `/proc/PID/pgid` reader normalize them as gone,
so the case's status decides its result. Git for Windows skips the `ps -o` probe and exercises
the shared normalizer through the Cygwin reader fixture (PR #1131).

**The Python rewrite (ludics-lite#403).** The core scripts are moving to type-checked,
standard-library-only Python 3.12 in one package, `lib/ludics/`, one script (and for `pr-review.sh`
one subcommand) at a time behind unchanged command lines. Every Python entry point runs through
`scripts/py`, which picks the first interpreter >= 3.12 (`scripts/test-py.sh`); a script's shell
file stays the entry point and forwards to its module: `pr-review.sh` forwards the subcommands
(every one of them, its shell half retired: what the script keeps is listed in
`lib/ludics/README.md`) to `ludics.prreview`; `fleet-worker.sh` every verb but
`execution slot --probe`, which it still answers in bash so a box without Python 3.12
answers it, to `ludics.fleetworker`; `check-prompts.sh` forwards
whole, to `ludics.checkprompts`, `post-merge-cleanup.sh` its whole command line, to
`ludics.postmergecleanup`, and `issue-wave/scripts/peer-plan.sh` (paired planning's second
planner, written in Python from the start, ludics-lite#547) its whole command line, to
`ludics.peerplan`. The shell suites above are the conformance suite for a port, unchanged; once a
script has no shell left its suite ports to a `unittest` module that still runs the entry point,
`check-prompts.sh`'s first (`ludics.tests.test_checkprompts_cli`). The package's own checks are `npx --yes pyright@1.1.414` (strict, `pythonVersion`
3.12, from `pyrightconfig.json`; run as Linux and again with `--pythonplatform Darwin`) and
`scripts/py scripts/run-python-tests.py --all` (running CI's `python-unit` shards from
`scripts/python-test-cuts.txt`), run by CI's `python` and `python-unit` jobs.
Where a port's code goes, how forwarding and the suites' shell bridge work, and the rule for
helpers shared across subcommands: `lib/ludics/README.md`.

## Why symlinks, not copies

Copies drift silently, and did: the `ship-pr` watcher was independently repaired on a second
machine against a base that had already grown a better fix, so the repair both duplicated work
and sat on top of a copy missing later improvements. Symlinks make one tree the only tree.

## License

MIT, see [LICENSE](LICENSE).

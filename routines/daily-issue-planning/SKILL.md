---
name: daily-issue-planning
description: Sequence open issues for execution with focus on what and where to do today.
---

## 0. Check you are running the current prompt

Before anything else, run the drift check in the ludics checkout:

    git -C ~/ludics fetch --quiet origin \
      && git -C ~/ludics rev-parse --abbrev-ref HEAD \
      && git -C ~/ludics rev-list --left-right --count HEAD...origin/main \
      && git -C ~/ludics status --porcelain -- routines scripts/sync-routines.sh
    ~/ludics/scripts/sync-routines.sh

`scripts/sync-routines.sh` with no argument is status mode: one line per local scheduled task, and exit 1 on any drift. Read three things from the output.

- **Your own line.** `daily-issue-planning: DRIFT` means the prompt the scheduler dispatched, the one you are reading now, is not the one the checkout holds, so the instructions below may be a superseded revision. The diff it prints says in what. It does not say which side is newer: the checkout is always the `-` side.
- **The other lines.** This is the only run on this box that looks at them.
- **Whether the checkout is canonical**: the branch is `main`, the two counts are `0 0` (`<ahead> <behind>` against `origin/main`), and the `status --porcelain` line printed nothing. Status mode compares the installed copies with this checkout, not with `origin/main`, so only a canonical checkout holds exactly what merged. If the fetch failed, no counts are printed: the remote comparison is unknown, not clean, and the fetch's error goes in the report in their place.

Do NOT run `sync-routines.sh push` or `pull`. The installed copies are live scheduler state, and re-installing a prompt is a person's call made after reading the diff; your job is to make the drift visible. The reason behind each rule is in `~/ludics/routines/README.md`, under "The push is manual".

## 1. Update the sequencing plans

Do not start editing until `git -C ~/self-improve pull --rebase` has actually succeeded — the plans are edited from other boxes too, and every recovery below ends by running it again, since nothing else fetches what they pushed. If it does not succeed, a previous run may have left a conflicted rebase behind: finish it (`git -C ~/self-improve rebase --continue`, or `--abort` for a clean tree), pull again, and if you still cannot get a clean pull, stop and report that no plan was updated at all and why.

There is one plan per project group, at `~/self-improve/plans/<core>.md`, named after the group's core project. Each accounts for all currently open issues across the group's GitHub repositories:

| Core | Plan | Repositories |
| --- | --- | --- |
| `ocannl` | `plans/ocannl.md` | ahrefs/ocannl (PRs at lukstafi/ocannl-staging), lukstafi/ocaml-cudajit, lukstafi/ocaml-metal, lukstafi/ocaml-dataprep, lukstafi/ocaml-hipjit |
| `ludics` | `plans/ludics.md` | lukstafi/ludics, lukstafi/flotilla, lukstafi/self-improve |
| `invargent` | `plans/invargent.md` | lukstafi/invargent |
| `lukstafi.github.io` | `plans/lukstafi.github.io.md` | lukstafi/lukstafi.github.io, lukstafi/curious-ocaml |
| `ppx_minidebug` | `plans/ppx_minidebug.md` | lukstafi/ppx_minidebug, and the user's open PRs to ocaml-community/notty-community (from the fork lukstafi/notty-community, whose issues are disabled): list each as a PR a worker would adopt, never as an issue, since a wave reads a wavefront number as an issue |

Check yourself which groups moved; the others get no subagent, and their plans stay unread and unedited. First note this run's check time, `date -u +%Y-%m-%dT%H:%M:%SZ`. A group's `<since>` is the check time its plan was last built from, a trailer of the sync commit:

    git -C ~/self-improve log -1 --grep='^Plans-checked: ' --format='%(trailers:key=Plans-checked,valueonly)' -- plans/<core>.md

Then, for each of the group's repositories (`lukstafi/ocannl-staging` included), list the last push to its default branch and the issues and PRs filed, closed or reopened since (the push's time, not the commits', which can be older than the push):

    gh api "repos/<repo>/activity?ref=<default branch>&per_page=1" --jq '.[] | select(.timestamp >= "<since>") | .after'
    gh api "repos/<repo>/issues?state=all&per_page=100&since=<since>" --paginate \
      --jq '.[] | select(.created_at >= "<since>" or (.closed_at // "") >= "<since>" or .state_reason == "reopened") | .number'

A group moved when any of these prints a line, and also when a query failed or no trailer gives it a `<since>`; its brief then carries the date of the plan's last commit as `<since>`. Two exceptions:

- `lukstafi/self-improve` counts by its issues alone, since routines push there daily.
- `ocaml-community/notty-community` counts by the user's PRs alone: `gh search prs --author lukstafi --repo ocaml-community/notty-community --updated ">=<since>" --json number --jq '.[].number'`.

If no group moved, push any sync commit an earlier run left unpushed, as below, and go to the report.

Before delegating, read the fleet once, since every plan places its items on it: the current site's `kind_of` and fleet roster, and `wake-lab.sh status`. Then spawn one subagent per group that moved, all in one message so they run in parallel. Each brief names the group's row of the table, carries the fleet reading, the group's `<since>` and what the check printed for it, and tells the subagent to:

- build its plan by section 3 of this prompt (`~/.claude/scheduled-tasks/daily-issue-planning/SKILL.md`), as an update of the group's current plan file;
- write that one file and nothing else in `~/self-improve`, and neither commit nor push;
- return the one-line "what changed" of its header, the narrative of the group's activity since `<since>` (what merged, what was filed, what closed), any milestone it corrected, and anything it could not do.

An issue that waits on another group's issue names it as `owner/repo#N` and leaves its account to that group's plan. Wait for every subagent. A group whose subagent failed, or returned without writing, keeps yesterday's file: restore it (`git -C ~/self-improve checkout -- plans/<core>.md`) in case a partial write landed, say so in the report, and do not write that plan yourself.

Then do one sync commit of the plans that succeeded, its message carrying each group's narrative under the group's core name and, among the trailers that end it, `Plans-checked: <this run's check time>`, and push. If the push does not succeed — rejected, or failing for any other reason (auth, network, remote down) — run `git -C ~/self-improve pull --rebase` once and push again. If that still fails, do not leave it silent: end your report with an explicit final line saying the plans were updated locally but not pushed, and why (the error, and any rebase conflict you left behind) — other boxes read these files live and would otherwise keep working off stale plans.

## 2. Report

Name the groups skipped as unmoved in one line, each with its `<since>`.

Close the report with the routine-drift finding from step 0, below step 1's lines on any group whose plan was not updated and on plans "updated locally but not pushed", when those apply, so none hides another. Report it even when everything is in sync, in one line: a check whose silence and whose absence look alike is not a check. When there is more to say, say it in this order.

1. **Every line `sync-routines.sh` printed**, not only the local verdicts. A `RETIRED, but still installed` warning is not a drift verdict: carry it through with the two steps the script names (deregister the task in the desktop app first, then remove the installed directory), and never answer it with `push` or `pull`, which do not stop a registered task.
2. **What step 0 read about the checkout**, whenever it was not canonical: the branch, the `rev-list` counts, and every path the `status --porcelain` line printed. Or the fetch's error, when the remote comparison could not be made.
3. **The diff**, for each routine that drifted.
4. **The repair a person runs**, and its direction. Take the direction from provenance, not from the diff: `git -C ~/ludics log -1 --format='%h %ad %s' -- routines/<name>/SKILL.md` says when the checkout's prompt last landed. Text in the checkout's history that the installed copy lacks is a merged prompt that was never installed; text in the installed copy that is nowhere in that history is an in-place edit.
   - `pull` when the INSTALLED copy holds the newer text. A `push` over it would destroy the only copy of that edit. A pull needs no canonical checkout, only that it would overwrite no uncommitted work under `routines/`: it writes into the checkout, where review still stands between the text and the scheduler.
   - `push` when the CHECKOUT holds the newer text and step 0 found it canonical.
   - **Neither**, saying why, in every other case. The checkout is newer but not canonical: behind, it wants `git -C ~/ludics checkout main && git -C ~/ludics merge --ff-only origin/main` first, by name; ahead, on another branch or dirty, it wants that text landed through review. Provenance does not read clearly. Both sides moved. Or two routines point opposite ways: `push` and `pull` apply to every local routine at once, so the installed-only edit is copied into the checkout and committed by hand first.

Re-run the script before writing any of this if something this run did could have moved either side.

## 3. Plan contents

This is each group's subagent's part. A group with no work that needs a particular box's hardware homes its items on the Macs and leaves out the per-box placement paragraphs.

Arrange the material without unhelpful redundancy, the following are needs, not steps.

- Briefly describe the issues.
- Group them.
- Show dependencies.
- Categorize into three classes: (D1) straightforward ones; (D2) requiring logical problem solving, but limited code impact (e.g. debugging); (D3) requiring design taste and tricky conceptual thinking.
- Pick the issues that can be implemented or solved first.
  - Present them as the wavefront list, under the heading `## Wavefront — implementable now`: everything ready to start, each item one issue or a sequence of them, and a wave picks from it, with an explicit home-box field on every item: exactly one of
    `mac-studio`, `macbook-pro`, `rog-nv-linux`, `minix-amd-linux`, `tuf-amd-linux`, or `elite-nv-wsl` when the Linux
    boxes are running native Linux. Take the site's `kind_of` and fleet roster from the fleet reading in your brief; use
    the corresponding `-wsl` alias for a box booted into WSL, and include only boxes in the roster.
    This is the issue-wave coordinator's dispatch
    lookup, so never leave it to inference from the machine-placement prose. When an issue has useful
    legs on other boxes, name the box where its primary iteration happens as home and list the other
    boxes separately as legs. If one list item groups issues with different homes, label each issue's
    home rather than giving the group an ambiguous shared field.
  - Two issues one owner should take in turn (the second builds on the first) are one item written
    "#A, then #B: one owner, sequential workers", never "#A + #B, one owner": the wave gives every
    issue its own worker and launches the second off the first once that is approved.
  - D3 issues belong in the wavefront list too: the issue-wave coordinator runs a D3 with paired planning, two
    models planning independently before one implements. Label every item with its class, `D1`, `D2` or `D3`,
    and write `D2/D3` for a D2 on the border (one whose change couples semantics, interacting states or
    verification logic), which gets one round of paired planning. A D3 whose design question is tiered "ask"
    is still listed, with that question named as its gate.
  - Among them, show which ones are good to run in parallel to one-another.
  - Among them, show which ones prefer to run on ROG (NVIDIA GPU), which on Minix (AMD GPU, unified memory), and which on TUF (AMD GPU, discrete memory).
  - A group whose repository holds the wave machinery (ludics) leads its wavefront with a short list,
    never its whole close-out: only issues a worker or coordinator of another group's next wave would meet
    (a refusal, a wrong verdict or a lost round a wave has already seen), each naming its sighting, and
    about ten at most. Everything else joins the group's backlog item. That plan says its wave never runs beside
    another group's coordinator on the same machine; across machines it may (ludics#1562).
    Each group's plan is its own: no other group's plan names that list or waits on it.
- The Macs are one group in the Machine-placement section: `mac-studio` and `macbook-pro` (M4 Pro) both run Metal and platform-neutral work, so give them one paragraph, and split the Mac-homed wavefront items between them so both get work — the home-box field still names one of the two. Every Mac measurement the plan cites or asks for names the Mac it ran on, since a number from one does not stand in for the other. `macbook-pro` wakes over Wi-Fi, so its placements carry no "manual wake" note.
- CPU ISA: `rog-nv-linux` is Arrow Lake, AVX2 only; `minix-amd-linux` (Zen 5) is the only AVX-512 box, so AVX-512 witnesses and timings go on minix.
- `elite-nv-wsl` is the WSL guest of `elite`, a box that boots Windows and nothing else: a second NVIDIA GPU, of another architecture than ROG's (RTX 3050 Ti Laptop, Ampere sm_86, 4 GB, CUDA 13.1, against ROG's Blackwell sm_120 on 13.5), reached through WSL's dxg bridge, beside an i9-12900T (24 threads, AVX2) and 15 GB in the guest. It has one slot, and its GPU suites take the bridge's `-j 2` cap; on elite, widths 1 to 8 gave the same verdicts, and the cap costs about 16% of a full unit's time (2026-12-02 ladder, ahrefs/ocannl#2609). Home CUDA work there that another architecture or a WSL CUDA stack should see, or that should not queue behind ROG; four CUDA stanzas are red there at every width (ahrefs/ocannl#2609), so read a red there against that issue before calling it a regression. Keep CUDA timings and memory-sized CUDA work on ROG: elite is not a measurement box, and under WSL a reservation past its 4 GB was not refused, so a size-dependent result there is not ROG's. Its Windows side is always up, so a native Windows witness runs there without rebooting a dual-boot box (`execution windows-witness` takes it, ludics#1465): place Windows legs on elite rather than ROG. It wakes on LAN from a shutdown, so its placements carry no "manual wake" note.
- Place by memory model on the AMD side. `minix-amd-linux` (Radeon 8060S, `gfx1151`) shares system memory with its CPU; `tuf-amd-linux` (Radeon RX 7700S, `gfx1102`, discrete RDNA3 with its own VRAM) is the box that exposes what unified memory masks. HIP work whose behaviour depends on discrete versus unified memory — host↔device transfers, buffer placement, pinned or zero-copy host memory, anything minix's shared memory could hide — homes on TUF, or takes a TUF leg beside minix's; HIP work where the memory model does not matter stays on minix. Give the Machine-placement section a TUF paragraph for these legs, as it has one per other box. Every HIP measurement the plan cites or asks for says which memory model it ran on (unified on minix, discrete on TUF), since a number from one does not stand in for the other. TUF has no working Wake-on-LAN (cabled, but neither of its wired NICs wakes it) and a person wakes it by hand, so write "manual wake" beside each TUF placement: the coordinator then asks the user to wake it or defers the item with the gate recorded, and never reads "asleep" as a failure.
- End with a "## Design questions" section surfacing the open design decisions you noticed while reading the issues. This section feeds the issue-wave skill's decision gate, so make each entry directly consumable: one line per question with the issue number, the X-vs-Y in a clause, **your own recommendation with a one-clause reason**, and a suggested tier: "veto" (default: the wave posts the recommendation to the issue and proceeds; user silence is consent) or "ask" (reserved for genuinely user-owned calls: lasting API/workflow taste, or impacting longer term design direction). Lean heavily toward "veto" — the point is to spare the user decision fatigue, not to route every judgment through them. Drop entries from previous runs once their issue closes or a decision lands.
- After it, a "## Decisions taken" section: the rows of the decisions ledger of each of the group's repositories that keeps one (`docs/design/decisions.md` on its default branch: OCANNL's at `origin/master`, ludics' at `origin/main`) whose status is `unreviewed`, one line each with the issue, the call, who decided and the comment's link, newest first. These are design decisions a wave took without the maintainer in the loop; the section is where the maintainer reads them, and a row leaves it when its status in the ledger changes. Write "none" when there is none. Do not judge the decisions here.
- Keep `nitpick` issues off the wavefront. They are polish with no behaviour change, worked in batches when a wave has a worker nearby; list at most a one-line count of them per area.
- Keep an issue group's standing context when you rebuild its items: a deadline the work is bound to, a build prerequisite, the box that holds its checkout. A deadline stated there (a date the work must be done by, not the date something happened) orders that issue group's wavefront item ahead of the undated ones it competes with for the same box.

Updating the plan means removing issues that are closed and adding issues that are missing. For OCANNL, also check the milestone of every issue filed since your brief's `<since>`, not only the ones missing one, by the rule in the issue-wave skill's *Close out* section (`~/.claude/skills/issue-wave/SKILL.md`, "Give each one a milestone"), and correct the filer's pick where it breaks that rule. This routine is the one step every issue passes, so filers need not get it right. Leave older issues where they are, and any issue whose milestone has changed since filing: that is a deliberate move. Keep the file's "Last updated" header to a few lines — the date, the run number, and one line on what changed — because the issue-wave skill reads the whole file live at every invocation; the narrative of the previous day's activity goes into the sync commit message, through your return, not into the header.

---
name: issue-planning
description: Update the issue sequencing plan of the one project named in the call - what is open, what waits on what, and what a wave can start now. Use when asked to plan or replan a project, and once its wave has closed out, before the next wave is scoped.
---

One call plans one project: the argument names it, and you read and write no other project's plan. A person or the cross-coordinator session makes the call, normally as a subagent, so assume nothing from an earlier conversation: the plan file, GitHub and this text are all you need. Do the work yourself rather than delegating it.

## 1. The project and its claim

The argument is a core name from this table, or one of the repositories beside it. The plan is `plans/<core>.md` in the private `self-improve` repository, checked out at `~/self-improve`, and it accounts for every open issue of the row's repositories.

| Core | Repositories |
| --- | --- |
| `ocannl` | ahrefs/ocannl (PRs at lukstafi/ocannl-staging), lukstafi/ocaml-cudajit, lukstafi/ocaml-metal, lukstafi/ocaml-dataprep, lukstafi/ocaml-hipjit |
| `ludics` | lukstafi/ludics, lukstafi/flotilla, lukstafi/self-improve |
| `invargent` | lukstafi/invargent |
| `deep-schema` | lukstafi/deep-schema |
| `lukstafi.github.io` | lukstafi/lukstafi.github.io, lukstafi/curious-ocaml |
| `ppx_minidebug` | lukstafi/ppx_minidebug, and the user's open PRs to ocaml-community/notty-community (from the fork lukstafi/notty-community, whose issues are disabled): list each as a PR a worker would adopt, never as an issue, since a wave reads a wavefront number as an issue |
| `navi-parens` | lukstafi/navi-parens |

With no argument, one that matches no row, or more than one project, plan nothing and say which cores there are. Without a `~/self-improve` checkout on this box, or a `gh` that can read each of the row's repositories (`gh api repos/<repo> --jq .full_name`), plan nothing and say what is missing.

**Two runs never edit one plan.** `~/.claude/skills/issue-planning/scripts/plan.sh` holds the plan for this run, whatever box the others are on, and does every git step that writes. Do none of them by hand. Take the plan before you read it or an issue:

    ~/.claude/skills/issue-planning/scripts/plan.sh claim <core>

It prints your claim and `tree: <tree>`, a tree of your own made from the published plans: work there and not in `~/self-improve`, which is read live and which other sessions edit. Write `<tree>` out in full in the commands below, since shell variables may not outlast a call. Once you have a tree, a run that ends without publishing ends with:

    ~/.claude/skills/issue-planning/scripts/plan.sh release <tree>

Exit 0 is done. On any other, here and below, its last message says what happened, what is left standing and what to do: do that, and put the message in your report. Two of them end the run at any step:

- **`HELD`** (3): another run is at work on this plan, and takes well under an hour. The caller reads that run's plan when it lands, after *The served copy* of section 3, and calls again only for something that run cannot have seen. A call that asks for a rebuild stops here too.
- **`LOST`** (4): your run went two hours without publishing, and another took it for dead.

## 2. What moved

First note this run's check time, `date -u +%Y-%m-%dT%H:%M:%SZ`. `<since>` is the check time the plan was last built from, a trailer of the commit that built it:

    git -C <tree> log -1 --grep='^Plans-checked: ' --format='%(trailers:key=Plans-checked,valueonly)' -- plans/<core>.md

Then, for each of the project's repositories (`lukstafi/ocannl-staging` included), list the last push to its default branch (the push's time, not the commits', which can be older than the push) and every issue and PR updated since. An update alone counts: a decision posted on an old issue, a label or a prerequisite added to one, changes what a wave may start:

    gh api "repos/<repo>/activity?ref=<default branch>&per_page=1" --jq '.[] | select(.timestamp >= "<since>") | .after'
    gh api "repos/<repo>/issues?state=all&per_page=100&since=<since>" --paginate --jq '.[].number'

Two exceptions:

- `lukstafi/self-improve` counts by its issues alone, since sessions push there every day.
- `ocaml-community/notty-community` counts by the user's PRs alone: `gh search prs --author lukstafi --repo ocaml-community/notty-community --updated ">=<since>" --json number --jq '.[].number'`.

Read the state of each issue outside the project that the plan waits on, too: one that is closed counts as movement.

When every query answered and nothing moved, the plan is current: release the tree, bring up *The served copy* (section 3), and report that with `<since>`. Go on all the same when the caller asked for a rebuild even if nothing moved. A query that failed counts as movement. With no trailer, `<since>` is the date of the plan's last commit and the project has moved; with no plan file, write one from every open issue, with run number 1.

If the project's work needs particular hardware, read the fleet once, since the plan names its boxes: the roster (`FLEET_BOXES` where it is set, else the fleet list in the issue-wave skill's *Inputs*), the site's `kind_of` (in `~/.config/wake-lab/hosts.sh`, whose addresses go in no plan and no report), and `~/ludics/scripts/wake-lab.sh status`. Where this box can read neither, keep the box names the plan has and say so in the report.

## 3. Publish

Write the plan by section 4, as an update of `<tree>/plans/<core>.md`, and change no other file. Write the commit message to a file outside `<tree>`: the narrative of the project's activity since `<since>` (what merged, what was filed, what closed) and, among the trailers that end it, `Plans-checked: <this run's check time>`, which the next run reads. Then publish, which also gives up the claim and removes the tree:

    ~/.claude/skills/issue-planning/scripts/plan.sh publish <tree> <message file>

**`EDITED`** (5) means that somebody edited the plan by hand while you worked. The command printed their change and left your file alone. Carry the change over yourself, then publish again. A hand edit is the maintainer's word: where it and your text disagree, it wins.

**The served copy.** Waves read `~/self-improve/plans/<core>.md` live, so every run that ends with a published plan, its own or one it found current, ends by bringing this box's copy to it:

    ~/.claude/skills/issue-planning/scripts/plan.sh serve <core>

`SERVED` means that the file waves read here is, byte for byte, the plan on `origin/main` at that moment. On anything else, repair nothing, and report that this box is not known to serve the plan, with what stood in the way. Other boxes have the plan after their own pull.

Report, for a reader who has seen none of this: the project, the commit that published the plan, the one-line "what changed" of its header, the narrative, any milestone you corrected, whether this box serves the plan, and anything you could not do.

## 4. Plan contents

A person reads this file, and so does the coordinator of the project's next wave, by its headings, item labels and `needs` fields: keep the headings the file has, and spell the ones named below exactly so.

Arrange the material without unhelpful redundancy, the following are needs, not steps.

- Briefly describe the issues.
- Group them.
- Show dependencies.
- Categorize into three classes: (D1) straightforward ones; (D2) requiring logical problem solving, but limited code impact (e.g. debugging); (D3) requiring design taste and tricky conceptual thinking.
- Pick the issues that can be implemented or solved first. A project with no work that needs a particular box's hardware names no box.
  - Present them as the wavefront list, under the heading `## Wavefront — implementable now`: everything ready to start, each item one issue or a sequence of them, and a wave picks from it.
  - Give an item a `needs` field only where a box's hardware is the point of the work: the need in a few words, then
    the box or boxes that meet it (`needs: CUDA (rog-nv-linux)`). A box name is exactly one of
    `mac-studio`, `macbook-pro`, `rog-nv-linux`, `minix-amd-linux`, `tuf-amd-linux`, or `elite-nv-wsl` when the Linux
    boxes are running native Linux. Take the site's `kind_of` and fleet roster from the fleet reading of section 2; use
    the corresponding `-wsl` alias for a box booted into WSL, and include only boxes in the roster.
    A need is a GPU backend the work iterates on, a memory model, AVX-512, an OS, a measurement (its box is the one
    the series it continues ran on), or a checkout only that box holds. An item with none carries no field: the
    wave places it when it launches, on a box with room then, and a box picked here is stale by that time.
    Where a check needs another box's hardware beside the item's own, list that box as a leg. If one list
    item groups issues with different needs, label each issue's.
  - Two issues one owner should take in turn (the second builds on the first) are one item written
    "#A, then #B: one owner, sequential workers", never "#A + #B, one owner": the wave gives every
    issue its own worker and launches the second off the first once that is approved.
  - D3 issues belong in the wavefront list too: the issue-wave coordinator runs a D3 with paired planning, two
    models planning independently before one implements. Label every item with its class, `D1`, `D2` or `D3`,
    and write `D2/D3` for a D2 on the border (one whose change couples semantics, interacting states or
    verification logic), which gets one round of paired planning. A D3 whose design question is tiered "ask"
    is still listed, with that question named as its gate.
  - Among them, show which ones are good to run in parallel to one-another.
  - The `ludics` plan, whose repository holds the wave machinery, leads its wavefront with a short list,
    never its whole close-out: only issues a worker or coordinator of another project's next wave would meet
    (a refusal, a wrong verdict or a lost round a wave has already seen), each naming its sighting, and
    about ten at most. Everything else joins its backlog item. It says that a ludics wave never runs beside
    another project's coordinator on the same machine; across machines it may (ludics#1562).
- Metal work needs a Mac, either one: `mac-studio` or `macbook-pro` (M4 Pro). Every Mac measurement the plan cites or asks for names the Mac it ran on, since a number from one does not stand in for the other.
- CPU ISA: `rog-nv-linux` is Arrow Lake, AVX2 only; `minix-amd-linux` (Zen 5) is the only AVX-512 box, so AVX-512 witnesses and timings go on minix.
- `elite-nv-wsl` is the WSL guest of `elite`, a box that boots Windows and nothing else: a second NVIDIA GPU, of another architecture than ROG's (RTX 3050 Ti Laptop, Ampere sm_86, 4 GB, CUDA 13.1, against ROG's Blackwell sm_120 on 13.5), reached through WSL's dxg bridge, beside an i9-12900T (24 threads, AVX2) and 15 GB in the guest. Three slots, one GPU token; its GPU suites take the bridge's `-j 2` cap; on elite, widths 1 to 8 gave the same verdicts, and the cap costs about 16% of a full unit's time (2026-12-02 ladder, ahrefs/ocannl#2609). Name it for CUDA work that another architecture or a WSL CUDA stack should see, or that should not queue behind ROG; four CUDA stanzas are red there at every width (ahrefs/ocannl#2609), so read a red there against that issue before calling it a regression. Keep CUDA timings and memory-sized CUDA work on ROG: elite is not a measurement box, and under WSL a reservation past its 4 GB was not refused, so a size-dependent result there is not ROG's. Its Windows side is always up, so a native Windows witness runs there without rebooting a dual-boot box (`execution windows-witness` takes it, ludics#1465): place Windows legs on elite rather than ROG.
- Place by memory model on the AMD side. `minix-amd-linux` (Radeon 8060S, `gfx1151`) shares system memory with its CPU; `tuf-amd-linux` (Radeon RX 7700S, `gfx1102`, discrete RDNA3 with its own VRAM) is the box that exposes what unified memory masks. HIP work whose behaviour depends on discrete versus unified memory — host↔device transfers, buffer placement, pinned or zero-copy host memory, anything minix's shared memory could hide — needs TUF, or takes a TUF leg beside minix's; HIP work where the memory model does not matter needs minix. Every HIP measurement the plan cites or asks for says which memory model it ran on (unified on minix, discrete on TUF), since a number from one does not stand in for the other. TUF has no working Wake-on-LAN (cabled, but neither of its wired NICs wakes it) and a person wakes it by hand, so write "manual wake" beside each TUF need or leg: the coordinator then asks the user to wake it or defers the item with the gate recorded, and never reads "asleep" as a failure.
- End with a "## Design questions" section surfacing the open design decisions you noticed while reading the issues. This section feeds the issue-wave skill's decision gate, so make each entry directly consumable: one line per question with the issue number, the X-vs-Y in a clause, **your own recommendation with a one-clause reason**, and a suggested tier: "veto" (default: the wave posts the recommendation to the issue and proceeds; user silence is consent) or "ask" (reserved for genuinely user-owned calls: lasting API/workflow taste, or impacting longer term design direction). Lean heavily toward "veto" — the point is to spare the user decision fatigue, not to route every judgment through them. Drop entries of earlier runs once their issue closes or a decision lands.
- After it, a "## Decisions taken" section: the rows of the decisions ledger of each of the project's repositories that keeps one (`docs/design/decisions.md` on its default branch: OCANNL's at `origin/master`, ludics' at `origin/main`) whose status is `unreviewed`, one line each with the issue, the call, who decided and the comment's link, newest first. These are design decisions a wave took without the maintainer in the loop; the section is where the maintainer reads them, and a row leaves it when its status in the ledger changes. Write "none" when there is none. Do not judge the decisions here.
- Keep `nitpick` issues off the wavefront. They are polish with no behaviour change, worked in batches when a wave has a worker nearby; list at most a one-line count of them per area.
- Keep an issue group's standing context when you rebuild its items: a deadline the work is bound to, a build prerequisite, the box that holds its checkout. A deadline stated there (a date the work must be done by, not the date something happened) orders that issue group's wavefront item ahead of the undated ones it competes with.

Updating the plan means removing closed issues and adding missing ones. An issue that waits on one outside the project names it as `owner/repo#N`, checked to be still open, and says no more about it. For OCANNL, also check the milestone of every issue filed since `<since>`, not only the ones missing one, by the rule in the issue-wave skill's *Close out* section (`~/.claude/skills/issue-wave/SKILL.md`, "Give each one a milestone"), and correct the filer's pick where it breaks that rule. Planning is the one step every issue passes, so filers need not get it right. Leave older issues where they are, and any issue whose milestone has changed since filing: that is a deliberate move.

Keep the file's "Last updated" header to a few lines (that the `issue-planning` skill maintains it, the date, the run number, and one line on what changed), because the issue-wave skill reads the whole file live at every invocation. The narrative of the activity since `<since>` goes into the commit message and the report, not into the file: a `## Notes from this run` section holds only what a reader of the plan needs and no other section says.

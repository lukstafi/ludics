## Measurement acceptance (blocking gate)

This task is declared `acceptance: measurement`: its acceptance rests on measured results, and
this checkpoint owns measurement acceptance for head `@@SHA@@`. A successful execution exit
establishes only that the command finished; you decide whether the measured evidence satisfies the
task's acceptance criteria.

Verify every item below from the PR body, PR comments, and reported execution receipts (which must
carry enough receipt and result detail to judge directly, including in a read-only sandbox):

- **The measured commit:** each measurement the PR relies on ran on a clean tree, as its receipts
  show, at the reviewed head `@@SHA@@` or at an earlier commit that still stands for it. For
  each of this task's measurements, `wave review` computed from the execution registry and git what
  changed between the commit it measured and the head in the paths its request declared as inputs:

@@MEASURED_INPUTS_DIFF@@

  Judge each measurement the PR relies on by its own line; a run that a later one replaces does not
  block, and one box's line does not stand for another's.
  - `UNCHANGED`: evidence for `@@SHA@@`, when its receipts and the results the PR commits name the
    commit in that line. The other paths it lists are for you to check the declaration: one the
    measurement evidently reads (the measured program, its harness or data) that the inputs left
    out is **blocking**. Where the list is cut short, read the rest with `git -C @@CHECKOUT@@ diff
    --name-only --no-renames <measured commit> @@SHA@@`.
  - `CHANGED`: relying on it is **blocking**, also where you find that the benchmark never reaches
    the changed code. Name in the finding the changed inputs and the two ways on: measure again at
    the head, or ask the coordinator for an intentional `--over-checkpoint`, which a parity run at
    the head (every compared result but the timings equal to the measured commit's) supports.
  - `AT HEAD`, `EXACT HEAD ONLY`, or no line: only a run at exactly `@@SHA@@` counts.

  The PR body's own account of what changed never stands in for a line, and neither does an
  unverified summary.
- **Hardware and memory model:** the measurement ran on the target machine, device class, and
  memory model required by the task or project rules (for example, discrete vs unified GPU memory,
  or the exact target CPU/GPU SKU rather than a substitute box).
- **Baselines, controls, and predicted consequences:** baselines, negative controls, and every
  consequence the PR or task predicts will move were measured and hold with no unaccepted
  regression. Calling the PR "Part of" does not defer a required measurement past the merge.

Missing, inaccessible, stale (at a commit the rule above does not accept),
wrong-hardware/memory-model, or failing measurement evidence is **blocking**. If the measurement reveals a regression or refutes the premise and
requires a direction change, a revert, or an intentional policy override (`--over-checkpoint`),
mark it **blocking** so the worker escalates to the coordinator rather than merging.

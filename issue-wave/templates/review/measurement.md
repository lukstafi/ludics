## Measurement acceptance (blocking gate)

This task is declared `acceptance: measurement`: its acceptance rests on measured results, and
this checkpoint owns measurement acceptance for head `@@SHA@@`. A successful execution exit
establishes only that the command finished; you decide whether the measured evidence satisfies the
task's acceptance criteria.

Verify every item below from the PR body, PR comments, and reported execution receipts (which must
carry enough receipt and result detail to judge directly, including in a read-only sandbox):

- **Exact head SHA match:** the required measurement actually ran on the exact reviewed head
  `@@SHA@@` (never an earlier commit, a dirty tree, or an unverified summary).
- **Hardware and memory model:** the measurement ran on the target machine, device class, and
  memory model required by the task or project rules (for example, discrete vs unified GPU memory,
  or the exact target CPU/GPU SKU rather than a substitute box).
- **Baselines, controls, and predicted consequences:** baselines, negative controls, and every
  consequence the PR or task predicts will move were measured and hold with no unaccepted
  regression. Calling the PR "Part of" does not defer a required measurement past the merge.

Missing, inaccessible, stale (wrong SHA), wrong-hardware/memory-model, or failing measurement
evidence is **blocking**. If the measurement reveals a regression or refutes the premise and
requires a direction change, a revert, or an intentional policy override (`--over-checkpoint`),
mark it **blocking** so the worker escalates to the coordinator rather than merging.

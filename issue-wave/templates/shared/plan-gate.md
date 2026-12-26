## Plan gate (planning mode: @@MODE@@)

You start before the base you will implement on is settled: something this task waits on has not
merged yet, or the main branch has no green verdict. So you plan now, and implement only at the
coordinator's `GO_IMPLEMENT <sha>`. Until then make no edit beyond the startup check and run no
batch, whatever another section of this brief says about implementing.

- **Mode `none`: plan, alone.** Read the issue and the code and write your plan under these
  headings: Approach (with the alternatives you rejected), Changes, Contracts and boundaries,
  Verification (with negative controls), and Risks and open questions. End your turn with the plan
  as your final message's last block:

      PLAN_READY
      <the plan, Markdown>
      END_PLAN_READY

- **A paired mode: reconcile first.** Follow *Paired planning* above until your final plan is posted
  as the issue's comment. Then, where that section says to implement, end your turn with a final
  message whose only handoff line is:

      PENDING PLAN_RECONCILED <the plan comment's URL>

- **Wait for GO.** No other message is GO. When you are resumed with a question or a change to the
  plan, answer it, and end your turn again in the same form.
- **At `GO_IMPLEMENT <sha>`,** fetch, rebase your branch onto that SHA, and check the plan again
  against what landed since your base (`git diff --stat @@BASE@@ <sha>`). Note in the PR body any
  change to the plan that this forces. Then implement and ship as the rest of the brief says.

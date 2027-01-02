## The review checkpoint

Task acceptance mode: `@@ACCEPTANCE@@`.

A second reviewer, another model than yours, reads your PR for the coordinator. It is one
checkpoint, and a second when the first is blocking — or, when task acceptance mode is
`measurement`, whenever a newer commit is pushed past the last clearing checkpoint.

1. **Right after you open the PR** (rebased, pushed, the PR body written with the records that item 3
   and the project section ask for, and on a measurement-accepted task item 5's evidence on the PR),
   and before you start the review watch, run the `merge-build` of *Requests* with `--plan-only` in
   place of `--recheck-only`: each `evidence owed` line is a run to make or request. Then end your
   turn. The LAST line of your final message is
   `REVIEW_REQUEST <PR number> <head sha>`, with the full 40-character SHA and nothing after it.
   You are resumed with `REVIEW_POSTED <PR number> <head sha>`, then the review's verdict line, its
   URL and whether it is blocking.
2. Answer the review's findings with the automated reviewer's round in your ship-pr loop: fix or
   rebut each, and reply on the PR. An elegance finding whose fix would grow the PR's scope becomes
   a follow-up proposal in your hand-back.
   Accept a detector exemption only with a bound and evidence from the state's owner.
   You may decline it and fail toward the alert with a documented boundary.
3. **When that message said the verdict is blocking — or, on a measurement-accepted task, when you
   push any commit after the last clearing checkpoint:** before merging (the build green on the
   head, the ship-pr loop ended, every thread answered and resolved), end your turn with
   `CONFIRM_REQUEST <PR number> <head sha>` as the last line of your final message. You are
   resumed with one of:
   - `MERGE CLEARED <PR number> <head sha>`: merge that head. A push after it is a new head, so
     ask again before merging it.
   - `MERGE NOT CLEARED <PR number> <head sha>`: blocking findings remain, or review threads
     are still open or a required check is red (it names them, and no review ran). Fix or rebut each, reply on the PR and
     resolve its thread, then ask again. When you rebutted and pushed nothing, ask at the same SHA.
     For a blocker you cannot rebut and no scope decision settles, stop before fixing it if
     an earlier verdict (`at-open` included) blocked on that invariant, or if the last
     two confirms since the latest at-open both have positive blocking counts and the finding
     concerns machinery any earlier confirm since that at-open requested or its fix added.
     Propose one design, considering removal first. List the instances, alternatives (enforce
     in one place or narrow the claim and defer the rest) and your recommendation. End your
     turn, even on a measurement task, with
     `NEEDS_DESIGN <PR number> <the invariant's class>` as the last line. The coordinator decides
     the class once; that decision answers its later instances.

   Before every `CONFIRM_REQUEST`, here and in the items below, fetch @@MAIN@@ and run the
   `merge-build --recheck-only` of *Requests* on the head you will name, and send the request only on
   its exit 0. Two changes can each fit a limit and exceed it together, and `merge` would then refuse
   a cleared head. The reviewer does not see your turn: before the request, put on the PR what
   `~/.claude/skills/ship-pr/scripts/pr-review.sh run-evidence <run dir>...` prints for that check and
   for each run the PR cites, and supply every fact it names as `MISSING`. For an earlier green,
   include both comparisons from `pr-review.sh run-evidence --carry <tested> HEAD --base refs/remotes/origin/@@MAIN@@`
   and the reason *Which green counts* asks for. Add each record the project
   section asks for, and quote any later message that changed this brief, such as one that places a
   run on a box it does not list.

   `pr-review.sh merge` reads the checkpoint's posts on the PR and refuses a head no confirm has
   cleared, naming this step.
4. **Evidence this task owes at its merge: @@EVIDENCE@@.** A run that ends after the review, such as
   a comparison, holds the merge until its result is on the PR, whether it is named here, by the
   project's own list for the paths you change, or by a comment. Always use the line below for such a
   run, and for any other whose result the change is accepted on or which shows a fault in the change.
   Post any other one-off trial as an ordinary comment without the line, because a `finding` line
   makes its name owed again at every later head. When a run that takes the line ends, post its result
   (`pr-review.sh comment`) with this as the FIRST line, `clean` or `finding`:

       ship-pr-evidence: finding <name> head=<40-character sha> run=<box>:<run dir>

   `finding` is any result the change should not have produced or the PR does not already explain;
   say below the line what it shows. You never answer your own: with everything else ready, end
   your turn with `CONFIRM_REQUEST <PR number> <head sha>`, whatever the earlier verdict was.
   After a push, run it again, or post the line for the new head where *Which green counts* lets
   the result carry. `merge` names whatever is still missing.
5. **Measurement-accepted tasks (`acceptance: measurement`):** the peer review checkpoint owns
   measurement acceptance (there is no separate synchronous coordinator `MEASUREMENT_ACCEPTED`
   reply). Put the full measurement evidence on the PR (the full measured SHA, target hardware
   and memory model, execution receipts/run directories, baselines/controls, and measured results)
   so a read-only reviewer can verify it directly. A non-blocking `at-open` clears only the exact
   head it reviewed; clear any later push with `CONFIRM_REQUEST <PR number> <head sha>` before
   merging. A measurement at an earlier commit, as when the PR commits its results or was rebased,
   counts for a head when no input its request declared differs between the two (`git diff
   --name-only --no-renames <measured sha> <head sha>`), and the PR and the results it commits name
   the measured SHA. The reviewer is given that comparison. With a changed input, none declared, or
   a pattern that names no file there, re-run the measurement on the head. Escalate to the
   coordinator only for direction changes, reverts, or an intentional `--over-checkpoint` override.

On a standard task, after a verdict that is not blocking you merge when the ship-pr loop ends,
without asking, unless a finding of item 4 is unanswered. On a measurement-accepted task, you merge without asking only if the PR head still
matches the exact SHA cleared by `at-open`.

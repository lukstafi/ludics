# Updating a library that a box's checkouts share

Read this when a PR needs a new version of a library in an installation that every checkout on a
box reads (an opam switch, say), and neither side passes with the other's version: the main branch
fails with the new one and the PR with the old one. From the update to the merge, one side fails for
a reason that is not in its code, so the update comes right before the PR's merge. The commands that
try, install and restore a version are the project's.

## The steps

1. **Get the PR ready.** Its review is cleared, its checks are green, and its worker has ended its
   turn just short of `merge` (say so in its task part). Put on the board the installed version, the
   command that restores it, the tests that fail on the main branch with the new version, and the
   boxes that have the library. The one where the PR's worker lives is the *merging box*: `merge`
   builds there. If another project's checkouts read the library, its coordinator agrees first.
2. **Stop the loops and hold the other merges.** `touch <wave dir>/loops.stop`. A loop that says it
   left a run going needs `execution tip-run --wait <id>`, which concludes it; a red one is *On a
   red at the tip* ([integration-loop.md](integration-loop.md#on-a-red-at-the-tip)) first. Leave
   `wave drive` running, since it concludes the assigned runs. Post this on every other open PR of
   the repository, and on any opened before the merge, with `pr-review.sh comment <pr> --body-file
   <file>`, and put the comment ids on the board:

       ship-pr-evidence: owes coordinator-hold-post-no-result

       The coordinator holds this merge while <library> goes from <old> to <new> for #<PR>, and will
       delete this comment afterwards. Post no result for it. If your `merge` refuses because of it,
       end your turn with a status block.

   `merge` reads that first line before every call, at any head, and no option goes over it. The
   holds make this PR's merge the likely next one, not the certain one: a merge that had already
   read the comments may still land, and so may a PR opened since, before you hold it. Each costs
   this PR one more build, on the new tip.
3. **Update the merging box in a
   [measurement window](executions.md#exclusivity-and-the-run-time-slots)**, whose payload has
   `"kind": "measurement"`:

       fleet-worker.sh execution window --deadline <s> --wait-pending <s> <box> <payload.json>
       fleet-worker.sh execution hold --exclusive --request <id> --record <new dir> -- <the update command>
       fleet-worker.sh execution conclude --from-run <dir> --request <id> --sha <its HEAD>

   The window opens only once the box's assigned and loop runs are concluded. The hold waits for the
   batches that hold a slot, then keeps every slot until the update has ended. With `--exclusive` it
   prints `EXECUTION HOLD REFUSED` and starts nothing unless that window is open and every slot is
   locked. It runs from a clean checkout. On another box it is a
   [leg](executions.md#a-leg-on-another-box), which takes no `--exclusive`: if that prints
   `WARNING: slot <n> is not held`, repeat a run that was going on then and gave a strange result.
   Until the window is concluded, a new batch or merge build waits or is refused, so conclude it at
   once. Then check the installed version and resume the PR's worker to merge.
4. **When GitHub shows the PR merged, update the other boxes** in the same way.
5. **Let go.** Send the notice below as a comment on every open PR and as the `note` in
   `reserve/<task>-base.json` of every task that has not landed: each assignment prints it. Delete
   the hold comments (`gh api -X DELETE repos/<owner/repo>/issues/comments/<id>`), answer the
   workers they stopped, remove `loops.stop` and start each `wave loop` again.

## What a worker does when it meets the failure

The notice says it:

    <library> went from <old> to <new> on <boxes>, for #<PR>, merged as <sha>. A tree without that
    commit now fails <tests> there. Bring the main branch in once, before your next run that reaches
    them; if a run is already assigned at a tree without it, do not start it: bring it in, then ask
    to rebind the run. That failure is not your change: do not update the expected output, look for
    a cause or report a flake. If one of these tests fails on a tree that has the commit, tell the
    coordinator.

A worker that reports one of these tests before the merge waits for the notice.

## If the PR does not merge

If its worker can clear the refusal within minutes, it merges again under the same holds. Otherwise
let its turn end, take back an auto-merge that its `merge` reports as armed, and restore the old
version as in step 3. Then read the PR on GitHub once more: if it landed after all, update the box
again and go on at step 4. If not, undo step 2 (delete the holds, answer the workers they stopped,
remove `loops.stop`, start the loops) and tell a worker that reported the failure to repeat its run.
Whoever adopts the wave in the middle of the step reads the PR, the board and the installed version,
and goes on from there.

Once the PR has merged, the way back is a PR that reverts it, by this same procedure.

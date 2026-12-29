# Updating a library that a box's checkouts share

Read this when a PR needs a new version of a library in an installation that every checkout on a
box reads (an opam switch, say), or when a test fails because such a library changed. From the
update to the merge, one side fails for a reason that is not in its code. So the update comes right
before the PR's merge, with no other merge between and no loop judging a tip on the wrong version.
The commands that try, install and restore a version are the project's, in its notes.

**First ask whether the merge and the update must meet.** From a private copy of the library,
changing nothing shared, the PR's worker runs the affected tests twice: the main branch with the new
version, and the PR with the old one. If both fail, do every step. Otherwise no merge needs holding:
do steps 2, 5 and 6, with step 5 for every box, the merging one too. When the main branch passes, do
them before the PR merges; when only the PR passes, after.

## The steps

1. **Get the PR ready.** Its review is cleared, its checks are green, and its worker has ended its
   turn just short of `merge` (say so in its task part). Write down the installed version, the
   command that restores it, the tests that fail on the main branch with the new version, and the
   boxes that have the library. The one where the PR's worker lives is the *merging box*, since
   `merge` builds there. Where another project's checkouts read the library too, its coordinator
   agrees first. If the PR's merge plan counts on a live loop (`merge-build --plan-only` says what
   it owes), get that run on record now: step 2 stops the loops.
2. **Stop the wave's drivers.** `touch` `drive.stop` and `loops.stop` in the wave directory and wait
   for `DRIVE STOPPED` and each loop's `STOPPED`. Until step 6 no review is relayed, no run assigned
   and no task launched; do none of that by hand either. (`halt` is not enough: it stops no merge, no
   review and no loop.) Runs go on, so let those on the merging box end: the loop's (`execution
   tip-run --wait <id>`, the id in its driver's last line; never cancel it) and each assigned one
   (`execution list --active --host <box>`; it is over when its worker's turn has ended on the
   result, which the driver concludes later). A red loop run is *On a red at the tip*
   ([integration-loop.md](integration-loop.md#on-a-red-at-the-tip)) first, and this step afterwards.
3. **Give the PR the next merge.** Post this on every other open PR of the repository, with
   `pr-review.sh comment <pr> --body-file <file>`, and keep the comment ids:

       ship-pr-evidence: owes coordinator-hold-post-no-result

       The coordinator holds this merge while <library> goes from <old> to <new> for #<PR>, and will
       delete this comment afterwards. Post no result for it. If your `merge` refuses because of it,
       end your turn with a status block.

   `merge` reads that first line before every call, at any head, and no option goes over it. A PR
   opened later needs none: its review waits for the driver. Take back an armed auto-merge (`gh pr
   merge <pr> --disable-auto`), and merge or push nothing yourself.

   A merge that read the comments just before yours can still land, however long it takes. **Go on only
   when none is left.** Where merges take the merge lease (`lease fleet` in
   `.github/ship-pr-merge-build`, or `.github/ship-pr-merge-turns`), they read and call while
   holding it, so seeing it free once, with your comments up, is the proof. On the anchor, look in
   `merge-leases/owner-<owner>/` (lower case) under `FLEET_ANCHOR_STATE`, by default
   `~/.local/state/issue-wave`: the lease is free when `<repo>.lock` is there and `<repo>.lease` is
   not. With neither, it is the wrong directory. If the `.lease` stays, its second field is the PR
   that holds it. Without a lease, or for that PR, the proof is that the worker's turn has ended
   (`fleet-worker.sh status`) with no `merge` of its own running.
4. **Update the merging box**, check which version is installed there, and resume the PR's worker to
   merge now. The base stands still, so `merge` builds once, with the new version.
5. **When GitHub shows the PR merged, update the other boxes**, each once its own runs have ended as
   in step 2. Note the time of each update.
6. **Let go.** Send the notice below: on every open PR, as the `note` in `reserve/<task>-base.json`
   of every task that has not landed, with a PR or without (each assignment prints it), and with
   `unstick --message` to each live Claude worker that has no PR yet. Delete the hold comments (`gh
   api -X DELETE repos/<owner/repo>/issues/comments/<id>`) and answer the workers they stopped. Then
   remove both stop files and start `wave drive` and each `wave loop` again; a loop whose last run
   was red or cancelled needs `--resume-after <id>`. A note stays until its branch has landed, since
   a tree without the merge fails on an updated box however much later it runs.

## What a worker does when it meets the failure

The notice says it:

    <library> went from <old> to <new> on <box> at <UTC time>, <...>, for #<PR>, merged as <sha>.
    Repeat any run that was going on there at that time, passed or failed: it may have read both.
    A tree without that commit fails <tests> there, and nothing else. Bring the main branch in once,
    before your next run that reaches them. Do not start a run already assigned at a tree without it:
    bring it in, then rebind the run. The failure is not your change: do not update the expected
    output, look for a cause or report a flake. If one of these tests fails on a tree that has the
    commit, tell the coordinator: the box may have been missed.

A worker that reports one of these tests before the merge waits for the notice: there is nothing to
bring in yet.

## If the PR does not merge

If its worker can clear the refusal within minutes, it merges again under the same holds. Otherwise,
and whenever you adopt a wave in the middle of the step, first make sure that no merge of this PR is
still going: post the hold on it too, take back an armed auto-merge, and wait for step 3's proof.
Then read the PR on GitHub. If it has merged, delete that hold and go on at step 5. If it has not,
restore the old version on the merging box, the only one changed so far, and check that a listed test
passes there at the main branch's tip. While either answer is missing, restore nothing and keep the
holds.

Then do step 6 with this notice instead: `<library> is back at <old> on <box> since <UTC time>.
Repeat any run that was going on there since <the update's UTC time>, passed or failed. There is
nothing to bring in.` The next attempt starts again at step 1.

Once the PR has merged, the way back is a PR that reverts it, which is this same procedure with the
versions exchanged.

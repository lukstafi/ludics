# Updating a library that a box's checkouts share

Read this when a PR needs a new version of a library in an installation that every checkout on a
box reads (an opam switch, say), or when a test fails because such a library changed. From the
update to the merge, one side fails for a reason that is not in its code. So the update comes right
before the PR's merge, with no other merge between and no loop judging a tip on the wrong version.
The commands that try, install and restore a version are the project's, in its notes.

**First ask whether you need this.** From a private copy of the library, changing nothing shared, the
PR's worker runs the affected tests twice: the main branch with the new version, and the PR with the
old one. If the main branch passes, update every box first and merge as usual. If the PR passes,
merge first and update afterwards. Only when both fail do you need the steps below.

## The steps

1. **Get the PR ready.** Its review is cleared, its checks are green, and its worker has ended its
   turn just short of `merge` (say so in its task part). Write down the installed version, the
   command that restores it, the tests that fail on the main branch with the new version, and the
   boxes that have the library. The one where the PR's worker lives is the *merging box*, since
   `merge` builds there. Where another project's checkouts read the library too, its coordinator
   agrees first. If the PR's merge plan counts on a live loop (`merge-build --plan-only` says what
   it owes), get that run on record now: step 2 stops the loops.
2. **Quiet the boxes.** Start only when `fleet-worker.sh halted` shows no halt: a second `halt`
   would only reword the standing one, and step 6 would lift it. `touch <wave dir>/loops.stop` ends
   every loop's driver and leaves its run running. `fleet-worker.sh halt "<library> <old> to <new>
   for #<PR>, <merging box> first"` keeps new tasks from launching and new runs from being assigned,
   and tells an adopter what is under way. It stops no merge, loop or running batch. Then let the
   runs in progress on the merging box end: the loop's (`execution tip-run --wait <id>`, the id in
   its driver's last line; settle a red before you go on) and the assigned ones (`execution list
   --active --host <box>`). If one is too long to wait for, its worker stops it, you conclude it
   `cancelled`, and it is asked for again after step 6. Always wait out a measurement. A worker's
   short batch may straddle the update; the notice below tells its owner to repeat it.
3. **Give the PR the next merge.** Post this on every other open PR of the repository, and on any
   opened before step 6, with `pr-review.sh comment <pr> --body-file <file>`, and keep the comment
   ids:

       ship-pr-evidence: owes coordinator-hold-post-no-result

       The coordinator holds this merge while a shared library is updated, and will delete this
       comment afterwards. Post no result for it. If your `merge` refuses because of it, end your
       turn with a status block.

   `merge` reads that first line before every call, at any head, and no option goes over it, so it
   also stops a merge that is already waiting. A message to the workers is not enough: a cleared PR
   merges without asking, and `wave deliver` reaches only a worker whose turn has ended. Web merges
   and direct pushes read no comment, so make none, and an auto-merge already armed is taken back
   with `gh pr merge <pr> --disable-auto`. A merge past its last read lands within moments: give it a
   minute, then read the tip.
4. **Update the merging box**, check which version is installed there, and resume the PR's worker to
   merge now. The base stands still, so `merge` builds once, with the new version.
5. **When GitHub shows the PR merged, update the other boxes**, each once its own runs have ended
   as in step 2.
6. **Let go.** Post the notice below on every open PR and put it in the `note` of each one's
   `reserve/<task>-base.json`, which every later assignment prints. Delete the hold comments
   (`gh api -X DELETE repos/<owner/repo>/issues/comments/<id>`) and answer the workers they stopped.
   Run `resume-launches`, remove `loops.stop` and start each `wave loop` again. A head without the
   merge fails on an updated box however much later it runs, and the driver assigns such a run
   without looking, so the note stays until every branch cut before the merge has landed.

## What a worker does when it meets the failure

The notice says it:

    <library> is now <new> on <boxes>, for #<PR>, merged as <sha>. A tree without that commit fails
    <tests> there, and nothing else. Bring the main branch in once, before your next run that
    reaches them. Do not start a run already assigned at a tree without it: bring it in, then rebind
    the run. If you have already met the failure, it is not your change: do not update the expected
    output, look for a cause or report a flake, only repeat the run on the new tree. If one of these
    tests fails on a tree that has the commit, tell the coordinator: the box may have been missed.

A worker that reports one of these tests before the merge waits for the notice: there is nothing to
bring in yet.

## If the PR does not merge

Read the PR on GitHub first. `merge` can exit without knowing whether it landed, and while you do
not know, restore nothing. An adopter who finds the step half done starts with the same read, and
goes on at step 5 when the PR has merged. If its worker can clear the refusal within minutes, it
merges again under the same holds. Otherwise take back an auto-merge if one is armed, then restore
the old version on the merging box, the only one changed so far, and check that a listed test passes
there at the main branch's tip. Then do step 6 without the notice. The next attempt starts again at
step 1.

Once the PR has merged, the way back is a PR that reverts it, which is this same procedure with the
versions exchanged.

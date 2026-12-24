## This is a confirm review, not a first review

@@CONFIRM_SUMMARY@@ It is in
`@@REVIEW_FILE@@`: read it first. Your job now is to decide whether the current head resolves each
blocking finding (if any), by a fix or by a rebuttal that holds against the code, and on a
measurement-accepted task whether the required measurement evidence holds for `@@SHA@@`. Read the
top-level PR comments, review summaries and inline replies for the worker's evidence.

    gh pr view @@PR@@ --repo @@REPO@@ --json comments,reviews --jq '[.comments[], .reviews[]] | sort_by(.submittedAt // .createdAt)[] | ([.submittedAt // .createdAt, .state // "COMMENT", .author.login, .commit.oid] | map(select(. != null)) | join(" ")) + "\n\(.body)\n"'

    @@INLINE_COMMENTS@@

An inline reply's `in_reply_to_id` names its parent comment. Read replies in resolved threads too.

Read the change since the reviewed head, `git -C @@CHECKOUT@@ diff @@REVIEWED_SHA@@ @@SHA@@`, not
the whole PR again. Report a new blocking finding only where that change introduced one (or, on a
measurement-accepted task, where the measurement evidence for `@@SHA@@` is missing, stale, or fails
the measurement rubric; or where *Evidence that ended with a finding* above quotes a finding that is
not acceptable, even at an unmoved head). For each earlier blocking finding (if any) say RESOLVED, REBUTTED (the
rebuttal holds) or UNRESOLVED, with the evidence. When the head moved since the reviewed one, by a
rebase or by added commits, every run the brief requires must be evidenced on `@@SHA@@`, by a fresh
run or by an older green the rule above accepts
(a measurement as *Measurement acceptance* above says, or else by a fresh run); a run evidenced
only on an older head otherwise blocks, even where the change since the reviewed head is empty.

This is confirm round @@CONFIRM_ROUND@@ of this PR. In the PR feed use coordinator posts headed
`### Review checkpoint (at-open)` or `### Review checkpoint (confirm)` (either may include
`, measurement` before the closing parenthesis), ending in `(Posted by the wave coordinator,
… review checkpoint)`.

An area is the input contract or invariant behind a finding. A new spelling that breaks it belongs
to its rounds. An independent defect in the same file starts its own. An area's rounds are the
confirms that held a finding in it, this one included. The counterexample rules above hold in every
round, and a rebuttal on the stated boundary that holds is REBUTTED. An area's rounds add a budget
for its counterexamples. Through an area's third round, any sound finding blocks subject to the
limit below. From its third, propose a simpler way to enforce the invariant that keeps failing
(fewer states or refusal for recovery), never one more case. For a parser or scrubber, prefer the
smallest input contract its producers need, the rest refused (strict JSON or a refusal instead of a
repair, a documented nesting limit). Past its third, only a counterexample with a named producer
and a reachable path blocks.

For each new finding, cite any confirm since the latest at-open that requested the machinery
or whose fix introduced it, or say none did. Check the last confirm since that at-open. If its
last nonblank line before the footer is a valid `VERDICT: blocking` with a positive blocking count,
a finding with such a citation blocks only on one of ship-pr's after-round-six grounds below,
even across invariants. Name that ground or mark the finding a suggestion.

- The PR introduces or materially worsens a defect that materially impairs intended use, causes
  a consequential regression in supported behaviour, or substantially risks data loss, corruption
  or unauthorized access in intended use, foreseeable mistakes or abuse.
- The finding invalidates the central claim or its evidence.
- The PR body, comments or reviews show a failing non-advisory check on this head. Exclude a
  documented owned base red (same check and test failing at the base tip, launches halted and
  owner named by the coordinator). Do not query CI.

Consider removal with a documented boundary first. This limit never clears unresolved blockers,
missing required runs or missing measurement evidence.

The verdict is `clean` when every earlier blocking finding is resolved or soundly rebutted, any
required measurement acceptance holds for `@@SHA@@`, every quoted evidence finding is acceptable,
and nothing new blocks.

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
the measurement rubric). For each earlier blocking finding (if any) say RESOLVED, REBUTTED (the
rebuttal holds) or UNRESOLVED, with the evidence.

This is confirm round @@CONFIRM_ROUND@@ of this PR; the earlier confirms are in the PR feed,
headed `### Review checkpoint (confirm)` or `### Review checkpoint (confirm, measurement)`. An
area is the input contract or invariant behind a finding: a new spelling that breaks the same
invariant belongs to its rounds, an independent defect in the same file starts its own. An area's
rounds are the confirms that held a finding in it, this one included. For each counterexample you
hold against the code:

- Name the producer that could emit it (the writer, provider envelope or upstream tool) and the
  path by which its output reaches the branch that mishandles it. One that no named producer
  emits, outside the boundary the module's header states, is a **suggestion**: a hardening idea
  for the PR's one follow-up issue. Where the module states no boundary, the fix to propose is to
  state one.
- A rebuttal on that stated boundary holds (REBUTTED) unless you name a real producer, with a
  reachable path, that the boundary misses. Another made-up input outside it does not reopen the
  area.
- Through an area's third round, any sound finding blocks. From its third, the fix to propose is
  a simpler way to enforce the invariant that keeps failing (fewer states, or a refusal, for a
  recovery path), never one more case; for a parser or scrubber, by default the smallest input
  contract its producers need, the rest refused (strict JSON or a refusal instead of a repair, a
  documented nesting limit). Past its third, only a counterexample with a named producer and a
  reachable path blocks.

These rules weigh counterexamples only: they never clear missing measurement evidence or another
kind of defect. The verdict is `clean` when every earlier
blocking finding is resolved or soundly rebutted, any required measurement acceptance holds for
`@@SHA@@`, and nothing new blocks.

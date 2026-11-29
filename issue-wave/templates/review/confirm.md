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
rebuttal holds) or UNRESOLVED, with the evidence. The verdict is `clean` when every earlier
blocking finding is resolved or soundly rebutted, any required measurement acceptance holds for
`@@SHA@@`, and nothing new blocks.

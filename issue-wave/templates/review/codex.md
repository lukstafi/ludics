## This review runs in a read-only sandbox (no network)

Your sandbox is `read-only` with no network access, so `gh` commands will not reach GitHub. Read
the PR's diff locally from `@@CHECKOUT@@` as

    git -C @@CHECKOUT@@ diff @@FORK@@ @@SHA@@

Read the snapshotted GitHub metadata (fetched at head `@@SHA@@`) from these local files instead of
calling `gh`:

- PR title, body, refs, top-level comments and review summaries: `@@PR_FILE@@`
@@CONTEXT_FILES@@

Do not run builds or test suites (a run here takes none of the box's run-time slots, and proves
nothing the review needs). Your final message is posted on the PR for you.

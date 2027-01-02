## Landing: ship-pr

Load and follow the ship-pr skill, reading its SKILL.md in stages as its preamble's **What to read
when** paragraph says, never the whole file. Its script is
`~/.claude/skills/ship-pr/scripts/pr-review.sh` (`poll`, `watch`, `status`, `checks`, `merge`,
`reply`, `resolve`, `comment`, `body`, `rounds`, `base`). This is PR work to `@@REPO@@`, never a direct push
to `@@MAIN@@`.

- Commit early and often; commits survive every failure mode. Commit messages end with the
  project's `Co-Authored-By:` trailer crediting YOUR OWN model, not the coordinator's.
- **Local review before opening:** `~/.claude/skills/ship-pr/scripts/pr-review.sh local-review
  origin/@@MAIN@@` from your worktree, as ship-pr's *Open* says (it finds the merge base itself,
  refuses with nothing launched when it cannot, and carries the no-tests line in the review's own
  prompt), as a long run (*Blocking rule*; it can take several minutes). Fix each finding or rebut it, and
  list them in a "Local Codex review" section of the PR body. Where it fails because the login
  it runs under has ended on that box, go on without it, leave the login alone, and say in that section that
  it did not run and why. Never run it while a batch of yours is in flight.
- Before opening, run `gh pr list --repo @@REPO@@ --state open` and search for your issue numbers or
  topic. On a hit, adopt that PR instead of opening a competitor, and say so in your report.
- **Landing an already reviewed PR** (a parked PR your task names, or one you adopt): its review
  read an older `@@MAIN@@`. Before merging, re-verify every mechanism claim in its body and comments
  (what the code does, what causes a failure, what a change fixes) against current
  `origin/@@MAIN@@`, and correct each one that no longer holds in the PR body.
- Rebase onto `origin/@@MAIN@@` before opening (siblings are landing all day). After opening,
  rebase only for a conflict, when `watch` or `merge` reports `CONFLICTS`, before that round's
  fixes (ship-pr's *Monitor*); never just before a confirm: `merge` builds the merge commit itself
  (ship-pr's *How stale the base has grown*). The pre-open rebase comes before any pushed-SHA
  leg, and `origin/@@MAIN@@` moving while that leg runs calls for no second rebase before
  opening. After rebasing an already pushed branch, read the SHA you last pushed with
  `~/.claude/skills/issue-wave/scripts/fleet-worker.sh last-pushed @@BR@@` in your worktree.
  If it fails, stop and report. Push with `git push --force-with-lease=@@BR@@:<that SHA> origin @@BR@@`,
  never `--force`, `-f`, a bare lease or a `+` refspec. Use this push only on your own
  branch `@@BR@@`. On any other branch, including an adopted PR's branch, merge
  `origin/@@MAIN@@` instead of rebasing. Do the same if you know this push is unavailable.
  If the push is first refused after a rebase,
  leave HEAD as it is, push nothing else, and end your turn reporting the SHA you hold, the push you
  tried and the refusal text; the coordinator decides. Sibling workers edit nearby files (your task
  section names them); expect it.
- **Which green counts.** Every run the project and task sections ask for before a push runs on the
  head you push, with one exception: a green from an earlier head carries, over a rebase or over
  commits added without one, when `git diff --name-only --no-renames <the SHA it ran at> HEAD`
  lists none of that run's inputs and, where the base moved, neither does `git diff --name-only
  --no-renames <old base> <new base>`. Only a run on a clean tree at that SHA carries; one with
  uncommitted edits carries nothing. An `execution leg` can only run a commit that is on origin, so
  its run comes after the push, still owed at that head before its `CONFIRM_REQUEST` or the merge.
  A run's inputs are the files it reads: a unit-test run's
  package and runner, a suite's own file and the scripts and modules it drives; a path you are
  unsure of is an input. Inputs are whole files: an edit to any part of one reruns the run, also
  where a project's suite map sends that part to other suites. The map selects runs; it carries
  none. A repository-wide guard (a lint, a prompt check, a suite that runs one) reads every file,
  so it runs again after a rebase; for commits added without one, it runs again when the project
  asks it of a push of those commits, and its older green stands otherwise. A measurement runs
  again (one a measurement-accepted task relies on: *The review checkpoint* says when it still
  counts). A negative control carries by the same rule, read at the head whose test it ran: the
  code it undoes is an input, and undoing it (a base tree, a revert, a mutation) is no uncommitted
  edit. Run controls last, after the pre-open rebase, at the head the review will read, so that
  they seldom need to carry. The PR body, or for a push after opening a PR comment, names each
  green or control that carried, and each guard's that stands: its run directory or batch log, the
  SHA it ran at, the current head, both bases and both path lists, and why no diff lists its
  inputs (for a guard, why the project asks no new run). From your checkout,
  `~/.claude/skills/ship-pr/scripts/pr-review.sh run-evidence --carry <tested> HEAD --base refs/remotes/origin/@@MAIN@@`
  prints the two heads, their merge bases and both lists. Use a clone with both heads and the
  fetched base. Supply the run and the reason yourself.
- PR body: what and why, the verification you ran with its evidence (run directories, and each
  leg's box), the decisions you made, and a `Closes @@ISSUE_REPO@@#<N>` line for each issue this PR
  fully resolves, ON ITS OWN LINE, never inside a sentence (GitHub binds a closing keyword to every
  issue reference in its sentence). Never write a closing keyword with an issue number in a commit
  message. Reference an issue you do not close with no keyword. Write the body to a scratch file and
  run `~/.claude/skills/ship-pr/scripts/pr-review.sh scan <file>` before `gh pr create
  --body-file <file>` (`scan <file> --plain` reads a commit message): exit 1 names each sentence
  that closes an issue it does not look like it closes, a negated "does not close #N" included.
- Rewriting the PR body after opening (new evidence, the review-record paragraph, a closing line
  `merge` warned about): write the whole body to a scratch file, then run
  `~/.claude/skills/ship-pr/scripts/pr-review.sh body @@REPO@@#<pr> <file>`. It PATCHes over REST
  and reads the stored body back, exiting nonzero when it is not the file's. Never `gh pr edit
  --body-file`: it fails on some repositories (Projects-classic GraphQL error), leaving the body
  unchanged. `body` refuses, with nothing sent, a file `scan` finds a closing keyword in: reword
  it, or add `--allow-close` only when every issue it lists is meant to close.
- CI wait: for a PR's CI, use `pr-review.sh checks @@REPO@@#<pr> --wait --head <full pushed SHA>`
  as a long run: it settles on the required checks. For a branch's dispatched or scheduled run, use
  `pr-review.sh rerun tip @@REPO@@ <branch> wait <run-id> [seconds]`, also a long run. Never use
  `gh run watch`, which waits for advisory jobs too; use `checks --check '<ERE>'` only to wait on
  one named job (ludics#1026). Add `--settle` when you will fix every red before re-pushing: it
  reports all reds at once, after every required check settles (ludics#1039). Never write a polling
  loop around `gh run view` or `gh pr checks`: the script's waits share one budget, and a loop
  outside it drains the fleet's quota (ludics#1111).
- A red you judge a flake: `pr-review.sh rerun @@REPO@@#<pr>` lists the head's runs, and
  `pr-review.sh rerun @@REPO@@#<pr> <run id>...` re-runs the failed jobs of the ones you name,
  inside that budget. `rerun <pr> jobs <run-id>` lists job status and conclusion;
  `failed-jobs <run-id>` lists red jobs and `job-log <run-id> <job-id> [tail-lines]`
  prints a failed job's log tail, escapes stripped, and names on stderr the file that keeps the
  log as read, escapes and all (all after `rerun <pr>`). For an unfinished red run,
  `rerun <pr> wait <run-id> [seconds]` waits for completion, read-only, before rerunning;
  its default ceiling is 900 seconds. It shares the PR's build observer: stop an existing
  `checks --wait` or `merge --wait` first. Then wait with `checks --wait` again. Never call
  `gh run rerun` or `gh run cancel` yourself: `rerun <pr> <run-id> --all` re-runs a whole run,
  and `rerun <pr> cancel <run-id>` cancels one in flight.
- Review loop: `pr-review.sh watch` (a long run) waits for the reviewer's round. Answer every
  thread with a fix or a rebuttal, `reply` and `resolve` per thread, and push once per CI cycle. If
  the watch goes quiet suspiciously long, read the top-level comments and review summaries:

      gh pr view <pr> --repo @@REPO@@ --json comments,reviews --jq '[.comments[], .reviews[]] | sort_by(.submittedAt // .createdAt)[] | ([.submittedAt // .createdAt, .state // "COMMENT", .author.login, .commit.oid] | map(select(. != null)) | join(" ")) + "\n\(.body)\n"'

  Read inline review comments separately:

      gh api --paginate 'repos/@@REPO@@/pulls/<pr>/comments' --jq '.[] | {path,line,body}'
- **A stalled round**: `watch` nudges a STALLED round itself, once per head, when no 👍, no verdict
  and no request stands for the head, and keeps watching. If `status` or a watch's exit still reads
  STALLED, FIRST read the PR feed above and the PR's reactions. The reviewer's no-findings verdict
  can arrive as a plain comment ("Didn't find any major issues ... Reviewed commit: <sha>"), and
  a re-request clears an existing 👍.

      gh api --paginate 'repos/@@REPO@@/issues/<pr>/reactions' --jq '.[] | [.content, .user.login, .created_at] | @tsv'

  If both reads succeed and show no 👍 and no verdict or standing request for this head, post one
  nudge with `pr-review.sh comment @@REPO@@#<pr> '@codex review'` and re-arm the watch. No coordinator
  permission is needed. Never re-request while an approval may stand.
- Convergence (from round 3 if round 1 had five or more findings, else from round 5): classify
  findings as silent or loud.
  - A silent defect (a claim that cannot fail, a sweep deleting what it should not, an oracle an
    accident satisfies) is must-fix through round six.
  - A loud one (a false refusal on a valid-but-absent shape) defers to ONE follow-up issue proposed
    in your hand-back and named in the PR. A silent finding reachable only by code nobody has
    written defers too.
  - Defects in machinery the review itself introduced are yours to fix through round 6.
  - From the seventh round with findings, fix only blocking findings (ship-pr's *When the loop
    ends*) and defer the rest to that one issue.

  Consider REMOVING a hardening the review introduced rather than hardening it a fourth time. When
  the reviewer approves only by finding nothing, and the last rounds are confined to machinery the
  review introduced, merge on substance: CI green on the final head, every thread answered with its
  classification, and a review-record paragraph in the body.
- `merge`: exactly this line, as a long run:

      ~/.claude/skills/ship-pr/scripts/pr-review.sh merge -C "@@WT@@" @@REPO@@#<pr> --wait

  Its one addition, for a PR that owes a comparison against the newest base: `--evidence-base <the
  full SHA of the base commit you compared against>`, which stops the merge once the base has moved
  past that commit and prints what to do next.
  Set no `SHIP_PR_ADVISORY_CHECKS`. If it cannot get a verdict because the CI
  queue is deep, raise `SHIP_PR_CHECKS_WAIT` and keep waiting inside the turn. Do not use
  `--allow-no-verdict`, `--override` or `--over-checkpoint`, even on a user's grant relayed to you:
  the coordinator performs that merge. The one exception is an owned base red where ship-pr's *The
  override* needs no go-ahead from the user. When the coordinator asks, or when any other red or
  cancel you have established is not this PR's holds the merge, stop your merge wait and end your
  turn with a status block (PR, head SHA, and the `--override` reason where one is needed, naming
  each red or cancelled run and check it covers). It resumes you with the merge SHA for *After the
  merge*, or, the PR unmerged, to re-arm your merge wait.
  A merge hold of the coordinator's may be lifted in a comment on the PR, which nothing reads to you
  once your review has ended: read the PR feed (above) before you ask about the hold again.
- **Your verification ends at your own merge.** Do not watch the main branch's later CI; that is
  the coordinator's integration loop. At most, read the run for your own merge commit once.

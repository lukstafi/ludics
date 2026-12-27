#!/usr/bin/env bash
# Focused fixture tests for pr-review.sh's `merge`: the binding of the merge to the head the build
# signal was read for, the refusals of a --require-green (close-out) merge (ludics-lite#39), what an
# --override waives and what it leaves to --wait (ludics-lite#392), and the closing-keyword scan of
# the PR body that runs before the merge is issued (ludics-lite#227), and the same scan over the
# messages of the PR's commit series (ludics-lite#296).
# The build signal is read through the fixture `gh` below with the plainest feeds that carry each
# case's verdict (a check list, one run, a commit date); the gate's own behaviour is
# test-pr-review-checks-absent.sh's. BLACK-BOX (ludics-lite#403): no case calls or replaces an
# internal function, so the cases judge the shell and the Python implementation alike.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
# shellcheck source=test-pr-review-lib.sh
source "$SCRIPT_DIR/test-pr-review-lib.sh"

# One brace group over everything below the preamble, so bash parses the rest of this file WHOLE
# before the first case runs and an edit landing mid-run cannot resume the shell at a shifted
# offset; the `exit` at the foot means it never comes back to the file for a next command
# (ludics-lite#10, #247). The `{` opens BELOW the sources, not above them: bash binds a function's
# `declare -F` location when it PARSES the definition, so inside a group that also holds the
# sources every definition here is parsed first and the libraries' bindings land last -- and the
# shadow guard (ludics-lite#46) then reads every suite function as still the library's, refusing a
# declared stub and accepting an undeclared shadow in silence. scripts/check-parse-guards.sh
# checks the shape, and says what may stand above the `{`.
{

REPO=example/repo
test_tmpdir TEST_ROOT merge-test
OUT_FILE="$TEST_ROOT/out"
ERR_FILE="$TEST_ROOT/err"
CALLS_FILE="$TEST_ROOT/calls"

CURRENT_HEAD=head-sha
SKIPS_ONLY=""                          # the head's checks all skipped/neutral
CHECK_ROWS=""                          # nonempty = the head's check runs, as row() rows (class,
                                       # name, conclusion, url, check suite), one per line
CHECK_ROWS_LATER=""                    # nonempty = the rows from the SECOND check-run read on
NO_CHECKS=""                           # the head carries no build check and no workflow run; its
                                       # commit is older than the run-creation grace, so the gate
                                       # reads that as ABSENT when WORKFLOW_COUNT is 0
WORKFLOW_COUNT=0                       # the repository's listed workflows (no .github/workflows at
                                       # either end): past the grace a run-less head in a repository
                                       # with one is no verdict (ludics#1658)
MERGE_STATE="merged=true state=MERGED" # what REST says after the merge call
AUTO_MERGE_ARMED=""                    # nonempty = that read finds auto-merge armed
MERGED_HEAD=""                         # nonempty = the head that read answers (`-` = none); empty = CURRENT_HEAD
MERGED_COMMIT=merge-commit-sha         # and the merge commit it answers
# nonempty = the PR has landed before the next eligible merge call, or before its post-refusal
# REST probe. A configured first-call failure still takes precedence in the merge stub.
ALREADY_MERGED=""
MERGE_QUEUE=""                         # nonempty = the base has a merge queue
MERGE_NOT_MERGEABLE=""                 # nonempty = the FIRST pr merge call fails as not mergeable
MERGE_BASE_MODIFIED=""                 # nonempty = the FIRST pr merge call loses a race to the base
MERGE_REFUSAL=""                       # nonempty = every pr merge call is refused by gh with it
HEAD_AFTER_MERGE=""                    # nonempty = what the head re-read after a refusal answers
PR_BASE=main                           # the branch this PR targets
BASE_LATER=""                          # nonempty = the base read answers with this from the 2nd on
DEFAULT_BRANCH=main                    # the repository default branch
DEFAULT_BRANCH_FAIL=""                 # nonempty = the default-branch read answers with a 404
DEFAULT_BRANCH_FAIL_LATER=""           # nonempty = it answers with a 404 from the SECOND read on
PR_BODY="A body with nothing to close."  # what the body read answers with
PR_BODY_LATER=""                       # nonempty = what the SECOND body read on answers with
BODY_FAIL=""                           # nonempty = the body read answers with a 404
THREADS_JSON='[]'                      # the PR's review threads (review_thread rows)
THREADS_JSON_LATER=""                  # nonempty = what the threads read answers with from read THREADS_LATER_AT on
THREADS_LATER_AT=2
FAIL_GRAPHQL=""                        # nonempty = the review-threads read gets a 503
HOLD_READS_FAIL_UNTIL=""               # nonempty = the threads and comments reads get a 503 until this file exists
# The review checkpoint's posts (checkpoint.py, #1242): the PR's issue comments as the endpoint
# serves them (checkpoint_post rows); CHECKPOINT_FAIL nonempty = that read gets a 503. The
# --over-checkpoint post is logged as CALL over-checkpoint and its body kept in the file below.
CHECKPOINT_COMMENTS='[]'
CHECKPOINT_COMMENTS_LATER=""           # nonempty = what the SECOND checkpoint read on answers with
CHECKPOINT_FAIL=""
MERGE_GATEWAY_ONCE=""                  # nonempty = the FIRST pr merge call is refused at the gateway (a 503)
SERIES_JSON=""                         # the PR's commits as the endpoint serves them (see reset)
SERIES_JSON_LATER=""                   # nonempty = what the SECOND series read on answers with
SERIES_COUNT=""                        # nonempty = the commit count the PR states, over the rows'
SERIES_FAIL=""                         # nonempty = the commits read answers with a 503
ADVISORY_FAIL=""                       # nonempty = the advisory-list read answers with a 503
# An ABSENT verdict's base, re-read before each merge attempt (ludics-lite#523). The gate reads
# base-sha until BASE_MOVE_AFTER_READS base re-reads; from then on, every read answers BASE_MOVED
# when it is set.
BASE_MOVED=""
BASE_MOVE_AFTER_READS=1                 # which explicit base re-read first sees BASE_MOVED
BASE_READ_FAIL=""                      # nonempty = the merge loop's base read answers with a 503
HEAD_AFTER_MOVE=""                     # nonempty = the head the gate reads once the base moved
MOVED_RUN_RC=""                        # 4 = once the base has moved, a run is queued on it (no verdict)
BASE_KEEPS_MOVING=""                   # nonempty = every base read answers a base no read gave before
CHECKS_FAIL=""                         # nonempty = the head's check-run read does not answer
# The gate's per-round head re-read (ludics-lite#795): a number = that many of them answer a 503
# before the rest answer; `always` = none ever does; `refused` = every one answers a 404.
HEAD_REREAD_FAIL=""
# The branch-tip read (branchtip.py, #960). BRANCH_TIP nonempty = the tip the refs API answers, else
# the PR's head; BRANCH_TIP_LATER = it, from the SECOND refs read on, so a lag can start mid-merge.
# BRANCH_TIP_FAIL: 404 = the refs read answers Not Found, 503 = it never answers; 503-later = it
# answers once and then does not. HEAD_REPO = the PR's head repository (a fork's, or `-` when the
# PR reads none). PR_OPEN_STATE = the state that read answers.
BRANCH_TIP=""
BRANCH_TIP_LATER=""
BRANCH_TIP_FAIL=""
HEAD_REPO=""
PR_OPEN_STATE=open
# A round's check-run and workflow-run reads (ludics#808), as HEAD_REREAD_FAIL: a number = that many
# calls answer a 503 before the rest answer; `always` = none ever does; `refused` = every one a 404.
CHECKS_READ_FAIL=""
RUNS_READ_FAIL=""
# The merge build (ludics-lite#611): the head the gate reads, the base branch's tip the drift read
# anchors on, the drift's two compares, the repository's .github/ship-pr-merge-build, and the
# directory merge runs in (a clone of the fixture remote; build_fixture below).
GATED_HEAD=head-sha
BASE_TIP=base-tip
BUILD_LIVE_REMOTE=""                   # a moving-base case reads main from this bare repository
BUILD_LATER=""                         # a successor already in the bare repository's object store
BUILD_TIP_LATER=""                     # an ill-shaped live-tip answer after the build
BUILD_TARGET_LATER=""                  # a retarget after the build
BUILD_HEAD_TARGET_NULL=""              # a present live head ref with no target after the build
BUILD_MOVE_ON_CALL=""                  # first merge write advances main and returns this refusal
COMPARE_FORWARD=""                     # nonempty = the compare from the tip to the head (the PR's paths)
COMPARE_REVERSE=""                     # nonempty = the compare from the head to the tip (the base's)
MERGE_BUILD_CONFIG=""                  # nonempty = the config's contents; empty = no file (a 404)
MERGE_BUILD_CONFIG_FAIL=""             # nonempty = the config read answers with a 503
MERGE_TURNS=""                         # the body of .github/ship-pr-merge-turns; empty = no such file
MERGE_REF_COMMIT=""                    # nonempty = the merge commit the PR's run tested, as git/commits serves it
MERGE_CWD=""                           # nonempty = the directory merge runs in
MERGEABLE=true                         # what the mergeable read answers; FAIL = it does not answer
# A --wait's conflict preflight (ludics-lite#729): "<mergeable> TAB <mergeable_state>" as the read
# answers it, the first read MERGEABILITY, every later one MERGEABILITY_LATER when that is set;
# FAIL = the read does not answer.
MERGEABILITY=$'true\tclean'
MERGEABILITY_LATER=""
# The gate's own conflict read (ludics#1110): the mergeable_state it answers; FAIL = it does not answer.
CONFLICT_STATE=clean
HEAD_RUNS=""                           # nonempty = the head's workflow runs, as the feed's JSON
RUN_JOBS=""                            # nonempty = every run's jobs, as the feed's JSON (no RUNNER_CASE)
# #873: nonempty = what the head's runs and their jobs read once the PR merge call was made, for the
# cancel after a landing (its re-read by id and its jobs read).
HEAD_RUNS_AFTER_MERGE=""
RUN_JOBS_AFTER_MERGE=""
RUNNER_WRITE_GATEWAY=""                # nonempty = a run cancel or rerun of that run id gets a 502
RUN_JOBS_LATER=""                      # nonempty = what the gate's jobs read answers from its 2nd read on
PUSH_LOG_FAIL=""                       # nonempty = the activity log, which dates the head's push, does not answer
STATE_FAIL=""                          # nonempty = the merged-state read after the call does not answer
DISABLE_AUTO_FAIL=""                   # nonempty = `pr merge --disable-auto` is refused
MERGE_QUEUE_FAIL=""                    # nonempty = the merge-queue read gets a 503
# A build job that never got a runner (ludics-lite#560/#728; prreview/runners.py). RUNNER_CASE names
# the head run's story: `no-runner` (run 100 completed cancelled, its job cancelled with no step
# and no runner) or `never-started` (run 100 in flight, its job queued since the head was pushed,
# while run 130 of the same workflow has a job on the same labels running). The recovery's writes
# (`run cancel`, `run rerun`) are logged and leave a marker; after the cancel the run reads
# completed with its job no runner took, and after the rerun it reads as attempt 2 -- the same
# story again, unless RUNNER_RECOVERS is set: then green. `capped` (#928) is run 100 completed
# cancelled by its job's own timeout-minutes cap: steps ran on a named runner, no red, no NO RUNNER.
# `advisory-capped` (ludics#958) is run 100 completed cancelled with its `build` job passed and only
# its advisory `claude` job (the default list's) cancelled at its cap, before a rerun and after it.
# `red` (#1065) is run 100 completed failure, its `build` job failed, before a rerun and after it;
# `advisory-red` is run 100 completed failure with `build` passed and only `claude` failed.
RUNNER_CASE=""
RUNNER_RECOVERS=""
RUNNER_WRITE_FAILS=""                  # `cancel` or `rerun`: GitHub refuses that write (403), #1484
RUNNER_EVENT=pull_request              # run 100's event; workflow_dispatch = an evidence dispatch (#1036)
# The "from the SECOND read on" switches above are counted by the lib's fixture_call_count, under
# the names body, base and default-branch: every call runs the fixture in a fresh bash of its own
# (the forward's bridge), so a variable it increments dies with that shell, and the count has to travel
# in a file -- as CALLS_FILE already does. Three hand-rolled files did this before (ludics-lite#274).
# Each count is captured with its status and a failure returned before an answer is chosen: a
# `[ "$(...)" -ge 2 ]` over a count that could not be made is merely false, and the fixture would
# then answer the FIRST-read shape with a clean status, passing a case that never reached the
# later-read behaviour it exists for (review round 1 of ludics-lite#301).

# The head's check runs as the commits/<sha>/check-runs feed serves them, for the <n>th read: row()
# rows turned into the feed's objects (a `pending` conclusion is the null of a check still running;
# a row with no fifth column has no check suite).
check_runs_answer() { # <n>
  local rows
  if [ -n "$RUNNER_CASE" ]; then
    case "$(runner_state)" in
    recovered) rows=$(printf 'green\tbuild\tsuccess\thttps://example/build\t1') ;;
    norunner | capped) rows=$(printf 'nogo\tbuild\tcancelled\thttps://example/build\t1') ;;
    advisory-capped) rows=$(printf 'green\tbuild\tsuccess\thttps://example/build\t1\nnogo\tclaude\tcancelled\thttps://example/claude\t1') ;;
    red) rows=$(printf 'red\tbuild\tfailure\thttps://example/build\t1') ;;
    advisory-red) rows=$(printf 'green\tbuild\tsuccess\thttps://example/build\t1\nred\tclaude\tfailure\thttps://example/claude\t1') ;;
    *) rows=$(printf 'pending\tbuild\tpending\thttps://example/build\t1') ;;
    esac
  elif [ -n "$CHECK_ROWS_LATER" ] && [ "$1" -ge 2 ]; then
    rows="$CHECK_ROWS_LATER"
  elif [ -n "$CHECK_ROWS" ]; then
    rows="$CHECK_ROWS"
  elif [ -n "$NO_CHECKS" ]; then
    rows=""
  elif [ -n "$SKIPS_ONLY" ]; then
    rows=$(printf 'green\tci\tskipped\thttps://example/run\ngreen\tdocs\tneutral\thttps://example/run2')
  else
    rows=$(printf 'green\tci\tsuccess\thttps://example/run')
  fi
  printf '%s\n' "$rows" | jq -cRn '{check_runs: [inputs | select(length > 0) | split("\t")
    | {name: .[1], conclusion: (if .[2] == "pending" then null else .[2] end), html_url: .[3]}
      + (if .[4] == null then {} else {check_suite: {id: (.[4] | tonumber)}} end)]}'
}

# Where RUNNER_CASE's story stands: `queued` (the never-started job waits), `norunner` (the run
# completed with its job cancelled before any runner took it), `capped` (the run completed with its
# job cancelled at its cap, before the rerun and after it), or `recovered` (green after the rerun).
# The attempt is 2 once the rerun was sent.
runner_state() {
  if [ -e "$TEST_ROOT/runner-rerun" ] && [ -n "$RUNNER_RECOVERS" ]; then
    echo recovered
  elif [ "$RUNNER_CASE" = capped ] || [ "$RUNNER_CASE" = advisory-capped ] || [ "$RUNNER_CASE" = red ] \
    || [ "$RUNNER_CASE" = advisory-red ]; then
    echo "$RUNNER_CASE"
  elif [ "$RUNNER_CASE" = no-runner ] || { [ -e "$TEST_ROOT/runner-cancel" ] && [ ! -e "$TEST_ROOT/runner-rerun" ]; }; then
    echo norunner
  else
    echo queued
  fi
}
runner_attempt() { if [ -e "$TEST_ROOT/runner-rerun" ]; then echo 2; else echo 1; fi; }
runner_run() { # <status> <conclusion|null>
  printf '{"workflow_runs":[{"id":100,"workflow_id":1,"event":"%s","name":"ci","status":"%s","conclusion":%s,"created_at":"2026-09-01T00:00:00Z","check_suite_id":1}]}\n' \
    "$RUNNER_EVENT" "$1" "$([ "$2" = null ] && echo null || printf '"%s"' "$2")"
}
# The jobs of run <id>: the head run's one job as the story has it, or the newer run's started one.
runner_jobs() { # <run id>
  if [ "$1" = 130 ]; then
    printf '%s\n' '{"jobs":[{"id":601,"name":"build","status":"in_progress","conclusion":null,"created_at":"2026-09-01T00:10:00Z","steps":[{"name":"Set up job"}],"runner_name":"GitHub Actions 7","labels":["macos-14"],"run_attempt":1}]}'
    return 0
  fi
  case "$(runner_state)" in
  recovered)
    jq -cn --argjson a "$(runner_attempt)" '{jobs:[{id:501,name:"build",status:"completed",conclusion:"success",
      created_at:"2026-09-01T00:00:00Z",steps:[{name:"Set up job"}],runner_name:"GitHub Actions 3",labels:["macos-14"],run_attempt:$a}]}'
    ;;
  norunner)
    jq -cn --argjson a "$(runner_attempt)" '{jobs:[{id:501,name:"build",status:"completed",conclusion:"cancelled",
      created_at:"2026-09-01T00:00:00Z",steps:[],runner_name:null,labels:["macos-14"],run_attempt:$a}]}'
    ;;
  capped)
    jq -cn --argjson a "$(runner_attempt)" '{jobs:[{id:501,name:"build",status:"completed",conclusion:"cancelled",
      created_at:"2026-09-01T00:00:00Z",steps:[{name:"Set up job"},{name:"Run tests"}],
      runner_name:"GitHub Actions 3",labels:["ubuntu-latest"],run_attempt:$a}]}'
    ;;
  advisory-capped)
    jq -cn --argjson a "$(runner_attempt)" '{jobs:[
      {id:501,name:"build",status:"completed",conclusion:"success",created_at:"2026-09-01T00:00:00Z",
       completed_at:"2026-09-01T00:05:00Z",steps:[{name:"Set up job"}],runner_name:"GitHub Actions 3",
       labels:["ubuntu-latest"],run_attempt:$a},
      {id:502,name:"claude",status:"completed",conclusion:"cancelled",created_at:"2026-09-01T00:00:00Z",
       completed_at:"2026-09-01T00:40:00Z",steps:[{name:"Set up job"},{name:"Run tests"}],
       runner_name:"GitHub Actions 4",labels:["macos-14"],run_attempt:$a}]}'
    ;;
  red | advisory-red)
    jq -cn --argjson a "$(runner_attempt)" --arg b "$([ "$RUNNER_CASE" = red ] && echo failure || echo success)" '{jobs:[
      {id:501,name:"build",status:"completed",conclusion:$b,created_at:"2026-09-01T00:00:00Z",
       completed_at:"2026-09-01T00:05:00Z",steps:[{name:"Set up job"}],runner_name:"GitHub Actions 3",
       labels:["ubuntu-latest"],run_attempt:$a},
      {id:502,name:"claude",status:"completed",conclusion:"failure",created_at:"2026-09-01T00:00:00Z",
       completed_at:"2026-09-01T00:06:00Z",steps:[{name:"Set up job"}],runner_name:"GitHub Actions 4",
       labels:["ubuntu-latest"],run_attempt:$a}]}'
    ;;
  *)
    jq -cn --argjson a "$(runner_attempt)" '{jobs:[{id:501,name:"build",status:"queued",conclusion:null,
      created_at:"2026-09-01T00:00:00Z",steps:[],runner_name:null,labels:["macos-14"],run_attempt:$a}]}'
    ;;
  esac
}

# The head's workflow runs: one finished green run, unless the head has no checks (no run either),
# or MOVED_RUN_RC=4 and the merge loop has read a moved base -- then a run is queued on the new base,
# which no gate read can judge yet.
runs_answer() {
  if [ -n "$RUNNER_CASE" ]; then
    case "$(runner_state)" in
    recovered) runner_run completed success ;;
    norunner | capped | advisory-capped) runner_run completed cancelled ;;
    red | advisory-red) runner_run completed failure ;;
    *) runner_run in_progress null ;;
    esac
  elif [ -n "$HEAD_RUNS_AFTER_MERGE" ] && grep -q '^CALL pr merge' "$CALLS_FILE"; then
    printf '%s\n' "$HEAD_RUNS_AFTER_MERGE"
  elif [ -n "$HEAD_RUNS" ]; then
    printf '%s\n' "$HEAD_RUNS"
  elif [ -n "$MOVED_RUN_RC" ] && [ "$(fixture_call_total base-sha)" -ge "$BASE_MOVE_AFTER_READS" ]; then
    printf '%s\n' '{"workflow_runs":[{"id":101,"workflow_id":1,"event":"pull_request","name":"ci","status":"queued","conclusion":null,"created_at":"2026-09-01T00:00:00Z","check_suite_id":1}]}'
  elif [ -n "$NO_CHECKS" ]; then
    printf '%s\n' '{"workflow_runs":[]}'
  else
    printf '%s\n' '{"workflow_runs":[{"id":100,"workflow_id":1,"event":"pull_request","name":"ci","status":"completed","conclusion":"success","created_at":"2026-09-01T00:00:00Z","check_suite_id":1}]}'
  fi
}

# fixture_read_fails <counter> <mode>: counts the call, and succeeds (printing gh's error) when the
# mode (CHECKS_READ_FAIL, RUNS_READ_FAIL) makes it fail: a number = the calls up to it; `always`;
# `refused` = a 404. Empty fails nothing.
fixture_read_fails() {
  local calls
  calls=$(fixture_call_count "$1") || bail "fixture_read_fails $1: cannot count the call"
  case "$2" in
  '') return 1 ;;
  refused) printf 'gh: Not Found (HTTP 404)\n' >&2 ;;
  always) printf 'gh: 503 No server is currently available to service your request\n' >&2 ;;
  *)
    [ "$calls" -le "$2" ] || return 1
    printf 'gh: 503 No server is currently available to service your request\n' >&2
    ;;
  esac
}

# The PR's base and head as the gate's reads see them: moved once the merge loop has read the base.
fixture_base() {
  if [ -n "$BASE_KEEPS_MOVING" ] && [ "$(fixture_call_total base-sha)" -ge "$BASE_MOVE_AFTER_READS" ]; then
    printf 'moved-%s\n' "$(fixture_call_total base-sha)"
  elif [ -n "$BASE_MOVED" ] && [ "$(fixture_call_total base-sha)" -ge "$BASE_MOVE_AFTER_READS" ]; then
    printf '%s\n' "$BASE_MOVED"
  else
    printf '%s\n' base-sha
  fi
}
fixture_head() {
  if [ -n "$HEAD_AFTER_MOVE" ] && [ "$(fixture_call_total base-sha)" -ge "$BASE_MOVE_AFTER_READS" ]; then
    printf '%s\n' "$HEAD_AFTER_MOVE"
  else
    printf '%s\n' "$1"
  fi
}
gh() {
  local reads
  case "${1:-} ${2:-}" in
  "api repos/$REPO/pulls/7")
    case "$*" in
    # The gate reads the PR twice per round with DIFFERENT projections: `updated_at` rides on the
    # first, which binds the head, and the revalidation at the end of the round asks for the head,
    # the base and the head ref alone. The revalidation is the one that can answer with a
    # successor, so the two are told apart by `updated_at` rather than by field count.
    # The series scan's count read: the count and the head, derived from the rows the matching
    # commits read serves, so the two agree unless a case says otherwise.
    # The --wait's conflict preflight (ludics-lite#729), told by its interpolated projection.
    # The cancel after a landing (#873) reads the head, its branch and the base repository's
    # default branch: told by that last field.
    *default_branch*)
      printf '%s\tclaude/topic\t%s\n' "${MERGED_HEAD:-$CURRENT_HEAD}" "$DEFAULT_BRANCH"
      ;;
    # The branch-tip read, told by its state and head repository fields, above every other head read.
    *'.state // "-"'*'.head.repo.full_name'*)
      printf '%s\t%s\tclaude/topic\t%s\n' "$PR_OPEN_STATE" "$(fixture_head "$CURRENT_HEAD")" "${HEAD_REPO:-$REPO}"
      ;;
    *'\(.mergeable)'*)
      printf 'CALL mergeability\n' >>"$CALLS_FILE"
      reads=$(fixture_call_count mergeability) || return 1
      if [ -n "$MERGEABILITY_LATER" ] && [ "$reads" -ge 2 ]; then
        reads=$MERGEABILITY_LATER
      else
        reads=$MERGEABILITY
      fi
      if [ "$reads" = FAIL ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      printf '%s\t%s\n' "$reads" "$PR_BASE"
      ;;
    # The merged-state read after the call: the state, a tab, the head the PR stands at (ludics#823:
    # a merged PR's head is the head it was merged at), then the merge commit and whether auto-merge
    # is armed. The real filter reads a REST object, so a field it drops is missed here. Above the
    # head reads, whose `.head.sha` its projection carries too.
    *'--jq .merged'|*merged=*)
      fixture_call_count merge-state >/dev/null || return 1
      if [ -n "$STATE_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      # A failed first send leaves the PR open until a retry succeeds or another caller lands it.
      local state=$MERGE_STATE
      if [ -f "$TEST_ROOT/merge-failed-once" ] && [ "$(merge_calls)" = 1 ] &&
         [ -z "$ALREADY_MERGED" ] && [ "$BUILD_MOVE_ON_CALL" != gateway-merged ]; then
        state="merged=false state=open"
      fi
      reads=${state#merged=}
      gh_fixture_parse "$@"
      gh_fixture_answer "$(jq -cn --argjson merged "${reads%% *}" --arg state "${state##*state=}" \
        --arg head "${MERGED_HEAD:-$CURRENT_HEAD}" --arg armed "$AUTO_MERGE_ARMED" --arg landed "$MERGED_COMMIT" \
        '{merged: $merged, state: $state, head: {sha: (if $head == "-" then null else $head end)},
          merge_commit_sha: $landed, auto_merge: (if $armed == "" then null else {merge_method: "merge"} end)}')"
      ;;
    *'.commits|tostring'*)
      printf 'CALL commits-count\n' >>"$CALLS_FILE"
      reads=$(fixture_call_count series-count) || return 1
      gh_fixture_parse "$@"
      gh_fixture_answer "$(series_answer "$reads" |
        jq -c --arg c "$SERIES_COUNT" '{commits: (if $c == "" then length else ($c | tonumber) end), head: {sha: .[-1].sha}}')"
      ;;
    # The gate's conflict read (ludics#1110), told by its bare projection, which ends the call;
    # above the drift read's, whose projection carries the field too.
    *'--jq .mergeable_state // "-"')
      fixture_call_count conflict-read >/dev/null || return 1
      if [ "$CONFLICT_STATE" = FAIL ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      printf '%s\n' "$CONFLICT_STATE"
      ;;
    # The base-drift read (its projection is the one carrying mergeable_state): logged, so a case
    # can count the drift reads and see where they fall among the merge's other calls.
    *mergeable_state*)
      printf 'CALL warn_base_drift\n' >>"$CALLS_FILE"
      printf '%s\t%s\tclean\n' "$PR_BASE" "$(fixture_head "$CURRENT_HEAD")"
      ;;
    *'.updated_at'*)
      printf '%s\t2026-09-01T00:00:00Z\t%s\tclaude/topic\t%s\t-\n' "$(fixture_head "$GATED_HEAD")" "$(fixture_base)" \
        "${HEAD_REPO:-$REPO}"
      ;;
    *'--jq .head.sha // "-"') printf '%s\n' "${HEAD_AFTER_MERGE:-$CURRENT_HEAD}" ;;
    *'--jq .base.sha // "-"')
      printf 'CALL base-sha\n' >>"$CALLS_FILE"
      fixture_call_count base-sha >/dev/null || return 1
      if [ -n "$BASE_READ_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      fixture_base
      ;;
    *'.head.sha'*)
      reads=$(fixture_call_count head-reread) || return 1
      case "$HEAD_REREAD_FAIL" in
      refused)
        printf 'gh: Not Found (HTTP 404)\n' >&2
        return 1
        ;;
      always)
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
        ;;
      '') ;;
      *)
        if [ "$reads" -le "$HEAD_REREAD_FAIL" ]; then
          printf 'gh: 503 No server is currently available to service your request\n' >&2
          return 1
        fi
        ;;
      esac
      printf '%s\t%s\tclaude/topic\n' "$(fixture_head "$CURRENT_HEAD")" "$(fixture_base)"
      ;;
    *'.base.ref'*)
      reads=$(fixture_call_count base) || return 1
      if [ -n "$BASE_LATER" ] && [ "$reads" -ge 2 ]; then
        printf '%s\n' "$BASE_LATER"
      else
        printf '%s\n' "$PR_BASE"
      fi
      ;;
    *'.body'*)
      printf 'CALL body\n' >>"$CALLS_FILE"
      reads=$(fixture_call_count body) || return 1
      if [ -n "$BODY_FAIL" ]; then
        printf 'gh: Not Found (HTTP 404)\n' >&2
        return 1
      fi
      if [ -n "$PR_BODY_LATER" ] && [ "$reads" -ge 2 ]; then
        printf '%s\n' "$PR_BODY_LATER"
      else
        printf '%s\n' "$PR_BODY"
      fi
      ;;
    *'.mergeable'*)
      if [ "$MERGEABLE" = FAIL ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      echo "$MERGEABLE"
      ;;
    *) bail "unexpected pulls read: $*" ;;
    esac
    ;;
  # The head's push (the gate's clock, read only for a head with no check): long past the
  # run-creation grace.
  "api repos/$REPO/activity?ref=refs/heads/claude/topic&per_page=1")
    if [ -n "$PUSH_LOG_FAIL" ]; then
      printf 'gh: 503 No server is currently available to service your request\n' >&2
      return 1
    fi
    printf '%s\t2026-09-01T00:00:00Z\n' "$(fixture_head "$GATED_HEAD")"
    ;;
  # The base branch's tip (the drift read's anchor).
  "api repos/$REPO/commits/"*)
    case "$*" in
    *)
      printf 'CALL live-base-tip\n' >>"$CALLS_FILE"
      if [ -n "$BUILD_LIVE_REMOTE" ]; then
        git --git-dir="$BUILD_LIVE_REMOTE" rev-parse --verify "refs/heads/$PR_BASE"
      else
        printf '%s\n' "$BASE_TIP"
      fi
      ;;
    esac
    ;;
  # The drift read's two compares: nothing behind, and no path changed on the base's side --
  # unless a case sets them, the forward one told by its tip-first range.
  "api repos/$REPO/compare/"*)
    gh_fixture_parse "$@"
    case "$*" in
    *"compare/$BASE_TIP..."*) reads=$COMPARE_FORWARD ;;
    *) reads=$COMPARE_REVERSE ;;
    esac
    [ -n "$reads" ] || reads='{"behind_by":0,"ahead_by":1,"merge_base_commit":{"sha":"merge-base"},"files":[]}'
    gh_fixture_answer "$reads"
    ;;
  "api repos/$REPO")
    reads=$(fixture_call_count default-branch) || return 1
    if [ -n "$DEFAULT_BRANCH_FAIL_LATER" ] && [ "$reads" -ge 2 ]; then
      printf 'gh: Not Found (HTTP 404)\n' >&2
      return 1
    fi
    if [ -n "$DEFAULT_BRANCH_FAIL" ]; then
      printf 'gh: Not Found (HTTP 404)\n' >&2
      return 1
    fi
    printf '%s\n' "$DEFAULT_BRANCH"
    ;;
  # The repository's advisory list (ludics-lite#530): no file, a 404, unless a case says otherwise.
  "api -H")
    case "$*" in
    *"repos/$REPO/contents/.github/ship-pr-advisory-checks")
      printf 'CALL advisory\n' >>"$CALLS_FILE"
      if [ -n "$ADVISORY_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      printf 'gh: Not Found (HTTP 404)\n' >&2
      return 1
      ;;
    # The merge build's config (ludics-lite#611): no file unless a case writes one.
    *"repos/$REPO/contents/.github/ship-pr-merge-build")
      printf 'CALL merge-build-config\n' >>"$CALLS_FILE"
      if [ -n "$MERGE_BUILD_CONFIG_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      if [ -n "$MERGE_BUILD_CONFIG" ]; then
        printf '%s\n' "$MERGE_BUILD_CONFIG"
        return 0
      fi
      printf 'gh: Not Found (HTTP 404)\n' >&2
      return 1
      ;;
    # Whether the repository's merges take turns (#1921).
    *"repos/$REPO/contents/.github/ship-pr-merge-turns")
      printf 'CALL merge-turns\n' >>"$CALLS_FILE"
      if [ -n "$MERGE_TURNS" ]; then
        printf '%s\n' "$MERGE_TURNS"
        return 0
      fi
      printf 'gh: Not Found (HTTP 404)\n' >&2
      return 1
      ;;
    *) bail "unexpected header read: $*" ;;
    esac
    ;;
  # The listing that confirms the advisory list's 404: a `.github` without the file.
  "api repos/$REPO/contents/.github")
    gh_fixture_parse "$@"
    gh_fixture_answer '[{"name":"workflows","type":"dir"}]'
    ;;
  "api --paginate")
    case "$*" in
    *"repos/$REPO/commits/"*"/check-runs?filter=latest&per_page=100"*)
      reads=$(fixture_call_count checks) || return 1
      if [ -n "$CHECKS_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      fixture_read_fails checks-read "$CHECKS_READ_FAIL" && return 1
      gh_fixture_parse "$@"
      gh_fixture_answer "$(check_runs_answer "$reads")"
      ;;
    *"repos/$REPO/actions/runs?head_sha="*)
      fixture_read_fails runs-read "$RUNS_READ_FAIL" && return 1
      gh_fixture_parse "$@"
      gh_fixture_answer "$(runs_answer)"
      ;;
    *"repos/$REPO/actions/runs/"*"/jobs?per_page=100"*)
      gh_fixture_parse "$@"
      # The gate's own jobs judgment (run_jobs: no run_attempt in its projection), counted apart from
      # the never-started scan's reads (runners.py), which project run_attempt.
      reads=0
      case "$*" in *run_attempt*) ;; *) reads=$(fixture_call_count gate-jobs) || return 1 ;; esac
      if [ -n "$RUNNER_CASE" ]; then
        reads=${FIXTURE_ENDPOINT#repos/"$REPO"/actions/runs/}
        gh_fixture_answer "$(runner_jobs "${reads%%/*}")"
      elif [ -n "$RUN_JOBS_AFTER_MERGE" ] && grep -q '^CALL pr merge' "$CALLS_FILE"; then
        gh_fixture_answer "$RUN_JOBS_AFTER_MERGE"
      elif [ -n "$RUN_JOBS_LATER" ] && [ "$reads" -ge 2 ]; then
        gh_fixture_answer "$RUN_JOBS_LATER"
      elif [ -n "$RUN_JOBS" ]; then
        gh_fixture_answer "$RUN_JOBS"
      else
        gh_fixture_answer '{"jobs":[]}'
      fi
      ;;
    *"repos/$REPO/issues/7/comments?per_page=100")
      printf 'CALL checkpoint\n' >>"$CALLS_FILE"
      reads=$(fixture_call_count checkpoint) || return 1
      if [ -n "$CHECKPOINT_FAIL" ] || { [ -n "$HOLD_READS_FAIL_UNTIL" ] && [ ! -e "$HOLD_READS_FAIL_UNTIL" ]; }; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      gh_fixture_parse "$@"
      if [ -n "$CHECKPOINT_COMMENTS_LATER" ] && [ "$reads" -ge 2 ]; then
        gh_fixture_answer "$CHECKPOINT_COMMENTS_LATER"
      else
        gh_fixture_answer "$CHECKPOINT_COMMENTS"
      fi
      ;;
    *"repos/$REPO/pulls/7/commits"*)
      printf 'CALL commits\n' >>"$CALLS_FILE"
      reads=$(fixture_call_count series) || return 1
      if [ -n "$SERIES_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      gh_fixture_parse "$@"
      gh_fixture_answer "$(series_answer "$reads")"
      ;;
    *) bail "unexpected paginated read: $*" ;;
    esac
    ;;
  "api graphql")
    case "$*" in
    *'query MergeBuildRefs'*)
      local state=OPEN target tip head_tip
      printf 'CALL merge-build-refs\n' >>"$CALLS_FILE"
      target=${BUILD_TARGET_LATER:-$PR_BASE}
      tip=$BASE_TIP
      if [ -n "$BUILD_LIVE_REMOTE" ]; then
        tip=$(git --git-dir="$BUILD_LIVE_REMOTE" rev-parse --verify "refs/heads/$PR_BASE") || return 1
      fi
      head_tip=${BRANCH_TIP_LATER:-${BRANCH_TIP:-$CURRENT_HEAD}}
      if [ "$BUILD_MOVE_ON_CALL" = gateway-merged ] && [ -f "$TEST_ROOT/merge-failed-once" ]; then
        state=MERGED
      fi
      gh_fixture_parse "$@"
      gh_fixture_answer "$(jq -cn --arg state "$state" --arg target "$target" --arg tip "${BUILD_TIP_LATER:-$tip}" \
        --arg head "$CURRENT_HEAD" --arg head_tip "$head_tip" --arg repo "${HEAD_REPO:-$REPO}" \
        --arg head_target_null "$BUILD_HEAD_TARGET_NULL" '
        {data:{repository:{pullRequest:{
          state:$state, baseRefName:$target, baseRef:{name:$target,target:{oid:$tip}},
          headRefOid:$head, headRef:{target:(if $head_target_null == "" then {oid:$head_tip} else null end)},
          headRefName:"claude/topic",
          headRepository:{nameWithOwner:$repo}
        }}}}')"
      ;;
    *reviewThreads*)
      printf 'CALL reviewThreads\n' >>"$CALLS_FILE"
      reads=$(fixture_call_count threads) || return 1
      if [ -n "$FAIL_GRAPHQL" ] || { [ -n "$HOLD_READS_FAIL_UNTIL" ] && [ ! -e "$HOLD_READS_FAIL_UNTIL" ]; }; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      gh_fixture_parse "$@"
      if [ -n "$THREADS_JSON_LATER" ] && [ "$reads" -ge "$THREADS_LATER_AT" ]; then
        gh_fixture_answer "$(review_threads_answer "$THREADS_JSON_LATER" "$@")"
      else
        gh_fixture_answer "$(review_threads_answer "$THREADS_JSON" "$@")"
      fi
      ;;
    *mergeQueue*)
      printf 'CALL %s\n' "$*" >>"$CALLS_FILE"
      if [ -n "$MERGE_QUEUE_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      echo "$MERGE_QUEUE"
      ;;
    *) bail "unexpected graphql call: $*" ;;
    esac
    ;;
  "pr merge")
    printf 'CALL %s\n' "$*" >>"$CALLS_FILE"
    case "$*" in *--disable-auto*)
      if [ -n "$DISABLE_AUTO_FAIL" ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      return 0
      ;;
    esac
    if [ -n "$MERGE_REFUSAL" ]; then
      printf '%s\n' "$MERGE_REFUSAL" >&2
      return 1
    fi
    if [ -n "$BUILD_MOVE_ON_CALL" ] && [ ! -f "$TEST_ROOT/merge-failed-once" ]; then
      : >"$TEST_ROOT/merge-failed-once"
      git --git-dir="$BUILD_LIVE_REMOTE" update-ref refs/heads/main "$BUILD_LATER" "$BASE_TIP" || return 1
      if [[ "$BUILD_MOVE_ON_CALL" == gateway* ]]; then
        printf '%s\n' 'gh: HTTP 503: Service Unavailable' >&2
      else
        printf '%s\n' 'GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)' >&2
      fi
      return 1
    fi
    # The stale pre-recompute verdict: the first attempt fails as not mergeable, await_mergeable
    # then reads mergeable=true and cmd_merge retries. One failure only, so the retry lands.
    if [ -n "$MERGE_NOT_MERGEABLE" ] && [ ! -f "$TEST_ROOT/merge-failed-once" ]; then
      : >"$TEST_ROOT/merge-failed-once"
      printf 'X Pull request %s#7 is not mergeable: the merge commit cannot be cleanly created.\n' "$REPO" >&2
      return 1
    fi
    if [ -n "$MERGE_GATEWAY_ONCE" ] && [ ! -f "$TEST_ROOT/merge-failed-once" ]; then
      : >"$TEST_ROOT/merge-failed-once"
      printf '%s\n' 'gh: HTTP 503: Service Unavailable' >&2
      return 1
    fi
    if [ -n "$MERGE_BASE_MODIFIED" ] && [ ! -f "$TEST_ROOT/merge-failed-once" ]; then
      : >"$TEST_ROOT/merge-failed-once"
      printf 'GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)\n' >&2
      return 1
    fi
    # A STATED ASSUMPTION about gh, not a fixture choice (ludics#823): gh v2.101.0
    # (pkg/cmd/pr/merge/merge.go) sets `merged` from pr.State == MERGED, and then canMerge() and
    # merge() return nil with no API call -- so no merge request is made and --match-head-commit is
    # never sent -- deleteLocalBranch() warns "! Pull request <repo>#<n> was already merged" on
    # stderr off a TTY, and gh exits 0. The merged-head check in confirm() is what binds this call.
    if [ -n "$ALREADY_MERGED" ]; then
      printf 'CALL no merge request: already merged\n' >>"$CALLS_FILE"
      printf '! Pull request %s#7 was already merged\n' "$REPO" >&2
      return 0
    fi
    ;;
  # The newer runs of the head run's workflow (runners.py's evidence for NEVER STARTED).
  "api -X")
    case "$*" in
    *"POST repos/$REPO/issues/7/comments "*)
      printf 'CALL over-checkpoint\n' >>"$CALLS_FILE"
      gh_fixture_parse "$@"
      printf '%s' "$*" >"$TEST_ROOT/over-checkpoint"
      printf 'https://github.com/%s/pull/7#issuecomment-99\n' "$REPO"
      ;;
    *) bail "unexpected write: $*" ;;
    esac
    ;;
  "api repos/$REPO/git/ref/heads/"* | "api repos/fork-owner/repo/git/ref/heads/"*)
    printf 'CALL %s\n' "$2" >>"$CALLS_FILE"
    reads=$(fixture_call_count branch-tip) || return 1
    case "$BRANCH_TIP_FAIL" in
    404)
      printf 'gh: Not Found (HTTP 404)\n' >&2
      return 1
      ;;
    503)
      printf 'gh: 503 No server is currently available to service your request\n' >&2
      return 1
      ;;
    503-later)
      if [ "$reads" -ge 2 ]; then
        printf 'gh: 503 No server is currently available to service your request\n' >&2
        return 1
      fi
      ;;
    esac
    if [ -n "$BRANCH_TIP_LATER" ] && [ "$reads" -ge 2 ]; then
      printf '%s\n' "$BRANCH_TIP_LATER"
    else
      printf '%s\n' "${BRANCH_TIP:-$(fixture_head "$CURRENT_HEAD")}"
    fi
    ;;
  # What a PR's run tested (#1726): its job's log, colour and all, and the merge commit it names.
  "api repos/$REPO/actions/jobs/900/logs")
    printf '%s\n' $'2026-09-01T00:01:00.1234567Z \e[36;1msh ./api.sh\e[0m' \
      '2026-09-01T00:01:01.1234567Z [command]/usr/bin/git log -1 --format=%H' \
      "2026-09-01T00:01:01.1234568Z $(jq -r .sha <<<"$MERGE_REF_COMMIT")" '2026-09-01T00:01:02.1234567Z ok'
    ;;
  "api repos/$REPO/git/commits/"*)
    gh_fixture_parse "$@"
    gh_fixture_answer "$MERGE_REF_COMMIT"
    ;;
  # The workflow count a run-less head past the grace is read against (ludics#1658). The fixture's
  # heads are not SHAs, so the paths-ignore recognition refuses before any read of its own.
  "api repos/$REPO/actions/workflows?per_page=100")
    printf '%s\n' "$WORKFLOW_COUNT"
    ;;
  # ... and, when that count is 0, the workflow directory at the head and at the base: none here.
  "api repos/$REPO/contents/.github/workflows?ref="*)
    printf 'gh: Not Found (HTTP 404)\n' >&2
    return 1
    ;;
  "api repos/$REPO/actions/workflows/1/runs?"*)
    gh_fixture_parse "$@"
    gh_fixture_answer '{"workflow_runs":[{"id":130,"status":"in_progress","created_at":"2026-09-01T00:10:00Z"}]}'
    ;;
  # The recovery's re-read of one head run (#928): its status, conclusion and attempt as the story has it.
  "api repos/$REPO/actions/runs/"[0-9]*)
    # The cancel's re-read of one head run by id (#873), told by its head_branch field: the run as
    # the head's runs list it (once merged, HEAD_RUNS_AFTER_MERGE when set).
    case "$*" in *head_branch*)
      gh_fixture_parse "$@"
      reads=$HEAD_RUNS
      if [ -n "$HEAD_RUNS_AFTER_MERGE" ] && grep -q '^CALL pr merge' "$CALLS_FILE"; then reads=$HEAD_RUNS_AFTER_MERGE; fi
      gh_fixture_answer "$(jq -c --argjson id "${2##*/}" '.workflow_runs[] | select(.id == $id)' <<<"$reads")"
      return 0
      ;;
    esac
    [ -n "$RUNNER_CASE" ] || bail "a run read with no RUNNER_CASE: $*"
    gh_fixture_parse "$@"
    case "$(runner_state)" in
    recovered) gh_fixture_answer "$(jq -cn --argjson a "$(runner_attempt)" '{status:"completed",conclusion:"success",run_attempt:$a}')" ;;
    norunner | capped | advisory-capped) gh_fixture_answer "$(jq -cn --argjson a "$(runner_attempt)" '{status:"completed",conclusion:"cancelled",run_attempt:$a}')" ;;
    red | advisory-red) gh_fixture_answer "$(jq -cn --argjson a "$(runner_attempt)" '{status:"completed",conclusion:"failure",run_attempt:$a}')" ;;
    *) gh_fixture_answer "$(jq -cn --argjson a "$(runner_attempt)" '{status:"in_progress",conclusion:null,run_attempt:$a}')" ;;
    esac
    ;;
  "run cancel" | "run rerun")
    printf 'CALL %s\n' "$*" >>"$CALLS_FILE"
    if [ -n "$RUNNER_WRITE_GATEWAY" ] && [ "${3:-}" = "$RUNNER_WRITE_GATEWAY" ]; then
      echo "HTTP 502: Bad Gateway" >&2
      return 1
    fi
    if [ "$2" = "$RUNNER_WRITE_FAILS" ]; then
      echo "HTTP 403: Resource not accessible by integration" >&2
      return 1
    fi
    : >"$TEST_ROOT/runner-$2"
    ;;
  *) bail "unexpected fixture gh call: $*" ;;
  esac
}

# The series the <n>th read of it answers with: SERIES_JSON_LATER from the second on, when set.
series_answer() { # <n>
  if [ -n "$SERIES_JSON_LATER" ] && [ "$1" -ge 2 ]; then
    printf '%s\n' "$SERIES_JSON_LATER"
  else
    printf '%s\n' "$SERIES_JSON"
  fi
}

# One commit of a series, as the commits endpoint serves it.
commit_row() { # <sha> <message>
  jq -cn --arg s "$1" --arg m "$2" '{sha: $s, commit: {message: $m}}'
}

# In a subshell: cmd_merge's refusals are `fail`, which exits the shell it runs in. The calls
# and output travel through files, so the subshell costs nothing the assertions need.
# The two streams are kept APART as well as together: the closing-keyword warning is required to
# reach BOTH, and a single merged capture cannot tell a line that went to one from a line that went
# to the other. MERGE_OUTPUT stays the pair, which is what every older case asserts against.
run_merge() { run_merge_argv "$REPO#7" "$@"; }

# run_merge_argv <merge's whole argument list>: run_merge with the PR placed by the case, for an
# option that stands before it.
run_merge_argv() { run_captured cmd_merge "$@"; }

# run_checks <checks' options>: `checks` over the same fixture, into the same captures.
run_checks() { run_captured cmd_checks "$REPO#7" "$@"; }

run_captured() { # <command> <its arguments>
  local rc
  fixture_call_reset
  : >"$CALLS_FILE"
  set +e
  (if [ -n "$MERGE_CWD" ]; then cd "$MERGE_CWD" || exit 99; fi; "$@") >"$OUT_FILE" 2>"$ERR_FILE"
  rc=$?
  set -e
  MERGE_STDOUT=$(cat "$OUT_FILE")
  MERGE_STDERR=$(cat "$ERR_FILE")
  MERGE_OUTPUT=$(cat "$OUT_FILE" "$ERR_FILE")
  MERGE_RC="$rc"
  MERGE_CALLS=$(cat "$CALLS_FILE")
}

assert_no_merge_call() {
  case "$MERGE_CALLS" in *"pr merge"*) bail "no merge call should have been made ($MERGE_CALLS)" ;; esac
}

reset() {
  BRANCH_TIP=""
  BRANCH_TIP_LATER=""
  BRANCH_TIP_FAIL=""
  HEAD_REPO=""
  PR_OPEN_STATE=open
  CURRENT_HEAD=head-sha
  SKIPS_ONLY=""
  CHECK_ROWS=""
  CHECK_ROWS_LATER=""
  NO_CHECKS=""
  WORKFLOW_COUNT=0
  MERGE_STATE="merged=true state=MERGED"
  MERGED_HEAD=""
  MERGED_COMMIT=merge-commit-sha
  AUTO_MERGE_ARMED=""
  ALREADY_MERGED=""
  MERGE_QUEUE=""
  MERGE_NOT_MERGEABLE=""
  MERGE_BASE_MODIFIED=""
  MERGE_REFUSAL=""
  HEAD_AFTER_MERGE=""
  PR_BASE=main
  BASE_LATER=""
  DEFAULT_BRANCH=main
  DEFAULT_BRANCH_FAIL=""
  DEFAULT_BRANCH_FAIL_LATER=""
  rm -f "$TEST_ROOT/merge-failed-once"
  PR_BODY="A body with nothing to close."
  PR_BODY_LATER=""
  BODY_FAIL=""
  THREADS_JSON='[]'
  THREADS_JSON_LATER=""
  THREADS_LATER_AT=2
  FAIL_GRAPHQL=""
  HOLD_READS_FAIL_UNTIL=""
  CHECKPOINT_COMMENTS='[]'
  CHECKPOINT_COMMENTS_LATER=""
  CHECKPOINT_FAIL=""
  MERGE_GATEWAY_ONCE=""
  rm -f "$TEST_ROOT/over-checkpoint"
  SERIES_JSON="[$(commit_row head-sha 'A commit with nothing to close.')]"
  SERIES_JSON_LATER=""
  SERIES_COUNT=""
  SERIES_FAIL=""
  ADVISORY_FAIL=""
  BASE_MOVED=""
  BASE_MOVE_AFTER_READS=1
  BASE_READ_FAIL=""
  HEAD_AFTER_MOVE=""
  MOVED_RUN_RC=""
  BASE_KEEPS_MOVING=""
  CHECKS_FAIL=""
  HEAD_REREAD_FAIL=""
  CHECKS_READ_FAIL=""
  RUNS_READ_FAIL=""
  GATED_HEAD=head-sha
  BASE_TIP=base-tip
  BUILD_LIVE_REMOTE=""
  BUILD_LATER=""
  BUILD_TIP_LATER=""
  BUILD_TARGET_LATER=""
  BUILD_HEAD_TARGET_NULL=""
  BUILD_MOVE_ON_CALL=""
  MERGE_REF_COMMIT=""
  COMPARE_FORWARD=""
  COMPARE_REVERSE=""
  MERGE_BUILD_CONFIG=""
  MERGE_BUILD_CONFIG_FAIL=""
  MERGE_TURNS=""
  MERGE_CWD=""
  MERGEABLE=true
  MERGEABILITY=$'true\tclean'
  MERGEABILITY_LATER=""
  CONFLICT_STATE=clean
  HEAD_RUNS=""
  RUN_JOBS=""
  HEAD_RUNS_AFTER_MERGE=""
  RUN_JOBS_AFTER_MERGE=""
  RUNNER_WRITE_GATEWAY=""
  RUN_JOBS_LATER=""
  PUSH_LOG_FAIL=""
  STATE_FAIL=""
  DISABLE_AUTO_FAIL=""
  MERGE_QUEUE_FAIL=""
  RUNNER_CASE=""
  RUNNER_RECOVERS=""
  RUNNER_WRITE_FAILS=""
  RUNNER_EVENT=pull_request
  rm -f "$TEST_ROOT/runner-cancel" "$TEST_ROOT/runner-rerun"
}

# The merge is bound to the head the gate read: a push during a long --wait must not land a head
# with neither a read green nor a 👍.
test_merge_binds_to_the_gated_head() {
  reset
  run_merge
  assert_eq "$MERGE_RC" 0 "a green head merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "merge is bound to the gated head"
  assert_contains "$MERGE_CALLS" " --merge" "the repo convention stays"
}

# The repository's advisory list is read before the gate, and a read that did not answer is an
# unknown policy: exit 3, and no merge call (ludics-lite#530).
# --- a head that is not the branch's (branchtip.py, #960) ------------------------------------------
# The incident: a push reached the branch and the PR's head stayed on the old commit for 17 minutes,
# so `merge` read that old commit's red, and could as well have merged it.

merge_calls() { grep -c '^CALL pr merge' "$CALLS_FILE" || true; }

test_a_head_lagging_its_branch_is_refused_before_the_gate() {
  reset
  BRANCH_TIP=pushed-sha
  CHECK_ROWS="$(row red ubuntu failure)"
  run_merge
  assert_eq "$MERGE_RC" 1 "a head that is not the branch's refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "REFUSING to merge $REPO#7" "and says it refuses"
  assert_contains "$MERGE_STDERR" "head-sha is NOT its branch's tip" "naming the PR's head"
  assert_contains "$MERGE_STDERR" "stands at pushed-sha" "and the branch's tip"
  assert_not_contains "$MERGE_OUTPUT" "concluded failure" "the old head's red is not what it reports"
  assert_eq "$(merge_calls)" 0 "no merge call is made"
}

test_no_waiver_goes_over_a_lagging_head() {
  reset
  BRANCH_TIP=pushed-sha
  run_merge --override 'an unrelated red reason' --allow-no-verdict
  assert_eq "$MERGE_RC" 1 "a waiver of a verdict does not move the head ($MERGE_OUTPUT)"
  assert_eq "$(merge_calls)" 0 "no merge call is made"
}

test_a_lag_starting_after_the_gate_is_refused_before_the_call() {
  reset
  BRANCH_TIP_LATER=pushed-sha
  run_merge
  assert_eq "$MERGE_RC" 1 "the last read before the call decides ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "stands at pushed-sha" "and it names the tip"
  assert_contains "$MERGE_OUTPUT" "build signal $REPO#7" "the gate had read a verdict"
  assert_eq "$(merge_calls)" 0 "and no merge call is made"
}

test_a_lag_starting_during_a_wait_is_said_before_its_red() {
  reset
  BRANCH_TIP_LATER=pushed-sha
  CHECK_ROWS="$(row red ubuntu failure)"
  run_merge --wait=5
  assert_eq "$MERGE_RC" 1 "refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "head-sha is NOT its branch's tip" "as a head that is not the branch's"
  assert_not_contains "$MERGE_STDERR" "concluded failure on the" "not as a red to go and fix"
}

test_a_tip_unread_at_the_last_read_refuses_with_exit_3() {
  reset
  BRANCH_TIP_FAIL=503
  run_merge
  assert_eq "$MERGE_RC" 3 "unknown is not agreement, and not a refusal on the facts ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "Going on; the last read before the merge call decides" \
    "the first read warned and went on"
  assert_contains "$MERGE_STDERR" "NOT merging $REPO#7" "the last read refused"
  assert_contains "$MERGE_STDERR" "UNREAD" "and says what it could not read"
  assert_eq "$(merge_calls)" 0 "no merge call is made"
}

test_a_tip_unread_only_at_the_last_read_refuses_too() {
  reset
  BRANCH_TIP_FAIL=503-later
  run_merge
  assert_eq "$MERGE_RC" 3 "an earlier agreement is not this one ($MERGE_OUTPUT)"
  assert_eq "$(merge_calls)" 0 "no merge call is made"
}

test_a_deleted_branch_is_refused_as_a_fact() {
  reset
  BRANCH_TIP_FAIL=404
  run_merge
  assert_eq "$MERGE_RC" 1 "the API answered: there is no such branch ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "claude/topic is gone from $REPO" "and it says so"
  assert_eq "$(merge_calls)" 0 "no merge call is made"
}

test_a_deleted_head_repository_is_refused_as_a_fact() {
  reset
  HEAD_REPO=-
  run_merge
  assert_eq "$MERGE_RC" 1 "no repository, no branch ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "its head repository is gone" "and it says so"
  assert_not_contains "$(cat "$CALLS_FILE")" "git/ref/heads" "with no refs read to make"
}

test_a_fork_prs_tip_is_read_on_the_fork() {
  reset
  HEAD_REPO=fork-owner/repo
  run_merge
  assert_eq "$MERGE_RC" 0 "a fork PR agreeing with its branch merges ($MERGE_OUTPUT)"
  assert_contains "$(cat "$CALLS_FILE")" "CALL repos/fork-owner/repo/git/ref/heads/claude/topic" \
    "the branch is read where it lives"
  assert_not_contains "$(cat "$CALLS_FILE")" "CALL repos/$REPO/git/ref/heads" "not on the base repository"
}

test_the_tip_is_the_last_read_before_the_merge_call() {
  reset
  run_merge
  assert_eq "$MERGE_RC" 0 "an agreeing head merges ($MERGE_OUTPUT)"
  assert_contains "$(grep -B1 '^CALL pr merge' "$CALLS_FILE")" "git/ref/heads/claude/topic" \
    "nothing stands between the tip read and the call"
}

test_a_merged_prs_gone_branch_is_no_refusal() {
  reset
  PR_OPEN_STATE=closed
  BRANCH_TIP_FAIL=404
  ALREADY_MERGED=1
  run_merge
  assert_eq "$MERGE_RC" 0 "a PR merged at the judged head stays a success ($MERGE_OUTPUT)"
  assert_not_contains "$(cat "$CALLS_FILE")" "git/ref/heads" "and a closed PR's branch is not read"
}

test_an_unread_advisory_list_never_merges() {
  reset
  run_merge
  assert_contains "$MERGE_CALLS" "CALL advisory" "the list is read on every merge"
  reset
  ADVISORY_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 3 "an unread advisory list is unknown, not the default list"
  assert_contains "$MERGE_OUTPUT" "policy is UNKNOWN" "and says so"
  assert_no_merge_call
}

test_forwarded_head_binding_is_refused() {
  reset
  run_merge -- --match-head-commit other --merge
  assert_eq "$MERGE_RC" 2 "a forwarded --match-head-commit is a usage error"
  assert_contains "$MERGE_OUTPUT" "cannot be forwarded" "should say the flag is the script's"
  assert_no_merge_call
  run_merge -- --match-head-commit=other --merge
  assert_eq "$MERGE_RC" 2 "the = form is refused too"
}

# Skipped and neutral are green for the ordinary gate; a close-out merge needs a build that RAN.
test_require_green_refuses_green_by_skips_only() {
  reset
  SKIPS_ONLY=1
  run_merge
  assert_eq "$MERGE_RC" 0 "the ordinary gate lets skips-only through"
  run_merge --require-green
  assert_eq "$MERGE_RC" 4 "--require-green refuses skips-only"
  assert_contains "$MERGE_OUTPUT" "skipped or neutral — green, but no build RAN" "should say why"
  assert_no_merge_call
}

test_require_green_refuses_auto() {
  reset
  run_merge --require-green -- --auto --merge
  assert_eq "$MERGE_RC" 2 "--auto with --require-green is a usage error"
  assert_contains "$MERGE_OUTPUT" "cannot be combined with --auto" "should name the conflict"
  assert_no_merge_call
}

# On a base that defers merges, gh returns 0 having only ENABLED auto-merge; a close-out merge
# takes that back rather than leaving a later head armed to land ungated.
test_require_green_disables_a_deferred_auto_merge() {
  reset
  MERGE_STATE="merged=false state=OPEN"
  run_merge
  assert_eq "$MERGE_RC" 1 "an ordinary deferred merge is exit 1"
  case "$MERGE_CALLS" in *--disable-auto*) bail "the ordinary path must not disable auto-merge" ;; esac
  run_merge --require-green
  assert_eq "$MERGE_RC" 1 "a deferred close-out merge is exit 1"
  assert_contains "$MERGE_CALLS" "--disable-auto" "auto-merge should be disabled again"
  assert_contains "$MERGE_OUTPUT" "auto-merge DISABLED again" "should say it took it back"
}

# A merge queue makes `gh pr merge` an enqueue, which --disable-auto cannot undo: a close-out
# merge refuses before calling merge, and reads the queue again right before the call. The
# ordinary gate never asks.
test_require_green_refuses_a_merge_queue() {
  reset
  MERGE_QUEUE=MQ_1
  run_merge
  assert_eq "$MERGE_RC" 0 "the ordinary gate merges on a queued base as before"
  case "$MERGE_CALLS" in *mergeQueue*) bail "the ordinary path must not read the queue" ;; esac
  run_merge --require-green
  assert_eq "$MERGE_RC" 1 "--require-green refuses a base with a merge queue"
  assert_contains "$MERGE_OUTPUT" "has a merge queue" "should say why"
  assert_contains "$MERGE_CALLS" "mergeQueue(branch:" "should have read the queue"
  assert_no_merge_call
  MERGE_QUEUE=""
  run_merge --require-green
  assert_eq "$MERGE_RC" 0 "no queue: --require-green merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c 'mergeQueue(branch:' "$CALLS_FILE")" 2 "the queue is read before and after the gate"
  local calls
  calls=$(grep -n 'mergeQueue\|pr merge' "$CALLS_FILE" | cut -d: -f2- | cut -c1-14 | tr '\n' ',')
  assert_eq "$calls" "CALL api graph,CALL api graph,CALL pr merge ," "both reads precede the merge call"
}

# A head with no build check and no workflow run, long after it was pushed, is ABSENT: nothing is
# red, and nothing is coming. The ordinary gate lands the gated head on it; a close-out merge still
# refuses -- a record-based merge is required to have READ a green, and a head nothing builds has
# none to read. (The same two outcomes on an absence the paths-ignore recognition settles inside
# the grace, ludics-lite#176, are pinned by test-pr-review-checks-absent.sh, whose fixture models
# the recognition's feeds.)
test_an_absent_head_merges_and_a_close_out_refuses_it() {
  reset
  NO_CHECKS=1
  run_merge
  assert_eq "$MERGE_RC" 0 "the ordinary gate merges a head nothing builds ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" ": ABSENT" "the verdict is the absence, not a green"
  assert_contains "$MERGE_OUTPUT" "no workflow run exists for this head in the" "carrying the reason"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "still bound to the gated head"
  run_merge --require-green
  assert_eq "$MERGE_RC" 4 "a close-out merge needs a green it READ, which this head has none of"
  assert_contains "$MERGE_OUTPUT" "the build signal is absent" "the refusal names the verdict"
  assert_contains "$MERGE_OUTPUT" "path filters" "and points at the dispatch that would get one"
  assert_no_merge_call
}

# ludics#2034: how long ago the head was pushed is what the absence rests on, so an unread push merges
# nothing. It is no missing verdict either, but an unread one, so the flag for the first is no way past.
test_an_absent_head_whose_push_does_not_read_is_not_merged() {
  local flag
  for flag in "" --allow-no-verdict; do
    reset
    NO_CHECKS=1
    PUSH_LOG_FAIL=1
    run_merge ${flag:+"$flag"}
    assert_eq "$MERGE_RC" 3 "$flag: an undecided absence is unread ($MERGE_OUTPUT)"
    assert_not_contains "$MERGE_OUTPUT" ": ABSENT" "$flag: never the absence"
    assert_contains "$MERGE_OUTPUT" "could not read when $REPO#7's head @head-sha was pushed (gh: 503" "$flag: the read is named"
    assert_no_merge_call
  done
}

# ludics#1658: lukstafi/ludics#1657 merged during an Actions outage as ABSENT, no run 8 minutes
# after its push although a workflow fires on the paths it changed. A run-less head past the grace
# in a repository with a workflow the recognition does not clear is no verdict: merge refuses it,
# and --allow-no-verdict is the hatch for a maintainer who verified it locally.
test_a_runless_head_a_workflow_could_build_is_not_merged() {
  reset
  NO_CHECKS=1
  WORKFLOW_COUNT=1
  run_merge
  assert_eq "$MERGE_RC" 4 "an outage's missing run is no verdict ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" ": ABSENT" "never the absence"
  assert_contains "$MERGE_OUTPUT" "an Actions outage or a startup failure" "naming what it is"
  assert_no_merge_call
  run_merge --allow-no-verdict
  assert_eq "$MERGE_RC" 0 "the hatch still merges it ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
}

# ludics-lite#623: a coordinated wave's close-out merge may go over its owned base red. A red
# --override waived is a verdict READ, so --require-green takes it and keeps its other refusals:
# without the override the red still refuses, and a waived red with no passing check beside it is
# still no build that RAN green.
test_require_green_takes_a_waived_red() {
  local why='base red, not this PR: ubuntu, test t, red at base-sha; owned by o/r#1'
  reset
  CHECK_ROWS="$(row red ubuntu failure)"$'\n'"$(row green macos success)"
  run_merge --require-green
  assert_eq "$MERGE_RC" 1 "a close-out without the override refuses the red ($MERGE_OUTPUT)"
  assert_no_merge_call
  run_merge --require-green --override "$why"
  assert_eq "$MERGE_RC" 0 "a close-out with the override merges over the waived red ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "OVERRIDE: merging example/repo#7 over a RED build signal — $why" \
    "the override is announced with its reason"
  reset
  CHECK_ROWS="$(row red ubuntu failure)"
  run_merge --require-green --override "$why"
  assert_eq "$MERGE_RC" 4 "a waived red with nothing green beside it is no build that ran green ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "beside the red --override waived" "the refusal says what it read"
  # The announcement waits for the refusals (ludics-lite#684's negative control printed it above one).
  assert_not_contains "$MERGE_OUTPUT" "OVERRIDE: merging" "and nothing is announced as merged over"
  assert_no_merge_call
}

test_superseded_head_never_merges() {
  reset
  CURRENT_HEAD=successor-sha
  run_merge --wait=30 --allow-no-verdict --override 'unrelated red on base'
  assert_eq "$MERGE_RC" 5 "superseded refuses even both verdict overrides"
  assert_contains "$MERGE_OUTPUT" "SUPERSEDED" "refusal names the transition"
  assert_no_merge_call
}

# ludics-lite#392. An override waives the reds the gate read when it was given, and nothing else:
# lukstafi/ocannl-staging#776 merged over an unrelated ubuntu red while its macOS leg was still
# RUNNING. One red plus one in-flight check is the issue's own fixture.
OVERRIDE_WHY='the ubuntu red is a pidfile race in an unrelated benchmark test'
# One check-run row: <class> <name> <concl> [<check suite id>, default 1].
row() { printf '%s\t%s\t%s\thttps://example/%s\t%s' "$1" "$2" "$3" "$2" "${4:-1}"; }

test_an_override_waits_for_a_check_still_running() {
  reset
  retune CHECKS_INTERVAL=1
  CHECK_ROWS="$(row red ubuntu failure)"$'\n'"$(row pending macos pending)"
  # The control: a red with nothing else outstanding is what the override is for.
  CHECK_ROWS_LATER="$(row red ubuntu failure)"$'\n'"$(row green macos success)"
  run_merge
  assert_eq "$MERGE_RC" 1 "the red refuses without an override ($MERGE_OUTPUT)"
  assert_no_merge_call
  # Without --wait: the red is waived, the running leg is not, and it is named.
  CHECK_ROWS_LATER=""
  run_merge --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 4 "a check still running is no verdict, override or not ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "running  macos (no verdict yet)" "the refusal names the running check"
  assert_contains "$MERGE_OUTPUT" "ubuntu (failure — WAIVED" "and marks the red it does waive"
  assert_contains "$MERGE_OUTPUT" "no override covers it" "saying the override is not the flag for it"
  assert_not_contains "$MERGE_OUTPUT" "OVERRIDE:" "nothing is announced as merged over"
  assert_no_merge_call
  # Under --wait: held until the leg has its verdict, then merged over the waived red alone.
  CHECK_ROWS_LATER="$(row red ubuntu failure)"$'\n'"$(row green macos success)"
  run_merge --wait=30 --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 0 "the leg went green, so the waived red is the only red ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total checks)" 2 "the gate read the checks again after the first read"
  assert_contains "$MERGE_OUTPUT" "RED, WAIVED" "the verdict says the red was waived"
  assert_contains "$MERGE_OUTPUT" "OVERRIDE: merging example/repo#7 over a RED build signal — $OVERRIDE_WHY" \
    "the override is announced with its reason"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "and the merge is bound to the gated head"
  # Both flags are both facts: merging unread over the running leg also announces the waived red.
  CHECK_ROWS_LATER=""
  run_merge --override "$OVERRIDE_WHY" --allow-no-verdict
  assert_eq "$MERGE_RC" 0 "--allow-no-verdict is still the flag for a missing verdict ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "ALLOW-NO-VERDICT:" "the unread merge is announced"
  assert_contains "$MERGE_OUTPUT" "OVERRIDE: merging" "and so is the red it goes over"
  # ...in its own terms: with a red beside the unjudged leg, "nothing has failed" is false.
  assert_not_contains "$MERGE_OUTPUT" "nothing has failed, nothing has passed" "the unread-merge line does not deny the red"
  assert_contains "$MERGE_OUTPUT" "this is not 'nothing has failed'" "it says a red stands beside it"
}

# The waived set is the FIRST read's, not the one re-read after the wait: a check that turns red
# during it is a red nobody gave the override for, and it refuses as a plain red does.
test_a_check_that_turns_red_during_the_wait_is_not_waived() {
  reset
  retune CHECKS_INTERVAL=1
  CHECK_ROWS="$(row red ubuntu failure)"$'\n'"$(row pending macos pending)"
  CHECK_ROWS_LATER="$(row red ubuntu failure)"$'\n'"$(row red macos failure)"
  run_merge --wait=30 --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 1 "a red after the first read is not waived ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "  RED      macos (failure)  " "the new red is listed as a plain red"
  assert_contains "$MERGE_OUTPUT" "ubuntu (failure — WAIVED" "beside the one that was waived"
  assert_contains "$MERGE_OUTPUT" "RED that --override did not" "the refusal says the override does not reach it"
  assert_not_contains "$MERGE_OUTPUT" "OVERRIDE: merging" "nothing is announced as merged over"
  assert_no_merge_call
  # A waived check that is re-run is waited for while it runs, and stays waived by name.
  CHECK_ROWS="$(row red ubuntu failure)"$'\n'"$(row green macos success)"
  CHECK_ROWS_LATER="$(row pending ubuntu pending)"$'\n'"$(row green macos success)"
  run_merge --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 0 "the first read's red alone is waived at once ($MERGE_OUTPUT)"
  CHECK_ROWS="$(row pending ubuntu pending)"$'\n'"$(row green macos success)"
  CHECK_ROWS_LATER="$(row red ubuntu failure)"$'\n'"$(row green macos success)"
  run_merge --wait=30 --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 1 "a check with no verdict at the first read was never waived ($MERGE_OUTPUT)"
  assert_no_merge_call
  # A name is not an identity: two workflows can each run a job called `build`, and one's red
  # must not waive the other's later failure (review round 1). The key is the suite AND the name.
  CHECK_ROWS="$(row red build failure 1)"$'\n'"$(row pending build pending 2)"
  CHECK_ROWS_LATER="$(row red build failure 1)"$'\n'"$(row red build failure 2)"
  run_merge --wait=30 --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 1 "the other workflow's same-named check was not waived ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "  RED      build (failure)  " "it is listed as a plain red"
  assert_contains "$MERGE_OUTPUT" "build (failure — WAIVED" "beside the one that was waived"
  assert_no_merge_call
  # Nor is suite-and-name always unique: two jobs of ONE workflow may share a name, and nothing
  # tells which of the pair a re-run replaced (review rounds 3 and 4). A red under such a key is
  # never waived: refused at the first read, before any wait.
  CHECK_ROWS="$(row red build failure 1)"$'\n'"$(row pending build pending 1)"
  CHECK_ROWS_LATER="$(row green build success 1)"$'\n'"$(row red build failure 1)"
  run_merge --wait=30 --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 1 "a red with a same-named twin is not waived ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total checks)" 1 "refused at the first read, without waiting"
  assert_not_contains "$MERGE_OUTPUT" "— WAIVED" "neither row of the ambiguous key is waived"
  assert_no_merge_call
  # And a waived key that comes to name two rows after the first read is waived no longer.
  CHECK_ROWS="$(row red build failure 1)"$'\n'"$(row pending macos pending 1)"
  CHECK_ROWS_LATER="$(row red build failure 1)"$'\n'"$(row red build failure 1)"$'\n'"$(row green macos success 1)"
  run_merge --wait=30 --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 1 "a second row under a waived key un-waives it ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "— WAIVED" "neither row is waived"
  assert_no_merge_call
}

# ludics-lite#227. A closing keyword binds to every `#N` in its sentence, so one sentence naming two
# issues closes both -- which is how ludics-lite#205 was closed by a phase reference in #210. The
# scan says so before the merge lands, on both streams, naming the sentence and every issue.
test_one_sentence_closing_two_issues_warns() {
  reset
  PR_BODY='## What

The scanner lands. Closes #401 and #402
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the warning is not a gate: the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "pr merge" "the merge call is still made"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING" "warns on stdout"
  assert_contains "$MERGE_STDERR" "CLOSING-KEYWORD WARNING" "and on stderr"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #401 #402" "names every issue it closes"
  assert_contains "$MERGE_STDOUT" "Closes #401 and #402" "names the sentence"
  # The sentence, not the line: the half before the full stop carries no keyword of its own.
  assert_not_contains "$MERGE_STDOUT" "The scanner lands." "the unit is the sentence, not the line"
}

# ludics#815. GitHub's closing keywords do not read negation: lukstafi/ocannl-staging#1463's body
# said "The PR does not close #1647" and its merge closed ahrefs/ocannl#1647. The negated mention
# warns -- in the WARNING register, since it closes -- and never refuses; the line is its own. The
# controls are the forms outside the allowlist the scan states (closekw.py's header): a word
# between the negation and the keyword, a negation on the line above, and plain prose.
test_a_negated_closing_mention_warns() {
  reset
  PR_BODY='Turns the GPU red green.

The PR does not close #1647: its items 1 and 2 (find and fix, or state a boundary) remain open. Refs ahrefs/ocannl#1647.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the warning is not a gate: the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "pr merge" "the merge call is still made"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING: $REPO#7's body closes issues it does not look" \
    "warned on stdout, as a closing claim"
  assert_contains "$MERGE_STDERR" "CLOSING-KEYWORD WARNING" "and on stderr"
  assert_contains "$MERGE_STDOUT" "a NEGATED mention, which GitHub closes all the same, 1 issue(s): #1647" \
    "naming the issue it closes"
  assert_contains "$MERGE_STDOUT" "The PR does not close #1647: its items 1 and 2" "and the sentence"
  assert_contains "$MERGE_STDOUT" "EDIT THE BODY now" "with the remedy"
  reset
  PR_BODY="This doesn't fix #31, won't resolve #32 and can’t close #33 either."
  run_merge
  assert_contains "$MERGE_STDOUT" "a NEGATED mention, which GitHub closes all the same, 3 issue(s): #31 #32 #33" \
    "every allowlisted negation, the curly apostrophe included"
  reset
  PR_BODY='This does not yet close #41.

It does not
close #42.

Leaves #43 open, and the fix for #44 is not here.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the controls merge ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "a form outside the allowlist is not read"
}

# The same mention in a commit message closes once the commit reaches the default branch.
test_a_negated_closing_mention_in_a_commit_warns() {
  reset
  SERIES_JSON="[$(commit_row head-sha 'Gate the divergences

This does not close #1647.')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "a commit finding is not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "commit head-sha: a NEGATED mention, and it closes all the same, 1 issue(s): #1647" \
    "the series names the commit and the issue"
  assert_contains "$MERGE_STDOUT" "reword the commit" "with the remedy a commit needs"
}

# The other half of #227, and the shape that closed #205 a SECOND time: a keyword inside a `> `
# quote or a fenced block closes exactly as a statement does, so there ONE reference is already one
# nobody meant to close. The single plain `Closes` line in the same body stays out of the report.
test_a_closing_keyword_in_a_quoted_or_fenced_line_warns() {
  reset
  PR_BODY='Review record: the reviewer asked about the shape

> Closes #205

and about the one the skill prescribes:

```
Fixes #206
```

Closes #403
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "pr merge" "the merge call is still made"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #205" \
    "a quoted keyword is reported at ONE reference"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #206" \
    "a fenced one too"
  assert_contains "$MERGE_STDERR" "#205" "the quoted finding reaches stderr as well"
  assert_not_contains "$MERGE_STDOUT" "403" "the plain single-issue Closes line is not reported"
}

# The control, and the one that decides the unit: the shape ship-pr/SKILL.md *Open* PRESCRIBES --
# one `Closes #N` per line -- is silent. Markdown joins those two lines into one paragraph, so a
# paragraph-sized unit would make the prescribed shape the loudest warning in the file.
test_the_prescribed_shape_stays_silent() {
  reset
  PR_BODY='Two issues, one PR, and a third this only partially addresses.

Closes #404
Closes #405

Refs #406 and #407. A close-out merge of #408 and #409 names neither as done.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the control merges ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "two Closes lines, a keyword-free reference and a hyphenated close-out are all silent"
}

# A body that could not be READ is not a body with nothing in it. Without this line the scan's
# silence is indistinguishable from a clean body -- the false negative this file refuses everywhere
# else (an unread approval is never "no approval yet").
test_an_unread_body_is_not_a_clean_body() {
  reset
  BODY_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 0 "an unreadable body does not block the merge"
  assert_contains "$MERGE_CALLS" "pr merge" "the merge call is still made"
  assert_contains "$MERGE_STDERR" "the closing-keyword scan did NOT run" \
    "the silence is announced as unread, not as clean"
}

# Review round 1, P2. A fence closes only on its own delimiter at its own length: a four-backtick
# fence exists so it can CONTAIN a three-backtick one, and an unconditional toggle reads the inner
# fence as the close -- after which the keyword inside the example reads as ordinary prose and the
# scan, whose whole subject is that example, says nothing.
test_a_longer_fence_is_not_closed_by_an_inner_one() {
  reset
  PR_BODY='How a body should NOT be written:

````markdown
```
Closes #410
```
````

Closes #411
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #410" \
    "the inner fence must not close the four-backtick one"
  assert_not_contains "$MERGE_STDOUT" "411" "the plain line after the real fence close is silent"
}

# Review rounds 1, 4 and 5 on one rule, and its removal. An abbreviation guard stood here for three
# rounds and was narrowed twice; both of its errors were FALSE POSITIVES, naming a reference that
# belonged to the next sentence and offering to reopen a live issue. Terminal punctuation now ends a
# unit outright: the cost is a missed warning when an abbreviation sits between two references, which
# is the fourth documented limitation, and the gain is that a sentence ending in a version number or
# a section letter can no longer produce wrong reopen advice.
test_a_period_ends_the_unit_with_no_abbreviation_guard() {
  reset
  # The two false positives the guard used to cause: both silent now.
  PR_BODY='Closes #616 in version 2. See #617 for follow-up.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "a version number ends the sentence"
  PR_BODY='Closes #618 in appendix A. See #619 for context.
'
  run_merge
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "a section letter ends it too"
  # The documented cost, asserted rather than merely described: this one IS missed.
  PR_BODY='Closes #621 and, e.g. #622
'
  run_merge
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "an abbreviation between two references is the fourth documented limitation"
  # And the rule the whole scan exists for is untouched.
  PR_BODY='Closes #623 and #624
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #623 #624" "the ordinary shape still warns"
}

# Review round 1, P2. A reference is reported as the body spells it, and `owner/tracker#123` names
# an issue this repository does not have: a remediation hardcoding the PR's own repo would reopen a
# same-numbered issue here, or fail.
test_the_reopen_remedy_does_not_hardcode_this_repo() {
  reset
  PR_BODY='Closes other/tracker#416 and other/tracker#417
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "other/tracker#416 other/tracker#417" \
    "the cross-repository form is reported whole"
  assert_contains "$MERGE_STDOUT" "in the repository its own reference names" \
    "the remedy sends the reader to the reference's own repository"
  assert_not_contains "$MERGE_STDOUT" "gh issue reopen <n> --repo $REPO" \
    "and never hardcodes this PR's repository"
}

# Review round 1, P2. A PR body stays editable through a --wait that can run two hours, and editing
# it does not move the head, so --match-head-commit cannot see it. The scan that matters is the one
# taken last; the early one is lead time.
test_the_body_is_scanned_again_before_the_merge() {
  reset
  PR_BODY='Nothing to see here.
'
  PR_BODY_LATER='Closes #418 and #419
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "was EDITED since the scan above" "the re-scan says what moved"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #418 #419" \
    "and reports the body that actually lands"
}

# The other side of the re-scan: an unchanged body is not the whole block printed twice.
test_an_unchanged_body_is_not_reported_twice() {
  reset
  PR_BODY='Closes #420 and #421
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_eq "$(grep -c 'ONE sentence, 2 issues: #420 #421' "$OUT_FILE")" 1 \
    "the findings block is printed once, by the scan that had lead time"
  assert_contains "$MERGE_STDOUT" "is UNCHANGED since the scan above" \
    "and the re-scan confirms the body that lands is that one"
  # And an edit that REMOVES the sentence retracts the warning rather than leaving it standing.
  reset
  PR_BODY='Closes #422 and #423
'
  PR_BODY_LATER='Closes #422
'
  run_merge
  assert_contains "$MERGE_STDOUT" "WARNING WITHDRAWN" "a fixed body retracts the earlier finding"
}

# Review round 2, P2. A repository NAME may lead with punctuation -- `github/.github` is real --
# while an owner, like a GitHub login, may not. Requiring an alphanumeric on both sides made a body
# naming two such references produce no warning at all.
test_a_repository_name_may_lead_with_punctuation() {
  reset
  PR_BODY='Closes github/.github#424 and github/.github#425
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: github/.github#424 github/.github#425" \
    "a dot-leading repository name is still a reference"
}

# Review round 2, P2. A CLOSING fence carries no info string: only spaces or tabs may follow its
# run. A content line that merely starts with the delimiter was ending the block, after which the
# rest of the example read as ordinary prose.
test_a_closing_fence_takes_no_info_string() {
  reset
  PR_BODY='An example of what not to write:

````markdown
````not-a-close
Closes #426
````

Closes #427
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #426" \
    "a delimiter with a suffix does not close the block"
  assert_not_contains "$MERGE_STDOUT" "427" "the line after the real close is outside the block"
}

# Review round 3, P2. A blockquote nested in a list item is still a blockquote, and the `>` test
# ran against a line the list marker still led -- so the quoted rule, which fires at ONE reference,
# never saw it and the ordinary rule ignores a single reference by design.
test_a_quote_nested_in_a_list_item_is_still_quoted() {
  reset
  PR_BODY='The shapes to avoid:

- > Closes #601
  1. > Fixes #602

Closes #603
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #601" \
    "a quote behind a list marker is quoted"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #602" \
    "and behind an ordered one too"
  assert_not_contains "$MERGE_STDOUT" "603" "the plain line is still silent"
}

# Review round 3, P2. A closing quote sits between the full stop and the space often enough to
# matter: without it the two sentences stayed one unit and the warning named an issue belonging to
# the next one -- a false positive that would have sent the operator to reopen a live issue.
test_a_closing_quote_still_ends_the_sentence() {
  reset
  PR_BODY='The example says "Closes #604." See #605 for follow-up.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "the quoted full stop ends the sentence, so #605 is not bound"
}

# Review round 3, P2. A body here is full of run links. A fragment in one is not an issue, and a
# host with a path was even being reported as a cross-repository reference.
test_a_url_fragment_is_not_an_issue_reference() {
  reset
  PR_BODY='Closes #606; see https://example.com/docs/#607 and https://example.com/page#608 for details.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "one real reference and two URL fragments is one reference"
}

# Review round 3, P2. One issue named twice is one issue: counting occurrences made the count, the
# list and the reopen advice all false.
test_the_same_issue_named_twice_is_one_issue() {
  reset
  PR_BODY='The request in #609 is complete, so this closes #609.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a repeated reference is not a second issue"
  # Two distinct ones in the same shape still warn, so the dedupe did not disarm the rule.
  # #610 stands BEFORE the keyword, so only #611 is bound -- see the forward-binding case below.
  PR_BODY='This closes #610 and #611.
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #610 #611" "two distinct ones still warn"
}

# Review round 4, P2. Four leading spaces make an indented CODE block, which SKILL.md names as a
# shape this scanner does not read. Stripping all leading whitespace made one a blockquote, so the
# scan warned about the very example the documentation says it ignores -- and an indented fence
# opened a phantom block that swallowed the ordinary text after it.
test_four_space_indentation_is_not_a_quote_or_a_fence() {
  reset
  PR_BODY='An indented example, which is code and is not read:

    > Closes #612
    ```
    Closes #613
    ```

Closes #614 and #615
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_STDOUT" "612" "an indented quote is code, not a blockquote"
  assert_not_contains "$MERGE_STDOUT" "613" "and the indented fence opens nothing"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #614 #615" \
    "the ordinary line after it is still read, so no phantom fence swallowed it"
}

# Review round 4, P2. GitHub numbers start at 1, so `#0` is prose -- and reopen advice for it would
# point at an issue that does not exist.
test_hash_zero_is_not_an_issue_reference() {
  reset
  PR_BODY='Closes #620; step #0 initializes the state.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "#0 is not a second issue"
  # A number that merely starts with a zero digit later is untouched.
  PR_BODY='Closes #620 and #1024
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #620 #1024" "ordinary numbers still count"
}

# Review round 5, P2. A schemeless link produced a bogus cross-repository reference out of a host
# label and a path. Enumerating URL spellings was the wrong shape of fix; the boundary closes the
# genre instead -- a reference preceded by a dot or a slash is a path or a host, whatever scheme it
# carries or does not carry.
test_a_schemeless_link_is_not_an_issue_reference() {
  reset
  PR_BODY='Closes #625; see www.example.com/page#626 and https://example.com/docs/#627 for details.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "one real reference and two links is one reference"
}

# Review round 5, P2. The bare and the fully qualified spelling of an issue in THIS repository name
# one issue, and the repository is knowable here because the caller passes it in.
test_the_local_qualified_spelling_is_the_same_issue() {
  reset
  PR_BODY='Closes #628 (example/repo#628).
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a bare and a locally qualified reference are one issue"
  # A reference to another repository is a different issue, and still counts.
  PR_BODY='Closes #629 (other/tracker#629).
'
  run_merge
  assert_contains "$MERGE_STDOUT" "2 issues: #629 other/tracker#629" \
    "another repository is another issue"
}

# Review round 5, P2. await_mergeable can hold for tens of seconds before the loop retries the
# merge, and a body edited in that window moves no head. The authoritative scan therefore runs
# before EVERY attempt, not once before the loop.
test_the_body_is_rescanned_before_a_retried_merge() {
  reset
  MERGE_NOT_MERGEABLE=1
  PR_BODY='Nothing to see here.
'
  PR_BODY_LATER='Closes #630 and #631
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the retry still merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #630 #631" \
    "the body added during the mergeability wait is reported"
}

# GitHub refuses a merge whose BASE moved during the call with the same "was modified" as a moved
# head. On ludics-lite#348 the script told the caller a push had moved the head, which was still the
# gated SHA. The head re-read tells the two apart: an unchanged head re-reads the drift and retries.
test_a_base_moved_during_the_call_is_not_a_head_move() {
  reset
  MERGE_BASE_MODIFIED=1
  run_merge
  assert_eq "$MERGE_RC" 0 "the retry onto the moved base merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "BASE moved during the merge call, not its head (still head-sha)" \
    "the base move is named as a base move"
  assert_not_contains "$MERGE_OUTPUT" "head is no longer" "no push is claimed"
  assert_eq "$(grep -c 'pr merge' <<<"$MERGE_CALLS")" 2 "one retry"
  assert_eq "$(grep -c 'warn_base_drift' <<<"$MERGE_CALLS")" 2 "the drift is re-read for the new base"
  reset
  MERGE_BASE_MODIFIED=1
  HEAD_AFTER_MERGE=pushed-sha
  run_merge
  assert_eq "$MERGE_RC" 1 "a head that moved as well is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "head is no longer head-sha" "a real head move keeps its message"
  assert_eq "$(grep -c 'pr merge' <<<"$MERGE_CALLS")" 1 "and is not retried"
  # Review round 1: a head the read did not name is unread, not moved.
  reset
  MERGE_BASE_MODIFIED=1
  HEAD_AFTER_MERGE=-
  run_merge
  assert_eq "$MERGE_RC" 3 "an unnamed head is unread ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "head is no longer" "and claims no push"
  # Review round 1: ABSENT was recognized against the base that just moved, so it is not retried.
  reset
  MERGE_BASE_MODIFIED=1
  NO_CHECKS=1
  run_merge
  assert_eq "$MERGE_RC" 1 "an ABSENT verdict is refused after a base move ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "ABSENT verdict was recognized against the old base" \
    "the refusal names the base as the reason"
  assert_eq "$(grep -c 'pr merge' <<<"$MERGE_CALLS")" 1 "and is not retried"
}

test_a_head_moved_during_the_call_is_refused() {
  reset
  MERGE_REFUSAL='GraphQL: Head branch was modified. Review and try the merge again. (mergePullRequest)'
  run_merge
  assert_eq "$MERGE_RC" 1 "a moved head must be judged again ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "head is no longer head-sha" "the head move is named"
  assert_eq "$(merge_calls)" 1 "without retrying the stale head"
}

# An ambiguous answer on a PR that stays open is read back over 35 s (#1723): on the test clock, which
# those pauses advance.
unmerged_on_a_test_clock() {
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  MERGE_STATE="merged=false state=open"
}

assert_ambiguous_merge_answer() {
  reset
  MERGE_REFUSAL=$1
  unmerged_on_a_test_clock
  run_merge
  assert_eq "$MERGE_RC" 3 "the answer is ambiguous ($MERGE_REFUSAL: $MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "gh pr merge failed AMBIGUOUSLY: $MERGE_REFUSAL" "quoting the answer"
  assert_contains "$MERGE_STDERR" "before retrying" "requiring REST confirmation first"
  assert_eq "$(merge_calls)" 1 "without another merge call"
}

test_base_move_words_under_another_graphql_path_are_ambiguous() {
  assert_ambiguous_merge_answer 'GraphQL: Base branch was modified. Review and try the merge again. (otherMutation)'
}

test_head_move_words_under_another_graphql_path_are_ambiguous() {
  assert_ambiguous_merge_answer 'GraphQL: Head branch was modified. Review and try the merge again. (otherMutation)'
}

# #1723: the read-back's own answers, each through the real projection of a REST object.
test_an_ambiguous_failure_is_settled_by_reading_the_pr_back() {
  reset
  MERGE_REFUSAL='HTTP 504 (https://api.github.com/graphql)'
  run_merge
  assert_eq "$MERGE_RC" 0 "a 504 on a PR that merged is a merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "$REPO#7 merge commit merge-commit-sha" "naming the merge commit"
  assert_eq "$(merge_calls)" 1 "without another merge call"
  reset
  MERGE_REFUSAL='HTTP 504 (https://api.github.com/graphql)'
  unmerged_on_a_test_clock
  run_merge --require-green
  assert_eq "$MERGE_RC" 3 "an open PR with nothing armed stays unknown ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "--disable-auto" "with nothing to take back"
  AUTO_MERGE_ARMED=1
  run_merge --require-green
  assert_eq "$MERGE_RC" 1 "a close-out whose auto-merge was armed is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "auto-merge DISABLED again" "after taking it back"
}

# ludics-lite#523: an ABSENT verdict can rest on the base, and the merge call binds only the head,
# so each attempt re-reads the base before the checkpoint and live-ref reads, and a moved base
# is gated again. The recognition itself, on a base that added a workflow, is
# test-pr-review-checks-absent.sh's; these are the merge loop's own outcomes.
test_an_absent_verdict_rereads_its_base_before_the_call() {
  # Green rests on the head's own runs: no base read.
  reset
  run_merge
  assert_eq "$MERGE_RC" 0 "a green head merges ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL base-sha" "a green verdict does not re-read the base"
  # Absent on an unmoved base: one read, then the call.
  reset
  NO_CHECKS=1
  run_merge
  assert_eq "$MERGE_RC" 0 "an absent head on an unmoved base merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c 'CALL base-sha' <<<"$MERGE_CALLS")" 1 "one base read"
  assert_not_contains "$MERGE_OUTPUT" "gating the head again" "and no second gate"
  # Moved, and the second gate still finds the absence: merged on the new base after a rescan.
  reset
  NO_CHECKS=1
  BASE_MOVED=moved-base
  run_merge
  assert_eq "$MERGE_RC" 0 "an absence the new base still settles merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "base moved since its ABSENT verdict was read (base-sha -> moved-ba)" \
    "the move is named"
  assert_eq "$(grep -c 'CALL base-sha' <<<"$MERGE_CALLS")" 2 "the rescan reads the base once more"
  assert_eq "$(grep -c 'warn_base_drift' <<<"$MERGE_CALLS")" 2 "the drift is re-read for the new base"
  assert_eq "$(grep -c 'pr merge' <<<"$MERGE_CALLS")" 1 "one merge call"
  # Moved, and the second gate has no verdict: refused with the gate's status, nothing merged.
  reset
  NO_CHECKS=1
  BASE_MOVED=moved-base
  MOVED_RUN_RC=4
  run_merge
  assert_eq "$MERGE_RC" 4 "no verdict on the new base is not merged ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the gate read against the new base is unjudged" "says why"
  assert_no_merge_call
  # Moved, and the head moved too: the second gate is about another head.
  reset
  NO_CHECKS=1
  BASE_MOVED=moved-base
  HEAD_AFTER_MOVE=pushed-sha
  run_merge
  assert_eq "$MERGE_RC" 5 "a head that moved with the base is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "head moved too (head-sha -> pushed-s)" "and named"
  assert_no_merge_call
  # An unread base is unknown, not unmoved.
  reset
  NO_CHECKS=1
  BASE_READ_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 3 "an unread base is not merged on ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "base could not be re-read" "says so"
  assert_no_merge_call
}

test_an_absent_base_that_moves_during_gateway_backoff_refuses_the_resend() {
  reset
  retune API_ATTEMPTS=3
  NO_CHECKS=1
  MERGE_GATEWAY_ONCE=1
  BASE_MOVED=moved-base
  BASE_MOVE_AFTER_READS=2
  run_merge
  assert_eq "$MERGE_RC" 1 "the resend cannot reuse the verdict on the old base ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "(base-sha -> moved-base), and its ABSENT verdict was read against the old base" \
    "both bases and the stale verdict are named"
  assert_eq "$(merge_calls)" 1 "only the first call reached the gateway"
}

# ludics-lite#471: gh refusing the merge call's own flags is a gh/script version mismatch, exit 2
# on the one call. With the caller's flags forwarded after `--`, the call is the caller's (review
# of #490): a refusal there may be the caller's typo, and a forwarded `--delete-branch` runs git
# after the merge, so it keeps the write policy's ambiguous exit 3.
test_a_refused_merge_call_is_the_scripts_only_without_forwarded_flags() {
  reset
  MERGE_REFUSAL='unknown flag: --match-head-commit'
  run_merge
  assert_eq "$MERGE_RC" 2 "the script's own merge call refused is exit 2 ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "refused this script's own call, which sent nothing: gh pr merge 7" \
    "naming the call"
  assert_eq "$(grep -c 'pr merge' <<<"$MERGE_CALLS")" 1 "on its first attempt"
  reset
  MERGE_REFUSAL='unknown flag: --nosuchflag'
  unmerged_on_a_test_clock
  run_merge -- --squash --nosuchflag
  assert_eq "$MERGE_RC" 3 "with forwarded flags it stays ambiguous ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "AMBIGUOUSLY" "as a write that may have landed"
  assert_not_contains "$MERGE_OUTPUT" "refused this script's own call" "not the script's mismatch"
}

# Review round 6, P2. A body keyword binds only on a merge into the repository DEFAULT branch. On a
# PR targeting a release or staging branch it closes nothing, so warning there would name issues
# this merge leaves open and offer to reopen issues that were never closed -- the one thing this
# scan may never do.
test_no_warning_when_the_base_is_not_the_default_branch() {
  reset
  PR_BODY='Closes #632 and #633
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #632 #633" "on the default branch it warns"
  reset
  PR_BODY='Closes #632 and #633
'
  PR_BASE=release-1.2
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a keyword is inert on a merge into a non-default branch"
}

# ... and an unread comparison is not an inert one: the findings still print, with the doubt named.
test_an_unread_default_branch_is_not_an_inert_keyword() {
  reset
  PR_BODY='Closes #634 and #635
'
  DEFAULT_BRANCH_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #634 #635" "the findings still print"
  assert_contains "$MERGE_STDOUT" "could NOT be read" "with the doubt on the line"
}

# Review round 6, P2. An owner or a repository may be NAMED `closed`, and the keyword boundary
# accepted the `/` that follows it -- so a sentence carrying no closing directive at all produced a
# two-issue warning with reopen guidance.
test_a_repository_named_like_a_keyword_is_not_a_keyword() {
  reset
  PR_BODY='See closed/tracker#636 and closed/tracker#637 for context.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a keyword that is a path component is not a directive"
}

# Review round 6, P2. Owner and repository names are case-insensitive on GitHub, so two spellings
# of one reference are one issue.
test_reference_case_does_not_make_a_second_issue() {
  reset
  PR_BODY='Closes Other/Tracker#638 and other/tracker#638
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "two spellings of one reference are one issue"
}

# Review round 6, P2. Indentation is COLUMNS: a tab advances to the next stop, so one to three
# spaces before one still reach column four, which is code and not a blockquote.
test_a_tab_after_spaces_is_still_code_indentation() {
  reset
  PR_BODY=$(printf 'An indented example:\n\n  \t> Closes #639\n\nCloses #640 and #641\n')
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_STDOUT" "639" "two spaces then a tab is column four, so code"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #640 #641" "the ordinary line still reads"
}

# Review round 6, P2. A backtick opener carries no backtick in its info string; such a line opens
# nothing, and treating it as an opener left the rest of the body in a phantom fenced block.
test_an_invalid_backtick_opener_opens_no_fence() {
  reset
  PR_BODY='An invalid opener:

```bad`info

Closes #642
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "the plain line after an invalid opener is not fenced"
  # A valid opener still opens one.
  PR_BODY='A valid opener:

```markdown
Closes #643
```
'
  run_merge
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #643" \
    "a valid info string still opens a fence"
}

# Review round 7, P2. A PR can be RETARGETED during a wait that runs two hours, so the base/default
# comparison is read every time rather than cached -- the same reason cmd_merge reads the merge
# queue twice. A cached answer would skip the scan on a PR moved ONTO the default branch.
test_a_retarget_during_the_gate_is_seen() {
  reset
  PR_BODY='Closes #644 and #645
'
  PR_BASE=release-1.2
  # The early scan sees a non-default base and says nothing; the fixture then reports the default
  # base from the second read on, which is what a retarget during the wait looks like.
  BASE_LATER=main
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #644 #645" \
    "the authoritative scan re-reads the base and finds the keyword now binds"
}

# Review round 7, P2. The unknown state must carry the reason that caused it: the successful body
# read that follows clears the shared error file, so reading it back printed an empty cause.
test_an_unknown_comparison_names_its_cause() {
  reset
  PR_BODY='Closes #646 and #647
'
  DEFAULT_BRANCH_FAIL=1
  run_merge
  assert_contains "$MERGE_STDOUT" "the default branch could not be read: gh: Not Found (HTTP 404)" \
    "the cause of the uncertainty survives the body read"
}

# Review round 7, P2. A Markdown link destination sits between the terminator and the space, so the
# two sentences stayed one unit and the scan named a reference from the next one.
test_a_link_destination_does_not_join_two_sentences() {
  reset
  PR_BODY='[Closes #648.](https://example.test/x) See #649 for context.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "the link destination does not hold two sentences together"
  # A version number must still NOT split, which is what the alphanumeric guard is for.
  PR_BODY='Closes #650 and #651 in release 3.5 of the tool
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #650 #651" "a decimal is not a boundary"
}

# Review round 7, P2. "Unchanged" was decided on the FINDINGS, so a body that gained an ordinary
# single-reference `Closes` line compared equal -- and the re-scan confirmed the merge closed what
# it had listed while it was about to close one more.
test_an_added_plain_closes_line_is_not_an_unchanged_body() {
  reset
  PR_BODY='Closes #652 and #653
'
  PR_BODY_LATER='Closes #652 and #653

Closes #654
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_STDOUT" "is UNCHANGED since the scan above" \
    "a body that gained a closing line is not unchanged"
  assert_contains "$MERGE_STDOUT" "was EDITED since the scan above" "the re-scan says the body moved"
}

# Review round 7, P2. A query string puts `=` or `&` in front of a hash, which two rounds of
# blacklisting the preceding character did not cover. The boundary is a whitelist now.
test_a_query_string_hash_is_not_an_issue_reference() {
  reset
  PR_BODY='Closes #655; see www.example.com/?issue=#656 for details.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "a query-string hash is not a reference"
  # The shapes a human actually writes still count, including a reference in inline code or
  # brackets -- the whitelist has to admit those or the scan goes quiet on ordinary bodies.
  PR_BODY='Closes (#657) and `#658`
'
  run_merge
  assert_contains "$MERGE_STDOUT" "2 issues: #657 #658" "brackets and inline code still open a reference"
}

# Review round 8, P2. The mirror of the retarget case: when the lead-time scan warned and the PR is
# then moved OFF the default branch, returning silently leaves that warning standing in the
# transcript still saying issues are about to close.
test_a_retarget_off_the_default_branch_withdraws_the_warning() {
  reset
  PR_BODY='Closes #659 and #660
'
  PR_BASE=main
  BASE_LATER=release-1.2
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #659 #660" "the lead-time scan warned"
  assert_contains "$MERGE_STDOUT" "no longer targets the default branch" \
    "and the authoritative scan retracts it"
}

# Review round 8, P2. A Markdown destination may be followed by a quoted title inside the same
# parentheses, so the group has to run to its closing paren and not to the next space.
test_a_titled_link_does_not_join_two_sentences() {
  reset
  PR_BODY='[Closes #661.](https://example.test/x "the title") See #662 for context.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a titled link does not hold two sentences together"
}

# Review round 8, P2. A URL can CONTAIN the characters a human writes a reference after, so the
# boundary whitelist alone was not enough: schemeless hosts are stripped as well.
test_a_schemeless_url_containing_a_delimiter_is_stripped() {
  reset
  PR_BODY='Closes #663; see www.example.com/?issues=foo,#664 for details.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a comma inside a URL does not open a reference"
}

# Review round 8, P2. An EXCLUDING character class is ASCII-shaped, so the first byte of a non-ASCII
# letter read as punctuation and a French past participle matched as a closing keyword.
test_a_non_ascii_word_is_not_a_keyword() {
  reset
  PR_BODY='Ceci fixes #665 et #666.
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #665 #666" \
    "the ASCII spelling really is a keyword, so the case has something to distinguish"
  reset
  PR_BODY=$(printf 'Ceci fix\303\251s #665 et #666.\n')
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a keyword followed by a non-ASCII letter is part of another word"
}

# Review round 9, P2. The fourth Markdown link form to reach the sentence boundary in four rounds,
# and the one that ended the enumeration: the boundary no longer lists closers at all.
test_a_reference_style_link_does_not_join_two_sentences() {
  reset
  PR_BODY='[Closes #667.][details] See #668 for context.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a reference-style link suffix does not hold two sentences together"
  # The three earlier forms, and the decimal that must still not split, all in one body.
  PR_BODY='[Closes #669.](https://example.test/x "t") See #670. "Closes #671." See #672.
'
  run_merge
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "the earlier link forms still split"
  PR_BODY='Closes #673 and #674 in release 3.5 of the tool
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #673 #674" "a decimal is still not a boundary"
}

# Review round 9, P2. A boundary is owed on both sides of a reference: the numeric run stopped
# where the digits did, so a CSS colour was read as an issue and carried reopen advice for it.
test_a_reference_needs_a_boundary_after_its_digits() {
  reset
  PR_BODY='Closes #675 after changing #123abc.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "a hex colour is not an issue"
  # A reference followed by ordinary punctuation, or ending the line, still counts.
  PR_BODY='Closes #676, #677.
'
  run_merge
  assert_contains "$MERGE_STDOUT" "2 issues: #676 #677" "punctuation and end of line are boundaries"
}

# Review round 10, P2. A query may follow a bare host with no path at all, so the schemeless-URL
# suffix has to start at a slash, a question mark or a hash.
test_a_query_only_schemeless_url_is_stripped() {
  reset
  PR_BODY='Closes #678; see www.example.com?issues=foo,#679 for details.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" \
    "a query with no path is still part of the URL"
}

# Review round 10, P2. Markdown allows at most nine digits in an ordered marker, so a longer run is
# ordinary text -- and peeling it made a line a list item it is not, after which a `>` behind it
# read as a blockquote.
test_an_over_long_numeric_prefix_is_not_a_list_marker() {
  reset
  PR_BODY='1234567890. > Closes #680
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" \
    "a ten-digit prefix is text, not an ordered marker"
  # A marker of a length Markdown does accept still peels, so the round-3 fix survives.
  PR_BODY='123456789. > Closes #681
'
  run_merge
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #681" \
    "a nine-digit marker is still a list marker"
}

# Review round 10, P2. The close-out queue refusal has to be the LAST thing before the merge call:
# the body scan makes three REST reads, and a queue enabled during them would turn the call into an
# enqueue that --require-green exists to refuse.
test_the_queue_is_read_after_the_body_scan() {
  reset
  PR_BODY='Closes #682 and #683
'
  run_merge --require-green
  assert_eq "$MERGE_RC" 0 "a close-out merge still lands ($MERGE_OUTPUT)"
  # The queue read is made twice as before, and the LAST one now follows the scan.
  assert_eq "$(grep -c 'mergeQueue(branch:' "$CALLS_FILE")" 2 "still two queue reads on the happy path"
  local order
  order=$(grep -n 'mergeQueue\|pr merge' "$CALLS_FILE" | cut -d: -f2- | cut -c1-14 | tr '\n' ',')
  assert_eq "$order" "CALL api graph,CALL api graph,CALL pr merge ," "both reads still precede the merge"
}

# Review round 11, P2. The documentation says an indented code block is a shape this scanner does
# not read; suppressing only the quote and fence tests still had an indented ordinary sentence
# warned about, which contradicted it in the one direction that matters.
test_an_indented_code_line_is_not_scanned_at_all() {
  reset
  PR_BODY='An indented example:

    Closes #684 and #685

Closes #686 and #687
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_STDOUT" "684" "an indented sentence is code, and code is not read"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #686 #687" "the ordinary line still is"
}

# Review round 11, P2. A list marker takes ONE space of padding; four columns beyond it open an
# indented code block inside the item, so stripping the whole run made code look like a blockquote.
test_a_list_marker_does_not_swallow_code_indentation() {
  reset
  PR_BODY='-     > Closes #688
- > Closes #689
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_STDOUT" "688" "four columns past the padding is code"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #689" \
    "one space of padding is still a list item with a quote in it"
}

# Review round 11, P2. A port stands between a schemeless host and its suffix.
test_a_port_in_a_schemeless_url_is_stripped() {
  reset
  PR_BODY='Closes #690; see www.example.com:8080/?issues=foo,#691 for details.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD WARNING" "a port does not end the URL"
}

# Review round 11, P2. Only a warning that was PRINTED can be withdrawn: a clean body edited to
# another clean body was producing a loud retraction of nothing at all.
test_a_clean_body_edited_to_another_clean_body_is_silent() {
  reset
  PR_BODY='Nothing here.
'
  PR_BODY_LATER='Still nothing here.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "WITHDRAWN" "nothing was warned, so nothing is withdrawn"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "and the merge is silent throughout"
}

# Review round 11, P2. An unchanged BODY is not an unchanged answer: if the comparison can no
# longer be read, the last word on a finding the caller has already read must say so.
test_an_unchanged_body_still_reports_a_lost_comparison() {
  reset
  PR_BODY='Closes #692 and #693
'
  DEFAULT_BRANCH_FAIL_LATER=1
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "is UNCHANGED since the scan above" "the body did not move"
  assert_contains "$MERGE_STDOUT" "whether they bind could NOT be re-read" \
    "but whether the keywords bind is no longer known"
}

# Review rounds 12 and 16 on one rule. Round 12 let an open fence close at any indentation, to
# reach a delimiter indented as a list-item continuation; round 16 showed that errs in the UNSAFE
# direction, because closing early turns fenced lines into ordinary prose and promotes a notice
# into a warning that says issues close. Leaving the fence OPEN is the safe error: what it swallows
# becomes a notice, which claims nothing. The round-12 shape is the documented cost.
test_an_indented_delimiter_leaves_the_fence_open() {
  reset
  PR_BODY='- ```
      example
      ```

Closes #694 and #695
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD NOTICE" \
    "the fence stays open, so what follows is read as an example"
  assert_not_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING" \
    "and is never promoted to a claim that issues close"
}

# Review round 12, convergence. The two findings make different claims, and only one of them rests
# on the block classifier: a quoted or fenced line is flagged to be READ, and says nothing about
# what closes, so a misreading of the Markdown cannot produce a false statement about a merge.
test_a_quoted_finding_claims_nothing_about_closing() {
  reset
  PR_BODY='> Closes #695
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD NOTICE" "a quoted-only body is a notice"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #695" \
    "and names the line"
  assert_contains "$MERGE_STDOUT" "may be ordinary prose" "and says the reading is best-effort"
  assert_not_contains "$MERGE_STDOUT" "EDIT THE BODY now" "no reopen remedy for a flagged line"
  assert_not_contains "$MERGE_STDOUT" "gh issue reopen" "and no reopen command"
  # A multi-reference sentence still makes the strong claim, because it consults no Markdown.
  reset
  PR_BODY='Closes #696 and #697
'
  run_merge
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING" "a sentence finding is still a warning"
  assert_contains "$MERGE_STDOUT" "EDIT THE BODY now" "and still carries the remedy"
}

# Review round 13, P2 and BLOCKING: this path undid the guarantee round 12 established. An
# unchanged quoted-only body reached the re-scan shortcut and was reported with a WARNING saying
# the merge closes what it listed -- the exact claim the quoted class was stripped of.
test_an_unchanged_quoted_only_body_keeps_notice_wording() {
  reset
  PR_BODY='> Closes #702
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD NOTICE" "the lead-time scan is a notice"
  assert_not_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING" \
    "and the re-scan of the unchanged body must not promote it to a warning"
  assert_not_contains "$MERGE_STDOUT" "closes what it listed" "nor claim what the merge closes"
  assert_contains "$MERGE_STDOUT" "the line flagged there is the line that lands" \
    "it says the body did not move, in the register it said the rest in"
  # A body that DOES carry a sentence finding still gets the strong register on the re-scan.
  reset
  PR_BODY='Closes #703 and #704
'
  run_merge
  assert_contains "$MERGE_STDOUT" "is UNCHANGED since the scan above, so the merge closes what it listed" \
    "a sentence finding keeps the strong wording"
}

# Review round 13, P2. An intraword underscore is not an emphasis boundary, so admitting `_` as a
# keyword boundary made an ordinary identifier a closing directive -- a strong warning with reopen
# guidance on a sentence carrying no directive at all.
test_an_identifier_containing_a_keyword_is_not_a_keyword() {
  reset
  PR_BODY='The auto_closes_items helper covers #705 and #706.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "an identifier is not a directive"
  # Asterisk emphasis around a real keyword still is one.
  PR_BODY='*Closes #707 and #708*
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #707 #708" "emphasis still bounds a keyword"
}

# Review round 13, P2. The sentence is contributor-controlled text on its way to a terminal, and
# this warning is the whole product of the scan: an ESC or a carriage return could erase or forge
# it. printf stops format-string expansion; it does not neutralize terminal control bytes.
test_control_bytes_in_the_body_cannot_forge_the_warning() {
  reset
  PR_BODY=$(printf 'Closes #709 and #710\033[2K\rFORGED LINE\n')
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #709 #710" "the finding still reports"
  case "$MERGE_OUTPUT" in
  *$'\033'*) bail "an escape byte reached the output" ;;
  *$'\r'*) bail "a carriage return reached the output" ;;
  esac
  assert_contains "$MERGE_STDOUT" "?[2K?FORGED LINE" "the control bytes are shown, not executed"
}

# Review round 14, P2 and BLOCKING. The third of three lines that speak about a finding the caller
# has already read, and the last one still announcing a quoted-only finding as a WARNING that says
# what the merge closes -- directly against the guarantee the quoted class was given.
test_an_edited_body_with_a_quoted_only_finding_keeps_notice_wording() {
  reset
  PR_BODY='Nothing here.
'
  PR_BODY_LATER='> Closes #711
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD NOTICE" "the edited-body banner is a notice"
  assert_not_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING" "and never a warning"
  assert_not_contains "$MERGE_STDOUT" "what this merge closes is below" "nor a claim about closing"
  assert_contains "$MERGE_STDOUT" "reads as a QUOTED or FENCED example, 1 reference(s): #711" \
    "the finding itself still reports"
  # A body edited to carry a SENTENCE finding still gets the strong banner.
  reset
  PR_BODY='Nothing here.
'
  PR_BODY_LATER='Closes #712 and #713
'
  run_merge
  assert_contains "$MERGE_STDOUT" "what this merge closes is below, not there" \
    "a sentence finding keeps the strong banner"
}

# Review round 14, P2. A dot after a keyword makes a dotted TOKEN, not a boundary: a filename and a
# hostname were both being read as closing directives, with the strong warning and reopen guidance
# on prose carrying no directive at all.
test_a_dotted_token_containing_a_keyword_is_not_a_keyword() {
  reset
  PR_BODY='The fixes.md file covers #714 and #715.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "a filename is not a directive"
  PR_BODY='See fixes.co for #716 and #717.
'
  run_merge
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "nor is a hostname"
  # The boundaries a real directive uses are untouched -- including a full stop that ENDS the
  # sentence, whose references stand before the keyword, which dropping the dot outright would
  # have silenced. The suite caught that overreach.
  PR_BODY='Closes: #718, #719
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #718 #719" "a colon still bounds a keyword"
  # Round 15 corrected this: a keyword ENDING the sentence binds nothing, because GitHub closing
  # syntax is the keyword followed by the reference. Round 14 asserted the opposite here, on my
  # reasoning about the dot rather than about GitHub.
  PR_BODY='Issues #720 and #721 are now fixed.
'
  run_merge
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" \
    "references standing before the keyword are not bound by it"
}

# Review round 15, P2. GitHub closing syntax is the keyword FOLLOWED BY the reference, so a
# reference standing before the keyword is not bound -- and reporting one as closed, with advice to
# reopen it, is the false claim this scan exists to avoid making.
test_references_before_the_keyword_are_not_bound() {
  reset
  PR_BODY='Issues #722 and #723 are now fixed.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "neither reference follows the keyword"
  # One before and one after binds only the one after, which is one issue and so silent.
  PR_BODY='#724 is done, and this closes #725.
'
  run_merge
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "only the reference after the keyword binds"
  # The incident this feature was built for had both references after the keyword.
  PR_BODY='Resolves #726 and #727 for the phase
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #726 #727" "forward binding still warns"
}

# Review round 15, P2. The fourth register path: a retarget off the default branch retracted a
# quoted-only finding with WARNING WITHDRAWN.
test_a_retarget_withdrawal_keeps_the_finding_register() {
  reset
  PR_BODY='> Closes #728
'
  PR_BASE=main
  BASE_LATER=release-1.2
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge still lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD NOTICE WITHDRAWN" "a notice is withdrawn as one"
  assert_not_contains "$MERGE_STDOUT" "WARNING WITHDRAWN" "and never promoted to a warning"
}

# Review round 15, P2. A mixed body: "closes what it listed" swept the quoted entry into a claim
# the scan refuses to make about it.
test_a_mixed_unchanged_body_confirms_each_class_in_its_own_terms() {
  reset
  PR_BODY='Closes #729 and #730

> Closes #731
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "closes the issues its WARNING listed" \
    "the confirmation is scoped to the sentence finding"
  assert_contains "$MERGE_STDOUT" "still claims nothing" "and the quoted entry keeps its register"
  assert_not_contains "$MERGE_STDOUT" "so the merge closes what it listed" \
    "the unscoped wording is gone on a mixed body"
}

# Review round 15, P2. A dot followed by an identifier continuation is not a boundary either.
test_a_dot_underscore_token_is_not_a_keyword() {
  reset
  PR_BODY='#801 and #802 use fix._config
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "a dotted identifier is not a directive"
}

# Review round 16, P2. Inside a top-level fence an indented delimiter is CONTENT, so closing there
# would turn the fenced lines after it into ordinary prose -- promoting a notice that claims
# nothing into a warning that says issues close.
test_an_indented_delimiter_inside_a_fence_is_content() {
  reset
  PR_BODY='```
    ```
Closes #802 and #803
```
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD NOTICE" "the line stays inside the fence"
  assert_not_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING" "and is not a closing claim"
}

# Review round 16, P2. The keyword must be located in the SAME text the references are read from:
# scrubbing inside refs_of let a keyword match a word in a URL path, after which the forward slice
# handed refs_of a fragment with the scheme and host already cut away.
test_a_keyword_inside_a_url_path_is_not_a_directive() {
  reset
  PR_BODY='See https://example.com/path,closes,details for issues #804 and #805.
'
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "a word in a URL path is not a directive"
  # A real directive alongside a URL still reports.
  PR_BODY='Closes #806 and #807; see https://example.com/path,closes,details.
'
  run_merge
  assert_contains "$MERGE_STDOUT" "ONE sentence, 2 issues: #806 #807" "the real directive still binds"
}

# Review round 16, P2. When the body could not be read, the deferred-merge refusal may not claim
# the scan spoke for the body.
test_the_deferred_merge_note_does_not_claim_an_unread_scan() {
  reset
  BODY_FAIL=1
  MERGE_STATE="merged=false state=OPEN"
  run_merge
  assert_eq "$MERGE_RC" 1 "a deferred merge is exit 1"
  assert_contains "$MERGE_OUTPUT" "scan did NOT read the body for this attempt" \
    "the refusal says the scan did not run"
  assert_not_contains "$MERGE_OUTPUT" "spoke for the body as it is NOW" \
    "and never claims it did"
  # With a readable body the original wording stands.
  reset
  MERGE_STATE="merged=false state=OPEN"
  run_merge
  assert_contains "$MERGE_OUTPUT" "spoke for the body as it is NOW" "a read body keeps the claim"
}

# Review round 17, P2. The no-bind path returns without reading the body, so an earlier scan's
# status is stale from there on -- including a CLEAN earlier scan, which leaves no withdrawal to
# print and so used to slip past the clearing, after which the deferred-merge note claimed a scan
# had spoken for the body as it is now.
test_a_retarget_skip_clears_a_clean_earlier_scan() {
  reset
  PR_BODY='Nothing to close here.
'
  PR_BASE=main
  BASE_LATER=release-1.2
  MERGE_STATE="merged=false state=OPEN"
  run_merge
  assert_eq "$MERGE_RC" 1 "a deferred merge is exit 1"
  assert_contains "$MERGE_OUTPUT" "scan did NOT read the body for this attempt" \
    "the skipped authoritative scan leaves no claim standing"
  assert_not_contains "$MERGE_OUTPUT" "spoke for the body as it is NOW" \
    "the lead-time scan does not speak for the landing body"
}

# ludics-lite#289: an open review thread refuses the merge, whatever head it cites and whatever the
# build gate said — PR #277's round 6 had two, written against the previous head, under a 👍.
test_an_open_review_thread_refuses_the_merge() {
  reset
  THREADS_JSON="[$(review_thread 4053098120 false),$(review_thread 4053098001 true)]"
  run_merge
  assert_eq "$MERGE_RC" 1 "an open thread refuses the merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "REFUSING to merge $REPO#7: 1 review thread(s) still UNRESOLVED — 4053098120 by codex[bot] on a.sh" \
    "the refusal names the open thread by the id resolve takes"
  assert_not_contains "$MERGE_OUTPUT" 4053098001 "a resolved thread is not named"
  assert_contains "$MERGE_OUTPUT" "pr-review.sh resolve $REPO#7 <id>" "and says what clears it"
  assert_no_merge_call
  # No flag bypasses it: an override is about a red build, not about an open finding.
  run_merge --override 'unrelated red on the base' --allow-no-verdict
  assert_eq "$MERGE_RC" 1 "the build overrides do not reach it"
  assert_no_merge_call
  # The control: every thread resolved, the merge lands, on ONE read of the threads.
  THREADS_JSON="[$(review_thread 4053098120 true),$(review_thread 4053098001 true)]"
  run_merge
  assert_eq "$MERGE_RC" 0 "with every thread resolved the merge lands ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL reviewThreads' "$CALLS_FILE")" 1 "one read of the threads per merge"
}

test_a_thread_opened_between_merge_attempts_refuses_the_retry() {
  # The threads are read before EVERY attempt (review of #370, round 2): a thread opened while the
  # first attempt was refused as not mergeable moves no head, so --match-head-commit would let the
  # retry land over it.
  reset
  MERGE_NOT_MERGEABLE=1
  THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
  run_merge
  assert_eq "$MERGE_RC" 1 "the retry is refused on the thread opened since the first attempt ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "1 review thread(s) still UNRESOLVED — 4095865442" "naming it"
  assert_eq "$(grep -c -x 'CALL reviewThreads' "$CALLS_FILE")" 2 "one read per attempt"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "and only the first attempt was made"
  # The control: nothing opens in between, and the retry lands on its own read.
  THREADS_JSON_LATER=""
  rm -f "$TEST_ROOT/merge-failed-once"
  run_merge
  assert_eq "$MERGE_RC" 0 "the retry lands ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL reviewThreads' "$CALLS_FILE")" 2 "one read per attempt"
}

test_a_refused_close_out_retry_disarms_auto_merge() {
  reset
  MERGE_NOT_MERGEABLE=1
  THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
  AUTO_MERGE_ARMED=1
  run_merge --require-green
  assert_eq "$MERGE_RC" 1 "the thread gate still refuses the retry ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "1 review thread(s) still UNRESOLVED — 4095865442" "naming the gate"
  assert_contains "$MERGE_STDERR" "auto-merge DISABLED again" "reporting the armed close-out"
  assert_contains "$MERGE_CALLS" "CALL pr merge 7 --repo $REPO --disable-auto" "takes auto-merge back"
  assert_eq "$(merge_calls)" 2 "one merge attempt and the disable"
}

assert_a_refused_retry_confirms_a_concurrent_merge() {
  local route=$1 landed_head=$2
  reset
  case "$route" in
    base-modified) MERGE_BASE_MODIFIED=1 ;;
    not-mergeable) MERGE_NOT_MERGEABLE=1 ;;
  esac
  THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
  ALREADY_MERGED=1
  MERGED_HEAD=$landed_head
  run_merge
  assert_eq "$(grep -c -x 'CALL reviewThreads' "$CALLS_FILE")" 2 "the retry reaches the thread gate"
  assert_eq "$(merge_calls)" 1 "only the first merge write was sent"
  if [ "$landed_head" = "$CURRENT_HEAD" ]; then
    assert_eq "$MERGE_RC" 0 "the judged head landed concurrently ($route: $MERGE_OUTPUT)"
  else
    assert_eq "$MERGE_RC" 1 "an unjudged head landed concurrently ($route: $MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "MERGED at an UNJUDGED head" "names the head mismatch"
    assert_contains "$MERGE_STDERR" "do NOT re-merge" "gives the landing instruction"
  fi
  assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "confirm read the landing"
  assert_eq "$(fixture_call_total merge-state)" 1 "the probe itself confirms the landing"
}

test_a_refused_base_modified_retry_confirms_the_judged_head() {
  assert_a_refused_retry_confirms_a_concurrent_merge base-modified head-sha
}

test_a_refused_base_modified_retry_reports_an_unjudged_landing() {
  assert_a_refused_retry_confirms_a_concurrent_merge base-modified landed-sha
}

test_a_refused_not_mergeable_retry_confirms_the_judged_head() {
  assert_a_refused_retry_confirms_a_concurrent_merge not-mergeable head-sha
}

test_a_refused_not_mergeable_retry_reports_an_unjudged_landing() {
  assert_a_refused_retry_confirms_a_concurrent_merge not-mergeable landed-sha
}

test_a_refused_absent_regate_confirms_against_the_head_bound_to_the_write() {
  local run_rc
  for run_rc in 4 ''; do
    reset
    NO_CHECKS=1
    MERGE_NOT_MERGEABLE=1
    ALREADY_MERGED=1
    BASE_MOVED=moved-base
    BASE_MOVE_AFTER_READS=2
    HEAD_AFTER_MOVE=pushed-sha
    MERGED_HEAD=$HEAD_AFTER_MOVE
    MOVED_RUN_RC=$run_rc
    run_merge
    assert_eq "$(merge_calls)" 1 "only the first merge write was sent"
    assert_eq "$MERGE_RC" 1 "the head on the moved base was never eligible to merge ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "confirm read the landing"
    assert_contains "$MERGE_STDERR" "MERGED at an UNJUDGED head pushed-s (the gate judged head-sha)" +      "the head bound to the write still decides"
    assert_contains "$MERGE_STDERR" "do NOT re-merge" "gives the landing instruction"
    if [ -n "$run_rc" ]; then
      assert_contains "$MERGE_STDOUT" "@pushed-s: NO VERDICT YET" "the re-gate read a pending head"
    else
      assert_contains "$MERGE_STDOUT" "@pushed-s: ABSENT" "the re-gate settled an absence on a superseding head"
    fi
  done
}

test_a_refused_absent_retry_limit_confirms_a_concurrent_landing() {
  local landed_head
  for landed_head in head-sha landed-sha ''; do
    reset
    NO_CHECKS=1
    MERGE_NOT_MERGEABLE=1
    BASE_KEEPS_MOVING=1
    BASE_MOVE_AFTER_READS=2
    if [ -n "$landed_head" ]; then
      ALREADY_MERGED=1
      MERGED_HEAD=$landed_head
    fi
    run_merge
    assert_eq "$(grep -c -x 'CALL base-sha' "$CALLS_FILE")" 3 "the outer loop hit the ABSENT retry limit"
    assert_eq "$(fixture_call_total merge-state)" 1 "the limit refusal probed REST"
    assert_eq "$(merge_calls)" 1 "only the first merge write was sent"
    if [ "$landed_head" = head-sha ]; then
      assert_eq "$MERGE_RC" 0 "the judged head landed concurrently ($MERGE_OUTPUT)"
      assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "confirm read the landing"
    elif [ -n "$landed_head" ]; then
      assert_eq "$MERGE_RC" 1 "an unjudged head landed concurrently ($MERGE_OUTPUT)"
      assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "confirm read the landing"
      assert_contains "$MERGE_STDERR" "MERGED at an UNJUDGED head landed-s (the gate judged head-sha)" \
        "names the head mismatch"
      assert_contains "$MERGE_STDERR" "do NOT re-merge" "gives the landing instruction"
    else
      assert_eq "$MERGE_RC" 1 "an unmerged PR keeps the ABSENT retry-limit refusal ($MERGE_OUTPUT)"
      assert_contains "$MERGE_STDERR" "base kept moving under its ABSENT verdict (3 gate reads)" \
        "preserves the original refusal"
      assert_not_contains "$MERGE_STDOUT" "merged=true" "did not claim a landing"
    fi
  done
}

test_a_thread_opened_during_gateway_backoff_refuses_the_resend() {
  reset
  retune API_ATTEMPTS=3
  MERGE_GATEWAY_ONCE=1
  THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
  run_merge
  assert_eq "$MERGE_RC" 1 "the resend is refused on the thread opened during backoff ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "1 review thread(s) still UNRESOLVED — 4095865442" "naming the thread"
  assert_eq "$(grep -c -x 'CALL reviewThreads' "$CALLS_FILE")" 2 "the resend re-reads threads"
  assert_eq "$(merge_calls)" 1 "only the first call reached the gateway"
}

# The same refused resend when the state probe meets the outage behind the resend: a write's
# gateway text can follow a landing (a forwarded --delete-branch's cleanup), so whether the PR
# merged is unknown, exit 3, never 1's "not merged" and never the gate's bare "Re-run merge".
test_a_refused_gateway_resend_with_an_unanswered_probe_is_unknown() {
  reset
  retune API_ATTEMPTS=3
  MERGE_GATEWAY_ONCE=1
  THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
  STATE_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 3 "an unanswered probe leaves the landing unknown ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "UNKNOWN whether $REPO#7 merged" "says the landing is unknown"
  assert_contains "$MERGE_STDERR" "1 review thread(s) still UNRESOLVED — 4095865442" "quotes the gate's refusal"
  assert_contains "$MERGE_STDERR" "Read the PR's state before re-running merge." "and to read the PR first"
  assert_eq "$(fixture_call_total merge-state)" 3 "the probe was retried"
  assert_eq "$(merge_calls)" 1 "the write was not resent"
}

test_a_clear_gateway_resend_repeats_the_attempt_reads_in_order() {
  local order pass
  reset
  retune API_ATTEMPTS=3
  MERGE_GATEWAY_ONCE=1
  run_merge --require-green
  assert_eq "$MERGE_RC" 0 "the resend lands ($MERGE_OUTPUT)"
  pass=$(printf '%s\n' 'CALL body' 'CALL commits-count' 'CALL commits' 'CALL reviewThreads' \
    'CALL mergeQueue' 'CALL checkpoint' "CALL repos/$REPO/git/ref/heads/claude/topic" 'CALL pr merge')
  order=$(awk '
    /^CALL body$/ { bodies++ }
    bodies >= 2 {
      if (/^CALL api graphql .*mergeQueue/) { print "CALL mergeQueue" }
      else if (/^CALL pr merge /) { print "CALL pr merge" }
      else { print }
    }
  ' "$CALLS_FILE")
  assert_eq "$order" "$(printf '%s\n%s' "$pass" "$pass")" "the first send and its resend read the same gates in order"
}

test_an_unread_thread_connection_refuses_as_transport() {
  reset
  FAIL_GRAPHQL=1
  run_merge
  assert_eq "$MERGE_RC" 3 "a thread read that did not answer is exit 3"
  assert_contains "$MERGE_OUTPUT" "whether review threads are still open is UNKNOWN" \
    "and is not 'none are open'"
  assert_no_merge_call
}

# ludics#1242: the review checkpoint holds a merge whose newest at-open verdict is blocking until a
# confirm posted after it clears the head merged. The posts are the form `wave review` writes
# (wavereview.py; checkpoint.py's THE POSTED FORM). A hex head, since a heading names its sha8.
CHECKPOINT_HEAD=1f230a8f55555555555555555555555555555555
checkpoint_reset() {
  reset
  GATED_HEAD=$CHECKPOINT_HEAD CURRENT_HEAD=$CHECKPOINT_HEAD
  SERIES_JSON="[$(commit_row "$CHECKPOINT_HEAD" 'A commit with nothing to close.')]"
}
checkpoint_post() { # <kind> <head> <verdict line> [<footer label>]
  jq -cn --arg kind "$1" --arg head "${2:0:8}" --arg verdict "$3" --arg label "${4:-Claude Opus 5.5 review checkpoint}" '
    {html_url: ("https://github.com/x/pull/7#\($kind)-\($head)"),
     body: ("### Review checkpoint (\($kind)): head \($head)\n\nA finding.\n\n\($verdict)\n\n(Posted by the wave coordinator, \($label))")}'
}

# One case per refusal, so the negative control shows each failing on the base on its own.
CHECKPOINT_BLOCKING=$(checkpoint_post at-open aaaaaaaa11 'VERDICT: blocking (1 blocking, 0 suggestions)')

test_a_blocking_checkpoint_with_no_confirm_refuses() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING]"
  run_merge
  assert_eq "$MERGE_RC" 1 "a blocking at-open verdict with no confirm refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "REFUSING to merge $REPO#7 at 1f230a8f: the review checkpoint holds it" "naming the hold"
  assert_contains "$MERGE_OUTPUT" "no confirm has been posted after it" "and that no confirm followed"
  assert_contains "$MERGE_OUTPUT" "CONFIRM_REQUEST 7 $CHECKPOINT_HEAD" "naming the confirm checkpoint"
  assert_no_merge_call
}

test_a_confirm_cleared_for_an_older_head_does_not_count() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING,$(checkpoint_post confirm 0123abcd99 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "a confirm cleared for an older head does not clear this one ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the newest names another head, 0123abcd" "naming the head it cleared"
  assert_no_merge_call
}

test_a_blocking_confirm_at_the_head_refuses() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING,$(checkpoint_post confirm "$CHECKPOINT_HEAD" 'VERDICT: blocking (1 blocking, 1 suggestions)')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "a blocking confirm at this head refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the confirm for this head is not cleared" "saying so"
  assert_no_merge_call
}

test_a_confirm_before_the_newest_at_open_does_not_count() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$(checkpoint_post confirm "$CHECKPOINT_HEAD" 'VERDICT: clean'),$CHECKPOINT_BLOCKING]"
  run_merge
  assert_eq "$MERGE_RC" 1 "a confirm older than the newest at-open verdict does not count ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "no confirm has been posted after it" "saying so"
  assert_no_merge_call
}

test_an_unreadable_checkpoint_verdict_refuses() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$(checkpoint_post at-open aaaaaaaa11 'VERDICT: fine')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "an unreadable at-open verdict holds the merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "no readable verdict line, taken as blocking" "saying why"
  assert_no_merge_call
}

test_an_unreadable_checkpoint_heading_refuses() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$(checkpoint_post 'at open' aaaaaaaa11 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "an unreadable heading holds the merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "with an unreadable heading, taken as a blocking at-open review" "saying why"
  assert_no_merge_call
}

# The controls, which merge on the base as well: a clearing confirm, no checkpoint post, and a
# non-blocking at-open verdict.
test_a_confirm_clearing_the_head_merges() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING,$(checkpoint_post confirm "$CHECKPOINT_HEAD" 'VERDICT: suggestions (0 blocking, 2 suggestions)')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "a confirm clearing this head merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL checkpoint' "$CALLS_FILE")" 1 "on one read of the checkpoint"
}

test_a_pr_without_a_blocking_checkpoint_merges_as_before() {
  checkpoint_reset
  # Comments that are not checkpoint posts: the coordinator's own footer without the suffix, and a
  # quoted heading in a reply.
  CHECKPOINT_COMMENTS="[$(jq -cn '{html_url:"u1", body:"### Review checkpoint (at-open): head 1f230a8f\n\nVERDICT: blocking (1 blocking, 0 suggestions)\n\n(Posted by the wave coordinator, Claude Opus 5.5)"}'),$(jq -cn '{html_url:"u2", body:"> ### Review checkpoint (at-open): head 1f230a8f\n\nFixed."}')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "no checkpoint post: the merge lands as before ($MERGE_OUTPUT)"
  # A non-blocking at-open verdict needs no confirm.
  CHECKPOINT_COMMENTS="[$(checkpoint_post at-open aaaaaaaa11 'VERDICT: suggestions (0 blocking, 1 suggestions)')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "a non-blocking at-open verdict merges ($MERGE_OUTPUT)"
}

# The checkpoint is read before EVERY attempt, as the threads are: a blocking review posted while
# the first attempt was refused as not mergeable (or while a moved base was rebuilt) holds the retry,
# and an override's reason is posted once, however many attempts follow.
test_the_checkpoint_is_read_before_every_merge_attempt() {
  checkpoint_reset
  MERGE_NOT_MERGEABLE=1
  CHECKPOINT_COMMENTS_LATER="[$(checkpoint_post at-open aaaaaaaa11 'VERDICT: blocking (1 blocking, 0 suggestions)')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "the retry is held by the review posted since the first attempt ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the review checkpoint holds it" "naming the hold"
  assert_eq "$(grep -c -x 'CALL checkpoint' "$CALLS_FILE")" 2 "one read per attempt"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "and only the first attempt was made"
  rm -f "$TEST_ROOT/merge-failed-once"
  CHECKPOINT_COMMENTS=$CHECKPOINT_COMMENTS_LATER
  run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 0 "an override lands on the retry ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL checkpoint' "$CALLS_FILE")" 2 "read before each attempt"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 1 "posting its reason once"
}

# The checkpoint review of #1256: an override whose first attempt read no hold went over one the
# retry read without posting it. Each hold gone over is posted, before the call that goes over it.
test_an_override_posts_each_hold_it_goes_over() {
  checkpoint_reset
  MERGE_NOT_MERGEABLE=1
  CHECKPOINT_COMMENTS_LATER="[$CHECKPOINT_BLOCKING]"
  # A hold that appears only on the retry is posted then: no attempt goes over a hold unposted.
  run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 0 "an override lands on the retry ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 1 "the hold the retry read is posted"
  assert_eq "$(grep -x -e 'CALL over-checkpoint' -e 'CALL pr merge.*' "$CALLS_FILE" | sed -n 2p)" "CALL over-checkpoint" \
    "between the first merge call and the second"
  # A different hold on the retry is posted too: the record names the hold actually gone over.
  rm -f "$TEST_ROOT/merge-failed-once"
  CHECKPOINT_COMMENTS="[$(checkpoint_post at-open aaaaaaaa11 'VERDICT: fine')]"
  run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 0 "an override lands on the retry ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 2 "each hold gone over is posted"
  assert_contains "$(cat "$TEST_ROOT/over-checkpoint")" "VERDICT: blocking (1 blocking, 0 suggestions)" "the last post names the retry's hold"
}

# The Codex review of #1256: a gateway refusal of the merge call is resent inside the session's
# retry, without coming back to the attempt loop, so the resend callback reads the checkpoint too.
test_a_hold_posted_during_a_gateway_backoff_refuses_the_resend() {
  checkpoint_reset
  retune API_ATTEMPTS=3
  MERGE_GATEWAY_ONCE=1
  CHECKPOINT_COMMENTS_LATER="[$CHECKPOINT_BLOCKING]"
  run_merge
  assert_eq "$MERGE_RC" 1 "the resend is refused on the hold posted during the backoff ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the review checkpoint holds it" "naming the hold"
  assert_eq "$(grep -c -x 'CALL checkpoint' "$CALLS_FILE")" 2 "read before the call and before its resend"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "and nothing was resent"
  # The control: no hold appears, and the resend lands.
  rm -f "$TEST_ROOT/merge-failed-once"
  CHECKPOINT_COMMENTS_LATER=""
  run_merge
  assert_eq "$MERGE_RC" 0 "the resend lands ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 2 "the refused call and its resend"
}

# ludics#1966: evidence the PR owes. The sequence of lukstafi/ocannl-staging#3038: a comparison owed
# at the merge ended with a finding after the confirm cleared the head, and the PR merged over it.
evidence_comment() { # <text> [<footer>]
  jq -cn --arg text "$1" --arg footer "${2:-}" '{html_url: "https://github.com/x/pull/7#evidence", body: ($text + "\n\nProse.\n\n" + $footer)}'
}
test_a_finding_after_the_confirm_holds_the_merge_until_it_is_answered() {
  checkpoint_reset
  local owes cleared finding answered
  owes=$(checkpoint_post at-open "$CHECKPOINT_HEAD" 'VERDICT: clean' | jq -c '.body |= sub("\n"; "\nship-pr-evidence: owes compare\n")')
  cleared=$(checkpoint_post confirm "$CHECKPOINT_HEAD" 'VERDICT: clean')
  finding=$(evidence_comment "ship-pr-evidence: finding compare head=$CHECKPOINT_HEAD run=rog:/runs/1")
  answered=$(evidence_comment "ship-pr-evidence: answered compare run=rog:/runs/1" '(Posted by the wave coordinator, Claude Opus 5.6)')
  CHECKPOINT_COMMENTS="[$owes,$cleared,$finding]"
  run_merge
  assert_eq "$MERGE_RC" 1 "a finding posted after the clearing confirm refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "\`compare\` ended with a finding nobody has answered: run rog:/runs/1" "naming the run"
  assert_contains "$MERGE_OUTPUT" "CONFIRM_REQUEST 7 $CHECKPOINT_HEAD" "and the way to an answer"
  assert_no_merge_call
  CHECKPOINT_COMMENTS="[$owes,$cleared]"
  run_merge
  assert_eq "$MERGE_RC" 1 "an owed comparison with no result refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "\`compare\` has no result for 1f230a8f" "naming it"
  assert_no_merge_call
  CHECKPOINT_COMMENTS="[$owes,$cleared,$finding,$answered]"
  run_merge
  assert_eq "$MERGE_RC" 0 "the answered finding merges ($MERGE_OUTPUT)"
}

test_an_unread_checkpoint_is_unknown_not_none() {
  reset
  CHECKPOINT_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 3 "a comments read that did not answer is exit 3 ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "not 'no checkpoint'" "and is not 'no checkpoint'"
  assert_no_merge_call
  run_merge --over-checkpoint 'merging over the hold on purpose'
  assert_eq "$MERGE_RC" 3 "the override does not go over an unread read ($MERGE_OUTPUT)"
  assert_no_merge_call
}

test_a_checkpoint_page_that_is_no_comment_list_is_unknown() {
  reset
  CHECKPOINT_COMMENTS='{"message":"Not Found"}'
  run_merge
  assert_eq "$MERGE_RC" 3 "a page that is not a list of comments is exit 3 too ($MERGE_OUTPUT)"
  assert_no_merge_call
}

test_over_checkpoint_posts_its_reason_before_the_merge_call() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$(checkpoint_post at-open aaaaaaaa11 'VERDICT: blocking (2 blocking, 0 suggestions)')]"
  run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 0 "an override merges over the hold ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "OVER-CHECKPOINT: merging $REPO#7 over its review checkpoint — the maintainer cleared it on the issue" \
    "announcing it"
  local post_at merge_at
  post_at=$(grep -n -x 'CALL over-checkpoint' "$CALLS_FILE" | cut -d: -f1 | tr '\n' ' ')
  merge_at=$(grep -n '^CALL pr merge' "$CALLS_FILE" | head -n 1 | cut -d: -f1)
  assert_eq "$([ "${post_at% }" -lt "$merge_at" ] && echo before || echo "not before")" before \
    "one post ($post_at), before the merge call ($merge_at)"
  assert_contains "$(cat "$TEST_ROOT/over-checkpoint")" "the maintainer cleared it on the issue" "the post carries the reason"
  assert_contains "$(cat "$TEST_ROOT/over-checkpoint")" "The hold it goes over: the newest at-open review is blocking" "and the hold"
  # With nothing to go over it posts nothing.
  CHECKPOINT_COMMENTS='[]'
  run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 0 "an override with no hold merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 0 "and posts nothing"
  run_merge --over-checkpoint 'x'
  assert_eq "$MERGE_RC" 2 "a one-word reason is a usage error ($MERGE_OUTPUT)"
}

# ludics#1412: head-bound measurement checkpoints use full 40-hex SHAs and the measurement footer.
measurement_checkpoint_post() { # <kind> <sha40> <verdict line> [<footer label>]
  jq -cn --arg kind "$1" --arg head "$2" --arg verdict "$3" --arg label "${4:-Claude Opus 5.5 review checkpoint}" '
    {html_url: ("https://github.com/x/pull/7#\($kind)-m-\($head[0:8])"),
     body: ("### Review checkpoint (\($kind), measurement): head \($head)\n\nEvidence checked.\n\n\($verdict)\n\n(Posted by the wave coordinator, \($label))")}'
}

test_a_blocking_measurement_checkpoint_refuses() {
  checkpoint_reset
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$CHECKPOINT_HEAD" 'VERDICT: blocking (1 blocking, 0 suggestions)')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "a blocking measurement at-open refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "at-open, measurement at $CHECKPOINT_HEAD" "naming the measurement at-open"
  assert_contains "$MERGE_OUTPUT" "CONFIRM_REQUEST 7 $CHECKPOINT_HEAD" "naming confirm"
  assert_no_merge_call
}

test_a_head_moved_past_clean_measurement_at_open_refuses() {
  checkpoint_reset
  local older="0123abcd00000000000000000000000000000000"
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$older" 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "head moved past a clean measurement at-open refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "measurement acceptance is head-bound" "naming head-bound hold"
  assert_contains "$MERGE_OUTPUT" "CONFIRM_REQUEST 7 $CHECKPOINT_HEAD" "naming confirm for new head"
  assert_no_merge_call
}

test_a_head_moved_past_clean_measurement_confirm_refuses() {
  checkpoint_reset
  local older="0123abcd00000000000000000000000000000000"
  local mid="deadbeef11111111111111111111111111111111"
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$older" 'VERDICT: clean'),$(measurement_checkpoint_post confirm "$mid" 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "head moved past a clean measurement confirm refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "head moved past the last clearing checkpoint" "naming moved head"
  assert_no_merge_call
}

test_a_measurement_confirm_with_same_sha8_prefix_refuses() {
  checkpoint_reset
  local same_prefix="${CHECKPOINT_HEAD:0:8}99999999999999999999999999999999"
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$same_prefix" 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "same sha8 prefix with different sha40 refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "$same_prefix" "naming the full reviewed SHA"
  assert_no_merge_call
}

test_an_ordinary_confirm_does_not_clear_measurement_checkpoint() {
  checkpoint_reset
  local older="0123abcd00000000000000000000000000000000"
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$older" 'VERDICT: clean'),$(checkpoint_post confirm "$CHECKPOINT_HEAD" 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 1 "an ordinary confirm cannot clear a measurement PR ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "does not carry measurement acceptance" "saying why"
  assert_no_merge_call
}

test_a_measurement_checkpoint_clears_exact_head_and_override_lands() {
  checkpoint_reset
  local older="0123abcd00000000000000000000000000000000"
  # Clean measurement at-open on exact head merges with no extra confirm.
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$CHECKPOINT_HEAD" 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "clean measurement at-open on exact head merges ($MERGE_OUTPUT)"
  # Clean measurement confirm on exact final head merges.
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$older" 'VERDICT: blocking (1 blocking, 0 suggestions)'),$(measurement_checkpoint_post confirm "$CHECKPOINT_HEAD" 'VERDICT: clean')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "clean measurement confirm on final head merges ($MERGE_OUTPUT)"
  # --over-checkpoint overrides a moved-head measurement hold and posts the reason before merge.
  CHECKPOINT_COMMENTS="[$(measurement_checkpoint_post at-open "$older" 'VERDICT: clean')]"
  run_merge --over-checkpoint 'coordinator accepted prior measurement head'
  assert_eq "$MERGE_RC" 0 "override merges over moved-head measurement hold ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 1 "posting override reason"
  assert_contains "$(cat "$TEST_ROOT/over-checkpoint")" "measurement acceptance is head-bound" "and recording the hold"
  # Compatibility: an ordinary label ending in "measurement" (e.g. "GPU measurement") merges cleanly.
  CHECKPOINT_COMMENTS="[$(checkpoint_post at-open aaaaaaaa11 'VERDICT: clean' 'GPU measurement review checkpoint')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "ordinary reviewer label ending in measurement merges as ordinary ($MERGE_OUTPUT)"
}

# ludics-lite#296. This repository merges with --merge, so every commit message lands on the
# default branch, where GitHub applies its closing keywords as it does a body's. PR #274's first
# commit quoted the #210 incident sentence as an illustration, in its BODY; the scan reads each
# message with the body's own filter and names the commit and the line, on both streams.
test_a_quoted_closing_sentence_in_a_commit_body_warns() {
  reset
  SERIES_JSON="[$(commit_row c0ffee0000000001 'ship-pr: a closing keyword binds to every #N

The #210 body said "Resolves #194 and #205 §1" and closed #205 with it.'),$(commit_row head-sha 'Review fixes round 1')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "a commit finding is not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING: $REPO#7's commit series closes issues" \
    "the series finding is announced"
  assert_contains "$MERGE_STDOUT" "commit c0ffee00: ONE sentence, 2 issues: #194 #205" \
    "naming the commit and every issue the sentence binds"
  assert_contains "$MERGE_STDOUT" 'The #210 body said "Resolves #194 and #205 §1" and closed #205 with it.' \
    "and the line itself"
  assert_contains "$MERGE_STDERR" "commit c0ffee00: ONE sentence, 2 issues" "on stderr as well"
  assert_contains "$MERGE_STDOUT" "reword the commit" "with the remedy a commit needs"
  assert_contains "$MERGE_STDOUT" "If the commit has already reached the default branch, reopen" \
    "and the reopen advice keyed to the default branch, not to this merge"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "and the merge still lands"
  # A message is plain text GitHub reads whole: an INDENTED or `>` quotation closes as surely as a
  # statement, so it is read and reported as closing, with the remedy (review round 1).
  reset
  SERIES_JSON="[$(commit_row head-sha 'Quote the incident

    Resolves #194 and #205 §1
> Fixes #206
')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "still not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING: $REPO#7's commit series closes issues" \
    "a quoted line in a message is a closing claim"
  assert_contains "$MERGE_STDOUT" "commit head-sha: a QUOTED, FENCED or INDENTED line, and it closes all the same, 2 issue(s): #194 #205" \
    "the indented copy, naming the commit and the issues"
  assert_contains "$MERGE_STDOUT" "and it closes all the same, 1 issue(s): #206" "and the > copy, even with one"
  assert_contains "$MERGE_STDOUT" "reword the commit" "with the remedy"
  assert_not_contains "$MERGE_STDOUT" "NOTICE" "never in the register that claims nothing"
}

# Review round 1. A body keyword binds only on its own merge into the default branch, so the body
# scan is silent on another base; a commit keyword binds whenever the commit REACHES the default
# branch, and a merge into a staging branch is the last cheap point to reword it -- so the series
# is scanned whatever the base.
test_the_series_is_scanned_whatever_the_base() {
  reset
  PR_BASE=release-1.2
  SERIES_JSON="[$(commit_row head-sha 'Resolves #41 and #42')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "commit head-sha: ONE sentence, 2 issues: #41 #42" \
    "a staging base does not make a commit keyword inert"
}

# Review round 3. The merge method is not read: telling a --squash that replaces the messages from
# one that lands them met gh's option table (`--merge --body --squash` is a body text), so every
# merge is scanned and a replacing --squash draws a warning -- the loud direction.
test_the_series_is_scanned_whatever_the_merge_method() {
  local form
  for form in "--merge --body --squash" "--squash --body=Squashed." "--rebase"; do
    reset
    SERIES_JSON="[$(commit_row head-sha 'Resolves #43 and #44')]"
    # shellcheck disable=SC2086 # the form is several words on purpose
    run_merge -- $form
    assert_eq "$MERGE_RC" 0 "the merge lands ($form: $MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "commit head-sha: ONE sentence, 2 issues: #43 #44" "scanned under $form"
  done
}

# Review round 2. `gh pr merge` can return having only ENABLED auto-merge, which
# --match-head-commit binds at enable time only: a push before it fires lands a series nothing read.
test_a_deferred_merge_says_the_series_is_unbound() {
  reset
  MERGE_STATE="merged=false state=OPEN"
  run_merge
  assert_eq "$MERGE_RC" 1 "a deferred merge is exit 1"
  assert_contains "$MERGE_OUTPUT" "read the series up to head-sha; a push before the auto-merge fires lands messages nothing here reads" \
    "the refusal says the series scan does not bind the landing head"
  reset
  MERGE_STATE="merged=false state=OPEN"
  SERIES_FAIL=1
  run_merge
  assert_contains "$MERGE_OUTPUT" "commit-series scan did NOT read the series" "and never claims a read that failed"
}

# The legitimate shape: a commit that really closes the PR's own issue is silent, as a body's lone
# `Closes #N` is -- and the series is read once, on two calls.
test_a_commit_closing_the_pr_own_issue_is_silent() {
  reset
  SERIES_JSON="[$(commit_row c0ffee0000000002 'merge: read the series

Closes #296'),$(commit_row head-sha 'Fixes #296 for good')]"
  run_merge
  assert_eq "$MERGE_RC" 0 "the merge lands ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "CLOSING-KEYWORD" "a lone closing keyword is what was meant"
  assert_not_contains "$MERGE_OUTPUT" "did NOT run" "and the scan did run"
  assert_eq "$(grep -c -x 'CALL commits-count' "$CALLS_FILE")" 1 "one count read per merge"
  assert_eq "$(grep -c -x 'CALL commits' "$CALLS_FILE")" 1 "one series read per merge"
}

# A message is restored byte for byte from the @tsv the read asks for: a backslash is not an
# escape, and a tab does not split the row.
test_a_commit_message_is_read_as_written() {
  reset
  SERIES_JSON="[$(commit_row head-sha "$(printf 'Paths like C:\\new\\table stay;\tCloses #11 and #12')")]"
  run_merge
  assert_contains "$MERGE_STDOUT" 'ONE sentence, 2 issues: #11 #12' "the finding is read off the message"
  assert_contains "$MERGE_STDOUT" 'C:\new\table stay;' "and a backslash in it is shown as written"
}

# Review rounds 4 and 5. The series is relative to the BASE, which --match-head-commit does not
# bind, so it is read before every attempt, as the body is -- and a retry whose findings repeat the
# last ones costs no line, while one whose series lost them withdraws them.
test_the_series_is_read_before_every_merge_attempt() {
  local form
  for form in MERGE_NOT_MERGEABLE MERGE_BASE_MODIFIED; do
    reset
    printf -v "$form" 1
    SERIES_JSON="[$(commit_row head-sha 'Resolves #45 and #46')]"
    run_merge
    assert_eq "$MERGE_RC" 0 "the retry lands ($form: $MERGE_OUTPUT)"
    assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 2 "two attempts were made ($form)"
    assert_eq "$(grep -c -x 'CALL commits' "$CALLS_FILE")" 2 "one series read per attempt ($form)"
    assert_eq "$(grep -c 'ONE sentence, 2 issues: #45 #46' "$OUT_FILE")" 1 \
      "and an unchanged finding is printed once ($form)"
  done
  # A base moved between attempts changes the series without moving the head: new findings are
  # printed, and findings the series lost are withdrawn.
  reset
  MERGE_BASE_MODIFIED=1
  SERIES_JSON="[$(commit_row head-sha 'Nothing to close')]"
  SERIES_JSON_LATER="[$(commit_row base-commit 'Resolves #47 and #48'),$(commit_row head-sha 'Nothing to close')]"
  run_merge
  assert_contains "$MERGE_STDOUT" "commit base-com: ONE sentence, 2 issues: #47 #48" \
    "a commit the base move brought into the series is read before the retry"
  reset
  MERGE_BASE_MODIFIED=1
  SERIES_JSON="[$(commit_row base-commit 'Resolves #47 and #48'),$(commit_row head-sha 'Nothing to close')]"
  SERIES_JSON_LATER="[$(commit_row head-sha 'Nothing to close')]"
  run_merge
  assert_contains "$MERGE_STDOUT" "CLOSING-KEYWORD WARNING WITHDRAWN: $REPO#7's commit series, read again for this attempt" \
    "and a finding the series lost is withdrawn"
}

# The series is read AFTER the gate, for the head the merge is bound to: a PR whose head is no longer
# the gated one is a series that will not land, and the merge's head binding refuses it anyway, so
# the scan says it did not run rather than reading it (review round 2 moved the read here).
test_the_series_is_read_for_the_gated_head() {
  reset
  SERIES_JSON="[$(commit_row head-sha 'Nothing'),$(commit_row pushed-sha 'Resolves #31 and #32')]"
  run_merge
  assert_contains "$MERGE_OUTPUT" "head is now pushed-s, not head-sha, the head the build signal was read for" \
    "a series past the gated head is not scanned"
  assert_contains "$MERGE_OUTPUT" "scan did NOT run" "and says so"
  assert_not_contains "$MERGE_OUTPUT" "#31" "without reporting a series that will not land"
  assert_eq "$(grep -c -x 'CALL commits' "$CALLS_FILE")" 0 "nor reading its rows"
  # The read follows the gate: its count read comes after warn_base_drift, the gate's last word.
  reset
  run_merge
  local order
  order=$(grep -n 'warn_base_drift\|commits-count' "$CALLS_FILE" | cut -d: -f2 | tr '\n' ',')
  assert_eq "$order" "CALL warn_base_drift,CALL commits-count," "the series is read after the gate"
}

# The series is read WHOLE or not at all, and a scan that did not run says so rather than going
# quiet -- without refusing the merge, which a warning never does.
test_an_unread_or_partial_series_says_the_scan_did_not_run() {
  reset
  SERIES_COUNT=251
  run_merge
  assert_eq "$MERGE_RC" 0 "a capped series is not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "has 251 commits and the commits endpoint serves at most 250" \
    "past the endpoint's cap the scan refuses"
  assert_eq "$(grep -c -x 'CALL commits' "$CALLS_FILE")" 0 "without reading a part as the whole"
  reset
  SERIES_COUNT=3
  run_merge
  assert_eq "$MERGE_RC" 0 "a short read is not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "answered 1 row(s) ending at head-sha, while the PR states 3" \
    "a row count below the stated count is not the series"
  assert_contains "$MERGE_OUTPUT" "closing-keyword scan did NOT run" "and says the scan did not run"
  reset
  SERIES_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 0 "an unread series is not a gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "could not read $REPO#7's commits" "an unread series is named"
  assert_contains "$MERGE_OUTPUT" "scan did NOT run" "and is not a clean one"
}

# --- the merge command's own refusals, pinned from its fix history (ludics-lite#403) ---------------
# Each of these is a path a review round wrote into cmd_merge and no case above walked. They are
# pinned before the port so that the Python carries every one of them (the issue's "history first").

# A reason, not a token: "--override yes" would make the gate a formality one keystroke wide, so a
# one-word override is a usage error, in either spelling, and nothing is read or merged.
test_an_override_is_a_reason_in_words() {
  reset
  CHECK_ROWS="$(row red ubuntu failure)"
  run_merge --override yes
  assert_eq "$MERGE_RC" 2 "a one-word override is a usage error ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "--override takes a REASON in words, not 'yes'" "and says what it wants"
  assert_no_merge_call
  run_merge --override=yes
  assert_eq "$MERGE_RC" 2 "the = form is held to the same rule"
  run_merge "--override=$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 0 "the = form carries a reason in words ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "OVERRIDE: merging example/repo#7 over a RED build signal — $OVERRIDE_WHY" \
    "and announces it"
  # With no reason at all the shell's own parameter check refuses it (bash's `${2:?}`, status 1):
  # pinned as a refusal that names the missing reason, not by the status bash happens to use.
  run_merge --override
  [ "$MERGE_RC" -ne 0 ] || bail "an override with no reason at all must refuse ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "--override needs a reason" "naming what is missing"
  assert_no_merge_call
}

# The gate's flags are the script's, and `gh pr merge`'s go after `--`.
test_an_unknown_merge_option_is_a_usage_error() {
  reset
  run_merge --squash
  assert_eq "$MERGE_RC" 2 "a gh flag before -- is not the script's ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "merge: unknown option '--squash'" "it names the option"
  assert_contains "$MERGE_OUTPUT" "go after --" "and where it belongs"
  assert_no_merge_call
}

# No verdict is not "nothing is red" (ahrefs/ocannl#745): without --allow-no-verdict a head with a
# check still running refuses with exit 4 and names both ways forward.
test_no_verdict_refuses_without_the_flag() {
  reset
  CHECK_ROWS="$(row pending macos pending)"
  run_merge
  assert_eq "$MERGE_RC" 4 "a running check is no verdict ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "no verdict after 0 min" "the refusal says how long it waited"
  assert_contains "$MERGE_OUTPUT" "re-run with --allow-no-verdict to merge unread" "and names the flag"
  assert_no_merge_call
  run_merge --allow-no-verdict
  assert_eq "$MERGE_RC" 0 "the flag merges it unread ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "ALLOW-NO-VERDICT: merging example/repo#7 with NO build verdict on the head commit" \
    "and says so on stdout"
  assert_contains "$MERGE_STDERR" "nothing has failed, nothing has passed either" "and on stderr"
  # ...but only for a merge it makes: a close-out's refusal of the same head announces nothing.
  run_merge --allow-no-verdict --require-green
  assert_eq "$MERGE_RC" 4 "a close-out merge needs a verdict it READ ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "ALLOW-NO-VERDICT: merging" "nothing is announced as merged unread"
  assert_no_merge_call
}

# ludics-lite#728 (and #560): a build job that never gets a runner held `merge --wait` for its whole
# window (120 min, four times in one OCANNL wave). A job queued while a newer run of its workflow got
# a runner for the same labels is NEVER STARTED: without --wait the refusal is 6 at once, naming the
# commands and writing nothing; under --wait the merge recovers ONCE -- cancel, then rerun the
# failed jobs -- and when the rerun's job never starts either, the wait ends early with 6.
test_a_never_started_job_ends_the_wait_early_with_its_commands() {
  local start
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=never-started
  run_merge
  assert_eq "$MERGE_RC" 6 "a never-started job is its own refusal ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "NEVER STARTED  build — run 100, attempt 1: queued" "the job is named"
  assert_contains "$MERGE_OUTPUT" "while run 130 of the same workflow got a runner for them" "with the run that got one"
  assert_contains "$MERGE_OUTPUT" "pr-review.sh rerun '$REPO#7' cancel 100, then once it completes pr-review.sh rerun '$REPO#7' 100" \
    "and the commands that recover it, the cancel through the budgeted verb (#1484)"
  assert_not_contains "$(grep 'NEVER STARTED' <<<"$MERGE_OUTPUT")" "gh run" "the report line names no raw gh"
  assert_not_contains "$(sed -n '/NOT merging/,$p' <<<"$MERGE_OUTPUT")" "gh run" "nor does the refusal"
  assert_contains "$MERGE_OUTPUT" "merge reruns a run only under --wait" "saying why nothing was rerun"
  assert_not_contains "$MERGE_CALLS" "CALL run " "a merge that does not wait writes nothing"
  assert_no_merge_call
  start=$SECONDS
  run_merge --wait=600
  assert_eq "$MERGE_RC" 6 "the rerun's job never started either ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run cancel 100 --repo example/repo$' <<<"$MERGE_CALLS")" 1 "one cancel"
  assert_eq "$(grep -c '^CALL run rerun 100 --failed --repo example/repo$' <<<"$MERGE_CALLS")" 1 "then one rerun"
  assert_contains "$MERGE_OUTPUT" "run 100 got no runner again on its rerun (attempt 2)" "the second occurrence ends it"
  # The rerun's job never started either, so run 100 is in flight again: the cancel comes first
  # (the at-open review of #1501), the whole run only as the fallback.
  assert_contains "$MERGE_OUTPUT" "By hand: pr-review.sh rerun '$REPO#7' cancel 100, then once it completes pr-review.sh rerun '$REPO#7' 100; or, where that rerun gets no further, the whole run: pr-review.sh rerun '$REPO#7' 100 --all;" \
    "naming the cancel, the rerun, and the full rerun as the fallback, through the budgeted verb (#1484)"
  assert_not_contains "$(sed -n '/NOT merging/,$p' <<<"$MERGE_OUTPUT")" "gh run" "the 6 names no raw gh"
  # A cancel GitHub refuses: the warn line names the call sent, the refusal only the action and
  # the verb's commands.
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=never-started
  RUNNER_WRITE_FAILS=cancel
  run_merge --wait=600
  assert_eq "$MERGE_RC" 6 "a refused cancel ends the wait ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "recovering once: gh run cancel 100 --repo $REPO" "the warn line names the call sent"
  assert_contains "$MERGE_OUTPUT" "the recovery's cancel of run 100 failed (HTTP 403" "the refusal names the action"
  assert_contains "$MERGE_OUTPUT" "By hand: pr-review.sh rerun '$REPO#7' cancel 100; pr-review.sh rerun '$REPO#7' 100;" \
    "and the verb's commands"
  assert_not_contains "$(sed -n '/NOT merging/,$p' <<<"$MERGE_OUTPUT")" "gh run" "and no raw gh"
  [ $((SECONDS - start)) -lt 120 ] || bail "the wait should end early, not at its 600 s ceiling ($((SECONDS - start)) s)"
  assert_no_merge_call
}

# The rerun that works: a job no runner took (NO RUNNER) is rerun once, the wait goes on to the
# rerun's verdict, and the merge lands. --allow-no-verdict still merges a 6 unread, as it merges a 4.
test_a_job_no_runner_took_is_rerun_once_and_merges() {
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=no-runner
  RUNNER_RECOVERS=1
  run_merge --wait=600
  assert_eq "$MERGE_RC" 0 "the rerun's green merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run rerun 100 --failed --repo example/repo$' <<<"$MERGE_CALLS")" 1 "after one rerun"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "a completed run needs no cancel"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
  reset
  RUNNER_CASE=no-runner
  run_merge --allow-no-verdict
  assert_eq "$MERGE_RC" 0 "the operator's merge-unread flag still merges it ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "ALLOW-NO-VERDICT:" "announced as unread"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and nothing was rerun without a wait"
}

# #928: a head run cancelled with no red held `merge --wait` to its ceiling, printing "re-run the
# workflow" while nothing did (11 minutes on ludics#881, until a person did). Here its job was
# cancelled by its own timeout-minutes cap, steps run on a named runner (ludics run 41831895619's
# shape): under --wait it is rerun once by itself and the rerun's green merges; a rerun cancelled
# again ends the wait early with 7 and the rerun commands. Without --wait it stays the 4 it was.
test_a_cancelled_head_run_is_rerun_once() {
  local start
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=capped
  RUNNER_RECOVERS=1
  run_merge --wait=600
  assert_eq "$MERGE_RC" 0 "the rerun's green merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run rerun 100 --failed --repo example/repo$' <<<"$MERGE_CALLS")" 1 "after one rerun"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "a completed run needs no cancel"
  assert_contains "$MERGE_OUTPUT" "run 100: it was cancelled before its jobs were judged; recovering once" "the rerun is said"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=capped
  start=$SECONDS
  run_merge --wait=600
  assert_eq "$MERGE_RC" 7 "a second cancellation is its own exit ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run rerun 100 --failed --repo example/repo$' <<<"$MERGE_CALLS")" 1 "one rerun, never two"
  assert_contains "$MERGE_OUTPUT" "run 100 was cancelled again on its rerun (attempt 2)" "the second cancellation ends it"
  assert_not_contains "$(sed -n '/NOT merging/,$p' <<<"$MERGE_OUTPUT")" "gh run" "the 7 names no raw gh (#1484)"
  assert_contains "$MERGE_OUTPUT" "By hand: pr-review.sh rerun '$REPO#7' 100; or, where that rerun gets no further, the whole run: pr-review.sh rerun '$REPO#7' 100 --all" \
    "naming the rerun commands"
  [ $((SECONDS - start)) -lt 120 ] || bail "the wait should end early, not at its 600 s ceiling ($((SECONDS - start)) s)"
  assert_no_merge_call
  reset
  RUNNER_CASE=capped
  run_merge
  assert_eq "$MERGE_RC" 4 "without --wait a cancelled run is no verdict, as before ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and a merge that does not wait writes nothing"
  assert_no_merge_call
}

# #1036: an evidence dispatch (windows-git-bash.yml on #1028) cancelled at its job's cap got a
# 90-minute rerun from #928's recovery, and --override could not waive it, cancelled not being red.
# A dispatched run is never rerun: the wait ends at once with 7, naming a re-push and --override.
# --override then waives the cancel it read at the gate's first read, and the merge lands.
test_a_cancelled_dispatch_run_is_not_rerun_and_override_waives_it() {
  local start
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=capped
  RUNNER_EVENT=workflow_dispatch
  start=$SECONDS
  run_merge --wait=600
  assert_eq "$MERGE_RC" 7 "a cancelled dispatch is no verdict, and not rerun ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "nothing is rerun"
  assert_contains "$MERGE_OUTPUT" "was started by workflow_dispatch" "the line names the dispatch"
  assert_contains "$MERGE_OUTPUT" "re-push the head" "and a re-push as a way past it"
  assert_contains "$MERGE_OUTPUT" "merge again with --override" "and the override as the other"
  [ $((SECONDS - start)) -lt 120 ] || bail "the wait should end at once, not at its 600 s ceiling ($((SECONDS - start)) s)"
  assert_no_merge_call
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=capped
  RUNNER_EVENT=workflow_dispatch
  run_merge --wait=600 --override 'the Windows dispatch is evidence only, cancelled at its cap as nightly'
  assert_eq "$MERGE_RC" 0 "the override waives the cancel it read ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and nothing is rerun"
  assert_contains "$MERGE_OUTPUT" "CANCELLED, WAIVED" "the verdict says what was waived"
  assert_contains "$MERGE_OUTPUT" "WAIVED: cancelled when --override was given" "each cancel marked"
  assert_contains "$MERGE_OUTPUT" "OVERRIDE: merging $REPO#7 over a RED or CANCELLED build signal" \
    "the override is announced"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
}

# ludics#958: a run cancelled only in an advisory job -- the macOS legs of this repository's
# non-advisory `skill scripts` workflow, cancelled at their cap -- held the gate as a stopped run,
# and since #928 `merge --wait` reran it and refused 7 on its second cap-cancel. Every other job
# passed: it holds neither the gate nor the wait, and nothing is rerun.
test_a_run_cancelled_only_in_advisory_jobs_merges_unrerun() {
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=advisory-capped
  run_merge --wait=600
  assert_eq "$MERGE_RC" 0 "the run's advisory-only cancel holds nothing ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and nothing was rerun"
  assert_contains "$MERGE_OUTPUT" "1 of them cancelled only in advisory jobs" "the release is said"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
  reset
  RUNNER_CASE=advisory-capped
  run_merge
  assert_eq "$MERGE_RC" 0 "nor does a merge that does not wait hold on it ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and it writes nothing"
}

# #873: a merged PR's runs went on holding runners while the base's own run queued. Once merged at
# the gated head, merge cancels the runs the gate's last round RELEASED for this PR -- a
# pull_request run left going only on an advisory job, whose pull_requests named this PR alone --
# and nothing else: a push run, a schedule run and a run of another head beside it are left alone.
# The reviewer's three controls each send no cancel: a run a sibling PR shared at the gate, a run
# created after the gate read, and a run the gate held (a required job running, merged over with
# --allow-no-verdict) whose required job is green by the cleanup.
moot_run() { # <id> <workflow id> <event> <head sha> [pull_requests JSON]
  local prs='[{"number":7}]'
  [ $# -lt 5 ] || prs=$5
  jq -cn --argjson id "$1" --argjson wf "$2" --arg ev "$3" --arg sha "$4" --argjson prs "$prs" \
    '{id: $id, workflow_id: $wf, event: $ev, name: ("ci-" + $ev), status: "in_progress", conclusion: null,
      head_sha: $sha, head_branch: "claude/topic", head_repository: {full_name: "example/repo"}, run_attempt: 1,
      pull_requests: (if $ev == "pull_request" then $prs else [] end),
      created_at: "2026-09-01T00:00:00Z", check_suite_id: $wf}'
}
test_a_merge_cancels_the_runs_its_gate_released_alone() {
  local built advisory required
  built='{"name":"build","conclusion":"success","created_at":"2026-09-01T00:00:00Z","completed_at":"2026-09-01T00:05:00Z"}'
  advisory='{"name":"claude","conclusion":null,"created_at":"2026-09-01T00:00:00Z"}'
  required='{"name":"build","conclusion":null,"created_at":"2026-09-01T00:00:00Z"}'
  reset
  HEAD_RUNS=$(head_runs "$(moot_run 100 1 pull_request head-sha)" "$(moot_run 101 2 push head-sha)" \
    "$(moot_run 102 3 schedule head-sha)" "$(moot_run 103 4 pull_request other-sha)")
  RUN_JOBS='{"jobs":['"$built,$advisory"']}'
  run_merge
  assert_eq "$MERGE_RC" 0 "the runs in flight only on an advisory job hold nothing ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
  assert_eq "$(grep -c '^CALL run cancel' <<<"$MERGE_CALLS")" 1 "one cancel ($MERGE_CALLS)"
  assert_eq "$(grep -A1 '^CALL pr merge' <<<"$MERGE_CALLS" | grep -c '^CALL run cancel 100 --repo example/repo$')" 1 \
    "the head's pull_request run is cancelled, after the merge call ($MERGE_CALLS)"
  assert_contains "$MERGE_STDOUT" "after the merge, $REPO#7: run 100 of the merged head head-sha, attempt 1, in flight only in advisory jobs, cancelled — gh run cancel 100 --repo $REPO" \
    "and the cancel is said"
  reset
  HEAD_RUNS=$(head_runs "$(moot_run 100 1 pull_request head-sha '[{"number":7},{"number":8}]')" \
    "$(moot_run 106 2 pull_request head-sha '[{"number":8}]')")
  RUN_JOBS='{"jobs":['"$built,$advisory"']}'
  HEAD_RUNS_AFTER_MERGE=$(head_runs "$(moot_run 100 1 pull_request head-sha '[]')" "$(moot_run 106 2 pull_request head-sha '[]')")
  run_merge
  assert_eq "$MERGE_RC" 0 "a run a sibling PR shares holds nothing either ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "but no run another PR was named for is cancelled, both merged"
  reset
  HEAD_RUNS=$(head_runs "$(jq -c '.status = "completed" | .conclusion = "success"' <<<"$(moot_run 100 1 pull_request head-sha)")")
  HEAD_RUNS_AFTER_MERGE=$(head_runs "$(moot_run 104 5 pull_request head-sha)")
  RUN_JOBS_AFTER_MERGE='{"jobs":['"$built,$advisory"']}'
  run_merge
  assert_eq "$MERGE_RC" 0 "a green head merges ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "and a run created after the gate's read is never cancelled"
  reset
  HEAD_RUNS=$(head_runs "$(moot_run 100 1 pull_request head-sha)")
  RUN_JOBS='{"jobs":['"$required,$advisory"']}'
  RUN_JOBS_AFTER_MERGE='{"jobs":['"$built,$advisory"']}'
  run_merge --allow-no-verdict
  assert_eq "$MERGE_RC" 0 "a merge over the unread signal lands ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "and the run the gate held is not cancelled, green as its job now is"
  assert_not_contains "$MERGE_STDOUT" "after the merge" "nor read again"
  reset
  retune API_ATTEMPTS=3
  HEAD_RUNS=$(head_runs "$(moot_run 100 1 pull_request head-sha)" "$(moot_run 100 1 pull_request head-sha)")
  RUN_JOBS='{"jobs":['"$built,$advisory"']}'
  RUNNER_WRITE_GATEWAY=100
  run_merge
  assert_eq "$MERGE_RC" 0 "a run the read listed twice merges as once ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run cancel 100 ' <<<"$MERGE_CALLS")" 1 "and gets one cancel, a 502 on it no second ($MERGE_CALLS)"
  assert_contains "$MERGE_STDERR" "was refused at the gateway" "the refusal is said"
  reset
  HEAD_RUNS=$(head_runs "$(moot_run 100 1 pull_request head-sha)" "$(jq -c '.run_attempt = 2' <<<"$(moot_run 100 1 pull_request head-sha)")")
  RUN_JOBS='{"jobs":['"$built,$advisory"']}'
  run_merge
  assert_eq "$MERGE_RC" 0 "a run whose rows disagree merges ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "but is never cancelled: its rows disagree on the attempt"
  reset
  HEAD_RUNS=$(head_runs "$(moot_run 100 1 pull_request head-sha)" "$(moot_run 100 1 pull_request head-sha)")
  RUN_JOBS='{"jobs":['"$required,$advisory"']}'
  RUN_JOBS_LATER='{"jobs":['"$built,$advisory"']}'
  run_merge --allow-no-verdict
  assert_eq "$MERGE_RC" 0 "a run listed twice that the round holds merges over the unread signal ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total gate-jobs)" 1 "after ONE gate jobs read of it: one judgment per run id a round"
  assert_not_contains "$MERGE_CALLS" "CALL run cancel" "and the run the round held is never cancelled"
}

# #1065: a flaky red job used to sit until someone hand-rolled a `gh run view` poll for the run to
# finish and reran it. `merge --wait --rerun-failed-once` settles the red, reruns its failed jobs
# once and merges a green rerun; a second red is the ordinary 1, naming both attempts. Without the
# flag a red refuses as before, and a red the advisory list explains is no red to rerun.
test_a_settled_red_is_rerun_once_with_rerun_failed_once() {
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=red
  RUNNER_RECOVERS=1
  run_merge --wait=600 --rerun-failed-once
  assert_eq "$MERGE_RC" 0 "the rerun's green merges ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run rerun 100 --failed --repo example/repo$' <<<"$MERGE_CALLS")" 1 "after one rerun"
  assert_contains "$MERGE_OUTPUT" "RERUN: $REPO#7: run 100 (ci) concluded failure at attempt 1" "the rerun is recorded"
  assert_contains "$MERGE_CALLS" "--match-head-commit head-sha " "bound to the gated head"
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=red
  run_merge --wait=600 --rerun-failed-once
  assert_eq "$MERGE_RC" 1 "a second red is the ordinary red ($MERGE_OUTPUT)"
  assert_eq "$(grep -c '^CALL run rerun 100 --failed --repo example/repo$' <<<"$MERGE_CALLS")" 1 "one rerun, never two"
  assert_contains "$MERGE_OUTPUT" "run 100 (ci) concluded failure at attempt 1, and failure at attempt 2, its one rerun" \
    "the refusal names both attempts"
  assert_no_merge_call
  reset
  RUNNER_CASE=red
  RUNNER_RECOVERS=1
  run_merge --wait=600
  assert_eq "$MERGE_RC" 1 "without the flag a red refuses as before ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and nothing is rerun"
  assert_no_merge_call
  reset
  retune CHECKS_INTERVAL=1
  RUNNER_CASE=advisory-red
  run_merge --wait=600 --rerun-failed-once
  assert_eq "$MERGE_RC" 0 "a red only an advisory job explains is no red ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_CALLS" "CALL run " "and is not rerun"
}

# A gate that could not read the checks is UNKNOWN, and no flag merges past it.
test_an_unread_build_signal_never_merges() {
  reset
  CHECKS_FAIL=1
  run_merge --allow-no-verdict --override "$OVERRIDE_WHY"
  assert_eq "$MERGE_RC" 3 "an unread signal is exit 3 ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the build signal could not be READ" "and is not 'nothing is red'"
  assert_no_merge_call
}

# "Not mergeable" is GitHub's stale pre-recompute answer as often as it is a conflict, so the
# mergeable field decides (ocannl-staging#373): false is a real conflict, exit 1; an unread field
# is unknown, exit 3; and a merge that keeps failing so after three attempts is base drift.
test_not_mergeable_is_decided_by_the_mergeable_field() {
  reset
  MERGE_REFUSAL="X Pull request $REPO#7 is not mergeable: the merge commit cannot be cleanly created."
  MERGEABLE=false
  run_merge
  assert_eq "$MERGE_RC" 1 "mergeable=false after the recompute is a real conflict ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "really does not merge cleanly (mergeable=false after the recompute)" \
    "and says so"
  assert_eq "$(grep -c 'pr merge' <<<"$MERGE_CALLS")" 1 "with no retry"
  reset
  MERGE_REFUSAL="X Pull request $REPO#7 is not mergeable: the merge commit cannot be cleanly created."
  MERGEABLE=FAIL
  run_merge
  assert_eq "$MERGE_RC" 3 "an unread mergeable field is unknown ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "its mergeable field is unknown" "and is named as such"
  reset
  MERGE_REFUSAL="X Pull request $REPO#7 is not mergeable: the merge commit cannot be cleanly created."
  run_merge
  assert_eq "$MERGE_RC" 1 "a merge that keeps failing as not mergeable stops ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "keeps failing as not mergeable after 3 attempts" "naming the count"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 3 "after three calls"
}

test_gh_preflight_policy_and_behind_answers_reread_mergeability() {
  local line
  for line in "X Pull request $REPO#7 is not mergeable: the base branch policy prohibits the merge." \
    "X Pull request $REPO#7 is not mergeable: the head branch is not up to date with the base branch."; do
    reset
    MERGE_REFUSAL=$line
    run_merge
    assert_eq "$MERGE_RC" 1 "repeated preflight refusals stop ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "keeps failing as not mergeable after 3 attempts" "the retry bound ($line)"
    assert_eq "$(merge_calls)" 3 "mergeable=true permits two retries ($line)"
  done
}

test_conflict_answer_with_extra_words_is_ambiguous() {
  assert_ambiguous_merge_answer 'GraphQL: Pull Request has merge conflicts (mergePullRequest), not mergeable elsewhere'
}

test_gh_preflight_conflict_line_with_a_suffix_is_ambiguous() {
  assert_ambiguous_merge_answer "X Pull request $REPO#7 is not mergeable: the merge commit cannot be cleanly created. Extra detail."
}

test_gh_preflight_policy_line_with_another_pr_is_ambiguous() {
  assert_ambiguous_merge_answer "X Pull request $REPO#8 is not mergeable: the base branch policy prohibits the merge."
}

test_gh_preflight_behind_line_with_a_prefix_is_ambiguous() {
  assert_ambiguous_merge_answer "GraphQL: X Pull request $REPO#7 is not mergeable: the head branch is not up to date with the base branch."
}

# ludics#1244. GitHub's GraphQL answer to merging a conflicting PR (ocannl-staging#2155) said no
# merge happened, yet read as an ambiguous write. That exact line takes the mergeable-field re-read
# above; any other line, a near miss of it included, is still ambiguous.
test_graphqls_merge_conflicts_answer_is_a_conflict() {
  local other
  reset
  MERGE_REFUSAL='GraphQL: Pull Request has merge conflicts (mergePullRequest)'
  MERGEABLE=false
  run_merge
  assert_eq "$MERGE_RC" 1 "the conflict answer is a conflict, not an ambiguous write ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "really does not merge cleanly (mergeable=false after the recompute)" \
    "decided by the mergeable field"
  assert_contains "$MERGE_OUTPUT" "merge or rebase the base branch in" "with the bring-the-base-in step"
  assert_not_contains "$MERGE_OUTPUT" "AMBIGUOUSLY" "never as a write that may have landed"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "with no retry"
  for other in 'GraphQL: Something went wrong while executing your query. (mergePullRequest)' \
    'gh: Pull Request has merge conflicts' \
    'GraphQL: Pull Request has merge conflicts (mergePullRequest), and more'; do
    reset
    MERGE_REFUSAL=$other
    unmerged_on_a_test_clock
    MERGEABLE=false
    run_merge
    assert_eq "$MERGE_RC" 3 "an answer outside the closed form stays ambiguous ($other: $MERGE_OUTPUT)"
    assert_contains "$MERGE_OUTPUT" "gh pr merge failed AMBIGUOUSLY" "as a write that may have landed ($other)"
  done
}

# ludics#823. `gh pr merge` on a PR it finds already merged makes no merge request (the fixture
# gh's stated assumption above), so --match-head-commit binds nothing and merged=true alone does
# not say the gated head landed. confirm() reads the head the PR merged at: another head than the
# gated one is exit 1, "MERGED at an UNJUDGED head", on both routes that reach the call with the
# PR merged -- a first call, and the retry after a "not mergeable" on a PR merged meanwhile (a
# merged PR's mergeability reads true, #818).
merged_at_an_unjudged_head() { # <first-call|retry>
  reset
  ALREADY_MERGED=1
  [ "$1" = first-call ] || MERGE_NOT_MERGEABLE=1
  MERGED_HEAD=landed-sha
  run_merge
  assert_eq "$MERGE_RC" 1 "merged at another head is not this merge ($1: $MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "example/repo#7 is MERGED at an UNJUDGED head landed-s (the gate judged head-sha)" \
    "naming both heads ($1)"
  assert_contains "$MERGE_STDERR" "do NOT re-merge" "and that it has landed ($1)"
  assert_contains "$MERGE_CALLS" "CALL no merge request: already merged" "the call made no merge request ($1)"
}
test_a_pr_merged_elsewhere_at_an_unjudged_head_is_not_this_merge() {
  merged_at_an_unjudged_head first-call
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "on the first call"
}
test_a_retry_onto_a_pr_merged_meanwhile_at_an_unjudged_head_is_not_this_merge() {
  merged_at_an_unjudged_head retry
  assert_contains "$MERGE_STDERR" "'not mergeable' was the stale pre-recompute verdict" "through the #820 retry"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 2 "on the second call"
}

# The benign race: a PR merged elsewhere AT the judged head is `merged`, exit 0, on both routes.
test_a_pr_merged_elsewhere_at_the_judged_head_is_merged() {
  local route
  for route in first-call retry; do
    reset
    ALREADY_MERGED=1
    [ "$route" = first-call ] || MERGE_NOT_MERGEABLE=1
    run_merge
    assert_eq "$MERGE_RC" 0 "merged at the judged head is merged ($route: $MERGE_OUTPUT)"
    assert_eq "$(tail -n 1 "$OUT_FILE")" "example/repo#7 merged=true state=MERGED" "the state line, as before ($route)"
  done
}

# A merged state whose head did not read is never `merged`: whether it is the judged head is unknown.
test_a_merged_head_that_did_not_read_is_unknown() {
  reset
  MERGED_HEAD=-
  run_merge
  assert_eq "$MERGE_RC" 3 "a merged head that did not read is unknown ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "the head it was merged at could not be read" "and says so"
}

# ludics-lite#729. A conflict ends no wait in a merge: on ocannl-staging#1259 `merge --wait` found
# one only at the merge call, after 120 minutes on CI. A --wait reads the PR's mergeability FIRST
# and refuses a conflict before the gate reads anything. The base leg of each case is realistic:
# the check still running and the merge call refused as GitHub refuses a conflicting PR.
test_a_conflicting_pr_is_refused_before_the_wait() {
  local answer mergeable state
  for answer in $'false\tdirty' $'false\tblocked' $'true\tdirty'; do
    mergeable=${answer%%$'\t'*}
    state=${answer#*$'\t'}
    reset
    retune CHECKS_INTERVAL=1
    CHECK_ROWS="$(row pending ci pending)"
    CHECK_ROWS_LATER="$(row green ci success)"
    MERGE_REFUSAL="X Pull request $REPO#7 is not mergeable: the merge commit cannot be cleanly created."
    MERGEABLE=false
    MERGEABILITY=$answer
    run_merge --wait=30
    assert_eq "$MERGE_RC" 1 "a conflict ($mergeable $state) is refused ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "REFUSING to merge example/repo#7 before the wait: it CONFLICTS with its base" \
      "before the wait, saying why"
    assert_contains "$MERGE_STDERR" "(mergeable=$mergeable, mergeable_state=$state)" "naming what GitHub answered"
    assert_contains "$MERGE_STDERR" "Merge or rebase origin/main in" "with the rebase hint"
    assert_eq "$(fixture_call_total checks)" 0 "the gate read nothing"
    assert_no_merge_call
  done
  # Without --wait nothing is read early: the gate is one read and the call's refusal answers it.
  reset
  MERGE_REFUSAL="X Pull request $REPO#7 is not mergeable: the merge commit cannot be cleanly created."
  MERGEABLE=false
  MERGEABILITY=$'false\tdirty'
  run_merge
  assert_eq "$(fixture_call_total mergeability)" 0 "a merge with no wait has no preflight ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "really does not merge cleanly" "the merge call's refusal still decides"
  # A clean answer is silent, and the wait goes on to the merge.
  reset
  run_merge --wait=30
  assert_eq "$MERGE_RC" 0 "a clean PR merges ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total mergeability)" 1 "after one preflight read"
  assert_not_contains "$MERGE_OUTPUT" "mergeab" "which says nothing"
}

# --- what no wait resolves (ludics#1110, #1107, #1097) ---------------------------------------------
# One head run as the runs feed serves it.
head_run() { # <id> <status> <conclusion|null> <created_at> [check suite]
  jq -cn --argjson id "$1" --arg s "$2" --arg c "$3" --arg at "$4" --argjson suite "${5:-1}" \
    '{id: $id, workflow_id: 1, event: "pull_request", name: "ci", status: $s,
      conclusion: (if $c == "null" then null else $c end), created_at: $at, check_suite_id: $suite}'
}
head_runs() { printf '%s\n' "$@" | jq -cs '{workflow_runs: .}'; }
# awk, not `paste -sd+ | bc`: Git for Windows ships no bc, and the sum read empty there (ludics#515).
slept() { awk '{ s += $1 } END { print s + 0 }' "$TEST_ROOT/sleeps"; }

# ludics#1110: GitHub creates no pull_request run for a head that conflicts with its base, so
# lukstafi/ocannl-staging#1955 waited over two hours on runs with no jobs. Once a wait has had
# nothing to wait for through the grace, the gate reads the PR's mergeable_state: dirty ends the
# wait as a conflict, which no --allow-no-verdict goes over; unknown, clean and an unread answer
# keep the wait. On the test clock, so the grace and the pauses are logged rather than waited.
test_a_jobless_wait_ends_on_a_conflict_and_only_on_one() {
  local state
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  sleep() {
    printf '%s\n' "$1" >>"$TEST_ROOT/sleeps"
    printf '%s\n' "$(($(cat "$SHIP_PR_TEST_CLOCK") + $1))" >"$SHIP_PR_TEST_CLOCK"
  }
  jobless() {
    reset
    : >"$TEST_ROOT/sleeps"
    NO_CHECKS=1
    HEAD_RUNS=$(head_runs "$(head_run 100 queued null 2026-09-01T00:00:00Z)")
  }
  jobless
  CONFLICT_STATE=dirty
  run_merge --wait=3600
  assert_eq "$MERGE_RC" 1 "a conflict read during the wait is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CONFLICTS with its base (mergeable_state=dirty)" "the gate's verdict says it"
  assert_contains "$MERGE_STDOUT" "Merge the base in, resolve, push" "with what to do"
  assert_contains "$MERGE_STDERR" "REFUSING to merge $REPO#7: it CONFLICTS with its base" "and merge refuses on it"
  assert_eq "$(fixture_call_total conflict-read)" 1 "on the first read"
  [ "$(slept)" -ge 300 ] && [ "$(slept)" -lt 1200 ] ||
    bail "the read comes once the grace has passed, and ends the wait there (slept $(slept) s)"
  assert_no_merge_call
  jobless
  CONFLICT_STATE=dirty
  run_merge --wait=3600 --allow-no-verdict
  assert_eq "$MERGE_RC" 1 "--allow-no-verdict does not go over a conflict ($MERGE_OUTPUT)"
  assert_no_merge_call
  jobless
  CONFLICT_STATE=dirty
  run_checks --wait=3600
  assert_eq "$MERGE_RC" 4 "checks ends the same wait with no verdict ($MERGE_OUTPUT)"
  assert_eq "$(tail -n 1 <<<"$MERGE_STDOUT")" "checks: verdict=conflict branch=current" "and its own trailer word"
  for state in unknown clean FAIL; do
    jobless
    CONFLICT_STATE=$state
    run_merge --wait=1200
    assert_eq "$MERGE_RC" 4 "$state is no conflict: the wait runs to its bound ($MERGE_OUTPUT)"
    assert_not_contains "$MERGE_OUTPUT" "CONFLICTS" "$state is never said as one"
    [ "$(fixture_call_total conflict-read)" -ge 2 ] || bail "$state is read again on a later round"
    assert_eq "$(slept)" 1200 "to the bound"
    assert_no_merge_call
  done
  # The control: a check still running is something to wait for, and nothing is asked.
  reset
  : >"$TEST_ROOT/sleeps"
  CHECK_ROWS="$(row pending ci pending)"
  CONFLICT_STATE=dirty
  run_merge --wait=1200
  assert_eq "$MERGE_RC" 4 "a running check is waited for ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total conflict-read)" 0 "with no conflict read"
}

# A head GitHub cannot build has no run at all, which past the creation grace read ABSENT, "no
# build check ran": the round that would say so asks first, wait or no.
test_an_absent_head_that_conflicts_is_refused_as_a_conflict() {
  local state
  reset
  NO_CHECKS=1
  CONFLICT_STATE=dirty
  run_merge
  assert_eq "$MERGE_RC" 1 "a conflict explains the absence ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "CONFLICTS with its base (mergeable_state=dirty)" "and is the verdict"
  assert_not_contains "$MERGE_STDOUT" "ABSENT" "in place of the absence"
  assert_no_merge_call
  for state in unknown clean FAIL; do
    reset
    NO_CHECKS=1
    CONFLICT_STATE=$state
    run_merge
    assert_eq "$MERGE_RC" 0 "$state leaves the absent head as it was ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "ABSENT" "$state: still an absence"
  done
}

# ludics#1107: in the Actions outage of 2026-11-11 runs sat queued with no job, refusing cancel and
# rerun alike, and held heads whose reopened PR had drawn fresh runs that passed
# (lukstafi/ocannl-staging#1948). #1831 extends that rule even to a run that started.
test_a_never_started_run_does_not_hold_a_head_a_later_run_judged() {
  local never later
  never=$(head_run 100 queued null 2026-09-01T00:00:00Z)
  later=$(head_run 200 completed success 2026-09-01T00:30:00Z 2)
  reset
  HEAD_RUNS=$(head_runs "$later" "$never")
  run_merge
  assert_eq "$MERGE_RC" 0 "the later run's green merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "  superseded  workflow run 100 (ci) by pull_request run 200" \
    "naming the run it did not wait for"
  reset
  HEAD_RUNS=$(head_runs "$never")
  run_merge
  assert_eq "$MERGE_RC" 4 "alone it is no verdict yet ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_OUTPUT" "superseded  workflow run" "and not superseded"
  assert_no_merge_call
  reset
  HEAD_RUNS=$(head_runs "$later" "$never")
  RUN_JOBS='{"jobs":[{"name":"build","conclusion":null,"created_at":"2026-09-01T00:00:00Z"}]}'
  run_merge
  assert_eq "$MERGE_RC" 0 "even a started predecessor gives way to the later run ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "superseded  workflow run 100" "the older run is named"
}

# #1831: filter=latest still returns the old failed job alongside the new suite.
test_a_reopened_pr_is_judged_by_its_new_run() {
  local old
  old=$(head_run 100 completed failure 2026-09-01T00:00:00Z)
  reset
  HEAD_RUNS=$(head_runs "$old" "$(head_run 200 completed success 2026-09-01T00:30:00Z 2)")
  CHECK_ROWS="$(row red old failure 1)
$(row green build success 2)"
  run_merge
  assert_eq "$MERGE_RC" 0 "the new green clears the old suite's red ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "superseded  workflow run 100 (ci) by pull_request run 200" "which run replaced it"
  assert_contains "$(cat "$CALLS_FILE")" "CALL pr merge" "the green reached the merge call"
  reset
  HEAD_RUNS=$(head_runs "$old" "$(head_run 200 completed failure 2026-09-01T00:30:00Z 2)")
  CHECK_ROWS="$(row red old failure 1)
$(row red build failure 2)"
  run_merge
  assert_eq "$MERGE_RC" 1 "the new failure refuses"
  assert_contains "$MERGE_STDOUT" "RED      build (failure)" "the new red is named"
  assert_not_contains "$MERGE_STDOUT" "RED      old (failure)" "the old red stays out"
  assert_contains "$MERGE_STDOUT" "superseded  workflow run 100" "even a red fold names the predecessor"
  assert_contains "$MERGE_STDERR" "rerun keeps the original merge commit" "a rerun misses a base repair"
  assert_contains "$MERGE_STDERR" "close and reopen the PR" "how to pick up the repaired base"
  assert_no_merge_call
  reset
  HEAD_RUNS=$(head_runs "$(jq -c '.event = "push"' <<<"$old")" "$(head_run 200 completed success 2026-09-01T00:30:00Z 2)")
  CHECK_ROWS="$(row red old failure 1)
$(row green build success 2)"
  run_merge
  assert_eq "$MERGE_RC" 1 "the PR run cannot clear a push failure"
  assert_not_contains "$MERGE_STDERR" "close and reopen" "reopening cannot replace the failed push"
  assert_no_merge_call
  reset
  HEAD_RUNS=$(head_runs "$old" "$(head_run 200 in_progress null 2026-09-01T00:30:00Z 2)")
  CHECK_ROWS=$(row red old failure 1)
  run_merge
  assert_eq "$MERGE_RC" 4 "the gate waits before the new run creates its first check ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "NO VERDICT YET" "the old failure cannot end the wait"
  assert_no_merge_call
}

# ludics#1097: a cancelled run with no build check behind it holds the head until someone re-runs
# it, and `checks --wait` held to its bound on it. It ends once that has lasted the grace, exit 4.
# (`merge --wait` reruns such a run itself: test_a_cancelled_head_run_is_rerun_once.)
test_a_checks_wait_ends_on_a_stopped_run_nothing_reruns() {
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  sleep() {
    printf '%s\n' "$1" >>"$TEST_ROOT/sleeps"
    printf '%s\n' "$(($(cat "$SHIP_PR_TEST_CLOCK") + $1))" >"$SHIP_PR_TEST_CLOCK"
  }
  reset
  : >"$TEST_ROOT/sleeps"
  NO_CHECKS=1
  HEAD_RUNS=$(head_runs "$(head_run 100 completed cancelled 2026-09-01T00:00:00Z)")
  RUN_JOBS='{"jobs":[{"name":"build","conclusion":"cancelled","created_at":"2026-09-01T00:00:00Z","completed_at":"2026-09-01T00:10:00Z"}]}'
  run_checks --wait=3600
  assert_eq "$MERGE_RC" 4 "no verdict ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "completed stopped-not-judged" "naming the stopped run"
  assert_eq "$(tail -n 1 <<<"$MERGE_STDOUT")" "checks: verdict=unjudged branch=current" "the trailer unchanged"
  assert_not_contains "$MERGE_STDOUT" "the wait is spent" "the bound is not what ended it"
  [ "$(slept)" -ge 300 ] && [ "$(slept)" -lt 1200 ] || bail "it ends once the grace has passed (slept $(slept) s)"
}

# GitHub computes mergeability lazily: null (or unknown) is "not computed yet", read again a
# bounded number of times and never read as clean or as conflicting. On the test clock, so the
# pauses are logged rather than waited.
test_an_uncomputed_mergeability_is_read_again_never_judged() {
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  sleep() {
    printf '%s\n' "$1" >>"$TEST_ROOT/sleeps"
    printf '%s\n' "$(($(cat "$SHIP_PR_TEST_CLOCK") + $1))" >"$SHIP_PR_TEST_CLOCK"
  }
  reset
  : >"$TEST_ROOT/sleeps"
  MERGEABILITY=$'null\tunknown'
  MERGEABILITY_LATER=$'false\tdirty'
  run_merge --wait=30
  assert_eq "$MERGE_RC" 1 "the computed conflict is refused ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total mergeability)" 2 "on the second read"
  assert_eq "$(tr '\n' ' ' <"$TEST_ROOT/sleeps")" "5 " "five seconds after the first"
  assert_no_merge_call
  # Either field still computing is not computed: mergeable=false beside unknown is read again.
  reset
  : >"$TEST_ROOT/sleeps"
  MERGEABILITY=$'false\tunknown'
  MERGEABILITY_LATER=$'true\tclean'
  run_merge --wait=30
  assert_eq "$MERGE_RC" 0 "a half-computed answer is not a conflict ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total mergeability)" 2 "it was read again"
  # Still computing after the last read: said, and the wait goes on -- not refused, not clean.
  reset
  : >"$TEST_ROOT/sleeps"
  MERGEABILITY=$'null\tunknown'
  run_merge --wait=60
  assert_eq "$MERGE_RC" 0 "an answer never computed refuses nothing ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total mergeability)" 8 "after eight reads"
  assert_eq "$(tr '\n' ' ' <"$TEST_ROOT/sleeps" | cut -c1-14)" "5 5 5 5 5 5 5 " "five seconds apart"
  assert_contains "$MERGE_STDERR" "mergeability is NOT YET COMPUTED after 8 read(s) within the wait" "it says so"
  assert_contains "$MERGE_STDERR" "not read as clean or as conflicting" "in its own terms"
  # The re-reads stay inside the command's own wait ceiling: no pause past it.
  reset
  : >"$TEST_ROOT/sleeps"
  MERGEABILITY=$'null\tunknown'
  run_merge --wait=12
  assert_eq "$MERGE_RC" 0 "a short wait still reaches the gate ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total mergeability)" 3 "after the reads its ceiling holds"
  assert_eq "$(tr '\n' ' ' <"$TEST_ROOT/sleeps")" "5 5 " "and no pause past it"
  assert_contains "$MERGE_STDERR" "NOT YET COMPUTED after 3 read(s) within the wait" "it says how many"
}

# An unread answer, or one in no shape the check knows, can only fail to refuse early: it is said,
# never read as clean, and the merge call stays the judge.
test_an_unread_mergeability_neither_refuses_nor_clears() {
  reset
  MERGEABILITY=FAIL
  run_merge --wait=30
  assert_eq "$MERGE_RC" 0 "an unread preflight blocks nothing ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "conflicts with its base is UNREAD" "it is named as unread"
  assert_contains "$MERGE_STDERR" "which is not 'no conflict'" "and not as clean"
  reset
  MERGEABILITY=$'maybe\tclean'
  run_merge --wait=30
  assert_eq "$MERGE_RC" 0 "an unknown shape blocks nothing ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "a shape this check does not know" "it is named"
  assert_contains "$MERGE_STDERR" "(mergeable=maybe, mergeable_state=clean)" "with what was read"
}

# ludics-lite#795: on ocannl-staging#1388 `merge --wait` ended with 3 on the gate's head re-read,
# its four attempts spent, with most of the wait still to go. Under a wait a head re-read that
# did not answer is one failed poll: the round is read again after a pause, and the wait ends with
# 3 only once its budget is spent, or at once on a refusal no retry changes. Without --wait there
# is no budget to ride anything out in. On the test clock, so the pauses are logged.
test_a_wait_rides_out_failed_head_rereads() {
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  sleep() {
    printf '%s\n' "$1" >>"$TEST_ROOT/sleeps"
    printf '%s\n' "$(($(cat "$SHIP_PR_TEST_CLOCK") + $1))" >"$SHIP_PR_TEST_CLOCK"
  }
  retune API_ATTEMPTS=4
  reset
  : >"$TEST_ROOT/sleeps"
  HEAD_REREAD_FAIL=24
  run_merge --wait=3600
  assert_eq "$MERGE_RC" 0 "six head re-reads that never answered end no wait ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total head-reread)" 25 "the seventh read answered, after 6 x 4 failed attempts"
  assert_contains "$MERGE_STDERR" "failed read 6 of this wait, reading it again within the wait" \
    "each failure is said as it happens"
  assert_contains "$MERGE_STDERR" "6 read(s) failed during this wait and were read again within it" \
    "and the final word names them"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "and the head was merged"
  reset
  : >"$TEST_ROOT/sleeps"
  HEAD_REREAD_FAIL=always
  run_merge --wait=600
  assert_eq "$MERGE_RC" 3 "a head that never re-reads ends the wait with 3 ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "reads failed during this wait, and its budget is spent" \
    "once the budget is spent, naming the failures"
  assert_contains "$MERGE_STDERR" "No server is currently available" "with the failure's own line"
  [ "$(awk '{ s += $1 } END { print s + 0 }' "$TEST_ROOT/sleeps")" -ge 600 ] ||
    bail "the wait should have ended only after its 600 s ($(tr '\n' ' ' <"$TEST_ROOT/sleeps"))"
  assert_no_merge_call
  reset
  : >"$TEST_ROOT/sleeps"
  HEAD_REREAD_FAIL=refused
  run_merge --wait=600
  assert_eq "$MERGE_RC" 3 "a refused head re-read is 3 at once ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "GitHub refused the read, which no retry changes" "and says why"
  assert_eq "$(fixture_call_total head-reread)" 1 "after one read"
  assert_no_merge_call
  # The negative control: without --wait there is no budget, so the first failure is the end.
  reset
  HEAD_REREAD_FAIL=always
  run_merge
  assert_eq "$MERGE_RC" 3 "without --wait a failed head re-read is 3 at once ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total head-reread)" 4 "after one read's attempts"
  assert_contains "$MERGE_STDERR" "with no wait left to read it again in" "and says so"
  assert_no_merge_call
}

# ludics#808: the round's other reads ride out the same way. A check-run read, or a workflow-run read,
# that did not answer is one failed poll: the round is read again, and only a wait spent with none
# answering, or a refusal, is 3. A failed round reads the runs once (ludics#929: the advisory-workflow
# lookup's failure is run_signal's too), its four attempts spent: eight failed calls are two rounds.
test_a_wait_rides_out_failed_round_reads() {
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  sleep() {
    printf '%s\n' "$1" >>"$TEST_ROOT/sleeps"
    printf '%s\n' "$(($(cat "$SHIP_PR_TEST_CLOCK") + $1))" >"$SHIP_PR_TEST_CLOCK"
  }
  retune API_ATTEMPTS=4
  reset
  : >"$TEST_ROOT/sleeps"
  CHECKS_READ_FAIL=8
  run_merge --wait=3600
  assert_eq "$MERGE_RC" 0 "two check-run reads that never answered end no wait ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total checks-read)" 9 "the third read answered, after 2 x 4 failed attempts"
  assert_contains "$MERGE_STDERR" "could not read the checks of $REPO#7 @" "each failure names its read"
  assert_contains "$MERGE_STDERR" "failed read 2 of this wait, reading it again within the wait" \
    "and is said as it happens"
  assert_contains "$MERGE_STDERR" "2 read(s) failed during this wait and were read again within it" \
    "and the final word names them"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "and the head was merged"
  reset
  : >"$TEST_ROOT/sleeps"
  RUNS_READ_FAIL=8
  run_merge --wait=3600
  assert_eq "$MERGE_RC" 0 "two workflow-run rounds that never answered end no wait ($MERGE_OUTPUT)"
  assert_eq "$(fixture_call_total runs-read)" 9 "the third round read the runs once, after 2 x 4 failed attempts"
  assert_contains "$MERGE_STDERR" "could not read the workflow runs of $REPO#7 @" "each failure names its read"
  assert_contains "$MERGE_STDERR" "2 read(s) failed during this wait and were read again within it" \
    "and the final word names them"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 1 "and the head was merged"
  reset
  : >"$TEST_ROOT/sleeps"
  RUNS_READ_FAIL=always
  run_merge --wait=600
  assert_eq "$MERGE_RC" 3 "workflow runs that never read end the wait with 3 ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "reads failed during this wait, and its budget is spent" \
    "once the budget is spent, naming the failures"
  [ "$(awk '{ s += $1 } END { print s + 0 }' "$TEST_ROOT/sleeps")" -ge 600 ] ||
    bail "the wait should have ended only after its 600 s ($(tr '\n' ' ' <"$TEST_ROOT/sleeps"))"
  assert_no_merge_call
  reset
  : >"$TEST_ROOT/sleeps"
  CHECKS_READ_FAIL=refused
  run_merge --wait=600
  assert_eq "$MERGE_RC" 3 "a refused check-run read is 3 at once ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "GitHub refused the read, which no retry changes" "and says why"
  assert_eq "$(fixture_call_total checks-read)" 1 "after one read"
  assert_no_merge_call
  # The negative control: without --wait there is no budget, so the first failure is the end.
  reset
  RUNS_READ_FAIL=always
  run_merge
  assert_eq "$MERGE_RC" 3 "without --wait a failed workflow-run read is 3 at once ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "with no wait left to read it again in" "and says so"
  assert_no_merge_call
}

# A base that moves during every call is retried twice and then refused, never looped on.
test_a_base_that_moves_during_every_call_stops_after_three() {
  reset
  MERGE_REFUSAL='GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)'
  run_merge
  assert_eq "$MERGE_RC" 1 "three base moves end the retries ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "base moved during each of 3 merge calls; its head is still head-sha" \
    "naming the count and the unmoved head"
  assert_eq "$(grep -c '^CALL pr merge' "$CALLS_FILE")" 3 "after three calls"
}

# An ABSENT verdict whose base moves on every read is not chased forever (ludics-lite#523).
test_an_absent_base_that_keeps_moving_stops_after_three_reads() {
  reset
  NO_CHECKS=1
  BASE_KEEPS_MOVING=1
  run_merge
  assert_eq "$MERGE_RC" 1 "a base that never holds still is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "base kept moving under its ABSENT verdict (3 gate reads)" "naming the count"
  assert_no_merge_call
}

test_an_http_status_quoted_in_a_graphql_error_is_ambiguous() {
  assert_ambiguous_merge_answer 'GraphQL: Upstream returned HTTP 405 while executing your query. (mergePullRequest)'
}

test_a_successful_merge_call_with_an_unconfirmed_state_is_unknown() {
  reset
  STATE_FAIL=1
  run_merge
  assert_eq "$MERGE_RC" 3 "an unconfirmed state is unknown ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "the state could not be confirmed" "and says so"
  assert_contains "$MERGE_OUTPUT" "do NOT re-merge" "with the warning that matters"
}

# A close-out merge that could not take back the auto-merge it armed leaves a later head armed to
# land ungated: exit 3, and the instruction to disable it by hand.
test_a_deferred_close_out_that_cannot_be_disarmed_is_loud() {
  reset
  MERGE_STATE="merged=false state=OPEN"
  DISABLE_AUTO_FAIL=1
  run_merge --require-green
  assert_eq "$MERGE_RC" 3 "an armed auto-merge that stays armed is exit 3 ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "auto-merge could NOT be disabled" "and says so"
  assert_contains "$MERGE_OUTPUT" "Disable it by hand" "with the instruction"
}

# The queue is GraphQL-only, and an unread answer is not "no queue".
test_an_unread_merge_queue_refuses_a_close_out() {
  reset
  MERGE_QUEUE_FAIL=1
  run_merge --require-green
  assert_eq "$MERGE_RC" 3 "an unread queue is unknown ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "could not read whether main has a merge queue" "and says so"
  assert_no_merge_call
}

# --- the build of the would-be merge commit (ludics-lite#611) -----------------------------------
# lukstafi/ocannl-staging#1142 and #1139 merged minutes apart on 2026-10-15, each on its own green
# head, their shared paths changed "all in DISJOINT hunks" -- and the merge did not compile. These
# cases run `merge` in a real clone against real branches: a bare remote whose path ends in the
# repository's owner/name (how the build finds its clone), `main` at the base's tip, and
# refs/pull/7/head at the PR's head; the fixture `gh` answers the drift's compares with the paths
# each side changed. The build runs bare (FLEET_LOCAL_BOX names no fleet box, so the slot probe
# answers no PROBE line), and its command is `sh ./api.sh`, which fails on a call to a function
# nobody defines.

# The fixture's commits, under a fixed identity.
build_git() { git -c user.name=fixture -c user.email=fixture@example.com -C "$@"; }

# A compare response for <from>...<to> in <work>, as GitHub serves one: each changed path with its
# patch (the hunks from the first `@@` on) and its counts, so the drift read splits the overlap by
# whether the two sides' hunks meet.
build_compare() { # <work> <from> <to> <behind> <ahead>
  local files
  files=$(git -C "$1" diff --numstat "$2" "$3" | while IFS=$'\t' read -r add del path; do
    jq -cn --arg f "$path" --arg p "$(git -C "$1" diff -U0 "$2" "$3" -- "$path" | sed -n '/^@@/,$p')" \
      --argjson a "$add" --argjson d "$del" '{filename: $f, patch: $p, additions: $a, deletions: $d}'
  done | jq -cs .)
  jq -cn --argjson files "$files" --argjson b "$4" --argjson a "$5" \
    '{behind_by: $b, ahead_by: $a, merge_base_commit: {sha: "merge-base"}, files: $files}'
}

# <kind>: clash = the base renames hook() on api.sh's first line while the PR calls hook on a line
# appended at its end: disjoint hunks, a clean textual merge, and a merge commit `sh ./api.sh`
# fails on, while each side alone runs clean; compatible = the same, the PR calling keep(), which
# both sides keep; notes = both sides edit notes.md alone, in disjoint hunks; split = the base
# renames hook() as in clash while the PR calls hook from a new use.sh: a clash across paths only one
# side changed, with no path changed on both sides (ludics-lite#635); config = clash, the PR
# also ADDING the merge-build config ($MERGE_BUILD_SH) that would refuse it (ludics-lite#730:
# #738's shape); base-red = the base renames hook() as in clash and marks a red (`red=1`, which
# $MERGE_BUILD_RED reports) on that line, the PR calling keep(): a failure the base alone shares
# (#860); base-red-clash = the same base, the PR calling hook as in clash: that red plus the
# merge's own; ml-comment = both sides edit lib.ml in disjoint hunks, the PR its code and the base a
# comment alone (#861); ml-code = the same, the base editing code; merge-ref = compatible, both sides
# holding a workflow (#1726). Sets BUILD_CLONE,
# BUILD_HEAD and BUILD_TIP, and points the fixture's gated head, tip, compares and series at them.
build_fixture() { # <kind>
  local root="$TEST_ROOT/build-$1" work remote base
  rm -rf "${root:?}"
  mkdir -p "$root/remotes/example"
  remote="$root/remotes/example/repo.git"
  work="$root/work"
  git init -q --bare "$remote"
  git -C "$remote" symbolic-ref HEAD refs/heads/main
  git init -q -b main "$work"
  printf '%s\n' 'hook() { :; }' '# one' '# two' '# three' '# four' 'keep() { :; }' \
    '# five' '# six' '# seven' '# eight' >"$work/api.sh"
  printf '%s\n' 'Notes' 'a' 'b' 'c' 'd' 'e' 'f' 'g' >"$work/notes.md"
  case "$1" in
  ml-*) printf '%s\n' '(* The library. *)' 'let a = 1' '' '' '' '' '' 'let b = 2 (* two *)' >"$work/lib.ml" ;;
  merge-ref)
    mkdir -p "$work/.github/workflows"
    printf '%s\n' 'on: pull_request' >"$work/.github/workflows/ci.yml"
    ;;
  compile-clash)
    printf '%s\n' '#include "api.h"' 'int setting(void) { return 0; }' >"$work/api.c"
    printf '%s\n' '/* Public declarations. */' >"$work/api.h"
    ;;
  esac
  build_git "$work" add -A
  build_git "$work" commit -q -m base
  build_git "$work" push -q "$remote" HEAD:refs/heads/main
  base=$(git -C "$work" rev-parse HEAD)
  BUILD_START=$base
  # Cloned before either side moves, so its origin/main is behind the base's tip: a fetch that
  # moved it (a configured refmap) would show in assert_clone_untouched.
  git clone -q "$remote" "$root/clone"
  BUILD_CLONE="$root/clone"
  BUILD_REFS=$(git -C "$BUILD_CLONE" for-each-ref --format='%(refname) %(objectname)')
  case "$1" in
  clash) printf 'hook\n' >>"$work/api.sh" ;;
  config)
    printf 'hook\n' >>"$work/api.sh"
    mkdir -p "$work/.github"
    printf '%s\n' "$MERGE_BUILD_SH" >"$work/.github/ship-pr-merge-build"
    build_git "$work" add .github
    ;;
  compatible | merge-ref | base-red) printf 'keep\n' >>"$work/api.sh" ;;
  base-red-clash) printf 'hook\n' >>"$work/api.sh" ;;
  notes) printf 'pr\n' >>"$work/notes.md" ;;
  ml-*) printf '%s\n' '(* The library. *)' 'let a = 1' '' '' '' '' '' 'let b = 3 (* two *)' >"$work/lib.ml" ;;
  compile-clash) printf '%s\n' 'int setting(void);' >>"$work/api.h" ;;
  split)
    printf '%s\n' '. ./api.sh' 'hook' >"$work/use.sh"
    build_git "$work" add use.sh
    ;;
  *) bail "build_fixture: no kind $1" ;;
  esac
  build_git "$work" commit -q -a -m 'the PR'
  build_git "$work" push -q "$remote" HEAD:refs/pull/7/head
  BUILD_HEAD=$(git -C "$work" rev-parse HEAD)
  build_git "$work" checkout -q --detach HEAD~1
  case "$1" in
  notes)
    printf '%s\n' 'Notes, renamed' 'a' 'b' 'c' 'd' 'e' 'f' 'g' >"$work/notes.md"
    ;;
  base-red | base-red-clash)
    printf '%s\n' 'seam() { :; }; red=1' '# one' '# two' '# three' '# four' 'keep() { :; }' \
      '# five' '# six' '# seven' '# eight' >"$work/api.sh"
    ;;
  ml-comment)
    printf '%s\n' '(* The library,' '   reworded. *)' 'let a = 1' '' '' '' '' '' 'let b = 2 (* two *)' >"$work/lib.ml"
    ;;
  ml-code)
    printf '%s\n' '(* The library. *)' 'let a = 0' '' '' '' '' '' 'let b = 2 (* two *)' >"$work/lib.ml"
    ;;
  compile-clash)
    printf '%s\n' '#include "api.h"' 'double setting(void) { return 0; }' >"$work/api.c"
    ;;
  *)
    printf '%s\n' 'seam() { :; }' '# one' '# two' '# three' '# four' 'keep() { :; }' \
      '# five' '# six' '# seven' '# eight' >"$work/api.sh"
    ;;
  esac
  build_git "$work" commit -q -a -m "the base's advance"
  build_git "$work" push -q "$remote" HEAD:refs/heads/main
  BUILD_TIP=$(git -C "$work" rev-parse HEAD)
  GATED_HEAD=$BUILD_HEAD
  CURRENT_HEAD=$BUILD_HEAD
  BASE_TIP=$BUILD_TIP
  SERIES_JSON="[$(commit_row "$BUILD_HEAD" 'The PR.')]"
  COMPARE_FORWARD=$(build_compare "$work" "$base" "$BUILD_HEAD" 1 1)
  COMPARE_REVERSE=$(build_compare "$work" "$base" "$BUILD_TIP" 1 1)
  MERGE_CWD=$BUILD_CLONE
}

MERGE_BUILD_SH=$'# The fixture\'s merge build.\ncommand sh ./api.sh\ninput *.sh\ntimeout 120'

# Under Git Bash (and MSYS, Cygwin) pr-review runs on Windows' Python -- scripts/py takes the `py`
# launcher there, the same uname arms -- and a merge that needs a build is refused by design
# (exit 2, mergebuild.py's HOSTS AND CLONES boundary) before anything is built or merged. So each
# case that would build asserts that refusal there, and the build's own verdicts on POSIX hosts
# only; a case whose merge needs no build runs the same everywhere (ludics-lite#515). A merge turn
# under a local anchor is the exception to both: it is refused first (assert_local_anchor_refused).
case "$(uname -s 2>/dev/null)" in
MINGW* | MSYS* | CYGWIN*) MERGE_BUILD_RUNS=0 ;;
*) MERGE_BUILD_RUNS=1 ;;
esac

# The Windows refusal of a merge that needs a build (exit 2): it names why the merge needed one and
# where to run it, builds nothing, makes no merge call and leaves the clone as it was.
assert_posix_only_refusal() { # <what> [<why>]
  local why=${2:-'1 build input(s) changed on both sides: api.sh'}
  assert_eq "$MERGE_RC" 2 "$1 is refused under Windows, the merge build being POSIX-only ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "NOT merging $REPO#7: $why, and the merge build runs on POSIX hosts only (the fleet's macOS and Linux boxes). Run this merge from one of them." \
    "the refusal names why it needed a build and where to run it"
  assert_not_contains "$MERGE_STDOUT" "merge build $REPO#7" "nothing was built"
  assert_no_merge_call
  assert_clone_untouched
}

# The lease's own refusal there (exit 1): MSYS hands Windows' Python a local FLEET_ANCHOR_STATE as
# C:/..., and an anchor is a POSIX host. A real Windows merge reaches it over ssh, at $HOME/... by
# default. A turn that cannot be taken merges nothing.
assert_local_anchor_refused() { # <what>
  assert_eq "$MERGE_RC" 1 "$1 is refused under Windows, a local anchor being POSIX-only ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "REFUSED: FLEET_ANCHOR_STATE " "the refusal names the anchor's path"
  assert_contains "$MERGE_STDERR" ' is not absolute (/... or $HOME/...)' "and the two forms it may take"
  assert_not_contains "$MERGE_STDOUT" "merge build $REPO#7" "nothing was built"
  assert_no_merge_call
  assert_clone_untouched
}

# The caller's clone after a merge build: its working tree, its worktrees and every ref as they
# were -- its remote-tracking ones included.
assert_clone_untouched() {
  assert_eq "$(git -C "$BUILD_CLONE" status --porcelain)" "" "the clone's working tree is untouched"
  assert_eq "$(git -C "$BUILD_CLONE" worktree list --porcelain | grep -c '^worktree ')" 1 \
    "the scratch worktree is gone"
  assert_eq "$(git -C "$BUILD_CLONE" for-each-ref --format='%(refname) %(objectname)')" "$BUILD_REFS" \
    "every ref is as it was"
}

# The issue's acceptance: two greens whose hunks are textually disjoint and do not compile together.
# `merge` builds their merge commit and refuses it, with the build's output; no merge call is made.
test_a_merge_commit_that_does_not_build_is_refused() {
  reset
  build_fixture clash
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge commit that needs a build"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a merge commit that does not build is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" '1 path(s) changed on both sides, all in DISJOINT hunks' \
    "the incident's shape: git merges the two by construction"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: 1 build input(s) changed on both sides: api.sh" \
    "says why it builds"
  assert_contains "$MERGE_STDOUT" "bare (this box has no run-time slots)" "runs bare off the fleet"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED" "says the build failed"
  assert_contains "$MERGE_STDOUT" "  | " "and shows its output"
  assert_contains "$MERGE_STDOUT" "hook" "the output names what does not resolve"
  assert_contains "$MERGE_STDERR" "REFUSING to merge $REPO#7: ${BUILD_HEAD:0:8} merged with main at ${BUILD_TIP:0:8} does not build" \
    "the refusal names the merge it built"
  assert_not_contains "$MERGE_OUTPUT" "NOTE this PR changes" "a PR that leaves the config alone gets no note"
  assert_no_merge_call
  assert_clone_untouched
  # Each side alone runs clean: the clash is the merge's.
  git -C "$TEST_ROOT/build-clash/work" checkout -q --detach "$BUILD_HEAD"
  (cd "$TEST_ROOT/build-clash/work" && sh ./api.sh) || bail "the PR's head alone must run clean"
  git -C "$TEST_ROOT/build-clash/work" checkout -q --detach "$BUILD_TIP"
  (cd "$TEST_ROOT/build-clash/work" && sh ./api.sh) || bail "the base's tip alone must run clean"
}

kept_build_log() (
  shopt -s nullglob
  local -a logs
  logs=("$1"/build/*/build.log)
  assert_eq "${#logs[@]}" 1 "one retained build log for $1"
  printf '%s\n' "${logs[0]}"
)

# The control: the same layout, whose merge commit builds, merges -- bound to the gated head.
test_a_merge_commit_that_builds_merges() {
  local state="$TEST_ROOT/stable build state" kept log
  local -a logs
  reset
  build_fixture compatible
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  BUDGET_DIR="$state" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge commit that would build"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "a merge commit that builds merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: PASSED" "says the build passed"
  assert_eq "$(grep -cF "merge build $REPO#7: PASSED" "$OUT_FILE")" 1 "an unchanged base builds once"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$BUILD_HEAD"
  shopt -s nullglob
  logs=("$kept"/*/build/*/build.log)
  [ ! -e "$kept/build.log" ] || bail "the stable base should have no head-only build log"
  assert_eq "${#logs[@]}" 1 "an unchanged base keeps one build log"
  log=$(kept_build_log "$kept/$BUILD_TIP")
  assert_eq "${logs[0]}" "$log" "the retained log belongs to the candidate base"
  assert_eq "$(cat "${log%.log}.status")" 0 "the retained candidate passed"
  assert_eq "$(merge_calls)" 1 "one merge write follows the build"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the merge is bound to the gated head"
  assert_clone_untouched
}

# ludics#2246: the checkpoint's hold is read before the merge turn and the build too. The incident is
# lukstafi/ocannl-staging#3182: a confirm of the previous commit, found after a 314 s build.
test_a_held_head_is_refused_before_its_turn_and_its_build() {
  local without_build
  reset
  build_fixture compatible
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING,$(checkpoint_post confirm 0123abcd99 'VERDICT: clean')]"
  run_merge
  without_build=$MERGE_STDERR
  assert_eq "$MERGE_RC" 1 "with no build configured the hold refuses ($MERGE_OUTPUT)"
  MERGE_BUILD_CONFIG=$'command touch "$BUILD_CALLED"; sh ./api.sh\ninput *.sh\ntimeout 120'
  MERGE_TURNS='lease fleet'
  export BUILD_CALLED="$TEST_ROOT/held-build-called"
  export FLEET_ANCHOR=local FLEET_ANCHOR_STATE="$TEST_ROOT/held-anchor"
  unset FLEET_REGISTRY_PIN
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 1 "a confirm of the previous commit refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "the newest names another head, 0123abcd" "naming the head it cleared"
  assert_eq "$(grep -F 'REFUSING to merge' <<<"$MERGE_STDERR")" "$(grep -F 'REFUSING to merge' <<<"$without_build")" \
    "in the words of the read before the merge call"
  [ ! -e "$BUILD_CALLED" ] || bail "the build command ran for a held head"
  assert_not_contains "$MERGE_STDERR" "merge lease" "no turn was taken"
  assert_eq "$(grep -c -x 'CALL checkpoint' "$CALLS_FILE")" 1 "on one read of the checkpoint"
  assert_no_merge_call
  assert_clone_untouched
}

test_a_verdict_that_turns_blocking_during_the_build_refuses() {
  reset
  build_fixture compatible
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING,$(checkpoint_post confirm "$BUILD_HEAD" 'VERDICT: clean')]"
  CHECKPOINT_COMMENTS_LATER="[$CHECKPOINT_BLOCKING,$(checkpoint_post confirm "$BUILD_HEAD" 'VERDICT: blocking (1 blocking, 0 suggestions)')]"
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge commit that would build"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the verdict posted during the build refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: PASSED" "after the build"
  assert_contains "$MERGE_STDERR" "the confirm for this head is not cleared" "naming the hold"
  assert_eq "$(grep -c -x 'CALL checkpoint' "$CALLS_FILE")" 2 "read before the build and after it"
  assert_no_merge_call
}

# The reason belongs to the read the merge call goes on: once, for the hold that stands then, and not
# at all when the build fails first.
test_over_checkpoint_posts_once_and_only_after_the_build() {
  reset
  build_fixture compatible
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  CHECKPOINT_COMMENTS="[$CHECKPOINT_BLOCKING]"
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge commit that would build"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "an override builds and merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: PASSED" "over the hold"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 1 "posting its reason once"
  MERGE_BUILD_CONFIG=$'command exit 1\ninput *.sh\ntimeout 120'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 1 "a failed build still refuses ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 0 "and posts no merge that did not happen"
  assert_no_merge_call
}

# ludics#2271: the open threads and the evidence owed are read there too.
# assert_refused_before_the_build <what>: the merge the case set up, first with no build configured and
# then with one and turns: refused alike, with no turn taken and no build run.
assert_refused_before_the_build() {
  local without_build
  run_merge
  without_build=$MERGE_STDERR
  assert_eq "$MERGE_RC" 1 "with no build configured $1 refuses ($MERGE_OUTPUT)"
  MERGE_BUILD_CONFIG=$'command touch "$BUILD_CALLED"; sh ./api.sh\ninput *.sh\ntimeout 120'
  MERGE_TURNS='lease fleet'
  export BUILD_CALLED="$TEST_ROOT/early-build-called"
  export FLEET_ANCHOR=local FLEET_ANCHOR_STATE="$TEST_ROOT/early-anchor"
  unset FLEET_REGISTRY_PIN
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 1 "$1 refuses with the same status before the build ($MERGE_OUTPUT)"
  assert_eq "$(grep -F 'REFUSING to merge' <<<"$MERGE_STDERR")" "$(grep -F 'REFUSING to merge' <<<"$without_build")" \
    "in the words of the read before the merge call"
  [ ! -e "$BUILD_CALLED" ] || bail "the build command ran despite $1"
  assert_not_contains "$MERGE_STDERR" "merge lease" "no turn was taken"
  assert_no_merge_call
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --over-checkpoint 'the maintainer cleared it on the issue'
  assert_eq "$MERGE_RC" 1 "--over-checkpoint does not go over $1 ($MERGE_OUTPUT)"
  [ ! -e "$BUILD_CALLED" ] || bail "the build command ran despite $1, under --over-checkpoint"
  assert_eq "$(grep -c -x 'CALL over-checkpoint' "$CALLS_FILE")" 0 "and posts no merge that did not happen"
  assert_no_merge_call
  assert_clone_untouched
}

test_an_open_thread_is_refused_before_its_turn_and_its_build() {
  reset
  build_fixture compatible
  THREADS_JSON="[$(review_thread 4053098120 false)]"
  assert_refused_before_the_build "an open thread"
  assert_contains "$MERGE_STDERR" "1 review thread(s) still UNRESOLVED — 4053098120" "naming the thread"
}

test_owed_evidence_is_refused_before_its_turn_and_its_build() {
  reset
  build_fixture compatible
  CHECKPOINT_COMMENTS="[$(evidence_comment "ship-pr-evidence: finding compare head=$BUILD_HEAD run=rog:/runs/1")]"
  assert_refused_before_the_build "a finding nobody answered"
  assert_contains "$MERGE_STDERR" "\`compare\` ended with a finding nobody has answered" "naming the evidence"
  reset
  build_fixture compatible
  CHECKPOINT_COMMENTS="[$(checkpoint_post at-open "$BUILD_HEAD" 'VERDICT: clean' | jq -c '.body |= sub("\n"; "\nship-pr-evidence: owes compare\n")')]"
  assert_refused_before_the_build "owed evidence with no result"
  assert_contains "$MERGE_STDERR" "\`compare\` has no result for ${BUILD_HEAD:0:8}" "naming the evidence"
}

test_a_thread_or_a_finding_posted_during_the_build_refuses() {
  local hold
  for hold in thread finding; do
    reset
    build_fixture compatible
    MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
    if [ "$hold" = thread ]; then
      THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
    else
      CHECKPOINT_COMMENTS_LATER="[$(evidence_comment "ship-pr-evidence: finding compare head=$BUILD_HEAD run=rog:/runs/1")]"
    fi
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge
    if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
      assert_posix_only_refusal "a merge commit that would build"
      return 0
    fi
    assert_eq "$MERGE_RC" 1 "a $hold posted during the build refuses ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "merge build $REPO#7: PASSED" "after the build"
    assert_no_merge_call
  done
}

# The reads are made again before the merge call, so one that fails early must not refuse a merge that
# would go through.
test_hold_reads_that_fail_before_the_build_do_not_refuse_the_merge() {
  reset
  build_fixture compatible
  export BUILD_CALLED="$TEST_ROOT/unread-build-called"
  MERGE_BUILD_CONFIG=$'command touch "$BUILD_CALLED"; sh ./api.sh\ninput *.sh\ntimeout 120'
  HOLD_READS_FAIL_UNTIL=$BUILD_CALLED
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge commit that would build"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "reads that answer after the build merge ($MERGE_OUTPUT)"
  assert_eq "$(grep -c -F "EARLY READ of $REPO#7's holds failed" <<<"$MERGE_STDERR")" 2 "each failed read is said"
  assert_not_contains "$MERGE_STDERR" "NOT merging" "in no refusal's words"
  assert_eq "$(merge_calls)" 1 "one merge call"
  # The control: still unread before the call, and the merge is refused there, as unknown.
  rm -f "$BUILD_CALLED"
  HOLD_READS_FAIL_UNTIL="$TEST_ROOT/never"
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 3 "threads that never read are exit 3 ($MERGE_OUTPUT)"
  [ -e "$BUILD_CALLED" ] || bail "the refusal came before the build"
  assert_no_merge_call
}

moving_build_fixture() { # <kind> [overlap]
  build_fixture "$1"
  BUILD_LIVE_REMOTE=$(git -C "$BUILD_CLONE" remote get-url origin)
  BUILD_WORK="$TEST_ROOT/build-$1/work"
  printf '%s\n' 'first sibling' >"$BUILD_WORK/sibling-one.md"
  build_git "$BUILD_WORK" add sibling-one.md
  build_git "$BUILD_WORK" commit -q -m 'next sibling'
  BUILD_LATER=$(git -C "$BUILD_WORK" rev-parse HEAD)
  if [ "${2:-}" = overlap ]; then
    # Touch the PR's file in a separate hunk that still merges and runs cleanly.
    printf '%s\n' '# another sibling' 'seam() { :; }' '# one' '# two' '# three' '# four' 'keep() { :; }' \
      '# five' '# six' '# seven' '# eight' >"$BUILD_WORK/api.sh"
  else
    printf '%s\n' 'second sibling' >"$BUILD_WORK/sibling-two.md"
  fi
  build_git "$BUILD_WORK" add -A
  build_git "$BUILD_WORK" commit -q -m 'another sibling'
  BUILD_LAST=$(git -C "$BUILD_WORK" rev-parse HEAD)
  printf '%s\n' 'third sibling' >"$BUILD_WORK/sibling-three.md"
  build_git "$BUILD_WORK" add sibling-three.md
  build_git "$BUILD_WORK" commit -q -m 'yet another sibling'
  BUILD_NEXT=$(git -C "$BUILD_WORK" rev-parse HEAD)
  build_git "$BUILD_WORK" push -q "$BUILD_LIVE_REMOTE" HEAD:refs/heads/future
  export BUILD_PROBE="$TEST_ROOT/build-probe.sh" BUILD_PROBE_LOG="$TEST_ROOT/build-parents"
  export BUILD_PROBE_REMOTE="$BUILD_LIVE_REMOTE" BUILD_PROBE_REF="" BUILD_PROBE_ENV_LOG="" BUILD_PROBE_MOVES="" BUILD_PROBE_RED="" BUILD_PROBE_FULL_RED="" BUILD_PROBE_COMPILER=""
  : >"$BUILD_PROBE_LOG"
  # The ref move is evidence only if the command itself saw the candidate Git constructed.
  cat >"$BUILD_PROBE" <<'EOF'
set -eu
base=$(git rev-parse HEAD^1)
head=$(git rev-parse HEAD^2)
test "$base" = "$SHIP_PR_MERGE_BASE_SHA"
test "$head" = "$SHIP_PR_MERGE_HEAD_SHA"
printf '%s %s %s\n' "$1" "$base" "$head" >>"$BUILD_PROBE_LOG"
if [ -n "${BUILD_PROBE_ENV_LOG:-}" ]; then
  printf '%s %s %s %s\n' "$1" "${SHIP_PR_MERGE_BASE_REF-<unset>}" "${SHIP_PR_MERGE_REFRESH-<unset>}" "$SHIP_PR_MERGE_BASE_SHA" >>"$BUILD_PROBE_ENV_LOG"
fi
if [ -n "${BUILD_LEASE_RECORD:-}" ]; then
  cut -f2 "$BUILD_LEASE_RECORD" >>"$BUILD_LEASE_PROBE"
fi
ref="refs/heads/${BUILD_PROBE_REF:-main}"
while IFS=' ' read -r from to; do
  if [ "$base" = "$from" ] && [ "$(git --git-dir="$BUILD_PROBE_REMOTE" rev-parse "$ref")" = "$from" ]; then
    git --git-dir="$BUILD_PROBE_REMOTE" update-ref "$ref" "$to" "$from"
  fi
done <<END_MOVES
$BUILD_PROBE_MOVES
END_MOVES
if [ "$base" = "$BUILD_PROBE_RED" ]; then
  printf '%s\n' 'known baseline red' >&2
  exit 1
fi
if [ "$1" = full ]; then
  case " $BUILD_PROBE_FULL_RED " in
  *" $base "*)
    printf '%s\n' 'known full-tier red' >&2
    exit 1
    ;;
  esac
fi
if [ -n "$BUILD_PROBE_COMPILER" ]; then
  cc -fsyntax-only api.c
else
  sh ./api.sh
fi
EOF
  MERGE_BUILD_CONFIG=$'command sh "$BUILD_PROBE" full\ntrigger always\ntimeout 120'
}

test_a_build_whose_base_moves_refreshes_with_the_full_command() {
  reset
  moving_build_fixture compatible
  BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "refreshing a local build" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the refreshed candidate passes ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "$(printf 'full %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "the full command rebuilt the new first parent with the same head"
  assert_eq "$(merge_calls)" 1 "only the refreshed candidate reaches the merge call"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the call still pins the head"
  assert_clone_untouched
}

# THE MERGE REF (#1726): ci.yml's `unit` job passed on GitHub's merge of this very head and tip, under
# another merge commit, so only the config's rest command is left: <rest>.
merge_ref_fixture() { # <rest>
  local tree sha now
  reset
  moving_build_fixture merge-ref
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  tree=$(git -C "$BUILD_WORK" merge-tree --write-tree "$BUILD_TIP" "$BUILD_HEAD")
  sha=$(build_git "$BUILD_WORK" commit-tree "$tree" -p "$BUILD_TIP" -p "$BUILD_HEAD" -m "GitHub's merge")
  MERGE_REF_COMMIT=$(jq -cn --arg s "$sha" --arg t "$tree" --arg b "$BUILD_TIP" --arg h "$BUILD_HEAD" \
    '{sha: $s, tree: {sha: $t}, parents: [{sha: $b}, {sha: $h}]}')
  HEAD_RUNS=$(head_runs "$(head_run 100 completed success 2026-09-01T00:00:00Z |
    jq -c --arg h "$BUILD_HEAD" '. + {run_attempt: 1, head_sha: $h, path: ".github/workflows/ci.yml"}')")
  RUN_JOBS=$(jq -cn --arg at "$now" '{jobs: [{id: 900, name: "unit", status: "completed", conclusion: "success",
    created_at: "2026-09-01T00:00:00Z", completed_at: $at}]}')
  MERGE_BUILD_CONFIG="requires-grammar 2"$'\n'"$MERGE_BUILD_CONFIG"$'\nmerge-ref-job ci.yml unit\nmerge-ref-rest '"$1"
  MERGE_REF_SAID="merge build $REPO#7: NOT re-tested — the PR's merge ref already PASSED this merge (tree $tree): https://github.com/$REPO/actions/runs/100/attempts/1 at ${sha:0:8}, 1 job(s);"
}

test_a_merge_the_prs_own_run_tested_is_not_built_again() {
  local state="$TEST_ROOT/merge ref state"
  merge_ref_fixture nothing
  BUDGET_DIR=$state FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "reading the merge ref" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the candidate the PR's run tested merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "$MERGE_REF_SAID nothing is left to run" "naming the run, its commit and the tree"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "" "and nothing was built"
  assert_eq "$(merge_calls)" 1 "one merge write follows"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "bound to the gated head"
  assert_clone_untouched
  # The same evidence with the job skipped covers nothing: the command runs.
  RUN_JOBS=${RUN_JOBS/success/skipped}
  BUDGET_DIR=$state FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "a skipped job leaves the build to run ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "does not stand in for the build: unit in run 100 of ci.yml is completed/skipped" "saying why"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "full $BUILD_TIP $BUILD_HEAD" "the full command ran"
}

test_a_checkpoint_holds_a_merge_the_prs_own_run_tested() {
  merge_ref_fixture nothing
  # Posted after the read before the build, which would refuse with nothing stood in.
  CHECKPOINT_COMMENTS_LATER="[$CHECKPOINT_BLOCKING]"
  BUDGET_DIR="$TEST_ROOT/merge ref hold state" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  [ "$MERGE_BUILD_RUNS" -ne 0 ] || return 0
  assert_eq "$MERGE_RC" 1 "the review checkpoint still holds it ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "$MERGE_REF_SAID" "the build was not repeated"
  assert_contains "$MERGE_OUTPUT" "the review checkpoint holds it" "naming the hold"
  assert_no_merge_call
}

test_a_base_that_moves_after_the_merge_ref_stood_in_is_rebuilt() {
  merge_ref_fixture 'sh "$BUILD_PROBE" rest'
  BUDGET_DIR="$TEST_ROOT/merge ref move state" BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  [ "$MERGE_BUILD_RUNS" -ne 0 ] || return 0
  assert_eq "$MERGE_RC" 0 "the refreshed candidate passes ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "$MERGE_REF_SAID left to run: sh \"\$BUILD_PROBE\" rest" "the first build ran the rest alone"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'rest %s %s\nfull %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "and the refresh the full command, on the new base"
  assert_eq "$(merge_calls)" 1 "only the refreshed candidate reaches the merge call"
  assert_clone_untouched
}

test_two_green_heads_cannot_land_a_union_that_fails_to_compile() {
  local first second landing state="$TEST_ROOT/compiler build state" kept original union
  reset
  moving_build_fixture compile-clash
  first=$BUILD_TIP
  second=$BUILD_HEAD
  git --git-dir="$BUILD_LIVE_REMOTE" update-ref refs/heads/main "$BUILD_START" "$first"
  git --git-dir="$BUILD_LIVE_REMOTE" update-ref refs/pull/7/head "$first" "$second"
  GATED_HEAD=$first CURRENT_HEAD=$first BASE_TIP=$BUILD_START
  SERIES_JSON="[$(commit_row "$first" 'Change the implementation.')]"
  BUILD_PROBE_COMPILER=1 FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "gating the first sibling" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the implementation change builds and its merge is accepted ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "full $BUILD_START $first" "the first sibling really ran the compiler"
  assert_eq "$(merge_calls)" 1 "the first sibling reaches its merge write"
  # Expose that merge on the remote while the second sibling's initial candidate is being built.
  landing=$(build_git "$BUILD_WORK" commit-tree "$first^{tree}" -p "$BUILD_START" -p "$first" -m 'Merge the implementation')
  build_git "$BUILD_WORK" push -q "$BUILD_LIVE_REMOTE" "$landing:refs/heads/accepted-sibling"
  git --git-dir="$BUILD_LIVE_REMOTE" update-ref refs/pull/7/head "$second" "$first"
  GATED_HEAD=$second CURRENT_HEAD=$second
  SERIES_JSON="[$(commit_row "$second" 'Declare the old interface.')]"
  : >"$BUILD_PROBE_LOG"
  BUDGET_DIR="$state" BUILD_PROBE_COMPILER=1 BUILD_PROBE_MOVES="$BUILD_START $landing" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$(git --git-dir="$BUILD_LIVE_REMOTE" rev-parse refs/heads/main)" "$landing" "the first sibling landed"
  assert_eq "$MERGE_RC" 1 "the union fails to compile ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\n' "$BUILD_START" "$second" "$landing" "$second" "$landing" "$second")" \
    "the second gate tries its original candidate, the union, and the new base alone"
  assert_contains "$MERGE_STDOUT" "conflicting types for" "the compiler caught the interface change"
  assert_contains "$MERGE_STDOUT" "main alone PASSED" "the failure belongs to the union"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$second"
  original=$(kept_build_log "$kept/$BUILD_START")
  union=$(kept_build_log "$kept/$landing")
  assert_contains "$MERGE_STDERR" "$original" "the refusal names the original build log"
  assert_contains "$MERGE_STDERR" "$union" "the refusal names the failed union's build log"
  assert_eq "$(cat "${original%.log}.status")" 0 "the retained original candidate passed"
  assert_eq "$(cat "${union%.log}.status")" 1 "the retained union failed"
  assert_no_merge_call
  assert_clone_untouched
}

test_a_refresh_with_a_plan_verdict_and_no_override_runs_recheck() {
  reset
  moving_build_fixture compatible
  export BUILD_PROBE_NEXT="$BUILD_LATER" BUILD_PROBE_THIRD="$BUILD_LAST"
  MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
  MERGE_BUILD_CONFIG+=$'\nplan if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_THIRD" ]; then printf "%s\\n" "ship-pr-merge-plan: admitted runtest"; else printf "%s\\n" "ship-pr-merge-plan: nothing-owed"; fi'
  BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST") \
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "running recheck after a plan verdict" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "a plan with a verdict and no override runs recheck ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\ncheap %s %s\ncheap %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LAST" "$BUILD_HEAD")" \
    "initial build ran full and both refreshed candidates with plan verdicts ran recheck"
  assert_not_contains "$MERGE_STDOUT" "running full command instead of recheck" "no fallback when the plan gives a verdict"
  assert_eq "$(merge_calls)" 1 "the refreshed candidate reaches the call"
  assert_clone_untouched
}

test_a_merge_and_disjoint_recheck_pass_base_ref_and_refresh_to_plan_command_and_recheck() {
  reset
  moving_build_fixture compatible
  PR_BASE=release/1.3
  git --git-dir="$BUILD_LIVE_REMOTE" update-ref "refs/heads/$PR_BASE" "$BUILD_TIP"
  export BUILD_PROBE_REF="$PR_BASE" BUILD_PROBE_ENV_LOG="$TEST_ROOT/build-env"
  : >"$BUILD_PROBE_ENV_LOG"
  MERGE_BUILD_CONFIG=$'plan printf "%s %s %s %s\\n" plan "${SHIP_PR_MERGE_BASE_REF-<unset>}" "${SHIP_PR_MERGE_REFRESH-<unset>}" "$SHIP_PR_MERGE_BASE_SHA" >>"$BUILD_PROBE_ENV_LOG" && printf "%s\\n" "ship-pr-merge-plan: nothing-owed"\ncommand sh "$BUILD_PROBE" full\nrecheck sh "$BUILD_PROBE" recheck\ntrigger always\ntimeout 120'
  SHIP_PR_MERGE_BASE_REF=inherited-branch SHIP_PR_MERGE_REFRESH=9 \
    BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST") \
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "passing target branch and refresh state" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "first build and two disjoint refreshes on non-default branch succeed ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_ENV_LOG")" \
    "$(printf 'plan release/1.3 0 %s\nfull release/1.3 0 %s\nplan release/1.3 1 %s\nrecheck release/1.3 1 %s\nplan release/1.3 1 %s\nrecheck release/1.3 1 %s\n' \
      "$BUILD_TIP" "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST" "$BUILD_LAST")" \
    "plan, command and recheck each receive the non-default bare target branch and refresh flag, replacing inherited values"
  assert_eq "$(merge_calls)" 1 "the refreshed candidate reaches the call"
  assert_clone_untouched
}

test_a_refresh_after_override_falls_back_to_full_command() {
  # Part 1: a shared failure on a full-only tier still fails on the new base; recheck would miss it.
  reset
  moving_build_fixture compatible
  MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
  MERGE_BUILD_CONFIG+=$'\nplan printf "%s\\n" "ship-pr-merge-plan: nothing-owed"'
  BUILD_PROBE_FULL_RED="$BUILD_TIP $BUILD_LATER" BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" \
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge --override 'known format failure under repair'
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "falling back to full command after an override" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a refresh after an overridden shared failure must re-run full command and refuse ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\nfull %s %s\nfull %s %s\nfull %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "both the initial build and the refresh ran the full command against candidate and base"
  assert_contains "$MERGE_STDOUT" "running full command instead of recheck" "explains the fallback from recheck"
  assert_contains "$MERGE_STDERR" "--override covers only the initial build on base $BUILD_TIP" "the old override cannot waive the refreshed failure"
  assert_no_merge_call

  # Part 2: when the new base fixed the overridden failure, full command passes and supersedes the old override.
  reset
  moving_build_fixture compatible
  MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
  BUILD_PROBE_RED="$BUILD_TIP" BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box \
    run_merge --override 'known shared failure under repair'
  assert_eq "$MERGE_RC" 0 "when the new base fixes the red, the full refresh passes ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\nfull %s %s\nfull %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "the refresh re-checked with the full command rather than recheck"
  assert_not_contains "$MERGE_OUTPUT" "OVERRIDE: merging $REPO#7 over a merge-build failure" \
    "the passing full refresh supersedes the old override"
  assert_eq "$(merge_calls)" 1 "the refreshed candidate reaches the call"
}

test_a_refresh_after_plan_no_verdict_falls_back_to_full_command() {
  local mode plan_body expected_note
  for mode in error timeout no-line; do
    reset
    moving_build_fixture compatible
    export BUILD_PROBE_NEXT="$BUILD_LATER"
    MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
    case "$mode" in
    error)
      plan_body='if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_NEXT" ]; then printf "%s\n" "plan crashed" >&2; exit 2; fi; printf "%s\n" "ship-pr-merge-plan: nothing-owed"'
      expected_note='it exited 2'
      ;;
    timeout)
      MERGE_BUILD_CONFIG+=$'\nplan-timeout 1'
      plan_body='if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_NEXT" ]; then sleep 5; fi; printf "%s\n" "ship-pr-merge-plan: nothing-owed"'
      expected_note='the plan-timeout'
      ;;
    no-line)
      plan_body='if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_NEXT" ]; then printf "%s\n" "plan printed no verdict"; else printf "%s\n" "ship-pr-merge-plan: nothing-owed"; fi'
      expected_note='it printed no `ship-pr-merge-plan:` line'
      ;;
    esac
    MERGE_BUILD_CONFIG+=$'\nplan '"$plan_body"
    BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
    if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
      assert_posix_only_refusal "falling back after plan $mode" "trigger always: every merge of this repository is built"
      return 0
    fi
    assert_eq "$MERGE_RC" 0 "plan $mode on refresh falls back to full command and merges ($MERGE_OUTPUT)"
    assert_eq "$(cat "$BUILD_PROBE_LOG")" \
      "$(printf 'full %s %s\nfull %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
      "plan $mode ran full command instead of recheck"
    assert_contains "$MERGE_STDOUT" "the plan gave NO VERDICT" "plan $mode reports no verdict"
    assert_contains "$MERGE_STDOUT" "$expected_note" "plan $mode names why there was no verdict"
    assert_contains "$MERGE_STDOUT" "running full command instead of recheck" "plan $mode explains the fallback"
    assert_eq "$(merge_calls)" 1 "plan $mode merges after full command passes"
  done

  # Fail-closed control: when plan prints no verdict and full command rejects an owed run that recheck skips, merge refuses.
  reset
  moving_build_fixture compatible
  export BUILD_PROBE_NEXT="$BUILD_LATER"
  MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
  MERGE_BUILD_CONFIG+=$'\nplan if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_NEXT" ]; then printf "%s\\n" "plan printed no verdict"; else printf "%s\\n" "ship-pr-merge-plan: nothing-owed"; fi'
  BUILD_PROBE_FULL_RED="$BUILD_LATER" BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" \
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 1 "full command refusal after plan no-verdict blocks the merge ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\nfull %s %s\nfull %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "the fallback ran full command against the refreshed candidate and base"
  assert_no_merge_call
}

test_a_second_refresh_after_recheck_still_falls_back_to_full_command() {
  reset
  moving_build_fixture compatible
  export BUILD_PROBE_THIRD="$BUILD_LAST"
  MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
  MERGE_BUILD_CONFIG+=$'\nplan if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_THIRD" ]; then exit 2; fi; printf "%s\\n" "ship-pr-merge-plan: nothing-owed"'
  BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST") \
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "second refresh fallback" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the second refresh falls back to full command ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\ncheap %s %s\nfull %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LAST" "$BUILD_HEAD")" \
    "first refresh used recheck and second refresh recovered the original full command"
  assert_eq "$(merge_calls)" 1 "only the final candidate reaches the merge call"
  assert_clone_untouched
}

test_a_refresh_cannot_waive_a_new_shared_base_failure() {
  local state="$TEST_ROOT/refreshed build state" kept original refreshed
  reset
  moving_build_fixture compatible
  MERGE_BUILD_CONFIG+=$'\nrecheck sh "$BUILD_PROBE" cheap'
  BUDGET_DIR="$state" BUILD_PROBE_RED="$BUILD_LATER" BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box \
    run_merge --override 'a failure established on the original base'
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "requiring a fresh override" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a shared failure on the refreshed base requires its own override ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "main at $BUILD_LATER alone fails the same way" "the failure is on the new base"
  assert_contains "$MERGE_STDERR" "--override covers only the initial build on base $BUILD_TIP" "the earlier base is named"
  assert_contains "$MERGE_STDERR" "--override reason for $BUILD_LATER" "the caller needs a reason for this failure"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$BUILD_HEAD"
  original=$(kept_build_log "$kept/$BUILD_TIP")
  refreshed=$(kept_build_log "$kept/$BUILD_LATER")
  assert_eq "$(cat "${original%.log}.status")" 0 "the retained initial candidate passed"
  assert_eq "$(cat "$refreshed")" "known baseline red" "the retained refresh log has the new failure"
  assert_eq "$(cat "${refreshed%.log}.status")" 1 "the retained refreshed candidate failed"
  assert_contains "$MERGE_STDERR" "$original" "the refusal names the original candidate's log"
  assert_contains "$MERGE_STDERR" "$refreshed" "the refusal names the refreshed candidate's log"
  assert_no_merge_call
}

test_a_second_refresh_refers_to_the_original_override_base() {
  reset
  moving_build_fixture compatible
  BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST")
  BUILD_PROBE_RED="$BUILD_LAST" FLEET_LOCAL_BOX=not-a-fleet-box run_merge --override 'a failure on the original base'
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "requiring a fresh override after the second refresh" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the original override cannot cover the second refresh ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "main at $BUILD_LAST alone fails the same way" "the last base got its own build"
  assert_contains "$MERGE_STDERR" "--override covers only the initial build on base $BUILD_TIP" "the original base is named"
  assert_no_merge_call
}

test_a_refresh_runs_the_new_candidates_plan_before_the_build() {
  local state="$TEST_ROOT/plan refresh state" kept original
  reset
  moving_build_fixture compatible
  export BUILD_PROBE_NEXT="$BUILD_LATER"
  MERGE_BUILD_CONFIG+=$'\nplan if [ "$SHIP_PR_MERGE_BASE_SHA" = "$BUILD_PROBE_NEXT" ]; then printf "%s\\n" "ship-pr-merge-plan: unadmitted runtest"; else printf "%s\\n" "ship-pr-merge-plan: nothing-owed"; fi'
  BUDGET_DIR="$state" BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "planning the refreshed candidate" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the new plan's unadmitted verdict refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "merged with ${BUILD_LATER:0:8} owes runtest" "the plan read the new base"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "full $BUILD_TIP $BUILD_HEAD" "the new candidate took no build slot"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$BUILD_HEAD"
  original=$(kept_build_log "$kept/$BUILD_TIP")
  assert_contains "$MERGE_STDERR" "$original" "the refusal names the original build log"
  assert_not_contains "$MERGE_STDERR" "$kept/$BUILD_LATER/build/" "the unbuilt candidate has no build log"
  assert_no_merge_call
}

test_a_base_that_moves_twice_by_disjoint_changes_is_rebuilt_and_merged() {
  reset
  moving_build_fixture compatible
  BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST")
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "refreshing after two moves" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the second disjoint move gets a verdict ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LAST" "$BUILD_HEAD")" \
    "the same head built against all three bases"
  assert_eq "$(merge_calls)" 1 "only the latest candidate reaches the merge call"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the call still pins the head"
  assert_clone_untouched
}

test_a_second_move_that_overlaps_the_pr_is_refused() {
  local replacement state="$TEST_ROOT/overlap refresh state" kept original refreshed
  reset
  moving_build_fixture compatible overlap
  # A replacement in the caller's clone would hide the overlap from a diff made there.
  replacement=$(build_git "$BUILD_WORK" commit-tree "${BUILD_LATER}^{tree}" -p "$BUILD_LATER" -m 'hide the last change')
  git -C "$BUILD_CLONE" fetch -q --no-write-fetch-head --refmap= "$BUILD_WORK" "$BUILD_LAST" "$replacement"
  git -C "$BUILD_CLONE" replace "$BUILD_LAST" "$replacement"
  BUILD_REFS=$(git -C "$BUILD_CLONE" for-each-ref --format='%(refname) %(objectname)')
  BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST")
  BUDGET_DIR="$state" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "rejecting a second move with overlap" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the overlap refuses even though the union merges textually ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "moved after refreshing the merge build ($BUILD_LATER -> $BUILD_LAST)" \
    "the refusal names the last built and newly observed bases"
  assert_contains "$MERGE_STDERR" "Second refresh rule: the base delta overlaps the PR at api.sh" \
    "the refusal names the overlap rule and file"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "$(printf 'full %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "the overlapping candidate never builds"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$BUILD_HEAD"
  original=$(kept_build_log "$kept/$BUILD_TIP")
  refreshed=$(kept_build_log "$kept/$BUILD_LATER")
  assert_contains "$MERGE_STDERR" "$original" "the overlap refusal names the original build log"
  assert_contains "$MERGE_STDERR" "$refreshed" "the overlap refusal names the refreshed build log"
  assert_no_merge_call
  assert_clone_untouched
}

test_a_base_that_outruns_the_refresh_limit_is_refused() {
  local state="$TEST_ROOT/refresh limit state" kept base log
  reset
  moving_build_fixture compatible
  BUILD_PROBE_MOVES=$(printf '%s %s\n' "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LATER" "$BUILD_LAST" "$BUILD_LAST" "$BUILD_NEXT")
  BUDGET_DIR="$state" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "bounding the refreshes" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a disjoint third move refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "moved after refreshing the merge build 2 times (refresh limit) ($BUILD_LAST -> $BUILD_NEXT)" \
    "the refusal names exhaustion and both bases"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" \
    "$(printf 'full %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LAST" "$BUILD_HEAD")" \
    "two refreshes ran"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$BUILD_HEAD"
  for base in "$BUILD_TIP" "$BUILD_LATER" "$BUILD_LAST"; do
    log=$(kept_build_log "$kept/$base")
    assert_eq "$(cat "${log%.log}.status")" 0 "the retained build for $base passed"
    assert_contains "$MERGE_STDERR" "$log" "the refusal names the retained log for $base"
  done
  assert_not_contains "$MERGE_STDERR" "$kept/$BUILD_NEXT/build/" "the final unbuilt tip has no build log"
  assert_no_merge_call
}

test_a_merge_takes_over_an_expired_lease_for_the_refresh() {
  reset
  moving_build_fixture compatible
  MERGE_BUILD_CONFIG+=$'\nlease fleet'
  export FLEET_ANCHOR=local FLEET_ANCHOR_STATE="$TEST_ROOT/lease-anchor"
  export BUILD_LEASE_RECORD="$FLEET_ANCHOR_STATE/merge-leases/owner-example/repo.lease"
  export BUILD_LEASE_PROBE="$TEST_ROOT/lease-probe"
  unset FLEET_REGISTRY_PIN
  mkdir -p "$(dirname "$BUILD_LEASE_RECORD")"
  printf '%s\t%s\t%s\n' 00000000000000000000000000000001 8 1 >"$BUILD_LEASE_RECORD"
  BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "refreshing under a lease" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the expired lease is taken over and the new candidate merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "took over the expired merge lease of $REPO#8" "the old holder is identified"
  assert_contains "$MERGE_STDERR" "$REPO#7: acquired merge lease on local" "the merge logs acquisition"
  assert_contains "$MERGE_STDERR" "$REPO#7: merge lease release acknowledged on local" "the merge logs acknowledged release"
  assert_eq "$(cat "$BUILD_LEASE_PROBE")" "$(printf '8\n7\n')" "the initial build is unleased and the refresh is leased"
  assert_eq "$(merge_calls)" 1 "the latest candidate reaches the merge call"
  [ ! -e "$BUILD_LEASE_RECORD" ] || bail "the merge lease survived the call"
  assert_clone_untouched
}

# Merge turns (#1921): with .github/ship-pr-merge-turns the lease is taken before the base is read,
# so the first build already runs under it, as does a refresh an outside push causes.
test_a_merge_turn_covers_the_first_build() {
  reset
  moving_build_fixture compatible
  MERGE_BUILD_CONFIG=$'command sh "$BUILD_PROBE" full\ninput *.sh\ntimeout 120'
  MERGE_TURNS=$'# taken in turn\nlease fleet'
  export FLEET_ANCHOR=local FLEET_ANCHOR_STATE="$TEST_ROOT/turn-anchor"
  export BUILD_LEASE_RECORD="$FLEET_ANCHOR_STATE/merge-leases/owner-example/repo.lease"
  export BUILD_LEASE_PROBE="$TEST_ROOT/turn-probe"
  unset FLEET_REGISTRY_PIN
  mkdir -p "$(dirname "$BUILD_LEASE_RECORD")"
  printf '%s\t%s\t%s\n' 00000000000000000000000000000001 8 1 >"$BUILD_LEASE_RECORD"
  BUILD_PROBE_MOVES="$BUILD_TIP $BUILD_LATER" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_local_anchor_refused "building in turn"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "a dead holder's turn is taken over and the merge lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "took over the expired merge lease of $REPO#8" "the dead holder is named"
  assert_eq "$(cat "$BUILD_LEASE_PROBE")" "$(printf '7\n7\n')" "the first build and the refresh both hold the lease"
  assert_eq "$(merge_calls)" 1 "one merge call follows"
  [ ! -e "$BUILD_LEASE_RECORD" ] || bail "the merge turn survived the call"
  assert_clone_untouched
}

test_a_merge_with_no_build_takes_its_turn_too() {
  reset
  build_fixture notes
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_TURNS='lease fleet'
  export FLEET_ANCHOR=local FLEET_ANCHOR_STATE="$TEST_ROOT/no-build-anchor"
  unset FLEET_REGISTRY_PIN
  run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_local_anchor_refused "taking a turn with no build"
  else
    assert_eq "$MERGE_RC" 0 "a merge that needs no build lands ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build" "nothing was built"
    assert_contains "$MERGE_STDERR" "$REPO#7: acquired merge lease on local" "it took its turn"
    assert_contains "$MERGE_STDERR" "$REPO#7: merge lease release acknowledged on local" "and gave it back"
  fi
  MERGE_TURNS='lease flet'
  run_merge
  assert_eq "$MERGE_RC" 2 "a misspelt turns file refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" ".github/ship-pr-merge-turns is not one \`lease fleet\` line" "naming the file"
  assert_no_merge_call
}

# The default anchor, reached over ssh: what a real merge does from a box that is not the anchor, and
# the only way a Windows one can take its turn (ludics#2135). The stub ssh stands ahead of the
# library's refusing one, answers the lease's three actions, and records each call's box and action
# and the script's first line, which names the state directory there. Under Git Bash the transport
# takes `ssh.cmd`. A merge that builds nothing lands; one whose build is refused -- on POSIX because
# it fails, under Windows by the platform -- merges nothing and gives its turn back.
test_a_merge_takes_its_turn_over_ssh_at_the_default_anchor() {
  local stub="$TEST_ROOT/ssh stub"
  unset FLEET_ANCHOR FLEET_ANCHOR_STATE ISSUE_WAVE_STATE FLEET_REGISTRY_PIN
  mkdir -p "$stub"
  {
    printf '%s\n' '#!/usr/bin/env bash'
    printf 'log=%q\n' "$stub"
    cat <<'STUB'
n=$#
# shellcheck disable=SC2206 # the far-side command, one word per word
far=(${!n})
printf '%s\n' "${*:n-1:1} ${far[3]} ${far[4]}" >>"$log/calls"
sed -n 1p >>"$log/scripts"
case "${far[3]}" in
take) printf 'taken\n' ;;
renew) printf 'renewed\n' ;;
release) printf 'released\n' ;;
*) exit 1 ;;
esac
STUB
  } >"$stub/ssh"
  chmod +x "$stub/ssh"
  printf '%s\r\n' '@echo off' 'bash "%~dp0ssh" %*' 'exit /b %errorlevel%' >"$stub/ssh.cmd"

  reset
  build_fixture notes
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_TURNS='lease fleet'
  PATH="$stub:$PATH" run_merge
  assert_eq "$MERGE_RC" 0 "a merge that needs no build lands ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build" "nothing was built"
  assert_contains "$MERGE_STDERR" "$REPO#7: acquired merge lease on mac-studio" "it took its turn at the default anchor"
  assert_contains "$MERGE_STDERR" "$REPO#7: merge lease release acknowledged on mac-studio" "and gave it back"
  assert_eq "$(merge_calls)" 1 "one merge call was made"
  assert_eq "$(uniq "$stub/calls")" \
    "$(printf 'mac-studio %s\n' "take $REPO" "renew $REPO" "release $REPO")" "the lease was taken, renewed and released"
  assert_eq "$(sort -u "$stub/scripts")" 'ANCHOR_STATE="$HOME"/.local/state/issue-wave' \
    "each script names the default state directory, expanded on the anchor"

  rm -f "$stub/calls"
  reset
  build_fixture clash
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_TURNS='lease fleet'
  PATH="$stub:$PATH" run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "building in turn"
  else
    assert_eq "$MERGE_RC" 1 "a build that fails refuses the merge ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED" "naming the failure"
    assert_no_merge_call
    assert_clone_untouched
  fi
  assert_contains "$MERGE_STDERR" "$REPO#7: merge lease release acknowledged on mac-studio" "the refused merge gives its turn back"
  # Its first and last calls: a slow build may renew between them.
  assert_eq "$(sed -n '1p;$p' "$stub/calls")" "$(printf 'mac-studio %s\n' "take $REPO" "release $REPO")" \
    "the lease was taken and released"
}

test_a_build_with_a_symbolic_initial_base_is_refused() {
  reset
  build_fixture compatible
  BASE_TIP=HEAD
  MERGE_BUILD_CONFIG=$'command true\ntrigger always'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "requiring an initial tip SHA" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 3 "a symbolic tip cannot identify the candidate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "no full commit SHA could be read for the tip of main" "the initial tip has no candidate SHA"
  assert_not_contains "$MERGE_STDOUT" "PASSED in" "the build did not run against a symbolic tip"
  assert_no_merge_call
}

test_a_build_with_an_unread_current_base_is_refused() {
  reset
  moving_build_fixture compatible
  BUILD_TIP_LATER=not-a-sha
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "requiring a live tip" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 3 "an invalid live-tip response leaves no verdict ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "The merge-build verdict applies only to $BUILD_TIP" "the diagnosis names the built base"
  assert_no_merge_call
}

test_a_build_cannot_authorize_a_retargeted_merge() {
  reset
  moving_build_fixture compatible
  BUILD_TARGET_LATER=release/next
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "detecting a retarget" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the changed target requires a fresh gate ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "retargeted from main at $BUILD_TIP to release/next" "both targets are named"
  assert_no_merge_call
}

test_a_build_cannot_authorize_a_head_lagging_its_live_ref() {
  reset
  moving_build_fixture compatible
  BRANCH_TIP_LATER=$BUILD_LATER
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "checking a late head push" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the final ref read refuses the new lag ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "stands at $BRANCH_TIP_LATER" "the actual source branch tip is named"
  assert_no_merge_call
}

test_a_build_with_a_present_head_ref_and_null_target_is_unread() {
  reset
  moving_build_fixture compatible
  BUILD_HEAD_TARGET_NULL=1
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "checking a head ref with no target" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 3 "a present ref with no target leaves its tip unread ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "the refs API answered no SHA" "the target SHA is missing"
  assert_no_merge_call
}

test_a_base_modified_merge_response_refreshes_the_next_attempt() {
  reset
  moving_build_fixture compatible
  BUILD_MOVE_ON_CALL=base-modified
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "refreshing before a merge retry" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the refreshed attempt is accepted ($MERGE_OUTPUT)"
  assert_eq "$(cat "$BUILD_PROBE_LOG")" "$(printf 'full %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
    "the retry built the live base"
  assert_eq "$(merge_calls)" 2 "the rejected attempt and the refreshed attempt"
}

test_a_gateway_refusal_never_resends_a_stale_build() {
  local state="$TEST_ROOT/gateway build state" kept original
  reset
  moving_build_fixture compatible
  retune API_ATTEMPTS=3
  BUILD_MOVE_ON_CALL=gateway
  BUDGET_DIR="$state" FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "checking a gateway resend" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a stale build cannot authorize a gateway resend ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "moved before a merge request could be resent ($BUILD_TIP -> $BUILD_LATER)" \
    "both bases are named"
  kept="$state/merge-builds/logs/${REPO/\//--}/7/$BUILD_HEAD"
  original=$(kept_build_log "$kept/$BUILD_TIP")
  assert_contains "$MERGE_STDERR" "$original" "the refusal names the retained build log"
  assert_not_contains "$MERGE_STDERR" "$kept/$BUILD_LATER/build/" "the live tip has no build log"
  assert_eq "$(merge_calls)" 1 "no write was resent"
}

test_a_gateway_resend_confirms_a_pr_merged_meanwhile() {
  reset
  moving_build_fixture compatible
  retune API_ATTEMPTS=3
  BUILD_MOVE_ON_CALL=gateway-merged
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "confirming a concurrent merge" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the landed head matches the gated head ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "the landing was confirmed"
  assert_eq "$(merge_calls)" 1 "the write was not resent"
}

test_a_refused_gateway_resend_confirms_a_pr_merged_meanwhile() {
  reset
  moving_build_fixture compatible
  retune API_ATTEMPTS=3
  BUILD_MOVE_ON_CALL=gateway-merged
  THREADS_JSON_LATER="[$(review_thread 4095865442 false)]"
  THREADS_LATER_AT=3  # after the read before the build and the one before the write
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "confirming a concurrent merge" "trigger always: every merge of this repository is built"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the gated head landed concurrently despite the open thread ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "the landing was confirmed"
  assert_eq "$(grep -c -x 'CALL merge-build-refs' "$CALLS_FILE")" 1 "the thread stopped the resend before the ref read"
  assert_eq "$(merge_calls)" 1 "the write was not resent"
}

test_a_failed_build_refresh_after_write_confirms_a_concurrent_landing() {
  local mode
  for mode in judged unjudged unmerged; do
    reset
    moving_build_fixture compatible
    BUILD_MOVE_ON_CALL=base-modified
    if [ "$mode" = judged ]; then
      ALREADY_MERGED=1
      MERGED_HEAD=$BUILD_HEAD
    elif [ "$mode" = unjudged ]; then
      ALREADY_MERGED=1
      MERGED_HEAD=landed-sha
    fi
    BUILD_PROBE_RED=$BUILD_LATER FLEET_LOCAL_BOX=not-a-fleet-box run_merge
    if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
      assert_posix_only_refusal "confirming after a failed refresh" "trigger always: every merge of this repository is built"
      return 0
    fi
    assert_eq "$(cat "$BUILD_PROBE_LOG")" \
      "$(printf 'full %s %s\n' "$BUILD_TIP" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD" "$BUILD_LATER" "$BUILD_HEAD")" \
      "the refresh build ran and failed on $BUILD_LATER ($mode)"
    assert_eq "$(fixture_call_total merge-state)" 1 "the failed refresh probed REST ($mode)"
    assert_eq "$(merge_calls)" 1 "only the first merge write was sent ($mode)"
    if [ "$mode" = judged ]; then
      assert_eq "$MERGE_RC" 0 "the judged head landed concurrently ($MERGE_OUTPUT)"
      assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "confirm read the landing"
    elif [ "$mode" = unjudged ]; then
      assert_eq "$MERGE_RC" 1 "an unjudged head landed concurrently ($MERGE_OUTPUT)"
      assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "confirm read the landing"
      assert_contains "$MERGE_STDERR" "MERGED at an UNJUDGED head landed-s (the gate judged ${BUILD_HEAD:0:8})" \
        "names the head mismatch"
      assert_contains "$MERGE_STDERR" "do NOT re-merge" "gives the landing instruction"
    else
      assert_eq "$MERGE_RC" 1 "an unmerged PR keeps the build refresh refusal ($MERGE_OUTPUT)"
      assert_contains "$MERGE_STDERR" "does not build" "preserves the build failure refusal"
      assert_not_contains "$MERGE_STDOUT" "merged=true" "did not claim a landing"
    fi
  done
}

# The base moved, and the paths both sides changed hold no build input: the config is read, nothing
# is built, and the merge proceeds. So with no path changed on both sides (the default trigger). With
# a side that changed nothing, no trigger can hold, and the config is not even read.
test_no_build_input_on_both_sides_builds_nothing() {
  reset
  build_fixture notes
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "no build input on both sides merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "CALL merge-build-config" "the config was read"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build — none of the 1 path(s) changed on both sides is a build input (*.sh)" \
    "and says why nothing was built"
  assert_not_contains "$MERGE_STDOUT" "building" "nothing was built"
  assert_contains "$MERGE_CALLS" "pr merge 7" "the merge is made"
  COMPARE_REVERSE=$(jq -cn '{behind_by:1, ahead_by:0, merge_base_commit:{sha:"merge-base"}, files:[{filename:"other.sh"}]}')
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "nothing changed on both sides merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build — no path changed on both sides (trigger same-input)" \
    "and says why nothing was built"
  COMPARE_REVERSE=$(jq -cn '{behind_by:1, ahead_by:0, merge_base_commit:{sha:"merge-base"}, files:[]}')
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "a base whose advance changed no path merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "CALL merge-build-config" "the config is read first: its trigger may be always"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build — the base changed no path since their merge base, so no build is possible (trigger same-input)" \
    "and under the default trigger nothing is built"
}

# `trigger always`: the merge build is the repository's merge gate, so it runs on every merge,
# whatever the two sides changed. The split fixture has no path changed on both sides, which the
# default trigger merges unbuilt (above). Then a base that has not moved at all: before this
# directive that merge read no config, so the build, a failing one and an unknown trigger word are
# each shown there.
test_trigger_always_builds_every_merge() {
  local why="trigger always: every merge of this repository is built" unmoved
  reset
  build_fixture split
  MERGE_BUILD_CONFIG=$'trigger always\n'"$MERGE_BUILD_SPLIT"
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge under trigger always" "$why"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the forced build refuses a clash no shared path shows ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: $why" "says why it builds"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED" "says the build failed"
  assert_no_merge_call
  assert_clone_untouched
  unmoved() { # <config>: the compatible fixture, its base where the PR branched from it
    reset
    build_fixture compatible
    BASE_TIP=$(git -C "$TEST_ROOT/build-compatible/work" merge-base "$BUILD_TIP" "$BUILD_HEAD")
    COMPARE_REVERSE=$(jq -cn '{behind_by:0, ahead_by:0, merge_base_commit:{sha:"merge-base"}, files:[]}')
    MERGE_BUILD_CONFIG=$1
    FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  }
  unmoved $'command sh ./api.sh\ntrigger always\ntimeout 120'
  assert_eq "$MERGE_RC" 0 "a base that has not moved is built too, and merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: $why" "says why it builds"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: PASSED" "and that the build passed"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the merge is bound to the gated head"
  assert_clone_untouched
  unmoved $'command sh ./api.sh; exit 3\ntrigger always\ntimeout 120'
  assert_eq "$MERGE_RC" 1 "a forced build that fails refuses the merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED (exit 3)" "naming the failure"
  assert_no_merge_call
  # The controls. The default trigger builds nothing there; a trigger word outside the three
  # refuses the merge, exit 2, and so does a comments line under always.
  unmoved "$MERGE_BUILD_SH"
  assert_eq "$MERGE_RC" 0 "the default trigger still merges an unmoved base unbuilt ($MERGE_OUTPUT)"
  assert_not_contains "$MERGE_STDOUT" "building" "nothing was built"
  unmoved $'command sh ./api.sh\ninput *.sh\ntrigger sometimes'
  assert_eq "$MERGE_RC" 2 "an unknown trigger word refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "trigger is none of \`same-input\`, \`any-input\`, \`always\`: trigger sometimes" "naming the line"
  assert_no_merge_call
  unmoved $'command sh ./api.sh\ntrigger always\ncomments *.sh'
  assert_eq "$MERGE_RC" 2 "a comments line under always refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "has \`trigger always\` and 1 \`comments\` line(s)" "saying why"
  assert_no_merge_call
}

# A clash across paths only ONE side changed (ludics-lite#635): the base renames hook() in api.sh,
# the PR calls hook from its new use.sh. The default trigger builds nothing and merges, as before;
# `trigger any-input` builds the merge commit, since each side changed a build input, and refuses it.
MERGE_BUILD_SPLIT=$'command for f in *.sh; do sh "$f" || exit 1; done\ninput *.sh\ntimeout 120'
test_any_input_catches_a_single_side_clash() {
  reset
  build_fixture split
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SPLIT
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "the default trigger merges a single-side clash unbuilt ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build — no path changed on both sides (trigger same-input)" \
    "and says why nothing was built"
  assert_contains "$MERGE_CALLS" "pr merge 7" "the merge is made"
  reset
  build_fixture split
  MERGE_BUILD_CONFIG=$'trigger any-input\n'"$MERGE_BUILD_SPLIT"
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  local why="build inputs changed on each side (trigger any-input): the PR's use.sh; the base's api.sh"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a single-side clash under trigger any-input" "$why"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "trigger any-input refuses a single-side clash ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: $why" "says why it builds"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED" "says the build failed"
  assert_contains "$MERGE_STDOUT" "hook" "the output names what does not resolve"
  assert_no_merge_call
  assert_clone_untouched
}

# #1218, THE PLAN: a `plan` line runs before the slot. A plan owing a run no record admits refuses
# the merge with its verdict, before the build's slot line and with nothing built; a plan whose
# owed run a record admits goes on to the build, which passes and merges. The build would pass in
# both (the compatible fixture), so only the plan can refuse.
MERGE_BUILD_PLANNED=$'command echo the build ran; sh ./api.sh\ninput *.sh\ntimeout 120\nplan-timeout 60\nplan echo "owed: the whole suite"; echo "ship-pr-merge-plan: '
test_a_plan_owing_an_unrecorded_run_is_refused_before_the_build() {
  reset
  build_fixture compatible
  MERGE_BUILD_CONFIG="${MERGE_BUILD_PLANNED}unadmitted runtest\""
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge whose plan owes an unrecorded run"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a plan owing an unrecorded run refuses the merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: its plan first, bare and before any slot, bound 60s" \
    "the plan runs first"
  assert_contains "$MERGE_STDOUT" "  | owed: the whole suite" "its output is shown"
  assert_contains "$MERGE_STDERR" "REFUSING to merge $REPO#7: the plan of ${BUILD_HEAD:0:8} merged with ${BUILD_TIP:0:8} owes runtest, and no" \
    "the refusal names what is owed"
  assert_contains "$MERGE_STDERR" "(ship-pr-merge-plan: unadmitted runtest)" "with the plan's verdict"
  assert_not_contains "$MERGE_STDOUT" "this box has no run-time slots" "the build never reached its slot"
  assert_not_contains "$MERGE_OUTPUT" "the build ran" "nothing was built"
  assert_no_merge_call
  assert_clone_untouched
}

test_a_plan_whose_owed_run_a_record_admits_goes_on_to_the_build() {
  reset
  build_fixture compatible
  MERGE_BUILD_CONFIG="${MERGE_BUILD_PLANNED}admitted runtest\""
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge whose plan a record admits"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "a plan a record admits goes on to the build, which merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: the plan owes runtest, and a record admits it" "says so"
  assert_contains "$MERGE_STDOUT" "bare (this box has no run-time slots)" "the build runs"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: PASSED" "and passes"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the merge is bound to the gated head"
  assert_clone_untouched
}

# The plan-only read judges the same candidate without the build or a PR read.
PLAN_ONLY_CONFIG="$MERGE_BUILD_SH"$'\nplan if test -f "$PLAN_RECORD"; then verdict=admitted; else verdict=unadmitted; fi; printf "%s\\n" "ship-pr-merge-plan: $verdict runtest"'

plan_only_fixture() {
  reset
  build_fixture compatible
  git -C "$BUILD_CLONE" fetch -q --no-tags --refmap= origin refs/pull/7/head refs/heads/main
}

read_plan_only() {
  run_dry --plan-only --base "$BUILD_TIP" --head "$BUILD_HEAD"
}

assert_plan_only_stopped_before_the_build() {
  assert_not_contains "$MERGE_OUTPUT" "this box has no run-time slots" "the build never reached its slot"
  assert_not_contains "$MERGE_OUTPUT" "PASSED" "the build never ran"
  assert_eq "$MERGE_CALLS" "CALL merge-build-config" "only the default branch's config was read"
  assert_clone_untouched
}

test_plan_only_reports_an_owed_unrecorded_run() {
  plan_only_fixture
  MERGE_BUILD_CONFIG=$PLAN_ONLY_CONFIG
  PLAN_RECORD="$TEST_ROOT/missing-record" read_plan_only
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_eq "$MERGE_RC" 2 "running the plan is POSIX-only ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "runs on POSIX hosts only" "the refusal says where the plan runs"
  else
    assert_eq "$MERGE_RC" 1 "the same unrecorded run would refuse the merge ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "(ship-pr-merge-plan: unadmitted runtest)" "the plan names what it owes"
    assert_contains "$MERGE_STDERR" "--base $BUILD_TIP is not one branch's name" "a refusal read at a SHA says the plan had no branch (#1958)"
  fi
  assert_plan_only_stopped_before_the_build
}

test_plan_only_reports_a_record_that_admits_the_run() {
  plan_only_fixture
  MERGE_BUILD_CONFIG=$PLAN_ONLY_CONFIG
  : >"$TEST_ROOT/plan-record"
  PLAN_RECORD="$TEST_ROOT/plan-record" read_plan_only
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_eq "$MERGE_RC" 2 "running the plan is POSIX-only ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "runs on POSIX hosts only" "the refusal says where the plan runs"
  else
    assert_eq "$MERGE_RC" 0 "the record admits the owed run in the plan ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "(ship-pr-merge-plan: admitted runtest)" "the plan names what was admitted"
  fi
  assert_plan_only_stopped_before_the_build
}

test_plan_only_reports_no_plan_when_the_config_has_no_plan_line() {
  plan_only_fixture
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  read_plan_only
  assert_eq "$MERGE_RC" 0 "a config without a plan line is a closed answer ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "no plan — no plan line" "the read names the absence of a plan"
  assert_plan_only_stopped_before_the_build
}

test_plan_only_reports_the_shared_no_verdict_reason() {
  plan_only_fixture
  MERGE_BUILD_CONFIG="$MERGE_BUILD_SH"$'\nplan printf "%s\\n" "ship-pr-merge-plan: unsupported"'
  read_plan_only
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_eq "$MERGE_RC" 2 "running the plan is POSIX-only ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "runs on POSIX hosts only" "the refusal says where the plan runs"
  else
    assert_eq "$MERGE_RC" 3 "a plan without a verdict is unresolved ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "the plan gave NO VERDICT" "a malformed line gave no verdict"
    assert_contains "$MERGE_STDERR" "none of the verdict shapes" "the read reports the same closed-list reason as merge"
  fi
  assert_plan_only_stopped_before_the_build
}

# #1963: the default branch's `recheck` command alone judges the merged tree, before the run the plan
# still finds owed; a config without one is a closed answer. The pair is `split`'s: the default
# trigger, under which merge builds nothing, does not hide the clash.
test_recheck_only_runs_the_default_branchs_recheck_command() {
  reset
  build_fixture split
  git -C "$BUILD_CLONE" fetch -q --no-tags --refmap= origin refs/pull/7/head refs/heads/main
  MERGE_BUILD_CONFIG="command echo the full command${PLAN_ONLY_CONFIG#*command sh ./api.sh}"$'\nrecheck for f in *.sh; do sh "$f" || exit 1; done'
  PLAN_RECORD="$TEST_ROOT/missing-record" run_dry --recheck-only --base "$BUILD_TIP" --head "$BUILD_HEAD"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_eq "$MERGE_RC" 2 "running the recheck is POSIX-only ($MERGE_OUTPUT)"
  else
    assert_eq "$MERGE_RC" 1 "the clash is refused ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "120s: for f in *.sh; do" "the recheck command ran"
    assert_not_contains "$MERGE_OUTPUT" "the full command" "the full command never ran"
    assert_contains "$MERGE_STDERR" "though each side is green on its own" "the clash is the merge's"
  fi
  assert_not_contains "$MERGE_OUTPUT" "ship-pr-merge-plan" "the plan never ran"
  assert_eq "$MERGE_CALLS" "CALL merge-build-config" "only the default branch's config was read"
  assert_clone_untouched
  MERGE_BUILD_CONFIG=$PLAN_ONLY_CONFIG
  run_dry --recheck-only --base "$BUILD_TIP" --head "$BUILD_HEAD"
  assert_eq "$MERGE_RC" 0 "a config without a recheck line is a closed answer ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "no recheck — no recheck line" "the read names the absence of a recheck"
}

# #860: a red the base's tip already has fails every merge build. The merge's build fails, the same
# command on the base alone fails the same way, and the merge is refused naming --override; under a
# cited --override it merges, announcing what it went over. One with a failure of its own beside
# that red (base-red-clash) is refused under the override too, the extra line shown.
MERGE_BUILD_RED=$'command sh ./api.sh; rc=$?; if grep -q red=1 api.sh; then echo "red: the scan fails"; exit 1; fi; exit $rc\ninput *.sh\ntimeout 120'
BASE_RED_WHY="base red, not this PR: the scan, red at the base's tip; owned by $REPO#1"
test_a_merge_build_failure_the_base_shares_merges_under_override() {
  reset
  build_fixture base-red
  MERGE_BUILD_CONFIG=$MERGE_BUILD_RED
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build the base's red fails"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "without --override a failure the base shares is refused ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED (exit 1)" "the merge's build failed"
  assert_contains "$MERGE_STDOUT" "red: the scan fails" "on the base's red"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: does the base share the failure? building main at ${BUILD_TIP:0:8} alone" \
    "the base alone was built"
  assert_contains "$MERGE_STDOUT" "main alone FAILED the same way (exit 1, every line of the merge's output in its own)" \
    "and failed the same way"
  assert_contains "$MERGE_STDERR" "the failure is the base's, not the merge's" "the refusal says whose failure it is"
  assert_contains "$MERGE_STDERR" "re-run merge with --override" "and names the flag"
  assert_no_merge_call
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --override "$BASE_RED_WHY"
  assert_eq "$MERGE_RC" 0 "under a cited --override it merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "OVERRIDE: merging $REPO#7 over a merge-build failure main at ${BUILD_TIP:0:8} alone shares" \
    "announcing what it went over"
  assert_contains "$MERGE_STDOUT" "$BASE_RED_WHY" "with the override's reason"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the merge is bound to the gated head"
  assert_clone_untouched
}

test_a_merge_build_with_a_failure_of_its_own_is_refused_under_override() {
  reset
  build_fixture base-red-clash
  MERGE_BUILD_CONFIG=$MERGE_BUILD_RED
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --override "$BASE_RED_WHY"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build failing beside the base's red"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "a failure beyond the base's is refused under --override ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "main alone FAILED (exit 1)" "the base alone failed too"
  assert_contains "$MERGE_STDOUT" "not the same way: 1 line(s) of the merge's output are not in main's" \
    "but not the same way"
  assert_contains "$MERGE_STDOUT" "  + " "the extra line is shown"
  assert_contains "$MERGE_STDOUT" "hook" "naming what does not resolve"
  assert_contains "$MERGE_STDERR" "--override goes over only a failure the base alone shares" \
    "the refusal says what the override covers"
  assert_not_contains "$MERGE_OUTPUT" "OVERRIDE: merging" "nothing is announced"
  assert_no_merge_call
  assert_clone_untouched
}

run_harness_failure_override() { # <extra line on merge, if any>
  reset
  build_fixture base-red
  export BUILD_HARNESS_PROBE="$TEST_ROOT/build-harness-probe.sh" BUILD_HARNESS_EXTRA="$1"
  cat >"$BUILD_HARNESS_PROBE" <<'EOF'
printf '%s\n' 'HARNESS tools/test-suite.sh (shell; bash 3.2 /bin/bash)'
if git diff --quiet HEAD^1 HEAD; then
  printf '%s\n' 'EXECUTION SLOT fixture: inside slot 1 of 4, held by an enclosing batch, for: sh ./api.sh' \
    '  real fleet run: /tmp/probe.base12/run-412; background record: /tmp/probe.base12/run-1' \
    'FAIL  shared check' '      tmp=/tmp/probe.base12 pid=412 slot=1'
else
  printf '%s\n' 'EXECUTION SLOT fixture: inside slot 2 of 4, held by an enclosing batch, for: sh ./api.sh' \
    '  real fleet run: /tmp/probe.head34/run-823; background record: /tmp/probe.head34/run-2' \
    'PASS  a check added by the PR' 'FAIL  shared check' '      tmp=/tmp/probe.head34 pid=823 slot=2'
  if [ -n "$BUILD_HARNESS_EXTRA" ]; then
    printf '%s\n' "$BUILD_HARNESS_EXTRA"
  fi
fi
printf '%s\n' 'HARNESS tools/test-suite.sh exit: 1'
exit 1
EOF
  MERGE_BUILD_CONFIG=$'command sh "$BUILD_HARNESS_PROBE"\ninput *.sh\ntimeout 120'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --override "$BASE_RED_WHY"
}

test_a_shared_harness_check_is_overridden_with_different_details_and_new_passes() {
  run_harness_failure_override ""
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build that fails a shared harness check"
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "the failing check identity is shared ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" 'every failing check and remaining comparison line' "the base comparison used failing identities"
  assert_contains "$MERGE_STDOUT" 'tmp=/tmp/probe.head34 pid=823 slot=2' "the detail is still visible in the build log"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the merge is bound to the gated head"
  assert_clone_untouched
}

test_an_extra_harness_check_is_refused_under_override() {
  run_harness_failure_override "FAIL  a check that fails only on the merge"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build with an extra failing harness check"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the merge has a failing check of its own ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "1 line(s) of the merge's failure evidence are not in main's" "one check differs"
  assert_contains "$MERGE_STDOUT" '  + FAIL  a check that fails only on the merge [HARNESS tools/test-suite.sh' "the new failure is named"
  assert_no_merge_call
  assert_clone_untouched
}

test_an_unrecognised_harness_line_is_compared_literally_under_override() {
  local refusal='EXECUTION SLOT REFUSED fixture: this batch runs inside slot 2 of 4, which an enclosing batch took as --cpu'
  run_harness_failure_override "      unfamiliar detail tmp=/tmp/probe.head34 pid=823 slot=2"$'\n'"$refusal"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build with an unfamiliar failure line"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "an extra detail line still needs a literal match ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "2 line(s) of the merge's failure evidence are not in main's" "the extra detail and refusal both differ"
  assert_contains "$MERGE_STDOUT" '  +       unfamiliar detail tmp=/tmp/probe.head34 pid=823 slot=2' "the unfamiliar line is shown verbatim"
  assert_contains "$MERGE_STDOUT" "  + $refusal" "the slot refusal is shown verbatim"
  assert_no_merge_call
  assert_clone_untouched
}

# #1382: two builds that fail with the same status and print nothing show no failure to go over.
test_a_silent_merge_build_is_refused_under_override() {
  reset
  build_fixture base-red
  MERGE_BUILD_CONFIG=$'command exit 1\ninput *.sh\ntimeout 120'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --override "$BASE_RED_WHY"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a silent merge build"
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "two empty logs are no shared failure under --override ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "not comparable: the merge's build and main's build alone printed no nonblank line" \
    "the silent builds are named"
  assert_contains "$MERGE_STDERR" "printed no nonblank line, so whether main shares the failure" "the refusal names the missing evidence"
  assert_contains "$MERGE_STDERR" "--override goes over only a failure both builds show" "and what the override covers"
  assert_not_contains "$MERGE_OUTPUT" "OVERRIDE: merging" "nothing is announced"
  assert_no_merge_call
  assert_clone_untouched
}

# #861: a build input both sides changed, one side in comments alone, under a `comments` glob: the
# merge proceeds with no build (the command would fail, so a merge proves none ran). The control:
# the base editing code there too, which builds. Under Windows both are the POSIX-only refusal:
# the comments are read from the fetched objects, inside the build's scratch.
MERGE_BUILD_COMMENTS=$'command echo the build ran; exit 1\ninput *.ml\ncomments *.ml\ntimeout 120'
test_a_comment_only_shared_change_merges_without_a_build() {
  reset
  build_fixture ml-comment
  MERGE_BUILD_CONFIG=$MERGE_BUILD_COMMENTS
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a comment-only shared change" '1 build input(s) changed on both sides: lib.ml'
    return 0
  fi
  assert_eq "$MERGE_RC" 0 "a comment-only shared change merges ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build — each of the 1 build input(s) changed on both sides (lib.ml) changed in comments only on one side (comments *.ml)" \
    "says why nothing was built"
  assert_not_contains "$MERGE_OUTPUT" "the build ran" "nothing was built"
  assert_contains "$MERGE_CALLS" "--match-head-commit $BUILD_HEAD " "the merge is bound to the gated head"
  assert_clone_untouched
}

test_a_code_change_on_both_sides_still_builds() {
  reset
  build_fixture ml-code
  MERGE_BUILD_CONFIG=$MERGE_BUILD_COMMENTS
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a code change on both sides" '1 build input(s) changed on both sides: lib.ml'
    return 0
  fi
  assert_eq "$MERGE_RC" 1 "the build ran and its failure refuses the merge ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: changed in code on both sides: lib.ml" "says why it builds"
  assert_contains "$MERGE_STDOUT" "the build ran" "and built"
  assert_no_merge_call
  assert_clone_untouched
}

# The config's post-merge command (#1864) runs once the PR is merged, at the commit GitHub reports,
# here after a merge that needed no build. Its failure is a warning beside the merge's exit 0.
test_a_landing_runs_the_configs_post_merge_command() {
  local work tree
  reset
  build_fixture notes
  work=$TEST_ROOT/build-notes/work
  tree=$(build_git "$work" merge-tree --write-tree "$BUILD_TIP" "$BUILD_HEAD")
  MERGED_COMMIT=$(build_git "$work" commit-tree "$tree" -p "$BUILD_TIP" -p "$BUILD_HEAD" -m landed)
  build_git "$work" push -q "$(git -C "$BUILD_CLONE" remote get-url origin)" "$MERGED_COMMIT:refs/heads/main"
  export POST_MERGE_LOG="$TEST_ROOT/post-merge"
  : >"$POST_MERGE_LOG"
  MERGE_BUILD_CONFIG=$'requires-grammar 5\ncommand sh ./api.sh\ninput *.sh\npost-merge printf "%s %s %s\\n" "$(git rev-parse HEAD)" "$SHIP_PR_MERGE_HEAD_SHA" "$SHIP_PR_MERGE_PR" >>"$POST_MERGE_LOG"; exit 3'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "a failed post-merge command leaves the merge's exit ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: no build" "no build was needed"
  assert_contains "$MERGE_STDOUT" "$REPO#7 merged=true state=MERGED" "the landing was confirmed"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_contains "$MERGE_STDERR" "post-merge command did not run: it needs a POSIX host" "Windows says it did not run"
  else
    assert_eq "$(cat "$POST_MERGE_LOG")" "$MERGED_COMMIT $BUILD_HEAD 7" "it ran once, at the merge commit, told the PR"
    assert_contains "$MERGE_STDERR" "WARNING: after the merge, $REPO#7's post-merge command FAILED (exit 3)" "and its failure is said"
  fi
  assert_clone_untouched
  # Another caller landed the PR before this one read the config: that copy is the one it runs.
  : >"$POST_MERGE_LOG"
  ALREADY_MERGED=1
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "a landing found at the gated head is merged ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "CALL no merge request: already merged" "by the other caller"
  [ "$MERGE_BUILD_RUNS" -eq 0 ] ||
    assert_eq "$(cat "$POST_MERGE_LOG")" "$MERGED_COMMIT $BUILD_HEAD 7" "and the config it read runs"
  ALREADY_MERGED=""
  # A merge the gate refuses runs nothing.
  : >"$POST_MERGE_LOG"
  FAIL_GRAPHQL=1
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 3 "unread threads refuse ($MERGE_OUTPUT)"
  assert_eq "$(cat "$POST_MERGE_LOG")" "" "nothing ran for a merge that was not made"
}

# A repository without the config keeps today's behaviour: the clash above merges unbuilt.
test_a_repository_without_the_config_builds_nothing() {
  reset
  build_fixture clash
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "no config: the merge proceeds as before ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "CALL merge-build-config" "the config was looked for"
  assert_not_contains "$MERGE_OUTPUT" "merge build" "and nothing was built"
  assert_eq "$(grep -c '^CALL live-base-tip$' "$CALLS_FILE")" 1 "only the existing drift read asks for the tip"
  assert_contains "$MERGE_CALLS" "pr merge 7" "the merge is made"
}

# A config that is not one, an unread config, and a merge that runs outside a clone each refuse
# before anything is built or merged.
test_an_unusable_merge_build_never_merges() {
  reset
  build_fixture clash
  MERGE_BUILD_CONFIG=$'command sh ./api.sh\ninputs *.sh'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 2 "a line outside the grammar refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "inputs *.sh" "naming the line"
  assert_no_merge_call
  # THE GRAMMAR FLOOR (#936): a config requiring a later grammar refuses on its floor, naming both
  # versions and the refresh, never the directive this reader cannot read.
  MERGE_BUILD_CONFIG=$'# later\nrequires-grammar 99\ncommand sh ./api.sh\nstop-grace 30'
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 2 "a config requiring a later grammar refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "requires ship-pr-merge-build grammar 99 (line 2), and this pr-review reads grammar" \
    "naming the floor and this reader's grammar"
  assert_contains "$MERGE_STDERR" ": refresh this box's skills checkout (fleet-worker.sh refresh <box>" "and the refresh"
  assert_not_contains "$MERGE_STDERR" "stop-grace" "and not the line past the floor"
  assert_not_contains "$MERGE_STDERR" "fix the file" "nor telling the project to fix a file it wrote right"
  assert_no_merge_call
  MERGE_BUILD_CONFIG=""
  MERGE_BUILD_CONFIG_FAIL=1
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 3 "an unread config is unknown ($MERGE_OUTPUT)"
  assert_no_merge_call
  MERGE_BUILD_CONFIG_FAIL=""
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_CWD=$TEST_ROOT
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    # The host refusal comes before the clone is looked for.
    assert_posix_only_refusal "a merge build outside a clone"
    return 0
  fi
  assert_eq "$MERGE_RC" 2 "a merge build outside a clone refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "Run merge from a clone of $REPO, or name one" \
    "and says where to run it, or how to name the clone"
  assert_contains "$MERGE_STDERR" "with -C <clone>" "naming -C"
  assert_no_merge_call
}

# merge --wait without -C, run from a directory that is no clone (#944): with the config on the
# default branch it is refused before the wait, exit 2, naming -C -- the conflict preflight (and so
# the gate behind it) never reached; with no config it waits and merges as before, and with an
# unread one it says so and waits, the build step's own read deciding after the wait (exit 3).
test_a_wait_from_no_clone_refuses_before_the_wait() {
  reset
  build_fixture clash
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_CWD=$TEST_ROOT
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --wait=60
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    # Not POSIX: nothing is read early, and the build step's host refusal comes first, as before.
    assert_posix_only_refusal "a merge build outside a clone under --wait"
  else
    assert_eq "$MERGE_RC" 2 "a --wait outside a clone of a building repository refuses ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDERR" "REFUSING to merge $REPO#7 before the wait: $REPO's .github/ship-pr-merge-build asks for a build" \
      "before the wait, saying why a clone is needed"
    assert_contains "$MERGE_STDERR" "or name one with -C <clone>" "naming -C"
    assert_contains "$MERGE_CALLS" "CALL merge-build-config" "the config was read"
    assert_not_contains "$MERGE_CALLS" "CALL mergeability" "the conflict preflight was never reached"
    assert_no_merge_call
  fi
  MERGE_BUILD_CONFIG=""
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --wait=60
  assert_eq "$MERGE_RC" 0 "no config: a --wait outside a clone merges as before ($MERGE_OUTPUT)"
  assert_contains "$MERGE_CALLS" "pr merge 7" "the merge is made"
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_BUILD_CONFIG_FAIL=1
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge --wait=60
  assert_eq "$MERGE_RC" 3 "an unread config is unknown after the wait, as before ($MERGE_OUTPUT)"
  if [ "$MERGE_BUILD_RUNS" -eq 1 ]; then
    assert_contains "$MERGE_STDERR" "could not be read before the wait" "and the early read says it did not answer"
    assert_contains "$MERGE_CALLS" "CALL mergeability" "the wait went on"
  fi
  assert_no_merge_call
}

# merge -C <clone> (ludics-lite#730): run from a directory that is no clone, it builds in the clone -C
# names, and refuses the clash as from inside it. -C naming no checkout is exit 2 before anything
# is read.
test_merge_builds_in_the_clone_c_names() {
  reset
  build_fixture clash
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_CWD=$TEST_ROOT
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge -C "$BUILD_CLONE"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build in the clone -C names"
  else
    assert_eq "$MERGE_RC" 1 "the clash is refused from outside the clone ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED" "built in the clone -C names"
    assert_no_merge_call
    assert_clone_untouched
  fi
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge -C "$TEST_ROOT"
  assert_eq "$MERGE_RC" 2 "-C naming no checkout refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "is not a directory inside a git checkout" "and says so"
  assert_eq "$MERGE_CALLS" "" "before anything is read"
}

# -C before the PR, as `git -C` takes it (wave-20261031 post-1-task-16, ahrefs/ocannl#1734): the
# same merge as with -C after it -- built in the clone -C names, the clash refused -- and not a
# refusal of the PR as an unknown option. The options before the PR are read as those after it:
# -C naming no checkout refuses before anything is read, and no PR at all is the usage.
test_merge_takes_c_before_the_pr() {
  reset
  build_fixture clash
  MERGE_BUILD_CONFIG=$MERGE_BUILD_SH
  MERGE_CWD=$TEST_ROOT
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge_argv -C "$BUILD_CLONE" "$REPO#7"
  assert_not_contains "$MERGE_OUTPUT" "unknown option" "-C before the PR is no unknown option ($MERGE_OUTPUT)"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_posix_only_refusal "a merge build in the clone -C names, -C first"
  else
    assert_eq "$MERGE_RC" 1 "the clash is refused, -C first ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "merge build $REPO#7: FAILED" "built in the clone -C names, -C first"
    assert_no_merge_call
    assert_clone_untouched
  fi
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge_argv -C "$TEST_ROOT" "$REPO#7" --wait=60
  assert_eq "$MERGE_RC" 2 "-C first naming no checkout refuses ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDERR" "is not a directory inside a git checkout" "and says so, -C first"
  assert_eq "$MERGE_CALLS" "" "before anything is read, -C first"
  run_merge_argv -C "$BUILD_CLONE"
  assert_eq "$MERGE_RC" 1 "-C with no PR after it is the usage ($MERGE_OUTPUT)"
  assert_contains "$MERGE_OUTPUT" "usage: merge <pr>" "and says so"
  assert_eq "$MERGE_CALLS" "" "with nothing read"
}

# A PR that adds the merge-build config is judged by the default branch's copy, not its own
# (ludics-lite#730, #738's case): with none there, the clash merges unbuilt, and merge says which
# copy judged it. The dry run (merge-build, #751) is the control: the PR's own copy refuses the same
# pair, and the default branch's (none) builds nothing.
test_a_pr_changing_the_config_is_told_which_copy_judged_it() {
  reset
  build_fixture config
  FLEET_LOCAL_BOX=not-a-fleet-box run_merge
  assert_eq "$MERGE_RC" 0 "the default branch has no config: the merge proceeds unbuilt ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "merge build $REPO#7: NOTE this PR changes .github/ship-pr-merge-build; this merge is judged by the copy on $REPO's default branch, never the PR's own (absent there: nothing is built)" \
    "the note names the copy that judged it"
  assert_contains "$MERGE_STDOUT" "merge-build --base $BUILD_TIP --head $BUILD_HEAD --config" \
    "and the dry run that shows the PR's own copy"
  assert_contains "$MERGE_CALLS" "pr merge 7" "the merge is made"
  git -C "$BUILD_CLONE" fetch -q origin refs/pull/7/head main
  git -C "$TEST_ROOT/build-config/work" show "$BUILD_HEAD:.github/ship-pr-merge-build" >"$TEST_ROOT/pr-config"
  run_dry --base "$BUILD_TIP" --head "$BUILD_HEAD" --config "$TEST_ROOT/pr-config"
  if [ "$MERGE_BUILD_RUNS" -eq 0 ]; then
    assert_eq "$MERGE_RC" 2 "the dry run is POSIX-only too ($MERGE_OUTPUT)"
  else
    assert_eq "$MERGE_RC" 1 "the PR's own copy refuses the pair ($MERGE_OUTPUT)"
    assert_contains "$MERGE_STDOUT" "1 build input(s) changed on both sides: api.sh" "for the clash"
    assert_contains "$MERGE_STDOUT" "FAILED" "with the build's output"
  fi
  assert_not_contains "$MERGE_CALLS" "CALL" "a dry run with --config reads nothing on GitHub"
  run_dry --base "$BUILD_TIP" --head "$BUILD_HEAD"
  assert_eq "$MERGE_RC" 0 "the default branch's copy (none) builds nothing ($MERGE_OUTPUT)"
  assert_contains "$MERGE_STDOUT" "no build — $REPO's default branch has no .github/ship-pr-merge-build" "and says so"
  assert_contains "$MERGE_CALLS" "CALL merge-build-config" "the default branch's copy was read"
}

# merge-build in the fixture's clone, as run_merge runs merge.
run_dry() {
  local rc
  fixture_call_reset
  : >"$CALLS_FILE"
  set +e
  (cd "$BUILD_CLONE" || exit 99; FLEET_LOCAL_BOX=not-a-fleet-box cmd_merge_build "$@") >"$OUT_FILE" 2>"$ERR_FILE"
  rc=$?
  set -e
  MERGE_STDOUT=$(cat "$OUT_FILE")
  MERGE_STDERR=$(cat "$ERR_FILE")
  MERGE_OUTPUT=$(cat "$OUT_FILE" "$ERR_FILE")
  MERGE_RC="$rc"
  MERGE_CALLS=$(cat "$CALLS_FILE")
}

tests=(
  test_a_refused_merge_call_is_the_scripts_only_without_forwarded_flags
  test_superseded_head_never_merges
  test_merge_binds_to_the_gated_head
  test_an_unread_advisory_list_never_merges
  test_forwarded_head_binding_is_refused
  test_require_green_refuses_green_by_skips_only
  test_require_green_refuses_auto
  test_require_green_disables_a_deferred_auto_merge
  test_require_green_refuses_a_merge_queue
  test_an_absent_head_merges_and_a_close_out_refuses_it
  test_an_absent_head_whose_push_does_not_read_is_not_merged
  test_a_runless_head_a_workflow_could_build_is_not_merged
  test_an_override_waits_for_a_check_still_running
  test_a_check_that_turns_red_during_the_wait_is_not_waived
  test_one_sentence_closing_two_issues_warns
  test_a_closing_keyword_in_a_quoted_or_fenced_line_warns
  test_a_negated_closing_mention_warns
  test_a_negated_closing_mention_in_a_commit_warns
  test_the_prescribed_shape_stays_silent
  test_an_unread_body_is_not_a_clean_body
  test_a_longer_fence_is_not_closed_by_an_inner_one
  test_a_period_ends_the_unit_with_no_abbreviation_guard
  test_the_reopen_remedy_does_not_hardcode_this_repo
  test_the_body_is_scanned_again_before_the_merge
  test_an_unchanged_body_is_not_reported_twice
  test_a_repository_name_may_lead_with_punctuation
  test_a_closing_fence_takes_no_info_string
  test_a_quote_nested_in_a_list_item_is_still_quoted
  test_a_closing_quote_still_ends_the_sentence
  test_a_url_fragment_is_not_an_issue_reference
  test_the_same_issue_named_twice_is_one_issue
  test_four_space_indentation_is_not_a_quote_or_a_fence
  test_hash_zero_is_not_an_issue_reference
  test_a_schemeless_link_is_not_an_issue_reference
  test_the_local_qualified_spelling_is_the_same_issue
  test_the_body_is_rescanned_before_a_retried_merge
  test_a_base_moved_during_the_call_is_not_a_head_move
  test_a_head_moved_during_the_call_is_refused
  test_an_ambiguous_failure_is_settled_by_reading_the_pr_back
  test_base_move_words_under_another_graphql_path_are_ambiguous
  test_head_move_words_under_another_graphql_path_are_ambiguous
  test_an_absent_verdict_rereads_its_base_before_the_call
  test_an_absent_base_that_moves_during_gateway_backoff_refuses_the_resend
  test_no_warning_when_the_base_is_not_the_default_branch
  test_an_unread_default_branch_is_not_an_inert_keyword
  test_a_repository_named_like_a_keyword_is_not_a_keyword
  test_reference_case_does_not_make_a_second_issue
  test_a_tab_after_spaces_is_still_code_indentation
  test_an_invalid_backtick_opener_opens_no_fence
  test_a_retarget_during_the_gate_is_seen
  test_an_unknown_comparison_names_its_cause
  test_a_link_destination_does_not_join_two_sentences
  test_an_added_plain_closes_line_is_not_an_unchanged_body
  test_a_query_string_hash_is_not_an_issue_reference
  test_a_retarget_off_the_default_branch_withdraws_the_warning
  test_a_titled_link_does_not_join_two_sentences
  test_a_schemeless_url_containing_a_delimiter_is_stripped
  test_a_non_ascii_word_is_not_a_keyword
  test_a_reference_style_link_does_not_join_two_sentences
  test_a_reference_needs_a_boundary_after_its_digits
  test_a_query_only_schemeless_url_is_stripped
  test_an_over_long_numeric_prefix_is_not_a_list_marker
  test_the_queue_is_read_after_the_body_scan
  test_an_indented_code_line_is_not_scanned_at_all
  test_a_list_marker_does_not_swallow_code_indentation
  test_a_port_in_a_schemeless_url_is_stripped
  test_a_clean_body_edited_to_another_clean_body_is_silent
  test_an_unchanged_body_still_reports_a_lost_comparison
  test_an_indented_delimiter_leaves_the_fence_open
  test_a_quoted_finding_claims_nothing_about_closing
  test_an_unchanged_quoted_only_body_keeps_notice_wording
  test_an_identifier_containing_a_keyword_is_not_a_keyword
  test_control_bytes_in_the_body_cannot_forge_the_warning
  test_an_edited_body_with_a_quoted_only_finding_keeps_notice_wording
  test_a_dotted_token_containing_a_keyword_is_not_a_keyword
  test_references_before_the_keyword_are_not_bound
  test_a_retarget_withdrawal_keeps_the_finding_register
  test_a_mixed_unchanged_body_confirms_each_class_in_its_own_terms
  test_a_dot_underscore_token_is_not_a_keyword
  test_an_indented_delimiter_inside_a_fence_is_content
  test_a_keyword_inside_a_url_path_is_not_a_directive
  test_the_deferred_merge_note_does_not_claim_an_unread_scan
  test_a_retarget_skip_clears_a_clean_earlier_scan
  test_an_open_review_thread_refuses_the_merge
  test_an_unread_thread_connection_refuses_as_transport
  test_a_thread_opened_between_merge_attempts_refuses_the_retry
  test_a_refused_close_out_retry_disarms_auto_merge
  test_a_refused_base_modified_retry_confirms_the_judged_head
  test_a_refused_base_modified_retry_reports_an_unjudged_landing
  test_a_refused_not_mergeable_retry_confirms_the_judged_head
  test_a_refused_not_mergeable_retry_reports_an_unjudged_landing
  test_a_refused_absent_regate_confirms_against_the_head_bound_to_the_write
  test_a_refused_absent_retry_limit_confirms_a_concurrent_landing
  test_a_thread_opened_during_gateway_backoff_refuses_the_resend
  test_a_clear_gateway_resend_repeats_the_attempt_reads_in_order
  test_a_blocking_checkpoint_with_no_confirm_refuses
  test_a_confirm_cleared_for_an_older_head_does_not_count
  test_a_blocking_confirm_at_the_head_refuses
  test_a_confirm_before_the_newest_at_open_does_not_count
  test_an_unreadable_checkpoint_verdict_refuses
  test_an_unreadable_checkpoint_heading_refuses
  test_a_confirm_clearing_the_head_merges
  test_a_pr_without_a_blocking_checkpoint_merges_as_before
  test_a_finding_after_the_confirm_holds_the_merge_until_it_is_answered
  test_an_unread_checkpoint_is_unknown_not_none
  test_the_checkpoint_is_read_before_every_merge_attempt
  test_an_override_posts_each_hold_it_goes_over
  test_a_hold_posted_during_a_gateway_backoff_refuses_the_resend
  test_a_checkpoint_page_that_is_no_comment_list_is_unknown
  test_over_checkpoint_posts_its_reason_before_the_merge_call
  test_a_blocking_measurement_checkpoint_refuses
  test_a_head_moved_past_clean_measurement_at_open_refuses
  test_a_head_moved_past_clean_measurement_confirm_refuses
  test_a_measurement_confirm_with_same_sha8_prefix_refuses
  test_an_ordinary_confirm_does_not_clear_measurement_checkpoint
  test_a_measurement_checkpoint_clears_exact_head_and_override_lands
  test_a_quoted_closing_sentence_in_a_commit_body_warns
  test_a_commit_closing_the_pr_own_issue_is_silent
  test_a_commit_message_is_read_as_written
  test_the_series_is_read_before_every_merge_attempt
  test_the_series_is_read_for_the_gated_head
  test_an_unread_or_partial_series_says_the_scan_did_not_run
  test_the_series_is_scanned_whatever_the_base
  test_the_series_is_scanned_whatever_the_merge_method
  test_a_deferred_merge_says_the_series_is_unbound
  test_an_override_is_a_reason_in_words
  test_an_unknown_merge_option_is_a_usage_error
  test_no_verdict_refuses_without_the_flag
  test_a_never_started_job_ends_the_wait_early_with_its_commands
  test_a_job_no_runner_took_is_rerun_once_and_merges
  test_a_cancelled_head_run_is_rerun_once
  test_a_cancelled_dispatch_run_is_not_rerun_and_override_waives_it
  test_a_run_cancelled_only_in_advisory_jobs_merges_unrerun
  test_a_merge_cancels_the_runs_its_gate_released_alone
  test_a_settled_red_is_rerun_once_with_rerun_failed_once
  test_an_unread_build_signal_never_merges
  test_not_mergeable_is_decided_by_the_mergeable_field
  test_graphqls_merge_conflicts_answer_is_a_conflict
  test_gh_preflight_policy_and_behind_answers_reread_mergeability
  test_conflict_answer_with_extra_words_is_ambiguous
  test_gh_preflight_conflict_line_with_a_suffix_is_ambiguous
  test_gh_preflight_policy_line_with_another_pr_is_ambiguous
  test_gh_preflight_behind_line_with_a_prefix_is_ambiguous
  test_a_pr_merged_elsewhere_at_an_unjudged_head_is_not_this_merge
  test_a_retry_onto_a_pr_merged_meanwhile_at_an_unjudged_head_is_not_this_merge
  test_a_pr_merged_elsewhere_at_the_judged_head_is_merged
  test_a_merged_head_that_did_not_read_is_unknown
  test_a_conflicting_pr_is_refused_before_the_wait
  test_a_jobless_wait_ends_on_a_conflict_and_only_on_one
  test_an_absent_head_that_conflicts_is_refused_as_a_conflict
  test_a_never_started_run_does_not_hold_a_head_a_later_run_judged
  test_a_reopened_pr_is_judged_by_its_new_run
  test_a_checks_wait_ends_on_a_stopped_run_nothing_reruns
  test_an_uncomputed_mergeability_is_read_again_never_judged
  test_an_unread_mergeability_neither_refuses_nor_clears
  test_a_wait_rides_out_failed_head_rereads
  test_a_wait_rides_out_failed_round_reads
  test_a_base_that_moves_during_every_call_stops_after_three
  test_an_absent_base_that_keeps_moving_stops_after_three_reads
  test_an_http_status_quoted_in_a_graphql_error_is_ambiguous
  test_a_successful_merge_call_with_an_unconfirmed_state_is_unknown
  test_a_deferred_close_out_that_cannot_be_disarmed_is_loud
  test_an_unread_merge_queue_refuses_a_close_out
  test_require_green_takes_a_waived_red
  test_a_merge_commit_that_does_not_build_is_refused
  test_a_merge_commit_that_builds_merges
  test_a_held_head_is_refused_before_its_turn_and_its_build
  test_a_verdict_that_turns_blocking_during_the_build_refuses
  test_over_checkpoint_posts_once_and_only_after_the_build
  test_an_open_thread_is_refused_before_its_turn_and_its_build
  test_owed_evidence_is_refused_before_its_turn_and_its_build
  test_a_thread_or_a_finding_posted_during_the_build_refuses
  test_hold_reads_that_fail_before_the_build_do_not_refuse_the_merge
  test_a_build_whose_base_moves_refreshes_with_the_full_command
  test_a_merge_the_prs_own_run_tested_is_not_built_again
  test_a_checkpoint_holds_a_merge_the_prs_own_run_tested
  test_a_base_that_moves_after_the_merge_ref_stood_in_is_rebuilt
  test_two_green_heads_cannot_land_a_union_that_fails_to_compile
  test_a_refresh_with_a_plan_verdict_and_no_override_runs_recheck
  test_a_merge_and_disjoint_recheck_pass_base_ref_and_refresh_to_plan_command_and_recheck
  test_a_refresh_after_override_falls_back_to_full_command
  test_a_refresh_after_plan_no_verdict_falls_back_to_full_command
  test_a_second_refresh_after_recheck_still_falls_back_to_full_command
  test_a_refresh_cannot_waive_a_new_shared_base_failure
  test_a_second_refresh_refers_to_the_original_override_base
  test_a_refresh_runs_the_new_candidates_plan_before_the_build
  test_a_base_that_moves_twice_by_disjoint_changes_is_rebuilt_and_merged
  test_a_second_move_that_overlaps_the_pr_is_refused
  test_a_base_that_outruns_the_refresh_limit_is_refused
  test_a_merge_takes_over_an_expired_lease_for_the_refresh
  test_a_merge_turn_covers_the_first_build
  test_a_merge_with_no_build_takes_its_turn_too
  test_a_merge_takes_its_turn_over_ssh_at_the_default_anchor
  test_a_build_with_a_symbolic_initial_base_is_refused
  test_a_build_with_an_unread_current_base_is_refused
  test_a_build_cannot_authorize_a_retargeted_merge
  test_a_build_cannot_authorize_a_head_lagging_its_live_ref
  test_a_build_with_a_present_head_ref_and_null_target_is_unread
  test_a_base_modified_merge_response_refreshes_the_next_attempt
  test_a_gateway_refusal_never_resends_a_stale_build
  test_a_gateway_resend_confirms_a_pr_merged_meanwhile
  test_a_refused_gateway_resend_confirms_a_pr_merged_meanwhile
  test_a_failed_build_refresh_after_write_confirms_a_concurrent_landing
  test_a_refused_gateway_resend_with_an_unanswered_probe_is_unknown
  test_no_build_input_on_both_sides_builds_nothing
  test_a_landing_runs_the_configs_post_merge_command
  test_a_repository_without_the_config_builds_nothing
  test_an_unusable_merge_build_never_merges
  test_any_input_catches_a_single_side_clash
  test_trigger_always_builds_every_merge
  test_a_plan_owing_an_unrecorded_run_is_refused_before_the_build
  test_a_plan_whose_owed_run_a_record_admits_goes_on_to_the_build
  test_plan_only_reports_an_owed_unrecorded_run
  test_plan_only_reports_a_record_that_admits_the_run
  test_plan_only_reports_no_plan_when_the_config_has_no_plan_line
  test_plan_only_reports_the_shared_no_verdict_reason
  test_recheck_only_runs_the_default_branchs_recheck_command
  test_a_merge_build_failure_the_base_shares_merges_under_override
  test_a_merge_build_with_a_failure_of_its_own_is_refused_under_override
  test_a_shared_harness_check_is_overridden_with_different_details_and_new_passes
  test_an_extra_harness_check_is_refused_under_override
  test_an_unrecognised_harness_line_is_compared_literally_under_override
  test_a_silent_merge_build_is_refused_under_override
  test_a_comment_only_shared_change_merges_without_a_build
  test_a_code_change_on_both_sides_still_builds
  test_a_wait_from_no_clone_refuses_before_the_wait
  test_merge_builds_in_the_clone_c_names
  test_merge_takes_c_before_the_pr
  test_a_pr_changing_the_config_is_told_which_copy_judged_it
  test_a_head_lagging_its_branch_is_refused_before_the_gate
  test_no_waiver_goes_over_a_lagging_head
  test_a_lag_starting_after_the_gate_is_refused_before_the_call
  test_a_lag_starting_during_a_wait_is_said_before_its_red
  test_a_tip_unread_at_the_last_read_refuses_with_exit_3
  test_a_tip_unread_only_at_the_last_read_refuses_too
  test_a_deleted_branch_is_refused_as_a_fact
  test_a_deleted_head_repository_is_refused_as_a_fact
  test_a_fork_prs_tip_is_read_on_the_fork
  test_the_tip_is_the_last_read_before_the_merge_call
  test_a_merged_prs_gone_branch_is_no_refusal
)

run_tests "${tests[@]}" -- "$@"
exit "$?"
}

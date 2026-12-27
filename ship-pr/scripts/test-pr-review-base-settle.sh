#!/usr/bin/env bash
# Focused fixture tests for the TIP'S OWN ABSENCE under `pr-review.sh base --wait`: the one
# absence that is not a race (ludics-lite#156, #163).
#
# The shape that blocked a wave's dispatch on 2026-09-15: the default branch's tip was a docs-only
# push, `ci` carries `paths-ignore: docs/**`, so no run for the tip was ever going to exist — and
# `base --wait` sat on it to its ceiling and refused, while the plain read settled for the older
# green on the same tip. The settle reads the workflow's own filter and the range the tip adds
# over the judged commit, commit by commit, and answers "a run cannot be created for this tip"
# — or refuses, which is what most of these cases pin: every way the recognition can be less than
# certain (a pattern it cannot translate, a range longer than the cap, a truncated commit list, a
# judged commit that is not an ancestor, a run that exists after all) must leave the wait waiting
# rather than hand out a green.
#
# The fixture transport is test-pr-review-base-lib.sh, shared with the red-report and verdict
# suites (ludics-lite#179). Two cases here are on the clock, and the idiom that keeps them honest
# — `spend_grace`, `at_round`, `rounds_polled`, a wait ended by an event under `EVENT_CEILING` —
# is written down in that file's header.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
# shellcheck source=test-pr-review-lib.sh
source "$SCRIPT_DIR/test-pr-review-lib.sh"
# shellcheck source=test-pr-review-base-lib.sh
source "$SCRIPT_DIR/test-pr-review-base-lib.sh"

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

# --- the tip's own absence, and the one absence that is not a race (ludics-lite#156) -----------
# The shape that blocked a wave's dispatch on 2026-09-15: the default branch's tip was a docs-only
# push, `ci` carries `paths-ignore: docs/**`, so no run for the tip was ever going to exist —
# and `base --wait` sat on it to its ceiling and refused, while the plain read settled for the
# older green on the same tip. Nothing here is about time: the workflow's own filter says a run
# cannot be created for this tip, so the wait has nothing to wait for and settles at once. The
# grace is left at its default so that only the recognition can end this wait.
test_a_paths_ignored_tip_settles_without_waiting_out_the_grace() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5001}]')")
  FILES_DEFAULT='[{"filename":"docs/agent-notes/build-and-test.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 0 "a tip whose whole diff is paths-ignored settles for the older verdict"
  assert_contains "$BASE_OUTPUT" "$REPO $BRANCH: green (tip ${SHA_C:0:8})" \
    "the settle answers about the tip it settled for"
  assert_contains "$BASE_OUTPUT" "every commit on the first-parent path from the judged commit up to the tip changes only paths within the paths-ignore of ci" \
    "the settle should say WHY no run is coming, not just that it waited"
  assert_contains "$BASE_OUTPUT" "(that verdict is about ${SHA_A:0:8}, not the tip ${SHA_C:0:8})" \
    "the older commit the verdict is really about stays named"
  assert_not_contains "$BASE_OUTPUT" "NO VERDICT" "this is a settled verdict, not a refusal"
  assert_contains "$(cat "$REQUEST_LOG")" "compare/$SHA_A...$SHA_C?per_page=" \
    "the range read is from the JUDGED commit to the tip"
  assert_contains "$(cat "$REQUEST_LOG")" "commits/$SHA_C" \
    "and each commit in that range is read for its own diff"
}

# The push shares its inputs with pull_request (#1859). Only the earlier commit
# in the second range touched one, and only under the old name of a rename.
test_snapshot_push_paths_alias() {
  reset_fixture
  WORKFLOW_YAML='on:
  pull_request:
    paths: &lean-inputs
      - "lean/**"
      # A second input outside the directory.
      - "notes/proof.lean"
  push:
    branches: [main]
    paths: *lean-inputs'
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5001}]')")
  COMPARE_COMMITS=$(jq -cn --arg b "$SHA_B" --arg c "$SHA_C" '[$b, $c]')
  FILES_b='[{"filename":"src/main.ml"}]'
  FILES_c='[{"filename":"docs/notes.md"}]'
  run_base --snapshot
  assert_eq "$BASE_RC" 0 "a snapshot settles without waiting for the grace"
  assert_contains "$BASE_OUTPUT" "outside the paths filter of ci" "the positive proof is named"
  assert_contains "$BASE_OUTPUT" "that verdict is about ${SHA_A:0:8}" "the older verdict stays visible"
  FILES_b='[{"filename":"docs/proof.lean","previous_filename":"notes/proof.lean"}]'
  run_base --snapshot
  assert_eq "$BASE_RC" 4 "a matching path anywhere in the range needs its run"
  assert_contains "$BASE_OUTPUT" "NO VERDICT for the tip" "absence remains unproven"
}

test_snapshot_unsupported_push_paths() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5001}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  WORKFLOW_YAML='on:
  push:
    paths: ["lean/**", "src/?.ml"]'
  run_base --snapshot
  assert_eq "$BASE_RC" 4 "an unsupported pattern beside a non-match cannot prove absence"
  assert_contains "$BASE_OUTPUT" "unsupported paths pattern" "the pattern refusal is visible"
}

# The recognition is about the WHOLE diff: one path the filter does not cover and a run is coming
# after all. Then the only thing that can settle this wait is the grace, which is left at its
# default here — so the wait runs to its ceiling and refuses, as it must.
test_a_tip_that_changed_a_source_file_is_not_recognized() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5002}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"},{"filename":"src/main.ml"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a diff the filter does not cover is a tip whose run is still coming"
  assert_contains "$BASE_OUTPUT" "NO VERDICT for the tip ${SHA_C:0:8}" \
    "an unrecognized tip keeps the refusal"
  assert_not_contains "$BASE_OUTPUT" "paths-ignore of" "nothing was recognized here"
  # The three reads are per workflow, judged commit and tip — not per round.
  assert_eq "$(grep -c "contents/" "$REQUEST_LOG")" 1 \
    "the workflow file should be read once, not once per round"
}

# A commit's changed files are PAGINATED — 300 to a default page, a rel=next link past it — so an
# unpaginated read of a wide commit answers with one page of ignored paths and hides the source
# file behind them (ludics-lite#163 review, round 2; the live paging is pinned by
# pr-review-api-contract.sh, ludics-lite#177). The read asks for every page, and a list of 3,000 —
# the most GitHub serves — is refused as possibly truncated, by the commit's name (ludics#2111).
test_a_commits_files_are_read_whole() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5101}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 0 "the ordinary docs-only tip still settles"
  assert_contains "$(cat "$PAGINATE_LOG")" "commits/$SHA_C" \
    "the commit's files must be read across every page, not one default page"
  # ... and so does a wide one, up to the 3,000 files where GitHub may have cut its list.
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5103}]')")
  FILES_DEFAULT=$(jq -cn '[range(2999) | {filename: ("docs/f" + (. | tostring) + ".md")}]')
  run_base --wait=2
  assert_eq "$BASE_RC" 0 "a list of 2,999 files is whole"
  assert_contains "$BASE_OUTPUT" "within the paths-ignore of" "and proves the range"
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5102}]')")
  FILES_DEFAULT=$(jq -cn '[range(3000) | {filename: ("docs/f" + (. | tostring) + ".md")}]')
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a file list of 3,000 may be truncated, and truncated is not evidence"
  assert_contains "$BASE_OUTPUT" "${SHA_C:0:8} changed 3000 files or more" "the commit that stopped the proof is named"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
}

# The filter is read at the TIP, but a mid-range push was judged by the workflow file as it stood
# then: a filter the tip widened would explain away a run the older file had already asked for
# (ludics-lite#163 review, round 2). So no commit in the range may touch that workflow's file — then
# the one filter read is the one that applied to every push in it.
test_a_workflow_file_touched_inside_the_range_is_not_recognized() {
  reset_fixture
  # A filter that ignores the workflow directory too, so that nothing BUT the moved-filter check
  # can refuse this range: the commit changing ci.yml is itself covered by the patterns.
  WORKFLOW_YAML='on:
  push:
    paths-ignore:
      - "docs/**"
      - ".github/workflows/**"
'
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5111}]')")
  COMPARE_COMMITS=$(jq -cn --arg b "$SHA_B" --arg c "$SHA_C" '[$b, $c]')
  FILES_b='[{"filename":".github/workflows/ci.yml"}]' # the commit that widened the filter
  FILES_c='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a filter that moved mid-range is not one filter"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
  assert_contains "$BASE_OUTPUT" \
    "path-filter proof for ci not attempted: .github/workflows/ci.yml changed at ${SHA_B:0:8}" \
    "the refusal names the workflow, its file and the commit"
  # Another workflow's file is a path like any other, and this filter covers it (#1951) -- unless
  # that workflow may owe the tip a push run this read does not judge, as one the list lacks may.
  WORKFLOW_DIR='[{"type":"file","path":".github/workflows/ci.yml"},{"type":"file","path":".github/workflows/other.yml"}]'
  FILES_b='[{"filename":".github/workflows/other.yml"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "an unlisted workflow at the tip may still start a run"
  assert_contains "$BASE_OUTPUT" \
    ".github/workflows/other.yml changed at ${SHA_B:0:8}, and its push runs are not judged here" "and is named"
  WORKFLOWS_JSON=$(workflows_json '[{"id":1,"name":"ci"},
    {"id":2,"name":"other","path":".github/workflows/other.yml","state":"disabled_manually"}]')
  run_base --wait=2
  assert_eq "$BASE_RC" 0 "another workflow's edit does not move this filter"
  assert_contains "$BASE_OUTPUT" "within the paths-ignore of ci" "so the recognition stands"
}

# The counterexample that makes this a per-COMMIT question (ludics-lite#163 review, round 1): a
# path filter is evaluated per PUSH, over that push's own before/after diff, so a range whose
# CUMULATIVE diff nets out to docs can still contain a push that touched source — here a commit
# that changes src/main.ml, a later one that reverts it, and a docs commit on top. The net diff of
# the whole range is one doc; every push in it that carried src/main.ml would get a run.
test_a_source_change_reverted_inside_the_range_is_not_recognized() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5071}]')")
  COMPARE_COMMITS=$(jq -cn --arg z "$SHA_0" --arg b "$SHA_B" --arg c "$SHA_C" '[$z, $b, $c]')
  FILES_0='[{"filename":"src/main.ml"}]'                # changed source
  FILES_b='[{"filename":"src/main.ml"}]'                # ... and reverted it
  FILES_c='[{"filename":"docs/notes.md"}]'              # the tip itself is docs-only
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a commit that touched source is a run on its way, whatever the range nets to"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
  assert_contains "$(cat "$REQUEST_LOG")" "commits/$SHA_B" \
    "the walk has to reach the intervening commit, not stop at a clean tip"
}

# After a force-push the judged commit is not an ancestor of the tip at all: the three-dot range
# describes the tip side of a fork, and the deletions the push carried are nowhere in it
# (ludics-lite#163 review, round 3). `behind_by` is what says so.
test_a_judged_commit_that_is_not_an_ancestor_is_not_recognized() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5121}]')")
  COMPARE_BEHIND=2 # the judged commit carries two commits the tip does not
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a fork is not a range this recognition can read"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
}

# A commit's file list is its diff against its FIRST parent, so only the first-parent chain is a
# path those diffs describe. A merge reached through its second parent hides, behind a docs-only
# first-parent diff, every source change the push carried from the judged tip — so the walk has to
# reach the judged commit by first parents or refuse (ludics-lite#163 review, round 3).
test_a_merge_reached_through_its_second_parent_is_not_recognized() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5131}]')")
  # The tip is a merge whose FIRST parent is an older commit outside the range; the judged commit
  # is its second parent, which is how it entered the range at all.
  COMPARE_PARENTS=$(jq -cn --arg z "$SHA_0" '[$z]')
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a first-parent diff does not describe a path that is not first-parent"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
}

# The cap bounds the commit reads one walk spends, and a walk it stops says so and explains no
# absence (#1950). Every commit here is docs-only, so nothing but the cap refuses it, and a cap that
# holds the whole range recognizes it.
test_a_walk_past_the_read_cap_is_not_recognized() {
  local sha_1=1111111111111111111111111111111111111111
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5081}]')")
  COMPARE_COMMITS=$(jq -cn --arg o "$sha_1" --arg b "$SHA_B" --arg c "$SHA_C" '[$o, $b, $c]')
  META_1=$(jq -cn --arg p "$SHA_A" '{parents: [{sha: $p}]}')
  META_b=$(jq -cn --arg p "$sha_1" '{parents: [{sha: $p}]}')
  META_c=$(jq -cn --arg p "$SHA_B" '{parents: [{sha: $p}]}')
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  retune IGNORE_MAX_COMMITS=1
  run_base --wait=0 --snapshot
  assert_eq "$BASE_RC" 4 "a walk the cap stopped explains no absence"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
  assert_contains "$BASE_OUTPUT" \
    "path-filter proof for ci not attempted: the cap of 1 commit reads (LUDICS_PR_IGNORE_MAX_COMMITS) stopped it at ${SHA_B:0:8}, in a range of 3 commits; reading again resumes from the commits cached so far; the proven workflow's next push run, or a full manual run of it, clears this" \
    "the refusal names the workflow, the cap, the commit it stopped at and what clears it"
  assert_eq "$(grep -c "commits/$SHA_B" "$REQUEST_LOG")" 0 "and it spends no read past the cap"
  retune IGNORE_MAX_COMMITS=3
  run_base --wait=0 --snapshot
  assert_eq "$BASE_RC" 0 "the same range within the cap is recognized"
  assert_contains "$BASE_OUTPUT" "within the paths-ignore of ci" "and says why no run is coming"
}

# A commit list the answer truncated is not evidence about the range either: the total says one
# thing and the rows another. The recognition then goes by each commit's own first parent, and the
# commits here name none.
test_a_truncated_commit_list_is_not_recognized() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5091}]')")
  COMPARE_TOTAL=5 # the list below carries one
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a range only partly in hand explains no absence"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
}

# A pattern the translation does not carry fails the WHOLE question rather than just itself: with
# `!docs/keep.md` in the filter, "the other pattern covered everything" is not an answer about a
# filter half of which was not read.
test_an_untranslatable_pattern_refuses_the_recognition() {
  reset_fixture
  WORKFLOW_YAML='on:
  push:
    paths-ignore: ["docs/**", "!docs/keep.md"]
'
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5003}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a filter that was not fully read cannot explain an absence"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
}

# A workflow file the narrow parser cannot read (`on: [push]` names no filter at all) is refused
# the same way: a refusal costs the grace, which is the settle that was already there.
test_a_workflow_file_without_a_filter_refuses_the_recognition() {
  reset_fixture
  WORKFLOW_YAML='on: [push]
jobs:
  build:
    runs-on: ubuntu-latest
'
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5004}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a workflow whose push filter cannot be read explains no absence"
  assert_not_contains "$BASE_OUTPUT" "within the paths-ignore of" "no recognition may be claimed"
  assert_eq "$(grep -c "compare/" "$REQUEST_LOG")" 0 \
    "with no filter in hand there is nothing to compare the tip against"
}

# A run in flight ANYWHERE on this branch is judging a tree the tip contains, so the older green
# under it is not an all-clear for the tip: settling there hands out a verdict for a tree whose
# own run is minutes from answering (ludics-lite#163 review, round 1). Waiting also does BETTER
# than settling — when that run lands, its commit is what the tip's absence then trails.
test_a_run_in_flight_on_the_branch_keeps_the_wait() {
  reset_fixture
  retune ABSENT_GRACE=0
  RUNS_1=$(runs_json 1 "$(jq -cn --arg b "$SHA_B" --arg a "$SHA_A" \
    '[{status:"in_progress", conclusion:null, head_sha:$b, id:5011},
      {conclusion:"success", head_sha:$a, id:5010}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]' # would be recognized with nothing in flight
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "an unfinished run on the branch is a verdict still coming"
  assert_contains "$BASE_OUTPUT" "NO VERDICT for the tip ${SHA_C:0:8}" "the refusal stands"
  assert_contains "$BASE_OUTPUT" "(ci is running now at ${SHA_B:0:8})" \
    "the run being waited for should be named"
  assert_eq "$(grep -c "compare/" "$REQUEST_LOG")" 0 \
    "with a verdict in flight there is nothing for the filter to explain"
}

# The grace is a clock about the TIP, and it starts when the tip is first read — not when that
# round's last answer comes back. Re-stamping it on the first round spends the round's own API
# latency out of the grace, and `--wait=301` over a 300s grace then reaches its ceiling a few
# seconds before the clock it was sized against, every time: #156's dispatch refusal. The first
# read here is slow on purpose, which is what an API round is.
test_the_grace_runs_from_the_first_read_of_the_tip() {
  reset_fixture
  retune ABSENT_GRACE=3 CHECKS_INTERVAL=1
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5051}]')")
  FILES_DEFAULT='[{"filename":"src/main.ml"}]' # unrecognized: only the clock can settle this
  # The round's own reads take 3s, the grace is 3s and the ceiling 4s: measured from the first
  # READ the grace expires inside the wait, measured from the round's last answer it cannot.
  spend_grace 3
  run_base --wait=4
  assert_eq "$BASE_RC" 0 "the grace should expire inside a wait sized against it"
  assert_contains "$BASE_OUTPUT" "$REPO $BRANCH: green (tip ${SHA_C:0:8})" \
    "the settle is for the verdicts in hand"
  assert_contains "$BASE_OUTPUT" "no run for the tip appeared" "the note should say what was waited for"
}

# --- the ceiling's own arithmetic (ludics-lite#175) --------------------------------------------
# The grace is tested ONCE PER ROUND, after that round's own API calls. A ceiling between the grace and
# one poll interval past it leaves less than one interval of margin, and a tip that MOVED restamps the
# grace from its own clock, which can use that up. `--wait=301` over a 300s grace is that number, and it
# is what the wave gate spelled until #175.
#
# It is a WARNING and not a refusal, which review round 8 is the reason for: such a wait can still
# settle, and refusing it would turn a caller that has always worked into a usage error. The line names
# both knobs and the ceiling with a whole interval of margin.
test_a_wait_inside_the_graces_own_round_is_warned_about() {
  reset_fixture
  retune ABSENT_GRACE=3 CHECKS_INTERVAL=2
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5071}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]' # recognized, so the case is about the line only
  run_base --wait=4
  assert_eq "$BASE_RC" 0 "the wait runs: this is a warning, not a usage error"
  assert_contains "$BASE_OUTPUT" "--wait=4 is inside the 3s absence grace's own round" \
    "the line should name the ceiling and the grace it sits inside"
  assert_contains "$BASE_OUTPUT" "SHIP_PR_CHECKS_INTERVAL=2" "and the interval that makes the round"
  assert_contains "$BASE_OUTPUT" "--wait=5 or more" "and the ceiling with a whole interval of margin"
  assert_contains "$BASE_OUTPUT" "$REPO $BRANCH: green (tip ${SHA_C:0:8})" "and it still answers"
}

# One whole round of margin: an ordinary wait, and no line.
test_a_wait_of_one_round_over_the_grace_is_not_warned_about() {
  reset_fixture
  retune ABSENT_GRACE=3 CHECKS_INTERVAL=2
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5072}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=5
  assert_eq "$BASE_RC" 0 "grace plus one round is the derived ceiling"
  assert_not_contains "$BASE_OUTPUT" "absence grace's own round" "and carries no warning"
}

# A ceiling at or BELOW the grace is a different thing entirely: a bounded peek — "tell me what you
# have within N seconds" — which cannot settle an absence and says so, exit 4. Every case in this
# suite that reads a refusal at the ceiling asks exactly that, so it is neither refused nor warned
# about.
test_a_wait_inside_the_grace_is_a_bounded_peek() {
  reset_fixture
  retune ABSENT_GRACE=300 CHECKS_INTERVAL=60
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5081}]')")
  FILES_DEFAULT='[{"filename":"src/main.ml"}]' # unrecognized: only the clock could settle this
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a wait shorter than the grace reports no verdict"
  assert_contains "$BASE_OUTPUT" "NO VERDICT for the tip ${SHA_C:0:8}" "and says so about the tip"
  assert_not_contains "$BASE_OUTPUT" "absence grace's own round" "and is not warned about"
}

# A ZERO grace is outside the question: with nothing to outlive, the absence is eligible to settle
# on the first round, so every positive ceiling reaches it.
test_a_zero_grace_is_never_warned_about() {
  reset_fixture
  retune ABSENT_GRACE=0 CHECKS_INTERVAL=60
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5091}]')")
  FILES_DEFAULT='[{"filename":"src/main.ml"}]' # unrecognized: the zero grace is what settles it
  run_base --wait=30
  assert_eq "$BASE_RC" 0 "a wait shorter than one interval is fine when there is no grace"
  assert_not_contains "$BASE_OUTPUT" "absence grace's own round" "and nothing is said about it"
}

# A listed workflow with NO push run on this branch at all is not in the fold, so no filter of its
# was read: it may be dispatch- or schedule-only, or a workflow the tip itself just added whose
# first run is on its way. One workflow's docs-only diff cannot speak for it, so the FAST settle
# has to hold — and the grace, which is exactly that newcomer's creation window, still settles.
test_a_workflow_with_no_run_history_holds_the_fast_settle() {
  reset_fixture
  WORKFLOWS_JSON=$(workflows_json '[{"id":1,"name":"ci"},{"id":2,"name":"fresh"}]')
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5061}]')")
  RUNS_2=$(jq -cn '{workflow_runs: []}')
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a filter nobody read cannot be settled over"
  assert_contains "$BASE_OUTPUT" "NO VERDICT for the tip ${SHA_C:0:8}" "the refusal stands"
  # ... and the grace, which is the newcomer's own creation window, settles it as it always did.
  reset_fixture
  retune ABSENT_GRACE=0
  WORKFLOWS_JSON=$(workflows_json '[{"id":1,"name":"ci"},{"id":2,"name":"fresh"}]')
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5062}]')")
  RUNS_2=$(jq -cn '{workflow_runs: []}')
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 0 "the grace is the newcomer's creation window, and it still settles"
  assert_contains "$BASE_OUTPUT" "$REPO $BRANCH: green (tip ${SHA_C:0:8})" \
    "a repository carrying a dispatch-only workflow must not park on it forever"
}

# What a run FOR THE TIP means, in both of its shapes: it exists, so no filter explains it, and
# only that run can answer. In flight, the wait waits — past any grace, and without spending a
# read on a recognition that could not apply.
test_a_run_in_flight_at_the_tip_keeps_the_refusal() {
  reset_fixture
  retune ABSENT_GRACE=0
  RUNS_1=$(runs_json 1 "$(jq -cn --arg c "$SHA_C" --arg a "$SHA_A" \
    '[{status:"in_progress", conclusion:null, head_sha:$c, id:5021},
      {conclusion:"success", head_sha:$a, id:5020}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]' # would be recognized if the tip had no run
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a run judging the tip is the answer to wait for"
  assert_contains "$BASE_OUTPUT" "NO VERDICT for the tip ${SHA_C:0:8}" "the refusal stands"
  assert_eq "$(grep -c "compare/" "$REQUEST_LOG")" 0 \
    "an existing run is not an absence: nothing to recognize, and no read to spend on it"
}

# Stopped, the wait allows the grace for a superseding run to be created and then says the verdict
# is NONE — a cancelled run judged nothing, so it is neither absence nor an all-clear.
test_a_stopped_run_at_the_tip_is_no_verdict_not_an_absence() {
  reset_fixture
  retune ABSENT_GRACE=0
  RUNS_1=$(runs_json 1 "$(jq -cn --arg c "$SHA_C" --arg a "$SHA_A" \
    '[{conclusion:"cancelled", head_sha:$c, id:5031}, {conclusion:"success", head_sha:$a, id:5030}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  run_base --wait=2
  assert_eq "$BASE_RC" 4 "a stopped run at the tip is not an absence any filter explains"
  assert_contains "$BASE_OUTPUT" "stopped-not-judged and no replacement appeared" \
    "the report should say the workflow wants re-running"
  assert_eq "$(grep -c "compare/" "$REQUEST_LOG")" 0 "a run that existed is not a paths-ignore tip"
}

# This settle accepts a verdict about an OLDER commit, so the tip it settles for has to still be
# the tip: a push landing between the round's tip read and the settle would otherwise be answered
# with a green from two commits back. The branch moves right after the round's own read here, so
# the first tip is never settled for — the successor is judged on its own, on round two, which is
# what ends the wait: the ceiling is a safety net, since a ceiling sized to land after round one
# can land inside it on a slow runner, and the headline is then round one's (ludics-lite#375).
test_the_settle_reconfirms_the_tip_before_it_accepts_an_older_verdict() {
  reset_fixture
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5041}]')")
  FILES_DEFAULT='[{"filename":"docs/notes.md"}]'
  # The round's tip read answers SHA_C; the re-confirm, and everything after that round's own
  # reads, answers SHA_B — as a push landing in that window would.
  at_round 1 "$SHA_B"
  # One chain, the successor pushed on top of the first tip, so EACH round's compare reaches its
  # own tip and each tip is paths-ignored: round one would settle for SHA_C but for its
  # re-confirm. With the successor's range alone, round one's walk never reached SHA_C, and the
  # re-confirm this case is named for was never asked (#375).
  COMPARE_COMMITS=$(jq -cn --arg b "$SHA_B" --arg c "$SHA_C" '[$c, $b]')
  run_base --wait="$EVENT_CEILING"
  assert_eq "$BASE_RC" 0 "the successor tip is itself paths-ignored, and settles on its own round"
  assert_contains "$BASE_OUTPUT" "$REPO $BRANCH: green (tip ${SHA_B:0:8})" \
    "the settle is for the tip that is still there"
  assert_not_contains "$BASE_OUTPUT" "green (tip ${SHA_C:0:8})" \
    "the tip that moved under the round must never be settled for"
  assert_contains "$(cat "$REQUEST_LOG")" "compare/$SHA_A...$SHA_B?per_page=" \
    "the successor is judged by its own range"
  assert_eq "$(rounds_polled)" 2 "round one's settle was not taken, and round two's was"
}

# --- a round's page that contradicts an earlier round's (ludics-lite#550) ----------------------
# GitHub's run listing can serve a stale page while a run changes status: on main, twice in an
# hour, a `base --wait` round saw no row at the tip and a newest judged run weeks back, and settled
# green on it while the tip's own run was in flight. Within one wait, a page whose newest judged
# run is OLDER than one an earlier round judged, or that has lost a tip run an earlier round saw,
# is an inconsistent read: the wait reads again and never settles on it. These rounds are
# counted, and each case ENDS on the round after the stale one, under the wall-clock idiom.

# The issue's fixture: round one shows the tip's run in flight, round two's page holds only an old
# completed row, round three shows the tip's run finished.
test_a_page_that_lost_the_tips_run_in_flight_is_not_settled_on() {
  reset_fixture
  retune ABSENT_GRACE=0
  RUNS_1=$(runs_json 1 "$(jq -cn --arg c "$SHA_C" --arg b "$SHA_B" \
    '[{status:"in_progress", conclusion:null, head_sha:$c, id:5501, created_at:"2026-10-05T10:30:00Z"},
      {conclusion:"success", head_sha:$b, id:5500, created_at:"2026-10-05T10:00:00Z"}]')")
  runs_from_round 2 1 "$(jq -cn --arg a "$SHA_A" \
    '[{conclusion:"success", head_sha:$a, id:5400, created_at:"2026-09-24T09:00:00Z"}]')"
  runs_from_round 3 1 "$(jq -cn --arg c "$SHA_C" --arg b "$SHA_B" \
    '[{conclusion:"success", head_sha:$c, id:5501, created_at:"2026-10-05T10:30:00Z"},
      {conclusion:"success", head_sha:$b, id:5500, created_at:"2026-10-05T10:00:00Z"}]')"
  FILES_DEFAULT='[{"filename":"src/main.ml"}]'
  run_base --wait="$EVENT_CEILING"
  assert_eq "$BASE_RC" 0 "the tip's own run answers on round three ($BASE_OUTPUT)"
  assert_contains "$BASE_OUTPUT" "$REPO $BRANCH: green (tip ${SHA_C:0:8})" "for the tip"
  assert_contains "$BASE_OUTPUT" "green    ci — success at ${SHA_C:0:8}" "from its own run"
  assert_not_contains "$BASE_OUTPUT" "success at ${SHA_A:0:8}" "never the weeks-old verdict of the stale page"
  assert_not_contains "$BASE_OUTPUT" "no run for the tip appeared" "and no settle on absence"
  assert_eq "$(rounds_polled)" 3 "the stale round was read again, not settled on"
}

# The judged commit going BACKWARDS alone: no tip run was ever seen, a run in flight at an older
# commit holds round one, and round two's page has lost both it and the judged run under it.
test_a_page_whose_judged_run_is_older_than_an_earlier_rounds_is_not_settled_on() {
  reset_fixture
  retune ABSENT_GRACE=0
  RUNS_1=$(runs_json 1 "$(jq -cn --arg b "$SHA_B" --arg a "$SHA_A" \
    '[{status:"in_progress", conclusion:null, head_sha:$b, id:5512, created_at:"2026-10-05T10:30:00Z"},
      {conclusion:"success", head_sha:$a, id:5511, created_at:"2026-10-05T10:00:00Z"}]')")
  runs_from_round 2 1 "$(jq -cn --arg z "$SHA_0" \
    '[{conclusion:"success", head_sha:$z, id:5400, created_at:"2026-09-24T09:00:00Z"}]')"
  runs_from_round 3 1 "$(jq -cn --arg b "$SHA_B" --arg a "$SHA_A" \
    '[{conclusion:"success", head_sha:$b, id:5512, created_at:"2026-10-05T10:30:00Z"},
      {conclusion:"success", head_sha:$a, id:5511, created_at:"2026-10-05T10:00:00Z"}]')"
  FILES_DEFAULT='[{"filename":"src/main.ml"}]'
  run_base --wait="$EVENT_CEILING"
  assert_eq "$BASE_RC" 0 "round three settles on the absence it reads ($BASE_OUTPUT)"
  assert_contains "$BASE_OUTPUT" "green    ci — success at ${SHA_B:0:8}" "on the newest judged run there is"
  assert_not_contains "$BASE_OUTPUT" "success at ${SHA_0:0:8}" "never on the stale page's older one"
  assert_eq "$(rounds_polled)" 3 "the stale round was read again, not settled on"
}

# A wait whose stale page never goes away ends at its ceiling with no verdict, and the round's
# report says why it would not settle. On the test clock, so the ceiling is reached after round
# two however slow the box is: a sleep advances the clock instead of waiting.
test_a_page_that_stays_inconsistent_runs_out_the_ceiling() {
  export SHIP_PR_TEST_CLOCK="$TEST_ROOT/clock"
  date +%s >"$SHIP_PR_TEST_CLOCK"
  sleep() { printf '%s\n' "$(($(cat "$SHIP_PR_TEST_CLOCK") + $1))" >"$SHIP_PR_TEST_CLOCK"; }
  reset_fixture
  retune ABSENT_GRACE=0
  RUNS_1=$(runs_json 1 "$(jq -cn --arg c "$SHA_C" --arg b "$SHA_B" \
    '[{status:"in_progress", conclusion:null, head_sha:$c, id:5521, created_at:"2026-10-05T10:30:00Z"},
      {conclusion:"success", head_sha:$b, id:5520, created_at:"2026-10-05T10:00:00Z"}]')")
  runs_from_round 2 1 "$(jq -cn --arg a "$SHA_A" \
    '[{conclusion:"success", head_sha:$a, id:5400, created_at:"2026-09-24T09:00:00Z"}]')"
  run_base --wait=100
  assert_eq "$BASE_RC" 4 "no verdict at the ceiling ($BASE_OUTPUT)"
  assert_not_contains "$BASE_OUTPUT" "$BRANCH: green" "never green"
  assert_contains "$BASE_OUTPUT" "--wait ceiling of 1 min reached" "the ceiling ended it"
  assert_contains "$BASE_OUTPUT" "contradicts an earlier round's" "the report names the inconsistent read"
}

# The evidence: a round that settles on ABSENCE keeps the raw runs pages it read, under the state
# directory, so the next stale page that slips past the checks above carries its own record.
test_a_settle_on_absence_keeps_its_runs_pages() {
  local kept
  reset_fixture
  retune ABSENT_GRACE=0
  BUDGET_DIR="$TEST_ROOT/budget-state"
  RUNS_1=$(runs_json 1 "$(jq -cn --arg a "$SHA_A" '[{conclusion:"success", head_sha:$a, id:5531}]')")
  FILES_DEFAULT='[{"filename":"src/main.ml"}]'
  run_base --wait="$EVENT_CEILING"
  assert_eq "$BASE_RC" 0 "an absence past a zero grace settles ($BASE_OUTPUT)"
  assert_contains "$BASE_OUTPUT" "no run for the tip appeared" "on absence"
  kept=$(sed -n 's/.*kept the runs pages it read in \(.*\) (ludics-lite#550).*/\1/p' <<<"$BASE_OUTPUT")
  assert_contains "$kept" "$(py_native_path "$BUDGET_DIR")/base-pages/" "the path is named, under the state directory"
  [ -f "$kept" ] || bail "the kept pages should be a file: '$kept'"
  assert_contains "$(cat "$kept")" "actions/workflows/1/runs?branch=$BRANCH&event=push&per_page=10" "naming the read"
  assert_contains "$(cat "$kept")" '"id":5531' "holding the page as it was served"
  assert_contains "$(cat "$kept")" "tip $SHA_C" "and the tip it settled for"
  rm -rf "$BUDGET_DIR"
  # A settle that is not on absence keeps nothing.
  reset_fixture
  BUDGET_DIR="$TEST_ROOT/budget-state"
  RUNS_1=$(runs_json 1 "$(jq -cn --arg c "$SHA_C" '[{conclusion:"success", head_sha:$c, id:5532}]')")
  run_base --wait="$EVENT_CEILING"
  assert_eq "$BASE_RC" 0 "a covered tip is green ($BASE_OUTPUT)"
  assert_not_contains "$BASE_OUTPUT" "kept the runs pages" "and keeps nothing"
  [ ! -e "$BUDGET_DIR/base-pages" ] || bail "no pages directory for a covered tip"
  rm -rf "$BUDGET_DIR"
}

# The other settle on absence: every run there is covers the tip, and a listed workflow has no push
# run on the branch at all (dispatch-only, its first run past the creation window). An empty page
# read stale would settle the same way, so its pages are kept too, naming that workflow.
test_a_settle_over_a_workflow_with_no_runs_keeps_its_runs_pages() {
  local kept
  reset_fixture
  BUDGET_DIR="$TEST_ROOT/budget-state"
  WORKFLOWS_JSON=$(workflows_json '[{"id":1,"name":"ci"},{"id":2,"name":"nightly"}]')
  RUNS_1=$(runs_json 1 "$(jq -cn --arg c "$SHA_C" \
    '[{conclusion:"success", head_sha:$c, id:5541, created_at:"2026-09-10T00:00:00Z"}]')")
  RUNS_2=$(jq -cn '{workflow_runs: []}')
  run_base --wait="$EVENT_CEILING"
  assert_eq "$BASE_RC" 0 "a dispatch-only workflow does not park the wait ($BASE_OUTPUT)"
  kept=$(sed -n 's/.*kept the runs pages it read in \(.*\) (ludics-lite#550).*/\1/p' <<<"$BASE_OUTPUT")
  assert_contains "$kept" "$(py_native_path "$BUDGET_DIR")/base-pages/" "the path is named, under the state directory"
  [ -f "$kept" ] || bail "the kept pages should be a file: '$kept'"
  assert_contains "$(cat "$kept")" "actions/workflows/2/runs?branch=$BRANCH&event=push&per_page=10" \
    "naming the empty workflow's read"
  assert_contains "$(cat "$kept")" "no push run on $BRANCH for nightly" "and why the round settled"
  rm -rf "$BUDGET_DIR"
}

tests=(
  test_a_paths_ignored_tip_settles_without_waiting_out_the_grace
  test_snapshot_push_paths_alias
  test_snapshot_unsupported_push_paths
  test_a_tip_that_changed_a_source_file_is_not_recognized
  test_a_commits_files_are_read_whole
  test_a_workflow_file_touched_inside_the_range_is_not_recognized
  test_a_source_change_reverted_inside_the_range_is_not_recognized
  test_a_judged_commit_that_is_not_an_ancestor_is_not_recognized
  test_a_merge_reached_through_its_second_parent_is_not_recognized
  test_a_walk_past_the_read_cap_is_not_recognized
  test_a_truncated_commit_list_is_not_recognized
  test_an_untranslatable_pattern_refuses_the_recognition
  test_a_workflow_file_without_a_filter_refuses_the_recognition
  test_a_run_in_flight_on_the_branch_keeps_the_wait
  test_the_grace_runs_from_the_first_read_of_the_tip
  test_a_wait_inside_the_graces_own_round_is_warned_about
  test_a_wait_of_one_round_over_the_grace_is_not_warned_about
  test_a_wait_inside_the_grace_is_a_bounded_peek
  test_a_zero_grace_is_never_warned_about
  test_a_workflow_with_no_run_history_holds_the_fast_settle
  test_a_run_in_flight_at_the_tip_keeps_the_refusal
  test_a_stopped_run_at_the_tip_is_no_verdict_not_an_absence
  test_the_settle_reconfirms_the_tip_before_it_accepts_an_older_verdict
  test_a_page_that_lost_the_tips_run_in_flight_is_not_settled_on
  test_a_page_whose_judged_run_is_older_than_an_earlier_rounds_is_not_settled_on
  test_a_page_that_stays_inconsistent_runs_out_the_ceiling
  test_a_settle_on_absence_keeps_its_runs_pages
  test_a_settle_over_a_workflow_with_no_runs_keeps_its_runs_pages
)

run_tests "${tests[@]}" -- "$@"
exit "$?"
}

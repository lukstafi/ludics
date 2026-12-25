#!/usr/bin/env bash
# Fixture tests for pr-review-api-contract.sh (ludics-lite#91). The contract asks the live API
# what the fixture suites take on faith, so its OWN logic — which claims pin and which skip, the
# `pages` wrapper, the `is_list`/UNUSABLE fallbacks, the parent-count branch, how a failed read is
# sorted, and the cleanup on exit — was checkable only by finding a live anchor with the right
# shape. Here it runs against a fixture world instead, in two ways:
#
#   - SOURCED with CONTRACT_TEST_SOURCE_ONLY=1, in a child bash, which loads the helpers, the
#     scratch directory and the EXIT trap and stops before the first read: the helper cases.
#   - RUN, as its own process, with a fixture `gh` and `sleep` first on PATH: the world cases. The
#     healthy case runs it whole; a case that doctors a response runs the sections that read that
#     response (CONTRACT_SECTIONS), every one of them where it claims a pin moved ALONE, since the
#     whole contract per case was most of this suite's time (ludics#1639). That a section alone says
#     what it says in a whole run is a case of its own. The contract is a script that sources
#     pr-review.sh itself and runs under its own errexit, so its `gh` has to be a command, not a
#     function of this shell.
#
# The fixture `gh` answers `gh api <endpoint>` from one file per endpoint in a world directory,
# and nothing else — the boundary is a fail-closed allowlist: an endpoint with no file is a 404
# (the contract's exit 4), and an option, a header or an endpoint character outside the small set
# it models is a 400, so a request the contract changes can never be answered by a fixture that
# widened (the request-side drift of #103). The healthy case also holds the other direction:
# every answer in the world was asked for, so a read the contract stops making is a dead fixture
# this suite reports rather than one it keeps.
#
# The world's inline rows come from test-pr-review-lib.sh's shared builders, inline_comment and
# positional_comment, and the contract's own pins run over them: a builder that stops carrying a
# field the contract names fails the healthy case here (the response-side drift this issue's
# second half is about, for those two builders).
#
# The healthy case pins the whole list of verdict lines — every `ok`, `MOVED` and `skip` line,
# in order — so a claim that turns into a skip, or a new claim, changes this file in the same PR.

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
test_tmpdir TEST_ROOT api-contract-test

CONTRACT="$SCRIPT_DIR/pr-review-api-contract.sh"
REPO=example/contract
BIN="$TEST_ROOT/bin"
WORLD="$TEST_ROOT/world"
mkdir -p "$BIN"

sha40() { printf '%040d' 0 | tr 0 "$1"; }
TIP=$(sha40 a)  # the base branch's tip
B7=$(sha40 b)   # the stale-base anchor #7's .base.sha snapshot
P1=$(sha40 c)   # its merge commit's first parent, which the snapshot is behind
H7=$(sha40 d)   # its head
M7=$(sha40 e)   # its merge commit
C7=$(sha40 f)   # its first commit
H9=$(sha40 1)   # the reviewed anchor #9's head
H12=$(sha40 2)  # the open PR #12's head, the open-PR anchor
H13=$(sha40 4)  # another open PR's head, for the cases where the anchor is not the only one
WIDE=$(sha40 3)  # the wide commit, past one default page of files
HS=$(sha40 5)   # the head of the newest green run, the job-URL and log-head sample, not the tip
WIDE_REPO=example/wide
BOT="${REVIEWER}[bot]"
# The gate's review-threads query, which the contract asks of the Python and sends verbatim: the
# fixture answers that query and no other.
# LF line ends asked for, since a native Python on Windows prints CRLF.
GATE_PY="$SCRIPT_DIR/../../scripts/py"
GATE_THREADS_QUERY=$("$GATE_PY" -c 'import sys; sys.stdout.reconfigure(newline="\n")
from ludics.prreview.threads import THREADS_QUERY; print(THREADS_QUERY)')
# The job-log read's Range header, from the gate's LOG_BYTES, and gh's withheld-answer refusal, the
# gate's own text: the fixture answers that header alone, and refuses an escape with that line.
GATE_LOG_BYTES=$("$GATE_PY" -c 'import sys; sys.stdout.reconfigure(newline="\n")
from ludics.prreview.images import LOG_BYTES; print(LOG_BYTES)')
GATE_LOG_RANGE="Range: bytes=0-$((GATE_LOG_BYTES - 1))"
GATE_WITHHELD=$("$GATE_PY" -c 'import sys; sys.stdout.reconfigure(newline="\n")
from ludics.prreview.core import _ESCAPE_REFUSAL; print(_ESCAPE_REFUSAL)')

# --- the fixture gh and sleep -------------------------------------------------------------------
# The endpoint's file name: `/?&=` mapped to `,@+~`, which the alphabet below excludes from an
# endpoint, so the map is one-to-one. The fixture spells the same `tr`; a drift between the two
# copies answers every read with a 404, which no case survives.
fixture_key() { printf '%s' "$1" | tr '/?&=' ',@+~'; }

cat >"$BIN/gh" <<'EOF'
#!/usr/bin/env bash
# The contract suite's fixture gh: `gh api [--paginate] [-H <the raw media type>] <endpoint>`
# answered from $CONTRACT_FIXTURE_WORLD, one file per endpoint (and, for a feed that moves between two
# reads, its `.again` file from the second read on), `gh api -H <the gate's log Range>
# <endpoint>` answered with that range of the endpoint's `.log` file (the whole file under
# CONTRACT_FIXTURE_RANGE_IGNORED=1), and withheld as gh 2.101 withholds it when the bytes served
# hold an escape, and `gh api graphql` with the reviewThreads query's fields, answered from the
# file of the virtual endpoint `graphql?pr=<pr>&first=<page size>&after=<cursor, or ->`; nothing
# else.
set -u
printf '%s\n' "$*" >>"$CONTRACT_FIXTURE_CALLS"
refuse() { printf 'gh: %s\n' "$1" >&2; exit 1; }
[ "${1:-}" = api ] || refuse "the fixture answers gh api only (HTTP 400): $*"
shift
endpoint="" paginate="" raw="" query="" owner="" name="" pr="" after="" fields=""
while [ $# -gt 0 ]; do
  case "$1" in
  --paginate) paginate=1 ;;
  -f | -F)
    fields=1
    case "${2:-}" in
    query=*) query="${2#query=}" ;;
    owner=*) owner="${2#owner=}" ;;
    name=*) name="${2#name=}" ;;
    pr=*) pr="${2#pr=}" ;;
    after=*) after="${2#after=}" ;;
    *) refuse "a field the fixture does not model (HTTP 400): ${2:-}" ;;
    esac
    shift
    ;;
  -H)
    case "${2:-}" in
    "Accept: application/vnd.github.raw") raw=.raw ;;
    "$CONTRACT_FIXTURE_RANGE") raw=.log ;;
    *) refuse "a header the fixture does not model (HTTP 400): ${2:-}" ;;
    esac
    shift
    ;;
  -*) refuse "an option the fixture does not model (HTTP 400): $1" ;;
  *)
    [ -z "$endpoint" ] || refuse "a second endpoint (HTTP 400): $1"
    endpoint="$1"
    ;;
  esac
  shift
done
[ -z "${CONTRACT_FIXTURE_FAIL:-}" ] || refuse "the fixture refuses every read ($CONTRACT_FIXTURE_FAIL)"
# A failure spelled exactly: CONTRACT_FIXTURE_FAIL_STDOUT on stdout (a page gh printed before it
# failed), then CONTRACT_FIXTURE_FAIL_LINE as the whole first line on stderr.
if [ -n "${CONTRACT_FIXTURE_FAIL_LINE:-}" ]; then
  [ -z "${CONTRACT_FIXTURE_FAIL_STDOUT:-}" ] || printf '%s\n' "$CONTRACT_FIXTURE_FAIL_STDOUT"
  printf '%s\n' "$CONTRACT_FIXTURE_FAIL_LINE" >&2
  exit 1
fi
if [ "$endpoint" = graphql ]; then
  # The gate's THREADS_QUERY, verbatim but for the page size, on this repository: anything
  # else is a query the world does not model.
  first=${query#*reviewThreads(first:}
  first=${first%%,*}
  case "$first" in '' | *[!0123456789]*) refuse "a GraphQL query without a reviewThreads page size (HTTP 400)" ;; esac
  [ "${query/"reviewThreads(first:$first,"/reviewThreads(first:100,}" = "$CONTRACT_FIXTURE_THREADS_QUERY" ] ||
    refuse "a GraphQL query that is not the gate's THREADS_QUERY (HTTP 400)"
  [ "$owner/$name" = "$CONTRACT_FIXTURE_REPO" ] || refuse "a GraphQL read of another repository (HTTP 400): $owner/$name"
  endpoint="graphql?pr=$pr&first=$first&after=${after:--}"
elif [ -n "$fields" ]; then
  refuse "a field on a REST read (HTTP 400): $endpoint"
fi
case "$endpoint" in
'' | *[!A-Za-z0-9/?\&=._%-]*) refuse "an endpoint outside the fixture's alphabet (HTTP 400): $endpoint" ;;
esac
file="$CONTRACT_FIXTURE_WORLD/$(printf '%s' "$endpoint" | tr '/?&=' ',@+~')$raw"
[ -f "$file" ] || refuse "Not Found (HTTP 404): the fixture world has no answer for $endpoint$raw"
if [ -f "$file.again" ] && grep -qxF -- "$endpoint$raw" "$CONTRACT_FIXTURE_ASKED"; then file="$file.again"; fi
# One body per page, as gh --paginate prints them: a read that is not paginated gets one page.
if [ -z "$paginate" ] && [ -z "$raw" ] && [ "$(jq -s length <"$file" | tr -d '\r')" != 1 ]; then
  refuse "a multi-page answer to an unpaginated read (HTTP 400): $endpoint"
fi
printf '%s\n' "$endpoint$raw" >>"$CONTRACT_FIXTURE_ASKED"
if [ "$raw" = .log ]; then
  last=${CONTRACT_FIXTURE_RANGE##*-}
  if [ "${CONTRACT_FIXTURE_RANGE_IGNORED:-}" = 1 ]; then
    served=$(cat "$file"; printf .)
  else
    served=$(head -c "$((last + 1))" "$file"; printf .)
  fi
  served=${served%.}
  case "$served" in *$'\033'*) printf '%s\n' "$CONTRACT_FIXTURE_WITHHELD" >&2; exit 1 ;; esac
  printf '%s' "$served"
  exit 0
fi
cat "$file"
EOF
# The backoff between retries, recorded instead of slept: three attempts would cost 15 seconds.
cat >"$BIN/sleep" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CONTRACT_FIXTURE_SLEEPS"
EOF
chmod +x "$BIN/gh" "$BIN/sleep"

# --- the world -----------------------------------------------------------------------------------
answer() { # <endpoint> <json>...: one page per argument
  local endpoint="$1"
  shift
  printf '%s\n' "$@" >"$WORLD/$(fixture_key "$endpoint")"
}
answer_raw() { printf '%s' "$2" >"$WORLD/$(fixture_key "$1").raw"; }
answer_log() { printf '%s' "$2" >"$WORLD/$(fixture_key "$1").log"; }
unanswer() { rm -f "$WORLD/$(fixture_key "$1")"; }
# doctor <endpoint> <jq filter>: rewrites a one-page answer, the response a case needs moved.
# doctor_again: the same, for the endpoint's second read on; the first still gets the answer as it is.
doctor() { doctor_as "" "$@"; }
doctor_again() { doctor_as .again "$@"; }
doctor_as() { # <suffix> <endpoint> <jq filter>
  local f
  f="$WORLD/$(fixture_key "$2")"
  [ -f "$f" ] || bail "doctor: the world has no answer for $2"
  jq -c "$3" "$f" >"$f.new" || bail "doctor: the filter did not apply to $2: $3"
  mv "$f.new" "$f$1"
}

run_row() { # <id> <workflow id> <check suite id> <event> <status> <conclusion|null> <created_at> <head>
  jq -cn --argjson id "$1" --argjson w "$2" --argjson s "$3" --arg e "$4" --arg st "$5" \
    --argjson c "$6" --arg at "$7" --arg h "$8" \
    '{id:$id, run_attempt:1, workflow_id:$w, check_suite_id:$s, event:$e, name:"CI", status:$st, conclusion:$c,
      created_at:$at, head_sha:$h, head_branch:"main", html_url:"https://example/runs/\($id)"}'
}
wide_files() { # <from> <count>: one page of the wide commit's files, the 301st a rename
  jq -cn --argjson from "$1" --argjson n "$2" --arg sha "$WIDE" \
    '{sha:$sha, files:[range($from; $from + $n)
       | if . == 300 then {filename:"f300", status:"renamed", previous_filename:"old-f300"}
         else {filename:"f\(.)", status:"modified"} end]}'
}
check_run() { # <id> <name> <check suite id> <conclusion> <run id>
  jq -cn --argjson id "$1" --arg n "$2" --argjson s "$3" --arg c "$4" --arg r "$REPO" --argjson run "$5" \
    '{id:$id, name:$n, status:"completed", conclusion:$c, html_url:"https://github.com/\($r)/actions/runs/\($run)/job/\($id)",
      app:{slug:"github-actions"}, check_suite:{id:$s}}'
}

# A hosted runner's job log as GitHub serves it: a BOM, timestamped lines, the setup header's
# groups with `Image:` inside `##[group]Runner Image`, then step output well past the gate's 4 KiB
# head, with colour (an escape gh withholds an answer for) only out there, as on a Windows job.
runner_log() { # [padding lines ahead of the Runner Image group, pushing it out of the head]
  local t='2026-09-30T10:00:06.1234567Z' i
  printf '\357\273\277%s Current runner version: 2.338.2\n' "$t"
  printf '%s %s\n' "$t" '##[group]Runner Image Provisioner' "$t" 'Hosted Compute Agent' "$t" '##[endgroup]' \
    "$t" '##[group]Operating System' "$t" 'Ubuntu' "$t" '##[endgroup]'
  for ((i = 0; i < ${1:-0}; i++)); do printf '%s header line %03d, ahead of the Runner Image group by one line more\n' "$t" "$i"; done
  printf '%s %s\n' "$t" '##[group]Runner Image' "$t" 'Image: ubuntu-26.04' "$t" 'Version: 20260928.1.1' "$t" '##[endgroup]' \
    "$t" '##[group]GITHUB_TOKEN Permissions' "$t" 'Actions: read' "$t" '##[endgroup]'
  for ((i = 0; i < 80; i++)); do printf '%s step output line %03d, the bulk of a log that the Range keeps out\n' "$t" "$i"; done
  printf '%s \033[36;1mcoloured step output\033[0m\n' "$t"
}

# The healthy world: every read the contract makes on a merge-merged anchor, answered in the shape
# the contract pins, with the anchors that turn its conditional claims on — a tip with two runs, a
# red run whose red job is on the SECOND page of its jobs (so only a joined `pages` sees it), a
# re-run on the tip, a renamed file in the anchor compare, a reply to an inline finding, a migrated
# anchor on each inline feed, and a merged PR whose findings review precedes its Completed row.
# Built once, dozens of jq starts, and copied for each case to doctor (ludics#1639).
world_healthy() {
  [ -d "$WORLD.healthy" ] || build_healthy_world
  rm -rf "$WORLD"
  cp -R "$WORLD.healthy" "$WORLD"
}
build_healthy_world() {
  local R="repos/$REPO" WORLD="$WORLD.building" tip_runs inline threads
  mkdir -p "$WORLD"
  answer "$R" '{"default_branch":"main"}'
  answer "$R/commits/main" "{\"sha\":\"$TIP\",\"commit\":{\"committer\":{\"date\":\"2026-09-30T10:00:00Z\"}}}"
  answer "$R/git/ref/heads/main" "{\"ref\":\"refs/heads/main\",\"object\":{\"type\":\"commit\",\"sha\":\"$TIP\"}}"
  tip_runs="[$(run_row 202 11 402 push completed '"success"' 2026-09-30T10:00:05Z "$TIP"),$(run_row 201 11 401 pull_request completed '"failure"' 2026-09-30T10:00:00Z "$TIP")]"
  answer "$R/actions/runs?head_sha=$TIP&per_page=100" "{\"total_count\":2,\"workflow_runs\":$tip_runs}"
  answer "$R/actions/runs?per_page=100" "{\"total_count\":4,\"workflow_runs\":$(jq -c --argjson older \
    "$(run_row 150 11 350 push completed '"success"' 2026-09-29T10:00:00Z "$P1")" --argjson newer \
    "$(run_row 203 11 403 push completed '"success"' 2026-09-30T10:00:10Z "$HS")" '[$newer] + . + [$older]' <<<"$tip_runs")}"
  answer "$R/actions/workflows/11" '{"id":11,"name":"CI","path":".github/workflows/ci.yml","state":"active"}'
  answer_raw "$R/contents/.github/workflows/ci.yml?ref=$TIP" $'name: CI\non:\n  push:\n'
  answer "$R/actions/workflows?per_page=100" '{"total_count":1,"workflows":[{"id":11,"name":"CI","path":".github/workflows/ci.yml","state":"active"}]}'
  answer "$R/actions/workflows/11/runs?branch=main&event=push&per_page=10" \
    "{\"total_count\":2,\"workflow_runs\":[$(run_row 202 11 402 push completed '"success"' 2026-09-30T10:00:05Z "$TIP"),$(run_row 150 11 350 push completed '"success"' 2026-09-29T10:00:00Z "$P1")]}"
  answer "$R/actions/runs/201/jobs?per_page=100" \
    '{"total_count":2,"jobs":[{"name":"lint","status":"completed","conclusion":"success","created_at":"2026-09-30T10:00:01Z","completed_at":"2026-09-30T10:01:00Z"}]}' \
    '{"total_count":2,"jobs":[{"name":"test","status":"completed","conclusion":"failure","created_at":"2026-09-30T10:00:01Z","completed_at":"2026-09-30T10:02:00Z"}]}'
  answer "$R/actions/runs/202/jobs?per_page=100" '{"total_count":1,"jobs":[{"name":"test","status":"completed","conclusion":"success","created_at":"2026-09-30T10:00:06Z","completed_at":"2026-09-30T10:02:00Z"}]}'
  answer "$R/commits/$TIP/check-runs?filter=latest&per_page=100" \
    "{\"total_count\":2,\"check_runs\":[$(check_run 502 test 402 success 202),$(check_run 501 test 401 failure 201)]}"
  answer "$R/commits/$TIP/check-runs?filter=all&per_page=100" \
    "{\"total_count\":3,\"check_runs\":[$(check_run 502 test 402 success 202),$(check_run 501 test 401 failure 201),$(check_run 500 test 401 cancelled 201)]}"
  # The newest success run is 203, on a head that is not the tip: its green check run 503's log.
  answer "$R/commits/$HS/check-runs?filter=latest&per_page=100" \
    "{\"total_count\":1,\"check_runs\":[$(check_run 503 test 403 success 203)]}"
  answer_log "$R/actions/jobs/503/logs" "$(runner_log)"

  # The stale-base anchor #7, merge-merged behind a sibling. Its mergeability is the computed
  # shape GitHub serves for a merged PR since 2026-10-27 (ludics#818); the uncomputed one it served
  # before is a case of its own below.
  answer "$R/pulls/7" "{\"number\":7,\"merged\":true,\"merged_at\":\"2026-09-20T10:00:00Z\",\"merge_commit_sha\":\"$M7\",
    \"base\":{\"sha\":\"$B7\",\"ref\":\"main\"},\"head\":{\"sha\":\"$H7\"},\"mergeable\":true,\"mergeable_state\":\"clean\",\"commits\":2}"
  answer "$R/pulls/7/commits?per_page=100" \
    "[{\"sha\":\"$C7\",\"commit\":{\"message\":\"first\"}},{\"sha\":\"$H7\",\"commit\":{\"message\":\"second\"}}]"
  answer "$R/commits/$M7" "{\"sha\":\"$M7\",\"parents\":[{\"sha\":\"$P1\"},{\"sha\":\"$H7\"}],
    \"commit\":{\"committer\":{\"email\":\"noreply@github.com\"},\"verification\":{\"verified\":true}}}"
  answer "$R/commits/$M7/pulls?per_page=100" \
    "[{\"number\":7,\"merged_at\":\"2026-09-20T10:00:00Z\",\"merge_commit_sha\":\"$M7\",\"head\":{\"sha\":\"$H7\"},\"base\":{\"ref\":\"main\"}}]"
  answer "$R/compare/$B7...$P1?per_page=1" "$(jq -cn --arg b "$B7" '{status:"ahead", behind_by:0, ahead_by:1,
    merge_base_commit:{sha:$b},
    files:[{filename:"a.sh", status:"modified", additions:1, deletions:0, changes:1, patch:"@@ -1 +1,2 @@\n a\n+b"},
           {filename:"b.sh", previous_filename:"old-b.sh", status:"renamed", additions:0, deletions:0, changes:0}]}')"
  answer "$R/pulls?state=closed&sort=updated&direction=desc&per_page=100" \
    '[{"number":7,"merged_at":"2026-09-20T10:00:00Z"},{"number":8,"merged_at":null}]'
  answer "$R/pulls?state=open&per_page=10" '[{"number":12}]'
  answer "$R/pulls/12" "{\"number\":12,\"state\":\"open\",\"draft\":true,\"head\":{\"sha\":\"$H12\",\"ref\":\"topic\",\"repo\":{\"full_name\":\"o/n\"}},\"base\":{\"ref\":\"main\"},\"created_at\":\"2026-09-30T09:00:00Z\",
    \"updated_at\":\"2026-09-30T09:30:00Z\",\"mergeable\":true,\"mergeable_state\":\"clean\"}"
  answer "repos/o/n/activity?ref=refs/heads/topic&per_page=1" "[{\"after\":\"$H12\",\"timestamp\":\"2026-09-30T09:10:00Z\",\"activity_type\":\"push\"}]"

  # The reviewed anchor #9: the inline rows are the shared builders', a migrated anchor on each feed.
  answer "$R/issues/9/reactions?per_page=100" \
    "[{\"content\":\"eyes\",\"user\":{\"login\":\"$BOT\"},\"created_at\":\"2026-09-10T10:00:00Z\"},{\"content\":\"+1\",\"user\":{\"login\":\"$BOT\"},\"created_at\":\"2026-09-10T11:00:00Z\"}]"
  answer "$R/issues/9/comments?per_page=100" "$(jq -cn --arg bot "$BOT" \
    '[{id:70, user:{login:$bot}, created_at:"2026-09-10T10:01:00Z", updated_at:"2026-09-10T10:05:00Z",
       body:"<!-- codex-pull-request-review-summary -->\nfindings"}]')"
  inline="[$(inline_comment 900 "$H9" "$H9" 'P2: a finding' a.sh 3 '' '{"pull_request_review_id":31}'),$(inline_comment 901 "$H9" "$H9" 'P2: another' a.sh 12 9 '{"pull_request_review_id":31}'),$(inline_comment 902 "$H9" "$H9" 'fixed' a.sh 3 '' '{"pull_request_review_id":32,"in_reply_to_id":900,"user":{"login":"lukstafi"}}')]"
  answer "$R/pulls/9/comments?per_page=100" "$inline"
  answer "$R/pulls/9/comments" "$inline"
  answer "$R/pulls/9/reviews?per_page=100" "$(jq -cn --arg bot "$BOT" --arg h "$H9" \
    '[{id:31, user:{login:$bot}, state:"COMMENTED", commit_id:$h, submitted_at:"2026-09-10T10:04:00Z", body:"findings"},
      {id:32, user:{login:"lukstafi"}, state:"COMMENTED", commit_id:$h, submitted_at:"2026-09-10T10:30:00Z", body:""},
      {id:33, user:{login:$bot}, state:"COMMENTED", commit_id:$h, submitted_at:"2026-09-10T10:40:00Z", body:"no new findings"}]')"
  answer "$R/pulls/9/reviews/31/comments?per_page=100" \
    "[$(positional_comment 900 "$H9" 'P2: a finding' 3 3 '{"pull_request_review_id":31}'),$(positional_comment 901 "$H9" 'P2: another' 7 4 '{"pull_request_review_id":31}')]"

  # The reviewThreads anchor is #9 too: three threads, the lib's review_thread rows, their first
  # comments past 2^31 (databaseId null, as the builder serves it), read verbatim and then walked
  # at the contract's derived page of two. Their commits: written on #9's head, one of them now
  # outdated (commit null, as GraphQL serves a comment whose lines are gone).
  threads="[$(review_thread 4095735684 false a.sh 'codex[bot]' "$H9"),$(review_thread 4095735690 true a.sh 'codex[bot]' "$H9"),$(review_thread 4095735700 false b.sh 'codex[bot]' "$H9" null)]"
  answer "graphql?pr=9&first=100&after=-" "$(review_threads_answer "$threads")"
  answer "graphql?pr=9&first=2&after=-" "$(THREADS_FIXTURE_PAGE=2 review_threads_answer "$threads")"
  answer "graphql?pr=9&first=2&after=c2" "$(THREADS_FIXTURE_PAGE=2 review_threads_answer "$threads" after=c2)"

  # The wide commit, in a repository of its own: 301 files, one default page of 300 unpaginated,
  # four pages of at most 100 paginated, the last row a rename.
  answer "repos/$WIDE_REPO/commits/$WIDE" "$(wide_files 0 300)"
  answer "repos/$WIDE_REPO/commits/$WIDE?per_page=100" "$(wide_files 0 100)" "$(wide_files 100 100)" "$(wide_files 200 100)" "$(wide_files 300 1)"

  # The summary-row sample: #7, the one merged PR, ended on a findings round. An older summary
  # comment of its carries a Completed row naming no commit, the row whose Review trigger
  # _receipt_binding reads (ludics#825); only the newest summary is read for the order claim.
  answer "$R/issues/7/comments?per_page=100" "$(jq -cn --arg bot "$BOT" --arg s "${H7:0:7}" \
    '[{id:71, user:{login:$bot}, created_at:"2026-09-20T09:00:00Z", updated_at:"2026-09-20T09:10:10Z",
       body:("<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"2026-09-20T09:10:10.510504Z\">x</relative-time> | `" + $s + "` | New commits |")},
      {id:69, user:{login:$bot}, created_at:"2026-09-19T09:00:00Z", updated_at:"2026-09-19T09:05:00Z",
       body:"<!-- codex-pull-request-review-summary -->\n| Review | Status | Commit | Review trigger |\n| --- | --- | --- | --- |\n| 📝 **Code Review** | ✅ **Completed** <relative-time datetime=\"2026-09-19T09:05:00.25Z\">x</relative-time> | — | PR opened |"}]')"
  answer "$R/pulls/7/reviews?per_page=100" "$(jq -cn --arg bot "$BOT" --arg h "$H7" \
    '[{id:72, user:{login:$bot}, state:"COMMENTED", commit_id:$h, submitted_at:"2026-09-20T09:10:08Z", body:"findings"}]')"
  mv "$WORLD" "${WORLD%.building}.healthy" # whole or not at all: a build that failed is no world
}

# --- running it ----------------------------------------------------------------------------------
# A function the environment exported reaches the contract's shell and shadows the command of that
# name: run-pr-review-hostile.sh exports a `gh` that answers every read with nothing. So each run
# drops the export from every function this shell inherited, in the subshell it starts the run
# from; the suite's own shell keeps them, which is the lib's guard's business.
unexport_functions() {
  local f
  for f in $(declare -Fx | sed -n 's/^declare -fx //p'); do export -fn "$f"; done
}

# One run of the contract against the world, in a TMPDIR of its own that the case can then hold
# empty. Everything the environment could steer it with is set or unset here: under Actions,
# GITHUB_RUN_ID, GITHUB_REPOSITORY and GITHUB_EVENT_NAME are set for the suite too.
run_contract() { # [VAR=value...]: extra environment for this run
  local tmp
  tmp="$TEST_ROOT/tmp"
  rm -rf "$tmp"
  mkdir -p "$tmp"
  RUN_TMP="$tmp"
  : >"$TEST_ROOT/calls"
  : >"$TEST_ROOT/asked"
  : >"$TEST_ROOT/sleeps"
  CONTRACT_RC=0
  (
    unexport_functions
    exec env -u GITHUB_ACTIONS -u GITHUB_RUN_ID -u CONTRACT_OWN_HEAD -u CONTRACT_BASE -u GITHUB_REPOSITORY -u GITHUB_EVENT_NAME \
      -u CONTRACT_SUMMARY_SAMPLE -u CONTRACT_SECTIONS -u CONTRACT_TEST_SOURCE_ONLY -u CONTRACT_FIXTURE_FAIL -u CONTRACT_FIXTURE_RANGE_IGNORED \
      -u CONTRACT_FIXTURE_FAIL_LINE -u CONTRACT_FIXTURE_FAIL_STDOUT \
      PATH="$BIN:$PATH" TMPDIR="$tmp" REVIEWER="$REVIEWER" \
      CONTRACT_STALE_BASE_PR=7 CONTRACT_REVIEWED_PR=9 CONTRACT_THREADS_PR=9 CONTRACT_OPEN_PR=12 \
      CONTRACT_WIDE_COMMIT="$WIDE_REPO@$WIDE" CONTRACT_WIDE_COMMIT_FILES=301 \
      CONTRACT_FIXTURE_REPO="$REPO" CONTRACT_FIXTURE_THREADS_QUERY="$GATE_THREADS_QUERY" \
      CONTRACT_FIXTURE_RANGE="$GATE_LOG_RANGE" CONTRACT_FIXTURE_WITHHELD="$GATE_WITHHELD" \
      CONTRACT_FIXTURE_WORLD="$WORLD" CONTRACT_FIXTURE_CALLS="$TEST_ROOT/calls" \
      CONTRACT_FIXTURE_ASKED="$TEST_ROOT/asked" CONTRACT_FIXTURE_SLEEPS="$TEST_ROOT/sleeps" "$@" \
      bash "$CONTRACT" "$REPO"
  ) >"$TEST_ROOT/out" 2>"$TEST_ROOT/err" || CONTRACT_RC=$?
  CONTRACT_OUT=$(cat "$TEST_ROOT/out")
  CONTRACT_ERR=$(cat "$TEST_ROOT/err")
}

# The contract's verdict lines, without the filter/read detail a MOVED line carries.
verdicts() { grep -E '^(ok    |MOVED |skip  )' <<<"$CONTRACT_OUT" || true; }

# What a run left in its TMPDIR: nothing, whatever way it ended.
assert_nothing_left() { # <what>
  local left
  left=$(ls -A "$RUN_TMP")
  assert_eq "$left" "" "$1 should leave nothing in TMPDIR"
}

# A child bash that SOURCES the contract and runs <script> there, in a TMPDIR of its own.
sourced() { # <script> [VAR=value...]
  local script="$1" tmp
  shift
  tmp="$TEST_ROOT/tmp"
  rm -rf "$tmp"
  mkdir -p "$tmp"
  RUN_TMP="$tmp"
  : >"$TEST_ROOT/calls"
  : >"$TEST_ROOT/asked"
  : >"$TEST_ROOT/sleeps"
  SOURCED_RC=0
  SOURCED_OUT=$(
    unexport_functions
    exec env -u GITHUB_ACTIONS -u CONTRACT_FIXTURE_FAIL -u CONTRACT_FIXTURE_RANGE_IGNORED -u CONTRACT_FIXTURE_FAIL_LINE -u CONTRACT_FIXTURE_FAIL_STDOUT PATH="$BIN:$PATH" TMPDIR="$tmp" CONTRACT_TEST_SOURCE_ONLY=1 \
      CONTRACT_FIXTURE_REPO="$REPO" CONTRACT_FIXTURE_THREADS_QUERY="$GATE_THREADS_QUERY" \
      CONTRACT_FIXTURE_RANGE="$GATE_LOG_RANGE" CONTRACT_FIXTURE_WITHHELD="$GATE_WITHHELD" \
      CONTRACT_FIXTURE_WORLD="$WORLD" CONTRACT_FIXTURE_CALLS="$TEST_ROOT/calls" \
      CONTRACT_FIXTURE_ASKED="$TEST_ROOT/asked" CONTRACT_FIXTURE_SLEEPS="$TEST_ROOT/sleeps" "$@" \
      bash -c 'source "$1" '"$REPO"'; eval "$2"' _ "$CONTRACT" "$script" 2>"$TEST_ROOT/err"
  ) || SOURCED_RC=$?
  SOURCED_ERR=$(cat "$TEST_ROOT/err")
}

# --- the helpers, sourced ------------------------------------------------------------------------
test_sourcing_stops_before_the_first_read() {
  world_healthy
  sourced 'printf "claims=%s moved=%s skipped=%s scratch=%s\n" "$CLAIMS" "$MOVED" "$SKIPPED" "$([ -d "$SCRATCH" ] && echo yes)"'
  assert_eq "$SOURCED_RC" 0 "sourcing the contract should succeed ($SOURCED_ERR)"
  assert_eq "$SOURCED_OUT" "claims=0 moved=0 skipped=0 scratch=yes" "a source should load the helpers and the scratch directory, and make no claim"
  assert_eq "$(cat "$TEST_ROOT/calls")" "" "a source should make no read"
  assert_nothing_left "a sourced contract's exit"
  run_contract CONTRACT_TEST_SOURCE_ONLY=1
  assert_eq "$CONTRACT_RC" 2 "running the contract with the source-only switch should be refused"
  assert_contains "$CONTRACT_ERR" "is for sourcing this file" "the refusal should say why"
  assert_eq "$(cat "$TEST_ROOT/calls")" "" "the refused run should make no read"
  assert_nothing_left "the refused run"
}

test_pages_joins_every_page_and_nulls_a_moved_wrapper() {
  sourced '
    printf "%s\n" "{\"jobs\":[1]}" "{\"jobs\":[2,3]}" | pages jobs | jq -c .
    printf "%s\n" "{\"jobs\":[1]}" "{\"total_count\":1}" | pages jobs | jq -c .
    printf "%s\n" "{\"jobs\":{}}" | pages jobs | jq -c .
    printf "%s\n" "[1]" | pages jobs | jq -c .
    printf "" | pages jobs | jq -c .'
  assert_eq "$SOURCED_RC" 0 "the pages probes should run ($SOURCED_ERR)"
  assert_eq "$SOURCED_OUT" $'[1,2,3]\nnull\nnull\nnull\nnull' \
    "pages should join every page's list, and answer null when any page lacks it, a page is not an object, or there is no page"
}

test_pin_and_skip_count_and_report() {
  sourced '
    pin "holds" ".a == 1" "{\"a\":1}"
    pin "moved" ".a == 1" "{\"a\":2}"
    pin "takes its value as an argument" ".a == \$v" "{\"a\":\"x\\\"y\"}" --arg v "x\"y"
    pin "a filter that does not parse" ".a ==" "{\"a\":1}"
    pin "a filter that yields false on no input" "." ""
    skip "unpinned" "no anchor"
    echo "claims=$CLAIMS moved=$MOVED skipped=$SKIPPED"'
  assert_eq "$SOURCED_RC" 0 "the pin probes should run ($SOURCED_ERR)"
  assert_contains "$SOURCED_OUT" "ok    holds" "a pin that holds should print ok"
  assert_contains "$SOURCED_OUT" $'MOVED moved\n      filter: .a == 1\n      read:   {"a":2}' \
    "a pin that fails should print MOVED with its filter and what it read"
  assert_contains "$SOURCED_OUT" "ok    takes its value as an argument" "a pin's jq arguments should reach its filter"
  assert_contains "$SOURCED_OUT" "MOVED a filter that does not parse" "a filter jq refuses should be a MOVED, not a pass or a crash"
  assert_contains "$SOURCED_OUT" "MOVED a filter that yields false on no input" "a pin on empty input should be a MOVED"
  assert_contains "$SOURCED_OUT" "skip  unpinned — no anchor" "a skip should print its reason"
  assert_contains "$SOURCED_OUT" "claims=5 moved=3 skipped=1" "pin and skip should count what they printed"
  assert_not_contains "$SOURCED_OUT" "::error::" "off a GitHub runner a MOVED should print no annotation"
}

# On a GitHub runner each MOVED is also an error annotation naming the belief, so a reader of the
# job's log (pr-review.sh advisory-reds, #920) names it, not the runner's generic exit.
test_pin_annotates_a_moved_belief_on_a_runner() {
  sourced '
    pin "holds" ".a == 1" "{\"a\":1}"
    pin "moved at 100% of rows" ".a == 1" "{\"a\":2}"' GITHUB_ACTIONS=true
  assert_eq "$SOURCED_RC" 0 "the pin probes should run ($SOURCED_ERR)"
  assert_contains "$SOURCED_OUT" $'MOVED moved at 100% of rows\n      filter: .a == 1\n      read:   {"a":2}\n::error::MOVED moved at 100%25 of rows' \
    "a MOVED on a runner should be followed by its annotation, % escaped"
  assert_eq "$(grep -c '^::error::' <<<"$SOURCED_OUT")" 1 "a pin that holds should print no annotation"
}

test_is_list_and_the_read_guards() {
  sourced '
    for v in "[]" "[1]" null "{}" "" "not json" "\"[]\""; do is_list "$v" && echo list || echo not; done
    for v in "$S_OK" "$S_SHORT" "$S_LONG" "$S_UPPER" ""; do is_sha "$v" && echo sha || echo not; done
    for v in 7 007 "" -1 1.5 "7 "; do is_num "$v" && echo num || echo not; done
    echo "$UNUSABLE"' S_OK="$TIP" S_SHORT="${TIP:0:39}" S_LONG="${TIP}0" S_UPPER="$(sha40 A)"
  assert_eq "$SOURCED_RC" 0 "the guard probes should run ($SOURCED_ERR)"
  assert_eq "$(sed -n 1,7p <<<"$SOURCED_OUT" | tr '\n' ' ')" "list list not not not not not " \
    "is_list should accept an array and nothing else, a string holding one included"
  assert_eq "$(sed -n 8,12p <<<"$SOURCED_OUT" | tr '\n' ' ')" "sha not not not not " \
    "is_sha should accept 40 lowercase hex and nothing else"
  assert_eq "$(sed -n 13,18p <<<"$SOURCED_OUT" | tr '\n' ' ')" "num num not not not not " \
    "is_num should accept digits and nothing else"
  assert_eq "$(sed -n 19p <<<"$SOURCED_OUT")" "its input is not usable — see the MOVED above" \
    "UNUSABLE is the reason a row-level skip gives"
}

# The closed table of row-def kinds, each on values that hold and values that do not: the right
# type with a wrong value, the array and trailing-newline shapes a loose match passes, and, for the two
# suffixes, a null and an absent field, which differ only there.
test_row_def_kinds_hold_exactly_what_they_name() {
  local row kind values want
  for row in \
    'id^[7, 0, -1, 1.5, "7", null]^[true,true,false,false,false,false]' \
    'sha^["'"$TIP"'", "'"${TIP:0:39}"'\n", "'"${TIP}"'\n", "'"$(sha40 A)"'", 7]^[true,false,false,false,false]' \
    'string^["", "x", 7, null, ["x"]]^[true,true,false,false,false]' \
    'time^["2026-09-30T10:00:00Z", "2026-09-30T10:00:00Z\n", "2026-09-30", null]^[true,false,false,false]' \
    'status^["completed", "surprise", ["completed"], null]^[true,false,false,false]' \
    'conclusion^["success", "surprise", {"name":"success"}, null]^[true,false,false,false]' \
    'file-status^["renamed", "surprise", null]^[true,false,false]' \
    'conclusion-or-null^["success", null, "surprise"]^[true,true,false]' \
    'id-if-any^[7, null, "7"]^[true,true,false]'; do
    IFS='^' read -r kind values want <<<"$row"
    sourced 'jq -cn --arg k "$KIND" --argjson vs "$VALUES" --arg iso "$ISO" --argjson st "$STATUS_VOCAB" --argjson cv "$CONCLUSION_VOCAB" --argjson fv "$FILE_STATUS_VOCAB" \
      "$FEED_DEFS"'"' [\$vs[] | {a: {v: .}} | at(\"a.v\") | holds(\$k)]'" KIND="$kind" VALUES="$values"
    assert_eq "$SOURCED_RC" 0 "the $kind probe should run ($SOURCED_ERR)"
    assert_eq "$SOURCED_OUT" "$want" "the kind $kind on $values"
  done
  sourced 'jq -cn --arg iso "$ISO" --argjson st "$STATUS_VOCAB" --argjson cv "$CONCLUSION_VOCAB" --argjson fv "$FILE_STATUS_VOCAB" \
    "$FEED_DEFS"'"' [({}, {a: \"x\"}, {a: null}, {a: [1]}) | at(\"a.v\") | holds(\"id-or-null\", \"id-if-any\")]'"
  assert_eq "$SOURCED_OUT" "[false,true,false,true,false,true,false,true]" \
    "an absent field, and one behind a parent that is no object, should fail -or-null and pass -if-any ($SOURCED_ERR)"
}

# read_feed on its own: several reads make one pair of claims, a read that moved names itself, an
# answer that is not JSON is a moved wrapper, an empty feed holds with no row claim, no read makes no
# claim, and a row-def of no known kind stops the run as this script's own mistake.
test_read_feed_claims_once_and_names_the_read_that_moved() {
  world_healthy
  answer "feed/a" '{"rows":[{"id":1}]}' '{"rows":[{"id":2}]}'
  answer "feed/b" '{"rows":[{"id":3}]}'
  answer "feed/none" '{"rows":[]}'
  answer "feed/moved" '{"rows":[{"id":4},{"id":"5"}]}'
  answer "feed/bare" '[{"id":6}]'
  sourced '
    say() { echo "ok=[$FEED_OK] rows=$FEED_ROWS feed=$FEED"; }
    read_feed --paginate "A" rows "id:id" feed/a; say
    read_feed --paginate "A and B" rows "id:id" feed/a feed/b; say; tr "\n" " " <"$SCRATCH/feed"; echo
    read_feed "none" rows "id:id" feed/none; say
    read_feed "bare" - "id:id" feed/bare; say
    read_feed "no read" rows "id:id"; say
    echo "claims=$CLAIMS moved=$MOVED"
    read_feed "B and moved" rows "id:id" feed/b feed/moved; say
    read_feed "bare taken for wrapped" rows "id:id" feed/bare; say
    echo "claims=$CLAIMS moved=$MOVED"'
  assert_eq "$SOURCED_RC" 0 "the read_feed probes should run ($SOURCED_ERR)"
  assert_eq "$(tr -d '\r' <<<"$SOURCED_OUT")" 'ok    A is rows[]
ok    every row of A carries what this contract selects on (id: id)
ok=[1] rows=2 feed=[{"id":1},{"id":2}]
ok    A and B is rows[]
ok    every row of A and B carries what this contract selects on (id: id)
ok=[1] rows=3 feed=[]
[{"id":1},{"id":2}] [{"id":3}] 
ok    none is rows[]
ok=[1] rows=0 feed=[]
ok    bare is a list
ok    every row of bare carries what this contract selects on (id: id)
ok=[1] rows=1 feed=[{"id":6}]
ok=[1] rows=0 feed=[]
claims=7 moved=0
ok    B and moved is rows[]
MOVED every row of B and moved carries what this contract selects on (id: id)
      filter: .moved == []
      read:   {"not_a_list":[],"moved":[{"read":"feed/moved","row":1,"field":"id","want":"id","is":"5"}]}
ok=[] rows=3 feed=[]
MOVED bare taken for wrapped is rows[]
      filter: .not_a_list == []
      read:   {"not_a_list":["feed/bare"],"moved":[]}
ok=[] rows=0 feed=[]
claims=10 moved=2' "what read_feed says and leaves, read by read"
  sourced 'api() { printf "not json\n"; }; read_feed "text" - "id:id" feed/text; echo "ok=[$FEED_OK]"'
  assert_eq "$SOURCED_RC" 0 "an answer that is not JSON should not stop the run ($SOURCED_ERR)"
  assert_contains "$SOURCED_OUT" "MOVED text is a list" "an answer that is not JSON should be a moved wrapper"
  sourced 'read_feed "typo" - "id:idd" feed/bare; echo reached'
  assert_eq "$SOURCED_RC" 2 "a row-def of no known kind should stop the run"
  assert_contains "$SOURCED_ERR" "read_feed could not judge typo by its row-defs id:idd" "the refusal should name the feed and the row-defs"
  assert_not_contains "$SOURCED_OUT" "reached" "nothing should be claimed past it"
}

# How api sorts a failed read: the exit, how many attempts it made, and the backoff it took.
test_api_sorts_a_failed_read_by_its_status() {
  local row fail want_rc want_calls want_sleeps
  world_healthy
  for row in \
    "HTTP 502|3|3|5 10" \
    "HTTP 429|3|3|5 10" \
    "HTTP 408|3|3|5 10" \
    "HTTP 425|3|3|5 10" \
    "API rate limit exceeded (HTTP 403)|3|3|5 10" \
    "HTTP 401|7|1|" \
    "HTTP 403|7|1|" \
    "HTTP 404|4|1|" \
    "HTTP 422|4|1|" \
    "Something went wrong while executing your query|3|3|5 10" \
    '{"errors":[{"type":"NOT_FOUND"}]}|4|1|'; do
    IFS='|' read -r fail want_rc want_calls want_sleeps <<<"$row"
    sourced 'api "repos/'"$REPO"'"' CONTRACT_FIXTURE_FAIL="$fail"
    assert_eq "$SOURCED_RC" "$want_rc" "a read failing with '$fail' should exit $want_rc ($SOURCED_ERR)"
    assert_eq "$(wc -l <"$TEST_ROOT/calls" | tr -d ' ')" "$want_calls" "a read failing with '$fail' should be attempted $want_calls time(s)"
    assert_eq "$(tr '\n' ' ' <"$TEST_ROOT/sleeps" | sed 's/ $//')" "$want_sleeps" "a read failing with '$fail' should back off '$want_sleeps'"
    assert_contains "$SOURCED_ERR" "$fail" "the message should quote the failure"
    assert_nothing_left "a read failing with '$fail'"
  done
  sourced 'api "repos/'"$REPO"'"'
  assert_eq "$SOURCED_RC" 0 "an answered read should succeed ($SOURCED_ERR)"
  assert_eq "$SOURCED_OUT" '{"default_branch":"main"}' "an answered read should print the body"
  sourced 'api "repos/'"$REPO"'" --jq .default_branch'
  assert_eq "$SOURCED_RC" 2 "a read asking gh for a --jq projection should be refused"
  assert_eq "$(cat "$TEST_ROOT/calls")" "" "the refused read should never reach gh"
}

# The one piece of the gate's reading the contract restates in jq (SUMMARY_ROW_INSTANT_DEF: the
# gate runs no jq), held to the gate's own state.instant: a fraction of any length, none, and a
# whole-second stamp, each padded to the same nine digits by both.
test_the_instant_def_answers_as_the_gate_s_instant() {
  local samples want
  samples='["2026-09-04T22:47:25.387018Z","2026-09-04T22:47:25Z","2026-09-04T22:47:25.1Z","2026-09-04T22:47:25.123456789Z","2026-09-04T22:47:25.1234567891Z"]'
  want=$("$GATE_PY" -c 'import json, sys; sys.stdout.reconfigure(newline="\n")
from ludics.prreview.state import instant
print(json.dumps([instant(s) for s in json.loads(sys.argv[1])], separators=(",", ":")))' "$samples")
  sourced 'jq -cn --argjson s "$SAMPLES" "$SUMMARY_ROW_INSTANT_DEF [\$s[] | instant]"' SAMPLES="$samples"
  assert_eq "$SOURCED_RC" 0 "the jq spelling should run ($SOURCED_ERR)"
  assert_eq "$(tr -d '\r' <<<"$SOURCED_OUT")" "$want" "the jq spelling of instant should answer as the gate's"
  assert_contains "$want" '"2026-09-04T22:47:25.000000000"' "control: the samples include a padded whole second"
}

# The EXIT trap removes the scratch directory on every exit, and names an exit it did not choose.
# The control proves the assertion can fail: with the trap's function emptied, the directory is
# left behind. (pr-review.sh, which the contract sources, leaves nothing of its own to remove since
# its shell half was retired; while it did, this trap called its cleanup by name, ludics-lite#195.)
test_the_exit_trap_cleans_up_and_names_an_unchosen_exit() {
  sourced "exit 3"
  assert_eq "$SOURCED_RC" 3 "the planted exit should be the child's"
  assert_nothing_left "an exit 3"
  assert_not_contains "$SOURCED_ERR" "stopped early" "an exit the contract chose should not be called an early stop"
  sourced "exit 9"
  assert_eq "$SOURCED_RC" 9 "the planted exit should be the child's"
  assert_nothing_left "an exit 9"
  assert_contains "$SOURCED_ERR" "the contract stopped early with exit 9 after 0 beliefs (0 moved)" \
    "an exit the contract did not choose should be named"
  sourced "on_exit() { :; }; exit 3"
  assert_contains "$(ls -A "$RUN_TMP")" "pr-review-api-contract." \
    "control: without the trap's removal the scratch directory is left behind, so the assertion above can fail"
}

# --- whole runs ----------------------------------------------------------------------------------
# What the healthy world pins and what it skips, line by line. The skips are the claims the
# contract never makes off Actions or at all (its own run, a push under observation, the push
# clock, more than 100 review threads, a 300-file compare) and one that waits on an anchor the
# world does not carry (more than a page of inline comments). A belief the contract adds or rewords lands here in
# the same PR, and the world grows the fields it pins.
IFS= read -r -d '' HEALTHY_VERDICTS <<'EOF' || :
ok    repos/<owner/name> carries default_branch (the drift anchor's ref when none is given)
ok    commits/<encode_ref branch> answers the branch tip's sha and committer date (the drift anchor, and the age fleet-worker.sh prs prints)
ok    git/ref/heads/<encode_ref branch> answers one ref whose object is the branch tip's commit (branchtip.py's read of a head's branch)
ok    the tip's runs feed is workflow_runs[]
ok    every row of the tip's runs feed carries what this contract selects on (id: id, run_attempt: id, check_suite_id: id, workflow_id: id, name: string, status: status)
ok    every row carries the fields the fold indexes: numeric id and workflow_id, string event, name and status, created_at (created_at and id are the sort key it orders on)
ok    every row's head_sha is the sha asked for (the filter filters)
ok    every row carries conclusion (present, null until completed) and it is in the vocabulary conclusion_class classifies
ok    a row that is not completed has no conclusion yet
ok    runs?head_sha= comes back newest-first (created_at non-increasing, on the tip's 2 rows)
skip  this job's own run is a row on its head, and that head is newest-first — not running under Actions (GITHUB_RUN_ID and CONTRACT_OWN_HEAD unset)
ok    workflow_id resolves to a workflow FILE whose name is the run's name (the fold keys on the file, not the display name)
ok    contents/<path> under the raw media type answers with the workflow file's own text, not the base64 JSON envelope
ok    the workflow list is workflows[]
ok    every row of the workflow list carries what this contract selects on (id: id, name: string)
ok    this repository's workflows fit the single page cmd_base reads, by the total_count beside them (1 of a page of 100)
ok    every workflow carries the two fields the row projection reads: a numeric id and a non-empty name with no tab in it
ok    every workflow carries the path the paths-ignore read asks for, under .github/workflows/
ok    every workflow carries a state drawn from the vocabulary the head recognition reads (active = can create a run)
ok    workflow 11's branch-and-event feed is workflow_runs[]
ok    every row of workflow 11's branch-and-event feed carries what this contract selects on (id: id)
ok    every row carries the eight fields the fold projects: numeric workflow_id and id, string name and status, a 40-hex head_sha, an ISO created_at, and an html_url
ok    every row carries conclusion (present, null until completed), in the vocabulary conclusion_class classifies
ok    status strings are in the known vocabulary
ok    the workflow_id in the path is the workflow every row belongs to (the per-workflow query really is per workflow)
ok    the event= filter filters: every row is a push run
ok    the branch= filter filters: every row's head_branch is main
ok    the page comes back newest-first (created_at non-increasing over its 2 rows), so per_page=10 is the newest ten
ok    the repository-wide actions/runs?per_page=100 read is workflow_runs[]
ok    every row of the repository-wide actions/runs?per_page=100 read carries what this contract selects on (id: id, check_suite_id: id, status: status, conclusion: conclusion-or-null, head_sha: sha, created_at: time)
ok    the jobs feed of run 201 (the latest red run: failure) is jobs[]
ok    every row of the jobs feed of run 201 (the latest red run: failure) carries what this contract selects on (name: string)
ok    jobs[] rows carry a non-empty name (run_red_is_advisory_only skips a row with none) and conclusion (present, null while unfinished)
ok    job conclusions are in the same vocabulary as run conclusions
ok    jobs[] rows carry an ISO created_at, and every finished job an ISO completed_at (run_inflight_is_advisory_only's settle)
ok    a red run's jobs carry the red: at least one job concluded failure, timed_out or startup_failure, or no jobs at all (the startup_failure shape)
ok    the tip's check-runs read under filter=latest is check_runs[]
ok    every row of the tip's check-runs read under filter=latest carries what this contract selects on (id: id, name: string, check_suite.id: id, app.slug: string)
ok    every check run carries a non-empty name (build_checks skips a row with none), conclusion (present, null while unfinished), html_url and app.slug
ok    every check run carries a status string, never "completed" while its conclusion is null (the build wait's pause reads "in_progress" as running)
ok    check-run conclusions are in the vocabulary conclusion_class classifies
ok    GitHub Actions' own check runs carry app.slug == "github-actions" (providers_are_actions_only's literal)
ok    the tip's check-runs read under filter=all is check_runs[]
ok    every row of the tip's check-runs read under filter=all carries what this contract selects on (id: id, name: string, check_suite.id: id)
ok    the tip's runs feed, read again after its check runs, is workflow_runs[]
ok    every row of the tip's runs feed, read again after its check runs, carries what this contract selects on (id: id, run_attempt: id, check_suite_id: id, workflow_id: id, name: string, status: status)
ok    filter=latest is a subset of filter=all by id (it filters; it does not invent rows)
ok    every check run filter=all has that filter=latest lacks (1, with 0 created between the two reads and 0 in a suite with an attempt in flight set aside) is a superseded attempt: a newer row of the same suite and name is in filter=latest (no stale twin, and no uniqueness asked of same-named jobs)
ok    the jobs feed of each of the tip's newest 10 runs is jobs[]
ok    every row of the jobs feed of each of the tip's newest 10 runs carries what this contract selects on (name: string)
ok    every github-actions check run of the tip's newest 10 runs is named after a job of ITS run (the advisory deny-list matches JOB names), on 2 check runs
ok    the green run's head's check-runs read is check_runs[]
ok    every row of the green run's head's check-runs read carries what this contract selects on (id: id, check_suite.id: id, app.slug: string, conclusion: conclusion-or-null)
ok    a green Actions job's check-run html_url is https://github.com/<owner/name>/actions/runs/<run>/job/<job>, its run the one the check belongs to (images.job_of_url; jobsteps.py and the cancellation notice read the same ids off it) (check run 503, run 203)
ok    the job-log read under Range: bytes=0-4095 answers at most 4096 bytes (images.py reads the head only: a whole log can be megabytes, and gh withholds one whose colour it reaches)
ok    the log head's ##[group]Runner Image group, in its first 4096 bytes, holds an Image: line the gate parses (images.image_of_log, the NEW IMAGE line's read) (job 503: ubuntu-26.04)
ok    the anchor PR #7 is merged, with a merge_commit_sha, a base.sha, a head.sha and a base.ref
ok    a merged PR's mergeability never reads as a conflict: mergeable present, true or null, and mergeable_state in the vocabulary, not 'dirty' (what conflict_preflight, await_mergeable and status refuse on)
ok    pulls/<n>/commits serves as many rows as the PR's .commits, oldest first, each with a sha and a string commit.message, the last one the PR's head (warn_series_close's shape)
ok    a merged PR's head.sha is the head it merged at: the merge commit's second parent (confirm()'s merged-head check)
ok    GitHub's merge commit is committed by noreply@github.com with a verified signature (tip_pr_head_verdict's clean-merge test)
ok    commits/<merge sha>/pulls lists the PR it merged, with merged_at, that merge_commit_sha, its head.sha and base.ref (tip_pr_head_verdict's lookup)
ok    `.base.sha` is a SNAPSHOT, not the base the merge was built on: on #7 it differs from the merge commit's first parent
ok    the anchor compare's file list is files[]
ok    every row of the anchor compare's file list carries what this contract selects on (filename: string, status: file-status, patch: string-if-any)
ok    ... and the snapshot is BEHIND that parent (an ancestor, so 'behind' counts read off it undercount)
ok    ... and merge_base_commit is the older side when it is an ancestor
ok    compare/<a>...<b>?per_page=1 carries behind_by, ahead_by, merge_base_commit.sha and files[].filename (the drift fixture's shape)
ok    compare files[] rows carry string filename and status, numeric additions, deletions and changes, and previous_filename absent, null or non-empty (valid_file's shape)
ok    on every compare file that carries a patch, its +/- line counts equal additions/deletions (compare_hunks's consistency test)
ok    a renamed entry carries previous_filename
ok    pulls?state=closed is a list
ok    every row of pulls?state=closed carries what this contract selects on (number: id, merged_at: time-or-null)
ok    on the 1 most recently merged PRs (of the latest 100 closed), base.sha is the merge's first parent or an ancestor of it — never off the base line
ok    pulls?state=open is a list
ok    every row of pulls?state=open carries what this contract selects on (number: id)
ok    the open-PR anchor #12 is open and a draft (reopen it, or make a new one as the header says and point CONTRACT_OPEN_PR at it)
ok    an open PR's pulls/<n> read carries head.sha, base.ref, updated_at, and mergeable (present) in {true,false,null}
ok    ... and head.ref and head.repo.full_name, the branch and the repository branchtip.py reads its tip on
ok    activity?ref=refs/heads/<encode_ref branch>&per_page=1 answers the branch's newest update, which left it at the PR's head, with GitHub's time of it (the head's arrival)
ok    ... and created_at, the review clock's floor, no later than updated_at
ok    ... and a mergeable_state in the vocabulary status_state renders (dirty is CONFLICTS, unknown is not yet computed)
skip  a push made while mergeable_state=dirty gets no pull_request run — needs a dirty PR pushed to under observation; not manufactured here
skip  a push moves the PR's updated_at (the push clock) — the PR carries no push time; measured live on ludics-lite#38, not re-checkable without a push
ok    the reactions feed is a list
ok    every row of the reactions feed carries what this contract selects on (user.login: string)
ok    reactions carry content, user.login and created_at
ok    the app's login carries the [bot] suffix: 'chatgpt-codex-connector[bot]' reacted, and nothing is logged in as bare 'chatgpt-codex-connector'
ok    the approval is a '+1' reaction from the app (the merge gate's 👍)
ok    the issue-comments feed is a list
ok    every row of the issue-comments feed carries what this contract selects on (user.login: string)
ok    issue comments carry numeric id, created_at, updated_at, body and user.login
ok    the app's summary comment carries the codex-pull-request-review-summary machine tag
ok    the paginated inline-comments feed is a list
ok    every row of the paginated inline-comments feed carries what this contract selects on (id: id, user.login: string, pull_request_review_id: id, in_reply_to_id: id-if-any)
ok    the unpaginated inline-comments read is a list
ok    every row of the unpaginated inline-comments read carries what this contract selects on (id: id)
ok    inline comments carry numeric id, pull_request_review_id, commit_id, the original_commit_id poll stamps and folds by, user.login, a non-empty path, body, and the line/original_line pair poll renders
ok    the reviews feed is a list
ok    every row of the reviews feed carries what this contract selects on (id: id, user.login: string)
ok    reviews carry numeric id, state, commit_id, submitted_at (present, null while pending), user.login and a body (poll renders it)
ok    the app's review states are in the vocabulary (the projections filter to the app before classifying; other participants' states are not read)
ok    a round with findings is COMMENTED reviews from the app, and the approval is NOT an APPROVED review (it is the reaction above)
ok    a reply to an inline comment is a COMMENTED review by the replier in the same feed as the app's rounds (so 'new' must be id > watermark, not a count; review 32 by lukstafi)
skip  the flat listing paginates at 30 by default — #9 has 3 inline comments, not more than a page; a larger anchor shows it
ok    the comments feed of review 31 is a list
ok    every row of the comments feed of review 31 carries what this contract selects on (id: id)
ok    a review's own comments endpoint answers with exactly the flat listing's rows for that review, by id (the merge-by-id read; review 31)
ok    the per-review rows carry what poll renders and folds from this feed alone while the flat listing lags: numeric id and pull_request_review_id, commit_id, the original_commit_id the head stamp needs, the position pair the fold keys on, user.login, a non-empty path, body
ok    the reviews feed of each sampled merged PR is a list
ok    every row of the reviews feed of each sampled merged PR carries what this contract selects on (user.login: string, submitted_at: time-or-null, commit_id: sha-or-null)
ok    the issue-comments feed of each sampled merged PR is a list
ok    every row of the issue-comments feed of each sampled merged PR carries what this contract selects on (user.login: string, body: string, created_at: time, updated_at: time)
ok    every Code Review row of the sampled PRs' summaries is Completed or Failed in the allowlisted shape, Completed naming no commit, or Running, dated by an ISO 8601 UTC datetime not in the future (2 rows on 1 PRs; 0 Failed)
ok    every Code Review row's Review trigger cell is a word the gate knows, Manual request, PR opened, New commits, Draft marked ready (_receipt_binding approves a commit-less receipt only on the first two; 2 rows, 1 of them Completed naming no commit)
ok    a findings review is submitted before its row flips to Completed: the app's last review naming the newest Completed row's commit is not after that row, on 1 sampled PRs (status_state's 'nothing since the 👀' rests on it, #453)
ok    the gate's own THREADS_QUERY, sent verbatim, answers #9's reviewThreads as a connection: nodes[], a numeric totalCount and a boolean pageInfo.hasNextPage
ok    every thread carries a non-empty node id (resolve's threadId) and isResolved as a boolean (closed only when literally true)
ok    every thread's first comment carries fullDatabaseId as a decimal string (the BigInt threads.thread_id names a thread by, ahead of databaseId)
ok    every thread's first comment carries originalCommit.oid as a 40-hex SHA, and commit as null or a 40-hex oid (threads.threads_by_head splits the open threads by head on them)
ok    databaseId is not clamped past 2^31: on #9's 3 thread(s) whose first comment id is past it, databaseId is null or the very number fullDatabaseId spells (threads.thread_id's fallback)
ok    on a walk of #9 at 2 a page (2 pages), EVERY page states a numeric totalCount, nodes[] and a boolean hasNextPage, with a non-empty endCursor whenever there is a next page (threads_walk reads the last page's count)
ok    ... and the pages add up: each states the verbatim read's totalCount (3), their rows reach it, and the last says hasNextPage false (threads_walk's whole-read test)
skip  reviewThreads paged past 100 threads — no PR here has more than one page of 100 threads; the paging itself is pinned above on a smaller page of the same query
ok    an unpaginated commits/<sha> read answers ONE default page: 300 of 3333333333333333333333333333333333333333's 301 files (a single read is a truncated diff, which is why commit_files pages, and a list of exactly 300 is what its refusal at 300 catches)
ok    the paginated commits/<sha>?per_page=100 read is files[]
ok    every row of the paginated commits/<sha>?per_page=100 read carries what this contract selects on (filename: string, status: file-status)
ok    commits/<sha>?per_page=100 under --paginate answers a page at a time, each of 100 files but the last, which has 1 to 100 (the page size commit_files asks for is honoured; read: the pages' lengths)
ok    ... and the joined pages are the WHOLE first-parent diff, past 300: 301 rows with distinct, non-empty string filenames (the read commit_files takes as the commit's changed paths is not capped at the default page)
ok    a renamed row carries a non-empty previous_filename (commit_files lists both names as changed paths)
skip  compare's 300-file cap — no compare of that size exists in this repository
EOF
HEALTHY_VERDICTS=${HEALTHY_VERDICTS%$'\n'}

test_a_healthy_world_pins_what_it_can_and_skips_the_rest() {
  local asked world
  world_healthy
  run_contract
  assert_eq "$CONTRACT_RC" 0 "the contract should hold on the healthy world ($CONTRACT_ERR)"
  assert_eq "$(verdicts)" "$HEALTHY_VERDICTS" "the healthy world's verdict lines"
  assert_contains "$CONTRACT_OUT" ", 0 moved," "the verdict should count no moved belief"
  assert_nothing_left "a healthy run"
  # Both directions of the request set: everything asked was answered (or the run would have
  # ended 4), and everything answered was asked — a read the contract stopped making is a dead
  # fixture to remove, not one to keep answering.
  asked=$(tr '/?&=' ',@+~' <"$TEST_ROOT/asked" | sort -u)
  world=$(ls "$WORLD" | sort)
  assert_eq "$asked" "$world" "every answer in the healthy world should be read, and nothing else"
}

# What lets a doctored case run one section: alone, each says exactly what it says in a whole run,
# and nothing of another's but the anchors it stands on. The names, asked of the contract, cover
# every section a whole run prints.
section_text() { # <a run's output> <a section's header line>: the lines under it
  local rest="${1#*"$2"$'\n'}"
  printf '%s\n' "${rest%%$'\n== '*}"
}
test_each_section_alone_says_what_it_says_in_a_whole_run() {
  local whole headers sec sections own seen="" anchors
  world_healthy
  run_contract
  whole=$CONTRACT_OUT
  assert_not_contains "$whole" "PARTIAL:" "a whole run should not call itself partial"
  sourced 'printf "%s\n" "$SECTIONS"'
  sections=$SOURCED_OUT
  anchors="== anchors on $REPO"
  for sec in $sections; do
    run_contract CONTRACT_SECTIONS="$sec"
    assert_eq "$CONTRACT_RC" 0 "section $sec alone should hold on the healthy world ($CONTRACT_ERR)"
    headers=$(grep '^== ' <<<"$CONTRACT_OUT")
    [ "$sec" = anchors ] || headers=$(grep -vxF "$anchors" <<<"$headers")
    own=${headers%%$'\n'*}
    assert_eq "$headers" "$own"$'\n== verdict' "section $sec alone should run no section but its own and the anchors"
    assert_eq "$(section_text "$CONTRACT_OUT" "$own")" "$(section_text "$whole" "$own")" "section $sec alone should say what it says in a whole run"
    assert_contains "$CONTRACT_OUT" "PARTIAL: CONTRACT_SECTIONS selected $sec; of the others, only what these read for themselves was checked" \
      "a partial run's verdict should name the selection"
    assert_nothing_left "section $sec alone"
    seen="$seen$own"$'\n'
  done
  assert_eq "$seen== verdict" "$(grep '^== ' <<<"$whole")" "the names should cover every section of a whole run, in its order"
}

test_a_section_the_contract_does_not_have_is_refused() {
  local names
  world_healthy
  for names in surprise "pulls surprise" "*" "tip_runs"; do
    run_contract CONTRACT_SECTIONS="$names"
    assert_eq "$CONTRACT_RC" 2 "CONTRACT_SECTIONS='$names' should be refused ($CONTRACT_ERR)"
    assert_contains "$CONTRACT_ERR" "CONTRACT_SECTIONS names a section there is not" "the refusal should say why"
    assert_eq "$(cat "$TEST_ROOT/calls")" "" "the refused run should make no read"
    assert_nothing_left "a refused section"
  done
  run_contract CONTRACT_SECTIONS=" "
  assert_eq "$CONTRACT_RC" 2 "a blank CONTRACT_SECTIONS should be refused, not run nothing green ($CONTRACT_ERR)"
  assert_contains "$CONTRACT_ERR" "CONTRACT_SECTIONS names no section" "the refusal should say why"
}

test_a_squash_merged_anchor_skips_the_second_parent_claims() {
  world_healthy
  doctor "repos/$REPO/commits/$M7" '.parents |= .[0:1]'
  unanswer "repos/$REPO/commits/$M7/pulls?per_page=100"
  run_contract CONTRACT_SECTIONS=pulls
  assert_eq "$CONTRACT_RC" 0 "a one-parent anchor should not move a belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "skip  a merged PR's head.sha is the head it merged at: the merge commit's second parent (confirm()'s merged-head check) — #7 was squash- or rebase-merged" \
    "a one-parent anchor should skip the second-parent claim, saying why"
  assert_not_contains "$(verdicts)" "GitHub's merge commit is committed by noreply@github.com" \
    "the clean-merge claim rides on the second parent and should not be made"
  assert_contains "$(verdicts)" "ok    \`.base.sha\` is a SNAPSHOT" "the snapshot claim needs only the first parent and should still pin"
  assert_not_contains "$(cat "$TEST_ROOT/asked")" "/pulls?per_page=100" "the merge commit's PR lookup should not be read"
  assert_nothing_left "a squash-anchor run"
}

# The uncomputed shape GitHub served for a merged PR until 2026-10-27 (null, 'unknown') holds the
# merged-mergeability claim as the computed one does (ludics#818): no reader refuses on it, so a
# return to it is not drift. The claim moves on what they refuse on, the doctored rows below.
test_a_merged_anchor_s_uncomputed_mergeability_still_holds() {
  world_healthy
  doctor "repos/$REPO/pulls/7" '.mergeable = null | .mergeable_state = "unknown"'
  run_contract CONTRACT_SECTIONS=pulls
  assert_eq "$CONTRACT_RC" 0 "a merged anchor answering null/'unknown' should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    a merged PR's mergeability never reads as a conflict" "the merged-mergeability claim should pin"
  assert_nothing_left "an uncomputed-anchor run"
}

# The open-PR anchor (ludics#825): the open-PR claims are made on it when nothing else is open,
# and an anchor that stopped being an open draft is a MOVED that names it -- never a quiet skip.
test_the_open_pr_anchor_keeps_the_open_pr_claims_made() {
  local R="repos/$REPO"
  # The anchor alone: the open list's page is empty, and the claims are still made, on it.
  world_healthy
  answer "$R/pulls?state=open&per_page=10" '[]'
  run_contract CONTRACT_SECTIONS=pulls
  assert_eq "$CONTRACT_RC" 0 "an open anchor with nothing else open should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    an open PR's pulls/<n> read carries head.sha, base.ref, updated_at, and mergeable" \
    "the open-PR claims should be made on the anchor"
  assert_contains "$(verdicts)" "ok    the open-PR anchor #12 is open and a draft" "the anchor claim should pin"
  assert_not_contains "$(verdicts)" "skip  open PRs' mergeability and clock fields" "nothing should skip while the anchor is open"
  assert_contains "$(cat "$TEST_ROOT/asked")" "$R/pulls/12" "the anchor should be read though the list does not hold it"
  assert_nothing_left "an anchor-only run"

  # The anchor closed, nothing else open: the one MOVED names it, and the claims skip saying why.
  world_healthy
  answer "$R/pulls?state=open&per_page=10" '[]'
  doctor "$R/pulls/12" '.state = "closed"'
  run_contract CONTRACT_SECTIONS=pulls
  assert_eq "$CONTRACT_RC" 1 "a closed anchor should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED the open-PR anchor #12 is open and a draft" "a closed anchor should be a MOVED that names it"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "the closed anchor should be the one MOVED"
  assert_contains "$(verdicts)" "skip  open PRs' mergeability and clock fields — no open PR right now, and the anchor #12 is not open — see the MOVED above" \
    "the open-PR claims should skip, pointing at the anchor"
  assert_nothing_left "a closed-anchor run"

  # The anchor closed, another PR open: the claims are made on that one, and the closed anchor's
  # row is not among them.
  world_healthy
  answer "$R/pulls?state=open&per_page=10" '[{"number":13}]'
  answer "$R/pulls/13" "{\"number\":13,\"state\":\"open\",\"draft\":false,\"head\":{\"sha\":\"$H13\",\"ref\":\"topic\",\"repo\":{\"full_name\":\"o/n\"}},\"base\":{\"ref\":\"main\"},\"created_at\":\"2026-09-30T09:00:00Z\",
    \"updated_at\":\"2026-09-30T09:30:00Z\",\"mergeable\":true,\"mergeable_state\":\"clean\"}"
  doctor "repos/o/n/activity?ref=refs/heads/topic&per_page=1" ".[0].after = \"$H13\""
  doctor "$R/pulls/12" '.state = "closed" | .mergeable_state = "surprise"'
  run_contract CONTRACT_SECTIONS=pulls
  assert_eq "$CONTRACT_RC" 1 "a closed anchor beside an open PR should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED the open-PR anchor #12 is open and a draft" "the closed anchor should be the MOVED"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "a closed anchor's own fields should not be judged as an open PR's"
  assert_contains "$(verdicts)" "ok    ... and a mergeable_state in the vocabulary status_state renders" "the open PR's claims should be made"
  assert_contains "$CONTRACT_OUT" "open PRs: #13 clean" "only the open PR should be among the open PRs read"
  assert_nothing_left "a closed-anchor run beside an open PR"

  # No anchor named (another repository's run): a skip that says what to set, and the open list's
  # own PRs judged as before.
  world_healthy
  run_contract CONTRACT_SECTIONS=pulls CONTRACT_OPEN_PR=
  assert_eq "$CONTRACT_RC" 0 "a run naming no anchor should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "skip  the open-PR anchor is an open draft — set CONTRACT_OPEN_PR to a long-lived draft PR" \
    "a run naming no anchor should say so"
  assert_contains "$(verdicts)" "ok    an open PR's pulls/<n> read carries" "the listed open PR should still be judged"
  run_contract CONTRACT_SECTIONS=pulls CONTRACT_OPEN_PR=12x
  assert_eq "$CONTRACT_RC" 2 "an anchor that is not a PR number should be refused ($CONTRACT_ERR)"
  assert_contains "$CONTRACT_ERR" "CONTRACT_OPEN_PR must be a PR number, got '12x'" "the refusal should name the value"
  assert_nothing_left "a refused-anchor run"
}

# The Review-trigger belief names the gate's own vocabulary (state.REVIEW_TRIGGERS, read from the
# gate rather than restated), and a sample with no commit-less Completed row says so as a skip
# beside the claim rather than as a pass about rows it never saw (ludics#825).
test_the_review_trigger_claim_is_the_gate_s_vocabulary() {
  local R="repos/$REPO" words
  words=$("$GATE_PY" -c 'import sys; sys.stdout.reconfigure(newline="\n")
from ludics.prreview.state import REVIEW_TRIGGERS; print(", ".join(REVIEW_TRIGGERS))')
  world_healthy
  run_contract CONTRACT_SECTIONS=summary
  assert_contains "$(verdicts)" "ok    every Code Review row's Review trigger cell is a word the gate knows, $words (" \
    "the claim should name the gate's vocabulary"
  world_healthy
  doctor "$R/issues/7/comments?per_page=100" '.[0:1]'
  run_contract CONTRACT_SECTIONS=summary
  assert_eq "$CONTRACT_RC" 0 "a sample with no commit-less row should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    every Code Review row's Review trigger cell is a word the gate knows, $words (_receipt_binding approves a commit-less receipt only on the first two; 1 rows, 0 of them Completed naming no commit)" \
    "the claim should still be made on the stamped rows"
  assert_contains "$(verdicts)" "skip  a Completed row naming no commit carries a known Review trigger, live — none among the sampled 1 rows" \
    "a sample with no commit-less row should say so"
  assert_nothing_left "a run with no commit-less row"
}

# One response moved at a time, each a field or a word some projection reads: the pin that names
# it must say MOVED, and it alone, and the run must end 1 with every other claim still made. A row
# starts with the sections that read the endpoint it doctors, all of them, so "alone" is judged on
# every claim the response could move.
# The review-state row is the #278 shape: a vocabulary pin that cannot fail passed {state:
# "surprise"}; this one must not.
test_a_doctored_response_moves_its_pin_and_only_it() {
  local row sections endpoint filter belief R="repos/$REPO"
  for row in \
    "tip-runs check-runs^$R/actions/runs?head_sha=$TIP&per_page=100^.workflow_runs[1] |= del(.created_at)^MOVED every row carries the fields the fold indexes" \
    "tip-runs check-runs^$R/actions/runs?head_sha=$TIP&per_page=100^.workflow_runs[0] |= (.status = \"surprise\" | .conclusion = null)^MOVED every row of the tip's runs feed carries what this contract selects on" \
    "tip-runs check-runs^$R/actions/runs?head_sha=$TIP&per_page=100^.workflow_runs[0] |= del(.conclusion)^MOVED every row carries conclusion (present, null until completed) and it is in the vocabulary" \
    "base-runs^$R/actions/workflows?per_page=100^.workflows[0].state = \"paused\"^MOVED every workflow carries a state drawn from the vocabulary" \
    "base-runs^$R/actions/workflows?per_page=100^{workflows: []}^MOVED this repository's workflows fit the single page cmd_base reads" \
    "base-runs^$R/actions/workflows?per_page=100^{total_count: 1, workflows: []}^MOVED this repository's workflows fit the single page cmd_base reads" \
    "run-jobs check-runs^$R/actions/runs/201/jobs?per_page=100^.jobs[0] |= del(.completed_at)^MOVED jobs[] rows carry an ISO created_at, and every finished job an ISO completed_at" \
    "check-runs^$R/commits/$TIP/check-runs?filter=latest&per_page=100^.check_runs[0].conclusion = \"surprise\"^MOVED check-run conclusions are in the vocabulary" \
    "check-runs^$R/commits/$TIP/check-runs?filter=latest&per_page=100^.check_runs[1].conclusion = null^MOVED every check run carries a status string, never \"completed\" while its conclusion is null" \
    "anchors^$R/git/ref/heads/main^.object.sha = \"$H12\"^MOVED git/ref/heads/<encode_ref branch> answers one ref" \
    "anchors^$R/git/ref/heads/main^[.]^MOVED git/ref/heads/<encode_ref branch> answers one ref" \
    "pulls^$R/pulls/12^.head.repo = null^MOVED ... and head.ref and head.repo.full_name" \
    "pulls^repos/o/n/activity?ref=refs/heads/topic&per_page=1^.[0].after = \"$TIP\"^MOVED activity?ref=refs/heads/<encode_ref branch>" \
    "pulls^repos/o/n/activity?ref=refs/heads/topic&per_page=1^.[0] |= del(.timestamp)^MOVED activity?ref=refs/heads/<encode_ref branch>" \
    "pulls^$R/commits/$M7^.commit.verification.verified = false^MOVED GitHub's merge commit is committed by noreply@github.com" \
    "pulls^$R/pulls/7^.mergeable = false^MOVED a merged PR's mergeability never reads as a conflict" \
    "pulls^$R/pulls/7^.mergeable_state = \"dirty\"^MOVED a merged PR's mergeability never reads as a conflict" \
    "pulls^$R/pulls/7^del(.mergeable)^MOVED a merged PR's mergeability never reads as a conflict" \
    "pulls^$R/pulls/7^.mergeable_state = \"surprise\"^MOVED a merged PR's mergeability never reads as a conflict" \
    "pulls^$R/pulls/12^.mergeable_state = \"surprise\"^MOVED ... and a mergeable_state in the vocabulary" \
    "pulls^$R/pulls/12^.draft = false^MOVED the open-PR anchor #12 is open and a draft" \
    "summary^$R/issues/7/comments?per_page=100^.[0].body |= sub(\"New commits\"; \"Ready for review\")^MOVED every Code Review row's Review trigger cell is a word the gate knows" \
    "summary^$R/issues/7/comments?per_page=100^.[1].body |= sub(\" [|] PR opened [|]\"; \" |\")^MOVED every Code Review row's Review trigger cell is a word the gate knows" \
    "reviewer^$R/pulls/9/reviews?per_page=100^.[2].state = \"surprise\"^MOVED the app's review states are in the vocabulary" \
    "reviewer^$R/pulls/9/comments?per_page=100^.[1] |= del(.original_line)^MOVED inline comments carry numeric id" \
    "reviewer^$R/pulls/9/reviews/31/comments?per_page=100^.[1] |= del(.original_position)^MOVED the per-review rows carry what poll renders" \
    "threads^graphql?pr=9&first=100&after=-^.data.repository.pullRequest.reviewThreads.nodes[0].isResolved = \"true\"^MOVED every thread carries a non-empty node id (resolve's threadId) and isResolved as a boolean" \
    "threads^graphql?pr=9&first=2&after=c2^.data.repository.pullRequest.reviewThreads.totalCount = 4^MOVED ... and the pages add up: each states the verbatim read's totalCount (3)" \
    "threads^graphql?pr=9&first=100&after=-^.data.repository.pullRequest.reviewThreads.nodes[0].comments.nodes[0].databaseId = 2147483647^MOVED databaseId is not clamped past 2^31" \
    "threads^graphql?pr=9&first=100&after=-^.data.repository.pullRequest.reviewThreads.nodes[1].comments.nodes[0].originalCommit = null^MOVED every thread's first comment carries originalCommit.oid as a 40-hex SHA" \
    "threads^graphql?pr=9&first=100&after=-^.data.repository.pullRequest.reviewThreads.nodes[2].comments.nodes[0].commit = {oid: \"abc1234\"}^MOVED every thread's first comment carries originalCommit.oid as a 40-hex SHA" \
    "commit-files^repos/$WIDE_REPO/commits/$WIDE^.files |= .[:30]^MOVED an unpaginated commits/<sha> read answers ONE default page"; do
    IFS='^' read -r sections endpoint filter belief <<<"$row"
    world_healthy
    doctor "$endpoint" "$filter"
    run_contract CONTRACT_SECTIONS="$sections"
    assert_eq "$CONTRACT_RC" 1 "doctoring $endpoint with '$filter' should end the run 1 ($CONTRACT_ERR)"
    assert_contains "$(verdicts)" "$belief" "doctoring $endpoint with '$filter' should move its pin"
    assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "doctoring $endpoint with '$filter' should move that pin alone"
    assert_contains "$CONTRACT_OUT" ", 1 moved," "the verdict should count the one moved belief"
    assert_nothing_left "a run that moved"
  done
}

# One doctored case per feed read_feed reads (ludics#1638): a row that moved, in a field the contract
# selects, joins or builds a request on, is that feed's own MOVED, made before the use -- never a skip
# that calls the feed empty, another claim's MOVED, or a jq that stops on the row and ends the run
# there. `again` ahead of the endpoint doctors its second read
# alone, the feed that moves while the contract runs. <then> is a line that shows what the moved feed
# keeps from being claimed. The three feeds not here have cases of their own: the
# repository-wide runs and the green run's check runs below, and this job's own head, read under
# Actions only, next.
test_a_moved_row_is_its_feed_s_own_moved_before_any_use() {
  local row sections endpoint filter feed then R="repos/$REPO" U="its input is not usable — see the MOVED above"
  local superseded="skip  filter=latest drops a re-run's superseded attempt — $U"
  for row in \
    "tip-runs check-runs^$R/actions/runs?head_sha=$TIP&per_page=100^.workflow_runs[0] = \"bad\"^the tip's runs feed^skip  the row-level claims on the tip's runs — $U" \
    "tip-runs check-runs^again $R/actions/runs?head_sha=$TIP&per_page=100^.workflow_runs[0].check_suite_id = null^the tip's runs feed, read again after its check runs,^$superseded" \
    "tip-runs check-runs^again $R/actions/runs?head_sha=$TIP&per_page=100^.workflow_runs[1].status = \"surprise\"^the tip's runs feed, read again after its check runs,^$superseded" \
    "base-runs^$R/actions/workflows?per_page=100^.workflows[0].id = \"eleven\"^the workflow list^skip  the row-level claims on the workflow list — $U" \
    "base-runs^$R/actions/workflows/11/runs?branch=main&event=push&per_page=10^.workflow_runs[0] = \"bad\"^workflow 11's branch-and-event feed^skip  the branch-and-event runs feed — $U" \
    "run-jobs^$R/actions/runs/201/jobs?per_page=100^.jobs[0].name = null^the jobs feed of run 201 (the latest red run: failure)^skip  the row-level claims on the red run's jobs — $U" \
    "check-runs^$R/actions/runs/202/jobs?per_page=100^.jobs[0] = \"bad\"^the jobs feed of each of the tip's newest 10 runs^skip  every github-actions check run of the tip's newest 10 runs is named after a job of ITS run (the advisory deny-list matches JOB names) — $U" \
    "check-runs^$R/commits/$TIP/check-runs?filter=latest&per_page=100^.check_runs[0].check_suite = \"402\"^the tip's check-runs read under filter=latest^skip  the row-level claims on the tip's check runs — $U" \
    "check-runs^$R/commits/$TIP/check-runs?filter=all&per_page=100^.check_runs[2] = \"bad\"^the tip's check-runs read under filter=all^$superseded" \
    "pulls summary^$R/pulls?state=closed&sort=updated&direction=desc&per_page=100^.[0].number = \"7\"^pulls?state=closed^skip  the summary rows of recent merged PRs — $U" \
    "pulls summary^$R/pulls?state=closed&sort=updated&direction=desc&per_page=100^.[1] |= del(.merged_at)^pulls?state=closed^skip  base.sha stays on the base line across recently merged PRs — $U" \
    "pulls^$R/pulls?state=open&per_page=10^.[0].number = \"12\"^pulls?state=open^ok    the open-PR anchor #12 is open and a draft" \
    "reviewer^$R/issues/9/reactions?per_page=100^.[0].user = \"bad\"^the reactions feed^skip  the claims on the app's reactions — $U" \
    "reviewer^$R/issues/9/comments?per_page=100^.[0].user = \"bad\"^the issue-comments feed^skip  the claims on the app's summary comment — $U" \
    "reviewer^$R/pulls/9/comments?per_page=100^.[2].user = \"bad\"^the paginated inline-comments feed^skip  the claims on which review an inline comment belongs to — $U" \
    "reviewer^$R/pulls/9/comments?per_page=100^.[2].in_reply_to_id = \"900\"^the paginated inline-comments feed^skip  the claims on which review an inline comment belongs to — $U" \
    "reviewer^$R/pulls/9/comments^.[0].id = null^the unpaginated inline-comments read^skip  the flat listing paginates at 30 by default — $U" \
    "reviewer^$R/pulls/9/reviews?per_page=100^.[0].id = \"31\"^the reviews feed^skip  the claims on the app's reviews — $U" \
    "reviewer^$R/pulls/9/reviews/31/comments?per_page=100^.[0] = \"bad\"^the comments feed of review 31^skip  a review's own comments endpoint answers with the flat listing's rows for that review — $U" \
    "summary^$R/pulls/7/reviews?per_page=100^.[0] |= del(.submitted_at)^the reviews feed of each sampled merged PR^skip  the summary rows of recent merged PRs — $U" \
    "summary^$R/issues/7/comments?per_page=100^.[0].user = \"bad\"^the issue-comments feed of each sampled merged PR^skip  the summary rows of recent merged PRs — $U" \
    "pulls^$R/compare/$B7...$P1?per_page=1^.files[1].status = \"surprise\"^the anchor compare's file list^skip  the compare's file rows — $U" \
    "commit-files^repos/$WIDE_REPO/commits/$WIDE?per_page=100^if (.files | length) == 1 then .files[0] |= del(.status) else . end^the paginated commits/<sha>?per_page=100 read^skip  the claims on the wide commit's joined pages — $U"; do
    IFS='^' read -r sections endpoint filter feed then <<<"$row"
    world_healthy
    case "$endpoint" in
    "again "*) endpoint=${endpoint#again }; doctor_again "$endpoint" "$filter" ;;
    *) doctor "$endpoint" "$filter" ;;
    esac
    run_contract CONTRACT_SECTIONS="$sections"
    assert_eq "$CONTRACT_RC" 1 "doctoring $endpoint with '$filter' should end the run 1 ($CONTRACT_ERR)"
    assert_contains "$(verdicts)" "MOVED every row of $feed carries what this contract selects on" "doctoring $endpoint with '$filter' should be the feed's own MOVED"
    assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "doctoring $endpoint with '$filter' should move nothing else"
    assert_contains "$CONTRACT_OUT" "{\"read\":\"$endpoint\",\"row\":" "the MOVED should name the read and the row"
    assert_contains "$(verdicts)" "$then" "the claims behind the moved feed should say so"
    assert_nothing_left "a run whose feed moved"
  done
}

# This job's own head is read under Actions only. Its claims compare a null and an order, which a
# dropped field would satisfy, so each of those fields is the feed's to hold, on the push-less head of a
# pull request and on the several rows a scheduled run orders.
test_this_job_s_own_head_is_read_as_a_feed() {
  local own="repos/$REPO/actions/runs?head_sha=$HS&per_page=100" name="this job's own head's runs feed" filter
  local env=(CONTRACT_SECTIONS=tip-runs GITHUB_RUN_ID=204 CONTRACT_OWN_HEAD="$HS" GITHUB_EVENT_NAME=schedule)
  local world='{"total_count":2,"workflow_runs":['"$(run_row 204 11 404 schedule in_progress null 2026-09-30T11:00:00Z "$HS"),$(run_row 203 11 403 push completed '"success"' 2026-09-30T10:00:10Z "$HS")"']}'
  world_healthy
  answer "$own" "$world"
  run_contract "${env[@]}"
  assert_eq "$CONTRACT_RC" 0 "an unfinished own run on its head should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    this job's own run (id 204) is a row on its head, unfinished, with no conclusion" "the own run should be claimed"
  assert_contains "$(verdicts)" "ok    on a schedule run, runs?head_sha= for this job's own head (2 rows) is newest-first" "the order should be claimed"
  for filter in '.workflow_runs[0].id = "204"' '.workflow_runs[0] |= del(.conclusion)' '.workflow_runs[0].status = "surprise"' '.workflow_runs[] |= del(.created_at)'; do
    answer "$own" "$world"
    doctor "$own" "$filter"
    run_contract "${env[@]}"
    assert_eq "$CONTRACT_RC" 1 "'$filter' on the own head should end the run 1 ($CONTRACT_ERR)"
    assert_contains "$(verdicts)" "MOVED every row of $name carries what this contract selects on" "'$filter' should be the feed's own MOVED"
    assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "'$filter' should be the one MOVED"
  done
  answer "$own" '{"total_count":0}'
  run_contract "${env[@]}"
  assert_eq "$CONTRACT_RC" 1 "a moved wrapper on the own head should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED $name is workflow_runs[]" "the wrapper claim should move"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "the moved wrapper should be the one MOVED"
}

# With one run on the tip the order is claimed on the repository-wide feed, whose times must be there.
test_the_fallback_order_claim_needs_its_times() {
  local R="repos/$REPO"
  world_healthy
  doctor "$R/actions/runs?head_sha=$TIP&per_page=100" '.workflow_runs |= .[0:1]'
  run_contract CONTRACT_SECTIONS=tip-runs
  assert_eq "$CONTRACT_RC" 0 "a one-run tip should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    actions/runs comes back newest-first" "the order should be claimed on the repository-wide feed"
  doctor "$R/actions/runs?per_page=100" '.workflow_runs[] |= del(.created_at)'
  run_contract CONTRACT_SECTIONS=tip-runs
  assert_eq "$CONTRACT_RC" 1 "rows with no time should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED $RUNS_ROW_CLAIM" "the feed's row claim should move"
  assert_contains "$(verdicts)" "skip  actions/runs comes back newest-first" "nothing should be ordered by absent times"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "that should be the one MOVED"
}

# No workflow at all, and a count that says so: a valid answer, with nothing to ask per workflow.
test_a_repository_with_no_workflow_moves_nothing() {
  world_healthy
  doctor "repos/$REPO/actions/workflows?per_page=100" '{total_count: 0, workflows: []}'
  run_contract CONTRACT_SECTIONS=base-runs
  assert_eq "$CONTRACT_RC" 0 "an empty workflow list counted zero should move no belief ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    this repository's workflows fit the single page cmd_base reads, by the total_count beside them (0 of a page of 100)" "the count should be claimed"
  assert_contains "$(verdicts)" "skip  the row-level claims on the workflow list — the repository lists no workflow" "the row claims should say why they skip"
}

# The filter=latest belief while a job of the tip is re-run (ludics#1638, the shape of run 47777577521):
# run 201's previous attempt, check run 501, has left filter=latest and its new attempt has no row there
# yet. In flight on either side of the check reads, or at a raised run_attempt after them, the suite is
# set aside; the same rows of a suite that stood still are the MOVED the belief exists for.
rerun_world() { # <run 201's state before the check reads, as a jq update> <the same, after them>
  local runs="repos/$REPO/actions/runs?head_sha=$TIP&per_page=100"
  world_healthy
  doctor "repos/$REPO/commits/$TIP/check-runs?filter=latest&per_page=100" 'del(.check_runs[1])'
  doctor_again "$runs" ".workflow_runs[1] |= ($2)"
  doctor "$runs" ".workflow_runs[1] |= ($1)"
}
test_a_suite_with_an_attempt_in_flight_is_set_aside() {
  local row before after flying='.status = "in_progress" | .conclusion = null | .run_attempt = 2' ended='.run_attempt = 2'
  for row in "$flying^$flying" "$flying^$ended" ".^$flying" ".^$ended"; do
    IFS='^' read -r before after <<<"$row"
    rerun_world "$before" "$after"
    run_contract CONTRACT_SECTIONS="tip-runs check-runs"
    assert_eq "$CONTRACT_RC" 0 "a re-run going from '$before' to '$after' should move no belief ($CONTRACT_ERR)"
    assert_contains "$(verdicts)" "skip  filter=latest drops a re-run's superseded attempt — no finished re-run on the tip" "with every such row set aside there is nothing to judge"
    assert_contains "$(verdicts)" "and 2 in a suite with an attempt in flight set aside)" "the rows set aside should be counted"
    assert_nothing_left "a run beside a re-run"
  done
}
test_a_settled_suite_s_lost_attempt_still_moves_the_belief() {
  rerun_world . .
  run_contract CONTRACT_SECTIONS="tip-runs check-runs"
  assert_eq "$CONTRACT_RC" 1 "an attempt filter=latest lost with nothing in flight should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED every check run filter=all has that filter=latest lacks (2, with 0 created between the two reads and 0 in a suite with an attempt in flight set aside)" \
    "the belief should still be able to fail"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "that belief should be the one MOVED"
}
# Setting a suite aside is that suite's alone: another's superseded attempt is judged beside it.
test_a_suite_in_flight_leaves_the_others_judged() {
  local flying='.status = "in_progress" | .conclusion = null | .run_attempt = 2' all="repos/$REPO/commits/$TIP/check-runs?filter=all&per_page=100"
  rerun_world "$flying" "$flying"
  doctor "$all" ".check_runs += [$(check_run 499 test 402 failure 202)]"
  run_contract CONTRACT_SECTIONS="tip-runs check-runs"
  assert_eq "$CONTRACT_RC" 0 "a superseded attempt beside a re-run should hold ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "ok    every check run filter=all has that filter=latest lacks (1, with 0 created between the two reads and 2 in a suite with an attempt in flight set aside)" \
    "the settled suite's attempt should be judged"
  doctor "$all" '.check_runs[-1].name = "gone"'
  run_contract CONTRACT_SECTIONS="tip-runs check-runs"
  assert_eq "$CONTRACT_RC" 1 "a settled suite's lost attempt beside a re-run should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED every check run filter=all has that filter=latest lacks (1, " "the suite in flight should not hide it"
}

# gh's withheld-answer refusal is exit 6 only as the gate recognizes it, core.gh_withheld_escapes on
# stderr's whole first line, and at once (re-sending is withheld again); the same words anywhere
# else -- inside gh's own error, or quoted by a page printed before a 502 -- are not it.
test_api_takes_gh_s_withheld_refusal_alone_as_exit_6() {
  world_healthy
  sourced 'api "repos/'"$REPO"'"' CONTRACT_FIXTURE_FAIL_LINE="$GATE_WITHHELD"
  assert_eq "$SOURCED_RC" 6 "gh's exact refusal should exit 6 ($SOURCED_ERR)"
  assert_eq "$(wc -l <"$TEST_ROOT/calls" | tr -d ' ')" 1 "a withheld answer should be asked once"
  assert_eq "$(cat "$TEST_ROOT/sleeps")" "" "a withheld answer should take no backoff"
  assert_contains "$SOURCED_ERR" "gh withheld the answer for its terminal escape sequences" "the message should say so"
  assert_nothing_left "a withheld read"
}
test_api_does_not_take_the_refusal_inside_another_error_as_exit_6() {
  world_healthy
  sourced 'api "repos/'"$REPO"'"' CONTRACT_FIXTURE_FAIL="$GATE_WITHHELD"
  assert_eq "$SOURCED_RC" 3 "the refusal's words inside another error line should be retried into transport ($SOURCED_ERR)"
  assert_eq "$(wc -l <"$TEST_ROOT/calls" | tr -d ' ')" 3 "that read should be tried three times"
}
test_api_does_not_take_a_page_quoting_the_refusal_as_exit_6() {
  world_healthy
  sourced 'api --paginate "repos/'"$REPO"'"' CONTRACT_FIXTURE_FAIL_LINE="gh: Server Error (HTTP 502)" \
    CONTRACT_FIXTURE_FAIL_STDOUT="[{\"body\":\"$GATE_WITHHELD\"}]"
  assert_eq "$SOURCED_RC" 3 "a page quoting the refusal before a 502 should be retried into transport ($SOURCED_ERR)"
  assert_eq "$(wc -l <"$TEST_ROOT/calls" | tr -d ' ')" 3 "that read should be tried three times"
}

# The two shapes images.py's NEW IMAGE line, jobsteps.py and the cancellation notice rest on
# (ludics#975), each moved on its own, one case each (one refusal per case, so a control on the
# base shows every one): the sample's check-run URL, and its log head's Runner Image group within
# the gate's Range, which the fixture serves as GitHub does (the bytes asked for, or the whole log
# when CONTRACT_FIXTURE_RANGE_IGNORED=1) and withholds as gh does when they hold an escape; and the
# fields the sample is selected on, in the reads it is drawn from.
URL_CLAIM="a green Actions job's check-run html_url"
IMAGE_CLAIM="the log head's ##[group]Runner Image group"
RANGE_CLAIM="the job-log read under Range"
SAMPLE_CLAIMS="a green job's check-run URL and its log head's Runner Image"
SAMPLE_ROW_CLAIM="every row of the green run's head's check-runs read carries what this contract selects on"
RUNS_WRAPPER_CLAIM="the repository-wide actions/runs?per_page=100 read is workflow_runs[]"
RUNS_ROW_CLAIM="every row of the repository-wide actions/runs?per_page=100 read carries what this contract selects on"
sample_url() { # <the sample check run's html_url, as a jq string body>
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" ".check_runs[0].html_url = \"$1\""
}
sample_log() { # <the sample job's log>
  world_healthy
  answer_log "repos/$REPO/actions/jobs/503/logs" "$1"
}
moves_alone() { # <the MOVED belief's prefix> <another verdict line's prefix> [VAR=value...]
  local moved="$1" stated="$2" sections=green-job
  shift 2
  case "$moved" in
  "$RUNS_WRAPPER_CLAIM" | "$RUNS_ROW_CLAIM") sections="run-jobs green-job" ;; # the feed's two readers
  esac
  run_contract CONTRACT_SECTIONS="$sections" "$@"
  assert_eq "$CONTRACT_RC" 1 "the doctored sample should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED $moved" "the doctored sample should move its pin"
  assert_contains "$(verdicts)" "$stated" "the doctored sample should leave the other claims as stated"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "the doctored sample should move that pin alone"
  assert_nothing_left "a doctored sample"
}

test_a_job_url_on_jobs_moves_the_url_claim() {
  sample_url "https://github.com/$REPO/actions/runs/203/jobs/503"
  moves_alone "$URL_CLAIM" "skip  the green job's log-head claims — no job id to read the log of"
}
test_a_job_url_under_an_attempt_moves_the_url_claim() {
  sample_url "https://github.com/$REPO/actions/runs/203/attempts/1/job/503"
  moves_alone "$URL_CLAIM" "skip  the green job's log-head claims — no job id"
}
test_a_job_url_in_another_repository_moves_the_url_claim() {
  sample_url "https://github.com/other/repo/actions/runs/203/job/503"
  moves_alone "$URL_CLAIM" "skip  the green job's log-head claims — no job id"
}
test_a_job_url_naming_another_run_moves_the_url_claim_and_reads_no_log() {
  sample_url "https://github.com/$REPO/actions/runs/202/job/503"
  moves_alone "$URL_CLAIM" "skip  the green job's log-head claims — the URL names run 202, not the sampled run"
}
test_a_job_url_with_a_trailing_newline_moves_the_url_claim() {
  sample_url "https://github.com/$REPO/actions/runs/203/job/503\\n"
  moves_alone "$URL_CLAIM" "skip  the green job's log-head claims — no job id"
}
test_a_renamed_image_line_moves_the_image_claim() {
  local log
  log=$(runner_log)
  sample_log "${log/Image: ubuntu-26.04/Image name: ubuntu-26.04}"
  moves_alone "$IMAGE_CLAIM" "ok    $RANGE_CLAIM"
}
test_a_renamed_runner_image_group_moves_the_image_claim() {
  local log
  log=$(runner_log)
  sample_log "${log/Runner Image$'\n'/Runner image$'\n'}"
  moves_alone "$IMAGE_CLAIM" "ok    $RANGE_CLAIM"
}
test_a_malformed_image_name_moves_the_image_claim() {
  local log
  log=$(runner_log)
  sample_log "${log/Image: ubuntu-26.04/Image: ubuntu 26.04}"
  moves_alone "$IMAGE_CLAIM" "ok    $RANGE_CLAIM"
}
test_an_image_group_past_the_head_moves_the_image_claim() {
  sample_log "$(runner_log 50)"
  moves_alone "$IMAGE_CLAIM" "ok    $RANGE_CLAIM"
}
test_colour_in_the_head_is_withheld_and_moves_the_image_claim() {
  local log
  log=$(runner_log)
  sample_log "${log/Ubuntu/$'\033'[1mUbuntu$'\033'[0m}"
  moves_alone "$IMAGE_CLAIM" "skip  $RANGE_CLAIM: bytes=0-4095 answers at most 4096 bytes (images.py reads the head only: a whole log can be megabytes, and gh withholds one whose colour it reaches) — gh withheld the answer"
}
test_an_ignored_range_reaching_colour_is_withheld_and_moves_the_image_claim() {
  world_healthy
  moves_alone "$IMAGE_CLAIM" "skip  $RANGE_CLAIM" CONTRACT_FIXTURE_RANGE_IGNORED=1
}
test_an_ignored_range_moves_the_range_claim() {
  local log
  log=$(runner_log)
  sample_log "${log//$'\033'/}"
  moves_alone "$RANGE_CLAIM" "ok    $IMAGE_CLAIM" CONTRACT_FIXTURE_RANGE_IGNORED=1
}
# The Range ignored AND the group past the gate's head: the parse reads the head alone, so an Image
# line the whole answer holds past it does not pass.
test_an_ignored_range_does_not_let_an_image_past_the_head_pass() {
  local log
  log=$(runner_log 50)
  sample_log "${log//$'\033'/}"
  run_contract CONTRACT_SECTIONS=green-job CONTRACT_FIXTURE_RANGE_IGNORED=1
  assert_eq "$CONTRACT_RC" 1 "the run should end 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED $RANGE_CLAIM" "the Range claim should move"
  assert_contains "$(verdicts)" "MOVED $IMAGE_CLAIM" "an Image line past the head should not pass"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 2 "those two should be the only MOVED"
}
test_a_sample_runs_feed_without_its_wrapper_moves_its_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" 'del(.workflow_runs)'
  moves_alone "$RUNS_WRAPPER_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_run_without_its_suite_id_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0] |= del(.check_suite_id)'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_head_s_check_runs_without_their_wrapper_move_its_claim() {
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" 'del(.check_runs)'
  moves_alone "the green run's head's check-runs read is check_runs[]" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_check_run_without_its_suite_id_moves_the_check_row_claim() {
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" '.check_runs[0] |= del(.check_suite)'
  moves_alone "$SAMPLE_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_check_run_without_its_app_slug_moves_the_check_row_claim() {
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" '.check_runs[0] |= del(.app)'
  moves_alone "$SAMPLE_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
# A value of the right type that the selection or its guard cannot use is a MOVED too: the sample
# accepts only the contract's vocabularies and the ids its guard accepts, and a feed whose rows
# moved is not sampled past them (the next green row would be a sample nobody chose).
test_a_sample_run_with_a_surprise_status_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].status = "surprise"'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_run_with_an_object_conclusion_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].conclusion = {name: "success"}'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_run_with_a_negative_suite_id_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].check_suite_id = -1'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_run_with_a_negative_id_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].id = -1'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
# A word is a scalar string equal to a vocabulary entry: an array holding one is not (jq's `index`
# would find it as a subsequence); a sha is 40 characters, so a trailing LF a regex `$` passes is not.
test_a_sample_run_with_an_array_status_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].status = ["completed"]'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_run_with_an_array_conclusion_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].conclusion = ["success"]'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_run_whose_head_sha_ends_in_a_newline_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0].head_sha += "\n"'
  moves_alone "$RUNS_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_sample_check_run_with_an_array_conclusion_moves_the_check_row_claim() {
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" '.check_runs[0].conclusion = ["success"]'
  moves_alone "$SAMPLE_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
# A row that moved stops the section at its pin: no selector reads it (a string `app` would stop
# jq in the selector, an exit the reporter misnames).
test_a_sample_check_run_with_a_string_app_moves_the_check_row_claim() {
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" '.check_runs[0].app = "github-actions"'
  moves_alone "$SAMPLE_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}
# The repository-wide runs feed is validated once, at its first read, before either selector reads
# it or a request is built on it: a sha with a character outside the alphabet (a 39-digit sha plus
# an LF, on a row nobody samples), a row that is not an object, and an id that is a string each
# move its row claim, and neither the red run's jobs nor the sample is read.
test_a_runs_row_sha_with_a_newline_inside_its_40_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[-1].head_sha |= (.[0:39] + "\n")'
  moves_alone "$RUNS_ROW_CLAIM" "skip  $SAMPLE_CLAIMS — its input is not usable"
}
test_a_runs_row_that_is_not_an_object_moves_the_runs_row_claim() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[0] = "bad"'
  moves_alone "$RUNS_ROW_CLAIM" "skip  a red run's jobs name the red job — its input is not usable"
}
test_a_red_run_with_a_string_id_moves_the_runs_row_claim_before_its_jobs_are_read() {
  world_healthy
  doctor "repos/$REPO/actions/runs?per_page=100" '.workflow_runs[2].id = "999"'
  moves_alone "$RUNS_ROW_CLAIM" "skip  a red run's jobs name the red job — its input is not usable"
}
test_a_sample_check_run_with_an_object_conclusion_moves_the_check_row_claim() {
  world_healthy
  doctor "repos/$REPO/commits/$HS/check-runs?filter=latest&per_page=100" '.check_runs[0].conclusion = {name: "success"}'
  moves_alone "$SAMPLE_ROW_CLAIM" \
    "skip  $SAMPLE_CLAIMS — its input is not usable"
}

# A wrapper that moved is ONE MOVED, and the row-level claims on it skip with UNUSABLE instead of
# crashing a jq under errexit or reading an empty list as "no rows". The jobs feed's moved wrapper
# is on its second page, which only a `pages` that reads every page can see.
test_a_moved_wrapper_is_one_moved_and_its_rows_skip() {
  local R="repos/$REPO"
  world_healthy
  doctor "$R/actions/runs?head_sha=$TIP&per_page=100" 'del(.workflow_runs)'
  run_contract CONTRACT_SECTIONS=tip-runs
  assert_eq "$CONTRACT_RC" 1 "a moved runs wrapper should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED the tip's runs feed is workflow_runs[]" "the wrapper claim should record the move"
  assert_contains "$(verdicts)" "skip  the row-level claims on the tip's runs — its input is not usable — see the MOVED above" \
    "the row-level claims should skip on the unusable list"
  assert_contains "$(verdicts)" "skip  workflow_id resolves to a workflow file — its input is not usable" \
    "the read built from a moved row's field should not be made"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "the moved wrapper should be the one MOVED"
  assert_nothing_left "a moved-wrapper run"

  world_healthy
  answer "$R/actions/runs/201/jobs?per_page=100" \
    '{"total_count":2,"jobs":[{"name":"test","status":"completed","conclusion":"failure"}]}' '{"total_count":2}'
  run_contract CONTRACT_SECTIONS="run-jobs check-runs" # both read run 201's jobs
  assert_eq "$CONTRACT_RC" 1 "a jobs page without its wrapper should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED the jobs feed of run 201 (the latest red run: failure) is jobs[]" \
    "a wrapper missing from the second page should move the feed claim"
  assert_contains "$(verdicts)" "MOVED the jobs feed of each of the tip's newest 10 runs is jobs[]" \
    "the correlation reads that page too, and should not take the first page's names for the run's"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 2 "the jobs page without its wrapper should move each reader's claim and nothing else"
  assert_contains "$CONTRACT_OUT" ", 2 moved," "both readers should reach the verdict"
}

# A single object is projected as it is read, with no feed's row claim ahead of it, so a jq stops on
# one of another shape with exit 5, its own. That is a moved belief, named by its section and
# annotated on a runner, and never a refused read, whose exit is another (the case below). The
# stop's own counts are the verdict lines printed, a belief that moved before it included.
test_a_projection_that_stops_on_a_response_is_a_moved_belief() {
  local stopped="every response has the shape this contract projects it by: jq stopped on one, in the section pulls/<n> — pr_head_read"
  world_healthy
  doctor "repos/$REPO/pulls/12" '.head = "bad"'
  run_contract CONTRACT_SECTIONS=pulls GITHUB_ACTIONS=true
  assert_eq "$CONTRACT_RC" 1 "a PR whose head is a string should end the run 1 ($CONTRACT_ERR)"
  assert_contains "$(verdicts)" "MOVED $stopped" "the stop should be a MOVED naming the section it was in"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 1 "the stop should be the one MOVED"
  assert_contains "$CONTRACT_OUT" "::error::MOVED $stopped" "and an annotation, as pin's are"
  assert_contains "$CONTRACT_ERR" "Cannot index string" "jq's own error should name what it met"
  assert_contains "$CONTRACT_ERR" "nothing after it was checked" "the message should say the run is partial"
  assert_not_contains "$CONTRACT_ERR" "refused the read" "the stop is not a refused read"
  assert_not_contains "$CONTRACT_OUT" "beliefs checked" "no verdict should be claimed"
  assert_nothing_left "a stopped projection"
  stopped_counts_agree
  # The same response moves a pin first, then stops the projection after it.
  world_healthy
  doctor "repos/$REPO" '[]'
  run_contract CONTRACT_SECTIONS=anchors
  assert_eq "$CONTRACT_RC" 1 "a repository read that is a list should end the run 1 ($CONTRACT_ERR)"
  assert_eq "$(verdicts | grep -c '^MOVED ' || true)" 2 "the pin and the stop should each be a MOVED"
  stopped_counts_agree
}
stopped_counts_agree() {
  local claims moved
  claims=$(verdicts | grep -cE '^(ok    |MOVED )' || true)
  moved=$(verdicts | grep -c '^MOVED ' || true)
  assert_contains "$CONTRACT_ERR" "the contract stopped there, after $claims beliefs ($moved moved)" \
    "the stop should count the beliefs the run printed"
}

# Exit 3 is transport, not drift, and it ends the run at once — after the retries, with the
# scratch directory gone and no verdict claimed (ludics-lite#195's manual check, as a case).
test_an_unanswered_api_exits_3_and_leaves_nothing_behind() {
  world_healthy
  run_contract CONTRACT_FIXTURE_FAIL="HTTP 502"
  assert_eq "$CONTRACT_RC" 3 "an API that never answers should end the run 3 ($CONTRACT_ERR)"
  assert_contains "$CONTRACT_ERR" "the API did not answer: gh api repos/$REPO" "the message should name the read"
  assert_eq "$(wc -l <"$TEST_ROOT/calls" | tr -d ' ')" 3 "the first read should be tried three times, and nothing after it"
  assert_not_contains "$CONTRACT_OUT" "beliefs checked" "no verdict should be claimed"
  assert_not_contains "$CONTRACT_ERR" "stopped early" "exit 3 is a chosen exit"
  assert_nothing_left "an exit 3"
  run_contract CONTRACT_FIXTURE_FAIL="HTTP 401"
  assert_eq "$CONTRACT_RC" 7 "a refused read should end the run 7 ($CONTRACT_ERR)"
  assert_contains "$CONTRACT_ERR" "the API refused the read" "the message should say so"
  assert_not_contains "$CONTRACT_OUT" "MOVED" "a refused read is no moved belief"
  assert_not_contains "$CONTRACT_ERR" "stopped early" "exit 7 is a chosen exit"
  assert_nothing_left "an exit 7"
  world_healthy
  unanswer "repos/$REPO/pulls/12"
  run_contract CONTRACT_SECTIONS=pulls
  assert_eq "$CONTRACT_RC" 4 "a read the API answers 404 should end the run 4 ($CONTRACT_ERR)"
  assert_contains "$CONTRACT_ERR" "answered 4xx (retired, renamed, or a wrong anchor): gh api repos/$REPO/pulls/12" \
    "the message should name the endpoint"
  assert_nothing_left "an exit 4"
}

# The contract speaks in the gate's words by asking the gate's Python for them (the branch
# encoder first), so a Python that does not answer is a usage-class stop, exit 2 -- never an
# empty ref read as the base. Run from a copy of the two scripts whose checkout's scripts/py
# fails, since the contract finds its runner beside itself as pr-review.sh's forward does.
no_gate_tree() { # <tree>: a copy of the two scripts whose checkout's scripts/py fails
  rm -rf "${1:?}"
  mkdir -p "$1/ship-pr/scripts" "$1/scripts"
  cp "$SCRIPT_DIR/pr-review.sh" "$SCRIPT_DIR/pr-review-api-contract.sh" "$1/ship-pr/scripts/"
  printf '#!/bin/sh\necho "no gate here" >&2\nexit 1\n' >"$1/scripts/py"
  chmod +x "$1/scripts/py"
}

test_a_gate_python_that_does_not_answer_exits_2() {
  local tree="$TEST_ROOT/no-py"
  no_gate_tree "$tree"
  world_healthy
  local CONTRACT="$tree/ship-pr/scripts/pr-review-api-contract.sh"
  run_contract
  assert_eq "$CONTRACT_RC" 2 "a gate Python that does not answer should end the run 2 ($CONTRACT_ERR)"
  assert_contains "$CONTRACT_ERR" "the gate's Python ($tree/scripts/py) did not answer; the contract cannot speak in its words" \
    "the message should name the runner"
  assert_eq "$(cat "$TEST_ROOT/calls")" "api repos/$REPO" "the run should stop after the repository read, before reading an unencoded ref"
  assert_not_contains "$CONTRACT_OUT" "beliefs checked" "no verdict should be claimed"
  assert_nothing_left "an exit 2"
}

# api() asks the gate whether a failed read was gh withholding its answer; a gate that does not
# answer that question ends the read with exit 2 at once, never "not withheld", retried into 3.
test_a_gate_python_that_does_not_classify_a_failed_read_exits_2() {
  local tree="$TEST_ROOT/no-py"
  no_gate_tree "$tree"
  world_healthy
  local CONTRACT="$tree/ship-pr/scripts/pr-review-api-contract.sh"
  run_contract CONTRACT_FIXTURE_FAIL_LINE="$GATE_WITHHELD"
  assert_eq "$CONTRACT_RC" 2 "a gate Python that cannot classify a failed read should end the run 2 ($CONTRACT_ERR)"
  assert_eq "$(wc -l <"$TEST_ROOT/calls" | tr -d ' ')" 1 "the read should be made once, not retried"
  assert_contains "$CONTRACT_ERR" "the gate's Python ($tree/scripts/py) did not answer" "the message should name the runner"
  assert_nothing_left "an exit 2 inside api"
}

tests=(
  test_sourcing_stops_before_the_first_read
  test_pages_joins_every_page_and_nulls_a_moved_wrapper
  test_pin_and_skip_count_and_report
  test_pin_annotates_a_moved_belief_on_a_runner
  test_is_list_and_the_read_guards
  test_row_def_kinds_hold_exactly_what_they_name
  test_read_feed_claims_once_and_names_the_read_that_moved
  test_api_sorts_a_failed_read_by_its_status
  test_the_instant_def_answers_as_the_gate_s_instant
  test_the_exit_trap_cleans_up_and_names_an_unchosen_exit
  test_a_healthy_world_pins_what_it_can_and_skips_the_rest
  test_each_section_alone_says_what_it_says_in_a_whole_run
  test_a_section_the_contract_does_not_have_is_refused
  test_a_squash_merged_anchor_skips_the_second_parent_claims
  test_a_merged_anchor_s_uncomputed_mergeability_still_holds
  test_the_open_pr_anchor_keeps_the_open_pr_claims_made
  test_the_review_trigger_claim_is_the_gate_s_vocabulary
  test_a_doctored_response_moves_its_pin_and_only_it
  test_a_moved_row_is_its_feed_s_own_moved_before_any_use
  test_this_job_s_own_head_is_read_as_a_feed
  test_the_fallback_order_claim_needs_its_times
  test_a_repository_with_no_workflow_moves_nothing
  test_a_suite_with_an_attempt_in_flight_is_set_aside
  test_a_settled_suite_s_lost_attempt_still_moves_the_belief
  test_a_suite_in_flight_leaves_the_others_judged
  test_api_takes_gh_s_withheld_refusal_alone_as_exit_6
  test_api_does_not_take_the_refusal_inside_another_error_as_exit_6
  test_api_does_not_take_a_page_quoting_the_refusal_as_exit_6
  test_a_job_url_on_jobs_moves_the_url_claim
  test_a_job_url_under_an_attempt_moves_the_url_claim
  test_a_job_url_in_another_repository_moves_the_url_claim
  test_a_job_url_naming_another_run_moves_the_url_claim_and_reads_no_log
  test_a_job_url_with_a_trailing_newline_moves_the_url_claim
  test_a_renamed_image_line_moves_the_image_claim
  test_a_renamed_runner_image_group_moves_the_image_claim
  test_a_malformed_image_name_moves_the_image_claim
  test_an_image_group_past_the_head_moves_the_image_claim
  test_colour_in_the_head_is_withheld_and_moves_the_image_claim
  test_an_ignored_range_reaching_colour_is_withheld_and_moves_the_image_claim
  test_an_ignored_range_moves_the_range_claim
  test_an_ignored_range_does_not_let_an_image_past_the_head_pass
  test_a_sample_runs_feed_without_its_wrapper_moves_its_claim
  test_a_sample_run_without_its_suite_id_moves_the_runs_row_claim
  test_a_sample_head_s_check_runs_without_their_wrapper_move_its_claim
  test_a_sample_check_run_without_its_suite_id_moves_the_check_row_claim
  test_a_sample_check_run_without_its_app_slug_moves_the_check_row_claim
  test_a_sample_run_with_a_surprise_status_moves_the_runs_row_claim
  test_a_sample_run_with_an_object_conclusion_moves_the_runs_row_claim
  test_a_sample_run_with_a_negative_suite_id_moves_the_runs_row_claim
  test_a_sample_run_with_a_negative_id_moves_the_runs_row_claim
  test_a_sample_check_run_with_an_object_conclusion_moves_the_check_row_claim
  test_a_sample_run_with_an_array_status_moves_the_runs_row_claim
  test_a_sample_run_with_an_array_conclusion_moves_the_runs_row_claim
  test_a_sample_run_whose_head_sha_ends_in_a_newline_moves_the_runs_row_claim
  test_a_sample_check_run_with_an_array_conclusion_moves_the_check_row_claim
  test_a_sample_check_run_with_a_string_app_moves_the_check_row_claim
  test_a_runs_row_sha_with_a_newline_inside_its_40_moves_the_runs_row_claim
  test_a_runs_row_that_is_not_an_object_moves_the_runs_row_claim
  test_a_red_run_with_a_string_id_moves_the_runs_row_claim_before_its_jobs_are_read
  test_a_moved_wrapper_is_one_moved_and_its_rows_skip
  test_a_projection_that_stops_on_a_response_is_a_moved_belief
  test_an_unanswered_api_exits_3_and_leaves_nothing_behind
  test_a_gate_python_that_does_not_answer_exits_2
  test_a_gate_python_that_does_not_classify_a_failed_read_exits_2
)

run_tests "${tests[@]}" -- "$@"
exit "$?"
}

# Antigravity coordinator, native workers

The Antigravity-specific half of a native Neon wave; the shared body — placement, launch, board,
supervision, recovery, close-out, and the two-worker smoke — is
[native-workers.md](native-workers.md). Read the currently callable runtime tool schemas:
Antigravity exposes `invoke_subagent`, `define_subagent`, `send_message`, `manage_subagents`,
`run_command`, `manage_task`, `ask_question`, and `schedule`.

Native Gemini workers run as Antigravity subagents on the coordinator's box (`transport:
"subagent"`, `kind: "gemini"`), using the shipped `issue-wave/templates/native-gemini/` parts beside
`shared/`. On `mac-studio`, native Antigravity subagents also avoid the SSH-launched `agy`
Keychain token-purge trap (`ludics#1358`) while keeping remote fleet boxes served by `agy` or
`codex` CLI workers under `wave drive` ([cli-antigravity.md](cli-antigravity.md)).

## Spawning and workspace isolation

1. Run `fleet-worker.sh preflight <agent-box> --native-gemini` once per wave on the coordinator's
   box, plus `preflight <agent-box> --planner <wave.json> [--mode ...]` to probe the wave's
   configured non-Claude planners, critics, and reviewers.
2. Prepare each native task with `fleet-worker.sh wave prep <wave.json> <task> --base <sha>
   --tier <tier> [--profile <name>] [--mode ...] [--legs ...]`. `wave prep` creates the external
   worktree, standing reservations, rendered brief (`briefs/brief-<task>.md`), assign base, and
   pending board row.
3. Run `fleet-worker.sh gate --target-repo <owner/repo> [--base-branch <branch>] --wait <seconds>`
   immediately before spawning (after the coordinator's topic search for rival PRs).
4. Spawn each native worker with `invoke_subagent`:
   - `TypeName: "self"` (inherits full write/command tools and the coordinator's Neon model;
     `Model: "inherit"`).
   - `Workspace: "inherit"` — **never** `"branch"` or `"share"`, because `wave prep` already
     created the external worktree (`@@WT@@`) and recorded it in the board and standing
     reservations.
   - `Role`: a short task-specific label, e.g. `"Wave worker t1234"`.
   - `Prompt`: the rendered brief from `briefs/brief-<task>.md` (or a short directive to read that
     absolute path in full if the brief is large, plus the coordinator's `ANTIGRAVITY_CONVERSATION_ID`).
5. Record the returned `conversationId` immediately on the board:

       fleet-worker.sh board spawned <wave> <task> --agent <conversationId> --transport subagent \
         --model gemini-4-neon-high --launch-id <wave>-<task-slug>-<n>

   Validate the worker's startup report (absolute worktree, branch, base SHA, conversation ID, and
   `git update-index --refresh` exit 0) before calling the launch successful.

## Worker channel

Antigravity subagents run asynchronously in the background and wake the coordinator reactively when
they reply or call `send_message`: do not poll them in a loop.

- **Handoffs (`EXECUTION_REQUEST`, `EXECUTION_RESULT`, `REVIEW_REQUEST`, `CONFIRM_REQUEST`,
  `PLAN_READY`, `WINDOWS_WITNESS_REQUEST`).** The worker sends the handoff block to the coordinator
  (first line = marker, matching `shared/requests.md`, `shared/checkpoint.md`, and
  `shared/planning-*.md`) and waits without calling more tools.
- **Coordinator answers.** Run the same kit verbs the driver uses:
  - `EXECUTION_REQUEST`: save the worker's message to a file under the wave directory, run
    `fleet-worker.sh execution assign <wave>/reserve/<task>-base.json <message file> --wake --wave <wave>/wave.json`, and send the
    resulting `EXECUTION_ASSIGNED` text back via `send_message(Recipient=<conversationId>, ...)`.
  - `EXECUTION_RESULT`: run `fleet-worker.sh execution conclude --from-run <run> --request <id>
    --sha <sha>` (or `--from-bg-run`), then `send_message` with `EXECUTION_CONCLUDED <id> <verdict>`.
  - `REVIEW_REQUEST` / `CONFIRM_REQUEST`: run `fleet-worker.sh wave review <wave.json> <task> <pr>
    <sha> --kind at-open|confirm` in the background (`run_command`, `IsDaemon=false`), and when it
    exits send the rendered `reviews/<stem>.message.md` back via `send_message`.
  - `PLAN_READY`: save the worker's plan message to a file under `<plan-dir>` and run
    `peer-plan.sh save-plan <plan-dir> --from-file <msg-file>` (adding `--reconciled` on the second
    `PLAN_READY` in `paired+critique` mode), wait on the peer planner/critic run started via
    `peer-plan.sh start --wave-file <wave.json> --task <task>` / `peer-plan.sh critique`, and
    `send_message` `PEER_PLAN <plan-dir>/peer-plan.md` or `PEER_CRITIQUE <plan-dir>/critique.md`.
- **Tally every message.** Save the exact text of each `send_message` to its own file
  (`<wave>/msgs/<task>-<n>.md`: the name is the turn's ID) and record it with `fleet-worker.sh
  board tally <wave> <task> --message <file>` (`lib/ludics/fleetworker/tally.py`). A protocol answer
  starting with `EXECUTION_ASSIGNED`, `EXECUTION_CONCLUDED`, `REVIEW_POSTED`, `MERGE CLEARED`,
  `MERGE NOT CLEARED`, `PEER_PLAN`, `PEER_CRITIQUE`, or `WINDOWS_WITNESS_RESULT` counts as a
  routine answer; everything else counts as an intervention.

## Supervision, intervention and close-out

- **What a returned turn means.** The rule is SKILL.md's (*A returned turn means the turn ended*):
  on Antigravity the signal is an incoming message from the subagent's `conversationId`. Read it by
  its marker and verify PR, CI, git, and run records externally (`gh pr view`, `execution list`,
  `manage_subagents(Action="list")`).
- **One writer per branch.** Before launching a replacement (`board takeover <wave> <task>`),
  confirm the old subagent is stopped via `manage_subagents(Action="list")` (or terminate it with
  `manage_subagents(Action="kill", ConversationIds=[<id>])` and verify no live `run_command` child
  remains in its worktree).
- **Pause vs halt.** For a user-requested pause, `send_message` each live subagent to commit/push
  verified work, stop watches/waits, and report status. For a master regression halt, run
  `fleet-worker.sh halt`, comment on open wave PRs, and `send_message` each live subagent.
- **Close-out.** Once `HANDBACK <task>` arrives and the merge is verified on GitHub, run
  `fleet-worker.sh board close <wave> <task> --pr <n> --agent <conversationId>`, consolidate
  after-merge proposals, remove local native worktrees through `post-merge-cleanup.sh` only after
  confirming no subagent or reservation still holds them, and skip Claude's `cache-misses.py`.

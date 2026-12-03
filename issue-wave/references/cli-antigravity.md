# Antigravity coordinator, CLI workers

An Antigravity (Neon) coordinator launches and supervises CLI workers — Codex (`sol`) and Gemini
(`agy`, `neon`), with no Claude agents — through the same `fleet-worker.sh` verbs as a Claude Code
coordinator, so [cli-claude.md](cli-claude.md) holds for the CLI worker lifecycle whole: launch and
its refusals, the brief, worker blocking, supervision, intervention and close-out. This file is the
Antigravity coordinator delta.

## Identity and preflight

- **Lease identity.** Antigravity exports `ANTIGRAVITY_CONVERSATION_ID` to every `run_command`
  call, and `fleet-worker.sh` derives the per-session lease identity `agy-<conversation-id>` from
  it automatically (`lib/ludics/fleetworker/identity.py`), so `claim`, `gate`, `board`, `launch`
  and `release` work without setting `FLEET_COORDINATOR` by hand. A new Antigravity conversation
  gets a new identity and adopts an interrupted wave explicitly with `claim --take --repos <repository>`.
- **Preflight.** Run `fleet-worker.sh preflight <box> --native-gemini` once on the coordinator's
  box (verifying `~/ludics` freshness, `~/.claude/skills/*` canonical paths,
  `~/.gemini/config/skills/{ship-pr,wait-and-proceed,after-merge}` symlinks, Python >= 3.12, `gh`,
  git credentials, and cross-box SSH without requiring tmux or a CLI probe), plus
  `preflight <box> --codex` / `preflight <box> --gemini` on CLI worker hosts and
  `preflight <coordinator-box> --planner <wave.json> [--mode paired|paired+critique]` to probe the
  wave's configured non-Claude planners, critics and reviewers.

## The wake

Unlike Codex (which has no background-command wakeup), Antigravity's `run_command` has **reactive
wakeup** when a backgrounded command finishes, plus `manage_task` (`list`, `status`, `send_input`,
`kill`) and `IsDaemon` for indefinite background services:

- **Background services (`IsDaemon: true`).** Start `fleet-worker.sh wave drive <wave.json>` and
  each `fleet-worker.sh wave loop <wave.json> <name>` with `run_command(..., IsDaemon=true,
  WaitMsBeforeAsync=500)`. Monitor or stop them through `manage_task` and the wave directory's stop
  files (`drive.stop`, `loops.stop`, `loop-<name>.stop`).
- **The heartbeat (`IsDaemon: false`).** Start `fleet-worker.sh wave heartbeat <wave.json>
  --until-attention` with `run_command(..., IsDaemon=false, WaitMsBeforeAsync=500)` (setting
  `NotificationTimeoutSeconds` if desired as a fallback safety alert), then end the turn without
  calling more tools. Antigravity wakes the coordinator automatically when `wave heartbeat` exits
  on an attention line, loop alert, halt, done row, driver stop, or `--max-quiet`. Re-arm it after
  handling each wake.
- **Timers.** When a bounded one-shot wait or recurring check is needed outside `wave heartbeat`,
  use Antigravity's `schedule` tool (never shell `sleep`).

## Sandbox and command ergonomics

Antigravity runs `run_command` inside a sandbox by default (no network and no filesystem access
outside the active workspace, `/tmp`, and `<appDataDir>/brain/`). Fleet coordination reaches
outside the workspace (`~/self-improve/plans/`, `~/ludics`,
`~/.local/state/issue-wave/`, project checkouts and external worktrees) and over the network (`gh`,
`ssh`, flotilla). Keep `fleet-worker.sh`, `pr-review.sh`, `peer-plan.sh`, `wake-lab.sh`, `gh`, and
`ssh` invocations clean and prefix-matchable (literal paths, no `$(...)` or `$VAR` wrappers around
the executable) so configured auto-approval or sandbox policy applies cleanly without repeated
prompts mid-wave.

## Decision gate, chips and close-out

- **Decision gate:** batch tier-3 questions in one `ask_question` call (recommendation first,
  prefixed with `(Recommended)`).
- **Attribution:** pass `--by 'Gemini 4 Neon'` to `wave decide` and `--coordinator 'Gemini 4 Neon'`
  to `pr-review.sh comment`.
- **Task chips:** the default **post-wave coordination loop** needs no chip spawner. In the
  explicit spawn-chips mode, use Antigravity's built-in `conversations` skill to create persistent
  local conversations for each chip (or report chip candidates if unavailable).
- **Close-out:** report `cache-misses.py --agy --wave <wave>` for the Gemini arm (SKILL.md,
  *Close out*); its default mode reads Claude Code transcripts only, so skip that one.

## Paths

Keep the `~/.claude/skills/` symlinks from [README.md](../../README.md#installing) on every box as
the canonical script paths (`~/.claude/skills/issue-wave/scripts/fleet-worker.sh`,
`~/.claude/skills/ship-pr/scripts/pr-review.sh`), alongside the `~/.gemini/config/skills/` symlinks
that Antigravity and `agy` read (`preflight --gemini` and `--native-gemini` enforce both).

## Keeping your context lean (this is a regular-mode wave)

Every request you make re-reads your whole context, so its size is the wave's main cost.
- Send wide reads, log digests and review-thread sweeps to a `research` subagent
  (`invoke_subagent`), which returns conclusions rather than raw dumps.
- Read logs with `tail` or `grep`, never whole. Put independent tool calls in one message.
- Go straight from the merge to the after-merge brainstorm, then start your final reply with
  `HANDBACK @@T@@` on its own line.
- Your final reply lands whole in the coordinator's context, beside every sibling's. Write
  the report *After the merge* lists to `@@SCR@@/handback.md`, proposals verbatim. Keep the reply
  to `HANDBACK @@T@@`, the PR URL, the merge SHA, that file's path, and at most five lines: what
  the coordinator must do now.

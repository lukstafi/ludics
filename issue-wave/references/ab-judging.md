# Blinded A/B code-quality judging (retrospective procedure)

`fleet-worker.sh wave ab` reads the quantitative A/B comparison table. For the code itself,
[ab-testing.md](ab-testing.md#reading-the-result) pairs PRs by area before reading any diff and
runs one blind judge from **each arm's family** (a GPT/Codex judge and a Gemini/`agy` judge for the
Sol-against-Neon arms; add a Claude judge when an arm is Claude). In the 2026-11-20 retrospective
(15 pairs), each single judge preferred its own model family 9 to 6 while the 8 consensus pairs
split 4 to 4, so the reading stays a human-read retrospective procedure: `wave ab judge` runs the
judges, and no verb tallies their verdicts.

## 1. Check the comparison table first

Run `wave ab` across the waves under study and keep its JSON if you want to reuse the join without
re-querying boards:

```sh
RETRO="$HOME/.local/state/issue-wave/retro-$(date +%Y%m%d)-ab"
mkdir -p "$RETRO"
~/.claude/skills/issue-wave/scripts/fleet-worker.sh wave ab \
  <wave1>/wave.json <wave2>/wave.json > "$RETRO/table.md"
~/.claude/skills/issue-wave/scripts/fleet-worker.sh wave ab \
  <wave1>/wave.json <wave2>/wave.json --json > "$RETRO/ab.json"
```

Read `agent_host` balance and ten-per-arm readiness before drawing conclusions from any group.

## 2. Export blinded, area-matched pairs

Export pairs to a directory **separate** from the unblinding key (`wave ab-pairs` refuses any
`--key` inside `--out`, never overwrites an existing key or non-empty output directory, balances
A/B sides within ±1 under a recorded seed kept in `key.json` only, and prints no seed, arm labels,
or PR/issue numbers on stdout):

```sh
~/.claude/skills/issue-wave/scripts/fleet-worker.sh wave ab-pairs \
  --from-json "$RETRO/ab.json" \
  --out "$RETRO/pairs" \
  --key "$RETRO/key.json" \
  [--group D2] [--arms '<armA>' '<armB>'] [--max-pairs 15] [--seed 20261125] [--scrub <word>]
```

You can also pass `<wave.json>...` directly instead of `--from-json` (passing wave files also feeds
their `profiles` names into the task-text scrubber). Do **not** open `$RETRO/key.json` until both
judges have finished every pair.

`wave ab-pairs` writes `$RETRO/pairs/manifest.json` (blinded pair ID, repository, tier group) and,
for each pair `<PAIR>`, `$RETRO/pairs/<PAIR>/{A-task.md, A.diff, B-task.md, B.diff}`. Issue titles,
bodies, and pre-launch comments are scrubbed by the name list in
`lib/ludics/fleetworker/waveabpairs.py`, which redacts too much rather than too little (a name
anywhere, even inside a word, takes the rest of its token with it), and self-references to each task's own issue/PR/wave/task
(including short `<repo>#N` forms and GitHub issue/PR URLs) are redacted from both task prose and
diffs; PR bodies, PR titles, branch names, and commit messages are omitted. **Blinding residual:**
the local checkout (`$CO`, and the Gemini judge's clone of it) is not scrubbed, so merged files and repository docs (such as
`issue-wave/SKILL.md`'s split rule in `ludics`) remain present if a judge ignores the prompt's
blind rules; this residual is accepted by the procedure rather than masked away.

## 3. Run one judge per family

`fleet-worker.sh wave ab judge` renders `issue-wave/templates/ab/judge.md` per pair and runs one
family's judge over the pairs, each under its own bound (`lib/ludics/fleetworker/waveabjudge.py`
states them): Codex in its `read-only` sandbox, Claude through `ludics.claude.readonly_argv` with
`Read,Grep,Glob` only, and Gemini (`agy`, which no permission rule holds to reading) in a disposable
clone of `$CO` with a copy of the pair. Never inline the diffs into a prompt: past about 191 KB,
`agy` cuts the end of a message (`lib/ludics/agy.py`).

```sh
CO=<the local checkout both PRs are merged in>
~/.claude/skills/issue-wave/scripts/fleet-worker.sh wave ab judge codex \
  --pairs "$RETRO/pairs" --out "$RETRO/judges" --checkout "$CO" --model gpt-6.2-sol --effort high
~/.claude/skills/issue-wave/scripts/fleet-worker.sh wave ab judge gemini \
  --pairs "$RETRO/pairs" --out "$RETRO/judges" --checkout "$CO" --model gemini-4-neon-high
~/.claude/skills/issue-wave/scripts/fleet-worker.sh wave ab judge claude \
  --pairs "$RETRO/pairs" --out "$RETRO/judges" --checkout "$CO" --model opus
```

Take each model ID from the box (for Codex, `~/.codex/models_cache.json`). Run the Claude judge when
an arm is Claude, or as a third-family check. Each pair's outputs land in
`$RETRO/judges/<family>/<PAIR>/`, outside the read-only `$RETRO/pairs`: `prompt.md`, the judge's
streams, its `answer.txt`, `judge.json` (the model asked for and, where known, the one that ran),
and `verdict.json` only when the answer is one JSON object naming that pair and its `prefer`. A judge is slow (minutes per pair), so run each family as a background job.
A judge writes only into an absent or empty pair directory; the verb never replaces a file and
removes nothing. A rerun skips pairs that already hold a verdict of the same pair files by the same
`--model` and `--effort`, and names every other non-empty one (a failed run's outputs, another export's or another
judge's verdict, one with no `judge.json`) without judging it: to
judge such a pair again, use a fresh `--out`. `--pair <P..>` picks pairs. Exit 3 names each pair left without a verdict.

## 4. Unblind and read the result

Only after all judges finish every pair, join each judge's `prefer`, `margin`, and six dimension
scores (`correctness`, `design`, `tests`, `clarity`, `debt`, `scope`) against `$RETRO/key.json`:

1. **Check own-family bias first.** Count how often each judge preferred its own arm versus the
   other arm, and separate **consensus pairs** (both judges agree) from **split pairs**.
2. **Read the evidence, not just the tally.** Read `strengths`, `weaknesses`, `debt_items`, and
   `why` on both consensus and split pairs alongside `key.json`'s `readings` (whether the tier
   group reached ten per arm) and the `wave ab` metrics table.
3. **Keep the caveat.** Paired tasks share an area but are different issues; treat the blind
   reading as qualitative evidence paired with the quantitative table, never as an automated vote.

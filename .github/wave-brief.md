## This project: ludics, the skills repo

`@@CHECKOUT@@` is the served skills checkout: every session's skills are read from it, so a branch
switch there breaks every wave launch.

## Project conventions (read before editing)

- `README.md` in the worktree, especially its `## Tests` section: the fixture register and its
  conventions (`test-*` names promise a run; scratch directories have one house shape, with
  `CDPATH= cd "$VAR" && pwd -P` next to `mktemp -d`; the text guards are scanners).
- `.github/workflows/skill-scripts.yml`: the `lint` job and the suite steps. The Git Bash leg is
  `.github/workflows/windows-git-bash.yml` (nightly plus `workflow_dispatch`).
  **Before every push, run `scripts/preflight.sh --jobs 4`** (CI's lint job, locally) slot-wrapped. A red CI
  after approval is the failure this repo keeps paying for. With the PR open and preflight on a leg,
  which takes only a commit GitHub has: push the fix to a temporary branch (a push there starts no
  CI), run the leg at that SHA, push the same SHA to the PR's branch, then delete the temporary one.
- A new or changed `test-*` suite needs its register line in README's Tests section and its CI
  steps; `check-prompts.sh` enforces this. Prompt text (SKILL.md, references, the brief template
  under `issue-wave/templates/`, this file) is prompt-checked: run `scripts/check-prompts.sh` on
  any change to it.
- Diagnostic and refusal writers: shell-quote repository-controlled names, and write through
  `printf '%s\n'`, not `echo`. Read path listings from git/ls/find NUL-delimited.
- Facts about a particular project (OCANNL's env var names, its runner's flags) do not get
  hard-coded into this repository's mechanisms: a mechanism here takes them as input (a flag, a
  per-repository config file) and the project states them.
- `issue-wave/scripts/fleet-worker.sh` and `ship-pr/scripts/pr-review.sh` are thin shims over the
  package `lib/ludics` (`fleetworker/`, `prreview/`, ...), run through `scripts/py` (Python >= 3.12).
  `lib/ludics/README.md` maps the package. CI's `python package, pyright (ubuntu)` job runs
  strict pyright, and its `python unit tests, shard I of N (ubuntu)` jobs run unit modules in
  ranges. Before every push that touches `lib/`, locally run both `npx --yes pyright@1.1.414`
  (from the checkout root) and the unit modules your change reaches
  (`scripts/py scripts/run-python-tests.py --modules <module>...`), slot-wrapped. **The full unit run
  is CI's**, those shard jobs' green at the head: owe no local `--all`, which spares GitHub nothing.
  Its fixtures copy every Markdown file, so a prompt change can red a shard no module of yours
  names; read the shard and fix it. The shell suites drive the shims end to end: run the ones your
  change reaches. New behaviour gets unit cases in `lib/ludics/tests/` and, where the issue names a
  suite case, a case in the matching shell or Python suite.
- `scripts/py -m ludics.owed --base origin/main` names the runs you owe. It reads
  `lib/ludics/README.md`, *Which suites drive each module*. Assess uncovered paths and any
  further runs the change reaches. Its `--carry <sha>` applies the whole-file carry rule to the greens of `<sha>`.
- Run only the launcher sections your change reaches. Use `issue-wave/scripts/test-fleet-worker.sh --list`,
  then `scripts/run-bash32.sh issue-wave/scripts/test-fleet-worker.sh --jobs "$(scripts/py scripts/run-python-tests.py --print-jobs)" <section substring> ...`
  in one CPU slot. The full run is CI's. The same goes for the
  big `ship-pr/scripts/test-pr-review*.sh` suites: run the ones your change reaches (their
  `run_tests` takes exact case names only, never substrings, and refuses anything else with exit
  180).
- **What you merge must work with what is already running** (#2032). A live wave's driver and
  coordinator keep the code they started with, while each command they start comes from the newest
  `main`. So a file, status, ledger line, output line or exit status that one side writes and the
  other reads may gain something an older reader ignores, and may not lose, rename or re-mean what
  it relies on. Keep the old form beside the new one, or give the new one only to a caller that asks
  for it (as `wave unprep --host-status` does), and write a reader that ignores what it does not
  know. The exception is a file that carries a condition (a delivery, an approval): its reader
  refuses an unknown key, and the refusal names the key. Name in the PR body the running reader you
  checked, and how. A change that cannot be made compatible waits for a moment with no live wave:
  stop and ask.
- This repository merges with `--merge`, so every commit message reaches the main branch: a closing
  keyword with an issue number in one closes that issue.

## Project tests and traps

- This repository has no GPU work: every batch takes `--cpu`. Run only what your change reaches
  (plus the guards), and set `SHIP_PR_TEST_JOBS=4` for `test-post-merge-cleanup.sh`.
- **Your `scripts/run-bash32.sh` runs are the macOS coverage per merge.** The macOS suites run weekly and on
  dispatch in `.github/workflows/macos-weekly.yml`, not on PR heads or pushes (#974). Bare
  `/bin/bash <suite>` runs only the outer suite under 3.2 while `#!/usr/bin/env bash` child scripts
  still pick up Homebrew Bash 5 when it precedes `/bin` on `PATH` (#1385). So before merging, run
  via `scripts/run-bash32.sh` (which prepends `/bin` to `PATH` and verifies `env bash --version` is
  3.2), slot-wrapped, every suite your change reaches: the suites whose files you change, the suites
  `lib/ludics/README.md` maps to each module you change, and the `test-fleet-worker.sh` sections the
  change reaches. `owed` prints them as commands, the launcher's each sized for one slot. Report
  those runs. A change only macOS exercises dispatches
  `gh workflow run macos-weekly.yml --ref @@BR@@` and cites the run.
- **The Bash 5 record is CI's Ubuntu jobs, not a local run** (#754). Do not add one under plain
  `bash`: on a box whose only bash is `/bin/bash` it repeats the 3.2 run.

## The records your PR body needs

At the head you name, a `REVIEW_REQUEST` needs the `ludics.owed` output, each owed suite's CI job by
name (run right after you open the PR, the command below names them), and a `run-evidence` line for
each local check, Pyright included. A `CONFIRM_REQUEST`, or the merge where there is none, also needs
the table that `scripts/py -m ludics.bash5 lukstafi/ludics#<pr>` prints once CI is green.

- The local checks are preflight, Pyright, the unit modules, the controls and the Bash 3.2 runs (or
  the words that these follow the review). A green CI job does not stand for one. Run each as *Running
  tests* says, with a run directory: a check without one has no line.
- The table gives each owed suite its job and link, or is not printed while any suite has no record.
  Get each suite it then names a green job (README's Tests section) and run it again, or cite a job for
  every owed suite by hand. A link to the green run alone is no record: its jobs may have been skipped.

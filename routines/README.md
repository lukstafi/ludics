# Routines

The prompts of the runs that events start, not a session: today one, the CI-red triage that owns
OCANNL master's trailing failures (ship-pr's post-merge owner there). Each directory holds one `SKILL.md`
in the shape of a skill: a `name` and `description` in the frontmatter, then the prompt.
CI's prompt hygiene job (`scripts/check-prompts.sh`) checks that shape, that `name` matches the
directory, and that each of these directories is named, in backticks, in the first cell of a row
of the table below.

| Routine | Kind | Fires | Runs in | Model | Feeds |
| --- | --- | --- | --- | --- | --- |
| `ocannl-ci-red-triage` | cloud routine | on a master red: a `ci-env.yml` push run, a `ci.yml` run other than a PR or a dispatch naming its commit (its daily schedule), or a scheduled `legality-crosscheck.yml` run (weekly), each fired by its workflow; backstop daily 07:17 Zurich time (`CRON_TZ=Europe/Zurich 17 7 * * *`) | Anthropic cloud, sources `lukstafi/ocannl-staging` and `ahrefs/ocannl` | Sonnet | the claiming issues OCANNL's mergers defer to, and its cache-health issues |

Planning and the OCANNL sweep are skills, not routines: a session starts
`issue-planning` or `ocannl-sweep`, and `scripts/age-check.sh` tells when one is overdue.

## The cloud routine: synced by hand

`ocannl-ci-red-triage/SKILL.md` is a copy of the prompt of the "ocannl-staging CI-red triage"
routine at claude.ai/code/routines; the cloud holds the live copy and nothing links them. Its
body is the prompt verbatim, so it can be diffed against the cloud copy. To change it, edit here,
land the change, then push the new body to the routine through the `schedule` skill's update
action, diffing the live prompt against the previous version of this file first in case someone
edited it in the web UI.

Deployed baseline: the cloud copy holds this file's body as of `941a55a7`, pushed 2026-11-10
(the live copy had held `ff8f22b3`'s since 2026-10-03, four changes behind); the next sync diffs
the live prompt against `SKILL.md` at that commit.

Its non-prompt configuration, for re-creating it:

| Setting | Value |
| --- | --- |
| Model | `claude-sonnet-5-6` |
| Environment | "Full access" (`anthropic_cloud`) |
| Sources | `https://github.com/lukstafi/ocannl-staging`, `https://github.com/ahrefs/ocannl` |
| Allowed tools | `Bash`, `Read`, `Write`, `Edit`, `Glob`, `Grep` (the GitHub MCP tools, `actions_run_trigger` among them, load through `ToolSearch` regardless) |
| MCP | `Claude_Code_Remote` (`https://api.anthropic.com/v1/code/mcp/meta`) |
| Fire API | the `notify-triage-routine` job of `ci-env.yml` (push reds), of `ci.yml` and of `legality-crosscheck.yml` (scheduled reds), with the `ROUTINE_FIRE_URL` and `ROUTINE_FIRE_TOKEN` repository secrets |
| Notifications | none; findings reach people as issues on `ahrefs/ocannl` |

## Site configuration

Like the skills, the prompt names the author's setup in prose and is edited in place: here, the two
OCANNL repositories. The strings it teaches the agent to read are those repositories' own messages, so a
change to their wording is a change to the routine.

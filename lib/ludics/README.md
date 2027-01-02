# lib/ludics: the v2 rewrite's Python package

The core scripts are being ported to type-checked, standard-library-only Python 3.12, one script
(and for `pr-review.sh`, one subcommand) at a time, behind the command lines the skills already
call ([ludics-lite#403](https://github.com/lukstafi/ludics/issues/403)). This file is for
porters: where code goes, how a subcommand is forwarded, and how to check it.

## The rules that do not bend

- **Standard library only.** No third-party imports, no `requirements.txt`, no build step.
- **Python 3.12 is the floor.** Nothing from 3.13 or later. `pyrightconfig.json` pins
  `pythonVersion` to 3.12, so pyright refuses a newer API even when the local interpreter has it
  (this Mac's is 3.14).
- **Strict pyright**, `reportMatchNotExhaustive` on. A sum type is a union of frozen dataclasses,
  matched with `match`, and every match over a union ends in `case _: assert_never(x)`. See
  `GhResult` in `prreview/core.py` and the match in `prreview/body.py`. Pyright checks only the
  `sys.platform` branch of the platform it evaluates (by default the host's), so the tree passes
  it as Linux and as Darwin. CI's runner is Linux, and its second step adds `--pythonplatform
  Darwin`, so a darwin branch such as `fleetworker/group.py`'s kqueue wait is checked too. Windows
  is not checked: the package is POSIX-only (`fcntl.flock`, `os.fork`, `os.killpg`, `SIGALRM`).
- **The command line is fixed.** Subcommands, flags, stdout lines, stderr wording that a suite
  or a skill reads, and exit codes stay exactly what the script did. The shell suites are the
  conformance suite: a port lands only when the script's existing suites pass unchanged against
  it, under Bash 3.2 and Bash 5 (*Which suites drive each module* says where each runs). Once a
  script has no shell left, its suite ports to a `unittest` module here that still runs the entry
  point as a subprocess, case for case, in its own PR: `check-prompts.sh`'s first, as
  `tests/test_checkprompts_cli.py`.
- **External tools are binaries.** `gh` and `git` run through `ludics.proc.run_tool`, resolved
  on PATH, never replaced by an HTTP client, so the suites' fixtures drive the Python as they
  drove the shell.

## Layout

```
scripts/py                       the interpreter wrapper: the first Python >= 3.12, run as
                                 `-X utf8 -P` with PYTHONPATH=lib and PYTHONCOERCECLOCALE=0,
                                 the caller's own values noted in LUDICS_CALLER_PYTHONPATH and
                                 LUDICS_CALLER_PYTHONCOERCECLOCALE (scripts/test-py.sh)
lib/ludics/bytecode.py           the compiled modules of the checkout at ~/ludics, kept under ~/.cache/ludics
                                 and checked against their source at each start (#2225)
lib/ludics/cli.py                shared by every entry point: Exit, main (the caller's
                                 PYTHONPATH and PYTHONCOERCECLOCALE back, then main_guard),
                                 main_guard (an Exit's message
                                 and status; a closed stdout ends the command by SIGPIPE, 141, as
                                 it ended the shell's printf), say/emit/note
lib/ludics/proc.py               run_tool, the shell bridge, and Git Bash's PATH lookup and quoting
lib/ludics/winargs.py            that quoting, loadable under any python3 (cache-misses.py's shim)
lib/ludics/bgrun.py              bg-run.sh wait's verdict line: parse, its one reader
lib/ludics/trackedfiles.py       the text guards' command line and file selection: --root, named
                                 files and --, and which tracked files a sweep reads (#1626)
lib/ludics/checkmac.py           check-mac-addresses.sh: no hardware address in a tracked file (#2110)
lib/ludics/grammar.py            THE GRAMMAR FLOOR (#936): the config grammar version this checkout
                                 reads (.github/fleet-leg, .github/ship-pr-merge-build), and when
                                 each later directive was added
lib/ludics/cachemisses.py        cache-misses.py's two readers (Claude subagent transcripts, --agy
                                 streams), the script itself a forward through scripts/py (#1550)
lib/ludics/agecheck.py           age-check.sh, launchd's daily look at the age of the slow sweeps and of the plans,
                                 which opens, updates or closes one issue (#2055)
lib/ludics/planclaim.py          issue-planning/scripts/plan.sh: hold one project's plan by a ref on its origin,
                                 publish it, give it up, and check the served copy (#2112)
lib/ludics/worktreeadd.py        `git worktree add`, `worktree list` and `fetch` tried again over another add's half-made
                                 worktree, for Python (worktree_add, worktree_list) and for a far side's shell
                                 (WORKTREE_ADD, FETCH_ORIGIN) (#2187, #2241)
lib/ludics/mutants.py            run-against-base.sh --mutants: the spec, a mutant in the run's tree,
                                 the report and its PR-body table (run as a script, from a copy)
lib/ludics/shellquote.py         shell_quote, bash's `printf %q`, for the guards, the driver and pr-review.sh (core.shell_quote)
lib/ludics/agy.py                one headless agy (Gemini) turn in a disposable clone: argv, message,
                                 result, clone (the gemini reviewer's and planner's)
lib/ludics/claude.py             shared read-only ``claude -p`` argv builder (--strict-mcp-config,
                                 --settings '{"disableAllHooks":true}', and explicit built-in
                                 tool bounds, for the planner, reviewer and coordinator preflight)
lib/ludics/prreview/core.py      pr-review.sh's prelude: fail/die/warn, Config, GhSession
                                 (gh_retry and its classification), parse_ref/pr_arg,
                                 checkout_pr, repo_from_cwd, api_list, mark_of
lib/ludics/prreview/<name>.py    one module per ported subcommand: run(session, args) -> int
lib/ludics/prreview/__main__.py  the dispatcher: `scripts/py -m ludics.prreview <name> ...`
lib/ludics/<script>/             the next script's package (e.g. checkprompts/, fleetworker/),
                                 with its own __main__.py
lib/ludics/tests/test_*.py       unittest suites (fake.py: a fake tool first on PATH, answering by
                                 call order or by argv routes; stategrid.py: which states a change
                                 to prreview/state.py moves, base against head, #2193; farwords.py:
                                 a far-side script's words by name, #940)
```

The helpers more than one `pr-review.sh` subcommand reads are ported once, in a module of their own:

```
prreview/jqsem.py          jq's value semantics, order and regex dialect, for every ported jq program
prreview/shtext.py         the shell's readings of text (`IFS=$'\t' read`, `${x#*$'\n'}`), encode_ref
prreview/clock.py          the clock (SHIP_PR_TEST_CLOCK), the bridged sleep, newest/age_of/freshest_age/fmt_age
prreview/budget.py         the polling budget (ludics-lite#543): the pause, the quota hold and its probe,
                           the observer locks, and the state directory every version on a host shares
prreview/knobs.py          the source-time constants beyond the core's, one forward name each
prreview/feeds.py          the feeds, the round snapshot, pr_head_read, substantive_reviews
prreview/pushlog.py        when a PR's head was pushed, by its repository's activity log (state, gate; #2034)
prreview/state.py          status_state, status_line, approval_gate, gated_state, review_rounds
prreview/poll.py           cmd_poll (poll, and every watch round)
prreview/threads.py        the review-threads walk and the open-thread gate (resolve, status, merge)
prreview/branchtip.py      whether a PR's head is its branch's tip (status, watch, merge; #960)
prreview/checkpoint.py     the review checkpoint's posted form (wave review writes it) and its hold on merge (#1242)
prreview/evidence.py       merge's EVIDENCE: a run the PR owes, by its task record or the project's list, holds it until a result for the head is posted and every finding answered (#1966)
prreview/measurement.py    merge's MEASUREMENT INPUTS: active measurements and passing results awaiting their PR hold overlapping changes, a settings-only one until it concludes (#1695, #1741, #1923)
prreview/fleetpath.py      where this checkout's fleet-worker.sh is, for the modules that run it or load its configuration
prreview/assignedrun.py    merge's ASSIGNED RUNS: an assigned correctness run holds a merge that would conflict with its commit (#1964)
prreview/drift.py          warn_base_drift (merge, watch), read_base_drift's Drift for the merge build, and
                           base_advance, the base's commits past merge's --evidence-base (#2288)
prreview/commentonly.py    whether a change is to comments only (the merge build's comments lines, #861)
prreview/mergebuild.py     merge's build of the would-be merge commit (.github/ship-pr-merge-build, #611), its plan (#1218) and its post-merge command (#1864)
prreview/mergeref.py       which merge commit the PR's own CI jobs tested, for leaving their part of that build out (#1726)
prreview/scratchspace.py   whether the merge build's scratch can be written, and what fills its volume or quota (#1751)
prreview/mergedry.py       merge-build, that build alone as a dry run for two revisions (#751)
prreview/runevidence.py    run-evidence, the line a PR owes for each run, from its run directory (#2275, #2291, #2365, #2402)
                           --carry compares heads and their merge bases in any Git checkout (#2433)
prreview/buildhistory.py   what a repository's merge build has taken on this box, for an overrun's advice (#982), and
                           the candidate a re-armed merge need not build again (#1723)
prreview/localreview.py    local-review, the local Codex review before a PR opens (#750)
prreview/rerun.py          rerun, the head's (with tip, a branch tip's, #1489) workflow runs, their
                           jobs/log tails (escapes stripped, the log saved as read, #1386), a run's completion
                           wait, one branch run's verdict (tip ... wait, #2378), and the re-run of failed jobs inside the polling budget (#1111);
                           read_jobs is the shared paginated latest-attempt reader; cancel_merged,
                           merge's cancel of the merged head's moot pull_request runs (#873)
prreview/advisoryreds.py   advisory-reds, a branch's schedule/dispatch runs' red jobs with their first failing
                           line, matched against open flake issues' ```flake-signature EREs (#920)
prreview/checkruns.py      conclusion_class, newest_first
prreview/ere.py            the advisory list, asked of grep (is_advisory, ere_valid)
prreview/gate.py           gate_checks (checks, merge, and base's merged-head source)
prreview/runners.py        build jobs that never got a runner: NO RUNNER, NEVER STARTED (checks, merge;
                           merge.py's Recovery reruns once, #560/#728)
prreview/jobsteps.py       pending job step evidence for checks heartbeat prose only (#1112)
prreview/images.py         a red check's runner image against the base's last green run of it:
                           NEW IMAGE (checks, merge; #959)
prreview/workflows.py      the workflow-file reads and the paths-ignore walk (checks/merge, base)
prreview/workflow_yaml.py  the narrow workflow-YAML readers and the glob translation
```

`execution slot`'s holder record is a module of its own, so both of its readers import it:

```
fleetworker/farargs.py     THE NAMED ARGUMENTS: how a far-side bash script takes its arguments, by name
                           (farside.py, leg.py and tiprun.py declare theirs with it; ludics#940)
fleetworker/slotrecord.py  THE HOLDER RECORD: Holder, record_holder, read_holder and its boundary
                           (slot.py's drain names a holder from it; holders.py's listing confirms it)
fleetworker/stalltree.py   A STALL's tree and slot readings (`status --tree`, `--slots`; ludics#1745):
                           the busy step, the own hold, the slot subtrees (wavedrive.py reads them)
fleetworker/outputs.py     THE OUTPUT RULE (ludics#1686): where a verb may write a file its caller names
fleetworker/holdrecord.py  THE RUN RECORD: `execution hold --record <dir>`'s RunRecord, the files
                           `conclude --from-run` reads (execution.py's FROM_RUN), and its boundary
fleetworker/treestate.py   THE TREE LINES: an `execution slot --own-checkout` batch's commit and tree state
                           in its log, at its start and end (ludics#2028)
fleetworker/runfacts.py    THE RUN'S FACTS: a slot batch's or a leg's command, commit, tree state and box, in files
                           of its run directory, which `pr-review.sh run-evidence` reads (ludics#2291)
fleetworker/batchlog.py    THE BATCH LOG: one JSON line per `execution slot` batch of a box, its grammar and
                           its reader (execution.py's THE BATCH EVIDENCE lists a worker's; ludics#181)
fleetworker/wavetimes.py   `board times`: a wave's slot waiting, idle slot time per box and launch-to-merge
                           times, from the batch logs, the board, the registry and GitHub (ludics#2055)
fleetworker/runtimes.py    THE EXPECTED FINISH: when a run would end on a box, from its batch log and its
                           slots (assign.py's THE RANKING orders a need's boxes by it; ludics#2055)
fleetworker/mergecheck.py  THE MERGE CHECK: a project's own answer, at the requested commit, whether a run could
                           count for a merge (assign.py asks it before it reserves; ludics#2257)
```

A script other than `pr-review.sh` gets a sibling package, `lib/ludics/<script>/`, run as
`scripts/py -m ludics.<script>`; its shell file becomes the one-line forward (`exec "$(dirname
"$0")/../../scripts/py" -m ludics.<script> "$@"`, with the right number of `..`).

## pr-review.sh: the command line in front of the package

Every `pr-review.sh` subcommand is served here, and the shell half is retired: `pr-review.sh` is
the usage text, the source-time knobs and their validation, and the forward (its implementation
before the retirement is `git show c66d06b:ship-pr/scripts/pr-review.sh`). What it still defines,
and why:

- the knobs (`GRACE`, `CHECKS_INTERVAL`, `BUDGET_DIR`, ...), resolved from the environment and
  validated once, so a bad value is refused before anything runs. `PY_FORWARD_VARS` hands each to
  the Python as `SHELLVAR=ENVNAME` (with `Config` or `knobs.py` reading `ENVNAME`), because a
  suite's `retune` and `main`'s `--repo` change the shell variable, not the environment. A
  constant whose being SET is itself meaningful (`SHIP_PR_ADVISORY_CHECKS`) has a private
  environment name for the forward;
- `main`, which execs `scripts/py -m ludics.prreview <subcommand>`, and `py_usage`, the one
  refusal it makes itself (bash's own `${1:?}` message for a reader with no PR);
- `py_forward`, `py_bridge_state` and `py_native_path`: the forward, and the bridge below;
- a `cmd_<name>` stub per subcommand (`py_forward call <name> "$@"`), for the fixture suites,
  which source the script and call the function;
- `fail`/`die`, for the refusals above, and `jq`/`jq_lf` with the line-ending probe
  (ludics-lite#335), which nothing in the script runs any more: they are for the scripts that
  source it and run jq themselves, the fixture suites and `pr-review-api-contract.sh`.

A new subcommand is a module `lib/ludics/prreview/<name>.py` with `run(session: GhSession, args:
list[str]) -> int` (the core: `session.retry`, `pr_arg`, `fail`/`die`, `cli.emit`; `fail(rc, ...)`
ends the command from any depth with `pr-review.sh: <message>` on stderr), its `case` and its
`PORTED` entry in `__main__.py`, its name in `main`'s case in `pr-review.sh` with a `cmd_<name>`
stub, and any new knob in `PY_FORWARD_VARS`. Run its suites as *Which suites drive each
module* says, and the hostile pass (`ship-pr/scripts/run-pr-review-hostile.sh`, which needs
`en_US.UTF-8` and takes suite file names to run those alone).

### The shell bridge, and what it does not cover

The pr-review suites source the script and define `gh` as a shell **function**. When the
forwarder sees that `gh` or `git` is a function, it writes the shell's functions, variables and
`-u`/`pipefail` options to a file (`pr-review-bridge.<pid>.*` under TMPDIR, removed on return),
and the Python runs each such call as `<the same bash> -c '. <file>; gh "$@"'`. That is what the
shell's own `$(gh ...)` subshell saw, so a fixture that keeps its counters in files (they all do,
for that reason) behaves the same. In production nothing is a function and `gh` is the binary.

Not bridged: a suite's stub of the **clock** (`date`, SECONDS). The clock is an environment
interface instead, `SHIP_PR_TEST_CLOCK` (`prreview/clock.py`, shared by every port): a file holding
an epoch second that IS the clock -- every age and deadline is read from it -- and that a sleep
advances instead of waiting. A suite that exports it drives every subcommand's clock;
test-pr-review-watch.sh runs every case on it.

`sleep` IS bridged (with `gh` and `git`): a suite's `sleep` observes the wait -- the pauses it logs,
what it lets happen meanwhile (test-pr-review-budget.sh's SLEEP_HOOK) -- which only a call carries.
When the forwarding shell defines one, it is every sleep the Python takes, the test clock's
included, so a suite that defines one under SHIP_PR_TEST_CLOCK advances that clock in it.

## Helpers shared across subcommands

A port needs a helper another port already has: import it from the module above (or from
`core.py`), never port it a second time. During a wave of parallel ports, each porter ported what
its subcommand needed into its own module and marked it `# SHARED-CANDIDATE: <shell function>`;
the integration consolidated those into the modules above, one implementation each, and removed
the markers. Two remain, in `postmergecleanup/`, on purpose (`git grep SHARED-CANDIDATE` lists
them with their reasons): its `printf %q` (bash 5's rules, computed) beside `ludics/shellquote.py`
(which asks the running bash), and its signal-safe process runner beside `proc.run_tool`.

## Wave prep host paths

For a lock shared by a wave's workers on one host, use prep's `SCR_PARENT`: the parent of that
worker's `SCR`, including `hosts.<box>.scratch` for a remote CLI worker. Launch creates the task
scratch directory and therefore its parent. `WAVE_DIR` belongs to the coordinator; prep refuses
that placeholder in parts rendered for a remote worker (the exact boundary is in waveprep.py's
header). The MixedWave unit cases cover both hosts and an agent-host `WAVE_DIR` control; on the
base they fail on the missing built-in and the accepted remote path (ludics#1134).

## Native Codex wave briefs

`wave prep` selects `templates/native-codex/` through the same transport/kind lookup as the
other shipped kinds. Its four own parts describe mid-turn coordinator messages and local
managed foreground command sessions, following `references/native-codex.md`. Shared handoff
blocks retain their format; the native worker sends them by message and waits for dispatch.
The shipped planning parts (`templates/shared/`, waveprep's `PAIRED` kinds) are not for this
kind: Codex-coordinated pairing requires explicit confirmation and wave-local parts. The Prep regression renders without wave-local common parts; running it
against the pre-template base must refuse on missing who.md, rather than pass with placeholders.

## Stacked wave prep briefs

Prep reads a project's brief part at its task base first, then at the local
`origin/<vars.MAIN>` commit if absent. It reports the path, SHA and source; no fetch or checkout
read supplies a fallback. BASE_ORIGIN identifies the default tip only on a SHA match and otherwise
names the explicit revision, so a stacked launch keeps its own base (#1099).
The Prep unit cases and the "wave kit" shell section pin this boundary; the new cases fail
against the pre-change implementation (missing fallback, provenance and BASE_ORIGIN).

Agent notes (#1347). Prep and CLI launch share the rival check. It reads GitHub's issue-side
closing links alongside the head and number searches, and uses the merge warning scanner's
keyword rules for each PR's title and body. The `wave kit` fixture pins the prose NOTE and the
head and keyword refusals. The prose unit fixture refuses on the old implementation.

## Wave review evidence

Prep records the rendered task section for the review checkpoint. Review includes that section
beside the issue, with the worker's brief available for tasks prepared before the snapshot.
For a post-wave task, the launch record supplies the source issue number when the caller omits
the subject flags. Confirm can read the current PR's inline comments and replies with one
paginated GET. The Review unit cases and the `wave kit` shell section pin these inputs (#1235).

## Which suites drive each module

The unit tests (`lib/ludics/tests/test_*.py`) run whole in CI's `python-unit` shards at the PR's head;
before a push that touches `lib/`, run the modules the change reaches (`scripts/py
scripts/run-python-tests.py --modules <module>...`) and leave the whole run to CI. A suite that drives a module through its command line can also pin what the module
prints, and that suite is the one that goes red only in CI when nobody knew it drove the verb.
`issue-wave/scripts/test-fleet-execution.py` pinned `execution window`'s usage line, so adding
`[--no-gap]` went red there (ludics-lite#667). A new `execution` action broke the usage pin in
`test-fleet-worker.sh`'s "execution run and conclude --from-run" section, not in "usage" (#811). So
before a push, run the suites listed under each module the diff changes, slot-wrapped, through
`scripts/run-bash32.sh` (Bash 3.2, on a Mac). Their Bash 5 run is CI's Ubuntu jobs, which the PR
cites (the top-level `README.md`, *Tests*; #754). Each suite line below is a command: the arguments
on a `test-fleet-worker.sh` line are its section selection, a `.py` suite outside `lib/` runs as `python3
<path>` (`scripts/run-bash32.sh python3 issue-wave/scripts/test-fleet-execution.py`), a
`lib/ludics/tests/` path runs as `scripts/py -m unittest ludics.tests.<name>`, and a glob stands for
each suite it matches.

A line is the map author's reading of the module's call paths: the verbs it serves, and the modules
that import it. It may name more than strictly drives the module, and it cannot prove that no other
suite does. check-prompts (`checkprompts/suitemap.py`) pins the map's shape: each module has
exactly one line, and every suite, glob and section the line names exists. A new module needs its
line. A new section, a new suite, or a verb a suite starts to drive needs the lines it reaches.

A module word may name a PART of the module instead, `module.py:NAME`: a function, class or
plain-name assignment at its top level (check-prompts reads the names from the source). A part's
line is for a diff confined to the parts it names, their bodies and nothing else in the module:
such a diff runs the line of each part it changes. Any other change to the module (its imports, an
unnamed part, a statement between the parts) runs the module's own line, which every module keeps.
A part's line is the map author's reading of the verbs that part serves, as a module's line is.
`fleetworker/__main__.py:run_verb` is the verb table: a diff to one of its arms (a new verb, say)
also runs the line of the module that arm calls, which names the verb's own section.
`fleetworker/farside.py`'s own line is the whole of `test-fleet-worker.sh` on purpose: its
`HELPERS` is every far side's prelude (`transport.prelude`), and `FRESHNESS`, `REFRESH` and
`FLEET_PYTHON` reach the execution actions through `refresh_box` and the registry. A change to one
verb's script is one of its named parts.

The `Config` and `load_config` parts apply together only to adding a field and its
environment lookup. Run the reader module's line too. For example, `skills_repository`
also selects `fleetworker/lease.py`. `owed` recognises a single new string field, its
matching keyword (optionally with a new literal default constant) and one changed
module reading the attribute. See its header for the exact forms. Other config edits
keep the whole module line. In particular a change to validation can affect every verb.

The other parts of `fleetworker/config.py` and `transport.py` name the sections and unit modules that
read them, by a trace of each (ludics#2026). A site default is read when the roster is the default
one, `FLEET_BOXES` unset or naming the same boxes, and its own knob is unset. Runs that only carry the
value to the registry, which parses it for a reservation alone, are not on its line. What the launcher
suite's shared setup calls (the prelude, `run_on`, the registry's program) has no part: every section
reaches it.

In `prreview/knobs.py`, the gate loads its knobs together for base, checks and merge,
even when only one verb uses a value. Watch also reads `stale_base`. The polling caps
are read before dispatch, so `poll_caps` keeps the whole module line.

For worker verbs and execution actions, `issue-wave/scripts/test-fleet-worker.sh
--sections-calling <verb> [action [--mode]]` lists sections containing recognised source
calls, including the suite's worker setup helpers. The closed lexical boundary is in
`fleetworker/suitecalls.py`'s header: this is evidence for the part lines, not proof of
Python call-path coverage. Execution parts also include indirect callers (`assign` uses
`window`, for example). Unnamed execution helpers and its dispatch table keep the module line.

Selecting runs and keeping their greens are separate questions. The map selects: an edit to a
module's named part selects that part's line. An edit to one section of a suite's file has no line
here; it selects that section, by its name. Whether an earlier green still counts is by whole file,
over a rebase or added commits alike, as the wave brief's *Which green counts* states
(`issue-wave/templates/shared/landing.md`; the review checkpoint applies the same rule). So either
edit also voids the green of every other run the PR owes that reads the edited file.
Add `--carry SHA`, the commit of an earlier green, to have `owed` say so of each owed run and print
the commands of the void ones alone. It judges commits, so commit first: it refuses uncommitted changes.

From the checkout root, `scripts/py -m ludics.owed --base origin/main` prints the union for
the committed diff from the merge base to HEAD. Add `--head REF` to inspect another tip against
the checkout's current map. Use `--paths PATH ...` instead for checkout-relative paths without
hunks (whole files). The one directory key, `issue-wave/templates/`, covers every path below it.
The files that are no module and may have a line are `FILES` in `checkprompts/suitemap.py`.
A changed suite also selects each suite that sources it: every `test-pr-review-*.sh` for
`test-pr-review-lib.sh` (#2182). A note names the unit modules that import a changed module and that
its line leaves out: add those that test it to the line.
A `#` line is a note, every other line a command, and a line that ends in a backslash goes on in the
next. A note `# CI on <platform>: <run>` is a run that is CI's to make: a suite no Mac runs, or the shard of
the hostile pass that repeats a changed `test-pr-review-*.sh` (#2306).
The unit modules are one `run-python-tests.py --modules` command, with `--jobs` where the times in
that script say that running them side by side saves enough (#2279). The suites a Mac runs come
last, in `scripts/run-bash32.sh --jobs` commands that run them side by side (#217), after the
launcher's own commands. Each command is made to fit a slot: a pair of shards of a whole launcher run, as many
selected sections as fit by the times in `test-fleet-worker.sh`'s `--jobs` table (#2181), or as many
other suites as fit by `MAC_SECONDS` in `owed.py`, whose comment says how to renew a time and which
suite is printed in parts (#2239). A section or suite with no record has a command of its own. An edit to comments alone, of a Python file, `scripts/py` or a shell suite,
owes only the runs that may read the file as text. For `scripts/py` those are the ones that `RUN_ONLY` in `owed.py` does not
list; add a shell file there once its suites have been read. The notes name uncovered paths for a person to
assess, where two versions of a module that has parts first differ outside them, and uncommitted
changes, which are not read. See `owed.py` for the exact boundaries.
`scripts/py -m ludics.bash5 <pr>` joins that list with the jobs that ran it at the PR's head and prints
the Bash 5 table for the PR body, or names what keeps it from being whole (#2123).
CI reads the same map: `cijobs.py` names the jobs of `skill-scripts.yml` a pull request skips
(#938), so a line that is too short also skips the suite there, until `main`'s full run. A change to
`skill-scripts.yml` or `scripts/preflight.sh` runs every job there, whatever its line says.
`scripts/py -m ludics.suitetrace` finds such lines: it runs the suites on copies that record which
functions they call, and names each line that misses a job (#2036). It runs weekly, in
`.github/workflows/suite-map-weekly.yml`; what it does not see is in its header.
It also prints each suite and launcher section that a line leaves out though it reaches the module
(#2103), and its exit status does not count those. After an ordinary edit, a new test say, trace that
suite alone, by its path: `run OUT --only <suite>`, then `judge OUT --only <suite>`. A unit module takes seconds.
CI does so for each unit module a pull request changes, in its pyright job (#2255), where a LEFT OUT line is printed
and fails nothing; `--changed <base>` in place of `--only <suite>` repeats that.
So give a module the suites of every job that runs its code, not only of its own command:
`merge` loads the fleet configuration, and `prs` reads a merge build's lock. Give it each launcher
section that reaches it, but for what the suite's setup reaches in nearly every one:

Shared setup is what at least 2/3 of a suite's sections reach.

`suitetrace` reads the share from that line. On the trace of #2103 a name is reached by all 45
sections (a verb's start), by 32 to 35 (the fixture's lease claim, and the listing of open executions
after a section), or by 29 at most, and 2/3 falls in that last gap.

The unit modules are traced too (#2182), and a line need not name each one that reaches its module: most
do so through another module's code, all of them run in CI at every head, and naming them all would add
1979 lines here. So

A unit module is listed for what at most 3 unit modules reach, and for what it imports.

Importing a module runs it too. `prs` and `test-python-shards.py` import the build gate's modules
through `mergebuild.py`, and every fleet verb imports about half the package at start-up. For a
module it calls nothing in, "usage" and `test-cache-misses.py` stand for the rest. `test_owed` holds
each module a fleet verb imports to a launcher section and that suite, its parts too: a constant, a
class and a function's defaults run at import.

A new `pr-review` option must be classified in `test_prreview_pathargs`. `owed` prints that module
first for any `prreview/` change, a check of seconds ahead of the full run, which stays required.

A usage case matches the verb and its positional tail, not the option list between them (the rule
`test-fleet-worker.sh`'s usage cases follow), so a PR that adds an option does not edit the cases
of every suite that drives the verb.

What a suite reads, for `--carry`, is `INPUTS` and `SECTION_READS` in `owed.py` (ludics#1731, #2026,
#2102). A suite with no entry there is taken to read every path, and so is a unit module. An entry
that leaves out part of the package belongs to a suite that copies the rest, so a module it comes to
need fails there as missing: the launcher suite, whose "fixture copy" section pins what its setup
copies, `test-pr-review-lib.sh`, `test-post-merge-cleanup.sh` and `scripts/test-py.sh`. A new file
that such a suite reads needs its entry. The other `test-pr-review-*.sh` run the checkout's own copy, and
`LOADS` there names the `pr-review` verbs each one runs (#2332). `owed` follows what those import, so a new
import needs no entry, and a verb that a suite starts to run needs its name: the weekly trace is red
on a file that a suite reads past its entry.

The suites of the lint guards also judge files across the checkout, each by its guard's scope.
`owed` names them in one fixed note,
the same for every diff: check the guard's own scope before carrying a green of one.

```
issue-wave/templates/
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_*.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

scripts/wake-lab.sh
    scripts/test-wake-lab-linux.sh
    scripts/test-wake-lab.sh
    issue-wave/scripts/test-fleet-execution.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_queue.py

scripts/wake-lab-wsl.sh
    scripts/test-wake-lab-linux.sh
    scripts/test-wake-lab.sh
    scripts/test-check-ps-pipes.sh

scripts/wake-lab-hosts.example.sh
    scripts/test-wake-lab-linux.sh
    scripts/test-wake-lab.sh

scripts/wake-lab-idle.sh
    scripts/test-wake-lab-idle.sh

.github/workflows/macos-weekly.yml
    issue-wave/scripts/test-fleet-worker.sh "shard selection"
    scripts/test-workflow-reporters.py
    ship-pr/scripts/test-pr-review-api-contract.sh
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_localci.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_fleetcutreport.py

.github/workflows/api-contract.yml .github/workflows/base-watch-reusable.yml
.github/workflows/recorded-times-weekly.yml .github/workflows/suite-map-weekly.yml
.github/workflows/windows-git-bash.yml
    scripts/test-workflow-reporters.py
    lib/ludics/tests/test_bash5.py

.github/workflows/base-watch.yml
    lib/ludics/tests/test_bash5.py

.github/workflows/skill-scripts.yml
    scripts/test-python-shards.py
    scripts/test-preflight.sh
    scripts/test-workflow-reporters.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_localci.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_suitetrace.py
    lib/ludics/tests/test_fleetcutreport.py

ship-pr/scripts/run-pr-review-hostile.sh
    ship-pr/scripts/test-pr-review-hostile.py

ship-pr/scripts/post-merge-cleanup.sh
    ship-pr/scripts/test-post-merge-cleanup.sh
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

issue-wave/scripts/bg-run.sh
    issue-wave/scripts/test-bg-run.sh
    issue-wave/scripts/test-fleet-worker.sh unstick "gemini workers" board "conclude --from-bg-run" tip-run "execution revisions resolve" "execution leg (under bg-run" "execution slot" "wave kit"
    lib/ludics/tests/test_bgrun.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_idleleg.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_runevidence.py
    lib/ludics/tests/test_unstick_turnlock.py

issue-wave/scripts/cache-misses.py
    issue-wave/scripts/test-cache-misses.py

ship-pr/scripts/pr-review-api-contract.sh
    ship-pr/scripts/test-pr-review-api-contract.sh

ship-pr/scripts/pr-review.sh
    ship-pr/scripts/test-pr-review-*.sh
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_localreview.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_pathargs.py
    lib/ludics/tests/test_prreview_scan.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

issue-wave/scripts/fleet-worker.sh
    issue-wave/scripts/test-fleet-worker.sh usage "execution slot" "the real checkout"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_stream.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_mergebuild.py

scripts/py
    scripts/test-py.sh
    issue-wave/scripts/test-fleet-worker.sh
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-*.sh
    ship-pr/scripts/test-post-merge-cleanup.sh
    scripts/test-check-bidi-controls.sh
    scripts/test-check-mkdir-claims.sh
    scripts/test-check-ps-pipes.sh
    scripts/test-check-scratch-dirs.sh
    scripts/test-preflight.sh
    scripts/test-python-shards.py
    scripts/test-run-against-base.sh
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_suitetrace.py

pyrightconfig.json
    lib/ludics/tests/test_owed.py

README.md
    issue-wave/scripts/test-fleet-worker.sh "the real checkout"

lib/ludics/README.md
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_suitetrace.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

.github/wave-brief.md
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

issue-planning/SKILL.md
    lib/ludics/tests/test_agecheck.py
    lib/ludics/tests/test_planclaim.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

issue-wave/references/coordinator-kit.md
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

ship-pr/SKILL.md
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

scripts/prompt-word-ceilings.txt
    lib/ludics/tests/test_checkprompts_cli_checks.py

scripts/python-test-cuts.txt
    scripts/test-python-shards.py

scripts/python-timings.py
    scripts/test-python-shards.py
    lib/ludics/tests/test_fleetcutreport.py

scripts/fleet-cut-report.py
    lib/ludics/tests/test_fleetcutreport.py

scripts/run-python-tests.py
    scripts/test-python-shards.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_suitetrace.py

scripts/run-against-base.sh
    lib/ludics/tests/test_prreview_runevidence.py
    scripts/test-run-against-base.sh
    scripts/test-check-ps-pipes.sh

scripts/run-bash32.sh
    scripts/test-run-bash32.sh

scripts/run-suites.sh
    scripts/test-run-suites.sh
    scripts/test-run-bash32.sh
    scripts/test-preflight.sh

scripts/install-linux.sh
    scripts/test-install-linux.py
    scripts/test-preflight.sh
    lib/ludics/tests/test_checkprompts_cli.py

scripts/fleet-peers.py
    scripts/test-fleet-peers.py
    lib/ludics/tests/test_checkprompts_cli.py

scripts/age-check.sh
    lib/ludics/tests/test_agecheck.py

scripts/preflight.sh
    scripts/test-preflight.sh
    issue-wave/scripts/test-fleet-worker.sh "the real checkout"
    lib/ludics/tests/test_owed.py

scripts/check-bidi-controls.sh
    scripts/test-check-bidi-controls.sh
    scripts/test-preflight.sh

scripts/check-jq-shapes.sh
    scripts/test-check-jq-shapes.sh

scripts/check-mac-addresses.sh
    scripts/test-preflight.sh

scripts/check-mkdir-claims.sh
    scripts/test-check-mkdir-claims.sh
    scripts/test-preflight.sh

scripts/check-parse-guards.sh
    scripts/test-check-parse-guards.sh

scripts/check-prompts.sh
    scripts/test-preflight.sh
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

scripts/check-ps-pipes.sh
    scripts/test-check-ps-pipes.sh
    scripts/test-preflight.sh

scripts/check-scratch-dirs.sh
    scripts/test-check-scratch-dirs.sh

scripts/check-silent-setup.sh
    issue-wave/scripts/test-fleet-worker.sh "section call listing" "section leftover check"
    scripts/test-preflight.sh

scripts/guard-import-closure.py
    scripts/test-preflight.sh

owed.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_suitetrace.py
    lib/ludics/tests/test_fleetcutreport.py

cijobs.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_localci.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_suitetrace.py
    lib/ludics/tests/test_fleetcutreport.py

bash5.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_fleetcutreport.py

suitetrace.py
    lib/ludics/tests/test_suitetrace.py

localci.py
    lib/ludics/tests/test_localci.py
    lib/ludics/tests/test_integrationlegs.py

integrationlegs.py
    ship-pr/scripts/test-pr-review-base-pushless.sh
    ship-pr/scripts/test-pr-review-base-verdict.sh
    issue-wave/scripts/test-fleet-worker.sh tip-run "execution run and conclude --from-run"
    ship-pr/scripts/test-pr-review-base-red.sh
    ship-pr/scripts/test-pr-review-base-settle.sh
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_integrationlegs.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_fleetworker_tiprun.py

cli.py proc.py
    issue-wave/scripts/test-fleet-worker.sh
    issue-wave/scripts/test-fleet-execution.py
    ship-pr/scripts/test-pr-review-*.sh
    ship-pr/scripts/test-post-merge-cleanup.sh
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_checkbidi.py
    lib/ludics/tests/test_checkmkdir.py
    lib/ludics/tests/test_checkpspipe.py
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_trackedfiles.py
    lib/ludics/tests/test_agecheck.py
    lib/ludics/tests/test_planclaim.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-cache-misses.py
    scripts/test-check-bidi-controls.sh
    scripts/test-check-mkdir-claims.sh
    scripts/test-check-ps-pipes.sh
    scripts/test-py.sh
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_config.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_gate.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_holders.py
    lib/ludics/tests/test_fleetworker_holdrecord.py
    lib/ludics/tests/test_fleetworker_idleleg.py
    lib/ludics/tests/test_fleetworker_lastpushed.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_outputs.py
    lib/ludics/tests/test_fleetworker_schedule.py
    lib/ludics/tests/test_fleetworker_siblingscan.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_treestate.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_fleetworker_wavetimes.py
    lib/ludics/tests/test_fleetworker_winwitness.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_localci.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_proc.py
    lib/ludics/tests/test_prreview_advisoryreds.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_core.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_localreview.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergelease.py
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_pushlog.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_rerun.py
    lib/ludics/tests/test_prreview_runners.py
    lib/ludics/tests/test_prreview_scan.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py
    lib/ludics/tests/test_suitetrace.py
    lib/ludics/tests/test_worktreeadd.py

fs.py
    ship-pr/scripts/test-pr-review-base-verdict.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    ship-pr/scripts/test-pr-review-base-settle.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_agecheck.py
    lib/ludics/tests/test_planclaim.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py

shellquote.py
    ship-pr/scripts/test-pr-review-*.sh
    issue-wave/scripts/test-fleet-worker.sh load "prs (" sibling-scan "execution leg" "wave kit"
    scripts/test-preflight.sh
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_treestate.py
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_core.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_agecheck.py
    lib/ludics/tests/test_planclaim.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_suitetrace.py

agecheck.py
    lib/ludics/tests/test_agecheck.py

planclaim.py
    lib/ludics/tests/test_planclaim.py

worktreeadd.py
    issue-wave/scripts/test-fleet-worker.sh "launch / attach" "execution leg" tip-run sibling-scan "wave kit" "base gate" "codex workers" "execution assign" "conclude --standing-handback" "failure verdicts" "gemini workers" halt "preflight (tmux server" unstick usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-post-merge-cleanup.sh
    lib/ludics/tests/test_worktreeadd.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_planclaim.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_siblingscan.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_fleetworker_workers.py

mutants.py
    lib/ludics/tests/test_mutants.py
    scripts/test-run-against-base.sh

agy.py
    issue-wave/scripts/test-fleet-worker.sh preflight "gemini workers" "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py

claude.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_claude.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py

cachemisses.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_cachemisses.py

winargs.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    lib/ludics/tests/test_proc.py
    lib/ludics/tests/test_postmergecleanup.py

grammar.py
    issue-wave/scripts/test-fleet-worker.sh "execution leg" tip-run refresh "execution assign"
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py

bytecode.py
    scripts/test-py.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bytecode.py

bgrun.py
    issue-wave/scripts/test-fleet-worker.sh "conclude --from-bg-run" tip-run board "execution revisions resolve" "execution leg (under bg-run" "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bgrun.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py

trackedfiles.py
    scripts/test-check-bidi-controls.sh
    scripts/test-check-mkdir-claims.sh
    scripts/test-check-ps-pipes.sh
    scripts/test-preflight.sh
    lib/ludics/tests/test_trackedfiles.py
    lib/ludics/tests/test_planclaim.py
    lib/ludics/tests/test_checkbidi.py
    lib/ludics/tests/test_checkmac.py
    lib/ludics/tests/test_checkmkdir.py
    lib/ludics/tests/test_checkpspipe.py

checkmac.py
    scripts/test-preflight.sh
    lib/ludics/tests/test_trackedfiles.py
    lib/ludics/tests/test_checkmac.py

checkbidi/__main__.py checkbidi/scanner.py
    scripts/test-check-bidi-controls.sh
    scripts/test-preflight.sh
    lib/ludics/tests/test_trackedfiles.py
    lib/ludics/tests/test_checkbidi.py
    lib/ludics/tests/test_checkmac.py
    scripts/test-check-mkdir-claims.sh
    lib/ludics/tests/test_checkmkdir.py
    scripts/test-check-ps-pipes.sh
    lib/ludics/tests/test_checkpspipe.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

checkmkdir/__main__.py checkmkdir/scanner.py
    scripts/test-check-mkdir-claims.sh
    scripts/test-preflight.sh
    lib/ludics/tests/test_trackedfiles.py
    lib/ludics/tests/test_checkmkdir.py
    scripts/test-check-ps-pipes.sh
    lib/ludics/tests/test_checkpspipe.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

checkpspipe/__main__.py checkpspipe/scanner.py
    scripts/test-check-ps-pipes.sh
    scripts/test-preflight.sh
    lib/ludics/tests/test_trackedfiles.py
    lib/ludics/tests/test_checkpspipe.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

checkprompts/__main__.py checkprompts/brieftemplate.py
checkprompts/cleanup.py
checkprompts/frontmatter.py checkprompts/readwhen.py checkprompts/registers.py
checkprompts/roster.py checkprompts/sectionrefs.py checkprompts/slots.py checkprompts/suitemap.py
checkprompts/verdicts.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_checkprompts.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

checkprompts/bytes_view.py checkprompts/links.py checkprompts/tree.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_checkprompts.py
    lib/ludics/tests/test_cijobs.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

checkprompts/ceilings.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_checkprompts.py

fleetworker/config.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    issue-wave/scripts/test-fleet-worker.sh
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    lib/ludics/tests/test_fleetworker_stream.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_config.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_gate.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_holders.py
    lib/ludics/tests/test_fleetworker_holdrecord.py
    lib/ludics/tests/test_fleetworker_idleleg.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_schedule.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_stall.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_fleetworker_wavetimes.py
    lib/ludics/tests/test_fleetworker_winwitness.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_prreview_mergelease.py

fleetworker/transport.py fleetworker/sshlog.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    issue-wave/scripts/test-fleet-worker.sh
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    lib/ludics/tests/test_fleetworker_stream.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_gate.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_schedule.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_decide.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_stall.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_wavetimes.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/transport.py:BG_RUN_TAG fleetworker/transport.py:bg_run_path
fleetworker/transport.py:bg_run_source fleetworker/transport.py:carried_bg_run
    issue-wave/scripts/test-fleet-worker.sh "conclude --from-bg-run" "execution tip-run" "execution revisions resolve" "execution leg" board "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py

fleetworker/__main__.py fleetworker/identity.py
    issue-wave/scripts/test-fleet-worker.sh
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_stream.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/__main__.py:run_verb
    issue-wave/scripts/test-cache-misses.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-fleet-execution.py
    lib/ludics/tests/test_fleetworker_status.py

fleetworker/__main__.py:VERBS
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py

fleetworker/config.py:Config fleetworker/config.py:load_config
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_config.py

fleetworker/config.py:DEFAULT_SLOTS
    issue-wave/scripts/test-fleet-worker.sh preflight "execution slot" "the real checkout"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_config.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

fleetworker/config.py:GPU_TOKENS_DEFAULT fleetworker/config.py:CPU_ON_TOKENS_DEFAULT
    issue-wave/scripts/test-fleet-worker.sh preflight "execution slot" "the real checkout"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_config.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_checkprompts_cli.py

fleetworker/config.py:SHORT_BOUND
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_decide.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_prreview_mergebuild.py

fleetworker/config.py:SpecError fleetworker/config.py:box_spec_text fleetworker/config.py:box_spec_count
fleetworker/config.py:box_correctness_slots fleetworker/config.py:box_correctness_slots_text
fleetworker/config.py:box_gpu_tokens fleetworker/config.py:box_gpu_tokens_text
fleetworker/config.py:box_cpu_on_tokens
    issue-wave/scripts/test-fleet-worker.sh preflight "execution slot" "execution leg" "execution tip-run" "execution run and conclude" "conclude --from-bg-run" board "gemini workers" "prs (" "the real checkout" "launch /" "execution assign" "execution conclude --standing-handback"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_config.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_idleleg.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_stall.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_schedule.py
    lib/ludics/tests/test_fleetworker_wavetimes.py

fleetworker/farside.py fleetworker/farargs.py
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-fleet-worker.sh
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    scripts/test-py.sh
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_runevidence.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_deliver.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:REFRESH fleetworker/farside.py:REFRESH_ARGS
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-fleet-worker.sh refresh "execution run and conclude --from-run" "execution tip-run"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:CODEX_ASK fleetworker/farside.py:CODEX_LOGIN fleetworker/farside.py:CODEX_ENDED
fleetworker/farside.py:CODEX_LINE
    issue-wave/scripts/test-fleet-worker.sh preflight "launch /"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_wave_queue.py

fleetworker/farside.py:GHPROBE fleetworker/farside.py:PREFLIGHT
fleetworker/farside.py:PROBE_ARGS fleetworker/farside.py:PREFLIGHT_ARGS fleetworker/farside.py:LAUNCH_EXISTS_ARGS
fleetworker/farside.py:LAUNCH_FETCH_ARGS fleetworker/farside.py:LAUNCH_ARGS fleetworker/farside.py:LAUNCH_DROP_ARGS
fleetworker/farside.py:ATTACH_ARGS fleetworker/farside.py:CLOSE_ARGS
fleetworker/farside.py:LAUNCH_EXISTS fleetworker/farside.py:LAUNCH_FETCH fleetworker/farside.py:LAUNCH_WORKTREE
fleetworker/farside.py:LAUNCH_DROP_BRIEF fleetworker/farside.py:LAUNCH_PREPARE fleetworker/farside.py:LAUNCH_START
fleetworker/farside.py:LAUNCH fleetworker/farside.py:LAUNCH_NOT_STARTED fleetworker/farside.py:_REFUSE_EXIT
fleetworker/farside.py:LAUNCH_STANDING_WORKTREE
fleetworker/farside.py:LAUNCH_RESULT
fleetworker/farside.py:LAUNCH_STANDING_START fleetworker/farside.py:VERDICT fleetworker/farside.py:ATTACH
fleetworker/farside.py:CLOSE
    issue-wave/scripts/test-fleet-worker.sh preflight "the real checkout" "base gate" "coordinator lease" halt "launch /" "failure verdicts" unstick "codex workers" "gemini workers" usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:ghprobe
fleetworker/farside.py:_proven_refusals
fleetworker/farside.py:structured_launch
    issue-wave/scripts/test-fleet-worker.sh preflight "the real checkout" "base gate" "coordinator lease" halt "launch /" "failure verdicts" unstick "codex workers" "gemini workers" usage "wave kit" "execution assign" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/farside.py:_CLAUDE_STREAM_READERS
    issue-wave/scripts/test-fleet-worker.sh "launch /" "failure verdicts" unstick "codex workers" "gemini workers" usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py

fleetworker/farside.py:STATUS fleetworker/farside.py:STATUS_ARGS
    issue-wave/scripts/test-fleet-worker.sh "launch /" "failure verdicts" unstick "codex workers" "gemini workers" usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:STATUS_TREE fleetworker/farside.py:STATUS_SLOTS
    issue-wave/scripts/test-fleet-worker.sh "failure verdicts" "execution slot"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:HOLDERS_READ
    issue-wave/scripts/test-fleet-worker.sh "failure verdicts" "execution slot" unstick "gemini workers"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/farside.py:LOG fleetworker/farside.py:LOG_LAST_RESULT fleetworker/farside.py:LOG_SINCE_MESSAGE
fleetworker/farside.py:LOG_ARGS fleetworker/farside.py:LOG_TURNS_ARGS
    issue-wave/scripts/test-fleet-worker.sh "launch /" "codex workers" "gemini workers" "log --last-result"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:UNSTICK fleetworker/farside.py:RECORD_TARGET fleetworker/farside.py:TARGET_READER
fleetworker/farside.py:OWN_HOLDS fleetworker/farside.py:TURN_LOCK fleetworker/farside.py:UNSTICK_ARGS fleetworker/farside.py:RECORD_ARGS
    issue-wave/scripts/test-fleet-worker.sh unstick "failure verdicts" "codex workers" "gemini workers" usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_unstick_turnlock.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/farside.py:LS
    issue-wave/scripts/test-fleet-worker.sh "launch /" "failure verdicts"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py

fleetworker/handoff.py
    issue-wave/scripts/test-fleet-worker.sh "gemini workers" "log --last-result" "wave kit" "execution assign" "launch /" "codex workers"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_stall.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/execution.py
    issue-wave/scripts/test-fleet-worker.sh execution "prs (" refresh "base gate" "launch /" "wave kit" board halt "gemini workers" "section leftover check"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_stall.py
    lib/ludics/tests/test_fleetworker_wavetimes.py

fleetworker/registry.py
    issue-wave/scripts/test-fleet-worker.sh execution "prs (" refresh "base gate" "launch /" "wave kit" board halt last-pushed "gemini workers" "section leftover check"
    issue-wave/scripts/test-fleet-execution.py
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_measurement.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_stall.py

fleetworker/registry.py:check_capacity fleetworker/registry.py:owner_list fleetworker/registry.py:slot_holders
    issue-wave/scripts/test-fleet-worker.sh "execution run" "execution assign" "execution slot" "execution tip-run" "wave kit"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_stall.py

fleetworker/execution.py:BATCH_SLOT_WAIT
    issue-wave/scripts/test-fleet-worker.sh "execution assign" "execution slot" "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_wave.py

fleetworker/execution.py:from_run_payload
fleetworker/execution.py:conclude_from_run
    issue-wave/scripts/test-fleet-worker.sh "execution run and conclude --from-run"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_execution.py

fleetworker/execution.py:from_bg_run_payload
fleetworker/execution.py:conclude_from_bg_run
fleetworker/execution.py:locate_bg_run
fleetworker/execution.py:AmbiguousBgRun
    issue-wave/scripts/test-fleet-worker.sh "execution conclude --from-bg-run" "execution tip-run" "execution revisions resolve" "execution leg" board
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_execution.py

fleetworker/execution.py:standing_handback_payload
fleetworker/execution.py:standing_handback
    issue-wave/scripts/test-fleet-worker.sh "execution conclude --standing-handback" "wave kit" board
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_execution.py

fleetworker/execution.py:listing
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wavetimes.py

fleetworker/execution.py:owned_read
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" "gemini workers" "execution tip-run" "execution run and conclude --from-run"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_leg.py

fleetworker/execution.py:open_hold
fleetworker/registry.py:time_left
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_stall.py

fleetworker/execution.py:window_gap
fleetworker/execution.py:window_deadline
fleetworker/execution.py:window_wait_pending
fleetworker/execution.py:pending_answer
fleetworker/execution.py:registry_answer
fleetworker/execution.py:gap_wait
fleetworker/execution.py:window_payload
fleetworker/execution.py:with_gap
fleetworker/execution.py:window_lines
    issue-wave/scripts/test-fleet-worker.sh "execution run and conclude --from-run" "execution tip-run" "execution assign" "execution leg" "execution slot" "gemini workers" "wave kit"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_stall.py

fleetworker/execution.py:checked_rebind
    issue-wave/scripts/test-fleet-worker.sh "execution revisions resolve" "execution leg (gate)" "wave kit"
    issue-wave/scripts/test-cache-misses.py

fleetworker/execution.py:execution_refresh
fleetworker/execution.py:refresh_host
fleetworker/execution.py:with_resolution
    issue-wave/scripts/test-fleet-worker.sh "execution run and conclude --from-run" "execution conclude --from-bg-run" "execution tip-run" "execution revisions resolve" "execution assign" "execution conclude --standing-handback" "execution leg" refresh "execution slot" "wave kit" "launch /" halt board "gemini workers" "execution windows-witness"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_queue.py

fleetworker/revision.py fleetworker/cotenants.py
    issue-wave/scripts/test-fleet-worker.sh execution refresh "wave kit" halt board "prs (" "launch /" "gemini workers" "section leftover check"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_cotenants.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_holders.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py

fleetworker/lease.py
    issue-wave/scripts/test-fleet-worker.sh "coordinator lease" halt "base gate" "the real checkout" "launch /" board execution unstick "wave kit" usage "codex workers" "gemini workers" "preflight (tmux" "failure verdicts" "section watchdog"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_deliver.py
    lib/ludics/tests/test_fleetworker_gate.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_peerplan_runs.py

fleetworker/preflight.py
    issue-wave/scripts/test-fleet-worker.sh preflight refresh "the real checkout" "launch /" execution "wave kit" unstick halt board usage "base gate" "codex workers" "gemini workers" "failure verdicts" "coordinator lease"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_bash_fragments.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py

fleetworker/gate.py
    issue-wave/scripts/test-fleet-worker.sh "base gate" halt "execution run and conclude" "the real checkout" "coordinator lease" "launch /" "failure verdicts" unstick "codex workers" usage "wave kit" "gemini workers" "preflight (tmux" "execution assign" "execution tip-run" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_gate.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py
    issue-wave/scripts/test-cache-misses.py
    issue-wave/scripts/test-fleet-worker.sh "the real checkout" "base gate" "coordinator lease" halt "launch /" "failure verdicts" unstick "codex workers" "log --last-result" "wave kit" usage board "gemini workers" "preflight (tmux" "execution assign" "execution conclude --standing-handback" "execution slot"
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_stream.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py:cmd_launch
    issue-wave/scripts/test-fleet-worker.sh "the real checkout" "base gate" "coordinator lease" "launch /" "failure verdicts" unstick "codex workers" halt usage "wave kit" "gemini workers" "preflight (tmux" "execution assign" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py:cmd_attach
fleetworker/workers.py:cmd_close
    issue-wave/scripts/test-fleet-worker.sh "base gate" "launch /" "failure verdicts" unstick "codex workers" halt "wave kit" usage "gemini workers" "preflight (tmux" "execution assign" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py:cmd_status fleetworker/workers.py:STATUS_FLAGS
    issue-wave/scripts/test-fleet-worker.sh "launch /" "failure verdicts" unstick "codex workers" usage "wave kit" "execution slot" board "gemini workers" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py:cmd_log
    issue-wave/scripts/test-fleet-worker.sh "launch /" "codex workers" "log --last-result" "wave kit" "gemini workers"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py:cmd_unstick fleetworker/workers.py:open_executions fleetworker/workers.py:REGISTRY_WAIT
    issue-wave/scripts/test-fleet-worker.sh "failure verdicts" unstick "codex workers" "gemini workers" usage "wave kit" "launch /" "preflight (tmux" "execution assign"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_wave_review.py

fleetworker/workers.py:cmd_ls
    issue-wave/scripts/test-fleet-worker.sh "launch /" "failure verdicts"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/workers.py:STAMP_ERE fleetworker/stream.py
    issue-wave/scripts/test-fleet-worker.sh usage
    lib/ludics/tests/test_fleetworker_stream.py
    issue-wave/scripts/test-cache-misses.py

fleetworker/suitecalls.py
    issue-wave/scripts/test-fleet-worker.sh "section call listing" "section leftover check"
    lib/ludics/tests/test_fleetworker_suitecalls.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_owed.py

fleetworker/supervision.py
    issue-wave/scripts/test-fleet-worker.sh load "prs (" sibling-scan "wave kit" "section watchdog" "section leftover check"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_fleetworker_holders.py

fleetworker/lastpushed.py
    issue-wave/scripts/test-fleet-worker.sh last-pushed
    lib/ludics/tests/test_fleetworker_lastpushed.py

fleetworker/siblingscan.py
    issue-wave/scripts/test-fleet-worker.sh sibling-scan
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_siblingscan.py
    lib/ludics/tests/test_tests_package.py

fleetworker/board.py fleetworker/boardstore.py fleetworker/takeover.py
    issue-wave/scripts/test-fleet-worker.sh board "execution assign" "wave kit" unstick halt "launch /" "codex workers" "gemini workers" "preflight (tmux" "failure verdicts" "coordinator lease" "execution leg (pins" "execution leg (windows" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_schedule.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_fleetworker_wavetimes.py

fleetworker/schedule.py
    issue-wave/scripts/test-fleet-worker.sh board
    lib/ludics/tests/test_fleetworker_schedule.py

fleetworker/wavetimes.py
    issue-wave/scripts/test-fleet-worker.sh board "execution conclude --standing-handback"
    lib/ludics/tests/test_fleetworker_wavetimes.py

fleetworker/tally.py
    issue-wave/scripts/test-fleet-worker.sh board unstick "execution assign" "wave kit" "launch /" "codex workers" "gemini workers" "preflight (tmux" "failure verdicts"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_drive.py

fleetworker/status.py
    issue-wave/scripts/test-fleet-worker.sh board usage halt "coordinator lease" "execution slot (sleep guard" "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py

fleetworker/closeout.py
    issue-wave/scripts/test-fleet-worker.sh "execution conclude --standing-handback" board "wave kit"
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_wave_review.py

fleetworker/stalltree.py
    issue-wave/scripts/test-fleet-worker.sh "failure verdicts" "execution slot" "wave kit"
    lib/ludics/tests/test_fleetworker_stalltree.py
    lib/ludics/tests/test_fleetworker_wave_stall.py

fleetworker/leg.py
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" tip-run "wave kit" board "execution assign" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_execution.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_prreview_runevidence.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/slot.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" tip-run preflight board "prs (" "launch /" "gemini workers" "execution assign" "the real checkout" "execution conclude --from-bg-run" "execution run and conclude --from-run" "execution conclude --standing-handback"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_holders.py
    lib/ludics/tests/test_fleetworker_holdrecord.py
    lib/ludics/tests/test_fleetworker_idleleg.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_registry.py
    lib/ludics/tests/test_fleetworker_runtimes.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_status.py
    lib/ludics/tests/test_fleetworker_treestate.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_wave_stall.py
    lib/ludics/tests/test_prreview_runevidence.py

fleetworker/holders.py fleetworker/group.py fleetworker/slotrecord.py
fleetworker/graces.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" tip-run board "prs (" "gemini workers" "execution assign" "execution conclude --from-bg-run" "execution run and conclude --from-run" "execution conclude --standing-handback"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_graces.py
    lib/ludics/tests/test_fleetworker_group.py
    lib/ludics/tests/test_fleetworker_holders.py
    lib/ludics/tests/test_fleetworker_holdrecord.py
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_slot.py

fleetworker/idleleg.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" tip-run
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_idleleg.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py

fleetworker/treestate.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" tip-run "gemini workers"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_treestate.py
    lib/ludics/tests/test_prreview_runevidence.py

fleetworker/runfacts.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" "execution conclude --from-bg-run" tip-run "gemini workers"
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-watch.sh
    lib/ludics/tests/test_fleetworker_leg.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_treestate.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_runevidence.py

fleetworker/batchlog.py
    issue-wave/scripts/test-fleet-worker.sh "execution slot" "execution leg" "execution conclude --standing-handback" "wave kit" board "prs (" "gemini workers" "execution assign" "execution tip-run" "execution conclude --from-bg-run" "execution run and conclude --from-run"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_batchlog.py
    lib/ludics/tests/test_fleetworker_runtimes.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wavetimes.py

fleetworker/holdrecord.py
    issue-wave/scripts/test-fleet-worker.sh "execution run and conclude --from-run"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_holdrecord.py
    lib/ludics/tests/test_prreview_runevidence.py

fleetworker/farsideclose.py
    issue-wave/scripts/test-fleet-worker.sh "execution leg" "wave kit" "execution conclude --standing-handback"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_fleetworker_takeover.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_fleetworker_workers.py

fleetworker/tiprun.py
    issue-wave/scripts/test-fleet-worker.sh "launch /" tip-run "wave kit" halt
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_wave_loop.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_farargs.py

fleetworker/loopcredit.py
    issue-wave/scripts/test-fleet-worker.sh "launch /" tip-run
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

fleetworker/outputs.py
    issue-wave/scripts/test-fleet-worker.sh "launch /" "execution assign" "wave kit" unstick halt usage "base gate" "codex workers" "gemini workers" "preflight (tmux" "failure verdicts" "coordinator lease" "execution leg (pins" "execution conclude --standing-handback"
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_outputs.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py

fleetworker/inputs.py
    issue-wave/scripts/test-fleet-worker.sh "execution assign" "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py

fleetworker/assign.py fleetworker/placement.py
    issue-wave/scripts/test-fleet-worker.sh "execution assign" board "execution windows-witness" "execution leg" "wave kit"
    issue-wave/scripts/test-fleet-execution.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_runtimes.py
    lib/ludics/tests/test_fleetworker_transport.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_fleetworker_wave_stall.py

fleetworker/mergecheck.py
    issue-wave/scripts/test-fleet-worker.sh "execution assign"
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_wave_queue.py

fleetworker/runtimes.py
    issue-wave/scripts/test-fleet-worker.sh "execution assign" board "execution windows-witness" "execution leg"
    issue-wave/scripts/test-fleet-execution.py
    lib/ludics/tests/test_fleetworker_assign.py
    lib/ludics/tests/test_fleetworker_runtimes.py
    lib/ludics/tests/test_fleetworker_wave_queue.py

fleetworker/winwitness.py
    issue-wave/scripts/test-fleet-worker.sh "execution windows-witness"
    lib/ludics/tests/test_fleetworker_winwitness.py

fleetworker/winwitness_staging.py
    issue-wave/scripts/test-fleet-worker.sh "execution windows-witness"
    lib/ludics/tests/test_fleetworker_winwitness.py
    lib/ludics/tests/test_fleetworker_winwitness_staging.py

fleetworker/wave.py
    issue-wave/scripts/test-fleet-execution.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit" "execution assign" "execution tip-run" "execution leg (pins"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_*.py
    lib/ludics/tests/test_fleetworker_deliver.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_tiprun.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py

fleetworker/briefparts.py fleetworker/wavebrief.py fleetworker/waveloop.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit" "execution assign" "execution tip-run"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_*.py
    lib/ludics/tests/test_fleetworker_deliver.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_checkprompts.py
    lib/ludics/tests/test_fleetworker_loopstatement.py

fleetworker/waveprep.py fleetworker/wavelaunch.py fleetworker/waveunprep.py fleetworker/wavedrive.py fleetworker/wavedeliver.py fleetworker/wavedecide.py fleetworker/wavedefaults.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_*.py
    lib/ludics/tests/test_fleetworker_deliver.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_waveab.py

fleetworker/wavereview.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit" "prs ("
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_*.py
    lib/ludics/tests/test_fleetworker_deliver.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_fleetworker_board.py
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py

fleetworker/loopstatement.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit" "execution tip-run"
    lib/ludics/tests/test_fleetworker_loopstatement.py
    lib/ludics/tests/test_fleetworker_wave_heartbeat.py
    lib/ludics/tests/test_fleetworker_wave_loop.py

fleetworker/waveab.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py

fleetworker/waveabjudge.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

fleetworker/waveabpairs.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_waveabpairs.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_fleetworker_waveabjudge.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py

fleetworker/wavecritiques.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

peerplan/__main__.py peerplan/plan.py peerplan/transcript.py
    issue-wave/scripts/test-fleet-worker.sh preflight "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_peerplan_runs.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wavecritiques.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

postmergecleanup/shellquote.py
    issue-wave/scripts/test-fleet-worker.sh "execution conclude --standing-handback" board "wave kit"
    ship-pr/scripts/test-post-merge-cleanup.sh
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_fleetworker_closeout.py
    lib/ludics/tests/test_fleetworker_wave_review.py

postmergecleanup/operations.py
    issue-wave/scripts/test-fleet-worker.sh "execution leg" "wave kit" "execution conclude --standing-handback"
    ship-pr/scripts/test-post-merge-cleanup.sh
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_farsideclose.py
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

postmergecleanup/cleanup.py
    ship-pr/scripts/test-post-merge-cleanup.sh
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py

postmergecleanup/__main__.py postmergecleanup/options.py
postmergecleanup/system.py postmergecleanup/transaction.py
    ship-pr/scripts/test-post-merge-cleanup.sh
    lib/ludics/tests/test_postmergecleanup.py
    lib/ludics/tests/test_checkprompts_cli.py
    lib/ludics/tests/test_checkprompts_cli_checks.py
    lib/ludics/tests/test_bash5.py
    lib/ludics/tests/test_owed.py
    lib/ludics/tests/test_suitetrace.py

prreview/__main__.py
    ship-pr/scripts/test-pr-review-*.sh
    scripts/test-py.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_localreview.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_scan.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

prreview/core.py
    ship-pr/scripts/test-pr-review-*.sh
    issue-wave/scripts/test-fleet-worker.sh load "prs (" sibling-scan "wave kit" "section watchdog" "section leftover check"
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_agecheck.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetcutreport.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_waveabpairs.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_prreview_advisoryreds.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_core.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_images.py
    lib/ludics/tests/test_prreview_jobsteps.py
    lib/ludics/tests/test_prreview_measurement.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergelease.py
    lib/ludics/tests/test_prreview_pushlog.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_rerun.py
    lib/ludics/tests/test_prreview_stategrid.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

prreview/jqsem.py
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-*.sh
    issue-wave/scripts/test-fleet-worker.sh load "prs (" sibling-scan "wave kit" "section watchdog" "section leftover check"
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_workers.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_stategrid.py
    lib/ludics/tests/test_prreview_watch.py

prreview/knobs.py
    ship-pr/scripts/test-pr-review-*.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-fleet-worker.sh usage "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

prreview/clock.py
    ship-pr/scripts/test-pr-review-*.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_pushlog.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_rerun.py
    lib/ludics/tests/test_prreview_stategrid.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

prreview/shtext.py
    ship-pr/scripts/test-pr-review-*.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_agecheck.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_readers.py

prreview/knobs.py:merge_slot_wait prreview/knobs.py:positive_seconds prreview/knobs.py:SLOT_WAIT_MAX
prreview/knobs.py:never_started prreview/knobs.py:absent_grace prreview/knobs.py:advisory_from_env
prreview/knobs.py:build_advisory prreview/knobs.py:checks_timing prreview/knobs.py:Timing
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_runners.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

prreview/knobs.py:stale_base
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py

prreview/knobs.py:pickup prreview/knobs.py:PICKUP prreview/knobs.py:review_clocks
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_mergeline.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py

prreview/knobs.py:threads_page_cap
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_writers.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    issue-wave/scripts/test-fleet-worker.sh usage "wave kit"
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_mergebuild.py

prreview/base.py
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-api-contract.sh
    ship-pr/scripts/test-pr-review-budget.sh
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_rerun.py

prreview/budget.py
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-retry.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    ship-pr/scripts/test-pr-review-status.sh
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_buildhistory.py
    lib/ludics/tests/test_prreview_core.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergelease.py
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_rerun.py

prreview/body.py
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_writers.py

prreview/space.py
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_writers.py

prreview/scan.py
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_scan.py
    lib/ludics/tests/test_prreview_body.py

prreview/comment.py
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-budget.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_wave_decide.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_peerplan.py
    lib/ludics/tests/test_prreview_evidence.py
    lib/ludics/tests/test_prreview_writers.py

prreview/reply.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-status.sh
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave_decide.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_prreview_writers.py

prreview/resolve.py
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_writers.py

prreview/retry.py prreview/runwatch.py
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_supervision.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_writers.py

prreview/rounds.py
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_readers.py

prreview/poll.py
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_stategrid.py
    lib/ludics/tests/test_prreview_watch.py

prreview/threads.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-fleet-worker.sh usage "wave kit"
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_writers.py

prreview/feeds.py prreview/state.py
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-api-contract.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    lib/ludics/tests/test_fleetworker_waveab.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_stategrid.py
    lib/ludics/tests/test_prreview_watch.py

prreview/pushlog.py
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_pushlog.py
    lib/ludics/tests/test_prreview_readers.py
    lib/ludics/tests/test_prreview_gate.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py

prreview/branchtip.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_readers.py

prreview/status.py
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    ship-pr/scripts/test-pr-review-watch.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_readers.py

prreview/watch.py
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_watch.py

prreview/drift.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-budget.sh
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_checkprompts.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_watch.py

prreview/checks.py prreview/jobsteps.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_budget.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_jobsteps.py
    lib/ludics/tests/test_prreview_runners.py

prreview/runners.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    ship-pr/scripts/test-pr-review-base-pushless.sh
    ship-pr/scripts/test-pr-review-base-red.sh
    ship-pr/scripts/test-pr-review-base-settle.sh
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_rerun.py
    lib/ludics/tests/test_prreview_runners.py

prreview/checkpoint.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-rounds.sh
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_wave.py
    lib/ludics/tests/test_fleetworker_wave_*.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_evidence.py

prreview/evidence.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    lib/ludics/tests/test_prreview_evidence.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    issue-wave/scripts/test-cache-misses.py

prreview/merge.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_runners.py

prreview/closekw.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-reply.sh
    ship-pr/scripts/test-pr-review-retry.sh
    lib/ludics/tests/test_prreview_scan.py
    lib/ludics/tests/test_prreview_body.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    lib/ludics/tests/test_fleetworker_wave_launch.py
    lib/ludics/tests/test_fleetworker_wave_prep.py
    lib/ludics/tests/test_fleetworker_wave_unprep.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_gate.py

prreview/gate.py prreview/ere.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    issue-wave/scripts/test-fleet-worker.sh "prs ("
    scripts/test-python-shards.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_parity.py
    lib/ludics/tests/test_prreview_rerun.py
    lib/ludics/tests/test_prreview_runners.py

prreview/checkruns.py
    ship-pr/scripts/test-pr-review-api-contract.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    issue-wave/scripts/test-fleet-worker.sh usage "prs ("
    issue-wave/scripts/test-cache-misses.py
    scripts/test-python-shards.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_watch.py

prreview/images.py
    ship-pr/scripts/test-pr-review-api-contract.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-lib.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    issue-wave/scripts/test-fleet-worker.sh "prs ("
    scripts/test-python-shards.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_images.py

prreview/workflows.py prreview/workflow_yaml.py
    ship-pr/scripts/test-pr-review-base-*.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    ship-pr/scripts/test-pr-review-watch.sh
    lib/ludics/tests/test_fleetworker_wave_queue.py
    lib/ludics/tests/test_prreview_base.py
    lib/ludics/tests/test_prreview_gate.py
    lib/ludics/tests/test_prreview_runners.py

prreview/mergebuild.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    issue-wave/scripts/test-fleet-worker.sh "prs ("
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_fleetworker_slot.py
    lib/ludics/tests/test_prreview_buildhistory.py
    lib/ludics/tests/test_prreview_commentonly.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    scripts/test-python-shards.py
    lib/ludics/tests/test_checkprompts.py
    lib/ludics/tests/test_fleetworker_holders.py
    lib/ludics/tests/test_prreview_assignedrun.py
    lib/ludics/tests/test_prreview_localreview.py
    lib/ludics/tests/test_prreview_merge.py

prreview/buildhistory.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-retry.sh
    ship-pr/scripts/test-pr-review-status.sh
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_buildhistory.py
    lib/ludics/tests/test_prreview_commentonly.py
    lib/ludics/tests/test_prreview_watch.py
    lib/ludics/tests/test_prreview_mergeline.py

prreview/commentonly.py prreview/mergedry.py prreview/mergeref.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-watch.sh
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_buildhistory.py
    lib/ludics/tests/test_prreview_commentonly.py
    lib/ludics/tests/test_prreview_watch.py

prreview/runevidence.py
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-watch.sh
    ship-pr/scripts/test-pr-review-checks-absent.sh
    lib/ludics/tests/test_prreview_runevidence.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_mergeline.py

prreview/scratchspace.py
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_scratchspace.py

prreview/mergelease.py fleetworker/mergelease.py
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_mergelease.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergebuild.py

prreview/assignedrun.py
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_assignedrun.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py

prreview/measurement.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    issue-wave/scripts/test-fleet-worker.sh "execution assign" "wave kit"
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    ship-pr/scripts/test-pr-review-budget.sh
    lib/ludics/tests/test_prreview_measurement.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_assign.py

prreview/leasepreflight.py
    lib/ludics/tests/test_prreview_mergelease.py

prreview/fleetpath.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    issue-wave/scripts/test-fleet-worker.sh "execution assign" "prs (" "wave kit"
    ship-pr/scripts/test-pr-review-merge.sh
    ship-pr/scripts/test-pr-review-watch.sh
    lib/ludics/tests/test_prreview_measurement.py
    lib/ludics/tests/test_prreview_merge.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergebuild.py
    lib/ludics/tests/test_prreview_mergedry.py
    lib/ludics/tests/test_prreview_mergelease.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    issue-wave/scripts/test-cache-misses.py

prreview/localreview.py
    lib/ludics/tests/test_prreview_localreview.py

prreview/rerun.py
    ship-pr/scripts/test-pr-review-checks-absent.sh
    ship-pr/scripts/test-pr-review-base-drift.sh
    lib/ludics/tests/test_prreview_rerun.py
    lib/ludics/tests/test_prreview_mergeholds.py
    lib/ludics/tests/test_prreview_mergeline.py
    ship-pr/scripts/test-pr-review-budget.sh
    ship-pr/scripts/test-pr-review-merge.sh
    issue-wave/scripts/test-fleet-worker.sh usage
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_prreview_advisoryreds.py
    lib/ludics/tests/test_prreview_mergebuild.py

prreview/advisoryreds.py
    issue-wave/scripts/test-fleet-worker.sh "wave kit"
    ship-pr/scripts/test-pr-review-merge.sh
    lib/ludics/tests/test_prreview_advisoryreds.py
    lib/ludics/tests/test_prreview_mergeline.py
    issue-wave/scripts/test-cache-misses.py
    lib/ludics/tests/test_fleetworker_wave_drive.py
    lib/ludics/tests/test_fleetworker_wave_review.py
    lib/ludics/tests/test_prreview_mergebuild.py
```

Agent notes (#1826). A guard is independent of the main build. Keep it ahead of slot selection,
build history and merge-ref substitution. A guard-only verdict and a skip on a PR touching guard inputs bind the same parents as a build.
On refresh either trigger can become true while the other step runs. The dry-run fixture uses
the repository config and the real prompt checker on two individually green edits.

Agent notes (#1241, #1269): `Merge.merge_call` carries `BuildVerdict` and checks both live refs in
one GraphQL response just before sending the merge. A moved base gets `refresh_build`, including
a fresh plan and the configured `recheck` or `command`. The extra refresh is reserved for a
fast-forward delta with paths disjoint from the PR. A red on either refreshed candidate needs its own
override. A move before a gateway resend asks for a fresh invocation, and a concurrent landing
is confirmed over REST. The merge harness changes a bare remote during the build and verifies the
actual candidate parents. Its C implementation and header compile in separate candidates, and
the refreshed build refuses their combined tree when the compiler reports conflicting types.
The same harness proves the exhausted and overlapping deltas never reach a write. With
`lease fleet` and `trigger always`, it also witnesses an expired holder replaced between the initial
build and the refresh. The lease units cover concurrent acquisition and the old token's inability
to renew or release the successor's lease. The four new gate and lease cases fail at the launch
base `e841b7cd9`: it stops after the first refresh and rejects `lease fleet`. The overlap check
uses the build's scratch repository so a local replacement ref cannot hide a shared path.

Agent notes (#1921): `.github/ship-pr-merge-turns` is a file of its own because a `merge --wait` reads the
merge-build config hours after its Python started, and an older reader refuses any new line there. A
turn takes the lease before the drift read, so a merge with no build holds it too and
`pre_merge_reads` verifies it on both paths. A turn makes one attempt at a slot, with waits `--wait` does not
lengthen, because #875 records a lease held 4,764 s behind a measurement. An earlier form queued the build
again with what was left of its waits, and two reviews found waits charged wrongly: the slot's exit
says neither which wait ran out nor for how long. A turn the anchor does not
answer for 120 s refuses. It never goes on unleased, because a box cut off from the anchor cannot
tell a dead holder from one still renewing.

Agent notes (#1315): `pr-review.sh lease-preflight` checks each box's served reader with a fixed
`lease fleet` fixture. The box's own fleet config and transport resolve the anchor, and the
probe compares the anchor name, host, device and inode. It does not inspect live lease records
or establish that in-flight merges are drained. The lease context logs successful acquire and
acknowledged release, including when leaving the context after a refusal.

Agent notes (#1346): `pr-review.sh lease-preflight` also takes a bounded `LC_ALL=C ps -Aww -o pid=,stat=,args=`
snapshot on each reachable box (bounded by `FLEET_CROSS_TIMEOUT`, default 20s) and matches visible
non-zombie argvs against a closed allowlist of `pr-review.sh`, `scripts/py`, and `python`/`Python`
`-m ludics.prreview` `merge` forms. Any recognizable in-flight merge or unreadable process listing
refuses rollout while acquiring nothing, and every run prints the snapshot's point-in-time limit.

Agent notes (#1257): `Merge.merge_call` classifies failed merge answers by whole first stderr
line. The allowlist binds CLI preflight refusals to the target PR and GraphQL refusals to the
`mergePullRequest` path. Unrecognised answers require REST confirmation before another write.
The merge harness pins every row and a near miss of it. The near misses fail at launch base
`33c755a3`, where the refusal words and HTTP status fragments decide the outcome by substring.

Agent notes (wave-20261119-ludics, t1242; refs #1242): `Merge.checkpoint_gate` reads the PR's
issue comments before every attempt in `merge_call`, ahead of the merge build's last ref check,
for the gated head, and once before the merge turn and build where the repository has a
merge-build config (#2246, `holds_preflight`); `prreview/checkpoint.py`
owns the posted form (heading, footer suffix, verdict grammar) and `wave review` imports it, so a
change to what the checkpoint posts changes what `merge` reads in the same file. Every merge
fixture answers `issues/7/comments?per_page=100` (an empty list is "no checkpoint"); a fixture
that does not is a bail or exit 3, never a pass. A heading names only a sha8, so a fixture whose
head is not hex can never clear a hold.

Agent notes (wave-20261224-ludics, t1966; refs #1966): `prreview/evidence.py` holds the evidence
lines' grammar and the hold, and reads nothing. `Merge.pre_merge_reads` hands `checkpoint_gate` and
`evidence_gate` ONE read of the comments an attempt, and `wave review`'s confirm reads them itself.
`holds_preflight` judges the open threads and the same two gates once before the merge turn and build
(#2271), where a read that fails decides nothing: a fixture whose hold must appear after the build has
to answer the first read without it. An
answer releases a run only when it follows that run's first `finding`, so a fixture that posts the
answer first still holds. A project's list is the `evidence` lines of its `ship-pr-merge-build`.

Agent notes (#2293): `fleet_holds_preflight` looks at the measurement and assigned-run holds before a
build the drift selects, once the merge has its turn. It costs one registry read, and GitHub reads only
when a record is a candidate, also where `merge_build` then leaves that build out (comments only, a
candidate that passed, the merge ref's jobs). An in-process fixture that reaches a build has to substitute it or
`measurement.read_records`: on a fleet box it otherwise reads the live registry.

Agent notes (wave-20261129-ludics, t1412; refs #1412): measurement-accepted tasks (`--acceptance
measurement` in `wave prep` / `queue.json`, persisted on the prep manifest and board row and
refused without a configured reviewer) co-opt the `#1242` checkpoint with `### Review checkpoint
(<kind>, measurement): head <sha40>` under the existing `review checkpoint` footer (keeping
un-upgraded merge readers failing closed and avoiding reviewer-label collisions). Both
`merge` and `wavedrive` share `checkpoint.hold_of(posts, head, require_measurement=...)`: a
non-blocking measurement `at-open` clears only its exact 40-hex head, any head advance or blocking
verdict requires a measurement `confirm` clearing the exact merged head (with `wave review --kind
confirm` invoking the peer reviewer and binding replay/repost to `(task, pr, kind, sha, acceptance)`),
and `wavedrive` flags zero-checkpoint or stale merges at hand-back.

Agent notes (wave-20261117-ludics, t1188; refs #1188): merge-build artifacts live beside the JSONL
receipts in ship-pr state, independent of wave state. One directory per PR/head retains build and
base log/status files on pass and refusal; retries overwrite, old heads need manual removal.
Receipts name log_dir, failed and unstarted rows stay out of timing advice, and copy failures
refuse. The diagnostic scanner's allowlist is in mergebuild.py's header; every matching line is
shown without a count cap, and the complete log is retained. Targeted unit negative controls cover
middle diagnostics and cleanup survival. Review regression tests distinguish unstarted receipts,
scan overrun diagnostics once, handle unreadable logs, and enforce replacement decoding; all fail
against pre-fix `e23e7b0a`.

Agent notes (wave-20261220-ludics, t1833, #1833). An OCANNL merge on minix-amd-linux
[peaked at 4.85 GiB](https://github.com/lukstafi/ludics/issues/1833#issuecomment-7885089218)
including command temporaries. Merge checkouts now use the box's `merge-builds` state directory
unless `TMPDIR` is set and nonempty. `watch` sweeps dead owners' build directories there on
every invocation, independently of the interval for log staging and of the usual temporary sweep.

Agent notes (wave-20261125-ludics, t1341; refs #1341): On POSIX `watch` sweeps reserved staging
across the box after the daily interval. The walk and deletion use directory descriptors and
recheck age under the existing command lock. The seven-day bound uses mtime on the command
directory too, since retirement renames an old pair. The killed-writer fixture fails on the base
because its abandoned stage survives. It also checks the lock, fresh command directories,
staging directories and files, the daily interval, and preservation of published and legacy evidence.

Agent notes (wave-20261119-ludics, t1233; refs #1233): `merge-build --plan-only` uses the dry
run's local revisions and the same plan reader as `merge`. It stops before the build slot probe.
Unadmitted exits 1 and no verdict exits 3. The shell cases for an unrecorded run, an admitted
record, an absent plan line and a malformed verdict all fail on the launch base `10c992e3`.

Agent notes (wave-20261120-ludics, t1260; refs #1260): the plan checks the supervisor's deadline
before reading the status for its verdict. The fixture forces that deadline after the wrapper
writes status 0 or 9. Status 9 is misreported as the plan's exit on launch base `e841b7cd`.
A plan that exits 124 within the bound reports its own status. Both cases go on to the build.

Agent notes (wave-20261123-ludics, t1291; refs #1291). Merge builds reserve outer exit 124 for
the supervisor or slot deadline. The inner wrapper keeps an in-time exit 124 in the status
file and returns 1. A deadline on a started command yields exit 4 and an `overran` JSONL
receipt even if the retained status contains 0. When the status is present, its timestamp
still marks the end of the command's duration. On launch base `7cea8c06`, both candidate fixtures
report a pass and the base-alone fixture reports a successful comparison build. All three receipts
say `passed` for the timed-out attempt on that base.

Agent notes (wave-20261123-ludics, t1293; refs #1293). A candidate retains one published pair per
command under `<base>/<build|base|plan>/<attempt>/` after each completed publication. The JSONL
`log_dir` names the attempt. A replaced path goes away without ever naming the replacement's
files. Legacy receipts have no attempt identity. The interrupted-copy fixture on launch base
`522d89ef` reads the second attempt's log through the first attempt's receipt after the second
status copy fails. The fixture checks that the first pair survives on the branch.
The retirement fixture checks that a published pair has a receipt even if removing the retired
copy fails, and that the next successful retry clears the leftover.

Agent notes (wave-20261123-ludics, t1314; refs #1314). `refresh_build` keeps the original
`BuildConfig` on every `BuildVerdict` and selects `recheck` inside `_build_in_scratch` only when
the prior verdict has no overridden shared failure (`verdict.shared_failure is None`) and any
configured `plan` emits a valid verdict (`nothing-owed` or `admitted`). On plan no-verdict (error,
timeout, missing/multiple/malformed verdict line, or unstarted/wrapper failure) or after an
`--override` over a shared merge-build failure, the refresh falls back to the full `command`.
On launch base `27d1d7e4`, all three new fallback fixtures in `test-pr-review-merge.sh` and the
`Refresh` unit cases in `test_prreview_mergebuild.py` fail.

Agent notes (wave-20261215-ludics, t1723; refs #1723). A merge's own build names its candidate in
the JSONL receipt (head, base tree, merge bases, merged tree), and a merge re-armed on the same
candidate takes that pass instead of a slot. `buildhistory.py`'s header states the key. On launch
base `90c84256`, the re-armed fixture runs the command twice, and a 504 on a PR that merged exits 3.

Agent notes (wave-20261220-ludics, t1830, #1830). After a gate blocks a retry or resend,
`check_landing_after_refusal` passes the REST answer straight to `confirm` for a landing.
An open PR keeps the gate's refusal and exit even when `--require-green` has to disable
auto-merge; a disable that fails is exit 3, its message putting the disable before the refusal
(#1925). The merge fixture counts both REST projections so a second read fails the test.

Agent notes (wave-20261215-ludics, t1726; refs #1726). The run object does not say which merge commit
a `pull_request` run tested: its `head_sha` is the PR's head, and a re-run replays the old merge. The
job's checkout log does, so `mergeref.py` reads it there (its header is the boundary), and
`mergebuild.py` compares that commit with its own `Candidate`. An equal tree is not enough: on
lukstafi/ocannl-staging#2644 the trees were equal and the jobs covering the build were `skipped`.

Agent notes (wave-20261125-ludics, t1359; refs #1359). The merge-build comparison keeps exit
statuses and unfamiliar lines literal. A harness FAIL contributes its invocation and check
label, counted so repeated invocations cannot hide a new failure. The header in `mergebuild.py`
lists the passing lines, reporter detail and fleet metadata that can vary.
On launch base `679b862a`, all three new shell cases fail their expected comparison outcomes,
and the unit fixture admits failed labels swapped across harness invocations.

Agent notes (wave-20261127-ludics, t1382; refs #1382). A shared failure needs evidence on both
sides: each log holds a nonblank line, else the comparison refuses naming the silent build. A
recognised FAIL is not required, because the literal path is how a non-harness command's red is
gone over (#860). On launch base `0a9025ac`, the silent-build unit and shell cases merge.

Agent notes (wave-20261205-ludics, t1436; refs #1436). Both comparisons mask the wall-clock
figure of three whole-line forms: run-python-tests.py's `--- <secs>s: <module>`, unittest's
`Ran <N> tests in <secs>s` and the `--all` summary's `(<secs>s)`. Counts and labels stay literal,
so a test the PR adds (its own report line, a larger tally) still refuses an override. On launch
base `3aee092d`, the shared unittest-failure case is refused, naming the three timing lines.

Agent notes (wave-20261206-ludics, t1536; refs #1536). `scripts/run-python-tests.py` delimits
each unittest run under a token and ends it with its failing tests (kind, exception class, test
id, noted as unittest reports each), and the base-alone comparison reads a closed run as those
tests alone, so a PR that adds, renames or moves a test, or adds a test module, goes over the same
failing test. Only `--all`'s runs are read: it names each shard's run by token in its header
and failure line (each written after a newline), which are keyed by that run wherever they
stand: the module count is masked, and a failed shard compares as its own failing tests, each
needing a witness in the base's same shard. A `--modules` or `--shard` run, with no exit
record, compares literally, as do a log with no run and a run that does not close; the failure
message is not read. On launch base `9c7e269a` (with the new runner), the added-test and added-module cases are
refused and a merge log of passing runs alone is gone over. The checkpoint's heads were shown
wrong on old-format logs: `79fbceb8` went over a shard failing before or after a passing run and
a legacy header pair; `e14aa935` went over a shard that reported none after shutdown output, and
refused a startup banner and a PR fixing one of two shared failures; `0c0eb21e` went over a
`--shard` run that passed before its process exited 1, and a record joined text written with no
newline before it; `a4b68d13` went over a `--shard` run that exited during discovery and
`&&`-chained shards whose first exited 1 at shutdown: a merge log holding a run marker outside a
closed `--all` run is now refused.

## Checking

Placement recovery (#1133, #1160): `wave launch` reads a caller-named JSON result file,
checks its worker/host identity against prep, and records the exact worktree beside reserved legs.
`launch --result-file <local path>` isolates the remote JSON stdout from human stderr across ssh,
including the standing reservation's preparation path. Missing/invalid results are UNKNOWN;
legacy LAUNCHED-only output is never guessed from. Startup evidence is not a readiness claim.
Whitespace paths survive JSON intact but still produce reconciliation notes because cleanup
words cannot represent them. The two selected structured-result regressions fail on e859b357
(five assertion failures); all 21 MixedWave cases pass with the change. The remote serializer is
also exercised under `/bin/bash` with spaces, tabs, LF, U+2028 and literal cwd/stream delimiters.
Evidence logs: `wave-20261115-ludics/scratch/t1160/runs/negative.log` and `target2.log` under the
coordinator's issue-wave state directory.
Checkpoint coverage also drives `cmd_launch` directly: malformed/relative preparation JSON
never dispatches, and a result-file write failure after startup stays UNKNOWN without concluding
the standing reservation. All six StandingLaunch tests pass; changing exit 4 to exit 0 makes the
two new cases fail (six assertions), in `review-target.log` and `review-negative.log` beside those
logs. Sharing the two small absolute-path predicates is deferred as a maintenance checklist item;
preparation reads a path while wave launch additionally checks result identity.

`execution assign` calls the board store's internal `placement`
operation under the lease lock, including for matching `ASSIGN ALREADY` records: a union keeps
one copy of each host/checkout across partial writes and retries. It matches the base's worker
to an existing row and creates neither rows nor boards. `exec_hosts` stays comma-separated, for
Flotilla alone: `status --json` and `board takeover` derive the hosts instead
(takeover.py's THE EXECUTION HOSTS), and `board show` prints the field as stored. The
far-side worktrees are the row's structured `placements` since ludics#1558 (boardstore's THE PLACEMENTS).
Unit cases in the wave, assign and board suites pin those paths and the recovery boundary.
The new launch/assignment regressions fail on c0f3b07f (four selected tests, ten subtest failures)
and pass with the fix; the mapped macOS sections passed 686 assertions. Whitespace paths were then
refused as unsafe cleanup words; since ludics#1558 a placement is a structured pair that keeps any
path whole, and every ordinary write (prep, launch, assign) is a union, so none erases another's.
A missing board-writer identity becomes an assignment NOTE rather than aborting the
remaining requests. Board mutations share one lease-protocol helper.

Agent notes (wave-20261120-ludics, t1259). The driver asks its gated fleet verbs for
`--lease-status` and stops on exit 6. Nested fleet writes carry the argument. A completed
review reports its status through bg-run. After startup, wave launch records the worker
locally even if a standing leg or board row loses the lease. If the final board log loses the
lease during driver-requested wave unprep, the fenced manifest stays in place. The next
coordinator can rerun unprep to finish the log and rename the manifest. On restart, an interrupted review
replays its own round. On base `e841b7cd`, all 14 selected tests failed (29 assertions),
including diagnostic false positives and each gated verb. All 14 passed on the branch.
The restart case also failed before the recovery change (`1d4335f7`). Logs are under
`wave-20261120-ludics/scratch/t1259/runs/` (`negative-final.log`, `restart-negative.log` and `recovery.log`).

Agent notes (wave-20261119-ludics, t1239): once `Popen` succeeds, an assign step's output I/O
failure returns exit 4 and reports `ASSIGN UNKNOWN` with reconciliation guidance. Exit 4
still reaches driver attention if the diagnostic stream is unusable. Payload staging still
reports `nothing asked` with exit 1, and the executable-start failure keeps its diagnostic.
The new regression fails on base `10c992e3` for stderr relay, stdout seek and read, and a
persistent stderr failure. The batch log is `wave-20261119-ludics/scratch/t1239/runs/negative.log`.
A subprocess case also pins exit 4 through Python shutdown with a broken buffered stderr pipe.
It observed exit 120 on the initial fix in the same directory's `shutdown-negative.log`.

Agent notes (wave-20261120-ludics, t1261): after dispatch, an interrupted assignment report
returns exit 4 and records it in `--status`. A known lease loss retains exit 6 and its source.
The assignment message and unstick may be incomplete, so reconcile the registry and worker
before retrying. The new cases fail on `e841b7cd9` with uncaught `EIO` from the assignment,
placement, and lease diagnostics and with SIGPIPE from the assignment message. The base run
is `wave-20261120-ludics/scratch/t1261/runs/negative-reporting.log`.

Agent notes (wave-20261119-ludics, t1245): `execution assign` refuses literal `--cpu` and
`--gpu` words in `runner` before asking the registry. The refusal shows the full `command`
form with explicit slot placement. `.github/fleet-leg` defines hooks and backend pins, so the
worker supplies the runner executable. The cross-box fixture fails on base `ef3bef15`, which
prints an assignment with `-- run --cpu build ...` and moves the request to `launching`.
Evidence is in `wave-20261119-ludics/scratch/t1245/runs/negative.log`.

Python unit sharding (#1164, #1401): `scripts/run-python-tests.py` partitions sorted `lib/`
`test_*.py` module paths at the cuts in `scripts/python-test-cuts.txt` (overridable via
`PYTHON_TEST_CUTS`). CI passes job-index/job-total, so losing
one matrix row refuses against the cut count; new modules enter a range automatically.
`--all` runs every shard sequentially in its own child process so each shard gets a fresh
`LUDICS_TEST_WATCHDOG`.
`scripts/test-python-shards.py` pins the workflow's shard rows, cut count, complete
module coverage, absence of a workflow-only `PYTHON_TEST_CUTS` override, and >= 30 s headroom
at 1.4x slow-runner scale under `LUDICS_TEST_WATCHDOG`
(#1336), with room for one new module's default charge in every shard (#1632). Its module-path
boundary is stated in the checker header. Pyright runs
in one independent job; the checker is registered among preflight's guards, with triggers
for the checker, runner, cuts file, workflow and package paths.
The tmux setup is shared by fleet jobs through `.github/actions/setup-tmux`, retaining
both callers' one-minute ceilings and the fallback's 45s timeout plus 5s kill grace.


```sh
npx --yes pyright@1.1.414 --pythonplatform Linux                  # from the repo root
npx --yes pyright@1.1.414 --pythonplatform Darwin                 # (CI runs both)
scripts/py scripts/run-python-tests.py --all                      # the package's unit tests (sharded)
scripts/test-py.sh                                                # the wrapper
ship-pr/scripts/test-pr-review-<suite>.sh                         # the conformance suites
scripts/py -m unittest ludics.tests.test_checkprompts_cli         # ...and the ported ones (part 1)
scripts/py -m unittest ludics.tests.test_checkprompts_cli_checks  # ...and part 2 (links, readings, templates)
```

CI runs pyright in the `python` job and the unit tests in the `python-unit` matrix of `.github/workflows/skill-scripts.yml`,
and the shell suites where they always ran. A ported conformance suite runs where its shell suite
did as well, named as a module: `test_checkprompts_cli` and `test_checkprompts_cli_checks` in the small-guards job, whatever the diff,
and in macos-weekly.yml's repo-guards job. `scripts/fleet-peers.py` is not behind `scripts/py`
yet: its callers and its tests run it with `python3` and by path.

The execution registry (formerly `issue-wave/scripts/fleet-execution.py`) is
`lib/ludics/fleetworker/registry.py`, and it is SHIPPED: `fleet-worker.sh execution` sends its
source to the anchor box, where a Python >= 3.12 found by the far side's own probe runs it from
stdin. So it imports nothing from `ludics` (the anchor's checkout may hold another version) and its
positional argv is a contract, its JSON payload on file descriptor 3 rather than one argv word
(ludics-lite#636, `transport.shipped_python`); `issue-wave/scripts/test-fleet-execution.py` loads it with `runpy`
and patches `os.replace` between records. The wave board's store,
`lib/ludics/fleetworker/boardstore.py` (`fleet-worker.sh board`, ludics-lite#619), is the other
shipped module, under the same rules: self-contained, its argv a contract (its header). It also
keeps the fleet's schedule (`fleet-worker.sh schedule`, ludics#2055).

Agent notes (wave-20261123-ludics, t1273). Peer planning writes the model and effort from its
launch metadata through the coordinator's board lease at dispatch. The write checks the paired
row's recorded plan directory under the same lock. An allocation leaves the fields absent until
its run starts, and the run verdict determines plan availability. The initial regressions fail
on base `bdfb4623`. The plan-directory and lease-diagnostic regressions fail before the review
fixes at `c310658f`. See the task's `runs/negative-base-final.log` and
`runs/review-negative-final.log` on mac-studio.

Agent notes (wave-20261125-ludics, t1337). `peer-plan.sh start` reads the board before allocation
and shares the paired-mode and plan-directory guard with the leased write at dispatch. Invalid
targets return exit 2 and failed board reads return exit 1. Explicit planner options use the wave
profile grammar at both CLI entry points. The allocation and probe controls fail on base
`9872447d` in `runs/negative-base-final.log` on mac-studio.

Every other far side of `fleet-worker.sh` -- the bash a worker verb runs on its box, local child or
`ssh <box> bash -s` -- is still bash, the shell's heredocs byte for byte, in
`lib/ludics/fleetworker/farside.py`: a box needs no Python for a worker's record, only for the
batches it runs (`execution slot`) and, on the anchor, the registry. The one verb `fleet-worker.sh`
still answers itself is `execution slot --probe`, which must answer on a box without Python 3.12.

Agent notes (#1271): the shared `take_lock` retries a failed claim with a missing directory up
to three times per call, even at zero contention wait. A base counterexample removes the lock
after the real `mkdir` fails and before the directory check. A file blocking the parent path
checks the retry count and the unwritable diagnostic, alongside the fleet suite's permissions case.

Agent notes (#1295): `take_lock` rechecks staleness under a flock on the directory inode. The
same guard protects registration and release. The guard requires Perl and a filesystem that
supports flock on directories. It disappears with the last descriptor, including on process
death, so stale pid and ownerless recovery need no separate guard cleanup. Registration and
reclamation count a busy guard against the caller's wait budget. If registration times out
after mkdir, rmdir discards the directory only while it is empty. The coordinator lease
fixture pauses an obsolete process-start result while a successor acquires the lock. The unit
fixtures cover a fresh judgment for ownerless locks, guard contention and relative paths.

Request-kind routing (#1155): a direct `execution hold --request` reads the registry before
creating the slot directory or taking locks, and refuses correctness with the `execution slot`
remedy. Refusal preserves the caller's CPU/GPU and wait choices rather than guessing them.
An unreadable registry warns and proceeds to preserve measurement admission during anchor outages.
The warning retains a bounded cause: anchor unreachable, registry read failed (with exit status),
or registry data did not parse. It excludes raw registry output and refusal-only recovery advice.
Bare holds and unknown ids retain their prior admission behaviour. Legs already select slot for
correctness and hold for measurement. Assignment text names those forms and leaves both generated
and manually supplied leg commands wrapped once. The CLI brief removes the unusable coordinator
session id and distinguishes stopping spawned records from foreground start tasks (#1162).
Unit and shell cases cover routing; negative controls fail with the relevant fixes undone.

Agent notes (wave-20261220-ludics, t1663): `tip-run --credit` only asks a project hook
after checkout and pin checks. The integration row still has four columns. Read the
registry's `credit` or the statement's `credited` for the executed SHA and citation.
Older readers decline statements carrying the extra line and otherwise work as before.

Post-wave diagnostics (wave-20261115-ludics, p2; refs #1158 and #1155): a started GPU
`tip-run` without `--full-loop` emits one stderr NOTE naming the targeted run, `full_loop: false`,
and its exclusion from last-green candidates. This also describes `wave loop --rerun` without
asking the caller to act. Full-loop GPU runs and cc runs get no new note. The hold warning's
cause travels separately from the refusal's lines, so warning-and-proceed admission cannot replay
"no hold taken" advice. Unit negative controls against base `de57a40f` fail on the missing GPU
note and each of the three missing hold causes. Batch evidence is in this task's PR and hand-back.

Agent notes (wave-20261115-ludics, q2; refs #1155): the shared build wait names each
completed cancelled check job once per numeric run/job URL identity, before merge recovery.
It uses the already filtered fold, emits only with no judged red, and adds no API calls or
policy changes. The boundary is in `prreview/checks.py`'s header. The in-process gate regression
pins mid-wait timing, repeated reads, a second attempt, advisory exclusion, red suppression and
one-shot silence (the latter two start already cancelled; each fails with its guard removed); the two positive cases fail on launch base `66649bdd` (missing notices).
Verification logs are in this task's PR and hand-back, under scratch `q2/runs/`.

### Slot wait progress (#1156)

A correctness slot announces its first busy pass once, naming candidate slots' recorded commands
with shell quoting, and its existing held line announces admission. Foreground stderr and a
`--bg` run's combined log share that path. Window waits retain their measurement identity and
bounded progress lines. The diagnostic reads only candidate slot files through `read_holder`'s
bounded JSON reader; a recorded PID must still exist and its file must still be locked before it
is named. Free files may retain old text; it is not presented as a live holder. This is recorded
identity, not a kernel ownership confirmation, and it never changes admission or deadlines.
Merge builds say `awaiting execution slot` before launching the wrapper, then `command started`
from inside the admitted command wrapper. Both CLI streams are line buffered (#1162).

The waiting/admitted, stale-record and buffering fixtures in `test_fleetworker_slot.py`, and the
wait/start fixtures in `test_prreview_mergebuild.py`, fail on launch base `e859b357`.
Task t1156's logs live under `~/.local/state/issue-wave/wave-20261115-ludics/scratch/t1156/runs/`;
the PR records the batches and their outcomes.

### Driver launch-gate reads (#1154)

The driver uses `gate --no-wait`, forwarding `--wait=0 --snapshot` to the base checker. Snapshot mode applies the waiting
gate's admission checks once, refusing an uncovered or pending tip rather than falling back
to an older green. A push filter can still admit the tip if every first-parent change since
the judged commit falls within `paths-ignore` or outside `paths` (#1859, including an alias
to an earlier `pull_request.paths` list). A missing verdict
leaves launches for a later tick, after returned turns have been answered. This uses the existing
one-shot base read rather than a background observer or a saved gate verdict: the coordinator's
waiting gate retains the branch's one observer, and no saved gate verdict admits a launch.
CLI launch also reads a fresh snapshot, even when called without the driver. It never claims
the coordinator's waiting observer, and pending or unknown refuses before worker creation.
The fetched SHA confirmation, integration-record recheck, advisory policy and lease/halt checks
still apply. The launch regression drives wave launch through worker launch and the real base
reader beside an isolated live observer, and confirms that observer survives the launch.
The ordinary gate's wait, integration-record recheck, advisory policy and lease/halt checks stay
in place. `--no-wait` and outer `--wait` are mutually exclusive. Drive and gate unit cases pin the
same-tick answer, checker arguments and option refusal. Pending snapshots return exit 4: the
driver retries next tick without moving its retry deadline. Red refusals still notify
once and back off. Regression controls and macOS verification are recorded in
[PR #1171](https://github.com/lukstafi/ludics/pull/1171).

Agent notes (wave-20261220-ludics, t1860). The ten-minute notice distinguishes a run at the
tip, an earlier run and a pending verdict source. While the snapshot reports none of these
and no verdict, the driver wakes the heartbeat every 30 minutes. `wavedrive.py`'s THE GATE defines the
resets, and `prreview/base.py`'s THE ACTIVITY LINE the one line of the report it reads. The Queue tests
use the checker's own reports on gate stderr.

Agent notes (wave-20261117-ludics, t1192): shared/requests.md shows a multi-command
leg using `--file` and the exact runner word `{file}`, with a leading project-supplied
`env` pin; the example assumes a `pin-env` project. `leg.py`'s THE FILE owns the grammar.
`assign.leg_command` returns the leg command for the worker to execute; assign and the driver
reserve/dispatch it rather than running the leg, so its stderr refusal reaches the worker
at execution time. The unchanged hint directly shows the leading `env` fix and names
`--file` / `{file}` as a list form; the template supplies the script example.

Agent notes (wave-20261118-ludics, t1205). A successful final pending-window read clears any
earlier registry error. Only an original pending window's first opening can renew the cutoff.
The slot regression observes stale exit 4 after the successful final read on base `8c1b3103`.
Both execution-leg refusal hints now name a list or script for `--file` and keep the backend pin
in the runner's arguments. The transport header records the bytes stdin used by the bounded
registry read.

Agent notes (wave-20261117-ludics, t1186): assigned commands name their outer bg-run
record, whose log retains shell-leg transcripts. Its conclusion also reads runner sentinels:
a harness with intentionally red nested tests needs its own final sentinel. The
shared result paragraph owns this contract; native and CLI parts point to it. An unreadable
result remains coordinator attention, never an automatic rerun: reconcile and conclude the
completed command, then relay the run-record guidance to the worker. Hand conclusions report
all required nonempty fields together after identity and immutability checks, retaining
dispatch inheritance and the not-launched exception. The new Drive and registry cases both failed against unchanged base production code.

Agent notes (wave-20261125-ludics, t1345): Driver startup retries busy non-blocking flocks for 50 ms. Plain heartbeat carries forward any saved loop liveness sample. Until-attention checks loops last seen stopped before its first sleep. The wave fixtures hold the real shared probe across startup and verify that the original code refuses both verbs.

Agent notes (wave-20261220-ludics, t1862). Launch wakes share assignment's asynchronous
wake routine. The separate `wake` turn records a physical box and the queued task so an
intent survives restart without masking a launch hold. A host refusal lets a prepared task
try another box inside its retry interval. Only the driver's guarded `--host-away` move
can leave an unreachable remote worktree unchecked. The registry must still show no
reservation, including concluded ones. The archived manifest retains the path.

Agent notes (wave-20261220-ludics, t1865). `Driver.available_boxes` filters the candidates
when a task is due, including a prepared task's sole host. The queue tests use a scratch
registry to check that placement and A LONG WINDOW share a snapshot. Only the anchor judges a
pending mark's expiry. Its request ID survives renewal and opening, so it keys one launch notice
per task in the attention log.

Agent notes (wave-20261220-ludics, t1734): `DrivePaired` checks the printed failure command as
well as actual sends. Only the recorded returned turn gets a command. A later Claude turn can
still collect a valid plan through A REVIEW OUTRUN. When no turn can collect it, the sweep leaves
the output path in attention and a final plan line, so the next round skips that run.

Agent notes (wave-20261210-ludics, t1669): `wavedrive.py`'s PAIRED PLANNING runs
paired-planning.md's steps 1-4 and 6 for a CLI worker through the `peer-plan.sh` verbs and reads
peer-plan's own records (`plan-run`, `critique-run`, the outputs), so a hand-started planner pairs
too. A plan's stage is the ledger's (`kind` `plan`, `stage` first/reconciled, per worker session).
The `DrivePaired` fakes leave each verb's files as peer-plan would; their flag check reads
`peerplan.plan.USAGE`, so a verb whose flags change fails there, not only on a live wave.

Agent notes (wave-20261125-ludics, t1357): `wavedrive.py`'s THE MARKERS defines the fenced and
quoted forms excluded from the driver. The Gemini re-prompt spends one attempt per worker session
before unstick. An interrupted attempt on the same returned turn goes to coordinator attention.
The worker's request block supplies its own `purpose`. The wave and assign fixtures exercise
these paths, and removing the Gemini first-line sentence alone exercises its own prompt pin.
All six regression tests fail with the production code at base `82b50835`.
The review controls fail on `93185826` for the paired-plan escalation, assignment payload and
recovery input, and fenced run evidence.

Agent notes (wave-20261127-ludics, t1381): the two Gemini step readers share one fixture table,
`test_fleetworker_wave.py`'s `STEP_FIXTURES` (turn resets, delta assembly, completion order, LF
boundaries), run through `agy.result` and `farside.LOG_LAST_RESULT` alike; a change to either
reader's shared rules lands in both and in that table. Each reader's protected lines stay in its
own suite, but for the handoff lines, which both read by `fleetworker/handoff.py`'s grammar and
`Markers`' differential corpus compares (#1760, #1782). The review caller
(`agy.result(..., review=True)`) trims only to a step holding a whole checkpoint heading line; the jq guard skips markers inside fences that close in the earlier
steps, and keeps the whole response when a fence is open at the split. The new cases fail on base
`0a9025ac`.

Agent notes (wave-20261125-ludics, t1344): `wave heartbeat --until-attention` tracks the last read printed to the coordinator (or cold-start baseline) separately and persists it as optional `reported` (`{"at", "parts"}`) in `logs/heartbeat.last` whenever it differs from `at`/`parts` (or `null` across silent saves when unknown). Silent ticks still advance `at`/`parts`/`read` for plain `unchanged since` checks, printed wakes and plain full reads diff `HEARTBEAT changed since` against `reported`, and unreadable-board wakes or plain full reads with existing state advance `reported`'s non-board parts while preserving its last reported `board rows`. Both `test_until_attention_exits_on_done_row_and_ignores_live_changes` and `test_until_attention_wake_diffs_against_last_reported_read` fail on the base.

Agent notes (wave-20261117-ludics, t1190): `wavedrive.py`'s exact
`WINDOWS_WITNESS_REQUEST` marker goes directly to attention without parsing its payload or
calling assign. `test_fleetworker_wave_drive.py` drives the first tick and repeat ticks, rejects mixed
markers, and executes executions.md's Windows coordinator recipe against fake boot/ssh/registry
calls, including timeouts and interruption. The recipe reserves on Linux, refuses active work,
keeps a transcript, and attempts Linux recovery before conclusion; unconfirmed recovery retains
the measurement. Signal-disposition assertions, real Bash trap fakes and a negative control pin
deferred boot/recovery cancellation with isolated child sessions.

Agent notes (wave-20261118-ludics, t1206): that recipe is now the verb `execution
windows-witness` (`fleetworker/winwitness.py`), and executions.md keeps no Python block: the
recipe's fake-call tests moved to `test_fleetworker_winwitness.py`, and the fleet suite's
"execution windows-witness" section drives the verb against the registry with a
fake wake-lab (the site's `wake`) and an ssh that answers the Windows alias. The verb composes its
measurement from `assign`'s base and `assign.read_blocks` (#159), stages the revision, the script
and this checkout's `windows-driver.ps1` itself (#562), and confirms Linux by `boot-linux` and
`status`'s `os=linux`. Its Windows paths come from a coordinator-private site file, so the box's
layout never enters this public repository.

Agent notes (wave-20261120-ludics, t1266; refs #1266): the site reader and staging script generator
live in `winwitness_staging.py`, which native Windows Python can import. The Git Bash lane runs
the first-checkout case from `test_fleetworker_winwitness_staging.py`. It feeds the generated
script to Bash and reads raw checkout bytes with isolated, inherited `core.autocrlf=true` and
`core.eol=crlf`, both with the site's LF policy and with the field omitted.

Agent notes (wave-20261115-ludics, p3): `wavedrive.py`'s THE GATE defines the ten-minute,
non-final pending notice and its in-memory reset conditions; its remote-tip sample is diagnostic
only. `wave.py`'s THE NO-CHANGE LINE defines the five-row change summary and remaining count.
The Queue/Heartbeat unit cases pin both boundaries; they fail with the respective fixes undone.

Agent notes (wave-20261123-ludics, t1275): wave prep's opt-in issue-number split compares the
resolved worker kind with the issue or source issue's parity. In board JSON, field presence at
`tasks[].fields.reassignment_reason` marks a reassignment and its string value carries the reason.
`status --json` projects that field when present. The driver forwards the CLI queue field to prep
and shows prep's NOTE in its stderr stream.

Agent notes (wave-20261125-ludics, t1339): the prep manifest binds the approved reason to the
wave, issue or source, effective profile and host. The driver writes a ledger checkpoint before
unprep can remove the row. Guarded unprep compares board fields under the deletion lock, and
prep checks its own resolved inputs before writing. Conflicts go to coordinator attention.
The Queue restart fixture fails on the original base at the attempted unprep.

### Safety state reads (#1092)

At the six read sites below, only ENOENT beneath searchable directories means absent
(`fs.absent`); a present dangling or looping link and any read/list error refuse. The budget returns lock status 2 for unread
owners and a gate reason (session exit 3) for unread quota state, without sleeping or probing.
The hold drain exits 1 before starting its command when its directory cannot be listed. Merge
builds exit 3 on an unread present slot runner; genuinely absent runners and unsupported probe
answers retain the existing bare-build policy. Peer-plan clean exits 1 and keeps the worktree
when its run directory or a named run cannot be read. `tiprun.HALT_READ` follows the lease gates’ shared `lease.HALT_STATE` reader:
absent is open, readable is halted, unread refuses (exit 1), with the explicit force gate retained.
These failures return immediately; observers do not retry unread state within their wait,
including a hold read after a quota response (`core.GhSession`). Numeric hold entries and lock
owners, like the merge-build runner, must be regular files before open: FIFOs cannot block a read.
Readable malformed quota lines keep the existing shell-format boundary; this change does not
redesign lock ownership or harden unrelated evidence writers. #551 covers hold writes, while
#1092 covers the reads.

The new unit fixtures use dangling links and injected EACCES. Each site's fixture fails against
launch base d794b0e: lock success, no quota hold, command started after an unread drain, bare slot
runner, git worktree removal, and all three open HALT checks respectively. Task t1092's batch logs
are under `~/.local/state/issue-wave/wave-20261113b-ludics/scratch/t1092/runs/`; the PR records the
commands and outcomes.

`tiprun.HALT_READ` now renders `lease.HALT_STATE` as `halt=0/1/unread` (#1159),
so neither consumer opens a FIFO or directory as a marker. Both consumers run against absent,
valid, FIFO, directory, dangling-link, looping-link and unreadable-file fixtures, each read
bounded to two seconds with process-group cleanup on timeout. Mode-000 coverage requires a
non-root user. A recording `cat` shim proves the non-regular-file guard precedes the open:
directory output alone cannot distinguish the old implementation's failed `cat` from the guard.
Against launch base af843e97 the tip-run FIFO times out and the directory reaches `cat` (two
failures); the lease consumer passes. Logs are under
`~/.local/state/issue-wave/wave-20261115-ludics/scratch/t1159/runs/negative2.log`.
The shared reader's existing path-check/open boundary is unchanged; this does not add atomic
protection against a marker replaced between those operations. The two #1162 follow-ups
cross-reference the absence helpers' different ancestor guarantees and assert the unread-owner
reap's false result; the shipped registry remains self-contained.

Supervision compatibility note (#1189): gh 2.46 lists the open population with its supported
JSON fields. Wave selection reads closing references through paginated GraphQL per listed PR,
requiring a stable count, unique issue identities and a terminal page before selecting any rows.
Worker-branch matches and unfiltered reads need no closing-reference query. The existing open
population cap still makes the result incomplete; no gh upgrade or prose parsing is required.
Selection consumes the enriched pages directly, and a closing-read refusal names its PR and
keeps the helper error, separately from an open-list parse failure (PR #1195 review checkpoint).

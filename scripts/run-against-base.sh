#!/usr/bin/env bash
# Runs the working tree's version of ONE suite against the base code: the negative control every
# issue-wave brief asks for ("show the new fixtures FAIL on the base"). A detached worktree of
# origin/main (or --base <ref>) is made (WHERE, below), the current working tree's copy of
# <suite-path> -- that file, and only the files named with --also -- is copied over the base's,
# and the suite runs from the base worktree, so everything else it reaches through its own
# directory is the base's. The
# worktree is a real checkout, not a `git archive` export, so a suite that asks git about its
# checkout gets an answer. It is removed on every exit path, INT and TERM included.
#
# Before 2026-09-28 each worker did this by hand, each differently: a detached worktree with the
# test copied in, a `git archive` of the base (which broke a case, since an export is not a git
# checkout), the edited script stashed back to base, temporary worktrees.
#
# It is a suite run like any other, so callers take the box's correctness slot around it:
#   ~/.claude/skills/issue-wave/scripts/fleet-worker.sh execution slot -- \
#     scripts/run-against-base.sh <suite-path> [options] [suite args...]
# (`execution slot --cpu -- ...` for a suite that holds no GPU; a native Claude worker takes the
# `--bg` form, issue-wave/references/executions.md, *Which form a caller uses*).
#
# It refuses to start (125, and nothing runs) with SIGINT ignored, which is how a script's `&` starts a
# program: put the slot, or issue-wave/scripts/bg-run.sh, around it instead (Exit, below; #2108).
#
# The base ref is used as it stands locally: fetch first if origin/main may be stale.
#
# WHERE (ludics#1751): the worktree and the run's other scratch go in a fresh directory under
# RUN_AGAINST_BASE_DIR (made when absent), else ${XDG_STATE_HOME:-$HOME/.local/state}/run-against-base:
# the home volume, never $TMPDIR, since a base tree with its build can be 25 GB and a fleet box's
# /tmp is a tmpfs with a per-user quota that every other process of the user then fails on. That
# directory is all a run ever removes, but for a mutant's TMPDIR: a mutant (--mutate, each run of
# --mutants) may break the very cleanup of the code under test, so its suite gets a fresh TMPDIR
# under the caller's (or /tmp), removed with the tree (#2108); a file written to a literal /tmp is
# not in it. Any other run's suite keeps the caller's TMPDIR. A KILLed
# run cannot remove its own, and nothing sweeps a home volume, so each later run names, on stderr,
# every one there whose helper is gone; a suite the KILL orphaned may still run in it, so checking
# that, and removing it, is the reader's. A directory whose name, or physical path, contains a
# newline is refused (125). BOUNDARY: the directory is the caller's own, and is resolved once as the
# run starts; renaming, replacing or re-linking it while a run is going is not provided for.
#
# Usage: run-against-base.sh [options] <suite-path> [options] [suite args...]
#        run-against-base.sh [options] --command [options] -- <program> [args...]
#   <suite-path>     a file in the current checkout's working tree (relative to the cwd, or
#                    absolute)
# The options come right after the suite path, in any order (they may come before it too, #1449);
# the first word after the suite path that is not one of them, and every word after it, goes to
# the suite, so a suite whose own first argument is one of these names cannot take it through the
# helper (use `--command`). There is no `--` separator in
# suite mode (`--` belongs in `--command [options] -- <program> [args...]`): for any suite (shell
# or `*.py`), a bare `--` as the first suite argument is refused (125) with the corrected command
# without `--` (and the `--command` form to pass a literal `--` or a helper option name verbatim),
# so a stray `--` never reaches unittest or a shell suite and exits nonzero while testing nothing
# (#1296, #1338). So is --mutants or --check-mutants anywhere among the suite's arguments (#2325): there it
# would be the suite's word, and the suite would run once on the base in place of the batch. No other word
# there is looked at, but for A LIVE PATH below. BOUNDARY: the corrected command is printed only where no `--` stands before the suite's
# words; beside one, the refusal says what to change. The word is refused as the value of another of the
# suite's options too (`-k --mutants`): with no option of a batch given, the message has the `--command` form
# that runs it. A repeated --base or --timeout: the later one wins; every --red counts.
#
# COMMAND MODE (ludics-lite#765): `--command`, first or among the leading options (#1449), runs a
# project's own runner instead of one suite file -- OCANNL's `tools/test-run.sh run
# @dir/runtest-x`, say -- from the root of the run's tree, with nothing of the working tree
# carried in but the files named with --also. The options follow `--command` (or precede it, or
# both: `--base <ref> --command ...`), and a `--` is required to end them: every word after it
# is the command's argv, verbatim (an option name or another `--` included); any other word
# before it is refused. (`scripts/py -m unittest` is started inside a few lines of this helper's
# own, AN IMPORT IS NO TEST below; its arguments are still verbatim.) The program is one of two
# forms, and nothing else is accepted:
#   - a word with no `/`: a program on PATH (`sh`, `dune`), which must be found here as a file
#     (`type -P`, the search the exec makes), through an absolute PATH entry, and outside this
#     checkout -- one inside it is the live working tree's copy, so name it by its path instead.
#     That rule is the named program's: the interpreter an env shebang names is the environment's
#     and may live in the checkout (a project's virtualenv);
#   - a word with a `/`: a file of this checkout, named relative to the cwd or absolute and refused
#     the ways a suite path is (outside the checkout, a symlink, inside .git or a nested
#     repository). It runs as the RUN TREE's copy at that path -- the base's, not the working
#     tree's, unless --also carries it -- since the runner of the base is what runs the base. An
#     absolute executable outside this checkout (such as `/bin/bash`) is refused (125) with the
#     corrected invocation (`-- env <path> ...`, or `sh -c` when the path holds `=`) (#1296).
# Path arguments of the command are spelled from the root of the checkout, where it runs. The
# helper does not read or interpret the command or its output beyond the result line: it cannot
# tell a runner's own refusal or a build failure from a failing test (the output says; a mutant
# batch can be told the line, A FAILED BUILD below), so the caller reads the output and shows the
# head passing too. A runner whose last line is a trace row rather than a verdict names its
# verdict line with --tally (below). The *.py rules below are the suite form's only.
#
# A LIVE PATH (#2431). An argument that is an absolute path to a tracked file of this checkout would have the
# suite read the live working tree's file, so the run would say nothing about the base or the mutant. It is
# refused (125) before anything runs, with the spelling from the root of the checkout, which in the run names
# its tree's own file. So in a plain run, --mutate, --revert and a batch, and in both forms: the words after
# the suite path and the options, those after the command's program, and those of a mutant's `args`.
# BOUNDARY, closed: a word is read in two ways and no other,
#   - the whole word, when it begins with `/`;
#   - else what follows its first `=`, when that begins with `/` (`--data=/...`, `DATA=/...`).
# The path is resolved by /bin/realpath to one name in one directory, and refused when this checkout's index
# (`git ls-files`) has that name. On macOS that is the name as the directory has it, whatever case the word
# has; elsewhere the case is what realpath keeps. Where /bin/realpath fails, or is not there, a word that names
# a file so is refused (125). Accepted, and the caller's to know: a name git does not track (a build output,
# one hard-linked to a source too, or a new file), a directory, a submodule's file, another checkout's. Not
# looked at: a relative path, a path inside a longer word (`sh -c '... /...'`, which is how a command names a
# live file on purpose), and what the suite itself opens. --check-mutants reads the command line's words, not a
# mutant's `args`.
#
# Examples (run from the checkout root):
#   # Targeted Python unittest (suite form; no `--` before unittest args; repeat `-k` for OR):
#   scripts/run-against-base.sh lib/ludics/tests/test_bgrun.py --base origin/main -v -k test_every_form
#   # Targeted Python unittest (command form, by fully-qualified test name):
#   scripts/run-against-base.sh --command --also lib/ludics/tests/test_bgrun.py -- scripts/py -m unittest ludics.tests.test_bgrun.Parse.test_every_form
#   # Command form under macOS Bash 3.2 (via scripts/run-bash32.sh so #!/usr/bin/env bash children run under 3.2 too):
#   scripts/run-bash32.sh scripts/run-against-base.sh --command --also scripts/test-py.sh -- scripts/test-py.sh
#   env PATH=/bin:"$PATH" scripts/run-against-base.sh --command --also scripts/test-py.sh -- bash scripts/test-py.sh
#
#   --base <ref>     the base to run against (default origin/main; with --mutate or --revert, the
#                    working tree)
#   --also <path>    carry this working-tree file into the base too, at the same path: a fixture
#                    library the suite changed with (ludics-lite#501). Repeatable. Everything not
#                    named is still the base's.
#   --mutate <file> <sed-expr>
#                    a MUTANT run: after the copies, apply `sed -e <sed-expr>` to <file> inside
#                    the throwaway worktree -- never to the live tree, so an interrupted run
#                    leaves nothing to restore. Without --base the worktree is a snapshot of the
#                    working tree (`git stash create`: tracked files, staged or not; untracked
#                    ones are not in it -- name a new file with --also too to mutate it), since a
#                    mutant is of the change, not of the base. An expression that changes nothing
#                    is refused: that is not a mutant. Repeatable, applied in order. A tests-only change takes this control instead of the
#                    base's: its new cases pass on the base too (ludics-lite#501).
#   --revert <commit> <path>
#                    an A/B or necessity control (ludics-lite#765): undo <commit>'s own change
#                    under <path> inside the throwaway worktree -- `git diff <commit>^ <commit> --
#                    <path>` applied in reverse (`git apply -R`: all or nothing, no three-way
#                    merge, no conflict markers, the worktree's index untouched). Like --mutate,
#                    without --base the worktree is the working-tree snapshot, so the run is the
#                    head with only that change undone. <path> is literal (no glob), relative to
#                    the cwd or absolute; a directory selects its subtree, and `.` at the root the
#                    whole commit. One path per flag; repeatable, applied in the order given, so a
#                    fix spread over several commits is undone newest first. Refused (125) before
#                    any worktree is made: a commit that is unknown, a merge, a root, or not an
#                    ancestor of the run's starting commit (HEAD, or --base); a <path> the commit
#                    does not change; a change to anything but a regular file there (a symlink, a
#                    submodule). Refused after: a reverse patch that does not apply, because a
#                    later change overlaps it.
# In the run's tree the files are copied first (the suite, --also), then the reverts are applied,
# then the mutations, whatever the flags' order: a revert of a carried file applies to the carried
# copy (so a copy can never silently undo a revert), and a mutation may name either.
# A plain base run (no --mutate, no --revert) warns when every path the branch changes -- the
# working tree against its merge base with the base, tracked or untracked-and-not-ignored -- is
# carried into the run: it is then the branch's own run, not a control (a tests-only change, or a
# fix that lives inside the suite; ludics-lite#501). The warning compares path sets only, never
# the changes' contents; a branch that changes anything not carried gets none. The exit status is
# not affected.
#   --timeout <s>    stop the suite after <s> whole seconds (default RUN_AGAINST_BASE_TIMEOUT; 0 is
#                    none, and so is neither, but for a spec's mutants: THE CAP). On expiry its
#                    process group gets TERM, then KILL after the grace,
#                    and the run is reported as the base FAILING, exit 124: a hang is a valid
#                    negative control for a fix that ends one, not a refusal (ludics-lite#501).
# MEMORY (#2108): a mutant (--mutate, each run of --mutants) is stopped when its processes hold more
# than 8192 MiB between them. RUN_AGAINST_BASE_MEMORY, in whole MiB, sets another limit and gives any
# other run one; 0 is none. The run is then reported as FAILING, exit 123, naming what was held.
# It is a guard that samples, to keep a mutant that goes on growing from filling the box, and no proof
# of peak memory. BOUNDARY: what is added up is the resident memory `ps` shows, about five times a second
# until the last of the suite's process group is gone (its grace after a TERM included), of that group
# and every descendant of it, all of which get KILL at once. A spike between two readings is not seen, a
# page that several processes share counts for each, and a process that left the group and whose parent
# has exited is not seen. A run whose processes could not be read, 25 times in a row or as its time ran
# out, is no result: 125. Not `ulimit -v`: macOS refuses to set it, on Linux it bounds each process
# alone, and address space only reserved counts against it.
#   --tally <ERE>    the result line's verdict is the LAST output line matching this extended
#                    regular expression (grep -E; default RUN_AGAINST_BASE_TALLY). The project names
#                    its own verdict line (OCANNL's runner, say, its `^verdict:`); none is built in
#                    here (#779). With no line matching, the result line says so rather than show
#                    another line. Without it, the verdict is the last `<n> passed, <m> failed`
#                    line, else the last non-blank line of output. An empty pattern, or one grep
#                    refuses, is refused (125).
# MUTANT BATCH (#779): `--mutants <file>` runs one mutant run per line of <file> (read whole, and
# every line checked, before any run), each exactly the run `--mutate <file> <sed-expr>` would make
# with the other options given, and then reports which output lines each one turned red. A
# `*.toml` file is a SPEC instead (#1622): exact `old` and `new` text in place of sed, in one file or
# several, or paths as an earlier commit had them, each mutant with the test it must turn red. Its
# closed list of forms and its boundary are the head of lib/ludics/mutants.py. A spec's batch first
# runs the tree with no mutant, where each mutant is checked to apply and the command must pass.
# ARGUMENTS (#2238): a spec's mutant may give the suite's arguments itself, `args = ["one", "-v"]`, in
# place of the command line's: the words after the suite path and the options, or in the command form
# all those after the program. Each distinct list, the command line's among them when a mutant has it,
# gets a run with no mutant, all of them before the first mutant; a mutant's cap and the lines that were
# red already are those of its own list's run. The table then has a column more, `arguments`, before
# `against`. The helper takes none of these words for its own: one spelled like an option of it, or `--`, is
# the suite's. In the suite form a batch, of either form of file, says as it starts for which mutants the
# suite has no arguments, so that all of it runs.
# THE CAP (#2027): with no timeout given, by the flag or the variable, each mutant of a spec is
# stopped after 5 times what the run with no mutant took, and never before 60 s
# (RUN_AGAINST_BASE_CAP_FLOOR), as --timeout would stop it; the batch prints the seconds. An explicit
# 0 is no cap. The run with no mutant has none, nor has the other form, which makes no such run. In
# that other form a line is `<file> <sed-expr>`: the file is the first word (a path with no blank in
# it; name one that has one with --mutate), the expression is the rest of the line after the blanks that follow it,
# verbatim. A blank line, or one whose first non-blank is `#`, is skipped; a line with a carriage
# return, with no expression, naming a file --mutate would refuse, or with an expression sed
# refuses (checked against empty input), is refused before any run, naming its line number. Every
# mutant starts from the same commit: the base, and each --revert commit, resolved once (without
# --base, ONE working-tree snapshot), so a moving ref or a commit made while the batch runs reaches
# none of them; nor does an edit to this helper, since the runs are a copy of it taken when the
# batch starts. What a run carries in -- the suite, the --also files -- is copied from the working
# tree as that run starts, as a single run copies it: leave those files alone until the batch
# ends. The other options apply to
# every mutant: a --mutate given beside --mutants is applied first in each run. Each run's output
# is shown live, between `run-against-base: batch: [<k>/<n>] ...` headers, as a single run's is.
#   --check-mutants <spec>.toml
#                    in place of --mutants, with every other option and word of the batch's command as it
#                    is: makes the run's tree, applies each mutant of the spec to a copy of it, and
#                    runs nothing (#2238). Exit 0 when every one applies; else 125, naming each one that
#                    does not, a mutant the spec spells wrongly included. Of the two options the later wins.
#                    BOUNDARY: a mutant is named with the first thing wrong in it. Whether the suite passes
#                    with no mutant, and whether a named test is there, only the batch can tell. A list of sed
#                    lines is refused: there a mutant that does not apply costs its own run alone.
#   --red <ERE>      a red line of a mutant run (default RUN_AGAINST_BASE_RED, else
#                    `^(FAIL|ERROR)[: ]`: this repository's suites and unittest). Read from what
#                    each run's suite or command printed, stderr included, and from nothing that this helper says,
#                    not even where it continues a last line that was left with no end (#2438); nor from
#                    a nested run's `run-against-base: ` lines -- a pattern the case output does not print
#                    finds nothing, and the report says so. Repeatable (#2325): a line that any of the
#                    patterns matches is red, and each is checked as an expression of its own. The
#                    variable, one expression, counts when no --red is given. Only with --mutants.
#   --build-failed <ERE>
#                    a line by which the project's runner says that a build failed (default
#                    RUN_AGAINST_BASE_BUILD_FAILED, else none: no runner's words are built in here).
#                    Read, repeated and checked as --red is. Only with --mutants. A FAILED BUILD, below.
#   --jobs <n>       run up to <n> mutants of a batch side by side (#2183). Only with --mutants, and only
#                    BEFORE the suite path, or in the command form before its `--`: after a suite path
#                    it is the suite's own word, as it always was (test-fleet-worker.sh has a --jobs).
# SIDE BY SIDE: the runs with no mutant are still all made before the first mutant, and one that fails
# ends the batch at once, the others then going with it. Where ARGUMENTS asks for several, up to <n> of them
# go side by side too (#2325); a single one is shown as it goes. The report is that of a batch
# without --jobs, and its table has one column more, `against`: the commit of the row's run, with `and
# uncommitted edits` when it was a snapshot of an edited working tree. A run's output is shown whole
# once the batch sees that it has ended, under its `batch: [<k>/<n>]` header, so not in the order of the
# file. THE CAP grows by one time of the run with no mutant for each run beside it, since they share the box.
# That rule is the same where the runs with no mutant went side by side. The time is the one observed, in
# whole seconds, so what the others cost a run may lengthen its mutants' cap; the rule takes nothing off for
# that, since a cap too long costs time on a mutant that hangs, and one too short calls a kill a hang.
# Each run, with a mutant or with none, may hold as much as MEMORY says, so <n> is lowered, and the batch says so, until that many
# limits fit the box's physical memory; where not one does, or with no limit (0) for an <n> above 1,
# the batch is refused (125). BOUNDARY: the
# memory is all that the box has, not what is free, nor a container's share. The CPUs are not counted,
# and what two runs of the suite would share, a port or a fixed path in /tmp, is the caller's to know.
# BOUNDARY of the report: these lines, after every run, and nothing else --
#   run-against-base: batch: [<k>] <file>: <sed-expr>: <verdict>
#   run-against-base: batch: [<k>]   <red line>          (at most 10, then `... <n> more red lines`)
#   run-against-base: batch: [<k>]   note: <n> of <m> red tests stopped at an import...   (AN IMPORT)
#   run-against-base: batch: <a> killed, <b> survived, <c> refused, of <n>[; survived: [k]...][; refused: [k]...]
#   a Markdown table of the same verdicts for a PR body, between blank lines, under a line naming
#   the tree as the batch started (HEAD's full commit, and whether anything was uncommitted) and,
#   under bg-run.sh, the run directory
# where <verdict> is `killed, exit <rc>, <r> red` (`exit 124 (timed out)` for a hang, `exit 123 (over
# the memory limit)` for one MEMORY stopped), `killed,
# exit <rc>, nothing red` (the run failed but no line matched --red: a crash or a build failure (A FAILED
# BUILD), not a case, may have caught it -- read its run), `SURVIVED, exit 0` (no case saw the mutation:
# that is the finding), or `refused, exit 125: <the run's refusal>` (it never ran as a mutant: a
# mutation that changed nothing, say). A spec's mutant goes by its name, and is `MISSED, exit <rc>,
# <r> red...` when its run failed without the red line it must turn, or was stopped by the timeout or
# the memory limit; where other lines went red, it says so. The batch exits
# 125 when any mutant was refused, else 1 when any survived or missed, else 0 -- the reverse sense
# of a single run, where the base failing is the expected result. The batch's own refusals are 125 before any run, like a single run's.
# A FAILED BUILD (#2411). A mutant that does not compile fails its run as a weak test's mutant does, so its
# verdict says `exit <rc> (the build failed)`, after a stop's own words where the helper stopped it:
# `exit 124 (timed out, the build failed)`. It says so when all of this holds, and else reads as it always did:
#   - the caller named a line, with --build-failed or its variable;
#   - the run failed: its status is neither 0 nor the 125 of a refusal;
#   - a line that the suite or command printed matches, and the run with no mutant and the same arguments did
#     not print that line too. A list of sed lines has no such run, so there any match counts. What is read
#     is what --red reads.
# BOUNDARY: the exit status alone never says it, since a runner may give one status to both; the project's
# line is taken at its word, so a pattern that a test's own output matches calls that a failed build. Only the
# words change: what is killed or missed, the counts and the exit status are what they are without it.
# AN IMPORT IS NO TEST (#2027). A test that ends in an ImportError on the base, for want of a module or
# a name there, tested nothing, though unittest counts it as an ERROR and its verdict is FAILED. After
# the result line, a run that failed names each such ERROR, whose traceback is in unittest's report
# above, then says how many of the red tests they are. The exit status and the result line stay what
# they were. BOUNDARY:
#   - the runs read are unittest's own main under scripts/py: a lib/ suite, and the command form's
#     `scripts/py -m unittest ...`. Each is started with a few lines of this helper around that main,
#     which note the exceptions its result is given; no printed text is read. Any other run gets no
#     note: plain python3, another command or runner, a shell suite, a run the timeout stopped, and a
#     module that raises anything but an ImportError as it is imported, which ends unittest itself;
#   - a test (or a class's or module's set-up) that unittest itself lists among its errors, not its
#     failures, when the exception that ended it is an ImportError or ModuleNotFoundError itself: no
#     subclass, and no member of an exception group. Its message is not read.
# The file --also would carry is the reader's to name: which one an import reaches is Python's to say.
# Whether the import is itself what the change repairs is the reader's to judge.
# A suite that is not a `*.py` file runs as itself (it must be executable). A `*.py` suite is run
# the way CI runs it, so the base run is the one CI would make:
#   - a file under lib/ (a `lib/ludics/tests/test_*.py` unit file) runs through the BASE's
#     scripts/py as `scripts/py -m unittest <module>`, the module named from its path under lib/
#     (`lib/ludics/tests/test_x.py` is `ludics.tests.test_x`): lib/ is on the path, the >= 3.12
#     gate applies, and the module is imported under the name CI's `unittest discover -s lib -t
#     lib` gives it, so its package and relative imports resolve. The suite args follow the module
#     name on unittest's own command line: `-v`, `-k <pattern>` to pick cases (repeat `-k` for OR,
#     not pytest's `"a or b"`; a bare `Class.test` is not relative to the module there; spell it
#     `ludics.tests.test_x.Class.test`). A path under lib/ that discovery never runs (not an
#     importable name, not `test_*.py`, or below a directory with no `__init__.py`) is refused.
#     When scripts/py finds no Python >= 3.12 (or does not find one inside --timeout) the suite
#     never runs, and that is this helper's 125, not the base's result. When the scripts/py
#     unittest runner exits 5 (`NO TESTS RAN`, e.g. a `-k` filter matched nothing), that is refused
#     as 125 too with the corrected command, never reported as a base failure (#1338). A test name
#     in the suite args that unittest cannot load is refused once every name is loaded, before any
#     test runs (#2027), and so in the command form's `scripts/py -m unittest ...`; in any other
#     command, and under a base with no scripts/py, the same refusal is read from the output after
#     the run;
#   - a base older than scripts/py (before 2026-10-05) has none: the file then runs under plain
#     `python3 <file>`, as it did before, and the run says so;
#   - a `*.py` file outside lib/ (issue-wave/scripts/test-fleet-execution.py, say) runs under plain
#     `python3 <file>`, as CI's steps run it: its own directory on sys.path and its environment
#     unchanged, where scripts/py's `-P` would drop the one and its PYTHONPATH reach every program
#     the suite starts.
# THE CLOSING LINE (#2438). A run of this helper that made its tree ends with one line of its own, whatever the
# status, a refusal and a signal included; a batch is one run, which has it once a run of its own made a tree, and
# they have none:
#   run-against-base: ran: <command>; on commit <full sha> (<which>); working tree at HEAD <full sha><state>; exit <rc>
# where <which> is `base <ref>`, or for a run with no --base that mutates or reverts `HEAD, with no uncommitted
# tracked edits` or `a snapshot of HEAD with its uncommitted tracked edits`, and <state> is what the heading of a
# batch's table says of the tree as the run started. The suite and the --also files come from that working tree.
# A suite can print such a line too, so the log proves nothing. The helper therefore leaves it in a file of its own,
# `against.XXXXXX`, in the bg-run.sh run directory it is part of, whose own command it descends from, and there
# `pr-review.sh run-evidence` reads it, wherever the helper's output goes. The suite is not given BG_RUN_DIR, so a
# helper that it runs itself writes nothing there. BOUNDARY: mktemp makes the file, so nothing that is there is
# written to, and helpers side by side share none. One that cannot be made is left out without a word.
# No line: a KILL, --check-mutants, a refusal before the tree. No file: outside bg-run.sh, and on the far side
# of a leg, which has no run directory. A suite that finds the directory in another way and writes there is trusted.
# A run is live when it has no `rc`: of one that was KILLed, a pid given out again to an ancestor of this helper is
# outside this. Where a signal ends a suite in the middle of a line, the output shows this one after it; the file
# has it whole.
# ENVIRONMENT (#2238): the suite, or the command, gets the caller's exported variables as the helper got
# them, whatever names the helper uses itself, but for git's repository-local ones, which are cleared,
# BG_RUN_DIR, which is not handed on (THE CLOSING LINE), a mutant's TMPDIR (WHERE), and
# RUN_AGAINST_BASE_SELF, _MUTANT, _PYTHON, _WORDS and _OUTPUT, by which a batch speaks to its
# runs: no command sees those. BOUNDARY: variables only, so an exported function of a name the helper
# defines is not kept; and what each bash sets as it starts or moves (PWD, OLDPWD, SHLVL, _) is its own.
# Exit: the suite's (or command's) own exit status; 124 when the timeout expired; 123 when it held more
# memory than its limit; 125 when the helper could not run it at all, was itself started with SIGINT
# ignored (a script's `&` does that: a suite that signals its own children fails there, or refuses to
# run, whatever the code under test; #2108), could not start it (exec failed: it never ran), a `lib/`
# unittest suite ran 0 tests (exit 5), unittest could not load a test the command names (#1622), or
# cleanup failed (the `git bisect run` convention for "cannot test"), so a refusal is never read as the
# suite's failure -- and a suite's own 125 is reported as 1, as is its own 124 when a timeout is armed, and its
# own 123 under a memory limit.
# Whatever the suite left running is stopped with it: its process group gets TERM, then KILL
# after RUN_AGAINST_BASE_GRACE whole seconds (default 5). A capture of its output that never ends
# (something outside the group holding it, RUN_AGAINST_BASE_TEE_DRAIN whole seconds, default 30,
# after the group is stopped) is 125 too, naming what still holds it.

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a (minutes-long) suite run is in flight cannot resume the shell at a shifted offset
# (ludics-lite#10, #247).
{
# Git's repository-local variables (GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, ... as `git rev-parse
# --local-env-vars` lists them; a hook or staged-file tool exports them) are cleared before any
# git command here, for the helper and the suite alike: this checkout is found from the cwd, the
# base worktree's own git state is the suite's, and an inherited GIT_INDEX_FILE would otherwise
# be overwritten by `git worktree add`, losing whatever was staged in it.
# shellcheck disable=SC2046 # one variable name per word
unset $(git rev-parse --local-env-vars)
# THE CALLER'S ENVIRONMENT (header). Bash keeps an inherited variable exported when a script assigns it, so
# the caller's variables are noted here, as `<name>=<value>`, before the first name of the helper's own is
# assigned. The list's own name comes first, read as the list is made; with no value it is a bare name, which
# `export` below puts in no environment. The two functions work on their arguments, with no variable of theirs.
RUN_AGAINST_BASE_ENV=("RUN_AGAINST_BASE_ENV${RUN_AGAINST_BASE_ENV+=}${RUN_AGAINST_BASE_ENV-}")
note_variables() { # <name>...
  while [ $# -gt 0 ]; do
    [ -z "${!1+x}" ] || RUN_AGAINST_BASE_ENV+=("$1=${!1}")
    shift
  done
}
# shellcheck disable=SC2046 # one variable name per word
note_variables $(compgen -e | LC_ALL=C grep -xE '[A-Za-z_][A-Za-z0-9_]*' \
  | grep -vxE 'BG_RUN_DIR|RUN_AGAINST_BASE_(ENV|SELF|MUTANT|PYTHON|WORDS|OUTPUT)')
# put_variables <name>=<value>...: the unset is for a name that is an array here, which an assignment would
# leave one, and bash exports no array. A variable that bash keeps read-only refuses both, and is as it was.
put_variables() {
  while [ $# -gt 0 ]; do
    unset -v "${1%%=*}"
    export "$1"
    shift
  done 2>/dev/null
}
# as_caller <program> [args...]: becomes the program, with the caller's variables as they were noted. Only
# in a process made for it: the helper's own variables of those names are gone.
as_caller() {
  put_variables "${RUN_AGAINST_BASE_ENV[@]}"
  exec -- "$@"
}
say() { printf '%s\n' "run-against-base: $*"; }
# DIE_CTX: a prefix for every refusal while it is set (the --mutants line being read).
DIE_CTX=
die() {
  printf '%s\n' "run-against-base: $DIE_CTX$*" >&2
  exit 125
}
shell_join() {
  [ $# -gt 0 ] || return 0
  local s
  s=$(printf '%q ' "$@")
  printf '%s' "${s% }"
}

# Display name of this helper for corrected-command hints: a --mutants batch executes a scratch
# copy of $0, passing the original path here so printed retries remain reusable after cleanup.
SELF=${RUN_AGAINST_BASE_SELF:-$0}
# A --mutants spec's run: which mutant of the batch's plan this one is (0: none, the unmutated run),
# and the interpreter; the plan and mutants.py are beside the batch's copy of this helper, $0.
MUTANT_K=${RUN_AGAINST_BASE_MUTANT:-}
MUTANTS_PY=${RUN_AGAINST_BASE_PYTHON:-}
# A batch's run: how many of its last words are the suite's. The batch has read the options, so these are
# never compared with one (#2238). Only the batch's copy of this helper has the batch's plan beside it: any
# other run was given no count, and does not believe one that its caller exported.
SUITE_WORDS=0
# And where it leaves a copy of what the suite printed, apart from what this helper says, for the batch's report.
OUTPUT_COPY=
BATCH_RUN=
[ ! -e "${0%/*}/plan.json" ] || { BATCH_RUN=1 SUITE_WORDS=${RUN_AGAINST_BASE_WORDS:-0} OUTPUT_COPY=${RUN_AGAINST_BASE_OUTPUT:-}; }
RUN_DIR=${BG_RUN_DIR:-}
unset BG_RUN_DIR
unset RUN_AGAINST_BASE_SELF RUN_AGAINST_BASE_MUTANT RUN_AGAINST_BASE_PYTHON RUN_AGAINST_BASE_WORDS RUN_AGAINST_BASE_OUTPUT
CALL=$(shell_join "$SELF" "$@")
# in_run: whether this process descends from the own command of the live bg-run.sh run RUN_DIR names. An
# inherited name alone may be another run's.
in_run() {
  local cpid pid=$$
  case "$RUN_DIR" in /*) ;; *) return 1 ;; esac
  [ ! -e "$RUN_DIR/rc" ] && [ -f "$RUN_DIR/cpid" ] && IFS= read -r cpid <"$RUN_DIR/cpid" || return 1
  while case "$pid" in '' | 0 | 1 | *[!0-9]*) false ;; esac do
    [ "$pid" != "$cpid" ] || return 0
    pid=$(ps -o ppid= -p "$pid" 2>/dev/null)
    pid=${pid//[[:space:]]/}
  done
  return 1
}
# closing <status>: prints THE CLOSING LINE, and leaves it in the run directory. Appended to the file just made,
# which `>` would refuse under noclobber.
closing() {
  local line="ran: $CALL; on commit $ran_on; working tree at $tree; exit $1" to
  if in_run && to=$(mktemp "$RUN_DIR/against.XXXXXX" 2>/dev/null); then { say "$line" >>"$to"; } 2>/dev/null; fi
  say "$line"
}
# mutants <dir> <verb> [args...]: the batch's mutants.py on the plan in <dir> (its `main`).
mutants() {
  local dir=$1 verb=$2
  shift 2
  "$MUTANTS_PY" -I -B -X utf8 "$dir/mutants.py" "$verb" "$dir" "$@"
}

[ $# -ge 1 ] || die "usage: run-against-base.sh [options] <suite-path> [--base <ref>] [--also <path>]... [--mutate <file> <sed-expr>]... [--revert <commit> <path>]... [--timeout <s>] [--tally <ERE>] [--mutants <file> [--red <ERE>] [--build-failed <ERE>]] [--check-mutants <spec>.toml] [suite args...]
       run-against-base.sh [options] --command [the same options] -- <program> [args...]
       run-against-base.sh --jobs <n> --mutants <file> [the same options] <suite-path> [suite args...]"
case "$1" in -h | --help)
  sed -n '2,/^$/s/^# \{0,1\}//p' "$0"
  exit 0
  ;;
esac
# SIGINT ignored on entry (Exit, in the header): no shell can undo it for the suite, nor trap INT for
# the cleanup. A child inherits the ignore, so it outlives its own INT exactly then.
# BASH_ENV is emptied for it: a startup file may print.
# shellcheck disable=SC2016 # expanded by the inner bash
[ -z "$(BASH_ENV='' "$BASH" -c 'kill -INT $$; echo ignored' 2>/dev/null)" ] \
  || die "SIGINT is ignored here (a script's \`&\` does that), and the suite would inherit it, so its result would not be the base's: nothing ran. Start the helper in the foreground, or through issue-wave/scripts/bg-run.sh"
CMD_MODE=
suite_arg=
have_suite=
# One of the helper's options first (#1449) leaves CMD_MODE and have_suite unset for the loop
# below: a `--command` among the leading options selects the command form (`--base <ref>
# --command ...`), and without one the first other word after them is the suite path, the options
# after it read as ever.
case "$1" in
--command)
  CMD_MODE=1
  shift
  ;;
--base | --also | --mutate | --revert | --timeout | --tally | --mutants | --check-mutants | --red | --build-failed | --jobs) ;;
*)
  suite_arg=$1
  have_suite=1
  shift
  ;;
esac
base=
TIMEOUT=${RUN_AGAINST_BASE_TIMEOUT:-}
TIMEOUT_GIVEN=$TIMEOUT
ALSO_ARGS=()
MUT_ARGS=()
MUT_EXPRS=()
REV_ARGS=()
REV_PATHS=()
TALLY=${RUN_AGAINST_BASE_TALLY:-}
MUTANTS_FILE=
CHECK_ONLY=
RED_ARGS=()
BUILD_ARGS=()
OPTS=()
# --jobs, apart from OPTS: a printed command has it before the suite path, where alone it is an option.
BM_JOBS=1
LEAD=()
ended=
# The helper's options, up to the first word that is not one: that word and the rest are the
# suite's. No `--` terminator in suite mode (a leading bare `--` is refused below with the corrected
# form, and `--command` is the verbatim escape). In command mode the `--` is required, and nothing
# else may end the options.
while [ $# -gt "$SUITE_WORDS" ]; do
  case "$1" in
  --command)
    # Leading options, then --command: the command form. After a suite path it is the suite's
    # first argument (it ends the options, as any other word does); a second one is refused.
    [ -z "$CMD_MODE" ] || die "--command takes its options, then -- and the command; got $(printf '%q' "$1") before any --"
    [ -z "$have_suite" ] || break
    CMD_MODE=1
    shift
    ;;
  --)
    if [ -z "$CMD_MODE" ] && [ -z "$have_suite" ]; then
      # Two retries, since which was meant is not ours to guess: the suite form (the working
      # tree's suite) drops the `--`; the command form runs the run tree's copy of a checkout file.
      shift
      [ $# -ge 1 ] || die "$(shell_join ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} --) names no suite path and no program after the --; usage: run-against-base.sh [options] <suite-path> [options] [suite args...], or run-against-base.sh [options] --command [options] -- <program> [args...]"
      die "a \`--\` ends the options only in the command form, after --command; for the working tree's suite, drop the \`--\`: $(shell_join "$SELF" ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} "$@") (or for the command form, which runs the run tree's copy of a checkout file unless --also carries it: $(shell_join "$SELF" --command ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} -- "$@"))"
    fi
    [ -n "$CMD_MODE" ] || break
    shift
    ended=1
    break
    ;;
  --base)
    [ $# -ge 2 ] || die "--base needs a ref"
    base=$2
    OPTS+=(--base "$2")
    shift 2
    ;;
  --also)
    [ $# -ge 2 ] || die "--also needs a path"
    ALSO_ARGS+=("$2")
    OPTS+=(--also "$2")
    shift 2
    ;;
  --mutate)
    [ $# -ge 3 ] || die "--mutate needs a file and a sed expression"
    MUT_ARGS+=("$2")
    MUT_EXPRS+=("$3")
    OPTS+=(--mutate "$2" "$3")
    shift 3
    ;;
  --revert)
    [ $# -ge 3 ] || die "--revert needs a commit and a path"
    REV_ARGS+=("$2")
    REV_PATHS+=("$3")
    OPTS+=(--revert "$2" "$3")
    shift 3
    ;;
  --timeout)
    [ $# -ge 2 ] || die "--timeout needs whole seconds"
    TIMEOUT=$2
    TIMEOUT_GIVEN=1
    OPTS+=(--timeout "$2")
    shift 2
    ;;
  --tally)
    [ $# -ge 2 ] || die "--tally needs an extended regular expression"
    [ -n "$2" ] || die "--tally: an empty pattern matches every line; name the verdict line"
    TALLY=$2
    OPTS+=(--tally "$2")
    shift 2
    ;;
  --mutants)
    [ $# -ge 2 ] || die "--mutants needs a file of mutants: <file> <sed-expr> lines, or a *.toml spec"
    MUTANTS_FILE=$2
    CHECK_ONLY=
    OPTS+=(--mutants "$2")
    shift 2
    ;;
  --check-mutants)
    [ $# -ge 2 ] || die "--check-mutants needs a *.toml spec of mutants"
    case "$2" in *.toml) ;; *) die "--check-mutants reads a *.toml spec, not $(printf '%q' "$2"): in a list of sed lines, a mutant that does not apply costs its own run alone" ;; esac
    MUTANTS_FILE=$2
    CHECK_ONLY=1
    OPTS+=(--check-mutants "$2")
    shift 2
    ;;
  --red)
    [ $# -ge 2 ] || die "--red needs an extended regular expression"
    [ -n "$2" ] || die "--red: an empty pattern matches every line; name the failing-case line"
    RED_ARGS+=("$2")
    OPTS+=(--red "$2")
    shift 2
    ;;
  --build-failed)
    [ $# -ge 2 ] || die "--build-failed needs an extended regular expression"
    [ -n "$2" ] || die "--build-failed: an empty pattern matches every line; name the line that says a build failed"
    BUILD_ARGS+=("$2")
    OPTS+=(--build-failed "$2")
    shift 2
    ;;
  --jobs)
    [ -z "$have_suite" ] || break
    case "${2-}" in '' | 0* | *[!0-9]* | ?????*) die "--jobs needs a whole number from 1 to 9999: $(printf '%q' "${2-}")" ;; esac
    BM_JOBS=$2
    LEAD=(--jobs "$2")
    shift 2
    ;;
  *)
    [ -z "$CMD_MODE" ] || die "--command takes its options, then -- and the command; got $(printf '%q' "$1") before any --"
    [ -z "$have_suite" ] || break
    # Leading options without --command: this word is the suite path; options may follow it.
    suite_arg=$1
    have_suite=1
    shift
    ;;
  esac
done
[ -n "$CMD_MODE" ] || [ -n "$have_suite" ] \
  || die "$(shell_join ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"}) names no suite path and no --command; usage: run-against-base.sh [options] <suite-path> [options] [suite args...], or run-against-base.sh [options] --command [options] -- <program> [args...]"
if [ -n "$CMD_MODE" ]; then
  [ -n "$ended" ] || die "--command needs -- <program> [args...] after its options"
  [ $# -ge 1 ] || die "--command needs a program after the --"
  cmd_word=$1
  shift
fi

# A batch's option among the suite's words, which the suite form refuses below (#2325): moved is each one with
# its file (FILE where none follows), kept the other words. By `[`, not `case`, which a caller's startup file can
# make blind to capitals. A batch's own run is not looked at: its words are the suite's, by count.
moved=()
kept=()
[ -n "$CMD_MODE" ] || [ "$SUITE_WORDS" -gt 0 ] || for word in "$@"; do
  if [ $((${#moved[@]} % 2)) -eq 1 ]; then
    moved+=("$word")
  elif [ "$word" = --mutants ] || [ "$word" = --check-mutants ]; then
    moved+=("$word")
  else
    kept+=("$word")
  fi
done
[ $((${#moved[@]} % 2)) -eq 0 ] || moved+=(FILE)
[ "${#RED_ARGS[@]}" -eq 0 ] || [ -n "$MUTANTS_FILE" ] || [ "${#moved[@]}" -gt 0 ] || die "--red names a mutant batch's red lines; it takes --mutants <file>"
[ "${#BUILD_ARGS[@]}" -eq 0 ] || [ -n "$MUTANTS_FILE" ] || [ "${#moved[@]}" -gt 0 ] || die "--build-failed names the line of a mutant batch's failed build; it takes --mutants <file>"
[ "${#LEAD[@]}" -eq 0 ] || [ -n "$MUTANTS_FILE" ] || [ "${#moved[@]}" -gt 0 ] || die "--jobs runs a batch's mutants side by side; it takes --mutants <file>"
# check_ere <what> <pattern>: grep -E accepts it (exit 1 on empty input; a malformed pattern is 2).
check_ere() {
  printf '' | grep -a -E -e "$2" >/dev/null 2>&1
  [ $? -eq 1 ] || die "$1 is not an extended regular expression grep -E accepts: $(printf '%q' "$2")"
}
[ -z "$TALLY" ] || check_ere "the tally pattern (--tally, RUN_AGAINST_BASE_TALLY)" "$TALLY"
# RED: one pattern a line, which is how grep's one -e takes several. Each is checked alone, so that a broken
# one is named, and none can change what another means.
RED=
[ "${#RED_ARGS[@]}" -gt 0 ] && reds=("${RED_ARGS[@]}") || reds=("${RUN_AGAINST_BASE_RED:-^(FAIL|ERROR)[: ]}")
for red in "${reds[@]}"; do
  [ -z "$MUTANTS_FILE" ] || check_ere "the red pattern (--red, RUN_AGAINST_BASE_RED)" "$red"
  RED=${RED:+$RED$'\n'}$red
done
# BUILD_FAILED: the same for --build-failed, and empty where the caller names no such line.
BUILD_FAILED=
[ "${#BUILD_ARGS[@]}" -gt 0 ] || [ -z "${RUN_AGAINST_BASE_BUILD_FAILED:-}" ] || BUILD_ARGS=("$RUN_AGAINST_BASE_BUILD_FAILED")
for line in ${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"}; do
  [ -z "$MUTANTS_FILE" ] || check_ere "the failed build's pattern (--build-failed, RUN_AGAINST_BASE_BUILD_FAILED)" "$line"
  BUILD_FAILED=${BUILD_FAILED:+$BUILD_FAILED$'\n'}$line
done
# Whole seconds, checked before anything is allocated, like the grace below; 0 is no timeout.
[ -n "$TIMEOUT_GIVEN" ] || TIMEOUT=0
case "$TIMEOUT" in '' | *[!0-9]*) die "the timeout must be whole seconds (--timeout, RUN_AGAINST_BASE_TIMEOUT): $TIMEOUT" ;; esac
TIMEOUT=$((10#$TIMEOUT))

# The checkout is the cwd's: every path option is named relative to the cwd or absolute, and must
# be inside it.
TOP=$(git rev-parse --show-toplevel 2>/dev/null) || die "not inside a git checkout: $PWD"
TOP=$(CDPATH= cd "$TOP" && pwd -P) || die "cannot resolve the checkout root: $TOP"
# physdir <path>: sets P_DIR to the physical parent directory of <path> (resolving symlinks
# before `..`, matching the file the kernel opens, and preserving trailing newlines in directory
# names through a sentinel `x`), or returns non-zero.
physdir() {
  local d
  d=$(CDPATH= cd -P -- "${1%/*}/" 2>/dev/null && pwd -P && printf x) || return 1
  d=${d%x}
  P_DIR=${d%$'\n'}
}
# resolve <path>: sets R_ABS and R_REL for a regular working-tree file of this checkout, or dies.
# The suite, an --also file, a --mutate file and a command-mode program with a `/` are all named
# this way, and all refused the same ways.
resolve() {
  local arg=$1 dir top
  # A relative path gets a `./`, so a name like `-check.sh` is never read as an option by
  # dirname, basename or cd.
  case "$arg" in /*) ;; *) arg="./$arg" ;; esac
  [ -f "$arg" ] || die "no such file in the working tree: $arg"
  # A symlink is refused rather than resolved: what it points at may be outside git, and the
  # negative control must be the working tree's committed-or-edited file, not something it
  # reaches.
  [ -L "$arg" ] && die "$arg is a symlink; name the file it points at"
  physdir "$arg" || die "cannot resolve: $arg"
  dir=$P_DIR
  R_ABS="$dir/${arg##*/}"
  # A file inside a nested repository (a submodule, say) belongs to that repository: the base
  # worktree of this one would hold an empty directory there, and the suite would fail on the
  # base for want of its neighbours -- a negative control that proves nothing. Run it from inside.
  top=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null) \
    && top=$(CDPATH= cd "$top" && pwd -P) || top=
  if [ -n "$top" ] && [ "$top" != "$TOP" ]; then
    die "$arg is inside the nested repository $top (a submodule?); run the helper from inside it"
  fi
  case "$R_ABS" in
  "$TOP"/*) R_REL=${R_ABS#"$TOP"/} ;;
  *) die "$arg is not inside this checkout ($TOP)" ;;
  esac
  # Git's own directory is not the working tree: installing a path through `.git` would replace
  # the base worktree's `.git` file and leave a checkout git no longer recognizes.
  case "/$R_REL/" in */.git/*) die "$R_REL is inside a .git directory, not the working tree" ;; esac
}
ALSO_ABS=()
ALSO_REL=()
i=0
while [ "$i" -lt "${#ALSO_ARGS[@]}" ]; do
  resolve "${ALSO_ARGS[$i]}"
  ALSO_ABS+=("$R_ABS")
  ALSO_REL+=("$R_REL")
  i=$((i + 1))
done
MUT_REL=()
i=0
while [ "$i" -lt "${#MUT_ARGS[@]}" ]; do
  resolve "${MUT_ARGS[$i]}"
  MUT_REL+=("$R_REL")
  i=$((i + 1))
done
# An interpreter that is missing means the suite (or command) never runs, and its 126/127 must not
# read as a base result. A missing first program is caught at the exec (execfail, below); what the
# exec cannot see is an env shebang whose program is not on PATH, since env itself starts fine.
# BOUNDARY (ludics-lite#459): the env forms read here are a fail-closed allowlist of two shapes,
#   #!<dir>/env <prog>                 (nothing after the program)
#   #!<dir>/env -S <prog> [args...]    (or -S<prog>: the split string's first word)
# where <prog> is a bare name or an absolute path, of the characters [A-Za-z0-9._+/-] only and not
# starting with `-`. Each is looked up below. Every other env form is NOT read and is left to the
# exec: another option before the program (-i, -u NAME, -v, --split-string=...), an assignment
# (PATH=... included: its search path is not this one), a relative program (it would be looked up
# from the caller's cwd, not the run's), a word with a quote, backslash, `$` or any other character
# (env -S's own quoting, escapes and ${VAR} expansion), and arguments after a plain `env <prog>`
# (Linux hands env "<prog> <args>" as ONE word). Such a suite runs; when it then exits 126 or 127
# the result line says its shebang was not checked, since that status may be env not finding its
# program rather than the base failing. (Before #459 the forms were walked one at a time, and each
# review round found one more.)
# check_interp <file> <name> <interp>: <interp> is the runner the file is started with (python3), or
# empty to read the file's own shebang.
ENV_UNCHECKED=
check_interp() {
  local file=$1 name=$2 interp=$3 shebang w where
  if [ -z "$interp" ]; then
    IFS= read -r shebang <"$file" || true
    case "$shebang" in
    '#!'*)
      # An array, not the positional parameters: those are the suite's arguments.
      set -f
      read -r -a sb <<<"${shebang#??}"
      set +f
      if [ "${#sb[@]}" -gt 0 ] && [ "${sb[0]##*/}" = env ]; then
        w=
        if [ "${#sb[@]}" -eq 2 ]; then
          case "${sb[1]}" in -S?*) w=${sb[1]#-S} ;; -*) ;; *) w=${sb[1]} ;; esac
        elif [ "${#sb[@]}" -ge 3 ]; then
          case "${sb[1]}" in -S) w=${sb[2]} ;; -S?*) w=${sb[1]#-S} ;; esac
        fi
        case "$w" in
        '' | -* | *[!A-Za-z0-9._+/-]*) w= ;;
        /*) ;;
        */*) w= ;;
        esac
        interp=$w
        [ -n "$w" ] || ENV_UNCHECKED="$name's shebang $(printf '%q' "$shebang") is an env form this helper does not check (run-against-base.sh, BOUNDARY), so a 126 or 127 may be env not finding its program -- the suite never ran -- rather than the base failing; read the output above"
      fi
      ;;
    esac
  fi
  # The hit must be absolute: the lookup runs from the caller's cwd and the run from the root of
  # the run's tree, so a relative PATH entry (an empty one included) names something else there,
  # or nothing. The search is `type -P`, the disk search env makes: a builtin's or function's name
  # is no program to env, and an absolute <prog> is found only as an executable file.
  # The interpreter is the environment's, not the code under test, so one on PATH inside this
  # checkout (a project's virtualenv, a local switch) is accepted: the live-checkout refusal is
  # the named program's (command mode, below), not its interpreter's.
  local hit=
  if [ -n "$interp" ]; then
    case "$interp" in
    /*) where="an executable file" ;;
    *) where="on PATH" ;;
    esac
    hit=$(type -P -- "$interp" 2>/dev/null) && [ -n "$hit" ] \
      || die "$name needs $interp, which is not $where here; it would never run"
  fi
  case "$hit" in
  */*) [ "${hit#/}" != "$hit" ] || die "$name needs $interp, found only as the relative $hit, which names something else from the run tree's root; it would not run as checked" ;;
  esac
}
# refuse_external_abs <abs-program> [args...]: in --command mode, an absolute executable outside
# this checkout (such as /bin/bash on macOS) is a common first-use mistake; refuse with 125 and
# print the corrected invocation (`env <path> ...`, or `sh -c` when the path holds `=`, which env
# reads as an assignment). Returns 0 for paths inside this checkout, missing paths, or
# non-executable files so the caller's `resolve` handles them as usual (#1296).
refuse_external_abs() {
  local prog=$1 cdir cabs f n fdir t shebang how
  local -a sb=() fixed=()
  shift
  physdir "$prog" || return 0
  cdir=$P_DIR
  cabs="$cdir/${prog##*/}"
  case "$cabs" in "$TOP"/*) return 0 ;; esac
  [ -f "$prog" ] && [ -x "$prog" ] || return 0
  f=$prog
  n=0
  while [ -L "$f" ]; do
    [ "$n" -lt 40 ] || die "--command: $(printf '%q' "$prog") is a symlink loop"
    physdir "$f" || die "--command: cannot resolve the directory of $(printf '%q' "$prog")"
    fdir=$P_DIR
    t=$(readlink -n "$f" && printf x) || die "--command: cannot read the symlink $(printf '%q' "$f")"
    t=${t%x}
    case "$t" in /*) f=$t ;; *) f="$fdir/$t" ;; esac
    n=$((n + 1))
  done
  physdir "$f" || die "--command: cannot resolve the directory of $(printf '%q' "$prog")"
  fdir=$P_DIR
  case "$fdir/" in
  "$TOP"/*)
    die "--command: $(printf '%q' "$prog") is a symlink into this checkout ($TOP), so running it externally would run the live working tree's copy; name the checkout file by its path"
    ;;
  esac
  # Check any direct shebang interpreter (including the path to `env` itself): wrapping the script
  # in `env <script>` would otherwise turn a missing interpreter into env's exit 127.
  IFS= read -r shebang <"$prog" || true
  case "$shebang" in
  '#!'*)
    set -f
    read -r -a sb <<<"${shebang#??}"
    set +f
    [ "${#sb[@]}" -gt 0 ] \
      || die "--command: $(printf '%q' "$prog") has an empty shebang; it would never run"
    case "${sb[0]}" in
    /*)
      { [ -f "${sb[0]}" ] && [ -x "${sb[0]}" ]; } \
        || die "--command: $(printf '%q' "$prog") needs $(printf '%q' "${sb[0]}"), which is not an executable file here; it would never run"
      ;;
    *)
      die "--command: $(printf '%q' "$prog") has a relative shebang interpreter ($(printf '%q' "${sb[0]}")), which names something else from the run tree's root; it would not run as checked"
      ;;
    esac
    ;;
  esac
  check_interp "$prog" "$prog" ""
  case "$prog" in
  *=*)
    # shellcheck disable=SC2016 # literal command shown to the caller
    fixed=("$SELF" --command ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} -- sh -c 'exec "$@"' sh "$prog" ${@+"$@"})
    how="through sh (env would read '=' as an assignment)"
    ;;
  *)
    fixed=("$SELF" --command ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} -- env "$prog" ${@+"$@"})
    how="through env (or by bare name on PATH)"
    ;;
  esac
  die "--command: $(printf '%q' "$prog") is not inside this checkout ($TOP); in --command mode a program with a / names a file of this checkout -- to run an external program, run it $how: $(shell_join "${fixed[@]}")"
}
# refuse_live_words [word...]: dies for the first word that is A LIVE PATH (header). The system's realpath, not
# one that PATH finds first, since macOS's own gives each name as its directory has it, whatever case the word
# has. Git is asked of that one name; its answer, and not the name, is printed: it may keep the same letters in
# another Unicode form. The empty name after git's says that git did not fail.
refuse_live_words() {
  local word path top real file got
  for word in "$@"; do
    path=$word
    [ "${path#/}" != "$path" ] || path=${word#*=}
    [ "${path#/}" != "$path" ] && [ -f "$path" ] || continue
    real=$(/bin/realpath "$path" && printf x) && top=$(/bin/realpath "$TOP" && printf x) \
      || die "/bin/realpath cannot resolve $(printf '%q' "$path") or $(printf '%q' "$TOP"), to tell whether the one is a tracked file of the other"
    real=${real%$'\nx'}
    top=${top%$'\nx'}
    file=${real#"$top"/}
    [ "$file" != "$real" ] || continue
    IFS= read -r -d '' got < <(GIT_LITERAL_PATHSPECS=0 GIT_ICASE_PATHSPECS=0 git -C "$TOP" ls-files -z -- ":(literal)$file" && printf '\0') \
      || die "cannot ask git whether $(printf '%q' "$path") is a tracked file of $(printf '%q' "$TOP")"
    # Git may also give a name below this file, which the index still has as a directory: that is no file here.
    [ -f "$TOP/$got" ] || continue
    file=$got
    # A whole word that would begin with `-` would be read as an option.
    [ "$path" != "$word" ] || [ "${file#-}" = "$file" ] || file=./$file
    die "the argument $(printf '%q' "$word") is a tracked file of this checkout ($(printf '%q' "$TOP")), so the run would read the live working tree's copy, not its own tree's; spell it from the root of the checkout: $(printf '%q' "${word%"$path"}$file") (where the working tree's version is meant, --also $(printf '%q' "$TOP/$got") carries it there)"
  done
}
# RUN: the words before the suite's own arguments (RUN_SHOWN, when set, how the run names them).
# A `lib/` module's runner is settled once the base worktree exists (it is the base's scripts/py,
# when the base has one), so `interp` is left empty for it and its shebang is not read.
module=
RUN_SHOWN=
runner=
CMD_PATH=
if [ -n "$CMD_MODE" ]; then
  # The program's two forms (see the header); its file, when it has one, is checked once the run's
  # tree exists, since that copy is the one that runs.
  case "$cmd_word" in /*) refuse_external_abs "$cmd_word" ${@+"$@"} ;; esac
  case "$cmd_word" in
  */*)
    resolve "$cmd_word"
    rel=$R_REL
    CMD_PATH=1
    RUN=("./$rel")
    ;;
  '') die "--command: the program is an empty word" ;;
  *)
    # The exec runs the file PATH holds for the name -- never a builtin, whatever the name -- so
    # that file is what is checked (`type -P`: the disk search even for a builtin's name). It must
    # be found through an absolute entry: the command runs from the run tree's root, where a
    # relative one names something else, or nothing. It must not be in this checkout: that is the
    # live working tree's copy, which a base control must never run (name it by its path, and the
    # run tree's copy runs). A script then gets the suite's interpreter check: an env shebang
    # whose program is missing starts env fine, and its 127 would read as the base failing.
    found=$(type -P -- "$cmd_word" 2>/dev/null) && [ -n "$found" ] \
      || die "--command: $(printf '%q' "$cmd_word") is not a program on PATH here; it would never run"
    case "$found" in
    /*) ;;
    *) die "--command: $(printf '%q' "$cmd_word") is found through a relative PATH entry ($(printf '%q' "$found")), which names something else from the run tree's root; name the program by a path" ;;
    esac
    # Where it really is: a symlink on PATH is followed to its file (bounded), whose directory is
    # resolved physically.
    f=$found
    n=0
    while [ -L "$f" ]; do
      [ "$n" -lt 40 ] || die "--command: $(printf '%q' "$found") is a symlink loop"
      t=$(readlink "$f") || die "--command: cannot read the symlink $(printf '%q' "$f")"
      case "$t" in /*) f=$t ;; *) f="${f%/*}/$t" ;; esac
      n=$((n + 1))
    done
    fdir=$(CDPATH= cd "${f%/*}/" && pwd -P) \
      || die "--command: cannot resolve the directory of $(printf '%q' "$found")"
    case "$fdir/" in
    "$TOP"/*) die "--command: $(printf '%q' "$cmd_word") is found on PATH inside this checkout ($(printf '%q' "$found")), so it would run the live working tree's copy, not the run tree's; name it by its path" ;;
    esac
    rel=$cmd_word
    RUN=("$cmd_word")
    [ ! -f "$found" ] || check_interp "$found" "$cmd_word" ""
    ;;
  esac
else
  resolve "$suite_arg"
  suite_abs=$R_ABS
  rel=$R_REL
  case "$rel" in
  lib/*.py)
    module=${rel#lib/}
    module=${module%.py}
    # Every dotted component an identifier: anything else is a name `-m unittest` cannot import
    # (nor `unittest discover` find), and would fail on the base for that reason alone.
    case "/$module/" in
    *[!A-Za-z0-9_/]* | *//* | */[0-9]*)
      die "$rel is not an importable module path under lib/, so unittest cannot run it"
      ;;
    esac
    # ...and a file CI's `unittest discover -s lib -t lib -p 'test_*.py'` reaches: a `test_*.py`
    # name, in packages all the way down (discovery does not enter a directory without an
    # `__init__.py`). A file it never reaches is no CI suite, and its result on the base would be
    # about a test CI never runs. The shape is the working tree's: that is the tree CI will judge.
    case "${rel##*/}" in
    test_*.py) ;;
    *) die "$rel is not named test_*.py, so CI's unittest discovery never runs it" ;;
    esac
    pkg=${rel%/*}
    while [ "$pkg" != lib ]; do
      [ -f "$TOP/$pkg/__init__.py" ] \
        || die "$pkg has no __init__.py, so CI's unittest discovery never reaches $rel"
      pkg=${pkg%/*}
    done
    module=${module//\//.}
    ;;
  *.py)
    runner=python3
    RUN=(python3 "./$rel")
    ;;
  *)
    [ -x "$suite_abs" ] || die "$rel is not executable (chmod +x it, as the mode rule asks)"
    RUN=("./$rel")
    ;;
  esac
  [ -n "$module" ] || check_interp "$suite_abs" "$rel" "$runner"
  # cmd_run: the program and its first words by which the command form runs this suite.
  if [ -n "$module" ] && [ -f "$TOP/scripts/py" ] && [ -x "$TOP/scripts/py" ]; then
    cmd_run=("$TOP/scripts/py" -m unittest "$module")
  elif [ -n "$module" ] || [ -n "$runner" ]; then
    cmd_run=(python3 "./$rel")
  else
    case "$suite_arg" in
    */*) cmd_run=("$suite_arg") ;;
    *) cmd_run=("./$suite_arg") ;;
    esac
  fi
  if [ "${#moved[@]}" -gt 0 ]; then
    # A command is printed only where moving the option is all there is to do: these words then stay the suite's
    # arguments, which a mutant's `args` replace. In the command form they would replace the suite too.
    said="${moved[0]} stands among the suite's arguments, so it would be an argument of $(printf '%q' "$rel") and no option of the helper"
    [ "$1" != -- ] \
      || die "$said: drop the \`--\`, which the suite form has not, and put ${moved[0]} and its file right after the suite path; a word of the suite's own that is spelled like an option of the helper goes in the \`args\` of a spec's mutant"
    # --jobs, --red and --build-failed take a batch, so that command is one for neither.
    if [ -z "$MUTANTS_FILE" ] && [ "${#LEAD[@]}" -eq 0 ] && [ $((${#RED_ARGS[@]} + ${#BUILD_ARGS[@]})) -eq 0 ]; then
      verbatim=("$SELF" --command ${OPTS[@]+"${OPTS[@]}"} --also "$suite_arg" -- "${cmd_run[@]}" "$@")
      other="for a suite that takes ${moved[0]} itself: $(shell_join "${verbatim[@]}")"
    else
      other="for a suite that takes ${moved[0]} itself, give it in the \`args\` of a spec's mutant"
    fi
    fixed=("$SELF" ${LEAD[@]+"${LEAD[@]}"} "$suite_arg" ${OPTS[@]+"${OPTS[@]}"} "${moved[@]}" "${kept[@]}")
    die "$said; put it right after the suite path (every other word stays the suite's): $(shell_join "${fixed[@]}") (or, $other)"
  fi
  # In the suite form there is no `--` separator (`--` belongs in `--command [options] -- ...`):
  # the first non-option word ends the helper's options, and every word from it on goes to the
  # suite. A leading bare `--` handed to unittest or a shell suite exits nonzero while testing
  # nothing -- which looks like a passing negative control (#1296, #1338). Refuse with 125 and
  # print the corrected command without the leading `--` (plus `--command` to pass a literal `--`
  # or a helper option name verbatim).
  if [ "$SUITE_WORDS" -eq 0 ] && [ $# -gt 0 ] && [ "$1" = -- ]; then
    orig_args=("$@")
    while [ $# -gt 0 ] && [ "$1" = -- ]; do shift; done
    case "${1-}" in
    --base | --also | --mutate | --revert | --timeout | --tally | --mutants | --check-mutants | --red | --build-failed)
      # Dropping `--` would let the helper consume the suite's own leading option; use --command
      # to pass it verbatim (with $TOP/scripts/py so lib/ commands work from any subdirectory).
      fixed=("$SELF" --command ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} --also "$suite_arg" -- "${cmd_run[@]}" ${@+"$@"})
      if [ -z "$module" ]; then
        verbatim=("$SELF" --command ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} --also "$suite_arg" -- "${cmd_run[@]}" "${orig_args[@]}")
        die "in the suite form, there is no \`--\` before a suite's arguments (\`--\` belongs in \`--command [options] -- <program> [args...]\`), and $(printf '%q' "$1") is a helper option name -- use --command to pass it to $(printf '%q' "$rel") verbatim (or place helper options directly after the suite path): $(shell_join "${fixed[@]}") (or with the literal \`--\` preserved: $(shell_join "${verbatim[@]}"))"
      fi
      die "in the suite form, there is no \`--\` before a suite's arguments (\`--\` belongs in \`--command [options] -- <program> [args...]\`), and $(printf '%q' "$1") is a helper option name -- use --command to pass it to $(printf '%q' "$rel") verbatim (or place helper options directly after the suite path): $(shell_join "${fixed[@]}")"
      ;;
    *)
      fixed=("$SELF" ${LEAD[@]+"${LEAD[@]}"} "$suite_arg" ${OPTS[@]+"${OPTS[@]}"} ${@+"$@"})
      if [ -z "$module" ]; then
        verbatim=("$SELF" --command ${LEAD[@]+"${LEAD[@]}"} ${OPTS[@]+"${OPTS[@]}"} --also "$suite_arg" -- "${cmd_run[@]}" "${orig_args[@]}")
        die "in the suite form, there is no \`--\` before a suite's arguments (\`--\` belongs in \`--command [options] -- <program> [args...]\`; the first non-option word ends the helper's options, so \`--\` would go straight to $(printf '%q' "$rel")); drop the \`--\`: $(shell_join "${fixed[@]}") (or to pass a literal \`--\` to $(printf '%q' "$rel") verbatim: $(shell_join "${verbatim[@]}"))"
      fi
      die "in the suite form, there is no \`--\` before a suite's arguments (\`--\` belongs in \`--command [options] -- <program> [args...]\`; the first non-option word ends the helper's options, so \`--\` would go straight to $(printf '%q' "$rel")); drop the \`--\`: $(shell_join "${fixed[@]}")"
      ;;
    esac
  fi
fi
# A batch's own run is not looked at: the batch has read its words.
[ "$SUITE_WORDS" -gt 0 ] || refuse_live_words "$@"
# A batch's heading, and THE CLOSING LINE, name the checkout's commit in full, and whether everything in it was
# committed as the run started: untracked files count, whatever status.showUntrackedFiles says, and a status git
# cannot read is never called clean. BOUNDARY: an edit made while it runs is the caller's own
# affair, and an ignored file carried with --also is not in git's listing.
if [ -z "$BATCH_RUN$CHECK_ONLY" ]; then
  tree="HEAD $(git -C "$TOP" rev-parse --verify --quiet HEAD || echo none)"
  # Git only warns, and exits 0, when it cannot list a directory, so anything it says on stderr, caught
  # here beside this shell's own one word, is a status not read.
  state=$({
    dirt=$(git -C "$TOP" status --porcelain --untracked-files=all --ignore-submodules=none) || echo "git status failed"
    [ -z "$dirt" ] || echo dirty
  } 2>&1)
  case "$state" in
  '') tree="$tree, clean" ;;
  dirty) tree="$tree with uncommitted changes" ;;
  *)
    printf '%s\n' "$state" >&2
    tree="$tree, its status unreadable"
    ;;
  esac
fi
SNAPSHOT=
SNAP_NOTE=
if [ -z "$base" ] && { [ $((${#MUT_REL[@]} + ${#REV_ARGS[@]})) -gt 0 ] || [ -n "$MUTANTS_FILE" ]; }; then
  SNAPSHOT=1
  # A mutant (or a revert) is of the change: the throwaway worktree is the working tree as it
  # stands, tracked files staged or not, and HEAD when nothing differs from it. `git stash create` writes the
  # commit object and nothing else -- no ref, no reflog, no change to the tree -- and is given an
  # identity of its own, since a runner with no user.name would otherwise refuse to write it.
  sha=$(git -C "$TOP" -c user.name=run-against-base -c user.email=run-against-base@invalid \
    stash create 2>/dev/null) || die "could not snapshot the working tree"
  head=$(git -C "$TOP" rev-parse --verify --quiet 'HEAD^{commit}') \
    || die "the working tree has no commit to snapshot"
  if [ -n "$sha" ]; then
    SNAP_NOTE="the working tree is HEAD $(git -C "$TOP" rev-parse --short "$head") with uncommitted tracked edits"
  else
    sha=$head
    SNAP_NOTE="the working tree is HEAD $(git -C "$TOP" rev-parse --short "$head"), with no uncommitted tracked edits"
  fi
  # A revert's commit must be in the history the run starts from: HEAD's, since the snapshot
  # commit's first parent is HEAD.
  start=$head
  base="the working tree"
  ran_on="$sha (HEAD, with no uncommitted tracked edits)"
  [ "$sha" = "$head" ] || ran_on="$sha (a snapshot of HEAD with its uncommitted tracked edits)"
else
  base=${base:-origin/main}
  sha=$(git -C "$TOP" rev-parse --verify --quiet "$base^{commit}") || die "no such commit: $base"
  start=$sha
  ran_on="$sha (base $(printf '%q' "$base"))"
fi

# --revert, checked whole before anything is allocated (the patches are written once the scratch
# exists). The diff is the commit's own, against its only parent, with every setting that could
# change its text pinned: no external diff or textconv, no colour, no renames (an add and a delete
# reverse exactly), paths from the root with the usual a/ b/ prefixes, three lines of context, full
# blob names for binary hunks. It runs from the caller's cwd, so <path> is cwd-relative as every
# path option is, and literal (GIT_LITERAL_PATHSPECS), so no glob or pathspec magic selects more.
REV_SHA=()
REV_PARENT=()
revert_diff() { # <parent> <commit> <path> [diff options...]
  local p=$1 c=$2 path=$3
  shift 3
  GIT_LITERAL_PATHSPECS=1 git diff --no-ext-diff --no-textconv --no-color --no-renames --no-relative \
    "$@" "$p" "$c" -- "$path"
}
i=0
while [ "$i" -lt "${#REV_ARGS[@]}" ]; do
  r=${REV_ARGS[$i]}
  rp=${REV_PATHS[$i]}
  c=$(git -C "$TOP" rev-parse --verify --quiet "$r^{commit}") || die "--revert: no such commit: $(printf '%q' "$r")"
  git -C "$TOP" rev-parse --verify --quiet "$c^2" >/dev/null \
    && die "--revert: $(printf '%q' "$r") is a merge commit; name the commit that made the change"
  p=$(git -C "$TOP" rev-parse --verify --quiet "$c^1") \
    || die "--revert: $(printf '%q' "$r") is a root commit, with no parent to revert to"
  git -C "$TOP" merge-base --is-ancestor "$c" "$start" \
    || die "--revert: $(printf '%q' "$r") is not in the history of $base, so there is nothing of it to undo there"
  [ -n "$rp" ] || die "--revert: the path is an empty word (\`.\` at the root names the whole commit)"
  raw=$(revert_diff "$p" "$c" "$rp" --raw) || die "--revert: git diff refused $(printf '%q' "$rp")"
  [ -n "$raw" ] || die "--revert: $(printf '%q' "$r") changes nothing under $(printf '%q' "$rp")"
  # Regular files only, on both sides (000000 is the side where the file is absent): a symlink or a
  # submodule entry is not something `git apply` writes into a checkout the way it was.
  printf '%s\n' "$raw" | awk '$1 !~ /^:(000000|100644|100755)$/ || $2 !~ /^(000000|100644|100755)$/ { bad = 1 } END { exit bad }' \
    || die "--revert: $(printf '%q' "$r") changes a symlink or a submodule under $(printf '%q' "$rp"); only regular files are reverted"
  # A later commit may have made a directory above a reverted file a submodule: the worktree holds
  # it as an empty directory, and the reverse patch would write the old file into it -- a tree
  # that is neither the change nor its undoing. Each file's ancestors are read in the run's tree.
  while IFS= read -r -d '' f; do
    anc=$f
    while case "$anc" in */*) true ;; *) false ;; esac do
      anc=${anc%/*}
      case "$(GIT_LITERAL_PATHSPECS=1 git -C "$TOP" ls-tree "$sha" -- "$anc" 2>/dev/null)" in
      160000\ *) die "--revert: $(printf '%q' "$f") is below $(printf '%q' "$anc"), a submodule in $base; the revert would write into it" ;;
      esac
    done
  done < <(revert_diff "$p" "$c" "$rp" --name-only -z)
  REV_SHA+=("$c")
  REV_PARENT+=("$p")
  i=$((i + 1))
done

# --mutants, read whole and every line checked before anything is allocated (the header's MUTANT
# BATCH): a bad line 12 is refused now, not after eleven suite runs. What is left to the runs
# themselves is what only the run's tree can tell: a mutation that changes nothing there, or a
# file the tree does not hold.
BM_ARG=()
BM_EXPR=()
BM_NAME=()
BM_SPEC=
if [ -n "$MUTANTS_FILE" ]; then
  { [ -f "$MUTANTS_FILE" ] && [ -r "$MUTANTS_FILE" ]; } \
    || die "--mutants: $(printf '%q' "$MUTANTS_FILE") is not a readable file"
  case "$MUTANTS_FILE" in *.toml) BM_SPEC=1 ;; esac
  n=0
  while [ -z "$BM_SPEC" ] && { IFS= read -r line || [ -n "$line" ]; }; do
    n=$((n + 1))
    DIE_CTX="--mutants line $n: "
    case "$line" in *$'\r'*) die "it holds a carriage return (a CRLF file?), which sed would read as part of the expression" ;; esac
    line=${line#"${line%%[![:blank:]]*}"}
    case "$line" in '' | '#'*) continue ;; esac
    f=${line%%[[:blank:]]*}
    e=${line#"$f"}
    e=${e#"${e%%[![:blank:]]*}"}
    if [ -z "$e" ]; then
      # Only the wording of this refusal: a check of its own would refuse some valid sed line.
      [ "$f" != '[[mutant]]' ] || die "it reads as a TOML spec's [[mutant]], and a TOML spec must be named *.toml"
      die "$(printf '%q' "$f") has no sed expression after it"
    fi
    resolve "$f"
    sed -e "$e" </dev/null >/dev/null 2>&1 || die "sed refuses the expression $(printf '%q' "$e")"
    BM_ARG+=("$f")
    BM_EXPR+=("$e")
    BM_NAME+=("$R_REL: $e")
  done <"$MUTANTS_FILE"
  DIE_CTX=
  [ -n "$BM_SPEC" ] || [ "${#BM_ARG[@]}" -gt 0 ] || die "--mutants: $(printf '%q' "$MUTANTS_FILE") lists no mutant"
fi

# The warning (ludics-lite#501): a plain base run whose carried files are every file the branch
# changes is the branch's own run. Path sets only, read NUL-delimited: tracked changes of the
# working tree against the merge base, and untracked files that are not ignored. The first change
# not carried ends the check; no merge base, or no change at all, warns of nothing.
CARRIED_WARN=
if [ -z "$SNAPSHOT" ] && [ -z "$MUTANTS_FILE$MUTANT_K" ] && [ $((${#MUT_REL[@]} + ${#REV_ARGS[@]})) -eq 0 ] \
  && mb=$(git -C "$TOP" merge-base "$sha" HEAD 2>/dev/null); then
  carried() { # <path>: is it the suite or an --also file?
    local j=0
    [ -z "$CMD_MODE" ] && [ "$1" = "$rel" ] && return 0
    while [ "$j" -lt "${#ALSO_REL[@]}" ]; do
      [ "$1" = "${ALSO_REL[$j]}" ] && return 0
      j=$((j + 1))
    done
    return 1
  }
  any=
  CARRIED_WARN=1
  while IFS= read -r -d '' f; do
    any=1
    carried "$f" || {
      CARRIED_WARN=
      break
    }
  done < <(
    git -C "$TOP" diff --name-only -z --no-renames --no-relative "$mb" -- 2>/dev/null
    git -C "$TOP" ls-files -z -o --exclude-standard --full-name 2>/dev/null
  )
  [ -n "$any" ] || CARRIED_WARN=
fi

# Whole seconds, checked before anything is allocated: the cleanup does integer arithmetic on it,
# and an expansion error inside the EXIT trap would leave the suite and its worktree behind.
GRACE=${RUN_AGAINST_BASE_GRACE:-5}
case "$GRACE" in '' | *[!0-9]*) die "RUN_AGAINST_BASE_GRACE must be whole seconds: $GRACE" ;; esac
GRACE=$((10#$GRACE))
# TEE_DRAIN: how long tee gets to see EOF once the suite's group is stopped (below), validated here
# with the grace. RUN_AGAINST_BASE_TEE_DRAIN overrides the 30s; a test lowers it.
TEE_DRAIN=${RUN_AGAINST_BASE_TEE_DRAIN:-30}
case "$TEE_DRAIN" in '' | *[!0-9]*) die "RUN_AGAINST_BASE_TEE_DRAIN must be whole seconds: $TEE_DRAIN" ;; esac
TEE_DRAIN=$((10#$TEE_DRAIN))
# CAP_FLOOR: the least cap of a spec's mutant (THE CAP): a mutant may well wait out a time limit of
# the test's own, which a fast suite's multiple would not cover. A test lowers it.
CAP_FLOOR=${RUN_AGAINST_BASE_CAP_FLOOR:-60}
case "$CAP_FLOOR" in '' | *[!0-9]*) die "RUN_AGAINST_BASE_CAP_FLOOR must be whole seconds: $CAP_FLOOR" ;; esac
CAP_FLOOR=$((10#$CAP_FLOOR))
# MUTANT: a run whose code under test is broken on purpose: a spec's run with no mutant is one too, so
# that it is made as its mutants are, and shows whether the suite fits their limit.
MUTANT=
[ -z "$MUTANT_K$MUTANTS_FILE" ] && [ "${#MUT_REL[@]}" -eq 0 ] || MUTANT=1
MEMORY=${RUN_AGAINST_BASE_MEMORY:-$([ -z "$MUTANT" ] && echo 0 || echo 8192)}
case "$MEMORY" in *[!0-9]*) die "RUN_AGAINST_BASE_MEMORY must be whole MiB: $MEMORY" ;; esac
MEMORY=$((10#$MEMORY))
[ "$BM_JOBS" = 1 ] || [ "$MEMORY" -gt 0 ] \
  || die "--jobs $BM_JOBS needs a memory limit for each mutant, and RUN_AGAINST_BASE_MEMORY=0 sets none"

# The cleanup is armed before the scratch directory exists, so no signal can land between the
# allocation and the trap; until SCRATCH is set it has nothing to do.
SCRATCH=
SUITE_TMP=
WT=
ADMIN=
child=
HELD_PIDS=
KILLED=
UNREAD=
stopped= # the status of a run the helper stopped: 124 or 123
teepid=
inner_pids=() # by the mutant's number: the runs of a batch now going
INNER_LEAK=
# live PID: whether that process is still running. An exited child of this shell stays a zombie until it
# is waited for, and kill -0 still reaches a zombie, so the state is read instead.
live() {
  case $(ps -o stat= -p "$1" 2>/dev/null) in '' | Z*) return 1 ;; esac
}
# sample: reads the suite's processes, its group and every descendant of one in it, zombies aside:
# LEADER, 1 while the suite itself runs; MEMBERS, how many are in the group; HELD, the KiB they all
# hold; HELD_PIDS. False when the process table could not be read, which says nothing about them.
sample() {
  local seen
  # ps-pipe-ok: awk reads to its END; only its -v operand expands
  seen=$(ps -A -o pid=,ppid=,pgid=,stat=,rss= 2>/dev/null | awk -v c="$child" '
    { parent[$1] = $2; group[$1] = $3; stat[$1] = $4; rss[$1] = $5 }
    END {
      if (NR == 0) exit 1
      for (p in group) if (p == c || group[p] == c) ours[p] = 1
      do {
        more = 0
        for (p in parent) if (!(p in ours) && (parent[p] in ours)) more = ours[p] = 1
      } while (more)
      for (p in ours) {
        if (stat[p] ~ /^Z/) continue
        if (p == c) leader = 1
        if (group[p] == c) members++
        kb += rss[p]
        pids = pids " " p
      }
      printf "%d %d %.0f%s\n", leader, members, kb, pids
    }') || return 1
  # Split without a here-string, which writes to TMPDIR: a mutant may have filled it, or taken it away.
  # shellcheck disable=SC2086 # numbers, one word each
  set -- $seen
  LEADER=$1 MEMBERS=$2 HELD=$3
  shift 3
  HELD_PIDS=$*
}
# watch_for leader|group [SECONDS]: polls until the suite itself, or the last of its group, is gone; false
# when that takes longer than SECONDS. The one place that says what a reading means (#2108): a good one
# is held against the memory limit first, then asked for the end, then the deadline; a failed one is
# never an end. A run over the limit (`stopped`), or one that could not be read while there was a limit
# to keep (UNREAD), gets KILL at once: a TERM would leave what is growing the grace to fill the box in.
watch_for() {
  local i=0 unread=0 late left
  while :; do
    late=
    [ -z "${2-}" ] || [ "$i" -lt $(($2 * 5)) ] || late=1
    if sample; then
      unread=0
      if [ "$MEMORY" -gt 0 ] && [ "$HELD" -gt $((MEMORY * 1024)) ]; then
        stopped=123
        kill_all
        return 0
      fi
      if [ "$1" = leader ]; then left=$LEADER; else left=$MEMBERS; fi
      [ "$left" -gt 0 ] || return 0
      [ -z "$late" ] || return 1
    elif [ "$1$MEMORY" = group0 ]; then
      [ -z "$late" ] || return 1
    else
      unread=$((unread + 1))
      if [ -n "$late" ] || [ "$unread" -ge 25 ]; then
        UNREAD=1
        kill_all
        return 0
      fi
    fi
    sleep 0.2
    i=$((i + 1))
  done
}
kill_all() { # the group, and all that the last good sample saw
  KILLED=1
  # shellcheck disable=SC2086 # one pid per word
  kill -KILL -- "-$child" $HELD_PIDS 2>/dev/null
}
over_said() {
  printf '%s' "stopped at its memory limit: its processes held $((HELD / 1024)) MiB, over the $MEMORY MiB allowed (RUN_AGAINST_BASE_MEMORY sets another limit, 0 none)"
}
# gone PID SECONDS: true once it is no longer live, polling for at most SECONDS -- no wait here is
# unbounded, since a process that ignores TERM or an orphan holding the fifo would otherwise hold the
# helper, and the worktree, forever.
gone() {
  local i=0 limit=$2
  while live "$1"; do
    [ "$i" -ge $((limit * 10)) ] && return 1
    sleep 0.1
    i=$((i + 1))
  done
}
# TEE_DRAIN (default 30s): how long tee gets to see EOF once the suite's group is stopped. Not the
# suite's grace, which may be 0 or 1: a tee that needs a moment on a loaded box is not a failed
# capture (a macOS CI runner took over a second). Past it, a process that escaped the group still
# holds the fifo, or tee itself is stuck, and the refusal names what tee was waiting on.
# drain_tee SECONDS: true once tee is gone, polling as `gone` does, for at most SECONDS. While tee
# is still live, from its first second on and once a second, the fifo is opened read-write and
# closed again (`: <>`, an open that never blocks on a fifo). That is the cure for ludics#479: the
# macOS kernel can lose the EOF of a fifo's last writer. Its reader has read every byte and then
# sleeps in read() with no writer left anywhere -- the CI sightings' `tee is [... S< tee ...]; the
# fifo is also open in [nothing else]` -- and on mac-studio (Darwin 27.2) a bare perl reader and
# writer did it 25 times in 350000 runs. One write-open and close is a new last-writer close: each
# of the 6 stuck readers that got one saw its EOF at once. It cannot end a capture early: a writer
# that escaped the group holds the fifo open across it, and tee goes on waiting for that one.
drain_tee() {
  local i=0 limit=$1
  while live "$teepid"; do
    [ "$i" -ge $((limit * 10)) ] && return 1
    if [ "$i" -gt 0 ] && [ $((i % 10)) -eq 0 ] && [ -p "$SCRATCH/fifo" ]; then
      { : <>"$SCRATCH/fifo"; } 2>/dev/null
    fi
    sleep 0.1
    i=$((i + 1))
  done
}
# fifo_holders: what a tee that never saw EOF was waiting on, for the line that reports it
# (ludics-lite#479): tee's own state, then every other process that still has the fifo open, with
# its parent and process group. BOUNDARY: the holders are this user's processes whose open files
# `lsof` lists by the fifo's path (macOS lsof cannot search for a fifo by path, so the user's open
# files are listed and matched by name; another user's are not readable without root), else, with
# no lsof, `fuser` on the path (pids only), else nobody, and the line says so. Each holder is then
# one `ps` line, so one that exits in between is simply missing. It is a diagnostic only: the run
# is refused either way, and nothing here decides anything.
fifo_holders() {
  local f="$SCRATCH/fifo" pids= p line out= none=
  if command -v lsof >/dev/null 2>&1; then
    pids=$(lsof -w -n -P -a -u "$(id -u)" -F pn 2>/dev/null \
      | awk -v f="$f" '/^p/ { p = substr($0, 2) } /^n/ && substr($0, 2) == f { print p }' | sort -u)
  elif command -v fuser >/dev/null 2>&1; then
    pids=$(fuser "$f" 2>/dev/null)
  else
    none="no lsof or fuser here to name them"
  fi
  for p in $pids; do
    p=${p%%[!0-9]*}
    [ -n "$p" ] && [ "$p" != "$teepid" ] || continue
    line=$(ps -o pid=,ppid=,pgid=,stat=,command= -p "$p" 2>/dev/null) || continue
    out="$out${out:+; }${line#"${line%%[! ]*}"}"
  done
  printf '%s' "tee is [$(ps -o pid=,stat=,command= -p "$teepid" 2>/dev/null | sed 's/^ *//')]; the fifo is also open in [${none:-${out:-nothing else}}]" # ps-pipe-ok: ps -p prints one process, a line the pipe buffer holds whole
}
# stop_group: the suite runs as the leader of its own process group, so this reaches whatever it
# left behind in that group as well -- a background child that outlived it, one that ignores
# TERM -- and none of it keeps running in (or writing to) a worktree about to be removed. The
# grace is the GROUP's, not the leader's: a leader that has already exited must not cut short a
# background child's own TERM cleanup. A descendant that leaves the group (`setsid`, its own
# `set -m` job) has left what this helper owns; the suite that starts one stops it.
stop_group() {
  if [ -z "$KILLED" ]; then
    kill -TERM -- "-$child" 2>/dev/null
    watch_for group "$GRACE" || kill -KILL -- "-$child" 2>/dev/null
  fi
  wait "$child" 2>/dev/null
  return 0
}
# stop_inner: each of a batch's runs now going is this helper again, with a cleanup of its own (its suite's
# group, its capture, its worktree), so it gets TERM and the time that cleanup takes -- the grace,
# the drain, and a margin for the worktree's removal -- before KILL, which would leave its worktree.
stop_inner() {
  local pid end left
  kill -TERM "${inner_pids[@]}" 2>/dev/null
  end=$((SECONDS + GRACE + TEE_DRAIN + 30))
  for pid in "${inner_pids[@]}"; do
    left=$((end - SECONDS))
    [ "$left" -ge 0 ] || left=0
    if ! gone "$pid" "$left"; then
      kill -KILL "$pid" 2>/dev/null
      printf '%s\n' "run-against-base: the mutant run (pid $pid) did not stop after TERM; a run-against-base.* directory under $TMP_ROOT, and its worktree's registration, may be left behind" >&2
      INNER_LEAK=1
    fi
    wait "$pid" 2>/dev/null
  done
  inner_pids=()
}
# remove DIR: a suite can leave a directory it made unreadable, so the tree is given its owner's
# permissions back and tried again rather than leaked.
remove() {
  rm -rf "$1" 2>/dev/null || { chmod -R u+rwx "$1" 2>/dev/null; rm -rf "$1"; }
}
cleanup() {
  # A second INT/TERM/HUP while this runs must not cut it short: the trap's `exit` would leave
  # the EXIT trap before the worktree is removed.
  trap '' INT TERM HUP
  [ -n "$SCRATCH" ] || return 0
  [ "${#inner_pids[@]}" -gt 0 ] && stop_inner
  [ -n "$child" ] && stop_group
  if [ -n "$teepid" ] && ! drain_tee "$TEE_DRAIN"; then
    printf '%s\n' "run-against-base: the output capture never saw its end ($(fifo_holders))" >&2
    kill "$teepid" 2>/dev/null
  fi
  if [ -d "$WT" ]; then
    # --force twice: once for the copied suite (the checkout is dirty), again for a worktree the
    # suite locked, which a single --force refuses.
    git -C "$TOP" worktree remove --force --force "$WT" >/dev/null 2>&1
  fi
  remove "$SCRATCH"
  [ -z "$SUITE_TMP" ] || remove "$SUITE_TMP"
  # No `git worktree prune`: it has no path argument, and would also drop the registration of any
  # other worktree of this repository whose directory is missing just now. When `worktree remove`
  # did not take this one, its own administrative directory is removed, and nothing else.
  if [ -n "$ADMIN" ] && [ -d "$ADMIN" ] \
    && git -C "$TOP" worktree list --porcelain 2>/dev/null | grep -qxF "worktree $WT"; then
    rm -rf "$ADMIN"
  fi
  local leaked= dir
  if git -C "$TOP" worktree list --porcelain 2>/dev/null | grep -qxF "worktree $WT"; then
    printf '%s\n' "run-against-base: the worktree $WT is still registered; remove it by hand" >&2
    leaked=1
  fi
  for dir in "$SCRATCH" "$SUITE_TMP"; do
    [ -n "$dir" ] && [ -e "$dir" ] || continue
    printf '%s\n' "run-against-base: could not remove $dir; remove it by hand" >&2
    leaked=1
  done
  [ -z "$leaked$INNER_LEAK" ]
}
finish() {
  local status=$? made=
  # Left by this run, or by one of its batch's, once it had a tree.
  [ -z "$SCRATCH" ] || [ ! -e "$SCRATCH/made" ] || made=1
  cleanup || status=125
  [ -z "$made" ] || closing "$status"
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# WHERE (header). The root is resolved first and the scratch directory made under it, so SCRATCH is
# physical from its first assignment (a child of a physical path is physical) and no later line can
# overwrite it with an empty value the cleanup would then not know to remove.
where=${RUN_AGAINST_BASE_DIR:-}
if [ -z "$where" ]; then
  state=${XDG_STATE_HOME:-${HOME:+$HOME/.local/state}}
  [ -n "$state" ] || die "HOME and XDG_STATE_HOME are both unset: name a directory for the base tree in RUN_AGAINST_BASE_DIR"
  where=$state/run-against-base
fi
case "$where" in *$'\n'*) die "$(printf '%q' "$where") contains a newline; name another directory in RUN_AGAINST_BASE_DIR" ;; esac
mkdir -p -- "$where" || die "cannot make $(printf '%q' "$where") for the base tree; name another directory in RUN_AGAINST_BASE_DIR"
# $PWD is read inside the substitution, which would strip a newline the path ends in.
TMP_ROOT=$(CDPATH= cd -P -- "$where/" && [[ $PWD != *$'\n'* ]] && pwd -P) \
  || die "cannot use $(printf '%q' "$where") for the base tree: it cannot be entered, or its physical path contains a newline; name another directory in RUN_AGAINST_BASE_DIR"
# A live run's pid answers kill -0, so only a gone run's directory is named (a reused pid hides one).
for left in "$TMP_ROOT"/run-against-base.*; do
  left_pid=${left#"$TMP_ROOT"/run-against-base.}
  left_pid=${left_pid%%.*}
  case "$left_pid" in '' | *[!0-9]*) continue ;; esac
  [ -d "$left" ] && [ -O "$left" ] && ! kill -0 "$left_pid" 2>/dev/null || continue
  say "note: $(printf '%q' "$left") is left from a run that is gone (pid $left_pid); it may hold a whole build. Its suite may have outlived it: check that nothing runs there, then remove it by hand" >&2
done
SCRATCH=$(mktemp -d "$TMP_ROOT/run-against-base.$$.XXXXXX") \
  || die "cannot make a directory under $(printf '%q' "$TMP_ROOT") for the base tree; name another in RUN_AGAINST_BASE_DIR"
# Before git is run: under a umask of 0100 it would leave an unusable .git/worktrees in the checkout.
[ -x "$SCRATCH" ] || die "cannot enter the directory just made under $(printf '%q' "$TMP_ROOT") (umask $(umask))"
# The scratch directory's unique suffix is in the worktree's own name too: git names its administrative
# directory by that last component, and `git worktree add`s that run at once race for a shared one (#2027).
WT="$SCRATCH/base.${SCRATCH##*/run-against-base.}"

# batch_python: sets MUTANTS_PY, and `here`, the directory of this helper.
batch_python() {
  here=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd -P) || die "cannot find the directory of $0"
  MUTANTS_PY=$("$here/py" -c 'import sys; print(sys.executable)') \
    || die "a batch needs the Python that $here/py looks for (see above)"
}
# The mutant batch: one run of this helper per mutant, each with its own worktree and cleanup,
# from the one commit resolved above, with the --revert commits as resolved above too (a moving
# ref or a later commit reaches none of them; the carried files are each run's, see the header). Its output is shown live and kept for the report; the report is the header's BOUNDARY
# shape. The runs go in the background with signals deferred across the launch, as the suite's
# does below, so a TERM to this shell reaches the mutant run in flight (stop_inner) at once.
if [ -n "$MUTANTS_FILE" ] && [ -z "$CHECK_ONLY" ]; then
  common=(--base "$sha")
  [ -z "$TALLY" ] || common+=(--tally "$TALLY")
  i=0
  while [ "$i" -lt "${#ALSO_ARGS[@]}" ]; do
    common+=(--also "${ALSO_ARGS[$i]}")
    i=$((i + 1))
  done
  i=0
  while [ "$i" -lt "${#REV_ARGS[@]}" ]; do
    common+=(--revert "${REV_SHA[$i]}" "${REV_PATHS[$i]}")
    i=$((i + 1))
  done
  i=0
  while [ "$i" -lt "${#MUT_ARGS[@]}" ]; do
    common+=(--mutate "${MUT_ARGS[$i]}" "${MUT_EXPRS[$i]}")
    i=$((i + 1))
  done
  short=$(git -C "$TOP" rev-parse --short "$sha")
  if [ -n "$CMD_MODE" ]; then
    what="the command $(printf '%q ' "$cmd_word" "$@")"
    what=${what% }
  else
    what=$rel
  fi
  # The runs are this helper's copy as the batch started, not the file at $0: the brace group keeps
  # an edit landing mid-batch out of this shell, and the copy keeps it out of the later runs.
  # mutants.py, which reads a spec, applies it in each run and writes the report, is copied too.
  batch_python
  { cp -p "$0" "$SCRATCH/helper" && cp "$here/../lib/ludics/mutants.py" "$SCRATCH/mutants.py"; } \
    || die "cannot copy $0 and its lib/ludics/mutants.py for the batch's runs"
  if [ -n "$BM_SPEC" ]; then
    names=$(mutants "$SCRATCH" spec "$MUTANTS_FILE" "$TOP" "$@") \
      || die "--mutants: $(printf '%q' "$MUTANTS_FILE") is refused, and nothing ran:"$'\n'"$names"
    while IFS= read -r line; do BM_NAME+=("$line"); done <<<"$names"
  else
    mutants "$SCRATCH" lines "${BM_NAME[@]}" || die "cannot write the batch's plan"
  fi
  nm=${#BM_NAME[@]}
  # BM_LIST: for each mutant, the first one with the same suite arguments, by whose number that list's run
  # with no mutant, its cap (BM_CAP) and its words go. The words are in args.<number>, each ended by a NUL,
  # when any mutant of the spec has `args`; there is no such file otherwise, and the command line's are every run's.
  BM_LIST=()
  BM_CAP=()
  names=$(mutants "$SCRATCH" lists) || die "cannot read the batch's plan"
  while IFS= read -r line; do BM_LIST+=("$line"); done <<<"$names"
  # BM_FIRST: all the lists.
  BM_FIRST=()
  BM_ALL=()
  k=1
  while [ "$k" -le "$nm" ]; do
    [ "${BM_LIST[$((k - 1))]}" -ne "$k" ] || BM_FIRST+=("$k")
    BM_ALL+=("$k")
    k=$((k + 1))
  done
  for l in "${BM_FIRST[@]}"; do
    [ -e "$SCRATCH/args.$l" ] || continue
    words=()
    while IFS= read -r -d '' word; do words+=("$word"); done <"$SCRATCH/args.$l"
    DIE_CTX="--mutants: mutant [$l]: "
    refuse_live_words ${words[@]+"${words[@]}"}
  done
  DIE_CTX=
  [ ! -e "$SCRATCH/args.1" ] || [ -z "$CMD_MODE" ] || what="the command $(printf '%q' "$cmd_word")"
  say "batch: $nm mutant(s) of $what against $base ($short), one run each; the report follows the last"
  [ -z "$SNAP_NOTE" ] || say "batch: $SNAP_NOTE"
  # The whole suite for each mutant is seldom what was meant (#2238). What a command runs is not known here.
  if [ -z "$CMD_MODE" ]; then
    whole=
    n=0
    k=1
    while [ "$k" -le "$nm" ]; do
      f="$SCRATCH/args.${BM_LIST[$((k - 1))]}"
      if [ -e "$f" ]; then [ -s "$f" ]; else [ $# -gt 0 ]; fi || {
        whole="$whole [$k]"
        n=$((n + 1))
      }
      k=$((k + 1))
    done
    [ "$n" -lt "$nm" ] || whole=" every mutant"
    [ "$n" -eq 0 ] \
      || say "batch: with no suite arguments, the whole suite runs for$whole; to run some of its tests alone, name them after the suite path, or in the \`args\` of a spec's mutant"
  fi
  BM_AGAINST=
  if [ "${#LEAD[@]}" -gt 0 ]; then
    [ "$BM_JOBS" -le "$nm" ] || BM_JOBS=$nm
    BM_FIT=$BM_JOBS
    [ "$MEMORY" -eq 0 ] || BM_FIT=$(mutants "$SCRATCH" fit "$BM_JOBS" "$MEMORY") || die "cannot tell how many mutants fit this box's memory"
    [ "$BM_FIT" -gt 0 ] \
      || die "${LEAD[*]}: each mutant may hold $MEMORY MiB, which is more than this box's memory, so not one fits (RUN_AGAINST_BASE_MEMORY sets another limit)"
    [ "$BM_FIT" -eq "$BM_JOBS" ] \
      || say "batch: ${LEAD[*]} is lowered to $BM_FIT: each mutant may hold $MEMORY MiB, and no more of them fit this box's memory (RUN_AGAINST_BASE_MEMORY sets another limit)"
    BM_JOBS=$BM_FIT
    say "batch: up to $BM_JOBS mutant(s) at a time; each one's output is shown when it has ended"
    BM_AGAINST=$sha
    [ -z "$SNAPSHOT" ] || [ "$sha" = "$head" ] || BM_AGAINST="$head and uncommitted edits"
  fi
  BM_RC=()
  # run_of <k> <its list> [suite args...]: sets run, how many of its last words are the suite's (BM_WORDS), and
  # how a line names the list if there may be several (BM_SHOWN).
  run_of() {
    local k=$1 l=$2 word
    shift 2
    BM_SHOWN=
    if [ -e "$SCRATCH/args.$l" ]; then
      set --
      while IFS= read -r -d '' word; do set -- "$@" "$word"; done <"$SCRATCH/args.$l" || die "cannot read mutant [$l]'s arguments"
      BM_SHOWN=" (no arguments)"
      [ $# -eq 0 ] || BM_SHOWN=" (arguments: $(shell_join "$@"))"
    fi
    BM_WORDS=$#
    run=("${common[@]}" --timeout "${BM_CAP[$l]:-$TIMEOUT}")
    [ -n "$BM_SPEC" ] || run+=(--mutate "${BM_ARG[$((k - 1))]}" "${BM_EXPR[$((k - 1))]}")
    if [ -n "$CMD_MODE" ]; then run=(--command "${run[@]}" -- "$cmd_word" "$@"); else run=("$suite_abs" "${run[@]}" "$@"); fi
  }
  # `set -m`, as for the suite below: a background job of a non-interactive shell starts with INT
  # ignored, a disposition nothing it starts could trap or reset, so without it every mutant run
  # would run its suite with INT ignored -- and a case that signals a child of its own would go
  # red on every mutant alike, hiding the survivors (it did, in this helper's own batch).
  # A log is this function's own output, opened by the caller: a failure to open it in the background job
  # would be the status of a run that never started. A fifo is opened in that job: the open waits for
  # tee, which a signal to this group may have ended, and here it would hold the deferred signal too.
  start_run() { # <k> <i> [<fifo>]: the run in the background, in inner_pids[i]; its caller defers signals, after head_of
    set -m
    {
      [ -z "${3:-}" ] || exec >"$3" || exit 125
      RUN_AGAINST_BASE_ENV+=("RUN_AGAINST_BASE_SELF=$SELF" "RUN_AGAINST_BASE_MUTANT=${BM_SPEC:+$1}" "RUN_AGAINST_BASE_PYTHON=$MUTANTS_PY" \
        "RUN_AGAINST_BASE_WORDS=$BM_WORDS" "RUN_AGAINST_BASE_OUTPUT=$log.command")
      as_caller "$BASH" "$SCRATCH/helper" "${run[@]}" 2>&1
    } </dev/null &
    inner_pids[$2]=$!
    set +m
  }
  # head_of <k> <its list>: sets log, the file of the run's output, and head_line, which stands over it.
  head_of() {
    log="$SCRATCH/mutant.$1"
    if [ "$1" -gt 0 ]; then
      head_line="batch: [$1/$nm] ${BM_NAME[$(($1 - 1))]}"
    else
      [ "$2" -eq 1 ] || log="$log.$2"
      head_line="batch: [0/$nm] no mutant$BM_SHOWN: every mutant is checked against this tree, and it must pass"
    fi
  }
  # unmutated <its list> <exit> <seconds>: what the end of a run with no mutant settles: whether the batch goes
  # on, and that list's cap.
  unmutated() {
    local cap took
    [ "$2" -eq 0 ] \
      || die "batch: the run with no mutant$BM_SHOWN $([ "$2" -eq 125 ] && printf 'was refused' || printf '%s' "fails, exit $2") (see above): no mutant was run, since none would be its own failure's cause"
    [ -z "$TIMEOUT_GIVEN" ] || return 0
    # SECONDS counts whole seconds, so the run may have taken one more than the difference.
    took=$(($3 + 1))
    cap=$(((4 + BM_JOBS) * took))
    [ "$cap" -ge "$CAP_FLOOR" ] || cap=$CAP_FLOOR
    [ "$cap" -gt 0 ] || cap=1
    BM_CAP[$1]=$cap
    say "batch: the run with no mutant$BM_SHOWN took ${took}s, so each mutant$BM_SHOWN is stopped after ${cap}s (--timeout <s> sets another limit, 0 none)"
  }
  # A spec's runs with no mutant are k=0, one for each list; l is the run's list.
  k=1
  l=1
  [ -z "$BM_SPEC" ] || k=0
  while [ "$k" -le "$nm" ]; do
    if [ "$k" -eq 0 ]; then
      [ "$BM_JOBS" -eq 1 ] || [ "${#BM_FIRST[@]}" -eq 1 ] || break
    else
      [ "${#LEAD[@]}" -eq 0 ] || break
      l=${BM_LIST[$((k - 1))]}
    fi
    run_of "$k" "$l" "$@"
    head_of "$k" "$l"
    say "$head_line"
    rm -f "$SCRATCH/fifo"
    mkfifo "$SCRATCH/fifo" || die "mkfifo failed"
    pending=
    trap 'pending=130' INT
    trap 'pending=143' TERM HUP
    tee "$log" <"$SCRATCH/fifo" &
    teepid=$!
    began=$SECONDS
    start_run "$k" "$k" "$SCRATCH/fifo"
    trap 'exit 130' INT
    trap 'exit 143' TERM HUP
    [ -z "$pending" ] || exit "$pending"
    wait "${inner_pids[$k]}"
    inner_rc=$?
    inner_pids=()
    if drain_tee "$TEE_DRAIN"; then
      wait "$teepid"
      tee_rc=$?
    else
      tee_rc="timeout: $(fifo_holders)"
      kill "$teepid" 2>/dev/null
      wait "$teepid" 2>/dev/null
    fi
    teepid=
    [ "$tee_rc" = 0 ] || die "capturing mutant [$k]'s output failed (tee: $tee_rc); the batch has no report"
    if [ "$k" -gt 0 ]; then
      BM_RC+=("$inner_rc")
      k=$((k + 1))
      continue
    fi
    unmutated "$l" "$inner_rc" "$((SECONDS - began))"
    l=$((l + 1))
    while [ "$l" -le "$nm" ] && [ "${BM_LIST[$((l - 1))]}" -ne "$l" ]; do l=$((l + 1)); done
    [ "$l" -le "$nm" ] || k=1
  done
  # side_by_side [suite args...]: the runs in BM_DUE, up to BM_JOBS at a time: the mutants of these numbers,
  # or, while k is 0, the runs with no mutant of these lists. They write straight to their logs, with no fifo,
  # since nothing of them is shown live. A log that cannot be opened is refused here; what the suite writes is
  # captured in the run itself, whose helper refuses a capture that failed, or that an escaped process holds.
  side_by_side() {
    local at=0 i n l ended_at log head_line
    local -a starts=()
    while [ "$at" -lt "${#BM_DUE[@]}" ] || [ "${#inner_pids[@]}" -gt 0 ]; do
      # First, so that no run starts beside one already seen to have failed.
      for i in "${!inner_pids[@]}"; do
        ! live "${inner_pids[$i]}" || continue
        wait "${inner_pids[$i]}"
        inner_rc=$?
        ended_at=$SECONDS
        unset "inner_pids[$i]"
        n=$i l=${BM_LIST[$((i - 1))]}
        [ "$k" -gt 0 ] || n=0
        run_of "$n" "$l" "$@"
        head_of "$n" "$l"
        say "$head_line"
        cat "$log"
        if [ "$n" -gt 0 ]; then BM_RC[i - 1]=$inner_rc; else unmutated "$l" "$inner_rc" "$((ended_at - starts[i]))"; fi
      done
      while [ "$at" -lt "${#BM_DUE[@]}" ] && [ "${#inner_pids[@]}" -lt "$BM_JOBS" ]; do
        i=${BM_DUE[$at]}
        at=$((at + 1))
        n=$i l=${BM_LIST[$((i - 1))]}
        [ "$k" -gt 0 ] || n=0
        run_of "$n" "$l" "$@"
        head_of "$n" "$l"
        starts[i]=$SECONDS
        pending=
        trap 'pending=130' INT
        trap 'pending=143' TERM HUP
        start_run "$n" "$i" >"$log" || die "cannot write mutant [$n]'s output; the batch has no report"
        trap 'exit 130' INT
        trap 'exit 143' TERM HUP
        [ -z "$pending" ] || exit "$pending"
      done
      [ "${#inner_pids[@]}" -eq 0 ] || sleep 0.2
    done
  }
  if [ "$k" -eq 0 ]; then
    say "batch: ${#BM_FIRST[@]} runs with no mutant first, one for each list of arguments, up to $BM_JOBS at a time"
    BM_DUE=("${BM_FIRST[@]}")
    side_by_side "$@"
    k=1
  fi
  if [ "$k" -le "$nm" ]; then
    BM_DUE=("${BM_ALL[@]}")
    side_by_side "$@"
  fi
  # The report's heading says what the table is evidence for: the tree, and the run that shows it.
  at="$tree as the batch started"
  [ -n "$SNAPSHOT" ] || at="$base ($sha), with the files carried in from $at"
  # Whether there is a cap, not which: every list has one, or none has.
  mutants "$SCRATCH" report "$RED" "$BUILD_FAILED" "${BM_CAP[1]:-$TIMEOUT}" "$MEMORY" "$BM_AGAINST" \
    "Mutants of \`$what\` at $at${RUN_DIR:+, run \`$RUN_DIR\`}" "${BM_RC[@]}"
  exit "$?"
fi

# `git worktree add` first reads the `commondir` of every worktree of the repository, and dies when one
# is empty, as another `add` leaves its own between creating that file and writing it (#2131). That
# failure alone is tried again, a few times: the other `add` may be anyone's, so a lock taken here
# would not keep it out, and one that was killed there leaves the file empty for good, which is
# refused.
# half_written MESSAGE: whether that is how the add failed. BOUNDARY: git's whole message is its one
# line on the `commondir` of a worktree, and that file can be read now, or is gone again. The reason
# git gives there is not read: an empty file sets no errno.
half_written() {
  local f re=$'^fatal: failed to read ([^\n]*/worktrees/[^/\n]+/commondir): [^\n]*$'
  [[ $1 =~ $re ]] || return 1
  f=${BASH_REMATCH[1]}
  case "$f" in /*) ;; *) f=$TOP/$f ;; esac
  # Absence is asked last: a worktree's removal may take the file at any point before the read ends.
  { [ -f "$f" ] && cat -- "$f" >/dev/null 2>&1; } || [ ! -e "$f" ]
}
tries=5
# LANGUAGE=C: git's messages untranslated, for half_written, with the locale left to hooks and filters.
# Once there is a $WT it was not that failure: a post-checkout hook can fail an `add` that made it.
until wt_err=$(LANGUAGE=C git -C "$TOP" worktree add --quiet --detach "$WT" "$sha" 2>&1 >/dev/null); do
  tries=$((tries - 1))
  if [ "$tries" -eq 0 ] || [ -e "$WT" ] || ! half_written "$wt_err"; then
    die "git worktree add failed for $base ($sha) in $(printf '%q' "$TMP_ROOT"): $wt_err"
  fi
  sleep 0.5
done
if [ -n "$BATCH_RUN" ]; then : >>"${0%/*}/made"; elif [ -z "$CHECK_ONLY" ]; then : >>"$SCRATCH/made"; fi
ADMIN=$(git -C "$WT" rev-parse --absolute-git-dir 2>/dev/null) || ADMIN=
case "$ADMIN" in "$(git -C "$TOP" rev-parse --path-format=absolute --git-common-dir)"/worktrees/?*) ;; *) ADMIN= ;; esac
# A sparse checkout is copied into the new worktree, and files outside its patterns would be
# missing from the base -- a suite failing on one of them is not a base failure. The skip-worktree
# bits are cleared in this worktree's own index and every file written; no config is touched, so
# the source checkout stays as sparse as it was.
if [ "$(git -C "$WT" config --bool core.sparseCheckout 2>/dev/null)" = true ]; then
  git -C "$WT" -c index.sparse=false ls-files -z -t \
    | while IFS= read -r -d '' entry; do case "$entry" in 'S '*) printf '%s\0' "${entry#S }" ;; esac; done \
    | git -C "$WT" -c core.sparseCheckout=false update-index --no-skip-worktree -z --stdin \
    && git -C "$WT" -c core.sparseCheckout=false checkout-index -a -f \
    || die "could not fill in the sparse checkout of the base worktree"
fi
# Submodules are not checked out in the base worktree. One on the suite's own path is refused
# below; one elsewhere cannot be judged from here, so the result line names them instead.
uninit_subs=$(git -C "$WT" ls-files -s 2>/dev/null | awk '$1 == "160000" { n++ } END { print n + 0 }')
# install <abs> <rel>: the working tree's file at <rel>, written into the base worktree. The path
# is installed one component at a time, and at each one whatever the base has there -- a symlink,
# a file, a directory where the file now is -- is replaced, never followed: the working tree's
# shape wins, so nothing is created or written outside the worktree. (`rel` came from a `pwd -P`,
# so every component above the file is a real directory in the working tree too.)
install() {
  local dest=$WT rest=$2
  while case "$rest" in */*) true ;; *) false ;; esac do
    dest="$dest/${rest%%/*}"
    rest=${rest#*/}
    # A submodule in the base is checked out as an empty directory: the suite would fail there
    # for want of neighbours the base does have, which is a false result, not a negative control.
    case "$(git -C "$TOP" ls-tree "$sha" -- "${dest#"$WT"/}" 2>/dev/null)" in
    160000\ *) die "${dest#"$WT"/} is a submodule in $base; run the helper inside that repository" ;;
    esac
    if [ -L "$dest" ] || { [ -e "$dest" ] && [ ! -d "$dest" ]; }; then
      rm -f "$dest" || die "cannot replace ${dest#"$WT"/} in the base worktree"
    fi
    # mkdir-not-a-claim: one component of a path in the base worktree this run owns, not a lock
    [ -d "$dest" ] || mkdir "$dest" || die "cannot create ${dest#"$WT"/} in the base worktree"
  done
  dest="$dest/$rest"
  if [ -L "$dest" ] || [ -e "$dest" ]; then rm -rf "$dest" || die "cannot replace $2 in the base worktree"; fi
  cp -p "$1" "$dest" || die "cannot copy $2 into the base worktree"
}
[ -n "$CMD_MODE" ] || install "$suite_abs" "$rel"
i=0
while [ "$i" -lt "${#ALSO_REL[@]}" ]; do
  install "${ALSO_ABS[$i]}" "${ALSO_REL[$i]}"
  i=$((i + 1))
done
# The reverts, after every copy (a carried file is reverted as carried, so no copy can silently
# undo a revert) and before the mutations. `git apply` is all or nothing: a reverse patch that
# does not apply leaves the tree as it was, and the run is refused rather than made on a tree
# that is neither the change nor its undoing.
i=0
while [ "$i" -lt "${#REV_SHA[@]}" ]; do
  patch="$SCRATCH/revert.$i.patch"
  revert_diff "${REV_PARENT[$i]}" "${REV_SHA[$i]}" "${REV_PATHS[$i]}" -p -U3 --binary --full-index \
    --src-prefix=a/ --dst-prefix=b/ >"$patch" \
    || die "--revert: could not write the patch of $(printf '%q' "${REV_ARGS[$i]}") under $(printf '%q' "${REV_PATHS[$i]}")"
  git -C "$WT" apply -R --whitespace=nowarn "$patch" \
    || die "--revert: $(printf '%q' "${REV_ARGS[$i]}") under $(printf '%q' "${REV_PATHS[$i]}") does not apply to $base in reverse (see above): a later change overlaps it -- revert the newer commit first"
  i=$((i + 1))
done
# real_parent <rel>: whether every directory above it is a real one of the run's tree. A base may keep a
# symlink where the working tree has a directory, and the file would be one outside the run's tree.
real_parent() {
  local dir phys
  case "$1" in */*) dir="/${1%/*}" ;; *) dir= ;; esac
  phys=$(CDPATH= cd "$WT$dir/" 2>/dev/null && pwd -P && printf x) || return 1
  phys=${phys%x}
  [ "${phys%$'\n'}" = "$WT$dir" ]
}
# The mutations, after every copy and revert, so one may name a carried or reverted file. Each rewrites the file through
# its own inode (mode kept) and must change it: an expression that matched nothing would leave a
# "mutant" identical to the code it claims to break, and its passing suite would read as the
# cases being blind to the mutation -- a verdict about nothing.
i=0
while [ "$i" -lt "${#MUT_REL[@]}" ]; do
  target="$WT/${MUT_REL[$i]}"
  # resolve() found the file in the live tree, so a run's tree without it is a snapshot that
  # leaves untracked files out, or a base that predates the file: either way --also is the cure.
  if [ ! -e "$target" ] && [ ! -L "$target" ]; then
    if [ -n "$SNAPSHOT" ]; then
      die "${MUT_REL[$i]} is untracked, and the working-tree snapshot holds tracked files only: there is nothing there to mutate (carry it with --also ${MUT_REL[$i]} as well)"
    fi
    die "${MUT_REL[$i]} is not in $base: there is nothing there to mutate (--also ${MUT_REL[$i]} carries the working tree's copy)"
  fi
  { [ -f "$target" ] && [ ! -L "$target" ]; } \
    || die "${MUT_REL[$i]} is not a regular file in $base: there is nothing there to mutate"
  real_parent "${MUT_REL[$i]}" \
    || die "the directory of ${MUT_REL[$i]} in $base is not a directory of the run's tree (a symlink): the mutation would write outside it"
  sed -e "${MUT_EXPRS[$i]}" "$target" >"$SCRATCH/mutant" \
    || die "sed refused the mutation of ${MUT_REL[$i]}: ${MUT_EXPRS[$i]}"
  cmp -s "$target" "$SCRATCH/mutant" \
    && die "the mutation '${MUT_EXPRS[$i]}' changed nothing in ${MUT_REL[$i]}: that is not a mutant"
  cat "$SCRATCH/mutant" >"$target" || die "cannot write the mutant of ${MUT_REL[$i]}"
  i=$((i + 1))
done
# A spec's mutant goes last; its unmutated run checks them all against this same tree instead.
if [ -n "$MUTANT_K" ]; then
  dir=${0%/*}
  if [ "$MUTANT_K" -eq 0 ]; then
    why=$(mutants "$dir" check "$WT") || die "not every mutant applies to this tree:"$'\n'"$why"
  else
    why=$(mutants "$dir" apply "$MUTANT_K" "$WT") || die "$why"
  fi
fi
# --check-mutants ends here: the tree is what the batch's run with no mutant would have.
if [ -n "$CHECK_ONLY" ]; then
  batch_python
  [ -z "$SNAP_NOTE" ] || say "$SNAP_NOTE"
  at="$base ($(git -C "$TOP" rev-parse --short "$sha"))"
  why=$(mutants "$here/../lib/ludics" try "$MUTANTS_FILE" "$TOP" "$WT") \
    || die "--check-mutants: not every mutant of $(printf '%q' "$MUTANTS_FILE") applies to $at, and nothing ran:"$'\n'"$why"
  say "check: every mutant of $(printf '%q' "$MUTANTS_FILE") applies to $at, $why in all; nothing ran"
  exit 0
fi
# A command-mode program with a `/` runs as the run tree's copy, which is checked here, after the
# copies, reverts and mutations that made it: present, and its interpreter found (an exec failure
# is still caught at the exec).
if [ -n "$CMD_PATH" ]; then
  real_parent "$rel" \
    || die "--command: the directory of $rel in $base is not a directory of the run's tree (a symlink, or missing); it would not run the run tree's copy"
  { [ -f "$WT/$rel" ] && [ ! -L "$WT/$rel" ]; } \
    || die "--command: $rel is not a regular file in $base, and the command runs as the run tree's copy (--also $rel carries the working tree's); it would never run"
  check_interp "$WT/$rel" "$rel" ""
fi
# A lib/ module runs through the base's own scripts/py (after the copies and mutations, so one
# carried with --also or mutated is the one used). scripts/py exits 2 and runs nothing when it
# finds no Python >= 3.12, which the exit status cannot tell from the suite's own 2; so the
# interpreter itself marks that it started (the `started` file, written before unittest runs), the
# way execfail marks an exec that failed. No marker means the suite never ran: this helper's 125,
# never the base's result. The mark is made inside the suite's own run, so whatever scripts/py's
# interpreter search does (a candidate that hangs, a relative one) is bounded by --timeout and
# resolved from the base worktree, exactly as the run is.
#
# unittest loads every name before it runs any test, and stands a `_FailedTest` in for one it cannot
# load. Between the two, a name whose own target is missing ends the run, written to the mark: the rule
# of `unloaded` (below), read from the exceptions instead of the log. A `_FailedTest` of any other
# reason is left to run as unittest runs it. After the run <mark>.red has the red tests that an import
# error ended (AN IMPORT IS NO TEST, in the header), a line each, after a line with the count of all
# the red tests. All of it is subclasses that only `python -m unittest`'s own call gets:
# `unittest.main` stays what it was for the tests, so a program or a runner that they start in this
# process is none of this run's.
UNITTEST_MAIN='import runpy, sys
mark = sys.argv.pop(1)
open(mark, "w").close()
import re, unittest
program_module = sys.modules["unittest.main"]
class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ended = []
    # Whether it is an error or a failure is for unittest to say: it is noted when `errors` grew.
    def note(self, test, err, add, *args):
        before = len(self.errors)
        add(*args)
        if len(self.errors) > before and err[0] in (ImportError, ModuleNotFoundError):
            self.ended.append(test)
    def addError(self, test, err):
        self.note(test, err, super().addError, test, err)
    def addSubTest(self, test, subtest, err):
        self.note(subtest, err, super().addSubTest, test, subtest, err)
class Runner(unittest.TextTestRunner):
    resultclass = Result
def tests(suite):
    for test in suite:
        yield from tests(test) if isinstance(test, unittest.TestSuite) else [test]
def missing(name, test):
    error = getattr(test, "_exception", None)
    if type(test).__name__ != "_FailedTest":
        return False
    if isinstance(error, AttributeError):
        return error.name == test._testMethodName and error.name in name.split(".")
    absent = re.findall(r"^ModuleNotFoundError: No module named \x27(.*?)\x27", str(error), re.M)
    return any((name + ".").startswith(module + ".") for module in absent)
def write_red(result):
    red = len(result.errors) + len(result.failures) + len(result.unexpectedSuccesses)
    lines = [str(red), *map(str, result.ended)]
    with open(mark + ".red", "w", errors="backslashreplace") as out:
        out.writelines(" ".join(line.splitlines()) + "\n" for line in lines)
class Program(unittest.TestProgram):
    result = None
    def __init__(self, *args, **kwargs):
        program_module.main = unittest.TestProgram
        super().__init__(*args, testRunner=Runner, **kwargs)
    def runTests(self):
        for name, loaded in zip(getattr(self, "testNames", None) or (), self.test):
            if any(missing(name, test) for test in tests([loaded])):
                with open(mark, "w") as out:
                    out.write(name)
                sys.exit(1)
        try:
            super().runTests()
        finally:
            if self.result is not None:
                write_red(self.result)
program_module.main = Program
runpy.run_module("unittest", run_name="__main__", alter_sys=True)'
py_note=
started=
if [ -n "$module" ]; then
  if [ -f "$WT/scripts/py" ] && [ -x "$WT/scripts/py" ]; then
    started="$SCRATCH/started"
    # `-m unittest <module>`, spelled through runpy so the mark comes first; unittest's __main__
    # then reads sys.argv[1:] (the module and the suite args) as `python -m unittest` would.
    RUN=(./scripts/py -c "$UNITTEST_MAIN" "$started" "$module")
    RUN_SHOWN="./scripts/py -m unittest $module"
  elif [ -e "$WT/scripts/py" ] || [ -L "$WT/scripts/py" ]; then
    # Only a base with no scripts/py at all predates it. One that is there but cannot run (not
    # executable, a directory, a broken link) fails CI's own `scripts/py` steps before any test,
    # so a python3 verdict here would be about a run CI could not make.
    die "the base's scripts/py is not an executable file, so it cannot run $rel; it would never run"
  else
    command -v python3 >/dev/null 2>&1 || die "$rel needs python3, which is not on PATH here; it would never run"
    RUN=(python3 "./$rel")
    py_note="note: $base has no scripts/py, so $rel runs under plain python3, without lib/ on the path or the >= 3.12 gate"
  fi
fi

if [ -n "$CMD_MODE" ]; then
  shown=$(printf '%q ' "${RUN[@]}" "$@")
  where="from PATH"
  [ -z "$CMD_PATH" ] || where="the run tree's copy"
  # The same main, with the mark: scripts/py is the launcher the suite form uses. One that never makes
  # the mark ran no unittest, which is 125 as it is there.
  if [ -n "$CMD_PATH" ] && [ "$rel" = scripts/py ] && [ "${1-}" = -m ] && [ "${2-}" = unittest ]; then
    shift 2
    started="$SCRATCH/started"
    RUN=(./scripts/py -c "$UNITTEST_MAIN" "$started")
  fi
  say "command: ${shown% } ($where) against $base ($(git -C "$TOP" rev-parse --short "$sha"))"
else
  say "$rel (working tree) against $base ($(git -C "$TOP" rev-parse --short "$sha"))"
fi
[ -z "$SNAP_NOTE" ] || say "$SNAP_NOTE"
i=0
while [ "$i" -lt "${#ALSO_REL[@]}" ]; do
  say "also: ${ALSO_REL[$i]} (working tree)"
  i=$((i + 1))
done
i=0
while [ "$i" -lt "${#MUT_REL[@]}" ]; do
  say "mutant: ${MUT_REL[$i]}: ${MUT_EXPRS[$i]}"
  i=$((i + 1))
done
i=0
while [ "$i" -lt "${#REV_SHA[@]}" ]; do
  say "revert: $(git -C "$TOP" rev-parse --short "${REV_SHA[$i]}") under $(printf '%q' "${REV_PATHS[$i]}")"
  i=$((i + 1))
done
[ "$TIMEOUT" -eq 0 ] || say "timeout: ${TIMEOUT}s"
[ "$MEMORY" -eq 0 ] || say "memory limit: $MEMORY MiB"
[ -z "$CARRIED_WARN" ] \
  || say "warning: every file this branch changes (against its merge base with $base) is carried into this run, so it is the branch's own run, not a control -- a tests-only change, or a fix that lives in the suite, passes here too; take --mutate or --revert on the code under test instead"
[ -z "$runner$module" ] || say "runs as: ${RUN_SHOWN:-${RUN[*]}}"
[ -z "$py_note" ] || say "$py_note"
if [ -n "$MUTANT" ]; then
  no_tmp="cannot make the mutant's own TMPDIR under $(printf '%q' "${TMPDIR:-/tmp}")"
  SUITE_TMP=$(mktemp -d "${TMPDIR:-/tmp}/rab.XXXXXX") || die "$no_tmp"
  SUITE_TMP=$(CDPATH= cd "$SUITE_TMP" && pwd -P) || die "$no_tmp"
  RUN_AGAINST_BASE_ENV+=("TMPDIR=$SUITE_TMP")
fi
# The suite runs in the background so the INT/TERM traps fire at once rather than after it
# returns; its output goes through a fifo to tee, which both shows it live and keeps it for the
# pass/fail line (a `| tee` would hide the suite's exit status behind tee's under `wait`).
LOG="$SCRATCH/out"
# Signals are deferred from the launches until `teepid` and `child` are recorded: a trap taken in between would
# run the cleanup without knowing what it has to stop, and leave tee or the suite running.
pending=
trap 'pending=130' INT
trap 'pending=143' TERM HUP
mkfifo "$SCRATCH/fifo" || die "mkfifo failed"
tee "$LOG" <"$SCRATCH/fifo" &
teepid=$!
# `set -m` puts the suite in a process group of its own (its pid is the group id), which
# stop_group signals whole; it also keeps INT at its default there rather than ignored, as a
# non-interactive shell would start a background job. On macOS, bash can print `child setpgid
# (N to N): Operation not permitted` to this helper's stderr at this spawn and at a mutant's: the
# child's setpgid lost a race with the parent's identical call, which has already placed it in its
# own group, so the group stop_group signals is unchanged (ludics#780 measured it).
set -m
# execfail: a suite that cannot be started at all (a missing interpreter, no python3) never ran,
# so it must not read as the suite's 126/127 failure on the base; the marker tells the two apart.
# A top-level `bash -c` and not a `( ... )` subshell, because bash 3.2 exits a subshell on a
# failed exec whatever execfail says. Its $0 is the marker path; the exec keeps the pid, so the
# suite is still the group leader. The `--` keeps a command-mode program named with a leading
# dash from being read as exec's own option.
# shellcheck disable=SC2016 # expanded by the inner bash
as_caller bash -c 'cd "$1" && shift && shopt -s execfail && exec -- "$@"
  : >"$0"
  exit 125' "$SCRATCH/execfail" "$WT" "${RUN[@]}" "$@" >"$SCRATCH/fifo" 2>&1 </dev/null &
child=$!
set +m
trap 'exit 130' INT
trap 'exit 143' TERM HUP
[ -z "$pending" ] || exit "$pending"
# The timeout and the memory limit poll the suite's state rather than arming a watchdog process: a
# watchdog's own sleep would outlive it when it is stopped early, and it is one more process for every
# exit path to account for. The poll counts its own sleeps, so it fires no earlier than the timeout.
if [ "$TIMEOUT" -gt 0 ] || [ "$MEMORY" -gt 0 ]; then
  watch_for leader "$([ "$TIMEOUT" -eq 0 ] || echo "$TIMEOUT")" || stopped=124
fi
[ -n "$stopped$UNREAD" ] || { wait "$child"; rc=$?; }
# Anything the suite left running still holds the fifo open; stop it so tee sees EOF.
stop_group
child=
# The hang, or the memory, is the result: the base fails, rather than a run that never happened.
[ -z "$stopped" ] || rc=$stopped
[ -z "$UNREAD" ] \
  || die "cannot read the process table (ps), so neither the timeout nor the memory limit can be kept: $rel was stopped, and its run is no result"
[ ! -e "$SCRATCH/execfail" ] || die "could not start $rel on $base (exec failed, see above); it never ran"
if [ -n "$started" ] && [ ! -e "$started" ]; then
  case "$stopped" in
  123) why="; $(over_said)" ;;
  124) why="; stopped by the ${TIMEOUT}s timeout" ;;
  *) why= ;;
  esac
  die "the base's scripts/py never started an interpreter for $rel (see above$why); it never ran"
fi
# tee is reaped and judged too: a capture that failed, or that something outside the group still
# held open past the grace, would make the result line (and a SIGPIPE'd suite's status) a claim
# about output nobody read.
if drain_tee "$TEE_DRAIN"; then
  wait "$teepid"
  tee_rc=$?
else
  tee_rc="timeout: $(fifo_holders)"
  kill "$teepid" 2>/dev/null
  wait "$teepid" 2>/dev/null
fi
teepid=
[ "$tee_rc" = 0 ] || die "capturing the suite's output failed (tee: $tee_rc); its exit $rc is not a result"
[ -z "$OUTPUT_COPY" ] || cp "$LOG" "$OUTPUT_COPY" || die "cannot keep the suite's output for the batch's report"

# For a `lib/` unittest suite, Python 3.12+ exits 5 (`NO TESTS RAN`) when 0 tests ran (e.g. a
# pytest-style `-k "a or b"` or unmatched `-k` filter). Refuse with 125 and the corrected command
# so a vacuous run never reads as a negative control's expected nonzero exit (#1338).
split_or_pattern() {
  local pat=$1 j tok
  local -a words=()
  OR_PARTS=()
  case "$pat" in *$'\n'*) return 1 ;; esac
  set -f
  IFS=$' \t' read -r -a words <<<"$pat"
  set +f
  [ "${#words[@]}" -ge 3 ] || return 1
  [ $((${#words[@]} % 2)) -eq 1 ] || return 1
  j=0
  while [ "$j" -lt "${#words[@]}" ]; do
    tok=${words[$j]}
    if [ $((j % 2)) -eq 1 ]; then
      [ "$tok" = or ] || return 1
    else
      case "$tok" in
      '' | -* | or | and | not | *[\(\)\'\"\`]*) return 1 ;;
      esac
      OR_PARTS+=("$tok")
    fi
    j=$((j + 1))
  done
  return 0
}
refuse_unittest_no_tests() {
  local arg prefix rest pat p saw_k= rewrote_or= past_opts=
  local -a rewritten=() dropped=() fixed=()
  while [ $# -gt 0 ]; do
    arg=$1
    shift
    if [ -n "$past_opts" ]; then
      rewritten+=("$arg")
      dropped+=("$arg")
      continue
    fi
    case "$arg" in
    --)
      past_opts=1
      rewritten+=(--)
      dropped+=(--)
      ;;
    --durations)
      rewritten+=("$arg")
      dropped+=("$arg")
      if [ $# -gt 0 ]; then
        rewritten+=("$1")
        dropped+=("$1")
        shift
      fi
      ;;
    -[vqfcb]*k* | -k*)
      prefix=${arg%%k*}
      case "${prefix#-}" in
      *[!vqfcb]*)
        rewritten+=("$arg")
        dropped+=("$arg")
        continue
        ;;
      esac
      rest=${arg#*k}
      if [ -n "$rest" ]; then
        # argparse strips one leading `=` on attached short-option values (`-k=PAT`, `-vk=PAT`).
        pat=${rest#=}
      elif [ $# -gt 0 ]; then
        pat=$1
        shift
      else
        rewritten+=("$arg")
        dropped+=("$arg")
        continue
      fi
      saw_k=1
      if [ -n "${prefix#-}" ]; then
        rewritten+=("$prefix")
        dropped+=("$prefix")
      fi
      if split_or_pattern "$pat"; then
        rewrote_or=1
        for p in "${OR_PARTS[@]}"; do
          rewritten+=(-k "$p")
        done
      else
        rewritten+=(-k "$pat")
      fi
      ;;
    *)
      rewritten+=("$arg")
      dropped+=("$arg")
      ;;
    esac
  done
  if [ -n "$rewrote_or" ]; then
    fixed=("$SELF" "$suite_arg" ${OPTS[@]+"${OPTS[@]}"} ${rewritten[@]+"${rewritten[@]}"})
    die "unittest exited 5 (NO TESTS RAN) for $(printf '%q' "$rel") on $base: 0 tests ran, so this is not a negative control -- unittest -k takes literal substrings/globs (repeat -k for OR, not pytest's \"a or b\"); run: $(shell_join "${fixed[@]}")"
  fi
  if [ -n "$saw_k" ]; then
    case "${dropped[0]-}" in
    -- | --base | --also | --mutate | --revert | --timeout | --tally | --mutants | --check-mutants | --red | --build-failed)
      dropped=()
      ;;
    esac
    fixed=("$SELF" "$suite_arg" ${OPTS[@]+"${OPTS[@]}"} ${dropped[@]+"${dropped[@]}"})
    die "unittest exited 5 (NO TESTS RAN) for $(printf '%q' "$rel") on $base: 0 tests ran, so this is not a negative control -- the -k filter matched nothing (unittest takes literal substrings/globs and repeats -k <p1> -k <p2>, not pytest expressions); run the module without -k: $(shell_join "${fixed[@]}")"
  fi
  fixed=("$SELF" "$suite_arg" ${OPTS[@]+"${OPTS[@]}"})
  if [ "${#rewritten[@]}" -gt 0 ]; then
    die "unittest exited 5 (NO TESTS RAN) for $(printf '%q' "$rel") on $base: 0 tests ran, so this is not a negative control -- check the suite arguments or run the whole module: $(shell_join "${fixed[@]}")"
  fi
  die "unittest exited 5 (NO TESTS RAN) for $(printf '%q' "$rel") on $base: 0 tests ran, so this is not a negative control -- check that $(printf '%q' "$rel") defines unittest.TestCase test_* methods, then re-run: $(shell_join "${fixed[@]}")"
}
# Gate on `started` (the `scripts/py -m unittest` runner), not just `module`, so an old base
# falling back to plain `python3 ./<file>` keeps its own exit 5.
if [ -n "$module" ] && [ -n "$started" ] && [ -z "$stopped" ] && [ "$rc" -eq 5 ]; then
  refuse_unittest_no_tests "$@"
fi

# A test the caller names that unittest cannot load is a failed test to it (`_FailedTest`), so a
# misspelled name, or a module the run's tree does not hold, would read as the base failing (#1622).
# BOUNDARY, of either form: refused when a `_FailedTest` block says that the very thing a word of
# the command names is missing -- `has no attribute '<a dotted part of the word>'`, or `No module
# named '<the word, or a dotted head of it>'`. A named module that is there and fails to import
# says another reason, and that is the base's own failure.
unloaded() { # <word>...: the first word named by such a block
  local kind name word
  while IFS=' ' read -r kind name; do
    for word in "$@"; do
      case "$kind:.$word." in
      part:*".$name."*) ;;
      head:".$name."*) ;;
      *) continue ;;
      esac
      printf '%s' "$word"
      return 0
    done
  done < <(tr -d '\000' <"$LOG" | awk -F "'" '
    /^=====/ || /^Ran [0-9]/ { part = "" }
    /^ERROR: [^ ]+ \(unittest\.loader\._FailedTest/ { split($0, w, " "); part = w[2] }
    part == "" { next }
    index($0, "has no attribute \047" part "\047") { print "part " part }
    /^ModuleNotFoundError: No module named / { print "head " $2 }')
  return 1
}
refuse_unloaded() { # <word> <what was seen>
  die "unittest could not load $(printf '%q' "$1") in $base ($2): that test never ran, so this is not a negative control -- name a test in full (<package>.<module>.<Class>.<test>) or pick it with -k, and carry a test file the run's tree lacks with --also"
}
if [ -n "$started" ] && [ -s "$started" ]; then
  refuse_unloaded "$(cat "$started")" "checked before any test ran"
fi
if [ -z "$stopped" ] && [ "$rc" -ne 0 ] && word=$(unloaded ${@+"$@"}); then
  refuse_unloaded "$word" "_FailedTest, see above"
fi

# -a: a NUL byte in the output would otherwise make grep call the log binary and print no line.
# A project's own verdict line (--tally) is the only line that may stand for it: no fallback to the
# last line, which is the noise the pattern is there to skip (#779).
notally=
if [ -n "$TALLY" ]; then
  tally=$(grep -a -E -e "$TALLY" "$LOG" | tail -n 1)
  [ -n "$tally" ] || notally="(no line matched the tally pattern $(printf '%q' "$TALLY"))"
else
  tally=$(grep -a -E '[0-9]+ passed, [0-9]+ failed' "$LOG" | tail -n 1)
  [ -n "$tally" ] || tally=$(grep -a -v '^[[:space:]]*$' "$LOG" | tail -n 1)
fi
if [ "$stopped" = 123 ]; then
  say "exit 123 on $base: $(over_said) -- a failing run, not a refusal${tally:+ (last tally: $tally)}"
elif [ -n "$stopped" ]; then
  say "exit 124 on $base: timed out after ${TIMEOUT}s, and its process group was stopped -- a hang is a failing run, not a refusal${tally:+ (last tally: $tally)}"
else
  say "exit $rc on $base: ${tally:-${notally:-(no output)}}"
fi
if [ -z "$stopped" ] && [ -n "$ENV_UNCHECKED" ]; then
  case "$rc" in 126 | 127) say "note: $ENV_UNCHECKED" ;; esac
fi
[ "$uninit_subs" -eq 0 ] \
  || say "note: $base has $uninit_subs submodule(s), not checked out here; a failure that reaches into one is not the base's"
# AN IMPORT IS NO TEST (header).
if [ -z "$stopped" ] && [ "$rc" -ne 0 ] && [ -n "$started" ] && [ -f "$started.red" ]; then
  n=0
  {
    read -r red
    while IFS= read -r line; do
      n=$((n + 1))
      say "note: ERROR $line stopped at an import and tested nothing: its traceback is in unittest's report above"
    done
  } <"$started.red"
  if [ "$n" -gt 0 ]; then
    if [ "$n" -eq "$red" ]; then none=" -- nothing was tested, so this run is NO control"; else none=" -- those are no control"; fi
    say "note: $n of $red red tests stopped at an import$none: if the change adds or changes that module, --also <its file> carries it (for the code under test itself, take --mutate or --revert instead)"
  fi
fi
# 125 is this helper's own "could not run it"; a suite that returns it failed, and says so as 1.
[ "$rc" -eq 125 ] && rc=1
# ...and with a timeout armed, 124 is the helper's "it hung", as 123 is its "it held too much" under a
# memory limit; the suite's own exits 1 the same way.
[ -z "$stopped" ] && [ "$TIMEOUT" -gt 0 ] && [ "$rc" -eq 124 ] && rc=1
[ -z "$stopped" ] && [ "$MEMORY" -gt 0 ] && [ "$rc" -eq 123 ] && rc=1
exit "$rc"
exit "$?"
}

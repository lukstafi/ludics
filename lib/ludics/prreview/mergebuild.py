r"""``merge``'s build of the would-be merge commit (ludics-lite#611): when the base has moved since
the head's CI run AND the config's trigger holds (by default, a path both sides changed is a build
input), or on every merge under ``trigger always``, build the PR merged with the current base
locally, before the merge call, and refuse the merge when that build fails.

Why. On 2026-10-15 lukstafi/ocannl-staging#1142 and #1139 merged minutes apart, each on its own
green head, five paths changed on both sides "all in DISJOINT hunks": the merge was textually clean
and did not compile (#1139's new test used a hook as a ref that #1142 had just made a per-domain
``Seam``). GitHub's verdict is for the head, so a semantic conflict between two greens was
invisible until master's run. This does not undermine the roll-forward policy (ahrefs/ocannl#861):
the merge still waits only on the PR's own head verdict, never on the base tip's CI; the added
check is a bounded LOCAL build of the merge commit, made only where the repository asks for it.

THE CONFIG. ``.github/ship-pr-merge-build`` on the repository's DEFAULT branch, read the way the
advisory list ``.github/ship-pr-advisory-checks`` is (gate.py): a raw Contents read; a 404 counts as
no file only when the ``.github`` listing confirms it (a token without Contents access to a private
repository also reads 404); a read that did not answer is exit 3, a refused or unconfirmed one exit
2. A repository WITHOUT the file builds nothing. The file's
grammar is a fail-closed allowlist of line shapes -- any other line refuses the merge with exit 2,
naming it:

    # a comment (first non-blank character `#`), and blank lines, are ignored
    command <shell command>    exactly one: run by `sh -c` at the root of the merged tree
    guard <shell command>      at most one (grammar 4): THE GUARD, independent of command
    guard-input <glob>         one or more with guard, none without (grammar 4)
    post-merge <shell command> at most one (grammar 5): AFTER THE LANDING, run once the PR is merged
    evidence <name> <what>     any number (grammar 6): THE EVIDENCE LIST, a run some paths owe, and
                               in free text what to run
    evidence-input <name> <glob>  one or more for each evidence name, none without (grammar 6)
    recheck <shell command>    at most one: replaces `command` only on a refresh (BASE FRESHNESS)
    lease fleet                at most one, requires `trigger always`: merge.py's MERGE LEASE
                               (with another trigger, MERGE TURNS below)
    input <glob>               one or more: the BUILD INPUTS (below); under `trigger always`
                               any number, since no input decides that build
    comments <glob>            any number: a build input a side changed in comments only does
                               not count for that side (COMMENTS ONLY, below); refused under
                               `trigger always`, where no line of it could apply
    timeout <seconds>          at most one, 1 to 86400 (default 1200): the build's bound
    trigger same-input         at most one trigger line, default same-input: WHEN IT BUILDS.
    trigger any-input          The value is one of these three words; any other refuses.
    trigger always
    plan <shell command>       at most one: THE PLAN (#1218), run before the slot is taken
    plan-timeout <seconds>     at most one, 1 to 86400 (default 300): the plan's bound; refused
                               without a `plan` line
    merge-ref-job <file> <job> any number (grammar 2): THE MERGE REF (#1726), a job of the workflow
                               file .github/workflows/<file>, by its exact name, spaces and all
    merge-ref-rest <command>   exactly one with any `merge-ref-job` line, and none without: what
                               those jobs leave for the box to run, or the word `nothing`
    requires-grammar <N>       at most one, the first line that is not blank or a comment: THE
                               GRAMMAR FLOOR (grammar.py, #936). A floor above this checkout's
                               version refuses with exit 2 before any other line is read, naming
                               both versions and the refresh; a directive newer than the file's
                               floor refuses, asking for the header

THE GUARD (#1826). For a cheap check only. Its trigger is any-input over guard-input globs
(BUILD INPUTS), independent of the main trigger and comments exclusions. Unknown sides count
as for the main build. Run it once on the merge commit, before any plan, cached pass, merge-ref
substitution or slot, in an isolated checkout when both commands are due. Like the command it
gets the merge environment and closed stdin. Its output goes directly to stderr. Only exit zero
passes. A failure refuses (exit 1, no base comparison or override), a launch failure or timeout
(60 seconds) refuses with exit 3. A guard alone still binds a verdict to the candidate. A refresh
of a config with a guard checks the new local drift for newly due work, keeping previously due
steps. A newly due command runs in full. The dry run does the same initial selection except that
--plan-only never runs a guard or lets one trigger a plan. --recheck-only runs a due one too (#2030).

THE EVIDENCE LIST (#1966). Runs no box of the merge gate makes, such as a GPU backend's tests of the
code that ranks or admits its schedules, which the project names here so that a PR changing that code
does not land with none. Each ``evidence`` line names one, once, by evidence.py's NAME, and says what
to run; its ``evidence-input`` globs, matched as an ``input`` glob is, say which paths owe it. A PR
that changes one (measurement.py's THE PR'S OWN DIFFERENCE), by any name the PR itself gives it (both of
its own renames, not a rename the base made meanwhile), owes that name a posted result at its head:
evidence.py's THE HOLD, refused by merge after the review checkpoint's. It is independent of the trigger, of ``--override`` and of whether a
build ran. The names are exact and their runs the project's to word: whether a posted run covered them
is not read. A list needs the ``command`` line every config needs. A repository with no such line, or
no config, is told so in one line a merge.

AFTER THE LANDING (#1864). For a project's own upkeep of a merged PR, such as pruning the refs that
held its evidence. ``merge`` runs the ``post-merge`` command last: after it read the PR back as merged
at the gated head, whoever's call landed it, and after the merge lease is released. It never runs for
a refusal, a deferred auto-merge, a PR merged at another head (exit 1), a landing that could not be
confirmed (exit 3), or a dry run. The config is the copy this call read for its build, before it sent
any merge: the call that lands a PR adding the line does not run it, while one that read the config
after another caller landed that PR does. No trigger applies: a merge that built nothing runs it too.

It runs by ``sh -c`` in a full checkout of the merge commit GitHub reports, detached, in a scratch
repository made as the build's is (HOW IT BUILDS, THE SCRATCH) and removed afterwards, so the clone's
files and refs are never its. That needs the build's host and a full clone (HOSTS AND CLONES), named by
``-C`` or the working directory. It takes no slot, so it is for a cheap command, and is ended after
``POST_MERGE_TIMEOUT`` (300 s). Its stdin is ``/dev/null`` and its output goes to merge's stderr. It has
merge's environment without the variables of THE COMMAND'S CONTRACT, which describe a candidate, but for

    SHIP_PR_MERGE_HEAD_SHA     the PR's merged head, full SHA: the gated one
    SHIP_PR_MERGE_PR           the PR's number, digits only

(the merge commit is ``HEAD``). Two callers can each confirm one landing, so the command must bear
running twice. Whatever stops it -- no usable clone, a failed fetch, a nonzero exit, its bound -- is one
WARNING saying so, never retried, and merge's exit stays 0: the landing stands, and the warning gives
the commit and the command line to run by hand. A signal to merge itself is no such failure: it ends
the command (INTERRUPTS) and merge exits 128+n, SIGINT's 130 included, saying that the PR is merged.

BASE FRESHNESS (#1241). A passing build or one accepted over a failure shared with the base
admits only the candidate it built. Before each merge attempt, one GraphQL response binds the
PR's target name to its live ref and checks the head against its live ref and the gated SHA.
If the base tip moved, rebuild with the same gated head, the
new tip and the original default-branch config. The refresh reruns the plan and runs ``recheck``
if named, else ``command``, using the same timeout and failure comparison — except when only the
full ``command`` is fail-closed (#1314): when a configured ``plan`` emits no verdict (errors,
times out, prints no valid ``ship-pr-merge-plan:`` line, or any other NO VERDICT reason under THE
PLAN) or when the previous build verdict on this head was accepted via ``--override`` over a
shared failure (``verdict.shared_failure`` is set), the refresh falls back to the full ``command``
so ``recheck`` cannot bypass owed-run admission or drop an overridden failure record without
re-checking skipped tiers. Each ``BuildVerdict`` preserves the original ``BuildConfig`` so a
second refresh can still fall back to the full ``command`` after a first refresh ran ``recheck``.
An admitted command stays due without repeating its comments-only decision. A red on a refreshed base requires a fresh override
reason, so a reason supplied for the previous base cannot admit it. Repeat the pre-call checks
after that build. One more refresh is allowed for a fast-forward delta whose paths are disjoint
from the PR's paths at the previous merge base. Git's NUL-delimited name-only diffs count both
names of renames. Unread comparisons, overlap, exhaustion, and movement before a gateway resend
refuse with both base SHAs (merge.py's MERGE LEASE). A retarget refuses with both branches, and an
unread target or tip refuses without guessing. If the read sees an already merged PR, confirm the
landing over REST instead of writing.
When the PR touches a guard input, bind even a skip to the observed base so a concurrent
merge can make the guard due. Other skips and dry runs carry no verdict to refresh. GitHub pins only the head:
base movement between the last re-read and the call itself stays with the integration loop.

BUILD INPUTS -- the boundary. A path is a build input when one ``input`` glob matches the WHOLE
repository-relative path (``/``-separated) under Python's ``fnmatch.fnmatchcase``: case-sensitive,
and ``*``, ``?`` and ``[...]`` match ``/`` too, so ``*.ml`` matches an ``.ml`` file at any depth,
``dune`` only the root ``dune``, and ``*/dune`` every nested one. Nothing else counts: no path is a
build input by its contents, by being generated, or by a default list.

WHEN IT BUILDS. Under ``trigger always``, on every merge: THE FORCED BUILD, below. Otherwise only
when the merge's own base-drift read (drift.py) leaves a build possible. It
reads two sides: the paths the PR changed and the paths the base's advance changed since their
merge base (old names of renames included; a path a rename on either side touched counts by its
other name too, since git carries an edit of the old name into the new). When either side is
empty, no build is possible under these two triggers. Otherwise the trigger decides:
``same-input`` (the default) builds when a path BOTH sides changed is a build input;
``any-input`` builds when EACH side changed some build input, the same one or not, which also
catches a clash across paths only one side changed (the PR calls, in ``b.ml``, a name the base
renamed in ``a.ml``). ``any-input`` builds more often -- replaying a month of OCANNL's merges, 17
builds against 5 (ludics-lite#635) -- so it suits a cheap command. Sides that are UNKNOWN (a compare
call that did not answer, or was cut at GitHub's 300 files with no clone to read them from) are never
"none" and build under either trigger.
"The base moved since the head's CI run" is read as "the base's tip is not in the head's history",
the drift read's own anchor: a ``pull_request`` run that already built the merge with this very tip
makes the build redundant, never wrong. Under ``same-input``, a semantic conflict across paths only
ONE side changed is outside this boundary, and stays the integration loop's to catch on the merged
tip.

THE FORCED BUILD. ``trigger always`` builds the merge commit on EVERY merge of the repository,
whatever the two sides changed, a base that has not moved included (the merged tree is then the
head's own). It is what lets a repository make this build its merge gate and take the jobs the
command covers off its ``pull_request`` CI (ship-pr's SKILL.md says which; the OCANNL wave of
2026-11-11 paid a 25 to 40 minute remote cycle for every head move). The command still runs at the
merged tree with both sides named (THE COMMAND'S CONTRACT), so it can pick its own tiers by what
changed. Because the trigger is in the config, the config is read on every merge, before the
sides are looked at: a config that cannot be read or parsed refuses a merge the drift read alone
would have let through. The boundary: an OLDER reader does not know the word and refuses the
config (exit 2) on a merge whose two sides both changed something, and reads no config at all on
a merge where one side changed nothing, so that merge lands UNBUILT. A repository therefore adds
the line only once every checkout that merges for it has this reader (ludics#936).

COMMENTS ONLY (#861). A doc-comment edit to an ``.mli`` on one side cost a 30-minute slot wait
and a 434 s build: a change of comments alone cannot clash with the other side's code, unless the
command reads comments. Whether it does is the repository's to say, so this is an opt-in per
path: each ``comments`` glob (matched as an ``input`` glob is) names build inputs whose comments
the command does not read -- no doc build over them, no output that names their line positions.
When the config has such a line and both sides are known, the trigger is read again once the
objects are fetched and the merge is textually clean, BEFORE the slot is taken: a build input
that matches a ``comments`` glob counts as changed on a side only when git's diff of that side
from the merge base (``git merge-base --all``, which must name exactly one commit) changes it in
code -- its old and new blobs, both regular files of one mode, differ by more than comments and
blanks as commentonly.py reads its language. ``same-input`` then builds only when a build input
both sides changed was changed in code on BOTH sides; ``any-input`` only when EACH side changed
some build input in code. A path both sides changed, one of them in comments only, counts as code
on that side too unless the merge's own code there (the blob in ``git merge-tree``'s tree) is the
other side's: a side can move comment delimiters over duplicated code, its own code reading
unchanged, so that the clean merge drops the other side's edit. Otherwise: no build, saying why,
and the merge proceeds. The boundary,
failing closed to a build: a path no ``comments`` glob matches, one a rename touched, one added,
deleted or changed in type or mode on that side, one past ``COMMENT_PATHS`` paths a side, a blob
over ``COMMENT_BYTES``, a language commentonly.py does not read (its own boundary: OCaml and
dune) and any git call that does not answer each count as changed in code. Sides that are UNKNOWN
are not read again: they build, as above.

HOW IT BUILDS. From a local clone of the repository: the git checkout the merge runs in, or the one
``merge -C <dir>`` names (ludics-lite#730; checked before anything is read, so a wait never ends on
it; without ``-C``, a ``--wait`` checks the working directory before the wait, #944's
``clone_preflight``), whose remote (``origin`` first) has a URL ending in the repository's ``owner/name`` (``.git`` optional,
case ignored), so an SSH host alias serves as well as github.com. No such clone is exit 2 (the refusal names
``-C``), and so is a SHALLOW clone, which may lack the merge base (run from a full clone, or ``git fetch
--unshallow``). The clone fetches ``refs/pull/<n>/head`` and the base branch as OBJECTS only -- no
destination ref, ``--refmap=`` (no remote-tracking ref moves), no FETCH_HEAD -- and the remote's
``refs/pull/<n>/head``, read back with ``ls-remote``, must be the gated head (else exit 5:
superseded), and the clone must hold it and the base tip the drift read (else exit 3). Then
everything happens in a scratch directory: a repository of its own (``git init --template=``)
that borrows the clone's objects through ``objects/info/alternates``, read only, and has its own
config, refs, index and no hooks -- so the clone's sparse-checkout, hooks and worktree list are not
the build's, and nothing is registered in the clone. There the merge commit is made (``git
merge-tree --write-tree``, ``commit-tree``; a textual conflict is exit 1) and checked out in full,
and the command runs at its root, its output to a log beside it, inside this box's run-time slot
when it has slots (``fleet-worker.sh execution slot --probe`` answers the PROBE line; ``--cpu``,
waiting for a free slot as THE SLOT WAIT below says and, for a measurement, THE WINDOW WAIT below,
under ``--deadline`` = the timeout) and bare otherwise, bounded either way. The scratch tree is removed whatever the
outcome, and one a SIGKILLed merge leaves is in pr-review's swept temporary family
(``pr-review-build.<pid>.*``). What the clone keeps is the fetched objects, which nothing names, as
after any fetch. So the revision a build tested outlives it only in the output (#1024): before the
command runs, one line names the merge commit and its two parents, the base's tip first and the
gated head second, each in full 40 hex, beside the abbreviated build-start line.

THE SCRATCH (#1751, #1833; prreview/scratchspace.py). A nonempty TMPDIR selects an existing
directory. Otherwise the checkout goes beside the receipts in ship-pr's merge-builds directory:
one build can take several GiB of a shared tmpfs. Only fixtures with state disabled and no TMPDIR
leave the choice to tempfile. The command's own environment is unchanged.

These are trusted local roots. A directory or a link to one is used. Missing state directories
are created. Any other kind or creation failure refuses the build. Only a fresh private
directory is claimed, never an existing entry. On this box watch sweeps the state root even with
TMPDIR set, and still sweeps TMPDIR or /tmp for overrides and older builds. In state only an
owned directory named pr-review-build.<pid>.<suffix> with a dead owner is scratch. Files, links
and all other kinds stay. A reused pid delays cleanup until a later watch.

Before anything is fetched, a few MiB are written there and removed. A scratch that cannot be
made or written refuses the merge, exit 3. On a full quota or volume (EDQUOT, ENOSPC) the
refusal names it and the largest directories and
files this user has there, and so does one of this module's own later writes there that fails so: the
first write reserves nothing. When a git step in the scratch fails (a repository made, the merge
written, a checkout), git's message hides the errno, so the same write is tried again, and when it
fails too, that step's message gains the same text. The boundary: space that runs out while the
configured command runs is in the command's own output, and is not read here.

THE PASSED CANDIDATE (#1723). A merge re-armed after its build passed (its ``gh pr merge`` call failed
ambiguously and left the PR open, say) does not build the identical merge again: after the plan and
before the slot probe, a pass this box recorded for the same candidate and command stands for the
build, in one ``NOT rebuilt`` line naming it and its log, and the merge proceeds on the tip as read now.
buildhistory.py's header states the candidate's key (the head, the base's TREE, their merge bases, the
merged tree) and what makes a pass stand. Only a merge's first build takes one: a refresh (BASE
FRESHNESS) always builds, and a dry run neither takes nor leaves one. A configured plan that gave NO
VERDICT leaves admission to the command (THE PLAN), so the build runs.

THE MERGE REF (#1726). A PR's CI often tested this very merge already. ``merge-ref-job`` lines name
jobs that together run everything ``command`` runs except what ``merge-ref-rest`` runs, or everything
(``nothing``). When each of them passed on this build's own candidate, the box runs the rest command
instead of ``command``, in the slot and under every rule ``command`` has, or, with ``nothing``, builds
nothing and takes no slot; one ``NOT re-tested`` line names the runs. Without these lines no CI job is
read and none stands in for the build; this box's own passes (THE PASSED CANDIDATE) are reused either
way. It is an allowlist, all of which must hold, else ``command`` runs, the reason said in one line:

* a merge's first build, never a refresh or a dry run, after a plan (when configured) that gave a
  verdict: ``unadmitted`` has refused by then, and NO VERDICT leaves admission to ``command``;
* no pass of this box stands already (THE PASSED CANDIDATE), which is read first, and the box's whole
  history was read and holds no unresolved attempt of ``command`` on this candidate (buildhistory.py,
  NO UNRESOLVED ATTEMPT): a CI green never goes over a red the merge already refused on here, nor over
  a history that could hold one (another box's is not read);
* the base tip and the merged tree hold the same ``.github`` directory, so the PR does not change the
  workflows or actions that vouch for it;
* mergeref.py's BOUNDARY, which names the commit each job tested;
* that commit's first parent and tree, with the gated head, make this build's own candidate
  (buildhistory.py's key: an equal tree reached from another base tree or merge base is another one).

The project vouches that its jobs run what ``command`` runs, on an OS it accepts, for every base
branch its PRs have: this reader compares no commands. What only ``command`` checks, an owed run's
record included, belongs in ``plan`` or in ``merge-ref-rest``. A cheap tier can run in ``plan``, before
its verdict line, and cost no slot: a failure there exits nonzero, which is NO VERDICT, so ``command``
runs. A green gate, ``--override`` and ``--allow-no-verdict`` are no evidence here. No receipt is
written for the jobs; a pass of the rest command stands for that command only.

THE SLOT WAIT (#1724). The slot's ``--wait``, how long the build waits for a free slot, is
``SLOT_WAIT`` (30 min) without ``--wait``, and under ``--wait`` what is left of its ceiling when the
build starts, never less than ``SLOT_WAIT`` -- the same bound as THE WINDOW WAIT's, so a merge build
(minutes) on a saturated box waits within the budget the merge was given instead of refusing at 30
minutes for a re-arm. ``merge --slot-wait <seconds>`` (and ``merge-build``'s), else
``SHIP_PR_MERGE_SLOT_WAIT``, sets it outright, shorter or longer: whole seconds, at least 1 and at
most ``SLOT_WAIT_MAX`` (a day, which also caps the default; knobs.py). It sets
the free-slot wait only; the window wait keeps its own bound. A slot that refuses (exit 1, its
``EXECUTION SLOT REFUSED`` line forwarded above; or exit 4, the anchor's registry unread, its lines
forwarded too) leaves the build unstarted: exit 3, and the refusal
names the wait it had, what set it, and the override.

MERGE TURNS (#1921). ``.github/ship-pr-merge-turns`` on the default branch, holding the one line
``lease fleet`` (blank lines and ``#`` comments aside; anything else is exit 2), makes every merge of a
repository with this config take the fleet merge lease before it reads the base: merge.py's MERGE LEASE.
It is a file of its own because ``merge --wait`` reads this config only after its CI wait, in the
code it started with, and an older reader refuses any new line here but never opens that file. It is not
read where the config itself has ``lease fleet``. The repository's other merges wait behind a turn, so a
turn's build does not wait longer under ``--wait``: THE SLOT WAIT and THE WINDOW WAIT are each ``SLOT_WAIT``,
and only an explicit override changes the first. There is one attempt: a build the slot did not start ends the merge with
exit 3, the lease goes back, and the refusal is one line that names the command to run again
(``_slot_refusal``). It is never queued again here, because the slot does not say which wait ran out.

THE WINDOW WAIT (ludics-lite#764). A measurement holding the box (a window) is waited for by the
slot (``--wait-window=<n>``, fleetworker/slot.py), never by this module, for ``n`` =
``SLOT_WAIT`` (30 min) without ``--wait``, and under ``--wait`` what is left of its ceiling when the
build starts -- the gate's own deadline, a recovery's extension included -- but never less than
``SLOT_WAIT``, so a merge whose CI wait used its ceiling up waits as long as before. The ceiling
bounds that wait only: the free-slot wait (THE SLOT WAIT) and the build's timeout stay their own, so it is
no deadline for the whole command. The slot names each measurement it waits for (its request id,
coordinator, worker and issue) the moment it finds it: the wrapper's two streams are this
process's stderr, not captured, so those lines reach the caller as said, not after the wait.
The build's deadline and status file decide the verdict, as below.
THE SHORT LANE (#1749; fleetworker/slot.py's): a build whose configured ``timeout`` is within
``SHORT_BOUND`` (config.py, 1800 s: the default 1200 and OCANNL's 1800 both are) declares
``--short``, so the box's short-batch lane, which full-suite legs never take, may take it; its
deadline stays its ``timeout``, so the declaration never ends a build sooner than without it. A
longer ``timeout`` runs as an ordinary batch, and the build's first line says which.
The slot also takes ``--own-checkout <the clone>`` (#875; fleetworker/slot.py's THE OWN
MEASUREMENT): a measurement on this box that the registry binds to the worker whose standing
reservation is this clone concludes only once that worker reports its EXECUTION_RESULT, so the slot
refuses the build (exit 5, nothing run) rather than wait for itself, and merge ends with exit 4,
saying to conclude it first. Any other measurement is waited for as before. ``merge-build --recheck-only``
runs its command under a wrapper name of its own (``recheck_run``), which the slot reads: the check a
worker owes before its measurement starts is let past that measurement until its hold opens (slot.py's THE
CHECK BEFORE THE HOLD). A real merge build, and the full dry run, are refused as above.

THE CONFIG NOTE (ludics-lite#730). The config is the DEFAULT BRANCH's copy, so a PR that adds or
changes it is never judged by its own copy (#738 added the file and printed no merge-build line at
all). When the drift read's PR side names ``CONFIG_FILE`` (by either name of a rename), merge says
so in one ``NOTE`` line naming the copy that judged it -- absent there, or read below -- and the
dry run (below) that shows the PR's own copy judging the same pair. The boundary is that PR side: an UNKNOWN one (a compare that did not answer,
GitHub's 300-file cap) says nothing, and no read is made for the note.

THE DRY RUN (ludics-lite#751, ``pr-review.sh merge-build``, prreview/mergedry.py): this build
alone, for a base and a head revision in a local checkout, under a config file given or the default
branch's. It reads no PR and fetches nothing; its two sides are git's diff from their merge base
(mergedry.py states how that stands in for the drift read), and the trigger, the scratch build and
the verdicts are this module's. Its exit is the one merge's build step would make: 0 the merge
would proceed (PASSED, or no build), 1 refused, 2, 3 and 4 as below. ``--plan-only`` runs the
config's plan alone, and ``--recheck-only`` its recheck and a due guard (mergedry.py).

THE COMMAND'S CONTRACT. The command runs with its cwd at the root of the merged tree, which is the
work tree of a git repository whose ``HEAD`` is the merge commit, detached. Its FIRST parent is the
base's tip and its SECOND the PR's gated head, and the environment names both plus the target
branch and whether this is a refresh (for ``plan``, ``command`` and ``recheck``, always set and
replacing any value inherited from the caller's environment; an absent ``SHIP_PR_MERGE_BASE_REF``
or ``SHIP_PR_MERGE_REFRESH`` means an older ship-pr):

    SHIP_PR_MERGE_BASE_SHA     the base's tip, as the drift read it (full SHA in this repository)
    SHIP_PR_MERGE_HEAD_SHA     the PR's gated head (full SHA in this repository)
    SHIP_PR_MERGE_BASE_REF     the PR's target branch name, bare as GitHub reports it (in a dry run, mergedry.py's
                               THE BASE'S NAME: ``origin/main`` is ``main`` here too). Read it whole:
                               one that starts ``origin/`` can be a branch of that name
    SHIP_PR_MERGE_REFRESH      ``0`` on a first build (and dry runs), ``1`` on a refresh (re-check of a moved base)

So ``git merge-base "$SHIP_PR_MERGE_BASE_SHA" "$SHIP_PR_MERGE_HEAD_SHA"`` and a diff of either side
against it work there. A command that picks its own tiers by what each side changed reads these,
not its guess of the parent order. Its stdin is ``/dev/null``; its stdout and stderr are the
build's log. Git's repository-selection variables are cleared (below); the rest of merge's
environment is inherited. Pass reuse (THE PASSED CANDIDATE, ``buildhistory.py``) and THE MERGE REF
continue to key on git content and command text alone, not environment variables, while ``plan``
always runs first with the current target branch and refresh flag (so target- or refresh-dependent
admission belongs in ``plan``).

THE PLAN (#1218). A build can owe what it does not run -- OCANNL's owes a cross-cutting change a
recorded full-suite run, and refuses without one -- and a merge learned that only from the build,
after a slot wait and the build's own time. A ``plan`` line names a read-only query of the
candidate merge that says so first. When the build is to run, once the merge commit is written
and before the slot probe, the plan runs under THE COMMAND'S CONTRACT (the merge commit checked
out, its parents, the environment, stdin) in a checkout of its OWN: a repository beside the
build's, made as the build's is (HOW IT BUILDS), borrowing the clone's objects and the build
repository's, and removed before the slot probe. So what the plan writes in its tree, a submodule
it checks out included, never reaches the build's; what it writes elsewhere is the command's
business, as TRUST says. It runs BARE -- never in a slot, nor waiting for a measurement window: a
plan is a query of about a minute, and taking no slot is its point -- bounded by
``plan-timeout``, its output to ``plan.log`` (shown, and retained as LOG RETENTION retains the
build's). Its verdict is its exit status and the ONE line of its output (stdout and stderr
together) that starts ``ship-pr-merge-plan:``, matched whole against a fail-closed allowlist of
three shapes:

    ship-pr-merge-plan: nothing-owed          the merge owes no run past the build: building
    ship-pr-merge-plan: admitted [<what>]     it owes <what> (free text, shown) and a record
                                              admits it: building
    ship-pr-merge-plan: unadmitted [<what>]   it owes <what> and no record admits it: REFUSED,
                                              exit 1, the line in the refusal, with no slot
                                              taken and nothing built; ``--override`` does not
                                              go over it (the shared red it is for is a build's)

Anything else is NO VERDICT, said as which of this closed list it is, and the merge goes on to the
build exactly as without a plan: the plan could not be started (its checkout included); the
supervisor hit the bound (a timeout regardless of the status written); the plan exited nonzero
within the bound (including 124 or 127, and its verdict line is ignored); its wrapper ended
before it did; it printed no such line; it printed more than one; its one line
matches no shape (a line past ``SHOWN_BYTES`` is never read whole, so never matches); its output
could not be read. So a plan never admits a merge -- the build keeps owning admission, whatever
the plan said -- and refuses one only by its own ``unadmitted``. The plan runs only where a build
runs: no build, no plan; THE BASE ALONE does not run it again. A config without a ``plan`` line
runs none and prints nothing of one.

THE BUILD DEADLINE (#1291). A deadline from the supervisor or the slot takes precedence over
any status written by the build. The outer exit 124 means a deadline. An in-time command's exit
124 is recorded in its status file and the inner wrapper returns 1 to reserve that outer code.
A started build past the deadline has no verdict (exit 4 for the merge build) and its receipt
says ``overran``. An attempt whose command never started records ``unstarted``. The retained status
file preserves the command's raw status for diagnosis.

HOSTS AND CLONES -- the boundary. The merge build runs on POSIX hosts (the fleet's macOS and Linux
boxes); under Windows a merge that needs one is refused (exit 2), so nothing below has a Windows
branch. It needs a FULL clone: a shallow one may lack the merge base, and a partial one (a promisor
remote) holds objects only as promises the build's repository cannot redeem, so both are refused
(exit 2) rather than deepened or materialized here. A read of either, or of the clone's remotes, that
git does not answer is exit 3, never a full clone (ludics#2104). Deepening is declined, not deferred: it would
rewrite the caller's clone (its ``shallow`` file, or its promisor packs) as a side effect of a merge,
the one lasting change to the clone this build otherwise never makes; ``git fetch --unshallow`` is
the caller's to run. Git's repository-selection variables (``GIT_DIR``, ``GIT_WORK_TREE``, ...) are
cleared for every git call and for the build, so an inherited one aims nothing at the caller's
repository.

INTERRUPTS -- the recovery boundary. From before the scratch is made to the moment it is gone,
SIGTERM and SIGHUP to merge (and SIGINT while it has Python's default handler, so not when merge was
started with it ignored) end whatever child is running -- a setup git call, the slot probe, or the
build -- by its process group (SIGTERM, then SIGKILL five seconds later), then remove the scratch,
and end merge with 128+n (SIGINT: a KeyboardInterrupt), nothing merged (AFTER THE LANDING says its
own). Every child runs in a
session of its own, so this is the only way a signal reaches it. A signal that lands while a child
is being spawned or its group ended, or while the scratch is being made or removed, is held until
that step ends and acted on at the next spawn or at the end, so neither a child nor a scratch
escapes between two steps. Outside the boundary: SIGKILL (a running git call is left to finish on
its own bound-less, and the scratch to ``watch``'s sweeper), a process that leaves the group
(``setsid``, a daemon git starts for itself, such as ``gc --auto``), and a signal before the build's
decision or after the scratch is gone, which is merge's own default handling.

TRUST. The command is the repository's own configuration, read from its default branch: it is
trusted as a developer's build is, and the scratch repository is a place to build, not a sandbox.
A git write the command makes lands in the scratch repository; a command no exec can take (a
NUL in it, past the argument limit) is a config error (exit 2); anything else it does (a write
outside its tree, a network call, a process it detaches with ``setsid``) is the command's
business, as it would be from a developer's shell.

LOG RETENTION (#1188, #1263, #1293, #1341). Under ship-pr's state directory (budget.budget_dir),
independent of ISSUE_WAVE_STATE, each candidate has a directory at
``merge-builds/logs/<owner>--<repo>/<pr>/<head>/<base>/``. Its ``build``, ``base`` and ``plan``
subdirectories hold the latest published attempt of each command in a unique directory.
Each attempt holds the corresponding ``<command>.log`` and ``<command>.status``. The latter is
the command's raw exit status, including for the plan. The plan's verdict text is in ``plan.log``.
Dry runs naming a repository use ``dry-run``, ``plan-only`` or ``recheck-only`` in place of the PR. Config-only dry
runs and fixtures explicitly disabling state have no durable directory, as with history.

Before scratch cleanup, copy both files aside (a missing log or status becomes an empty file)
and publish the directory with one rename. Writers for the same candidate and command kind
serialize. The attempt directory is printed and recorded as ``log_dir`` in the JSONL build
receipt, including for failures and slot refusals, before the old attempt path is removed
by rename and its files deleted. A copy error refuses with exit 3 and leaves the previous
pair in place. To enforce the retention bound, a retirement error refuses with exit 3 even when
the build passed, and that pass never stands for a later merge (THE PASSED CANDIDATE). The new
receipt still names the published pair. A missing attempt path means
its evidence was replaced or removed. Legacy receipts point at the candidate directory and
cannot identify a particular attempt. A stale-build
or refresh refusal reports the attempt paths of the build logs already retained by the gate.
Directories for distinct candidates and legacy head-only artifacts remain until manual removal.
An interruption before publication may leave staging files, and one after publication may leave
the old pair too. A completed retry clears both. On POSIX, ``watch`` also sweeps this box's logs
at most once a day. It walks the fixed repository/run/head/base/command layout of real
directories and reads only metadata and entry names. It reaps only real ``.pending`` and
``.retired`` directories whose contents are limited to that command's regular log/status files.
The staging entries and the command directory must all be more than seven days old because
renaming a previous attempt to ``.retired`` changes the command directory's mtime, even if the
pair is older. It checks again with the existing command lock held, skipping a contended or
unreadable lock. A future retry can recreate staging, and a retry waiting to take the lock has
yet to stage anything. The sweep makes no PR-state query, follows no symlinks within the logs
tree, and leaves published paths, receipts, locks, and legacy artifacts alone. Cleanup is best
effort and a box needs a state-enabled ``watch`` to sweep. Retention can only
publish evidence once the attempt reaches the copy step. Recovery after host or filesystem
failure is outside this boundary.

DIAGNOSTIC SCAN -- the boundary. In addition to the bounded head/tail display, scan the complete
log in bounded chunks for physical lines whose first SHOWN_BYTES bytes, decoded as UTF-8 with
replacement, match ``^\s*(?:HARNESS\b.*\bexit:|FAIL\b)``. No ANSI stripping, multiline parsing,
or other failure wording is read. Show every matching line, each cut at LINE_CHARS; only the
ordinary head/tail output is capped in line count. This is diagnostic only,
never a verdict. The head/tail may repeat these lines.

VERDICTS. Passed: the merge proceeds. Failed (any nonzero status): exit 1, refused, with the build
output (its first and last lines when long, each line and each end bounded in bytes). Not finished
within the bound: exit 4, saying how far it got (the size of its output and its last lines) and what
buildhistory.py has of the command on this box, which says whether a re-run is likely to repeat the
overrun (#982). Could not run (the slot refused, a fetch or git step failed): exit 3.
After the command ends, however it ends, its process group is ended too, so a process it left
behind does not outlive the merge; interrupted, see INTERRUPTS. Each build judges its own base tip.
BASE FRESHNESS says when merge refreshes that verdict. One flag reaches a failed build, and only
as THE BASE ALONE says.

THE BASE ALONE (#860). A red the base's tip already has (a scan the command runs, failing on
master) fails every merge build that triggers, so without this no PR could merge over it, cited
``--override`` or not, until the base's fix landed. So when the merge's build FAILS, the same
command runs once more, in a fresh repository at the same absolute path (the merge's tree is
renamed aside), on a commit whose tree is the base tip's alone and whose parents and environment
are the merge's (THE COMMAND'S CONTRACT), so a command that picks its tiers by what each side
changed picks the same ones. Its verdict:

  passed                    the failure is the merge's own: refused (exit 1), as before.
  failed the same way       the same exit status, and every failing-test and failing-check
                            identity and remaining literal line from the merge's log is in the
                            base's:
                            the failure is the base's. Without ``--override`` refused (exit 1),
                            saying so and naming the flag; with it, the merge proceeds, and merge
                            announces what it went over with the gate's override, before the call.
  failed otherwise          another status, a line of the merge's log the base's lacks (shown,
                            up to NAMED_LINES), a log over COMPARED_BYTES or unreadable (never
                            compared, so never the same), or a log with no evidence (below):
                            refused (exit 1), override or not.
  no verdict                (its setup failed, the slot refused, its timeout): refused, exit 1
                            without ``--override``; with it, 4 past the timeout and 3 otherwise,
                            since what decides the merge was not read.

Recognised forms (closed, #1359). When the merge log has a ``FAIL  <label>`` line (two spaces and a
label that starts with a nonspace), compare failing labels verbatim, with multiplicity because
the same invocation can run twice. The identity includes the full current harness header
``HARNESS <path> (<tier>; bash <major>.<minor>
<interpreter>)`` (optionally with `` --only '<selector>'`` after the path). Paths use ASCII letters,
digits, underscores, dots, slashes and hyphens; tiers omit dots and slashes. The scope ends at the matching
``HARNESS <path> exit: <digits>``. Both delimiter lines also compare literally. The only other
recognised forms are:

* ``PASS  <label>`` with the same label shape, ignored.
* One line immediately after FAIL with exactly six leading spaces and a nonspace next character,
  ignored as reporter detail (scratch paths, PIDs, slot numbers).
* ``EXECUTION SLOT <box>: inside slot <index> of <capacity>, held by an enclosing batch, for: <command>``.
  Mask the positive decimal slot index, keeping box, capacity and command.
* ``  real fleet run: <absolute path>; background record: <absolute path>``. Ignore the line when
  both generated record paths are absolute, with exactly two leading spaces and no semicolon in
  either path. The writer is OCANNL's ``tools/test-test-run-last.sh:984`` at staging ``649c3d1f``.

The harness delimiters are the OCANNL ``tools/test-harnesses.sh`` format. Every other line,
including malformed markers, slot refusals, additional indented lines and unfamiliar failure
wording, compares literally with multiplicity. With no recognised FAIL in the merge log, compare
both logs literally as before, line for line with multiplicity.

Timings (closed, #1436). In either comparison, the wall-clock figure is masked in exactly three
whole-line forms, and every other part of the line still compares:

* ``--- <secs>s: <module>``, scripts/run-python-tests.py's per-module time: ``<secs>`` is
  ``<digits>.<three digits>``, ``<module>`` dotted Python identifiers (``str.isidentifier``, as
  the runner checks them).
* ``Ran <N> test(s) in <secs>s``, unittest's runner summary, with the same ``<secs>``. The tally
  ``<N>`` is kept.
* ``run-python-tests.py: <k> of <n> shards failed (<secs>s): <shards>``, its ``--all`` summary:
  ``<secs>`` is ``<digits>.<one digit>``, ``<shards>`` one or more ``<i>/<n> (exit <status>)``
  joined by ``, ``; the counts and the failed-shard list are kept.

When the merge's log holds one of these lines, a "same way" verdict says the timings were masked.

The boundary: no other number is read as a timing, and a near miss (another precision, a
trailing word, a missing module) compares literally. Outside a closed unittest run (below), a
change to a test tally, a SKIP line, a passing test's report line or a traceback's line number
can still cause a refusal.

Python runner reports (closed, #1536). scripts/run-python-tests.py delimits each unittest run it
makes and ends it with its failing-test summary (that script's docstring), so a PR that adds,
renames or moves a test can go over a red the base shares. Before either comparison, both logs
are read for runs, in exactly these whole-line forms, ``<token>`` 16 lowercase hex digits:

* ``run-python-tests.py: unittest run <token> begins`` opens a run.
* ``run-python-tests.py: unittest run <token> failing test: <KIND> <class> <id>``, KIND one of
  ``FAIL``, ``ERROR``, ``UNEXPECTED-SUCCESS``, ``<class>`` one nonspace word and ``<id>``
  starting with a nonspace.
* ``run-python-tests.py: unittest run <token> ends: <N> failing`` (``<N>`` 0, or up to nine digits
  with no leading zero).

A run is read only when a shard header (below) names its token: only run-python-tests.py --all
prints one, with the shard's failure line after the run, so a run with no exit record (a
``--modules`` or ``--shard`` invocation, whose process can fail after a clean report) is never
read, and a merge log holding one is refused (below). A run closes only at the first begin or end
line of its own token after its begin line, when that is an end line and exactly the ``<N>`` lines
just above it are failing-test lines of that token and the line above those is not one. A closed
run, begin to end, compares as its failing tests alone (``<KIND> <class> <id>``), counted, in a
scope no literal line shares; nothing else in it is read: unittest's report and tracebacks, the
``--- <secs>s`` lines, whatever the tests print, and runs nested in it (another token). A run that
does not close (the count does not match, the log ends or its token begins again first, the run
died: the tests' watchdog exits 1 and prints no end line) is no run: its lines compare as before,
its markers with the token masked. And when the merge's log holds any begin or end line outside a
closed run (a run no shard header names, or one that did not close), the comparison refuses,
override or not, naming them: that run's outcome was not read, and a process can fail after a clean
report or before its first test. A shard's two records name its run by token (run-python-tests.py
prints them, outside the run) and are keyed by that run wherever they stand, so the tests' startup
and shutdown output, which compares literally, does not move them:

* ``Python shard <i>/<n>: <M> modules, run <token>`` (``<n>`` with no leading zero) compares with
  the token masked, and with ``<M>`` masked too when a closed run of that token is in the log.
* ``run-python-tests.py: shard <i>/<n> failed (exit <status>), run <token>`` compares, when a
  closed run of that token is in the log, as one key per failing test of that run (shard,
  status and test), or as the one key "no failing test" when it named none; so each failing
  test of a failed shard needs a witness in the base's same shard and status, and a base
  shard may fail more. With no closed run of its token (the child died before or during its
  run), it compares as the line with the token masked, never as a shard with a run.

A header or failure line without ``, run <token>`` (a runner before #1536) is a literal line.

The ``--all`` summary stays literal. The runner writes every one of these lines after a newline, so
a record is read only as a whole line: text written with no newline before it stays a line of its
own. A line after a closed run is never the detail line of a harness FAIL before it. The boundary:
the identity is the test, its outcome and its exception's class, not the message, so the same test
failing the same exception differently on both sides reads as the same failure, as a harness label
does; the override's reason names it. A log with no closed run compares exactly as before #1536,
and a run on one side only (a base before #1536) is a failing test the other lacks.

Evidence on each side (#1382). An override names what it goes over, so a comparison needs
something to compare on BOTH sides: each log must hold at least one nonblank line. When the merge
log has a recognised FAIL that line is a failing-check identity, which the base's must then hold
too; otherwise any nonblank line is the evidence, since a command outside the harness format (a
scan, a compiler) states its failure in its own words. A log that is empty or whitespace only on
either side refuses, override or not (exit 1), naming the silent build or builds. The boundary:
this reads only whether a line is blank, never what a nonblank line says, so a command that prints
a banner and fails silently still compares on its banner.
The override's reason names the failure for the reader (merge.py). The dry run (THE DRY RUN)
takes no override, so a shared failure is its exit 1.
"""

import bisect
import contextlib
import fnmatch
import os
import shlex
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path
from types import FrameType
from typing import Literal, NoReturn, assert_never
from uuid import uuid4

from ludics import cli, fs, grammar, proc
from ludics.prreview import budget, buildhistory, commentonly, evidence, mergeref, scratchspace
from ludics.prreview.branchtip import FULL_SHA
from ludics.prreview.clock import Clock, clock_from_env
from ludics.prreview.core import GhFailed, GhOk, GhSession, GhUnanswered, fail, warn
from ludics.fleetworker.config import SHORT_BOUND
from ludics.prreview.knobs import SLOT_WAIT_MAX
from ludics.prreview.drift import Drift
from ludics.prreview.fleetpath import fleet_worker_path
from ludics.prreview.gate import github_file_absent
from ludics.prreview.mergelease import TTL as LEASE_TTL

CONFIG_LEAF = "ship-pr-merge-build"
CONFIG_FILE = f".github/{CONFIG_LEAF}"
TURNS_LEAF = "ship-pr-merge-turns"
TURNS_FILE = f".github/{TURNS_LEAF}"  # MERGE TURNS
DEFAULT_TIMEOUT = 1200
GUARD_TIMEOUT = 60
PLAN_TIMEOUT = 300  # THE PLAN's default bound
POST_MERGE_TIMEOUT = 300  # AFTER THE LANDING's bound
MAX_TIMEOUT = 86400  # a day: a larger `timeout` is a config error, refused before anything is built
# The least a free slot (THE SLOT WAIT) and a measurement holding the box (WINDOW WAIT) are waited for. Equal to,
# but not defined from, fleetworker/execution.py's BATCH_SLOT_WAIT: that is a worker batch's whole slot wait,
# rendered into briefs and assignments, while this is the default floor of both of the merge build's waits under
# `merge --wait`'s ceiling; its override (--slot-wait, SHIP_PR_MERGE_SLOT_WAIT) changes the free-slot wait only.
# So either may move alone (#1766).
SLOT_WAIT = 1800
SLOT_WAIT_FLAG = "--slot-wait"  # THE SLOT WAIT's override, merge's and merge-build's
SLOT_WAIT_VAR = "SHIP_PR_MERGE_SLOT_WAIT"  # and its variable, which the flag wins over
FETCH_TIMEOUT = 600
# git's option for a read of the commits GitHub names: a clone's own ``refs/replace/*`` would answer for
# them, and the build's repository, which borrows objects and no refs, does not see it.
AS_WRITTEN = ["--no-replace-objects"]
GIT_TIMEOUT = 300
PROBE_TIMEOUT = 60
OWN_STATUS = 5  # `execution slot --own-checkout`'s refusal, the command never run (fleetworker/slot.py)
SHOWN_HEAD = 100  # a long build log is shown as its first and last lines
SHOWN_TAIL = 100
SHOWN_BYTES = 64 * 1024  # at most this much is read from each end of a long log
LINE_CHARS = 1000  # a longer line is shown cut
NAMED = 10  # a side's build inputs are named up to this many in the build's reason
OVERRUN_LINES = 20  # an overrun's last lines shown: how far it got
NAMED_LINES = 20  # THE BASE ALONE: the merge's lines the base's log lacks, shown up to this many
COMPARED_BYTES = 16 * 1024 * 1024  # THE BASE ALONE: a log over this is never read as "the same"
COMMENT_PATHS = 200  # COMMENTS ONLY: a side's paths past this many are read as changed in code
COMMENT_BYTES = 4 * 1024 * 1024  # COMMENTS ONLY: a blob over this is read as changed in code
TRIGGERS = ("same-input", "any-input", "always")
BASE_SHA_VAR = "SHIP_PR_MERGE_BASE_SHA"  # THE COMMAND'S CONTRACT: the merge commit's first parent
HEAD_SHA_VAR = "SHIP_PR_MERGE_HEAD_SHA"  # and its second
BASE_REF_VAR = "SHIP_PR_MERGE_BASE_REF"  # the PR's target branch name, bare as GitHub reports it
REFRESH_VAR = "SHIP_PR_MERGE_REFRESH"  # "0" on a first build, "1" on a refresh (re-check of a moved base)
PR_VAR = "SHIP_PR_MERGE_PR"  # AFTER THE LANDING: the merged PR's number

_LINE = re.compile(r"([a-z]+(?:-[a-z]+)*)(?:[ \t]+(.*))?")
_FLOOR = re.compile(r"[1-9][0-9]{0,%d}" % (grammar.MAX_DIGITS - 1))  # THE GRAMMAR FLOOR's N
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_EVIDENCE = re.compile(rf"({evidence.NAME.pattern})[ \t]+(\S.*)")  # THE EVIDENCE LIST's name, and its text or glob
_MERGE_REF_JOB = re.compile(r"([A-Za-z0-9_.-]+\.ya?ml)[ \t]+(\S.*)")  # THE MERGE REF's job
NOTHING = "nothing"  # merge-ref-rest's word for no command
# Run by `sh -c`: a marker that the command is starting (its mtime is where the build's own time
# starts, a slot's and a window's waits left behind), the command, its output to the log, and its
# status to a file. Only a deadline may surface as outer exit 124 (THE BUILD DEADLINE).
# A word after the status path names the PR in the slot's holder record (`build_of`).
_WRAPPER = (
    ': >"$3.started"; printf "merge build: %s command started\\n" "${3##*/}" >&2; '
    'sh -c "$1" >"$2" 2>&1 </dev/null; rc=$?; printf "%s\\n" "$rc" >"$3"; '
    'if [ "$rc" -eq 124 ]; then exit 1; fi; exit "$rc"'
)
_WRAPPER_NAME = "merge-build"
_RECHECK_NAME = "merge-recheck"  # its name for merge-build --recheck-only's command (`recheck_run`)
_RECHECK_LOGS = "recheck-only"  # that run's `_Subject.dry_logs`
# THE PLAN's run: the command, its output to the log, its status to a file (no status file: it
# never ended on its own -- its bound, or the wrapper's own failure).
_PLAN_WRAPPER = 'sh -c "$1" >"$2" 2>&1 </dev/null; rc=$?; printf "%s\\n" "$rc" >"$3"; exit "$rc"'
_PLAN_WRAPPER_NAME = "merge-plan"
PLAN_PREFIX = "ship-pr-merge-plan:"  # THE PLAN: a line starting so is a verdict line
_PLAN_VERDICT = re.compile(r"ship-pr-merge-plan: (?:nothing-owed|(admitted|unadmitted)(?: ([^\s].*))?)")
_BUILD_OF = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*")


type Trigger = Literal["same-input", "any-input", "always"]
type MergeRef = Callable[[], tuple[mergeref.Tested, ...] | str]  # mergeref.tested's answer, read when called


@dataclass(frozen=True)
class Listed:
    """One run of THE EVIDENCE LIST: its name, what to run, and the globs of the paths that owe it."""

    name: str
    what: str
    inputs: tuple[str, ...]


@dataclass(frozen=True)
class BuildConfig:
    command: str
    inputs: tuple[str, ...]
    timeout: int = DEFAULT_TIMEOUT
    trigger: Trigger = "same-input"
    comments: tuple[str, ...] = ()  # COMMENTS ONLY's globs
    plan: str | None = None  # THE PLAN's command; None: no plan, the build as before
    plan_timeout: int = PLAN_TIMEOUT
    recheck: str | None = None
    fleet_lease: bool = False
    merge_ref_jobs: tuple[mergeref.Job, ...] = ()  # THE MERGE REF; none: nothing is read
    merge_ref_rest: str | None = None  # None beside jobs: they leave nothing
    guard: str | None = None
    guard_inputs: tuple[str, ...] = ()
    post_merge: str | None = None  # AFTER THE LANDING's command
    evidence: tuple[Listed, ...] = ()


@dataclass(frozen=True)
class AboveGrammar:
    """A config whose ``requires-grammar`` line (``line``) needs a grammar above this checkout's."""

    need: int
    line: int


def floor_refusal(found: AboveGrammar, where: str) -> str:
    """What a merge says of a config requiring a grammar this checkout does not read."""
    return (
        f"{where} requires ship-pr-merge-build grammar {found.need} (line {found.line}), and this pr-review"
        f" reads grammar {grammar.VERSION}: refresh this box's skills checkout (fleet-worker.sh refresh <box>;"
        " from a separate worktree, update it or run from a current checkout) and run it again."
    )


def build_of(command: Sequence[str]) -> str | None:
    """The ``owner/name#n`` a slot's holder record names as the PR whose merge build holds the slot,
    or None: a command of ``_run``'s exact shape, and nothing else (a dry run names no PR)."""
    if len(command) != 8 or command[0] != "sh" or command[3] != _WRAPPER_NAME:
        return None
    return command[7] if _BUILD_OF.fullmatch(command[7]) else None


def recheck_run(command: Sequence[str]) -> bool:
    """Whether ``command`` is the one ``_run`` gives the slot for ``merge-build --recheck-only``: its exact
    shape and its whole wrapper, and nothing else (slot.py's THE CHECK BEFORE THE HOLD)."""
    return len(command) == 7 and list(command) == _wrapped(_RECHECK_NAME, *command[4:])


def _wrapped(name: str, command: str, log: str, status: str) -> list[str]:
    """``command`` under ``_WRAPPER``, which goes by ``name``."""
    return ["sh", "-c", _WRAPPER, name, command, log, status]


def parse_config(text: str, where: str) -> BuildConfig | AboveGrammar | None:
    """The config's lines (the module docstring's grammar), AboveGrammar for one requiring a
    grammar this checkout does not read (nothing past its header read), or None -- having said
    why -- for a file that is not one."""
    command: str | None = None
    inputs: list[str] = []
    comments: list[str] = []
    timeout: int | None = None
    trigger: Trigger | None = None
    plan: str | None = None
    plan_timeout: int | None = None
    recheck: str | None = None
    fleet_lease = False
    merge_ref_jobs: list[mergeref.Job] = []
    merge_ref_rest: str | None = None
    guard: str | None = None
    guard_inputs: list[str] = []
    post_merge: str | None = None
    owed: dict[str, str] = {}
    owed_inputs: dict[str, list[str]] = {}
    need: int | None = None
    first = True
    for n, raw in enumerate(text.split("\n"), 1):
        line = (raw[:-1] if raw.endswith("\r") else raw).strip(" \t")
        if not line or line.startswith("#"):
            continue
        m = _LINE.fullmatch(line)
        key = m.group(1) if m else ""
        value = (m.group(2) or "").strip(" \t") if m else ""
        # THE GRAMMAR FLOOR, judged before any line this reader may not know.
        if key == grammar.HEADER:
            if not first or not _FLOOR.fullmatch(value):
                warn(
                    f"{where}'s line {n} is not a grammar floor pr-review reads: `requires-grammar <N>`, N from 1",
                    f"to 999 with no leading zero, once, as the file's first line that is not blank or a # comment: {line}",
                )
                return None
            if int(value) > grammar.VERSION:
                return AboveGrammar(int(value), n)
            need, first = int(value), False
            continue
        first = False
        since = grammar.MERGE_BUILD_SINCE.get(key, 1)
        if since > (need or 1):
            warn(
                f"{where}'s line {n} uses `{key}`, which ship-pr-merge-build grammar {since} introduced, but the file",
                f"requires grammar {need or 1}: open it with `requires-grammar {since}`, so a checkout older than that",
                "refuses on the floor rather than on this line.",
            )
            return None
        if key == "command" and value:
            if command is not None:
                warn(f"{where} names a second command line; a merge build runs one command: {line}")
                return None
            command = value
        elif key == "guard" and value:
            if guard is not None:
                warn(f"{where} names a second guard line")
                return None
            guard = value
        elif key == "guard-input" and value:
            guard_inputs.append(value)
        elif key == "post-merge" and value:
            if post_merge is not None:
                warn(f"{where} names a second post-merge line: {line}")
                return None
            post_merge = value
        elif key == "evidence" and (listed := _EVIDENCE.fullmatch(value)):
            if listed.group(1) in owed:
                warn(f"{where} names the evidence {listed.group(1)} twice: {line}")
                return None
            owed[listed.group(1)] = listed.group(2)
        elif key == "evidence-input" and (listed := _EVIDENCE.fullmatch(value)):
            owed_inputs.setdefault(listed.group(1), []).append(listed.group(2))
        elif key == "recheck" and value:
            if recheck is not None:
                warn(f"{where} names a second recheck line: {line}")
                return None
            recheck = value
        elif key == "lease" and value == "fleet":
            if fleet_lease:
                warn(f"{where} names a second `lease fleet` line")
                return None
            fleet_lease = True
        elif key == "merge-ref-job" and (named := _MERGE_REF_JOB.fullmatch(value)):
            job = mergeref.Job(named.group(1), named.group(2))
            if job in merge_ref_jobs:
                warn(f"{where} names one merge-ref-job twice: {line}")
                return None
            merge_ref_jobs.append(job)
        elif key == "merge-ref-rest" and value:
            if merge_ref_rest is not None:
                warn(f"{where} names a second merge-ref-rest line: {line}")
                return None
            merge_ref_rest = value
        elif key == "input" and value:
            inputs.append(value)
        elif key == "comments" and value:
            comments.append(value)
        elif key in ("timeout", "plan-timeout") and value:
            if (timeout if key == "timeout" else plan_timeout) is not None:
                warn(f"{where} names a second {key} line: {line}")
                return None
            # The length first: a few thousand digits is a ValueError in int() itself.
            if not value.isascii() or not value.isdigit() or len(value) > 6 or not 1 <= int(value) <= MAX_TIMEOUT:
                warn(f"{where}'s {key} is not a whole number of seconds from 1 to {MAX_TIMEOUT}: {line}")
                return None
            if key == "timeout":
                timeout = int(value)
            else:
                plan_timeout = int(value)
        elif key == "plan" and value:
            if plan is not None:
                warn(f"{where} names a second plan line; a merge build runs one plan: {line}")
                return None
            plan = value
        elif key == "trigger" and value:
            if trigger is not None:
                warn(f"{where} names a second trigger line: {line}")
                return None
            # A fail-closed allowlist of whole words: an unknown one refuses, never a default.
            if value == "same-input":
                trigger = "same-input"
            elif value == "any-input":
                trigger = "any-input"
            elif value == "always":
                trigger = "always"
            else:
                warn(f"{where}'s trigger is none of `same-input`, `any-input`, `always`: {line}")
                return None
        else:
            warn(
                f"{where} holds a line that is none of `command <shell command>`, `recheck <shell command>`, `input <glob>`,",
                f"`comments <glob>`, `timeout <seconds>`, `trigger same-input|any-input|always`, `plan <shell command>`,",
                f"`plan-timeout <seconds>`, `merge-ref-job <workflow file> <job name>`, `merge-ref-rest <shell command>|nothing`,",
                f"`guard <shell command>`, `guard-input <glob>`, `post-merge <shell command>`, `evidence <name> <what to run>`, `evidence-input <name> <glob>`, `lease fleet`, `requires-grammar <N>` as the first of them (this reader reads",
                f"grammar {grammar.VERSION}), a # comment or a blank line: {line}",
            )
            return None
    if command is None or (not inputs and trigger != "always"):
        warn(
            f"{where} needs one `command` line and, unless its trigger is `always`, at least one `input`",
            f"line; it has {'a' if command else 'no'} command and {len(inputs)} input(s).",
        )
        return None
    if trigger == "always" and comments:
        warn(
            f"{where} has `trigger always` and {len(comments)} `comments` line(s): every merge is built,",
            "so no `comments` line could apply. Drop them, or name another trigger.",
        )
        return None
    if plan_timeout is not None and plan is None:
        warn(f"{where} has a `plan-timeout` line and no `plan` line: there is no plan for it to bound.")
        return None
    if bool(merge_ref_jobs) != (merge_ref_rest is not None):
        warn(
            f"{where} has {len(merge_ref_jobs)} `merge-ref-job` line(s) and {'no' if merge_ref_rest is None else 'a'}",
            "`merge-ref-rest` line: the jobs and what they leave to run here (a command, or `nothing`) go together.",
        )
        return None
    if bool(guard_inputs) != (guard is not None):
        warn(f"{where} needs a `guard` and one or more `guard-input` lines together")
        return None
    if owed.keys() != owed_inputs.keys():
        lone = ", ".join(sorted(owed.keys() ^ owed_inputs.keys()))
        warn(f"{where} needs an `evidence` line and one or more `evidence-input` lines for each name; one is missing for {lone}")
        return None
    if fleet_lease and trigger != "always":
        warn(f"{where}'s `lease fleet` requires `trigger always` so every merge participates")
        return None
    return BuildConfig(
        command, tuple(inputs), DEFAULT_TIMEOUT if timeout is None else timeout, trigger or "same-input", tuple(comments),
        plan, PLAN_TIMEOUT if plan_timeout is None else plan_timeout, recheck, fleet_lease,
        tuple(merge_ref_jobs), None if merge_ref_rest == NOTHING else merge_ref_rest,
        guard, tuple(guard_inputs), post_merge,
        tuple(Listed(name, what, tuple(owed_inputs[name])) for name, what in owed.items()),
    )


def build_inputs(paths: list[str], globs: tuple[str, ...], renamed: dict[str, list[str]] | None = None) -> list[str]:
    """The paths one glob matches whole (the module docstring's boundary) -- by any of their
    names: a path a rename on either side touched counts when its other name matches, since git
    carries an edit of the old name into the new one."""
    names = renamed or {}
    return [p for p in paths if any(fnmatch.fnmatchcase(n, g) for n in (p, *names.get(p, [])) for g in globs)]


def owed_evidence(rows: list[tuple[str, ...]], listed: tuple[Listed, ...]) -> dict[str, str]:
    """THE EVIDENCE LIST's names the PR's files owe, each with what to run; a row is one file's names."""
    names = [name for row in rows for name in row]
    return {run.name: run.what for run in listed if build_inputs(names, run.inputs)}


def _named(paths: list[str]) -> str:
    shown = " ".join(paths[:NAMED])
    return shown if len(paths) <= NAMED else f"{shown} (and {len(paths) - NAMED} more)"


def build_reason(drift: Drift, config: BuildConfig) -> tuple[str | None, str]:
    """Whether the config's trigger holds on the drift read (the module docstring's WHEN IT
    BUILDS): ``(why, "")`` to build, or ``(None, why not)``. ``always`` holds whatever the sides;
    under the other two a side that changed nothing builds nothing."""
    if config.trigger == "always":
        return "trigger always: every merge of this repository is built", ""
    if drift.pr_paths is not None and drift.base_paths is not None and not (drift.pr_paths and drift.base_paths):
        side = "the PR" if not drift.pr_paths else "the base"
        return None, f"{side} changed no path since their merge base, so no build is possible (trigger {config.trigger})"
    if drift.overlap is None or drift.pr_paths is None or drift.base_paths is None:
        return "the paths each side changed are UNKNOWN (above), which is never none", ""
    if config.trigger == "same-input":
        inputs = build_inputs(drift.overlap, config.inputs, drift.renamed)
        if inputs:
            return f"{len(inputs)} build input(s) changed on both sides: {_named(inputs)}", ""
        if not drift.overlap:
            return None, "no path changed on both sides (trigger same-input)"
        return None, f"none of the {len(drift.overlap)} path(s) changed on both sides is a build input ({' '.join(config.inputs)})"
    mine = build_inputs(drift.pr_paths, config.inputs, drift.renamed)
    theirs = build_inputs(drift.base_paths, config.inputs, drift.renamed)
    if mine and theirs:
        return f"build inputs changed on each side (trigger any-input): the PR's {_named(mine)}; the base's {_named(theirs)}", ""
    return None, (
        f"trigger any-input, and {'the PR' if not mine else 'the base'} changed no build input"
        f" ({' '.join(config.inputs)})"
    )


@dataclass(frozen=True)
class Steps:
    command: bool = True
    guard: bool = False


def select_steps(drift: Drift, config: BuildConfig, *, plan_only: bool = False) -> tuple[Steps, str]:
    """The independent triggers, plus the reason to build (or to skip both)."""
    why, skip = build_reason(drift, config)
    guard = None
    if config.guard is not None and not plan_only:
        guard, _ = build_reason(drift, BuildConfig(config.guard, config.guard_inputs, trigger="any-input"))
    return Steps(why is not None, guard is not None), why or guard or skip


@dataclass(frozen=True)
class Candidates:
    """COMMENTS ONLY's reading of the trigger: the build inputs whose change decided it --
    ``shared`` under ``same-input`` (both sides changed them), ``mine`` (the PR's) and ``theirs``
    (the base's) under ``any-input`` -- and every name a rename on either side touched."""

    shared: tuple[str, ...]
    mine: tuple[str, ...]
    theirs: tuple[str, ...]
    renamed: frozenset[str]


def comment_candidates(drift: Drift, config: BuildConfig) -> Candidates | None:
    """What COMMENTS ONLY reads again once the objects are fetched; None when the config has no
    ``comments`` line or a side is UNKNOWN (nothing is read again: the build stands)."""
    if not config.comments or drift.overlap is None or drift.pr_paths is None or drift.base_paths is None:
        return None
    if config.trigger == "same-input":
        return Candidates(tuple(build_inputs(drift.overlap, config.inputs, drift.renamed)), (), (), frozenset(drift.renamed))
    return Candidates(
        (),
        tuple(build_inputs(drift.pr_paths, config.inputs, drift.renamed)),
        tuple(build_inputs(drift.base_paths, config.inputs, drift.renamed)),
        frozenset(drift.renamed),
    )


def read_config(session: GhSession, repo: str, cap: int, stop: str = "NOT merging") -> BuildConfig | None:
    """The repository's config from its default branch, None when it has none; refuses (2 or 3)
    as ``advisory_policy`` does for the advisory list, each refusal led by ``stop``."""
    where = f"{repo}'s {CONFIG_FILE}"
    body = _default_branch_file(session, repo, CONFIG_LEAF, cap, stop, "whether the merge needs a build")
    if body is None:
        return None
    parsed = parse_config(body, where)
    if isinstance(parsed, AboveGrammar):
        fail(2, f"{stop}: {floor_refusal(parsed, where)}")
    if parsed is None:
        fail(2, f"{stop}: {where} is not a merge-build config (above); fix the file on the default branch.")
    return parsed


def parse_turns(text: str) -> bool:
    """Whether ``text`` is a MERGE TURNS file: ``lease fleet`` once, and nothing else but blank
    lines and ``#`` comments."""
    lines = [line.strip(" \t\r") for line in text.split("\n")]
    return [line.split() for line in lines if line and not line.startswith("#")] == [["lease", "fleet"]]


def read_turns(session: GhSession, repo: str, cap: int) -> bool:
    """Whether the repository's merges take turns (MERGE TURNS), from its default branch; refuses
    as ``read_config`` does."""
    body = _default_branch_file(session, repo, TURNS_LEAF, cap, "NOT merging", "whether its merges take turns")
    if body is None:
        return False
    if not parse_turns(body):
        fail(2, f"NOT merging: {repo}'s {TURNS_FILE} is not one `lease fleet` line, # comments and blank lines aside;",
             "fix the file on the default branch.")
    return True


def _default_branch_file(session: GhSession, repo: str, leaf: str, cap: int, stop: str, unknown: str) -> str | None:
    """``.github/<leaf>`` on the default branch, None when the repository has none; refuses (2 or 3)
    when that is not established, leaving ``unknown`` undecided."""
    where = f"{repo}'s .github/{leaf}"
    result = session.retry(
        "read", ["api", "-H", "Accept: application/vnd.github.raw", f"repos/{repo}/contents/.github/{leaf}"]
    )
    match result:
        case GhOk(stdout=body):
            return body
        case GhFailed():
            if "HTTP 404" in session.err_line():
                absent = github_file_absent(session, repo, leaf, cap)
                if absent == 0:
                    return None
                if absent == 3:
                    fail(
                        3,
                        f"{stop}: {where} read as 404, and the listing that would establish its absence",
                        f"did not answer ({session.err_line()}). {unknown[0].upper()}{unknown[1:]} is UNKNOWN. Retry.",
                    )
                fail(
                    2,
                    f"{stop}: {where} read as 404, and its absence could not be established from the",
                    "directory listing (a 404 is also how GitHub answers a token without Contents access to a",
                    "private repository). Give the token Contents read access.",
                )
            fail(
                2,
                f"{stop}: could not read {where} on its default branch ({session.err_line()});",
                f"the API refused the read, so {unknown} is unknown.",
            )
        case GhUnanswered():
            fail(
                3,
                f"{stop}: could not read {where} on its default branch ({session.err_line()}).",
                f"{unknown[0].upper()}{unknown[1:]} is UNKNOWN. Retry.",
            )
        case _:
            assert_never(result)


# The variables that point git at a repository other than the one its cwd is in: an inherited one
# (merge run from a hook or a wrapper) would aim every call here, and the build's own git writes,
# at the caller's repository. Every git call and the build run without them.
_GIT_REPO_VARS = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX",
})


def _clean_env(base: dict[str, str] | None = None) -> dict[str, str]:
    return {k: v for k, v in (os.environ if base is None else base).items() if k not in _GIT_REPO_VARS}


def _command_env(base_ref: str, tip: str, gated: str, refresh: bool) -> dict[str, str]:
    """THE COMMAND'S CONTRACT: git repo vars cleared; both parents, target branch and refresh flag set."""
    return {
        **_clean_env(),
        BASE_SHA_VAR: tip,
        HEAD_SHA_VAR: gated,
        BASE_REF_VAR: base_ref,
        REFRESH_VAR: "1" if refresh else "0",
    }


@dataclass(frozen=True)
class _Supervised(proc.Completed):
    """The supervisor's deadline is distinct from the child's own exit status."""

    timed_out: bool = False


def _git(args: list[str], cwd: str, *, timeout: float = GIT_TIMEOUT, env: dict[str, str] | None = None) -> _Supervised:
    """A bounded git call, supervised (INTERRUPTS): a signal to merge ends it."""
    return _supervised(["git", *args], cwd, timeout, _clean_env(env))


def _clone_read(args: list[str], cwd: str) -> _Supervised:
    """A read of what a clone is, in git's own language: ``_cause`` and ``clone_of`` go by its words."""
    return _git(args, cwd, env={**os.environ, "LC_ALL": "C"})


def _first_line(done: proc.Completed) -> str:
    """The first nonblank line a call said (stderr first), or its exit status. Of one that timed out, the
    supervisor's own line, which is the last: git may have warned before it stopped answering (ludics#2235)."""
    if isinstance(done, _Supervised) and done.timed_out:
        return done.stderr.splitlines()[-1].strip()
    for text in (done.stderr, done.stdout):
        for line in text.splitlines():
            if line.strip():
                return line.strip()
    return f"exit {done.rc}"


def _cause(done: _Supervised) -> str:
    """Why a git call failed, past any warning or trace (``GIT_TRACE2``) git wrote before it: git's
    ``fatal:`` line at its fatal exit, else ``_first_line``. Not for a fetch, where ssh's line before
    git's ``fatal:`` often says more."""
    said = [line.strip() for line in done.stderr.splitlines()]
    return next((line for line in said if done.rc == 128 and line.startswith("fatal: ")), _first_line(done))


def _remote_matches(url: str, repo: str) -> bool:
    """A remote URL naming ``owner/name`` as its last two path components (module docstring)."""
    path = url.strip().rstrip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    parts = re.split(r"[/:\\]", path)
    return len(parts) >= 2 and "/".join(parts[-2:]).lower() == repo.lower()


class CloneUnread(cli.Exit):
    """git did not say which checkout a directory is in, or list a checkout's remotes, which is no answer
    that there is none, or that none names the repository (ludics#2104, #2191). Uncaught it is exit 3; a
    caller that goes on without the clone catches it."""

    def __init__(self, what: str, done: _Supervised) -> None:
        super().__init__(3, f"git could not {what} ({_cause(done)}).")


def remotes_of(root: str, repo: str, hooks: str | None = None) -> list[tuple[str, bool]]:
    """The remotes of the checkout ``root``, one entry per URL, and whether that URL names ``repo``;
    raises ``CloneUnread``."""
    quiet = ["-c", f"core.hooksPath={hooks}"] if hooks else []
    listed = _clone_read([*quiet, "config", "--null", "--get-regexp", r"^remote\..*\.url$"], root)
    if listed.rc not in (0, 1):  # 1 is git's "no such setting"
        raise CloneUnread(f"list the remotes of {shlex.quote(root)}", listed)
    found: list[tuple[str, bool]] = []
    for record in listed.stdout.split("\0"):  # not splitlines(): a remote's name may hold U+2028
        key, _, url = record.partition("\n")
        name = key[len("remote.") : -len(".url")]
        if name:
            found.append((name, _remote_matches(url, repo)))
    return found


# git's words, in its own language (LC_ALL), for a directory that is in no checkout: outside every
# repository, or in one with no work tree there. Its exit, 128, is that of every other fatal error too
# (a repository of another user's, a config it cannot read, a worktree's .git file that names a git
# directory no longer there), so any other words are a failed read.
_NO_CHECKOUT = ("fatal: not a git repository (or any ", "fatal: this operation must be run in a work tree")


def clone_of(repo: str, where: str, hooks: str | None = None) -> tuple[str | None, str | None]:
    """The git checkout ``where`` is in (None: not a directory inside one) and its remote naming
    ``repo`` (None: no such remote) -- ``origin`` first, else the first by name. Raises
    ``CloneUnread``."""
    if not os.path.isdir(where):
        return None, None
    top = _clone_read(["rev-parse", "--show-toplevel"], where)
    if top.rc == 128 and any(line.startswith(_NO_CHECKOUT) for line in top.stderr.splitlines()):
        return None, None
    if top.rc != 0 or not top.stdout.strip():
        raise CloneUnread(f"say which checkout {shlex.quote(where)} is in", top)
    root = top.stdout.strip()
    remotes = [name for name, matches in remotes_of(root, repo, hooks) if matches]
    if not remotes:
        return root, None
    return root, ("origin" if "origin" in remotes else sorted(remotes)[0])


def find_clone(repo: str, where: str, hooks: str, stop: str = "NOT merging") -> tuple[str, str]:
    """The checkout ``where`` is in and its remote naming ``repo``; exit 2 when there is none, 3 when
    git does not say."""
    root, remote = clone_of(repo, where, hooks)
    if root is None:
        fail(
            2,
            f"{stop}: {repo}'s {CONFIG_FILE} asks for a build of the merge commit, and this merge",
            f"does not run inside a git checkout ({where}). Run merge from a clone of {repo}, or name one",
            "with -C <clone>.",
        )
    if remote is None:
        fail(
            2,
            f"{stop}: {repo}'s {CONFIG_FILE} asks for a build of the merge commit, and the checkout",
            f"this merge runs in ({root}) has no remote naming {repo}. Run merge from a clone of it, or",
            "name one with -C <clone>.",
        )
    return root, remote


def clone_preflight(session: GhSession, repo: str, pr: str, where: str) -> None:
    """A ``merge --wait`` without ``-C``, before the wait (#944): the clone the build would use is
    the checkout ``where`` (the working directory) is in, and when it is no clone of ``repo`` while
    the repository asks for builds, the wait would end in ``find_clone``'s refusal -- 30 minutes
    late on lukstafi/ocannl-staging#1673, from ``~/ludics``. So that is refused now, exit 2,
    naming ``-C``; the clone to name is the caller's to say (#174: a guessed worktree is not the
    caller's intent), so none is inferred.

    The boundary, as an allowlist of what refuses: the checkout has no remote naming ``repo`` (or
    ``where`` is in no checkout) AND the default branch's ``CONFIG_FILE`` read answered with a
    body. The remotes are read first, locally, so a clone reads nothing here. Not read: whether
    this drift triggers a build, known only after the wait -- a config is the request for a
    clone, so a PR whose build would not have run is refused too, and ``-C`` answers it; nor
    the body's grammar, a shallow or partial clone, or the host, all the build step's own -- on a
    non-POSIX host nothing is read here, so its host refusal comes first there, as before. Any
    other answer of the config read (a 404, a refusal, no answer) is no refusal here: the build
    step reads the config again after the wait and decides as before. A non-answer says so on
    stderr, and so does a clone git does not name (``CloneUnread``), which the build step reads again too."""
    if os.name == "nt":
        return
    try:
        root, remote = clone_of(repo, where)
    except CloneUnread as unread:
        warn(f"{unread.message} Whether this merge runs in a clone of {repo} is unknown until its build step;",
             "waiting for the build signal.")
        return
    if remote is not None:
        return
    result = session.retry(
        "read", ["api", "-H", "Accept: application/vnd.github.raw", f"repos/{repo}/contents/{CONFIG_FILE}"]
    )
    match result:
        case GhOk():
            pass
        case GhFailed() if "HTTP 404" in session.err_line():
            return
        case GhFailed() | GhUnanswered():
            warn(
                f"{repo}'s {CONFIG_FILE} could not be read before the wait ({session.err_line()}), so whether",
                f"this merge needs a clone of {repo} is unknown until its build step; waiting for the build signal.",
            )
            return
        case _:
            assert_never(result)
    here = f"the checkout this merge runs in ({root}) has no remote naming {repo}" if root else (
        f"this merge does not run inside a git checkout ({where})"
    )
    fail(
        2,
        f"REFUSING to merge {repo}#{pr} before the wait: {repo}'s {CONFIG_FILE} asks for a build of the",
        f"merge commit, and {here}. Run merge from a clone of {repo}, or name one with -C <clone>",
        "(the PR's own worktree, say). Nothing was waited for.",
    )


def _slot_runner() -> str | None:
    """fleet-worker.sh beside this package, when this box has run-time slots (its probe answers the
    PROBE line); None to run bare (issue-wave/references/executions.md: any other answer)."""
    here = fleet_worker_path()
    try:
        if fs.absent(here):
            return None
        # A present runner must be readable; a broken link or I/O error cannot opt out of slots.
        fs.require_regular(here)
        with here.open("rb") as source:
            source.read(1)
    except OSError as exc:
        raise cli.Exit(3, f"merge build: cannot read slot runner {shlex.quote(str(here))}: {exc}; nothing started") from exc
    probe = _supervised(["bash", str(here), "execution", "slot", "--probe"], os.getcwd(), PROBE_TIMEOUT, dict(os.environ))
    if probe.rc == 0 and probe.stdout.startswith("EXECUTION SLOT PROBE "):
        return str(here)
    return None


def _diagnostics(log: str) -> list[str]:
    result: list[str] = []
    pattern = re.compile(r"^\s*(?:HARNESS\b.*\bexit:|FAIL\b)")
    try:
        with open(log, "rb") as handle:
            while chunk := handle.readline(SHOWN_BYTES):
                prefix = chunk.decode("utf-8", "replace").rstrip("\r\n")
                while chunk and not chunk.endswith(b"\n"):
                    chunk = handle.readline(SHOWN_BYTES)
                if pattern.search(prefix):
                    result.append(prefix[:LINE_CHARS])
    except OSError:
        return []  # the ordinary head/tail reader supplies the unreadable-log diagnostic
    return result


def _shown(log: str, *, diagnostics: bool = True) -> list[str]:
    """The build log as shown: whole when short; otherwise its first ``SHOWN_HEAD`` and last
    ``SHOWN_TAIL`` lines, read from at most ``SHOWN_BYTES`` at each end, so a log of any size (or
    one endless line) is read in bounded chunks. Diagnostic matches add lines without a count cap.
    Every displayed line is cut at ``LINE_CHARS``."""

    def cut(line: str) -> str:
        return line if len(line) <= LINE_CHARS else line[:LINE_CHARS] + f"… ({len(line) - LINE_CHARS} more chars)"

    try:
        with open(log, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size <= 2 * SHOWN_BYTES:
                lines = proc.decode(handle.read()).splitlines()
                if len(lines) <= SHOWN_HEAD + SHOWN_TAIL:
                    return [cut(line) for line in lines]
                left = len(lines) - SHOWN_HEAD - SHOWN_TAIL
                return [*(_diagnostics(log) if diagnostics else []), *map(cut, lines[:SHOWN_HEAD]), f"... ({left} line(s) of {len(lines)} left out) ...",
                        *map(cut, lines[-SHOWN_TAIL:])]
            first = proc.decode(handle.read(SHOWN_BYTES)).splitlines()[:SHOWN_HEAD]
            handle.seek(size - SHOWN_BYTES)
            last = proc.decode(handle.read(SHOWN_BYTES)).splitlines()[1:][-SHOWN_TAIL:]
    except OSError as exc:
        return [f"(the build log could not be read: {exc.strerror})"]
    return [*(_diagnostics(log) if diagnostics else []), *map(cut, first), f"... (the log is {size} bytes; its middle is left out) ...", *map(cut, last)]


class _Interrupts:
    """The module docstring's INTERRUPTS: while ``installed()`` holds, SIGTERM and SIGHUP (and
    SIGINT, unless it was ignored) raise out of whatever the build is waiting on, so the running
    child's group is ended and the scratch removed on the way out -- except inside ``held()``,
    where the first one waits until the block ends."""

    def __init__(self) -> None:
        self.holding = False
        self.pending: int | None = None
        self.what, self.outcome = "", ""

    def exit(self, signum: int) -> cli.Exit:
        return cli.Exit(128 + signum, f"{self.what} was interrupted by signal {signum}; it was stopped and its scratch removed, {self.outcome}")

    def _raise(self, signum: int) -> None:
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise self.exit(signum)

    def _handler(self, signum: int, _frame: FrameType | None) -> None:
        if self.holding:
            if self.pending is None:
                self.pending = signum
            return
        self._raise(signum)

    def check(self) -> None:
        """Act on a signal held by a ``held()`` block that has ended."""
        if self.pending is not None:
            signum, self.pending = self.pending, None
            self._raise(signum)

    @contextlib.contextmanager
    def held(self) -> Generator[None]:
        """A step no signal may cut in two (a spawn, ending a group, making or removing the
        scratch). The caller calls ``check`` once what the step made is in hand."""
        was, self.holding = self.holding, True
        try:
            yield
        finally:
            self.holding = was

    @contextlib.contextmanager
    def installed(self, what: str = "the merge build", outcome: str = "nothing merged") -> Generator[None]:
        """``what`` a signal stops, and the ``outcome`` for the PR its message states."""
        self.pending = None
        self.what, self.outcome = what, outcome
        sigs = [signal.SIGTERM, signal.SIGHUP]
        if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
            sigs.append(signal.SIGINT)
        previous = {sig: signal.signal(sig, self._handler) for sig in sigs}
        try:
            yield
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            self.pending = None


_INTERRUPTS = _Interrupts()


def _end_group(child: subprocess.Popen[bytes]) -> None:
    """End the child's process group, and wait for its leader: SIGTERM first (an `execution slot`
    wrapper ends its own command's group on it, git removes its lock files), SIGKILL to what is
    left five seconds later. Run after a build that ENDED too, since a command may leave a process
    running behind it (`cmd &`): the group outlives its leader. POSIX only, as the whole build is
    (HOSTS AND CLONES). Held (INTERRUPTS): a second signal does not cut the ending short."""
    with _INTERRUPTS.held():
        _end_group_held(child)


def _end_group_held(child: subprocess.Popen[bytes]) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        # EPERM is "nothing left this process may signal": macOS answers it for a group whose
        # last members are zombies awaiting their reaper.
        try:
            os.killpg(child.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        gone = False
        deadline = time.monotonic() + 5
        while not gone and time.monotonic() < deadline:
            child.poll()
            try:
                os.killpg(child.pid, 0)
                time.sleep(0.05)
            except (ProcessLookupError, PermissionError):
                gone = True
        if gone:
            break
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _supervised(
    argv: list[str], cwd: str, bound: float, env: dict[str, str], *, merged: bool = False, end_group: bool = False,
    forward: bool = False,
) -> _Supervised:
    """``argv`` in a session of its own under ``bound``. A supervisor timeout returns 124 (as
    ``proc.run_tool`` does) and sets ``timed_out``. A child's own exit 124 leaves ``timed_out`` false.
    Stdin is ``/dev/null``, and output is captured (stderr into stdout when ``merged``) -- or,
    when ``forward``, not captured at all: both its streams are this process's stderr descriptor,
    so what it says reaches the caller as it says it (THE WINDOW WAIT), and the result's output is
    empty but for this function's own timeout line. Its
    group is ended when the wait for it ends any way but its own exit -- the bound, an exception,
    an INTERRUPT -- and after its own exit too when ``end_group`` (the build: a process it left
    behind). A child that cannot be spawned raises the ``OSError``/``ValueError`` to the caller.
    A tool the caller's shell bridges (a sourcing suite's fake ``git``) runs through the bridge, as
    under ``proc.run_tool``."""
    full = proc.bridge_argv(argv[0], argv[1:], env)
    if full is None:
        prefix = proc.command_argv(argv[0], env)
        if prefix is None:
            return _Supervised(127, "", f"{argv[0]}: command not found\n")
        full = [*prefix, *argv[1:]]
    child: subprocess.Popen[bytes] | None = None
    if forward:
        # What this process said before goes first: the child writes past these buffers.
        sys.stdout.flush()
        sys.stderr.flush()
    try:
        with _INTERRUPTS.held():
            child = subprocess.Popen(
                full,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=2 if forward else subprocess.PIPE,
                stderr=subprocess.STDOUT if merged or forward else subprocess.PIPE,
                start_new_session=True,
            )
        _INTERRUPTS.check()
        try:
            out, err = child.communicate(timeout=bound)
        except subprocess.TimeoutExpired:
            _end_group(child)
            try:
                out, err = child.communicate(timeout=5)
            except (subprocess.TimeoutExpired, ValueError):
                out, err = b"", b""
            said = proc.decode(err or b"")
            if said and not said.endswith("\n"):  # the bound can cut a line short
                said += "\n"
            return _Supervised(
                124, proc.decode(out or b""), said + f"{argv[0]}: no answer in {bound:g}s\n", timed_out=True,
            )
        if end_group:
            _end_group(child)
        return _Supervised(child.returncode, proc.decode(out or b""), proc.decode(err or b""))
    except BaseException:
        # The hold first, before any call: CPython runs a signal handler only at a call or a
        # backward jump, so no second signal cuts in between the exception and the hold.
        was, _INTERRUPTS.holding = _INTERRUPTS.holding, True
        try:
            if child is not None:
                _end_group(child)
        finally:
            _INTERRUPTS.holding = was
        raise


@dataclass(frozen=True)
class Ceiling:
    """``merge --wait``'s deadline on its clock: the gate's own, a recovery's extension included
    (gate.py's ``Gate.deadline``). THE WINDOW WAIT runs within what is left of it."""

    clock: Clock
    deadline: int


def window_bound(ceiling: Ceiling | None, least: int = SLOT_WAIT) -> int:
    """THE WINDOW WAIT's bound, and with its own ``least`` the merge lease's (merge.py's MERGE LEASE):
    ``least`` without a ceiling (a merge with no --wait, a dry run), else what is left of the
    ceiling, never less than ``least``."""
    if ceiling is None:
        return least
    return max(least, ceiling.deadline - ceiling.clock.now())


@dataclass(frozen=True)
class SlotOverride:
    """THE SLOT WAIT's override: ``seconds``, set by ``source`` (``SLOT_WAIT_FLAG`` or ``SLOT_WAIT_VAR``)."""

    seconds: int
    source: str


def slot_override(flag: int | None, variable: int | None) -> SlotOverride | None:
    """THE SLOT WAIT's override from ``--slot-wait`` (``flag``), else from ``SHIP_PR_MERGE_SLOT_WAIT``
    (``variable``, as knobs.py read it); None when neither is set."""
    if flag is not None:
        return SlotOverride(flag, SLOT_WAIT_FLAG)
    if variable is not None:
        return SlotOverride(variable, SLOT_WAIT_VAR)
    return None


def slot_bound(ceiling: Ceiling | None, override: SlotOverride | None) -> tuple[int, str]:
    """THE SLOT WAIT's bound and what set it: the override when there is one, else what is left of
    the ceiling, never less than ``SLOT_WAIT`` (``window_bound``'s reading) nor more than
    ``SLOT_WAIT_MAX``."""
    if override is not None:
        return override.seconds, override.source
    if ceiling is None:
        return SLOT_WAIT, "the default, with no --wait"
    return min(window_bound(ceiling), SLOT_WAIT_MAX), f"what is left of --wait, at least {SLOT_WAIT}s"


def config_touched(drift: Drift) -> bool:
    """THE CONFIG NOTE's reading: the drift read's PR side holds ``CONFIG_FILE`` by either name of
    a rename. An UNKNOWN side is False: the note is never guessed."""
    if drift.pr_paths is None:
        return False
    return any(n == CONFIG_FILE for p in drift.pr_paths for n in (p, *drift.renamed.get(p, [])))


@dataclass(frozen=True)
class PlanVerdict:
    """THE PLAN's verdict: ``word`` as its verdict line said it, ``what`` the owed targets the line
    named ("" when it named none), ``line`` the line itself."""

    word: Literal["nothing-owed", "admitted", "unadmitted"]
    what: str
    line: str


@dataclass(frozen=True)
class BuildVerdict:
    head_sha: str
    base_ref: str
    base_sha: str
    config: BuildConfig
    shared_failure: str | None = None
    log_paths: tuple[str, ...] = ()
    steps: Steps = Steps()


def retained_build_logs(paths: tuple[str, ...]) -> str:
    """The durable build logs to append to a freshness refusal."""
    if not paths:
        return ""
    return "\nRetained build logs:\n" + "\n".join(f"  {shlex.quote(path)}" for path in paths)


def merge_build(
    session: GhSession, repo: str, pr: str, gated: str, drift: Drift, config: BuildConfig | None, *,
    checkout: str | None = None, ceiling: Ceiling | None = None, override: str = "",
    slot_wait: SlotOverride | None = None, clock: Clock | None = None, turn: str = "",
) -> BuildVerdict | None:
    """Build the would-be merge commit when ``config`` (``read_config``'s: read on every merge, since
    its trigger may be ``always``) and the drift read ask for it (the module docstring); return to
    merge, or end the command with its refusal. ``checkout`` is ``merge -C``'s clone (None: the
    working directory); ``override`` is ``--override``'s reason;
    ``slot_wait`` THE SLOT WAIT's override; ``clock`` dates THE MERGE REF's jobs (None: the
    environment's); ``turn`` the merge's own command line when it holds its turn (MERGE TURNS). A skip carries a verdict only for a PR touching a guard input."""
    touched = config_touched(drift)

    def note(state: str) -> None:
        if touched:
            cli.say(
                f"merge build {repo}#{pr}: NOTE this PR changes {CONFIG_FILE}; this merge is judged by the copy on"
                f" {repo}'s default branch, never the PR's own ({state}). To see the PR's copy judge this pair:"
                f" pr-review.sh --repo {repo} merge-build --base {drift.base_sha or '<the base tip>'} --head {gated}"
                f" --config <the PR's copy of {CONFIG_FILE}>"
            )

    if config is None:
        note("absent there: nothing is built")
        return None
    note("read below")
    steps, why = select_steps(drift, config)
    # A second PR changing guard inputs can land between this drift read and the last ref check.
    bind_skip = config.guard is not None and bool(build_inputs(drift.pr_paths or [], config.guard_inputs, drift.renamed))
    if not (steps.command or steps.guard):
        cli.say(f"merge build {repo}#{pr}: no build — {why}")
        if not bind_skip:
            return None
    elif os.name == "nt":
        fail(
            2,
            f"NOT merging {repo}#{pr}: {why}, and the merge build runs on POSIX hosts only (the fleet's",
            "macOS and Linux boxes). Run this merge from one of them.",
        )
    if not drift.base_ref:
        fail(
            3,
            f"NOT merging {repo}#{pr}: {why}, and the PR's base branch could not be read (above),",
            "so the merge commit cannot be built. Retry.",
        )
    if not drift.base_sha or not FULL_SHA.fullmatch(drift.base_sha):
        fail(
            3,
            f"NOT merging {repo}#{pr}: {why}, and no full commit SHA could be read for the tip of {shlex.quote(drift.base_ref)},",
            "so the merge commit cannot be built. Retry.",
        )

    skipped = BuildVerdict(gated, drift.base_ref, drift.base_sha, config, steps=Steps(False, False)) if bind_skip else None
    if not (steps.command or steps.guard):
        return skipped

    def merge_ref() -> tuple[mergeref.Tested, ...] | str:
        now = (clock or clock_from_env(os.environ)).now()
        return mergeref.tested(session, repo, gated, config.merge_ref_jobs, now)

    return _build(
        repo, pr, gated, drift.base_ref, drift.base_sha, config, why, checkout=checkout, ceiling=ceiling, override=override,
        candidates=comment_candidates(drift, config), slot_wait=slot_wait, steps=steps, turn=turn,
        merge_ref=merge_ref if config.merge_ref_jobs else None,
    ) or skipped


def refresh_build(
    repo: str, pr: str, verdict: BuildVerdict, base_sha: str, *,
    checkout: str | None, ceiling: Ceiling | None, prior_override_base: str | None, require_disjoint: bool = False,
    slot_wait: SlotOverride | None = None, turn: str = "",
) -> BuildVerdict:
    """Rebuild an admitted candidate on the newly observed base (BASE FRESHNESS)."""
    if os.name == "nt":
        fail(2, f"NOT merging {repo}#{pr}: the base moved. Refresh the merge build on a POSIX host.")
    refreshed = _build(
        repo, pr, verdict.head_sha, verdict.base_ref, base_sha, verdict.config,
        "refreshing the merge-build verdict after base movement",
        checkout=checkout, ceiling=ceiling, prior_override_base=prior_override_base,
        disjoint_from=verdict.base_sha if require_disjoint else None,
        previous_logs=verdict.log_paths, steps=verdict.steps,
        refresh=True,
        prior_shared_failure=verdict.shared_failure is not None,
        slot_wait=slot_wait, turn=turn,
    )
    # A refresh cannot take either of _build's no-verdict paths: comments-only skip or plan-only.
    assert refreshed is not None
    return refreshed


def _require_disjoint(stop: str, tree: str, quiet: list[str], head: str, base_ref: str, previous: str, tip: str) -> None:
    """The extra refresh reads the new base delta against the PR's paths at the previous base."""
    moved = f"{stop}: {shlex.quote(base_ref)} moved after refreshing the merge build ({previous} -> {tip})"
    ancestor = _git([*quiet, "merge-base", "--is-ancestor", previous, tip], tree)
    if ancestor.rc == 1:
        fail(1, f"{moved}. Second refresh rule: the base advance is not a fast-forward. Re-run merge.")
    if ancestor.rc != 0:
        fail(3, f"{moved}. Second refresh rule: could not read the base ancestry ({_first_line(ancestor)}). Re-run merge.")
    common = _git([*quiet, "merge-base", "--all", previous, head], tree)
    fork = common.stdout.strip()
    if common.rc != 0 or not _SHA.fullmatch(fork):
        fail(3, f"{moved}. Second refresh rule: could not read a unique PR merge base. Re-run merge.")

    def paths(start: str, end: str) -> set[str]:
        # Treat renames as deletions plus additions so both names count regardless of similarity.
        diff = _git([
            *quiet, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=none",
            start, end, "--",
        ], tree)
        if diff.rc != 0 or (diff.stdout and not diff.stdout.endswith("\0")):
            fail(3, f"{moved}. Second refresh rule: could not read changed paths for {start} -> {end}. Re-run merge.")
        return set(diff.stdout.split("\0")[:-1])

    overlap = paths(previous, tip) & paths(fork, head)
    if overlap:
        names = _named([shlex.quote(path) for path in sorted(overlap)])
        fail(1, f"{moved}. Second refresh rule: the base delta overlaps the PR at {names}. Re-run merge.")


@dataclass(frozen=True)
class _Subject:
    """Whose build it is, in its lines: ``label`` after ``merge build``, ``stop`` leading a
    refusal before a verdict, ``refuse`` leading a failed build's; ``pr`` is the PR whose head is
    fetched, and empty for a dry run (THE DRY RUN), which fetches nothing; ``repo`` is the
    repository whose build history (buildhistory.py) the run goes into."""

    label: str
    stop: str
    refuse: str
    pr: str
    repo: str
    prior_override_base: str | None = None
    disjoint_from: str | None = None
    clone: str = ""  # the clone the build borrows from, once found (THE WINDOW WAIT's --own-checkout)
    slot_wait: SlotOverride | None = None  # THE SLOT WAIT's override
    turn: str = ""  # MERGE TURNS: the command that runs this merge again, when it holds its turn; empty: no turn
    unnamed: str = ""  # what a dry run's plan report ends by saying when its base names no branch
    dry_logs: str = "dry-run"  # what stands for the PR in a dry run's log path (LOG RETENTION)


def _build(
    repo: str, pr: str, gated: str, base_ref: str, tip: str, config: BuildConfig, why: str, *,
    checkout: str | None = None, ceiling: Ceiling | None = None, dry: bool = False, override: str = "",
    candidates: Candidates | None = None, plan_only: bool = False, prior_override_base: str | None = None,
    disjoint_from: str | None = None,
    previous_logs: tuple[str, ...] = (), steps: Steps = Steps(),
    refresh: bool = False,
    prior_shared_failure: bool = False,
    slot_wait: SlotOverride | None = None,
    turn: str = "",
    merge_ref: MergeRef | None = None,
    unnamed: str = "",
    dry_logs: str = "dry-run",
) -> BuildVerdict | None:
    """The build under the INTERRUPTS boundary (module docstring). ``dry``: THE DRY RUN's, in the
    clone ``checkout`` names as it is, with nothing fetched. Returns None when COMMENTS ONLY
    skips the build or when ``plan_only`` stops before the slot probe (mergedry.py's PLAN ONLY).
    ``candidates``: what COMMENTS ONLY reads again before the slot is taken. ``merge_ref``: THE
    MERGE REF's read, made only where its evidence could be used."""
    if dry:
        what = f"{gated[:8]} into {base_ref}"
        stop = "plan not read" if plan_only else "NOT built"
        subject = _Subject(
            f"{what} (dry run)", f"merge-build {what}: {stop}", f"merge-build {what}: merge would REFUSE it", "", repo,
            slot_wait=slot_wait, unnamed=unnamed, dry_logs=dry_logs,
        )
    else:
        subject = _Subject(
            f"{repo}#{pr}", f"NOT merging {repo}#{pr}", f"REFUSING to merge {repo}#{pr}", pr, repo,
            prior_override_base, disjoint_from, slot_wait=slot_wait, turn=turn,
        )
    with _INTERRUPTS.installed():
        return _build_in_scratch(
            subject, repo, gated, base_ref, tip, config, why, checkout or os.getcwd(), ceiling, override, candidates,
            plan_only=plan_only, previous_logs=previous_logs, refresh=refresh, prior_shared_failure=prior_shared_failure,
            merge_ref=merge_ref, steps=steps,
        )


def _build_in_scratch(
    subject: _Subject, repo: str, gated: str, base_ref: str, tip: str, config: BuildConfig, why: str,
    where: str, ceiling: Ceiling | None, override: str, candidates: Candidates | None, *, plan_only: bool,
    previous_logs: tuple[str, ...], steps: Steps, refresh: bool = False, prior_shared_failure: bool = False,
    merge_ref: MergeRef | None = None,
) -> BuildVerdict | None:
    stop, pr = subject.stop, subject.pr
    # Keep creation and removal under the signal hold. Only SIGKILL should need watch's sweep.
    parent = _scratch_parent()
    scratch: str | None = None
    log_paths = previous_logs
    try:
        try:
            with _INTERRUPTS.held():
                scratch = _make_scratch(parent)
            _INTERRUPTS.check()
            unwritable = scratchspace.probe(scratch)
            if unwritable is not None:
                raise unwritable
            hooks = os.path.join(scratch, "no-hooks")
            os.mkdir(hooks)
        except OSError as exc:
            _INTERRUPTS.check()
            fail(3, f"{stop}: the merge build's scratch cannot be used: {_wrong(exc, scratch, parent)}.")
        tree = os.path.join(scratch, "tree")
        quiet = ["-c", f"core.hooksPath={hooks}"]
        if pr:
            root, remote = find_clone(repo, where, hooks)
        else:
            root, _ = clone_of(repo, where, hooks)
            if root is None:
                fail(2, f"{stop}: {where} is not inside a git checkout.")
            remote = ""
        subject = replace(subject, clone=root)
        gap = _history_gap(quiet, root)
        if gap is not None and gap.kind == "unread":
            fail(3, f"{stop}: {why}, and git could not say whether the clone this merge runs in ({root}) is {gap.answer}. Retry.")
        if gap is not None and gap.kind == "shallow":
            fail(
                2,
                f"{stop}: {why}, and the clone this merge runs in ({root}) is shallow",
                f"(or its depth could not be read: {gap.answer}): the merge build needs the merge base.",
                "Run merge from a full clone, or `git fetch --unshallow` this one first.",
            )
        if gap is not None:
            fail(
                2,
                f"{stop}: {why}, and the clone this merge runs in ({root}) is a partial clone",
                "(a promisor remote), whose missing objects the build's repository cannot fetch. Run merge",
                "from a full clone.",
            )
        if pr:
            _fetch_gated(subject, root, remote, quiet, gated, base_ref, why)
        for sha, what in ((gated, "its gated head"), (tip, f"{base_ref}'s tip as the drift read it")):
            if _git([*quiet, "cat-file", "-e", f"{sha}^{{commit}}"], root).rc != 0:
                fail(
                    3,
                    f"{stop}: {what}, {sha[:8]}, is not in {root} after the fetch",
                    "(a force-push may have moved it); re-run merge to read it again.",
                )
        common, objects = _object_store(quiet, root)
        if not objects:
            fail(3, f"{stop}: the object store of {root} could not be found ({common or 'no answer'}).")
        made = _new_repo(scratch, tree, objects)
        if made:
            fail(3, f"{stop}: the build's repository could not be made ({made}).")
        if subject.disjoint_from is not None:
            _require_disjoint(stop, tree, quiet, gated, base_ref, subject.disjoint_from, tip)
        previously_built = steps.command
        if refresh and config.guard is not None and not (steps.command and steps.guard):
            # A base advance can introduce a guard clash during a build or vice versa.
            fork = _git([*quiet, "merge-base", "--all", tip, gated], tree)
            if fork.rc == 0 and _SHA.fullmatch(fork.stdout.strip()):
                drift = local_drift(tree, tip, gated, fork.stdout.strip(), base_ref)
            else:
                # Multiple merge bases leave the paths unknown. Both checks are due.
                drift = Drift(3)
            due, _ = select_steps(drift, config)
            if due.command and not steps.command:
                candidates = comment_candidates(drift, config)
            steps = Steps(steps.command or due.command, steps.guard or due.guard)
            if not (steps.command or steps.guard):
                cli.say(f"merge build {subject.label}: still no build after base movement")
                return BuildVerdict(gated, base_ref, tip, config, steps=steps)
        merged = _git([*quiet, "merge-tree", "--write-tree", "--no-messages", tip, gated], tree)
        if merged.rc == 1:
            fail(
                1,
                f"{stop}: {gated[:8]} does not merge cleanly with {base_ref} at {tip[:8]}:",
                f"merge or rebase {base_ref} in, resolve, push, then merge again.",
            )
        written = merged.stdout.split("\n", 1)[0].strip()
        if merged.rc != 0 or not _SHA.fullmatch(written):
            fail(
                3,
                f"{stop}: {why}, and git could not compute the merge of {gated[:8]} into",
                f"{base_ref} at {tip[:8]} ({_first_line(merged)}; `git merge-tree --write-tree` needs git >= 2.38).{_if_full(scratch)}",
            )
        if steps.command and candidates is not None:
            # COMMENTS ONLY: read again before the checkout and the slot.
            why_not = _comments_only(subject, quiet, tree, tip, gated, written, config, candidates)
            if why_not:
                activity = "plan" if plan_only else "build"
                cli.say(f"merge build {subject.label}: no {activity} — {why_not}")
                steps = replace(steps, command=False)
                if not steps.guard:
                    return BuildVerdict(gated, base_ref, tip, config, steps=steps) if refresh else None
        merge_sha, err = _commit_out(
            quiet, tree, written, tip, gated, f"ship-pr merge build of {subject.label}", "the merge commit",
            checkout=not plan_only,
        )
        if err:
            fail(3, f"{stop}: {err}.")
        # PROVENANCE (#1024): the scratch goes with the build, so the output is what names it.
        cli.say(
            f"merge build {subject.label}: merge commit {merge_sha}, parents {base_ref} at {tip}"
            f" and the gated head {gated}"
        )
        verdict = BuildVerdict(gated, base_ref, tip, config, steps=steps)
        if steps.guard:
            assert config.guard is not None
            checkout = tree
            if steps.command:
                checkout = os.path.join(scratch, "guard")
                problem = _separate_checkout(quiet, checkout, scratch, objects, merge_sha, tree)
                if problem:
                    fail(3, f"{stop}: guard: {problem}")
            _guard(subject, config.guard, checkout, _command_env(base_ref, tip, gated, refresh))
            if not steps.command:
                return verdict
            _remove_held(checkout)
        plan_result: PlanVerdict | None = None
        if config.plan is not None:
            # THE PLAN: before the slot probe, so a refusal takes no slot.
            plan_result = _plan(
                subject, config, quiet, tree, scratch, merge_sha, base_ref, tip, gated, objects,
                plan_only=plan_only, refresh=refresh,
            )
        if plan_only:
            return None
        run_config = config
        if refresh and previously_built and config.recheck is not None:
            fallback_reasons: list[str] = []
            if prior_shared_failure:
                fallback_reasons.append("previous build was accepted with --override over a shared failure")
            if config.plan is not None and plan_result is None:
                fallback_reasons.append("the plan gave no verdict")
            if fallback_reasons:
                cli.say(
                    f"merge build {subject.label}: {' and '.join(fallback_reasons)};"
                    " running full command instead of recheck"
                )
            else:
                run_config = replace(config, command=config.recheck)
        candidate = _candidate(quiet, tree, tip, gated, written) if pr else None
        # A plan with no verdict left admission to the command, which then has to run.
        unplanned = config.plan is not None and plan_result is None
        if candidate is not None and not refresh and not unplanned:
            log = _passed_log(subject, config.command, candidate)
            if log is not None:
                return replace(verdict, log_paths=(log,))
            if merge_ref is not None:
                doubt = _merge_ref(subject, merge_ref, config, quiet, tree, tip, gated, written, candidate)
                if doubt is not None:
                    cli.say(f"merge build {subject.label}: the PR's merge ref does not stand in for the build: {doubt}; building")
                elif config.merge_ref_rest is None:
                    return verdict
                else:
                    run_config = replace(config, command=config.merge_ref_rest)
                    log = _passed_log(subject, run_config.command, candidate)
                    if log is not None:
                        return replace(verdict, log_paths=(log,))
        runner = _slot_runner()
        ran = _run(
            subject, run_config, runner, ceiling, tree, scratch, "build", base_ref, tip, gated,
            f"{why}; building {gated[:8]} merged with {base_ref} at {tip[:8]} ({merge_sha[:8]})", candidate,
            refresh=refresh,
        )
        if ran.log_dir is not None:
            log_paths = tuple(dict.fromkeys((*log_paths, os.path.join(ran.log_dir, "build.log"))))
        # Preserve the original BuildConfig so a later refresh can still fall back to full command.
        verdict = replace(verdict, log_paths=log_paths)
        if ran.status == "0":
            cli.say(f"merge build {subject.label}: PASSED in {ran.took}s ({run_config.command})")
            return verdict
        if not ran.status:
            _no_verdict(subject, run_config, ran, "the build of its merge commit")
        cli.say(f"merge build {subject.label}: FAILED (exit {ran.status}) after {ran.took}s; its output:")
        for line in _shown(ran.log):
            cli.say(f"  | {line}")
        shared = _against_base(
            subject, run_config, runner, ceiling, scratch, tree, objects, quiet, base_ref, tip, gated, ran, override,
            refresh=refresh,
        )
        return replace(verdict, shared_failure=shared)
    except cli.Exit as exc:
        if previous_logs:
            raise cli.Exit(exc.rc, exc.message + retained_build_logs(log_paths), raw=exc.raw) from None
        raise
    finally:
        # Held from its first instruction (as in _supervised), so no signal skips the removal.
        # Inline, not _remove_held: a call is where CPython runs a signal handler, so a helper's
        # hold would start one call too late for the scratch's own removal.
        was, _INTERRUPTS.holding = _INTERRUPTS.holding, True
        try:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)
        finally:
            _INTERRUPTS.holding = was
        _INTERRUPTS.check()


def _candidate(quiet: list[str], tree: str, tip: str, gated: str, written: str) -> buildhistory.Candidate | None:
    """THE PASSED CANDIDATE's key for ``gated`` merged with ``tip`` as the tree ``written``; None
    when git does not answer, so the build runs and leaves no pass."""
    base = _git([*quiet, "rev-parse", "--verify", f"{tip}^{{tree}}"], tree)
    bases = _git([*quiet, "merge-base", "--all", tip, gated], tree)
    base_tree, found = base.stdout.strip(), sorted(bases.stdout.split())
    if base.rc != 0 or not _SHA.fullmatch(base_tree) or bases.rc != 0 or not found:
        return None
    return buildhistory.Candidate(gated, base_tree, " ".join(found), written)


def _passed_log(subject: _Subject, command: str, candidate: buildhistory.Candidate) -> str | None:
    """The log of ``command``'s pass that stands for this build (THE PASSED CANDIDATE), having said so."""
    earlier = buildhistory.passed(subject.repo, command, candidate)
    if earlier is None:
        return None
    log = os.path.join(earlier.log_dir, "build.log")
    cli.say(
        f"merge build {subject.label}: NOT rebuilt — this head merged with this base tree already PASSED on this"
        f" box at {earlier.at}, in {earlier.seconds}s ({command}); its log: {shlex.quote(log)}"
    )
    return log


def _merge_ref(
    subject: _Subject, read: MergeRef, config: BuildConfig, quiet: list[str], tree: str, tip: str, gated: str,
    written: str, candidate: buildhistory.Candidate,
) -> str | None:
    """THE MERGE REF: None, having said which runs tested ``candidate`` and what is left to run, or
    why they do not stand in. What this box knows goes first, before any read of GitHub."""
    unresolved = buildhistory.unresolved(subject.repo, config.command, candidate)
    if unresolved is not None:
        return unresolved
    sides = [_git([*quiet, "ls-tree", "-d", rev, ".github"], tree) for rev in (tip, written)]
    if any(side.rc != 0 or not side.stdout for side in sides) or sides[0].stdout != sides[1].stdout:
        return "the merge changes .github, whose workflows would vouch for it (or it could not be compared)"
    found = read()
    if isinstance(found, str):
        return found
    for one in found:
        if _candidate(quiet, tree, one.base, gated, one.tree) != candidate:
            return (
                f"{shlex.quote(one.job.name)} tested another merge: {one.sha[:8]} (tree {one.tree[:8]}, base {one.base[:8]}),"
                f" where this one has tree {written[:8]} on {tip[:8]}"
            )
    runs = dict.fromkeys(f"{one.url} at {one.sha[:8]}" for one in found)
    left = "nothing is left to run" if config.merge_ref_rest is None else f"left to run: {config.merge_ref_rest}"
    cli.say(
        f"merge build {subject.label}: NOT re-tested — the PR's merge ref already PASSED this merge (tree {written}):"
        f" {', '.join(runs)}, {len(found)} job(s); {left}"
    )
    return None


def _remove_held(path: str) -> None:
    """Remove ``path`` inside the scratch with signals held, acting on a held one after it. A
    signal at the call itself ends merge before the hold; the scratch's own removal (inline in
    _build_in_scratch) still takes ``path`` with it."""
    was, _INTERRUPTS.holding = _INTERRUPTS.holding, True
    try:
        shutil.rmtree(path, ignore_errors=True)
    finally:
        _INTERRUPTS.holding = was
    _INTERRUPTS.check()


def _status_text(status: str) -> str:
    """A wrapper's status file, stripped; "" when there is none (the command never ended on its own)."""
    try:
        with open(status, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _wrong(exc: OSError, scratch: str | None, parent: str | None = None) -> str:
    """THE SCRATCH: this module's own write in it failed with ``exc`` (None: it was never made)."""
    if scratch is not None:
        return scratchspace.refusal(exc, os.path.dirname(scratch), scratch)
    # A failed mkdir has no scratch yet. tempfile's cached directory can be on another volume.
    at = parent or tempfile.tempdir
    return scratchspace.refusal(exc, os.path.realpath(at)) if at else exc.strerror or str(exc)


def _if_full(scratch: str) -> str:
    """THE SCRATCH, after a git step in it failed, which hides the errno: " " and what fills its
    volume, or ""."""
    exc = scratchspace.probe(scratch)
    return " " + _wrong(exc, scratch) if exc is not None and scratchspace.is_full(exc) else ""


def _scratch_parent() -> str | None:
    """THE SCRATCH's directory: TMPDIR's, else the state's; None leaves the choice to tempfile."""
    return os.environ.get("TMPDIR") or buildhistory.state_dir(os.environ)


def _make_scratch(parent: str | None) -> str:
    """A private directory in ``parent``, by the name ``watch`` sweeps. The caller holds signals until
    the path is in its hand."""
    if parent and not os.environ.get("TMPDIR"):
        os.makedirs(parent, exist_ok=True)
    return os.path.realpath(tempfile.mkdtemp(prefix=f"pr-review-build.{proc.own_pid()}.", dir=parent))


@dataclass(frozen=True)
class _Gap:
    kind: Literal["shallow", "partial", "unread"]
    answer: str  # what git said of the depth; unread: which of the two git did not say, and why


def _history_gap(quiet: list[str], root: str) -> _Gap | None:
    """Why the clone ``root`` cannot lend its objects (HOSTS AND CLONES): shallow, partial, or a read
    of either that git did not answer; None for a full clone."""
    shallow = _clone_read([*quiet, "rev-parse", "--is-shallow-repository"], root)
    if shallow.rc != 0:
        return _Gap("unread", f"shallow ({_cause(shallow)})")
    if shallow.stdout.strip() != "false":
        return _Gap("shallow", _first_line(shallow))
    partial = _clone_read([*quiet, "config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$"], root)
    if partial.rc not in (0, 1):  # 1 is git's "no such setting"
        return _Gap("unread", f"partial ({_cause(partial)})")
    return _Gap("partial", "") if partial.stdout.strip() else None


def _object_store(quiet: list[str], root: str) -> tuple[str, str]:
    """The clone's common git directory and the object store in it, each "" when not found."""
    common = _git([*quiet, "rev-parse", "--path-format=absolute", "--git-common-dir"], root).stdout.strip()
    objects = os.path.join(common, "objects")
    return common, objects if common and os.path.isdir(objects) else ""


def _new_repo(scratch: str, tree: str, objects: str) -> str:
    """The build's own repository at ``tree``: it borrows the clone's objects (alternates, read
    only) and has its own config, refs and index, so the clone's sparse-checkout, hooks and refs
    are not the build's, and a git write the build makes lands here and goes with the scratch.
    Returns what went wrong, or ""."""
    made = _git(["init", "--quiet", "--template=", tree], scratch)
    if made.rc != 0:
        return _first_line(made) + _if_full(scratch)
    info = os.path.join(tree, ".git", "objects", "info")
    try:
        os.makedirs(info, exist_ok=True)
        with open(os.path.join(info, "alternates"), "w", encoding="utf-8") as handle:
            handle.write(objects + "\n")
    except OSError as exc:
        return _wrong(exc, scratch)
    return ""


class _CodeReader:
    """COMMENTS ONLY on one side: whether it changed a path in code since ``base``. git's raw diff
    of ``paths`` (the ones a ``comments`` glob matches and no rename touched, up to
    ``COMMENT_PATHS``) is read once, at the first question; every other path, and every path when
    that diff does not answer, is changed in code."""

    def __init__(
        self, quiet: list[str], tree: str, base: str, side: str, paths: tuple[str, ...], config: BuildConfig,
        renamed: frozenset[str],
    ) -> None:
        self.quiet, self.tree, self.base, self.side = quiet, tree, base, side
        eligible = [
            p for p in dict.fromkeys(paths)
            if p not in renamed and any(fnmatch.fnmatchcase(p, g) for g in config.comments)
            and commentonly.language(p) is not None
        ]
        self.eligible = frozenset(eligible[:COMMENT_PATHS])
        self.raw: dict[str, tuple[str, str, str, str, str]] | None = None
        self.failed = ""

    def _read(self) -> dict[str, tuple[str, str, str, str, str]]:
        if self.raw is None:
            self.raw = {}
            done = _git(
                [*self.quiet, "--literal-pathspecs", "diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                 "--no-color", "--no-ext-diff", self.base, self.side, "--", *sorted(self.eligible)],
                self.tree,
            )
            fields = done.stdout.split("\0")
            if fields and fields[-1] == "":
                fields.pop()
            if done.rc != 0 or len(fields) % 2:
                self.failed = f"git diff {self.base[:8]} {self.side[:8]} did not answer ({_first_line(done)})"
                return self.raw
            for meta, path in zip(fields[0::2], fields[1::2], strict=True):
                parts = meta.lstrip(":").split(" ")
                if len(parts) != 5:
                    self.failed = f"git diff {self.base[:8]} {self.side[:8]} said {meta!r}"
                    self.raw = {}
                    return self.raw
                self.raw[path] = (parts[0], parts[1], parts[2], parts[3], parts[4])
        return self.raw

    def code(self, path: str) -> bool:
        """True unless this side's change of ``path`` is in comments and blanks only (or none)."""
        if path not in self.eligible:
            return True
        raw = self._read()
        if self.failed:
            return True
        if path not in raw:
            return False  # git sees no change of it on this side
        old_mode, new_mode, old_sha, new_sha, status = raw[path]
        if status != "M" or old_mode != new_mode or old_mode not in ("100644", "100755"):
            return True
        old, new = _blob(self.quiet, self.tree, old_sha), _blob(self.quiet, self.tree, new_sha)
        return old is None or new is None or not commentonly.same_code(path, old, new)


def _blob(quiet: list[str], tree: str, spec: str) -> str | None:
    """The blob ``spec`` names (an id, or ``<tree-ish>:<path>``) as text, None when git cannot
    read it or it is over ``COMMENT_BYTES``."""
    size = _git([*quiet, "cat-file", "-s", spec], tree).stdout.strip()
    if not size.isascii() or not size.isdigit() or len(size) > 12 or int(size) > COMMENT_BYTES:
        return None
    done = _git([*quiet, "cat-file", "blob", spec], tree)
    return done.stdout if done.rc == 0 else None


def _merged_keeps(quiet: list[str], tree: str, written: str, other: str, path: str) -> bool:
    """COMMENTS ONLY's last check on a path one side changed in comments only: the merge's code
    there is the other side's (``other``). Without it, a side that moves comment delimiters over
    duplicated code reads as comments only, and the merge can drop the other side's edit."""
    merged, theirs = _blob(quiet, tree, f"{written}:{path}"), _blob(quiet, tree, f"{other}:{path}")
    if merged is None or theirs is None:
        return False
    code = commentonly.code_of(path, merged)
    return code is not None and code == commentonly.code_of(path, theirs)


def _comments_only(
    subject: _Subject, quiet: list[str], tree: str, tip: str, gated: str, written: str, config: BuildConfig,
    cand: Candidates,
) -> str:
    """COMMENTS ONLY (module docstring): why there is no build after all, or "" to build."""
    bases = _git([*quiet, "merge-base", "--all", tip, gated], tree)
    found = bases.stdout.split()
    if bases.rc != 0 or len(found) != 1 or not _SHA.fullmatch(found[0]):
        cli.say(
            f"merge build {subject.label}: comments not compared: the merge base is not one commit"
            f" ({_first_line(bases) if bases.rc else f'{len(found)} found'}); building"
        )
        return ""
    base = found[0]
    globs = " ".join(config.comments)
    if config.trigger == "same-input":
        tip_side = _CodeReader(quiet, tree, base, tip, cand.shared, config, cand.renamed)
        head_side = _CodeReader(quiet, tree, base, gated, cand.shared, config, cand.renamed)
        code: list[str] = []
        moved: list[str] = []
        for p in cand.shared:
            in_tip, in_head = tip_side.code(p), head_side.code(p)
            if in_tip and in_head:
                code.append(p)
            elif not _merged_keeps(quiet, tree, written, tip if in_tip else gated, p):
                moved.append(p)
        failed = tip_side.failed or head_side.failed
        if failed:
            cli.say(f"merge build {subject.label}: comments not fully compared: {failed}")
        if code:
            cli.say(f"merge build {subject.label}: changed in code on both sides: {_named(code)}")
        if moved:
            cli.say(f"merge build {subject.label}: merged into code that is not the code-changing side's: {_named(moved)}")
        if code or moved:
            return ""
        return (
            f"each of the {len(cand.shared)} build input(s) changed on both sides ({_named(list(cand.shared))})"
            f" changed in comments only on one side (comments {globs})"
        )
    mine = _CodeReader(quiet, tree, base, gated, cand.mine, config, cand.renamed)
    theirs = _CodeReader(quiet, tree, base, tip, cand.theirs, config, cand.renamed)
    # Paths no reader reads first: any() stops at the first changed in code, before a git call.
    pr_code = any(mine.code(p) for p in sorted(cand.mine, key=lambda p: p in mine.eligible))
    shared = [p for p in cand.mine if p in set(cand.theirs)]
    # A side read as comments only counts as code where the merge's code of a path both changed
    # is not the other side's (_merged_keeps).
    pr_code = pr_code or not all(_merged_keeps(quiet, tree, written, tip, p) for p in shared)
    base_code = pr_code and any(theirs.code(p) for p in sorted(cand.theirs, key=lambda p: p in theirs.eligible))
    base_code = base_code or (pr_code and not all(_merged_keeps(quiet, tree, written, gated, p) for p in shared))
    failed = mine.failed or theirs.failed
    if failed:
        cli.say(f"merge build {subject.label}: comments not fully compared: {failed}")
    if pr_code and base_code:
        return ""
    side, paths = ("the PR", cand.mine) if not pr_code else ("the base", cand.theirs)
    return (
        f"trigger any-input, and {side} changed its build input(s) in comments only"
        f" ({_named(list(paths))}; comments {globs})"
    )


def _commit_out(
    quiet: list[str], tree: str, written: str, tip: str, gated: str, message: str, what: str, *,
    checkout: bool = True,
) -> tuple[str, str]:
    """A commit of the tree ``written`` with the merge's two parents (THE COMMAND'S CONTRACT),
    checked out in full at ``tree``, a directory of the scratch, for a build: ``(its sha, "")`` or
    ``("", what went wrong)``."""
    ident = dict(os.environ)
    for role in ("AUTHOR", "COMMITTER"):
        ident[f"GIT_{role}_NAME"] = "ship-pr merge build"
        ident[f"GIT_{role}_EMAIL"] = "ship-pr@localhost"
    commit = _git([*quiet, "commit-tree", written, "-p", tip, "-p", gated, "-m", message], tree, env=ident)
    sha = commit.stdout.strip()
    if commit.rc != 0 or not _SHA.fullmatch(sha):
        return "", f"{what} could not be written ({_first_line(commit)})" + _if_full(os.path.dirname(tree))
    if not checkout:
        return sha, ""
    out = _git([*quiet, "-c", "core.sparseCheckout=false", "checkout", "--quiet", "--detach", sha], tree)
    if out.rc != 0:
        return "", f"{what} could not be checked out ({_first_line(out)})" + _if_full(os.path.dirname(tree))
    return sha, ""


@dataclass(frozen=True)
class _Ran:
    """One run of the command: ``status`` is the command's verdict from the status file ("" on
    a wrapper refusal or deadline), ``done`` the wrapper's own result,
    ``took`` the seconds the command ran (with no sign of its start, the whole wait for the
    wrapper), ``log_dir`` the durable copy's directory when kept, and ``started`` whether it did start;
    ``earlier`` the build history as this run found it; ``slot_wait`` THE SLOT WAIT's bound and what
    set it, when the run went through a slot (None: bare)."""

    status: str
    done: proc.Completed
    took: int
    log: str
    log_dir: str | None
    started: bool = True
    earlier: tuple[buildhistory.Row, ...] = ()
    slot_wait: tuple[int, str] | None = None


_STAGING_AGE = 7 * 86400
_SWEEP_INTERVAL = 86400
_STAGING_NAMES = (".pending", ".retired")
_LOG_LOCK = ".lock"
_LOG_LAYOUT = (
    re.compile(r"[A-Za-z0-9._-]+--[A-Za-z0-9._-]+"),
    re.compile(r"(?:[1-9][0-9]*|dry-run|plan-only|recheck-only)"),
    _SHA, _SHA,
    re.compile(r"(?:build|base|plan)"),
)


@contextlib.contextmanager
def _open_log_dir(name: str, parent: int | None = None) -> Generator[int]:
    # Open each component from its parent so a concurrent symlink swap cannot redirect deletion.
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _try_staging_lock(parent: int, leaf: str, *, create: bool = False) -> Generator[int]:
    import fcntl  # HOSTS AND CLONES: retention runs only on POSIX.

    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(leaf, flags | (os.O_CREAT if create else 0), 0o600, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (create and info.st_nlink != 1):
            raise OSError("unexpected staging lock file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _staging_in_old_command(directory: int, cutoff: float) -> list[str]:
    if os.fstat(directory).st_mtime >= cutoff:
        return []
    staged: list[str] = []
    for leaf in _STAGING_NAMES:
        with contextlib.suppress(FileNotFoundError):
            info = os.stat(leaf, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                staged.append(leaf)
    return staged


def _remove_staging(directory: int, leaf: str, pair: set[str], cutoff: float) -> None:
    with _open_log_dir(leaf, directory) as staging, os.scandir(staging) as entries:
        if os.fstat(staging).st_mtime >= cutoff:
            return
        files: list[str] = []
        for entry in entries:
            if entry.name not in pair:
                return
            info = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
                return
            files.append(entry.name)
        for name in files:
            os.unlink(name, dir_fd=staging)
        os.rmdir(leaf, dir_fd=directory)


def _reap_staging(directory: int, path: Path, cutoff: float) -> None:
    with contextlib.suppress(OSError):
        if not _staging_in_old_command(directory, cutoff):
            return
        with _try_staging_lock(directory, _LOG_LOCK):
            pair = {f"{path.name}.log", f"{path.name}.status"}
            for leaf in _staging_in_old_command(directory, cutoff):
                try:
                    _remove_staging(directory, leaf, pair, cutoff)
                except OSError as exc:
                    warn(f"could not reap merge-build staging {shlex.quote(str(path / leaf))} ({exc.strerror})")


def _walk_staging(directory: int, path: Path, levels: tuple[re.Pattern[str], ...], cutoff: float) -> None:
    if not levels:
        _reap_staging(directory, path, cutoff)
        return
    with contextlib.suppress(OSError), os.scandir(directory) as entries:
        for entry in entries:
            if levels[0].fullmatch(entry.name):
                with contextlib.suppress(OSError), _open_log_dir(entry.name, directory) as child:
                    _walk_staging(child, path / entry.name, levels[1:], cutoff)


def sweep_scratch(env: Mapping[str, str]) -> None:
    """A killed build can predate its first log, so this sweep cannot depend on log retention."""
    state = buildhistory.state_dir(env)
    if os.name != "posix" or state is None:
        return
    with contextlib.suppress(OSError), _open_log_dir(os.path.realpath(state)) as builds, os.scandir(builds) as entries:
        for entry in entries:
            match = re.fullmatch(r"pr-review-build\.([1-9][0-9]*)\..+", entry.name)
            if not match:
                continue
            with contextlib.suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not budget.pid_alive(match[1]):
                    shutil.rmtree(entry.name, dir_fd=builds)


def sweep_staging(env: Mapping[str, str]) -> None:
    """Best-effort staging cleanup alongside watch's scratch sweep (LOG RETENTION)."""
    state = buildhistory.state_dir(env)
    if os.name != "posix" or state is None:
        return
    root = Path(state)
    with contextlib.suppress(OSError), _open_log_dir(str(root)) as builds, _open_log_dir("logs", builds) as logs:
        with _try_staging_lock(logs, ".staging-sweep", create=True) as lock:
            now = time.time()
            stamp = os.fstat(lock)
            if stamp.st_size and 0 <= now - stamp.st_mtime < _SWEEP_INTERVAL:
                return
            _walk_staging(logs, root / "logs", _LOG_LAYOUT, now - _STAGING_AGE)
            os.write(lock, b"1")


@contextlib.contextmanager
def _retain(
    repo: str, run: str, head: str, base: str, name: str, log: str, status: str,
) -> Generator[str | None]:
    """Publish the pair, then let the caller report it before retiring earlier evidence. ``run`` is
    the PR, or a dry run's ``dry_logs``: evidence is retired only within one ``run``."""
    import fcntl  # HOSTS AND CLONES: retention runs only on POSIX.

    root = buildhistory.state_dir(os.environ) if repo else None
    if root is None:
        yield None  # fixtures can explicitly disable state; config-only dry runs have no repo
        return
    candidate = Path(os.path.abspath(os.path.join(root, "logs", repo.replace("/", "--"), run, head, base)))
    directory = candidate / name
    attempt = directory / uuid4().hex
    pending, retired = (directory / leaf for leaf in _STAGING_NAMES)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        lock = (directory / _LOG_LOCK).open("ab")
    except OSError as exc:
        fail(3, f"NOT merging: could not retain merge-build log/status in {shlex.quote(str(directory))}: {exc}")
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for leftover in (pending, retired):
                if leftover.exists():
                    shutil.rmtree(leftover)
            pending.mkdir()
            try:
                for source, leaf in ((log, f"{name}.log"), (status, f"{name}.status")):
                    if os.path.exists(source):
                        shutil.copyfile(source, pending / leaf)
                    else:
                        (pending / leaf).write_bytes(b"")
                pending.rename(attempt)
            finally:
                if pending.exists():
                    shutil.rmtree(pending)
        except OSError as exc:
            fail(3, f"NOT merging: could not retain merge-build log/status in {shlex.quote(str(directory))}: {exc}")
        yield str(attempt)
        try:
            for previous in directory.iterdir():
                if previous != attempt and re.fullmatch(r"[0-9a-f]{32}", previous.name):
                    previous.rename(retired)
                    shutil.rmtree(retired)
            for suffix in ("log", "status"):
                (candidate / f"{name}.{suffix}").unlink(missing_ok=True)
        except OSError as exc:
            fail(3, f"NOT merging: could not retire earlier merge-build log/status in {shlex.quote(str(directory))}: {exc}")


def _run(
    subject: _Subject, config: BuildConfig, runner: str | None, ceiling: Ceiling | None, tree: str,
    scratch: str, name: str, base_ref: str, tip: str, gated: str, what: str,
    candidate: buildhistory.Candidate | None = None, *, refresh: bool = False,
) -> _Ran:
    """The command at the root of ``tree``, its output to ``<scratch>/<name>.log``, inside the
    box's slot when it has slots, bounded either way (HOW IT BUILDS). ``candidate`` goes into its
    receipt (THE PASSED CANDIDATE)."""
    log = os.path.join(scratch, f"{name}.log")
    status = os.path.join(scratch, f"{name}.status")
    wrapper_name = _RECHECK_NAME if subject.dry_logs == _RECHECK_LOGS else _WRAPPER_NAME
    wrapped = _wrapped(wrapper_name, config.command, log, status)
    if subject.pr:
        wrapped.append(f"{subject.repo}#{subject.pr}")
    bound = float(config.timeout)
    slot_wait: tuple[int, str] | None = None
    if runner:
        # THE SLOT WAIT and THE WINDOW WAIT: their bounds read now, after the setup, from what is
        # left of the ceiling. The one slot call: a flag the slot takes goes here.
        # A merge turn's build takes neither from the ceiling (MERGE TURNS).
        waits_from = None if subject.turn else ceiling
        slot_wait = slot_bound(waits_from, subject.slot_wait)
        if subject.turn and subject.slot_wait is None:
            slot_wait = slot_wait[0], "the default under a merge turn"
        window = window_bound(waits_from)
        where_run = (
            f"in a run-time slot (a free slot waited for up to {slot_wait[0]}s, {slot_wait[1]};"
            f" a measurement on this box waited for up to {window}s)"
        )
        own = ["--own-checkout", subject.clone] if subject.clone else []
        # THE SHORT LANE: a build whose own bound fits the short class declares it, its deadline unchanged.
        short = config.timeout <= SHORT_BOUND
        where_run += (f"; the short class, so the box's short-batch lane may take it (timeout {config.timeout}s"
                      f" within {SHORT_BOUND}s)" if short else
                      f"; an ordinary batch, not the short class (timeout {config.timeout}s exceeds its {SHORT_BOUND}s)")
        wrapped = ["bash", runner, "execution", "slot", "--cpu", "--wait", str(slot_wait[0]),
                   f"--wait-window={window}", *own, *(["--short"] if short else []), "--deadline", str(config.timeout),
                   "--", *wrapped]
        bound += slot_wait[0] + window + 120
    else:
        where_run = "bare (this box has no run-time slots)"
    cli.say(f"merge build {subject.label}: {what} {where_run}, bound {config.timeout}s: {config.command}")
    if runner:
        sys.stderr.write(f"merge build {subject.label}: awaiting execution slot\n")
        sys.stderr.flush()
    # THE COMMAND'S CONTRACT: the merge commit's parents, target branch and refresh state, by name.
    env = _command_env(base_ref, tip, gated, refresh)
    if subject.dry_logs == _RECHECK_LOGS:
        # Its closing line is this batch's evidence, so its slot adds none to the run (fleetworker/runfacts.py).
        env.pop("BG_RUN_DIR", None)
    started = time.monotonic()
    try:
        # Forwarded, not captured: the slot's lines (the measurement it waits for, by request id)
        # reach the caller as the slot says them (THE WINDOW WAIT); the command's own output
        # goes to the log.
        done = _supervised(wrapped, tree, bound, env, end_group=True, forward=True)
    except (ValueError, OSError) as exc:
        # A command no exec can take (a NUL in it, past the argument limit): the config's fault.
        where_fix = "the file on the default branch" if subject.pr else "the config"
        fail(2, f"{subject.stop}: {CONFIG_FILE}'s command cannot be run ({exc}); fix {where_fix}.")
    took = int(time.monotonic() - started)
    timed_out = done.rc == 124
    rc_text = _status_text(status)
    ran_for = _ran_for(status, rc_text != "")
    if runner and subject.clone and ran_for is None and done.rc == OWN_STATUS:
        # THE WINDOW WAIT: the slot refused, its line above, because the measurement holding the box
        # is this clone's worker's own; the command never ran, so there is nothing to record.
        fail(
            4,
            f"{subject.stop}: the measurement holding this box is your own (the slot's OWN MEASUREMENT line",
            "above), and the merge build would wait for it while it waits for you: conclude your",
            "EXECUTION_RESULT first (report the run's result line and end the turn), then re-run merge.",
        )
    earlier = buildhistory.read(subject.repo, config.command)
    outcome: buildhistory.Recorded
    if ran_for is None:
        outcome = "unstarted"
    elif timed_out:
        outcome = "overran"
    elif rc_text == "0":
        outcome = "passed"
    else:
        outcome = "failed"
    # Retention itself can refuse before the receipt write on a full disk.
    recorded = False
    try:
        with _retain(subject.repo, subject.pr or subject.dry_logs, gated, tip, name, log, status) as log_dir:
            if log_dir:
                cli.say(f"merge build {subject.label}: retained log/status in {shlex.quote(log_dir)}")
            recorded = buildhistory.record(subject.repo, config.command, outcome, took if ran_for is None else ran_for,
                                           config.timeout, log_dir=log_dir, candidate=candidate)
    finally:
        if not recorded and subject.repo and outcome in ("failed", "overran"):
            risk = (" A retry may still reuse an earlier local pass or, where enabled, a CI pass for this merge."
                    if candidate is not None else "")
            warn(f"merge build {subject.label}: could not confirm the {name} receipt ({outcome}).{risk}")
    if candidate is not None and outcome == "passed" and log_dir is not None and ran_for is not None:
        buildhistory.settle(subject.repo, config.command, ran_for, log_dir, candidate)  # the retention completed
    return _Ran("" if timed_out else rc_text, done, took if ran_for is None else ran_for,
                log, log_dir, ran_for is not None, tuple(earlier), slot_wait)


def _guard(subject: _Subject, command: str, checkout: str, env: dict[str, str]) -> None:
    cli.say(f"merge build {subject.label}: guard before any slot, bound {GUARD_TIMEOUT}s: {command}")
    try:
        done = _supervised(["sh", "-c", command], checkout, GUARD_TIMEOUT, env, forward=True, end_group=True)
    except (OSError, ValueError) as exc:
        fail(3, f"{subject.stop}: guard could not start ({exc}).")
    if done.timed_out:
        fail(3, f"{subject.stop}: guard did not finish within {GUARD_TIMEOUT}s.")
    if done.rc != 0:
        fail(1, f"{subject.refuse}: guard failed (exit {done.rc}). See its output above. --override cannot skip it.")
    cli.say(f"merge build {subject.label}: guard PASSED")


def _plan(subject: _Subject, config: BuildConfig, quiet: list[str], tree: str, scratch: str, merge_sha: str,
          base_ref: str, tip: str, gated: str, objects: str, *, plan_only: bool, refresh: bool) -> PlanVerdict | None:
    """THE PLAN (module docstring): run ``config.plan`` in a checkout of its own of the merge
    commit, bare, before the slot probe; return the ``PlanVerdict`` (or None on no verdict, with
    the build's ``tree`` untouched), or end the command with the refusal when the plan's verdict is
    ``unadmitted``. The plan-only read ends with exit 3 on the same no-verdict reasons that send a
    merge on to the build."""
    assert config.plan is not None
    label = subject.label
    log = os.path.join(scratch, "plan.log")
    status = os.path.join(scratch, "plan.status")
    checkout = os.path.join(scratch, "plan")
    cli.say(f"merge build {label}: its plan first, bare and before any slot, bound {config.plan_timeout}s: {config.plan}")
    started = time.monotonic()
    done: _Supervised | None = None
    unstarted = _separate_checkout(quiet, checkout, scratch, objects, merge_sha, tree)
    if not unstarted:
        wrapped = ["sh", "-c", _PLAN_WRAPPER, _PLAN_WRAPPER_NAME, config.plan, log, status]
        env = _command_env(base_ref, tip, gated, refresh)
        try:
            done = _supervised(wrapped, checkout, float(config.plan_timeout), env, merged=True, end_group=True)
        except (ValueError, OSError) as exc:
            unstarted = str(exc)
    took = int(time.monotonic() - started)
    with _retain(subject.repo, subject.pr or subject.dry_logs, gated, tip, "plan", log, status) as log_dir:
        if log_dir:
            cli.say(f"merge build {label}: retained the plan's log/status in {shlex.quote(log_dir)}")
    # Its checkout goes now, so the build's slot is not taken beside it.
    _remove_held(checkout)
    # The closed list (THE PLAN): a verdict -- read only when the plan AND its wrapper exited 0 --
    # or which no-verdict this is.
    verdict: PlanVerdict | str
    if done is None:
        verdict = f"it could not be started ({unstarted})"
    elif done.timed_out:
        verdict = f"it did not finish within {config.plan_timeout}s (the plan-timeout)"
    else:
        rc_text = _status_text(status)
        if rc_text and rc_text != "0":
            verdict = f"it exited {rc_text}"
        elif done.rc != 0 or not rc_text:
            verdict = f"its wrapper exited {done.rc} before it did ({_first_line(done)})"
        else:
            verdict = plan_verdict(log)
    given = f" ({subject.unnamed})" if subject.unnamed else ""
    if isinstance(verdict, str):
        result = f"merge build {label}: the plan gave NO VERDICT after {took}s: {verdict}"
        if not plan_only:
            cli.say(f"{result}; the build decides{given}")
        for line in _shown(log, diagnostics=False)[-OVERRUN_LINES:] if os.path.exists(log) else []:
            cli.say(f"  | {line}")
        if plan_only:
            fail(3, f"{result}{given}")
        return None
    if verdict.word == "unadmitted":
        cli.say(f"merge build {label}: the plan says no record admits what it owes, after {took}s; its output:")
        for line in _shown(log):
            cli.say(f"  | {line}")
        after_record = "then repeat this read." if plan_only else "then merge again; --override does not go over this."
        fail(
            1,
            f"{subject.refuse}: the plan of {gated[:8]} merged with {tip[:8]} owes {verdict.what or 'a run'}, and no",
            f"record admits it ({verdict.line}). Nothing was built and no slot was taken. Record (or waive)",
            f"what it owes as the repository's plan says, {after_record}{given}",
        )
    if plan_only:
        cli.say(f"merge build {label}: plan verdict ({verdict.line}). The build decides admission.{given}")
    elif verdict.word == "admitted":
        cli.say(
            f"merge build {label}: the plan owes {verdict.what or 'a run'}, and a record admits it ({took}s);"
            f" building, and the build decides{given}"
        )
    else:
        cli.say(f"merge build {label}: the plan owes nothing ({took}s); building, and the build decides{given}")
    return verdict


def _separate_checkout(quiet: list[str], checkout: str, scratch: str, objects: str, sha: str, tree: str | None = None) -> str:
    """``sha`` in a repository of its own, for the plan, the guard or the post-merge command. It
    borrows the clone's objects and, for the first two, those of the build's repository ``tree``
    (where the merge commit was written), so writes stay out of the build's tree.
    Returns what went wrong, or ""."""
    with _INTERRUPTS.held():
        made = _new_repo(scratch, checkout, objects)
    _INTERRUPTS.check()
    if made:
        return f"its checkout could not be made: {made}"
    if tree is not None:
        try:
            with open(os.path.join(checkout, ".git", "objects", "info", "alternates"), "a", encoding="utf-8") as handle:
                handle.write(os.path.join(tree, ".git", "objects") + "\n")
        except OSError as exc:
            return f"its checkout could not be made: {_wrong(exc, scratch)}"
    out = _git([*quiet, "-c", "core.sparseCheckout=false", "checkout", "--quiet", "--detach", sha], checkout)
    if out.rc != 0:
        return f"its checkout could not be made: {_first_line(out)}" + _if_full(scratch)
    return ""


def plan_verdict(log: str) -> PlanVerdict | str:
    """THE PLAN's verdict line in the log of a plan that exited 0, or, with no verdict, the reason
    of the closed list (THE PLAN) it is. Read in bounded chunks: a line longer than ``SHOWN_BYTES``
    is read only as far as its prefix."""
    first_found: tuple[str, bool] | None = None  # the first verdict line, and whether it was cut at the bound
    count = 0
    prefix = PLAN_PREFIX.encode()
    try:
        with open(log, "rb") as handle:
            while first := handle.readline(SHOWN_BYTES):
                cut = not first.endswith(b"\n") and len(first) == SHOWN_BYTES
                rest = first
                while cut and rest and not rest.endswith(b"\n"):
                    rest = handle.readline(SHOWN_BYTES)  # past the bound: drained, never read
                if first.startswith(prefix):
                    count += 1  # only the first is kept: a noisy plan costs no memory
                    if first_found is None:
                        # A line cut at the bound is never a verdict, whatever its first bytes say.
                        first_found = (first.decode("utf-8", "replace").removesuffix("\n").removesuffix("\r"), cut)
    except OSError as exc:
        return f"its output could not be read ({exc.strerror})"
    if first_found is None:
        return f"it printed no `{PLAN_PREFIX}` line"
    if count > 1:
        return f"it printed {count} `{PLAN_PREFIX}` lines, where one is its verdict"
    line, cut = first_found
    m = None if cut or not line.isprintable() else _PLAN_VERDICT.fullmatch(line)
    if m is None:
        shown = line[:LINE_CHARS] + ("…" if cut or len(line) > LINE_CHARS else "")
        return f"its `{PLAN_PREFIX}` line is none of the verdict shapes: {shown!r}"
    what = m.group(2) or ""
    if m.group(1) == "admitted":
        return PlanVerdict("admitted", what, line)
    if m.group(1) == "unadmitted":
        return PlanVerdict("unadmitted", what, line)
    return PlanVerdict("nothing-owed", "", line)


def _ran_for(status: str, ended: bool) -> int | None:
    """The seconds the command ran, from ``_WRAPPER``'s marker to its status file, or to now when
    it ``ended`` not by itself; None when it never started."""
    try:
        began = os.stat(f"{status}.started").st_mtime
        return max(int((os.stat(status).st_mtime if ended else time.time()) - began), 0)
    except OSError:
        return None


def _say_progress(label: str, took: int, bound: int, log: str) -> None:
    """How far an overrun's build got: its time, the size of its output, then its last lines."""
    try:
        size = os.stat(log).st_size
    except OSError:
        size = 0
    if not size:
        cli.say(f"merge build {label}: stopped {took}s in, bound {bound}s, having written no output")
        return
    cli.say(f"merge build {label}: stopped {took}s in, bound {bound}s, having written {size} byte(s); its last lines:")
    for line in [*_diagnostics(log), *_shown(log, diagnostics=False)[-OVERRUN_LINES:]]:
        cli.say(f"  | {line}")


def _no_verdict(subject: _Subject, config: BuildConfig, ran: _Ran, what: str) -> NoReturn:
    """A run with no verdict: show what the wrapper said, then exit 4 for a deadline
    (THE BUILD DEADLINE) or 3 for another wrapper failure."""
    label, stop, done = subject.label, subject.stop, ran.done
    for line in (done.stdout + done.stderr).splitlines():
        cli.say(f"  | {line}")
    if done.rc == 124:
        if not ran.started:
            fail(
                4,
                f"{stop}: {what} never started within its waits (bound {config.timeout}s, slot and",
                "window waits apart); no verdict. Re-run merge.",
            )
        _say_progress(label, ran.took, config.timeout, ran.log)
        fail(
            4,
            f"{stop}: {what} did not finish within",
            f"{config.timeout}s ({CONFIG_FILE}'s timeout); no verdict.",
            *buildhistory.overrun_advice(list(ran.earlier), config.timeout, CONFIG_FILE),
        )
    if subject.turn and ran.slot_wait is not None and not ran.started:
        fail(3, *_slot_refusal(subject, ran, what, ran.slot_wait))
    fail(
        3,
        f"{stop}: {what} could not run (the wrapper exited",
        f"{done.rc} before the command did; what it said is above, on stderr). Retry.",
        *_slot_advice(ran),
    )


def _slot_refusal(subject: _Subject, ran: _Ran, what: str, slot_wait: tuple[int, str]) -> tuple[str, ...]:
    """MERGE TURNS: the one line a caller needs after a slot did not start a turn's build. The lease goes back
    as the refusal leaves ``MergeLease.held``, before it is printed."""
    return (
        f"{subject.stop}: the run-time slot did not start {what} (exit {ran.done.rc}; its reason is above).",
        f"Run the same merge again: {subject.turn} -- the merge lease is free (it expires within {LEASE_TTL}s if a",
        f"line above says its release was unconfirmed). This run allowed {slot_wait[0]}s for a free slot",
        f"({slot_wait[1]}) and {SLOT_WAIT}s for a measurement to end: {SLOT_WAIT_FLAG} <seconds> lengthens the wait",
        "for a free slot, and nothing lengthens the wait for a measurement.",
    )


def _slot_advice(ran: _Ran) -> tuple[str, ...]:
    """THE SLOT WAIT: a run the slot's wrapper ended before its command started (not a deadline)
    may be a refusal for want of a free slot, so its refusal names the wait it had and the
    override; nothing for a bare run, a started one or a deadline."""
    if ran.started or ran.slot_wait is None or ran.done.rc == 124:
        return ()
    return (
        "Where the slot refused for want of a free slot (its EXECUTION SLOT REFUSED line), it",
        f"waited {ran.slot_wait[0]}s ({ran.slot_wait[1]}): {SLOT_WAIT_FLAG} <seconds> (merge's and",
        f"merge-build's) or {SLOT_WAIT_VAR}=<seconds> sets that wait for the re-run.",
    )


def _log_lines(log: str) -> list[str] | None:
    """The log's lines (THE BASE ALONE), or None when it is over ``COMPARED_BYTES`` or
    cannot be read: a log not read whole is never "the same"."""
    try:
        with open(log, "rb") as handle:
            data = handle.read(COMPARED_BYTES + 1)
    except OSError:
        return None
    if len(data) > COMPARED_BYTES:
        return None
    return proc.decode(data).splitlines()


_FAILED_CHECK = re.compile(r"FAIL  \S.*")
_PASSED_CHECK = re.compile(r"PASS  \S.*")
_CHECK_DETAIL = re.compile(r" {6}\S.*")
_MEMBER_START = re.compile(r"HARNESS ([A-Za-z0-9_./-]+)(?: --only '.+')? \([A-Za-z0-9_-]+; bash [0-9]+\.[0-9]+ .+\)")
_MEMBER_END = re.compile(r"HARNESS ([A-Za-z0-9_./-]+) exit: [0-9]+")
_SLOT_REUSE = re.compile(
    r"(EXECUTION SLOT [A-Za-z0-9_.-]+: inside slot )[1-9][0-9]*"
    r"( of [1-9][0-9]*, held by an enclosing batch, for: \S.*)"
)
_FLEET_RECORDS = re.compile(r"  real fleet run: /[^;]+; background record: /[^;]+")
_SHARD_FAILED = r"[0-9]+/[0-9]+ \(exit [0-9]+\)"  # run-python-tests.py's run_all_shards
_TIMINGS = (  # Timings (module docstring): (prefix)<secs>(suffix), whole lines only
    re.compile(r"(--- )[0-9]+\.[0-9]{3}(s: (\S+))"),  # the module: checked in _literal
    re.compile(r"(Ran [0-9]+ tests? in )[0-9]+\.[0-9]{3}(s)"),
    re.compile(
        r"(run-python-tests\.py: [1-9][0-9]* of [1-9][0-9]* shards failed \()[0-9]+\.[0-9]"
        rf"(s\): {_SHARD_FAILED}(?:, {_SHARD_FAILED})*)"
    ),
)


_RUN = r"run-python-tests\.py: unittest run ([0-9a-f]{16}) "  # Python runner reports: the run's token
_RUN_BEGINS = re.compile(_RUN + "begins")
_RUN_FAILING = re.compile(_RUN + r"failing test: ((?:FAIL|ERROR|UNEXPECTED-SUCCESS) \S+ \S.*)")
_RUN_ENDS = re.compile(_RUN + r"ends: (0|[1-9][0-9]{0,8}) failing")
_SHARD_HEADER = re.compile(r"(Python shard [0-9]+/[1-9][0-9]*: )([0-9]+)( modules, run )([0-9a-f]{16})")
_SHARD_FAILED_LINE = re.compile(r"(run-python-tests\.py: shard [0-9]+/[1-9][0-9]* failed \(exit -?[0-9]+\)), run ([0-9a-f]{16})")
UNITTEST = "unittest"  # the comparison key's scope of a closed run's failing-test line


def _literal(line: str) -> tuple[str, str]:
    """A line compared literally, as its comparison key: one of the Timings forms (module
    docstring) with its wall-clock figure masked, in a scope no plain line shares, else the line."""
    for form in _TIMINGS:
        timed = form.fullmatch(line)
        if timed and (form.groups < 3 or all(part.isidentifier() for part in timed[3].split("."))):
            return "timing", f"{timed[1]}<secs>{timed[2]}"
    return "", line


class _Runs:
    """Python runner reports (module docstring), read from one log by ``_runner_scopes``."""

    def __init__(
        self, rest: list[str], breaks: frozenset[int], keys: dict[int, tuple[tuple[str, str], ...]],
        failing: Counter[tuple[str, str]], closed: int,
    ):
        self.rest = rest  # the lines outside every closed run, in order
        self.breaks = breaks  # indices into rest where a closed run stood (no adjacency across it)
        self.keys = keys  # indices into rest compared by these keys (any number), not as their lines
        self.failing = failing  # the closed runs' failing tests, counted
        self.closed = closed  # how many runs closed
        # The run markers (begin and end lines) outside every closed run: a run no --all shard
        # reported whole, whose outcome is not read (Python runner reports).
        self.stray = [at for at, line in enumerate(rest) if _RUN_BEGINS.fullmatch(line) or _RUN_ENDS.fullmatch(line)]

    def key(self, at: int, line: str) -> tuple[tuple[str, str], ...]:
        keyed = self.keys.get(at)
        return (_literal(line),) if keyed is None else keyed

    def literal(self) -> Counter[tuple[str, str]]:
        return Counter(key for at, line in enumerate(self.rest) for key in self.key(at, line))


def _run_failing(line: str, token: str) -> str | None:
    """The failing test a failing-test line of run ``token`` names, or None for any other line."""
    failed = _RUN_FAILING.fullmatch(line)
    return failed[2] if failed and failed[1] == token else None


def _runner_scopes(lines: list[str]) -> _Runs:
    """Python runner reports (module docstring): a run closes at the first begin or end line of
    its own token after its begin line when that is an end line whose count is the number of its
    failing-test lines just above it, and only for a token a shard header names; a run that does
    not close is no run, and its lines stay. A shard record keys by the closed run its token
    names, wherever it stands."""
    marks: dict[str, list[int]] = {}  # each token's begin and end lines, in order
    owned: set[str] = set()  # the tokens a shard header of --all names: only their runs are read
    for at, line in enumerate(lines):
        if mark := _RUN_BEGINS.fullmatch(line) or _RUN_ENDS.fullmatch(line):
            marks.setdefault(mark[1], []).append(at)
        elif header := _SHARD_HEADER.fullmatch(line):
            owned.add(header[4])
    rest: list[str] = []
    breaks: set[int] = set()
    failing: Counter[tuple[str, str]] = Counter()
    runs: dict[str, list[str]] = {}  # each closed run's failing tests, by its token
    closed = 0
    at = 0
    while at < len(lines):
        if (begins := _RUN_BEGINS.fullmatch(lines[at])) and begins[1] in owned:
            token = begins[1]
            own = marks[token]
            following = bisect.bisect_right(own, at)
            end = own[following] if following < len(own) else None
            ending = _RUN_ENDS.fullmatch(lines[end]) if end is not None else None
            if end is not None and ending is not None:
                first = end - int(ending[2])  # the failing-test block: lines[first:end], inside the run
                tests = [_run_failing(lines[i], token) for i in range(first, end)] if first > at else [None]
                if all(tests) and (first == at + 1 or _run_failing(lines[first - 1], token) is None):
                    named = sorted(test for test in tests if test)
                    failing.update((UNITTEST, test) for test in named)
                    runs.setdefault(token, []).extend(named)
                    closed += 1
                    breaks.add(len(rest))
                    at = end + 1
                    continue
        rest.append(lines[at])
        at += 1
    keys: dict[int, tuple[tuple[str, str], ...]] = {}
    for at, line in enumerate(rest):
        if header := _SHARD_HEADER.fullmatch(line):
            closes = header[4] in runs  # its module count is masked only beside its own closed run
            keys[at] = (("count" if closes else "shard", f"{header[1]}{'<modules>' if closes else header[2]}{header[3]}<token>"),)
        elif failed := _SHARD_FAILED_LINE.fullmatch(line):
            tests = runs.get(failed[2])
            if tests is None:  # no closed run of its token: the line, its token masked
                keys[at] = (("shard", f"{failed[1]}, run <token>"),)
            else:  # each failing test of its run, or that it named none
                keys[at] = tuple(("shard", f"{failed[1]}: {test}") for test in tests) or (
                    ("shard", f"{failed[1]}: no failing test"),
                )
        elif marker := _RUN_BEGINS.fullmatch(line) or _RUN_ENDS.fullmatch(line) or _RUN_FAILING.fullmatch(line):
            keys[at] = (("run", line.replace(marker[1], "<token>", 1)),)
    return _Runs(rest, frozenset(breaks), keys, failing, closed)


def _silent_sides(mine: list[str], theirs: list[str], base_ref: str) -> str:
    """THE BASE ALONE's evidence rule (#1382): which build printed no nonblank line -- the merge's,
    ``base_ref``'s alone, or both -- or "" when each printed one."""
    quiet = [
        who for who, lines in (("the merge's build", mine), (f"{base_ref}'s build alone", theirs))
        if not any(line.strip() for line in lines)
    ]
    return " and ".join(quiet)


def _failure_evidence(lines: list[str], runs: _Runs | None = None) -> Counter[tuple[str, str]]:
    """Failing checks and literal lines are counted so each has a matching witness on the base.
    With ``runs`` (``lines`` its rest), a line right after a closed unittest run is no FAIL's
    detail line, and a line it keys compares by that key."""
    breaks = runs.breaks if runs else frozenset[int]()
    evidence: Counter[tuple[str, str]] = Counter()
    member = ""
    header = ""
    after_fail = False
    for at, line in enumerate(lines):
        if after_fail and at not in breaks and _CHECK_DETAIL.fullmatch(line):
            after_fail = False
            continue
        after_fail = _FAILED_CHECK.fullmatch(line) is not None
        if after_fail:
            evidence[header, line] += 1
        elif slot := _SLOT_REUSE.fullmatch(line):
            evidence["slot", f"{slot[1]}<index>{slot[2]}"] += 1
        elif not (_PASSED_CHECK.fullmatch(line) or _FLEET_RECORDS.fullmatch(line)):
            if start := _MEMBER_START.fullmatch(line):
                member = start[1]
                header = line
            elif (end := _MEMBER_END.fullmatch(line)) and end[1] == member:
                member = header = ""
            evidence.update(runs.key(at, line) if runs else (_literal(line),))
    return evidence


def _against_base(
    subject: _Subject, config: BuildConfig, runner: str | None, ceiling: Ceiling | None, scratch: str,
    tree: str, objects: str, quiet: list[str], base_ref: str, tip: str, gated: str, merged: _Ran, override: str,
    *, refresh: bool = False,
) -> str:
    """THE BASE ALONE (module docstring): after the merge's build FAILED, the same command on the
    base tip's tree with the merge's parents, and the verdict: a refusal, or -- under ``override``,
    for a failure the base shares -- what the override goes over."""
    stop, label = subject.stop, subject.label
    head8, tip8, rc = gated[:8], tip[:8], merged.status
    plain = (
        f"{subject.refuse}: {head8} merged with {base_ref} at {tip8} does not build",
        f"({config.command}: exit {rc}, output above),",
    )
    # The merge's tree moves aside (a rename, whatever its files' modes; the scratch's removal
    # takes it), so the base's is built at the same absolute path and a path the command prints
    # reads the same in both logs.
    try:
        os.rename(tree, os.path.join(scratch, "merged"))
        err = _new_repo(scratch, tree, objects)
    except OSError as exc:
        err = f"the merge's tree could not be moved aside ({_wrong(exc, scratch)})"
    sha = ""
    if not err:
        sha, err = _commit_out(
            quiet, tree, f"{tip}^{{tree}}", tip, gated, f"ship-pr merge build: {base_ref} alone, for {label}",
            f"the commit of {base_ref} alone",
        )
    if err:
        cli.say(f"merge build {label}: {base_ref} alone could not be built to compare: {err}")
        if override:
            fail(3, f"{stop}: its merge build FAILED (above), and {base_ref} alone could not be built to tell",
                 f"whether the base shares that failure ({err}); --override goes over only one it shares. Retry.")
        fail(1, *plain, f"and {base_ref} alone could not be built to compare ({err}). Merge {base_ref} in, fix the",
             "clash, push, and merge again.")
    base = _run(
        subject, config, runner, ceiling, tree, scratch, "base", base_ref, tip, gated,
        f"does the base share the failure? building {base_ref} at {tip8} alone ({sha[:8]}: its tree, the merge's two parents)",
        refresh=refresh,
    )
    if not base.status:
        if override:
            _no_verdict(subject, config, base, f"its merge build FAILED (above), and the build of {base_ref} alone, which tells whether the base shares that failure,")
        for line in (base.done.stdout + base.done.stderr).splitlines():
            cli.say(f"  | {line}")
        fail(1, *plain, f"and the build of {base_ref} alone gave no verdict to compare. Merge {base_ref} in, fix the",
             "clash, push, and merge again.", *_slot_advice(base))
    if base.status == "0":
        cli.say(f"merge build {label}: {base_ref} alone PASSED in {base.took}s: the failure is the merge's own")
        fail(1, *plain, f"though each side is green on its own. Merge {base_ref} in, fix the clash, push, and merge again.")
    mine, theirs = _log_lines(merged.log), _log_lines(base.log)
    evidence = "every line of the merge's output in its own"
    masked: set[str] = set()
    extra_count = 0
    extra: Iterable[tuple[str, str]] = ()
    if base.status != rc:
        differs = f"{base_ref} alone exits {base.status}, the merge {rc}"
    elif mine is None or theirs is None:
        differs = f"a log is over {COMPARED_BYTES} bytes or could not be read, so the two were not compared"
    elif silent := _silent_sides(mine, theirs, base_ref):
        cli.say(
            f"merge build {label}: {base_ref} alone FAILED (exit {base.status}) after {base.took}s, not comparable:"
            f" {silent} printed no nonblank line, so no failure evidence was compared"
        )
        fail(
            1, *plain,
            f"and {silent} printed no nonblank line, so whether {base_ref} shares the failure",
            "cannot be told: a failure gone over must be named. Make the command say what failed, push,",
            "and merge again" + ("; --override goes over only a failure both builds show." if override else "."),
        )
    else:
        # Python runner reports (module docstring): a closed unittest run is its failing-test lines.
        ours, base_runs = _runner_scopes(mine), _runner_scopes(theirs)
        mine, failing, runs = ours.rest, ours.failing, ours.closed
        if ours.stray:
            cli.say(
                f"merge build {label}: {base_ref} alone FAILED (exit {base.status}) after {base.took}s, not comparable:"
                f" the merge's log holds {len(ours.stray)} unittest run marker(s) outside a closed run of"
                " run-python-tests.py --all (Python runner reports), so a run's outcome was not read"
            )
            for at in ours.stray[:NAMED_LINES]:
                cli.say(f"  + {ours.key(at, mine[at])[0][1][:LINE_CHARS]}")
            fail(
                1, *plain,
                "and it holds a unittest run that no run-python-tests.py --all shard reported whole (a direct",
                "--shard or --modules run, or one that died), so whether its failure is the base's cannot be told.",
                "Build through run-python-tests.py --all, push, and merge again"
                + ("; --override goes over only a failure both builds show." if override else "."),
            )
        if any(_FAILED_CHECK.fullmatch(line) for line in mine):
            missing = (
                _failure_evidence(mine, ours) + failing - (_failure_evidence(base_runs.rest, base_runs) + base_runs.failing)
            )
            evidence = "every failing check and remaining comparison line of the merge's output in its own"
            differs = "line(s) of the merge's failure evidence are"
        else:
            missing = ours.literal() + failing - (base_runs.literal() + base_runs.failing)
            differs = "line(s) of the merge's output are"
        masked.update(scope for scope, _ in ours.literal())
        extra_count = missing.total()
        extra = missing.elements()
        differs = f"{extra_count} {differs} not in {base_ref}'s" if extra_count else ""
        if runs:
            evidence += f", {runs} unittest run(s) read as their failing tests (Python runner reports)"
    if differs:
        cli.say(f"merge build {label}: {base_ref} alone FAILED (exit {base.status}) after {base.took}s, not the same way: {differs}")
        for scope, line in islice(extra, NAMED_LINES):
            name = f" [{scope[:LINE_CHARS]}]" if scope.startswith("HARNESS ") else ""
            cli.say(f"  + {(line[:LINE_CHARS] + name)[:LINE_CHARS]}")
        if extra_count > NAMED_LINES:
            cli.say(f"  + ... ({extra_count - NAMED_LINES} more)")
        fail(
            1, *plain,
            f"and its failure is not only {base_ref}'s ({differs}). Merge {base_ref} in, fix what is the merge's,",
            "push, and merge again" + ("; --override goes over only a failure the base alone shares." if override else "."),
        )
    if "timing" in masked:
        evidence += ", wall-clock timings masked (Timings)"
    if "count" in masked:
        evidence += ", shard module counts masked (Python runner reports)"
    cli.say(
        f"merge build {label}: {base_ref} alone FAILED the same way (exit {rc}, {evidence}) after {base.took}s:"
        " the failure is the base's"
    )
    shared = f"a merge-build failure {base_ref} at {tip8} alone shares ({config.command}: exit {rc})"
    if override:
        return shared
    if subject.prior_override_base is not None:
        fail(
            1, *plain,
            f"and {shlex.quote(base_ref)} at {tip} alone fails the same way.",
            f"The supplied --override covers only the initial build on base {subject.prior_override_base}.",
            f"To merge over this red, re-run merge with an --override reason for {tip} naming the red and its owner.",
        )
    fail(
        1, *plain,
        f"and {base_ref} at {tip8} alone fails the same way: the failure is the base's, not the merge's. Only",
        "where that red is established (ship-pr's *The override*) re-run merge with --override '<the red, the",
        "base sha, its owner>', which goes over exactly a failure the base shares; otherwise this merge waits",
        "for the base's fix.",
    )


def fetch_objects(quiet: list[str], root: str, remote: str, *wanted: str) -> proc.Completed:
    """Fetch ``wanted`` into the clone as objects only: no destination, --refmap= (so no
    remote-tracking ref of the caller's moves opportunistically), no FETCH_HEAD, and no
    recursion, which moves a submodule's refs. So nothing in the clone names what was fetched."""
    return _git(
        [*quiet, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", "--refmap=",
         remote, *wanted],
        root,
        timeout=FETCH_TIMEOUT,
    )


def local_sides(
    root: str, merge_base: str, side: str, options: Sequence[str] = (),
) -> tuple[list[str], dict[str, list[str]]] | None:
    """The paths ``side`` changed since ``merge_base`` (old names of renames included) and its
    renames, each name mapped to the other; None when git could not say. ``options`` go before git's verb."""
    # Nothing of the checkout's own may change the answer: a replacement ref, which the build's repository
    # does not see, a setting that hides a moved submodule, or a rename limit (-l0: none), past which git
    # leaves pairs out and still succeeds.
    done = run_git([*AS_WRITTEN, *options, "diff", "-z", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                    "--name-status", "-M", "-l0", merge_base, side, "--"], root)
    if done.rc != 0:
        return None
    fields = done.stdout.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    paths: set[str] = set()
    renamed: dict[str, list[str]] = {}
    i = 0
    while i < len(fields):
        status = fields[i]
        if status[:1] in ("R", "C"):
            if i + 2 >= len(fields):
                return None
            old, new = fields[i + 1], fields[i + 2]
            paths.update((old, new))
            if status[:1] == "R":
                renamed.setdefault(new, []).append(old)
                renamed.setdefault(old, []).append(new)
            i += 3
        elif status and i + 1 < len(fields):
            paths.add(fields[i + 1])
            i += 2
        else:
            return None
    return sorted(paths), renamed


def local_drift(root: str, base: str, head: str, merge_base: str, base_ref: str) -> Drift:
    """``read_local_drift``, or exit 3."""
    drift = read_local_drift(root, base, head, merge_base, base_ref)
    if drift is None:
        fail(3, f"merge-build: git could not list the paths each side changed since {merge_base[:8]} in {root}.")
    return drift


def read_local_drift(
    root: str, base: str, head: str, merge_base: str, base_ref: str, options: Sequence[str] = (),
) -> Drift | None:
    """The drift read's ``Drift`` for ``base`` and ``head`` from git alone (mergedry.py's THE TWO SIDES); None when git
    could not say."""
    mine = local_sides(root, merge_base, head, options)
    theirs = local_sides(root, merge_base, base, options)
    if mine is None or theirs is None:
        return None
    renamed: dict[str, list[str]] = {}
    for side in (mine[1], theirs[1]):
        for name, others in side.items():
            renamed.setdefault(name, []).extend(others)
    overlap = sorted(set(mine[0]) & set(theirs[0]))
    return Drift(0, base_ref, head, base, overlap, renamed, mine[0], theirs[0])


def read_local_sides(
    repo: str, pr: str, where: str, base_ref: str, base_sha: str, head_sha: str, merge_base: str,
) -> Drift | str:
    """drift.py's PAST GITHUB'S CAP in the clone ``where`` is in: git's diffs from GitHub's own merge base
    to the two commits, or why they were not read. Never a refusal: the caller's overlap is then UNKNOWN.

    Both commits must be there. Where one is not, ``merge`` fetches the PR's head and the base branch from
    the remote naming ``repo``, as objects only (``fetch_objects``: no ref of the clone moves). A shallow
    or partial clone is read as it is, though the build refuses it: nothing is fetched into it, and
    ``--no-lazy-fetch`` (git >= 2.45) makes an object it lacks a failed read."""
    if os.name == "nt":  # as the build: INTERRUPTS needs SIGHUP
        return "a checkout is read on POSIX hosts only"
    quiet = [*AS_WRITTEN, "-c", f"core.hooksPath={os.devnull}"]
    with _INTERRUPTS.installed("the read of both sides' files"):
        try:
            root, remote = clone_of(repo, where, os.devnull)
            if root is None or remote is None:
                return f"{shlex.quote(where)} is in no clone of {repo} to read them from (name one with -C <clone>)"
            at = shlex.quote(root)
            gap = _history_gap(quiet, root)
            if gap is not None and gap.kind == "unread":
                return f"git could not say whether the clone {at} is {gap.answer}"
            options = [] if gap is None else ["--no-lazy-fetch"]
            shas = (base_sha, head_sha, merge_base)
            if odd := [sha for sha in shas if not FULL_SHA.fullmatch(sha)]:
                return f"GitHub named {shlex.quote(odd[0])}, which is no full commit SHA"

            def absent() -> str:
                for sha in shas:
                    found = _git([*quiet, *options, "cat-file", "-e", f"{sha}^{{commit}}"], root)
                    if found.rc != 0:
                        return f"{sha[:8]} is not read in {at} ({_first_line(found)})"
                return ""

            missing = absent()
            if missing and gap is not None:
                return f"{missing}, and nothing is fetched into a {gap.kind} clone"
            if missing:
                fetched = fetch_objects(quiet, root, remote, f"refs/pull/{pr}/head", f"refs/heads/{base_ref}")
                if fetched.rc != 0:
                    return f"fetching the PR's head and {base_ref} from {remote} in {at} failed ({_first_line(fetched)})"
                if missing := absent():
                    return f"{missing} after fetching the PR's head and {base_ref} from {remote}"
            drift = read_local_drift(root, base_sha, head_sha, merge_base, base_ref, options)
            return drift or f"git could not diff them in {at}"
        except CloneUnread as unread:
            return unread.message
        except (OSError, ValueError) as exc:
            return f"git could not be run in {shlex.quote(where)} ({exc})"


def _fetch_gated(subject: _Subject, root: str, remote: str, quiet: list[str], gated: str, base_ref: str, why: str) -> None:
    """Merge's fetch of the PR's head and its base, objects only, and the remote's head read back:
    the gated head, or SUPERSEDED (5). A dry run makes none of it."""
    stop, pr = subject.stop, subject.pr
    # The two commits are named by the SHAs the gate and the drift read already hold.
    fetched = fetch_objects(quiet, root, remote, f"refs/pull/{pr}/head", f"refs/heads/{base_ref}")
    if fetched.rc != 0:
        fail(
            3,
            f"{stop}: {why}, and fetching its head and {base_ref} from {remote} in",
            f"{root} failed ({_first_line(fetched)}), so the merge commit was not built. Retry.",
        )
    # The remote's head now, not the object's presence: a clone that already holds the gated
    # commit would pass a presence check after a force-push replaced it.
    listed = _git([*quiet, "ls-remote", "--quiet", remote, f"refs/pull/{pr}/head"], root, timeout=FETCH_TIMEOUT)
    now = listed.stdout.split()[0] if listed.rc == 0 and listed.stdout.split() else ""
    if not _SHA.fullmatch(now):
        fail(
            3,
            f"{stop}: its head on {remote} could not be read back after the fetch",
            f"({_first_line(listed)}). Retry.",
        )
    if now != gated:
        fail(
            5,
            f"{stop}: its head on {remote} is {now[:8]}, not {gated[:8]}, the commit the",
            "build signal was read for: SUPERSEDED. Re-run merge to judge the new head.",
        )


def post_merge(repo: str, pr: str, head: str, landed: str, command: str, checkout: str | None) -> None:
    """AFTER THE LANDING (module docstring): ``command`` for the PR merged at ``head`` as the commit
    ``landed`` (``-`` or "" when GitHub named none), in the clone ``checkout`` names (None: the
    working directory's). Only a signal to merge raises out of it."""
    label = f"after the merge, {repo}#{pr}'s post-merge command"
    if os.name == "nt":  # before the handlers: Windows has no SIGHUP
        missed = "did not run: it needs a POSIX host"
    else:
        with _INTERRUPTS.installed(label, f"and {repo}#{pr} stays MERGED"):
            try:
                missed = _post_merge(repo, pr, head, landed, command, checkout, label)
            except (OSError, ValueError) as exc:
                missed = f"could not run ({exc})"
            except KeyboardInterrupt:
                # A bare one is a traceback that says nothing of the landing.
                raise _INTERRUPTS.exit(signal.SIGINT) from None
    if missed:
        at = landed if FULL_SHA.fullmatch(landed) else "its merge commit"
        warn(
            f"WARNING: {label} {missed}. The PR stays merged and this exit is the merge's; to run it by hand, in a",
            f"full checkout of {at}: {HEAD_SHA_VAR}={shlex.quote(head)} {PR_VAR}={pr.lstrip('0')} sh -c {shlex.quote(command)}",
        )
    else:
        cli.say(f"{label} finished")


def _post_merge(repo: str, pr: str, head: str, landed: str, command: str, checkout: str | None, label: str) -> str:
    """``post_merge``'s run: what stopped it, or ""."""
    if not FULL_SHA.fullmatch(landed):
        return "did not run: GitHub's answer named no merge commit"
    where = checkout or os.getcwd()
    scratch: str | None = None
    try:
        with _INTERRUPTS.held():
            scratch = _make_scratch(_scratch_parent())
        _INTERRUPTS.check()
        hooks = os.path.join(scratch, "no-hooks")
        os.mkdir(hooks)
        quiet = ["-c", f"core.hooksPath={hooks}"]
        try:
            root, remote = clone_of(repo, where, hooks)
        except CloneUnread as unread:
            return f"did not run: {unread.message}"
        if root is None or remote is None:
            return f"did not run: {shlex.quote(where)} is in no clone of {repo} (name one with -C <clone>)"
        gap = _history_gap(quiet, root)
        if gap is not None and gap.kind == "unread":
            return f"did not run: git could not say whether the clone {shlex.quote(root)} is {gap.answer}"
        if gap is not None:
            return f"did not run: the clone {shlex.quote(root)} is {gap.kind}, and it needs a full one"
        fetched = fetch_objects(quiet, root, remote, landed)
        if fetched.rc != 0:
            return f"did not run: fetching the merge commit {landed} from {remote} failed ({_first_line(fetched)})"
        _, objects = _object_store(quiet, root)
        if not objects:
            return f"did not run: the object store of {shlex.quote(root)} could not be found"
        tree = os.path.join(scratch, "tree")
        problem = _separate_checkout(quiet, tree, scratch, objects, landed)
        if problem:
            return f"did not run: {problem}"
        env = _clean_env()
        for name in (BASE_SHA_VAR, BASE_REF_VAR, REFRESH_VAR):
            env.pop(name, None)
        env |= {HEAD_SHA_VAR: head, PR_VAR: pr.lstrip("0")}
        cli.say(f"{label}, at {landed[:8]}, bound {POST_MERGE_TIMEOUT}s: {command}")
        done = _supervised(["sh", "-c", command], tree, POST_MERGE_TIMEOUT, env, forward=True, end_group=True)
        if done.timed_out:
            return f"did not finish within {POST_MERGE_TIMEOUT}s"
        return f"FAILED (exit {done.rc}), its output above" if done.rc != 0 else ""
    finally:
        # Inline and held from the first instruction, as _build_in_scratch's.
        was, _INTERRUPTS.holding = _INTERRUPTS.holding, True
        try:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)
        finally:
            _INTERRUPTS.holding = was
        _INTERRUPTS.check()


def dry_build(
    repo: str, head: str, base_ref: str, base: str, config: BuildConfig, why: str, checkout: str,
    candidates: Candidates | None = None, *, plan_only: bool = False, slot_wait: SlotOverride | None = None,
    steps: Steps = Steps(), unnamed: str = "", recheck_only: bool = False,
) -> None:
    """THE DRY RUN's build (mergedry.py): ``head`` merged into ``base`` in ``checkout`` as it is,
    ``candidates`` read again as merge's are (COMMENTS ONLY). The plan-only read ends before the
    slot probe. ``slot_wait``: THE SLOT WAIT's override. ``unnamed``: what the plan's
    report says of a base that names no branch (mergedry.py's THE BASE'S NAME). ``recheck_only``:
    ``config`` names ``recheck`` as its command (mergedry.py's RECHECK ONLY). Each kind of dry run
    keeps its own logs, so one leaves another's evidence for the same candidate intact."""
    _build(
        repo, "", head, base_ref, base, config, why, checkout=checkout, dry=True, candidates=candidates,
        plan_only=plan_only, slot_wait=slot_wait, steps=steps, unnamed=unnamed,
        dry_logs="plan-only" if plan_only else _RECHECK_LOGS if recheck_only else "dry-run",
    )


def run_git(args: list[str], cwd: str) -> proc.Completed:
    """A bounded, supervised git call, with git's repository-selection variables cleared."""
    return _git(args, cwd)


def first_line(done: proc.Completed) -> str:
    """``_first_line``, for the other modules' git calls."""
    return _first_line(done)

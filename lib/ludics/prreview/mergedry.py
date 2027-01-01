"""``pr-review.sh [--repo owner/name] merge-build [--plan-only | --recheck-only] --base <rev> --head <rev>
[--config <file>] [-C <dir>] [--slot-wait <seconds>]``: the merge build alone, as a dry run (ludics-lite#751; mergebuild.py's THE DRY RUN).

Why. A merge-build config is judged only by the default branch's copy (mergebuild.py's THE CONFIG
NOTE), so a PR that adds or changes one cannot show it working through ``merge``; #738's worker
proved its config refuses a known clash with a Python driver swapping ``read_config`` and a scratch
bare remote whose path ended in ``owner/name``. This verb is that negative control: merge the two
revisions as merge would (base first, head second), apply the independent triggers, and run
the selected guard and command in the same scratch build. It never merges, never reads or touches a PR, and fetches
nothing.

WHAT IT READS -- the boundary. A local checkout (``-C <dir>``, else the working directory): the two
revisions resolve there to commits (``rev-parse --verify <rev>^{commit}``), or the run is refused,
exit 2 (fetch them first). The config is ``--config <file>`` (the merge-build grammar, mergebuild.py)
or, without it, the copy on the default branch of the repository ``--repo``/``REPO`` names, read
exactly as merge reads it; with neither, exit 2. When a repository is named, the checkout must have
a remote naming it, as merge's clone must; with ``--config`` alone any checkout serves. It must be a
FULL clone (neither shallow nor partial), checked before any diff: rename detection in a partial
clone would fetch the blobs it lacks. The dry run resolves both revisions and reads their local
drift before it reads the config. A side that changed nothing is ``no build`` unless the
config's trigger is ``always``.

THE TWO SIDES stand in for merge's drift read: ``git diff --name-status -M`` from the two
revisions' merge base to the head (the PR's side) and to the base (the base's advance), each with
the old names of renames, and every rename mapped both ways, as drift.py maps GitHub's compare.
What differs from merge: git's own rename detection (default similarity) pairs files, where merge
takes GitHub's pairing, which may differ on a near-threshold rename; and nothing here is UNKNOWN --
a diff that fails is exit 3, never an empty side.

THE BASE'S NAME (ludics#1953). Merge hands the commands GitHub's bare ``base.ref`` in
``SHIP_PR_MERGE_BASE_REF``, and the scratch checkout has no remote by which a command could tell
``origin/main`` from a branch of that name. So a ``--base`` that git resolves here to a
remote-tracking ref (``rev-parse --symbolic-full-name``: ``origin/main``, ``origin/HEAD``,
``@{u}``) goes to the build as the branch it tracks, ``main``, when its remote is one naming the
repository, or any remote when no repository is named. The branch is read off git's default layout
``refs/remotes/<remote>/<branch>``; a fetch refspec that stores refs otherwise is not read. Every
other ``--base`` goes as given: a local branch, one named ``origin/main`` included, a tag, a SHA, an
expression such as ``origin/main~1``, another repository's remote (``fork/main``), and a ref two remotes' names fit
(``team/a/main`` beside remotes ``team`` and ``team/a``), since the ref does not say which one
fetched it. A plan that looks something up by branch finds nothing under a name that is no
branch's, and its answer reads as if there were nothing to find (ludics#1958). So where git does
not resolve the ``--base`` as typed to one branch, local or remote-tracking (a SHA, a tag, an
expression, ``HEAD``), the plan's report line ends by saying so. The verdict and the exit stand: a
plan need not read the name. A ``no plan`` or ``no build`` line says nothing
of it, since no plan ran.

AN AMBIGUOUS NAME. Beside a local branch or tag named ``origin/main``, git reads that name as the
local ref and only warns, so a ``--base origin/main`` could judge a pair nobody meant and answer
``no plan``, exit 0. A ``--base`` or ``--head`` whose name matches more than one ref is therefore
refused, exit 2, naming each (``matching_refs``: git's own lookup rules, gitrevisions(7)); spelled
whole, ``refs/remotes/origin/main``, it is one ref. The name judged is the revision up to its first
``~``, ``^`` or ``:``, ``@`` alone being ``HEAD``. A lookup git does not answer could be the second
match, so it is exit 3. Not judged, and read as git reads it: a name followed by ``@{...}``, which
git looks up by other rules, and one ref whose name is also an abbreviated SHA (git takes the ref).

AN UNANSWERED READ (ludics#2050). git's own "no" is status 1: no such ref, no such commit, no merge
base, no partial-clone setting, no remote, no full name for the ``--base``. Each of those reads, and the
shallow one, ends the run with exit 3 on any other failure, a timeout included, since it says nothing of the checkout or the revisions. Two
things are judged by the status alone: ``HEAD@{99}`` past the reflog's end is exit 3, git dying of it
(128) as of a fault, and a commit whose object is corrupt is exit 2, git answering 1.

Exit: what merge's build step would make of the pair. 0 the merge would proceed (PASSED, or a ``no
build`` line saying why); 1 refused (the build failed, or the two do not merge cleanly); 2 usage,
the config, the checkout or a revision; 3 could not run; 4 the build's timeout passed.

PLAN ONLY uses the same candidate, config, trigger and plan as the dry run. It checks the
candidate out only for the plan and stops before the slot probe. Its verdict allowlist and closed
no-verdict list are mergebuild.py's THE PLAN. When a repo is named, logs use a separate
``plan-only`` directory. Exit 0 for admitted, nothing owed or no applicable plan, 1 for unadmitted
or a conflict, 2 for usage or prerequisites, and 3 when the read could not reach a verdict. An
admitted plan leaves admission to the merge build.

RECHECK ONLY (ludics#1963). Two branches can merge without a textual conflict and still not compile,
and a merge finds that out only after the long runs the head owes have been spent.
``--recheck-only`` builds the same candidate with the config's ``recheck`` command in place of
``command``: in a slot, bounded by ``timeout``, and with the base alone built after a failure, as
any dry run's. It always builds: the trigger and the ``comments`` lines choose when a merge is worth
the full command, and ``same-input`` leaves out the very clash of a deleted function and its new
caller in another file. It never runs the plan, which would refuse the owed run this read comes
before. Its logs go to a ``recheck-only`` directory. A config without a ``recheck``
line answers ``no recheck``, exit 0 when no guard is due (below), and a repository without a config
``no build``, exit 0. A pass
says that ``recheck`` passed, and leaves admission to the merge build: its ``SHIP_PR_MERGE_REFRESH``
is ``0``, and no receipt of it stands for a merge. To try two PRs together, give one's head as
``--base``.

Its guard (ludics#2030). Merge runs the config's ``guard`` only after a confirm has cleared the head,
so two prompt changes that each fit a word ceiling and exceed it together cost a second head and a
second confirm. ``--recheck-only`` therefore runs the guard first, as merge does and with its
verdicts, whenever merge's own trigger makes it due (mergebuild.py's THE GUARD): both sides changed
a ``guard-input``. It needs no ``recheck`` line, and with none it takes no slot: the run says ``no
recheck``, then the guard's verdict is the exit. A guard that is not due is not run, since the head's
own CI judged that side. It reads the base as it is now: a base that moves later is merge's to judge.

THE EVIDENCE OWED (ludics#2413). Merge refuses a head without a result for each run the config's list
owes (mergebuild.py's THE EVIDENCE LIST), and it does so after the review, so a run learned of there
costs a confirm round too. Every run of this command that has read a config therefore names, before
its own verdict, each listed run that the head's side of THE TWO SIDES owes, under both names of the
head's own renames and none of the base's, with what the list says to run and the line that posts its
result. Where the list owes nothing, one line says so; without a list, or a config, there is none. The
lines change no verdict and no exit. Not read, and the output says so: the PR's comments, so neither a
result already posted nor evidence they declare (evidence.py) is known here.

It may run while the worker's own measurement is assigned on this box, until that measurement's hold opens
(ludics#875; fleetworker/slot.py's THE CHECK BEFORE THE HOLD). The full dry run is refused there, as merge is.

Its last line, and that of ``--plan-only`` (ludics#2275, #2402), states the check for a PR: the head, the base, the exit status and the run
directory, or that there is none (runevidence.py's THE CLOSING LINE). It follows every other line, a
refusal's on stderr included, once both revisions are resolved; an argument, a clone or a revision
refused before that gets none, and neither does a run a signal ends.

``--slot-wait <seconds>``, else ``SHIP_PR_MERGE_SLOT_WAIT``, sets the build's free-slot wait as on
merge (mergebuild.py's THE SLOT WAIT); a dry run has no ``--wait``, so its default is ``SLOT_WAIT``.
"""

import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import replace
from typing import NoReturn

from ludics import cli, proc
from ludics.prreview.core import PROG, GhSession, die, fail, shell_quote
from ludics.prreview.drift import Drift
from ludics.prreview.evidence import result_line
from ludics.prreview.gate import load_gate_config
from ludics.prreview.knobs import SLOT_WAIT_MAX, merge_slot_wait, positive_seconds
from ludics.prreview.mergebuild import (
    AS_WRITTEN,
    CONFIG_FILE,
    AboveGrammar,
    BuildConfig,
    Steps,
    clone_of,
    comment_candidates,
    dry_build,
    first_line,
    floor_refusal,
    owed_evidence,
    parse_config,
    read_config,
    remotes_of,
    run_git,
    select_steps,
    slot_override,
)
from ludics.prreview.runevidence import MergedTree, own_directory

USAGE = "usage: merge-build [--plan-only | --recheck-only] --base <rev> --head <rev> [--config <file>] [-C <dir>] [--slot-wait <seconds>]"


def unanswered(asked: str, root: str, done: proc.Completed) -> NoReturn:
    """Exit 3: ``done`` is no answer to what git was ``asked`` (AN UNANSWERED READ)."""
    fail(3, f"merge-build: git could not {asked} in {shlex.quote(root)} ({first_line(done)}).")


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
    """The drift read's ``Drift`` for ``base`` and ``head`` from git alone (THE TWO SIDES); None when git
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


def target_name(root: str, repo: str, base_arg: str) -> tuple[str, bool]:
    """What the build calls the base ``base_arg``, a revision of ``root``, and whether that names one
    branch (THE BASE'S NAME)."""
    done = run_git(["rev-parse", "--verify", "--quiet", "--symbolic-full-name", "--end-of-options", base_arg], root)
    if done.rc not in (0, 1):  # an unread name would reach the plan as typed, `origin/main` for `main`
        unanswered(f"read the full name of --base {shlex.quote(base_arg)}", root, done)
    ref = done.stdout.removesuffix("\n")  # not strip(): a ref name may end in Unicode whitespace
    owners: dict[str, bool] = {}  # each remote the ref may be of, and whether it names the repository
    for name, matches in remotes_of(root, repo):
        if ref.startswith(f"refs/remotes/{name}/"):
            owners[name] = owners.get(name, not repo) or matches
    if len(owners) == 1:
        (owner, ours), = owners.items()
        if ours:
            return ref.removeprefix(f"refs/remotes/{owner}/"), True
    # `HEAD` resolves to a branch it does not name, so the ref has to be one the typed name spells.
    spelled = (base_arg, f"refs/{base_arg}", f"refs/heads/{base_arg}", f"refs/remotes/{base_arg}")
    return base_arg, ref.startswith(("refs/heads/", "refs/remotes/")) and ref in spelled


# gitrevisions(7)'s lookup order for a ref's short name: git reads the first that exists.
REF_RULES = ("{}", "refs/{}", "refs/tags/{}", "refs/heads/{}", "refs/remotes/{}", "refs/remotes/{}/HEAD")


def matching_refs(root: str, rev: str) -> tuple[str, list[str]]:
    """The ref name ``rev`` opens with and every ref of ``root`` it matches, the one git reads first;
    no ref for a revision that is not judged (AN AMBIGUOUS NAME)."""
    mark = re.search(r"@\{|[~^:]", rev)  # no ref name holds one of these
    name = rev[: mark.start()] if mark else rev
    if not name or (mark and mark[0] == "@{"):
        return name, []
    if name == "@":  # git's shorthand, expanded before any lookup, so refs/heads/@ is not it
        name = "HEAD"
    found: list[str] = []
    for rule in REF_RULES:
        ref = rule.format(name)
        done = run_git(["show-ref", "--verify", "--quiet", "--", ref], root)
        if done.rc == 0:
            found.append(ref)
        elif done.rc != 1:  # 1 is git's "no such ref"; an unread one could be the second match
            unanswered(f"look up {shlex.quote(ref)}", root, done)
    return name, found


def evidence_lines(paths: list[str], config: BuildConfig, head: str) -> list[str]:
    """THE EVIDENCE OWED by a PR at ``head`` that changes ``paths``, as the run says it."""
    if not config.evidence:
        return []
    unread = "the PR's comments are not read here, so neither is a result posted there or evidence they declare"
    owed = owed_evidence([tuple(paths)], config.evidence)
    if not owed:
        return [f"no evidence owed — the head changed no path of the config's evidence list; {unread}"]
    return [
        *(f"evidence owed: `{name}` (the project's list: {shlex.quote(what)}), posted as `{result_line(name, head)}`"
          for name, what in owed.items()),
        f"evidence owed: {len(owed)} run(s), without which merge refuses this head; {unread}",
    ]


def _take(rest: list[str], flag: str) -> tuple[str, list[str]]:
    if len(rest) < 2 or not rest[1]:
        die(f"merge-build: {flag} needs a value; {USAGE}")
    return rest[1], rest[2:]


def run(session: GhSession, args: list[str]) -> int:
    """``_run``, and after a ``--recheck-only`` or ``--plan-only`` that resolved its revisions, its last line."""
    checked: list[tuple[str, str, str, str]] = []

    def close(rc: int) -> None:
        for mode, head, base, named in checked:
            cli.say(MergedTree(head, base, shell_quote(named), rc, own_directory(os.environ), mode).line())

    try:
        rc = _run(session, args, checked)
    except cli.Exit as end:
        if checked and end.message:
            cli.diagnose(end.message + "\n" if end.raw else f"{PROG}: {end.message}\n")
            end = cli.Exit(end.rc)
        close(end.rc)
        raise end
    close(rc)
    return rc


def _run(session: GhSession, args: list[str], checked: list[tuple[str, str, str, str]]) -> int:
    """The dry run; ``checked`` takes a ``--recheck-only``'s or ``--plan-only``'s flag, head, base and ``--base`` as given."""
    base_arg = head_arg = config_file = checkout = None
    slot_wait: int | None = None
    plan_only = recheck_only = False
    rest = list(args)
    while rest:
        arg = rest[0]
        if arg == "--base":
            base_arg, rest = _take(rest, arg)
        elif arg == "--head":
            head_arg, rest = _take(rest, arg)
        elif arg == "--config":
            config_file, rest = _take(rest, arg)
        elif arg == "-C":
            if checkout is not None:
                die("merge-build: -C is given twice; give the clone once (ludics#1759)")
            checkout, rest = _take(rest, arg)
        elif arg == "--plan-only":
            plan_only = True
            rest = rest[1:]
        elif arg == "--recheck-only":
            recheck_only = True
            rest = rest[1:]
        elif arg == "--slot-wait":
            value, rest = _take(rest, arg)
            slot_wait = positive_seconds(value, "merge-build: --slot-wait", SLOT_WAIT_MAX)
        elif arg.startswith("--slot-wait="):
            slot_wait = positive_seconds(arg[len("--slot-wait=") :], "merge-build: --slot-wait", SLOT_WAIT_MAX)
            rest = rest[1:]
        elif arg.startswith(("--base=", "--head=", "--config=")):
            flag, _, value = arg.partition("=")
            if not value:
                die(f"merge-build: {flag} needs a value; {USAGE}")
            if flag == "--base":
                base_arg = value
            elif flag == "--head":
                head_arg = value
            else:
                config_file = value
            rest = rest[1:]
        else:
            die(f"merge-build: unknown argument '{arg}'; {USAGE}")
    if base_arg is None or head_arg is None:
        die(f"merge-build: --base and --head are both required; {USAGE}")
    if plan_only and recheck_only:
        die(f"merge-build: --plan-only and --recheck-only are two separate runs; {USAGE}")
    override = slot_override(slot_wait, merge_slot_wait(os.environ))
    repo = session.config.repo
    if config_file is None and not repo:
        die(
            "merge-build: no config to judge the pair by. Pass --config <file>, or name the repository",
            f"(--repo owner/name or REPO=) whose default branch's {CONFIG_FILE} merge would read.",
            "--repo goes before the verb: pr-review.sh --repo owner/name merge-build ...",
        )
    where = checkout if checkout is not None else os.getcwd()
    root, remote = clone_of(repo, where)
    if root is None:
        die(f"merge-build: {where} is not a directory inside a git checkout; run it in one, or pass -C <dir>.")
    if repo and remote is None:
        die(
            f"merge-build: the checkout {root} has no remote naming {repo}, so it is not the clone merge would",
            "build in. Run it in a clone of that repository (or pass --config and no repository).",
        )
    # A full clone first, as the build needs one: before any diff, since rename detection in a
    # partial clone would fetch the blobs it lacks -- a network call this run never makes.
    shallow = run_git(["rev-parse", "--is-shallow-repository"], root)
    partial = run_git(["config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$"], root)
    if shallow.rc != 0:
        unanswered("say whether the clone is shallow", root, shallow)
    if partial.rc not in (0, 1):
        unanswered("say whether the clone is partial", root, partial)
    if shallow.stdout.strip() != "false" or partial.stdout.strip():
        die(
            f"merge-build: {root} is a shallow or partial clone (or its depth could not be read), and the",
            "merge build needs a full one, holding the merge base and every object. Run it in a full clone.",
        )
    shas: list[str] = []
    for flag, rev in (("--base", base_arg), ("--head", head_arg)):
        name, refs = matching_refs(root, rev)
        if len(refs) > 1:
            die(
                f"merge-build: {flag} {shlex.quote(rev)} is ambiguous in {shlex.quote(root)}: {shlex.quote(name)} matches",
                f"{' and '.join(map(shlex.quote, refs))}. Spell the one you mean whole.",
            )
        done = run_git([*AS_WRITTEN, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"], root)
        if done.rc == 1:
            die(f"merge-build: {flag} {rev} is not a commit in {root}; fetch it first.")
        sha = done.stdout.strip()
        if done.rc != 0 or not sha:
            unanswered(f"resolve {flag} {shlex.quote(rev)}", root, done)
        shas.append(sha)
    base, head = shas
    if recheck_only or plan_only:
        checked.append(("--recheck-only" if recheck_only else "--plan-only", head, base, base_arg))
    found = run_git([*AS_WRITTEN, "merge-base", base, head], root)
    if found.rc == 1:
        die(f"merge-build: {base[:8]} and {head[:8]} have no merge base in {root}.")
    merge_base = found.stdout.strip()
    if found.rc != 0 or not merge_base:
        unanswered(f"find the merge base of {base[:8]} and {head[:8]}", root, found)
    base_ref, named = target_name(root, repo, base_arg)
    drift = local_drift(root, base, head, merge_base, base_ref)
    assert drift.pr_paths is not None and drift.base_paths is not None
    label = f"{head[:8]} into {base_arg} (dry run)"
    cli.say(
        f"merge build {label}: base {base_arg} = {base}, head {head_arg} = {head}, merge base {merge_base[:8]};"
        f" the head changed {len(drift.pr_paths)} path(s), the base {len(drift.base_paths)}, both {len(drift.overlap or [])}"
    )
    activity = "plan" if plan_only else "build"
    config: BuildConfig | None
    if config_file is not None:
        try:
            with open(config_file, encoding="utf-8", errors="surrogateescape") as handle:
                text = handle.read()
        except OSError as exc:
            die(f"merge-build: --config {config_file} could not be read ({exc.strerror}).")
        parsed = parse_config(text, config_file)
        if isinstance(parsed, AboveGrammar):
            die(f"merge-build: {floor_refusal(parsed, config_file)}")
        config = parsed
        if config is None:
            die(f"merge-build: {config_file} is not a merge-build config (above).")
        source = config_file
    else:
        config = read_config(session, repo, load_gate_config(os.environ).limits.contents_dir_cap, stop="merge-build")
        if config is None:
            cli.say(f"merge build {label}: no {activity} — {repo}'s default branch has no {CONFIG_FILE}")
            return 0
        source = f"{repo}'s default branch's {CONFIG_FILE}"
    for line in evidence_lines(drift.pr_paths, config, head):
        cli.say(f"merge build {label}: {line}")
    if plan_only and config.plan is None:
        cli.say(f"merge build {label}: no plan — no plan line in the merge-build config ({source})")
        return 0
    if recheck_only:
        due, _ = select_steps(drift, config)
        if config.recheck is None:
            left = "; its guard is due" if due.guard else ""
            cli.say(f"merge build {label}: no recheck — no recheck line in the merge-build config ({source}){left}")
            if not due.guard:
                return 0
        config = replace(config, command=config.recheck or config.command, plan=None, comments=())
        steps = Steps(config.recheck is not None, due.guard)
        why = "its recheck in place of its command, whatever the trigger, so the merge build still decides"
    else:
        steps, why = select_steps(drift, config, plan_only=plan_only)
    if not (steps.command or steps.guard):
        cli.say(f"merge build {label}: no {activity} — {why} ({source})")
        return 0
    if os.name == "nt":
        fail(2, f"merge-build: the merge {activity} runs on POSIX hosts only (the fleet's macOS and Linux boxes).")
    dry_build(
        repo, head, base_ref, base, config, f"{why} ({source})", root, comment_candidates(drift, config),
        plan_only=plan_only, slot_wait=override, steps=steps, recheck_only=recheck_only,
        unnamed="" if named else (
            f"no branch was named to the plan: --base {shlex.quote(base_arg)} is not one branch's name;"
            " pass the fetched refs/remotes/<remote>/<branch>"
        ),
    )
    return 0

"""THE GRACES (ludics#827): how long each layer that stops a run waits between the SIGTERM it sends
inward and the SIGKILL it escalates to, stated in this one place.

A stopped run is ended from the outside in, and every layer used to escalate on its own 10 s clock:
``bg-run.sh stop``, the ``execution slot`` or ``execution hold`` wrapper around a batch, and inside a
leg the outer wrapper and the nested per-run slot. At the tie the outer KILL won, so the innermost
layer -- the project's runner, whose own supervisor reaps what it started (OCANNL's
``tools/test-run.sh`` reaps its dune group, which holds the worktree's run lock) -- never got to
finish its reap, and the after-the-fact sweeps (``bg-run.sh stop``'s tree, the far stop's THE
ESCAPED) caught what it left. Here each layer's grace is strictly longer than the one inside it:

    grace(rung) = runner + MARGIN * rung

THE INPUT. ``runner`` is the whole seconds the innermost command needs from the SIGTERM its wrapper
sends its group to its exit, its own reap included. It is the project's fact; this repository does not
know any runner's. It is the first of these that is given:

  1. ``FLEET_RUNNER_GRACE``, not empty (source ``given``). Anything but a whole number is refused, before the
     layer reading it has started anything (``runner``);
  2. the project's ``stop-grace <s>`` line (source ``line``; THE PROJECT'S LINE);
  3. ``DEFAULT_RUNNER``, the grace every layer had before (source ``default``).

The variable wins over the line because it is the operator's word for one run, where the line is the
project's for all of them. An export left standing (in ``~/.config/fleet/env.sh``, say) therefore hides the
line: a project that states one drops the export.

THE PROJECT'S LINE (ludics#935). ``stop-grace <s>`` in ``.github/fleet-leg``, 1 to 4 decimal digits, by the
one grammar of that file (``leg.PIN``). NO PROJECT WRITES IT BEFORE EVERY BOX IS REFRESHED to grammar 8
(``fleet-worker.sh refresh <box>`` prints ``grammar=<n>``): an older checkout refuses the whole file, and with
it each of the project's legs. The line is read as COMMITTED, at HEAD of the checkout the settling layer
is started in (``project``); an uncommitted edit does not count, as for the file's other lines. The content
is read once. A file that has the line is judged whole, also where the variable gives the figure, so a
malformed line of it, a floor above this checkout's grammar or a NUL byte refuses the run before anything
is taken. "No line" is a fact established, never a read that failed: outside a checkout there is none, nor
in one with no commit, with no such file, or with a file that has no such line (which is not judged here);
any other failure of git's is refused.

THE SETTLEMENT. The outermost layer settles the input, once (``settle``): ``bg-run.sh`` as it is called, a slot, a
hold or a leg not under one. It hands ``<source>:<figure>`` to all it starts in ``SETTLED``, and the figure in
``FLEET_RUNNER_GRACE`` too unless it is the default (``handed``), so a runner reads the same there under any
layer. A layer that finds ``SETTLED`` reads no project's file. Nothing else carries the figure.

``project`` is the only reader of the checkout: it resolves HEAD once and reads that commit, and ``bg-run.sh``,
which has no look of its own, runs this module (its header says what that needs, and what Git Bash does).

A run's settlement ends where a fleet worker's session begins. A tmux server gives its sessions the environment
it was started with, that of a run where a run started it, so ``farside.tm_worker``, for a launch and a resume
alike, drops ``SETTLED`` just before it runs the worker, and with it a ``FLEET_RUNNER_GRACE`` that is a project's
figure. One the operator gave stays.

Four limits are accepted:

- HEAD moving after the settlement changes nothing for that run.
- A wrapper started inside a run keeps that run's figure, even when its own directory is another checkout.
- A leg started outside a checkout of the project settles on the default, so against a commit whose line states
  another figure it is refused unless ``FLEET_RUNNER_GRACE`` is given. A line that states the default's is met.
- Anything else that outlives a run, such as a daemon, or a tmux server or session someone opens by hand, keeps
  the settlement it inherited, as it keeps any exported variable.

The third is THE LEG'S CHECK. The far side does not settle: it reads the tested commit's file, and where that
has a line whose figure is not the settled one, and the operator gave none, the leg is refused before anything
starts, naming both figures and both remedies: start it from a checkout at that commit, or give the
variable. A commit without the line is no conflict. ``tip-run`` is no leg: its slot starts on the box, in the
tested checkout, so it settles there, from the tested commit. Every far side drops what the run around its call
settled (``farside.HELPERS``), and is passed only a figure the operator gave (``operators``), so neither ``tip-run``'s
slot nor a worker launched from inside a run takes that run's figure; a leg hands its own on.

THE RUNGS, inside out:

  1 ``NESTED``     an ``execution slot`` (or a hold) nested in an enclosing slot or measurement hold,
                   run with ``--deadline``, so leading a group of its own (``slot.run_command``):
                   the leg's per-run slot around the runner;
  2 ``WRAPPER``    an ``execution slot`` or ``execution hold`` that is not nested: a batch's slot, a
                   leg's outer wrapper, a measurement's hold;
  3 ``FAR_SHELL``  the far stop's wait for the leg's far shell to end (``leg.py``, THE STOP: it ends
                   once its wrapper has ended its group and the shell has wound down);
  4 ``LEG``        the leg's wait for the far stop's report, before it dies of its signal;
  5 ``BG_RUN``     ``bg-run.sh stop``'s TERM-to-KILL, around any of these (``bg-run.sh`` spells this
                   rung in shell, from these constants; ``tests/test_fleetworker_graces.py`` runs it
                   and pins the two equal).

A layer gets its rung's grace whether or not the layer inside it runs: a top-level slot gets
``WRAPPER`` with no nested slot in it, and ``bg-run.sh stop`` gets ``BG_RUN`` around any command. A
grace is a bound, never a delay: each layer escalates only while its group still has a member, so
the longer outer graces cost time only when something ignores its TERM.

Each layer derives its grace from the settled input when it starts. ``bg-run.sh`` records its rung in the run's
``pid`` file, and ``stop`` uses that record, so a stop issued from another environment (a later tool call that
did not export the input) still gives the run the grace its layers were started with. An explicit
``BG_RUN_STOP_GRACE`` on the stop overrides it.

THE BOUNDARY. What is NOT a rung: the far stop's sweep of THE ESCAPED (its own TERM, then KILL after
10 s, on what left the ladder's groups after the far shell ended); ``bg-run.sh stop``'s settle after
its KILL (2 s for a process stuck in the kernel); ``group.py``'s guardian, which KILLs at once a
group whose wrapper was itself killed outright (a SIGKILL leaves no grace to give); and the runner's
own inner clocks (OCANNL's supervisor's reap and its reader), which the input sums. A nesting deeper
than these rungs -- a slot whose command is a runner that itself starts a nested ``execution slot
--deadline`` around a second runner -- gets the same two wrapper rungs, so the input must cover the
outer runner's reap of the inner. A different ``FLEET_RUNNER_GRACE`` exported inside a run is its caller's
to keep consistent.
"""

import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import NamedTuple

from ludics import proc

ENV = "FLEET_RUNNER_GRACE"
SETTLED = "FLEET_GRACE_SETTLED"  # <source>:<figure>, set by the settling layer, never by hand
DEFAULT_RUNNER = 10  # seconds: the one grace every layer had before ludics#827
MARGIN = 5  # seconds each layer's grace exceeds the one inside it

NESTED = 1
WRAPPER = 2
FAR_SHELL = 3
LEG = 4
BG_RUN = 5

FILE = ".github/fleet-leg"
HAS_LINE = re.compile(r"^[ \t]*stop-grace(?:\s|$)", re.MULTILINE)


class Settled(NamedTuple):
    """THE SETTLEMENT: the innermost command's grace, and which of THE INPUT's three it is."""

    source: str
    figure: int

    def __str__(self) -> str:
        return f"{self.source}:{self.figure}"


DEFAULT = Settled("default", DEFAULT_RUNNER)


def settle(env: Mapping[str, str]) -> Settled:
    """The input a layer around this one handed on in ``env``, else this layer's own settlement in the
    current directory. Raises ValueError, saying why, on an input or a file that is refused."""
    figure, own = runner(env), bool(env.get(ENV))
    if word := env.get(SETTLED):
        source, _, value = word.partition(":")
        if source not in ("given", "line", "default") or not (value.isascii() and value.isdigit()):
            raise ValueError(f"{SETTLED} is set by the layer that settles a run's stop grace, never by hand, got {word!r}")
        settled = Settled(source, int(value))
        # The variable beside it is that layer's own, unless something in the run exported another.
        return Settled("given", figure) if own and (source == "default" or settled.figure != figure) else settled
    line = project(env)  # judged also where the variable wins
    if own:
        return Settled("given", figure)
    return DEFAULT if line is None else Settled("line", line)


def handed(settled: Settled) -> dict[str, str]:
    """What the settling layer adds to the environment of all it starts."""
    return {SETTLED: str(settled)} | ({} if settled.source == "default" else {ENV: str(settled.figure)})


def operators(env: Mapping[str, str]) -> str:
    """``FLEET_RUNNER_GRACE`` where the operator gave it, empty where a settling layer put its project's there."""
    value = env.get(ENV, "")
    return "" if value and env.get(SETTLED) == f"line:{value}" else value


def project(env: Mapping[str, str]) -> int | None:
    """The figure of the current directory's project (THE PROJECT'S LINE), or None where there is none.
    Raises ValueError, saying why, on a file that is refused and on any failure to establish either."""
    from ludics.fleetworker import leg  # here, since leg reads this module as it loads
    from ludics.fleetworker.farside import clear_git_repo_vars

    here = dict(env)
    clear_git_repo_vars(here)

    def run(name: str, *args: str, stdin: bytes = b"") -> proc.Completed:
        return proc.run_tool(name, args, env=here, stdin=stdin, timeout=30)

    def why(what: str, done: proc.Completed) -> ValueError:
        return ValueError(f"{what}: {done.stderr.strip() or f'exit {done.rc}'}")

    head = run("git", "rev-parse", "--verify", "-q", "HEAD")
    if head.rc:
        if not in_checkout(here) or unborn(run):
            return None
        raise why(f"cannot read HEAD of the checkout at {os.getcwd()}, whose {FILE} may state a stop-grace", head)
    sha = head.stdout.strip()
    listed = run("git", "ls-tree", "--full-tree", sha, "--", FILE)
    if listed.rc:
        raise why(f"cannot list {FILE} at {sha}", listed)
    _mode, kind, blob = (listed.stdout.split() + ["", "", ""])[:3]
    if kind != "blob":
        return None
    content = run("git", "cat-file", "blob", blob)
    if content.rc:
        raise why(f"cannot read {FILE} at {sha}", content)
    if not HAS_LINE.search(content.stdout):
        return None
    if "\0" in content.stdout:
        raise ValueError(f"{FILE} at {sha} holds NUL bytes, which the fleet does not read")
    judged = run("bash", "-c", leg.PIN + 'text=$(cat) && pin_grammar "$text" && printf "%s" "$pin_grace"',
                 stdin=content.stdout.encode("utf-8", "surrogateescape"))
    if judged.rc:
        raise ValueError(f"{judged.stdout or judged.stderr.strip() or f'exit {judged.rc}'} ({FILE} at {sha})")
    if not judged.stdout.isdigit():
        raise ValueError(f"the stop-grace of {FILE} at {sha} was not read")
    return int(judged.stdout)


def in_checkout(env: Mapping[str, str]) -> bool:
    """Whether the current directory is in a checkout, broken or not: a ``.git`` where git looks for one (up to a
    ``GIT_CEILING_DIRECTORIES``, on this filesystem). A directory that cannot be looked in is refused."""
    ceilings = {os.path.realpath(d) for d in env.get("GIT_CEILING_DIRECTORIES", "").split(os.pathsep) if d}
    try:
        here = os.getcwd()
        device = os.stat(here).st_dev
        while True:
            try:
                os.lstat(os.path.join(here, ".git"))
                return True
            except FileNotFoundError:
                pass
            here, below = os.path.dirname(here), here
            if here == below or here in ceilings or os.stat(here).st_dev != device:
                return False
    except OSError as exc:
        raise ValueError(f"cannot tell whether this directory is in a checkout: {exc}") from exc


def unborn(run: Callable[..., proc.Completed]) -> bool:
    """Whether HEAD names a branch with no commit yet: git knows no such ref, says nothing of a broken one,
    and has no file for it that it could not read."""
    branch = run("git", "symbolic-ref", "-q", "HEAD")
    name = branch.stdout.strip()
    if branch.rc or not name:
        return False
    known, path = run("git", "for-each-ref", name), run("git", "rev-parse", "--git-path", name)
    if known.rc or known.stdout or known.stderr or path.rc:
        return False
    try:
        os.lstat(path.stdout.rstrip("\n"))
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def runner(env: Mapping[str, str]) -> int:
    """``FLEET_RUNNER_GRACE``: the innermost command's grace in whole seconds, ``DEFAULT_RUNNER`` when
    unset or empty. Raises ValueError, naming the variable and the value, on anything else."""
    value = env.get(ENV) or ""
    if not value:
        return DEFAULT_RUNNER
    if not (value.isascii() and value.isdigit()):
        raise ValueError(f"{ENV} must be a whole number of seconds (the innermost command's stop grace), got {value!r}")
    return int(value)


def seconds(rung: int, env: Mapping[str, str]) -> int:
    """The grace of the layer at ``rung`` (THE RUNGS), from the input in ``env``."""
    return runner(env) + MARGIN * rung


if __name__ == "__main__":  # bg-run.sh's reading of THE PROJECT'S LINE: the figure or nothing, or why it is refused (exit 1)
    try:
        read = project(os.environ)
    except ValueError as exc:
        sys.stdout.write(str(exc))
        sys.exit(1)
    sys.stdout.write("" if read is None else str(read))

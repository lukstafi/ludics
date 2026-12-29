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

  1. ``FLEET_RUNNER_GRACE``, not empty. Anything but a whole number is refused, before the layer reading it
     has started anything (``runner``);
  2. the project's ``stop-grace <s>`` line (THE PROJECT'S LINE);
  3. ``DEFAULT_RUNNER``, the grace every layer had before.

The variable wins over the line for two reasons. It is how a layer hands its figure to the layers inside
it, so a figure once handed on holds whatever checkout an inner layer stands in; and it is the
operator's word for one run, where the line is the project's for all of them. An export left standing
(in ``~/.config/fleet/env.sh``, say) therefore hides the line: a project that states one drops the export.

THE PROJECT'S LINE (ludics#935). ``stop-grace <s>`` in ``.github/fleet-leg``, 1 to 4 decimal digits, by the
one grammar of that file (``leg.PIN``). NO PROJECT WRITES IT BEFORE EVERY BOX IS REFRESHED to grammar 8
(``fleet-worker.sh refresh <box>`` prints ``grammar=<n>``): an older checkout refuses the whole file, and with
it each of the project's legs. The line is read as COMMITTED, at the commit the run is of: a leg's is the
one it tests, and any other layer's is HEAD of the checkout it is started in (``project``; an uncommitted
edit does not count, as for the file's other lines). A file that has the line is judged whole, so a
malformed line of it, a floor above this checkout's grammar or a NUL byte refuses the run before anything
is taken. A file without it is not judged here, and a directory with no checkout, commit or file has none.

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

WHERE EACH LAYER READS IT. Each layer settles the input when it starts, and derives its grace once:

- The slot and the hold, before they take anything. A figure from the line goes into their command's
  environment, so what is nested in them has the same one; a layer that starts inside a slot or a hold
  (``FLEET_SLOT_HELD``, ``FLEET_MEASUREMENT_HELD``) reads its environment alone.
- The leg checks the variable before it reaches the box. Its far side gets the leg's value, not the box's
  (``transport.FORWARDED``). With none given, the far shell settles the input from the tested commit before it
  starts anything, hands it to its wrappers, and reports it on a line under the leg's token; the leg's
  own two rungs (the far stop's bound is passed as its argument) are then derived from that figure.
- ``bg-run.sh`` records its rung in the run's ``pid`` file when the run starts, and ``stop`` uses that
  record, so a stop issued from another environment (a later tool call that did not export the input)
  still gives the run the grace its layers were started with. It reads HEAD where its command starts, so
  a slot or a hold that is its command reads the same line. The commit a leg tests is known only on the
  box, so a leg that is its command writes the rung of the figure reported to it as ``grace`` in the run
  directory, and ``stop`` takes that before the record. An explicit ``BG_RUN_STOP_GRACE`` on the stop
  overrides both.

THE BOUNDARY. What is NOT a rung: the far stop's sweep of THE ESCAPED (its own TERM, then KILL after
10 s, on what left the ladder's groups after the far shell ended); ``bg-run.sh stop``'s settle after
its KILL (2 s for a process stuck in the kernel); ``group.py``'s guardian, which KILLs at once a
group whose wrapper was itself killed outright (a SIGKILL leaves no grace to give); and the runner's
own inner clocks (OCANNL's supervisor's reap and its reader), which the input sums. A nesting deeper
than these rungs -- a slot whose command is a runner that itself starts a nested ``execution slot
--deadline`` around a second runner -- gets the same two wrapper rungs, so the input must cover the
outer runner's reap of the inner. A run started with one input and a nested layer started later
under another (a different ``FLEET_RUNNER_GRACE`` exported inside the run, or a command of ``bg-run.sh`` that
enters another project's checkout before it starts a slot there) is that layer's caller's to keep
consistent. A leg stopped before it has read its far side's report has the default's rungs: the report
goes out before the far side asks for its slot, so nothing of the project's runs yet but for that
line's own way back. ``bg-run.sh`` on Git Bash, where no slot and no leg runs, does not read the line.
"""

import os
import sys
from collections.abc import Mapping

from ludics import proc

ENV = "FLEET_RUNNER_GRACE"
DEFAULT_RUNNER = 10  # seconds: the one grace every layer had before ludics#827
MARGIN = 5  # seconds each layer's grace exceeds the one inside it

NESTED = 1
WRAPPER = 2
FAR_SHELL = 3
LEG = 4
BG_RUN = 5


# THE PROJECT'S LINE, after leg.PIN's functions: the figure at HEAD of the current directory's checkout, nothing
# where there is no such line, or why the file is refused (exit 1).
PROJECT = r"""sha=$(git rev-parse --verify -q 'HEAD^{commit}' 2>/dev/null) || exit 0
git cat-file blob "$sha:.github/fleet-leg" 2>/dev/null | grep -aEq '^[[:blank:]]*stop-grace([[:space:]]|$)' || exit 0
text=$(fleet_leg_read . "$sha") || { printf '%s' "$text"; exit 1; }
pin_grammar "$text" || { printf '%s' " (.github/fleet-leg at $sha)"; exit 1; }
printf '%s' "$pin_grace"
"""


def project(env: Mapping[str, str]) -> str:
    """The figure of the current directory's project (THE PROJECT'S LINE), or empty: with none, and
    where ``env`` gives the input itself. Raises ValueError, saying why, on a file that is refused."""
    if env.get(ENV):
        return ""
    from ludics.fleetworker import leg  # here, since leg reads this module as it loads
    from ludics.fleetworker.farside import clear_git_repo_vars

    here = dict(env)
    clear_git_repo_vars(here)
    read = proc.run_tool("bash", ["-c", leg.PIN + PROJECT], env=here, stdin=b"", timeout=30)
    if read.rc:
        raise ValueError(read.stdout or read.stderr or f"cannot read .github/fleet-leg (exit {read.rc})")
    return read.stdout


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


if __name__ == "__main__":  # bg-run.sh's reading of THE PROJECT'S LINE: the figure, or why it is refused (exit 1)
    try:
        sys.stdout.write(project(os.environ))
    except ValueError as exc:
        sys.stdout.write(str(exc))
        sys.exit(1)

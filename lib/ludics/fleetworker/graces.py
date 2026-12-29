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
is taken, also where the variable gives the figure. So does a file the commit lists and git cannot read (a
partial clone's, offline), which may have the line. A file without it is not judged here, and a directory
with no checkout, commit or file has none.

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

- The slot and the hold, before they take anything (``slot.settle_grace``). A figure from the line goes into
  their command's environment, so what is nested in them has the same one; the default does not, so a
  command's environment changes only where a project has the line. A layer that starts inside a slot or a
  hold (``FLEET_SLOT_HELD``, ``FLEET_MEASUREMENT_HELD``) reads its environment alone.
- ``bg-run.sh`` reads the line once, when it is called, and records its rung in the run's ``pid`` file. A slot
  or a hold that is its command takes the figure from that record (``recorded``), not from HEAD again, which
  may have moved. ``stop`` uses the record too, so a stop issued from another environment (a later tool
  call that did not export the input) still gives the run the grace its layers were started with. An
  explicit ``BG_RUN_STOP_GRACE`` on the stop overrides it.
- The leg checks the variable before it reaches the box. Its far side gets the leg's value, not the box's
  (``transport.FORWARDED``). The far shell settles the input, with none given from the tested commit, and
  reports it on a line under the leg's token. The leg derives its own two rungs from it (the far stop's
  bound is passed as its argument), and, where it is ``bg-run.sh``'s command and that record holds another
  rung, writes the right one as ``grace`` in the run directory, which ``stop`` takes before the record. Only
  then does it send the rest of its script, so no wrapper can start under outer graces that are not yet
  its own; where ``grace`` cannot be written, the rest is a refusal. The far wrappers are told by ``SETTLED``,
  which they take out of their environment, to read nothing themselves.

THE BOUNDARY. What is NOT a rung: the far stop's sweep of THE ESCAPED (its own TERM, then KILL after
10 s, on what left the ladder's groups after the far shell ended); ``bg-run.sh stop``'s settle after
its KILL (2 s for a process stuck in the kernel); ``group.py``'s guardian, which KILLs at once a
group whose wrapper was itself killed outright (a SIGKILL leaves no grace to give); and the runner's
own inner clocks (OCANNL's supervisor's reap and its reader), which the input sums. A nesting deeper
than these rungs -- a slot whose command is a runner that itself starts a nested ``execution slot
--deadline`` around a second runner -- gets the same two wrapper rungs, so the input must cover the
outer runner's reap of the inner. A run started with one input and a nested layer started later
under another (a different ``FLEET_RUNNER_GRACE`` exported inside the run, or a shell under ``bg-run.sh`` that
starts a slot once the checkout has moved, or in another one) is that layer's caller's to keep
consistent. ``bg-run.sh`` on Git Bash, where no slot and no leg runs, does not read the line.
"""

import os
import sys
from collections.abc import Mapping

from ludics import proc

ENV = "FLEET_RUNNER_GRACE"
SETTLED = "FLEET_GRACE_SETTLED"  # set by a leg's far shell for its wrapper alone, never by hand
DEFAULT_RUNNER = 10  # seconds: the one grace every layer had before ludics#827
MARGIN = 5  # seconds each layer's grace exceeds the one inside it

NESTED = 1
WRAPPER = 2
FAR_SHELL = 3
LEG = 4
BG_RUN = 5


# THE PROJECT'S LINE, after leg.PIN's functions: the figure at HEAD of the current directory's checkout, nothing
# where there is no such line, or why the file is refused (exit 1).
PROJECT = r"""sha=$(git rev-parse --verify -q HEAD 2>/dev/null) || exit 0
text=$(fleet_leg_read . "$sha"); rc=$?
[ "$rc" -ne 2 ] || exit 0
if git cat-file blob "$sha:.github/fleet-leg" >/dev/null 2>&1; then
  git cat-file blob "$sha:.github/fleet-leg" | LC_ALL=C grep -aE '^[[:blank:]]*stop-grace([[:space:]]|$)' >/dev/null || exit 0
fi
[ "$rc" -eq 0 ] || { printf '%s' "$text"; exit 1; }
pin_grammar "$text" || { printf '%s' " (.github/fleet-leg at $sha)"; exit 1; }
printf '%s' "$pin_grace"
"""


def project(env: Mapping[str, str]) -> str:
    """The figure of the current directory's project (THE PROJECT'S LINE), or empty with none, whatever
    ``env`` says of the input. Raises ValueError, saying why, on a file that is refused."""
    from ludics.fleetworker import leg  # here, since leg reads this module as it loads
    from ludics.fleetworker.farside import clear_git_repo_vars

    here = dict(env)
    clear_git_repo_vars(here)
    read = proc.run_tool("bash", ["-c", leg.PIN + PROJECT], env=here, stdin=b"", timeout=30)
    if read.rc:
        raise ValueError(": ".join(part for part in (read.stdout, read.stderr.strip()) if part)
                         or f"cannot read .github/fleet-leg (exit {read.rc})")
    return read.stdout


def record(run_dir: str) -> int | None:
    """The rung ``bg-run.sh``'s start recorded in ``run_dir``, or None where there is none."""
    try:
        with open(os.path.join(run_dir, "pid"), encoding="utf-8", errors="replace") as f:
            third = f.read().split("\n")[2]
    except (OSError, IndexError):
        return None
    return int(third) if third.isascii() and third.isdigit() else None


def recorded(run_dir: str) -> int | None:
    """The input that rung was derived from."""
    rung = record(run_dir) if run_dir else None
    return None if rung is None else max(rung - MARGIN * BG_RUN, 0)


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

"""The package's unit tests: ``scripts/py scripts/run-python-tests.py --all`` (or one module via ``scripts/py -m unittest ...``).

The suite owns its state: on import, discard the inherited ``LUDICS_PR_BUDGET_DIR`` shell
forward. It would outrank each fixture's ``SHIP_PR_STATE_DIR`` under an actual merge build and
mix their histories. Also discarded: git's repository-local variables (``GIT_DIR``,
``GIT_INDEX_FILE`` ..., ``GIT_LOCAL_ENV``), which a git hook or ``git rebase --exec`` exports and
which would send every scratch repository's ``git init``/``add`` into the caller's repository and
index (#1437); ``test_tests_package`` pins both, and ``scripts/check-scratch-dirs.sh`` refuses a
module runnable by path that does not import this package above its guard (#1538).

The box's Git does not reach a fixture either (#502): ``GIT_BOX_ENV`` shuts out the system and global
configuration and the ignore and attributes files (Git reads those under ``XDG_CONFIG_HOME``
whatever ``GIT_CONFIG_GLOBAL`` names), and keeps messages untranslated. ``LANGUAGE`` does the last,
not ``LC_ALL``, which would change the character set too; sort order stays the box's.
``GIT_CEILING_DIRECTORIES`` is the temp directory, so a scratch directory in it is in no checkout
that encloses it. Git splits that variable at ``os.pathsep`` with no escape, so a temp directory
with one in its name gets no ceiling: a checkout around such a directory is still found.
The ceiling stops Git alone. ``pr-review.sh base --advisory-red`` looks for a ``.git`` above its file
by itself, so the modules that drive it still need a temp directory outside every checkout:
``run-python-tests.py`` refuses any other (#2117), and ``-m unittest`` does not.

The box's polling state does not reach a case either (#2117): ``SHIP_PR_STATE_DIR`` and
``XDG_STATE_HOME`` name a fresh directory under the temp directory, removed as the interpreter exits
(one killed, by the watchdog say, leaves it). So a case that names no state directory, or drops every
``SHIP_PR_*`` name, never reads or extends this box's quota hold and observer locks, however the
module was started: a shard, ``-m unittest``, by path, ``run-against-base.sh``. Boundary: a child
started with neither name (``env -i``) still resolves the box's own.

Nor do the unit tests fill the box's cache of compiled modules, which live waves read
(``ludics.bytecode``): its finder is taken out here. Boundary: ``ludics`` puts the finder in as Python imports it, before this
file, so where it takes the checkout for the served one, ``ludics.tests`` itself is still kept, a name
no entry point loads. So is what a module run by path imports before this package, and what a child
that does not import this package loads.

Cases probing any of these set it themselves; other environment is untouched.

Importing this package arms a watchdog: once ``LUDICS_TEST_WATCHDOG`` seconds (default 600) have
passed, faulthandler prints every thread's stack to stderr and exits the process with status 1.
It is one timer for the whole process, not one per test. The unsharded suite took 373 s
in CI run 43549924107 (2026-11-14), and by wave-20261127-ludics (#1401) grew past 600 s
under wave load on mac-studio (628-679 s). Both CI and full local runs therefore run module
shards through ``scripts/run-python-tests.py`` (reading ``scripts/python-test-cuts.txt``), one
process per shard: the 600 s default covers single-module and single-shard local runs (not
unsharded full-suite discovery under load), while CI overrides it in ``skill-scripts.yml``
(200 s, rounded up from 1.5 x the measured 132 s maximum step in rebalanced PR run 43721587938)
to leave setup and stack-dump room inside each job cap. ``0`` disables it; pass a larger
``LUDICS_TEST_WATCHDOG`` if invoking unsharded ``unittest discover`` directly.

Why: while writing the tests for ludics-lite#736, two in-process flock deadlocks (a
``take_slot`` slot lock leaked onto a descriptor nothing could reach any more; the registry's
``waiters/.lock``, held until the process exits) each hung the suite silently until an outer cap,
with no trace of where. macOS has no timeout(1) to wrap the run in, and a hang in CI ran to the
job's cap. A hang now fails with the blocked stack instead.
"""

import faulthandler
import os
import sys
import tempfile

# Keep this common initializer independent of the application runtime: the prompt fixtures
# also import it on native Windows.
os.environ.pop("LUDICS_PR_BUDGET_DIR", None)

# `git rev-parse --local-env-vars` as git 2.55 lists them, spelled out rather than asked of git:
# this initializer runs before any case, and a git missing or failing here must not abort import.
GIT_LOCAL_ENV = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
)
for _name in GIT_LOCAL_ENV:
    os.environ.pop(_name, None)

GIT_BOX_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    "XDG_CONFIG_HOME": os.devnull, "LANGUAGE": "C",
}
os.environ.update(GIT_BOX_ENV)
os.environ.pop("GIT_CEILING_DIRECTORIES", None)
if os.pathsep not in tempfile.gettempdir():
    os.environ["GIT_CEILING_DIRECTORIES"] = tempfile.gettempdir()

# The module's reference keeps the directory until exit. Both names find one state: ship-pr's
# directory is the one XDG_STATE_HOME gives too.
_STATE = tempfile.TemporaryDirectory(prefix="ludics-tests-state.", ignore_cleanup_errors=True)
_state_home = os.path.realpath(_STATE.name)
os.environ.update(XDG_STATE_HOME=_state_home, SHIP_PR_STATE_DIR=os.path.join(_state_home, "ship-pr"))

sys.meta_path[:] = [finder for finder in sys.meta_path if type(finder).__module__ != "ludics.bytecode"]

_WATCHDOG_SECONDS = float(os.environ.get("LUDICS_TEST_WATCHDOG", "600"))
if _WATCHDOG_SECONDS > 0:
    faulthandler.dump_traceback_later(_WATCHDOG_SECONDS, exit=True)

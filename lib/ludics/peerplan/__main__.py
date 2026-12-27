"""``scripts/py -m ludics.peerplan <verb> ...``: what ``issue-wave/scripts/peer-plan.sh`` runs."""

import os
import sys

from ludics import cli
from ludics.fleetworker.farside import clear_git_repo_vars
from ludics.peerplan.plan import PROG, run


def dispatch(argv: list[str]) -> int:
    # Every verb names its checkout by `git -C`, which an inherited GIT_DIR would outrank, here and in
    # the planner's own git (ludics#2187).
    clear_git_repo_vars(os.environ)
    return run(argv)


def main() -> int:
    return cli.main(PROG, dispatch)


if __name__ == "__main__":
    sys.exit(main())

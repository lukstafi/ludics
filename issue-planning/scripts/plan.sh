#!/usr/bin/env bash
# The git side of a planning run (issue-planning/SKILL.md): one run per plan, and what it publishes.
#
#   plan.sh claim <core>                   hold the plan, and make a tree to write it in
#   plan.sh release <tree>                 give the plan up unpublished, and remove the tree
#   plan.sh publish <tree> <message file>  commit the plan, push it and give it up, in one push
#   plan.sh serve <core>                   bring this box's checkout to the published plan, and compare
#
# This file forwards its command line to lib/ludics/planclaim.py through scripts/py; the module's
# docstring is the contract, with the exits and what each step does and does not promise.

set -uo pipefail

# One brace group, parsed whole before its first command runs (scripts/check-parse-guards.sh).
{
# Physically, BEFORE going up: the skill calls this file through a symlinked skill directory.
py="$(CDPATH= cd -P "$(dirname "$0")" && cd -P ../.. && pwd -P)/scripts/py"
if [ ! -x "$py" ]; then
  printf '%s\n' "plan.sh: its runner $py is missing or not executable: this copy is not inside a ludics checkout" >&2
  exit 1
fi
exec "$py" -m ludics.planclaim "$@"
exit "$?"
}

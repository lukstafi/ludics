#!/usr/bin/env bash
# Open, update or close the one issue that says a slow sweep or a plan is overdue, or could not be
# checked. Run once a day by launchd on the machine that holds the sweep's records; silent when all
# is well. What it reads, its limits and its exits are in lib/ludics/agecheck.py's header; what it
# watches is in age-check.conf beside this file.
#
# Usage: age-check.sh [--dry-run] [--config FILE]
#
# Install (the machine that runs the sweep; launchd's PATH lacks Homebrew, so give it one):
#   a LaunchAgent running `/bin/bash <checkout>/scripts/age-check.sh` with a StartCalendarInterval of
#   one Hour and Minute, EnvironmentVariables PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin,
#   and its stdout and stderr to a log file. Its `gh` has to be logged in to an account that can read
#   the plans repository. Try it first with --dry-run, which writes nothing.
exec "$(dirname "$0")/py" -m ludics.agecheck "$@"

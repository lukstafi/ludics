#!/usr/bin/env bash
# Refuse a silent setup step in the fleet launcher's suite (#1100): a fixture step that discards
# both its streams before its ko hides the cause of its own failure, which the suite's setup_step
# keeps. One grep, stated once: preflight.sh runs it as its `silent-setup` step, and
# issue-wave/scripts/test-fleet-worker.sh's section "section call listing" runs it on itself.
#
# THE BOUNDARY (CLOSED): it reads one file, line by line, and refuses each line that holds both of
# these fixed strings, anywhere in it, a comment or a quoted string included:
#   - `>/dev/null 2>&1 || ko "`, spelled exactly so (single blanks, a double quote);
#   - `(setup`.
# Deliberately not read: a step that keeps stderr, one that spans lines, any other spelling of the
# discard (`&>/dev/null`, `>/dev/null 2>/dev/null`) or of the ko, a ko message without the tag, and
# every other suite. Such a step is a reviewer's to catch, not a reason to widen the grammar.
#
# Usage: check-silent-setup.sh [<file>]   (default: this checkout's test-fleet-worker.sh)
# Exit 0 when no line is refused, 1 naming each refused line, 2 on a usage error or a file it could
# not read.
set -uo pipefail
[ "$#" -le 1 ] || { printf 'usage: check-silent-setup.sh [<file>]\n' >&2; exit 2; }
if [ "$#" -eq 1 ]; then
  file=$1
else
  CDPATH= cd "$(dirname "$0")/.." || exit 2
  file=issue-wave/scripts/test-fleet-worker.sh
fi
discarded=$(grep -nF -e '>/dev/null 2>&1 || ko "' -- "$file")
[ "$?" -le 1 ] || { printf 'check-silent-setup.sh: could not read %q\n' "$file" >&2; exit 2; }
silent=$(grep -F -e '(setup' <<<"$discarded") || exit 0
while IFS= read -r hit; do
  printf 'check-silent-setup.sh: %q:%s: silent setup step, use setup_step: %s\n' \
    "$file" "${hit%%:*}" "${hit#*:}" >&2
done <<<"$silent"
exit 1

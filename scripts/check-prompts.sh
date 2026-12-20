#!/usr/bin/env bash
# Prompt hygiene: the small, deterministic checks on the prompts themselves -- every skill and
# routine `SKILL.md`, the two READMEs that index them, and the cross-file agreements that ride
# along (the fixture register, the skill files' word ceilings, the mac-studio slot count, the
# fleet roster's two prose lists, the routines' drift step, the cleanup helper's options, relative
# links and anchors, the issue-wave sections that references and fleet-worker code name (#1488),
# lib/ludics's map of the suites that drive each module). The one CI job that runs on every head
# (#55).
#
# Usage: check-prompts.sh [root]   (exit 0 all pass, 1 otherwise)
#        Without a root, check this checkout and require its word-ceiling register.
#        An explicit root may omit the register.
#        check-prompts.sh --one <dir>   (frontmatter only, for an installed task's directory)
#        check-prompts.sh --ceilings [root]   (prints scripts/prompt-word-ceilings.txt at today's sizes)
#
# Ported to Python (ludics-lite#403): the checks live in lib/ludics/checkprompts/, whose modules
# each state what they read and where their reading stops. This file is the entry point the skills,
# CI and preflight call, and forwards to it unchanged; lib/ludics/tests/test_checkprompts_cli.py
# and lib/ludics/tests/test_checkprompts_cli_checks.py are its CLI suites, which run this file.
# The default root is this file's checkout as the shell checker named it, `$HERE/..` with HERE
# taken logically, so it rides along: the Python cannot see `$0`. A copy of this file alone, with
# no scripts/py and lib/ beside it, runs nothing (scripts/py is what finds Python >= 3.12).
LUDICS_CHECK_PROMPTS_HERE=$(cd "$(dirname "$0")" && pwd) || exit 2
export LUDICS_CHECK_PROMPTS_HERE
exec "$(dirname "$0")/py" -m ludics.checkprompts "$@"

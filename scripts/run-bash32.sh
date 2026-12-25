#!/bin/bash
# scripts/run-bash32.sh: run a suite or command with Bash 3.2 first on PATH (ludics#1385).
#
# Usage: scripts/run-bash32.sh [--] <command> [args...]
#        scripts/run-bash32.sh --jobs N [option...] <command>...
#        scripts/run-bash32.sh -h | --help
#
# Bare `/bin/bash <suite>` runs only the outer script under Bash 3.2: every child script started
# through `#!/usr/bin/env bash` resolves `bash` via PATH, which picks up Homebrew Bash 5 when
# `/opt/homebrew/bin` precedes `/bin`. This helper puts `/bin` first on PATH and proves that
# `env bash --version` reports Bash 3.2 before exec'ing the command, so both the outer suite and
# every `#!/usr/bin/env bash` child run under Bash 3.2 (or the run is refused fail-closed).
#
# The --jobs form runs several suites side by side: it is scripts/run-suites.sh with these same
# arguments, whose header says how each is read and what is printed (ludics#217).
#
# Environment:
#   RUN_BASH32_BIN_DIR  Overrides the directory prepended to PATH (default: `/bin`). Used by
#                       scripts/test-run-bash32.sh to exercise refusals and PATH ordering on boxes
#                       whose `/bin/bash` is not 3.2 (such as Linux CI).
#
# Exit status:
#   0        for -h/--help, or the target command's own exit status after exec
#   2        usage error or environment refusal (invalid/missing bin dir, missing executable
#            `bash` in that directory, or `env bash --version` does not report GNU bash 3.2);
#            nothing runs
#   126/127  if exec of <command> fails (not executable / not found)
#
# Boundary:
#   Checks only that `$bin_dir/bash` is an executable file, that prepending `$bin_dir` to PATH
#   makes `env bash --version` exit 0 with first line `GNU bash, version 3.2.` or
#   `GNU bash, version 3.2(`, and exports that PATH before `exec -- "$@"`. Does not rewrite scripts
#   that hard-code another bash path in their shebang (e.g., `#!/opt/homebrew/bin/bash`) or strip
#   PATH mutations a child script makes itself.

set -euo pipefail

usage() {
  local line first=1
  while IFS= read -r line; do
    if [ "$first" -eq 1 ]; then
      first=0
      continue
    fi
    case "$line" in
    '# '*) printf '%s\n' "${line#'# '}" ;;
    '#'*) printf '%s\n' "${line#'#'}" ;;
    *) break ;;
    esac
  done <"$0"
}

if [ "$#" -eq 0 ]; then
  printf '%s\n' 'run-bash32.sh: missing command (usage: scripts/run-bash32.sh [--] <command> [args...])' >&2
  exit 2
fi

case "$1" in
-h | --help)
  usage
  exit 0
  ;;
--)
  shift
  if [ "$#" -eq 0 ]; then
    printf '%s\n' 'run-bash32.sh: missing command after -- (usage: scripts/run-bash32.sh [--] <command> [args...])' >&2
    exit 2
  fi
  ;;
--jobs)
  # Resolved before PATH changes, and a path with a slash, so nothing looks it up.
  here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P) || exit 2
  set -- "$here/run-suites.sh" "$@"
  ;;
-*)
  printf 'run-bash32.sh: unknown option %q (use -- before a command starting with -)\n' "$1" >&2
  exit 2
  ;;
esac

bin_dir="${RUN_BASH32_BIN_DIR-/bin}"
case "$bin_dir" in
"" | *:*)
  printf 'run-bash32.sh: invalid RUN_BASH32_BIN_DIR %q (must be a non-empty directory path without colons)\n' "$bin_dir" >&2
  exit 2
  ;;
esac

if [ ! -d "$bin_dir" ]; then
  printf 'run-bash32.sh: bin directory %q does not exist; nothing was run\n' "$bin_dir" >&2
  exit 2
fi

case "$bin_dir" in
/*) ;;
*)
  if ! bin_dir=$(CDPATH= cd -P -- "$bin_dir" && pwd -P); then
    printf 'run-bash32.sh: could not resolve bin directory %q; nothing was run\n' "$bin_dir" >&2
    exit 2
  fi
  case "$bin_dir" in
  "" | *:*)
    printf 'run-bash32.sh: resolved RUN_BASH32_BIN_DIR %q contains a colon; nothing was run\n' "$bin_dir" >&2
    exit 2
    ;;
  esac
  ;;
esac

while [ "$bin_dir" != "/" ] && [ "${bin_dir%/}" != "$bin_dir" ]; do
  bin_dir="${bin_dir%/}"
done

expected_bash="${bin_dir%/}/bash"
if [ ! -f "$expected_bash" ] || [ ! -x "$expected_bash" ]; then
  printf 'run-bash32.sh: %q is absent or not executable; nothing was run\n' "$expected_bash" >&2
  exit 2
fi

# Put $bin_dir strictly first on PATH (without trailing `:` when PATH is empty, and without
# duplicating when already first) so every `#!/usr/bin/env bash` child resolves to $expected_bash.
case ":${PATH-}:" in
":$bin_dir:"*) ;;
*) PATH="$bin_dir${PATH:+:$PATH}" ;;
esac
export PATH
hash -r 2>/dev/null || true

env_bin="/usr/bin/env"
if [ ! -x "$env_bin" ]; then
  env_bin="env"
fi

resolved=$(command -v bash 2>/dev/null || true)
if [ "$resolved" != "$expected_bash" ]; then
  printf 'run-bash32.sh: expected bash on PATH to resolve to %q, got %q; nothing was run\n' \
    "$expected_bash" "${resolved:-<none>}" >&2
  exit 2
fi

version_rc=0
version_out=$("$env_bin" bash --version </dev/null 2>&1) || version_rc=$?

IFS= read -r first_line <<EOF
$version_out
EOF
first_line=${first_line%$'\r'}

if [ "$version_rc" -ne 0 ]; then
  printf 'run-bash32.sh: %s bash --version failed (exit %d, resolved %q): %s; nothing was run\n' \
    "$env_bin" "$version_rc" "$resolved" "${first_line:-<no output>}" >&2
  exit 2
fi

case "$first_line" in
"GNU bash, version 3.2."* | "GNU bash, version 3.2("*) ;;
*)
  printf 'run-bash32.sh: expected Bash 3.2 from %s bash --version (resolved %q), got: %s; nothing was run\n' \
    "$env_bin" "$resolved" "${first_line:-<empty>}" >&2
  exit 2
  ;;
esac

exec -- "$@"

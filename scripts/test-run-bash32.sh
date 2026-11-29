#!/usr/bin/env bash
# Exercises scripts/run-bash32.sh (ludics#1385): PATH ordering so both the outer suite and every
# `#!/usr/bin/env bash` child script resolve to Bash 3.2, fail-closed version/environment refusals,
# and passthrough of arguments, stdin, and exit status.
#
# Usage: test-run-bash32.sh   (exit 0 all pass, 1 otherwise)

set -uo pipefail

# One brace group, so bash parses this file WHOLE before its first line runs and an edit landing
# while a run is in flight cannot resume the shell at a shifted offset; the `exit` at the foot
# means the shell never comes back to the file for a next command. Two lines here and two at the
# foot, with the body's own indentation untouched (ludics-lite#10, #247); scripts/check-parse-guards.sh
# checks the shape.
{
HERE=$(cd "$(dirname "$0")" && pwd -P)
HELPER="$HERE/run-bash32.sh"
# Isolate default-path cases from any inherited RUN_BASH32_BIN_DIR in the caller's environment.
unset RUN_BASH32_BIN_DIR
TMP=$(mktemp -d "${TMPDIR:-/tmp}/test-run-bash32.XXXXXX") || exit 1
# Resolved physically, like every root here, so PATH comparisons match physical paths (ludics-lite#208).
TMP=$(CDPATH= cd "$TMP" && pwd -P) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0
fail=0
ok() {
  pass=$((pass + 1))
  printf 'PASS: %s\n' "$*"
}
ko() {
  fail=$((fail + 1))
  printf 'FAIL: %s\n' "$*"
}

# Helper to build a stub `bash` binary inside a fresh directory that reports a chosen `--version`
# line and exit code, and optionally writes a marker if ever invoked as a shell.
make_fake_bash() {
  local dir="$1" ver="$2" ver_rc="${3:-0}"
  mkdir -p "$dir"
  cat >"$dir/bash" <<EOF
#!/bin/sh
if [ "\${1:-}" = "--version" ]; then
  printf '%s\n' '$ver'
  exit $ver_rc
fi
printf 'FAKE_BASH_RAN:%s\n' "\$*"
exit 0
EOF
  chmod +x "$dir/bash"
}

# Marker script that must NEVER run when run-bash32.sh refuses.
MARKER="$TMP/ran.marker"
cat >"$TMP/touch-marker.sh" <<EOF
#!/bin/sh
: >"$MARKER"
exit 0
EOF
chmod +x "$TMP/touch-marker.sh"

expect_refuse() {
  local label="$1" want="$2"
  shift 2
  rm -f "$MARKER"
  local out rc=0
  out=$("$@" 2>&1) || rc=$?
  if [ "$rc" -eq 2 ] && [ ! -e "$MARKER" ]; then
    case "$out" in
    *"$want"*) ok "$label" ;;
    *) ko "$label: missing '$want' -- $out" ;;
    esac
  else
    ko "$label: rc=$rc (want 2), marker_exists=$([ -e "$MARKER" ] && printf yes || printf no) -- $out"
  fi
}

# --- 1. Usage and CLI refusals --------------------------------------------------------------------

expect_refuse "no arguments exits 2 with usage" "missing command" "$HELPER"
expect_refuse "-- with no command exits 2" "missing command after --" "$HELPER" --
expect_refuse "unknown option exits 2 naming --" "use -- before a command starting with -" "$HELPER" --bogus "$TMP/touch-marker.sh"

for flag in -h --help; do
  out=$("$HELPER" "$flag" 2>&1)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    case "$out" in
    *"scripts/run-bash32.sh"*) ok "$flag prints usage and exits 0" ;;
    *) ko "$flag output missing usage header -- $out" ;;
    esac
  else
    ko "$flag: rc=$rc (want 0) -- $out"
  fi
done

# --- 2. Fail-closed environment and version refusals ----------------------------------------------

expect_refuse "empty RUN_BASH32_BIN_DIR is refused" "invalid RUN_BASH32_BIN_DIR" \
  env RUN_BASH32_BIN_DIR="" "$HELPER" "$TMP/touch-marker.sh"

expect_refuse "RUN_BASH32_BIN_DIR with colon is refused" "invalid RUN_BASH32_BIN_DIR" \
  env RUN_BASH32_BIN_DIR="$TMP/a:$TMP/b" "$HELPER" "$TMP/touch-marker.sh"

expect_refuse "missing RUN_BASH32_BIN_DIR is refused" "does not exist" \
  env RUN_BASH32_BIN_DIR="$TMP/no-such-dir" "$HELPER" "$TMP/touch-marker.sh"

mkdir -p "$TMP/empty-bin"
expect_refuse "bin dir without bash is refused even when /bin is on PATH" "is absent or not executable" \
  env RUN_BASH32_BIN_DIR="$TMP/empty-bin" "$HELPER" "$TMP/touch-marker.sh"

mkdir -p "$TMP/nonexec-bin"
printf '#!/bin/sh\nexit 0\n' >"$TMP/nonexec-bin/bash"
chmod -x "$TMP/nonexec-bin/bash"
expect_refuse "non-executable bash in bin dir is refused" "is absent or not executable" \
  env RUN_BASH32_BIN_DIR="$TMP/nonexec-bin" "$HELPER" "$TMP/touch-marker.sh"

mkdir -p "$TMP/dir-bash/bash"
expect_refuse "directory named bash in bin dir is refused" "is absent or not executable" \
  env RUN_BASH32_BIN_DIR="$TMP/dir-bash" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/v5-bin" "GNU bash, version 5.2.37(1)-release (aarch64-apple-darwin24)" 0
expect_refuse "Bash 5 is refused" "5.2.37" \
  env RUN_BASH32_BIN_DIR="$TMP/v5-bin" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/v4-bin" "GNU bash, version 4.4.23(1)-release (x86_64-pc-linux-gnu)" 0
expect_refuse "Bash 4 is refused" "4.4.23" \
  env RUN_BASH32_BIN_DIR="$TMP/v4-bin" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/v31-bin" "GNU bash, version 3.1.17(1)-release (x86_64-pc-linux-gnu)" 0
expect_refuse "Bash 3.1 is refused" "3.1.17" \
  env RUN_BASH32_BIN_DIR="$TMP/v31-bin" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/v320-bin" "GNU bash, version 3.20.0(1)-release (x86_64-pc-linux-gnu)" 0
expect_refuse "Bash 3.20 (prefix trap) is refused" "3.20.0" \
  env RUN_BASH32_BIN_DIR="$TMP/v320-bin" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/fail-ver-bin" "broken binary" 3
expect_refuse "failing env bash --version is refused" "failed (exit 3" \
  env RUN_BASH32_BIN_DIR="$TMP/fail-ver-bin" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/non-bash-bin" "dash 0.5.12" 0
expect_refuse "non-bash --version output is refused" "dash 0.5.12" \
  env RUN_BASH32_BIN_DIR="$TMP/non-bash-bin" "$HELPER" "$TMP/touch-marker.sh"

make_fake_bash "$TMP/v32-nopatch-bin" "GNU bash, version 3.2(1)-release (arm64-apple-darwin)" 0
out=$(RUN_BASH32_BIN_DIR="$TMP/v32-nopatch-bin" "$HELPER" /bin/sh -c 'printf ok' 2>&1)
rc=$?
[ "$rc" -eq 0 ] && [ "$out" = "ok" ] \
  && ok "Bash 3.2(1)-release without patch digit is accepted" \
  || ko "Bash 3.2(1)-release: rc=$rc out='$out'"

# --- 3. Fixture child script with Bash 4+ construct (core acceptance + negative control) ----------

# Child script using `#!/usr/bin/env bash` and a Bash 4+ associative array (`declare -A`).
cat >"$TMP/child-bash4.sh" <<'EOF'
#!/usr/bin/env bash
set -e
declare -A map
map[k]=from-bash4plus
printf 'CHILD_OK=%s\n' "${map[k]}"
EOF
chmod +x "$TMP/child-bash4.sh"

# Child script compatible with Bash 3.2 that reports its BASH_VERSION.
cat >"$TMP/child-version.sh" <<'EOF'
#!/usr/bin/env bash
printf 'CHILD_VER=%s\n' "${BASH_VERSION:-unset}"
EOF
chmod +x "$TMP/child-version.sh"

# Outer suite invoking the Bash 4+ child script.
cat >"$TMP/suite-bash4-child.sh" <<EOF
#!/usr/bin/env bash
printf 'OUTER_VER=%s\n' "\${BASH_VERSION:-unset}"
"$TMP/child-bash4.sh"
EOF
chmod +x "$TMP/suite-bash4-child.sh"

# Outer suite invoking the Bash 3.2-clean version child script.
cat >"$TMP/suite-clean-child.sh" <<EOF
#!/usr/bin/env bash
printf 'OUTER_VER=%s\n' "\${BASH_VERSION:-unset}"
"$TMP/child-version.sh"
EOF
chmod +x "$TMP/suite-clean-child.sh"

# Detect whether this host's /bin/bash is real Bash 3.2 (macOS) or not (Ubuntu CI).
real_bin_bash_ver=$(/bin/bash --version </dev/null 2>/dev/null | head -n 1 || true)
has_real_bash32=0
case "$real_bin_bash_ver" in
"GNU bash, version 3.2."* | "GNU bash, version 3.2("*) has_real_bash32=1 ;;
esac

# Build a Bash-5-first directory for PATH: use a real Bash 4+ binary if available on this box,
# otherwise a stub backed by /bin/zsh (which supports `declare -A`) so the negative control runs
# even on a macOS host without Homebrew Bash 5 installed.
mkdir -p "$TMP/bash5-bin"
real_bash4plus=""
for cand in /opt/homebrew/bin/bash /usr/local/bin/bash /bin/bash; do
  if [ -x "$cand" ]; then
    cand_ver=$("$cand" --version </dev/null 2>/dev/null | head -n 1 || true)
    case "$cand_ver" in
    "GNU bash, version "[4-9].* | "GNU bash, version "[1-9][0-9].*)
      real_bash4plus="$cand"
      break
      ;;
    esac
  fi
done

if [ -n "$real_bash4plus" ]; then
  ln -s "$real_bash4plus" "$TMP/bash5-bin/bash"
else
  cat >"$TMP/bash5-bin/bash" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "--version" ]; then
  printf '%s\n' 'GNU bash, version 5.2.37(1)-release (stub)'
  exit 0
fi
exec /bin/zsh "$@"
EOF
  chmod +x "$TMP/bash5-bin/bash"
fi

if [ "$has_real_bash32" -eq 1 ]; then
  # macOS host with real /bin/bash 3.2: exercise the default /bin path directly (no override).

  # Negative control (the old form): bare `/bin/bash <suite>` on a Bash-5-first PATH runs the outer
  # suite under 3.2, yet the `#!/usr/bin/env bash` child still picks up Bash 5 and passes `declare -A`.
  out=$(PATH="$TMP/bash5-bin:$PATH" /bin/bash "$TMP/suite-bash4-child.sh" 2>&1)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    case "$out" in
    *"OUTER_VER=3.2."*"CHILD_OK=from-bash4plus"*)
      ok "negative control: bare /bin/bash <suite> on Bash-5-first PATH runs outer under 3.2 but passes Bash 4+ child"
      ;;
    *) ko "negative control output mismatch -- $out" ;;
    esac
  else
    ko "negative control: bare /bin/bash <suite> exited $rc (want 0) -- $out"
  fi

  # Prescribed helper: `scripts/run-bash32.sh` prepends /bin, verifies real /bin/bash 3.2, and
  # runs BOTH outer suite and `#!/usr/bin/env bash` child under real Bash 3.2, so `declare -A` fails.
  out=$(PATH="$TMP/bash5-bin:$PATH" "$HELPER" "$TMP/suite-bash4-child.sh" 2>&1)
  rc=$?
  if [ "$rc" -ne 0 ]; then
    case "$out" in
    *"CHILD_OK=from-bash4plus"*)
      ko "run-bash32.sh let Bash 4+ child succeed despite nonzero exit ($rc) -- $out"
      ;;
    *"OUTER_VER=3.2."*)
      ok "scripts/run-bash32.sh fails Bash 4+ construct in #!/usr/bin/env bash child under real Bash 3.2 (rc=$rc)"
      ;;
    *) ko "run-bash32.sh unexpected output (rc=$rc) -- $out" ;;
    esac
  else
    ko "scripts/run-bash32.sh passed Bash 4+ child (want nonzero) -- $out"
  fi

  # Clean suite + child: both outer and child report real 3.2.x.
  out=$(PATH="$TMP/bash5-bin:$PATH" "$HELPER" "$TMP/suite-clean-child.sh" 2>&1)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    case "$out" in
    *"OUTER_VER=3.2."*"CHILD_VER=3.2."*)
      ok "scripts/run-bash32.sh runs both outer suite and #!/usr/bin/env bash child under Bash 3.2"
      ;;
    *) ko "clean suite output mismatch -- $out" ;;
    esac
  else
    ko "clean suite exited $rc (want 0) -- $out"
  fi

  # Non-shell outer runner (`sh`) invoking a `#!/usr/bin/env bash` child also gets Bash 3.2.
  out=$(PATH="$TMP/bash5-bin:$PATH" "$HELPER" /bin/sh -c '"$1"' sh "$TMP/child-version.sh" 2>&1)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    case "$out" in
    *"CHILD_VER=3.2."*) ok "non-shell outer command's #!/usr/bin/env bash child resolves to Bash 3.2" ;;
    *) ko "non-shell outer command output mismatch -- $out" ;;
    esac
  else
    ko "non-shell outer command exited $rc -- $out"
  fi

  active_bin_dir="/bin"
else
  # Non-3.2 host (e.g., Ubuntu CI where /bin/bash is Bash 5): default invocation MUST fail closed.
  expect_refuse "default /bin on non-3.2 host fails closed with exit 2" "expected Bash 3.2" \
    "$HELPER" "$TMP/touch-marker.sh"

  # Build a fake Bash 3.2 bin dir that reports 3.2 on --version and rejects `declare -A` in scripts,
  # to exercise PATH prepending and child resolution end-to-end on Linux CI too.
  mkdir -p "$TMP/fake32-bin"
  cat >"$TMP/fake32-bin/bash" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "--version" ]; then
  printf '%s\n' 'GNU bash, version 3.2.57(1)-release (simulated)'
  exit 0
fi
if [ -f "${1:-}" ] && grep -q -- 'declare -A' "$1"; then
  printf 'fake-bash-3.2: %s: declare: -A: invalid option\n' "$1" >&2
  exit 1
fi
exec /bin/bash "$@"
EOF
  chmod +x "$TMP/fake32-bin/bash"

  # Negative control: bare `/bin/bash` on Bash-5-first PATH passes `declare -A` in child.
  out=$(PATH="$TMP/bash5-bin:$PATH" /bin/bash "$TMP/suite-bash4-child.sh" 2>&1)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    case "$out" in
    *"CHILD_OK=from-bash4plus"*)
      ok "negative control: bare /bin/bash on Bash-5-first PATH passes Bash 4+ child"
      ;;
    *) ko "negative control output mismatch -- $out" ;;
    esac
  else
    ko "negative control exited $rc (want 0) -- $out"
  fi

  # Helper with RUN_BASH32_BIN_DIR prepends fake32-bin ahead of bash5-bin so child fails `declare -A`.
  out=$(PATH="$TMP/bash5-bin:$PATH" RUN_BASH32_BIN_DIR="$TMP/fake32-bin" "$HELPER" "$TMP/suite-bash4-child.sh" 2>&1)
  rc=$?
  if [ "$rc" -ne 0 ]; then
    case "$out" in
    *"declare: -A: invalid option"*)
      ok "scripts/run-bash32.sh prepends RUN_BASH32_BIN_DIR so #!/usr/bin/env bash child hits Bash 3.2 check"
      ;;
    *) ko "helper child-check output mismatch (rc=$rc) -- $out" ;;
    esac
  else
    ko "helper with RUN_BASH32_BIN_DIR passed Bash 4+ child (want nonzero) -- $out"
  fi

  active_bin_dir="$TMP/fake32-bin"
fi

# --- 4. Passthrough, PATH edge cases, relative bin dir, and `--` handling -------------------------

# Exit status and stdin passthrough.
out=$(printf 'abc' | RUN_BASH32_BIN_DIR="$active_bin_dir" "$HELPER" /bin/sh -c 'data=$(cat); printf "got:%s" "$data"; exit 43' 2>&1)
rc=$?
[ "$rc" -eq 43 ] && [ "$out" = "got:abc" ] \
  && ok "stdin and exit status pass through verbatim" \
  || ko "passthrough: rc=$rc out='$out' (want rc=43 out='got:abc')"

# Arguments with spaces, empty string, and `--` before a leading-dash executable name.
mkdir -p "$TMP/dash-bin"
cat >"$TMP/dash-bin/-dash-cmd" <<'EOF'
#!/bin/sh
for a in "$@"; do
  printf 'arg:[%s]\n' "$a"
done
EOF
chmod +x "$TMP/dash-bin/-dash-cmd"
out=$(PATH="$TMP/dash-bin:$PATH" RUN_BASH32_BIN_DIR="$active_bin_dir" "$HELPER" -- -dash-cmd 'two words' '' '-x' 2>&1)
rc=$?
want="arg:[two words]
arg:[]
arg:[-x]"
[ "$rc" -eq 0 ] && [ "$out" = "$want" ] \
  && ok "-- permits a leading-dash command and preserves spaces, empty args, and flags" \
  || ko "-- passthrough: rc=$rc out='$out' want='$want'"

# Empty PATH produces no trailing colon and still finds /usr/bin/env.
out=$(PATH="" RUN_BASH32_BIN_DIR="$active_bin_dir" "$HELPER" /bin/sh -c 'printf "%s" "$PATH"' 2>&1)
rc=$?
[ "$rc" -eq 0 ] && [ "$out" = "$active_bin_dir" ] \
  && ok "empty PATH becomes exactly bin_dir with no trailing colon" \
  || ko "empty PATH: rc=$rc out='$out' want='$active_bin_dir'"

# Already-first PATH is not duplicated.
out=$(PATH="$active_bin_dir:/usr/bin" RUN_BASH32_BIN_DIR="$active_bin_dir" "$HELPER" /bin/sh -c 'printf "%s" "$PATH"' 2>&1)
rc=$?
[ "$rc" -eq 0 ] && [ "$out" = "$active_bin_dir:/usr/bin" ] \
  && ok "PATH already starting with bin_dir is not duplicated" \
  || ko "already-first PATH: rc=$rc out='$out' want='$active_bin_dir:/usr/bin'"

# Trailing slash on RUN_BASH32_BIN_DIR is normalized.
out=$(PATH="/usr/bin" RUN_BASH32_BIN_DIR="$active_bin_dir/" "$HELPER" /bin/sh -c 'printf "%s" "$PATH"' 2>&1)
rc=$?
[ "$rc" -eq 0 ] && [ "$out" = "$active_bin_dir:/usr/bin" ] \
  && ok "trailing slash on RUN_BASH32_BIN_DIR is normalized" \
  || ko "trailing slash: rc=$rc out='$out' want='$active_bin_dir:/usr/bin'"

# Relative RUN_BASH32_BIN_DIR is resolved to an absolute physical path so children that `cd` still find it.
mkdir -p "$TMP/rel-bin" "$TMP/other-cwd"
ln -s "$active_bin_dir/bash" "$TMP/rel-bin/bash"
out=$(cd "$TMP" && RUN_BASH32_BIN_DIR="rel-bin" "$HELPER" /bin/sh -c 'cd "$1" && command -v bash' sh "$TMP/other-cwd" 2>&1)
rc=$?
[ "$rc" -eq 0 ] && [ "$out" = "$TMP/rel-bin/bash" ] \
  && ok "relative RUN_BASH32_BIN_DIR resolves physically so children survive cd" \
  || ko "relative RUN_BASH32_BIN_DIR: rc=$rc out='$out' want='$TMP/rel-bin/bash'"

# A relative override containing a symlink followed by `..` resolves physically (matching `-d`),
# not logically into the caller's cwd.
mkdir -p "$TMP/phys-root/sub" "$TMP/phys-root/real-bin" "$TMP/caller-cwd/real-bin"
ln -s "$active_bin_dir/bash" "$TMP/phys-root/real-bin/bash"
make_fake_bash "$TMP/caller-cwd/real-bin" "GNU bash, version 5.2.37(1)-release (wrong-logical)" 0
ln -s "$TMP/phys-root/sub" "$TMP/caller-cwd/link"
out=$(cd "$TMP/caller-cwd" && RUN_BASH32_BIN_DIR="link/../real-bin" "$HELPER" /bin/sh -c 'command -v bash' 2>&1)
rc=$?
[ "$rc" -eq 0 ] && [ "$out" = "$TMP/phys-root/real-bin/bash" ] \
  && ok "relative RUN_BASH32_BIN_DIR with symlink/.. resolves physically (not logically)" \
  || ko "symlink/.. RUN_BASH32_BIN_DIR: rc=$rc out='$out' want='$TMP/phys-root/real-bin/bash'"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
exit "$?"
}

#!/usr/bin/env bash
# Refuse the one jq shape that fails by producing NOTHING: a `capture(` that is not wrapped in a
# collection constructor read back with `first` or `last`.
#
# jq's `capture` yields ZERO outputs when the pattern does not match — not null. A zero-output
# sub-expression does not fall back to a default and does not error; it deletes the expression
# that contains it. Inside a string interpolation that loses the string; inside an object that
# loses the object; inside the update expression of a `reduce` it takes the whole accumulator,
# so a fold over ten hunks returns null and the path reads as "hunks unread" on a patch that
# parsed fine (ludics-lite#104). `[capture(...)] | first` is the shape that cannot do that: an
# array of the zero-or-one matches, read back as a value that is null when there was no match,
# which `//` can then default and a caller can test.
#
# Five such sites have been fixed across three PRs (ludics-lite#84 fixed three, #104 a fourth,
# #89 a fifth), and until this check the safe shape was documented only in prose beside one of
# them. The trap is invisible in review precisely because nothing errors, so what catches it has
# to be mechanical and run on every head. That is all this is: a grep-shaped rule, deliberately
# not a jq parser.
#
# The issue's second proposed rule — refuse a `test(` and a `capture(` on the same logical
# expression, the #104 shape of a guard pattern followed by a near-identical re-matching pattern
# — collapses into this one. What makes that pair dangerous is not the pairing, it is the
# unbracketed `capture`: bracketed, a row the second pattern misses is a null the caller sees
# rather than a row that vanishes. So a `test(`/`capture(` pair that satisfies the rule below is
# not refused, and one that does not is refused anyway, with #104 named in the message.
#
# THE GRAMMAR. Comments are removed first (see `strip` below). What is left is grouped into
# logical expressions: a line that begins with `|` continues the line above it, anything else
# starts a new one. Then EACH `capture` call in an expression is checked on its own, against its
# own brackets:
#   - the nearest `[` before it, with no `]` in between, must exist;
#   - the `]` that closes THAT `[` (by depth) must be read back immediately with `| first` or
#     `| last` — the zero-argument filters, since `first(f)` answers with an output of f and
#     hides the miss exactly as an unwrapped capture would; and
#   - that `[...]` must hold the capture and nothing else: exactly one capture, and no comma at
#     the depth of the wrapper itself, since a second element answers `first` when the capture
#     misses and the null the wrapper exists to produce never appears.
# Per occurrence, never per expression: an existential test over the whole expression certifies
# `([capture("a")] | first), capture("b")` on the strength of the first capture's brackets while
# the second one is bare (review of ludics-lite#162, round 1). And a wrapper is only a wrapper
# for ONE of them: `[ ("a" | capture("a")), ("x" | capture("b")) ] | first` gives both captures
# the same brackets, and `first` then returns the first match while a miss by the second is
# discarded exactly as if it had never been wrapped (round 2).
#
# A call is `capture` followed by optional whitespace and `(` — jq allows `capture ("x")`, which
# a literal search for `capture(` reported as a clean file (round 2) — and preceded by a
# non-word character, so a name that merely ends in `capture` is not one.
#
# The depth count reads `[` and `]` wherever they fall, regex character classes included. Those
# balance in practice (`[^|]*`, `[0-9a-f]`), and a class that did not — `[^][]`, say — would
# unbalance the count and REFUSE, which is the safe direction: the guard would ask for a rewrite
# of a line that is fine, not pass one that is not.
#
# Usage: check-jq-shapes.sh [file...]   (default: every */scripts/*.sh and scripts/*.sh in the
# checkout, less this guard and its fixtures -- see EXCLUDED below)
# Exit 0 when every capture is in the safe shape, 1 when one is not, 2 on a usage error.

set -euo pipefail

# This script's directory, physically and with CDPATH off: an inherited CDPATH makes `cd` print
# the directory it found, and the capture then holds two lines. ROOT is its parent, taken as a
# string so a checkout name ending in a newline is not cut by a second command substitution.
HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
ROOT=${HERE%/*}
# The annotations are printed through the one escaping helper (scripts/gh-annotation.sh, #1541).
# shellcheck source=scripts/gh-annotation.sh
source "$HERE/gh-annotation.sh" || exit 2

case "${1:-}" in
-h | --help)
  sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
  ;;
esac

# THE SCOPE. Every script the skills and the toolbox carry, not the one file this guard was
# written for. The trap is a property of jq, not of pr-review.sh: a bare `capture` in any of
# these fails the same silent way, and a default that reads one file certifies two dozen others
# it never opened -- the summary line says "every capture(" either way. The two globs restate the
# lint job's file list, which since ludics-lite#221 is spelled once in scripts/preflight.sh and
# readable as `preflight.sh globs`, less ship-pr/hooks, whose shell shells out to no jq today;
# add it here the day it does. That this sweep restates the list rather than reading it is
# ludics-lite#246, where the omission is recorded as drift rather than as a decision.
#
# Two files are excluded, named one path at a time. Both deliberately carry strings that READ as
# jq source and are not: this guard's grammar comments above quote the shapes it refuses, and
# scripts/test-check-jq-shapes.sh writes a scratch probe per shape as a heredoc. Scanning either
# reports the documentation of the rule as a violation of it. The list is explicit rather than a
# glob (`*check-jq*`, `*/test-*.sh`) on purpose: a glob also covers files nobody has written
# yet, and a real `capture` in some future suite is exactly what widening the scope is for.
EXCLUDED=(
  scripts/check-jq-shapes.sh
  scripts/test-check-jq-shapes.sh
)

if [ "$#" -gt 0 ]; then
  # An explicit argument is scanned whatever its name. The exclusions are about what the
  # unattended default reads, not a claim that those files cannot be looked at -- the fixtures
  # below run the guard on scratch files and on an old revision of pr-review.sh by path.
  files=("$@")
else
  files=()
  for f in "$ROOT"/*/scripts/*.sh "$ROOT"/scripts/*.sh; do
    [ -f "$f" ] || continue # an unmatched glob arrives as the pattern itself
    rel=${f#"$ROOT"/}
    excluded=
    for x in "${EXCLUDED[@]}"; do
      if [ "$rel" = "$x" ]; then
        excluded=1
        break
      fi
    done
    [ -n "$excluded" ] || files+=("$f")
  done
  # Every exclusion must name a file that is really there. Renaming the guard or its fixtures is
  # caught loudly on its own (the new name is scanned, and its probe strings refused), but the
  # entry left behind would sit in the list reading as though it still covered something, and
  # the next reader would trust it.
  for x in "${EXCLUDED[@]}"; do
    if [ ! -f "$ROOT/$x" ]; then
      echo "check-jq-shapes.sh: excluded file not found: $x -- the list in $0 is stale" >&2
      exit 2
    fi
  done
  # Fail closed rather than print a clean verdict over nothing: an empty sweep means the globs
  # have stopped describing the checkout, which reads as a pass on every head thereafter. The
  # guard's own helper is swept but not counted: it sits beside the guard in every checkout the
  # guard can run in, so it would keep the sweep non-empty whatever the globs had stopped matching.
  if [ "${#files[@]}" -eq 0 ] ||
    { [ "${#files[@]}" -eq 1 ] && [ "${files[0]}" = "$ROOT/scripts/gh-annotation.sh" ]; }; then
    echo "check-jq-shapes.sh: no scripts matched */scripts/*.sh or scripts/*.sh under $ROOT" >&2
    exit 2
  fi
fi

rc=0
for f in "${files[@]}"; do
  if [ ! -f "$f" ]; then
    echo "check-jq-shapes.sh: no such file: $f" >&2
    exit 2
  fi
  # The annotation's `file=` is resolved by GitHub Actions relative to the workspace root, so an
  # absolute path anchors the refusal to nothing and it shows up as a bare log line rather than a
  # comment on the offending line of the diff. The path is still READ absolute -- the guard is
  # invoked from any cwd -- and only what is printed is made repo-relative. An explicitly passed
  # file outside the checkout has no relative spelling and keeps the path it was given.
  # The awk program prints a `<line><TAB><reason>` record per refusal and never sees the path:
  # gh_error_lines writes the annotation, escaped (#1541).
  display=$f
  case "$f" in "$ROOT"/*) display=${f#"$ROOT"/} ;; esac
  awk '
    # How many `capture` calls <s> holds. jq allows whitespace between a filter name and its
    # argument list, so `capture ("x")` is the same call; and the leading non-word character
    # keeps a name that merely ENDS in capture (an awk `safe_capture(`, say) out of the count.
    function captures_in(s,   q, c) {
      q = 0; c = 0
      while (match(substr(s, q + 1), /(^|[^A-Za-z0-9_])capture[ \t]*\(/) > 0) {
        c++
        q = q + RSTART + RLENGTH - 1
      }
      return c
    }
    # Is the capture at <pos> in <txt> inside a collection of its OWN, read back with
    # first/last? Returns 1 yes, 0 no wrapper (or no readback), 2 a wrapper it shares with
    # another capture. Its own, in both senses: the brackets are found from this occurrence, so
    # a safe capture elsewhere in the expression vouches for nothing, and a wrapper holding two
    # captures isolates neither — `[ ("a" | capture("a")), ("x" | capture("b")) ] | first`
    # returns the first match and discards the miss of the second capture in silence.
    function safe_capture(txt, pos,   i, ch, open, depth, j, rest, inner) {
      open = 0
      for (i = pos - 1; i >= 1; i--) {
        ch = substr(txt, i, 1)
        if (ch == "]") return 0        # a closed collection, not the one this capture is in
        if (ch == "[") { open = i; break }
      }
      if (open == 0) return 0
      depth = 0
      for (j = open; j <= length(txt); j++) {
        ch = substr(txt, j, 1)
        if (ch == "[") depth++
        else if (ch == "]") { depth--; if (depth == 0) break }
      }
      if (depth != 0) return 0         # unbalanced: refuse rather than guess
      rest = substr(txt, j + 1)
      # `first`/`last` with no argument list. `first(f)` and `last(f)` are different filters —
      # they return an output of f, so `[capture("x")] | first(1)` answers 1 on a miss and hides
      # it exactly as an unwrapped capture would (round 4).
      if (rest !~ /^[ \t]*\|[ \t]*(first|last)([^A-Za-z0-9_(]|$)/) return 0
      inner = substr(txt, open + 1, j - open - 1)
      if (captures_in(inner) != 1) return 2
      # The capture must be what the collection HOLDS, not one of the things it holds: `[1,
      # capture("x")] | first` answers 1 on a miss, so the null the wrapper is there to produce
      # never appears (round 4). Approximated by a comma at the depth of the wrapper itself,
      # which is how a second element is spelled; every safe site here has none.
      depth = 0
      for (j = 1; j <= length(inner); j++) {
        ch = substr(inner, j, 1)
        if (ch == "[" || ch == "(" || ch == "{") depth++
        else if (ch == "]" || ch == ")" || ch == "}") depth--
        else if (ch == "," && depth == 0) return 3
      }
      return 1
    }
    # Comments removed, with enough quote state to know one when it sees it. A `#` opens a
    # comment where a shell or a jq reader would see one: at the start of a word, outside a
    # string. Without this, comment TEXT was read as code, and two of them fabricated the
    # wrapper a bare capture was missing (`.[] # [` … `| capture("x") # ] | first`, round 3).
    #
    # The states are shell code, a shell single-quoted run (which in this file is where a jq
    # program lives), a shell double-quoted string, and a jq string inside that program. A
    # comment ends the line and leaves the state as it was, which is what a comment does.
    # Where the state machine is wrong — a single-quoted shell string that is not a jq program
    # and carries a ` #` of its own — the line is truncated, and a truncation unbalances
    # brackets and REFUSES. That is the direction to be wrong in.
    function strip(s,   out, i, ch) {
      out = ""
      i = 1
      while (i <= length(s)) {
        ch = substr(s, i, 1)
        # Inside a jq program EVERY unquoted `#` opens a comment, token boundary or not
        # (`"y"#[` is a comment, round 4). In shell code a `#` opens one only at the start of a
        # word, which is what keeps `${var#x}` and `$#` whole.
        if (ch == "#" && mode == 1) return out
        if (ch == "#" && mode == 0 &&
            (out == "" || substr(out, length(out), 1) ~ /[ \t]/)) return out
        if (mode == 0) {
          if (ch == "\\") { out = out ch substr(s, i + 1, 1); i += 2; continue }
          if (ch == "'"'"'") mode = 1
          else if (ch == "\"") mode = 2
        } else if (mode == 1) {
          if (ch == "'"'"'") mode = 0
          else if (ch == "\"") mode = 3
        } else {
          if (ch == "\\") { out = out ch substr(s, i + 1, 1); i += 2; continue }
          if (ch == "\"") mode = (mode == 3 ? 1 : 0)
        }
        out = out ch
        i++
      }
      return out
    }
    # A refusal: the record gh_error_lines turns into the annotation.
    function refuse(line, why) {
      printf "%d\t%s\n", line, why
      bad = 1
    }
    function flush(   i, txt, p, cpos, verdict, why) {
      if (n == 0) return
      txt = ""
      for (i = 1; i <= n; i++) txt = txt (i > 1 ? " " : "") buf[i]
      # jq accepts a newline between a filter name and its argument list, so a `capture` left
      # dangling at the end of an expression is a call whose arguments this scanner will never
      # see — `capture` on one line and `("x")` on the next read as a clean file (round 3).
      # Refused rather than followed: the grammar below is line-shaped, and a call written
      # across the break is asking the guard for something it does not do.
      if (txt ~ /(^|[^A-Za-z0-9_])capture[ \t]*$/) {
        refuse(start, "a `capture` whose argument list is not on the same logical expression: this guard is line-shaped and cannot follow the call across the break, so it cannot certify the wrapper either — put the call and its `[...]` together")
        n = 0
        return
      }
      p = 0
      while (match(substr(txt, p + 1), /(^|[^A-Za-z0-9_])capture[ \t]*\(/) > 0) {
        # RSTART is the match, which begins one character early unless the capture opens the
        # text; both are recomputed before safe_capture, which uses match() itself.
        cpos = p + RSTART + (substr(txt, p + RSTART, 1) == "c" ? 0 : 1)
        p = p + RSTART + RLENGTH - 1
        verdict = safe_capture(txt, cpos)
        if (verdict == 1) continue
        if (verdict == 2)
          why = "a `capture(` sharing its `[...]` with another one: the collection is read back with `first`, so only the FIRST match survives and a miss by the other capture is discarded in silence — give each capture a wrapper of its own"
        else if (verdict == 3)
          why = "a `capture(` that is not the only thing its `[...]` holds: another element answers `first` when the capture misses, so the null the wrapper exists to produce never appears — wrap the capture alone"
        else {
          why = "a `capture(` that is not `[capture(...)] | first` (or `| last`): an unmatched capture yields NOTHING, which deletes the expression around it instead of defaulting"
          if (txt ~ /test[ \t]*\(/)
            why = why " — and this expression also carries a `test(`, the ludics-lite#104 shape: a guard pattern and a near-identical re-matching pattern that must agree forever, with nothing to notice the day they stop"
        }
        refuse(start, why)
        break                          # one refusal per expression; the rest read the same
      }
      n = 0
    }
    {
      line = strip($0)
      sub(/^[ \t]+/, "", line)
      sub(/[ \t]+$/, "", line)
      if (line == "") { flush(); next }   # a comment or a blank line ends the expression
      if (line !~ /^\|/) flush()
      if (n == 0) start = NR
      buf[++n] = line
    }
    END { flush(); exit bad ? 1 : 0 }
  ' "$f" | gh_error_lines "$display" || rc=1
done

if [ "$rc" -ne 0 ]; then
  echo "check-jq-shapes.sh: refused; the safe shape is \`[capture(...)] | first\` (check-jq-shapes.sh --help; ship-pr/scripts/pr-review-api-contract.sh's \`dated\` is one)" >&2
  exit 1
fi
echo "check-jq-shapes.sh: every capture( is bracketed and read back (${#files[@]} file(s))"

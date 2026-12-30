"""pr-review.sh's hand-kept copies of ``lib/ludics/prreview``'s tables, checked against the Python
(from the #1777 and #1773 hand-backs). Both drifts this pins were real bugs a review caught by luck:
``scan`` joined main's dispatch but not the ``-C`` refusal, so ``-C <dir> scan <file>`` read the
caller's file and exited 0 (#390); and the shell refused ``SHIP_PR_MERGE_SLOT_WAIT=0000000600``
while ``knobs.positive_seconds`` read it as 600 (#1724).

THE BOUNDARY, as a fail-closed allowlist. From pr-review.sh this reads exactly these, each by a
pattern that must match (a shape it cannot find fails the suite rather than passing on nothing):
  - main's dispatch: the one ``case`` arm inside ``main()`` whose next line is ``py_usage "$@"``,
    its ``|``-joined words;
  - ``CHECKOUT_VERBS="..."``, its one top-level assignment;
  - the ``cmd_<name>() { py_forward call <verb> "$@"; }`` stubs, one per line, the call either
    bare or in a subshell, ``(py_forward call <verb> "$@");``;
  - ``py_native_args``'s case patterns, through test_prreview_pathargs.py's ``table()`` (its rows'
    verbs and its ``<verb>:*`` positional rows);
  - ``py_usage``, as a CLOSED grammar (``_USAGE_HEAD``/``_USAGE_ARM``/``_USAGE_TAIL``): its literal
    ``local sub="${1:-}"``, ``shift`` and ``case "$sub" in`` lines, then only arm lines of exactly
    ``  <verb>) : "${1:?<text>}" ;;`` with ``<text>`` holding no ``}`` and no backslash, then
    ``esac``. Any other nonblank line fails the suite, named; the arms are kept in order, and a verb
    with two arms fails (bash takes the first);
  - ``PY_FORWARD_VARS=( ... )``, its ``<shell variable>=<environment name>`` pairs.
From ``prreview/__main__.py`` it reads ``PORTED``, ``INTERNAL`` and ``CHECKOUT_VERBS`` as imported,
and the string patterns of ``_run``'s ``match`` by AST, with the one ``from ludics.prreview import
<reader>`` each case makes; from every ``prreview`` module, by AST, the calls ``cli.exit_with(1,
"1: usage: ...")`` with both arguments literal, keyed by the module that makes them. The usage
comparison is per reader: each py_usage verb's reader must make exactly that one refusal, and no
other module any. A usage refusal spelled any other way (a computed text, a helper) is not read.
Not read: main's own usage message (a partial list on purpose), what each subcommand does with its arguments (py_native_args's options are
test_prreview_pathargs.py's), and the shell's knob ``case`` statements as text: the knobs are
compared by behaviour, the sourced shell against the Python validators, so how either side spells
its check is free.

THE KNOB MATRIX. Every environment name the caller may set that pr-review.sh resolves at source time
(each ``PY_FORWARD_VARS`` pair, by the caller's name: ``KNOBS`` classifies every one, and a pair
it does not name fails the suite) is set, alone, to each of ``VALUES`` and given to (a) bash
sourcing pr-review.sh and (b) the Python validators a forwarded run reaches (``load_config``,
``knobs.poll_caps``, ``load_gate_config``, ``knobs.review_clocks``, and ``budget.budget_dir`` for the
one caller's knob none of those reads). Both must accept or both refuse,
a refusal being exit 2 with the same ``pr-review.sh: <message>`` on both sides. On an accepted value,
the Python reading of what the shell FORWARDS must equal its reading of the caller's environment:
the shell derives a value of its own (``STALL`` from ``GRACE``), and a derivation that reads the
number differently from the Python (octal, a wrapped product) passes every accept/refuse check.
"""

import ast
import os
import re
import subprocess
import unittest
from collections.abc import Mapping
from pathlib import Path

# Run by path, the module still clears the caller's GIT_* through the package first (#1437, #1538).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import cli
from ludics.prreview import __main__ as prmain
from ludics.prreview import budget, knobs
from ludics.prreview.core import load_config
from ludics.prreview.gate import load_gate_config
from ludics.tests import test_prreview_pathargs as pathargs

ROOT = Path(__file__).resolve().parents[3]
PR_REVIEW_SH = ROOT / "ship-pr" / "scripts" / "pr-review.sh"
PRREVIEW = ROOT / "lib" / "ludics" / "prreview"
MAIN_PY = PRREVIEW / "__main__.py"
SHELL = PR_REVIEW_SH.read_text(encoding="utf-8")


def _function_body(name: str) -> str:
    """The lines of a top-level shell function ``name() {`` up to its closing ``}`` line."""
    found = re.search(rf"^{re.escape(name)}\(\) \{{.*?\n(.*?)^\}}$", SHELL, re.S | re.M)
    if found is None:
        raise AssertionError(f"pr-review.sh: no top-level function {name}() found")
    return found.group(1)


_ARM = re.compile(r"^\s*([a-z][a-z-]*(?:\s*\|\s*[a-z][a-z-]*)*)\)\s*$")


def dispatch_words() -> list[str]:
    """main's dispatch arm: the case arm whose next line is ``py_usage "$@"``."""
    lines = _function_body("main").splitlines()
    arms = [m.group(1) for i, line in enumerate(lines[:-1])
            if (m := _ARM.match(line)) and lines[i + 1].strip() == 'py_usage "$@"']
    if len(arms) != 1:
        raise AssertionError(f"pr-review.sh main(): expected one dispatch arm before py_usage, found {len(arms)}")
    return [w.strip() for w in arms[0].split("|")]


def shell_checkout_verbs() -> list[str]:
    found = re.findall(r'^CHECKOUT_VERBS="([^"]*)"$', SHELL, re.M)
    if len(found) != 1:
        raise AssertionError(f"pr-review.sh: expected one CHECKOUT_VERBS assignment, found {len(found)}")
    return found[0].split()


_STUB = re.compile(r'^cmd_([a-z_]+)\(\) \{ (?:py_forward call ([a-z-]+) "\$@"|\(py_forward call ([a-z-]+) "\$@"\)); \}$', re.M)


def stubs() -> list[tuple[str, str]]:
    found = [(name, plain or sub) for name, plain, sub in _STUB.findall(SHELL)]
    if not found:
        raise AssertionError("pr-review.sh: no cmd_<name> stubs found")
    return found


# py_usage's body, a closed grammar: these literal lines, then ``case "$sub" in``, then only arm
# lines of exactly ``_USAGE_ARM``'s form, then ``esac``. Any other nonblank line fails, named.
_USAGE_HEAD = ('  local sub="${1:-}"', "  shift", '  case "$sub" in')
_USAGE_TAIL = "  esac"
_USAGE_ARM = re.compile(r'  ([a-z][a-z-]*)\) : "\$\{1:\?([^}\\]*)\}" ;;')


def usage_arms() -> list[tuple[str, str]]:
    """py_usage's arms, in order: (verb, refusal text). Every nonblank line of the function must be
    one of ``_USAGE_HEAD``, an arm matching ``_USAGE_ARM`` in full (its text holding no ``}`` and no
    backslash), or the closing ``_USAGE_TAIL``, in that order; anything else fails, naming the line,
    so no arm is ever skipped. A list, not a dict: bash takes a verb's FIRST arm, so a duplicate is
    the test's to refuse, not to fold."""
    lines = [line for line in _function_body("py_usage").splitlines() if line.strip()]
    head, rest = tuple(lines[: len(_USAGE_HEAD)]), lines[len(_USAGE_HEAD):]
    if head != _USAGE_HEAD or not rest or rest[-1] != _USAGE_TAIL:
        raise AssertionError(f"pr-review.sh py_usage: not {_USAGE_HEAD} ... {_USAGE_TAIL!r}: {lines}")
    arms: list[tuple[str, str]] = []
    for line in rest[:-1]:
        arm = _USAGE_ARM.fullmatch(line)
        if arm is None:
            raise AssertionError(f"pr-review.sh py_usage: a line outside the closed grammar: {line!r}")
        arms.append((arm.group(1), arm.group(2)))
    if not arms:
        raise AssertionError("pr-review.sh py_usage: no arms found")
    return arms


def reader_modules() -> dict[str, str]:
    """Each verb of ``_run``'s ``match`` -> the module its case imports (``from ludics.prreview import
    <module>``): the reader that serves it, known without reading any message."""
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run")
    match = next(n for n in ast.walk(run) if isinstance(n, ast.Match))
    readers: dict[str, str] = {}
    for case in match.cases:
        pattern = case.pattern
        if not (isinstance(pattern, ast.MatchValue) and isinstance(pattern.value, ast.Constant)
                and isinstance(pattern.value.value, str)):
            continue
        imports = [alias.name for stmt in case.body if isinstance(stmt, ast.ImportFrom)
                   and stmt.module == "ludics.prreview" for alias in stmt.names]
        if len(imports) != 1:
            raise AssertionError(f"__main__.py _run: case {pattern.value.value!r} imports {imports}, not one reader")
        readers[pattern.value.value] = imports[0]
    return readers


def python_usage_texts() -> dict[str, list[str]]:
    """Each prreview module -> the usage refusals it makes, ``cli.exit_with(1, "1: usage: ...")`` with
    both arguments literal, without the ``1: `` bash's ``${1:?}`` prints before the text. Keyed by
    the module that makes them, never by the text's own words."""
    texts: dict[str, list[str]] = {}
    for module in sorted(PRREVIEW.glob("*.py")):
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "exit_with" and len(node.args) == 2
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == 1
                    and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)
                    and node.args[1].value.startswith("1: usage: ")):
                texts.setdefault(module.stem, []).append(node.args[1].value[len("1: "):])
    return texts


def forward_pairs() -> list[tuple[str, str]]:
    found = re.search(r"^PY_FORWARD_VARS=\((.*?)\)$", SHELL, re.S | re.M)
    if found is None:
        raise AssertionError("pr-review.sh: no PY_FORWARD_VARS=( ... ) found")
    pairs = [tuple(word.split("=", 1)) for word in found.group(1).split()]
    if not pairs or any(len(p) != 2 for p in pairs):
        raise AssertionError(f"pr-review.sh PY_FORWARD_VARS: not all <var>=<name> pairs: {found.group(1)!r}")
    return [(p[0], p[1]) for p in pairs]


def python_match_cases() -> list[str]:
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run")
    match = next(n for n in ast.walk(run) if isinstance(n, ast.Match))
    words: list[str] = []
    for case in match.cases:
        pattern = case.pattern
        if isinstance(pattern, ast.MatchValue) and isinstance(pattern.value, ast.Constant):
            value = pattern.value.value
            if isinstance(value, str):
                words.append(value)
    return words


class VerbListTest(unittest.TestCase):
    def test_main_dispatches_exactly_the_ported_verbs(self) -> None:
        words = dispatch_words()
        self.assertEqual(len(words), len(set(words)), f"a verb twice in main's dispatch: {words}")
        self.assertEqual(sorted(words), sorted(set(prmain.PORTED) - set(prmain.INTERNAL)),
                         "pr-review.sh main's dispatch against __main__.py's PORTED minus INTERNAL")
        self.assertFalse(set(prmain.INTERNAL) & set(prmain.PORTED), "an INTERNAL entry point is also PORTED")

    def test_the_python_dispatch_serves_every_listed_verb(self) -> None:
        cases = python_match_cases()
        self.assertEqual(sorted(cases), sorted(set(prmain.PORTED) | set(prmain.INTERNAL)),
                         "__main__.py _run's cases against PORTED and INTERNAL")

    def test_one_stub_per_dispatched_verb(self) -> None:
        found = stubs()
        for name, verb in found:
            self.assertEqual(name, verb.replace("-", "_"), f"cmd_{name} forwards {verb}")
        self.assertEqual(sorted(v for _, v in found), sorted(dispatch_words()), "the cmd_<name> stubs")

    def test_checkout_verbs_agree(self) -> None:
        self.assertEqual(shell_checkout_verbs(), list(prmain.CHECKOUT_VERBS))
        self.assertLessEqual(set(prmain.CHECKOUT_VERBS), set(dispatch_words()))

    def test_py_native_args_names_dispatched_verbs_and_converts_each_positional_path(self) -> None:
        rows = pathargs.table()
        self.assertLessEqual({sub for sub, _ in rows}, set(dispatch_words()),
                             "py_native_args names a verb main does not dispatch")
        # The options are test_prreview_pathargs.py's; the positional paths it leaves out are here:
        # each POSITIONAL verb's catch-all row, and no other verb's.
        self.assertEqual(sorted(sub for sub, word in rows if word == "*"), sorted(pathargs.POSITIONAL),
                         "py_native_args's <verb>:* rows against the verbs whose path is a positional word")

    def test_py_usage_refuses_as_the_python_readers_do(self) -> None:
        arms = usage_arms()
        verbs = [verb for verb, _ in arms]
        self.assertEqual(len(verbs), len(set(verbs)), f"a verb with two py_usage arms (bash takes the first): {verbs}")
        self.assertLessEqual(set(verbs), set(dispatch_words()), "py_usage names a verb main does not dispatch")
        readers = reader_modules()
        shell = {readers[verb]: [text] for verb, text in arms}
        self.assertEqual(shell, python_usage_texts(),
                         "py_usage's arms, by the reader each verb dispatches to, against that reader's"
                         " cli.exit_with(1, \"1: usage: ...\")")

    def test_a_leading_C_is_refused_alike_for_every_other_verb(self) -> None:
        """The #390 drift, by behaviour: every dispatched verb outside CHECKOUT_VERBS refuses a
        leading ``-C`` on both sides, with the same message, before reading anything."""
        env = _clean_env()
        for verb in sorted(set(dispatch_words()) - set(prmain.CHECKOUT_VERBS)):
            with self.subTest(verb=verb):
                done = subprocess.run(["bash", str(PR_REVIEW_SH), "-C", "/nonexistent", verb, "x"],
                                      env=env, capture_output=True, text=True, timeout=60)
                with self.assertRaises(cli.Exit) as caught:
                    prmain.leading_options(["-C", "/nonexistent", verb, "x"])
                self.assertEqual((done.returncode, done.stderr.strip()),
                                 (caught.exception.rc, f"pr-review.sh: {caught.exception.message}"))


# The caller's environment names PY_FORWARD_VARS reaches, by forward name. "checked": the shell
# validates it when sourced and a Python validator does too; "free": neither refuses any value;
# "private": no caller sets it (the shell sets it, and the forward alone carries it), so it is
# not part of the matrix. The caller's own name is given where the forward renames it.
KNOBS: Mapping[str, tuple[str, str]] = {
    "REPO": ("free", "REPO"),
    "LUDICS_PR_REPO_FLAG": ("private", ""),
    "LUDICS_PR_REPO_WORD": ("private", ""),
    "REVIEWER": ("free", "REVIEWER"),
    "SHIP_PR_ROUND_THRESHOLD": ("checked", "SHIP_PR_ROUND_THRESHOLD"),
    "SHIP_PR_ROUND_GAP": ("checked", "SHIP_PR_ROUND_GAP"),
    "SHIP_PR_API_ATTEMPTS": ("checked", "SHIP_PR_API_ATTEMPTS"),
    "SHIP_PR_API_BACKOFF": ("checked", "SHIP_PR_API_BACKOFF"),
    "SHIP_PR_REVIEW_GRACE": ("checked", "SHIP_PR_REVIEW_GRACE"),
    "SHIP_PR_REVIEW_STALL": ("checked", "SHIP_PR_REVIEW_STALL"),
    "SHIP_PR_STALE_BASE": ("checked", "SHIP_PR_STALE_BASE"),
    "SHIP_PR_CHECKS_INTERVAL": ("checked", "SHIP_PR_CHECKS_INTERVAL"),
    "SHIP_PR_CHECKS_WAIT": ("checked", "SHIP_PR_CHECKS_WAIT"),
    "SHIP_PR_CHECKS_HEARTBEAT": ("checked", "SHIP_PR_CHECKS_HEARTBEAT"),
    "SHIP_PR_BASE_ABSENT_GRACE": ("checked", "SHIP_PR_BASE_ABSENT_GRACE"),
    "SHIP_PR_NEVER_STARTED": ("checked", "SHIP_PR_NEVER_STARTED"),
    "SHIP_PR_MERGE_SLOT_WAIT": ("checked", "SHIP_PR_MERGE_SLOT_WAIT"),
    "LUDICS_BUILD_ADVISORY": ("free", "SHIP_PR_ADVISORY_CHECKS"),
    "LUDICS_PR_ADVISORY_FROM_ENV": ("private", ""),
    "LUDICS_PR_ADVISORY_SETTLE": ("private", ""),
    "LUDICS_PR_CONTENTS_DIR_CAP": ("private", ""),
    "LUDICS_PR_IGNORE_MAX_COMMITS": ("free", "LUDICS_PR_IGNORE_MAX_COMMITS"),
    "LUDICS_THREADS_PAGE_CAP": ("private", ""),
    "SHIP_PR_REVIEW_POLL_CAP": ("checked", "SHIP_PR_REVIEW_POLL_CAP"),
    "SHIP_PR_BUILD_POLL_CAP": ("checked", "SHIP_PR_BUILD_POLL_CAP"),
    "LUDICS_PR_BUDGET_DIR": ("free", "SHIP_PR_STATE_DIR"),
}

_INTMAX = str(knobs.INTMAX)
_GRACE_MAX = (2 * knobs.INTMAX + 1) // 3  # the largest g with g * 3 // 2 <= INTMAX
VALUES = (
    "", "0", "00", "1", "600", "0600", "0000000600", "09", "86400", "86401", "off", "OFF",
    "600s", "10m", "1.5", "-1", "+5", " 600", "600 ", "600\n", "x",
    _INTMAX, str(knobs.INTMAX + 1), "0" + _INTMAX, "9" * 30,
    # Where half again the grace passes bash's integer: the largest grace whose stall fits, its
    # neighbour below, and the first whose stall does not.
    str(_GRACE_MAX - 1), str(_GRACE_MAX), str(_GRACE_MAX + 1),
)


def _clean_env() -> dict[str, str]:
    names = {caller for _, caller in KNOBS.values() if caller} | set(KNOBS)
    return {k: v for k, v in os.environ.items()
            if k not in names and not k.startswith(("SHIP_PR_", "LUDICS_"))}


_SOURCE = r'''
. "$1" >/dev/null || exit
for pair in "${PY_FORWARD_VARS[@]}"; do
  name=${pair%%=*}
  printf '%s=%s\0' "${pair#*=}" "${!name-}"
done
'''


def shell_source(env: Mapping[str, str]) -> tuple[int, str, dict[str, str]]:
    """Bash sourcing pr-review.sh under ``env``: its status, its stderr, and the environment its
    forward would hand the Python."""
    done = subprocess.run(["bash", "-c", _SOURCE, "_", str(PR_REVIEW_SH)],
                          env={**env, "SHIP_PR_TEST_SOURCE_ONLY": "1"}, capture_output=True, timeout=60)
    forwarded: dict[str, str] = {}
    if done.returncode == 0:
        for item in done.stdout.decode().split("\0")[:-1]:
            name, _, value = item.partition("=")
            forwarded[name] = value
    return done.returncode, done.stderr.decode(errors="replace"), forwarded


def python_read(env: Mapping[str, str]) -> tuple[object, ...]:
    """What the validators a forwarded run reaches make of ``env``, and the budget's directory;
    raises cli.Exit on a refusal."""
    return (load_config(env), knobs.poll_caps(env), load_gate_config(env), knobs.review_clocks(env),
            budget.budget_dir(env))


def source_only(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` as the sourced shell reads it: source-only mode names no budget directory unless
    SHIP_PR_STATE_DIR does (pr-review.sh), so no fixture suite reads this host's real hold."""
    return {**env} if env.get("SHIP_PR_STATE_DIR", "") else {**env, budget.ENV_BUDGET_DIR: ""}


class KnobParityTest(unittest.TestCase):
    def test_every_forwarded_name_is_classified(self) -> None:
        forwards = [name for _, name in forward_pairs()]
        self.assertEqual(sorted(forwards), sorted(KNOBS), "PY_FORWARD_VARS against KNOBS")

    def test_the_shell_and_the_python_accept_and_refuse_alike(self) -> None:
        base = _clean_env()
        callers = sorted({caller for kind, caller in KNOBS.values() if kind != "private"})
        for caller in callers:
            for value in VALUES:
                with self.subTest(knob=caller, value=value):
                    env = {**base, caller: value}
                    rc, stderr, forwarded = shell_source(env)
                    try:
                        direct = python_read(source_only(env))
                    except cli.Exit as refused:
                        self.assertEqual(refused.rc, 2)
                        self.assertEqual((rc, stderr.strip()), (2, f"pr-review.sh: {refused.message}"),
                                         "the Python refuses it: the sourced shell must, alike")
                        continue
                    self.assertEqual((rc, stderr), (0, ""), "the Python accepts it: the sourced shell must")
                    self.assertEqual(python_read({**base, **forwarded}), direct,
                                     "the Python reads the shell's forward as it reads the caller's environment")


if __name__ == "__main__":
    unittest.main()

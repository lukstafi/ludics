"""``fleetworker/farargs.py``: THE NAMED ARGUMENTS of the far-side bash scripts (ludics#940), and what each
script of farside.py, leg.py and tiprun.py does with the names it declares."""

import re
import shutil
import subprocess
import unittest

import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics.fleetworker import farside, leg, tiprun
from ludics.fleetworker.farargs import NAMED_ARGS, NamedArgs
from ludics.tests.farwords import sent, words
from ludics.tests.test_bash_fragments import BASHES, HEREDOC

PLAIN = NamedArgs("plain", "co n")
WITH_REST = NamedArgs("with-rest", "co n", rest=True)

# Each script's declaration, with every text that takes it (STATUS's three run one after another): the gate's own two
# programs, which LEG holds as quoted words, are not LEG's lines.
TEXTS = {f"{module.__name__.rpartition('.')[2]}.{name}": (args, {key: text.replace(leg.GATE, "") for key, text in vars(module).items()
                                                                if key.isupper() and isinstance(text, str) and args.take in text})
         for module in (farside, leg, tiprun) for name, args in vars(module).items() if isinstance(args, NamedArgs)}
# What the near side puts before each script: the prelude, and these.
BEFORE = {"farside.PREFLIGHT_ARGS": farside.FRESHNESS + farside.GHPROBE + farside.FLEET_PYTHON, "farside.REFRESH_ARGS": farside.FRESHNESS,
          "farside.LAUNCH_ARGS": farside.GHPROBE, "farside.UNSTICK_ARGS": farside.GHPROBE, "farside.ATTACH_ARGS": farside.VERDICT,
          "farside.CLOSE_ARGS": farside.VERDICT}
# Run on their own, with nothing before them.
ALONE = {"farside.PROBE_ARGS", "leg.GATE_ARGS", "leg.RUNS_ARGS"}

# The arguments a script assigns again, each on purpose: a path expanded or resolved, a default for an empty
# one, a count that its loop runs down. Any other assignment of an argument's name is another value under it.
ASSIGNED_AGAIN = {
    "farside.PREFLIGHT_ARGS": {"cross"},  # none to probe without an ssh client
    "farside.LAUNCH_FETCH_ARGS": {"repo"},
    "farside.LAUNCH_ARGS": {"cwd", "repo", "sid"},  # sid: the CLI's own, for a worker that names its session itself
    "farside.UNSTICK_ARGS": {"kill"},  # an orphaned CLI is resumed as --kill resumes one
    "leg.LEG_ARGS": {"co", "wt", "min_free", "nwrap", "nnest"},
    "leg.RUNS_ARGS": {"nnest"},
    "tiprun.FAR_ARGS": {"runs", "fw", "min_free"},
}
FUNCTION = re.compile(r"^\w+\(\) [{(](?:[^\n]*[})]|.*?^[})])(?: [^\n]*)?$", re.M | re.S)
LOCAL = re.compile(r"\blocal (?:-a )?([^;\n]*)")


def script_of(args: NamedArgs, text: str) -> str:
    """The one script in ``text`` that takes ``args``: a quoted heredoc's body where that takes them, else
    ``text`` without its heredocs' bodies."""
    bodies = [body for _, _, body in HEREDOC.findall(text)]
    return next((body for body in bodies if args.take in body), HEREDOC.sub("\n", text))


def assigns(text: str, name: str) -> bool:
    """Whether a line of ``text`` gives the variable ``name`` a value: an assignment where a word can start (not
    ``name="$name"``, which hands it on; ``ps``'s ``pid=,`` and a pattern ``token=?*`` are none), ``for``, or
    ``read``. A line that prints is not read."""
    lines = [line for line in text.split("\n") if not re.match(r"\s*(#|echo |printf |say |refuse )", line)]
    found = re.compile(rf'(?:^|(?<=[\s;(])){name}\+?=(?!"?\${name}\b)(?![,?])|\bfor {name} in\b|\bread (?:-\w+ )*(?:\w+ )*{name}\b', re.M)
    return bool(found.search("\n".join(lines)))


def assigned_again(args: NamedArgs, text: str, before: str = "") -> set[str]:
    """The arguments that the script, or a function of it or of ``before`` with no ``local`` of that name, assigns."""
    script = HEREDOC.sub("\n", before) + script_of(args, text).replace(args.take, "\n")
    out = {name for name in args.names if assigns(FUNCTION.sub("", script), name)}
    for body in (match.group(0) for match in FUNCTION.finditer(script)):
        local = set(re.findall(r"(?:^|\s)([a-z_]\w*)", " ".join(LOCAL.findall(body))))
        inner = LOCAL.sub("", body)
        out |= {name for name in args.names if name not in local and assigns(inner, name)}
    return out


class NamedArguments(unittest.TestCase):
    def take(self, args: NamedArgs, argv: list[str], show: str = 'printf "%s\\0" "$co" "$n" "$@"', before: str = "") -> subprocess.CompletedProcess[bytes]:
        """A script that takes ``args`` and prints them, under each bash of this box, which must agree."""
        done = [subprocess.run([bash, "-s", "--", *argv], input=("set -uo pipefail\nBOX=box\n" + NAMED_ARGS + before + args.take + show).encode(),
                               env={"PATH": "/usr/bin:/bin", "n": "the caller's"}, capture_output=True, check=False) for bash in BASHES]
        self.assertEqual(len({(d.returncode, d.stdout, d.stderr) for d in done}), 1, done)
        return done[0]

    def test_a_value_arrives_as_it_was_whatever_the_order(self) -> None:
        for value in ("", " ", "two  words", "it's \"q\"", "a\nb\n", "\n", "k=v=w", "=", "--", "-n", "*", "~/x", "$(id) `id` $HOME", "a\\n\\",
                      "caf\u00e9", "\x01\x7f", "co=x n=y"):
            for argv in (words(WITH_REST, "--", "", "co=late", co=value, n="1"), [f"n={1}", f"co={value}", "--", "--", "", "co=late"]):
                with self.subTest(value=value):
                    done = self.take(WITH_REST, argv)
                    self.assertEqual((done.returncode, done.stderr), (0, b""))
                    self.assertEqual(done.stdout.decode(), "\0".join([value, "1", "--", "", "co=late", ""]))
        self.assertEqual(self.take(PLAIN, words(PLAIN, co="c"), 'printf "%s|%s" "$co" "$n"').stdout, b"c|", "over the environment's")
        self.assertEqual(self.take(WITH_REST, words(WITH_REST, co="c"), 'printf "%s" "$#"').stdout, b"0")

    def test_the_parser_sets_no_variable_but_the_arguments(self) -> None:
        """An argument of any name is the script's, and what the caller exports reaches the runner as it was."""
        for args, rest in ((PLAIN, []), (WITH_REST, ["x", "y"])):
            show = 'after=$(compgen -v | sort)\ndiff <(printf "%s" "$before") <(printf "%s" "$after") | grep "^[<>]" | grep -v "BASH\\|PIPESTATUS\\|LINENO\\|_$"\ntrue\n'
            with self.subTest(script=args.script):
                done = self.take(args, words(args, *rest, co="c", n="1"), show, before="before= after=\nco=0 n=0\nbefore=$(compgen -v | sort)\n")
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))
        kept = NamedArgs("kept", "named_shift", rest=True)
        self.assertEqual(self.take(kept, words(kept, "a", named_shift="keep"), 'printf "%s|%s" "$named_shift" "$*"').stdout, b"keep|a")

    def test_a_missing_unknown_or_repeated_name_ends_the_script_before_its_first_line(self) -> None:
        for args, argv, why in (
                (PLAIN, ["co=secret"], "plain: missing argument n"), (PLAIN, [], "plain: missing argument co"),
                (PLAIN, ["co=secret", "n=1", "wt=secret"], "plain: unknown argument wt"),
                (PLAIN, ["co=secret", "n=1", "co=secret"], "plain: argument co given twice"),
                (PLAIN, ["co=1", "secret"], "plain: word 2 is not <name>=<value>"), (PLAIN, ["=secret"], "plain: word 1 is not <name>=<value>"),
                (PLAIN, ["co n=secret"], "plain: word 1 is not <name>=<value>"),
                (PLAIN, ["_na_want=co", "co=1", "n=1"], "plain: unknown argument _na_want"),
                (PLAIN, ["co=1", "n=1", "--", "secret"], "plain: takes named arguments alone, not --"),
                (WITH_REST, ["co=1", "n=1"], "with-rest: no -- after the named arguments"),
                (WITH_REST, ["co=1", "n=1", "secret", "--"], "with-rest: word 3 is not <name>=<value>"),
                (WITH_REST, ["co=1", "--", "n=1"], "with-rest: missing argument n")):
            with self.subTest(argv=argv):
                done = self.take(args, argv)
                self.assertEqual((done.returncode, done.stdout, done.stderr.decode()), (2, b"", f"FAR SIDE REFUSED box {why}\n"))

    def test_the_near_side_refuses_the_same_names(self) -> None:
        self.assertEqual(sent(WITH_REST.words(n="1", co="a=b") + ["x"]), ({"co": "a=b", "n": "1"}, ["x"]))
        for given in ({"co": "1"}, {"co": "1", "n": "1", "wt": "1"}):
            with self.assertRaises(ValueError):
                PLAIN.words(**given)
        for declared in ("", "co co", "co Wt", "_na_got", "a-b"):
            with self.assertRaises(ValueError):
                NamedArgs("x", declared)


class EveryScript(unittest.TestCase):
    maxDiff = None

    def test_each_script_refuses_a_list_short_of_any_one_argument(self) -> None:
        """The script itself, not its declaration alone: it stops where it takes them, before anything it does."""
        self.assertGreater(len(TEXTS), 20)
        self.assertEqual(set(TEXTS["farside.STATUS_ARGS"][1]), {"STATUS", "STATUS_TREE", "STATUS_SLOTS"})
        for args, key, text in [(args, key, text) for args, texts in TEXTS.values() for key, text in texts.items()]:
            for name in (args.names[0], args.names[-1]):
                with self.subTest(script=key, without=name):
                    argv = [word for word in words(args) if not word.startswith(f"{name}=")]
                    done = subprocess.run([shutil.which("bash") or "bash", "-c", "BOX=box\n" + NAMED_ARGS + script_of(args, text), "x", *argv],
                                          env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
                    self.assertEqual((done.returncode, done.stdout, done.stderr),
                                     (2, "", f"FAR SIDE REFUSED box {args.script}: missing argument {name}\n"))

    def test_no_script_reads_a_position(self) -> None:
        for args, key, text in [(args, key, text) for args, texts in TEXTS.values() for key, text in texts.items()]:
            top = FUNCTION.sub("", script_of(args, text)).replace(args.take, "\n")
            self.assertEqual(re.findall(r'\w+="?\$\{?[0-9]\S*|\bshift [0-9]+', re.sub(r"(?m)^\s+shift 4; exec.*$|^\s*#.*$", "", top)), [], key)

    def every_script_s(self, key: str, args: NamedArgs | None = None) -> set[str]:
        """The arguments assigned again by any script that takes the declaration ``key``, or ``args`` in its place."""
        declared, texts = TEXTS[key]
        args = args or declared
        before = "" if key in ALONE else farside.HELPERS + BEFORE.get(key, "")
        return {name for text in texts.values() for name in assigned_again(args, text.replace(declared.take, args.take), before)}

    def test_no_argument_shares_its_name_with_another_value_of_its_script(self) -> None:
        got = {key: self.every_script_s(key) for key in TEXTS}
        self.assertEqual({key: names for key, names in got.items() if names}, ASSIGNED_AGAIN)

    def test_the_name_that_pr_1720_lost_is_caught(self) -> None:
        """The negative controls: the leg with its record's kind called ``kind``, which the slot plan's answer sets, and an
        argument of the log's that the shorter of its two readers alone sets."""
        lost = NamedArgs("leg", leg.LEG_ARGS.declared.replace("rkind", "kind"), rest=True)
        self.assertIn("kind", assigned_again(lost, leg.LEG.replace(leg.LEG_ARGS.take, lost.take)))
        both = NamedArgs("log-turns", "name sent")
        self.assertEqual(self.every_script_s("farside.LOG_TURNS_ARGS", both), {"sent"})
        self.assertEqual(assigned_again(both, farside.LOG_LAST_RESULT.replace(farside.LOG_TURNS_ARGS.take, both.take)), set())
        helper = "f() {\n  local other\n  co=$1\n}\n"
        self.assertEqual(assigned_again(PLAIN, helper + PLAIN.take), {"co"}, "a helper's too")
        self.assertEqual(assigned_again(PLAIN, helper.replace("other", 'co="$2"') + PLAIN.take + 'x co="$co"\n'), set())


if __name__ == "__main__":
    unittest.main()

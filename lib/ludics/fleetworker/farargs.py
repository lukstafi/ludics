"""THE NAMED ARGUMENTS (ludics#940): how a far-side bash script takes its arguments.

A script that read ``$1``, ``$2``, ... had every later position moved by each argument added, in the script,
in its caller and in every test that ran it, and a list of the wrong length was read shifted, with
no error (bash's ``shift`` past the end shifts nothing). Here each argument is one word, ``<name>=<value>``,
in any order. A script is declared once, as a ``NamedArgs``: its text starts with the declaration's ``take``,
and its caller sends the declaration's ``words``.

  - The value is everything past the first ``=``, as it is: empty, or with spaces, quotes, newlines or more
    ``=``. It becomes the shell variable of that name, unexported unless the environment exports that name.
  - A declaration with ``rest`` lets words of any shape follow (a runner's argv, the CLI's flags): ``--`` ends
    the named ones, and after ``take`` the words past it are ``"$@"``. A counted list among them has its count
    as a named argument (LEG's ``nwrap``). Without ``rest`` there is no ``--``, and no word may follow.
  - A missing, unknown or repeated name, a word that is no ``<name>=<value>``, or a ``--`` missing or not
    declared: ``FAR SIDE REFUSED <box> <script>: <why>`` on stderr, naming no value, and exit 2, before the
    script's first own line. An argument with nothing to say is sent empty, never left out. ``words``
    refuses a missing or unknown name on the near side already.
  - A name is the script's own variable, so it must not be one that the script, or a helper the script runs,
    sets for something else: that is how ``kind`` was lost in PR #1720. test_fleetworker_farargs lists the names
    a script assigns again on purpose, and refuses any other. ``_na_*`` is this parser's.

WHAT TAKES THEM: each bash script of farside.py, leg.py and tiprun.py that is sent to a box, or written to a file
there and run (LEG's runs script and gate, the GitHub probe). Its caller and the script come from one process, in
one transport, so no script of an older version meets newer words. NOT these, whose words are read on
the lines that pass them: a shell function, a ``bash -c '...'`` within a script, and the embedded Python
programs. bash 3.2 runs this (macOS): no associative array, no nameref.
"""

import re
from dataclasses import dataclass

# named_args <script> <declared names, then -- when words may follow> "$@". ``exit`` and not a status: a
# caller that went on would run with variables unset, or set from the environment.
NAMED_ARGS = r"""named_args() {
  local _na_script="$1" _na_want=" $2 " _na_got=" " _na_bad="" _na_name _na_word=1; shift 2
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    _na_name=${1%%=*}
    [ "$_na_name" != "$1" ] || _na_name=""
    case "$_na_name" in ''|*[!a-z0-9_]*) _na_bad="word $_na_word is not <name>=<value>"; break ;; esac
    case "$_na_want" in *" $_na_name "*) ;; *) _na_bad="unknown argument $_na_name"; break ;; esac
    case "$_na_got" in *" $_na_name "*) _na_bad="argument $_na_name given twice"; break ;; esac
    eval "$_na_name=\"\${1#*=}\""
    _na_got="$_na_got$_na_name "; _na_word=$((_na_word + 1)); shift
  done
  if [ -z "$_na_bad" ]; then
    case "$_na_want$#" in *" -- 0") _na_bad="no -- after the named arguments" ;; *" -- "*|*" 0") ;; *) _na_bad="takes named arguments alone, not --" ;; esac
    for _na_name in ${_na_want% -- }; do
      case "$_na_got" in *" $_na_name "*) ;; *) _na_bad="missing argument $_na_name"; break ;; esac
    done
  fi
  [ -z "$_na_bad" ] || { printf 'FAR SIDE REFUSED %s %s: %s\n' "${BOX:-}" "$_na_script" "$_na_bad" >&2; exit 2; }
}
"""

NAME = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class NamedArgs:
    """One script's declaration: what a refusal calls it, its arguments' names (blank-separated), and
    whether other words may follow them."""

    script: str
    declared: str
    rest: bool = False

    def __post_init__(self) -> None:
        names = self.names
        if not names or len(set(names)) != len(names) or not all(NAME.fullmatch(name) for name in names):
            raise ValueError(f"{self.script}: not distinct argument names: {self.declared!r}")

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self.declared.split())

    @property
    def take(self) -> str:
        """The script's line that takes them; NAMED_ARGS must be defined before it (HELPERS has it).
        The shift is of the names and their ``--``: the parser took each name once, and leaves no variable of its own."""
        line = f"named_args {self.script} '{' '.join(self.names)}{' --' if self.rest else ''}' \"$@\""
        return line + (f"; shift {len(self.names) + 1}\n" if self.rest else "\n")

    def words(self, /, **values: str) -> list[str]:
        """The words that give them, in the declared order, up to and with the ``--`` of a ``rest``."""
        if values.keys() != set(self.names):
            raise ValueError(f"{self.script}: missing {sorted(set(self.names) - values.keys())},"
                             f" unknown {sorted(values.keys() - set(self.names))}")
        return [f"{name}={values[name]}" for name in self.names] + (["--"] if self.rest else [])

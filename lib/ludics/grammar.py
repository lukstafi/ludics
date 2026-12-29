"""THE GRAMMAR FLOOR (ludics#936): the version of the project-config grammars this checkout reads.

Two project files are strict allowlists read by code that travels with a Ludics checkout:
``.github/fleet-leg`` (leg.py's ``PIN``, read by ``execution leg`` and ``tip-run``) and
``.github/ship-pr-merge-build`` (mergebuild.py's ``parse_config``). A line a reader does not know
refuses the leg or the merge, so a project could adopt a new directive only once every box's
served checkout had it, and an older box said only that the line was unreadable.

``VERSION`` is ONE grammar version for both files, a counter that only grows. A project config may
open with ``requires-grammar <N>`` (its first line that is not blank or a ``#`` comment; N a
canonical decimal from 1 to 999): a reader whose ``VERSION`` is below N refuses before it reads any
directive, naming N, its own version and the refresh that fixes it, instead of refusing on the line
it cannot read. A late, repeated or malformed header is a malformed line. A file without the header
reads as one requiring grammar 1.

``FLEET_LEG_SINCE`` and ``MERGE_BUILD_SINCE`` give the version that introduced each directive of
their file added after grammar 1 (a directive absent from its table is grammar 1's). A reader
refuses a file using a directive whose version is above the file's declared floor, asking for
``requires-grammar <K>``: a project that forgets the header learns it on its first use, on a
current box, instead of on the stale boxes as an unreadable line.

A PR adding a directive to either file raises ``VERSION`` by one and enters the directive in its
file's table with the new value, in the same change. Grammar 1 is every directive that existed
when the floor landed, plus the header itself. A reader from before it refuses the header as an unknown
line, as before: the floor helps once every box reports grammar 1 or later, which ``fleet-worker.sh
refresh <box>`` prints on its ``REFRESH OK`` line (``grammar=<n>``, read from this file of the box's
own checkout, ``unversioned`` with no such file, ``unavailable`` when it names no version). Keep the
``VERSION = <n>`` line in exactly that shape: the refresh reads it with a line pattern.
"""

VERSION = 8

# directive word -> the grammar version that introduced it, for each file's directives after grammar 1
FLEET_LEG_SINCE: dict[str, int] = {"run-writes-gib": 3, "merge-check": 7, "stop-grace": 8}
MERGE_BUILD_SINCE: dict[str, int] = {"merge-ref-job": 2, "merge-ref-rest": 2, "guard": 4, "guard-input": 4, "post-merge": 5,
                                     "evidence": 6, "evidence-input": 6}

HEADER = "requires-grammar"
MAX_DIGITS = 3  # N is 1..999: bounded so the shell's arithmetic never sees an overflowing value

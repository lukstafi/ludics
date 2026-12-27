"""ludics v2: the core scripts, ported to type-checked, standard-library-only Python 3.12.

One package, run through ``scripts/py`` (which picks an interpreter >= 3.12 and puts ``lib/`` on
the path). Each ported script keeps its shell entry point, which forwards to a module here with
the same arguments; see ``lib/ludics/README.md`` for the layout and the porting rules
(ludics-lite#403).

This file itself keeps to Python 3.9: cache-misses.py's shim imports ``ludics.winargs`` under any ``python3``.
"""

import os
import sys


def _served_from() -> str:
    """The home whose ``~/ludics`` this package is part of, the one checkout bytecode.py keeps files for;
    empty for any other checkout."""
    home = os.environ.get("HOME", "")
    try:
        if os.name == "posix" and sys.version_info >= (3, 12) and os.path.isabs(home) and os.path.samefile(
                os.path.join(home, "ludics", "lib", "ludics"), __path__[0]):
            return home
    except OSError:
        pass
    return ""


# A test run keeps nothing: its package may be one under test, and the cache is what live waves start from.
if "unittest" not in sys.modules and (_home := _served_from()):
    from ludics import bytecode

    bytecode.keep(_home)

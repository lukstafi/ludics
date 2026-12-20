"""The project hook for a pinned integration tip (ludics#1663).

Called by tiprun.FAR in its reserved, clean checkout before the runtime slot. Only the
tracked executable regular .github/fleet-loop-credit at the root of the exact tip is trusted. No
symlinks, ignored substitutes or hook from a candidate head. The hook gets the loop's
argv verbatim and FLEET_LOOP_{TIP_SHA,BRANCH,BACKEND,TESTED_SHA,TESTED_RUN,MERGED_SHA}.
The tested pair is the loop's last eligible execution (empty without an ancestor pass).
The merged head is the second parent of a two-parent merge, else empty.

Closed stdout grammar, exactly one LF-terminated ASCII line and exit 0 within 120 s:
  loop <tested sha> <tested request id>
  owed <merged sha> <host>:/<run directory>
The citation alphabet is registry.credit_ok. Both attest that no test reads the difference
from that execution to TIP_SHA. The second also attests a single clean successful execution
covering the full command and backend at MERGED_SHA. It is the project's responsibility to
read its own owed evidence, excluding waivers, credits and combined partial runs. Stderr is
never evidence. Every other result (including probe failure) means run the suite.

Trusted project code, like the suite itself. The hook must be a read-only query. tip-run
rechecks HEAD and cleanliness before either outcome. A changed checkout refuses the start
under the ordinary checkout rule. This helper creates no files.
"""

import os
import subprocess
import sys

from ludics import cli, proc
from ludics.fleetworker.registry import credit_ok

HOOK = ".github/fleet-loop-credit"
BOUND = 120


def git(*args: str) -> proc.Completed:
    return proc.run_tool("git", ["--no-replace-objects", *args], timeout=10, stdin=subprocess.DEVNULL)


def ask(tip: str, branch: str, backend: str, tested: str, run: str, command: list[str]) -> str | None:
    prefix = git("rev-parse", "--show-prefix")
    if prefix.rc or prefix.stdout != "\n":
        return None
    entry = git("ls-tree", "-z", tip, "--", HOOK)
    if entry.rc or not entry.stdout.startswith("100755 blob ") or os.path.islink(".github") or os.path.islink(HOOK):
        return None
    if not os.path.isfile(HOOK) or not os.access(HOOK, os.X_OK):
        return None
    blob = git("hash-object", "--no-filters", "--", HOOK)
    if blob.rc or entry.stdout != f"100755 blob {blob.stdout.strip()}\t{HOOK}\0":
        return None
    if tested and (tested == tip or git("merge-base", "--is-ancestor", tested, tip).rc):
        tested = run = ""
    parents = git("rev-list", "--parents", "-n1", tip)
    words = parents.stdout.split()
    merged = words[2] if not parents.rc and len(words) == 3 and words[0] == tip else ""
    if not (merged or tested):
        return None
    env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", FLEET_LOOP_TIP_SHA=tip, FLEET_LOOP_BRANCH=branch, FLEET_LOOP_BACKEND=backend,
               FLEET_LOOP_TESTED_SHA=tested, FLEET_LOOP_TESTED_RUN=run, FLEET_LOOP_MERGED_SHA=merged)
    result = proc.run_tool("./" + HOOK, command, env=env, stdin=subprocess.DEVNULL, timeout=BOUND)
    if result.rc or not result.stdout.endswith("\n"):
        return None
    kind, _, rest = result.stdout[:-1].partition(" ")
    sha, _, citation = rest.partition(" ")
    if not credit_ok(sha, citation):
        return None
    if (kind == "loop" and (sha, citation) == (tested, run)
            or kind == "owed" and sha == merged and ":" in citation):
        return rest
    return None


if __name__ == "__main__":
    cli.restore_caller_environment(os.environ)
    try:
        answer = ask(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6:])
    except OSError:
        answer = None
    if answer:
        print(answer)

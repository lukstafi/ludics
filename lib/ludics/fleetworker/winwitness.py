"""``execution windows-witness``: a worker's ``WINDOWS_WITNESS_REQUEST`` run on its dual-boot box
(ludics#1206), the coordinator recipe #1196 wrote out (executions.md, *Coordinator recipe for a
worker's Windows witness*) as one verb:

    execution windows-witness <base.json> <message file|-> --site <site.json> --transcript <path>
                              --script <file>

In order: the request is reserved on the box's Linux side as an exclusive measurement (``execution
run``, as fleet-worker.sh invokes it), ``wake-lab.sh boot-windows --as=<id>`` puts the box into
Windows, the revision and the worker's script are staged there (THE STAGING), the native PowerShell
driver runs the script under its cap (THE RUN), ``wake-lab.sh boot-linux --as=<id>`` returns the box
and ``wake-lab.sh status`` must then read ``os=linux``, and only then is the record concluded
(``execution conclude``). Every child's command line and output go to the transcript, which is the
evidence; one ``WITNESS`` line per step goes to stderr.

THE WINDOWS-ONLY BOX (ludics#1465). A box whose endpoint-map row has no ``linux`` endpoint boots
Windows and nothing else (``elite``). Its roster entry is its WSL guest (``elite-nv-wsl``), which
holds the exclusive measurement in the Linux side's place, so nothing else runs in the guest while
Windows runs the witness. ``wake-lab.sh --wait <host>`` (a Wake-on-LAN that waits for the box's
Windows ssh, wake-lab's own bounded wait) stands where ``boot-windows`` stood, with the same
deferral and failure path; THE STAGING and THE RUN are unchanged; and there is no ``boot-linux``,
no ``os=linux`` proof and no exit 3, since no boot is left to undo. With no reboot to end the
run, the record is concluded only when the driver's output says its run ended (``run_settled``:
the runner's exit, or its timeout kill confirmed, or a refusal before any launch); a local cap, a
dropped ssh or the driver's "cleanup unconfirmed" keeps the record, exit 4, to reconcile once the
runner is stopped. Detached work the script itself started outlives the witness there, where a
dual-boot box's reboot ended it.

WHAT IS READ, a fail-closed allowlist; anything outside it refuses the call (exit 2) before the
registry is asked or any box is touched:

- ``<base.json>``: ``execution assign``'s base (``reserve/<task>-base.json``, which ``wave prep``
  writes; ``assign.base_problem``). Its ``transport`` is replaced by ``coordinator``: the
  coordinator, not the worker, holds this reservation. ``wave``, ``worker``, ``agent_host``,
  ``repository`` and ``issue`` are kept, and its ``purpose`` is the fallback for the block's.
- the message (``-``: stdin): the worker's final message as the driver saved it, of which only the
  blocks are read, by ``assign.read_blocks``'s rule with the markers ``WINDOWS_WITNESS_REQUEST`` and
  ``END_WINDOWS_WITNESS_REQUEST``. Exactly one block, one JSON object of BLOCK_FIELDS only.
  Required: ``request_id`` (``[A-Za-z0-9][A-Za-z0-9._-]*``), ``linux_host`` (any exact alias of the
  configured box from the site file or ``wake-lab.sh endpoint-map --roles``, resolved to the canonical
  fleet host for the reservation and wake-lab calls), ``windows_host`` (any exact alias of that same box;
  SSH always connects to the site's ``windows_host``, never to the worker's raw string, so an alias
  on the box's row can never divert SSH to WSL or another host; an unmatched name is refused with
  the list of accepted names, and host distinctness is enforced on the resolved fleet host vs.
  ``site.windows_host``), ``requested_revision`` (a full
  40-hex SHA: the staging checks the commit out, and the registry checks it resolves), ``script`` (a
  string) and ``cap_seconds`` (a whole number, 1 to the site's ``max_cap_seconds``). Optional:
  ``purpose``. The coordinator uses the block's local
  ``script`` path for review and passes the reviewed copy as ``--script``. Legacy ``checkout`` and
  ``evidence`` fields are accepted as strings; Windows paths come from the site. The block is
  kept in the transcript.
- ``--script <file>``: the script the coordinator reviewed, a copy of its own (the worker's path
  stays the worker's to change). Its bytes are read once, here; their sha256 is in the
  reservation's evidence and the staging script carries them.
- ``--site <site.json>``: one JSON object mapping each box's Linux fleet name (or another alias of
  the box; resolved to the unique ``FLEET_BOXES`` entry that is an SSH endpoint on its row, since
  ``wake-lab.sh`` verifies reservations by endpoint) to its Windows facts, the selected entry of
  SITE_FIELDS only (the site's, never the project's or the worker's):
  ``windows_host`` (required: the box's native Windows ssh alias, its ``win`` or ``lan`` route on
  the box's row of ``wake-lab.sh endpoint-map --roles``, never its ``wsl`` or ``linux`` one, which
  is refused (ludics#1442); the map's rows are read as ``<box> <role>=<alias>...``, a role one of
  ROLES, and any other word refuses the map),
  ``aliases`` (optional: list of additional exact host aliases matching NAME accepted for this box,
  none belonging to another box in the endpoint map or another site entry),
  ``root`` (required: the directory each witness gets a fresh ``<root>/<request_id>`` in),
  ``bash`` (Git Bash; ``C:/Program Files/Git/usr/bin/bash.exe``, the driver's default),
  ``max_cap_seconds`` (3600), ``stage_seconds`` (900, the staging's whole ssh call),
  ``staging_line_endings`` (optional, exactly the JSON string ``"lf"``, read only from the site
  file), and ``wake``
  (an absolute local path to an executable file, run directly for the endpoint map, the boots and
  ``status`` alike; this checkout's ``scripts/wake-lab.sh``). A Windows path must match WINDOWS_PATH, a drive letter and then only letters, digits, blanks and ``._/\\()-``: every one of
  them reaches a cmd.exe command line inside double quotes, where a quote, ``%``, ``^``, ``&``,
  ``|``, ``<``, ``>`` or ``!`` would be read as syntax.
- ``--transcript <path>``: a fresh local file, created exclusively, beside it ``<path>.reserve.json``
  (the ``execution run`` payload), ``<path>.stage.sh`` (the staging script sent, the worker's script
  inside it) and ``<path>.conclude.json``; any of the four existing refuses the call, so an earlier
  attempt's evidence is never taken for this one's. So it does not take THE OUTPUT RULE (outputs.py):
  an exclusive creation follows no final link and replaces no file, whatever the path's spelling.

THE STAGING, one ssh call to ``windows_host`` (``cmd.exe /d /s /c ""<bash>" --noprofile --norc
-s"``, wake-lab's Git Bash form), the staging script on stdin, its values shell-quoted inside it, so
nothing the request names is a cmd.exe word but the request id (allowlisted above): it refuses an
existing ``<root>/<id>``, makes a fresh repository ``<root>/<id>/checkout``, fetches the one commit
from ``https://github.com/<the base's repository>.git`` (``--depth 1``: the revision the registry
checked resolves there, and no clone has to be provisioned or pruned; no credential prompt), checks it
out detached with the box's Git settings by default, reads its ``HEAD`` back, writes the
worker's script, the wrapper ``witness.sh`` and this checkout's ``windows-driver.ps1`` beside it
(base64 on the wire), and prints ``observed_sha: <sha>`` last. Only that line, equal to the
revision, with exit 0, counts as staged: the record's ``observed_sha`` is what the staging read, not
a coordinator's say-so. The pinned driver closes the first half of #562 (the documented driver path
was never provisioned): every witness runs the driver of the checkout that runs the verb.
With ``staging_line_endings: "lf"``, the verb sets ``core.autocrlf=false`` and ``core.eol=lf`` in
the fresh witness repository before checkout. Git still applies file attributes and filters.
Files outside Git's text conversion keep their line endings under this policy.

THE RUN. ``powershell -File <root>/<id>/windows-driver.ps1 -ScriptPath <root>/<id>/witness.sh
-LogPath <root>/<id>/run.log -ErrorPath <root>/<id>/run.err -CapSeconds <cap> -BashPath <bash>``,
over ssh, the local cap ``cap + 60`` (the driver owns its process-tree cap and its cleanup).
``witness.sh`` changes to the checkout, prints ``uname -s``, ``git --version`` and ``observed_sha``,
refuses (``exit: 2``) a checkout whose HEAD is not the revision, runs the worker's script with Git
Bash from the checkout's root, ``WITNESS_REVISION`` and ``WITNESS_CHECKOUT`` in its environment (the
second half of #562: the driver passes the script no arguments), and prints ``exit: <its status>``
last, the record the driver requires. The driver prints both native logs; they stay on Windows too.

THE RECOVERY. ``boot-windows`` and ``boot-linux`` run with no outer timeout (wake-lab owns its
bounded boot and BootNext cleanup, ``WAKE_LAB_BOOT_WAIT_SECONDS``), each in its own session, with
INT/TERM deferred in this process meanwhile, so a cancellation never abandons a reboot half done;
a failure's handling is deferred too, and the recovery runs after it, never inside a ``finally``,
so the exit is always one of the five below.
``boot-linux`` is attempted after every ``boot-windows`` attempt, whatever happened between, and
the box counts as returned only when ``boot-linux`` exits 0, ``wake-lab.sh status <linux_host>``
then prints the word ``os=linux``, and ``boot-windows`` exited 0, 1 (wake-lab's refusal or failure,
its BootNext cleanup verified) or 2 (usage), or never ran: any other exit (3, NEEDS A PERSON; 130 or
a signal, its cleanup unknown) leaves a reboot or BootNext possibly pending. The recovery runs
however the Windows part ended, and a transcript or stderr write that fails (a full disk) never stops it: the steps go
on, the loss is said once on stderr and in the conclusion's evidence.

THE FAILURE PATHS, a closed list; each is said on stderr and in the transcript:

- ``run`` exits nonzero: nothing is booted. It exited as a refusal does (1, 2 or 127) and
  ``execution list`` then holds no record of the request: refused (the registry's reason is in the
  transcript), nothing reserved; exit 2. A record there (a publish whose sync failed exits 1 with
  its record visible), a listing that cannot be read, or any other exit (4, the anchor did not
  answer; 124, the 120 s cap; a signal): the dispatch is uncertain; reconcile first; exit 4.
- Windows never answers (``boot-windows`` refused, failed, or reached wake-lab's boot deadline): no
  staging and no run, ``boot-linux``; once Linux is confirmed, concluded ``not-launched``; exit 1.
  A ``boot-windows`` exit outside 0, 1 and 2 (THE RECOVERY): exit 3 even when Linux answers, the
  record kept.
- the staging fails or times out (a fetch that cannot reach the revision, an existing
  ``<root>/<id>``, a HEAD that is not the revision, the ssh dropped): no run, ``boot-linux``,
  concluded ``not-launched`` once Linux is confirmed; exit 1.
- the script fails, hangs or the ssh drops: the driver's status (its own timeout is 124), or 124
  for the local cap, 127 for an ssh that cannot start; ``boot-linux`` (the reboot ends whatever
  remained on Windows), then concluded ``timeout`` for 124, else ``fail``; exit 1.
- the box does not come back (``boot-linux`` refused, failed or reached its deadline, or ``status``
  does not read ``os=linux``): NEEDS A PERSON, exit 3, the record kept and never concluded; follow
  wake-lab's recovery guidance (``boot-linux --as=<id>`` once control returns), never rerun.
- INT/TERM, or a local error, after the reservation: the run is abandoned (a cancellation during a
  boot waits for that boot), Linux recovery completes, the record is kept for reconciliation from
  the transcript; exit 4 (exit 3 when Linux is not confirmed).
- the conclusion cannot be written, is refused or its answer is lost: Linux has returned, the
  record stays held or uncertain; reconcile it from the transcript and ``<path>.conclude.json``,
  never rerun; exit 4.

Outside the boundary: a SIGKILL of this process, the coordinator's box losing power, or an
unreachable boot controller (keep the measurement, ``boot-linux --as=<id>`` when control returns,
prove Linux, reconcile); provisioning Windows (Git for Windows, its OpenSSH server, and a git
credential for the repository when it is private); stopping a GPU loop or any other record on the box (``execution run``
refuses the reservation instead; never suspend a record to force a reboot); the script's own
detached work (the driver supervises its foreground tree, and the reboot ends the rest); and removing
``<root>/<id>`` afterwards (it stays as evidence).

Exit: 0 the witness passed, Linux confirmed, concluded ``pass``; 1 concluded ``fail``, ``timeout``
or ``not-launched``, Linux confirmed; 2 refused, nothing reserved or touched; 3 NEEDS A PERSON,
Linux unconfirmed, the record kept; 4 reconcile: an uncertain reservation, a cancellation or local
error, or a conclusion that did not land, the record kept.
"""

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import IO, Any, cast

from ludics.fleetworker import assign
from ludics.fleetworker.config import Config
from ludics.fleetworker.execution import shown
from ludics.fleetworker.identity import die
from ludics.fleetworker.transport import SSH_OPTS, err
from ludics.fleetworker.winwitness_staging import NAME, Site, site_entry, staged_sha, staging_script, whole

USAGE = ("execution windows-witness <base.json> <message file|-> --site <site.json> --transcript <path>"
         " --script <file>")
OPEN, CLOSE = "WINDOWS_WITNESS_REQUEST", "END_WINDOWS_WITNESS_REQUEST"
BLOCK_REQUIRED = ("request_id", "linux_host", "windows_host", "requested_revision", "script", "cap_seconds")
BLOCK_FIELDS = frozenset((*BLOCK_REQUIRED, "purpose", "checkout", "evidence"))
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
OBJECT_ID = re.compile(r"[0-9a-f]{40}")
REGISTRY_CAP = 120  # each `execution run` and `execution conclude`, as the recipe bounded them
STATUS_CAP = 120
SSH_SLACK = 60  # the local cap over the driver's own


@dataclass(frozen=True)
class Plan:
    """Everything the steps need, read and checked before anything is asked."""

    request_id: str
    linux_host: str
    windows_host: str
    revision: str
    cap: int
    site: Site
    fleet: str  # this checkout's fleet-worker.sh
    reserve: dict[str, Any]
    stage_script: str
    transcript: str
    boots: bool = True  # a dual-boot box; False: one that boots Windows alone (THE WINDOWS-ONLY BOX)

    @property
    def directory(self) -> str:
        return self.site.root.rstrip("/\\") + "/" + self.request_id

    @property
    def checkout(self) -> str:
        return self.directory + "/checkout"


# --- the command line and the readers ---------------------------------------------------------


@dataclass
class Args:
    base: str
    message: str
    site: str
    transcript: str
    script: str


def parse(args: list[str]) -> Args:
    positional: list[str] = []
    flags: dict[str, str] = {}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--site", "--transcript", "--script"):
            if i + 1 >= len(args) or not args[i + 1] or arg in flags:
                die(f"execution windows-witness: {arg} takes one value, once ({USAGE})")
            flags[arg] = args[i + 1]
            i += 2
        elif arg.startswith("--"):
            die(USAGE)
        else:
            positional.append(arg)
            i += 1
    if len(positional) != 2 or any(flag not in flags for flag in ("--site", "--transcript", "--script")):
        die(USAGE)
    return Args(positional[0], positional[1], flags["--site"], flags["--transcript"], flags["--script"])


def read_text(path: str, what: str) -> str:
    try:
        if path == "-":
            return sys.stdin.read()
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except OSError as exc:
        die(f"execution windows-witness: cannot read {what} {shown(path)}: {exc.strerror}")


def read_json(path: str, what: str) -> Any:
    try:
        return json.loads(read_text(path, what))
    except ValueError:
        die(f"execution windows-witness: {what} {shown(path)} is not JSON")


def block_problem(block: Any) -> str | None:
    """THE BLOCK (the header's allowlist, all but the endpoint map and the site's cap)."""
    if not isinstance(block, dict):
        return "the block is not one JSON object"
    fields = cast(dict[str, Any], block)
    unknown = sorted(set(fields) - BLOCK_FIELDS)
    if unknown:
        return f"the block names {', '.join(unknown)}; it takes only {', '.join(sorted(BLOCK_FIELDS))}"
    for key in BLOCK_REQUIRED:
        if key != "cap_seconds" and not (isinstance(fields.get(key), str) and fields[key]):
            return f"the block must give {key}, a nonempty string"
    for key in ("request_id", "linux_host", "windows_host"):
        if not NAME.fullmatch(fields[key]):
            return f"{key} must match {NAME.pattern}"
    if not OBJECT_ID.fullmatch(fields["requested_revision"]):
        return "requested_revision must be a full 40-hex SHA: the staging checks that one commit out"
    if not whole(fields.get("cap_seconds")):
        return "cap_seconds must be a positive whole number"
    for key in ("purpose", "checkout", "evidence"):
        if key in fields and not isinstance(fields[key], str):
            return f"{key} must be a string"
    return None


ROLES = ("linux", "win", "wsl", "lan", "mac")
WINDOWS_ROLES = ("win", "lan")  # a box's native Windows routes; never its wsl guest or linux boot


@dataclass(frozen=True)
class EndpointRow:
    box: str
    aliases: tuple[str, ...]
    endpoints: tuple[str, ...]
    roles: tuple[tuple[str, str], ...] = ()  # (role, alias) as the row lists them

    def role_of(self, alias: str) -> str | None:
        return next((role for role, a in self.roles if a == alias), None)

    def has_role(self, role: str) -> bool:
        return any(r == role for r, _ in self.roles)


def parse_endpoint_map(map_text: str) -> tuple[list[EndpointRow], dict[str, int]] | str:
    """Parse ``wake-lab.sh endpoint-map --roles`` into ``(rows, token -> row index)``, or a
    refusal. Each non-empty row is ``<box> <role>=<alias>...``, a role one of ROLES and an alias a
    NAME; anything else refuses the map, as does a token on two rows."""
    rows: list[EndpointRow] = []
    owner: dict[str, int] = {}
    for line in map_text.split("\n"):
        words = line.split()
        if not words:
            continue
        row_idx = len(rows)
        roles: list[tuple[str, str]] = []
        for word in words[1:]:
            role, sep, alias = word.partition("=")
            if not sep or role not in ROLES or not NAME.fullmatch(alias):
                return f"the endpoint map's row {words[0]} has {word}, not <role>=<alias> ({', '.join(ROLES)})"
            roles.append((role, alias))
        aliases = tuple(dict.fromkeys((words[0], *(a for _, a in roles))))
        endpoints = tuple(dict.fromkeys(a for _, a in roles))
        for word in aliases:
            prev = owner.get(word)
            if prev is not None:
                return f"the endpoint map puts {word} on both {rows[prev].box} and {words[0]}"
            owner[word] = row_idx
        rows.append(EndpointRow(words[0], aliases, endpoints, tuple(roles)))
    return rows, owner


def _row_endpoint_problem(rows: list[EndpointRow], owner: dict[str, int],
                          linux_host: str, windows_host: str) -> str | None:
    row_idx = owner.get(linux_host)
    if row_idx is None:
        return f"linux_host {linux_host} is on no row of the endpoint map"
    row = rows[row_idx]
    if windows_host in row.endpoints:
        return None
    return f"windows_host {windows_host} is not an alias of {linux_host}'s box ({' '.join(row.aliases)})"


def endpoint_problem(map_text: str, linux_host: str, windows_host: str) -> str | None:
    """``windows_host`` on ``linux_host``'s row of ``wake-lab.sh endpoint-map --roles`` (a box,
    then its aliases), or why not: a witness boots one box and must reach that same box's Windows."""
    parsed = parse_endpoint_map(map_text)
    if isinstance(parsed, str):
        return parsed
    rows, owner = parsed
    return _row_endpoint_problem(rows, owner, linux_host, windows_host)


def script_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        die(f"execution windows-witness: cannot read the script {shown(path)}: {exc.strerror}")
    if not data.strip():
        die(f"execution windows-witness: the script {shown(path)} is empty")
    return data


# --- what runs on Windows -----------------------------------------------------------------------


def cmd_line(inner: str) -> str:
    """One command through cmd.exe, as wake-lab sends its Git Bash probe: ``/s`` strips exactly the
    outer quotes, so the inner quotes stay the program's."""
    return f'cmd.exe /d /s /c "{inner}"'


def stage_command(site: Site) -> str:
    return cmd_line(f'"{site.bash}" --noprofile --norc -s')


def run_command(plan: Plan) -> str:
    d = plan.directory
    return cmd_line(
        f'powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{d}/windows-driver.ps1"'
        f' -ScriptPath "{d}/witness.sh" -LogPath "{d}/run.log" -ErrorPath "{d}/run.err"'
        f' -CapSeconds {plan.cap} -BashPath "{plan.site.bash}"'
    )


# --- the steps ----------------------------------------------------------------------------------


class Log:
    """The transcript: each child's argv and cap, its output, its return code."""

    def __init__(self, f: IO[str]) -> None:
        self.f = f
        self.lost = ""  # the first write the transcript refused; nothing after it is skipped for it
        self.timed_out = False  # the last call's local cap ended it (its 124 is ours, not the child's)

    def note(self, text: str) -> None:
        """A line, or nothing when the transcript cannot take it (a full disk): a write never stops
        a step, the recovery above all; the loss is said once on stderr and in the conclusion."""
        try:
            self.f.write(text + "\n")
            self.f.flush()
        except (OSError, ValueError) as exc:
            if not self.lost:
                self.lost = str(exc) or type(exc).__name__
                step("transcript", f"a write failed ({self.lost}); the steps go on, the transcript is incomplete")

    def call(self, argv: list[str], cap: int | None, *, isolated: bool = False, stdin: str | None = None,
             capture: bool = False) -> tuple[int, str]:
        """``argv`` with its output in the transcript; (its status, its stdout when ``capture``,
        which is copied to the transcript too). 124 is the cap, 127 a program that cannot start."""
        self.note(json.dumps({"argv": argv, "cap": cap}))
        out = ""
        self.timed_out = False
        try:
            if not capture:
                rc = subprocess.run(argv, stdout=self.f, stderr=self.f, timeout=cap, start_new_session=isolated).returncode
            else:
                done = subprocess.run(argv, input=(stdin or "").encode("utf-8", "surrogateescape"), stdout=subprocess.PIPE,
                                      stderr=self.f, timeout=cap, start_new_session=isolated)
                out = done.stdout.decode("utf-8", "surrogateescape")
                if out:
                    self.note(out.removesuffix("\n"))
                rc = done.returncode
        except subprocess.TimeoutExpired as exc:
            self.timed_out = True
            rc = 124
            if capture and exc.stdout:  # run() hands back what the child printed before the kill
                out = exc.stdout.decode("utf-8", "surrogateescape")
                self.note(out.removesuffix("\n"))
        except OSError as exc:
            self.note(str(exc))
            rc = 127
        self.note("returncode: " + str(rc))
        return rc, out


def step(name: str, text: str) -> None:
    try:
        err(f"WITNESS {name}: {text}")
    except (OSError, ValueError):
        pass  # a closed stderr never stops a step


@contextmanager
def deferred(pending: list[int]) -> Generator[None]:
    """INT and TERM recorded, not raised, while a boot runs (THE RECOVERY)."""

    def defer(signum: int, frame: Any) -> None:
        pending.append(signum)

    term = signal.signal(signal.SIGTERM, defer)
    intr = signal.signal(signal.SIGINT, defer)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, term)
        signal.signal(signal.SIGINT, intr)


CLEAN_BOOTS = (None, 0, 1, 2)  # not run; up; wake-lab's refusal or failure, its cleanup verified; usage


def linux_confirmed(log: Log, plan: Plan, boot: int | None) -> bool:
    """THE RECOVERY: boot-linux, then status reading ``os=linux``; never after a boot-windows exit
    outside CLEAN_BOOTS (3, NEEDS A PERSON; 130 or a signal, its BootNext cleanup unknown)."""
    rc, _ = log.call([plan.site.wake, "boot-linux", "--as=" + plan.request_id, plan.linux_host], None, isolated=True)
    step("boot-linux", f"exit {rc}")
    if rc != 0:
        return False
    status, out = log.call([plan.site.wake, "status", plan.linux_host], STATUS_CAP, capture=True)
    on_linux = status == 0 and "os=linux" in out.split()
    step("status", "os=linux" if on_linux else f"exit {status}, os=linux not read")
    return on_linux and boot in CLEAN_BOOTS


def registered(log: Log, plan: Plan) -> bool | None:
    """Whether the registry holds ``plan.request_id`` after a ``run`` that did not exit 0 (a
    refusal is atomic, but a publish whose sync failed is not); None when it cannot be read."""
    rc, out = log.call([plan.fleet, "execution", "list"], REGISTRY_CAP, capture=True)
    try:
        records: Any = json.loads(out)
    except ValueError:
        return None
    if rc != 0 or not isinstance(records, list):
        return None
    return any(isinstance(r, dict) and cast(dict[str, Any], r).get("request_id") == plan.request_id
               for r in cast(list[Any], records))


@dataclass
class Attempt:
    """What the Windows part reached, filled in as each step returns, so the recovery and the
    conclusion read it whatever ended the part."""

    boot: int | None = None
    launched: bool = False
    verdict_rc: int = 2
    failure: str = ""
    settled: bool = True  # the driver confirmed its run ended (THE WINDOWS-ONLY BOX reads it)


def run_settled(out: str, timed_out: bool) -> bool:
    """Whether the driver's output says the run it owns has ended on Windows: it printed the
    runner's exit or its confirmed timeout kill, or refused before it launched one, and never that
    its cleanup was unconfirmed. A local cap or a dropped ssh is not that: Windows' sshd does not
    reap a command tree whose client went away."""
    if timed_out or "cleanup unconfirmed" in out:
        return False
    lines = out.splitlines()
    if any(line.startswith("runner_exit=") for line in lines) or "TIMEOUT: owned process tree terminated" in lines:
        return True
    return not any(line.startswith("runner_pid=") for line in lines) and any(line.startswith("REFUSED:") for line in lines)


def windows_part(log: Log, plan: Plan, pending: list[int], at: Attempt) -> None:
    """boot-windows (on a box that boots Windows alone, a wake that waits for Windows), then THE
    STAGING and THE RUN when Windows answered."""
    first = ["boot-windows", "--as=" + plan.request_id] if plan.boots else ["--wait"]
    with deferred(pending):
        at.boot, _ = log.call([plan.site.wake, *first, plan.linux_host], None, isolated=True)
    step(first[0].removeprefix("--"), f"exit {at.boot}")
    if pending:
        raise KeyboardInterrupt("cancelled during " + first[0].removeprefix("--"))
    if at.boot != 0:
        return
    staged, out = log.call(["ssh", *SSH_OPTS, plan.windows_host, stage_command(plan.site)], plan.site.stage_cap,
                           stdin=plan.stage_script, capture=True)
    if not staged_sha(staged, out, plan.revision):
        step("stage", f"exit {staged}, no observed_sha line for {plan.revision}: not launched")
        return
    step("stage", f"{plan.checkout} at {plan.revision}")
    at.launched = True
    at.verdict_rc, out = log.call(["ssh", *SSH_OPTS, plan.windows_host, run_command(plan)], plan.cap + SSH_SLACK,
                                  capture=True)
    at.settled = run_settled(out, log.timed_out)
    step("run", f"driver exit {at.verdict_rc}")


def execute(plan: Plan, f: IO[str]) -> int:
    """The steps, from the reservation to the conclusion (the header's order and exits), the
    transcript ``f`` already created, ``<transcript>.reserve.json`` written."""
    log = Log(f)
    log.note("windows-witness " + plan.request_id + ": " + json.dumps({
        "linux_host": plan.linux_host, "windows_host": plan.windows_host, "revision": plan.revision,
        "cap_seconds": plan.cap, "boots": plan.boots, "site": asdict(plan.site)}))
    back = "Linux confirmed" if plan.boots else "no boot to undo"
    step("transcript", plan.transcript)
    try:
        rc, _ = log.call([plan.fleet, "execution", "run", plan.transcript + ".reserve.json"], REGISTRY_CAP)
    except KeyboardInterrupt:
        rc = 130
    if rc != 0:
        try:
            # Only a run that exited as a refusal does (1, 2, 127) can be one; a lost or late answer
            # (4, 124, a signal) stays uncertain whatever the listing says, since it may yet land.
            refused = rc in (1, 2, 127) and registered(log, plan) is False
        except KeyboardInterrupt:
            refused = False
        log.note("NOT RESERVED: " + ("refused; nothing booted" if refused else "uncertain dispatch; reconcile, never retry blind"))
        step("reserve", f"execution run exited {rc}: " + ("refused (the reason is in the transcript); nothing reserved, nothing booted" if refused
             else "the dispatch is uncertain; nothing booted; read execution list and reconcile before anything else"))
        return 2 if refused else 4
    step("reserve", f"{plan.request_id} reserved on {plan.linux_host}")
    at = Attempt()
    pending: list[int] = []
    recovered: bool | None = None
    try:
        try:
            windows_part(log, plan, pending, at)
        except (KeyboardInterrupt, Exception) as exc:  # the run is abandoned; recovery still runs
            at.failure = f"{type(exc).__name__}: {exc}"
            with deferred(pending):  # a further INT/TERM while this is said is recorded, not raised
                log.note("INTERRUPTED: " + at.failure)
                step("interrupted", at.failure + ("; returning the box to Linux" if plan.boots else ""))
    except KeyboardInterrupt:  # one that landed before the handler's deferral took hold
        at.failure = at.failure or "KeyboardInterrupt: cancelled while a failure was handled"
    # THE RECOVERY, outside any finally, so nothing is in flight when the exit is chosen. A
    # cancellation can land only outside the deferral: before it is entered, when the recovery is
    # attempted again (boot-linux has not started), or as it is left, when it has already run.
    while recovered is None:
        try:
            with deferred(pending):
                recovered = linux_confirmed(log, plan, at.boot) if plan.boots else True
        except KeyboardInterrupt:
            pending.append(signal.SIGINT)
    if not recovered:
        log.note("NEEDS A PERSON: Linux/BootNext recovery unconfirmed; the reservation is kept; reconcile")
        step("NEEDS A PERSON", f"{plan.linux_host} is not confirmed back on Linux; {plan.request_id} kept;"
             f" wake-lab.sh boot-linux --as={plan.request_id} {plan.linux_host} once control returns, then reconcile")
        return 3
    if not plan.boots and at.launched and not at.settled and not (at.failure or pending):
        log.note("RUN UNSETTLED: the driver did not confirm the run ended on Windows; the reservation is kept")
        step("reconcile", f"the run on {plan.windows_host} is not confirmed ended (no reboot ends it there);"
             f" {plan.request_id} kept, not concluded; look for its runner_pid in {plan.transcript} on the box,"
             " stop it, then conclude by hand")
        return 4
    if at.failure or pending:
        log.note(f"CANCELLED: {back}; the reservation is kept for reconciliation")
        step("reconcile", f"{back}; {plan.request_id} kept, not concluded; reconcile from {plan.transcript}")
        return 4
    verdict = ("pass" if at.verdict_rc == 0 else "timeout" if at.verdict_rc == 124 else "fail") if at.launched else "not-launched"
    conclusion: dict[str, Any] = {"request_id": plan.request_id, "verdict": verdict, "log": plan.transcript}
    returned = ("boot-linux and wake-lab status confirmed Linux" if plan.boots
                else "no boot either way: the box boots Windows alone")
    if at.launched:
        conclusion.update({"observed_sha": plan.revision, "remote_checkout": plan.checkout,
                           "handle": "windows-driver:" + plan.request_id})
        conclusion["evidence"] = (
            f"execution windows-witness: native driver exit {at.verdict_rc} on {plan.windows_host}; staged"
            f" {plan.checkout} read back at {plan.revision}; native logs {plan.directory}/run.log and run.err;"
            f" {returned}; transcript {plan.transcript}")
    else:
        conclusion["evidence"] = (
            f"execution windows-witness: not launched ({'boot-windows' if plan.boots else 'wake --wait'} exit {at.boot}"
            + (", staging failed" if at.boot == 0 else "") + f"); {returned};"
            f" transcript {plan.transcript}")
    if log.lost:
        conclusion["evidence"] += f"; the transcript is incomplete (a write failed: {log.lost})"
    path = plan.transcript + ".conclude.json"
    try:
        with open(path, "x", encoding="utf-8") as out_file:
            json.dump(conclusion, out_file)
    except OSError as exc:
        log.note(f"CONCLUSION NOT WRITTEN: {exc}")
        step("conclude", f"cannot write {shown(path)} ({exc.strerror}); {back}; {plan.request_id} kept,"
             f" verdict {verdict}: reconcile it by hand, never rerun")
        return 4
    try:
        concluded, _ = log.call([plan.fleet, "execution", "conclude", path], REGISTRY_CAP)
    except KeyboardInterrupt:
        concluded = 130
    if concluded != 0:
        log.note("CONCLUSION NOT LANDED: reconcile from the transcript; never rerun the witness")
        step("conclude", f"exited {concluded}; {back}; reconcile {plan.request_id} from {shown(path)}, never rerun")
        return 4
    step("concluded", f"{plan.request_id} {verdict}")
    return 0 if verdict == "pass" else 1


# --- the verb -----------------------------------------------------------------------------------


def _alias_ownership_error(site_key: str, row_idx: int, aliases: tuple[str, ...],
                           rows: list[EndpointRow], owner: dict[str, int], site_path: str) -> str | None:
    row = rows[row_idx]
    for alias in aliases:
        other_idx = owner.get(alias)
        if other_idx is not None and other_idx != row_idx:
            return (f"site alias {alias} of {site_key} belongs to {rows[other_idx].box}'s box,"
                    f" not {row.box}'s ({shown(site_path)})")
    return None


def _entry_identity(raw: Any, default_wake: str) -> tuple[str, tuple[str, ...]]:
    """Read only box-identity fields (``wake`` and ``aliases``) for cross-entry matching; full
    validation of staging settings runs via ``site_entry`` on the selected box alone."""
    if not isinstance(raw, dict):
        return default_wake, ()
    fields = cast(dict[str, Any], raw)
    wake_val = fields.get("wake")
    wake = wake_val if isinstance(wake_val, str) and os.path.isabs(wake_val) else default_wake
    raw_aliases = fields.get("aliases")
    if isinstance(raw_aliases, list) and all(
        isinstance(a, str) and bool(NAME.fullmatch(a)) for a in cast(list[Any], raw_aliases)
    ):
        aliases = tuple(dict.fromkeys(cast(list[str], raw_aliases)))
    else:
        aliases = ()
    return wake, aliases


def _resolve_box(site_raw: Any, site_path: str, req_linux: str, req_win: str, roster: list[str],
                 default_wake: str, read_map: Callable[[str], str | None]) -> tuple[str, Site, bool]:
    """Resolve the request's ``linux_host`` and ``windows_host`` against the site file, the
    endpoint map and the fleet roster. Returns ``(canonical_linux_host, site, boots)``, ``boots``
    whether the box's row has a linux endpoint; SSH always uses ``site.windows_host``. Refuses
    (exit 2) on any unknown, ambiguous, or unverifiable name."""
    if not isinstance(site_raw, dict):
        die(f"execution windows-witness: the site is not one JSON object ({shown(site_path)})")
    site_dict = cast(dict[str, Any], site_raw)
    if not site_dict:
        die(f"execution windows-witness: the site names no entry for {req_linux} (accepted: none) ({shown(site_path)})")

    maps: dict[str, tuple[list[EndpointRow], dict[str, int]] | str] = {}

    def load_map(wake: str) -> tuple[list[EndpointRow], dict[str, int]] | str:
        cached = maps.get(wake)
        if cached is not None:
            return cached
        if not (os.path.isfile(wake) and os.access(wake, os.X_OK)):
            msg = f"{shown(wake)} is not an executable file; the boots and status run it"
            maps[wake] = msg
            return msg
        map_text = read_map(wake)
        if map_text is None:
            msg = f"{shown(wake)} endpoint-map failed"
            maps[wake] = msg
            return msg
        parsed_map = parse_endpoint_map(map_text)
        if isinstance(parsed_map, str):
            maps[wake] = parsed_map
            return parsed_map
        maps[wake] = parsed_map
        return parsed_map

    entries: list[tuple[str, str, int | None, tuple[str, ...], tuple[str, ...]]] = []
    map_errors: list[str] = []
    for key in site_dict:
        wake, declared_aliases = _entry_identity(site_dict[key], default_wake)
        loaded = load_map(wake)
        if isinstance(loaded, str):
            map_errors.append(loaded)
            entries.append((key, wake, None, declared_aliases, tuple(dict.fromkeys((key, *declared_aliases)))))
            continue
        rows, owner = loaded
        row_idx = owner.get(key)
        row_aliases = rows[row_idx].aliases if row_idx is not None else (key,)
        entries.append((key, wake, row_idx, declared_aliases, tuple(dict.fromkeys((*row_aliases, *declared_aliases)))))

    matched = [entry for entry in entries if req_linux in entry[4]]
    if not matched:
        verified_list: list[str] = []
        for key, wake, row_idx, declared_aliases, entry_aliases in entries:
            if row_idx is None:
                continue
            loaded_entry = maps[wake]
            assert not isinstance(loaded_entry, str)
            e_rows, e_owner = loaded_entry
            if _alias_ownership_error(key, row_idx, declared_aliases, e_rows, e_owner, site_path) is not None:
                continue
            if any(
                o_key != key and ((o_wake == wake and o_row_idx == row_idx) or any(a in o_aliases for a in entry_aliases))
                for o_key, o_wake, o_row_idx, _, o_aliases in entries
            ):
                continue
            verified_list.extend(entry_aliases)
        verified = tuple(dict.fromkeys(verified_list))
        if map_errors:
            accepted_clause = f" (accepted from readable maps: {', '.join(verified)})" if verified else ""
            die(f"execution windows-witness: the site names no entry for {req_linux}{accepted_clause};"
                f" could not read all endpoint maps: {'; '.join(dict.fromkeys(map_errors))}"
                f" ({shown(site_path)})")
        accepted_text = ", ".join(verified) if verified else "none"
        die(f"execution windows-witness: the site names no entry for {req_linux} (accepted: {accepted_text})"
            f" ({shown(site_path)})")
    if len(matched) > 1:
        keys = ", ".join(entry[0] for entry in matched)
        die(f"execution windows-witness: {req_linux} matches multiple site entries: {keys} ({shown(site_path)})")

    site_key = matched[0][0]
    if not NAME.fullmatch(site_key):
        die(f"execution windows-witness: site key {shown(site_key)} must match {NAME.pattern} ({shown(site_path)})")
    site = site_entry(site_dict, site_key, default_wake)
    if isinstance(site, str):
        die(f"execution windows-witness: {site} ({shown(site_path)})")

    loaded_sel = load_map(site.wake)
    if isinstance(loaded_sel, str):
        die(f"execution windows-witness: {loaded_sel}")
    rows, owner = loaded_sel

    problem = _row_endpoint_problem(rows, owner, site_key, site.windows_host)
    if problem:
        die(f"execution windows-witness: {problem}")

    row_idx = owner[site_key]
    row = rows[row_idx]
    alias_err = _alias_ownership_error(site_key, row_idx, site.aliases, rows, owner, site_path)
    if alias_err is not None:
        die(f"execution windows-witness: {alias_err}")
    box_aliases = tuple(dict.fromkeys((*row.aliases, *site.aliases)))

    for other_key, other_wake, other_row_idx, _, other_aliases in entries:
        if other_key == site_key:
            continue
        if other_wake == site.wake and other_row_idx == row_idx:
            die(f"execution windows-witness: the site names two entries for box {row.box}: {site_key}, {other_key}"
                f" ({shown(site_path)})")
        shared = next((alias for alias in box_aliases if alias in other_aliases), None)
        if shared is not None:
            die(f"execution windows-witness: alias {shared} matches multiple site entries: {site_key}, {other_key}"
                f" ({shown(site_path)})")

    if req_win not in box_aliases:
        accepted_text = ", ".join(box_aliases) if box_aliases else "none"
        die(f"execution windows-witness: windows_host {req_win} is not an alias of {site_key}'s box"
            f" (accepted: {accepted_text})")

    roster_matches = [entry for entry in dict.fromkeys(roster) if entry in box_aliases]
    if len(roster_matches) > 1:
        die(f"execution windows-witness: FLEET_BOXES lists {', '.join(roster_matches)}, multiple aliases of {site_key}'s box")
    if not roster_matches:
        die(f"execution windows-witness: FLEET_BOXES lists no endpoint of {site_key}'s box"
            f" (endpoints: {', '.join(row.endpoints) if row.endpoints else 'none'})")
    linux_host = roster_matches[0]
    if linux_host not in row.endpoints:
        die(f"execution windows-witness: FLEET_BOXES entry {linux_host} is not an endpoint on {row.box}'s row"
            f" of the endpoint map (endpoints: {', '.join(row.endpoints) if row.endpoints else 'none'})")
    if site.windows_host == linux_host:
        die(f"execution windows-witness: the site's {site_key}.windows_host must be the box's Windows alias,"
            f" not its fleet host {linux_host} ({shown(site_path)})")
    role = row.role_of(site.windows_host)
    if role not in WINDOWS_ROLES:
        die(f"execution windows-witness: the site's {site_key}.windows_host {site.windows_host} is {row.box}'s"
            f" {role} endpoint; it must be its {' or '.join(WINDOWS_ROLES)} route (ludics#1442) ({shown(site_path)})")
    return linux_host, site, row.has_role("linux")


def plan_of(cfg: Config, args: list[str], *, read_map: Callable[[str], str | None] | None = None) -> Plan:
    """Every read and check of WHAT IS READ, in order; a usage death (exit 2) on the first refusal."""
    parsed = parse(args)
    base = read_json(parsed.base, "the base")
    problem = assign.base_problem(base)
    if problem:
        die(f"execution windows-witness: {problem} ({shown(parsed.base)})")
    if not REPOSITORY.fullmatch(base["repository"]):
        die(f"execution windows-witness: the base's repository must be <owner>/<name> on GitHub ({shown(parsed.base)})")
    blocks = assign.read_blocks(read_text(parsed.message, "the message"), OPEN, CLOSE)
    if isinstance(blocks, str):
        die(f"execution windows-witness: {blocks} in {shown(parsed.message)}")
    if len(blocks) != 1:
        die(f"execution windows-witness: {len(blocks)} blocks in {shown(parsed.message)}; one witness per call")
    problem = block_problem(blocks[0])
    if problem:
        die(f"execution windows-witness: {problem}")
    block = cast(dict[str, Any], blocks[0])
    for path in (parsed.transcript, *(parsed.transcript + suffix for suffix in (".reserve.json", ".stage.sh", ".conclude.json"))):
        if os.path.lexists(path):
            die(f"execution windows-witness: {shown(path)} exists; name a fresh transcript")
    script = script_bytes(parsed.script)
    driver_path = os.path.join(cfg.checkout, "issue-wave", "scripts", "windows-driver.ps1")
    try:
        with open(driver_path, "rb") as f:
            driver = f.read()
    except OSError as exc:
        die(f"execution windows-witness: cannot read {shown(driver_path)}: {exc.strerror}")
    linux_host, site, boots = _resolve_box(
        read_json(parsed.site, "the site"),
        parsed.site,
        block["linux_host"],
        block["windows_host"],
        cfg.boxes.split(),
        os.path.join(cfg.checkout, "scripts", "wake-lab.sh"),
        read_map or endpoint_map,
    )
    if block["cap_seconds"] > site.max_cap:
        die(f"execution windows-witness: cap_seconds {block['cap_seconds']} is past the site's max_cap_seconds {site.max_cap}")
    request = assign.base_request(base)
    request.update({"transport": "coordinator", "request_id": block["request_id"], "execution_host": linux_host,
                    "kind": "measurement", "requested_revision": block["requested_revision"],
                    "purpose": block.get("purpose") or base.get("purpose") or f"Windows witness on {site.windows_host}"})
    alias_note = ""
    if block["linux_host"] != linux_host or block["windows_host"] != site.windows_host:
        alias_note = f" (requested {block['linux_host']}/{block['windows_host']})"
    reserve = {**request, "evidence": (f"reserved by execution windows-witness for {site.windows_host}{alias_note};"
                                       f" script sha256 {hashlib.sha256(script).hexdigest()}; transcript {parsed.transcript}"),
               **assign.base_beside(base)}  # assign.py's THE TRIAGE BASE
    return Plan(block["request_id"], linux_host, site.windows_host, block["requested_revision"],
                block["cap_seconds"], site, os.path.join(cfg.here, os.path.basename(cfg.script)), reserve,
                staging_script(site, block["request_id"], block["requested_revision"],
                               f"https://github.com/{base['repository']}.git", script, driver),
                os.path.abspath(parsed.transcript), boots)


def endpoint_map(wake: str) -> str | None:
    try:
        done = subprocess.run([wake, "endpoint-map", "--roles"], stdout=subprocess.PIPE, timeout=STATUS_CAP)  # as the boots run it
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


def interrupted(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


def cmd_windows_witness(cfg: Config, args: list[str]) -> int:
    plan = plan_of(cfg, args)
    try:
        for path, text in ((plan.transcript + ".reserve.json", json.dumps(plan.reserve, separators=(",", ":")) + "\n"),
                           (plan.transcript + ".stage.sh", plan.stage_script)):
            with open(path, "x", encoding="utf-8") as f:
                f.write(text)
        transcript = open_transcript(plan.transcript)
    except OSError as exc:
        die(f"execution windows-witness: cannot write {shown(plan.transcript)} and its side files: {exc.strerror};"
            " nothing reserved")
    term = signal.signal(signal.SIGTERM, interrupted)
    try:
        return execute(plan, transcript)
    finally:
        signal.signal(signal.SIGTERM, term)
        # Closing flushes what a full disk refused once more: that failure never replaces the exit.
        try:
            transcript.close()
        except (OSError, ValueError) as exc:
            step("transcript", f"closing it failed ({exc}); the exit above stands")


def open_transcript(path: str) -> IO[str]:
    """The transcript, created exclusively (WHAT IS READ)."""
    return open(path, "x", encoding="utf-8")

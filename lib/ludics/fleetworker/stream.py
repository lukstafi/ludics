"""``stream <box> [--archives] [--] <name> [<name> ...]`` (ludics#1474): a CLI worker's
``stream.jsonl``, whole, for a reader on this box. ``--`` ends the options (a name may start with
``-``); a box may not.

A reader of a worker's stream (``cache-misses.py --agy``) needs four of fleet-worker's rules: where
the box keeps its state (the prelude's ``STATE``: ISSUE_WAVE_STATE, a leading literal ``$HOME/``
expanded on the box), whether the box is this one (``transport.is_local``), how ``launch --replace``
names an archived record (``replaced/<name>-<stamp>``, ``workers.STAMP_ERE``) and how a far side is
reached (``transport.run_on``). A copy of them outside this package drifted three times in one
review (ludics#1473), so the read is this verb and the rules stay here. Read-only: no lease, no
lock, nothing written on either side; peek-style, as ``status`` and ``log`` are.

THE OUTPUT. One JSON object per line on stdout (ASCII, so no reader meets a raw line separator), per
stream, in the order of the names given, each name's current record first, then (``--archives``)
each archive in name order, which is time order:

  worker   the name given
  archive  null for the current record, ``workers/<name>/``; else the archive's directory name under
           ``replaced/``, ``<name>-<stamp>`` (only that shape: ``w-1`` never takes ``w-1-followup``'s)
  path     the stream's path under the box's state directory
  read     true when the whole file was read, its bytes then in ``text`` (UTF-8, an undecodable byte
           as U+FFFD); false with ``why``: ``absent`` (the current record has no stream; an archive
           with none is not listed), ``read exit <n>`` (the box could not read it),
           ``cut short`` / ``garbled`` (its frame did not arrive whole), ``replaced during the read``
           (every record of a worker whose archives changed while it was read: a ``launch
           --replace`` moved its record, so its current stream may be read again as an archive),
           ``the archive directory could not be listed`` (one record, archive ``*``, path
           ``replaced/``: its archives are unknown, never taken as none)

Exit: 0 every stream listed was read; 1 one was not (every record still printed), or the far side
failed (nothing printed, its own words on stderr); 3 the box has no state directory, ``STREAM UNKNOWN
<box>: ...`` on stderr; 4 the box never answered, ``STREAM UNREACHABLE <box>`` on stderr; 2 usage.
Nothing but records is ever on stdout.

THE WIRE (the far side's stdout, parsed here and nowhere else). Line-based, each stream's bytes
base64-encoded, so no byte of a stream can be taken for a frame line, and a file that grows or is
replaced while it is read is still one consistent frame. A frame line starts with ``#``, outside
base64's alphabet:

  # stream <name> <archive or -> <path>      then the base64 lines, then
  # end <status>                             the encoder's exit status (0: the whole file)
  # absent <name>                            the current record has no stream file
  # unlisted <name>                          ``replaced/`` exists but one of the name's two
                                             listings of it failed
  # replaced <name>                          the name's archive directories after its read are not
                                             the ones before it

The far side needs bash and base64 (coreutils, macOS, Git Bash), no Python.
"""

import base64
import binascii
import json
import sys
from typing import Any

from ludics.fleetworker.config import Config
from ludics.fleetworker.identity import die
from ludics.fleetworker.transport import err, prelude, run_on
from ludics.fleetworker.workers import STAMP_ERE, valid_name

USAGE = "stream <box> [--archives] [--] <name> [<name> ...]"

# The far side. Args: STAMP_ERE, archives (1 or 0), then the names. The state directory is the
# prelude's STATE; a missing one is UNKNOWN (exit 3), not an empty answer.
STREAM = r"""ere="$1" archives="$2"; shift 2
[ -d "$STATE" ] || { printf '%s\n' "STREAM UNKNOWN $BOX: no state directory $STATE" >&2; exit 3; }
frame() {
  printf '# stream %s %s %s\n' "$1" "$2" "$3"
  base64 < "$STATE/$3" 2>/dev/null; rc=$?
  printf '\n# end %s\n' "$rc"
}
# The name's own archive directories, one a line, in name order (time order); status 1 when
# replaced/ exists but cannot be listed, so no listing that failed is ever taken for none.
archives_of() {
  local f dir
  [ -e "$STATE/replaced" ] || return 0
  [ -d "$STATE/replaced" ] && [ -r "$STATE/replaced" ] && [ -x "$STATE/replaced" ] || return 1
  for f in "$STATE/replaced/$1"-*/; do
    [ -d "$f" ] || continue
    dir=${f%/}; dir=${dir##*/}
    [[ ! ${dir#"$1"-} =~ ^${ere}$ ]] || printf '%s\n' "$dir"
  done
  return 0
}
for name; do
  listed=1 before=""
  [ "$archives" = 0 ] || before=$(archives_of "$name") || listed=0
  if [ -f "$WORKERS/$name/stream.jsonl" ]; then frame "$name" - "workers/$name/stream.jsonl"; else printf '# absent %s\n' "$name"; fi
  [ "$archives" = 1 ] || continue
  for dir in $before; do
    [ ! -f "$STATE/replaced/$dir/stream.jsonl" ] || frame "$name" "$dir" "replaced/$dir/stream.jsonl"
  done
  after=$(archives_of "$name") || listed=0
  if [ "$listed" = 0 ]; then printf '# unlisted %s\n' "$name"
  # A `launch --replace` between the two listings moved the record read above: say so.
  elif [ "$after" != "$before" ]; then printf '# replaced %s\n' "$name"; fi
done
"""


def records(out: str) -> list[dict[str, Any]]:
    """THE WIRE's frames as THE OUTPUT's records, in order. A frame with no ``# end`` line (the far
    side stopped mid-file) is ``cut short``; one whose body is not base64 is ``garbled``; any other
    line outside a frame is skipped."""
    recs: list[dict[str, Any]] = []
    moved: set[str] = set()
    lines = out.split("\n")
    i = 0
    while i < len(lines):
        words = lines[i].split(" ")
        i += 1
        if words[:2] == ["#", "replaced"] and len(words) == 3:
            moved.add(words[2])
            continue
        if words[:2] == ["#", "unlisted"] and len(words) == 3:
            recs.append({"worker": words[2], "archive": "*", "path": "replaced/", "read": False,
                         "why": "the archive directory could not be listed"})
            continue
        if words[:2] == ["#", "absent"] and len(words) == 3:
            recs.append({"worker": words[2], "archive": None, "path": f"workers/{words[2]}/stream.jsonl",
                         "read": False, "why": "absent"})
            continue
        if words[:2] != ["#", "stream"] or len(words) != 5:
            continue
        rec: dict[str, Any] = {"worker": words[2], "archive": None if words[3] == "-" else words[3], "path": words[4]}
        body: list[str] = []
        while i < len(lines) and not lines[i].startswith("#"):
            body.append(lines[i])
            i += 1
        end = lines[i].split(" ") if i < len(lines) else []
        if len(end) != 3 or end[:2] != ["#", "end"]:
            recs.append({**rec, "read": False, "why": "cut short"})
            continue
        i += 1
        if end[2] != "0":
            recs.append({**rec, "read": False, "why": f"read exit {end[2]}"})
            continue
        try:
            data = base64.b64decode("".join(body), validate=True)
        except (binascii.Error, ValueError):
            recs.append({**rec, "read": False, "why": "garbled"})
            continue
        recs.append({**rec, "read": True, "text": data.decode("utf-8", "replace")})
    return [{"worker": r["worker"], "archive": r["archive"], "path": r["path"], "read": False,
             "why": "replaced during the read"} if r["worker"] in moved else r for r in recs]


def cmd_stream(cfg: Config, args: list[str]) -> int:
    archives, words, ended = False, list[str](), False
    for word in args:
        if ended or not word.startswith("-"):
            words.append(word)
        elif word == "--":
            ended = True
        elif word == "--archives":
            archives = True
        else:
            die(f"stream: unknown option {word} ({USAGE})")
    if len(words) < 2:
        die(f"stream: <box> <name> required ({USAGE})")
    box, names = words[0], list(dict.fromkeys(words[1:]))
    # A box word reaches ssh's own argv (run_on): one starting with `-` would be an ssh option.
    if box.startswith("-"):
        die(f"stream: {box} is no box ({USAGE})")
    for name in names:
        if not valid_name(name):
            die("stream: name must be [A-Za-z0-9._-]+, not starting with a dot")
    done = run_on(cfg, box, prelude(cfg, box) + STREAM, [STAMP_ERE, "1" if archives else "0", *names], capture=True)
    if done.refused:  # ludics#1528: a read that changed nothing, so the refusal is the verb's own
        err(f"STREAM REFUSED {box}: ssh refused it before connecting ({done.refused})")
        return 2
    if done.unreachable:
        err(f"STREAM UNREACHABLE {box}")
        return 4
    if done.rc != 0:
        if done.rc != 3:
            err(f"STREAM FAILED {box}: its far side exited {done.rc}")
        return 3 if done.rc == 3 else 1
    recs = records(done.out)
    # Each name's current record is answered for, even when the far side's answer stopped short.
    answered = {r["worker"] for r in recs if r["archive"] is None}
    recs += [{"worker": n, "archive": None, "path": f"workers/{n}/stream.jsonl", "read": False, "why": "cut short"}
             for n in names if n not in answered]
    for rec in recs:
        sys.stdout.write(json.dumps(rec) + "\n")
    return 0 if all(r["read"] for r in recs) else 1

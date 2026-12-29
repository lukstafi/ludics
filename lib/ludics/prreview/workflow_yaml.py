"""The workflow-file readers, ported once from pr-review.sh: `base` settles a tip's absence with
them, and the paths-ignore recognition (``checks``/``merge``, workflows.py) reads files with them.

Positive path filters (#1859), closed list for ``positive_paths`` (``push_paths``: push's) only:
* In a valid workflow's block on: (or "on":), a plain event key and its paths: key. Read a nonempty
  indented block list or one-line flow list, optionally anchored, or, under push:, one whole-list alias to
  an earlier pull_request.paths list there. For an alias, require one literal &name in the
  file (even a second occurrence in a comment refuses). Names use _IDENT.
* Items are one-line plain or single/double quoted paths, with ASCII letters, digits, dot,
  slash, underscore, hyphen and the * and ** wildcards. Quote a leading star. No empty, . or
  .. path components, escapes, item aliases, negation, other glob syntax, merge keys or
  general YAML expansion. The scanner assumes valid mappings, requires aligned list items,
  skips comments and stops after the on block.
* An unrecognised mapping gives no proof. An unsupported list raises UnsupportedPaths.
  Dropping even one unsupported pattern could turn a match into a proof of absence.

paths-ignore filters (#2234), closed list for ``workflow_filter``:
* on: (or "on":) at column 0, the event a direct child of it and the filter a direct child of the
  event. The first child sets its level's column. Every key met at either level is plain (_IDENT),
  a sibling of the filter also quoted; and the three on the way to the list hold nothing on their
  own line but, for on: and the event, a comment. Deeper lines are another key's value, a description's text included, and are skipped,
  as are the dashes of a sibling filter's list at that filter's own column.
* The filter is a one-line flow list, or a block list whose dashes share one column, which may be
  the filter key's own. Items are single/double quoted, or plain ones that start with no YAML
  indicator (_INDICATOR: an unquoted leading star is an alias, not a glob, and & an anchor); any
  other item refuses the whole filter. ``glob_ere`` says which patterns are read.
* Anything else is None, no proof: whole-list anchors and aliases, merge keys, a quoted event or
  filter, flow mappings. A valid file may be refused, an alias among its items included, and
  ``checks``/``merge`` then hold its run-less head past the run-creation grace too, never ABSENT
  (decided in #2234): a pattern not known may be a negation, so the others prove nothing. Valid mappings are assumed: a repeated key is not looked for, nor a quoted
  scalar whose continuation is indented less than YAML allows.

Two narrow state machines over a workflow file's text, and the path-filter translation:

  workflow_filter  ``WORKFLOW_YAML_FILTER``: the aligned items of ``on: <want>: <seq>``
  workflow_keys    ``WORKFLOW_KEYS``: the keys at one level of the ``on:`` block
  glob_ere         ``glob_ere``: one GitHub path filter as an anchored regular expression
  paths_ignore_covers ``paths_ignore_covers``: every changed path matches some pattern

Every one of them REFUSES (returns None or False) rather than guesses, for the reason the shell's
comments give at length: a refusal costs the absence grace, a guess settles for an older green
over an unbuilt tip. The shell ran the two readers as awk programs. Both now treat a comment
after on: as an empty value. They keep awk's unusual semantics (``split`` of an empty string
yields nothing; ``exit`` inside a rule still runs the END block). ``head_within_paths_ignore``
(``checks``/``merge``, ludics-lite#176) reads files with the same two programs.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_IDENT_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*[ ]*:")
_SIBLING_KEY = re.compile(r"""(["']?)""" + _IDENT.pattern + r"""\1[ ]*:""")
# What a plain item cannot start with, or starts another node by.
_INDICATOR = re.compile(r"""[&*!|>%@`{}\[\]#]|[-?:](?: |$)""")
_ON_KEY = re.compile(r'(on|"on")[ ]*:')
_FLOW = re.compile(r"\[.*\]")


def _ind_of(s: str) -> int:
    """awk ``ind_of``: the index of the first non-space, or -1."""
    for i, c in enumerate(s):
        if c != " ":
            return i
    return -1


def _unquote(s: str) -> str:
    """awk ``unquote``: trim spaces, then drop ONE matching pair of quotes around the whole."""
    s = s.strip(" ")
    if len(s) >= 2 and s[0] in ("'", '"') and s[-1] == s[0]:
        s = s[1:-1]
    return s


def _awk_split(s: str) -> list[str]:
    """awk ``split(s, parts, ",")``: an EMPTY string has no fields at all."""
    return [] if s == "" else s.split(",")


@dataclass(frozen=True)
class _Line:
    ind: int
    key: str
    rest: str


def _lines(text: str) -> Iterator[_Line | None]:
    """The records both programs read, preprocessed as their shared main rule does: trailing
    spaces and CRs dropped, empty lines and comment lines skipped. A line holding a TAB yields
    None, which the readers take as a refusal. So does one holding a CR anywhere but at its end:
    YAML breaks a line there too, so what follows it can be a trigger this would read as part of
    the line. LF, CRLF and CR are the only breaks looked for (YAML 1.1's NEL, LS and PS are not).
    Lazily, as awk reads: the programs' first rule refuses either only on a line they reach, and
    both ``exit`` once they leave the part of the file they read, so a tab further down (a heredoc
    under ``jobs:``) is never seen."""
    for raw in text.split("\n"):
        # A CR that ends the text is a CRLF whose LF a shell's $(...) dropped.
        if "\t" in raw or "\r" in raw.removesuffix("\r"):
            yield None
            return
        line = re.sub(r"[ \r]+$", "", raw)
        if line == "":
            continue
        ind = _ind_of(line)
        key = line[ind:]
        if key.startswith("#"):
            continue
        rest = re.sub(r"^[^:]*:", "", key, count=1)
        rest = re.sub(r"^[ ]+", "", rest, count=1)
        rest = re.sub(r"[ ]+#.*$", "", rest, count=1)
        yield _Line(ind, key, rest)


def _no_value(rest: str) -> bool:
    """A key with nothing after its colon but (perhaps) a comment."""
    return rest == "" or rest.startswith("#")


def _is_item(line: _Line) -> bool:
    return line.key == "-" or line.key.startswith("- ")


def _item_column(line: _Line, column: int) -> int | None:
    """The column every item of one block list shares (``column`` is -1 before the first item),
    or None for a line elsewhere: YAML folds a deeper dash into the plain or quoted item above
    it, so reading it as an item of its own would invent a pattern the filter does not have."""
    return line.ind if column in (-1, line.ind) else None


def workflow_filter(text: str, want: str, seq: str) -> list[str] | None:
    """The items of ``on: <want>: <seq>`` in a workflow file, or None when they cannot be
    established (the file is not in the module header's closed list, or the key is not there).
    ``want`` and ``seq`` are matched as the awk program matched them: as regular expressions
    anchored at the key's start."""
    want_re = re.compile("^" + want + "[ ]*:")
    seq_re = re.compile("^" + seq + "[ ]*:")
    pats: list[str] = []
    state = 0
    on_ind = push_ind = seq_ind = 0
    ev_ind = kw_ind = item_ind = -1
    ok = False
    bad = False

    def emit(item: str) -> bool:
        if _INDICATOR.match(item.strip(" ")):
            return False
        item = _unquote(item)
        if item == "":
            return False
        pats.append(item)
        return True

    for ln in _lines(text):
        if ln is None:
            bad = True
            break
        if state == 0:
            if ln.ind == 0 and _ON_KEY.match(ln.key):
                if not _no_value(ln.rest):
                    bad = True
                    break
                state, on_ind = 1, ln.ind
            continue
        if state == 1:
            if ln.ind <= on_ind:
                bad = True
                break
            if ev_ind < 0:
                ev_ind = ln.ind
            if ln.ind > ev_ind:
                continue
            if ln.ind < ev_ind or not _IDENT_KEY.match(ln.key):
                bad = True
                break
            if want_re.search(ln.key):
                if not _no_value(ln.rest):
                    bad = True
                    break
                state, push_ind = 2, ln.ind
            continue
        if state == 2:
            if ln.ind <= push_ind:
                bad = True
                break
            # A list may stand at its own key's column: the dashes there are the sibling's above.
            if kw_ind >= 0 and (ln.ind > kw_ind or ln.ind == kw_ind and _is_item(ln)):
                continue
            if kw_ind < 0:
                kw_ind = ln.ind
            if ln.ind < kw_ind or not _SIBLING_KEY.match(ln.key):
                bad = True
                break
            if seq_re.search(ln.key):
                if ln.rest == "":
                    state, seq_ind = 3, ln.ind
                    continue
                if _FLOW.fullmatch(ln.rest):
                    for part in _awk_split(ln.rest[1:-1]):
                        if not emit(part):
                            bad = True
                            break
                    else:
                        ok = True
                    break
                bad = True
                break
            continue
        # state 3: the block sequence's items
        if _is_item(ln):
            column = _item_column(ln, item_ind)
            if column is None or not emit(ln.key[1:]):
                bad = True
                break
            item_ind = column
            continue
        if ln.ind <= seq_ind:
            ok = True
            break
        bad = True
        break
    if state == 3 and not bad:
        ok = True
    if bad or not ok or not pats:
        return None
    return pats


def workflow_keys(text: str, want: str = "") -> list[str] | None:
    """The keys a workflow file declares at one level of its ``on:`` block: the trigger events
    (``want`` empty), or the keys under the event ``want``. None when they cannot be established.
    Under a named event no keys at all is an answer (an empty list); at the ``on:`` level it is
    not, since a workflow with no trigger is a file this has misread."""
    keys: list[str] = []
    state = 0
    on_ind = want_ind = 0
    ev_ind = kw_ind = -1
    ok = False
    bad = False

    def emit(item: str) -> bool:
        item = _unquote(item)
        if not _IDENT.fullmatch(item):
            return False
        keys.append(item)
        return True

    def key_name(key: str) -> str:
        return re.sub(r"[ ]*:.*$", "", key, count=1)

    for ln in _lines(text):
        if ln is None:
            bad = True
            break
        if state == 0:
            if ln.ind == 0 and _ON_KEY.match(ln.key):
                on_ind = ln.ind
                if _no_value(ln.rest):
                    state = 1
                    continue
                # `on: push` and `on: [push, ...]` declare events and NOTHING under them.
                if _FLOW.fullmatch(ln.rest):
                    if want == "":
                        for part in _awk_split(ln.rest[1:-1]):
                            if not emit(part):
                                bad = True
                                break
                        else:
                            ok = True
                    else:
                        ok = True
                    break
                if want == "":
                    if not emit(ln.rest):
                        bad = True
                        break
                ok = True
                break
            continue
        if state == 1:
            if ln.ind <= on_ind:
                ok = True
                break
            if ev_ind < 0:
                ev_ind = ln.ind
            if ln.ind < ev_ind:
                bad = True
                break
            if ln.ind > ev_ind:
                continue
            if not _IDENT_KEY.match(ln.key):
                bad = True
                break
            k = key_name(ln.key)
            if want == "":
                if not emit(k):
                    bad = True
                    break
                continue
            if k == want:
                state, want_ind = 2, ln.ind
            continue
        # state 2: the keys under the named event
        if ln.ind <= want_ind:
            ok = True
            break
        if kw_ind < 0:
            kw_ind = ln.ind
        if ln.ind < kw_ind:
            bad = True
            break
        if ln.ind > kw_ind:
            continue
        if not _IDENT_KEY.match(ln.key):
            bad = True
            break
        if not emit(key_name(ln.key)):
            bad = True
            break
    if not bad and state in (1, 2):
        ok = True
    if bad or not ok:
        return None
    # An `on:` MAPPING that never reached the named event did not declare it.
    if want != "" and state == 1:
        return None
    if want == "" and not keys:
        return None
    return keys


_GLOB_CHARS = re.compile(r"[A-Za-z0-9._/*-]+")


def glob_ere(pattern: str, *, positive: bool = False) -> str | None:
    """One GitHub path filter as a regular expression anchored at both ends, or None for a
    pattern this translation does not carry: ``**`` is any run of characters, ``*`` any run within
    one path segment, and every other construct of the cheat sheet is refused, since each can only
    widen what counts as ignored."""
    if not _GLOB_CHARS.fullmatch(pattern):
        return None
    out: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 2] == "**":
                # A positive proof must see docs/a.md under docs/**/*.md. Requiring at least
                # one directory here was conservative only in the paths-ignore direction.
                if positive and pattern.startswith("**/", i) and (i == 0 or pattern[i - 1] == "/"):
                    out.append("(?:.*/)?")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif c == ".":
            out.append("\\.")
        else:
            out.append(c)
        i += 1
    return "^" + "".join(out) + "$"


class UnsupportedPaths(ValueError):
    """A positive path filter that cannot prove absence."""


def _event_paths(text: str, event: str, *, before_push: bool = False) -> tuple[str, list[str]]:
    """The paths value and its block items. Only direct children can define an anchor
    or use it. ``before_push``: for an alias source, stop at push so a forward reference cannot bind."""
    on = False
    event_ind = key_ind = paths_ind = item_ind = -1
    active = False
    items: list[str] = []
    value = ""
    for line in _lines(text):
        if line is None:
            raise UnsupportedPaths("tab or bare carriage return in workflow trigger")
        if not on:
            on = line.ind == 0 and bool(_ON_KEY.match(line.key)) and _no_value(line.rest)
            continue
        if line.ind == 0:
            break
        if event_ind < 0:
            event_ind = line.ind
        if paths_ind >= 0:
            if line.ind <= paths_ind:
                break
            column = _item_column(line, item_ind)
            if column is None or not line.key.startswith("- "):
                raise UnsupportedPaths("expected one path per list item")
            item_ind = column
            items.append(re.sub(r" +#.*$", "", line.key[2:]).strip(" "))
        elif line.ind == event_ind:
            if active or (before_push and re.match(r"push *:", line.key)):
                break
            active = bool(re.match(event + " *:", line.key)) and _no_value(line.rest)
        elif active:
            if key_ind < 0:
                key_ind = line.ind
            if line.ind == key_ind and re.match(r"paths *:", line.key):
                paths_ind, value = line.ind, line.rest
    return value, items


def push_paths(text: str) -> list[re.Pattern[str]] | None:
    return positive_paths(text, "push")


def positive_paths(text: str, event: str) -> list[re.Pattern[str]] | None:
    """The event's ``paths:``, or None where the reader finds none. Compile the entire positive list
    before asking about any changed file."""
    keys = workflow_keys(text, event) or []
    if "paths" not in keys:
        return None
    if keys.count("paths") != 1 or "paths-ignore" in keys:
        raise UnsupportedPaths(f"expected one {event} paths filter")
    value, items = _event_paths(text, event)
    if event == "push" and value.startswith("*"):
        anchor = "&" + value[1:]
        source, source_items = _event_paths(text, "pull_request", before_push=True)
        if (items or not _IDENT.fullmatch(value[1:]) or text.count(anchor) != 1
                or source.split(" ", 1)[0] != anchor):
            raise UnsupportedPaths("unresolved or ambiguous paths alias")
        value, items = source, source_items
    if value.startswith("&"):
        value = re.sub(r"^&" + _IDENT.pattern + r"(?: +|$)", "", value)
    if not items and _FLOW.fullmatch(value):
        items = _awk_split(value[1:-1])
    elif not _no_value(value) or not items:
        raise UnsupportedPaths("expected a paths sequence")
    patterns: list[re.Pattern[str]] = []
    for item in items:
        if item.lstrip(" ").startswith("*"):
            raise UnsupportedPaths("alias inside paths list")
        pattern = _unquote(item)
        if pattern.startswith("!"):
            raise UnsupportedPaths("unsupported ! negation in paths")
        ere = glob_ere(pattern, positive=True)
        if ere is None or any(part in ("", ".", "..") for part in pattern.split("/")):
            raise UnsupportedPaths("unsupported paths pattern")
        patterns.append(re.compile(ere))
    if not patterns:
        raise UnsupportedPaths("empty paths list")
    return patterns


def paths_miss(patterns: list[re.Pattern[str]], files: list[str]) -> bool:
    """No changed path matches a ``positive_paths`` list. The names are @tsv fields: an escaped one
    cannot prove a non-match, nor can an empty list."""
    return bool(files) and all("\\" not in f and not any(p.search(f) for p in patterns) for f in files)


def paths_ignore_covers(patterns: list[str], files: list[str]) -> bool:
    """Every changed path matches some pattern. EVERY pattern is translated before anything is
    matched, so one that does not translate fails the whole question rather than just itself."""
    pats = [p for p in patterns if p]
    paths = [f for f in files if f]
    if not pats or not paths:
        return False
    eres: list[re.Pattern[str]] = []
    for p in pats:
        ere = glob_ere(p)
        if ere is None:
            return False
        eres.append(re.compile(ere))
    return all(any(e.search(f) for e in eres) for f in paths)

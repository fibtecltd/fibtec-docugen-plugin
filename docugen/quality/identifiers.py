"""A2: do the identifiers the documents name exist in the source?

Identifier-shaped tokens are taken from prose, code spans and tables (never from fenced code, and never from the
``## Sources`` list, which A1a covers): ``snake_case``, ``CamelCase``, ``ENV_VARS``, bare names in code spans,
file and directory paths, and ``--flags``. Each distinct token is looked up once, however often it is written:

* an identifier or an ENV_VAR must be a whole word somewhere in the source's text files;
* a ``--flag`` must occur as written;
* a path must be a file or directory of the source (or of the documents themselves: ``diagrams/x.svg``), whole or
  as a tail starting at a "/" (``flow.py`` and ``session_api/flow.py`` both name ``api/.../session_api/flow.py``).
  An extensionless ``a/b`` in a code span is checked only if ``a`` is a top-level name of the tree, so that a list
  of alternatives such as ``read/write`` is not taken for a path.

External names (``external_names``) are excluded and counted. Routes, such as ``/sessions/{id}``, are NOT checked in
this version.

The index is built by scanning the text files once and keeping only the words the documents ask about: the answer
is the same as with a full token index, in memory proportional to the documents and one source file. If the text
that would have to be read is over 64 MiB the component is not_measured; a file over 1 MiB is skipped and counted
(``skipped_large``). When the documents lie inside the source tree they are NOT part of the index: a document
cannot vouch for itself.

The same index answers A3 (diagram labels): ``check`` takes the tokens the diagrams ask about as ``extra`` and returns
the ``SourceIndex`` it built, and ``verdict`` is the one rule that says whether a token is in it, so a name in a
diagram and a name in a sentence are judged by the same lookup. ``extra`` only adds to what is scanned for: A2's own
numbers do not depend on it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from ..verify.common import Finding
from .external_names import is_external
from .fs import (MAX_FILE_BYTES, MAX_TOTAL_BYTES, Budget, Listing, NoSourceText, OverLimit, is_binary_name,
                 looks_binary, read_regular)
from .mdparse import ParsedDoc
from .model import Component
from .tokens import IdentToken, fragments, identifier_tokens

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FLAG_IN_TEXT = re.compile(r"--[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]")
_NAME_IN_TEXT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_PATH_KINDS = ("file", "dir", "slash")


@dataclass
class _Seen:
    kind: str
    doc: str
    line: int
    occurrences: int = 1


@dataclass
class SourceIndex:
    """What a scan of the source found for the tokens asked about, and the paths of both trees (for path lookups)."""

    idents: set[str]
    flags: set[str]
    names: set[str]
    suffixes: set[str]
    top: set[str]
    files_read: int = 0


@dataclass
class IdentResult:
    component: Component
    findings: list[Finding] = field(default_factory=list)
    index: SourceIndex | None = None


PLACEHOLDER = "placeholder"        # a pattern the author wrote (``{id}``, ``docugen-ENV-box``): not a name, not looked up
SLASH_IGNORED = "slash_ignored"    # ``a/b`` in a code span whose first part is not in the tree: an alternatives list
FOUND = "found"
MISSING = "missing"


def verdict(index: SourceIndex, group: str, kind: str, value: str) -> str:
    """One token against the index: ``placeholder``, ``slash_ignored`` (neither is counted), ``found`` or ``missing``.

    ``group`` is ``ident``, ``flag`` or ``path`` (files, directories and ``a/b`` names); ``kind`` is the token's own
    kind (``file``, ``dir``, ``slash``, ...).
    """
    if fragments(value) is not None:
        return PLACEHOLDER
    if group == "path" and kind == "slash" and value.split("/", 1)[0] not in index.top:
        return SLASH_IGNORED
    if group == "ident":
        ok = value in index.idents
    elif group == "flag":
        ok = value in index.flags
    else:
        ok = value in index.suffixes or (kind == "file" and value.rsplit("/", 1)[-1] in index.names)
    return FOUND if ok else MISSING


def collect(docs: Sequence[ParsedDoc], budget: Budget) -> tuple[dict[tuple[str, str], _Seen], int, int]:
    """(distinct tokens -> first place, occurrences of external names, distinct external names)."""
    seen: dict[tuple[str, str], _Seen] = {}
    external_occ = 0
    external_names: set[str] = set()
    for doc in docs:
        budget.check()
        for n, line in doc.body:
            for tok in identifier_tokens(line):
                if is_external(tok.value):
                    external_occ += 1
                    external_names.add(tok.value.lower())
                    continue
                key = _key(tok)
                got = seen.get(key)
                if got is None:
                    seen[key] = _Seen(tok.kind, doc.path, n)
                else:
                    got.occurrences += 1
    return seen, external_occ, len(external_names)


def _key(tok: IdentToken) -> tuple[str, str]:
    group = "path" if tok.kind in _PATH_KINDS else tok.kind
    return group, tok.value


def scan_source(listing: Listing, idents: set[str], flags: set[str], names: set[str], budget: Budget,
                exclude_prefix: str | None) -> tuple[set[str], set[str], set[str], int]:
    """(identifiers, flags, file names found, files read). Stops as soon as everything asked for has been found."""
    found_idents: set[str] = set()
    found_flags: set[str] = set()
    found_names: set[str] = set()
    read = 0
    todo_idents = set(idents)
    todo_flags = set(flags)
    todo_names = set(names)
    for rel in sorted(listing.files):
        if not todo_idents and not todo_flags and not todo_names:
            break
        budget.check()
        if listing.files[rel] > MAX_FILE_BYTES or is_binary_name(rel):
            continue
        if exclude_prefix and (rel == exclude_prefix or rel.startswith(exclude_prefix + "/")):
            continue
        data = read_regular(listing.root, rel, MAX_FILE_BYTES)
        if data is None or len(data) > MAX_FILE_BYTES or looks_binary(data):
            continue
        read += 1
        text = data.decode("utf-8", errors="replace")
        if todo_idents:
            hit = todo_idents & set(_WORD.findall(text))
            if hit:
                found_idents |= hit
                todo_idents -= hit
        if todo_flags and "--" in text:
            hit = todo_flags & set(_FLAG_IN_TEXT.findall(text))
            if hit:
                found_flags |= hit
                todo_flags -= hit
        if todo_names:
            hit = todo_names & set(_NAME_IN_TEXT.findall(text))
            if hit:
                found_names |= hit
                todo_names -= hit
    return found_idents, found_flags, found_names, read


def check(docs: Sequence[ParsedDoc], docs_listing: Listing, source: Listing, mount: str, budget: Budget,
          exclude_prefix: str | None = None, extra: Iterable[tuple[str, str, str]] = ()) -> IdentResult:
    """A2 over ``docs``. ``extra`` are (group, kind, value) tokens other checks (A3) want looked up in the same scan."""
    candidate_bytes = source.text_candidate_bytes()
    if candidate_bytes > MAX_TOTAL_BYTES:
        raise OverLimit
    if candidate_bytes == 0:
        raise NoSourceText
    seen, external_occ, external_distinct = collect(docs, budget)
    # where the documents themselves sit: ``docs/`` in a delivery, ``mount`` (and its parents) in a repository
    prefixes = {"docs"} | ({mount} if mount else set())
    extra_dirs = {"/".join(mount.split("/")[:i]) for i in range(1, len(mount.split("/")) + 1)} if mount else set()
    suffixes = source.suffix_paths() | docs_listing.suffix_paths()
    for pre in sorted(prefixes):
        suffixes |= docs_listing.suffix_paths(pre)
    for d in extra_dirs:
        parts = d.split("/")
        suffixes |= {"/".join(parts[i:]) for i in range(len(parts))}
    top = {p.split("/", 1)[0] for p in (source.files.keys() | source.dirs)}
    top |= {p.split("/", 1)[0] for p in (docs_listing.files.keys() | docs_listing.dirs)}
    top |= {p.split("/", 1)[0] for p in extra_dirs}
    asked = [(g, info.kind, v) for (g, v), info in seen.items()]
    asked.extend(extra)
    idents = {v for (g, _k, v) in asked if g == "ident" and fragments(v) is None}
    flags = {v for (g, _k, v) in asked if g == "flag"}
    # a file name the tree does not hold may still be a name the code writes (a runtime output such as delivery.json)
    names = {v.rsplit("/", 1)[-1] for (g, k, v) in asked
             if g == "path" and k == "file" and v not in suffixes and fragments(v) is None}
    found_idents, found_flags, found_names, files_read = scan_source(source, idents, flags, names, budget, exclude_prefix)
    index = SourceIndex(found_idents, found_flags, found_names, suffixes, top, files_read)

    findings: list[Finding] = []
    counts = {"ident": [0, 0], "path": [0, 0], "flag": [0, 0]}     # [checked, found]
    slash_ignored = placeholder_ignored = 0
    occurrences = 0
    for (group, value), info in sorted(seen.items()):
        got = verdict(index, group, info.kind, value)
        if got == PLACEHOLDER:
            placeholder_ignored += 1          # ``docugen-ENV-box``, ``out/TENANT/SESSION/x.json``: a pattern, not a name
            continue
        if got == SLASH_IGNORED:
            slash_ignored += 1
            continue
        counts[group][0] += 1
        occurrences += info.occurrences
        if got == FOUND:
            counts[group][1] += 1
        else:
            findings.append(Finding(f"{group}-not-found", "named in the documents, not in the source", info.doc, info.line))
    checked = sum(c[0] for c in counts.values())
    found = sum(c[1] for c in counts.values())
    skipped_large = sum(1 for rel, size in source.files.items() if size > MAX_FILE_BYTES and not is_binary_name(rel))
    detail: dict[str, int | float | bool | str] = {
        "distinct_checked": checked, "found": found,
        "idents_checked": counts["ident"][0], "idents_found": counts["ident"][1],
        "paths_checked": counts["path"][0], "paths_found": counts["path"][1],
        "flags_checked": counts["flag"][0], "flags_found": counts["flag"][1],
        "occurrences": occurrences, "external_excluded": external_distinct, "external_occurrences": external_occ,
        "slash_ignored": slash_ignored, "placeholder_ignored": placeholder_ignored, "skipped_large": skipped_large, "files_read": files_read,
    }
    return IdentResult(Component.precision("A2", found, checked, detail), findings, index)

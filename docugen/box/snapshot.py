"""The source snapshot block: what the pipeline, not the model, says about which source the documents describe.

The documents describe the repository as it stood when the session's source was taken, which is not when the agent ran, and the
agent cannot be trusted to say which snapshot that was (it does not know, and a hostile repository can tell it what to write). So
trusted code writes a short block right after the level-1 title of ``docs/README.md``, the index and first page of every delivery:
the source (a GitHub commit, or the SHA-256 of the uploaded zip), when it was taken (``DOCUGEN_SOURCE_TAKEN_AT``, optional), when the
documents were generated, the generator's release, and one fixed sentence saying what the documents do not claim.

``session.post_step`` calls this on its private copy of the documents, never on the agent's own directory, and before the manifest
is built or any PDF printed, so the manifest's hashes, the PDFs and the archive all carry the block.

The block is a Markdown blockquote with no HTML, so it passes ``docugen.verify.md_policy``. Whatever the agent wrote that starts the
same way is removed first (the whole blockquote it is in), so the block cannot be forged or doubled, and putting it in twice gives the
same bytes. The text is here, once, in the constants below: a test pins it.

Standard library only.
"""

from __future__ import annotations

import os
import re
from datetime import datetime

from docugen.verify.manifest import list_tree

from .provenance import SourceInfo

README_PATH = "docs/README.md"
DEFAULT_TITLE = "# Documentation"   # the title of a README the pipeline has to make because the agent wrote none
HEADER = "> **Source snapshot** (written by the pipeline, not by the model)"
CAVEAT = "These documents describe that snapshot only; the source may have changed since, and nothing here checks that the text is accurate."
NOT_RECORDED = "not recorded"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_TAKEN_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_QUOTE = re.compile(r"[ \t]*>")
# A line that opens a snapshot block, as the pipeline writes it or near enough (spacing, case, a colon, nesting, ** or __): the whole
# blockquote that holds such a line is the agent's imitation and goes.
_FORGED = re.compile(r"[ \t]*(?:>[ \t]*)+(\*\*|__)[ \t]*source[ \t]+snapshot[ \t]*:?[ \t]*\1", re.IGNORECASE)
_TITLE = re.compile(r" {0,3}#[ \t]+\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def taken_at_text(value: str | None) -> str:
    """``value`` if it is a time of the form ``YYYY-MM-DDTHH:MM:SSZ`` that exists on the calendar, else ``not recorded``.

    The value comes from the orchestrator's environment and is printed into a document, so it is held to exactly one shape. A time
    that is absent or malformed is never a reason to fail a session: the block says so and goes on.
    """
    if value is None or not _TAKEN_AT.fullmatch(value):
        return NOT_RECORDED
    try:
        datetime.strptime(value, TIME_FORMAT)
    except ValueError:
        return NOT_RECORDED
    return value


def describe_source(source: SourceInfo) -> str:
    return f"GitHub commit {source.commit}" if source.kind == "github" else f"uploaded zip, SHA-256 {source.archive_sha256}"


def block_lines(source: SourceInfo, taken_at: str | None, generated_at: str, release: str) -> list[str]:
    """The lines of the block. ``generated_at`` is the step's own ``YYYY-MM-DDTHH:MM:SSZ``; ``release`` is the generator's."""
    return [
        HEADER,
        ">",
        f"> - source: {describe_source(source)}",
        f"> - time taken: {taken_at_text(taken_at)}",
        f"> - documents generated: {generated_at}",
        f"> - generator release: {release}",
        ">",
        f"> {CAVEAT}",
    ]


def _without_forged(lines: list[str]) -> list[str]:
    """``lines`` without every blockquote (a run of lines that start with ``>``) that holds a line opening a snapshot block."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if not _QUOTE.match(lines[i]):
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and _QUOTE.match(lines[j]):
            j += 1
        if not any(_FORGED.match(line.rstrip("\r")) for line in lines[i:j]):
            out.extend(lines[i:j])
        i = j
    return out


def _title_index(lines: list[str]) -> int | None:
    """The index of the first level-1 title (``# Title``) that is not inside a fenced code block, or None."""
    fence: str | None = None
    for i, line in enumerate(lines):
        text = line.rstrip("\r")
        found = _FENCE.match(text)
        if fence is None:
            if found:
                fence = found.group(1)
            elif _TITLE.match(text):
                return i
        elif found and found.group(1)[0] == fence[0] and len(found.group(1)) >= len(fence) and text.strip(" `~") == "":
            fence = None
    return None


def place_block(text: str, block: list[str]) -> str:
    """``text`` with ``block`` right after its level-1 title (at the very top when it has none), and any block of the agent's removed.

    Only the lines of the block and the blank lines around it are the pipeline's: everything else is the agent's bytes, line
    endings included. The blank lines that followed the title are replaced by one, so the result does not grow when this is done again.
    """
    lines = _without_forged(text.split("\n"))
    title = _title_index(lines)
    head = [] if title is None else lines[:title + 1] + [""]
    rest = lines if title is None else lines[title + 1:]
    while rest and not rest[0].strip():
        rest = rest[1:]
    return "\n".join(head + block + [""] + rest)


def _read(path: str) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


def add_to_readme(root: str, block: list[str]) -> None:
    """Put ``block`` into ``docs/README.md`` of the tree ``root``, which is the pipeline's own private copy of the documents.

    A README that differs from ``docs/README.md`` only by case is the README (a second file that differs only by case would be a
    ``duplicate-path`` finding, and the customer would lose the documents over a letter). With none, ``docs/README.md`` is made, with the
    title ``# Documentation``. Files are opened without following a link.
    """
    files, _findings = list_tree(root)
    existing = README_PATH if README_PATH in files else next((rel for rel in files if rel.casefold() == README_PATH.casefold()), None)
    if existing is None:
        path, text, flags = os.path.join(root, *README_PATH.split("/")), DEFAULT_TITLE + "\n", os.O_WRONLY | os.O_CREAT | os.O_EXCL
        os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    else:
        path, flags = os.path.join(root, *existing.split("/")), os.O_WRONLY | os.O_TRUNC
        text = _read(path).decode("utf-8", errors="surrogateescape")   # what is not UTF-8 goes back exactly as it came
    data = place_block(text, block).encode("utf-8", errors="surrogateescape")
    fd = os.open(path, flags | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)

"""A small, line-based Markdown reader: the statements, headings, ``## Sources`` lines and prose of one document.

It follows the definitions of the spot check of 2026-11-30 (section (c)): headings, fenced code, image lines and
table separators are not statements; a *statement* is a table row, a list item (kept whole) or a sentence of a
paragraph. Sentences are split at ``. `` (also ``!`` and ``?``) before a capital letter, a backtick, ``*``, ``(``,
``[`` or a quote, but never inside a code span; a piece with no letters once citations are removed (a bare
``(path:1-5)``) belongs to the sentence before it.

Fences, code spans and the link regexes are those of ``docugen.verify.md_policy``, so the scorer and the
validator agree on what is code. The reader is not CommonMark: indented code blocks, setext headings other than the
``=====`` form, and nested block quotes inside lists are not modelled. It never raises on odd input.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from ..verify.md_policy import _FENCE
from .codespan import CODE_SPAN as _CODE_SPAN
from .tokens import has_alpha

_HEADING = re.compile(r"^ {0,3}(#{1,6})(?=\s|$)\s*(.*?)\s*$")
_CLOSING_HASHES = re.compile(r"\s+#+\s*$")
_LIST = re.compile(r"^\s*(?:[-*+]|\d{1,9}[.)])\s+(.*)$")
_TABLE_ROW = re.compile(r"^\s*\|")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_HR = re.compile(r"^ {0,3}([-*_])(?:\s*\1){2,}\s*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
_IMAGE_LINE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$")
_REF_DEF_LINE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*\S+")
_BLOCKQUOTE = re.compile(r"^\s{0,3}(?:>\s?)+")
_SPLIT = re.compile(r"[.!?]\s+(?=[A-Z`*(\[\"“])")
_ABBREVIATION = re.compile(r"(?:\be\.g|\bi\.e|\bvs|\bcf)\.$", re.I)
_HTML_ID = re.compile(r"<a\s[^>]{0,300}?\b(?:name|id)=[\"']([^\"']{1,200})[\"']", re.I)

SOURCES_HEADING = "sources"


@dataclass(frozen=True)
class Unit:
    kind: str       # "row" | "item" | "sentence"
    line: int       # first line of the unit, 1-based
    text: str       # the unit as written (citations still in it)


@dataclass(frozen=True)
class Heading:
    level: int
    line: int
    text: str


@dataclass
class ParsedDoc:
    path: str
    lines: list[tuple[int, str]] = field(default_factory=list)      # every line outside fenced code
    body: list[tuple[int, str]] = field(default_factory=list)       # ... outside the Sources section; no "#" markers
    sources: list[tuple[int, str]] = field(default_factory=list)    # the lines of the "## Sources" section
    has_sources: bool = False
    units: list[Unit] = field(default_factory=list)
    headings: list[Heading] = field(default_factory=list)
    html_ids: set[str] = field(default_factory=set)


def heading_is_sources(text: str) -> bool:
    return text.strip().strip(":").strip().lower() == SOURCES_HEADING


# An inline link or image, ``[text](target "title")``: group 1 is "!" for an image, group 2 the target. The scorer's own
# pattern, with every part bounded: ``docugen.verify.md_policy._INLINE_LINK`` has a nested quantifier that is quadratic on a
# long run of ``[a](``. A link longer than these bounds is not read here (the scorer only counts links; the URL policy is
# md_policy's, and it is not changed by this).
INLINE_LINK = re.compile(
    r"(!?)\[[^\[\]]{0,300}+(?:\[[^\]]{0,100}+\][^\[\]]{0,300}+){0,2}\]\(\s{0,20}+<?([^)\s>]{0,300}+)>?"
    r"(?:\s+(?:\"[^\"]{0,200}+\"|'[^']{0,200}+'))?\s{0,20}+\)")


def blank_comments(text: str) -> str:
    """``text`` with every ``<!-- ... -->`` replaced by its newlines (so line numbers stay), in ONE linear pass.

    ``re.sub(r"<!--.*?-->")`` is quadratic on many unclosed ``<!--``: each one scans to the end. Here, once no ``-->``
    follows a ``<!--``, none follows any later one either, so the rest is kept as it is.
    """
    out: list[str] = []
    pos = 0
    while True:
        start = text.find("<!--", pos)
        if start < 0:
            break
        end = text.find("-->", start + 4)
        if end < 0:
            break
        out.append(text[pos:start])
        out.append("\n" * text.count("\n", start, end + 3))
        pos = end + 3
    out.append(text[pos:])
    return "".join(out)


def parse_markdown(path: str, text: str) -> ParsedDoc:
    doc = ParsedDoc(path)
    text = blank_comments(text)
    raw = text.split("\n")
    fence: str | None = None
    kept: list[tuple[int, str]] = []
    for n, line in enumerate(raw, 1):
        line = line.rstrip("\r")
        m = _FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            continue
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and line.strip(" `~") == "":
                fence = None
            continue
        kept.append((n, line))
    doc.lines = kept

    para: list[tuple[int, str]] = []
    item: list[tuple[int, str]] = []
    in_sources = False

    def flush_para() -> None:
        if para:
            doc.units.extend(_sentences(list(para)))
            para.clear()

    def flush_item() -> None:
        if item:
            doc.units.append(Unit("item", item[0][0], " ".join(t.strip() for _, t in item)))
            item.clear()

    def flush() -> None:
        flush_para()
        flush_item()

    for idx, (n, line) in enumerate(kept):
        for hm in _HTML_ID.finditer(line):
            doc.html_ids.add(hm.group(1))
        hd = _HEADING.match(line)
        if hd:
            flush()
            title = _CLOSING_HASHES.sub("", hd.group(2)).strip()
            doc.headings.append(Heading(len(hd.group(1)), n, title))
            in_sources = heading_is_sources(title)
            if in_sources:
                doc.has_sources = True
            doc.body.append((n, title))
            continue
        if in_sources:
            doc.sources.append((n, line))
            continue
        content = _BLOCKQUOTE.sub("", line)
        if not content.strip():
            flush()
            continue
        doc.body.append((n, content))
        if _TABLE_SEP.match(content) and "|" in content:
            flush()
            continue
        if _HR.match(content):
            flush()
            continue
        sm = _SETEXT.match(content)
        if sm and para and not item:
            # "Title" over "=====" or "-----": the paragraph was a heading, not statements
            level = 1 if sm.group(1)[0] == "=" else 2
            title = " ".join(t.strip() for _, t in para)
            doc.headings.append(Heading(level, para[0][0], title))
            para.clear()
            in_sources = heading_is_sources(title)
            if in_sources:
                doc.has_sources = True
            continue
        if _IMAGE_LINE.match(content) or _REF_DEF_LINE.match(content):
            continue
        if _TABLE_ROW.match(content):
            flush()
            nxt = _BLOCKQUOTE.sub("", kept[idx + 1][1]) if idx + 1 < len(kept) else ""
            if _TABLE_SEP.match(nxt) and "|" in nxt:
                continue            # the header row of a table: labels, not a statement
            doc.units.append(Unit("row", n, content.strip()))
            continue
        lm = _LIST.match(content)
        if lm:
            flush()
            item.append((n, lm.group(1)))
            continue
        if item:
            item.append((n, content))
        else:
            para.append((n, content))
    flush()
    return doc


def _sentences(lines: list[tuple[int, str]]) -> list[Unit]:
    starts: list[int] = []
    parts: list[str] = []
    pos = 0
    for _, t in lines:
        t = t.strip()
        starts.append(pos)
        parts.append(t)
        pos += len(t) + 1
    joined = " ".join(parts)
    spans = [(m.start(), m.end()) for m in _CODE_SPAN.finditer(joined)]

    def in_code(i: int) -> bool:
        return any(s <= i < e for s, e in spans)

    cuts = [0]
    for m in _SPLIT.finditer(joined):
        if in_code(m.start()):
            continue
        if _ABBREVIATION.search(joined[: m.start() + 1]):
            continue
        cuts.append(m.end())
    cuts.append(len(joined) + 1)
    pieces: list[tuple[int, str]] = []
    for i in range(len(cuts) - 1):
        seg = joined[cuts[i]: cuts[i + 1]].strip()
        if not seg:
            continue
        if pieces and not has_alpha(seg):
            prev_off, prev = pieces[-1]
            pieces[-1] = (prev_off, prev + " " + seg)
        else:
            pieces.append((cuts[i], seg))
    out: list[Unit] = []
    for off, seg in pieces:
        out.append(Unit("sentence", lines[max(0, bisect_right(starts, off) - 1)][0], seg))
    return out

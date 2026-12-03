r"""Linear-time readers for four Markdown rules of ``md_policy`` that no regular expression can read in linear time.

``md_policy`` runs on text that a hostile repository can shape, in the box and in the trusted delivery step, and a regular
expression cannot be interrupted by a time budget. Four of its old patterns took time that grows faster than the length of
the line (measured on 2026-12-03 on one line: the old pattern alone for the first, the whole old ``check_markdown`` for the
others):

* ``(`+)(?:(?!\1).)+?\1`` (a code span) is cubic on a run of backticks: a word and 1,000 backticks took 5.8 s, 1,500 took
  27 s, 5,000 took more than 150 s;
* ``(!?)\[(?:[^\[\]]|\[[^\]]*\])*\]\(...\)`` (an inline link or image) is quadratic: every ``[`` of a line such as
  ``[a](`` repeated scans on to the end of the line to look for a ``)``, so 120 KB of ``[a](`` took 98 s;
* ``!\[[^\]]*\]\[([^\]]*)\]`` (an image that uses a reference) and ``<!--.*?-->`` (a comment) are quadratic in the same way:
  each start scans on to the end of the line for a terminator that may not be there (120 KB took 7 s and 12 s).

This module reads the same four things in one pass each. **It is held to the old patterns, not to a new rule**: for every
text on which the old pattern finished, the spans, the groups and the order of the matches are the same (the tests keep the old
patterns as the oracle and compare them on 60,000 random strings per reader, on every line of every Markdown file of the
repository and of the delivered documents, and through the whole old ``check_markdown``). Nothing is bounded, so a link target
of 100,000 characters is read whole and policy-checked whole; there is no length over which input is skipped.

How each reader is linear (the proofs are short, and the tests hold the results, not the proofs):

* ``code_spans``: a run of ``k`` backticks opens a span only if a run of at least ``k`` backticks comes later on the line, and
  an opener that has ``k`` more backticks right after it in its own run opens nothing (its content would begin with the
  closer). So every run that has a later run on its line opens exactly one span, whose opener is found from the length of the
  longest later run alone, and which closes at the first later run that is long enough. One pass over the runs.
* ``inline_links``: the text of a link ends at a ``]`` that is not inside a ``[...]`` group, and which ``]`` that is
  depends only on the brackets, so all of them are found in one pass over the brackets. The rest of the link (``(``, the
  target, an optional title, ``)``) is read once per closing ``]``, not once per ``[``, and the places where it scans
  (the white space after ``(``, the end of the target, a quoted title) are remembered, so no stretch of text is scanned
  twice.
* ``image_reference_labels`` and ``drop_comments``: a start that finds no terminator means that no later start finds one
  either, so the terminator found for one start is reused for the next.

Standard library only (the same as the rest of ``docugen.verify``).
"""

from __future__ import annotations

import re
from array import array

__all__ = [
    "CODE_SPAN", "INLINE_LINK", "code_spans", "strip_code_spans", "inline_links", "image_reference_labels",
    "drop_comments",
]

_TICKS = re.compile("`+")
_BRACKET = re.compile(r"[\[\]]")
_WS = re.compile(r"\s*")          # the \s* of the link pattern, so that "white space" means exactly what it meant there
_STOP = re.compile(r"[)\s>]")     # what ends a link target: the complement of the pattern's [^)\s>]
_QUOTES = "\"'"


# ── code spans ───────────────────────────────────────────────────────────────────────────────────────────────
def code_spans(text: str) -> list[tuple[int, int]]:
    r"""The ``(start, end)`` of every match of ``(`+)(?:(?!\1).)+?\1`` in ``text``, in order and not overlapping.

    Reading of that pattern: a backtick run of ``k`` opens a span when the first place after it where ``k`` backticks
    are in a row is at least one character on and no newline lies in between; the span ends there, ``k`` backticks later.
    The search tries each start from the left and, at a start, the longest opener first.

    A run of length ``r`` that has a later run on its line (the longest of them is ``m``) opens a span from its
    ``min(r, 2m - 1)`` last backticks, and the opener has ``min(r, 2m - 1, m)`` of them; the span closes at the first later
    run of that length or more. Where the line ends there is no later run, and the run opens nothing.
    """
    if "`" not in text:
        return []
    if "\n" in text:                      # "." does not match a newline: a span never crosses one
        spans: list[tuple[int, int]] = []
        base = 0
        for part in text.split("\n"):
            spans.extend((a + base, b + base) for a, b in code_spans(part))
            base += len(part) + 1
        return spans
    starts = array("q")
    lengths = array("q")
    for m in _TICKS.finditer(text):
        a, b = m.span()
        starts.append(a)
        lengths.append(b - a)
    count = len(starts)
    if count < 2:
        return []
    longest_after = array("q", [0]) * count          # the longest run after run i
    best = 0
    for i in range(count - 1, -1, -1):
        longest_after[i] = best
        if lengths[i] > best:
            best = lengths[i]
    spans = []
    i = 0
    start = starts[0]                    # where the current run begins (the rest of a run a span closed in begins later)
    length = lengths[0]
    while True:
        m_after = longest_after[i]
        if m_after == 0:                 # the last run of the line
            return spans
        opener_run = min(length, 2 * m_after - 1)
        k = min(opener_run, m_after)
        j = i + 1
        while lengths[j] < k:            # the runs skipped here are the span's content: each is read once
            j += 1
        end = starts[j] + k
        spans.append((start + length - opener_run, end))
        rest = lengths[j] - k
        if rest > 0:                     # the closing run goes on after the span: its rest can open a span
            i, start, length = j, end, rest
        else:
            i = j + 1
            if i >= count:
                return spans
            start, length = starts[i], lengths[i]


def strip_code_spans(text: str) -> str:
    """``text`` with every code span removed (the old ``_CODE_SPAN.sub("", text)``)."""
    spans = code_spans(text)
    if not spans:
        return text
    out: list[str] = []
    pos = 0
    for a, b in spans:
        out.append(text[pos:a])
        pos = b
    out.append(text[pos:])
    return "".join(out)


# ── inline links and images ──────────────────────────────────────────────────────────────────────────────────
def inline_links(text: str) -> list[tuple[int, int, str, str]]:
    r"""``(start, end, bang, target)`` of every match of the old inline-link pattern, in order and not overlapping.

    The old pattern is ``(!?)\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]*)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)``. ``bang`` is
    ``"!"`` for an image (group 1) and ``target`` is group 2.

    The text of a link, ``[`` then pieces then ``]``, has one possible end: a piece is a character that is no bracket, or a
    ``[`` and everything up to the first ``]`` after it, so the reading from a ``[`` has no choices and ends at the first ``]``
    that no piece swallowed. In one pass over the brackets: the last ``[`` since the previous ``]`` is closed by this ``]``;
    the other ``[`` of that stretch are swallowed by it and wait; a ``]`` with no ``[`` since the previous ``]`` closes every
    one that waits. Only a ``]`` that is followed by ``(`` can end a link.

    What follows the ``(``, for one closing ``]`` (the same for every ``[`` it closes), has two readings, tried in the order
    the regular expression tries them: (1) the white space is taken whole, ``<`` is taken if it comes next, the target runs to
    the first ``)``, white space or ``>`` (a shorter target never leads anywhere, because the next character would have to be a
    ``)`` or a ``>`` or white space), a ``>`` is taken if it comes next, and then an optional title (white space, then a quote,
    then up to the next quote of the same kind) and white space and ``)`` must follow; (2) only if (1) fails and there was
    white space: the target is empty and the white space before a quoted title is given back to it (``[a]( "x y")``).
    """
    if "](" not in text:
        return []
    n = len(text)
    opens = array("q")                   # position of each "["
    closer = array("q")                  # the "]" that closes it when a "(" follows that "]", else -1
    waiting: list[tuple[int, int]] = []  # ranges [lo, hi) of "[" (by order) swallowed by a later group, not yet closed
    gap = 0                              # the first "[" (by order) since the previous "]"
    closing: list[int] = []              # every "]" that closes some "[" and is followed by "(", in order
    for m in _BRACKET.finditer(text):
        p = m.start()
        if text[p] == "[":
            opens.append(p)
            closer.append(-1)
            continue
        followed = text.startswith("(", p + 1)
        hi = len(opens)
        if hi > gap:                     # a "[" since the last "]": the last one is closed here, the rest are swallowed
            if followed:
                closer[hi - 1] = p
                closing.append(p)
            if hi - 1 > gap:
                waiting.append((gap, hi - 1))
            gap = hi
        elif waiting:                    # no "[" since the last "]": this "]" closes every "[" that waits
            if followed:
                for lo, up in waiting:
                    closer[lo:up] = array("q", [p]) * (up - lo)
                closing.append(p)
            waiting.clear()
    if not closing:
        return []

    tails: dict[int, tuple[int, int, int]] = {}    # by closing "]": where the target starts and ends, where the link ends
    after_target: dict[int, int] = {}    # where what follows a target ends, by where it starts (-1: it does not fit)
    stop_from, stop_at = 1, 0            # the first stop at or after any u in [stop_from, stop_at] is stop_at
    for q in closing:                    # in order, so that u only grows and the stop search only moves forward
        s = q + 2
        a = _WS.match(text, s).end()
        u = a + 1 if text.startswith("<", a) else a
        if not stop_from <= u <= stop_at:
            found = _STOP.search(text, u)
            stop_from, stop_at = u, (found.start() if found else n)
        v = stop_at
        end = -1
        t_from = t_to = 0                # the target is cut out of the text only for a link that is returned: a copy per
        if v < n:                        # closing "]" would be quadratic when many of them share one long target
            y = v + 1 if text[v] == ">" else v
            end = after_target.get(y, -2)
            if end == -2:
                end = _after_target(text, n, y)
                after_target[y] = end
            if end >= 0:
                t_from, t_to = u, v
        if end < 0 and a > s and a < n and text[a] in _QUOTES:
            end = _title_then_paren(text, n, a)      # reading (2): the target is empty
        if end >= 0:
            tails[q] = (t_from, t_to, end)
    if not tails:
        return []

    links: list[tuple[int, int, str, str]] = []
    pos = 0
    for k, q in enumerate(closer):
        if q < 0:
            continue
        c = opens[k]
        if c < pos:
            continue
        tail = tails.get(q)
        if tail is None:
            continue
        t_from, t_to, end = tail
        bang = c > pos and text[c - 1] == "!"
        links.append((c - 1 if bang else c, end, "!" if bang else "", text[t_from:t_to]))
        pos = end
    return links


def _after_target(text: str, n: int, y: int) -> int:
    r"""The end of ``(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)`` matched at ``y``, or -1."""
    b = _WS.match(text, y).end()
    if b >= n:
        return -1
    ch = text[b]
    if b > y and ch in _QUOTES:
        end = _title_then_paren(text, n, b)
        if end >= 0:
            return end
    return b + 1 if ch == ")" else -1


def _title_then_paren(text: str, n: int, b: int) -> int:
    r"""The end of ``"[^"]*"\s*\)`` (or the same with ``'``) matched at ``b``, where ``text[b]`` is a quote; else -1."""
    c = text.find(text[b], b + 1)
    if c < 0:
        return -1
    d = _WS.match(text, c + 1).end()
    return d + 1 if d < n and text[d] == ")" else -1


# ── images that use a reference, and comments ────────────────────────────────────────────────────────────────
def image_reference_labels(text: str) -> list[str]:
    r"""Group 1 of every match of ``!\[[^\]]*\]\[([^\]]*)\]`` in ``text``, in order (the matches do not overlap)."""
    labels: list[str] = []
    pos = 0
    first = -2                           # the first "]" at or after the last place looked from (-1: there is none)
    second_from, second = -2, -2         # the first "]" at or after second_from
    while True:
        s = text.find("![", pos)
        if s < 0:
            return labels
        if first != -1 and first < s + 2:
            first = text.find("]", s + 2)
        if first < 0:                    # no "]" at all after this start, so none after any later one
            return labels
        if text.startswith("[", first + 1):
            if second_from != first + 2:
                second_from, second = first + 2, text.find("]", first + 2)
            if second < 0:
                return labels
            labels.append(text[first + 2:second])
            pos = second + 1
        else:
            pos = s + 1


def drop_comments(text: str) -> str:
    """``text`` without its ``<!-- ... -->`` comments (the old ``re.sub(r"<!--.*?-->", "", text)``)."""
    if "<!--" not in text:
        return text
    if "\n" in text:                     # "." does not match a newline: a comment never crosses one
        return "\n".join(drop_comments(part) for part in text.split("\n"))
    out: list[str] = []
    pos = 0
    while True:
        start = text.find("<!--", pos)
        if start < 0:
            break
        end = text.find("-->", start + 4)
        if end < 0:                      # none after this start, so none after any later one
            break
        out.append(text[pos:start])
        pos = end + 3
    out.append(text[pos:])
    return "".join(out)


# ── the old names, for the code that read the compiled patterns ──────────────────────────────────────────────
class _Hit:
    """The part of ``re.Match`` that callers of the old patterns used: ``group``, ``groups``, ``span``, ``start``, ``end``."""

    __slots__ = ("string", "_start", "_end", "_groups")

    def __init__(self, string: str, start: int, end: int, groups: tuple[str, ...] = ()) -> None:
        self.string = string
        self._start = start
        self._end = end
        self._groups = groups

    def group(self, index: int = 0) -> str:
        if index == 0:
            return self.string[self._start:self._end]
        return self._groups[index - 1]

    def groups(self) -> tuple[str, ...]:
        return self._groups

    def span(self) -> tuple[int, int]:
        return (self._start, self._end)

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end


class _CodeSpanReader:
    """Stands where the compiled ``_CODE_SPAN`` pattern stood: ``finditer``, ``search`` and ``sub``, in linear time."""

    def finditer(self, text: str) -> list[_Hit]:
        return [_Hit(text, a, b) for a, b in code_spans(text)]

    def search(self, text: str) -> _Hit | None:
        found = code_spans(text)
        return _Hit(text, *found[0]) if found else None

    def sub(self, replacement: str, text: str) -> str:
        if "\\" in replacement:
            raise ValueError("only a replacement without a backslash is supported")
        spans = code_spans(text)
        out: list[str] = []
        pos = 0
        for a, b in spans:
            out.append(text[pos:a])
            out.append(replacement)
            pos = b
        out.append(text[pos:])
        return "".join(out)


class _InlineLinkReader:
    """Stands where the compiled ``_INLINE_LINK`` pattern stood: ``finditer`` (groups: ``!`` or empty, the target)."""

    def finditer(self, text: str) -> list[_Hit]:
        return [_Hit(text, a, b, (bang, target)) for a, b, bang, target in inline_links(text)]

    def search(self, text: str) -> _Hit | None:
        found = self.finditer(text)
        return found[0] if found else None


CODE_SPAN = _CodeSpanReader()
INLINE_LINK = _InlineLinkReader()

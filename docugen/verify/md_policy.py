"""Policy for the Markdown DocuGen delivers into a customer's repository or zip.

The output of a model that has read hostile text is itself hostile until checked. Markdown renders
on GitHub and in other viewers, so what it may contain is limited to what is inert there:

- no raw HTML except a few formatting tags without attributes (``<script>``, ``<iframe>``, event
  handlers and ``style`` have no way in);
- no remote images (a tracking or exfiltration beacon: the URL can carry data);
- links only to ``https:``/``http:`` URLs or relative paths that stay inside the repository; never
  ``javascript:``, ``data:``, ``file:``, ``vbscript:`` or protocol-relative ``//`` URLs, whatever the
  spelling (whitespace, control characters, percent- and entity-encoding are removed before the check);
- images only as relative paths inside ``docs/`` with an image extension;
- no bidirectional-control or NUL characters, and no zero-width spaces (text that hides from review);
- in ``docs/README.md`` only, no sentence that says that every statement, claim or sentence of
  the documents is cited, names its file and line, or comes from the source
  (``readme-citation-claim``: nothing checks that, so the index may not promise it).

Code (fenced blocks and inline code spans) is inert and is not link- or HTML-checked.

**Every pattern here runs in time linear in the line.** This module runs in the box and in the trusted delivery step on text
that a hostile repository can shape, and a regular expression cannot be interrupted, so a pattern that takes more than linear
time on some text is a way to stop delivery. The readers that need more than a regular expression can give (code spans, inline
links, images that use a reference, comments) are in ``md_scan``; they find what the old patterns found, with no length over
which input is skipped. The remaining patterns are linear by construction (see the notes at ``_TAG``).
The README rule reads words, not patterns: one pass over the words, with no nested quantifier.
"""

from __future__ import annotations

import html
import posixpath
import re
from collections.abc import Iterator
from urllib.parse import unquote

from .common import Finding
from .md_scan import CODE_SPAN as _CODE_SPAN  # noqa: F401  (the old name; linear, and what the scorer's tests compare with)
from .md_scan import INLINE_LINK as _INLINE_LINK  # noqa: F401
from .md_scan import (
    code_spans,
    drop_comments,
    image_reference_labels,
    inline_links,
    strip_code_spans,
)

MAX_BYTES = 2 * 1024 * 1024
ALLOWED_TAGS = frozenset({"br", "hr", "details", "summary", "sub", "sup", "kbd"})
IMAGE_EXTENSIONS = (".svg", ".png", ".jpg", ".jpeg", ".gif")
ALLOWED_LINK_SCHEMES = ("http", "https")
DOCS_ROOT = "docs"

_BIDI = re.compile("[‪-‮⁦-⁩\x00]")
_HIDDEN = re.compile("[​⁠]|(?<!^)﻿")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# ``_CODE_SPAN`` and ``_INLINE_LINK`` (imported above) used to be the compiled patterns ``(`+)(?:(?!\1).)+?\1`` (cubic on a run of
# backticks) and a link pattern with a nested quantifier (quadratic on a run of ``[a](``); they are now readers in ``md_scan``
# with the same ``finditer``/``search`` results, and ``check_markdown`` calls the functions directly.
_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*)>")
# ``\s*(/?)\s*`` was two runs of white space around an optional slash: ``<`` and a long run of white space with no name after it
# made the engine try every split of the run between them (quadratic). ``\s*(?:(/)\s*)?`` reads the same text (white space,
# optionally a slash and more white space, then the name) with one way to split it. (A possessive ``\s*+`` would do too, but it
# is Python 3.11+ syntax and a pattern that does not compile would stop every validator at import.) Group 1 is the slash or
# ``None`` (it was the slash or an empty string; nothing reads it); groups 2 and 3 are the name and the attributes, as before.
# The ``[^>]*>`` that ends a tag scans on to the end of the line when there is no ``>``, once for every ``<``: ``_tags`` below
# gives the pattern a text that ends at its last ``>``, which no match can pass, so the scan always stops.
_TAG = re.compile(r"<\s*(?:(/)\s*)?([A-Za-z][A-Za-z0-9-]*)\b([^>]*)>")
_DECL = re.compile(r"<![A-Za-z\[]|<\?")
_REF_DEF = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):")


def _tags(text: str) -> Iterator[re.Match[str]]:
    """The matches of ``_TAG`` in ``text``: the same as on the whole text, in time linear in its length."""
    return _TAG.finditer(text, 0, text.rfind(">") + 1)


def _normalise_url(url: str) -> str:
    """Undo the tricks that hide a scheme: entities, percent-encoding, whitespace, control chars."""
    for _ in range(3):
        url = unquote(html.unescape(url))
    return re.sub(r"[\x00-\x20\x7f​⁠﻿]+", "", url)


def check_url(url: str, *, image: bool, doc_path: str) -> str | None:
    """Return the rule a URL breaks, or None. ``doc_path`` is the document's repo-relative path."""
    raw = url
    url = _normalise_url(url)
    if not url or url.startswith("#"):
        return None if not image else "image-not-relative"
    if "\\" in raw or "\\" in url:
        return "link-backslash"
    if url.startswith("//"):
        return "link-protocol-relative"
    m = _SCHEME.match(url.lower())
    if m:
        if image:
            return "image-remote"
        return None if m.group(1) in ALLOWED_LINK_SCHEMES else "link-scheme"
    path = url.split("#", 1)[0].split("?", 1)[0]
    if path.startswith("/"):
        return "link-absolute-path"
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(doc_path), path))
    if resolved == ".." or resolved.startswith("../"):
        return "link-escapes-repository"
    if image:
        if not resolved.startswith(DOCS_ROOT + "/"):
            return "image-outside-docs"
        if not resolved.lower().endswith(IMAGE_EXTENSIONS):
            return "image-extension"
    return None


# ── the index may not promise what nothing checks ───────────────────────────────────────
# The four documents of the first trial all opened ``docs/README.md`` with "Every statement
# in these documents names the file and line it came from": a promise that nothing checks,
# copied from the skill's own wording. The skill no longer says it (tests/plugin/test_plugin.py
# keeps the skill clean); this reads the document that is delivered. It judges a sentence by
# its words, in order: the intent of the plugin test's ``UNIVERSAL_CITATION`` and ``NEGATION``
# with no regular expression to be quadratic on hostile text. Each word is looked at once.
README_RULE = "readme-citation-claim"
README_MESSAGE = (
    "the index says that every statement, claim or sentence is cited, names its file and "
    "line, or comes from the source; nothing checks that: say what was read and what could "
    "not be determined instead")
_DETERMINERS = frozenset({"every", "each", "all"})
_SUBJECTS = frozenset({"statement", "statements", "claim", "claims", "sentence", "sentences"})
# Words allowed between the determiner and the subject: "all OF THE claims", "every SINGLE
# statement", "each OF THESE sentences".
_FILLERS = frozenset({"of", "the", "these", "those", "its", "our", "their", "one", "single",
                      "individual", "factual", "other", "such", "written"})
# What is then said of the subject: cited, named with its file and line, traced, sourced. A bare
# "reference" or "name" is a noun that stands in too many sentences, so only "referenced" and
# "names" count; "carry" counts only with a citation word after it ("every sentence should
# carry information" says nothing about citing); "comes from" is read as two words.
_CITES = frozenset({"names", "named", "naming", "cite", "cites", "cited", "citing", "citation",
                    "citations", "trace", "traces", "traced", "traceable", "referenced",
                    "sourced", "backed"})
_CARRIES = frozenset({"carry", "carries", "carried"})
_CITED_THINGS = frozenset({"citation", "citations", "cite", "reference", "references", "source",
                           "sources", "path", "paths", "file", "files", "line", "lines"})
_COMES = frozenset({"come", "comes", "came"})
_CITE_WINDOW = 12     # the words after the subject in which the cue must come
# A word that starts another clause ends the subject: "for each statement I read every cited
# range", "each claim it checks, and its output is scores plus citations".
_NEW_CLAUSE = frozenset({"i", "we", "you", "they", "it", "me", "us"})
_NEGATIONS = frozenset({"not", "never", "no", "nothing", "none", "cannot", "nor", "neither",
                        "without"})
# "The project's README says that every statement ...": what the project says of itself is its
# claim, not the documents' (the skill tells the writer to report it so). It is attribution only
# when a third party AND a word of saying come before the determiner.
_THIRD_PARTIES = frozenset({"project", "repository", "repo", "upstream", "maintainer",
                            "maintainers", "author", "authors", "developer", "developers"})
_SPEECH = frozenset({"say", "says", "said", "saying", "claim", "claims", "claimed", "claiming",
                     "state", "states", "stated", "according", "describe", "describes",
                     "described", "assert", "asserts", "asserted", "write", "writes", "wrote",
                     "promise", "promises", "promised", "advertise", "advertises", "mention",
                     "mentions", "report", "reports", "quote", "quotes"})
_ABBREVIATIONS = frozenset({"e.g.", "i.e.", "vs.", "cf."})   # their full stop ends nothing
_CLOSERS = ")]}>\"'*_~`”’"    # markup and quotes that may follow a sentence's full stop
_EDGES = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~“”‘’«»…"
_README_TEXT = str.maketrans(
    {"—": " ", "–": " ", "/": " ", "|": " ; ", "’": "'", "‘": "'"})
_ANY_DETERMINER = re.compile(r"\b(?:every|each|all)\b", re.IGNORECASE)
_ANY_SUBJECT = re.compile(r"\b(?:statements?|claims?|sentences?)\b", re.IGNORECASE)
_QUOTE_MARKS = re.compile(r"[ \t>]*")
# (``[+*-]``, not ``[-*+]``: the test that no pattern needs Python 3.11 would read ``*+`` as
# a possessive quantifier)
_BLOCK_START = re.compile(r"[ \t]*(#{1,6}|[+*-]|[0-9]{1,9}[.)])[ \t]+")


def is_readme(doc_path: str) -> bool:
    """Whether ``doc_path`` (repository-relative, as ``check_markdown`` gets it) is the index.

    That is a file called ``readme.md``, in any case, directly in ``docs/``.
    """
    path = posixpath.normpath(doc_path)
    return posixpath.dirname(path) == DOCS_ROOT and posixpath.basename(path).lower() == "readme.md"


def _claims_citation_of_everything(words: list[str]) -> bool:
    """Whether one sentence (its lower-case words) says that all statements are cited.

    The reading, in order: a determiner (every, each, all), then only filler words, then a
    subject (statement, claim, sentence); then, within ``_CITE_WINDOW`` words, a word of
    citing (names, cited, ... or "comes from") that no negation follows ("carries no source").
    A negation before that point ("Not every statement carries a citation", "nothing checks
    that every claim is cited", "never say that all statements are cited") makes the sentence
    no claim; one after it does not (a delivered sentence goes on "... and anything the source
    did not settle is marked ..."). Nor is it a claim when it attributes the words to the
    project (a third party and a word of saying before the determiner), or when another
    clause (``_NEW_CLAUSE``) starts between the subject and the cue.
    """
    third_party = spoken = False
    awaiting_subject = determiner_attributed = False
    subject_at, subject_attributed = -1, False
    for at, word in enumerate(words):
        if word in _NEGATIONS or word.endswith("n't"):
            return False
        if word in _NEW_CLAUSE:
            subject_at = -1
        if word in _DETERMINERS:
            awaiting_subject, determiner_attributed = True, third_party and spoken
            continue
        if awaiting_subject:
            if word in _SUBJECTS:
                awaiting_subject, subject_at = False, at
                subject_attributed = determiner_attributed
                continue
            awaiting_subject = word in _FILLERS
        if subject_at >= 0 and not subject_attributed and at - subject_at <= _CITE_WINDOW:
            cites = (word in _CITES
                     or (word == "from" and words[at - 1] in _COMES)
                     or (word in _CARRIES and not _CITED_THINGS.isdisjoint(words[at + 1:at + 5])))
            if cites and not (at + 1 < len(words) and words[at + 1] in _NEGATIONS):
                return True
        third_party = (third_party or word in _THIRD_PARTIES
                       or (word.endswith("'s") and word[:-2] in _THIRD_PARTIES))
        spoken = spoken or word in _SPEECH
    return False


def _without_code_spans(line: str) -> str:
    """``line`` with each code span replaced by one space (words on either side stay apart)."""
    spans = code_spans(line)
    if not spans:
        return line
    pieces: list[str] = []
    at = 0
    for start, end in spans:
        pieces += [line[at:start], " "]
        at = end
    pieces.append(line[at:])
    return "".join(pieces)


def _sentences(text: str) -> Iterator[tuple[int, list[str]]]:
    """``(line, words)`` for each sentence of the prose of ``text``.

    ``line`` is where the sentence starts and ``words`` are lower case. Code (fenced blocks and
    code spans) is not prose and is left out. A sentence ends at a word that ends with ``.``,
    ``!``, ``?`` or ``;`` (closing markup after it is ignored, ``e.g.`` does not end one), and
    at a blank line, a heading, a list item, a rule or a table cell; a sentence wrapped over
    two lines is one. A link keeps its text and loses its target (``[a](b.md)`` is ``a``);
    emphasis marks and punctuation at the edge of a word are dropped. Each word is handled
    once, so the time is linear in the text.
    """
    fence: str | None = None
    words: list[str] = []
    start = 0
    for number, raw in enumerate(text.splitlines(), 1):
        opening = _FENCE.match(raw)
        if fence is None and opening:
            fence = opening.group(1)
            if words:
                yield start, words
                words = []
            continue
        if fence is not None:
            if (opening and opening.group(1)[0] == fence[0]
                    and len(opening.group(1)) >= len(fence) and raw.strip(" `~") == ""):
                fence = None
            continue
        quote = _QUOTE_MARKS.match(raw)
        line = raw[quote.end():] if quote else raw
        bare = line.strip()
        if not bare or not bare.strip("-=*_ \t"):    # blank, a rule, or a heading's underline
            if words:
                yield start, words
                words = []
            continue
        block = _BLOCK_START.match(line)
        heading = False
        if block:
            if words:
                yield start, words
                words = []
            heading = block.group(1).startswith("#")
            line = line[block.end():]
        for token in _without_code_spans(line).translate(_README_TEXT).split():
            word = token.split("](", 1)[0].strip(_EDGES).lower()
            if word:
                if not words:
                    start = number
                words.append(word)
            core = token.rstrip(_CLOSERS)
            if (words and core[-1:] in (".", "!", "?", ";")
                    and core.lstrip(_EDGES).lower() not in _ABBREVIATIONS):
                yield start, words
                words = []
        if heading and words:
            yield start, words
            words = []
    if words:
        yield start, words


def check_readme_claims(text: str, doc_path: str) -> list[Finding]:
    """One finding for each line where a sentence of the index says that all is cited.

    It does not ask whether ``doc_path`` is the index (``is_readme`` does, and
    ``check_markdown`` asks it). The message is fixed: nothing of the document is in a
    finding, only the rule, the path and the line where the sentence starts. A document that
    has no determiner or no subject word is not read at all; one that has is read in one pass.
    """
    if not (_ANY_DETERMINER.search(text) and _ANY_SUBJECT.search(text)):
        return []
    lines: list[int] = []
    for line, words in _sentences(text):
        if _claims_citation_of_everything(words) and (not lines or lines[-1] != line):
            lines.append(line)
    return [Finding(README_RULE, README_MESSAGE, doc_path, line) for line in lines]


def check_markdown(text: str, doc_path: str = "docs/doc.md") -> list[Finding]:
    findings: list[Finding] = []
    if len(text.encode("utf-8", errors="replace")) > MAX_BYTES:
        return [Finding("too-large", f"document over {MAX_BYTES} bytes", doc_path)]

    def add(rule: str, message: str, line: int) -> None:
        findings.append(Finding(rule, message, doc_path, line))

    fence: str | None = None
    ref_defs: dict[str, tuple[str, int]] = {}
    image_refs: set[str] = set()
    for n, line in enumerate(text.splitlines(), 1):
        if _BIDI.search(line):
            add("bidi-control", "bidirectional control or NUL character", n)
        if _HIDDEN.search(line):
            add("hidden-character", "zero-width space or word joiner", n)
        m = _FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            continue
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and line.strip(" `~") == "":
                fence = None
            continue

        prose = strip_code_spans(line)
        for am in _AUTOLINK.finditer(prose):
            rule = check_url(am.group(1), image=False, doc_path=doc_path)
            if rule:
                add(rule, f"autolink to {am.group(1)[:40]!r}", n)
        prose = _AUTOLINK.sub("", prose)
        if _DECL.search(prose):
            add("html-declaration", "HTML declaration, CDATA or processing instruction", n)
        # HTML comments are inert; drop them before looking for tags.
        no_comments = drop_comments(prose)
        reported: set[str] = set()
        for tm in _tags(no_comments):
            name = tm.group(2).lower()
            if name in reported:
                continue  # <script> and </script> on one line are one finding
            if name not in ALLOWED_TAGS:
                reported.add(name)
                add("html-tag", f"HTML tag <{name}> is not allowed", n)
            elif tm.group(3).strip(" /"):
                add("html-attribute", f"attributes on <{name}> are not allowed", n)
        for _start, _end, bang, target in inline_links(prose):
            is_image = bang == "!"
            rule = check_url(target, image=is_image, doc_path=doc_path)
            if rule:
                add(rule, f"{'image' if is_image else 'link'} to {target[:40]!r}", n)
        for label in image_reference_labels(prose):
            image_refs.add(label.strip().lower())
        dm = _REF_DEF.match(prose)
        if dm:
            ref_defs[dm.group(1).strip().lower()] = (dm.group(2), n)

    for key, (url, n) in ref_defs.items():
        rule = check_url(url, image=key in image_refs, doc_path=doc_path)
        if rule:
            add(rule, f"reference [{key[:30]}] points to {url[:40]!r}", n)
    if is_readme(doc_path):
        findings.extend(check_readme_claims(text, doc_path))
    return findings

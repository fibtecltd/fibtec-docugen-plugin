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
- no bidirectional-control or NUL characters, and no zero-width spaces (text that hides from review).

Code (fenced blocks and inline code spans) is inert and is not link- or HTML-checked.

**Every pattern here runs in time linear in the line.** This module runs in the box and in the trusted delivery step on text
that a hostile repository can shape, and a regular expression cannot be interrupted, so a pattern that takes more than linear
time on some text is a way to stop delivery. The readers that need more than a regular expression can give (code spans, inline
links, images that use a reference, comments) are in ``md_scan``; they find what the old patterns found, with no length over
which input is skipped. The remaining patterns are linear by construction (see the notes at ``_TAG``).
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
from .md_scan import drop_comments, image_reference_labels, inline_links, strip_code_spans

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
    return findings

"""C1: do the documents' relative links and anchors resolve?

A relative link resolves if its target is a file or directory of the documents themselves, or, failing that, of
the source tree: the documents live at ``mount`` inside the repository (``docs`` for a delivery, or wherever the
documents directory sits inside the source), so ``../openapi/x.yaml`` from ``docs/docugen/api.md`` is the
repository's ``openapi/x.yaml``. A link that leaves the repository does not resolve. An anchor must name a heading
of the target Markdown file (GitHub's slug rule: lower case, punctuation removed, each space a hyphen, a repeated
heading gets ``-1``, ``-2``) or an explicit ``<a name>``/``id``; ``#L10`` and ``#L10-L20`` are accepted on any file.

Web addresses are never fetched: they are excluded and counted, as are other schemes, absolute paths ("/x": the
Markdown validator refuses them) and anchors into a file that is not Markdown (nothing to check them against).
Precision-type: Wilson lower bound; not_measured below 10 links.
"""

from __future__ import annotations

import html
import posixpath
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import unquote

from ..verify.common import Finding
from ..verify.md_policy import _AUTOLINK, _REF_DEF, _SCHEME
from .codespan import CODE_SPAN as _CODE_SPAN
from .fs import MAX_DOC_BYTES, Budget, Listing, read_regular
from .mdparse import INLINE_LINK, ParsedDoc, parse_markdown
from .model import Component

_LINE_ANCHOR = re.compile(r"l\d+(?:-l\d+)?")
_MD_LINK_TEXT = re.compile(r"!?\[([^\]]{0,500})\]\([^)]{0,1000}\)")
_TAG = re.compile(r"<[^>]{1,500}>")
_EMPHASIS_UNDERSCORE = re.compile(r"(?<!\w)_(.{1,200}?)_(?!\w)")


def github_slug(heading: str) -> str:
    """The anchor GitHub gives a heading, before the ``-N`` suffix for a repeated heading."""
    t = _MD_LINK_TEXT.sub(r"\1", heading)
    t = _TAG.sub("", t)
    t = html.unescape(t).replace("`", "").replace("*", "")
    t = _EMPHASIS_UNDERSCORE.sub(r"\1", t)
    t = t.strip().lower()
    t = re.sub(r"[^\w\- ]", "", t)
    return t.replace(" ", "-")


def anchors_of(doc: ParsedDoc) -> set[str]:
    out: set[str] = {a.lower() for a in doc.html_ids}
    count: dict[str, int] = {}
    for h in doc.headings:
        base = github_slug(h.text)
        n = count.get(base, 0)
        count[base] = n + 1
        out.add(base if n == 0 else f"{base}-{n}")
    return out


@dataclass
class LinksResult:
    component: Component
    findings: list[Finding] = field(default_factory=list)


def check(docs: Sequence[ParsedDoc], docs_listing: Listing, source: Listing, mount: str, budget: Budget) -> LinksResult:
    by_path = {d.path: d for d in docs}
    anchors_cache: dict[tuple[str, str], set[str] | None] = {}

    def anchors_for(where: str, rel: str) -> set[str] | None:
        key = (where, rel)
        if key in anchors_cache:
            return anchors_cache[key]
        got: set[str] | None = None
        if rel.lower().endswith(".md"):
            if where == "docs" and rel in by_path:
                got = anchors_of(by_path[rel])
            elif where == "src" and rel in source.files:
                data = read_regular(source.root, rel, MAX_DOC_BYTES)
                if data is not None and len(data) <= MAX_DOC_BYTES:
                    got = anchors_of(parse_markdown(rel, data.decode("utf-8", errors="replace")))
        anchors_cache[key] = got
        return got

    findings: list[Finding] = []
    ok = checked = 0
    web = other = absolute = anchor_unverifiable = images = 0
    fail = {"target": 0, "anchor": 0, "escape": 0, "empty": 0}

    for doc in docs:
        budget.check()
        own = anchors_of(doc)
        for n, line in doc.lines:
            prose = _CODE_SPAN.sub("", line)
            urls: list[tuple[bool, str]] = [(m.group(1) == "!", m.group(2)) for m in INLINE_LINK.finditer(prose)]
            dm = _REF_DEF.match(prose)
            if dm:
                urls.append((False, dm.group(2)))
            for am in _AUTOLINK.finditer(prose):
                urls.append((False, am.group(1)))
            for is_image, raw in urls:
                url = unquote(html.unescape(raw)).strip()
                if not url:
                    checked += 1
                    fail["empty"] += 1
                    findings.append(Finding("link-empty", "a link with no target", doc.path, n))
                    continue
                if url.startswith("//"):
                    web += 1
                    continue
                m = _SCHEME.match(url.lower())
                if m:
                    if m.group(1) in ("http", "https"):
                        web += 1
                    else:
                        other += 1
                    continue
                if url.startswith("/"):
                    absolute += 1
                    continue
                path, _, frag = url.partition("#")
                path = path.split("?", 1)[0]
                frag = frag.strip().lower()
                if frag.startswith("user-content-"):
                    frag = frag[len("user-content-"):]
                if is_image:
                    images += 1
                if not path:
                    checked += 1
                    if not frag or frag in own or _LINE_ANCHOR.fullmatch(frag):
                        ok += 1
                    else:
                        fail["anchor"] += 1
                        findings.append(Finding("link-anchor-missing", "anchor is not a heading of this document", doc.path, n))
                    continue
                resolved = _resolve(doc.path, path, docs_listing, source, mount)
                if resolved is None:
                    checked += 1
                    fail["target"] += 1
                    findings.append(Finding("link-target-missing", "link target is not a file or directory", doc.path, n))
                    continue
                if isinstance(resolved, str):
                    checked += 1
                    fail["escape"] += 1
                    findings.append(Finding("link-escapes-root", "link leaves the repository", doc.path, n))
                    continue
                where, rel, is_dir = resolved
                if not frag or _LINE_ANCHOR.fullmatch(frag) and not is_dir:
                    checked += 1
                    ok += 1
                    continue
                targets = anchors_for(where, rel) if not is_dir else None
                if targets is None:
                    anchor_unverifiable += 1       # an anchor into something that is not Markdown: nothing to check
                    continue
                checked += 1
                if frag in targets:
                    ok += 1
                else:
                    fail["anchor"] += 1
                    findings.append(Finding("link-anchor-missing", "anchor is not a heading of the target", doc.path, n))
    detail: dict[str, int | float | bool | str] = {
        "checked": checked, "images": images, "web_excluded": web, "other_scheme_excluded": other,
        "absolute_excluded": absolute, "anchor_unverifiable": anchor_unverifiable,
        "fail_target": fail["target"], "fail_anchor": fail["anchor"], "fail_escape": fail["escape"],
        "fail_empty": fail["empty"],
    }
    return LinksResult(Component.precision("C1", ok, checked, detail), findings)


def _resolve(doc_path: str, path: str, docs_listing: Listing, source: Listing, mount: str
             ) -> tuple[str, str, bool] | str | None:
    """(where, relative path, is a directory) | "escape" | None (nothing there)."""
    if "\x00" in path or "\\" in path:
        return None
    here = posixpath.dirname(doc_path)
    in_docs = posixpath.normpath(posixpath.join(here, path))
    if not (in_docs == ".." or in_docs.startswith("../")):
        if in_docs in docs_listing.files:
            return "docs", in_docs, False
        if in_docs in docs_listing.dirs or in_docs == ".":
            return "docs", in_docs, True
    in_repo = posixpath.normpath(posixpath.join(mount, here, path)) if mount else in_docs
    if in_repo == ".." or in_repo.startswith("../"):
        return "escape"
    if in_repo in source.files:
        return "src", in_repo, False
    if in_repo in source.dirs or in_repo == ".":
        return "src", in_repo, True
    return None

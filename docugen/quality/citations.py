"""Citations: do they exist (A1a), do they support the statement that carries them (A1b), how many statements
carry one that holds (C2).

A citation is ``path:N`` or ``path:N-M`` in prose, a table or a ``## Sources`` line, outside fenced code, with
``path`` relative to the source root. The three measures are deliberately different:

* A1a, existence: the path is a regular file of the source tree (found by the walk, so never through a symbolic
  link and never outside the root), ``1 <= N <= M <= lines`` and the range is not all blank. Precision-type.
  It saturates near 1.0 (the spot check found 0 failures in 371 citations that were off by dozens of lines at the
  tip of the branch), so it is a floor, not a discriminator. Also reported: whether each document's
  ``## Sources`` list equals the set of files the document cites by line.
* A1b, support: for each statement that has a citation and at least one token (see ``tokens.support_tokens``),
  1 if every token is in the cited lines +-5, 0.5 if every token is in the cited file(s) but not all within the
  lines, 0 if one is absent. Statements with no token are untestable: excluded and counted. Precision-type on
  "scored 1"; the mean over all testable statements is reported in the detail.
* C2, coverage: statements whose citations all passed A1a, over all statements. Exact ratio.

Findings carry a rule id, the document path and a line: never the text of a statement or of a source line.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..verify.common import Finding
from .fs import MAX_FILE_BYTES, Budget, Listing, looks_binary, normalise_rel, read_regular
from .mdparse import ParsedDoc
from .model import Component
from .tokens import Citation, count_words, extension_ok, find_citations, support_level, support_tokens

MARGIN_LINES = 5
# A sentence needs 6 words (the brief); a table row or a list item is a statement from 3 (a route row is
# "POST /sessions/github | createGithubSession | none | no | GitHub" and carries its claim in few words).
MIN_WORDS = {"sentence": 6, "row": 3, "item": 3}

OK = "ok"
MISSING = "missing"
RANGE = "range"
BLANK = "blank"
UNVERIFIABLE = "unverifiable"

_COLLAPSE = re.compile(r"\s+")


@dataclass
class SourceText:
    lines: list[str]
    _collapsed: str | None = None

    @property
    def nlines(self) -> int:
        return len(self.lines)

    def collapsed(self) -> str:
        if self._collapsed is None:
            self._collapsed = _COLLAPSE.sub(" ", "\n".join(self.lines))
        return self._collapsed

    def window(self, start: int, end: int, margin: int = MARGIN_LINES) -> str:
        lo = max(1, start - margin)
        hi = min(self.nlines, end + margin)
        return _COLLAPSE.sub(" ", "\n".join(self.lines[lo - 1: hi]))


class SourceFiles:
    """The cited files of the source tree, read once each, only if the walk found them as regular files."""

    def __init__(self, listing: Listing) -> None:
        self._listing = listing
        self._texts: dict[str, SourceText | str] = {}
        self._checks: dict[tuple[str, int, int], str] = {}

    def _load(self, rel: str) -> SourceText | str:
        cached = self._texts.get(rel)
        if cached is not None:
            return cached
        result: SourceText | str
        size = self._listing.files.get(rel)
        if size is None:
            result = MISSING
        elif size > MAX_FILE_BYTES:
            result = UNVERIFIABLE
        else:
            data = read_regular(self._listing.root, rel, MAX_FILE_BYTES)
            if data is None:
                result = UNVERIFIABLE
            elif len(data) > MAX_FILE_BYTES or looks_binary(data):
                result = UNVERIFIABLE
            else:
                lines = data.decode("utf-8", errors="replace").split("\n")
                if lines and lines[-1] == "":
                    lines.pop()
                result = SourceText(lines)
        self._texts[rel] = result
        return result

    def text(self, rel: str) -> SourceText | None:
        t = self._load(rel)
        return t if isinstance(t, SourceText) else None

    def check(self, c: Citation) -> str:
        rel = normalise_rel(c.path)
        if rel is None:
            return MISSING
        key = (rel, c.start, c.end)
        got = self._checks.get(key)
        if got is not None:
            return got
        t = self._load(rel)
        if isinstance(t, str):
            status = t
        elif c.start < 1 or c.end < c.start or c.end > t.nlines:
            status = RANGE
        elif all(not line.strip() for line in t.lines[c.start - 1: c.end]):
            status = BLANK
        else:
            status = OK
        self._checks[key] = status
        return status


@dataclass(frozen=True)
class Statement:
    doc: str
    line: int
    kind: str
    text: str
    cites: tuple[Citation, ...]


def statements(docs: Sequence[ParsedDoc], budget: Budget) -> list[Statement]:
    """Every statement of every document: a unit with enough words once its citations are taken out."""
    out: list[Statement] = []
    for doc in docs:
        budget.check()
        for u in doc.units:
            if count_words(u.text) >= MIN_WORDS[u.kind]:
                out.append(Statement(doc.path, u.line, u.kind, u.text, tuple(find_citations(u.text))))
    return out


def _doc_citations(doc: ParsedDoc) -> tuple[list[tuple[int, Citation]], list[tuple[int, Citation]]]:
    """(citations in the body, citations in the Sources section), each with its line."""
    body = [(n, c) for n, line in doc.body for c in find_citations(line)]
    srcs = [(n, c) for n, line in doc.sources for c in find_citations(line)]
    return body, srcs


_LIST_MARK = re.compile(r"^\s*(?:[-*+]|\d{1,9}[.)])\s+")


def sources_entries(doc: ParsedDoc) -> list[tuple[int, str]]:
    """(line, normalised path) for each path a document lists under ``## Sources``. Cited ones count as listed."""
    out: list[tuple[int, str]] = []
    for n, line in doc.sources:
        t = _LIST_MARK.sub("", line).strip().replace("`", "")
        if not t:
            continue
        found = find_citations(t)
        if found:
            paths = [c.path for c in found]
        else:
            paths = [tok for tok in re.split(r"[,\s]+", t)
                     if tok and re.fullmatch(r"[A-Za-z0-9_@+~./-]+", tok)
                     and any(ch.isalpha() for ch in tok)
                     and (extension_ok(tok.rstrip("/").rsplit("/", 1)[-1]) or "/" in tok)]
        for p in paths:
            rel = normalise_rel(p)
            out.append((n, rel if rel is not None else "\x00"))
    return out


@dataclass
class ExistenceResult:
    component: Component
    findings: list[Finding]


def existence(docs: Sequence[ParsedDoc], files: SourceFiles, listing: Listing, budget: Budget) -> ExistenceResult:
    """A1a over every citation occurrence of every document (the spot check counted occurrences: 371)."""
    findings: list[Finding] = []
    total = ok = unverifiable = 0
    fail = {MISSING: 0, RANGE: 0, BLANK: 0}
    cited_files: set[str] = set()
    docs_with_sources = docs_equal = unlisted = uncited = listed_missing = 0
    for doc in docs:
        budget.check()
        body, srcs = _doc_citations(doc)
        for n, c in body + srcs:
            total += 1
            status = files.check(c)
            rel = normalise_rel(c.path)
            if rel is not None:
                cited_files.add(rel)
            if status == OK:
                ok += 1
            elif status == UNVERIFIABLE:
                unverifiable += 1
            else:
                fail[status] += 1
                rule = {MISSING: "cite-file-missing", RANGE: "cite-range", BLANK: "cite-blank"}[status]
                findings.append(Finding(rule, "citation does not hold", doc.path, n))
        # the Sources list against the files cited by line in the body
        if not doc.has_sources:
            findings.append(Finding("sources-missing", "no ## Sources section", doc.path, 0))
            continue
        docs_with_sources += 1
        first_line: dict[str, int] = {}
        for n, c in body:
            r = normalise_rel(c.path)
            if r is not None:
                first_line.setdefault(r, n)
        cited = set(first_line)
        listed: dict[str, int] = {}
        for n, p in sources_entries(doc):
            listed.setdefault(p, n)
            if p == "\x00" or p not in listing.files:
                listed_missing += 1
                findings.append(Finding("sources-file-missing", "listed path is not a file of the source", doc.path, n))
        missing_from_list = sorted(p for p in cited if p not in listed)
        not_cited = sorted(p for p in listed if p not in cited and p != "\x00")
        unlisted += len(missing_from_list)
        uncited += len(not_cited)
        for p in missing_from_list:
            findings.append(Finding("sources-unlisted", "cited file is not in ## Sources", doc.path, first_line.get(p, 0)))
        for p in not_cited:
            findings.append(Finding("sources-uncited", "listed file is not cited by line", doc.path, listed[p]))
        if not missing_from_list and not not_cited:
            docs_equal += 1
    n_checked = ok + sum(fail.values())
    detail: dict[str, int | float | bool | str] = {
        "citations": total, "checked": n_checked, "unverifiable": unverifiable,
        "fail_missing": fail[MISSING], "fail_range": fail[RANGE], "fail_blank": fail[BLANK],
        "distinct_files": len(cited_files),
        "docs": len(docs), "docs_with_sources": docs_with_sources, "sources_equal": docs_equal,
        "sources_unlisted": unlisted, "sources_uncited": uncited, "sources_file_missing": listed_missing,
    }
    return ExistenceResult(Component.precision("A1a", ok, n_checked, detail), findings)


@dataclass(frozen=True)
class StatementScore:
    doc: str
    line: int
    score: float
    tokens: int


@dataclass
class SupportResult:
    component: Component
    findings: list[Finding]
    scores: list[StatementScore]


def support_score(tokens: Sequence[str], cites: Sequence[Citation], files: SourceFiles) -> float | None:
    """1.0, 0.5 or 0.0 for one statement; None if none of its citations could be read (excluded by the caller)."""
    checks = [(c, files.check(c)) for c in cites]
    if all(status == UNVERIFIABLE for _, status in checks):
        return None
    windows: list[str] = []
    texts: list[str] = []
    cited_files: list[str] = []
    seen_files: set[str] = set()
    for c, status in checks:
        rel = normalise_rel(c.path)
        if rel is None or status == MISSING:
            continue
        st = files.text(rel)
        if rel not in seen_files:
            seen_files.add(rel)
            cited_files.append(rel)
            if st is not None:
                texts.append(st.collapsed())
        if st is not None and status == OK:
            windows.append(st.window(c.start, c.end))
    window = " ".join(windows)
    levels = [support_level(t, window, texts, cited_files) for t in tokens]
    if all(lv == 2 for lv in levels):
        return 1.0
    if all(lv >= 1 for lv in levels):
        return 0.5
    return 0.0


def support(stmts: Sequence[Statement], files: SourceFiles, budget: Budget) -> SupportResult:
    """A1b over every statement with a citation."""
    findings: list[Finding] = []
    scores: list[StatementScore] = []
    cited = untestable = unverifiable = full = partial = absent = 0
    total_score = 0.0
    for s in stmts:
        if not s.cites:
            continue
        budget.check()
        cited += 1
        tokens = support_tokens(s.text)
        if not tokens:
            untestable += 1
            continue
        sc = support_score(tokens, s.cites, files)
        if sc is None:
            unverifiable += 1
            continue
        scores.append(StatementScore(s.doc, s.line, sc, len(tokens)))
        total_score += sc
        if sc == 1.0:
            full += 1
        elif sc == 0.5:
            partial += 1
            findings.append(Finding("support-partial", "tokens are in the cited file but not the cited lines", s.doc, s.line))
        else:
            absent += 1
            findings.append(Finding("support-absent", "a token is not in the cited file", s.doc, s.line))
    testable = full + partial + absent
    detail: dict[str, int | float | bool | str] = {
        "statements_cited": cited, "testable": testable, "untestable": untestable, "unverifiable": unverifiable,
        "full": full, "partial": partial, "absent": absent,
        "mean_support": (total_score / testable) if testable else 0.0,
    }
    return SupportResult(Component.precision("A1b", full, testable, detail), findings, scores)


def coverage(stmts: Sequence[Statement], files: SourceFiles) -> Component:
    """C2: statements whose own citations all passed A1a, over all statements. Exact."""
    covered = uncited = failed = 0
    for s in stmts:
        if not s.cites:
            uncited += 1
        elif all(files.check(c) == OK for c in s.cites):
            covered += 1
        else:
            failed += 1
    detail: dict[str, int | float | bool | str] = {
        "statements": len(stmts), "covered": covered, "uncited": uncited, "cited_failed": failed,
    }
    return Component.coverage("C2", covered, len(stmts), detail)


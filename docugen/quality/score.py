"""Run every check of DQ-0.3.1 on a set of delivered documents and the source they describe.

Reads two directories; writes nothing; runs nothing it reads. Deterministic: the same two trees give the same
``Result`` (files are walked in sorted order, sets are only used for membership). The one reader of a clock is
``fs.Budget``, which can only stop a run: a component that is cut short is ``not_measured``.
"""

from __future__ import annotations

import os
import posixpath
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field

from ..verify.common import Finding
from . import citations, diagrams, identifiers, links, recall, surface
from .fs import (Budget, BudgetExceeded, DocSet, Listing, NoSourceText, OverLimit, ScoreInputError, list_tree,
                 load_docs)
from .mdparse import ParsedDoc, parse_markdown
from .model import DEFAULT_WEIGHTS, Component, Result, aggregate

DEFAULT_MOUNT = "docs"
ALL_COMPONENTS = tuple(DEFAULT_WEIGHTS)
MAX_FINDINGS = 500          # findings listed in an output; the per-rule counts are always complete


@dataclass
class Report:
    result: Result
    findings: list[Finding]
    stats: Mapping[str, int | str] = field(default_factory=dict)
    statement_scores: list[citations.StatementScore] = field(default_factory=list)

    def findings_by_rule(self) -> dict[str, int]:
        return dict(sorted(Counter(f.rule for f in self.findings).items()))


def _safe_path(p: str) -> str:
    return "".join(ch if (ch.isalnum() and ch.isascii()) or ch in "._/- " else "?" for ch in p)[:200]


def sanitise(findings: list[Finding]) -> list[Finding]:
    """Findings sorted by (path, line, rule), with the path made safe to print."""
    clean = [Finding(f.rule, f.message, _safe_path(f.path), f.line) for f in findings]
    return sorted(clean, key=lambda f: (f.path, f.line, f.rule))


def _mount_for(docs_root: str, source_root: str, explicit: str | None) -> tuple[str, str | None]:
    """(where the documents sit in the repository, the physical path of the documents inside the source or None)."""
    inside: str | None = None
    if docs_root == source_root or docs_root.startswith(source_root.rstrip(os.sep) + os.sep):
        inside = os.path.relpath(docs_root, source_root).replace(os.sep, "/")
        if inside == ".":
            inside = ""
    if explicit is not None:
        e = posixpath.normpath(explicit.strip("/")) if explicit.strip("/") else ""
        if e == "." or e == "":
            return "", inside or None
        if e == ".." or e.startswith("../"):
            raise ScoreInputError("bad documents mount")
        return e, inside or None
    if inside is not None:
        return inside, inside or None
    return DEFAULT_MOUNT, None


def score(docs_dir: str, source_dir: str, *, weights: Mapping[str, float] | None = None, weights_custom: bool = False,
          docs_mount: str | None = None, budget: Budget | None = None) -> Report:
    """Score ``docs_dir`` (Markdown documents) against ``source_dir``. Raises ScoreInputError if either is unreadable."""
    budget = budget or Budget()
    docset: DocSet | None
    try:
        docset = load_docs(docs_dir, budget)
    except BudgetExceeded:
        docset = None
    source: Listing | None
    try:
        source = list_tree(source_dir, budget)
    except BudgetExceeded:
        source = None
    if docset is None:
        # the documents themselves could not be listed in time: nothing to check
        return _all_not_measured(weights, weights_custom, "budget_exceeded")
    mount, inside = _mount_for(docset.listing.root, source.root if source else os.path.realpath(source_dir), docs_mount)

    components: list[Component] = []
    findings: list[Finding] = []
    scores: list[citations.StatementScore] = []
    stats: dict[str, int | str] = {"docs": len(docset.docs), "source_files": len(source.files) if source else 0,
                                   "docs_mount": _safe_path(mount)}

    def not_measured(ids: tuple[str, ...], reason: str) -> None:
        for cid in ids:
            components.append(Component.not_measured(cid, reason))

    if docset.over_limit:
        not_measured(ALL_COMPONENTS, "doc_over_limit")
        return _finish(components, findings, stats, scores, weights, weights_custom)
    if source is None:
        not_measured(ALL_COMPONENTS, "budget_exceeded")
        return _finish(components, findings, stats, scores, weights, weights_custom)

    parsed: list[ParsedDoc] = []
    try:
        for d in docset.docs:
            budget.check()
            parsed.append(parse_markdown(d.path, d.text))
    except BudgetExceeded:
        not_measured(ALL_COMPONENTS, "budget_exceeded")
        return _finish(components, findings, stats, scores, weights, weights_custom)

    files = citations.SourceFiles(source, exclude=inside)      # the documents inside the source are not source
    stmts: list[citations.Statement] = []
    stmts_ok = False
    try:
        stmts = citations.statements(parsed, budget)
        stats["statements"] = len(stmts)
        stmts_ok = True
    except BudgetExceeded:
        pass
    try:
        ex = citations.existence(parsed, files, source, budget)
        components.append(ex.component)
        findings.extend(ex.findings)
    except BudgetExceeded:
        not_measured(("A1a",), "budget_exceeded")
    if stmts_ok:
        try:
            sup = citations.support(stmts, files, budget)
            components.append(sup.component)
            findings.extend(sup.findings)
            scores = sup.scores
        except BudgetExceeded:
            not_measured(("A1b",), "budget_exceeded")
        try:
            budget.check()
            components.append(citations.coverage(stmts, files))
        except BudgetExceeded:
            not_measured(("C2",), "budget_exceeded")
    else:
        not_measured(("A1b", "C2"), "budget_exceeded")

    # the diagrams (A3, B3): found first, because A3 asks the same source scan as A2 about their labels
    dset: diagrams.DiagramSet | None = None
    lt = diagrams.LabelTokens()
    try:
        dset = diagrams.find_diagrams(docset, budget)
        lt = diagrams.collect_tokens(dset, budget)
        stats["diagrams"] = dset.total
    except BudgetExceeded:
        dset = None
        not_measured(("A3", "B3"), "budget_exceeded")

    index: identifiers.SourceIndex | None = None
    a2_failure = ""
    try:
        ir = identifiers.check(parsed, docset.listing, source, mount, budget, inside, lt.extra())
        components.append(ir.component)
        findings.extend(ir.findings)
        index = ir.index
    except BudgetExceeded:
        a2_failure = "budget_exceeded"
    except OverLimit:
        a2_failure = "over_limit"
    except NoSourceText:
        a2_failure = "no_source_text"
    if a2_failure:
        not_measured(("A2",), a2_failure)

    if dset is not None:
        if not diagrams.has_any(dset):
            components.append(Component.not_applicable("A3", {"diagrams": 0}))
        elif dset.unreadable:
            components.append(Component.not_measured("A3", "diagram_unreadable",
                                                     {"diagrams": dset.total, "unreadable": dset.unreadable}))
        elif index is None:
            not_measured(("A3",), a2_failure or "budget_exceeded")
        else:
            a3, a3_findings = diagrams.grounding(dset, lt, index)
            components.append(a3)
            findings.extend(a3_findings)

    # the surface of the source: B3 reads its counts, B1, A4 and B2 its items and the lines of code per top-level directory
    scanned: surface.Scan | None = None
    scan_failure = ""
    try:
        scanned = surface.scan_all(source, budget, inside or None)
    except BudgetExceeded:
        scan_failure = "budget_exceeded"
    except OverLimit:
        scan_failure = "over_limit"
    if dset is not None:
        if scanned is not None:
            components.append(diagrams.coverage(scanned.surface, dset))
        else:
            not_measured(("B3",), scan_failure)
    if scanned is None:
        not_measured(("B1", "A4", "B2"), scan_failure)
    else:
        try:
            if stmts_ok:
                components.append(recall.recall(scanned.items, stmts, files, budget))
            else:
                not_measured(("B1",), "budget_exceeded")
        except BudgetExceeded:
            not_measured(("B1",), "budget_exceeded")
        try:
            a4, a4_findings = recall.precision(scanned.items, parsed, docset, budget)
            components.append(a4)
            findings.extend(a4_findings)
        except BudgetExceeded:
            not_measured(("A4",), "budget_exceeded")
        try:
            components.append(recall.module_coverage(scanned, docset, budget))
        except BudgetExceeded:
            not_measured(("B2",), "budget_exceeded")

    try:
        lr = links.check(parsed, docset.listing, source, mount, budget)
        components.append(lr.component)
        findings.extend(lr.findings)
    except BudgetExceeded:
        not_measured(("C1",), "budget_exceeded")

    return _finish(components, findings, stats, scores, weights, weights_custom)


def _finish(components: list[Component], findings: list[Finding], stats: dict[str, int | str],
            scores: list[citations.StatementScore], weights: Mapping[str, float] | None,
            weights_custom: bool) -> Report:
    result = aggregate(components, weights, weights_custom=weights_custom)
    stats["findings"] = len(findings)
    return Report(result, sanitise(findings), stats, scores)


def _all_not_measured(weights: Mapping[str, float] | None, weights_custom: bool, reason: str) -> Report:
    comps = [Component.not_measured(cid, reason) for cid in ALL_COMPONENTS]
    return _finish(comps, [], {"docs": 0, "source_files": 0}, [], weights, weights_custom)

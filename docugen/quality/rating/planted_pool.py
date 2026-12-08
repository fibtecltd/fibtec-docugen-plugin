"""The planted-error classes pooled over every benchmark session (rating protocol section 5).

    python -m docugen.quality.rating.planted_pool --results FILE [--results FILE ...] [--json]

WHY: a class of planted error needs 30 plants to meet the owner's bar (0 misses in 30, an upper
bound of 9.5%), and one document seldom has 30 places for every class. The owner's decision of
2026-12-06: "Count planted sites across all benchmark sessions, not per document. If a class still
has fewer than 30 sites pooled, report it as a limit with the exact bound for the n reached
(1 - 0.05^(1/n), e.g. 0 of 20 is about 14%) and mark it 'not met at the 10% bar'. No new sites
invented to reach 30." This module reads the ``results.json`` of each benchmark session (the file
``python -m docugen.quality.bench score`` writes), adds up per class the plants (n) and the misses
(k) over all of them, and says per class what the pooled figures make of it. It plants and scores
nothing, reads no document and calls no scorer.

Per class the report gives n (plants pooled), k (misses pooled), the exact one-sided 95% upper
bound on the miss rate (``analysis.miss_bound``, the same function as the analysis), the number of
sessions that planted at least one, the places the sessions had in all (``sites_available``: more
than n when a session planted fewer than it could, because ``--per-class`` capped it) and ONE
status, written exactly as one of:

  met                                         n is at least 30 and the bound is at most 10%
  not met at the 10% bar                      n is under 30, or the bound is over 10%; ``reason``
                                              is ``fewer_than_30_sites``, ``bound_above_10_percent``
                                              or, for both, the first, ``_and_`` and the second
  known blind spot (reported, never a gate)   the class expects no component to move (the negated
                                              sentence, the swapped diagram edge, P4): n and k are
                                              reported, nothing is gated
  no sites                                    n is 0: no session planted one, the bound is null

Exit status: 0 when the report was made (a class that is not met is a result), 2 on a usage error
or a malformed input. The output is counts, class keys, ids and component ids, fixed words and the
two version strings, each checked against a plain pattern: never a document, a path or a value read
from a file other than those. With ``--json`` it is ONE JSON object with sorted keys; without it, a
table. A refusal is a fixed message naming the position of the file on the command line
(``results #2``), never its path.

WHERE THE PROTOCOL OR THE BRIEF IS SILENT (the simplest reading was taken; change these first)
  1. n is the number of plants (``planted``) and k the number missed (``missed``), the figures the
     benchmark itself judges a class on, so a session reports what ``bench`` reports and the pool
     only adds. A class that a session did not list adds nothing.
  2. A variant that no component can see (``removed-definition``'s ``def-residual``) is counted as a
     miss, as ``bench`` counts it: it is a documented limit of the scorer inside a gated class, and
     the pool does not take it out. The per-variant counts are not pooled.
  3. Results of different PLANTED_VERSIONs are refused (the classes, the site rules and the
     mutations are named together by that version). Results of different SCORER versions are not
     refused: they are listed (``scorer_versions``) and ``mixed_scorer_versions`` says so, because
     a pooled miss rate over two scorers describes neither, and that is for the owner to judge.
  4. The same session twice (the same file, or the same ``manifest_sha256`` in two files) would
     count its plants twice and make a class look met: it is refused.
  5. Sessions are not independent when two of them are of one repository; the results file carries
     no repository, so the pool cannot see it and says nothing about it.
  6. A blind-spot class with n = 0 is "no sites" (nothing to report), and with n above 0 is a known
     blind spot whatever its k: the class is told by its ``expected`` list being empty, read from
     the results and required to be the same in every file that lists the class.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from .analysis import PLANTED_MIN_PLANTS, PLANTED_MISS_BOUND_MAX, planted_verdict

POOL_VERSION = "PP-1.0.0"              # a change of any figure's definition is a new version
MAX_RESULTS_BYTES = 64 << 20           # a results file larger than this is not one of ours
ROUND_DIGITS = 6

# the words name the 30 sites and the 10% bar of analysis.PLANTED_MIN_PLANTS and
# PLANTED_MISS_BOUND_MAX: a test pins both, so that one cannot move without the other
STATUS_MET = "met"
STATUS_NOT_MET = "not met at the 10% bar"
STATUS_BLIND_SPOT = "known blind spot (reported, never a gate)"
STATUS_NO_SITES = "no sites"
STATUSES = (STATUS_MET, STATUS_NOT_MET, STATUS_BLIND_SPOT, STATUS_NO_SITES)
REASON_FEW = "fewer_than_30_sites"
REASON_BOUND = "bound_above_10_percent"
REASON_BOTH = f"{REASON_FEW}_and_{REASON_BOUND}"
SUMMARY_KEYS = {STATUS_MET: "met", STATUS_NOT_MET: "not_met",
                STATUS_BLIND_SPOT: "known_blind_spot", STATUS_NO_SITES: "no_sites"}

_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,39}")
_KEY_RE = re.compile(r"[a-z][a-z0-9-]{0,39}")                  # a class key: "wrong-identifier"
_IDENT_RE = re.compile(r"P[0-9]{1,2}")                         # a protocol id: "P1"
_COMPONENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,15}")      # a component id: "A1b"
_LIMIT_RE = re.compile(r"[a-z][a-z_]{0,39}")                   # a limit word: "token_scorer"
_SHA_RE = re.compile(r"[0-9a-f]{64}")

# fixed words for every refusal: nothing here is ever filled with a value read from a file
_REASONS = {
    "unreadable": "the file cannot be read",
    "too_large": "the file is larger than 64 MiB",
    "json": "the file is not valid JSON",
    "shape": "the file is not a results object with a version and a list of classes",
    "version": "version or scorer_version is missing or not a plain version string",
    "manifest_sha256": "manifest_sha256 is not a SHA-256 in hex",
    "class_entry": "a class entry has a missing or malformed field",
    "class_counts": "a class entry's planted, detected and missed do not add up",
    "class_twice": "a class is listed twice in one file",
    "duplicate_session": "the same session is given twice",
    "mixed_versions": "the results are of more than one PLANTED_VERSION",
    "class_mismatch": "a class is described differently in two files",
}


class PoolError(ValueError):
    """An input is malformed. The message is fixed words and a file position only."""


def _fail(code: str, position: int | None = None) -> PoolError:
    where = f"results #{position}" if position is not None else "results"
    return PoolError(f"{where}: {_REASONS[code]}")


# ── reading one results file ────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class ClassFigures:
    """One class of one session, as the benchmark wrote it."""

    key: str
    number: int
    ident: str | None
    expected: tuple[str, ...]
    limit: str | None
    sites: int
    planted: int
    missed: int


@dataclass(frozen=True)
class SessionResults:
    """What the pool takes from one results file."""

    planted_version: str
    scorer_version: str
    manifest_sha256: str | None
    file_sha256: str
    classes: tuple[ClassFigures, ...]


def _no_constant(_name: str) -> float:
    raise ValueError("NaN and Infinity are not JSON")


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _class_figures(entry: object, position: int) -> ClassFigures:
    if not isinstance(entry, dict):
        raise _fail("class_entry", position)
    key, number, ident = entry.get("class"), entry.get("number"), entry.get("id")
    expected, limit = entry.get("expected"), entry.get("limit")
    if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
        raise _fail("class_entry", position)
    if not _count(number) or number < 1:
        raise _fail("class_entry", position)
    if ident is not None and (not isinstance(ident, str) or _IDENT_RE.fullmatch(ident) is None):
        raise _fail("class_entry", position)
    if not isinstance(expected, list) or any(
            not isinstance(c, str) or _COMPONENT_RE.fullmatch(c) is None for c in expected):
        raise _fail("class_entry", position)
    if limit is not None and (not isinstance(limit, str) or _LIMIT_RE.fullmatch(limit) is None):
        raise _fail("class_entry", position)
    sites, planted, detected, missed = (entry.get(f) for f in
                                        ("sites", "planted", "detected", "missed"))
    if not all(_count(v) for v in (sites, planted, detected, missed)):
        raise _fail("class_entry", position)
    if detected > planted or missed != planted - detected:
        raise _fail("class_counts", position)
    return ClassFigures(key, number, ident, tuple(expected), limit, sites, planted, missed)


def read_results(path: str, position: int) -> SessionResults:
    """Read and validate one ``results.json`` (see the module docstring); refusals are fixed."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_RESULTS_BYTES + 1)
    except OSError:
        raise _fail("unreadable", position) from None
    if len(raw) > MAX_RESULTS_BYTES:
        raise _fail("too_large", position)
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, RecursionError):                     # UnicodeDecodeError is a ValueError
        raise _fail("json", position) from None
    if not isinstance(data, dict):
        raise _fail("shape", position)
    listed = data.get("classes")
    if not isinstance(listed, list) or not listed:
        raise _fail("shape", position)
    version, scorer = data.get("version"), data.get("scorer_version")
    if (not isinstance(version, str) or _VERSION_RE.fullmatch(version) is None
            or not isinstance(scorer, str) or _VERSION_RE.fullmatch(scorer) is None):
        raise _fail("version", position)
    manifest = data.get("manifest_sha256")
    if manifest is not None and (not isinstance(manifest, str)
                                 or _SHA_RE.fullmatch(manifest) is None):
        raise _fail("manifest_sha256", position)
    classes = tuple(_class_figures(entry, position) for entry in listed)
    if len({c.key for c in classes}) != len(classes):
        raise _fail("class_twice", position)
    return SessionResults(version, scorer, manifest, sha256(raw).hexdigest(), classes)


def check_together(sessions: Sequence[SessionResults]) -> None:
    """The refusals that need every file: one PLANTED_VERSION, no session twice, one description
    of each class."""
    if len({s.planted_version for s in sessions}) > 1:
        raise _fail("mixed_versions")
    seen_files: set[str] = set()
    seen_manifests: set[str] = set()
    for position, session in enumerate(sessions, start=1):
        if session.file_sha256 in seen_files or (
                session.manifest_sha256 is not None and session.manifest_sha256 in seen_manifests):
            raise _fail("duplicate_session", position)
        seen_files.add(session.file_sha256)
        if session.manifest_sha256 is not None:
            seen_manifests.add(session.manifest_sha256)
    described: dict[str, tuple[int, str | None, tuple[str, ...], str | None]] = {}
    for position, session in enumerate(sessions, start=1):
        for c in session.classes:
            facts = (c.number, c.ident, c.expected, c.limit)
            if described.setdefault(c.key, facts) != facts:
                raise _fail("class_mismatch", position)


# ── the pool ────────────────────────────────────────────────────────────────────────────────────
def class_status(n: int, k: int, blind_spot: bool) -> dict[str, Any]:
    """The pooled figures of one class and the one status they make (see the module docstring)."""
    if n == 0:
        return {"status": STATUS_NO_SITES, "reason": None, "upper_bound": None,
                "enough_sites": False, "bound_ok": None}
    verdict = planted_verdict(k, n)
    base = {"upper_bound": verdict["upper_bound"], "enough_sites": verdict["enough_plants"],
            "bound_ok": verdict["bound_ok"]}
    if blind_spot:
        return {"status": STATUS_BLIND_SPOT, "reason": None, **base}
    if verdict["meets"]:
        return {"status": STATUS_MET, "reason": None, **base}
    few, over = not verdict["enough_plants"], not verdict["bound_ok"]
    reason = REASON_BOTH if few and over else REASON_FEW if few else REASON_BOUND
    return {"status": STATUS_NOT_MET, "reason": reason, **base}


def pool(sessions: Sequence[SessionResults]) -> dict[str, Any]:
    """Pool the plants and misses per class over all sessions. The refusals of ``check_together``
    are made first."""
    if not sessions:
        raise _fail("shape")
    check_together(sessions)
    totals: dict[str, dict[str, Any]] = {}
    for session in sessions:
        for c in session.classes:
            row = totals.setdefault(c.key, {
                "number": c.number, "id": c.ident, "expected": list(c.expected), "limit": c.limit,
                "n": 0, "k": 0, "sites_available": 0, "sessions": 0})
            row["n"] += c.planted
            row["k"] += c.missed
            row["sites_available"] += c.sites
            row["sessions"] += 1 if c.planted else 0
    classes: dict[str, dict[str, Any]] = {}
    summary = dict.fromkeys(SUMMARY_KEYS.values(), 0)
    for key in sorted(totals):
        row = totals[key]
        blind = not row["expected"]
        verdict = class_status(row["n"], row["k"], blind)
        classes[key] = {**row, "blind_spot": blind, **verdict}
        summary[SUMMARY_KEYS[verdict["status"]]] += 1
    scorers = sorted({s.scorer_version for s in sessions})
    return {
        "tool": "docugen.quality.rating.planted_pool", "pool_version": POOL_VERSION,
        "planted_version": sessions[0].planted_version, "scorer_versions": scorers,
        "mixed_scorer_versions": len(scorers) > 1, "sessions": len(sessions),
        "bar": {"min_plants": PLANTED_MIN_PLANTS, "max_miss_bound": PLANTED_MISS_BOUND_MAX,
                "confidence": 0.95},
        "classes": classes, "summary": summary}


# ── output ──────────────────────────────────────────────────────────────────────────────────────
def _clean(value: Any) -> Any:
    """Round floats for a stable output (the statuses were decided on the unrounded numbers)."""
    if isinstance(value, float):
        return round(value, ROUND_DIGITS) + 0.0
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _label(row: dict[str, Any]) -> str:
    return row["id"] or str(row["number"])


def format_table(report: dict[str, Any]) -> str:
    """The report as text: a header, one line per class in the benchmark's order, the limits."""
    rows = sorted(report["classes"].items(), key=lambda kv: kv[1]["number"])
    bar = report["bar"]
    lines = [
        f"{report['planted_version']} planted errors pooled over {report['sessions']} sessions"
        f"   scorer {', '.join(report['scorer_versions'])}",
        f"bar: a gated class needs at least {bar['min_plants']} plants pooled and an exact"
        f" one-sided 95% upper bound on its miss rate of at most"
        f" {int(bar['max_miss_bound'] * 100)}%; no site is invented to reach it",
        "",
        f"{'#':>2}  {'class':<22} {'n':>5} {'k':>5} {'bound95':>8} {'sessions':>8} {'sites':>6}"
        "  status",
    ]
    for key, row in rows:
        bound = "-" if row["upper_bound"] is None else f"{100 * row['upper_bound']:.1f}%"
        status = row["status"] + (f" ({row['reason']})" if row["reason"] else "")
        lines.append(f"{_label(row):>2}  {key:<22} {row['n']:>5} {row['k']:>5} {bound:>8} "
                     f"{row['sessions']:>8} {row['sites_available']:>6}  {status}")
    counts = report["summary"]
    lines += ["", "classes: " + ", ".join(f"{name} {counts[name]}" for name in
                                          ("met", "not_met", "known_blind_spot", "no_sites"))]
    if report["mixed_scorer_versions"]:
        lines.append("warning: the results are of more than one scorer version")
    notes = [f"{_label(r)} {key}: a limit of the scorer, not a gate"
             for key, r in rows if r["blind_spot"] and r["n"]]
    if notes:
        lines += ["", *notes]
    return "\n".join(lines)


# ── the command line ────────────────────────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality.rating.planted_pool",
                                 description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--results", action="append", required=True,
                    help="the results.json of one benchmark session (repeat for each session)")
    ap.add_argument("--json", action="store_true", help="print one JSON object, sorted keys")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        sessions = [read_results(path, i) for i, path in enumerate(args.results, start=1)]
        report = pool(sessions)
    except PoolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(_clean(report), sort_keys=True, indent=2))
    else:
        print(format_table(_clean(report)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

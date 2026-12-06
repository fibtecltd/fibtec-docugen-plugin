"""The analysis of the blind rating protocol (quality-rating-protocol sections 0, 1, 3, 4, 6, 7).

    python -m docugen.quality.rating.analysis analyse --ratings FILE [--ratings FILE ...]
        --scores FILE --seed N [--addenda FILE ...] [--rerate FILE ...] [--resamples N]
    python -m docugen.quality.rating.analysis stop-check --ratings FILE [--ratings FILE ...]
        --scores FILE --seed N [--expected-component NAME] [--resamples N]

WHY: the owner's thresholds are fixed in advance so that nothing can be bent after a result is
seen. This module computes every figure of the protocol from the locked ratings and the scorer's
output, in one place, with the thresholds written once as constants below, standard library only
and deterministic (every random choice comes from a ``random.Random`` seeded from the command
line). That no rating is read before its batch is locked is the protocol's rule (section 1), kept
by whoever runs this, not something a script can check.

Exit status: 0 whenever the analysis ran (a failed threshold is a result), 2 on a usage error or a
malformed input. The output is ONE JSON object with sorted keys. It carries counts, numbers, fixed
words, the scorer's version and component names (both checked against a plain pattern): never a
rating note, an item id or a repository name. A malformed input is refused with a message made of
fixed words, a file role and a line number, never a value read from the file (a note or an id
could hold a secret or a person's text).

INPUTS (all named on the command line)
  --ratings  CSV, repeatable (one file per batch). Header exactly
             ``item_id,kind,batch,rated_on,rating,label,note``. ``kind`` is statement | session |
             statement_rerate | session_rerate; ``rated_on`` an ISO date; ``note`` is never read
             into any output.
             statement: ``item_id`` is ``<session>:<n>`` (the session is the part before the last
               colon, ``n`` digits); ``label`` is SUPPORTED, PARTLY, NOT SUPPORTED or CANNOT
               JUDGE and ``rating`` is then 2, 1, 0 or empty (a label and a rating that disagree
               are refused).
             session: ``item_id`` is the session id; ``label`` is
               ``coverage=N;diagrams=N;sources=N;inventions=N`` (each N a whole number 0 to 4,
               each name once); ``rating`` is their mean, 0 to 4. The mean is recomputed and a
               row is refused when it differs from ``rating`` by more than 0.01. The recomputed
               mean is the grade the analysis uses.
  --scores   JSON: {"scorer_version": str,
               "sessions": {session: {"score": number|null, "repo": str,
                                      "side": "calibration"|"held_out",
                                      "components": {name: number|null}   (optional)}},
               "statements": {"<session>:<n>": {"class": "SUPPORTED"|"PARTLY"|"NOT_SUPPORTED"}}}
  --addenda  CSV, repeatable, same columns (kinds statement | session only). A row REPLACES the
             rating of the item of the same id and kind, which must already have an original
             rating, and needs a note (the protocol: an addendum "says why"). Two addenda for one
             item are refused.
  --rerate   CSV, repeatable, same columns, kinds statement_rerate | session_rerate only (the same
             rows are also accepted in ``--ratings``). A re-rated item is compared with the
             rating of the same id in each run.

WHAT IS COMPUTED, per run (``original`` and ``with_addenda``; with no addenda the two are the same
object and ``inputs.addenda_rows`` is 0). The threshold is read on ``original``;
``threshold_disagreements`` names every figure whose verdict differs between the two runs.
  session_test    Spearman rho (average ranks for ties) between the scorer's score and the session
                  grade over the held-out sessions; null scores are excluded and counted; a null
                  share above 30% fails the test. Gate: lower 95% bound >= 0.5 AND >= 40
                  held-out sessions AND null share <= 30%.
  statement_test  quadratic-weighted Cohen kappa on the 0/1/2 scale between the rater and the
                  scorer (NOT_SUPPORTED 0, PARTLY 1, SUPPORTED 2), CANNOT JUDGE excluded and
                  counted. Gate: kappa >= 0.6 AND >= 150 statements with a verdict AND CANNOT
                  JUDGE <= 15% of the rated held-out statements. Beside it, never a gate: the 3x3
                  confusion matrix (rows the rater, columns the scorer), the agreement per class,
                  the class shares and the raw agreement.
  intra_rater     the same kappa between a rating and its re-rating (statements on 0/1/2;
                  sessions on the four item scores pooled, a 5x5 matrix over 0 to 4). Below 0.7
                  the ratings "are not reliable enough to test the scorer" and no threshold is
                  then claimed: ``claimed`` is ``met`` and not unreliable.
  Every figure carries n, its 95% interval and what was excluded. The interval is a CLUSTERED
  PERCENTILE BOOTSTRAP, 10,000 resamples, the repository as the resampling unit: a drawn
  repository brings all its sessions and statements.
  planted errors  ``miss_bound(k, n)``: the exact one-sided 95% Clopper-Pearson upper bound of k
                  misses in n plants (0 in 30 gives 0.0950). ``planted_verdict(k, n)`` applies
                  the bar (at most 10%, at least 30 plants).

``stop-check`` (protocol section 7, the owner's rule of 2026-12-05, R2 C): on the CALIBRATION
sessions only, STOP if the point estimate of rho is below 0.30 OR the component whose value falls
most with a lower grade is not the expected one. With 20 sessions this can stop a bad scorer and
cannot show a good one: the output says so.

WHERE THE PROTOCOL IS SILENT OR AMBIGUOUS (the simplest reading was taken; change these first)
  1. kappa's 0.6 is read on the POINT estimate (the protocol puts the "lower 95% bound" only on
     rho: sections 0 and 6). The interval is reported beside it.
  2. The 40 sessions of the rho gate are the held-out sessions that are graded AND in the
     scorer's file, null score or not (a null session still counts as a session of the test);
     rho itself is computed on the non-null ones. Read the other way (40 non-null) the 30% null
     allowance could never be used.
  3. The null share is nulls over those same sessions. The CANNOT JUDGE share is over the rated
     held-out statements whose session is in the scorer's file. The 150 are statements with a
     verdict AND a scorer class.
  4. A rated item that the scorer file cannot place (its session is missing, or on the other
     side, or the statement has no class) is excluded and counted under its own fixed word,
     never guessed.
  5. Percentile method: the 2.5th and 97.5th percentiles by linear interpolation between order
     statistics (the usual "type 7"). A resample where the statistic is undefined (a constant
     variable) is dropped and counted. A resample picks clusters with
     ``int(rng.random() * n)``, which is the same on every Python 3.
  6. The repository is the cluster even when every repository has one session (then it is the
     session). Each statistic has its own random stream, derived from the seed and the
     statistic's name by SHA-256, so adding a statistic never moves another's interval. Both runs
     use the same seed. The order of rows in a file changes nothing.
  7. The calibration result is not reported by ``analyse`` (section 6 wants it apart:
     ``stop-check`` gives it).
  8. Intra-rater reliability is False when any defined kappa is below 0.7, True when every
     re-rated figure has a kappa and each is at least 0.7, and None otherwise (nothing re-rated,
     or a kappa that does not exist). ``claimed`` is blocked only by False.
  9. stop-check: "the component that falls most" is the one with the largest least-squares slope
     of its value on the session grade (components are 0 to 1, so slopes compare); a tie that
     includes the expected one passes. No component with a positive slope, or an expected one
     that was not measured, counts as "not the expected one"; with no defined slope at all, or
     no ``components`` in the file, the second condition is reported as not evaluated. An
     undefined rho (a constant score) counts as a stop. A name that the file does not have is
     refused. Only the original ratings are used (no addenda).
 10. stop-check runs on whatever number of calibration sessions it is given; ``expected_n`` (20)
     is reported, not enforced.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import re
import sys
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from typing import Any

ANALYSIS_VERSION = "RA-1.0.0"          # a change of any figure's definition is a new version

# ── the owner's thresholds (protocol section 0 and 6), written once ─────────────────────────────
RHO_LOWER_BOUND_MIN = 0.5              # the lower 95% bound of rho
RHO_MIN_SESSIONS = 40                  # held-out sessions
NULL_SHARE_MAX = Fraction(30, 100)     # a null share above this fails the session test
KAPPA_MIN = 0.6                        # weighted kappa, on the point estimate (decision 1)
KAPPA_MIN_STATEMENTS = 150             # held-out statements with a verdict
CANNOT_JUDGE_SHARE_MAX = Fraction(15, 100)   # above this the kappa test fails
INTRA_RATER_KAPPA_MIN = 0.7            # below this the ratings cannot test the scorer
PLANTED_MISS_BOUND_MAX = 0.10          # the upper 95% bound on the miss rate
PLANTED_MIN_PLANTS = 30                # per gated class
STOP_RHO_MIN = 0.30                    # the stop check's rho (owner, R2 C)
STOP_EXPECTED_SESSIONS = 20            # the calibration sessions
BOOTSTRAP_RESAMPLES = 10_000
CONFIDENCE = 0.95
LOWER_QUANTILE, UPPER_QUANTILE = 0.025, 0.975
MIN_CLUSTERS = 10                      # fewer repositories: the interval is optimistic (section 6)
MEAN_TOLERANCE = Fraction(1, 100)      # a session's stated mean against the mean of its four items
SLOPE_EPS = 1e-12                      # a slope smaller than this is no slope
ROUND_DIGITS = 6

COLUMNS = ("item_id", "kind", "batch", "rated_on", "rating", "label", "note")
ORIGINAL_KINDS = frozenset({"statement", "session"})
RERATE_KINDS = frozenset({"statement_rerate", "session_rerate"})
ALL_KINDS = ORIGINAL_KINDS | RERATE_KINDS
CANNOT_JUDGE = "CANNOT JUDGE"
STATEMENT_LABELS = {"SUPPORTED": 2, "PARTLY": 1, "NOT SUPPORTED": 0}
CLASS_NAMES = ("NOT_SUPPORTED", "PARTLY", "SUPPORTED")      # index = the 0/1/2 scale
SCORER_CLASSES = {name: i for i, name in enumerate(CLASS_NAMES)}
ITEM_KEYS = ("coverage", "diagrams", "sources", "inventions")
SIDES = ("calibration", "held_out")
ITEM_SCALE = 5                         # session item scores 0 to 4

# a session id: no space, colon, comma, semicolon, quote, backslash or control character
_ID_RE = re.compile(r"[^\s:,;\"\\\x00-\x1f\x7f]{1,200}")
_DECIMAL_RE = re.compile(r"[0-9]{1,2}(\.[0-9]{1,6})?")
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{0,39}")               # a component name
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,39}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# fixed words for every refusal: nothing here is ever filled with a value read from a file
_REASONS = {
    "unreadable": "the file cannot be read",
    "csv": "the file is not readable as UTF-8 CSV",
    "header": "the header is not exactly item_id,kind,batch,rated_on,rating,label,note",
    "cells": "the row does not have exactly seven cells",
    "kind": "kind is not allowed in this file",
    "item_id": "item_id is empty or not of the form for its kind",
    "batch": "batch is empty",
    "rated_on": "rated_on is not an ISO date",
    "label": "label is not allowed for this kind",
    "rating": "rating does not match the label or is out of range",
    "mean": "rating differs from the mean of the four items by more than 0.01",
    "note": "an addendum needs a note saying why",
    "duplicate": "the item appears twice",
    "no_original": "an addendum names an item with no original rating of that kind",
    "json": "the file is not valid JSON",
    "scorer_version": "scorer_version is missing or not a plain version string",
    "sessions": "sessions is missing or is not an object of session entries",
    "session_entry": "a session entry lacks a valid score, repo or side",
    "components": "a session's components are not an object of names and numbers or null",
    "statements": "statements is missing or is not an object of class entries",
    "statement_entry": "a statement entry has no valid class or its id is not <session>:<n>",
    "expected_missing": "components are present, so --expected-component is required",
    "expected_unknown": "the expected component is not in the calibration sessions' components",
}


class InputError(ValueError):
    """An input is malformed. The message is fixed words, a file role and a line number only."""


def _fail(role: str, code: str, line: int | None = None) -> InputError:
    where = f"{role} line {line}" if line is not None else role
    return InputError(f"{where}: {_REASONS[code]}")


# ── the statistics ──────────────────────────────────────────────────────────────────────────────
def _ranks2(values: Sequence[float]) -> list[int]:
    """Twice the average rank (1-based) of each value: ties give whole numbers, so it is exact."""
    order = sorted(range(len(values)), key=values.__getitem__)
    out = [0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for t in range(i, j + 1):
            out[order[t]] = i + j + 2          # the ranks i+1..j+1 average (i+j+2)/2
        i = j + 1
    return out


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman's rho: Pearson's r on average ranks. None for under two pairs or a constant."""
    n = len(x)
    if n != len(y):
        raise ValueError("unequal lengths")
    if n < 2:
        return None
    rx, ry = _ranks2(x), _ranks2(y)
    sx, sy = sum(rx), sum(ry)
    vx = n * sum(a * a for a in rx) - sx * sx          # exact integers: constant means exactly 0
    vy = n * sum(b * b for b in ry) - sy * sy
    if vx == 0 or vy == 0:
        return None
    cov = n * sum(a * b for a, b in zip(rx, ry, strict=True)) - sx * sy
    return max(-1.0, min(1.0, cov / (math.sqrt(vx) * math.sqrt(vy))))


def weighted_kappa(matrix: Sequence[Sequence[int]]) -> float | None:
    """Quadratic-weighted Cohen's kappa of a square count matrix (rows the first rater).

    kappa = 1 - sum(w O) / sum(w E) with w = (i - j)^2 and E the product of the margins over N;
    done in exact integers and one division. None when there are no pairs or the expected
    disagreement is 0 (both raters used one category only: kappa does not exist, and the raw
    agreement is reported instead).
    """
    k = len(matrix)
    total = sum(sum(row) for row in matrix)
    rows = [sum(row) for row in matrix]
    cols = [sum(matrix[i][j] for i in range(k)) for j in range(k)]
    observed = sum((i - j) ** 2 * matrix[i][j] for i in range(k) for j in range(k))
    expected = sum((i - j) ** 2 * rows[i] * cols[j] for i in range(k) for j in range(k))
    if total == 0 or expected == 0:
        return None
    return float(1 - Fraction(total * observed, expected))


def _matrix(pairs: Iterable[tuple[int, int]], k: int) -> list[list[int]]:
    out = [[0] * k for _ in range(k)]
    for a, b in pairs:
        out[a][b] += 1
    return out


def _binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p), 0 < p < 1, by logs so that a large n cannot overflow."""
    ln_p, ln_q = math.log(p), math.log1p(-p)
    return sum(math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                        + i * ln_p + (n - i) * ln_q) for i in range(k + 1))


def miss_bound(k: int, n: int, alpha: float = 0.05) -> float:
    """The exact one-sided (1 - alpha) Clopper-Pearson upper bound of a miss rate (k misses in n).

    The p at which P(X <= k) falls to alpha. For k = 0 it is 1 - alpha^(1/n): 0 in 30 gives 0.0950
    (the owner confirmed the figure, 2026-12-04); one miss in 30 gives about 0.149, over the bar.
    """
    if n < 1 or k < 0 or k > n:
        raise ValueError("need 0 <= k <= n and n >= 1")
    if k == n:
        return 1.0
    if k == 0:
        return 1.0 - alpha ** (1.0 / n)
    lo, hi = 0.0, 1.0
    for _ in range(200):                      # the cdf decreases in p: bisect to double precision
        mid = (lo + hi) / 2
        if _binom_cdf(k, n, mid) > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def planted_verdict(misses: int, plants: int) -> dict[str, Any]:
    """Protocol section 5: bound at most 10% AND at least 30 plants (fewer cannot meet it)."""
    bound = miss_bound(misses, plants)
    enough = plants >= PLANTED_MIN_PLANTS
    bound_ok = bound <= PLANTED_MISS_BOUND_MAX
    return {"misses": misses, "plants": plants, "upper_bound": bound, "enough_plants": enough,
            "bound_ok": bound_ok, "meets": enough and bound_ok}


# ── the clustered bootstrap ─────────────────────────────────────────────────────────────────────
def _derive_seed(seed: int, key: str) -> int:
    digest = hashlib.sha256(f"rating-analysis:{seed}:{key}".encode()).digest()
    return int.from_bytes(digest, "big")


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    """The q-quantile by linear interpolation between order statistics (position q * (n - 1))."""
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def clustered_interval(clusters: Sequence[Any],
                       statistic: Callable[[Sequence[Any]], float | None], *,
                       resamples: int, seed: int, key: str) -> dict[str, Any]:
    """A two-sided 95% percentile interval, resampling whole clusters with replacement.

    ``clusters`` is one summary per repository; ``statistic`` takes the list of drawn summaries
    (with repeats) and returns the figure, or None where it is undefined (such a resample is
    dropped and counted).
    """
    n = len(clusters)
    out: dict[str, Any] = {
        "level": CONFIDENCE, "method": "clustered percentile bootstrap",
        "resamples": resamples if n else 0, "clusters": n,
        "fewer_than_10_clusters": n < MIN_CLUSTERS, "undefined_resamples": 0,
        "lower": None, "upper": None}
    if n == 0:
        return out
    rng = random.Random(_derive_seed(seed, key))
    values: list[float] = []
    for _ in range(resamples):
        value = statistic([clusters[int(rng.random() * n)] for _ in range(n)])
        if value is not None:
            values.append(value)
    out["undefined_resamples"] = resamples - len(values)
    if values:
        values.sort()
        out["lower"] = _quantile(values, LOWER_QUANTILE)
        out["upper"] = _quantile(values, UPPER_QUANTILE)
    return out


def _rho_stat(chosen: Sequence[Sequence[tuple[float, float]]]) -> float | None:
    xs: list[float] = []
    ys: list[float] = []
    for cluster in chosen:
        for score, grade in cluster:
            xs.append(score)
            ys.append(grade)
    return spearman(xs, ys)


def _kappa_stat(k: int) -> Callable[[Sequence[Sequence[int]]], float | None]:
    def stat(chosen: Sequence[Sequence[int]]) -> float | None:
        total = [0] * (k * k)                      # a cluster is its flattened k x k count matrix
        for vector in chosen:
            for i, v in enumerate(vector):
                total[i] += v
        return weighted_kappa([total[r * k:(r + 1) * k] for r in range(k)])
    return stat


# ── reading the inputs ──────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Row:
    """One rating. Statement: 2, 1, 0 or None (CANNOT JUDGE). Session: recomputed mean + items."""

    item_id: str
    kind: str
    rating: float | None
    items: tuple[int, ...] = ()


def session_of(item_id: str) -> str:
    """The session part of a statement id ``<session>:<n>``."""
    return item_id.rpartition(":")[0]


def _item_id_ok(item_id: str, kind: str) -> bool:
    if kind.startswith("statement"):
        session, sep, num = item_id.rpartition(":")
        ok_session = _ID_RE.fullmatch(session) is not None
        return bool(sep) and num.isascii() and num.isdigit() and ok_session
    return _ID_RE.fullmatch(item_id) is not None


def _parse_items(label: str) -> tuple[int, ...] | None:
    parts = label.split(";")
    found: dict[str, int] = {}
    if len(parts) != len(ITEM_KEYS):
        return None
    for part in parts:
        key, sep, value = part.partition("=")
        if not sep or key not in ITEM_KEYS or key in found or re.fullmatch(r"[0-4]", value) is None:
            return None
        found[key] = int(value)
    return tuple(found[k] for k in ITEM_KEYS)


def _parse_row(cells: list[str], role: str, line: int, kinds: frozenset[str],
               need_note: bool) -> Row:
    item_id, kind, batch, rated_on, rating, label, note = cells
    if kind not in kinds:
        raise _fail(role, "kind", line)
    if not _item_id_ok(item_id, kind):
        raise _fail(role, "item_id", line)
    if not batch.strip():
        raise _fail(role, "batch", line)
    if _DATE_RE.fullmatch(rated_on) is None:
        raise _fail(role, "rated_on", line)
    try:
        date.fromisoformat(rated_on)
    except ValueError:
        raise _fail(role, "rated_on", line) from None
    if need_note and not note.strip():
        raise _fail(role, "note", line)
    if kind.startswith("statement"):
        if label == CANNOT_JUDGE:
            if rating != "":
                raise _fail(role, "rating", line)
            return Row(item_id, kind, None)
        if label not in STATEMENT_LABELS:
            raise _fail(role, "label", line)
        if rating != str(STATEMENT_LABELS[label]):
            raise _fail(role, "rating", line)
        return Row(item_id, kind, STATEMENT_LABELS[label])
    items = _parse_items(label)
    if items is None:
        raise _fail(role, "label", line)
    if _DECIMAL_RE.fullmatch(rating) is None or not 0 <= Fraction(rating) <= 4:
        raise _fail(role, "rating", line)
    if abs(Fraction(rating) - Fraction(sum(items), len(items))) > MEAN_TOLERANCE:
        raise _fail(role, "mean", line)
    return Row(item_id, kind, sum(items) / len(items), items)


def _read_file(path: str, role: str, kinds: frozenset[str], need_note: bool) -> list[Row]:
    rows: list[Row] = []
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            if next(reader, None) != list(COLUMNS):
                raise _fail(role, "header")
            for cells in reader:
                if not cells:                      # a blank line carries no row
                    continue
                if len(cells) != len(COLUMNS):
                    raise _fail(role, "cells", reader.line_num)
                rows.append(_parse_row(cells, role, reader.line_num, kinds, need_note))
    except OSError:
        raise _fail(role, "unreadable") from None
    except (csv.Error, UnicodeDecodeError):
        raise _fail(role, "csv") from None
    return rows


def load_ratings(paths: Sequence[str], role: str = "ratings", *, kinds: Collection[str] = ALL_KINDS,
                 need_note: bool = False) -> list[Row]:
    """Read and validate rating files (see the module docstring); a refusal is a fixed message."""
    rows: list[Row] = []
    for path in paths:
        rows.extend(_read_file(path, role, frozenset(kinds), need_note))
    return rows


@dataclass(frozen=True)
class ScorerSession:
    score: float | None
    repo: str
    side: str
    components: dict[str, float | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Scores:
    version: str
    sessions: dict[str, ScorerSession]
    statements: dict[str, int]                     # item id -> 2, 1 or 0


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _no_constant(_name: str) -> float:
    raise ValueError("NaN and Infinity are not JSON")


def load_scores(path: str) -> Scores:
    """Read and validate the scorer's JSON (see the module docstring); refusals are fixed."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh, parse_constant=_no_constant)
    except OSError:
        raise _fail("scores", "unreadable") from None
    except (ValueError, RecursionError):
        raise _fail("scores", "json") from None
    if not isinstance(data, dict):
        raise _fail("scores", "json")
    version = data.get("scorer_version")
    if not isinstance(version, str) or _VERSION_RE.fullmatch(version) is None:
        raise _fail("scores", "scorer_version")
    raw_sessions = data.get("sessions")
    if not isinstance(raw_sessions, dict):
        raise _fail("scores", "sessions")
    sessions: dict[str, ScorerSession] = {}
    for sid, entry in raw_sessions.items():
        if _ID_RE.fullmatch(sid) is None or not isinstance(entry, dict):
            raise _fail("scores", "session_entry")
        score, repo, side = entry.get("score"), entry.get("repo"), entry.get("side")
        if (score is not None and not _number(score)) or side not in SIDES:
            raise _fail("scores", "session_entry")
        if not isinstance(repo, str) or not repo or len(repo) > 300 or not repo.isprintable():
            raise _fail("scores", "session_entry")
        comps = entry.get("components", {})
        if (not isinstance(comps, dict) or any(_NAME_RE.fullmatch(c) is None for c in comps)
                or any(v is not None and not _number(v) for v in comps.values())):
            raise _fail("scores", "components")
        values = {c: (None if v is None else float(v)) for c, v in comps.items()}
        sessions[sid] = ScorerSession(None if score is None else float(score), repo, side, values)
    raw_statements = data.get("statements")
    if not isinstance(raw_statements, dict):
        raise _fail("scores", "statements")
    statements: dict[str, int] = {}
    for item_id, entry in raw_statements.items():
        cls = entry.get("class") if isinstance(entry, dict) else None
        if cls not in SCORER_CLASSES or not _item_id_ok(item_id, "statement"):
            raise _fail("scores", "statement_entry")
        statements[item_id] = SCORER_CLASSES[cls]
    return Scores(version, sessions, statements)


@dataclass(frozen=True)
class Ratings:
    statements: dict[str, Row]
    sessions: dict[str, Row]
    rerate_statements: dict[str, Row]
    rerate_sessions: dict[str, Row]


def build_ratings(rows: Iterable[Row]) -> Ratings:
    """Index rows by kind and id; the same item twice (also across files) is refused."""
    by_kind: dict[str, dict[str, Row]] = {k: {} for k in ALL_KINDS}
    for row in rows:
        if row.item_id in by_kind[row.kind]:
            raise _fail("ratings", "duplicate")
        by_kind[row.kind][row.item_id] = row
    return Ratings(by_kind["statement"], by_kind["session"], by_kind["statement_rerate"],
                   by_kind["session_rerate"])


def apply_addenda(base: Ratings, addenda: Sequence[Row]) -> Ratings:
    """Replace the rating of each addendum's item; original rows are never edited (protocol 1.4)."""
    statements, sessions = dict(base.statements), dict(base.sessions)
    seen: set[tuple[str, str]] = set()
    for row in addenda:
        target = statements if row.kind == "statement" else sessions
        if row.item_id not in target:
            raise _fail("addenda", "no_original")
        if (row.kind, row.item_id) in seen:
            raise _fail("addenda", "duplicate")
        seen.add((row.kind, row.item_id))
        target[row.item_id] = row
    return Ratings(statements, sessions, base.rerate_statements, base.rerate_sessions)


# ── the gates (pure, so that their edges can be tested) ─────────────────────────────────────────
def rho_gate(n_sessions: int, n_null: int, lower: float | None) -> dict[str, bool]:
    """Lower bound >= 0.5 on >= 40 held-out sessions, and a null share of at most 30%."""
    enough = n_sessions >= RHO_MIN_SESSIONS
    null_ok = n_sessions > 0 and Fraction(n_null, n_sessions) <= NULL_SHARE_MAX
    bound_ok = lower is not None and lower >= RHO_LOWER_BOUND_MIN
    return {"enough_sessions": enough, "null_share_ok": null_ok, "lower_bound_ok": bound_ok,
            "met": enough and null_ok and bound_ok}


def kappa_gate(n_verdict: int, kappa: float | None, n_cannot_judge: int,
               n_rated: int) -> dict[str, bool]:
    """Kappa >= 0.6 on >= 150 statements with a verdict; CANNOT JUDGE at most 15% of the rated."""
    enough = n_verdict >= KAPPA_MIN_STATEMENTS
    cj_ok = n_rated > 0 and Fraction(n_cannot_judge, n_rated) <= CANNOT_JUDGE_SHARE_MAX
    kappa_ok = kappa is not None and kappa >= KAPPA_MIN
    return {"enough_statements": enough, "cannot_judge_share_ok": cj_ok, "kappa_ok": kappa_ok,
            "met": enough and cj_ok and kappa_ok}


def rho_stops(rho: float | None) -> bool:
    """The stop check's first condition: the point estimate below 0.30 (undefined stops too)."""
    return rho is None or rho < STOP_RHO_MIN


# ── the figures ─────────────────────────────────────────────────────────────────────────────────
def _share(num: int, den: int) -> float | None:
    return num / den if den else None


def _session_pairs(graded: dict[str, Row], scores: Scores, side: str) -> tuple[
        int, dict[str, list[tuple[float, float]]], dict[str, int], int]:
    """Pair each graded session of one side with its score; count the rest, by fixed reason."""
    excluded = {"null_score": 0, "no_scorer_row": 0, "other_side": 0}
    by_repo: dict[str, list[tuple[float, float]]] = {}
    tested = 0
    for sid in sorted(graded):
        sess = scores.sessions.get(sid)
        if sess is None:
            excluded["no_scorer_row"] += 1
        elif sess.side != side:
            excluded["other_side"] += 1
        else:
            tested += 1
            if sess.score is None:
                excluded["null_score"] += 1
            else:
                grade = float(graded[sid].rating or 0.0)
                by_repo.setdefault(sess.repo, []).append((sess.score, grade))
    unrated = sum(1 for sid, s in scores.sessions.items() if s.side == side and sid not in graded)
    return tested, by_repo, excluded, unrated


def _rho_core(by_repo: dict[str, list[tuple[float, float]]], seed: int, resamples: int) -> tuple[
        float | None, dict[str, Any], int]:
    clusters = [by_repo[r] for r in sorted(by_repo)]
    pairs = [p for c in clusters for p in c]
    rho = spearman([p[0] for p in pairs], [p[1] for p in pairs])
    interval = clustered_interval(clusters, _rho_stat, resamples=resamples, seed=seed, key="rho")
    return rho, interval, len(pairs)


def session_figure(graded: dict[str, Row], scores: Scores, seed: int,
                   resamples: int) -> dict[str, Any]:
    """Spearman rho on the held-out sessions, with its interval, exclusions and gate."""
    tested, by_repo, excluded, unrated = _session_pairs(graded, scores, "held_out")
    rho, interval, n = _rho_core(by_repo, seed, resamples)
    return {"n_sessions": tested, "n": n, "rho": rho, "interval": interval, "excluded": excluded,
            "null_share": _share(excluded["null_score"], tested), "unrated_in_scorer": unrated,
            "gate": rho_gate(tested, excluded["null_score"], interval["lower"])}


def _kappa_core(by_cluster: dict[str, list[tuple[int, int]]], k: int, seed: int, resamples: int,
                key: str) -> dict[str, Any]:
    names = sorted(by_cluster)
    pairs = [p for c in names for p in by_cluster[c]]
    matrix = _matrix(pairs, k)
    vectors = [tuple(v for row in _matrix(by_cluster[c], k) for v in row) for c in names]
    interval = clustered_interval(vectors, _kappa_stat(k), resamples=resamples, seed=seed, key=key)
    return {"n": len(pairs), "kappa": weighted_kappa(matrix), "interval": interval,
            "raw_agreement": _share(sum(matrix[i][i] for i in range(k)), len(pairs)),
            "matrix": matrix}


def statement_figure(statements: dict[str, Row], scores: Scores, seed: int,
                     resamples: int) -> dict[str, Any]:
    """Weighted kappa on the held-out statements, with the secondary results of section 3."""
    excluded = {"cannot_judge": 0, "no_scorer_class": 0, "session_unknown": 0, "other_side": 0}
    by_repo: dict[str, list[tuple[int, int]]] = {}
    rated = 0
    for item_id in sorted(statements):
        sess = scores.sessions.get(session_of(item_id))
        if sess is None:
            excluded["session_unknown"] += 1
            continue
        if sess.side != "held_out":
            excluded["other_side"] += 1
            continue
        rated += 1
        rating = statements[item_id].rating
        if rating is None:
            excluded["cannot_judge"] += 1
        elif item_id not in scores.statements:
            excluded["no_scorer_class"] += 1
        else:
            by_repo.setdefault(sess.repo, []).append((int(rating), scores.statements[item_id]))
    core = _kappa_core(by_repo, len(CLASS_NAMES), seed, resamples, "kappa")
    matrix, n = core.pop("matrix"), core["n"]
    rater = [sum(row) for row in matrix]
    scorer = [sum(matrix[i][j] for i in range(3)) for j in range(3)]
    core.update({
        "n_rated_held_out": rated, "excluded": excluded,
        "cannot_judge_share": _share(excluded["cannot_judge"], rated),
        "confusion": {"rows": "rater", "columns": "scorer", "order": list(CLASS_NAMES),
                      "counts": matrix},
        "per_class_agreement": {
            CLASS_NAMES[i]: {"rater_n": rater[i], "agree": matrix[i][i],
                             "share": _share(matrix[i][i], rater[i])} for i in range(3)},
        "class_shares": {"rater": {CLASS_NAMES[i]: _share(rater[i], n) for i in range(3)},
                         "scorer": {CLASS_NAMES[i]: _share(scorer[i], n) for i in range(3)}},
        "gate": kappa_gate(n, core["kappa"], excluded["cannot_judge"], rated)})
    return core


def _cluster_of(item_id: str, scores: Scores) -> str:
    """A re-rated item's cluster: its repository, or (not in the scorer's file) its own session."""
    session = item_id if ":" not in item_id else session_of(item_id)
    sess = scores.sessions.get(session)
    return f"repo:{sess.repo}" if sess else f"session:{session}"


def intra_rater_figure(ratings: Ratings, scores: Scores, seed: int,
                       resamples: int) -> dict[str, Any]:
    """Kappa between each rating and its re-rating; below 0.7 the ratings cannot test the scorer."""
    st_ex = {"cannot_judge": 0, "no_original": 0}
    st_pairs: dict[str, list[tuple[int, int]]] = {}
    for item_id in sorted(ratings.rerate_statements):
        first, again = ratings.statements.get(item_id), ratings.rerate_statements[item_id]
        if first is None:
            st_ex["no_original"] += 1
        elif first.rating is None or again.rating is None:
            st_ex["cannot_judge"] += 1
        else:
            cluster = _cluster_of(item_id, scores)
            st_pairs.setdefault(cluster, []).append((int(first.rating), int(again.rating)))
    se_ex = {"no_original": 0}
    se_pairs: dict[str, list[tuple[int, int]]] = {}
    n_sessions = 0
    for sid in sorted(ratings.rerate_sessions):
        first, again = ratings.sessions.get(sid), ratings.rerate_sessions[sid]
        if first is None:
            se_ex["no_original"] += 1
            continue
        n_sessions += 1
        both = zip(first.items, again.items, strict=True)
        se_pairs.setdefault(_cluster_of(sid, scores), []).extend(both)
    statements = _kappa_core(st_pairs, len(CLASS_NAMES), seed, resamples, "intra_statements")
    sessions = _kappa_core(se_pairs, ITEM_SCALE, seed, resamples, "intra_sessions")
    statements.pop("matrix")
    sessions.pop("matrix")
    statements["excluded"] = st_ex
    sessions.update({"n_item_pairs": sessions["n"], "n": n_sessions, "excluded": se_ex})
    defined = [f["kappa"] for f in (statements, sessions) if f["kappa"] is not None]
    reliable: bool | None = None
    if any(k < INTRA_RATER_KAPPA_MIN for k in defined):
        reliable = False
    elif defined and all(f["kappa"] is not None for f in (statements, sessions) if f["n"] > 0):
        reliable = True
    for fig in (statements, sessions):
        kappa = fig["kappa"]
        fig["below_threshold"] = None if kappa is None else kappa < INTRA_RATER_KAPPA_MIN
    return {"statements": statements, "sessions": sessions, "reliable": reliable,
            "threshold": INTRA_RATER_KAPPA_MIN}


def run_figures(ratings: Ratings, scores: Scores, seed: int, resamples: int) -> dict[str, Any]:
    """Every figure of one run (the original ratings, or with the addenda applied)."""
    session = session_figure(ratings.sessions, scores, seed, resamples)
    statement = statement_figure(ratings.statements, scores, seed, resamples)
    intra = intra_rater_figure(ratings, scores, seed, resamples)
    blocked = intra["reliable"] is False
    return {"session_test": session, "statement_test": statement, "intra_rater": intra,
            "claimed": {"rho": session["gate"]["met"] and not blocked,
                        "kappa": statement["gate"]["met"] and not blocked}}


def analyse(rating_rows: Sequence[Row], scores: Scores, *, seed: int,
            resamples: int = BOOTSTRAP_RESAMPLES,
            addenda_rows: Sequence[Row] = (), rerate_rows: Sequence[Row] = ()) -> dict[str, Any]:
    """Run twice, on the original ratings and with the addenda applied, and report both (1.4)."""
    base = build_ratings([*rating_rows, *rerate_rows])
    original = run_figures(base, scores, seed, resamples)
    amended = original
    if addenda_rows:
        amended = run_figures(apply_addenda(base, addenda_rows), scores, seed, resamples)
    verdicts = {"rho": lambda r: (r["session_test"]["gate"]["met"], r["claimed"]["rho"]),
                "kappa": lambda r: (r["statement_test"]["gate"]["met"], r["claimed"]["kappa"]),
                "intra_rater": lambda r: (r["intra_rater"]["reliable"],)}
    return {
        "analysis_version": ANALYSIS_VERSION, "scorer_version": scores.version, "seed": seed,
        "resamples": resamples, "resamples_is_protocol_value": resamples == BOOTSTRAP_RESAMPLES,
        "inputs": {"ratings_rows": len(rating_rows), "addenda_rows": len(addenda_rows),
                   "rerate_rows": len(rerate_rows), "scorer_sessions": len(scores.sessions),
                   "scorer_statements": len(scores.statements)},
        "thresholds": {
            "rho_lower_bound_min": RHO_LOWER_BOUND_MIN, "rho_min_sessions": RHO_MIN_SESSIONS,
            "null_share_max": float(NULL_SHARE_MAX), "kappa_min": KAPPA_MIN,
            "kappa_min_statements": KAPPA_MIN_STATEMENTS,
            "cannot_judge_share_max": float(CANNOT_JUDGE_SHARE_MAX),
            "intra_rater_kappa_min": INTRA_RATER_KAPPA_MIN},
        "read_on": "original", "original": original, "with_addenda": amended,
        "threshold_disagreements": sorted(
            n for n, f in verdicts.items() if f(original) != f(amended))}


# ── the stop check ──────────────────────────────────────────────────────────────────────────────
def _slope(grades: Sequence[float], values: Sequence[float]) -> float | None:
    """The least-squares slope of the value on the grade: how far a component falls per point."""
    if len(grades) < 2 or len(set(grades)) < 2:
        return None
    mg, mv = math.fsum(grades) / len(grades), math.fsum(values) / len(values)
    den = math.fsum((g - mg) ** 2 for g in grades)
    return math.fsum((g - mg) * (v - mv) for g, v in zip(grades, values, strict=True)) / den


def _component_check(graded: dict[str, Row], scores: Scores,
                     expected: str | None) -> dict[str, Any]:
    calibration = [sid for sid in sorted(graded)
                   if sid in scores.sessions and scores.sessions[sid].side == "calibration"]
    names = sorted({n for s in scores.sessions.values() if s.side == "calibration"
                    for n in s.components})
    out: dict[str, Any] = {"expected": expected, "evaluated": False, "triggered": False,
                           "reason": None, "top": [], "slopes": {}}
    if not names:
        out["reason"] = "no_components_given"
        return out
    if expected is None:
        raise InputError(f"stop-check: {_REASONS['expected_missing']}")
    if expected not in names:
        raise InputError(f"stop-check: {_REASONS['expected_unknown']}")
    slopes: dict[str, float] = {}
    for name in names:
        pairs = [(float(graded[sid].rating or 0.0), v) for sid in calibration
                 if (v := scores.sessions[sid].components.get(name)) is not None]
        grades, values = [p[0] for p in pairs], [p[1] for p in pairs]
        slope = _slope(grades, values)
        out["slopes"][name] = {"n": len(pairs), "slope": slope,
                               "spearman": spearman(values, grades)}
        if slope is not None:
            slopes[name] = slope
    if not slopes:
        out["reason"] = "no_defined_slopes"
        return out
    out["evaluated"] = True
    best = max(slopes.values())
    out["top"] = sorted(n for n, s in slopes.items() if s >= best - SLOPE_EPS)
    if best <= SLOPE_EPS:
        out["triggered"], out["reason"] = True, "no_component_falls"
    elif expected not in slopes:
        out["triggered"], out["reason"] = True, "expected_not_measured"
    elif expected not in out["top"]:
        out["triggered"], out["reason"] = True, "other_component_falls_most"
    return out


def stop_check(rating_rows: Sequence[Row], scores: Scores, *, expected_component: str | None,
               seed: int,
               resamples: int = BOOTSTRAP_RESAMPLES) -> dict[str, Any]:
    """The owner's stop rule on the calibration sessions only: rho below 0.30, or the wrong
    component falls most."""
    ratings = build_ratings(rating_rows)
    tested, by_repo, excluded, unrated = _session_pairs(ratings.sessions, scores, "calibration")
    rho, interval, n = _rho_core(by_repo, seed, resamples)
    components = _component_check(ratings.sessions, scores, expected_component)
    reasons = []
    if rho is None:
        reasons.append("rho_undefined")
    elif rho_stops(rho):
        reasons.append("rho_below_0.30")
    if components["triggered"]:
        reasons.append(components["reason"])
    return {
        "analysis_version": ANALYSIS_VERSION, "scorer_version": scores.version, "seed": seed,
        "resamples": resamples, "resamples_is_protocol_value": resamples == BOOTSTRAP_RESAMPLES,
        "sessions": {"n_sessions": tested, "n": n, "expected_n": STOP_EXPECTED_SESSIONS,
                     "excluded": excluded, "null_share": _share(excluded["null_score"], tested),
                     "unrated_in_scorer": unrated},
        "rho": {"value": rho, "interval": interval, "threshold": STOP_RHO_MIN,
                "stops": rho_stops(rho)},
        "components": components, "second_condition_evaluated": components["evaluated"],
        "stop": bool(reasons), "stop_reasons": reasons,
        "reading": "20 sessions can stop a bad scorer and cannot show a good one"}


# ── the command line ────────────────────────────────────────────────────────────────────────────
def _clean(value: Any) -> Any:
    """Round floats for a stable output (the gates were decided on the unrounded numbers)."""
    if isinstance(value, float):
        return round(value, ROUND_DIGITS) + 0.0
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality.rating.analysis",
                                 description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    helps = {"analyse": "the protocol's figures, on the original ratings and with the addenda",
             "stop-check": "the owner's stop rule on the 20 calibration sessions"}
    for name, text in helps.items():
        sp = sub.add_parser(name, help=text)
        sp.add_argument("--ratings", action="append", required=True,
                        help="a ratings CSV (repeatable)")
        sp.add_argument("--scores", required=True, help="the scorer's JSON")
        sp.add_argument("--seed", type=int, required=True, help="seed of the bootstrap")
        sp.add_argument("--resamples", type=_positive, default=BOOTSTRAP_RESAMPLES,
                        help=f"bootstrap resamples (default {BOOTSTRAP_RESAMPLES}, the protocol's;"
                             " fewer is for tests)")
        if name == "analyse":
            sp.add_argument("--addenda", action="append", default=[],
                            help="an addenda CSV (repeatable)")
            sp.add_argument("--rerate", action="append", default=[],
                            help="a re-rating CSV (repeatable)")
        else:
            sp.add_argument("--expected-component",
                            help="the component the design expects to fall most")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        scores = load_scores(args.scores)
        rows = load_ratings(args.ratings)
        if args.cmd == "analyse":
            addenda = load_ratings(args.addenda, "addenda", kinds=ORIGINAL_KINDS, need_note=True)
            rerate = load_ratings(args.rerate, "rerate", kinds=RERATE_KINDS)
            result = analyse(rows, scores, seed=args.seed, resamples=args.resamples,
                             addenda_rows=addenda, rerate_rows=rerate)
        else:
            expected = args.expected_component
            if expected is not None and _NAME_RE.fullmatch(expected) is None:
                raise InputError(f"stop-check: {_REASONS['expected_unknown']}")
            result = stop_check(rows, scores, expected_component=expected, seed=args.seed,
                                resamples=args.resamples)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(_clean(result), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

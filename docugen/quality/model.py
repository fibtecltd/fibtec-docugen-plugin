"""The shape of a documentation-quality score (DQ), and how components become one number.

A component is one check. It is ``measured`` (with ``k`` of ``n`` and a ``value``), ``not_applicable`` (the
input has nothing for the check to look at) or ``not_measured`` (the check could not be made: too few cases,
over a limit, out of time). The last two have NO value: not 0 and not 1, and they never enter the mean. A
missing measurement must not look like a good or a bad one.

Precision-type ratios (the share of things claimed that are true) use the Wilson lower bound, so a small
sample cannot read as perfect: 3 of 3 is 0.65, 371 of 371 is 0.996. Coverage-type ratios (the share of a
required set that is present) are exact.

Everything here is provisional: ``VERSION`` names the check set, the weights and the caps together, and any
change to one of them is a new version. Standard library only; no clock, no randomness.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

VERSION = "DQ-0.3.1"

Z_90_ONE_SIDED = 1.2816
MIN_PRECISION_N = 10          # below this a precision-type ratio is not_measured, never a number
MIN_EVIDENCE = 0.7            # below this share of measured applicable weight there is no score

MEASURED = "measured"
NOT_APPLICABLE = "not_applicable"
NOT_MEASURED = "not_measured"
STATUSES = (MEASURED, NOT_APPLICABLE, NOT_MEASURED)

# [PROVISIONAL] The weights are the research report's guess (A 45 = A1 20 + A2 15 + A3 10, B1 20, A4 10, B2 5, B3 5, C1 5, C2 10 for
# the checks built so far; A1 is split 5 for existence and 15 for support). They are DATA: one table, replaceable as a whole
# by a JSON file (``load_weights``). Ids not built yet (E) are not in the table: a component without a weight is an error,
# and a weight without a component counts as not_measured. The order is the order of the output.
DEFAULT_WEIGHTS: dict[str, float] = {
    "A1a": 5.0,    # citations exist and their line range is in the file and not blank
    "A1b": 15.0,   # the statement's own identifiers, numbers and quotes are in the cited lines
    "A2": 15.0,    # identifiers named in the documents exist in the source
    "A3": 10.0,    # identifier-shaped labels of the diagrams' nodes exist in the source (edges are not checked)
    "A4": 10.0,    # the routes and command lines the documents state exist in the source's surface
    "B1": 20.0,    # the surface items (routes, commands, config keys, public classes) a statement names AND cites the definition of
    "B2": 5.0,     # top-level source directories, weighted by lines of code, that the documents name
    "B3": 5.0,     # the diagram types the source's shape calls for are present
    "C1": 5.0,     # relative links and anchors resolve
    "C2": 10.0,    # statements that carry a citation that passed A1a
}


@dataclass(frozen=True)
class Cap:
    """If component ``component`` has a value below ``below``, the score is at most ``ceiling``."""

    name: str
    component: str
    below: float
    ceiling: float


# Caps are minimums, not products: the score is min(score, every cap that holds). "A1" is A1b, the support check.
CAPS: tuple[Cap, ...] = (
    Cap("A1<0.5", "A1b", 0.5, 0.5),
    Cap("A2<0.7", "A2", 0.7, 0.6),
)

_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,15}$")
_DETAIL_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_DETAIL_STR = re.compile(r"^[a-z0-9_.:-]{0,40}$")


def wilson_lower(k: int, n: int, z: float = Z_90_ONE_SIDED) -> float:
    """Lower end of the Wilson score interval for ``k`` successes in ``n`` trials (default 90%, one-sided).

    Raises ValueError for n < 1 or k outside 0..n: the caller must decide what "no cases" means, because
    answering 0.0 here would turn "not measured" into "bad".
    """
    if n < 1 or k < 0 or k > n:
        raise ValueError("wilson_lower needs n >= 1 and 0 <= k <= n")
    if k == 0:
        return 0.0          # exactly, not 1e-17 of rounding noise
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = p + z2 / (2.0 * n)
    margin = z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))
    return min(1.0, max(0.0, (centre - margin) / denom))


@dataclass(frozen=True)
class Component:
    """One check's outcome. ``detail`` holds only counts, flags and short fixed words (never text from a document)."""

    id: str
    status: str
    k: int = 0
    n: int = 0
    value: float | None = None
    detail: Mapping[str, int | float | bool | str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _ID.match(self.id):
            raise ValueError("bad component id")
        if self.status not in STATUSES:
            raise ValueError("bad component status")
        if self.k < 0 or self.n < 0 or self.k > self.n:
            raise ValueError("k and n must satisfy 0 <= k <= n")
        if self.status == MEASURED:
            if self.n < 1 or self.value is None or not (0.0 <= self.value <= 1.0) or math.isnan(self.value):
                raise ValueError("a measured component needs n >= 1 and a value in [0, 1]")
        elif self.value is not None:
            raise ValueError("a component that is not measured has no value")
        for key, val in self.detail.items():
            if not _DETAIL_KEY.match(key):
                raise ValueError("bad detail key")
            if isinstance(val, bool) or isinstance(val, int):
                continue
            if isinstance(val, float):
                if not math.isfinite(val):
                    raise ValueError("detail floats must be finite")
                continue
            if isinstance(val, str) and _DETAIL_STR.match(val):
                continue
            raise ValueError("detail values are counts, flags or short fixed words")

    # constructors -------------------------------------------------------------------------------------------
    @classmethod
    def precision(cls, id: str, k: int, n: int, detail: Mapping[str, int | float | bool | str] | None = None,
                  *, min_n: int = MIN_PRECISION_N) -> Component:
        """A share of claims that hold: Wilson lower bound; not_measured below ``min_n`` cases."""
        d = dict(detail or {})
        if n < min_n:
            return cls(id, NOT_MEASURED, k, n, None, {**d, "reason_too_few": True})
        return cls(id, MEASURED, k, n, wilson_lower(k, n), d)

    @classmethod
    def coverage(cls, id: str, k: int, n: int, detail: Mapping[str, int | float | bool | str] | None = None) -> Component:
        """A share of a required set that is present: exact ratio; not_applicable when the set is empty."""
        d = dict(detail or {})
        if n < 1:
            return cls(id, NOT_APPLICABLE, 0, 0, None, d)
        return cls(id, MEASURED, k, n, k / n, d)

    @classmethod
    def not_measured(cls, id: str, reason: str, detail: Mapping[str, int | float | bool | str] | None = None) -> Component:
        return cls(id, NOT_MEASURED, 0, 0, None, {**dict(detail or {}), reason: True})

    @classmethod
    def not_applicable(cls, id: str, detail: Mapping[str, int | float | bool | str] | None = None) -> Component:
        return cls(id, NOT_APPLICABLE, 0, 0, None, dict(detail or {}))

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "status": self.status,
            "k": self.k,
            "n": self.n,
            "value": None if self.value is None else round(self.value, 4),
            "detail": {key: (round(v, 4) if isinstance(v, float) else v) for key, v in sorted(self.detail.items())},
        }


@dataclass(frozen=True)
class Result:
    version: str
    components: tuple[Component, ...]
    score: float | None           # after the caps; None when evidence < MIN_EVIDENCE
    evidence: float               # measured share of the applicable weight, 0..1
    caps_applied: tuple[str, ...]  # caps that held AND lowered the score
    score_uncapped: float | None = None
    weights: Mapping[str, float] = field(default_factory=dict)
    weights_custom: bool = False

    def component(self, id: str) -> Component:
        for c in self.components:
            if c.id == id:
                return c
        raise KeyError(id)

    def to_dict(self) -> dict[str, object]:
        comps = []
        for c in self.components:
            d = c.to_dict()
            d["weight"] = self.weights.get(c.id)
            comps.append(d)
        return {
            "version": self.version,
            "score": None if self.score is None else round(self.score, 4),
            "score_uncapped": None if self.score_uncapped is None else round(self.score_uncapped, 4),
            "evidence": round(self.evidence, 4),
            "caps_applied": list(self.caps_applied),
            "weights_custom": self.weights_custom,
            "components": comps,
        }


def aggregate(components: Sequence[Component], weights: Mapping[str, float] | None = None,
              *, caps: Sequence[Cap] = CAPS, weights_custom: bool = False) -> Result:
    """Weighted mean of the applicable, measured components; evidence; caps.

    Applicable weight is every weight in the table except those of ``not_applicable`` components. A weight
    whose component is missing from ``components`` counts as not_measured (it lowers evidence; it is never
    silently dropped). Evidence is the measured share of that weight. Below ``MIN_EVIDENCE`` the score is None.
    """
    table = dict(DEFAULT_WEIGHTS if weights is None else weights)
    by_id: dict[str, Component] = {}
    for comp in components:
        if comp.id in by_id:
            raise ValueError("duplicate component id")
        if comp.id not in table:
            raise ValueError("component without a weight")
        by_id[comp.id] = comp
    measured_w = 0.0
    applicable_w = 0.0
    weighted = 0.0
    for cid, w in table.items():
        got = by_id.get(cid)
        if got is not None and got.status == NOT_APPLICABLE:
            continue
        applicable_w += w
        if got is not None and got.status == MEASURED and got.value is not None:
            measured_w += w
            weighted += w * got.value
    evidence = measured_w / applicable_w if applicable_w > 0 else 0.0
    ordered = tuple(by_id[cid] for cid in table if cid in by_id)
    if applicable_w <= 0 or measured_w <= 0 or evidence < MIN_EVIDENCE - 1e-9:
        return Result(VERSION, ordered, None, evidence, (), None, dict(table), weights_custom)
    raw = weighted / measured_w
    final = raw
    applied: list[str] = []
    for cap in caps:
        capped = by_id.get(cap.component)
        if capped is not None and capped.status == MEASURED and capped.value is not None and capped.value < cap.below:
            if cap.ceiling < final:
                final = cap.ceiling
                applied.append(cap.name)
    return Result(VERSION, ordered, final, evidence, tuple(applied), raw, dict(table), weights_custom)


def load_weights(path: str) -> dict[str, float]:
    """Read a weights table from a JSON object ``{"A1a": 5, ...}``.

    The file REPLACES the table: it must name exactly the ids of this version, each a finite number >= 0, and
    at least one above 0. Anything else raises ValueError (a typo must not silently become a default).
    """
    with open(path, "rb") as fh:
        data = fh.read(65537)
    if len(data) > 65536:
        raise ValueError("weights file is larger than 64 KiB")
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("weights file is not valid JSON") from exc
    if not isinstance(obj, dict):
        raise ValueError("weights file must be a JSON object")
    if set(obj) != set(DEFAULT_WEIGHTS):
        raise ValueError("weights file must name exactly: " + ", ".join(DEFAULT_WEIGHTS))
    out: dict[str, float] = {}
    for key, val in obj.items():
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
            raise ValueError("weights must be finite numbers >= 0")
        out[key] = float(val)
    if not any(v > 0 for v in out.values()):
        raise ValueError("at least one weight must be above 0")
    return {key: out[key] for key in DEFAULT_WEIGHTS}

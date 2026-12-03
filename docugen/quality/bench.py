"""The planted-error benchmark: how often does the scorer miss a known error, per class of error?

    python3 -I -m docugen.quality.bench planted --docs DIR --source DIR [--per-class 30] [--seed N] [--json]

For each class of ``docugen.quality.planted`` it chooses up to ``--per-class`` places (seeded: the same seed and trees
give the same plants), makes one error per temporary copy, scores the copy, and counts the plants whose expected
component did not fall. The rule is the rating protocol's section 5 (owner, 2026-12-03): per class, at least 30
plants and an exact one-sided 95% upper bound on the miss rate of at most 10%, that is 0 misses in 30. A class that fails
is reported as a limit of the scorer; it is never dropped. A class with fewer than 30 places says so and never meets.

The output is counts, class names, variant names and component ids. It never carries a word of a document or of the
source, so it is safe to keep. Exit status: 0 whenever the benchmark ran, 2 on a usage or I/O error.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

from .fs import ScoreInputError
from .model import MEASURED
from .planted import (CLASSES, PLANTED_VERSION, Choice, Corpus, PlantClass, PlantError, Verdict, choose, population,
                      run_plant)
from .score import score

MIN_PLANTED = 30            # the owner's floor: plants per class (protocol section 0, 5)
MAX_MISS_BOUND = 0.10       # the owner's ceiling on the upper bound of the miss rate
CONFIDENCE = 0.95


# ── the exact bound ──────────────────────────────────────────────────────────────────────────────────────────
def binom_cdf(x: int, n: int, p: float) -> float:
    """P(X <= x) for X ~ Binomial(n, p), summed term by term with math.comb."""
    if x < 0:
        return 0.0
    if x >= n or p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    total = 0.0
    for i in range(x + 1):
        try:
            term = math.comb(n, i) * p ** i * (1.0 - p) ** (n - i)
        except OverflowError:                # a huge n: the same term in log space
            log_comb = math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
            term = math.exp(log_comb + i * math.log(p) + (n - i) * math.log1p(-p))
        total += term
    return min(1.0, total)


def binom_upper(misses: int, n: int, conf: float = CONFIDENCE) -> float:
    """Clopper-Pearson one-sided upper bound on a proportion: the p at which P(X <= misses) falls to ``1 - conf``.

    Found by bisection (the CDF decreases as p grows). 0 misses in 30 gives 0.0950, 1 in 30 gives 0.1486, 2 in 30 0.1953.
    Raises ValueError for n < 1, misses outside 0..n or conf outside (0, 1): "no plants" is not a rate.
    """
    if n < 1 or misses < 0 or misses > n or not 0.0 < conf < 1.0:
        raise ValueError("binom_upper needs n >= 1, 0 <= misses <= n and 0 < conf < 1")
    if misses == n:
        return 1.0
    alpha = 1.0 - conf
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2.0
        if binom_cdf(misses, n, mid) > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def max_misses_allowed(n: int, conf: float = CONFIDENCE, limit: float = MAX_MISS_BOUND) -> int | None:
    """The largest number of misses in ``n`` plants whose upper bound is still at most ``limit``; None if even 0 fails.

    The bound grows with the misses, so the first k that fails ends the search. 30 plants allow 0, 60 allow 1, 100 allow 4.
    """
    if n < 1:
        raise ValueError("max_misses_allowed needs n >= 1")
    best: int | None = None
    for k in range(n + 1):
        if binom_upper(k, n, conf) > limit:
            break
        best = k
    return best


# ── one class, one run ───────────────────────────────────────────────────────────────────────────────────────
@dataclass
class ClassRow:
    cls: PlantClass
    candidates: int = 0
    sites: int = 0
    excluded: dict[str, int] = field(default_factory=dict)                 # reason word -> candidates it excluded
    planted: int = 0
    rejected: int = 0
    detected: int = 0
    overall_fell: int = 0
    moved: dict[str, int] = field(default_factory=dict)                    # component id -> plants after which it fell
    turned_not_measured: dict[str, int] = field(default_factory=dict)      # component id -> plants that unmeasured it
    variants: dict[str, dict[str, int]] = field(default_factory=dict)      # variant -> sites, planted, detected
    expected_baseline: dict[str, str] = field(default_factory=dict)        # expected component id -> status before

    @property
    def missed(self) -> int:
        return self.planted - self.detected

    @property
    def upper_bound(self) -> float | None:
        return binom_upper(self.missed, self.planted) if self.planted else None

    @property
    def meets(self) -> bool:
        b = self.upper_bound
        return self.planted >= MIN_PLANTED and b is not None and b <= MAX_MISS_BOUND

    def to_dict(self) -> dict[str, object]:
        b = self.upper_bound
        return {
            "number": self.cls.number, "class": self.cls.key, "expected": list(self.cls.expected), "limit": self.cls.limit,
            "variant_expected": {name: list(comps) for name, comps in self.cls.by_variant},
            "candidates": self.candidates, "sites": self.sites, "excluded": dict(sorted(self.excluded.items())),
            "sites_below_min": self.sites < MIN_PLANTED,
            "planted": self.planted, "rejected": self.rejected, "detected": self.detected, "missed": self.missed,
            "miss_rate": round(self.missed / self.planted, 4) if self.planted else None,
            "upper_bound": None if b is None else round(b, 4),
            "meets": self.meets,
            "max_misses_allowed": max_misses_allowed(self.planted) if self.planted else None,
            "overall_fell": self.overall_fell,
            "moved": dict(sorted(self.moved.items())),
            "turned_not_measured": dict(sorted(self.turned_not_measured.items())),
            "variants": {k: dict(sorted(v.items())) for k, v in sorted(self.variants.items())},
            "expected_baseline": dict(sorted(self.expected_baseline.items())),
        }


@dataclass
class BenchResult:
    seed: int
    per_class: int
    scorer_version: str
    baseline: dict[str, object]
    rows: list[ClassRow]
    population: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": "docugen.quality.bench planted", "version": PLANTED_VERSION, "scorer_version": self.scorer_version,
            "seed": self.seed, "per_class": self.per_class,
            "min_planted": MIN_PLANTED, "max_miss_bound": MAX_MISS_BOUND, "confidence": CONFIDENCE,
            "max_misses_allowed": max_misses_allowed(self.per_class),
            "baseline": self.baseline,
            "population": self.population,
            "classes": [r.to_dict() for r in self.rows],
        }


def _record(row: ClassRow, plant_variant: str, v: Verdict) -> None:
    row.planted += 1
    var = row.variants.setdefault(plant_variant, {"sites": 0, "planted": 0, "detected": 0})
    var["planted"] += 1
    if v.detected:
        row.detected += 1
        var["detected"] += 1
    if v.overall_fell:
        row.overall_fell += 1
    for cid in v.moved:
        row.moved[cid] = row.moved.get(cid, 0) + 1
    for cid in v.turned_not_measured:
        row.turned_not_measured[cid] = row.turned_not_measured.get(cid, 0) + 1


def _select(classes: Sequence[str] | None) -> list[PlantClass]:
    if classes is None:
        return list(CLASSES)
    out = [c for c in CLASSES if c.key in classes or str(c.number) in classes]
    if len({*classes}) != len(out):
        raise ValueError("unknown class")
    return out


def run_planted(docs_dir: str, source_dir: str, *, per_class: int = MIN_PLANTED, seed: int = 0,
                classes: Sequence[str] | None = None, docs_mount: str | None = None,
                tmp_root: str | None = None) -> BenchResult:
    """Plant, score and count. ``classes`` limits the run to class keys or numbers (``"3"``). Nothing in the inputs changes."""
    if per_class < 1:
        raise ValueError("per_class must be at least 1")
    selected = _select(classes)
    corpus = Corpus(docs_dir, source_dir, docs_mount)
    base = score(docs_dir, source_dir, docs_mount=corpus.mount)
    status = {c.id: c.status for c in base.result.components}
    baseline: dict[str, object] = {
        "score": None if base.result.score is None else round(base.result.score, 4),
        "evidence": round(base.result.evidence, 4),
        "components": {c.id: {"status": c.status, "k": c.k, "n": c.n,
                              "value": None if c.value is None else round(c.value, 4)} for c in base.result.components},
    }
    rows: list[ClassRow] = []
    for cls in selected:
        choice: Choice = choose(corpus, cls, seed, per_class)
        row = ClassRow(cls, choice.candidates, choice.sites, dict(choice.excluded), rejected=choice.rejected)
        row.expected_baseline = {cid: status.get(cid, "absent") for cid in cls.expected}
        for name, count in choice.site_variants:
            row.variants[name] = {"sites": count, "planted": 0, "detected": 0}
        for plant in choice.plants:
            _record(row, plant.variant, run_plant(corpus, plant, base.result, tmp_root))
        rows.append(row)
    return BenchResult(seed, per_class, base.result.version, baseline, rows, population(corpus))


# ── text ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.1f}%"


def _excluded_line(excluded: dict[str, int]) -> str:
    items = sorted(excluded.items(), key=lambda kv: (-kv[1], kv[0]))
    return "excluded: " + (", ".join(f"{k} {v}" for k, v in items) if items else "none")


def _needs_line(per_class: int) -> str:
    k = max_misses_allowed(per_class)
    if per_class < MIN_PLANTED:
        return f"per-class {per_class}: below the floor of {MIN_PLANTED} plants, so no class can meet"
    if k is None:
        return f"per-class {per_class}: cannot meet, even 0 misses gives a bound above {int(MAX_MISS_BOUND * 100)}%"
    return f"per-class {per_class}: meets needs <= {k} misses (and >= {MIN_PLANTED} plants)"


def format_text(res: BenchResult) -> str:
    base = res.baseline
    comps = base["components"]
    pop = res.population
    assert isinstance(comps, dict)
    lines = [
        f"{PLANTED_VERSION} planted-error benchmark   scorer {res.scorer_version}   seed {res.seed}   per-class {res.per_class}",
        f"baseline score {base['score']}  evidence {base['evidence']}   "
        + "  ".join(f"{cid} {d['status']}" for cid, d in comps.items()),
    ]
    if pop:
        not_eligible = pop["not_eligible"]
        assert isinstance(not_eligible, dict)
        lines += [
            f"statements {pop['statements']}: cited {pop['cited']}, testable {pop['testable']}, fully supported at baseline "
            f"{pop['fully_supported']}, eligible hosts {pop['eligible_hosts']}; not eligible: "
            + ", ".join(f"{k} {v}" for k, v in not_eligible.items()),
            "Plants go only into statements the scorer judges fully supported, so the table measures detection on those.",
            f"documents {pop['documents']} ({pop['documents_skipped']} skipped), diagram sources {pop['diagram_sources']} "
            f"({pop['diagram_sources_skipped']} unreadable)",
        ]
    lines += [
        f"rule: a plant is MISSED unless an expected component is measured before and after and is strictly lower after;"
        f" a class meets only with >= {MIN_PLANTED} plants and a {int(CONFIDENCE * 100)}% upper bound <= {int(MAX_MISS_BOUND * 100)}%",
        _needs_line(res.per_class),
        "",
        f"{'#':>2}  {'class':<22} {'expected':<8} {'cand':>5} {'sites':>5} {'planted':>7} {'detected':>8} {'missed':>6} {'miss':>6}"
        f" {'bound95':>7}  meets",
    ]
    notes: list[str] = []
    for r in res.rows:
        exp = ",".join(r.cls.expected) or "none"
        lines.append(f"{r.cls.number:>2}  {r.cls.key:<22} {exp:<8} {r.candidates:>5} {r.sites:>5} {r.planted:>7} {r.detected:>8} "
                     f"{r.missed:>6} {_pct(r.missed / r.planted if r.planted else None):>6} {_pct(r.upper_bound):>7}  "
                     f"{'yes' if r.meets else 'no'}")
    lines.append("")
    lines.extend(f"{r.cls.number:>2}  {r.cls.key}: {_excluded_line(r.excluded)}" for r in res.rows)
    for r in res.rows:
        if r.cls.limit:
            notes.append(f"{r.cls.number} {r.cls.key}: limit ({r.cls.limit}): no component is expected to move, so every plant "
                         f"counts as missed; overall score fell in {r.overall_fell} of {r.planted}")
        if r.sites < MIN_PLANTED:
            notes.append(f"{r.cls.number} {r.cls.key}: {r.sites} sites, fewer than {MIN_PLANTED}: cannot meet")
        elif r.planted < MIN_PLANTED:
            notes.append(f"{r.cls.number} {r.cls.key}: {r.planted} planted, fewer than {MIN_PLANTED}: cannot meet")
        unmeasured = [cid for cid, st in r.expected_baseline.items() if st != MEASURED]
        if unmeasured:
            notes.append(f"{r.cls.number} {r.cls.key}: expected component not measured before the plant: "
                         + ",".join(unmeasured))
        if r.rejected:
            notes.append(f"{r.cls.number} {r.cls.key}: {r.rejected} chosen places did not land as claimed and were skipped")
        if r.turned_not_measured:
            notes.append(f"{r.cls.number} {r.cls.key}: components turned not_measured: "
                         + ", ".join(f"{k} x{v}" for k, v in sorted(r.turned_not_measured.items())))
        if len(r.variants) > 1:
            notes.append(f"{r.cls.number} {r.cls.key}: variants (sites/planted/detected): "
                         + ", ".join(f"{k} {v['sites']}/{v['planted']}/{v['detected']}" for k, v in sorted(r.variants.items())))
        if r.cls.by_variant:
            notes.append(f"{r.cls.number} {r.cls.key}: expected per variant: "
                         + ", ".join(f"{name} {','.join(comps) or 'none (limit)'}" for name, comps in r.cls.by_variant))
        if r.moved:
            notes.append(f"{r.cls.number} {r.cls.key}: components that fell (plants): "
                         + ", ".join(f"{k} {v}" for k, v in sorted(r.moved.items())))
    if notes:
        lines.append("")
        lines.extend(notes)
    return "\n".join(lines)


# ── command line ─────────────────────────────────────────────────────────────────────────────────────────────
def _positive(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality.bench", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("planted", help="plant known errors in temporary copies and count the ones the scorer misses")
    sp.add_argument("--docs", required=True, help="directory with the delivered Markdown documents (never modified)")
    sp.add_argument("--source", required=True, help="the source tree they describe (never modified)")
    sp.add_argument("--per-class", type=_positive, default=MIN_PLANTED, help="plants per class (default 30)")
    sp.add_argument("--seed", type=int, default=0, help="seed of the choices (default 0); printed in the output")
    sp.add_argument("--docs-mount", help="where the documents directory sits in the repository (as for the scorer)")
    sp.add_argument("--json", action="store_true", help="print one JSON object")
    args = ap.parse_args(argv)
    try:
        res = run_planted(args.docs, args.source, per_class=args.per_class, seed=args.seed, docs_mount=args.docs_mount)
    except (OSError, ValueError, ScoreInputError, PlantError) as exc:
        # the message is the exception CLASS only: a path or a line of customer text must not be echoed
        print(f"docugen.quality.bench: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(res.to_dict(), indent=1, sort_keys=True) if args.json else format_text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())

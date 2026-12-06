"""The planted-error benchmark: how often does the scorer miss a known error, per class of error?

    python3 -I -m docugen.quality.bench planted --docs DIR --source DIR [--per-class 30] [--seed N]
        [--classes LIST] [--json]
    python3 -I -m docugen.quality.bench plant --docs DIR --source DIR --out DIR [--per-class 30]
        [--seed N] [--classes LIST] [--json]
    python3 -I -m docugen.quality.bench score --manifest FILE --docs DIR --source DIR [--out FILE]
        [--json]

For each class of ``docugen.quality.planted`` it chooses up to ``--per-class`` places (seeded: the same seed and trees
give the same plants), makes one error per temporary copy, scores the copy, and counts the plants whose expected
component did not fall. The rule is the rating protocol's section 5 (owner, 2026-12-03): per class, at least 30
plants and an exact one-sided 95% upper bound on the miss rate of at most 10%, that is 0 misses in 30. A class that fails
is reported as a limit of the scorer; it is never dropped. A class with fewer than 30 places says so and never meets.

``planted`` plants and scores in one run, and is built from the two steps below. The protocol needs
them apart, because the manifest's hash is recorded before the scorer runs on the copies: ``plant``
writes the planted files and ``manifest.json`` under ``--out`` and never calls the scorer; ``score``
reads them back, scores each copy and writes ``results.json`` (beside the manifest unless ``--out``
says otherwise). ``planted`` runs the eleven synthetic classes unless ``--classes`` says otherwise
(``all`` adds P1 to P4; or name classes: ``P1,P2``, a number, a class key); ``plant`` runs all
fifteen unless told otherwise.

The output is counts, class names, variant names and component ids. It never carries a word of a
document or of the source, so it is safe to keep (the manifest holds paths and line numbers, as the
protocol asks, and no text). Exit status: 0 whenever the benchmark ran, 2 on a usage or I/O error.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

from .fs import ScoreInputError
from .model import MEASURED, Result
from .planted import (ALL_BY_KEY, ALL_CLASSES, CLASSES, MANIFEST_NAME, MIN_SITES, NOT_ELIGIBLE,
                      PLANTED_VERSION, Corpus, PlantClass, PlantError, Verdict, check_trees, choose,
                      load_manifest, read_plant_files, run_manifest_plant, scratch_output,
                      write_plants)
from .score import score

MIN_PLANTED = MIN_SITES     # the owner's floor: plants per class (protocol sections 0 and 5)
MAX_MISS_BOUND = 0.10       # the owner's ceiling on the upper bound of the miss rate
CONFIDENCE = 0.95
ALPHA = 0.05                # 1 - CONFIDENCE, written out: zero_miss_bound is 1 - 0.05 ** (1 / n)
RESULTS_NAME = "results.json"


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


def zero_miss_bound(n: int) -> float:
    """The exact one-sided 95% upper bound on a miss rate when none of ``n`` plants was missed: ``1
    - 0.05 ** (1 / n)`` (0.0950 for n = 30). The closed form of ``binom_upper(0, n)``, written out
    so that a report can show where it comes from."""
    if n < 1:
        raise ValueError("zero_miss_bound needs n >= 1")
    return 1.0 - ALPHA ** (1.0 / n)


def miss_bound(k: int, n: int) -> float:
    """The upper bound for ``k`` misses in ``n`` plants: the closed form when k is 0, else
    Clopper-Pearson (``binom_upper``)."""
    return zero_miss_bound(n) if k == 0 else binom_upper(k, n)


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
        out: dict[str, object] = {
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
        if self.cls.ident:  # P1 to P4 are known by this id (the synthetic classes by "number")
            out["id"] = self.cls.ident
        return out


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


def _select(classes: Sequence[str] | None,
            default: Sequence[PlantClass] = CLASSES) -> list[PlantClass]:
    """The classes a run covers, in table order. ``None`` is ``default`` (the eleven synthetic
    classes for ``planted``, as it was before P1 to P4); ``["all"]`` is all fifteen. A name is a
    class key, the number of a synthetic class ("3") or a protocol id ("P1", case ignored); a class
    named twice is one class. Anything else is a ValueError."""
    if classes is None:
        return list(default)
    wanted: set[str] = set()
    for name in classes:
        if name == "all":
            wanted.update(c.key for c in ALL_CLASSES)
            continue
        found = [c for c in ALL_CLASSES
                 if name == c.key or (c in CLASSES and name == str(c.number))
                 or (c.ident and name.upper() == c.ident)]
        if not found:
            raise ValueError("unknown class")
        wanted.add(found[0].key)
    return [c for c in ALL_CLASSES if c.key in wanted]


def _baseline(result: Result) -> dict[str, object]:
    comps = {c.id: {"status": c.status, "k": c.k, "n": c.n,
                    "value": None if c.value is None else round(c.value, 4)}
             for c in result.components}
    return {"score": None if result.score is None else round(result.score, 4),
            "evidence": round(result.evidence, 4), "components": comps}


# ── step 1: plant ─────────────────────────────────────────────────────────────────────────────────
@dataclass
class PlantRun:
    """What ``plant`` did: the manifest as written, the path of its file and the SHA-256 of that
    file's bytes (what the protocol records in ``locks.json`` before the scorer runs on them)."""

    manifest: dict[str, object]
    path: str
    sha256: str

    def classes(self) -> list[dict[str, object]]:
        rows = self.manifest["classes"]
        assert isinstance(rows, list)
        return rows

    def to_dict(self) -> dict[str, object]:
        plants = self.manifest["plants"]
        assert isinstance(plants, list)
        keys = ("number", "id", "class", "candidates", "sites", "sites_below_min", "planted",
                "rejected")
        return {
            "tool": "docugen.quality.bench plant", "version": PLANTED_VERSION,
            "seed": self.manifest["seed"], "per_class": self.manifest["per_class"],
            "manifest": MANIFEST_NAME, "manifest_sha256": self.sha256, "plants": len(plants),
            "classes": [{k: row[k] for k in keys} for row in self.classes()],
        }


def _plant(corpus: Corpus, selected: Sequence[PlantClass], out_dir: str, per_class: int,
           seed: int) -> PlantRun:
    chosen = [(cls, choose(corpus, cls, seed, per_class)) for cls in selected]
    manifest, sha = write_plants(corpus, chosen, out_dir, seed=seed, per_class=per_class)
    return PlantRun(manifest, os.path.join(os.path.realpath(out_dir), MANIFEST_NAME), sha)


def run_plant_step(docs_dir: str, source_dir: str, out_dir: str, *, per_class: int = MIN_PLANTED,
                   seed: int = 0, classes: Sequence[str] | None = None,
                   docs_mount: str | None = None) -> PlantRun:
    """Plant (the protocol's ``plant`` step): write the planted files and ``manifest.json`` under
    ``out_dir``, which must be new or empty and outside both trees. ``classes`` is every class
    unless named. The scorer is never called, and nothing in the inputs changes."""
    if per_class < 1:
        raise ValueError("per_class must be at least 1")
    selected = _select(classes, ALL_CLASSES)
    corpus = Corpus(docs_dir, source_dir, docs_mount)
    return _plant(corpus, selected, out_dir, per_class, seed)


# ── step 2: score ─────────────────────────────────────────────────────────────────────────────────
@dataclass
class ScoreRun:
    """What ``score`` did: the benchmark's result, one record per plant and the hash of the manifest
    it read."""

    result: BenchResult
    plants: list[dict[str, object]]
    manifest_sha256: str

    def to_dict(self) -> dict[str, object]:
        out = self.result.to_dict()
        out["tool"] = "docugen.quality.bench score"
        out["manifest_sha256"] = self.manifest_sha256
        out["plants"] = self.plants
        return out


def _score(corpus: Corpus, manifest_path: str, docs_dir: str, source_dir: str,
           tmp_root: str | None = None) -> ScoreRun:
    manifest, sha = load_manifest(manifest_path)
    check_trees(corpus, manifest)
    base = score(docs_dir, source_dir, docs_mount=corpus.mount)
    status = {c.id: c.status for c in base.result.components}
    rows: dict[str, ClassRow] = {}
    classes, plants = manifest["classes"], manifest["plants"]
    assert isinstance(classes, list) and isinstance(plants, list)
    for rec in classes:
        cls = ALL_BY_KEY[rec["class"]]
        row = ClassRow(cls, rec["candidates"], rec["sites"], dict(rec["excluded"]),
                       rejected=rec["rejected"])
        row.expected_baseline = {cid: status.get(cid, "absent") for cid in cls.expected}
        for name, count in sorted(rec["site_variants"].items()):
            row.variants[name] = {"sites": count, "planted": 0, "detected": 0}
        rows[cls.key] = row
    manifest_dir = os.path.dirname(os.path.realpath(manifest_path))
    records: list[dict[str, object]] = []
    for plant in plants:
        if plant["class"] not in rows:
            raise PlantError("manifest_format")
        files = read_plant_files(corpus, manifest_dir, plant)
        verdict = run_manifest_plant(corpus, plant, files, base.result, tmp_root)
        _record(rows[plant["class"]], plant["variant"], verdict)
        records.append({"id": plant["id"], "class": plant["class"], "variant": plant["variant"],
                        "detected": verdict.detected, "moved": list(verdict.moved),
                        "overall_fell": verdict.overall_fell,
                        "turned_not_measured": list(verdict.turned_not_measured)})
    seed, per_class, pop = manifest["seed"], manifest["per_class"], manifest["population"]
    assert isinstance(seed, int) and isinstance(per_class, int) and isinstance(pop, dict)
    result = BenchResult(seed, per_class, base.result.version, _baseline(base.result),
                         list(rows.values()), pop)
    return ScoreRun(result, records, sha)


def run_score_step(manifest_path: str, docs_dir: str, source_dir: str, *,
                   docs_mount: str | None = None, tmp_root: str | None = None) -> ScoreRun:
    """Score (the protocol's ``score`` step): read ``manifest.json`` and the copies beside it, run
    the scorer on each planted copy and judge it. Refuses (PlantError, with a fixed word) a manifest
    of another version, trees whose layout is not the one the plants were made from, a copy that is
    not what was written and an input file that is not what it was edited from. ``docs_mount`` is
    the one the plants were made with unless given."""
    manifest, _sha = load_manifest(manifest_path)
    mount = docs_mount if docs_mount is not None else manifest["docs_mount"]
    corpus = Corpus(docs_dir, source_dir, mount)                            # type: ignore[arg-type]
    return _score(corpus, manifest_path, docs_dir, source_dir, tmp_root)


# ── both in one run: the old path, built from the two steps ───────────────────────────────────────
def run_planted(docs_dir: str, source_dir: str, *, per_class: int = MIN_PLANTED, seed: int = 0,
                classes: Sequence[str] | None = None, docs_mount: str | None = None,
                tmp_root: str | None = None) -> BenchResult:
    """Plant, score and count. ``classes`` limits the run to class keys, numbers (``"3"``) or
    protocol ids (``"P1"``); the default is the eleven synthetic classes, as it was. The plant step
    writes to a temporary directory, the score step reads it back, and it is removed when the run
    ends. Nothing in the inputs changes."""
    if per_class < 1:
        raise ValueError("per_class must be at least 1")
    selected = _select(classes)
    corpus = Corpus(docs_dir, source_dir, docs_mount)
    with scratch_output(tmp_root) as out:
        planted = _plant(corpus, selected, out, per_class, seed)
        return _score(corpus, planted.path, docs_dir, source_dir, tmp_root).result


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
            + ", ".join(f"{k} {not_eligible[k]}" for k in NOT_ELIGIBLE),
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
        lines.append(f"{r.cls.label:>2}  {r.cls.key:<22} {exp:<8} {r.candidates:>5} {r.sites:>5} {r.planted:>7} {r.detected:>8} "
                     f"{r.missed:>6} {_pct(r.missed / r.planted if r.planted else None):>6} {_pct(r.upper_bound):>7}  "
                     f"{'yes' if r.meets else 'no'}")
    lines.append("")
    lines.extend(f"{r.cls.label:>2}  {r.cls.key}: {_excluded_line(r.excluded)}" for r in res.rows)
    for r in res.rows:
        if r.cls.limit:
            notes.append(f"{r.cls.label} {r.cls.key}: limit ({r.cls.limit}): no component is expected to move, so every plant "
                         f"counts as missed; overall score fell in {r.overall_fell} of {r.planted}")
        if r.sites < MIN_PLANTED:
            notes.append(f"{r.cls.label} {r.cls.key}: {r.sites} sites, fewer than {MIN_PLANTED}: cannot meet")
        elif r.planted < MIN_PLANTED:
            notes.append(f"{r.cls.label} {r.cls.key}: {r.planted} planted, fewer than {MIN_PLANTED}: cannot meet")
        unmeasured = [cid for cid, st in r.expected_baseline.items() if st != MEASURED]
        if unmeasured:
            notes.append(f"{r.cls.label} {r.cls.key}: expected component not measured before the plant: "
                         + ",".join(unmeasured))
        if r.rejected:
            notes.append(f"{r.cls.label} {r.cls.key}: {r.rejected} chosen places did not land as claimed and were skipped")
        if r.turned_not_measured:
            notes.append(f"{r.cls.label} {r.cls.key}: components turned not_measured: "
                         + ", ".join(f"{k} x{v}" for k, v in sorted(r.turned_not_measured.items())))
        if len(r.variants) > 1:
            notes.append(f"{r.cls.label} {r.cls.key}: variants (sites/planted/detected): "
                         + ", ".join(f"{k} {v['sites']}/{v['planted']}/{v['detected']}" for k, v in sorted(r.variants.items())))
        if r.cls.by_variant:
            notes.append(f"{r.cls.label} {r.cls.key}: expected per variant: "
                         + ", ".join(f"{name} {','.join(comps) or 'none (limit)'}" for name, comps in r.cls.by_variant))
        if r.moved:
            notes.append(f"{r.cls.label} {r.cls.key}: components that fell (plants): "
                         + ", ".join(f"{k} {v}" for k, v in sorted(r.moved.items())))
    if notes:
        lines.append("")
        lines.extend(notes)
    return "\n".join(lines)


# ── the text of the two steps ─────────────────────────────────────────────────────────────────────
def miss_lines(rows: Sequence[ClassRow]) -> list[str]:
    """One line per class: k missed of n planted and the exact bound (``1 - 0.05 ** (1 / n)`` when k
    is 0), then what the protocol makes of the class: a known blind spot is not a gate, fewer than
    30 sites cannot meet, else meets or not."""
    out: list[str] = []
    for r in rows:
        parts = [f"k={r.missed} n={r.planted}"]
        parts.append(f"bound95={miss_bound(r.missed, r.planted):.4f}" if r.planted else "no plants")
        if r.cls.limit:
            parts.append("known blind spot: not a gate")
        if r.sites < MIN_PLANTED:
            parts.append(f"sites < {MIN_PLANTED} ({r.sites} sites): cannot meet")
        elif not r.cls.limit:
            parts.append("meets" if r.meets else "does not meet")
        out.append(f"{r.cls.label:>2}  {r.cls.key}: " + "  ".join(parts))
    return out


def format_plant_text(run: PlantRun) -> str:
    """The plant step's report: the version, the manifest's hash and, per class, how many places
    and plants there were."""
    m = run.manifest
    plants = m["plants"]
    assert isinstance(plants, list)
    lines = [
        f"{PLANTED_VERSION} plant   seed {m['seed']}   per-class {m['per_class']}   "
        f"classes {len(run.classes())}   plants {len(plants)}",
        f"{MANIFEST_NAME} sha256 {run.sha256}",
        "",
        f"{'#':>2}  {'class':<22} {'cand':>5} {'sites':>5} {'planted':>7} {'rejected':>8}",
    ]
    notes: list[str] = []
    for row in run.classes():
        name = f"{row['id']} {row['class']}"
        lines.append(f"{row['id']:>2}  {row['class']:<22} {row['candidates']:>5} {row['sites']:>5} "
                     f"{row['planted']:>7} {row['rejected']:>8}")
        if row["sites_below_min"]:
            notes.append(f"{name}: sites < {MIN_PLANTED} ({row['sites']} sites): cannot meet")
        if row["rejected"]:
            notes.append(f"{name}: {row['rejected']} chosen places did not land as claimed and "
                         "were skipped")
    if notes:
        lines += ["", *notes]
    return "\n".join(lines)


def format_score_text(run: ScoreRun) -> str:
    """The score step's report: the benchmark table, then k, n and the bound of every class."""
    allowed = max_misses_allowed(MIN_PLANTED)
    return "\n".join([
        format_text(run.result), "",
        f"manifest sha256 {run.manifest_sha256}   plants scored {len(run.plants)}",
        "misses per class: k missed of n planted; bound95 is the exact one-sided 95% upper bound "
        "of the miss rate (1 - 0.05 ** (1 / n) when k = 0); a class meets with at most "
        f"{allowed} misses in {MIN_PLANTED}, its bound at most {int(MAX_MISS_BOUND * 100)}%",
        *miss_lines(run.result.rows),
    ])


# ── command line ─────────────────────────────────────────────────────────────────────────────────────────────
def _positive(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def _class_list(text: str) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()]


def _error_line(exc: Exception) -> str:
    # the exception CLASS only, so that a path or a line of customer text is never echoed; a
    # PlantError also gives its message, which is one of this module's fixed words
    detail = f" ({exc})" if isinstance(exc, PlantError) and str(exc) else ""
    return f"docugen.quality.bench: {type(exc).__name__}{detail}"


def _trees(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--docs", required=True,
                    help="directory with the delivered Markdown documents (never modified)")
    sp.add_argument("--source", required=True,
                    help="the source tree they describe (never modified)")
    sp.add_argument("--docs-mount",
                    help="where the documents directory sits in the repository (as for the scorer)")


def _plan(sp: argparse.ArgumentParser, classes_help: str) -> None:
    sp.add_argument("--per-class", type=_positive, default=MIN_PLANTED,
                    help="plants per class (default 30)")
    sp.add_argument("--seed", type=int, default=0, help="seed of the choices (default 0); printed")
    sp.add_argument("--classes", type=_class_list, help=classes_help)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality.bench",
                                 description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("planted", help="plant known errors in temporary copies and count the "
                                        "ones the scorer misses")
    _trees(sp)
    _plan(sp, "comma list of class keys, numbers or ids (P1), or 'all' "
              "(default: the eleven synthetic classes)")
    sp.add_argument("--json", action="store_true", help="print one JSON object")
    sp = sub.add_parser("plant", help="step 1: write the planted files and manifest.json "
                                      "(the scorer is not run)")
    _trees(sp)
    _plan(sp, "comma list of class keys, numbers or ids (P1), or 'all' (default: all fifteen)")
    sp.add_argument("--out", required=True, help="a new or empty directory outside both trees: "
                                                 "plants/ and manifest.json go here")
    sp.add_argument("--json", action="store_true", help="print one JSON object")
    sp = sub.add_parser("score",
                        help="step 2: read a manifest and its planted files, score each copy, "
                             "write results.json")
    _trees(sp)
    sp.add_argument("--manifest", required=True,
                    help="the manifest.json that `plant` wrote (its copies are beside it)")
    sp.add_argument("--out", help="where to write the results "
                                  f"(default: {RESULTS_NAME} beside the manifest)")
    sp.add_argument("--json", action="store_true", help="print one JSON object")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "planted":
            res = run_planted(args.docs, args.source, per_class=args.per_class, seed=args.seed,
                              classes=args.classes, docs_mount=args.docs_mount)
            print(json.dumps(res.to_dict(), indent=1, sort_keys=True) if args.json
                  else format_text(res))
        elif args.cmd == "plant":
            planted = run_plant_step(args.docs, args.source, args.out, per_class=args.per_class,
                                     seed=args.seed, classes=args.classes,
                                     docs_mount=args.docs_mount)
            print(json.dumps(planted.to_dict(), indent=1, sort_keys=True) if args.json
                  else format_plant_text(planted))
        else:
            scored = run_score_step(args.manifest, args.docs, args.source,
                                    docs_mount=args.docs_mount)
            beside = os.path.dirname(os.path.realpath(args.manifest))
            default_out = os.path.join(beside, RESULTS_NAME)
            raw = json.dumps(scored.to_dict(), indent=1, sort_keys=True) + "\n"
            with open(args.out or default_out, "w", encoding="utf-8") as fh:
                fh.write(raw)
            print(raw.rstrip("\n") if args.json else format_score_text(scored))
    except (OSError, ValueError, ScoreInputError, PlantError) as exc:
        print(_error_line(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

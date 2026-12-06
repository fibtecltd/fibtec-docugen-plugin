"""A PROPOSAL of weights for the quality score, fitted on the calibration grades (protocol 4, 7, 8).

    python -m docugen.quality.rating.fit_weights --scores scores.json --ratings ratings.csv
        [--ratings ratings.csv ...] --out weights.json --report report.json

WHY: the weights of ``docugen.quality.model.DEFAULT_WEIGHTS`` are the research report's guess. The
protocol fits them on the 20 calibration sessions and freezes them before any held-out rating is
read (sections 2 and 7, step 8). This tool is that fit, and ONLY a proposal: it is run once the 20
calibration sessions are rated and locked, writes a weights file and a report, and changes nothing
else. The owner approves ``FIT_MAP`` and the weights before the scorer uses them.

THE OWNER'S DECISION: "do not fit the grounding (A) weights on session grades, since the grade has
no accuracy item; keep the design weights. Fit on the grades only the components the grade
measures (coverage, diagrams, sources)." So the A components (A1a A1b A2 A3 A4) and C1 keep their
design weights EXACTLY (the very floats of ``DEFAULT_WEIGHTS``), and the FITTED set is B1, B2, B3
and C2, whose weights add to the design total (40) before and after: the scale of the score does
not move. ``FIT_MAP`` says which grade item each fitted component is fitted on, and why.

METHOD (standard library only, no random number, nothing tuned on the data)
  target   y = (coverage + diagrams + sources) / 3 / 4 of a calibration session: the three items
           the fitted components can measure, from the locked ratings. Not inventions, and not the
           four-item mean (its accuracy-like item is what the A components would be needed for).
  features the session's values of the four fitted components, from ``scores.json``.
  fit      u >= 0 minimising  (1/n) |yc - Xc u|^2 + (PRIOR_SESSIONS / n) m |u - (u.dh) dh|^2
           where yc and Xc are y and the features centred on the sessions used (the level of the
           grade and of a component does not matter, only how one follows the other), G = Xc'Xc / n,
           m the mean of G's diagonal (the average spread of a component), dh the unit vector of
           the design weights. The second term is a ridge toward the design weights: it charges
           the part of u that is NOT along the design proportions, and nothing for the scale,
           which the final rescale decides. It is solved by projected (cyclic) coordinate descent,
           from u = 0, in the order B1 B2 B3 C2, until no coordinate moves by more than
           ``TOLERANCE`` in a sweep (``MAX_SWEEPS`` at most; ``converged`` says which). The
           weights are 40 u / sum(u), rounded to six decimals with the rounding put on the
           largest, so that they add up to 40 exactly.
  lambda   ``PRIOR_SESSIONS`` = 20, fixed beforehand: the design weights count as the evidence of
           20 sessions, as many as the calibration holds, so with 20 sessions the data and the
           design weigh equally (for components of equal spread, each fitted direction is the
           midpoint), and with more sessions the data counts for more. It is the owner's to
           change, not mine to tune.
  report   n, the weights, the design weights and the Spearman rho of the weighted score with y
           for both, in sample and leave-one-out (each session scored with weights fitted on the
           other n - 1; the design weights are fitted to nothing, so their two figures are the
           same).

Exit status: 0 when the proposal was made (a warning is not a refusal), 2 on a usage error, a
malformed input or a refusal. Nothing is written on a refusal. Output is counts, numbers, component
ids and fixed words, never a session id, a repository or a path.

LOUD WARNINGS (``warnings`` in the report, and one ``warning: <word>`` line each on stderr)
  fewer_than_20_calibration_sessions     n is under 20: the fit is thinner than the protocol means
  weight_at_zero                         a fitted weight is 0 (``zero_weights`` names them)
  sessions_left_out_for_null_components  a session had a null fitted component
  no_signal_design_weights_kept          every fitted slope is zero or negative: the design is kept
  no_variation_design_weights_kept       the fitted components do not vary: the design is kept
  not_converged                          the descent hit MAX_SWEEPS
  rho_undefined                          a rho does not exist (under two sessions, or a constant)

WHERE THE PROTOCOL OR THE BRIEF IS SILENT (the simplest reading was taken; change these first)
  1. A session with ANY null fitted component is left out of the fit ("for it") and counted per
     component; the fit is on the sessions that have all four (listwise). A component that is not
     applicable on many repositories (B3) can cost many sessions: the report says how many.
  2. The "weighted score" of the rho figures is the weighted mean of the session's MEASURED
     components over all ten (a null component leaves both the sum and the weights), computed here
     from ``components``. It is not the ``score`` of ``scores.json`` (that was computed with
     whatever weights the collector was given), and it has none of the scorer's caps or its 0.7
     evidence rule: A1b and A2, which the caps read, are not refitted, so the caps move both tables
     alike. The rho is over the sessions used by the fit.
  3. Only the original SESSION rows of the ratings are read: statement rows, re-ratings and addenda
     are ignored (the fit is on the locked grades). A rated session that is not in ``scores.json``
     is left out and counted.
  4. A rated session that ``scores.json`` places on the HELD-OUT side refuses the whole run: the
     weights are fitted on calibration sessions only and frozen before the held-out ratings are read
     (protocol 2). Held-out sessions that are in ``scores.json`` but not rated are only counted.
  5. If no fitted slope is positive, or the fitted components do not vary, the proposal IS the
     design weights, and says so; leave-one-out folds that end that way use the design weights too.
  6. The output files are written (atomically) only after every figure is made, and may not be one
     of the inputs, nor each other.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..model import DEFAULT_WEIGHTS
from .analysis import (
    ITEM_KEYS,
    STOP_EXPECTED_SESSIONS,
    InputError,
    Row,
    Scores,
    build_ratings,
    load_ratings,
    load_scores,
    spearman,
)

FIT_VERSION = "FW-1.0.0"               # a change of the method or of any figure is a new version
PRIOR_SESSIONS = 20.0                  # the design weights count as this many sessions of evidence
TOLERANCE = 1e-12                      # the largest move of a coordinate at which a sweep stops
MAX_SWEEPS = 100_000
SLOPE_EPS = 1e-12                      # a total slope this small is no signal
WEIGHT_DIGITS = 6                      # the proposed weights are rounded to this many decimals
ROUND_DIGITS = 6                       # every other float of the report
EXPECTED_SESSIONS = STOP_EXPECTED_SESSIONS      # the calibration sessions the protocol means: 20

# Which grade item each fitted component is fitted on. THE OWNER'S TO APPROVE: this table is the
# proposal's scope; a component not named here keeps its design weight. "inventions" is in the
# table so that the reason it is not fitted on is written down.
FIT_MAP: dict[str, dict[str, Any]] = {
    "coverage": {
        "components": ("B1", "B2"),
        "reason": "B1 (surface items named and cited) and B2 (source directories named) measure"
                  " what the coverage item grades: how much of the modules, routes and commands is"
                  " documented"},
    "diagrams": {
        "components": ("B3",),
        "reason": "B3 (the diagram types the source's shape calls for are present) is what the"
                  " diagrams item grades, with the diagrams' validity left to A3"},
    "sources": {
        "components": ("C2",),
        "reason": "C2 (statements that carry a citation that passed A1a) is what the sources item"
                  " grades: each document ends with sources that exist and are used"},
    "inventions": {
        "components": (),
        "reason": "nothing named that does not exist is what A2 and A3 check; the A components keep"
                  " their design weights because the grade has no accuracy item to fit them on, so"
                  " this item is not in the target"},
}
TARGET_ITEMS: tuple[str, ...] = tuple(i for i, spec in FIT_MAP.items() if spec["components"])
FITTED: tuple[str, ...] = tuple(
    c for c in DEFAULT_WEIGHTS if any(c in spec["components"] for spec in FIT_MAP.values()))
KEPT: tuple[str, ...] = tuple(c for c in DEFAULT_WEIGHTS if c not in FITTED)
FITTED_TOTAL = math.fsum(DEFAULT_WEIGHTS[c] for c in FITTED)       # 40: the total that never moves
_UNITS = 10 ** WEIGHT_DIGITS
_TOTAL_UNITS = round(FITTED_TOTAL * _UNITS)

STATUS_FITTED = "fitted"
STATUS_NO_SIGNAL = "no_signal_design_weights_kept"
STATUS_NO_VARIATION = "no_variation_design_weights_kept"
PROPOSAL = "proposal for the owner's approval, not a result and not in use"

_REASONS = {
    "held_out_session": "a rated session is on the held-out side: the fit uses calibration only",
    "no_calibration_sessions": "no rated calibration session is in the scorer's file",
    "same_path": "an output file is the same file as an input or as the other output",
    "write_failed": "an output file cannot be written",
}


class FitError(ValueError):
    """A refusal. The message is fixed words only."""


def _fail(code: str) -> FitError:
    return FitError(_REASONS[code])


# ── the data ────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Sample:
    """One calibration session: the target, its four fitted components and all ten values (None
    where a component was not measured)."""

    y: float
    x: tuple[float, ...]
    values: Mapping[str, float | None]


def target(items: Sequence[int]) -> float:
    """The mean of the target items (coverage, diagrams, sources) over 4, from a session's items."""
    at = {key: i for i, key in enumerate(ITEM_KEYS)}
    return sum(items[at[k]] for k in TARGET_ITEMS) / (len(TARGET_ITEMS) * 4)


def collect(graded: Mapping[str, Row], scores: Scores) -> tuple[list[Sample], dict[str, Any]]:
    """The calibration samples with every fitted component, and the counts of what was left out.

    Raises FitError for a rated session on the held-out side, and for no rated calibration session.
    """
    for sid in graded:
        sess = scores.sessions.get(sid)
        if sess is not None and sess.side == "held_out":
            raise _fail("held_out_session")
    samples: list[Sample] = []
    null_by = dict.fromkeys(FITTED, 0)
    left_out = no_scorer_row = calibration = 0
    for sid in sorted(graded):
        sess = scores.sessions.get(sid)
        if sess is None:
            no_scorer_row += 1
            continue
        calibration += 1
        found = [sess.components.get(c) for c in FITTED]
        for c, v in zip(FITTED, found, strict=True):
            null_by[c] += v is None
        x = tuple(v for v in found if v is not None)
        if len(x) < len(FITTED):
            left_out += 1
            continue
        samples.append(Sample(target(graded[sid].items), x, dict(sess.components)))
    if calibration == 0:
        raise _fail("no_calibration_sessions")
    held_out_unrated = sum(1 for sid, s in scores.sessions.items()
                           if s.side == "held_out" and sid not in graded)
    counts = {"rated": len(graded), "calibration": calibration, "used": len(samples),
              "left_out_null_component": left_out, "null_by_component": null_by,
              "no_scorer_row": no_scorer_row, "held_out_in_scores_not_rated": held_out_unrated}
    return samples, counts


# ── the fit ─────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Fit:
    """One fit: its status, the four fitted weights (the design's when nothing was fitted)."""

    status: str
    weights: dict[str, float]          # the FITTED components only, adding to FITTED_TOTAL
    slope_total: float | None          # sum of u: how much of the grade a unit of score follows
    sweeps: int
    converged: bool


def design_fit(status: str, sweeps: int = 0, converged: bool = True) -> Fit:
    return Fit(status, {c: DEFAULT_WEIGHTS[c] for c in FITTED}, None, sweeps, converged)


def _to_weights(shares: Sequence[float]) -> dict[str, float]:
    """40 times the shares, in whole millionths with the rounding put on the largest, so that the
    weights add up to 40 exactly (in those units)."""
    units = [round(s * _TOTAL_UNITS) for s in shares]
    units[max(range(len(units)), key=lambda j: (units[j], -j))] += _TOTAL_UNITS - sum(units)
    return {c: u / _UNITS for c, u in zip(FITTED, units, strict=True)}


def fit_shares(samples: Sequence[Sample]) -> Fit:
    """The proposal's fit on these samples (each with all four fitted components): see the module
    docstring for the objective. Deterministic: no random number, a fixed order of coordinates."""
    n, k = len(samples), len(FITTED)
    if n < 2:
        return design_fit(STATUS_NO_VARIATION)
    ys = [s.y for s in samples]
    cols = [[s.x[p] for s in samples] for p in range(k)]
    y_mean = math.fsum(ys) / n
    yc = [v - y_mean for v in ys]
    xc = [[v - math.fsum(col) / n for v in col] for col in cols]
    gram = [[math.fsum(a * b for a, b in zip(xc[p], xc[q], strict=True)) / n for q in range(k)]
            for p in range(k)]
    rhs = [math.fsum(a * b for a, b in zip(xc[p], yc, strict=True)) / n for p in range(k)]
    spread = math.fsum(gram[p][p] for p in range(k)) / k
    if spread <= 0.0:
        return design_fit(STATUS_NO_VARIATION)
    design = [DEFAULT_WEIGHTS[c] / FITTED_TOTAL for c in FITTED]
    norm = math.sqrt(math.fsum(d * d for d in design))
    unit = [d / norm for d in design]
    ridge = PRIOR_SESSIONS / n * spread
    a = [[gram[p][q] + ridge * ((1.0 if p == q else 0.0) - unit[p] * unit[q]) for q in range(k)]
         for p in range(k)]
    u = [0.0] * k
    sweeps, converged = 0, False
    while sweeps < MAX_SWEEPS and not converged:
        sweeps += 1
        biggest = 0.0
        for p in range(k):
            others = math.fsum(a[p][q] * u[q] for q in range(k) if q != p)
            moved = max(0.0, (rhs[p] - others) / a[p][p])
            biggest = max(biggest, abs(moved - u[p]))
            u[p] = moved
        converged = biggest <= TOLERANCE
    total = math.fsum(u)
    if total <= SLOPE_EPS:
        return design_fit(STATUS_NO_SIGNAL, sweeps, converged)
    return Fit(STATUS_FITTED, _to_weights([v / total for v in u]), total, sweeps, converged)


def full_table(fit: Fit) -> dict[str, float]:
    """All ten weights: the design weights, exactly, except the fitted four."""
    return {c: (fit.weights[c] if c in FITTED else DEFAULT_WEIGHTS[c]) for c in DEFAULT_WEIGHTS}


def weighted_score(values: Mapping[str, float | None],
                   weights: Mapping[str, float]) -> float | None:
    """The weighted mean of the measured components (a null leaves the sum and the weights)."""
    parts = [(w, v) for c, w in weights.items() if (v := values.get(c)) is not None]
    total = math.fsum(w for w, _ in parts)
    if not parts or total <= 0.0:
        return None
    return math.fsum(w * v for w, v in parts) / total


def rho_figure(samples: Sequence[Sample], tables: Sequence[Mapping[str, float]]) -> dict[str, Any]:
    """Spearman's rho of each session's weighted score (its own table) with its target."""
    pairs = []
    for sample, table in zip(samples, tables, strict=True):
        score = weighted_score(sample.values, table)
        if score is not None:
            pairs.append((score, sample.y))
    return {"rho": spearman([p[0] for p in pairs], [p[1] for p in pairs]), "n": len(pairs),
            "excluded_undefined_score": len(samples) - len(pairs)}


def figures(samples: Sequence[Sample], fit: Fit) -> dict[str, Any]:
    """The rho of the design weights and of the fitted ones, in sample and leave-one-out."""
    design_table = dict(DEFAULT_WEIGHTS)
    fitted_table = full_table(fit)
    folds = [fit_shares([s for j, s in enumerate(samples) if j != i]) for i in range(len(samples))]
    design_rho = rho_figure(samples, [design_table] * len(samples))
    return {
        "design": {"in_sample": design_rho, "leave_one_out": design_rho, "fitted_on_data": False},
        "proposed": {"in_sample": rho_figure(samples, [fitted_table] * len(samples)),
                     "leave_one_out": rho_figure(samples, [full_table(f) for f in folds]),
                     "fitted_on_data": fit.status == STATUS_FITTED},
        "leave_one_out_folds": {"fitted": sum(1 for f in folds if f.status == STATUS_FITTED),
                                "design_kept": sum(1 for f in folds if f.status != STATUS_FITTED),
                                "not_converged": sum(1 for f in folds if not f.converged)}}


def propose(graded: Mapping[str, Row], scores: Scores) -> tuple[dict[str, float], dict[str, Any]]:
    """The whole proposal: the ten weights and the report (see the module docstring)."""
    samples, counts = collect(graded, scores)
    fit = fit_shares(samples)
    weights = full_table(fit)
    rho = figures(samples, fit)
    zero = [c for c in FITTED if weights[c] == 0.0]
    warnings: list[str] = []
    if len(samples) < EXPECTED_SESSIONS:
        warnings.append(f"fewer_than_{EXPECTED_SESSIONS}_calibration_sessions")
    if zero:
        warnings.append("weight_at_zero")
    if counts["left_out_null_component"]:
        warnings.append("sessions_left_out_for_null_components")
    if fit.status != STATUS_FITTED:
        warnings.append(fit.status)
    if not fit.converged:
        warnings.append("not_converged")
    if any(rho[w][h]["rho"] is None for w in ("design", "proposed") for h in
           ("in_sample", "leave_one_out")):
        warnings.append("rho_undefined")
    report = {
        "tool": "docugen.quality.rating.fit_weights", "fit_version": FIT_VERSION,
        "status": PROPOSAL, "scorer_version": scores.version,
        "method": {"prior_sessions": PRIOR_SESSIONS, "tolerance": f"{TOLERANCE:g}",
                   "max_sweeps": MAX_SWEEPS, "centred": True,
                   "ridge": "toward the design proportions, scale free",
                   "target_items": list(TARGET_ITEMS), "left_out_rule": "any null fitted component",
                   "weighted_score": "mean of the measured components, no caps, no evidence rule",
                   "weight_digits": WEIGHT_DIGITS},
        "fit_map": {i: {"components": list(s["components"]), "reason": s["reason"],
                        "approval": "the owner's to approve"} for i, s in FIT_MAP.items()},
        "fitted_components": list(FITTED), "kept_at_design": list(KEPT),
        "fitted_total": FITTED_TOTAL, "n": len(samples), "expected_n": EXPECTED_SESSIONS,
        "sessions": counts,
        "fit": {"status": fit.status, "slope_total": fit.slope_total, "sweeps": fit.sweeps,
                "converged": fit.converged},
        "weights": weights, "design_weights": dict(DEFAULT_WEIGHTS), "zero_weights": zero,
        "rho": rho, "warnings": warnings}
    return weights, report


# ── output ──────────────────────────────────────────────────────────────────────────────────────
def _clean(value: Any) -> Any:
    """Round floats for a stable output (the figures were made on the unrounded numbers)."""
    if isinstance(value, float):
        return round(value, ROUND_DIGITS) + 0.0
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def weights_text(weights: Mapping[str, float]) -> str:
    """The weights file: one JSON object of the ten ids (``model.load_weights`` reads it)."""
    return json.dumps(dict(weights), sort_keys=True, indent=2) + "\n"


def report_text(report: Mapping[str, Any]) -> str:
    return json.dumps(_clean(report), sort_keys=True, indent=2) + "\n"


def _write_atomic(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".weights-", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise _fail("write_failed") from None


def _fmt(value: float | None) -> str:
    return "undefined" if value is None else f"{value:.3f}"


def summary_text(report: Mapping[str, Any]) -> str:
    """What the command prints: the weights side by side and the four rho figures."""
    s = report["sessions"]
    rho = report["rho"]
    lines = [
        f"{report['fit_version']} {report['status']}   scorer {report['scorer_version']}",
        f"calibration sessions used {report['n']} (the protocol means {report['expected_n']}):"
        f" rated {s['rated']}, left out for a null component {s['left_out_null_component']},"
        f" not in the scorer's file {s['no_scorer_row']}",
        f"fit: {report['fit']['status']}",
        "warnings: " + (", ".join(report["warnings"]) or "none"),
        "",
        f"{'component':<10} {'design':>8} {'proposed':>9}",
    ]
    for c in report["design_weights"]:
        mark = "" if c in report["fitted_components"] else "  (kept)"
        lines.append(f"{c:<10} {report['design_weights'][c]:>8.1f} "
                     f"{report['weights'][c]:>9.3f}{mark}")
    lines += ["", f"{'Spearman rho of the weighted score with the grade':<52} "
                  f"{'in sample':>10} {'leave-one-out':>14}"]
    for name, label in (("design", "design weights"), ("proposed", "proposed weights")):
        lines.append(f"{label:<52} {_fmt(rho[name]['in_sample']['rho']):>10} "
                     f"{_fmt(rho[name]['leave_one_out']['rho']):>14}")
    return "\n".join(lines)


# ── the command line ────────────────────────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality.rating.fit_weights",
                                 description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--scores", required=True, help="the scorer's JSON (scores.json)")
    ap.add_argument("--ratings", action="append", required=True,
                    help="a locked ratings CSV of the calibration sessions (repeatable)")
    ap.add_argument("--out", required=True, help="where to write the proposed weights (JSON)")
    ap.add_argument("--report", required=True, help="where to write the report (JSON)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        paths = [os.path.realpath(p) for p in (args.scores, *args.ratings, args.out, args.report)]
        outputs = paths[-2:]
        if outputs[0] == outputs[1] or any(o in paths[:-2] for o in outputs):
            raise _fail("same_path")
        scores = load_scores(args.scores)
        graded = build_ratings(load_ratings(args.ratings)).sessions
        weights, report = propose(graded, scores)
        _write_atomic(args.out, weights_text(weights))
        _write_atomic(args.report, report_text(report))
    except (InputError, FitError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(summary_text(_clean(report)))
    for word in report["warnings"]:
        print(f"warning: {word}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

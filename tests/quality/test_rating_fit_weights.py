"""The weight-fit proposal: known weights recovered, the design weights kept to the bit, the
held-out refusal, the warnings, the figures against hand computation, and a command that prints
no value."""

from __future__ import annotations

import csv
import json
import math
import random
from pathlib import Path
from typing import Any

import pytest

from docugen.quality.model import DEFAULT_WEIGHTS, Component, aggregate, load_weights
from docugen.quality.rating import analysis
from docugen.quality.rating import fit_weights as F

SECRET = "SECRET-sk-123"
IDS = list(DEFAULT_WEIGHTS)
FITTED = ("B1", "B2", "B3", "C2")
KEPT = ("A1a", "A1b", "A2", "A3", "A4", "C1")


# ── builders ─────────────────────────────────────────────────────────────────────────────────────
def sess_row(sid: str, items: tuple[int, int, int, int], note: str = "n") -> list[str]:
    label = ";".join(f"{k}={v}" for k, v in zip(analysis.ITEM_KEYS, items, strict=True))
    return [sid, "session", "b1", "2026-12-10", f"{sum(items) / 4:.2f}", label, note]


def write_csv(path: Path, rows: list[list[str]]) -> str:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(list(analysis.COLUMNS))
        writer.writerows(rows)
    return str(path)


def synthetic(n: int = 20, seed: int = 3, side: str = "calibration",
              ) -> tuple[list[list[str]], dict[str, Any]]:
    """n sessions whose grade items follow the fitted components (rounded to 0..4)."""
    rng = random.Random(seed)
    sessions: dict[str, Any] = {}
    rows: list[list[str]] = []
    for i in range(n):
        sid = f"C{i:02d}"
        comps = {c: round(rng.random(), 4) for c in IDS}
        items = (round(2 * (comps["B1"] + comps["B2"])), round(4 * comps["B3"]),
                 round(4 * comps["C2"]), rng.randrange(5))
        sessions[sid] = {"score": 0.5, "repo": f"repo{i}", "side": side, "components": comps}
        rows.append(sess_row(sid, items))
    return rows, {"scorer_version": "DQ-0.3.1", "sessions": sessions, "statements": {}}


def files(tmp_path: Path, rows: list[list[str]], scores: dict[str, Any]) -> list[str]:
    (tmp_path / "s.json").write_text(json.dumps(scores), encoding="utf-8")
    return ["--scores", str(tmp_path / "s.json"), "--ratings", write_csv(tmp_path / "r.csv", rows),
            "--out", str(tmp_path / "w.json"), "--report", str(tmp_path / "rep.json")]


def run(tmp_path: Path, capsys: pytest.CaptureFixture[str], rows: list[list[str]],
        scores: dict[str, Any]) -> tuple[int, str, str, dict[str, Any] | None]:
    code = F.main(files(tmp_path, rows, scores))
    out = capsys.readouterr()
    report = tmp_path / "rep.json"
    return code, out.out, out.err, json.loads(report.read_text()) if code == 0 else None


def samples_from(true_shares: tuple[float, ...], n: int, seed: int, noise: float = 0.0,
                 ) -> list[F.Sample]:
    """Samples whose target is exactly (plus noise) the true shares applied to the components."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        x = tuple(rng.random() for _ in FITTED)
        y = sum(t * v for t, v in zip(true_shares, x, strict=True)) + rng.gauss(0.0, noise)
        out.append(F.Sample(y, x, dict(zip(FITTED, x, strict=True))))
    return out


def shares40(fit: F.Fit) -> list[float]:
    return [fit.weights[c] for c in FITTED]


def distance(a: list[float], b: list[float]) -> float:
    return math.sqrt(sum((p - q) ** 2 for p, q in zip(a, b, strict=True)))


DESIGN40 = [DEFAULT_WEIGHTS[c] for c in FITTED]
TRUE = (0.10, 0.50, 0.30, 0.10)                       # not the design's 0.5, 0.125, 0.125, 0.25
TRUE40 = [40 * t for t in TRUE]


# ── the table that says what is fitted ───────────────────────────────────────────────────────────
def test_the_fitted_set_is_the_owners_and_the_rest_keeps_the_design():
    assert F.FITTED == FITTED and F.KEPT == KEPT
    assert F.FITTED_TOTAL == 40.0
    assert F.TARGET_ITEMS == ("coverage", "diagrams", "sources")
    assert {i: s["components"] for i, s in F.FIT_MAP.items()} == {
        "coverage": ("B1", "B2"), "diagrams": ("B3",), "sources": ("C2",), "inventions": ()}


def test_every_item_of_the_map_has_a_one_line_reason_and_no_component_is_twice():
    seen: list[str] = []
    for item, spec in F.FIT_MAP.items():
        assert item in analysis.ITEM_KEYS
        assert spec["reason"].strip() and "\n" not in spec["reason"]
        seen += spec["components"]
    assert sorted(seen) == sorted(FITTED)


def test_the_target_is_the_mean_of_coverage_diagrams_and_sources_over_four():
    assert F.target((4, 4, 4, 0)) == 1.0                         # the inventions item is not in it
    assert F.target((0, 0, 0, 4)) == 0.0
    assert F.target((4, 0, 2, 3)) == 0.5
    assert F.target((2, 2, 2, 4)) == F.target((2, 2, 2, 0)) == 0.5
    assert F.target((3, 1, 2, 4)) != sum((3, 1, 2, 4)) / 16      # not the four-item mean


# ── the method on data whose weights are known ───────────────────────────────────────────────────
def test_with_no_prior_the_exact_weights_are_recovered_from_noiseless_data(monkeypatch):
    monkeypatch.setattr(F, "PRIOR_SESSIONS", 0.0)
    fit = F.fit_shares(samples_from(TRUE, 200, seed=5))
    assert fit.status == "fitted" and fit.converged
    assert shares40(fit) == pytest.approx(TRUE40, abs=1e-4)


def test_with_many_sessions_the_default_prior_barely_matters_and_the_weights_come_back():
    fit = F.fit_shares(samples_from(TRUE, 4000, seed=6, noise=0.02))
    assert shares40(fit) == pytest.approx(TRUE40, abs=0.5)


def test_with_twenty_sessions_the_fit_lies_between_the_data_and_the_design():
    fit = F.fit_shares(samples_from(TRUE, 20, seed=7))
    got = shares40(fit)
    assert distance(got, TRUE40) < distance(DESIGN40, TRUE40)    # it learned something
    assert distance(got, DESIGN40) < distance(TRUE40, DESIGN40)  # and was held back by the design


def test_a_very_strong_prior_gives_the_design_proportions(monkeypatch):
    monkeypatch.setattr(F, "PRIOR_SESSIONS", 1e12)
    fit = F.fit_shares(samples_from(TRUE, 100, seed=8))
    assert shares40(fit) == pytest.approx(DESIGN40, abs=1e-3)


def test_a_component_that_works_against_the_grade_is_held_at_zero(monkeypatch):
    monkeypatch.setattr(F, "PRIOR_SESSIONS", 0.0)
    fit = F.fit_shares(samples_from((0.7, -0.4, 0.5, 0.2), 300, seed=9))
    assert fit.weights["B2"] == 0.0
    assert min(fit.weights.values()) >= 0.0
    assert math.fsum(fit.weights.values()) == pytest.approx(40.0, abs=1e-9)


def test_the_weights_add_to_the_design_total_in_whole_millionths():
    for seed in range(5):
        fit = F.fit_shares(samples_from(TRUE, 25, seed=seed, noise=0.05))
        assert math.fsum(fit.weights.values()) == pytest.approx(40.0, abs=1e-9)
        for w in fit.weights.values():
            assert round(w * 1e6) == pytest.approx(w * 1e6, abs=1e-6)


def test_when_every_slope_is_against_the_grade_the_design_is_proposed_unchanged():
    samples = [F.Sample(y, x, dict(zip(FITTED, x, strict=True)))
               for x, y in ((((i % 5) / 4, (i % 3) / 2, (i % 4) / 3, (i % 7) / 6),
                             1 - sum(((i % 5) / 4, (i % 3) / 2, (i % 4) / 3, (i % 7) / 6)) / 4)
                            for i in range(30))]
    fit = F.fit_shares(samples)
    assert fit.status == "no_signal_design_weights_kept"
    assert fit.weights == {c: DEFAULT_WEIGHTS[c] for c in FITTED} and fit.slope_total is None


def test_components_that_do_not_vary_leave_the_design_in_place():
    flat = [F.Sample(i / 10, (0.5, 0.5, 0.5, 0.5), dict.fromkeys(FITTED, 0.5)) for i in range(10)]
    assert F.fit_shares(flat).status == "no_variation_design_weights_kept"
    assert F.fit_shares(flat[:1]).status == "no_variation_design_weights_kept"
    assert F.fit_shares([]).status == "no_variation_design_weights_kept"


def test_a_component_with_no_spread_gets_the_design_proportion_not_zero():
    rng = random.Random(4)
    samples = []
    for _ in range(60):
        b1, b3, c2 = rng.random(), rng.random(), rng.random()
        x = (b1, 0.9, b3, c2)                                    # B2 never varies
        y = 0.4 * b1 + 0.3 * b3 + 0.3 * c2
        samples.append(F.Sample(y, x, dict(zip(FITTED, x, strict=True))))
    fit = F.fit_shares(samples)
    assert fit.weights["B2"] > 0.0


def test_the_fit_is_deterministic_and_does_not_depend_on_the_order_of_the_samples():
    samples = samples_from(TRUE, 25, seed=11, noise=0.05)
    a = F.fit_shares(samples)
    assert a == F.fit_shares(list(samples))
    assert a.weights == F.fit_shares(samples[::-1]).weights


# ── the weighted score and rho ───────────────────────────────────────────────────────────────────
def test_the_weighted_score_is_a_mean_of_the_measured_components():
    values: dict[str, float | None] = {c: None for c in IDS}
    values.update({"A1a": 1.0, "B1": 0.5})
    assert F.weighted_score(values, DEFAULT_WEIGHTS) == pytest.approx((5 * 1.0 + 20 * 0.5) / 25)
    assert F.weighted_score(dict.fromkeys(IDS), DEFAULT_WEIGHTS) is None
    assert F.weighted_score({"B1": 0.5}, {"B1": 0.0}) is None


def test_the_weighted_score_is_the_scorers_mean_before_the_caps():
    values = {c: 0.1 * (i + 1) for i, c in enumerate(IDS)}
    result = aggregate([Component(c, "measured", 1, 1, v) for c, v in values.items()])
    assert F.weighted_score(values, DEFAULT_WEIGHTS) == pytest.approx(result.score_uncapped)


# ── the command ──────────────────────────────────────────────────────────────────────────────────
def test_the_command_writes_a_weights_file_the_scorer_loads_and_a_report(tmp_path, capsys):
    rows, scores = synthetic()
    code, out, err, report = run(tmp_path, capsys, rows, scores)
    assert code == 0 and err == ""
    weights = load_weights(str(tmp_path / "w.json"))              # the scorer's own reader
    assert list(weights) == IDS and set(json.loads((tmp_path / "w.json").read_text())) == set(IDS)
    assert math.fsum(weights[c] for c in FITTED) == pytest.approx(40.0, abs=1e-9)
    assert report["n"] == 20 and report["weights"] == weights
    assert report["fit"]["status"] == "fitted"
    assert aggregate([Component("B1", "measured", 1, 1, 0.5)], weights).weights_custom is False
    assert "proposal for the owner's approval" in out


def test_the_a_and_c1_weights_are_the_design_weights_to_the_bit(tmp_path, capsys):
    rows, scores = synthetic(seed=21)
    run(tmp_path, capsys, rows, scores)
    weights = load_weights(str(tmp_path / "w.json"))
    for c in KEPT:
        assert weights[c] == DEFAULT_WEIGHTS[c]
        assert weights[c].hex() == DEFAULT_WEIGHTS[c].hex()
    assert any(weights[c] != DEFAULT_WEIGHTS[c] for c in FITTED)    # and the others did move


def test_the_report_has_the_numbers_the_brief_asks_for(tmp_path, capsys):
    rows, scores = synthetic(seed=22)
    _, _, _, report = run(tmp_path, capsys, rows, scores)
    assert report["fit_version"] == F.FIT_VERSION and report["scorer_version"] == "DQ-0.3.1"
    assert report["status"] == F.PROPOSAL
    assert report["design_weights"] == dict(DEFAULT_WEIGHTS)
    assert report["fitted_components"] == list(FITTED) and report["kept_at_design"] == list(KEPT)
    assert report["fitted_total"] == 40.0 and (report["n"], report["expected_n"]) == (20, 20)
    assert set(report["fit_map"]) == set(F.FIT_MAP)
    assert all(v["approval"] == "the owner's to approve" for v in report["fit_map"].values())
    for which in ("design", "proposed"):
        for how in ("in_sample", "leave_one_out"):
            assert -1.0 <= report["rho"][which][how]["rho"] <= 1.0
            assert report["rho"][which][how]["n"] == 20
    assert report["rho"]["design"]["in_sample"] == report["rho"]["design"]["leave_one_out"]
    folds = report["rho"]["leave_one_out_folds"]
    assert folds["fitted"] + folds["design_kept"] == 20
    assert report["sessions"]["used"] == 20 and report["warnings"] == []


def test_the_rho_of_the_design_weights_is_the_hand_computed_one(tmp_path, capsys):
    rows, scores = synthetic(seed=23)
    _, _, _, report = run(tmp_path, capsys, rows, scores)
    ratings = analysis.build_ratings(analysis.load_ratings([str(tmp_path / "r.csv")])).sessions
    sids = sorted(scores["sessions"])
    ys = [F.target(ratings[s].items) for s in sids]
    design = [F.weighted_score(scores["sessions"][s]["components"], DEFAULT_WEIGHTS) for s in sids]
    assert report["rho"]["design"]["in_sample"]["rho"] == pytest.approx(
        analysis.spearman(design, ys), abs=1e-6)


def test_the_leave_one_out_rho_scores_each_session_with_weights_fitted_without_it(tmp_path, capsys):
    rows, scores = synthetic(seed=24)
    _, _, _, report = run(tmp_path, capsys, rows, scores)
    ratings = analysis.build_ratings(analysis.load_ratings([str(tmp_path / "r.csv")])).sessions
    sids = sorted(scores["sessions"])
    samples = [F.Sample(F.target(ratings[s].items),
                        tuple(scores["sessions"][s]["components"][c] for c in FITTED),
                        scores["sessions"][s]["components"]) for s in sids]
    out = []
    for i, sample in enumerate(samples):
        fit = F.fit_shares(samples[:i] + samples[i + 1:])
        out.append(F.weighted_score(sample.values, F.full_table(fit)))
    expected = analysis.spearman(out, [s.y for s in samples])
    assert report["rho"]["proposed"]["leave_one_out"]["rho"] == pytest.approx(expected, abs=1e-6)


def test_data_that_the_components_rank_perfectly_gives_a_rho_of_one(tmp_path, capsys):
    rows, scores = synthetic(n=13, seed=25)                   # grades 0..12 twelfths: no ties
    for i, sid in enumerate(sorted(scores["sessions"])):
        scores["sessions"][sid]["components"] = {
            c: (i + 1) / 14 if c in FITTED else 0.5 for c in IDS}
        rows[i] = sess_row(sid, (min(4, i), min(4, max(0, i - 4)), min(4, max(0, i - 8)), 0))
    _, _, _, report = run(tmp_path, capsys, rows, scores)
    assert report["rho"]["design"]["in_sample"]["rho"] == pytest.approx(1.0, abs=1e-9)
    assert report["rho"]["proposed"]["in_sample"]["rho"] == pytest.approx(1.0, abs=1e-9)
    assert report["rho"]["proposed"]["leave_one_out"]["rho"] == pytest.approx(1.0, abs=1e-9)


# ── the freeze rule, the counts and the warnings ─────────────────────────────────────────────────
def test_a_rated_held_out_session_refuses_the_whole_run_and_writes_nothing(tmp_path, capsys):
    rows, scores = synthetic()
    scores["sessions"]["C03"]["side"] = "held_out"
    code, out, err, _ = run(tmp_path, capsys, rows, scores)
    assert code == 2 and out == ""
    assert err == ("error: a rated session is on the held-out side: the fit uses calibration"
                   " only\n")
    assert not (tmp_path / "w.json").exists() and not (tmp_path / "rep.json").exists()


def test_held_out_sessions_that_are_not_rated_are_only_counted(tmp_path, capsys):
    rows, scores = synthetic()
    scores["sessions"]["H00"] = {"score": 0.4, "repo": "h", "side": "held_out",
                                 "components": dict.fromkeys(IDS, 0.5)}
    code, _, _, report = run(tmp_path, capsys, rows, scores)
    assert code == 0 and report["n"] == 20
    assert report["sessions"]["held_out_in_scores_not_rated"] == 1


def test_fewer_than_twenty_sessions_is_flagged_loudly(tmp_path, capsys):
    rows, scores = synthetic(n=12)
    code, out, err, report = run(tmp_path, capsys, rows, scores)
    assert code == 0
    assert "fewer_than_20_calibration_sessions" in report["warnings"]
    assert "warning: fewer_than_20_calibration_sessions\n" in err
    assert "warnings: fewer_than_20_calibration_sessions\n" in out
    assert report["n"] == 12 and report["expected_n"] == 20


def test_twenty_sessions_are_not_flagged(tmp_path, capsys):
    rows, scores = synthetic(n=20, seed=4)
    _, _, err, report = run(tmp_path, capsys, rows, scores)
    assert "fewer_than_20_calibration_sessions" not in report["warnings"]
    assert "fewer_than" not in err


def test_a_weight_that_hits_zero_is_flagged_and_named(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(F, "PRIOR_SESSIONS", 0.0)       # the design prior would keep B2 above zero
    rows, scores = synthetic(seed=26)
    for i, sid in enumerate(sorted(scores["sessions"])):          # B2 runs against the grade
        comps = scores["sessions"][sid]["components"]
        comps["B2"] = 1 - comps["B1"]
        rows[i] = sess_row(sid, (round(4 * comps["B1"]), 2, 2, 0))
    code, _, err, report = run(tmp_path, capsys, rows, scores)
    assert code == 0 and "B2" in report["zero_weights"]
    assert "weight_at_zero" in report["warnings"] and "warning: weight_at_zero\n" in err
    assert report["weights"]["B2"] == 0.0
    load_weights(str(tmp_path / "w.json"))                       # a zero weight is still loadable


def test_a_session_with_a_null_fitted_component_is_left_out_and_counted(tmp_path, capsys):
    rows, scores = synthetic(seed=27)
    scores["sessions"]["C01"]["components"]["B3"] = None
    scores["sessions"]["C02"]["components"]["B3"] = None
    scores["sessions"]["C02"]["components"]["C2"] = None
    del scores["sessions"]["C05"]["components"]["B1"]
    scores["sessions"]["C06"]["components"]["A2"] = None         # not a fitted component: stays in
    code, _, _, report = run(tmp_path, capsys, rows, scores)
    assert code == 0 and report["n"] == 17
    counts = report["sessions"]
    assert counts["left_out_null_component"] == 3 and counts["used"] == 17
    assert counts["null_by_component"] == {"B1": 1, "B2": 0, "B3": 2, "C2": 1}
    assert "sessions_left_out_for_null_components" in report["warnings"]
    assert report["warnings"].count("fewer_than_20_calibration_sessions") == 1


def test_a_rated_session_the_scorer_file_does_not_have_is_left_out_and_counted(tmp_path, capsys):
    rows, scores = synthetic(seed=28)
    rows.append(sess_row("UNKNOWN-7", (1, 2, 3, 4)))
    code, _, _, report = run(tmp_path, capsys, rows, scores)
    assert code == 0 and report["n"] == 20
    assert report["sessions"]["no_scorer_row"] == 1 and report["sessions"]["rated"] == 21


def test_no_rated_calibration_session_is_a_refusal(tmp_path, capsys):
    rows, scores = synthetic()
    code, out, err, _ = run(tmp_path, capsys, [sess_row("UNKNOWN-7", (1, 2, 3, 4))], scores)
    assert code == 2 and err == "error: no rated calibration session is in the scorer's file\n"
    assert not (tmp_path / "w.json").exists()


def test_statement_rerate_and_other_rows_do_not_change_the_fit(tmp_path, capsys):
    rows, scores = synthetic(seed=29)
    run(tmp_path, capsys, rows, scores)
    plain = (tmp_path / "w.json").read_bytes(), (tmp_path / "rep.json").read_bytes()
    again = sess_row("C00", (0, 0, 0, 0))
    again[1] = "session_rerate"
    more = [*rows, ["C00:0", "statement", "b1", "2026-12-10", "2", "SUPPORTED", "n"], again]
    run(tmp_path, capsys, more, scores)
    assert plain == ((tmp_path / "w.json").read_bytes(), (tmp_path / "rep.json").read_bytes())


def test_a_run_is_deterministic_and_the_order_of_the_rows_changes_nothing(tmp_path, capsys):
    rows, scores = synthetic(seed=30)
    run(tmp_path, capsys, rows, scores)
    first = (tmp_path / "w.json").read_bytes(), (tmp_path / "rep.json").read_bytes()
    run(tmp_path, capsys, rows, scores)
    assert first == ((tmp_path / "w.json").read_bytes(), (tmp_path / "rep.json").read_bytes())
    run(tmp_path, capsys, rows[::-1], scores)
    assert first == ((tmp_path / "w.json").read_bytes(), (tmp_path / "rep.json").read_bytes())
    assert (tmp_path / "w.json").read_text().endswith("}\n")
    assert json.loads((tmp_path / "rep.json").read_text()) is not None


# ── refusals that print nothing of the inputs ────────────────────────────────────────────────────
def test_an_output_that_is_an_input_or_the_other_output_is_refused(tmp_path, capsys):
    rows, scores = synthetic()
    args = files(tmp_path, rows, scores)
    scores_text = (tmp_path / "s.json").read_text()
    bad = [*args[:6], "--out", args[1], "--report", args[7]]
    assert F.main(bad) == 2
    assert capsys.readouterr().err == (
        "error: an output file is the same file as an input or as the other output\n")
    assert (tmp_path / "s.json").read_text() == scores_text
    same = [*args[:4], "--out", args[7], "--report", args[7]]
    assert F.main(same) == 2


def test_malformed_inputs_are_refused_with_fixed_words_and_never_echo_a_value(tmp_path, capsys):
    rows, scores = synthetic()
    secret_dir = tmp_path / SECRET
    secret_dir.mkdir()
    rows.append([f"{SECRET}-id", "session", "b1", "2026-12-10", "9", "bad", f"note {SECRET}"])
    code, out, err, _ = run(secret_dir, capsys, rows, scores)
    assert code == 2 and out == ""
    assert SECRET not in err and str(tmp_path) not in err
    assert err.startswith("error: ratings line ")
    (secret_dir / "s.json").write_text("{not json", encoding="utf-8")
    code = F.main(["--scores", str(secret_dir / "s.json"), "--ratings", str(secret_dir / "r.csv"),
                   "--out", str(secret_dir / "w.json"), "--report", str(secret_dir / "x.json")])
    assert code == 2 and "not valid JSON" in capsys.readouterr().err


def test_nothing_of_a_session_or_a_path_reaches_the_report_or_the_screen(tmp_path, capsys):
    rows, scores = synthetic(seed=31)
    scores["sessions"][f"{SECRET}-C00"] = scores["sessions"].pop("C00")
    scores["sessions"][f"{SECRET}-C00"]["repo"] = f"owner/{SECRET}"
    rows[0][0] = f"{SECRET}-C00"
    secret_dir = tmp_path / SECRET
    secret_dir.mkdir()
    code, out, err, _ = run(secret_dir, capsys, rows, scores)
    assert code == 0
    written = [(secret_dir / name).read_text() for name in ("rep.json", "w.json")]
    for text in (out, err, *written):
        assert SECRET not in text and str(tmp_path) not in text


def test_missing_arguments_are_a_usage_error(capsys):
    with pytest.raises(SystemExit) as stop:
        F.main(["--scores", "x"])
    assert stop.value.code == 2
    assert "--ratings" in capsys.readouterr().err


def test_a_failed_write_is_a_refusal_in_fixed_words(tmp_path, capsys):
    rows, scores = synthetic()
    args = files(tmp_path, rows, scores)
    args[args.index("--out") + 1] = str(tmp_path / "missing-dir" / "w.json")
    assert F.main(args) == 2
    assert capsys.readouterr().err == "error: an output file cannot be written\n"

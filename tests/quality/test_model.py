from __future__ import annotations

import json
from pathlib import Path

import pytest

from docugen.quality.model import (CAPS, DEFAULT_WEIGHTS, MIN_EVIDENCE, VERSION, Component, aggregate, load_weights,
                                    wilson_lower)


def measured(cid: str, value: float, k: int = 10, n: int = 10) -> Component:
    return Component(cid, "measured", k, n, value)


def all_good(**over: float) -> list[Component]:
    vals = {cid: 0.95 for cid in DEFAULT_WEIGHTS}
    vals.update(over)
    return [measured(cid, v) for cid, v in vals.items()]


# ── wilson ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_wilson_known_values() -> None:
    assert round(wilson_lower(3, 3), 2) == 0.65          # "3 of 3 reads 0.65"
    assert round(wilson_lower(371, 371), 3) == 0.996     # "371 of 371 reads 0.996"
    assert wilson_lower(0, 10) == 0.0
    assert wilson_lower(10, 10) == pytest.approx(1 / (1 + 1.2816**2 / 10))


def test_wilson_is_monotone_and_inside_zero_one() -> None:
    prev = -1.0
    for k in range(0, 41):
        v = wilson_lower(k, 40)
        assert 0.0 <= v <= 1.0 and v >= prev
        prev = v
    assert wilson_lower(20, 40) < wilson_lower(200, 400) < 0.5   # more evidence, tighter bound


@pytest.mark.parametrize("k, n", [(0, 0), (1, 0), (-1, 5), (6, 5)])
def test_wilson_refuses_a_case_without_data(k: int, n: int) -> None:
    with pytest.raises(ValueError):
        wilson_lower(k, n)


# ── components ───────────────────────────────────────────────────────────────────────────────────────────────
def test_not_measured_and_not_applicable_have_no_value() -> None:
    assert Component.not_measured("A2", "over_limit").value is None
    assert Component.not_applicable("C1").value is None
    with pytest.raises(ValueError):
        Component("A2", "not_measured", 0, 0, 0.0)             # a 0 would read as "bad"
    with pytest.raises(ValueError):
        Component("A2", "not_applicable", 0, 0, 1.0)           # a 1 would read as "good"
    with pytest.raises(ValueError):
        Component("A2", "measured", 3, 5, None)
    with pytest.raises(ValueError):
        Component("A2", "measured", 0, 0, 0.5)
    with pytest.raises(ValueError):
        Component("A2", "guessed", 0, 0, None)


def test_precision_is_not_measured_below_ten_cases_even_when_perfect() -> None:
    nine = Component.precision("A2", 9, 9)
    assert nine.status == "not_measured" and nine.value is None and (nine.k, nine.n) == (9, 9)
    ten = Component.precision("A2", 10, 10)
    assert ten.status == "measured" and ten.value == pytest.approx(wilson_lower(10, 10))


def test_coverage_is_exact_and_not_applicable_when_empty() -> None:
    assert Component.coverage("C2", 2, 4).value == 0.5
    assert Component.coverage("C2", 0, 0).status == "not_applicable"


def test_detail_carries_only_counts_flags_and_short_fixed_words() -> None:
    Component("A2", "not_measured", detail={"files": 3, "ratio": 0.5, "flag": True, "reason": "over_limit"})
    for bad in ({"Text": 1}, {"x": "a statement with spaces in it"}, {"x": "A" * 41}, {"x": float("nan")},
                {"x": [1]}, {"x": None}):
        with pytest.raises(ValueError):
            Component("A2", "not_measured", detail=bad)   # type: ignore[arg-type]


# ── aggregate ────────────────────────────────────────────────────────────────────────────────────────────────
def ten(**over: float | None) -> list[Component]:
    """Every component of DQ-0.3.1: a value, or None for not_measured. The base values are 0.9, 0.8, 0.7 ... in table order."""
    base = dict(zip(DEFAULT_WEIGHTS, (0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 1.0, 0.5), strict=True))
    base.update(over)
    return [Component.not_measured(cid, "x") if v is None else measured(cid, v) for cid, v in base.items()]


TEN_SUM = 0.9 * 5 + 0.8 * 15 + 0.7 * 15 + 0.6 * 10 + 0.5 * 10 + 0.4 * 20 + 0.3 * 5 + 0.2 * 5 + 1.0 * 5 + 0.5 * 10


def test_the_table_is_the_ten_components_in_output_order_and_weighs_100() -> None:
    assert list(DEFAULT_WEIGHTS) == ["A1a", "A1b", "A2", "A3", "A4", "B1", "B2", "B3", "C1", "C2"]
    assert DEFAULT_WEIGHTS["B1"] == 20.0 and DEFAULT_WEIGHTS["A4"] == 10.0 and DEFAULT_WEIGHTS["B2"] == 5.0
    assert sum(DEFAULT_WEIGHTS.values()) == 100.0


def test_weighted_mean_of_measured_components() -> None:
    r = aggregate(ten())
    assert r.version == VERSION == "DQ-0.3.1"
    assert r.score == pytest.approx(TEN_SUM / 100)
    assert r.evidence == 1.0 and r.caps_applied == ()


def test_not_applicable_never_counts_as_zero() -> None:
    comps = [Component.not_applicable(c.id) if c.id in ("B1", "A4") else c for c in ten()]
    r = aggregate(comps)
    rest = TEN_SUM - 0.4 * 20 - 0.5 * 10
    assert r.score == pytest.approx(rest / 70)
    assert r.score > rest / 100                                          # it would be lower if B1 and A4 had been 0
    assert r.evidence == 1.0                                              # nothing applicable is missing


def test_not_measured_never_counts_as_zero_or_one_but_lowers_evidence() -> None:
    r = aggregate(ten(C1=None, B2=None))
    assert r.score == pytest.approx((TEN_SUM - 0.3 * 5 - 1.0 * 5) / 90)
    assert r.evidence == pytest.approx(90 / 100)


def test_evidence_below_point_seven_gives_no_score() -> None:
    r = aggregate(ten(A2=None, B1=None, A4=None))
    assert r.evidence == pytest.approx(55 / 100) and r.evidence < MIN_EVIDENCE
    assert r.score is None and r.score_uncapped is None and r.caps_applied == ()


def test_evidence_of_exactly_point_seven_still_scores() -> None:
    comps = [measured("A1a", 0.9), measured("A1b", 0.8), Component.not_measured("A2", "x"), measured("A3", 0.6),
             Component.not_measured("B3", "x"), Component.not_measured("C1", "x"), measured("C2", 0.5)]
    table = {"A1a": 10.0, "A1b": 20.0, "A2": 10.0, "A3": 10.0, "B3": 10.0, "C1": 10.0, "C2": 30.0}      # weights of 100: 70 measured
    r = aggregate(comps, table)
    assert r.evidence == pytest.approx(0.7) and r.score is not None


def test_nothing_measured_is_no_score() -> None:
    r = aggregate([Component.not_measured(cid, "x") for cid in DEFAULT_WEIGHTS])
    assert r.score is None and r.evidence == 0.0
    r2 = aggregate([Component.not_applicable(cid) for cid in DEFAULT_WEIGHTS])
    assert r2.score is None and r2.evidence == 0.0


def test_a_missing_component_counts_as_not_measured() -> None:
    r = aggregate([measured("A1a", 0.9), measured("A1b", 0.8), measured("A2", 0.7), measured("C1", 1.0)])
    assert r.evidence == pytest.approx(40 / 100)      # the weights of A3, A4, B1, B2, B3 and C2 (60) are applicable and not measured


def test_unknown_or_duplicate_component_is_an_error() -> None:
    with pytest.raises(ValueError):
        aggregate([measured("Z9", 0.5)])
    with pytest.raises(ValueError):
        aggregate([measured("A1a", 0.5), measured("A1a", 0.6)])


def test_cap_on_support_is_a_minimum() -> None:
    r = aggregate(all_good(A1b=0.4))
    assert r.score_uncapped == pytest.approx((0.95 * 85 + 0.4 * 15) / 100)
    assert r.score == 0.5 and r.caps_applied == ("A1<0.5",)


def test_cap_on_identifiers() -> None:
    r = aggregate(all_good(A2=0.65))
    assert r.score == 0.6 and r.caps_applied == ("A2<0.7",)


def test_caps_are_minimums_not_products() -> None:
    r = aggregate(all_good(A1b=0.4, A2=0.65))
    assert r.score == 0.5                      # min(0.5, 0.6); a product would be 0.3
    assert r.caps_applied == ("A1<0.5",)       # only the cap that lowered the score is "applied"


def test_a_cap_does_not_raise_a_low_score() -> None:
    r = aggregate(all_good(**{cid: 0.1 for cid in DEFAULT_WEIGHTS if cid != "A1b"}, A1b=0.4))
    assert r.score == pytest.approx(r.score_uncapped) and r.score < 0.5 and r.caps_applied == ()


def test_no_cap_when_the_capped_component_was_not_measured() -> None:
    r = aggregate([Component.not_measured(c.id, "x") if c.id == "A1b" else c for c in all_good()])
    assert r.score == pytest.approx(0.95) and r.caps_applied == ()
    assert {c.component for c in CAPS} == {"A1b", "A2"}


def test_threshold_values_do_not_trigger_the_caps() -> None:
    r = aggregate(all_good(A1b=0.5, A2=0.7))
    assert r.caps_applied == ()


def test_custom_weights_and_the_flag() -> None:
    w = {cid: 0.0 for cid in DEFAULT_WEIGHTS} | {"A1b": 1.0}
    r = aggregate(all_good(A1b=0.9), w, weights_custom=True)
    assert r.score == pytest.approx(0.9) and r.weights_custom and r.weights["A1b"] == 1.0
    assert aggregate(all_good()).weights_custom is False


def test_to_dict_is_json_with_weights() -> None:
    d = aggregate(all_good()).to_dict()
    json.dumps(d)
    assert d["version"] == "DQ-0.3.1" and [c["id"] for c in d["components"]] == list(DEFAULT_WEIGHTS)  # type: ignore[union-attr]
    assert all("weight" in c for c in d["components"])  # type: ignore[union-attr]


# ── weights file ─────────────────────────────────────────────────────────────────────────────────────────────
def test_weights_file_replaces_the_table(tmp_path: Path) -> None:
    p = tmp_path / "w.json"
    p.write_text(json.dumps({"A1a": 1, "A1b": 2, "A2": 3, "A3": 6, "A4": 8, "B1": 9, "B2": 10, "B3": 7, "C1": 4, "C2": 5}))
    assert load_weights(str(p)) == {"A1a": 1.0, "A1b": 2.0, "A2": 3.0, "A3": 6.0, "A4": 8.0, "B1": 9.0, "B2": 10.0, "B3": 7.0,
                                    "C1": 4.0, "C2": 5.0}
    assert list(load_weights(str(p))) == list(DEFAULT_WEIGHTS)


ALL10 = '"A1a": 1, "A1b": 1, "A2": 1, "A3": 1, "A4": 1, "B1": 1, "B2": 1, "B3": 1, "C1": 1, "C2": 1'


@pytest.mark.parametrize("content", [
    "not json", "[1, 2]", "{}", '{"A1a": 1}',
    '{"A1a": 1, "A1b": 1, "A2": 1, "C1": 1, "C2": 1}',                    # the five ids of DQ-0.1.0
    '{"A1a": 1, "A1b": 1, "A2": 1, "A3": 1, "B3": 1, "C1": 1, "C2": 1}',  # the seven of DQ-0.2.0: A4, B1 and B2 are missing
    '{' + ALL10.replace('"B1": 1, ', "") + '}',                           # B1 is missing
    '{' + ALL10 + ', "Z9": 1}',                                           # an id this version does not have
    '{' + ALL10.replace('"A1a": 1', '"A1a": -1') + '}',
    '{' + ALL10.replace('"A1a": 1', '"A1a": true') + '}',
    '{' + ALL10.replace('"A1a": 1', '"A1a": "5"') + '}',
    '{' + ALL10.replace(": 1", ": 0") + '}',
    '{' + ALL10.replace('"A1a": 1', '"A1a": NaN') + '}',
])
def test_bad_weights_files_are_refused(tmp_path: Path, content: str) -> None:
    p = tmp_path / "w.json"
    p.write_text(content)
    with pytest.raises(ValueError):
        load_weights(str(p))


def test_oversized_weights_file_is_refused(tmp_path: Path) -> None:
    p = tmp_path / "w.json"
    p.write_text(" " * 70000 + "{}")
    with pytest.raises(ValueError):
        load_weights(str(p))

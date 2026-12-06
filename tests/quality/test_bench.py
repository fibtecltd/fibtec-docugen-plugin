"""The benchmark: the exact bound, the rule that decides whether a class meets the owner's bar, the output (counts and ids
only), and the run end to end on the slice 1 fixture."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from docugen.quality import bench
from docugen.quality.bench import ClassRow, binom_cdf, binom_upper, max_misses_allowed, run_planted
from docugen.quality.planted import CLASSES, CLASS_BY_KEY, REASONS
from tests.quality.test_planted import bulk, scratch, tree_hash
from tests.quality.util import FIXTURE_DOCS, FIXTURE_SOURCE, REPO, numbered_source, write_tree


# ── binom_upper: the exact one-sided Clopper-Pearson bound ───────────────────────────────────────────────────
@pytest.mark.parametrize("misses, n, expected", [(0, 30, 0.0950), (1, 30, 0.1486), (2, 30, 0.1953), (3, 30, 0.2386)])
def test_known_values_of_the_upper_bound(misses: int, n: int, expected: float) -> None:
    assert round(binom_upper(misses, n), 4) == expected


def test_zero_misses_has_the_closed_form() -> None:
    for n in (1, 10, 29, 30, 60, 300):
        assert binom_upper(0, n) == pytest.approx(1 - 0.05 ** (1 / n), abs=1e-12)
    assert binom_upper(0, 1) == pytest.approx(0.95)


@pytest.mark.parametrize("misses, n", [(0, 30), (1, 30), (2, 30), (0, 60), (1, 60), (5, 200), (12, 40), (0, 1), (1, 2)])
def test_the_cdf_at_the_bound_is_the_tail_probability(misses: int, n: int) -> None:
    """The bound is the p where P(X <= misses) = 0.05: checked against the CDF, not against a table."""
    assert binom_cdf(misses, n, binom_upper(misses, n)) == pytest.approx(0.05, abs=1e-9)
    assert binom_cdf(misses, n, binom_upper(misses, n, 0.90)) == pytest.approx(0.10, abs=1e-9)


def test_the_bound_grows_with_misses_and_shrinks_with_plants() -> None:
    assert [binom_upper(k, 30) for k in range(0, 31)] == sorted(binom_upper(k, 30) for k in range(0, 31))
    assert binom_upper(1, 100) < binom_upper(1, 30) < binom_upper(1, 10)
    assert binom_upper(30, 30) == 1.0 and binom_upper(5, 5) == 1.0


def test_the_bound_refuses_what_is_not_a_rate() -> None:
    for args in ((0, 0), (-1, 10), (11, 10)):
        with pytest.raises(ValueError):
            binom_upper(*args)
    for conf in (0.0, 1.0, 1.5):
        with pytest.raises(ValueError):
            binom_upper(1, 10, conf)


def test_the_cdf_is_a_probability_also_for_large_n() -> None:
    assert binom_cdf(600, 2000, 0.3) == pytest.approx(0.5, abs=0.06)       # terms of ~1e550: summed in log space
    assert 0.0 < binom_upper(3, 5000) < 0.002
    assert (binom_cdf(5, 10, 0.0), binom_cdf(5, 10, 1.0), binom_cdf(-1, 10, 0.5), binom_cdf(10, 10, 0.5)) == (1.0, 0.0, 0.0, 1.0)
    assert math.isclose(binom_cdf(0, 30, 0.5), 0.5 ** 30)


# ── when a class meets the owner's bar ───────────────────────────────────────────────────────────────────────
def row(planted: int, detected: int, key: str = "wrong-identifier", sites: int = 99) -> ClassRow:
    return ClassRow(CLASS_BY_KEY[key], sites=sites, planted=planted, detected=detected)


def test_zero_misses_in_thirty_meets_and_one_miss_in_thirty_does_not() -> None:
    assert row(30, 30).meets and row(30, 30).upper_bound < 0.10
    assert not row(30, 29).meets and row(30, 29).upper_bound == pytest.approx(0.1486, abs=1e-4)


def test_fewer_than_thirty_plants_never_meets_even_with_no_miss() -> None:
    r = row(29, 29)
    assert r.upper_bound < 0.10 and not r.meets             # 0 in 29 is under 10% on its own: the floor is what fails it
    assert not row(0, 0).meets and row(0, 0).upper_bound is None and row(0, 0).to_dict()["miss_rate"] is None


def test_more_plants_allow_the_bound_to_hold_with_a_miss() -> None:
    r = row(80, 79)
    assert r.upper_bound < 0.10 and r.meets


def test_the_rule_is_the_one_in_the_protocol() -> None:
    assert (bench.MIN_PLANTED, bench.MAX_MISS_BOUND, bench.CONFIDENCE) == (30, 0.10, 0.95)


# ── a run ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_run_on_a_tree_with_enough_sites_meets_for_the_classes_the_scorer_sees(tmp_path: Path) -> None:
    docs, src = bulk(tmp_path)
    before = (tree_hash(docs), tree_hash(src))
    res = run_planted(str(docs), str(src), per_class=30, seed=4, tmp_root=scratch(tmp_path))
    by = {r.cls.key: r for r in res.rows}
    assert [r.cls.key for r in res.rows] == [c.key for c in CLASSES] and res.seed == 4
    for key in ("wrong-identifier", "wrong-number", "invented-file", "shifted-range-in", "shifted-range-out"):
        r = by[key]
        assert (r.planted, r.detected, r.missed, r.meets) == (30, 30, 0, True), key
    assert by["wrong-identifier"].moved == {"A1b": 30, "A2": 30}
    # fewer places than 30: the class says so and cannot meet, however many are detected
    for key, sites in (("broken-link", 24), ("removed-definition", 12)):
        r = by[key]
        assert r.sites == sites and r.planted == sites and r.detected == sites and not r.meets, key
        assert r.to_dict()["sites_below_min"] is True
    # the classes the scorer cannot see by design
    for key in ("negated-sentence", "diagram-swapped-edge"):
        r = by[key]
        assert r.cls.limit and r.cls.expected == () and r.detected == 0 and r.missed == r.planted and not r.meets
        assert r.overall_fell == 0 and r.moved == {}
    assert by["negated-sentence"].planted == 30 and by["diagram-swapped-edge"].planted == 7
    # a renamed node is read by A3, but these two diagrams name no identifier-shaped label, so A3 is not measured before the
    # plant (too few cases): the one site that is not a handle (``Client``) is a miss, and the table says why
    r9 = by["diagram-renamed-node"]
    assert r9.cls.limit is None and r9.cls.expected == ("A3",) and r9.expected_baseline == {"A3": "not_measured"}
    assert (r9.candidates, r9.sites, r9.planted, r9.detected) == (6, 1, 1, 0) and r9.excluded == {"handle_only": 5}
    assert (tree_hash(docs), tree_hash(src)) == before
    assert list((tmp_path / "scratch").iterdir()) == []


def test_a_run_reports_a_miss_when_the_expected_component_cannot_move(tmp_path: Path) -> None:
    """The slice 1 fixture: A2 is an existence check, so a definition that is still used elsewhere is not seen to go."""
    res = run_planted(str(FIXTURE_DOCS), str(FIXTURE_SOURCE), per_class=30, seed=1, tmp_root=scratch(tmp_path))
    r = {x.cls.key: x for x in res.rows}["removed-definition"]
    assert r.variants["def-gone"]["planted"] == r.variants["def-gone"]["detected"] > 0
    for name in ("def-residual", "route-key"):
        assert r.variants[name]["planted"] > 0 and r.variants[name]["detected"] == 0
    assert r.detected == r.variants["def-gone"]["detected"] and r.missed > 0 and not r.meets


def test_the_slice_one_fixture_end_to_end(tmp_path: Path) -> None:
    before = (tree_hash(FIXTURE_DOCS), tree_hash(FIXTURE_SOURCE))
    res = run_planted(str(FIXTURE_DOCS), str(FIXTURE_SOURCE), per_class=30, seed=9, tmp_root=scratch(tmp_path))
    by = {r.cls.key: r for r in res.rows}
    assert res.baseline["score"] is not None and res.scorer_version == "DQ-0.3.1"
    one = by["wrong-identifier"]
    assert (one.sites, one.planted, one.detected, one.meets) == (30, 30, 30, True)
    assert by["shifted-range-in"].sites == 0 and by["shifted-range-in"].upper_bound is None     # the fixture's files are short
    assert all(by[k].planted == by[k].sites for k in ("wrong-number", "invented-file", "shifted-range-out", "broken-link"))
    assert all(by[k].detected == by[k].planted for k in ("wrong-number", "invented-file", "shifted-range-out", "broken-link"))
    assert by["negated-sentence"].planted == 6 and by["negated-sentence"].overall_fell == 0
    assert (tree_hash(FIXTURE_DOCS), tree_hash(FIXTURE_SOURCE)) == before            # the repository's own fixtures are untouched
    assert list((tmp_path / "scratch").iterdir()) == []


def test_classes_can_be_selected_by_number_or_name_and_unknown_ones_are_refused(tmp_path: Path) -> None:
    docs, src = bulk(tmp_path)
    res = run_planted(str(docs), str(src), per_class=2, classes=["3", "wrong-number"], tmp_root=scratch(tmp_path))
    assert [r.cls.key for r in res.rows] == ["wrong-number", "invented-file"]
    with pytest.raises(ValueError):
        run_planted(str(docs), str(src), classes=["12"])
    with pytest.raises(ValueError):
        run_planted(str(docs), str(src), per_class=0)


def test_documents_with_nothing_to_plant_give_empty_rows_and_no_crash(tmp_path: Path) -> None:
    docs = write_tree(tmp_path / "docs", {"d.md": "# T\n\nOne short line.\n"})
    src = write_tree(tmp_path / "src", numbered_source("a.py", 5))
    res = run_planted(str(docs), str(src), tmp_root=scratch(tmp_path))
    assert all(r.planted == 0 and r.sites == 0 and not r.meets and r.upper_bound is None for r in res.rows)
    text = bench.format_text(res)
    assert "0 sites, fewer than 30: cannot meet" in text


def test_a_component_that_was_not_measured_before_is_said_so(tmp_path: Path) -> None:
    """Twelve links make C1 measurable; here there are too few, so every broken link is a miss and the output says why."""
    docs = write_tree(tmp_path / "docs", {"d.md": "# T\n\nSee [the index](index.md) for the list of parts.\n", "index.md": "# I\n"})
    src = write_tree(tmp_path / "src", numbered_source("a.py", 5))
    res = run_planted(str(docs), str(src), classes=["6"], tmp_root=scratch(tmp_path))
    r = res.rows[0]
    assert r.planted == 1 and r.detected == 0 and r.expected_baseline == {"C1": "not_measured"}
    assert "expected component not measured before the plant: C1" in bench.format_text(res)


# ── the output carries counts and ids, never text ────────────────────────────────────────────────────────────
MARKERS = ("zorblax", "quuxfrob", "wibblesnatch", "Frobnicate", "4711")


def marker_tree(tmp_path: Path) -> tuple[Path, Path]:
    src = {"zorblax/quuxfrob.py": "".join(f"def zorblax_handler_{i}(x):\n    return {4711 + i}\n" for i in range(12)),
           "openapi.yaml": "paths:\n  /v1/zorblax/{id}:\n    get: {}\n"}
    docs = {
        "wibblesnatch.md": "# Wibblesnatch\n\n" + "\n\n".join(
            f"The function `zorblax_handler_{i}` returns {4711 + i} and is the wibblesnatch step (zorblax/quuxfrob.py:{2 * i + 1}-{2 * i + 2})."
            for i in range(12)) + "\n\nThe route `GET /zorblax/{id}` is the wibblesnatch entry. See [zorblax](zorblax-notes.md) and [more](wibblesnatch.md#wibblesnatch).\n",
        "zorblax-notes.md": "# Notes\n",
        "diagrams/zorblax.mmd": "flowchart TD\n    Frobnicate --> QuuxFrobnicator\n    QuuxFrobnicator --> Frobnicate\n",
    }
    return write_tree(tmp_path / "zorblax-docs", docs), write_tree(tmp_path / "zorblax-src", src)


def test_nothing_of_the_trees_reaches_the_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = marker_tree(tmp_path)
    for flag in ([], ["--json"]):
        assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "30", "--seed", "5", *flag]) == 0
        out = capsys.readouterr()
        for m in MARKERS:
            assert m.lower() not in (out.out + out.err).lower(), (flag, m)
        assert "planted-error benchmark" in out.out or json.loads(out.out)["seed"] == 5
    assert bench.main(["planted", "--docs", str(tmp_path / "zorblax-gone"), "--source", str(src)]) == 2
    err = capsys.readouterr().err
    assert err == "docugen.quality.bench: ScoreInputError\n"                       # the exception class, not the path


def test_every_string_in_the_json_is_a_fixed_word(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = bulk(tmp_path)
    assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "3", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    values = {c.key for c in CLASSES} | {x for c in CLASSES for x in c.expected} | {c.limit for c in CLASSES if c.limit}
    values |= set(REASONS)                                          # the reason words are keys of "excluded" and "not_eligible"
    values |= {"A1a", "A1b", "A2", "A3", "A4", "B1", "B2", "B3", "C1", "C2", "measured", "not_measured", "not_applicable", "absent",
               "docugen.quality.bench planted", "DQP-0.4.0", "DQ-0.3.1", "node_read", "node_plain", "unclassified",
               "snake", "camel", "env", "word", "integer", "cited-path", "named-path", "forward", "backward", "beyond-end",
               "target", "anchor", "def-gone", "def-residual", "route-key", "negation", "node", "edge", "py-route", "py-cli",
               "openapi-path"}
    schema = {"tool", "version", "scorer_version", "seed", "per_class", "min_planted", "max_miss_bound", "confidence",
              "baseline", "classes", "score", "evidence", "components", "status", "k", "n", "value", "number", "class",
              "expected", "variant_expected", "limit", "sites", "sites_below_min", "planted", "rejected", "detected", "missed", "miss_rate",
              "upper_bound", "meets", "overall_fell", "moved", "turned_not_measured", "variants", "expected_baseline",
              "candidates", "excluded", "max_misses_allowed", "population", "statements", "cited", "testable",
              "fully_supported", "eligible_hosts", "not_eligible", "documents", "documents_skipped", "diagram_sources",
              "diagram_sources_skipped"}

    def walk(x: object, vals: list[str], keys: list[str]) -> None:
        if isinstance(x, str):
            vals.append(x)
        elif isinstance(x, dict):
            for k, v in x.items():
                keys.append(k)
                walk(v, vals, keys)
        elif isinstance(x, list):
            for v in x:
                walk(v, vals, keys)

    vals: list[str] = []
    keys: list[str] = []
    walk(data, vals, keys)
    assert set(vals) <= values, set(vals) - values
    assert set(keys) <= schema | values, set(keys) - schema - values              # keys are schema words, class keys, ids, variants
    assert data["seed"] == 0 and data["per_class"] == 3 and data["scorer_version"] == "DQ-0.3.1"
    assert {row_["class"] for row_ in data["classes"]} == {c.key for c in CLASSES}
    assert data["baseline"]["components"]["A1b"]["status"] == "measured"


def test_the_text_output_prints_the_seed_the_table_and_the_limits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = bulk(tmp_path)
    assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "30", "--seed", "21"]) == 0
    text = capsys.readouterr().out
    assert "seed 21" in text and "per-class 30" in text and "DQP-0.4.0" in text and "scorer DQ-0.3.1" in text
    assert "limit (token_scorer)" in text and "limit (no_component)" in text
    assert "24 sites, fewer than 30: cannot meet" in text                              # the links
    assert text.count("\n") > 12 and "wrong-identifier" in text and "meets" in text


def test_a_bad_per_class_or_a_missing_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["planted", "--docs", "a", "--source", "b", "--per-class", "0"], ["planted", "--docs", "a"], []):
        with pytest.raises(SystemExit) as ei:
            bench.main(argv)
        assert ei.value.code == 2
    capsys.readouterr()


# ── as a command, and the same on every run ──────────────────────────────────────────────────────────────────
def run_cli(args: list[str], hashseed: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO), "PYTHONHASHSEED": hashseed}
    return subprocess.run([sys.executable, "-P", "-m", "docugen.quality.bench", "planted", *args],
                          capture_output=True, text=True, env=env, cwd=cwd, check=False)


def test_the_command_gives_the_same_answer_whatever_the_hash_seed(tmp_path: Path) -> None:
    docs, src = bulk(tmp_path)
    hostile = tmp_path / "cwd"
    hostile.mkdir()
    (hostile / "json.py").write_text("raise SystemExit('shadowed')\n")                  # -P keeps the working directory off sys.path
    args = ["--docs", str(docs), "--source", str(src), "--per-class", "6", "--seed", "13", "--json"]
    a = run_cli(args, "1", hostile)
    b = run_cli(args, "987", hostile)
    assert a.returncode == 0 and b.returncode == 0, a.stderr + b.stderr
    assert a.stdout == b.stdout and json.loads(a.stdout)["seed"] == 13
    c = run_cli(args[:-3] + ["--seed", "14", "--json"], "1", hostile)
    assert c.returncode == 0 and c.stdout != a.stdout and json.loads(c.stdout)["seed"] == 14
    bad = run_cli(["--docs", str(tmp_path / "gone"), "--source", str(src)], "1", hostile)
    assert bad.returncode == 2 and bad.stdout == ""


def test_the_same_seed_gives_the_same_result_in_one_process(tmp_path: Path) -> None:
    docs, src = bulk(tmp_path)
    a = run_planted(str(docs), str(src), per_class=5, seed=2, tmp_root=scratch(tmp_path)).to_dict()
    b = run_planted(str(docs), str(src), per_class=5, seed=2, tmp_root=scratch(tmp_path)).to_dict()
    c = run_planted(str(docs), str(src), per_class=5, seed=3, tmp_root=scratch(tmp_path)).to_dict()
    assert a == b and a["seed"] == 2 and c["seed"] == 3


# ── max_misses_allowed ───────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("n, k", [(30, 0), (50, 1), (60, 1), (80, 3), (100, 4), (150, 8)])
def test_max_misses_allowed_known_values(n: int, k: int) -> None:
    """Computed independently by the coordinator, before this function was written."""
    assert max_misses_allowed(n) == k


def test_max_misses_allowed_is_the_edge_of_the_bound() -> None:
    for n in list(range(1, 201)) + [300, 500]:
        k = max_misses_allowed(n)
        if k is None:
            assert binom_upper(0, n) > 0.10
            continue
        assert binom_upper(k, n) <= 0.10 and (k == n or binom_upper(k + 1, n) > 0.10), n
    # 0 misses gives 1 - 0.05 ** (1 / n): 11.7% at 24, 10.2% at 28, 9.8% at 29
    assert max_misses_allowed(10) is None and max_misses_allowed(24) is None and max_misses_allowed(28) is None
    assert max_misses_allowed(29) == 0
    assert max_misses_allowed(30, limit=0.20) == 2                       # (2, 30) is 0.1953 and (3, 30) is 0.2386
    with pytest.raises(ValueError):
        max_misses_allowed(0)


def test_a_row_meets_exactly_when_its_misses_are_within_max_misses_allowed() -> None:
    for n in (30, 31, 45, 60, 100, 150):
        k = max_misses_allowed(n)
        assert k is not None
        assert row(n, n - k).meets and not row(n, n - k - 1).meets, n
    assert not row(29, 29).meets and max_misses_allowed(29) == 0            # the 30-plant floor, not the bound, fails it


def test_the_text_says_how_many_misses_the_chosen_per_class_allows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = bulk(tmp_path)
    for per_class, line in ((30, "per-class 30: meets needs <= 0 misses (and >= 30 plants)"),
                            (60, "per-class 60: meets needs <= 1 misses (and >= 30 plants)"),
                            (10, "per-class 10: below the floor of 30 plants, so no class can meet")):
        assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", str(per_class),
                           "--seed", "1"]) == 0
        assert line in capsys.readouterr().out
    assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "30", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["max_misses_allowed"] == 0
    assert all(r["max_misses_allowed"] == (max_misses_allowed(r["planted"]) if r["planted"] else None) for r in data["classes"])


# ── what the table does not show by itself: candidates, exclusions, the statement population ─────────────────
def run_text(docs: Path, src: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "30", "--seed", "1", *flags]) == 0
    return capsys.readouterr().out


def test_the_json_carries_candidates_exclusions_and_the_population(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for docs, src in (bulk(tmp_path / "a"), (FIXTURE_DOCS, FIXTURE_SOURCE)):
        data = json.loads(run_text(docs, src, capsys, "--json"))
        for r in data["classes"]:
            assert r["sites"] + sum(r["excluded"].values()) == r["candidates"], r["class"]
            assert set(r["excluded"]) <= set(REASONS) and all(n > 0 for n in r["excluded"].values())
        pop = data["population"]
        assert pop["statements"] == pop["eligible_hosts"] + sum(pop["not_eligible"].values())
        assert set(pop["not_eligible"]) == {"uncited", "untestable", "unverifiable", "baseline_not_full", "multi_line"}
        assert data["baseline"]["components"]["A1b"]["n"] == pop["testable"]


def test_the_text_prints_the_population_once_above_the_table_and_an_excluded_line_per_class(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = bulk(tmp_path)
    text = run_text(docs, src, capsys)
    sentence = "Plants go only into statements the scorer judges fully supported, so the table measures detection on those."
    assert text.count(sentence) == 1 and text.index(sentence) < text.index(" #  class")
    # d.md: 60 cited statements; index.md: 12 list items and 12 helper sentences, none cited
    assert text.index("statements 84: cited 60, testable 60, fully supported at baseline 60, eligible hosts 60") < text.index(sentence)
    assert "not eligible: uncited 24, untestable 0, unverifiable 0, baseline_not_full 0, multi_line 0" in text
    header = next(ln for ln in text.split("\n") if ln.startswith(" #  class"))
    assert " cand " in header and " sites " in header
    excluded = [ln for ln in text.split("\n") if ": excluded: " in ln]
    assert len(excluded) == len(CLASSES) == 11 and [ln.split()[1] for ln in excluded] == [c.key + ":" for c in CLASSES]
    # one line per class, from the trees: the 12 helper names, the two numbers (10 and 11) in the list items, all 24 statements
    assert "wrong-identifier: excluded: uncited 12\n" in text and "wrong-number: excluded: uncited 2\n" in text
    assert "negated-sentence: excluded: uncited 24\n" in text and "shifted-range-out: excluded: none\n" in text
    for ln in excluded:                                              # fixed words and counts only
        assert all(w.rstrip(",") in set(REASONS) or w.rstrip(",").isdigit() for w in ln.split(": excluded: ")[1].split()
                   if w != "none"), ln


def test_nothing_about_the_trees_reaches_the_new_lines(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = marker_tree(tmp_path)
    for flags in ((), ("--json",)):
        out = run_text(docs, src, capsys, *flags)
        for m in MARKERS:
            assert m.lower() not in out.lower(), (flags, m)


# ══════════════════════════════════════════════════════════════════════════════════════════════════
# DQP-0.4.0: P1 to P4, and planting split from scoring (rating protocol section 5 and section 7,
# steps 6 and 7)
# ══════════════════════════════════════════════════════════════════════════════════════════════════
import hashlib  # noqa: E402

from docugen.quality import planted as P  # noqa: E402
from docugen.quality.planted import ALL_CLASSES, PlantError  # noqa: E402
from tests.quality.test_planted import spot_tree  # noqa: E402

# the package re-exports the function under the module's name
score_module = sys.modules["docugen.quality.score"]


def run_cli_step(
    step: str, args: list[str], hashseed: str, cwd: Path
) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO), "PYTHONHASHSEED": hashseed}
    return subprocess.run(
        [sys.executable, "-P", "-m", "docugen.quality.bench", step, *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        check=False,
    )


# ── the bound for no misses, and the line that reports it ─────────────────────────────────────────
def test_the_bound_for_no_misses_is_one_minus_a_twentieth_to_the_one_over_n() -> None:
    assert (
        bench.zero_miss_bound(30) == 1 - 0.05 ** (1 / 30)
        and round(bench.zero_miss_bound(30), 4) == 0.0950
    )
    for n in (1, 7, 29, 30, 60, 300):
        assert bench.zero_miss_bound(n) == pytest.approx(binom_upper(0, n), abs=1e-12)
        assert bench.miss_bound(0, n) == bench.zero_miss_bound(n)
    assert round(bench.miss_bound(1, 30), 4) == 0.1486 and bench.miss_bound(1, 30) == binom_upper(
        1, 30
    )
    with pytest.raises(ValueError):
        bench.zero_miss_bound(0)


def test_the_miss_report_gives_k_n_and_the_bound_per_class_and_says_what_it_is_not() -> None:
    rows = [
        row(30, 30),
        row(30, 29),
        row(0, 0, "wrong-number", sites=0),
        ClassRow(CLASS_BY_KEY["negated-sentence"], sites=40, planted=30, detected=0),
        ClassRow(P.ALL_BY_KEY["clause-same-file"], sites=12, planted=12, detected=12),
    ]
    lines = bench.miss_lines(rows)
    assert lines[0] == " 1  wrong-identifier: k=0 n=30  bound95=0.0950  meets"
    assert lines[1] == " 1  wrong-identifier: k=1 n=30  bound95=0.1486  does not meet"
    assert lines[2] == " 2  wrong-number: k=0 n=0  no plants  sites < 30 (0 sites): cannot meet"
    assert (
        lines[3] == " 8  negated-sentence: k=30 n=30  bound95=1.0000  known blind spot: not a gate"
    )
    assert (
        lines[4]
        == "P1  clause-same-file: k=0 n=12  bound95=0.2209  sites < 30 (12 sites): cannot meet"
    )


# ── choosing classes ──────────────────────────────────────────────────────────────────────────────
def test_classes_are_chosen_by_key_number_or_protocol_id() -> None:
    sel = bench._select
    # the old default: eleven
    assert [c.key for c in sel(None)] == [c.key for c in CLASSES]
    assert [c.label for c in sel(None, ALL_CLASSES)] == [c.label for c in ALL_CLASSES]
    assert [c.label for c in sel(["all"])] == [c.label for c in ALL_CLASSES]
    # table order, id case ignored
    assert [c.label for c in sel(["p3", "P1", "wrong-number"])] == ["2", "P1", "P3"]
    # one class by two names is one class
    assert [c.label for c in sel(["3", "invented-file"])] == ["3"]
    for bad in (["12"], ["P5"], ["15"], ["spot"], [""]):
        with pytest.raises(ValueError):
            sel(bad)


# ── the plant step ────────────────────────────────────────────────────────────────────────────────
def planted_out(
    tmp_path: Path, name: str = "out", **kw: object
) -> tuple[Path, Path, Path, bench.PlantRun]:
    docs, src = spot_tree(tmp_path)
    out = tmp_path / name
    # type: ignore[arg-type]
    run = bench.run_plant_step(str(docs), str(src), str(out), **kw)
    return docs, src, out, run


def test_plant_writes_only_the_changed_files_and_a_sorted_manifest(tmp_path: Path) -> None:
    docs, src = spot_tree(tmp_path)
    before = (tree_hash(docs), tree_hash(src))
    out = tmp_path / "out"
    run = bench.run_plant_step(str(docs), str(src), str(out), per_class=6, seed=4)
    raw = (out / "manifest.json").read_bytes()
    man = json.loads(raw)
    assert run.sha256 == hashlib.sha256(raw).hexdigest() and run.path == str(
        (out / "manifest.json").resolve()
    )
    assert (man["tool"], man["version"], man["seed"], man["per_class"]) == (
        "docugen.quality.planted",
        "DQP-0.4.0",
        4,
        6,
    )
    # every class, in table order
    assert [c["class"] for c in man["classes"]] == [c.key for c in ALL_CLASSES]
    assert [c["id"] for c in man["classes"]] == [c.label for c in ALL_CLASSES]
    plants = man["plants"]
    order = {c.key: i for i, c in enumerate(ALL_CLASSES)}
    assert plants == sorted(plants, key=lambda p: (order[p["class"]], p["id"])) and len(plants) > 40
    assert {k for p in plants for k in p} == {
        "id",
        "class",
        "variant",
        "target",
        "path",
        "line",
        "seed",
        "edits",
        "files",
    }
    assert {p["seed"] for p in plants} == {4}
    written = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()}
    listed = {f"plants/{p['id']}/{f['target']}/{f['path']}" for p in plants for f in p["files"]}
    # nothing else, no whole tree
    assert written == listed | {"manifest.json"}
    for p in plants:
        for f in p["files"]:
            copy = (out / "plants" / p["id"] / f["target"] / f["path"]).read_bytes()
            root = docs if f["target"] == "docs" else src
            assert hashlib.sha256(copy).hexdigest() == f["after_sha256"] != f["before_sha256"]
            assert hashlib.sha256((root / f["path"]).read_bytes()).hexdigest() == f["before_sha256"]
        # the manifest names the changed line
        if p["target"] == "docs" and p["edits"] == 1:
            (copy_file,) = p["files"]
            old = (docs / copy_file["path"]).read_text().split("\n")
            new = (out / "plants" / p["id"] / "docs" / copy_file["path"]).read_text().split("\n")
            assert [i + 1 for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b] == [
                p["line"]
            ], p["id"]
    assert (tree_hash(docs), tree_hash(src)) == before


def test_the_manifest_says_when_a_class_has_fewer_than_thirty_sites(tmp_path: Path) -> None:
    _docs, _src, out, _run = planted_out(tmp_path, per_class=30, seed=1)
    man = json.loads((out / "manifest.json").read_text())
    by = {c["class"]: c for c in man["classes"]}
    assert (
        by["clause-same-file"]["sites"] == 24 and by["clause-same-file"]["sites_below_min"] is True
    )
    assert by["clause-same-file"]["planted"] == 24 and by["clause-same-file"]["id"] == "P1"
    assert all(c["sites_below_min"] == (c["sites"] < 30) for c in man["classes"])
    assert (
        by["negated-sentence"]["limit"] == "token_scorer"
        and by["condition-dropped"]["limit"] == "token_scorer"
    )
    assert (
        man["min_sites"] == 30
        and man["population"]["statements"] > 0
        and man["trees"]["docs"]["files"] == 1
    )


def test_plant_is_the_same_byte_for_byte_for_a_seed_and_two_trees(tmp_path: Path) -> None:
    docs, src = spot_tree(tmp_path)
    runs = [
        bench.run_plant_step(str(docs), str(src), str(tmp_path / f"o{i}"), per_class=8, seed=9)
        for i in range(2)
    ]
    other = bench.run_plant_step(str(docs), str(src), str(tmp_path / "o2"), per_class=8, seed=10)
    assert runs[0].sha256 == runs[1].sha256 != other.sha256
    assert tree_hash(tmp_path / "o0") == tree_hash(tmp_path / "o1") != tree_hash(tmp_path / "o2")
    # a second copy of the same two trees, somewhere else: the same manifest (no path of the machine
    # is in it)
    import shutil

    shutil.copytree(docs, tmp_path / "again" / "docs")
    shutil.copytree(src, tmp_path / "again" / "src")
    run3 = bench.run_plant_step(
        str(tmp_path / "again" / "docs"),
        str(tmp_path / "again" / "src"),
        str(tmp_path / "o3"),
        per_class=8,
        seed=9,
    )
    assert run3.sha256 == runs[0].sha256 and tree_hash(tmp_path / "o3") == tree_hash(
        tmp_path / "o0"
    )


def test_plant_gives_the_same_manifest_whatever_the_hash_seed(tmp_path: Path) -> None:
    docs, src = spot_tree(tmp_path)
    hostile = tmp_path / "cwd"
    hostile.mkdir()
    (hostile / "json.py").write_text("raise SystemExit('shadowed')\n")
    shas = []
    for i, hashseed in enumerate(("1", "987", "31337")):
        args = [
            "--docs",
            str(docs),
            "--source",
            str(src),
            "--out",
            str(tmp_path / f"h{i}"),
            "--per-class",
            "10",
            "--seed",
            "13",
            "--json",
        ]
        r = run_cli_step("plant", args, hashseed, hostile)
        assert r.returncode == 0, r.stderr
        shas.append(json.loads(r.stdout)["manifest_sha256"])
    assert len(set(shas)) == 1 and tree_hash(tmp_path / "h0") == tree_hash(
        tmp_path / "h1"
    ) == tree_hash(tmp_path / "h2")


def test_plant_never_calls_the_scorer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise AssertionError("the scorer was called by the plant step")

    docs, src = spot_tree(tmp_path)
    monkeypatch.setattr(P, "run_scorer", boom)
    monkeypatch.setattr(bench, "score", boom)
    monkeypatch.setattr(score_module, "score", boom)
    run = bench.run_plant_step(str(docs), str(src), str(tmp_path / "out"), per_class=5, seed=2)
    # type: ignore[arg-type]
    assert run.sha256 and len(run.manifest["plants"]) > 20
    assert (
        bench.main(
            ["plant", "--docs", str(docs), "--source", str(src), "--out", str(tmp_path / "out2")]
        )
        == 0
    )
    assert "manifest.json sha256 " in capsys.readouterr().out
    # and the patch does bite
    with pytest.raises(AssertionError):
        bench.run_score_step(run.path, str(docs), str(src))


def test_plant_refuses_an_output_that_is_not_empty_or_lies_inside_an_input(tmp_path: Path) -> None:
    docs, src = spot_tree(tmp_path)
    before = (tree_hash(docs), tree_hash(src))
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("keep\n")
    for out, word in (
        (busy, "out_not_empty"),
        (docs / "out", "out_inside_input"),
        (src, "out_inside_input"),
        (src / "sub" / "out", "out_inside_input"),
        (tmp_path / "docs", "out_inside_input"),
    ):
        with pytest.raises(PlantError, match=word):
            bench.run_plant_step(str(docs), str(src), str(out), per_class=2)
    assert (busy / "keep.txt").read_text() == "keep\n" and [p.name for p in busy.iterdir()] == [
        "keep.txt"
    ]
    assert (tree_hash(docs), tree_hash(src)) == before
    empty = tmp_path / "empty"
    empty.mkdir()
    # an empty directory is fine
    bench.run_plant_step(str(docs), str(src), str(empty), per_class=2)
    assert (empty / "manifest.json").is_file()


def test_plant_can_be_limited_to_some_classes(tmp_path: Path) -> None:
    _d, _s, out, run = planted_out(tmp_path, per_class=3, classes=["P1", "p3", "wrong-number"])
    man = json.loads((out / "manifest.json").read_text())
    assert [c["id"] for c in man["classes"]] == ["2", "P1", "P3"]
    assert {p["class"] for p in man["plants"]} == {
        "wrong-number",
        "clause-same-file",
        "range-on-heading",
    }
    assert run.to_dict()["classes"] == [
        {
            k: c[k]
            for k in (
                "number",
                "id",
                "class",
                "candidates",
                "sites",
                "sites_below_min",
                "planted",
                "rejected",
            )
        }
        for c in man["classes"]
    ]
    with pytest.raises(ValueError):
        bench.run_plant_step(
            str(tmp_path / "docs"), str(tmp_path / "src"), str(tmp_path / "x"), classes=["P9"]
        )


# ── the score step ────────────────────────────────────────────────────────────────────────────────
def test_score_reads_the_manifest_and_the_copies_and_judges_every_plant(tmp_path: Path) -> None:
    docs, src, out, run = planted_out(tmp_path, per_class=30, seed=3)
    before = (tree_hash(docs), tree_hash(src), tree_hash(out))
    scored = bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    by = {r.cls.key: r for r in scored.result.rows}
    assert [r.cls.key for r in scored.result.rows] == [c.key for c in ALL_CLASSES]
    for key in ("clause-same-file", "clause-other-file", "range-on-heading"):
        r = by[key]
        assert (
            r.sites == r.planted == r.detected > 0
            and r.missed == 0
            and r.moved == {"A1b": r.planted}
        ), key
        assert (
            r.to_dict()["sites_below_min"] is True
            and not r.meets
            and r.to_dict()["id"] in ("P1", "P2", "P3")
        )
    p4 = by["condition-dropped"]
    assert (
        p4.planted == p4.missed == 12
        and p4.detected == 0
        and p4.moved == {}
        and p4.overall_fell == 0
    )
    assert (
        p4.cls.expected == ()
        and p4.cls.limit == "token_scorer"
        and p4.to_dict()["upper_bound"] == 1.0
    )
    assert len(scored.plants) == len(json.loads((out / "manifest.json").read_text())["plants"])
    assert {k for p in scored.plants for k in p} == {
        "id",
        "class",
        "variant",
        "detected",
        "moved",
        "overall_fell",
        "turned_not_measured",
    }
    assert (
        scored.manifest_sha256 == run.sha256
        and scored.to_dict()["tool"] == "docugen.quality.bench score"
    )
    # nothing was written, anywhere
    assert (tree_hash(docs), tree_hash(src), tree_hash(out)) == before
    assert list((tmp_path / "scratch").iterdir()) == []


def test_the_two_steps_give_what_the_one_run_gives(tmp_path: Path) -> None:
    docs, src, _out, run = planted_out(tmp_path, per_class=30, seed=6)
    two = bench.run_score_step(
        run.path, str(docs), str(src), tmp_root=scratch(tmp_path)
    ).result.to_dict()
    one = run_planted(
        str(docs), str(src), per_class=30, seed=6, classes=["all"], tmp_root=scratch(tmp_path)
    ).to_dict()
    assert two == one and len(two["classes"]) == 15 and two["version"] == "DQP-0.4.0"


def reference(
    docs: Path, src: Path, seed: int, per_class: int, keys: list[str]
) -> dict[str, tuple[int, int, dict[str, int]]]:
    """The one-run algorithm as it was before the split: choose, then plant and score each place
    directly."""
    c = P.Corpus(str(docs), str(src))
    base = bench.score(str(docs), str(src), docs_mount=c.mount).result
    out: dict[str, tuple[int, int, dict[str, int]]] = {}
    for key in keys:
        planted = detected = 0
        moved: dict[str, int] = {}
        for plant in P.choose(c, P.ALL_BY_KEY[key], seed, per_class).plants:
            v = P.run_plant(c, plant, base)
            planted += 1
            detected += v.detected
            for cid in v.moved:
                moved[cid] = moved.get(cid, 0) + 1
        out[key] = (planted, detected, moved)
    return out


def test_the_old_one_run_path_gives_what_planting_and_scoring_each_place_directly_gives(
    tmp_path: Path,
) -> None:
    docs, src = bulk(tmp_path)
    keys = [c.key for c in CLASSES]
    got = run_planted(str(docs), str(src), per_class=4, seed=8, tmp_root=scratch(tmp_path))
    # eleven, as it always was
    assert [r.cls.key for r in got.rows] == keys
    want = reference(docs, src, 8, 4, keys)
    assert {r.cls.key: (r.planted, r.detected, r.moved) for r in got.rows} == want
    spot = run_planted(
        str(docs),
        str(src),
        per_class=4,
        seed=8,
        classes=["P1", "P2", "P3", "P4"],
        tmp_root=scratch(tmp_path),
    )
    assert {r.cls.key: (r.planted, r.detected, r.moved) for r in spot.rows} == reference(
        docs, src, 8, 4, [c.key for c in P.SPOT_CLASSES]
    )
    assert list((tmp_path / "scratch").iterdir()) == []


def rewrite_manifest(path: Path, change: object) -> None:
    man = json.loads(path.read_text())
    # type: ignore[operator]
    change(man)
    path.write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")


def test_score_refuses_a_manifest_that_is_not_one_of_this_version(tmp_path: Path) -> None:
    docs, src, out, run = planted_out(tmp_path, per_class=2, classes=["wrong-number"])
    manifest = out / "manifest.json"
    original = manifest.read_text()
    cases = [
        (lambda m: m.update(version="DQP-0.3.0"), "version_mismatch"),
        (lambda m: m.update(tool="something else"), "manifest_format"),
        (lambda m: m.pop("plants"), "manifest_format"),
        (lambda m: m["plants"][0].update(files=[]), "manifest_format"),
        (lambda m: m["plants"][0].update(id="../../x/001"), "manifest_format"),
        (lambda m: m["plants"][0].update({"class": "no-such-class"}), "manifest_format"),
        (lambda m: m["plants"][0].update({"class": ["unhashable"]}), "manifest_format"),
        (lambda m: m["plants"][0]["files"][0].update(path="../../outside.md"), "manifest_format"),
        (lambda m: m["plants"][0]["files"][0].update(path="/etc/passwd"), "manifest_format"),
        (lambda m: m["plants"][0]["files"][0].update(after_sha256="zz"), "manifest_format"),
        (lambda m: m["classes"][0].update(sites="many"), "manifest_format"),
    ]
    for change, word in cases:
        manifest.write_text(original)
        rewrite_manifest(manifest, change)
        with pytest.raises(PlantError, match=word):
            bench.run_score_step(str(manifest), str(docs), str(src), tmp_root=scratch(tmp_path))
    for junk in ("not json", "[]", "{", ""):
        manifest.write_text(junk)
        with pytest.raises(PlantError, match="manifest_unreadable|manifest_format"):
            bench.run_score_step(str(manifest), str(docs), str(src))
    with pytest.raises(PlantError, match="manifest_unreadable"):
        bench.run_score_step(str(out / "gone.json"), str(docs), str(src))
    manifest.write_text(original)
    assert (
        bench.run_score_step(
            str(manifest), str(docs), str(src), tmp_root=scratch(tmp_path)
        ).manifest_sha256
        == run.sha256
    )


def test_score_refuses_trees_or_copies_that_are_not_the_ones_that_were_planted(
    tmp_path: Path,
) -> None:
    docs, src, out, run = planted_out(tmp_path, per_class=2, classes=["wrong-number"])
    man = json.loads((out / "manifest.json").read_text())
    first = man["plants"][0]
    copy = out / "plants" / first["id"] / "docs" / first["files"][0]["path"]
    good = copy.read_bytes()
    # the copy is not what was written
    copy.write_bytes(good.replace(b"1", b"2", 1))
    with pytest.raises(PlantError, match="copy_changed"):
        bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    copy.unlink()
    with pytest.raises(PlantError, match="copy_missing"):
        bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    copy.write_bytes(good)
    d_md = docs / "d.md"
    text = d_md.read_text()
    # other trees: another layout
    d_md.write_text(text + "One more line that changes the size of the document.\n")
    with pytest.raises(PlantError, match="trees_changed"):
        bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    d_md.write_text(
        text.replace("is set to", "is put to", 1) if "is set to" in text else text[::-1]
    )
    # same size, other bytes
    d_md.write_bytes(text.encode("utf-8")[:-1] + b"X")
    with pytest.raises(PlantError, match="original_changed"):
        bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    d_md.write_text(text)
    assert bench.run_score_step(
        run.path, str(docs), str(src), tmp_root=scratch(tmp_path)
    ).result.rows
    assert list((tmp_path / "scratch").iterdir()) == []


def test_a_planted_file_in_the_source_scores_in_a_copy_of_the_source(tmp_path: Path) -> None:
    # twelve documented helpers, each defined once in b.py
    docs, src = bulk(tmp_path)
    before = (tree_hash(docs), tree_hash(src))
    run = bench.run_plant_step(
        str(docs), str(src), str(tmp_path / "out"), per_class=30, classes=["removed-definition"]
    )
    man = json.loads(Path(run.path).read_text())
    assert {p["target"] for p in man["plants"]} == {"source"} and {
        p["path"] for p in man["plants"]
    } == {"b.py"}
    scored = bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    (r7,) = scored.result.rows
    assert (r7.planted, r7.detected, r7.moved.get("A2")) == (12, 12, 12) and r7.variants[
        "def-gone"
    ]["detected"] == 12
    assert (tree_hash(docs), tree_hash(src)) == before and list(
        (tmp_path / "scratch").iterdir()
    ) == []


def test_documents_inside_the_source_are_planted_and_scored_in_two_steps(tmp_path: Path) -> None:
    import shutil

    docs, src = spot_tree(tmp_path)
    repo = tmp_path / "repo"
    shutil.copytree(src, repo)
    shutil.copytree(docs, repo / "docs" / "generated")
    out = tmp_path / "out"
    run = bench.run_plant_step(
        str(repo / "docs" / "generated"),
        str(repo),
        str(out),
        per_class=4,
        seed=2,
        classes=["P1", "P3", "removed-definition"],
    )
    before = tree_hash(repo)
    scored = bench.run_score_step(
        run.path, str(repo / "docs" / "generated"), str(repo), tmp_root=scratch(tmp_path)
    )
    assert {r.cls.key: (r.planted, r.detected) for r in scored.result.rows}["clause-same-file"] == (
        4,
        4,
    )
    assert tree_hash(repo) == before
    with pytest.raises(PlantError, match="out_inside_input"):
        bench.run_plant_step(
            str(repo / "docs" / "generated"), str(repo), str(repo / "out"), per_class=1
        )


# ── the commands ──────────────────────────────────────────────────────────────────────────────────
def test_the_commands_plant_then_score_and_write_the_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs, src = spot_tree(tmp_path)
    out = tmp_path / "out"
    assert (
        bench.main(
            [
                "plant",
                "--docs",
                str(docs),
                "--source",
                str(src),
                "--out",
                str(out),
                "--per-class",
                "30",
                "--seed",
                "5",
            ]
        )
        == 0
    )
    text = capsys.readouterr().out
    sha = hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()
    assert (
        f"manifest.json sha256 {sha}" in text
        and "DQP-0.4.0 plant   seed 5   per-class 30   classes 15" in text
    )
    assert (
        "P1 clause-same-file: sites < 30 (24 sites): cannot meet" in text
        and "P4  condition-dropped" in text
    )
    assert (
        bench.main(
            [
                "score",
                "--manifest",
                str(out / "manifest.json"),
                "--docs",
                str(docs),
                "--source",
                str(src),
            ]
        )
        == 0
    )
    text = capsys.readouterr().out
    results = json.loads((out / "results.json").read_text())
    assert (
        results["manifest_sha256"] == sha
        and results["tool"] == "docugen.quality.bench score"
        and len(results["plants"]) > 40
    )
    assert "misses per class: k missed of n planted" in text and f"manifest sha256 {sha}" in text
    assert (
        "P1  clause-same-file: k=0 n=24  bound95=0.1173  sites < 30 (24 sites): cannot meet" in text
    )
    assert "P4  condition-dropped: k=12 n=12  bound95=1.0000  known blind spot: not a gate" in text
    assert "wrong-identifier: k=0 n=30  bound95=0.0950" in text
    elsewhere = tmp_path / "results-elsewhere.json"
    assert (
        bench.main(
            [
                "score",
                "--manifest",
                str(out / "manifest.json"),
                "--docs",
                str(docs),
                "--source",
                str(src),
                "--json",
                "--out",
                str(elsewhere),
            ]
        )
        == 0
    )
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(elsewhere.read_text()) == results


def test_the_commands_name_a_refusal_by_a_fixed_word_and_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs, src = spot_tree(tmp_path)
    out = tmp_path / "out"
    assert (
        bench.main(
            [
                "plant",
                "--docs",
                str(docs),
                "--source",
                str(src),
                "--out",
                str(out),
                "--per-class",
                "2",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert bench.main(["plant", "--docs", str(docs), "--source", str(src), "--out", str(out)]) == 2
    assert capsys.readouterr().err == "docugen.quality.bench: PlantError (out_not_empty)\n"
    (docs / "d.md").write_text((docs / "d.md").read_text() + "A line more.\n")
    assert (
        bench.main(
            [
                "score",
                "--manifest",
                str(out / "manifest.json"),
                "--docs",
                str(docs),
                "--source",
                str(src),
            ]
        )
        == 2
    )
    assert capsys.readouterr().err == "docugen.quality.bench: PlantError (trees_changed)\n"
    assert (
        bench.main(
            [
                "score",
                "--manifest",
                str(tmp_path / "none.json"),
                "--docs",
                str(docs),
                "--source",
                str(src),
            ]
        )
        == 2
    )
    assert capsys.readouterr().err == "docugen.quality.bench: PlantError (manifest_unreadable)\n"
    assert (
        bench.main(
            [
                "plant",
                "--docs",
                str(docs),
                "--source",
                str(src),
                "--out",
                str(tmp_path / "o2"),
                "--classes",
                "P9",
            ]
        )
        == 2
    )
    assert capsys.readouterr().err == "docugen.quality.bench: ValueError\n"
    for argv in (
        ["plant", "--docs", "a", "--source", "b"],
        ["score", "--docs", "a", "--source", "b"],
        ["plant", "--docs", "a", "--source", "b", "--out", "c", "--per-class", "0"],
    ):
        with pytest.raises(SystemExit) as ei:
            bench.main(argv)
        assert ei.value.code == 2
    capsys.readouterr()


def test_the_planted_command_can_run_the_new_classes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs, src = spot_tree(tmp_path)
    assert (
        bench.main(
            [
                "planted",
                "--docs",
                str(docs),
                "--source",
                str(src),
                "--per-class",
                "30",
                "--classes",
                "P1,P4",
                "--json",
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert [(c["class"], c["id"]) for c in data["classes"]] == [
        ("clause-same-file", "P1"),
        ("condition-dropped", "P4"),
    ]
    assert data["version"] == "DQP-0.4.0" and data["classes"][1]["limit"] == "token_scorer"
    assert (
        bench.main(
            [
                "planted",
                "--docs",
                str(docs),
                "--source",
                str(src),
                "--per-class",
                "3",
                "--classes",
                "all",
            ]
        )
        == 0
    )
    text = capsys.readouterr().out
    assert (
        "P1  clause-same-file" in text
        and "P4  condition-dropped" in text
        and "limit (token_scorer)" in text
    )
    assert (
        bench.main(["planted", "--docs", str(docs), "--source", str(src), "--classes", "P0"]) == 2
    )
    assert capsys.readouterr().err == "docugen.quality.bench: ValueError\n"


def test_nothing_of_the_trees_reaches_what_the_two_commands_print(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs, src = marker_tree(tmp_path)
    out = tmp_path / "marker-out"
    for flags in ((), ("--json",)):
        assert (
            bench.main(
                [
                    "plant",
                    "--docs",
                    str(docs),
                    "--source",
                    str(src),
                    "--out",
                    str(tmp_path / f"o{len(flags)}"),
                    "--per-class",
                    "30",
                    "--seed",
                    "5",
                    *flags,
                ]
            )
            == 0
        )
        printed = capsys.readouterr()
        assert (
            bench.main(
                [
                    "score",
                    "--manifest",
                    str(tmp_path / f"o{len(flags)}" / "manifest.json"),
                    "--docs",
                    str(docs),
                    "--source",
                    str(src),
                    *flags,
                ]
            )
            == 0
        )
        printed2 = capsys.readouterr()
        for m in MARKERS:
            assert (
                m.lower() not in (printed.out + printed.err + printed2.out + printed2.err).lower()
            ), (flags, m)
    assert not out.exists()
    # the manifest holds paths and numbers, as the protocol asks, and not a word of any text of the
    # trees
    man = (tmp_path / "o0" / "manifest.json").read_text().lower()
    assert "frobnicate" not in man and "the wibblesnatch step" not in man and "returns" not in man


def test_the_manifest_carries_no_text_of_the_documents_or_the_source(tmp_path: Path) -> None:
    docs, src, out, _run = planted_out(tmp_path, per_class=30, seed=1)
    man = (out / "manifest.json").read_text()
    for text in (
        "The constant",
        "set only when",
        "the module is loaded",
        "helper_",
        "Filler text",
        "value_1",
    ):
        assert text not in man, text


def test_the_same_commands_in_a_fresh_process_agree_with_the_library(tmp_path: Path) -> None:
    docs, src = spot_tree(tmp_path)
    args = [
        "--docs",
        str(docs),
        "--source",
        str(src),
        "--out",
        str(tmp_path / "c0"),
        "--per-class",
        "5",
        "--seed",
        "21",
        "--json",
    ]
    r = run_cli_step("plant", args, "5", tmp_path)
    assert r.returncode == 0, r.stderr
    run = bench.run_plant_step(str(docs), str(src), str(tmp_path / "lib"), per_class=5, seed=21)
    assert json.loads(r.stdout)["manifest_sha256"] == run.sha256
    s = run_cli_step(
        "score",
        [
            "--manifest",
            str(tmp_path / "c0" / "manifest.json"),
            "--docs",
            str(docs),
            "--source",
            str(src),
            "--json",
        ],
        "6",
        tmp_path,
    )
    assert s.returncode == 0, s.stderr
    assert json.loads(s.stdout) == json.loads((tmp_path / "c0" / "results.json").read_text())
    bad = run_cli_step(
        "score",
        ["--manifest", str(tmp_path / "nope.json"), "--docs", str(docs), "--source", str(src)],
        "1",
        tmp_path,
    )
    assert (
        bad.returncode == 2
        and bad.stdout == ""
        and bad.stderr == "docugen.quality.bench: PlantError (manifest_unreadable)\n"
    )


def test_a_copy_that_is_a_link_is_not_followed(tmp_path: Path) -> None:
    docs, src, out, run = planted_out(tmp_path, per_class=2, classes=["wrong-number"])
    first = json.loads((out / "manifest.json").read_text())["plants"][0]
    copy = out / "plants" / first["id"] / "docs" / first["files"][0]["path"]
    outside = tmp_path / "outside.md"
    outside.write_bytes(copy.read_bytes())                      # the very bytes that were written
    copy.unlink()
    os.symlink(outside, copy)
    with pytest.raises(PlantError, match="copy_missing"):
        bench.run_score_step(run.path, str(docs), str(src), tmp_root=scratch(tmp_path))
    link = tmp_path / "linked-manifest.json"
    os.symlink(out / "manifest.json", link)
    with pytest.raises(PlantError, match="manifest_unreadable"):
        bench.run_score_step(str(link), str(docs), str(src))


NEW_CLASS_WORDS = {
    "A1a", "A1b", "A2", "A3", "A4", "B1", "B2", "B3", "C1", "C2", "measured", "not_measured",
    "not_applicable", "absent", "docugen.quality.bench planted", "DQP-0.4.0", "DQ-0.3.1",
    "node_read", "node_plain", "unclassified", "snake", "camel", "env", "word", "integer",
    "cited-path", "named-path", "forward", "backward", "beyond-end", "target", "anchor",
    "def-gone", "def-residual", "route-key", "negation", "node", "edge", "py-route", "py-cli",
    "openapi-path", "heading", "only", "unless", "except", "when", "if"}
NEW_CLASS_KEYS = {
    "tool", "version", "scorer_version", "seed", "per_class", "min_planted", "max_miss_bound",
    "confidence", "baseline", "classes", "score", "evidence", "components", "status", "k", "n",
    "value", "number", "class", "expected", "variant_expected", "limit", "sites", "sites_below_min",
    "planted", "rejected", "detected", "missed", "miss_rate", "upper_bound", "meets",
    "overall_fell", "moved", "turned_not_measured", "variants", "expected_baseline", "candidates",
    "excluded", "max_misses_allowed", "population", "statements", "cited", "testable",
    "fully_supported", "eligible_hosts", "not_eligible", "documents", "documents_skipped",
    "diagram_sources", "diagram_sources_skipped", "id"}


def test_every_string_in_the_json_of_the_new_classes_is_a_fixed_word(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = spot_tree(tmp_path)
    assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "3",
                       "--classes", "all", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    values = {c.key for c in ALL_CLASSES} | {c.ident for c in ALL_CLASSES if c.ident}
    values |= set(P.REASONS) | {x for c in ALL_CLASSES for x in c.expected}
    values |= {c.limit for c in ALL_CLASSES if c.limit} | NEW_CLASS_WORDS

    def strings(x: object) -> set[str]:
        if isinstance(x, str):
            return {x}
        if isinstance(x, dict):
            return set(x) | {s for v in x.values() for s in strings(v)}
        if isinstance(x, list):
            return {s for v in x for s in strings(v)}
        return set()

    seen = strings(data)
    assert seen <= values | NEW_CLASS_KEYS, seen - values - NEW_CLASS_KEYS
    assert {c["id"] for c in data["classes"] if "id" in c} == {"P1", "P2", "P3", "P4"}


def test_plant_refuses_a_path_the_score_step_would_refuse_before_it_writes_anything(
        tmp_path: Path) -> None:
    lines = [f"The constant `value_{i:02d}` is set to {i} in the module (a.py:{i})."
             for i in range(10, 22)]
    docs = write_tree(tmp_path / "docs", {"odd\\name.md": "# T\n\n" + "\n\n".join(lines) + "\n"})
    src = write_tree(tmp_path / "src", numbered_source("a.py", 40))
    with pytest.raises(PlantError, match="unsafe_path"):
        bench.run_plant_step(str(docs), str(src), str(tmp_path / "out"), per_class=3,
                             classes=["wrong-number"])
    assert not (tmp_path / "out").exists()

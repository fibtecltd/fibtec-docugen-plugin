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
    assert res.baseline["score"] is not None and res.scorer_version == "DQ-0.3.0"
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
               "docugen.quality.bench planted", "DQP-0.3.0", "DQ-0.3.0", "node_read", "node_plain", "unclassified",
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
    assert data["seed"] == 0 and data["per_class"] == 3 and data["scorer_version"] == "DQ-0.3.0"
    assert {row_["class"] for row_ in data["classes"]} == {c.key for c in CLASSES}
    assert data["baseline"]["components"]["A1b"]["status"] == "measured"


def test_the_text_output_prints_the_seed_the_table_and_the_limits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = bulk(tmp_path)
    assert bench.main(["planted", "--docs", str(docs), "--source", str(src), "--per-class", "30", "--seed", "21"]) == 0
    text = capsys.readouterr().out
    assert "seed 21" in text and "per-class 30" in text and "DQP-0.3.0" in text and "scorer DQ-0.3.0" in text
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

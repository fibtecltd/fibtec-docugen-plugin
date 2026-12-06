"""The pool of planted errors over benchmark sessions: the owner's decision of 2026-12-06 as
figures (0 of 20 about 14%, two sessions of 15 make 30), the statuses, the refusals, the output."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from docugen.quality import bench
from docugen.quality.planted import ALL_CLASSES, PLANTED_VERSION
from docugen.quality.rating import analysis
from docugen.quality.rating import planted_pool as P
from tests.quality.util import FIXTURE_DOCS, FIXTURE_SOURCE

SECRET = "SECRET-sk-123"

# key -> (number, id, expected, limit): the classes as bench.py writes them
META: dict[str, tuple[int, str | None, list[str], str | None]] = {
    "wrong-identifier": (1, None, ["A1b", "A2"], None),
    "wrong-number": (2, None, ["A1b"], None),
    "negated-sentence": (8, None, [], "token_scorer"),
    "clause-same-file": (12, "P1", ["A1b"], None),
    "condition-dropped": (15, "P4", [], "token_scorer"),
}


def entry(key: str, planted: int, missed: int = 0, sites: int | None = None) -> dict[str, Any]:
    number, ident, expected, limit = META[key]
    out: dict[str, Any] = {
        "class": key, "number": number, "expected": expected, "limit": limit,
        "sites": planted if sites is None else sites, "planted": planted,
        "detected": planted - missed, "missed": missed}
    if ident:
        out["id"] = ident
    return out


def results(*classes: dict[str, Any], version: str = "DQP-0.4.0", scorer: str = "DQ-0.3.1",
            manifest: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"tool": "docugen.quality.bench score", "version": version,
                           "scorer_version": scorer, "classes": list(classes)}
    if manifest is not None:
        out["manifest_sha256"] = manifest
    return out


def write(tmp_path: Path, name: str, data: Any) -> str:
    path = tmp_path / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return str(path)


def pool_of(tmp_path: Path, *sessions: dict[str, Any]) -> dict[str, Any]:
    paths = [write(tmp_path, f"r{i}.json", s) for i, s in enumerate(sessions)]
    return P.pool([P.read_results(p, i) for i, p in enumerate(paths, start=1)])


def run(tmp_path: Path, capsys: pytest.CaptureFixture[str], *sessions: Any,
        extra: tuple[str, ...] = ()) -> tuple[int, str, str]:
    args: list[str] = []
    for i, s in enumerate(sessions):
        args += ["--results", write(tmp_path, f"r{i}.json", s)]
    code = P.main([*args, *extra])
    out = capsys.readouterr()
    return code, out.out, out.err


# ── the owner's two worked cases ─────────────────────────────────────────────────────────────────
def test_zero_of_twenty_is_a_limit_with_the_exact_bound_and_not_met_at_the_bar(tmp_path):
    row = pool_of(tmp_path, results(entry("wrong-identifier", 20)))["classes"]["wrong-identifier"]
    assert (row["n"], row["k"]) == (20, 0)
    assert row["upper_bound"] == pytest.approx(1 - 0.05 ** (1 / 20))
    assert round(row["upper_bound"], 3) == 0.139                       # "about 14%"
    assert row["status"] == "not met at the 10% bar"
    assert row["reason"] == "fewer_than_30_sites_and_bound_above_10_percent"
    assert (row["enough_sites"], row["bound_ok"]) == (False, False)


def test_two_sessions_of_fifteen_with_no_miss_pool_to_thirty_and_meet(tmp_path):
    report = pool_of(tmp_path, results(entry("wrong-identifier", 15), manifest="a" * 64),
                     results(entry("wrong-identifier", 15), manifest="b" * 64))
    row = report["classes"]["wrong-identifier"]
    assert (row["n"], row["k"], row["sessions"]) == (30, 0, 2)
    assert round(row["upper_bound"], 4) == 0.0950
    assert (row["status"], row["reason"]) == ("met", None)
    assert report["sessions"] == 2


def test_one_session_of_fifteen_alone_does_not_meet(tmp_path):
    row = pool_of(tmp_path, results(entry("wrong-identifier", 15)))["classes"]["wrong-identifier"]
    assert row["status"] == "not met at the 10% bar"


# ── the edges of the bar, each with its own reason word ──────────────────────────────────────────
def test_twenty_nine_plants_with_no_miss_fail_on_the_count_alone(tmp_path):
    row = pool_of(tmp_path, results(entry("wrong-number", 29)))["classes"]["wrong-number"]
    assert row["upper_bound"] < 0.10                                    # 9.8%: the bound is fine
    assert (row["status"], row["reason"]) == ("not met at the 10% bar", "fewer_than_30_sites")
    assert (row["enough_sites"], row["bound_ok"]) == (False, True)


def test_one_miss_in_thirty_fails_on_the_bound_alone(tmp_path):
    row = pool_of(tmp_path, results(entry("wrong-number", 30, missed=1)))["classes"]["wrong-number"]
    assert round(row["upper_bound"], 4) == 0.1486
    assert (row["status"], row["reason"]) == ("not met at the 10% bar", "bound_above_10_percent")
    assert (row["enough_sites"], row["bound_ok"]) == (True, False)


def test_sixty_plants_allow_one_miss_and_two_do_not(tmp_path):
    one = pool_of(tmp_path, results(entry("wrong-number", 60, missed=1)))
    two = pool_of(tmp_path, results(entry("wrong-number", 60, missed=2)))
    assert one["classes"]["wrong-number"]["status"] == "met"
    assert two["classes"]["wrong-number"]["status"] == "not met at the 10% bar"


def test_the_pooled_misses_add_up_over_sessions(tmp_path):
    report = pool_of(tmp_path, results(entry("wrong-number", 20, missed=1)),
                     results(entry("wrong-number", 40, missed=0)))
    row = report["classes"]["wrong-number"]
    assert (row["n"], row["k"], row["sessions"]) == (60, 1, 2)
    assert row["upper_bound"] == pytest.approx(analysis.miss_bound(1, 60))
    assert row["status"] == "met"


# ── blind spots and empty classes ────────────────────────────────────────────────────────────────
def test_a_class_that_expects_no_component_is_a_known_blind_spot_whatever_its_misses(tmp_path):
    report = pool_of(tmp_path, results(entry("negated-sentence", 30, missed=30),
                                       entry("condition-dropped", 12, missed=12)))
    for key, n in (("negated-sentence", 30), ("condition-dropped", 12)):
        row = report["classes"][key]
        assert (row["n"], row["k"]) == (n, n)                          # reported, not hidden
        assert row["upper_bound"] == 1.0
        assert row["status"] == "known blind spot (reported, never a gate)"
        assert (row["blind_spot"], row["reason"]) == (True, None)
    assert report["summary"]["known_blind_spot"] == 2


def test_a_class_with_no_plant_in_any_session_is_no_sites(tmp_path):
    report = pool_of(tmp_path, results(entry("wrong-number", 0, sites=0),
                                       entry("negated-sentence", 0, sites=0)),
                     results(entry("wrong-number", 0, sites=3)))
    for key in ("wrong-number", "negated-sentence"):
        row = report["classes"][key]
        assert (row["n"], row["k"], row["sessions"]) == (0, 0, 0)
        assert (row["status"], row["upper_bound"], row["reason"]) == ("no sites", None, None)
    assert report["classes"]["wrong-number"]["sites_available"] == 3  # places that were not used
    assert report["summary"]["no_sites"] == 2


def test_sessions_counts_those_that_planted_and_sites_available_what_they_could_have(tmp_path):
    report = pool_of(tmp_path, results(entry("clause-same-file", 10, sites=80)),
                     results(entry("clause-same-file", 0, sites=0)),
                     results(entry("clause-same-file", 4, missed=1, sites=4)))
    row = report["classes"]["clause-same-file"]
    assert (row["n"], row["k"], row["sessions"], row["sites_available"]) == (14, 1, 2, 84)
    assert (row["id"], row["number"]) == ("P1", 12)


def test_a_class_a_session_does_not_list_adds_nothing(tmp_path):
    report = pool_of(tmp_path, results(entry("wrong-number", 20)),
                     results(entry("wrong-identifier", 5)))
    assert report["classes"]["wrong-number"]["n"] == 20
    assert report["classes"]["wrong-identifier"]["n"] == 5


def test_the_statuses_are_the_owners_words_and_the_bar_is_the_protocols():
    assert P.STATUSES == ("met", "not met at the 10% bar",
                          "known blind spot (reported, never a gate)", "no sites")
    assert analysis.PLANTED_MIN_PLANTS == 30 and math.isclose(analysis.PLANTED_MISS_BOUND_MAX, 0.10)
    assert P.REASON_FEW == "fewer_than_30_sites"


# ── refusals ─────────────────────────────────────────────────────────────────────────────────────
def test_results_of_two_planted_versions_are_refused(tmp_path, capsys):
    code, out, err = run(tmp_path, capsys, results(entry("wrong-number", 15)),
                         results(entry("wrong-number", 15), version="DQP-0.3.0"))
    assert code == 2 and out == ""
    assert err == "error: results: the results are of more than one PLANTED_VERSION\n"


def test_the_same_session_twice_is_refused_by_file_and_by_manifest(tmp_path, capsys):
    same = results(entry("wrong-number", 15), manifest="c" * 64)
    code, _, err = run(tmp_path, capsys, same, same)
    assert code == 2 and "results #2: the same session is given twice" in err
    other = results(entry("wrong-number", 16), manifest="c" * 64)     # same manifest, other file
    code, _, err = run(tmp_path, capsys, same, other)
    assert code == 2 and "results #2: the same session is given twice" in err


def test_two_scorer_versions_are_listed_and_flagged_not_refused(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys, results(entry("wrong-number", 15)),
                       results(entry("wrong-number", 16), scorer="DQ-0.3.2"), extra=("--json",))
    report = json.loads(out)
    assert code == 0
    assert report["scorer_versions"] == ["DQ-0.3.1", "DQ-0.3.2"]
    assert report["mixed_scorer_versions"] is True
    code, text, _ = run(tmp_path, capsys, results(entry("wrong-number", 15)),
                        results(entry("wrong-number", 16), scorer="DQ-0.3.2"))
    assert "warning: the results are of more than one scorer version" in text


def test_a_class_described_two_ways_is_refused(tmp_path, capsys):
    other = entry("wrong-number", 15)
    other["expected"] = []
    code, _, err = run(tmp_path, capsys, results(entry("wrong-number", 15)), results(other))
    assert code == 2 and "results #2: a class is described differently in two files" in err


def bad_entry(**change: Any) -> dict[str, Any]:
    out = entry("wrong-number", 10, missed=2)
    out.update(change)
    return out


@pytest.mark.parametrize("data, word", [
    ("{not json", "the file is not valid JSON"),
    ('{"version": "DQP-0.4.0", "scorer_version": "x", "classes": [{"planted": NaN}]}',
     "the file is not valid JSON"),
    ([], "not a results object"),
    ({"version": "DQP-0.4.0", "scorer_version": "x", "classes": []}, "not a results object"),
    (results(bad_entry(), version="bad version!"), "version or scorer_version"),
    (results(bad_entry(), manifest="xyz"), "manifest_sha256"),
    (results(bad_entry(**{"class": "Bad Key"})), "a class entry has a missing or malformed field"),
    (results(bad_entry(number=0)), "a class entry has a missing or malformed field"),
    (results(bad_entry(id="Q1")), "a class entry has a missing or malformed field"),
    (results(bad_entry(expected="A1b")), "a class entry has a missing or malformed field"),
    (results(bad_entry(expected=["a b"])), "a class entry has a missing or malformed field"),
    (results(bad_entry(limit="Not A Word")), "a class entry has a missing or malformed field"),
    (results(bad_entry(planted=True)), "a class entry has a missing or malformed field"),
    (results(bad_entry(planted=-1)), "a class entry has a missing or malformed field"),
    (results(bad_entry(sites=1.5)), "a class entry has a missing or malformed field"),
    (results(bad_entry(detected=11, missed=-1)), "a class entry has a missing or malformed field"),
    (results(bad_entry(detected=11)), "do not add up"),
    (results(bad_entry(missed=3)), "do not add up"),
    (results(entry("wrong-number", 5), entry("wrong-number", 5)), "listed twice"),
])
def test_a_malformed_results_file_is_refused_with_fixed_words(tmp_path, capsys, data, word):
    code, out, err = run(tmp_path, capsys, data)
    assert code == 2 and out == ""
    assert word in err and err.startswith("error: results #1: ")


def test_a_missing_file_is_refused_without_its_path(tmp_path, capsys):
    path = tmp_path / f"{SECRET}-missing.json"
    assert P.main(["--results", str(path)]) == 2
    err = capsys.readouterr().err
    assert err == "error: results #1: the file cannot be read\n"


def test_a_message_never_echoes_a_value_of_the_file(tmp_path, capsys):
    bad = results(entry("wrong-number", 5))
    bad["classes"][0]["class"] = f"{SECRET} secret key"
    bad["scorer_version"] = f"{SECRET} 1"
    code, out, err = run(tmp_path, capsys, bad)
    assert code == 2 and SECRET not in out + err


def test_no_results_option_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as stop:
        P.main([])
    assert stop.value.code == 2
    assert "--results" in capsys.readouterr().err


# ── output ───────────────────────────────────────────────────────────────────────────────────────
def test_the_json_is_one_sorted_object_of_counts_and_fixed_words(tmp_path, capsys):
    secret_dir = tmp_path / SECRET
    secret_dir.mkdir()
    first = write(secret_dir, "results.json", results(entry("wrong-identifier", 20),
                                                       entry("negated-sentence", 8, missed=8)))
    assert P.main(["--results", first, "--json"]) == 0
    out = capsys.readouterr().out
    report = json.loads(out)
    assert SECRET not in out and str(tmp_path) not in out
    assert out == json.dumps(report, sort_keys=True, indent=2) + "\n"
    assert report["pool_version"] == P.POOL_VERSION
    assert report["planted_version"] == "DQP-0.4.0"
    assert report["bar"] == {"confidence": 0.95, "max_miss_bound": 0.1, "min_plants": 30}
    assert report["summary"] == {"known_blind_spot": 1, "met": 0, "no_sites": 0, "not_met": 1}
    assert set(report["classes"]["wrong-identifier"]) == {
        "blind_spot", "bound_ok", "enough_sites", "expected", "id", "k", "limit", "n", "number",
        "reason", "sessions", "sites_available", "status", "upper_bound"}
    assert report["classes"]["wrong-identifier"]["upper_bound"] == 0.139108


def test_the_table_has_a_line_per_class_in_the_benchmarks_order_and_the_statuses(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys,
                       results(entry("clause-same-file", 30), entry("wrong-number", 30),
                               entry("negated-sentence", 3, missed=3),
                               entry("wrong-identifier", 0, sites=0)))
    assert code == 0
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.lstrip().startswith("#  class"))
    block = lines[start + 1:lines.index("", start)]
    assert [line.split()[1] for line in block] == [
        "wrong-identifier", "wrong-number", "negated-sentence", "clause-same-file"]
    table = {line.split()[1]: line for line in block}
    assert table["wrong-number"].rstrip().endswith("met")
    assert table["wrong-identifier"].rstrip().endswith("no sites")
    assert table["negated-sentence"].rstrip().endswith("known blind spot (reported, never a gate)")
    assert "8 negated-sentence: a limit of the scorer, not a gate" in out
    assert "classes: met 2, not_met 0, known_blind_spot 1, no_sites 1" in out


def test_the_table_names_the_reason_of_a_class_that_is_not_met(tmp_path, capsys):
    _, out, _ = run(tmp_path, capsys, results(entry("wrong-identifier", 20)))
    assert "not met at the 10% bar (fewer_than_30_sites_and_bound_above_10_percent)" in out
    assert "13.9%" in out


def test_the_order_of_the_files_changes_nothing_and_a_rerun_is_identical(tmp_path, capsys):
    a = results(entry("wrong-number", 12, missed=1), manifest="a" * 64)
    b = results(entry("wrong-number", 20), entry("wrong-identifier", 7), manifest="b" * 64,
                scorer="DQ-0.3.2")
    _, ab, _ = run(tmp_path, capsys, a, b, extra=("--json",))
    _, ba, _ = run(tmp_path, capsys, b, a, extra=("--json",))
    _, again, _ = run(tmp_path, capsys, a, b, extra=("--json",))
    assert ab == ba == again


# ── against the real benchmark's files ───────────────────────────────────────────────────────────
def test_it_reads_what_bench_score_really_writes(tmp_path, capsys):
    """Two real sessions of the fixture (plant, then score, as the protocol runs them)."""
    paths = []
    for seed in (1, 2):
        out = tmp_path / f"s{seed}"
        base = ["--docs", str(FIXTURE_DOCS), "--source", str(FIXTURE_SOURCE)]
        assert bench.main(["plant", *base, "--out", str(out), "--per-class", "4",
                           "--seed", str(seed)]) == 0
        assert bench.main(["score", *base, "--manifest", str(out / "manifest.json")]) == 0
        paths.append(str(out / "results.json"))
    capsys.readouterr()
    assert P.main(["--results", paths[0], "--results", paths[1], "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    singles = [json.loads(Path(p).read_text()) for p in paths]
    assert report["planted_version"] == PLANTED_VERSION and report["sessions"] == 2
    assert set(report["classes"]) == {c.key for c in ALL_CLASSES}
    for key, row in report["classes"].items():
        rows = [c for s in singles for c in s["classes"] if c["class"] == key]
        assert row["n"] == sum(c["planted"] for c in rows)
        assert row["k"] == sum(c["missed"] for c in rows)
        assert row["blind_spot"] == (not rows[0]["expected"])
        assert row["status"] in P.STATUSES
    assert report["classes"]["negated-sentence"]["status"].startswith("known blind spot")

"""The scorer end to end: on the fixture documents, with planted errors, as a command, under limits."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from docugen.quality import __main__ as cli
from docugen.quality import citations
from docugen.quality.fs import Budget
from docugen.quality.model import DEFAULT_WEIGHTS, VERSION, aggregate
from docugen.quality.score import Report, score
from tests.quality.util import FIXTURE_SOURCE, REPO, copy_fixture, write_tree

QUALITY = REPO / "docugen" / "quality"


def vec(rep: Report) -> dict[str, tuple[str, int, int]]:
    return {c.id: (c.status, c.k, c.n) for c in rep.result.components}


def rules(rep: Report) -> list[str]:
    return sorted(f.rule for f in rep.findings)


@pytest.fixture
def base(tmp_path: Path) -> Report:
    docs, src = copy_fixture(tmp_path / "base")
    return score(str(docs), str(src))


# ── the fixture documents against the fixture repository ─────────────────────────────────────────────────────
def test_fixture_documents_score_cleanly(base: Report) -> None:
    assert vec(base) == {
        "A1a": ("measured", 19, 19), "A1b": ("measured", 17, 17), "A2": ("measured", 29, 29),
        "A3": ("not_applicable", 0, 0), "A4": ("not_measured", 2, 2), "B1": ("measured", 2, 2), "B2": ("measured", 66, 66),
        "B3": ("measured", 0, 3), "C1": ("measured", 10, 10), "C2": ("measured", 18, 26),
    }
    assert base.findings == [] and base.result.version == VERSION
    # A4 has two documented routes, both in the source, and two cases are too few for a precision (n < 10): not measured;
    # A3 has no diagram to read (not applicable, 10 of the 100 weight): evidence is the 80 measured of the 90 applicable
    assert base.result.evidence == pytest.approx(80 / 90) and base.result.caps_applied == ()
    # the fixture documents hold no diagram: A3 has nothing to read, and B3 is 0 of the 3 types the fixture repository calls for
    # (its three models inherit from an empty ``Base``, a marker, so no class diagram is called for)
    assert 0.75 < base.result.score < 0.9
    # B1: the 2 routes (named with their method, cited to the file that defines them); the six classes of the fixture are each
    # imported by fewer than three other files, so none is an item
    b1 = base.result.component("B1").detail
    assert (b1["items_route"], b1["covered_route"], b1["items_class"], b1["covered_class"]) == (2, 2, 0, 0)
    assert base.result.component("C2").value == pytest.approx(18 / 26)
    b3 = base.result.component("B3").detail
    assert [t for t in ("component", "sequence", "er", "deployment", "class", "state") if b3[f"required_{t}"]] == [
        "er", "deployment", "state"]


# ── planted errors: each one must move the number it is meant to move ─────────────────────────────────────────
def planted(tmp_path: Path, file: str, old: str, new: str, *, with_source: bool = False) -> Report:
    docs, src = copy_fixture(tmp_path, with_source=with_source)
    p = docs / file
    text = p.read_text()
    assert old in text, old
    p.write_text(text.replace(old, new, 1))
    return score(str(docs), str(src))


def test_planted_wrong_identifier(tmp_path: Path, base: Report) -> None:
    rep = planted(tmp_path, "architecture.md", "The function `reserve_credit` raises", "The function `reserve_cash` raises")
    assert vec(rep)["A1b"] == ("measured", 16, 17) and vec(rep)["A2"] == ("measured", 28, 29)
    assert rules(rep) == ["ident-not-found", "support-absent"]
    assert vec(rep)["A1a"] == vec(base)["A1a"] and rep.result.score < base.result.score


def test_planted_wrong_number(tmp_path: Path) -> None:
    rep = planted(tmp_path, "architecture.md", "when the amount is over 100", "when the amount is over 200")
    assert vec(rep)["A1b"] == ("measured", 16, 17) and vec(rep)["A2"] == ("measured", 29, 29)
    assert rules(rep) == ["support-absent"]


def test_planted_invented_file(tmp_path: Path) -> None:
    rep = planted(tmp_path, "architecture.md", "(app/service.py:11-13)", "(app/ghost.py:11-13)")
    v = vec(rep)
    assert v["A1a"] == ("measured", 18, 19) and v["A1b"] == ("measured", 16, 17) and v["C2"] == ("measured", 17, 26)
    assert rules(rep) == ["cite-file-missing", "sources-unlisted", "support-absent"]


def test_planted_shifted_range_inside_the_file(tmp_path: Path) -> None:
    rep = planted(tmp_path, "architecture.md", "(app/models.py:15-19)", "(app/models.py:30-34)")
    v = vec(rep)
    assert v["A1a"] == ("measured", 19, 19)                       # the existence check cannot see it
    assert v["A1b"] == ("measured", 16, 17) and rules(rep) == ["support-partial"]     # the support check can


def test_planted_shifted_range_out_of_the_file(tmp_path: Path) -> None:
    rep = planted(tmp_path, "architecture.md", "(app/models.py:15-19)", "(app/models.py:150-154)")
    assert vec(rep)["A1a"] == ("measured", 18, 19) and "cite-range" in rules(rep)


def test_planted_broken_link_and_anchor(tmp_path: Path) -> None:
    rep = planted(tmp_path, "architecture.md", "[README](README.md)", "[README](READ.md)")
    assert vec(rep)["C1"] == ("measured", 9, 10) and rules(rep) == ["link-target-missing"]
    rep2 = planted(tmp_path / "two", "architecture.md", "api.md#routes", "api.md#route-table")
    assert vec(rep2)["C1"] == ("measured", 9, 10) and rules(rep2) == ["link-anchor-missing"]


def test_planted_sources_entry_removed(tmp_path: Path) -> None:
    rep = planted(tmp_path, "architecture.md", "schema.sql\nDockerfile", "Dockerfile")
    assert rules(rep) == ["sources-unlisted"]
    assert rep.result.component("A1a").detail["sources_equal"] == 2


def test_known_miss_a_negated_sentence_is_not_seen(tmp_path: Path, base: Report) -> None:
    """The scorer reads tokens, not meaning: a sentence that says the opposite with the same names scores the same."""
    rep = planted(tmp_path, "architecture.md", "raises `QuotaExceeded` when the amount is over 100",
                  "never raises `QuotaExceeded` when the amount is over 100")
    assert vec(rep) == vec(base) and rep.findings == []


def test_a_swapped_http_verb_is_seen_by_the_surface_precision_but_does_not_move_a_measured_component(tmp_path: Path, base: Report) -> None:
    """A4 reads ``METHOD /path``: `GET /sessions` is not a route of this source. With 2 documented routes it is not measured
    (n < 10), so no component falls; the finding says what is wrong. Before DQ-0.3.0 this was a plain miss."""
    rep = planted(tmp_path, "architecture.md", "The route `POST /sessions` answers", "The route `GET /sessions` answers")
    assert rules(rep) == ["route-not-in-source"]
    assert vec(rep)["A4"] == ("not_measured", 2, 3)           # `GET /sessions` is a third distinct claim and it is not found
    assert {k: v for k, v in vec(rep).items() if k != "A4"} == {k: v for k, v in vec(base).items() if k != "A4"}


def test_known_miss_a_wrong_claim_made_of_names_that_are_in_the_cited_lines_is_not_seen(tmp_path: Path, base: Report) -> None:
    """`enqueue` sets RUNNING (app/service.py:24); the sentence says QUEUED, which is in the window two lines up."""
    rep = planted(tmp_path, "architecture.md", "The function `enqueue` moves a session to `running`",
                  "The function `enqueue` moves a session to `queued`")
    assert vec(rep) == vec(base) and rep.findings == []


def test_deleting_a_source_function_lowers_identifier_existence(tmp_path: Path, base: Report) -> None:
    docs, src = copy_fixture(tmp_path, with_source=True)
    f = src / "app" / "service.py"
    f.write_text(f.read_text().replace("reserve_credit", "reserve_money"))        # the definition AND its caller
    rep = score(str(docs), str(src))
    assert vec(rep)["A2"] == ("measured", 28, 29) and rules(rep).count("ident-not-found") == 1
    assert vec(rep)["A1b"] == ("measured", 16, 17)


# ── determinism ──────────────────────────────────────────────────────────────────────────────────────────────
def dump(rep: Report) -> str:
    return json.dumps(cli.report_to_dict(rep), sort_keys=True)


def test_same_input_same_output(tmp_path: Path) -> None:
    docs, src = copy_fixture(tmp_path)
    assert dump(score(str(docs), str(src))) == dump(score(str(docs), str(src)))


def test_creation_order_and_working_directory_do_not_matter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    for root, order in ((a, sorted), (b, lambda xs: sorted(xs, reverse=True))):
        for p in order(FIXTURE_SOURCE.rglob("*")):
            if p.is_file():
                dest = root / "src" / p.relative_to(FIXTURE_SOURCE)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, dest)
        docs = REPO / "tests" / "fixtures" / "quality" / "python-docs"
        for p in order(docs.rglob("*")):
            if p.is_file():
                dest = root / "docs" / p.relative_to(docs)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, dest)
    monkeypatch.chdir(tmp_path)
    first = dump(score(str(a / "docs"), str(a / "src")))
    monkeypatch.chdir(a)
    second = dump(score(str(b / "docs"), str(b / "src")))
    assert first == second


# ── what the output may carry ────────────────────────────────────────────────────────────────────────────────
def test_output_never_carries_text_from_the_documents_or_the_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs = {
        "we ird$name.md": (
            "# zq9 heading canary\n\n"
            "The `zq9_canary_ident` function and zq9CanaryWord are described here (a.py:1).\n\n"
            "A claim with the number 987654 and the quote \"zq9 quoted canary\" has no real support (a.py:2).\n\n"
            "See [x](zq9_missing_target.md#zq9-anchor) and [y](#zq9-nope).\n\n"
            "## Sources\n\nzq9_listed_canary.py\n"),
    }
    src = {"a.py": "zq9_source_canary = 1\nsecond line\n"}
    write_tree(tmp_path / "docs", docs)
    write_tree(tmp_path / "src", src)
    for extra in ([], ["--json"]):
        assert cli.main(["score", "--docs", str(tmp_path / "docs"), "--source", str(tmp_path / "src"), *extra]) == 0
        out = capsys.readouterr().out
        assert "zq9" not in out and "987654" not in out
        assert "we ird?name.md" in out or "--json" not in extra       # a path is printed, made safe
    rep = score(str(tmp_path / "docs"), str(tmp_path / "src"))
    assert {"ident-not-found", "link-target-missing", "link-anchor-missing", "sources-file-missing"} <= set(rules(rep))
    assert all(set(vars(f)) == {"rule", "message", "path", "line"} for f in rep.findings)
    assert all("zq9" not in f.message and "zq9" not in f.path for f in rep.findings)


def test_the_mount_in_the_output_is_made_safe_to_print(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_tree(repo, {"a.py": "x = 1\n"})
    write_tree(repo / "d$ocs;`x`", {"d.md": "# T\n\nThe thing is described here (a.py:1).\n"})
    rep = score(str(repo / "d$ocs;`x`"), str(repo))
    assert rep.stats["docs_mount"] == "d?ocs??x?"


def test_component_details_are_numbers_flags_and_short_fixed_words(base: Report) -> None:
    for c in base.result.components:
        for k, v in c.detail.items():
            assert isinstance(v, (int, float, bool)) or (isinstance(v, str) and len(v) <= 40), (c.id, k)


# ── the command ──────────────────────────────────────────────────────────────────────────────────────────────
def test_cli_json_and_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = copy_fixture(tmp_path)
    assert cli.main(["score", "--docs", str(docs), "--source", str(src), "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["version"] == "DQ-0.3.0" and d["score"] is not None and d["evidence"] == pytest.approx(80 / 90, abs=1e-4)
    assert [c["id"] for c in d["components"]] == list(DEFAULT_WEIGHTS) and d["findings"] == []
    assert d["stats"]["docs"] == 3 and d["weights_custom"] is False
    assert cli.main(["score", "--docs", str(docs), "--source", str(src)]) == 0
    text = capsys.readouterr().out
    assert text.startswith("DQ-0.3.0  score: 0.") and all(c in text for c in ("A3", "A4", "B1", "B2", "B3", "A1b"))
    assert "findings: none" in text


def test_cli_exit_is_zero_even_when_there_is_no_score(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_tree(tmp_path / "docs", {"d.md": "# nothing here\n"})
    write_tree(tmp_path / "src", {"a.py": "x = 1\n"})
    assert cli.main(["score", "--docs", str(tmp_path / "docs"), "--source", str(tmp_path / "src"), "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["score"] is None and d["evidence"] < 0.7


def test_cli_io_errors_are_exit_two_and_echo_no_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    secret_dir = tmp_path / "zq9_no_such_dir"
    assert cli.main(["score", "--docs", str(secret_dir), "--source", str(tmp_path)]) == 2
    assert cli.main(["score", "--docs", str(tmp_path), "--source", str(secret_dir)]) == 2
    err = capsys.readouterr().err
    assert "ScoreInputError" in err and "zq9" not in err
    f = tmp_path / "afile"
    f.write_text("x")
    assert cli.main(["score", "--docs", str(f), "--source", str(tmp_path)]) == 2


def test_cli_usage_errors_are_exit_two() -> None:
    for argv in ([], ["score"], ["score", "--docs", "x"], ["score", "--bogus"], ["nope"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 2


def test_cli_weights_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs, src = copy_fixture(tmp_path)
    w = tmp_path / "w.json"
    w.write_text(json.dumps({cid: 0 for cid in DEFAULT_WEIGHTS} | {"C2": 1}))
    assert cli.main(["score", "--docs", str(docs), "--source", str(src), "--weights", str(w), "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["weights_custom"] is True and d["score"] == pytest.approx(18 / 26, abs=1e-4)
    w.write_text("{}")
    assert cli.main(["score", "--docs", str(docs), "--source", str(src), "--weights", str(w)]) == 2
    assert "ValueError" in capsys.readouterr().err
    w.write_text(json.dumps({"A1a": 0, "A1b": 0, "A2": 0, "C1": 0, "C2": 1}))        # the five ids of DQ-0.1.0 are refused
    assert cli.main(["score", "--docs", str(docs), "--source", str(src), "--weights", str(w)]) == 2
    assert "ValueError" in capsys.readouterr().err
    w.write_text(json.dumps({"A1a": 0, "A1b": 0, "A2": 0, "A3": 0, "B3": 0, "C1": 0, "C2": 1}))     # so are the seven of DQ-0.2.0
    assert cli.main(["score", "--docs", str(docs), "--source", str(src), "--weights", str(w)]) == 2
    assert "ValueError" in capsys.readouterr().err
    assert cli.main(["score", "--docs", str(docs), "--source", str(src), "--weights", str(tmp_path / "gone.json")]) == 2


def test_cli_findings_are_capped_but_counted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = "# T\n\n" + "\n\n".join(f"The thing number {i} is described here (ghost.py:{i})." for i in range(1, 701)) + "\n"
    write_tree(tmp_path / "docs", {"d.md": text})
    write_tree(tmp_path / "src", {"a.py": "x = 1\n"})
    assert cli.main(["score", "--docs", str(tmp_path / "docs"), "--source", str(tmp_path / "src"), "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert len(d["findings"]) == 500 and d["findings_truncated"] > 0 and d["findings_by_rule"]["cite-file-missing"] == 700


def test_running_the_module_as_a_command(tmp_path: Path) -> None:
    docs, src = copy_fixture(tmp_path)
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO)}
    hostile = tmp_path / "cwd"
    hostile.mkdir()
    (hostile / "json.py").write_text("raise SystemExit('shadowed')\n")      # -P keeps the working directory off sys.path
    r = subprocess.run([sys.executable, "-P", "-m", "docugen.quality", "score", "--docs", str(docs), "--source", str(src),
                        "--json"], capture_output=True, text=True, env=env, cwd=hostile, check=False)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["version"] == "DQ-0.3.0"
    bad = subprocess.run([sys.executable, "-P", "-m", "docugen.quality", "score", "--docs", str(tmp_path / "gone"),
                          "--source", str(src)], capture_output=True, text=True, env=env, check=False)
    assert bad.returncode == 2


# ── limits ───────────────────────────────────────────────────────────────────────────────────────────────────
class FakeClock:
    """Reads 0 for the first ``alive`` calls and a huge time after that."""

    def __init__(self, alive: int) -> None:
        self.calls = 0
        self.alive = alive

    def __call__(self) -> float:
        self.calls += 1
        return 0.0 if self.calls <= self.alive else 1e9


def test_a_run_that_is_out_of_time_has_no_score_and_no_zeros(tmp_path: Path) -> None:
    docs, src = copy_fixture(tmp_path)
    rep = score(str(docs), str(src), budget=Budget(40.0, FakeClock(1)))      # the first read (the deadline) is on time
    assert rep.result.score is None
    assert all(c.status == "not_measured" and c.value is None and c.detail["budget_exceeded"] is True for c in rep.result.components)


@pytest.mark.parametrize("alive", list(range(1, 80, 3)))
def test_running_out_of_time_at_any_point_leaves_honest_components(tmp_path: Path, alive: int) -> None:
    docs, src = copy_fixture(tmp_path)
    rep = score(str(docs), str(src), budget=Budget(40.0, FakeClock(alive)))
    full = score(str(docs), str(src))
    for c in rep.result.components:
        if c.status == "measured":
            same = full.result.component(c.id)
            assert (c.k, c.n, c.value) == (same.k, same.n, same.value)       # a number, when there is one, is the real one
        elif c.status == "not_applicable":
            assert full.result.component(c.id).status == "not_applicable" and c.value is None   # nothing to look at, in either run
        else:
            assert c.status == "not_measured" and c.value is None
    assert rep.result.score is None or rep.result.evidence >= 0.7


def test_a_generous_budget_gives_the_same_answer_as_the_default(tmp_path: Path) -> None:
    docs, src = copy_fixture(tmp_path)
    assert dump(score(str(docs), str(src), budget=Budget(40.0, FakeClock(10**9)))) == dump(score(str(docs), str(src)))


def test_a_document_over_two_mebibytes_makes_everything_not_measured(tmp_path: Path) -> None:
    write_tree(tmp_path / "docs", {"big.md": "# T\n\n" + ("The thing is described here (a.py:1).\n\n" * 60000)})
    write_tree(tmp_path / "src", {"a.py": "x = 1\n"})
    rep = score(str(tmp_path / "docs"), str(tmp_path / "src"))
    assert rep.result.score is None and all(c.status == "not_measured" for c in rep.result.components)


def test_five_thousand_source_files_score_in_under_ten_seconds(tmp_path: Path) -> None:
    src = tmp_path / "src"
    for i in range(50):
        d = src / f"pkg{i:02d}"
        d.mkdir(parents=True)
        for j in range(100):
            (d / f"mod{j:03d}.py").write_text("".join(f"def func_{i}_{j}_{k}():\n    return {k}\n\n" for k in range(10)))
    sentences = [f"The function `func_0_0_{k}` is defined near the top of the module (pkg00/mod000.py:{3 * k + 1}-{3 * k + 2})."
                 for k in range(10)]
    sentences.append("The helper `never_defined_anywhere` is described here (pkg00/mod000.py:1).")  # forces a read of every file
    write_tree(tmp_path / "docs", {"d.md": "# T\n\n" + "\n\n".join(sentences) + "\n\n## Sources\n\npkg00/mod000.py\n"})
    assert sum(1 for _ in src.rglob("*.py")) == 5000
    t0 = time.perf_counter()
    rep = score(str(tmp_path / "docs"), str(src))
    elapsed = time.perf_counter() - t0
    assert elapsed < 10.0, elapsed
    a2 = rep.result.component("A2")
    assert a2.detail["files_read"] == 5000 and a2.k == a2.n - 1


# ── what the package may import and call ─────────────────────────────────────────────────────────────────────
FORBIDDEN_IMPORTS = {"random", "secrets", "uuid", "datetime", "subprocess", "socket", "urllib.request", "urllib.error",
                     "http", "ftplib", "importlib", "runpy", "ctypes", "pickle", "marshal", "shelve", "multiprocessing",
                     "threading", "asyncio", "ssl", "smtplib", "xmlrpc", "webbrowser", "tempfile", "shutil"}


def quality_modules() -> list[Path]:
    return sorted(QUALITY.glob("*.py"))


# The benchmark's tool (planted.py, bench.py) is not the scorer: it plants errors with a SEEDED random.Random and makes
# temporary copies. These are the only imports from the forbidden list it may make, and the scorer may not use them.
BENCH_MODULES = ("planted.py", "bench.py")
BENCH_EXEMPT = {"planted.py": {"random", "tempfile"}, "bench.py": set()}


@pytest.mark.parametrize("path", quality_modules(), ids=lambda p: p.name)
def test_modules_use_only_the_standard_library_and_no_execution(path: Path) -> None:
    tree = ast.parse(path.read_text(), filename=str(path))
    exempt = BENCH_EXEMPT.get(path.name, set())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:                                   # relative: inside docugen
                assert node.level <= 2 and (node.level == 1 or (node.module or "").startswith("verify")), ast.dump(node)
                continue
            mods = [node.module or ""]
        else:
            if isinstance(node, ast.Name):
                assert node.id not in {"eval", "exec", "__import__", "compile"}, (path.name, node.id)
            continue
        for m in mods:
            assert m.split(".")[0] in sys.stdlib_module_names or m == "__future__", (path.name, m)
            assert m in exempt or (m not in FORBIDDEN_IMPORTS and m.split(".")[0] not in FORBIDDEN_IMPORTS), (path.name, m)


def test_the_scorer_does_not_import_the_benchmark_tools() -> None:
    """The scorer draws no random number and makes no copy: nothing it imports may reach planted.py or bench.py."""
    for path in quality_modules():
        if path.name in BENCH_MODULES:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level:
                names = {(node.module or "").split(".")[0]} | {a.name for a in node.names}
                assert not names & {"planted", "bench"}, path.name
            elif isinstance(node, ast.Import):
                assert not any(a.name.endswith((".planted", ".bench")) for a in node.names), path.name


@pytest.mark.parametrize("name", BENCH_MODULES)
def test_the_benchmark_uses_only_a_seeded_random_generator(name: str) -> None:
    """Only ``random.Random(seed)``: never the module-level generator, which anything else could reseed or drain."""
    tree = ast.parse((QUALITY / name).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "random", name
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "random":
            assert node.attr == "Random", (name, node.attr)


def test_only_the_budget_reads_a_clock() -> None:
    users = [p.name for p in quality_modules() if any(
        isinstance(n, (ast.Import, ast.ImportFrom)) and "time" in [a.name for a in getattr(n, "names", [])] + [getattr(n, "module", None)]
        for n in ast.walk(ast.parse(p.read_text())))]
    assert users == ["fs.py"]


def test_no_third_party_module_is_needed_to_import_the_package() -> None:
    code = ("import sys\nsys.modules['pytest'] = None\nimport docugen.quality as q\n"
            "bad = [m for m in sys.modules if m.split('.')[0] in {'numpy','yaml','requests','pydantic'}]\nassert not bad, bad\n"
            "print(q.VERSION)\n")
    r = subprocess.run([sys.executable, "-P", "-c", code], capture_output=True, text=True,
                       env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO)}, check=False)
    assert r.returncode == 0 and r.stdout.strip() == "DQ-0.3.0", r.stderr


def test_aggregate_is_the_only_place_the_score_is_made(base: Report) -> None:
    again = aggregate(list(base.result.components))
    assert again.score == base.result.score and again.evidence == base.result.evidence


def test_the_checks_stop_when_the_budget_is_spent(tmp_path: Path) -> None:
    from docugen.quality.fs import BudgetExceeded
    from docugen.quality.mdparse import ParsedDoc

    with pytest.raises(BudgetExceeded):
        citations.statements([ParsedDoc("d.md")], Budget(40.0, FakeClock(1)))
    Budget(40.0, FakeClock(10**9)).check()                                  # and does not stop a run that has time

"""The collector of the rating protocol: the lock first, then the scorer's output as contracted."""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import math
import re
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from docugen.quality import citations
from docugen.quality.model import DEFAULT_WEIGHTS, VERSION
from docugen.quality.rating import collect, locks
from docugen.quality.score import score
from tests.quality.util import FIXTURE_DOCS, FIXTURE_SOURCE, numbered_source, write_tree

BATCH = "b1"
REPO_A = "acme/secret-repo"
REPO_B = "acme/other-repo"
REPO_C = "acme/third-repo"
ANALYSIS = Path("/home/user/wt-q-analysis/docugen/quality/rating/analysis.py")
CLASSES = {1.0: "SUPPORTED", 0.5: "PARTLY", 0.0: "NOT_SUPPORTED"}

# three sentences on ONE line (so the column tells them apart: supported, partly, not supported), an
# item, and two items the scorer does not judge (no citation; a citation but nothing to check)
LINE_3 = [
    f"The setting `value_{n}` is read in a.py:5 when the module loads." for n in ("05", "30", "99")
]
DOC_A = (
    "# Title\n\n"
    + " ".join(LINE_3)
    + """

- The setting `value_07` is read in a.py:7 and the module is then ready.
- A plain sentence about nothing that carries no token at all in it.
- Another one with `value_10` named but no citation anywhere in this item.

## Sources

- a.py:5
"""
)
# a sentence over two lines (col -1), one whose only cited file is binary (not judged), one with
# no token to check
DOC_C = """# Title

The setting `value_05` is read in a.py:5 when the module
loads and then the rest of it is ready for use.

The module `blob.py` is described in blob.py:1 and is a plain data file here.

The module is described in a.py:5 and is plain text only here as well.
"""


def sentences_a() -> list[tuple[int, str]]:
    """(column, text) of the three sentences of line 3 of DOC_A, found by plain search."""
    line = DOC_A.split("\n")[2]
    return [(line.find(t), t) for t in LINE_3]


@dataclasses.dataclass
class World:
    root: Path
    split: Path
    sessions: Path
    index: Path
    ratings: Path
    locks: Path
    out: Path

    def argv(self, **over: str) -> list[str]:
        vals = {
            "--split": self.split,
            "--sessions": self.sessions,
            "--index": self.index,
            "--batch": BATCH,
            "--ratings-file": self.ratings,
            "--locks": self.locks,
            "--out": self.out,
        }
        vals.update({k: v for k, v in over.items()})
        return [x for k, v in vals.items() for x in (k, str(v))]


def stmt(sid: str, n: int, doc: str, line: int, col: int) -> dict[str, Any]:
    return {
        "item_id": f"{sid}:{n}",
        "session": sid,
        "doc": doc,
        "line": line,
        "col": col,
        "doc_type": "readme",
        "cited": True,
    }


def build(tmp_path: Path, *, lock: bool = True) -> World:
    root = tmp_path / "w"
    sessions = root / "sessions"
    write_tree(sessions / "s001" / "docs", {"README.md": DOC_A})
    write_tree(sessions / "s001" / "src", numbered_source())
    shutil.copytree(FIXTURE_DOCS, sessions / "s002" / "docs")
    shutil.copytree(FIXTURE_SOURCE, sessions / "s002" / "src")
    src_c = numbered_source()
    src_c["blob.py"] = "value_01 = 1\x00\x00\n"
    write_tree(sessions / "s003" / "docs", {"README.md": DOC_C})
    write_tree(sessions / "s003" / "src", src_c)

    cols = [c for c, _ in sentences_a()]
    index = {
        "version": 1,
        "batch": BATCH,
        "sessions": ["s001", "s002", "s003"],
        "statements": sorted(
            [
                stmt("s001", 1, "README.md", 3, cols[0]),
                stmt("s001", 2, "README.md", 3, cols[1]),
                stmt("s001", 3, "README.md", 3, cols[2]),
                stmt("s001", 4, "README.md", 5, 2),
                stmt("s001", 5, "README.md", 6, 2),
                stmt("s001", 6, "README.md", 7, 2),
                stmt("s003", 1, "README.md", 3, -1),
                stmt("s003", 2, "README.md", 6, 0),
                stmt("s003", 3, "README.md", 8, 0),
            ],
            key=lambda s: s["item_id"],
        ),
    }
    split = {
        "version": 1,
        "seed": 7,
        "pool_sha256": "0" * 64,
        "shortfalls": [],
        "sessions": [
            {"session": "s001", "repo": REPO_A, "side": "held_out"},
            {"session": "s002", "repo": REPO_B, "side": "calibration"},
            {"session": "s003", "repo": REPO_C, "side": "held_out"},
            {"session": "s004", "repo": "acme/not-in-this-batch", "side": "held_out"},
        ],
    }
    w = World(
        root,
        root / "split.json",
        sessions,
        root / "index.json",
        root / "ratings-b1.csv",
        root / "locks.json",
        root / "scores.json",
    )
    w.split.write_text(json.dumps(split))
    w.index.write_text(json.dumps(index))
    w.ratings.write_text("item_id,kind,batch,rated_on,rating,label,note\n")
    if lock:
        locks.add_lock(str(w.locks), "ratings", BATCH, str(w.ratings), "2026-12-06")
    return w


def run(
    w: World, capsys: pytest.CaptureFixture[str] | None = None, **over: str
) -> tuple[int, str, str]:
    code = collect.main(w.argv(**over))
    if capsys is None:
        return code, "", ""
    cap = capsys.readouterr()
    return code, cap.out, cap.err


@pytest.fixture
def no_scorer(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any way into the scorer records itself and fails: a refusal must leave this list empty."""
    calls: list[str] = []

    def door() -> None:
        calls.append("_scorer")
        raise AssertionError("the scorer was reached")

    def entry(*a: object, **k: object) -> None:
        calls.append("score")
        raise AssertionError("the scorer was called")

    monkeypatch.setattr(collect, "_scorer", door)
    # the package re-exports the function under the module's name, so the module is fetched by name
    monkeypatch.setattr(importlib.import_module("docugen.quality.score"), "score", entry)
    monkeypatch.setattr(citations, "statements", entry)
    monkeypatch.setattr(citations, "support_score", entry)
    return calls


def load(w: World) -> dict[str, Any]:
    return json.loads(w.out.read_text())


# ── a validator written from the analysis module's INPUTS paragraph ─────────────────────────────
def validate_scores(obj: object) -> None:
    assert isinstance(obj, dict) and set(obj) == {"scorer_version", "sessions", "statements"}
    assert isinstance(obj["scorer_version"], str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,39}", obj["scorer_version"]
    )
    assert isinstance(obj["sessions"], dict)
    for sid, entry in obj["sessions"].items():
        assert re.fullmatch(r"[^\s:,;\"\\\x00-\x1f\x7f]{1,200}", sid)
        assert set(entry) == {"score", "repo", "side", "components"}
        assert entry["score"] is None or (
            isinstance(entry["score"], (int, float)) and math.isfinite(entry["score"])
        )
        assert isinstance(entry["repo"], str) and entry["repo"]
        assert entry["side"] in ("calibration", "held_out")
        for name, value in entry["components"].items():
            assert re.fullmatch(r"[A-Za-z][A-Za-z0-9_.+-]{0,39}", name)
            assert value is None or (isinstance(value, (int, float)) and 0.0 <= value <= 1.0)
    assert isinstance(obj["statements"], dict)
    for item_id, entry in obj["statements"].items():
        m = re.fullmatch(r"(.+):([0-9]+)", item_id)
        assert m and m.group(1) in obj["sessions"]
        assert set(entry) == {"class"} and entry["class"] in (
            "SUPPORTED",
            "PARTLY",
            "NOT_SUPPORTED",
        )


def load_analysis() -> ModuleType:
    """The analysis module of the sibling worktree, loaded by path under its own name."""
    spec = importlib.util.spec_from_file_location("analysis_under_test", ANALYSIS)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["analysis_under_test"] = mod  # a dataclass reads its module while it is built
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop("analysis_under_test", None)
        raise
    return mod


# ── the output ──────────────────────────────────────────────────────────────────────────────────
def test_the_output_is_in_the_contract_form_and_the_scorers_own_numbers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build(tmp_path)
    code, out, err = run(w, capsys)
    assert code == 0 and err == ""
    obj = load(w)
    validate_scores(obj)
    text = w.out.read_text()
    assert text == json.dumps(obj, indent=2, sort_keys=True) + "\n"
    assert obj["scorer_version"] == VERSION
    assert set(obj["sessions"]) == {
        "s001",
        "s002",
        "s003",
    }  # s004 is in the split, not in the batch
    assert (obj["sessions"]["s001"]["repo"], obj["sessions"]["s001"]["side"]) == (
        REPO_A,
        "held_out",
    )
    assert (obj["sessions"]["s002"]["repo"], obj["sessions"]["s002"]["side"]) == (
        REPO_B,
        "calibration",
    )
    # the whole-session numbers are what the scorer gives, unrounded
    rep = score(str(FIXTURE_DOCS), str(FIXTURE_SOURCE))
    s2 = obj["sessions"]["s002"]
    assert rep.result.score is not None and s2["score"] == rep.result.score
    assert set(s2["components"]) == set(DEFAULT_WEIGHTS)
    for comp in rep.result.components:
        assert s2["components"][comp.id] == comp.value
    # a component the scorer did not measure or finds not applicable is null, not 0
    assert s2["components"]["A3"] is None and s2["components"]["A4"] is None
    # too little evidence: no score, and that is null, not 0
    assert obj["sessions"]["s001"]["score"] is None
    assert out == "collect: sessions=3 null_scores=2 statements=9 judged=5 unjudged=4\n"


def test_a_statement_is_found_by_doc_line_and_column_and_gets_the_scorers_own_class(
    tmp_path: Path,
) -> None:
    w = build(tmp_path)
    assert collect.main(w.argv()) == 0
    got = load(w)["statements"]
    # the scorer's own per-statement scores for the document, in the order it judged them
    rep = score(str(w.sessions / "s001" / "docs"), str(w.sessions / "s001" / "src"))
    own = [(s.line, s.score) for s in rep.statement_scores]
    assert own == [(3, 1.0), (3, 0.5), (3, 0.0), (5, 1.0)]
    # three sentences on one line, three different classes: only the column can tell them apart
    assert [got[f"s001:{n}"]["class"] for n in (1, 2, 3, 4)] == [CLASSES[sc] for _, sc in own]
    assert [got[f"s001:{n}"]["class"] for n in (1, 2, 3)] == [
        "SUPPORTED",
        "PARTLY",
        "NOT_SUPPORTED",
    ]
    # the same statement asked for at a column where none starts has no entry
    w2 = build(tmp_path / "again")
    index = json.loads(w2.index.read_text())
    for s in index["statements"]:
        if s["item_id"] == "s001:2":
            s["col"] += 1
    w2.index.write_text(json.dumps(index))
    assert collect.main(w2.argv()) == 0
    again = load(w2)["statements"]
    assert "s001:2" not in again and again["s001:1"] == got["s001:1"]


def test_a_statement_the_scorer_does_not_judge_has_no_entry(tmp_path: Path) -> None:
    w = build(tmp_path)
    assert collect.main(w.argv()) == 0
    got = load(w)["statements"]
    # uncited (s001:5), a citation but nothing to check (s001:6, s003:3), every cited file
    # unreadable (s003:2)
    for item in ("s001:5", "s001:6", "s003:2", "s003:3"):
        assert item not in got
    assert sorted(got) == ["s001:1", "s001:2", "s001:3", "s001:4", "s003:1"]


def test_a_statement_over_two_lines_is_found_at_column_minus_one(tmp_path: Path) -> None:
    w = build(tmp_path)
    assert collect.main(w.argv()) == 0
    assert load(w)["statements"]["s003:1"] == {"class": "SUPPORTED"}


def test_the_support_the_collector_derives_is_checked_against_the_scorers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    w = build(tmp_path)
    real = collect._scorer()
    monkeypatch.setattr(
        collect, "_scorer", lambda: dataclasses.replace(real, support_score=lambda *a, **k: 0.0)
    )
    code, out, err = run(w, capsys)
    assert (code, out, err) == (2, "", "collect: support_mismatch\n")
    assert not w.out.exists()


def test_a_support_value_that_is_not_one_of_the_three_is_refused() -> None:
    assert [collect.class_of(v) for v in (1.0, 0.5, 0.0)] == [
        "SUPPORTED",
        "PARTLY",
        "NOT_SUPPORTED",
    ]
    for bad in (0.25, 2.0, -0.0 + 0.1):
        with pytest.raises(collect.CollectError) as err:
            collect.class_of(bad)
        assert err.value.word == "bad_support"


def test_the_same_inputs_give_the_same_bytes(tmp_path: Path) -> None:
    w = build(tmp_path)
    assert collect.main(w.argv()) == 0
    first = w.out.read_bytes()
    other = w.root / "scores2.json"
    assert collect.main(w.argv(**{"--out": str(other)})) == 0
    assert other.read_bytes() == first
    # the order of the sessions and statements in the index does not change the output
    index = json.loads(w.index.read_text())
    index["sessions"].reverse()
    index["statements"].reverse()
    w.index.write_text(json.dumps(index))
    third = w.root / "scores3.json"
    assert collect.main(w.argv(**{"--out": str(third)})) == 0
    assert third.read_bytes() == first


def test_the_output_is_accepted_by_a_validator_and_by_the_analysis_module(tmp_path: Path) -> None:
    w = build(tmp_path)
    assert collect.main(w.argv()) == 0
    validate_scores(load(w))
    if not ANALYSIS.is_file():
        pytest.skip("the analysis worktree is not on this machine")
    try:
        analysis = load_analysis()
        scores = analysis.load_scores(str(w.out))
    finally:
        sys.modules.pop("analysis_under_test", None)
    assert scores.version == VERSION
    assert set(scores.sessions) == {"s001", "s002", "s003"}
    assert scores.sessions["s002"].side == "calibration" and scores.sessions["s001"].score is None
    assert sorted(scores.statements) == ["s001:1", "s001:2", "s001:3", "s001:4", "s003:1"]
    assert scores.statements["s001:3"] == 0 and scores.statements["s001:1"] == 2


def test_a_custom_weights_file_is_used(tmp_path: Path) -> None:
    w = build(tmp_path)
    assert collect.main(w.argv()) == 0
    default = load(w)["sessions"]["s002"]["score"]
    weights = {
        k: (0.0 if k == "B3" else v) for k, v in DEFAULT_WEIGHTS.items()
    }  # B3 is 0.0 on the fixture
    wf = w.root / "weights.json"
    wf.write_text(json.dumps(weights))
    assert collect.main(w.argv(**{"--weights": str(wf), "--out": str(w.root / "w.json")})) == 0
    custom = json.loads((w.root / "w.json").read_text())["sessions"]["s002"]["score"]
    expected = score(
        str(FIXTURE_DOCS), str(FIXTURE_SOURCE), weights=weights, weights_custom=True
    ).result.score
    assert custom == expected and custom != default


def test_a_bad_weights_file_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    w = build(tmp_path)
    wf = w.root / "weights.json"
    for body in ("not json", json.dumps({"A1a": 1})):
        wf.write_text(body)
        assert run(w, capsys, **{"--weights": str(wf)}) == (2, "", "collect: bad_weights\n")
    assert run(w, capsys, **{"--weights": str(w.root / "none.json")}) == (
        2,
        "",
        "collect: bad_weights\n",
    )
    assert not w.out.exists()


# ── the lock comes first ────────────────────────────────────────────────────────────────────────
def test_it_refuses_when_the_ratings_are_not_locked_and_never_reaches_the_scorer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_scorer: list[str]
) -> None:
    w = build(tmp_path, lock=False)
    assert run(w, capsys) == (2, "", "collect: locks: no_locks_file\n")
    # a locks file that has other entries, but none for these ratings
    locks.add_lock(str(w.locks), "split", None, str(w.split), "2026-12-06")
    assert run(w, capsys) == (2, "", "collect: locks: not_locked\n")
    assert no_scorer == [] and not w.out.exists()


def test_it_refuses_when_the_ratings_file_changed_after_the_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_scorer: list[str]
) -> None:
    w = build(tmp_path)
    w.ratings.write_text(w.ratings.read_text() + "s001:1,statement,b1,2026-12-06,2,SUPPORTED,\n")
    assert run(w, capsys) == (2, "", "collect: locks: changed\n")
    w.ratings.unlink()
    assert run(w, capsys) == (2, "", "collect: locks: missing_file\n")
    assert no_scorer == [] and not w.out.exists()


def test_a_lock_of_another_batch_or_another_role_does_not_unlock_this_batch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_scorer: list[str]
) -> None:
    w = build(tmp_path, lock=False)
    locks.add_lock(str(w.locks), "ratings", "b2", str(w.ratings), "2026-12-06")
    locks.add_lock(str(w.locks), "addenda", BATCH, str(w.ratings), "2026-12-06")
    locks.add_lock(str(w.locks), "packets", BATCH, str(w.ratings), "2026-12-06")
    assert run(w, capsys) == (2, "", "collect: locks: not_locked\n")
    assert no_scorer == [] and not w.out.exists()


def test_a_bad_batch_name_is_refused_before_the_scorer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_scorer: list[str]
) -> None:
    w = build(tmp_path)
    assert run(w, capsys, **{"--batch": "../b1"}) == (2, "", "collect: locks: bad_batch\n")
    assert no_scorer == []


def test_the_lock_is_checked_before_the_other_inputs_are_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_scorer: list[str]
) -> None:
    w = build(tmp_path, lock=False)
    w.split.write_text("not json")
    # unlocked AND a bad split: the lock is the answer, because it comes first
    assert run(w, capsys) == (2, "", "collect: locks: no_locks_file\n")


def test_the_scorer_is_reached_once_the_lock_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = build(tmp_path)
    seen: list[str] = []
    real = collect._scorer

    def door() -> collect.Scorer:
        seen.append("door")
        return real()

    monkeypatch.setattr(collect, "_scorer", door)
    assert collect.main(w.argv()) == 0
    assert seen == ["door"]


# ── bad inputs ──────────────────────────────────────────────────────────────────────────────────
def edit(path: Path, fn: Any) -> None:
    data = json.loads(path.read_text())
    fn(data)
    path.write_text(json.dumps(data))


@pytest.mark.parametrize(
    ("what", "word"),
    [
        ("split_not_json", "bad_split"),
        ("split_version", "bad_split"),
        ("split_side", "bad_split"),
        ("split_repeat", "bad_split"),
        ("split_id", "bad_split"),
        ("split_repo", "bad_split"),
        ("index_not_json", "bad_index"),
        ("index_version", "bad_index"),
        ("index_batch", "batch_mismatch"),
        ("index_unknown_session", "unknown_session"),
        ("index_foreign_item", "bad_index"),
        ("index_item_session", "bad_index"),
        ("index_line", "bad_index"),
        ("index_col", "bad_index"),
        ("index_repeat_item", "bad_index"),
        ("index_bool_line", "bad_index"),
        ("missing_docs", "missing_session_dir"),
        ("missing_src", "missing_session_dir"),
    ],
)
def test_bad_inputs_are_refused_with_a_fixed_word_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], what: str, word: str
) -> None:
    w = build(tmp_path)
    s0 = lambda d: d["statements"][0]  # noqa: E731
    mutate = {
        "split_not_json": lambda: w.split.write_text("{"),
        "split_version": lambda: edit(w.split, lambda d: d.update(version=2)),
        "split_side": lambda: edit(w.split, lambda d: d["sessions"][0].update(side="both")),
        "split_repeat": lambda: edit(
            w.split, lambda d: d["sessions"].append(dict(d["sessions"][0]))
        ),
        "split_id": lambda: edit(w.split, lambda d: d["sessions"][0].update(session="../x")),
        "split_repo": lambda: edit(w.split, lambda d: d["sessions"][0].update(repo="")),
        "index_not_json": lambda: w.index.write_text("["),
        "index_version": lambda: edit(w.index, lambda d: d.update(version=0)),
        "index_batch": lambda: edit(w.index, lambda d: d.update(batch="other")),
        "index_unknown_session": lambda: edit(w.index, lambda d: d["sessions"].append("s999")),
        "index_foreign_item": lambda: edit(
            w.index, lambda d: d["statements"].append(stmt("s004", 1, "README.md", 3, 0))
        ),
        "index_item_session": lambda: edit(w.index, lambda d: s0(d).update(session="s002")),
        "index_line": lambda: edit(w.index, lambda d: s0(d).update(line=0)),
        "index_col": lambda: edit(w.index, lambda d: s0(d).update(col=-2)),
        "index_repeat_item": lambda: edit(w.index, lambda d: d["statements"].append(dict(s0(d)))),
        "index_bool_line": lambda: edit(w.index, lambda d: s0(d).update(line=True)),
        "missing_docs": lambda: shutil.rmtree(w.sessions / "s002" / "docs"),
        "missing_src": lambda: shutil.rmtree(w.sessions / "s003" / "src"),
    }
    mutate[what]()
    assert run(w, capsys) == (2, "", f"collect: {word}\n")
    assert not w.out.exists()


def test_a_session_of_the_split_that_is_not_in_the_batch_is_not_scored(tmp_path: Path) -> None:
    w = build(tmp_path)  # s004 is in the split and has no directory: it is not an error
    assert not (w.sessions / "s004").exists()
    assert collect.main(w.argv()) == 0
    assert "s004" not in load(w)["sessions"]


def test_a_failed_write_is_a_fixed_word(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    w = build(tmp_path)
    assert run(w, capsys, **{"--out": str(w.root / "no" / "such" / "scores.json")}) == (
        2,
        "",
        "collect: write_failed\n",
    )
    assert sorted(p.name for p in w.root.iterdir() if p.name.startswith(".scores")) == []


def test_a_usage_error_is_a_fixed_word(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        collect.main(["--split", "x", "--secret-looking-argument"])
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert err.rstrip().endswith("collect: usage") and "secret-looking" not in err


def test_an_unexpected_error_prints_only_its_class(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    w = build(tmp_path)

    def boom() -> None:
        raise KeyError("a line of a document that must not be printed")

    monkeypatch.setattr(collect, "_scorer", boom)
    assert run(w, capsys) == (2, "", "collect: error KeyError\n")


def test_nothing_of_the_sessions_is_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = build(tmp_path)
    code, out, err = run(w, capsys)
    assert code == 0
    shown = out + err
    for secret in ("acme", "secret-repo", "setting", "value_05", "README", str(tmp_path), "a.py"):
        assert secret not in shown
    assert re.fullmatch(r"collect: [a-z_]+=[0-9]+( [a-z_]+=[0-9]+)*\n", out)


def test_the_collector_edits_nothing_it_reads(tmp_path: Path) -> None:
    w = build(tmp_path)

    def snapshot() -> dict[str, bytes]:
        return {
            str(p.relative_to(w.root)): p.read_bytes()
            for p in sorted(w.root.rglob("*"))
            if p.is_file()
        }

    before = snapshot()
    assert collect.main(w.argv()) == 0
    after = snapshot()
    assert set(after) - set(before) == {"scores.json"}
    assert {k: v for k, v in after.items() if k != "scores.json"} == before


def test_the_scorer_is_called_as_it_is_and_its_modules_are_untouched() -> None:
    """The collector reaches the scorer only by its public entry points."""
    scorer = collect._scorer()
    assert scorer.score is score
    assert scorer.support_score is citations.support_score

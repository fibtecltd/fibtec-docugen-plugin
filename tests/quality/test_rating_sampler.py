"""The rating sampler: statements found as the scorer's extraction finds them, 4 per held-out
session and none per calibration session, the same bytes for the same inputs, a top-up and a
re-rating that follow the protocol, packets that hold no scorer output, caps, links never
followed, and an output directory that is never in the way (protocol sections 1, 3 and 6)."""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from docugen.quality import citations
from docugen.quality.rating import sampler as S
from tests.quality.util import REPO, write_tree

DOC_TYPES_FILES = {
    "README.md": "readme",
    "architecture.md": "architecture",
    "api-reference.md": "api-reference",
    "onboarding.md": "onboarding",
    "notes.md": "other",
}


def doc_text(tag: str) -> str:
    """Two sections of statements, cited and not, as sentences, list items and table rows."""
    out = [f"# {tag} title", "", f"## {tag} first section", ""]
    for i in range(1, 5):
        out.append(
            f"The {tag} first section sentence number {i} reads the queue and writes a row "
            f"(a.py:{i}-{i + 2})."
        )
    out += [
        "",
        f"- the {tag} item {5} has a cited range a.py:{5}-{7}",
        f"- the {tag} item {6} is not cited by anything at all",
        "",
        f"## {tag} second section",
        "",
    ]
    for i in range(7, 11):
        out.append(f"The {tag} second section sentence number {i} has no citation at all.")
    out += [
        "",
        "| Name | What |",
        "|---|---|",
        f"| {tag}-worker | reads the queue and writes the table a.py:9 |",
        f"| {tag}-reader | only reads the queue and checks nothing |",
    ]
    return "\n".join(out) + "\n"


def src_files() -> dict[str, str]:
    return {
        "a.py": "".join(f"line {i} of a.py\n" for i in range(1, 41)),
        "pkg/b.py": "".join(f"line {i} of b.py\n" for i in range(1, 21)),
        "README.txt": "plain text\n",
    }


def make_session(
    root: Path, sid: str, docs: dict[str, str] | None = None, src: dict[str, str] | None = None
) -> None:
    if docs is None:
        docs = {name: doc_text(name.split(".")[0]) for name in DOC_TYPES_FILES}
    shutil.rmtree(root / sid, ignore_errors=True)  # a session is replaced whole, never merged
    write_tree(root / sid / "docs", docs)
    write_tree(root / sid / "src", src if src is not None else src_files())


def write_split(path: Path, sessions: list[tuple[str, str]], seed: int = 20261205) -> Path:
    rows = [{"session": s, "repo": f"owner/{s}", "side": side} for s, side in sessions]
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "seed": seed,
                "pool_sha256": "0" * 64,
                "sessions": rows,
                "shortfalls": [],
            }
        ),
        encoding="utf-8",
    )
    return path


class World:
    """A sessions tree, a split and a place for outputs, all under tmp_path."""

    def __init__(self, tmp_path: Path, held: int = 6, calib: int = 2, seed: int = 20261205) -> None:
        self.tmp = tmp_path
        self.sessions = tmp_path / "sessions"
        self.held = [f"s{i:03d}" for i in range(21, 21 + held)]
        self.calib = [f"s{i:03d}" for i in range(1, 1 + calib)]
        for sid in self.held + self.calib:
            make_session(self.sessions, sid)
        self.split = write_split(
            tmp_path / "split.json",
            [(s, "calibration") for s in self.calib] + [(s, "held_out") for s in self.held],
            seed,
        )
        self._n = 0

    def out(self) -> Path:
        self._n += 1
        return self.tmp / f"out{self._n}"

    def args(self, batch: str, out: Path, *more: str, cmd: str = "packets") -> list[str]:
        return [
            cmd,
            "--split",
            str(self.split),
            "--sessions",
            str(self.sessions),
            "--batch",
            batch,
            "--out",
            str(out),
            *more,
        ]

    def run(self, batch: str = "b1", *more: str, out: Path | None = None) -> tuple[Path, dict]:
        out = out or self.out()
        return out, S.run(self.args(batch, out, *more))


def index_of(out: Path) -> dict:
    return json.loads((out / "index.json").read_text(encoding="utf-8"))


def read_packet(out: Path, item_id: str) -> dict:
    path = out / "packets" / f"{item_id.replace(':', '_')}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def write_ratings(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    """rows: (item_id, kind, label)."""
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(S.RATINGS_HEADER)
        for item_id, kind, label in rows:
            rating = {"SUPPORTED": "2", "PARTLY": "1", "NOT SUPPORTED": "0"}.get(label, "")
            w.writerow([item_id, kind, "b1", "2026-12-06", rating, label, ""])
    return path


# -- the statements are the scorer's -----------------------------------------------------------
def test_min_words_is_imported_from_the_scorer_not_copied() -> None:
    assert S.MIN_WORDS is citations.MIN_WORDS


def test_extraction_gives_the_statements_and_columns_of_the_scorers_own_model(
    tmp_path: Path,
) -> None:
    """The identity (doc, line, col) is `planted.Corpus`'s own for each statement (a join key)."""
    from docugen.quality.planted import Corpus

    docs = dict(DOC_TYPES_FILES)
    docs = {name: doc_text(name.split(".")[0]) for name in docs}
    docs["multi.md"] = (
        "# T\n\nA sentence that runs over\ntwo lines of the file here. And one more short.\n"
        "> quoted statement sentence goes here for words.\n\n"
        "1. numbered item with enough words a.py:2\n"
    )
    make_session(tmp_path / "s", "x", docs)
    mat = S.read_material(os.path.realpath(tmp_path / "s"), "x")
    corpus = Corpus(str(tmp_path / "s" / "x" / "docs"), str(tmp_path / "s" / "x" / "src"))
    want = sorted((s.doc, s.unit.line, s.col) for s in corpus.stmts)
    assert sorted(c.key for c in mat.candidates) == want
    assert any(col == -1 for _, _, col in want)  # a statement over two lines has no column
    assert {c.cited for c in mat.candidates} == {True, False}


def test_short_units_are_not_statements(tmp_path: Path) -> None:
    make_session(
        tmp_path / "s",
        "x",
        {"README.md": "# T\n\nToo short here.\n\n| a | b |\n|---|---|\n| x y | |\n"},
    )
    mat = S.read_material(os.path.realpath(tmp_path / "s"), "x")
    assert (
        mat.candidates == []
    )  # a sentence needs 6 words, a row 3 (the header row is no statement)


def test_a_sentence_repeated_in_a_line_is_one_identity_and_counted(tmp_path: Path) -> None:
    text = "# T\n\nThe same sentence of seven words here. The same sentence of seven words here.\n"
    make_session(tmp_path / "s", "x", {"README.md": text})
    mat = S.read_material(os.path.realpath(tmp_path / "s"), "x")
    assert len(mat.candidates) == 1 and mat.duplicate_identities == 1


def test_document_types_come_from_the_file_name_alone() -> None:
    assert [
        S.doc_type_of(p)
        for p in [
            "README.md",
            "docs/Readme.md",
            "architecture.md",
            "API_REFERENCE.md",
            "api.md",
            "onboarding-guide.md",
            "notes.md",
            "x/README.md",
        ]
    ] == [
        "readme",
        "readme",
        "architecture",
        "api-reference",
        "api-reference",
        "onboarding",
        "other",
        "readme",
    ]


# -- the draw ----------------------------------------------------------------------------------
def test_four_statements_per_held_out_session_and_none_per_calibration(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, summary = w.run()
    idx = index_of(out)
    per: dict[str, int] = {}
    for e in idx["statements"]:
        per[e["session"]] = per.get(e["session"], 0) + 1
    assert per == {s: 4 for s in w.held}
    assert not any(e["session"] in w.calib for e in idx["statements"])
    assert idx["sessions"] == sorted(w.calib + w.held)  # a session grade for every session
    assert (
        summary["statements"] == 24 and summary["sessions"] == 8 and summary["short_sessions"] == 0
    )
    assert sorted(p.name for p in (out / "sessions").iterdir()) == [
        f"{s}.json" for s in sorted(w.calib + w.held)
    ]


def test_the_index_follows_the_contract_and_holds_no_text(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run("batch-1")
    idx = index_of(out)
    assert set(idx) == {"version", "batch", "statements", "sessions"} and idx["version"] == 1
    assert idx["batch"] == "batch-1"
    ids = [e["item_id"] for e in idx["statements"]]
    assert ids == sorted(ids, key=lambda i: (i.split(":")[0], int(i.split(":")[1])))
    for e in idx["statements"]:
        assert set(e) == {"item_id", "session", "doc", "line", "col", "doc_type", "cited"}
        assert e["doc_type"] in S.DOC_TYPES and isinstance(e["cited"], bool)
        assert DOC_TYPES_FILES[e["doc"]] == e["doc_type"]
        assert e["item_id"].startswith(e["session"] + ":")
    blob = (out / "index.json").read_text(encoding="utf-8")
    assert "reads the queue" not in blob and "sentence number" not in blob


def test_the_draw_spreads_over_document_types_and_cited_status(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    for sid in w.held:
        mine = [e for e in index_of(out)["statements"] if e["session"] == sid]
        assert len({e["doc_type"] for e in mine}) == 4  # round-robin: four of the five types
        assert {e["cited"] for e in mine} == {True, False}
        assert len({(e["doc"], read_packet(out, e["item_id"])["section"]) for e in mine}) == 4


def test_same_inputs_same_hashes_and_another_seed_differs(tmp_path: Path) -> None:
    w = World(tmp_path)
    _, a = w.run("b1")
    _, b = w.run("b1")
    assert a["index_sha256"] == b["index_sha256"] and a["packets_sha256"] == b["packets_sha256"]
    other = World(tmp_path / "other", seed=99)
    _, c = other.run("b1")
    assert c["index_sha256"] != a["index_sha256"]
    # the batch name is in the index and the packets, so it changes the packet hash and not the draw
    _, d = w.run("b2")
    assert d["packets_sha256"] != a["packets_sha256"]
    assert [e["doc"] for e in index_of(w.tmp / "out1")["statements"]] == [
        e["doc"] for e in index_of(w.tmp / "out3")["statements"]
    ]


def test_the_cli_prints_only_counts_and_two_hashes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    assert S.main(w.args("b1", w.out())) == 0
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) == {
        "statements",
        "sessions",
        "short_sessions",
        "statements_short",
        "index_sha256",
        "packets_sha256",
    }
    assert all(
        isinstance(v, int) or (isinstance(v, str) and len(v) == 64) for v in printed.values()
    )


def test_a_session_with_fewer_than_four_statements_gives_all_it_has_and_the_shortfall_is_reported(
    tmp_path: Path,
) -> None:
    w = World(tmp_path, held=3, calib=1)
    make_session(
        w.sessions,
        w.held[1],
        {
            "README.md": "# T\n\nOnly one statement with enough words here.\n\n"
            "Another statement with enough words in it too.\n"
        },
    )
    out, summary = w.run()
    mine = [e for e in index_of(out)["statements"] if e["session"] == w.held[1]]
    assert len(mine) == 2
    assert summary["short_sessions"] == 1 and summary["statements_short"] == 2
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["short_sessions"] == [
        {"session": w.held[1], "available": 2, "drawn": 2, "missing": 2}
    ]


def test_the_side_option_makes_a_calibration_batch_with_session_packets_only(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    out, summary = w.run("calib", "--side", "calibration")
    assert index_of(out)["statements"] == [] and index_of(out)["sessions"] == sorted(w.calib)
    assert summary["statements"] == 0 and not (out / "packets").exists()


def test_a_missing_session_directory_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    (w.sessions / w.held[0] / "src").rename(w.sessions / w.held[0] / "src2")
    out = w.out()
    assert S.main(w.args("b1", out)) == 2
    assert "a directory is missing" in capsys.readouterr().err and not out.exists()


# -- the packets -------------------------------------------------------------------------------
def test_a_cited_packet_has_the_cited_lines_with_five_of_context_each_side(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    cited = [e for e in index_of(out)["statements"] if e["cited"]]
    assert cited
    seen_range = False
    for e in cited:
        p = read_packet(out, e["item_id"])
        assert p["kind"] == "statement" and p["doc"] == e["doc"] and p["line"] == e["line"]
        assert p["text"] and "source_files" not in p and p["note"] is None
        for c in p["citations"]:
            assert c["note"] is None and c["path"] in ("a.py",)
            lo, hi = c["start"], c["end"]
            nums = [ln["n"] for ln in c["lines"]]
            assert nums == list(range(max(1, lo - 5), min(40, hi + 5) + 1))
            assert [ln["n"] for ln in c["lines"] if ln["c"]] == list(range(lo, hi + 1))
            assert all(ln["t"] == f"line {ln['n']} of a.py" for ln in c["lines"])
            seen_range = seen_range or hi > lo
    assert seen_range


def test_an_uncited_packet_lists_source_paths_only_and_says_to_search(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    uncited = [e for e in index_of(out)["statements"] if not e["cited"]]
    assert uncited
    p = read_packet(out, uncited[0]["item_id"])
    assert p["citations"] == [] and p["source_files"] == ["README.txt", "a.py", "pkg/b.py"]
    assert p["source_files_total"] == 3 and "search the source tree" in p["note"]
    assert "line 1 of a.py" not in json.dumps(p)  # paths only, never file content


def test_a_citation_to_a_missing_file_or_outside_the_range_says_so(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=0)
    docs = {
        "README.md": "# T\n\nThe first statement cites a missing file nowhere.py:3 here.\n\n"
        "The second statement cites a.py:100-120 beyond the end.\n\n"
        "The third statement cites a.py:38-45 across the end.\n\n"
        "The fourth statement cites ../escape.py:1 outside the tree.\n"
    }
    make_session(w.sessions, w.held[0], docs)
    out, _ = w.run()
    by_text = {
        read_packet(out, e["item_id"])["text"][:10]: read_packet(out, e["item_id"])
        for e in index_of(out)["statements"]
    }
    assert len(by_text) == 4
    notes = {}
    for p in by_text.values():
        c = p["citations"][0]
        notes[c["path"]] = (c["note"], [ln["n"] for ln in c["lines"]])
    assert notes["nowhere.py"] == ("This path is not a file of the source tree.", [])
    assert notes["../escape.py"][0] == "This path is not a file of the source tree."
    assert notes["a.py"][0] is not None
    beyond = [p for p in by_text.values() if p["citations"][0]["start"] == 100][0]["citations"][0]
    assert beyond["lines"] == [] and "40 lines" in beyond["note"]
    across = [p for p in by_text.values() if p["citations"][0]["start"] == 38][0]["citations"][0]
    assert [ln["n"] for ln in across["lines"]] == list(range(33, 41)) and "ends after it" in across[
        "note"
    ]


def test_the_session_packet_lists_documents_headings_top_level_entries_and_where_things_are(
    tmp_path: Path,
) -> None:
    w = World(tmp_path, held=1, calib=0)
    write_tree(w.sessions / w.held[0] / "docs" / "diagrams", {"flow.mmd": "graph TD\nA-->B\n"})
    out, _ = w.run()
    p = json.loads((out / "sessions" / f"{w.held[0]}.json").read_text(encoding="utf-8"))
    assert p["kind"] == "session" and p["item_id"] == w.held[0]
    assert p["docs_dir"] == f"{w.held[0]}/docs" and p["src_dir"] == f"{w.held[0]}/src"
    assert [d["path"] for d in p["documents"]] == sorted(DOC_TYPES_FILES)
    readme = [d for d in p["documents"] if d["path"] == "README.md"][0]
    assert readme["doc_type"] == "readme"
    assert [h["text"] for h in readme["headings"]] == [
        "README title",
        "README first section",
        "README second section",
    ]
    assert p["other_doc_files"] == ["diagrams/flow.mmd"]
    assert p["source_top_level"] == [
        {"files": 1, "kind": "file", "name": "README.txt"},
        {"files": 1, "kind": "file", "name": "a.py"},
        {"files": 1, "kind": "dir", "name": "pkg"},
    ]
    assert p["source_files_total"] == 3


# -- no scorer output --------------------------------------------------------------------------
SCORER_WORDS = (
    "score",
    "scorer",
    "a1a",
    "a1b",
    "support",
    "planted",
    "component",
    "weight",
    "verdict",
    "not_measured",
    "evidence",
)
BLOCKED = (
    "score",
    "surface",
    "diagrams",
    "identifiers",
    "links",
    "recall",
    "planted",
    "bench",
    "__main__",
)

BLOCKED_RUN = r"""
import importlib.abc, json, os, sys, types
repo, sessions, split, out = sys.argv[1:5]
sys.path.insert(0, repo)
BLOCKED = %r
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        parts = name.split(".")
        if len(parts) > 2 and parts[:2] == ["docugen", "quality"] and parts[2] in BLOCKED:
            raise ImportError("blocked: " + name)
        return None
sys.meta_path.insert(0, Block())
import docugen
stub = types.ModuleType("docugen.quality")      # its __init__ would import the whole scorer
stub.__path__ = [os.path.join(repo, "docugen", "quality")]
sys.modules["docugen.quality"] = stub
docugen.quality = stub
from docugen.quality.rating import sampler
argv = ["packets", "--split", split, "--sessions", sessions, "--batch", "b1", "--out", out]
summary = sampler.run(argv)
loaded = sorted(m for m in sys.modules
                if m.startswith("docugen.quality.") and m.split(".")[2] in BLOCKED)
print(json.dumps({"summary": summary, "loaded": loaded}))
""" % (BLOCKED,)


def test_packets_are_built_with_every_judging_module_blocked_and_hold_no_scorer_words(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    out = w.out()
    done = subprocess.run(
        [sys.executable, "-c", BLOCKED_RUN, str(REPO), str(w.sessions), str(w.split), str(out)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["loaded"] == []
    # the same bytes as a normal run, where the package's __init__ does import the scorer
    _, normal = w.run("b1")
    assert result["summary"]["index_sha256"] == normal["index_sha256"]
    assert result["summary"]["packets_sha256"] == normal["packets_sha256"]
    files = [p for p in out.rglob("*") if p.is_file()]
    assert len(files) > 20
    for p in files:
        text = p.read_text(encoding="utf-8").lower()
        for word in SCORER_WORDS:
            assert word not in text, (p.name, word)


def test_the_sampler_module_names_no_judging_module() -> None:
    src = Path(S.__file__).read_text(encoding="utf-8")
    for mod in BLOCKED[:-1]:
        assert (
            f"from ..{mod} " not in src
            and f"import {mod}" not in src
            and f"quality.{mod}" not in src
        )


# -- the top-up --------------------------------------------------------------------------------
def verdict_rows(n: int, label: str = "SUPPORTED", start: int = 1000) -> list[tuple[str, str, str]]:
    return [(f"x{start + i}:1", "statement", label) for i in range(n)]


def test_topup_draws_pairs_in_session_order_numbers_on_and_never_repeats(tmp_path: Path) -> None:
    w = World(tmp_path)
    base, _ = w.run("b1")
    ratings = write_ratings(tmp_path / "r.csv", verdict_rows(146))  # 4 short of 150
    out = w.out()
    summary = S.run(
        w.args(
            "b2",
            out,
            "--ratings",
            str(ratings),
            "--prior-index",
            str(base / "index.json"),
            cmd="topup",
        )
    )
    idx = index_of(out)
    assert summary["statements"] == 4 and idx["sessions"] == []
    assert [e["session"] for e in idx["statements"]] == [w.held[0]] * 2 + [
        w.held[1]
    ] * 2  # pairs, session order
    assert [e["item_id"] for e in idx["statements"]] == [
        f"{w.held[0]}:5",
        f"{w.held[0]}:6",
        f"{w.held[1]}:5",
        f"{w.held[1]}:6",
    ]
    drawn = {(e["session"], e["doc"], e["line"], e["col"]) for e in index_of(base)["statements"]}
    new = {(e["session"], e["doc"], e["line"], e["col"]) for e in idx["statements"]}
    assert not drawn & new and len(new) == 4
    assert sorted(p.name for p in (out / "packets").iterdir()) == [
        f"{e['item_id'].replace(':', '_')}.json" for e in idx["statements"]
    ]


def test_topup_counts_verdicts_only_and_stops_at_twenty(tmp_path: Path) -> None:
    w = World(tmp_path, held=12, calib=0)
    base, _ = w.run("b1")
    rows = verdict_rows(40) + verdict_rows(
        30, "CANNOT JUDGE", start=3000
    )  # only 40 carry a verdict
    ratings = write_ratings(tmp_path / "r.csv", rows)
    out = w.out()
    summary = S.run(
        w.args(
            "b2",
            out,
            "--ratings",
            str(ratings),
            "--prior-index",
            str(base / "index.json"),
            cmd="topup",
        )
    )
    assert summary["statements"] == 20  # 110 missing, 20 allowed
    first = index_of(out)
    assert sorted({e["session"] for e in first["statements"]}) == w.held[:10]
    # a second top-up has no room left over the earlier indexes: nothing is drawn or written
    out2 = w.out()
    again = S.run(
        w.args(
            "b3",
            out2,
            "--ratings",
            str(ratings),
            "--prior-index",
            str(base / "index.json"),
            str(out / "index.json"),
            cmd="topup",
        )
    )
    assert again["statements"] == 0 and again["room"] == 0 and not out2.exists()


def test_topup_does_nothing_once_150_carry_a_verdict(tmp_path: Path) -> None:
    w = World(tmp_path)
    base, _ = w.run("b1")
    ratings = write_ratings(tmp_path / "r.csv", verdict_rows(150))
    out = w.out()
    got = S.run(
        w.args(
            "b2",
            out,
            "--ratings",
            str(ratings),
            "--prior-index",
            str(base / "index.json"),
            cmd="topup",
        )
    )
    assert got["statements"] == 0 and got["missing"] == 0 and not out.exists()


def test_topup_continues_numbers_past_ten_and_sorts_them_naturally(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=0)
    base, _ = w.run("b1")
    prior = [str(base / "index.json")]
    ratings = write_ratings(tmp_path / "r.csv", verdict_rows(148))  # two short: one pair each time
    for n in range(
        2, 6
    ):  # four more top-ups of 2 each on the single held-out session: numbers 5 to 12
        out = w.out()
        S.run(w.args(f"b{n}", out, "--ratings", str(ratings), "--prior-index", *prior, cmd="topup"))
        prior.append(str(out / "index.json"))
    last = index_of(Path(prior[-1]).parent)
    assert [e["item_id"] for e in last["statements"]] == [f"{w.held[0]}:11", f"{w.held[0]}:12"]
    ninth = index_of(
        Path(prior[3]).parent
    )  # numbers 9 and 10: 9 first, as a number and not as text
    assert [e["item_id"] for e in ninth["statements"]] == [f"{w.held[0]}:9", f"{w.held[0]}:10"]


def test_topup_needs_the_earlier_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    w = World(tmp_path)
    ratings = write_ratings(tmp_path / "r.csv", verdict_rows(10))
    assert S.main(w.args("b2", w.out(), "--ratings", str(ratings), cmd="topup")) == 2
    assert "needs the index" in capsys.readouterr().err


# -- the re-rating -----------------------------------------------------------------------------
def rated_everything(w: World, base: Path) -> Path:
    idx = index_of(base)
    rows = [(e["item_id"], "statement", "SUPPORTED") for e in idx["statements"]]
    rows += [
        (sid, "session", "coverage=4;diagrams=4;sources=4;inventions=4") for sid in idx["sessions"]
    ]
    return write_ratings(w.tmp / "rated.csv", rows)


def test_rerate_is_a_quarter_stratified_and_in_a_shuffled_order(tmp_path: Path) -> None:
    w = World(tmp_path, held=10, calib=4)
    base, _ = w.run("b1")
    rated = rated_everything(w, base)
    out = w.out()
    summary = S.run(
        w.args("rr1", out, "--rerate-of", str(rated), "--prior-index", str(base / "index.json"))
    )
    idx = index_of(out)
    assert (
        summary["statements"] == 10 and summary["sessions"] == 4
    )  # 40 -> 10, 14 sessions -> 3.5 -> 4
    assert len(idx["sessions"]) == 4
    base_by_id = {e["item_id"]: e for e in index_of(base)["statements"]}
    assert all(
        base_by_id[e["item_id"]] == e for e in idx["statements"]
    )  # the same items, the same ids
    assert len({e["session"] for e in idx["statements"]}) >= 8  # spread over the repositories
    assert len({e["doc_type"] for e in idx["statements"]}) >= 4  # and over the document types
    assert {s for s in idx["sessions"]} & set(w.calib) and {s for s in idx["sessions"]} & set(
        w.held
    )
    order = json.loads((out / "order.json").read_text(encoding="utf-8"))["order"]
    ids = [e["item_id"] for e in idx["statements"]]
    assert sorted(order[:10], key=lambda i: (i.split(":")[0], int(i.split(":")[1]))) == ids
    assert order[:10] != ids and sorted(order[10:]) == idx["sessions"]  # statements first, shuffled
    names = sorted(p.name for p in (out / "packets").iterdir())
    assert names == sorted(f"{i.replace(':', '_')}.json" for i in ids)
    assert sorted(p.name for p in (out / "sessions").iterdir()) == [
        f"{s}.json" for s in idx["sessions"]
    ]


def test_rerate_is_seeded_by_batch_and_repeatable(tmp_path: Path) -> None:
    w = World(tmp_path, held=10, calib=4)
    base, _ = w.run("b1")
    rated = rated_everything(w, base)
    more = ("--rerate-of", str(rated), "--prior-index", str(base / "index.json"))
    _, a = w.run("rr1", *more)
    _, b = w.run("rr1", *more)
    _, c = w.run("rr2", *more)
    assert a == b and a["index_sha256"] != c["index_sha256"]


def test_rerate_refuses_a_rated_item_it_cannot_place(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    base, _ = w.run("b1")
    rated = write_ratings(tmp_path / "r.csv", [(f"{w.held[0]}:99", "statement", "SUPPORTED")])
    out = w.out()
    assert (
        S.main(
            w.args("rr", out, "--rerate-of", str(rated), "--prior-index", str(base / "index.json"))
        )
        == 2
    )
    assert "not in the earlier indexes" in capsys.readouterr().err and not out.exists()
    assert S.main(w.args("rr", out, "--rerate-of", str(rated))) == 2  # no earlier index at all


def test_rerate_skips_rerate_rows_and_needs_a_header(tmp_path: Path) -> None:
    path = tmp_path / "r.csv"
    write_ratings(
        path,
        [
            ("s021:1", "statement", "PARTLY"),
            ("s021:1", "statement_rerate", "PARTLY"),
            ("s021", "session_rerate", "coverage=1;diagrams=1;sources=1;inventions=1"),
        ],
    )
    assert [(r.item_id, r.kind) for r in S.read_ratings([str(path)])] == [("s021:1", "statement")]
    path.write_text("item_id,kind\ns021:1,statement\n", encoding="utf-8")
    with pytest.raises(S.SamplerError, match="header"):
        S.read_ratings([str(path)])
    path.write_text(
        ",".join(S.RATINGS_HEADER) + "\nbad id,statement,b,d,2,SUPPORTED,secret note\n",
        encoding="utf-8",
    )
    with pytest.raises(S.SamplerError) as err:
        S.read_ratings([str(path)])
    assert "secret" not in str(err.value) and "line 2" in str(err.value)


# -- the output directory, links and caps ------------------------------------------------------
def test_the_output_directory_is_refused_inside_the_sessions_tree_or_the_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    for bad, word in [
        (w.sessions / "out", "sessions tree"),
        (w.sessions / w.held[0] / "docs" / "o", "sessions tree"),
        (REPO / "rating-out-test", "repository"),
        (REPO / "docs" / "x" / "y", "repository"),
    ]:
        assert S.main(w.args("b1", bad)) == 2
        assert word in capsys.readouterr().err and not bad.exists()
    around = tmp_path
    assert S.main(w.args("b1", around)) == 2  # a directory that holds the sessions tree
    assert "sessions tree" in capsys.readouterr().err


def test_the_output_directory_must_be_new_or_empty_and_not_in_a_git_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("x", encoding="utf-8")
    assert S.main(w.args("b1", full)) == 2 and "new or empty" in capsys.readouterr().err
    assert (full / "keep.txt").read_text(encoding="utf-8") == "x"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert S.main(w.args("b1", empty)) == 0 and (empty / "index.json").exists()
    capsys.readouterr()
    repo2 = tmp_path / "other-repo"
    (repo2 / ".git").mkdir(parents=True)
    assert (
        S.main(w.args("b1", repo2 / "out")) == 2 and "git working tree" in capsys.readouterr().err
    )
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (tmp_path / "elsewhere").mkdir()
    assert S.main(w.args("b1", link)) == 2 and "symbolic link" in capsys.readouterr().err


def test_links_are_never_followed_for_documents_or_cited_files(tmp_path: Path) -> None:
    secret = tmp_path / "outside" / "secret.py"
    write_tree(
        tmp_path / "outside",
        {
            "secret.py": "TOPSECRET one\nTOPSECRET two\nTOPSECRET three\n",
            "doc.md": "# D\n\nTOPSECRET document sentence with many words here.\n",
        },
    )
    w = World(tmp_path, held=1, calib=0)
    sid = w.held[0]
    docs = {
        "README.md": (
            "# T\n\nThe first statement cites a linked file link.py:1-2 for its claim.\n\n"
            "The second statement cites a linked directory linkdir/secret.py:1 for it.\n\n"
            "The third statement cites a real file a.py:1-3 for its claim here.\n\n"
            "The fourth statement cites nothing and is here only to be drawn.\n"
        )
    }
    make_session(w.sessions, sid, docs)
    (w.sessions / sid / "src" / "link.py").symlink_to(secret)
    (w.sessions / sid / "src" / "linkdir").symlink_to(
        tmp_path / "outside", target_is_directory=True
    )
    (w.sessions / sid / "docs" / "linked.md").symlink_to(tmp_path / "outside" / "doc.md")
    out, _ = w.run()
    assert len(index_of(out)["statements"]) == 4
    for p in out.rglob("*"):
        if p.is_file():
            assert "TOPSECRET" not in p.read_text(encoding="utf-8"), p.name
    notes = [
        c["note"]
        for e in index_of(out)["statements"]
        for c in read_packet(out, e["item_id"])["citations"]
        if c["path"] in ("link.py", "linkdir/secret.py")
    ]
    assert notes == ["This path is not a file of the source tree."] * 2


def test_the_caps_hold(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=0)
    sid = w.held[0]
    big = {
        "big.py": "".join(f"{'x' * 900} {i}\n" for i in range(1, 1001)),
        "huge.py": "y" * (S.MAX_FILE_BYTES + 5),
    }
    for i in range(S.MAX_FILE_LIST + 50):
        big[f"many/f{i:04d}.py"] = "z\n"
    many_cites = " ".join(f"big.py:{100 * i + 1}-{100 * i + 110}" for i in range(1, 9))
    docs = {
        "README.md": (
            "# T\n\n"
            "The first statement cites a very long range big.py:1-900 in one go for it.\n\n"
            f"The second statement cites a great many ranges {many_cites} in a row.\n\n"
            "The third statement cites a file over the size limit huge.py:1 for its claim.\n\n"
            "The fourth statement is uncited and carries a long tail " + "word " * 1500 + "\n"
        )
    }
    make_session(w.sessions, sid, docs, big)
    out, _ = w.run()
    packets = [read_packet(out, e["item_id"]) for e in index_of(out)["statements"]]

    def pick(word: str) -> dict:
        return [p for p in packets if p["text"].startswith(f"The {word} statement")][0]

    first = pick("first")
    c = first["citations"][0]
    assert (
        sum(1 for ln in c["lines"] if ln["c"]) == S.MAX_CITED_LINES
        and len(c["lines"]) == S.MAX_CITED_LINES + 5
    )
    assert all(len(ln["t"]) <= S.MAX_LINE_CHARS for ln in c["lines"])
    assert "the first 120 are shown" in c["note"] and "long lines are cut" in c["note"]
    second = pick("second")
    assert second["citations_total"] == 8 and len(second["citations"]) == S.MAX_CITATIONS
    shown = sum(len(ln["t"]) for cc in second["citations"] for ln in cc["lines"])
    assert shown <= S.MAX_SOURCE_CHARS
    assert any(cc["note"] and "size cap" in cc["note"] for cc in second["citations"])
    third = pick("third")
    assert third["citations"][0]["note"] == "The file is too large to show here."
    fourth = pick("fourth")
    assert len(fourth["text"]) <= S.MAX_STATEMENT_CHARS and fourth["text_clipped"] is True
    assert (
        len(fourth["source_files"]) == S.MAX_FILE_LIST
        and fourth["source_files_total"] == S.MAX_FILE_LIST + 52
    )


# -- the split file ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "obj",
    [
        {
            "version": 2,
            "seed": 1,
            "sessions": [{"session": "s1", "repo": "o/r", "side": "held_out"}],
        },
        {
            "version": 1,
            "seed": "1",
            "sessions": [{"session": "s1", "repo": "o/r", "side": "held_out"}],
        },
        {
            "version": 1,
            "seed": True,
            "sessions": [{"session": "s1", "repo": "o/r", "side": "held_out"}],
        },
        {"version": 1, "seed": 1, "sessions": []},
        {"version": 1, "seed": 1, "sessions": [{"session": "s1", "repo": "o/r", "side": "dev"}]},
        {
            "version": 1,
            "seed": 1,
            "sessions": [{"session": "s:1", "repo": "o/r", "side": "held_out"}],
        },
        {
            "version": 1,
            "seed": 1,
            "sessions": [
                {"session": "s1", "repo": "o/r", "side": "held_out"},
                {"session": "s1", "repo": "o/q", "side": "calibration"},
            ],
        },
    ],
)
def test_a_split_off_the_contract_is_refused(tmp_path: Path, obj: dict) -> None:
    path = tmp_path / "split.json"
    path.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(S.SamplerError):
        S.load_split(str(path))


def test_an_index_off_the_contract_is_refused(tmp_path: Path) -> None:
    w = World(tmp_path)
    base, _ = w.run()
    obj = json.loads((base / "index.json").read_text(encoding="utf-8"))
    obj["statements"][0]["text"] = "extra"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(S.SamplerError):
        S.read_index(str(bad))

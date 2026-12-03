from __future__ import annotations

import os
from pathlib import Path

import pytest

from docugen.quality.fs import MAX_FILE_BYTES
from docugen.quality.model import wilson_lower
from tests.quality.util import numbered_source, run, write_tree
from docugen.quality.score import score


def rules(rep) -> list[str]:  # type: ignore[no-untyped-def]
    return sorted(f.rule for f in rep.findings)


def doc(*sentences: str, sources: tuple[str, ...] = ()) -> dict[str, str]:
    body = "# T\n\n" + "\n\n".join(sentences) + "\n"
    if sources:
        body += "\n## Sources\n\n" + "\n".join(sources) + "\n"
    return {"d.md": body}


# ── A1a: existence and range ─────────────────────────────────────────────────────────────────────────────────
SRC3 = {"a.py": "line one\nline two\nline three\n", "blank.py": "x\n\n\n\ny\n", "b/c.py": "def thing():\n    return 1\n"}


def a1a(tmp_path: Path, *cites: str, src: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    text = " ".join(f"The thing is described here ({c})." for c in cites)
    return run(tmp_path, doc(text), SRC3 if src is None else src)


def test_a_citation_that_holds_passes(tmp_path: Path) -> None:
    rep = a1a(tmp_path, "a.py:2-3", "b/c.py:1", "a.py:3")
    c = rep.result.component("A1a")
    assert (c.k, c.n) == (3, 3) and c.detail["distinct_files"] == 2
    assert not [f for f in rep.findings if f.rule.startswith("cite-")]


@pytest.mark.parametrize("cite, rule", [
    ("ghost.py:1", "cite-file-missing"),
    ("a.py:4", "cite-range"),          # the file has three lines
    ("a.py:2-9", "cite-range"),
    ("a.py:0-2", "cite-range"),        # line numbers start at 1
    ("a.py:3-2", "cite-range"),        # M < N
    ("blank.py:2-4", "cite-blank"),    # the range is all blank
    ("../outside.py:1", "cite-file-missing"),
    ("b:1.py", None),                  # not a citation at all
])
def test_a_citation_that_does_not_hold_is_a_finding_with_a_line(tmp_path: Path, cite: str, rule: str | None) -> None:
    (tmp_path / "outside.py").write_text("x\n")
    rep = a1a(tmp_path, cite)
    found = [f for f in rep.findings if f.rule.startswith("cite-")]
    if rule is None:
        assert found == []
        return
    assert [f.rule for f in found] == [rule] and found[0].path == "d.md" and found[0].line == 3
    c = rep.result.component("A1a")
    assert (c.k, c.n) == (0, 1)


def test_a_range_with_one_non_blank_line_holds(tmp_path: Path) -> None:
    rep = a1a(tmp_path, "blank.py:1-2", "blank.py:4-5")
    assert (rep.result.component("A1a").k, rep.result.component("A1a").n) == (2, 2)


def test_last_line_without_a_newline_counts(tmp_path: Path) -> None:
    rep = a1a(tmp_path, "n.py:2", "n.py:3", src={"n.py": "one\ntwo"})
    c = rep.result.component("A1a")
    assert (c.k, c.n) == (1, 2) and c.detail["fail_range"] == 1


def test_absolute_path_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "abs_target.py"
    outside.write_text("x = 1\n")
    rep = a1a(tmp_path, f"{outside}:1")
    assert [f.rule for f in rep.findings if f.rule.startswith("cite-")] == ["cite-file-missing"]


def test_a_symlink_to_a_file_outside_the_root_is_not_a_file(tmp_path: Path) -> None:
    outside = tmp_path / "outside_secret.py"
    outside.write_text("secret = 1\n")
    src = tmp_path / "src"
    write_tree(src, {"real.py": "ok = 1\n"})
    os.symlink(outside, src / "link.py")
    write_tree(tmp_path / "docs", doc("The link is described here (link.py:1). The real one is here (real.py:1)."))
    rep = score(str(tmp_path / "docs"), str(src))
    c = rep.result.component("A1a")
    assert (c.k, c.n) == (1, 2) and [f.rule for f in rep.findings if f.rule.startswith("cite-")] == ["cite-file-missing"]


def test_a_symlink_inside_the_root_is_also_refused(tmp_path: Path) -> None:
    src = tmp_path / "src"
    write_tree(src, {"real.py": "ok = 1\n"})
    os.symlink(src / "real.py", src / "alias.py")
    write_tree(tmp_path / "docs", doc("The alias is described here (alias.py:1)."))
    rep = score(str(tmp_path / "docs"), str(src))
    assert rep.result.component("A1a").detail["fail_missing"] == 1       # the walk never follows a link: policy, not accident


def test_a_symlinked_directory_does_not_hide_a_path_outside(tmp_path: Path) -> None:
    outside = tmp_path / "outside_dir"
    write_tree(outside, {"x.py": "x = 1\n"})
    src = tmp_path / "src"
    write_tree(src, {"real.py": "ok = 1\n"})
    os.symlink(outside, src / "linkdir")
    write_tree(tmp_path / "docs", doc("The file is described here (linkdir/x.py:1)."))
    rep = score(str(tmp_path / "docs"), str(src))
    assert rep.result.component("A1a").detail["fail_missing"] == 1


def test_a_symlinked_document_is_not_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("# T\n\nThe thing is described here (a.py:1).\n")
    docs = tmp_path / "docs"
    write_tree(docs, doc("The thing is described here (a.py:1)."))
    os.symlink(outside, docs / "evil.md")
    rep = score(str(docs), str(write_tree(tmp_path / "src", {"a.py": "x\n"})))
    assert rep.stats["docs"] == 1 and rep.result.component("A1a").n == 1


def test_a_cited_file_that_is_too_big_or_binary_is_unverifiable_not_failed(tmp_path: Path) -> None:
    src = tmp_path / "src"
    write_tree(src, {"ok.py": "x = 1\n"})
    (src / "big.py").write_text("x = 1\n" * (MAX_FILE_BYTES // 6 + 10))
    (src / "bin.py").write_bytes(b"\x00\x01\x02 binary\n")
    write_tree(tmp_path / "docs", doc("The big is described here (big.py:1). The bin is here (bin.py:1). The ok is here (ok.py:1)."))
    rep = score(str(tmp_path / "docs"), str(src))
    c = rep.result.component("A1a")
    assert (c.k, c.n) == (1, 1) and c.detail["unverifiable"] == 2 and c.detail["citations"] == 3


def test_citations_in_fenced_code_are_not_counted_and_those_in_tables_and_sources_are(tmp_path: Path) -> None:
    text = ("# T\n\n```\nfenced (a.py:99)\n```\n\n| k | v |\n|---|---|\n| row words here | a.py:1 |\n\n## Sources\n\na.py:2\nb/c.py\n")
    rep = run(tmp_path, {"d.md": text}, SRC3)
    c = rep.result.component("A1a")
    assert c.detail["citations"] == 2 and (c.k, c.n) == (2, 2)


def test_many_citations_give_a_wilson_bound_not_a_ratio(tmp_path: Path) -> None:
    rep = a1a(tmp_path, *["a.py:1"] * 9, "a.py:2")
    c = rep.result.component("A1a")
    assert c.status == "measured" and (c.k, c.n) == (10, 10) and c.value == pytest.approx(wilson_lower(10, 10))
    rep9 = a1a(tmp_path / "again", *["a.py:1"] * 9)
    assert rep9.result.component("A1a").status == "not_measured"       # 9 of 9 is not "1.0"


# ── the Sources list ─────────────────────────────────────────────────────────────────────────────────────────
def sources_case(tmp_path: Path, sources: tuple[str, ...] | None):  # type: ignore[no-untyped-def]
    d = doc("One is described here (a.py:1). Two is described here (b/c.py:2).", sources=sources or ())
    return run(tmp_path, d, SRC3)


def test_sources_list_equal_to_the_cited_set(tmp_path: Path) -> None:
    rep = sources_case(tmp_path, ("a.py", "- `b/c.py`"))
    assert rep.result.component("A1a").detail["sources_equal"] == 1
    assert not [f for f in rep.findings if f.rule.startswith("sources-")]


def test_sources_list_that_misses_a_cited_file(tmp_path: Path) -> None:
    rep = sources_case(tmp_path, ("a.py",))
    d = rep.result.component("A1a").detail
    assert d["sources_equal"] == 0 and d["sources_unlisted"] == 1
    assert [f.rule for f in rep.findings if f.rule.startswith("sources-")] == ["sources-unlisted"]


def test_sources_list_with_an_uncited_and_a_missing_file(tmp_path: Path) -> None:
    rep = sources_case(tmp_path, ("a.py", "b/c.py", "blank.py", "ghost.py"))
    d = rep.result.component("A1a").detail
    assert d["sources_uncited"] == 2 and d["sources_file_missing"] == 1
    assert rules(rep) == ["sources-file-missing", "sources-uncited", "sources-uncited"]


def test_a_document_without_a_sources_section(tmp_path: Path) -> None:
    rep = sources_case(tmp_path, None)
    assert "sources-missing" in rules(rep) and rep.result.component("A1a").detail["docs_with_sources"] == 0


def test_a_sources_line_may_carry_a_line_number(tmp_path: Path) -> None:
    rep = sources_case(tmp_path, ("a.py:1", "b/c.py:1-2"))
    assert rep.result.component("A1a").detail["sources_equal"] == 1


# ── A1b: support ─────────────────────────────────────────────────────────────────────────────────────────────
SRC = numbered_source("a.py", 40)        # line i is "value_ii = i"
OTHER = {"b.py": "value_99 = 99\n"}


def a1b(tmp_path: Path, sentence: str, src: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return run(tmp_path, doc(sentence), SRC | OTHER if src is None else src)


def a1b_scores(rep) -> list[float]:  # type: ignore[no-untyped-def]
    return [s.score for s in rep.statement_scores]


def test_support_one_when_every_token_is_in_the_cited_lines(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constant `value_20` is defined near the middle (a.py:20).")
    assert a1b_scores(rep) == [1.0]


def test_support_window_is_the_cited_range_plus_or_minus_five_lines(tmp_path: Path) -> None:
    inside = a1b(tmp_path / "i", "The constant `value_25` is defined near the middle (a.py:20).")     # 20 + 5
    outside = a1b(tmp_path / "o", "The constant `value_26` is defined near the middle (a.py:20).")    # 20 + 6
    assert a1b_scores(inside) == [1.0] and a1b_scores(outside) == [0.5]
    low = a1b(tmp_path / "l", "The constant `value_15` is defined near the middle (a.py:20).")
    assert a1b_scores(low) == [1.0]
    assert a1b_scores(a1b(tmp_path / "l2", "The constant `value_14` is defined near the middle (a.py:20).")) == [0.5]


def test_support_half_when_the_token_is_elsewhere_in_the_cited_file(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constant `value_35` is defined near the middle (a.py:2-3).")
    assert a1b_scores(rep) == [0.5] and [f.rule for f in rep.findings if f.rule.startswith("support-")] == ["support-partial"]


def test_support_zero_when_a_token_is_not_in_the_cited_file(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constant `value_20` and `value_77` are defined near the middle (a.py:20).")
    assert a1b_scores(rep) == [0.0]
    f = [f for f in rep.findings if f.rule == "support-absent"]
    assert len(f) == 1 and f[0].line == 3
    # a token that is in ANOTHER file does not support a statement that cites this one
    other = a1b(tmp_path / "other", "The constant `value_99` is defined near the middle (a.py:20).")
    assert a1b_scores(other) == [0.0]


def test_support_one_bad_token_among_good_ones_is_enough_to_lose_full_marks(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constants `value_20` and `value_21` and `value_22` are defined (a.py:20-22).")
    assert a1b_scores(rep) == [1.0]
    rep2 = a1b(tmp_path / "x", "The constants `value_20` and `value_21` and `value_23x` are defined (a.py:20-22).")
    assert a1b_scores(rep2) == [0.0]


def test_support_union_of_several_cited_ranges(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constants `value_02` and `value_35` are defined (a.py:1-3, a.py:34-36).")
    assert a1b_scores(rep) == [1.0]
    rep2 = a1b(tmp_path / "y", "The constants `value_02` and `value_99` are defined (a.py:1-3, b.py:1).")
    assert a1b_scores(rep2) == [1.0]


def test_a_statement_with_nothing_to_test_is_excluded_and_counted(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The module does some work and returns the answer to the caller (a.py:1-2).")
    d = rep.result.component("A1b").detail
    assert d["untestable"] == 1 and d["testable"] == 0 and a1b_scores(rep) == []


def test_a_statement_without_a_citation_is_not_an_a1b_case(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constant `value_20` is defined near the middle of the file.")
    assert rep.result.component("A1b").detail["statements_cited"] == 0


def test_a_citation_that_does_not_exist_gives_a_testable_statement_no_support(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constant `value_20` is defined near the middle (ghost.py:20).")
    assert a1b_scores(rep) == [0.0]


def test_a_range_out_of_the_file_counts_the_file_but_not_the_window(tmp_path: Path) -> None:
    rep = a1b(tmp_path, "The constant `value_20` is defined near the middle (a.py:90-95).")
    assert a1b_scores(rep) == [0.5]


def test_a_planted_wrong_identifier_loses_support(tmp_path: Path) -> None:
    good = a1b(tmp_path / "g", "The constant `value_20` is defined near the middle (a.py:20).")
    bad = a1b(tmp_path / "b", "The constant `value_2O` is defined near the middle (a.py:20).")
    assert a1b_scores(good) == [1.0] and a1b_scores(bad) == [0.0]


def test_the_component_counts_full_scores_and_reports_the_mean(tmp_path: Path) -> None:
    sentences = [f"The constant `value_{i:02d}` is defined near the middle (a.py:{i})." for i in range(1, 11)]
    sentences += ["The constant `value_30` is defined near the middle (a.py:1).",           # elsewhere: 0.5
                  "The constant `value_zz` is defined near the middle (a.py:1)."]           # absent: 0
    rep = run(tmp_path, doc(*sentences), SRC)
    c = rep.result.component("A1b")
    assert (c.k, c.n) == (10, 12) and c.value == pytest.approx(wilson_lower(10, 12))
    assert c.detail["mean_support"] == pytest.approx((10 + 0.5 + 0) / 12)
    assert (c.detail["full"], c.detail["partial"], c.detail["absent"]) == (10, 1, 1)


# ── C2: coverage ─────────────────────────────────────────────────────────────────────────────────────────────
def test_citation_coverage_is_an_exact_ratio(tmp_path: Path) -> None:
    rep = run(tmp_path, doc(
        "The constant `value_01` is defined at the very top (a.py:1).",
        "The constant `value_02` is defined near the top (a.py:2).",
        "A statement that carries no citation at all stands here.",
        "A statement whose citation is broken stands here (ghost.py:3).",
    ), SRC)
    c = rep.result.component("C2")
    assert c.status == "measured" and (c.k, c.n) == (2, 4) and c.value == 0.5
    assert (c.detail["uncited"], c.detail["cited_failed"]) == (1, 1)


def test_a_statement_with_one_broken_citation_among_good_ones_is_not_covered(tmp_path: Path) -> None:
    rep = run(tmp_path, doc("The constant `value_01` is defined at the very top (a.py:1, ghost.py:9)."), SRC)
    c = rep.result.component("C2")
    assert (c.k, c.n) == (0, 1)


def test_coverage_is_not_applicable_when_there_is_nothing_to_cover(tmp_path: Path) -> None:
    rep = run(tmp_path, {"d.md": "# Only a title\n"}, SRC)
    assert rep.result.component("C2").status == "not_applicable"
    assert rep.result.score is None


def test_a_row_or_item_counts_from_three_words_a_sentence_from_six(tmp_path: Path) -> None:
    text = "# T\n\nOnly five words in here.\n\nExactly six words are in here.\n\n- three words here\n- two words\n\n| a b c | d |\n|--|--|\n| x y | z |\n"
    rep = run(tmp_path, {"d.md": text}, SRC)
    # the six-word sentence, the three-word item and the three-word data row; the table's header row is not a statement
    assert rep.result.component("C2").detail["statements"] == 3

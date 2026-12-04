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


# ── A1b: the directory rule (DQ-0.3.1, follow-up 1.3) ─────────────────────────────────────────────────────────
# A bare file name (a final segment with an extension) is present when a file of that name exists anywhere under a directory
# that the SAME statement names or cites. The cited lines still decide every other token, and the scale is still 1 / 0.5 / 0.
README_LINES = (
    "## Deploying: `scripts/deploy/`\n"
    "\n"
    "Numbered steps: `00-bootstrap` (read-only preflight), `01-create-secrets`, `02-deploy-stacks`,\n"
    "`05-verify-deploy` (read-only) and `06-canary` (a real session on a synthetic repository).\n"
    "The names `value_one` and `value_two` are listed here.\n"
    "The folders `scripts/smoke`, `service`, `scripts/elsewhere` and `scripts/` are named here too.\n"
)
DIR_SRC = {
    "README.md": README_LINES + "\n" * 20 + "A much later line that mentions 18-deploy-account-trail.sh once.\n",
    "scripts/deploy/00-bootstrap.sh": "echo one\n",
    "scripts/deploy/01-create-secrets.sh": "echo two\n",
    "scripts/deploy/18-deploy-account-trail.sh": "echo last\n",
    "scripts/deploy/lib/helper.py": "x = 1\n",
    "scripts/smoke/check.py": "y = 2\n",
    "scripts/ops/start-session.sh": "echo go\n",
    "service/main.py": "z = 3\n",
    "other/only_here.py": "w = 4\n",
}
LAST = "`18-deploy-account-trail.sh`"


def dir_rule(tmp_path: Path, sentence: str, src: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return run(tmp_path, doc(sentence), DIR_SRC if src is None else src)


def test_a_file_name_under_a_directory_the_statement_names_is_present(tmp_path: Path) -> None:
    # the cited lines of README.md do not hold the name; the directory does hold the file
    rep = dir_rule(tmp_path, f"The directory `scripts/deploy` holds {LAST} as the last step (README.md:1-4).")
    assert a1b_scores(rep) == [1.0]
    assert not [f for f in rep.findings if f.rule.startswith("support-")]


def test_without_the_directory_the_same_statement_is_still_unsupported(tmp_path: Path) -> None:
    rep = dir_rule(tmp_path, f"The last step is {LAST} and it is listed here (README.md:1-4).")
    assert a1b_scores(rep) == [0.5]        # the name is in the cited FILE (a later line), not in its lines: the old scale, unchanged
    rep2 = dir_rule(tmp_path / "x", f"The last step is {LAST} and it is listed here (README.md:1-4).",
                    src=DIR_SRC | {"README.md": README_LINES})
    assert a1b_scores(rep2) == [0.0] and [f.rule for f in rep2.findings if f.rule.startswith("support-")] == ["support-absent"]


@pytest.mark.parametrize("written", [
    "`scripts/deploy`", "`scripts/deploy/`", "scripts/deploy/", "scripts/deploy", "`./scripts/deploy`",
    "scripts/deploy.",                      # a sentence that ends with it
])
def test_a_directory_is_named_with_or_without_a_code_span_and_a_trailing_slash(tmp_path: Path, written: str) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, f"Under {written} there is {LAST} for the account trail (README.md:1-4)", src)
    assert a1b_scores(rep) == [1.0], written


def test_the_file_may_be_anywhere_in_the_subtree_of_the_directory(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    top = dir_rule(tmp_path / "top", "The folder `scripts/` holds `18-deploy-account-trail.sh` somewhere (README.md:1-4).", src)
    deep = dir_rule(tmp_path / "deep", "The folder `scripts/` holds `helper.py` somewhere (README.md:1-4).", src)
    assert a1b_scores(top) == [1.0] and a1b_scores(deep) == [1.0]            # `scripts/deploy/lib/helper.py`: three levels down


def test_a_file_that_exists_only_under_another_directory_is_not_supported(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, f"The directory `scripts/smoke` holds {LAST} as the last step (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]
    rep2 = dir_rule(tmp_path / "b", "The directory `service` holds `check.py` as the only script (README.md:1-4).", src)
    assert a1b_scores(rep2) == [0.0]        # `check.py` exists, under scripts/smoke, not under service


def test_a_name_that_exists_nowhere_is_not_supported(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, "The directory `scripts/deploy` holds `19-deploy-nothing.sh` as the last step (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]


def test_a_directory_that_does_not_exist_names_nothing(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, f"The directory `scripts/elsewhere` holds {LAST} as the last step (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]


def test_a_word_without_a_slash_does_not_name_a_directory(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, f"The scripts directory holds {LAST} as the last step (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]


def test_the_directory_of_a_file_path_is_not_named_by_the_path(tmp_path: Path) -> None:
    """`scripts/deploy/00-bootstrap.sh` names a FILE. It does not make every file of `scripts/deploy` present (a decision:
    the rule asks for a directory written as one)."""
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, f"The step `scripts/deploy/00-bootstrap.sh` comes before {LAST} in the list (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]


def test_a_path_is_not_a_bare_file_name_so_a_wrong_path_is_not_helped(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, "The directory `scripts/deploy` holds the file `scripts/smoke/18-deploy-account-trail.sh` as its last step (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]


def test_a_token_that_is_not_a_file_name_still_needs_the_cited_lines(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    good = dir_rule(tmp_path / "g", f"The directory `scripts/deploy` holds {LAST} and the name `value_one` (README.md:1-5).", src)
    assert a1b_scores(good) == [1.0]
    absent = dir_rule(tmp_path / "a", f"The directory `scripts/deploy` holds {LAST} and the name `value_nine` (README.md:1-5).", src)
    assert a1b_scores(absent) == [0.0]                    # the file name is fine; the other token is in no cited line
    elsewhere = dir_rule(tmp_path / "e", f"The directory `scripts/deploy` holds {LAST} and `lonely_tail_name` (README.md:1-5).",
                         DIR_SRC | {"README.md": README_LINES + "\n" * 20 + "lonely_tail_name is far below.\n"})
    assert a1b_scores(elsewhere) == [0.5]                 # in the cited file but not the lines: the old half mark, not full
    number = dir_rule(tmp_path / "n", f"The directory `scripts/deploy` holds {LAST} and the number 4242 (README.md:1-5).", src)
    assert a1b_scores(number) == [0.0]


def test_a_name_found_elsewhere_in_the_cited_file_is_raised_to_present_by_the_directory(tmp_path: Path) -> None:
    """Level 1 (in the file, not in the lines) becomes level 2 when the name also exists under a named directory: "present"
    is one thing, whichever way it is shown."""
    rep = dir_rule(tmp_path, f"The directory `scripts/deploy` holds {LAST} as the last step (README.md:1-4).")
    assert a1b_scores(rep) == [1.0]
    assert a1b_scores(dir_rule(tmp_path / "x", f"The last step {LAST} is written down below (README.md:1-4).")) == [0.5]


def test_the_name_is_matched_exactly_and_in_the_case_written(tmp_path: Path) -> None:
    src = DIR_SRC | {"README.md": README_LINES}
    rep = dir_rule(tmp_path, "The directory `scripts/deploy` holds `18-Deploy-Account-Trail.sh` as the last step (README.md:1-4).", src)
    assert a1b_scores(rep) == [0.0]
    stem = dir_rule(tmp_path / "s", "The directory `scripts/deploy` holds `18-deploy-account-trai.sh` as the last step (README.md:1-4).", src)
    assert a1b_scores(stem) == [0.0]


def test_a_dead_citation_anchors_nothing(tmp_path: Path) -> None:
    """The rule loosens which tokens need the cited lines; it does not stand in for a citation that points at nothing. (The
    directory is written without a code span, so it is no token of its own: the file name is the statement's only token.)"""
    live = dir_rule(tmp_path / "live", f"The directory scripts/deploy holds {LAST} as the last step (README.md:1-4).")
    dead = dir_rule(tmp_path / "dead", f"The directory scripts/deploy holds {LAST} as the last step (ghost.py:1-4).")
    assert a1b_scores(live) == [1.0] and a1b_scores(dead) == [0.0]
    assert [f.rule for f in dead.findings if f.rule.startswith("cite-")] == ["cite-file-missing"]


def test_a_citation_whose_path_is_a_directory_names_it(tmp_path: Path) -> None:
    """The citation grammar asks for a file extension, so a directory can be cited only if its own name looks like a file
    (`assets.css/`). The branch is held anyway; A1a still says that such a citation is not a file."""
    src = {"assets.css/theme.json": "{}\n", "other/theme.json": "{}\n", "a.py": "x = 1\n"}
    rep = dir_rule(tmp_path, "The theme is kept in `theme.json` for every page (assets.css:1-3).", src)
    assert a1b_scores(rep) == [1.0]
    assert [f.rule for f in rep.findings if f.rule.startswith("cite-")] == ["cite-file-missing"]
    wrong = dir_rule(tmp_path / "w", "The theme is kept in `colors.json` for every page (assets.css:1-3).", src | {"other/colors.json": "{}\n"})
    assert a1b_scores(wrong) == [0.0]


def test_the_documents_inside_the_source_are_not_source_for_the_rule(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    write_tree(src_root, {"guide/real.md": "# real\n", "guide/notes/also.md": "# also\n", "a.py": "# the guide/ folder\n"})
    docs = src_root / "guide" / "out"
    write_tree(docs, doc("The folder `guide/` holds `real.md` and nothing else of interest (a.py:1)."))
    write_tree(docs, {"d2.md": doc("The folder `guide/` holds `d2.md` and nothing else of interest (a.py:1).")["d.md"]})
    rep = score(str(docs), str(src_root))
    by_doc = {s.doc: s.score for s in rep.statement_scores}
    assert by_doc == {"d.md": 1.0, "d2.md": 0.0}           # `d2.md` is a delivered document, not a file of the source


def test_a_symbolic_link_is_not_a_file_for_the_rule(tmp_path: Path) -> None:
    src = tmp_path / "src"
    write_tree(src, {"scripts/deploy/real.sh": "echo\n", "README.md": README_LINES})
    os.symlink(src / "scripts" / "deploy" / "real.sh", src / "scripts" / "deploy" / "alias.sh")
    write_tree(tmp_path / "docs", doc("The directory `scripts/deploy` holds `alias.sh` as a script (README.md:1-4).",
                                      "The directory `scripts/deploy` holds `real.sh` as a script (README.md:1-4)."))
    rep = score(str(tmp_path / "docs"), str(src))
    assert a1b_scores(rep) == [0.0, 1.0]                   # the walk skips links (policy): `alias.sh` is not in the listing


def test_the_directory_rule_changes_no_other_check(tmp_path: Path) -> None:
    """Same documents, with and without the directory written: only A1b's support of that statement moves."""
    a = dir_rule(tmp_path / "a", f"The directory `scripts/deploy` holds {LAST} as the last step (README.md:1-4).")
    b = dir_rule(tmp_path / "b", f"The directory `scripts/smoke` holds {LAST} as the last step (README.md:1-4).")
    assert a1b_scores(a) == [1.0] and a1b_scores(b) == [0.5]        # b: the name is in the cited FILE, on a later line: the old half mark
    for cid in ("A1a", "C2"):
        ca, cb = a.result.component(cid), b.result.component(cid)
        assert (ca.k, ca.n, ca.detail) == (cb.k, cb.n, cb.detail), cid


# The row that started it (onboarding.md line 149 of DocuGen's own delivered documents), on a small fixture: a true table row that
# names `scripts/deploy/00-bootstrap.sh` to `18-deploy-account-trail.sh`, cites a README range and "scripts/deploy (directory listing)".
ROW_149 = ("| `scripts/deploy/00-bootstrap.sh` to `18-deploy-account-trail.sh` | Numbered deploy steps; `00` is a read-only preflight, "
           "`05` read-only verification, `06` a canary session on a synthetic repository | README.md:1-4, scripts/deploy (directory listing) |")


def table_doc(row: str) -> dict[str, str]:
    return {"d.md": "# T\n\n| Path | What | Source |\n|---|---|---|\n" + row + "\n"}


def test_the_row_of_line_149_is_supported_by_the_directory_it_names(tmp_path: Path) -> None:
    rep = run(tmp_path, table_doc(ROW_149), DIR_SRC | {"README.md": README_LINES})
    assert a1b_scores(rep) == [1.0]
    assert not [f for f in rep.findings if f.rule.startswith("support-")]


def test_the_row_of_line_149_has_a_full_path_a_bare_name_and_three_numbers(tmp_path: Path) -> None:
    from docugen.quality.tokens import support_tokens

    assert support_tokens(ROW_149) == ["scripts/deploy/00-bootstrap.sh", "18-deploy-account-trail.sh", "00", "05", "06"]


def test_the_wrong_directory_plant_makes_the_row_fall(tmp_path: Path) -> None:
    """The planted error: `scripts/deploy` becomes a directory that lacks the files. A1b must fall."""
    src = DIR_SRC | {"README.md": README_LINES}
    right = run(tmp_path / "r", table_doc(ROW_149), src)
    planted = run(tmp_path / "p", table_doc(ROW_149.replace("scripts/deploy", "scripts/smoke")), src)
    assert a1b_scores(right) == [1.0] and a1b_scores(planted) == [0.0]
    before, after = right.result.component("A1b"), planted.result.component("A1b")
    assert (before.k, before.n) == (1, 1) and (after.k, after.n) == (0, 1)
    assert [f.rule for f in planted.findings if f.rule.startswith("support-")] == ["support-absent"]
    # a directory that does not exist at all falls too
    ghost = run(tmp_path / "g", table_doc(ROW_149.replace("scripts/deploy", "scripts/nowhere")), src)
    assert a1b_scores(ghost) == [0.0]


def test_replacing_only_one_of_the_two_mentions_is_a_limit_the_rule_cannot_see(tmp_path: Path) -> None:
    """A limit, stated in the README: the statement still names a directory that holds the file, so it is supported. The rule
    does not check that the statement's other paths agree with that directory."""
    src = DIR_SRC | {"README.md": README_LINES}
    half = run(tmp_path, table_doc(ROW_149.replace("`scripts/deploy/00-bootstrap.sh`", "`scripts/smoke/00-bootstrap.sh`")), src)
    assert a1b_scores(half) == [1.0]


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


def test_the_cap_on_named_directories_is_32_and_the_first_32_are_read(tmp_path: Path) -> None:
    """MAX_NAMED_DIRS bounds the work of a hostile statement: the first 32 directories that exist are read, a later one is not.
    The folder names are in the cited lines, so the only token left to the rule is the file name."""
    folders = ", ".join(f"`d{i:02d}/`" for i in range(33))
    readme = README_LINES + f"Folders: {folders}.\n"
    base = {"README.md": readme} | {f"d{i:02d}/a.py": "x = 1\n" for i in range(33)}
    sentence = f"The folders {folders} hold `target.sh` among them (README.md:1-4)."
    in_32nd = dir_rule(tmp_path / "a", sentence, base | {"d31/target.sh": "echo 32nd\n"})
    assert a1b_scores(in_32nd) == [1.0]                 # d31 is the 32nd directory named: read
    in_33rd = dir_rule(tmp_path / "b", sentence, base | {"d32/target.sh": "echo 33rd\n"})
    assert a1b_scores(in_33rd) == [0.0]                 # d32 is the 33rd: not read, so the rule does not apply (it can only lower a score)


def test_paths_that_are_not_directories_do_not_use_up_the_cap(tmp_path: Path) -> None:
    ghosts = ", ".join(f"`ghost/n{i:02d}`" for i in range(40))
    src = DIR_SRC | {"README.md": README_LINES + f"Not folders: {ghosts}.\n"}
    rep = dir_rule(tmp_path, f"Not folders: {ghosts}; but the folder `scripts/deploy` holds {LAST} (README.md:1-4).", src)
    assert a1b_scores(rep) == [1.0]

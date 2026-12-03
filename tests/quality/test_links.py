from __future__ import annotations

from pathlib import Path

import pytest

from docugen.quality.links import github_slug
from docugen.quality.model import wilson_lower
from docugen.quality.score import score
from tests.quality.util import run, write_tree


@pytest.mark.parametrize("heading, slug", [
    ("Hello, World!", "hello-world"),
    ("`code` in *heading*", "code-in-heading"),
    ("A & B", "a--b"),
    ("Snake_case Title", "snake_case-title"),
    ("1. Step one", "1-step-one"),
    ("[Link text](https://x.example/y) after", "link-text-after"),
    ("Mixed <b>HTML</b> here", "mixed-html-here"),
    ("API reference (v1)", "api-reference-v1"),
    ("Café au lait", "café-au-lait"),
    ("Two  spaces", "two--spaces"),
    ("_Emphasised_ heading", "emphasised-heading"),
])
def test_github_slug_rule(heading: str, slug: str) -> None:
    assert github_slug(heading) == slug


def links_doc(*links: str, extra: str = "") -> dict[str, str]:
    return {"d.md": "# Top\n\n## Part One\n\n## Part One\n\n<a name=\"manual\"></a>\n\n" + "\n".join(links) + "\n" + extra,
            "other.md": "# Other\n\n## Deep Dive\n", "img/p.png": "x"}


def c1(tmp_path: Path, *links: str, extra: str = "", src: dict[str, str] | None = None, **kw: object):  # type: ignore[no-untyped-def]
    return run(tmp_path, links_doc(*links, extra=extra), src or {"s.py": "x = 1\n"}, **kw)


def test_targets_and_anchors_that_resolve(tmp_path: Path) -> None:
    good = [f"[l{i}]({t})" for i, t in enumerate([
        "other.md", "other.md#deep-dive", "#part-one", "#part-one-1", "#manual", "#top", "img/p.png", "./other.md",
        "other.md?plain=1", "other.md#DEEP-DIVE", "../s.py", "../s.py#L1-L3", "other.md#user-content-deep-dive"])]
    rep = c1(tmp_path, *good)
    c = rep.result.component("C1")
    assert (c.k, c.n) == (13, 13) and c.value == pytest.approx(wilson_lower(13, 13)), rep.findings


@pytest.mark.parametrize("link, rule", [
    ("[x](missing.md)", "link-target-missing"),
    ("[x](other.md#nope)", "link-anchor-missing"),
    ("[x](#nope)", "link-anchor-missing"),
    ("[x](#part-one-2)", "link-anchor-missing"),
    ("[x](../../etc/passwd)", "link-escapes-root"),
    ("[x](../missing.py)", "link-target-missing"),
    ("[x]()", "link-empty"),
    ("![alt](img/missing.png)", "link-target-missing"),
])
def test_links_that_do_not_resolve(tmp_path: Path, link: str, rule: str) -> None:
    rep = c1(tmp_path, link)
    c = rep.result.component("C1")
    assert (c.k, c.n) == (0, 1)
    assert [f.rule for f in rep.findings if f.rule.startswith("link-")] == [rule]


def test_web_and_other_addresses_are_excluded_and_counted(tmp_path: Path) -> None:
    rep = c1(tmp_path, "[a](https://example.com/x)", "[b](http://example.com)", "[c](//cdn.example/x)",
             "[d](mailto:a@b.example)", "[e](/abs/path)", "<https://example.com/auto>", "[f](other.md)")
    d = rep.result.component("C1").detail
    assert d["web_excluded"] == 4 and d["other_scheme_excluded"] == 1 and d["absolute_excluded"] == 1
    assert (rep.result.component("C1").k, rep.result.component("C1").n) == (1, 1)


def test_links_in_code_and_fences_are_not_links(tmp_path: Path) -> None:
    rep = c1(tmp_path, "`[x](missing.md)`", extra="\n```\n[y](missing2.md)\n```\n")
    assert rep.result.component("C1").n == 0


def test_an_anchor_into_a_file_that_is_not_markdown_is_unverifiable(tmp_path: Path) -> None:
    rep = c1(tmp_path, "[x](../s.py#some-heading)", "[y](img/p.png#frag)")
    c = rep.result.component("C1")
    assert c.n == 0 and c.detail["anchor_unverifiable"] == 2


def test_links_are_counted_per_occurrence_and_images_too(tmp_path: Path) -> None:
    rep = c1(tmp_path, "[a](other.md)", "[b](other.md)", "![c](img/p.png)")
    d = rep.result.component("C1").detail
    assert rep.result.component("C1").n == 3 and d["images"] == 1


def test_fewer_than_ten_links_is_not_measured(tmp_path: Path) -> None:
    rep = c1(tmp_path, *["[a](other.md)"] * 9)
    assert rep.result.component("C1").status == "not_measured"


def test_reference_style_definitions_are_links(tmp_path: Path) -> None:
    rep = c1(tmp_path, "[a][ref] and [b][gone]", "", "[ref]: other.md", "[gone]: missing.md")
    c = rep.result.component("C1")
    assert (c.k, c.n) == (1, 2)


def test_relative_links_resolve_against_where_the_documents_sit_in_the_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_tree(repo, {"openapi/x.yaml": "a: 1\n", "README.md": "# Readme\n\n## Install\n"})
    write_tree(repo / "docs" / "docugen", {"api.md": "# Api\n\n[contract](../../openapi/x.yaml) [root](../../README.md#install) "
                                                      "[bad](../../README.md#nope) [out](../../../x)\n"})
    rep = score(str(repo / "docs" / "docugen"), str(repo))
    assert rep.stats["docs_mount"] == "docs/docugen"
    assert (rep.result.component("C1").k, rep.result.component("C1").n) == (2, 4)
    assert sorted(f.rule for f in rep.findings if f.rule.startswith("link-")) == ["link-anchor-missing", "link-escapes-root"]


def test_an_explicit_mount_for_documents_kept_outside_the_source(tmp_path: Path) -> None:
    d = write_tree(tmp_path / "out", {"api.md": "# Api\n\n[contract](../openapi/x.yaml)\n"})
    s = write_tree(tmp_path / "repo", {"openapi/x.yaml": "a: 1\n"})
    default = score(str(d), str(s))                              # delivered under docs/: ../openapi/x.yaml resolves
    assert default.stats["docs_mount"] == "docs" and default.result.component("C1").k == 1
    deeper = score(str(d), str(s), docs_mount="docs/docugen")    # one level deeper: it would need ../../
    assert deeper.result.component("C1").k == 0
    root = score(str(d), str(s), docs_mount="")                  # documents at the repository root: it leaves it
    assert [f.rule for f in root.findings if f.rule.startswith("link-")] == ["link-escapes-root"]

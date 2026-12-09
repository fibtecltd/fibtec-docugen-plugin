"""The advice about diagrams the PDF printer would cut (docugen.verify.print_fit).

The golden numbers below are what ``planFigure`` of the printer (claude-docker-ecs, docugen/render/pdf/lib/figures.mjs) answers for
the same SVG text, read on 2026-12-09. The port also agreed with the printer's part count on 73 distinct SVGs of real deliveries
(Mermaid and PlantUML, text measured in a browser); this file holds the cases that need no browser.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from docugen.verify import print_fit
from docugen.verify.__main__ import main

MERMAID_ROOT = '<svg id="my-svg" width="100%" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">'
STYLE_16 = "<style>#my-svg{{font-family:sans-serif;font-size:16px;fill:#333;}}</style>"


def mermaid(w: int, h: int, style: str | None = None) -> str:
    return MERMAID_ROOT.format(w=w, h=h) + (style or STYLE_16.format()) + "</svg>"


def plantuml(declared_w: int, declared_h: int, w: int, h: int, px: int = 14) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{declared_w}px" height="{declared_h}px" viewBox="0 0 {w} {h}">'
            f'<text font-size="{px}">a</text><text font-size="{px}">b</text></svg>')


# (name, svg text, parts, orientation, scale) from the printer's planFigure
GOLDEN = [
    ("whole on a portrait page", mermaid(800, 600), 1, "portrait", None),
    ("three portrait parts: a sequence diagram of 2378 x 1135", mermaid(2378, 1135), 3, "portrait", 0.5370),
    ("two landscape parts: a component diagram of 1805 x 653", plantuml(1354, 490, 1805, 653), 2, "landscape", 0.6164),
    ("two portrait parts: a deployment diagram of 1550 x 1077", plantuml(1163, 808, 1550, 1077), 2, "portrait", 0.5659),
    ("one part on a landscape page: 1600 x 700 is whole there", mermaid(1600, 700, "<style>#my-svg{font-size:16px;}</style>"), 1,
     "landscape", 0.4695),
]


@pytest.mark.parametrize("name,svg,parts,orientation,scale", GOLDEN, ids=[g[0] for g in GOLDEN])
def test_the_plan_is_the_printers(name: str, svg: str, parts: int, orientation: str, scale: float | None) -> None:
    plan = print_fit.plan_figure(svg)
    assert plan is not None
    assert (plan.parts, plan.orientation) == (parts, orientation)
    if scale is not None:
        assert plan.scale == pytest.approx(scale, abs=1e-4)


def test_a_diagram_that_is_cut_into_too_many_pages_is_left_alone_as_the_printer_leaves_it() -> None:
    assert print_fit.plan_figure(plantuml(3000, 3000, 4000, 4000, px=12)) is None
    assert print_fit.fit_notes(plantuml(3000, 3000, 4000, 4000, px=12).encode()) == []


def test_mermaid_text_is_the_size_of_its_root_rule_and_not_of_the_rules_that_match_nothing() -> None:
    # a state diagram declares 10 px in rules that match nothing and draws everything at the root's 16
    style = "<style>#my-svg{font-size:16px;}#my-svg .x{font-size:10px;}.y{font-size:10px}.z{font-size:10px}</style>"
    assert print_fit.typical_text_px(mermaid(900, 700, style), "my-svg") == 16
    assert print_fit.plan_figure(mermaid(1000, 900, style)).parts == 1  # whole: 16 px text is plenty
    assert print_fit.typical_text_px(plantuml(100, 100, 100, 100, px=14)) == 14
    assert print_fit.typical_text_px("<svg/>") == print_fit.FALLBACK_TEXT_PX
    assert print_fit.typical_text_px('<svg id="a"><text font-size="9pt">x</text></svg>', "a") == 12  # 9 pt is 12 px


def test_what_the_note_says_and_the_sizes_it_gives() -> None:
    (note,) = print_fit.fit_notes(mermaid(2378, 1135).encode(), "docs/diagrams/job.svg")
    assert note.startswith("docs/diagrams/job.svg: note [prints-in-parts] ")
    assert "2378 x 1135 px" in note and "3 parts" in note
    (portrait, landscape) = print_fit.largest_whole(16)
    assert portrait == (1153, 1393) and landscape == (1716, 920)
    assert "1153 x 1393 px (a portrait page)" in note and "1716 x 920 px (a landscape page)" in note
    # and a diagram of exactly those sizes prints whole, one pixel over is cut
    assert print_fit.plan_figure(mermaid(1153, 1393)).parts == 1
    assert print_fit.plan_figure(mermaid(1154, 1393)).parts > 1
    assert print_fit.fit_notes(mermaid(800, 600).encode(), "x.svg") == []
    assert print_fit.fit_notes(b"not an svg at all", "x.svg") == []
    assert print_fit.fit_notes(b"\xff\xfe<svg", "x.svg") == []


def test_a_note_is_advice_and_never_a_finding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    big = tmp_path / "big.svg"
    big.write_text(mermaid(2378, 1135))
    small = tmp_path / "small.svg"
    small.write_text(mermaid(800, 600))
    assert main(["svg", str(big), str(small)]) == 0  # the exit status is the findings', and there are none
    out = capsys.readouterr().out.splitlines()
    assert any("note [prints-in-parts]" in line and "big.svg" in line for line in out)
    assert not any("small.svg" in line for line in out)
    assert "clean" in out
    assert out[-1].startswith("1 note(s): advice about how the PDF prints, not findings")
    # the JSON output is the findings alone, as it always was
    assert main(["--json", "svg", str(big)]) == 0
    assert capsys.readouterr().out.strip() == "[]"
    # notes do not pile up from one run to the next
    assert main(["svg", str(small)]) == 0
    assert capsys.readouterr().out.strip() == "clean"


def test_an_svg_with_a_finding_gets_the_finding_and_no_note(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.svg"
    bad.write_text(mermaid(2378, 1135).replace("</svg>", "<script>alert(1)</script></svg>"))
    assert main(["svg", str(bad)]) == 1
    out = capsys.readouterr().out
    assert "[" in out and "finding(s)" in out
    assert "prints-in-parts" not in out


@pytest.mark.parametrize("hostile", [
    "<svg " * 60_000,
    '<svg a="' * 60_000,
    "<svg " + 'a="' + "b" * 300_000,
    "<svg id=\"x\" viewBox=\"0 0 9 9\">" + "#x{" * 100_000,
    "<svg id=\"x\" viewBox=\"0 0 9 9\">" + "font-size:" * 60_000,
    "<svg " + "viewBox=\"" + "1 " * 150_000 + "\">",
    "<svg width=\"" + "1" * 200_000 + "\" height=\"1\">",
], ids=["svg starts", "quotes", "open quote", "rule starts", "declarations", "long viewBox", "long number"])
def test_hostile_text_is_read_in_linear_time(hostile: str) -> None:
    start = time.perf_counter()
    print_fit.fit_notes(hostile.encode())
    assert time.perf_counter() - start < 2.0

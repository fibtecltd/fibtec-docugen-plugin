"""Advice, not a rule: would the PDF printer print this diagram in parts?

The printer (``docugen/render/pdf`` in the box image, ``lib/figures.mjs``) keeps the text of a diagram at 7 pt or
more. A diagram too big for a page at that size is cut into parts, one page each, and a cut goes through boxes,
labels and connectors wherever it falls. A diagram that is small enough is printed whole. This module tells the
writer which of the two a rendered SVG will be, while there is still time to split the diagram or shorten its labels.

It is a NOTE and never a finding: a diagram that is cut is still delivered, so nothing here can fail a session or a
delivery. ``fit_notes`` is called by the ``svg`` command of ``docugen.verify`` for the writer's benefit; the deliver
step calls ``svg_sanitize`` directly and does not see it.

The numbers and the rule are the printer's, ported from ``figures.mjs`` (``planFigure``), and must move with it. One
difference: the printer asks a browser how large the text is DRAWN, and this module cannot, so it reads the size the
SVG declares (Mermaid: the font size of its root rule; PlantUML: the median of its ``font-size`` attributes). The SVG
is the writer's output and may be hostile: every pattern here is linear in the length of the text.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

MM = 72 / 25.4  # points per millimetre
MARGIN_MM = {"top": 18, "bottom": 20, "left": 16, "right": 16}
MIN_TEXT_PT = 7.0
FALLBACK_TEXT_PX = 12.0
NATURAL_SCALE = 0.75  # points per CSS pixel: a diagram is never drawn larger than it is (unless the minimum says so)
OVERLAP_LINES = 4
MAX_FIGURE_PAGES = 12
PORTRAIT_FIGURE_HEIGHT_MM = 215
LANDSCAPE_CAPTION_ROOM_MM = 30
SANE_TEXT_PX = (4.0, 72.0)
MAX_UNITS = 1e6

PORTRAIT = (
    (210 - MARGIN_MM["left"] - MARGIN_MM["right"]) * MM,
    PORTRAIT_FIGURE_HEIGHT_MM * MM,
)
LANDSCAPE = (
    (297 - MARGIN_MM["left"] - MARGIN_MM["right"]) * MM,
    (210 - MARGIN_MM["top"] - MARGIN_MM["bottom"] - LANDSCAPE_CAPTION_ROOM_MM) * MM,
)

# One way to read a number, so that a long run of digits cannot be split in many ways.
_NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_ATTRIBUTE = re.compile(r"""(?<![-A-Za-z0-9_:.])([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_PIXELS = re.compile(rf"^\s*({_NUMBER})(?:\s*px)?\s*$")
_DECLARATION = re.compile(rf"""font-size\s*[:=]\s*(?:["']\s*)?({_NUMBER})(px|pt)?(?![A-Za-z%.0-9])""", re.IGNORECASE)
_SVG_START = re.compile(r"<svg(?![-A-Za-z0-9_:.])", re.IGNORECASE)


@dataclass(frozen=True)
class Plan:
    """What the printer would do. ``parts`` is 1 for a diagram printed whole (on a landscape page or not)."""

    parts: int
    orientation: str  # "portrait" or "landscape"
    scale: float  # points per unit of the diagram
    width: float
    height: float
    text_px: float

    @property
    def text_pt(self) -> float:
        return self.text_px * self.scale


def _root_tag_body(text: str) -> str | None:
    """The text between ``<svg`` and the ``>`` that ends the root tag, in one pass (see figures.mjs rootTagBody)."""
    match = _SVG_START.search(text)
    if match is None:
        return None
    quote = ""
    for i in range(match.end(), len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == ">":
            return text[match.end():i]
    return None


def _attributes(tag_body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTRIBUTE.finditer(tag_body):
        out[m.group(1).lower()] = m.group(2) if m.group(2) is not None else (m.group(3) or "")
    return out


def _pixels(value: str | None) -> float | None:
    m = _PIXELS.match(value or "")
    return float(m.group(1)) if m else None


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) >> 1
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _sane(sizes: list[float]) -> list[float]:
    return [px for px in sizes if SANE_TEXT_PX[0] <= px <= SANE_TEXT_PX[1]]


def typical_text_px(svg_text: str, root_id: str | None = None) -> float:
    """The size, in px, of the text an SVG declares.

    Mermaid draws all its text at the font size of the rule for its root element (``#my-svg{...font-size:16px...}``);
    its other font-size declarations name selectors that match little or nothing (a state diagram declares 10 px in four
    rules and draws every label at 16). PlantUML puts ``font-size`` on each text. So: the root rule when there is one,
    else the median of the declarations, else a fallback.
    """
    if root_id and re.fullmatch(r"[A-Za-z][-A-Za-z0-9_]{0,60}", root_id):
        rule = re.search(rf"#{re.escape(root_id)}\{{[^}}]{{0,600}}?font-size\s*:\s*({_NUMBER})px", svg_text)
        if rule:
            sane = _sane([float(rule.group(1))])
            if sane:
                return sane[0]
    sizes = [float(m.group(1)) * (4 / 3 if (m.group(2) or "").lower() == "pt" else 1) for m in _DECLARATION.finditer(svg_text)]
    sane = _sane(sizes)
    return _median(sane) if sane else FALLBACK_TEXT_PX


def read_geometry(svg_text: str) -> tuple[float, float, float | None, float] | None:
    """``(width, height, declared_scale, text_px)`` of an SVG, or None when its root gives no usable size."""
    body = _root_tag_body(svg_text)
    if body is None:
        return None
    attrs = _attributes(body)
    width_px, height_px = _pixels(attrs.get("width")), _pixels(attrs.get("height"))
    box = [p for p in re.split(r"[\s,]+", attrs.get("viewbox", "").strip()) if p != ""]
    try:
        numbers = [float(p) for p in box]
    except ValueError:
        numbers = []
    if len(numbers) == 4 and all(math.isfinite(n) for n in numbers):
        width, height = numbers[2], numbers[3]
    elif width_px is not None and height_px is not None:
        width, height = width_px, height_px
    else:
        return None
    if not (0 < width <= MAX_UNITS and 0 < height <= MAX_UNITS):
        return None
    px_per_unit = width_px / width if width_px is not None else (height_px / height if height_px is not None else None)
    declared = None if px_per_unit is None else px_per_unit * NATURAL_SCALE
    return width, height, declared, typical_text_px(svg_text, attrs.get("id"))


def _parts_needed(total: float, span: float, overlap: float) -> int:
    if total <= span * (1 + 1e-9):
        return 1
    return math.ceil((total - overlap) / max(span - overlap, 1e-9) - 1e-9)


def _tiles_at(width: float, height: float, box: tuple[float, float], scale: float, overlap: float) -> tuple[int, int]:
    return _parts_needed(width, box[0] / scale, overlap), _parts_needed(height, box[1] / scale, overlap)


def _best_scale(width: float, height: float, box: tuple[float, float], min_scale: float, ceiling: float,
                overlap: float) -> tuple[float, int]:
    """The part count at the least scale, and the largest scale at which it is the same (figures.mjs bestScale)."""
    cols, rows = _tiles_at(width, height, box, min_scale, overlap)
    least = cols * rows
    low, high = min_scale, max(ceiling, min_scale)
    top_cols, top_rows = _tiles_at(width, height, box, high, overlap)
    if top_cols * top_rows == least:
        low = high
    for _ in range(40):
        if high - low <= 1e-9:
            break
        mid = (low + high) / 2
        c, r = _tiles_at(width, height, box, mid, overlap)
        if c * r == least:
            low = mid
        else:
            high = mid
    return low, least


def plan_figure(svg_text: str) -> Plan | None:
    """What the printer does with this SVG (figures.mjs ``planFigure``), or None when it leaves the figure as it is."""
    geo = read_geometry(svg_text)
    if geo is None:
        return None
    width, height, declared, text_px = geo
    min_scale = MIN_TEXT_PT / text_px
    fit_portrait = min(PORTRAIT[0] / width, PORTRAIT[1] / height)
    shown = fit_portrait if declared is None else min(declared, fit_portrait)
    if shown >= min_scale:
        return Plan(1, "portrait", shown, width, height, text_px)
    ceiling = max(NATURAL_SCALE, min_scale)
    overlap = OVERLAP_LINES * text_px
    best: tuple[str, float, int] | None = None
    for orientation, box in (("portrait", PORTRAIT), ("landscape", LANDSCAPE)):  # fewer parts, then bigger, then portrait
        scale, count = _best_scale(width, height, box, min_scale, ceiling, overlap)
        if best is None or count < best[2] or (count == best[2] and scale > best[1] + 1e-9):
            best = (orientation, scale, count)
    assert best is not None
    if best[2] > MAX_FIGURE_PAGES:
        return None  # printed on one page as before: too big to cut, and nothing a note can say about parts
    return Plan(best[2], best[0], best[1], width, height, text_px)


def largest_whole(text_px: float) -> tuple[tuple[int, int], tuple[int, int]]:
    """The largest (width, height), in px of the diagram, that prints whole at this text size: portrait, then landscape."""
    k = text_px / MIN_TEXT_PT
    return (int(PORTRAIT[0] * k), int(PORTRAIT[1] * k)), (int(LANDSCAPE[0] * k), int(LANDSCAPE[1] * k))


def fit_notes(data: bytes, path: str = "") -> list[str]:
    """Notes for one SVG (its bytes): empty when it prints whole or cannot be read, else one line to act on."""
    try:
        plan = plan_figure(data.decode("utf-8", errors="replace"))
    except (ValueError, ArithmeticError):
        return []
    if plan is None or plan.parts <= 1:
        return []
    (pw, ph), (lw, lh) = largest_whole(plan.text_px)
    where = path or "-"
    return [
        f"{where}: note [prints-in-parts] this diagram is {plan.width:.0f} x {plan.height:.0f} px with text of about "
        f"{plan.text_px:g} px, so the PDF prints it in {plan.parts} parts, each on its own page, and a cut goes through "
        f"boxes and labels. It prints whole at up to about {pw} x {ph} px (a portrait page) or {lw} x {lh} px (a "
        f"landscape page). Split it into two diagrams that each fit, or shorten its labels and drop what the text "
        f"around it already says, then render it again."
    ]

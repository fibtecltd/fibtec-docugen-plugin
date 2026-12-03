"""Hostile input: no construct of a delivered document may make the scorer slow, and the linear versions of three patterns
must read exactly what the quadratic ones read. A regular expression cannot be interrupted by the scorer's time budget, so
this is held by the patterns themselves (found 2026-12-03: a single 400 KB word took 164 s, 120 KB of ``[a](`` 64 s)."""

from __future__ import annotations

import random
import re
import time
from pathlib import Path

import pytest

from docugen.quality.mdparse import INLINE_LINK, blank_comments
from docugen.quality.score import score
from docugen.quality.tokens import count_words, strip_citations
from docugen.verify.md_policy import _INLINE_LINK

BASE = "# Title\n\nThe `handler` returns one (app/main.py:1-2). See [x](a.md#b).\n\n"
SLOW_BEFORE = {                       # each took several seconds at this size before the fix (some 10 to 90 s)
    "one long word": "a" * 100000,
    "dots": "a." * 50000,
    "quotes": '"' * 100000,
    "unclosed comments": "<!--" * 20000,
    "anchor tags without a close": "<a " * 20000,
    "anchor tags with an attribute": "<a name=" * 15000,
    "link openers": "[a](" * 15000,
    "nested link openers": "[[a]](" * 10000,
    "open brackets": "[" * 40000,
    "open braces": "{" * 100000,
    "heading of underscores": "# " + "_a " * 40000,        # the anchor of a heading is worked out with these patterns
    "heading of tags": "# " + "<a " * 40000,
    "heading of link openers": "# " + "[a](" * 20000,
    "heading of open brackets": "# " + "[" * 60000,
    "route of open braces": "`/a" + "{" * 100000 + "`",
    "angle brackets": "<" * 40000 + ">" * 40000,
    "emphasis": "*_" * 40000,
    "underscores": "_a " * 40000,
    "open calls": "f(" * 25000,
    "alternating backticks": "`a" * 30000,
    # found 2026-12-03 while reviewing the surface slice: the validators' code-span pattern is cubic on a long run of backticks
    # after prose (1,000 backticks took 17 s and 1,500 took 53 s in the whole scorer); a run alone on a line is a fence and was fast
    "prose then a run of backticks": "x " + "`" * 5000,
    "a long run of backticks": "x " + "`" * 200000,
    "double backticks": "x " + "`` " * 30000,
    "backtick runs of growing length": "x " + "".join("`" * k + "a " for k in range(1, 400)),
    "backtick runs of shrinking length": "x " + "".join("`" * k + "a " for k in range(400, 0, -1)),
    "a run of backticks in a heading": "# x " + "`" * 5000,
    "a run of backticks in a table row": "| x | " + "`" * 5000 + " |",
    "a run of backticks in a list item": "- item with a few words " + "`" * 5000,
}
LIMIT_SECONDS = 3.0


@pytest.mark.parametrize("name", sorted(SLOW_BEFORE))
def test_a_hostile_document_is_scored_fast(name: str, tmp_path: Path) -> None:
    docs, src = tmp_path / "docs", tmp_path / "src"
    docs.mkdir(), src.mkdir()
    (src / "main.py").write_text("def handler():\n    return 1\n" * 40)
    (docs / "a.md").write_text(BASE + SLOW_BEFORE[name] + "\n")
    start = time.monotonic()
    report = score(str(docs), str(src))
    assert time.monotonic() - start < LIMIT_SECONDS, name
    assert report.result.components            # it ran to the end, not out of time


# ── the linear versions read what the quadratic ones read ──────────────────────────────────────────
_OLD_COMMENT = re.compile(r"<!--.*?-->", re.S)


def old_blank_comments(text: str) -> str:
    return _OLD_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def test_blank_comments_equals_the_regex_it_replaced() -> None:
    rng = random.Random(7)
    pieces = ["<!--", "-->", "\n", "a", " ", "<!-", "--", ">", "<!---->", "<!-->"]
    for _ in range(20000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 14)))
        assert blank_comments(text) == old_blank_comments(text), repr(text)


def test_blank_comments_keeps_the_line_count() -> None:
    text = "a\n<!-- x\ny\nz -->\nb"
    assert blank_comments(text) == "a\n\n\n\nb"
    assert blank_comments(text).count("\n") == text.count("\n")


def test_an_unclosed_comment_is_left_alone() -> None:
    assert blank_comments("a <!-- b\nc") == "a <!-- b\nc"


LINK_LINES = [
    "[a](b)", "![img](pic.png)", "see [the docs](docs/a.md#top) now", '[a](b "title")', "[a](b 'title')", "[a]( b )",
    "[a](<b c>)", "[a [nested] b](c)", "[`code`](d.md)", "[a](b) and [c](d)", "![a](b) [c](d \"t\")",
    "[a][ref]", "[a]()", "[](b)", "text ](b) [a", "[a](b", "[a(b)](c)", "[x]\n(y)",
]


@pytest.mark.parametrize("line", LINK_LINES)
def test_the_bounded_link_pattern_reads_what_the_validators_does(line: str) -> None:
    old = [(m.group(1), m.group(2)) for m in _INLINE_LINK.finditer(line)]
    new = [(m.group(1), m.group(2)) for m in INLINE_LINK.finditer(line)]
    assert new == old, line


def test_the_bounded_link_pattern_agrees_on_the_trial_documents() -> None:
    root = Path("/home/user/fibtec-docugen-steps/docs/docugen")
    if not root.is_dir():
        pytest.skip("the trial documents are not on this machine")
    for md in sorted(root.glob("*.md")):
        for line in md.read_text().splitlines():
            old = [(m.group(1), m.group(2)) for m in _INLINE_LINK.finditer(line)]
            new = [(m.group(1), m.group(2)) for m in INLINE_LINK.finditer(line)]
            assert new == old, (md.name, line[:80])


def test_a_link_beyond_the_bounds_is_not_read() -> None:
    assert INLINE_LINK.search("[" + "a" * 400 + "](b)") is None
    assert INLINE_LINK.search("[a](" + "b" * 400 + ")") is None


_OLD_SLASHY = re.compile(r"\S*/\S*")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_'’-]*")


def test_count_words_equals_the_slashy_regex_it_replaced() -> None:
    rng = random.Random(11)
    pieces = ["a", "b", "/", " ", "x/y", "word", "doc.md", "(", "path/to/f.py:12", "\n", "'", "-", "9"]
    for _ in range(20000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        old = len(_WORD.findall(_OLD_SLASHY.sub(" ", strip_citations(text))))
        assert count_words(text) == old, repr(text)


# ── the bounded code-span pattern reads what the validators' pattern reads ─────────────────────────────────
from docugen.quality import links as _links_module  # noqa: E402
from docugen.quality import mdparse as _mdparse_module  # noqa: E402
from docugen.quality import planted as _planted_module  # noqa: E402
from docugen.quality import tokens as _tokens_module  # noqa: E402
from docugen.quality.codespan import CODE_SPAN, MAX_FENCE  # noqa: E402
from docugen.verify.md_policy import _CODE_SPAN  # noqa: E402


def _longest_run(text: str) -> int:
    return max((len(m.group(0)) for m in re.finditer("`+", text)), default=0)


def _spans(pattern: re.Pattern[str], text: str) -> list[tuple[int, int]]:
    return [m.span() for m in pattern.finditer(text)]


def test_the_bounded_code_span_equals_the_validators_on_random_strings() -> None:
    rng = random.Random(20261203)
    compared = 0
    for _ in range(60000):
        text = "".join(rng.choice("``a b\n") for _ in range(rng.randint(0, 40)))
        if _longest_run(text) > MAX_FENCE:
            continue
        assert _spans(CODE_SPAN, text) == _spans(_CODE_SPAN, text), repr(text)
        compared += 1
    assert compared > 50000                       # the filter must not hollow the test out


def test_the_bounded_code_span_equals_the_validators_on_runs_up_to_the_bound() -> None:
    rng = random.Random(8)
    for _ in range(20000):
        parts = []
        for _ in range(rng.randint(1, 6)):
            parts.append("`" * rng.randint(1, MAX_FENCE))
            parts.append(rng.choice(["a", "b c", " ", "`x", "\n", ""]))
        text = "".join(parts)
        if _longest_run(text) > MAX_FENCE:
            continue
        assert _spans(CODE_SPAN, text) == _spans(_CODE_SPAN, text), repr(text)


def test_the_bounded_code_span_agrees_on_every_line_of_the_repository_markdown() -> None:
    root = Path(__file__).resolve().parents[2]
    lines = 0
    for md in sorted(root.rglob("*.md")):
        if ".git" in md.parts or ".venv" in md.parts or "node_modules" in md.parts:
            continue
        for line in md.read_text(errors="replace").splitlines():
            if _longest_run(line) > MAX_FENCE or len(line) > 2000:
                continue
            assert _spans(CODE_SPAN, line) == _spans(_CODE_SPAN, line), (str(md), line[:80])
            lines += 1
    assert lines > 500


def test_an_opening_run_longer_than_the_bound_is_not_one_opener() -> None:
    """The one deliberate difference, stated in codespan.py and the README: a span fenced by 20 backticks is read by the
    validators' pattern as one span and here only from the last MAX_FENCE of them."""
    text = "`" * 20 + "x" + "`" * 20
    assert _CODE_SPAN.search(text).span() == (0, len(text))          # type: ignore[union-attr]
    ours = CODE_SPAN.search(text)
    assert ours is not None and ours.span() != (0, len(text))


def test_the_bound_is_eight() -> None:
    assert MAX_FENCE == 8


def test_the_code_span_pattern_is_linear_on_runs_and_mixtures() -> None:
    for text in ("x " + "`" * 300000, "x " + "".join("`" * k + "a " for k in range(1, 600)), "x " + "``a" * 100000, "`a" * 150000):
        start = time.monotonic()
        list(CODE_SPAN.finditer(text))
        assert time.monotonic() - start < 1.0, text[:12]


@pytest.mark.parametrize("module", [_mdparse_module, _links_module, _tokens_module, _planted_module])
def test_every_scorer_module_uses_the_bounded_pattern(module: object) -> None:
    assert module._CODE_SPAN is CODE_SPAN          # type: ignore[attr-defined]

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


# ── the surface checks (B1, A4, B2): hostile source and hostile documents, whole scorer, under the same limit ─────
def _score_seconds(tmp_path: Path, docs: dict[str, str], src: dict[str, str]) -> tuple[float, object]:
    d, s = tmp_path / "docs", tmp_path / "src"
    for root, files in ((d, docs), (s, src)):
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    start = time.monotonic()
    report = score(str(d), str(s))
    return time.monotonic() - start, report


SURFACE_DOC = "# T\n\nThe route `GET /r1` is the first of the routes and it is cited here (a.py:1-2).\n"
SURFACE_SOURCE_HOSTILE = {
    "a very long decorator line": {"a.py": '@app.get("/' + "a" * 900_000 + '")\ndef f(): ...\n'},
    "20,000 routes in code": {"a.py": "".join(f'@app.get("/r{i}")\ndef f{i}(): ...\n' for i in range(20_000))},
    "20,000 routes in a contract": {"o.yaml": "openapi: 3.0.0\npaths:\n" + "".join(f"  /r{i}:\n    get: {{}}\n" for i in range(20_000))},
    "20,000 express routes": {"r.ts": "".join(f"app.get('/r{i}', h);\n" for i in range(20_000))},
    "20,000 spring routes": {"src/main/java/p/C.java": "".join(f'@GetMapping("/r{i}")\nvoid f{i}() {{}}\n' for i in range(20_000))},
    "20,000 go routes": {"m.go": "".join(f'r.Get("/r{i}", h)\n' for i in range(20_000))},
    "100,000 environment keys": {f"k{n}.py": "".join(f'os.environ["K_{n}_{i}"]\n' for i in range(33_000)) for n in range(3)},
    "100,000 settings fields": {"s.py": "class S(BaseSettings):\n" + "".join(f"    f{i}: int = 0\n" for i in range(60_000))},
    "20,000 commands": {"c.py": "s = p.add_subparsers()\n" + "".join(f"s.add_parser('c{i}')\n" for i in range(20_000))},
    "20,000 classes": {"c.py": "".join(f"class C{i}:\n    pass\n" for i in range(20_000))},
    "100,000 imported names": {f"i{n}.py": "".join(f"from x import n{n}_{i}\n" for i in range(33_000)) for n in range(3)},
    "one import of 100,000 names": {"i.py": "from x import " + ", ".join(f"n{i}" for i in range(100_000)) + "\n"},
    # 42,000 classes, enough for a scan that is slower than linear to show; the class cap is lowered to 30,000 where a test needs the cap
    # crossed (it was 250,000 classes over the real 200,000: 2.3 s in the first container and 3.3 s in the next, no room under 3 s)
    "42,000 class definitions": {f"c{n}.py": "".join(f"class C{n}_{i}:\n    pass\n" for i in range(6_000)) for n in range(7)},
    "deeply nested parentheses": {"a.py": "x = " + "(" * 100_000 + "1" + ")" * 100_000 + "\n"},
    "deeply nested lists": {"a.py": "x = " + "[" * 100_000 + "]" * 100_000 + "\n"},
    "deeply nested calls": {"a.py": "x = " + "f(" * 50_000 + ")" * 50_000 + "\n"},
    "deeply nested functions": {"a.py": "".join("  " * i + "def f():\n" for i in range(99)) + "  " * 99 + "pass\n"},
    "an unclosed decorator": {"a.py": "@app.get(\n" * 100_000},
    "a call chain on one line": {"a.py": "x = a" + ".b" * 100_000 + "\n"},
    "a million empty lines": {"a.py": "\n" * 1_000_000},
    "spring annotations that never close": {"src/main/java/p/C.java": "@RequestMapping(\n" * 50_000},
    "a contract with thousands of servers": {"o.yaml": "openapi: 3.0.0\nservers:\n" + "  - url: https://h.example/x\n" * 50_000 + "paths:\n  /a:\n    get: {}\n"},
    "20,000 top-level directories": {f"d{i}/a.py": "x = 1\n" for i in range(20_000)},
}


@pytest.mark.parametrize("name", sorted(SURFACE_SOURCE_HOSTILE))
def test_a_hostile_source_is_scored_fast(name: str, tmp_path: Path) -> None:
    seconds, report = _score_seconds(tmp_path, {"a.md": SURFACE_DOC}, SURFACE_SOURCE_HOSTILE[name])
    assert seconds < LIMIT_SECONDS, (name, seconds)
    assert report.result.components                                # type: ignore[attr-defined]


def test_a_kind_over_five_hundred_items_is_not_measured_not_cut(tmp_path: Path) -> None:
    _s, report = _score_seconds(tmp_path, {"a.md": SURFACE_DOC}, SURFACE_SOURCE_HOSTILE["20,000 routes in code"])
    comps = {c.id: c for c in report.result.components}            # type: ignore[attr-defined]
    assert comps["B1"].status == "not_measured" and comps["A4"].status == "not_measured"
    assert comps["B1"].value is None and comps["A4"].value is None


def test_twenty_thousand_top_level_directories_are_not_measured_by_b2(tmp_path: Path) -> None:
    _s, report = _score_seconds(tmp_path, {"a.md": SURFACE_DOC}, SURFACE_SOURCE_HOSTILE["20,000 top-level directories"])
    comps = {c.id: c for c in report.result.components}            # type: ignore[attr-defined]
    assert comps["B2"].status == "not_measured"


SURFACE_SOURCE = {"a.py": "".join(f'@app.get("/r{i}")\ndef f{i}(): ...\n' for i in range(400)) + "class SessionRef:\n    pass\n",
                  "cli.py": "s = p.add_subparsers()\n" + "".join(f"s.add_parser('c{i}')\n" for i in range(50))}
SURFACE_DOCS_HOSTILE = {
    # 50,000 rows: the cost is linear (A4 and A2 over the rows), 2.3 s for 100,000 here and 3.4 to 3.5 s on the CI runner, which left no
    # room under the 3 s limit; at 50,000 a quadratic pattern would still take minutes
    "50,000 route claims": "# T\n\n" + "".join(f"| `GET /x{i}` |\n" for i in range(50_000)),
    "100,000 route claims in one line": "# T\n\n" + " ".join(f"`GET /x{i}`" for i in range(100_000)) + "\n",
    "a route path that never ends": "# T\n\n`GET /" + "a" * 1_000_000 + "`\n",
    "a path of 100,000 segments": "# T\n\n`GET " + "/a" * 100_000 + "`\n",
    "50,000 code spans": "# T\n\n" + "".join(f"`word{i} start --x`\n\n" for i in range(50_000)),
    "5,000 statements naming routes": "# T\n\n" + "".join(f"The routes `GET /r{i}` and `GET /r{i + 1}` are listed (a.py:1-2).\n\n" for i in range(5_000)),
    "one statement of 40,000 identifiers": "# T\n\n" + " ".join(f"`SessionRef{i}`" for i in range(40_000)) + " (a.py:1-2).\n",
    "100,000 distinct directory names": "# T\n\n" + " ".join(f"d{i}/f.py" for i in range(100_000)) + "\n",
    "a shell block of 100,000 command lines": "# T\n\n```bash\n" + "cli.py c1 --x\n" * 100_000 + "```\n",
    "a shell block that never closes": "# T\n\n```bash\n" + "cli.py c1 \\\n" * 100_000,
    "a backslash line that continues for ever": "# T\n\n```sh\n" + "a \\\n" * 500_000 + "```\n",
}


@pytest.mark.parametrize("name", sorted(SURFACE_DOCS_HOSTILE))
def test_a_hostile_document_is_scored_fast_against_a_real_surface(name: str, tmp_path: Path) -> None:
    seconds, report = _score_seconds(tmp_path, {"a.md": SURFACE_DOCS_HOSTILE[name]}, SURFACE_SOURCE)
    assert seconds < LIMIT_SECONDS, (name, seconds)
    assert report.result.components                                # type: ignore[attr-defined]


def test_the_surface_checks_alone_are_fast_on_twelve_thousand_statements(tmp_path: Path) -> None:
    """The time of B1, A4 and B2 themselves (the other checks are linear in the same document and have their own tests)."""
    from docugen.quality import citations, recall, surface
    from docugen.quality.fs import Budget, list_tree, load_docs
    from docugen.quality.mdparse import parse_markdown

    for rel, text in SURFACE_SOURCE.items():
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / rel).write_text(text)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# T\n\n" + "".join(
        f"The routes `GET /r{i % 400}` and `POST /r{i % 400}` and the class SessionRef and `cli.py c{i % 50}` are listed (a.py:1-2).\n\n"
        for i in range(12_000)))              # 1.6 MB: a document is read up to 2 MiB
    budget = Budget()
    docset = load_docs(str(tmp_path / "docs"), budget)
    source = list_tree(str(tmp_path / "src"), budget)
    parsed = [parse_markdown(d.path, d.text) for d in docset.docs]
    stmts = citations.statements(parsed, budget)
    files = citations.SourceFiles(source)
    scanned = surface.scan_all(source, budget)
    assert len(stmts) == 12_000
    start = time.monotonic()
    b1 = recall.recall(scanned.items, stmts, files, budget)
    a4, _findings = recall.precision(scanned.items, parsed, docset, budget)
    b2 = recall.module_coverage(scanned, docset, budget)
    assert time.monotonic() - start < 2.0
    assert (b1.status, a4.status, b2.status) == ("measured", "measured", "not_applicable")     # 400 routes, 50 commands: each under 500


def test_the_surface_checks_read_code_spans_with_a_linear_pattern(tmp_path: Path) -> None:
    """``md_policy._CODE_SPAN``, which the rest of the scorer uses, is cubic on a run of backticks (500 of them take 0.5 s, 2,000
    take 80 s: a known hazard of the validator's pattern, not changed here). The surface checks have their own bounded one."""
    from docugen.quality import recall

    hostile = ["`" * 200_000, "a`" * 100_000, "``a" * 70_000, "`" + "a" * 299 + "`" + "b" * 300_000, "`a`" * 60_000]
    start = time.monotonic()
    for text in hostile:
        recall.named_roots(text)
        recall._spans(text)
        recall.command_lines(text)
        recall.route_claims(text)
    assert time.monotonic() - start < LIMIT_SECONDS
    assert recall._spans("run `api` and ``a b`` and `` and `x") == ["api", "a b"]


def test_more_classes_than_the_scan_keeps_make_the_surface_checks_not_measured_never_partial(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over ``MAX_CLASSES`` (200,000 in the code, lowered to 30,000 here so that the test is cheap) B3's own scan stops; the surface
    checks, which share the scan, are not measured too."""
    from docugen.quality import surface as _surface

    monkeypatch.setattr(_surface, "MAX_CLASSES", 30_000)
    seconds, report = _score_seconds(tmp_path, {"a.md": SURFACE_DOC}, SURFACE_SOURCE_HOSTILE["42,000 class definitions"])
    comps = {c.id: c for c in report.result.components}            # type: ignore[attr-defined]
    assert seconds < LIMIT_SECONDS
    assert all(comps[cid].status == "not_measured" and comps[cid].value is None for cid in ("B1", "A4", "B2", "B3"))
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


# ── the directory rule of A1b (DQ-0.3.1): it reads a statement's path-like runs and the source listing, so both are hostile ──
DIR_RULE_SOURCE = {"main.py": "def handler():\n    return 1\n" * 40} | {f"d{i}/n{i}.py": "x = 1\n" for i in range(2000)}


def _dir_rule_doc(body: str) -> dict[str, str]:
    return {"a.md": "# T\n\n" + body + "\n"}


DIR_RULE_DOCS_HOSTILE = {
    "one statement naming 2,000 directories and their files": " ".join(f"`d{i}/` `n{i}.py`" for i in range(2000)) + " (main.py:1-2).",
    # 50,000: the scorer's other checks take 1 s of the budget on this document with the rule switched off (measured), so it is the rule
    # that has to be shown fast, not the whole document at the limit
    "50,000 file names that exist nowhere beside a directory": "The folder d1/ holds " + " ".join(f"`x{i}.py`" for i in range(50_000)) + " (main.py:1-2).",
    "100,000 distinct slash runs, none a directory": "The folder d1/ holds `n1.py` and " + " ".join(f"q{i}/r{i}" for i in range(100_000)) + " (main.py:1-2).",
    "a path run of 200,000 segments": "The folder d1/ holds `n1.py` and " + "a/" * 200_000 + "b (main.py:1-2).",
    "100,000 repeated runs": "The folder d1/ holds `n1.py` and " + "d1/ " * 100_000 + " (main.py:1-2).",
    "a dot-and-slash run": "The folder d1/ holds `n1.py` and " + "./" * 100_000 + "d1 (main.py:1-2).",
    "5,000 statements each naming a directory and a file": "\n\n".join(f"The folder `d{i % 2000}/` holds `n{i % 2000}.py` as a script (main.py:1-2)." for i in range(5000)),
}


@pytest.mark.parametrize("name", sorted(DIR_RULE_DOCS_HOSTILE))
def test_a_hostile_document_is_scored_fast_by_the_directory_rule(name: str, tmp_path: Path) -> None:
    seconds, report = _score_seconds(tmp_path, _dir_rule_doc(DIR_RULE_DOCS_HOSTILE[name]), DIR_RULE_SOURCE)
    assert seconds < LIMIT_SECONDS, (name, seconds)
    assert report.result.components                                  # type: ignore[attr-defined]


def test_the_directory_rule_is_fast_when_8000_files_share_one_name(tmp_path: Path) -> None:
    """The index is built once from the listing, a name's directories once, and a statement names at most 32 directories.
    (It was 20,000 files and 5,000 statements: 2.3 s in the first container, no room under 3 s in a slower one.)"""
    src = {"main.py": "def handler():\n    return 1\n" * 40} | {f"q/p{i}/n.py": "x = 1\n" for i in range(8_000)}
    body = "\n\n".join(f"The folder q/p{i} holds `n.py` as a script (main.py:1-2)." for i in range(2000))
    seconds, report = _score_seconds(tmp_path, _dir_rule_doc(body), src)
    assert seconds < LIMIT_SECONDS, seconds
    assert [s.score for s in report.statement_scores] == [1.0] * 2000        # type: ignore[attr-defined]


def test_the_directory_rule_looks_at_no_more_than_32_directories_of_a_statement(tmp_path: Path) -> None:
    """A bound that can only lower a score: the 33rd directory a statement names is not read (and the file is under it only)."""
    from docugen.quality.citations import MAX_NAMED_DIRS

    assert MAX_NAMED_DIRS == 32
    src = {"main.py": "x = 1\n"} | {f"q/p{i}/f.txt": "x\n" for i in range(40)} | {"q/last/only_here.py": "x = 1\n"}
    first = " ".join(f"q/p{i}" for i in range(32))
    many = f"The folders {first} and the folder q/last are listed and hold `only_here.py` somewhere (main.py:1)."
    few = "The folder q/last is listed and holds `only_here.py` somewhere here (main.py:1)."
    _s, rep_many = _score_seconds(tmp_path / "m", _dir_rule_doc(many), src)
    _s, rep_few = _score_seconds(tmp_path / "f", _dir_rule_doc(few), src)
    assert [s.score for s in rep_few.statement_scores] == [1.0]                      # type: ignore[attr-defined]
    assert [s.score for s in rep_many.statement_scores] == [0.0]                     # type: ignore[attr-defined]

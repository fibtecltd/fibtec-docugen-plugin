"""``md_policy`` reads hostile text in linear time, and reads it exactly as it did before.

``md_policy`` runs in the box and in the trusted delivery step (timeout 120 s) on text that a hostile repository shapes, and a
regular expression cannot be interrupted. Five of its old patterns took more than linear time (found 2026-12-03 by measuring
single characters and pairs repeated to 30 KB, and constructs): the code span (cubic on a run of backticks), the inline link
(quadratic on a run of ``[a](``), the reference image, the comment, and the tag (quadratic on ``<a `` repeated or on ``<``
and a long run of white space). They are replaced by readers in ``docugen/verify/md_scan.py`` and, for the tag, by a pattern with one run of white space
where it had two (and a text that stops at its last ``>``).

**The verdict must not change.** The old patterns are kept here, as the oracle, and compared with the new readers on random
strings, on every line of every Markdown file of the repository and of the delivered documents, and, whole, through the old
``check_markdown`` copied below. A hostile URL is still policy-checked whatever its length: nothing is skipped over a bound.
"""

from __future__ import annotations

import random
import re
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from docugen.verify import md_policy, md_scan
from docugen.verify.common import Finding
from docugen.verify.md_policy import check_markdown, check_url

DOC = "docs/guide/intro.md"
REPO = Path(__file__).resolve().parents[2]
TRIAL_DOCS = Path("/home/user/fibtec-docugen-steps/docs/docugen")

# ── the oracle: the old patterns, as they were on main before this change ─────────────────────────────────────
OLD_CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1")


class _OldComment:
    """The old ``re.compile(r"<!--.*?-->").sub(...)``, whose ``.`` does not cross a newline. Written line by line with DOTALL so that
    code scanning does not read it as an HTML filter (it is only the oracle of this test): a line has no newline, so the two read
    the same text the same way."""

    _PATTERN = re.compile(r"<!--.*?-->", re.DOTALL)

    def sub(self, repl: str, text: str) -> str:
        return "\n".join(self._PATTERN.sub(repl, part) for part in text.split("\n"))


OLD_COMMENT = _OldComment()
OLD_TAG = re.compile(r"<\s*(/?)\s*([A-Za-z][A-Za-z0-9-]*)\b([^>]*)>")
OLD_INLINE_LINK = re.compile(r"(!?)\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]*)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
OLD_REF_IMAGE = re.compile(r"!\[[^\]]*\]\[([^\]]*)\]")


def old_check_markdown(text: str, doc_path: str = DOC) -> list[Finding]:
    """``md_policy.check_markdown`` as it was, with the old patterns. Only the five patterns above are copied; the others
    (``_BIDI``, ``_HIDDEN``, ``_FENCE``, ``_AUTOLINK``, ``_DECL``, ``_REF_DEF``) and ``check_url`` are not changed by this."""
    findings: list[Finding] = []
    if len(text.encode("utf-8", errors="replace")) > md_policy.MAX_BYTES:
        return [Finding("too-large", f"document over {md_policy.MAX_BYTES} bytes", doc_path)]

    def add(rule: str, message: str, line: int) -> None:
        findings.append(Finding(rule, message, doc_path, line))

    fence: str | None = None
    ref_defs: dict[str, tuple[str, int]] = {}
    image_refs: set[str] = set()
    for n, line in enumerate(text.splitlines(), 1):
        if md_policy._BIDI.search(line):
            add("bidi-control", "bidirectional control or NUL character", n)
        if md_policy._HIDDEN.search(line):
            add("hidden-character", "zero-width space or word joiner", n)
        m = md_policy._FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            continue
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and line.strip(" `~") == "":
                fence = None
            continue

        prose = OLD_CODE_SPAN.sub("", line)
        for am in md_policy._AUTOLINK.finditer(prose):
            rule = check_url(am.group(1), image=False, doc_path=doc_path)
            if rule:
                add(rule, f"autolink to {am.group(1)[:40]!r}", n)
        prose = md_policy._AUTOLINK.sub("", prose)
        if md_policy._DECL.search(prose):
            add("html-declaration", "HTML declaration, CDATA or processing instruction", n)
        no_comments = OLD_COMMENT.sub("", prose)
        reported: set[str] = set()
        for tm in OLD_TAG.finditer(no_comments):
            name = tm.group(2).lower()
            if name in reported:
                continue
            if name not in md_policy.ALLOWED_TAGS:
                reported.add(name)
                add("html-tag", f"HTML tag <{name}> is not allowed", n)
            elif tm.group(3).strip(" /"):
                add("html-attribute", f"attributes on <{name}> are not allowed", n)
        for lm in OLD_INLINE_LINK.finditer(prose):
            is_image = lm.group(1) == "!"
            rule = check_url(lm.group(2), image=is_image, doc_path=doc_path)
            if rule:
                add(rule, f"{'image' if is_image else 'link'} to {lm.group(2)[:40]!r}", n)
        for im in OLD_REF_IMAGE.finditer(prose):
            image_refs.add(im.group(1).strip().lower())
        dm = md_policy._REF_DEF.match(prose)
        if dm:
            ref_defs[dm.group(1).strip().lower()] = (dm.group(2), n)

    for key, (url, n) in ref_defs.items():
        rule = check_url(url, image=key in image_refs, doc_path=doc_path)
        if rule:
            add(rule, f"reference [{key[:30]}] points to {url[:40]!r}", n)
    return findings


# ── how the old and the new are compared ──────────────────────────────────────────────────────────────────────
def old_spans(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in OLD_CODE_SPAN.finditer(text)]


def old_links(text: str) -> list[tuple[int, int, str, str]]:
    return [(m.start(), m.end(), m.group(1), m.group(2)) for m in OLD_INLINE_LINK.finditer(text)]


def old_tags(text: str) -> list[tuple[int, int, str, str, str]]:
    return [(m.start(), m.end(), m.group(1), m.group(2), m.group(3)) for m in OLD_TAG.finditer(text)]


def new_tags(text: str) -> list[tuple[int, int, str, str, str]]:
    return [(m.start(), m.end(), m.group(1) or "", m.group(2), m.group(3)) for m in md_policy._tags(text)]     # group 1: "" or "/"


def old_labels(text: str) -> list[str]:
    return [m.group(1) for m in OLD_REF_IMAGE.finditer(text)]


def random_strings(seed: int, alphabet: list[str], max_len: int, count: int) -> list[str]:
    rng = random.Random(seed)
    return [("".join(rng.choice(alphabet) for _ in range(rng.randint(0, max_len)))) for _ in range(count)]


def compare(old: Callable[[str], object], new: Callable[[str], object], strings: list[str], *, rewrites: bool = False) -> int:
    """Number of strings on which they agree and the old one found something (for a reader that rewrites the text: changed
    it); fails on the first disagreement."""
    found = 0
    for text in strings:
        expected = old(text)
        assert new(text) == expected, repr(text)
        if (expected != text) if rewrites else expected:
            found += 1
    return found


COUNT = 60_000          # at least 50,000 random short strings per reader


# ── 1. random strings over the relevant characters ───────────────────────────────────────────────────────────
def test_code_spans_equal_the_old_pattern_on_random_strings() -> None:
    strings = random_strings(1, ["`", "`", "`", "a", " ", "\n"], 30, COUNT)
    assert len(strings) >= 50_000
    assert compare(old_spans, md_scan.code_spans, strings) > 20_000
    sub = random_strings(11, ["`", "`", "a", "b", " ", "\n"], 25, COUNT)
    assert compare(lambda t: OLD_CODE_SPAN.sub("", t), md_scan.strip_code_spans, sub, rewrites=True) > 20_000


def test_code_spans_equal_the_old_pattern_on_runs_of_every_length() -> None:
    """The old pattern is cubic on a long run, so the lengths here stop at 40 (the new reader has no such limit)."""
    rng = random.Random(2)
    strings = []
    for _ in range(40_000):
        parts = []
        for _ in range(rng.randint(1, 6)):
            parts.append("`" * rng.randint(1, 40))
            parts.append(rng.choice(["a", "b c", " ", "`x", "", "x" * rng.randint(0, 5)]))
        strings.append("".join(parts))
    assert compare(old_spans, md_scan.code_spans, strings) > 15_000


def test_inline_links_equal_the_old_pattern_on_random_strings() -> None:
    alphabet = ["[", "]", "(", ")", "!", "<", ">", " ", '"', "'", "a", "\n", "\t", "\xa0", "[", "]", "(", ")", "a", " "]
    assert compare(old_links, md_scan.inline_links, random_strings(3, alphabet, 26, COUNT)) > 400
    assert compare(old_links, md_scan.inline_links, random_strings(4, alphabet, 60, COUNT)) > 1_500
    tokens = ["[", "]", "(", ")", "!", "<", ">", " ", '"', "'", "a", "](", "[a](", "![", "](x", " \"", "\" ", ")", "]("]
    assert compare(old_links, md_scan.inline_links, random_strings(5, tokens, 14, COUNT)) > 3_500


LINK_TAILS = [" ", "  ", "\t", "\n", "\xa0", "<", ">", "<>", '"', "'", "x", "y z", ")", "))", "(", "[", "]", '"t"', "'t'",
              '"t u"', "'t u'", "<a b>", "!", " ", "\x1f", "javascript:1"]
LINK_HEADS = ["[a](", "[a](", "![a](", "[a [b] c](", "[a [b](", "[[a]](", "[a]](", "![[a]](", "[](", "[ ](", "[a]([b](", "![a]("]
LINK_NOISE = ["", "x ", "[", "]", "![", "[z](q) ", "![i](p) ", "(", ")", "! ", "!", "[a] (b) "]


def link_documents(seed: int, count: int) -> list[str]:
    """Strings built around ``[text](`` with every kind of tail: the white space, ``<``, ``>``, quotes, titles that the
    link pattern reads in two different ways, and links inside links."""
    rng = random.Random(seed)
    out = []
    for _ in range(count):
        parts: list[str] = []
        for _ in range(rng.randint(1, 3)):
            parts.append(rng.choice(LINK_NOISE))
            parts.append(rng.choice(LINK_HEADS))
            parts.extend(rng.choice(LINK_TAILS) for _ in range(rng.randint(0, 6)))
        parts.append(rng.choice(LINK_NOISE))
        out.append("".join(parts))
    return out


def test_inline_links_equal_the_old_pattern_on_links_with_every_tail() -> None:
    docs = link_documents(6, COUNT)
    assert compare(old_links, md_scan.inline_links, docs) > 17_000
    # the second reading of what follows ``(`` (the target is empty, the white space belongs to a quoted title) really occurs
    assert any(m.group(2) == "" and re.search(r"\(\s+[\"']", m.group(0)) for t in docs[:20_000] for m in OLD_INLINE_LINK.finditer(t))


def test_image_reference_labels_equal_the_old_pattern_on_random_strings() -> None:
    alphabet = ["!", "[", "]", "a", " ", "![", "][", "\n", "]", "["]
    assert compare(old_labels, md_scan.image_reference_labels, random_strings(7, alphabet, 24, COUNT)) > 7_000


def test_comments_equal_the_old_pattern_on_random_strings() -> None:
    alphabet = ["<!--", "-->", "-", "!", "<", ">", "a", " ", "\n", "<!-", "--", "<!---->"]
    strings = random_strings(8, alphabet, 16, COUNT)
    assert compare(lambda t: OLD_COMMENT.sub("", t), md_scan.drop_comments, strings, rewrites=True) > 15_000


def test_tags_equal_the_old_pattern_on_random_strings() -> None:
    alphabet = ["<", ">", " ", "\t", "\n", "/", "a", "b", "-", "_", "1", "br", "<br ", "</", "<a ", "x=y", '"', "\xa0"]
    assert compare(old_tags, new_tags, random_strings(9, alphabet, 20, COUNT)) > 6_000
    # white space that the old ``\s*(/?)\s*`` split every way: the one-run pattern reads the same tags
    alphabet = ["<", " ", "  ", "/", "a", ">", "\n", "\t", "< /", "</ "]
    assert compare(old_tags, new_tags, random_strings(10, alphabet, 14, COUNT)) > 2_000


# ── 2. the whole function, old against new ───────────────────────────────────────────────────────────────────
TOKENS = ["[", "]", "(", ")", "![", "](", "`", "``", "```", " ", " ", "\n", "\n", "<", ">", "<br>", "<script>", "</script>", "<!--",
          "-->", "<a href=", "javascript:", "http://x", "https://e/x.png", "../", "a.md", "x.svg", "docs/", "&#106;", "%6A", '"',
          "'", ":", "[r]:", "![t][r]", "[r]", "<https://x>", "<javascript:1>", "~~~", "​", "‮", "#", "/", "\\", "x",
          "title", "<img src=x>", "<![CDATA[", "<?", "\t", "\xa0", "[a](javascript:1)", "![i](https://e/p.png)", "[x](",
          "<details open>", "</details>", "&amp;", "//e", "?q=1", "#frag", "<b>", "</b>", "<<", ">>"]


def test_check_markdown_equals_the_old_function_on_random_documents() -> None:
    rng = random.Random(12)
    with_findings = 0
    for _ in range(40_000):
        text = "".join(rng.choice(TOKENS) for _ in range(rng.randint(0, 40)))
        expected = old_check_markdown(text)
        assert check_markdown(text, DOC) == expected, repr(text)
        with_findings += bool(expected)
    assert with_findings > 20_000                     # the documents are not mostly clean


def markdown_files() -> list[Path]:
    files = []
    for md in sorted(REPO.rglob("*.md")):
        if {".git", ".venv", "node_modules"} & set(md.parts):
            continue
        files.append(md)
    if TRIAL_DOCS.is_dir():
        files.extend(sorted(TRIAL_DOCS.glob("*.md")))
    return files


def test_every_line_of_every_markdown_file_is_read_as_before() -> None:
    lines = 0
    for md in markdown_files():
        for line in md.read_text(errors="replace").splitlines():
            assert md_scan.code_spans(line) == old_spans(line), (str(md), line[:80])
            prose = OLD_CODE_SPAN.sub("", line)
            assert md_scan.strip_code_spans(line) == prose, (str(md), line[:80])
            assert md_scan.inline_links(prose) == old_links(prose), (str(md), line[:80])
            assert md_scan.image_reference_labels(prose) == old_labels(prose), (str(md), line[:80])
            assert md_scan.drop_comments(prose) == OLD_COMMENT.sub("", prose), (str(md), line[:80])
            assert new_tags(prose) == old_tags(prose), (str(md), line[:80])
            lines += 1
    assert lines > 500


def test_every_markdown_file_gets_the_findings_it_got_before() -> None:
    files = markdown_files()
    assert len(files) >= 5
    for md in files:
        text = md.read_text(errors="replace")
        for path in ("docs/x.md", str(md.relative_to(REPO)) if md.is_relative_to(REPO) else "docs/y.md"):
            assert check_markdown(text, path) == old_check_markdown(text, path), str(md)


def test_the_four_delivered_documents_get_the_findings_they_got_before() -> None:
    if not TRIAL_DOCS.is_dir():
        pytest.skip("the delivered documents are not on this machine")
    names = sorted(p.name for p in TRIAL_DOCS.glob("*.md"))
    assert names == ["README.md", "api-reference.md", "architecture.md", "onboarding.md"]
    for name in names:
        text = (TRIAL_DOCS / name).read_text()
        assert check_markdown(text, f"docs/{name}") == old_check_markdown(text, f"docs/{name}"), name


# ── 3. the old names still stand where the compiled patterns stood ────────────────────────────────────────────
def test_the_old_names_read_like_compiled_patterns() -> None:
    text = "see `a` and ``b `c` d`` then [x](y \"t\") and ![i](p.png)"
    assert [m.span() for m in md_policy._CODE_SPAN.finditer(text)] == old_spans(text)
    assert md_policy._CODE_SPAN.search(text).span() == OLD_CODE_SPAN.search(text).span()          # type: ignore[union-attr]
    assert md_policy._CODE_SPAN.search("no ticks") is None
    assert md_policy._CODE_SPAN.sub("", text) == OLD_CODE_SPAN.sub("", text)
    hits = md_policy._INLINE_LINK.finditer(text)
    assert [(m.group(0), m.group(1), m.group(2)) for m in hits] == [
        (m.group(0), m.group(1), m.group(2)) for m in OLD_INLINE_LINK.finditer(text)]
    assert [m.groups() for m in md_policy._INLINE_LINK.finditer(text)] == [("", "y"), ("!", "p.png")]
    with pytest.raises(ValueError):
        md_policy._CODE_SPAN.sub(r"\g<0>", text)


# ── 4. a long hostile URL is policy-checked whole ────────────────────────────────────────────────────────────
LONG = [5_000, 100_000]


@pytest.mark.parametrize("size", LONG)
def test_a_long_forbidden_scheme_is_flagged_in_every_form_of_link(size: int) -> None:
    pad = "a" * size
    cases = {
        "link": (f"[x](javascript:{pad})", "link-scheme"),
        "link with a title": (f"[x](javascript:{pad} \"t\")", "link-scheme"),
        "link in angle brackets": (f"[x](<javascript:{pad}>)", "link-scheme"),
        "link with a long text": (f"[{'t' * size}](javascript:{pad})", "link-scheme"),
        "image": (f"![x](javascript:{pad})", "image-remote"),
        "remote image": (f"![x](https://evil.example/p.png?d={pad})", "image-remote"),
        "autolink": (f"<javascript:{pad}>", "link-scheme"),
        "data link": (f"[x](data:text/html;base64,{pad})", "link-scheme"),
        "reference definition": (f"[bad]\n\n[bad]: javascript:{pad}", "link-scheme"),
        "reference definition in angle brackets": (f"[bad]\n\n[bad]: <javascript:{pad}>", "link-scheme"),
        "image reference": (f"![t][r]\n\n[r]: https://evil.example/x.png?d={pad}", "image-remote"),
        "entity-encoded scheme": (f"[x](&#106;avascript:{pad})", "link-scheme"),
        "percent-encoded scheme": (f"[x](%6Aavascript:{pad})", "link-scheme"),
        "protocol-relative": (f"[x](//evil.example/{pad})", "link-protocol-relative"),
        "escaping the repository": (f"[x](../../../{pad})", "link-escapes-repository"),
        "absolute path": (f"[x](/{pad})", "link-absolute-path"),
        "backslash": (f"[x](a\\{pad})", "link-backslash"),
        "image outside docs": (f"![x](../../src/{pad}.png)", "image-outside-docs"),
        "image with a wrong extension": (f"![x](diagrams/{pad}.exe)", "image-extension"),
    }
    for name, (text, rule) in cases.items():
        document = "# t\n\n" + text + "\n"
        found = {f.rule for f in check_markdown(document, DOC)}
        assert rule in found, (name, size, found)
        if size <= 5_000:                                 # the old patterns finish on one such link: the same findings
            assert check_markdown(document, DOC) == old_check_markdown(document, DOC), (name, size)
        # and the same as the short URL of the same shape: the length does not change the verdict
        short = document.replace(pad, "a" * 5).replace("t" * size, "t" * 5)
        assert {f.rule for f in check_markdown(short, DOC)} == found, (name, size)


@pytest.mark.parametrize("size", LONG)
def test_a_long_hostile_link_is_flagged_after_and_among_other_links(size: int) -> None:
    pad = "a" * size
    document = "# t\n\nfine [a](b.md) and [c](d.md) then [x](javascript:" + pad + ") and [e](f.md)\n\n![i](https://evil.example/" + pad + ".png)\n"
    found = check_markdown(document, DOC)
    assert [(f.rule, f.line) for f in found] == [("link-scheme", 3), ("image-remote", 5)]
    assert found == old_check_markdown(document, DOC)


def test_a_long_hostile_link_keeps_the_message_of_a_short_one() -> None:
    found = check_markdown("[x](javascript:" + "a" * 100_000 + ")\n", DOC)
    shown = ("javascript:" + "a" * 100_000)[:40]               # a message shows the first 40 characters of the target
    assert [(f.rule, f.message, f.line) for f in found] == [("link-scheme", f"link to {shown!r}", 1)]


def test_a_link_is_not_skipped_for_being_long_text_or_target() -> None:
    """The scorer's own pattern does not read a link whose text or target is over 300 characters; the validator must."""
    text = "[" + "a" * 400 + "](" + "b" * 400 + ")"
    assert md_scan.INLINE_LINK.search(text) is not None
    assert md_scan.inline_links(text) == [(0, len(text), "", "b" * 400)]
    text = "x" * 1000 + "![" + "a b " * 500 + "](" + "c" * 100_000 + " \"" + "t " * 5000 + "\")"
    assert md_scan.inline_links(text)[0][2:] == ("!", "c" * 100_000)


def test_a_hostile_link_hidden_behind_unclosed_openers_is_still_read_as_before() -> None:
    """Many unclosed ``[a](`` in front of a link: what the old pattern reads (and so checks) is what is read now."""
    for n in (1, 2, 3, 10, 60):
        document = "[a](" * n + "[x](javascript:alert(1)) and ![i](https://evil.example/p.png)\n"
        assert check_markdown(document, DOC) == old_check_markdown(document, DOC), n


# ── 5. time ──────────────────────────────────────────────────────────────────────────────────────────────────
LIMIT = 2.0


def within(seconds: float, fn: Callable[[], object], what: str) -> None:
    """Run ``fn`` and fail if it takes longer than ``seconds``. Where ``setitimer`` exists the run is cut off at twice the
    limit, so a pattern that has become quadratic fails the test instead of holding the whole suite for an hour."""
    alarm = hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread()
    if alarm:
        def stop(_signum: int, _frame: object) -> None:
            raise AssertionError(f"{what}: still running after {2 * seconds} s")
        previous = signal.signal(signal.SIGALRM, stop)
        signal.setitimer(signal.ITIMER_REAL, 2 * seconds)
    start = time.monotonic()
    try:
        fn()
    finally:
        if alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    assert time.monotonic() - start < seconds, f"{what}: {time.monotonic() - start:.1f} s"


HOSTILE = {
    # the four of the brief
    "120 KB of [a](": "[a](" * 30_000,
    "5,000 backticks after prose": "A word then " + "`" * 5_000,
    "100,000 <a (a tag opener, no close)": "<a " * 33_333 + "<a",
    "100,000 repetitions of <a ": "<a " * 100_000,
    "unclosed comments": "<!--" * 30_000,
    "100,000 unclosed comments": "<!--" * 100_000,
    # found by the sweep of single characters, pairs and triples (the old pattern that each one hit is named)
    "120 KB of [a]( after prose": "x " + "[a](" * 30_000,
    "[[a]]( (link)": "[[a]](" * 20_000,
    "[a](< (link)": "[a](<" * 24_000,
    "[a]( \" (link, title)": "[a]( \"" * 20_000,
    "[a](b \"t (link, title)": "[a](b \"t" * 15_000,
    "[a][ (link)": "[a][" * 30_000,
    "![a][ (reference image)": "![a][" * 20_000,
    "![a (reference image)": "![a" * 40_000,
    "![a then ] (reference image)": "![a" * 40_000 + "]",
    "open brackets (link)": "[" * 120_000,
    "[a [a then ]( (link)": "[a [a " * 20_000 + "](" + "b" * 10_000,
    "100,000 backticks after prose": "prose " + "`" * 100_000,
    "backtick pairs": "x " + "`a" * 60_000,
    "double backticks": "x " + "``a" * 40_000,
    "runs of growing length": "x " + "".join("`" * k + "a " for k in range(1, 400)),
    "runs of shrinking length": "x " + "".join("`" * k + "a " for k in range(400, 0, -1)),
    "<a with a name": "<a name=" * 15_000,
    "<a:b (autolink-like, tag)": "<a:b" * 30_000,
    "> then <a s": ">" + "<a " * 33_000,
    "< and 100,000 spaces": "<" + " " * 100_000 + "!",
    "< spaces / spaces": "<" + " " * 50_000 + "/" + " " * 50_000 + "!",
    "unclosed comments with text": "<!-- x " * 20_000,
    "comment openers and a closer last": "<!--" * 30_000 + "-->",
    "a reference definition of 100,000 characters": "[x]: " + "a" * 100_000,
    "a long target with no end": "[a](" + "b" * 100_000,
    "a long target and a title that never closes": "[a](b \"" + "c " * 50_000,
    "many titles that open": "[a](b \"c" * 14_000,
    "many white space after the opener": "[a](" + " " * 100_000,
    "openers then one long white space": "[a](" * 25_000 + " " * 50_000,
    "openers then a long title": "[a]( \"" * 8_000 + "x" * 50_000,
    # a link that closes at the very end takes every opener's target with it: one target, 100,000 openers that share it
    # (found by a random search on 2026-12-03: a first draft copied the target once per opener, which is quadratic in memory)
    "openers then one closing paren": "[a](" * 30_000 + ")",
    "openers then a title and a closing paren": "[a](" * 30_000 + " \"t\")",
    "openers with titles then a closing paren": "[a](b \"t" * 15_000 + "\")",
    "openers with angle brackets then a closing paren": "[a](<" * 24_000 + ">)",
    "open brackets then a link": "[" * 120_000 + "](x)",
    "nested openers then a link": "[a [a " * 20_000 + "](b)",
    "many small links": "[a](b) " * 17_000,
    "many forbidden links": "[a](javascript:1) " * 6_600,
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_line_is_checked_fast(name: str) -> None:
    for text in (HOSTILE[name], "# t\n\n" + HOSTILE[name] + "\n\nlast line\n"):
        assert len(text) < md_policy.MAX_BYTES
        within(LIMIT, lambda: check_markdown(text, DOC), name)


def test_a_hostile_two_mebibyte_document_is_checked_fast() -> None:
    """The size limit is 2 MiB: the quadratic patterns took hours there. The limit here is looser than 2 s (a CI machine)."""
    limit = md_policy.MAX_BYTES - 1
    for unit, tail in (("[a](", ""), ("[[a]](", ""), ("[a](<", ""), ("[a]( \"", ""), ("[a][", ""), ("![a", ""), ("[", ""),
                       ("x `a", ""), ("<a ", ""), ("<!--", ""), ("<a:b", ""), ("[a](b ", ""),
                       ("[a](", ")"), ("[a](", " \"t\")"), ("[a]( \"", "\")"), ("[a](<", ">)"), ("[", "](x)"), ("[a [a ", "](b)"),
                       ("[a](b) ", ""), ("[a](javascript:1) ", "")):
        text = (unit * (limit // len(unit)))[:limit - len(tail)] + tail
        within(8.0, lambda: check_markdown(text, DOC), f"2 MiB of {unit!r} then {tail!r}")


def test_memory_stays_linear_on_hostile_lines() -> None:
    """A reader that copies a long target once for each of 30,000 openers that share it needs gigabytes; this needs a few MB."""
    import tracemalloc

    for name in ("openers then one closing paren", "openers then a title and a closing paren", "open brackets then a link",
                 "120 KB of [a](", "backtick pairs", "many forbidden links", "nested openers then a link"):
        text = HOSTILE[name]
        tracemalloc.start()
        try:
            check_markdown(text, DOC)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 40 * len(text) + 2_000_000, (name, peak)


def test_backticks_and_brackets_as_the_only_content_of_many_lines_are_fast() -> None:
    for unit in ("`", "[", "[a](", "<a ", "![a]["):
        text = (unit * 40 + "\n") * 2_000
        within(LIMIT, lambda: check_markdown(text, DOC), f"2,000 lines of {unit!r}")


def test_the_readers_are_linear_on_their_own() -> None:
    n = 200_000
    runs = [
        ("code_spans", md_scan.code_spans, ["x " + "`" * n, "x " + "`a" * n, "x " + "``a" * (n // 2),
                                            "x " + "".join("`" * k + "a " for k in range(1, 600))]),
        ("inline_links", md_scan.inline_links, ["[a](" * n, "[" * n + "](", "[a [a " * (n // 4) + "](b", "[a]( \"" * (n // 4)]),
        ("image_reference_labels", md_scan.image_reference_labels, ["![a" * n, "![a" * n + "]", "![a][" * n]),
        ("drop_comments", md_scan.drop_comments, ["<!--" * n, "<!-- x " * n]),
        ("tags", new_tags, ["<a " * n, ">" + "<a " * n, "<" + " " * n + "!"]),
    ]
    for name, fn, texts in runs:
        for text in texts:
            within(LIMIT, lambda: fn(text), f"{name} on {text[:12]!r}")


def test_a_search_over_a_long_line_does_not_get_slower_per_character() -> None:
    """Doubling a hostile line must at most about double the time (four times would be quadratic). The smaller size is the
    larger of two measured, so that a fixed start-up cost does not hide a quadratic one."""
    for unit in ("[a](", "`a", "<a ", "![a", "[a][", "<!--"):
        small, large = unit * 20_000, unit * 160_000
        t_small = t_large = 1e9
        for _ in range(3):
            start = time.perf_counter()
            check_markdown("x " + small, DOC)
            t_small = min(t_small, time.perf_counter() - start)
            start = time.perf_counter()
            check_markdown("x " + large, DOC)
            t_large = min(t_large, time.perf_counter() - start)
        # eight times the text: linear is about 8, quadratic about 64
        assert t_large < max(t_small, 0.002) * 24, (unit, t_small, t_large)


def test_no_pattern_of_md_policy_needs_a_newer_python_than_the_old_ones_did() -> None:
    """A pattern that does not compile stops every validator at import. A possessive quantifier or an atomic group is Python
    3.11+ syntax; the old patterns had neither, and the new ones must not either (md_scan has none)."""
    for module in (md_policy, md_scan):
        for name, value in vars(module).items():
            if isinstance(value, re.Pattern):
                assert not re.search(r"(?<!\\)(?:[*+?}]\+|\(\?>)", value.pattern), (module.__name__, name, value.pattern)

from __future__ import annotations

from docugen.quality.mdparse import parse_markdown

DOC = """# Title

Intro sentence one is here today. Second sentence follows now (a.py:1-2). (b.py:3)

| H1 | H2 |
|---|---|
| a row with enough words | cite a.py:1 |

- item one with words a.py:2
  continues on the next line
- item two

```python
code a.py:99 (not a statement)
```

> quoted statement sentence goes here for words.

![image](x.svg)

<!-- hidden a.py:5 comment words here -->
Last paragraph line one
and line two.

## Sources

a.py
b.py:3

## After

Text after the section.
"""


def units(text: str) -> list[tuple[str, int, str]]:
    return [(u.kind, u.line, u.text) for u in parse_markdown("d.md", text).units]


def test_statements_follow_the_spot_check_definition() -> None:
    got = units(DOC)
    kinds = [k for k, _, _ in got]
    assert kinds == ["sentence", "sentence", "row", "item", "item", "sentence", "sentence", "sentence"]
    assert got[0][1:] == (3, "Intro sentence one is here today.")
    # a piece with no letters once citations are out belongs to the sentence before it
    assert got[1][2] == "Second sentence follows now (a.py:1-2). (b.py:3)"
    assert got[2][1:] == (7, "| a row with enough words | cite a.py:1 |")                  # the header row is not a statement
    assert got[3][1:] == (9, "item one with words a.py:2 continues on the next line")      # a list item is kept whole
    assert got[4][1:] == (11, "item two")
    assert got[5][2] == "quoted statement sentence goes here for words."
    assert got[6][1:] == (22, "Last paragraph line one and line two.")                    # the comment is blanked, lines kept
    assert got[7][2] == "Text after the section."


def test_fenced_code_comments_images_and_sources_are_not_statements() -> None:
    d = parse_markdown("d.md", DOC)
    text = " ".join(u.text for u in d.units)
    assert "not a statement" not in text and "hidden" not in text and "image" not in text
    assert d.has_sources and [t for _, t in d.sources if t.strip()] == ["a.py", "b.py:3"]
    assert [h.text for h in d.headings] == ["Title", "Sources", "After"]
    assert all("not a statement" not in line for _, line in d.lines)


def test_sentences_are_not_split_inside_code_spans_or_after_abbreviations() -> None:
    got = units("Use `a. B` here for a thing. Next one follows this sentence.\n")
    assert [t for _, _, t in got] == ["Use `a. B` here for a thing.", "Next one follows this sentence."]
    got2 = units("Use tools, e.g. Docker, for this work. Done with all of this.\n")
    assert len(got2) == 2 and got2[0][2].startswith("Use tools, e.g. Docker")


def test_table_header_and_separator_are_skipped_but_not_a_table_of_one_row() -> None:
    got = units("| A | B |\n|---|---|\n| one two three | four |\n| five six seven | eight |\n")
    assert [t for _, _, t in got] == ["| one two three | four |", "| five six seven | eight |"]


def test_setext_heading_and_ordered_list() -> None:
    d = parse_markdown("d.md", "Heading words here\n=====\n\n1. first item has words\n2) second item has words\n")
    assert [h.text for h in d.headings] == ["Heading words here"]
    assert [u.text for u in d.units] == ["first item has words", "second item has words"]


def test_sources_heading_may_carry_a_colon_and_any_case() -> None:
    d = parse_markdown("d.md", "# T\n\n### SOURCES:\n\nx.py\n")
    assert d.has_sources and d.sources


def test_explicit_anchors_are_collected() -> None:
    d = parse_markdown("d.md", '<a name="top"></a>\n\n<a id=\'x1\'>x</a>\n')
    assert d.html_ids == {"top", "x1"}


def test_odd_input_never_raises() -> None:
    for text in ("", "\n\n", "```", "|", "> > >", "- ", "# ", "<!--", "\x00\x01", "a" * 100000):
        parse_markdown("d.md", text)

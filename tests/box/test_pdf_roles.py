"""The reading order of the combined PDF follows a document's role, not only its canonical name.

Three of the delivered sets named their documents ``architecture-overview.md``,
``onboarding-guide.md`` and ``api-domain-endpoints.md``, so their combined PDFs printed the API
reference before the architecture and the onboarding guide. A document has a role (the index,
the onboarding guide, the architecture overview, the API reference) by its canonical file name,
else by a word of its name, else by the words of its first level-1 heading; the first document
of a role takes the role's place and the rest keep path order.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import time
from pathlib import Path

import pytest

from docugen.box.pdf import (
    HEADING_SCAN_BYTES,
    LEAD_ORDER,
    ROLES,
    document_headings,
    document_order,
    document_role,
    first_heading,
    make_plan,
    name_role,
    print_documents,
    single_name,
)
from tests.box.fake_printer import make_printer

NOW_TEXT = "2026-11-03T12:00:00Z"
API, ARCH, ONBOARD = "api-domain-endpoints.md", "architecture-overview.md", "onboarding-guide.md"
ALTERNATIVE = [API, ARCH, ONBOARD]
SIZE = 25 * 1024 * 1024


def every_arrangement(names: list[str], limit: int = 120) -> list[list[str]]:
    """The names in a number of orders (all when few, else seeded shuffles): order is no input."""
    arrangements = [list(p) for p in itertools.islice(itertools.permutations(names), limit)]
    if len(arrangements) == limit:
        rng = random.Random(7)
        arrangements = [rng.sample(names, len(names)) for _ in range(limit)]
    return arrangements


def same_in_every_arrangement(names: list[str], expected: list[str],
                              headings: dict[str, str] | None = None) -> None:
    for arrangement in every_arrangement(names):
        assert document_order(arrangement, headings) == expected, arrangement


# ── the roles ───────────────────────────────────────────────────────────────────────────────────
def test_the_roles_are_the_canonical_names_in_reading_order() -> None:
    assert ROLES == ("readme", "onboarding", "architecture", "api-reference")
    assert LEAD_ORDER == ("README.md", "onboarding.md", "architecture.md", "api-reference.md")
    assert [name_role(name) for name in LEAD_ORDER] == [(role, 0) for role in ROLES]


@pytest.mark.parametrize("name, role", [
    ("architecture-overview.md", "architecture"),
    ("system-architecture.md", "architecture"),
    ("Architecture.md", "architecture"),
    ("ARCHITECTURE_OVERVIEW.MD", "architecture"),
    ("architecture.notes.md", "architecture"),
    ("onboarding-guide.md", "onboarding"),
    ("developer-onboarding.md", "onboarding"),
    ("Onboarding.md", "onboarding"),
    ("api-domain-endpoints.md", "api-reference"),
    ("rest-api.md", "api-reference"),
    ("REST_API_notes.md", "api-reference"),
    ("APIs.md", "api-reference"),
    ("api.md", "api-reference"),
    ("api-reference-v2.md", "api-reference"),
    ("readme.md", "readme"),
    ("Readme.md", "readme"),
    ("README.MD", "readme"),
    ("project-readme.md", "readme"),
    ("guides/architecture-overview.md", "architecture"),
    ("a/b/c/api-endpoints.md", "api-reference"),
])
def test_a_word_of_the_name_gives_a_role(name: str, role: str) -> None:
    assert name_role(name) == (role, 1)


@pytest.mark.parametrize("name", [
    "guide.md", "setup.md", "notes.md", "rapid-start.md", "capital.md", "therapist.md", "apiary.md",
    "happiness.md",
    "architect.md", "onboard.md", "architecting.md", "read-me.md", "me.md", ".md", "md", "z.md",
    # the folders of a path are not read
    "api/users.md", "architecture/overview.md", "onboarding/steps.md", "readme/first.md",
    "api-reference/users.md",
])
def test_a_name_that_has_no_role_word_has_no_role(name: str) -> None:
    assert name_role(name) is None


@pytest.mark.parametrize("name, role", [
    ("api-architecture.md", "api-reference"),
    ("architecture-api.md", "architecture"),
    ("onboarding-for-api-users.md", "onboarding"),
    ("api-onboarding.md", "api-reference"),
    ("api-readme.md", "api-reference"),
])
def test_when_a_name_has_two_role_words_the_first_names_the_document(name: str, role: str) -> None:
    assert name_role(name) == (role, 1)


def test_a_document_whose_name_says_nothing_has_the_role_of_its_first_heading() -> None:
    assert document_role("guide.md", "Architecture overview") == ("architecture", 2)
    assert document_role("guide.md", "Onboarding guide") == ("onboarding", 2)
    assert document_role("guide.md", "API reference") == ("api-reference", 2)
    assert document_role("guide.md", "DocuGen documentation README") == ("readme", 2)
    assert document_role("guide.md", "Getting started") is None
    assert document_role("guide.md", None) is None
    assert document_role("guide.md") is None


def test_a_name_outranks_a_heading() -> None:
    assert document_role("onboarding.md", "API reference") == ("onboarding", 0)
    assert document_role("rest-api.md", "Architecture") == ("api-reference", 1)


# ── the order ───────────────────────────────────────────────────────────────────────────────────
def test_the_canonical_names_read_as_they_did() -> None:
    same_in_every_arrangement(list(LEAD_ORDER), list(LEAD_ORDER))
    same_in_every_arrangement([*LEAD_ORDER, "z.md", "guides/b.md", "Alpha.md"],
                              [*LEAD_ORDER, "Alpha.md", "guides/b.md", "z.md"])


def test_the_three_alternative_names_read_in_the_same_order() -> None:
    expected = ["README.md", ONBOARD, ARCH, API]
    same_in_every_arrangement(["README.md", *ALTERNATIVE], expected)
    assert document_order([API, ARCH, ONBOARD, "README.md"]) == expected


def test_the_three_alternative_names_with_other_documents_around_them() -> None:
    names = ["README.md", *ALTERNATIVE, "z-notes.md", "a-notes.md", "guides/setup.md",
             "Glossary.md"]
    expected = ["README.md", ONBOARD, ARCH, API, "a-notes.md", "Glossary.md", "guides/setup.md",
                "z-notes.md"]
    same_in_every_arrangement(names, expected)


def test_canonical_and_alternative_names_mixed() -> None:
    same_in_every_arrangement(["README.md", "onboarding.md", ARCH, API, "a.md"],
                              ["README.md", "onboarding.md", ARCH, API, "a.md"])
    same_in_every_arrangement(
        ["README.md", "onboarding-guide.md", "architecture.md", "api-reference.md", "a.md"],
        ["README.md", "onboarding-guide.md", "architecture.md", "api-reference.md", "a.md"])
    same_in_every_arrangement(
        ["Readme.md", "onboarding.md", "architecture.md", "rest-api.md", "a.md"],
        ["Readme.md", "onboarding.md", "architecture.md", "rest-api.md", "a.md"])


def test_a_role_that_is_missing_is_skipped_and_the_others_keep_their_places() -> None:
    same_in_every_arrangement(["architecture-overview.md", "api-domain-endpoints.md"],
                              ["architecture-overview.md", "api-domain-endpoints.md"])
    same_in_every_arrangement(["api-domain-endpoints.md", "README.md"],
                              ["README.md", "api-domain-endpoints.md"])


def test_a_role_that_is_only_in_a_title_takes_its_place() -> None:
    names = ["README.md", "overview.md", "setup.md", "endpoints.md", "extras.md"]
    headings = {"overview.md": "Architecture overview", "setup.md": "Onboarding guide",
                "endpoints.md": "API reference", "extras.md": "Extras"}
    same_in_every_arrangement(
        names, ["README.md", "setup.md", "overview.md", "endpoints.md", "extras.md"], headings)


def test_a_title_only_role_beside_names_that_say_it() -> None:
    headings = {"guide.md": "Architecture overview"}
    same_in_every_arrangement(["README.md", "guide.md", API, ONBOARD],
                              ["README.md", ONBOARD, "guide.md", API], headings)


def test_the_first_document_of_a_role_takes_its_place_and_the_second_keeps_path_order() -> None:
    # canonical name first, though the other sorts first
    same_in_every_arrangement(["architecture-a.md", "architecture.md", "README.md"],
                              ["README.md", "architecture.md", "architecture-a.md"])
    # two names with the word: the first in path order
    same_in_every_arrangement(["architecture-overview.md", "architecture-decisions.md"],
                              ["architecture-decisions.md", "architecture-overview.md"])
    same_in_every_arrangement(["api-b.md", "api-a.md", "z.md"], ["api-a.md", "api-b.md", "z.md"])


def test_two_documents_of_one_role_lead_with_the_first_and_leave_the_other_among_the_rest() -> None:
    names = ["README.md", "onboarding-guide.md", "onboarding-faq.md", "api-reference.md", "b.md"]
    # both names have the word, so the first in path order leads
    expected = ["README.md", "onboarding-faq.md", "api-reference.md", "b.md", "onboarding-guide.md"]
    assert document_order(names) == expected
    same_in_every_arrangement(names, expected)


def test_a_document_nearer_the_top_of_docs_takes_the_place_before_one_in_a_folder() -> None:
    same_in_every_arrangement(["adr/architecture-decisions.md", "architecture-overview.md"],
                              ["architecture-overview.md", "adr/architecture-decisions.md"])
    same_in_every_arrangement(["a/b/api-x.md", "z/api-y.md", "api-z.md"],
                              ["api-z.md", "a/b/api-x.md", "z/api-y.md"])


def test_a_name_with_the_word_outranks_a_heading_with_it() -> None:
    headings = {"aaa.md": "Architecture overview"}
    same_in_every_arrangement(["aaa.md", "system-architecture.md"],
                              ["system-architecture.md", "aaa.md"], headings)
    # two headings: the one nearer the top, then path order
    headings = {"x/a.md": "Architecture", "b.md": "Architecture", "a.md": "Architecture"}
    same_in_every_arrangement(["x/a.md", "b.md", "a.md"], ["a.md", "b.md", "x/a.md"], headings)


def test_a_canonical_name_outranks_a_title() -> None:
    headings = {"guide.md": "Onboarding"}
    same_in_every_arrangement(
        ["guide.md", "onboarding.md"], ["onboarding.md", "guide.md"], headings)


def test_a_document_with_no_heading_and_no_role_word_is_among_the_rest() -> None:
    same_in_every_arrangement(["README.md", "guide.md", "b.md", "architecture-overview.md"],
                              ["README.md", "architecture-overview.md", "b.md", "guide.md"])
    same_in_every_arrangement(["guide.md", "b.md", "api-x.md"], ["api-x.md", "b.md", "guide.md"],
                              {"guide.md": "Getting started", "b.md": "B"})


def test_headings_for_documents_that_are_not_there_or_have_names_are_ignored() -> None:
    assert document_order(["architecture.md", "z.md"], {"gone.md": "Onboarding"}) == [
        "architecture.md", "z.md"]
    headings = {"onboarding.md": "API reference", "a.md": ""}
    assert document_order(["onboarding.md", "a.md"], headings) == ["onboarding.md", "a.md"]


def test_a_single_document_is_unchanged() -> None:
    for name in ("README.md", "architecture.md", "guide.md", ARCH, "guides/setup.md", API, "Z.md"):
        assert document_order([name]) == [name]
        assert document_order([name], {name: "Architecture overview"}) == [name]
        plan = make_plan([name], "both")
        assert plan is not None and plan.documents == (name,)
        assert plan.singles == ((name, single_name(name, set())),)
    assert make_plan(["architecture-overview.md"], "none") is None
    assert document_order([]) == [] and document_order([], {}) == []


def test_the_old_orders_hold() -> None:
    mixed = ["zeta.md", "guides/setup.md", "api-reference.md", "Alpha.md", "README.md"]
    assert document_order(mixed) == [
        "README.md", "api-reference.md", "Alpha.md", "guides/setup.md", "zeta.md"]
    copies = ["api-reference.md", "extra/api-reference.md", "onboarding.md", "z.md"]
    assert document_order(copies) == [
        "onboarding.md", "api-reference.md", "extra/api-reference.md", "z.md"]
    assert document_order(["notes.md", "ONBOARDING.md", "onboarding.md"]) == [
        "onboarding.md", "notes.md", "ONBOARDING.md"]
    assert document_order(["z.md", "README.md", "Z.md", "onboarding.md", "ONBOARDING.md"]) == [
        "README.md", "onboarding.md", "ONBOARDING.md", "Z.md", "z.md"]
    assert document_order(["B.md", "b.md", "A.md", "a.md"]) == ["A.md", "a.md", "B.md", "b.md"]


def test_the_plan_prints_the_documents_in_role_order_and_says_what_each_pdf_is_from() -> None:
    plan = make_plan([API, "README.md", ARCH, ONBOARD], "both")
    assert plan is not None
    assert plan.documents == ("README.md", ONBOARD, ARCH, API)
    assert [document for document, _ in plan.singles] == list(plan.documents)
    assert plan.printed_from["docs/pdf/documentation.pdf"] == plan.documents
    titled = make_plan(["b.md", "a.md"], "combined", {"b.md": "Onboarding"})
    assert titled is not None and titled.documents == ("b.md", "a.md")


# ── the first heading ───────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text, expected", [
    ("# Architecture overview\n\ntext\n", "Architecture overview"),
    ("intro\n\n# Title\n", "Title"),
    ("# Title ##\n", "Title"),
    ("#\tTitle\n", "Title"),
    ("   # Title\n", "Title"),
    ("# **Bold** title\n", "**Bold** title"),
    ("# Title\r\nmore\r\n", "Title"),
    ("## Second level\n# First level\n", "First level"),
    ("```\n# in a fence\n```\n# After\n", "After"),
    ("~~~\n# in a fence\n~~~\n# After\n", "After"),
    ("````\n```\n# still in\n````\n# After\n", "After"),
    ("```\n# never closed\n", None),
    ("## Only second\n", None),
    ("#hashtag\n", None),
    ("    # indented code\n", None),
    ("#\n", None),
    ("# \n", None),
    ("# ###\n", None),
    ("Title\n=====\n", None),
    ("", None),
])
def test_the_first_level_one_heading(text: str, expected: str | None) -> None:
    assert first_heading(text) == expected


# ── reading the headings of the private copy ────────────────────────────────────────────────────
def test_the_headings_are_read_only_for_documents_whose_names_say_nothing(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    (docs / "guides").mkdir(parents=True)
    (docs / "overview.md").write_text("# Architecture overview\n\ntext\n")
    (docs / "guides" / "setup.md").write_text("# Onboarding\n")
    (docs / "plain.md").write_text("no heading here\n")
    (docs / "architecture-notes.md").write_text("# Something else\n")
    (docs / "README.md").write_text("# Index\n")
    (docs / "binary.md").write_bytes(b"\xff\xfe# Not text\n# API reference\n")
    names = ["overview.md", "guides/setup.md", "plain.md", "architecture-notes.md", "README.md",
             "binary.md", "missing.md"]
    assert document_headings(str(docs), names) == {
        "overview.md": "Architecture overview", "guides/setup.md": "Onboarding",
        "binary.md": "API reference"}


def test_a_late_heading_is_not_read_and_a_link_is_not_followed(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "late.md").write_text("x" * (HEADING_SCAN_BYTES + 10) + "\n# Architecture\n")
    (docs / "edge.md").write_text("# " + "api " * 10 + "\n" + "y" * HEADING_SCAN_BYTES)
    secret = tmp_path / "outside.md"
    secret.write_text("# Onboarding\n")
    os.symlink(secret, docs / "link.md")
    found = document_headings(str(docs), ["late.md", "edge.md", "link.md"])
    assert "late.md" not in found and "link.md" not in found
    assert found["edge.md"].startswith("api api")


# ── the printer is told the same order ──────────────────────────────────────────────────────────
def put(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def printed(tmp_path: Path, files: dict[str, str], mode: str = "both") -> dict[str, list[str]]:
    out, work = tmp_path / "out", tmp_path / "work"
    put(out, files)
    work.mkdir(mode=0o700)
    tool, record = make_printer(tmp_path)
    result = print_documents(mode, str(out), str(work / "print"), source_id="github:" + "a" * 40,
                             generated_at=NOW_TEXT, generator_version="0.0.0", tool=tool,
                             max_output_bytes=SIZE)
    assert result.error is None, result.error
    args = json.loads(record.read_text())["args"]
    flags = [(args[i], args[i + 1]) for i in range(0, len(args), 2)]
    return {flag: [value for f, value in flags if f == flag]
            for flag in ("--doc", "--single", "--combined")}


def test_the_printer_gets_the_three_alternative_names_in_reading_order(tmp_path: Path) -> None:
    told = printed(tmp_path, {
        "docs/README.md": "# Index\n",
        "docs/api-domain-endpoints.md": "# Endpoints\n",
        "docs/architecture-overview.md": "# Overview\n",
        "docs/onboarding-guide.md": "# Guide\n",
    })
    assert told["--doc"] == ["README.md", "onboarding-guide.md", "architecture-overview.md",
                             "api-domain-endpoints.md"]
    assert told["--single"] == ["README.md=README.pdf", "onboarding-guide.md=onboarding-guide.pdf",
                                "architecture-overview.md=architecture-overview.pdf",
                                "api-domain-endpoints.md=api-domain-endpoints.pdf"]


def test_the_printer_gets_a_title_only_role_in_reading_order(tmp_path: Path) -> None:
    """The headings come from the private copy of the documents the printer will read."""
    told = printed(tmp_path, {
        "docs/README.md": "# Index\n",
        "docs/endpoints.md": "Intro.\n\n# API reference\n\ntext\n",
        "docs/design.md": "```\n# not a title\n```\n\n# System architecture\n",
        "docs/steps.md": "# Onboarding for new developers\n",
        "docs/extras.md": "# Extras\n",
    }, mode="combined")
    assert told["--doc"] == ["README.md", "steps.md", "design.md", "endpoints.md", "extras.md"]
    assert told["--combined"] == ["documentation.pdf"]


def test_the_printer_gets_the_canonical_names_as_before(tmp_path: Path) -> None:
    files = {f"docs/{name}": f"# {name}\n" for name in (*LEAD_ORDER, "z.md")}
    told = printed(tmp_path, files, mode="each")
    assert told["--doc"] == [*LEAD_ORDER, "z.md"]


def test_the_manifest_side_sees_the_same_plan(tmp_path: Path) -> None:
    names = ["architecture-overview.md", "README.md", "api-domain-endpoints.md"]
    plan = make_plan(names, "both")
    assert plan is not None
    assert plan.printed_from["docs/pdf/documentation.pdf"] == (
        "README.md", "architecture-overview.md", "api-domain-endpoints.md")


# ── hostile input ───────────────────────────────────────────────────────────────────────────────
def test_many_documents_and_a_long_heading_are_ordered_fast() -> None:
    names = [f"d{n:05d}/api-{n}.md" for n in range(20_000)]
    names += [f"architecture-{n}.md" for n in range(20_000)]
    start = time.monotonic()
    ordered = document_order(names)
    assert time.monotonic() - start < 5.0
    assert ordered[:2] == ["architecture-0.md", "d00000/api-0.md"]
    assert len(ordered) == len(set(names))
    long_heading = "x" * 2_000_000 + " api"
    start = time.monotonic()
    assert document_role("guide.md", long_heading) == ("api-reference", 2)
    assert time.monotonic() - start < 5.0


def test_a_hostile_document_is_scanned_fast_and_only_to_the_limit(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    hostile = ("```\n" * 100_000, "#" * 100_000, "\t" * 100_000 + "# t\n", "# " + "api " * 100_000)
    for n, line in enumerate(hostile):
        (docs / f"h{n}.md").write_text(line * 4)
    start = time.monotonic()
    document_headings(str(docs), [f"h{n}.md" for n in range(4)])
    assert time.monotonic() - start < 5.0

"""The index may not promise that every statement is cited: ``docs/README.md`` is checked.

All four sets delivered in the first trial opened ``docs/README.md`` with "Every statement in
these documents names the file and line it came from", which nothing checks and which was not
true. The skill that caused it is fixed (tests/plugin/test_plugin.py); this is the check on the
document that is delivered. Held here: the wordings that were delivered are found, negations
and attributions are not, the rule is the index's alone, a finding carries no text of the
document, and a hostile document is read in linear time.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from docugen.verify import md_policy
from docugen.verify.__main__ import main
from docugen.verify.md_policy import (
    README_MESSAGE,
    README_RULE,
    check_markdown,
    check_readme_claims,
    is_readme,
)

README = "docs/README.md"
REPO = Path(__file__).resolve().parents[2]


def claims(text: str, path: str = README) -> list[int]:
    """The lines of the README rule's findings for ``text``, as ``check_markdown`` reports them."""
    return [f.line for f in check_markdown(text, path) if f.rule == README_RULE]


# ── what was delivered ─────────────────────────────────────────────────────────────────────────
DELIVERED = [
    # etlgen: the sentence is wrapped over two lines, as it was written
    "Documentation for the repository `fibtec-etlgen`, generated from the source in a single\n"
    "read-only pass. Every statement in these documents names the file and line it came from;\n"
    "where the source does not settle a question, the text says \"not determined from the\n"
    "source\".\n",
    # pyvar: a negation comes later in the same sentence, about something else
    "Generated documentation for the repository at `/workspace/src`. Every statement in these "
    "documents names the file and line it came from, and anything the source did not settle is "
    "marked \"not determined from the source\".\n",
    # tengrade
    "The set was written from the source files named in each document's Sources section. "
    "Every claim about the code cites a path and line. Where the source does not settle a "
    "question, the text says \"not determined from the source\".\n",
    # docugen: after a long first sentence, and a negation-like word ("cannot") after the claim
    "This set documents the repository `fibtec-docugen`, which reads a repository (GitHub or an "
    "uploaded zip) and delivers verified documentation (README.md:3). Every statement names the "
    "file and line it came from; where something cannot be determined from the source, the text "
    "says so.\n",
]


@pytest.mark.parametrize("text", DELIVERED, ids=["etlgen", "pyvar", "tengrade", "docugen"])
def test_the_wordings_that_were_delivered_are_found(text: str) -> None:
    assert len(claims("# Title\n\n" + text)) == 1


@pytest.mark.parametrize("sentence", [
    "Every statement in these documents names the file and line it came from.",
    "Each statement cites its source line.",
    "All claims carry a citation.",
    "Every claim is cited.",
    "Every sentence comes from the source.",
    "All of the statements in this index come from the source files.",
    "Each of these claims names its file and line.",
    "Every single factual statement about the code is traceable to a line.",
    "Every statement must cite the file it describes.",
    "All claims carry a file path and line.",
    "**Every statement** in these documents *names* the file and line it came from.",
    "Every [statement](architecture.md) in these documents names the file and line it came from.",
    "Every statement—in these documents—names the file and line it came from.",
    "EVERY STATEMENT NAMES THE FILE AND LINE IT CAME FROM.",
    "Every statement in these documents names the file and line it came from",
])
def test_a_claim_that_everything_is_cited_is_found(sentence: str) -> None:
    assert claims(f"# Title\n\n{sentence}\n") == [3], sentence


def test_the_finding_names_the_rule_the_path_and_the_line_of_the_sentence() -> None:
    text = ("# Title\n\nSome words.\nEvery statement in these documents\n"
            "names the file and line it came from.\n")
    [found] = [f for f in check_markdown(text, README) if f.rule == README_RULE]
    assert (found.rule, found.message, found.path, found.line) == (
        README_RULE, README_MESSAGE, README, 4)


@pytest.mark.parametrize("wrap", [
    "- {}\n",
    "1. {}\n",
    "> {}\n",
    "> - {}\n",
    "| {} | other |\n|---|---|\n",
    "# {}\n",
    "{}\n---\n",
    "Some words before it. {} Some after.\n",
    "Some words before it:\n\n{}\n",
    "    {}\n",
    "***{}***\n",
])
def test_the_claim_is_found_in_a_list_a_quote_a_table_a_heading_and_in_a_paragraph(
        wrap: str) -> None:
    sentence = "Every statement in these documents names the file and line it came from."
    assert claims(wrap.format(sentence)) != [], wrap


def test_a_sentence_wrapped_over_lines_is_one_sentence_and_one_finding() -> None:
    text = "Every statement\nin these documents\nnames the file\nand line it came from.\n"
    assert claims(text) == [1]


def test_each_line_with_a_claim_has_one_finding() -> None:
    text = ("Every claim cites a line.\n\nIntro.\n\nEach statement names its file. "
            "All claims carry a citation.\n")
    assert claims(text) == [1, 5]


# ── what must pass ─────────────────────────────────────────────────────────────────────────────
QUIET = [
    # negations
    "Not every statement carries a citation.",
    "Not every statement in these documents names the file and line it came from.",
    "No statement here is guaranteed to be cited.",
    "Nothing checks that every statement is cited.",
    "Never say that all the statements in the documents carry a citation.",
    "Do not claim that every statement names its line.",
    "It is not the case that each claim comes from the source.",
    "Every statement does not cite a line.",
    "The documents cannot promise that all claims are cited.",
    "Every claim doesn't carry a citation.",
    "Every claim cites no source.",
    # attributions
    "The project's README says that every statement in its documents names the file and line.",
    "The project's README says every statement is cited.",
    "According to the project, all claims carry a citation.",
    "The maintainers claim that each statement cites its source.",
    # other sentences with the same words
    "Every sentence should carry information.",
    "For each statement I read every cited range.",
    "Each claim it checks is scored, and its output is structured scores plus citations.",
    "Each section lists its sentences and names the file it describes.",
    "All documents were written from the files named in the Sources sections.",
    "Every document ends with a list of the files that were read.",
    "These documents say what was read and what was not; the rest is marked "
    "\"not determined from the source\".",
    "Statements that the source does not settle are marked \"not determined from the source\".",
    "Every claim is in English.",
    "The index names each document and says what to read it for.",
    "Cited at the bottom of each page: the statements are in `architecture.md`.",
    "",
]


@pytest.mark.parametrize("sentence", QUIET)
def test_a_negation_an_attribution_or_another_sentence_is_not_a_claim(sentence: str) -> None:
    assert claims(f"# Title\n\n{sentence}\n") == [], sentence


def test_a_negation_in_another_sentence_does_not_excuse_the_claim() -> None:
    assert claims("Nothing was run. Every statement names the file and line it came from.\n") == [1]
    assert claims("Every statement names its line. Not every document is complete.\n") == [1]


def test_code_is_not_prose() -> None:
    claim = "Every statement in these documents names the file and line it came from."
    assert claims(f"```\n{claim}\n```\n") == []
    assert claims(f"~~~text\n{claim}\n~~~\n") == []
    assert claims(f"A sentence that quotes `{claim}` as code.\n") == []
    assert claims(f"Before.\n```\ncode\n```\n{claim}\n") == [5]   # the fence has closed


def test_a_fence_that_never_closes_hides_what_follows_as_the_other_rules_do() -> None:
    assert claims("```\nEvery claim cites a line.\n") == []


def test_the_source_snapshot_block_the_pipeline_writes_is_not_a_claim() -> None:
    from docugen.box import snapshot
    from docugen.box.provenance import SourceInfo

    block = snapshot.block_lines(
        SourceInfo("github", commit="a" * 40), "2026-12-01T10:00:00Z", "2026-12-02T10:00:00Z",
        "1.2.3")
    assert claims("# Documentation\n\n" + "\n".join(block) + "\n\nIndex of the documents.\n") == []


def test_the_skills_of_the_plugin_and_the_readme_of_this_repository_make_no_such_claim() -> None:
    """The skills forbid the claim in plain words ("Never say or imply that all the ...")."""
    paths = [REPO / "README.md", *sorted((REPO / "plugins").rglob("*.md"))]
    assert len(paths) > 3
    for path in paths:
        assert check_readme_claims(path.read_text(errors="replace"), README) == [], str(path)


# ── only the index ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path, expected", [
    ("docs/README.md", True),
    ("docs/readme.md", True),
    ("docs/Readme.md", True),
    ("docs/README.MD", True),
    ("./docs/README.md", True),
    ("docs//README.md", True),
    ("docs/guide/README.md", False),
    ("docs/guide/../README.md", True),
    ("README.md", False),
    ("src/docs/README.md", False),
    ("docs/README.md.md", False),
    ("docs/README.txt", False),
    ("docs/READMEs.md", False),
    ("docs/architecture.md", False),
    ("docs/api-reference.md", False),
    ("docs/onboarding.md", False),
    ("Docs/README.md", False),
    ("", False),
])
def test_only_a_readme_directly_in_docs_is_the_index(path: str, expected: bool) -> None:
    assert is_readme(path) is expected


@pytest.mark.parametrize("path", [
    "docs/architecture.md", "docs/onboarding.md", "docs/api-reference.md", "docs/guide/README.md",
    "README.md", "docs/notes.md",
])
def test_the_same_sentence_in_another_document_is_not_flagged(path: str) -> None:
    text = "# Title\n\nEvery statement in these documents names the file and line it came from.\n"
    assert claims(text, path) == []
    assert claims(text, "docs/README.md") == [3]
    assert [f for f in check_markdown(text, path) if f.rule == README_RULE] == []


def test_the_default_path_is_not_the_index() -> None:
    assert [f.rule for f in check_markdown("Every claim cites a line.\n")] == []


def test_a_readme_with_another_problem_still_gets_that_finding_too() -> None:
    text = "Every claim cites a line.\n\n[x](javascript:alert(1))\n"
    assert sorted(f.rule for f in check_markdown(text, README)) == ["link-scheme", README_RULE]


# ── what a finding says ────────────────────────────────────────────────────────────────────────
CANARY = "ZZCANARYTEXTZZ"


def test_a_finding_carries_nothing_of_the_document() -> None:
    text = (f"# {CANARY} title\n\nEvery statement about {CANARY} in these documents names the file "
            f"and line it came from, as `{CANARY}.py:1`.\n")
    found = check_markdown(text, README)
    assert [f.rule for f in found] == [README_RULE]
    for finding in found:
        assert CANARY not in str(finding) and CANARY not in repr(finding)
        assert CANARY not in "".join(str(v) for v in finding.to_dict().values())
    assert found[0].message == README_MESSAGE
    assert CANARY not in README_MESSAGE and len(README_MESSAGE) < 300


def test_the_message_says_what_to_do_instead() -> None:
    assert "not be determined" in README_MESSAGE and "every statement" in README_MESSAGE


def test_check_readme_claims_does_not_ask_which_document_it_is() -> None:
    found = check_readme_claims("Every claim cites a line.\n", "docs/other.md")
    assert [f.path for f in found] == ["docs/other.md"]


# ── the command line, which the box agent and the service both run ─────────────────────────────
def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_the_command_reports_the_claim_in_the_index_and_exits_1(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    claim = "Every statement in these documents names the file and line it came from.\n"
    write(tmp_path, "docs/README.md", "# Index\n\n" + claim)
    write(tmp_path, "docs/architecture.md", "# Architecture\n\n" + claim)
    assert main(["markdown", "--root", str(tmp_path), str(tmp_path / "docs")]) == 1
    out = capsys.readouterr().out
    assert f"docs/README.md:3: [{README_RULE}]" in out and "architecture.md" not in out
    assert out.strip().endswith("1 finding(s)")


def test_the_command_is_clean_once_the_sentence_is_gone(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, "docs/README.md",
          "# Index\n\nThese documents say what was read; the rest is marked "
          "\"not determined from the source\".\n")
    assert main(["markdown", "--root", str(tmp_path), str(tmp_path / "docs")]) == 0
    assert capsys.readouterr().out.strip() == "clean"


def test_the_command_reports_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, "docs/readme.md", "Each statement cites its source line.\n")
    target = str(tmp_path / "docs" / "readme.md")
    assert main(["--json", "markdown", "--root", str(tmp_path), target]) == 1
    assert '"rule": "readme-citation-claim"' in capsys.readouterr().out


# ── time ───────────────────────────────────────────────────────────────────────────────────────
LIMIT = 4.0


def within(seconds: float, fn: Callable[[], object], what: str) -> None:
    """Run ``fn``; fail if it takes longer than ``seconds`` (cut off at twice that if it can be)."""
    alarm = (hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM")
             and threading.current_thread() is threading.main_thread())
    previous = None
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
            signal.signal(signal.SIGALRM, previous)  # type: ignore[arg-type]
    assert time.monotonic() - start < seconds, f"{what}: {time.monotonic() - start:.1f} s"


# Each unit is repeated to the size limit, after a first claim, so that the reader has work.
HOSTILE_UNITS = {
    "one sentence of 350,000 words": "every claim of the ",
    "words that look like a cue": "every claim carries a ",
    "come from and nothing else": "every claim from ",
    "a sentence for every word": "Every claim names. ",
    "very short sentences": "a. ",
    "attribution words": "the project says that ",
    "negations": "not ",
    "link targets": "[a](b.md). ",
    "open link brackets": "[a](",
    "code spans": "`a` b\n",
    "backticks": "`",
    "table cells": "| a | b |\n",
    "block markers": "> - 1. # x\n",
    "list items": "- every claim cites\n",
    "blank lines": "\n",
    "closing marks": ")*_\"'",
    "abbreviations": "e.g. ",
    "semicolons": "; ",
}


@pytest.mark.parametrize("name", sorted(HOSTILE_UNITS))
def test_a_hostile_two_mebibyte_index_is_read_fast(name: str) -> None:
    unit = HOSTILE_UNITS[name]
    limit = md_policy.MAX_BYTES - 1
    text = ("every claim cites a line. " + unit * (limit // len(unit)))[:limit]
    within(LIMIT, lambda: check_readme_claims(text, README), name)
    # the whole check, whose other rules read 2 MiB of one-character lines in about 3 s on their own
    within(3 * LIMIT, lambda: check_markdown(text, README), name)


def test_the_time_grows_with_the_size_not_with_its_square() -> None:
    """Four times the text must not take sixteen times as long: 256 KiB against 1 MiB."""
    unit = "every claim of the "

    def run(size: int) -> float:
        text = (unit * (size // len(unit)))[:size]
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            check_readme_claims(text, README)
            best = min(best, time.perf_counter() - start)
        return best

    small, large = run(256 * 1024), run(1024 * 1024)
    assert large < 12 * max(small, 0.005), (small, large)


def test_a_claim_at_the_end_of_a_very_long_document_is_still_found() -> None:
    claim = "Every statement names the file and line it came from.\n"
    text = "Plain words about the build. " * 40_000 + claim
    assert len(text) < md_policy.MAX_BYTES
    assert claims(text) == [1]
    lines = "Plain words.\n" * 50_000 + "Every statement names the file and line it came from.\n"
    assert claims(lines) == [50_001]

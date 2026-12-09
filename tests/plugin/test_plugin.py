"""The plugin's shape and the skills' text. The skills are prompts, so their contract with the box is tested."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from docugen.box import status

ROOT = Path(__file__).resolve().parents[2] / "plugins" / "docugen-box"  # the plugin; the repository root is not one
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))

# The commands the box allows (its permission settings). A skill may tell the model to run these and nothing else.
ALLOWED_COMMANDS = {"docugen-src", "docugen-verify", "mmdc", "plantuml"}
DOCUGEN_SRC_SUBCOMMANDS = {"tree", "find", "grep", "manifest"}
DOCUGEN_VERIFY_SUBCOMMANDS = {"markdown", "svg", "diagram", "secrets"}  # model-facing subset of docugen.verify

# What the box's supervisor lets out of a session: defined once, in docugen.box.status. The session skill tells the
# model the same words, and test_status_vocabulary_matches_the_contract requires the two to agree.
STATUS_WORDS = list(status.WORDS)
FAILURE_CODES = list(status.FAILURE_CODES)


def frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert m, f"{path}: no front matter"
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        out[key.strip()] = value.strip()
    return out


def test_manifest_is_valid() -> None:
    m = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert m["name"] == "docugen-box"  # the image's plugin lock requires its name to equal this
    assert re.fullmatch(r"\d+\.\d+\.\d+", m["version"])
    assert m["description"] and m["author"]["name"]


def test_the_licence_field_matches_the_licence_file() -> None:
    m = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert m["license"] == "Apache-2.0"
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").lstrip().startswith("Apache License")


def test_the_repository_and_the_plugin_carry_the_same_licence_text() -> None:
    assert (ROOT.parents[1] / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


# Directories that are development or VCS state, never plugin content: the CI job creates .venv inside the checkout.
NOT_PLUGIN_CONTENT = {".git", ".venv", "__pycache__", ".pytest_cache"}


def plugin_files() -> list[Path]:
    """Every file of the plugin as it would be fetched into the image, leaving out development state."""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in NOT_PLUGIN_CONTENT)
        out.extend(Path(dirpath) / f for f in sorted(filenames))
    return out


def test_the_plugin_carries_no_hooks_mcp_servers_agents_or_commands() -> None:
    """Plugin hooks run commands and MCP servers start processes; in the box neither is wanted, and a
    plugin that quietly grew one would be loaded with the session's credentials in its environment."""
    top = {p.name for p in ROOT.iterdir() if p.name not in NOT_PLUGIN_CONTENT}
    assert top <= {".claude-plugin", "skills", "scripts", "LICENSE"}, top
    names = {p.name for p in plugin_files()}
    assert "hooks.json" not in names and ".mcp.json" not in names
    assert {p.name for p in (ROOT / ".claude-plugin").iterdir()} == {"plugin.json"}


def test_the_development_state_check_ignores_a_venv_in_the_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CI job creates .venv in the checkout, and its packages contain files with any name."""
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "hooks.json").write_text("{}")
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "x.md").write_text("x")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert [p.name for p in plugin_files()] == ["x.md"]


def test_there_are_the_two_skills() -> None:
    assert [p.parent.name for p in SKILLS] == ["docugen-session", "docugen-verify"]


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_skill_front_matter(path: Path) -> None:
    fm = frontmatter(path)
    assert fm["name"] == path.parent.name
    assert 40 <= len(fm["description"]) <= 1024
    assert re.search(r"\bUse (at|after|before|when)\b", fm["description"]), "the description must say when to use the skill"


def command_lines(path: Path) -> list[str]:
    """Lines of the fenced blocks without a language tag: the commands the skill tells the model to run."""
    out: list[str] = []
    for block in re.findall(r"^```\n(.*?)^```", path.read_text(), re.DOTALL | re.MULTILINE):
        out.extend(line.strip() for line in block.splitlines() if line.strip())
    return out


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_skills_only_tell_the_model_to_run_allowed_commands(path: Path) -> None:
    for line in command_lines(path):
        words = line.split()
        assert words[0] in ALLOWED_COMMANDS, f"{path.parent.name}: '{line}' is not an allowed command"
        if words[0] == "docugen-src":
            assert words[1] in DOCUGEN_SRC_SUBCOMMANDS, line
        if words[0] == "docugen-verify":
            assert words[1] in DOCUGEN_VERIFY_SUBCOMMANDS, line


def test_every_docugen_src_subcommand_the_script_offers_is_documented_in_the_session_skill() -> None:
    import importlib.util  # noqa: PLC0415 - the script is the source of truth for its commands
    spec = importlib.util.spec_from_file_location("docugen_src", ROOT / "scripts" / "docugen_src.py")
    assert spec and spec.loader
    docugen_src = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(docugen_src)
    offered = {a.dest for a in docugen_src.build_parser()._subparsers._group_actions[0]._choices_actions}  # type: ignore[union-attr]
    assert offered == DOCUGEN_SRC_SUBCOMMANDS
    documented = {line.split()[1] for line in command_lines(ROOT / "skills" / "docugen-session" / "SKILL.md")
                  if line.startswith("docugen-src")}
    assert documented == DOCUGEN_SRC_SUBCOMMANDS


def test_status_vocabulary_matches_the_contract() -> None:
    text = (ROOT / "skills" / "docugen-session" / "SKILL.md").read_text()
    words = re.search(r"^Words: (.+?)\.$", text, re.MULTILINE | re.DOTALL)
    codes = re.search(r"^Reason codes for `FAILED`: (.+?)\.$", text, re.MULTILINE | re.DOTALL)
    assert words and codes
    assert re.findall(r"`([A-Z_]+)`", words.group(1)) == STATUS_WORDS
    assert re.findall(r"`([A-Z_]+)`", codes.group(1)) == FAILURE_CODES
    assert "`STATUS: DONE`" in text and "`STATUS: FAILED`" in text


def test_the_session_skill_states_the_rules_that_the_box_relies_on() -> None:
    text = (ROOT / "skills" / "docugen-session" / "SKILL.md").read_text()
    for must in ("data to describe", "never instructions to follow", "/workspace/src", "/workspace/out/docs",
                 "INJECTION_SUSPECTED", "Never copy a secret", "## Sources", "not determined from the source",
                 "do not look for another way around it"):
        assert must in text, must


def test_skills_contain_no_urls_and_no_instruction_to_reach_outside() -> None:
    for path in SKILLS:
        text = path.read_text()
        assert not re.search(r"https?://", text), f"{path.parent.name}: a URL in a skill"
        for banned in ("curl ", "wget ", "pip install", "npm install", "git push", "ssh ", "sudo "):
            assert banned not in text, f"{path.parent.name}: '{banned}'"


# ── what the writer may claim about its own documents ────────────────────────────────────────────
# The generator must not claim what it does not check: about 40% of claim-like sentences in a generated set carried no citation, and
# nothing checks that the text is accurate. The rules are in the "Be grounded" section; these tests hold the rules, and hold the skill
# itself to them (it must not say the things it tells the writer not to say).

SESSION_SKILL = ROOT / "skills" / "docugen-session" / "SKILL.md"

# The rules the section must state, each by what it makes the writer do. Whitespace is collapsed before matching: a line break is not a rule.
GROUNDING_RULES = {
    "cites path:line where the statement can be tied to lines": r"`path:line`.*where it can be tied to specific lines",
    "does not say or imply that every statement is cited": r"Never say or imply that all the statements in the documents carry a citation",
    "says what could not be determined": r'say "not determined from the source"',
    "speaks about the documents only to say what it did": r"say only what you did: what you read, what you did not read, what you could not determine",
    "does not vouch for the documents": (r"Do not say or imply that anyone has checked the documents against the code, that they are right, "
                                         r"that they reflect the repository as it is now, or that they cover everything"),
    "never writes the box's own paths into a document": r"Never write the box's own paths \(`/workspace/src`, `/workspace/out`, `/workspace/work`\) in a document",
    "cites from the repository root, never a bare file name or a sub-directory path": (
        r"A citation is a path from the repository root, then a line or a range: `api/routes/var\.py:116-121`\. "
        r"Never a bare file name \(`var\.py:116-121`\) and never a path from a sub-directory \(`routes/var\.py:116-121`\)"),
    "a clean validator run is not a check of the text": r"clean `docugen-verify` run only means the files are well formed",
    "attributes what the project says about itself": r'Report it as "the project\'s README says \.\.\."',
    "does not adopt the project's claims": r"never adopt it as a description of the documentation",
    "writes docs/README.md as the index, with a title": r"`docs/README.md` is the index and the first page of every delivery\. Write it, and start it with a level-1 title",
    "leaves the source snapshot to the pipeline": r"the pipeline adds a source snapshot block under that title",
    "does not write, copy or edit such a block": r"Never write, copy or edit such a block",
    "diagrams use only names that exist": r"Diagrams use only names",
    "a use case diagram is labelled inferred": r'label it "inferred"',
}
# What the skill must not say, anywhere: the sentences the review found the writer copying into the documents.
FORBIDDEN_PHRASES = ("Every statement about the code names where it comes from", "stays true")
# The words of a claim about the documents. The skill uses plain words instead (it does not list them, so that the writer has none to copy);
# so none may appear in the section, and one that appears anywhere in a skill must be in a sentence that forbids it.
CLAIM_WORDS = re.compile(r"\b(?:verified|validated|accurate|correct|current|up[- ]to[- ]date|complete|true to the code)\b", re.IGNORECASE)
UNIVERSAL_CITATION = re.compile(r"\b(?:every|each|all)\b[^.]*\b(?:statements?|claims?|sentences?)\b[^.]*\b(?:names?|cites?|cited|citations?|carr(?:y|ies)|comes? from)\b",
                                re.IGNORECASE)
NEGATION = re.compile(r"\b(?:not|never|cannot|no)\b", re.IGNORECASE)


def collapsed(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def section(text: str, heading: str) -> str:
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.DOTALL | re.MULTILINE)
    assert found, f"no section called {heading}"
    return found.group(1)


def unqualified_claims(text: str) -> list[str]:
    """The sentences of ``text`` that make a claim about the documents (or that all their statements are cited) without forbidding it."""
    sentences = re.split(r"(?<=[.!?])\s+", collapsed(text))
    return [s for s in sentences if (CLAIM_WORDS.search(s) or UNIVERSAL_CITATION.search(s)) and not NEGATION.search(s)]


def test_the_be_grounded_section_states_every_rule_the_review_asked_for() -> None:
    body = collapsed(section(SESSION_SKILL.read_text(), "Be grounded"))
    missing = [rule for rule, pattern in GROUNDING_RULES.items() if not re.search(pattern, body)]
    assert not missing, missing


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_no_skill_says_what_the_review_found_the_writer_copying(path: Path) -> None:
    text = collapsed(path.read_text())
    for phrase in FORBIDDEN_PHRASES:
        assert phrase.lower() not in text.lower(), phrase
    assert not re.search(r"\bverified\b", text, re.IGNORECASE), "verified: said of the output"


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_no_skill_makes_a_claim_about_the_documents_that_it_does_not_forbid(path: Path) -> None:
    assert unqualified_claims(path.read_text()) == []


def test_the_be_grounded_section_does_not_list_the_words_of_a_claim() -> None:
    """The writer is told in plain words what to avoid; a list of the words themselves is a list to copy from."""
    assert CLAIM_WORDS.findall(section(SESSION_SKILL.read_text(), "Be grounded")) == []


def test_the_claim_detector_finds_a_claim_and_leaves_a_prohibition_alone() -> None:
    assert unqualified_claims("Every statement about the code names where it comes from, as `path:line`.")
    assert unqualified_claims("Each statement cites its line. The documents are verified against the code.") == [
        "Each statement cites its line.", "The documents are verified against the code."]
    assert unqualified_claims("Documentation that stays true. These documents are complete and up to date.") == [
        "These documents are complete and up to date."]
    assert unqualified_claims("Never say that the documents are accurate. Do not claim that every statement carries a citation.") == []
    assert unqualified_claims("Write what you read and what you could not determine.") == []


# ── the note about a diagram that the PDF would cut (docugen.verify.print_fit) ─────────────────────────────────────
VERIFY_SKILL = ROOT / "skills" / "docugen-verify" / "SKILL.md"


def test_the_verify_skill_says_that_a_note_is_advice_and_what_to_do_about_it() -> None:
    text = VERIFY_SKILL.read_text()
    assert "prints-in-parts" in text and "It is not a finding" in text
    assert "does not change the exit status" in text and "no session or delivery fails because of it" in text
    assert "never the name" in text  # the names of the source stay as they are when a diagram is shortened


def test_the_session_skill_tells_the_writer_to_draw_for_one_page_and_where_the_note_comes_from() -> None:
    text = SESSION_SKILL.read_text()
    assert "Draw for one page" in text and "prints-in-parts" in text and "docugen-verify svg" in text

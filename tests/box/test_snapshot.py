"""The source snapshot block: what the pipeline, not the model, puts after the title of ``docs/README.md`` before anything is hashed or
printed. The text is pinned, a block the agent wrote is removed, and the agent's own directory is never touched."""

from __future__ import annotations

import io
import json
import tarfile
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from docugen.box import snapshot
from docugen.box.provenance import SourceInfo
from docugen.box.session import SessionConfig
from docugen.verify import md_policy, secret_scan
from docugen.verify.manifest import MANIFEST_PATH, check_manifest, check_tree
from tests.box.fake_printer import make_printer
from tests.box.test_session import COMMIT, DOCS, NOW, SESSION_ID, world  # noqa: F401 - `world` is a fixture

ARCHIVE = "ab" * 32
GITHUB = SourceInfo("github", commit=COMMIT)
ZIP = SourceInfo("zip", archive_sha256=ARCHIVE)
TAKEN = "2026-11-03T10:36:00Z"
GENERATED = "2026-11-03T12:00:00Z"           # tests.box.test_session.NOW
RELEASE = "1.1.0"
FIRST_LINE = "> **Source snapshot** (written by the pipeline, not by the model)"
SENTENCE = "These documents describe that snapshot only; the source may have changed since, and nothing here checks that the text is accurate."
AGENT_README = "# Project docs\n\nStart here.\n\n## Sources\nREADME.md\n"


def expected_block(source: str, taken: str = snapshot.NOT_RECORDED) -> list[str]:
    """The block as the owner described it, written out here and not built by the code under test."""
    return [FIRST_LINE, ">", f"> - source: {source}", f"> - time taken: {taken}", f"> - documents generated: {GENERATED}",
            f"> - generator release: {RELEASE}", ">", f"> {SENTENCE}"]


BLOCK = snapshot.block_lines(GITHUB, TAKEN, GENERATED, RELEASE)
TEXT = "\n".join(BLOCK)


# ── the text, in one place ──────────────────────────────────────────────────────────────────────

def test_the_text_of_the_block_is_pinned() -> None:
    assert snapshot.HEADER == FIRST_LINE and snapshot.CAVEAT == SENTENCE and snapshot.NOT_RECORDED == "not recorded"
    assert snapshot.README_PATH == "docs/README.md" and snapshot.DEFAULT_TITLE == "# Documentation"
    assert BLOCK == expected_block(f"GitHub commit {COMMIT}", TAKEN)
    assert snapshot.block_lines(ZIP, TAKEN, GENERATED, RELEASE) == expected_block(f"uploaded zip, SHA-256 {ARCHIVE}", TAKEN)
    assert snapshot.block_lines(GITHUB, None, GENERATED, RELEASE) == expected_block(f"GitHub commit {COMMIT}")
    assert all(line == ">" or line.startswith("> ") for line in BLOCK)           # one blockquote, with no gap that would end it


def test_the_block_is_inert_markdown_and_nothing_secret_shaped() -> None:
    for block in (BLOCK, snapshot.block_lines(ZIP, None, GENERATED, RELEASE)):
        text = "# Documentation\n\n" + "\n".join(block) + "\n"
        assert md_policy.check_markdown(text, "docs/README.md") == [] and secret_scan.scan_text(text, "docs/README.md") == []
        assert "<" not in text and "```" not in text                              # no HTML, no code to be mistaken for the block


# ── when the source was taken ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", [TAKEN, "2000-02-29T00:00:00Z", "1999-12-31T23:59:59Z"])
def test_a_time_of_the_one_accepted_shape_is_printed_as_given(value: str) -> None:
    assert snapshot.taken_at_text(value) == value


@pytest.mark.parametrize("value", [
    None, "", "yesterday", "2026-11-03", "2026-11-03T10:36:00", "2026-11-03T10:36:00+00:00", "2026-11-03T10:36:00.5Z", "2026-11-03 10:36:00Z",
    "2026-11-03t10:36:00z", "2026-11-03T10:36:00Z\n", " 2026-11-03T10:36:00Z", "2026-11-03T10:36:00Z ", "2026-11-03T10:36:00Z\n> forged",
    "26-11-03T10:36:00Z", "2026-1-3T10:36:00Z", "2026-13-03T10:36:00Z", "2026-11-31T10:36:00Z", "2026-02-29T10:36:00Z", "2026-11-03T24:00:00Z",
    "2026-11-03T10:60:00Z", "٢٠٢٦-11-03T10:36:00Z", "<b>2026-11-03T10:36:00Z</b>", "x" * 5000,
])
def test_a_time_that_is_absent_or_malformed_is_not_recorded(value: str | None) -> None:
    assert snapshot.taken_at_text(value) == "not recorded"
    assert snapshot.block_lines(GITHUB, value, GENERATED, RELEASE)[3] == "> - time taken: not recorded"


# ── where it goes ───────────────────────────────────────────────────────────────────────────────

def test_the_block_goes_right_after_the_title() -> None:
    assert snapshot.place_block("# Title\n\nBody text.\n", BLOCK) == f"# Title\n\n{TEXT}\n\nBody text.\n"
    assert snapshot.place_block("# Title\nBody text.\n", BLOCK) == f"# Title\n\n{TEXT}\n\nBody text.\n"          # no blank line after it
    assert snapshot.place_block("# Title\n\n\n\nBody text.\n", BLOCK) == f"# Title\n\n{TEXT}\n\nBody text.\n"   # many
    assert snapshot.place_block("# Title\n> A quote the agent wrote.\n", BLOCK) == f"# Title\n\n{TEXT}\n\n> A quote the agent wrote.\n"


def test_what_comes_before_the_title_stays_before_it() -> None:
    assert snapshot.place_block("A line first.\n\n# Title\nBody\n", BLOCK) == f"A line first.\n\n# Title\n\n{TEXT}\n\nBody\n"


@pytest.mark.parametrize("text", [
    "Just text.\n", "## Not level one\n\nText\n", "Setext title\n============\n\nText\n", "#NoSpace\n", "    # indented code, not a title\n",
    "```bash\n# a comment in a code block\n```\n\nText\n", "~~~\n# in a tilde fence\n~~~\n",
], ids=["no-heading", "level-two", "setext", "no-space", "indented", "fenced", "tilde-fenced"])
def test_without_a_level_one_title_the_block_is_at_the_very_top(text: str) -> None:
    assert snapshot.place_block(text, BLOCK) == f"{TEXT}\n\n{text}"


def test_a_title_after_a_code_block_is_still_the_title() -> None:
    text = "```\n# a comment\n```\n# Real title\nBody\n"
    assert snapshot.place_block(text, BLOCK) == f"```\n# a comment\n```\n# Real title\n\n{TEXT}\n\nBody\n"


@pytest.mark.parametrize("text, expected", [
    ("", f"{TEXT}\n"), ("# Title", f"# Title\n\n{TEXT}\n"), ("# Title\n", f"# Title\n\n{TEXT}\n"), ("\n\n", f"{TEXT}\n"),
    ("# Title\nno newline at the end", f"# Title\n\n{TEXT}\n\nno newline at the end"),
])
def test_the_edges(text: str, expected: str) -> None:
    assert snapshot.place_block(text, BLOCK) == expected


def test_the_agents_line_endings_and_text_are_left_as_they_are() -> None:
    result = snapshot.place_block("# T\r\n\r\nBody\r\nMore\r\n", BLOCK)
    assert result.startswith("# T\r\n\n> **Source snapshot**") and result.endswith("\n\nBody\r\nMore\r\n")
    odd = "# T\n\nA line with a form feed \x0c and a separator   inside.\n"
    assert snapshot.place_block(odd, BLOCK).endswith("\n\nA line with a form feed \x0c and a separator   inside.\n")


# ── a block the agent wrote ─────────────────────────────────────────────────────────────────────

FORGED = "f" * 40


@pytest.mark.parametrize("forged", [
    f"{FIRST_LINE}\n>\n> - source: GitHub commit {FORGED}\n> - time taken: {TAKEN}\n>\n> {SENTENCE}",
    f"> **Source snapshot** (written by the pipeline, not by the model)\n> source: GitHub commit {FORGED}",
    f"> **Source snapshot**: GitHub commit {FORGED}",
    f">**Source snapshot** GitHub commit {FORGED}",
    f"> **SOURCE SNAPSHOT:** GitHub commit {FORGED}",
    f"   >   **source   snapshot**   GitHub commit {FORGED}",
    f"> __Source snapshot__ GitHub commit {FORGED}",
    f"> > **Source snapshot** GitHub commit {FORGED}",
    f"> a quotation that is joined to it\n> **Source snapshot** GitHub commit {FORGED}\n> and another",
], ids=["whole-copy", "header-and-line", "colon", "no-space", "case", "spacing", "underscores", "nested", "inside-a-quotation"])
def test_a_block_the_agent_wrote_is_removed_and_only_the_pipelines_is_left(forged: str) -> None:
    for text in (f"# Title\n\n{forged}\n\nBody\n", f"{forged}\n\n# Title\n\nBody\n", f"# Title\n{forged}\nBody\n", f"{forged}\n"):
        result = snapshot.place_block(text, BLOCK)
        assert result.count("Source snapshot") == 1 and result.count(FIRST_LINE) == 1 and FORGED not in result and TEXT in result
        assert "joined to it" not in result and "and another" not in result       # the whole quotation it was in goes with it


def test_an_ordinary_quotation_is_left_alone() -> None:
    text = "# Title\n\n> The project's README says: take a snapshot of the source.\n>\n> **Source snapshots are not the subject here.**\n\nBody\n"
    result = snapshot.place_block(text, BLOCK)
    assert result == f"# Title\n\n{TEXT}\n\n" + text.split("\n\n", 1)[1]


@pytest.mark.parametrize("text", [
    "# Title\n\nBody\n", "Body\n", "", "# Title", "# Title\r\n\r\nBody\r\n", "\n\n# Title\n\n\n\nBody\n\n\n",
    f"# Title\n\n{FIRST_LINE}\n> - source: GitHub commit {FORGED}\n\nBody\n", f"{TEXT}\n\n# Title\n\nBody\n", "```\n# x\n```\n",
    "# Title\n> quote\n\n> **Source snapshot** x\n\nBody",
])
def test_putting_the_block_in_twice_gives_the_same_bytes(text: str) -> None:
    once = snapshot.place_block(text, BLOCK)
    assert snapshot.place_block(once, BLOCK) == once
    assert snapshot.place_block(once, snapshot.block_lines(GITHUB, TAKEN, GENERATED, RELEASE)) == once


# ── the file ────────────────────────────────────────────────────────────────────────────────────

def staged(tmp_path: Path, files: dict[str, bytes]) -> Path:
    root = tmp_path / "stage"
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root


def test_a_readme_that_is_missing_is_made_with_a_title_and_the_block(tmp_path: Path) -> None:
    root = staged(tmp_path, {"docs/guide.md": b"# Guide\n"})
    snapshot.add_to_readme(str(root), BLOCK)
    assert (root / "docs" / "README.md").read_text() == f"# Documentation\n\n{TEXT}\n"
    assert (root / "docs" / "guide.md").read_bytes() == b"# Guide\n"


def test_the_readme_the_agent_wrote_gets_the_block_after_its_title(tmp_path: Path) -> None:
    root = staged(tmp_path, {"docs/README.md": AGENT_README.encode()})
    snapshot.add_to_readme(str(root), BLOCK)
    assert (root / "docs" / "README.md").read_text() == f"# Project docs\n\n{TEXT}\n\nStart here.\n\n## Sources\nREADME.md\n"


def test_a_readme_that_differs_only_by_case_is_the_readme_and_no_second_file_is_made(tmp_path: Path) -> None:
    """Two files that differ only by case are a ``duplicate-path`` finding: the documents would be lost over a letter."""
    root = staged(tmp_path, {"docs/readme.md": b"# Mine\n"})
    snapshot.add_to_readme(str(root), BLOCK)
    assert sorted(p.name for p in (root / "docs").iterdir()) == ["readme.md"]
    assert (root / "docs" / "readme.md").read_text() == f"# Mine\n\n{TEXT}\n"
    assert check_tree(str(root)) == []


def test_bytes_that_are_not_utf8_go_back_as_they_came(tmp_path: Path) -> None:
    root = staged(tmp_path, {"docs/README.md": b"# T\n\nlatin-1: caf\xe9 and a lone \xff\n"})
    snapshot.add_to_readme(str(root), BLOCK)
    assert (root / "docs" / "README.md").read_bytes() == b"# T\n\n" + TEXT.encode() + b"\n\nlatin-1: caf\xe9 and a lone \xff\n"


def test_a_link_where_the_readme_should_be_is_not_followed(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    root = staged(tmp_path, {"docs/guide.md": b"# Guide\n"})
    (root / "docs" / "README.md").symlink_to(victim)
    with pytest.raises(OSError):
        snapshot.add_to_readme(str(root), BLOCK)
    assert victim.read_text() == "precious"


# ── a whole session ─────────────────────────────────────────────────────────────────────────────

def delivered(w) -> tuple[dict[str, bytes], dict[str, Any]]:
    (_, payload), = w.backend.uploads
    with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}  # type: ignore[union-attr]
    return files, json.loads(files[MANIFEST_PATH])


def readme_of(w) -> list[str]:
    return delivered(w)[0]["docs/README.md"].decode().split("\n")


def first_readme(w) -> str:
    return delivered(w)[0]["docs/README.md"].decode()


def write_out(w, files: dict[str, str]) -> None:
    w.environ["FAKE_WRITE"] = json.dumps(files)


def run(w, tmp_path: Path, **extra: Any) -> tuple[int, list[str]]:
    release = tmp_path / "release"
    release.write_text(RELEASE + "\n")
    return w.run(release_file=str(release), **extra)


def agent_tree(w) -> tuple[dict[str, bytes], set[str]]:
    return ({str(p.relative_to(w.out)): p.read_bytes() for p in w.out.rglob("*") if p.is_file()},
            {str(p.relative_to(w.out)) for p in w.out.rglob("*") if p.is_dir()})


def test_the_delivered_readme_has_the_block_right_after_its_title_and_in_the_exact_words(world, tmp_path: Path) -> None:
    w = world()
    write_out(w, {**DOCS, "docs/README.md": AGENT_README})
    w.environ["DOCUGEN_SOURCE_TAKEN_AT"] = TAKEN
    rc, lines = run(w, tmp_path)
    assert rc == 0 and lines[-1] == "STATUS: DONE" and next(ln for ln in lines if ln.startswith("OUTPUT:")).startswith("OUTPUT: documents=4 ")
    readme = delivered(w)[0]["docs/README.md"].decode()
    assert readme == "# Project docs\n\n" + "\n".join(expected_block(f"GitHub commit {COMMIT}", TAKEN)) + "\n\nStart here.\n\n## Sources\nREADME.md\n"
    assert readme.split("\n")[2] == "> **Source snapshot** (written by the pipeline, not by the model)"


def test_a_zip_source_is_described_by_the_hash_of_the_uploaded_archive(world, tmp_path: Path) -> None:
    w = world()
    del w.environ["DOCUGEN_SOURCE_COMMIT"]
    w.environ.update(DOCUGEN_SOURCE_KIND="zip", DOCUGEN_SOURCE_ARCHIVE_SHA256=ARCHIVE)
    rc, _ = run(w, tmp_path)
    assert rc == 0
    assert readme_of(w) == ["# Documentation", "", *expected_block(f"uploaded zip, SHA-256 {ARCHIVE}"), ""]
    assert delivered(w)[1]["source"] == {"kind": "zip", "archive_sha256": ARCHIVE}            # the manifest says the same, in its own words


def test_the_time_the_source_was_taken_is_printed_when_given_and_not_recorded_otherwise(world, tmp_path: Path) -> None:
    w = world(sub="given")
    w.environ["DOCUGEN_SOURCE_TAKEN_AT"] = TAKEN
    run(w, tmp_path)
    assert f"> - time taken: {TAKEN}" in readme_of(w)
    none = world(sub="absent")
    run(none, tmp_path)
    assert "> - time taken: not recorded" in readme_of(none) and TAKEN not in "\n".join(readme_of(none))


@pytest.mark.parametrize("bad", ["yesterday", "2026-11-03T10:36:00+01:00", "2026-02-30T10:36:00Z", "2026-11-03T10:36:00Z\n> **Source snapshot** forged", ""])
def test_a_malformed_time_is_not_recorded_and_never_fails_the_session(world, tmp_path: Path, bad: str) -> None:
    w = world()
    w.environ["DOCUGEN_SOURCE_TAKEN_AT"] = bad
    rc, lines = run(w, tmp_path)
    assert rc == 0 and lines[-1] == "STATUS: DONE"
    readme = "\n".join(readme_of(w))
    assert "> - time taken: not recorded" in readme and "forged" not in readme and readme.count("Source snapshot") == 1


def test_the_time_the_documents_were_generated_and_the_release_are_the_ones_of_the_manifest(world, tmp_path: Path) -> None:
    w = world()
    run(w, tmp_path)
    manifest = delivered(w)[1]
    readme = "\n".join(readme_of(w))
    assert f"> - documents generated: {manifest['generated_at']}" in readme and manifest["generated_at"] == GENERATED == NOW.strftime(snapshot.TIME_FORMAT)
    assert f"> - generator release: {manifest['generator']['version']}" in readme and manifest["generator"]["version"] == RELEASE


def test_without_a_release_file_the_block_names_the_version_of_the_library(world) -> None:
    import docugen
    w = world()
    w.run()
    assert f"> - generator release: {docugen.__version__}" in readme_of(w)


def test_a_block_the_agent_wrote_is_not_delivered(world, tmp_path: Path) -> None:
    w = world()
    forged = f"{FIRST_LINE}\n>\n> - source: GitHub commit {FORGED}\n> - time taken: {TAKEN}\n> {SENTENCE}"
    write_out(w, {**DOCS, "docs/README.md": f"# Docs\n\n{forged}\n\nBody\n\n> **Source snapshot** again, {FORGED}\n"})
    rc, _ = run(w, tmp_path)
    readme = delivered(w)[0]["docs/README.md"].decode()
    assert rc == 0 and readme.count("Source snapshot") == 1 and FORGED not in readme and f"GitHub commit {COMMIT}" in readme
    assert readme == "# Docs\n\n" + "\n".join(expected_block(f"GitHub commit {COMMIT}")) + "\n\nBody\n\n"


def test_a_readme_without_a_title_gets_the_block_at_the_very_top(world, tmp_path: Path) -> None:
    w = world()
    write_out(w, {**DOCS, "docs/README.md": "Some words, and no title.\n"})
    run(w, tmp_path)
    assert readme_of(w) == [*expected_block(f"GitHub commit {COMMIT}"), "", "Some words, and no title.", ""]


def test_when_the_agent_wrote_no_readme_the_pipeline_makes_one(world, tmp_path: Path) -> None:
    w = world()
    rc, lines = run(w, tmp_path)
    assert rc == 0 and next(ln for ln in lines if ln.startswith("OUTPUT:")).startswith("OUTPUT: documents=4 ")
    assert readme_of(w) == ["# Documentation", "", *expected_block(f"GitHub commit {COMMIT}"), ""]
    assert "docs/README.md" in {d["path"] for d in delivered(w)[1]["documents"]}


def test_a_readme_that_differs_only_by_case_does_not_cost_the_session_its_documents(world, tmp_path: Path) -> None:
    w = world()
    write_out(w, {**DOCS, "docs/readme.md": "# Mine\n"})
    rc, lines = run(w, tmp_path)
    files, _ = delivered(w)
    assert rc == 0 and lines[-1] == "STATUS: DONE" and "docs/README.md" not in files
    assert files["docs/readme.md"].decode().startswith("# Mine\n\n> **Source snapshot**")


def test_a_session_that_wrote_nothing_is_still_nothing_to_deliver_and_gets_no_readme_from_the_pipeline(world, tmp_path: Path) -> None:
    w = world()
    write_out(w, {})
    rc, lines = run(w, tmp_path)
    assert rc == 1 and lines[-1] == "STATUS: FAILED VALIDATION" and w.backend.uploads == []
    assert agent_tree(w) == ({}, set()) and list(w.work.iterdir()) == []


def test_putting_the_block_in_a_second_time_gives_the_same_delivery(world, tmp_path: Path) -> None:
    first = world(sub="first")
    run(first, tmp_path)
    again = world(sub="again")
    write_out(again, {**DOCS, "docs/README.md": first_readme(first)})        # the agent hands back what was delivered
    run(again, tmp_path)
    assert delivered(again)[0]["docs/README.md"] == delivered(first)[0]["docs/README.md"]
    assert delivered(again)[1] == delivered(first)[1]


def test_the_manifests_hashes_are_those_of_the_bytes_that_were_packed(world, tmp_path: Path) -> None:
    w = world()
    write_out(w, {**DOCS, "docs/README.md": AGENT_README})
    run(w, tmp_path)
    files, manifest = delivered(w)
    listed = {d["path"]: d["sha256"] for d in manifest["documents"]}
    assert set(listed) == set(files) - {MANIFEST_PATH} and "docs/README.md" in listed
    assert {path: sha256(files[path]).hexdigest() for path in listed} == listed
    assert listed["docs/README.md"] != sha256(AGENT_README.encode()).hexdigest()          # it is the README with the block, not the agent's
    assert files["docs/index.md"] == DOCS["docs/index.md"].encode()                       # the other documents are the agent's own bytes


@pytest.mark.parametrize("pdf", ["none", "both"])
def test_the_agents_own_directory_is_left_exactly_as_the_agent_made_it(world, tmp_path: Path, pdf: str) -> None:
    w = world()
    w.environ["DOCUGEN_PDF"] = pdf
    tool, _ = make_printer(tmp_path)
    rc, _ = run(w, tmp_path, pdf_tool=tool)
    assert rc == 0
    assert agent_tree(w) == ({rel: text.encode() for rel, text in DOCS.items()}, {"docs", "docs/diagrams"})   # no README, no block, no stray file
    assert list(w.work.iterdir()) == []                                                                          # and the private copy is gone


def test_the_agents_own_readme_is_not_rewritten_either(world, tmp_path: Path) -> None:
    w = world()
    write_out(w, {**DOCS, "docs/README.md": AGENT_README})
    run(w, tmp_path)
    assert (w.out / "docs" / "README.md").read_text() == AGENT_README


@pytest.mark.parametrize("pdf", ["none", "both"])
def test_what_is_delivered_passes_the_validators_with_the_block_in_it(world, tmp_path: Path, pdf: str) -> None:
    w = world()
    w.environ["DOCUGEN_PDF"] = pdf
    tool, _ = make_printer(tmp_path)
    run(w, tmp_path, pdf_tool=tool)
    files, manifest = delivered(w)
    out = tmp_path / "delivered"
    for name, data in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
    allow = pdf != "none"
    assert check_tree(str(out), allow_pdf=allow) == []
    assert check_manifest(manifest, root=str(out), source_root=str(w.src), allow_pdf=allow) == []
    for name in files:
        if name.endswith(".md"):
            assert md_policy.check_markdown(files[name].decode(), name) == [], name
    assert secret_scan.scan_tree(str(out)) == []


def test_the_pdfs_are_printed_from_the_copy_that_carries_the_block(world, tmp_path: Path) -> None:
    w = world()
    w.environ["DOCUGEN_PDF"] = "both"
    w.environ["DOCUGEN_SOURCE_TAKEN_AT"] = TAKEN
    tool, record = make_printer(tmp_path)
    rc, _ = run(w, tmp_path, pdf_tool=tool)
    assert rc == 0
    seen = json.loads(record.read_text())["in_markdown"]
    delivered_readme = first_readme(w)
    assert seen["README.md"] == delivered_readme and "\n".join(expected_block(f"GitHub commit {COMMIT}", TAKEN)) in delivered_readme
    assert seen["index.md"] == DOCS["docs/index.md"]                                       # the others are the agent's, unchanged
    assert "docs/pdf/README.pdf" in delivered(w)[0] and "docs/pdf/documentation.pdf" in delivered(w)[0]


@pytest.mark.parametrize("behaviour", ["fail", "hostile"])
def test_a_printer_that_goes_wrong_still_leaves_the_block_in_what_is_delivered(world, tmp_path: Path, behaviour: str) -> None:
    w = world()
    w.environ["DOCUGEN_PDF"] = "both"
    tool, _ = make_printer(tmp_path, behaviour)
    rc, lines = run(w, tmp_path, pdf_tool=tool)
    assert rc == 0 and "pdf_error=" in next(ln for ln in lines if ln.startswith("OUTPUT:"))
    files, manifest = delivered(w)
    assert files["docs/README.md"].decode().count("Source snapshot") == 1 and "docs/pdf/documentation.pdf" not in files
    assert all(sha256(files[d["path"]]).hexdigest() == d["sha256"] for d in manifest["documents"])


def test_the_agent_never_sees_the_time_the_source_was_taken(world, tmp_path: Path) -> None:
    w = world()
    w.environ["DOCUGEN_SOURCE_TAKEN_AT"] = TAKEN
    run(w, tmp_path)
    record = w.record.read_text()
    assert "DOCUGEN_SOURCE_TAKEN_AT" not in json.loads(record)["env"] and TAKEN not in record


def test_a_failure_while_the_copy_is_made_is_an_internal_failure_that_says_nothing_of_itself(world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                            capsys: pytest.CaptureFixture[str]) -> None:
    w = world()

    def explode(*_a: object, **_k: object) -> None:
        raise OSError("/workspace/src/secret-customer-file.py")

    monkeypatch.setattr(snapshot, "add_to_readme", explode)
    rc, lines = run(w, tmp_path)
    assert rc == 1 and lines[-1] == "STATUS: FAILED INTERNAL" and w.backend.uploads == []
    assert capsys.readouterr().err == "" and "secret-customer-file" not in "".join(lines)
    assert list(w.work.iterdir()) == [] and agent_tree(w)[0] == {rel: text.encode() for rel, text in DOCS.items()}


# ── the setting ─────────────────────────────────────────────────────────────────────────────────

def test_the_config_keeps_the_time_as_given_and_forgives_its_absence() -> None:
    base = {"DOCUGEN_SESSION_ID": SESSION_ID, "DOCUGEN_SOURCE_URL": "https://b.s3.eu-west-1.amazonaws.com/s?sig=1",
            "DOCUGEN_OUT_URL": "https://b.s3.eu-west-1.amazonaws.com/", "DOCUGEN_OUT_FIELDS": '{"key": "k"}',
            "DOCUGEN_SOURCE_KIND": "zip", "DOCUGEN_SOURCE_ARCHIVE_SHA256": ARCHIVE}
    assert SessionConfig.from_environ(base).source_taken_at is None
    assert SessionConfig.from_environ({**base, "DOCUGEN_SOURCE_TAKEN_AT": TAKEN}).source_taken_at == TAKEN
    assert SessionConfig.from_environ({**base, "DOCUGEN_SOURCE_TAKEN_AT": "garbage"}).source_taken_at == "garbage"   # judged where it is printed
    assert SessionConfig.from_environ(base).source.as_manifest() == {"kind": "zip", "archive_sha256": ARCHIVE}   # the manifest's source is untouched

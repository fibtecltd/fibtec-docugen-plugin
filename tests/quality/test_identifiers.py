from __future__ import annotations

from pathlib import Path

import pytest

from docugen.quality import identifiers
from docugen.quality.fs import MAX_FILE_BYTES
from docugen.quality.model import wilson_lower
from docugen.quality.score import score
from tests.quality.util import run, write_tree

NAMES = [f"name_{c}" for c in "abcdefghijkl"]            # twelve snake_case names


def src_defining(names: list[str]) -> dict[str, str]:
    return {"mod.py": "".join(f"def {n}():\n    return 1\n\n" for n in names)}


def doc_naming(names: list[str]) -> dict[str, str]:
    return {"d.md": "# T\n\n" + " ".join(f"The function `{n}` exists." for n in names) + "\n"}


def a2(tmp_path: Path, doc: dict[str, str], src: dict[str, str]):  # type: ignore[no-untyped-def]
    return run(tmp_path, doc, src)


def test_every_named_identifier_is_in_the_source(tmp_path: Path) -> None:
    rep = a2(tmp_path, doc_naming(NAMES), src_defining(NAMES))
    c = rep.result.component("A2")
    assert c.status == "measured" and (c.k, c.n) == (12, 12) and c.value == pytest.approx(wilson_lower(12, 12))
    assert not [f for f in rep.findings if f.rule.endswith("not-found")]


def test_an_invented_identifier_is_a_finding_at_its_line_and_not_a_text(tmp_path: Path) -> None:
    rep = a2(tmp_path, doc_naming(NAMES), src_defining(NAMES[:-1]))
    c = rep.result.component("A2")
    assert (c.k, c.n) == (11, 12)
    f = [f for f in rep.findings if f.rule == "ident-not-found"]
    assert len(f) == 1 and f[0].path == "d.md" and f[0].line == 3 and "name_l" not in repr(f[0])


def test_below_ten_distinct_names_it_is_not_measured_even_if_all_found(tmp_path: Path) -> None:
    rep = a2(tmp_path, doc_naming(NAMES[:9]), src_defining(NAMES))
    c = rep.result.component("A2")
    assert c.status == "not_measured" and c.value is None and (c.k, c.n) == (9, 9)


def test_a_name_written_often_is_checked_once(tmp_path: Path) -> None:
    docs = {"d.md": "# T\n\n" + ("The function `name_a` exists. " * 30) + "\n"}
    rep = a2(tmp_path, docs, src_defining(NAMES))
    d = rep.result.component("A2").detail
    assert d["distinct_checked"] == 1 and d["occurrences"] == 30


def test_it_matches_whole_words_only(tmp_path: Path) -> None:
    rep = a2(tmp_path, doc_naming(NAMES), {"mod.py": "".join(f"{n}_extra = 1\n" for n in NAMES)})
    assert rep.result.component("A2").k == 0


def test_external_names_are_excluded_and_counted(tmp_path: Path) -> None:
    docs = doc_naming(NAMES)
    docs["d.md"] += "\nIt also uses `json`, `FastAPI`, `pathlib` and GitHub.\n"
    rep = a2(tmp_path, docs, src_defining(NAMES))
    d = rep.result.component("A2").detail
    assert d["external_excluded"] == 4 and d["distinct_checked"] == 12


def test_fenced_code_and_the_sources_list_are_not_read_for_names(tmp_path: Path) -> None:
    docs = doc_naming(NAMES)
    docs["d.md"] += "\n```python\nfake_function_in_fence()\n```\n\n## Sources\n\nmissing_listed_name.py\n"
    rep = a2(tmp_path, docs, src_defining(NAMES))
    d = rep.result.component("A2").detail
    assert d["distinct_checked"] == 12 and (rep.result.component("A2").k == 12)


def test_paths_names_the_tree_holds_and_tails_of_them(tmp_path: Path) -> None:
    src = {"service/session_api/flow.py": "x = 1\n", "scripts/ops/run.sh": "echo\n"} | src_defining(NAMES)
    docs = doc_naming(NAMES)
    docs["d.md"] += ("\nFiles: `service/session_api/flow.py`, `session_api/flow.py`, `flow.py`, `scripts/ops/`, "
                     "`service/session_api`, `scripts/ops/run.sh`, `service/missing.py`, `scripts/nope/`.\n")
    rep = a2(tmp_path, docs, src)
    d = rep.result.component("A2").detail
    assert (d["paths_checked"], d["paths_found"]) == (8, 6)
    assert sorted(f.rule for f in rep.findings if f.rule.endswith("not-found")) == ["path-not-found", "path-not-found"]


def test_an_extensionless_slash_in_a_code_span_is_checked_only_under_a_known_top_directory(tmp_path: Path) -> None:
    src = {"service/x.py": "x = 1\n"} | src_defining(NAMES)
    docs = doc_naming(NAMES)
    docs["d.md"] += "\nA key can use `read/write` or `application/json`, and `service/gone` is not here.\n"
    rep = a2(tmp_path, docs, src)
    d = rep.result.component("A2").detail
    assert d["slash_ignored"] == 2 and (d["paths_checked"], d["paths_found"]) == (1, 0)


def test_flags(tmp_path: Path) -> None:
    src = {"cli.py": 'parser.add_argument("--max-running")\n'} | src_defining(NAMES)
    docs = doc_naming(NAMES)
    docs["d.md"] += "\nPass `--max-running` or `--max-gone`.\n"
    d = a2(tmp_path, docs, src).result.component("A2").detail
    assert (d["flags_checked"], d["flags_found"]) == (2, 1)


def test_a_file_name_the_code_writes_counts_even_if_the_tree_has_no_such_file(tmp_path: Path) -> None:
    src = {"deliver.py": 'KEY = "out/delivery.json"\n'} | src_defining(NAMES)
    docs = doc_naming(NAMES)
    docs["d.md"] += "\nThe step writes `delivery.json` and `receipt.json`.\n"
    d = a2(tmp_path, docs, src).result.component("A2").detail
    assert (d["paths_checked"], d["paths_found"]) == (2, 1)


def test_patterns_with_placeholders_are_not_names(tmp_path: Path) -> None:
    docs = doc_naming(NAMES)
    docs["d.md"] += "\nObjects live at `out/TENANT/SESSION/delivery.json`, in `docs/{id}/x.md` and `store/...`.\n"
    d = a2(tmp_path, docs, src_defining(NAMES)).result.component("A2").detail
    assert d["placeholder_ignored"] == 3 and d["distinct_checked"] == 12


def test_the_documents_own_files_can_be_named(tmp_path: Path) -> None:
    docs = doc_naming(NAMES) | {"diagrams/flow.svg": "<svg/>"}
    docs["d.md"] += "\nSee `diagrams/flow.svg` and `docs/diagrams/flow.svg`.\n"
    d = a2(tmp_path, docs, src_defining(NAMES)).result.component("A2").detail
    assert (d["paths_checked"], d["paths_found"]) == (2, 2)


def test_documents_inside_the_source_tree_do_not_vouch_for_themselves(tmp_path: Path) -> None:
    src_root = tmp_path / "repo"
    write_tree(src_root, src_defining(NAMES[:-1]))
    write_tree(src_root / "docs" / "docugen", doc_naming(NAMES))          # the last name appears ONLY in the document
    inside = score(str(src_root / "docs" / "docugen"), str(src_root))
    assert (inside.result.component("A2").k, inside.result.component("A2").n) == (11, 12)
    assert inside.stats["docs_mount"] == "docs/docugen"
    # the same text kept anywhere else in the source does count
    write_tree(src_root, {"notes/todo.txt": "name_l is planned\n"})
    again = score(str(src_root / "docs" / "docugen"), str(src_root))
    assert again.result.component("A2").k == 12


def test_over_the_size_limit_is_not_measured_never_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identifiers, "MAX_TOTAL_BYTES", 100)
    src = src_defining(NAMES) | {"pad.txt": "x" * 500}
    c = a2(tmp_path, doc_naming(NAMES), src).result.component("A2")
    assert c.status == "not_measured" and c.value is None and c.detail["over_limit"] is True


def test_a_source_with_no_text_is_not_measured(tmp_path: Path) -> None:
    c = a2(tmp_path, doc_naming(NAMES), {"logo.png": "x"}).result.component("A2")
    assert c.status == "not_measured" and c.detail["no_source_text"] is True


def test_a_big_file_is_skipped_and_counted(tmp_path: Path) -> None:
    src = src_defining(NAMES[:-1]) | {"big.py": f"def {NAMES[-1]}(): pass\n" + "# pad\n" * (MAX_FILE_BYTES // 6 + 10)}
    c = a2(tmp_path, doc_naming(NAMES), src).result.component("A2")
    assert (c.k, c.n) == (11, 12) and c.detail["skipped_large"] == 1


def test_dependency_and_vcs_trees_are_not_source(tmp_path: Path) -> None:
    src = src_defining(NAMES[:-1]) | {"node_modules/x/index.js": f"{NAMES[-1]}\n", ".git/config": f"{NAMES[-1]}\n"}
    assert a2(tmp_path, doc_naming(NAMES), src).result.component("A2").k == 11


def test_a_hostile_looking_source_is_only_read_never_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran.txt"
    src = src_defining(NAMES) | {"evil.py": f"open({str(marker)!r}, 'w').write('x')\n", "setup.py": "raise SystemExit(9)\n"}
    a2(tmp_path, doc_naming(NAMES), src)
    assert not marker.exists()

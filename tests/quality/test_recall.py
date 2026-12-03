"""B1 (surface recall), A4 (surface precision) and B2 (module coverage): each rule where it holds and where it must not, on
the fixture repositories and on small trees. The planted classes that move them are in test_planted.py."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from docugen.quality import recall
from docugen.quality import surface as S
from docugen.quality.fs import Budget, list_tree
from docugen.quality.model import Component, wilson_lower
from docugen.quality.score import Report
from tests.quality.util import FIXTURE_DOCS, FIXTURE_SOURCE, run, write_tree

API_PY = ('router = APIRouter(prefix="/v1")\n\n@router.post("/sessions")\ndef create_session(): ...\n\n'
          '@router.get("/sessions/{session_id}")\ndef get_session(): ...\n\n@router.delete("/sessions/{session_id}")\n'
          'def delete_session(): ...\n')
PAD = "x = 1\n" * 40         # a file long enough that every citation in these tests is in range


def comp(rep: Report, cid: str) -> Component:
    return rep.result.component(cid)


def b1(docs: dict[str, str], src: dict[str, str], tmp_path: Path) -> Component:
    return comp(run(tmp_path, docs, src), "B1")


def doc(*statements: str) -> dict[str, str]:
    return {"d.md": "# T\n\n" + "\n\n".join(statements) + "\n"}


# ═══ B1: surface recall ══════════════════════════════════════════════════════════════════════════════════════
def test_a_route_is_covered_when_a_statement_names_it_and_cites_the_file_that_defines_it(tmp_path: Path) -> None:
    c = b1(doc("The route `POST /v1/sessions` creates a session and returns the new record (app/api.py:3-4)."),
           {"app/api.py": API_PY}, tmp_path)
    assert (c.status, c.k, c.n) == ("measured", 1, 3) and c.value == pytest.approx(1 / 3)
    assert c.detail["covered_route"] == 1 and c.detail["items_route"] == 3 and c.detail["named_uncited_route"] == 0


def test_a_list_of_names_with_no_citation_does_not_pay(tmp_path: Path) -> None:
    c = b1(doc("The routes are `POST /v1/sessions`, `GET /v1/sessions/{id}` and `DELETE /v1/sessions/{id}` in the API module."),
           {"app/api.py": API_PY}, tmp_path)
    assert (c.k, c.n) == (0, 3)
    assert c.detail["named_uncited_route"] == 3                       # named, and not paid for: the detail says so


def test_a_citation_of_a_file_that_does_not_define_the_route_does_not_pay(tmp_path: Path) -> None:
    c = b1(doc("The route `POST /v1/sessions` creates a session and returns the new record (other.py:3-4)."),
           {"app/api.py": API_PY, "other.py": PAD}, tmp_path)
    assert c.k == 0 and c.detail["named_uncited_route"] == 1


def test_a_citation_that_does_not_hold_does_not_pay(tmp_path: Path) -> None:
    out_of_range = b1(doc("The route `POST /v1/sessions` creates a session and returns the record (app/api.py:300-310)."),
                      {"app/api.py": API_PY}, tmp_path / "a")
    missing_file = b1(doc("The route `POST /v1/sessions` creates a session and returns the record (app/gone.py:3-4)."),
                      {"app/api.py": API_PY}, tmp_path / "b")
    assert out_of_range.k == 0 and missing_file.k == 0


def test_the_cited_file_does_not_make_an_item_covered_if_the_statement_does_not_name_it(tmp_path: Path) -> None:
    c = b1(doc("This module is the heart of the service and it is described in the architecture guide (app/api.py:1-9)."),
           {"app/api.py": API_PY}, tmp_path)
    assert c.k == 0 and c.detail["named_uncited_route"] == 0


def test_the_method_of_the_statement_must_be_the_routes(tmp_path: Path) -> None:
    wrong = b1(doc("The route `GET /v1/sessions` creates a session and returns the new record (app/api.py:3-4)."),
               {"app/api.py": API_PY}, tmp_path / "a")
    assert wrong.k == 0                                               # POST is the route's method
    path_only = b1(doc("The path `/v1/sessions/{id}` is read and removed by the service (app/api.py:6-9)."),
                   {"app/api.py": API_PY}, tmp_path / "b")
    assert path_only.k == 2                                           # no method written: every method of the path is named


def test_an_item_may_be_written_with_or_without_the_router_prefix(tmp_path: Path) -> None:
    bare = b1(doc("The route `POST /sessions` creates a session and returns the new record (app/api.py:3-4)."),
              {"app/api.py": API_PY}, tmp_path / "a")
    full = b1(doc("The route `POST /v1/sessions` creates a session and returns the new record (app/api.py:3-4)."),
              {"app/api.py": API_PY}, tmp_path / "b")
    placeholder = b1(doc("The route `GET /v1/sessions/:id` reads one session and returns the record (app/api.py:6-7)."),
                     {"app/api.py": API_PY}, tmp_path / "c")
    assert bare.k == full.k == placeholder.k == 1


def test_a_route_defined_in_the_contract_is_covered_by_citing_the_contract(tmp_path: Path) -> None:
    contract = "openapi: 3.0.0\npaths:\n  /a:\n    get: {}\n  /b:\n    post: {}\n"
    c = b1(doc("The operation `GET /a` is the first one of the contract and it takes no parameter (api.yaml:3-4)."),
           {"api.yaml": contract}, tmp_path)
    assert (c.k, c.n) == (1, 2)


def test_commands_are_named_in_a_code_span_and_covered_by_citing_their_file(tmp_path: Path) -> None:
    cli = ("import argparse\np = argparse.ArgumentParser(prog='tool')\ns = p.add_subparsers()\n"
           "s.add_parser('start')\ng = s.add_parser('credit').add_subparsers()\ng.add_parser('grant')\n" + PAD)
    covered = b1(doc("The command `tool credit grant --yes` puts credit into an organisation (cli.py:5-6)."), {"cli.py": cli}, tmp_path / "a")
    assert covered.detail["covered_cli"] == 2 and covered.detail["items_cli"] == 3     # `credit` and `credit grant`: both words are named
    prose = b1(doc("When the work is ready you start it, and the credit grant is checked at that point (cli.py:4-6)."),
               {"cli.py": cli}, tmp_path / "b")
    assert prose.detail["covered_cli"] == 0                                             # plain words are not command names
    other = b1(doc("The command `tool credit grant --yes` puts credit into an organisation (other.py:1-2)."),
               {"cli.py": cli, "other.py": PAD}, tmp_path / "c")
    assert other.detail["covered_cli"] == 0


def test_config_keys_all_caps_anywhere_and_other_spellings_in_a_code_span(tmp_path: Path) -> None:
    src = {"config.py": ('import os\nclass Settings(BaseSettings):\n    database_url: str\n\n'
                         'KEY = os.environ["SERVICE_TOKEN"]\n' + PAD)}
    caps = b1(doc("The service reads SERVICE_TOKEN at start and refuses to run without it (config.py:5)."), src, tmp_path / "a")
    assert caps.detail["covered_config"] == 1
    field_plain = b1(doc("The database url is a setting of the service and it has no default value (config.py:3)."), src, tmp_path / "b")
    assert field_plain.detail["covered_config"] == 0
    field_bare = b1(doc("The database_url setting is a required string of the service and it has no default value (config.py:3)."),
                    src, tmp_path / "e")
    assert field_bare.detail["covered_config"] == 0                               # a lower-case name outside a code span is a word
    field_code = b1(doc("The setting `database_url` is a required string of the service config (config.py:3)."), src, tmp_path / "c")
    assert field_code.detail["covered_config"] == 1                                # also known as DATABASE_URL, the env name
    upper = b1(doc("The environment variable DATABASE_URL is a required string of the service (config.py:3)."), src, tmp_path / "d")
    assert upper.detail["covered_config"] == 1


def used(name: str, n: int = 3) -> dict[str, str]:
    """Three files that import ``name``: it is then a class of the surface (``CLASS_MIN_IMPORTERS``)."""
    return {f"use_{name}_{i}.py": f"from m import {name}\n" for i in range(n)}


def test_classes_camel_case_anywhere_and_a_single_word_only_in_a_code_span(tmp_path: Path) -> None:
    src = {"m.py": "class SessionRef:\n    pass\n\nclass Session:\n    pass\n\nclass _Hidden:\n    pass\n" + PAD}
    src |= used("SessionRef") | used("Session")
    c = b1(doc("A SessionRef points at one session and it is created when the upload starts (m.py:1-2).",
               "The Session ends when the work is delivered or when it is stopped by the owner (m.py:4-5)."),
           src, tmp_path / "a")
    assert (c.detail["items_class"], c.detail["covered_class"]) == (2, 1)           # `Session` in plain prose is only a word
    code = b1(doc("The class `Session` ends when the work is delivered or when it is stopped (m.py:4-5)."), src, tmp_path / "b")
    assert code.detail["covered_class"] == 1


def test_a_class_that_few_files_import_is_not_an_item_and_does_not_count_against_the_documents(tmp_path: Path) -> None:
    src = {"m.py": "class SessionRef:\n    pass\n" + PAD} | used("SessionRef", 2) | {"app/api.py": API_PY}
    c = b1(doc("The route `POST /v1/sessions` creates a session and returns the new record (app/api.py:3-4)."), src, tmp_path)
    assert (c.detail["items_class"], c.k, c.n) == (0, 1, 3)


def test_the_counts_of_every_kind_are_in_the_detail_and_value_is_exact_over_all_items(tmp_path: Path) -> None:
    src = {"app/api.py": API_PY, "app/m.py": "class SessionRef:\n    pass\n" + PAD, "app/c.py": 'import os\nos.environ["MY_KEY"]\n'}
    src |= used("SessionRef")
    c = b1(doc("The route `POST /v1/sessions` creates a session and returns the new record (app/api.py:3-4).",
               "The class SessionRef points at one session and it lives in its own module (app/m.py:1-2)."), src, tmp_path)
    assert {k: v for k, v in c.detail.items() if k.startswith(("items_", "covered_"))} == {
        "items_route": 3, "items_cli": 0, "items_config": 1, "items_class": 1, "covered_route": 1, "covered_cli": 0,
        "covered_config": 0, "covered_class": 1}
    assert (c.k, c.n, c.value) == (2, 5, 0.4)


def test_b1_is_file_level_a_range_elsewhere_in_the_defining_file_pays_and_another_file_does_not(tmp_path: Path) -> None:
    """The statement must name the item AND cite a file that defines it; the cited LINES are not compared with the item's own
    line (A1b asks whether the statement's tokens are in them). A range far from the definition, in the same file, pays."""
    src = {"app/api.py": API_PY + PAD * 3, "app/other.py": PAD * 3, "app/models.py": "class SessionRef:\n    pass\n" + PAD * 3}
    src |= used("SessionRef")
    sentence = "The route `POST /v1/sessions` creates a session and returns the new record (%s)."
    near = b1(doc(sentence % "app/api.py:3-4"), src, tmp_path / "near")
    far = b1(doc(sentence % "app/api.py:30-34"), src, tmp_path / "far")           # lines that are not the route's own
    head = b1(doc(sentence % "app/api.py:1-2"), src, tmp_path / "head")
    other = b1(doc(sentence % "app/other.py:3-4"), src, tmp_path / "other")        # a different file that exists: does not pay
    assert near.detail["covered_route"] == far.detail["covered_route"] == head.detail["covered_route"] == 1
    assert other.detail["covered_route"] == 0 and other.detail["named_uncited_route"] == 1
    # the class, like the route: cited at lines nowhere near its own, in its own file
    cls = b1(doc("A SessionRef points at one session and it lives in its own module (app/models.py:20-24)."), src, tmp_path / "cls")
    assert cls.detail["covered_class"] == 1


def test_no_item_at_all_is_not_applicable_never_a_one(tmp_path: Path) -> None:
    c = b1(doc("Nothing here is something a document must name or cite (m.rs:1)."), {"m.rs": "fn main() {}\n"}, tmp_path)
    assert c.status == "not_applicable" and c.value is None


def test_a_kind_over_the_limit_makes_b1_and_a4_not_measured_never_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "MAX_ITEMS_PER_KIND", 3)
    rep = run(tmp_path, doc("The route `GET /r0` is the first of the routes of the service and it is cited (m.py:1-2)."),
              {"m.py": "".join(f'@app.get("/r{i}")\ndef r{i}(): ...\n' for i in range(5))})
    assert comp(rep, "B1").status == "not_measured" and comp(rep, "B1").detail["over_route"] is True
    assert comp(rep, "A4").status == "not_measured" and comp(rep, "A4").detail["items_over_limit"] is True


def test_items_in_tests_are_not_the_surface(tmp_path: Path) -> None:
    c = b1(doc("The route `GET /real` is the one route of the service and it is cited here (app/api.py:1-2)."),
           {"app/api.py": '@app.get("/real")\ndef f(): ...\n', "tests/test_api.py": '@app.get("/t")\ndef g(): ...\n'}, tmp_path)
    assert (c.k, c.n) == (1, 1)


def test_the_python_fixture_documents_cover_the_two_routes_and_no_class_is_an_item(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    shutil.copytree(FIXTURE_DOCS, docs)
    from docugen.quality.score import score
    c = score(str(docs), str(FIXTURE_SOURCE)).result.component("B1")
    assert (c.k, c.n) == (2, 2) and c.detail["covered_route"] == 2 and c.detail["items_class"] == 0


# ═══ A4: surface precision ═══════════════════════════════════════════════════════════════════════════════════
def contract(n: int) -> dict[str, str]:
    return {"openapi.yaml": "openapi: 3.0.0\npaths:\n" + "".join(f"  /items{i}:\n    get: {{}}\n" for i in range(n))}


def route_table(n: int, skip: int | None = None) -> str:
    rows = "\n".join(f"| `GET /items{i}` | handler {i} |" for i in range(n) if i != skip)
    return f"# API\n\n| Route | Handler |\n|---|---|\n{rows}\n"


def test_documented_routes_that_exist_are_measured_with_a_wilson_bound(tmp_path: Path) -> None:
    rep = run(tmp_path, {"api.md": route_table(12)}, contract(12))
    a4 = comp(rep, "A4")
    assert (a4.status, a4.k, a4.n) == ("measured", 12, 12) and a4.value == pytest.approx(wilson_lower(12, 12))
    assert a4.detail["routes_claimed"] == 12 and a4.detail["routes_found"] == 12 and not any(f.rule == "route-not-in-source" for f in rep.findings)


def test_a_route_documented_and_absent_from_the_source_is_a_finding_and_lowers_a4(tmp_path: Path) -> None:
    rep = run(tmp_path, {"api.md": route_table(12) + "\nThe route `GET /gone` was removed (api.yaml:1).\n"}, contract(12))
    a4 = comp(rep, "A4")
    assert (a4.k, a4.n) == (12, 13)
    found = [f for f in rep.findings if f.rule == "route-not-in-source"]
    assert [(f.path, f.line) for f in found] == [("api.md", 18)]       # the line of the sentence, 12 table rows below the header


def test_removing_a_route_from_the_source_lowers_a4_while_the_documents_still_name_it(tmp_path: Path) -> None:
    docs = {"api.md": route_table(12), "other.md": "# More\n\nSee also `GET /items3` for the item.\n"}
    before = comp(run(tmp_path / "a", docs, contract(12)), "A4")
    after = comp(run(tmp_path / "b", docs, contract(12) | {"openapi.yaml": contract(12)["openapi.yaml"].replace("  /items3:\n    get: {}\n", "")}), "A4")
    assert (before.k, before.n) == (12, 12) and (after.k, after.n) == (11, 12) and after.value < before.value


def test_a_route_in_a_heading_is_a_claim_of_a4(tmp_path: Path) -> None:
    headings = "# API\n\n" + "\n\n".join(f"### GET /items{i}\n\nReturns item {i}." for i in range(12)) + "\n"
    a4 = comp(run(tmp_path, {"api.md": headings}, contract(12)), "A4")
    assert (a4.status, a4.k, a4.n) == ("measured", 12, 12) and a4.detail["routes_claimed"] == 12


@pytest.mark.parametrize("line", [
    "| `GET /items0` | x |", "| GET /items0 | x |", "### GET /items0", "The route `GET /items0` answers.", "`HEAD /x` and `GET /items0`",
])
def test_the_places_a_route_may_be_stated(line: str, tmp_path: Path) -> None:
    claims = [(m, p) for m, p in recall.route_claims(line)]
    assert ("GET", "/items0") in claims


@pytest.mark.parametrize("text, claims", [
    ("GET /items0", [("GET", "/items0")]), ("get /items0", []), ("Get /items0", []), ("`POST` and `/items0`", []),
    ("GET and POST /x/...", []), ("`GET .../quote`", []), ("`GET /sessions/...`", []), ("see https://example.com/GET /items0", []),
    ("WEBSOCKET /ws and WS /ws2", [("WS", "/ws"), ("WS", "/ws2")]), ("DELETE /a/{id}/b/:k/KEY/", [("DELETE", "/a/{}/b/{}/{}")]),
    ("POST /sessions/{id}/quote.", [("POST", "/sessions/{}/quote")]), ("GET /items?limit=3#x", [("GET", "/items")]),
    ("GETX /items0", []), ("XGET /items0", []), ("GET\t/items0", [("GET", "/items0")]),
])
def test_a_route_is_stated_with_an_upper_case_method_and_a_path(text: str, claims: list[tuple[str, str]]) -> None:
    assert recall.route_claims(text) == claims


def test_prose_and_fenced_blocks_are_not_read_for_routes(tmp_path: Path) -> None:
    docs = {"api.md": route_table(12) + "\nA plain sentence says GET /nowhere and that is only prose.\n\n```bash\ncurl -X GET /fenced\n```\n"}
    a4 = comp(run(tmp_path, docs, contract(12)), "A4")
    assert (a4.k, a4.n) == (12, 12)


def test_any_method_in_the_source_matches_every_method_in_the_documents(tmp_path: Path) -> None:
    src = {"r.ts": "".join(f"app.all('/p{i}', h);\n" for i in range(12))}
    docs = {"api.md": "# API\n\n" + "\n".join(f"- `DELETE /p{i}` removes {i}" for i in range(12)) + "\n"}
    assert comp(run(tmp_path, docs, src), "A4").k == 12


def test_a_placeholder_is_one_placeholder_whatever_it_is_called(tmp_path: Path) -> None:
    src = {"openapi.yaml": "openapi: 3.0.0\npaths:\n" + "".join(f"  /r{i}/{{item_id}}:\n    get: {{}}\n" for i in range(12))}
    docs = {"api.md": "# API\n\n| Route |\n|---|\n" + "\n".join(f"| `GET /r{i}/{{id}}` |" if i % 3 == 0 else
                                                              f"| `GET /r{i}/:key` |" if i % 3 == 1 else f"| `GET /r{i}/KEY` |"
                                                              for i in range(12)) + "\n"}
    assert comp(run(tmp_path, docs, src), "A4").k == 12


def test_a_router_mounted_elsewhere_may_be_written_in_full(tmp_path: Path) -> None:
    src = {"main.py": 'app.include_router(users.router, prefix="/api")\n',
           "users.py": "".join(f'@router.get("/u{i}")\ndef u{i}(): ...\n' for i in range(12))}
    docs = {"api.md": "# API\n\n| Route |\n|---|\n" + "\n".join(f"| `GET /api/u{i}` |" for i in range(12)) + "\n"}
    assert comp(run(tmp_path, docs, src), "A4").k == 12


def test_fewer_than_ten_documented_routes_are_not_measured_but_still_found(tmp_path: Path) -> None:
    rep = run(tmp_path, {"api.md": route_table(8) + "\nThe route `GET /gone` was removed (api.yaml:1).\n"}, contract(12))
    a4 = comp(rep, "A4")
    assert a4.status == "not_measured" and a4.value is None and (a4.k, a4.n) == (8, 9) and a4.detail["reason_too_few"] is True
    assert any(f.rule == "route-not-in-source" for f in rep.findings)
    ten = comp(run(tmp_path / "ten", {"api.md": route_table(9) + "\nThe route `GET /gone` was removed (api.yaml:1).\n"}, contract(12)), "A4")
    assert ten.status == "measured" and (ten.k, ten.n) == (9, 10)


def test_a_source_with_no_route_and_no_command_is_not_applicable(tmp_path: Path) -> None:
    a4 = comp(run(tmp_path, {"api.md": route_table(12)}, {"m.rs": "fn main() {}\n"}), "A4")
    assert a4.status == "not_applicable" and a4.value is None


CLI_SRC = ("import argparse\np = argparse.ArgumentParser(prog='ops')\ns = p.add_subparsers(dest='cmd')\n"
           "s.add_parser('start')\ns.add_parser('status')\ng = s.add_parser('credit').add_subparsers(dest='sub')\n"
           "g.add_parser('show')\ng.add_parser('grant')\n")


def a4_for(lines: list[str], tmp_path: Path, extra: dict[str, str] | None = None) -> Report:
    docs = {"api.md": route_table(10) + "\n" + "\n".join(lines) + "\n"}
    return run(tmp_path, docs, {"scripts/ops.py": CLI_SRC} | contract(10) | (extra or {}))


def test_a_documented_command_line_is_checked_against_the_commands_of_its_program(tmp_path: Path) -> None:
    rep = a4_for(["Run `python3 scripts/ops.py start --session x` to begin.", "Run `ops status` to look.",
                  "Run `python3 scripts/ops.py credit grant --yes` to pay.", "Run `python3 scripts/ops.py frobnicate` to break."], tmp_path)
    a4 = comp(rep, "A4")
    assert a4.detail["commands_claimed"] == 4 and a4.detail["commands_found"] == 3
    assert [f.rule for f in rep.findings if f.rule.startswith("command")] == ["command-not-in-source"]


def test_a_removed_second_level_command_is_seen_but_an_argument_is_not_taken_for_a_command(tmp_path: Path) -> None:
    rep = a4_for(["Run `ops credit revoke` to take it back.", "Run `ops start my-session` to begin that one."], tmp_path)
    a4 = comp(rep, "A4")
    assert (a4.detail["commands_claimed"], a4.detail["commands_found"]) == (2, 1)       # `credit revoke` is gone; `start` is a leaf


def test_a_flag_before_the_sub_command_is_ambiguous_and_not_a_claim(tmp_path: Path) -> None:
    a4 = comp(a4_for(["Run `ops --session x frobnicate` to try."], tmp_path), "A4")
    assert a4.detail["commands_claimed"] == 0 and a4.detail["command_lines_ambiguous"] == 1


def test_a_command_of_a_program_the_source_does_not_have_is_not_a_claim(tmp_path: Path) -> None:
    a4 = comp(a4_for(["Run `git frobnicate` and `npm run build` and `docker compose up` to try."], tmp_path), "A4")
    assert a4.detail["commands_claimed"] == 0


def test_shell_blocks_are_read_for_command_lines_and_other_blocks_are_not(tmp_path: Path) -> None:
    text = ("# Use\n\n```bash\n$ python -I -m scripts.ops start --x \\\n    --y\nOPS_ENV=1 ops frobnicate\n```\n\n"
            "```text\nops nonsense\n```\n\n```python\nops other()\n```\n")
    lines = [t for _n, t in recall.command_lines(text)]
    assert lines == ["$ python -I -m scripts.ops start --x  --y", "OPS_ENV=1 ops frobnicate"]


def test_a_module_run_with_dash_m_and_a_script_run_by_path_name_their_program(tmp_path: Path) -> None:
    root = write_tree(tmp_path / "src", {"scripts/ops.py": CLI_SRC})
    budget = Budget()
    items = S.scan_all(list_tree(str(root), budget), budget).items
    index = recall.cli_index(items)
    owners = ("scripts/ops.py",)
    assert recall._command_claim("python3 -I -m scripts.ops status --x", items, index) == (owners, "status")
    assert recall._command_claim("./scripts/ops.py frobnicate", items, index) == (owners, "frobnicate")
    assert recall._command_claim("python scripts/ops.py credit show", items, index) == (owners, "credit show")
    assert recall._command_claim("uv run ops start", items, index) == (owners, "start")
    assert recall._command_claim("ops", items, index) is None and recall._command_claim("other start", items, index) is None


# ═══ B2: module coverage ═════════════════════════════════════════════════════════════════════════════════════
MODULES = {"api/a.py": "x = 1\n" * 90, "web/w.py": "y = 1\n" * 10}


def b2(docs: dict[str, str], src: dict[str, str], tmp_path: Path) -> Component:
    return comp(run(tmp_path, docs, src), "B2")


def test_modules_are_weighted_by_lines_of_code(tmp_path: Path) -> None:
    big = b2(doc("The `api/` module holds the handlers of the service and the rules of the tenants."), MODULES, tmp_path / "a")
    small = b2(doc("The `web/` module holds the screens of the portal and the helpers of the screens."), MODULES, tmp_path / "b")
    both = b2(doc("The api/ and web/ modules are described here in two short and clear sentences."), MODULES, tmp_path / "c")
    none = b2(doc("Nothing in this sentence names a directory of the source tree of the project."), MODULES, tmp_path / "d")
    assert [(c.k, c.n) for c in (big, small, both, none)] == [(90, 100), (10, 100), (100, 100), (0, 100)]
    assert big.value == 0.9 and small.value == 0.1 and none.value == 0.0
    assert big.detail["modules"] == 2 and big.detail["modules_covered"] == 1


@pytest.mark.parametrize("text, named", [
    ("The module api/ holds the handlers.", True), ("The file api/a.py defines the handlers (api/a.py:1-3).", True),
    ("A `./api/a.py` path with a dot slash.", True), ("The `api` directory holds the handlers.", True),
    ("```\napi/    the handlers\nweb/    the screens\n```", True),
    ("The API holds the handlers and the api is large.", False), ("Calls go to `GET /api/sessions` of the service.", False),
    ("The path lib/api/a.py is not the api module at the root.", False), ("Reads and writes api.", False),
    ("<!-- api/ is only in a comment -->", False), ("An API with a `capi` and an `api2` code span.", False),
])
def test_how_a_document_names_a_directory(text: str, named: bool) -> None:
    assert ("api" in recall.named_roots(text)) is named


def test_tests_fixtures_and_vendored_code_are_not_modules(tmp_path: Path) -> None:
    c = b2(doc("The api/ module holds the handlers of the service and the rules of the tenants."),
           {"api/a.py": "x = 1\n" * 10, "tests/t.py": "x = 1\n" * 500, "fixtures/f.py": "x = 1\n" * 500, "vendor/v.py": "x = 1\n" * 500,
            "build/b.py": "x = 1\n" * 500}, tmp_path)
    assert (c.k, c.n) == (10, 10)


def test_no_module_is_not_applicable(tmp_path: Path) -> None:
    c = b2(doc("Everything is at the root of the project and nothing is in a directory of its own."), {"main.py": "x = 1\n"}, tmp_path)
    assert c.status == "not_applicable" and c.value is None


def test_modules_over_the_limit_are_not_measured_never_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "MAX_ITEMS_PER_KIND", 2)
    files = {f"m{i}/a.py": "x = 1\n" for i in range(3)}
    c = b2(doc("The m0/ module holds the handlers of the service and the rules of the tenants."), files, tmp_path)
    assert c.status == "not_measured" and c.value is None


def test_documents_inside_the_source_are_not_a_module(tmp_path: Path) -> None:
    write_tree(tmp_path / "repo", {"api/a.py": "x = 1\n" * 10, "guide/d.md": "# T\n\nThe api/ module holds the handlers (api/a.py:1-3).\n"})
    from docugen.quality.score import score
    c = score(str(tmp_path / "repo" / "guide"), str(tmp_path / "repo")).result.component("B2")
    assert (c.k, c.n) == (10, 10) and c.detail["modules"] == 1


def test_a_router_mounted_with_a_prefix_that_is_not_a_literal_may_be_written_in_full(tmp_path: Path) -> None:
    """``prefix=settings.api_prefix``: the documents write ``/v1/users/u0``, the source has ``/users/u0``."""
    routes = {"users.py": "".join(f'@router.get("/users/u{i}")\ndef u{i}(): ...\n' for i in range(12))}
    docs = {"api.md": "# API\n\n| Route |\n|---|\n" + "\n".join(f"| `GET /v1/users/u{i}` |" for i in range(12)) + "\n"}
    unknown = run(tmp_path / "a", docs, routes | {"main.py": "app.include_router(users.router, prefix=settings.api_prefix)\n"})
    assert comp(unknown, "A4").k == 12
    literal = run(tmp_path / "b", docs, routes | {"main.py": 'app.include_router(users.router, prefix="/other")\n'})
    assert comp(literal, "A4").k == 0 and comp(literal, "A4").n == 12            # a known prefix that is not /v1: the routes are missing
    none = run(tmp_path / "c", docs, routes)
    assert comp(none, "A4").k == 0
    # a lone placeholder is not a tail: `/v1/x/{id}` must not be found by a route `/{id}`
    only = run(tmp_path / "d", {"api.md": docs["api.md"].replace("users/u", "x/u")},
               {"m.py": '@router.get("/{id}")\ndef f(): ...\n', "main.py": "app.include_router(r, prefix=p)\n"})
    assert comp(only, "A4").k == 0


def test_the_item_cap_is_500_per_kind() -> None:
    assert S.MAX_ITEMS_PER_KIND == 500

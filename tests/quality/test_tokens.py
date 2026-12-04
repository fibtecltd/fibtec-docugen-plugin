from __future__ import annotations

import pytest

from docugen.quality.tokens import (count_words, find_citations, fragments, identifier_tokens, is_file_name, named_by_citation,
                                    path_runs, strip_citations, support_level, support_tokens)


def cites(text: str) -> list[tuple[str, int, int]]:
    return [(c.path, c.start, c.end) for c in find_citations(text)]


# ── citations: parsed ────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text, expected", [
    ("see app/api.py:9", [("app/api.py", 9, 9)]),
    ("see app/api.py:9-16.", [("app/api.py", 9, 16)]),
    ("(a/b.py:1, c.md:2-3)", [("a/b.py", 1, 1), ("c.md", 2, 3)]),
    ("`app/api.py:9-16`", [("app/api.py", 9, 16)]),
    ("| a row | app/api.py:9-16 |", [("app/api.py", 9, 16)]),
    ("Sources: x.py:1, y.py:2-4. Then more", [("x.py", 1, 1), ("y.py", 2, 4)]),
    ("./app/api.py:3", [("./app/api.py", 3, 3)]),
    ("../outside.py:3", [("../outside.py", 3, 3)]),
    ("/etc/hosts.conf:1", [("/etc/hosts.conf", 1, 1)]),           # parsed, so that it can be refused later
    ("Dockerfile:5-6", [("Dockerfile", 5, 6)]),
    ("Dockerfile.prod:3", [("Dockerfile.prod", 3, 3)]),
    ("LICENSE:1", [("LICENSE", 1, 1)]),
    (".gitignore:2", [(".gitignore", 2, 2)]),
    ("openapi/docugen-api-v1.yaml:1034-1104", [("openapi/docugen-api-v1.yaml", 1034, 1104)]),
])
def test_citations_parsed(text: str, expected: list[tuple[str, int, int]]) -> None:
    assert cites(text) == expected


# ── citations: not citations ─────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text", [
    "https://example.com/a.py:12", "http://localhost:8000/x", "host:8080", "api.example.com:443", "at 10:30-11:00",
    "Python 3.11:5", "key:value", "port 8000:8000", "file.xyz:3", "a.py:12345678901", "x.py:3abc", "1.5:3",
    "git@github.com:org/repo.py", "see x.py: line 3", "x.py:", "x.py:-5",
])
def test_not_citations(text: str) -> None:
    assert cites(text) == []


def test_strip_citations_leaves_what_the_statement_says() -> None:
    assert strip_citations("A claim (a.py:1-5) and more (b.md:2).") == "A claim () and more ()."
    assert strip_citations("no citation here") == "no citation here"


def test_count_words_ignores_citations_paths_and_urls() -> None:
    assert count_words("The key API registers seven routes (infra/stacks/api_stack.py:402-410).") == 6
    assert count_words("See `a/b.py` for details https://example.com/x") == 3
    assert count_words("(a.py:1)") == 0


# ── support tokens ───────────────────────────────────────────────────────────────────────────────────────────
def test_support_tokens_by_shape() -> None:
    toks = support_tokens('Set DOCUGEN_BASE_URL or pass --base-url; the cap is 16 KiB, the title is "Fibtec DocuGen API", '
                          'see SessionRef via get_thing and `x` (a.py:1-2).')
    assert "DOCUGEN_BASE_URL" in toks and "--base-url" in toks and "16" in toks
    assert "Fibtec DocuGen API" in toks and "SessionRef" in toks and "get_thing" in toks
    assert "x" not in toks and "a.py" not in toks            # too short; the citation is not part of the claim


def test_support_tokens_from_code_spans_routes_and_paths() -> None:
    toks = support_tokens("The `create_session` handler answers `POST /sessions/{id}/start` and reads `settings.py` "
                          "and `application/json` in `infra/stacks/`.")
    assert "create_session" in toks and "/sessions/{id}/start" in toks and "settings.py" in toks
    assert "application/json" in toks and "infra/stacks/" in toks
    assert "POST" not in toks


def test_single_digits_are_not_tokens_but_longer_numbers_are() -> None:
    assert support_tokens("There are 3 routes") == []
    assert support_tokens("The window is 250 days and 3.11 is the version") == ["250", "3.11"]


def test_external_names_are_not_tokens() -> None:
    assert support_tokens("It uses `json`, FastAPI and GitHub to do the work") == []
    assert support_tokens("It calls `getMe` from GitHub") == ["getMe"]


def test_response_codes_that_introduce_a_schema_are_exempt() -> None:
    assert support_tokens("Response `200` (`SessionList`): `sessions`") == ["SessionList", "sessions"]
    assert "413" in support_tokens("A body over 16 KiB is `413`")      # a claim about behaviour is not exempt


def test_prose_with_no_identifier_is_untestable() -> None:
    assert support_tokens("The module does some work and returns the answer.") == []


def test_tokens_are_deduplicated_in_order() -> None:
    assert support_tokens("`alpha_one` then `beta_two` then `alpha_one` again") == ["alpha_one", "beta_two"]


def test_alternatives_in_prose_are_not_paths() -> None:
    assert "read/write" not in support_tokens("a key can read/write the thing")


# ── matching ─────────────────────────────────────────────────────────────────────────────────────────────────
def level(token: str, window: str, *texts: str, cited: tuple[str, ...] = ()) -> int:
    return support_level(token, window, list(texts), list(cited))


def test_levels_window_file_nowhere() -> None:
    assert level("make_total", "x = make_total(1)", "x = make_total(1)") == 2
    assert level("make_total", "unrelated", "unrelated\nmake_total()") == 1
    assert level("make_total", "unrelated", "unrelated") == 0
    assert level("make_total", "", "") == 0


def test_a_word_is_not_inside_a_longer_word() -> None:
    assert level("limit", "unlimited", "unlimited") == 0
    assert level("limit", "the limit is", "the limit is") == 2
    assert level("SessionRef", "SessionRefs", "SessionRefs") == 0


@pytest.mark.parametrize("token, window, want", [
    ("16", "16 * 1024", 2), ("16", "1612", 0), ("3.11", "python 3.116", 0), ("3.11", "python 3.11 here", 2),
    ("1,000", "limit 1000 items", 2),
])
def test_numbers_match_whole(token: str, window: str, want: int) -> None:
    assert level(token, window, window) == want


def test_kebab_and_snake_are_the_same_name() -> None:
    assert level("session-start", "def session_start():", "def session_start():") == 2
    assert level("session_start", "the session-start function", "the session-start function") == 2


def test_placeholders_match_their_fixed_parts() -> None:
    assert fragments("docugen-ENV-box") == ["docugen-", "-box"]
    assert fragments("PRICING_VERSION") is None                # all capitals: a constant, not a pattern
    assert fragments("plain_name") is None
    assert level("docugen-ENV-box", 'f"docugen-{env}-box"', 'f"docugen-{env}-box"') == 2
    assert level("/sessions/{id}/start", '"/sessions/{session_id}/start"', "") == 2
    assert level(".../quote", "key_route(quote)", "key_route(quote)") == 2         # the ellipsis stands for anything
    assert level("Cleanup...", "CleanupFailed", "CleanupFailed") == 2
    assert level("dgk_KEY_ID_SECRET", "key = 'dgk_' + id", "") == 2


def test_a_plain_word_matches_in_another_case() -> None:
    assert level("Deliver", "def deliver():", "def deliver():") == 2
    assert level("Deliver_x", "def deliver_x():", "") == 0      # only single plain words get this leniency


def test_a_phrase_of_ordinary_words_matches_in_another_case_but_code_does_not() -> None:
    assert level("not verified", "## Not verified\n", "") == 2
    assert level("Fibtec DocuGen API", "title: fibtec docugen api", "") == 2
    assert level("Max_Retries", "max_retries = 3", "") == 0
    assert level("max_retries 3", "MAX_RETRIES 3", "") == 0


def test_a_quoted_phrase_matches_through_bold_markers() -> None:
    assert level("have not yet been observed", "and have **not yet been observed** on", "") == 2


def test_the_citation_itself_backs_the_name_of_the_file_it_cites() -> None:
    cited = ("infra/stacks/app.py",)
    assert level("infra/stacks/app.py", "", "", cited=cited) == 2
    assert level("app.py", "", "", cited=cited) == 2
    assert level("stacks/", "", "", cited=cited) == 2
    assert level("infra/", "", "", cited=cited) == 2
    assert level("other.py", "", "", cited=cited) == 0
    assert level("stacks/other.py", "", "", cited=cited) == 0
    assert level("app", "", "", cited=cited) == 2                   # a module name is the file's stem
    assert level("session-start", "", "", cited=("a/session_start.py",)) == 2
    assert not named_by_citation("anything.py", [])


def test_a_path_matches_through_its_file_name() -> None:
    assert level("scripts/ops/start-session.sh", "run start-session.sh to", "") == 2


# ── the directory rule's two helpers (A1b, DQ-0.3.1) ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("token, want", [
    ("18-deploy-account-trail.sh", True), ("a.py", True), ("README.md", True), (".env.example", True), ("archive.tar.json", True),
    ("Makefile", False), ("Dockerfile", False), (".gitignore", False), (".py", False),       # no extension, or no stem
    ("scripts/deploy/a.sh", False), ("deploy/", False), ("./a.py", False),                    # a path is not a bare name
    ("a.unknownext", False), ("a.", False), ("README", False), ("18-deploy-account-trail", False), ("", False),
])
def test_a_bare_file_name_has_a_stem_and_a_known_extension_and_no_slash(token: str, want: bool) -> None:
    assert is_file_name(token) is want


def test_path_runs_are_the_slash_bearing_runs_of_a_statement_in_order() -> None:
    row = ("| `scripts/deploy/00-bootstrap.sh` to `18-deploy-account-trail.sh` | Numbered deploy steps | README.md:132-146, "
           "scripts/deploy (directory listing) |")
    assert list(path_runs(row)) == ["scripts/deploy/00-bootstrap.sh", "scripts/deploy"]
    assert list(path_runs("see `service/` and ./a/b, then and/or in scripts/deploy.")) == ["service", "a/b", "and/or", "scripts/deploy"]
    assert list(path_runs("`a/b` then `a/b/` then a/b again")) == ["a/b"]                  # distinct
    assert list(path_runs("../up/there and /abs/olute and a plain word")) == ["../up/there"]  # a root-relative reading is the caller's


def test_path_runs_do_not_read_citations_link_targets_or_urls() -> None:
    text = "The code (app/main.py:1-2) is linked [here](docs/guide/) and at https://h.example/a/b and <https://h.example/c/d>."
    assert list(path_runs(text)) == []


def test_path_runs_are_lazy() -> None:
    it = path_runs("a/b " * 50000)
    assert next(it) == "a/b"


# ── identifier tokens (A2) ───────────────────────────────────────────────────────────────────────────────────
def idents(text: str) -> set[tuple[str, str]]:
    return {(t.kind, t.value) for t in identifier_tokens(text)}


def test_identifiers_from_code_spans_and_prose() -> None:
    got = idents("`reserve_credit` raises `QuotaExceeded` in app/service.py; see `service.submit`, `--max-running` and "
                 "MAX_SPEND_USD, `docs/` and `api/docugen_portal`, but not `read/write` nor read/write.")
    assert ("ident", "reserve_credit") in got and ("ident", "QuotaExceeded") in got
    assert ("file", "app/service.py") in got
    assert ("ident", "service") in got and ("ident", "submit") in got           # a dotted name is checked piece by piece
    assert ("flag", "--max-running") in got and ("ident", "MAX_SPEND_USD") in got
    assert ("dir", "docs") in got
    # an extensionless path in a code span is kept; A2 judges it later (it is ignored unless its first part is a top of the tree)
    assert ("slash", "api/docugen_portal") in got and ("slash", "read/write") in got


def test_prose_alternatives_are_not_paths() -> None:
    assert not any(k in ("slash", "file", "dir") for k, _ in idents("a key can read/write the thing"))


def test_call_form_is_its_name() -> None:
    assert ("ident", "get_user") in idents("`get_user(token)` returns a person")


def test_short_names_and_links_are_not_identifiers() -> None:
    got = idents("`id` and [text](https://example.com/some_path.py) and a_b")
    assert ("ident", "id") not in got and not any("example" in v for _, v in got)


# ── placeholders: the name of a file written in capitals is a name ─────────────────────────────
@pytest.mark.parametrize("token", [
    "service/README.md", "docs/README.md", "a/CHANGELOG.md", "src/MY_FILE.py", "docs/PULL_REQUEST_TEMPLATE.md",
    "a/LICENSE", "a/CODEOWNERS", "repo/SECURITY",
])
def test_a_capital_file_name_is_not_a_placeholder(token: str) -> None:
    assert fragments(token) is None


@pytest.mark.parametrize("token, expected", [
    ("docugen-ENV-box", ["docugen-", "-box"]),
    ("x/ENV/y", ["x/", "/y"]),
    ("/workspace/REPO", ["/workspace/"]),                    # a bare capital name at the end that is not a known file
    ("a/REPO.d/x", ["a/", ".d/x"]),                          # not the final segment
    ("a/ENV-box.sh", ["a/", "-box.sh"]),                     # the final segment has lower case in its stem: the author's
    ("dgk_KEY_ID_SECRET", ["dgk_"]),
    ("ingest-would-refuse:RULE", ["ingest-would-refuse:"]),
    ("x/ENV/README.md", ["x/", "/README.md"]),             # a placeholder directory before a capital file name
])
def test_other_capital_segments_stay_placeholders(token: str, expected: list[str]) -> None:
    assert fragments(token) == expected

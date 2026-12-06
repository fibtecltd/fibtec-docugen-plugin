"""The rating pool: the public-repository filter, the attributes of a checkout, and the pool file
(protocol section 2). Every repository here is synthetic, built in a temporary directory; no
network, no real repository."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from docugen.quality.rating import pool as P
from docugen.quality.rating.pool import PoolError

TODAY = date(2026, 12, 6)


# ── filter_public ─────────────────────────────────────────────────────────────────────────────
def cand(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "owner/name", "public": True, "archived": False, "fork": False, "licence": "MIT",
        "pushed_at": "2026-11-02T10:11:12Z", "ai_notice": False,
    }
    base.update(over)
    return base


def reason_of(**over: object) -> str | None:
    kept, rejected = P.filter_public([cand(**over)], TODAY)
    if kept:
        return None
    assert len(rejected) == 1
    return rejected[0][1]


def test_a_clean_candidate_is_kept():
    kept, rejected = P.filter_public([cand()], TODAY)
    assert kept == [cand()] and rejected == []


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"public": False}, "not_public"),
        ({"archived": True}, "archived"),
        ({"fork": True}, "fork"),
        ({"licence": "GPL-3.0"}, "licence"),
        ({"licence": "mit"}, "licence"),               # an exact SPDX id, not a spelling of one
        ({"licence": "NOASSERTION"}, "licence"),
        ({"licence": None}, "licence"),                # a repository with no licence at all
        ({"ai_notice": True}, "ai_notice"),
        ({"pushed_at": "2024-01-01T00:00:00Z"}, "stale"),
    ],
)
def test_each_rule_rejects_with_its_fixed_word(over, reason):
    assert reason_of(**over) == reason
    assert reason in P.REJECT_REASONS


@pytest.mark.parametrize("licence", ["MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC"])
def test_every_listed_licence_is_accepted(licence):
    assert reason_of(licence=licence) is None


def test_the_twelve_month_edge_is_inclusive_to_the_day():
    assert reason_of(pushed_at="2025-12-06T00:00:00Z") is None       # exactly one year before today
    assert reason_of(pushed_at="2025-12-05T23:59:59Z") == "stale"    # one second earlier
    assert reason_of(pushed_at="2025-12-06") is None                 # a plain date works too


def test_the_edge_on_a_leap_day_uses_the_last_day_of_february():
    today = date(2028, 2, 29)
    kept, _ = P.filter_public([cand(pushed_at="2027-02-28")], today)
    stale, rejected = P.filter_public([cand(pushed_at="2027-02-27")], today)
    assert len(kept) == 1 and stale == [] and rejected[0][1] == "stale"


def test_pushed_at_is_read_as_a_utc_date():
    # 2025-12-05 23:00 at -05:00 is 2025-12-06 04:00 UTC: inside the year
    assert reason_of(pushed_at="2025-12-05T23:00:00-05:00") is None
    assert reason_of(pushed_at="2025-12-06T01:00:00+03:00") == "stale"      # 2025-12-05 22:00 UTC


def test_a_push_after_today_is_malformed_not_kept():
    assert reason_of(pushed_at="2026-12-07T00:00:00Z") == "malformed"
    assert reason_of(pushed_at="2026-12-06T23:59:59Z") is None       # later the same day is fine


@pytest.mark.parametrize(
    "over",
    [
        {"public": "yes"}, {"archived": None}, {"fork": 0}, {"ai_notice": "false"}, {"licence": 5},
        {"pushed_at": "yesterday"}, {"pushed_at": 20261101}, {"id": ""}, {"id": "a b"},
        {"id": "x\nowner/name"}, {"id": 7},
    ],
)
def test_wrong_types_and_unreadable_values_are_malformed(over):
    assert reason_of(**over) == "malformed"


@pytest.mark.parametrize(
    "field", ["id", "public", "archived", "fork", "licence", "pushed_at", "ai_notice"]
)
def test_a_missing_field_is_malformed_and_ai_notice_is_never_assumed_false(field):
    c = cand()
    del c[field]
    kept, rejected = P.filter_public([c], TODAY)
    assert kept == [] and rejected[0][1] == "malformed"


def test_a_candidate_that_is_not_an_object_is_malformed_and_named_by_position():
    kept, rejected = P.filter_public([cand(id="a/b"), "owner/name", None], TODAY)
    assert [c["id"] for c in kept] == ["a/b"]
    assert rejected == [("#1", "malformed"), ("#2", "malformed")]


def test_the_first_candidate_with_an_id_wins_and_the_second_is_a_duplicate():
    kept, rejected = P.filter_public([cand(), cand(pushed_at="2026-11-03")], TODAY)
    assert len(kept) == 1 and kept[0]["pushed_at"] == "2026-11-02T10:11:12Z"
    assert rejected == [("owner/name", "duplicate")]


def test_the_first_rule_that_fails_names_the_reason_and_the_order_of_input_does_not_matter():
    worst = cand(
        id="z/z", archived=True, fork=True, licence="GPL-2.0", ai_notice=True,
        pushed_at="2020-01-01",
    )
    items = [cand(id="b/b"), worst, cand(id="a/a"), cand(id="c/c", fork=True)]
    kept, rejected = P.filter_public(items, TODAY)
    assert [c["id"] for c in kept] == ["a/a", "b/b"]
    assert rejected == [("c/c", "fork"), ("z/z", "archived")]
    kept2, rejected2 = P.filter_public(list(reversed(items)), TODAY)
    assert kept2 == kept and rejected2 == rejected


def test_today_may_be_a_datetime_and_the_input_is_not_changed():
    items = [cand()]
    before = copy.deepcopy(items)
    kept, _ = P.filter_public(items, datetime(2026, 12, 6, 15, 0))
    assert len(kept) == 1 and items == before


def test_a_rejection_never_carries_free_text():
    _, rejected = P.filter_public(
        [cand(id="a/a", licence="secret-licence-text"), cand(id="b/b", public="oops")], TODAY
    )
    assert {reason for _, reason in rejected} <= set(P.REJECT_REASONS)


# ── the query ─────────────────────────────────────────────────────────────────────────────────
def test_the_query_is_the_constant_with_the_date_filled_in():
    text = P.public_query(TODAY)
    assert "pushed:>=2025-12-06" in text and "{" not in text
    assert "is:public" in text and "archived:false" in text and "fork:false" in text
    for licence in ("mit", "apache-2.0", "bsd-2-clause", "bsd-3-clause", "isc"):
        assert f"license:{licence}" in text
    assert P.PUBLIC_QUERY.count("{") == 1 and "{pushed_since}" in P.PUBLIC_QUERY


# ── attributes ────────────────────────────────────────────────────────────────────────────────
def put(root: Path, rel: str, lines: int, line: str = "x = 1") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text((line + "\n") * lines, encoding="utf-8")


def test_a_tiny_python_checkout(tmp_path):
    put(tmp_path, "pkg/a.py", 100)
    assert P.attributes(tmp_path) == {
        "loc": 100, "size_class": "small", "language_group": "python", "structure": "single",
    }


@pytest.mark.parametrize(
    ("loc", "size"),
    [(0, "small"), (4_999, "small"), (5_000, "medium"), (49_999, "medium"), (50_000, "large"),
     (500_000, "large"), (500_001, "xlarge")],
)
def test_size_class_bounds(loc, size):
    assert P.size_class_of(loc) == size


@pytest.mark.parametrize(
    ("lines", "size"), [(4_999, "small"), (5_000, "medium"), (50_000, "large")],
)
def test_each_size_class_from_a_generated_file(tmp_path, lines, size):
    put(tmp_path, "src/big.py", lines)
    got = P.attributes(tmp_path)
    assert got["loc"] == lines and got["size_class"] == size


def test_an_extra_large_checkout_from_several_files(tmp_path):
    for i in range(5):                       # five files of 100,000 empty lines, then one more line
        (tmp_path / f"part{i}.py").write_text("\n" * 100_000, encoding="utf-8")
    put(tmp_path, "tail.py", 1)
    got = P.attributes(tmp_path)
    assert got["loc"] == 500_001 and got["size_class"] == "xlarge"


def test_a_last_line_without_a_newline_is_counted(tmp_path):
    (tmp_path / "a.py").write_text("a = 1\nb = 2", encoding="utf-8")
    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    assert P.attributes(tmp_path)["loc"] == 2


def test_a_symbolic_link_is_never_followed(tmp_path):
    outside = tmp_path / "outside"
    inside = tmp_path / "checkout"
    put(outside, "big.py", 10_000)
    put(outside, "dir/more.py", 10_000)
    put(inside, "real.py", 10)
    try:
        os.symlink(outside / "big.py", inside / "link.py")
        os.symlink(outside / "dir", inside / "linked_dir")
        os.symlink(outside, inside / "up")
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available here")
    assert P.attributes(inside)["loc"] == 10


def test_vendored_directories_are_skipped_at_any_depth(tmp_path):
    put(tmp_path, "src/a.py", 10)
    for rel in ("node_modules/x.js", "vendor/v.py", "dist/d.js", "build/b.py", ".git/hooks/h.py",
                "pkg/node_modules/deep/y.js", "web/vendor/z.py"):
        put(tmp_path, rel, 10_000)
    assert P.attributes(tmp_path)["loc"] == 10


def test_binary_oversized_and_generated_files_are_not_counted(tmp_path):
    put(tmp_path, "a.py", 10)
    (tmp_path / "blob.py").write_bytes(b"x = 1\n" + b"\x00" * 100 + b"\n" * 5_000)
    (tmp_path / "huge.py").write_text("x = 1\n" * 200_000, encoding="utf-8")   # over MAX_FILE_BYTES
    put(tmp_path, "app.min.js", 5_000, "var a=1;")
    put(tmp_path, "pnpm-lock.yaml", 5_000, "a: b")
    put(tmp_path, "package-lock.json", 5_000, "{}")
    put(tmp_path, "notes.txt", 5_000, "text")
    (tmp_path / "pic.png").write_bytes(b"\x89PNG\n" * 1_000)
    assert (tmp_path / "huge.py").stat().st_size > P.MAX_FILE_BYTES
    assert P.attributes(tmp_path)["loc"] == 10


@pytest.mark.parametrize(
    ("files", "group"),
    [
        ({"a.py": 30, "b.ts": 20, "c.go": 10}, "python"),
        ({"a.py": 10, "b.ts": 20, "c.tsx": 15, "d.go": 20}, "ts_js"),
        ({"a.py": 10, "b.js": 10, "c.go": 25}, "other"),
        ({"README.md": 50, "a.py": 10}, "other"),                       # Markdown counts as other
        ({"ci.yml": 50, "a.py": 10, "b.js": 10}, "other"),              # so does YAML
        ({"run.sh": 40, "a.py": 10}, "other"),                          # and shell
        ({"index.html": 40, "a.js": 10}, "other"),                      # and HTML
        ({"a.py": 20, "b.ts": 20}, "python"),                           # a tie goes to python first
        ({"b.ts": 20, "c.go": 20}, "ts_js"),                            # then ts_js before other
        ({"a.cfg": 10}, "other"),                                       # nothing counted
    ],
)
def test_the_language_group_is_the_one_with_the_most_lines(tmp_path, files, group):
    for name, n in files.items():
        put(tmp_path, name, n)
    assert P.attributes(tmp_path)["language_group"] == group


def test_structure_is_multi_with_three_top_level_code_directories(tmp_path):
    for d in ("api", "web", "worker"):
        put(tmp_path, f"{d}/main.py", 50)
    assert P.attributes(tmp_path)["structure"] == "multi"


def test_two_code_directories_and_loose_root_files_are_single(tmp_path):
    put(tmp_path, "api/main.py", 50)
    put(tmp_path, "web/app.ts", 50)
    put(tmp_path, "setup.py", 50)
    put(tmp_path, "docs/guide.md", 10)          # a Markdown directory is not a code directory
    put(tmp_path, ".github/workflows/ci.yml", 5, "on: push")
    assert P.attributes(tmp_path)["structure"] == "single"


def test_structure_is_docs_when_most_lines_are_markdown(tmp_path):
    put(tmp_path, "docs/a.md", 60, "text")
    put(tmp_path, "src/a.py", 40)
    assert P.attributes(tmp_path)["structure"] == "docs"
    put(tmp_path, "src/b.py", 40)               # 60 of 140 lines: no longer most
    assert P.attributes(tmp_path)["structure"] == "single"


@pytest.mark.parametrize(
    "infra_files",
    [
        {"main.tf": 60},                                           # Terraform
        {"vars.tfvars": 60},
        {"Dockerfile": 60},                                        # Dockerfiles
        {"svc/Dockerfile.prod": 60},
        {".github/workflows/ci.yml": 60},                          # CI YAML
        {".gitlab-ci.yml": 60},
        {"infra/stack.py": 60},                                    # CDK, by what the file imports
    ],
)
def test_structure_is_infra_when_most_lines_are_infrastructure(tmp_path, infra_files):
    for rel, n in infra_files.items():
        line = "from aws_cdk import Stack" if rel.endswith(".py") else "x"
        put(tmp_path, rel, n, line)
    put(tmp_path, "app/main.py", 40)
    assert P.attributes(tmp_path)["structure"] == "infra"


def test_cdk_in_typescript_is_recognised_and_plain_yaml_is_not_ci(tmp_path):
    put(tmp_path, "lib/stack.ts", 60, "import * as cdk from 'aws-cdk-lib';")
    put(tmp_path, "src/a.py", 40)
    assert P.attributes(tmp_path)["structure"] == "infra"
    other = tmp_path / "other"
    put(other, "config/values.yaml", 60, "a: b")
    put(other, "src/a.py", 40)
    assert P.attributes(other)["structure"] == "single"


def test_infra_is_decided_before_multi_and_docs_before_multi(tmp_path):
    for d in ("a", "b", "c"):
        put(tmp_path / "iac", f"{d}/main.tf", 40)
        put(tmp_path / "iac", f"{d}/x.py", 5)
    # three code directories, but mostly Terraform
    assert P.attributes(tmp_path / "iac")["structure"] == "infra"
    for d in ("a", "b", "c"):
        put(tmp_path / "book", f"{d}/x.py", 5)
    put(tmp_path / "book", "docs/guide.md", 100, "text")
    assert P.attributes(tmp_path / "book")["structure"] == "docs"


def test_an_empty_checkout_is_small_other_single(tmp_path):
    assert P.attributes(tmp_path) == {
        "loc": 0, "size_class": "small", "language_group": "other", "structure": "single",
    }


def test_the_attributes_do_not_depend_on_the_order_files_were_made(tmp_path):
    names = [f"d{i}/f{j}.py" for i in range(4) for j in range(3)]
    a, b = tmp_path / "a", tmp_path / "b"
    for rel in names:
        put(a, rel, 7)
    for rel in reversed(names):
        put(b, rel, 7)
    assert P.attributes(a) == P.attributes(b) == P.attributes(a)


def test_a_path_that_is_not_a_directory_is_refused_with_a_fixed_word(tmp_path):
    (tmp_path / "f.py").write_text("x = 1\n", encoding="utf-8")
    for bad in (tmp_path / "nope", tmp_path / "f.py"):
        with pytest.raises(PoolError, match="^checkout_dir$"):
            P.attributes(bad)


# ── the pool file ─────────────────────────────────────────────────────────────────────────────
def repo(rid: str, source: str = "public", licence: str = "MIT", loc: Any = 100, **attrs: object):
    size = P.size_class_of(loc) if isinstance(loc, int) else "small"
    base = {"loc": loc, "size_class": size, "language_group": "python", "structure": "single"}
    base.update(attrs)
    return {"id": rid, "source": source, "licence": licence, "attrs": base}


QUERY = "is:public test query"


def test_write_pool_writes_canonical_json_and_returns_the_hash_of_the_bytes(tmp_path):
    path = tmp_path / "pool.json"
    repos = [repo("zeta/z"), repo("alpha/a", source="fibtec", licence="proprietary", loc=60_000)]
    digest = P.write_pool(path, QUERY, date(2026, 12, 6), repos)
    raw = path.read_bytes()
    assert digest == hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8")
    assert text.endswith("}\n") and not text.endswith("\n\n") and "\r" not in text
    assert text.splitlines()[1].startswith('  "query"')              # 2-space indent, keys sorted
    data = json.loads(text)
    assert list(data) == ["query", "repos", "version"] and data["version"] == 1
    assert [r["id"] for r in data["repos"]] == ["alpha/a", "zeta/z"]
    assert data["query"] == {
        "text": QUERY, "date": "2026-12-06", "sha256": hashlib.sha256(QUERY.encode()).hexdigest(),
    }
    assert data["repos"][0] == {
        "id": "alpha/a", "licence": "proprietary", "source": "fibtec",
        "attrs": {
            "language_group": "python", "loc": 60_000, "size_class": "large", "structure": "single",
        },
    }
    assert text == json.dumps(data, indent=2, sort_keys=True) + "\n"


def test_the_hash_is_the_same_for_any_order_and_any_second_write(tmp_path):
    repos = [repo(f"o/r{i}", loc=100 * i) for i in range(6)]
    first = P.write_pool(tmp_path / "one.json", QUERY, "2026-12-06", repos)
    second = P.write_pool(tmp_path / "two.json", QUERY, date(2026, 12, 6), list(reversed(repos)))
    assert first == second
    assert (tmp_path / "one.json").read_bytes() == (tmp_path / "two.json").read_bytes()
    again = P.write_pool(tmp_path / "one.json", QUERY, "2026-12-06", repos)
    assert again == first                                       # rewriting changes nothing


def test_the_hash_changes_with_the_query_the_date_or_a_repository(tmp_path):
    base = P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [repo("o/a")])
    assert P.write_pool(tmp_path / "p.json", QUERY + " x", "2026-12-06", [repo("o/a")]) != base
    assert P.write_pool(tmp_path / "p.json", QUERY, "2026-12-07", [repo("o/a")]) != base
    assert P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [repo("o/a", loc=101)]) != base


def test_the_parsed_file_hashes_to_the_same_value(tmp_path):
    digest = P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [repo("o/b"), repo("o/a")])
    parsed = json.loads((tmp_path / "p.json").read_text())
    assert P.pool_sha256(parsed) == digest
    parsed["repos"].reverse()                                   # an unsorted copy hashes the same
    assert P.pool_sha256(parsed) == digest
    assert P.pool_bytes(parsed) == (tmp_path / "p.json").read_bytes()


def test_the_callers_repositories_are_not_changed(tmp_path):
    repos = [repo("o/b"), repo("o/a")]
    before = copy.deepcopy(repos)
    P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", repos)
    assert repos == before


@pytest.mark.parametrize(
    ("bad", "word"),
    [
        (repo("o/a", source="private"), "repo.source"),
        (repo("o/a", licence="GPL-3.0"), "repo.licence"),            # public: the listed ones only
        (repo("o/a", licence=""), "repo.licence"),
        (repo("bad id"), "repo.id"),
        (repo(""), "repo.id"),
        ({**repo("o/a"), "extra": 1}, "repo"),
        ({"id": "o/a"}, "repo"),
        ("o/a", "repo"),
        (repo("o/a", size_class="large"), "repo.attrs.size_class"),     # loc 100 is small
        (repo("o/a", language_group="rust"), "repo.attrs.language_group"),
        (repo("o/a", structure="monorepo"), "repo.attrs.structure"),
        (repo("o/a", loc=-1), "repo.attrs.loc"),
        (repo("o/a", loc=True), "repo.attrs.loc"),
        (repo("o/a", loc="100"), "repo.attrs.loc"),
    ],
)
def test_a_malformed_repository_is_refused_with_a_fixed_word(tmp_path, bad, word):
    with pytest.raises(PoolError, match=f"^{word}$"):
        P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [bad])
    assert not (tmp_path / "p.json").exists()


def test_a_fibtec_repository_needs_a_named_licence_but_not_a_listed_one(tmp_path):
    named = repo("fibtec-x", source="fibtec", licence="proprietary")
    P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [named])
    unnamed = repo("fibtec-x", source="fibtec", licence="")
    with pytest.raises(PoolError, match="^repo.licence$"):
        P.write_pool(tmp_path / "q.json", QUERY, "2026-12-06", [unnamed])


def test_a_duplicate_id_and_a_bad_query_or_date_are_refused(tmp_path):
    with pytest.raises(PoolError, match="^repo.id$"):
        P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [repo("o/a"), repo("o/a")])
    with pytest.raises(PoolError, match="^query.text$"):
        P.write_pool(tmp_path / "p.json", "  ", "2026-12-06", [])
    for bad_date in ("2026-13-01", "6 December 2026", "20261206", 20261206, None):
        with pytest.raises(PoolError, match="^query.date$"):
            P.write_pool(tmp_path / "p.json", QUERY, bad_date, [])      # type: ignore[arg-type]
    assert not (tmp_path / "p.json").exists()


def test_check_pool_catches_a_hand_edited_document(tmp_path):
    P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [repo("o/a")])
    good = json.loads((tmp_path / "p.json").read_text())
    P.check_pool(good)
    edited = copy.deepcopy(good)
    edited["query"]["text"] = "another query"
    with pytest.raises(PoolError, match="^query.sha256$"):
        P.check_pool(edited)
    edited = copy.deepcopy(good)
    edited["version"] = 2
    with pytest.raises(PoolError, match="^pool.version$"):
        P.check_pool(edited)
    edited = copy.deepcopy(good)
    edited["repos"].append(copy.deepcopy(edited["repos"][0]))
    with pytest.raises(PoolError, match="^repo.id$"):
        P.check_pool(edited)
    with pytest.raises(PoolError, match="^pool$"):
        P.check_pool({"version": 1})


def test_an_empty_pool_is_a_valid_file(tmp_path):
    digest = P.write_pool(tmp_path / "p.json", QUERY, "2026-12-06", [])
    assert json.loads((tmp_path / "p.json").read_text())["repos"] == []
    assert digest == hashlib.sha256((tmp_path / "p.json").read_bytes()).hexdigest()


def test_attributes_feed_straight_into_the_pool(tmp_path):
    checkout = tmp_path / "checkout"
    put(checkout, "src/a.py", 30)
    attrs = P.attributes(checkout)
    entry = {"id": "owner/name", "source": "public", "licence": "MIT", "attrs": attrs}
    digest = P.write_pool(tmp_path / "p.json", P.public_query(TODAY), TODAY, [entry])
    assert len(digest) == 64
    data = json.loads((tmp_path / "p.json").read_text())
    assert data["repos"][0]["attrs"]["loc"] == 30

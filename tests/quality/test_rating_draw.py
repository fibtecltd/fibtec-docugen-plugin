"""The seeded draw of the rating sessions: the quotas are met when the pool allows, a shortfall is
written down (never hidden, never a failure) when it does not, one session per repository is
preferred, a repository is on one side only, and the same pool and seed give the same bytes. Every
pool here is synthetic, built in the test."""

from __future__ import annotations

import json
import random
from collections import Counter
from collections.abc import Mapping
from typing import Any

import pytest

from docugen.quality.rating import draw as D
from docugen.quality.rating import pool as P

LOC = {"small": 1_000, "medium": 10_000, "large": 100_000, "xlarge": 600_000}
Spec = Mapping[tuple[str, str, str], int]


def make_pool(spec: Spec) -> dict[str, Any]:
    """A pool with ``n`` repositories for each (size, language group, structure) in ``spec``."""
    repos = []
    for (size, lang, struct), n in sorted(spec.items()):
        for i in range(n):
            attrs = {
                "loc": LOC[size], "size_class": size, "language_group": lang, "structure": struct,
            }
            rid = f"{size}-{lang}-{struct}-{i:02d}"
            repos.append({"id": rid, "source": "public", "licence": "MIT", "attrs": attrs})
    return P.pool_document("synthetic query", "2026-12-06", repos)


def rich_spec() -> dict[tuple[str, str, str], int]:
    """100 repositories: every size, language group and structure is plentiful except xlarge."""
    spec: dict[tuple[str, str, str], int] = {}
    for lang in P.LANGUAGE_GROUPS:
        for struct in P.STRUCTURES:
            spec[("small", lang, struct)] = 5
            spec[("medium", lang, struct)] = 2
            spec[("large", lang, struct)] = 1
    spec[("xlarge", "python", "single")] = 2
    spec[("xlarge", "ts_js", "multi")] = 2
    return spec


def sides(split: Mapping[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"calibration": [], "held_out": []}
    for row in split["sessions"]:
        out[row["side"]].append(row["repo"])
    return out


def counts(pool: Mapping[str, Any], repos: list[str], field: str) -> Counter[str]:
    attrs = {r["id"]: r["attrs"] for r in pool["repos"]}
    return Counter(attrs[r][field] for r in repos)


def split_bytes(split: Mapping[str, Any]) -> bytes:
    return P.canonical_json(split)


# ── the quotas, when the pool allows them ─────────────────────────────────────────────────────
def test_a_rich_pool_meets_every_quota_on_both_sides():
    pool = make_pool(rich_spec())
    split = D.draw(pool, seed=20261206)
    assert split["shortfalls"] == []
    held, cal = sides(split)["held_out"], sides(split)["calibration"]
    assert len(held) == 40 and len(cal) == 20

    size = counts(pool, held, "size_class")
    assert (size["small"] >= 20 and size["medium"] >= 10 and size["large"] >= 4
            and size["xlarge"] <= 2)
    for field in ("language_group", "structure"):
        assert all(n >= 6 for n in counts(pool, held, field).values())       # 15% of 40
        everything = [r["id"] for r in pool["repos"]]
        assert set(counts(pool, held, field)) == set(counts(pool, everything, field))

    size = counts(pool, cal, "size_class")
    assert (size["small"] >= 10 and size["medium"] >= 5 and size["large"] >= 2
            and size["xlarge"] <= 1)
    for field in ("language_group", "structure"):
        assert all(n >= 3 for n in counts(pool, cal, field).values())        # 15% of 20


def test_the_shape_of_the_split_and_the_session_ids():
    pool = make_pool(rich_spec())
    split = D.draw(pool, seed=7)
    assert list(split) == ["version", "seed", "pool_sha256", "sessions", "shortfalls"]
    assert split["version"] == 1 and split["seed"] == 7
    assert split["pool_sha256"] == P.pool_sha256(pool)
    rows = split["sessions"]
    assert [r["session"] for r in rows] == [f"s{i:03d}" for i in range(1, 61)]
    assert all(set(r) == {"session", "repo", "side"} for r in rows)
    # calibration is run first
    assert [r["side"] for r in rows] == ["calibration"] * 20 + ["held_out"] * 40
    for side in ("calibration", "held_out"):
        repos = [r["repo"] for r in rows if r["side"] == side]
        assert repos == sorted(repos)


def test_the_split_is_committed_with_the_hash_of_the_pool_file(tmp_path):
    repos = [{"id": f"o/r{i:03d}", "source": "public", "licence": "MIT",
              "attrs": {"loc": 100 * i, "size_class": P.size_class_of(100 * i),
                        "language_group": "python", "structure": "single"}} for i in range(80)]
    digest = P.write_pool(tmp_path / "pool.json", "q", "2026-12-06", repos)
    parsed = json.loads((tmp_path / "pool.json").read_text())
    assert D.draw(parsed, 1)["pool_sha256"] == digest


def test_no_repository_is_on_both_sides_and_one_session_each_is_preferred():
    pool = make_pool(rich_spec())
    split = D.draw(pool, seed=3)
    s = sides(split)
    assert not set(s["calibration"]) & set(s["held_out"])
    assert max(Counter(r["repo"] for r in split["sessions"]).values()) == 1
    assert len(set(s["held_out"])) == 40 and len(set(s["calibration"])) == 20


def test_small_is_preferred_and_a_quarter_medium_is_not_exceeded():
    # one language and structure, so the only thing deciding between sizes is the preference
    pool = make_pool({("small", "python", "single"): 200, ("medium", "python", "single"): 200,
                      ("large", "python", "single"): 10})
    split = D.draw(pool, seed=1)
    held = sides(split)["held_out"]
    size = counts(pool, held, "size_class")
    # quotas 20, 10 and 4; the 6 slots left go to small
    assert (size["small"], size["medium"], size["large"]) == (26, 10, 4)
    cal = counts(pool, sides(split)["calibration"], "size_class")
    assert (cal["small"], cal["medium"], cal["large"]) == (13, 5, 2)
    assert split["shortfalls"] == []


def test_attribute_quotas_are_met_by_the_same_picks_where_they_can_be():
    # the scarce group lives only in medium repositories: the two quotas share their picks
    spec = {("small", "python", "single"): 60, ("medium", "python", "single"): 10,
            ("medium", "ts_js", "single"): 6, ("large", "python", "single"): 8}
    pool = make_pool(spec)
    held = sides(D.draw(pool, seed=5))["held_out"]
    assert counts(pool, held, "language_group")["ts_js"] == 6
    assert counts(pool, held, "size_class")["medium"] == 10


# ── a quota the pool can not give is written down, not hidden, and the draw goes on ───────────
def test_a_pool_with_no_large_repositories_names_the_shortfall_and_still_gives_60_sessions():
    spec = {k: n for k, n in rich_spec().items() if k[0] != "large"}
    pool = make_pool(spec)
    split = D.draw(pool, seed=11)
    assert "held_out:large" in split["shortfalls"] and "calibration:large" in split["shortfalls"]
    assert len(split["sessions"]) == 60
    assert not counts(pool, [r["repo"] for r in split["sessions"]], "size_class")["large"]
    other = [w for w in split["shortfalls"] if not w.endswith(":large")]
    assert other == []                                  # only what is missing is reported


def test_a_pool_with_one_size_names_every_size_quota_it_can_not_meet():
    pool = make_pool({("small", g, s): 5 for g in P.LANGUAGE_GROUPS for s in P.STRUCTURES})
    split = D.draw(pool, seed=2)
    assert len(split["sessions"]) == 60 and len({r["repo"] for r in split["sessions"]}) == 60
    assert split["shortfalls"] == [
        "calibration:large", "calibration:medium", "held_out:large", "held_out:medium",
    ]


def test_the_extra_large_limit_holds_even_when_a_quota_needs_them():
    spec = {("small", "python", "single"): 80, ("xlarge", "python", "docs"): 30}
    pool = make_pool(spec)
    split = D.draw(pool, seed=4)
    s = sides(split)
    assert counts(pool, s["held_out"], "size_class")["xlarge"] <= 2
    assert counts(pool, s["calibration"], "size_class")["xlarge"] <= 1
    assert "held_out:struct_docs" in split["shortfalls"]          # it would need 6 xlarge sessions
    assert len(split["sessions"]) == 60


def test_a_language_group_with_three_repositories_reaches_its_quota_by_second_sessions():
    spec = {k: n for k, n in rich_spec().items() if k[1] != "ts_js"}
    for struct in ("single", "multi", "docs"):
        spec[("small", "ts_js", struct)] = 1
    pool = make_pool(spec)
    split = D.draw(pool, seed=8)
    held = sides(split)["held_out"]
    assert counts(pool, held, "language_group")["ts_js"] == 6
    assert "held_out:lang_ts_js" not in split["shortfalls"]
    assert max(Counter(held).values()) == 2


def test_a_language_group_with_two_repositories_is_a_shortfall_and_with_one_it_is_no_quota():
    spec = {k: n for k, n in rich_spec().items() if k[1] != "ts_js"}
    two = make_pool({**spec, ("small", "ts_js", "single"): 1, ("small", "ts_js", "multi"): 1})
    split = D.draw(two, seed=8)
    assert "held_out:lang_ts_js" in split["shortfalls"]             # 2 sessions each: 4 of the 6
    held = sides(split)["held_out"]
    assert counts(two, held, "language_group")["ts_js"] == 4
    one = make_pool({**spec, ("small", "ts_js", "single"): 1})
    split = D.draw(one, seed=8)
    assert not [w for w in split["shortfalls"] if "ts_js" in w]


@pytest.mark.parametrize(("large_repos", "short"), [(3, False), (2, False), (1, True)])
def test_a_short_quota_gets_second_sessions_but_most_repositories_stay_distinct(large_repos, short):
    spec = {k: n for k, n in rich_spec().items() if k[0] != "large"}
    spec[("large", "python", "single")] = large_repos
    pool = make_pool(spec)
    split = D.draw(pool, seed=12)
    held = sides(split)["held_out"]
    assert counts(pool, held, "size_class")["large"] == min(4, 2 * large_repos)
    assert ("held_out:large" in split["shortfalls"]) is short
    seconds = min(4, 2 * large_repos) - large_repos          # a second session only where needed
    assert len(set(held)) == 40 - seconds


def test_second_sessions_for_quotas_stop_at_the_limit_that_keeps_30_distinct_repositories():
    spec = {
        ("small", "python", "single"): 30, ("small", "other", "single"): 30,
        ("small", "ts_js", "single"): 3,           # 3 second sessions to reach 6
        ("small", "python", "multi"): 3,           # 3
        ("small", "python", "infra"): 3,           # 3
        ("small", "python", "docs"): 3,            # 3: 12 in all, and only 10 are allowed
    }
    pool = make_pool(spec)
    split = D.draw(pool, seed=14)
    held = sides(split)["held_out"]
    assert len(held) == 40 and len(set(held)) == 30 and max(Counter(held).values()) == 2
    structure = counts(pool, held, "structure")
    assert structure["infra"] == 6 and structure["docs"] == 4     # the last quota in order is short
    assert "held_out:struct_docs" in split["shortfalls"]
    assert "held_out:struct_infra" not in split["shortfalls"]


def test_the_greedy_prefers_helping_more_unmet_quotas_to_being_less_represented():
    def attrs(lang: str, struct: str) -> dict[str, Any]:
        return {"loc": 1_000, "size_class": "small", "language_group": lang, "structure": struct}

    side = D._Side("held_out", 40, {"a": attrs("python", "docs"), "b": attrs("ts_js", "single")},
                   {"a": 0.1, "b": 0.9})
    side.requirements = [
        D.Requirement("lang_python", "language_group", "python", 6),
        D.Requirement("lang_ts_js", "language_group", "ts_js", 6),
        D.Requirement("struct_docs", "structure", "docs", 6),
        D.Requirement("struct_single", "structure", "single", 6),
    ]
    side.counts["language_group"].update({"python": 7, "ts_js": 5})     # python met, ts_js not
    side.counts["structure"].update({"docs": 1, "single": 4})           # neither structure met
    # a helps 1 unmet quota (docs) and is the less represented overall (7 + 1 < 5 + 4); b helps 2
    assert side.best(["a", "b"]) == "b"


def test_one_session_per_repository_is_given_up_only_when_the_pool_is_too_small():
    pool = make_pool({("small", g, s): 4 for g in P.LANGUAGE_GROUPS for s in P.STRUCTURES})   # 48
    split = D.draw(pool, seed=6)
    per_repo = Counter(r["repo"] for r in split["sessions"])
    s = sides(split)
    assert max(per_repo.values()) == 2                              # the cap
    assert not set(s["calibration"]) & set(s["held_out"])
    assert len(set(s["held_out"])) == 40                       # held-out takes 40 distinct first
    assert len(s["held_out"]) == 40
    assert len(s["calibration"]) == 16 and len(set(s["calibration"])) == 8      # 8 left, each twice
    assert {"calibration:sessions", "calibration:distinct_repos"} <= set(split["shortfalls"])


def test_a_tiny_pool_is_capped_at_two_sessions_a_repository_and_says_so():
    pool = make_pool({("small", "python", "single"): 25})
    split = D.draw(pool, seed=9)
    per_repo = Counter(r["repo"] for r in split["sessions"])
    assert max(per_repo.values()) == 2 and len(split["sessions"]) == 40   # all held-out, none left
    assert len(set(sides(split)["held_out"])) == 25
    assert {"held_out:distinct_repos", "calibration:sessions", "calibration:distinct_repos"} <= set(
        split["shortfalls"]
    )
    assert "held_out:sessions" not in split["shortfalls"]


def test_a_pool_smaller_than_even_the_cap_allows_gives_fewer_sessions_and_says_so():
    pool = make_pool({("small", "python", "single"): 5})
    split = D.draw(pool, seed=9)
    assert len(split["sessions"]) == 10 and "held_out:sessions" in split["shortfalls"]


def test_an_empty_pool_does_not_fail():
    split = D.draw(P.pool_document("q", "2026-12-06", []), seed=1)
    assert split["sessions"] == []
    assert {"held_out:sessions", "calibration:sessions"} <= set(split["shortfalls"])
    assert set(split["shortfalls"]) <= D.SHORTFALL_WORDS


def test_shortfalls_are_fixed_words_sorted_and_without_repetition():
    pools = [
        make_pool({("small", "python", "single"): 25}),
        make_pool({k: n for k, n in rich_spec().items() if k[0] != "large"}),
        make_pool({("small", "python", "single"): 80, ("xlarge", "python", "docs"): 30}),
        P.pool_document("q", "2026-12-06", []),
    ]
    for pool in pools:
        words = D.draw(pool, seed=1)["shortfalls"]
        assert set(words) <= D.SHORTFALL_WORDS
        assert words == sorted(set(words))


# ── determinism ───────────────────────────────────────────────────────────────────────────────
def test_the_same_pool_and_seed_give_the_same_split_byte_for_byte():
    pool = make_pool(rich_spec())
    first = split_bytes(D.draw(pool, seed=20261206))
    assert split_bytes(D.draw(pool, seed=20261206)) == first
    assert split_bytes(D.draw(json.loads(json.dumps(pool)), seed=20261206)) == first


def test_the_order_of_the_repositories_in_the_pool_does_not_matter():
    pool = make_pool(rich_spec())
    shuffled = json.loads(json.dumps(pool))
    random.Random(0).shuffle(shuffled["repos"])
    assert shuffled["repos"] != pool["repos"]
    assert split_bytes(D.draw(shuffled, seed=5)) == split_bytes(D.draw(pool, seed=5))


def test_another_seed_gives_another_split():
    pool = make_pool(rich_spec())
    a, b = D.draw(pool, seed=1), D.draw(pool, seed=2)
    assert sides(a)["held_out"] != sides(b)["held_out"]
    assert a["seed"] == 1 and b["seed"] == 2 and a["pool_sha256"] == b["pool_sha256"]


def test_a_different_pool_gives_a_different_hash_in_the_split():
    one = make_pool(rich_spec())
    two = make_pool({**rich_spec(), ("small", "python", "single"): 6})
    assert D.draw(one, 1)["pool_sha256"] != D.draw(two, 1)["pool_sha256"]


def test_the_draw_does_not_change_its_input_or_use_the_global_generator():
    pool = make_pool(rich_spec())
    before = json.dumps(pool, sort_keys=True)
    random.seed(1234)
    state = random.getstate()
    D.draw(pool, seed=1)
    assert json.dumps(pool, sort_keys=True) == before and random.getstate() == state


# ── sizes and arguments ───────────────────────────────────────────────────────────────────────
def test_other_side_sizes_are_scaled_from_the_protocol_numbers():
    pool = make_pool(rich_spec())
    split = D.draw(pool, seed=3, calibration=0, held_out=10)
    rows = split["sessions"]
    assert len(rows) == 10 and {r["side"] for r in rows} == {"held_out"}
    size = counts(pool, [r["repo"] for r in rows], "size_class")
    assert size["small"] >= 5 and size["xlarge"] == 0
    assert D.draw(pool, seed=3, calibration=0, held_out=0)["sessions"] == []


@pytest.mark.parametrize("seed", [-1, 1.5, "7", None, True])
def test_a_seed_must_be_a_non_negative_integer(seed):
    with pytest.raises(D.DrawError, match="^seed$"):
        D.draw(make_pool(rich_spec()), seed=seed)       # type: ignore[arg-type]


@pytest.mark.parametrize("kw", [{"calibration": -1}, {"held_out": 2.5}, {"held_out": None}])
def test_a_side_size_must_be_a_non_negative_integer(kw):
    with pytest.raises(D.DrawError, match="^size$"):
        D.draw(make_pool(rich_spec()), seed=1, **kw)


def test_a_malformed_pool_is_refused_before_any_draw():
    pool = make_pool(rich_spec())
    pool["repos"][0]["attrs"]["size_class"] = "xlarge"
    with pytest.raises(P.PoolError, match="^repo.attrs.size_class$"):
        D.draw(pool, seed=1)
    with pytest.raises(P.PoolError):
        D.draw({"repos": []}, seed=1)


# ── the report ────────────────────────────────────────────────────────────────────────────────
def test_the_report_counts_each_side_by_size_language_and_structure():
    pool = make_pool(rich_spec())
    split = D.draw(pool, seed=20261206)
    rep = D.report(split, pool)
    assert list(rep) == ["calibration", "held_out"]
    for side, n in (("calibration", 20), ("held_out", 40)):
        block = rep[side]
        assert block["sessions"] == n and block["repos"] == n
        for key in ("size", "language", "structure"):
            assert sum(block[key].values()) == n
        assert list(block["size"]) == list(P.SIZE_CLASSES)
        assert list(block["language"]) == list(P.LANGUAGE_GROUPS)
        assert list(block["structure"]) == list(P.STRUCTURES)
        by_size = counts(pool, sides(split)[side], "size_class")
        assert block["size"] == {k: by_size[k] for k in P.SIZE_CLASSES}
    assert rep["held_out"]["size"]["large"] >= 4 and rep["held_out"]["size"]["small"] >= 20


def test_the_report_counts_zero_for_what_is_absent_and_a_repository_once_in_repos():
    pool = make_pool({("small", "python", "single"): 25})
    rep = D.report(D.draw(pool, seed=1), pool)
    assert rep["calibration"]["sessions"] == 0 and rep["calibration"]["size"]["small"] == 0
    assert rep["held_out"]["sessions"] == 40 and rep["held_out"]["repos"] == 25
    assert rep["held_out"]["language"] == {"python": 40, "ts_js": 0, "other": 0}


def test_the_report_refuses_a_split_from_another_pool():
    pool = make_pool(rich_spec())
    split = D.draw(pool, seed=1)
    other = make_pool({**rich_spec(), ("small", "python", "single"): 6})
    with pytest.raises(D.DrawError, match="^pool_sha256$"):
        D.report(split, other)
    bad = {**split, "sessions": [{"session": "s001", "repo": "nobody", "side": "held_out"}]}
    with pytest.raises(P.PoolError, match="^repo.id$"):
        D.report(bad, pool)
    row = {"session": "s001", "repo": pool["repos"][0]["id"], "side": "other"}
    bad = {**split, "sessions": [row]}
    with pytest.raises(D.DrawError, match="^side$"):
        D.report(bad, pool)


def test_no_repository_name_reaches_an_error_message():
    pool = make_pool(rich_spec())
    name = pool["repos"][0]["id"]
    pool["repos"][0]["attrs"]["loc"] = -5
    with pytest.raises(P.PoolError) as info:
        D.draw(pool, seed=1)
    assert name not in str(info.value)

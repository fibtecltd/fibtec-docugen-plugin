"""The public-repository list script (protocol section 2): strata and queries, the 1,000-result
split, the seeded pages, the wording scan, the token's handling and the rate limits. Every call
goes to a fake transport that plays GitHub from a table of synthetic repositories; there is no
network, no real token and no real repository, and no test sleeps (a fake clock does)."""

from __future__ import annotations

import ast
import base64
import hashlib
import http.client
import io
import json
import re
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from docugen.quality.rating import pool as P
from docugen.quality.rating import public_list as L
from docugen.quality.rating.public_list import ListError, Response

TOKEN = "dummy-token-for-tests-0123456789abcdef-NOTREAL"
TODAY = date(2026, 12, 6)
SINCE = date(2025, 12, 6)
SPDX = {"mit": "MIT", "apache-2.0": "Apache-2.0", "bsd-2-clause": "BSD-2-Clause",
        "bsd-3-clause": "BSD-3-Clause", "isc": "ISC"}
CLEAN_README = "# Project\n\nA small library. Install it with pip.\n"
CLEAN_LICENSE = "MIT License\n\nPermission is hereby granted, free of charge.\n"


# ── the fakes ─────────────────────────────────────────────────────────────────────────────────
class Clock:
    """A clock that only moves when somebody sleeps: no test waits for real."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def mk(n: int, *, language: str = "python", size: int = 100, key: str = "mit",
       prefix: str = "o", start: int = 0, day: int | None = None, **extra: Any) -> list[dict]:
    """``n`` synthetic repositories, pushed one a day round the year unless ``day`` fixes it."""
    out = []
    for i in range(start, start + n):
        offset = i % 366 if day is None else day
        out.append({
            "full_name": f"{prefix}{i:04d}/proj{i:04d}", "language": language, "size": size,
            "key": key, "pushed": SINCE + timedelta(days=offset), **extra,
        })
    return out


def file_payload(text: str, name: str) -> bytes:
    data = text.encode("utf-8")
    return json.dumps({
        "name": name, "path": name, "size": len(data), "type": "file", "encoding": "base64",
        "content": base64.encodebytes(data).decode("ascii"),
    }).encode("utf-8")


def size_ok(size: int, expr: str) -> bool:
    if expr.startswith(">="):
        return size >= int(expr[2:])
    low, high = expr.split("..")
    return int(low) <= size <= int(high)


class FakeGitHub:
    """GitHub's search, README and LICENSE answered from a table; every call is recorded.

    ``files`` maps (full_name, "readme" | "license") to a text (200), None (404) or a ready
    ``Response``. ``script`` is a list of responses handed out first, whatever is asked.
    """

    def __init__(self, repos: list[dict] | None = None, files: dict | None = None) -> None:
        self.repos = repos or []
        self.files = files or {}
        self.script: list[Response] = []
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, headers: Any) -> Response:
        self.calls.append((url, dict(headers)))
        if self.script:
            return self.script.pop(0)
        parts = urllib.parse.urlsplit(url)
        assert parts.scheme == "https" and parts.netloc == "api.github.com"
        if parts.path == "/search/repositories":
            return self._search(urllib.parse.parse_qs(parts.query))
        found = re.fullmatch(r"/repos/([^/]+)/([^/]+)/(readme|license)", parts.path)
        assert found, parts.path
        return self._file(f"{found[1]}/{found[2]}", found[3])

    def _search(self, qs: dict[str, list[str]]) -> Response:
        assert qs["sort"] == ["updated"] and qs["order"] == ["desc"] and qs["per_page"] == ["100"]
        page = int(qs["page"][0])
        spec = dict(term.split(":", 1) for term in qs["q"][0].split(" "))
        assert set(spec) == {"language", "size", "is", "archived", "fork", "pushed", "license"}
        assert (spec["is"], spec["archived"], spec["fork"]) == ("public", "false", "false")
        start, end = (date.fromisoformat(d) for d in spec["pushed"].split(".."))
        hits = [
            r for r in self.repos
            if r["language"] == spec["language"] and size_ok(r["size"], spec["size"])
            and r["key"] == spec["license"] and start <= r["pushed"] <= end
        ]
        hits.sort(key=lambda r: (r["pushed"], r["full_name"]), reverse=True)
        if page < 1 or page > 10:
            return Response(422, {}, b"{}")
        items = []
        for r in hits[(page - 1) * 100:page * 100]:
            item = {
                "full_name": r["full_name"], "private": False, "visibility": "public",
                "archived": False, "fork": False, "size": r["size"],
                "license": {"key": r["key"], "spdx_id": r.get("spdx", SPDX[r["key"]])},
                "pushed_at": f"{r['pushed'].isoformat()}T12:00:00Z",
            }
            item.update(r.get("item", {}))
            items.append(item)
        body = {"total_count": len(hits), "incomplete_results": False, "items": items}
        return Response(200, {}, json.dumps(body).encode("utf-8"))

    def _file(self, full_name: str, which: str) -> Response:
        default = CLEAN_README if which == "readme" else CLEAN_LICENSE
        entry = self.files.get((full_name, which), default)
        if entry is None:
            return Response(404, {}, b"{}")
        if isinstance(entry, Response):
            return entry
        name = "README.md" if which == "readme" else "LICENSE"
        return Response(200, {}, file_payload(entry, name))


def client_for(fake: FakeGitHub, clock: Clock | None = None, token: str = TOKEN) -> L.GitHubClient:
    clock = clock or Clock()
    return L.GitHubClient(fake, token, sleep=clock.sleep, clock=clock.time)


def run(repos: list[dict] | None = None, files: dict | None = None, *, seed: int = 1,
        per: int = 5, asserted: dict | None = None):
    clock = Clock()
    fake = FakeGitHub(repos, files)
    result = L.build(client_for(fake, clock), seed=seed, today=TODAY, per_stratum=per,
                     asserted=asserted)
    return result, fake, clock


def node(result: L.Result, stratum: str, **want: Any) -> list[dict]:
    return [n for n in result.manifest["queries"]
            if n["stratum"] == stratum and all(n[k] == v for k, v in want.items())]


# ── small pure helpers ────────────────────────────────────────────────────────────────────────
def test_the_generator_is_fixed_by_the_seed_and_by_every_part():
    first = L._rng(1, "python/small", "q").random()
    assert L._rng(1, "python/small", "q").random() == first
    assert len({first, L._rng(2, "python/small", "q").random(),
                L._rng(1, "python/medium", "q").random(), L._rng(1, "python/small", "r").random()}
               ) == 4


def test_the_query_is_the_stated_one_with_one_licence_and_no_or():
    q = L.build_query("c++", "10..999", "bsd-3-clause", SINCE, TODAY)
    assert q == ("language:c++ size:10..999 is:public archived:false fork:false "
                 "pushed:2025-12-06..2026-12-06 license:bsd-3-clause")
    assert " OR " not in q and "(" not in q


@pytest.mark.parametrize("accessible", [[10], [90, 10], [333, 333, 334], [1, 1, 1, 997], [0, 5]])
@pytest.mark.parametrize("want", [1, 7, 50, 1000])
def test_quotas_are_whole_shares_that_never_exceed_a_part(accessible, want):
    for seed in range(20):
        shares = L.quotas(L._rng(seed, "s", "quota"), accessible, want)
        assert sum(shares) == min(want, sum(accessible))
        assert all(0 <= s <= a for s, a in zip(shares, accessible, strict=True))
        floors = [min(want, sum(accessible)) * a // sum(accessible) for a in accessible]
        assert all(s >= f for s, f in zip(shares, floors, strict=True))


def test_quotas_of_nothing_are_zero_and_the_same_seed_gives_the_same_shares():
    assert L.quotas(L._rng(1, "s"), [0, 0], 5) == [0, 0]
    assert L.quotas(L._rng(1, "s"), [], 5) == []
    assert L.quotas(L._rng(3, "s"), [17, 23, 31], 10) == L.quotas(L._rng(3, "s"), [17, 23, 31], 10)


def test_a_search_item_becomes_a_filter_public_candidate_with_exactly_seven_fields():
    item = {"full_name": "own-er/na.me_1", "visibility": "public", "archived": False,
            "fork": False, "license": {"spdx_id": "MIT"}, "pushed_at": "2026-11-01T00:00:00Z",
            "html_url": "https://evil.example/", "extra": 1}
    cand = L.candidate_from_item(item)
    assert cand == {"id": "own-er/na.me_1", "public": True, "archived": False, "fork": False,
                    "licence": "MIT", "pushed_at": "2026-11-01T00:00:00Z", "ai_notice": False}
    kept, rejected = P.filter_public([cand], TODAY)
    assert len(kept) == 1 and rejected == []


def test_missing_or_odd_fields_are_passed_on_for_filter_public_to_call_malformed():
    cand = L.candidate_from_item({"full_name": "a/b", "private": False})
    assert cand is not None and cand["archived"] is None and cand["public"] is True
    assert cand["licence"] is None and cand["pushed_at"] is None
    _, rejected = P.filter_public([cand], TODAY)
    assert rejected == [("a/b", "malformed")]
    assert L.candidate_from_item({"full_name": "a/b", "private": True})["public"] is False
    assert L.candidate_from_item({"full_name": "a/b"})["public"] is False


@pytest.mark.parametrize(
    "bad",
    ["a/..", "../x", "evil.example/../x", "a b/c", "a/b/c", "", 5, None, "-a/b", "a/", "/b",
     "a/b?x=1", "a/b#frag", "a@evil/b", "a/b\n", "a" * 40 + "/b"],
)
def test_an_id_that_could_not_be_put_in_a_url_is_dropped(bad):
    assert L.split_id(bad) is None
    assert L.candidate_from_item({"full_name": bad}) is None


def test_ids_that_are_safe_are_kept():
    assert L.split_id("owner/.github") == ("owner", ".github")
    assert L.split_id("a-b/c.d_e") == ("a-b", "c.d_e")


# ── the wording scan ──────────────────────────────────────────────────────────────────────────
POSITIVE = [
    ("not_used_to_train", "This code must not be used to train models."),
    ("not_used_to_train", "Not to be used for training."),
    ("not_used_to_train", "**Not** to be used for AI training."),
    ("no_ai_training", "No AI training allowed."),
    ("no_ai_training", "no_machine_learning_training"),
    ("may_not_be_used_for_ai", "This work may not be used by any machine learning system."),
    ("may_not_be_used_for_ai", "Content cannot be used for LLM pre-training."),
    ("prohibits_ai", "We prohibit the use of this repository by any LLM."),
    ("ai_prohibited", "Use by generative AI tools is prohibited."),
    ("tdm_reservation", "TDM reservation: all rights reserved."),
    ("tdm_reservation", "Text and data mining of this work is not permitted."),
    ("opt_out_of_ai", "The authors opt out of AI training."),
    ("ai_contributions_not_accepted", "AI-generated contributions are not accepted."),
    ("rejects_ai_contributions", "We do not accept AI-generated code."),
    ("noai_marker", '<meta name="robots" content="noai, noimageai">'),
    ("scraping_for_ai", "Do not scrape this site for AI datasets."),
    ("training_not_permitted", "Use for model training is not permitted."),
]
NEGATIVE = [
    CLEAN_README,
    'Permission is hereby granted, free of charge, to any person obtaining a copy of this '
    'software, to deal in the Software without restriction, including without limitation the '
    'rights to use, copy, modify, merge, publish, distribute. THE SOFTWARE IS PROVIDED "AS IS", '
    'WITHOUT WARRANTY OF ANY KIND, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF '
    'MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.',
    "Neither the name of the copyright holder nor the names of its contributors may be used to "
    "endorse or promote products derived from this software without specific prior written "
    "permission. Redistributions of source code must retain the above copyright notice.",
    "Unless required by applicable law, you may not use this file except in compliance with the "
    "License. You may obtain a copy of the License at http://www.apache.org/licenses/LICENSE-2.0",
    "Train the model with `python train.py`. Models are trained on a public dataset. "
    "This is an AI-powered assistant for code review. There is no training data included.",
]


@pytest.mark.parametrize(("name", "text"), POSITIVE)
def test_each_pattern_finds_its_wording(name, text):
    assert name in {hit["pattern"] for hit in L.scan_text(text)}


@pytest.mark.parametrize("text", NEGATIVE)
def test_ordinary_readme_and_licence_text_is_not_flagged(text):
    assert L.scan_text(text) == []


def test_every_pattern_is_named_once_and_has_a_positive_example():
    names = [n for n, _ in L.WORDING_PATTERNS]
    assert len(names) == len(set(names))
    assert set(names) == {n for n, _ in POSITIVE}


def has_nested_quantifier(pattern: str) -> bool:
    """True if a group that holds a quantifier is itself quantified (the shape of ``(a+)+``)."""
    stack: list[bool] = []
    i, in_class = 0, False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
        elif ch == "(":
            stack.append(False)
            if pattern.startswith("(?", i):
                i += 2                            # the "?" of "(?:" is not a quantifier
        elif ch == ")":
            inner = stack.pop()
            nxt = pattern[i + 1:i + 2]
            if nxt and nxt in "*+?{":
                if inner:
                    return True
                if stack:
                    stack[-1] = True
            elif inner and stack:
                stack[-1] = True
        elif ch in "*+?{" and stack:
            stack[-1] = True
        i += 1
    return False


@pytest.mark.parametrize("bad", ["(a+)+", "(a|b*)*", "(?:x{1,3})+", "((a)+)?", "(a*)?b"])
def test_the_checker_sees_nested_quantifiers(bad):
    assert has_nested_quantifier(bad)


GOOD = ["(?:a|b)+", "(?:to be |be )?x", "a.{0,50}b", "[(+*]+x", r"\(a+\)+"]


@pytest.mark.parametrize("good", GOOD)
def test_the_checker_passes_plain_patterns(good):
    assert not has_nested_quantifier(good)


@pytest.mark.parametrize(("name", "regex"), L.WORDING_PATTERNS)
def test_no_pattern_has_a_nested_quantifier_or_an_open_gap(name, regex):
    assert not has_nested_quantifier(regex)
    assert ".*" not in regex and ".+" not in regex      # every gap is bounded: .{0,N}


def test_the_pattern_list_has_a_hash_in_the_module():
    text = "\n".join(f"{n}\t{r}" for n, r in L.WORDING_PATTERNS)
    assert L.PATTERNS_SHA256 == hashlib.sha256(text.encode()).hexdigest()


def test_a_phrase_wrapped_over_two_lines_is_found_at_the_line_it_starts():
    hits = L.scan_text("Intro.\n\nThese files are not\nto be used for training.\n")
    assert hits and hits[0]["line"] == 3


def test_line_numbers_count_every_kind_of_line_break_and_blank_lines():
    text = "a\r\nb\rc\n\n   \nDo not use this for AI training, not used for training."
    hits = L.scan_text(text)
    assert hits and {h["line"] for h in hits} == {6}


def test_the_snippet_is_short_one_line_and_free_of_controls_and_secrets():
    long_run = "A" * 40
    text = "x " * 200 + "\x1b[31m not used for training \x1b[0m\x00 " + long_run + " " + "y " * 200
    hits = L.scan_text(text)
    assert hits
    for hit in hits:
        snippet = hit["snippet"]
        assert len(snippet) <= L.SNIPPET_CHARS
        assert "\n" not in snippet and "\x1b" not in snippet and "\x00" not in snippet
        assert long_run not in snippet
    assert any("not used for training" in h["snippet"] for h in hits)


def test_a_scrub_function_removes_what_it_knows():
    hits = L.scan_text("not used for training tok-123", lambda s: s.replace("tok-123", "[x]"))
    assert hits and "tok-123" not in hits[0]["snippet"] and "[x]" in hits[0]["snippet"]


def test_the_hits_of_one_file_are_capped():
    hits = L.scan_text("no AI training\n" * 50)
    assert len(hits) == L.MAX_HITS_PER_FILE


BAIT = {
    "one huge line": "a" * 250_000,
    "nested quantifier bait": "a" * 5_000 + "!" + " (a+)+$ " * 30_000,
    "may not be used, no AI term": "may not be used " * 15_000,
    "not used, no train": "not used " * 28_000,
    "train, never is/are": "train " * 40_000,
    "ai, never is/are": "ai " * 80_000,
    "no ai": "no ai " * 40_000,
    "tdm": "tdm " * 60_000,
    "many short lines": "x\n" * 120_000,
    "phrase after a huge line": "a" * 200_000 + "\nNot to be used for training.\n",
}


@pytest.mark.parametrize("name", list(BAIT))
def test_hostile_text_is_scanned_in_bounded_time(name):
    text = BAIT[name]
    assert len(text) <= L.MAX_TEXT_BYTES
    began = time.perf_counter()
    hits = L.scan_text(text)
    assert time.perf_counter() - began < 5.0
    if name == "phrase after a huge line":
        assert hits and hits[0]["line"] == 2


# ── the token and the URL ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("env", [{}, {L.TOKEN_ENV: ""}, {L.TOKEN_ENV: "  \t"}])
def test_an_absent_or_empty_token_is_a_refusal_with_a_fixed_word(env):
    with pytest.raises(ListError) as caught:
        L.read_token(env)
    assert caught.value.word == "no_token" and str(caught.value) == "no_token"


@pytest.mark.parametrize("value", ["has space", "new\nline", "café", "a" * 600, "x\x00y"])
def test_a_token_that_could_not_be_a_header_value_is_refused_without_echo(value):
    with pytest.raises(ListError) as caught:
        L.read_token({L.TOKEN_ENV: value})
    assert str(caught.value) == "bad_token" and value not in str(caught.value)


def test_a_good_token_is_returned_trimmed_and_only_this_variable_is_read():
    assert L.read_token({L.TOKEN_ENV: f" {TOKEN}\n"}) == TOKEN
    with pytest.raises(ListError):
        L.read_token({"GITHUB_TOKEN": TOKEN, "GH_TOKEN": TOKEN})


def test_the_client_never_shows_its_token():
    client = client_for(FakeGitHub())
    assert TOKEN not in repr(client) and TOKEN not in str(client)
    assert client.scrub(f"a {TOKEN} b") == "a [redacted] b"


@pytest.mark.parametrize(
    "url",
    ["http://api.github.com/search/repositories", "https://evil.example/x",
     "https://api.github.com.evil.example/x", "https://api.github.com@evil.example/x",
     "https://evil.example@api.github.com/x", "https://api.github.com:8443/x",
     "ftp://api.github.com/x", "//api.github.com/x", "api.github.com/x",
     "https://api.github.com/x y",
     "https://api.github.com/x\r\nHost: evil", "https://api.github.com/é", "", None],
)
def test_any_other_host_scheme_or_shape_of_url_is_refused(url):
    with pytest.raises(ListError) as caught:
        L.check_api_url(url)  # type: ignore[arg-type]
    assert caught.value.word == "refused_url"
    fake = FakeGitHub()
    with pytest.raises(ListError):
        client_for(fake).get_json(url)  # type: ignore[arg-type]
    assert fake.calls == []                              # nothing was sent, token or no token


def test_the_api_url_is_accepted():
    L.check_api_url("https://api.github.com/search/repositories?q=a%3Ab&page=1")


# ── the client: statuses, limits, waits ───────────────────────────────────────────────────────
URL = f"{L.API_BASE}/repos/o/r/readme"
QUERY = L.build_query("python", "10..999", "mit", SINCE, TODAY)


def ok(body: dict | None = None, **headers: str) -> Response:
    return Response(200, headers, json.dumps(body if body is not None else {"a": 1}).encode())


def test_every_request_goes_to_the_api_host_with_the_bearer_token_and_nowhere_else():
    result, fake, _ = run(mk(8, language="python", size=100), per=3)
    assert fake.calls and result.candidates
    for url, headers in fake.calls:
        assert url.startswith("https://api.github.com/")
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in url
        assert all(TOKEN not in v for k, v in headers.items() if k != "Authorization")


def test_a_redirect_is_refused_and_not_followed():
    fake = FakeGitHub()
    fake.script = [Response(302, {"location": "https://evil.example/steal"}, b"")]
    with pytest.raises(ListError) as caught:
        client_for(fake).get_json(URL)
    assert caught.value.word == "redirect_refused"
    assert len(fake.calls) == 1
    for status in (301, 303, 307, 308):
        fake.script = [Response(status, {"location": "https://api.github.com/other"}, b"")]
        with pytest.raises(ListError, match="^redirect_refused$"):
            client_for(fake).get_json(URL)


@pytest.mark.parametrize(("status", "word"), [(401, "unauthorized"), (404, "not_found"),
                                              (422, "http_error"), (403, "http_error"),
                                              (451, "http_error"), (204, "http_error")])
def test_status_words(status, word):
    fake = FakeGitHub()
    fake.script = [Response(status, {}, b"{}")]
    with pytest.raises(ListError) as caught:
        client_for(fake).get_json(URL)
    assert caught.value.word == word
    assert len(fake.calls) == 1                  # a 403 with no limit header is not retried


def test_a_server_error_is_retried_a_bounded_number_of_times_then_a_word():
    fake, clock = FakeGitHub(), Clock()
    fake.script = [Response(503, {}, b"")] * 50
    with pytest.raises(ListError) as caught:
        client_for(fake, clock).get_json(URL)
    assert caught.value.word == "unavailable"
    assert len(fake.calls) == L.MAX_RETRIES + 1
    assert all(s <= 30 for s in clock.slept) and sum(clock.slept) <= L.MAX_TOTAL_WAIT_SECONDS


def test_a_server_error_that_clears_is_not_an_error():
    fake, clock = FakeGitHub(), Clock()
    fake.script = [Response(502, {}, b""), ok({"x": 1})]
    assert client_for(fake, clock).get_json(URL) == {"x": 1}
    assert clock.slept == [2.0]


def test_retry_after_is_honoured_with_the_injected_sleep():
    fake, clock = FakeGitHub(), Clock()
    fake.script = [Response(403, {"retry-after": "30"}, b"{}"), ok({"x": 1})]
    assert client_for(fake, clock).get_json(URL) == {"x": 1}
    assert clock.slept == [30.0] and len(fake.calls) == 2


@pytest.mark.parametrize("seconds", ["121", "500", "100000"])
def test_a_wait_longer_than_the_bound_is_a_refusal_not_a_sleep(seconds):
    fake, clock = FakeGitHub(), Clock()
    fake.script = [Response(429, {"retry-after": seconds}, b"{}")]
    with pytest.raises(ListError) as caught:
        client_for(fake, clock).get_json(URL)
    assert caught.value.word == "rate_limited" and clock.slept == []


def test_a_limit_that_never_clears_gives_up_after_the_retries():
    fake, clock = FakeGitHub(), Clock()
    fake.script = [Response(429, {}, b"{}")] * 50
    with pytest.raises(ListError, match="^rate_limited$"):
        client_for(fake, clock).get_json(URL)
    assert len(fake.calls) == L.MAX_RETRIES + 1
    assert max(clock.slept) <= L.MAX_WAIT_SECONDS


def test_the_total_of_all_waits_is_bounded():
    fake, clock = FakeGitHub(), Clock()
    client = client_for(fake, clock)
    spent = 0
    with pytest.raises(ListError, match="^rate_limited$"):
        for _ in range(100):
            fake.script = [Response(429, {"retry-after": "100"}, b"{}"), ok()]
            client.get_json(URL)
            spent = sum(clock.slept)
    assert spent <= L.MAX_TOTAL_WAIT_SECONDS


def test_an_exhausted_quota_waits_for_the_reset_and_a_far_reset_is_a_refusal():
    fake, clock = FakeGitHub(), Clock()
    client = client_for(fake, clock)
    soon = str(int(clock.now) + 20)
    fake.script = [ok(**{"x-ratelimit-remaining": "0", "x-ratelimit-reset": soon}), ok()]
    client.get_json(URL)
    client.get_json(URL)
    assert any(20 <= s <= 23 for s in clock.slept)
    far = str(int(clock.now) + 100_000)
    fake.script = [ok(**{"x-ratelimit-remaining": "0", "x-ratelimit-reset": far}), ok()]
    client.get_json(URL)
    before = len(fake.calls)
    with pytest.raises(ListError, match="^rate_limited$"):
        client.get_json(URL)
    assert len(fake.calls) == before                     # refused before asking again


def test_a_primary_limit_in_a_403_without_retry_after_waits_for_the_reset():
    fake, clock = FakeGitHub(), Clock()
    reset = str(int(clock.now) + 10)
    fake.script = [Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}, b"{}"),
                   ok({"y": 2})]
    assert client_for(fake, clock).get_json(URL) == {"y": 2}
    assert any(10 <= s <= 12 for s in clock.slept)


def test_search_requests_are_spaced_to_stay_under_thirty_a_minute():
    fake, clock = FakeGitHub(), Clock()
    client = client_for(fake, clock)
    for _ in range(4):
        client.search(QUERY, 1)
    assert clock.slept == [L.SEARCH_SPACING_SECONDS] * 3
    assert L.SEARCH_SPACING_SECONDS >= 2.0
    before = len(clock.slept)
    client.get_json(URL)                                 # a core request is not paced
    assert len(clock.slept) == before


def test_a_run_that_would_never_end_is_stopped(monkeypatch):
    monkeypatch.setattr(L, "MAX_SEARCH_REQUESTS", 3)
    client = client_for(FakeGitHub())
    for _ in range(3):
        client.search(QUERY, 1)
    with pytest.raises(ListError, match="^request_budget$"):
        client.search(QUERY, 1)


def test_bad_bodies_are_fixed_words():
    fake = FakeGitHub()
    for body in [b"not json", b"[1, 2]", b"\xff\xfe\x00", b"[" * 100_000]:
        fake.script = [Response(200, {}, body)]
        with pytest.raises(ListError, match="^bad_json$"):
            client_for(fake).get_json(URL)
    for body in [{"total_count": "5", "items": []}, {"total_count": True, "items": []},
                 {"total_count": -1, "items": []}, {"total_count": 1, "items": {}}, {}]:
        fake.script = [ok(body)]
        with pytest.raises(ListError, match="^bad_response$"):
            client_for(fake).search("q", 1)


def test_the_token_is_in_no_error_text_whatever_the_server_says():
    echo = TOKEN.encode()
    scripts = [
        [Response(302, {"location": f"https://evil.example/?t={TOKEN}"}, echo)],
        [Response(401, {}, echo)], [Response(200, {}, echo)],
        [Response(503, {}, echo)] * 10, [Response(429, {"retry-after": "9999"}, echo)],
        [Response(403, {}, echo)], [Response(200, {}, b"[" + echo)],
    ]
    for script in scripts:
        fake = FakeGitHub()
        fake.script = list(script)
        with pytest.raises(ListError) as caught:
            client_for(fake).get_json(URL)
        exc = caught.value
        text = str(exc) + repr(exc) + "".join(traceback.format_exception(exc))
        assert TOKEN not in text and exc.word in L.WORDS


def test_every_word_the_module_can_raise_is_in_the_vocabulary():
    tree = ast.parse(Path(L.__file__).read_text(encoding="utf-8"))
    words = {
        call.args[0].value for call in ast.walk(tree)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
        and call.func.id == "ListError" and call.args and isinstance(call.args[0], ast.Constant)
    }
    assert words and words <= set(L.WORDS)
    assert {"unauthorized", "not_found", "http_error"} <= set(L.WORDS)
    assert L._PER_FILE_WORDS <= set(L.WORDS)


# ── the real transport, with no network ───────────────────────────────────────────────────────
class Reply:
    def __init__(self, status: int, headers: Message, body: bytes) -> None:
        self.status, self.headers, self._body = status, headers, body

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self) -> Reply:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class Opener:
    def __init__(self, outcome: Any) -> None:
        self.outcome, self.requests, self.timeouts = outcome, [], []

    def open(self, request: urllib.request.Request, timeout: float | None = None) -> Any:
        self.requests.append(request)
        self.timeouts.append(timeout)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def patch_opener(monkeypatch, outcome: Any) -> tuple[Opener, list[Any]]:
    opener, handlers = Opener(outcome), []

    def build(*given: Any) -> Opener:
        handlers.extend(given)
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", build)
    return opener, handlers


def headers_of(**fields: str) -> Message:
    msg = Message()
    for key, value in fields.items():
        msg[key.replace("_", "-")] = value
    return msg


def test_the_transport_sends_a_get_with_the_headers_and_never_follows_a_redirect(monkeypatch):
    body = b'{"ok": true}'
    reply = Reply(200, headers_of(X_RateLimit_Remaining="9"), body)
    opener, handlers = patch_opener(monkeypatch, reply)
    got = L.UrllibTransport(timeout=7).get(URL, {"Authorization": f"Bearer {TOKEN}"})
    assert got == Response(200, {"x-ratelimit-remaining": "9"}, body)
    (request,) = opener.requests
    assert request.get_method() == "GET" and request.full_url == URL
    assert request.get_header("Authorization") == f"Bearer {TOKEN}" and opener.timeouts == [7]
    assert L._NoRedirect in handlers
    follow = L._NoRedirect().redirect_request(request, None, 302, "Found", {}, "https://evil/")
    assert follow is None


def test_the_transport_refuses_another_host_before_it_opens_anything(monkeypatch):
    opener, _ = patch_opener(monkeypatch, AssertionError("must not be reached"))
    for url in ("https://evil.example/x", "http://api.github.com/x"):
        with pytest.raises(ListError, match="^refused_url$"):
            L.UrllibTransport().get(url, {"Authorization": f"Bearer {TOKEN}"})
    assert opener.requests == []


def test_an_http_error_status_is_a_response_not_an_exception(monkeypatch):
    hdrs = headers_of(Retry_After="3")
    err = urllib.error.HTTPError(URL, 404, "Not Found", hdrs, io.BytesIO(b"{}"))
    patch_opener(monkeypatch, err)
    assert L.UrllibTransport().get(URL, {}) == Response(404, {"retry-after": "3"}, b"{}")


def test_a_redirect_through_the_real_opener_chain_is_returned_not_followed(monkeypatch):
    seen: list[str] = []

    class Answer(io.BytesIO):
        code, msg = 302, "Found"

        def info(self) -> Message:
            return headers_of(Location="https://evil.example/steal")

    class FakeHttps(urllib.request.HTTPSHandler):
        def https_open(self, req):  # type: ignore[no-untyped-def]
            seen.append(req.full_url)
            return Answer(b"")

    real = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda *h: real(*h, FakeHttps()))
    got = L.UrllibTransport().get(URL, {"Authorization": f"Bearer {TOKEN}"})
    assert got.status == 302 and seen == [URL]               # one request, to the API host only
    assert got.headers["location"] == "https://evil.example/steal"
    with pytest.raises(ListError, match="^redirect_refused$"):
        client_for(FakeGitHub()).__class__(
            type("T", (), {"get": lambda self, u, h: got})(), TOKEN
        ).get_json(URL)


def test_an_oversized_body_is_too_large(monkeypatch):
    patch_opener(monkeypatch, Reply(200, headers_of(), b"x" * (L.MAX_RESPONSE_BYTES + 1)))
    with pytest.raises(ListError, match="^too_large$"):
        L.UrllibTransport().get(URL, {})
    patch_opener(monkeypatch, Reply(200, headers_of(), b"x" * L.MAX_RESPONSE_BYTES))
    assert len(L.UrllibTransport().get(URL, {}).body) == L.MAX_RESPONSE_BYTES


@pytest.mark.parametrize(
    ("error", "word"),
    [
        (urllib.error.URLError("host secret.example refused"), "network"),
        (urllib.error.URLError(TimeoutError("slow")), "timeout"),
        (TimeoutError("slow"), "timeout"),
        (ConnectionResetError("reset by peer"), "network"),
        (http.client.IncompleteRead(b"x"), "network"),
        (ValueError("bad header value"), "network"),
    ],
)
def test_network_failures_are_fixed_words_with_no_message_and_no_chain(monkeypatch, error, word):
    patch_opener(monkeypatch, error)
    with pytest.raises(ListError) as caught:
        L.UrllibTransport().get(URL, {"Authorization": f"Bearer {TOKEN}"})
    exc = caught.value
    assert str(exc) == word and exc.__cause__ is None and exc.__suppress_context__
    assert TOKEN not in "".join(traceback.format_exception(exc))


# ── the strata and the queries ────────────────────────────────────────────────────────────────
def test_every_cell_is_one_query_per_licence_key_over_the_whole_year():
    result, _, _ = run()
    queries = result.manifest["queries"]
    languages = sum(len(ls) for _, ls in L.LANGUAGES)
    assert len(queries) == len(L.SIZE_BANDS) * languages * len(L.LICENCE_KEYS) == 200
    shape = re.compile(
        r"language:(\S+) size:(\S+) is:public archived:false fork:false "
        r"pushed:2025-12-06\.\.2026-12-06 license:(mit|apache-2\.0|bsd-2-clause|bsd-3-clause|isc)"
    )
    cells = set()
    for entry in queries:
        found = shape.fullmatch(entry["q"])
        assert found and " OR " not in entry["q"] and "(" not in entry["q"]
        cells.add(found.groups())
        assert entry["total_count"] == 0 and entry["split"] is False
    assert len(cells) == 200
    assert {c[0] for c in cells} == {
        "python", "typescript", "javascript", "go", "java", "rust", "ruby", "php", "c#", "c++"}
    assert {c[1] for c in cells} == {"10..999", "1000..9999", "10000..99999", ">=100000"}
    assert set(result.manifest["strata"]) == {
        f"{g}/{b}" for g in P.LANGUAGE_GROUPS for b in P.SIZE_CLASSES}


def test_the_languages_with_symbols_are_encoded_so_that_github_reads_them():
    repos = [
        *mk(6, language="c++", size=2_000, key="mit", prefix="cpp"),
        *mk(6, language="c#", size=20_000, key="apache-2.0", prefix="cs"),
    ]
    result, _, _ = run(repos, per=10)
    assert result.manifest["strata"]["other/medium"]["drawn"] == 6
    assert result.manifest["strata"]["other/large"]["drawn"] == 6


def test_a_stratum_draws_what_it_is_asked_for_from_the_right_band_and_language():
    repos = [
        *mk(60, language="python", size=500, key="mit", prefix="py"),
        *mk(40, language="python", size=500, key="apache-2.0", prefix="pa"),
        *mk(30, language="typescript", size=1_500, key="bsd-3-clause", prefix="ts"),
        *mk(30, language="javascript", size=1_500, key="mit", prefix="js"),
        *mk(10, language="go", size=50_000, key="bsd-2-clause", prefix="go"),
        *mk(3, language="rust", size=300_000, key="mit", prefix="rs"),
    ]
    result, _, _ = run(repos, per=5)
    strata = result.manifest["strata"]
    assert strata["python/small"]["drawn"] == 5 and strata["python/small"]["population"] == 100
    assert strata["ts_js/medium"]["drawn"] == 5 and strata["ts_js/medium"]["population"] == 60
    assert strata["other/large"]["drawn"] == 5
    assert strata["other/xlarge"]["drawn"] == 3 and strata["other/xlarge"]["wanted"] == 5
    assert strata["python/large"]["drawn"] == 0
    by_stratum = {}
    for cid, name in result.manifest["stratum_of"].items():
        by_stratum.setdefault(name, []).append(cid)
    assert all(c.startswith(("py", "pa")) for c in by_stratum["python/small"])
    assert all(c.startswith(("ts", "js")) for c in by_stratum["ts_js/medium"])
    assert all(c.startswith("go") for c in by_stratum["other/large"])
    assert len(result.candidates) == 5 + 5 + 5 + 3 == len(set(c["id"] for c in result.candidates))


def test_a_stratum_is_shared_over_its_parts_in_proportion_to_their_counts():
    repos = [*mk(90, size=500, key="mit", prefix="m"),
             *mk(10, size=500, key="apache-2.0", prefix="a")]
    result, _, _ = run(repos, per=10)
    (big,) = node(result, "python/small", total_count=90)
    (small,) = node(result, "python/small", total_count=10)
    assert (big["quota"], small["quota"]) == (9, 1)
    assert len(big["pages"]) == 1 and len(small["pages"]) == 1


# ── the 1,000-result cap ──────────────────────────────────────────────────────────────────────
def leaf_range(entry: dict) -> tuple[date, date]:
    start, end = re.search(r"pushed:(\S+)\.\.(\S+)", entry["q"]).groups()
    return date.fromisoformat(start), date.fromisoformat(end)


def test_a_cell_over_the_cap_is_split_by_pushed_date_until_every_part_fits():
    repos = mk(2_600, size=500, key="mit", prefix="big")
    result, _, _ = run(repos, per=20)
    nodes = node(result, "python/small", total_count=2_600)
    assert len(nodes) == 1 and nodes[0]["split"] is True
    cell = [n for n in result.manifest["queries"]
            if n["stratum"] == "python/small" and "license:mit" in n["q"] and n["total_count"]]
    leaves = sorted((n for n in cell if not n["split"]), key=leaf_range)
    assert all(n["total_count"] <= L.SEARCH_CAP and not n["capped"] for n in leaves)
    assert sum(n["total_count"] for n in leaves) == 2_600
    assert len(leaves) >= 3
    ranges = [leaf_range(n) for n in leaves]
    for (_, end), (start, _) in zip(ranges, ranges[1:], strict=False):
        assert start > end                                       # disjoint and in order
    assert result.manifest["strata"]["python/small"]["drawn"] == 20
    assert all(max(n["pages"], default=1) <= 10 for n in leaves)
    assert sum(n["quota"] for n in leaves) == 20


def test_a_single_day_over_the_cap_is_read_to_the_cap_and_marked():
    repos = mk(1_200, size=500, key="mit", prefix="day", day=10)
    result, fake, _ = run(repos, per=30)
    (capped,) = [n for n in result.manifest["queries"] if n["capped"]]
    assert capped["total_count"] == 1_200 and capped["split"] is False
    assert capped["q"].count(f"pushed:{SINCE + timedelta(days=10)}..") == 1
    assert result.manifest["strata"]["python/small"]["population"] == L.SEARCH_CAP
    assert result.manifest["strata"]["python/small"]["drawn"] == 30
    assert all(1 <= p <= 10 for p in capped["pages"])
    assert not any("page=11" in url for url, _ in fake.calls)


def test_the_pages_taken_are_a_function_of_the_seed():
    repos = mk(900, size=500, key="mit", prefix="pg")
    first, _, _ = run(repos, seed=5, per=3)
    again, _, _ = run(repos, seed=5, per=3)
    other, _, _ = run(repos, seed=6, per=3)
    pages = lambda r: [n["pages"] for n in node(r, "python/small", total_count=900)]  # noqa: E731
    assert pages(first) == pages(again) and pages(first) != [[]]
    seeds = {tuple(map(tuple, pages(run(repos, seed=s, per=3)[0]))) for s in range(8)}
    assert len(seeds) > 1                                        # the page really is chosen by it
    assert other.candidates != first.candidates


# ── determinism and the output files ──────────────────────────────────────────────────────────
def write(result: L.Result, folder: Path) -> dict[str, bytes]:
    L.write_outputs(str(folder), result)
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_the_same_seed_and_answers_give_the_same_bytes_and_another_seed_differs(tmp_path):
    repos = mk(300, size=500, prefix="d") + mk(60, language="java", size=2_000, prefix="j")
    one = write(run(repos, seed=11, per=5)[0], tmp_path / "one")
    two = write(run(repos, seed=11, per=5)[0], tmp_path / "two")
    three = write(run(repos, seed=12, per=5)[0], tmp_path / "three")
    assert set(one) == {"candidates.json", "flagged.json", "manifest.json"}
    assert one == two
    assert one["candidates.json"] != three["candidates.json"]
    assert one["manifest.json"] != three["manifest.json"]


def test_the_files_are_canonical_json_and_the_manifest_hashes_the_candidates(tmp_path):
    repos = mk(40, size=500, key="mit", prefix="c")
    result, _, _ = run(repos, per=7)
    files = write(result, tmp_path)
    for raw in files.values():
        text = raw.decode("utf-8")
        assert text.endswith("}\n") or text.endswith("]\n")
        assert raw == P.canonical_json(json.loads(text))
    manifest = json.loads(files["manifest.json"])
    assert manifest["candidates_sha256"] == hashlib.sha256(files["candidates.json"]).hexdigest()
    candidates = json.loads(files["candidates.json"])
    assert len(candidates) == 7
    assert [c["id"] for c in candidates] == sorted(c["id"] for c in candidates)
    for cand in candidates:
        assert set(cand) == {"id", "public", "archived", "fork", "licence", "pushed_at",
                             "ai_notice"}
        assert cand["ai_notice"] is False and cand["licence"] == "MIT"
    kept, rejected = P.filter_public(candidates, TODAY)
    assert len(kept) == 7 and manifest["counts"]["filter_public"]["kept"] == 7


def test_the_manifest_states_the_query_the_seed_the_date_and_the_wording():
    result, _, _ = run(mk(5, size=500))
    manifest = result.manifest
    assert (manifest["seed"], manifest["today"], manifest["since"]) == (
        1, "2026-12-06", "2025-12-06")
    assert manifest["search"]["sort"] == "updated" and manifest["search"]["order"] == "desc"
    assert manifest["search"]["licence_keys"] == [
        "mit", "apache-2.0", "bsd-2-clause", "bsd-3-clause", "isc"]
    assert manifest["search"]["size_bands_kb"]["xlarge"] == ">=100000"
    assert manifest["wording_patterns_sha256"] == L.PATTERNS_SHA256
    assert [p["name"] for p in manifest["wording_patterns"]] == [n for n, _ in L.WORDING_PATTERNS]
    assert manifest["requests"]["search"] == 200 and manifest["requests"]["core"] == 10
    assert "isc" in manifest["search"]["licence_keys"]     # kept on the owner's word of 2026-12-06


def test_filter_public_is_run_and_its_rejections_are_counted_by_reason():
    repos = [
        *mk(2, size=500, prefix="ok"),
        *mk(1, size=500, prefix="nl", spdx="NOASSERTION"),
        *mk(1, size=500, prefix="ar", item={"archived": True}),
        *mk(1, size=500, prefix="fk", item={"fork": True}),
        *mk(1, size=500, prefix="mf", item={"pushed_at": "yesterday"}),
    ]
    result, _, _ = run(repos, per=20)
    counts = result.manifest["counts"]["filter_public"]
    assert counts["kept"] == 2
    assert counts["rejected"] == {"malformed": 1, "duplicate": 0, "not_public": 0, "archived": 1,
                                  "fork": 1, "licence": 1, "stale": 0, "ai_notice": 0}
    assert list(counts["rejected"]) == list(P.REJECT_REASONS)
    assert len(result.candidates) == 6              # the filter reports, it does not cut


# ── ai_notice: flagged, asserted, unreadable ──────────────────────────────────────────────────
def flag_world() -> tuple[list[dict], dict]:
    repos = [{**r, "full_name": name} for r, name in zip(
        mk(8, size=500, prefix="x"),
        ["a-notice/r", "b-clean/r", "c-license/r", "d-broken/r", "e-noreadme/r", "f-garbled/r",
         "g-huge/r", "h-binary/r"], strict=True)]
    files = {
        ("a-notice/r", "readme"): "# A\n\nThis repository is not to be used for AI training.\n",
        ("c-license/r", "license"): "MIT License\n\nNo AI training on this software.\n",
        ("d-broken/r", "readme"): Response(500, {}, b""),
        ("e-noreadme/r", "readme"): None,
        ("f-garbled/r", "readme"): Response(200, {}, json.dumps(
            {"name": "README.md", "encoding": "base64", "content": "!!!not base64!!!"}).encode()),
        ("g-huge/r", "readme"): Response(200, {}, json.dumps(
            {"name": "README.md", "encoding": "base64", "size": L.MAX_TEXT_BYTES + 1,
             "content": ""}).encode()),
        ("h-binary/r", "license"): "MIT\x00\x01\x02 binary",
    }
    return repos, files


def by_id(items: list[dict]) -> dict[str, dict]:
    return {i["id"]: i for i in items}


def test_a_match_or_an_unreadable_file_flags_the_repository_and_keeps_it_out():
    repos, files = flag_world()
    result, _, _ = run(repos, files, per=50)
    flagged = by_id(result.flagged)
    assert set(flagged) == {"a-notice/r", "c-license/r", "d-broken/r", "f-garbled/r", "g-huge/r",
                            "h-binary/r"}
    assert {c["id"] for c in result.candidates} == {"b-clean/r", "e-noreadme/r"}
    assert all(c["ai_notice"] is False for c in result.candidates)
    assert all(f["assertion"] is None for f in result.flagged)
    (hit,) = flagged["a-notice/r"]["hits"]
    assert hit["file"] == "README.md" and hit["line"] == 3 and hit["pattern"] == "not_used_to_train"
    assert len(hit["snippet"]) <= 160 and "not to be used for AI training" in hit["snippet"]
    assert flagged["a-notice/r"]["unreadable"] == []
    assert {(h["file"], h["line"]) for h in flagged["c-license/r"]["hits"]} == {("LICENSE", 3)}
    assert flagged["d-broken/r"]["unreadable"] == [{"file": "README", "reason": "unavailable"}]
    assert flagged["f-garbled/r"]["unreadable"] == [{"file": "README", "reason": "bad_response"}]
    assert flagged["g-huge/r"]["unreadable"] == [{"file": "README", "reason": "too_large"}]
    assert flagged["h-binary/r"]["unreadable"] == [{"file": "LICENSE", "reason": "bad_response"}]
    counts = result.manifest["counts"]
    assert counts["drawn"] == 8 and counts["candidates"] == 2 and counts["flagged"] == 6
    assert counts["pending"] == 6 and counts["asserted_notice"] == counts["asserted_clear"] == 0
    assert counts["files"]["readme"] == {"scanned": 4, "absent": 1, "unreadable": 3}
    assert counts["files"]["license"] == {"scanned": 7, "absent": 0, "unreadable": 1}


def test_a_missing_readme_is_absent_not_flagged_and_is_counted():
    repos, files = flag_world()
    result, _, _ = run(repos, files, per=50)
    assert "e-noreadme/r" not in by_id(result.flagged)
    assert result.manifest["counts"]["files"]["readme"]["absent"] == 1
    assert result.manifest["counts"]["files"]["license"]["absent"] == 0


def test_the_owners_assertions_decide_the_flagged_ones_and_nothing_else():
    repos, files = flag_world()
    asserted = {"a-notice/r": True, "c-license/r": False, "d-broken/r": False,
                "b-clean/r": True, "nobody/here": False}
    result, _, _ = run(repos, files, per=50, asserted=asserted)
    assert {c["id"] for c in result.candidates} == {
        "b-clean/r", "e-noreadme/r", "c-license/r", "d-broken/r"}       # b-clean is not flagged
    assert all(c["ai_notice"] is False for c in result.candidates)
    flagged = by_id(result.flagged)
    assert flagged["a-notice/r"]["assertion"] is True
    assert flagged["c-license/r"]["assertion"] is False
    assert flagged["d-broken/r"]["assertion"] is False
    assert flagged["f-garbled/r"]["assertion"] is None
    counts = result.manifest["counts"]
    assert (counts["asserted_notice"], counts["asserted_clear"], counts["pending"]) == (1, 2, 3)
    assert counts["asserted_unused"] == 2
    assert result.manifest["counts"]["filter_public"]["rejected"]["ai_notice"] == 0


def test_a_flag_survives_a_rerun_so_the_assertion_flow_is_stable(tmp_path):
    repos, files = flag_world()
    first, _, _ = run(repos, files, per=50)
    again, _, _ = run(repos, files, per=50, asserted={f["id"]: False for f in first.flagged})
    assert [f["id"] for f in again.flagged] == [f["id"] for f in first.flagged]
    assert len(again.candidates) == 8


def test_a_file_over_the_cap_is_flagged_even_when_the_notice_is_past_the_cap():
    big = "x " * (L.MAX_TEXT_BYTES // 2) + "\nNot to be used for training.\n"
    result, _, _ = run(mk(1, size=500), {("o0000/proj0000", "readme"): big})
    (flagged,) = result.flagged
    assert flagged["unreadable"] == [{"file": "README", "reason": "too_large"}]
    assert not result.candidates


def test_a_readme_just_under_the_cap_is_scanned_in_bounded_time():
    text = "a" * (L.MAX_TEXT_BYTES - 40) + "\nNot to be used for training.\n"
    assert len(text.encode()) <= L.MAX_TEXT_BYTES
    began = time.perf_counter()
    result, _, _ = run(mk(1, size=500), {("o0000/proj0000", "readme"): text})
    assert time.perf_counter() - began < 10.0
    (flagged,) = result.flagged
    assert flagged["hits"][0]["line"] == 2


def test_a_secret_or_the_token_inside_a_readme_never_reaches_the_snippet():
    other = "short-token-1"
    text = f"Not to be used for training {TOKEN} and {other} and {'Q' * 50}.\n"
    fake = FakeGitHub(mk(1, size=500), {("o0000/proj0000", "readme"): text})
    clock = Clock()
    result = L.build(client_for(fake, clock, token=other), seed=1, today=TODAY, per_stratum=5)
    (flagged,) = result.flagged
    snippet = flagged["hits"][0]["snippet"]
    assert other not in snippet and TOKEN not in snippet and "Q" * 50 not in snippet
    assert "[redacted]" in snippet
    assert other not in json.dumps(result.manifest) + json.dumps(result.flagged)


def test_a_hostile_readme_cannot_slow_the_run():
    files = {("o0000/proj0000", "readme"): BAIT["nested quantifier bait"],
             ("o0001/proj0001", "readme"): BAIT["may not be used, no AI term"],
             ("o0002/proj0002", "license"): BAIT["one huge line"]}
    began = time.perf_counter()
    result, _, _ = run(mk(3, size=500), files)
    assert time.perf_counter() - began < 10.0
    assert len(result.candidates) == 3


# ── the command line ──────────────────────────────────────────────────────────────────────────
def args(out: Path, *more: str, seed: str = "7") -> list[str]:
    return ["--seed", seed, "--today", "2026-12-06", "--out", str(out), *more]


def cli(argv: list[str], fake: FakeGitHub, env: dict | None = None) -> tuple[int, Clock]:
    clock = Clock()
    code = L.main(argv, env={L.TOKEN_ENV: TOKEN} if env is None else env, transport=fake,
                  sleep=clock.sleep, clock=clock.time)
    return code, clock


def test_main_writes_the_three_files_and_prints_only_counts(tmp_path, capsys):
    repos, files = flag_world()
    out = tmp_path / "list"
    code, _ = cli(args(out, "--per-stratum", "50"), FakeGitHub(repos, files))
    shown = capsys.readouterr()
    assert code == 0 and shown.err == ""
    assert sorted(p.name for p in out.iterdir()) == [
        "candidates.json", "flagged.json", "manifest.json"]
    lines = shown.out.strip().splitlines()
    assert lines[0] == "public_list: drawn=8 candidates=2 flagged=6 pending=6"
    assert lines[1].startswith("public_list: filter_public kept=2 reject_malformed=0")
    assert "reject_ai_notice=0" in lines[1]
    assert lines[2].startswith("public_list: candidates_sha256=")
    assert TOKEN not in shown.out and "a-notice" not in shown.out
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["per_stratum"] == 50 and manifest["seed"] == 7


def test_the_token_is_in_no_output_file_even_if_the_server_echoes_it(tmp_path, capsys):
    repos, files = flag_world()
    files[("a-notice/r", "readme")] = f"Not to be used for AI training. {TOKEN}\n"
    out = tmp_path / "list"
    assert cli(args(out), FakeGitHub(repos, files))[0] == 0
    shown = capsys.readouterr()
    for path in out.iterdir():
        assert TOKEN not in path.read_text()
    assert TOKEN not in shown.out + shown.err


def test_the_asserted_file_is_read_and_applied(tmp_path, capsys):
    repos, files = flag_world()
    asserted = tmp_path / "asserted.json"
    asserted.write_text(json.dumps({"a-notice/r": False}))
    out = tmp_path / "list"
    assert cli(args(out, "--asserted", str(asserted)), FakeGitHub(repos, files))[0] == 0
    assert "pending=5" in capsys.readouterr().out
    ids = {c["id"] for c in json.loads((out / "candidates.json").read_text())}
    assert "a-notice/r" in ids


@pytest.mark.parametrize("content", ["[]", '{"a/b": "true"}', '{"a/b": 1}', '{"../x": true}',
                                     "not json", '{"a/b": true', ""])
def test_a_malformed_asserted_file_is_a_fixed_word_and_nothing_is_asked(tmp_path, capsys, content):
    path = tmp_path / "asserted.json"
    path.write_text(content)
    fake = FakeGitHub(mk(3))
    code, _ = cli(args(tmp_path / "out", "--asserted", str(path)), fake)
    assert code == 2 and capsys.readouterr().err == "public_list: bad_asserted\n"
    assert fake.calls == [] and not (tmp_path / "out").exists()


def test_a_missing_asserted_file_is_the_same_word(tmp_path, capsys):
    code, _ = cli(args(tmp_path / "out", "--asserted", str(tmp_path / "nope.json")), FakeGitHub())
    assert code == 2 and capsys.readouterr().err == "public_list: bad_asserted\n"


def test_without_the_token_nothing_is_asked_and_nothing_is_written(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv(L.TOKEN_ENV, raising=False)
    fake = FakeGitHub(mk(3))
    clock = Clock()
    code = L.main(args(tmp_path / "out"), transport=fake, sleep=clock.sleep, clock=clock.time)
    assert code == 2 and capsys.readouterr().err == "public_list: no_token\n"
    assert fake.calls == [] and not (tmp_path / "out").exists()


def test_the_token_is_read_from_the_process_environment_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv(L.TOKEN_ENV, TOKEN)
    fake, clock = FakeGitHub(mk(3, size=500)), Clock()
    code = L.main(args(tmp_path / "out"), transport=fake, sleep=clock.sleep, clock=clock.time)
    assert code == 0 and fake.calls[0][1]["Authorization"] == f"Bearer {TOKEN}"


def test_a_bad_token_is_refused_by_word_only(tmp_path, capsys):
    code, _ = cli(args(tmp_path / "out"), FakeGitHub(), env={L.TOKEN_ENV: "two words"})
    assert code == 2 and capsys.readouterr().err == "public_list: bad_token\n"


@pytest.mark.parametrize(
    "argv",
    [["--today", "2026-12-06", "--out", "x"],
     ["--seed", "abc", "--today", "2026-12-06", "--out", "x"],
     ["--seed", "-1", "--today", "2026-12-06", "--out", "x"],
     ["--seed", "1", "--today", "2026-13-40", "--out", "x"],
     ["--seed", "1", "--today", "20261206", "--out", "x"], ["--seed", "1", "--today", "2026-12-06"],
     ["--seed", "1", "--today", "2026-12-06", "--out", "x", "--per-stratum", "0"],
     ["--seed", "1", "--today", "2026-12-06", "--out", "x", "--token", TOKEN],
     ["--seed", "1", "--today", "2026-12-06", "--out", "x", "--per-stratum", "ten"]],
)
def test_a_usage_error_is_one_fixed_word_that_echoes_nothing(argv, capsys):
    with pytest.raises(SystemExit) as caught:
        L.main(argv, env={L.TOKEN_ENV: TOKEN}, transport=FakeGitHub())
    assert caught.value.code == 2
    err = capsys.readouterr().err
    assert err.splitlines()[-1] == "public_list: usage"
    assert TOKEN not in err and "abc" not in err and "ten" not in err and "13-40" not in err


@pytest.mark.parametrize(
    ("script", "word"),
    [([Response(302, {"location": "https://evil.example/"}, b"")], "redirect_refused"),
     ([Response(401, {}, b"{}")], "unauthorized"),
     ([Response(429, {"retry-after": "100000"}, b"{}")], "rate_limited"),
     ([Response(200, {}, b"nope")], "bad_json")],
)
def test_a_failure_stops_the_run_with_its_word_and_writes_nothing(tmp_path, capsys, script, word):
    fake = FakeGitHub(mk(3))
    fake.script = list(script)
    code, _ = cli(args(tmp_path / "out"), fake)
    assert code == 2 and capsys.readouterr().err == f"public_list: {word}\n"
    assert not (tmp_path / "out").exists()


def test_an_unexpected_exception_prints_its_class_and_never_its_message(tmp_path, capsys):
    class Boom:
        def get(self, url, headers):
            raise RuntimeError(f"secret {TOKEN} {headers['Authorization']}")

    code = L.main(args(tmp_path / "out"), env={L.TOKEN_ENV: TOKEN}, transport=Boom(),
                  sleep=lambda s: None, clock=lambda: 0.0)
    err = capsys.readouterr().err
    assert code == 2 and err == "public_list: error RuntimeError\n"


def test_an_unwritable_out_directory_is_a_word(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    code, _ = cli(args(blocker / "sub"), FakeGitHub(mk(2, size=500)))
    assert code == 2 and capsys.readouterr().err == "public_list: write_failed\n"


def test_the_module_does_not_import_the_network_or_other_packages_beyond_the_standard_library():
    tree = ast.parse(Path(L.__file__).read_text(encoding="utf-8"))
    roots = set()
    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            roots |= {a.name.split(".")[0] for a in item.names}
        elif isinstance(item, ast.ImportFrom) and item.level == 0 and item.module:
            roots.add(item.module.split(".")[0])
    assert roots.isdisjoint({"requests", "httpx", "aiohttp", "github", "urllib3", "certifi"})
    source = Path(L.__file__).read_text(encoding="utf-8")
    assert "environ" in source and source.count("os.environ") == 1      # read in main() only
    assert "print(" in source and TOKEN not in source

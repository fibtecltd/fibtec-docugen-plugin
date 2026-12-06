"""The list of public repositories the rating sessions may be drawn from (protocol, section 2).

    FIBTEC_RATING_GITHUB_TOKEN=... python -m docugen.quality.rating.public_list
        --seed N --today YYYY-MM-DD --out DIR [--per-stratum K] [--asserted FILE]

WHY: the owner's decision of 2026-12-06 is "a script, not a manual search": GitHub's search returns
at most 1,000 results for one query, so a single query lets GitHub's own ranking, not a stated
rule, decide the pool. The script asks GitHub by STRATUM (language group x size band), splits a
stratum whose count is over the cap into ``pushed:`` date ranges until every part holds at most
1,000 results, and chooses result PAGES (and the items on them) with a seeded generator, so the
same seed and the same GitHub answers give the same list. Every query, its ``total_count`` and the
pages taken are written to ``manifest.json`` (the protocol: "a stated query on a stated date,
committed with its hash").

Writes ``candidates.json``, ``flagged.json`` and ``manifest.json`` into ``--out`` (atomically, in
that order, so the manifest's SHA-256 of ``candidates.json`` is that of the file on disk) and
nothing else, anywhere. ``candidates.json`` is exactly the list ``pool.filter_public`` takes (id,
public, archived, fork, licence, pushed_at, ai_notice): the script also runs ``filter_public`` on
it and writes the counts by reject reason in the manifest and on stdout. Nothing here edits
``pool.py``: the script feeds it and the draw reads its output.

The strata. Language group (the pool's own vocabulary, ``pool.LANGUAGE_GROUPS``): ``python``;
``ts_js`` (TypeScript and JavaScript); ``other`` (go, java, rust, ruby, php, c#, c++: a fixed list
of common languages, so shell, YAML and Markdown-only repositories are NOT reached [proposal]).
Size band, in KB of GitHub's ``size:`` qualifier, which is the size of the repository as GitHub
stores it, history included, and NOT a line count. It is a PROXY for lines of source: at 30 to 40
bytes a line the protocol's 5,000, 50,000 and 500,000 lines are about 0.2, 2 and 20 MB of working
tree; history, assets and vendored data usually add a factor of three to five. So the cut-offs are
tenfold steps like the protocol's: small 10..999, medium 1,000..9,999, large 10,000..99,999 and
xlarge from 100,000 KB. A repository under 10 KB (a few dozen lines) is in no band. The real size
classes come later, from checkouts (``pool.attributes``); these bands only spread the list.

The queries. One per (language, licence key, band, ``pushed:`` range)::

    language:L size:A..B is:public archived:false fork:false pushed:S..T license:KEY

sorted by ``updated`` descending, 100 a page. GitHub's search has no OR across ``license:`` that I
could rely on [not verified: no network here; ``pool.PUBLIC_QUERY`` uses OR and is not verified
either], so each of the five keys (mit, apache-2.0, bsd-2-clause, bsd-3-clause, isc) is its own
query and a stratum is the union of its cells. The range ``S..T`` is the twelve months before
``--today`` up to ``--today`` itself (the brief says ``pushed:>=S``; a closed range makes
``--today`` binding, because ``filter_public`` calls a push after ``today`` malformed). The
licence list is ``pool.ALLOWED_LICENCES``'s five. The owner named "MIT, Apache-2.0 or BSD" on
2026-12-06 and then kept ISC ("keep ISC", the same day): ISC is the licence ``npm init`` writes, so
without it the small TypeScript and JavaScript packages the pool prefers would be left out.

Drawing. A part is a range whose count is at most 1,000. A stratum draws ``--per-stratum`` items
(default 50 [proposal]) in all, shared out over its parts in proportion to their counts (whole
shares, the remainders given by a seeded draw), and in each part ``random.Random(sha256(seed |
stratum | part))`` shuffles the page numbers and then the items of each page taken, so which pages
and which items are a function of the seed alone. A part's count that changes between two
requests (a repository pushed meanwhile) can move an item across a page: the seed fixes the
choice, not GitHub's data [not verified live].

The wording scan (``ai_notice``). For each drawn repository the README and the LICENSE (GitHub's
``/readme`` and ``/license``) are read, size-capped, and scanned with ``WORDING_PATTERNS``: a
stated list of case-insensitive patterns, every one with only bounded gaps and no quantified
group around a quantifier, run on the text with Markdown punctuation and all whitespace turned to
single spaces (so a phrase wrapped over two lines or set in bold is found), so a hostile file can
not make the scan slow: the work is the file's length times a constant, and the file is capped.
No match in either file: ``ai_notice`` false, set by the script. A match, or a file that could
not be read, FLAGS the repository: it is written to ``flagged.json`` (file name, line number,
snippet of at most 160 characters, the pattern's name) and kept OUT of ``candidates.json`` until
``--asserted FILE`` (``{"owner/name": true|false}``) gives the owner's word: true, a notice
exists, it stays out; false, none, it is kept with ``ai_notice`` false. Flagged and unasserted
repositories are what the owner has to look at: ``pending`` in the summary.

The token is read ONLY from the environment variable ``FIBTEC_RATING_GITHUB_TOKEN`` (no flag, no
file, no prompt), sent only as ``Authorization: Bearer`` to ``https://api.github.com`` (any other
scheme or host, and any redirect, is refused), and is in no output, no error and no manifest. A
read-only token for public data is enough. Every refusal is a fixed word (``WORDS``), never a
response body, a path or a repository name; exit status 0 done, 2 a refusal.

WHERE THE BRIEF OR THE PROTOCOL IS SILENT (the simplest reading was taken; change these first)
  1. A README or LICENSE that GitHub answers 404 for is ABSENT, not unreadable: there is nothing
     to scan, and it is counted in the manifest. Any other failure (too large, not JSON, not
     base64, a binary file, a 4xx or 5xx other than rate limits) is unreadable and flags.
  2. ``flagged.json`` lists every flagged repository, with ``assertion`` null (pending), true or
     false; an asserted-true repository is in ``flagged.json`` only, not in ``candidates.json``
     with ``ai_notice`` true, so the reject counts of ``filter_public`` never include it.
  3. Per-stratum 50, a stratum that holds fewer than that gives what it holds (the manifest says
     how many it wanted and drew), and a part whose count stays over 1,000 on a single day is
     read up to the cap and marked ``capped``.
  4. Every request counts: ``MAX_SEARCH_REQUESTS`` stops a run that would never end
     (``request_budget``). Full enumeration of the big strata is about 3,000 search requests at
     30 a minute, that is about two hours [estimate, not measured].
  5. The ``size`` bands, the language list and the pattern list are mine; the owner's are the
     licences, the sort and the seeded pages.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import http.client
import json
import math
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, NoReturn, Protocol

from .pool import REJECT_REASONS, _months_back, canonical_json, filter_public

LIST_VERSION = 1
TOKEN_ENV = "FIBTEC_RATING_GITHUB_TOKEN"
API_HOST = "api.github.com"
API_BASE = "https://api.github.com"

PER_PAGE = 100
SEARCH_CAP = 1000                    # GitHub returns at most this many results for one query
DEFAULT_PER_STRATUM = 50
SORT = "updated"
ORDER = "desc"

# The pool's licences (the owner's, 2026-12-06: MIT, Apache-2.0, BSD, and ISC kept), as GitHub's license keys and as the SPDX
# ids they must carry.
LICENCE_KEYS: tuple[tuple[str, str], ...] = (
    ("mit", "MIT"), ("apache-2.0", "Apache-2.0"),
    ("bsd-2-clause", "BSD-2-Clause"), ("bsd-3-clause", "BSD-3-Clause"), ("isc", "ISC"),
)
# (band, the ``size:`` expression in KB), a proxy for lines of source (see the module docstring).
SIZE_BANDS: tuple[tuple[str, str], ...] = (
    ("small", "10..999"), ("medium", "1000..9999"),
    ("large", "10000..99999"), ("xlarge", ">=100000"),
)
LANGUAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("python", ("python",)),
    ("ts_js", ("typescript", "javascript")),
    ("other", ("go", "java", "rust", "ruby", "php", "c#", "c++")),
)

# Rate limits and bounds. Search is 30 requests a minute authenticated: 2.1 s apart keeps under it.
SEARCH_SPACING_SECONDS = 2.1
MAX_WAIT_SECONDS = 120.0             # one wait for a limit longer than this is a refusal
MAX_TOTAL_WAIT_SECONDS = 1200.0      # all waits of one run
MAX_RETRIES = 4                      # a request is tried at most MAX_RETRIES + 1 times
MAX_SEARCH_REQUESTS = 6000
MAX_RESPONSE_BYTES = 4 << 20         # one response body; a larger one is too_large
MAX_TEXT_BYTES = 256 << 10           # a README or LICENSE read for the scan; a larger one flags
MAX_ASSERTED_BYTES = 1 << 20
MAX_HITS_PER_FILE = 5
SNIPPET_CHARS = 160

# The whole vocabulary of this module's refusals: printed as ``public_list: <word>``.
WORDS = (
    "usage", "no_token", "bad_token", "bad_asserted", "write_failed", "refused_url",
    "redirect_refused", "unauthorized", "rate_limited", "request_budget", "network", "timeout",
    "unavailable", "too_large", "bad_json", "bad_response", "not_found", "http_error",
)

_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_FILE_NAME = re.compile(r"[A-Za-z0-9._ -]{1,100}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ListError(Exception):
    """A refusal with a fixed word (``WORDS``): never a response body, a path or a name."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


# ── the wording scan ──────────────────────────────────────────────────────────────────────────
# What counts as "an AI term". Every pattern below is case-insensitive and runs on text in which
# whitespace is one space and Markdown punctuation is a space. The gaps are bounded (``.{0,N}``)
# and no group that holds a quantifier is itself quantified: the cost is the text's length times
# a constant. A match flags a repository for the owner to read; it is never a verdict.
_AI = (
    r"(?:\bai\b|\ba\.i\.|artificial intelligence|\bllms?\b|large language models?"
    r"|language models?|machine learning|generative (?:ai|models?))"
)
_NOT_PERMITTED = r"(?:may not|must not|shall not|should not|cannot|can not|can.t)"

WORDING_PATTERNS: tuple[tuple[str, str], ...] = (
    ("not_used_to_train",
     r"\bnot (?:to be |be )?(?:used?|included|ingested|scraped|collected)\b.{0,50}"
     r"\btrain(?:ing|ed)?\b"),
    ("no_ai_training",
     r"\bno (?:ai|llms?|ml|machine learning|generative(?: ai)?)\b.{0,20}\btrain(?:ing)?\b"),
    ("may_not_be_used_for_ai",
     r"\b" + _NOT_PERMITTED + r" be (?:used|applied|fed|ingested)\b.{0,80}" + _AI),
    ("prohibits_ai",
     r"\b(?:prohibits?|prohibited|forbids?|forbidden|disallows?|disallowed|bans?|banned)\b"
     r".{0,60}" + _AI),
    ("ai_prohibited",
     _AI + r".{0,60}\b(?:is|are) (?:prohibited|forbidden|banned|disallowed"
     r"|not (?:permitted|allowed))\b"),
    ("tdm_reservation",
     r"\btdm\b.{0,30}\b(?:reserv\w*|opt[- ]?out)\b"
     r"|\btext and data mining\b.{0,60}\b(?:reserv\w*|opt[- ]?out|not (?:permitted|allowed))"),
    ("opt_out_of_ai",
     r"\bopt(?:ing|ed)?[- ]?out\b.{0,20}\b(?:of|from)\b.{0,20}"
     r"(?:\bai\b|training|machine learning|\bllms?\b)"),
    ("ai_contributions_not_accepted",
     r"\bai[- ]?generated (?:contributions?|code|patches|pull requests?|prs?|submissions?)\b"
     r".{0,40}\b(?:not|prohibited|banned|forbidden|rejected|disallowed|unwelcome)\b"),
    ("rejects_ai_contributions",
     r"\b(?:do not|don.t|does not|doesn.t|will not|won.t|cannot|never|no) "
     r"(?:accept|allow|permit|welcome|take)\w*\b.{0,30}" + _AI),
    ("noai_marker", r"\bno ?ai\b|\bnoimageai\b"),
    ("scraping_for_ai",
     r"\b(?:do not|don.t|must not|may not|no) (?:scrape|crawl|harvest|mine)\b.{0,60}" + _AI),
    ("training_not_permitted",
     r"\btrain(?:ing)?\b.{0,60}\b(?:is|are) (?:prohibited|forbidden|not (?:permitted|allowed))\b"),
)
_COMPILED = tuple((name, re.compile(rx, re.IGNORECASE)) for name, rx in WORDING_PATTERNS)
PATTERNS_SHA256 = hashlib.sha256(
    "\n".join(f"{n}\t{r}" for n, r in WORDING_PATTERNS).encode("utf-8")
).hexdigest()

# Characters that become a space before the scan: controls, and the Markdown marks that can sit
# inside a phrase (**not** to be used, no_ai_training). Curly quotes become straight ones.
_CLEAN = {c: " " for c in range(32)}
_CLEAN.update({0x7F: " ", 0xA0: " ", 0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'})
_CLEAN.update({ord(c): " " for c in "*_`~>|#"})
# A run of 32 or more name-like characters could be a key, a token or a data blob: never copied.
_SECRETISH = re.compile(r"[A-Za-z0-9+/=_-]{32,}")


def scan_text(text: str, scrub: Callable[[str], str] | None = None) -> list[dict[str, Any]]:
    """The matches of ``WORDING_PATTERNS`` in ``text``, as ``{pattern, line, snippet}``.

    ``line`` is the 1-based line of the match's first character in the ORIGINAL text; the snippet
    is up to ``SNIPPET_CHARS`` characters of the cleaned text around it, with every run that
    could be a secret replaced and ``scrub`` (the client's, which knows the token) applied. At
    most ``MAX_HITS_PER_FILE`` matches, in the order of the text. The text is not changed and
    nothing is logged.
    """
    pieces: list[str] = []
    starts: list[int] = []
    numbers: list[int] = []
    pos = 0
    for number, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        cleaned = " ".join(line.translate(_CLEAN).split())
        if not cleaned:
            continue
        starts.append(pos)
        numbers.append(number)
        pieces.append(cleaned)
        pos += len(cleaned) + 1
    flat = " ".join(pieces)
    found: list[tuple[int, int, str]] = []
    for index, (name, rx) in enumerate(_COMPILED):
        count = 0
        for match in rx.finditer(flat):
            found.append((match.start(), index, name))
            count += 1
            if count >= MAX_HITS_PER_FILE:
                break
    found.sort()
    hits: list[dict[str, Any]] = []
    for start, _, name in found[:MAX_HITS_PER_FILE]:
        window = flat[max(0, start - 20):max(0, start - 20) + SNIPPET_CHARS]
        snippet = _SECRETISH.sub("[redacted]", window)
        if scrub is not None:
            snippet = scrub(snippet)
        hits.append({
            "pattern": name,
            "line": numbers[bisect_right(starts, start) - 1],
            "snippet": snippet.strip()[:SNIPPET_CHARS],
        })
    return hits


# ── the transport and the client ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Response:
    """What a transport gives back: the status, the headers (any case) and at most a capped body."""

    status: int
    headers: Mapping[str, str]
    body: bytes


class Transport(Protocol):
    """One GET. The client builds the URL and the headers; a fake answers in the tests."""

    def get(self, url: str, headers: Mapping[str, str]) -> Response: ...


def check_api_url(url: str) -> None:
    """Refuse (``refused_url``) anything but ``https://api.github.com/...``, bare of userinfo, port.

    The token goes with every request, so the host is compared whole (``netloc``): a look-alike
    (``api.github.com.example``), a userinfo trick (``api.github.com@example``), an explicit port,
    another scheme, a space or a control character are all refused before anything is sent.
    """
    if not isinstance(url, str) or any(ord(c) <= 32 or ord(c) >= 127 for c in url):
        raise ListError("refused_url")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise ListError("refused_url") from None
    if parts.scheme != "https" or parts.netloc != API_HOST:
        raise ListError("refused_url")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the 3xx is returned as it is and the client refuses it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class UrllibTransport:
    """The real transport: ``urllib``, HTTPS to api.github.com only, no redirect, capped body.

    The same URL check as the client runs again here (defence in depth: this is the code that
    holds the connection). Every failure is a ``ListError`` with a fixed word and no chained
    exception, so no message of the library, which could name a host, reaches an output.
    """

    def __init__(self, timeout: float = 30.0) -> None:
        self._timeout = timeout

    def get(self, url: str, headers: Mapping[str, str]) -> Response:
        check_api_url(url)
        request = urllib.request.Request(url, headers=dict(headers), method="GET")
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=self._timeout) as reply:
                return self._read(reply.status, reply.headers, reply)
        except urllib.error.HTTPError as err:
            try:
                return self._read(err.code, err.headers, err)
            finally:
                err.close()
        except ListError:
            raise
        except urllib.error.URLError as err:
            raise ListError("timeout" if isinstance(err.reason, TimeoutError) else "network"
                            ) from None
        except TimeoutError:
            raise ListError("timeout") from None
        except (OSError, ValueError, http.client.HTTPException):
            raise ListError("network") from None

    @staticmethod
    def _read(status: int, headers: Any, handle: Any) -> Response:
        try:
            body = handle.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException):
            raise ListError("network") from None
        if len(body) > MAX_RESPONSE_BYTES:
            raise ListError("too_large")
        return Response(status, {str(k).lower(): str(v) for k, v in headers.items()}, body)


@dataclass(frozen=True)
class SearchPage:
    total: int
    incomplete: bool
    items: list[Any]


def read_token(env: Mapping[str, str]) -> str:
    """The token from ``FIBTEC_RATING_GITHUB_TOKEN``, or ``no_token`` / ``bad_token``.

    There is no other way in. The value is never echoed: a token with a space, a control or a
    non-ASCII character could not be a header value (and could smuggle another header), so it is
    refused by its word alone.
    """
    value = env.get(TOKEN_ENV)
    if not isinstance(value, str) or not value.strip():
        raise ListError("no_token")
    value = value.strip()
    if len(value) > 512 or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        raise ListError("bad_token")
    return value


class GitHubClient:
    """GitHub's REST API as far as this script needs it: search, README, LICENSE.

    Holds the token (only in the Authorization header it builds), paces the search API (30 a
    minute), reads ``retry-after`` and ``x-ratelimit-*``, and gives up with a fixed word when a
    wait would be longer than ``MAX_WAIT_SECONDS`` or the run's waits longer than
    ``MAX_TOTAL_WAIT_SECONDS``. ``sleep`` and ``clock`` (epoch seconds) are injectable so that a
    test waits for nothing. The status words: 3xx ``redirect_refused``, 401 ``unauthorized``,
    404 ``not_found``, a limit that does not clear ``rate_limited``, a 5xx that does not clear
    ``unavailable``, any other status ``http_error``.
    """

    def __init__(
        self,
        transport: Transport,
        token: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._transport = transport
        self._token = token
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "docugen-rating-public-list",
        }
        self._sleep = sleep
        self._clock = clock
        self._last_search: float | None = None
        self._not_before: dict[str, float] = {}
        self._waited = 0.0
        self.requests: Counter[str] = Counter()

    def __repr__(self) -> str:
        return "GitHubClient()"

    def scrub(self, text: str) -> str:
        """``text`` with the token, if it is there, replaced: for anything copied from a reply."""
        return text.replace(self._token, "[redacted]") if self._token else text

    # -- the requests --------------------------------------------------------------------------
    def search(self, q: str, page: int) -> SearchPage:
        query = urllib.parse.urlencode(
            {"q": q, "sort": SORT, "order": ORDER, "per_page": PER_PAGE, "page": page}
        )
        data = self.get_json(f"{API_BASE}/search/repositories?{query}", "search")
        total, items = data.get("total_count"), data.get("items")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise ListError("bad_response")
        if not isinstance(items, list):
            raise ListError("bad_response")
        return SearchPage(total, data.get("incomplete_results") is True, items)

    def get_json(self, url: str, kind: str = "core") -> dict[str, Any]:
        reply = self._request(url, kind)
        try:
            data = json.loads(reply.body)
        except (ValueError, RecursionError):
            raise ListError("bad_json") from None
        if not isinstance(data, dict):
            raise ListError("bad_json")
        return data

    def _request(self, url: str, kind: str) -> Response:
        check_api_url(url)
        attempts = 0
        while True:
            if kind == "search" and self.requests["search"] >= MAX_SEARCH_REQUESTS:
                raise ListError("request_budget")
            self._pace(kind)
            attempts += 1
            self.requests[kind] += 1
            reply = self._transport.get(url, self._headers)
            headers = {str(k).lower(): str(v) for k, v in reply.headers.items()}
            self._note_limit(headers, kind)
            status = reply.status
            if status == 200:
                return reply
            if isinstance(status, int) and 300 <= status < 400:
                raise ListError("redirect_refused")
            wait = self._limited_wait(status, headers)
            if wait is not None:
                if attempts > MAX_RETRIES:
                    raise ListError("rate_limited")
                self._wait(wait)
                continue
            if isinstance(status, int) and status >= 500:
                if attempts > MAX_RETRIES:
                    raise ListError("unavailable")
                self._wait(min(2.0 ** attempts, 30.0))
                continue
            raise ListError({401: "unauthorized", 404: "not_found"}.get(status, "http_error"))

    # -- limits --------------------------------------------------------------------------------
    @staticmethod
    def _int_header(headers: Mapping[str, str], name: str) -> int | None:
        value = headers.get(name, "").strip()
        return int(value) if value.isdigit() and len(value) <= 12 else None

    def _note_limit(self, headers: Mapping[str, str], kind: str) -> None:
        reset = self._int_header(headers, "x-ratelimit-reset")
        if self._int_header(headers, "x-ratelimit-remaining") == 0 and reset is not None:
            self._not_before[kind] = float(reset) + 1.0

    def _limited_wait(self, status: object, headers: Mapping[str, str]) -> float | None:
        """Seconds to wait if this answer is a rate limit, else None (a 403 that is not one)."""
        if status not in (403, 429):
            return None
        after = self._int_header(headers, "retry-after")
        if after is not None:
            return float(max(after, 1))
        reset = self._int_header(headers, "x-ratelimit-reset")
        if self._int_header(headers, "x-ratelimit-remaining") == 0 and reset is not None:
            return max(float(reset) - self._clock() + 1.0, 1.0)
        return 60.0 if status == 429 else None

    def _wait(self, seconds: float) -> None:
        if seconds > MAX_WAIT_SECONDS or self._waited + seconds > MAX_TOTAL_WAIT_SECONDS:
            raise ListError("rate_limited")
        self._sleep(seconds)
        self._waited += seconds

    def _pace(self, kind: str) -> None:
        not_before = self._not_before.get(kind)
        if not_before is not None and not_before > self._clock():
            self._wait(not_before - self._clock())
        if kind == "search":
            if self._last_search is not None:
                gap = SEARCH_SPACING_SECONDS - (self._clock() - self._last_search)
                if gap > 0:
                    self._sleep(gap)
            self._last_search = self._clock()


# ── reading a repository's two files ──────────────────────────────────────────────────────────
@dataclass
class FileScan:
    """The result for one file: ``state`` is scanned, absent (404) or unreadable (with a word)."""

    label: str                      # README or LICENSE
    name: str                       # the file's own name as GitHub gives it, or the label
    state: str
    reason: str | None
    hits: list[dict[str, Any]]


# A per-file failure that flags the repository; every other word stops the run (a bad token, a
# redirect, a limit, a network that is down).
_PER_FILE_WORDS = frozenset({"too_large", "bad_json", "bad_response", "http_error", "unavailable"})


def _decode_file(payload: Mapping[str, Any]) -> str:
    """The text of a ``/readme`` or ``/license`` reply, or a ListError word (never the content)."""
    content, size = payload.get("content"), payload.get("size")
    if payload.get("encoding") != "base64" or not isinstance(content, str):
        raise ListError("bad_response")
    if isinstance(size, int) and not isinstance(size, bool) and size > MAX_TEXT_BYTES:
        raise ListError("too_large")
    packed = "".join(content.split())       # GitHub wraps the base64 in lines
    if len(packed) > (MAX_TEXT_BYTES + 2) // 3 * 4:
        raise ListError("too_large")
    try:
        data = base64.b64decode(packed, validate=True)
    except (binascii.Error, ValueError):
        raise ListError("bad_response") from None
    if len(data) > MAX_TEXT_BYTES:
        raise ListError("too_large")
    if b"\x00" in data:
        raise ListError("bad_response")
    return data.decode("utf-8", errors="replace")


def split_id(full_name: object) -> tuple[str, str] | None:
    """(owner, name) of a safe ``owner/name``, or None: only such an id is put in a URL."""
    if not isinstance(full_name, str) or not _ID.fullmatch(full_name):
        return None
    owner, name = full_name.split("/")
    if name in (".", "..") or not _OWNER.fullmatch(owner) or not _NAME.fullmatch(name):
        return None
    return owner, name


def fetch_file(client: GitHubClient, repo_id: str, which: str) -> FileScan:
    """Read and scan one of a repository's files (``which`` is ``readme`` or ``license``)."""
    label = "README" if which == "readme" else "LICENSE"
    parts = split_id(repo_id)
    if parts is None:
        return FileScan(label, label, "unreadable", "bad_response", [])
    owner, name = (urllib.parse.quote(p, safe="") for p in parts)
    try:
        payload = client.get_json(f"{API_BASE}/repos/{owner}/{name}/{which}", "core")
        text = _decode_file(payload)
    except ListError as exc:
        if exc.word == "not_found":
            return FileScan(label, label, "absent", None, [])
        if exc.word in _PER_FILE_WORDS:
            return FileScan(label, label, "unreadable", exc.word, [])
        raise
    own = payload.get("name")
    file_name = own if isinstance(own, str) and _FILE_NAME.fullmatch(own) else label
    return FileScan(label, file_name, "scanned", None, scan_text(text, client.scrub))


# ── the search and the draw ───────────────────────────────────────────────────────────────────
@dataclass
class _Part:
    """A range of one cell (language, licence, band) whose count is at most the cap."""

    q: str
    total: int
    first_items: list[Any]
    node: dict[str, Any]            # its entry in the manifest's ``queries``

    @property
    def accessible(self) -> int:
        return min(self.total, SEARCH_CAP)


def _rng(seed: int, *parts: str) -> random.Random:
    """``random.Random(sha256(seed | part | ...))``: the only randomness, and a fixed one."""
    material = "|".join([str(seed), *parts]).encode("utf-8")
    return random.Random(int.from_bytes(hashlib.sha256(material).digest(), "big"))


def build_query(language: str, size_expr: str, licence: str, start: date, end: date) -> str:
    """The text of one search: the stated query of the protocol, for one cell and one range."""
    return (
        f"language:{language} size:{size_expr} is:public archived:false fork:false "
        f"pushed:{start.isoformat()}..{end.isoformat()} license:{licence}"
    )


def _enumerate(
    client: GitHubClient, stratum: str, language: str, licence: str, size_expr: str,
    since: date, today: date, queries: list[dict[str, Any]],
) -> list[_Part]:
    """Probe a cell over [since, today] and split a range over the cap in halves until each fits.

    Ranges are inclusive and disjoint (the right half starts the day after the middle), so the
    parts cover the cell once. A single day still over the cap is a leaf marked ``capped``: the
    first 1,000 are all the search will give. The first page of every part is kept: it was
    asked for the count and is used if that page is drawn.
    """
    leaves: list[_Part] = []
    stack = [(since, today)]
    while stack:
        start, end = stack.pop()
        q = build_query(language, size_expr, licence, start, end)
        page = client.search(q, 1)
        node: dict[str, Any] = {
            "stratum": stratum, "q": q, "total_count": page.total,
            "incomplete_results": page.incomplete, "split": False, "capped": False,
            "quota": 0, "pages": [],
        }
        queries.append(node)
        if page.total > SEARCH_CAP and start < end:
            middle = start + timedelta(days=(end - start).days // 2)
            node["split"] = True
            stack.append((middle + timedelta(days=1), end))
            stack.append((start, middle))
            continue
        node["capped"] = page.total > SEARCH_CAP
        leaves.append(_Part(q, page.total, page.items, node))
    return leaves


def quotas(rng: random.Random, accessible: Sequence[int], want: int) -> list[int]:
    """Share ``want`` over parts in proportion to ``accessible``: whole shares, then a seeded draw.

    Each part gets floor(want * n / N); the items left over go, one each, to parts drawn without
    replacement with a weight of their fractional remainder, so a part is never given more than
    it holds and, over seeds, every part gets its proportional share on average.
    """
    total = sum(accessible)
    want = min(want, total)
    if want <= 0:
        return [0] * len(accessible)
    shares = [want * n // total for n in accessible]
    weights = [want * n % total for n in accessible]
    for _ in range(want - sum(shares)):
        pick = rng.randrange(sum(weights))
        running = 0
        for index, weight in enumerate(weights):
            running += weight
            if pick < running:
                shares[index] += 1
                weights[index] = 0
                break
    return shares


def candidate_from_item(item: object) -> dict[str, Any] | None:
    """A search result as a ``filter_public`` candidate (``ai_notice`` false for now), or None.

    None when there is no safe ``owner/name``. The other fields are passed on as GitHub gave
    them, so a missing or odd one is for ``filter_public`` to call malformed, not for this
    function to repair.
    """
    if not isinstance(item, dict) or split_id(item.get("full_name")) is None:
        return None
    visibility = item.get("visibility")
    public = visibility == "public" if isinstance(visibility, str) else item.get("private") is False
    licence = item.get("license")
    spdx = licence.get("spdx_id") if isinstance(licence, dict) else None
    return {
        "id": item["full_name"], "public": public, "archived": item.get("archived"),
        "fork": item.get("fork"), "licence": spdx if isinstance(spdx, str) else None,
        "pushed_at": item.get("pushed_at"), "ai_notice": False,
    }


def _draw_part(
    client: GitHubClient, part: _Part, quota: int, rng: random.Random,
    seen: set[str], dropped: Counter[str],
) -> list[dict[str, Any]]:
    """Take ``quota`` candidates from a part: pages in a seeded order, items in a seeded order."""
    pages = list(range(1, math.ceil(part.accessible / PER_PAGE) + 1))
    rng.shuffle(pages)
    taken: list[dict[str, Any]] = []
    for page in pages:
        if len(taken) >= quota:
            break
        items = part.first_items if page == 1 else client.search(part.q, page).items
        part.node["pages"].append(page)
        order = list(range(len(items)))
        rng.shuffle(order)
        for index in order:
            if len(taken) >= quota:
                break
            cand = candidate_from_item(items[index])
            if cand is None:
                dropped["bad_id"] += 1
            elif cand["id"] in seen:
                dropped["duplicate"] += 1
            else:
                seen.add(cand["id"])
                taken.append(cand)
    return taken


# ── the whole run ─────────────────────────────────────────────────────────────────────────────
@dataclass
class Result:
    candidates: list[dict[str, Any]]
    flagged: list[dict[str, Any]]
    manifest: dict[str, Any]
    candidates_bytes: bytes


def build(
    client: GitHubClient, *, seed: int, today: date, per_stratum: int = DEFAULT_PER_STRATUM,
    asserted: Mapping[str, bool] | None = None,
) -> Result:
    """Draw the strata, scan the files, apply the owner's assertions; return the three files' data.

    Pure but for the client: the same seed, date, assertions and GitHub answers give the same
    bytes (no clock, no environment, no order of arrival). See the module docstring.
    """
    asserted = dict(asserted or {})
    since = _months_back(today)
    queries: list[dict[str, Any]] = []
    strata: dict[str, dict[str, Any]] = {}
    drawn: list[dict[str, Any]] = []
    stratum_of: dict[str, str] = {}
    seen: set[str] = set()
    dropped: Counter[str] = Counter()
    for group, languages in LANGUAGES:
        for band, size_expr in SIZE_BANDS:
            name = f"{group}/{band}"
            parts: list[_Part] = []
            for language in languages:
                for key, _ in LICENCE_KEYS:
                    parts.extend(
                        _enumerate(client, name, language, key, size_expr, since, today, queries)
                    )
            shares = quotas(
                _rng(seed, name, "quota"), [p.accessible for p in parts], per_stratum
            )
            got: list[dict[str, Any]] = []
            for part, quota in zip(parts, shares, strict=True):
                part.node["quota"] = quota
                if quota:
                    got.extend(_draw_part(client, part, quota, _rng(seed, name, part.q),
                                          seen, dropped))
            for cand in got:
                stratum_of[cand["id"]] = name
            drawn.extend(got)
            strata[name] = {
                "size_kb": size_expr, "languages": list(languages),
                "parts": len(parts), "population": sum(p.accessible for p in parts),
                "wanted": per_stratum, "drawn": len(got),
            }

    scans: dict[str, list[FileScan]] = {}
    files: dict[str, Counter[str]] = {"readme": Counter(), "license": Counter()}
    for cand in sorted(drawn, key=lambda c: c["id"]):
        pair = [fetch_file(client, cand["id"], "readme"), fetch_file(client, cand["id"], "license")]
        scans[cand["id"]] = pair
        for which, scan in zip(("readme", "license"), pair, strict=True):
            files[which][scan.state] += 1

    flagged: list[dict[str, Any]] = []
    kept_out: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    for cand in sorted(drawn, key=lambda c: c["id"]):
        pair = scans[cand["id"]]
        hits = [dict(file=s.name, **h) for s in pair for h in s.hits]
        unreadable = [{"file": s.label, "reason": s.reason} for s in pair
                      if s.state == "unreadable"]
        if not hits and not unreadable:
            kept_out.append(cand)
            continue
        verdict = asserted.get(cand["id"])
        flagged.append({"id": cand["id"], "assertion": verdict, "hits": hits,
                        "unreadable": unreadable})
        if verdict is None:
            counts["pending"] += 1
        else:
            counts["asserted_notice" if verdict else "asserted_clear"] += 1
        if verdict is False:
            kept_out.append(cand)
    unused = sorted(set(asserted) - {f["id"] for f in flagged})

    kept, rejected = filter_public(kept_out, today)
    reasons = Counter(reason for _, reason in rejected)
    body = canonical_json(kept_out)
    manifest: dict[str, Any] = {
        "version": LIST_VERSION, "tool": "docugen.quality.rating.public_list",
        "seed": seed, "today": today.isoformat(), "since": since.isoformat(),
        "per_stratum": per_stratum,
        "search": {"sort": SORT, "order": ORDER, "per_page": PER_PAGE, "cap": SEARCH_CAP,
                   "licence_keys": [k for k, _ in LICENCE_KEYS],
                   "size_bands_kb": dict(SIZE_BANDS),
                   "languages": {g: list(ls) for g, ls in LANGUAGES}},
        "wording_patterns": [{"name": n, "regex": r} for n, r in WORDING_PATTERNS],
        "wording_patterns_sha256": PATTERNS_SHA256,
        "strata": strata, "queries": queries,
        "stratum_of": {k: stratum_of[k] for k in sorted(stratum_of)},
        "requests": dict(client.requests),
        "counts": {
            "drawn": len(drawn), "candidates": len(kept_out), "flagged": len(flagged),
            "pending": counts["pending"], "asserted_notice": counts["asserted_notice"],
            "asserted_clear": counts["asserted_clear"], "asserted_unused": len(unused),
            "dropped": dict(dropped),
            "incomplete_queries": sum(1 for q in queries if q["incomplete_results"]),
            "files": {which: {s: files[which][s] for s in ("scanned", "absent", "unreadable")}
                      for which in files},
            "filter_public": {"kept": len(kept),
                              "rejected": {r: reasons[r] for r in REJECT_REASONS}},
        },
        "candidates_sha256": hashlib.sha256(body).hexdigest(),
    }
    return Result(kept_out, flagged, manifest, body)


def _write_atomic(path: str, data: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".public-list-", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise ListError("write_failed") from None


def write_outputs(out_dir: str, result: Result) -> None:
    """Write ``candidates.json``, ``flagged.json`` and ``manifest.json`` into ``out_dir``."""
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError:
        raise ListError("write_failed") from None
    _write_atomic(os.path.join(out_dir, "candidates.json"), result.candidates_bytes)
    _write_atomic(os.path.join(out_dir, "flagged.json"), canonical_json(result.flagged))
    _write_atomic(os.path.join(out_dir, "manifest.json"), canonical_json(result.manifest))


def load_asserted(path: str) -> dict[str, bool]:
    """The owner's assertions ``{"owner/name": true|false}``, or ``bad_asserted`` (no value)."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_ASSERTED_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_ASSERTED_BYTES else None
    except (OSError, ValueError, RecursionError):
        raise ListError("bad_asserted") from None
    if not isinstance(data, dict):
        raise ListError("bad_asserted")
    for key, value in data.items():
        if not isinstance(key, str) or not _ID.fullmatch(key) or not isinstance(value, bool):
            raise ListError("bad_asserted")
    return data


# ── the command line ──────────────────────────────────────────────────────────────────────────
class _Parser(argparse.ArgumentParser):
    """A parser whose refusal is a fixed word: argparse would echo the offending argument."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print("public_list: usage", file=sys.stderr)
        raise SystemExit(2)


def _seed(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,18}", value):
        raise argparse.ArgumentTypeError("usage")
    return int(value)


def _day(value: str) -> date:
    try:
        if not _DAY.fullmatch(value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("usage") from None


def _count(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,5}", value) or int(value) < 1:
        raise argparse.ArgumentTypeError("usage")
    return int(value)


def _parser() -> argparse.ArgumentParser:
    ap = _Parser(
        prog="python -m docugen.quality.rating.public_list",
        description=__doc__.split("\n\n")[0] + f" The token is read from {TOKEN_ENV}.",
    )
    ap.add_argument("--seed", required=True, type=_seed, help="the recorded seed (a whole number)")
    ap.add_argument("--today", required=True, type=_day, help="the list's date, YYYY-MM-DD")
    ap.add_argument("--out", required=True, help="directory for candidates, flagged, manifest")
    ap.add_argument("--per-stratum", type=_count, default=DEFAULT_PER_STRATUM,
                    help=f"candidates drawn per stratum (default {DEFAULT_PER_STRATUM})")
    ap.add_argument("--asserted", help='JSON {"owner/name": true|false}: the owner\'s assertions')
    return ap


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> int:
    """Run the command. ``env``, ``transport``, ``sleep`` and ``clock`` are for the tests."""
    args = _parser().parse_args(argv)
    try:
        token = read_token(os.environ if env is None else env)
        asserted = load_asserted(args.asserted) if args.asserted else {}
        client = GitHubClient(transport or UrllibTransport(), token, sleep=sleep, clock=clock)
        result = build(client, seed=args.seed, today=args.today,
                       per_stratum=args.per_stratum, asserted=asserted)
        write_outputs(args.out, result)
    except ListError as exc:
        print(f"public_list: {exc.word}", file=sys.stderr)
        return 2
    except Exception as exc:  # only the class: a message could hold a header or a body
        print(f"public_list: error {type(exc).__name__}", file=sys.stderr)
        return 2
    counts = result.manifest["counts"]
    print(
        "public_list: " + " ".join(
            f"{k}={counts[k]}" for k in ("drawn", "candidates", "flagged", "pending")
        )
    )
    verdicts = counts["filter_public"]
    print(
        f"public_list: filter_public kept={verdicts['kept']} "
        + " ".join(f"reject_{r}={n}" for r, n in verdicts["rejected"].items())
    )
    print(f"public_list: candidates_sha256={result.manifest['candidates_sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

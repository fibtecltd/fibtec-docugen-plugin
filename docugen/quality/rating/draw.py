"""The seeded draw of the 60 rating sessions: 40 held-out, 20 calibration (protocol, section 2).

``draw(pool, seed)`` picks repositories from a pool (``pool.write_pool``'s file, parsed) by a
greedy that fills quotas in a FIXED order, the held-out side first and then the calibration side
from what is left, and returns the split that is committed as ``split.json`` before any session is
run. The same pool and seed give the same split byte for byte: the only randomness is one
``random.Random(seed)`` that gives each repository a tiebreak number, in sorted-id order, before
anything is chosen; no clock, no global generator, no input order. It reads attributes only (size,
language group, structure), never a repository's name for a decision, and it writes no log: a
repository's name appears in the returned split and nowhere else.

The quotas are the protocol's for the held-out 40 [proposal, shaped by the owner's "small, with a
few larger for spread"], and the calibration 20 gets the same rules scaled to its size (the
protocol says "the same preference for small and for spread" and "each side fills its quotas"; it
gives no separate numbers). For a side of ``n`` sessions, in the order they are filled:

    1. large    at least round(4n/40)                   (4 of 40, 2 of 20; "large at least 4")
    2. medium   at least round(n/4)                     (10 of 40, 5 of 20; "about a quarter")
    3. small    at least ceil(n/2)                      (20 of 40, 10 of 20; "at least 50%")
    4. each language group (python, ts_js, other) with at least two repositories among the side's
       candidates: at least ceil(0.15 n)                (6 of 40, 3 of 20)
    5. each structure (single, multi, infra, docs), the same rule

and two limits that are never exceeded: extra large at most floor(2n/40) sessions (2 of 40, 1 of
20), and at most 2 sessions of one repository.

The size quotas come first because they are the lean design's; the attribute quotas are met by the
same picks whenever they can be, because every pick prefers the repository that also helps the most
OTHER quotas still unmet. Among equals the smaller repository wins ("prefer small"), then the one
whose language group and structure have the fewest sessions so far ("spread"), then the seeded
tiebreak. A repository is on one side only, and has one session wherever possible:

    pass 1  each quota in order, from repositories not yet used (no repository twice);
    pass 2  a quota still short gets a SECOND session of a repository already drawn, but only
            while the second sessions number fewer than n - ceil(0.75 n) (10 of 40), so that at
            least 30 of 40 repositories are distinct whenever the pool allows;
    fill    the remaining sessions, from unused repositories (small first), and only when none is
            left a second session, past that limit if it must be, because 40 held-out sessions
            are the owner's threshold.

Where a quota can not be met it is written in ``shortfalls`` as ``"<side>:<word>"`` and the draw
goes on; it never fails and never hides one. The words are the closed set ``SHORTFALL_WORDS``: the
quota (large, medium, small, lang_python, lang_ts_js, lang_other, struct_single, struct_multi,
struct_infra, struct_docs), ``sessions`` (fewer than ``n`` could be drawn) and ``distinct_repos``
(fewer than ceil(0.75 n) distinct repositories). Never free text.

Session ids run s001 to s060: the calibration sessions first (the protocol runs and rates them
first), then the held-out ones; within a side the sessions are sorted by repository id, so the list
does not reveal the order in which the greedy chose. Limits [proposal; not verified on a real
pool]: the held-out side is drawn first and takes unused repositories before the calibration side
sees any, so a pool of fewer than about 60 usable repositories starves calibration (its shortfalls
say so); and a language group with only two repositories can reach at most 4 sessions, which is
below its 6 and is written as a shortfall, not worked around.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .pool import LANGUAGE_GROUPS, SIZE_CLASSES, STRUCTURES, PoolError, check_pool, pool_sha256

SPLIT_VERSION = 1
SIDES = ("calibration", "held_out")
MAX_SESSIONS_PER_REPO = 2
BASE_SESSIONS = 40        # the held-out part, whose numbers the protocol gives; the rest is scaled

_QUOTA_WORDS = (
    "large", "medium", "small",
    *(f"lang_{g}" for g in LANGUAGE_GROUPS),
    *(f"struct_{s}" for s in STRUCTURES),
)
SHORTFALL_WORDS = frozenset(
    f"{side}:{word}" for side in SIDES for word in (*_QUOTA_WORDS, "sessions", "distinct_repos")
)


class DrawError(ValueError):
    """The arguments of a draw or a report are not valid (a fixed word, never a repository name)."""


@dataclass(frozen=True)
class Requirement:
    """At least ``minimum`` sessions whose repository has ``attrs[field] == value``."""

    word: str
    field: str
    value: str
    minimum: int


def _requirements(n: int, candidates: Mapping[str, Mapping[str, Any]]) -> list[Requirement]:
    """The quotas of a side of ``n`` sessions, in the order they are filled (module docstring)."""
    reqs = [
        Requirement("large", "size_class", "large", (4 * n + 20) // BASE_SESSIONS),
        Requirement("medium", "size_class", "medium", (n + 2) // 4),
        Requirement("small", "size_class", "small", (n + 1) // 2),
    ]
    share = (15 * n + 99) // 100
    for field, values, prefix in (
        ("language_group", LANGUAGE_GROUPS, "lang"),
        ("structure", STRUCTURES, "struct"),
    ):
        for value in values:
            if sum(1 for attrs in candidates.values() if attrs[field] == value) >= 2:
                reqs.append(Requirement(f"{prefix}_{value}", field, value, share))
    return reqs


class _Side:
    """One side of the split being drawn: what it has chosen and the greedy that chooses more."""

    def __init__(
        self,
        name: str,
        n: int,
        candidates: Mapping[str, Mapping[str, Any]],
        tiebreak: Mapping[str, float],
    ) -> None:
        self.name = name
        self.n = n
        self.candidates = candidates
        self.tiebreak = tiebreak
        self.requirements = _requirements(n, candidates)
        self.xlarge_max = (2 * n) // BASE_SESSIONS
        self.distinct_min = (3 * n + 3) // 4
        self.sessions: dict[str, int] = {}
        self.total = 0
        self.seconds = 0
        self.counts: dict[str, Counter[str]] = {
            "size_class": Counter(), "language_group": Counter(), "structure": Counter(),
        }

    def count(self, req: Requirement) -> int:
        return self.counts[req.field][req.value]

    def matches(self, req: Requirement, repo: str) -> bool:
        return self.candidates[repo][req.field] == req.value

    def allowed(self, repo: str) -> bool:
        if self.candidates[repo]["size_class"] != "xlarge":
            return True
        return self.counts["size_class"]["xlarge"] < self.xlarge_max

    def add(self, repo: str) -> None:
        attrs = self.candidates[repo]
        self.sessions[repo] = self.sessions.get(repo, 0) + 1
        if self.sessions[repo] == MAX_SESSIONS_PER_REPO:
            self.seconds += 1
        self.total += 1
        for field in self.counts:
            self.counts[field][attrs[field]] += 1

    def best(self, repos: list[str]) -> str:
        """The repository the greedy takes: helps most unmet quotas, then smallest, least spread."""
        unmet = [r for r in self.requirements if self.count(r) < r.minimum]

        def key(repo: str) -> tuple[int, int, int, float, str]:
            attrs = self.candidates[repo]
            helped = sum(1 for r in unmet if attrs[r.field] == r.value)
            size = SIZE_CLASSES.index(attrs["size_class"])
            lang, struct = attrs["language_group"], attrs["structure"]
            spread = self.counts["language_group"][lang] + self.counts["structure"][struct]
            return (-helped, size, spread, self.tiebreak[repo], repo)

        return min(repos, key=key)

    def unused(self) -> list[str]:
        return [r for r in self.candidates if r not in self.sessions and self.allowed(r)]

    def once(self) -> list[str]:
        """Repositories drawn exactly once and still allowed a second session."""
        return [r for r, k in self.sessions.items() if k == 1 and self.allowed(r)]

    def run(self) -> None:
        for req in self.requirements:                                              # pass 1
            while self.total < self.n and self.count(req) < req.minimum:
                pool = [r for r in self.unused() if self.matches(req, r)]
                if not pool:
                    break
                self.add(self.best(pool))
        room = self.n - self.distinct_min
        for req in self.requirements:                                              # pass 2
            while self.total < self.n and self.count(req) < req.minimum and self.seconds < room:
                pool = [r for r in self.once() if self.matches(req, r)]
                if not pool:
                    break
                self.add(self.best(pool))
        while self.total < self.n:                                                 # fill
            pool = self.unused() or self.once()
            if not pool:
                break
            self.add(self.best(pool))

    def shortfalls(self) -> list[str]:
        words = [r.word for r in self.requirements if self.count(r) < r.minimum]
        if self.total < self.n:
            words.append("sessions")
        if len(self.sessions) < self.distinct_min:
            words.append("distinct_repos")
        return [f"{self.name}:{w}" for w in words]


def draw(
    pool: Mapping[str, Any], seed: int, calibration: int = 20, held_out: int = 40
) -> dict[str, Any]:
    """Draw the split from a pool document (``pool.pool_document`` / the parsed ``pool.json``).

    Returns ``{"version", "seed", "pool_sha256", "sessions": [{"session", "repo", "side"}],
    "shortfalls"}`` and never raises for a pool that is too small or too narrow: the shortfall is
    written down. Raises PoolError for a malformed pool and DrawError for a seed that is not a
    non-negative integer or a negative size. The session ids are s001... (calibration first, then
    held-out; the module docstring says why). ``seed`` is committed with the split, so the draw can
    be reproduced from the pool and the split alone.
    """
    check_pool(pool)
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise DrawError("seed")
    for size in (calibration, held_out):
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise DrawError("size")
    repos = {r["id"]: r["attrs"] for r in pool["repos"]}
    rng = random.Random(seed)
    tiebreak = {rid: rng.random() for rid in sorted(repos)}
    held = _Side("held_out", held_out, repos, tiebreak)
    held.run()
    left = {rid: attrs for rid, attrs in repos.items() if rid not in held.sessions}
    cal = _Side("calibration", calibration, left, tiebreak)
    cal.run()
    sessions: list[dict[str, str]] = []
    for side in (cal, held):
        for repo in sorted(side.sessions):
            for _ in range(side.sessions[repo]):
                session = f"s{len(sessions) + 1:03d}"
                sessions.append({"session": session, "repo": repo, "side": side.name})
    return {
        "version": SPLIT_VERSION,
        "seed": seed,
        "pool_sha256": pool_sha256(pool),
        "sessions": sessions,
        "shortfalls": sorted(cal.shortfalls() + held.shortfalls()),
    }


def report(split: Mapping[str, Any], pool: Mapping[str, Any]) -> dict[str, Any]:
    """Counts per side: sessions, distinct repositories, and sessions by size, language, structure.

    Every key is present with 0 when empty, so two reports compare and print the same way. Raises
    DrawError if the split was drawn from another pool (the hash differs) or names a repository the
    pool does not have.
    """
    check_pool(pool)
    if split.get("pool_sha256") != pool_sha256(pool):
        raise DrawError("pool_sha256")
    attrs = {r["id"]: r["attrs"] for r in pool["repos"]}
    out: dict[str, Any] = {
        side: {
            "sessions": 0,
            "repos": 0,
            "size": dict.fromkeys(SIZE_CLASSES, 0),
            "language": dict.fromkeys(LANGUAGE_GROUPS, 0),
            "structure": dict.fromkeys(STRUCTURES, 0),
        }
        for side in SIDES
    }
    distinct: dict[str, set[str]] = {side: set() for side in SIDES}
    for row in split["sessions"]:
        side, repo = row["side"], row["repo"]
        if side not in out:
            raise DrawError("side")
        if repo not in attrs:
            raise PoolError("repo.id")
        out[side]["sessions"] += 1
        out[side]["size"][attrs[repo]["size_class"]] += 1
        out[side]["language"][attrs[repo]["language_group"]] += 1
        out[side]["structure"][attrs[repo]["structure"]] += 1
        distinct[side].add(repo)
    for side in SIDES:
        out[side]["repos"] = len(distinct[side])
    return out

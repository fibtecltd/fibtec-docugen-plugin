"""The sampler and the packet maker of the blind rating protocol (sections 1, 3, 4, 6, 7 steps 4-5).

    python -m docugen.quality.rating.sampler packets --split split.json --sessions SESSIONS
        --batch NAME --out DIR [--side all|calibration|held_out]
        [--rerate-of RATINGS.csv ... --prior-index INDEX.json ...]
    python -m docugen.quality.rating.sampler topup --split split.json --sessions SESSIONS
        --batch NAME --out DIR --ratings RATINGS.csv ... --prior-index INDEX.json ...

WHY: the rater must judge statements and sessions without seeing anything the scorer thinks
(protocol section 1), so the rating packets are made here from the delivered documents and the
source ALONE. Statements are found with the scorer's own extraction (``fs.load_docs``,
``mdparse.parse_markdown``, ``tokens.count_words`` and ``tokens.find_citations``, and
``MIN_WORDS`` imported from ``citations``, never a copy: a different population would make the
statement-level kappa compare two things) and NEVER with its support judgement, a score or a
component. ``tests/quality/test_rating_sampler.py`` builds packets with every judging module
blocked from import and greps the files for scorer words.

Layout read: ``SESSIONS/<session>/docs`` (the delivered Markdown and diagrams) and
``SESSIONS/<session>/src`` (the source tree). Input: ``split.json`` of the shared contract
(version 1, seed, pool_sha256, sessions with repo and side, shortfalls). Output: a new or empty
directory, never inside the sessions tree, the repository or any git working tree:

    index.json            {"version":1,"batch","statements":[{item_id,session,doc,line,col,
                          doc_type,cited}],"sessions":[...]}; sorted by item id (session, then
                          number); no text and no scorer data
    packets/<item>.json   one statement: its text, its citations with the cited lines +-5 (read
                          without following links, capped), or for an uncited statement the
                          source file list (paths only, capped) and a note to search the source
    sessions/<sid>.json   one session: documents with headings, the source's top-level entries,
                          where docs/ and src/ are
    report.json           counts only: sessions short of statements, documents skipped
    order.json            re-rating batches only: the seeded shuffled order of the items
                          (the statements, then the sessions)

Only counts and two SHA-256 values are printed: the one of ``index.json`` and a canonical hash over
every file of the output (the sorted relative paths and the SHA-256 of each). The same inputs
give the same bytes.

HOW A STATEMENT IS DRAWN (protocol section 3: only attributes that do not depend on the scorer).
A held-out session gives 4 statements (all it has, if fewer; the shortfall is reported); a
calibration session gives none. The draw is a round-robin over the document types present
(README, architecture, API reference, onboarding, other; the start of the rotation is seeded);
within a type it takes the candidate whose section, and then whose cited-or-not status, is least
represented among the session's picks so far, a seeded choice among ties. The repository is the
session itself (one session per repository wherever possible), so a repository's share is its
sessions' share; in the re-rating draw, where many repositories compete, the repository is the
first thing spread over. Every random choice comes from its own ``random.Random`` seeded by the
SHA-256 of the split's seed and a stream name, never the global one; only ``random()`` is used
(shuffles and choices are written here), so the draw is the same on every Python 3.

WHERE THE PROTOCOL IS SILENT (the simplest reading was taken; change these first)
  1. A document's type is read from its file name alone: ``readme*`` is readme; a name
     containing ``architecture`` is architecture; ``api-reference``, ``api-ref`` or just ``api``
     is api-reference; one containing ``onboarding`` is onboarding; any other is other
     (hyphen and underscore are the same).
  2. A statement's section is the nearest heading above it, of any level, or none. Its column
     is the scorer's own (``str.find`` of the unit text in its first line, -1 when it is not on
     one line). Two statements of one document with the same line and column (a sentence
     repeated in a line) cannot be told apart by that identity: the later one is not drawn
     and the number of them is reported.
  3. A document the scorer skips (over its size limit, or with an undecodable byte) gives no
     statement here either.
  4. Item numbers: a draw numbers its statements 1, 2, ... in document order; a top-up
     continues after the highest number of the session in the earlier indexes. A statement is a
     top-up statement when its number is above 4.
  5. Top-up: the verdicts counted are the first-rating rows ``kind=statement`` whose label is
     not CANNOT JUDGE. It draws 2 per held-out session in session order, in passes, until the
     number drawn reaches the number still missing (it may overshoot by one) or the 20 of the
     protocol (counted over all earlier indexes) are reached.
  6. Re-rating: 25% (half up, at least one) of the DISTINCT statement items and of the session
     items that have a rating row, CANNOT JUDGE ones included. Statements are spread over
     document type, then repository, section and cited-or-not; sessions over side, then
     repository. The earlier index files (``--prior-index``) are needed to know what a rated id
     is. The re-rated items keep their ids; the batch name is what marks a re-rating.
  7. The colon of an item id is written ``_`` in a file name (``packets/s021_1.json``): a colon is
     not a valid character of a file name on Windows. The item id, in the index and in the ratings,
     keeps the colon; ``packet_stem`` is the one rule and the form reads it back the same way.

Exit status: 0 on success, 2 on a usage error or an input that cannot be used. Messages are fixed
words (and a session id): never a document, a path read from a document, a note or a rating.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import posixpath
import random
import re
import sys
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from ..citations import MIN_WORDS
from ..fs import (
    MAX_FILE_BYTES,
    Budget,
    BudgetExceeded,
    Listing,
    ScoreInputError,
    list_tree,
    load_docs,
    looks_binary,
    normalise_rel,
    read_regular,
)
from ..mdparse import Heading, parse_markdown
from ..tokens import Citation, count_words, find_citations

VERSION = 1
STREAM_PREFIX = "rating-sampler"

DOC_TYPES = ("readme", "architecture", "api-reference", "onboarding", "other")
SIDES = ("calibration", "held_out")

STATEMENTS_PER_SESSION = 4      # protocol 3: so that 150 carry a verdict
TOPUP_PER_SESSION = 2
TOPUP_TARGET = 150              # rated statements with a verdict
TOPUP_MAX = 20                  # at most 20 more statements in all
RERATE_SHARE = 0.25             # protocol 6
CONTEXT_LINES = 5               # protocol 3: the cited lines and 5 lines of context each side

# Caps: every packet comes from an arbitrary public repository, so every size is bounded.
MAX_CITED_LINES = 120           # of one cited range (the first 120 are shown, the note says so)
MAX_LINE_CHARS = 300
MAX_CITATIONS = 6               # of one statement
MAX_SOURCE_CHARS = 80_000       # of source text in one packet
MAX_STATEMENT_CHARS = 4000
MAX_SECTION_CHARS = 200
MAX_FILE_LIST = 400             # source paths listed in an uncited statement's packet
MAX_DOCS = 100                  # documents listed in a session packet
MAX_HEADINGS = 80               # headings listed per document
MAX_HEADING_CHARS = 120
MAX_TOP_LEVEL = 200
MAX_DOC_FILES = 200
MAX_PATH_CHARS = 300
MAX_JSON_BYTES = 8 << 20        # split.json, an earlier index.json
MAX_CSV_BYTES = 8 << 20         # a ratings file
TIME_BUDGET_SECONDS = 600.0     # per session: walking its two trees (the scorer's own is 40)

_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_BATCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ITEM_ID = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]{0,31}):([0-9]{1,6})$")
RATINGS_HEADER = ["item_id", "kind", "batch", "rated_on", "rating", "label", "note"]
VERDICT_LABELS = frozenset({"SUPPORTED", "PARTLY", "NOT SUPPORTED"})

REPO_ROOT = os.path.realpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))

T = TypeVar("T")


class SamplerError(Exception):
    """An input or output that cannot be used. The message is fixed words, never a value."""


# -- the split, the ratings and the earlier indexes ---------------------------------------------
@dataclass(frozen=True)
class SessionInfo:
    sid: str
    repo: str
    side: str


@dataclass(frozen=True)
class Split:
    seed: int
    sessions: tuple[SessionInfo, ...]       # sorted by session id

    def by_id(self) -> dict[str, SessionInfo]:
        return {s.sid: s for s in self.sessions}


def _read_json(path: str, role: str) -> object:
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_JSON_BYTES + 1)
    except OSError as exc:
        raise SamplerError(f"{role} cannot be read") from exc
    if len(data) > MAX_JSON_BYTES:
        raise SamplerError(f"{role} is too large")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SamplerError(f"{role} is not valid JSON") from exc


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_split(path: str) -> Split:
    """Read ``split.json`` of the shared contract; refuse anything that does not have its shape."""
    obj = _read_json(path, "the split file")
    if not isinstance(obj, dict) or obj.get("version") != 1 or not _is_int(obj.get("seed")):
        raise SamplerError("the split file must be version 1 with an integer seed")
    rows = obj.get("sessions")
    if not isinstance(rows, list) or not rows:
        raise SamplerError("the split file has no sessions")
    seen: set[str] = set()
    out: list[SessionInfo] = []
    for row in rows:
        if not isinstance(row, dict):
            raise SamplerError("a session of the split file is malformed")
        sid, repo, side = row.get("session"), row.get("repo"), row.get("side")
        if (not isinstance(sid, str) or not _SESSION_ID.match(sid) or not isinstance(repo, str)
                or not repo or len(repo) > 200 or side not in SIDES):
            raise SamplerError("a session of the split file is malformed")
        if sid in seen:
            raise SamplerError("a session is listed twice in the split file")
        seen.add(sid)
        out.append(SessionInfo(sid, repo, side))
    return Split(int(obj["seed"]), tuple(sorted(out, key=lambda s: s.sid)))


@dataclass(frozen=True)
class RatedRow:
    item_id: str
    kind: str       # "statement" | "session"
    label: str


def read_ratings(paths: Sequence[str]) -> list[RatedRow]:
    """The rated items of the ratings files (the contract's header, exactly). Re-rating rows are
    not first ratings and are skipped. A malformed row is refused by line number only."""
    rows: list[RatedRow] = []
    for path in paths:
        try:
            with open(path, "rb") as fh:
                data = fh.read(MAX_CSV_BYTES + 1)
        except OSError as exc:
            raise SamplerError("a ratings file cannot be read") from exc
        if len(data) > MAX_CSV_BYTES:
            raise SamplerError("a ratings file is too large")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SamplerError("a ratings file is not UTF-8") from exc
        reader = csv.reader(io.StringIO(text, newline=""))
        try:
            if next(reader, None) != RATINGS_HEADER:
                raise SamplerError("a ratings file does not have the contract's header")
            for rec in reader:
                where = f"at line {reader.line_num}"
                if len(rec) != len(RATINGS_HEADER):
                    raise SamplerError(f"a ratings file has a malformed row {where}")
                item_id, kind, label = rec[0], rec[1], rec[5]
                if kind == "statement":
                    if not _ITEM_ID.match(item_id):
                        raise SamplerError(f"a ratings file has a bad item id {where}")
                elif kind == "session":
                    if not _SESSION_ID.match(item_id):
                        raise SamplerError(f"a ratings file has a bad item id {where}")
                elif kind in ("statement_rerate", "session_rerate"):
                    continue
                else:
                    raise SamplerError(f"a ratings file has an unknown kind {where}")
                rows.append(RatedRow(item_id, kind, label))
        except csv.Error as exc:
            raise SamplerError("a ratings file is not valid CSV") from exc
    return rows


@dataclass(frozen=True)
class Entry:
    """One statement of an ``index.json``: what the collector reads, and enough to find the
    statement again in its session's documents."""

    item_id: str
    session: str
    doc: str
    line: int
    col: int
    doc_type: str
    cited: bool

    @property
    def number(self) -> int:
        return int(self.item_id.rpartition(":")[2])

    def to_dict(self) -> dict[str, object]:
        return {"item_id": self.item_id, "session": self.session, "doc": self.doc,
                "line": self.line, "col": self.col, "doc_type": self.doc_type,
                "cited": self.cited}


_ENTRY_KEYS = frozenset({"item_id", "session", "doc", "line", "col", "doc_type", "cited"})
_INDEX_KEYS = frozenset({"version", "batch", "statements", "sessions"})


def read_index(path: str) -> tuple[str, list[Entry], list[str]]:
    """An ``index.json`` of this module: (batch, statements, sessions); off-contract is refused."""
    obj = _read_json(path, "an index file")
    if not isinstance(obj, dict) or obj.get("version") != 1 or set(obj) != _INDEX_KEYS:
        raise SamplerError("an index file does not have the contract's shape")
    batch, stmts, sess = obj["batch"], obj["statements"], obj["sessions"]
    if (not isinstance(batch, str) or not _BATCH.match(batch) or not isinstance(stmts, list)
            or not isinstance(sess, list)
            or not all(isinstance(s, str) and _SESSION_ID.match(s) for s in sess)):
        raise SamplerError("an index file does not have the contract's shape")
    out: list[Entry] = []
    for row in stmts:
        if not isinstance(row, dict) or set(row) != _ENTRY_KEYS:
            raise SamplerError("an index file has a malformed statement")
        m = _ITEM_ID.match(row["item_id"]) if isinstance(row["item_id"], str) else None
        if (m is None or row["session"] != m.group(1) or not isinstance(row["doc"], str)
                or not _is_int(row["line"]) or not _is_int(row["col"])
                or row["doc_type"] not in DOC_TYPES or not isinstance(row["cited"], bool)):
            raise SamplerError("an index file has a malformed statement")
        out.append(Entry(row["item_id"], row["session"], row["doc"], row["line"], row["col"],
                         row["doc_type"], row["cited"]))
    return batch, out, list(sess)


def read_prior_entries(paths: Sequence[str]) -> list[Entry]:
    entries: dict[str, Entry] = {}
    for path in paths:
        _, stmts, _ = read_index(path)
        for e in stmts:
            entries.setdefault(e.item_id, e)
    return list(entries.values())


# -- randomness: one seeded stream per purpose --------------------------------------------------
def _rng(seed: int, name: str) -> random.Random:
    """A stream of its own for ``name``: adding or changing a draw never moves another."""
    digest = hashlib.sha256(f"{STREAM_PREFIX}:{seed}:{name}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _below(rng: random.Random, n: int) -> int:
    return min(n - 1, int(rng.random() * n))


def _shuffle(items: list[T], rng: random.Random) -> None:
    """Fisher-Yates from ``random()`` alone: the order does not depend on the version's shuffle."""
    for i in range(len(items) - 1, 0, -1):
        j = _below(rng, i + 1)
        items[i], items[j] = items[j], items[i]


def _stratified(pool: Sequence[T], k: int, rng: random.Random, group_of: Callable[[T], str],
                groups: Sequence[str], dims: Sequence[Callable[[T], Hashable]],
                already: Iterable[T] = ()) -> list[T]:
    """Draw up to ``k`` of ``pool`` round-robin over ``groups`` (the rotation starts at a seeded
    point). Within a group take the member whose ``dims`` (in order) are least represented among
    what is picked already, a seeded choice among ties. ``pool`` comes in a deterministic order."""
    remaining = list(pool)
    counts = [Counter(d(x) for x in already) for d in dims]
    order = [g for g in groups if any(group_of(x) == g for x in remaining)]
    _shuffle(order, rng)
    picked: list[T] = []
    while len(picked) < k and remaining:
        progressed = False
        for g in order:
            if len(picked) >= k:
                break
            members = [x for x in remaining if group_of(x) == g]
            if not members:
                continue
            scored = [(tuple(c[d(x)] for c, d in zip(counts, dims)), x) for x in members]
            best = min(s for s, _ in scored)
            tied = [x for s, x in scored if s == best]
            chosen = tied[_below(rng, len(tied))]
            picked.append(chosen)
            remaining.remove(chosen)
            for c, d in zip(counts, dims):
                c[d(chosen)] += 1
            progressed = True
        if not progressed:
            break
    return picked


# -- statements, as the scorer's own extraction finds them --------------------------------------
def doc_type_of(path: str) -> str:
    """The document type, from the file name alone (nothing the scorer decides)."""
    stem = posixpath.basename(path).rsplit(".", 1)[0].lower().replace("_", "-").replace(" ", "-")
    if stem.startswith("readme"):
        return "readme"
    if "architecture" in stem:
        return "architecture"
    if "api-reference" in stem or stem in ("api", "api-ref"):
        return "api-reference"
    if "onboarding" in stem:
        return "onboarding"
    return "other"


@dataclass(frozen=True)
class Candidate:
    doc: str
    line: int
    col: int
    text: str
    cites: tuple[Citation, ...]
    section: str
    doc_type: str

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.doc, self.line, self.col)

    @property
    def cited(self) -> bool:
        return bool(self.cites)


@dataclass
class DocInfo:
    path: str
    doc_type: str
    headings: list[Heading]
    over_limit: bool


class SourceReader:
    """The lines of the files of one source tree, read once each. Only files the walk found as
    regular files are read (it never crosses a symbolic link), opened with ``O_NOFOLLOW``: a
    citation is resolved ONLY against that listing, never against the disk."""

    def __init__(self, listing: Listing) -> None:
        self._listing = listing
        self._cache: dict[str, list[str] | str] = {}

    def lines(self, rel: str) -> list[str] | str:
        """The file's lines, or a word: ``absent``, ``large``, ``binary`` or ``unreadable``."""
        got = self._cache.get(rel)
        if got is not None:
            return got
        size = self._listing.files.get(rel)
        result: list[str] | str
        if size is None:
            result = "absent"
        elif size > MAX_FILE_BYTES:
            result = "large"
        else:
            data = read_regular(self._listing.root, rel, MAX_FILE_BYTES)
            if data is None:
                result = "unreadable"
            elif len(data) > MAX_FILE_BYTES:
                result = "large"
            elif looks_binary(data):
                result = "binary"
            else:
                lines = data.decode("utf-8", errors="replace").split("\n")
                if lines and lines[-1] == "":
                    lines.pop()
                result = [ln.rstrip("\r") for ln in lines]
        self._cache[rel] = result
        return result


@dataclass
class Material:
    """What a session's two trees give, read once."""

    sid: str
    infos: list[DocInfo]
    candidates: list[Candidate]
    docs_listing: Listing
    src: Listing
    reader: SourceReader
    skipped_docs: int = 0
    duplicate_identities: int = 0


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def read_material(sessions_real: str, sid: str) -> Material:
    """Read ``SESSIONS/<sid>/docs`` and ``/src`` and find the statements the way
    ``planted.Corpus`` does: the units of the line-based reader with enough words (``MIN_WORDS``),
    skipping a document over its limit or with an undecodable byte, the column from ``str.find``
    of the unit in its first raw line. No support judgement is made."""
    base = os.path.join(sessions_real, sid)
    dirs = [base, os.path.join(base, "docs"), os.path.join(base, "src")]
    for d in dirs:
        if os.path.islink(d) or not os.path.isdir(d):
            raise SamplerError(f"session {sid}: a directory is missing (it needs docs/ and src/)")
    budget = Budget(TIME_BUDGET_SECONDS)
    try:
        docset = load_docs(dirs[1], budget)
        src = list_tree(dirs[2], budget)
    except (BudgetExceeded, ScoreInputError) as exc:
        raise SamplerError(f"session {sid}: its trees could not be read") from exc
    infos: list[DocInfo] = []
    cands: list[Candidate] = []
    seen: set[tuple[str, int, int]] = set()
    skipped = dupes = 0
    for doc in docset.docs:
        dtype = doc_type_of(doc.path)
        if doc.over_limit:
            infos.append(DocInfo(doc.path, dtype, [], True))
            skipped += 1
            continue
        parsed = parse_markdown(doc.path, doc.text)
        infos.append(DocInfo(doc.path, dtype, list(parsed.headings), False))
        if "\ufffd" in doc.text:
            skipped += 1
            continue
        lines = doc.text.split("\n")
        heading_lines = [h.line for h in parsed.headings]
        for u in parsed.units:
            if count_words(u.text) < MIN_WORDS[u.kind]:
                continue
            raw = lines[u.line - 1].rstrip("\r") if 0 < u.line <= len(lines) else ""
            key = (doc.path, u.line, raw.find(u.text))
            if key in seen:
                dupes += 1
                continue
            seen.add(key)
            idx = bisect_right(heading_lines, u.line) - 1
            section = _clip(parsed.headings[idx].text, MAX_SECTION_CHARS) if idx >= 0 else ""
            cands.append(Candidate(doc.path, u.line, key[2], u.text,
                                   tuple(find_citations(u.text)), section, dtype))
    cands.sort(key=lambda c: c.key)
    return Material(sid, infos, cands, docset.listing, src, SourceReader(src), skipped, dupes)


class Library:
    """The sessions read so far (each once), under the sessions directory."""

    def __init__(self, sessions_dir: str) -> None:
        self.root = os.path.realpath(sessions_dir)
        if not os.path.isdir(self.root):
            raise SamplerError("the sessions directory is not a directory")
        self._cache: dict[str, Material] = {}

    def get(self, sid: str) -> Material:
        if sid not in self._cache:
            self._cache[sid] = read_material(self.root, sid)
        return self._cache[sid]


# -- plans --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Item:
    item_id: str
    session: str
    cand: Candidate

    def entry(self) -> Entry:
        c = self.cand
        return Entry(self.item_id, self.session, c.doc, c.line, c.col, c.doc_type, c.cited)


@dataclass
class Plan:
    batch: str
    items: list[Item] = field(default_factory=list)
    sessions: list[str] = field(default_factory=list)
    order: list[str] | None = None
    short: list[dict[str, object]] = field(default_factory=list)
    notes: dict[str, int] = field(default_factory=dict)


def _natural(item_id: str) -> tuple[str, int]:
    sid, _, n = item_id.rpartition(":")
    return (sid, int(n))


def _draw_session(seed: int, info: SessionInfo, mat: Material, k: int, start: int,
                  taken: set[tuple[str, int, int]], already: Sequence[Candidate]) -> list[Item]:
    """``k`` statements of one session, numbered from ``start`` in document order."""
    pool = [c for c in mat.candidates if c.key not in taken]
    rng = _rng(seed, f"draw:{info.sid}:{start}")
    picked = _stratified(pool, min(k, len(pool)), rng, lambda c: c.doc_type, DOC_TYPES,
                         [lambda c: (c.doc, c.section), lambda c: c.cited], already)
    picked.sort(key=lambda c: c.key)
    return [Item(f"{info.sid}:{start + i}", info.sid, c) for i, c in enumerate(picked)]


def plan_base(split: Split, lib: Library, batch: str, side: str = "all") -> Plan:
    """The first draw of a batch: 4 statements per held-out session; every session gets a packet
    for its session grade."""
    chosen = [s for s in split.sessions if side == "all" or s.side == side]
    if not chosen:
        raise SamplerError("no session of the split is on the chosen side")
    plan = Plan(batch)
    for info in chosen:
        mat = lib.get(info.sid)
        plan.sessions.append(info.sid)
        for name, n in (("skipped_docs", mat.skipped_docs),
                        ("duplicate_identities", mat.duplicate_identities)):
            plan.notes[name] = plan.notes.get(name, 0) + n
        if info.side != "held_out":
            continue
        items = _draw_session(split.seed, info, mat, STATEMENTS_PER_SESSION, 1, set(), ())
        plan.items.extend(items)
        if len(items) < STATEMENTS_PER_SESSION:
            plan.short.append({"session": info.sid, "available": len(mat.candidates),
                               "drawn": len(items),
                               "missing": STATEMENTS_PER_SESSION - len(items)})
    return plan


def count_verdicts(rows: Sequence[RatedRow]) -> int:
    """First ratings of statements that carry a verdict (CANNOT JUDGE does not)."""
    return len({r.item_id for r in rows if r.kind == "statement" and r.label in VERDICT_LABELS})


def plan_topup(split: Split, lib: Library, batch: str, rows: Sequence[RatedRow],
               prior: Sequence[Entry]) -> Plan:
    """2 more statements per held-out session in session order, until the verdicts would reach
    150 (at most 20 more in all, over every earlier index), never one already drawn; the
    numbering continues the session's."""
    if not prior:
        raise SamplerError("a top-up needs the index of the batches drawn so far")
    plan = Plan(batch)
    verdicts = count_verdicts(rows)
    missing = max(0, TOPUP_TARGET - verdicts)
    room = max(0, TOPUP_MAX - sum(1 for e in prior if e.number > STATEMENTS_PER_SESSION))
    plan.notes.update({"verdicts_so_far": verdicts, "missing": missing, "room": room})
    budget = min(missing, room)
    held = [s for s in split.sessions if s.side == "held_out"]
    taken: dict[str, set[tuple[str, int, int]]] = {s.sid: set() for s in held}
    next_n: dict[str, int] = {s.sid: 1 for s in held}
    drawn_so_far: dict[str, list[Entry]] = {s.sid: [] for s in held}
    for e in prior:
        if e.session in taken:
            taken[e.session].add((e.doc, e.line, e.col))
            next_n[e.session] = max(next_n[e.session], e.number + 1)
            drawn_so_far[e.session].append(e)
    drawn = 0
    while drawn < budget:
        progressed = False
        for info in held:
            if drawn >= budget:
                break
            mat = lib.get(info.sid)
            by_key = {c.key: c for c in mat.candidates}
            seen = [by_key[(e.doc, e.line, e.col)] for e in drawn_so_far[info.sid]
                    if (e.doc, e.line, e.col) in by_key]
            k = min(TOPUP_PER_SESSION, room - drawn)
            items = _draw_session(split.seed, info, mat, k, next_n[info.sid],
                                  taken[info.sid], seen)
            for it in items:
                plan.items.append(it)
                taken[info.sid].add(it.cand.key)
                drawn_so_far[info.sid].append(it.entry())
            if items:
                next_n[info.sid] += len(items)
                drawn += len(items)
                progressed = True
        if not progressed:
            break
    plan.notes["drawn"] = drawn
    return plan


def _share(n: int) -> int:
    return 0 if n <= 0 else max(1, int(RERATE_SHARE * n + 0.5))


@dataclass(frozen=True)
class _Rated:
    entry: Entry
    cand: Candidate
    repo: str


def plan_rerate(split: Split, lib: Library, batch: str, rows: Sequence[RatedRow],
                prior: Sequence[Entry]) -> Plan:
    """About 25% of the items already rated, stratified as in protocol section 3, shuffled."""
    info = split.by_id()
    by_id = {e.item_id: e for e in prior}
    stmt_ids = sorted({r.item_id for r in rows if r.kind == "statement"}, key=_natural)
    sess_ids = sorted({r.item_id for r in rows if r.kind == "session"})
    if not stmt_ids and not sess_ids:
        raise SamplerError("the ratings files hold no rated item")
    pool: list[_Rated] = []
    keyed: dict[str, dict[tuple[str, int, int], Candidate]] = {}
    for item_id in stmt_ids:
        e = by_id.get(item_id)
        if e is None or e.session not in info:
            raise SamplerError("a rated statement is not in the earlier indexes")
        if e.session not in keyed:
            keyed[e.session] = {c.key: c for c in lib.get(e.session).candidates}
        cand = keyed[e.session].get((e.doc, e.line, e.col))
        if cand is None:
            raise SamplerError("a rated statement is not in its session's documents any more")
        pool.append(_Rated(e, cand, info[e.session].repo))
    for sid in sess_ids:
        if sid not in info:
            raise SamplerError("a rated session is not in the split")
    plan = Plan(batch)
    rng = _rng(split.seed, f"rerate:{batch}:statements")
    picked = _stratified(
        pool, _share(len(pool)), rng, lambda r: r.cand.doc_type, DOC_TYPES,
        [lambda r: r.repo, lambda r: (r.entry.session, r.cand.doc, r.cand.section),
         lambda r: r.cand.cited])
    picked.sort(key=lambda r: _natural(r.entry.item_id))
    plan.items = [Item(r.entry.item_id, r.entry.session, r.cand) for r in picked]
    rng = _rng(split.seed, f"rerate:{batch}:sessions")
    sess_pool = [info[sid] for sid in sess_ids]
    chosen = _stratified(sess_pool, _share(len(sess_pool)), rng, lambda s: s.side, SIDES,
                         [lambda s: s.repo])
    plan.sessions = sorted(s.sid for s in chosen)
    stmt_order = [i.item_id for i in plan.items]
    _shuffle(stmt_order, _rng(split.seed, f"rerate:{batch}:order:statements"))
    sess_order = list(plan.sessions)
    _shuffle(sess_order, _rng(split.seed, f"rerate:{batch}:order:sessions"))
    plan.order = stmt_order + sess_order
    plan.notes.update({"rated_statements": len(pool), "rated_sessions": len(sess_pool)})
    return plan


# -- packets ------------------------------------------------------------------------------------
_CITATION_NOTES = {
    "absent": "This path is not a file of the source tree.",
    "large": "The file is too large to show here.",
    "binary": "The file is binary and cannot be shown here.",
    "unreadable": "The file could not be read.",
}


def _citation_block(cite: Citation, reader: SourceReader, listing: Listing,
                    budget: list[int]) -> dict[str, object]:
    """One citation: its cited lines with ``CONTEXT_LINES`` each side (``c`` is true on a cited
    line), capped."""
    block: dict[str, object] = {"path": _clip(cite.path, MAX_PATH_CHARS), "start": cite.start,
                                "end": cite.end, "lines": [], "note": None}
    rel = normalise_rel(cite.path)
    if rel is None or rel not in listing.files:
        block["note"] = _CITATION_NOTES["absent"]
        return block
    got = reader.lines(rel)
    if isinstance(got, str):
        block["note"] = _CITATION_NOTES[got]
        return block
    n = len(got)
    notes: list[str] = []
    lo, hi = max(1, cite.start), min(n, cite.end)
    if cite.start > n or hi < lo:
        block["note"] = f"The file has {n} lines; the cited range is not inside it."
        return block
    if cite.end > n:
        notes.append(f"The file has {n} lines; the cited range ends after it.")
    if hi - lo + 1 > MAX_CITED_LINES:
        notes.append(f"The cited range has {hi - lo + 1} lines; "
                     f"the first {MAX_CITED_LINES} are shown.")
        hi = lo + MAX_CITED_LINES - 1
    first, last = max(1, lo - CONTEXT_LINES), min(n, hi + CONTEXT_LINES)
    shown: list[dict[str, object]] = []
    clipped = 0
    for i in range(first, last + 1):
        text = got[i - 1]
        if len(text) > MAX_LINE_CHARS:
            clipped += 1
            text = _clip(text, MAX_LINE_CHARS)
        if budget[0] < len(text):
            notes.append("The size cap of this packet was reached; "
                         "the lines after this point are not shown.")
            break
        budget[0] -= len(text)
        shown.append({"n": i, "t": text, "c": lo <= i <= hi})
    if clipped:
        notes.append(f"{clipped} long lines are cut at {MAX_LINE_CHARS} characters.")
    block["lines"] = shown
    block["note"] = " ".join(notes) or None
    return block


def _source_files(listing: Listing) -> tuple[list[str], int]:
    """Paths only, shallow ones first, capped."""
    paths = sorted(listing.files, key=lambda p: (p.count("/"), p))
    return [_clip(p, MAX_PATH_CHARS) for p in paths[:MAX_FILE_LIST]], len(paths)


def statement_packet(batch: str, item: Item, mat: Material) -> dict[str, object]:
    c = item.cand
    packet: dict[str, object] = {
        "version": VERSION, "kind": "statement", "item_id": item.item_id,
        "session": item.session, "batch": batch, "doc": _clip(c.doc, MAX_PATH_CHARS),
        "line": c.line, "col": c.col, "section": c.section,
        "text": _clip(c.text, MAX_STATEMENT_CHARS),
        "text_clipped": len(c.text) > MAX_STATEMENT_CHARS,
        "citations": [], "citations_total": len(c.cites), "note": None,
    }
    if c.cites:
        budget = [MAX_SOURCE_CHARS]
        packet["citations"] = [_citation_block(cite, mat.reader, mat.src, budget)
                               for cite in c.cites[:MAX_CITATIONS]]
    else:
        files, total = _source_files(mat.src)
        packet["source_files"] = files
        packet["source_files_total"] = total
        packet["note"] = ("This statement has no citation. Judge it against the source as a "
                          "whole: search the source tree of this session.")
    return packet


def session_packet(batch: str, info: SessionInfo, mat: Material) -> dict[str, object]:
    docs = []
    for d in mat.infos[:MAX_DOCS]:
        docs.append({
            "path": _clip(d.path, MAX_PATH_CHARS), "doc_type": d.doc_type,
            "over_limit": d.over_limit,
            "headings": [{"level": h.level, "line": h.line,
                          "text": _clip(h.text, MAX_HEADING_CHARS)}
                         for h in d.headings[:MAX_HEADINGS]],
            "headings_total": len(d.headings),
        })
    other = sorted(p for p in mat.docs_listing.files if not p.lower().endswith(".md"))
    files_in: Counter[str] = Counter()
    for rel in mat.src.files:
        if "/" in rel:
            files_in[rel.split("/", 1)[0]] += 1
    top: dict[str, dict[str, object]] = {}
    for rel in mat.src.dirs:
        if "/" not in rel:
            top[rel] = {"name": _clip(rel, MAX_PATH_CHARS), "kind": "dir",
                        "files": files_in.get(rel, 0)}
    for rel in mat.src.files:
        if "/" not in rel:
            top[rel] = {"name": _clip(rel, MAX_PATH_CHARS), "kind": "file", "files": 1}
    entries = [top[name] for name in sorted(top)]
    return {
        "version": VERSION, "kind": "session", "item_id": info.sid, "session": info.sid,
        "batch": batch, "repo": _clip(info.repo, 200),
        "docs_dir": f"{info.sid}/docs", "src_dir": f"{info.sid}/src",
        "documents": docs, "documents_total": len(mat.infos),
        "other_doc_files": [_clip(p, MAX_PATH_CHARS) for p in other[:MAX_DOC_FILES]],
        "other_doc_files_total": len(other),
        "source_top_level": entries[:MAX_TOP_LEVEL], "source_top_level_total": len(entries),
        "source_files_total": len(mat.src.files),
    }


# -- the output directory -----------------------------------------------------------------------
def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def check_out_dir(out: str, sessions_real: str) -> str:
    """The real path of a new or empty output directory that is not in the sessions tree, not
    around it and not in a git working tree (this repository or any other). Creates nothing."""
    if os.path.islink(out):
        raise SamplerError("the output directory must not be a symbolic link")
    real = os.path.realpath(out)
    if _inside(real, sessions_real) or _inside(sessions_real, real):
        raise SamplerError("the output directory must be outside the sessions tree")
    if _inside(real, REPO_ROOT):
        raise SamplerError("the output directory must be outside the repository")
    probe = real
    while True:
        if os.path.exists(os.path.join(probe, ".git")):
            raise SamplerError("the output directory must be outside any git working tree")
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if os.path.exists(real) and (not os.path.isdir(real) or os.listdir(real)):
        raise SamplerError("the output directory must be new or empty")
    return real


def packet_stem(item_id: str) -> str:
    """The file name (without ``.json``) of an item's packet: the colon of ``s021:1`` is ``_``."""
    return item_id.replace(":", "_")


def _dump(obj: object) -> bytes:
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return (text + "\n").encode("ascii")


def _write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def tree_hash(root: str) -> str:
    """SHA-256 over the sorted relative paths of every file under ``root`` with the SHA-256 of
    each: the one number that says the packets are byte-for-byte the same."""
    lines: list[str] = []
    for dirpath, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            with open(full, "rb") as fh:
                lines.append(f"{rel}\0{hashlib.sha256(fh.read()).hexdigest()}\n")
    return hashlib.sha256("".join(sorted(lines)).encode("utf-8")).hexdigest()


def write_plan(plan: Plan, split: Split, lib: Library, out_real: str) -> dict[str, object]:
    """Write index, packets, sessions, report (and order); return the counts and the two hashes."""
    info = split.by_id()
    items = sorted(plan.items, key=lambda i: _natural(i.item_id))
    sessions = sorted(plan.sessions)
    os.makedirs(out_real, exist_ok=True)
    index = {"version": VERSION, "batch": plan.batch,
             "statements": [i.entry().to_dict() for i in items], "sessions": sessions}
    index_bytes = _dump(index)
    _write(os.path.join(out_real, "index.json"), index_bytes)
    for it in items:
        _write(os.path.join(out_real, "packets", f"{packet_stem(it.item_id)}.json"),
               _dump(statement_packet(plan.batch, it, lib.get(it.session))))
    for sid in sessions:
        _write(os.path.join(out_real, "sessions", f"{sid}.json"),
               _dump(session_packet(plan.batch, info[sid], lib.get(sid))))
    if plan.order is not None:
        _write(os.path.join(out_real, "order.json"),
               _dump({"version": VERSION, "batch": plan.batch, "order": plan.order}))
    report = {"version": VERSION, "batch": plan.batch, "short_sessions": plan.short,
              "counts": dict(plan.notes)}
    _write(os.path.join(out_real, "report.json"), _dump(report))
    return {
        "statements": len(items), "sessions": len(sessions), "short_sessions": len(plan.short),
        "statements_short": sum(int(str(s["missing"])) for s in plan.short),
        "index_sha256": hashlib.sha256(index_bytes).hexdigest(),
        "packets_sha256": tree_hash(out_real),
    }


# -- the command line ---------------------------------------------------------------------------
def _flatten(groups: list[list[str]] | None) -> list[str]:
    return [p for g in (groups or []) for p in g]


def _batch_name(value: str) -> str:
    if not _BATCH.match(value):
        raise argparse.ArgumentTypeError(
            "a batch name is letters, digits, dot, underscore and hyphen, 64 at most")
    return value


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality.rating.sampler",
                                 description="Rating packets without scorer output.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("packets", "topup"):
        p = sub.add_parser(name)
        p.add_argument("--split", required=True)
        p.add_argument("--sessions", required=True)
        p.add_argument("--batch", required=True, type=_batch_name)
        p.add_argument("--out", required=True)
        p.add_argument("--prior-index", action="append", nargs="+", metavar="INDEX.json")
        if name == "packets":
            p.add_argument("--side", choices=("all",) + SIDES, default="all")
            p.add_argument("--rerate-of", action="append", nargs="+", metavar="RATINGS.csv")
        else:
            p.add_argument("--ratings", action="append", nargs="+", required=True,
                           metavar="RATINGS.csv")
    return ap


def run(argv: Sequence[str] | None = None) -> dict[str, object]:
    args = _parser().parse_args(argv)
    split = load_split(args.split)
    lib = Library(args.sessions)
    out_real = check_out_dir(args.out, lib.root)
    prior = read_prior_entries(_flatten(args.prior_index))
    if args.cmd == "topup":
        plan = plan_topup(split, lib, args.batch, read_ratings(_flatten(args.ratings)), prior)
        if not plan.items:
            return {"statements": 0, "sessions": 0, **plan.notes}
    elif args.rerate_of:
        if not prior:
            raise SamplerError("a re-rating needs the index of the batches rated (--prior-index)")
        plan = plan_rerate(split, lib, args.batch, read_ratings(_flatten(args.rerate_of)), prior)
    else:
        plan = plan_base(split, lib, args.batch, args.side)
    return write_plan(plan, split, lib, out_real)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        summary = run(argv)
    except SamplerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

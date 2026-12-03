"""Planted errors: put one known error into a copy of delivered documents (or of the source) and see whether the
scorer's affected component falls (release plan 5a, rating protocol section 5).

This is the benchmark's tool, not the scorer. Unlike the scorer it uses a SEEDED ``random.Random``: the same seed and
the same two trees give the same sites, the same choices among them and the same mutations. It never edits an input:
every plant is made in a temporary copy that is removed when the plant has been scored, also when scoring fails.

A *site* is a place where the error is meaningful: a statement that the scorer judges fully supported, a citation that
holds, a link that resolves, an identifier that is documented and defined once. A plant at a place that is already
wrong, or that no check reads, could not move a number and would only inflate the miss rate. The rest of each
definition (a name that exists nowhere in the source, a number absent from the cited window, a range that no longer
holds a statement's tokens) is stated in plain text terms, NOT in the scorer's terms, so the benchmark does not
grade the scorer with its own lookups.

A plant is MISSED when none of its class's expected components is measured in both runs (before and after) with a
strictly lower value after the plant. Whether the overall score fell, and which components turned not_measured, are
recorded apart and never count as a detection.

Classes 8 (negation) and 10 (a swapped edge) have NO expected component: they are limits of the scorer, planted so that
their size is known. Class 9 (a renamed diagram node) is read by A3, which looks up the identifier-shaped labels of a
diagram's nodes. Class 7 (a removed definition) expects a component PER VARIANT: A2 when the name is gone from the whole
source, A4 when a route key of the contract is removed (a route the documents still state), and none when the name is still
written elsewhere (a limit). Class 11 (an added definition) puts a route or a command that no document mentions into a copy
of the SOURCE and expects B1, whose set of items grew by one that is not covered. Nothing here prints a word of a document or
of the source: results are counts and ids.
"""

from __future__ import annotations

import html
import os
import random
import re
import stat
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import unquote

from ..verify.md_policy import _SCHEME
from .codespan import CODE_SPAN as _CODE_SPAN
from . import citations, diagrams, links
from . import tokens as tk
from .external_names import is_external
from .fs import (MAX_DOC_BYTES, MAX_FILE_BYTES, Budget, BudgetExceeded, Listing, ScoreInputError, is_binary_name,
                 list_tree, load_docs, looks_binary, normalise_rel, read_regular)
from .mdparse import INLINE_LINK, ParsedDoc, Unit, parse_markdown
from .model import MEASURED, NOT_MEASURED, Result
from .score import _mount_for, score as run_scorer
from .surface import _PY_RECV, _in_non_system_dir, _is_test_file
from .tokens import (CITATION_RE, Citation, IdentToken, count_words, find_citations, fragments, identifier_tokens,
                     named_by_citation, support_tokens)

PLANTED_VERSION = "DQP-0.3.0"        # names the classes, the site rules and the mutations together

MIN_SHIFT = 40                       # a range shifted "inside" the file moves by at least this many lines
DIAGRAM_EXTENSIONS = diagrams.DIAGRAM_EXTENSIONS    # one list: the scorer and the planter read the same diagram files
LIMIT_TOKEN_SCORER = "token_scorer"  # a fixed word: the scorer reads tokens, not meaning
LIMIT_NO_COMPONENT = "no_component"  # a fixed word: no component reads the edges of a diagram


class PlantError(Exception):
    """A plant could not be made or applied (a stale edit, an unreadable file). Never carries document text."""


# ── the classes ──────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class PlantClass:
    number: int
    key: str
    expected: tuple[str, ...]        # components that must fall; () means no component can see this class
    limit: str | None = None         # None, or why nothing is expected to move
    # per variant: the components that must fall for a plant of that variant (a variant not listed expects ``expected``);
    # () is a variant no component can see: a documented limit of the scorer, planted so that its size is known
    by_variant: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def expected_for(self, variant: str | None) -> tuple[str, ...]:
        for name, comps in self.by_variant:
            if name == variant:
                return comps
        return self.expected


CLASSES: tuple[PlantClass, ...] = (
    PlantClass(1, "wrong-identifier", ("A1b", "A2")),
    PlantClass(2, "wrong-number", ("A1b",)),
    PlantClass(3, "invented-file", ("A1a", "A2")),
    PlantClass(4, "shifted-range-in", ("A1b",)),
    PlantClass(5, "shifted-range-out", ("A1a",)),
    PlantClass(6, "broken-link", ("C1",)),
    PlantClass(7, "removed-definition", ("A2", "A4"), by_variant=(
        ("def-gone", ("A2",)), ("def-residual", ()), ("route-key", ("A4",)))),
    PlantClass(8, "negated-sentence", (), LIMIT_TOKEN_SCORER),
    PlantClass(9, "diagram-renamed-node", ("A3",)),
    PlantClass(10, "diagram-swapped-edge", (), LIMIT_NO_COMPONENT),
    PlantClass(11, "added-definition", ("B1",)),
)
CLASS_BY_KEY = {c.key: c for c in CLASSES}


# ── edits and plants ─────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Edit:
    """Replace ``line[start:end]`` (which must equal ``old``) by ``new`` on one line, or delete the whole line
    (``new is None``; then ``old`` is the whole line). ``target`` says which tree: ``docs`` or ``source``."""

    target: str
    path: str
    line: int
    start: int
    end: int
    old: str
    new: str | None


@dataclass(frozen=True)
class Plant:
    cls: str
    variant: str
    edits: tuple[Edit, ...]
    uid: str                 # stable, sortable; names the place, never printed by the bench


def _split_lines(text: str) -> list[str]:
    return text.split("\n")


def _edit_lines(lines: list[str], edits: Sequence[Edit]) -> None:
    """Apply the edits of ONE file to its lines, in place. Raises PlantError if the text is not what the site saw."""
    for e in sorted(edits, key=lambda x: (x.line, x.start), reverse=True):
        idx = e.line - 1
        if idx < 0 or idx >= len(lines):
            raise PlantError("edit outside the file")
        if e.new is None:
            if lines[idx] != e.old:
                raise PlantError("stale edit")
            del lines[idx]
        else:
            if lines[idx][e.start:e.end] != e.old:
                raise PlantError("stale edit")
            lines[idx] = lines[idx][:e.start] + e.new + lines[idx][e.end:]


def _by_file(edits: Sequence[Edit]) -> dict[tuple[str, str], list[Edit]]:
    out: dict[tuple[str, str], list[Edit]] = {}
    for e in edits:
        out.setdefault((e.target, e.path), []).append(e)
    return out


def _encoding(target: str) -> str:
    # the source is edited byte for byte (latin-1 maps every byte to one character); documents are UTF-8
    return "latin-1" if target == "source" else "utf-8"


def _read_exact(path: str) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PlantError("not a regular file")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _write_exact(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0))
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)


def apply_edits(roots: dict[str, str], edits: Sequence[Edit]) -> None:
    """Apply a plant's edits to the files under ``roots`` (target -> directory). Only ever called on a temporary copy."""
    for (target, rel), es in sorted(_by_file(edits).items()):
        root = roots[target]
        full = os.path.join(root, *rel.split("/"))
        if os.path.commonpath([os.path.realpath(root), os.path.realpath(full)]) != os.path.realpath(root):
            raise PlantError("path leaves the copy")
        enc = _encoding(target)
        try:
            text = _read_exact(full).decode(enc)
            lines = _split_lines(text)
            _edit_lines(lines, es)
            _write_exact(full, "\n".join(lines).encode(enc))
        except (OSError, UnicodeError) as exc:
            raise PlantError(type(exc).__name__) from exc


# ── randomness: one stream per (seed, class, place), so adding a site never reshuffles another ───────────────
_SEED_TAG = "dq-planted-1"
_CONSONANTS = "bcdfghjklmnpqrstvwxz"      # no vowels: a mangled name never turns into a real word


def _rng(seed: int, *parts: str) -> random.Random:
    # a str seed is hashed with SHA-512 by Random.seed (version 2), so it does not depend on PYTHONHASHSEED
    return random.Random("|".join((_SEED_TAG, str(seed)) + parts))


def _pick(rng: random.Random, n: int) -> int:
    # random() is the one method the random module promises to keep stable across versions
    return min(n - 1, int(rng.random() * n))


def _suffix(rng: random.Random, n: int = 3) -> str:
    return "".join(_CONSONANTS[_pick(rng, len(_CONSONANTS))] for _ in range(n))


def _shuffled(rng: random.Random, items: Sequence[int]) -> list[int]:
    return [v for _, v in sorted((rng.random(), v) for v in items)]


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _shape(value: str) -> str:
    if value.upper() == value and any(ch.isalpha() for ch in value):
        return "env"
    if "_" in value:
        return "snake"
    if value == value.lower():
        return "word"
    return "camel"


def mangle_ident(value: str, rng: random.Random) -> str:
    """A name of the same shape as ``value`` (so the scorer's tokenizer takes it for an identifier) that is not ``value``."""
    suf = _suffix(rng)
    shape = _shape(value)
    if shape == "env":
        return f"{value}_{suf.upper()}"
    if shape == "snake":
        return f"{value}_{suf}"
    if shape == "word":
        return value + suf
    return value + suf.capitalize()


def _word_re(value: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])")


def _mask(text: str) -> str:
    """``text`` with citations, link targets and URLs blanked, same length: positions found in it are positions in ``text``."""
    buf = list(text)
    spans = [(c.pos, tk._citation_end(text, c.pos)) for c in find_citations(text)]
    for rx in (tk._LINK_TARGET, tk._URL):
        spans.extend(m.span() for m in rx.finditer(text))
    for a, b in spans:
        for i in range(a, b):
            buf[i] = " "
    return "".join(buf)


def _blank_code(text: str) -> str:
    return _CODE_SPAN.sub(lambda m: " " * len(m.group(0)), text)


# ── the corpus: what a run knows about the two trees ─────────────────────────────────────────────────────────
@dataclass
class Stmt:
    doc: str
    index: int                       # position in ParsedDoc.units
    unit: Unit
    cites: tuple[Citation, ...]
    col: int                         # column of the statement in its line; -1 when it is not on one line
    tokens: list[str] = field(default_factory=list)
    score: float | None = None       # the scorer's own score for the statement (None: no citation, no token, unreadable)
    window: str = ""                 # the text of the cited lines +-5 (what the scorer compares the tokens with)


class Corpus:
    """The documents and the source as read once at the start. Nothing here writes."""

    def __init__(self, docs_dir: str, source_dir: str, docs_mount: str | None = None) -> None:
        budget = Budget()
        try:
            self.docset = load_docs(docs_dir, budget)
            self.source: Listing = list_tree(source_dir, budget)
        except BudgetExceeded as exc:          # the trees are too big to walk in the scorer's own time limit
            raise ScoreInputError("BudgetExceeded") from exc
        self.mount, self.inside = _mount_for(self.docset.listing.root, self.source.root, docs_mount)
        self.parsed: dict[str, ParsedDoc] = {}
        self.texts: dict[str, str] = {}
        self.lines: dict[str, list[str]] = {}
        for d in self.docset.docs:
            if d.over_limit or "\ufffd" in d.text:      # an unreadable byte: columns could not be trusted
                continue
            self.texts[d.path] = d.text
            self.lines[d.path] = _split_lines(d.text)
            self.parsed[d.path] = parse_markdown(d.path, d.text)
        self.files = citations.SourceFiles(self.source)
        self._source_texts: list[tuple[str, str]] | None = None
        self._source_blob: str | None = None
        self._blob: str | None = None
        self._segments: set[str] | None = None
        self.stmts: list[Stmt] = self._statements()

    # -- source text ------------------------------------------------------------------------------------------
    def source_texts(self) -> list[tuple[str, str]]:
        """(path, text) of every file the identifier index would read (latin-1 text: one character per byte)."""
        if self._source_texts is None:
            out: list[tuple[str, str]] = []
            prefix = self.inside or None
            for rel in sorted(self.source.files):
                if self.source.files[rel] > MAX_FILE_BYTES or is_binary_name(rel):
                    continue
                if prefix and (rel == prefix or rel.startswith(prefix + "/")):
                    continue
                data = read_regular(self.source.root, rel, MAX_FILE_BYTES)
                if data is None or len(data) > MAX_FILE_BYTES or looks_binary(data):
                    continue
                out.append((rel, data.decode("latin-1")))
            self._source_texts = out
        return self._source_texts

    def blob(self) -> str:
        """All source text and all document text, lower case: a name absent from it exists nowhere."""
        if self._blob is None:
            parts = [t for _, t in self.source_texts()] + list(self.texts.values())
            parts.extend(self.diagram_texts().values())
            self._blob = "\n".join(parts).lower()
        return self._blob

    def in_source(self, name: str) -> bool:
        """Is ``name`` a whole word (case as written) of some text file of the source? Plain text, not the scorer's lookup."""
        if self._source_blob is None:
            self._source_blob = "\n".join(t for _, t in self.source_texts())
        return _word_re(name).search(self._source_blob) is not None

    def novel(self, name: str) -> bool:
        return bool(name) and name.lower() not in self.blob()

    def segments(self) -> set[str]:
        """Every file and directory name of either tree: a path segment outside this set names nothing that exists."""
        if self._segments is None:
            segs: set[str] = set()
            for listing in (self.source, self.docset.listing):
                for p in listing.files.keys() | listing.dirs:
                    segs.update(p.split("/"))
            self._segments = segs
        return self._segments

    def diagram_texts(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in sorted(self.docset.listing.files):
            if rel.rpartition(".")[2].lower() not in DIAGRAM_EXTENSIONS:
                continue
            data = read_regular(self.docset.listing.root, rel, MAX_DOC_BYTES)
            if data is None or len(data) > MAX_DOC_BYTES:
                continue
            try:
                out[rel] = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
        return out

    # -- statements -------------------------------------------------------------------------------------------
    def _statements(self) -> list[Stmt]:
        out: list[Stmt] = []
        for path, doc in self.parsed.items():
            lines = self.lines[path]
            for idx, u in enumerate(doc.units):
                if count_words(u.text) < citations.MIN_WORDS[u.kind]:
                    continue
                cites = tuple(find_citations(u.text))
                raw = lines[u.line - 1].rstrip("\r") if 0 < u.line <= len(lines) else ""
                st = Stmt(path, idx, u, cites, raw.find(u.text))
                if cites:
                    st.tokens = support_tokens(u.text)
                    if st.tokens:
                        st.score = citations.support_score(st.tokens, cites, self.files)
                        st.window = _window_of(cites, self.files)
                out.append(st)
        return out

    def supported(self) -> list[Stmt]:
        """Statements on one line that the scorer judges fully supported: the only ones a plant can make worse."""
        return [s for s in self.stmts if s.col >= 0 and s.score == 1.0]


def _window_of(cites: Sequence[Citation], files: citations.SourceFiles) -> str:
    out: list[str] = []
    for c in cites:
        if files.check(c) != citations.OK:
            continue
        rel = normalise_rel(c.path)
        st = files.text(rel) if rel is not None else None
        if st is not None:
            out.append(st.window(c.start, c.end))
    return " ".join(out)


# ── accounting: every candidate is either a site or excluded for one fixed reason ────────────────────────────
# The words below are the whole vocabulary of exclusions. A candidate is a place where a plant of the class could be
# made before any rule of the class is applied; a site is a candidate that passed every rule. Rules are never changed
# to make a count look better: a new rule is a new PLANTED_VERSION (README).
REASONS: tuple[str, ...] = (
    # about the statement that hosts the plant (classes 1, 2, 4, 8)
    "uncited",                   # the statement carries no citation
    "untestable",                # it is cited but has no name, number or quotation for A1b to check
    "unverifiable",              # every cited file is unreadable (over the size limit, binary)
    "baseline_not_full",         # the scorer already scores it below 1: nothing to make worse
    "multi_line",                # it is not on one line of its file, so no column can be edited safely
    # about the token or the place inside it
    "external_name", "placeholder_token", "bad_shape", "not_a_token", "no_surface_match", "not_in_cited_lines",
    "only_token_is_cited_path",  # the statement's only tokens are the cited file's own path or directory
    "no_new_name", "no_replacement", "not_well_formed",
    # about a citation
    "line_not_raw", "citation_not_holding", "file_unreadable", "no_valid_range", "token_in_second_citation",
    # about a path named in the text
    "not_in_source", "no_editable_segment",
    # about a link
    "not_relative", "url_not_plain", "anchor_only_link", "does_not_resolve", "new_target_resolves", "line_anchor",
    "target_is_directory", "target_not_markdown", "anchor_not_found", "no_new_anchor",
    # about a definition
    "no_definition_found", "not_unique_definition", "route_not_documented",
    # about a sentence and a diagram
    "no_auxiliary", "tokens_changed", "no_edge", "self_edge", "edge_not_parsed",
    "handle_only",               # the name is only a handle: the node shows another text, so renaming it changes no label
    # about an added definition
    "not_system_code",           # a file the scorer does not read as the system (tests, docs, examples, vendored, build output)
    "no_host_shape",             # the host line has no indented operation below it, so a route cannot be added beside it
    "receiver_not_read",         # a route decorator on a name the scorer does not take for a router: it reads none in this file
)
_REASON_SET = frozenset(REASONS)


@dataclass
class Found:
    """What a generator found: the plants, how many candidates it looked at, and why the others are not sites."""

    plants: list[Plant] = field(default_factory=list)
    candidates: int = 0
    excluded: Counter[str] = field(default_factory=Counter)

    def add(self, outcome: Plant | str, n: int = 1) -> None:
        """A candidate ends here: a Plant is a site, a reason word is an exclusion (``n`` candidates for one reason)."""
        if isinstance(outcome, Plant):
            self.plants.append(outcome)
            self.candidates += 1
            return
        if outcome not in _REASON_SET:
            raise ValueError("unknown reason word")
        if n > 0:                                   # a reason that excluded nothing is not listed
            self.candidates += n
            self.excluded[outcome] += n


def host_reason(st: Stmt) -> str | None:
    """Why a statement cannot host a plant that the scorer could see (None: it can). Mirrors ``Corpus.supported``."""
    if not st.cites:
        return "uncited"
    if not st.tokens:
        return "untestable"
    if st.score is None:
        return "unverifiable"
    if st.score != 1.0:
        return "baseline_not_full"
    if st.col < 0:
        return "multi_line"
    return None


def population(c: Corpus) -> dict[str, object]:
    """The statements of the documents and which of them can host a plant. Counts only."""
    why = Counter(host_reason(s) or "eligible" for s in c.stmts)
    found = sum(1 for p in c.docset.listing.files if p.rpartition(".")[2].lower() in DIAGRAM_EXTENSIONS)
    return {
        "statements": len(c.stmts),
        "cited": sum(1 for s in c.stmts if s.cites),
        "testable": sum(1 for s in c.stmts if s.score is not None),
        "fully_supported": sum(1 for s in c.stmts if s.score == 1.0),
        "eligible_hosts": why["eligible"],
        "not_eligible": {k: why[k] for k in ("uncited", "untestable", "unverifiable", "baseline_not_full", "multi_line")},
        "documents": len(c.docset.docs), "documents_skipped": len(c.docset.docs) - len(c.parsed),
        "diagram_sources": found, "diagram_sources_skipped": found - len(c.diagram_texts()),
    }


# ── class 1: wrong identifier ────────────────────────────────────────────────────────────────────────────────
# Candidate: each distinct identifier-kind token of each statement (cited or not, supported or not).
def _identifier_site(c: Corpus, st: Stmt, v: str, masked: str, seed: int) -> Plant | str:
    if is_external(v):
        return "external_name"
    if fragments(v) is not None:
        return "placeholder_token"
    if len(v) < 3 or not _IDENT.match(v):
        return "bad_shape"
    rx = _word_re(v)
    m = rx.search(masked)
    if m is None:
        return "no_surface_match"
    if rx.search(st.window) is None:                 # it must be in the cited lines (plain whole-word search)
        return "not_in_cited_lines"
    uid = f"{st.doc}:{st.unit.line:06d}:{st.col + m.start():06d}"
    rng = _rng(seed, "wrong-identifier", uid)
    new = next((cand for cand in (mangle_ident(v, rng) for _ in range(12)) if c.novel(cand)), None)
    if new is None:
        return "no_new_name"
    new_text = st.unit.text[:m.start()] + new + st.unit.text[m.end():]
    if new not in {t.value for t in identifier_tokens(new_text) if t.kind == "ident"}:
        return "not_well_formed"            # the mangled name would not be taken for an identifier at all
    if not any(new in t for t in support_tokens(new_text)):
        return "not_well_formed"
    edit = Edit("docs", st.doc, st.unit.line, st.col + m.start(), st.col + m.end(), v, new)
    return Plant("wrong-identifier", _shape(v), (edit,), uid)


def _sites_wrong_identifier(c: Corpus, seed: int) -> Found:
    found = Found()
    for st in c.stmts:
        why = host_reason(st)
        masked = _mask(st.unit.text) if why is None else ""
        seen: set[str] = set()
        for tok in identifier_tokens(st.unit.text):
            v = tok.value
            if tok.kind != "ident" or v in seen:
                continue
            seen.add(v)
            found.add(why or _identifier_site(c, st, v, masked, seed))
    return found


# ── class 2: wrong number ────────────────────────────────────────────────────────────────────────────────────
# Candidate: each distinct integer of two to nine digits written in a statement.
_INT = re.compile(r"(?<![\w.,])\d{2,9}(?!\w|[.,]\d)")
_DELTAS = (1, 2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47)


def _number_in(value: str, text: str) -> bool:
    return re.search(r"(?<![\w.])" + re.escape(value) + r"(?!\w)", text) is not None


def _number_site(st: Stmt, m: re.Match[str], seed: int) -> Plant | str:
    v = m.group(0)
    if v not in st.tokens:
        return "not_a_token"
    if not _number_in(v, st.window):
        return "not_in_cited_lines"
    uid = f"{st.doc}:{st.unit.line:06d}:{st.col + m.start():06d}"
    rng = _rng(seed, "wrong-number", uid)
    new = None
    for i in _shuffled(rng, range(len(_DELTAS))):
        cand = str(int(v) + _DELTAS[i])
        if len(cand) >= 2 and cand != v and not _number_in(cand, st.window):
            new = cand
            break
    if new is None:
        return "no_replacement"
    new_text = st.unit.text[:m.start()] + new + st.unit.text[m.end():]
    if new not in support_tokens(new_text):
        return "not_well_formed"
    edit = Edit("docs", st.doc, st.unit.line, st.col + m.start(), st.col + m.end(), v, new)
    return Plant("wrong-number", "integer", (edit,), uid)


def _sites_wrong_number(c: Corpus, seed: int) -> Found:
    found = Found()
    for st in c.stmts:
        why = host_reason(st)
        seen: set[str] = set()
        for m in _INT.finditer(_mask(st.unit.text)):
            if m.group(0) in seen:
                continue
            seen.add(m.group(0))
            found.add(why or _number_site(st, m, seed))
    return found


# ── class 3: invented file ───────────────────────────────────────────────────────────────────────────────────
# Candidates: each citation written in the documents, and each distinct file, directory or slash path named in a line.
_NAME_VARIANTS = ("s", "_utils", "_v2", "_helpers", "_core", "_base", "_impl")


def invent_name(c: Corpus, base: str, rng: random.Random, *, keep_extension: bool) -> str | None:
    """A plausible name that no file or directory of either tree has and that no text mentions, or None."""
    stem, dot, ext = base.rpartition(".")
    if keep_extension and dot and stem and not base.startswith("."):
        build: Callable[[str], str] = lambda v: f"{stem}{v}.{ext}"
    elif keep_extension and base.startswith("Dockerfile"):
        build = lambda v: f"{base}.{v.strip('_')}"
    elif keep_extension:
        return None
    else:
        build = lambda v: f"{base}{v}"
    start = _pick(rng, len(_NAME_VARIANTS))
    options = [_NAME_VARIANTS[(start + i) % len(_NAME_VARIANTS)] for i in range(len(_NAME_VARIANTS))]
    options.extend("_" + _suffix(rng) for _ in range(6))
    for v in options:
        cand = build(v)
        if cand not in c.segments() and c.novel(cand):
            return cand
    return None


_PATH_SURFACE_BEFORE = r"(?<![\w/.@+~:%$-])"


def _cited_path_site(c: Corpus, path: str, n: int, raw: str, cit: Citation, seed: int) -> Plant | str:
    if c.files.check(cit) != citations.OK:
        return "citation_not_holding"
    d, _, base = cit.path.rpartition("/")
    uid = f"{path}:{n:06d}:{cit.pos:06d}:cited"
    new_base = invent_name(c, base, _rng(seed, "invented-file", uid), keep_extension=True)
    if new_base is None:
        return "no_new_name"
    new = f"{d}/{new_base}" if d else new_base
    new_line = raw[:cit.pos] + new + raw[cit.pos + len(cit.path):]
    if len(find_citations(new_line)) != len(find_citations(raw)):
        return "not_well_formed"
    return Plant("invented-file", "cited-path",
                 (Edit("docs", path, n, cit.pos, cit.pos + len(cit.path), cit.path, new),), uid)


def _named_path_site(c: Corpus, path: str, n: int, text: str, base_col: int, masked: str, tok: IdentToken,
                     suffixes: set[str], seed: int) -> Plant | str:
    v = tok.value
    if v not in suffixes:
        return "not_in_source"
    d, _, last = v.rpartition("/")
    if not last:
        return "no_editable_segment"
    # every place the token is written, tried in order; the first whose edit puts the new name in and takes
    # exactly one of the old one out is the site (a directory name also starts a longer path: ``pkg/a.py``)
    surface = _PATH_SURFACE_BEFORE + r"(?:\./)?(" + re.escape(v) + r")(?:/(?![\w@+~-])|(?![\w@+~/-]))"
    reason = "no_surface_match"
    for m in re.finditer(surface, masked):
        uid = f"{path}:{n:06d}:{base_col + m.start(1):06d}:named"
        new_last = invent_name(c, last, _rng(seed, "invented-file", uid), keep_extension=tok.kind == "file")
        if new_last is None:
            return "no_new_name"
        new = f"{d}/{new_last}" if d else new_last
        new_text = text[:m.start(1)] + new + text[m.end(1):]
        got = Counter((t.kind, t.value) for t in identifier_tokens(new_text))
        was = Counter((t.kind, t.value) for t in identifier_tokens(text))
        if got[(tok.kind, new)] != 1 or got[(tok.kind, v)] != was[(tok.kind, v)] - 1:
            reason = "not_well_formed"
            continue
        return Plant("invented-file", "named-path", (Edit(
            "docs", path, n, base_col + m.start(1), base_col + m.end(1), v, new),), uid)
    return reason


def _sites_invented_file(c: Corpus, seed: int) -> Found:
    found = Found()
    suffixes = c.source.suffix_paths()
    for path, doc in c.parsed.items():
        lines = c.lines[path]
        # (a) a citation whose file exists: its path is replaced by one that does not
        for n, line in doc.lines:
            raw = lines[n - 1]
            if raw.rstrip("\r") != line:
                found.add("line_not_raw", len(find_citations(line)))
                continue
            for cit in find_citations(raw):
                found.add(_cited_path_site(c, path, n, raw, cit, seed))
        # (b) a repository path that the text names (not a citation): the last segment is replaced
        for n, text in doc.body:
            raw = lines[n - 1].rstrip("\r")
            base_col = raw.find(text)
            masked = _mask(text)
            seen: set[str] = set()
            for tok in identifier_tokens(text):
                if tok.kind not in ("file", "dir", "slash") or tok.value in seen:
                    continue
                seen.add(tok.value)
                found.add("line_not_raw" if base_col < 0 else
                          _named_path_site(c, path, n, text, base_col, masked, tok, suffixes, seed))
    return found


# ── classes 4 and 5: shifted citation ranges ─────────────────────────────────────────────────────────────────
def _range_edit(path: str, line: int, col: int, text: str, pos: int, new_start: int, new_end: int) -> Edit | None:
    """The edit that rewrites the line numbers of the citation found at ``pos`` in ``text`` (which starts at ``col``)."""
    m = CITATION_RE.match(text, pos)
    if m is None:
        return None
    single = m.group("b") is None
    new = str(new_start) if single else f"{new_start}-{new_end}"
    return Edit("docs", path, line, col + m.start("a"), col + m.end(), text[m.start("a"):m.end()], new)


def _held(token: str, window: str) -> bool:
    """Is the token in the text as a whole word, ignoring case? (plain search: not the scorer's lookup)"""
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])", window, re.I) is not None


def _name_forms(token: str) -> set[str]:
    """The spellings a reader takes for one name: as written, kebab and snake case, a path's last segment and its stem."""
    t = token.lower()
    forms = {t, t.replace("-", "_"), t.replace("_", "-")}
    if "/" in t or "." in t:
        base = t.rstrip("/").rsplit("/", 1)[-1]
        forms.add(base)
        stem = base.rpartition(".")[0] if "." in base[1:] else ""
        if len(stem) >= 4:
            forms.add(stem)
    return {f for f in forms if f}


def _no_held_reason(c: Corpus, st: Stmt) -> str:
    """Why none of a fully supported statement's tokens is held by the cited lines in the plain sense."""
    plain = [t for t in st.tokens if fragments(t) is None]
    if not plain:
        return "placeholder_token"
    cited = [r for ct in st.cites if c.files.check(ct) == citations.OK and (r := normalise_rel(ct.path)) is not None]
    if all(named_by_citation(t, cited) for t in plain):
        return "only_token_is_cited_path"
    return "not_in_cited_lines"


def _shift_in_site(c: Corpus, st: Stmt, ci: int, forms: list[str], seed: int) -> Plant | str:
    cit = st.cites[ci]
    if c.files.check(cit) != citations.OK:
        return "citation_not_holding"
    rel = normalise_rel(cit.path)
    text = c.files.text(rel) if rel is not None else None
    if text is None:
        return "file_unreadable"
    nl = text.nlines
    options = list(range(MIN_SHIFT, nl - cit.end + 1)) + [-d for d in range(MIN_SHIFT, cit.start)]
    if not options:
        return "no_valid_range"
    uid = f"{st.doc}:{st.unit.line:06d}:{st.col + cit.pos:06d}"
    rng = _rng(seed, "shifted-range-in", uid)
    others = " ".join(_window_of([o], c.files) for oi, o in enumerate(st.cites) if oi != ci).lower()
    chosen: int | None = None
    for k in _shuffled(rng, range(len(options)))[:16]:
        d = options[k]
        if all(not ln.strip() for ln in text.lines[cit.start + d - 1: cit.end + d]):
            continue            # a blank range is a different error (A1a sees it): not a shifted range
        new_window = (text.window(cit.start + d, cit.end + d) + " " + others).lower()
        if all(f not in new_window for f in forms):      # no spelling of a token that was held is there any more
            chosen = d
            break
    if chosen is None:
        return "token_in_second_citation" if any(f in others for f in forms) else "no_valid_range"
    edit = _range_edit(st.doc, st.unit.line, st.col, st.unit.text, cit.pos, cit.start + chosen, cit.end + chosen)
    if edit is None:
        return "not_well_formed"
    return Plant("shifted-range-in", "forward" if chosen > 0 else "backward", (edit,), uid)


def _sites_shifted_in(c: Corpus, seed: int) -> Found:
    """A citation whose lines hold some token of the statement is moved 40 or more lines inside the same file, to lines
    that hold none of the tokens that were there. Tokens with a placeholder (``docugen-ENV-box``) and tokens that only
    name the cited file are not counted as held: the lines do not hold them, so moving the range could not unhold them.
    Candidate: each citation written in a statement."""
    found = Found()
    for st in c.stmts:
        if not st.cites:
            continue
        why = host_reason(st)
        held = [] if why else [t for t in st.tokens if fragments(t) is None and _held(t, st.window)]
        if why is None and not held:
            why = _no_held_reason(c, st)
        if why:
            found.add(why, len(st.cites))
            continue
        forms = [f for t in held for f in _name_forms(t)]
        for ci in range(len(st.cites)):
            found.add(_shift_in_site(c, st, ci, forms, seed))
    return found


def _sites_shifted_out(c: Corpus, seed: int) -> Found:
    """Candidate: each citation written in the documents."""
    found = Found()
    for path, doc in c.parsed.items():
        lines = c.lines[path]
        for n, line in doc.lines:
            raw = lines[n - 1]
            if raw.rstrip("\r") != line:
                found.add("line_not_raw", len(find_citations(line)))
                continue
            for cit in find_citations(raw):
                if c.files.check(cit) != citations.OK:
                    found.add("citation_not_holding")
                    continue
                rel = normalise_rel(cit.path)
                text = c.files.text(rel) if rel is not None else None
                if text is None:
                    found.add("file_unreadable")
                    continue
                uid = f"{path}:{n:06d}:{cit.pos:06d}"
                rng = _rng(seed, "shifted-range-out", uid)
                start = text.nlines + 1 + _pick(rng, 20)
                edit = _range_edit(path, n, 0, raw, cit.pos, start, start + (cit.end - cit.start))
                found.add("not_well_formed" if edit is None else Plant("shifted-range-out", "beyond-end", (edit,), uid))
    return found


# ── class 6: broken link ─────────────────────────────────────────────────────────────────────────────────────
# Candidates: for each inline link, its target; and, for a plain relative link that has a fragment, its anchor.
class _Anchors:
    """The anchors of a Markdown target, read as the scorer reads them (links.anchors_of)."""

    def __init__(self, c: Corpus) -> None:
        self.c = c
        self.cache: dict[tuple[str, str], set[str] | None] = {}

    def of(self, where: str, rel: str) -> set[str] | None:
        key = (where, rel)
        if key not in self.cache:
            got: set[str] | None = None
            if rel.lower().endswith(".md"):
                if where == "docs" and rel in self.c.parsed:
                    got = links.anchors_of(self.c.parsed[rel])
                elif where == "src" and rel in self.c.source.files:
                    data = read_regular(self.c.source.root, rel, MAX_DOC_BYTES)
                    if data is not None and len(data) <= MAX_DOC_BYTES:
                        got = links.anchors_of(parse_markdown(rel, data.decode("utf-8", errors="replace")))
            self.cache[key] = got
        return self.cache[key]


def _novel_anchor(frag: str, have: set[str], rng: random.Random) -> str | None:
    options = [frag + "s", frag + "-section", frag[:-1] if len(frag) > 3 else "", "x-" + frag]
    start = _pick(rng, len(options))
    for i in range(len(options)):
        cand = options[(start + i) % len(options)]
        if cand and cand not in have and not links._LINE_ANCHOR.fullmatch(cand):
            return cand
    return None


def _sites_broken_link(c: Corpus, seed: int) -> Found:
    found = Found()
    anchors = _Anchors(c)
    for path, doc in c.parsed.items():
        lines = c.lines[path]
        own = links.anchors_of(doc)
        for n, line in doc.lines:
            raw = lines[n - 1]
            matches = list(INLINE_LINK.finditer(_blank_code(line)))
            if raw.rstrip("\r") != line:
                found.add("line_not_raw", len(matches))
                continue
            for m in matches:
                url = m.group(2)
                if url.startswith(("//", "/")) or _SCHEME.match(url.lower()):
                    found.add("not_relative")
                    continue
                target, _, frag = url.partition("#")
                if (unquote(html.unescape(url)).strip() != url or not url or "?" in target or frag != frag.lower()
                        or frag.startswith("user-content-")):
                    found.add("url_not_plain")
                    continue
                a, _b = m.span(2)
                uid = f"{path}:{n:06d}:{a:06d}"
                rng = _rng(seed, "broken-link", uid)
                if not target:
                    found.add("anchor_only_link")                     # the target candidate: nothing to break in it
                    if frag:
                        if frag not in own:
                            found.add("anchor_not_found")
                        elif links._LINE_ANCHOR.fullmatch(frag):
                            found.add("line_anchor")
                        else:
                            new_frag = _novel_anchor(frag, own, rng)
                            found.add("no_new_anchor" if not new_frag else Plant("broken-link", "anchor", (Edit(
                                "docs", path, n, a + 1, a + 1 + len(frag), frag, new_frag),), uid + ":a"))
                    continue
                resolved = links._resolve(path, target, c.docset.listing, c.source, c.mount)
                if resolved is None or isinstance(resolved, str):
                    found.add("does_not_resolve", 2 if frag else 1)
                    continue
                where, rel, is_dir = resolved
                # (a) the target: its last segment becomes a name that resolves to nothing
                body = target.rstrip("/")
                head, _, last = body.rpartition("/")
                if last in ("", ".", ".."):
                    found.add("no_editable_segment")
                else:
                    new_last = invent_name(c, last, rng, keep_extension="." in last and not last.startswith("."))
                    if new_last is None:
                        new_last = last + "_" + _suffix(rng)
                    new_target = (f"{head}/{new_last}" if head else new_last) + target[len(body):]
                    if links._resolve(path, new_target, c.docset.listing, c.source, c.mount) is None:
                        found.add(Plant("broken-link", "target", (Edit(
                            "docs", path, n, a, a + len(target), target, new_target),), uid + ":t"))
                    else:
                        found.add("new_target_resolves")
                # (b) the anchor of a link that resolves, when the target is a Markdown file that has it
                if frag:
                    if links._LINE_ANCHOR.fullmatch(frag):
                        found.add("line_anchor")
                    elif is_dir:
                        found.add("target_is_directory")
                    else:
                        have = anchors.of(where, rel)
                        if have is None:
                            found.add("target_not_markdown")
                        elif frag not in have:
                            found.add("anchor_not_found")
                        else:
                            new_frag = _novel_anchor(frag, have, rng)
                            found.add("no_new_anchor" if not new_frag else Plant("broken-link", "anchor", (Edit(
                                "docs", path, n, a + len(target) + 1, a + len(url), frag, new_frag),), uid + ":a"))
    return found


# ── class 7: removed definition (in a copy of the SOURCE) ────────────────────────────────────────────────────
# Candidates: each distinct identifier the documents name (as A2 reads them), and each OpenAPI path key.
_DEF_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?"
               r"(?:function\b|\(|[A-Za-z_$][\w$]*\s*=>)"),
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\("),
)
_DOC_EXTENSIONS = frozenset({"md", "mdx", "rst", "txt", "adoc"})
_ROUTE_KEY = re.compile(r"^(?P<ind>[ \t]{1,8})(?P<q>['\"]?)(?P<route>/\S*?)(?P=q):\s*$")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _norm_route(route: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", route).rstrip("/") or "/"


def _sites_removed_definition(c: Corpus, seed: int) -> Found:
    documented: set[str] = set()
    doc_routes: set[str] = set()
    for doc in c.parsed.values():
        for _, text in doc.body:
            for tok in identifier_tokens(text):
                if tok.kind == "ident" and len(tok.value) >= 3 and not is_external(tok.value) and \
                        fragments(tok.value) is None:
                    documented.add(tok.value)
            for m in tk._ROUTE.finditer(_mask(text)):
                r = _norm_route(m.group(0).rstrip(".,;:"))
                if len(r) > 1:
                    doc_routes.add(r)
    defs: dict[str, list[tuple[str, int, str]]] = {}
    counts: Counter[str] = Counter()
    keys: list[tuple[str, int, str, str]] = []
    for rel, text in c.source_texts():
        ext = rel.rpartition(".")[2].lower()
        lines = _split_lines(text)
        for name in _WORD.findall(text):
            if name in documented:
                counts[name] += 1
        if ext in _DOC_EXTENSIONS:
            continue
        for i, line in enumerate(lines, 1):
            for rx in _DEF_PATTERNS:
                m = rx.match(line)
                if m:
                    if m.group(1) in documented:
                        defs.setdefault(m.group(1), []).append((rel, i, line))
                    break
        if ext in ("yaml", "yml"):
            in_paths = False
            for i, line in enumerate(lines, 1):
                if re.match(r"^paths:\s*$", line):
                    in_paths = True
                    continue
                if in_paths and line[:1] not in (" ", "\t", "#", "") and line.strip():
                    in_paths = False
                km = _ROUTE_KEY.match(line) if in_paths else None
                if km:
                    keys.append((rel, i, line, _norm_route(km.group("route"))))
    found = Found()
    for name in sorted(documented):
        places = defs.get(name, [])
        if not places:
            found.add("no_definition_found")
            continue
        if len(places) != 1:
            found.add("not_unique_definition")   # defined in more than one place: removing one would not remove the thing
            continue
        rel, i, line = places[0]
        left = counts[name] - len(_word_re(name).findall(line))
        variant = "def-gone" if left == 0 else "def-residual"
        found.add(Plant("removed-definition", variant, (Edit("source", rel, i, 0, len(line), line, None),),
                        f"{rel}:{i:06d}:{name}"))
    for rel, i, line, nk in keys:
        if any(nk == r or nk.endswith(r) for r in doc_routes):
            found.add(Plant("removed-definition", "route-key", (Edit("source", rel, i, 0, len(line), line, None),),
                            f"{rel}:{i:06d}:route"))
        else:
            found.add("route_not_documented")
    return found


# ── class 8: negated sentence ────────────────────────────────────────────────────────────────────────────────
# Candidate: each statement.
_AUX = re.compile(r"\b(is|are|was|were|has|have|can|must|will|should|does|do|may)\b")


def _sites_negated_sentence(c: Corpus, seed: int) -> Found:
    found = Found()
    for st in c.stmts:
        why = host_reason(st)
        if why:
            found.add(why)
            continue
        m = _AUX.search(_blank_code(_mask(st.unit.text)))
        if m is None:
            found.add("no_auxiliary")
            continue
        new_text = st.unit.text[:m.end()] + " not" + st.unit.text[m.end():]
        if support_tokens(new_text) != st.tokens:
            found.add("tokens_changed")           # the negation must be the ONLY change the scorer's tokens could see
            continue
        uid = f"{st.doc}:{st.unit.line:06d}:{st.col + m.start():06d}"
        aux = m.group(0)
        found.add(Plant("negated-sentence", "negation", (Edit(
            "docs", st.doc, st.unit.line, st.col + m.start(), st.col + m.end(), aux, aux + " not"),), uid))
    return found


# ── classes 9 and 10: diagram sources ────────────────────────────────────────────────────────────────────────
# Candidates: class 9, each name an edge ends in or a declaration gives; class 10, each line that is an edge or looks like one.
# the arrows are written -{2}> and <-{2} so that a scanner does not read the literal "-->" as the end of an HTML comment: these
# patterns recognise diagram edges (Mermaid, PlantUML), they do not filter HTML
_ARROW = r"(?:-{2}>>|->>|-{2}>|->|\.\.>|<-{2}|<-)"
_EDGE = re.compile(rf"^(?P<ind>\s*)(?P<a>[A-Za-z_][A-Za-z0-9_]*)(?P<g1>\s*)(?P<arrow>{_ARROW})"
                   rf"(?P<g2>\s*)(?P<b>[A-Za-z_][A-Za-z0-9_]*)(?P<rest>.*)$")
_DECL_KEYWORD = re.compile(r"^(?P<pre>\s*(?:participant|actor|state|class|entity|boundary|control|database|collections"
                           r"|queue|component|node|package|rectangle|usecase|storage)\s+)(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?=\s|$)")
_DECL_AS = re.compile(r"(?P<pre>\bas\s+)(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P<post>\s*)$")
_LOOKS_LIKE_EDGE = re.compile(r"-{2}>|->|\.\.>|<-{2}|<-|==>|\|\|--|--o\{|\}o--|--\|\{")
_DIAGRAM_COMMENT = re.compile(r"^\s*(?:%%|'|//|title\b|note\b)", re.I)


def _sites_swapped_edge(c: Corpus, seed: int) -> Found:
    found = Found()
    for path, text in c.diagram_texts().items():
        for n, line in enumerate(_split_lines(text), 1):
            ln = line.rstrip("\r")
            m = _EDGE.match(ln)
            if m is None:
                if _LOOKS_LIKE_EDGE.search(ln) and not _DIAGRAM_COMMENT.match(ln):
                    found.add("edge_not_parsed")        # a labelled arrow, a start state, a relation: not swapped here
                continue
            if m.group("a") == m.group("b"):
                found.add("self_edge")
                continue
            a, g1, arrow, g2, b = (m.group(k) for k in ("a", "g1", "arrow", "g2", "b"))
            found.add(Plant("diagram-swapped-edge", "edge", (Edit(
                "docs", path, n, m.start("a"), m.end("b"), f"{a}{g1}{arrow}{g2}{b}", f"{b}{g1}{arrow}{g2}{a}"),),
                f"{path}:{n:06d}"))
    return found


def _sites_renamed_node(c: Corpus, seed: int) -> Found:
    """A name an edge ends in, renamed everywhere it is written in its diagram (edges and declarations).

    A name that is only a HANDLE (the node shows another text: ``[web portal] as Portal``) is excluded, because renaming
    it changes nothing the picture says. A name that A3 could read (identifier-shaped, not external) and that the source
    does not hold is excluded too: it is already a failing label, nothing to make worse. Variants say what A3 can see
    of the plant: ``node_read`` (the new name is identifier-shaped), ``node_plain`` (it is a plain word, which A3 does
    not read: a limit) and ``unclassified`` (the diagram is not one of the nine types, so A3 reads none of it).
    """
    found = Found()
    for path, text in c.diagram_texts().items():
        lines = [ln.rstrip("\r") for ln in _split_lines(text)]
        syntax = diagrams.FILE_SYNTAX.get(path.rpartition(".")[2].lower())
        diagram = diagrams.build(path, 0, syntax, text) if syntax else None
        handles = {n.handle for n in diagram.nodes if n.aliased} if diagram else set()
        ends: set[str] = set()
        declared: set[str] = set()
        for ln in lines:
            m = _EDGE.match(ln)
            if m:
                ends.update((m.group("a"), m.group("b")))
                continue
            for rx in (_DECL_KEYWORD, _DECL_AS):
                dm = rx.search(ln)
                if dm:
                    declared.add(dm.group("name"))
        found.add("no_edge", len(declared - ends))      # declared, but no edge ends in it: nothing to rename coherently
        for name in sorted(ends):
            if name in handles:
                found.add("handle_only")
                continue
            if (diagram is not None and diagram.kind is not None and not c.in_source(name)
                    and any(not is_external(t.value) for t in diagrams.label_tokens(name))):
                found.add("not_in_source")
                continue
            rng = _rng(seed, "diagram-renamed-node", f"{path}:{name}")
            new = next((cand for cand in (mangle_ident(name, rng) for _ in range(12))
                        if c.novel(cand) and cand not in text), None)
            if new is None:
                found.add("no_new_name")
                continue
            edits: list[Edit] = []
            for n, ln in enumerate(lines, 1):
                m = _EDGE.match(ln)
                if m:
                    for key in ("a", "b"):
                        if m.group(key) == name:
                            edits.append(Edit("docs", path, n, m.start(key), m.end(key), name, new))
                    continue
                for rx in (_DECL_KEYWORD, _DECL_AS):
                    dm = rx.search(ln)
                    if dm and dm.group("name") == name:
                        edits.append(Edit("docs", path, n, dm.start("name"), dm.end("name"), name, new))
                        break
            if not edits:
                found.add("no_edge")
                continue
            if diagram is None or diagram.kind is None:
                variant = "unclassified"
            else:
                variant = "node_read" if any(not is_external(t.value) for t in diagrams.label_tokens(new)) else "node_plain"
            found.add(Plant("diagram-renamed-node", variant, tuple(edits), f"{path}:{name}"))
    return found


# ── class 11: added definition (in a copy of the SOURCE) ─────────────────────────────────────────────────────
# Candidates: each (source file, kind of host) where a route or a command can be added: a Python file with a route decorator
# at the left margin, a Python file with an ``add_parser`` call that is a whole statement, an OpenAPI YAML file with a path
# key. The plant adds one route or command with a name no text of either tree holds, so that no document can mention it.
_HOST_ROUTE = re.compile(
    r"^@(?P<recv>[A-Za-z_]\w{0,60})\.(?P<verb>get|post|put|delete|patch|route)\([ \t]*(?:path[ \t]*=[ \t]*)?[\"']/")
_HOST_PARSER = re.compile(
    r"^(?P<ind>[ \t]*)(?:[A-Za-z_]\w*[ \t]*=[ \t]*)?(?P<recv>[A-Za-z_]\w{0,60})\.add_parser\([ \t]*[\"'][^\"'\n]{1,60}[\"'][^\n]{0,300}\)[ \t]*$")
_OPENAPI_ROOT = re.compile(r"^[\"']?(?:openapi|swagger)[\"']?[ \t]*:", re.M)


def _added_name(c: Corpus, rng: random.Random) -> str | None:
    for _ in range(8):
        name = "dq" + _suffix(rng, 8)
        if c.novel(name):
            return name
    return None


def _host_added_route(c: Corpus, rel: str, lines: list[str], rng: random.Random, found: Found) -> None:
    for i, line in enumerate(lines, 1):
        m = _HOST_ROUTE.match(line)
        if m is None:
            continue
        if _in_non_system(rel):
            found.add("not_system_code")
        elif not _PY_RECV.match(m.group("recv")):
            found.add("receiver_not_read")
        else:
            name = _added_name(c, rng)
            if name is None:
                found.add("no_new_name")
                return
            verb = "route" if m.group("verb") == "route" else "get"
            last = len(lines)
            text = f'\n\n@{m.group("recv")}.{verb}("/{name}")\ndef {name}():\n    return None\n'
            found.add(Plant("added-definition", "py-route", (Edit(
                "source", rel, last, len(lines[-1]), len(lines[-1]), "", text),), f"{rel}:{i:06d}:py-route"))
        return                                   # one candidate per file and kind: the first host line decides


def _host_added_command(c: Corpus, rel: str, lines: list[str], rng: random.Random, found: Found) -> None:
    for i, line in enumerate(lines, 1):
        m = _HOST_PARSER.match(line)
        if m is None or line.count("(") != line.count(")"):
            continue
        if _in_non_system(rel):
            found.add("not_system_code")
        else:
            name = _added_name(c, rng)
            if name is None:
                found.add("no_new_name")
                return
            new = f'{m.group("ind")}{m.group("recv")}.add_parser("{name}")'
            found.add(Plant("added-definition", "py-cli", (Edit(
                "source", rel, i, 0, len(line), line, line + "\n" + new),), f"{rel}:{i:06d}:py-cli"))
        return


def _host_added_path(c: Corpus, rel: str, lines: list[str], rng: random.Random, found: Found) -> None:
    if not any(_OPENAPI_ROOT.match(ln) for ln in lines):
        return
    in_paths = False
    for i, line in enumerate(lines, 1):
        if re.match(r"^paths:\s*$", line):
            in_paths = True
            continue
        if in_paths and line[:1] not in (" ", "\t", "#", "") and line.strip():
            in_paths = False
        km = _ROUTE_KEY.match(line) if in_paths else None
        if km is None:
            continue
        if _in_non_system(rel):
            found.add("not_system_code")
            return
        name = _added_name(c, rng)
        following = next((ln for ln in lines[i:] if ln.strip()), "")
        method_indent = following[:len(following) - len(following.lstrip(" \t"))]
        if name is None or not method_indent or len(method_indent) <= len(km.group("ind")):
            found.add("no_new_name" if name is None else "no_host_shape")
            return
        ind = km.group("ind")
        new = f"{ind}/{name}:\n{method_indent}get:\n{method_indent}  operationId: {name}\n"
        found.add(Plant("added-definition", "openapi-path", (Edit(
            "source", rel, i, 0, len(line), line, new + line),), f"{rel}:{i:06d}:openapi-path"))
        return


def _in_non_system(rel: str) -> bool:
    """A file the scorer does not read as the system: the scorer's own rule, because that is where its items come from."""
    return _in_non_system_dir(rel) or _is_test_file(rel)


def _sites_added_definition(c: Corpus, seed: int) -> Found:
    found = Found()
    for rel, text in c.source_texts():
        ext = rel.rpartition(".")[2].lower()
        if ext not in ("py", "yaml", "yml"):
            continue
        lines = _split_lines(text)
        rng = _rng(seed, "added-definition", rel)
        if ext == "py":
            _host_added_route(c, rel, lines, rng, found)
            _host_added_command(c, rel, lines, rng, found)
        else:
            _host_added_path(c, rel, lines, rng, found)
    return found


GENERATORS: dict[str, Callable[[Corpus, int], Found]] = {
    "wrong-identifier": _sites_wrong_identifier,
    "wrong-number": _sites_wrong_number,
    "invented-file": _sites_invented_file,
    "shifted-range-in": _sites_shifted_in,
    "shifted-range-out": _sites_shifted_out,
    "broken-link": _sites_broken_link,
    "removed-definition": _sites_removed_definition,
    "negated-sentence": _sites_negated_sentence,
    "diagram-renamed-node": _sites_renamed_node,
    "diagram-swapped-edge": _sites_swapped_edge,
    "added-definition": _sites_added_definition,
}


# ── choosing the plants ──────────────────────────────────────────────────────────────────────────────────────
def lands(c: Corpus, plant: Plant) -> bool:
    """Did the plant change only what it claims? A document edited in memory must keep every statement but one."""
    for (target, rel), es in _by_file(plant.edits).items():
        if target != "docs" or rel not in c.parsed:
            continue
        lines = list(c.lines[rel])
        try:
            _edit_lines(lines, es)
        except PlantError:
            return False
        if len(lines) != len(c.lines[rel]):
            return False
        new = parse_markdown(rel, "\n".join(lines))
        old = c.parsed[rel]
        if len(new.units) != len(old.units) or sum(1 for a, b in zip(old.units, new.units) if a != b) > 1:
            return False
    return True


@dataclass(frozen=True)
class Choice:
    candidates: int            # places where a plant of this class could be made, before any rule of the class
    sites: int                 # the candidates that passed every rule: where this class can be planted
    excluded: tuple[tuple[str, int], ...]              # (reason, candidates it excluded), sorted by count then word
    plants: tuple[Plant, ...]  # the ones chosen, in uid order
    rejected: int              # chosen places whose plant did not land as claimed (a fault of this tool, so it is counted)
    site_variants: tuple[tuple[str, int], ...] = ()    # (variant, sites of that variant), sorted


def choose(c: Corpus, cls: PlantClass, seed: int, per_class: int) -> Choice:
    found = GENERATORS[cls.key](c, seed)
    sites = sorted(found.plants, key=lambda p: p.uid)
    if len(sites) + sum(found.excluded.values()) != found.candidates:
        raise PlantError("accounting")         # cannot happen: Found.add is the only way in; a guard, not a rule
    rng = _rng(seed, cls.key, "choose")
    order = [i for _, i in sorted((rng.random(), i) for i in range(len(sites)))]
    chosen: list[Plant] = []
    rejected = 0
    for i in order:
        if len(chosen) >= per_class:
            break
        if lands(c, sites[i]):
            chosen.append(sites[i])
        else:
            rejected += 1
    chosen.sort(key=lambda p: p.uid)
    excluded = tuple(sorted(found.excluded.items(), key=lambda kv: (-kv[1], kv[0])))
    return Choice(found.candidates, len(sites), excluded, tuple(chosen), rejected,
                  tuple(sorted(Counter(p.variant for p in sites).items())))


# ── the temporary copy ───────────────────────────────────────────────────────────────────────────────────────
def _copy_tree(listing: Listing, dst: str) -> None:
    """Copy what the scorer sees of a tree (regular files and directories; never a link) into ``dst``."""
    os.makedirs(dst, exist_ok=True)
    for rel in sorted(listing.dirs):
        os.makedirs(os.path.join(dst, *rel.split("/")), exist_ok=True)
    for rel in sorted(listing.files):
        src = os.path.join(listing.root, *rel.split("/"))
        out = os.path.join(dst, *rel.split("/"))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        try:
            fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError as exc:
            raise PlantError(type(exc).__name__) from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                continue
            with open(out, "wb") as fh:
                while True:
                    chunk = os.read(fd, 1 << 16)
                    if not chunk:
                        break
                    fh.write(chunk)
        except OSError as exc:
            raise PlantError(type(exc).__name__) from exc
        finally:
            os.close(fd)


@contextmanager
def temp_world(c: Corpus, plant: Plant, tmp_root: str | None = None) -> Iterator[tuple[str, str]]:
    """(documents directory, source directory) of a temporary copy with the plant applied; removed on exit, also on error.

    Only the tree the plant touches is copied. When the documents lie inside the source, the whole source is copied
    with them in place, so that the scorer sees the same layout (and leaves the documents out of its index) as it
    does on the real trees.
    """
    targets = {e.target for e in plant.edits}
    with tempfile.TemporaryDirectory(prefix="dq-planted-", dir=tmp_root) as root:
        if c.inside is not None:
            src = os.path.join(root, "src")
            _copy_tree(c.source, src)
            docs = os.path.join(src, *c.inside.split("/")) if c.inside else src
        else:
            docs = os.path.join(root, "docs") if "docs" in targets else c.docset.listing.root
            src = os.path.join(root, "src") if "source" in targets else c.source.root
            if "docs" in targets:
                _copy_tree(c.docset.listing, docs)
            if "source" in targets:
                _copy_tree(c.source, src)
        apply_edits({"docs": docs, "source": src}, plant.edits)
        yield docs, src


# ── the verdict ──────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Verdict:
    detected: bool                       # an expected component fell (measured in both runs, strictly lower)
    moved: tuple[str, ...]               # every component that fell, expected or not (for the record)
    overall_fell: bool                   # the overall score fell: counted apart, never a detection
    turned_not_measured: tuple[str, ...]  # components measured before and not measured after: counted apart too


def judge(cls: PlantClass, before: Result, after: Result, variant: str | None = None) -> Verdict:
    """``variant`` is the plant's: a class may expect a different component for each of its variants."""
    expected = cls.expected_for(variant)
    b = {c.id: c for c in before.components}
    moved: list[str] = []
    turned: list[str] = []
    for comp in after.components:
        was = b.get(comp.id)
        if was is None or was.status != MEASURED:
            continue
        if comp.status == NOT_MEASURED:
            turned.append(comp.id)
        elif comp.status == MEASURED and comp.value is not None and was.value is not None and comp.value < was.value:
            moved.append(comp.id)
    detected = any(i in expected for i in moved)
    fell = before.score is not None and after.score is not None and after.score < before.score
    return Verdict(detected, tuple(sorted(moved)), fell, tuple(sorted(turned)))


def run_plant(c: Corpus, plant: Plant, before: Result, tmp_root: str | None = None) -> Verdict:
    """Make the plant in a temporary copy, score the copy, remove it, and judge the change."""
    with temp_world(c, plant, tmp_root) as (docs, src):
        after = run_scorer(docs, src, docs_mount=c.mount).result
    return judge(CLASS_BY_KEY[plant.cls], before, after, plant.variant)

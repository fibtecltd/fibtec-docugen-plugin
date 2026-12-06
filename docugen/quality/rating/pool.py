"""The pool the rating sessions are drawn from: the filter for public repositories, the
attributes the draw stratifies on, and the pool file whose hash is committed before any draw
(rating protocol, section 2).

Everything here reads a list or a local checkout of SOURCE. Nothing reads a session's output, a
document the service delivered or a score: the attributes decide which repositories are drawn, so
they must not be able to depend on a result (section 2, "from attributes of the repository computed
from the source alone"). There is no network code: a person makes the list of public repositories
and the checkouts, and this module only reads them.

How the list of public repositories arrives (a recipe; [not verified] against the live GitHub API,
the jq was not run on a real answer). ``PUBLIC_QUERY`` is the search, stated and hashable, and
``public_query(today)`` fills in its date. The person runs, for the date they will pass to
``filter_public``::

    PYTHONPATH=. python3 -c "import datetime, docugen.quality.rating.pool as p; \\
        print(p.public_query(datetime.date(2026, 12, 6)))" > query.txt
    gh api -X GET search/repositories -f q="$(cat query.txt)" -f per_page=100 --paginate \\
      --jq '.items[] | {id: .full_name, public: (.visibility == "public"), archived, fork,
                        licence: .license.spdx_id, pushed_at, ai_notice: false}' \\
      | jq -s . > candidates.json

``ai_notice`` is the PERSON's statement that the repository carries no notice against processing by
AI tools: the recipe cannot know it and writes ``false`` as that statement; the person sets ``true``
wherever they know of a notice, and a candidate without the field is refused as ``malformed`` rather
than assumed clean. GitHub's search returns at most 1,000 results for one query and the recipe names
no sort order: which 1,000 the pool sees is the person's decision, to be written down with the file.
The query is only a first cut; ``filter_public`` is the rule (the protocol: "the list is built by a
stated query on a stated date"), and it re-checks every field.

A candidate is one JSON object with exactly these fields (more are ignored)::

    id         "owner/name"            public     true | false     archived   true | false
    fork       true | false            licence    SPDX id or null  pushed_at  ISO date or date-time
    ai_notice  true | false

Where the protocol is silent or ambiguous, the simplest reading was taken:

* "lines of source" are physical lines (blank lines and comments included) of every counted file,
  and a file is counted by its extension, or its name for the Dockerfile family: Python, TypeScript
  and JavaScript, other programming languages, shell, Markdown, YAML, HTML and CSS. Markdown, YAML
  and HTML are counted because the protocol shares the language groups out over them and calls a
  repository "documentation-heavy" by its Markdown lines. Not counted: JSON, TOML, text, lock files
  (``pnpm-lock.yaml``), ``*.min.js`` and ``*.min.css`` (generated), images and anything with a NUL
  byte in its first 8 KiB. A file over ``MAX_FILE_BYTES`` is not counted at all (it is data or
  generated). Directories named in ``VENDORED_DIRS`` are not walked at any depth, and a symbolic
  link, to a file or a directory, is never followed and never counted.
* The size classes are small under 5,000 lines, medium from 5,000 to 49,999, large from 50,000 to
  500,000 and extra large above 500,000 ("5,000 to 50,000" and "50,000 to 500,000" overlap at
  50,000: the lower bound is inclusive, as "small under 5,000" makes 5,000 medium).
* The language group is the one with the most lines among python, ts_js and other (every other
  counted file, Markdown, YAML, HTML and shell included, as the protocol says); a tie goes to the
  first of python, ts_js, other, and a checkout with no counted line is "other". So a Python project
  with more Markdown than Python is "other".
* The structure is decided in this order, the first rule that holds wins: ``infra`` when more than
  half of the lines are Terraform (.tf, .tfvars, .hcl), Dockerfiles, CI YAML (under .github,
  .circleci, .buildkite or .gitlab, or a well-known CI file name) or CDK (a Python, TypeScript or
  JavaScript file that names aws_cdk, aws-cdk-lib, @aws-cdk/ or cdktf); then ``docs`` when more than
  half of the lines are Markdown; then ``multi`` when three or more top-level directories hold at
  least one file of a programming language (Markdown, YAML, HTML, CSS and Dockerfiles are not code
  here; tests/ and scripts/ are directories like any other, so this errs towards "multi"); else
  ``single``. Infra and docs can not both hold (their lines are disjoint), so only their order
  against ``multi`` matters: a repository that is mostly Terraform in three directories is infra.

The pool file is canonical JSON (sorted keys, 2-space indent, a trailing newline, repositories
sorted by id), so that the SHA-256 ``write_pool`` returns, the one the protocol commits before any
draw, is the hash of the bytes on disk and of ``pool_bytes(pool)`` for the parsed file. A repository
name is written nowhere but there: errors carry a fixed word naming a field, never a value.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timezone
from typing import Any

from ..fs import looks_binary, read_regular

POOL_VERSION = 1

SOURCES = ("public", "fibtec")
ALLOWED_LICENCES = ("MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC")
SIZE_CLASSES = ("small", "medium", "large", "xlarge")
LANGUAGE_GROUPS = ("python", "ts_js", "other")
STRUCTURES = ("single", "multi", "infra", "docs")
# The fixed words filter_public gives for a rejected candidate, in the order the rules are applied.
REJECT_REASONS = (
    "malformed", "duplicate", "not_public", "archived", "fork", "licence", "stale", "ai_notice",
)

# The search, stated here so that it can be hashed and committed with the pool. {pushed_since} is
# the date of twelve months before the day the list is made (public_query). GitHub's OR and the
# parentheses are as its search syntax documents them [not verified: the query was not run].
PUBLIC_QUERY = (
    "is:public archived:false fork:false pushed:>={pushed_since} "
    "(license:mit OR license:apache-2.0 OR license:bsd-2-clause "
    "OR license:bsd-3-clause OR license:isc)"
)

VENDORED_DIRS = frozenset({"node_modules", "vendor", "dist", "build", ".git"})
MAX_FILE_BYTES = 1 << 20      # the scorer's cap too (quality.fs): a larger file is not source

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
_ATTR_KEYS = frozenset({"loc", "size_class", "language_group", "structure"})
_REPO_KEYS = frozenset({"id", "source", "licence", "attrs"})
_CANDIDATE_FIELDS = ("id", "public", "archived", "fork", "licence", "pushed_at", "ai_notice")

_PYTHON = frozenset({".py", ".pyi"})
_TS_JS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"})
_TERRAFORM = frozenset({".tf", ".tfvars", ".hcl"})
_OTHER_CODE = _TERRAFORM | frozenset({
    ".go", ".rs", ".java", ".kt", ".kts", ".scala", ".rb", ".php", ".c", ".h", ".cc", ".cpp",
    ".cxx", ".hpp", ".cs", ".swift", ".m", ".mm", ".lua", ".pl", ".r", ".dart", ".ex", ".exs",
    ".erl", ".hs", ".clj", ".sql", ".sh", ".bash", ".zsh", ".ps1",
})
_DOCS = frozenset({".md", ".markdown", ".mdx"})
_CONFIG = frozenset({".yaml", ".yml", ".html", ".htm", ".css", ".scss"})   # counted, not "code"
_SKIP_NAMES = frozenset({"pnpm-lock.yaml"})
_CI_DIRS = frozenset({".github", ".circleci", ".buildkite", ".gitlab"})
_CI_NAMES = frozenset({
    ".gitlab-ci.yml", ".travis.yml", "azure-pipelines.yml", "bitbucket-pipelines.yml",
    "buildspec.yml", "cloudbuild.yaml", "cloudbuild.yml", "appveyor.yml",
})
_CDK_MARKERS = (b"aws_cdk", b"aws-cdk-lib", b"@aws-cdk/", b"cdktf")


class PoolError(ValueError):
    """A pool, a repository entry or a checkout is not what it must be.

    The message is a fixed word naming the field, never a value: a repository name is not written
    into an error.
    """


# ── the filter ────────────────────────────────────────────────────────────────────────────────
def _months_back(today: date) -> date:
    """The same day twelve months earlier; 29 February goes to 28 February (the last that month)."""
    try:
        return today.replace(year=today.year - 1)
    except ValueError:
        return today.replace(year=today.year - 1, day=28)


def public_query(today: date) -> str:
    """``PUBLIC_QUERY`` for a list made on ``today``: pushed on or after the same day last year."""
    return PUBLIC_QUERY.format(pushed_since=_months_back(today).isoformat())


def _pushed_date(value: object) -> date | None:
    """The UTC date of a pushed_at string (a date, or a date-time with Z or an offset), or None."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.date()


def _reject_reason(cand: object, today: date, cutoff: date, seen: set[str]) -> str | None:
    if not isinstance(cand, dict) or any(f not in cand for f in _CANDIDATE_FIELDS):
        return "malformed"
    cid = cand["id"]
    if not isinstance(cid, str) or not _ID.fullmatch(cid):
        return "malformed"
    flags = [cand[f] for f in ("public", "archived", "fork", "ai_notice")]
    licence = cand["licence"]
    pushed = _pushed_date(cand["pushed_at"])
    licence_ok = licence is None or isinstance(licence, str)
    wrong_type = any(not isinstance(v, bool) for v in flags) or not licence_ok
    if wrong_type or pushed is None or pushed > today:
        return "malformed"
    if cid in seen:
        return "duplicate"
    seen.add(cid)
    if not cand["public"]:
        return "not_public"
    if cand["archived"]:
        return "archived"
    if cand["fork"]:
        return "fork"
    if licence not in ALLOWED_LICENCES:
        return "licence"
    if pushed < cutoff:
        return "stale"
    if cand["ai_notice"]:
        return "ai_notice"
    return None


def filter_public(
    candidates: Iterable[Mapping[str, Any]], today: date
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Keep the candidates that satisfy the protocol's rule for a public repository; say why not.

    Returns ``(kept, rejected)``: ``kept`` are the candidate objects themselves sorted by id;
    ``rejected`` are ``(id, reason)`` sorted by id, where reason is one of ``REJECT_REASONS`` and
    the first rule that fails gives it. A candidate is kept only if it is public, not archived, not
    a fork, licensed under an id in ``ALLOWED_LICENCES`` (an exact SPDX match: null or NOASSERTION
    fail), last pushed on or after the same day twelve months before ``today`` (so a push exactly
    one year ago is kept) and carries ``ai_notice: false``. A missing field, a field of the wrong
    type, an unreadable date or a push AFTER ``today`` (the list and the stated date disagree) is
    ``malformed``; a second candidate with an id already seen is ``duplicate``. The order of the
    input does not matter. A candidate with no usable id is named ``#<position>``.
    """
    if isinstance(today, datetime):
        today = today.date()
    cutoff = _months_back(today)
    kept: list[dict[str, Any]] = []
    rejected: list[tuple[str, str]] = []
    seen: set[str] = set()
    for index, cand in enumerate(candidates):
        reason = _reject_reason(cand, today, cutoff, seen)
        if reason is None:
            kept.append(cand)  # type: ignore[arg-type]
            continue
        cid = cand.get("id") if isinstance(cand, dict) else None
        usable = isinstance(cid, str) and _ID.fullmatch(cid)
        rejected.append((cid if usable else f"#{index}", reason))  # type: ignore[arg-type]
    kept.sort(key=lambda c: c["id"])
    rejected.sort()
    return kept, rejected


# ── the attributes ────────────────────────────────────────────────────────────────────────────
def size_class_of(loc: int) -> str:
    """small under 5,000; medium 5,000 to 49,999; large 50,000 to 500,000; xlarge above that."""
    if loc < 5_000:
        return "small"
    if loc < 50_000:
        return "medium"
    if loc <= 500_000:
        return "large"
    return "xlarge"


def _by_name(rel: str) -> tuple[str, str, bool] | None:
    """(language group, role, infra by name) of a counted file, or None if it is not source here.

    The role is ``code`` (a programming language), ``docs`` (Markdown) or ``config`` (YAML, HTML,
    CSS and the Dockerfile family): only ``code`` makes a top-level directory a code directory.
    """
    parts = rel.split("/")
    name = parts[-1].lower()
    ext = os.path.splitext(name)[1]
    if name == "dockerfile" or name.startswith("dockerfile.") or ext == ".dockerfile":
        return "other", "config", True
    if name in _SKIP_NAMES or name.endswith((".min.js", ".min.css")):
        return None
    if ext in _PYTHON:
        return "python", "code", False
    if ext in _TS_JS:
        return "ts_js", "code", False
    if ext in _OTHER_CODE:
        return "other", "code", ext in _TERRAFORM
    if ext in _DOCS:
        return "other", "docs", False
    if ext in _CONFIG:
        in_ci_dir = any(p in _CI_DIRS for p in parts[:-1])
        return "other", "config", ext in (".yaml", ".yml") and (name in _CI_NAMES or in_ci_dir)
    return None


def _count_lines(data: bytes) -> int:
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def attributes(checkout_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """The attributes of a local checkout, from its source alone.

    The result is ``loc``, ``size_class``, ``language_group`` and ``structure``.

    The rules, and where the protocol was silent, are in the module docstring. The walk is in sorted
    order, never follows a symbolic link (a link inside the tree can not pull a file from outside it
    into the count), skips ``VENDORED_DIRS`` at any depth and reads a file with ``O_NOFOLLOW``
    through ``fs.read_regular``. Raises PoolError if ``checkout_dir`` is not a directory. Nothing
    read is kept or printed: the result is four values.
    """
    root = os.path.realpath(os.fspath(checkout_dir))
    if not os.path.isdir(root):
        raise PoolError("checkout_dir")
    lines = {"python": 0, "ts_js": 0, "other": 0}
    docs_lines = infra_lines = 0
    code_dirs: set[str] = set()
    stack: list[tuple[str, str]] = [(root, "")]
    while stack:
        abs_dir, rel_dir = stack.pop()
        try:
            with os.scandir(abs_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[tuple[str, str]] = []
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in VENDORED_DIRS:
                        subdirs.append((entry.path, rel))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            kind = _by_name(rel)
            if kind is None:
                continue
            data = read_regular(root, rel, MAX_FILE_BYTES)
            if data is None or len(data) > MAX_FILE_BYTES or looks_binary(data):
                continue
            group, role, infra = kind
            if not infra and group != "other" and any(m in data for m in _CDK_MARKERS):
                infra = True
            count = _count_lines(data)
            lines[group] += count
            if role == "docs":
                docs_lines += count
            if infra:
                infra_lines += count
            if role == "code" and "/" in rel:
                code_dirs.add(rel.split("/", 1)[0])
        stack.extend(reversed(subdirs))
    loc = sum(lines.values())
    language = "other"
    if loc:
        language = max(LANGUAGE_GROUPS, key=lambda g: (lines[g], -LANGUAGE_GROUPS.index(g)))
    if 2 * infra_lines > loc:
        structure = "infra"
    elif 2 * docs_lines > loc:
        structure = "docs"
    elif len(code_dirs) >= 3:
        structure = "multi"
    else:
        structure = "single"
    return {
        "loc": loc, "size_class": size_class_of(loc), "language_group": language,
        "structure": structure,
    }


# ── the pool file ─────────────────────────────────────────────────────────────────────────────
def canonical_json(obj: object) -> bytes:
    """The one serialisation of every committed file: sorted keys, 2-space indent, final newline."""
    return (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iso_date(value: object) -> str:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    raise PoolError("query.date")


def check_repo(repo: object) -> None:
    """Raise PoolError (a fixed word) unless ``repo`` is a well-formed pool entry.

    ``source`` is public or fibtec; a public repository's licence is one of ``ALLOWED_LICENCES`` (a
    Fibtec one only has to be named); the four attributes are present, in their vocabularies, and
    the size class is the one ``loc`` gives, so a hand-edited entry can not say "small" of 80,000
    lines.
    """
    if not isinstance(repo, dict) or set(repo) != _REPO_KEYS:
        raise PoolError("repo")
    if not isinstance(repo["id"], str) or not _ID.fullmatch(repo["id"]):
        raise PoolError("repo.id")
    if repo["source"] not in SOURCES:
        raise PoolError("repo.source")
    licence = repo["licence"]
    if not isinstance(licence, str) or not licence:
        raise PoolError("repo.licence")
    if repo["source"] == "public" and licence not in ALLOWED_LICENCES:
        raise PoolError("repo.licence")
    attrs = repo["attrs"]
    if not isinstance(attrs, dict) or set(attrs) != _ATTR_KEYS:
        raise PoolError("repo.attrs")
    loc = attrs["loc"]
    if isinstance(loc, bool) or not isinstance(loc, int) or loc < 0:
        raise PoolError("repo.attrs.loc")
    if attrs["size_class"] != size_class_of(loc):
        raise PoolError("repo.attrs.size_class")
    if attrs["language_group"] not in LANGUAGE_GROUPS:
        raise PoolError("repo.attrs.language_group")
    if attrs["structure"] not in STRUCTURES:
        raise PoolError("repo.attrs.structure")


def check_pool(pool: object) -> None:
    """Raise PoolError unless ``pool`` is a pool document.

    That is: the version, a query whose hash is its text's, and well-formed repositories with unique
    ids. The draw calls this, so it never draws from a malformed pool.
    """
    if not isinstance(pool, dict) or set(pool) != {"version", "query", "repos"}:
        raise PoolError("pool")
    if pool["version"] != POOL_VERSION or isinstance(pool["version"], bool):
        raise PoolError("pool.version")
    query = pool["query"]
    if not isinstance(query, dict) or set(query) != {"text", "date", "sha256"}:
        raise PoolError("query")
    if not isinstance(query["text"], str) or not query["text"].strip():
        raise PoolError("query.text")
    if query["sha256"] != _sha256(query["text"].encode("utf-8")):
        raise PoolError("query.sha256")
    _iso_date(query["date"])
    repos = pool["repos"]
    if not isinstance(repos, list):
        raise PoolError("repos")
    ids: set[str] = set()
    for repo in repos:
        check_repo(repo)
        if repo["id"] in ids:
            raise PoolError("repo.id")
        ids.add(repo["id"])


def pool_document(
    query_text: str, query_date: date | str, repos: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """The pool as a dictionary: the query with the SHA-256 of its text, repositories sorted by id.

    ``repos`` are ``{"id", "source": "public" | "fibtec", "licence", "attrs": {...}}``
    (``attributes`` makes the attrs). Every entry is checked (``check_repo``) and copied; the
    caller's objects are not changed.
    """
    if not isinstance(query_text, str) or not query_text.strip():
        raise PoolError("query.text")
    entries: list[dict[str, Any]] = []
    for repo in repos:
        check_repo(repo)
        entries.append({
            "id": repo["id"], "source": repo["source"], "licence": repo["licence"],
            "attrs": dict(repo["attrs"]),
        })
    entries.sort(key=lambda r: r["id"])
    doc = {
        "version": POOL_VERSION,
        "query": {
            "text": query_text,
            "date": _iso_date(query_date),
            "sha256": _sha256(query_text.encode("utf-8")),
        },
        "repos": entries,
    }
    check_pool(doc)
    return doc


def pool_bytes(pool: Mapping[str, Any]) -> bytes:
    """The bytes of the pool file for a pool document, repositories sorted by id in any order."""
    check_pool(pool)
    return canonical_json({**pool, "repos": sorted(pool["repos"], key=lambda r: r["id"])})


def pool_sha256(pool: Mapping[str, Any]) -> str:
    """The SHA-256 of ``pool_bytes(pool)``: that of the file ``write_pool`` wrote, once parsed."""
    return _sha256(pool_bytes(pool))


def write_pool(
    path: str | os.PathLike[str],
    query_text: str,
    query_date: date | str,
    repos: Iterable[Mapping[str, Any]],
) -> str:
    """Write ``pool.json`` (canonical JSON, repositories sorted by id); return the file's SHA-256.

    The protocol commits that hash before any draw (section 2, section 7 step 2). The same query,
    date and repositories, in any order, give the same bytes and the same hash. An existing file is
    replaced: the repository's history is the record of what was committed. The parent directory
    must exist.
    """
    data = pool_bytes(pool_document(query_text, query_date, repos))
    with open(path, "wb") as handle:
        handle.write(data)
    return _sha256(data)

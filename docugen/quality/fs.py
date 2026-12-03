"""Reading the two trees: the delivered documents and the source they describe.

The scorer reads files; it never runs, imports or evaluates anything it reads. Every limit lives here, and
the rule for all of them is the same: over a limit a component is ``not_measured``, never a partial number.

A file is part of the source only if the walk found it as a regular file without crossing a symbolic link:
``os.scandir`` entries that are links are skipped, and so are directories reached through one. A citation
or a link is resolved ONLY against that listing, so a link inside the tree that points outside it (or a
``../`` path) can not make a file "exist". When a file is read, it is opened with ``O_NOFOLLOW``.
"""

from __future__ import annotations

import os
import posixpath
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field

MAX_FILE_BYTES = 1 << 20        # a source file larger than this is not indexed (and not read for a citation)
MAX_TOTAL_BYTES = 64 << 20      # all indexable source text; over it the identifier index is not_measured
MAX_DOC_BYTES = 2 << 20         # one Markdown document (the same cap as docugen.verify.md_policy)
TIME_BUDGET_SECONDS = 40.0      # the whole run; a component that cannot finish is not_measured
BINARY_PROBE_BYTES = 8192

# Not source: version-control data and dependency or cache trees. Skipped by name, at any depth.
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", ".mypy_cache", ".pytest_cache"})

# Files that are binary by their extension: they are listed (a document may name them) but never read.
BINARY_EXTENSIONS = frozenset({
    "png", "jpg", "jpeg", "gif", "ico", "bmp", "webp", "pdf", "zip", "gz", "tgz", "bz2", "xz", "7z", "tar", "jar",
    "war", "whl", "woff", "woff2", "ttf", "otf", "eot", "so", "dll", "dylib", "exe", "bin", "class", "pyc", "o",
    "a", "mp3", "mp4", "mov", "avi", "wasm", "sqlite", "db", "parquet", "pickle", "pkl",
})


class BudgetExceeded(Exception):
    """The run's time budget ran out. Caught per component: that component is not_measured."""


class OverLimit(Exception):
    """A size limit was exceeded. Caught per component: that component is not_measured."""


class NoSourceText(Exception):
    """The source tree has no text file to index: an identifier lookup would call every name missing."""


class ScoreInputError(Exception):
    """The trees can not be read at all (not a directory, unreadable): the CLI exits 2."""


class Budget:
    """The ONLY reader of a clock in the package, and it never changes a value: it can only stop a run.

    ``clock`` is injectable so tests can run out of time without waiting.
    """

    def __init__(self, seconds: float = TIME_BUDGET_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._deadline = clock() + seconds

    def check(self) -> None:
        if self._clock() > self._deadline:
            raise BudgetExceeded


@dataclass
class Listing:
    """What a walk found: regular files (relative POSIX path -> size) and directories."""

    root: str
    files: dict[str, int] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=set)
    links_skipped: int = 0

    def text_candidate_bytes(self) -> int:
        """Bytes a text index would have to read: files within the size cap that are not binary by extension."""
        total = 0
        for rel, size in self.files.items():
            if size <= MAX_FILE_BYTES and not is_binary_name(rel):
                total += size
        return total

    def suffix_paths(self, prefix: str = "") -> set[str]:
        """Every path and every suffix of it that starts at a '/' boundary (``a/b/c.py``, ``b/c.py``, ``c.py``)."""
        out: set[str] = set()
        for rel in self.files.keys() | self.dirs:
            full = posixpath.join(prefix, rel) if prefix else rel
            parts = full.split("/")
            for i in range(len(parts)):
                out.add("/".join(parts[i:]))
        return out


def is_binary_name(rel: str) -> bool:
    ext = rel.rpartition(".")[2].lower() if "." in rel.rsplit("/", 1)[-1] else ""
    return ext in BINARY_EXTENSIONS


def list_tree(root: str, budget: Budget) -> Listing:
    """Walk ``root`` in sorted order, skipping links and ``SKIP_DIRS``. Raises ScoreInputError if it is not a directory."""
    try:
        real = os.path.realpath(root)
        if not os.path.isdir(real):
            raise ScoreInputError("not a directory")
    except OSError as exc:
        raise ScoreInputError("cannot read directory") from exc
    listing = Listing(real)
    stack: list[tuple[str, str]] = [(real, "")]
    while stack:
        budget.check()
        abs_dir, rel_dir = stack.pop()
        try:
            with os.scandir(abs_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[tuple[str, str]] = []
        for entry in entries:
            name = entry.name
            rel = f"{rel_dir}/{name}" if rel_dir else name
            try:
                if entry.is_symlink():
                    listing.links_skipped += 1
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if name in SKIP_DIRS:
                        continue
                    listing.dirs.add(rel)
                    subdirs.append((entry.path, rel))
                elif entry.is_file(follow_symlinks=False):
                    listing.files[rel] = entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
        # depth-first in sorted order: reverse so that pop() yields the first directory next
        stack.extend(reversed(subdirs))
    return listing


def read_regular(root: str, rel: str, limit: int) -> bytes | None:
    """Read up to ``limit`` bytes of ``root/rel`` if it is a regular file, never through a link. None on any error.

    Returns ``limit + 1`` bytes when the file is larger, so the caller can tell "too large" from "fits".
    """
    path = os.path.join(root, *rel.split("/"))
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 16))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:BINARY_PROBE_BYTES]


def normalise_rel(path: str) -> str | None:
    """A repository-relative POSIX path, or None if it is absolute, escapes the root or is not a plain path."""
    if not path or "\x00" in path or "\\" in path or path.startswith("/"):
        return None
    norm = posixpath.normpath(path)
    if norm == "." or norm == ".." or norm.startswith("../"):
        return None
    return norm


@dataclass
class Doc:
    """One Markdown document of the delivered set."""

    path: str           # relative to the documents directory, POSIX
    text: str
    over_limit: bool = False


@dataclass
class DocSet:
    listing: Listing
    docs: list[Doc]
    over_limit: bool = False    # some document was larger than MAX_DOC_BYTES


def load_docs(docs_dir: str, budget: Budget) -> DocSet:
    listing = list_tree(docs_dir, budget)
    docs: list[Doc] = []
    over = False
    for rel in sorted(listing.files):
        budget.check()
        if not rel.lower().endswith(".md"):
            continue
        data = read_regular(listing.root, rel, MAX_DOC_BYTES)
        if data is None:
            continue
        if len(data) > MAX_DOC_BYTES:
            over = True
            docs.append(Doc(rel, "", True))
            continue
        docs.append(Doc(rel, data.decode("utf-8", errors="replace")))
    return DocSet(listing, docs, over)

"""Helpers for the scorer's tests: small trees built in a temporary directory."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from docugen.quality.score import Report, score

REPO = Path(__file__).resolve().parents[2]
FIXTURE_DOCS = REPO / "tests" / "fixtures" / "quality" / "python-docs"
FIXTURE_SOURCE = REPO / "tests" / "fixtures" / "repos" / "python"


REFERENCE_LOOP_SECONDS = 0.08       # a fixed loop of 1.5 million additions, as timed in the container the time limits were set in


def _loop_seconds() -> float:
    start = time.perf_counter()
    n = 0
    for i in range(1_500_000):
        n += i % 7
    return time.perf_counter() - start


def _machine_factor() -> float:
    """How many times slower than the reference container this machine runs that fixed loop, between 1 and 3. The hostile-input
    limits were set there (the slowest hostile document takes about 2.3 s of its 3); a shared CI runner can be half as fast
    again, and a hostile document that took 3.47 s on one is what made this necessary (found 2026-12-03). A blow-up from a
    quadratic or cubic pattern takes tens of seconds to minutes, so scaling by at most 3 keeps every one of them caught."""
    best = min(_loop_seconds() for _ in range(3))
    return min(3.0, max(1.0, best / REFERENCE_LOOP_SECONDS))


MACHINE_FACTOR = _machine_factor()


def write_tree(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def run(tmp_path: Path, docs: dict[str, str], src: dict[str, str], **kw: object) -> Report:
    d = write_tree(tmp_path / "docs", docs)
    s = write_tree(tmp_path / "src", src)
    return score(str(d), str(s), **kw)  # type: ignore[arg-type]


def copy_fixture(tmp_path: Path, *, with_source: bool = False) -> tuple[Path, Path]:
    docs = tmp_path / "docs"
    shutil.copytree(FIXTURE_DOCS, docs)
    if with_source:
        src = tmp_path / "src"
        shutil.copytree(FIXTURE_SOURCE, src)
        return docs, src
    return docs, FIXTURE_SOURCE


def numbered_source(name: str = "a.py", n: int = 40) -> dict[str, str]:
    """A source file whose line i holds the unique name ``value_i`` (so that a token's place is known)."""
    return {name: "".join(f"value_{i:02d} = {i}\n" for i in range(1, n + 1))}

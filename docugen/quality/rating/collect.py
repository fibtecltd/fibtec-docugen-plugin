"""The collector of the blind rating protocol: scorer output to ``scores.json`` (sections 1, 5, 7).

    python -m docugen.quality.rating.collect --split F --sessions DIR --index index.json --batch B
        --ratings-file R --locks L --out scores.json [--weights W]

WHY: the analysis compares the owner's ratings with what the scorer says, and the protocol's whole
claim of blindness is that the scorer was run only AFTER the ratings were locked (section 1.2).
This is the one place where the scorer is run for the protocol, so the rule is kept here, by code
and not by habit: ``require_locked`` is called on the batch's ratings file BEFORE any scorer
function is reached (``_scorer`` is the one door to them), and a refusal runs nothing. The
scorer's own modules are not edited and are called as they are: the whole-session result by
``docugen.quality.score.score`` (what ``python -m docugen.quality score`` runs, in-process), and
the per-statement support by the same function ``score`` itself calls for it
(``citations.support_score``, with the same arguments), whose result is then checked against
the ``statement_scores`` the scorer returned for the session; a difference refuses the run
(``support_mismatch``) instead of writing a number the scorer did not give.

Reads ``SESSIONS/<session>/docs`` and ``SESSIONS/<session>/src``; writes only ``--out``, atomically.
Statement identity is (doc, line, col), as ``planted.Corpus`` gives it (the contract names it):
the statements are found by the scorer's own extraction and ``MIN_WORDS`` and never by its support
judgement, and the column is what tells apart two sentences that start on the same line.

``scores.json`` is the shared contract, ``sort_keys``, 2-space indent, one trailing newline::

    {"scorer_version": "DQ-0.3.1",
     "sessions": {sid: {"score": number|null, "repo": str, "side": "calibration"|"held_out",
                        "components": {name: number|null}}},
     "statements": {"<sid>:<n>": {"class": "SUPPORTED"|"PARTLY"|"NOT_SUPPORTED"}}}

Support 1 is SUPPORTED, 0.5 PARTLY, 0 NOT_SUPPORTED (protocol section 3). A statement the scorer
does not judge (no citation, no token to check, every cited file unreadable) gets NO entry: the
analysis counts it as excluded. ``score`` is null where the scorer gives none (its evidence is
below its limit); ``components`` has every id of the scorer's weight table, null where the
component was not measured or not applicable. Scores are written in full, never rounded: a rounded
score would make ties the scorer did not make.

Exit status: 0 done, 2 a refusal or a usage error. Every message is a fixed word, a count or a
number: never a repository name, a path, a document or a source line, so a log of a run holds
nothing of the sessions.

WHERE THE PROTOCOL OR THE BRIEF IS SILENT (the simplest reading was taken; change these first)
  1. The sessions scored are those listed in the index (the batch's own sessions), each of which
     must be in the split; not every session of the split. The protocol forbids running the scorer
     on a session whose ratings are not locked (1.2) and runs the held-out sessions only after
     the calibration ones (7.3), so "every session of the split" would score sessions of a batch
     that is not locked, or that has not been run. ``repo`` and ``side`` come from the split.
  2. The lock checked is the ``ratings`` entry of ``--batch``. The weights file is not checked
     against a lock (the protocol freezes the weights at step 8, after this step for the first
     batches).
  3. A session directory that is missing, or a tree the scorer cannot read, refuses the whole run:
     a silent hole in the scores would bias the test.
  4. Two statements with the same (doc, line, col) and different support (only possible for a
     statement that is not on one line, col -1) are ambiguous and get no entry.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NoReturn

from .locks import LockError, require_locked

SIDES = ("calibration", "held_out")
CLASS_OF_SUPPORT = ((1.0, "SUPPORTED"), (0.5, "PARTLY"), (0.0, "NOT_SUPPORTED"))
MAX_INPUT_BYTES = 64 << 20  # a split or an index; a larger file is not one of ours

_SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_ITEM_ID_RE = re.compile(r"(.+):([0-9]{1,9})")

# The whole vocabulary of this module's refusals (a lock refusal is printed as ``locks: <word>``).
WORDS = (
    "bad_split",
    "bad_index",
    "batch_mismatch",
    "unknown_session",
    "missing_session_dir",
    "scorer_input",
    "support_mismatch",
    "bad_support",
    "mixed_versions",
    "bad_weights",
    "write_failed",
    "usage",
)


class CollectError(Exception):
    """A refusal; the message is one fixed word of ``WORDS``."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


# ── the scorer, loaded only after the lock is checked ───────────────────────────────────────────
@dataclass(frozen=True)
class Scorer:
    """The scorer's entry points, as one object so that a test can see that none was reached."""

    score: Callable[..., Any]
    corpus: Callable[..., Any]
    source_files: Callable[..., Any]
    support_score: Callable[..., float | None]
    load_weights: Callable[[str], dict[str, float]]
    input_errors: tuple[type[BaseException], ...]


def _scorer() -> Scorer:
    """The scorer's entry points. Called only once the ratings are locked (protocol 1.2): it is the
    one door to the scorer, so that a test can show that a refusal never went through it."""
    from .. import citations
    from ..fs import ScoreInputError
    from ..model import load_weights
    from ..planted import Corpus
    from ..score import score

    return Scorer(
        score,
        Corpus,
        citations.SourceFiles,
        citations.support_score,
        load_weights,
        (OSError, ValueError, ScoreInputError),
    )


# ── the inputs ──────────────────────────────────────────────────────────────────────────────────
def _read_json(path: str, word: str) -> Any:
    try:
        if os.path.getsize(path) > MAX_INPUT_BYTES:
            raise CollectError(word)
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except CollectError:
        raise
    except (OSError, ValueError, RecursionError):
        raise CollectError(word) from None


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class SplitSession:
    repo: str
    side: str


def load_split(path: str) -> dict[str, SplitSession]:
    """session id -> (repo, side) of ``split.json``; refuses what the contract does not allow."""
    data = _read_json(path, "bad_split")
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("sessions"), list)
    ):
        raise CollectError("bad_split")
    out: dict[str, SplitSession] = {}
    for entry in data["sessions"]:
        if not isinstance(entry, dict):
            raise CollectError("bad_split")
        sid, repo, side = entry.get("session"), entry.get("repo"), entry.get("side")
        if not isinstance(sid, str) or _SESSION_ID_RE.fullmatch(sid) is None or sid in out:
            raise CollectError("bad_split")
        if not isinstance(repo, str) or not repo or len(repo) > 300 or not repo.isprintable():
            raise CollectError("bad_split")
        if side not in SIDES:
            raise CollectError("bad_split")
        out[sid] = SplitSession(repo, side)
    return out


@dataclass(frozen=True)
class IndexStatement:
    item_id: str
    session: str
    doc: str
    line: int
    col: int


def load_index(
    path: str, batch: str, split: Mapping[str, SplitSession]
) -> tuple[list[str], list[IndexStatement]]:
    """(the batch's session ids, sorted; the statements in file order), checked on the split."""
    data = _read_json(path, "bad_index")
    if not isinstance(data, dict) or data.get("version") != 1:
        raise CollectError("bad_index")
    if data.get("batch") != batch:
        raise CollectError("batch_mismatch")
    raw_sessions, raw_statements = data.get("sessions"), data.get("statements")
    if not isinstance(raw_sessions, list) or not isinstance(raw_statements, list):
        raise CollectError("bad_index")
    sessions: list[str] = []
    for sid in raw_sessions:
        if not isinstance(sid, str) or _SESSION_ID_RE.fullmatch(sid) is None or sid in sessions:
            raise CollectError("bad_index")
        if sid not in split:
            raise CollectError("unknown_session")
        sessions.append(sid)
    statements: list[IndexStatement] = []
    seen: set[str] = set()
    for entry in raw_statements:
        if not isinstance(entry, dict):
            raise CollectError("bad_index")
        item_id, sid, doc = entry.get("item_id"), entry.get("session"), entry.get("doc")
        line, col = entry.get("line"), entry.get("col")
        if not isinstance(item_id, str) or not isinstance(sid, str) or not isinstance(doc, str):
            raise CollectError("bad_index")
        m = _ITEM_ID_RE.fullmatch(item_id)
        if m is None or m.group(1) != sid or item_id in seen:
            raise CollectError("bad_index")
        if sid not in sessions:
            raise CollectError("bad_index")
        if not _is_int(line) or line < 1 or not _is_int(col) or col < -1:
            raise CollectError("bad_index")
        seen.add(item_id)
        statements.append(IndexStatement(item_id, sid, doc, line, col))
    return sorted(sessions), statements


# ── one session ─────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Outcome:
    version: str
    score: float | None
    components: dict[str, float | None]
    judged: dict[tuple[str, int, int], str]  # (doc, line, col) -> class, for the statements judged


def class_of(support: float) -> str:
    for value, name in CLASS_OF_SUPPORT:
        if support == value:
            return name
    raise CollectError("bad_support")


def score_session(
    scorer: Scorer, docs_dir: str, source_dir: str, weights: Mapping[str, float] | None
) -> Outcome:
    """Run the scorer in-process on one session and read its per-statement support.

    The statements come from ``planted.Corpus`` (the scorer's own extraction and its ``MIN_WORDS``);
    their support is worked out by ``support_score`` with the arguments ``citations.support`` uses
    (the statement's text included, for the directory rule), and must equal the scorer's own list,
    document by document and line by line, or the run is refused.
    """
    try:
        rep = scorer.score(
            docs_dir, source_dir, weights=weights, weights_custom=weights is not None
        )
        result = rep.result
        components: dict[str, float | None] = {cid: None for cid in sorted(result.weights)}
        for comp in result.components:
            components[comp.id] = comp.value
        judged: dict[tuple[str, int, int], str] = {}
        if rep.statement_scores:
            corpus = scorer.corpus(docs_dir, source_dir)
            files = scorer.source_files(corpus.source, exclude=corpus.inside)
            mine: list[tuple[str, int, float, int]] = []
            keys: list[tuple[str, int, int]] = []
            for st in corpus.stmts:
                if not st.cites or not st.tokens:  # no citation, or nothing for A1b to check
                    continue
                sc = scorer.support_score(st.tokens, st.cites, files, st.unit.text)
                if sc is None:  # every cited file unreadable: not judged
                    continue
                mine.append((st.doc, st.unit.line, sc, len(st.tokens)))
                keys.append((st.doc, st.unit.line, st.col))
            theirs = [
                (s.doc, s.line, s.score, s.tokens)
                for s in rep.statement_scores
                if s.doc in corpus.parsed
            ]
            if mine != theirs:
                raise CollectError("support_mismatch")
            ambiguous: set[tuple[str, int, int]] = set()
            for key, (_, _, sc, _) in zip(keys, mine, strict=True):
                cls = class_of(sc)
                if judged.setdefault(key, cls) != cls:
                    ambiguous.add(key)
            for key in ambiguous:
                del judged[key]
    except scorer.input_errors:
        raise CollectError("scorer_input") from None
    return Outcome(result.version, result.score, components, judged)


# ── the run ─────────────────────────────────────────────────────────────────────────────────────
def collect(
    *,
    split_path: str,
    sessions_dir: str,
    index_path: str,
    batch: str,
    ratings_file: str,
    locks_path: str,
    out_path: str,
    weights_path: str | None = None,
) -> dict[str, int]:
    """Check the lock, run the scorer on the batch, write ``out_path``; return the counts."""
    # 1. the ratings of this batch must be locked, and unchanged, before anything else is read
    #    and before any scorer function is reached (protocol 1.2)
    require_locked(locks_path, "ratings", batch, ratings_file)
    split = load_split(split_path)
    session_ids, statements = load_index(index_path, batch, split)
    for sid in session_ids:
        base = os.path.join(sessions_dir, sid)
        if not (
            os.path.isdir(os.path.join(base, "docs")) and os.path.isdir(os.path.join(base, "src"))
        ):
            raise CollectError("missing_session_dir")

    scorer = _scorer()
    weights: dict[str, float] | None = None
    if weights_path is not None:
        try:
            weights = scorer.load_weights(weights_path)
        except (OSError, ValueError):
            raise CollectError("bad_weights") from None

    version: str | None = None
    sessions_out: dict[str, dict[str, Any]] = {}
    judged_by_session: dict[str, dict[tuple[str, int, int], str]] = {}
    for sid in session_ids:
        base = os.path.join(sessions_dir, sid)
        outcome = score_session(
            scorer, os.path.join(base, "docs"), os.path.join(base, "src"), weights
        )
        if version is None:
            version = outcome.version
        elif outcome.version != version:
            raise CollectError("mixed_versions")
        sessions_out[sid] = {
            "score": outcome.score,
            "repo": split[sid].repo,
            "side": split[sid].side,
            "components": outcome.components,
        }
        judged_by_session[sid] = outcome.judged

    statements_out: dict[str, dict[str, str]] = {}
    for st in statements:
        cls = judged_by_session[st.session].get((st.doc, st.line, st.col))
        if cls is not None:
            statements_out[st.item_id] = {"class": cls}
    scorer_version = version if version is not None else _scorer_version()
    text = (
        json.dumps(
            {
                "scorer_version": scorer_version,
                "sessions": sessions_out,
                "statements": statements_out,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    _write_atomic(out_path, text)
    return {
        "sessions": len(sessions_out),
        "null_scores": sum(1 for s in sessions_out.values() if s["score"] is None),
        "statements": len(statements),
        "judged": len(statements_out),
        "unjudged": len(statements) - len(statements_out),
    }


def _scorer_version() -> str:
    """The scorer's version when no session was run (an empty batch): read, not guessed."""
    from ..model import VERSION

    return VERSION


def _write_atomic(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".scores-", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise CollectError("write_failed") from None


# ── the command line ────────────────────────────────────────────────────────────────────────────
class _Parser(argparse.ArgumentParser):
    """A parser whose refusal is a fixed word: argparse would echo the offending argument."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print("collect: usage", file=sys.stderr)
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    ap = _Parser(
        prog="python -m docugen.quality.rating.collect", description=__doc__.split("\n\n")[0]
    )
    ap.add_argument("--split", required=True, help="split.json")
    ap.add_argument(
        "--sessions", required=True, help="directory with <session>/docs and <session>/src"
    )
    ap.add_argument("--index", required=True, help="index.json of the batch")
    ap.add_argument("--batch", required=True)
    ap.add_argument("--ratings-file", required=True, help="the batch's locked ratings file")
    ap.add_argument("--locks", required=True, help="locks.json")
    ap.add_argument("--out", required=True, help="scores.json to write")
    ap.add_argument("--weights", help="a JSON file that replaces the scorer's weights table")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        counts = collect(
            split_path=args.split,
            sessions_dir=args.sessions,
            index_path=args.index,
            batch=args.batch,
            ratings_file=args.ratings_file,
            locks_path=args.locks,
            out_path=args.out,
            weights_path=args.weights,
        )
    except LockError as exc:
        print(f"collect: locks: {exc.word}", file=sys.stderr)
        return 2
    except CollectError as exc:
        print(f"collect: {exc.word}", file=sys.stderr)
        return 2
    except Exception as exc:  # only the class is printed: a message could hold a line of a document
        print(f"collect: error {type(exc).__name__}", file=sys.stderr)
        return 2
    print("collect: " + " ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

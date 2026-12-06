"""The lock tool of the blind rating protocol (protocol section 1: lock, then reveal).

    python -m docugen.quality.rating.locks add --locks F --role R [--batch B] --file P [--date D]
    python -m docugen.quality.rating.locks verify --locks F --root DIR
    python -m docugen.quality.rating.locks show --locks F

WHY: the protocol's order of events is its proof of blindness. A batch's ratings are locked (their
SHA-256 recorded with a date) BEFORE the scorer is run on that batch (section 1.2), and a locked
rating is never changed (section 1.4: a correction is an addendum with a role and batch of its
own). ``locks.json`` is the record of that order; this module is the only thing that writes it, and
``require_locked`` is the one question other tools ask of it.

``locks.json`` is ``{"version": 1, "locks": [{"role", "batch", "name", "sha256", "date"}]}``, the
entries sorted by (role, batch), written with a 2-space indent and one trailing newline, so that two
runs give the same bytes and a git diff shows exactly the entry added. ``name`` is the base name of
the file, never a path (a path would put a person's directory layout into the repository).

Roles: pool, split, packets, ratings, addenda, planted_manifest, weights. A (role, batch) pair has
at most ONE entry, ever: ``add`` refuses a second one whatever its hash, because relocking is
exactly the change the protocol forbids.

Exit status: 0 ran and (for verify) every entry ok; 1 verify found an entry that is not ok; 2 a
usage error or a refusal. Every message is a fixed word (and a file role), never a value read from
a file.

WHERE THE PROTOCOL IS SILENT (the simplest reading was taken; change these first)
  1. A batch is REQUIRED for packets, ratings and addenda (they are made per batch, section 1 and
     section 7) and OPTIONAL for pool, split, planted_manifest and weights (one of each in the
     whole protocol); a missing batch is the empty string in the file. A batch name is a letter or
     digit, then letters, digits, ``.``, ``_`` or ``-``, at most 64 characters in all.
  2. ``name`` is the base name of ``--file``. ``verify`` looks for ``DIR/<name>`` and treats a name
     that is not a plain base name (a separator, ``.``, ``..``) as ``missing``: it cannot be one
     this tool wrote.
  3. A date is ``YYYY-MM-DD`` and a real calendar day; the default is today's, read by ``_today``,
     the one place in this module that reads a clock (a test replaces it).
  4. ``verify`` and ``show`` need the locks file to exist; ``add`` creates it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from datetime import date
from typing import NoReturn

LOCKS_VERSION = 1
ROLES = ("pool", "split", "packets", "ratings", "addenda", "planted_manifest", "weights")
BATCH_REQUIRED = frozenset({"packets", "ratings", "addenda"})
ENTRY_KEYS = ("role", "batch", "name", "sha256", "date")
OK, MISSING, CHANGED = "ok", "missing", "changed"

_BATCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_HASH_RE = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1 << 16
MAX_LOCKS_BYTES = 4 << 20  # a locks file is a few lines; a larger one is not one of ours

# The whole vocabulary of refusals. Nothing is ever filled with a value read from a file.
WORDS = (
    "bad_role",
    "bad_batch",
    "batch_required",
    "bad_date",
    "bad_name",
    "missing_file",
    "already_locked",
    "no_locks_file",
    "bad_locks_file",
    "not_locked",
    "changed",
    "write_failed",
    "usage",
)


class LockError(Exception):
    """A refusal. ``word`` is one of ``WORDS``; the message is that word and nothing else."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


def _today() -> str:
    """Today's date, ISO. The ONLY clock read in this module; a test replaces it."""
    return date.today().isoformat()


def valid_batch(batch: str) -> bool:
    return _BATCH_RE.fullmatch(batch) is not None


def _valid_date(text: str) -> bool:
    if _DATE_RE.fullmatch(text) is None:
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _valid_name(name: str) -> bool:
    return (
        bool(name)
        and name not in (".", "..")
        and "/" not in name
        and "\\" not in name
        and name.isprintable()
    )


def file_sha256(path: str) -> str:
    """SHA-256 (hex) of a regular file's bytes; LockError("missing_file") for anything else."""
    digest = hashlib.sha256()
    try:
        if not os.path.isfile(path):
            raise LockError("missing_file")
        with open(path, "rb") as fh:
            while chunk := fh.read(_CHUNK):
                digest.update(chunk)
    except OSError:
        raise LockError("missing_file") from None
    return digest.hexdigest()


def _check_role_batch(role: str, batch: str | None) -> str:
    """The batch as stored ("" when there is none), after the checks of role and batch."""
    if role not in ROLES:
        raise LockError("bad_role")
    if batch is None or batch == "":
        if role in BATCH_REQUIRED:
            raise LockError("batch_required")
        return ""
    if not valid_batch(batch):
        raise LockError("bad_batch")
    return batch


def load_locks(path: str, *, create: bool = False) -> list[dict[str, str]]:
    """The entries of a locks file, strictly validated; ``create``: a missing file is no entries."""
    if not os.path.exists(path):
        if create:
            return []
        raise LockError("no_locks_file")
    try:
        if os.path.getsize(path) > MAX_LOCKS_BYTES:
            raise LockError("bad_locks_file")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except LockError:
        raise
    except (OSError, ValueError, RecursionError):
        raise LockError("bad_locks_file") from None
    if not isinstance(data, dict) or set(data) != {"version", "locks"}:
        raise LockError("bad_locks_file")
    version = data["version"]
    if isinstance(version, bool) or version != LOCKS_VERSION or not isinstance(data["locks"], list):
        raise LockError("bad_locks_file")
    entries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in data["locks"]:
        if not isinstance(raw, dict) or set(raw) != set(ENTRY_KEYS):
            raise LockError("bad_locks_file")
        if not all(isinstance(raw[k], str) for k in ENTRY_KEYS):
            raise LockError("bad_locks_file")
        role, batch = raw["role"], raw["batch"]
        if role not in ROLES or (batch != "" and not valid_batch(batch)):
            raise LockError("bad_locks_file")
        if not _HASH_RE.fullmatch(raw["sha256"]) or not _valid_date(raw["date"]):
            raise LockError("bad_locks_file")
        if not raw["name"] or not raw["name"].isprintable():
            raise LockError("bad_locks_file")
        if (role, batch) in seen:
            raise LockError("bad_locks_file")
        seen.add((role, batch))
        entries.append({k: raw[k] for k in ENTRY_KEYS})
    return entries


def dumps_locks(entries: Sequence[dict[str, str]]) -> str:
    """The canonical text of a locks file: sorted by (role, batch), 2-space indent, newline."""
    ordered = sorted(entries, key=lambda e: (e["role"], e["batch"]))
    body = {"version": LOCKS_VERSION, "locks": [{k: e[k] for k in ENTRY_KEYS} for e in ordered]}
    return json.dumps(body, indent=2) + "\n"


def _write_locks(path: str, entries: Sequence[dict[str, str]]) -> None:
    """Replace the file in one step, so that a crash never leaves half a locks file."""
    directory = os.path.dirname(os.path.abspath(path))
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".locks-", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(dumps_locks(entries))
        os.replace(tmp, path)
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise LockError("write_failed") from None


def add_lock(
    locks_path: str, role: str, batch: str | None, file: str, date_text: str | None = None
) -> dict[str, str]:
    """Record the SHA-256 of ``file`` under (role, batch). Refuses a second entry for the pair."""
    stored_batch = _check_role_batch(role, batch)
    when = _today() if date_text is None else date_text
    if not _valid_date(when):
        raise LockError("bad_date")
    name = os.path.basename(file)
    if not _valid_name(name):
        raise LockError("bad_name")
    entries = load_locks(locks_path, create=True)
    if any(e["role"] == role and e["batch"] == stored_batch for e in entries):
        # a rating is never changed after the lock (protocol 1.4): relocking is that change
        raise LockError("already_locked")
    entry = {
        "role": role,
        "batch": stored_batch,
        "name": name,
        "sha256": file_sha256(file),
        "date": when,
    }
    _write_locks(locks_path, [*entries, entry])
    return entry


def verify_locks(locks_path: str, root: str) -> list[tuple[dict[str, str], str]]:
    """Each entry with ``ok``, ``missing`` or ``changed``, from the hash of ``root/<name>`` now."""
    out: list[tuple[dict[str, str], str]] = []
    for entry in load_locks(locks_path):
        if not _valid_name(entry["name"]):
            out.append((entry, MISSING))
            continue
        try:
            now = file_sha256(os.path.join(root, entry["name"]))
        except LockError:
            out.append((entry, MISSING))
            continue
        out.append((entry, OK if now == entry["sha256"] else CHANGED))
    return out


def require_locked(locks_path: str, role: str, batch: str | None, file: str) -> None:
    """Return only if (role, batch) is locked and ``file`` still has the recorded hash.

    Raises LockError: ``not_locked`` (no entry), ``missing_file`` (the file cannot be read),
    ``changed`` (the hash differs), or a refusal about the locks file, the role or the batch.
    """
    stored_batch = _check_role_batch(role, batch)
    entries = load_locks(locks_path)
    for entry in entries:
        if entry["role"] == role and entry["batch"] == stored_batch:
            if file_sha256(file) != entry["sha256"]:
                raise LockError("changed")
            return
    raise LockError("not_locked")


# ── the command line ─────────────────────────────────────────────────────────────────────────────
class _Parser(argparse.ArgumentParser):
    """A parser whose refusal is a fixed word: argparse would echo the offending argument."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print("locks: usage", file=sys.stderr)
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    ap = _Parser(
        prog="python -m docugen.quality.rating.locks", description=__doc__.split("\n\n")[0]
    )
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    add = sub.add_parser("add", help="lock a file under a role and a batch")
    add.add_argument("--locks", required=True)
    add.add_argument("--role", required=True)
    add.add_argument("--batch")
    add.add_argument("--file", required=True)
    add.add_argument("--date")
    ver = sub.add_parser("verify", help="recompute every entry's hash")
    ver.add_argument("--locks", required=True)
    ver.add_argument("--root", required=True)
    show = sub.add_parser("show", help="print the table")
    show.add_argument("--locks", required=True)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "add":
            entry = add_lock(args.locks, args.role, args.batch, args.file, args.date)
            print(
                f"locks: added role={entry['role']} batch={entry['batch'] or '-'} "
                f"sha256={entry['sha256']}"
            )
            return 0
        if args.cmd == "show":
            print("\t".join(ENTRY_KEYS))
            for e in sorted(load_locks(args.locks), key=lambda e: (e["role"], e["batch"])):
                print("\t".join(e[k] if e[k] else "-" for k in ENTRY_KEYS))
            return 0
        results = verify_locks(args.locks, args.root)
    except LockError as exc:
        print(f"locks: {exc.word}", file=sys.stderr)
        return 2
    bad = 0
    for e, status in results:
        print(f"{status}\t{e['role']}\t{e['batch'] or '-'}\t{e['name']}")
        bad += status != OK
    print(f"locks: entries={len(results)} not_ok={bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

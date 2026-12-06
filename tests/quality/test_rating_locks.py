"""The lock tool of the rating protocol: add, verify, show, and require_locked."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from docugen.quality.rating import locks
from docugen.quality.rating.locks import LockError, main, require_locked
from tests.quality.util import REPO

DAY = "2026-12-06"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(path: Path, data: bytes = b"a,b\n1,2\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def add(
    locks_file: Path, role: str, file: Path, batch: str | None = None, date: str | None = DAY
) -> int:
    argv = ["add", "--locks", str(locks_file), "--role", role, "--file", str(file)]
    if batch is not None:
        argv += ["--batch", batch]
    if date is not None:
        argv += ["--date", date]
    return main(argv)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(locks, "_today", lambda: "2026-12-05")


# ── add ─────────────────────────────────────────────────────────────────────────────────────────
def test_add_writes_the_entry_in_the_exact_format(tmp_path: Path) -> None:
    f = put(tmp_path / "deep" / "dir" / "ratings-b1.csv", b"x\n")
    lf = tmp_path / "locks.json"
    assert add(lf, "ratings", f, "b1") == 0
    expected = {
        "version": 1,
        "locks": [
            {
                "role": "ratings",
                "batch": "b1",
                "name": "ratings-b1.csv",
                "sha256": sha(b"x\n"),
                "date": DAY,
            }
        ],
    }
    assert lf.read_text() == json.dumps(expected, indent=2) + "\n"
    # the name is the base name only: no part of the directory layout is recorded
    assert "deep" not in lf.read_text() and str(tmp_path) not in lf.read_text()


def test_entries_are_sorted_whatever_the_order_added(tmp_path: Path) -> None:
    lf = tmp_path / "locks.json"
    for role, batch in (
        ("weights", None),
        ("ratings", "b2"),
        ("pool", None),
        ("ratings", "b1"),
        ("addenda", "b1"),
    ):
        assert add(lf, role, put(tmp_path / f"{role}-{batch}.dat", role.encode()), batch) == 0
    got = [(e["role"], e["batch"]) for e in json.loads(lf.read_text())["locks"]]
    assert got == sorted(got)
    assert got == [
        ("addenda", "b1"),
        ("pool", ""),
        ("ratings", "b1"),
        ("ratings", "b2"),
        ("weights", ""),
    ]
    assert lf.read_text().endswith("}\n") and not lf.read_text().endswith("\n\n")


def test_same_inputs_give_the_same_bytes(tmp_path: Path) -> None:
    f = put(tmp_path / "r.csv")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    for lf in (a, b):
        add(lf, "ratings", f, "b1")
        add(lf, "split", put(tmp_path / "split.json", b"{}"))
    assert a.read_bytes() == b.read_bytes()


def test_the_default_date_is_the_clock_the_test_replaced(tmp_path: Path, clock: None) -> None:
    lf = tmp_path / "locks.json"
    assert add(lf, "ratings", put(tmp_path / "r.csv"), "b1", date=None) == 0
    assert json.loads(lf.read_text())["locks"][0]["date"] == "2026-12-05"


def test_the_clock_is_read_in_one_place_only() -> None:
    src = (REPO / "docugen" / "quality" / "rating" / "locks.py").read_text()
    assert src.count("date.today") == 1
    assert "import time" not in src and ".now(" not in src and "utcnow" not in src


def test_a_second_entry_for_the_same_role_and_batch_is_refused_whatever_its_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lf = tmp_path / "locks.json"
    f = put(tmp_path / "r.csv", b"first\n")
    assert add(lf, "ratings", f, "b1") == 0
    before = lf.read_bytes()
    capsys.readouterr()
    # the same file again, then a changed file, then another file under the same role and batch
    assert add(lf, "ratings", f, "b1") == 2
    f.write_bytes(b"second\n")
    assert add(lf, "ratings", f, "b1", date="2026-12-07") == 2
    assert add(lf, "ratings", put(tmp_path / "other.csv", b"third\n"), "b1") == 2
    err = capsys.readouterr().err
    assert err.count("locks: already_locked") == 3
    assert lf.read_bytes() == before
    # a different batch, or a different role, is a different pair
    assert add(lf, "ratings", f, "b2") == 0
    assert add(lf, "addenda", f, "b1") == 0


@pytest.mark.parametrize(
    ("role", "batch", "word"),
    [
        ("grades", "b1", "bad_role"),
        ("", "b1", "bad_role"),
        ("Ratings", "b1", "bad_role"),
        ("ratings", "../b1", "bad_batch"),
        ("ratings", "b 1", "bad_batch"),
        ("ratings", ".b", "bad_batch"),
        ("ratings", "b" * 65, "bad_batch"),
        ("ratings", "b/1", "bad_batch"),
        ("pool", "a:b", "bad_batch"),
        ("ratings", None, "batch_required"),
        ("ratings", "", "batch_required"),
        ("packets", None, "batch_required"),
        ("addenda", None, "batch_required"),
    ],
)
def test_a_bad_role_or_batch_is_refused_with_a_fixed_word(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], role: str, batch: str | None, word: str
) -> None:
    lf = tmp_path / "locks.json"
    assert add(lf, role, put(tmp_path / "r.csv"), batch) == 2
    assert capsys.readouterr().err == f"locks: {word}\n"
    assert not lf.exists()


def test_a_missing_file_or_a_directory_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lf = tmp_path / "locks.json"
    assert add(lf, "ratings", tmp_path / "nope.csv", "b1") == 2
    (tmp_path / "adir").mkdir()
    assert add(lf, "ratings", tmp_path / "adir", "b1") == 2
    assert capsys.readouterr().err == "locks: missing_file\nlocks: missing_file\n"
    assert not lf.exists()


@pytest.mark.parametrize(
    "date",
    [
        "2026-13-01",
        "2026-02-30",
        "20261205",
        "2026-1-5",
        "today",
        "2026-12-05T10:00",
        "2026-W49-1",
        " 2026-12-05",
        "",
    ],
)
def test_a_date_that_is_not_iso_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], date: str
) -> None:
    assert add(tmp_path / "locks.json", "ratings", put(tmp_path / "r.csv"), "b1", date=date) == 2
    assert capsys.readouterr().err == "locks: bad_date\n"


def test_a_name_that_is_not_a_base_name_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # a name with a control character cannot be recorded (it would break the table and the diff)
    assert add(tmp_path / "locks.json", "ratings", put(tmp_path / "a\nb.csv"), "b1") == 2
    assert capsys.readouterr().err == "locks: bad_name\n"


def test_an_unreadable_or_invalid_locks_file_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lf = tmp_path / "locks.json"
    f = put(tmp_path / "r.csv")
    for bad in (
        b"not json",
        b"[]",
        b'{"version": 2, "locks": []}',
        b'{"version": 1}',
        json.dumps({"version": 1, "locks": [{"role": "ratings"}]}).encode(),
        json.dumps(
            {
                "version": 1,
                "locks": [
                    {"role": "ratings", "batch": "b", "name": "n", "sha256": "zz", "date": DAY}
                ],
            }
        ).encode(),
    ):
        lf.write_bytes(bad)
        assert add(lf, "pool", f) == 2
        assert lf.read_bytes() == bad
    assert capsys.readouterr().err == "locks: bad_locks_file\n" * 6


def test_a_locks_file_with_two_entries_for_one_pair_is_refused(tmp_path: Path) -> None:
    entry = {"role": "ratings", "batch": "b1", "name": "r.csv", "sha256": sha(b""), "date": DAY}
    lf = tmp_path / "locks.json"
    lf.write_text(json.dumps({"version": 1, "locks": [entry, dict(entry, name="s.csv")]}))
    with pytest.raises(LockError) as err:
        locks.load_locks(str(lf))
    assert err.value.word == "bad_locks_file"


def test_a_failed_write_leaves_no_temporary_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = put(tmp_path / "r.csv")
    assert add(tmp_path / "no" / "such" / "locks.json", "ratings", f, "b1") == 2
    assert capsys.readouterr().err == "locks: write_failed\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["r.csv"]


def test_every_word_a_refusal_can_carry_is_in_the_vocabulary(tmp_path: Path) -> None:
    f = put(tmp_path / "r.csv")
    seen = set()
    for call in (
        lambda: locks.add_lock(str(tmp_path / "l.json"), "x", "b", str(f)),
        lambda: locks.add_lock(str(tmp_path / "l.json"), "ratings", None, str(f)),
        lambda: locks.add_lock(str(tmp_path / "l.json"), "ratings", "b", str(f), "nope"),
        lambda: require_locked(str(tmp_path / "none.json"), "ratings", "b", str(f)),
    ):
        with pytest.raises(LockError) as err:
            call()
        seen.add(err.value.word)
        assert str(err.value) == err.value.word and err.value.word in locks.WORDS
    assert seen == {"bad_role", "batch_required", "bad_date", "no_locks_file"}


# ── verify and show ─────────────────────────────────────────────────────────────────────────────
def test_verify_says_ok_missing_or_changed_per_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lf = tmp_path / "locks.json"
    root = tmp_path / "repo"
    files = {n: put(root / n, n.encode()) for n in ("pool.json", "r1.csv", "r2.csv")}
    add(lf, "pool", files["pool.json"])
    add(lf, "ratings", files["r1.csv"], "b1")
    add(lf, "ratings", files["r2.csv"], "b2")
    capsys.readouterr()
    assert main(["verify", "--locks", str(lf), "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert [ln.split("\t")[0] for ln in out.splitlines()[:-1]] == ["ok", "ok", "ok"]
    assert out.splitlines()[-1] == "locks: entries=3 not_ok=0"

    files["r1.csv"].write_bytes(b"edited")
    files["r2.csv"].unlink()
    assert main(["verify", "--locks", str(lf), "--root", str(root)]) == 1
    out = capsys.readouterr().out
    rows = [ln.split("\t") for ln in out.splitlines()[:-1]]
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("ok", "pool", "-", "pool.json"),
        ("changed", "ratings", "b1", "r1.csv"),
        ("missing", "ratings", "b2", "r2.csv"),
    ]
    assert out.splitlines()[-1] == "locks: entries=3 not_ok=2"
    assert str(tmp_path) not in out  # the root is the caller's: it is never echoed


def test_verify_treats_a_name_that_is_not_a_base_name_as_missing(tmp_path: Path) -> None:
    secret = put(tmp_path / "outside.txt", b"x")
    base = {"role": "ratings", "batch": "b1", "sha256": sha(b"x"), "date": DAY}
    for name in ("../outside.txt", "sub/../../outside.txt", "..", "."):
        lf = tmp_path / "locks.json"
        lf.write_text(json.dumps({"version": 1, "locks": [dict(base, name=name)]}))
        (tmp_path / "root").mkdir(exist_ok=True)
        assert [s for _, s in locks.verify_locks(str(lf), str(tmp_path / "root"))] == ["missing"]
    assert secret.exists()


def test_verify_and_show_need_the_locks_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["verify", "--locks", str(tmp_path / "none.json"), "--root", str(tmp_path)]) == 2
    assert main(["show", "--locks", str(tmp_path / "none.json")]) == 2
    assert capsys.readouterr().err == "locks: no_locks_file\n" * 2


def test_show_prints_the_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lf = tmp_path / "locks.json"
    add(lf, "weights", put(tmp_path / "w.json", b"{}"))
    add(lf, "ratings", put(tmp_path / "r.csv", b"r"), "b1")
    capsys.readouterr()
    assert main(["show", "--locks", str(lf)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "role\tbatch\tname\tsha256\tdate",
        f"ratings\tb1\tr.csv\t{sha(b'r')}\t{DAY}",
        f"weights\t-\tw.json\t{sha(b'{}')}\t{DAY}",
    ]


# ── require_locked ──────────────────────────────────────────────────────────────────────────────
def test_require_locked_passes_only_for_a_locked_unchanged_file(tmp_path: Path) -> None:
    lf = tmp_path / "locks.json"
    f = put(tmp_path / "r.csv", b"v1")
    with pytest.raises(LockError) as err:
        require_locked(str(lf), "ratings", "b1", str(f))
    assert err.value.word == "no_locks_file"
    add(lf, "ratings", f, "b1")
    require_locked(str(lf), "ratings", "b1", str(f))  # locked and unchanged
    for role, batch, word in (
        ("ratings", "b2", "not_locked"),
        ("addenda", "b1", "not_locked"),
        ("ratings", "bad batch", "bad_batch"),
        ("ratings", None, "batch_required"),
        ("nope", "b1", "bad_role"),
    ):
        with pytest.raises(LockError) as err:
            require_locked(str(lf), role, batch, str(f))
        assert err.value.word == word
    f.write_bytes(b"v2")
    with pytest.raises(LockError) as err:
        require_locked(str(lf), "ratings", "b1", str(f))
    assert err.value.word == "changed"
    f.unlink()
    with pytest.raises(LockError) as err:
        require_locked(str(lf), "ratings", "b1", str(f))
    assert err.value.word == "missing_file"


def test_require_locked_finds_a_role_without_a_batch(tmp_path: Path) -> None:
    lf = tmp_path / "locks.json"
    f = put(tmp_path / "w.json", b"{}")
    add(lf, "weights", f)
    require_locked(str(lf), "weights", None, str(f))
    require_locked(str(lf), "weights", "", str(f))


# ── the module as a command ─────────────────────────────────────────────────────────────────────
def test_a_usage_error_is_a_fixed_word_and_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["add", "--locks", "x", "--bogus-value-that-must-not-echo"])
    assert stop.value.code == 2
    assert "bogus" not in capsys.readouterr().err.replace("--locks", "")


def test_the_command_runs_as_a_module(tmp_path: Path) -> None:
    f = put(tmp_path / "r.csv", b"cmd")
    lf = tmp_path / "locks.json"
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"}
    run = [sys.executable, "-m", "docugen.quality.rating.locks"]
    done = subprocess.run(
        [
            *run,
            "add",
            "--locks",
            str(lf),
            "--role",
            "ratings",
            "--batch",
            "b1",
            "--file",
            str(f),
            "--date",
            DAY,
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0 and sha(b"cmd") in done.stdout
    done = subprocess.run(
        [*run, "verify", "--locks", str(lf), "--root", str(tmp_path)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0 and done.stdout.splitlines()[0].startswith("ok\t")

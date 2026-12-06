"""The rating analysis: known values for the statistics, the thresholds at their edges, the
clustered bootstrap, the exclusions, the addendum run, the stop check, and refusals that never
echo a row."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import pytest

from docugen.quality.rating import analysis as A

LABELS = {2: "SUPPORTED", 1: "PARTLY", 0: "NOT SUPPORTED"}
SECRET = "SECRET-sk-123"


# ── builders ─────────────────────────────────────────────────────────────────────────────────────
def stmt_row(item_id, label, note="n", batch="b1", kind="statement"):
    rating = {"SUPPORTED": "2", "PARTLY": "1", "NOT SUPPORTED": "0", "CANNOT JUDGE": ""}[label]
    return [item_id, kind, batch, "2026-12-10", rating, label, note]


def sess_row(item_id, items, rating=None, note="n", batch="b1", kind="session"):
    label = ";".join(f"{k}={v}" for k, v in zip(A.ITEM_KEYS, items, strict=True))
    shown = f"{sum(items) / 4:.2f}" if rating is None else rating
    return [item_id, kind, batch, "2026-12-10", shown, label, note]


def write_csv(path, rows, header=None):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header or list(A.COLUMNS))
        writer.writerows(rows)
    return str(path)


def write_json(path, data):
    Path(path).write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def grade_items(i):
    return (i % 5, (i // 5) % 5, (i * 3) % 5, (i // 2) % 5)


CYCLE = (2, 2, 2, 1, 0)


def held_world(n=40, null=(), id_prefix="S"):
    """40 held-out sessions in 20 repositories (two sessions each), 4 statements each: 160 drawn,
    10 of them CANNOT JUDGE, so 150 carry a verdict. The score follows the grade closely."""
    sessions, statements, rows = {}, {}, []
    for i in range(n):
        sid = f"{id_prefix}{i:03d}"
        items = grade_items(i)
        score = None if i in null else round(sum(items) / 16 + i * 1e-6, 9)
        sessions[sid] = {"score": score, "repo": f"repo{i // 2}", "side": "held_out"}
        rows.append(sess_row(sid, items))
        for j in range(4):
            idx = i * 4 + j
            rater = CYCLE[idx % 5]
            label = "CANNOT JUDGE" if idx % 16 == 7 else LABELS[rater]
            rows.append(stmt_row(f"{sid}:{j}", label))
            scorer = 2 if idx % 20 == 3 else rater      # eight places: the scorer one class up
            statements[f"{sid}:{j}"] = {"class": A.CLASS_NAMES[scorer]}
    return {"rows": rows, "scores": {"scorer_version": "DQ-0.3.0", "sessions": sessions,
                                     "statements": statements}}


def calib_world(n=20, reverse=False, components=True, constant_score=False):
    sessions, rows = {}, []
    for i in range(n):
        sid = f"C{i:02d}"
        items = grade_items(i)
        grade = sum(items) / 4
        score = 0.5 if constant_score else (1 - grade / 4 if reverse else grade / 4) + i * 1e-6
        entry = {"score": score, "repo": f"crepo{i}", "side": "calibration"}
        if components:
            entry["components"] = {"A1": grade / 4, "A2": 0.4 + 0.1 * grade / 4, "B1": 0.5}
        sessions[sid] = entry
        rows.append(sess_row(sid, items))
    return {"rows": rows, "scores": {"scorer_version": "DQ-0.3.0", "sessions": sessions,
                                     "statements": {}}}


def run(tmp_path, capsys, world, cmd="analyse", extra=(), seed=7, resamples=200, ratings_rows=None,
        addenda=None, rerate=None):
    args = [cmd, "--ratings", write_csv(tmp_path / "r.csv", ratings_rows or world["rows"]),
            "--scores", write_json(tmp_path / "s.json", world["scores"]),
            "--seed", str(seed)]
    if resamples is not None:
        args += ["--resamples", str(resamples)]
    if addenda is not None:
        args += ["--addenda", write_csv(tmp_path / "a.csv", addenda)]
    if rerate is not None:
        args += ["--rerate", write_csv(tmp_path / "rr.csv", rerate)]
    code = A.main([*args, *extra])
    out = capsys.readouterr()
    return code, out.out, out.err


def run_json(tmp_path, capsys, world, **kw):
    code, out, err = run(tmp_path, capsys, world, **kw)
    assert code == 0, err
    return json.loads(out)


def objects(sessions, statements=None, version="T-1"):
    """Scores and graded Rows from {sid: (score, repo, grade)}, for tests that skip the files."""
    scorer_sessions = {s: A.ScorerSession(v[0], v[1], "held_out") for s, v in sessions.items()}
    scores = A.Scores(version, scorer_sessions, statements or {})
    graded = {s: A.Row(s, "session", v[2]) for s, v in sessions.items()}
    return graded, scores


# ── Spearman: hand-computed values ───────────────────────────────────────────────────────────────
def test_spearman_without_ties_is_one_minus_six_d_squared_over_n_cube_minus_n():
    # x ranks 1..5, y = 2,1,4,3,5: d = (1,-1,1,-1,0), sum d^2 = 4, rho = 1 - 6*4/(5*24) = 0.8
    assert A.spearman([1, 2, 3, 4, 5], [2, 1, 4, 3, 5]) == pytest.approx(0.8)


def test_spearman_with_ties_uses_average_ranks():
    # x = 1,2,2,3 -> ranks 1, 2.5, 2.5, 4 ; y = 1,3,2,4 -> ranks 1,3,2,4 ; means 2.5 and 2.5
    # dx = (-1.5,0,0,1.5), dy = (-1.5,.5,-.5,1.5): sum dx dy = 4.5, sum dx^2 = 4.5, sum dy^2 = 5
    # rho = 4.5 / sqrt(4.5 * 5) = 3 / sqrt(10)
    assert A.spearman([1, 2, 2, 3], [1, 3, 2, 4]) == pytest.approx(3 / math.sqrt(10))


def test_spearman_extremes_and_undefined_cases():
    assert A.spearman([1, 2, 3], [9, 5, 1]) == pytest.approx(-1.0)
    assert A.spearman([1, 2, 3], [5, 5, 5]) is None        # a constant variable has no rank order
    assert A.spearman([1.0], [2.0]) is None
    with pytest.raises(ValueError):
        A.spearman([1, 2], [1])


# ── weighted kappa: hand-computed values ────────────────────────────────────────────────────────
def test_weighted_kappa_hand_values():
    # rows the rater, columns the scorer. N = 15, row sums (4,5,6), column sums (4,4,7).
    # observed: weight 1 cells 1 + 1 + 2 + 1 = 5, weight 4 cells 0           -> sum w O = 5
    # expected numerators r_i c_j: weight 1: 4*4 + 5*4 + 5*7 + 6*4 = 95; weight 4: (4*7 + 6*4) = 52
    # sum w r c = 95 + 4*52 = 303 ; kappa = 1 - N * 5 / 303 = 1 - 75/303 = 76/101
    assert A.weighted_kappa([[3, 1, 0], [1, 2, 2], [0, 1, 5]]) == pytest.approx(76 / 101, abs=1e-15)
    # a symmetric one: N = 15, margins (3,5,7) both ways: sum w O = 4, sum w r c = 100 + 4*42 = 268
    # kappa = 1 - 15 * 4 / 268 = 52/67
    assert A.weighted_kappa([[2, 1, 0], [1, 3, 1], [0, 1, 6]]) == pytest.approx(52 / 67, abs=1e-15)


def test_weighted_kappa_from_pairs_is_exactly_seven_tenths():
    # rater 2,2,1,0,2,1 against scorer 2,1,1,0,2,2: rows (1,0,0) (0,1,1) (0,1,2), N = 6,
    # margins (1,2,3)
    # sum w O = 1 + 1 = 2 ; sum w r c = 2 + 2 + 6 + 6 + 4*(3 + 3) = 40 ; kappa = 1 - 6*2/40 = 0.7
    rater, scorer = [2, 2, 1, 0, 2, 1], [2, 1, 1, 0, 2, 2]
    matrix = A._matrix(zip(rater, scorer, strict=True), 3)
    assert matrix == [[1, 0, 0], [0, 1, 1], [0, 1, 2]]
    assert A.weighted_kappa(matrix) == 0.7        # exact, so a kappa of 0.7 is not "below 0.7"


def test_weighted_kappa_boundaries():
    assert A.weighted_kappa([[5, 0, 0], [0, 4, 0], [0, 0, 3]]) == 1.0
    assert A.weighted_kappa([[1, 0, 1], [0, 0, 0], [1, 0, 1]]) == 0.0     # chance: 1 - 4*8/32
    assert A.weighted_kappa([[0, 0, 0], [0, 0, 0], [0, 0, 7]]) is None    # one category only
    assert A.weighted_kappa([[0, 0, 0], [0, 0, 0], [0, 0, 0]]) is None


# ── planted errors: the exact upper bound ───────────────────────────────────────────────────────
def test_miss_bound_zero_misses_in_thirty_is_0950():
    assert round(A.miss_bound(0, 30), 4) == 0.0950
    assert A.miss_bound(0, 30) == pytest.approx(1 - 0.05 ** (1 / 30), abs=1e-15)


def test_miss_bound_one_miss_in_thirty_is_over_ten_percent():
    bound = A.miss_bound(1, 30)
    assert bound > 0.10 and bound == pytest.approx(0.1486, abs=5e-5)
    # the bound is the p at which P(X <= 1) falls to 5%: checked by the plain binomial sum
    cdf = sum(math.comb(30, i) * bound**i * (1 - bound) ** (30 - i) for i in range(2))
    assert cdf == pytest.approx(0.05, abs=1e-9)


def test_miss_bound_shape():
    assert A.miss_bound(30, 30) == 1.0
    assert A.miss_bound(0, 60) < A.miss_bound(0, 30) < A.miss_bound(1, 30) < A.miss_bound(2, 30)
    for bad in ((-1, 5), (6, 5), (0, 0)):
        with pytest.raises(ValueError):
            A.miss_bound(*bad)


def test_planted_verdict_applies_the_bar_and_the_minimum():
    assert A.planted_verdict(0, 30)["meets"] is True
    assert A.planted_verdict(1, 30)["meets"] is False
    short = A.planted_verdict(0, 29)              # 9.8%: under the bar, but under 30 plants
    assert short["bound_ok"] is True and short["enough_plants"] is False and short["meets"] is False
    assert A.planted_verdict(1, 100)["meets"] is True        # 1 - 0.05 bound ~ 4.7%


# ── the gates at their edges ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("n, nulls, lower, key, expected", [
    (40, 0, 0.5, "met", True),                    # the lower bound exactly at 0.5 is enough
    (40, 0, 0.4999999, "lower_bound_ok", False),
    (39, 0, 0.9, "enough_sessions", False),       # 39 held-out sessions are not 40
    (40, 12, 0.9, "null_share_ok", True),         # 12 of 40 is exactly 30%
    (40, 13, 0.9, "null_share_ok", False),        # 13 of 40 is above it
    (100, 30, 0.9, "met", True),
    (100, 31, 0.9, "met", False),
    (40, 0, None, "met", False),                  # no interval, no pass
    (0, 0, None, "null_share_ok", False),
])
def test_rho_gate_edges(n, nulls, lower, key, expected):
    assert A.rho_gate(n, nulls, lower)[key] is expected


@pytest.mark.parametrize("n, kappa, cj, rated, key, expected", [
    (150, 0.6, 0, 150, "met", True),              # kappa exactly 0.6 on exactly 150
    (150, 0.5999999, 0, 150, "kappa_ok", False),
    (149, 0.9, 0, 149, "enough_statements", False),
    (150, 0.9, 30, 200, "cannot_judge_share_ok", True),     # 30 of 200 is exactly 15%
    (150, 0.9, 31, 200, "cannot_judge_share_ok", False),
    (150, 0.9, 31, 200, "met", False),            # too many CANNOT JUDGE: the kappa test fails
    (150, None, 0, 150, "met", False),
    (0, None, 0, 0, "cannot_judge_share_ok", False),
])
def test_kappa_gate_edges(n, kappa, cj, rated, key, expected):
    assert A.kappa_gate(n, kappa, cj, rated)[key] is expected


def test_stop_rule_rho_edge():
    assert A.rho_stops(0.30) is False             # "below 0.30" stops; 0.30 itself does not
    assert A.rho_stops(0.2999999) is True
    assert A.rho_stops(None) is True


def test_the_protocol_constants():
    assert A.BOOTSTRAP_RESAMPLES == 10_000 and A.CONFIDENCE == 0.95
    assert (A.RHO_LOWER_BOUND_MIN, A.RHO_MIN_SESSIONS) == (0.5, 40)
    assert (A.KAPPA_MIN, A.KAPPA_MIN_STATEMENTS) == (0.6, 150)
    assert (A.INTRA_RATER_KAPPA_MIN, A.STOP_RHO_MIN, A.STOP_EXPECTED_SESSIONS) == (0.7, 0.30, 20)
    assert (A.PLANTED_MISS_BOUND_MAX, A.PLANTED_MIN_PLANTS) == (0.10, 30)
    assert A.NULL_SHARE_MAX == pytest.approx(0.30)
    assert A.CANNOT_JUDGE_SHARE_MAX == pytest.approx(0.15)


# ── the clustered bootstrap ──────────────────────────────────────────────────────────────────────
def _toy_clusters():
    return [[(1.0, 1.0), (2.0, 3.0)], [(3.0, 2.0), (4.0, 4.0)], [(5.0, 3.5)],
            [(6.0, 6.0), (7.0, 5.0)]]


def test_bootstrap_same_seed_identical_other_seed_differs():
    kw = {"resamples": 400, "key": "rho"}
    one = A.clustered_interval(_toy_clusters(), A._rho_stat, seed=1, **kw)
    again = A.clustered_interval(_toy_clusters(), A._rho_stat, seed=1, **kw)
    other = A.clustered_interval(_toy_clusters(), A._rho_stat, seed=2, **kw)
    assert one == again
    assert (one["lower"], one["upper"]) != (other["lower"], other["upper"])
    assert A.clustered_interval(_toy_clusters(), A._rho_stat, seed=1, resamples=400,
                                key="other")["lower"] != one["lower"]      # a stream per statistic


def test_bootstrap_of_identical_clusters_has_no_width():
    clusters = [[(1.0, 1.0), (2.0, 2.0)]] * 5
    interval = A.clustered_interval(clusters, A._rho_stat, resamples=50, seed=3, key="rho")
    assert interval["lower"] == interval["upper"] == 1.0
    assert interval["clusters"] == 5 and interval["fewer_than_10_clusters"] is True


def test_bootstrap_counts_undefined_resamples_and_handles_no_clusters():
    # one defined cluster and one constant one: a resample of only the constant one is undefined
    clusters = [[(1.0, 1.0), (2.0, 2.0)], [(3.0, 5.0)]]
    interval = A.clustered_interval(clusters, A._rho_stat, resamples=200, seed=4, key="rho")
    assert 0 < interval["undefined_resamples"] < 200
    empty = A.clustered_interval([], A._rho_stat, resamples=200, seed=4, key="rho")
    assert empty["lower"] is None and empty["clusters"] == 0 and empty["resamples"] == 0


def test_bootstrap_of_a_mean_matches_the_normal_approximation():
    # 20 clusters 1..20: mean 10.5, population sd 5.766, standard error 1.289, so about 10.5 +- 2.53
    clusters = [float(i) for i in range(1, 21)]
    interval = A.clustered_interval(clusters, lambda chosen: sum(chosen) / len(chosen),
                                    resamples=10_000, seed=3, key="mean")
    assert interval["lower"] == pytest.approx(7.97, abs=0.15)
    assert interval["upper"] == pytest.approx(13.03, abs=0.15)


def test_quantile_is_linear_between_order_statistics():
    assert A._quantile([1, 2, 3, 4], 0.5) == 2.5
    assert A._quantile(list(range(11)), 0.025) == pytest.approx(0.25)    # position 0.025 * 10
    assert A._quantile([5.0], 0.975) == 5.0


def test_sessions_of_one_repository_are_resampled_together(monkeypatch):
    sessions = {}
    for r in range(8):                       # eight repositories, two sessions each
        for k in range(2):
            n = 2 * r + k
            sessions[f"S{n:02d}"] = (0.1 * (n + 1), f"repo{r}", float((n * 7) % 5 + k) / 2)
    graded, scores = objects(sessions)
    seen = []
    real = A.spearman

    def spy(x, y):
        seen.append(list(x))
        return real(x, y)

    monkeypatch.setattr(A, "spearman", spy)
    figure = A.session_figure(graded, scores, seed=5, resamples=60)
    assert figure["interval"]["clusters"] == 8
    resamples = seen[1:]                     # the first call is the point estimate
    assert len(resamples) == 60
    for xs in resamples:
        for r in range(8):
            first, second = 0.1 * (2 * r + 1), 0.1 * (2 * r + 2)
            assert sum(abs(x - first) < 1e-9 for x in xs) == sum(abs(x - second) < 1e-9 for x in xs)


def test_clustering_widens_the_interval_when_sessions_of_a_repository_agree():
    points = [(1.0, 1.0), (2.0, 3.0), (3.0, 2.0), (4.0, 4.0), (5.0, 3.5), (6.0, 6.0)]
    together, apart = {}, {}
    for i, (score, grade) in enumerate(points):
        for k in range(2):                   # two sessions with the very same pair
            together[f"S{i}{k}"] = (score, f"repo{i}", grade)
            apart[f"S{i}{k}"] = (score, f"repo{i}-{k}", grade)
    a = A.session_figure(*objects(together), seed=9, resamples=2000)["interval"]
    b = A.session_figure(*objects(apart), seed=9, resamples=2000)["interval"]
    assert (a["clusters"], b["clusters"]) == (6, 12)
    assert a["lower"] < b["lower"]           # one unit per repository: less certain


# ── reading the inputs: refusals with fixed words, never an echo ────────────────────────────────
GOOD_STMT = stmt_row("s1:0", "SUPPORTED")


def _bad(**cells):
    row = list(GOOD_STMT)
    for name, value in cells.items():
        row[A.COLUMNS.index(name)] = value
    return row


def _session_labelled(label, note="n"):
    row = sess_row("s1", (1, 1, 1, 1), note=note)
    row[A.COLUMNS.index("label")] = label
    return row


BAD_ROWS = [
    ("kind", _bad(kind=SECRET)),
    ("item_id", _bad(item_id=SECRET)),                           # no ":<n>"
    ("item_id", _bad(item_id=f"{SECRET}:x")),                    # n is not digits
    ("item_id", _bad(item_id=f":{3}")),                          # no session
    ("item_id", sess_row("a:b", (1, 1, 1, 1), note=SECRET)),     # a session id never has a colon
    ("batch", _bad(batch="  ", note=SECRET)),
    ("rated_on", _bad(rated_on=SECRET)),
    ("rated_on", _bad(rated_on="2026-13-40", note=SECRET)),
    ("label", _bad(label=SECRET)),
    ("rating", _bad(rating="1")),                                # SUPPORTED is 2
    ("rating", _bad(label="CANNOT JUDGE", rating="2", note=SECRET)),
    ("rating", _bad(label="PARTLY", rating="")),
    ("label", _session_labelled(f"coverage={SECRET}", note=SECRET)),
    ("label", _session_labelled("coverage=1;diagrams=1;sources=1", note=SECRET)),
    ("label", _session_labelled("coverage=1;coverage=1;sources=1;inventions=1")),
    ("label", _session_labelled("coverage=1;diagrams=1;sources=1;inventions=5")),
    ("rating", sess_row("s1", (1, 1, 1, 1), rating=SECRET)),
    ("rating", sess_row("s1", (4, 4, 4, 4), rating="4.5")),
    ("mean", sess_row("s1", (2, 2, 2, 2), rating="2.02", note=SECRET)),
    ("mean", sess_row("s1", (4, 4, 4, 4), rating="3")),
    ("cells", GOOD_STMT[:6]),
    ("cells", [*GOOD_STMT, SECRET]),
]


@pytest.mark.parametrize("code, row", BAD_ROWS)
def test_a_malformed_row_is_refused_with_a_fixed_message(tmp_path, code, row):
    path = write_csv(tmp_path / "r.csv", [stmt_row("ok:1", "PARTLY"), row])
    with pytest.raises(A.InputError) as caught:
        A.load_ratings([path])
    assert str(caught.value) == f"ratings line 3: {A._REASONS[code]}"
    assert SECRET not in str(caught.value)


def test_the_cli_refuses_with_status_two_and_does_not_echo(tmp_path, capsys):
    world = held_world()
    code, out, err = run(tmp_path, capsys, world, ratings_rows=[_bad(item_id=SECRET, note=SECRET)])
    assert (code, out) == (2, "")
    assert err == f"error: ratings line 2: {A._REASONS['item_id']}\n"


def test_header_encoding_and_path_problems_are_fixed_words(tmp_path):
    bad_header = write_csv(tmp_path / "h.csv", [GOOD_STMT],
                           header=["item_id", "kind", "batch", SECRET])
    with pytest.raises(A.InputError, match="header") as caught:
        A.load_ratings([bad_header])
    assert SECRET not in str(caught.value)
    extra_scorer_column = write_csv(tmp_path / "x.csv", [[*GOOD_STMT, "0.9"]],
                                    header=[*A.COLUMNS, "scorer_score"])
    with pytest.raises(A.InputError, match="header"):
        A.load_ratings([extra_scorer_column])        # a ratings file never carries a scorer field
    binary = tmp_path / "b.csv"
    binary.write_bytes(b"item_id,kind\n\xff\xfe" + SECRET.encode())
    with pytest.raises(A.InputError, match="UTF-8 CSV") as caught:
        A.load_ratings([str(binary)])
    assert SECRET not in str(caught.value)
    with pytest.raises(A.InputError) as caught:
        A.load_ratings([str(tmp_path / SECRET / "missing.csv")])
    assert str(caught.value) == "ratings: the file cannot be read"


def test_blank_lines_and_a_byte_order_mark_are_tolerated(tmp_path):
    path = tmp_path / "r.csv"
    text = ",".join(A.COLUMNS) + "\n\ns1:0,statement,b1,2026-12-10,2,SUPPORTED,\n\n"
    path.write_bytes(b"\xef\xbb\xbf" + text.encode())
    rows = A.load_ratings([str(path)])
    assert [(r.item_id, r.rating) for r in rows] == [("s1:0", 2)]


def test_a_session_mean_may_differ_by_exactly_one_hundredth_and_no_more(tmp_path):
    ok = [sess_row("s1", (2, 2, 2, 3), rating="2.26"), sess_row("s2", (2, 2, 2, 3), rating="2.24")]
    rows = A.load_ratings([write_csv(tmp_path / "ok.csv", ok)])
    assert [r.rating for r in rows] == [2.25, 2.25]               # the recomputed mean is the grade
    for shown in ("2.27", "2.23"):
        path = write_csv(tmp_path / "bad.csv", [sess_row("s1", (2, 2, 2, 3), rating=shown)])
        with pytest.raises(A.InputError, match="mean"):
            A.load_ratings([path])


def test_the_same_item_twice_is_refused_also_across_files(tmp_path):
    one = write_csv(tmp_path / "1.csv", [stmt_row("s1:0", "PARTLY")])
    two = write_csv(tmp_path / "2.csv", [stmt_row("s1:0", "SUPPORTED", batch="b2")])
    with pytest.raises(A.InputError, match="appears twice"):
        A.build_ratings(A.load_ratings([one, two]))


def test_addenda_need_a_note_an_original_and_one_row_per_item(tmp_path):
    def addenda(name, rows, **kw):
        path = write_csv(tmp_path / name, rows)
        return A.load_ratings([path], "addenda", kinds=A.ORIGINAL_KINDS, **kw)

    original = write_csv(tmp_path / "r.csv", [stmt_row("s1:0", "PARTLY")])
    base = A.build_ratings(A.load_ratings([original]))
    blank = [stmt_row("s1:0", "SUPPORTED", note=" ")]
    assert addenda("a.csv", blank)[0].rating == 2          # without the rule it would load
    with pytest.raises(A.InputError, match="needs a note"):
        addenda("a.csv", blank, need_note=True)
    orphan = addenda("o.csv", [stmt_row("s9:0", "SUPPORTED", note="why")], need_note=True)
    with pytest.raises(A.InputError, match="no original rating"):
        A.apply_addenda(base, orphan)
    twice = addenda("t.csv", [stmt_row("s1:0", "SUPPORTED", note="a"),
                              stmt_row("s1:0", "NOT SUPPORTED", note="b")], need_note=True)
    with pytest.raises(A.InputError, match="appears twice"):
        A.apply_addenda(base, twice)
    with pytest.raises(A.InputError, match="kind is not allowed"):
        addenda("k.csv", [stmt_row("s1:0", "PARTLY", kind="statement_rerate")], need_note=True)


def test_a_rerate_file_takes_only_rerate_kinds(tmp_path):
    path = write_csv(tmp_path / "rr.csv", [stmt_row("s1:0", "PARTLY")])
    with pytest.raises(A.InputError, match="kind is not allowed"):
        A.load_ratings([path], "rerate", kinds=A.RERATE_KINDS)


def _scores_with(**changes):
    base = {"scorer_version": "DQ-0.3.0",
            "sessions": {"s1": {"score": 0.5, "repo": "r", "side": "held_out"}},
            "statements": {"s1:0": {"class": "PARTLY"}}}
    base.update(changes)
    return base


@pytest.mark.parametrize("data", [
    _scores_with(scorer_version=f"has space {SECRET}"),
    _scores_with(scorer_version=7),
    _scores_with(sessions=[SECRET]),
    _scores_with(sessions={"s1": {"score": SECRET, "repo": "r", "side": "held_out"}}),
    _scores_with(sessions={"s1": {"score": True, "repo": "r", "side": "held_out"}}),
    _scores_with(sessions={"s1": {"score": 0.5, "repo": "", "side": "held_out"}}),
    _scores_with(sessions={"s1": {"score": 0.5, "repo": "r", "side": SECRET}}),
    _scores_with(sessions={"s:1": {"score": 0.5, "repo": "r", "side": "held_out"}}),
    _scores_with(sessions={"s1": {"score": 0.5, "repo": "r", "side": "held_out",
                                  "components": [1]}}),
    _scores_with(sessions={"s1": {"score": 0.5, "repo": "r", "side": "held_out",
                                  "components": {"A 1": 0.5}}}),
    _scores_with(sessions={"s1": {"score": 0.5, "repo": "r", "side": "held_out",
                                  "components": {"A1": SECRET}}}),
    _scores_with(statements={"s1:0": {"class": SECRET}}),
    _scores_with(statements={SECRET: {"class": "PARTLY"}}),
    _scores_with(statements=None),
    [1, 2],
])
def test_a_malformed_scores_file_is_refused_with_a_fixed_message(tmp_path, data):
    with pytest.raises(A.InputError) as caught:
        A.load_scores(write_json(tmp_path / "s.json", data))
    assert caught.value.args[0].startswith("scores")
    assert SECRET not in str(caught.value)


def test_scores_that_are_not_json_or_hold_nan_are_refused(tmp_path):
    nan = '{"scorer_version": "x", "sessions": {"a": {"score": NaN}}}'
    for text in ("{not json " + SECRET, nan):
        path = tmp_path / "s.json"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(A.InputError, match="not valid JSON") as caught:
            A.load_scores(str(path))
        assert SECRET not in str(caught.value)
    with pytest.raises(A.InputError, match="cannot be read"):
        A.load_scores(str(tmp_path / "nope.json"))


# ── analyse, end to end ──────────────────────────────────────────────────────────────────────────
def test_analyse_meets_the_thresholds_on_a_clean_design(tmp_path, capsys):
    result = run_json(tmp_path, capsys, held_world())
    original = result["original"]
    session, statement = original["session_test"], original["statement_test"]
    assert (session["n_sessions"], session["n"], session["excluded"]["null_score"]) == (40, 40, 0)
    assert session["interval"]["clusters"] == 20 and session["interval"]["lower"] >= 0.5
    assert session["gate"]["met"] is True
    assert (statement["n"], statement["n_rated_held_out"]) == (150, 160)
    assert statement["excluded"]["cannot_judge"] == 10
    assert statement["gate"] == {"enough_statements": True, "cannot_judge_share_ok": True,
                                 "kappa_ok": True, "met": True}
    assert original["claimed"] == {"kappa": True, "rho": True}
    assert result["threshold_disagreements"] == []
    assert result["with_addenda"] == original and result["inputs"]["addenda_rows"] == 0
    assert result["resamples"] == 200 and result["resamples_is_protocol_value"] is False
    assert result["scorer_version"] == "DQ-0.3.0" and result["read_on"] == "original"


def test_the_secondary_results_sit_beside_kappa(tmp_path, capsys):
    statement = run_json(tmp_path, capsys, held_world())["original"]["statement_test"]
    matrix = statement["confusion"]["counts"]
    assert statement["confusion"]["rows"] == "rater" and statement["confusion"]["order"] == [
        "NOT_SUPPORTED", "PARTLY", "SUPPORTED"]
    assert sum(map(sum, matrix)) == 150 and all(len(row) == 3 for row in matrix)
    for i, name in enumerate(A.CLASS_NAMES):
        entry = statement["per_class_agreement"][name]
        assert entry["rater_n"] == sum(matrix[i]) and entry["agree"] == matrix[i][i]
        assert entry["share"] == pytest.approx(matrix[i][i] / sum(matrix[i]), abs=1e-6)
    for who in ("rater", "scorer"):
        assert sum(statement["class_shares"][who].values()) == pytest.approx(1.0, abs=1e-5)
    assert statement["raw_agreement"] == pytest.approx(
        sum(matrix[i][i] for i in range(3)) / 150, abs=1e-6)
    assert statement["kappa"] == pytest.approx(A.weighted_kappa(matrix), abs=1e-6)


def test_the_output_is_one_sorted_object_without_notes_ids_or_repositories(tmp_path, capsys):
    world = held_world(id_prefix="SID-MARK-")
    for entry in world["scores"]["sessions"].values():
        entry["repo"] = "REPO-MARK/" + entry["repo"]
    notes = [r[:6] + ["NOTE-MARK"] for r in world["rows"]]
    code, out, err = run(tmp_path, capsys, world, ratings_rows=notes)
    assert code == 0 and err == ""
    for mark in ("NOTE-MARK", "SID-MARK", "REPO-MARK"):
        assert mark not in out
    parsed = json.loads(out)
    assert out == json.dumps(parsed, sort_keys=True, indent=2) + "\n"


def test_the_order_of_rows_changes_nothing(tmp_path, capsys):
    world = held_world()
    forward = run(tmp_path, capsys, world)[1]
    backward = run(tmp_path, capsys, world, ratings_rows=list(reversed(world["rows"])))[1]
    assert forward == backward


def test_the_default_number_of_resamples_is_the_protocols(tmp_path, capsys):
    world = {"rows": [sess_row("s1", (4, 4, 4, 4))], "scores": _scores_with(
        sessions={"s1": {"score": 0.9, "repo": "r", "side": "held_out"}}, statements={})}
    result = run_json(tmp_path, capsys, world, resamples=None)
    assert result["resamples"] == 10_000 and result["resamples_is_protocol_value"] is True
    assert result["original"]["session_test"]["interval"]["resamples"] == 10_000


def test_the_same_seed_gives_the_same_report_and_another_seed_another_interval(tmp_path, capsys):
    world = held_world()
    a = run_json(tmp_path, capsys, world, seed=11)
    b = run_json(tmp_path, capsys, world, seed=11)
    c = run_json(tmp_path, capsys, world, seed=12)
    assert a == b
    ia, ic = a["original"]["session_test"]["interval"], c["original"]["session_test"]["interval"]
    assert (ia["lower"], ia["upper"]) != (ic["lower"], ic["upper"])
    assert a["original"]["session_test"]["rho"] == c["original"]["session_test"]["rho"]


# ── exclusions are counted ───────────────────────────────────────────────────────────────────────
def test_null_scores_are_excluded_and_a_null_share_over_30_percent_fails(tmp_path, capsys):
    ok = run_json(tmp_path, capsys, held_world(null=range(12)))["original"]["session_test"]
    assert (ok["n_sessions"], ok["n"], ok["excluded"]["null_score"]) == (40, 28, 12)
    assert ok["null_share"] == 0.3 and ok["gate"]["null_share_ok"] is True
    assert ok["gate"]["met"] is True               # 12 of 40 is the limit, not over it
    bad = run_json(tmp_path, capsys, held_world(null=range(13)))["original"]
    assert bad["session_test"]["excluded"]["null_score"] == 13 and bad["session_test"]["n"] == 27
    assert bad["session_test"]["gate"]["null_share_ok"] is False
    assert bad["session_test"]["gate"]["lower_bound_ok"] is True      # the bound alone would pass
    assert bad["session_test"]["gate"]["met"] is False and bad["claimed"]["rho"] is False


def test_the_forty_session_minimum_counts_held_out_sessions_not_only_scored_ones(tmp_path, capsys):
    one_short = run_json(tmp_path, capsys, held_world(n=39))["original"]["session_test"]
    assert one_short["n_sessions"] == 39 and one_short["gate"]["enough_sessions"] is False


def test_items_the_scorer_file_cannot_place_are_excluded_under_their_own_word(tmp_path, capsys):
    world = held_world(n=8)
    sessions = world["scores"]["sessions"]
    sessions["S006"]["side"] = "calibration"                       # graded, on the other side
    del sessions["S007"]                                                # graded, no scorer row
    del world["scores"]["statements"]["S000:1"]                         # a verdict, no scorer class
    sessions["X000"] = {"score": 0.1, "repo": "rx", "side": "held_out"}   # never graded
    result = run_json(tmp_path, capsys, world)["original"]
    sess, stmt = result["session_test"], result["statement_test"]
    assert sess["excluded"] == {"null_score": 0, "no_scorer_row": 1, "other_side": 1}
    assert (sess["n_sessions"], sess["n"], sess["unrated_in_scorer"]) == (6, 6, 1)
    assert stmt["excluded"]["other_side"] == 4 and stmt["excluded"]["session_unknown"] == 4
    assert stmt["excluded"]["no_scorer_class"] == 1
    # 6 held-out sessions x 4 = 24 rated; the CANNOT JUDGE of those (idx 7, 23) counted apart
    assert stmt["n_rated_held_out"] == 24 and stmt["excluded"]["cannot_judge"] == 2
    assert stmt["n"] == 24 - 2 - 1


def test_calibration_statements_never_enter_kappa(tmp_path, capsys):
    world = held_world(n=4)
    for sid in ("S002", "S003"):
        world["scores"]["sessions"][sid]["side"] = "calibration"
    stmt = run_json(tmp_path, capsys, world)["original"]["statement_test"]
    assert stmt["excluded"]["other_side"] == 8 and stmt["n_rated_held_out"] == 8


# ── the addendum run ─────────────────────────────────────────────────────────────────────────────
def test_the_addendum_run_is_reported_beside_the_original_and_flags_a_disagreement(
        tmp_path, capsys):
    world = held_world()
    addendum = [stmt_row("S000:0", "CANNOT JUDGE", note="the cited file was a symlink", batch="b2")]
    result = run_json(tmp_path, capsys, world, addenda=addendum)
    original, amended = result["original"], result["with_addenda"]
    assert result["inputs"]["addenda_rows"] == 1
    assert original["statement_test"]["n"] == 150
    assert original["statement_test"]["gate"]["met"] is True
    assert amended["statement_test"]["n"] == 149                      # one verdict fewer: under 150
    assert amended["statement_test"]["gate"]["enough_statements"] is False
    assert amended["statement_test"]["excluded"]["cannot_judge"] == 11
    assert result["threshold_disagreements"] == ["kappa"]
    assert result["original"]["claimed"]["kappa"] is True      # the threshold is read on this one


def test_an_addendum_to_a_session_grade_moves_rho_only_in_the_second_run(tmp_path, capsys):
    world = held_world()
    addendum = [sess_row("S039", (0, 0, 0, 0), note="the sources were not real", batch="b2")]
    result = run_json(tmp_path, capsys, world, addenda=addendum)
    one, two = (result[k]["session_test"]["rho"] for k in ("original", "with_addenda"))
    assert one != two and result["threshold_disagreements"] == []


def test_a_bad_addendum_is_refused_before_anything_is_reported(tmp_path, capsys):
    code, out, err = run(tmp_path, capsys, held_world(),
                         addenda=[stmt_row("S000:9", "PARTLY", note="why")])
    assert (code, out) == (2, "")
    assert err == f"error: addenda: {A._REASONS['no_original']}\n"


# ── the intra-rater check ────────────────────────────────────────────────────────────────────────
def _intra_inputs(first, second):
    """Statements in two sessions of one repository, rated and re-rated (2, 1, 0 or None)."""
    sessions = {f"s{n}": A.ScorerSession(0.5, "r", "held_out") for n in range(2)}
    scores = A.Scores("T-1", sessions, {})
    rows = [A.Row(f"s{i % 2}:{i}", "statement", v) for i, v in enumerate(first)]
    again = [A.Row(f"s{i % 2}:{i}", "statement_rerate", v) for i, v in enumerate(second)]
    return A.build_ratings([*rows, *again]), scores


def test_the_intra_rater_kappa_of_the_hand_example_is_not_below_threshold():
    ratings, scores = _intra_inputs([2, 2, 1, 0, 2, 1], [2, 1, 1, 0, 2, 2])
    fig = A.intra_rater_figure(ratings, scores, seed=1, resamples=100)
    assert fig["statements"]["kappa"] == 0.7 and fig["statements"]["n"] == 6
    assert fig["statements"]["below_threshold"] is False and fig["reliable"] is True


def test_a_lower_intra_rater_kappa_is_unreliable_and_cannot_judge_is_excluded_and_counted():
    # one more disagreement than the hand example (a SUPPORTED re-rated as NOT SUPPORTED) and two
    # items the rater could not judge the second time or the first
    first, second = [2, 2, 1, 0, 2, 1, 2, None, 1], [2, 1, 1, 0, 0, 2, None, 1, 1]
    ratings, scores = _intra_inputs(first, second)
    fig = A.intra_rater_figure(ratings, scores, seed=1, resamples=100)
    stmt = fig["statements"]
    assert stmt["n"] == 7 and stmt["excluded"] == {"cannot_judge": 2, "no_original": 0}
    assert stmt["kappa"] < 0.7 and stmt["below_threshold"] is True and fig["reliable"] is False


def test_a_rerating_with_no_original_is_counted_and_nothing_re_rated_is_unknown():
    scores = A.Scores("T-1", {}, {})
    ratings = A.build_ratings([A.Row("s0:1", "statement_rerate", 2)])
    fig = A.intra_rater_figure(ratings, scores, seed=1, resamples=50)
    assert fig["statements"]["excluded"]["no_original"] == 1 and fig["reliable"] is None
    empty = A.intra_rater_figure(A.build_ratings([]), scores, seed=1, resamples=50)
    assert empty["reliable"] is None and empty["statements"]["n"] == 0


def test_session_rerating_pools_the_four_items_on_a_five_point_scale():
    # first (4,3,2,1) -> (4,3,2,2) and (0,1,2,3) -> (0,1,3,3): 8 pairs, 6 on the diagonal, the
    # others    # (1,2) and (2,3). Row sums (1,2,2,2,1), column sums (1,1,2,3,1): sum w O = 2,
    # sum w r c = 52 + 48 + 24 + 32 + 36 = 192, kappa = 1 - 8 * 2 / 192 = 11/12
    scores = A.Scores("T-1", {"a": A.ScorerSession(0.5, "r", "held_out"),
                              "b": A.ScorerSession(0.5, "r", "held_out")}, {})
    ratings = A.build_ratings([
        A.Row("a", "session", 2.5, (4, 3, 2, 1)), A.Row("b", "session", 1.5, (0, 1, 2, 3)),
        A.Row("a", "session_rerate", 2.75, (4, 3, 2, 2)),
        A.Row("b", "session_rerate", 1.75, (0, 1, 3, 3))])
    fig = A.intra_rater_figure(ratings, scores, seed=1, resamples=50)["sessions"]
    assert (fig["n"], fig["n_item_pairs"]) == (2, 8)
    assert fig["kappa"] == pytest.approx(11 / 12, abs=1e-15) and fig["below_threshold"] is False


def test_unreliable_ratings_block_the_claim_but_not_the_gate(tmp_path, capsys):
    world = held_world()
    # re-rate six statements so that they disagree with the first rating a lot (kappa < 0.7)
    flips = {"SUPPORTED": "NOT SUPPORTED", "PARTLY": "SUPPORTED", "NOT SUPPORTED": "SUPPORTED"}
    first = [r for r in world["rows"] if r[1] == "statement" and r[5] in flips][:6]
    rerate = [stmt_row(r[0], flips[r[5]], kind="statement_rerate", batch="b3") for r in first]
    result = run_json(tmp_path, capsys, world, rerate=rerate)["original"]
    assert result["intra_rater"]["reliable"] is False
    assert result["statement_test"]["gate"]["met"] is True and result["claimed"]["kappa"] is False
    assert result["session_test"]["gate"]["met"] is True and result["claimed"]["rho"] is False


def test_a_consistent_rerating_leaves_the_claim_standing(tmp_path, capsys):
    world = held_world()
    first = [r for r in world["rows"] if r[1] == "statement" and r[5] != "CANNOT JUDGE"][:12]
    rerate = [stmt_row(r[0], r[5], kind="statement_rerate", batch="b3") for r in first]
    result = run_json(tmp_path, capsys, world, rerate=rerate)["original"]
    assert result["intra_rater"]["statements"]["n"] == 12
    assert result["intra_rater"]["statements"]["kappa"] == 1.0
    assert result["intra_rater"]["reliable"] is True
    assert result["claimed"] == {"kappa": True, "rho": True}


# ── the stop check ───────────────────────────────────────────────────────────────────────────────
def test_stop_check_continues_when_rho_is_high_and_the_expected_component_leads(
        tmp_path, capsys):
    result = run_json(tmp_path, capsys, calib_world(), cmd="stop-check",
                      extra=["--expected-component", "A1"])
    assert result["stop"] is False and result["stop_reasons"] == []
    assert result["rho"]["value"] > 0.9 and result["rho"]["stops"] is False
    comps = result["components"]
    assert comps["evaluated"] is True and comps["top"] == ["A1"] and comps["triggered"] is False
    assert comps["slopes"]["A1"]["slope"] == pytest.approx(0.25)       # value = grade / 4
    assert comps["slopes"]["A2"]["slope"] == pytest.approx(0.025)
    assert comps["slopes"]["B1"]["slope"] == pytest.approx(0.0, abs=1e-9)
    assert result["sessions"]["n_sessions"] == 20 and result["sessions"]["expected_n"] == 20
    assert result["second_condition_evaluated"] is True
    assert "cannot show a good one" in result["reading"]


def test_stop_check_stops_when_another_component_falls_most(tmp_path, capsys):
    result = run_json(tmp_path, capsys, calib_world(), cmd="stop-check",
                      extra=["--expected-component", "A2"])
    assert result["stop"] is True and result["stop_reasons"] == ["other_component_falls_most"]
    assert result["components"]["top"] == ["A1"]


def test_stop_check_stops_on_a_low_rho_whatever_the_components_say(tmp_path, capsys):
    result = run_json(tmp_path, capsys, calib_world(reverse=True), cmd="stop-check",
                      extra=["--expected-component", "A1"])
    assert result["rho"]["value"] < 0 and result["stop"] is True
    assert result["stop_reasons"] == ["rho_below_0.30"]


def test_stop_check_without_components_says_the_second_condition_could_not_be_evaluated(
        tmp_path, capsys):
    result = run_json(tmp_path, capsys, calib_world(components=False), cmd="stop-check")
    assert result["second_condition_evaluated"] is False
    assert result["components"]["reason"] == "no_components_given" and result["stop"] is False
    with_name = run_json(tmp_path, capsys, calib_world(components=False), cmd="stop-check",
                         extra=["--expected-component", "A1"])
    assert with_name["second_condition_evaluated"] is False


def test_stop_check_stops_when_no_component_falls_or_the_score_is_constant(tmp_path, capsys):
    world = calib_world()
    for entry in world["scores"]["sessions"].values():
        entry["components"] = {"A1": 0.5, "A2": 0.4}                  # nothing moves with the grade
    flat = run_json(tmp_path, capsys, world, cmd="stop-check", extra=["--expected-component", "A1"])
    assert flat["stop_reasons"] == ["no_component_falls"]
    assert flat["components"]["evaluated"] is True
    const = run_json(tmp_path, capsys, calib_world(constant_score=True), cmd="stop-check",
                     extra=["--expected-component", "A1"])
    assert const["rho"]["value"] is None and const["stop_reasons"] == ["rho_undefined"]


def test_stop_check_uses_the_calibration_sessions_only(tmp_path, capsys):
    plain = run_json(tmp_path, capsys, calib_world(), cmd="stop-check",
                     extra=["--expected-component", "A1"])
    world = calib_world()
    held = held_world(n=6)
    for entry in held["scores"]["sessions"].values():
        entry["score"] = 1 - entry["score"]                    # anti-correlated held-out scores
    world["rows"] += held["rows"]
    world["scores"]["sessions"].update(held["scores"]["sessions"])
    mixed = run_json(tmp_path, capsys, world, cmd="stop-check",
                     extra=["--expected-component", "A1"])
    assert mixed["sessions"]["n"] == 20 and mixed["sessions"]["excluded"]["other_side"] == 6
    assert mixed["rho"]["value"] == plain["rho"]["value"] and mixed["stop"] is False


def test_stop_check_counts_null_scores_and_refuses_unknown_components(tmp_path, capsys):
    world = calib_world()
    for sid in ("C00", "C01", "C02"):
        world["scores"]["sessions"][sid]["score"] = None
    result = run_json(tmp_path, capsys, world, cmd="stop-check",
                      extra=["--expected-component", "A1"])
    assert result["sessions"]["excluded"]["null_score"] == 3 and result["sessions"]["n"] == 17
    code, out, err = run(tmp_path, capsys, calib_world(), cmd="stop-check",
                         extra=["--expected-component", "ZZ"])
    assert (code, out) == (2, "")
    assert err == f"error: stop-check: {A._REASONS['expected_unknown']}\n"
    code, out, err = run(tmp_path, capsys, calib_world(), cmd="stop-check")
    assert code == 2 and err == f"error: stop-check: {A._REASONS['expected_missing']}\n"
    code, _, err = run(tmp_path, capsys, calib_world(), cmd="stop-check",
                       extra=["--expected-component", SECRET + " x"])
    assert code == 2 and SECRET not in err


def test_stop_check_prints_no_ids_notes_or_repositories(tmp_path, capsys):
    world = calib_world()
    for sid, entry in list(world["scores"]["sessions"].items()):
        entry["repo"] = "REPO-MARK-" + entry["repo"]
    notes = [r[:6] + ["NOTE-MARK"] for r in world["rows"]]
    code, out, _ = run(tmp_path, capsys, world, cmd="stop-check", ratings_rows=notes,
                       extra=["--expected-component", "A1"])
    assert code == 0
    for mark in ("NOTE-MARK", "REPO-MARK", "C00", "crepo"):
        assert mark not in out

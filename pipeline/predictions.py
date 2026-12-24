"""모델 예측을 만들어 저장하고 채점한다.

1. 경기 전 예측 (Elo): 팀 전력 점수를 경기 결과로 갱신하며 날짜순으로 예측한다. 그 날짜 이전 결과만 쓴다.
   하이퍼파라미터는 2024~2025 예측 성적으로 고르고(2023은 점수가 자리 잡는 기간), 2026으로 평가한다.
   비교 기준으로 남겨 두고, 화면은 아래 1-2를 쓴다.
1-2. 경기 전 예측 (Elo + 선발, elo_sp): Elo에 양 팀 선발 투수의 이전 기록 차이를 더한 로지스틱 회귀.
   2023~2025로 학습해 2026으로 평가한다. 저장하는 예측은 이 학습 결과로 전 경기에 계산한 값이다
   (계수 4개라 학습 시즌 값이 부풀려질 여지는 작지만, 평가 지표는 2026만 쓴다).
2. 경기 중 예측: train_win_prob.py가 저장한 모델로 모든 타석의 홈팀 승리 확률을 계산해 저장한다.

    python predictions.py     # 둘 다 (train_win_prob.py를 먼저 실행해 둘 것)

무승부 경기는 승패가 없어 채점에서 뺀다 (Elo 갱신에는 0.5로 반영).
"""
import hashlib
import itertools
import json
import sys
from datetime import datetime

import joblib
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import pregame_features as pf

from db import HERE, connect, require_tables

TUNE_SEASONS, TEST_SEASON = (2024, 2025), 2026
GRID = dict(k=[1, 2, 3, 4, 6, 8, 12], home_adv=[0, 10, 20, 30, 40], carry=[0.5, 0.67, 0.8, 1.0])
BATCH = 5000


# ---------- 경기 전 예측 ----------

def elo(games, k, home_adv, carry, base=1500.0):
    """날짜순 경기(season, game_date, home_team_id, away_team_id, home_score, away_score)에 예측을 붙인다.

    같은 날 경기는 모두 그날 이전 점수로 예측한 뒤 결과를 반영한다 (더블헤더 1차전 결과가 2차전 예측에 새지 않게).
    시즌이 바뀌면 점수를 평균 쪽으로 당긴다: 새 점수 = base + carry * (이전 점수 - base).
    """
    g = games.sort_values(["game_date", "id"]).reset_index(drop=True)
    teams = {t: i for i, t in enumerate(pd.unique(g[["home_team_id", "away_team_id"]].to_numpy().ravel()))}
    home = g.home_team_id.map(teams).to_numpy()
    away = g.away_team_id.map(teams).to_numpy()
    result = np.sign(g.home_score.to_numpy() - g.away_score.to_numpy()) * 0.5 + 0.5  # 승 1, 무 0.5, 패 0
    seasons, dates = g.season.to_numpy(), g.game_date.to_numpy()
    rating = np.full(len(teams), base)
    out = np.zeros((len(g), 3))
    starts = np.flatnonzero(np.r_[True, dates[1:] != dates[:-1]])
    for lo, hi in zip(starts, np.r_[starts[1:], len(g)]):
        if lo > 0 and seasons[lo] != seasons[lo - 1]:
            rating = base + carry * (rating - base)
        rh, ra = rating[home[lo:hi]], rating[away[lo:hi]]
        p = 1 / (1 + 10 ** (-(rh + home_adv - ra) / 400))
        out[lo:hi] = np.column_stack([p, rh, ra])
        delta = k * (result[lo:hi] - p)  # 그날 경기를 모두 예측한 뒤에 한꺼번에 반영
        np.add.at(rating, home[lo:hi], delta)
        np.add.at(rating, away[lo:hi], -delta)
    return g.assign(home_win_prob=out[:, 0], home_rating=out[:, 1], away_rating=out[:, 2])


def season_record_baseline(games, home_rate, prior=10):
    """비교 기준: 그 시즌 그날 이전 승률(앞에 5승 5패를 더해 초반 흔들림을 줄임)을 log5로 합친 확률."""
    g = games.sort_values(["game_date", "id"]).reset_index(drop=True)
    home_rate = min(max(home_rate, 0.01), 0.99)
    wins, played, season = {}, {}, None
    p = np.zeros(len(g))
    for date, day in g.groupby("game_date", sort=True):
        if day.season.iloc[0] != season:
            season, wins, played = day.season.iloc[0], {}, {}
        pct = lambda t: (wins.get(t, 0) + prior / 2) / (played.get(t, 0) + prior)
        for i, row in day.iterrows():
            a, b = pct(row.home_team_id), pct(row.away_team_id)
            odds = (a / (1 - a)) / (b / (1 - b)) * (home_rate / (1 - home_rate))
            p[i] = odds / (1 + odds)
        for _, row in day.iterrows():
            if row.home_score != row.away_score:
                winner = row.home_team_id if row.home_score > row.away_score else row.away_team_id
                wins[winner] = wins.get(winner, 0) + 1
            for t in (row.home_team_id, row.away_team_id):
                played[t] = played.get(t, 0) + 1
    return p


def scores(y, p):
    out = {"games": int(len(y)), "log_loss": log_loss(y, p, labels=[0, 1]), "brier": brier_score_loss(y, p),
           "accuracy": float(((p >= 0.5) == y).mean())}
    if len(set(y)) == 2:
        out["auc"] = roc_auc_score(y, p)
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in out.items()}


def decided(df):
    return df[df.home_score != df.away_score]


def tune(games, seasons=TUNE_SEASONS):
    """seasons 예측의 log loss가 가장 작은 설정. 2023은 점수가 자리 잡는 기간이라 넣지 않는다."""
    best = None
    for k, h, c in itertools.product(*GRID.values()):
        d = decided(elo(games, k, h, c))
        d = d[d.season.isin(seasons)]
        loss = log_loss(d.home_score > d.away_score, d.home_win_prob)
        if best is None or loss < best[0]:
            best = (loss, dict(k=k, home_adv=h, carry=c))
    return best[1], best[0]


def bootstrap_gain(y, p, p_ref, n=2000):
    """기준 대비 log loss 개선폭의 95% 구간 (경기 단위 재표집)."""
    loss = lambda q: -(y * np.log(q) + (1 - y) * np.log(1 - q))
    d = loss(p_ref) - loss(p)
    idx = np.random.default_rng(0).integers(0, len(d), (n, len(d)))
    return [round(float(v), 4) for v in np.percentile(d[idx].mean(1), [2.5, 97.5])]


def calibration(y, p, edges=(0, .4, .45, .5, .55, .6, 1)):
    bins = pd.cut(p, edges, include_lowest=True)
    t = pd.DataFrame({"pred": p, "actual": y}).groupby(bins, observed=True).agg(
        pred=("pred", "mean"), actual=("actual", "mean"), n=("pred", "size"))
    return [{"bin": str(b), "pred": round(float(r.pred), 3), "actual": round(float(r.actual), 3), "n": int(r.n)}
            for b, r in t.iterrows()]


def evaluate_pregame(games, params, test_season=TEST_SEASON):
    pred = elo(games, **params)
    train = decided(pred[pred.season < test_season])
    home_rate = float((train.home_score > train.away_score).mean())
    pred["record_prob"] = season_record_baseline(pred, home_rate)
    test = decided(pred[pred.season == test_season])
    if test.empty:  # 평가 시즌 경기가 없으면(테스트용 일부 데이터) 저장만 한다
        return pred, {"test_season": test_season, "games": 0}
    y = (test.home_score > test.away_score).to_numpy(int)
    p = test.home_win_prob.to_numpy()
    by_season = {}
    for s, d in decided(pred).groupby("season"):
        by_season[int(s)] = scores((d.home_score > d.away_score).to_numpy(int), d.home_win_prob.to_numpy())
    return pred, {
        "test_season": test_season,
        "elo": scores(y, p),
        "home_rate": scores(y, np.full(len(y), home_rate)),
        "season_record": scores(y, test.record_prob.to_numpy()),
        "log_loss_gain_vs_home_rate_95ci": bootstrap_gain(y, p, np.full(len(y), home_rate)),
        "log_loss_gain_vs_season_record_95ci": bootstrap_gain(y, p, test.record_prob.to_numpy()),
        "calibration": calibration(y, p),
        "by_season": by_season,
        "home_rate_before_test": round(home_rate, 4),
    }


def walk_forward(games, test_seasons=(2025, 2026)):
    """평가 시즌마다 그 이전 시즌(2024~)으로만 설정을 골라 평가한다. 평가 시즌은 고르는 데 쓰지 않는다."""
    out = {}
    for test in test_seasons:
        params, _ = tune(games, seasons=tuple(range(2024, test)))
        _, m = evaluate_pregame(games, params, test)
        out[test] = {"params": params, **{k: m[k] for k in ("elo", "home_rate", "season_record",
                                                              "log_loss_gain_vs_home_rate_95ci",
                                                              "log_loss_gain_vs_season_record_95ci")}}
    return out


# ---------- 경기 전 예측 2: Elo + 선발 투수 ----------
# 팀 전력(Elo)에 양 팀 선발의 이전 기록 차이를 더한 로지스틱 회귀. 다른 경기 전 정보(불펜, 타선, 일정, 날씨 등)도
# 시험했지만 두 시즌 모두 나아지지 않아 넣지 않았다 (docs/predictions.md, pregame_features.py).

SP_COLS = ["elo_logit", "sp_fip_diff", "sp_rest_diff", "sp_last_diff"]
MIN_TRAIN_GAMES = 100


def sp_frame(pred, starters):
    f = pred.set_index("id").join(starters[["sp_fip_diff", "sp_rest_diff", "sp_last_diff"]], how="left")
    f[["sp_fip_diff", "sp_rest_diff", "sp_last_diff"]] = f[["sp_fip_diff", "sp_rest_diff", "sp_last_diff"]].fillna(0.0)
    f["elo_logit"] = np.log(f.home_win_prob / (1 - f.home_win_prob))
    return f


def fit_sp(frame, seasons):
    """seasons의 승패가 갈린 경기로 학습. 경기가 너무 적거나 한쪽 결과만 있으면 None."""
    d = decided(frame[frame.season.isin(seasons)].reset_index())
    y = d.home_score > d.away_score
    if len(d) < MIN_TRAIN_GAMES or y.nunique() < 2:
        return None
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)).fit(d[SP_COLS], y)


def evaluate_sp(games, params, starters, test_season):
    frame = sp_frame(elo(games, **params), starters)
    model = fit_sp(frame, [s for s in frame.season.unique() if s < test_season])
    test = decided(frame[frame.season == test_season].reset_index())
    if model is None or test.empty:
        return None
    y = (test.home_score > test.away_score).to_numpy(int)
    p, p_elo = model.predict_proba(test[SP_COLS])[:, 1], test.home_win_prob.to_numpy()
    return {"model": scores(y, p), "elo": scores(y, p_elo),
            "log_loss_gain_vs_elo_95ci": bootstrap_gain(y, p, p_elo), "calibration": calibration(y, p)}


def run_pregame_sp(conn, games, params, walk_params=None, pa=None):
    """Elo + 선발 모델을 저장하고 경기별 선발 정보를 game_starters에 넣는다. 학습할 경기가 모자라면 (None, None)."""
    starters = pf.starter_table(pf.load_pa(conn) if pa is None else pa)
    frame = sp_frame(elo(games, **params), starters)
    train_seasons = sorted(int(s) for s in frame.season.unique() if s < TEST_SEASON)
    model = fit_sp(frame, train_seasons)
    if model is None:
        return None, None
    metrics = {"test_season": TEST_SEASON, **(evaluate_sp(games, params, starters, TEST_SEASON) or {})}
    if walk_params:
        metrics["walk_forward"] = {int(t): {"elo_params": wp, **(evaluate_sp(games, wp, starters, int(t)) or {})}
                                   for t, wp in walk_params.items()}
    scaler, lr = model[0], model[-1]
    full = {"elo": params, "features": SP_COLS, "train_seasons": train_seasons,
            "mean": scaler.mean_.round(6).tolist(), "scale": scaler.scale_.round(6).tolist(),
            "coef": lr.coef_[0].round(6).tolist(), "intercept": round(float(lr.intercept_[0]), 6)}
    p = model.predict_proba(frame[SP_COLS])[:, 1]
    rows = []
    for gid, side in itertools.product(starters.index, ("home", "away")):
        r = starters.loc[gid]
        rate = [None if pd.isna(r[f"{side}_{c}_rate"]) else float(r[f"{side}_{c}_rate"]) for c in ("k", "bb", "hr")]
        rows.append((int(gid), side.upper(), r[f"{side}_name"], int(r[f"{side}_prior_pa"]), *rate,
                     float(r[f"{side}_fip"]), int(r[f"{side}_rest"])))
    try:
        mid = save_model_version(conn, "elo_sp", "PREGAME", version_of(json.dumps(full, sort_keys=True).encode()),
                                 full, metrics)
        insert_many(conn, "INSERT INTO game_predictions VALUES (%s, %s, %s, %s, %s)",
                    [(mid, int(gid), float(pi), round(r.home_rating, 2), round(r.away_rating, 2))
                     for gid, pi, r in zip(frame.index, p, frame.itertuples())])
        with conn.cursor() as cur:
            cur.execute("DELETE FROM game_starters")
        insert_many(conn, "INSERT INTO game_starters VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", rows)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return mid, metrics


# ---------- 저장 ----------

def version_of(payload: bytes):
    return hashlib.sha256(payload).hexdigest()[:12]


def save_model_version(conn, name, kind, version, params, metrics):
    """같은 이름·버전이 있으면 그 행을 다시 쓰고(예측은 CASCADE로 지워짐) id를 돌려준다."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM model_versions WHERE name = %s AND version = %s", (name, version))
        cur.execute("INSERT INTO model_versions (name, kind, version, params, metrics, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (name, kind, version, json.dumps(params), json.dumps(metrics, ensure_ascii=False),
                     datetime.now()))
        return cur.lastrowid


def insert_many(conn, sql, rows):
    with conn.cursor() as cur:
        for i in range(0, len(rows), BATCH):
            cur.executemany(sql, rows[i:i + BATCH])


def load_games(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT id, season, game_date, home_team_id, away_team_id, home_score, away_score FROM games "
                    "WHERE league = 'KBO' AND status = 'FINISHED' AND source_game_id IS NOT NULL")
        return pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])


def run_pregame(conn, games=None, params=None):
    games = load_games(conn) if games is None else games
    tuned_loss = None
    if params is None:
        params, tuned_loss = tune(games)
    pred, metrics = evaluate_pregame(games, params)
    metrics["tune_log_loss_2024_2025"] = None if tuned_loss is None else round(tuned_loss, 4)
    if games.season.nunique() >= 4:  # 전체 데이터일 때만 (테스트용 일부 데이터는 건너뜀)
        metrics["walk_forward"] = walk_forward(games)
    full = {**params, "tune_seasons": list(TUNE_SEASONS), "grid": GRID}
    try:
        mid = save_model_version(conn, "elo", "PREGAME", version_of(json.dumps(params, sort_keys=True).encode()),
                                 full, metrics)
        insert_many(conn, "INSERT INTO game_predictions VALUES (%s, %s, %s, %s, %s)",
                    [(mid, int(r.id), float(r.home_win_prob), round(r.home_rating, 2), round(r.away_rating, 2))
                     for r in pred.itertuples()])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return mid, params, metrics


# ---------- 경기 중 예측 ----------

PA_QUERY = """
SELECT pa.game_id, pa.pa_no, pa.inning, pa.is_bottom, pa.outs_before outs,
       pa.runner_1b_id IS NOT NULL on1, pa.runner_2b_id IS NOT NULL on2, pa.runner_3b_id IS NOT NULL on3,
       pa.home_score_before - pa.away_score_before score_diff
FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
WHERE g.league = 'KBO' AND g.source_game_id IS NOT NULL
"""


def run_ingame(conn, artifact=HERE / "artifacts" / "win_prob.joblib"):
    if not artifact.exists():
        raise FileNotFoundError(f"{artifact.name}가 없습니다. train_win_prob.py를 먼저 실행하세요.")
    saved = joblib.load(artifact)
    metrics_file = artifact.with_name("win_prob_metrics.json")
    metrics = json.loads(metrics_file.read_text(encoding="utf-8")) if metrics_file.exists() else {}
    with conn.cursor() as cur:
        cur.execute(PA_QUERY)
        pa = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
    pa[saved["features"]] = pa[saved["features"]].astype(float)
    p = saved["model"].predict_proba(pa[saved["features"]])[:, 1]  # 반올림하지 않는다 (극단값이 0/1이 됨)
    params = {"selected": metrics.get("selected"), "features": saved["features"], "train_seasons": [2023, 2024, 2025],
              "note": "2023~2025 타석 값은 학습에 쓴 시즌이라 채점은 2026만 유효"}
    try:
        mid = save_model_version(conn, "win_prob", "INGAME", version_of(artifact.read_bytes()), params,
                                 {"test_2026": metrics.get("test_2026", {}).get("model")})
        insert_many(conn, "INSERT INTO pa_win_probs VALUES (%s, %s, %s, %s)",
                    list(zip([mid] * len(pa), pa.game_id.astype(int), pa.pa_no.astype(int), p.astype(float))))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return mid, len(pa)



# ---------- 선수별 승리 기여도 (WPA) ----------

WPA_QUERY = """
    SELECT pa.game_id, pa.pa_no, g.season, pa.is_bottom, pa.batter_id, pa.pitcher_id,
           g.home_team_id, g.away_team_id, g.home_score, g.away_score, w.home_win_prob p0
    FROM plate_appearances pa
    JOIN games g ON g.id = pa.game_id
    JOIN pa_win_probs w ON w.game_id = pa.game_id AND w.pa_no = pa.pa_no AND w.model_version_id = %s
    WHERE g.league = 'KBO' AND g.source_game_id IS NOT NULL AND g.home_score IS NOT NULL"""


def pa_wpa(df):
    """타석별 WPA. 다음 타석 시작 때 홈 승률 - 이번 타석 시작 때 홈 승률, 마지막 타석은 경기 결과와 비교한다.

    홈 승률의 변화(delta)를 공격팀 쪽 부호로 바꾼 값이 타자의 WPA이고, 투수는 그 반대다.
    한 경기의 delta를 모두 더하면 (경기 결과 - 첫 타석 승률)이 된다.
    """
    d = df.sort_values(["game_id", "pa_no"]).reset_index(drop=True)
    result = np.where(d.home_score > d.away_score, 1.0, np.where(d.home_score < d.away_score, 0.0, 0.5))
    p1 = d.groupby("game_id").p0.shift(-1)
    d["delta"] = p1.fillna(pd.Series(result, index=d.index)) - d.p0
    bottom = d.is_bottom.astype(bool).to_numpy()
    d["wpa"] = np.where(bottom, 1.0, -1.0) * d.delta
    d["bat_team"] = np.where(bottom, d.home_team_id, d.away_team_id)
    d["pit_team"] = np.where(bottom, d.away_team_id, d.home_team_id)
    return d


def season_wpa(d):
    """(season, role, person_id)별 합계와 가장 컸던 타석. 팀은 그 시즌 타석이 가장 많은 팀."""
    out = []
    for role, person, team, sign in (("BATTER", "batter_id", "bat_team", 1.0), ("PITCHER", "pitcher_id", "pit_team", -1.0)):
        x = d.assign(v=sign * d.wpa, person=d[person], team=d[team])
        g = x.groupby(["season", "person"])
        agg = g.v.agg(pa="size", wpa="sum", wpa_plus=lambda v: v[v > 0].sum(), wpa_minus=lambda v: v[v < 0].sum())
        best = x.loc[g.v.idxmax(), ["season", "person", "game_id", "pa_no", "v"]].set_index(["season", "person"])
        team = x.groupby(["season", "person", "team"]).size().reset_index(name="n") \
            .sort_values(["n", "team"], ascending=[False, True]).drop_duplicates(["season", "person"]) \
            .set_index(["season", "person"]).team
        agg = agg.join(best).join(team).reset_index()
        agg["role"] = role
        out.append(agg)
    return pd.concat(out, ignore_index=True)


def run_wpa(conn, mid):
    """최신 경기 중 모델(mid)의 타석별 승률로 season_wpa를 다시 만든다. 저장 전에 합계 규칙을 확인한다."""
    with conn.cursor() as cur:
        cur.execute(WPA_QUERY, (mid,))
        df = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
    if df.empty:
        return 0
    df["p0"] = df.p0.astype(float)
    d = pa_wpa(df)
    per_game = d.groupby("game_id").agg(delta=("delta", "sum"), first=("p0", "first"), hs=("home_score", "first"),
                                        as_=("away_score", "first"))
    expected = np.where(per_game.hs > per_game.as_, 1.0, np.where(per_game.hs < per_game.as_, 0.0, 0.5)) - per_game["first"]
    if not np.allclose(per_game.delta, expected, atol=1e-9):
        raise ValueError("WPA 검증 실패: 경기별 승률 변화의 합이 (결과 - 첫 타석 승률)과 다름")
    s = season_wpa(d)
    rows = [(int(r.season), r.role, int(r.person), None if pd.isna(r.team) else int(r.team), int(r.pa), float(r.wpa),
             float(r.wpa_plus), float(r.wpa_minus), int(r.game_id), int(r.pa_no), float(r.v), mid)
            for r in s.itertuples()]
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM season_wpa")
        insert_many(conn, "INSERT INTO season_wpa VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", rows)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return len(rows)


def verify_wpa(conn, problems):
    """저장한 WPA가 같은 모델의 타석 수와 맞고, 시즌마다 타자 합계 + 투수 합계 = 0인지 본다."""
    mid, _ = latest_model(conn, "INGAME")
    w = fetch(conn, "SELECT season, role, SUM(pa) pa, SUM(wpa) wpa, MIN(model_version_id) m1, MAX(model_version_id) m2 "
                    "FROM season_wpa GROUP BY season, role", ())
    n = fetch(conn, "SELECT g.season, COUNT(*) n FROM pa_win_probs w JOIN games g ON g.id = w.game_id "
                    "WHERE w.model_version_id = %s AND g.home_score IS NOT NULL GROUP BY g.season", (mid,))
    if w.empty:
        return problems + ["선수별 WPA가 없습니다"]
    if (w.m1 != mid).any() or (w.m2 != mid).any():
        problems.append("선수별 WPA가 최신 경기 중 모델로 만든 값이 아닙니다")
    for season, x in w.groupby("season"):
        total = float(x.wpa.astype(float).sum())
        if abs(total) > 1e-6:
            problems.append(f"WPA {season}: 타자 합계 + 투수 합계 = {total:.6f} (0이어야 함)")
        expected = n.loc[n.season == season, "n"]
        for role, pa in zip(x.role, x.pa.astype(int)):
            if expected.empty or pa != int(expected.iloc[0]):
                problems.append(f"WPA {season} {role}: 타석 {pa}, 승률이 있는 타석 {expected.tolist()}")
    return problems


# ---------- 저장값 검증 ----------

TOLERANCE = 1e-4  # 다시 계산한 지표는 scores()가 소수 4자리로 반올림한다 (반올림 저장 때 차이는 0.0009였다)


def latest_model(conn, kind, name=None):
    with conn.cursor() as cur:
        cur.execute("SELECT id, metrics FROM model_versions WHERE kind = %s AND name = COALESCE(%s, name) "
                    "ORDER BY created_at DESC, id DESC LIMIT 1", (kind, name))
        row = cur.fetchone()
    return (row[0], json.loads(row[1]) if row[1] else {}) if row else (None, {})


def fetch(conn, sql, params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])


def compare(problems, label, stored, recomputed):
    for key in ("log_loss", "accuracy", "auc"):
        if key in stored and key in recomputed and abs(stored[key] - recomputed[key]) > TOLERANCE:
            problems.append(f"{label} {key}: 기록 {stored[key]}, DB에서 다시 계산 {recomputed[key]}")


def verify_stored(conn):
    """DB에 저장된 예측이 빠짐없고, 거기서 다시 계산한 지표가 모델 버전에 기록된 평가와 같은지 본다.

    평가는 파이썬 메모리의 값으로 했으므로, 저장 과정에서 행이 빠지거나 다른 경기에 붙으면 여기서 드러난다.
    """
    problems = []
    for name, key in (("elo", "elo"), ("elo_sp", "model")):
        mid, metrics = latest_model(conn, "PREGAME", name)
        if mid is None:
            if name == "elo":
                return ["경기 전 예측 모델이 없습니다"]
            continue  # elo_sp는 학습할 경기가 모자라면(테스트용 일부 데이터) 만들지 않는다
        verify_pregame(conn, problems, name, mid, metrics, key)
    return verify_wpa(conn, verify_ingame(conn, problems))


def verify_pregame(conn, problems, name, mid, metrics, key):
    g = fetch(conn, """
        SELECT g.season, g.home_score, g.away_score, gp.home_win_prob p
        FROM games g LEFT JOIN game_predictions gp ON gp.game_id = g.id AND gp.model_version_id = %s
        WHERE g.league = 'KBO' AND g.status = 'FINISHED' AND g.source_game_id IS NOT NULL""", (mid,))
    if g.p.isna().any():
        problems.append(f"경기 전 예측({name})이 없는 경기 {int(g.p.isna().sum())}개")
    g = g.dropna().astype({"p": float})
    if ((g.p <= 0) | (g.p >= 1)).any():
        problems.append(f"경기 전 예측({name})에 0 또는 1인 확률이 있음")
    d = decided(g[g.season == metrics.get("test_season")])
    if len(d):
        compare(problems, f"경기 전 {name} {metrics['test_season']}", metrics.get(key, {}),
                scores((d.home_score > d.away_score).to_numpy(int), d.p.to_numpy()))


def verify_ingame(conn, problems):
    mid, metrics = latest_model(conn, "INGAME")
    if mid is None:
        return problems + ["경기 중 예측 모델이 없습니다"]
    pa = fetch(conn, """
        SELECT g.season, g.home_score, g.away_score, w.home_win_prob p
        FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
        LEFT JOIN pa_win_probs w ON w.game_id = pa.game_id AND w.pa_no = pa.pa_no AND w.model_version_id = %s
        WHERE g.league = 'KBO' AND g.source_game_id IS NOT NULL""", (mid,))
    if pa.p.isna().any():
        problems.append(f"승리 확률이 없는 타석 {int(pa.p.isna().sum())}개")
    pa = pa.dropna().astype({"p": float})
    test = decided(pa[pa.season == 2026])
    if len(test) and (metrics.get("test_2026") or {}):
        compare(problems, "경기 중 2026", metrics["test_2026"],
                scores((test.home_score > test.away_score).to_numpy(int), test.p.to_numpy()))
    return problems


def main():
    conn = connect()
    require_tables(conn, "games", "plate_appearances", "model_versions", "game_predictions", "pa_win_probs",
                   "game_starters", "season_wpa")
    t = datetime.now()
    mid, params, m = run_pregame(conn)
    print(f"경기 전 예측(Elo) 저장: 모델 {mid}, 설정 {params} ({(datetime.now() - t).total_seconds():.0f}초)")
    print(f"  {TEST_SEASON} 평가: Elo {m['elo']}")
    print(f"           홈 승률 고정 {m['home_rate']}")
    print(f"           시즌 승률 {m['season_record']}")
    print(f"  log loss 개선 95% 구간: 홈 승률 대비 {m['log_loss_gain_vs_home_rate_95ci']}, "
          f"시즌 승률 대비 {m['log_loss_gain_vs_season_record_95ci']}")
    for c in m["calibration"]:
        print(f"  보정 {c}")
    for season, w in m.get("walk_forward", {}).items():
        print(f"  [시즌별 평가 {season}] 설정 {w['params']} Elo {w['elo']}")
        print(f"      홈 승률 고정 {w['home_rate']['log_loss']}, 시즌 승률 {w['season_record']['log_loss']}, "
              f"개선 구간 {w['log_loss_gain_vs_home_rate_95ci']} / {w['log_loss_gain_vs_season_record_95ci']}")
    t = datetime.now()
    walk = {t_: w["params"] for t_, w in m.get("walk_forward", {}).items()}
    mid, sm = run_pregame_sp(conn, load_games(conn), params, walk)
    if mid is None:
        print("경기 전 예측(Elo + 선발): 학습할 경기가 모자라 건너뜀")
    else:
        print(f"경기 전 예측(Elo + 선발) 저장: 모델 {mid} ({(datetime.now() - t).total_seconds():.0f}초)")
        print(f"  {TEST_SEASON} 평가: {sm.get('model')}")
        print(f"  Elo 대비 log loss 개선 95% 구간 {sm.get('log_loss_gain_vs_elo_95ci')}")
        for season, w in sm.get("walk_forward", {}).items():
            print(f"  [시즌별 평가 {season}] {w.get('model', {}).get('log_loss')} (Elo {w.get('elo', {}).get('log_loss')}), "
                  f"정확도 {w.get('model', {}).get('accuracy')}, 개선 구간 {w.get('log_loss_gain_vs_elo_95ci')}")
    t = datetime.now()
    mid, n = run_ingame(conn)
    print(f"경기 중 예측 저장: 모델 {mid}, 타석 {n:,}개 ({(datetime.now() - t).total_seconds():.0f}초)")
    t = datetime.now()
    n = run_wpa(conn, mid)
    print(f"선수별 WPA 저장: {n:,}행 ({(datetime.now() - t).total_seconds():.0f}초)")
    problems = verify_stored(conn)
    for problem in problems:
        print(f"검증 실패: {problem}", file=sys.stderr)
    if not problems:
        print("저장값 검증 통과: 빠진 예측 없음, DB에서 다시 계산한 지표가 기록과 같음")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

"""모델 예측을 만들어 저장하고 채점한다.

1. 경기 전 예측 (Elo): 팀 전력 점수를 경기 결과로 갱신하며 날짜순으로 예측한다. 그 날짜 이전 결과만 쓴다.
   하이퍼파라미터는 2024~2025 예측 성적으로 고르고(2023은 점수가 자리 잡는 기간), 2026으로 평가한다.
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
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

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
    rating, season = {}, None
    out = np.zeros((len(g), 3))
    for date, day in g.groupby("game_date", sort=True):
        if day.season.iloc[0] != season:
            season = day.season.iloc[0]
            rating = {t: base + carry * (r - base) for t, r in rating.items()}
        updates = []
        for i, row in day.iterrows():
            rh, ra = rating.get(row.home_team_id, base), rating.get(row.away_team_id, base)
            p = 1 / (1 + 10 ** (-(rh + home_adv - ra) / 400))
            out[i] = p, rh, ra
            result = 1.0 if row.home_score > row.away_score else 0.0 if row.home_score < row.away_score else 0.5
            updates.append((row.home_team_id, row.away_team_id, k * (result - p)))
        for home, away, delta in updates:
            rating[home] = rating.get(home, base) + delta
            rating[away] = rating.get(away, base) - delta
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


def tune(games):
    """2024~2025 예측의 log loss가 가장 작은 설정."""
    best = None
    for k, h, c in itertools.product(*GRID.values()):
        d = decided(elo(games, k, h, c))
        d = d[d.season.isin(TUNE_SEASONS)]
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


def evaluate_pregame(games, params):
    pred = elo(games, **params)
    train = decided(pred[pred.season < TEST_SEASON])
    home_rate = float((train.home_score > train.away_score).mean())
    pred["record_prob"] = season_record_baseline(pred, home_rate)
    test = decided(pred[pred.season == TEST_SEASON])
    if test.empty:  # 평가 시즌 경기가 없으면(테스트용 일부 데이터) 저장만 한다
        return pred, {"test_season": TEST_SEASON, "games": 0}
    y = (test.home_score > test.away_score).to_numpy(int)
    p = test.home_win_prob.to_numpy()
    by_season = {}
    for s, d in decided(pred).groupby("season"):
        by_season[int(s)] = scores((d.home_score > d.away_score).to_numpy(int), d.home_win_prob.to_numpy())
    return pred, {
        "test_season": TEST_SEASON,
        "elo": scores(y, p),
        "home_rate": scores(y, np.full(len(y), home_rate)),
        "season_record": scores(y, test.record_prob.to_numpy()),
        "log_loss_gain_vs_home_rate_95ci": bootstrap_gain(y, p, np.full(len(y), home_rate)),
        "log_loss_gain_vs_season_record_95ci": bootstrap_gain(y, p, test.record_prob.to_numpy()),
        "calibration": calibration(y, p),
        "by_season": by_season,
        "home_rate_2023_2025": round(home_rate, 4),
    }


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
    full = {**params, "tune_seasons": list(TUNE_SEASONS), "grid": GRID}
    try:
        mid = save_model_version(conn, "elo", "PREGAME", version_of(json.dumps(params, sort_keys=True).encode()),
                                 full, metrics)
        insert_many(conn, "INSERT INTO game_predictions VALUES (%s, %s, %s, %s, %s)",
                    [(mid, int(r.id), round(r.home_win_prob, 4), round(r.home_rating, 2), round(r.away_rating, 2))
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
    p = saved["model"].predict_proba(pa[saved["features"]])[:, 1].round(4)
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


def main():
    conn = connect()
    require_tables(conn, "games", "plate_appearances", "model_versions", "game_predictions", "pa_win_probs")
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
    t = datetime.now()
    mid, n = run_ingame(conn)
    print(f"경기 중 예측 저장: 모델 {mid}, 타석 {n:,}개 ({(datetime.now() - t).total_seconds():.0f}초)")


if __name__ == "__main__":
    sys.exit(main())

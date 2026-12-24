"""투구 단위 예측용 데이터와 피처.

모든 피처는 "그 투구를 던지기 직전에 알 수 있는 것"만 쓴다.
- 상황: 볼카운트, 아웃, 이닝, 주자, 투수 팀 기준 점수 차, 타자 좌우, 타석 내 투구 순번, 그 경기 투구 수
- 선수 이력(as-of): 그 경기 날짜 '이전' 경기들만으로 계산한 투수·타자의 누적, 이번 시즌, 최근 경기 비율
- 리그 흐름: 그 날짜 이전까지의 이번 시즌 리그 평균 (규칙 변화로 리그 전체 비율이 움직이는 것을 따라가는 기준값)

표본이 적은 선수의 비율은 리그 값 쪽으로 당긴다: (성공 + k * 리그) / (n + k).
k는 학습 시즌 안에서 고른다 (train_pitch_zone.py).
"""
import numpy as np
import pandas as pd

HALF_PLATE = 0.83  # ft. 홈플레이트 절반(0.708) + 공 반지름(약 0.12)

QUERY = """
SELECT p.game_id, g.game_date, g.season, p.pa_no, p.pitch_no, p.pitcher_id, p.batter_id, p.stand,
       p.balls, p.strikes, pa.inning, pa.is_bottom, pa.outs_before,
       pa.runner_1b_id IS NOT NULL on1, pa.runner_2b_id IS NOT NULL on2, pa.runner_3b_id IS NOT NULL on3,
       pa.home_score_before, pa.away_score_before,
       p.plate_x, p.plate_z, p.sz_top, p.sz_bot
FROM pitches p
JOIN plate_appearances pa ON pa.game_id = p.game_id AND pa.pa_no = p.pa_no
JOIN games g ON g.id = p.game_id
WHERE g.league = 'KBO' AND g.status = 'FINISHED'
"""

CONTEXT = ["balls", "strikes", "outs_before", "inning", "on1", "on2", "on3", "score_diff_pit", "stand_l",
           "pitch_no", "game_pitch_no", "league_zone_std"]
PITCHER = ["p_zone_career", "p_zone_season", "p_zone_prev1", "p_zone_prev3", "p_log_n"]
BATTER = ["b_zone_career", "b_zone_season", "b_log_n"]


def load(conn):
    with conn.cursor() as cur:
        cur.execute(QUERY)
        df = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
    df = df[df.plate_x.notna() & df.plate_z.notna() & (df.sz_top > df.sz_bot)].copy()
    for c in ("plate_x", "plate_z", "sz_top", "sz_bot"):
        df[c] = df[c].astype(float)
    df["game_date"] = pd.to_datetime(df.game_date)
    df["in_zone"] = ((df.plate_x.abs() <= HALF_PLATE) & (df.plate_z >= df.sz_bot)
                     & (df.plate_z <= df.sz_top)).astype(int)
    return df.sort_values(["game_date", "game_id", "pa_no", "pitch_no"]).reset_index(drop=True)


def add_context(df):
    """그 투구 직전 상황."""
    bottom = df.is_bottom.astype(bool)
    home_minus_away = df.home_score_before.astype(int) - df.away_score_before.astype(int)
    # 말 공격이면 투수는 원정팀: 투수 팀 기준 점수 차 = -(홈 - 원정)
    df["score_diff_pit"] = np.where(bottom, -home_minus_away, home_minus_away).clip(-8, 8)
    df["stand_l"] = (df.stand == "L").astype(int)
    for c in ("on1", "on2", "on3", "balls", "strikes", "outs_before", "inning", "pitch_no"):
        df[c] = df[c].astype(int)
    df["inning"] = df.inning.clip(upper=10)
    # 이 경기에서 이 투수가 지금까지 던진 공 수 (피로)
    df["game_pitch_no"] = df.groupby(["game_id", "pitcher_id"]).cumcount() + 1
    return df


def daily_rate(df, keys, col="in_zone"):
    """keys(+날짜)별 하루 합계."""
    return df.groupby([*keys, "game_date"], sort=True)[col].agg(["sum", "count"]).reset_index()


def asof_cumulative(daily, keys):
    """날짜순 누적에서 그날 자신을 뺀 값 = 그 날짜 이전까지의 합 (같은 날 경기는 포함하지 않음)."""
    d = daily.sort_values([*keys, "game_date"]).copy()
    g = d.groupby(keys)
    d["n_before"] = g["count"].cumsum() - d["count"]
    d["x_before"] = g["sum"].cumsum() - d["sum"]
    return d


def league_season_to_date(df):
    """그 날짜 이전까지의 이번 시즌 리그 존 비율. 시즌 첫날은 지난 시즌 전체 비율 (첫 시즌은 그 시즌 첫날 값)."""
    daily = daily_rate(df, ["season"])
    d = asof_cumulative(daily, ["season"])
    season_total = daily.groupby("season")[["sum", "count"]].sum()
    prev = (season_total["sum"] / season_total["count"]).shift(1)
    first_day = d.groupby("season").head(1).set_index("season")
    fallback = prev.fillna(first_day["sum"] / first_day["count"])
    d["league_std"] = np.where(d.n_before > 0, d.x_before / d.n_before.where(d.n_before > 0, 1),
                               d.season.map(fallback))
    return d[["season", "game_date", "league_std"]]


def shrink(x, n, prior, k):
    return (x + k * prior) / (n + k)


def add_history(df, k_pitcher=100, k_batter=200):
    """투수·타자 이력 피처. 모두 그 경기 날짜 이전 경기만으로 계산한다."""
    league = league_season_to_date(df)
    df = df.merge(league, on=["season", "game_date"], how="left")
    df["league_zone_std"] = df.league_std

    for who, k, prefix in (("pitcher_id", k_pitcher, "p"), ("batter_id", k_batter, "b")):
        career = asof_cumulative(daily_rate(df, [who]), [who])[[who, "game_date", "n_before", "x_before"]]
        season = asof_cumulative(daily_rate(df, [who, "season"]), [who, "season"])[
            [who, "season", "game_date", "n_before", "x_before"]]
        df = df.merge(career.rename(columns={"n_before": "_cn", "x_before": "_cx"}), on=[who, "game_date"], how="left")
        df = df.merge(season.rename(columns={"n_before": "_sn", "x_before": "_sx"}),
                      on=[who, "season", "game_date"], how="left")
        df[f"{prefix}_zone_career"] = shrink(df._cx, df._cn, df.league_std, k)
        df[f"{prefix}_zone_season"] = shrink(df._sx, df._sn, df.league_std, k)
        df[f"{prefix}_log_n"] = np.log1p(df._cn)
        df = df.drop(columns=["_cn", "_cx", "_sn", "_sx"])

    # 투수의 최근 경기 (직전 1경기, 직전 3경기)
    games = (df.groupby(["pitcher_id", "game_date", "game_id"])["in_zone"].agg(["sum", "count"])
             .reset_index().sort_values(["pitcher_id", "game_date", "game_id"]))
    g = games.groupby("pitcher_id")
    for w in (1, 3):
        s = g["sum"].transform(lambda v: v.shift(1).rolling(w, min_periods=1).sum())
        n = g["count"].transform(lambda v: v.shift(1).rolling(w, min_periods=1).sum())
        games[f"_s{w}"], games[f"_n{w}"] = s.fillna(0), n.fillna(0)
    df = df.merge(games[["pitcher_id", "game_id", "_s1", "_n1", "_s3", "_n3"]], on=["pitcher_id", "game_id"], how="left")
    df["p_zone_prev1"] = shrink(df._s1, df._n1, df.league_std, k_pitcher)
    df["p_zone_prev3"] = shrink(df._s3, df._n3, df.league_std, k_pitcher)
    return df.drop(columns=["_s1", "_n1", "_s3", "_n3", "league_std"])


def build(conn, k_pitcher=100, k_batter=200):
    return add_history(add_context(load(conn)), k_pitcher, k_batter)

"""경기 전 예측용 피처. 모든 값은 그 경기 날짜 이전 기록만 쓴다 (같은 날 경기 결과도 쓰지 않는다).

선발 투수와 선발 타순은 경기 전에 발표되므로 "누가 나오는지"는 그 경기 기록에서 가져오고, "얼마나 잘하는지"는
이전 기록으로 계산한다.

| 묶음 | 피처 (홈 - 원정) |
|---|---|
| 선발 | 선발 투수 FIP 계열(통산, 리그 평균 쪽으로 당김), 휴식일, 직전 등판 투구 수 |
| 불펜 | 직전 1~3일 구원 투구 수 (어제일수록 무겁게) |
| 타선 | 선발 9명 wOBA 평균(통산, 리그 평균 쪽으로 당김) |
| 좌우 | 선발 타자 중 상대 선발과 반대 손 타자 비율 |
| 일정 | 직전 경기 후 쉰 날, 최근 7일 경기 수, 더블헤더 2차전 |
| 흐름 | 최근 10경기 승률 |
| 순위 | 5위 싸움에서 이미 정해졌는지 (확정/탈락) |
| 구장 | 홈 구장 득점 계수 (이전 시즌들) |
| 날씨 | 18~21시 평균 기온·강수·풍속·습도 (Open-Meteo 과거 관측, CC BY 4.0). 고척돔은 실내 |
"""
import json
import time
import urllib.request

import numpy as np
import pandas as pd

from db import HERE

WEATHER_CACHE = HERE / "data" / "weather"
# 홈 구단 주 구장 좌표. 데이터에 구장 칸이 비어 있어 제2구장(울산·청주·포항 등) 경기는 주 구장으로 본다.
STADIUMS = {"LG": (37.5122, 127.0719), "두산": (37.5122, 127.0719), "키움": (37.4982, 126.8670),
            "SSG": (37.4370, 126.6933), "KT": (37.2997, 127.0097), "한화": (36.3171, 127.4292),
            "KIA": (35.1682, 126.8889), "삼성": (35.8411, 128.6812), "롯데": (35.1940, 129.0615),
            "NC": (35.2225, 128.5823)}
DOME = {"키움"}
WOBA = {"walk": .69, "hit_by_pitch": .72, "single": .88, "double": 1.25, "triple": 1.58, "home_run": 2.03}
PA_EVENTS = ("field_out strikeout single walk double fielders_choice home_run double_play hit_by_pitch "
             "field_error sac_fly triple catcher_interference triple_play").split()  # 희생번트는 타석에서 뺀다
PITCHER_PRIOR, BATTER_PRIOR = 150, 200   # 이만큼의 타석을 리그 평균으로 채워 표본이 적은 선수를 평균 쪽으로 당긴다

PA_QUERY = """
SELECT g.id AS game_id, g.season, g.game_date, r.inning_topbot = 'bot' AS is_bottom, r.at_bat_number,
       r.pitcher, r.pitcher_name, r.batter, r.stand, r.events, r.n_pitch, r.x
FROM (SELECT game_pk, at_bat_number, MAX(inning_topbot) inning_topbot, MAX(pitcher) pitcher, MAX(pitcher_name) pitcher_name, MAX(batter) batter,
             MAX(stand) stand, MAX(events) events, COUNT(*) n_pitch, AVG(release_pos_x) x
      FROM raw_pitches GROUP BY game_pk, at_bat_number) r
JOIN games g ON g.source_game_id = r.game_pk
"""


def load_pa(conn):
    with conn.cursor() as cur:
        cur.execute(PA_QUERY)
        pa = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
    pa["game_date"] = pd.to_datetime(pa.game_date)
    pa["n_pitch"] = pa.n_pitch.astype(int)
    pa["x"] = pa.x.astype(float)
    pa["is_bottom"] = pa.is_bottom.astype(int)
    return pa.sort_values(["game_date", "game_id", "at_bat_number"]).reset_index(drop=True)


def prior_totals(rows, key, cols):
    """(key, 날짜)별 누적 합계에서 그날 값을 뺀 것 = 그날 이전까지의 합계."""
    day = rows.groupby([key, "game_date"])[cols].sum().sort_index()
    cum = day.groupby(level=0).cumsum() - day
    return cum


def shrink(num, den, prior_n, league_rate):
    return (num + prior_n * league_rate) / (den + prior_n)


def starters_and_lineups(pa):
    """경기마다 홈/원정 선발 투수와 선발 9명. 홈 선발은 1회초(원정 공격)에 던진 투수다."""
    first = pa.groupby(["game_id", "is_bottom"]).first()
    sp = first.pitcher.unstack()  # is_bottom 0 → 홈 투수, 1 → 원정 투수
    lineup = (pa.drop_duplicates(["game_id", "is_bottom", "batter"])
                .groupby(["game_id", "is_bottom"]).head(9))
    return sp.rename(columns={0: "home_sp", 1: "away_sp"}), lineup


def pitcher_features(pa, sp):
    p = pa[pa.events.isin(PA_EVENTS)].assign(
        k=lambda d: (d.events == "strikeout").astype(int), bb=lambda d: d.events.isin(["walk", "hit_by_pitch"]).astype(int),
        hr=lambda d: (d.events == "home_run").astype(int), n=1)
    tot = prior_totals(p, "pitcher", ["k", "bb", "hr", "n"])
    lg = p[["k", "bb", "hr"]].mean()
    fip = (13 * shrink(tot.hr, tot.n, PITCHER_PRIOR, lg.hr) + 3 * shrink(tot.bb, tot.n, PITCHER_PRIOR, lg.bb)
           - 2 * shrink(tot.k, tot.n, PITCHER_PRIOR, lg.k))  # 타석당 FIP 계열: 낮을수록 좋은 투수
    hand = pa.groupby("pitcher").x.median().gt(0).map({True: "L", False: "R"})  # 좌완은 놓는 위치가 + 쪽
    # 선발 등판 기록: 휴식일과 직전 투구 수
    games = pa.groupby(["game_id", "pitcher"]).agg(date=("game_date", "first"), n_pitch=("n_pitch", "sum")).reset_index()
    starts = pd.concat([sp.home_sp.rename("pitcher"), sp.away_sp.rename("pitcher")]).reset_index()
    starts = starts.merge(games, on=["game_id", "pitcher"]).sort_values("date")
    starts["rest"] = starts.groupby("pitcher").date.diff().dt.days.clip(upper=15).fillna(15)
    starts["last_pitches"] = starts.groupby("pitcher").n_pitch.shift().fillna(80)
    starts = starts.set_index(["game_id", "pitcher"])
    return fip, hand, starts[["rest", "last_pitches"]], tot


SIDES = ("home", "away")


def starter_table(pa):
    """경기별 양 팀 선발과 그 이전 기록. 모델 피처(sp_*_diff)와 화면 표시용 값(이름, 이전 타석, 비율).

    FIP 계열 값은 리그 평균 쪽으로 당긴 값이고, 비율(k/bb/hr)은 화면에 보여 줄 실제 이전 기록이다.
    """
    sp, _ = starters_and_lineups(pa)
    fip, _, starts, tot = pitcher_features(pa, sp)
    date = pa.groupby("game_id").game_date.first()
    names = pa.groupby("pitcher").pitcher_name.last()
    out = pd.DataFrame(index=sp.index)
    for side in SIDES:
        pid = sp[f"{side}_sp"]
        key = list(zip(pid, date.reindex(sp.index)))
        t = tot.reindex(key)
        out[f"{side}_pitcher"] = pid.to_numpy()
        out[f"{side}_name"] = names.reindex(pid).to_numpy()
        out[f"{side}_fip"] = fip.reindex(key).fillna(fip.median()).to_numpy()
        out[f"{side}_prior_pa"] = t.n.fillna(0).astype(int).to_numpy()
        for c in ("k", "bb", "hr"):
            out[f"{side}_{c}_rate"] = (t[c] / t.n).to_numpy()  # 이전 기록이 없으면 NaN
        sk = list(zip(sp.index, pid))
        out[f"{side}_rest"] = starts.rest.reindex(sk).fillna(5).to_numpy()
        out[f"{side}_last"] = starts.last_pitches.reindex(sk).fillna(80).to_numpy()
    out["sp_fip_diff"] = out.away_fip - out.home_fip  # +면 홈 선발이 더 좋다
    out["sp_rest_diff"] = out.home_rest.clip(upper=8) - out.away_rest.clip(upper=8)
    out["sp_last_diff"] = out.home_last - out.away_last
    return out


def batter_woba(pa):
    b = pa[pa.events.isin(PA_EVENTS) | (pa.events == "sac_bunt")]
    b = b[b.events != "sac_bunt"].assign(w=lambda d: d.events.map(WOBA).fillna(0.0), n=1)
    tot = prior_totals(b, "batter", ["w", "n"])
    return shrink(tot.w, tot.n, BATTER_PRIOR, b.w.mean())


def bullpen_load(pa, sp):
    """팀별 날짜별 구원 투구 수. 공격하지 않는 쪽이 수비(투구) 팀이다."""
    rel = pa.merge(sp, left_on="game_id", right_index=True)
    is_sp = np.where(rel.is_bottom == 1, rel.pitcher == rel.away_sp, rel.pitcher == rel.home_sp)
    rel = rel[~is_sp]
    return rel.assign(side=np.where(rel.is_bottom == 1, "away", "home")).groupby(["game_id", "side"]).n_pitch.sum()


def team_games(games):
    """경기를 팀 기준 두 줄로 펼친다 (team, game_id, date, win, side)."""
    g = games[["id", "season", "game_date", "home_team_id", "away_team_id", "home_score", "away_score"]]
    home = g.assign(team=g.home_team_id, side="home", win=np.sign(g.home_score - g.away_score))
    away = g.assign(team=g.away_team_id, side="away", win=np.sign(g.away_score - g.home_score))
    t = pd.concat([home, away])[["id", "season", "game_date", "team", "side", "win"]].rename(columns={"id": "game_id"})
    t["game_date"] = pd.to_datetime(t.game_date)
    return t.sort_values(["game_date", "game_id"]).reset_index(drop=True)


def schedule_form_race(tg):
    out = []
    for (season, team), d in tg.groupby(["season", "team"]):
        d = d.copy()
        days = d.game_date.values.astype("datetime64[D]").astype(int)
        prev = pd.Series(days).shift()
        d["rest"] = (days - prev).fillna(5).clip(upper=5).to_numpy() - 1
        d["games_7d"] = [int(((days < x) & (days >= x - 7)).sum()) for x in days]
        res = d.win.map({1: 1.0, -1: 0.0, 0: 0.5})
        # 같은 날 더블헤더 1차전 결과는 2차전 직전이지만, 다른 피처처럼 그날 이전 결과만 쓴다
        by_day = pd.Series(res.to_numpy(), index=days)
        cum_w = by_day.groupby(level=0).agg(["sum", "count"]).cumsum().shift().fillna(0)
        last10 = [res[(days < x)].tail(10).mean() if (days < x).any() else 0.5 for x in days]
        d["form10"] = last10
        d["w_before"] = cum_w.loc[days, "sum"].to_numpy()
        d["g_before"] = cum_w.loc[days, "count"].to_numpy()
        out.append(d)
    t = pd.concat(out)
    # 5위 싸움: 그날 이전 승률 기준 5위와의 경기 차. 남은 경기보다 크게 앞서거나 뒤지면 "정해짐"
    t["pct"] = t.w_before / t.g_before.replace(0, np.nan)
    t = t.sort_values(["game_date", "game_id"])
    t["settled"] = 0.0
    total = 144
    for season, d in t.groupby("season"):
        for date, day in d.groupby("game_date"):
            # 그날 전 모든 팀의 기록 (각 팀의 가장 최근 값)
            snap = d[d.game_date <= date].groupby("team").agg(w=("w_before", "last"), g=("g_before", "last"))
            if snap.g.min() < 100:
                continue
            fifth = snap.w.sort_values(ascending=False).iloc[4]
            left = total - snap.g
            settled = ((snap.w - fifth).abs() > left).astype(float)
            t.loc[day.index, "settled"] = day.team.map(settled).to_numpy()
    return t.set_index(["game_id", "side"])[["rest", "games_7d", "form10", "settled"]]


def park_factor(games, names):
    """홈 팀별 홈경기 득점 / 원정경기 득점 (그 시즌 이전 전체). 첫 시즌은 1."""
    g = games.assign(runs=games.home_score + games.away_score)
    out = {}
    for season in sorted(g.season.unique()):
        past = g[g.season < season]
        for team in g.home_team_id.unique():
            home = past[past.home_team_id == team].runs.mean()
            away = past[past.away_team_id == team].runs.mean()
            out[(season, team)] = home / away if len(past) and away else 1.0
    return out


def fetch_weather(team, lat, lon, start, end):
    WEATHER_CACHE.mkdir(parents=True, exist_ok=True)
    path = WEATHER_CACHE / f"{team}_{start}_{end}.json"
    if not path.exists():
        url = ("https://archive-api.open-meteo.com/v1/archive?"
               f"latitude={lat}&longitude={lon}&start_date={start}&end_date={end}"
               "&hourly=temperature_2m,precipitation,wind_speed_10m,relative_humidity_2m&timezone=Asia%2FSeoul")
        with urllib.request.urlopen(url, timeout=60) as r:
            path.write_bytes(r.read())
        time.sleep(1)
    h = json.loads(path.read_text())["hourly"]
    w = pd.DataFrame(h).assign(time=lambda d: pd.to_datetime(d.time))
    w = w[w.time.dt.hour.between(18, 21)]  # 평일 18:30 경기 기준 (주말 낮 경기도 같은 값을 쓴다)
    return w.groupby(w.time.dt.normalize())[["temperature_2m", "precipitation", "wind_speed_10m",
                                             "relative_humidity_2m"]].mean()


def weather(games, names):
    rows = []
    for season, d in games.groupby("season"):
        start, end = str(d.game_date.min())[:10], str(d.game_date.max())[:10]
        for team_id, name in names.items():
            if name in DOME:
                continue
            w = fetch_weather(name, *STADIUMS[name], start, end).assign(home_team_id=team_id)
            rows.append(w.rename_axis("game_date").reset_index())
    return pd.concat(rows)


def build(conn, games, elo_pred):
    """경기별 피처 표 (index = 경기 id). elo_pred는 predictions.elo 결과."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM teams")
        names = dict(cur.fetchall())
    pa = load_pa(conn)
    sp, lineup = starters_and_lineups(pa)
    _, hand, _, _ = pitcher_features(pa, sp)
    st = starter_table(pa)
    woba = batter_woba(pa)
    pen = bullpen_load(pa, sp)
    tg = team_games(games)
    sched = schedule_form_race(tg)
    pf = park_factor(games, names)
    wx = weather(games, names)

    g = elo_pred.set_index("id").join(sp, how="inner")
    g["game_date"] = pd.to_datetime(g.game_date)
    f = pd.DataFrame(index=g.index)
    f["elo_logit"] = np.log(g.home_win_prob / (1 - g.home_win_prob))
    for col in ("sp_fip_diff", "sp_rest_diff", "sp_last_diff"):
        f[col] = st[col].reindex(f.index)
    # 선발 타순 wOBA와 상대 선발과 반대 손 타자 비율 (is_bottom 1 = 홈 타선)
    lu = lineup.merge(g[["game_date", "home_sp", "away_sp"]], left_on="game_id", right_index=True)
    lu["woba"] = woba.reindex(list(zip(lu.batter, lu.game_date_y))).fillna(woba.median()).to_numpy()
    opp_sp = np.where(lu.is_bottom == 1, lu.away_sp, lu.home_sp)
    lu["opposite"] = (lu.stand.to_numpy() != hand.reindex(opp_sp).to_numpy()).astype(float)
    agg = lu.groupby(["game_id", "is_bottom"])[["woba", "opposite"]].mean().unstack()
    f["lineup_woba_diff"] = agg[("woba", 1)] - agg[("woba", 0)]
    f["platoon_diff"] = agg[("opposite", 1)] - agg[("opposite", 0)]
    # 불펜: 어제 1, 그제 0.5, 그끄제 0.25 가중
    tg2 = tg.set_index(["game_id", "side"]).assign(pen=pen.reindex(tg.set_index(["game_id", "side"]).index).fillna(0))
    tg2 = tg2.reset_index()
    load = []
    for team, d in tg2.groupby("team"):
        days = d.game_date.values.astype("datetime64[D]").astype(int)
        daily = pd.Series(d.pen.to_numpy(), index=days).groupby(level=0).sum()
        val = [sum(daily.get(x - k, 0) * wt for k, wt in ((1, 1), (2, .5), (3, .25))) for x in days]
        load.append(pd.Series(val, index=pd.MultiIndex.from_arrays([d.game_id, d.side])))
    load = pd.concat(load)
    f["bullpen_diff"] = load.xs("away", level=1).reindex(f.index) - load.xs("home", level=1).reindex(f.index)  # +면 원정 불펜이 더 지침
    for col in ("rest", "games_7d", "form10", "settled"):
        f[f"{col}_diff"] = sched[col].xs("home", level=1).reindex(f.index) - sched[col].xs("away", level=1).reindex(f.index)
    second = tg.groupby(["team", "game_date"]).cumcount().gt(0)  # 같은 날 그 팀의 두 번째 경기 = 더블헤더 2차전
    f["doubleheader2"] = tg[second].groupby("game_id").size().reindex(f.index).notna().astype(float)
    f["park_factor"] = [pf.get((s, t), 1.0) for s, t in zip(g.season, g.home_team_id)]
    wx = wx.assign(game_date=pd.to_datetime(wx.game_date))
    m = g[["game_date", "home_team_id"]].reset_index().merge(wx, on=["game_date", "home_team_id"], how="left").set_index("id")
    dome = g.home_team_id.map(names).isin(DOME)
    f["temp"] = m.temperature_2m.reindex(f.index).where(~dome, 22.0).fillna(20.0)
    f["rain"] = m.precipitation.reindex(f.index).where(~dome, 0.0).fillna(0.0)
    f["wind"] = m.wind_speed_10m.reindex(f.index).where(~dome, 0.0).fillna(8.0)
    f["humidity"] = m.relative_humidity_2m.reindex(f.index).where(~dome, 50.0).fillna(65.0)
    f["dome"] = dome.astype(float).to_numpy()
    f["season"] = g.season
    f["y"] = np.sign(g.home_score - g.away_score)
    return f.fillna(0.0)


GROUPS = {
    "Elo": ["elo_logit"],
    "선발": ["sp_fip_diff", "sp_rest_diff", "sp_last_diff"],
    "불펜": ["bullpen_diff"],
    "타선": ["lineup_woba_diff"],
    "좌우": ["platoon_diff"],
    "일정": ["rest_diff", "games_7d_diff", "doubleheader2"],
    "흐름": ["form10_diff"],
    "순위": ["settled_diff"],
    "구장": ["park_factor"],
    "날씨": ["temp", "rain", "wind", "humidity", "dome"],
}

"""승리 확률 모델 추가 검증 5가지. 결과는 artifacts/validation.json에 남긴다.

1. 경기 중 모델의 상황별 보정 (2026, 학습에 안 쓴 시즌): 이닝대·점수 차·연장별 예측 vs 실제
2. 경기 중 모델의 성질: 점수 차·주자·아웃이 바뀔 때 확률이 상식대로 움직이는지 전 상황을 훑는다
3. Elo와 실제 성적: 시즌 끝 Elo 순서 vs 그 시즌 실제 승률 순서 (순위 상관)
4. 경기 중 모델의 시즌별 평가: 2023~2024로 학습해 2025를 처음 보는 시즌으로 평가
5. 독립된 방법과 비교: 같은 데이터로 만든 마르코프 모델(득점 분포를 이어 붙임)과 얼마나 다른지
6. Elo 팀별 승수: 경기 전 예측을 더한 "기대 승수"와 실제 승수. 실제 순위로 정렬하면 상위 팀이 +로 나오는 건
   정렬 때문에 당연하므로, 그 대신 (a) 차이가 우연(이항 분포)보다 큰지 (b) 전반기 차이가 후반기에도 이어지는지
   (c) 보정 기울기(1보다 크면 확률이 너무 신중)를 본다

    python validate_models.py
"""
import json

import joblib
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.metrics import log_loss

import predictions as pr
import train_win_prob as tw
from db import HERE, connect
from win_prob_model import FEATURES, MarkovWinProb, candidates, property_checks


def load_pa(conn):
    with conn.cursor() as cur:
        cur.execute(tw.QUERY)
        pa = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
    return tw.add_label(pa)


def ece(y, p, bins=10):
    """기대 보정 오차: 확률 구간별 |평균 예측 - 실제|를 표본 수로 가중 평균."""
    idx = np.minimum((p * bins).astype(int), bins - 1)
    df = pd.DataFrame({"y": y, "p": p, "b": idx}).groupby("b").agg(y=("y", "mean"), p=("p", "mean"), n=("y", "size"))
    return float((df.n * (df.y - df.p).abs()).sum() / df.n.sum())


def situational_calibration(test, p):
    """상황 묶음별 예측 평균, 실제 승률, 보정 오차. 표본이 적은 묶음은 신뢰 구간을 같이 본다."""
    t = test.assign(p=p)
    groups = {
        "이닝 1~3": t.inning <= 3, "이닝 4~6": t.inning.between(4, 6), "이닝 7~8": t.inning.between(7, 8),
        "9회": t.inning == 9, "연장 10회+": t.inning >= 10,
        "동점": t.score_diff == 0, "1~2점 차": t.score_diff.abs().between(1, 2),
        "3~4점 차": t.score_diff.abs().between(3, 4), "5점 차 이상": t.score_diff.abs() >= 5,
        "9회 이후 1점 차 이내": (t.inning >= 9) & (t.score_diff.abs() <= 1),
    }
    out = {}
    for name, mask in groups.items():
        d = t[mask]
        y, q = d.home_win.to_numpy(), d.p.to_numpy()
        # 같은 경기의 타석은 독립이 아니라서 신뢰 구간은 경기 단위로 다시 뽑아 구한다
        per_game = d.groupby("game_pk").agg(y=("home_win", "sum"), p=("p", "sum"), n=("p", "size"))
        idx = np.random.default_rng(0).integers(0, len(per_game), (1000, len(per_game)))
        gap = (per_game.y.to_numpy()[idx].sum(1) - per_game.p.to_numpy()[idx].sum(1)) / per_game.n.to_numpy()[idx].sum(1)
        out[name] = {"타석": int(len(d)), "경기": int(len(per_game)), "예측": round(float(q.mean()), 3),
                     "실제": round(float(y.mean()), 3), "차이_95%": [round(float(v), 3) for v in np.percentile(gap, [2.5, 97.5])],
                     "보정오차": round(ece(y, q), 3), "log_loss": round(log_loss(y, q, labels=[0, 1]), 4)}
    return out


def elo_vs_record(conn):
    games = pr.load_games(conn)
    pred = pr.elo(games, k=4, home_adv=10, carry=0.67)
    out = {}
    for season, d in pred.groupby("season"):
        d = d.sort_values(["game_date", "id"])
        # 시즌 마지막 경기 뒤 점수: 마지막 예측 시점 점수 + 그 경기 결과 반영
        final = {}
        for r in d.itertuples():
            res = 1.0 if r.home_score > r.away_score else 0.0 if r.home_score < r.away_score else 0.5
            delta = 4 * (res - r.home_win_prob)
            final[r.home_team_id] = r.home_rating + delta
            final[r.away_team_id] = r.away_rating - delta
        rec = pd.concat([pd.DataFrame({"t": d.home_team_id, "w": d.home_score > d.away_score, "l": d.home_score < d.away_score}),
                         pd.DataFrame({"t": d.away_team_id, "w": d.away_score > d.home_score, "l": d.away_score < d.home_score})])
        tot = rec.groupby("t")[["w", "l"]].sum()
        pct = tot.w / (tot.w + tot.l)
        teams = sorted(final)
        rho = spearmanr([final[t] for t in teams], [pct[t] for t in teams]).statistic
        out[int(season)] = {"순위_상관": round(float(rho), 3),
                            "Elo_범위": [round(min(final.values())), round(max(final.values()))],
                            "승률_범위": [round(float(pct.min()), 3), round(float(pct.max()), 3)]}
    return out


def calibration_slope(y, p, steps=25):
    """y ~ a + b * logit(p) 로지스틱 회귀의 기울기 b (뉴턴법). 1이면 확률 크기가 맞고, 1보다 크면 너무 신중하다."""
    x = np.column_stack([np.ones(len(p)), np.log(p / (1 - p))])
    w = np.zeros(2)
    for _ in range(steps):
        q = 1 / (1 + np.exp(-x @ w))
        w += np.linalg.solve(x.T @ (x * (q * (1 - q))[:, None]), x.T @ (y - q))
    return float(w[1])


def team_wins(conn, params=None):
    params = params or dict(k=4, home_adv=10, carry=0.67)
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM teams")
        names = dict(cur.fetchall())
    d = pr.elo(pr.load_games(conn), **params)
    d = d[d.home_score != d.away_score].sort_values(["game_date", "id"])
    y = (d.home_score > d.away_score).astype(float)
    p = d.home_win_prob
    side = pd.concat([pd.DataFrame({"season": d.season, "team": d.home_team_id, "win": y, "exp": p, "order": range(len(d))}),
                      pd.DataFrame({"season": d.season, "team": d.away_team_id, "win": 1 - y, "exp": 1 - p, "order": range(len(d))})])
    side = side.sort_values("order").assign(var=lambda t: t.exp * (1 - t.exp), gap=lambda t: t.win - t.exp)
    side["n"] = side.groupby(["season", "team"]).cumcount()
    tot = side.groupby(["season", "team"]).agg(games=("win", "size"), wins=("win", "sum"), exp=("exp", "sum"),
                                               gap=("gap", "sum"), var=("var", "sum"))
    z = tot.gap / np.sqrt(tot["var"])
    half = side.assign(h=np.where(side.n < 72, "first", "second")).groupby(["season", "team", "h"]).gap.sum().unstack()
    table = {}
    for season, t in tot.groupby(level=0):
        rows = t.droplevel(0).assign(pct=lambda r: r.wins / r.games).sort_values("pct", ascending=False)
        table[int(season)] = [{"팀": names[i], "실제_승": int(r.wins), "기대_승": round(r.exp, 1), "차이": round(r.gap, 1),
                               "z": round(z[(season, i)], 2)} for i, r in rows.iterrows()]
    ds = d.season.to_numpy()
    return {
        "팀별": table,
        "차이_표준편차_승": round(float(tot.gap.std()), 1),
        "우연만으로_기대되는_표준편차_승": round(float(np.sqrt(tot["var"]).mean()), 1),
        "표준화_차이_분산(1이면_우연_수준)": round(float(z.var()), 2),
        "z_2_넘는_팀시즌": f"{int((z.abs() > 2).sum())}개 / {len(z)}개 (우연 기대 {len(z) * 0.0455:.1f}개)",
        "전반기_후반기_차이_상관": round(float(np.corrcoef(half["first"], half["second"])[0, 1]), 2),
        "보정_기울기": {int(s): round(calibration_slope(y.to_numpy()[ds == s], p.to_numpy()[ds == s]), 2)
                    for s in np.unique(ds)},
    }


def ingame_season_eval(df):
    """2023~2024로 학습해 2025를 평가 (모델 종류는 2026 평가 때 고른 로지스틱 그대로)."""
    model = dict(candidates())["logistic"]
    out = {}
    for test_season in (2025, 2026):
        fit, test = df[df.season < test_season], df[df.season == test_season]
        p = model.fit(fit, fit.home_win).predict_proba(test)[:, 1]
        simple = tw.LogisticRegression().fit(fit[["score_diff"]], fit.home_win).predict_proba(test[["score_diff"]])[:, 1]
        out[test_season] = {"학습": f"2023~{test_season - 1}", **tw.scores(test.home_win.to_numpy(), p),
                            "점수차만_log_loss": log_loss(test.home_win, simple),
                            "개선_95%": tw.game_bootstrap_ci(test.game_pk.to_numpy(), test.home_win.to_numpy(), p, simple)}
    return out


def markov_agreement(df, model):
    train, test = df[df.season <= 2025], df[df.season == 2026]
    markov = MarkovWinProb().fit(train)
    p_log, p_mk = model.predict_proba(test[FEATURES])[:, 1], markov.predict_proba(test)[:, 1]
    gap = np.abs(p_log - p_mk)
    t = test.assign(gap=gap)
    worst = t.groupby(["inning", "is_bottom"]).gap.mean().sort_values(ascending=False).head(3)
    return {"평균_차이": round(float(gap.mean()), 4), "95%_분위_차이": round(float(np.percentile(gap, 95)), 4),
            "10%p_넘게_다른_타석_비율": round(float((gap > 0.1).mean()), 4),
            "마르코프_log_loss": round(log_loss(test.home_win, p_mk), 4),
            "로지스틱_log_loss": round(log_loss(test.home_win, p_log), 4),
            "차이가_큰_이닝": {f"{i}회{'말' if b else '초'}": round(float(v), 4) for (i, b), v in worst.items()}}


def main():
    conn = connect()
    df = load_pa(conn)
    model = joblib.load(HERE / "artifacts" / "win_prob.joblib")["model"]
    test = df[df.season == 2026]
    result = {
        "1_상황별_보정_2026": situational_calibration(test, model.predict_proba(test[FEATURES])[:, 1]),
        "2_성질_검사": dict(zip(("규칙", "예시"), property_checks(model))),
        "3_Elo_vs_실제_승률": elo_vs_record(conn),
        "4_경기중_시즌별_평가": ingame_season_eval(df),
        "5_마르코프_모델과_비교_2026": markov_agreement(df, model),
        "6_Elo_팀별_승수": team_wins(conn),
    }
    (HERE / "artifacts" / "validation.json").write_text(json.dumps(result, indent=1, ensure_ascii=False, default=float),
                                                        encoding="utf-8")
    print(json.dumps(result, indent=1, ensure_ascii=False, default=float))


if __name__ == "__main__":
    main()

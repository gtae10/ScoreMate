"""경기 상황(이닝, 점수 차, 아웃, 주자)으로 홈팀 승리 확률을 예측하는 모델을 학습한다.

시즌 순서대로 나눈다: (2023 -> 2024), (2023~2024 -> 2025) 두 번의 검증으로 모델을 고르고,
2023~2025로 재학습해 2026으로 최종 평가한다.
같은 경기의 타석이 학습과 평가에 섞이지 않고, 2026은 모델 선택에 쓰지 않는다.
야구 상식 규칙(점수 차·주자·아웃·이닝, win_prob_model.property_checks)을 하나라도 어기는 모델은 고르지 않는다.
무승부 경기는 승패 라벨이 없어 제외한다.
"""
import json

import joblib
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

from db import HERE, connect
from win_prob_model import FEATURES, candidates, property_checks, violations

QUERY = """
SELECT g.source_game_id game_pk, g.season, pa.pa_no at_bat_number, pa.inning, pa.is_bottom,
       pa.outs_before outs, pa.runner_1b_id IS NOT NULL on1, pa.runner_2b_id IS NOT NULL on2,
       pa.runner_3b_id IS NOT NULL on3, pa.home_score_before - pa.away_score_before score_diff,
       pa.runs_scored, g.home_score - g.away_score final_diff
FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
WHERE g.league = 'KBO'
"""


def add_label(pa):
    """최종 점수로 홈 승리 라벨을 붙이고 무승부를 뺀다."""
    pa = pa.sort_values(["game_pk", "at_bat_number"])
    # 이 타석부터 이닝이 끝날 때까지 공격팀이 낸 점수
    half = pa.iloc[::-1].groupby(["game_pk", "inning", "is_bottom"])["runs_scored"]
    pa = pa.assign(home_win=(pa.final_diff > 0).astype(int), runs_rest=half.cumsum())
    return pa[pa.final_diff != 0].reset_index(drop=True)


def scores(y, p):
    return {"log_loss": log_loss(y, p), "brier": brier_score_loss(y, p),
            "auc": roc_auc_score(y, p), "accuracy": float(((p >= 0.5) == y).mean())}


def game_bootstrap_ci(games, y, p, p_ref, n=1000):
    """log loss 개선폭의 95% 구간. 한 경기의 타석들은 독립이 아니라서 경기 단위로 뽑는다."""
    loss = lambda q: -(y * np.log(q) + (1 - y) * np.log(1 - q))
    per_game = pd.DataFrame({"g": games, "d": loss(p_ref) - loss(p)}).groupby("g")["d"].agg(["sum", "size"])
    idx = np.random.default_rng(0).integers(0, len(per_game), (n, len(per_game)))
    total, size = per_game["sum"].to_numpy()[idx].sum(1), per_game["size"].to_numpy()[idx].sum(1)
    return [float(v) for v in np.percentile(total / size, [2.5, 97.5])]


def main():
    conn = connect()
    with conn.cursor() as cur:
        cur.execute(QUERY)
        pa = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
    df = add_label(pa)
    train, test = df[df.season <= 2025], df[df.season == 2026]
    print(f"타석 {len(pa):,} -> 무승부 제외 {len(df):,} (학습 {len(train):,} / 평가 {len(test):,})")

    val_loss = {}
    for name, model in candidates():
        folds = []
        for season in (2024, 2025):
            fit, val = df[df.season < season], df[df.season == season]
            folds.append(log_loss(val.home_win, model.fit(fit, fit.home_win).predict_proba(val)[:, 1]))
        val_loss[name] = {"2024": folds[0], "2025": folds[1], "mean": float(np.mean(folds))}
        print(f"  검증 log loss {name}: {folds[0]:.4f} / {folds[1]:.4f}")
    models = {name: m.fit(train, train.home_win) for name, m in candidates()}
    checks = {name: dict(zip(("rules", "examples"), property_checks(m))) for name, m in models.items()}
    allowed = [n for n in val_loss if violations(checks[n]["rules"]) == 0]
    for name, c in checks.items():
        print(f"  성질 검사 {name}: 위반 {violations(c['rules'])}건")
    if not allowed:
        raise SystemExit("모든 후보가 성질 검사를 어겨서 고를 모델이 없습니다")
    best = min(allowed, key=lambda k: val_loss[k]["mean"])
    model = models[best]
    y, p = test.home_win.to_numpy(), model.predict_proba(test)[:, 1]

    # 비교 기준: (1) 항상 같은 홈 승률 (2) 점수 차만 쓰는 로지스틱
    rate = np.full(len(test), train.home_win.mean())
    simple = LogisticRegression().fit(train[["score_diff"]], train.home_win)
    p_simple = simple.predict_proba(test[["score_diff"]])[:, 1]

    bins = pd.cut(p, np.linspace(0, 1, 11), include_lowest=True)
    calib = pd.DataFrame({"pred": p, "actual": y}).groupby(bins, observed=True).agg(
        pred=("pred", "mean"), actual=("actual", "mean"), n=("pred", "size"))
    early = test.inning.to_numpy() <= 3
    result = {
        "selected": best, "validation_log_loss": val_loss, "property_checks": checks,
        "test_2026": {"model": scores(y, p), "score_diff_only": scores(y, p_simple), "home_rate": scores(y, rate)},
        "log_loss_gain_vs_score_diff_only_95ci": game_bootstrap_ci(test.game_pk.to_numpy(), y, p, p_simple),
        "test_2026_by_phase": {"inning_1_3": scores(y[early], p[early]), "inning_4_plus": scores(y[~early], p[~early])},
        "calibration_2026": [{k: float(v) for k, v in r.items()} for r in calib.to_dict("records")],
        "rows": {"train": len(train), "test": len(test)}, "test_games": int(test.game_pk.nunique()),
    }
    out = HERE / "artifacts"
    out.mkdir(exist_ok=True)
    joblib.dump({"model": model, "features": FEATURES}, out / "win_prob.joblib")
    (out / "win_prob_metrics.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    for key in ("selected", "test_2026", "log_loss_gain_vs_score_diff_only_95ci", "test_2026_by_phase"):
        print(key, json.dumps(result[key], indent=1))
    print(calib.round(3).to_string())
    examples = pd.DataFrame([[1, 0, 0, 0, 0, 0, 0], [9, 1, 0, 0, 0, 0, -1], [9, 1, 2, 0, 0, 0, -1],
                             [9, 1, 0, 1, 1, 1, -1], [5, 0, 0, 0, 0, 0, 3], [9, 0, 2, 0, 0, 0, 3]], columns=FEATURES)
    print(examples.assign(**{n: m.predict_proba(examples)[:, 1].round(3) for n, m in models.items()}).to_string())


if __name__ == "__main__":
    main()

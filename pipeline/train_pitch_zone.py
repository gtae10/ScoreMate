"""투구가 스트라이크 존 안에 들어갈 확률을 예측하는 모델 (투구 단위, 던지기 직전 정보만).

검증 방법 (LG Aimers 9기 투구 제구 예측에서 쓴 방식을 우리 데이터에 맞게 다시 적용, 데이터·코드는 쓰지 않음):
- 시간 순서 폴드 둘. 고르기(SELECT): 2023~2024 학습 → 2025 평가. 모델·피처·축소 강도·보정은 여기서만 고른다.
  확인(CONF): 2023~2025 학습 → 2026 평가. 고른 조합을 한 번만 돌려 최종 성적으로 기록한다 (여기서 다시 고르지 않는다).
- 지표: Brier, Brier Skill Score(평가 시즌 평균을 상수로 예측했을 때 대비 개선, 0이면 상수와 같음), log loss, AUC.
- 후보 비교는 경기 단위로 다시 뽑는 paired bootstrap (같은 경기의 투구는 서로 닮아서 투구 단위로 뽑으면 신뢰도를 부풀린다).
- 보정: 학습 기간 마지막 구간(마지막 시즌 8월 이후)을 떼어 Platt(로지스틱) 보정을 맞추고, 보정 전후를 SELECT에서 비교.
- 2024년 ABS 도입으로 리그 존 비율이 48.7% → 44.2%로 바뀌었다. 리그의 '이번 시즌 지금까지' 비율을 기준값 피처로 둬서 따라간다.

두 가지 모델을 만든다.
- full: 상황 + 타자 이력 + 투수 이력. 예측 성능을 겨루는 모델.
- context: 상황 + 타자 이력 (투수 이력 없음). "이 상황이면 보통 투수는 이만큼 존에 넣는다"는 기대값.
  투수의 (실제 존 비율 - context 기대)를 제구 지표로 저장한다 (season_pitcher_zone, 학습에 안 쓴 시즌만).

    python train_pitch_zone.py            # SELECT 비교 → CONF 1회 → 시즌별 제구 지표 저장
"""
import json
import sys
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.compose import ColumnTransformer

import pitch_features as pf
from db import HERE, connect, require_tables

SEED = 7
SELECT = dict(train=(2023, 2024), eval=2025)
CONF = dict(train=(2023, 2024, 2025), eval=2026)
K_GRID = (30, 100, 300)          # 투수 이력 축소 강도 후보 (타자는 2배)
BOOT = 500
MIN_PITCHES = 300                # 제구 지표를 저장할 최소 투구 수
ARTIFACTS = HERE / "artifacts"


# ---------- 모델 ----------

def logistic(features):
    cat = [c for c in ("balls", "strikes", "outs_before") if c in features]
    num = [c for c in features if c not in cat]
    pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), cat), ("num", StandardScaler(), num)])
    return make_pipeline(pre, LogisticRegression(max_iter=500))


def gbm():
    # 약한 신호: 작은 학습률, 큰 잎 최소 표본으로 과적합을 막는다
    return HistGradientBoostingClassifier(learning_rate=0.05, max_iter=400, max_leaf_nodes=31, min_samples_leaf=400,
                                          l2_regularization=1.0, early_stopping=True, validation_fraction=0.1,
                                          n_iter_no_change=30, random_state=SEED)


def fit_predict(kind, features, train, evals, calibrate):
    """calibrate=True면 학습 마지막 시즌 8월 이후를 떼어 Platt 보정에 쓴다 (모델은 나머지로 학습)."""
    if calibrate:
        last = train.season.max()
        hold = (train.season == last) & (train.game_date.dt.month >= 8)
        fit_part, cal_part = train[~hold], train[hold]
    else:
        fit_part, cal_part = train, None
    model = logistic(features) if kind == "logistic" else gbm()
    model.fit(fit_part[features], fit_part.in_zone)
    p = model.predict_proba(evals[features])[:, 1]
    platt = None
    if calibrate:
        q = model.predict_proba(cal_part[features])[:, 1]
        platt = LogisticRegression(alpha=1e-6).fit(logit(q).reshape(-1, 1), cal_part.in_zone)
        p = platt.predict_proba(logit(p).reshape(-1, 1))[:, 1]
    return p, model, platt


def logit(p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


# ---------- 평가 ----------

def scores(y, p):
    base = brier_score_loss(y, np.full(len(y), y.mean()))
    bs = brier_score_loss(y, p)
    return {"brier": round(bs, 6), "bss": round(100000 * (1 - bs / base), 1), "log_loss": round(log_loss(y, p), 5),
            "auc": round(roc_auc_score(y, p), 4), "mean_pred": round(float(p.mean()), 4), "mean_true": round(float(y.mean()), 4)}


def paired_bootstrap(y, p_a, p_b, games, n=BOOT, seed=SEED):
    """경기 단위로 다시 뽑아 BSS(a) - BSS(b)의 분포. 반환: (평균 차, a가 나을 확률)."""
    df = pd.DataFrame({"g": games, "y": y, "ea": (y - p_a) ** 2, "eb": (y - p_b) ** 2})
    per = df.groupby("g").agg(n=("y", "size"), s=("y", "sum"), ea=("ea", "sum"), eb=("eb", "sum"))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(per), size=(n, len(per)))
    N, S, EA, EB = (per[c].to_numpy()[idx].sum(axis=1) for c in ("n", "s", "ea", "eb"))
    r = S / N
    base = r * (1 - r)
    diff = 100000 * (EB - EA) / N / base
    return round(float(diff.mean()), 1), round(float((diff > 0).mean()), 3)


def reliability(y, p, bins=10):
    """예측 구간별 평균 예측 vs 실제 (보정 확인용)."""
    q = pd.qcut(p, bins, duplicates="drop")
    t = pd.DataFrame({"p": p, "y": y}).groupby(q, observed=True).mean()
    return [[round(a, 3), round(b, 3)] for a, b in zip(t.p, t.y)]


# ---------- 실행 ----------

def split(df, fold):
    return df[df.season.isin(fold["train"])], df[df.season == fold["eval"]]


def select(conn):
    """SELECT 폴드에서 후보를 비교해 full과 context 각각의 조합을 고른다."""
    results, best = [], {}
    frames = {}
    for k in K_GRID:
        frames[k] = pf.build(conn, k_pitcher=k, k_batter=2 * k)
    df = frames[100]
    train, ev = split(df, SELECT)
    y, games = ev.in_zone.to_numpy(), ev.game_id.to_numpy()
    preds = {"constant (리그 이번 시즌 지금까지)": ev.league_zone_std.to_numpy()}
    sets = {"context": pf.CONTEXT + pf.BATTER, "full": pf.CONTEXT + pf.BATTER + pf.PITCHER}
    for name, feats in sets.items():
        for kind in ("logistic", "gbm"):
            for cal in (False, True):
                key = f"{name}/{kind}/k100{'/platt' if cal else ''}"
                preds[key] = fit_predict(kind, feats, train, ev, cal)[0]
                print(f"  {key:32} {scores(y, preds[key])}", flush=True)
    # 축소 강도: full gbm에서만 비교 (가장 강한 조합 기준)
    for k in K_GRID:
        if k == 100:
            continue
        tr_k, ev_k = split(frames[k], SELECT)
        key = f"full/gbm/k{k}"
        preds[key] = fit_predict("gbm", sets["full"], tr_k, ev_k, False)[0]
        print(f"  {key:32} {scores(y, preds[key])}", flush=True)

    for key, p in preds.items():
        results.append({"candidate": key, **scores(y, p)})
    table = pd.DataFrame(results).sort_values("brier")
    for group in ("context", "full"):
        rows = table[table.candidate.str.startswith(group)]
        top = rows.iloc[0].candidate
        runner = rows.iloc[1].candidate
        diff, prob = paired_bootstrap(y, preds[top], preds[runner], games)
        best[group] = {"candidate": top, "vs": runner, "bss_diff": diff, "p_better": prob}
    # full이 context보다 나은지 (투수 이력이 쓸모 있는지)
    diff, prob = paired_bootstrap(y, preds[best["full"]["candidate"]], preds[best["context"]["candidate"]], games)
    best["full_vs_context"] = {"bss_diff": diff, "p_better": prob}
    return table, best, frames


def parse(candidate):
    name, kind, k, *rest = candidate.split("/")
    return name, kind, int(k[1:]), bool(rest)


def confirm(frames, choice):
    """고른 조합을 CONF(2026)에서 한 번만 평가."""
    out, preds = {}, {}
    ev_any = None
    for group in ("context", "full"):
        name, kind, k, cal = parse(choice[group]["candidate"])
        feats = pf.CONTEXT + pf.BATTER + (pf.PITCHER if name == "full" else [])
        train, ev = split(frames[k], CONF)
        preds[group] = fit_predict(kind, feats, train, ev, cal)[0]
        ev_any = ev
        out[group] = {**scores(ev.in_zone.to_numpy(), preds[group]), "recipe": choice[group]["candidate"],
                      "reliability": reliability(ev.in_zone.to_numpy(), preds[group])}
    y, games = ev_any.in_zone.to_numpy(), ev_any.game_id.to_numpy()
    out["constant"] = scores(y, ev_any.league_zone_std.to_numpy())
    out["full_vs_context"] = dict(zip(("bss_diff", "p_better"), paired_bootstrap(y, preds["full"], preds["context"], games)))
    out["full_vs_constant"] = dict(zip(("bss_diff", "p_better"),
                                       paired_bootstrap(y, preds["full"], ev_any.league_zone_std.to_numpy(), games)))
    return out


def pitcher_zone(frames, choice):
    """시즌 t마다 t-1까지로 학습한 context 모델로 t를 예측 → 투수별 실제 - 기대 (학습에 안 쓴 시즌만)."""
    name, kind, k, cal = parse(choice["context"]["candidate"])
    feats = pf.CONTEXT + pf.BATTER
    df = frames[k]
    rows = []
    for season in sorted(df.season.unique())[1:]:
        train, ev = df[df.season < season], df[df.season == season].copy()
        ev["expected"] = fit_predict(kind, feats, train, ev, cal)[0]
        # 시즌 전체 기대 평균이 실제 평균과 어긋난 만큼(앞 시즌으로만 학습해 생기는 수준 차, 0.2~0.7%p)을 빼서
        # "그 시즌 리그 평균 투수 대비"가 되게 맞춘다. 순위는 바뀌지 않는다.
        offset = ev.in_zone.mean() - ev.expected.mean()
        ev["expected"] += offset
        g = ev.groupby("pitcher_id").agg(pitches=("in_zone", "size"), actual=("in_zone", "mean"),
                                        expected=("expected", "mean"))
        g = g[g.pitches >= MIN_PITCHES].reset_index()
        g["season"] = season
        rows.append(g)
        print(f"  {season}: 투수 {len(g)}명 (학습 {train.season.min()}~{train.season.max()}, 수준 보정 {offset * 100:+.2f}%p)",
              flush=True)
    return pd.concat(rows, ignore_index=True)


def save(conn, select_table, choice, conf, zone):
    from predictions import save_model_version, version_of, insert_many
    params = {"select_fold": SELECT, "conf_fold": CONF, "choice": choice, "k_grid": K_GRID,
              "features": {"context": pf.CONTEXT + pf.BATTER, "pitcher": pf.PITCHER},
              "method": "LG Aimers 9기 투구 제구 예측의 검증 방법 참고 (데이터·코드 미사용)"}
    metrics = {"select": select_table.to_dict("records"), "conf_2026": conf}
    payload = json.dumps([params, metrics], sort_keys=True, default=str).encode()
    try:
        mid = save_model_version(conn, "pitch_zone", "PITCH", version_of(payload), params, metrics)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM season_pitcher_zone")
        insert_many(conn, "INSERT INTO season_pitcher_zone VALUES (%s, %s, %s, %s, %s, %s)",
                    [(int(r.season), int(r.pitcher_id), int(r.pitches), float(r.actual), float(r.expected), mid)
                     for r in zone.itertuples()])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return mid


def main():
    conn = connect()
    require_tables(conn, "pitches", "plate_appearances", "model_versions", "season_pitcher_zone")
    t = datetime.now()
    print("1) SELECT: 2023~2024 학습 → 2025 평가", flush=True)
    table, choice, frames = select(conn)
    print(json.dumps(choice, ensure_ascii=False, indent=1))
    print("2) CONF: 2023~2025 학습 → 2026 평가 (한 번만)", flush=True)
    conf = confirm(frames, choice)
    print(json.dumps({k: v for k, v in conf.items() if k not in ("context", "full")}, ensure_ascii=False))
    for g in ("context", "full"):
        print(f"  {g}: {({k: v for k, v in conf[g].items() if k != 'reliability'})}")
    print("3) 시즌별 투수 제구 지표 (학습에 안 쓴 시즌만)", flush=True)
    zone = pitcher_zone(frames, choice)
    mid = save(conn, table, choice, conf, zone)
    ARTIFACTS.mkdir(exist_ok=True)
    (ARTIFACTS / "pitch_zone_metrics.json").write_text(
        json.dumps({"select": table.to_dict("records"), "choice": choice, "conf_2026": conf}, ensure_ascii=False,
                   indent=1, default=str), encoding="utf-8")
    print(f"저장: 모델 {mid}, 투수-시즌 {len(zone)}행 ({(datetime.now() - t).total_seconds():.0f}초)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

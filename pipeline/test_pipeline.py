"""pytest. DB 테스트는 별도의 kbodatalab_test DB를 만들어 쓰고 지운다 (.env의 root 비밀번호 사용)."""
import numpy as np
import pandas as pd
import pytest

import build_core
import load_pitches as lp
from db import apply_migrations, connect, load_env, parse_jdbc_url
from train_win_prob import add_label
from win_prob_model import FEATURES, MarkovWinProb, candidates

SEASON = 2023


@pytest.fixture(scope="module")
def sample():
    df = pd.read_parquet(lp.fetch(SEASON))
    return df[df.game_pk.isin(df.game_pk.unique()[:3])]


@pytest.fixture()
def conn():
    root = dict(user="root", password=load_env()["DB_ROOT_PASSWORD"])
    admin = connect(**root)
    with admin.cursor() as cur:
        cur.execute("DROP DATABASE IF EXISTS kbodatalab_test")
        cur.execute("CREATE DATABASE kbodatalab_test")
    c = connect(**root, database="kbodatalab_test")
    apply_migrations(c)
    yield c
    c.close()
    with admin.cursor() as cur:
        cur.execute("DROP DATABASE kbodatalab_test")
    admin.close()


def count(conn, table="raw_pitches"):
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        return cur.fetchone()[0]


def test_jdbc_url():
    assert parse_jdbc_url("jdbc:mysql://127.0.0.1:3307/kbodatalab?a=b") == ("127.0.0.1", 3307, "kbodatalab")
    with pytest.raises(ValueError):
        parse_jdbc_url("postgres://x")


def test_null_변환():
    assert lp.to_rows(pd.DataFrame({"a": [1.5, np.nan], "b": ["x", None]})) == [(1.5, "x"), (None, None)]


def test_두번_적재해도_결과가_같고_값이_보존된다(conn, sample):
    for _ in range(2):
        lp.replace_season(conn, SEASON, sample, expected_games=3)
    assert count(conn) == len(sample)
    with conn.cursor() as cur:
        cur.execute("SELECT SUM(plate_x), COUNT(on_1b), SUM(runs_scored) FROM raw_pitches")
        plate_x, on_1b, runs = cur.fetchone()
    assert plate_x == pytest.approx(sample.plate_x.sum())
    assert (on_1b, int(runs)) == (sample.on_1b.notna().sum(), sample.runs_scored.sum())


@pytest.mark.parametrize("breakage", ["타석 누락", "중복 행", "경기 누락"])
def test_잘못된_데이터는_거부하고_이전_데이터를_지킨다(conn, sample, breakage):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    if breakage == "타석 누락":
        scoring = sample[sample.runs_scored > 0].iloc[0]
        bad = sample[~((sample.game_pk == scoring.game_pk) & (sample.at_bat_number == scoring.at_bat_number))]
    elif breakage == "중복 행":
        bad = pd.concat([sample, sample.tail(1)])
    else:
        bad = sample[sample.game_pk != sample.game_pk.iloc[0]]
    with pytest.raises(Exception):
        lp.replace_season(conn, SEASON, bad, expected_games=3)
    assert count(conn) == len(sample)


def test_실패도_이력에_남고_다음_실행에서_다시_시도한다(conn, monkeypatch):
    def broken(season):
        raise OSError("네트워크 오류")
    monkeypatch.setattr(lp, "fetch", broken)
    assert lp.run(conn, SEASON) is False
    with conn.cursor() as cur:
        cur.execute("SELECT status, error FROM ingest_runs WHERE job = 'load_raw'")
        assert cur.fetchall() == (("FAILED", "OSError: 네트워크 오류"),)
    assert not lp.already_loaded(conn, SEASON)


def test_라벨은_마지막_타석_기준이고_무승부는_빠진다():
    pa = pd.DataFrame({"game_pk": ["a", "a", "a", "b", "c"], "at_bat_number": [2, 1, 3, 1, 1],
                       "inning": 1, "is_bottom": [0, 0, 1, 0, 0], "runs_scored": [2, 1, 4, 0, 2],
                       "final_diff": [1, 1, 1, 0, -2]})
    assert add_label(pa)[["game_pk", "home_win", "runs_rest"]].values.tolist() == [
        ["a", 1, 3], ["a", 1, 2], ["a", 1, 4], ["c", 0, 2]]


def test_모델은_점수차가_커질수록_홈승률이_높다():
    rng = np.random.default_rng(0)
    x = pd.DataFrame({f: rng.integers(0, 2, 4000) for f in FEATURES}).assign(
        inning=rng.integers(1, 10, 4000), outs=rng.integers(0, 3, 4000), score_diff=rng.integers(-5, 6, 4000), runs_rest=rng.integers(0, 3, 4000))
    y = (x.score_diff + rng.normal(0, 2, 4000) > 0).astype(int)
    grid = pd.DataFrame([[7, 0, 0, 0, 0, 0, d] for d in range(-5, 6)], columns=FEATURES)
    for name, model in candidates():
        p = model.fit(x, y).predict_proba(grid)[:, 1]
        assert (np.diff(p) >= -1e-9).all(), name


def test_마르코프_모델이_경기_종료_규칙을_지킨다():
    # 모든 상황에서 득점이 0 또는 1 (반반)인 가상의 리그
    states = pd.DataFrame([(1, h, o, a, b, c, 0, r) for h in (0, 1) for o in range(3) for a in (0, 1)
                           for b in (0, 1) for c in (0, 1) for r in (0, 1)], columns=[*FEATURES, "runs_rest"])
    m = MarkovWinProb(max_inning=9).fit(states)

    def p(*x):
        return m.predict_proba(pd.DataFrame([x], columns=FEATURES))[0, 1]
    assert p(9, 1, 0, 0, 0, 0, 0) == pytest.approx(0.999)  # 동점 9회말: 0점이면 무승부라 승패가 나면 홈 승
    assert p(9, 1, 0, 0, 0, 0, -1) == pytest.approx(0.001)  # 1점 뒤진 9회말: 최대 동점
    assert p(9, 0, 0, 0, 0, 0, 1) == pytest.approx(0.999)  # 1점 앞선 9회초: 동점이 돼도 홈은 지지 않음
    assert p(1, 0, 0, 0, 0, 0, 0) == pytest.approx(0.5)  # 초/말 득점력이 같으면 반반


def query(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


def test_핵심_테이블_변환은_원본과_맞고_다시_해도_경기_id가_같다(conn, sample):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    ids = query(conn, "SELECT id, source_game_id FROM games ORDER BY id")
    assert build_core.run(SEASON, conn)
    assert query(conn, "SELECT id, source_game_id FROM games ORDER BY id") == ids
    assert count(conn, "games") == 3
    assert count(conn, "plate_appearances") == sample.groupby(["game_pk", "at_bat_number"]).ngroups
    assert count(conn, "pitches") == (sample.pitch_number > 0).sum()
    # 동명이인이 있어도 선수 코드 기준으로 하나씩
    assert count(conn, "people") == len(set(sample.batter) | set(sample.pitcher)
                                         | set(sample.filter(like="on_").stack().dropna()))


def test_변환_검증에_실패하면_롤백하고_실패를_기록한다(conn, sample):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    # 모르는 구단 코드가 들어오면 경기가 빠지므로 경기 수 검증이 실패해야 한다
    broken = sample.assign(home_team=sample.home_team.where(sample.game_pk != sample.game_pk.iloc[0], "XX"))
    lp.replace_season(conn, SEASON, broken, expected_games=3)
    assert not build_core.run(SEASON, conn)
    assert count(conn, "games") == 3
    assert query(conn, "SELECT status FROM ingest_runs WHERE job = 'build_core' ORDER BY id DESC LIMIT 1") == (("FAILED",),)


def test_조회_인덱스를_써도_안_써도_결과가_같다(conn, sample):
    import bench_queries as bq
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    (pitcher,), = query(conn, "SELECT pitcher_id FROM pitches GROUP BY pitcher_id ORDER BY COUNT(*) DESC, 1 LIMIT 1")
    (batter, vs), = query(conn, "SELECT batter_id, pitcher_id FROM plate_appearances GROUP BY 1, 2 "
                                "ORDER BY COUNT(*) DESC, 1, 2 LIMIT 1")
    (day,), = query(conn, "SELECT MIN(game_date) FROM games")
    params = dict(pitcher=pitcher, batter=batter, season=SEASON, date=day)
    with conn.cursor() as cur:
        for name, (sql, _) in bq.QUERIES.items():
            if name.startswith("타자-투수"):
                p = dict(batter=batter, pitcher=vs)
            else:
                p = params
            # 작은 테스트 데이터에서는 옵티마이저가 인덱스를 안 쓸 수 있어서 두 계획을 모두 강제한다.
            forced = sql
            for table, index in bq.V4_INDEXES.items():
                forced = forced.replace(table, f"{table} FORCE INDEX ({index})")
            cur.execute(forced, p)
            with_index = cur.fetchall()
            cur.execute(bq.without_v4(sql), p)
            assert cur.fetchall() == with_index, name
            assert with_index, f"{name}: 비교할 결과가 비어 있음"


# ---- 데이터셋 버전 관리와 증분 처리 ----
import dataset
import update_dataset

LOCK = {"repo": "r/d", "revision": "a" * 40, "schema_oid": "s1", "seasons": {2025: "h25", 2026: "h26"}}


def fake_hub(revision, files, schema="s1"):
    """Hugging Face API 응답을 흉내 낸다 (네트워크 없이)."""
    def get(url):
        if url.endswith("/v0"):
            return [{"path": f"v0/kbo_pbp_{s}.parquet", "lfs": {"oid": h}} for s, h in files.items()] + \
                   [{"path": "v0/schema.yaml", "oid": schema}]
        return {"sha": revision}
    return get


@pytest.fixture()
def lock_file(tmp_path, monkeypatch):
    path = tmp_path / "dataset.lock.json"
    dataset.save_lock(LOCK, path)
    monkeypatch.setattr(update_dataset, "load_lock", lambda: dataset.load_lock(path))
    monkeypatch.setattr(update_dataset, "save_lock", lambda lock: dataset.save_lock(lock, path))
    return path


def test_lock은_시즌별로_추가_변경_삭제를_구분한다():
    d = dataset.diff(LOCK, {2025: "h25", 2026: "new", 2027: "h27"}, "s1")
    assert (d["added"], d["changed"], d["removed"], d["schema_changed"]) == ([2027], [2026], [], False)
    assert dataset.diff(LOCK, {2026: "h26"}, "s2")["removed"] == [2025]
    assert dataset.diff({**LOCK, "schema_oid": None}, LOCK["seasons"], "s2")["schema_changed"] is False


def test_새_버전은_확인만_하고_apply일_때만_lock을_바꾼다(lock_file):
    hub = fake_hub("b" * 40, {2025: "h25", 2026: "new"})
    assert update_dataset.main([], get=hub) == update_dataset.NEW_VERSION
    assert dataset.load_lock(lock_file)["seasons"][2026] == "h26"
    assert update_dataset.main(["--apply"], get=hub) == 0
    lock = dataset.load_lock(lock_file)
    assert (lock["revision"], lock["seasons"]) == ("b" * 40, {2025: "h25", 2026: "new"})
    assert update_dataset.main([], get=hub) == 0  # 이제 최신


def test_시즌이_사라지거나_스키마가_바뀌면_lock을_바꾸지_않는다(lock_file):
    before = lock_file.read_text(encoding="utf-8")
    assert update_dataset.main(["--apply"], get=fake_hub("b" * 40, {2026: "h26"})) == 1
    assert update_dataset.main(["--apply"], get=fake_hub("b" * 40, LOCK["seasons"], schema="s2")) == 1
    assert lock_file.read_text(encoding="utf-8") == before


def test_받아_둔_파일이_lock과_다르면_다시_받는다(tmp_path, monkeypatch):
    import hashlib
    body = b"new-file"
    monkeypatch.setattr(lp, "HERE", tmp_path)
    monkeypatch.setattr(lp, "SHA256", {2026: hashlib.sha256(body).hexdigest()})
    calls = []
    monkeypatch.setattr(lp, "download", lambda s, p: (calls.append(s), p.write_bytes(body)))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "kbo_pbp_2026.parquet").write_bytes(b"old-file")
    assert lp.fetch(2026).read_bytes() == body and calls == [2026]
    lp.fetch(2026)
    assert calls == [2026]  # 해시가 맞으면 다시 받지 않는다
    monkeypatch.setattr(lp, "download", lambda s, p: p.write_bytes(b"corrupt"))
    monkeypatch.setattr(lp, "SHA256", {2026: "0" * 64})
    with pytest.raises(ValueError, match="해시 불일치"):
        lp.fetch(2026)


def test_원본이_그대로면_변환을_건너뛰고_다시_적재하면_변환한다(conn):
    now = pd.Timestamp.now().to_pydatetime()
    assert not build_core.up_to_date(conn, SEASON)          # 변환한 적 없음
    lp.record(conn, SEASON, "SUCCESS", now, rows=1)
    assert not build_core.up_to_date(conn, SEASON)          # 적재만 됨
    build_core.record(conn, SEASON, "SUCCESS", now, rows=1)
    assert build_core.up_to_date(conn, SEASON)              # 적재 뒤에 변환됨
    build_core.record(conn, SEASON, "FAILED", now, error="x")
    assert build_core.up_to_date(conn, SEASON)              # 실패한 시도는 성공 기록을 지우지 않는다
    lp.record(conn, SEASON, "SUCCESS", now, rows=1)
    assert not build_core.up_to_date(conn, SEASON)          # 새로 적재됨
    assert not build_core.up_to_date(conn, SEASON + 1)      # 다른 시즌과 섞이지 않는다


# ---- 집계 계층 ----
import build_aggregates


def build_all(conn, sample):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    return build_aggregates.run(SEASON, conn)


def test_집계는_원본과_맞고_다시_해도_같다(conn, sample):
    assert build_all(conn, sample)
    snapshot = {t: query(conn, f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in build_aggregates.TABLES}
    assert all(snapshot.values())
    assert build_aggregates.run(SEASON, conn)
    assert {t: query(conn, f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in build_aggregates.TABLES} == snapshot
    # 투구 수는 원본 투구 행과 같아야 한다
    assert int(query(conn, "SELECT SUM(pitches) FROM season_pitching")[0][0]) == (sample.pitch_number > 0).sum()
    # 타자 합계 홈런 = 원본 홈런 타석 수
    hr = sample[sample.events == "home_run"].groupby(["game_pk", "at_bat_number"]).ngroups
    assert int(query(conn, "SELECT SUM(hr) FROM season_batting")[0][0]) == hr


def test_득점_기대값은_3아웃으로_끝난_이닝만_쓴다(conn, sample):
    assert build_all(conn, sample)
    complete = (sample.groupby(["game_pk", "inning", "inning_topbot"]).post_outs.max() == 3)
    pas = sample.groupby(["game_pk", "inning", "inning_topbot"]).at_bat_number.nunique()
    assert int(query(conn, "SELECT SUM(pa_count) FROM run_expectancy")[0][0]) == pas[complete].sum()
    assert query(conn, "SELECT MAX(outs) FROM run_expectancy")[0][0] <= 2


def test_핵심_테이블이_어긋나면_집계를_롤백하고_실패를_기록한다(conn, sample):
    assert build_all(conn, sample)
    before = query(conn, "SELECT * FROM season_batting ORDER BY batter_id")
    with conn.cursor() as cur:  # 홈런 하나를 단타로 바꿔 원본과 어긋나게 한다
        cur.execute("UPDATE plate_appearances SET event_code = 'single' WHERE event_code = 'home_run' LIMIT 1")
    conn.commit()
    assert not build_aggregates.run(SEASON, conn)
    assert query(conn, "SELECT * FROM season_batting ORDER BY batter_id") == before
    status, error = query(conn, "SELECT status, error FROM ingest_runs WHERE job = 'build_aggregates' "
                                "ORDER BY id DESC LIMIT 1")[0]
    assert status == "FAILED" and "타자별 타격 기록" in error


def test_집계는_변환이_새로_되면_다시_한다(conn):
    now = pd.Timestamp.now().to_pydatetime()
    build_core.record(conn, SEASON, "SUCCESS", now, rows=1)
    assert not build_core.up_to_date(conn, SEASON, "build_aggregates", "build_core")
    build_aggregates.record(conn, SEASON, "SUCCESS", now, rows=1)
    assert build_core.up_to_date(conn, SEASON, "build_aggregates", "build_core")
    build_core.record(conn, SEASON, "SUCCESS", now, rows=1)
    assert not build_core.up_to_date(conn, SEASON, "build_aggregates", "build_core")


def test_타석_결과_없이_투구만_한_투수도_투구_수가_남는다(conn, sample):
    # 투구가 2개 이상인 타석의 첫 투구를 다른 투수가 던진 것으로 바꾼다 (타석 도중 교체).
    # 타석의 투수는 마지막 투구의 투수이므로 RELIEF1은 타석 기록 없이 투구 1개만 남는다.
    pitched = sample[sample.pitch_number > 0]
    pa = pitched.groupby(["game_pk", "at_bat_number"]).pitch_number.transform("count")
    first = pitched[(pa >= 2) & (pitched.pitch_number == 1)].iloc[0]
    swapped = sample.copy()
    swapped.loc[first.name, "pitcher"] = "RELIEF1"
    assert build_all(conn, swapped)
    assert query(conn, "SELECT s.bf, s.pitches FROM season_pitching s JOIN people p ON p.id = s.pitcher_id "
                       "WHERE p.source_id = 'RELIEF1'") == ((0, 1),)


# ---- 예측 (경기 전 Elo, 경기 중 타석별) ----
import predictions as pr


def games_frame(rows):
    """(날짜, 홈, 원정, 홈 점수, 원정 점수) → elo 입력 형식."""
    return pd.DataFrame([dict(id=i + 1, season=int(d[:4]), game_date=pd.Timestamp(d).date(), home_team_id=h,
                              away_team_id=a, home_score=hs, away_score=as_)
                         for i, (d, h, a, hs, as_) in enumerate(rows)])


def test_elo는_그날_이전_결과만_쓴다():
    rows = [("2025-04-01", 1, 2, 5, 0), ("2025-04-02", 1, 2, 3, 1), ("2025-04-02", 2, 1, 2, 1),
            ("2025-04-03", 1, 2, 1, 0)]
    base = pr.elo(games_frame(rows), k=10, home_adv=0, carry=1)
    flipped = rows.copy()
    flipped[1] = ("2025-04-02", 1, 2, 0, 9)  # 4/2 첫 경기 결과를 뒤집는다
    other = pr.elo(games_frame(flipped), k=10, home_adv=0, carry=1)
    # 같은 날(더블헤더 포함)과 그 이전 예측은 그대로, 다음 날부터만 달라진다
    assert other.home_win_prob[:3].tolist() == base.home_win_prob[:3].tolist()
    assert other.home_win_prob[3] < base.home_win_prob[3]
    assert base.home_win_prob[0] == pytest.approx(0.5)


def test_elo_홈_이점과_시즌_사이_평균_회귀():
    g = pr.elo(games_frame([("2024-09-01", 1, 2, 9, 0), ("2025-04-01", 1, 2, 1, 0)]), k=40, home_adv=35, carry=0.5)
    assert g.home_win_prob[0] == pytest.approx(1 / (1 + 10 ** (-35 / 400)))
    after = 1500 + 40 * (1 - g.home_win_prob[0])          # 첫 경기 뒤 홈팀 점수
    assert g.home_rating[1] == pytest.approx(1500 + 0.5 * (after - 1500))  # 새 시즌에 절반만 남는다
    assert g.home_rating[1] + g.away_rating[1] == pytest.approx(3000)       # 점수 총합은 보존


def test_시즌_승률_기준은_시즌마다_새로_센다():
    rows = [("2024-09-01", 1, 2, 9, 0)] * 5 + [("2025-04-01", 1, 2, 1, 0)]
    p = pr.season_record_baseline(games_frame(rows), home_rate=0.5)
    assert p[0] == pytest.approx(0.5) and p[5] == pytest.approx(0.5)


class ConstantModel:
    """타석 수만큼 같은 확률을 내는 가짜 모델 (경기 중 예측 저장 테스트용)."""
    def predict_proba(self, x):
        return np.column_stack([np.full(len(x), 0.4), np.full(len(x), 0.6)])


def test_예측_저장은_다시_해도_같고_모델_버전별로_남는다(conn, sample, tmp_path):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    params = dict(k=4, home_adv=10, carry=0.67)
    for _ in range(2):
        pr.run_pregame(conn, params=params)
    assert query(conn, "SELECT COUNT(*) FROM model_versions WHERE name = 'elo'") == ((1,),)
    assert query(conn, "SELECT COUNT(*) FROM game_predictions") == ((3,),)
    pr.run_pregame(conn, params={**params, "k": 6})  # 다른 설정은 다른 버전으로 따로 남는다
    assert query(conn, "SELECT COUNT(*) FROM game_predictions") == ((6,),)

    artifact = tmp_path / "win_prob.joblib"
    import joblib
    joblib.dump({"model": ConstantModel(), "features": FEATURES}, artifact)
    for _ in range(2):
        pr.run_ingame(conn, artifact)
    n_pa = sample.groupby(["game_pk", "at_bat_number"]).ngroups
    assert query(conn, "SELECT COUNT(*), MIN(home_win_prob), MAX(home_win_prob) FROM pa_win_probs") == \
        ((n_pa, 0.6, 0.6),)


def test_저장값_검증은_빠진_예측과_다른_지표를_잡는다(conn, sample, tmp_path):
    import joblib
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    pr.run_pregame(conn, params=dict(k=4, home_adv=10, carry=0.67))
    artifact = tmp_path / "win_prob.joblib"
    joblib.dump({"model": ConstantModel(), "features": FEATURES}, artifact)
    mid, _ = pr.run_ingame(conn, artifact)
    assert pr.run_wpa(conn, mid) > 0
    assert pr.verify_stored(conn) == []
    with conn.cursor() as cur:  # WPA 합계가 틀어진 상황 (타자 + 투수 ≠ 0)
        cur.execute("UPDATE season_wpa SET wpa = wpa + 0.1 WHERE role = 'BATTER' LIMIT 1")
    conn.commit()
    assert [p for p in pr.verify_stored(conn) if "0이어야 함" in p]
    pr.run_wpa(conn, mid)
    with conn.cursor() as cur:  # 저장 중 한 행이 빠진 상황
        cur.execute("DELETE FROM pa_win_probs LIMIT 1")
    conn.commit()
    problems = pr.verify_stored(conn)
    assert problems[0] == "승리 확률이 없는 타석 1개"
    assert any("WPA 2023 BATTER" in p for p in problems)   # WPA도 다시 만들어야 맞음
    # 반올림 저장 때처럼 기록과 다시 계산한 값이 어긋나면 잡는다 (0.0009 차이)
    problems = []
    pr.compare(problems, "경기 중 2026", {"log_loss": 0.4646}, {"log_loss": 0.4655})
    assert problems and "log_loss" in problems[0]
    pr.compare(problems := [], "경기 중 2026", {"log_loss": 0.46459}, {"log_loss": 0.4646})
    assert problems == []


# ---- 승리 확률 모델 성질 검사 ----
from win_prob_model import property_checks, violations


class LeadModel:
    """점수 차와 공격팀 주자·아웃만 보는 단순 모델. sign_outs=-1이면 아웃이 늘수록 공격팀이 유리한 잘못된 모델."""
    def __init__(self, sign_outs=1):
        self.sign_outs = sign_outs

    def predict_proba(self, x):
        sign = np.where(x.is_bottom == 1, 1, -1)
        z = 0.5 * x.score_diff * (1 + x.inning / 9) + sign * (0.1 * (x.on1 + x.on2 + x.on3) - self.sign_outs * 0.1 * x.outs)
        p = 1 / (1 + np.exp(-z))
        return np.column_stack([1 - p, p])


def test_성질_검사는_상식을_어기는_모델을_잡는다():
    good, _ = property_checks(LeadModel())
    assert violations(good) == 0
    bad, _ = property_checks(LeadModel(sign_outs=-1))
    assert bad["아웃↑ → 공격팀 불리"]["위반"] == bad["아웃↑ → 공격팀 불리"]["비교"]
    assert bad["점수 차↑ → 홈 승률↑"]["위반"] == 0


def test_보정_기울기는_확률_크기가_맞으면_1_신중하면_1보다_크다():
    from validate_models import calibration_slope
    rng = np.random.default_rng(0)
    z = rng.normal(0, 1, 20000)
    y = (rng.random(20000) < 1 / (1 + np.exp(-z))).astype(float)
    assert abs(calibration_slope(y, 1 / (1 + np.exp(-z))) - 1) < 0.1
    assert calibration_slope(y, 1 / (1 + np.exp(-z / 2))) > 1.8   # 확률을 반으로 줄인(신중한) 예측


# ---- 경기 전 피처 (선발 투수) ----
import pregame_features as pf


def test_이전_기록은_그날_경기를_빼고_센다():
    rows = pd.DataFrame({"pitcher": ["a", "a", "a", "a"],
                         "game_date": pd.to_datetime(["2025-04-01", "2025-04-01", "2025-04-03", "2025-04-05"]),
                         "k": [1, 1, 0, 1]})
    prior = pf.prior_totals(rows, "pitcher", ["k"]).k
    assert prior.tolist() == [0, 2, 2]   # 4/1 경기 전 0, 4/3 전 2 (4/1 두 경기), 4/5 전 2


def test_선발은_각_팀_1회_첫_타석_투수이고_첫_등판은_이전_기록이_없다(conn, sample):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    st = pf.starter_table(pf.load_pa(conn))
    assert len(st) == 3
    first = sample.sort_values(["game_pk", "at_bat_number", "pitch_number"]).groupby(["game_pk", "inning_topbot"]).pitcher.first()
    expected_home = set(first.xs("top", level=1))
    assert set(st.home_pitcher) == expected_home
    assert (st.home_prior_pa >= 0).all() and (st[["home_fip", "away_fip"]].notna()).all().all()


def test_선발_모델은_학습할_경기가_모자라면_만들지_않는다(conn, sample):
    lp.replace_season(conn, SEASON, sample, expected_games=3)
    build_core.refresh_people(conn)
    assert build_core.run(SEASON, conn)
    mid, _ = pr.run_pregame_sp(conn, pr.load_games(conn), dict(k=4, home_adv=10, carry=0.67))
    assert mid is None
    assert query(conn, "SELECT COUNT(*) FROM game_starters") == ((0,),)


import time
from datetime import datetime

import orchestrate as orc


def fake(name, code="", **kw):
    return orc.Step(name, ["-c", code or "print('ok')"], **kw)


def steps_of(conn, run_id):
    return orc.query(conn, "SELECT step, status, attempts FROM pipeline_step_runs WHERE run_id = %s ORDER BY seq",
                 (run_id,))


def test_실행기는_실패한_단계_뒤를_실행하지_않고_이력에_남긴다(conn, tmp_path):
    steps = [fake("a"), fake("b", "import sys; sys.exit(3)"), fake("c")]
    run_id, ok = orc.run(conn, steps, log_root=tmp_path)
    assert not ok
    assert steps_of(conn, run_id) == (("a", "SUCCESS", 1), ("b", "FAILED", 1), ("c", "NOT_RUN", 0))
    assert orc.query(conn, "SELECT status, error FROM pipeline_runs WHERE id = %s", (run_id,)) == (("FAILED", "b 실패"),)
    assert (tmp_path / next(p.name for p in tmp_path.iterdir()) / "01-a.log").read_text(encoding="utf-8").count("ok")


def test_실행기는_재시도하고_성공으로_보는_종료_코드를_따른다(conn, tmp_path):
    mark = (tmp_path / "mark").as_posix()
    flaky = f"import os, sys; os.path.exists({mark!r}) or (open({mark!r}, 'w').close(), sys.exit(1))"
    steps = [fake("flaky", flaky, retries=2), fake("new_version", "import sys; sys.exit(10)", ok_codes={0: None, 10: "새 버전"})]
    run_id, ok = orc.run(conn, steps, log_root=tmp_path, executor=lambda s, p: orc.execute_with_retry(s, p, delay=0))
    assert ok
    assert steps_of(conn, run_id) == (("flaky", "SUCCESS", 2), ("new_version", "SUCCESS", 1))


def test_실행기는_앞_단계가_새로_처리한_게_없으면_학습_단계를_건너뛴다(conn, tmp_path):
    model = lambda: [fake("model", incremental=True)]
    first, _ = orc.run(conn, model(), log_root=tmp_path)
    second, _ = orc.run(conn, model(), log_root=tmp_path)
    time.sleep(0.01)
    with conn.cursor() as cur:   # 변환이 새로 성공했다
        now = datetime.now()   # 실제 스크립트처럼 Python 시계로 기록한다
        cur.execute("INSERT INTO ingest_runs (job, season, revision, status, started_at, finished_at) "
                    "VALUES ('build_core', 2023, 'x', 'SUCCESS', %s, %s)", (now, now))
    conn.commit()
    third, _ = orc.run(conn, model(), log_root=tmp_path)
    forced, _ = orc.run(conn, model(), log_root=tmp_path, force=True)
    assert [steps_of(conn, r)[0][1] for r in (first, second, third, forced)] == ["SUCCESS", "SKIPPED", "SUCCESS", "SUCCESS"]


def test_실행기는_겹쳐_실행하지_않고_죽은_실행을_실패로_정리한다(conn, tmp_path):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO pipeline_runs (runner, trigger_by, status, started_at) "
                    "VALUES ('orchestrate', 'manual', 'RUNNING', NOW(3))")
    conn.commit()
    root = dict(user="root", password=load_env()["DB_ROOT_PASSWORD"])
    other = connect(**root, database="kbodatalab_test")
    try:
        assert orc.query(other, "SELECT GET_LOCK(%s, 0)", (orc.lock_name(other),)) == ((1,),)
        assert orc.run(conn, [fake("a")], log_root=tmp_path) == (None, False)
    finally:
        other.close()   # 연결이 끊기면 잠금도 풀린다
    run_id, ok = orc.run(conn, [fake("a")], log_root=tmp_path)
    assert ok
    assert orc.query(conn, "SELECT status FROM pipeline_runs ORDER BY id") == (("FAILED",), ("SUCCESS",))


def test_주간_따라잡기는_이번_주_월요일_6시_이후_성공한_예약_실행만_센다(conn):
    assert orc.week_start(datetime(2026, 12, 28, 5, 59)) == datetime(2026, 12, 21, 6, 0)   # 월요일 6시 전
    assert orc.week_start(datetime(2026, 12, 28, 6, 0)) == datetime(2026, 12, 28, 6, 0)
    assert orc.week_start(datetime(2027, 1, 2, 23, 0)) == datetime(2026, 12, 28, 6, 0)    # 토요일
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO pipeline_runs (runner, trigger_by, status, started_at) VALUES (%s, %s, %s, %s)",
                        [("orchestrate", "schedule", "FAILED", "2026-12-28 06:00:01"),
                         ("orchestrate", "manual", "SUCCESS", "2026-12-28 09:00:00"),
                         ("orchestrate", "schedule", "SUCCESS", "2026-12-25 06:00:00")])
    conn.commit()
    assert not orc.done_this_week(conn, datetime(2026, 12, 29, 9, 0))   # 실패·수동 실행은 안 셈 → 로그인 때 다시
    assert orc.done_this_week(conn, datetime(2026, 12, 27, 9, 0))       # 지난주(12/21 기준) 예약 성공 있음


def test_진행_중인_최근_시즌은_720경기보다_적어도_받되_줄어들면_거부한다(conn, sample):
    assert lp.game_range(2026, latest=2027, previous=720) == (720, 720)   # 끝난 시즌은 정확히 720
    assert lp.game_range(2027, latest=2027, previous=0) == (1, 720)
    two = sample[sample.game_pk.isin(sample.game_pk.unique()[:2])]
    one = sample[sample.game_pk.isin(sample.game_pk.unique()[:1])]
    assert lp.replace_season(conn, SEASON, two, latest=SEASON) == len(two)      # 진행 중: 2경기도 통과
    assert lp.replace_season(conn, SEASON, sample, latest=SEASON) == len(sample)  # 늘어남: 통과
    with pytest.raises(ValueError, match="줄 수 없음"):
        lp.replace_season(conn, SEASON, one, latest=SEASON)                    # 3 → 1경기: 잘린 파일
    with pytest.raises(ValueError, match="경기 수 3 != 720"):
        lp.replace_season(conn, SEASON, sample, latest=SEASON + 1)             # 끝난 시즌인데 3경기
    assert count(conn) == len(sample)   # 거부된 적재는 롤백되어 3경기가 그대로


def test_예약_실행의_자동_갱신은_master에서만_lock_파일_하나를_커밋한다(lock_file, monkeypatch):
    # CI에는 git 사용자 설정이 없다. update_dataset의 커밋도 이름·메일이 있어야 하므로 환경 변수로 준다
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@t")
    g = lambda *a: update_dataset.git(lock_file, *a)
    g("init", "-q", "-b", "master")
    (lock_file.parent / "other.txt").write_text("작업 중", encoding="utf-8")   # 커밋되면 안 되는 다른 변경
    g("add", lock_file.name)
    g("commit", "-q", "-m", "init")
    log = lambda: g("log", "--format=%s").stdout.splitlines()

    assert update_dataset.main(["--apply", "--commit"], get=fake_hub("b" * 40, {2025: "h25", 2026: "new"}),
                               lock_path=lock_file) == 0
    assert log()[0].startswith("데이터셋 버전 갱신 (예약 실행): aaaaaaaaaaaa → bbbbbbbbbbbb")
    assert update_dataset.lock_is_clean(lock_file) and "other.txt" in g("status", "--porcelain").stdout

    g("switch", "-q", "-c", "feature")   # 다른 브랜치: 갱신은 하되 커밋하지 않는다
    assert update_dataset.main(["--apply", "--commit"], get=fake_hub("c" * 40, {2025: "h25", 2026: "c"}),
                               lock_path=lock_file) == 0
    assert dataset.load_lock(lock_file)["revision"] == "c" * 40 and len(log()) == 2
    # 커밋하지 않은 lock 변경이 있으면 건드리지 않고 지금 버전으로 계속한다
    assert update_dataset.main(["--apply", "--commit"], get=fake_hub("d" * 40, {2025: "h25", 2026: "d"}),
                               lock_path=lock_file) == update_dataset.NEW_VERSION
    assert dataset.load_lock(lock_file)["revision"] == "c" * 40


def test_WPA는_다음_타석_승률과의_차이를_공격팀_쪽으로_주고_투수는_반대다():
    # 한 경기 3타석: 1회초(원정 공격) 0.50 → 1회말 0.40 → 2회초 0.70 → 경기 결과 홈 승리(1.0)
    df = pd.DataFrame({"game_id": 1, "pa_no": [1, 2, 3], "season": 2026, "is_bottom": [0, 1, 0],
                       "batter_id": [10, 20, 11], "pitcher_id": [21, 12, 21], "home_team_id": 100, "away_team_id": 200,
                       "home_score": 3, "away_score": 1, "p0": [0.5, 0.4, 0.7]})
    d = pr.pa_wpa(df)
    assert d.delta.round(6).tolist() == [-0.1, 0.3, 0.3]
    assert d.wpa.round(6).tolist() == [0.1, 0.3, -0.3]         # 원정 타자는 홈 승률이 떨어질수록 +
    assert d.delta.sum() == pytest.approx(1.0 - 0.5)            # 경기 결과 - 첫 타석 승률
    s = pr.season_wpa(d).set_index(["role", "person"])
    assert s.loc[("BATTER", 10), "wpa"] == pytest.approx(0.1)
    assert s.loc[("PITCHER", 21), "wpa"] == pytest.approx(-0.1 + 0.3)  # 1·3타석 상대
    assert s.loc[("PITCHER", 21), ["pa", "team"]].tolist() == [2, 100]
    assert s.loc[("PITCHER", 21), ["game_id", "pa_no"]].tolist() == [1, 3]  # 가장 컸던 타석
    assert s.wpa.sum() == pytest.approx(0.0)                     # 타자 합계 + 투수 합계 = 0


# ---- 투구 단위 모델 (train_pitch_zone.py, pitch_features.py) ----
import pitch_features as pfeat
import train_pitch_zone as tpz


def test_투구_이력_피처는_그_날짜_이전_경기만_쓴다():
    d = pd.DataFrame({"pitcher_id": [1, 1, 1, 1, 2], "season": 2025,
                      "game_date": pd.to_datetime(["2025-04-01", "2025-04-01", "2025-04-02", "2025-04-03", "2025-04-02"]),
                      "in_zone": [1, 1, 0, 1, 0]})
    cum = pfeat.asof_cumulative(pfeat.daily_rate(d, ["pitcher_id"]), ["pitcher_id"]).set_index(["pitcher_id", "game_date"])
    assert cum.loc[(1, pd.Timestamp("2025-04-01")), ["n_before", "x_before"]].tolist() == [0, 0]   # 첫날은 이력 없음
    assert cum.loc[(1, pd.Timestamp("2025-04-02")), ["n_before", "x_before"]].tolist() == [2, 2]   # 같은 날 공은 안 셈
    assert cum.loc[(1, pd.Timestamp("2025-04-03")), ["n_before", "x_before"]].tolist() == [3, 2]
    assert pfeat.shrink(0, 0, 0.45, 100) == 0.45                     # 표본이 없으면 리그 값
    assert pfeat.shrink(30, 30, 0.45, 100) == pytest.approx((30 + 45) / 130)


def test_리그_기준값은_시즌_첫날_지난_시즌_전체_비율이다():
    d = pd.DataFrame({"season": [2024, 2024, 2025, 2025],
                      "game_date": pd.to_datetime(["2024-04-01", "2024-04-02", "2025-04-01", "2025-04-02"]),
                      "in_zone": [1, 0, 0, 1]})
    s = pfeat.league_season_to_date(d).set_index("game_date").league_std
    assert s[pd.Timestamp("2025-04-01")] == 0.5    # 2024 전체 1/2
    assert s[pd.Timestamp("2025-04-02")] == 0.0    # 2025 그날 이전 0/1
    assert s[pd.Timestamp("2024-04-01")] == 1.0    # 첫 시즌 첫날은 그날 값 (이전 시즌 없음)


def test_경기_단위_paired_bootstrap은_더_나은_예측을_가린다():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 4000)
    good = np.clip(y * 0.3 + 0.35 + rng.normal(0, 0.05, 4000), 0.01, 0.99)
    flat = np.full(4000, 0.5)
    diff, p = tpz.paired_bootstrap(y, good, flat, np.repeat(np.arange(200), 20), n=200)
    assert diff > 0 and p == 1.0
    assert tpz.scores(y, flat)["bss"] == pytest.approx(0.0, abs=50)   # 평균 근처 상수 = 0 근처

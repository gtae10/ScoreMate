"""KBO 투구 데이터셋을 raw_pitches에 시즌 단위로 적재한다.

시즌 하나를 한 트랜잭션에서 지우고 다시 넣고 검증까지 통과해야 커밋하므로,
몇 번을 다시 실행해도 결과가 같고 실패하면 이전 데이터가 그대로 남는다.

    python load_pitches.py            # 전체 시즌
    python load_pitches.py 2026       # 특정 시즌
    python load_pitches.py --force    # 이미 적재된 파일도 다시 적재
"""
import argparse
import hashlib
import sys
import time
import urllib.request
from datetime import datetime

import pandas as pd

from dataset import load_lock
from db import HERE, connect, require_tables

# 데이터셋은 수시로 다시 만들어지므로 버전과 파일 해시를 dataset.lock.json에 고정한다.
# 새 버전으로 바꾸는 건 update_dataset.py --apply (lock 파일 변경이 커밋으로 남는다).
_LOCK = load_lock()
REVISION = _LOCK["revision"]
SHA256 = _LOCK["seasons"]
URL = "https://huggingface.co/datasets/{repo}/resolve/{rev}/v0/kbo_pbp_{season}.parquet"
GAMES_PER_SEASON = 720
JOB = "load_raw"
BATCH = 2000


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(season, path):
    url = URL.format(repo=_LOCK["repo"], rev=REVISION, season=season)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as res:
                body = res.read()
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    path.parent.mkdir(exist_ok=True)
    part = path.with_suffix(".part")
    part.write_bytes(body)
    part.replace(path)


def fetch(season):
    """받아 둔 파일이 lock의 해시와 다르면(데이터셋 새 버전) 다시 받는다."""
    path = HERE / "data" / f"kbo_pbp_{season}.parquet"
    if not path.exists() or sha256(path) != SHA256[season]:
        download(season, path)
    if sha256(path) != SHA256[season]:
        raise ValueError(f"{path.name} 해시 불일치: 받은 파일이 dataset.lock.json과 다릅니다")
    return path


def to_rows(df):
    """NaN/NA를 None(SQL NULL)으로 바꾼 튜플 목록."""
    return list(df.astype(object).where(df.notna(), None).itertuples(index=False, name=None))


def game_range(season, latest, previous):
    """허용하는 경기 수 (최소, 최대).

    끝난 시즌은 정확히 720경기다. lock에서 가장 최근 시즌은 진행 중일 수 있어(데이터셋이 시즌 중에 갱신됨)
    720경기 이하를 받되, 직전에 적재한 경기 수보다 줄면 거부한다(잘린 파일 방지).
    """
    if season < latest:
        return GAMES_PER_SEASON, GAMES_PER_SEASON
    return max(previous, 1), GAMES_PER_SEASON


def validate(cur, season, expected_rows, expected_games):
    """expected_games는 정확한 경기 수 또는 (최소, 최대)."""
    span = (str(season), str(season + 1))
    cur.execute("SELECT COUNT(*), COUNT(DISTINCT game_pk), SUM(YEAR(game_date) <> %s) "
                "FROM raw_pitches WHERE game_pk >= %s AND game_pk < %s", (season, *span))
    rows, games, wrong_year = cur.fetchone()
    # 타석별 득점의 합은 경기 최종 점수와 같아야 한다 (누락/중복 타석 탐지).
    cur.execute("""
        SELECT COUNT(*) FROM (
          SELECT game_pk FROM (
            SELECT game_pk, at_bat_number, MAX(runs_scored) runs,
                   MAX(post_home_score + post_away_score) total
            FROM raw_pitches WHERE game_pk >= %s AND game_pk < %s
            GROUP BY game_pk, at_bat_number
          ) pa GROUP BY game_pk HAVING SUM(runs) <> MAX(total)
        ) bad""", span)
    bad_scores = cur.fetchone()[0]
    problems = []
    if rows != expected_rows:
        problems.append(f"행 수 {rows} != {expected_rows}")
    lo, hi = expected_games if isinstance(expected_games, tuple) else (expected_games, expected_games)
    if not lo <= games <= hi:
        problems.append(f"경기 수 {games} != {lo}" if lo == hi else f"경기 수 {games}가 {lo}~{hi} 밖 "
                        f"(진행 중 시즌은 직전 적재 {lo}경기보다 줄 수 없음)")
    if wrong_year:
        problems.append(f"시즌이 다른 행 {wrong_year}")
    if bad_scores:
        problems.append(f"득점 합계가 안 맞는 경기 {bad_scores}")
    if problems:
        raise ValueError("검증 실패: " + ", ".join(problems))


def replace_season(conn, season, df, expected_games=None, latest=None):
    """expected_games를 주지 않으면 game_range 규칙을 쓴다 (latest 기본값: lock의 가장 최근 시즌)."""
    cols = list(df.columns)
    sql = (f"INSERT INTO raw_pitches ({', '.join(f'`{c}`' for c in cols)}) "
           f"VALUES ({', '.join(['%s'] * len(cols))})")
    rows = to_rows(df)
    try:
        with conn.cursor() as cur:
            if expected_games is None:
                cur.execute("SELECT COUNT(DISTINCT game_pk) FROM raw_pitches WHERE game_pk >= %s AND game_pk < %s",
                            (str(season), str(season + 1)))
                expected_games = game_range(season, latest or max(SHA256), cur.fetchone()[0])
            cur.execute("DELETE FROM raw_pitches WHERE game_pk >= %s AND game_pk < %s",
                        (str(season), str(season + 1)))
            for i in range(0, len(rows), BATCH):
                cur.executemany(sql, rows[i:i + BATCH])
            validate(cur, season, len(rows), expected_games)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return len(rows)


def record(conn, season, status, started, rows=None, error=None):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ingest_runs (job, season, revision, file_sha256, status, row_count, error, "
                    "started_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (JOB, season, REVISION, SHA256[season], status, rows, error, started, datetime.now()))
    conn.commit()


def already_loaded(conn, season):
    with conn.cursor() as cur:
        cur.execute("SELECT file_sha256 FROM ingest_runs WHERE job = %s AND season = %s AND status = 'SUCCESS' "
                    "ORDER BY id DESC LIMIT 1", (JOB, season))
        row = cur.fetchone()
        return row is not None and row[0] == SHA256[season]


def run(conn, season, force=False):
    if not force and already_loaded(conn, season):
        print(f"{season}: 이미 적재됨, 건너뜀")
        return True
    started = datetime.now()
    try:
        rows = replace_season(conn, season, pd.read_parquet(fetch(season)))
    except Exception as e:
        record(conn, season, "FAILED", started, error=f"{type(e).__name__}: {e}")
        print(f"{season}: 실패 - {e}", file=sys.stderr)
        return False
    record(conn, season, "SUCCESS", started, rows=rows)
    print(f"{season}: {rows:,}행 적재 ({(datetime.now() - started).total_seconds():.0f}초)")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("seasons", nargs="*", type=int, default=[])
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    unknown = set(args.seasons) - set(SHA256)
    if unknown:
        parser.error(f"지원하지 않는 시즌: {sorted(unknown)}")
    conn = connect()
    require_tables(conn, "raw_pitches", "ingest_runs")
    results = [run(conn, s, args.force) for s in args.seasons or SHA256]
    sys.exit(0 if all(results) else 1)

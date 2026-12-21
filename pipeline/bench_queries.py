"""조회 쿼리 성능 측정. 인덱스를 바꾸기 전후에 같은 쿼리를 같은 조건으로 재고 결과가 같은지 확인한다.

    python bench_queries.py v4                  # artifacts/bench_v4.json 저장
    python bench_queries.py v4 --compare v3     # 앞서 저장한 결과와 비교

docs/query-tuning.md의 "전" 수치는 V3 스키마에서 이 스크립트로 잰 값이다.

측정 방법: 한 번 미리 실행해 캐시를 데운 뒤 RUNS번 재서 중앙값을 쓴다.
읽은 행 수는 세션 Handler_read_* 카운터의 증가분(인덱스·테이블에서 실제로 읽은 행)이다.
결과 해시가 전후로 같아야 튜닝이 결과를 바꾸지 않은 것이다.
"""
import argparse
import hashlib
import json
import statistics
import time
from pathlib import Path

from db import connect

RUNS = 7
ARTIFACTS = Path(__file__).parent / "artifacts"

# 매개변수는 데이터에서 가장 무거운 경우로 골랐다 (2025 시즌 최다 투구 투수, 최다 맞대결 조합).
QUERIES = {
    "투수 시즌 구종 분포": ("""
        SELECT p.pitch_type, COUNT(*) n, ROUND(AVG(p.release_speed_kmh), 1) velo,
               SUM(r.is_swing) swings, SUM(p.result_code IN ('S', 'W')) whiffs
        FROM pitches p
        JOIN games g ON g.id = p.game_id
        LEFT JOIN pitch_results r ON r.code = p.result_code
        WHERE p.pitcher_id = %(pitcher)s AND g.season = %(season)s
        GROUP BY p.pitch_type ORDER BY n DESC, p.pitch_type""", dict(pitcher=463, season=2025)),
    "타자-투수 상대 전적": ("""
        SELECT COUNT(*) pa, SUM(e.is_at_bat) ab, SUM(e.is_hit) h, SUM(e.code = 'home_run') hr,
               SUM(e.code = 'walk') bb, SUM(e.code = 'strikeout') so
        FROM plate_appearances pa
        JOIN event_types e ON e.code = pa.event_code
        WHERE pa.batter_id = %(batter)s AND pa.pitcher_id = %(pitcher)s""", dict(batter=599, pitcher=642)),
    "타자 시즌별 기록": ("""
        SELECT g.season, COUNT(*) pa, SUM(e.is_at_bat) ab, SUM(e.is_hit) h, SUM(e.total_bases) tb,
               SUM(e.code = 'home_run') hr, SUM(e.code = 'walk') bb, SUM(e.code = 'strikeout') so
        FROM plate_appearances pa
        JOIN games g ON g.id = pa.game_id
        JOIN event_types e ON e.code = pa.event_code
        WHERE pa.batter_id = %(batter)s
        GROUP BY g.season ORDER BY g.season""", dict(batter=599)),
    "풀카운트 구종별 결과 (리그 시즌)": ("""
        SELECT p.pitch_type, COUNT(*) n, SUM(p.result_code = 'B') ball, SUM(p.result_code IN ('S', 'W')) whiff,
               SUM(p.result_code = 'H') in_play
        FROM pitches p
        JOIN games g ON g.id = p.game_id
        WHERE p.balls = 3 AND p.strikes = 2 AND g.season = %(season)s
        GROUP BY p.pitch_type ORDER BY n DESC, p.pitch_type""", dict(season=2025)),
    "날짜별 경기 목록 (앱 대시보드)": ("""
        SELECT g.id, g.start_time, h.name home, a.name away, g.home_score, g.away_score, g.status
        FROM games g
        JOIN teams h ON h.id = g.home_team_id
        JOIN teams a ON a.id = g.away_team_id
        WHERE g.league = 'KBO' AND g.game_date = %(date)s
        ORDER BY g.start_time, g.doubleheader_no, g.id""", dict(date="2025-08-05")),
}


def handler_reads(cur):
    cur.execute("SHOW SESSION STATUS LIKE 'Handler_read%%'")
    return sum(int(v) for _, v in cur.fetchall())


def measure(conn, sql, params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
        digest = hashlib.sha256(repr(rows).encode()).hexdigest()[:16]
        times, reads = [], []
        for _ in range(RUNS):
            before = handler_reads(cur)
            t = time.perf_counter()
            cur.execute(sql, params)
            cur.fetchall()
            times.append((time.perf_counter() - t) * 1000)
            reads.append(handler_reads(cur) - before - 1)  # SHOW STATUS 자신이 읽는 1행 제외
        cur.execute("EXPLAIN FORMAT=TREE " + sql, params)
        plan = cur.fetchone()[0]
    return dict(ms=round(statistics.median(times), 2), rows_read=statistics.median(reads),
                result=digest, result_rows=len(rows), plan=plan)


# V4가 만든 인덱스. 테스트에서 IGNORE INDEX로 꺼서 실행 계획이 달라도 결과가 같은지 확인한다.
# (V4가 대체한 외래 키용 단일 인덱스까지 꺼지므로 V3 성능 재현용은 아니다)
V4_INDEXES = {"FROM pitches p": "idx_pitch_pitcher_mix", "FROM plate_appearances pa": "idx_pa_batter_pitcher"}


def without_v4(sql):
    for table, index in V4_INDEXES.items():
        sql = sql.replace(table, f"{table} IGNORE INDEX ({index})")
    return sql


def run(no_v4=False, queries=QUERIES, conn=None):
    conn = conn or connect()
    out = {}
    for name, (sql, params) in queries.items():
        out[name] = measure(conn, without_v4(sql) if no_v4 else sql, params)
        print(f"{name}: {out[name]['ms']} ms, 읽은 행 {out[name]['rows_read']:,.0f}, 결과 {out[name]['result']}")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("label")
    parser.add_argument("--compare")
    args = parser.parse_args()
    result = run()
    ARTIFACTS.mkdir(exist_ok=True)
    (ARTIFACTS / f"bench_{args.label}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                                       encoding="utf-8")
    if args.compare:
        base = json.loads((ARTIFACTS / f"bench_{args.compare}.json").read_text(encoding="utf-8"))
        print(f"\n{'쿼리':<28}{'전 ms':>10}{'후 ms':>10}{'전 읽은 행':>14}{'후 읽은 행':>14}  결과")
        for name, r in result.items():
            b = base[name]
            same = "같음" if b["result"] == r["result"] else "다름!"
            print(f"{name:<28}{b['ms']:>10}{r['ms']:>10}{b['rows_read']:>14,.0f}{r['rows_read']:>14,.0f}  {same}")

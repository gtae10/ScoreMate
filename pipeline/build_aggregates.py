"""핵심 테이블에서 집계 테이블(season_batting, season_pitching, run_expectancy, season_pitch_types)을 만든다.

시즌 하나를 한 트랜잭션에서 지우고 다시 만든 뒤, 원본(raw_pitches)에서 따로 계산한 값과 대조해
통과해야 커밋한다. 변환(build_core)이 그대로면 건너뛴다.

    python build_aggregates.py          # 전체 시즌
    python build_aggregates.py 2026     # 특정 시즌
    python build_aggregates.py --force  # 변환이 그대로여도 다시 집계
"""
import argparse
import sys
from datetime import datetime

from build_core import LEAGUE, span, up_to_date
from db import connect, require_tables
from load_pitches import REVISION, SHA256

JOB = "build_aggregates"
UPSTREAM = "build_core"
TABLES = ["season_batting", "season_pitching", "run_expectancy", "season_pitch_types"]

# 이 시즌의 핵심 테이블 행만 고르는 조건 (games g와 조인해서 쓴다)
SEASON_GAMES = "g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL"

BUILD = {
    "season_batting": f"""
        INSERT INTO season_batting
        SELECT %(season)s, pa.batter_id, COUNT(DISTINCT pa.game_id), COUNT(*), SUM(e.is_at_bat), SUM(e.is_hit),
               SUM(e.code = 'double'), SUM(e.code = 'triple'), SUM(e.code = 'home_run'),
               SUM(e.code = 'walk'), SUM(e.code = 'hit_by_pitch'), SUM(e.code = 'strikeout'),
               SUM(e.code = 'sac_fly'), SUM(e.code = 'sac_bunt'), SUM(e.code IN ('double_play', 'triple_play'))
        FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
        JOIN event_types e ON e.code = pa.event_code
        WHERE {SEASON_GAMES}
        GROUP BY pa.batter_id""",
    # 타석 결과가 없는 타석(도루 실패로 이닝 종료 등)도 아웃과 실점은 투수 몫이라 LEFT JOIN으로 넣는다.
    # 투구 수는 타석 기준이 아니라 투구 행의 투수로 센다 (타석 중 교체된 투수).
    "season_pitching": f"""
        INSERT INTO season_pitching
        SELECT %(season)s, pa.pitcher_id, COUNT(DISTINCT pa.game_id), COUNT(e.code),
               SUM(pa.outs_after - pa.outs_before), SUM(IFNULL(e.is_hit, 0)), SUM(e.code <=> 'home_run'),
               SUM(e.code <=> 'walk'), SUM(e.code <=> 'hit_by_pitch'), SUM(e.code <=> 'strikeout'),
               SUM(pa.runs_scored), IFNULL(MAX(pc.n), 0)
        FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
        LEFT JOIN event_types e ON e.code = pa.event_code
        LEFT JOIN (SELECT p.pitcher_id, COUNT(*) n FROM pitches p JOIN games g ON g.id = p.game_id
                   WHERE {SEASON_GAMES} GROUP BY p.pitcher_id) pc ON pc.pitcher_id = pa.pitcher_id
        WHERE {SEASON_GAMES}
        GROUP BY pa.pitcher_id""",
    # 타석 도중 교체되어 타석 결과 없이 투구만 한 투수도 투구 수는 남긴다.
    "season_pitching (투구만 한 투수)": f"""
        INSERT INTO season_pitching
        SELECT %(season)s, p.pitcher_id, COUNT(DISTINCT p.game_id), 0, 0, 0, 0, 0, 0, 0, 0, COUNT(*)
        FROM pitches p JOIN games g ON g.id = p.game_id
        WHERE {SEASON_GAMES} AND NOT EXISTS (SELECT 1 FROM season_pitching s
                                             WHERE s.season = %(season)s AND s.pitcher_id = p.pitcher_id)
        GROUP BY p.pitcher_id""",
    "run_expectancy": f"""
        INSERT INTO run_expectancy
        WITH pa AS (
          SELECT pa.outs_before outs,
                 (pa.runner_1b_id IS NOT NULL) + 2 * (pa.runner_2b_id IS NOT NULL) + 4 * (pa.runner_3b_id IS NOT NULL) bases,
                 SUM(pa.runs_scored) OVER (PARTITION BY pa.game_id, pa.inning, pa.is_bottom ORDER BY pa.pa_no
                                           ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) runs_to_end,
                 MAX(pa.outs_after) OVER (PARTITION BY pa.game_id, pa.inning, pa.is_bottom) final_outs
          FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
          WHERE {SEASON_GAMES}
        )
        SELECT %(season)s, outs, bases, COUNT(*), SUM(runs_to_end)
        FROM pa WHERE final_outs = 3 GROUP BY outs, bases""",
    "season_pitch_types": f"""
        INSERT INTO season_pitch_types
        SELECT %(season)s, p.pitch_type, COUNT(*), COUNT(p.release_speed_kmh), IFNULL(SUM(p.release_speed_kmh), 0),
               SUM(IFNULL(r.is_swing, 0)), SUM(p.result_code IN ('S', 'V')), SUM(p.result_code <=> 'T'),
               SUM(p.result_code <=> 'B'), SUM(p.result_code <=> 'H')
        FROM pitches p JOIN games g ON g.id = p.game_id
        LEFT JOIN pitch_results r ON r.code = p.result_code
        WHERE {SEASON_GAMES} AND p.pitch_type IS NOT NULL
        GROUP BY p.pitch_type""",
}

# 원본 타석: 각 타석의 첫 투구 행(상황)과 마지막 투구 행(결과). 핵심 테이블을 거치지 않는 독립 경로.
RAW_PA = """
    WITH ends AS (
      SELECT game_pk, at_bat_number, MIN(pitch_number) first_no, MAX(pitch_number) last_no
      FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s GROUP BY game_pk, at_bat_number
    ), raw_pa AS (
      SELECT f.game_pk, f.inning, f.inning_topbot, f.at_bat_number, f.outs_when_up,
             (f.on_1b IS NOT NULL) + 2 * (f.on_2b IS NOT NULL) + 4 * (f.on_3b IS NOT NULL) bases,
             l.batter, l.pitcher, l.events, l.runs_scored, l.post_outs
      FROM ends
      JOIN raw_pitches f ON f.game_pk = ends.game_pk AND f.at_bat_number = ends.at_bat_number
                        AND f.pitch_number = ends.first_no
      JOIN raw_pitches l ON l.game_pk = ends.game_pk AND l.at_bat_number = ends.at_bat_number
                        AND l.pitch_number = ends.last_no
    )"""

# 각 쿼리는 (원본에서 따로 계산한 값, 집계 테이블 값)을 돌려준다.
CHECKS = {
    "타자별 타격 기록": RAW_PA + f""",
    raw_line AS (
      SELECT batter source_id, COUNT(*) pa,
             SUM(events NOT IN ('walk', 'hit_by_pitch', 'sac_bunt', 'sac_fly', 'catcher_interference')) ab,
             SUM(events IN ('single', 'double', 'triple', 'home_run')) h, SUM(events = 'double') doubles,
             SUM(events = 'triple') triples, SUM(events = 'home_run') hr, SUM(events = 'walk') bb,
             SUM(events = 'hit_by_pitch') hbp, SUM(events = 'strikeout') so, SUM(events = 'sac_fly') sf,
             SUM(events = 'sac_bunt') sh, SUM(events IN ('double_play', 'triple_play')) gdp
      FROM raw_pa WHERE events IS NOT NULL GROUP BY batter
    )
    SELECT CONCAT(COUNT(*), '명, 다른 타자 0'),
           CONCAT((SELECT COUNT(*) FROM season_batting WHERE season = %(season)s), '명, 다른 타자 ',
                  SUM(NOT (CONCAT_WS('/', r.pa, r.ab, r.h, r.doubles, r.triples, r.hr, r.bb, r.hbp, r.so, r.sf, r.sh, r.gdp) <=> CONCAT_WS('/', b.pa, b.ab, b.h, b.doubles, b.triples, b.hr, b.bb, b.hbp, b.so, b.sf, b.sh, b.gdp))))
    FROM raw_line r
    LEFT JOIN people p ON p.source_id = r.source_id
    LEFT JOIN season_batting b ON b.season = %(season)s AND b.batter_id = p.id""",
    "투수 상대 타자·삼진·볼넷·실점 합계": RAW_PA + """
    SELECT (SELECT CONCAT_WS('/', COUNT(events), SUM(events = 'strikeout'), SUM(events = 'walk'), SUM(runs_scored))
            FROM raw_pa),
           (SELECT CONCAT_WS('/', SUM(bf), SUM(so), SUM(bb), SUM(runs)) FROM season_pitching
            WHERE season = %(season)s)""",
    # 실점의 합은 경기 최종 점수의 합과 같아야 한다.
    "투수 실점 합계 = 경기 점수 합계": f"""
        SELECT (SELECT SUM(home_score + away_score) FROM games g WHERE {SEASON_GAMES}),
               (SELECT SUM(runs) FROM season_pitching WHERE season = %(season)s)""",
    "투구 수 (투수별 합계, 구종별 합계)": """
        SELECT (SELECT CONCAT_WS('/', COUNT(*), COUNT(pitch_type)) FROM raw_pitches
                WHERE game_pk >= %(lo)s AND game_pk < %(hi)s AND pitch_number > 0),
               CONCAT_WS('/', (SELECT SUM(pitches) FROM season_pitching WHERE season = %(season)s),
                              (SELECT SUM(pitches) FROM season_pitch_types WHERE season = %(season)s))""",
    # 득점 기대값 표 전체를 원본에서 다시 계산해 칸마다 비교한다.
    "득점 기대값 표": RAW_PA + """,
    half AS (
      SELECT raw_pa.*, SUM(runs_scored) OVER (PARTITION BY game_pk, inning, inning_topbot ORDER BY at_bat_number
                                              ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) runs_to_end,
             MAX(post_outs) OVER (PARTITION BY game_pk, inning, inning_topbot) final_outs
      FROM raw_pa
    )
    SELECT (SELECT GROUP_CONCAT(CONCAT_WS(':', outs_when_up, bases, n, r) ORDER BY outs_when_up, bases)
            FROM (SELECT outs_when_up, bases, COUNT(*) n, SUM(runs_to_end) r FROM half
                  WHERE final_outs = 3 GROUP BY outs_when_up, bases) x),
           (SELECT GROUP_CONCAT(CONCAT_WS(':', outs, bases, pa_count, runs_total) ORDER BY outs, bases)
            FROM run_expectancy WHERE season = %(season)s)""",
}


def build_season(conn, season):
    lo, hi = span(season)
    params = dict(league=LEAGUE, season=season, lo=lo, hi=hi)
    with conn.cursor() as cur:
        for table in TABLES:
            cur.execute(f"DELETE FROM {table} WHERE season = %(season)s", params)
        for sql in BUILD.values():  # 순서대로 (투구만 한 투수는 투수 기록 다음)
            cur.execute(sql, params)
        problems = []
        for name, sql in CHECKS.items():
            cur.execute(sql, params)
            expected, actual = cur.fetchone()
            if str(expected) != str(actual):
                problems.append(f"{name}: 원본 {expected}, 집계 {actual}")
        if problems:
            raise ValueError("검증 실패 - " + "; ".join(problems))
        cur.execute("SELECT COUNT(*) FROM season_batting WHERE season = %s", (season,))
        return cur.fetchone()[0]


def record(conn, season, status, started, rows=None, error=None):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ingest_runs (job, season, revision, file_sha256, status, row_count, error, "
                    "started_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (JOB, season, REVISION, SHA256.get(season), status, rows, error, started, datetime.now()))
    conn.commit()


def run(season, conn=None):
    conn = conn or connect()
    started = datetime.now()
    try:
        rows = build_season(conn, season)
        conn.commit()
    except Exception as e:
        conn.rollback()
        record(conn, season, "FAILED", started, error=f"{type(e).__name__}: {e}")
        print(f"{season}: 실패 - {e}", file=sys.stderr)
        return False
    record(conn, season, "SUCCESS", started, rows=rows)
    print(f"{season}: 타자 {rows:,}명 집계 ({(datetime.now() - started).total_seconds():.0f}초)")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("seasons", nargs="*", type=int, default=[])
    parser.add_argument("--force", action="store_true", help="변환이 그대로여도 다시 집계")
    args = parser.parse_args()
    conn = connect()
    require_tables(conn, "plate_appearances", "pitches", *TABLES)
    results = []
    for season in args.seasons or sorted(SHA256):
        if not args.force and up_to_date(conn, season, JOB, UPSTREAM):
            print(f"{season}: 변환이 그대로라 건너뜀")
            continue
        results.append(run(season, conn))
    sys.exit(0 if all(results) else 1)

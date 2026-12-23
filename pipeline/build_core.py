"""raw_pitches를 핵심 테이블(people, games, plate_appearances, pitches)로 변환한다.

시즌 하나를 한 트랜잭션에서 지우고 다시 만든 뒤 원본과 대조해 통과해야 커밋한다.
games는 행을 지우지 않고 갱신하므로 다시 실행해도 경기 id가 바뀌지 않는다.

    python build_core.py          # 전체 시즌 (시즌별로 동시에 처리)
    python build_core.py 2026     # 특정 시즌
    python build_core.py --force  # 원본이 그대로여도 다시 변환 (변환 코드를 고쳤을 때)

마지막 성공 변환이 그 시즌의 마지막 성공 적재보다 뒤면 원본이 그대로라는 뜻이라 건너뛴다.
"""
import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pymysql

from db import connect, require_tables
from load_pitches import REVISION, SHA256

JOB = "build_core"
LEAGUE = "KBO"


def span(season):
    # game_pk는 날짜(yyyymmdd)로 시작하므로 기본 키 범위로 시즌을 고른다.
    return str(season), str(season + 1)


def refresh_people(conn):
    """선수 코드별로 가장 최근 경기의 이름을 쓴다. 이름이 없는 대주자도 코드로 등록한다."""
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO people (source_id, name)
            SELECT id, name FROM (
            WITH named AS (
              SELECT batter id, batter_name name, MAX(game_date) last_seen FROM raw_pitches GROUP BY batter, batter_name
              UNION ALL
              SELECT pitcher, pitcher_name, MAX(game_date) FROM raw_pitches GROUP BY pitcher, pitcher_name
            ), runners AS (
              SELECT on_1b id FROM raw_pitches UNION SELECT on_2b FROM raw_pitches UNION SELECT on_3b FROM raw_pitches
              UNION SELECT post_on_1b FROM raw_pitches UNION SELECT post_on_2b FROM raw_pitches
              UNION SELECT post_on_3b FROM raw_pitches
            ), ranked AS (
              SELECT id, name, ROW_NUMBER() OVER (
                       PARTITION BY id ORDER BY name IS NULL, last_seen DESC, name) rn
              FROM (SELECT * FROM named UNION ALL SELECT id, NULL, NULL FROM runners) people
              WHERE id IS NOT NULL
            )
            SELECT id, name FROM ranked WHERE rn = 1
            ) src ON DUPLICATE KEY UPDATE name = src.name
        """)
    conn.commit()


class TimedCursor:
    """단계별 소요 시간을 남기는 커서 (튜닝 측정용). label을 주면 그 이름으로 시간을 더한다."""

    def __init__(self, cur):
        self.cur, self.times = cur, {}

    def execute(self, sql, params=None, label=None):
        t = time.perf_counter()
        result = self.cur.execute(sql, params)
        if label:
            self.times[label] = self.times.get(label, 0) + time.perf_counter() - t
        return result

    def fetchone(self):
        return self.cur.fetchone()


def build_season(conn, season):
    """시즌 하나를 변환하고 단계별 소요 시간(초)을 돌려준다. 커밋은 부르는 쪽이 한다."""
    lo, hi = span(season)
    with conn.cursor() as raw_cur:
        cur = TimedCursor(raw_cur)
        cur.execute("""
            INSERT INTO games (league, season, game_date, home_team_id, away_team_id, doubleheader_no, status,
                               source_game_id, home_score, away_score, innings)
            SELECT * FROM (
            -- 경기의 마지막 투구 행(최종 점수)을 기본 키 순서의 MAX로 찾는다 (윈도 함수 정렬을 피한다).
            WITH last_pa AS (
              SELECT game_pk, MAX(at_bat_number) at_bat_number, MAX(inning) innings
              FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s GROUP BY game_pk
            ), last_pitch AS (
              SELECT lp.game_pk, lp.at_bat_number, MAX(x.pitch_number) pitch_number, lp.innings
              FROM last_pa lp JOIN raw_pitches x ON x.game_pk = lp.game_pk AND x.at_bat_number = lp.at_bat_number
              GROUP BY lp.game_pk, lp.at_bat_number, lp.innings
            )
            SELECT %(league)s league, %(season)s season, r.game_date, h.id home_team_id, a.id away_team_id,
                   CAST(SUBSTRING(r.game_pk, 13, 1) AS UNSIGNED) doubleheader_no, 'FINISHED' status, r.game_pk,
                   r.post_home_score home_score, r.post_away_score away_score, lp.innings
            FROM last_pitch lp
            JOIN raw_pitches r ON r.game_pk = lp.game_pk AND r.at_bat_number = lp.at_bat_number
                              AND r.pitch_number = lp.pitch_number
            JOIN teams h ON h.league = %(league)s AND h.code = r.home_team
            JOIN teams a ON a.league = %(league)s AND a.code = r.away_team
            ) src ON DUPLICATE KEY UPDATE source_game_id = src.game_pk, status = src.status,
              season = src.season, game_date = src.game_date,
              home_team_id = src.home_team_id, away_team_id = src.away_team_id,
              doubleheader_no = src.doubleheader_no, home_score = src.home_score,
              away_score = src.away_score, innings = src.innings
        """, dict(lo=lo, hi=hi, league=LEAGUE, season=season), "경기 upsert")
        # 원본에서 사라진 경기는 지운다 (타석/투구는 FK CASCADE로 함께 지워진다).
        # 크롤러가 만든 경기(source_game_id 없음)는 건드리지 않는다.
        cur.execute("""
            DELETE g FROM games g
            WHERE g.league = %s AND g.season = %s AND g.source_game_id IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM raw_pitches r WHERE r.game_pk = g.source_game_id)
        """, (LEAGUE, season), "사라진 경기 삭제")
        cur.execute("""
            DELETE p FROM pitches p JOIN games g ON g.id = p.game_id WHERE g.league = %s AND g.season = %s AND g.source_game_id IS NOT NULL
        """, (LEAGUE, season), "투구 삭제")
        cur.execute("""
            DELETE pa FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
            WHERE g.league = %s AND g.season = %s AND g.source_game_id IS NOT NULL
        """, (LEAGUE, season), "타석 삭제")
        # 타석 시작 상황은 첫 행, 결과(타자/투수/이벤트/종료 상황)는 마지막 행에서 가져온다.
        # 첫/마지막 행은 기본 키 (game_pk, at_bat_number, pitch_number) 순서의 MIN/MAX로 찾고 기본 키로 붙인다.
        # (예전에는 ROW_NUMBER 윈도 두 개가 넓은 원본 행 22만 개를 정렬해 이 문장만 15초 걸렸다)
        cur.execute("""
            INSERT INTO plate_appearances (
              game_id, pa_no, inning, is_bottom, batter_id, pitcher_id, outs_before,
              runner_1b_id, runner_2b_id, runner_3b_id, home_score_before, away_score_before,
              event_code, runs_scored, outs_after, runner_1b_after_id, runner_2b_after_id, runner_3b_after_id)
            WITH bounds AS (
              SELECT game_pk, at_bat_number, MIN(pitch_number) first_no, MAX(pitch_number) last_no
              FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s GROUP BY game_pk, at_bat_number
            )
            SELECT g.id, f.at_bat_number, f.inning, f.inning_topbot = 'bot', b.id, p.id, f.outs_when_up,
                   r1.id, r2.id, r3.id, f.home_score, f.away_score,
                   l.events, l.runs_scored, l.post_outs, a1.id, a2.id, a3.id
            FROM bounds bd
            JOIN raw_pitches f ON f.game_pk = bd.game_pk AND f.at_bat_number = bd.at_bat_number
                              AND f.pitch_number = bd.first_no
            JOIN raw_pitches l ON l.game_pk = bd.game_pk AND l.at_bat_number = bd.at_bat_number
                              AND l.pitch_number = bd.last_no
            JOIN games g ON g.source_game_id = f.game_pk
            JOIN people b ON b.source_id = l.batter
            JOIN people p ON p.source_id = l.pitcher
            LEFT JOIN people r1 ON r1.source_id = f.on_1b
            LEFT JOIN people r2 ON r2.source_id = f.on_2b
            LEFT JOIN people r3 ON r3.source_id = f.on_3b
            LEFT JOIN people a1 ON a1.source_id = l.post_on_1b
            LEFT JOIN people a2 ON a2.source_id = l.post_on_2b
            LEFT JOIN people a3 ON a3.source_id = l.post_on_3b
        """, dict(lo=lo, hi=hi), "타석 INSERT")
        cur.execute("""
            INSERT INTO pitches (
              game_id, pa_no, pitch_no, pitcher_id, batter_id, stand, balls, strikes, result_code, pitch_type,
              release_speed_kmh, plate_x, plate_z, sz_top, sz_bot, release_pos_x, release_pos_y, release_pos_z,
              vx0, vy0, vz0, ax, ay, az)
            SELECT g.id, r.at_bat_number, r.pitch_number, p.id, b.id, r.stand, r.balls, r.strikes, r.pitch_result,
                   r.pitch_type, r.release_speed_kmh, r.plate_x, r.plate_z, r.sz_top, r.sz_bot, r.release_pos_x,
                   r.release_pos_y, r.release_pos_z, r.vx0, r.vy0, r.vz0, r.ax, r.ay, r.az
            FROM raw_pitches r
            JOIN games g ON g.source_game_id = r.game_pk
            JOIN people p ON p.source_id = r.pitcher
            JOIN people b ON b.source_id = r.batter
            WHERE r.game_pk >= %s AND r.game_pk < %s AND r.pitch_number > 0
        """, (lo, hi), "투구 INSERT")
        # 앱 상세 화면의 점수판: 이닝별 점수("0,2,0,...", 열리지 않은 이닝은 "-")와 안타 수
        cur.execute("""
            UPDATE games g JOIN (
              WITH RECURSIVE n (inning) AS (SELECT 1 UNION ALL SELECT inning + 1 FROM n WHERE inning < 15),
              half AS (
                SELECT pa.game_id, pa.inning, pa.is_bottom, SUM(pa.runs_scored) runs, SUM(e.is_hit) hits
                FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
                LEFT JOIN event_types e ON e.code = pa.event_code
                WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL
                GROUP BY pa.game_id, pa.inning, pa.is_bottom
              ), grid AS (
                SELECT g.id game_id, n.inning, b.is_bottom FROM games g
                JOIN n ON n.inning <= g.innings CROSS JOIN (SELECT FALSE is_bottom UNION ALL SELECT TRUE) b
                WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL
              )
              SELECT grid.game_id,
                GROUP_CONCAT(IF(grid.is_bottom, NULL, COALESCE(h.runs, '-')) ORDER BY grid.inning) away_innings,
                GROUP_CONCAT(IF(grid.is_bottom, COALESCE(h.runs, '-'), NULL) ORDER BY grid.inning) home_innings,
                SUM(IF(grid.is_bottom, 0, h.hits)) away_hits, SUM(IF(grid.is_bottom, h.hits, 0)) home_hits
              FROM grid LEFT JOIN half h USING (game_id, inning, is_bottom)
              GROUP BY grid.game_id
            ) line ON line.game_id = g.id
            -- 자기 시즌 행만 시즌 인덱스로 잠근다. 없으면 다른 시즌 변환이 잠근 행까지 읽으려다 교착 상태가 된다.
            SET g.away_innings = line.away_innings, g.home_innings = line.home_innings,
                g.away_hits = line.away_hits, g.home_hits = line.home_hits
            WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL
        """, dict(league=LEAGUE, season=season), "점수판 UPDATE")
        validate(cur, season)
        return cur.times


# 각 쿼리는 (원본 값, 핵심 테이블 값)을 돌려준다.
CHECKS = {
    "경기 수": """
        SELECT (SELECT COUNT(DISTINCT game_pk) FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s),
               (SELECT COUNT(*) FROM games WHERE league = %(league)s AND season = %(season)s
                AND source_game_id IS NOT NULL)""",
    "타석 수": """
        SELECT (SELECT COUNT(*) FROM (SELECT DISTINCT game_pk, at_bat_number FROM raw_pitches
                                      WHERE game_pk >= %(lo)s AND game_pk < %(hi)s) x),
               (SELECT COUNT(*) FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
                WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL)""",
    "투구 수": """
        SELECT (SELECT COUNT(*) FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s AND pitch_number > 0),
               (SELECT COUNT(*) FROM pitches p JOIN games g ON g.id = p.game_id
                WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL)""",
    # 주자는 LEFT JOIN으로 붙으므로 선수 매칭이 빠지면 조용히 NULL이 된다. 개수로 대조한다.
    # (원본의 주자 값은 타석 안에서 바뀌지 않으므로 어느 행에서 세어도 같다)
    "주자 수 (타석 시작/종료)": """
        SELECT (SELECT CONCAT(SUM((on_1b IS NOT NULL) + (on_2b IS NOT NULL) + (on_3b IS NOT NULL)), '/',
                              SUM((post_on_1b IS NOT NULL) + (post_on_2b IS NOT NULL) + (post_on_3b IS NOT NULL)))
                FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s AND (game_pk, at_bat_number, pitch_number) IN (
                  SELECT game_pk, at_bat_number, MIN(pitch_number) FROM raw_pitches
                  WHERE game_pk >= %(lo)s AND game_pk < %(hi)s GROUP BY game_pk, at_bat_number)),
               (SELECT CONCAT(SUM((runner_1b_id IS NOT NULL) + (runner_2b_id IS NOT NULL) + (runner_3b_id IS NOT NULL)), '/',
                              SUM((runner_1b_after_id IS NOT NULL) + (runner_2b_after_id IS NOT NULL)
                                  + (runner_3b_after_id IS NOT NULL)))
                FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
                WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL)""",
    # 구단 코드를 모르면 경기가 갱신되지 않고 예전 행이 남을 수 있어서 원본과 직접 대조한다.
    "구단이 원본과 다른 경기": """
        SELECT 0, COUNT(*) FROM (
          SELECT DISTINCT game_pk, home_team, away_team FROM raw_pitches
          WHERE game_pk >= %(lo)s AND game_pk < %(hi)s) r
        LEFT JOIN games g ON g.source_game_id = r.game_pk
        LEFT JOIN teams h ON h.id = g.home_team_id
        LEFT JOIN teams a ON a.id = g.away_team_id
        WHERE NOT (h.code <=> r.home_team AND a.code <=> r.away_team)""",
    # 의도적으로 중복 저장한 최종 점수가 타석 득점의 합과 같은지
    "득점 합계가 안 맞는 경기": """
        SELECT 0, COUNT(*) FROM (
          SELECT g.id FROM games g JOIN plate_appearances pa ON pa.game_id = g.id
          WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL
          GROUP BY g.id, g.home_score, g.away_score
          HAVING SUM(IF(pa.is_bottom, pa.runs_scored, 0)) <> g.home_score
              OR SUM(IF(pa.is_bottom, 0, pa.runs_scored)) <> g.away_score) bad""",
    # 원본 문자열에서 직접 센 타격 기록과 코드 테이블 조인으로 센 기록이 같은지 (선수별)
    "타격 기록이 다른 선수": """
        WITH last_no AS (
          SELECT game_pk, at_bat_number, MAX(pitch_number) pitch_number
          FROM raw_pitches WHERE game_pk >= %(lo)s AND game_pk < %(hi)s GROUP BY game_pk, at_bat_number
        ), raw_pa AS (
          SELECT r.batter, r.events FROM last_no
          JOIN raw_pitches r USING (game_pk, at_bat_number, pitch_number)
        ), raw_line AS (
          SELECT batter source_id,
                 SUM(events NOT IN ('walk', 'hit_by_pitch', 'sac_bunt', 'sac_fly', 'catcher_interference')) ab,
                 SUM(events IN ('single', 'double', 'triple', 'home_run')) h,
                 SUM(events = 'home_run') hr, SUM(events = 'walk') bb, SUM(events = 'strikeout') so
          FROM raw_pa WHERE events IS NOT NULL GROUP BY batter
        ), core_line AS (
          SELECT p.source_id, SUM(e.is_at_bat) ab, SUM(e.is_hit) h, SUM(e.code = 'home_run') hr,
                 SUM(e.code = 'walk') bb, SUM(e.code = 'strikeout') so
          FROM plate_appearances pa
          JOIN games g ON g.id = pa.game_id
          JOIN event_types e ON e.code = pa.event_code
          JOIN people p ON p.id = pa.batter_id
          WHERE g.league = %(league)s AND g.season = %(season)s AND g.source_game_id IS NOT NULL GROUP BY p.source_id
        )
        SELECT 0, COUNT(*) FROM raw_line r LEFT JOIN core_line c USING (source_id)
        WHERE NOT (r.ab <=> c.ab AND r.h <=> c.h AND r.hr <=> c.hr AND r.bb <=> c.bb AND r.so <=> c.so)""",
}


def validate(cur, season):
    if not isinstance(cur, TimedCursor):
        cur = TimedCursor(cur)
    lo, hi = span(season)
    problems = []
    for name, sql in CHECKS.items():
        cur.execute(sql, dict(lo=lo, hi=hi, league=LEAGUE, season=season), "검증")
        expected, actual = cur.fetchone()
        if expected != actual:
            problems.append(f"{name}: 원본 {expected}, 변환 {actual}")
    if problems:
        raise ValueError("검증 실패 - " + "; ".join(problems))


def record(conn, season, status, started, rows=None, error=None):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ingest_runs (job, season, revision, file_sha256, status, row_count, error, "
                    "started_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (JOB, season, REVISION, SHA256.get(season), status, rows, error, started, datetime.now()))
    conn.commit()


def up_to_date(conn, season, job=JOB, upstream="load_raw"):
    """job의 마지막 성공이 앞 단계(upstream)의 마지막 성공보다 나중이면 True (ingest_runs의 id는 시간 순서)."""
    with conn.cursor() as cur:
        cur.execute("SELECT job, MAX(id) FROM ingest_runs WHERE season = %s AND status = 'SUCCESS' "
                    "AND job IN (%s, %s) GROUP BY job", (season, upstream, job))
        last = dict(cur.fetchall())
    return job in last and last[job] > last.get(upstream, 0)


PROFILE = False
RETRYABLE = {1205, 1213}  # 잠금 대기 시간 초과, 교착 상태


def build_with_retry(conn, season, attempts=3):
    for attempt in range(1, attempts + 1):
        try:
            return build_season(conn, season)
        except pymysql.err.OperationalError as e:
            conn.rollback()
            if e.args[0] not in RETRYABLE or attempt == attempts:
                raise
            print(f"{season}: 잠금 충돌로 다시 시도 ({attempt}/{attempts - 1})", file=sys.stderr)
            time.sleep(attempt)


def run(season, conn=None):
    conn = conn or connect()
    started = datetime.now()
    try:
        times = build_with_retry(conn, season)
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM plate_appearances pa JOIN games g ON g.id = pa.game_id "
                        "WHERE g.league = %s AND g.season = %s AND g.source_game_id IS NOT NULL", (LEAGUE, season))
            rows = cur.fetchone()[0]
        conn.commit()
    except Exception as e:
        conn.rollback()
        record(conn, season, "FAILED", started, error=f"{type(e).__name__}: {e}")
        print(f"{season}: 실패 - {e}", file=sys.stderr)
        return False
    record(conn, season, "SUCCESS", started, rows=rows)
    print(f"{season}: 타석 {rows:,}개 변환 ({(datetime.now() - started).total_seconds():.0f}초)")
    if PROFILE:
        print(f"{season}: " + ", ".join(f"{k} {v:.1f}초" for k, v in times.items()))
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("seasons", nargs="*", type=int, default=[])
    parser.add_argument("--profile", action="store_true", help="단계별 소요 시간 출력")
    parser.add_argument("--force", action="store_true", help="원본이 그대로여도 다시 변환")
    args = parser.parse_args()
    PROFILE = args.profile
    conn = connect()
    require_tables(conn, "raw_pitches", "games", "plate_appearances", "pitches", "people")
    seasons = args.seasons or sorted(SHA256)
    if not args.force:
        skipped = [s for s in seasons if up_to_date(conn, s)]
        for s in skipped:
            print(f"{s}: 원본이 그대로라 건너뜀")
        seasons = [s for s in seasons if s not in skipped]
    if not seasons:
        sys.exit(0)
    # 선수는 시즌을 가리지 않는 차원이라 먼저 한 번만 갱신한다 (시즌 변환끼리 같은 행을 다투지 않게).
    refresh_people(conn)
    with ThreadPoolExecutor(len(seasons)) as pool:
        results = list(pool.map(run, seasons))
    sys.exit(0 if all(results) else 1)

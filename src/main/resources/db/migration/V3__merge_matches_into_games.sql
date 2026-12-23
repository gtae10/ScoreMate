-- V3: 앱의 matches를 games로 합친다. 경기는 games 한 곳에만 있고, 앱(JPA Match 엔티티)과 파이프라인이 같은 행을 쓴다.
-- 10초마다 바뀌는 실시간 상태는 game_live_states로 분리해 경기 목록·분석 쿼리가 넓은 행을 읽지 않게 한다.
-- 설계 근거는 docs/schema-design.md 9번.
-- 주의: MySQL은 DDL을 트랜잭션으로 묶지 않아 중간에 실패하면 앞부분만 적용된 채 남는다. 실패하면 앞부분을 되돌린 뒤 다시 적용한다.

-- 1. games를 앱 엔티티가 쓸 수 있게 넓힌다 ----------------------------------------
-- JPA 엔티티의 타입(enum 문자열, Integer)과 맞춰야 Hibernate validate를 통과한다. 행이 수천 개라 크기 차이는 무시할 만하다.
ALTER TABLE games
  MODIFY league ENUM('BUNDESLIGA','EPL','KBO','K_LEAGUE','LA_LIGA','LIGUE_1','SERIE_A') NOT NULL,
  MODIFY season INT NOT NULL,
  MODIFY doubleheader_no INT NOT NULL DEFAULT 0 COMMENT '0: 단일 경기, 1/2: 더블헤더 1/2차전',
  MODIFY source_game_id VARCHAR(20) NULL COMMENT '공개 데이터셋(파이프라인)의 경기 id',
  MODIFY home_score INT NULL COMMENT '최종 점수(진행 중이면 현재 점수). 타석 득점의 합과 같다 (의도적 중복 저장)',
  MODIFY away_score INT NULL,
  MODIFY innings INT NULL,
  ADD COLUMN start_time TIME NULL AFTER game_date,
  ADD COLUMN status ENUM('CANCELLED','FINISHED','LIVE','POSTPONED','SCHEDULED') NOT NULL DEFAULT 'SCHEDULED' AFTER doubleheader_no,
  ADD COLUMN external_id VARCHAR(100) NULL COMMENT 'KBO 크롤러의 경기 id (날짜_홈_원정)' AFTER source_game_id,
  ADD COLUMN stadium VARCHAR(30) NULL,
  ADD COLUMN win_pitcher VARCHAR(30) NULL,
  ADD COLUMN lose_pitcher VARCHAR(30) NULL,
  ADD COLUMN away_starting_pitcher VARCHAR(30) NULL,
  ADD COLUMN home_starting_pitcher VARCHAR(30) NULL,
  ADD COLUMN away_innings VARCHAR(60) NULL COMMENT '이닝별 점수, 쉼표 구분',
  ADD COLUMN home_innings VARCHAR(60) NULL,
  ADD COLUMN away_hits INT NULL,
  ADD COLUMN home_hits INT NULL,
  ADD COLUMN away_errors INT NULL,
  ADD COLUMN home_errors INT NULL,
  ADD COLUMN cancel_reason VARCHAR(30) NULL,
  ADD COLUMN created_at DATETIME(6) NULL,
  ADD COLUMN updated_at DATETIME(6) NULL,
  ADD UNIQUE KEY uk_games_external (external_id);

-- 파이프라인이 넣은 경기는 모두 끝난 경기다.
UPDATE games SET status = 'FINISHED' WHERE source_game_id IS NOT NULL;

-- 2. 실시간 상태 (경기와 1:1, 진행 중이었던 경기에만 행이 있다) ------------------------
CREATE TABLE game_live_states (
  game_id              BIGINT        NOT NULL,
  live_inning          VARCHAR(20)   NULL,
  current_batter       VARCHAR(30)   NULL,
  away_current_pitcher VARCHAR(30)   NULL,
  home_current_pitcher VARCHAR(30)   NULL,
  live_text_feed       VARCHAR(2000) NULL COMMENT '최근 문자중계, 최신이 맨 앞',
  runner_on_first      BIT(1)        NULL,
  runner_on_second     BIT(1)        NULL,
  runner_on_third      BIT(1)        NULL,
  ball_count           INT           NULL,
  strike_count         INT           NULL,
  out_count            INT           NULL,
  live_pitcher         VARCHAR(30)   NULL,
  live_catcher         VARCHAR(30)   NULL,
  live_first_base      VARCHAR(30)   NULL,
  live_second_base     VARCHAR(30)   NULL,
  live_third_base      VARCHAR(30)   NULL,
  live_shortstop       VARCHAR(30)   NULL,
  live_left_fielder    VARCHAR(30)   NULL,
  live_center_fielder  VARCHAR(30)   NULL,
  live_right_fielder   VARCHAR(30)   NULL,
  PRIMARY KEY (game_id),
  CONSTRAINT fk_live_game FOREIGN KEY (game_id) REFERENCES games (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 3. 기존 matches 행을 옮긴다 ------------------------------------------------------
-- 같은 경기가 이미 games에 있으면(파이프라인) 그 행에 합치고, 없으면 새로 만든다.
-- 크롤러는 더블헤더를 구분하지 못했으므로 0(단일 경기)으로 본다. 구단 이름을 모르면 JOIN에서 빠지므로 아래에서 확인한다.
INSERT INTO games (league, season, game_date, start_time, home_team_id, away_team_id, doubleheader_no, status,
                   external_id, home_score, away_score, stadium, win_pitcher, lose_pitcher,
                   away_starting_pitcher, home_starting_pitcher, away_innings, home_innings,
                   away_hits, home_hits, away_errors, home_errors, cancel_reason, created_at, updated_at)
SELECT * FROM (
  SELECT m.league, YEAR(m.match_date) season, DATE(m.match_date) game_date, TIME(m.match_date) start_time,
         h.id home_team_id, a.id away_team_id, 0 doubleheader_no, m.status, m.external_id,
         m.home_score, m.away_score, m.stadium, m.win_pitcher, m.lose_pitcher,
         m.away_starting_pitcher, m.home_starting_pitcher, m.away_innings, m.home_innings,
         m.away_hits, m.home_hits, m.away_errors, m.home_errors, m.cancel_reason, m.created_at, m.updated_at
  FROM matches m
  JOIN teams h ON h.league = m.league AND h.name = m.home_team
  JOIN teams a ON a.league = m.league AND a.name = m.away_team
) src
ON DUPLICATE KEY UPDATE start_time = src.start_time, external_id = src.external_id,
  stadium = COALESCE(games.stadium, src.stadium), win_pitcher = COALESCE(games.win_pitcher, src.win_pitcher),
  lose_pitcher = COALESCE(games.lose_pitcher, src.lose_pitcher),
  away_starting_pitcher = src.away_starting_pitcher, home_starting_pitcher = src.home_starting_pitcher,
  away_errors = src.away_errors, home_errors = src.home_errors, cancel_reason = src.cancel_reason,
  created_at = src.created_at, updated_at = src.updated_at;

-- 옛 matches.id -> games.id 대응표
CREATE TEMPORARY TABLE match_game_map (
  match_id BIGINT NOT NULL PRIMARY KEY,
  game_id  BIGINT NOT NULL
)
SELECT m.id match_id, g.id game_id
FROM matches m
JOIN teams h ON h.league = m.league AND h.name = m.home_team
JOIN games g ON g.league = m.league AND g.game_date = DATE(m.match_date) AND g.home_team_id = h.id
            AND g.doubleheader_no = 0;

-- 옮기지 못한 경기가 있으면(모르는 구단 이름) 여기서 멈춘다: PRIMARY KEY에 NULL을 넣어 실패시킨다.
-- (MySQL은 한 문장에서 임시 테이블을 두 번 열 수 없어 개수를 변수에 먼저 담는다)
SET @unmapped_matches = (SELECT COUNT(*) FROM matches) - (SELECT COUNT(*) FROM match_game_map);
INSERT INTO match_game_map (match_id, game_id) SELECT NULL, NULL FROM DUAL WHERE @unmapped_matches <> 0;

INSERT INTO game_live_states
SELECT mg.game_id, m.live_inning, m.current_batter, m.away_current_pitcher, m.home_current_pitcher, m.live_text_feed,
       m.runner_on_first, m.runner_on_second, m.runner_on_third, m.ball_count, m.strike_count, m.out_count,
       m.live_pitcher, m.live_catcher, m.live_first_base, m.live_second_base, m.live_third_base,
       m.live_shortstop, m.live_left_fielder, m.live_center_fielder, m.live_right_fielder
FROM matches m JOIN match_game_map mg ON mg.match_id = m.id
WHERE COALESCE(m.live_inning, m.current_batter, m.away_current_pitcher, m.home_current_pitcher, m.live_text_feed,
               m.ball_count, m.strike_count, m.out_count, m.live_pitcher) IS NOT NULL
   OR m.runner_on_first OR m.runner_on_second OR m.runner_on_third;

-- 4. 예측·직관 모임이 games를 가리키게 한다 -------------------------------------------
-- 컬럼 이름 match_id는 앱 도메인 용어(Match)라 그대로 둔다.
ALTER TABLE predictions DROP FOREIGN KEY FK5gyk6l61eh61hmb9u1mr6hd7v;
ALTER TABLE meetups DROP FOREIGN KEY FKm8awy00q1p495n3wc5rurge1e;
UPDATE predictions p JOIN match_game_map mg ON mg.match_id = p.match_id SET p.match_id = mg.game_id;
UPDATE meetups t JOIN match_game_map mg ON mg.match_id = t.match_id SET t.match_id = mg.game_id;
ALTER TABLE predictions ADD CONSTRAINT fk_predictions_game FOREIGN KEY (match_id) REFERENCES games (id);
ALTER TABLE meetups ADD CONSTRAINT fk_meetups_game FOREIGN KEY (match_id) REFERENCES games (id);

DROP TEMPORARY TABLE match_game_map;
DROP TABLE matches;

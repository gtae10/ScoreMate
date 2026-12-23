-- V2: 원본(raw_pitches)을 정규화한 핵심 테이블. 설계 근거는 docs/schema-design.md.
-- 데이터는 pipeline/build_core.py가 raw_pitches에서 만든다.

-- 1. 공통 차원 ---------------------------------------------------------------

-- 데이터 소스가 쓰는 구단 코드. 프랜차이즈 단위라 구단명이 바뀌어도 유지된다 (SK -> SSG).
ALTER TABLE teams
  ADD COLUMN code VARCHAR(10) NULL AFTER short_name,
  ADD UNIQUE KEY uk_teams_league_code (league, code);

INSERT INTO teams (league, name, short_name, code, external_id, created_at, updated_at) VALUES
  ('KBO', '삼성', 'SAMSUNG', 'SS', 'SAMSUNG', NOW(6), NOW(6)),
  ('KBO', 'KT',   'KT',      'KT', 'KT',      NOW(6), NOW(6)),
  ('KBO', 'KIA',  'KIA',     'HT', 'KIA',     NOW(6), NOW(6)),
  ('KBO', 'LG',   'LG',      'LG', 'LG',      NOW(6), NOW(6)),
  ('KBO', '두산', 'DOOSAN',  'OB', 'DOOSAN',  NOW(6), NOW(6)),
  ('KBO', 'SSG',  'SSG',     'SK', 'SSG',     NOW(6), NOW(6)),
  ('KBO', '롯데', 'LOTTE',   'LT', 'LOTTE',   NOW(6), NOW(6)),
  ('KBO', 'NC',   'NC',      'NC', 'NC',      NOW(6), NOW(6)),
  ('KBO', '한화', 'HANWHA',  'HH', 'HANWHA',  NOW(6), NOW(6)),
  ('KBO', '키움', 'KIWOOM',  'WO', 'KIWOOM',  NOW(6), NOW(6))
AS new ON DUPLICATE KEY UPDATE code = new.code;

-- 선수. 동명이인이 있어 이름이 아닌 소스의 선수 코드로 식별한다.
-- 투수와 타자를 겸한 선수가 있어 포지션은 두지 않는다 (기록에서 판단).
CREATE TABLE people (
  id        BIGINT      NOT NULL AUTO_INCREMENT,
  source_id VARCHAR(10) NOT NULL COMMENT '데이터 소스의 선수 코드 (pcode)',
  name      VARCHAR(30) NULL     COMMENT '가장 최근 경기의 이름. 타석에 안 선 대주자는 이름이 없다',
  PRIMARY KEY (id),
  UNIQUE KEY uk_people_source (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE games (
  id              BIGINT      NOT NULL AUTO_INCREMENT,
  league          VARCHAR(20) NOT NULL,
  season          SMALLINT    NOT NULL,
  game_date       DATE        NOT NULL,
  home_team_id    BIGINT      NOT NULL,
  away_team_id    BIGINT      NOT NULL,
  doubleheader_no TINYINT     NOT NULL COMMENT '0: 단일 경기, 1/2: 더블헤더 1/2차전',
  source_game_id  VARCHAR(20) NOT NULL,
  home_score      TINYINT     NOT NULL COMMENT '최종 점수. 타석 득점의 합과 같다 (의도적 중복 저장)',
  away_score      TINYINT     NOT NULL,
  innings         TINYINT     NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_games_source (source_game_id),
  UNIQUE KEY uk_games_natural (league, game_date, home_team_id, doubleheader_no),
  KEY idx_games_season (season),
  CONSTRAINT fk_games_home FOREIGN KEY (home_team_id) REFERENCES teams (id),
  CONSTRAINT fk_games_away FOREIGN KEY (away_team_id) REFERENCES teams (id),
  CONSTRAINT ck_games_teams CHECK (home_team_id <> away_team_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2. 코드 테이블 -------------------------------------------------------------

-- 타석 결과. 타수/안타/루타 플래그로 타격 기록을 조인만으로 집계한다.
CREATE TABLE event_types (
  code        VARCHAR(25) NOT NULL,
  name_ko     VARCHAR(20) NOT NULL,
  is_at_bat   BOOLEAN     NOT NULL,
  is_hit      BOOLEAN     NOT NULL,
  total_bases TINYINT     NOT NULL,
  PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO event_types VALUES
  ('single',               '1루타',     TRUE,  TRUE,  1),
  ('double',               '2루타',     TRUE,  TRUE,  2),
  ('triple',               '3루타',     TRUE,  TRUE,  3),
  ('home_run',             '홈런',      TRUE,  TRUE,  4),
  ('walk',                 '볼넷',      FALSE, FALSE, 0),
  ('hit_by_pitch',         '몸에 맞는 공', FALSE, FALSE, 0),
  ('strikeout',            '삼진',      TRUE,  FALSE, 0),
  ('field_out',            '필드 아웃',  TRUE,  FALSE, 0),
  ('double_play',          '병살',      TRUE,  FALSE, 0),
  ('triple_play',          '삼중살',    TRUE,  FALSE, 0),
  ('sac_bunt',             '희생번트',   FALSE, FALSE, 0),
  ('sac_fly',              '희생플라이', FALSE, FALSE, 0),
  ('field_error',          '실책 출루',  TRUE,  FALSE, 0),
  ('fielders_choice',      '야수선택',   TRUE,  FALSE, 0),
  ('catcher_interference', '포수 방해',  FALSE, FALSE, 0);

-- 투구 결과. statcast_type(B/S/X)은 결과 코드로 정해지므로 투구 행에 따로 두지 않는다.
CREATE TABLE pitch_results (
  code          CHAR(1)     NOT NULL,
  name_ko       VARCHAR(10) NOT NULL,
  statcast_type CHAR(1)     NOT NULL,
  is_swing      BOOLEAN     NOT NULL,
  PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO pitch_results VALUES
  ('B', '볼',        'B', FALSE),
  ('T', '스트라이크', 'S', FALSE),
  ('S', '헛스윙',     'S', TRUE),
  ('F', '파울',       'S', TRUE),
  ('V', '번트 헛스윙', 'S', TRUE),
  ('W', '번트 파울',   'S', TRUE),
  ('H', '타격',       'X', TRUE);

CREATE TABLE pitch_types (
  code    CHAR(2)     NOT NULL,
  name_en VARCHAR(20) NOT NULL,
  PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO pitch_types VALUES
  ('FF', '4-Seam Fastball'), ('SI', 'Sinker'), ('FC', 'Cutter'), ('SL', 'Slider'),
  ('ST', 'Sweeper'), ('SV', 'Slurve'), ('CU', 'Curveball'), ('CH', 'Changeup'),
  ('FO', 'Forkball'), ('KN', 'Knuckleball');

-- 3. 야구 사실 테이블 ----------------------------------------------------------

-- 타석. 상황(아웃/주자/점수)은 타석 시작 시점, *_after는 타석 종료 시점.
-- 공격 팀은 games + is_bottom으로 정해지므로 저장하지 않는다.
CREATE TABLE plate_appearances (
  game_id           BIGINT      NOT NULL,
  pa_no             SMALLINT    NOT NULL COMMENT '경기 내 타석 순번 (1부터)',
  inning            TINYINT     NOT NULL,
  is_bottom         BOOLEAN     NOT NULL COMMENT 'FALSE: 초(원정 공격), TRUE: 말(홈 공격)',
  batter_id         BIGINT      NOT NULL COMMENT '타석 결과가 기록된 타자',
  pitcher_id        BIGINT      NOT NULL COMMENT '타석 마지막 투구의 투수',
  outs_before       TINYINT     NOT NULL,
  runner_1b_id      BIGINT      NULL,
  runner_2b_id      BIGINT      NULL,
  runner_3b_id      BIGINT      NULL,
  home_score_before TINYINT     NOT NULL,
  away_score_before TINYINT     NOT NULL,
  event_code        VARCHAR(25) NULL COMMENT '타석이 끝나기 전에 이닝이 끝나면 NULL',
  runs_scored       TINYINT     NOT NULL COMMENT '타석 중 공격 팀 득점 (폭투, 홈스틸 포함)',
  outs_after        TINYINT     NOT NULL,
  runner_1b_after_id BIGINT     NULL,
  runner_2b_after_id BIGINT     NULL,
  runner_3b_after_id BIGINT     NULL,
  PRIMARY KEY (game_id, pa_no),
  CONSTRAINT fk_pa_game    FOREIGN KEY (game_id)    REFERENCES games (id) ON DELETE CASCADE,
  CONSTRAINT fk_pa_batter  FOREIGN KEY (batter_id)  REFERENCES people (id),
  CONSTRAINT fk_pa_pitcher FOREIGN KEY (pitcher_id) REFERENCES people (id),
  CONSTRAINT fk_pa_r1      FOREIGN KEY (runner_1b_id) REFERENCES people (id),
  CONSTRAINT fk_pa_r2      FOREIGN KEY (runner_2b_id) REFERENCES people (id),
  CONSTRAINT fk_pa_r3      FOREIGN KEY (runner_3b_id) REFERENCES people (id),
  CONSTRAINT fk_pa_r1a     FOREIGN KEY (runner_1b_after_id) REFERENCES people (id),
  CONSTRAINT fk_pa_r2a     FOREIGN KEY (runner_2b_after_id) REFERENCES people (id),
  CONSTRAINT fk_pa_r3a     FOREIGN KEY (runner_3b_after_id) REFERENCES people (id),
  CONSTRAINT fk_pa_event   FOREIGN KEY (event_code) REFERENCES event_types (code),
  CONSTRAINT ck_pa_outs CHECK (outs_before BETWEEN 0 AND 2 AND outs_after BETWEEN 0 AND 3)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 투구. 고의4구처럼 투구 없는 타석은 행이 없다.
-- 투수/타자/타석 방향은 타석 중에도 바뀔 수 있어 투구마다 둔다.
CREATE TABLE pitches (
  game_id           BIGINT   NOT NULL,
  pa_no             SMALLINT NOT NULL,
  pitch_no          TINYINT  NOT NULL COMMENT '타석 내 투구 순번 (1부터, 기록 누락으로 빠진 번호가 있다)',
  pitcher_id        BIGINT   NOT NULL,
  batter_id         BIGINT   NOT NULL,
  stand             CHAR(1)  NULL,
  balls             TINYINT  NOT NULL COMMENT '투구 직전 볼카운트',
  strikes           TINYINT  NOT NULL,
  result_code       CHAR(1)  NULL,
  pitch_type        CHAR(2)  NULL,
  release_speed_kmh SMALLINT NULL,
  plate_x           DOUBLE   NULL COMMENT '단위: ft (PITCHf/x 관례)',
  plate_z           DOUBLE   NULL,
  sz_top            DOUBLE   NULL,
  sz_bot            DOUBLE   NULL,
  release_pos_x     DOUBLE   NULL,
  release_pos_y     DOUBLE   NULL,
  release_pos_z     DOUBLE   NULL,
  vx0               DOUBLE   NULL,
  vy0               DOUBLE   NULL,
  vz0               DOUBLE   NULL,
  ax                DOUBLE   NULL,
  ay                DOUBLE   NULL,
  az                DOUBLE   NULL,
  PRIMARY KEY (game_id, pa_no, pitch_no),
  CONSTRAINT fk_pitch_pa      FOREIGN KEY (game_id, pa_no) REFERENCES plate_appearances (game_id, pa_no) ON DELETE CASCADE,
  CONSTRAINT fk_pitch_pitcher FOREIGN KEY (pitcher_id) REFERENCES people (id),
  CONSTRAINT fk_pitch_batter  FOREIGN KEY (batter_id)  REFERENCES people (id),
  CONSTRAINT fk_pitch_result  FOREIGN KEY (result_code) REFERENCES pitch_results (code),
  CONSTRAINT fk_pitch_type    FOREIGN KEY (pitch_type)  REFERENCES pitch_types (code),
  CONSTRAINT ck_pitch_count CHECK (balls BETWEEN 0 AND 3 AND strikes BETWEEN 0 AND 2)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 변환 작업도 같은 이력 테이블에 남긴다.
ALTER TABLE ingest_runs
  ADD COLUMN job VARCHAR(30) NOT NULL DEFAULT 'load_raw' AFTER id,
  DROP KEY idx_ingest_runs_season,
  ADD KEY idx_ingest_runs_job (job, season, status);

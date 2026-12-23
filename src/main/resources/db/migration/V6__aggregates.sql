-- 집계 계층. 핵심 테이블(plate_appearances, pitches)에서 시즌 단위로 통째로 다시 만든다
-- (pipeline/build_aggregates.py). 직접 고치지 않는다. 비율(타율 등)은 저장하지 않고 조회할 때 계산한다.

-- 시즌별 타자 기록. 타석 결과(event_code)가 있는 타석만 센다 (도루 실패 등으로 끝난 타석은 제외).
CREATE TABLE season_batting (
  season    SMALLINT NOT NULL,
  batter_id BIGINT   NOT NULL,
  games     SMALLINT NOT NULL COMMENT '타석에 선 경기 수',
  pa        SMALLINT NOT NULL COMMENT '타석',
  ab        SMALLINT NOT NULL COMMENT '타수',
  h         SMALLINT NOT NULL,
  doubles   SMALLINT NOT NULL,
  triples   SMALLINT NOT NULL,
  hr        SMALLINT NOT NULL,
  bb        SMALLINT NOT NULL COMMENT '볼넷 (고의4구 포함)',
  hbp       SMALLINT NOT NULL,
  so        SMALLINT NOT NULL,
  sf        SMALLINT NOT NULL,
  sh        SMALLINT NOT NULL,
  gdp       SMALLINT NOT NULL COMMENT '병살·삼중살',
  PRIMARY KEY (season, batter_id),
  CONSTRAINT fk_sbat_batter FOREIGN KEY (batter_id) REFERENCES people (id)
);

-- 시즌별 투수 기록. 실점은 자책 구분 없이 타석 중 들어온 모든 점수다.
CREATE TABLE season_pitching (
  season     SMALLINT NOT NULL,
  pitcher_id BIGINT   NOT NULL,
  games      SMALLINT NOT NULL,
  bf         SMALLINT NOT NULL COMMENT '상대 타자 (타석 결과가 있는 타석)',
  outs       SMALLINT NOT NULL COMMENT '잡은 아웃 (이닝 = outs / 3)',
  h          SMALLINT NOT NULL,
  hr         SMALLINT NOT NULL,
  bb         SMALLINT NOT NULL,
  hbp        SMALLINT NOT NULL,
  so         SMALLINT NOT NULL,
  runs       SMALLINT NOT NULL COMMENT '실점 (비자책 포함)',
  pitches    MEDIUMINT NOT NULL COMMENT '투구 수 (투구 기록이 있는 것만)',
  PRIMARY KEY (season, pitcher_id),
  CONSTRAINT fk_spit_pitcher FOREIGN KEY (pitcher_id) REFERENCES people (id)
);

-- 득점 기대값 표 (RE24): 아웃 수와 주자 상황별로, 그 타석부터 이닝이 끝날 때까지 평균 몇 점이 나는지.
-- 3아웃으로 끝난 이닝만 쓴다 (끝내기·말 공격 없는 9회처럼 중간에 끝난 이닝은 뒤의 득점을 알 수 없다).
CREATE TABLE run_expectancy (
  season     SMALLINT NOT NULL,
  outs       TINYINT  NOT NULL COMMENT '0~2',
  bases      TINYINT  NOT NULL COMMENT '주자 비트: 1루=1, 2루=2, 3루=4 (0~7)',
  pa_count   INT      NOT NULL COMMENT '이 상황에서 시작한 타석 수',
  runs_total INT      NOT NULL COMMENT '그 타석부터 이닝 끝까지 난 점수의 합',
  PRIMARY KEY (season, outs, bases),
  CONSTRAINT chk_re_outs CHECK (outs BETWEEN 0 AND 2),
  CONSTRAINT chk_re_bases CHECK (bases BETWEEN 0 AND 7)
);

-- 구종별 리그 평균. 구종 기록이 없는 투구는 빠진다.
CREATE TABLE season_pitch_types (
  season          SMALLINT NOT NULL,
  pitch_type      CHAR(2)  NOT NULL,
  pitches         INT      NOT NULL,
  speed_pitches   INT      NOT NULL COMMENT '구속 기록이 있는 투구 수',
  speed_sum_kmh   INT      NOT NULL COMMENT '평균 구속 = speed_sum_kmh / speed_pitches',
  swings          INT      NOT NULL,
  whiffs          INT      NOT NULL COMMENT '헛스윙 (번트 헛스윙 포함)',
  called_strikes  INT      NOT NULL,
  balls           INT      NOT NULL,
  in_play         INT      NOT NULL,
  PRIMARY KEY (season, pitch_type),
  CONSTRAINT fk_spt_type FOREIGN KEY (pitch_type) REFERENCES pitch_types (code)
);

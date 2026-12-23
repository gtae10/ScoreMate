-- 경기별 선발 투수와 그 경기 이전 기록. 경기 전 예측 모델(elo_sp)의 입력이며 경기 상세 화면에도 보여 준다.
-- pipeline/predictions.py가 만든다 (각 팀 1회 첫 타석의 투수 = 선발). 매번 지우고 다시 넣는다.
CREATE TABLE game_starters (
  game_id      BIGINT       NOT NULL,
  side         ENUM('HOME', 'AWAY') NOT NULL,
  pitcher_name VARCHAR(40)  NULL,
  prior_pa     INT          NOT NULL COMMENT '이 경기 날짜 이전에 상대한 타석 수 (데이터 범위 2023~)',
  k_rate       DOUBLE       NULL COMMENT '이전 기록의 삼진 비율 (이전 기록이 없으면 NULL)',
  bb_rate      DOUBLE       NULL COMMENT '볼넷·몸에 맞는 공 비율',
  hr_rate      DOUBLE       NULL COMMENT '피홈런 비율',
  fip_pa       DOUBLE       NOT NULL COMMENT '타석당 FIP 계열 값, 리그 평균 쪽으로 당김 (낮을수록 좋음)',
  rest_days    SMALLINT     NOT NULL COMMENT '직전 선발 등판 후 지난 날 (15일 이상은 15)',
  PRIMARY KEY (game_id, side),
  CONSTRAINT fk_gs_game FOREIGN KEY (game_id) REFERENCES games (id)
);

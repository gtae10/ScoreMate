-- 선수별 승리 기여도(WPA) 시즌 합계. pipeline/predictions.py가 경기 중 승리 확률(pa_win_probs)로 만든다.
-- 타석 하나의 WPA = 다음 타석 시작 때 홈 승률 - 이 타석 시작 때 홈 승률 (마지막 타석은 경기 결과: 승 1, 패 0, 무 0.5).
-- 공격팀 타자는 자기 팀 쪽으로 움직인 만큼 +, 그 타석의 투수는 같은 값의 반대 부호를 받는다.
-- 매번 지우고 다시 넣는다 (최신 경기 중 모델 기준).
CREATE TABLE season_wpa (
  season           SMALLINT     NOT NULL,
  role             ENUM('BATTER', 'PITCHER') NOT NULL,
  person_id        BIGINT       NOT NULL,
  team_id          BIGINT       NULL COMMENT '그 시즌 타석(투수는 상대 타석)이 가장 많은 팀',
  pa               INT          NOT NULL COMMENT '타석 수 (투수는 상대한 타석 수)',
  wpa              DOUBLE       NOT NULL COMMENT '시즌 합계, 1.0 = 1승만큼',
  wpa_plus         DOUBLE       NOT NULL COMMENT '+였던 타석의 합',
  wpa_minus        DOUBLE       NOT NULL COMMENT '-였던 타석의 합',
  best_game_id     BIGINT       NULL COMMENT 'WPA가 가장 컸던 타석',
  best_pa_no       SMALLINT     NULL,
  best_wpa         DOUBLE       NULL,
  model_version_id INT          NOT NULL,
  PRIMARY KEY (season, role, person_id),
  KEY idx_wpa_rank (season, role, wpa),
  CONSTRAINT fk_wpa_person FOREIGN KEY (person_id) REFERENCES people (id),
  CONSTRAINT fk_wpa_model FOREIGN KEY (model_version_id) REFERENCES model_versions (id) ON DELETE CASCADE
);

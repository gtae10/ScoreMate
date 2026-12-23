-- 모델 예측 저장. 사용자 투표형 예측(V5에서 삭제) 대신, 모델이 낸 확률을 버전별로 남기고 실제 결과로 채점한다.
-- pipeline/predictions.py가 만든다. 같은 모델·버전은 지우고 다시 넣는다.

CREATE TABLE model_versions (
  id         INT          NOT NULL AUTO_INCREMENT,
  name       VARCHAR(40)  NOT NULL COMMENT '모델 이름 (elo, win_prob)',
  kind       ENUM('PREGAME', 'INGAME') NOT NULL COMMENT '경기 전 예측 / 경기 중 타석별 예측',
  version    CHAR(12)     NOT NULL COMMENT '설정·학습 결과의 해시 앞 12자리',
  params     JSON         NOT NULL COMMENT '하이퍼파라미터, 학습 시즌 등',
  metrics    JSON         NULL     COMMENT '평가 결과 (평가 시즌, log loss 등)',
  created_at DATETIME(3)  NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_model_versions (name, version)
);

-- 경기 전 예측. 그 날짜 이전 경기 결과만으로 계산한 값이다 (같은 날 경기 결과는 쓰지 않는다).
CREATE TABLE game_predictions (
  model_version_id INT          NOT NULL,
  game_id          BIGINT       NOT NULL,
  home_win_prob    DOUBLE       NOT NULL COMMENT '모델 출력 그대로 (반올림하면 0/1이 되는 극단값이 생긴다)',
  home_rating      DECIMAL(7,2) NULL COMMENT '예측 시점의 홈팀 전력 점수 (Elo)',
  away_rating      DECIMAL(7,2) NULL,
  PRIMARY KEY (model_version_id, game_id),
  KEY idx_gp_game (game_id),
  CONSTRAINT fk_gp_model FOREIGN KEY (model_version_id) REFERENCES model_versions (id) ON DELETE CASCADE,
  CONSTRAINT fk_gp_game FOREIGN KEY (game_id) REFERENCES games (id)
);

-- 경기 중 타석별 홈팀 승리 확률 (그 타석이 시작될 때 상황 기준).
-- plate_appearances는 변환 때 시즌 단위로 지우고 다시 만들므로 FK를 걸지 않고 경기에만 건다.
CREATE TABLE pa_win_probs (
  model_version_id INT          NOT NULL,
  game_id          BIGINT       NOT NULL,
  pa_no            SMALLINT     NOT NULL,
  home_win_prob    DOUBLE       NOT NULL COMMENT '모델 출력 그대로 (반올림하면 0/1이 되는 극단값이 생긴다)',
  PRIMARY KEY (model_version_id, game_id, pa_no),
  KEY idx_pwp_game (game_id),
  CONSTRAINT fk_pwp_model FOREIGN KEY (model_version_id) REFERENCES model_versions (id) ON DELETE CASCADE,
  CONSTRAINT fk_pwp_game FOREIGN KEY (game_id) REFERENCES games (id)
);

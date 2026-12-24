-- 투구 단위 모델(존 안에 들어갈 확률)과 투수 제구 지표. pipeline/train_pitch_zone.py가 만든다.
ALTER TABLE model_versions
  MODIFY kind ENUM('PREGAME', 'INGAME', 'PITCH') NOT NULL COMMENT '경기 전 / 경기 중 타석별 / 투구 단위 예측';

-- 시즌 t의 값은 t-1까지로 학습한 context 모델(상황 + 타자 이력, 투수 이력 없음)로 계산한다 (학습에 안 쓴 시즌만).
-- 제구 지표 = actual - expected: 같은 상황에서 보통 투수보다 존에 얼마나 더(덜) 넣었는지.
CREATE TABLE season_pitcher_zone (
  season           SMALLINT NOT NULL,
  pitcher_id       BIGINT   NOT NULL,
  pitches          INT      NOT NULL COMMENT '위치가 기록된 투구 수 (300개 이상만 저장)',
  actual           DOUBLE   NOT NULL COMMENT '실제 존 안 비율',
  expected         DOUBLE   NOT NULL COMMENT '상황으로 본 기대 존 안 비율 (투구별 예측의 평균)',
  model_version_id INT      NOT NULL,
  PRIMARY KEY (season, pitcher_id),
  CONSTRAINT fk_spz_person FOREIGN KEY (pitcher_id) REFERENCES people (id),
  CONSTRAINT fk_spz_model FOREIGN KEY (model_version_id) REFERENCES model_versions (id) ON DELETE CASCADE
);

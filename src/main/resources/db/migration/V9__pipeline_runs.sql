-- 파이프라인 전체 실행(적재 → 변환 → 집계 → 학습 → 예측 → 검증) 이력. pipeline/orchestrate.py가 쓴다.
-- 시즌 단위 처리 결과는 기존 ingest_runs에 남고, 여기는 "언제 누가 돌렸고 어느 단계에서 멈췄나"를 남긴다.
CREATE TABLE pipeline_runs (
  id          BIGINT       NOT NULL AUTO_INCREMENT,
  runner      VARCHAR(20)  NOT NULL COMMENT 'orchestrate(직접 만든 실행기) 또는 prefect',
  trigger_by  VARCHAR(20)  NOT NULL COMMENT 'manual, schedule 등',
  options     VARCHAR(200) NULL COMMENT '실행 옵션 (force, no-check)',
  status      ENUM('RUNNING', 'SUCCESS', 'FAILED') NOT NULL,
  error       TEXT         NULL,
  started_at  DATETIME(3)  NOT NULL,
  finished_at DATETIME(3)  NULL,
  PRIMARY KEY (id),
  KEY idx_pipeline_runs_started (started_at)
);

CREATE TABLE pipeline_step_runs (
  run_id      BIGINT       NOT NULL,
  step        VARCHAR(30)  NOT NULL,
  seq         TINYINT      NOT NULL COMMENT '실행 순서',
  status      ENUM('SUCCESS', 'FAILED', 'SKIPPED', 'NOT_RUN') NOT NULL
              COMMENT 'SKIPPED: 바뀐 게 없어 건너뜀, NOT_RUN: 앞 단계 실패로 실행 안 함',
  attempts    TINYINT      NOT NULL DEFAULT 0,
  exit_code   SMALLINT     NULL,
  note        VARCHAR(200) NULL,
  log_tail    TEXT         NULL COMMENT '출력 마지막 부분 (전체는 pipeline/logs)',
  started_at  DATETIME(3)  NULL,
  finished_at DATETIME(3)  NULL,
  PRIMARY KEY (run_id, step),
  CONSTRAINT fk_psr_run FOREIGN KEY (run_id) REFERENCES pipeline_runs (id)
);

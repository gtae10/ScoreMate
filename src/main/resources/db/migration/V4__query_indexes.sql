-- V4: 조회 쿼리용 인덱스. 측정과 근거는 docs/query-tuning.md.
--
-- 둘 다 기존 외래 키 인덱스(fk_pa_batter, fk_pitch_pitcher)를 앞쪽 컬럼이 같은 복합 인덱스로 바꾼다.
-- MySQL은 외래 키가 자동으로 만든 인덱스를, 같은 컬럼으로 시작하는 새 인덱스가 생기면 스스로 지운다.
-- 그래서 인덱스 개수가 그대로라 적재(쓰기) 비용이 거의 늘지 않는다.

-- 타자-투수 상대 전적, 타자 시즌 기록: (타자, 투수, 결과)만 읽으면 되도록 커버링 인덱스로 만든다.
-- 기본 키(game_id, pa_no)는 보조 인덱스에 자동으로 붙어 있어 경기 조인에도 본 테이블을 읽지 않는다.
ALTER TABLE plate_appearances ADD INDEX idx_pa_batter_pitcher (batter_id, pitcher_id, event_code);

-- 투수 구종 분포: 투수 한 명의 투구만 인덱스에서 읽는다 (예전에는 시즌 투구 전체를 읽고 걸렀다).
ALTER TABLE pitches ADD INDEX idx_pitch_pitcher_mix (pitcher_id, pitch_type, result_code, release_speed_kmh);

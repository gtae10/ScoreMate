-- V5: 방향 전환 (KBO 데이터 플랫폼). 회원·직관 모임·사용자 예측과 다른 종목을 뺀다.
-- 네 테이블은 지우는 시점에 모두 비어 있었다. 예측은 사용자 투표 대신 모델 예측으로 다시 설계한다.
DROP TABLE meetup_participants;
DROP TABLE meetups;
DROP TABLE predictions;
DROP TABLE users;

-- 리그는 KBO만 남긴다. 다른 값이 있으면 MySQL이 ALTER를 거부해 데이터를 지키지 않고 멈춘다(strict 모드).
ALTER TABLE teams MODIFY league ENUM('KBO') NOT NULL;
ALTER TABLE games MODIFY league ENUM('KBO') NOT NULL;

# 2026-12 방향 전환 때 지운 것과 근거

ScoreMate(KBO 일정·소셜 앱)를 **KBO Data Lab**(데이터 플랫폼 중심)으로 바꾸면서 지운 것을 기록한다.
코드는 git 기록에서 되살릴 수 있다. 방향 전환 직전 상태는 master의 `fe3e804`(PR #1 병합)다.

결정: 2026-12-23. 사용자가 데이터 플랫폼을 중심으로, 분석 서비스는 부가 기능으로 하기로 했다.
그에 따라 직관 모임·회원·다른 종목은 빼고, 예측은 다시 설계하기로 했다.

## 코드와 스키마

| 지운 것 | 근거 | 데이터 손실 | 되살리기 |
|---|---|---|---|
| 회원 (`domain/user`, `users` 테이블) | 데이터 플랫폼에는 로그인이 필요 없다. 화면과 API는 모두 읽기 전용이다. | 없음 (지울 때 0행) | `fe3e804` |
| 직관 모임 (`domain/meetup`, `meetups`·`meetup_participants`) | 사용자 결정. 새 방향(데이터·분석)과 관계없는 소셜 기능이다. | 없음 (둘 다 0행) | `fe3e804` |
| 사용자 예측 (`domain/prediction`, `predictions`) | 회원에 묶인 투표형 예측이라 회원을 지우면 남길 수 없다. 사용자 결정대로 예측 자체는 **모델 예측으로 다시 설계**한다. | 없음 (0행) | `fe3e804` |
| 로그인·보안 (Spring Security, JWT 4개 의존성, `security/`, `SecurityConfig`, `JwtConfig`, 관련 테스트 4개 클래스·11개 테스트) | 회원이 없어 인증할 대상이 없다. 남겨 두면 쓰지 않는 비밀값(`JWT_SECRET`)과 필터만 유지해야 한다. | 없음 | `fe3e804` |
| 다른 종목 (`League`의 K리그·해외축구 6개, `Sport` enum) | 사용자 결정. K리그는 사이트가 수집을 막고 있고 공개 데이터도 없어 이미 보류했다(2026-12-21). | 없음 (KBO 외 행 0개) | `fe3e804` |
| 화면 하단 야구·축구 탭 (템플릿 6개, CSS) | 종목이 하나라 탭이 필요 없다. 탭 자리만큼 비워 둔 아래 여백(84px)도 같이 지웠다. | 없음 | `fe3e804` |
| React 화면 시안 (`src/App.jsx`, `src/main.jsx`, `src/components`, `src/data`, `src/styles.css`, `index.html`, `package.json`, `vite.config.js`) | 가짜 데이터(`mockMatches.js`)로 만든 초기 시안이다. 실제 화면은 Thymeleaf가 담당하고 이 시안은 어디서도 쓰지 않는다. 축구 탭도 들어 있었다. | 없음 (실제 데이터 없음) | `fe3e804` |

DB 테이블은 Flyway `V5__drop_social_and_other_sports.sql`로 지웠다.
같은 마이그레이션에서 리그 컬럼을 `ENUM('KBO')`로 줄였다. KBO가 아닌 값이 있었다면 MySQL이 거부해 멈췄을 것이다.

## 로컬 개발 환경 (저장소 밖)

| 지운 것 | 근거 |
|---|---|
| MySQL 바이너리 로그 1.9GB, 이후 기록도 끔 | 복제나 특정 시점 복구에 쓰는 기록인데, 이 개발 DB에는 복제본이 없다(`SHOW REPLICAS` 결과 없음). 변환할 때마다 약 1GB씩 쌓이고 있었다. |
| 옛 DB `scoremate`와 계정 `scoremate` | 테이블 19개를 `RENAME TABLE`로 `kbodatalab`에 모두 옮긴 뒤 비어 있음(0개)을 확인하고 지웠다. |
| 옛 컨테이너 `scoremate-db-1`과 볼륨 `scoremate_mysql-data` (1.6GB) | 새 볼륨으로 복사한 뒤, 새 DB에서 행 수와 Java·Python 테스트 통과를 확인하고 지웠다. 다시 만들 수 없는 데이터(구단·순위표)는 `scripts/db_backup.py`로 백업해 두었다. |
| `.env`의 `JWT_SECRET` | 로그인 기능을 지워서 쓰는 곳이 없다. |

## 이름 변경

| 대상 | 전 | 후 |
|---|---|---|
| GitHub 저장소 | `gtae10/ScoreMate` | `gtae10/kbo-data-lab` (옛 주소는 GitHub이 새 주소로 연결) |
| Java 패키지·앱 클래스 | `ScoreMate.ScoreMate`, `ScoreMateApplication` | `kbodatalab`, `KboDataLabApplication` |
| DB·계정 | `scoremate` | `kbodatalab` |
| Docker 프로젝트 | 폴더 이름(`scoremate`) | `kbo-data-lab`으로 고정 (폴더를 옮겨도 같은 볼륨을 쓴다) |
| 로컬 폴더 | `C:\Users\gamej\Desktop\ScoreMate` | `D:\kbo-data-lab` |

이미 적용된 마이그레이션 V1~V4는 고치지 않았다. 고치면 Flyway 체크섬이 깨진다. 그래서 그 파일 안의 옛 이름(`matches` 등)은 기록으로 남아 있다.

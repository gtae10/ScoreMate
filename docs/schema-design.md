# 스키마 설계

2단계(스키마 점검과 정리)의 결정과 근거를 기록한다. 스키마 자체는 `src/main/resources/db/migration`이 정본이다.

## 계층

| 계층 | 테이블 | 만드는 곳 | 역할 |
|---|---|---|---|
| 원본 | `raw_pitches`, `ingest_runs` | `pipeline/load_pitches.py` | 데이터셋을 컬럼 그대로 보존. 문제가 생기면 여기서 다시 만든다 |
| 핵심 | `people`, `games`, `plate_appearances`, `pitches` + 코드 테이블 | `pipeline/build_core.py` | 정규화한 사실 테이블. 분석과 학습은 여기를 읽는다 |
| 앱 | `game_live_states`, `players`, `player_records`, `standings`, `teams` 등 | JPA 엔티티 | 화면과 실시간 수집용. `games`는 앱과 핵심 계층이 같이 쓴다 |
| 집계 | (4단계에서 추가) | | 튜닝 측정 후 필요한 것만 만든다 |

## 핵심 테이블 ERD

```mermaid
erDiagram
    teams ||--o{ games : "home / away"
    games ||--o| game_live_states : "진행 중일 때만"
    games ||--o{ plate_appearances : ""
    plate_appearances ||--o{ pitches : ""
    people ||--o{ plate_appearances : "batter / pitcher / runners"
    people ||--o{ pitches : "pitcher / batter"
    event_types ||--o{ plate_appearances : ""
    pitch_results ||--o{ pitches : ""
    pitch_types ||--o{ pitches : ""

    teams { bigint id PK
            varchar league
            varchar code "SS, HH ..." }
    games { bigint id PK
            varchar source_game_id UK
            date game_date
            tinyint doubleheader_no
            tinyint home_score "중복 저장"
            tinyint away_score "중복 저장" }
    people { bigint id PK
             varchar source_id UK
             varchar name }
    plate_appearances { bigint game_id PK
                        smallint pa_no PK
                        boolean is_bottom
                        tinyint outs_before
                        varchar event_code FK
                        tinyint runs_scored }
    pitches { bigint game_id PK
              smallint pa_no PK
              tinyint pitch_no PK
              char result_code FK
              char pitch_type FK }
```

규모: 경기 2,880 / 타석 226,819 / 투구 882,451 / 선수 990 (2023~2026)

## 결정과 근거

### 1. 원본과 핵심을 분리했다
원본은 데이터셋이 바뀌어도 그대로 다시 받을 수 있는 "사실의 출처"로 두고, 해석이 들어간 변환은 핵심 계층에서 한다.
변환 규칙이 틀려도 원본에서 다시 만들면 되고, 원본 대비 검증(아래 6번)도 가능해진다.

### 2. 정규화 단위는 경기 → 타석 → 투구
원본 한 행(투구)에 타석과 경기 정보가 반복돼 있다. 4시즌 데이터로 실제로 바뀌는 단위를 확인해서 나눴다.

| 원본 컬럼 | 타석 안에서 값이 바뀐 타석 | 둔 곳 |
|---|---|---|
| 이닝, 초/말, 시작 아웃, 시작 주자, 결과, 득점, 종료 상황 | 0 | 타석 |
| 투수 | 216 (타석 도중 교체) | 투구 (타석에는 마지막 투구의 투수) |
| 타자 | 56 (2스트라이크 후 대타) | 투구 (타석에는 결과가 기록된 타자) |
| 타석 방향 (좌/우) | 522 | 투구 |

### 3. 선수는 이름이 아니라 소스 코드로 식별한다
두 명 이상이 같이 쓰는 이름이 40개, 이름이 바뀐 선수가 6명 있었다. `people.source_id`가 유일키이고 이름은 가장 최근 경기 기준이다.
투수와 타자를 둘 다 한 선수가 15명이라 포지션 컬럼은 두지 않았다. 타석에 서지 않은 대주자 4명은 이름이 없다.

### 4. 파생 가능한 값은 저장하지 않는다 (3정규형)
- 공격 팀: `games`의 홈/원정 + `is_bottom`으로 정해진다.
- 타석 후 점수: 시작 점수 + `runs_scored`. 단, 원본에서 타석 시작·종료 점수 차이와 `runs_scored`가 다른 타석이 13개 있다(경기 최종 점수는 모두 맞음). 그래서 득점 합계가 맞는 `runs_scored`를 기준으로 삼았다.
- Statcast 투구 분류(B/S/X), 구종 영문명: 코드 테이블(`pitch_results`, `pitch_types`)에서 조인한다.
- 투구 없는 타석(고의4구 386개)은 타석만 있고 투구 행은 없다.

### 5. 의도적인 중복 저장 (반정규화)
`games.home_score / away_score`는 타석 득점의 합이라 파생 가능하지만, 경기 목록·순위처럼 가장 자주 읽는 값이라 저장한다.
대신 변환할 때마다 합계와 같은지 검증해 어긋날 수 없게 했다.

### 6. 변환은 멱등이고 원본과 대조해야 커밋된다
시즌 단위 한 트랜잭션에서 타석·투구를 지우고 다시 만든다. `games`는 갱신(upsert)만 해서 다시 실행해도 경기 id가 유지된다.
커밋 전 검증: 경기·타석·투구 수, 타석 시작·종료 주자 수, 구단 코드, 득점 합계, 선수별 타수·안타·홈런·볼넷·삼진.
타격 기록은 원본 문자열에서 직접 센 값과 코드 테이블 조인으로 센 값을 비교해 `event_types` 매핑 실수도 잡는다.

### 7. 코드 테이블로 집계를 조인 한 번에
`event_types`에 타수·안타 여부와 루타를 두어 타율·장타율을 `SUM(is_hit) / SUM(is_at_bat)`처럼 조인만으로 계산한다.
문자열 `CASE` 문을 쿼리마다 반복하지 않아 규칙이 한 곳에 모인다.

### 8. 리그 공통 구조
`teams`, `games`, `people`은 종목과 무관하게 쓰고, 야구 전용은 `plate_appearances`와 `pitches`뿐이다.
나중에 K리그를 붙이면 `games`를 그대로 쓰고 축구 이벤트 테이블만 추가한다. 구단은 `(league, code)`로 식별한다.

### 9. 앱의 `matches`를 `games`로 합쳤다 (V3)
경기는 이제 `games` 한 곳에만 있고, 앱의 `Match` 엔티티와 파이프라인이 같은 행을 쓴다. 대시보드에 2023~2026 실제 경기가 나온다.

- **실시간 상태 분리**: 주자·볼카운트·수비·문자중계(최대 2KB)는 10초마다 바뀌는 값이라 `game_live_states`(경기와 1:1)로 뺐다.
  진행 중이었던 경기에만 행이 생기고, JPA는 `@SecondaryTable` + `@DynamicUpdate`로 바뀐 테이블·컬럼만 갱신한다.
  분석 쿼리와 변환 배치는 좁은 `games` 행만 읽는다.
- **날짜별 조회**: 예전 `matches`는 `match_date`에 인덱스가 없어 전체를 읽었다. 지금은 자연키 유일 인덱스
  `(league, game_date, home_team_id, doubleheader_no)`의 앞부분으로 찾고, 두 팀을 `join fetch`로 함께 가져와
  대시보드 한 화면이 쿼리 1번으로 끝난다(경기마다 팀을 따로 조회하는 N+1 없음).
- **출처가 둘인 경기**: 데이터셋 경기는 `source_game_id`, 크롤러 경기는 `external_id`로 식별한다. 크롤러는 자기 id로 못 찾으면
  자연키로 찾아 같은 행에 합친다. 예전의 이름 기준 중복 정리는 지웠다. 유일키가 중복을 막고, 그 정리는 더블헤더 2경기를 중복으로 지울 수 있었다.
- **팀은 외래 키**: 경기의 팀을 이름 문자열 대신 `teams`의 id로 저장한다.
- **엔티티 타입에 맞춘 컬럼**: Hibernate `validate`가 타입까지 확인해서 `games`의 점수·시즌 등은 TINYINT 대신 INT로 바꿨다. 행이 수천 개라 크기 차이는 무시할 만하다.
- **마이그레이션 안전장치**: 기존 `matches` 행을 옮기고 예측·직관 모임의 외래 키를 새 id로 바꾼다. 구단 이름을 모르는 행이 있으면 `matches`를 지우기 전에 멈춘다.
  MySQL은 DDL이 트랜잭션에 묶이지 않아 실패하면 앞부분만 남는다. 그래서 개발 DB를 복제한 DB에서 먼저 리허설하고 적용했다.

### 10. 보조 인덱스는 측정한 뒤에만 넣었다 (V4)
V2에는 기본 키와 유일·외래 키 인덱스만 두었다. 4단계에서 느린 쿼리의 실행 계획을 보고 복합 인덱스 2개를 넣었다.
두 인덱스 모두 기존 외래 키 인덱스를 대체해 인덱스 개수는 그대로다.
측정한 뒤 넣지 않은 인덱스도 있다. 측정과 근거는 [query-tuning.md](query-tuning.md)에 있다.

## 스키마 변경 관리

- Flyway가 앱 시작 때 마이그레이션을 적용한다. Hibernate는 `ddl-auto: validate`로 엔티티와 맞는지만 확인한다.
- V1은 Flyway 도입 직전 스키마 그대로다. 기존 DB는 V1을 기준점(baseline)으로 기록하고, 빈 DB는 V1부터 만든다.
- `MigrationReproducibilityTest`가 빈 DB에서 모든 마이그레이션을 적용하고 엔티티 검증까지 통과하는지 확인한다.
- Flyway 무료판은 되돌리기(undo)가 없다. 잘못된 변경은 새 버전으로 고친다.

# 쿼리 튜닝과 인덱스 설계 (4단계)

대상 데이터: KBO 2023~2026, 경기 2,880 / 타석 226,819 / 투구 882,451 (원본 882,837행).
환경: Docker MySQL 8.4, 노트북(Windows, Docker VM 4.8GB).

## 측정 방법

- **조회 쿼리**: `pipeline/bench_queries.py`. 한 번 미리 실행해 캐시를 데운 뒤 7번 재서 **중앙값**을 쓴다.
  - **읽은 행**: 세션 `Handler_read_*` 카운터의 증가분이다. 인덱스와 테이블에서 실제로 읽은 행 수다.
  - **결과 해시**: 튜닝 전후로 같아야 한다.
- **변환 배치**: `python build_core.py 2026 --profile`. 한 시즌을 단독으로 돌리며 단계별 시간을 출력한다. 단계마다 한 번씩 잰 값이라 ±5초 정도 흔들린다.
  - **결과 동일성**: `CHECKSUM TABLE games, plate_appearances, pitches`가 튜닝 전과 같은지 확인했다.
- **회귀 테스트**:
  - `test_조회_인덱스를_써도_안_써도_결과가_같다`: 측정한 쿼리마다 새 인덱스를 강제로 쓴 결과(`FORCE INDEX`)와 끈 결과(`IGNORE INDEX`)를 비교한다.
  - `MigrationReproducibilityTest`: 빈 DB에 V1~V4를 적용한 뒤의 인덱스 구성을 확인한다.

## 요약

| 대상 | 전 | 후 | 방법 |
|---|---|---|---|
| 투수 시즌 구종 분포 | 150.7 ms, 224,748행 | **16.1 ms, 7,634행** | 커버링 복합 인덱스 (V4) |
| 타자-투수 상대 전적 | 5.6 ms, 4,987행 | **2.0 ms, 78행** | 복합 인덱스 (V4) |
| 타자 시즌별 기록 | 19.1 ms | **14.8 ms** | 위 인덱스 재사용 (커버링) |
| 날짜별 경기 목록 (앱) | 5.0 ms, 2,892행 | **1.9 ms, 15행** | 자연키 인덱스 (V3 병합 때) |
| 변환 배치, 한 시즌 | 86초 | **50초** | 윈도 함수 → 기본 키 MIN/MAX, MySQL 메모리 설정 |
| 변환 배치, 전체 4시즌 (동시) | 3분 11초 | **1분 49초** | 위와 같음 |
| 풀카운트 구종별 결과 | 140 ms | 그대로 | 인덱스 후보를 **넣지 않음** (아래 4번) |
| 선수 갱신 | 17.2초 | 그대로 | 한 번 스캔 버전이 **더 느려서 넣지 않음** (아래 6번) |

조회 쿼리의 전/후는 V3 스키마와 V4 스키마에서 같은 설정(버퍼 풀 128MB)으로 잰 값이다.

---

## 1. 투수 시즌 구종 분포 — 150.7 ms → 16.1 ms

```sql
SELECT p.pitch_type, COUNT(*), AVG(p.release_speed_kmh), SUM(r.is_swing), ...
FROM pitches p JOIN games g ON g.id = p.game_id LEFT JOIN pitch_results r ON r.code = p.result_code
WHERE p.pitcher_id = ? AND g.season = ? GROUP BY p.pitch_type
```

- **문제**: 2025 시즌 최다 투구 투수 한 명(3,037구)을 보려고 투구 22만 4천 행을 읽었다.
- **원인**: 외래 키가 만든 `pitcher_id` 단일 인덱스는 구종과 구속을 보려면 행마다 본 테이블을 다시 읽어야 한다(투수 전체 약 4,600구).
  그래서 옵티마이저는 비용을 비교해 시즌의 경기 720개로 투구를 기본 키 범위 조회하고 투수 조건으로 거르는 계획을 골랐다.
  ```
  Covering index lookup on g using idx_games_season (season=2025)
    -> Filter: (p.pitcher_id = 463)
       -> Index lookup on p using PRIMARY (game_id=g.id)        -- 시즌 투구 전부
  ```
- **해결**: `idx_pitch_pitcher_mix (pitcher_id, pitch_type, result_code, release_speed_kmh)`.
  쿼리가 쓰는 컬럼이 모두 인덱스에 있고, 보조 인덱스에는 기본 키(`game_id, …`)가 자동으로 붙어 있어 경기 조인도 인덱스만으로 된다.
  ```
  Covering index lookup on p using idx_pitch_pitcher_mix (pitcher_id=463)
    -> Single-row index lookup on g using PRIMARY (id=p.game_id)  -- Filter: season = 2025
  ```
  결과가 구종 순서로 나와서 집계용 임시 테이블도 없어졌다(`Aggregate using temporary table` → `Group aggregate`).

## 2. 타자-투수 상대 전적 — 5.6 ms → 2.0 ms, 읽은 행 4,987 → 78

```sql
SELECT COUNT(*), SUM(e.is_at_bat), SUM(e.is_hit), ... FROM plate_appearances pa
JOIN event_types e ON e.code = pa.event_code WHERE pa.batter_id = ? AND pa.pitcher_id = ?
```

- **문제**: 결과 타석은 48개인데 5천 행을 읽었다.
- **원인**: 단일 인덱스 두 개(`batter_id` 2,079행, `pitcher_id` 2,811행)를 각각 읽고 교집합(index merge)했다.
- **해결**: `idx_pa_batter_pitcher (batter_id, pitcher_id, event_code)`. 두 조건을 인덱스 한 번으로 찾고, 결과 코드까지 인덱스에 있어 본 테이블을 읽지 않는다.

## 3. 타자 시즌별 기록 — 19.1 ms → 14.8 ms (인덱스 추가 없음)

- 2번 인덱스의 앞 컬럼이 `batter_id`라 이 쿼리도 같은 인덱스를 쓴다.
- 읽는 행 수는 비슷하다(약 6,200 → 6,800). 줄어든 것은 타석마다 본 테이블을 다시 읽던 비용이다.
  - 전: `Index lookup using fk_pa_batter`
  - 후: `Covering index lookup using idx_pa_batter_pitcher`
- 남은 비용은 타석마다 시즌을 보려고 하는 경기 조회(eq_ref)다. 타석에 시즌 컬럼을 중복 저장하면 없앨 수 있지만 2천 행 규모라 하지 않았다.

### V4의 쓰기 비용

새 인덱스 두 개는 기존 외래 키 인덱스(`fk_pa_batter`, `fk_pitch_pitcher`)와 앞 컬럼이 같다.
MySQL은 외래 키가 자동으로 만든 인덱스를 대신할 인덱스가 생기면 그 인덱스를 스스로 지운다. 그래서 **인덱스 개수는 그대로**다.
대신 인덱스 폭이 넓어져 한 시즌 변환이 81초에서 86초로 약 6% 늘었다. 이 정도는 받아들였다.

## 4. 넣지 않은 인덱스: 풀카운트 구종별 결과

```sql
SELECT p.pitch_type, COUNT(*), ... FROM pitches p JOIN games g ON g.id = p.game_id
WHERE p.balls = 3 AND p.strikes = 2 AND g.season = ? GROUP BY p.pitch_type
```

- **후보**: `(balls, strikes, pitch_type, result_code)` 커버링 인덱스.
- **측정**:
  - 옵티마이저는 이 인덱스를 고르지 않았다(140 → 146 ms, 측정 오차 범위).
  - `FORCE INDEX`로 강제해도 149 ms가 91 ms로 줄 뿐이다. 읽은 행은 22만 9천에서 6만 7천이 된다.
- **원인**: 시즌 조건이 `games`에 있어, 인덱스로는 **4시즌의** 풀카운트 투구를 다 읽은 뒤 시즌으로 걸러야 한다.
- **결정**: 넣지 않는다. 모든 적재에서 투구 88만 행마다 인덱스를 하나 더 갱신해야 하는 비용에 비해, 리그 전체 분석 쿼리 하나의 이득이 작다.
  이런 쿼리가 늘면 시즌별 집계 테이블(agg 계층)을 만드는 쪽이 맞다.

## 5. 변환 배치 — 한 시즌 86초 → 50초, 전체 3분 11초 → 1분 49초

단계별 시간을 출력하도록 `build_core.py --profile`을 만들고 2026 시즌 하나를 단독으로 쟀다.

| 단계 | 처음 (V4) | 메모리 설정 후 | SQL 수정 후 |
|---|---:|---:|---:|
| 경기 upsert | 8.4 | 6.4 | **0.4** |
| 투구 삭제 | 14.7 | 11.6 | 12.1 |
| 타석 삭제 | 6.7 | 5.0 | 5.6 |
| 타석 INSERT | 23.4 | 25.1 | **8.3** |
| 투구 INSERT | 24.4 | 23.1 | 16.8 |
| 점수판 UPDATE | 0.5 | 0.5 | 0.4 |
| 검증 | 7.6 | 7.4 | 5.8 |
| **합계 (초)** | **86** | **80** | **50** |

### 5-1. 메모리 설정 — 효과 작음 (86 → 80초)

- **가설**: 버퍼 풀(기본 128MB)이 원본 267MB와 투구 350MB보다 작고, 리두 로그(기본 100MB)가 시즌 하나를 바꾸는 큰 트랜잭션보다 작다.
  그래서 디스크 I/O가 병목일 것이다.
- **변경** (`docker-compose.yml`): 컨테이너 메모리 한도는 1GB → 1.5GB로 올렸다.

  | 설정 | 전 | 후 | 이유 |
  |---|---|---|---|
  | 버퍼 풀 | 128MB | 512MB | 작업 데이터가 메모리에 들어가게 |
  | 리두 로그 | 100MB | 512MB | 큰 트랜잭션의 강제 체크포인트를 줄이게 |
  | 임시 테이블 메모리 상한(`temptable_max_ram`) | 1GB | 128MB | 1GB 한도 컨테이너에서 메모리 부족으로 종료되는 위험을 막게 |
- **결과**: 7% 단축에 그쳤다. 병목은 I/O가 아니라 SQL 계산(정렬)이었다. 그래서 아래 5-2로 넘어갔다.
  설정은 유지했다. 위의 메모리 부족 위험을 막고 조회 쿼리가 디스크를 덜 읽게 하기 때문이다.

### 5-2. 윈도 함수 → 기본 키 MIN/MAX (80 → 50초)

- **문제**: 타석 INSERT 한 문장이 25초 걸렸다. `EXPLAIN ANALYZE`를 보면 SELECT 부분에서만 14.5초를 썼다.
- **원인**: 타석의 첫/마지막 투구를 찾으려고 `ROW_NUMBER() OVER (PARTITION BY game_pk, at_bat_number ORDER BY pitch_number [DESC])`를 두 번 썼다.
  - `SELECT *`라 원본의 넓은 행(약 40개 컬럼) 22만 개를 두 번 정렬했다.
  - 그 결과를 임시 테이블에 담고, CTE를 두 번(첫 행·마지막 행) 읽었다.
  ```
  Materialize CTE r  (actual time=14509)
    -> Window aggregate: row_number() ... ORDER BY pitch_number desc  (8677..10294)
       -> Sort: game_pk, at_bat_number, pitch_number DESC  (8677..9080)
          -> Temporary table -> Window aggregate: row_number() ... ORDER BY pitch_number  (3370..4288)
  ```
- **해결**:
  1. 타석별 `MIN(pitch_number)`, `MAX(pitch_number)`를 `GROUP BY game_pk, at_bat_number`로 구한다. 기본 키 순서 그대로 읽으므로 정렬이 없다.
  2. 그 두 값으로 원본을 기본 키 조회(eq_ref)해 필요한 행만 붙인다.

  경기 upsert(경기의 마지막 투구)와 검증 쿼리(타석의 마지막 투구)도 같은 방식으로 바꿨다.
  기본 키가 유일하므로 윈도 함수 1번째 행과 MIN/MAX 행은 항상 같은 행이다.
- **결과**:
  - 경기 upsert: 6.4 → 0.4초
  - 타석 INSERT: 25.1 → 8.3초
  - 검증: 7.4 → 5.8초
  - 4시즌 전체: **3분 11초 → 1분 49초**
  - 세 테이블의 `CHECKSUM TABLE`이 바꾸기 전과 같았다.

### 5-3. 동시 실행 중 교착 상태 (V3 병합 때 발견)

- **문제**: 점수판 UPDATE를 추가하자 4시즌 동시 변환이 모두 `Deadlock found` / `Lock wait timeout`으로 실패했다.
- **원인**: `UPDATE games g JOIN (...)`에 시즌 조건이 서브쿼리에만 있어, 바깥 `games`를 읽으며 다른 시즌 변환이 잠근 행까지 잠그려 했다.
- **해결**:
  - 바깥에도 `WHERE g.season = ?`를 넣었다. `idx_games_season`으로 자기 시즌 행만 잠그는 것을 EXPLAIN으로 확인했다.
  - 잠금 충돌(1205, 1213)은 트랜잭션 전체를 최대 2번 다시 시도한다.

## 6. 넣지 않은 수정: 선수 갱신을 한 번 스캔으로

- 선수 갱신은 원본을 8번 훑는다. 타자·투수 이름 집계 2번, 주자 컬럼 6개를 UNION으로 6번이다.
- `LATERAL`로 한 행의 선수 코드 8개를 펼쳐 **한 번만** 스캔하는 버전을 만들었다. 결과(990명) 해시는 같았다.
- 그런데 **17.2초 → 28.2초로 더 느렸다**. 88만 행을 8배(700만 행)로 펼친 뒤 하나의 큰 임시 테이블에서 중복을 없애는 비용이 컸다.
  각 UNION 분기는 작은 결과만 만든다. 기존 쿼리를 유지했다.

## 남은 병목과 다음 할 일

- **투구 삭제 + INSERT (약 29초)**: 시즌을 통째로 지우고 다시 넣는 방식이라 투구 22만 행마다 인덱스 5개와 외래 키 5개를 갱신하고 확인한다.
  원본이 바뀌지 않은 시즌은 건너뛰면(적재 단계처럼 SHA로 비교) 재실행 비용이 0이 된다.
- **동시 실행**: 한 시즌 단독은 50초인데 4시즌을 동시에 돌리면 시즌마다 89초가 걸린다. CPU 8개, 디스크 쓰기를 서로 다툰다.

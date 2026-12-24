# KBO Data Lab ⚾

[![CI](https://github.com/gtae10/kbo-data-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/gtae10/kbo-data-lab/actions/workflows/ci.yml)

KBO(한국프로야구) 투구 단위 공개 데이터를 **적재 → 정규화 → 검증 → 튜닝**하는 데이터 엔지니어링 프로젝트입니다.
웹 화면에서는 그 결과로 경기 기록과 승리 확률 분석을 보여 줍니다(부가 기능).

> 2026년 12월에 방향을 바꿨습니다. 원래는 KBO 일정·순위를 크롤링해 보여 주고 회원·직관 모임 기능이 붙은
> 앱(ScoreMate)이었습니다. KBO 사이트가 자동 수집을 금지하는 것을 확인한 뒤, 크롤링을 멈추고 공개 데이터셋
> 위의 데이터 파이프라인을 중심으로 다시 짰습니다. 지운 것과 근거는 [docs/removals-2026-12.md](docs/removals-2026-12.md)에 있습니다.

## 한눈에 보기

| 항목 | 값 |
|---|---|
| 데이터 | KBO 정규시즌 2023~2026, 경기 2,880 / 타석 226,819 / 투구 882,451 |
| 적재 | 시즌 단위로 한 트랜잭션에서 교체하고, 검증을 통과해야 커밋. 다시 실행해도 결과가 같음(멱등) |
| 변환 검증 | 원본과 7가지 항목 대조 (경기·타석·투구 수, 주자, 구단, 득점 합계, 선수별 타격 기록) |
| 튜닝 | 투수 구종 분포 조회 150.7 → 16.1 ms, 전체 변환 3분 11초 → 1분 49초 ([상세](docs/query-tuning.md)) |
| 모델 | 승리 확률(로지스틱): 2026 테스트 log loss 0.465, AUC 0.855. 점수 차만 쓴 기준보다 나음 |
| 스키마 관리 | Flyway V1~V9. 빈 DB에 전부 적용해 엔티티와 맞는지 테스트 |
| 예측 | 경기 전 Elo + 선발 투수: 적중률 2025 57.7%, 2026 59.3%. Elo만 쓸 때(54.3%, 56.3%)보다 두 시즌 모두 확실히 개선. 불펜·타선·일정·날씨 등 8가지는 시험했지만 효과가 없어 뺌 ([채점](docs/predictions.md)). 저장값에서 지표를 다시 계산해 검증. 경기 상세에 선발 투수와 승리 확률 곡선 |
| 집계 계층 | 시즌별 타자·투수 기록, 득점 기대값 표(RE24), 구종 평균. 원본에서 따로 계산한 값과 선수·칸 단위로 대조 |
| 증분 처리 | 데이터셋 버전을 lock 파일로 고정하고, 바뀐 시즌만 다시 적재·변환. 바뀐 게 없으면 약 6초 |
| 오케스트레이션 | 적재 → 변환 → 집계 → 학습 → 예측 → 검증을 명령 하나로. 단계별 이력(DB), 실패하면 뒤 단계 중단, 바뀐 게 없으면 학습 건너뜀. Prefect와 비교해 가벼운 직접 구현을 기본으로 둠 ([비교](docs/orchestration.md)) |
| CI | push마다 GitHub Actions가 같은 docker-compose로 MySQL을 띄워 Java·Python 테스트 실행 |

## 데이터 흐름

전체 구조도(외부 데이터, Docker, 예약 실행, CI, 백업)는 [docs/architecture.md](docs/architecture.md)에 있습니다.

```
Hugging Face 데이터셋 (parquet, 버전·SHA-256 고정)
   │  pipeline/load_pitches.py   시즌 단위 교체 + 검증 + 실행 이력(ingest_runs)
   ▼
raw_pitches (원본 그대로)
   │  pipeline/build_core.py      정규화 + 원본과 대조 검증
   ▼
people · games · plate_appearances · pitches (+ 코드 테이블)
   ├─▶ pipeline/build_aggregates.py 시즌 기록·득점 기대값·구종 평균 + 원본과 대조 검증
   ├─▶ pipeline/train_win_prob.py   승리 확률 모델 (시간순 교차 검증)
   ├─▶ pipeline/predictions.py      경기 전 예측(Elo, Elo + 선발) + 선발 정보 + 타석별 승리 확률 저장, 버전별 채점
   └─▶ Spring Boot 웹 화면         날짜별 경기, 경기 상세(점수판·선발·승리 확률 곡선), 순위, 선수·승리 기여도(WPA) 순위, 파이프라인 실행 이력

pipeline/orchestrate.py   위 단계를 순서대로 실행 + 실행 이력(pipeline_runs). 매주 월요일 06:00 예약 실행
```

## 데이터 출처와 한계

### 출처

| 데이터 | 출처 | 상태 |
|---|---|---|
| 경기·타석·투구 (2023~2026) | [KBO Play-by-Play v0](https://huggingface.co/datasets/slothman3878/kbo_playbyplay) (slothman3878, **CC BY 4.0**) | 이 프로젝트의 주 데이터. 원본 값은 고치지 않고 적재 |
| 구단 10개, 2026 순위표 | 방향 전환 전에 KBO 사이트에서 크롤링한 값 | 크롤러를 끈 뒤로 갱신하지 않음 |
| 구단 코드 | 마이그레이션(V2)에 직접 입력 | |

### 하지 않는 것
- **KBO 사이트 크롤링**: koreabaseball.com의 robots.txt가 "사전 승인 없는 자동 수집·크롤링·복제"를 금지합니다(2026-12-20 확인). 크롤러 코드는 남아 있지만 기본으로 꺼져 있고, KBO의 승인을 받은 경우에만 `APP_CRAWLER_ENABLED=true`로 켭니다.
- **데이터 재배포**: 데이터 파일과 DB 백업은 저장소에 올리지 않습니다. 저장소에는 코드와 집계 결과(모델 지표, 벤치마크 수치)만 있습니다.

### 한계
1. **권리**: 데이터셋 설명에 따르면 네이버 스포츠(일부 다음 스포츠) 문자중계를 가공한 비공식 데이터입니다. CC BY 4.0은 데이터셋을 만든 사람이 붙인 라이선스입니다. 원래 데이터(포털 중계, 그 바탕의 KBO 기록)의 권리까지 보장하지는 않습니다. 그래서 이 프로젝트는 개인 학습·비상업 용도로만 쓰고, 상업 서비스로 키우려면 KBO 공식 경로의 승인이 필요합니다.
2. **범위**: 2023~2026 **정규시즌만** 있습니다. 포스트시즌, 시범경기, 2022년 이전은 없습니다. 2027 시즌 데이터는 데이터셋이 갱신되어야 들어옵니다.
3. **정확성**: 공식 기록이 아니라 문자중계에서 만든 데이터라 공식 기록과 다를 수 있습니다. 직접 확인한 특이점은 다음과 같습니다([스키마 설계 문서](docs/schema-design.md)).
   - 고의사구 386건은 투구 행이 없습니다.
   - 타석 13개는 시작~끝 점수 변화와 득점 기록이 다릅니다.
   - 이름 없는 주자가 4명 있습니다.
   - 구속·궤적 같은 트래킹 값은 데이터셋 그대로이고, 측정 방식은 검증하지 않았습니다.
4. **멈춘 데이터**: 순위표와 구단 정보는 2026 시즌에 크롤링한 값에서 멈춰 있습니다. 실시간 중계 화면은 크롤러가 꺼져 있어 동작하지 않습니다.
5. **모델**: 경기 중 승리 확률 곡선은 팀 전력과 선발투수를 쓰지 않으므로 **경기 전 승부 예측용이 아닙니다**(1~3회 정확도 64%). 경기 전 예측은 따로 있습니다(Elo + 선발). 자세한 한계는 [pipeline/README.md](pipeline/README.md)에 있습니다.

팀 로고·엠블럼은 쓰지 않고, 팀 컬러와 텍스트 배지로 대신합니다.

## 실행 방법

### 1. 준비
- Java 17, Python 3.12 이상(파이프라인, scikit-learn 1.10 요구), Docker Desktop

### 2. 환경변수 (.env)
```bash
cp .env.example .env     # 비밀번호를 직접 정해서 채운다
```

| 변수 | 설명 |
|---|---|
| `DB_URL` | MySQL 접속 URL (예시 값이 채워져 있음) |
| `DB_USERNAME`, `DB_PASSWORD` | 앱이 쓰는 DB 계정. DB를 처음 띄울 때 만들어짐 |
| `DB_ROOT_PASSWORD` | Docker MySQL root 비밀번호 (테스트용 임시 DB와 백업에 사용) |

`.env`는 git에 올라가지 않습니다. 앱과 테스트는 실행할 때 `.env`를 자동으로 읽습니다.

### 3. DB 실행 (Docker)
```bash
docker compose up -d --wait
```
MySQL 8.4가 `127.0.0.1:3307`에 뜨고, `kbodatalab` DB와 계정이 `.env` 값으로 만들어집니다.
메모리 설정(버퍼 풀 512MB 등)의 근거는 [docs/query-tuning.md](docs/query-tuning.md)에 있습니다.

### 4. 스키마 적용
앱을 실행하면 Flyway가 자동으로 적용합니다. 서버 없이 적용만 하려면:
```bash
./gradlew bootRun --args='--spring.main.web-application-type=none'
```

### 5. 데이터 적재·변환·학습
[pipeline/README.md](pipeline/README.md)를 따릅니다(적재 약 1분, 변환 약 2분, 집계 약 1분 40초).
한 번에 실행하려면 `pipeline/.venv/Scripts/python pipeline/orchestrate.py` ([docs/orchestration.md](docs/orchestration.md)).

### 6. 웹 화면
```bash
./gradlew bootRun
```
`http://localhost:8080`. 지난 경기는 `/?date=2026-08-04`처럼 날짜를 지정해서 봅니다.

### 7. 백업과 다른 PC로 옮기기
Docker 볼륨의 데이터는 그 PC에만 있습니다.
- **데이터셋에서 온 데이터**: 5번을 다시 실행하면 똑같이 만들어집니다.
- **다시 만들 수 없는 데이터**(구단, 순위표, 크롤러가 만든 경기): 백업 파일로 옮깁니다.

```bash
python scripts/db_backup.py backup          # 다시 만들 수 없는 데이터만 (약 0.1MB)
python scripts/db_backup.py backup --all    # DB 전체 (약 100MB)
python scripts/db_backup.py restore backups/<파일>.sql.gz [--database 이름] [--yes]
```
- 백업 파일은 `backups/`에 생기고 git에 올라가지 않습니다.
- 데이터 복원은 비어 있는 DB에만 하고, 전체 복원은 `--yes`가 있어야 합니다.
- 복원한 뒤 테이블별 행 수를 확인합니다.

## 문서
- [docs/architecture.md](docs/architecture.md): 구조도 (전체, 데이터 계층, 한 번 실행의 흐름)
- [docs/retrospective.md](docs/retrospective.md): 회고 (잘한 결정, 틀렸던 것과 고친 방법, 남은 일)
- [docs/schema-design.md](docs/schema-design.md): 계층 구조, ERD, 정규화 결정 10가지
- [docs/query-tuning.md](docs/query-tuning.md): 쿼리 튜닝과 인덱스 설계 (문제·원인·해결·수치, 넣지 않은 것 포함)
- [pipeline/README.md](pipeline/README.md): 적재·변환·모델 실행 방법과 지표
- [docs/removals-2026-12.md](docs/removals-2026-12.md): 방향 전환 때 지운 것과 근거
- [docs/predictions.md](docs/predictions.md): 경기 전·경기 중 예측과 채점
- [docs/orchestration.md](docs/orchestration.md): 파이프라인 한 번에 실행, 실행 이력, 예약 실행, Prefect와 비교
- [docs/ROADMAP.md](docs/ROADMAP.md): 2026-12 ~ 2027-02 로드맵 (모두 완료)

## 구조

```
pipeline/              데이터 파이프라인 (Python): 적재, 변환, 모델, 벤치마크, 테스트
scripts/db_backup.py   DB 백업·복원
scripts/register_schedule.ps1   파이프라인 예약 실행 등록 (Windows 작업 스케줄러)
src/main/resources/db/migration/   Flyway 마이그레이션 V1~V9
src/main/java/kbodatalab/
  domain/match/        경기 (games + 실시간 상태 game_live_states)
  domain/team/         구단, 순위표
  domain/player/       선수, 시즌 기록
  web/                 Thymeleaf 화면 컨트롤러
  crawler/             KBO 크롤러 (기본 꺼짐, 승인 전에는 실행하지 않음)
```

기술: Java 17, Spring Boot 4.1, Spring Data JPA, Thymeleaf, Flyway, MySQL 8.4(Docker) / Python 3.13, pandas, PyMySQL, scikit-learn, pytest, Prefect(선택)

## API

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/matches?league=KBO&date=` | 날짜별 경기 |
| GET | `/api/matches/{id}/live-box` | 경기 상태(주자·볼카운트) |
| GET | `/api/standings?league=KBO&season=` | 순위표 |
| GET | `/api/teams?league=KBO` | 구단 목록 |
| GET | `/api/players/search?name=` | 선수 검색 |
| GET | `/api/players/{id}/records` | 선수 시즌 기록 |

모두 읽기 전용이고 로그인이 없습니다.

## 테스트

```bash
./gradlew test                         # Java: 빈 DB 마이그레이션 재현, 화면, 경기 동기화 등
cd pipeline && .venv/Scripts/python -m pytest   # Python 41개: 적재 멱등성, 잘못된 데이터 거부, 변환·집계 검증, 모델 성질, 예측 저장, WPA, 실행기
```
DB 테스트는 임시 DB를 만들었다가 지우므로 개발 DB를 건드리지 않습니다.
GitHub Actions(`.github/workflows/ci.yml`)가 push마다 빈 MySQL에서 두 테스트를 모두 돌립니다. 비밀번호는 실행마다 새로 만들어 씁니다.
실제 KBO 사이트에 요청하는 크롤러 테스트는 `@Tag("manual")`로 기본 실행에서 빠져 있고, KBO 승인 전에는 실행하지 않습니다.

## 남은 일
로드맵(CI → 증분 처리 → 집계 → 예측 재설계 → 오케스트레이션 → 마무리)은 모두 끝났습니다.
남은 일, 다음 작업, 돌아보기는 [docs/retrospective.md](docs/retrospective.md#5-남은-일)에 있습니다.

# 구조도

## 1. 전체

```mermaid
flowchart LR
    HF[("Hugging Face<br/>KBO Play-by-Play<br/>parquet, CC BY 4.0")]
    OM[("Open-Meteo<br/>날씨 (분석용)")]

    subgraph PC["로컬 PC (Windows)"]
        direction LR
        SCHED["작업 스케줄러<br/>매주 월 06:00 + 로그인 때"]
        ORC["orchestrate.py<br/>(또는 prefect_flow.py)"]
        subgraph PIPE["pipeline/ (Python)"]
            direction TB
            S1["update_dataset.py<br/>새 버전 확인"]
            S2["load_pitches.py<br/>적재 + 검증"]
            S3["build_core.py<br/>정규화 + 원본 대조"]
            S4["build_aggregates.py<br/>집계 + 원본 대조"]
            S5["train_win_prob.py<br/>경기 중 모델"]
            S6["predictions.py<br/>경기 전·중 예측 저장 + 재계산 검증"]
            S7["validate_models.py<br/>추가 검증 6가지"]
            S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7
        end
        subgraph DOCKER["Docker"]
            DB[("MySQL 8.4<br/>kbodatalab<br/>Flyway V1~V9")]
        end
        APP["Spring Boot 4.1<br/>Thymeleaf 화면 + 읽기 전용 API"]
        BK["scripts/db_backup.py"]
    end

    GH["GitHub Actions CI<br/>같은 docker-compose로 MySQL<br/>Java·Python 테스트"]
    PRIV[("비공개 백업 저장소")]
    USER(["브라우저"])

    HF --> S1
    HF --> S2
    OM -. 분석만 .-> S6
    SCHED --> ORC --> PIPE
    PIPE <--> DB
    ORC -- "pipeline_runs" --> DB
    APP -- "Flyway 적용, 조회" --> DB
    USER --> APP
    DB --> BK --> PRIV
```

- 데이터는 Hugging Face 데이터셋에서만 받습니다. KBO 사이트 크롤러는 코드만 남아 있고 꺼져 있습니다(robots.txt).
- 스키마는 앱의 Flyway가 관리합니다. 파이프라인 테스트는 같은 마이그레이션 파일을 임시 DB에 그대로 적용합니다.
- 날씨는 "효과가 있는가"를 시험할 때만 받았고, 저장하는 모델에는 들어가지 않습니다([predictions.md](predictions.md)).

## 2. 데이터 계층

```mermaid
flowchart TB
    RAW["원본<br/>raw_pitches (88만 행)<br/>ingest_runs"]
    CORE["핵심 (정규화)<br/>people · games · plate_appearances · pitches<br/>+ 코드 테이블"]
    AGG["집계<br/>season_batting · season_pitching<br/>run_expectancy · season_pitch_types"]
    MODEL["모델·예측<br/>model_versions · game_predictions<br/>pa_win_probs · game_starters"]
    OPS["운영<br/>pipeline_runs · pipeline_step_runs"]
    WEB["화면<br/>날짜별 경기 · 경기 상세(점수판, 선발, 승리 확률 곡선)<br/>순위 · 선수"]

    RAW -- "build_core: 7가지 대조" --> CORE
    CORE -- "build_aggregates: 선수·칸 단위 대조" --> AGG
    CORE --> MODEL
    RAW -- "선발 투수 기록" --> MODEL
    CORE --> WEB
    AGG --> WEB
    MODEL --> WEB
```

| 계층 | 다시 만들 수 있나 | 백업 |
|---|---|---|
| 원본·핵심·집계·모델 | 예. `orchestrate.py --force` (lock 파일의 버전·해시로 같은 데이터) | 안 함 |
| 구단·순위표·크롤러가 만든 경기 | 아니오 (크롤러를 끈 뒤 갱신 불가) | `db_backup.py backup`, 비공개 저장소 |
| 운영 이력 | 아니오. 다만 잃어도 다음 실행에 지장이 없음 | 안 함 |

## 3. 한 번 실행의 흐름

```mermaid
sequenceDiagram
    participant T as 작업 스케줄러
    participant O as orchestrate.py
    participant M as MySQL
    participant S as 단계 스크립트 (자식 프로세스)
    T->>O: --trigger schedule --weekly
    O->>M: 연결 (Docker가 뜨는 중이면 최대 5분 재시도)
    O->>M: 이번 주 예약 실행 성공했나?
    alt 이미 성공
        O-->>T: 종료 (0)
    else
        O->>M: GET_LOCK, 죽은 RUNNING 정리, pipeline_runs 추가
        loop 7단계
            O->>M: 학습·예측·검증: 앞 단계가 새로 처리한 게 있나?
            O->>S: 실행 (제한 시간, 필요하면 재시도)
            S->>M: 시즌 단위 트랜잭션 + ingest_runs
            S-->>O: 종료 코드
            O->>M: pipeline_step_runs (실패면 뒤 단계 NOT_RUN)
        end
        O->>M: 실행 결과, RELEASE_LOCK
    end
```

자세한 규칙은 [orchestration.md](orchestration.md), 테이블 설계는 [schema-design.md](schema-design.md)에 있습니다.

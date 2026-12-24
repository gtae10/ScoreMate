# KBO 투구 데이터 파이프라인

공개 데이터셋을 MySQL에 적재해 정규화하고, 경기 상황별 홈팀 승리 확률 모델을 학습합니다.
테이블 설계 근거는 [../docs/schema-design.md](../docs/schema-design.md)에 있습니다.

## 실행

루트 README대로 `.env`를 만들고 DB를 띄워 스키마를 적용한 뒤, 이 폴더에서 실행합니다. (Windows, Python 3.13)

```bash
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python load_pitches.py     # 다운로드 + 원본 적재 (약 70MB, 88만 행, 1분)
.venv/Scripts/python build_core.py       # 원본 -> 핵심 테이블 변환 + 검증 (약 2분, --profile: 단계별 시간)
.venv/Scripts/python build_aggregates.py # 핵심 테이블 -> 집계 테이블 + 원본 대조 (약 1분 40초)
.venv/Scripts/python bench_queries.py v4 # 조회 쿼리 성능 측정 (docs/query-tuning.md)
.venv/Scripts/python train_win_prob.py   # 학습 + 평가
.venv/Scripts/python predictions.py      # 경기 전 예측(Elo, Elo + 선발) + 타석별 승리 확률 저장 + 저장값 검증 (docs/predictions.md)
.venv/Scripts/python validate_models.py  # 추가 검증 6가지 (상황별 보정, 성질, Elo vs 성적, 팀별 승수 등)
.venv/Scripts/python -m pytest           # 테스트 (DB가 떠 있어야 함, 임시 DB를 만들고 지움)
```

한 번에 실행하고 이력을 남기려면 (단계·건너뛰기 규칙·Prefect 비교는 [../docs/orchestration.md](../docs/orchestration.md)):

```bash
.venv/Scripts/python orchestrate.py              # 바뀐 것만 처리, 실패하면 뒤 단계 중단
.venv/Scripts/python orchestrate.py --force      # 전부 다시
.venv/Scripts/python orchestrate.py --history    # 최근 실행 이력
.venv/Scripts/python -m pip install -r requirements-prefect.txt && .venv/Scripts/python prefect_flow.py   # 같은 흐름을 Prefect로
```

시즌별로 나눠 동시에 돌릴 수 있습니다: `load_pitches.py 2023`, `load_pitches.py 2024` ...

### 데이터셋 새 버전 반영 (증분 처리)

```bash
.venv/Scripts/python update_dataset.py           # 새 버전 확인: 바뀐 시즌 출력 (새 버전이면 종료 코드 10)
.venv/Scripts/python update_dataset.py --apply   # dataset.lock.json 갱신
.venv/Scripts/python update_dataset.py --apply --commit   # 갱신 + lock 파일만 커밋 (예약 실행이 쓰는 방식, master에서만)
.venv/Scripts/python load_pitches.py             # 파일 해시가 바뀐 시즌만 다시 받아 적재
.venv/Scripts/python build_core.py               # 새로 적재된 시즌만 변환 (--force: 전부)
.venv/Scripts/python build_aggregates.py         # 새로 변환된 시즌만 집계 (--force: 전부)
```

- 사용 버전과 시즌별 파일 SHA-256은 `dataset.lock.json` 한 곳에 둡니다. 버전을 바꾸는 일이 커밋으로 남습니다.
- 새 버전 확인은 Hugging Face API의 파일 목록(파일별 SHA-256)만 읽습니다. 파일을 내려받지 않습니다.
- 적재는 lock의 해시와 마지막 성공 적재의 해시가 같으면 건너뜁니다.
- 변환은 그 시즌의 마지막 성공 변환이 마지막 성공 적재보다 나중이면 건너뜁니다(`ingest_runs`).
- 바뀐 게 없을 때 적재와 변환을 다시 실행하면 합쳐서 약 6초입니다. 이전에는 변환만 1분 49초였습니다.
- 시즌 파일이 사라지거나 데이터셋 스키마(`schema.yaml`)가 바뀌면 lock을 고치지 않고 멈춥니다. 사람이 확인해야 합니다.
- **시즌 중 갱신**: 매주 예약 실행(`orchestrate.py --apply-dataset`)이 새 버전을 lock에 반영하고 적재·학습까지 합니다.
  - lock 파일은 master에 있을 때만, 그 파일 하나만 커밋합니다(push는 하지 않음). 다른 브랜치에서 작업 중이면 커밋하지 않고 작업 폴더에 남깁니다.
  - 실행 전부터 lock에 커밋하지 않은 변경이 있으면(사람이 고치는 중) 자동으로 갱신하지 않고 지금 버전으로 계속합니다.
- **진행 중인 시즌**: lock에서 가장 최근 시즌은 720경기보다 적어도 받습니다. 다만 직전에 적재한 경기 수보다 줄면 잘린 파일로 보고 거부합니다. 그 이전 시즌은 정확히 720경기여야 합니다.
- 변환 코드를 고쳤을 때는 원본이 그대로라도 `build_core.py --force`로 다시 변환해야 합니다.

## 1. 원본 적재 (`raw_pitches`)

| 시즌 | 경기 | 투구 행 |
|---|---|---|
| 2023 | 720 | 219,934 |
| 2024 | 720 | 223,326 |
| 2025 | 720 | 217,971 |
| 2026 | 720 | 221,606 |

- **중복 방지**: 기본 키 `(game_pk, at_bat_number, pitch_number)`
- **멱등성**: 시즌 단위로 한 트랜잭션에서 지우고 다시 넣습니다. 실패하면 이전 데이터가 남습니다.
- **검증**: 행 수, 경기 수, 시즌 연도, 타석별 득점 합계 = 최종 점수. 통과해야 커밋합니다.
- **이력**: 성공과 실패를 `ingest_runs`에 남깁니다.
- **재현성**: 데이터셋 버전과 파일 SHA-256을 `dataset.lock.json`에 고정했습니다. 받아 둔 파일이 lock과 다르면 다시 받습니다.

## 2. 핵심 테이블 변환 (`build_core.py`)

| 테이블 | 행 |
|---|---|
| `games` | 2,880 |
| `plate_appearances` | 226,819 |
| `pitches` | 882,451 (투구 없는 고의4구 386개 제외) |
| `people` | 990 |

시즌 단위 한 트랜잭션에서 다시 만들고, 원본과 대조해 통과해야 커밋합니다. 경기 id는 다시 실행해도 유지됩니다.
검증 항목: 경기·타석·투구 수, 주자 수, 구단 코드, 득점 합계, 선수별 타수·안타·홈런·볼넷·삼진.

## 3. 집계 계층 (`build_aggregates.py`, V6)

| 테이블 | 키 | 내용 | 행 (2026) |
|---|---|---|---|
| `season_batting` | 시즌, 타자 | 타석·타수·안타·2루타·3루타·홈런·볼넷·사구·삼진·희생플라이·희생번트·병살 | 291 |
| `season_pitching` | 시즌, 투수 | 상대 타자·잡은 아웃·피안타·피홈런·볼넷·사구·삼진·실점·투구 수 | 296 |
| `run_expectancy` | 시즌, 아웃, 주자 | 상황별 타석 수와 이닝 끝까지 난 점수 (득점 기대값 = 합 / 타석 수) | 24 |
| `season_pitch_types` | 시즌, 구종 | 투구 수, 구속 합계, 스윙·헛스윙·스트라이크·볼·인플레이 | 9 |

- **비율은 저장하지 않습니다.** 타율, 평균 구속, 득점 기대값처럼 나누는 값은 조회할 때 계산합니다. 합치거나 다시 나눌 때 틀어지지 않게 하려는 것입니다.
- **멱등성**: 시즌 단위로 한 트랜잭션에서 지우고 다시 만듭니다.
- **검증**: 핵심 테이블을 거치지 않고 원본(`raw_pitches`) 문자열에서 따로 계산한 값과 비교합니다. 하나라도 다르면 롤백하고 실패를 기록합니다.
  - 타자별 타격 기록 12개 항목 (선수 한 명씩)
  - 상대 타자·삼진·볼넷·실점 합계
  - 투수 실점 합계 = 경기 최종 점수 합계
  - 투구 수 (투수별 합계, 구종별 합계)
  - 득점 기대값 표 24칸 전부 (타석 수와 점수 합)
- **득점 기대값**: 3아웃으로 끝난 이닝만 씁니다. 끝내기나 9회말을 하지 않은 경우처럼 중간에 끝난 이닝은 그 뒤의 득점을 알 수 없어서입니다.
- **한계**: 실점은 자책·비자책을 구분하지 않습니다. 타점은 데이터셋에 누가 홈을 밟게 했는지 정보가 없어 넣지 않았습니다. 고의4구는 볼넷에 포함됩니다.

2026 득점 기대값 (아웃 × 주자):

| 아웃 | 없음 | 1루 | 2루 | 1·2루 | 3루 | 1·3루 | 2·3루 | 만루 |
|---|---|---|---|---|---|---|---|---|
| 0 | 0.57 | 0.98 | 1.23 | 1.60 | 1.49 | 1.95 | 2.30 | 2.51 |
| 1 | 0.30 | 0.59 | 0.83 | 1.11 | 1.09 | 1.37 | 1.63 | 1.87 |
| 2 | 0.11 | 0.24 | 0.36 | 0.48 | 0.43 | 0.57 | 0.70 | 0.89 |

## 4. 승리 확률 모델

`plate_appearances`의 타석 시작 시점 이닝, 초/말, 아웃, 주자, 점수 차로 홈팀 승리 확률을 예측합니다.
2024·2025 시즌 검증으로 모델을 고르고, 2023~2025로 다시 학습해 2026 시즌으로 평가했습니다.

| 2026 평가 (703경기, 55,271타석) | log loss | Brier | AUC | 정확도 |
|---|---|---|---|---|
| **선택 모델 (로지스틱 + 상호작용)** | **0.4646** | **0.1547** | **0.855** | **76.0%** |
| 점수 차만 사용 | 0.4768 | 0.1589 | 0.845 | 75.5% |
| 홈 승률 고정 | 0.6932 | 0.2500 | 0.500 | 49.9% |

점수 차만 쓴 모델 대비 log loss 개선폭의 95% 구간은 0.006~0.018입니다(경기 단위 부트스트랩).
전체 결과는 [artifacts/win_prob_metrics.json](artifacts/win_prob_metrics.json)에 있습니다.

### 한계

- 팀 전력과 선발투수를 쓰지 않으므로 **경기 전 승부 예측용이 아닙니다.** 1~3회 정확도는 64%입니다.
- 무승부 경기는 라벨이 없어 제외했습니다(2026년 17경기).
- 9회말 만루처럼 드문 상황은 표본이 적어 오차가 클 수 있습니다.
- 첫 시도에서 2026 결과를 본 뒤 타석 누락 쿼리를 고치고 후보 모델을 추가했습니다. 모델 선택에는
  2024·2025만 썼지만, 2026이 완전히 처음 보는 데이터였다고 할 수는 없습니다.

## 데이터 출처와 이용 조건

[KBO Play-by-Play (v0)](https://huggingface.co/datasets/slothman3878/kbo_playbyplay), slothman3878, CC BY 4.0.
원본 컬럼을 그대로 적재하며 값은 수정하지 않았습니다.

이 데이터셋은 네이버 스포츠(일부 다음 스포츠) 문자중계에서 가공한 비공식 데이터이고, 원본에는 별도의
약관과 권리가 있을 수 있습니다. 개인 학습용으로만 쓰고, 데이터 파일은 저장소에 올리지 않습니다.

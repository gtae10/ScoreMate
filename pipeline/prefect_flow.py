"""같은 파이프라인을 Prefect 흐름으로 실행한다 (선택 사항, requirements-prefect.txt).

    .venv/Scripts/python -m pip install -r requirements-prefect.txt
    .venv/Scripts/python prefect_flow.py [--force] [--no-check]

- 단계 정의, 건너뛰기 규칙, MySQL 이력(pipeline_runs, runner='prefect')은 orchestrate.py와 같다.
  달라지는 것은 단계 실행 방식뿐이다: 각 단계가 Prefect task가 되고, 재시도도 Prefect가 한다.
- 서버를 따로 띄우지 않는다. Prefect가 실행 동안만 임시 서버를 쓰고, 흐름·task 기록은 PREFECT_HOME
  (기본 pipeline/.prefect)의 SQLite에 남는다. 웹 화면으로 보려면 `prefect server start`를 따로 실행한다.
- 비교와 측정은 docs/orchestration.md.
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("PREFECT_HOME", str(HERE / ".prefect"))

from prefect import flow, task  # noqa: E402  (PREFECT_HOME을 먼저 정해야 한다)
from prefect.cache_policies import NO_CACHE  # noqa: E402

import orchestrate as orc  # noqa: E402
from db import connect, require_tables  # noqa: E402


class StepFailed(Exception):
    def __init__(self, code, tail):
        super().__init__(f"종료 코드 {code}")
        self.code, self.tail = code, tail


def prefect_executor(step, log_path):
    """orchestrate.run이 부르는 실행 함수. 단계 하나를 Prefect task로 돌린다."""
    attempts = 0

    # 단계마다 소스와 인자가 같은 task라 결과 캐시가 켜지면 앞 단계 결과를 돌려받는다. 캐시를 끈다.
    @task(name=step.name, retries=step.retries, retry_delay_seconds=orc.RETRY_DELAY, cache_policy=NO_CACHE)
    def run_step():
        nonlocal attempts
        attempts += 1
        code, tail = orc.run_process(step, log_path)
        if code not in step.ok_codes:
            raise StepFailed(code, tail)
        return code, tail

    try:
        code, tail = run_step()
    except StepFailed as e:
        code, tail = e.code, e.tail
    return code, attempts, tail


@flow(name="kbo-data-lab")
def kbo_pipeline(force: bool = False, check: bool = True, trigger: str = "manual"):
    conn = connect()
    require_tables(conn, "pipeline_runs", "pipeline_step_runs", "ingest_runs")
    options = " ".join(o for o, on in (("--force", force), ("--no-check", not check)) if on)
    run_id, ok = orc.run(conn, orc.default_steps(force, check), runner="prefect", trigger=trigger,
                         options=options, force=force, executor=prefect_executor)
    if not ok:
        raise RuntimeError(f"파이프라인 실행 {run_id} 실패" if run_id else "다른 실행이 진행 중")
    return run_id


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    args = set(sys.argv[1:])
    try:
        kbo_pipeline(force="--force" in args, check="--no-check" not in args)
    except RuntimeError:
        sys.exit(1)

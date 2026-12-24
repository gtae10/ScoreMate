"""파이프라인 전체를 한 번에 실행하고 이력을 남긴다 (적재 → 변환 → 집계 → 학습 → 예측 → 검증).

    .venv/Scripts/python orchestrate.py              # 바뀐 것만 처리
    .venv/Scripts/python orchestrate.py --force      # 전부 다시
    .venv/Scripts/python orchestrate.py --history    # 최근 실행 이력

- 단계마다 기존 스크립트를 자식 프로세스로 실행한다. 단계가 끝나면 메모리가 돌아오고, 스크립트를 따로 실행할 때와 결과가 같다.
- 한 단계가 실패하면 뒤 단계는 실행하지 않는다(NOT_RUN). 네트워크를 쓰는 단계는 재시도한다.
- 적재·변환·집계는 스크립트가 스스로 바뀐 시즌만 처리한다. 학습·예측·검증은 마지막 성공 이후
  앞 단계가 새로 처리한 게 없으면 건너뛴다(SKIPPED).
- 이력은 pipeline_runs·pipeline_step_runs(V9)에, 단계별 전체 출력은 pipeline/logs/에 남는다.
- 같은 DB에 두 실행이 겹치지 않게 MySQL GET_LOCK을 잡는다.
"""
import argparse
import os
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pymysql

from db import connect, require_tables

HERE = Path(__file__).resolve().parent
LOG_ROOT = HERE / "logs"
RETRY_DELAY = 30          # 초, 재시도할 때마다 이만큼씩 늘린다
TAIL_CHARS = 4000
BUILD_JOBS = ("load_raw", "build_core", "build_aggregates")


@dataclass
class Step:
    name: str
    args: list                       # python 뒤에 붙는 인자 (스크립트와 옵션)
    retries: int = 0
    timeout: int = 900               # 초. 가장 긴 단계(예측)가 약 2분
    ok_codes: dict = field(default_factory=lambda: {0: None})   # 성공으로 볼 종료 코드 -> 메모
    job: str | None = None           # 이 단계가 ingest_runs에 남기는 job 이름 (처리한 시즌 수를 센다)
    incremental: bool = False        # True면 앞 단계가 새로 처리한 게 없을 때 건너뜀
    after: tuple = ()                # incremental 판단에 쓰는 앞 단계 이름
    artifact: str | None = None      # 이 파일이 없으면 건너뛰지 않는다


def default_steps(force=False, check=True, apply_dataset=False):
    """apply_dataset: 새 데이터셋 버전을 lock에 반영하고 커밋까지 한다 (예약 실행용, update_dataset.py --commit)."""
    f = ["--force"] if force else []
    check_args = ["update_dataset.py", "--apply", "--commit"] if apply_dataset else ["update_dataset.py"]
    steps = [
        Step("check_dataset", check_args, retries=2, timeout=300,
             ok_codes={0: None, 10: "새 데이터셋 버전 있음: update_dataset.py --apply 후 lock을 커밋해야 반영됨"}),
        Step("load_raw", ["load_pitches.py", *f], retries=2, job="load_raw"),
        Step("build_core", ["build_core.py", *f], job="build_core"),
        Step("build_aggregates", ["build_aggregates.py", *f], job="build_aggregates"),
        Step("train_win_prob", ["train_win_prob.py"], incremental=True, artifact="artifacts/win_prob.joblib"),
        Step("predictions", ["predictions.py"], incremental=True, after=("train_win_prob",)),
        Step("validate_models", ["validate_models.py"], incremental=True, after=("predictions",),
             artifact="artifacts/validation.json"),
        # 투구 단위 존 안 확률 모델과 투수 제구 지표 (train_pitch_zone.py). 학습·검증이 함께라 수 분 걸린다
        Step("pitch_zone", ["train_pitch_zone.py"], incremental=True, timeout=1800,
             artifact="artifacts/pitch_zone_metrics.json"),
    ]
    return steps if check else steps[1:]


def query(conn, sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def execute(conn, sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        last = cur.lastrowid
    conn.commit()
    return last


def last_ingest_id(conn, job):
    return query(conn, "SELECT COALESCE(MAX(id), 0) FROM ingest_runs WHERE job = %s", (job,))[0][0]


def up_to_date(conn, step):
    """마지막 성공이 앞 단계들의 마지막 성공보다 나중이면 True (build_core.up_to_date와 같은 규칙)."""
    if step.artifact and not (HERE / step.artifact).exists():
        return False
    mine = query(conn, "SELECT MAX(finished_at) FROM pipeline_step_runs WHERE step = %s AND status = 'SUCCESS'",
                 (step.name,))[0][0]
    if mine is None:
        return False
    marks = [r[0] for r in query(
        conn, "SELECT MAX(finished_at) FROM ingest_runs WHERE status = 'SUCCESS' AND job IN %s", (BUILD_JOBS,))]
    for name in step.after:
        marks += [r[0] for r in query(conn, "SELECT MAX(finished_at) FROM pipeline_step_runs "
                                            "WHERE step = %s AND status = 'SUCCESS'", (name,))]
    return all(m is None or m < mine for m in marks)


def run_process(step, log_path):
    """스크립트를 실행해 출력을 화면과 로그 파일에 같이 쓴다. (종료 코드, 출력 마지막 부분)을 돌려준다."""
    env = {**os.environ, "PYTHONUTF8": "1"}
    tail = deque(maxlen=200)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(step.args)}\n")
        proc = subprocess.Popen([sys.executable, *step.args], cwd=HERE, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        timed_out = threading.Event()
        timer = threading.Timer(step.timeout, lambda: (timed_out.set(), proc.kill()))
        timer.start()
        try:
            for line in proc.stdout:
                print(f"  [{step.name}] {line}", end="", flush=True)
                log.write(line)
                tail.append(line)
            code = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:   # 읽다가 예외가 나도 자식을 남기지 않는다
                proc.kill()
        if timed_out.is_set():
            tail.append(f"\n{step.timeout}초가 지나 중단함\n")
            log.write(tail[-1])
    return code, "".join(tail)[-TAIL_CHARS:]


def execute_with_retry(step, log_path, delay=RETRY_DELAY):
    """기본 실행 방식: 실패하면 step.retries번까지 다시 한다. (종료 코드, 시도 횟수, 출력 끝)."""
    for attempt in range(1, step.retries + 2):
        code, tail = run_process(step, log_path)
        if code in step.ok_codes or attempt > step.retries:
            return code, attempt, tail
        print(f"  [{step.name}] 종료 코드 {code}, {delay * attempt}초 뒤 다시 시도 ({attempt}/{step.retries})")
        time.sleep(delay * attempt)


def lock_name(conn):
    return "kbodatalab_pipeline:" + query(conn, "SELECT DATABASE()")[0][0]


def run(conn, steps, runner="orchestrate", trigger="manual", options="", force=False,
        executor=execute_with_retry, log_root=LOG_ROOT):
    """단계를 차례로 실행한다. 이력 id와 성공 여부를 돌려준다. 다른 실행이 돌고 있으면 (None, False)."""
    was_autocommit = conn.get_autocommit()
    conn.autocommit(True)
    try:
        return _run(conn, steps, runner, trigger, options, force, executor, log_root)
    finally:
        conn.autocommit(was_autocommit)


def _quietly(conn, sql, args=()):
    """예외를 처리하는 중에 쓰는 DB 호출. 연결이 끊겨도 원래 예외를 가리지 않는다."""
    try:
        execute(conn, sql, args)
    except Exception as e:
        print(f"이력 기록 실패: {type(e).__name__}: {e}", file=sys.stderr)


def _run(conn, steps, runner, trigger, options, force, executor, log_root):
    lock = lock_name(conn)
    if query(conn, "SELECT GET_LOCK(%s, 0)", (lock,))[0][0] != 1:
        print("다른 파이프라인 실행이 진행 중이라 시작하지 않습니다.", file=sys.stderr)
        return None, False
    try:
        # 잠금을 잡았는데 RUNNING이 남아 있으면 이전 실행이 도중에 죽은 것이다.
        execute(conn, "UPDATE pipeline_runs SET status = 'FAILED', finished_at = NOW(3), "
                      "error = '실행기가 끝을 기록하지 못함 (강제 종료 등)' WHERE status = 'RUNNING'")
        run_id = execute(conn, "INSERT INTO pipeline_runs (runner, trigger_by, options, status, started_at) "
                               "VALUES (%s, %s, %s, 'RUNNING', NOW(3))", (runner, trigger, options or None))
        log_dir = log_root / f"{datetime.now():%Y%m%d-%H%M%S}-run{run_id}"
        print(f"실행 {run_id} 시작 ({runner}, 로그 {log_dir})")
        failed = None
        for seq, step in enumerate(steps, 1):
            row = dict(run_id=run_id, step=step.name, seq=seq, attempts=0, exit_code=None, note=None,
                       log_tail=None, started_at=None, finished_at=None)
            if failed:
                row.update(status="NOT_RUN", note=f"앞 단계({failed}) 실패")
            elif step.incremental and not force and up_to_date(conn, step):
                row.update(status="SKIPPED", note="마지막 성공 이후 앞 단계가 새로 처리한 것이 없음")
                print(f"{step.name}: 건너뜀 (바뀐 것 없음)")
            else:
                before = last_ingest_id(conn, step.job) if step.job else None
                row["started_at"] = datetime.now()
                t = time.perf_counter()
                code, attempts, tail = executor(step, log_dir / f"{seq:02d}-{step.name}.log")
                row.update(finished_at=datetime.now(), exit_code=code, attempts=attempts, log_tail=tail)
                if code in step.ok_codes:
                    row.update(status="SUCCESS", note=step.ok_codes[code])
                    if step.job:
                        n = query(conn, "SELECT COUNT(*) FROM ingest_runs WHERE job = %s AND id > %s "
                                        "AND status = 'SUCCESS'", (step.job, before))[0][0]
                        row["note"] = f"시즌 {n}개 처리" if n else "바뀐 시즌 없음"
                else:
                    row.update(status="FAILED", note=f"종료 코드 {code}")
                    failed = step.name
                print(f"{step.name}: {row['status']} ({time.perf_counter() - t:.0f}초"
                      f"{', ' + row['note'] if row['note'] else ''})")
            execute(conn, "INSERT INTO pipeline_step_runs (run_id, step, seq, status, attempts, exit_code, note, "
                          "log_tail, started_at, finished_at) VALUES (%(run_id)s, %(step)s, %(seq)s, %(status)s, "
                          "%(attempts)s, %(exit_code)s, %(note)s, %(log_tail)s, %(started_at)s, %(finished_at)s)", row)
        execute(conn, "UPDATE pipeline_runs SET status = %s, error = %s, finished_at = NOW(3) WHERE id = %s",
                ("FAILED" if failed else "SUCCESS", f"{failed} 실패" if failed else None, run_id))
        print(f"실행 {run_id} {'실패: ' + failed if failed else '완료'}")
        return run_id, failed is None
    except BaseException as e:
        if "run_id" in locals():
            _quietly(conn, "UPDATE pipeline_runs SET status = 'FAILED', error = %s, finished_at = NOW(3) "
                           "WHERE id = %s", (f"{type(e).__name__}: {e}"[:1000], run_id))
        raise
    finally:
        _quietly(conn, "SELECT RELEASE_LOCK(%s)", (lock,))


def show_history(conn, limit=10):
    runs = query(conn, "SELECT id, runner, trigger_by, status, started_at, TIMESTAMPDIFF(SECOND, started_at, "
                       "finished_at), error FROM pipeline_runs ORDER BY id DESC LIMIT %s", (limit,))
    for rid, runner, trig, status, started, secs, error in runs:
        print(f"#{rid} {started:%Y-%m-%d %H:%M} {runner}/{trig} {status} {secs if secs is not None else '-'}초"
              f"{' - ' + error if error else ''}")
        for step, st, attempts, note in query(conn, "SELECT step, status, attempts, note FROM pipeline_step_runs "
                                                     "WHERE run_id = %s ORDER BY seq", (rid,)):
            print(f"    {step:17} {st:8} {'시도 ' + str(attempts) if attempts > 1 else '':6} {note or ''}")


def week_start(now):
    """now 기준 가장 최근의 월요일 06:00 (예약 실행 시각)."""
    start = (now - timedelta(days=now.weekday())).replace(hour=6, minute=0, second=0, microsecond=0)
    return start if start <= now else start - timedelta(days=7)


def done_this_week(conn, now=None):
    since = week_start(now or datetime.now())
    return query(conn, "SELECT COUNT(*) FROM pipeline_runs WHERE trigger_by = 'schedule' AND status = 'SUCCESS' "
                       "AND started_at >= %s", (since,))[0][0] > 0


def connect_with_retry(tries=10, wait=30):
    """예약 실행이 PC가 켜진 직후라 Docker(MySQL)가 아직 뜨는 중일 수 있어 몇 분 기다린다."""
    for attempt in range(1, tries + 1):
        try:
            return connect()
        except pymysql.err.OperationalError as e:
            if attempt == tries:
                raise
            print(f"DB 연결 실패 ({e.args[0]}), {wait}초 뒤 다시 시도 ({attempt}/{tries - 1})", file=sys.stderr)
            time.sleep(wait)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="바뀐 게 없어도 모든 단계를 다시 실행")
    parser.add_argument("--no-check", action="store_true", help="데이터셋 새 버전 확인(네트워크)을 건너뜀")
    parser.add_argument("--trigger", default="manual", help="이력에 남길 실행 계기 (예약 작업은 schedule)")
    parser.add_argument("--history", nargs="?", const=10, type=int, help="최근 실행 이력 N개 출력")
    parser.add_argument("--apply-dataset", action="store_true",
                        help="새 데이터셋 버전을 lock에 반영하고 master면 lock만 커밋 (시즌 중 예약 실행용)")
    parser.add_argument("--weekly", action="store_true",
                        help="이번 주(월요일 06:00 이후) 성공한 예약 실행이 있으면 아무것도 하지 않음 (로그인 때 따라잡기용)")
    args = parser.parse_args(argv)
    if sys.stdout is None:   # pythonw(창 없는 예약 실행): 출력을 로그 파일로
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(LOG_ROOT / "scheduled.log", "a", encoding="utf-8", buffering=1)
        print(f"=== {datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(argv or sys.argv[1:])}")
    # 예약 작업처럼 콘솔이 없을 때 출력 인코딩 때문에 멈추지 않게 한다.
    sys.stdout.reconfigure(errors="replace")
    conn = connect_with_retry()
    require_tables(conn, "pipeline_runs", "pipeline_step_runs", "ingest_runs")
    if args.history is not None:
        show_history(conn, args.history)
        return 0
    if args.weekly and done_this_week(conn):
        print(f"이번 주({week_start(datetime.now()):%m-%d %H:%M} 이후) 예약 실행이 이미 성공해서 건너뜁니다.")
        return 0
    options = " ".join(o for o, on in (("--force", args.force), ("--no-check", args.no_check),
                                       ("--apply-dataset", args.apply_dataset)) if on)
    _, ok = run(conn, default_steps(args.force, not args.no_check, args.apply_dataset), trigger=args.trigger,
                options=options,
                force=args.force)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

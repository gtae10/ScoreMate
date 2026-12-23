"""kbo-data-lab DB 백업·복원 (Docker MySQL). 표준 라이브러리만 쓴다.

    python scripts/db_backup.py backup                 # 앱 데이터만: 다시 만들 수 없는 것 (수 KB~수 MB)
    python scripts/db_backup.py backup --all           # DB 전체 (원본 투구 포함, 수십 MB)
    python scripts/db_backup.py restore backups/<파일>.sql.gz [--yes] [--database 이름]

- 파일은 backups/ (gitignore)에 gzip으로 저장된다. 데이터셋 원본이 들어 있어(재배포 금지) 공개 저장소에 올리지 않는다.
- 비밀번호는 컨테이너 안의 환경 변수에서만 읽어서 명령줄이나 출력에 나오지 않는다.
- 파일 첫 줄에 백업할 때의 테이블별 행 수를 적어 두고, 복원한 뒤 같은지 확인한다.

앱 데이터 복원 순서 (다른 PC):
    docker compose up -d -> 앱 한 번 실행(스키마 적용) -> restore -> load_pitches.py -> build_core.py
    -> build_aggregates.py -> train_win_prob.py -> predictions.py  (집계와 예측은 다시 만들 수 있어서 백업하지 않는다)
경기(games)도 앱 데이터에 넣는다. 크롤러가 만든 경기와 실시간 상태가 경기 id를 가리키기 때문이다.
변환(build_core)은 같은 경기를 원본 id로 찾아 갱신하므로 복원한 경기 id가 유지된다.
"""
import argparse
import gzip
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKUPS = ROOT / "backups"
DB = "kbodatalab"
# 크롤링이 꺼져 있어 다시 만들 수 없는 테이블 + 그것들이 가리키는 경기·구단
APP_TABLES = ["teams", "players", "player_records", "standings", "games", "game_live_states"]
HEADER = "-- kbodatalab-backup "
OLD_HEADERS = ("-- scoremate-backup ",)  # 이름을 바꾸기 전(ScoreMate)에 만든 백업도 읽는다
LOGIN = 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" {tool} -uroot --default-character-set=utf8mb4'


def compose(command, **kw):
    return subprocess.Popen(["docker", "compose", "exec", "-T", "db", "sh", "-c", command], cwd=ROOT, **kw)


def query(sql, database=""):
    p = compose(LOGIN.format(tool="mysql") + f" -N -B {database}",
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = p.communicate(sql.encode())
    if p.returncode:
        sys.exit(f"MySQL 오류: {err.decode(errors='replace').strip()}")
    return [line.split("\t") for line in out.decode().splitlines()]


def tables_of(database):
    return [t for (t,) in query("SELECT table_name FROM information_schema.tables "
                                f"WHERE table_schema = '{database}' ORDER BY table_name")]


def counts(database, tables):
    sql = " UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM `{t}`" for t in tables)
    return {t: int(n) for t, n in query(sql, database)}


def flyway_version(database):
    if "flyway_schema_history" not in tables_of(database):
        return None
    rows = query("SELECT version FROM flyway_schema_history WHERE success = 1 AND version IS NOT NULL "
                 "ORDER BY installed_rank DESC LIMIT 1", database)
    return rows[0][0] if rows else None


def backup(full):
    tables = tables_of(DB) if full else APP_TABLES
    missing = set(tables) - set(tables_of(DB))
    if missing:
        sys.exit(f"테이블이 없다: {', '.join(sorted(missing))}. 앱을 한 번 실행해 스키마를 적용했는지 확인한다.")
    mode = "all" if full else "app"
    meta = dict(mode=mode, created=datetime.now().isoformat(timespec="seconds"),
                flyway=flyway_version(DB), counts=counts(DB, tables))
    # 스키마는 Flyway가 관리하므로 앱 데이터는 데이터만, REPLACE로 담는다. 전체 백업은 테이블 정의까지 담는다.
    flags = "--single-transaction --no-tablespaces --hex-blob --skip-triggers --set-gtid-purged=OFF"
    if not full:
        flags += " --no-create-info --replace"
    command = LOGIN.format(tool="mysqldump") + f" {flags} {DB} " + ("" if full else " ".join(APP_TABLES))

    BACKUPS.mkdir(exist_ok=True)
    path = BACKUPS / f"kbodatalab-{mode}-{datetime.now():%Y%m%d-%H%M%S}.sql.gz"
    partial = path.with_suffix(".partial")
    err_file = tempfile.TemporaryFile()
    p = compose(command, stdout=subprocess.PIPE, stderr=err_file)
    with gzip.open(partial, "wb", compresslevel=6) as f:  # 9는 2배 느리고 크기 차이는 작다
        f.write((HEADER + json.dumps(meta, ensure_ascii=False) + "\n").encode())
        shutil.copyfileobj(p.stdout, f, 1 << 20)
    code = p.wait()
    err_file.seek(0)
    err = err_file.read().decode(errors="replace").strip()
    if code:
        partial.unlink()
        sys.exit(f"mysqldump 실패: {err}")
    partial.rename(path)  # 끝까지 쓴 파일만 .sql.gz 이름을 갖는다
    rows = sum(meta["counts"].values())
    print(f"백업 완료: {path.relative_to(ROOT)} ({path.stat().st_size / 1048576:.1f} MB, "
          f"테이블 {len(tables)}개, {rows:,}행, 스키마 V{meta['flyway']})")


def read_meta(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        first = f.readline()
    for header in (HEADER, *OLD_HEADERS):
        if first.startswith(header):
            return json.loads(first[len(header):])
    sys.exit(f"{path}: 이 스크립트로 만든 백업 파일이 아니다.")


def restore(path, database, yes):
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        sys.exit(f"DB 이름이 올바르지 않다: {database}")
    meta = read_meta(path)
    existing = tables_of(database)

    if meta["mode"] == "all":
        if existing and not yes:
            sys.exit(f"'{database}'에 테이블 {len(existing)}개가 있다. 전체 복원은 DB를 지우고 다시 만든다. "
                     "계속하려면 --yes를 붙인다.")
        query(f"DROP DATABASE IF EXISTS `{database}`; "
              f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    else:
        target = flyway_version(database)
        if target is None:
            sys.exit(f"'{database}'에 스키마가 없다. 먼저 앱을 한 번 실행해 마이그레이션을 적용한다.")
        if target != meta["flyway"]:
            sys.exit(f"스키마 버전이 다르다 (백업 V{meta['flyway']}, 대상 V{target}). 같은 버전의 코드로 맞춘 뒤 복원한다.")
        # 다른 데이터와 섞이면 경기 id가 겹칠 수 있어서 빈 DB에만 복원한다 (구단은 마이그레이션이 넣은 것을 덮어쓴다).
        filled = {t: n for t, n in counts(database, [t for t in APP_TABLES if t != "teams"]).items() if n}
        if filled:
            sys.exit("앱 데이터가 이미 있어 복원하지 않는다: "
                     + ", ".join(f"{t} {n}행" for t, n in filled.items())
                     + ". 새로 만든 DB에 복원하거나 전체 백업을 쓴다.")

    # 오류 출력은 파일로 받는다 (파이프로 받으면 버퍼가 찼을 때 mysql이 멈출 수 있다).
    err_file = tempfile.TemporaryFile()
    p = compose(LOGIN.format(tool="mysql") + f" {database}", stdin=subprocess.PIPE, stderr=err_file)
    started, sent, shown = time.monotonic(), 0, 0
    with gzip.open(path, "rb") as f:
        try:
            # 이 세션만: 바이너리 로그(복제용)를 남기지 않고, 커밋은 테이블마다 한 번 (DDL이 커밋한다)
            p.stdin.write(b"SET SESSION sql_log_bin = 0; SET autocommit = 0;\n")
            while chunk := f.read(1 << 20):
                p.stdin.write(chunk)
                sent += len(chunk)
                if sent - shown >= 100 << 20:
                    shown = sent
                    print(f"  {sent >> 20} MB 보냄 ({time.monotonic() - started:.0f}초)", file=sys.stderr)
            p.stdin.write(b"\nCOMMIT;\n")
        except BrokenPipeError:
            pass  # mysql이 오류로 먼저 끝났다. 아래에서 오류 내용을 보여준다.
    p.stdin.close()
    code = p.wait()
    err_file.seek(0)
    err = err_file.read().decode(errors="replace").strip()
    if code:
        sys.exit(f"복원 실패: {err}")

    actual = counts(database, list(meta["counts"]))
    wrong = {t: (n, actual[t]) for t, n in meta["counts"].items() if actual[t] != n}
    if wrong:
        sys.exit("복원은 됐지만 행 수가 다르다: "
                 + ", ".join(f"{t} 백업 {a} / 복원 {b}" for t, (a, b) in wrong.items()))
    print(f"복원 완료: '{database}'에 테이블 {len(actual)}개, {sum(actual.values()):,}행, "
          f"{time.monotonic() - started:.0f}초 "
          f"(백업 시각 {meta['created']}, 행 수 일치)")
    if meta["mode"] == "app":
        print("다음: pipeline에서 load_pitches.py -> build_core.py 를 실행하면 경기 기록이 채워진다.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--all", action="store_true", help="DB 전체 (기본: 앱 데이터만)")
    r = sub.add_parser("restore")
    r.add_argument("file", type=Path)
    r.add_argument("--database", default=DB, help="복원할 DB (기본 kbodatalab)")
    r.add_argument("--yes", action="store_true", help="전체 복원 때 기존 DB를 지워도 된다")
    args = parser.parse_args()
    if args.command == "backup":
        backup(args.all)
    else:
        restore(args.file, args.database, args.yes)

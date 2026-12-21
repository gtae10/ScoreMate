"""프로젝트 루트 .env의 접속 정보로 MySQL에 연결한다."""
import os
import re
from pathlib import Path

import pymysql

HERE = Path(__file__).resolve().parent


def load_env(path=HERE.parent / ".env"):
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return {**env, **os.environ}


def parse_jdbc_url(url):
    m = re.match(r"jdbc:mysql://([^:/]+)(?::(\d+))?/([^?]+)", url)
    if not m:
        raise ValueError("DB_URL이 jdbc:mysql://호스트:포트/DB 형식이 아닙니다")
    return m[1], int(m[2] or 3306), m[3]


def connect(**override):
    env = load_env()
    host, port, database = parse_jdbc_url(env["DB_URL"])
    args = dict(host=host, port=port, database=database, user=env["DB_USERNAME"],
                password=env["DB_PASSWORD"], charset="utf8mb4", autocommit=False)
    conn = pymysql.connect(**{**args, **override})
    with conn.cursor() as cur:
        # 시즌별 병렬 적재에서 DELETE의 갭 락이 서로를 막지 않게 한다.
        cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    return conn


def create_tables(conn):
    sql = re.sub(r"--.*", "", (HERE / "schema.sql").read_text(encoding="utf-8"))
    with conn.cursor() as cur:
        for statement in filter(str.strip, sql.split(";")):
            cur.execute(statement)

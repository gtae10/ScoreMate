"""공개 데이터셋 버전 관리. 어떤 버전·파일을 쓰는지는 dataset.lock.json 한 곳에 둔다.

Hugging Face API는 파일마다 SHA-256(lfs.oid)을 알려 주므로, 내려받지 않고도 어느 시즌 파일이
바뀌었는지 알 수 있다. 새 버전을 쓸지는 lock 파일 변경(커밋)으로 결정한다. 그래야 데이터 버전이
코드와 함께 기록에 남는다.
"""
import json
import re
import time
import urllib.request
from pathlib import Path

LOCK = Path(__file__).parent / "dataset.lock.json"
API = "https://huggingface.co/api/datasets/{repo}"
SEASON_FILE = re.compile(r"^v0/kbo_pbp_(\d{4})\.parquet$")
SCHEMA_FILE = "v0/schema.yaml"


def load_lock(path=None):
    lock = json.loads((path or LOCK).read_text(encoding="utf-8"))
    lock["seasons"] = {int(k): v for k, v in lock["seasons"].items()}
    return lock


def save_lock(lock, path=None):
    out = {**lock, "seasons": {str(k): v for k, v in sorted(lock["seasons"].items())}}
    (path or LOCK).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def get_json(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as res:
                return json.load(res)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def latest_revision(repo, get=get_json):
    return get(API.format(repo=repo))["sha"]


def remote_files(repo, revision, get=get_json):
    """그 버전의 (시즌별 SHA-256, 스키마 파일 id)."""
    seasons, schema = {}, None
    for f in get(API.format(repo=repo) + f"/tree/{revision}/v0"):
        m = SEASON_FILE.match(f["path"])
        if m and f.get("lfs"):
            seasons[int(m.group(1))] = f["lfs"]["oid"]
        elif f["path"] == SCHEMA_FILE:
            schema = f["oid"]
    return seasons, schema


def diff(lock, seasons, schema):
    """lock과 원격 파일 목록을 비교한다. 스키마는 lock에 기록이 없으면(None) 비교하지 않는다."""
    old = lock["seasons"]
    return dict(
        added=sorted(set(seasons) - set(old)),
        changed=sorted(s for s in set(seasons) & set(old) if seasons[s] != old[s]),
        removed=sorted(set(old) - set(seasons)),
        schema_changed=lock.get("schema_oid") is not None and schema != lock["schema_oid"],
    )

"""데이터셋 새 버전 확인과 lock 갱신.

    python update_dataset.py           # 확인만: 새 버전이 있는지, 바뀐 시즌은 무엇인지
    python update_dataset.py --apply   # dataset.lock.json을 새 버전으로 갱신 (그다음 적재·변환을 실행)

종료 코드: 0 = 최신, 10 = 새 버전 있음(확인 모드), 1 = 오류 또는 사람이 봐야 하는 변경
갱신 후에는 load_pitches.py → build_core.py를 실행하면 바뀐 시즌만 다시 처리된다.
"""
import argparse
import sys

from dataset import diff, latest_revision, load_lock, remote_files, save_lock

NEW_VERSION = 10


def main(argv=None, get=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="lock 파일을 새 버전으로 갱신")
    args = parser.parse_args(argv)
    kw = {"get": get} if get else {}

    lock = load_lock()
    revision = latest_revision(lock["repo"], **kw)
    seasons, schema = remote_files(lock["repo"], revision, **kw)
    d = diff(lock, seasons, schema)
    changes = d["added"] + d["changed"]

    if revision == lock["revision"] and not changes:
        if lock.get("schema_oid") is None and args.apply:
            save_lock({**lock, "schema_oid": schema})
            print(f"최신 버전({revision[:12]})입니다. 스키마 파일 id를 lock에 기록했습니다.")
        else:
            print(f"최신 버전({revision[:12]})입니다.")
        return 0

    print(f"새 버전: {lock['revision'][:12]} → {revision[:12]}")
    print(f"  추가된 시즌: {d['added'] or '없음'}, 바뀐 시즌: {d['changed'] or '없음'}")
    # 지워진 시즌이나 스키마 변경은 자동으로 따라가지 않는다 (적재 코드나 DB를 사람이 확인해야 함).
    if d["removed"]:
        print(f"  ⚠ 원격에서 사라진 시즌: {d['removed']} — lock을 갱신하지 않습니다.", file=sys.stderr)
        return 1
    if d["schema_changed"]:
        print("  ⚠ 데이터셋 스키마(schema.yaml)가 바뀌었습니다. 컬럼을 확인한 뒤 lock을 직접 고치세요.",
              file=sys.stderr)
        return 1
    if not args.apply:
        return NEW_VERSION
    save_lock({**lock, "revision": revision, "schema_oid": schema, "seasons": {**lock["seasons"], **seasons}})
    print("dataset.lock.json을 갱신했습니다. 다음: load_pitches.py → build_core.py (바뀐 시즌만 처리됨)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

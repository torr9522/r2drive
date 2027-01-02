#!/usr/bin/env python3
"""Read-only data, multi-user, and storage consistency audit CLI for dx-wp (R2 Drive).

Opens SQLite strictly in read-only URI mode and performs zero disk writes or deletions
unless `--clean-expired-uploads` is explicitly requested by an operator.
Exit code: 0 = healthy (0 anomalies), 2 = anomalies detected, 1 = usage/runtime error.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path


TEMP_SUFFIXES = (".tmp", ".part", ".partial", ".bak", ".swp")


def audit_data_dir(data_dir: str) -> dict:
    base = Path(data_dir).resolve()
    db_path = base / "drive.sqlite3"
    storage_dir = base / "storage"
    uploads_dir = base / "uploads"
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_path}")

    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        integrity_rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        integrity_ok = integrity_rows == ["ok"]
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        has_mig = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone())
        schema_versions = (
            [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
            if has_mig else []
        )

        users_rows = [dict(r) for r in conn.execute("SELECT * FROM users").fetchall()]
        users = {r["id"]: r for r in users_rows}
        folders = [dict(r) for r in conn.execute("SELECT * FROM folders").fetchall()]
        files = [dict(r) for r in conn.execute("SELECT * FROM files").fetchall()]
        has_uploads_tbl = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upload_sessions'").fetchone())
        upload_sessions = [dict(r) for r in conn.execute("SELECT * FROM upload_sessions").fetchall()] if has_uploads_tbl else []
        has_settings_tbl = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone())
        app_settings = (
            {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM app_settings").fetchall()}
            if has_settings_tbl else {}
        )
    finally:
        conn.close()

    folder_by_id = {f["id"]: f for f in folders}

    disk_files = {}
    stray_temp_files = []
    if storage_dir.is_dir():
        for root, _, names in os.walk(storage_dir):
            for name in names:
                full = Path(root, name).resolve()
                disk_files[str(full)] = full.stat().st_size
                if name.lower().endswith(TEMP_SUFFIXES) or name.startswith(".tmp"):
                    stray_temp_files.append(str(full))

    missing_disk_files = []
    size_mismatches = []
    path_counts = Counter()
    referenced_paths = set()
    missing_parents = []
    category_mismatches = []
    share_state_anomalies = []
    user_anomalies = []
    upload_anomalies = []
    file_sort_groups = defaultdict(list)
    folder_sort_groups = defaultdict(list)

    for u in users_rows:
        if u.get("role") not in ("admin", "user"):
            user_anomalies.append({"userId": u["id"], "reason": f"invalid_role:{u.get('role')}"})
        if u.get("role") == "user" and not u.get("api_key_hash"):
            user_anomalies.append({"userId": u["id"], "reason": "user_missing_api_key_hash"})

    for f in files:
        sp = str(Path(f["storage_path"]).resolve())
        path_counts[sp] += 1
        referenced_paths.add(sp)
        if sp not in disk_files:
            missing_disk_files.append({"fileId": f["id"], "name": f["name"], "storagePath": f["storage_path"]})
        elif disk_files[sp] != int(f["size"]):
            size_mismatches.append({
                "fileId": f["id"],
                "name": f["name"],
                "dbSize": int(f["size"]),
                "diskSize": disk_files[sp],
            })

        cat = f.get("file_category")
        if cat not in ("drive", "image_host"):
            category_mismatches.append({"type": "file", "id": f["id"], "reason": f"invalid_category:{cat}"})
        if f["user_id"] not in users:
            missing_parents.append({"type": "file", "id": f["id"], "reason": "missing_user"})
        fid = f["folder_id"]
        if fid != "root":
            parent = folder_by_id.get(fid)
            if not parent or parent["user_id"] != f["user_id"]:
                missing_parents.append({"type": "file", "id": f["id"], "folderId": fid})
            elif parent.get("folder_category") != cat:
                category_mismatches.append({
                    "type": "file",
                    "id": f["id"],
                    "fileCategory": cat,
                    "parentCategory": parent.get("folder_category"),
                })

        file_sort_groups[(f["user_id"], cat, fid)].append((f["id"], f.get("sort_order")))

        tok = f.get("share_token")
        is_pub = int(f.get("is_public") or 0)
        if is_pub == 1 and (not tok or tok.strip() != tok):
            share_state_anomalies.append({"type": "file", "id": f["id"], "reason": "public_missing_or_dirty_token"})
        if is_pub == 0 and tok:
            share_state_anomalies.append({"type": "file", "id": f["id"], "reason": "private_has_token"})
        if cat == "image_host" and is_pub != 1:
            share_state_anomalies.append({"type": "file", "id": f["id"], "reason": "image_host_not_public"})

    folder_cycles = []
    reported_cycle_sets = set()
    for d in folders:
        cat = d.get("folder_category")
        if cat not in ("drive", "image_host"):
            category_mismatches.append({"type": "folder", "id": d["id"], "reason": f"invalid_category:{cat}"})
        if d["user_id"] not in users:
            missing_parents.append({"type": "folder", "id": d["id"], "reason": "missing_user"})
        pid = d["parent_id"]
        if pid != "root":
            parent = folder_by_id.get(pid)
            if not parent or parent["user_id"] != d["user_id"]:
                missing_parents.append({"type": "folder", "id": d["id"], "parentId": pid})
            elif parent.get("folder_category") != cat:
                category_mismatches.append({
                    "type": "folder",
                    "id": d["id"],
                    "folderCategory": cat,
                    "parentCategory": parent.get("folder_category"),
                })

        seen = {d["id"]}
        cur = pid
        while cur and cur != "root":
            if cur in seen:
                cyc_key = frozenset(seen)
                if cyc_key not in reported_cycle_sets:
                    reported_cycle_sets.add(cyc_key)
                    folder_cycles.append({"folderId": d["id"], "cycleAt": cur})
                break
            seen.add(cur)
            p = folder_by_id.get(cur)
            cur = p["parent_id"] if p else None

        folder_sort_groups[(d["user_id"], cat, pid)].append((d["id"], d.get("sort_order")))
        tok = d.get("share_token")
        if tok is not None and tok.strip() != tok:
            share_state_anomalies.append({"type": "folder", "id": d["id"], "reason": "dirty_token"})
        if "is_public" in d:
            dpub = int(d.get("is_public") or 0)
            if dpub == 1 and not tok:
                share_state_anomalies.append({"type": "folder", "id": d["id"], "reason": "public_folder_missing_token"})
            if dpub == 0 and tok:
                share_state_anomalies.append({"type": "folder", "id": d["id"], "reason": "private_folder_has_token"})

    orphan_disk_files = [p for p in sorted(disk_files) if p not in referenced_paths]
    duplicate_storage_paths = [
        {"storagePath": sp, "count": cnt}
        for sp, cnt in path_counts.items()
        if cnt > 1
    ]

    sort_order_anomalies = []
    for label, groups in (("folder", folder_sort_groups), ("file", file_sort_groups)):
        for (uid, cat, pid), items in groups.items():
            orders = [o for _, o in items]
            if any(o is None or int(o) < 0 for o in orders):
                sort_order_anomalies.append({"type": label, "parentId": pid, "reason": "negative_or_null"})
            elif len(set(orders)) != len(orders):
                sort_order_anomalies.append({"type": label, "parentId": pid, "reason": "duplicate_sort_order"})

    # Check uploads/ temp directory against active upload_sessions (separate from storage/!)
    ts_now = int(time.time())
    active_part_paths = set()
    active_uploads = 0
    for up in upload_sessions:
        if up.get("status") == "active":
            active_uploads += 1
            tp = str(Path(up["temp_path"]).resolve())
            active_part_paths.add(tp)
            if int(up.get("expires_at") or 0) <= ts_now:
                upload_anomalies.append({"uploadId": up["id"], "reason": "expired_active_session"})
            elif not Path(tp).is_file():
                upload_anomalies.append({"uploadId": up["id"], "reason": "missing_part_file"})
    if uploads_dir.is_dir():
        for entry in uploads_dir.iterdir():
            if entry.is_file():
                full = str(entry.resolve())
                if full not in active_part_paths:
                    upload_anomalies.append({"path": full, "reason": "orphan_upload_part_file"})

    issues = {
        "sqlite_integrity": [] if integrity_ok else integrity_rows,
        "missing_disk_files": missing_disk_files,
        "orphan_disk_files": orphan_disk_files,
        "size_mismatches": size_mismatches,
        "duplicate_storage_paths": duplicate_storage_paths,
        "missing_parents": missing_parents,
        "folder_cycles": folder_cycles,
        "category_mismatches": category_mismatches,
        "sort_order_anomalies": sort_order_anomalies,
        "share_state_anomalies": share_state_anomalies,
        "stray_temp_files": stray_temp_files,
        "user_anomalies": user_anomalies,
        "upload_anomalies": upload_anomalies,
    }
    total_issues = sum(len(v) for v in issues.values())
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from dxwp.keystore import master_key_status as _mk_status
    _mk_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    _mk_conn.row_factory = sqlite3.Row
    try:
        _mks = _mk_status(_mk_conn, data_dir=base)
    finally:
        _mk_conn.close()
    mk_report = {
        "status": _mks["status"],
        "keyId": _mks["keyId"],
        "viewableKeyUsers": sum(1 for u in users_rows if u.get("role") != "admin" and u.get("api_key_encrypted")),
        "legacyHashOnlyUsers": sum(1 for u in users_rows if u.get("role") != "admin" and u.get("api_key_hash") and not u.get("api_key_encrypted")),
    }
    return {
        "readOnly": True,
        "dataDir": str(base),
        "schemaUserVersion": user_version,
        "schemaMigrations": schema_versions,
        "sqliteIntegrityOk": integrity_ok,
        "masterKey": mk_report,
        "storageSettings": {
            "maxSingleFileBytes": (
                int(app_settings["max_single_file_bytes"])
                if str(app_settings.get("max_single_file_bytes") or "").isdigit()
                else None
            ),
            "singleFileUnlimited": not str(app_settings.get("max_single_file_bytes") or "").isdigit(),
        },
        "counts": {
            "users": len(users),
            "admins": sum(1 for u in users_rows if u.get("role") == "admin"),
            "ordinaryUsers": sum(1 for u in users_rows if u.get("role") == "user"),
            "folders": len(folders),
            "dbFiles": len(files),
            "diskFiles": len(disk_files),
            "activeUploads": active_uploads,
        },
        "totalIssues": total_issues,
        "issues": issues,
    }


def main():
    parser = argparse.ArgumentParser(description="dx-wp 只读数据与存储巡检工具（默认零写入）")
    parser.add_argument("--data-dir", required=True, help="dx-wp 数据目录（含 drive.sqlite3 与 storage/）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    parser.add_argument("--clean-expired-uploads", action="store_true", help="显式清理过期上传任务与孤立 .part 临时文件（非只读）")
    args = parser.parse_args()

    if args.clean_expired_uploads:
        os.environ["R2_DRIVE_DATA"] = str(Path(args.data_dir).resolve())
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from dxwp.storage import sweep_expired_uploads
        cleaned = sweep_expired_uploads(clean_orphans=True)
        print(json.dumps({"cleaned": cleaned}, ensure_ascii=False))

    try:
        report = audit_data_dir(args.data_dir)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        c = report["counts"]
        print(f"dx-wp Audit ({report['dataDir']})")
        print(f"  SQLite integrity: {'OK' if report['sqliteIntegrityOk'] else 'FAIL'} (user_version={report['schemaUserVersion']}, migrations={report['schemaMigrations']})")
        print(f"  Counts: users={c['users']} (admins={c['admins']}, ordinary={c['ordinaryUsers']}), folders={c['folders']}, db_files={c['dbFiles']}, disk_files={c['diskFiles']}, active_uploads={c['activeUploads']}")
        print(f"  Total anomalies: {report['totalIssues']}")
        for k, v in report["issues"].items():
            if v:
                print(f"  - {k}: {len(v)}")
    sys.exit(0 if report["totalIssues"] == 0 else 2)


if __name__ == "__main__":
    main()

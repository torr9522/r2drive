#!/usr/bin/env python3
"""Read-only data & storage consistency audit CLI for dx-wp (R2 Drive).

Opens SQLite strictly in read-only URI mode and performs zero disk writes or deletions.
Exit code: 0 = healthy (0 anomalies), 2 = anomalies detected, 1 = usage/runtime error.
"""
import argparse
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path


TEMP_SUFFIXES = (".tmp", ".part", ".partial", ".bak", ".swp")


def audit_data_dir(data_dir: str) -> dict:
    base = Path(data_dir).resolve()
    db_path = base / "drive.sqlite3"
    storage_dir = base / "storage"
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

        users = {r["id"] for r in conn.execute("SELECT id FROM users").fetchall()}
        folders = [dict(r) for r in conn.execute("SELECT * FROM folders").fetchall()]
        files = [dict(r) for r in conn.execute("SELECT * FROM files").fetchall()]
    finally:
        conn.close()

    folder_by_id = {f["id"]: f for f in folders}

    # Walk storage/ read-only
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
    file_sort_groups = defaultdict(list)
    folder_sort_groups = defaultdict(list)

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

    duplicate_storage_paths = [
        {"storagePath": p, "count": c} for p, c in path_counts.items() if c > 1
    ]
    orphan_disk_files = sorted(p for p in disk_files if p not in referenced_paths)

    # Folder checks: parents, cycles, categories, sort_order, share state
    folder_cycles = []
    seen_cycle_sets = set()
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

        # Cycle check
        visited = []
        cur = d["id"]
        while cur and cur != "root":
            if cur in visited:
                cycle = visited[visited.index(cur):]
                key = frozenset(cycle)
                if key not in seen_cycle_sets:
                    seen_cycle_sets.add(key)
                    folder_cycles.append(cycle)
                break
            visited.append(cur)
            node = folder_by_id.get(cur)
            if not node:
                break
            cur = node["parent_id"]

        folder_sort_groups[(d["user_id"], cat, pid)].append((d["id"], d.get("sort_order")))
        tok = d.get("share_token")
        if tok is not None and (not isinstance(tok, str) or not tok.strip() or tok != tok.strip()):
            share_state_anomalies.append({"type": "folder", "id": d["id"], "reason": "dirty_folder_token"})

    sort_order_anomalies = []
    for kind, groups in (("folder", folder_sort_groups), ("file", file_sort_groups)):
        for scope, entries in groups.items():
            orders = []
            for item_id, order in entries:
                if order is None or not isinstance(order, int) or order < 0:
                    sort_order_anomalies.append({"type": kind, "id": item_id, "reason": f"invalid_sort_order:{order}"})
                else:
                    orders.append(order)
            if len(orders) != len(set(orders)):
                sort_order_anomalies.append({"type": kind, "scope": list(scope), "reason": "duplicate_sort_order"})

    issue_buckets = {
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
    }
    total_issues = sum(len(v) for v in issue_buckets.values())
    return {
        "readOnly": True,
        "dataDir": str(base),
        "schemaUserVersion": user_version,
        "schemaMigrations": schema_versions,
        "sqliteIntegrityOk": integrity_ok,
        "counts": {
            "users": len(users),
            "folders": len(folders),
            "dbFiles": len(files),
            "diskFiles": len(disk_files),
        },
        "totalIssues": total_issues,
        "issues": issue_buckets,
    }


def main():
    parser = argparse.ArgumentParser(description="Read-only integrity and orphan file auditor for dx-wp.")
    parser.add_argument("--data-dir", default=os.environ.get("R2_DRIVE_DATA", "/opt/r2-drive/data"))
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print full JSON report")
    args = parser.parse_args()

    report = audit_data_dir(args.data_dir)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        c = report["counts"]
        print(f"dx-wp Read-Only Audit ({report['dataDir']})")
        print(f"  SQLite integrity : {'OK' if report['sqliteIntegrityOk'] else 'FAIL'} (user_version={report['schemaUserVersion']}, migrations={report['schemaMigrations']})")
        print(f"  Counts           : users={c['users']}, folders={c['folders']}, db_files={c['dbFiles']}, disk_files={c['diskFiles']}")
        print(f"  Total anomalies  : {report['totalIssues']}")
        for key, items in report["issues"].items():
            if items:
                print(f"  [!] {key}: {len(items)}")
    sys.exit(0 if report["totalIssues"] == 0 else 2)


if __name__ == "__main__":
    main()

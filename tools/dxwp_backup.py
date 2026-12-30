#!/usr/bin/env python3
"""Manual full backup & restore CLI for dx-wp (R2 Drive).

Consistency model:
  Coordinates cross-process point-in-time snapshots with the running app via an
  advisory POSIX flock on `<data_dir>/.dxwp-write.lock` (app acquires LOCK_SH on
  mutations; backup acquires LOCK_EX strictly around SQLite Online Backup API +
  storage entity staging, then releases LOCK_EX before SHA256 hashing and tar.gz
  compression). Zero external daemons, zero cron/systemd timers.

Safety guarantees:
  - Excludes server infrastructure secrets (Caddy certs, SSH keys, .env files).
  - Pre-checks output directory write permission and free disk space.
  - Writes archive to hidden `.tmp` file, fsyncs, sets 0600, and atomically replaces
    target only after complete verification (never corrupts a previous valid backup).
  - Restore refuses non-empty target directories by default and verifies DB & every
    file SHA256 before moving into target.
"""
import argparse
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path


FORMAT_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[1]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def git_head_short() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, stderr=subprocess.DEVNULL)
        return out.decode().strip()
    except Exception:
        return "unknown"


@contextlib.contextmanager
def exclusive_snapshot_lock(data_dir: Path, timeout_sec: float = 30.0):
    lock_path = data_dir / ".dxwp-write.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"获取备份一致性写锁超时 ({timeout_sec}s)，请稍后重试或在维护窗口执行")
                time.sleep(0.02)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def sqlite_online_backup(src_db: Path, dst_db: Path) -> None:
    src = sqlite3.connect(f"file:{src_db.as_posix()}?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(str(dst_db), timeout=30)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()


def create_backup(data_dir: str, output_path: str, lock_timeout: float = 30.0) -> dict:
    src_base = Path(data_dir).resolve()
    src_db = src_base / "drive.sqlite3"
    src_storage = src_base / "storage"
    out_file = Path(output_path).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)

    if not src_db.is_file():
        raise FileNotFoundError(f"源数据库不存在: {src_db}")
    if not os.access(out_file.parent, os.W_OK | os.X_OK):
        raise PermissionError(f"目标目录无写入权限: {out_file.parent}")

    # Estimate size & pre-check disk space
    est_bytes = src_db.stat().st_size
    if src_storage.is_dir():
        for root, _, names in os.walk(src_storage):
            for n in names:
                try:
                    est_bytes += Path(root, n).stat().st_size
                except FileNotFoundError:
                    pass
    free_out = shutil.disk_usage(out_file.parent).free
    min_free_override = int(os.environ.get("DXWP_BACKUP_MIN_FREE_BYTES", "0") or "0")
    required = max(int(est_bytes * 2.25) + 10 * 1024 * 1024, min_free_override)
    if free_out < required:
        raise RuntimeError(f"目标磁盘剩余空间不足: 可用 {free_out} B, 预估需要 {required} B")

    tmp_archive = out_file.with_name(f".{out_file.name}.{os.getpid()}.tmp")
    staging = Path(tempfile.mkdtemp(prefix="dxwp-backup-stage-", dir=out_file.parent))
    hook_delay_ms = int(os.environ.get("DXWP_BACKUP_HOOK_AFTER_DB_MS", "0") or "0")
    try:
        os.chmod(staging, 0o700)
        staged_db = staging / "drive.sqlite3"
        staged_storage = staging / "storage"
        staged_storage.mkdir(mode=0o700, exist_ok=True)

        # --- POINT-IN-TIME CONSISTENT SNAPSHOT WINDOW (LOCK_EX) ---
        t0 = time.monotonic()
        with exclusive_snapshot_lock(src_base, timeout_sec=lock_timeout):
            sqlite_online_backup(src_db, staged_db)
            if hook_delay_ms > 0:
                time.sleep(hook_delay_ms / 1000.0)

            conn = sqlite3.connect(str(staged_db))
            conn.row_factory = sqlite3.Row
            try:
                db_files = [dict(r) for r in conn.execute("SELECT id, name, storage_path, size FROM files").fetchall()]
            finally:
                conn.close()

            staged_entries = []
            copied_rel = set()
            for row in db_files:
                sp = Path(row["storage_path"]).resolve()
                if not sp.is_file():
                    raise FileNotFoundError(f"数据库引用的文件实体缺失: {row['id']} -> {sp}")
                try:
                    rel = sp.relative_to(src_storage.resolve())
                except ValueError:
                    rel = Path(sp.parent.name) / sp.name
                rel_posix = rel.as_posix()
                if rel_posix in copied_rel:
                    continue
                dst_file = staged_storage / rel
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sp, dst_file)
                sz = dst_file.stat().st_size
                if sz != int(row["size"]):
                    raise RuntimeError(f"文件大小与数据库记录不一致: {row['id']} (db={row['size']}, disk={sz})")
                copied_rel.add(rel_posix)
                staged_entries.append((row["id"], f"storage/{rel_posix}", dst_file, sz))
        lock_hold_ms = round((time.monotonic() - t0) * 1000.0, 1)
        # --- END SNAPSHOT WINDOW (normal app writes resume immediately) ---

        # Verify snapshot DB integrity, compute SHA256s, and package outside lock
        conn = sqlite3.connect(str(staged_db))
        conn.row_factory = sqlite3.Row
        try:
            integ = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
            if integ != ["ok"]:
                raise RuntimeError(f"数据库快照完整性校验失败: {integ}")
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
            has_mig = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone())
            migrations = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()] if has_mig else []
            counts = {
                "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "folders": conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0],
                "files": conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
            }
        finally:
            conn.close()

        manifest_files = []
        total_storage_bytes = 0
        for file_id, rel_path, dst_file, sz in staged_entries:
            total_storage_bytes += sz
            manifest_files.append({
                "fileId": file_id,
                "relPath": rel_path,
                "size": sz,
                "sha256": sha256_file(dst_file),
            })

        if os.environ.get("DXWP_BACKUP_SIMULATE_ABORT") == "1":
            raise RuntimeError("simulated mid-backup abort")

        db_sha = sha256_file(staged_db)
        manifest = {
            "formatVersion": FORMAT_VERSION,
            "brand": "dx-wp",
            "consistencyModel": "cross-process-flock-point-in-time",
            "createdAt": int(time.time()),
            "appCommit": git_head_short(),
            "schemaUserVersion": user_version,
            "schemaMigrations": migrations,
            "counts": counts,
            "dbSize": staged_db.stat().st_size,
            "dbSha256": db_sha,
            "totalStorageBytes": total_storage_bytes,
            "files": manifest_files,
        }
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        with tarfile.open(tmp_archive, "w:gz") as tar:
            tar.add(manifest_path, arcname="manifest.json")
            tar.add(staged_db, arcname="drive.sqlite3")
            for item in manifest_files:
                tar.add(staging / item["relPath"], arcname=item["relPath"])

        with tmp_archive.open("rb") as f:
            os.fsync(f.fileno())
        os.chmod(tmp_archive, 0o600)
        os.replace(tmp_archive, out_file)

        return {
            "ok": True,
            "output": str(out_file),
            "consistencyModel": "cross-process-flock-point-in-time",
            "lockHoldMs": lock_hold_ms,
            "archiveSize": out_file.stat().st_size,
            "archiveSha256": sha256_file(out_file),
            "counts": counts,
            "totalStorageBytes": total_storage_bytes,
            "schemaUserVersion": user_version,
        }
    except Exception:
        if tmp_archive.exists():
            tmp_archive.unlink()
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _safe_extract_tar(tar: tarfile.TarFile, dest: Path) -> None:
    dest_resolved = dest.resolve()
    for member in tar.getmembers():
        if member.issym() or member.islnk() or member.isdev() or member.isfifo():
            raise RuntimeError(f"备份包包含非法特殊文件: {member.name}")
        target = (dest / member.name).resolve()
        try:
            target.relative_to(dest_resolved)
        except ValueError:
            raise RuntimeError(f"备份包存在路径穿越风险: {member.name}")
    tar.extractall(dest)


def restore_backup(backup_path: str, target_dir: str, force: bool = False) -> dict:
    archive = Path(backup_path).resolve()
    target = Path(target_dir).resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"备份文件不存在: {archive}")

    if target.exists():
        existing_entries = list(target.iterdir())
        if existing_entries and not force:
            raise RuntimeError(f"目标目录非空，默认禁止覆盖（如需覆盖请显式传入 --force）: {target}")
    else:
        target.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(prefix="dxwp-restore-stage-", dir=target.parent))
    try:
        os.chmod(staging, 0o700)
        with tarfile.open(archive, "r:gz") as tar:
            _safe_extract_tar(tar, staging)

        manifest_path = staging / "manifest.json"
        staged_db = staging / "drive.sqlite3"
        if not manifest_path.is_file() or not staged_db.is_file():
            raise RuntimeError("备份包缺少 manifest.json 或 drive.sqlite3")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("formatVersion") != FORMAT_VERSION:
            raise RuntimeError(f"不支持的备份格式版本: {manifest.get('formatVersion')}")

        actual_db_sha = sha256_file(staged_db)
        if actual_db_sha != manifest.get("dbSha256"):
            raise RuntimeError("数据库 SHA256 校验失败，已中止恢复")

        for item in manifest.get("files", []):
            rel = item["relPath"]
            f_path = (staging / rel).resolve()
            f_path.relative_to(staging.resolve())
            if not f_path.is_file():
                raise RuntimeError(f"备份文件实体缺失: {rel}")
            if f_path.stat().st_size != int(item["size"]):
                raise RuntimeError(f"文件大小不匹配: {rel}")
            if sha256_file(f_path) != item["sha256"]:
                raise RuntimeError(f"文件 SHA256 校验失败: {rel}")

        target_storage = target / "storage"
        conn = sqlite3.connect(str(staged_db))
        conn.row_factory = sqlite3.Row
        try:
            integ = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
            if integ != ["ok"]:
                raise RuntimeError(f"恢复数据库完整性校验失败: {integ}")
            rel_by_id = {item["fileId"]: item["relPath"] for item in manifest.get("files", [])}
            conn.execute("BEGIN IMMEDIATE")
            for row in conn.execute("SELECT id, user_id, storage_path FROM files").fetchall():
                rel = rel_by_id.get(row["id"])
                if rel:
                    sub = rel[len("storage/"):] if rel.startswith("storage/") else rel
                    new_sp = str((target_storage / sub).resolve())
                else:
                    new_sp = str((target_storage / row["user_id"] / Path(row["storage_path"]).name).resolve())
                conn.execute("UPDATE files SET storage_path = ? WHERE id = ?", (new_sp, row["id"]))
            conn.commit()
        finally:
            conn.close()

        if force and target.exists():
            for child in target.iterdir():
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()

        target.mkdir(parents=True, exist_ok=True)
        os.chmod(target, 0o700)
        dst_db = target / "drive.sqlite3"
        shutil.move(str(staged_db), str(dst_db))
        os.chmod(dst_db, 0o600)

        staged_storage = staging / "storage"
        if staged_storage.is_dir():
            shutil.move(str(staged_storage), str(target_storage))
        else:
            target_storage.mkdir(mode=0o700, exist_ok=True)
        os.chmod(target_storage, 0o700)
        for root, dirs, files in os.walk(target_storage):
            for d in dirs:
                os.chmod(Path(root, d), 0o700)
            for fn in files:
                os.chmod(Path(root, fn), 0o600)

        return {
            "ok": True,
            "targetDir": str(target),
            "restoredCounts": manifest.get("counts"),
            "verifiedFiles": len(manifest.get("files", [])),
            "schemaUserVersion": manifest.get("schemaUserVersion"),
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Manual full backup & restore tool for dx-wp.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bak = sub.add_parser("backup", help="Create a point-in-time consistent manual full backup archive")
    p_bak.add_argument("--data-dir", default=os.environ.get("R2_DRIVE_DATA", "/opt/r2-drive/data"))
    p_bak.add_argument("--output", required=True, help="Output .tar.gz path")
    p_bak.add_argument("--lock-timeout", type=float, default=30.0, help="Seconds to wait for exclusive snapshot lock")

    p_res = sub.add_parser("restore", help="Restore a backup archive into a target data directory")
    p_res.add_argument("--backup", required=True, help="Input .tar.gz backup archive")
    p_res.add_argument("--target-dir", required=True, help="Target data directory (must be empty unless --force)")
    p_res.add_argument("--force", action="store_true", help="Allow overwriting a non-empty target directory")

    args = parser.parse_args()
    if args.cmd == "backup":
        res = create_backup(args.data_dir, args.output, lock_timeout=args.lock_timeout)
    else:
        res = restore_backup(args.backup, args.target_dir, force=args.force)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

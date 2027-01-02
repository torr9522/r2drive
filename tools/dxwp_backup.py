#!/usr/bin/env python3
"""Low-resource manual full backup & restore CLI for dx-wp (R2 Drive).

Consistency & Low-Resource Model (v2.1.0):
  - Coordinates point-in-time snapshots with the running app via advisory POSIX flock on
    `<data_dir>/.dxwp-write.lock` (app holds LOCK_SH; backup holds LOCK_EX strictly around
    SQLite Online Backup API + same-FS hardlink snapshot of DB-referenced storage entities).
  - Hardlink snapshotting eliminates 2x storage copy disk amplification and shrinks LOCK_EX
    hold time to milliseconds on same-filesystem deployments (gracefully falls back to
    streaming copy on cross-filesystem targets).
  - Supports `--compression none|fast|default` (default `fast`, gzip level 1) to protect
    1 vCPU / 1 GB RAM VPS from CPU/IO spikes; restore auto-detects `.tar` and `.tar.gz`.
  - Prevents concurrent backups via `.dxwp-backup.lock`, rejects output paths inside data_dir,
    excludes incomplete `uploads/*.part`, and never enables cron/systemd timers.
"""
import argparse
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
IO_BUF = 65536


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(IO_BUF)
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
def backup_concurrency_lock(lock_dir: Path):
    lock_path = lock_dir / ".dxwp-backup.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                raise RuntimeError("已有另一个手动备份任务正在运行，已拒绝并发备份") from exc
            raise
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextlib.contextmanager
def exclusive_snapshot_lock(data_dir: Path, timeout_sec: float = 30.0):
    lock_path = data_dir / ".dxwp-write.lock"
    existed = lock_path.exists()
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    if not existed and hasattr(os, "geteuid") and os.geteuid() == 0:
        db_file = data_dir / "drive.sqlite3"
        try:
            st = db_file.stat() if db_file.exists() else data_dir.stat()
            if st.st_uid != 0 or st.st_gid != 0:
                os.fchown(fd, st.st_uid, st.st_gid)
        except OSError:
            pass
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


def sqlite_online_backup(src_db: Path, dst_db: Path):
    src_conn = sqlite3.connect(str(src_db), timeout=15)
    dst_conn = sqlite3.connect(str(dst_db))
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()


def create_backup(
    data_dir: str,
    output_path: str,
    lock_timeout: float = 30.0,
    compression: str = "fast",
    low_priority: bool = True,
    mode: str = "data",
) -> dict:
    if mode not in ("data", "full"):
        raise ValueError(f"不支持的备份模式: {mode}（仅支持 data 或 full）")
    sys.path.insert(0, str(REPO_ROOT))
    from dxwp.config import APP_VERSION
    from dxwp.keystore import decrypt_user_api_key, load_master_key, master_key_path
    src_base = Path(data_dir).resolve()
    src_db = src_base / "drive.sqlite3"
    src_storage = src_base / "storage"
    out_file = Path(output_path).resolve()

    if compression not in ("none", "fast", "default"):
        raise ValueError(f"不支持的压缩级别: {compression}")
    if out_file == src_base or src_base in out_file.parents:
        raise ValueError(f"备份输出路径不得位于源数据目录内部: {out_file}")

    out_file.parent.mkdir(parents=True, exist_ok=True)
    if not src_db.is_file():
        raise FileNotFoundError(f"源数据库不存在: {src_db}")
    if not os.access(out_file.parent, os.W_OK | os.X_OK):
        raise PermissionError(f"目标目录无写入权限: {out_file.parent}")
    # Also respect read-only directory mode bits (0500/0555) even when invoked as root
    dir_mode = None
    try:
        dir_mode = out_file.parent.stat().st_mode
    except OSError:
        pass
    if dir_mode is not None and (dir_mode & 0o222) == 0:
        raise PermissionError(f"目标目录处于只读权限 ({oct(dir_mode & 0o777)}): {out_file.parent}")

    if low_priority and hasattr(os, "nice"):
        try:
            os.nice(10)
        except OSError:
            pass

    # Pre-check disk space: hardlink snapshot needs ~1.15x output size instead of 2.25x
    est_bytes = src_db.stat().st_size
    if src_storage.is_dir():
        for root, _, names in os.walk(src_storage):
            for n in names:
                try:
                    est_bytes += Path(root, n).stat().st_size
                except FileNotFoundError:
                    pass

    same_fs = False
    try:
        same_fs = os.stat(src_base).st_dev == os.stat(out_file.parent).st_dev
    except OSError:
        same_fs = False

    free_out = shutil.disk_usage(out_file.parent).free
    min_free_override = int(os.environ.get("DXWP_BACKUP_MIN_FREE_BYTES", "0") or "0")
    mult = 1.2 if same_fs else 2.15
    required = max(int(est_bytes * mult) + 10 * 1024 * 1024, min_free_override)
    if free_out < required:
        raise RuntimeError(f"目标磁盘剩余空间不足: 可用 {free_out} B, 预估需要 {required} B")

    force_cross_fs = os.environ.get("DXWP_BACKUP_FORCE_CROSS_FS") == "1"
    stage_min_free = int(os.environ.get("DXWP_BACKUP_STAGE_MIN_FREE_BYTES", "0") or "0")
    stage_parent = out_file.parent if force_cross_fs else (src_base if os.access(src_base, os.W_OK | os.X_OK) else out_file.parent)
    stage_free = shutil.disk_usage(stage_parent).free
    stage_needed = max(src_db.stat().st_size + (est_bytes if force_cross_fs else 0) + 4 * 1024 * 1024, stage_min_free)
    if stage_free < stage_needed:
        raise RuntimeError(f"临时快照目录剩余空间不足: 可用 {stage_free} B, 预估需要 {stage_needed} B")

    with backup_concurrency_lock(out_file.parent):
        tmp_archive = out_file.with_name(f".{out_file.name}.{os.getpid()}.tmp")
        staging = Path(tempfile.mkdtemp(prefix=".dxwp-bkstage-", dir=stage_parent))
        hook_delay_ms = int(os.environ.get("DXWP_BACKUP_HOOK_AFTER_DB_MS", "0") or "0")
        pack_delay_ms = int(os.environ.get("DXWP_BACKUP_HOOK_BEFORE_PACK_MS", "0") or "0")
        used_hardlinks = False
        prev_sigterm = None
        def _on_term(signum, frame):
            raise SystemExit(128 + signum)
        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _on_term)
        except (ValueError, OSError):
            prev_sigterm = None
        try:
            os.chmod(staging, 0o700)
            staged_db = staging / "drive.sqlite3"
            staged_storage = staging / "storage"
            staged_storage.mkdir(mode=0o700, exist_ok=True)

            staged_mk = None
            mk_meta = None
            # --- POINT-IN-TIME CONSISTENT SNAPSHOT WINDOW (LOCK_EX) ---
            t0 = time.monotonic()
            with exclusive_snapshot_lock(src_base, timeout_sec=lock_timeout):
                sqlite_online_backup(src_db, staged_db)
                if mode == "full":
                    src_mk = master_key_path(data_dir=src_base)
                    conn_mk_chk = sqlite3.connect(str(staged_db))
                    conn_mk_chk.row_factory = sqlite3.Row
                    try:
                        ucols = {r["name"] for r in conn_mk_chk.execute("PRAGMA table_info(users)").fetchall()}
                        enc_rows = []
                        if "api_key_encrypted" in ucols:
                            enc_rows = conn_mk_chk.execute(
                                "SELECT id, api_key_hash, api_key_encrypted FROM users WHERE api_key_encrypted IS NOT NULL AND api_key_encrypted != ''"
                            ).fetchall()
                        raw_mk, mk_kid = load_master_key(conn_mk_chk, create_if_safe=False, data_dir=src_base)
                        if enc_rows and (raw_mk is None or not src_mk.is_file()):
                            raise RuntimeError("完整迁移备份失败：数据库存在已加密用户密钥，但加密主密钥文件缺失或不可读，已拒绝生成不完整归档")
                        if src_mk.is_file() and raw_mk is not None:
                            # Verify every encrypted key row decrypts cleanly under this point-in-time master key
                            for er in enc_rows:
                                decrypt_user_api_key(conn_mk_chk, er["id"], er["api_key_hash"] or "", er["api_key_encrypted"], data_dir=src_base)
                            staged_sec = staging / "secrets"
                            staged_sec.mkdir(mode=0o700, exist_ok=True)
                            staged_mk = staged_sec / "master.key"
                            fd_mk = os.open(str(staged_mk), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                            try:
                                os.write(fd_mk, src_mk.read_bytes())
                                os.fsync(fd_mk)
                            finally:
                                os.close(fd_mk)
                            os.chmod(staged_mk, 0o600)
                            mk_meta = {
                                "archivePath": "secrets/master.key",
                                "keyId": mk_kid,
                                "size": staged_mk.stat().st_size,
                                "sha256": sha256_file(staged_mk),
                                "verifiedEncryptedKeys": len(enc_rows),
                            }
                    finally:
                        conn_mk_chk.close()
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
                    if force_cross_fs:
                        shutil.copy2(sp, dst_file)
                    else:
                        try:
                            os.link(sp, dst_file)
                            used_hardlinks = True
                        except OSError:
                            shutil.copy2(sp, dst_file)
                    sz = dst_file.stat().st_size
                    if sz != int(row["size"]):
                        raise RuntimeError(f"文件大小与数据库记录不一致: {row['id']} (db={row['size']}, disk={sz})")
                    copied_rel.add(rel_posix)
                    staged_entries.append((row["id"], f"storage/{rel_posix}", dst_file, sz))
            lock_hold_ms = round((time.monotonic() - t0) * 1000.0, 1)
            # --- END SNAPSHOT WINDOW ---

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

            db_sha = sha256_file(staged_db)
            manifest_files = []
            total_storage_bytes = 0
            for fid, arc_path, disk_path, sz in staged_entries:
                manifest_files.append({
                    "fileId": fid,
                    "archivePath": arc_path,
                    "size": sz,
                    "sha256": sha256_file(disk_path),
                })
                total_storage_bytes += sz

            manifest = {
                "formatVersion": 3 if mode == "full" else 2,
                "backupMode": mode,
                "sensitive": mode == "full",
                "brand": "dx-wp",
                "appVersion": APP_VERSION,
                "createdAt": int(time.time()),
                "gitCommit": git_head_short(),
                "consistencyModel": "cross-process-flock-point-in-time",
                "snapshotStrategy": "hardlink-stream" if used_hardlinks else "copy-stream",
                "compression": compression,
                "lockHoldMs": lock_hold_ms,
                "sourceDataDir": str(src_base),
                "schemaUserVersion": user_version,
                "schemaMigrations": migrations,
                "counts": counts,
                "database": {
                    "archivePath": "drive.sqlite3",
                    "size": staged_db.stat().st_size,
                    "sha256": db_sha,
                },
                "files": manifest_files,
                "totalStorageBytes": total_storage_bytes,
                "masterKey": mk_meta,
            }
            manifest_path = staging / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

            if pack_delay_ms > 0:
                time.sleep(pack_delay_ms / 1000.0)
            if compression == "none":
                tar_ctx = tarfile.open(tmp_archive, "w")
            elif compression == "fast":
                tar_ctx = tarfile.open(tmp_archive, "w:gz", compresslevel=1)
            else:
                tar_ctx = tarfile.open(tmp_archive, "w:gz", compresslevel=6)

            with tar_ctx as tf:
                tf.add(manifest_path, arcname="manifest.json")
                tf.add(staged_db, arcname="drive.sqlite3")
                if staged_mk is not None and staged_mk.is_file():
                    ti = tf.gettarinfo(str(staged_mk), arcname="secrets/master.key")
                    ti.mode = 0o600
                    with open(staged_mk, "rb") as mkf:
                        tf.addfile(ti, mkf)
                for _, arc_path, disk_path, _ in staged_entries:
                    tf.add(disk_path, arcname=arc_path)

            with open(tmp_archive, "rb") as f:
                os.fsync(f.fileno())
            if os.environ.get("DXWP_BACKUP_SIMULATE_ABORT") == "1":
                raise RuntimeError("simulated mid-backup abort")
            os.chmod(tmp_archive, 0o600)
            os.replace(tmp_archive, out_file)

            res_out = {
                "ok": True,
                "output": str(out_file),
                "backupMode": mode,
                "includesMasterKey": mk_meta is not None,
                "masterKeyId": mk_meta["keyId"] if mk_meta else None,
                "sensitive": mode == "full",
                "consistencyModel": "cross-process-flock-point-in-time",
                "snapshotStrategy": manifest["snapshotStrategy"],
                "compression": compression,
                "lockHoldMs": lock_hold_ms,
                "archiveSize": out_file.stat().st_size,
                "archiveSha256": sha256_file(out_file),
                "counts": counts,
                "totalStorageBytes": total_storage_bytes,
                "schemaUserVersion": user_version,
            }
            if mode == "full":
                res_out["sensitiveWarning"] = "完整迁移备份包含用户数据与内部加密主密钥（权限 0600），属高度敏感文件，请仅离线私密保管，切勿上传公共仓库或 Git。"
            return res_out
        except BaseException:
            try:
                if tmp_archive.exists():
                    tmp_archive.unlink()
            except OSError:
                pass
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            if prev_sigterm is not None:
                try:
                    signal.signal(signal.SIGTERM, prev_sigterm)
                except (ValueError, OSError):
                    pass


def _safe_extract_tar(tf: tarfile.TarFile, dest: Path):
    dest_resolved = dest.resolve()
    for member in tf.getmembers():
        if member.isdev() or member.issym() or member.islnk():
            raise RuntimeError(f"备份包包含不允许的特殊文件项: {member.name}")
        target = (dest / member.name).resolve()
        if not str(target).startswith(str(dest_resolved) + os.sep) and target != dest_resolved:
            raise RuntimeError(f"备份包存在路径穿越风险: {member.name}")
    tf.extractall(dest)


def export_master_key(data_dir: str, output_path: str) -> dict:
    sys.path.insert(0, str(REPO_ROOT))
    from dxwp.keystore import key_fingerprint, load_master_key, master_key_path

    src_base = Path(data_dir).resolve()
    kp = master_key_path(data_dir=src_base)
    raw, kid = load_master_key(None, create_if_safe=False, data_dir=src_base)
    if raw is None or not kp.is_file():
        raise FileNotFoundError(f"加密主密钥不存在: {kp}")
    out = Path(output_path).resolve()
    if out == src_base or src_base in out.parents:
        raise ValueError(f"主密钥备份输出路径不得位于源数据目录内部: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    data = kp.read_bytes()
    fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, out)
    os.chmod(out, 0o600)
    return {
        "ok": True,
        "output": str(out),
        "keyId": kid,
        "fileSha256": sha256_file(out),
        "notice": "该文件包含独立加密主密钥，请与普通源码 Bundle 及常规数据备份分开离线保存。",
    }


def _apply_owner_from_dir(ref_dir: Path, path_obj: Path):
    if os.name != "posix" or os.geteuid() != 0:
        return
    try:
        st = ref_dir.stat()
        if st.st_uid != 0 or st.st_gid != 0:
            os.chown(str(path_obj), st.st_uid, st.st_gid)
    except OSError:
        pass


def restore_backup(backup_path: str, target_dir: str, force: bool = False, master_key_file: str = None) -> dict:
    sys.path.insert(0, str(REPO_ROOT))
    from dxwp.keystore import decrypt_user_api_key, load_master_key, master_key_path

    archive = Path(backup_path).resolve()
    target = Path(target_dir).resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"备份文件不存在: {archive}")

    if target.exists():
        existing_entries = list(target.iterdir())
        if existing_entries and not force:
            raise RuntimeError(f"目标目录非空，默认拒绝覆盖: {target}（如确需覆盖请确认已停服并使用 --force）")
    else:
        target.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(prefix="dxwp-restore-stage-", dir=target.parent))
    try:
        os.chmod(staging, 0o700)
        with tarfile.open(archive, "r:*") as tf:
            _safe_extract_tar(tf, staging)

        manifest_path = staging / "manifest.json"
        if not manifest_path.is_file():
            raise RuntimeError("备份包缺少 manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        backup_mode = manifest.get("backupMode") or ("full" if manifest.get("masterKey") else "data")

        # Space pre-check before copying into target_dir
        db_info = manifest.get("database") or {}
        est_restore_bytes = int(db_info.get("size") or 0) + int(manifest.get("totalStorageBytes") or 0) + 4 * 1024 * 1024
        override_free = os.environ.get("DXWP_RESTORE_TEST_FREE_BYTES")
        avail_bytes = (
            int(override_free)
            if override_free is not None and override_free.isdigit()
            else shutil.disk_usage(target).free
        )
        if avail_bytes < est_restore_bytes:
            raise RuntimeError(f"恢复目标分区剩余空间不足: 可用 {avail_bytes} B, 预估需要 {est_restore_bytes} B")

        staged_db = staging / db_info.get("archivePath", "drive.sqlite3")
        if not staged_db.is_file():
            raise RuntimeError("备份包缺少 drive.sqlite3")
        actual_db_sha = sha256_file(staged_db)
        if actual_db_sha != db_info.get("sha256"):
            raise RuntimeError(f"数据库 SHA256 校验失败: expected={db_info.get('sha256')} actual={actual_db_sha}")

        storage_src = staging / "storage"
        for item in manifest.get("files", []):
            fp = staging / item["archivePath"]
            if not fp.is_file():
                raise RuntimeError(f"备份包缺少实体文件: {item['archivePath']}")
            if fp.stat().st_size != int(item["size"]):
                raise RuntimeError(f"实体文件大小不匹配: {item['archivePath']}")
            actual_sha = sha256_file(fp)
            if actual_sha != item["sha256"]:
                raise RuntimeError(f"实体文件 SHA256 校验失败: {item['archivePath']}")

        # Validate SQLite integrity, check encrypted user keys, and validate master key ALL in staging BEFORE modifying target!
        mk_meta = manifest.get("masterKey")
        mk_bytes_to_write = None
        mk_source = None
        mk_key_id = None
        verified_enc_keys = 0
        has_enc_users = False

        conn_stage = sqlite3.connect(str(staged_db))
        conn_stage.row_factory = sqlite3.Row
        try:
            integ = [r[0] for r in conn_stage.execute("PRAGMA integrity_check").fetchall()]
            if integ != ["ok"]:
                raise RuntimeError(f"归档内数据库完整性校验失败: {integ}")
            uv = conn_stage.execute("PRAGMA user_version").fetchone()[0]
            ucols = {r["name"] for r in conn_stage.execute("PRAGMA table_info(users)").fetchall()}
            enc_rows = []
            if "api_key_encrypted" in ucols:
                enc_rows = conn_stage.execute(
                    "SELECT id, api_key_hash, api_key_encrypted, api_key_key_id FROM users WHERE api_key_encrypted IS NOT NULL AND api_key_encrypted != ''"
                ).fetchall()
                has_enc_users = len(enc_rows) > 0

            # Resolve master key source (explicit external file overrides embedded; full mode auto-uses embedded!)
            if master_key_file:
                src_mk = Path(master_key_file).resolve()
                if not src_mk.is_file():
                    raise FileNotFoundError(f"指定的主密钥文件不存在: {src_mk}")
                mk_bytes_to_write = src_mk.read_bytes()
                mk_source = "external_file"
            elif mk_meta:
                emb_mk = staging / mk_meta.get("archivePath", "secrets/master.key")
                if not emb_mk.is_file():
                    raise RuntimeError("完整迁移归档缺少内部加密主密钥 secrets/master.key，已拒绝恢复")
                if emb_mk.stat().st_size != int(mk_meta.get("size", -1)):
                    raise RuntimeError("归档内加密主密钥大小校验失败，已拒绝恢复")
                if sha256_file(emb_mk) != mk_meta.get("sha256"):
                    raise RuntimeError("归档内加密主密钥 SHA256 校验失败，已拒绝恢复")
                mk_bytes_to_write = emb_mk.read_bytes()
                mk_source = "embedded"
            elif backup_mode == "full" and has_enc_users:
                raise RuntimeError("完整迁移归档声明为 full 模式且包含加密密钥，但缺少内部加密主密钥，已拒绝恢复")

            if mk_bytes_to_write is not None:
                # Stage master key into temporary verify dir and decrypt EVERY encrypted user key BEFORE touching target!
                verify_dir = staging / "_mk_verify"
                verify_sec = verify_dir / "secrets"
                verify_sec.mkdir(mode=0o700, parents=True, exist_ok=True)
                verify_mk = verify_sec / "master.key"
                fd_v = os.open(str(verify_mk), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                try:
                    os.write(fd_v, mk_bytes_to_write)
                    os.fsync(fd_v)
                finally:
                    os.close(fd_v)
                raw_mk, mk_key_id = load_master_key(conn_stage, create_if_safe=False, data_dir=verify_dir)
                if raw_mk is None:
                    raise RuntimeError("主密钥格式无效或无法读取，已拒绝恢复")
                if mk_source == "embedded" and mk_meta and mk_meta.get("keyId") and mk_key_id != mk_meta["keyId"]:
                    raise RuntimeError(f"主密钥指纹不匹配: expected={mk_meta['keyId']} actual={mk_key_id}")
                for er in enc_rows:
                    decrypt_user_api_key(conn_stage, er["id"], er["api_key_hash"] or "", er["api_key_encrypted"], data_dir=verify_dir)
                    verified_enc_keys += 1
        finally:
            conn_stage.close()

        # All validations passed — now safely apply to target_dir!
        if force and target.exists():
            for child in list(target.iterdir()):
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()

        target_storage = target / "storage"
        target_uploads = target / "uploads"
        target_storage.mkdir(parents=True, exist_ok=True)
        target_uploads.mkdir(parents=True, exist_ok=True)
        _apply_owner_from_dir(target, target_storage)
        _apply_owner_from_dir(target, target_uploads)
        target_db = target / "drive.sqlite3"
        shutil.copy2(staged_db, target_db)
        os.chmod(target_db, 0o600)
        _apply_owner_from_dir(target, target_db)
        if storage_src.is_dir():
            for root, _, names in os.walk(storage_src):
                rel_dir = Path(root).relative_to(storage_src)
                dst_sub = target_storage / rel_dir
                dst_sub.mkdir(parents=True, exist_ok=True)
                _apply_owner_from_dir(target, dst_sub)
                for n in names:
                    dst_f = dst_sub / n
                    shutil.copy2(Path(root, n), dst_f)
                    _apply_owner_from_dir(target, dst_f)

        conn = sqlite3.connect(str(target_db))
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT id, storage_path FROM files").fetchall()
            src_storage_prefix = str((Path(manifest.get("sourceDataDir", "")) / "storage").resolve())
            for r in rows:
                old_sp = str(Path(r["storage_path"]))
                if old_sp.startswith(src_storage_prefix + os.sep):
                    rel = old_sp[len(src_storage_prefix) + 1:]
                else:
                    parts = Path(old_sp).parts
                    if "storage" in parts:
                        idx = len(parts) - 1 - parts[::-1].index("storage")
                        rel = str(Path(*parts[idx + 1:]))
                    else:
                        rel = str(Path(Path(old_sp).parent.name) / Path(old_sp).name)
                new_sp = str((target_storage / rel).resolve())
                if not Path(new_sp).is_file():
                    raise RuntimeError(f"恢复后实体路径不存在: {r['id']} -> {new_sp}")
                conn.execute("UPDATE files SET storage_path = ? WHERE id = ?", (new_sp, r["id"]))
            # Never resurrect old/revoked login sessions on restore; users must re-authenticate cleanly
            has_sess = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone())
            if has_sess:
                conn.execute("DELETE FROM sessions")
            # Mark any backed-up in-flight upload_sessions cancelled so restored DB has zero dangling .part refs
            has_up = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upload_sessions'").fetchone())
            if has_up:
                conn.execute("UPDATE upload_sessions SET status = 'cancelled' WHERE status = 'active'")
            conn.commit()
            integ = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
            if integ != ["ok"]:
                raise RuntimeError(f"恢复后数据库完整性校验失败: {integ}")
            uv = conn.execute("PRAGMA user_version").fetchone()[0]
            restored_counts = {
                "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "folders": conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0],
                "files": conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
            }
        finally:
            conn.close()

        mk_restored = False
        if mk_bytes_to_write is not None:
            dst_mk = master_key_path(data_dir=target)
            dst_mk.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(dst_mk.parent, 0o700)
            _apply_owner_from_dir(target, dst_mk.parent)
            fd = os.open(str(dst_mk), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            try:
                os.write(fd, mk_bytes_to_write)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(dst_mk, 0o600)
            _apply_owner_from_dir(target, dst_mk)
            mk_restored = True

        return {
            "ok": True,
            "backupMode": backup_mode,
            "targetDir": str(target),
            "restoredCounts": restored_counts,
            "verifiedFiles": len(manifest.get("files", [])),
            "schemaUserVersion": uv,
            "hasEncryptedUserKeys": has_enc_users,
            "masterKeyRestored": mk_restored,
            "masterKeySource": mk_source,
            "masterKeyId": mk_key_id,
            "verifiedEncryptedKeys": verified_enc_keys,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="dx-wp 手动低资源业务备份与恢复工具（绝不启用自动定时备份）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bk = sub.add_parser("backup", help="创建带 SHA256 清单的一致性备份归档（支持普通数据备份与完整迁移备份）")
    p_bk.add_argument("--data-dir", required=True, help="源数据目录（含 drive.sqlite3 和 storage/）")
    p_bk.add_argument("--output", required=True, help="输出归档文件路径（.tar.gz 或 .tar）")
    p_bk.add_argument("--mode", default="data", choices=["data", "full"], help="备份模式：data（普通数据备份，不含主密钥）/ full（完整迁移备份，自动包含内部主密钥，0600 敏感文件）")
    p_bk.add_argument("--compression", default="fast", choices=["none", "fast", "default"], help="压缩模式：none（极低CPU）/ fast（默认，1级）/ default（6级）")
    p_bk.add_argument("--lock-timeout", type=float, default=30.0, help="等待写锁超时秒数（默认 30）")
    p_bk.add_argument("--no-low-priority", action="store_true", help="禁用 nice(10) 低优先级调度")

    p_rs = sub.add_parser("restore", help="校验 SHA256 并安全恢复至目标数据目录（完整迁移备份自动恢复内部主密钥）")
    p_rs.add_argument("--backup", "--archive", dest="backup", required=True, help="备份归档路径（自动识别普通备份或完整迁移备份）")
    p_rs.add_argument("--target-dir", required=True, help="恢复目标目录（默认必须为空目录）")
    p_rs.add_argument("--master-key-file", default=None, help="可选：独立主密钥备份文件路径（仅旧版普通数据备份需要；full 完整迁移备份无需提供）")
    p_rs.add_argument("--force", action="store_true", help="允许清空并覆盖非空目标目录（高风险，需确认已停服）")

    p_mk = sub.add_parser("export-master-key", help="单独导出受限 0600 加密主密钥恢复材料（供旧版 data 模式备份单独保管）")
    p_mk.add_argument("--data-dir", required=True, help="源数据目录")
    p_mk.add_argument("--output", required=True, help="主密钥备份输出路径（不得位于数据目录内）")

    args = parser.parse_args()
    if args.cmd == "backup":
        res = create_backup(
            args.data_dir,
            args.output,
            lock_timeout=args.lock_timeout,
            compression=args.compression,
            low_priority=not args.no_low_priority,
            mode=args.mode,
        )
    elif args.cmd == "export-master-key":
        res = export_master_key(args.data_dir, args.output)
    else:
        res = restore_backup(args.backup, args.target_dir, force=args.force, master_key_file=args.master_key_file)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

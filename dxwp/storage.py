import errno
import hashlib
import mimetypes
import os
import shutil
import threading
import uuid

from dxwp.auth import assert_user_active, user_storage_summary
from dxwp.config import (
    BASE_DIR,
    DEFAULT_RESUMABLE_CHUNK_SIZE,
    DOWNLOAD_CHUNK_SIZE,
    MAX_CONCURRENT_UPLOADS,
    MAX_NAME,
    MAX_RESUMABLE_CHUNK_SIZE,
    MAX_SINGLE_FILE_SETTING_BYTES,
    MIN_FREE_DISK_BYTES,
    MIN_FREE_DISK_RATIO,
    STORAGE_DIR,
    UPLOADS_DIR,
    UPLOAD_SESSION_TTL_SECONDS,
    get_env_max_upload_bytes,
    get_max_direct_upload_bytes,
)
from dxwp.db import db, next_sort_order, write_guard
from dxwp.errors import HttpError
from dxwp.security import now
from dxwp.utils import clean_name, format_size, remove_file, safe_name, sha256_file_stream


UPLOAD_WRITE_SEM = threading.Semaphore(MAX_CONCURRENT_UPLOADS)
SETTING_MAX_SINGLE_FILE_BYTES = "max_single_file_bytes"


def _env_int(name, default, minimum=0):
    try:
        return max(minimum, int(os.environ.get(name, str(default))))
    except (ValueError, TypeError):
        return default


def _env_float(name, default, minimum=0.0, maximum=1.0):
    try:
        val = float(os.environ.get(name, str(default)))
        return min(maximum, max(minimum, val))
    except (ValueError, TypeError):
        return default


def get_db_max_single_file_bytes(conn=None):
    close_after = False
    if conn is None:
        conn = db()
        close_after = True
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_settings'"
        ).fetchone()
        if not has_tbl:
            return None
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (SETTING_MAX_SINGLE_FILE_BYTES,),
        ).fetchone()
        if not row:
            return None
        raw = str(row["value"] or "").strip()
        if not raw or raw.lower() == "null":
            return None
        if not raw.isdigit():
            return None
        val = int(raw)
        return val if 1 <= val <= MAX_SINGLE_FILE_SETTING_BYTES else None
    finally:
        if close_after:
            conn.close()


def set_db_max_single_file_bytes(conn, value):
    if value is None:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (SETTING_MAX_SINGLE_FILE_BYTES,))
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise HttpError(400, "单文件大小上限必须是正整数（字节）", code="INVALID_SINGLE_FILE_LIMIT")
    if value < 1 or value > MAX_SINGLE_FILE_SETTING_BYTES:
        raise HttpError(400, "单文件大小上限超出允许范围", code="INVALID_SINGLE_FILE_LIMIT")
    conn.execute(
        """
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (SETTING_MAX_SINGLE_FILE_BYTES, str(value), now()),
    )
    return value


def resolve_single_file_limit(conn=None):
    db_limit = get_db_max_single_file_bytes(conn)
    env_limit = get_env_max_upload_bytes()
    if db_limit is None and env_limit is None:
        effective = None
        source = "default_unlimited"
    elif db_limit is not None and env_limit is None:
        effective = db_limit
        source = "admin_setting"
    elif db_limit is None and env_limit is not None:
        effective = env_limit
        source = "env_hard_cap"
    else:
        effective = min(db_limit, env_limit)
        source = "admin_and_env_cap" if env_limit < db_limit else "admin_setting"
    return {
        "singleFileUnlimited": effective is None,
        "maxSingleFileBytes": effective,
        "dbMaxSingleFileBytes": db_limit,
        "envMaxSingleFileBytes": env_limit,
        "configSource": source,
    }


def disk_space_info(conn=None, exclude_session_id=None):
    os.makedirs(BASE_DIR, exist_ok=True)
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    usage = shutil.disk_usage(BASE_DIR)
    min_free = _env_int("R2_DRIVE_MIN_FREE_BYTES", MIN_FREE_DISK_BYTES, 0)
    min_ratio = _env_float("R2_DRIVE_MIN_FREE_RATIO", MIN_FREE_DISK_RATIO, 0.0, 0.5)
    override_total = os.environ.get("R2_DRIVE_TEST_DISK_TOTAL_BYTES")
    override_free = os.environ.get("R2_DRIVE_TEST_FREE_DISK_BYTES")
    total = int(override_total) if override_total is not None and override_total.isdigit() else int(usage.total)
    free = int(override_free) if override_free is not None and override_free.isdigit() else int(usage.free)
    if total < free:
        total = free
    used = max(0, total - free)
    safety_reserve = max(min_free, int(total * min_ratio))

    pending_reserved = 0
    active_uploads = 0
    ts = now()
    close_after = False
    if conn is None:
        conn = db()
        close_after = True
    try:
        if exclude_session_id:
            row = conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN total_size > received_bytes THEN total_size - received_bytes ELSE 0 END), 0) AS p,
                  COUNT(*) AS c
                FROM upload_sessions
                WHERE status = 'active' AND expires_at > ? AND id != ?
                """,
                (ts, exclude_session_id),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN total_size > received_bytes THEN total_size - received_bytes ELSE 0 END), 0) AS p,
                  COUNT(*) AS c
                FROM upload_sessions
                WHERE status = 'active' AND expires_at > ?
                """,
                (ts,),
            ).fetchone()
        pending_reserved = int(row["p"])
        active_uploads = int(row["c"])
    finally:
        if close_after:
            conn.close()

    available = max(0, free - safety_reserve - pending_reserved)
    return {
        "diskTotalBytes": total,
        "diskUsedBytes": used,
        "diskFreeBytes": free,
        "diskSafetyReserveBytes": safety_reserve,
        "globalPendingUploadBytes": pending_reserved,
        "activeUploadsCount": active_uploads,
        "diskAvailableForUploadBytes": available,
    }


def compute_upload_capacity(conn, user, exclude_session_id=None):
    quota_raw = user["quota_bytes"] if "quota_bytes" in user.keys() else None
    summary = user_storage_summary(conn, user["id"], quota_raw)
    avail_quota = summary["availableQuotaBytes"]
    if exclude_session_id and quota_raw is not None:
        row = conn.execute(
            "SELECT total_size, received_bytes FROM upload_sessions WHERE id = ? AND user_id = ? AND status = 'active'",
            (exclude_session_id, user["id"]),
        ).fetchone()
        if row:
            excluded_res = max(int(row["total_size"]), int(row["received_bytes"]))
            avail_quota = max(0, int(quota_raw) - summary["usedBytes"] - max(0, summary["reservedBytes"] - excluded_res))

    disk = disk_space_info(conn, exclude_session_id=exclude_session_id)
    limit_info = resolve_single_file_limit(conn)

    candidates = [("disk_reserve", disk["diskAvailableForUploadBytes"])]
    if avail_quota is not None:
        candidates.append(("user_quota", avail_quota))
    if limit_info["maxSingleFileBytes"] is not None:
        candidates.append(("single_file_limit", limit_info["maxSingleFileBytes"]))

    limiting_factor, max_uploadable = min(candidates, key=lambda x: x[1])
    max_uploadable = max(0, int(max_uploadable))

    return {
        **summary,
        "availableQuotaBytes": avail_quota,
        **disk,
        **limit_info,
        "maxUploadableBytes": max_uploadable,
        "limitingFactor": limiting_factor,
        "recommendedChunkBytes": DEFAULT_RESUMABLE_CHUNK_SIZE,
        "maxChunkBytes": MAX_RESUMABLE_CHUNK_SIZE,
        "directUploadMaxBytes": get_max_direct_upload_bytes(),
        "resumableSupported": True,
    }


def check_upload_capacity(conn, user, incoming_bytes, exclude_session_id=None, already_on_disk=0, is_direct_multipart=False):
    if incoming_bytes < 0:
        raise HttpError(400, "文件大小无效", code="INVALID_SIZE")

    limit_info = resolve_single_file_limit(conn)
    max_single = limit_info["maxSingleFileBytes"]
    if max_single is not None and incoming_bytes > max_single:
        raise HttpError(
            413,
            f"文件大小超出管理员设置的单文件上限（当前上限：{format_size(max_single)}）",
            code="FILE_TOO_LARGE",
        )

    if is_direct_multipart:
        direct_max = get_max_direct_upload_bytes()
        if incoming_bytes > direct_max:
            raise HttpError(
                413,
                f"单次直传请求超出单请求保护上限（{format_size(direct_max)}），大文件请使用分片断点续传上传",
                code="DIRECT_UPLOAD_TOO_LARGE",
            )

    quota = user["quota_bytes"] if "quota_bytes" in user.keys() else None
    if quota is not None:
        quota = int(quota)
        summary = user_storage_summary(conn, user["id"], quota)
        excluded_res = 0
        if exclude_session_id:
            row = conn.execute(
                "SELECT total_size, received_bytes FROM upload_sessions WHERE id = ? AND user_id = ? AND status = 'active'",
                (exclude_session_id, user["id"]),
            ).fetchone()
            if row:
                excluded_res = max(int(row["total_size"]), int(row["received_bytes"]))
        projected = summary["usedBytes"] + max(0, summary["reservedBytes"] - excluded_res) + incoming_bytes
        if projected > quota:
            avail_q = max(0, quota - summary["usedBytes"] - max(0, summary["reservedBytes"] - excluded_res))
            raise HttpError(
                413,
                f"用户可用空间配额不足（剩余配额：{format_size(avail_q)}）",
                code="QUOTA_EXCEEDED",
            )

    disk = disk_space_info(conn, exclude_session_id=exclude_session_id)
    needed_extra_disk = max(0, incoming_bytes - int(already_on_disk or 0))
    if needed_extra_disk > disk["diskAvailableForUploadBytes"]:
        raise HttpError(
            507,
            f"服务器剩余磁盘空间不足（当前可上传：{format_size(disk['diskAvailableForUploadBytes'])}，已触发安全预留保护）",
            code="INSUFFICIENT_STORAGE",
        )


def sweep_expired_uploads(conn=None, clean_orphans=False):
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    ts = now()
    cleaned_sessions = 0
    cleaned_files = 0
    close_after = False
    if conn is None:
        conn = db()
        close_after = True
    try:
        rows = conn.execute(
            "SELECT id, temp_path FROM upload_sessions WHERE status = 'active' AND expires_at <= ?",
            (ts,),
        ).fetchall()
        for r in rows:
            remove_file(r["temp_path"])
            conn.execute(
                "UPDATE upload_sessions SET status = 'expired', updated_at = ? WHERE id = ?",
                (ts, r["id"]),
            )
            cleaned_sessions += 1
        if rows and close_after:
            conn.commit()
        if clean_orphans:
            active_paths = {
                os.path.abspath(r["temp_path"])
                for r in conn.execute("SELECT temp_path FROM upload_sessions WHERE status = 'active'").fetchall()
                if r["temp_path"]
            }
            for entry in os.listdir(UPLOADS_DIR):
                full = os.path.abspath(os.path.join(UPLOADS_DIR, entry))
                if os.path.isfile(full) and full not in active_paths:
                    remove_file(full)
                    cleaned_files += 1
    finally:
        if close_after:
            conn.close()
    return {"expiredSessions": cleaned_sessions, "orphanPartFiles": cleaned_files}


def _name_exists(conn, user_id, category, folder_id, name, kind="file"):
    if kind == "folder":
        row = conn.execute(
            "SELECT 1 FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ? AND LOWER(name) = LOWER(?) LIMIT 1",
            (user_id, category, folder_id, name),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM files WHERE user_id = ? AND file_category = ? AND folder_id = ? AND LOWER(name) = LOWER(?) LIMIT 1",
            (user_id, category, folder_id, name),
        ).fetchone()
    return bool(row)


def _unique_name(conn, user_id, category, folder_id, name):
    if not _name_exists(conn, user_id, category, folder_id, name, "file"):
        return name
    stem, ext = os.path.splitext(name)
    idx = 1
    while idx < 10000:
        cand = f"{stem} ({idx}){ext}"
        if not _name_exists(conn, user_id, category, folder_id, cand, "file"):
            return cand
        idx += 1
    return f"{stem}-{uuid.uuid4().hex[:6]}{ext}"


def ensure_folder_path(conn, user_id, raw_path, category="drive"):
    """Resolve or recursively create a slash-separated logical folder path, returning folder_id."""
    cleaned = (raw_path or "").strip().replace("\\", "/")
    parts = [p.strip() for p in cleaned.split("/") if p.strip()]
    if not parts:
        return "root", "/"
    parent_id = "root"
    built = []
    ts = now()
    for seg in parts:
        seg = clean_name(seg, "文件夹名称", 1, 80)
        row = conn.execute(
            "SELECT id, name FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ? AND LOWER(name) = LOWER(?) LIMIT 1",
            (user_id, category, parent_id, seg),
        ).fetchone()
        if row:
            parent_id = row["id"]
            built.append(row["name"])
        else:
            fid = str(uuid.uuid4())
            sort_order = next_sort_order(conn, "folders", user_id, category, parent_id)
            conn.execute(
                "INSERT INTO folders (id, user_id, parent_id, name, share_token, is_public, folder_category, sort_order, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, NULL, 0, ?, ?, ?, ?)",
                (fid, user_id, parent_id, seg, category, sort_order, ts, ts),
            )
            parent_id = fid
            built.append(seg)
    return parent_id, "/" + "/".join(built)


def resolve_folder_path_readonly(conn, user_id, raw_path, category="drive"):
    cleaned = (raw_path or "").strip().replace("\\", "/")
    parts = [p.strip() for p in cleaned.split("/") if p.strip()]
    if not parts:
        return "root", "/"
    parent_id = "root"
    built = []
    for seg in parts:
        seg = clean_name(seg, "文件夹名称", 1, 80)
        row = conn.execute(
            "SELECT id, name FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ? AND LOWER(name) = LOWER(?) LIMIT 1",
            (user_id, category, parent_id, seg),
        ).fetchone()
        if not row:
            raise HttpError(404, f"目录不存在：/{'/'.join(built + [seg])}", code="FOLDER_NOT_FOUND")
        parent_id = row["id"]
        built.append(row["name"])
    return parent_id, "/" + "/".join(built)


def folder_logical_path(conn, user_id, folder_id, category="drive"):
    if not folder_id or folder_id == "root":
        return "/"
    parts = []
    cur = folder_id
    seen = set()
    while cur and cur != "root" and cur not in seen:
        seen.add(cur)
        row = conn.execute(
            "SELECT id, parent_id, name FROM folders WHERE id = ? AND user_id = ? AND folder_category = ?",
            (cur, user_id, category),
        ).fetchone()
        if not row:
            break
        parts.append(row["name"])
        cur = row["parent_id"]
    parts.reverse()
    return "/" + "/".join(parts) if parts else "/"


def upload_session_dto(row):
    return {
        "uploadId": row["id"],
        "userId": row["user_id"],
        "category": row["category"],
        "folderId": row["folder_id"],
        "name": row["name"],
        "contentType": row["content_type"],
        "totalSize": int(row["total_size"]),
        "chunkSize": int(row["chunk_size"]),
        "offset": int(row["received_bytes"]),
        "conflictPolicy": row["conflict_policy"],
        "expectedSha256": row["expected_sha256"],
        "fingerprint": row["client_fingerprint"],
        "status": row["status"],
        "committedFileId": row["committed_file_id"],
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
        "expiresAt": int(row["expires_at"]),
    }


def create_upload_session(user, body):
    name = clean_name(os.path.basename((body.get("name") or "").replace("\\", "/")), "文件名", 1, MAX_NAME)
    total_size = body.get("totalSize")
    if isinstance(total_size, bool) or total_size is None:
        raise HttpError(400, "缺少有效的文件大小 totalSize", code="INVALID_SIZE")
    try:
        total_size = int(total_size)
    except (TypeError, ValueError) as err:
        raise HttpError(400, "totalSize 必须是非负整数", code="INVALID_SIZE") from err
    if total_size < 0:
        raise HttpError(400, "totalSize 不能为负数", code="INVALID_SIZE")

    req_chunk = body.get("chunkSize")
    if req_chunk is not None:
        try:
            chunk_size = max(256 * 1024, min(MAX_RESUMABLE_CHUNK_SIZE, int(req_chunk)))
        except (TypeError, ValueError):
            chunk_size = DEFAULT_RESUMABLE_CHUNK_SIZE
    else:
        chunk_size = DEFAULT_RESUMABLE_CHUNK_SIZE

    conflict_policy = (body.get("conflictPolicy") or "rename").strip().lower()
    if conflict_policy not in ("rename", "auto_rename", "fail", "cancel", "skip"):
        raise HttpError(400, "不支持的 conflictPolicy", code="INVALID_CONFLICT_POLICY")

    expected_sha = (body.get("sha256") or body.get("expectedSha256") or "").strip().lower() or None
    if expected_sha and (len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha)):
        raise HttpError(400, "sha256 格式无效（需 64 位十六进制）", code="INVALID_SHA256")

    fingerprint = (body.get("fingerprint") or "").strip()[:128] or None
    content_type = (body.get("contentType") or "").strip() or mimetypes.guess_type(name)[0] or "application/octet-stream"
    folder_id = (body.get("folderId") or "").strip()
    raw_path = (body.get("path") or "").strip()

    os.makedirs(UPLOADS_DIR, exist_ok=True)
    ts = now()
    exp = ts + UPLOAD_SESSION_TTL_SECONDS

    with write_guard():
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sweep_expired_uploads(conn)

            if raw_path:
                folder_id, _ = ensure_folder_path(conn, user["id"], raw_path, "drive")
            else:
                folder_id = folder_id or "root"
                if folder_id != "root":
                    exists = conn.execute(
                        "SELECT 1 FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'",
                        (folder_id, user["id"]),
                    ).fetchone()
                    if not exists:
                        raise HttpError(404, "目标目录不存在", code="FOLDER_NOT_FOUND")

            # Idempotent resume if fingerprint matches an active session
            if fingerprint:
                existing = conn.execute(
                    """
                    SELECT * FROM upload_sessions
                    WHERE user_id = ? AND client_fingerprint = ? AND status = 'active' AND expires_at > ?
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (user["id"], fingerprint, ts),
                ).fetchone()
                if existing:
                    if (
                        existing["folder_id"] == folder_id
                        and existing["name"] == name
                        and int(existing["total_size"]) == total_size
                        and os.path.isfile(existing["temp_path"])
                    ):
                        real_sz = os.path.getsize(existing["temp_path"])
                        synced_off = min(int(existing["received_bytes"]), real_sz)
                        check_upload_capacity(
                            conn,
                            user,
                            total_size,
                            exclude_session_id=existing["id"],
                            already_on_disk=synced_off,
                        )
                        if synced_off != int(existing["received_bytes"]):
                            conn.execute(
                                "UPDATE upload_sessions SET received_bytes = ?, updated_at = ?, expires_at = ? WHERE id = ?",
                                (synced_off, ts, exp, existing["id"]),
                            )
                        else:
                            conn.execute(
                                "UPDATE upload_sessions SET updated_at = ?, expires_at = ? WHERE id = ?",
                                (ts, exp, existing["id"]),
                            )
                        row = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (existing["id"],)).fetchone()
                        return upload_session_dto(row), True

            # Pre-check conflict if fail/cancel requested
            if conflict_policy in ("fail", "cancel") and _name_exists(conn, user["id"], "drive", folder_id, name, "file"):
                raise HttpError(409, "当前目录已存在同名文件", code="NAME_CONFLICT")

            # Reserve quota + global disk safety margin atomically
            check_upload_capacity(conn, user, total_size)

            upload_id = str(uuid.uuid4())
            temp_path = os.path.join(UPLOADS_DIR, f"{upload_id}.part")
            with open(temp_path, "wb"):
                pass
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass

            conn.execute(
                """
                INSERT INTO upload_sessions
                  (id, user_id, category, folder_id, name, content_type, total_size, chunk_size, received_bytes,
                   conflict_policy, expected_sha256, client_fingerprint, temp_path, status, created_at, updated_at, expires_at)
                VALUES (?, ?, 'drive', ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 'active', ?, ?, ?)
                """,
                (
                    upload_id,
                    user["id"],
                    folder_id,
                    name,
                    content_type,
                    total_size,
                    chunk_size,
                    conflict_policy,
                    expected_sha,
                    fingerprint,
                    temp_path,
                    ts,
                    ts,
                    exp,
                ),
            )
            row = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (upload_id,)).fetchone()
            return upload_session_dto(row), False


def get_upload_session(user, upload_id):
    ts = now()
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM upload_sessions WHERE id = ? AND user_id = ?",
            (upload_id, user["id"]),
        ).fetchone()
        if not row:
            raise HttpError(404, "上传任务不存在", code="UPLOAD_NOT_FOUND")
        if row["status"] == "active" and int(row["expires_at"]) <= ts:
            remove_file(row["temp_path"])
            conn.execute("UPDATE upload_sessions SET status = 'expired', updated_at = ? WHERE id = ?", (ts, upload_id))
            conn.commit()
            raise HttpError(410, "上传任务已过期", code="UPLOAD_EXPIRED")
        if row["status"] == "active" and os.path.isfile(row["temp_path"]):
            real_sz = os.path.getsize(row["temp_path"])
            if real_sz < int(row["received_bytes"]):
                conn.execute(
                    "UPDATE upload_sessions SET received_bytes = ?, updated_at = ? WHERE id = ?",
                    (real_sz, ts, upload_id),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (upload_id,)).fetchone()
        return upload_session_dto(row)


def write_upload_chunk(user, upload_id, offset, content_length, rfile, checksum_header=None):
    if offset < 0 or content_length < 0:
        raise HttpError(400, "无效的偏移量或分片大小", code="INVALID_OFFSET")
    if content_length > MAX_RESUMABLE_CHUNK_SIZE:
        raise HttpError(413, "单个分片大小超出允许上限", code="CHUNK_TOO_LARGE")

    expected_chunk_sha = None
    if checksum_header:
        parts = checksum_header.strip().split()
        if len(parts) == 2 and parts[0].lower() == "sha256":
            expected_chunk_sha = parts[1].lower()
        elif len(parts) == 1 and len(parts[0]) == 64:
            expected_chunk_sha = parts[0].lower()
        else:
            raise HttpError(400, "Upload-Checksum 格式需为 sha256 <hex>", code="INVALID_CHECKSUM_HEADER")

    acquired = UPLOAD_WRITE_SEM.acquire(timeout=15)
    if not acquired:
        raise HttpError(429, "当前并发上传写入较多，请稍后重试", headers={"Retry-After": "3"}, code="UPLOAD_BUSY")
    try:
        ts = now()
        with db() as conn:
            row = conn.execute(
                "SELECT * FROM upload_sessions WHERE id = ? AND user_id = ?",
                (upload_id, user["id"]),
            ).fetchone()
            if not row:
                raise HttpError(404, "上传任务不存在", code="UPLOAD_NOT_FOUND")
            if row["status"] == "committed":
                raise HttpError(409, "上传任务已完成", code="UPLOAD_ALREADY_COMMITTED")
            if row["status"] != "active" or int(row["expires_at"]) <= ts:
                raise HttpError(410, "上传任务已取消或过期", code="UPLOAD_INACTIVE")
            cur_offset = int(row["received_bytes"])
            total_size = int(row["total_size"])
            temp_path = row["temp_path"]
            u_pre = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
            if not u_pre:
                raise HttpError(401, "用户不存在", code="UNAUTHORIZED")
            assert_user_active(u_pre)
            # Re-check effective single-file limit & dynamic disk safety reserve before accepting chunk
            limit_info = resolve_single_file_limit(conn)
            max_single = limit_info["maxSingleFileBytes"]
            if max_single is not None and total_size > max_single:
                raise HttpError(
                    413,
                    f"文件大小超出管理员设置的单文件上限（当前上限：{format_size(max_single)}）",
                    code="FILE_TOO_LARGE",
                )
            disk_chk = disk_space_info(conn, exclude_session_id=upload_id)
        if offset != cur_offset:
            raise HttpError(
                409,
                f"分片偏移量不匹配（服务端当前偏移：{cur_offset}）",
                headers={"Upload-Offset": str(cur_offset)},
                code="OFFSET_MISMATCH",
            )
        if offset + content_length > total_size:
            raise HttpError(400, "分片写入超出文件总大小", code="OFFSET_EXCEEDS_TOTAL")
        if content_length > disk_chk["diskAvailableForUploadBytes"]:
            raise HttpError(
                507,
                f"服务器剩余磁盘空间不足（当前可上传：{format_size(disk_chk['diskAvailableForUploadBytes'])}，已触发安全预留保护）",
                headers={"Upload-Offset": str(cur_offset)},
                code="INSUFFICIENT_STORAGE",
            )
        if not os.path.isfile(temp_path):
            raise HttpError(410, "临时上传文件已不存在，请重新创建上传任务", code="TEMP_FILE_MISSING")

        # Stream chunk directly to disk at exact offset in IO buffers (O(1) RAM, outside DB tx)
        h = hashlib.sha256()
        remaining = content_length
        written = 0
        try:
            with open(temp_path, "r+b") as out:
                out.seek(offset)
                while remaining > 0:
                    buf = rfile.read(min(DOWNLOAD_CHUNK_SIZE, remaining))
                    if not buf:
                        break
                    out.write(buf)
                    h.update(buf)
                    written += len(buf)
                    remaining -= len(buf)
                out.flush()
        except OSError as exc:
            try:
                with open(temp_path, "r+b") as out:
                    out.truncate(offset)
            except OSError:
                pass
            if exc.errno == errno.ENOSPC:
                raise HttpError(
                    507,
                    "服务器磁盘写入空间不足（ENOSPC）",
                    headers={"Upload-Offset": str(offset)},
                    code="INSUFFICIENT_STORAGE",
                ) from exc
            raise HttpError(
                500,
                f"临时分片写入失败：{exc.strerror or exc}",
                headers={"Upload-Offset": str(offset)},
                code="CHUNK_WRITE_FAILED",
            ) from exc

        if written != content_length:
            # Roll back partial network drop back to previous clean offset
            try:
                with open(temp_path, "r+b") as out:
                    out.truncate(offset)
            except OSError:
                pass
            raise HttpError(400, "分片数据传输中断不完整", headers={"Upload-Offset": str(offset)}, code="INCOMPLETE_CHUNK")

        if expected_chunk_sha and h.hexdigest() != expected_chunk_sha:
            try:
                with open(temp_path, "r+b") as out:
                    out.truncate(offset)
            except OSError:
                pass
            raise HttpError(460, "分片 SHA256 校验不匹配", headers={"Upload-Offset": str(offset)}, code="CHECKSUM_MISMATCH")

        new_offset = offset + written
        ts2 = now()
        exp2 = ts2 + UPLOAD_SESSION_TTL_SECONDS
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            latest = conn.execute(
                "SELECT status, received_bytes FROM upload_sessions WHERE id = ? AND user_id = ?",
                (upload_id, user["id"]),
            ).fetchone()
            if not latest or latest["status"] != "active":
                raise HttpError(410, "上传任务在传输期间已被取消或失效", code="UPLOAD_INACTIVE")
            if int(latest["received_bytes"]) != offset:
                raise HttpError(
                    409,
                    "检测到并发重复分片提交",
                    headers={"Upload-Offset": str(int(latest["received_bytes"]))},
                    code="OFFSET_MISMATCH",
                )
            # Re-verify user still active (protects against mid-upload disable/key-reset)
            u_row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
            if not u_row:
                raise HttpError(401, "用户不存在", code="UNAUTHORIZED")
            assert_user_active(u_row)

            conn.execute(
                "UPDATE upload_sessions SET received_bytes = ?, updated_at = ?, expires_at = ? WHERE id = ?",
                (new_offset, ts2, exp2, upload_id),
            )
            row = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (upload_id,)).fetchone()
        return upload_session_dto(row)
    finally:
        UPLOAD_WRITE_SEM.release()


def complete_upload_session(user, upload_id, body=None, origin=None, file_dto_fn=None):
    body = body or {}
    req_sha = (body.get("sha256") or body.get("expectedSha256") or "").strip().lower() or None
    req_policy = (body.get("conflictPolicy") or "").strip().lower() or None

    with db() as conn:
        row = conn.execute(
            "SELECT * FROM upload_sessions WHERE id = ? AND user_id = ?",
            (upload_id, user["id"]),
        ).fetchone()
        if not row:
            raise HttpError(404, "上传任务不存在", code="UPLOAD_NOT_FOUND")
        # Idempotent commit: repeated complete calls return the already-committed file
        if row["status"] == "committed" and row["committed_file_id"]:
            f_row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ?", (row["committed_file_id"], user["id"])).fetchone()
            if f_row:
                return file_dto_fn(f_row, origin) if file_dto_fn else dict(f_row), True
        if row["status"] != "active":
            raise HttpError(410, "上传任务已取消或过期", code="UPLOAD_INACTIVE")
        if int(row["received_bytes"]) != int(row["total_size"]):
            raise HttpError(
                409,
                f"文件尚未传输完成（已接收 {row['received_bytes']}/{row['total_size']} 字节）",
                headers={"Upload-Offset": str(int(row["received_bytes"]))},
                code="UPLOAD_INCOMPLETE",
            )
        temp_path = row["temp_path"]
        total_size = int(row["total_size"])
        expected_sha = req_sha or row["expected_sha256"]
        conflict_policy = req_policy or row["conflict_policy"] or "rename"
        folder_id = row["folder_id"]
        name = row["name"]
        content_type = row["content_type"]

    if not os.path.isfile(temp_path):
        raise HttpError(410, "临时上传文件已丢失，请重新上传", code="TEMP_FILE_MISSING")

    # Independent server-side streaming SHA-256 verification (outside DB transaction!)
    actual_size, server_sha = sha256_file_stream(temp_path)
    if actual_size != total_size:
        raise HttpError(409, f"临时文件大小不匹配（实际 {actual_size}，预期 {total_size}）", code="SIZE_MISMATCH")
    if expected_sha and server_sha != expected_sha:
        raise HttpError(400, f"文件 SHA256 校验失败（服务端：{server_sha}）", code="SHA256_MISMATCH")

    file_id = str(uuid.uuid4())
    user_dir = os.path.join(STORAGE_DIR, user["id"])
    os.makedirs(user_dir, exist_ok=True)
    final_path = os.path.join(user_dir, f"{file_id}-{safe_name(name)}")

    with write_guard():
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            latest = conn.execute(
                "SELECT * FROM upload_sessions WHERE id = ? AND user_id = ?",
                (upload_id, user["id"]),
            ).fetchone()
            if not latest:
                raise HttpError(404, "上传任务不存在", code="UPLOAD_NOT_FOUND")
            if latest["status"] == "committed" and latest["committed_file_id"]:
                f_row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ?", (latest["committed_file_id"], user["id"])).fetchone()
                if f_row:
                    return file_dto_fn(f_row, origin) if file_dto_fn else dict(f_row), True
            if latest["status"] != "active":
                raise HttpError(410, "上传任务已取消或过期", code="UPLOAD_INACTIVE")

            u_row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
            if not u_row:
                raise HttpError(401, "用户不存在", code="UNAUTHORIZED")
            assert_user_active(u_row)
            check_upload_capacity(conn, u_row, actual_size, exclude_session_id=upload_id, already_on_disk=actual_size)

            if folder_id != "root":
                f_exists = conn.execute(
                    "SELECT 1 FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'",
                    (folder_id, user["id"]),
                ).fetchone()
                if not f_exists:
                    raise HttpError(404, "目标目录已被删除", code="FOLDER_NOT_FOUND")

            final_name = name
            if _name_exists(conn, user["id"], "drive", folder_id, name, "file"):
                if conflict_policy in ("fail", "cancel"):
                    raise HttpError(409, "当前目录已存在同名文件", code="NAME_CONFLICT")
                if conflict_policy == "skip":
                    conn.execute(
                        "UPDATE upload_sessions SET status = 'cancelled', updated_at = ? WHERE id = ?",
                        (now(), upload_id),
                    )
                    conn.commit()
                    remove_file(temp_path)
                    return {"skipped": True, "reason": "name_conflict", "name": name}, False
                final_name = _unique_name(conn, user["id"], "drive", folder_id, name)
                final_path = os.path.join(user_dir, f"{file_id}-{safe_name(final_name)}")

            # Atomic same-filesystem move (no double-copy!)
            os.replace(temp_path, final_path)
            ts = now()
            sort_order = next_sort_order(conn, "files", user["id"], "drive", folder_id)
            try:
                conn.execute(
                    """
                    INSERT INTO files
                      (id, user_id, folder_id, name, storage_path, size, content_type,
                       is_public, share_token, file_category, sha256, sort_order, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, 'drive', ?, ?, ?, ?)
                    """,
                    (file_id, user["id"], folder_id, final_name, final_path, actual_size, content_type, server_sha, sort_order, ts, ts),
                )
                conn.execute(
                    "UPDATE upload_sessions SET status = 'committed', committed_file_id = ?, updated_at = ? WHERE id = ?",
                    (file_id, ts, upload_id),
                )
                f_row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            except Exception:
                # Roll back file move if DB insert fails
                try:
                    os.replace(final_path, temp_path)
                except OSError:
                    pass
                raise
            return file_dto_fn(f_row, origin) if file_dto_fn else dict(f_row), False


def cancel_upload_session(user, upload_id, is_admin=False):
    with write_guard():
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if is_admin:
                row = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (upload_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM upload_sessions WHERE id = ? AND user_id = ?",
                    (upload_id, user["id"]),
                ).fetchone()
            if not row:
                raise HttpError(404, "上传任务不存在", code="UPLOAD_NOT_FOUND")
            if row["status"] == "committed":
                raise HttpError(409, "上传任务已完成，无法取消", code="UPLOAD_ALREADY_COMMITTED")
            temp_path = row["temp_path"]
            conn.execute(
                "UPDATE upload_sessions SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (now(), upload_id),
            )
    remove_file(temp_path)
    return {"ok": True, "uploadId": upload_id, "status": "cancelled"}

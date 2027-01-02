import re
import os
import secrets
import urllib.parse
import uuid

from dxwp.auth import user_status, user_storage_summary
from dxwp.config import (
    DEFAULT_RESUMABLE_CHUNK_SIZE,
    MAX_RESUMABLE_CHUNK_SIZE,
    MAX_SINGLE_FILE_SETTING_BYTES,
    get_max_direct_upload_bytes,
)
from dxwp.db import db, write_guard
from dxwp.errors import HttpError
import hmac
from dxwp.keystore import decrypt_user_api_key, encrypt_user_api_key, master_key_status
from dxwp.security import generate_api_key, hash_password, now, sha256
from dxwp.storage import (
    cancel_upload_session,
    disk_space_info,
    resolve_single_file_limit,
    set_db_max_single_file_bytes,
    sweep_expired_uploads,
    upload_session_dto,
)
from dxwp.utils import clean_name, remove_file


def _parse_quota(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HttpError(400, "空间限制格式错误")
    try:
        q = int(value)
    except (TypeError, ValueError) as err:
        raise HttpError(400, "空间限制必须是非负整数（字节）") from err
    if q < 0 or q > 10**18:
        raise HttpError(400, "空间限制超出允许范围")
    return q


def _parse_expires_at(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HttpError(400, "有效期格式错误")
    try:
        ts = int(value)
    except (TypeError, ValueError) as err:
        raise HttpError(400, "有效期必须是有效的 Unix 时间戳") from err
    if ts <= 0:
        raise HttpError(400, "有效期时间戳无效")
    return ts


def _key_decrypt_state(row, mk_info):
    if row["role"] == "admin" or not row["api_key_hash"]:
        return "none", False
    enc = row["api_key_encrypted"] if "api_key_encrypted" in row.keys() else None
    stored_kid = row["api_key_key_id"] if "api_key_key_id" in row.keys() else None
    if not enc:
        return "legacy_unencrypted", False
    st = mk_info.get("status")
    if st != "ok":
        return "master_key_missing", False
    if stored_kid and mk_info.get("keyId") and stored_kid != mk_info["keyId"]:
        return "master_key_mismatch", False
    return "available", True



_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def safe_env_filename(username: str) -> str:
    """Build a safe single-segment <username>.env filename compatible with Windows & Linux (Unicode safe)."""
    raw = str(username or "").strip()
    # Replace Windows forbidden filename characters, slashes, and control characters
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw)
    # Prevent path traversal and Windows trailing dot/space issues
    cleaned = cleaned.replace("..", "_").strip(" .\t")
    if not cleaned:
        cleaned = "user"
    if len(cleaned) > 64:
        cleaned = cleaned[:64].rstrip(" .") or "user"
    if cleaned.upper() in _WIN_RESERVED_NAMES:
        cleaned = f"user-{cleaned}"
    return f"{cleaned}.env"


def _ascii_fallback_env_filename(env_filename: str) -> str:
    stem = env_filename[:-4] if env_filename.endswith(".env") else env_filename
    asc = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip(" ._-")
    if not asc or asc.upper() in _WIN_RESERVED_NAMES:
        asc = "dxwp-key"
    return f"{asc}.env"


def _admin_user_dto(conn, row, mk_info=None):
    summary = user_storage_summary(conn, row["id"], row["quota_bytes"])
    if mk_info is None:
        mk_info = master_key_status(conn)
    dec_state, can_view = _key_decrypt_state(row, mk_info)
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "note": row["note"] or "",
        "disabled": bool(row["disabled"]),
        "status": user_status(row),
        "quotaBytes": summary["quotaBytes"],
        "usedBytes": summary["usedBytes"],
        "reservedBytes": summary["reservedBytes"],
        "availableQuotaBytes": summary["availableQuotaBytes"],
        "fileCount": summary["driveFiles"] + summary["imageFiles"],
        "driveFiles": summary["driveFiles"],
        "imageFiles": summary["imageFiles"],
        "folderCount": summary["folders"],
        "hasApiKey": bool(row["api_key_hash"]),
        "hasEncryptedKey": bool(row["api_key_encrypted"]) if "api_key_encrypted" in row.keys() else False,
        "canViewKey": can_view,
        "keyDecryptState": dec_state,
        "apiKeyPrefix": row["api_key_prefix"] or "",
        "envFilename": safe_env_filename(row["username"]) if row["role"] != "admin" else None,
        "keyVersion": int(row["key_version"] or 1),
        "createdAt": int(row["created_at"]),
        "lastUsedAt": row["last_used_at"],
        "expiresAt": row["expires_at"],
    }


def _assert_not_last_active_admin(conn, target_user_id):
    others = conn.execute(
        "SELECT COUNT(*) AS c FROM users WHERE role = 'admin' AND disabled = 0 AND (expires_at IS NULL OR expires_at > ?) AND id != ?",
        (now(), target_user_id),
    ).fetchone()["c"]
    if others == 0:
        raise HttpError(400, "不能禁用或删除最后一个可用管理员", code="LAST_ADMIN_PROTECTED")


def _storage_settings_payload(conn):
    disk = disk_space_info(conn)
    limits = resolve_single_file_limit(conn)
    f_row = conn.execute(
        """
        SELECT
          COALESCE(SUM(CASE WHEN file_category = 'drive' THEN size ELSE 0 END), 0) AS drive_bytes,
          COALESCE(SUM(CASE WHEN file_category = 'drive' THEN 1 ELSE 0 END), 0) AS drive_files,
          COALESCE(SUM(CASE WHEN file_category = 'image_host' THEN size ELSE 0 END), 0) AS image_bytes,
          COALESCE(SUM(CASE WHEN file_category = 'image_host' THEN 1 ELSE 0 END), 0) AS image_files
        FROM files
        """
    ).fetchone()
    u_row = conn.execute(
        """
        SELECT
          COUNT(*) AS active_count,
          COALESCE(SUM(received_bytes), 0) AS on_disk_bytes
        FROM upload_sessions
        WHERE status = 'active' AND expires_at > ?
        """,
        (now(),),
    ).fetchone()
    drive_bytes = int(f_row["drive_bytes"])
    image_bytes = int(f_row["image_bytes"])
    app_total_bytes = drive_bytes + image_bytes
    active_on_disk = int(u_row["on_disk_bytes"])
    other_used = max(0, disk["diskUsedBytes"] - app_total_bytes - active_on_disk)
    return {
        "disk": {
            **disk,
            "diskOtherUsedBytes": other_used,
        },
        "appUsage": {
            "driveTotalBytes": drive_bytes,
            "driveFileCount": int(f_row["drive_files"]),
            "imageHostTotalBytes": image_bytes,
            "imageHostFileCount": int(f_row["image_files"]),
            "appTotalBytes": app_total_bytes,
            "activeUploadsCount": int(u_row["active_count"]),
            "activeUploadsOnDiskBytes": active_on_disk,
            "activeUploadsPendingBytes": disk["globalPendingUploadBytes"],
        },
        "limits": limits,
        "chunkConfig": {
            "recommendedChunkBytes": DEFAULT_RESUMABLE_CHUNK_SIZE,
            "maxChunkBytes": MAX_RESUMABLE_CHUNK_SIZE,
            "directUploadMaxBytes": get_max_direct_upload_bytes(),
            "resumableSupported": True,
        },
    }


def _parse_single_file_limit_payload(body):
    has_unlim = "singleFileUnlimited" in body
    unlim = body.get("singleFileUnlimited")
    if has_unlim and not isinstance(unlim, bool):
        raise HttpError(400, "singleFileUnlimited 必须是布尔值", code="INVALID_SINGLE_FILE_LIMIT")
    raw_val = body.get("maxSingleFileBytes")
    if has_unlim and unlim:
        return None
    if not has_unlim and raw_val is None:
        return None
    if isinstance(raw_val, bool) or raw_val is None:
        raise HttpError(400, "自定义单文件上限必须填写大于 0 的整数（字节）", code="INVALID_SINGLE_FILE_LIMIT")
    if isinstance(raw_val, float):
        if not raw_val.is_integer():
            raise HttpError(400, "单文件上限必须是正整数（字节）", code="INVALID_SINGLE_FILE_LIMIT")
        raw_val = int(raw_val)
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if not s.isdigit():
            raise HttpError(400, "单文件上限必须是正整数（字节）", code="INVALID_SINGLE_FILE_LIMIT")
        raw_val = int(s)
    if not isinstance(raw_val, int) or raw_val < 1 or raw_val > MAX_SINGLE_FILE_SETTING_BYTES:
        raise HttpError(400, "单文件上限必须大于 0 且不超过系统允许范围", code="INVALID_SINGLE_FILE_LIMIT")
    return raw_val


def handle_admin_api(handler, auth_user, path, parsed):
    if auth_user["role"] != "admin":
        raise HttpError(403, "仅管理员可访问用户管理接口", code="ADMIN_REQUIRED")

    qs = urllib.parse.parse_qs(parsed.query)

    # GET / PUT / PATCH /api/admin/settings/storage
    if path == "/api/admin/settings/storage":
        if handler.command == "GET":
            with db() as conn:
                return handler.json(_storage_settings_payload(conn))
        if handler.command in ("PUT", "PATCH"):
            body = handler.read_json()
            new_limit = _parse_single_file_limit_payload(body)
            with write_guard():
                with db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    set_db_max_single_file_bytes(conn, new_limit)
                    payload = _storage_settings_payload(conn)
            return handler.json({"ok": True, **payload})
        raise HttpError(405, "方法不允许", code="METHOD_NOT_ALLOWED")

    # GET /api/admin/users
    if handler.command == "GET" and path == "/api/admin/users":
        q = (qs.get("q", [""])[0] or "").strip().lower()
        with db() as conn:
            mk_info = master_key_status(conn)
            rows = conn.execute("SELECT * FROM users ORDER BY CASE WHEN role='admin' THEN 0 ELSE 1 END, created_at ASC, id ASC").fetchall()
            items = [_admin_user_dto(conn, r, mk_info) for r in rows]
            if q:
                items = [
                    x for x in items
                    if q in x["username"].lower() or q in x["note"].lower() or q in x["apiKeyPrefix"].lower()
                ]
            disk = disk_space_info(conn)
        return handler.json({"users": items, "disk": disk, "masterKeyStatus": mk_info["status"]})

    # POST /api/admin/users (create ordinary user with role='user' + auto-generated 256-bit API key)
    if handler.command == "POST" and path == "/api/admin/users":
        body = handler.read_json()
        username = clean_name(body.get("username"), "用户名", 1, 48)
        note = str(body.get("note") or "").strip()[:200]
        quota_bytes = _parse_quota(body.get("quotaBytes"))
        expires_at = _parse_expires_at(body.get("expiresAt"))
        disabled = 1 if body.get("disabled") else 0

        raw_key, key_hash, key_prefix = generate_api_key()
        # Non-empty random unguessable sentinel password for key-only user
        salt = secrets.token_hex(16)
        sentinel_pw = hash_password(secrets.token_urlsafe(32), salt)
        user_id = str(uuid.uuid4())
        ts = now()

        with write_guard():
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                dup = conn.execute("SELECT 1 FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone()
                if dup:
                    raise HttpError(409, "用户名已存在", code="USER_EXISTS")
                enc_key, mk_id = encrypt_user_api_key(conn, user_id, raw_key, key_hash)
                conn.execute(
                    """
                    INSERT INTO users
                      (id, username, password_hash, salt, role, disabled, note, quota_bytes, expires_at,
                       api_key_hash, api_key_prefix, api_key_encrypted, api_key_key_id, key_version, last_used_at, created_at)
                    VALUES (?, ?, ?, ?, 'user', ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, ?)
                    """,
                    (user_id, username, sentinel_pw, salt, disabled, note, quota_bytes, expires_at, key_hash, key_prefix, enc_key, mk_id, ts),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                dto = _admin_user_dto(conn, row)
        return handler.json(
            {"user": dto, "apiKey": raw_key},
            201,
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )

    # Admin uploads list & cleanup
    if handler.command == "GET" and path == "/api/admin/uploads":
        with db() as conn:
            rows = conn.execute(
                "SELECT u.*, usr.username AS owner_name FROM upload_sessions u LEFT JOIN users usr ON u.user_id = usr.id "
                "WHERE u.status = 'active' ORDER BY u.updated_at DESC LIMIT 200"
            ).fetchall()
            items = [{**upload_session_dto(r), "username": r["owner_name"] or ""} for r in rows]
        return handler.json({"uploads": items})

    if handler.command == "POST" and path == "/api/admin/uploads/cleanup":
        res = sweep_expired_uploads(clean_orphans=True)
        return handler.json({"ok": True, **res})

    import re
    m = re.match(r"^/api/admin/uploads/([^/]+)$", path)
    if m and handler.command == "DELETE":
        uid = urllib.parse.unquote(m.group(1))
        return handler.json(cancel_upload_session(auth_user, uid, is_admin=True))

    # User-specific routes: /api/admin/users/{id}[/key|/backfill-key|/reset-key|/delete-preview]
    m_key = re.match(r"^/api/admin/users/([^/]+)/key$", path)
    if m_key and handler.command == "GET":
        uid = urllib.parse.unquote(m_key.group(1))
        with db() as conn:
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            if target["role"] == "admin":
                raise HttpError(400, "管理员使用账号密码登录，无普通用户访问密钥", code="ADMIN_KEY_UNSUPPORTED")
            enc_val = target["api_key_encrypted"] if "api_key_encrypted" in target.keys() else None
            raw_key = decrypt_user_api_key(conn, target["id"], target["api_key_hash"] or "", enc_val or "")
            origin = handler.origin()
        cfg_text = f"DXWP_URL={origin}\nDXWP_API_KEY={raw_key}\n"
        return handler.json(
            {
                "userId": target["id"],
                "username": target["username"],
                "apiKey": raw_key,
                "apiKeyPrefix": target["api_key_prefix"] or "",
                "siteUrl": origin,
                "apiRootUrl": f"{origin}/api/v1/",
                "envFilename": safe_env_filename(target["username"]),
                "configText": cfg_text,
            },
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "X-Robots-Tag": "noindex",
            },
        )

    m_key_env = re.match(r"^/api/admin/users/([^/]+)/key\.env$", path)
    if m_key_env and handler.command in ("GET", "HEAD"):
        uid = urllib.parse.unquote(m_key_env.group(1))
        with db() as conn:
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            if target["role"] == "admin":
                raise HttpError(400, "管理员使用账号密码登录，无普通用户访问密钥", code="ADMIN_KEY_UNSUPPORTED")
            enc_val = target["api_key_encrypted"] if "api_key_encrypted" in target.keys() else None
            raw_key = decrypt_user_api_key(conn, target["id"], target["api_key_hash"] or "", enc_val or "")
        env_name = safe_env_filename(target["username"])
        asc_name = _ascii_fallback_env_filename(env_name)
        encoded_utf8 = urllib.parse.quote(env_name, safe="")
        cd = f'attachment; filename="{asc_name}"; filename*=UTF-8\'\'{encoded_utf8}'
        return handler.send_bytes(
            raw_key.encode("utf-8"),
            "text/plain; charset=utf-8",
            "no-store, no-cache, must-revalidate",
            headers=[
                ("Content-Disposition", cd),
                ("Pragma", "no-cache"),
                ("X-Robots-Tag", "noindex"),
            ],
        )

    m_backfill = re.match(r"^/api/admin/users/([^/]+)/backfill-key$", path)
    if m_backfill and handler.command == "POST":
        uid = urllib.parse.unquote(m_backfill.group(1))
        body = handler.read_json()
        raw_key = str(body.get("apiKey") or "").strip()
        if not raw_key:
            raise HttpError(400, "缺少原始密钥 apiKey", code="BAD_REQUEST")
        digest = sha256(raw_key)
        with write_guard():
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
                if not target:
                    raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
                if target["role"] == "admin" or not target["api_key_hash"]:
                    raise HttpError(400, "该用户不支持补录访问密钥", code="ADMIN_KEY_UNSUPPORTED")
                if not hmac.compare_digest(target["api_key_hash"], digest):
                    raise HttpError(400, "提供的密钥与数据库现有摘要不匹配，已拒绝补录", code="KEY_HASH_MISMATCH")
                enc_key, mk_id = encrypt_user_api_key(conn, uid, raw_key, target["api_key_hash"])
                conn.execute(
                    "UPDATE users SET api_key_encrypted = ?, api_key_key_id = ? WHERE id = ?",
                    (enc_key, mk_id, uid),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
                dto = _admin_user_dto(conn, row)
        return handler.json({"ok": True, "user": dto})

    m_reset = re.match(r"^/api/admin/users/([^/]+)/reset-key$", path)
    if m_reset and handler.command == "POST":
        uid = urllib.parse.unquote(m_reset.group(1))
        raw_key, key_hash, key_prefix = generate_api_key()
        part_paths = []
        with write_guard():
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
                if not target:
                    raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
                if target["role"] == "admin":
                    raise HttpError(400, "管理员使用账号密码登录，不支持普通用户密钥重置", code="ADMIN_KEY_UNSUPPORTED")
                enc_key, mk_id = encrypt_user_api_key(conn, uid, raw_key, key_hash)
                new_ver = int(target["key_version"] or 1) + 1
                conn.execute(
                    "UPDATE users SET api_key_hash = ?, api_key_prefix = ?, api_key_encrypted = ?, api_key_key_id = ?, key_version = ? WHERE id = ?",
                    (key_hash, key_prefix, enc_key, mk_id, new_ver, uid),
                )
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                for up in conn.execute("SELECT id, temp_path FROM upload_sessions WHERE user_id = ? AND status = 'active'", (uid,)).fetchall():
                    part_paths.append(up["temp_path"])
                conn.execute("UPDATE upload_sessions SET status = 'cancelled', updated_at = ? WHERE user_id = ? AND status = 'active'", (now(), uid))
                row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
                dto = _admin_user_dto(conn, row)
        for pp in part_paths:
            remove_file(pp)
        return handler.json(
            {"user": dto, "apiKey": raw_key},
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )

    m_preview = re.match(r"^/api/admin/users/([^/]+)/delete-preview$", path)
    if m_preview and handler.command == "GET":
        uid = urllib.parse.unquote(m_preview.group(1))
        with db() as conn:
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            dto = _admin_user_dto(conn, target)
            active_up = conn.execute(
                "SELECT COUNT(*) AS c FROM upload_sessions WHERE user_id = ? AND status = 'active'",
                (uid,),
            ).fetchone()["c"]
        return handler.json({
            "id": dto["id"],
            "username": dto["username"],
            "role": dto["role"],
            "fileCount": dto["fileCount"],
            "folderCount": dto["folderCount"],
            "usedBytes": dto["usedBytes"],
            "activeUploads": int(active_up),
            "requiresConfirm": (dto["fileCount"] > 0 or dto["folderCount"] > 0 or int(active_up) > 0),
        })

    m_user = re.match(r"^/api/admin/users/([^/]+)$", path)
    if m_user and handler.command == "GET":
        uid = urllib.parse.unquote(m_user.group(1))
        with db() as conn:
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            mk_info = master_key_status(conn)
            return handler.json({"user": _admin_user_dto(conn, target, mk_info), "masterKeyStatus": mk_info.get("status", "ok")})

    if m_user and handler.command == "PATCH":
        uid = urllib.parse.unquote(m_user.group(1))
        body = handler.read_json()
        part_paths = []
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            if "role" in body and body["role"] != target["role"]:
                raise HttpError(400, "不允许修改用户角色", code="ROLE_IMMUTABLE")

            new_name = target["username"]
            if "username" in body and body["username"] is not None:
                cand = clean_name(body.get("username"), "用户名", 1, 48)
                if cand.lower() != target["username"].lower():
                    dup = conn.execute("SELECT 1 FROM users WHERE LOWER(username) = LOWER(?) AND id != ?", (cand, uid)).fetchone()
                    if dup:
                        raise HttpError(409, "用户名已存在", code="USER_EXISTS")
                new_name = cand

            new_note = target["note"] or ""
            if "note" in body:
                new_note = str(body.get("note") or "").strip()[:200]

            new_quota = target["quota_bytes"]
            if "quotaBytes" in body:
                new_quota = _parse_quota(body.get("quotaBytes"))

            new_exp = target["expires_at"]
            if "expiresAt" in body:
                new_exp = _parse_expires_at(body.get("expiresAt"))

            new_disabled = int(target["disabled"] or 0)
            becoming_disabled = False
            if "disabled" in body:
                new_disabled = 1 if body.get("disabled") else 0
                if new_disabled == 1 and target["role"] == "admin":
                    _assert_not_last_active_admin(conn, uid)
                if new_disabled == 1 and not int(target["disabled"] or 0):
                    becoming_disabled = True

            conn.execute(
                "UPDATE users SET username = ?, note = ?, quota_bytes = ?, expires_at = ?, disabled = ? WHERE id = ?",
                (new_name, new_note, new_quota, new_exp, new_disabled, uid),
            )
            if becoming_disabled or (new_exp is not None and new_exp <= now()):
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                for up in conn.execute("SELECT temp_path FROM upload_sessions WHERE user_id = ? AND status = 'active'", (uid,)).fetchall():
                    part_paths.append(up["temp_path"])
                conn.execute("UPDATE upload_sessions SET status = 'cancelled', updated_at = ? WHERE user_id = ? AND status = 'active'", (now(), uid))
            # Lifecycle decoupling (v2.1.0-rc.2): disabling or expiry pauses public share access
            # dynamically via owner active-status checks without destroying share_token/is_public.
            # Re-enabling or extending expiry restores existing valid shares (explicitly revoked shares stay revoked;
            # deleted sessions never resurrect).
            row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            dto = _admin_user_dto(conn, row)
        for pp in part_paths:
            remove_file(pp)
        return handler.json({"user": dto})

    if m_user and handler.command == "DELETE":
        uid = urllib.parse.unquote(m_user.group(1))
        confirm = (qs.get("confirm", [""])[0] or "").lower() in ("1", "true", "yes")
        if not confirm:
            try:
                body = handler.read_json() if int(handler.headers.get("Content-Length") or "0") > 0 else {}
                confirm = bool(body.get("confirmDeleteData"))
            except HttpError:
                confirm = False

        paths_to_remove = []
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            if target["role"] == "admin":
                _assert_not_last_active_admin(conn, uid)
            f_rows = conn.execute("SELECT storage_path FROM files WHERE user_id = ?", (uid,)).fetchall()
            d_cnt = conn.execute("SELECT COUNT(*) AS c FROM folders WHERE user_id = ?", (uid,)).fetchone()["c"]
            up_rows = conn.execute("SELECT temp_path FROM upload_sessions WHERE user_id = ?", (uid,)).fetchall()
            if (len(f_rows) > 0 or d_cnt > 0 or len(up_rows) > 0) and not confirm:
                raise HttpError(409, "该用户仍有文件或目录，请二次确认后彻底删除", code="USER_HAS_DATA")

            paths_to_remove = [r["storage_path"] for r in f_rows if r["storage_path"]] + [
                r["temp_path"] for r in up_rows if r["temp_path"]
            ]
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM upload_sessions WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM files WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM folders WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM users WHERE id = ?", (uid,))

        for p in paths_to_remove:
            remove_file(p)
        # Try removing empty user storage subdir cleanly
        from dxwp.config import STORAGE_DIR
        user_dir = os.path.join(STORAGE_DIR, uid)
        try:
            if os.path.isdir(user_dir) and not os.listdir(user_dir):
                os.rmdir(user_dir)
        except OSError:
            pass
        return handler.json({"ok": True, "deletedUserId": uid, "deletedFiles": len(f_rows)})

    raise HttpError(404, "管理接口不存在", code="NOT_FOUND")

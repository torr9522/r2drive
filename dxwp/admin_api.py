import os
import secrets
import urllib.parse
import uuid

from dxwp.auth import user_status, user_storage_summary
from dxwp.db import db, write_guard
from dxwp.errors import HttpError
from dxwp.security import generate_api_key, hash_password, now
from dxwp.storage import cancel_upload_session, disk_space_info, sweep_expired_uploads, upload_session_dto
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


def _admin_user_dto(conn, row):
    summary = user_storage_summary(conn, row["id"], row["quota_bytes"])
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
        "apiKeyPrefix": row["api_key_prefix"] or "",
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


def handle_admin_api(handler, auth_user, path, parsed):
    if auth_user["role"] != "admin":
        raise HttpError(403, "仅管理员可访问用户管理接口", code="ADMIN_REQUIRED")

    qs = urllib.parse.parse_qs(parsed.query)

    # GET /api/admin/users
    if handler.command == "GET" and path == "/api/admin/users":
        q = (qs.get("q", [""])[0] or "").strip().lower()
        with db() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY CASE WHEN role='admin' THEN 0 ELSE 1 END, created_at ASC, id ASC").fetchall()
            items = [_admin_user_dto(conn, r) for r in rows]
            if q:
                items = [
                    x for x in items
                    if q in x["username"].lower() or q in x["note"].lower() or q in x["apiKeyPrefix"].lower()
                ]
            disk = disk_space_info(conn)
        return handler.json({"users": items, "disk": disk})

    # POST /api/admin/users (create ordinary user with role='user' + auto-generated 256-bit API key)
    if handler.command == "POST" and path == "/api/admin/users":
        body = handler.read_json()
        username = clean_name(body.get("username"), "用户名", 2, 48)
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

        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            dup = conn.execute("SELECT 1 FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone()
            if dup:
                raise HttpError(409, "用户名已存在", code="USER_EXISTS")
            conn.execute(
                """
                INSERT INTO users
                  (id, username, password_hash, salt, role, disabled, note, quota_bytes, expires_at,
                   api_key_hash, api_key_prefix, key_version, last_used_at, created_at)
                VALUES (?, ?, ?, ?, 'user', ?, ?, ?, ?, ?, ?, 1, NULL, ?)
                """,
                (user_id, username, sentinel_pw, salt, disabled, note, quota_bytes, expires_at, key_hash, key_prefix, ts),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            dto = _admin_user_dto(conn, row)
        return handler.json({"user": dto, "apiKey": raw_key}, 201)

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

    # User-specific routes: /api/admin/users/{id}[/reset-key|/delete-preview]
    m_reset = re.match(r"^/api/admin/users/([^/]+)/reset-key$", path)
    if m_reset and handler.command == "POST":
        uid = urllib.parse.unquote(m_reset.group(1))
        raw_key, key_hash, key_prefix = generate_api_key()
        part_paths = []
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not target:
                raise HttpError(404, "用户不存在", code="USER_NOT_FOUND")
            if target["role"] == "admin":
                raise HttpError(400, "管理员使用账号密码登录，不支持普通用户密钥重置", code="ADMIN_KEY_UNSUPPORTED")
            new_ver = int(target["key_version"] or 1) + 1
            conn.execute(
                "UPDATE users SET api_key_hash = ?, api_key_prefix = ?, key_version = ? WHERE id = ?",
                (key_hash, key_prefix, new_ver, uid),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            for up in conn.execute("SELECT id, temp_path FROM upload_sessions WHERE user_id = ? AND status = 'active'", (uid,)).fetchall():
                part_paths.append(up["temp_path"])
            conn.execute("UPDATE upload_sessions SET status = 'cancelled', updated_at = ? WHERE user_id = ? AND status = 'active'", (now(), uid))
            row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            dto = _admin_user_dto(conn, row)
        for pp in part_paths:
            remove_file(pp)
        return handler.json({"user": dto, "apiKey": raw_key})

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
                cand = clean_name(body.get("username"), "用户名", 2, 48)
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
            if becoming_disabled:
                # Revoke drive public shares so re-enabling later never unexpectedly resurrects old public shares
                conn.execute(
                    "UPDATE files SET is_public = 0, share_token = NULL, updated_at = ? WHERE user_id = ? AND file_category = 'drive' AND (is_public = 1 OR share_token IS NOT NULL)",
                    (now(), uid),
                )
                conn.execute(
                    "UPDATE folders SET is_public = 0, share_token = NULL, updated_at = ? WHERE user_id = ? AND folder_category = 'drive' AND (is_public = 1 OR share_token IS NOT NULL)",
                    (now(), uid),
                )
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

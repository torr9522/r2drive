import mimetypes
import os
import re
import secrets
import urllib.parse
import uuid

from dxwp.api_docs import handle_public_api_v1_doc
from dxwp.auth import authenticate_api_key, user_status, user_storage_summary
from dxwp.config import MAX_NAME, STORAGE_DIR
from dxwp.db import compact_sort_orders, db, next_sort_order, write_guard
from dxwp.errors import HttpError
from dxwp.security import now
from dxwp.storage import (
    cancel_upload_session,
    check_upload_capacity,
    complete_upload_session,
    create_upload_session,
    disk_space_info,
    ensure_folder_path,
    folder_logical_path,
    get_upload_session,
    resolve_folder_path_readonly,
    write_upload_chunk,
)
from dxwp.utils import clean_name, copy_upload, remove_file, safe_name, sha256_file_stream


def _extract_bearer(handler):
    auth = (handler.headers.get("Authorization") or "").strip()
    if not auth.lower().startswith("bearer "):
        raise HttpError(401, "缺少 Authorization: Bearer <API_KEY> 请求头", code="MISSING_BEARER_TOKEN")
    token = auth[7:].strip()
    if not token:
        raise HttpError(401, "API 密钥不能为空", code="MISSING_BEARER_TOKEN")
    return token


def _file_v1_dto(conn, row, origin):
    logical_dir = folder_logical_path(conn, row["user_id"], row["folder_id"], row["file_category"])
    full_path = f"/{row['name']}" if logical_dir == "/" else f"{logical_dir}/{row['name']}"
    public_url = f"{origin}/public/{urllib.parse.quote(row['share_token'])}" if row["is_public"] and row["share_token"] else None
    share_url = f"{origin}/share/{urllib.parse.quote(row['share_token'])}" if row["is_public"] and row["share_token"] else None
    return {
        "id": row["id"],
        "folderId": row["folder_id"],
        "path": full_path,
        "dirPath": logical_dir,
        "name": row["name"],
        "size": int(row["size"]),
        "contentType": row["content_type"],
        "sha256": row["sha256"],
        "isPublic": bool(row["is_public"]),
        "publicUrl": public_url,
        "shareUrl": share_url,
        "downloadUrl": f"{origin}/api/v1/files/{urllib.parse.quote(row['id'])}/download",
        "downloadCount": int(row["download_count"]),
        "downloadBytes": int(row["download_bytes"]),
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def _folder_v1_dto(conn, row, origin):
    logical = folder_logical_path(conn, row["user_id"], row["id"], row["folder_category"])
    is_pub = bool(row["is_public"]) and bool((row["share_token"] or "").strip())
    share_url = f"{origin}/share/folder/{urllib.parse.quote(row['share_token'])}" if is_pub else None
    return {
        "id": row["id"],
        "parentId": row["parent_id"],
        "name": row["name"],
        "path": logical,
        "isPublic": is_pub,
        "shareUrl": share_url,
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def handle_api_v1(handler, path, parsed, file_dto_fn):
    # Strictly whitelisted anonymous read-only docs (GET/HEAD only)
    if handle_public_api_v1_doc(handler, path, parsed):
        return
    raw_key = _extract_bearer(handler)
    with db() as conn:
        user = authenticate_api_key(conn, raw_key, handler.client_ip())

    qs = urllib.parse.parse_qs(parsed.query)
    origin = handler.origin()

    # GET /api/v1/me
    if handler.command == "GET" and path == "/api/v1/me":
        with db() as conn:
            summary = user_storage_summary(conn, user["id"], user.get("quota_bytes"))
        return handler.json({
            "id": user["id"],
            "username": user["username"],
            "role": user["role"],
            "status": user_status(user),
            "note": user.get("note") or "",
            "expiresAt": user.get("expires_at"),
            "storage": summary,
            "apiVersion": "v1",
        })

    # GET /api/v1/storage
    if handler.command == "GET" and path == "/api/v1/storage":
        with db() as conn:
            summary = user_storage_summary(conn, user["id"], user.get("quota_bytes"))
            disk = disk_space_info(conn)
        max_uploadable = disk["diskAvailableForUploadBytes"]
        if summary["availableQuotaBytes"] is not None:
            max_uploadable = min(max_uploadable, summary["availableQuotaBytes"])
        return handler.json({
            **summary,
            "diskAvailableForUploadBytes": disk["diskAvailableForUploadBytes"],
            "maxUploadableBytes": max(0, max_uploadable),
        })

    # GET /api/v1/folders
    if handler.command == "GET" and path == "/api/v1/folders":
        with db() as conn:
            raw_path = (qs.get("path", [""])[0] or "").strip()
            parent_id = (qs.get("parentId", [""])[0] or "").strip()
            if raw_path:
                parent_id, _ = resolve_folder_path_readonly(conn, user["id"], raw_path, "drive")
            if parent_id:
                rows = conn.execute(
                    "SELECT * FROM folders WHERE user_id = ? AND folder_category = 'drive' AND parent_id = ? ORDER BY sort_order, id",
                    (user["id"], parent_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM folders WHERE user_id = ? AND folder_category = 'drive' ORDER BY parent_id, sort_order, id",
                    (user["id"],),
                ).fetchall()
            items = [_folder_v1_dto(conn, r, origin) for r in rows]
        return handler.json({"folders": items})

    # POST /api/v1/folders (supports {path: "/a/b/c", ensure: true} OR {name, parentId})
    if handler.command == "POST" and path == "/api/v1/folders":
        body = handler.read_json()
        raw_path = (body.get("path") or "").strip()
        with write_guard():
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if raw_path:
                    fid, logical = ensure_folder_path(conn, user["id"], raw_path, "drive")
                    if fid == "root":
                        return handler.json({"folder": {"id": "root", "parentId": "root", "name": "/", "path": "/", "isPublic": False}})
                    row = conn.execute("SELECT * FROM folders WHERE id = ?", (fid,)).fetchone()
                    return handler.json({"folder": _folder_v1_dto(conn, row, origin)}, 201)
                name = clean_name(body.get("name"), "文件夹名称", 1, 80)
                parent_id = (body.get("parentId") or "root").strip()
                if parent_id != "root":
                    if not conn.execute("SELECT 1 FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (parent_id, user["id"])).fetchone():
                        raise HttpError(404, "父目录不存在", code="FOLDER_NOT_FOUND")
                dup = conn.execute(
                    "SELECT id FROM folders WHERE user_id = ? AND folder_category = 'drive' AND parent_id = ? AND LOWER(name) = LOWER(?)",
                    (user["id"], parent_id, name),
                ).fetchone()
                if dup:
                    if body.get("ensure"):
                        row = conn.execute("SELECT * FROM folders WHERE id = ?", (dup["id"],)).fetchone()
                        return handler.json({"folder": _folder_v1_dto(conn, row, origin)})
                    raise HttpError(409, "当前目录已存在同名文件夹", code="NAME_CONFLICT")
                fid = str(uuid.uuid4())
                ts = now()
                order = next_sort_order(conn, "folders", user["id"], "drive", parent_id)
                conn.execute(
                    "INSERT INTO folders (id, user_id, parent_id, name, share_token, is_public, folder_category, sort_order, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, NULL, 0, 'drive', ?, ?, ?)",
                    (fid, user["id"], parent_id, name, order, ts, ts),
                )
                row = conn.execute("SELECT * FROM folders WHERE id = ?", (fid,)).fetchone()
                return handler.json({"folder": _folder_v1_dto(conn, row, origin)}, 201)

    # GET /api/v1/files
    if handler.command == "GET" and path == "/api/v1/files":
        raw_path = (qs.get("path", [""])[0] or "").strip()
        folder_id = (qs.get("folderId", [""])[0] or "").strip()
        with db() as conn:
            if raw_path:
                folder_id, logical_dir = resolve_folder_path_readonly(conn, user["id"], raw_path, "drive")
            else:
                folder_id = folder_id or "root"
                if folder_id != "root":
                    if not conn.execute("SELECT 1 FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone():
                        raise HttpError(404, "目录不存在", code="FOLDER_NOT_FOUND")
                logical_dir = folder_logical_path(conn, user["id"], folder_id, "drive")
            f_rows = conn.execute(
                "SELECT * FROM files WHERE user_id = ? AND folder_id = ? AND file_category = 'drive' ORDER BY sort_order, id",
                (user["id"], folder_id),
            ).fetchall()
            d_rows = conn.execute(
                "SELECT * FROM folders WHERE user_id = ? AND parent_id = ? AND folder_category = 'drive' ORDER BY sort_order, id",
                (user["id"], folder_id),
            ).fetchall()
            files_out = [_file_v1_dto(conn, r, origin) for r in f_rows]
            folders_out = [_folder_v1_dto(conn, r, origin) for r in d_rows]
        return handler.json({"folderId": folder_id, "path": logical_dir, "folders": folders_out, "files": files_out})

    # POST /api/v1/upload (single-shot streaming multipart upload, default private, server SHA256)
    if handler.command == "POST" and path == "/api/v1/upload":
        folder_id, conflict_policy, item, form_fields = handler.parse_upload(return_fields=True)
        raw_path = (qs.get("path", [""])[0] or form_fields.get("path") or "").strip()
        expected_sha = (qs.get("sha256", [""])[0] or form_fields.get("sha256") or handler.headers.get("X-File-SHA256") or "").strip().lower() or None
        if expected_sha and (len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha)):
            item.close()
            raise HttpError(400, "sha256 格式无效", code="INVALID_SHA256")
        try:
            name = clean_name(os.path.basename(item.file_name.decode("utf-8", "replace")), "文件名", 1, MAX_NAME)
        except Exception:
            item.close()
            raise

        file_id = str(uuid.uuid4())
        user_dir = os.path.join(STORAGE_DIR, user["id"])
        os.makedirs(user_dir, exist_ok=True)
        storage_path = os.path.join(user_dir, f"{file_id}-{safe_name(name)}")
        content_type = item.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        try:
            # Pre-check approximate size from Content-Length before writing
            approx_len = int(handler.headers.get("Content-Length") or "0")
            with db() as conn:
                check_upload_capacity(conn, user, max(0, approx_len))

            size, server_sha = copy_upload(item, storage_path)
            if expected_sha and server_sha != expected_sha:
                raise HttpError(400, f"文件 SHA256 校验失败（服务端：{server_sha}）", code="SHA256_MISMATCH")

            ts = now()
            with write_guard():
                with db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    check_upload_capacity(conn, user, size, already_on_disk=size)
                    if raw_path:
                        folder_id, _ = ensure_folder_path(conn, user["id"], raw_path, "drive")
                    elif folder_id != "root":
                        if not conn.execute("SELECT 1 FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'", (folder_id, user["id"])).fetchone():
                            raise HttpError(404, "目标目录不存在", code="FOLDER_NOT_FOUND")
                    if handler.name_exists_conn(conn, user["id"], "drive", folder_id, name, "file"):
                        if conflict_policy in ("cancel", "fail"):
                            raise HttpError(409, "当前目录已存在同名文件", code="NAME_CONFLICT")
                        if conflict_policy == "skip":
                            remove_file(storage_path)
                            return handler.json({"skipped": True, "reason": "name_conflict", "name": name})
                        name = handler.unique_name_conn(conn, user["id"], "drive", folder_id, name, "file")
                    sort_order = next_sort_order(conn, "files", user["id"], "drive", folder_id)
                    conn.execute(
                        "INSERT INTO files (id, user_id, folder_id, name, storage_path, size, content_type, is_public, share_token, file_category, sha256, sort_order, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, 'drive', ?, ?, ?, ?)",
                        (file_id, user["id"], folder_id, name, storage_path, size, content_type, server_sha, sort_order, ts, ts),
                    )
                    row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
                    dto = _file_v1_dto(conn, row, origin)
            return handler.json({"file": dto}, 201)
        except Exception:
            remove_file(storage_path)
            raise
        finally:
            item.close()

    # Resumable uploads: POST /api/v1/uploads
    if handler.command == "POST" and path == "/api/v1/uploads":
        body = handler.read_json()
        dto, resumed = create_upload_session(user, body)
        hdrs = [
            ("Tus-Resumable", "1.0.0"),
            ("Location", f"{origin}/api/v1/uploads/{urllib.parse.quote(dto['uploadId'])}"),
            ("Upload-Offset", str(dto["offset"])),
            ("Upload-Length", str(dto["totalSize"])),
        ]
        return handler.json({"upload": dto, "resumed": resumed}, 200 if resumed else 201, headers=hdrs)

    # POST /api/v1/uploads/{id}/complete
    m_comp = re.match(r"^/api/v1/uploads/([^/]+)/complete$", path)
    if m_comp and handler.command == "POST":
        uid = urllib.parse.unquote(m_comp.group(1))
        body = handler.read_json() if int(handler.headers.get("Content-Length") or "0") > 0 else {}
        res, already = complete_upload_session(user, uid, body=body, origin=origin, file_dto_fn=None)
        if res.get("skipped"):
            return handler.json(res, 200)
        with db() as conn:
            row = conn.execute("SELECT * FROM files WHERE id = ?", (res["id"],)).fetchone()
            dto = _file_v1_dto(conn, row, origin)
        return handler.json({"file": dto, "idempotent": already}, 200 if already else 201)

    # HEAD / GET / PATCH / DELETE /api/v1/uploads/{id}
    m_up = re.match(r"^/api/v1/uploads/([^/]+)$", path)
    if m_up:
        uid = urllib.parse.unquote(m_up.group(1))
        if handler.command in ("HEAD", "GET"):
            dto = get_upload_session(user, uid)
            hdrs = [
                ("Tus-Resumable", "1.0.0"),
                ("Upload-Offset", str(dto["offset"])),
                ("Upload-Length", str(dto["totalSize"])),
                ("Cache-Control", "no-store"),
            ]
            if handler.command == "HEAD":
                return handler.send_bytes(b"", "application/octet-stream", 200, headers=hdrs)
            return handler.json({"upload": dto}, 200, headers=hdrs)
        if handler.command == "PATCH":
            off_raw = handler.headers.get("Upload-Offset")
            if off_raw is None:
                raise HttpError(400, "缺少 Upload-Offset 请求头", code="MISSING_UPLOAD_OFFSET")
            try:
                offset = int(off_raw)
                content_len = int(handler.headers.get("Content-Length") or "0")
            except ValueError as err:
                raise HttpError(400, "Upload-Offset 或 Content-Length 格式无效", code="INVALID_HEADER") from err
            dto = write_upload_chunk(
                user,
                uid,
                offset,
                content_len,
                handler.rfile,
                checksum_header=handler.headers.get("Upload-Checksum"),
            )
            hdrs = [
                ("Tus-Resumable", "1.0.0"),
                ("Upload-Offset", str(dto["offset"])),
                ("Upload-Length", str(dto["totalSize"])),
            ]
            return handler.json({"upload": dto}, 200, headers=hdrs)
        if handler.command == "DELETE":
            return handler.json(cancel_upload_session(user, uid, is_admin=False))

    # File operations: /api/v1/files/{id}[/download|/share|/verify]
    m_dl = re.match(r"^/api/v1/files/([^/]+)/download$", path)
    if m_dl and handler.command in ("GET", "HEAD"):
        fid = urllib.parse.unquote(m_dl.group(1))
        return handler.download(user, fid)

    m_fshare = re.match(r"^/api/v1/files/([^/]+)/share$", path)
    if m_fshare and handler.command == "POST":
        fid = urllib.parse.unquote(m_fshare.group(1))
        body = handler.read_json()
        is_public = 1 if body.get("isPublic", True) else 0
        with write_guard():
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (fid, user["id"])).fetchone()
                if not existing:
                    raise HttpError(404, "文件不存在", code="FILE_NOT_FOUND")
                token = (existing["share_token"] or secrets.token_urlsafe(24)) if is_public else None
                conn.execute("UPDATE files SET is_public = ?, share_token = ?, updated_at = ? WHERE id = ?", (is_public, token, now(), fid))
                row = conn.execute("SELECT * FROM files WHERE id = ?", (fid,)).fetchone()
                dto = _file_v1_dto(conn, row, origin)
        return handler.json({"file": dto})

    m_f = re.match(r"^/api/v1/files/([^/]+)$", path)
    if m_f:
        fid = urllib.parse.unquote(m_f.group(1))
        if handler.command == "GET":
            recalc = (qs.get("verify", [""])[0] or "").lower() in ("1", "true", "yes")
            with db() as conn:
                row = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (fid, user["id"])).fetchone()
                if not row:
                    raise HttpError(404, "文件不存在", code="FILE_NOT_FOUND")
                dto = _file_v1_dto(conn, row, origin)
            if recalc:
                if not os.path.isfile(row["storage_path"]):
                    raise HttpError(404, "实体文件不存在", code="ENTITY_MISSING")
                real_size, real_sha = sha256_file_stream(row["storage_path"])
                if not dto["sha256"]:
                    with write_guard():
                        with db() as conn:
                            conn.execute("UPDATE files SET sha256 = ? WHERE id = ?", (real_sha, fid))
                dto["sha256"] = real_sha
                dto["verifiedSize"] = real_size
                dto["verifiedOnDisk"] = True
            return handler.json({"file": dto})
        if handler.command == "PATCH":
            body = handler.read_json()
            if "name" not in body:
                raise HttpError(400, "缺少 name 字段", code="BAD_REQUEST")
            name = clean_name(body.get("name"), "文件名", 1, MAX_NAME)
            with write_guard():
                with db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    existing = conn.execute("SELECT * FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (fid, user["id"])).fetchone()
                    if not existing:
                        raise HttpError(404, "文件不存在", code="FILE_NOT_FOUND")
                    if name != existing["name"]:
                        if handler.name_exists_conn(conn, user["id"], "drive", existing["folder_id"], name, "file", item_id=fid):
                            raise HttpError(409, "当前目录已存在同名文件", code="NAME_CONFLICT")
                        conn.execute("UPDATE files SET name = ?, updated_at = ? WHERE id = ?", (name, now(), fid))
                    row = conn.execute("SELECT * FROM files WHERE id = ?", (fid,)).fetchone()
                    dto = _file_v1_dto(conn, row, origin)
            return handler.json({"file": dto})
        if handler.command == "DELETE":
            with write_guard():
                with db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute("SELECT folder_id, storage_path FROM files WHERE id = ? AND user_id = ? AND file_category = 'drive'", (fid, user["id"])).fetchone()
                    if not row:
                        raise HttpError(404, "文件不存在", code="FILE_NOT_FOUND")
                    conn.execute("DELETE FROM files WHERE id = ? AND user_id = ?", (fid, user["id"]))
                    compact_sort_orders(conn, "files", user["id"], "drive", row["folder_id"])
            remove_file(row["storage_path"])
            return handler.json({"ok": True, "deletedFileId": fid})

    # Folder share via v1
    m_dshare = re.match(r"^/api/v1/folders/([^/]+)/share$", path)
    if m_dshare and handler.command == "POST":
        did = urllib.parse.unquote(m_dshare.group(1))
        body = handler.read_json()
        is_public = 1 if body.get("isPublic", True) else 0
        with write_guard():
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM folders WHERE id = ? AND user_id = ? AND folder_category = 'drive'",
                    (did, user["id"]),
                ).fetchone()
                if not existing:
                    raise HttpError(404, "文件夹不存在", code="FOLDER_NOT_FOUND")
                token = (existing["share_token"] or secrets.token_urlsafe(24)) if is_public else None
                conn.execute(
                    "UPDATE folders SET is_public = ?, share_token = ?, updated_at = ? WHERE id = ?",
                    (is_public, token, now(), did),
                )
                row = conn.execute("SELECT * FROM folders WHERE id = ?", (did,)).fetchone()
                dto = _folder_v1_dto(conn, row, origin)
        return handler.json({"folder": dto})

    # Folder delete/rename via v1
    m_d = re.match(r"^/api/v1/folders/([^/]+)$", path)
    if m_d:
        did = urllib.parse.unquote(m_d.group(1))
        if handler.command == "DELETE":
            with write_guard():
                return handler.delete_folder(user, did)
        if handler.command == "PATCH":
            with write_guard():
                return handler.rename_folder(user, did)

    if handler.command == "POST" and path == "/api/v1/items/move":
        with write_guard():
            return handler.move_items(user)

    raise HttpError(404, "API v1 接口不存在", code="NOT_FOUND")

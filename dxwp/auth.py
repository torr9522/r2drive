import hmac

from dxwp.errors import HttpError
from dxwp.security import API_KEY_TAG, LOGIN_LIMITER, now, sha256


def user_status(user, current_ts=None):
    ts = now() if current_ts is None else current_ts
    if int(user["disabled"] or 0):
        return "disabled"
    exp = user["expires_at"] if "expires_at" in user.keys() else None
    if exp is not None and int(exp) <= ts:
        return "expired"
    return "active"


def is_user_active(user, current_ts=None):
    return user_status(user, current_ts) == "active"


def assert_user_active(user):
    st = user_status(user)
    if st == "disabled":
        raise HttpError(403, "该账号已被禁用", code="USER_DISABLED")
    if st == "expired":
        raise HttpError(403, "该账号已过期", code="USER_EXPIRED")


def authenticate_api_key(conn, raw_key, client_ip):
    key = (raw_key or "").strip()
    bucket_user = f"key:{key[:14]}" if key else "key:empty"
    retry_after = LOGIN_LIMITER.check(client_ip, bucket_user)
    if retry_after > 0:
        raise HttpError(
            429,
            f"认证失败次数过多，请在 {retry_after} 秒后重试",
            headers={"Retry-After": str(retry_after)},
            code="RATE_LIMITED",
        )
    if not key or not key.startswith(API_KEY_TAG) or len(key) < len(API_KEY_TAG) + 20:
        LOGIN_LIMITER.record_failure(client_ip, bucket_user)
        raise HttpError(401, "访问密钥无效", code="INVALID_API_KEY")

    digest = sha256(key)
    row = conn.execute("SELECT * FROM users WHERE api_key_hash = ?", (digest,)).fetchone()
    if not row or not row["api_key_hash"] or not hmac.compare_digest(row["api_key_hash"], digest):
        LOGIN_LIMITER.record_failure(client_ip, bucket_user)
        raise HttpError(401, "访问密钥无效", code="INVALID_API_KEY")

    st = user_status(row)
    if st == "disabled":
        LOGIN_LIMITER.record_failure(client_ip, bucket_user)
        raise HttpError(403, "该账号已被禁用", code="USER_DISABLED")
    if st == "expired":
        LOGIN_LIMITER.record_failure(client_ip, bucket_user)
        raise HttpError(403, "该账号已过期", code="USER_EXPIRED")

    LOGIN_LIMITER.record_success(client_ip, bucket_user)
    ts = now()
    last_used = row["last_used_at"] if "last_used_at" in row.keys() else None
    if last_used is None or ts - int(last_used) >= 30:
        try:
            conn.execute("UPDATE users SET last_used_at = ? WHERE id = ?", (ts, row["id"]))
            conn.commit()
        except Exception:
            pass
    return dict(row)


def resolve_target_user(conn, auth_user, target_user_id):
    tid = (target_user_id or "").strip()
    if not tid or tid == auth_user["id"]:
        return auth_user, False
    if auth_user["role"] != "admin":
        raise HttpError(403, "无权访问其他用户空间", code="FORBIDDEN")
    target = conn.execute("SELECT * FROM users WHERE id = ?", (tid,)).fetchone()
    if not target:
        raise HttpError(404, "目标用户不存在", code="USER_NOT_FOUND")
    return dict(target), True


def user_storage_summary(conn, user_id, quota_bytes=None):
    row = conn.execute(
        """
        SELECT
          COALESCE(SUM(size), 0) AS total_bytes,
          COALESCE(SUM(CASE WHEN file_category = 'drive' THEN 1 ELSE 0 END), 0) AS drive_files,
          COALESCE(SUM(CASE WHEN file_category = 'drive' THEN size ELSE 0 END), 0) AS drive_bytes,
          COALESCE(SUM(CASE WHEN file_category = 'image_host' THEN 1 ELSE 0 END), 0) AS image_files,
          COALESCE(SUM(CASE WHEN file_category = 'image_host' THEN size ELSE 0 END), 0) AS image_bytes
        FROM files
        WHERE user_id = ?
        """,
        (user_id,),
    ).fetchone()
    folder_count = conn.execute("SELECT COUNT(*) AS c FROM folders WHERE user_id = ?", (user_id,)).fetchone()["c"]
    ts = now()
    res_row = conn.execute(
        """
        SELECT COALESCE(SUM(CASE WHEN total_size > received_bytes THEN total_size ELSE received_bytes END), 0) AS r
        FROM upload_sessions
        WHERE user_id = ? AND status = 'active' AND expires_at > ?
        """,
        (user_id, ts),
    ).fetchone()
    used = int(row["total_bytes"])
    reserved = int(res_row["r"])
    avail_quota = None
    if quota_bytes is not None:
        avail_quota = max(0, int(quota_bytes) - used - reserved)
    return {
        "usedBytes": used,
        "reservedBytes": reserved,
        "driveFiles": int(row["drive_files"]),
        "driveBytes": int(row["drive_bytes"]),
        "imageFiles": int(row["image_files"]),
        "imageBytes": int(row["image_bytes"]),
        "folders": int(folder_count),
        "quotaBytes": None if quota_bytes is None else int(quota_bytes),
        "availableQuotaBytes": avail_quota,
    }

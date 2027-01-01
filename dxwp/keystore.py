"""Authenticated encryption at rest (AES-256-GCM) for viewable user API keys.

Design principles (dx-wp v2.1.0-rc.3):
  - Uses PyCA `cryptography` AESGCM (AES-256-GCM, 96-bit random nonce, 128-bit auth tag).
  - Binds each ciphertext via AAD to (user_id, api_key_hash) to prevent row-swapping.
  - Independent 256-bit master key stored at `R2_DRIVE_MASTER_KEY_FILE` (default: `<data_dir>/secrets/master.key`)
    with 0700 directory and 0600 file permissions (or provided via `R2_DRIVE_MASTER_KEY` env var).
  - NEVER silently regenerates a new master key if the database already contains encrypted keys
    and the master key file is missing (prevents irreversible overwrite/data-loss).
  - Normal API Bearer authentication strictly uses SHA-256 `api_key_hash` with zero AES overhead.
"""
import base64
import hashlib
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from dxwp.config import BASE_DIR
from dxwp.errors import HttpError

CIPHERTEXT_PREFIX = "v1"


def master_key_path(data_dir=None) -> Path:
    env_path = (os.environ.get("R2_DRIVE_MASTER_KEY_FILE") or "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    base = Path(data_dir or BASE_DIR).resolve()
    return base / "secrets" / "master.key"


def _decode_raw_key(text: str) -> bytes:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("主密钥内容为空")
    # Support standard base64url (with or without padding) representing exactly 32 bytes (256-bit)
    pad = "=" * (-len(cleaned) % 4)
    raw = base64.urlsafe_b64decode(cleaned + pad)
    if len(raw) != 32:
        raise ValueError(f"主密钥长度必须为 32 字节（256 位），当前为 {len(raw)} 字节")
    return raw


def key_fingerprint(raw_key: bytes) -> str:
    return hashlib.sha256(raw_key).hexdigest()[:12]


def _has_encrypted_records(conn) -> bool:
    if conn is None:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM users WHERE api_key_encrypted IS NOT NULL AND api_key_encrypted != '' LIMIT 1"
        ).fetchone()
        return row is not None
    except Exception:
        return False


def load_master_key(conn=None, *, create_if_safe: bool = False, data_dir=None):
    """Return (raw_key_bytes, key_id) or (None, None) when unavailable.

    If `create_if_safe=True` and the key file does not exist:
      - Refuses to auto-generate if `conn` already has encrypted key records (anti-overwrite guard!).
      - Atomically creates 0700 dir + 0600 file with O_CREAT|O_EXCL otherwise.
    """
    env_key = (os.environ.get("R2_DRIVE_MASTER_KEY") or "").strip()
    if env_key:
        raw = _decode_raw_key(env_key)
        return raw, key_fingerprint(raw)

    kp = master_key_path(data_dir=data_dir)
    if kp.is_file():
        raw = _decode_raw_key(kp.read_text(encoding="utf-8"))
        return raw, key_fingerprint(raw)

    if not create_if_safe:
        return None, None

    if _has_encrypted_records(conn):
        raise HttpError(
            503,
            "加密主密钥文件缺失，系统已禁止自动生成新主密钥以防覆盖历史密钥数据；请先从主密钥备份恢复。",
            code="MASTER_KEY_MISSING",
        )

    kp.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(kp.parent, 0o700)
    except OSError:
        pass

    raw = secrets.token_bytes(32)
    encoded = (base64.urlsafe_b64encode(raw).decode("ascii") + "\n").encode("ascii")
    try:
        fd = os.open(str(kp), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
    except FileExistsError:
        raw = _decode_raw_key(kp.read_text(encoding="utf-8"))
    return raw, key_fingerprint(raw)


def master_key_status(conn=None, data_dir=None) -> dict:
    kp = master_key_path(data_dir=data_dir)
    has_enc = _has_encrypted_records(conn)
    try:
        raw, kid = load_master_key(conn, create_if_safe=False, data_dir=data_dir)
    except Exception as exc:
        return {"status": "invalid", "keyId": None, "hasEncryptedRecords": has_enc, "error": str(exc), "path": str(kp)}
    if raw is not None:
        return {"status": "ok", "keyId": kid, "hasEncryptedRecords": has_enc, "path": str(kp)}
    if has_enc:
        return {"status": "missing", "keyId": None, "hasEncryptedRecords": True, "path": str(kp)}
    return {"status": "uninitialized", "keyId": None, "hasEncryptedRecords": False, "path": str(kp)}


def _build_aad(user_id: str, api_key_hash: str) -> bytes:
    return f"dxwp:user-api-key:v1:{user_id}:{api_key_hash}".encode("utf-8")


def encrypt_user_api_key(conn, user_id: str, raw_api_key: str, api_key_hash: str, data_dir=None):
    raw_mk, kid = load_master_key(conn, create_if_safe=True, data_dir=data_dir)
    aes = AESGCM(raw_mk)
    nonce = os.urandom(12)
    ct = aes.encrypt(nonce, raw_api_key.encode("utf-8"), _build_aad(user_id, api_key_hash))
    token = f"{CIPHERTEXT_PREFIX}:{kid}:{base64.urlsafe_b64encode(nonce + ct).decode('ascii')}"
    return token, kid


def decrypt_user_api_key(conn, user_id: str, api_key_hash: str, encrypted_token: str, data_dir=None) -> str:
    if not encrypted_token:
        raise HttpError(
            409,
            "该历史用户密钥仅存校验摘要，暂不支持直接查看；可补录原密钥或主动重置密钥后查看和复制。",
            code="LEGACY_KEY_NOT_VIEWABLE",
        )
    parts = encrypted_token.split(":", 2)
    if len(parts) != 3 or parts[0] != CIPHERTEXT_PREFIX:
        raise HttpError(500, "加密密钥存储格式异常", code="INVALID_CIPHERTEXT")
    stored_kid, b64_blob = parts[1], parts[2]

    try:
        raw_mk, cur_kid = load_master_key(conn, create_if_safe=False, data_dir=data_dir)
    except Exception as exc:
        raise HttpError(503, f"加密主密钥读取异常：{exc}", code="MASTER_KEY_INVALID") from exc
    if raw_mk is None:
        raise HttpError(
            503,
            "加密主密钥缺失，暂无法查看或复制密钥（普通用户 API 摘要认证不受影响）；请先恢复服务器主密钥。",
            code="MASTER_KEY_MISSING",
        )
    if cur_kid != stored_kid:
        raise HttpError(
            503,
            "当前服务器主密钥与该密钥加密时的主密钥不匹配，暂无法解密查看；请恢复正确的主密钥或重置该用户密钥。",
            code="MASTER_KEY_MISMATCH",
        )

    try:
        blob = base64.urlsafe_b64decode(b64_blob.encode("ascii"))
        nonce, ct = blob[:12], blob[12:]
        plaintext = AESGCM(raw_mk).decrypt(nonce, ct, _build_aad(user_id, api_key_hash)).decode("utf-8")
    except (InvalidTag, ValueError) as exc:
        raise HttpError(503, "密钥解密校验失败，请检查主密钥完整性或重置该用户密钥", code="KEY_DECRYPT_FAILED") from exc

    if hashlib.sha256(plaintext.encode("utf-8")).hexdigest() != api_key_hash:
        raise HttpError(500, "解密后的密钥与数据库校验摘要不一致", code="KEY_HASH_MISMATCH")
    return plaintext

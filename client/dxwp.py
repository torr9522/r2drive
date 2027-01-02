#!/usr/bin/env python3
"""Official lightweight zero-dependency CLI client for dx-wp (/api/v1).

Works on Debian/Ubuntu/Linux VPS and Windows PowerShell using Python 3.9+ stdlib only.
Uses persistent HTTP/1.1 Keep-Alive connections (reusing TLS sessions across chunks),
streaming 256 KiB I/O buffers (O(1) memory even for multi-GiB files),
offset-based resumable chunked uploads, and end-to-end SHA-256 verification.
Never accepts API keys via CLI arguments; reads from DXWP_API_KEY env var or config.env.
Never deletes local source files.
"""
import argparse
import hashlib
import http.client
import json
import mimetypes
import os
import pathlib
import ssl
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

CLI_VERSION = "2.2.0"
IO_BUF_SIZE = 256 * 1024

EXIT_OK = 0
EXIT_ERR = 1
EXIT_CONFIG = 2
EXIT_AUTH = 3
EXIT_SPACE = 4
EXIT_NETWORK = 5
EXIT_CHECKSUM = 6
EXIT_CONFLICT = 7


class CliError(Exception):
    def __init__(self, message, exit_code=EXIT_ERR, code="ERROR", http_status=None, server_offset=None):
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.code = code
        self.http_status = http_status
        self.server_offset = server_offset


def fmt_size(num):
    val = float(num or 0)
    units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]
    idx = 0
    while val >= 1024 and idx < len(units) - 1:
        val /= 1024
        idx += 1
    return f"{int(val)} B" if idx == 0 else f"{val:.2f} {units[idx]}"


def parse_size(text):
    s = str(text or "").strip().upper()
    if not s:
        return 8 * 1024 * 1024
    mult = 1
    if s.endswith(("T", "TB", "TIB")):
        mult = 1024 ** 4
        s = s.rstrip("TIB")
    elif s.endswith(("G", "GB", "GIB")):
        mult = 1024 ** 3
        s = s.rstrip("GIB")
    elif s.endswith(("M", "MB", "MIB")):
        mult = 1024 ** 2
        s = s.rstrip("MIB")
    elif s.endswith(("K", "KB", "KIB")):
        mult = 1024
        s = s.rstrip("KIB")
    val = int(float(s) * mult)
    return max(256 * 1024, val)


def default_config_dir():
    home = pathlib.Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return pathlib.Path(xdg) / "dxwp"
    return home / ".config" / "dxwp"


def load_pure_key_file(key_file_path):
    p = pathlib.Path(key_file_path).expanduser()
    if not p.is_file():
        raise CliError(f"密钥文件不存在：{p}", EXIT_CONFIG, "KEY_FILE_NOT_FOUND")
    if os.name == "posix":
        try:
            mode = stat.S_IMODE(p.stat().st_mode)
            if mode & 0o077:
                print(
                    f"[WARN] 密钥文件权限过宽 ({oct(mode)}): {p}，建议执行 chmod 600",
                    file=sys.stderr,
                )
        except OSError:
            pass
    raw_bytes = p.read_bytes()
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raw_bytes = raw_bytes[3:]
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as err:
        raise CliError(f"密钥文件不是有效的 UTF-8 文本：{p}", EXIT_CONFIG, "INVALID_KEY_FILE_ENCODING") from err
    # Reject multi-line files (allow only optional single trailing newline)
    stripped_tail = text.rstrip("\r\n")
    if not stripped_tail:
        raise CliError(f"密钥文件为空：{p}", EXIT_CONFIG, "EMPTY_KEY_FILE")
    if "\n" in stripped_tail or "\r" in stripped_tail:
        raise CliError(
            f"纯密钥文件格式无效（检测到多行内容）：{p}。纯密钥 .env 应仅含一行原始 Key；若是 DXWP_URL/DXWP_API_KEY 变量配置请改用 --config",
            EXIT_CONFIG,
            "INVALID_KEY_FILE_MULTILINE",
        )
    key = stripped_tail.strip()
    if not key:
        raise CliError(f"密钥文件为空：{p}", EXIT_CONFIG, "EMPTY_KEY_FILE")
    if "=" in key or any(ch.isspace() for ch in key):
        raise CliError(
            f"纯密钥文件不得包含变量名、等号或空白字符：{p}（若是变量配置文件请改用 --config）",
            EXIT_CONFIG,
            "INVALID_KEY_FILE_FORMAT",
        )
    return key


def load_config(config_path=None, profile=None, url_override=None, key_file=None):
    cfg_dir = default_config_dir()
    if config_path:
        path = pathlib.Path(config_path).expanduser()
    elif profile:
        path = cfg_dir / "profiles" / f"{profile}.env"
    else:
        path = cfg_dir / "config.env"

    values = {}
    if path.is_file():
        if os.name == "posix":
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
                if mode & 0o077:
                    print(
                        f"[WARN] 凭据文件权限过宽 ({oct(mode)}): {path}，建议执行 chmod 600",
                        file=sys.stderr,
                    )
            except OSError:
                pass
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    elif config_path or profile:
        raise CliError(f"配置文件不存在：{path}", EXIT_CONFIG, "CONFIG_NOT_FOUND")

    kf = key_file or os.environ.get("DXWP_KEY_FILE")
    key_from_file = load_pure_key_file(kf) if kf else ""
    raw_url = (url_override or os.environ.get("DXWP_URL") or values.get("DXWP_URL") or values.get("SITE_URL") or "").strip().rstrip("/")
    # Allow passing either site root (https://host) OR API root (https://host/api/v1/)
    if raw_url.endswith("/api/v1"):
        raw_url = raw_url[:-7].rstrip("/")
    url = raw_url
    api_key = (key_from_file or os.environ.get("DXWP_API_KEY") or values.get("DXWP_API_KEY") or "").strip()
    if not url:
        raise CliError(
            f"未配置网盘地址 DXWP_URL（可在环境变量或 {path} 中配置）",
            EXIT_CONFIG,
            "MISSING_URL",
        )
    if not api_key:
        raise CliError(
            f"未配置访问密钥 DXWP_API_KEY（可在环境变量或 {path} 中配置，禁止命令行明文传入）",
            EXIT_CONFIG,
            "MISSING_API_KEY",
        )
    return url, api_key, cfg_dir


def state_file_path(cfg_dir):
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "resume_state.json"


def load_resume_state(cfg_dir):
    p = state_file_path(cfg_dir)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_resume_state(cfg_dir, data):
    p = state_file_path(cfg_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        if os.name == "posix":
            os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def sha256_file(file_path):
    h = hashlib.sha256()
    size = 0
    with open(file_path, "rb") as f:
        while True:
            buf = f.read(IO_BUF_SIZE)
            if not buf:
                break
            h.update(buf)
            size += len(buf)
    return size, h.hexdigest()


def map_http_exit(status):
    if status in (401, 403):
        return EXIT_AUTH
    if status in (413, 507):
        return EXIT_SPACE
    if status == 409:
        return EXIT_CONFLICT
    if status == 460:
        return EXIT_CHECKSUM
    if status in (408, 429, 500, 502, 503, 504):
        return EXIT_NETWORK
    return EXIT_ERR


class DxwpClient:
    """Persistent HTTP/1.1 Keep-Alive client reusing TLS/TCP across chunks."""

    def __init__(self, base_url, api_key, timeout=60):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.parsed = urllib.parse.urlparse(self.base_url)
        self.base_path = self.parsed.path.rstrip("/")
        self.host = self.parsed.hostname
        self.port = self.parsed.port or (443 if self.parsed.scheme == "https" else 80)
        self.ssl_ctx = ssl.create_default_context()
        self._conn = None
        self.http_requests = 0
        self.connections_opened = 0

    def _get_conn(self):
        if self._conn is None:
            self.connections_opened += 1
            if self.parsed.scheme == "https":
                self._conn = http.client.HTTPSConnection(
                    self.host, self.port, timeout=self.timeout, context=self.ssl_ctx
                )
            else:
                self._conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self._conn

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _headers(self, extra=None):
        h = {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": f"dxwp-cli/{CLI_VERSION}",
            "Connection": "keep-alive",
        }
        if extra:
            h.update(extra)
        return h

    def _send_and_read(self, method, path, body_bytes=None, extra_headers=None, allow_reconnect=True):
        req_path = f"{self.base_path}{path}"
        hdrs = self._headers(extra_headers)
        if body_bytes is not None:
            hdrs["Content-Length"] = str(len(body_bytes))
        elif method in ("POST", "PUT", "PATCH"):
            hdrs.setdefault("Content-Length", "0")

        for attempt in range(2 if allow_reconnect else 1):
            conn = self._get_conn()
            try:
                self.http_requests += 1
                conn.request(method, req_path, body=body_bytes, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read()
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                if resp.will_close or resp_hdrs.get("connection", "").lower() == "close":
                    self.close()
                return resp.status, resp_hdrs, raw
            except (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError):
                self.close()
                if attempt == 0 and allow_reconnect:
                    continue
                raise CliError("连接已断开", EXIT_NETWORK, "NETWORK_ERROR")
            except (http.client.HTTPException, TimeoutError, OSError) as e:
                self.close()
                raise CliError(f"网络请求失败：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e
        raise CliError("网络请求失败", EXIT_NETWORK, "NETWORK_ERROR")

    def request_json(self, method, path, body=None, headers=None):
        extra = dict(headers or {})
        body_bytes = None
        if body is not None:
            body_bytes = json.dumps(body).encode("utf-8")
            extra["Content-Type"] = "application/json"
        status, resp_hdrs, raw = self._send_and_read(method, path, body_bytes=body_bytes, extra_headers=extra)
        text = raw.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text) if text else {}
        except Exception:
            parsed = {"error": text or f"HTTP {status}", "code": f"HTTP_{status}"}
        if status >= 400:
            srv_off = None
            if "upload-offset" in resp_hdrs:
                try:
                    srv_off = int(resp_hdrs["upload-offset"])
                except ValueError:
                    srv_off = None
            raise CliError(
                parsed.get("error") or f"HTTP {status}",
                exit_code=map_http_exit(status),
                code=parsed.get("code") or f"HTTP_{status}",
                http_status=status,
                server_offset=srv_off,
            )
        return status, resp_hdrs, parsed

    def head_offset(self, upload_id):
        status, resp_hdrs, _ = self._send_and_read("HEAD", f"/api/v1/uploads/{urllib.parse.quote(upload_id)}")
        if status >= 400:
            raise CliError(f"查询续传偏移失败 (HTTP {status})", map_http_exit(status), f"HTTP_{status}", status)
        return int(resp_hdrs.get("upload-offset") or "0")

    def patch_chunk_stream(self, upload_id, file_path, offset, length, simulate_drop_after=None, rate_limit_bps=0):
        # Compute chunk SHA-256 in O(IO_BUF_SIZE) RAM
        h = hashlib.sha256()
        rem = length
        with open(file_path, "rb") as f:
            f.seek(offset)
            while rem > 0:
                buf = f.read(min(IO_BUF_SIZE, rem))
                if not buf:
                    break
                h.update(buf)
                rem -= len(buf)
        chunk_sha = h.hexdigest()

        req_path = f"{self.base_path}/api/v1/uploads/{urllib.parse.quote(upload_id)}"
        for attempt in range(2):
            conn = self._get_conn()
            try:
                self.http_requests += 1
                conn.putrequest("PATCH", req_path)
                conn.putheader("Authorization", f"Bearer {self.api_key}")
                conn.putheader("User-Agent", f"dxwp-cli/{CLI_VERSION}")
                conn.putheader("Connection", "keep-alive")
                conn.putheader("Content-Type", "application/offset+octet-stream")
                conn.putheader("Upload-Offset", str(offset))
                conn.putheader("Upload-Chunk-SHA256", chunk_sha)
                conn.putheader("Content-Length", str(length))
                conn.endheaders()
                rem = length
                sent_in_chunk = 0
                chunk_t0 = time.monotonic()
                with open(file_path, "rb") as f:
                    f.seek(offset)
                    while rem > 0:
                        buf = f.read(min(IO_BUF_SIZE, rem))
                        if not buf:
                            break
                        if simulate_drop_after is not None and sent_in_chunk >= simulate_drop_after:
                            # Controlled client-side mid-stream disconnect simulation
                            self.close()
                            raise CliError("模拟网络中断（受控客户端断连）", EXIT_NETWORK, "SIMULATED_DISCONNECT")
                        conn.send(buf)
                        sent_in_chunk += len(buf)
                        rem -= len(buf)
                        if rate_limit_bps and rate_limit_bps > 0:
                            expected = sent_in_chunk / float(rate_limit_bps)
                            elapsed = time.monotonic() - chunk_t0
                            if expected > elapsed:
                                time.sleep(expected - elapsed)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                if resp.will_close or resp_hdrs.get("connection", "").lower() == "close":
                    self.close()
                try:
                    parsed = json.loads(raw) if raw else {}
                except Exception:
                    parsed = {"error": raw}
                if resp.status >= 400:
                    srv_off = None
                    if "upload-offset" in resp_hdrs:
                        try:
                            srv_off = int(resp_hdrs["upload-offset"])
                        except ValueError:
                            srv_off = None
                    raise CliError(
                        parsed.get("error") or f"HTTP {resp.status}",
                        exit_code=map_http_exit(resp.status),
                        code=parsed.get("code") or f"HTTP_{resp.status}",
                        http_status=resp.status,
                        server_offset=srv_off,
                    )
                return parsed.get("upload", parsed)
            except CliError:
                raise
            except (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError) as e:
                self.close()
                if attempt == 0:
                    # Stale keep-alive socket before send; retry once seamlessly
                    continue
                raise CliError(f"分片传输连接中断：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e
            except (http.client.HTTPException, TimeoutError, OSError) as e:
                self.close()
                raise CliError(f"分片传输异常：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e
        raise CliError("分片传输失败", EXIT_NETWORK, "NETWORK_ERROR")

    def upload_single_multipart(self, file_path, remote_dir, conflict_policy, local_sha, filename):
        boundary = f"----dxwp{uuid.uuid4().hex}"
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        file_size = os.path.getsize(file_path)

        parts_head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="folderId"\r\n\r\nroot\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="conflictPolicy"\r\n\r\n{conflict_policy}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode("utf-8")
        parts_tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        total_len = len(parts_head) + file_size + len(parts_tail)

        q = urllib.parse.urlencode({"path": remote_dir, "sha256": local_sha})
        req_path = f"{self.base_path}/api/v1/upload?{q}"
        conn = self._get_conn()
        try:
            self.http_requests += 1
            conn.putrequest("POST", req_path)
            conn.putheader("Authorization", f"Bearer {self.api_key}")
            conn.putheader("User-Agent", f"dxwp-cli/{CLI_VERSION}")
            conn.putheader("Connection", "keep-alive")
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(total_len))
            conn.endheaders()
            conn.send(parts_head)
            with open(file_path, "rb") as f:
                while True:
                    buf = f.read(IO_BUF_SIZE)
                    if not buf:
                        break
                    conn.send(buf)
            conn.send(parts_tail)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
            if resp.will_close or resp_hdrs.get("connection", "").lower() == "close":
                self.close()
            try:
                parsed = json.loads(raw) if raw else {}
            except Exception:
                parsed = {"error": raw}
            if resp.status >= 400:
                raise CliError(
                    parsed.get("error") or f"HTTP {resp.status}",
                    exit_code=map_http_exit(resp.status),
                    code=parsed.get("code") or f"HTTP_{resp.status}",
                    http_status=resp.status,
                )
            return parsed
        except CliError:
            raise
        except (http.client.HTTPException, TimeoutError, OSError) as e:
            self.close()
            raise CliError(f"上传连接异常：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e

    def download_file(self, file_id, dest_path):
        req_path = f"{self.base_path}/api/v1/files/{urllib.parse.quote(file_id)}/download"
        conn = self._get_conn()
        h = hashlib.sha256()
        size = 0
        try:
            self.http_requests += 1
            conn.request("GET", req_path, headers=self._headers())
            resp = conn.getresponse()
            if resp.status >= 400:
                raw = resp.read().decode("utf-8", errors="replace")
                self.close()
                raise CliError(f"下载失败 (HTTP {resp.status}): {raw[:200]}", map_http_exit(resp.status), f"HTTP_{resp.status}", resp.status)
            tmp = dest_path + ".part"
            with open(tmp, "wb") as out:
                while True:
                    buf = resp.read(IO_BUF_SIZE)
                    if not buf:
                        break
                    out.write(buf)
                    h.update(buf)
                    size += len(buf)
            if resp.will_close:
                self.close()
            os.replace(tmp, dest_path)
            return size, h.hexdigest()
        except CliError:
            raise
        except (http.client.HTTPException, TimeoutError, OSError) as e:
            self.close()
            raise CliError(f"下载网络中断：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e


def find_identical_remote_file(client, remote_dir, filename, local_size, local_sha):
    try:
        q = urllib.parse.urlencode({"path": remote_dir})
        _, _, data = client.request_json("GET", f"/api/v1/files?{q}")
    except CliError as exc:
        if exc.http_status == 404:
            return None
        raise
    for item in data.get("files", []):
        if (
            item.get("name") == filename
            and int(item.get("size", -1)) == local_size
            and (item.get("sha256") or "").lower() == local_sha.lower()
        ):
            return item
    return None


def upload_one_file(
    client,
    cfg_dir,
    file_path,
    remote_dir,
    conflict_policy,
    chunk_size,
    direct_threshold,
    max_retries,
    quiet_progress,
    stop_after_bytes=None,
    simulate_drop_at_bytes=None,
    skip_existing=False,
    rate_limit_bps=0,
):
    p = pathlib.Path(file_path).resolve()
    if not p.is_file():
        raise CliError(f"本地文件不存在：{file_path}", EXIT_CONFIG, "LOCAL_FILE_NOT_FOUND")

    t_hash0 = time.monotonic()
    local_size, local_sha = sha256_file(p)
    hash_sec = round(max(0.001, time.monotonic() - t_hash0), 3)
    filename = p.name
    st = p.stat()
    fp_raw = f"{p}|{local_size}|{int(st.st_mtime)}|{remote_dir}|{local_sha}"
    fingerprint = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:40]

    req_before = client.http_requests
    conns_before = client.connections_opened

    # Idempotent re-run dedup: if exact same file (name + size + sha256) already exists in remote_dir
    if skip_existing:
        existing_same = find_identical_remote_file(client, remote_dir, filename, local_size, local_sha)
        if existing_same:
            return {
                "ok": True,
                "skipped": True,
                "alreadyExists": True,
                "fileId": existing_same.get("id"),
                "name": existing_same.get("name"),
                "remotePath": existing_same.get("path"),
                "remoteDir": existing_same.get("dirPath") or remote_dir,
                "localSize": local_size,
                "remoteSize": int(existing_same.get("size", local_size)),
                "localSha256": local_sha,
                "serverSha256": (existing_same.get("sha256") or "").lower(),
                "verified": True,
                "isPublic": bool(existing_same.get("isPublic")),
                "hashSec": hash_sec,
                "elapsedSec": 0.0,
                "bytesSentThisRun": 0,
                "httpRequests": client.http_requests - req_before,
            }

    # Pre-check authoritative capacity from GET /api/v1/storage
    _, _, storage = client.request_json("GET", "/api/v1/storage")
    max_single = storage.get("maxSingleFileBytes")
    avail_quota = storage.get("availableQuotaBytes")
    disk_avail = int(storage.get("diskAvailableForUploadBytes", storage.get("maxUploadableBytes", 0)))
    max_up = int(storage.get("maxUploadableBytes", 0))
    direct_max = int(storage.get("directUploadMaxBytes", direct_threshold))
    rstate = load_resume_state(cfg_dir)
    existing_entry = rstate.get(fingerprint)
    # Single-file limit applies to both fresh uploads and resumes
    if max_single is not None and local_size > int(max_single):
        raise CliError(
            f"超出管理员单文件上限：文件 {fmt_size(local_size)} 大于当前单文件限制 {fmt_size(int(max_single))}",
            EXIT_SPACE,
            "FILE_TOO_LARGE",
        )
    # Note: when resuming an active session, its bytes are already reserved on server; check only if fresh!
    if not existing_entry and local_size > max_up:
        if avail_quota is not None and local_size > int(avail_quota):
            raise CliError(
                f"用户配额不足：文件 {fmt_size(local_size)} 超出当前剩余配额 {fmt_size(int(avail_quota))}",
                EXIT_SPACE,
                "QUOTA_EXCEEDED",
            )
        if local_size > disk_avail:
            raise CliError(
                f"服务器磁盘空间不足：文件 {fmt_size(local_size)} 超出当前可上传余量 {fmt_size(disk_avail)}（含安全预留保护）",
                EXIT_SPACE,
                "INSUFFICIENT_STORAGE",
            )
        raise CliError(
            f"空间不足：文件 {fmt_size(local_size)} 超出当前最大可上传容量 {fmt_size(max_up)}",
            EXIT_SPACE,
            "INSUFFICIENT_SPACE",
        )

    eff_direct_threshold = min(direct_threshold, direct_max) if direct_threshold > 0 else 0
    use_resumable = (
        (local_size >= eff_direct_threshold)
        or bool(existing_entry)
        or (stop_after_bytes is not None)
        or (simulate_drop_at_bytes is not None)
    )

    t0 = time.monotonic()
    retries = 0
    resumed = False
    file_rec = None
    start_offset = 0
    bytes_sent_this_run = 0
    duplicate_bytes_resent = 0
    chunk_count = 0
    first_chunk_sec = None
    last_chunk_sec = None
    peak_chunk_bps = 0
    complete_sec = 0.0
    upload_id = None
    drop_fired = False

    if not use_resumable:
        while True:
            try:
                resp = client.upload_single_multipart(str(p), remote_dir, conflict_policy, local_sha, filename)
                if resp.get("skipped"):
                    return {
                        "ok": True,
                        "skipped": True,
                        "name": filename,
                        "remoteDir": remote_dir,
                        "localSize": local_size,
                        "localSha256": local_sha,
                    }
                file_rec = resp.get("file", {})
                bytes_sent_this_run = local_size
                chunk_count = 1
                break
            except CliError as exc:
                if exc.exit_code == EXIT_NETWORK and retries < max_retries:
                    retries += 1
                    time.sleep(min(15, 1.5 ** retries))
                    continue
                raise
    else:
        upload_id = existing_entry.get("uploadId") if existing_entry else None
        offset = 0
        if upload_id:
            try:
                _, _, cur = client.request_json("GET", f"/api/v1/uploads/{urllib.parse.quote(upload_id)}")
                up_info = cur.get("upload", {})
                if up_info.get("status") == "active" and int(up_info.get("totalSize", -1)) == local_size:
                    offset = int(up_info.get("offset", 0))
                    chunk_size = int(up_info.get("chunkSize", chunk_size))
                    resumed = offset > 0
                else:
                    upload_id = None
            except CliError:
                upload_id = None

        if not upload_id:
            _, _, created = client.request_json(
                "POST",
                "/api/v1/uploads",
                body={
                    "name": filename,
                    "path": remote_dir,
                    "totalSize": local_size,
                    "chunkSize": chunk_size,
                    "conflictPolicy": conflict_policy,
                    "sha256": local_sha,
                    "fingerprint": fingerprint,
                },
            )
            up_info = created.get("upload", {})
            upload_id = up_info["uploadId"]
            offset = int(up_info.get("offset", 0))
            chunk_size = int(up_info.get("chunkSize", chunk_size))
            resumed = bool(created.get("resumed")) and offset > 0
            rstate[fingerprint] = {
                "uploadId": upload_id,
                "filePath": str(p),
                "remoteDir": remote_dir,
                "name": filename,
                "totalSize": local_size,
                "conflictPolicy": conflict_policy,
                "chunkSize": chunk_size,
                "sha256": local_sha,
                "updatedAt": int(time.time()),
            }
            save_resume_state(cfg_dir, rstate)

        start_offset = offset
        while offset < local_size:
            to_send = min(chunk_size, local_size - offset)
            if stop_after_bytes is not None and bytes_sent_this_run >= stop_after_bytes:
                raise CliError(f"已按测试参数在 {offset}/{local_size} 字节处中断", EXIT_NETWORK, "TEST_INTERRUPTED")
            sim_drop_arg = None
            if (
                simulate_drop_at_bytes is not None
                and not drop_fired
                and offset + to_send >= simulate_drop_at_bytes
            ):
                sim_drop_arg = max(IO_BUF_SIZE, min(to_send - IO_BUF_SIZE, simulate_drop_at_bytes - offset))
                if sim_drop_arg <= 0:
                    sim_drop_arg = IO_BUF_SIZE
                drop_fired = True

            tc0 = time.monotonic()
            try:
                up_info = client.patch_chunk_stream(
                    upload_id, str(p), offset, to_send, simulate_drop_after=sim_drop_arg, rate_limit_bps=rate_limit_bps
                )
                tc_sec = max(0.0005, time.monotonic() - tc0)
                if first_chunk_sec is None:
                    first_chunk_sec = round(tc_sec, 4)
                last_chunk_sec = round(tc_sec, 4)
                peak_chunk_bps = max(peak_chunk_bps, int(to_send / tc_sec))
                chunk_count += 1
                offset = int(up_info.get("offset", offset + to_send))
                bytes_sent_this_run += to_send
                if not quiet_progress:
                    elapsed = max(0.01, time.monotonic() - t0)
                    speed = bytes_sent_this_run / elapsed
                    eta = (local_size - offset) / speed if speed > 0 else 0
                    pct = (offset * 100.0 / local_size) if local_size > 0 else 100.0
                    print(
                        f"\r[dxwp] {filename}: {pct:5.1f}% ({fmt_size(offset)}/{fmt_size(local_size)}) "
                        f"{fmt_size(speed)}/s ETA {int(eta)}s",
                        end="",
                        file=sys.stderr,
                        flush=True,
                    )
            except CliError as exc:
                if exc.http_status == 409 and exc.server_offset is not None:
                    offset = exc.server_offset
                    continue
                if exc.exit_code == EXIT_NETWORK and retries < max_retries:
                    retries += 1
                    if sim_drop_arg is not None:
                        duplicate_bytes_resent += sim_drop_arg
                    time.sleep(min(10, 1.0 * retries))
                    # Re-sync authoritative offset from server via HEAD before resending!
                    try:
                        srv_off = client.head_offset(upload_id)
                        if srv_off > offset:
                            bytes_sent_this_run += (srv_off - offset)
                        offset = srv_off
                    except CliError:
                        pass
                    continue
                raise

        if not quiet_progress and local_size > 0:
            print("", file=sys.stderr)

        # Complete & server-side SHA-256 verification (idempotent)
        t_comp0 = time.monotonic()
        while True:
            try:
                _, _, comp = client.request_json(
                    "POST",
                    f"/api/v1/uploads/{urllib.parse.quote(upload_id)}/complete",
                    body={"sha256": local_sha, "conflictPolicy": conflict_policy},
                )
                if comp.get("skipped"):
                    rstate.pop(fingerprint, None)
                    save_resume_state(cfg_dir, rstate)
                    return {"ok": True, "skipped": True, "name": filename, "remoteDir": remote_dir}
                file_rec = comp.get("file", {})
                break
            except CliError as exc:
                if exc.exit_code == EXIT_NETWORK and retries < max_retries:
                    retries += 1
                    time.sleep(min(15, 1.5 ** retries))
                    continue
                raise
        complete_sec = round(max(0.001, time.monotonic() - t_comp0), 3)

        rstate.pop(fingerprint, None)
        save_resume_state(cfg_dir, rstate)

    server_sha = (file_rec.get("sha256") or "").lower()
    remote_size = int(file_rec.get("size", -1))
    verified = bool(server_sha and server_sha == local_sha and remote_size == local_size)
    if not verified:
        raise CliError(
            f"上传后校验失败：本地 SHA256={local_sha} ({local_size}B)，服务端 SHA256={server_sha} ({remote_size}B)",
            EXIT_CHECKSUM,
            "SHA256_MISMATCH",
        )

    transfer_elapsed = max(0.001, time.monotonic() - t0)
    eff_bytes = bytes_sent_this_run if resumed else local_size
    return {
        "ok": True,
        "fileId": file_rec.get("id"),
        "name": file_rec.get("name"),
        "remotePath": file_rec.get("path"),
        "remoteDir": file_rec.get("dirPath") or remote_dir,
        "localSize": local_size,
        "remoteSize": remote_size,
        "localSha256": local_sha,
        "serverSha256": server_sha,
        "verified": verified,
        "isPublic": bool(file_rec.get("isPublic")),
        "hashSec": hash_sec,
        "elapsedSec": round(transfer_elapsed, 3),
        "avgSpeedBytesPerSec": int(eff_bytes / transfer_elapsed),
        "peakSpeedBytesPerSec": peak_chunk_bps or int(eff_bytes / transfer_elapsed),
        "chunkSize": chunk_size,
        "chunkCount": chunk_count,
        "firstChunkSec": first_chunk_sec,
        "lastChunkSec": last_chunk_sec,
        "completeSec": complete_sec,
        "startOffset": start_offset,
        "bytesSentThisRun": bytes_sent_this_run,
        "duplicateBytesResent": duplicate_bytes_resent,
        "httpRequests": client.http_requests - req_before,
        "connectionsOpened": client.connections_opened - conns_before,
        "uploadIdPrefix": (upload_id[:8] if upload_id else None),
        "retries": retries,
        "resumed": resumed,
        "resumableMode": use_resumable,
    }


def main():
    parser = argparse.ArgumentParser(prog="dxwp", description="dx-wp 官方轻量命令行上传客户端")
    parser.add_argument("--url", help="指定网盘地址（可填站点根地址或 /api/v1/ 地址，配合 --key-file 使用）")
    parser.add_argument("--key-file", help="指定纯密钥文件（例如 a.env，文件内仅含一行原始 Key，无变量名）")
    parser.add_argument("--config", help="指定凭据配置文件路径（默认 ~/.config/dxwp/config.env）")
    parser.add_argument("--profile", help="指定配置方案名（读取 ~/.config/dxwp/profiles/<name>.env）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果（适合 AI 自动化解析）")
    parser.add_argument("--timeout", type=int, default=300, help="单次请求超时秒数（默认 300，适配超大文件校验提交）")
    parser.add_argument("--version", action="version", version=f"dxwp {CLI_VERSION}")

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("whoami", help="验证当前 API 密钥并查看身份")
    sub.add_parser("status", help="查看用户空间配额与服务器可上传容量")

    p_ls = sub.add_parser("ls", help="列出指定目录的文件夹和文件")
    p_ls.add_argument("path", nargs="?", default="/", help="逻辑路径（默认 /）")

    p_mk = sub.add_parser("mkdir", help="递归创建目录")
    p_mk.add_argument("path", help="目录路径，例如 /项目备份/dx-wp/2027-01-01")

    p_up = sub.add_parser("upload", help="上传一个或多个文件（支持自动建目录、断点续传与 SHA256 核验）")
    p_up.add_argument("files", nargs="+", help="本地文件路径")
    p_up.add_argument("--dir", dest="remote_dir", default="/", help="目标网盘逻辑目录（自动创建）")
    p_up.add_argument("--conflict", default="rename", choices=["rename", "fail", "skip"], help="同名冲突策略（默认 rename）")
    p_up.add_argument("--chunk-size", default="8M", help="分片大小（默认 8M）")
    p_up.add_argument("--direct-threshold", default="8M", help="超过此大小自动走分片断点续传（默认 8M）")
    p_up.add_argument("--retries", type=int, default=5, help="网络错误重试次数（默认 5）")
    p_up.add_argument("--rate-limit", default="0", help="上传限速，例如 256K、2M（默认 0 不限速）")
    p_up.add_argument("--skip-existing", action="store_true", help="若目标目录已存在同名同大小同 SHA256 文件则直接跳过")
    p_up.add_argument("--stop-after-bytes", type=int, default=None, help=argparse.SUPPRESS)
    p_up.add_argument("--simulate-drop-at-bytes", type=int, default=None, help=argparse.SUPPRESS)

    p_res = sub.add_parser("resume", help="继续本地记录中未完成的断点续传任务")
    p_res.add_argument("--retries", type=int, default=5, help="网络错误重试次数（默认 5）")
    p_res.add_argument("--rate-limit", default="0", help="续传限速，例如 256K、2M（默认 0 不限速）")

    p_dl = sub.add_parser("download", help="下载指定文件并核验 SHA256")
    p_dl.add_argument("file_id", help="文件 ID")
    p_dl.add_argument("-o", "--output", help="本地输出路径")

    p_ver = sub.add_parser("verify", help="对服务端实体重新计算 SHA256 并可选比对本地文件")
    p_ver.add_argument("file_id", help="文件 ID")
    p_ver.add_argument("--local", help="待比对的本地文件路径")

    p_ren = sub.add_parser("rename", help="重命名指定文件")
    p_ren.add_argument("file_id", help="文件 ID")
    p_ren.add_argument("new_name", help="新文件名")

    p_mv = sub.add_parser("mv", help="移动指定文件到目标逻辑目录")
    p_mv.add_argument("file_id", help="文件 ID")
    p_mv.add_argument("--to", dest="target_dir", required=True, help="目标目录路径（自动创建）")
    p_mv.add_argument("--conflict", default="rename", choices=["rename", "cancel", "skip"], help="同名冲突策略（默认 rename）")

    p_sh = sub.add_parser("share", help="开启或取消文件公开分享")
    p_sh.add_argument("file_id", help="文件 ID")
    p_sh.add_argument("--private", action="store_true", help="取消公开分享，恢复私密")

    p_can = sub.add_parser("cancel", help="取消指定分片上传会话并释放预留空间")
    p_can.add_argument("upload_id", help="上传任务 ID")

    p_rm = sub.add_parser("rm", help="删除指定文件")
    p_rm.add_argument("file_id", help="文件 ID")

    args = parser.parse_args()
    client = None
    try:
        base_url, api_key, cfg_dir = load_config(args.config, args.profile, url_override=args.url, key_file=args.key_file)
        client = DxwpClient(base_url, api_key, timeout=args.timeout)

        if args.cmd == "whoami":
            _, _, data = client.request_json("GET", "/api/v1/me")
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                st = data.get("storage", {})
                q_txt = "不限" if st.get("quotaBytes") is None else fmt_size(st.get("quotaBytes"))
                print(f"用户：{data['username']} ({data['role']}) | 状态：{data['status']} | 已用：{fmt_size(st.get('usedBytes', 0))} / {q_txt}")
            sys.exit(EXIT_OK)

        if args.cmd == "status":
            _, _, data = client.request_json("GET", "/api/v1/storage")
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                q_txt = "不限" if data.get("quotaBytes") is None else fmt_size(data.get("quotaBytes"))
                sf_txt = "不限（默认）" if data.get("singleFileUnlimited", True) else fmt_size(data.get("maxSingleFileBytes", 0))
                print(
                    f"已用：{fmt_size(data.get('usedBytes', 0))} | 配额：{q_txt} | "
                    f"预留上传：{fmt_size(data.get('reservedBytes', 0))} | "
                    f"单文件上限：{sf_txt} | "
                    f"服务器可上传：{fmt_size(data.get('diskAvailableForUploadBytes', 0))} | "
                    f"当前最大可上传：{fmt_size(data.get('maxUploadableBytes', 0))}"
                )
            sys.exit(EXIT_OK)

        if args.cmd == "ls":
            q = urllib.parse.urlencode({"path": args.path})
            _, _, fdata = client.request_json("GET", f"/api/v1/folders?{q}")
            _, _, idata = client.request_json("GET", f"/api/v1/files?{q}")
            out = {"path": args.path, "folders": fdata.get("folders", []), "files": idata.get("files", [])}
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(f"目录：{args.path}")
                for d in out["folders"]:
                    print(f"  [DIR]  {d['name']}  (id={d['id']})")
                for f in out["files"]:
                    vis = "公开" if f.get("isPublic") else "私密"
                    print(f"  [FILE] {f['name']}  {fmt_size(f['size'])}  {vis}  (id={f['id']})")
            sys.exit(EXIT_OK)

        if args.cmd == "mkdir":
            _, _, data = client.request_json("POST", "/api/v1/folders", body={"path": args.path, "ensure": True})
            finfo = data.get("folder", data)
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                print(f"目录就绪：{finfo.get('path', args.path)} (folderId={finfo.get('id', 'root')})")
            sys.exit(EXIT_OK)

        if args.cmd == "upload":
            chunk_size = parse_size(args.chunk_size)
            direct_threshold = parse_size(args.direct_threshold)
            rate_limit_bps = parse_size(args.rate_limit) if str(args.rate_limit).strip() not in ('', '0') else 0
            results = []
            for fp in args.files:
                res = upload_one_file(
                    client,
                    cfg_dir,
                    fp,
                    args.remote_dir,
                    args.conflict,
                    chunk_size,
                    direct_threshold,
                    args.retries,
                    quiet_progress=args.json,
                    stop_after_bytes=args.stop_after_bytes,
                    simulate_drop_at_bytes=args.simulate_drop_at_bytes,
                    skip_existing=args.skip_existing,
                    rate_limit_bps=rate_limit_bps,
                )
                results.append(res)
            if args.json:
                print(json.dumps({"ok": True, "results": results}, ensure_ascii=False, indent=2))
            else:
                for r in results:
                    if r.get("skipped"):
                        tag = "已存在相同文件，跳过" if r.get("alreadyExists") else "同名跳过"
                        print(f"[SKIP] {r['name']} -> {r['remoteDir']} ({tag})")
                        continue
                    print("上传结果：成功")
                    print(f"  网盘目录：{r['remoteDir']}")
                    print(f"  文件名：{r['name']}")
                    print(f"  源文件大小：{r['localSize']} B（{fmt_size(r['localSize'])}）")
                    print(f"  服务端大小：{r['remoteSize']} B")
                    print(f"  本地 SHA256：{r['localSha256']}")
                    print(f"  服务端 SHA256：{r['serverSha256']}")
                    print(f"  校验状态：{'一致 (VERIFIED)' if r['verified'] else '不一致'}")
                    print(f"  访问权限：{'公开' if r['isPublic'] else '默认私密'}")
                    print(
                        f"  耗时：{r['elapsedSec']} s | 平均速度：{fmt_size(r['avgSpeedBytesPerSec'])}/s | "
                        f"分片：{r['chunkCount']} | 重试：{r['retries']} | 续传：{'是' if r['resumed'] else '否'}"
                    )
            sys.exit(EXIT_OK)

        if args.cmd == "resume":
            rstate = load_resume_state(cfg_dir)
            if not rstate:
                out = {"ok": True, "resumed": []}
                print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else "当前没有待续传的任务。")
                sys.exit(EXIT_OK)
            rate_limit_bps = parse_size(args.rate_limit) if str(args.rate_limit).strip() not in ('', '0') else 0
            results = []
            for fp_key, entry in list(rstate.items()):
                res = upload_one_file(
                    client,
                    cfg_dir,
                    entry["filePath"],
                    entry["remoteDir"],
                    entry.get("conflictPolicy", "rename"),
                    int(entry.get("chunkSize", 8 * 1024 * 1024)),
                    0,
                    args.retries,
                    quiet_progress=args.json,
                    rate_limit_bps=rate_limit_bps,
                )
                results.append(res)
            print(json.dumps({"ok": True, "resumed": results}, ensure_ascii=False, indent=2) if args.json else f"已完成 {len(results)} 个续传任务。")
            sys.exit(EXIT_OK)

        if args.cmd == "download":
            _, _, meta = client.request_json("GET", f"/api/v1/files/{urllib.parse.quote(args.file_id)}")
            finfo = meta.get("file", {})
            dest = args.output or finfo.get("name") or f"{args.file_id}.bin"
            dl_size, dl_sha = client.download_file(args.file_id, dest)
            srv_sha = (finfo.get("sha256") or "").lower()
            matched = (not srv_sha) or (srv_sha == dl_sha)
            out = {
                "ok": matched,
                "fileId": args.file_id,
                "output": os.path.abspath(dest),
                "size": dl_size,
                "localSha256": dl_sha,
                "serverSha256": srv_sha or None,
                "verified": matched,
            }
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(f"下载完成：{out['output']} ({fmt_size(dl_size)}) SHA256={dl_sha} 校验={'通过' if matched else '失败'}")
            sys.exit(EXIT_OK if matched else EXIT_CHECKSUM)

        if args.cmd == "verify":
            _, _, data = client.request_json("GET", f"/api/v1/files/{urllib.parse.quote(args.file_id)}?verify=1")
            finfo = data.get("file", {})
            srv_sha = (finfo.get("sha256") or "").lower()
            out = {
                "ok": True,
                "fileId": args.file_id,
                "name": finfo.get("name"),
                "serverSize": finfo.get("verifiedSize", finfo.get("size")),
                "serverSha256": srv_sha,
                "verifiedOnDisk": bool(finfo.get("verifiedOnDisk")),
            }
            if args.local:
                lsize, lsha = sha256_file(args.local)
                out["localSize"] = lsize
                out["localSha256"] = lsha
                out["matched"] = (lsha == srv_sha and lsize == out["serverSize"])
                if not out["matched"]:
                    out["ok"] = False
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(f"服务端实盘核验：{out['name']} ({fmt_size(out['serverSize'])}) SHA256={srv_sha}")
                if "matched" in out:
                    print(f"本地比对结果：{'一致 (MATCHED)' if out['matched'] else '不一致 (MISMATCH)'}")
            sys.exit(EXIT_OK if out["ok"] else EXIT_CHECKSUM)

        if args.cmd == "rename":
            _, _, data = client.request_json("PATCH", f"/api/v1/files/{urllib.parse.quote(args.file_id)}", body={"name": args.new_name})
            print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else f"已重命名：{data['file']['name']}")
            sys.exit(EXIT_OK)

        if args.cmd == "mv":
            _, _, dst_resp = client.request_json("POST", "/api/v1/folders", body={"path": args.target_dir, "ensure": True})
            dst_f = dst_resp.get("folder", dst_resp)
            _, _, data = client.request_json(
                "POST",
                "/api/v1/items/move",
                body={
                    "category": "drive",
                    "items": [{"type": "file", "id": args.file_id}],
                    "folderId": dst_f.get("id", "root"),
                    "conflictPolicy": args.conflict,
                },
            )
            print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else f"移动完成：{args.file_id} -> {dst_f.get('path', args.target_dir)}")
            sys.exit(EXIT_OK)

        if args.cmd == "share":
            is_pub = not args.private
            _, _, data = client.request_json("POST", f"/api/v1/files/{urllib.parse.quote(args.file_id)}/share", body={"isPublic": is_pub})
            finfo = data.get("file", {})
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                if is_pub:
                    print(f"已开启公开分享：shareUrl={finfo.get('shareUrl')} publicUrl={finfo.get('publicUrl')}")
                else:
                    print(f"已取消公开分享：{args.file_id}")
            sys.exit(EXIT_OK)

        if args.cmd == "cancel":
            _, _, data = client.request_json("DELETE", f"/api/v1/uploads/{urllib.parse.quote(args.upload_id)}")
            print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else f"已取消上传：{args.upload_id}")
            sys.exit(EXIT_OK)

        if args.cmd == "rm":
            _, _, data = client.request_json("DELETE", f"/api/v1/files/{urllib.parse.quote(args.file_id)}")
            print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else f"已删除文件：{args.file_id}")
            sys.exit(EXIT_OK)

    except CliError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": exc.message, "code": exc.code, "httpStatus": exc.http_status}, ensure_ascii=False))
        else:
            print(f"[ERROR] ({exc.code}) {exc.message}", file=sys.stderr)
        sys.exit(exc.exit_code)
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    main()

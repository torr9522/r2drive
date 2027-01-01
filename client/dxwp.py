#!/usr/bin/env python3
"""Official lightweight zero-dependency CLI client for dx-wp (/api/v1).

Works on Debian/Ubuntu/Linux VPS and Windows PowerShell using Python 3.9+ stdlib only.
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

CLI_VERSION = "2.1.0-rc.1"
IO_BUF_SIZE = 64 * 1024

EXIT_OK = 0
EXIT_ERR = 1
EXIT_CONFIG = 2
EXIT_AUTH = 3
EXIT_SPACE = 4
EXIT_NETWORK = 5
EXIT_CHECKSUM = 6
EXIT_CONFLICT = 7


class CliError(Exception):
    def __init__(self, message, exit_code=EXIT_ERR, code="ERROR", http_status=None):
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.code = code
        self.http_status = http_status


def fmt_size(num):
    val = float(num or 0)
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while val >= 1024 and idx < len(units) - 1:
        val /= 1024
        idx += 1
    return f"{int(val)} B" if idx == 0 else f"{val:.2f} {units[idx]}"


def parse_size(text):
    s = str(text or "").strip().upper()
    if not s:
        return 4 * 1024 * 1024
    mult = 1
    if s.endswith("G") or s.endswith("GB"):
        mult = 1024 ** 3
        s = s.rstrip("GB")
    elif s.endswith("M") or s.endswith("MB"):
        mult = 1024 ** 2
        s = s.rstrip("MB")
    elif s.endswith("K") or s.endswith("KB"):
        mult = 1024
        s = s.rstrip("KB")
    val = int(float(s) * mult)
    return max(256 * 1024, val)


def default_config_dir():
    home = pathlib.Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return pathlib.Path(xdg) / "dxwp"
    return home / ".config" / "dxwp"


def load_config(config_path=None, profile=None):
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

    url = (os.environ.get("DXWP_URL") or values.get("DXWP_URL") or values.get("SITE_URL") or "").strip().rstrip("/")
    api_key = (os.environ.get("DXWP_API_KEY") or values.get("DXWP_API_KEY") or "").strip()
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
    def __init__(self, base_url, api_key, timeout=60):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.parsed = urllib.parse.urlparse(self.base_url)
        self.ssl_ctx = ssl.create_default_context()

    def _headers(self, extra=None):
        h = {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": f"dxwp-cli/{CLI_VERSION}",
        }
        if extra:
            h.update(extra)
        return h

    def request_json(self, method, path, body=None, headers=None):
        url = self.base_url + path
        req_headers = self._headers(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw else {}
                return resp.status, dict(resp.headers.items()), parsed
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(raw)
            except Exception:
                err_obj = {"error": raw or f"HTTP {e.code}", "code": f"HTTP_{e.code}"}
            raise CliError(
                err_obj.get("error") or f"HTTP {e.code}",
                exit_code=map_http_exit(e.code),
                code=err_obj.get("code") or f"HTTP_{e.code}",
                http_status=e.code,
            ) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise CliError(f"网络请求失败：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e

    def head_offset(self, upload_id):
        url = f"{self.base_url}/api/v1/uploads/{urllib.parse.quote(upload_id)}"
        req = urllib.request.Request(url, headers=self._headers(), method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_ctx) as resp:
                return int(resp.headers.get("Upload-Offset") or "0")
        except urllib.error.HTTPError as e:
            raise CliError(f"查询续传偏移失败 (HTTP {e.code})", map_http_exit(e.code), f"HTTP_{e.code}", e.code) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise CliError(f"网络请求失败：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e

    def patch_chunk_stream(self, upload_id, file_path, offset, length):
        # Compute chunk SHA-256 first (streaming 64 KiB -> O(1) RAM)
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

        host = self.parsed.hostname
        port = self.parsed.port or (443 if self.parsed.scheme == "https" else 80)
        conn = (
            http.client.HTTPSConnection(host, port, timeout=self.timeout, context=self.ssl_ctx)
            if self.parsed.scheme == "https"
            else http.client.HTTPConnection(host, port, timeout=self.timeout)
        )
        req_path = f"{self.parsed.path.rstrip('/')}/api/v1/uploads/{urllib.parse.quote(upload_id)}"
        try:
            conn.putrequest("PATCH", req_path)
            conn.putheader("Authorization", f"Bearer {self.api_key}")
            conn.putheader("User-Agent", f"dxwp-cli/{CLI_VERSION}")
            conn.putheader("Content-Type", "application/offset+octet-stream")
            conn.putheader("Content-Length", str(length))
            conn.putheader("Upload-Offset", str(offset))
            conn.putheader("Upload-Checksum", f"sha256 {chunk_sha}")
            conn.endheaders()

            rem = length
            with open(file_path, "rb") as f:
                f.seek(offset)
                while rem > 0:
                    buf = f.read(min(IO_BUF_SIZE, rem))
                    if not buf:
                        break
                    conn.send(buf)
                    rem -= len(buf)

            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw else {}
            except Exception:
                parsed = {"error": raw}
            if resp.status >= 400:
                srv_off = resp.getheader("Upload-Offset")
                err = CliError(
                    parsed.get("error") or f"HTTP {resp.status}",
                    exit_code=map_http_exit(resp.status),
                    code=parsed.get("code") or f"HTTP_{resp.status}",
                    http_status=resp.status,
                )
                err.server_offset = int(srv_off) if srv_off and srv_off.isdigit() else None
                raise err
            return parsed.get("upload", {})
        except CliError:
            raise
        except (http.client.HTTPException, TimeoutError, OSError) as e:
            raise CliError(f"分片传输中断：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e
        finally:
            conn.close()

    def upload_single_multipart(self, file_path, remote_dir, conflict_policy, local_sha, filename):
        boundary = f"----dxwp{uuid.uuid4().hex}"
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        file_size = os.path.getsize(file_path)

        parts_head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="conflictPolicy"\r\n\r\n{conflict_policy}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode("utf-8")
        parts_tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        total_len = len(parts_head) + file_size + len(parts_tail)

        qs = urllib.parse.urlencode({"path": remote_dir, "sha256": local_sha})
        req_path = f"{self.parsed.path.rstrip('/')}/api/v1/upload?{qs}"
        host = self.parsed.hostname
        port = self.parsed.port or (443 if self.parsed.scheme == "https" else 80)
        conn = (
            http.client.HTTPSConnection(host, port, timeout=self.timeout, context=self.ssl_ctx)
            if self.parsed.scheme == "https"
            else http.client.HTTPConnection(host, port, timeout=self.timeout)
        )
        try:
            conn.putrequest("POST", req_path)
            conn.putheader("Authorization", f"Bearer {self.api_key}")
            conn.putheader("User-Agent", f"dxwp-cli/{CLI_VERSION}")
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
            raise CliError(f"上传连接异常：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e
        finally:
            conn.close()

    def download_file(self, file_id, dest_path):
        url = f"{self.base_url}/api/v1/files/{urllib.parse.quote(file_id)}/download"
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        h = hashlib.sha256()
        size = 0
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_ctx) as resp:
                tmp = dest_path + ".part"
                with open(tmp, "wb") as out:
                    while True:
                        buf = resp.read(IO_BUF_SIZE)
                        if not buf:
                            break
                        out.write(buf)
                        h.update(buf)
                        size += len(buf)
                os.replace(tmp, dest_path)
            return size, h.hexdigest()
        except urllib.error.HTTPError as e:
            raise CliError(f"下载失败 (HTTP {e.code})", map_http_exit(e.code), f"HTTP_{e.code}", e.code) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise CliError(f"下载网络中断：{e}", EXIT_NETWORK, "NETWORK_ERROR") from e


def upload_one_file(client, cfg_dir, file_path, remote_dir, conflict_policy, chunk_size, direct_threshold, max_retries, quiet_progress, stop_after_bytes=None):
    p = pathlib.Path(file_path).resolve()
    if not p.is_file():
        raise CliError(f"本地文件不存在：{file_path}", EXIT_CONFIG, "LOCAL_FILE_NOT_FOUND")

    t0 = time.monotonic()
    local_size, local_sha = sha256_file(p)
    filename = p.name
    st = p.stat()
    fp_raw = f"{p}|{local_size}|{int(st.st_mtime)}|{remote_dir}|{local_sha}"
    fingerprint = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:40]

    # Pre-check available capacity
    _, _, storage = client.request_json("GET", "/api/v1/storage")
    max_up = int(storage.get("maxUploadableBytes", 0))
    if local_size > max_up:
        raise CliError(
            f"空间不足：文件 {fmt_size(local_size)} 超出当前可上传容量 {fmt_size(max_up)}",
            EXIT_SPACE,
            "INSUFFICIENT_SPACE",
        )

    rstate = load_resume_state(cfg_dir)
    existing_entry = rstate.get(fingerprint)
    use_resumable = (local_size >= direct_threshold) or bool(existing_entry) or (stop_after_bytes is not None)

    retries = 0
    resumed = False
    file_rec = None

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
                break
            except CliError as exc:
                if exc.exit_code == EXIT_NETWORK and retries < max_retries:
                    retries += 1
                    time.sleep(min(15, 1.5 ** retries))
                    continue
                raise
    else:
        # Ensure / resume session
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

        bytes_sent_this_run = 0
        while offset < local_size:
            to_send = min(chunk_size, local_size - offset)
            if stop_after_bytes is not None and bytes_sent_this_run >= stop_after_bytes:
                raise CliError(f"已按测试参数在 {offset}/{local_size} 字节处中断", EXIT_NETWORK, "TEST_INTERRUPTED")
            try:
                up_info = client.patch_chunk_stream(upload_id, str(p), offset, to_send)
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
                if exc.http_status == 409 and getattr(exc, "server_offset", None) is not None:
                    offset = exc.server_offset
                    retries += 1
                    continue
                if exc.exit_code in (EXIT_NETWORK, EXIT_CHECKSUM) and retries < max_retries:
                    retries += 1
                    time.sleep(min(15, 1.5 ** retries))
                    try:
                        offset = client.head_offset(upload_id)
                    except CliError:
                        pass
                    continue
                raise

        if not quiet_progress and local_size > 0:
            print("", file=sys.stderr)

        # Complete & server-side SHA-256 verification (idempotent)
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

    elapsed = max(0.001, time.monotonic() - t0)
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
        "elapsedSec": round(elapsed, 3),
        "avgSpeedBytesPerSec": int(local_size / elapsed),
        "retries": retries,
        "resumed": resumed,
        "resumableMode": use_resumable,
    }


def main():
    parser = argparse.ArgumentParser(prog="dxwp", description="dx-wp 官方轻量命令行上传客户端")
    parser.add_argument("--config", help="指定凭据配置文件路径（默认 ~/.config/dxwp/config.env）")
    parser.add_argument("--profile", help="指定配置方案名（读取 ~/.config/dxwp/profiles/<name>.env）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果（适合 AI 自动化解析）")
    parser.add_argument("--timeout", type=int, default=60, help="单次请求超时秒数（默认 60）")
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
    p_up.add_argument("--chunk-size", default="4M", help="分片大小（默认 4M）")
    p_up.add_argument("--direct-threshold", default="4M", help="超过此大小自动走分片断点续传（默认 4M）")
    p_up.add_argument("--retries", type=int, default=5, help="网络错误重试次数（默认 5）")
    p_up.add_argument("--stop-after-bytes", type=int, default=None, help=argparse.SUPPRESS)

    p_res = sub.add_parser("resume", help="继续本地记录中未完成的断点续传任务")
    p_res.add_argument("--retries", type=int, default=5)

    p_dl = sub.add_parser("download", help="按文件 ID 下载并输出 SHA256")
    p_dl.add_argument("file_id", help="文件 ID")
    p_dl.add_argument("-o", "--output", help="本地保存路径（默认使用远程文件名）")

    p_ver = sub.add_parser("verify", help="触发服务端实盘重算 SHA256 并可选比对本地文件")
    p_ver.add_argument("file_id", help="文件 ID")
    p_ver.add_argument("--local", help="可选：本地源文件路径进行双端比对")

    p_rm = sub.add_parser("rm", help="按文件 ID 删除远程文件")
    p_rm.add_argument("file_id", help="文件 ID")

    args = parser.parse_args()
    try:
        base_url, api_key, cfg_dir = load_config(args.config, args.profile)
        client = DxwpClient(base_url, api_key, timeout=args.timeout)

        if args.cmd == "whoami":
            _, _, data = client.request_json("GET", "/api/v1/me")
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                st = data.get("storage", {})
                print(f"用户：{data.get('username')}（角色：{data.get('role')}，状态：{data.get('status')}）")
                print(f"已用：{fmt_size(st.get('usedBytes'))} / 配额：{'不限' if st.get('quotaBytes') is None else fmt_size(st.get('quotaBytes'))}")
            sys.exit(EXIT_OK)

        if args.cmd == "status":
            _, _, data = client.request_json("GET", "/api/v1/storage")
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                print(f"已用空间：{fmt_size(data.get('usedBytes'))}（进行中预留：{fmt_size(data.get('reservedBytes'))}）")
                print(f"用户配额：{'不限' if data.get('quotaBytes') is None else fmt_size(data.get('quotaBytes'))}")
                print(f"当前可上传上限：{fmt_size(data.get('maxUploadableBytes'))}")
            sys.exit(EXIT_OK)

        if args.cmd == "ls":
            qs = urllib.parse.urlencode({"path": args.path})
            _, _, data = client.request_json("GET", f"/api/v1/files?{qs}")
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                print(f"目录：{data.get('path')}")
                for d in data.get("folders", []):
                    print(f"  [DIR ] {d['name']}  (id={d['id']})")
                for f in data.get("files", []):
                    pub = "公开" if f.get("isPublic") else "私密"
                    print(f"  [FILE] {f['name']}  {fmt_size(f['size'])}  [{pub}]  id={f['id']}")
            sys.exit(EXIT_OK)

        if args.cmd == "mkdir":
            _, _, data = client.request_json("POST", "/api/v1/folders", body={"path": args.path, "ensure": True})
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                fd = data.get("folder", {})
                print(f"目录已就绪：{fd.get('path')} (id={fd.get('id')})")
            sys.exit(EXIT_OK)

        if args.cmd == "upload":
            chunk_sz = parse_size(args.chunk_size)
            direct_th = parse_size(args.direct_threshold)
            results = []
            for fp in args.files:
                res = upload_one_file(
                    client,
                    cfg_dir,
                    fp,
                    args.remote_dir,
                    args.conflict,
                    chunk_sz,
                    direct_th,
                    args.retries,
                    quiet_progress=args.json,
                    stop_after_bytes=args.stop_after_bytes,
                )
                results.append(res)
            if args.json:
                print(json.dumps({"ok": True, "results": results}, ensure_ascii=False, indent=2))
            else:
                for r in results:
                    if r.get("skipped"):
                        print(f"已跳过同名文件：{r['name']}")
                        continue
                    print("上传成功")
                    print(f"  网盘目标路径：{r['remotePath']}")
                    print(f"  文件 ID：{r['fileId']}")
                    print(f"  文件名：{r['name']}")
                    print(f"  源文件大小：{r['localSize']} B（{fmt_size(r['localSize'])}）")
                    print(f"  服务端大小：{r['remoteSize']} B")
                    print(f"  本地 SHA256：{r['localSha256']}")
                    print(f"  服务端 SHA256：{r['serverSha256']}")
                    print(f"  校验状态：{'一致 (VERIFIED)' if r['verified'] else '不一致'}")
                    print(f"  访问权限：{'公开' if r['isPublic'] else '默认私密'}")
                    print(f"  耗时：{r['elapsedSec']} s | 平均速度：{fmt_size(r['avgSpeedBytesPerSec'])}/s | 重试：{r['retries']} | 续传：{'是' if r['resumed'] else '否'}")
            sys.exit(EXIT_OK)

        if args.cmd == "resume":
            rstate = load_resume_state(cfg_dir)
            if not rstate:
                out = {"ok": True, "resumed": []}
                print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else "当前没有待续传的任务。")
                sys.exit(EXIT_OK)
            results = []
            for fp_key, entry in list(rstate.items()):
                res = upload_one_file(
                    client,
                    cfg_dir,
                    entry["filePath"],
                    entry["remoteDir"],
                    entry.get("conflictPolicy", "rename"),
                    int(entry.get("chunkSize", 4 * 1024 * 1024)),
                    0,
                    args.retries,
                    quiet_progress=args.json,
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

        if args.cmd == "rm":
            _, _, data = client.request_json("DELETE", f"/api/v1/files/{urllib.parse.quote(args.file_id)}")
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                print(f"已删除文件：{args.file_id}")
            sys.exit(EXIT_OK)

    except CliError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": exc.message, "code": exc.code, "httpStatus": exc.http_status}, ensure_ascii=False))
        else:
            print(f"[ERROR] ({exc.code}) {exc.message}", file=sys.stderr)
        sys.exit(exc.exit_code)


if __name__ == "__main__":
    main()

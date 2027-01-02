import hashlib
import os
import re
import time

from dxwp.config import DOWNLOAD_CHUNK_SIZE, MAX_NAME
from dxwp.errors import HttpError


def parse_range_header(header, total_size):
    header = (header or "").strip()
    if not header.startswith("bytes="):
        return None
    spec = header[6:].strip()
    if not spec or "," in spec or "-" not in spec:
        raise HttpError(416, "请求范围无效", headers={"Content-Range": f"bytes */{total_size}"})
    start_s, end_s = spec.split("-", 1)
    if total_size <= 0:
        raise HttpError(416, "请求范围无效", headers={"Content-Range": "bytes */0"})
    try:
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0:
                raise ValueError
            length = min(suffix, total_size)
            return total_size - length, total_size - 1
        start = int(start_s)
        end = total_size - 1 if end_s == "" else min(int(end_s), total_size - 1)
    except ValueError as err:
        raise HttpError(416, "请求范围无效", headers={"Content-Range": f"bytes */{total_size}"}) from err
    if start < 0 or start >= total_size or end < start:
        raise HttpError(416, "请求范围无效", headers={"Content-Range": f"bytes */{total_size}"})
    return start, end


def parse_download_limit(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HttpError(400, "流量限制格式错误")
    try:
        limit = int(value)
    except (TypeError, ValueError) as err:
        raise HttpError(400, "流量限制必须是非负整数") from err
    if limit < 0 or limit > 10**18:
        raise HttpError(400, "流量限制超出允许范围")
    return limit


def clean_name(value, label, min_len, max_len=MAX_NAME):
    if value is not None and not isinstance(value, str):
        raise HttpError(400, f"{label}格式错误")
    name = (value or "").strip()
    if len(name) < min_len or len(name) > max_len:
        raise HttpError(400, f"{label}长度应在 {min_len}-{max_len} 字符之间")
    if name in (".", "..") or re.search(r'[\\/\x00-\x1f]', name):
        raise HttpError(400, f"{label}包含不允许的字符")
    return name


def safe_name(value):
    return clean_name(os.path.basename((value or "").replace("\\", "/")), "文件名", 1, MAX_NAME)


def valid_image_signature(path_or_head, ext):
    if isinstance(path_or_head, (bytes, bytearray)):
        head = bytes(path_or_head[:16])
    else:
        with open(path_or_head, "rb") as f:
            head = f.read(16)
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def copy_upload(item, dest_path, chunk_size=DOWNLOAD_CHUNK_SIZE):
    src = item.file_object if hasattr(item, "file_object") else item
    if hasattr(src, "seek"):
        src.seek(0)
    size = 0
    h = hashlib.sha256()
    with open(dest_path, "wb") as out:
        while True:
            chunk = src.read(chunk_size)
            if not chunk:
                break
            out.write(chunk)
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()


def sha256_file_stream(path, chunk_size=DOWNLOAD_CHUNK_SIZE):
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()


def remove_file(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


SHARE_SVG_BRAND = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M4 9.5a2 2 0 0 1 2-2h3.6l1.7 2H18a2 2 0 0 1 2 2v6.5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-8.5z"/>'
    '<path d="M9 14.5h6"/></svg>'
)
SHARE_SVG_DOWNLOAD = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
    '<polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg>'
)
SHARE_SVG_FOLDER = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>'
)
SHARE_SVG_BACK = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>'
)
SHARE_SVG_CHEVRON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="m9 18 6-6-6-6"/></svg>'
)
SHARE_SVG_ALERT = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></svg>'
)


def describe_file_type(name, content_type):
    ext = os.path.splitext(name or "")[1].lower()
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    ext_map = {
        ".txt": ("文本文档", "text"),
        ".md": ("Markdown 文档", "text"),
        ".log": ("日志文件", "text"),
        ".json": ("JSON 数据", "text"),
        ".csv": ("CSV 表格", "text"),
        ".xml": ("XML 文档", "text"),
        ".pdf": ("PDF 文档", "pdf"),
        ".zip": ("ZIP 压缩包", "archive"),
        ".rar": ("RAR 压缩包", "archive"),
        ".7z": ("7Z 压缩包", "archive"),
        ".tar": ("TAR 归档", "archive"),
        ".gz": ("GZ 压缩包", "archive"),
        ".apk": ("Android 安装包", "apk"),
        ".exe": ("Windows 可执行程序", "exe"),
        ".msi": ("Windows 安装包", "exe"),
        ".dmg": ("macOS 映像", "exe"),
        ".deb": ("Debian 安装包", "exe"),
        ".iso": ("磁盘映像", "disc"),
        ".wim": ("Windows 映像", "disc"),
        ".img": ("磁盘映像", "disc"),
        ".jpg": ("JPEG 图片", "image"),
        ".jpeg": ("JPEG 图片", "image"),
        ".png": ("PNG 图片", "image"),
        ".webp": ("WEBP 图片", "image"),
        ".gif": ("GIF 图片", "image"),
        ".mp4": ("MP4 视频", "video"),
        ".mkv": ("MKV 视频", "video"),
        ".mov": ("MOV 视频", "video"),
        ".webm": ("WebM 视频", "video"),
        ".mp3": ("MP3 音频", "audio"),
        ".wav": ("WAV 音频", "audio"),
        ".flac": ("FLAC 音频", "audio"),
    }
    if ext in ext_map:
        return ext_map[ext]
    if ct == "text/plain":
        return ("文本文档", "text")
    if ct == "application/pdf":
        return ("PDF 文档", "pdf")
    if ct == "application/zip":
        return ("ZIP 压缩包", "archive")
    if ct.startswith("image/"):
        return ("图片文件", "image")
    if ct.startswith("video/"):
        return ("视频文件", "video")
    if ct.startswith("audio/"):
        return ("音频文件", "audio")
    if ct.startswith("text/"):
        return ("文本文件", "text")
    return ("普通文件", "file")


def share_icon_svg(kind):
    paths = {
        "text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
        "pdf": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M9 15h6"/><path d="M9 11h3"/>',
        "archive": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 12h.01"/><path d="M10 16h.01"/><path d="M10 8h.01"/>',
        "apk": '<rect width="14" height="20" x="5" y="2" rx="2" ry="2"/><path d="M12 18h.01"/>',
        "exe": '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
        "disc": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
        "image": '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',
        "video": '<rect width="18" height="14" x="3" y="5" rx="2"/><polygon points="10 9 15 12 10 15 10 9" fill="currentColor" stroke="none"/>',
        "audio": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
        "file": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
    }
    inner = paths.get(kind, paths["file"])
    return f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>'


SHARE_BASE_CSS = """
*{box-sizing:border-box}
:root{--accent:#2563eb;--accent-hover:#1d4ed8;--accent-soft:#eff6ff;--bg:#f8fafc;--surface:#fff;--soft:#f1f5f9;--text:#18181b;--sub:#475569;--muted:#64748b;--border:#e2e8f0;--danger:#dc2626;--danger-soft:#fef2f2;font-family:Inter,"Noto Sans SC",system-ui,-apple-system,sans-serif;color:var(--text);background:var(--bg)}
html,body{margin:0;padding:0;background:var(--bg)}
body{min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:max(16px,env(safe-area-inset-top)) 16px max(16px,env(safe-area-inset-bottom))}
main{width:min(540px,100%);background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:24px;box-shadow:0 8px 30px rgba(15,23,42,.06)}
.share-top{display:flex;align-items:center;justify-content:space-between;gap:12px;padding-bottom:16px;margin-bottom:20px;border-bottom:1px solid #f1f5f9}
.share-brand{display:inline-flex;align-items:center;gap:9px;font-weight:800;font-size:15px;color:var(--text);letter-spacing:-.02em}
.share-mark{width:30px;height:30px;border-radius:8px;background:var(--accent);color:#fff;display:grid;place-items:center;flex:none}
.share-mark svg{width:18px;height:18px;display:block}
.share-badge{font-size:11px;font-weight:700;color:var(--accent);background:var(--accent-soft);border:1px solid #bfdbfe;padding:3px 9px;border-radius:99px}
.ico{width:46px;height:46px;border-radius:11px;display:grid;place-items:center;flex:none}
.ico svg{width:24px;height:24px;display:block}
.ico-sm{width:34px;height:34px;border-radius:8px}
.ico-sm svg{width:18px;height:18px}
.ico-folder{background:#eff6ff;color:#2563eb}.ico-archive{background:#fffbeb;color:#d97706}.ico-pdf{background:#fef2f2;color:#dc2626}.ico-text{background:#f1f5f9;color:#475569}.ico-apk{background:#ecfdf5;color:#059669}.ico-exe{background:#eef2ff;color:#4f46e5}.ico-disc{background:#f5f3ff;color:#7c3aed}.ico-image{background:#f0f9ff;color:#0284c7}.ico-video{background:#faf5ff;color:#9333ea}.ico-audio{background:#f0fdfa;color:#0d9488}.ico-file{background:#f1f5f9;color:#475569}.ico-error{background:var(--danger-soft);color:var(--danger)}
"""

def format_size(size):
    size = int(size or 0)
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    value = float(size)
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    return f"{value:.2f} {unit}" if unit in ("TB", "PB") else (f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B")


def format_time(timestamp):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(timestamp or 0)))

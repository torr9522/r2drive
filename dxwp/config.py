import os
import urllib.parse


def env_int(name, default, minimum=0):
    try:
        return max(minimum, int(os.environ.get(name, str(default))))
    except (ValueError, TypeError):
        return default


def env_float(name, default, minimum=0.0, maximum=1.0):
    try:
        val = float(os.environ.get(name, str(default)))
        return min(maximum, max(minimum, val))
    except (ValueError, TypeError):
        return default


APP_VERSION = "v2.1.0-rc.3"
SOURCE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_DIR = os.environ.get("R2_DRIVE_DATA", "/opt/r2-drive/data")
DB_PATH = os.path.join(BASE_DIR, "drive.sqlite3")
STORAGE_DIR = os.path.join(BASE_DIR, "storage")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
SITE_NAME = os.environ.get("R2_DRIVE_SITE_NAME", "dx-wp")

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#2563eb"/>'
    '<path d="M7 11.5a2 2 0 0 1 2-2h4.2l1.8 2H23a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-10z" fill="none" stroke="#fff" stroke-width="2.1" stroke-linejoin="round"/>'
    '<path d="M12 17.5h8" stroke="#fff" stroke-width="2.1" stroke-linecap="round"/>'
    '</svg>'
)
FAVICON_DATA_URI = "data:image/svg+xml," + urllib.parse.quote(FAVICON_SVG, safe="")

COOKIE_NAME = "r2_drive_session"
CSRF_COOKIE_NAME = "dx_csrf"
SESSION_SECONDS = 30 * 86400
MAX_NAME = 180
MAX_UPLOAD_BYTES = env_int("R2_DRIVE_MAX_UPLOAD_BYTES", 10 * 1024**3, 1024)
MAX_JSON_BYTES = 1024 * 1024
DOWNLOAD_CHUNK_SIZE = env_int("R2_DRIVE_IO_CHUNK_BYTES", 256 * 1024, 8 * 1024)
DEFAULT_RESUMABLE_CHUNK_SIZE = env_int("R2_DRIVE_RESUMABLE_CHUNK_BYTES", 8 * 1024 * 1024, 256 * 1024)
MAX_RESUMABLE_CHUNK_SIZE = env_int("R2_DRIVE_MAX_CHUNK_BYTES", 16 * 1024 * 1024, 1024 * 1024)
UPLOAD_SESSION_TTL_SECONDS = env_int("R2_DRIVE_UPLOAD_TTL_SEC", 24 * 3600, 60)

# Low-resource protection defaults tailored for 1 vCPU / 1 GB RAM / 15 GB disk VPS
MAX_HTTP_WORKERS = env_int("R2_DRIVE_MAX_WORKERS", 16, 4)
SOCKET_TIMEOUT_SECONDS = env_int("R2_DRIVE_SOCKET_TIMEOUT_SEC", 60, 10)
MAX_CONCURRENT_UPLOADS = env_int("R2_DRIVE_MAX_CONCURRENT_UPLOADS", 2, 1)
MIN_FREE_DISK_BYTES = env_int("R2_DRIVE_MIN_FREE_BYTES", 512 * 1024 * 1024, 0)
MIN_FREE_DISK_RATIO = env_float("R2_DRIVE_MIN_FREE_RATIO", 0.05, 0.0, 0.5)

IMAGE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

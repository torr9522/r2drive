import contextlib
import fcntl
import os
import sqlite3

from dxwp.config import BASE_DIR, DB_PATH, STORAGE_DIR, UPLOADS_DIR
from dxwp.security import now


SCHEMA_VERSION = 7


@contextlib.contextmanager
def write_guard(base_dir=None):
    target_dir = base_dir or BASE_DIR
    os.makedirs(target_dir, exist_ok=True)
    lock_path = os.path.join(target_dir, ".dxwp-write.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def db(db_path=None):
    conn = sqlite3.connect(db_path or DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-4000")
    return conn


def ensure_column(conn, table, column, definition):
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        return True
    return False


def initialize_sort_orders(conn, table):
    if table == "folders":
        groups = conn.execute("SELECT DISTINCT user_id, folder_category, parent_id FROM folders").fetchall()
        for group in groups:
            rows = conn.execute(
                "SELECT id FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ? ORDER BY LOWER(name) ASC, created_at ASC, id ASC",
                (group["user_id"], group["folder_category"], group["parent_id"]),
            ).fetchall()
            for index, row in enumerate(rows, start=0):
                conn.execute("UPDATE folders SET sort_order = ? WHERE id = ?", (index, row["id"]))
    else:
        groups = conn.execute("SELECT DISTINCT user_id, file_category, folder_id FROM files").fetchall()
        for group in groups:
            rows = conn.execute(
                "SELECT id FROM files WHERE user_id = ? AND file_category = ? AND folder_id = ? ORDER BY updated_at DESC, created_at DESC, id ASC",
                (group["user_id"], group["file_category"], group["folder_id"]),
            ).fetchall()
            for index, row in enumerate(rows, start=0):
                conn.execute("UPDATE files SET sort_order = ? WHERE id = ?", (index, row["id"]))


def next_sort_order(conn, table, user_id, category, parent_id):
    if table == "folders":
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) AS m FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ?",
            (user_id, category, parent_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) AS m FROM files WHERE user_id = ? AND file_category = ? AND folder_id = ?",
            (user_id, category, parent_id),
        ).fetchone()
    return int(row["m"]) + 1


def compact_sort_orders(conn, table, user_id, category, parent_id):
    if table == "folders":
        rows = conn.execute(
            "SELECT id FROM folders WHERE user_id = ? AND folder_category = ? AND parent_id = ? ORDER BY sort_order ASC, LOWER(name) ASC, id ASC",
            (user_id, category, parent_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id FROM files WHERE user_id = ? AND file_category = ? AND folder_id = ? ORDER BY sort_order ASC, updated_at DESC, id ASC",
            (user_id, category, parent_id),
        ).fetchall()
    for index, row in enumerate(rows, start=0):
        conn.execute(f"UPDATE {table} SET sort_order = ? WHERE id = ?", (index, row["id"]))


def _mig_1_core_tables(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY,
          username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          salt TEXT NOT NULL,
          role TEXT NOT NULL DEFAULT 'admin',
          disabled INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          token_hash TEXT NOT NULL UNIQUE,
          csrf_token TEXT,
          expires_at INTEGER NOT NULL,
          created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS folders (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          parent_id TEXT NOT NULL DEFAULT 'root',
          name TEXT NOT NULL,
          share_token TEXT UNIQUE,
          folder_category TEXT NOT NULL DEFAULT 'drive',
          sort_order INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_user_parent ON folders(user_id, parent_id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          folder_id TEXT NOT NULL DEFAULT 'root',
          name TEXT NOT NULL,
          storage_path TEXT NOT NULL,
          size INTEGER NOT NULL,
          content_type TEXT NOT NULL,
          download_count INTEGER NOT NULL DEFAULT 0,
          download_bytes INTEGER NOT NULL DEFAULT 0,
          download_limit_bytes INTEGER DEFAULT NULL,
          is_public INTEGER NOT NULL DEFAULT 0,
          share_token TEXT UNIQUE,
          file_category TEXT NOT NULL DEFAULT 'drive',
          sort_order INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_user_folder ON files(user_id, folder_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_share ON files(share_token)")


def _mig_2_category_stats_and_sort_order(conn):
    ensure_column(conn, "folders", "share_token", "TEXT")
    ensure_column(conn, "folders", "folder_category", "TEXT NOT NULL DEFAULT 'drive'")
    ensure_column(conn, "files", "download_count", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "files", "download_bytes", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(conn, "files", "download_limit_bytes", "INTEGER DEFAULT NULL")
    ensure_column(conn, "files", "file_category", "TEXT NOT NULL DEFAULT 'drive'")
    folders_need_order = ensure_column(conn, "folders", "sort_order", "INTEGER NOT NULL DEFAULT 0")
    files_need_order = ensure_column(conn, "files", "sort_order", "INTEGER NOT NULL DEFAULT 0")
    if folders_need_order:
        initialize_sort_orders(conn, "folders")
    if files_need_order:
        initialize_sort_orders(conn, "files")


def _mig_3_session_csrf_token(conn):
    ensure_column(conn, "sessions", "csrf_token", "TEXT")


def _mig_4_lookup_and_sort_indexes(conn):
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_folders_share ON folders(share_token) WHERE share_token IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_user_category ON folders(user_id, folder_category, parent_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_user_category ON files(user_id, file_category, updated_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_sort ON folders(user_id, folder_category, parent_id, sort_order)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_sort ON files(user_id, file_category, folder_id, sort_order)")



def _mig_5_multiuser_keys_privacy_and_uploads(conn):
    ensure_column(conn, "users", "note", "TEXT NOT NULL DEFAULT ''")
    ensure_column(conn, "users", "quota_bytes", "INTEGER DEFAULT NULL")
    ensure_column(conn, "users", "expires_at", "INTEGER DEFAULT NULL")
    ensure_column(conn, "users", "api_key_hash", "TEXT DEFAULT NULL")
    ensure_column(conn, "users", "api_key_prefix", "TEXT DEFAULT NULL")
    ensure_column(conn, "users", "key_version", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(conn, "users", "last_used_at", "INTEGER DEFAULT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_api_key_hash ON users(api_key_hash) WHERE api_key_hash IS NOT NULL")

    ensure_column(conn, "sessions", "key_version", "INTEGER NOT NULL DEFAULT 1")

    added_folder_public = ensure_column(conn, "folders", "is_public", "INTEGER NOT NULL DEFAULT 0")
    if added_folder_public:
        conn.execute(
            "UPDATE folders SET is_public = 1 WHERE folder_category = 'drive' AND share_token IS NOT NULL AND share_token != ''"
        )

    ensure_column(conn, "files", "sha256", "TEXT DEFAULT NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS upload_sessions (
          id TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          category TEXT NOT NULL DEFAULT 'drive',
          folder_id TEXT NOT NULL DEFAULT 'root',
          name TEXT NOT NULL,
          content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
          total_size INTEGER NOT NULL,
          chunk_size INTEGER NOT NULL,
          received_bytes INTEGER NOT NULL DEFAULT 0,
          conflict_policy TEXT NOT NULL DEFAULT 'rename',
          expected_sha256 TEXT DEFAULT NULL,
          client_fingerprint TEXT DEFAULT NULL,
          temp_path TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active',
          committed_file_id TEXT DEFAULT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_upload_sessions_user_status ON upload_sessions(user_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_upload_sessions_status_exp ON upload_sessions(status, expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_upload_sessions_fp ON upload_sessions(user_id, client_fingerprint, status)")


def _mig_6_encrypted_viewable_keys(conn):
    ensure_column(conn, "users", "api_key_encrypted", "TEXT DEFAULT NULL")
    ensure_column(conn, "users", "api_key_key_id", "TEXT DEFAULT NULL")


def _mig_7_app_settings(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL,
          updated_at INTEGER NOT NULL
        )
        """
    )


SCHEMA_MIGRATIONS = [
    (1, "initial_core_tables", _mig_1_core_tables),
    (2, "add_category_stats_and_sort_order_columns", _mig_2_category_stats_and_sort_order),
    (3, "add_session_csrf_token_column", _mig_3_session_csrf_token),
    (4, "ensure_lookup_and_sort_indexes", _mig_4_lookup_and_sort_indexes),
    (5, "multiuser_keys_privacy_and_upload_sessions", _mig_5_multiuser_keys_privacy_and_uploads),
    (6, "encrypted_viewable_user_api_keys", _mig_6_encrypted_viewable_keys),
    (7, "app_settings_storage_limits", _mig_7_app_settings),
]


def init_db(base_dir=None, db_path=None, storage_dir=None, uploads_dir=None):
    bdir = base_dir or BASE_DIR
    sdir = storage_dir or (os.path.join(bdir, "storage") if base_dir else STORAGE_DIR)
    udir = uploads_dir or (os.path.join(bdir, "uploads") if base_dir else UPLOADS_DIR)
    dpath = db_path or (os.path.join(bdir, "drive.sqlite3") if base_dir else DB_PATH)
    os.makedirs(bdir, exist_ok=True)
    os.makedirs(sdir, exist_ok=True)
    os.makedirs(udir, exist_ok=True)
    with db(dpath) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
              version INTEGER PRIMARY KEY,
              name TEXT NOT NULL,
              applied_at INTEGER NOT NULL
            )
            """
        )
        applied = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        for version, name, migrate_fn in SCHEMA_MIGRATIONS:
            if version in applied:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                migrate_fn(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, name, now()),
                )
                conn.execute(f"PRAGMA user_version = {int(version)}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        current_uv = conn.execute("PRAGMA user_version").fetchone()[0]
        if current_uv < SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")

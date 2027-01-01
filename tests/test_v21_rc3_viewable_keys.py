import hashlib
import http.cookiejar
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PY = REPO_ROOT / "app.py"
CLI_PY = REPO_ROOT / "client" / "dxwp.py"
BACKUP_PY = REPO_ROOT / "tools" / "dxwp_backup.py"
AUDIT_PY = REPO_ROOT / "tools" / "dxwp_audit.py"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(data_dir, port, extra_env=None):
    env = os.environ.copy()
    env.update({
        "R2_DRIVE_DATA": str(data_dir),
        "R2_DRIVE_HOST": "127.0.0.1",
        "R2_DRIVE_PORT": str(port),
        "R2_DRIVE_MIN_FREE_BYTES": str(16 * 1024 * 1024),
        "R2_DRIVE_MIN_FREE_RATIO": "0.0",
    })
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, str(APP_PY)],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited early: {proc.stderr.read().decode(errors='replace')}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.08)
    proc.terminate()
    raise RuntimeError(f"Server failed to start on {port}")


def stop_server(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    for st in (proc.stdout, proc.stderr):
        try:
            if st:
                st.close()
        except Exception:
            pass


class HttpClient:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))

    def csrf(self):
        for c in self.cj:
            if c.name == "dx_csrf":
                return urllib.parse.unquote(c.value)
        return ""

    def req(self, method, path, body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
            if isinstance(body, (dict, list)):
                hdrs.setdefault("Content-Type", "application/json")
        if method not in ("GET", "HEAD"):
            tok = self.csrf()
            if tok and "X-CSRF-Token" not in hdrs:
                hdrs["X-CSRF-Token"] = tok
            hdrs.setdefault("Origin", self.base_url)
        url = path if path.startswith("http") else self.base_url + path
        r = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(r, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, dict(resp.headers.items()), json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return e.code, dict(e.headers.items()), parsed


class DxwpV21Rc3ViewableKeysTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dxwp-rc3-test-"))
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc = start_server(self.data_dir, self.port)

        self.admin = HttpClient(self.base_url)
        st, _, _ = self.admin.req("POST", "/api/initialize", {"username": "rc3admin", "password": "AdminPass!123456"})
        self.assertEqual(st, 200)

    def tearDown(self):
        stop_server(self.proc)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_viewable_key_aead_permissions_restart_legacy_backfill_and_backup_restore(self):
        # 1. Create ordinary user -> master key auto-created with 0600 perms in 0700 secrets dir
        st, hdrs, cu = self.admin.req("POST", "/api/admin/users", {"username": "vk-user", "note": "viewable key test"})
        self.assertEqual(st, 201)
        uid = cu["user"]["id"]
        raw_key = cu["apiKey"]
        self.assertTrue(cu["user"]["canViewKey"])
        self.assertEqual(cu["user"]["keyDecryptState"], "available")

        mk_file = self.data_dir / "secrets" / "master.key"
        self.assertTrue(mk_file.is_file())
        self.assertEqual(mk_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(mk_file.parent.stat().st_mode & 0o777, 0o700)

        # 2. User list NEVER exposes plaintext apiKey!
        st, _, ulist = self.admin.req("GET", "/api/admin/users")
        self.assertEqual(st, 200)
        self.assertNotIn(raw_key, json.dumps(ulist))
        self.assertEqual(ulist["masterKeyStatus"], "ok")

        # 3. Admin reads key on demand -> no-store header, exact key + configText, DOES NOT touch sessions/uploads!
        u_cli = HttpClient(self.base_url)
        self.assertEqual(u_cli.req("POST", "/api/login/key", {"apiKey": raw_key})[0], 200)
        # Start an active upload session for vk-user to prove reading key never disrupts uploads
        st, _, up = u_cli.req("POST", "/api/drive/uploads", {"name": "inflight.bin", "folderId": "root", "totalSize": 1024})
        self.assertEqual(st, 201)

        st, khdrs, kdata = self.admin.req("GET", f"/api/admin/users/{uid}/key")
        self.assertEqual(st, 200)
        self.assertIn("no-store", khdrs.get("Cache-Control", "").lower())
        self.assertEqual(kdata["apiKey"], raw_key)
        self.assertIn(f"DXWP_URL={self.base_url}", kdata["configText"])
        self.assertIn(f"DXWP_API_KEY={raw_key}", kdata["configText"])

        # User session & active upload remain 100% undisturbed!
        self.assertEqual(u_cli.req("GET", "/api/me")[0], 200)
        self.assertEqual(u_cli.req("GET", f"/api/drive/uploads/{up['upload']['uploadId']}")[0], 200)
        self.assertEqual(u_cli.req("DELETE", f"/api/drive/uploads/{up['upload']['uploadId']}")[0], 200)

        # 4. Ordinary user is strictly forbidden from /api/admin/users/<id>/key and /backfill-key!
        self.assertEqual(u_cli.req("GET", f"/api/admin/users/{uid}/key")[0], 403)
        self.assertEqual(u_cli.req("POST", f"/api/admin/users/{uid}/backfill-key", {"apiKey": raw_key})[0], 403)

        # 5. Server restart -> admin can still view/copy exact same key!
        stop_server(self.proc)
        self.proc = start_server(self.data_dir, self.port)
        st, _, kdata2 = self.admin.req("GET", f"/api/admin/users/{uid}/key")
        self.assertEqual(st, 200)
        self.assertEqual(kdata2["apiKey"], raw_key)

        # 6. Simulate legacy hash-only user (clear api_key_encrypted directly in DB)
        conn = sqlite3.connect(str(self.data_dir / "drive.sqlite3"))
        conn.execute("UPDATE users SET api_key_encrypted = NULL, api_key_key_id = NULL WHERE id = ?", (uid,))
        conn.commit()
        conn.close()

        # Legacy user STILL authenticates via SHA-256 hash!
        anon = HttpClient(self.base_url)
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {raw_key}"})[0], 200)
        # Admin view returns 409 LEGACY_KEY_NOT_VIEWABLE
        st, _, err_leg = self.admin.req("GET", f"/api/admin/users/{uid}/key")
        self.assertEqual(st, 409)
        self.assertEqual(err_leg["code"], "LEGACY_KEY_NOT_VIEWABLE")
        # Backfill with wrong key rejected 400
        self.assertEqual(self.admin.req("POST", f"/api/admin/users/{uid}/backfill-key", {"apiKey": "dxwp_sk_wrong_key_00000000000000000000"})[0], 400)
        # Backfill with exact matching key succeeds WITHOUT changing hash/sessions!
        st, _, bf = self.admin.req("POST", f"/api/admin/users/{uid}/backfill-key", {"apiKey": raw_key})
        self.assertEqual(st, 200)
        self.assertTrue(bf["user"]["canViewKey"])
        self.assertEqual(self.admin.req("GET", f"/api/admin/users/{uid}/key")[2]["apiKey"], raw_key)
        self.assertEqual(u_cli.req("GET", "/api/me")[0], 200)

        # 7. Backup separation + export-master-key + restore WITH & WITHOUT master key!
        bk_dir = self.tmp / "bk"
        bk_dir.mkdir()
        bk_tar = bk_dir / "data.tar.gz"
        mk_export = bk_dir / "master.key.bak"

        r_bk = subprocess.run([sys.executable, str(BACKUP_PY), "backup", "--data-dir", str(self.data_dir), "--output", str(bk_tar)], capture_output=True, text=True)
        self.assertEqual(r_bk.returncode, 0, r_bk.stderr)
        with tarfile.open(bk_tar, "r:gz") as tf:
            self.assertFalse(any("master.key" in n or "secrets/" in n for n in tf.getnames()))

        r_mk = subprocess.run([sys.executable, str(BACKUP_PY), "export-master-key", "--data-dir", str(self.data_dir), "--output", str(mk_export)], capture_output=True, text=True)
        self.assertEqual(r_mk.returncode, 0, r_mk.stderr)
        self.assertEqual(mk_export.stat().st_mode & 0o777, 0o600)

        # 7a. Restore WITHOUT master key -> API hash auth STILL WORKS, admin view returns 503 MASTER_KEY_MISSING,
        #     AND system MUST NOT silently generate a new master key!
        r_dir_nomk = self.tmp / "restore_nomk"
        r_dir_nomk.mkdir()
        r1 = subprocess.run([sys.executable, str(BACKUP_PY), "restore", "--backup", str(bk_tar), "--target-dir", str(r_dir_nomk)], capture_output=True, text=True)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertFalse(json.loads(r1.stdout)["masterKeyRestored"])

        p2 = free_port()
        srv2 = start_server(r_dir_nomk, p2)
        try:
            b2 = f"http://127.0.0.1:{p2}"
            c2 = HttpClient(b2)
            # Ordinary API Bearer auth STILL works without master key!
            self.assertEqual(c2.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {raw_key}"})[0], 200)
            # Admin login works; /key returns 503 MASTER_KEY_MISSING; creating new user refuses 503 (never overwrites!)
            self.assertEqual(c2.req("POST", "/api/login", {"username": "rc3admin", "password": "AdminPass!123456"})[0], 200)
            st_k, _, body_k = c2.req("GET", f"/api/admin/users/{uid}/key")
            self.assertEqual(st_k, 503)
            self.assertEqual(body_k["code"], "MASTER_KEY_MISSING")
            st_new, _, body_new = c2.req("POST", "/api/admin/users", {"username": "blocked-user"})
            self.assertEqual(st_new, 503)
            self.assertEqual(body_new["code"], "MASTER_KEY_MISSING")
            self.assertFalse((r_dir_nomk / "secrets" / "master.key").exists())
        finally:
            stop_server(srv2)

        # 7b. Restore WITH --master-key-file -> admin view returns exact key & dxwp_audit reports 0 issues!
        r_dir_mk = self.tmp / "restore_with_mk"
        r_dir_mk.mkdir()
        r2 = subprocess.run([sys.executable, str(BACKUP_PY), "restore", "--backup", str(bk_tar), "--target-dir", str(r_dir_mk), "--master-key-file", str(mk_export)], capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        r2_json = json.loads(r2.stdout)
        self.assertTrue(r2_json["masterKeyRestored"])
        self.assertEqual(r2_json["verifiedEncryptedKeys"], 1)

        r_aud = subprocess.run([sys.executable, str(AUDIT_PY), "--data-dir", str(r_dir_mk), "--json"], capture_output=True, text=True)
        self.assertEqual(r_aud.returncode, 0, r_aud.stdout + r_aud.stderr)
        aud = json.loads(r_aud.stdout)
        self.assertEqual(aud["totalIssues"], 0)
        self.assertEqual(aud["masterKey"]["status"], "ok")
        self.assertEqual(aud["masterKey"]["viewableKeyUsers"], 1)

        p3 = free_port()
        srv3 = start_server(r_dir_mk, p3)
        try:
            c3 = HttpClient(f"http://127.0.0.1:{p3}")
            self.assertEqual(c3.req("POST", "/api/login", {"username": "rc3admin", "password": "AdminPass!123456"})[0], 200)
            st3, _, k3 = c3.req("GET", f"/api/admin/users/{uid}/key")
            self.assertEqual(st3, 200)
            self.assertEqual(k3["apiKey"], raw_key)
        finally:
            stop_server(srv3)



    def test_spa_deep_links_and_admin_single_user_endpoint(self):
        adm = self.admin
        st, _, cr = adm.req("POST", "/api/admin/users", {"username": "nav-user", "note": "nav test"})
        self.assertEqual(st, 201)
        uid = cr["user"]["id"]

        # GET /api/admin/users/<id> returns metadata WITHOUT plaintext apiKey
        st, _, single = adm.req("GET", f"/api/admin/users/{uid}")
        self.assertEqual(st, 200)
        self.assertEqual(single["user"]["username"], "nav-user")
        self.assertNotIn("apiKey", single)
        self.assertNotIn("apiKey", single["user"])

        # Missing user returns 404 USER_NOT_FOUND
        st, _, nf = adm.req("GET", "/api/admin/users/nonexistent-user-id")
        self.assertEqual(st, 404)
        self.assertEqual(nf.get("code"), "USER_NOT_FOUND")

        # Missing drive/image folder returns 404 FOLDER_NOT_FOUND
        st, _, fnf = adm.req("GET", "/api/drive/files?folderId=missing-folder-id", headers={"X-Target-User": uid})
        self.assertEqual(st, 404)
        self.assertEqual(fnf.get("code"), "FOLDER_NOT_FOUND")
        st, _, inf = adm.req("GET", "/api/image-host/files?folderId=missing-img-folder", headers={"X-Target-User": uid})
        self.assertEqual(st, 404)
        self.assertEqual(inf.get("code"), "FOLDER_NOT_FOUND")

        # SPA deep-link paths serve index HTML cleanly with absolute asset paths
        for route in [
            "/drive",
            "/drive/folders/abc-123",
            "/images",
            "/images/folders/img-123",
            "/users",
            f"/users/{uid}/drive",
            f"/users/{uid}/drive/folders/abc-123",
            f"/users/{uid}/images",
            f"/users/{uid}/images/folders/img-123",
        ]:
            req = urllib.request.Request(f"{self.admin.base_url}{route}")
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("/assets/v21_ui.js", body)
                self.assertIn("/assets/v21_ui.css", body)

if __name__ == "__main__":
    unittest.main()

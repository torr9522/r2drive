import hashlib
import http.client
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent


class HttpClient:
    def __init__(self, port):
        self.port = port
        self.cookie = None
        self.csrf = None

    def req(self, method, path, body=None, headers=None, use_cookie=True):
        hdrs = dict(headers or {})
        if use_cookie and self.cookie:
            hdrs.setdefault("Cookie", f"r2_drive_session={self.cookie}" + (f"; dx_csrf={self.csrf}" if self.csrf else ""))
            if method in ("POST", "PUT", "PATCH", "DELETE") and self.csrf:
                hdrs.setdefault("X-CSRF-Token", self.csrf)
        if body is not None and isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            rh = {k.lower(): v for k, v in resp.getheaders()}
            for k, v in resp.getheaders():
                if k.lower() == "set-cookie":
                    if "r2_drive_session=" in v:
                        val = v.split("r2_drive_session=", 1)[1].split(";", 1)[0]
                        self.cookie = val or None
                    if "dx_csrf=" in v:
                        val = v.split("dx_csrf=", 1)[1].split(";", 1)[0]
                        self.csrf = val or None
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                parsed = raw
            return resp.status, rh, parsed
        finally:
            conn.close()


def start_server(data_dir, port, extra_env=None):
    env = {
        **os.environ,
        "R2_DRIVE_DATA": str(data_dir),
        "R2_DRIVE_HOST": "127.0.0.1",
        "R2_DRIVE_PORT": str(port),
        "R2_DRIVE_SITE_NAME": "dx-wp",
        **(extra_env or {}),
    }
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "app.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            c = HttpClient(port)
            st, _, _ = c.req("GET", "/api/status", use_cookie=False)
            if st == 200:
                return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError(f"Server failed to start on port {port}: {proc.stderr.read().decode()}")


def stop_server(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    for s in (proc.stdout, proc.stderr):
        if s:
            try:
                s.close()
            except Exception:
                pass


class DxwpV21MultiuserAiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="dxwp-v21-test-"))
        self.data_dir = self.tmp / "data"
        self.port = 18210
        self.proc = start_server(self.data_dir, self.port, {"R2_DRIVE_MIN_FREE_BYTES": str(16 * 1024 * 1024), "R2_DRIVE_MIN_FREE_RATIO": "0.0"})
        self.admin = HttpClient(self.port)
        st, _, me = self.admin.req("POST", "/api/initialize", {"username": "admin1", "password": "AdminPassword123!"})
        self.assertEqual(st, 200)
        self.assertEqual(me["role"], "admin")

    def tearDown(self):
        stop_server(self.proc)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _create_user(self, username, **kwargs):
        st, _, res = self.admin.req("POST", "/api/admin/users", {"username": username, **kwargs})
        self.assertEqual(st, 201, f"create_user failed: {res}")
        return res["user"], res["apiKey"]

    def test_01_multiuser_isolation_key_auth_admin_cross_user_and_lifecycle(self):
        # 1. Create User A & User B
        ua, key_a = self._create_user("ai-user-a", note="dev-188", quotaBytes=5 * 1024 * 1024)
        ub, key_b = self._create_user("ai-user-b", note="dev-other")
        self.assertEqual(ua["role"], "user")
        self.assertTrue(key_a.startswith("dxwp_sk_"))
        self.assertGreaterEqual(len(key_a), 40)

        # Verify DB stores ONLY hash, NEVER plaintext key!
        conn = sqlite3.connect(str(self.data_dir / "drive.sqlite3"))
        raw_dump = "".join(str(r) for r in conn.execute("SELECT * FROM users").fetchall())
        conn.close()
        self.assertNotIn(key_a, raw_dump)
        self.assertNotIn(key_b, raw_dump)

        # 2. User A logs in via key login (no username/password needed!)
        cli_a = HttpClient(self.port)
        st, _, me_a = cli_a.req("POST", "/api/login/key", {"apiKey": key_a}, use_cookie=False)
        self.assertEqual(st, 200)
        self.assertEqual(me_a["username"], "ai-user-a")
        self.assertEqual(me_a["role"], "user")

        # Ordinary user CANNOT access admin endpoints or target another user
        self.assertEqual(cli_a.req("GET", "/api/admin/users")[0], 403)
        self.assertEqual(cli_a.req("GET", "/api/drive/folders", headers={"X-Target-User": ub["id"]})[0], 403)

        # 3. User A & User B upload same-named private files via /api/v1/upload
        h_a = {"Authorization": f"Bearer {key_a}"}
        h_b = {"Authorization": f"Bearer {key_b}"}
        st, _, d_a = cli_a.req("POST", "/api/v1/folders", {"path": "/proj/2027-01-01", "ensure": True}, headers=h_a, use_cookie=False)
        self.assertEqual(st, 201)
        self.assertEqual(d_a["folder"]["path"], "/proj/2027-01-01")
        self.assertFalse(d_a["folder"]["isPublic"])

        # Upload via resumable v1 for User A & User B
        payload_a = b"secret-source-from-user-A-" * 50
        sha_a = hashlib.sha256(payload_a).hexdigest()
        st, _, u_a = cli_a.req("POST", "/api/v1/uploads", {"name": "backup.tar.gz", "path": "/proj/2027-01-01", "totalSize": len(payload_a), "sha256": sha_a}, headers=h_a, use_cookie=False)
        self.assertEqual(st, 201)
        uid_a = u_a["upload"]["uploadId"]
        st, _, _ = cli_a.req("PATCH", f"/api/v1/uploads/{uid_a}", payload_a, headers={**h_a, "Upload-Offset": "0", "Upload-Checksum": f"sha256 {sha_a}", "Content-Type": "application/offset+octet-stream"}, use_cookie=False)
        self.assertEqual(st, 200)
        st, _, f_a_res = cli_a.req("POST", f"/api/v1/uploads/{uid_a}/complete", {"sha256": sha_a}, headers=h_a, use_cookie=False)
        self.assertEqual(st, 201)
        f_a = f_a_res["file"]
        self.assertFalse(f_a["isPublic"])
        self.assertEqual(f_a["sha256"], sha_a)

        # User B cannot read/download/delete User A's file or move into User A's folder!
        self.assertEqual(cli_a.req("GET", f"/api/v1/files/{f_a['id']}", headers=h_b, use_cookie=False)[0], 404)
        self.assertEqual(cli_a.req("GET", f"/api/v1/files/{f_a['id']}/download", headers=h_b, use_cookie=False)[0], 404)
        self.assertEqual(cli_a.req("DELETE", f"/api/v1/files/{f_a['id']}", headers=h_b, use_cookie=False)[0], 404)

        # 4. Admin enters User A's drive via X-Target-User WITHOUT knowing key_a & keeping admin session
        st, _, a_folders = self.admin.req("GET", "/api/drive/folders", headers={"X-Target-User": ua["id"]})
        self.assertEqual(st, 200)
        self.assertTrue(any(f["name"] == "2027-01-01" for f in a_folders))
        st, _, dl_bytes = self.admin.req("GET", f"/api/drive/files/{f_a['id']}/download?userId={ua['id']}")
        self.assertEqual(st, 200)
        self.assertEqual(hashlib.sha256(dl_bytes).hexdigest(), sha_a)
        # Admin own drive remains completely separate (0 files)
        st, _, admin_stats = self.admin.req("GET", "/api/stats")
        self.assertEqual(admin_stats["totalFiles"], 0)

        # 5. User A shares file -> Admin disables User A -> session, API, AND public share immediately stop!
        st, _, pub_f = cli_a.req("POST", f"/api/v1/files/{f_a['id']}/share", {"isPublic": True}, headers=h_a, use_cookie=False)
        self.assertEqual(st, 200)
        pub_path = urllib.parse.urlparse(pub_f["file"]["publicUrl"]).path
        self.assertEqual(HttpClient(self.port).req("GET", pub_path, use_cookie=False)[0], 200)

        st, _, _ = self.admin.req("PATCH", f"/api/admin/users/{ua['id']}", {"disabled": True})
        self.assertEqual(st, 200)
        self.assertEqual(cli_a.req("GET", "/api/me")[0], 401)
        self.assertEqual(HttpClient(self.port).req("GET", "/api/v1/me", headers=h_a, use_cookie=False)[0], 403)
        self.assertEqual(HttpClient(self.port).req("GET", pub_path, use_cookie=False)[0], 404)

        # Re-enabling User A restores paused public share (v2.1.0-rc.2 decoupled lifecycle); old session remains dead!
        self.assertEqual(self.admin.req("PATCH", f"/api/admin/users/{ua['id']}", {"disabled": False})[0], 200)
        self.assertEqual(cli_a.req("GET", "/api/me")[0], 401)
        self.assertEqual(HttpClient(self.port).req("GET", pub_path, use_cookie=False)[0], 200)

        # 6. Key reset immediately invalidates old key & old browser session; new key works
        st, _, _ = cli_a.req("POST", "/api/login/key", {"apiKey": key_a}, use_cookie=False)
        self.assertEqual(st, 200)
        st, _, reset_res = self.admin.req("POST", f"/api/admin/users/{ua['id']}/reset-key", {})
        self.assertEqual(st, 200)
        new_key_a = reset_res["apiKey"]
        self.assertNotEqual(new_key_a, key_a)
        self.assertEqual(cli_a.req("GET", "/api/me")[0], 401)
        self.assertEqual(HttpClient(self.port).req("GET", "/api/v1/me", headers=h_a, use_cookie=False)[0], 401)
        self.assertEqual(HttpClient(self.port).req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {new_key_a}"}, use_cookie=False)[0], 200)

        # 7. Expired user rejected on key login & API
        st, _, _ = self.admin.req("PATCH", f"/api/admin/users/{ub['id']}", {"expiresAt": int(time.time()) - 10})
        self.assertEqual(st, 200)
        self.assertEqual(HttpClient(self.port).req("GET", "/api/v1/me", headers=h_b, use_cookie=False)[0], 403)
        self.assertEqual(HttpClient(self.port).req("POST", "/api/login/key", {"apiKey": key_b}, use_cookie=False)[0], 403)

        # 8. Delete user: refuses non-empty without confirm, succeeds with confirm & leaves 0 audit anomalies; protects last admin
        self.assertEqual(self.admin.req("DELETE", f"/api/admin/users/{ua['id']}")[0], 409)
        st, _, prev = self.admin.req("GET", f"/api/admin/users/{ua['id']}/delete-preview")
        self.assertEqual(st, 200)
        self.assertEqual(prev["fileCount"], 1)
        self.assertEqual(self.admin.req("DELETE", f"/api/admin/users/{ua['id']}?confirm=1")[0], 200)
        self.assertEqual(self.admin.req("DELETE", f"/api/admin/users/{ub['id']}?confirm=1")[0], 200)
        # Protect last admin
        _, _, me_admin = self.admin.req("GET", "/api/me")
        self.assertEqual(self.admin.req("DELETE", f"/api/admin/users/{me_admin['id']}?confirm=1")[0], 400)
        self.assertEqual(self.admin.req("PATCH", f"/api/admin/users/{me_admin['id']}", {"disabled": True})[0], 400)

        # Read-only audit confirms 0 anomalies & 0 orphan files
        audit = subprocess.run([sys.executable, str(ROOT / "tools" / "dxwp_audit.py"), "--data-dir", str(self.data_dir), "--json"], capture_output=True, text=True)
        self.assertEqual(audit.returncode, 0, audit.stdout + audit.stderr)
        self.assertEqual(json.loads(audit.stdout)["totalIssues"], 0)

    def test_02_default_private_and_old_public_folder_protection(self):
        # Create a folder and explicitly share it (simulating an existing public folder)
        st, _, fd = self.admin.req("POST", "/api/drive/folders", {"name": "public-box", "parentId": "root"})
        self.assertEqual(st, 200)
        self.assertFalse(fd["isPublic"])
        st, _, fd = self.admin.req("PATCH", f"/api/drive/folders/{fd['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        folder_share_path = urllib.parse.urlparse(fd["shareUrl"]).path

        # Upload a new file (default private) into that public folder via web resumable upload
        payload = b"top-secret-private-backup"
        st, _, up = self.admin.req("POST", "/api/drive/uploads", {"name": "secret.tar.gz", "folderId": fd["id"], "totalSize": len(payload)})
        self.assertEqual(st, 201)
        uid = up["upload"]["uploadId"]
        self.assertEqual(self.admin.req("PATCH", f"/api/drive/uploads/{uid}", payload, headers={"Upload-Offset": "0"})[0], 200)
        st, _, priv_file = self.admin.req("POST", f"/api/drive/uploads/{uid}/complete", {})
        self.assertEqual(st, 201)
        self.assertFalse(priv_file["isPublic"])

        # Anonymous visitor browsing the public folder MUST NOT see or download the private file!
        anon = HttpClient(self.port)
        st, _, html_body = anon.req("GET", folder_share_path, use_cookie=False)
        self.assertEqual(st, 200)
        self.assertNotIn(b"secret.tar.gz", html_body)
        self.assertEqual(anon.req("GET", f"{folder_share_path}/file/{priv_file['id']}/download", use_cookie=False)[0], 404)

        # Once explicitly shared, it becomes visible & downloadable inside the shared folder
        st, _, pub_file = self.admin.req("PATCH", f"/api/drive/files/{priv_file['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        st, _, html_body2 = anon.req("GET", folder_share_path, use_cookie=False)
        self.assertIn(b"secret.tar.gz", html_body2)
        st, _, dl = anon.req("GET", f"{folder_share_path}/file/{priv_file['id']}/download", use_cookie=False)
        self.assertEqual(st, 200)
        self.assertEqual(dl, payload)

        # Unsharing the file hides it again immediately
        self.assertEqual(self.admin.req("PATCH", f"/api/drive/files/{priv_file['id']}/public", {"isPublic": False})[0], 200)
        self.assertEqual(anon.req("GET", f"{folder_share_path}/file/{priv_file['id']}/download", use_cookie=False)[0], 404)

    def test_03_resumable_chunks_restart_quota_disk_reserve_and_cli(self):
        # Create user with 12 MB quota
        u, key = self._create_user("cli-bot", quotaBytes=12 * 1024 * 1024)
        cfg_file = self.tmp / "dxwp_config.env"
        cfg_file.write_text(f"DXWP_URL=http://127.0.0.1:{self.port}\nDXWP_API_KEY={key}\n", encoding="utf-8")
        os.chmod(cfg_file, 0o600)

        def run_cli(*cli_args):
            env = {**os.environ, "XDG_CONFIG_HOME": str(self.tmp / "xdg")}
            return subprocess.run(
                [sys.executable, str(ROOT / "client" / "dxwp.py"), "--config", str(cfg_file), *cli_args],
                capture_output=True, text=True, env=env,
            )

        # 1. CLI whoami & status & mkdir
        r = run_cli("--json", "whoami")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["username"], "cli-bot")

        r = run_cli("--json", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["quotaBytes"], 12 * 1024 * 1024)

        # 2. 0-byte file + special chars filename via CLI
        zero_f = self.tmp / "零字节 测试 (1) #%&.txt"
        zero_f.write_bytes(b"")
        r = run_cli("--json", "upload", str(zero_f), "--dir", "/项目备份/测试项目/2027-01-01")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        res0 = json.loads(r.stdout)["results"][0]
        self.assertEqual(res0["localSize"], 0)
        self.assertTrue(res0["verified"])
        self.assertFalse(res0["isPublic"])

        # 3. 5 MB incompressible random file: interrupt at ~2 MB -> RESTART SERVER -> CLI resume -> verify SHA256!
        big_f = self.tmp / "random-5mb.bin"
        big_bytes = os.urandom(5 * 1024 * 1024)
        big_sha = hashlib.sha256(big_bytes).hexdigest()
        big_f.write_bytes(big_bytes)

        r_cut = run_cli("--json", "upload", str(big_f), "--dir", "/项目备份/大文件", "--chunk-size", "1M", "--direct-threshold", "512K", "--stop-after-bytes", str(2 * 1024 * 1024))
        self.assertNotEqual(r_cut.returncode, 0)

        # Restart r2-drive server right in the middle of the paused chunked upload!
        stop_server(self.proc)
        self.proc = start_server(self.data_dir, self.port, {"R2_DRIVE_MIN_FREE_BYTES": str(16 * 1024 * 1024), "R2_DRIVE_MIN_FREE_RATIO": "0.0"})

        # Resume via `dxwp resume --json`!
        r_res = run_cli("--json", "resume")
        self.assertEqual(r_res.returncode, 0, r_res.stderr + r_res.stdout)
        res_big = json.loads(r_res.stdout)["resumed"][0]
        self.assertTrue(res_big["resumed"])
        self.assertTrue(res_big["verified"])
        self.assertEqual(res_big["localSha256"], big_sha)
        self.assertEqual(res_big["serverSha256"], big_sha)

        # Verify on disk via `dxwp verify --local` and download via `dxwp download`
        r_ver = run_cli("--json", "verify", res_big["fileId"], "--local", str(big_f))
        self.assertEqual(r_ver.returncode, 0, r_ver.stderr + r_ver.stdout)
        self.assertTrue(json.loads(r_ver.stdout)["matched"])

        dl_out = self.tmp / "downloaded-5mb.bin"
        r_dl = run_cli("--json", "download", res_big["fileId"], "-o", str(dl_out))
        self.assertEqual(r_dl.returncode, 0, r_dl.stderr + r_dl.stdout)
        self.assertEqual(hashlib.sha256(dl_out.read_bytes()).hexdigest(), big_sha)

        # 4. Edge cases via API: wrong offset 409, bad chunk checksum 460, idempotent complete, cancel releases quota, quota 413
        h = {"Authorization": f"Bearer {key}"}
        api_cli = HttpClient(self.port)
        # Quota exceeded (used ~5MB + requesting 10MB > 12MB -> 413)
        st, _, err_q = api_cli.req("POST", "/api/v1/uploads", {"name": "too-big.bin", "totalSize": 10 * 1024 * 1024}, headers=h, use_cookie=False)
        self.assertEqual(st, 413)
        self.assertEqual(err_q["code"], "QUOTA_EXCEEDED")

        # Create 2MB session -> wrong offset 409 -> bad checksum 460 -> cancel frees quota!
        st, _, s_up = api_cli.req("POST", "/api/v1/uploads", {"name": "edge.bin", "totalSize": 2 * 1024 * 1024}, headers=h, use_cookie=False)
        self.assertEqual(st, 201)
        sid = s_up["upload"]["uploadId"]
        self.assertEqual(api_cli.req("PATCH", f"/api/v1/uploads/{sid}", b"abc", headers={**h, "Upload-Offset": "100"}, use_cookie=False)[0], 409)
        self.assertEqual(api_cli.req("PATCH", f"/api/v1/uploads/{sid}", b"abc", headers={**h, "Upload-Offset": "0", "Upload-Checksum": "sha256 " + "0" * 64}, use_cookie=False)[0], 460)
        self.assertEqual(api_cli.req("DELETE", f"/api/v1/uploads/{sid}", headers=h, use_cookie=False)[0], 200)

        # Idempotent complete on a tiny 100-byte upload
        p100 = b"x" * 100
        st, _, u100 = api_cli.req("POST", "/api/v1/uploads", {"name": "idem.bin", "totalSize": 100}, headers=h, use_cookie=False)
        sid100 = u100["upload"]["uploadId"]
        self.assertEqual(api_cli.req("PATCH", f"/api/v1/uploads/{sid100}", p100, headers={**h, "Upload-Offset": "0"}, use_cookie=False)[0], 200)
        st1, _, c1 = api_cli.req("POST", f"/api/v1/uploads/{sid100}/complete", {}, headers=h, use_cookie=False)
        st2, _, c2 = api_cli.req("POST", f"/api/v1/uploads/{sid100}/complete", {}, headers=h, use_cookie=False)
        self.assertEqual(st1, 201)
        self.assertEqual(st2, 200)
        self.assertEqual(c1["file"]["id"], c2["file"]["id"])

        # 5. Low-resource multi-user backup (--compression none & fast) + restore + verify user API key still works!
        bk_file = self.tmp / "multiuser-none.tar"
        p_bk = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(self.data_dir), "--output", str(bk_file), "--compression", "none"],
            capture_output=True, text=True,
        )
        self.assertEqual(p_bk.returncode, 0, p_bk.stderr + p_bk.stdout)
        bk_meta = json.loads(p_bk.stdout)
        self.assertEqual(bk_meta["compression"], "none")
        self.assertEqual(bk_meta["snapshotStrategy"], "hardlink-stream")

        # Reject output inside data_dir!
        p_bad = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(self.data_dir), "--output", str(self.data_dir / "nested.tar")],
            capture_output=True, text=True,
        )
        self.assertNotEqual(p_bad.returncode, 0)

        # Restore into blank dir & boot restored instance -> verify BOTH admin & cli-bot API key work!
        restored_dir = self.tmp / "restored"
        p_rs = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "restore", "--backup", str(bk_file), "--target-dir", str(restored_dir)],
            capture_output=True, text=True,
        )
        self.assertEqual(p_rs.returncode, 0, p_rs.stderr + p_rs.stdout)
        p_aud = subprocess.run([sys.executable, str(ROOT / "tools" / "dxwp_audit.py"), "--data-dir", str(restored_dir), "--json"], capture_output=True, text=True)
        self.assertEqual(p_aud.returncode, 0, p_aud.stdout + p_aud.stderr)
        self.assertEqual(json.loads(p_aud.stdout)["totalIssues"], 0)

        r_proc = start_server(restored_dir, 18211)
        try:
            rc = HttpClient(18211)
            st, _, me_r = rc.req("GET", "/api/v1/me", headers=h, use_cookie=False)
            self.assertEqual(st, 200)
            self.assertEqual(me_r["username"], "cli-bot")
            st, _, dl_r = rc.req("GET", f"/api/v1/files/{res_big['fileId']}/download", headers=h, use_cookie=False)
            self.assertEqual(st, 200)
            self.assertEqual(hashlib.sha256(dl_r).hexdigest(), big_sha)
        finally:
            stop_server(r_proc)

    def test_04_global_disk_safety_reserve_and_v200_upgrade_migration(self):
        # 1. Global disk reserve -> 507 INSUFFICIENT_STORAGE without filling real disk
        d2 = self.tmp / "disk_reserve_data"
        p2 = start_server(d2, 18212, {"R2_DRIVE_TEST_FREE_DISK_BYTES": str(10 * 1024 * 1024), "R2_DRIVE_MIN_FREE_BYTES": str(9 * 1024 * 1024), "R2_DRIVE_MIN_FREE_RATIO": "0.0"})
        try:
            c2 = HttpClient(18212)
            self.assertEqual(c2.req("POST", "/api/initialize", {"username": "adm", "password": "Password12345!"})[0], 200)
            st, _, err = c2.req("POST", "/api/drive/uploads", {"name": "2mb.bin", "totalSize": 2 * 1024 * 1024})
            self.assertEqual(st, 507)
        finally:
            stop_server(p2)

        # 2. v2.0.0 SQLite DB (user_version=4, historical public folder & public file) migrates cleanly to v5 preserving shares!
        d_old = self.tmp / "v200_upgrade"
        (d_old / "storage" / "u1").mkdir(parents=True)
        ent = d_old / "storage" / "u1" / "f1-old.txt"
        ent.write_bytes(b"historical-v200-public-content")
        conn = sqlite3.connect(str(d_old / "drive.sqlite3"))
        conn.executescript("""
            PRAGMA user_version = 4;
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL);
            INSERT INTO schema_migrations VALUES (1,'m1',1),(2,'m2',1),(3,'m3',1),(4,'m4',1);
            CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, salt TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'admin', disabled INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
            CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, csrf_token TEXT, expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL);
            CREATE TABLE folders (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT 'root', name TEXT NOT NULL, share_token TEXT UNIQUE, folder_category TEXT NOT NULL DEFAULT 'drive', sort_order INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
            CREATE TABLE files (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, folder_id TEXT NOT NULL DEFAULT 'root', name TEXT NOT NULL, storage_path TEXT NOT NULL, size INTEGER NOT NULL, content_type TEXT NOT NULL, download_count INTEGER NOT NULL DEFAULT 0, download_bytes INTEGER NOT NULL DEFAULT 0, download_limit_bytes INTEGER DEFAULT NULL, is_public INTEGER NOT NULL DEFAULT 0, share_token TEXT UNIQUE, file_category TEXT NOT NULL DEFAULT 'drive', sort_order INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
        """)
        conn.execute("INSERT INTO users VALUES ('u1','oldadmin','h','s','admin',0,100)")
        conn.execute("INSERT INTO folders VALUES ('d1','u1','root','old-public-dir','oldfoldertok123','drive',0,100,100)")
        conn.execute("INSERT INTO files VALUES ('f1','u1','d1','old.txt',?,30,'text/plain',3,90,NULL,1,'oldfiletok123','drive',0,100,100)", (str(ent),))
        conn.commit()
        conn.close()

        p_up = start_server(d_old, 18213)
        try:
            cu = HttpClient(18213)
            # Both historical public file & historical public folder MUST still work!
            st1, _, b1 = cu.req("GET", "/public/oldfiletok123", use_cookie=False)
            self.assertEqual(st1, 200)
            self.assertEqual(b1, b"historical-v200-public-content")
            st2, _, b2 = cu.req("GET", "/share/folder/oldfoldertok123", use_cookie=False)
            self.assertEqual(st2, 200)
            self.assertIn(b"old.txt", b2)
            # Audit confirms v5 migrations & 0 anomalies
            p_aud = subprocess.run([sys.executable, str(ROOT / "tools" / "dxwp_audit.py"), "--data-dir", str(d_old), "--json"], capture_output=True, text=True)
            self.assertEqual(p_aud.returncode, 0, p_aud.stdout + p_aud.stderr)
            aud_j = json.loads(p_aud.stdout)
            self.assertEqual(aud_j["schemaUserVersion"], 7)
            self.assertEqual(aud_j["schemaMigrations"], [1, 2, 3, 4, 5, 6, 7])
            self.assertEqual(aud_j["totalIssues"], 0)
        finally:
            stop_server(p_up)


if __name__ == "__main__":
    unittest.main()

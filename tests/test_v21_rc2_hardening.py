import hashlib
import http.cookiejar
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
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

VALID_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfc000000301010018dd8db00000000049454e44ae426082"
)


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

    def req(self, method, path, body=None, headers=None, expect_json=True):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            if isinstance(body, (dict, list)):
                data = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            else:
                data = body
        if method not in ("GET", "HEAD"):
            tok = self.csrf()
            if tok and "X-CSRF-Token" not in hdrs:
                hdrs["X-CSRF-Token"] = tok
            hdrs.setdefault("Origin", self.base_url)
        full_url = path if path.startswith("http://") or path.startswith("https://") else self.base_url + path
        r = urllib.request.Request(full_url, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(r, timeout=20) as resp:
                raw = resp.read()
                if expect_json:
                    return resp.status, json.loads(raw.decode("utf-8") or "{}")
                return resp.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read()
            if expect_json:
                try:
                    return e.code, json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    return e.code, {"raw": raw.decode("utf-8", errors="replace")}
            return e.code, raw

    def upload_multipart(self, path, filename, content_bytes, folder_id="root", headers=None, content_type="application/octet-stream"):
        boundary = "----dxwprc2testboundary"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="folderId"\r\n\r\n{folder_id}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="conflictPolicy"\r\n\r\nrename\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + content_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
        hdrs = dict(headers or {})
        hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        return self.req("POST", path, body=body, headers=hdrs)


class DxwpV21Rc2HardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dxwp-rc2-test-"))
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc = start_server(self.data_dir, self.port)

        self.admin = HttpClient(self.base_url)
        st, _ = self.admin.req("POST", "/api/initialize", {"username": "rc2admin", "password": "AdminPass!123456"})
        self.assertEqual(st, 200)

    def tearDown(self):
        stop_server(self.proc)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_cli(self, env_cfg, args):
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.tmp / "xdg-cli")
        proc = subprocess.run(
            [sys.executable, str(CLI_PY), "--config", str(env_cfg), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        return proc

    def test_01_key_and_share_lifecycle_full_matrix(self):
        """Chapter 7: Full decoupling matrix for reset-key, disable/enable, expire/extend, unshare/reshare, delete."""
        st, cu_a = self.admin.req("POST", "/api/admin/users", {"username": "lc-user-a", "note": "lifecycle A"})
        self.assertEqual(st, 201)
        uid_a = cu_a["user"]["id"]
        key_a1 = cu_a["apiKey"]

        st, cu_b = self.admin.req("POST", "/api/admin/users", {"username": "lc-user-b", "note": "lifecycle B"})
        self.assertEqual(st, 201)
        key_b = cu_b["apiKey"]

        # User A logs in via key
        ua = HttpClient(self.base_url)
        st, _ = ua.req("POST", "/api/login/key", {"apiKey": key_a1})
        self.assertEqual(st, 200)

        # Create public file, private file, public folder (+ child), private folder, image host image, download-limited public file
        st, pub_f = ua.upload_multipart("/api/upload", "pub.txt", b"public-payload-A")
        self.assertEqual(st, 200)
        self.assertFalse(pub_f["isPublic"])
        st, pub_f = ua.req("PATCH", f"/api/drive/files/{pub_f['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        orig_pub_url = pub_f["publicUrl"]
        orig_share_url = pub_f["shareUrl"]
        orig_token = orig_pub_url.split("/public/")[1]

        # Idempotent repeat share keeps token identical
        st, pub_f_again = ua.req("PATCH", f"/api/drive/files/{pub_f['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        self.assertEqual(pub_f_again["publicUrl"], orig_pub_url)

        st, priv_f = ua.upload_multipart("/api/upload", "priv.txt", b"private-payload-A")
        self.assertEqual(st, 200)
        self.assertFalse(priv_f["isPublic"])

        st, pub_dir = ua.req("POST", "/api/drive/folders", {"name": "pub-dir", "parentId": "root"})
        self.assertEqual(st, 200)
        st, pub_dir = ua.req("PATCH", f"/api/drive/folders/{pub_dir['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        orig_dir_url = pub_dir["shareUrl"]

        st, priv_dir = ua.req("POST", "/api/drive/folders", {"name": "priv-dir", "parentId": "root"})
        self.assertEqual(st, 200)
        self.assertFalse(priv_dir["isPublic"])

        st, img_f = ua.upload_multipart("/api/image-host/upload", "pic.png", VALID_PNG, content_type="image/png")
        self.assertEqual(st, 200)
        orig_img_url = img_f["publicUrl"]

        st, lim_f = ua.upload_multipart("/api/upload", "limited.txt", b"0123456789")
        self.assertEqual(st, 200)
        st, lim_f = ua.req("PATCH", f"/api/drive/files/{lim_f['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        st, lim_f = ua.req("PATCH", f"/api/drive/files/{lim_f['id']}", {"downloadLimitBytes": 100})
        self.assertEqual(st, 200)
        orig_lim_url = lim_f["publicUrl"]

        anon = HttpClient(self.base_url)

        def check_anon_all(expect_code):
            for u in (orig_pub_url, orig_share_url, orig_dir_url, orig_img_url, orig_lim_url):
                c, _ = anon.req("GET", u, expect_json=False)
                self.assertEqual(c, expect_code, f"URL {u} expected {expect_code}, got {c}")

        # Baseline: all public links 200
        check_anon_all(200)

        # Admin views User A's drive via X-Target-User -> MUST NOT mutate tokens/ownership/key
        st, admin_list = self.admin.req("GET", "/api/drive/files?folderId=root", headers={"X-Target-User": uid_a})
        self.assertEqual(st, 200)
        by_name = {f["name"]: f for f in admin_list}
        self.assertEqual(by_name["pub.txt"]["publicUrl"], orig_pub_url)
        self.assertEqual(by_name["pub.txt"]["ownerId"], uid_a)
        self.assertFalse(by_name["priv.txt"]["isPublic"])

        # 1. RESET KEY: old key & old session 401; new key works; ALL public shares & limits & tokens STAY 200 & UNCHANGED!
        st, rk = self.admin.req("POST", f"/api/admin/users/{uid_a}/reset-key")
        self.assertEqual(st, 200)
        key_a2 = rk["apiKey"]
        self.assertNotEqual(key_a2, key_a1)

        # Old session & old key immediately revoked
        self.assertEqual(ua.req("GET", "/api/me")[0], 401)
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a1}"})[0], 401)
        # New key works
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a2}"})[0], 200)
        # ALL public share links, folder share, image host, download limits STAY 200 & token unchanged!
        check_anon_all(200)
        st, f_after_rk = anon.req("GET", f"/api/v1/files/{pub_f['id']}", headers={"Authorization": f"Bearer {key_a2}"})
        self.assertEqual(st, 200)
        self.assertEqual(f_after_rk["file"]["publicUrl"].split("/public/")[1], orig_token)
        # Download limit preserved
        st, lim_meta = self.admin.req("GET", "/api/drive/files?folderId=root", headers={"X-Target-User": uid_a})
        self.assertEqual({x["id"]: x for x in lim_meta}[lim_f["id"]]["downloadLimitBytes"], 100)

        # Re-login User A with new key
        ua2 = HttpClient(self.base_url)
        self.assertEqual(ua2.req("POST", "/api/login/key", {"apiKey": key_a2})[0], 200)

        # 2. DISABLE USER: web/API/old-session blocked, ALL public shares PAUSED (404), tokens preserved; admin can manage!
        st, _ = self.admin.req("PATCH", f"/api/admin/users/{uid_a}", {"disabled": True})
        self.assertEqual(st, 200)
        self.assertEqual(ua2.req("GET", "/api/me")[0], 401)
        self.assertEqual(anon.req("POST", "/api/login/key", {"apiKey": key_a2})[0], 403)
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a2}"})[0], 403)
        check_anon_all(404)

        # Admin explicitly revokes lim_f while user is disabled -> MUST NOT resurrect on re-enable!
        st, rev_lim = self.admin.req(
            "PATCH",
            f"/api/drive/files/{lim_f['id']}/public",
            {"isPublic": False},
            headers={"X-Target-User": uid_a},
        )
        self.assertEqual(st, 200)
        self.assertFalse(rev_lim["isPublic"])

        # 3. RE-ENABLE USER: non-revoked shares resume (200), admin-revoked lim_f stays 404, old ua2 session NEVER resurrects!
        st, _ = self.admin.req("PATCH", f"/api/admin/users/{uid_a}", {"disabled": False})
        self.assertEqual(st, 200)
        self.assertEqual(ua2.req("GET", "/api/me")[0], 401)  # old session stays dead!
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a2}"})[0], 200)
        for u in (orig_pub_url, orig_share_url, orig_dir_url, orig_img_url):
            self.assertEqual(anon.req("GET", u, expect_json=False)[0], 200)
        self.assertEqual(anon.req("GET", orig_lim_url, expect_json=False)[0], 404)

        # 4. EXPIRE USER -> same pause semantics; EXTEND EXPIRY -> shares resume, old session stays dead!
        ua3 = HttpClient(self.base_url)
        self.assertEqual(ua3.req("POST", "/api/login/key", {"apiKey": key_a2})[0], 200)
        st, _ = self.admin.req("PATCH", f"/api/admin/users/{uid_a}", {"expiresAt": int(time.time()) - 10})
        self.assertEqual(st, 200)
        self.assertEqual(ua3.req("GET", "/api/me")[0], 401)
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a2}"})[0], 403)
        for u in (orig_pub_url, orig_share_url, orig_dir_url, orig_img_url):
            self.assertEqual(anon.req("GET", u, expect_json=False)[0], 404)

        st, _ = self.admin.req("PATCH", f"/api/admin/users/{uid_a}", {"expiresAt": int(time.time()) + 86400})
        self.assertEqual(st, 200)
        self.assertEqual(ua3.req("GET", "/api/me")[0], 401)
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a2}"})[0], 200)
        for u in (orig_pub_url, orig_share_url, orig_dir_url, orig_img_url):
            self.assertEqual(anon.req("GET", u, expect_json=False)[0], 200)

        # 5. EXPLICIT UNSHARE & RESHARE: old token 404 forever, new token minted
        ua4 = HttpClient(self.base_url)
        self.assertEqual(ua4.req("POST", "/api/login/key", {"apiKey": key_a2})[0], 200)
        st, _ = ua4.req("PATCH", f"/api/drive/files/{pub_f['id']}/public", {"isPublic": False})
        self.assertEqual(st, 200)
        self.assertEqual(anon.req("GET", orig_pub_url, expect_json=False)[0], 404)
        self.assertEqual(anon.req("GET", orig_share_url, expect_json=False)[0], 404)
        st, re_pub = ua4.req("PATCH", f"/api/drive/files/{pub_f['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        self.assertNotEqual(re_pub["publicUrl"], orig_pub_url)
        self.assertEqual(anon.req("GET", orig_pub_url, expect_json=False)[0], 404)  # old NEVER resurrects
        self.assertEqual(anon.req("GET", re_pub["publicUrl"], expect_json=False)[0], 200)

        # User B remains completely unaffected throughout
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_b}"})[0], 200)

        # 6. DELETE USER: key, session, all shares permanently 404
        st, _ = self.admin.req("DELETE", f"/api/admin/users/{uid_a}?confirm=1")
        self.assertEqual(st, 200)
        self.assertEqual(ua4.req("GET", "/api/me")[0], 401)
        self.assertEqual(anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a2}"})[0], 401)
        for u in (re_pub["publicUrl"], orig_dir_url, orig_img_url):
            self.assertEqual(anon.req("GET", u, expect_json=False)[0], 404)

    def test_02_backup_reliability_18_scenarios_A_to_R(self):
        """Chapter 8: All 18 backup reliability & disaster recovery scenarios A through R."""
        # Populate rich multi-user state (admin + active user + disabled user + quota + expiry + image + shares + stats)
        st, u1 = self.admin.req("POST", "/api/admin/users", {
            "username": "bk-user-1",
            "note": "active bk user",
            "quotaBytes": 10 * 1024 * 1024,
            "expiresAt": int(time.time()) + 86400 * 30,
        })
        self.assertEqual(st, 201)
        uid1, key1 = u1["user"]["id"], u1["apiKey"]

        st, u2 = self.admin.req("POST", "/api/admin/users", {"username": "bk-user-disabled", "disabled": True})
        self.assertEqual(st, 201)

        c1 = HttpClient(self.base_url)
        self.assertEqual(c1.req("POST", "/api/login/key", {"apiKey": key1})[0], 200)
        # Create folder, public file, private file, image, download stats & limit
        st, d1 = c1.req("POST", "/api/drive/folders", {"name": "bk-dir", "parentId": "root"})
        self.assertEqual(st, 200)
        st, f_pub = c1.upload_multipart("/api/upload", "keep.bin", b"A" * 65536, folder_id=d1["id"])
        self.assertEqual(st, 200)
        st, f_pub = c1.req("PATCH", f"/api/drive/files/{f_pub['id']}/public", {"isPublic": True})
        self.assertEqual(st, 200)
        st, f_pub = c1.req("PATCH", f"/api/drive/files/{f_pub['id']}", {"downloadLimitBytes": 1024 * 1024})
        self.assertEqual(st, 200)
        # Trigger 1 real download to record download_count=1, download_bytes=65536
        anon = HttpClient(self.base_url)
        dl_st, dl_body = anon.req("GET", f_pub["publicUrl"], expect_json=False)
        self.assertEqual(dl_st, 200)
        self.assertEqual(len(dl_body), 65536)
        f_pub_sha = hashlib.sha256(dl_body).hexdigest()

        st, f_priv = c1.upload_multipart("/api/upload", "secret.txt", b"top-secret-data")
        self.assertEqual(st, 200)
        st, f_del = c1.upload_multipart("/api/upload", "to-delete-mid-backup.bin", b"D" * 32768)
        self.assertEqual(st, 200)
        st, img1 = c1.upload_multipart("/api/image-host/upload", "bk.png", VALID_PNG, content_type="image/png")
        self.assertEqual(st, 200)

        # Scenario H prep: create an active incomplete resumable upload session (.part on disk)
        st, up_h = c1.req("POST", "/api/drive/uploads", {"name": "incomplete.bin", "folderId": "root", "totalSize": 100000})
        self.assertEqual(st, 201)
        up_h_id = up_h["upload"]["uploadId"]
        st, _ = c1.req("PATCH", f"/api/drive/uploads/{up_h_id}", body=b"X" * 4096, headers={
            "Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"
        })
        self.assertEqual(st, 200)

        bk_dir = self.tmp / "backups"
        bk_dir.mkdir()

        def run_bk(out_path, extra_env=None, comp="fast"):
            env = os.environ.copy()
            if extra_env:
                env.update(extra_env)
            return subprocess.run(
                [sys.executable, str(BACKUP_PY), "backup", "--data-dir", str(self.data_dir), "--output", str(out_path), "--compression", comp],
                capture_output=True, text=True, env=env, timeout=60,
            )

        # Scenario A: Static backup & verify manifest
        bk_a = bk_dir / "scen_a.tar.gz"
        r_a = run_bk(bk_a)
        self.assertEqual(r_a.returncode, 0, r_a.stderr)
        res_a = json.loads(r_a.stdout)
        self.assertEqual(res_a["snapshotStrategy"], "hardlink-stream")
        # Verify incomplete .part NOT in archive (Scenario H)
        with tarfile.open(bk_a, "r:gz") as tf:
            names = tf.getnames()
            self.assertFalse(any(".part" in n or n.startswith("uploads/") for n in names))

        # Scenarios B, C, D, E, F, G: Concurrent mutations DURING backup packing!
        bk_conc = bk_dir / "scen_bg.tar.gz"
        env_conc = os.environ.copy()
        env_conc["DXWP_BACKUP_HOOK_BEFORE_PACK_MS"] = "900"
        p_conc = subprocess.Popen(
            [sys.executable, str(BACKUP_PY), "backup", "--data-dir", str(self.data_dir), "--output", str(bk_conc), "--compression", "none"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_conc,
        )
        time.sleep(0.25)  # snapshot already taken via hardlink; now mutate live server heavily!
        # B: upload new file; C: delete snapshotted file; D: rename & move; E: toggle share; F: download; G: create/disable/delete user
        c1.upload_multipart("/api/upload", "concurrent-new.txt", b"new-during-bk")
        c1.req("DELETE", f"/api/drive/files/{f_del['id']}")
        c1.req("PATCH", f"/api/drive/files/{f_priv['id']}", {"name": "secret-renamed.txt"})
        c1.req("POST", "/api/items/move", {"category": "drive", "items": [{"type": "file", "id": f_priv["id"]}], "folderId": d1["id"], "conflictPolicy": "rename"})
        c1.req("PATCH", f"/api/drive/files/{f_pub['id']}/public", {"isPublic": False})
        st_u3, u3 = self.admin.req("POST", "/api/admin/users", {"username": "bk-temp-u3"})
        if st_u3 == 201:
            self.admin.req("PATCH", f"/api/admin/users/{u3['user']['id']}", {"disabled": True})
            self.admin.req("DELETE", f"/api/admin/users/{u3['user']['id']}?confirm=1")
        out_c, err_c = p_conc.communicate(timeout=30)
        self.assertEqual(p_conc.returncode, 0, f"Concurrent backup failed: {err_c}")
        res_conc = json.loads(out_c)
        self.assertTrue(res_conc["ok"])

        # Scenario I: Two concurrent backup processes -> 2nd rejected by .dxwp-backup.lock
        env_i = os.environ.copy()
        env_i["DXWP_BACKUP_HOOK_BEFORE_PACK_MS"] = "1200"
        p_i1 = subprocess.Popen(
            [sys.executable, str(BACKUP_PY), "backup", "--data-dir", str(self.data_dir), "--output", str(bk_dir / "i1.tar"), "--compression", "none"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_i,
        )
        time.sleep(0.2)
        r_i2 = run_bk(bk_dir / "i2.tar", comp="none")
        self.assertNotEqual(r_i2.returncode, 0)
        self.assertIn("并发备份", r_i2.stderr)
        p_i1.communicate(timeout=30)
        self.assertEqual(p_i1.returncode, 0)

        # Scenario J & O: Existing valid backup at target path + SIGTERM mid-new-backup -> zero temp residue, old backup intact!
        prev_sha = hashlib.sha256(bk_a.read_bytes()).hexdigest()
        env_j = os.environ.copy()
        env_j["DXWP_BACKUP_HOOK_BEFORE_PACK_MS"] = "3000"
        p_j = subprocess.Popen(
            [sys.executable, str(BACKUP_PY), "backup", "--data-dir", str(self.data_dir), "--output", str(bk_a), "--compression", "fast"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_j,
        )
        time.sleep(0.35)
        p_j.send_signal(signal.SIGTERM)
        p_j.communicate(timeout=10)
        self.assertNotEqual(p_j.returncode, 0)
        self.assertEqual(hashlib.sha256(bk_a.read_bytes()).hexdigest(), prev_sha, "Previous valid backup corrupted!")
        self.assertEqual([x for x in self.data_dir.iterdir() if x.name.startswith(".dxwp-bkstage-")], [])
        self.assertEqual([x for x in bk_dir.iterdir() if x.name.endswith(".tmp")], [])

        # Scenario O2: Simulated mid-backup abort preserves previous backup
        r_o = run_bk(bk_a, extra_env={"DXWP_BACKUP_SIMULATE_ABORT": "1"})
        self.assertNotEqual(r_o.returncode, 0)
        self.assertEqual(hashlib.sha256(bk_a.read_bytes()).hexdigest(), prev_sha)

        # Scenario K: Staging temp dir insufficient space
        r_k = run_bk(bk_dir / "k.tar", extra_env={"DXWP_BACKUP_STAGE_MIN_FREE_BYTES": str(10**18)}, comp="none")
        self.assertNotEqual(r_k.returncode, 0)
        self.assertIn("临时快照目录剩余空间不足", r_k.stderr)

        # Scenario L: Output dir insufficient space
        r_l = run_bk(bk_dir / "l.tar", extra_env={"DXWP_BACKUP_MIN_FREE_BYTES": str(10**18)}, comp="none")
        self.assertNotEqual(r_l.returncode, 0)
        self.assertIn("目标磁盘剩余空间不足", r_l.stderr)

        # Scenario M: Cross-FS / hardlink unsupported fallback -> copy-stream
        bk_m = bk_dir / "scen_m.tar"
        r_m = run_bk(bk_m, extra_env={"DXWP_BACKUP_FORCE_CROSS_FS": "1"}, comp="none")
        self.assertEqual(r_m.returncode, 0, r_m.stderr)
        self.assertEqual(json.loads(r_m.stdout)["snapshotStrategy"], "copy-stream")

        # Scenario N: Unwritable output dir
        ro_dir = self.tmp / "readonly_out"
        ro_dir.mkdir(mode=0o500)
        try:
            r_n = run_bk(ro_dir / "n.tar", comp="none")
            self.assertNotEqual(r_n.returncode, 0)
        finally:
            os.chmod(ro_dir, 0o700)

        # Scenario P & Q: Restore bk_a into brand-new isolated data dir -> start server -> verify ALL state & ZERO revived sessions!
        restore_dir = self.tmp / "restored_data"
        restore_dir.mkdir()
        r_res = subprocess.run(
            [sys.executable, str(BACKUP_PY), "restore", "--backup", str(bk_a), "--target-dir", str(restore_dir)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_res.returncode, 0, r_res.stderr)
        res_info = json.loads(r_res.stdout)
        self.assertEqual(res_info["restoredCounts"]["sessions"], 0, "Restored DB MUST clear old sessions!")

        # Run dxwp_audit.py on restored dir -> 0 issues!
        r_aud = subprocess.run(
            [sys.executable, str(AUDIT_PY), "--data-dir", str(restore_dir), "--json"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r_aud.returncode, 0, r_aud.stdout + r_aud.stderr)
        self.assertEqual(json.loads(r_aud.stdout)["totalIssues"], 0)

        # Boot restored server on independent port
        port2 = free_port()
        proc2 = start_server(restore_dir, port2)
        try:
            base2 = f"http://127.0.0.1:{port2}"
            # Old session cookie from c1 MUST NOT work on restored server!
            c_old_cookie = HttpClient(base2)
            for ck in c1.cj:
                c_old_cookie.cj.set_cookie(ck)
            self.assertEqual(c_old_cookie.req("GET", "/api/me")[0], 401)

            # Admin login works
            adm2 = HttpClient(base2)
            self.assertEqual(adm2.req("POST", "/api/login", {"username": "rc2admin", "password": "AdminPass!123456"})[0], 200)
            st, ulist = adm2.req("GET", "/api/admin/users")
            self.assertEqual(st, 200)
            umap = {u["username"]: u for u in ulist["users"]}
            self.assertEqual(umap["bk-user-1"]["quotaBytes"], 10 * 1024 * 1024)
            self.assertTrue(umap["bk-user-disabled"]["disabled"])

            # Ordinary user key login works, file ID/token/SHA256/stats/limit/image intact, private file protected!
            u1_c = HttpClient(base2)
            self.assertEqual(u1_c.req("POST", "/api/login/key", {"apiKey": key1})[0], 200)
            anon2 = HttpClient(base2)
            st, body2 = anon2.req("GET", urllib.parse.urlparse(f_pub["publicUrl"]).path, expect_json=False)
            self.assertEqual(st, 200)
            self.assertEqual(hashlib.sha256(body2).hexdigest(), f_pub_sha)
            st, img2 = anon2.req("GET", urllib.parse.urlparse(img1["publicUrl"]).path, expect_json=False)
            self.assertEqual(st, 200)
            self.assertEqual(img2, VALID_PNG)
            st, files2 = u1_c.req("GET", f"/api/drive/files?folderId={d1['id']}")
            self.assertEqual(st, 200)
            self.assertEqual(files2[0]["id"], f_pub["id"])
            self.assertEqual(files2[0]["downloadLimitBytes"], 1024 * 1024)
            self.assertGreaterEqual(files2[0]["downloadCount"], 1)
        finally:
            stop_server(proc2)

        # Scenario R: Corrupt/truncated archive rejected AND existing target dir untouched!
        corrupt = bk_dir / "corrupt.tar.gz"
        corrupt.write_bytes(bk_a.read_bytes()[:200])
        sentinel_dir = self.tmp / "protected_target"
        sentinel_dir.mkdir()
        sentinel_file = sentinel_dir / "existing.keep"
        sentinel_file.write_text("do-not-touch", encoding="utf-8")
        r_r1 = subprocess.run(
            [sys.executable, str(BACKUP_PY), "restore", "--backup", str(corrupt), "--target-dir", str(sentinel_dir), "--force"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(r_r1.returncode, 0)
        self.assertEqual(sentinel_file.read_text(encoding="utf-8"), "do-not-touch")

    def test_03_api_v1_and_cli_completeness(self):
        """Chapter 12: Multi-file CLI upload, --skip-existing, rename/mv/share/cancel, quota drop allows dl/rm, image quota."""
        st, cu = self.admin.req("POST", "/api/admin/users", {"username": "cli-full", "quotaBytes": 512 * 1024})
        self.assertEqual(st, 201)
        uid, key = cu["user"]["id"], cu["apiKey"]

        cfg = self.tmp / "cli.env"
        cfg.write_text(f"DXWP_URL={self.base_url}\nDXWP_API_KEY={key}\n", encoding="utf-8")
        os.chmod(cfg, 0o600)

        f1 = self.tmp / "alpha.bin"
        f2 = self.tmp / "beta.bin"
        f1.write_bytes(os.urandom(128 * 1024))
        f2.write_bytes(os.urandom(64 * 1024))

        # Multi-file upload + auto mkdir + JSON output
        p = self._run_cli(cfg, ["--json", "upload", str(f1), str(f2), "--dir", "/proj/sub/2027", "--chunk-size", "256K", "--direct-threshold", "100K"])
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)
        self.assertEqual(len(res["results"]), 2)
        fid1 = res["results"][0]["fileId"]
        fid2 = res["results"][1]["fileId"]
        self.assertTrue(res["results"][0]["verified"])
        self.assertGreaterEqual(res["results"][0]["connectionsOpened"], 1)

        # Re-run with --skip-existing -> skips without uploading bytes!
        p_skip = self._run_cli(cfg, ["--json", "upload", str(f1), "--dir", "/proj/sub/2027", "--skip-existing"])
        self.assertEqual(p_skip.returncode, 0, p_skip.stderr)
        skip_res = json.loads(p_skip.stdout)["results"][0]
        self.assertTrue(skip_res["skipped"])
        self.assertTrue(skip_res["alreadyExists"])
        self.assertEqual(skip_res["bytesSentThisRun"], 0)

        # CLI rename, mv, share, share --private, verify, download, rm
        self.assertEqual(self._run_cli(cfg, ["--json", "rename", fid1, "alpha-renamed.bin"]).returncode, 0)
        self.assertEqual(self._run_cli(cfg, ["--json", "mv", fid1, "--to", "/moved/dest"]).returncode, 0)
        p_sh = self._run_cli(cfg, ["--json", "share", fid1])
        self.assertEqual(p_sh.returncode, 0, p_sh.stderr)
        sh_url = json.loads(p_sh.stdout)["file"]["publicUrl"]
        self.assertEqual(HttpClient(self.base_url).req("GET", sh_url, expect_json=False)[0], 200)
        self.assertEqual(self._run_cli(cfg, ["--json", "share", fid1, "--private"]).returncode, 0)
        self.assertEqual(HttpClient(self.base_url).req("GET", sh_url, expect_json=False)[0], 404)

        # Folder share via /api/v1/folders/{id}/share
        p_ls = self._run_cli(cfg, ["--json", "ls", "/moved"])
        self.assertEqual(p_ls.returncode, 0)
        dest_dir_id = json.loads(p_ls.stdout)["folders"][0]["id"]
        anon = HttpClient(self.base_url)
        st, fsh = anon.req("POST", f"/api/v1/folders/{dest_dir_id}/share", {"isPublic": True}, headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(st, 200)
        self.assertTrue(fsh["folder"]["isPublic"])

        # CLI cancel active upload
        st, cup = anon.req("POST", "/api/v1/uploads", {"name": "cancel-me.bin", "path": "/", "totalSize": 1024}, headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(st, 201)
        self.assertEqual(self._run_cli(cfg, ["--json", "cancel", cup["upload"]["uploadId"]]).returncode, 0)

        # Image host counts toward user quota; lowering quota below current usage blocks NEW upload (exit 4)
        # while STILL allowing download and delete of existing files!
        u_web = HttpClient(self.base_url)
        self.assertEqual(u_web.req("POST", "/api/login/key", {"apiKey": key})[0], 200)
        self.assertEqual(u_web.upload_multipart("/api/image-host/upload", "q.png", VALID_PNG, content_type="image/png")[0], 200)
        st, status_after_img = anon.req("GET", "/api/v1/storage", headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(st, 200)
        self.assertEqual(status_after_img["imageFiles"], 1)
        self.assertEqual(status_after_img["imageBytes"], len(VALID_PNG))

        # Lower quota below usedBytes
        self.assertEqual(self.admin.req("PATCH", f"/api/admin/users/{uid}", {"quotaBytes": 1024})[0], 200)
        f3 = self.tmp / "overquota.bin"
        f3.write_bytes(b"Z" * 2048)
        p_oq = self._run_cli(cfg, ["--json", "upload", str(f3), "--dir", "/"])
        self.assertEqual(p_oq.returncode, 4)  # EXIT_SPACE

        # Existing file STILL downloadable and deletable even when over quota!
        dl_out = self.tmp / "dl_alpha.bin"
        p_dl = self._run_cli(cfg, ["--json", "download", fid1, "-o", str(dl_out)])
        self.assertEqual(p_dl.returncode, 0, p_dl.stderr)
        self.assertEqual(dl_out.read_bytes(), f1.read_bytes())
        self.assertEqual(self._run_cli(cfg, ["--json", "rm", fid1]).returncode, 0)
        self.assertEqual(self._run_cli(cfg, ["--json", "rm", fid2]).returncode, 0)


if __name__ == "__main__":
    unittest.main()

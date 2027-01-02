import hashlib
import http.cookiejar
import json
import os
import shutil
import socket
import sqlite3
import stat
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
BACKUP_PY = REPO_ROOT / "tools" / "dxwp_backup.py"
AUDIT_PY = REPO_ROOT / "tools" / "dxwp_audit.py"
CLI_PY = REPO_ROOT / "client" / "dxwp.py"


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
        "R2_DRIVE_SITE_NAME": "dx-wp",
        "R2_DRIVE_MIN_FREE_BYTES": "0",
        "R2_DRIVE_MIN_FREE_RATIO": "0",
    })
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, str(APP_PY)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            if proc.poll() is not None:
                out = proc.stdout.read().decode("utf-8", "replace")
                err = proc.stderr.read().decode("utf-8", "replace")
                raise RuntimeError(f"Server died early: {out}\n{err}")
            time.sleep(0.1)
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

    def raw(self, method, path, body=None, headers=None):
        hdrs = dict(headers or {})
        data = body
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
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
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers.items()), e.read()

    def req(self, method, path, body=None, headers=None):
        st, hdrs, raw = self.raw(method, path, body=body, headers=headers)
        txt = raw.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(txt) if txt else {}
        except Exception:
            parsed = {"raw": txt}
        return st, hdrs, parsed


def multipart_body(fields, file_field_name, filename, content, content_type="application/octet-stream"):
    boundary = "----DxwpRc4Boundary7f9a3c"
    parts = []
    for k, v in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field_name}\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        + content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class DxwpV21Rc4AiIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dxwp-rc4-test-"))
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = start_server(self.data_dir, self.port)
        self.admin = HttpClient(self.base)
        st, _, _ = self.admin.req("POST", "/api/initialize", {"username": "rc4admin", "password": "Rc4Admin#Strong2027"})
        self.assertEqual(st, 200)

    def tearDown(self):
        stop_server(self.proc)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_anonymous_api_docs_openapi_and_9actor_permission_matrix(self):
        anon = HttpClient(self.base)
        # 1. Anonymous GET/HEAD /api/v1 and /api/v1/ return Markdown docs with zero secrets
        for p in ("/api/v1", "/api/v1/"):
            st, hdrs, raw = anon.raw("GET", p)
            self.assertEqual(st, 200)
            self.assertIn("text/markdown", hdrs.get("Content-Type", ""))
            md = raw.decode("utf-8")
            from dxwp.config import APP_VERSION; self.assertIn(APP_VERSION, md)
            self.assertIn("Authorization: Bearer", md)
            self.assertIn("/api/v1/upload", md)
            self.assertIn(".env", md)
            self.assertNotIn("/api/admin/", md)
            self.assertNotIn("rc4admin", md)
            self.assertNotIn("dxwp_sk_", md.replace("dxwp_sk_<token>", ""))

            st_h, _, raw_h = anon.raw("HEAD", p)
            self.assertEqual(st_h, 200)
            self.assertEqual(raw_h, b"")

        # 2. Machine-readable JSON discovery & public OpenAPI YAML/JSON & llms.txt
        st, hdrs, disc = anon.req("GET", "/api/v1/?format=json")
        self.assertEqual(st, 200)
        self.assertEqual(disc["apiVersion"], "v1")
        from dxwp.config import APP_VERSION; self.assertEqual(disc["appVersion"], APP_VERSION)
        self.assertIn("optionalCli", disc)
        self.assertEqual(disc["optionalCli"]["required"], False)
        self.assertEqual(len(disc["optionalCli"]["sha256"]), 64)

        st, hdrs, raw_yaml = anon.raw("GET", "/api/v1/openapi.yaml")
        self.assertEqual(st, 200)
        yaml_txt = raw_yaml.decode("utf-8")
        self.assertIn("openapi: 3.1.0", yaml_txt)
        self.assertNotIn("/api/admin/", yaml_txt)

        st, hdrs, oa_json = anon.req("GET", "/api/v1/openapi.json")
        self.assertEqual(st, 200)
        self.assertEqual(oa_json["openapi"], "3.1.0")
        for pkey in oa_json["paths"]:
            self.assertFalse(pkey.startswith("/api/admin/"))

        st, _, llms_raw = anon.raw("GET", "/api/v1/llms.txt")
        self.assertEqual(st, 200)
        self.assertIn("/api/v1/", llms_raw.decode("utf-8"))

        # 3. Non-GET/HEAD on /api/v1/ still requires Bearer auth
        st, _, _ = anon.req("POST", "/api/v1/", {})
        self.assertEqual(st, 401)

        # 4. Create users A, B, disabled, expired & verify strict 9-actor permission matrix
        st, _, ua = self.admin.req("POST", "/api/admin/users", {"username": "userA"})
        self.assertEqual(st, 201)
        st, _, ub = self.admin.req("POST", "/api/admin/users", {"username": "userB"})
        self.assertEqual(st, 201)
        st, _, udis = self.admin.req("POST", "/api/admin/users", {"username": "userDis", "disabled": True})
        self.assertEqual(st, 201)
        st, _, uexp = self.admin.req("POST", "/api/admin/users", {"username": "userExp", "expiresAt": int(time.time()) - 60})
        self.assertEqual(st, 201)

        key_a = ua["apiKey"]
        key_b = ub["apiKey"]
        key_dis = udis["apiKey"]
        key_exp = uexp["apiKey"]

        # Upload private + public file as userA using multipart form field path=/dxwp/sub
        payload = b"hello-rc4-multipart-path-test-data"
        sha = hashlib.sha256(payload).hexdigest()
        body, ct = multipart_body({"path": "/dxwp/中文子目录", "conflictPolicy": "fail"}, "file", "hello.txt", payload)
        st, _, up = anon.req(
            "POST",
            "/api/v1/upload",
            body=body,
            headers={"Authorization": f"Bearer {key_a}", "Content-Type": ct, "X-File-SHA256": sha},
        )
        self.assertEqual(st, 201, up)
        fid_a = up["file"]["id"]
        self.assertEqual(up["file"]["isPublic"], False)
        self.assertEqual(up["file"]["sha256"], sha)
        self.assertEqual(up["file"]["dirPath"], "/dxwp/中文子目录")

        # Share a second file publicly to verify public share remains anonymously accessible
        body2, ct2 = multipart_body({"path": "/pub"}, "file", "pub.txt", b"public-share-bytes")
        st, _, up2 = anon.req("POST", "/api/v1/upload", body=body2, headers={"Authorization": f"Bearer {key_a}", "Content-Type": ct2})
        self.assertEqual(st, 201)
        st, _, sh = anon.req("POST", f"/api/v1/files/{up2['file']['id']}/share", {"isPublic": True}, headers={"Authorization": f"Bearer {key_a}"})
        self.assertEqual(st, 200)
        pub_path = urllib.parse.urlparse(sh["file"]["publicUrl"]).path
        st, _, pub_raw = anon.raw("GET", pub_path)
        self.assertEqual(st, 200)
        self.assertEqual(pub_raw, b"public-share-bytes")

        # Anonymous / No-key / Invalid-key -> 401 on ALL private routes
        for bad_hdr in ({}, {"Authorization": "Bearer dxwp_sk_invalid_00000000000000000000000"}):
            for method, ep in [
                ("GET", "/api/v1/me"),
                ("GET", "/api/v1/storage"),
                ("GET", "/api/v1/folders"),
                ("GET", "/api/v1/files"),
                ("GET", f"/api/v1/files/{fid_a}"),
                ("GET", f"/api/v1/files/{fid_a}/download"),
                ("POST", "/api/v1/folders"),
                ("DELETE", f"/api/v1/files/{fid_a}"),
            ]:
                st, _, _ = anon.req(method, ep, body={} if method == "POST" else None, headers=bad_hdr)
                self.assertIn(st, (401, 429), f"Expected 401/429 for {method} {ep} with {bad_hdr}, got {st}")

        # Disabled & Expired user -> 403
        st, _, d_res = anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_dis}"})
        self.assertEqual(st, 403)
        self.assertEqual(d_res.get("code"), "USER_DISABLED")
        st, _, e_res = anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_exp}"})
        self.assertEqual(st, 403)
        self.assertEqual(e_res.get("code"), "USER_EXPIRED")

        # Cross-user isolation: userB cannot see/download/delete userA's file
        for method, ep in [("GET", f"/api/v1/files/{fid_a}"), ("GET", f"/api/v1/files/{fid_a}/download"), ("DELETE", f"/api/v1/files/{fid_a}")]:
            st, _, _ = anon.req(method, ep, headers={"Authorization": f"Bearer {key_b}"})
            self.assertEqual(st, 404)

        # Ordinary user cannot access admin endpoints or /key.env
        ord_cli = HttpClient(self.base)
        st, _, _ = ord_cli.req("POST", "/api/login/key", {"apiKey": key_a})
        self.assertEqual(st, 200)
        st, _, _ = ord_cli.req("GET", "/api/admin/users")
        self.assertEqual(st, 403)
        st, _, _ = ord_cli.raw("GET", f"/api/admin/users/{ua['user']['id']}/key.env")
        self.assertEqual(st, 403)

        # Reset userA key -> old key immediately returns 401
        st, _, rst = self.admin.req("POST", f"/api/admin/users/{ua['user']['id']}/reset-key", {})
        self.assertEqual(st, 200)
        st, _, _ = anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {key_a}"})
        self.assertEqual(st, 401)
        st, _, _ = anon.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {rst['apiKey']}"})
        self.assertEqual(st, 200)

    def test_02_pure_key_env_download_filenames_and_cli_key_file(self):
        # 1-char username 'a', Chinese username, Windows reserved name 'CON'
        cases = [("a", "a.env"), ("测试用户", "测试用户.env"), ("CON", "user-CON.env")]
        created = {}
        for uname, expected_fn in cases:
            st, _, res = self.admin.req("POST", "/api/admin/users", {"username": uname})
            self.assertEqual(st, 201, res)
            self.assertEqual(res["user"]["envFilename"], expected_fn)
            created[uname] = res

            # Download /key.env
            st_d, hdrs, raw = self.admin.raw("GET", f"/api/admin/users/{res['user']['id']}/key.env")
            self.assertEqual(st_d, 200)
            self.assertIn("no-store", hdrs.get("Cache-Control", ""))
            self.assertIn("noindex", hdrs.get("X-Robots-Tag", ""))
            cd = hdrs.get("Content-Disposition", "")
            self.assertIn(f"filename*=UTF-8''{urllib.parse.quote(expected_fn, safe='')}", cd)
            # Strictly raw UTF-8 key: NO BOM, NO newline, NO variable prefix, NO spaces!
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(raw, res["apiKey"].encode("utf-8"))
            self.assertNotIn(b"\n", raw)
            self.assertNotIn(b"\r", raw)
            self.assertNotIn(b"=", raw)

        # Verify CLI --url + --key-file with downloaded a.env
        a_env = self.tmp / "a.env"
        a_env.write_bytes(created["a"]["apiKey"].encode("utf-8"))
        os.chmod(a_env, 0o600)
        p_who = subprocess.run(
            [sys.executable, str(CLI_PY), "--url", f"{self.base}/api/v1/", "--key-file", str(a_env), "--json", "whoami"],
            capture_output=True, text=True, check=True,
        )
        who = json.loads(p_who.stdout)
        self.assertEqual(who["username"], "a")

        # CLI accepts pure key with optional trailing newline
        a_nl = self.tmp / "a-nl.env"
        a_nl.write_bytes((created["a"]["apiKey"] + "\r\n").encode("utf-8"))
        os.chmod(a_nl, 0o600)
        p_who2 = subprocess.run(
            [sys.executable, str(CLI_PY), "--url", self.base, "--key-file", str(a_nl), "--json", "whoami"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(p_who2.stdout)["username"], "a")

        # CLI rejects empty, multi-line, and KEY=val format in --key-file with EXIT_CONFIG (2)
        for bad_name, content in [
            ("empty.env", b""),
            ("multi.env", (created["a"]["apiKey"] + "\nextra-line").encode("utf-8")),
            ("kv.env", f"DXWP_API_KEY={created['a']['apiKey']}".encode("utf-8")),
        ]:
            bf = self.tmp / bad_name
            bf.write_bytes(content)
            os.chmod(bf, 0o600)
            pr = subprocess.run(
                [sys.executable, str(CLI_PY), "--url", self.base, "--key-file", str(bf), "--json", "whoami"],
                capture_output=True, text=True,
            )
            self.assertEqual(pr.returncode, 2, f"{bad_name} should exit 2, got {pr.returncode}: {pr.stdout} {pr.stderr}")

        # Legacy hash-only user returns 409 LEGACY_KEY_NOT_VIEWABLE on /key.env (no auto-reset)
        uid_a = created["a"]["user"]["id"]
        conn = sqlite3.connect(str(self.data_dir / "drive.sqlite3"))
        conn.execute("UPDATE users SET api_key_encrypted = NULL, api_key_key_id = NULL WHERE id = ?", (uid_a,))
        conn.commit()
        conn.close()
        st_l, _, l_err = self.admin.req("GET", f"/api/admin/users/{uid_a}/key.env")
        self.assertEqual(st_l, 409)
        self.assertEqual(l_err.get("code"), "LEGACY_KEY_NOT_VIEWABLE")

    def test_03_single_archive_full_migration_backup_and_blank_restore(self):
        # Populate rich state: ordinary user with quota, multi-level folders, private + public file, folder share, image-host image, download limit
        st, _, u = self.admin.req("POST", "/api/admin/users", {"username": "mig-user", "note": "migration test", "quotaBytes": 50 * 1024 * 1024})
        self.assertEqual(st, 201)
        uid = u["user"]["id"]
        orig_key = u["apiKey"]

        # Create multi-level folder & share it
        anon = HttpClient(self.base)
        st, _, f_dir = anon.req("POST", "/api/v1/folders", {"path": "/迁移测试/二级目录", "ensure": True}, headers={"Authorization": f"Bearer {orig_key}"})
        self.assertEqual(st, 201)
        dir_id = f_dir["folder"]["id"]
        st, _, dsh = anon.req("POST", f"/api/v1/folders/{dir_id}/share", {"isPublic": True}, headers={"Authorization": f"Bearer {orig_key}"})
        self.assertEqual(st, 200)
        folder_share_path = urllib.parse.urlparse(dsh["folder"]["shareUrl"]).path

        # Upload 1 private + 1 public file + download stat + limit
        priv_bytes = os.urandom(65536)
        pub_bytes = os.urandom(32768)
        priv_sha = hashlib.sha256(priv_bytes).hexdigest()
        pub_sha = hashlib.sha256(pub_bytes).hexdigest()
        b1, ct1 = multipart_body({"path": "/迁移测试/二级目录"}, "file", "private.bin", priv_bytes)
        st, _, r1 = anon.req("POST", "/api/v1/upload", body=b1, headers={"Authorization": f"Bearer {orig_key}", "Content-Type": ct1})
        self.assertEqual(st, 201)
        fid_priv = r1["file"]["id"]
        b2, ct2 = multipart_body({"path": "/迁移测试/二级目录"}, "file", "public.bin", pub_bytes)
        st, _, r2 = anon.req("POST", "/api/v1/upload", body=b2, headers={"Authorization": f"Bearer {orig_key}", "Content-Type": ct2})
        self.assertEqual(st, 201)
        fid_pub = r2["file"]["id"]
        st, _, fsh = anon.req("POST", f"/api/v1/files/{fid_pub}/share", {"isPublic": True}, headers={"Authorization": f"Bearer {orig_key}"})
        self.assertEqual(st, 200)
        pub_file_path = urllib.parse.urlparse(fsh["file"]["publicUrl"]).path
        st, _, _ = self.admin.req("PATCH", f"/api/drive/files/{fid_pub}", {"downloadLimitBytes": 1024 * 1024}, headers={"X-Target-User": uid})
        self.assertEqual(st, 200)

        # Upload a minimal valid PNG into image-host
        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
            b"\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        bi, cti = multipart_body({"folderId": "root"}, "file", "pixel.png", png_1x1, "image/png")
        st, _, _ = self.admin.req("POST", "/api/image-host/upload", body=bi, headers={"Content-Type": cti, "X-Target-User": uid})
        self.assertIn(st, (200, 201))

        # Create single-archive FULL migration backup (0600, auto-includes master.key!)
        full_arc = self.tmp / "full-migration.tar.gz"
        p_bk = subprocess.run(
            [sys.executable, str(BACKUP_PY), "backup", "--data-dir", str(self.data_dir), "--output", str(full_arc), "--mode", "full"],
            capture_output=True, text=True, check=True,
        )
        bk_res = json.loads(p_bk.stdout)
        self.assertEqual(bk_res["backupMode"], "full")
        self.assertEqual(bk_res["includesMasterKey"], True)
        self.assertEqual(bk_res["sensitive"], True)
        self.assertEqual(stat.S_IMODE(full_arc.stat().st_mode), 0o600)
        self.assertNotIn(orig_key, p_bk.stdout)

        # Restore into completely blank directory using ONLY --archive (ZERO --master-key-file!)
        blank_dir = self.tmp / "restored-blank"
        p_rs = subprocess.run(
            [sys.executable, str(BACKUP_PY), "restore", "--archive", str(full_arc), "--target-dir", str(blank_dir)],
            capture_output=True, text=True, check=True,
        )
        rs_res = json.loads(p_rs.stdout)
        self.assertEqual(rs_res["backupMode"], "full")
        self.assertEqual(rs_res["masterKeyRestored"], True)
        self.assertEqual(rs_res["masterKeySource"], "embedded")
        self.assertEqual(rs_res["verifiedEncryptedKeys"], 1)
        self.assertEqual(rs_res["restoredCounts"]["sessions"], 0)
        self.assertEqual(stat.S_IMODE((blank_dir / "secrets" / "master.key").stat().st_mode), 0o600)

        # Boot a brand-new server instance on blank_dir and verify EVERYTHING works end-to-end!
        port2 = free_port()
        proc2 = start_server(blank_dir, port2)
        try:
            base2 = f"http://127.0.0.1:{port2}"
            adm2 = HttpClient(base2)
            # Original admin password login works
            st, _, _ = adm2.req("POST", "/api/login", {"username": "rc4admin", "password": "Rc4Admin#Strong2027"})
            self.assertEqual(st, 200)
            # Admin can still view, copy & download IDENTICAL original key without any external master.key!
            st, _, k2 = adm2.req("GET", f"/api/admin/users/{uid}/key")
            self.assertEqual(st, 200)
            self.assertEqual(k2["apiKey"], orig_key)
            st, _, env2 = adm2.raw("GET", f"/api/admin/users/{uid}/key.env")
            self.assertEqual(st, 200)
            self.assertEqual(env2, orig_key.encode("utf-8"))
            # Original user Bearer key authenticates, verifies SHA-256 on disk, and downloads bit-for-bit!
            an2 = HttpClient(base2)
            st, _, me2 = an2.req("GET", "/api/v1/me", headers={"Authorization": f"Bearer {orig_key}"})
            self.assertEqual(st, 200)
            self.assertEqual(me2["username"], "mig-user")
            st, _, v1 = an2.req("GET", f"/api/v1/files/{fid_priv}?verify=1", headers={"Authorization": f"Bearer {orig_key}"})
            self.assertEqual(st, 200)
            self.assertEqual(v1["file"]["sha256"], priv_sha)
            st, _, dl_priv = an2.raw("GET", f"/api/v1/files/{fid_priv}/download", headers={"Authorization": f"Bearer {orig_key}"})
            self.assertEqual(st, 200)
            self.assertEqual(hashlib.sha256(dl_priv).hexdigest(), priv_sha)
            # Original public file & folder share tokens stay 100% valid!
            st, _, dl_pub = an2.raw("GET", pub_file_path)
            self.assertEqual(st, 200)
            self.assertEqual(hashlib.sha256(dl_pub).hexdigest(), pub_sha)
            st, _, fsh_html = an2.raw("GET", folder_share_path)
            self.assertEqual(st, 200)
            # Audit restored directory -> 0 issues!
            p_au = subprocess.run(
                [sys.executable, str(AUDIT_PY), "--data-dir", str(blank_dir), "--json"],
                capture_output=True, text=True, check=True,
            )
            au = json.loads(p_au.stdout)
            self.assertEqual(au["totalIssues"], 0)
            self.assertEqual(au["masterKey"]["status"], "ok")
            self.assertEqual(au["masterKey"]["viewableKeyUsers"], 1)
        finally:
            stop_server(proc2)

        # Tamper test: corrupt embedded master.key -> restore MUST fail & leave existing target untouched!
        tampered_dir = self.tmp / "tamper-stage"
        tampered_dir.mkdir()
        with tarfile.open(full_arc, "r:gz") as tf:
            tf.extractall(tampered_dir)
        (tampered_dir / "secrets" / "master.key").write_bytes(b"0" * 64)
        bad_arc = self.tmp / "tampered-full.tar.gz"
        with tarfile.open(bad_arc, "w:gz") as tf:
            for item in tampered_dir.rglob("*"):
                if item.is_file():
                    tf.add(item, arcname=item.relative_to(tampered_dir).as_posix())
        protected_target = self.tmp / "protected-existing"
        protected_target.mkdir()
        sentinel = protected_target / "sentinel.txt"
        sentinel.write_text("do-not-touch", encoding="utf-8")
        p_bad = subprocess.run(
            [sys.executable, str(BACKUP_PY), "restore", "--archive", str(bad_arc), "--target-dir", str(protected_target), "--force"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(p_bad.returncode, 0)
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-touch")


if __name__ == "__main__":
    unittest.main()

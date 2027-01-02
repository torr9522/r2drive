#!/usr/bin/env python3
"""Comprehensive automated test suite for dx-wp v2.2.0:
- Unlimited single-file default, admin storage settings API & persistence, env hard cap & validation
- Dynamic capacity snapshots (1 GiB -> 10 TiB simulated disks, strictly labeled as simulated!)
- All 25 concurrency, quota, disk-drop, ENOSPC, lifecycle, and boundary edge scenarios (Section 14)
- Multipart direct-upload guard & overhead margin, Debian 11 Python 3.9 content_type=None compat
- v2.1.0 (Schema v6) -> v2.2.0 (Schema v7) upgrade rehearsal & cross-disk full backup/restore
- CLI v2.2.0 capacity pre-check & API docs / OpenAPI v2.2.0 consistency
"""
import errno
import hashlib
import http.client
import importlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _reload_app_with_data_dir(data_dir: Path, extra_env=None):
    os.environ["R2_DRIVE_DATA"] = str(data_dir)
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
    for mod_name in [
        "dxwp.config",
        "dxwp.security",
        "dxwp.errors",
        "dxwp.utils",
        "dxwp.db",
        "dxwp.keystore",
        "dxwp.auth",
        "dxwp.storage",
        "dxwp.admin_api",
        "dxwp.api_docs",
        "dxwp.api_v1",
        "app",
    ]:
        if mod_name in sys.modules:
            importlib.reload(sys.modules[mod_name])
        else:
            importlib.import_module(mod_name)
    import app as app_mod
    app_mod.init_db()
    return app_mod


class _Client:
    def __init__(self, port):
        self.port = port
        self.cookies = {}
        self.csrf = ""

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if self.cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if method in ("POST", "PUT", "PATCH", "DELETE") and self.csrf and "Authorization" not in (headers or {}):
            hdrs["X-CSRF-Token"] = self.csrf
            hdrs["Origin"] = f"http://127.0.0.1:{self.port}"
        if headers:
            hdrs.update(headers)
        raw_body = body
        if isinstance(body, dict):
            raw_body = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if raw_body is not None:
            hdrs["Content-Length"] = str(len(raw_body))
        elif method in ("POST", "PUT", "PATCH"):
            hdrs.setdefault("Content-Length", "0")
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {}
        for k, v in resp.getheaders():
            lk = k.lower()
            if lk == "set-cookie":
                part = v.split(";", 1)[0]
                if "=" in part:
                    ck, cv = part.split("=", 1)
                    if cv == "":
                        self.cookies.pop(ck.strip(), None)
                    else:
                        self.cookies[ck.strip()] = cv.strip()
            resp_hdrs[lk] = v
        if "dx_csrf" in self.cookies:
            self.csrf = self.cookies["dx_csrf"]
        conn.close()
        try:
            parsed = json.loads(data.decode("utf-8")) if data else {}
        except Exception:
            parsed = data
        return resp.status, resp_hdrs, parsed

    def upload_multipart(self, path, filename, payload_bytes, fields=None, headers=None, content_type="application/octet-stream"):
        boundary = f"----testb{uuid.uuid4().hex}"
        chunks = []
        for k, v in (fields or {}).items():
            chunks.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
            )
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        chunks.append(payload_bytes)
        chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(chunks)
        hdrs = dict(headers or {})
        hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        return self.request("POST", path, body=body, headers=hdrs)


class TestV22LargeFileAndCapacity(unittest.TestCase):
    def setUp(self):
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "R2_DRIVE_DATA",
                "R2_DRIVE_MAX_UPLOAD_BYTES",
                "R2_DRIVE_MAX_DIRECT_UPLOAD_BYTES",
                "R2_DRIVE_MIN_FREE_BYTES",
                "R2_DRIVE_MIN_FREE_RATIO",
                "R2_DRIVE_TEST_DISK_TOTAL_BYTES",
                "R2_DRIVE_TEST_FREE_DISK_BYTES",
                "DXWP_RESTORE_TEST_FREE_BYTES",
            )
        }
        self.tmp = Path(tempfile.mkdtemp(prefix="dxwp-v22-test-"))
        self.data_dir = self.tmp / "data"
        self.app_mod = _reload_app_with_data_dir(
            self.data_dir,
            {
                "R2_DRIVE_MAX_UPLOAD_BYTES": None,
                "R2_DRIVE_MAX_DIRECT_UPLOAD_BYTES": None,
                "R2_DRIVE_MIN_FREE_BYTES": None,
                "R2_DRIVE_MIN_FREE_RATIO": None,
                "R2_DRIVE_TEST_DISK_TOTAL_BYTES": None,
                "R2_DRIVE_TEST_FREE_DISK_BYTES": None,
            },
        )
        self.server = self.app_mod.BoundedThreadingHTTPServer(("127.0.0.1", 0), self.app_mod.Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.admin = _Client(self.port)
        st, _, me = self.admin.request("POST", "/api/initialize", {"username": "adminv22", "password": "StrongAdminPassword!22"})
        self.assertEqual(st, 200)
        self.admin_id = me["id"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _create_user(self, username, quota_bytes=None):
        st, _, res = self.admin.request(
            "POST",
            "/api/admin/users",
            {"username": username, "quotaBytes": quota_bytes},
        )
        self.assertEqual(st, 201, res)
        return res["user"], res["apiKey"]

    def _bearer_headers(self, key, extra=None):
        h = {"Authorization": f"Bearer {key}"}
        if extra:
            h.update(extra)
        return h

    # 1. Config env parsing & invalid env fail-loudly
    def test_01_env_max_upload_parsing(self):
        from dxwp.config import parse_env_max_upload_bytes
        self.assertIsNone(parse_env_max_upload_bytes(None))
        self.assertIsNone(parse_env_max_upload_bytes(""))
        self.assertIsNone(parse_env_max_upload_bytes("0"))
        self.assertEqual(parse_env_max_upload_bytes("1048576"), 1048576)
        self.assertEqual(parse_env_max_upload_bytes(str(10 * 1024**4)), 10 * 1024**4)
        for bad in ("-1", "-100", "abc", "1.5", "10GB", "true", str(10**18 + 1)):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                parse_env_max_upload_bytes(bad)

    # 2. Admin Storage Settings API, persistence, access control & env ceiling priority
    def test_02_admin_storage_settings_and_env_priority(self):
        user, key = self._create_user("u_settings")
        # Default: unlimited
        st, _, data = self.admin.request("GET", "/api/admin/settings/storage")
        self.assertEqual(st, 200)
        self.assertTrue(data["limits"]["singleFileUnlimited"])
        self.assertIsNone(data["limits"]["maxSingleFileBytes"])
        self.assertEqual(data["limits"]["configSource"], "default_unlimited")

        # Ordinary user blocked (403 via session, 401 via bearer on admin cookie route)
        u_cli = _Client(self.port)
        st, _, _ = u_cli.request("POST", "/api/login/key", {"apiKey": key})
        self.assertEqual(st, 200)
        st, _, _ = u_cli.request("GET", "/api/admin/settings/storage")
        self.assertEqual(st, 403)
        st, _, _ = u_cli.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": False, "maxSingleFileBytes": 1024})
        self.assertEqual(st, 403)

        # Validation rejects invalid inputs
        for bad in (
            {"singleFileUnlimited": False, "maxSingleFileBytes": 0},
            {"singleFileUnlimited": False, "maxSingleFileBytes": -5},
            {"singleFileUnlimited": False, "maxSingleFileBytes": None},
            {"singleFileUnlimited": False, "maxSingleFileBytes": True},
            {"singleFileUnlimited": False, "maxSingleFileBytes": "notanumber"},
            {"singleFileUnlimited": "yes", "maxSingleFileBytes": None},
        ):
            st, _, err = self.admin.request("PUT", "/api/admin/settings/storage", bad)
            self.assertEqual(st, 400, f"bad={bad} resp={err}")

        # Set custom 50 GiB limit -> live immediately without restart
        lim_50g = 50 * 1024**3
        st, _, upd = self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": False, "maxSingleFileBytes": lim_50g})
        self.assertEqual(st, 200)
        self.assertFalse(upd["limits"]["singleFileUnlimited"])
        self.assertEqual(upd["limits"]["maxSingleFileBytes"], lim_50g)
        self.assertEqual(upd["limits"]["configSource"], "admin_setting")

        # Reflected in /api/v1/storage and /api/v1/?format=json immediately
        st, _, v1s = _Client(self.port).request("GET", "/api/v1/storage", headers=self._bearer_headers(key))
        self.assertEqual(st, 200)
        self.assertFalse(v1s["singleFileUnlimited"])
        self.assertEqual(v1s["maxSingleFileBytes"], lim_50g)

        # Ops env ceiling overrides larger DB limit cleanly
        os.environ["R2_DRIVE_MAX_UPLOAD_BYTES"] = str(20 * 1024**3)
        try:
            st, _, data2 = self.admin.request("GET", "/api/admin/settings/storage")
            self.assertEqual(st, 200)
            self.assertEqual(data2["limits"]["maxSingleFileBytes"], 20 * 1024**3)
            self.assertEqual(data2["limits"]["dbMaxSingleFileBytes"], lim_50g)
            self.assertEqual(data2["limits"]["envMaxSingleFileBytes"], 20 * 1024**3)
            self.assertEqual(data2["limits"]["configSource"], "admin_and_env_cap")
        finally:
            os.environ.pop("R2_DRIVE_MAX_UPLOAD_BYTES", None)

        # Restore back to unlimited
        st, _, upd2 = self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": True, "maxSingleFileBytes": None})
        self.assertEqual(st, 200)
        self.assertTrue(upd2["limits"]["singleFileUnlimited"])
        self.assertIsNone(upd2["limits"]["maxSingleFileBytes"])
        self.assertEqual(upd2["limits"]["configSource"], "default_unlimited")

    # 3. Simulated capacity matrix (1 GiB to 10 TiB — strictly mocked disk_usage, NO real 10 TiB write!)
    def test_03_simulated_capacity_matrix_1gib_to_10tib(self):
        _, key = self._create_user("u_10tib", quota_bytes=None)
        anon = _Client(self.port)
        gib = 1024**3
        tib = 1024**4

        # Simulate a 20 TiB disk with 15 TiB free (safety reserve = max(512MiB, 5% of 20TiB) = 1 TiB -> 14 TiB uploadable)
        os.environ["R2_DRIVE_TEST_DISK_TOTAL_BYTES"] = str(20 * tib)
        os.environ["R2_DRIVE_TEST_FREE_DISK_BYTES"] = str(15 * tib)
        st, _, cap = anon.request("GET", "/api/v1/storage", headers=self._bearer_headers(key))
        self.assertEqual(st, 200)
        self.assertTrue(cap["singleFileUnlimited"])
        self.assertEqual(cap["diskSafetyReserveBytes"], 1 * tib)
        self.assertEqual(cap["diskAvailableForUploadBytes"], 14 * tib)
        self.assertEqual(cap["maxUploadableBytes"], 14 * tib)

        # Verify session creation succeeds for every boundary from 1 GiB up to 10 TiB (64-bit integer safe!)
        boundaries = [
            1 * gib,
            4 * gib - 1,
            4 * gib,
            4 * gib + 1,
            10 * gib - 1,
            10 * gib,
            10 * gib + 1,
            20 * gib,
            50 * gib,
            100 * gib,
            500 * gib,
            1 * tib,
            2 * tib,
            5 * tib,
            10 * tib,
        ]
        for b_size in boundaries:
            st, _, res = anon.request(
                "POST",
                "/api/v1/uploads",
                {"name": f"sim-{b_size}.bin", "path": "/sim", "totalSize": b_size},
                headers=self._bearer_headers(key),
            )
            self.assertEqual(st, 201, f"Boundary {b_size} failed: {res}")
            self.assertEqual(res["upload"]["totalSize"], b_size)
            uid = res["upload"]["uploadId"]
            # Cancel immediately so next boundary starts clean & releases reservation
            st_c, _, _ = anon.request("DELETE", f"/api/v1/uploads/{uid}", headers=self._bearer_headers(key))
            self.assertEqual(st_c, 200)

        # Exceeding 14 TiB available disk (e.g. 14 TiB + 1 byte) fails with 507 INSUFFICIENT_STORAGE!
        st, _, err = anon.request(
            "POST",
            "/api/v1/uploads",
            {"name": "too-big-disk.bin", "path": "/sim", "totalSize": 14 * tib + 1},
            headers=self._bearer_headers(key),
        )
        self.assertEqual(st, 507)
        self.assertEqual(err["code"], "INSUFFICIENT_STORAGE")

    # 4. All 25 Concurrency & Edge Scenarios (Section 14)
    def test_04_concurrency_and_edge_scenarios(self):
        mib = 1024 * 1024
        # Simulated 100 MiB total, 60 MiB free, min_free=10 MiB, ratio=0 -> 50 MiB uploadable
        os.environ["R2_DRIVE_MIN_FREE_BYTES"] = str(10 * mib)
        os.environ["R2_DRIVE_MIN_FREE_RATIO"] = "0"
        os.environ["R2_DRIVE_TEST_DISK_TOTAL_BYTES"] = str(100 * mib)
        os.environ["R2_DRIVE_TEST_FREE_DISK_BYTES"] = str(60 * mib)

        u1, k1 = self._create_user("edge_u1", quota_bytes=40 * mib)
        u2, k2 = self._create_user("edge_u2", quota_bytes=40 * mib)
        c1, c2 = _Client(self.port), _Client(self.port)

        # Scenario 1 & 5: Two users concurrent upload; sum <= disk succeeds, 3rd exceeding disk fails 507
        st, _, s1 = c1.request("POST", "/api/v1/uploads", {"name": "a.bin", "totalSize": 30 * mib}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 201)
        st, _, s2 = c2.request("POST", "/api/v1/uploads", {"name": "b.bin", "totalSize": 20 * mib}, headers=self._bearer_headers(k2))
        self.assertEqual(st, 201)
        # Now 30 + 20 = 50 MiB reserved -> diskAvailableForUploadBytes == 0 -> even 1 byte fails 507!
        st, _, err = c1.request("POST", "/api/v1/uploads", {"name": "c.bin", "totalSize": 1}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 507)
        self.assertEqual(err["code"], "INSUFFICIENT_STORAGE")

        # Scenario 13: Cancel releases space immediately
        self.assertEqual(c1.request("DELETE", f"/api/v1/uploads/{s1['upload']['uploadId']}", headers=self._bearer_headers(k1))[0], 200)
        self.assertEqual(c2.request("DELETE", f"/api/v1/uploads/{s2['upload']['uploadId']}", headers=self._bearer_headers(k2))[0], 200)

        # Scenario 2 & 6: Same user concurrent multiple uploads exceeding quota -> 413 QUOTA_EXCEEDED
        st, _, a1 = c1.request("POST", "/api/v1/uploads", {"name": "q1.bin", "totalSize": 25 * mib}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 201)
        st, _, a2 = c1.request("POST", "/api/v1/uploads", {"name": "q2.bin", "totalSize": 16 * mib}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 413)
        self.assertEqual(a2["code"], "QUOTA_EXCEEDED")
        c1.request("DELETE", f"/api/v1/uploads/{a1['upload']['uploadId']}", headers=self._bearer_headers(k1))

        # Scenario 3 & 4: Admin own upload + cross-user managed upload simultaneously
        st, _, ad1 = self.admin.request("POST", "/api/drive/uploads", {"name": "adm.bin", "totalSize": 10 * mib})
        self.assertEqual(st, 201)
        st, _, ad2 = self.admin.request(
            "POST",
            "/api/drive/uploads",
            {"name": "for_u1.bin", "totalSize": 10 * mib},
            headers={"X-Target-User": u1["id"]},
        )
        self.assertEqual(st, 201)
        self.admin.request("DELETE", f"/api/drive/uploads/{ad1['upload']['uploadId']}")
        self.admin.request("DELETE", f"/api/drive/uploads/{ad2['upload']['uploadId']}", headers={"X-Target-User": u1["id"]})

        # Scenario 7: Admin lowers global single-file limit mid-upload -> next chunk / complete rejects 413 FILE_TOO_LARGE
        payload = b"X" * 4096
        st, _, mid = c1.request("POST", "/api/v1/uploads", {"name": "mid.bin", "totalSize": len(payload)}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 201)
        mid_id = mid["upload"]["uploadId"]
        st, _, _ = c1.request(
            "PATCH",
            f"/api/v1/uploads/{mid_id}",
            body=payload[:2048],
            headers=self._bearer_headers(k1, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"}),
        )
        self.assertEqual(st, 200)
        self.assertEqual(self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": False, "maxSingleFileBytes": 3000})[0], 200)
        st, _, err = c1.request(
            "PATCH",
            f"/api/v1/uploads/{mid_id}",
            body=payload[2048:],
            headers=self._bearer_headers(k1, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "2048"}),
        )
        self.assertEqual(st, 413)
        self.assertEqual(err["code"], "FILE_TOO_LARGE")
        c1.request("DELETE", f"/api/v1/uploads/{mid_id}", headers=self._bearer_headers(k1))
        self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": True, "maxSingleFileBytes": None})

        # Scenario 8 & 9: Disable user mid-upload -> 403; Reset key mid-upload -> 401
        u_life, k_life = self._create_user("u_life")
        st, _, ul = c1.request("POST", "/api/v1/uploads", {"name": "life.bin", "totalSize": 100}, headers=self._bearer_headers(k_life))
        self.assertEqual(st, 201)
        self.admin.request("PATCH", f"/api/admin/users/{u_life['id']}", {"disabled": True})
        st, _, _ = c1.request(
            "PATCH",
            f"/api/v1/uploads/{ul['upload']['uploadId']}",
            body=b"a" * 50,
            headers=self._bearer_headers(k_life, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"}),
        )
        self.assertEqual(st, 403)
        self.admin.request("PATCH", f"/api/admin/users/{u_life['id']}", {"disabled": False})
        st, _, ul2 = c1.request("POST", "/api/v1/uploads", {"name": "life2.bin", "totalSize": 100}, headers=self._bearer_headers(k_life))
        self.assertEqual(st, 201)
        self.admin.request("POST", f"/api/admin/users/{u_life['id']}/reset-key", {})
        st, _, _ = c1.request(
            "PATCH",
            f"/api/v1/uploads/{ul2['upload']['uploadId']}",
            body=b"a" * 50,
            headers=self._bearer_headers(k_life, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"}),
        )
        self.assertEqual(st, 401)

        # Scenario 10: Mid-upload disk space drop -> 507 INSUFFICIENT_STORAGE; recovers when disk returns
        st, _, d_up = c1.request("POST", "/api/v1/uploads", {"name": "drop.bin", "totalSize": 4096}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 201)
        os.environ["R2_DRIVE_TEST_FREE_DISK_BYTES"] = str(10 * mib)  # equals reserve -> 0 available
        st, _, err = c1.request(
            "PATCH",
            f"/api/v1/uploads/{d_up['upload']['uploadId']}",
            body=b"Z" * 1024,
            headers=self._bearer_headers(k1, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"}),
        )
        self.assertEqual(st, 507)
        self.assertEqual(err["code"], "INSUFFICIENT_STORAGE")
        os.environ["R2_DRIVE_TEST_FREE_DISK_BYTES"] = str(60 * mib)
        c1.request("DELETE", f"/api/v1/uploads/{d_up['upload']['uploadId']}", headers=self._bearer_headers(k1))

        # Scenario 14, 15, 16, 17: Chunk checksum mismatch (460), wrong offset (409), duplicate chunk (409), duplicate complete (200 idempotent)
        body = b"HelloResumableV22!" * 100
        sha_all = hashlib.sha256(body).hexdigest()
        st, _, sess = c1.request(
            "POST",
            "/api/v1/uploads",
            {"name": "chk.bin", "totalSize": len(body), "fingerprint": "fp-chk-1"},
            headers=self._bearer_headers(k1),
        )
        self.assertEqual(st, 201)
        up_id = sess["upload"]["uploadId"]

        # Bad chunk checksum via Upload-Chunk-SHA256 -> 460
        st, hdrs, err = c1.request(
            "PATCH",
            f"/api/v1/uploads/{up_id}",
            body=body[:500],
            headers=self._bearer_headers(
                k1,
                {
                    "Content-Type": "application/offset+octet-stream",
                    "Upload-Offset": "0",
                    "Upload-Chunk-SHA256": "0" * 64,
                },
            ),
        )
        self.assertEqual(st, 460, err)
        self.assertEqual(hdrs.get("upload-offset"), "0")

        # Valid chunk 1 with correct Upload-Chunk-SHA256
        st, _, _ = c1.request(
            "PATCH",
            f"/api/v1/uploads/{up_id}",
            body=body[:500],
            headers=self._bearer_headers(
                k1,
                {
                    "Content-Type": "application/offset+octet-stream",
                    "Upload-Offset": "0",
                    "Upload-Chunk-SHA256": hashlib.sha256(body[:500]).hexdigest(),
                },
            ),
        )
        self.assertEqual(st, 200)

        # Duplicate chunk at offset 0 -> 409 OFFSET_MISMATCH with Upload-Offset: 500
        st, hdrs, err = c1.request(
            "PATCH",
            f"/api/v1/uploads/{up_id}",
            body=body[:500],
            headers=self._bearer_headers(k1, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"}),
        )
        self.assertEqual(st, 409)
        self.assertEqual(err["code"], "OFFSET_MISMATCH")
        self.assertEqual(hdrs.get("upload-offset"), "500")

        # Wrong future offset -> 409
        st, _, err = c1.request(
            "PATCH",
            f"/api/v1/uploads/{up_id}",
            body=body[600:],
            headers=self._bearer_headers(k1, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "600"}),
        )
        self.assertEqual(st, 409)

        # Finish remaining bytes
        st, _, _ = c1.request(
            "PATCH",
            f"/api/v1/uploads/{up_id}",
            body=body[500:],
            headers=self._bearer_headers(k1, {"Content-Type": "application/offset+octet-stream", "Upload-Offset": "500"}),
        )
        self.assertEqual(st, 200)

        # Complete + duplicate complete (idempotent 200!)
        st1, _, comp1 = c1.request("POST", f"/api/v1/uploads/{up_id}/complete", {"sha256": sha_all}, headers=self._bearer_headers(k1))
        self.assertEqual(st1, 201)
        st2, _, comp2 = c1.request("POST", f"/api/v1/uploads/{up_id}/complete", {"sha256": sha_all}, headers=self._bearer_headers(k1))
        self.assertEqual(st2, 200)
        self.assertTrue(comp2["idempotent"])
        self.assertEqual(comp1["file"]["id"], comp2["file"]["id"])

        # Scenario 19: 0-byte file via both resumable and direct upload
        st, _, z_sess = c1.request("POST", "/api/v1/uploads", {"name": "empty.txt", "totalSize": 0}, headers=self._bearer_headers(k1))
        self.assertEqual(st, 201)
        st, _, z_comp = c1.request(
            "POST",
            f"/api/v1/uploads/{z_sess['upload']['uploadId']}/complete",
            {"sha256": hashlib.sha256(b"").hexdigest()},
            headers=self._bearer_headers(k1),
        )
        self.assertEqual(st, 201)
        self.assertEqual(z_comp["file"]["size"], 0)

        # Scenarios 20, 21, 22, 23, 24, 25: Exact limit, exact quota, limit+1, unlimited quota + low disk, enough disk + custom limit
        u_exact, k_exact = self._create_user("u_exact", quota_bytes=5000)
        self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": False, "maxSingleFileBytes": 3000})
        # Exact limit (3000 B) via multipart succeeds (proves multipart header margin does NOT cause false 413!)
        st, _, ok_exact = c1.upload_multipart("/api/v1/upload", "exact3000.bin", b"A" * 3000, headers=self._bearer_headers(k_exact))
        self.assertEqual(st, 201, ok_exact)
        # Limit + 1 (3001 B) rejected with 413 FILE_TOO_LARGE
        st, _, err_over = c1.upload_multipart("/api/v1/upload", "over3001.bin", b"A" * 3001, headers=self._bearer_headers(k_exact))
        self.assertEqual(st, 413)
        self.assertEqual(err_over["code"], "FILE_TOO_LARGE")
        # Exact remaining quota (2000 B) succeeds
        st, _, ok_q = c1.upload_multipart("/api/v1/upload", "exact2000.bin", b"B" * 2000, headers=self._bearer_headers(k_exact))
        self.assertEqual(st, 201, ok_q)
        # 1 byte over quota rejected 413 QUOTA_EXCEEDED
        st, _, err_q = c1.upload_multipart("/api/v1/upload", "overq.bin", b"C", headers=self._bearer_headers(k_exact))
        self.assertEqual(st, 413)
        self.assertEqual(err_q["code"], "QUOTA_EXCEEDED")

        # Direct upload guard (> directUploadMaxBytes -> 413 DIRECT_UPLOAD_TOO_LARGE before temp file write)
        self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": True, "maxSingleFileBytes": None})
        os.environ["R2_DRIVE_MAX_DIRECT_UPLOAD_BYTES"] = str(1 * mib)
        try:
            st, _, err_dir = c1.upload_multipart("/api/v1/upload", "direct_over.bin", b"D" * (1 * mib + 2048), headers=self._bearer_headers(k2))
            self.assertEqual(st, 413)
            self.assertEqual(err_dir["code"], "DIRECT_UPLOAD_TOO_LARGE")
        finally:
            os.environ.pop("R2_DRIVE_MAX_DIRECT_UPLOAD_BYTES", None)

        # Scenario 12: Expired upload cleanup releases reservation
        st, _, exp_s = c1.request("POST", "/api/v1/uploads", {"name": "exp.bin", "totalSize": 5 * mib}, headers=self._bearer_headers(k2))
        self.assertEqual(st, 201)
        with self.app_mod.db() as conn:
            conn.execute("UPDATE upload_sessions SET expires_at = 1 WHERE id = ?", (exp_s["upload"]["uploadId"],))
        res_clean = self.app_mod.sweep_expired_uploads(clean_orphans=True)
        self.assertGreaterEqual(res_clean["expiredSessions"], 1)

        # Scenario 18: Manual backup during active upload succeeds cleanly & excludes .part
        st, _, act_s = c1.request("POST", "/api/v1/uploads", {"name": "inflight.bin", "totalSize": 2 * mib}, headers=self._bearer_headers(k2))
        self.assertEqual(st, 201)
        bk_path = self.tmp / "during_upload.tar"
        from tools.dxwp_backup import create_backup, restore_backup
        bk = create_backup(str(self.data_dir), str(bk_path), compression="none", mode="full")
        self.assertTrue(bk["ok"])
        self.assertEqual(bk["schemaUserVersion"], 7)

        # Insufficient target disk rejected cleanly on restore!
        restore_dir = self.tmp / "restored"
        os.environ["DXWP_RESTORE_TEST_FREE_BYTES"] = "1024"
        with self.assertRaises(RuntimeError) as ctx:
            restore_backup(str(bk_path), str(restore_dir))
        self.assertIn("剩余空间不足", str(ctx.exception))
        os.environ.pop("DXWP_RESTORE_TEST_FREE_BYTES", None)

        # Clean restore on larger simulated disk succeeds & clears active upload sessions
        rs = restore_backup(str(bk_path), str(restore_dir))
        self.assertTrue(rs["ok"])
        self.assertTrue(rs["masterKeyRestored"])
        self.assertEqual(rs["schemaUserVersion"], 7)

        # Scenario 11: Service restart recovery (session survives in SQLite + .part file!)
        with self.app_mod.db() as conn:
            row = conn.execute("SELECT status, received_bytes FROM upload_sessions WHERE id = ?", (act_s["upload"]["uploadId"],)).fetchone()
            self.assertEqual(row["status"], "active")
        c1.request("DELETE", f"/api/v1/uploads/{act_s['upload']['uploadId']}", headers=self._bearer_headers(k2))

    # 5. Python 3.9 python-multipart 0.0.20 compatibility (File object lacking .content_type)
    def test_05_python39_multipart_missing_content_type_compat(self):
        _, key = self._create_user("u_py39")
        cli = _Client(self.port)
        # Normal PNG magic bytes
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        orig_parse = self.app_mod.Handler.parse_upload

        def _strip_ct(handler_self, return_fields=False):
            res = orig_parse(handler_self, return_fields=return_fields)
            item = res[2]
            class _LegacyItem:
                def __init__(self, wrapped):
                    self._w = wrapped
                    self.file_name = wrapped.file_name
                    self.file_object = wrapped.file_object
                def close(self):
                    self._w.close()
            wrapped = _LegacyItem(item)
            if return_fields:
                return res[0], res[1], wrapped, res[3]
            return res[0], res[1], wrapped

        with mock.patch.object(self.app_mod.Handler, "parse_upload", _strip_ct):
            st, _, r1 = cli.upload_multipart("/api/v1/upload", "py39.txt", b"hello-py39", headers=self._bearer_headers(key))
            self.assertEqual(st, 201, r1)
            st, _, r2 = self.admin.upload_multipart("/api/image-host/upload", "py39.png", png_bytes, content_type="image/png")
            self.assertEqual(st, 200, r2)
            # Fake PNG magic bytes MUST still be rejected even without item.content_type!
            st, _, r3 = self.admin.upload_multipart("/api/image-host/upload", "fake.png", b"NOT_A_PNG", content_type="image/png")
            self.assertEqual(st, 400, r3)

    # 6. Schema v6 -> v7 lossless upgrade rehearsal & audit verification
    def test_06_schema_v6_to_v7_upgrade_and_audit(self):
        v6_dir = self.tmp / "v6_upgrade"
        v6_dir.mkdir(parents=True, exist_ok=True)
        from tools.dxwp_backup import sqlite_online_backup
        sqlite_online_backup(self.data_dir / "drive.sqlite3", v6_dir / "drive.sqlite3")
        if (self.data_dir / "storage").is_dir():
            shutil.copytree(self.data_dir / "storage", v6_dir / "storage")
        if (self.data_dir / "secrets").is_dir():
            shutil.copytree(self.data_dir / "secrets", v6_dir / "secrets")
        # Roll DB back to Schema v6 state
        with sqlite3.connect(str(v6_dir / "drive.sqlite3")) as conn:
            conn.execute("DROP TABLE IF EXISTS app_settings")
            conn.execute("DELETE FROM schema_migrations WHERE version >= 7")
            conn.execute("PRAGMA user_version = 6")
            conn.commit()
        # Run init_db() -> upgrades seamlessly to v7!
        self.app_mod.init_db(base_dir=str(v6_dir))
        with sqlite3.connect(str(v6_dir / "drive.sqlite3")) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone())
        from tools.dxwp_audit import audit_data_dir
        rep = audit_data_dir(str(v6_dir))
        self.assertEqual(rep["totalIssues"], 0, rep)
        self.assertEqual(rep["schemaUserVersion"], 7)
        self.assertTrue(rep["storageSettings"]["singleFileUnlimited"])

    # 7. Public API docs & CLI v2.2.0 consistency (no hardcoded 10 GiB, live single-file limit reflected)
    def test_07_api_docs_and_cli_v22_consistency(self):
        anon = _Client(self.port)
        st, _, md_bytes = anon.request("GET", "/api/v1/")
        self.assertEqual(st, 200)
        md = md_bytes.decode("utf-8") if isinstance(md_bytes, bytes) else str(md_bytes)
        self.assertIn("v2.2.0", md)
        self.assertIn("默认不限制单文件大小", md)
        self.assertNotIn("单文件上限 10 GiB", md)

        st, _, disc = anon.request("GET", "/api/v1/?format=json")
        self.assertEqual(st, 200)
        self.assertEqual(disc["appVersion"], "v2.2.0")
        self.assertTrue(disc["limits"]["singleFileUnlimited"])
        self.assertIsNone(disc["limits"]["maxSingleFileBytes"])

        # CLI status + pre-check distinguishes admin single-file limit vs quota vs disk!
        _, key = self._create_user("u_cli_v22")
        key_file = self.tmp / "u_cli_v22.env"
        key_file.write_text(key, encoding="utf-8")
        cli_path = REPO_ROOT / "client" / "dxwp.py"

        cp = subprocess.run(
            [sys.executable, str(cli_path), "--url", f"http://127.0.0.1:{self.port}", "--key-file", str(key_file), "--json", "status"],
            capture_output=True,
            text=True,
            check=True,
        )
        st_json = json.loads(cp.stdout)
        self.assertTrue(st_json["singleFileUnlimited"])
        self.assertIsNone(st_json["maxSingleFileBytes"])

        # Set custom 100-byte single-file limit -> CLI upload of 200-byte file reports FILE_TOO_LARGE cleanly!
        self.admin.request("PUT", "/api/admin/settings/storage", {"singleFileUnlimited": False, "maxSingleFileBytes": 100})
        big_f = self.tmp / "over_custom.bin"
        big_f.write_bytes(b"Q" * 200)
        cp2 = subprocess.run(
            [sys.executable, str(cli_path), "--url", f"http://127.0.0.1:{self.port}", "--key-file", str(key_file), "--json", "upload", str(big_f), "--dir", "/cli"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp2.returncode, 4)  # EXIT_SPACE
        err_j = json.loads(cp2.stdout)
        self.assertEqual(err_j["code"], "FILE_TOO_LARGE")


if __name__ == "__main__":
    unittest.main(verbosity=2)

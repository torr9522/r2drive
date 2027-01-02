import http.client
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def url_path(value):
    parsed = urllib.parse.urlsplit(value)
    return parsed.path + (("?" + parsed.query) if parsed.query else "")


class R2DriveHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.port = 18090
        env = os.environ.copy()
        env.update(
            R2_DRIVE_DATA=cls.temp.name,
            R2_DRIVE_HOST="127.0.0.1",
            R2_DRIVE_PORT=str(cls.port),
        )
        cls.server = subprocess.Popen(
            [sys.executable, "app.py"], cwd=ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                status, _, _ = cls.request("GET", "/api/status")
                if status == 200:
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("test server did not start")

        cls.password = secrets.token_urlsafe(18)
        status, headers, body = cls.request(
            "POST", "/api/initialize",
            json.dumps({"username": "admin", "password": cls.password}).encode(),
            {"Content-Type": "application/json"},
        )
        assert status == 200, body
        cls.cookie = headers["set-cookie"].split(";", 1)[0]
        cls.csrf_token = json.loads(body).get("csrfToken", "")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=5)
        cls.temp.cleanup()

    @classmethod
    def request(cls, method, path, body=None, headers=None, authenticated=False, include_csrf=True):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        headers = dict(headers or {})
        if authenticated:
            headers["Cookie"] = cls.cookie
            if include_csrf and method.upper() in ("POST", "PUT", "PATCH", "DELETE") and "X-CSRF-Token" not in headers and "x-csrf-token" not in headers:
                headers["X-CSRF-Token"] = cls.csrf_token
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        payload = response.read()
        result = response.status, {k.lower(): v for k, v in response.getheaders()}, payload
        conn.close()
        return result

    @classmethod
    def api(cls, method, path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        status, response_headers, payload = cls.request(method, path, body, headers, True)
        parsed = json.loads(payload) if payload else None
        return status, response_headers, parsed

    @classmethod
    def upload(cls, path, filename, content, content_type, folder_id="root", conflict_policy=None):
        boundary = "----r2drive-" + uuid.uuid4().hex
        extra = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"conflictPolicy\"\r\n\r\n{conflict_policy}\r\n"
            if conflict_policy else ""
        )
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"folderId\"\r\n\r\n{folder_id}\r\n"
            + extra
            + f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        status, headers, payload = cls.request(
            "POST", path, body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"}, True,
        )
        return status, headers, json.loads(payload)

    def publish_file(self, file_id):
        status, _, data = self.api("PATCH", f"/api/drive/files/{file_id}/public", {"isPublic": True})
        self.assertEqual(status, 200)
        return data

    def publish_folder(self, folder_id):
        status, _, data = self.api("PATCH", f"/api/drive/folders/{folder_id}/public", {"isPublic": True})
        self.assertEqual(status, 200)
        return data

    def test_01_status_auth_and_secure_cookie(self):
        status, _, body = self.request("GET", "/api/me")
        self.assertEqual(status, 401)
        self.assertIn("请先登录", body.decode())
        status, headers, _ = self.request(
            "POST", "/api/login",
            json.dumps({"username": "admin", "password": self.password}).encode(),
            {"Content-Type": "application/json", "X-Forwarded-Proto": "https"},
        )
        self.assertEqual(status, 200)
        self.assertIn("Secure", headers["set-cookie"])

    def test_02_drive_upload_folder_and_range_statistics(self):
        status, _, folder = self.api("POST", "/api/drive/folders", {"name": "docs", "parentId": "root"})
        self.assertEqual(status, 200)
        content = b"0123456789abcdef"
        status, _, uploaded = self.upload("/api/upload", "sample.txt", content, "text/plain", folder["id"])
        self.assertEqual(status, 200)
        self.assertEqual(uploaded["folderId"], folder["id"])

        self.assertFalse(uploaded["isPublic"])
        self.assertIsNone(uploaded["publicUrl"])
        uploaded = self.publish_file(uploaded["id"])
        public_path = url_path(uploaded["publicUrl"])
        status, headers, body = self.request("HEAD", public_path)
        self.assertEqual((status, body), (200, b""))
        self.assertEqual(headers["accept-ranges"], "bytes")
        status, headers, body = self.request("GET", public_path, headers={"Range": "bytes=2-5"})
        self.assertEqual((status, body), (206, b"2345"))
        self.assertEqual(headers["content-range"], "bytes 2-5/16")
        status, _, _ = self.api("PATCH", f"/api/drive/files/{uploaded['id']}", {"downloadLimitBytes": 6})
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", public_path, headers={"Range": "bytes=0-3"})
        self.assertEqual(status, 403)
        self.api("PATCH", f"/api/drive/files/{uploaded['id']}", {"downloadLimitBytes": None})
        status, _, _ = self.request("GET", public_path, headers={"Range": "bytes=99-100"})
        self.assertEqual(status, 416)
        deadline = time.time() + 2
        while time.time() < deadline:
            status, _, files = self.api("GET", f"/api/drive/files?folderId={folder['id']}")
            if files and files[0]["downloadBytes"] >= 4:
                break
            time.sleep(0.02)
        self.assertEqual(files[0]["downloadCount"], 0)
        self.assertEqual(files[0]["downloadBytes"], 4)
        status, _, body = self.request("GET", public_path)
        self.assertEqual((status, body), (200, content))
        deadline = time.time() + 2
        while time.time() < deadline:
            _, _, files = self.api("GET", f"/api/drive/files?folderId={folder['id']}")
            if files and files[0]["downloadCount"] >= 1 and files[0]["downloadBytes"] >= 20:
                break
            time.sleep(0.02)
        self.assertEqual(files[0]["downloadCount"], 1)
        self.assertEqual(files[0]["downloadBytes"], 20)
        self.__class__.drive_file = files[0]
        self.__class__.drive_folder = folder

    def test_03_limit_private_delete_and_legacy_routes(self):
        file_row = self.drive_file
        status, _, renamed_folder = self.api(
            "PATCH", f"/api/drive/folders/{self.drive_folder['id']}", {"name": "renamed-docs"},
        )
        self.assertEqual((status, renamed_folder["name"]), (200, "renamed-docs"))
        status, _, renamed_file = self.api(
            "PATCH", f"/api/drive/files/{file_row['id']}", {"name": "renamed-sample.txt"},
        )
        self.assertEqual((status, renamed_file["name"]), (200, "renamed-sample.txt"))
        self.assertEqual(self.api("DELETE", f"/api/drive/folders/{self.drive_folder['id']}")[0], 409)
        status, _, updated = self.api(
            "PATCH", f"/api/drive/files/{file_row['id']}", {"downloadLimitBytes": 20},
        )
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", url_path(updated["publicUrl"]))
        self.assertEqual(status, 403)
        status, _, private = self.api(
            "PATCH", f"/api/drive/files/{file_row['id']}/public", {"isPublic": False},
        )
        self.assertFalse(private["isPublic"])
        token_path = url_path(file_row["publicUrl"])
        self.assertEqual(self.request("GET", token_path)[0], 404)
        status, _, public = self.api(
            "PATCH", f"/api/drive/files/{file_row['id']}/public", {"isPublic": True},
        )
        self.assertEqual(self.request("GET", url_path(public["shareUrl"]))[0], 200)
        self.assertEqual(self.request("GET", url_path(public["publicUrl"]) + "/sample.txt")[0], 403)
        self.assertEqual(self.api("DELETE", f"/api/drive/files/{file_row['id']}")[0], 200)
        self.assertEqual(self.request("GET", url_path(public["publicUrl"]))[0], 404)

    def test_04_image_validation_and_category_isolation(self):
        status, _, image_folder = self.api("POST", "/api/image-host/folders", {"name": "gallery", "parentId": "root"})
        self.assertEqual(status, 200)
        png = b"\x89PNG\r\n\x1a\n" + b"minimal-test-data"
        status, _, image = self.upload("/api/image-host/upload", "image.png", png, "image/png")
        self.assertEqual(status, 200)
        self.assertEqual(image["fileCategory"], "image_host")
        status, _, error = self.upload("/api/image-host/upload", "bad.png", b"not-png", "image/png")
        self.assertEqual(status, 400)
        self.assertIn("不支持", error["error"])
        self.assertEqual(self.api("PATCH", f"/api/drive/files/{image['id']}", {"name": "escape.png"})[0], 404)
        status, _, moved = self.api(
            "POST", "/api/image-host/files/batch-move", {"ids": [image["id"]], "folderId": image_folder["id"]},
        )
        self.assertEqual((status, moved["moved"]), (200, [image["id"]]))
        status, _, skipped = self.api(
            "POST", "/api/image-host/files/batch-move", {"ids": [image["id"]], "folderId": image_folder["id"]},
        )
        self.assertEqual((status, skipped["skipped"]), (200, [image["id"]]))
        self.assertEqual(
            self.api("POST", "/api/image-host/files/batch-move", {"ids": [image["id"]], "folderId": self.drive_folder["id"]})[0],
            404,
        )
        status, _, listed = self.api("GET", f"/api/image-host/files?folderId={image_folder['id']}")
        self.assertEqual((status, [item["id"] for item in listed]), (200, [image["id"]]))
        status, _, deleted = self.api("POST", "/api/image-host/files/batch-delete", {"ids": [image["id"]]})
        self.assertEqual((status, deleted["deleted"]), (200, [image["id"]]))
        self.assertEqual(self.api("DELETE", f"/api/image-host/folders/{image_folder['id']}")[0], 200)

        db_path = Path(self.temp.name) / "drive.sqlite3"
        with sqlite3.connect(db_path) as conn:
            token = secrets.token_urlsafe(24)
            conn.execute(
                "INSERT INTO folders (id,user_id,parent_id,name,share_token,folder_category,created_at,updated_at) "
                "SELECT ?,id,'root','images',?,'image_host',1,1 FROM users LIMIT 1",
                (str(uuid.uuid4()), token),
            )
        self.assertEqual(self.request("GET", f"/share/folder/{token}")[0], 404)

    def test_05_folder_share_and_nonempty_delete(self):
        folder = self.drive_folder
        content = b"folder-share-download"
        status, _, shared_file = self.upload(
            "/api/upload", "folder-share.txt", content, "text/plain", folder["id"],
        )
        self.assertEqual(status, 200)
        status, _, shared_file = self.api(
            "PATCH", f"/api/drive/files/{shared_file['id']}/public", {"isPublic": True},
        )
        self.assertEqual(status, 200)
        status, _, shared = self.api(
            "PATCH", f"/api/drive/folders/{folder['id']}/public", {"isPublic": True},
        )
        self.assertEqual(status, 200)
        shared_file = self.publish_file(shared_file["id"])
        status, _, body = self.request("GET", url_path(shared["shareUrl"]))
        self.assertEqual(status, 200)
        folder_share_html = body.decode()
        download_path = f"{url_path(shared['shareUrl'])}/file/{shared_file['id']}/download"
        self.assertEqual(folder_share_html.count('class="download-button"'), 1)
        self.assertIn(f'href="{download_path}"', folder_share_html)
        self.assertIn("folder-share.txt", folder_share_html)
        self.assertIn("text/plain", folder_share_html)
        self.assertNotIn("这个文件夹是空的", folder_share_html)
        self.assertEqual(self.request("GET", download_path)[2], content)

        status, _, body = self.request("GET", url_path(shared_file["shareUrl"]))
        self.assertEqual(status, 200)
        single_share_html = body.decode()
        self.assertIn(">下载文件</a>", single_share_html)
        self.assertNotIn('class="download-button"', single_share_html)

        self.assertEqual(self.api("DELETE", f"/api/drive/files/{shared_file['id']}")[0], 200)
        self.assertEqual(self.api("DELETE", f"/api/drive/folders/{folder['id']}")[0], 200)

    def test_06_legacy_database_migration_preserves_rows(self):
        with tempfile.TemporaryDirectory() as data_dir:
            db_path = Path(data_dir) / "drive.sqlite3"
            with sqlite3.connect(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE folders (
                      id TEXT PRIMARY KEY, user_id TEXT NOT NULL, parent_id TEXT NOT NULL,
                      name TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE files (
                      id TEXT PRIMARY KEY, user_id TEXT NOT NULL, folder_id TEXT NOT NULL,
                      name TEXT NOT NULL, storage_path TEXT NOT NULL, size INTEGER NOT NULL,
                      content_type TEXT NOT NULL, is_public INTEGER NOT NULL DEFAULT 0,
                      share_token TEXT UNIQUE, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
                    );
                    INSERT INTO folders VALUES ('old-folder','old-user','root','legacy',1,1);
                    INSERT INTO files VALUES ('old-file','old-user','old-folder','legacy.txt','/tmp/legacy',1,'text/plain',0,NULL,1,1);
                    """
                )
            env = os.environ.copy()
            env["R2_DRIVE_DATA"] = data_dir
            subprocess.run(
                [sys.executable, "-c", "import app; app.init_db()"],
                cwd=ROOT, env=env, check=True,
            )
            with sqlite3.connect(db_path) as conn:
                self.assertEqual(conn.execute("SELECT folder_category FROM folders WHERE id='old-folder'").fetchone()[0], "drive")
                row = conn.execute("SELECT file_category, download_count, download_bytes FROM files WHERE id='old-file'").fetchone()
                self.assertEqual(row, ("drive", 0, 0))
                self.assertEqual(conn.execute("SELECT sort_order FROM folders WHERE id='old-folder'").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT sort_order FROM files WHERE id='old-file'").fetchone()[0], 0)

    def test_07_grouped_sorting_is_scoped_and_persistent(self):
        folders = []
        for name in ("sort-a", "sort-b", "sort-c"):
            status, _, folder = self.api("POST", "/api/drive/folders", {"name": name, "parentId": "root"})
            self.assertEqual(status, 200)
            folders.append(folder)
        status, _, child = self.api("POST", "/api/drive/folders", {"name": "sort-child", "parentId": folders[0]["id"]})
        self.assertEqual(status, 200)

        files = []
        for name in ("sort-1.txt", "sort-2.txt", "sort-3.txt"):
            status, _, row = self.upload("/api/upload", name, name.encode(), "text/plain")
            self.assertEqual(status, 200)
            files.append(row)
        child_files = []
        for name in ("child-1.txt", "child-2.txt"):
            status, _, row = self.upload("/api/upload", name, name.encode(), "text/plain", folders[0]["id"])
            self.assertEqual(status, 200)
            child_files.append(row)

        folder_order = [folders[2]["id"], folders[0]["id"], folders[1]["id"]]
        status, _, result = self.api("POST", "/api/items/reorder", {
            "category": "drive", "itemType": "folder", "parentId": "root", "ids": folder_order,
        })
        self.assertEqual((status, result["ids"]), (200, folder_order))
        file_order = [files[2]["id"], files[0]["id"], files[1]["id"]]
        self.assertEqual(self.api("POST", "/api/items/reorder", {
            "category": "drive", "itemType": "file", "parentId": "root", "ids": file_order,
        })[0], 200)
        child_order = [child_files[1]["id"], child_files[0]["id"]]
        self.assertEqual(self.api("POST", "/api/items/reorder", {
            "category": "drive", "itemType": "file", "parentId": folders[0]["id"], "ids": child_order,
        })[0], 200)

        _, _, listed_folders = self.api("GET", "/api/drive/folders")
        self.assertEqual([row["id"] for row in listed_folders if row["parentId"] == "root"], folder_order)
        _, _, listed_files = self.api("GET", "/api/drive/files?folderId=root")
        self.assertEqual([row["id"] for row in listed_files], file_order)
        _, _, listed_child_files = self.api("GET", f"/api/drive/files?folderId={folders[0]['id']}")
        self.assertEqual([row["id"] for row in listed_child_files], child_order)
        self.assertEqual(self.api("POST", "/api/items/reorder", {
            "category": "drive", "itemType": "file", "parentId": "root", "ids": file_order[:-1],
        })[0], 409)
        self.assertEqual(self.api("POST", "/api/items/reorder", {
            "category": "image_host", "itemType": "file", "parentId": "root", "ids": file_order,
        })[0], 409)

        db_path = Path(self.temp.name) / "drive.sqlite3"
        with sqlite3.connect(db_path) as conn:
            persisted = [row[0] for row in conn.execute(
                "SELECT id FROM files WHERE file_category='drive' AND folder_id='root' ORDER BY sort_order, id"
            )]
        self.assertEqual(persisted, file_order)
        self.__class__.sort_folders = folders
        self.__class__.sort_child = child
        self.__class__.sort_files = files
        self.__class__.sort_child_files = child_files

    def test_08_mixed_move_conflicts_cycles_and_compatibility(self):
        folders = self.sort_folders
        child = self.sort_child
        source = folders[0]
        target = folders[1]
        child_file = self.sort_child_files[0]

        _, _, before_files = self.api("GET", f"/api/drive/files?folderId={source['id']}")
        before = next(row for row in before_files if row["id"] == child_file["id"])
        source = self.publish_folder(source["id"])
        before = self.publish_file(before["id"])
        public_path = url_path(before["publicUrl"])
        status, _, payload = self.request("GET", public_path)
        self.assertEqual((status, payload), (200, b"child-1.txt"))
        deadline = time.time() + 2
        while time.time() < deadline:
            _, _, rows = self.api("GET", f"/api/drive/files?folderId={source['id']}")
            current = next(row for row in rows if row["id"] == before["id"])
            if current["downloadCount"] >= 1:
                break
            time.sleep(0.02)
        self.assertGreaterEqual(current["downloadCount"], 1)
        db_path = Path(self.temp.name) / "drive.sqlite3"
        with sqlite3.connect(db_path) as conn:
            storage_before = conn.execute("SELECT storage_path FROM files WHERE id=?", (before["id"],)).fetchone()[0]

        status, _, moved = self.api("POST", "/api/items/move", {
            "category": "drive",
            "items": [{"type": "folder", "id": source["id"]}, {"type": "file", "id": before["id"]}],
            "folderId": target["id"],
            "conflictPolicy": "cancel",
        })
        self.assertEqual(status, 200)
        self.assertEqual([row["id"] for row in moved["moved"]], [source["id"]])
        self.assertEqual(moved["skipped"][0]["reason"], "covered_by_parent")
        _, _, moved_folders = self.api("GET", "/api/drive/folders")
        moved_source = next(row for row in moved_folders if row["id"] == source["id"])
        self.assertEqual((moved_source["parentId"], moved_source["shareUrl"]), (target["id"], source["shareUrl"]))
        _, _, target_files = self.api("GET", f"/api/drive/files?folderId={source['id']}")
        after = next(row for row in target_files if row["id"] == before["id"])
        self.assertEqual((after["id"], after["publicUrl"], after["downloadCount"]), (before["id"], before["publicUrl"], current["downloadCount"]))
        with sqlite3.connect(db_path) as conn:
            storage_after = conn.execute("SELECT storage_path FROM files WHERE id=?", (before["id"],)).fetchone()[0]
        self.assertEqual(storage_after, storage_before)
        self.assertEqual(self.request("GET", public_path, headers={"Range": "bytes=0-4"})[:1], (206,))
        self.assertEqual(self.request("GET", public_path + "/legacy-name.txt")[0], 200)
        folder_download = url_path(source["shareUrl"]) + f"/file/{before['id']}/download"
        self.assertEqual(self.request("GET", folder_download)[0], 200)
        status, _, moved_out = self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "file", "id": before["id"]}],
            "folderId": "root", "conflictPolicy": "cancel",
        })
        self.assertEqual((status, moved_out["moved"][0]["id"]), (200, before["id"]))
        self.assertEqual(self.request("GET", folder_download)[0], 404)
        self.assertEqual(self.request("GET", public_path)[0], 200)
        self.assertEqual(self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "file", "id": before["id"]}],
            "folderId": source["id"], "conflictPolicy": "cancel",
        })[0], 200)

        status, _, cycle = self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "folder", "id": target["id"]}],
            "folderId": child["id"], "conflictPolicy": "cancel",
        })
        self.assertEqual(status, 200)
        self.assertEqual(cycle["failed"][0]["reason"], "cycle")

        status, _, conflict_target = self.api("POST", "/api/drive/folders", {"name": "conflicts", "parentId": "root"})
        self.assertEqual(status, 200)
        _, _, existing = self.upload("/api/upload", "same.txt", b"target", "text/plain", conflict_target["id"])
        _, _, cancel_source = self.upload("/api/upload", "same.txt", b"source", "text/plain")
        cancel_request = {"category": "drive", "items": [{"type": "file", "id": cancel_source["id"]}], "folderId": conflict_target["id"], "conflictPolicy": "cancel"}
        self.assertEqual(self.api("POST", "/api/items/move", cancel_request)[0], 409)
        _, _, root_after_cancel = self.api("GET", "/api/drive/files?folderId=root")
        self.assertIn(cancel_source["id"], [row["id"] for row in root_after_cancel])
        cancel_request["conflictPolicy"] = "skip"
        status, _, skipped = self.api("POST", "/api/items/move", cancel_request)
        self.assertEqual((status, skipped["skipped"][0]["reason"]), (200, "name_conflict"))
        cancel_request["conflictPolicy"] = "rename"
        status, _, renamed = self.api("POST", "/api/items/move", cancel_request)
        self.assertEqual((status, renamed["moved"][0]["name"]), (200, "same (1).txt"))
        _, _, conflict_files = self.api("GET", f"/api/drive/files?folderId={conflict_target['id']}")
        self.assertEqual([row["id"] for row in conflict_files][-2:], [existing["id"], cancel_source["id"]])

        _, _, rollback_file = self.upload("/api/upload", "rollback.txt", b"rollback", "text/plain")
        _, _, second_conflict = self.upload("/api/upload", "same.txt", b"second", "text/plain")
        self.assertEqual(self.api("POST", "/api/items/move", {
            "category": "drive",
            "items": [{"type": "file", "id": rollback_file["id"]}, {"type": "file", "id": second_conflict["id"]}],
            "folderId": conflict_target["id"], "conflictPolicy": "cancel",
        })[0], 409)
        _, _, root_after_rollback = self.api("GET", "/api/drive/files?folderId=root")
        self.assertTrue({rollback_file["id"], second_conflict["id"]}.issubset({row["id"] for row in root_after_rollback}))
        status, _, same_folder = self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "file", "id": rollback_file["id"]}],
            "folderId": "root", "conflictPolicy": "skip",
        })
        self.assertEqual((status, same_folder["skipped"][0]["reason"]), (200, "same_folder"))
        self.assertEqual(self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "file", "id": rollback_file["id"]}],
            "folderId": "missing-folder", "conflictPolicy": "skip",
        })[0], 404)
        status, _, missing_source = self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "file", "id": "missing-file"}],
            "folderId": "root", "conflictPolicy": "skip",
        })
        self.assertEqual((status, missing_source["failed"][0]["reason"]), (200, "not_found"))

        _, _, folder_conflict_target = self.api("POST", "/api/drive/folders", {"name": "folder-target", "parentId": "root"})
        _, _, target_named = self.api("POST", "/api/drive/folders", {"name": "duplicate-folder", "parentId": folder_conflict_target["id"]})
        _, _, source_named = self.api("POST", "/api/drive/folders", {"name": "duplicate-folder", "parentId": "root"})
        status, _, renamed_folder = self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "folder", "id": source_named["id"]}],
            "folderId": folder_conflict_target["id"], "conflictPolicy": "rename",
        })
        self.assertEqual((status, renamed_folder["moved"][0]["name"]), (200, "duplicate-folder (1)"))
        self.assertNotEqual(target_named["id"], source_named["id"])

        status, _, image_folder = self.api("POST", "/api/image-host/folders", {"name": "image-only", "parentId": "root"})
        self.assertEqual(status, 200)
        self.assertEqual(self.api("POST", "/api/items/move", {
            "category": "drive", "items": [{"type": "file", "id": existing["id"]}],
            "folderId": image_folder["id"], "conflictPolicy": "skip",
        })[0], 404)

    def test_09_image_folder_move_and_sorting(self):
        status, _, first = self.api("POST", "/api/image-host/folders", {"name": "gallery-a", "parentId": "root"})
        self.assertEqual(status, 200)
        status, _, second = self.api("POST", "/api/image-host/folders", {"name": "gallery-b", "parentId": "root"})
        self.assertEqual(status, 200)
        status, _, nested = self.api("POST", "/api/image-host/folders", {"name": "nested", "parentId": first["id"]})
        self.assertEqual(status, 200)
        png = b"\x89PNG\r\n\x1a\n" + b"move-image"
        status, _, image = self.upload("/api/image-host/upload", "move.png", png, "image/png", nested["id"])
        self.assertEqual(status, 200)
        status, _, result = self.api("POST", "/api/items/move", {
            "category": "image_host", "items": [{"type": "folder", "id": nested["id"]}, {"type": "file", "id": image["id"]}],
            "folderId": second["id"], "conflictPolicy": "cancel",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["moved"][0]["id"], nested["id"])
        self.assertEqual(result["skipped"][0]["reason"], "covered_by_parent")
        self.assertEqual(self.request("GET", url_path(image["publicUrl"]))[0], 200)
        _, _, all_folders = self.api("GET", "/api/image-host/folders")
        root_ids = [row["id"] for row in all_folders if row["parentId"] == "root"]
        reversed_ids = list(reversed(root_ids))
        self.assertEqual(self.api("POST", "/api/items/reorder", {
            "category": "image_host", "itemType": "folder", "parentId": "root", "ids": reversed_ids,
        })[0], 200)
        _, _, all_folders = self.api("GET", "/api/image-host/folders")
        self.assertEqual([row["id"] for row in all_folders if row["parentId"] == "root"], reversed_ids)

    def test_10_root_guards_input_validation_and_public_method_gate(self):
        self.assertEqual(self.api("PATCH", "/api/drive/folders/root", {"name": "hack"})[0], 400)
        self.assertEqual(self.api("PATCH", "/api/drive/folders/root/public", {"isPublic": True})[0], 400)
        self.assertEqual(self.api("PATCH", "/api/image-host/folders/root", {"name": "hack"})[0], 400)
        self.assertEqual(self.api("POST", "/api/drive/folders", ["not-an-object"])[0], 400)
        self.assertEqual(self.api("POST", "/api/drive/folders", {"name": 12345})[0], 400)
        self.assertEqual(self.api("POST", "/api/drive/folders", {"name": "   "})[0], 400)
        status, _, uploaded = self.upload("/api/upload", "gate-check.txt", b"hello", "text/plain")
        self.assertEqual(status, 200)
        uploaded = self.publish_file(uploaded["id"])
        pub_path = url_path(uploaded["publicUrl"])
        self.assertEqual(self.request("GET", pub_path)[0], 200)
        self.assertEqual(self.request("HEAD", pub_path)[0], 200)
        self.assertEqual(self.request("POST", pub_path)[0], 405)
        self.assertEqual(self.request("DELETE", pub_path)[0], 405)
        self.assertEqual(self.api("DELETE", f"/api/drive/files/{uploaded['id']}")[0], 200)

    def test_11_share_token_idempotency_whitespace_and_proxy_origin(self):
        content = b"share-idempotent-payload"
        status, _, uploaded = self.upload("/api/upload", "测试 #1 & 2.txt", content, "text/plain")
        self.assertEqual(status, 200)
        self.assertFalse(uploaded["isPublic"])
        uploaded = self.publish_file(uploaded["id"])
        orig_share = url_path(uploaded["shareUrl"])
        orig_pub = url_path(uploaded["publicUrl"])

        # Repeated PATCH {isPublic: true} on already-public file must preserve active token
        status, _, repeated = self.api("PATCH", f"/api/drive/files/{uploaded['id']}/public", {"isPublic": True})
        self.assertEqual(status, 200)
        self.assertEqual(url_path(repeated["shareUrl"]), orig_share)
        self.assertEqual(url_path(repeated["publicUrl"]), orig_pub)
        self.assertEqual(self.request("GET", orig_share)[0], 200)
        self.assertEqual(self.request("GET", orig_share + "%20")[0], 200)
        self.assertEqual(self.request("GET", orig_pub + "%20")[0], 200)

        # Multi-hop X-Forwarded-Proto & X-Forwarded-Host must normalize cleanly
        status, _, body = self.request(
            "GET", "/api/drive/files?folderId=root",
            headers={"X-Forwarded-Proto": "https, http", "X-Forwarded-Host": "drive.example.com, proxy.local"},
            authenticated=True,
        )
        self.assertEqual(status, 200)
        rows = json.loads(body)
        matched = next(r for r in rows if r["id"] == uploaded["id"])
        self.assertTrue(matched["shareUrl"].startswith("https://drive.example.com/share/"))
        self.assertTrue(matched["publicUrl"].startswith("https://drive.example.com/public/"))

        # Browser HTML 404 for invalid share page vs private revocation
        status, headers, body = self.request("GET", "/share/nonexistent-token", headers={"Accept": "text/html"})
        self.assertEqual(status, 404)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn("分享链接不存在或已失效", body.decode())

        # Private -> Public MUST still rotate token so old link stays 404
        self.assertEqual(self.api("PATCH", f"/api/drive/files/{uploaded['id']}/public", {"isPublic": False})[0], 200)
        self.assertEqual(self.request("GET", orig_share)[0], 404)
        self.assertEqual(self.request("GET", orig_pub)[0], 404)
        status, _, republished = self.api("PATCH", f"/api/drive/files/{uploaded['id']}/public", {"isPublic": True})
        self.assertEqual(status, 200)
        self.assertNotEqual(url_path(republished["shareUrl"]), orig_share)
        self.assertEqual(self.request("GET", orig_share)[0], 404)
        self.assertEqual(self.request("GET", url_path(republished["shareUrl"]))[0], 200)
        self.assertEqual(self.api("DELETE", f"/api/drive/files/{uploaded['id']}")[0], 200)

    def test_12_dx_wp_brand_favicon_share_types_and_small_limits(self):
        status, _, body = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["siteName"], "dx-wp")

        status, headers, body = self.request("GET", "/favicon.svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", headers["content-type"])
        self.assertIn(b"<svg", body)

        status, _, uploaded = self.upload("/api/upload", "archive_test.zip", b"PK\x03\x04fakezip", "application/zip")
        self.assertEqual(status, 200)
        uploaded = self.publish_file(uploaded["id"])
        status, _, share_html = self.request("GET", url_path(uploaded["shareUrl"]))
        self.assertEqual(status, 200)
        decoded = share_html.decode()
        self.assertIn("dx-wp", decoded)
        self.assertIn("ZIP 压缩包", decoded)
        self.assertIn("application/zip", decoded)
        self.assertIn(">下载文件</a>", decoded)

        # Verify small non-zero byte limit (e.g. 5120 bytes = 5 KB) is persisted accurately
        status, _, updated = self.api("PATCH", f"/api/drive/files/{uploaded['id']}", {"downloadLimitBytes": 5120})
        self.assertEqual((status, updated["downloadLimitBytes"]), (200, 5120))
        self.assertEqual(self.api("DELETE", f"/api/drive/files/{uploaded['id']}")[0], 200)



    def test_13_csrf_rate_limit_and_security_headers(self):
        # 1. Security headers on SPA, API, and share pages
        status, spa_headers, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(spa_headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(spa_headers.get("x-frame-options"), "DENY")
        self.assertEqual(spa_headers.get("referrer-policy"), "same-origin")
        self.assertIn("frame-ancestors 'none'", spa_headers.get("content-security-policy", ""))
        self.assertIn("object-src 'none'", spa_headers.get("content-security-policy", ""))

        # 2. Missing/invalid CSRF token rejected with 403 on state-changing authenticated API
        status, _, body = self.request(
            "POST", "/api/drive/folders",
            json.dumps({"name": "csrf-blocked", "parentId": "root"}).encode(),
            {"Content-Type": "application/json"},
            authenticated=True,
            include_csrf=False,
        )
        self.assertEqual(status, 403)
        self.assertIn("安全校验失败", body.decode())

        status, _, _ = self.request(
            "POST", "/api/drive/folders",
            json.dumps({"name": "csrf-wrong", "parentId": "root"}).encode(),
            {"Content-Type": "application/json", "X-CSRF-Token": "wrong-token"},
            authenticated=True,
            include_csrf=False,
        )
        self.assertEqual(status, 403)

        # 3. Cross-origin Origin & Sec-Fetch-Site rejected with 403 even with valid CSRF token
        status, _, _ = self.request(
            "POST", "/api/drive/folders",
            json.dumps({"name": "csrf-origin", "parentId": "root"}).encode(),
            {"Content-Type": "application/json", "Origin": "https://evil.example"},
            authenticated=True,
        )
        self.assertEqual(status, 403)

        status, _, _ = self.request(
            "POST", "/api/drive/folders",
            json.dumps({"name": "csrf-fetch-site", "parentId": "root"}).encode(),
            {"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
            authenticated=True,
        )
        self.assertEqual(status, 403)

        # 4. Share page has strict zero-script CSP and no-referrer
        status, _, f = self.upload("/api/upload", "csp-check.txt", b"hello-csp", "text/plain")
        self.assertEqual(status, 200)
        f = self.publish_file(f["id"])
        status, sh_hdrs, _ = self.request("GET", url_path(f["shareUrl"]))
        self.assertEqual(status, 200)
        self.assertEqual(sh_hdrs.get("referrer-policy"), "no-referrer")
        self.assertIn("default-src 'none'", sh_hdrs.get("content-security-policy", ""))
        self.assertNotIn("script-src", sh_hdrs.get("content-security-policy", ""))
        status, _, _ = self.api("DELETE", f"/api/drive/files/{f['id']}")
        self.assertEqual(status, 200)

        # 5. Legacy session with NULL csrf_token upgrades seamlessly on /api/me
        db_path = Path(self.temp.name) / "drive.sqlite3"
        legacy_tok = secrets.token_urlsafe(32)
        import hashlib
        with sqlite3.connect(db_path) as conn:
            uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()[0]
            conn.execute(
                "INSERT INTO sessions (id, user_id, token_hash, csrf_token, expires_at, created_at) VALUES (?, ?, ?, NULL, ?, ?)",
                (str(uuid.uuid4()), uid, hashlib.sha256(legacy_tok.encode()).hexdigest(), int(time.time()) + 3600, int(time.time())),
            )
        status, _, me_raw = self.request("GET", "/api/me", headers={"Cookie": f"r2_drive_session={legacy_tok}"})
        self.assertEqual(status, 200)
        upgraded_csrf = json.loads(me_raw)["csrfToken"]
        self.assertTrue(len(upgraded_csrf) >= 20)
        status, _, _ = self.request("POST", "/api/logout", headers={"Cookie": f"r2_drive_session={legacy_tok}", "X-CSRF-Token": upgraded_csrf})
        self.assertEqual(status, 200)

        # 6. Login failure rate limiting in isolated fast-cooldown server (never locks out different IP!)
        with tempfile.TemporaryDirectory() as rl_dir:
            rl_port = 18092
            env = os.environ.copy()
            env.update(
                R2_DRIVE_DATA=rl_dir,
                R2_DRIVE_HOST="127.0.0.1",
                R2_DRIVE_PORT=str(rl_port),
                R2_DRIVE_LOGIN_MAX_ATTEMPTS="3",
                R2_DRIVE_LOGIN_WINDOW_SEC="60",
                R2_DRIVE_LOGIN_COOLDOWN_SEC="2",
            )
            proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                def rl_req(method, path, data=None, extra=None):
                    c = http.client.HTTPConnection("127.0.0.1", rl_port, timeout=10)
                    h = {"Content-Type": "application/json"}
                    if extra:
                        h.update(extra)
                    c.request(method, path, body=json.dumps(data).encode() if data is not None else None, headers=h)
                    r = c.getresponse()
                    raw = r.read()
                    rh = {k.lower(): v for k, v in r.getheaders()}
                    c.close()
                    return r.status, rh, raw

                deadline = time.time() + 10
                while time.time() < deadline:
                    try:
                        if rl_req("GET", "/api/status")[0] == 200:
                            break
                    except OSError:
                        time.sleep(0.05)

                pw = secrets.token_urlsafe(16)
                self.assertEqual(rl_req("POST", "/api/initialize", {"username": "admin", "password": pw})[0], 200)
                # 3 failed attempts from attacker IP
                for _ in range(3):
                    s, _, _ = rl_req("POST", "/api/login", {"username": "admin", "password": "wrong-password"}, {"X-Forwarded-For": "203.0.113.10"})
                    self.assertEqual(s, 401)
                # 4th attempt from attacker IP -> 429 with Retry-After
                s, rh, body = rl_req("POST", "/api/login", {"username": "admin", "password": pw}, {"X-Forwarded-For": "203.0.113.10"})
                self.assertEqual(s, 429)
                self.assertTrue(int(rh.get("retry-after", "0")) >= 1)
                self.assertIn("登录失败次数过多", body.decode())
                # Admin from a different IP is NOT locked out!
                s_other, _, _ = rl_req("POST", "/api/login", {"username": "admin", "password": pw}, {"X-Forwarded-For": "198.51.100.25"})
                self.assertEqual(s_other, 200)
                # After cooldown expires, attacker IP auto-recovers
                time.sleep(2.2)
                s_rec, _, _ = rl_req("POST", "/api/login", {"username": "admin", "password": pw}, {"X-Forwarded-For": "203.0.113.10"})
                self.assertEqual(s_rec, 200)
            finally:
                proc.terminate()
                proc.wait(timeout=5)



    def test_14_unified_name_conflicts_and_legacy_duplicates(self):
        # 1. Duplicate folder creation blocked in same parent, allowed in different parent & different category
        status, _, root_a = self.api("POST", "/api/drive/folders", {"name": "dup-folder", "parentId": "root"})
        self.assertEqual(status, 200)
        status, _, err = self.api("POST", "/api/drive/folders", {"name": "dup-folder", "parentId": "root"})
        self.assertEqual(status, 409)
        self.assertIn("同名文件夹", err["error"])
        # Allowed in different parent
        status, _, child_a = self.api("POST", "/api/drive/folders", {"name": "dup-folder", "parentId": root_a["id"]})
        self.assertEqual(status, 200)
        # Allowed in image_host category, and image_host folder has NULL share_token
        status, _, img_a = self.api("POST", "/api/image-host/folders", {"name": "dup-folder", "parentId": "root"})
        self.assertEqual(status, 200)
        status, _, _ = self.api("POST", "/api/image-host/folders", {"name": "dup-folder", "parentId": "root"})
        self.assertEqual(status, 409)
        with sqlite3.connect(Path(self.temp.name) / "drive.sqlite3") as conn:
            tok = conn.execute("SELECT share_token FROM folders WHERE id = ?", (img_a["id"],)).fetchone()[0]
            self.assertIsNone(tok)

        # 2. Folder rename: self-rename OK, conflict -> 409 preserving ID/token/sortOrder
        status, _, root_b = self.api("POST", "/api/drive/folders", {"name": "dup-folder-b", "parentId": "root"})
        self.assertEqual(status, 200)
        status, _, same_f = self.api("PATCH", f"/api/drive/folders/{root_b['id']}", {"name": "dup-folder-b"})
        self.assertEqual(status, 200)
        self.assertEqual(same_f["shareUrl"], root_b["shareUrl"])
        status, _, _ = self.api("PATCH", f"/api/drive/folders/{root_b['id']}", {"name": "dup-folder"})
        self.assertEqual(status, 409)

        # 3. File upload conflicts: cancel -> 409, skip -> skipped without overwriting, rename -> "test (1).zip"
        status, _, f1 = self.upload("/api/upload", "test.zip", b"orig-zip-1", "application/zip", folder_id=root_a["id"], conflict_policy="cancel")
        self.assertEqual(status, 200)
        status, _, err = self.upload("/api/upload", "test.zip", b"new-zip-2", "application/zip", folder_id=root_a["id"], conflict_policy="cancel")
        self.assertEqual(status, 409)
        status, _, skip_res = self.upload("/api/upload", "test.zip", b"new-zip-2", "application/zip", folder_id=root_a["id"], conflict_policy="skip")
        self.assertEqual(status, 200)
        self.assertTrue(skip_res.get("skipped"))
        status, _, f2 = self.upload("/api/upload", "test.zip", b"new-zip-2", "application/zip", folder_id=root_a["id"], conflict_policy="rename")
        self.assertEqual(status, 200)
        self.assertEqual(f2["name"], "test (1).zip")
        status, _, f3 = self.upload("/api/upload", "test.zip", b"new-zip-3", "application/zip", folder_id=root_a["id"], conflict_policy="auto_rename")
        self.assertEqual(status, 200)
        self.assertEqual(f3["name"], "test (2).zip")
        # Original file content & share token untouched
        f1 = self.publish_file(f1["id"])
        s_dl, _, orig_body = self.request("GET", url_path(f1["publicUrl"]))
        self.assertEqual(s_dl, 200)
        self.assertEqual(orig_body, b"orig-zip-1")

        # 4. File rename: self-rename OK, conflict -> 409 preserving ID/token/sortOrder
        status, _, self_ren = self.api("PATCH", f"/api/drive/files/{f2['id']}", {"name": "test (1).zip"})
        self.assertEqual(status, 200)
        self.assertEqual(self_ren["shareUrl"], f2["shareUrl"])
        self.assertEqual(self_ren["sortOrder"], f2["sortOrder"])
        status, _, _ = self.api("PATCH", f"/api/drive/files/{f2['id']}", {"name": "test.zip"})
        self.assertEqual(status, 409)

        # 5. Legacy duplicate filenames in SQLite remain readable & intact (no silent deletion/crash)
        db_path = Path(self.temp.name) / "drive.sqlite3"
        storage_dir = Path(self.temp.name) / "storage"
        with sqlite3.connect(db_path) as conn:
            uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()[0]
            legacy_ids = []
            for idx in range(2):
                fid = str(uuid.uuid4())
                sp = storage_dir / uid / f"{fid}-legacy.txt"
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_bytes(f"legacy-{idx}".encode())
                conn.execute(
                    "INSERT INTO files (id, user_id, folder_id, name, storage_path, size, content_type, is_public, share_token, file_category, sort_order, created_at, updated_at) VALUES (?, ?, ?, 'legacy-dup.txt', ?, 8, 'text/plain', 1, ?, 'drive', ?, ?, ?)",
                    (fid, uid, child_a["id"], str(sp), secrets.token_urlsafe(16), idx, int(time.time()), int(time.time())),
                )
                legacy_ids.append(fid)
        status, _, listed = self.api("GET", f"/api/drive/files?folderId={child_a['id']}")
        self.assertEqual(status, 200)
        self.assertEqual([x["name"] for x in listed], ["legacy-dup.txt", "legacy-dup.txt"])
        # Cleanup
        for fid in legacy_ids + [f1["id"], f2["id"], f3["id"]]:
            self.api("DELETE", f"/api/drive/files/{fid}")
        for did in [child_a["id"], root_a["id"], root_b["id"]]:
            self.api("DELETE", f"/api/drive/folders/{did}")
        self.api("DELETE", f"/api/image-host/folders/{img_a['id']}")



    def test_15_schema_migrations_readonly_audit_and_disaster_recovery(self):
        # 1. Verify schema_migrations & PRAGMA user_version on running DB
        db_path = Path(self.temp.name) / "drive.sqlite3"
        with sqlite3.connect(db_path) as conn:
            uv = conn.execute("PRAGMA user_version").fetchone()[0]
            migs = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        self.assertEqual(uv, 7)
        self.assertEqual(migs, [1, 2, 3, 4, 5, 6, 7])

        # 2. Verify read-only audit detects synthetic anomalies without modifying DB
        with tempfile.TemporaryDirectory() as bad_dir:
            bad_base = Path(bad_dir)
            bad_db = bad_base / "drive.sqlite3"
            bad_storage = bad_base / "storage" / "u1"
            bad_storage.mkdir(parents=True, exist_ok=True)
            real_file = bad_storage / "f1-ok.txt"
            real_file.write_bytes(b"hello")
            orphan_file = bad_storage / "orphan.bin"
            orphan_file.write_bytes(b"orphan")
            stray_tmp = bad_storage / "upload.tmp"
            stray_tmp.write_bytes(b"partial")

            with sqlite3.connect(bad_db) as conn:
                conn.executescript(
                    """
                    CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT, password_hash TEXT, salt TEXT, role TEXT, disabled INTEGER, created_at INTEGER);
                    CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT, token_hash TEXT, csrf_token TEXT, expires_at INTEGER, created_at INTEGER);
                    CREATE TABLE folders (id TEXT PRIMARY KEY, user_id TEXT, parent_id TEXT, name TEXT, share_token TEXT, folder_category TEXT, sort_order INTEGER, created_at INTEGER, updated_at INTEGER);
                    CREATE TABLE files (id TEXT PRIMARY KEY, user_id TEXT, folder_id TEXT, name TEXT, storage_path TEXT, size INTEGER, content_type TEXT, download_count INTEGER, download_bytes INTEGER, download_limit_bytes INTEGER, is_public INTEGER, share_token TEXT, file_category TEXT, sort_order INTEGER, created_at INTEGER, updated_at INTEGER);
                    INSERT INTO users VALUES ('u1','admin','h','s','admin',0,1);
                    INSERT INTO folders VALUES ('cyc1','u1','cyc2','c1','t1','drive',0,1,1);
                    INSERT INTO folders VALUES ('cyc2','u1','cyc1','c2','t2','drive',0,1,1);
                    INSERT INTO folders VALUES ('imgd','u1','root','img','tok','image_host',0,1,1);
                    INSERT INTO files VALUES ('f1','u1','imgd','ok.txt',?,999,'text/plain',0,0,NULL,1,'','drive',0,1,1);
                    INSERT INTO files VALUES ('f2','u1','missing_dir','gone.txt','/nonexistent/gone.txt',5,'text/plain',0,0,NULL,0,'leftover','drive',0,1,1);
                    """
                    ,
                )
                conn.execute("UPDATE files SET storage_path = ? WHERE id = 'f1'", (str(real_file),))
            import hashlib
            before_sha = hashlib.sha256(bad_db.read_bytes()).hexdigest()
            audit_proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "dxwp_audit.py"), "--data-dir", str(bad_base), "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(audit_proc.returncode, 2, audit_proc.stdout + audit_proc.stderr)
            report = json.loads(audit_proc.stdout)
            self.assertTrue(report["readOnly"])
            self.assertEqual(len(report["issues"]["missing_disk_files"]), 1)
            self.assertGreaterEqual(len(report["issues"]["orphan_disk_files"]), 1)
            self.assertEqual(len(report["issues"]["size_mismatches"]), 1)
            self.assertEqual(len(report["issues"]["folder_cycles"]), 1)
            self.assertEqual(len(report["issues"]["category_mismatches"]), 1)
            self.assertGreaterEqual(len(report["issues"]["share_state_anomalies"]), 2)
            self.assertEqual(len(report["issues"]["stray_temp_files"]), 1)
            self.assertEqual(hashlib.sha256(bad_db.read_bytes()).hexdigest(), before_sha)
            self.assertTrue(orphan_file.exists())

        # 3. Full isolated Disaster Recovery test (Source -> Backup -> Blank Restore -> Independent Boot & Verify)
        with tempfile.TemporaryDirectory() as dr_root:
            dr_root_p = Path(dr_root)
            src_dir = dr_root_p / "source-data"
            bak_file = dr_root_p / "dxwp-dr-backup.tar.gz"
            dst_dir = dr_root_p / "restored-data"

            def start_instance(data_dir, port):
                env = os.environ.copy()
                env.update(R2_DRIVE_DATA=str(data_dir), R2_DRIVE_HOST="127.0.0.1", R2_DRIVE_PORT=str(port))
                p = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                dl = time.time() + 10
                while time.time() < dl:
                    try:
                        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        c.request("GET", "/api/status")
                        if c.getresponse().status == 200:
                            c.close()
                            return p
                        c.close()
                    except OSError:
                        time.sleep(0.05)
                p.terminate()
                raise RuntimeError(f"instance on {port} failed to start")

            def call_inst(port, method, path, body=None, headers=None):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.request(method, path, body=body, headers=headers or {})
                r = c.getresponse()
                raw = r.read()
                rh = {k.lower(): v for k, v in r.getheaders()}
                c.close()
                return r.status, rh, raw

            def mp_upload(port, cookie, csrf, ep, fname, data, ctype, fid="root"):
                b = "----dr-" + uuid.uuid4().hex
                body = (
                    f"--{b}\r\nContent-Disposition: form-data; name=\"folderId\"\r\n\r\n{fid}\r\n"
                    f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{fname}\"\r\n"
                    f"Content-Type: {ctype}\r\n\r\n"
                ).encode() + data + f"\r\n--{b}--\r\n".encode()
                return call_inst(port, "POST", ep, body, {"Content-Type": f"multipart/form-data; boundary={b}", "Cookie": cookie, "X-CSRF-Token": csrf})

            import base64, hashlib
            png_bytes = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
            dr_pw = secrets.token_urlsafe(16)
            src_proc = start_instance(src_dir, 18094)
            try:
                s, rh, raw = call_inst(18094, "POST", "/api/initialize", json.dumps({"username": "dradmin", "password": dr_pw}).encode(), {"Content-Type": "application/json"})
                self.assertEqual(s, 200)
                cookie = rh["set-cookie"].split(";", 1)[0]
                csrf = json.loads(raw)["csrfToken"]
                ah = {"Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf}

                # Multi-level folders + Chinese/special files + image + manual sort + download stats + traffic limit
                _, _, r_d1 = call_inst(18094, "POST", "/api/drive/folders", json.dumps({"name": "工作归档", "parentId": "root"}).encode(), ah)
                d1 = json.loads(r_d1)
                _, _, r_d2 = call_inst(18094, "POST", "/api/drive/folders", json.dumps({"name": "子目录 #1", "parentId": d1["id"]}).encode(), ah)
                d2 = json.loads(r_d2)
                f1_bytes = b"dx-wp disaster recovery payload 0123456789"
                f2_bytes = b"second file payload for sort order check"
                _, _, r_f1 = mp_upload(18094, cookie, csrf, "/api/upload", "中文报告 & 测试.txt", f1_bytes, "text/plain", d2["id"])
                f1 = json.loads(r_f1)
                _, _, r_f2 = mp_upload(18094, cookie, csrf, "/api/upload", "second.txt", f2_bytes, "text/plain", d2["id"])
                f2 = json.loads(r_f2)
                # Manual reorder: f2 before f1
                s_ro, _, _ = call_inst(18094, "POST", "/api/items/reorder", json.dumps({"category": "drive", "itemType": "file", "parentId": d2["id"], "ids": [f2["id"], f1["id"]]}).encode(), ah)
                self.assertEqual(s_ro, 200)
                # Set traffic limit & trigger 1 real download for stats
                s_lm, _, _ = call_inst(18094, "PATCH", f"/api/drive/files/{f1['id']}", json.dumps({"downloadLimitBytes": 51200}).encode(), ah)
                self.assertEqual(s_lm, 200)
                _, _, r_d1p = call_inst(18094, "PATCH", f"/api/drive/folders/{d1['id']}/public", json.dumps({"isPublic": True}).encode(), ah)
                d1 = json.loads(r_d1p)
                _, _, r_f1p = call_inst(18094, "PATCH", f"/api/drive/files/{f1['id']}/public", json.dumps({"isPublic": True}).encode(), ah)
                f1 = json.loads(r_f1p)
                s_dl, _, dl_body = call_inst(18094, "GET", url_path(f1["publicUrl"]))
                self.assertEqual(s_dl, 200)
                self.assertEqual(dl_body, f1_bytes)
                # Wait briefly for finally download stat commit
                for _ in range(40):
                    _, _, flist = call_inst(18094, "GET", f"/api/drive/files?folderId={d2['id']}", headers={"Cookie": cookie})
                    cur = [x for x in json.loads(flist) if x["id"] == f1["id"]][0]
                    if cur["downloadCount"] >= 1:
                        break
                    time.sleep(0.05)
                # Image host upload
                s_im, _, r_im = mp_upload(18094, cookie, csrf, "/api/image-host/upload", "dr-logo.png", png_bytes, "image/png", "root")
                self.assertEqual(s_im, 200)
                im = json.loads(r_im)

                # Run manual backup while source is active (WAL + Online Backup API!)
                bak_proc = subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(src_dir), "--output", str(bak_file)],
                    capture_output=True, text=True, check=True,
                )
                bak_info = json.loads(bak_proc.stdout)
                self.assertTrue(bak_info["ok"])
                self.assertEqual(bak_info["counts"]["files"], 3)
            finally:
                src_proc.terminate()
                src_proc.wait(timeout=5)
                if src_proc.stdout:
                    src_proc.stdout.close()
                if src_proc.stderr:
                    src_proc.stderr.close()

            # Remove source directory completely to prove zero hidden dependency on original data!
            shutil.rmtree(src_dir)

            # Verify restore refuses non-empty target by default
            non_empty = dr_root_p / "non-empty"
            non_empty.mkdir()
            (non_empty / "keep.txt").write_text("safe", encoding="utf-8")
            refused = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "restore", "--backup", str(bak_file), "--target-dir", str(non_empty)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual((non_empty / "keep.txt").read_text(encoding="utf-8"), "safe")

            # Restore into brand-new blank directory
            res_proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "restore", "--backup", str(bak_file), "--target-dir", str(dst_dir)],
                capture_output=True, text=True, check=True,
            )
            res_info = json.loads(res_proc.stdout)
            self.assertTrue(res_info["ok"])
            self.assertEqual(res_info["verifiedFiles"], 3)

            # Read-only audit on restored dir must report 0 anomalies
            clean_audit = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "dxwp_audit.py"), "--data-dir", str(dst_dir), "--json"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(json.loads(clean_audit.stdout)["totalIssues"], 0)

            # Boot completely independent instance on port 18095 & verify everything!
            dst_proc = start_instance(dst_dir, 18095)
            try:
                s_l, rh_l, raw_l = call_inst(18095, "POST", "/api/login", json.dumps({"username": "dradmin", "password": dr_pw}).encode(), {"Content-Type": "application/json"})
                self.assertEqual(s_l, 200)
                r_cookie = rh_l["set-cookie"].split(";", 1)[0]

                # Verify folder hierarchy & manual sort order preserved
                _, _, flist_r = call_inst(18095, "GET", f"/api/drive/files?folderId={d2['id']}", headers={"Cookie": r_cookie})
                items_r = json.loads(flist_r)
                self.assertEqual([x["id"] for x in items_r], [f2["id"], f1["id"]])
                f1_r = [x for x in items_r if x["id"] == f1["id"]][0]
                self.assertEqual(f1_r["downloadCount"], 1)
                self.assertEqual(f1_r["downloadBytes"], len(f1_bytes))
                self.assertEqual(f1_r["downloadLimitBytes"], 51200)

                # Verify original share URLs (file share, direct link, folder share, image host URL) and SHA256!
                s_sh, _, _ = call_inst(18095, "GET", url_path(f1["shareUrl"]))
                self.assertEqual(s_sh, 200)
                s_fd, _, fd_body = call_inst(18095, "GET", url_path(f1["publicUrl"]))
                self.assertEqual(s_fd, 200)
                self.assertEqual(hashlib.sha256(fd_body).hexdigest(), hashlib.sha256(f1_bytes).hexdigest())
                s_fs, _, _ = call_inst(18095, "GET", url_path(d1["shareUrl"]))
                self.assertEqual(s_fs, 200)
                s_im2, _, im_body = call_inst(18095, "GET", url_path(im["publicUrl"]))
                self.assertEqual(s_im2, 200)
                self.assertEqual(hashlib.sha256(im_body).hexdigest(), hashlib.sha256(png_bytes).hexdigest())
            finally:
                dst_proc.terminate()
                dst_proc.wait(timeout=5)
                if dst_proc.stdout:
                    dst_proc.stdout.close()
                if dst_proc.stderr:
                    dst_proc.stderr.close()



    def test_16_backup_concurrency_consistency(self):
        import base64, hashlib, threading
        png_bytes = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        with tempfile.TemporaryDirectory() as base_tmp:
            base_p = Path(base_tmp)
            src_dir = base_p / "src-data"
            bak_dir = base_p / "backups"
            bak_dir.mkdir()

            def start_inst(data_dir, port):
                env = os.environ.copy()
                env.update(R2_DRIVE_DATA=str(data_dir), R2_DRIVE_HOST="127.0.0.1", R2_DRIVE_PORT=str(port))
                p = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                dl = time.time() + 10
                while time.time() < dl:
                    try:
                        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        c.request("GET", "/api/status")
                        if c.getresponse().status == 200:
                            c.close()
                            return p
                        c.close()
                    except OSError:
                        time.sleep(0.05)
                p.terminate()
                raise RuntimeError(f"port {port} failed to start")

            def call(port, method, path, body=None, headers=None):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                c.request(method, path, body=body, headers=headers or {})
                r = c.getresponse()
                raw = r.read()
                rh = {k.lower(): v for k, v in r.getheaders()}
                c.close()
                return r.status, rh, raw

            def mp_up(port, cookie, csrf, ep, fname, data, ctype, fid="root"):
                b = "----conc-" + uuid.uuid4().hex
                body = (
                    f"--{b}\r\nContent-Disposition: form-data; name=\"folderId\"\r\n\r\n{fid}\r\n"
                    f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{fname}\"\r\n"
                    f"Content-Type: {ctype}\r\n\r\n"
                ).encode() + data + f"\r\n--{b}--\r\n".encode()
                return call(port, "POST", ep, body, {"Content-Type": f"multipart/form-data; boundary={b}", "Cookie": cookie, "X-CSRF-Token": csrf})

            def verify_restore_full(bak_file, restore_dir, port_check, pw):
                res_p = subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "restore", "--backup", str(bak_file), "--target-dir", str(restore_dir)],
                    capture_output=True, text=True, check=True,
                )
                self.assertTrue(json.loads(res_p.stdout)["ok"])
                aud_p = subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "dxwp_audit.py"), "--data-dir", str(restore_dir), "--json"],
                    capture_output=True, text=True, check=True,
                )
                aud = json.loads(aud_p.stdout)
                self.assertEqual(aud["totalIssues"], 0, f"restored audit failed: {aud}")
                p = start_inst(restore_dir, port_check)
                try:
                    s, rh, raw = call(port_check, "POST", "/api/login", json.dumps({"username": "concadmin", "password": pw}).encode(), {"Content-Type": "application/json"})
                    self.assertEqual(s, 200)
                    ck = rh["set-cookie"].split(";", 1)[0]
                    _, _, fl = call(port_check, "GET", "/api/drive/files?folderId=root", headers={"Cookie": ck})
                    self.assertEqual(s, 200)
                    return json.loads(fl)
                finally:
                    p.terminate()
                    p.wait(timeout=5)
                    if p.stdout: p.stdout.close()
                    if p.stderr: p.stderr.close()

            pw = secrets.token_urlsafe(16)
            src_proc = start_inst(src_dir, 18096)
            try:
                s, rh, raw = call(18096, "POST", "/api/initialize", json.dumps({"username": "concadmin", "password": pw}).encode(), {"Content-Type": "application/json"})
                self.assertEqual(s, 200)
                cookie = rh["set-cookie"].split(";", 1)[0]
                csrf = json.loads(raw)["csrfToken"]
                ah = {"Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf}

                # Prepare rich dataset
                _, _, d1r = call(18096, "POST", "/api/drive/folders", json.dumps({"name": "归档目录", "parentId": "root"}).encode(), ah)
                d1 = json.loads(d1r)
                _, _, d2r = call(18096, "POST", "/api/drive/folders", json.dumps({"name": "临时删目录", "parentId": "root"}).encode(), ah)
                d2 = json.loads(d2r)
                _, _, f_keep_r = mp_up(18096, cookie, csrf, "/api/upload", "中文 & 特殊.txt", b"keep-payload-12345", "text/plain")
                f_keep = json.loads(f_keep_r)
                _, _, f_del_r = mp_up(18096, cookie, csrf, "/api/upload", "to-delete-mid-backup.txt", b"delete-me-mid-backup", "text/plain")
                f_del = json.loads(f_del_r)
                _, _, f_mv_r = mp_up(18096, cookie, csrf, "/api/upload", "to-move.txt", b"move-payload", "text/plain")
                f_mv = json.loads(f_mv_r)
                _, _, f_ren_r = mp_up(18096, cookie, csrf, "/api/upload", "to-rename.txt", b"rename-payload", "text/plain")
                f_ren = json.loads(f_ren_r)
                _, _, f_priv_r = mp_up(18096, cookie, csrf, "/api/upload", "private-toggle.txt", b"priv-payload", "text/plain")
                f_priv = json.loads(f_priv_r)
                call(18096, "PATCH", f"/api/drive/files/{f_priv['id']}/public", json.dumps({"isPublic": False}).encode(), ah)
                _, _, f_keep_p = call(18096, "PATCH", f"/api/drive/files/{f_keep['id']}/public", json.dumps({"isPublic": True}).encode(), ah)
                f_keep = json.loads(f_keep_p)
                call(18096, "PATCH", f"/api/drive/files/{f_keep['id']}", json.dumps({"downloadLimitBytes": 40960}).encode(), ah)
                mp_up(18096, cookie, csrf, "/api/image-host/upload", "conc.png", png_bytes, "image/png")

                # Scenario A: Static backup + independent restore
                bak_a = bak_dir / "bak_a.tar.gz"
                pa = subprocess.run([sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(src_dir), "--output", str(bak_a)], capture_output=True, text=True, check=True)
                self.assertTrue(json.loads(pa.stdout)["ok"])
                verify_restore_full(bak_a, base_p / "restore_a", 18097, pw)

                # Scenarios B-I: Concurrent mutations overlapping exact snapshot window (hook delay 250ms inside LOCK_EX)
                bak_conc = bak_dir / "bak_conc.tar.gz"
                bak_env = os.environ.copy()
                bak_env["DXWP_BACKUP_HOOK_AFTER_DB_MS"] = "250"
                bak_res = {}
                mut_errors = []

                def run_backup():
                    r = subprocess.run(
                        [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(src_dir), "--output", str(bak_conc)],
                        capture_output=True, text=True, env=bak_env,
                    )
                    bak_res["rc"] = r.returncode
                    bak_res["out"] = r.stdout
                    bak_res["err"] = r.stderr

                def run_mutations():
                    # Delay 60ms so backup has acquired LOCK_EX and completed SQLite snapshot, now waiting inside hook window!
                    time.sleep(0.06)
                    ops = [
                        ("B_upload", lambda: mp_up(18096, cookie, csrf, "/api/upload", "concurrent-up.txt", b"new-upload-data", "text/plain")[0]),
                        ("C_delete", lambda: call(18096, "DELETE", f"/api/drive/files/{f_del['id']}", headers=ah)[0]),
                        ("D_move", lambda: call(18096, "POST", "/api/items/move", json.dumps({"category": "drive", "folderId": d1["id"], "conflictPolicy": "cancel", "items": [{"type": "file", "id": f_mv["id"]}]}).encode(), ah)[0]),
                        ("E_rename", lambda: call(18096, "PATCH", f"/api/drive/files/{f_ren['id']}", json.dumps({"name": "renamed-concurrent.txt"}).encode(), ah)[0]),
                        ("F_dir_create_del", lambda: (call(18096, "POST", "/api/drive/folders", json.dumps({"name": "并发新建目录", "parentId": "root"}).encode(), ah)[0], call(18096, "DELETE", f"/api/drive/folders/{d2['id']}", headers=ah)[0])[1]),
                        ("G_share_toggle", lambda: call(18096, "PATCH", f"/api/drive/files/{f_priv['id']}/public", json.dumps({"isPublic": True}).encode(), ah)[0]),
                        ("H_download_stat", lambda: call(18096, "GET", url_path(f_keep["publicUrl"]))[0]),
                        ("I_reorder", lambda: call(18096, "POST", "/api/items/reorder", json.dumps({"category": "drive", "itemType": "folder", "parentId": "root", "ids": [f["id"] for f in reversed(json.loads(call(18096, "GET", "/api/drive/folders", headers={"Cookie": cookie})[2]))]}).encode(), ah)[0]),
                    ]
                    for label, fn in ops:
                        st = fn()
                        if st != 200:
                            mut_errors.append((label, st))

                t_bak = threading.Thread(target=run_backup)
                t_mut = threading.Thread(target=run_mutations)
                t_bak.start()
                t_mut.start()
                t_bak.join(timeout=30)
                t_mut.join(timeout=30)

                self.assertEqual(bak_res.get("rc"), 0, f"concurrent backup failed: {bak_res}")
                self.assertEqual(mut_errors, [], f"concurrent mutations failed: {mut_errors}")
                bak_info = json.loads(bak_res["out"])
                self.assertEqual(bak_info["consistencyModel"], "cross-process-flock-point-in-time")
                # Restore concurrent backup to blank dir -> MUST have 0 anomalies (consistent point-in-time snapshot!)
                verify_restore_full(bak_conc, base_p / "restore_conc", 18097, pw)

                # Scenario J: Simulated mid-backup abort leaves previous valid backup intact & zero .tmp residue
                prev_sha = hashlib.sha256(bak_conc.read_bytes()).hexdigest()
                abort_env = os.environ.copy()
                abort_env["DXWP_BACKUP_SIMULATE_ABORT"] = "1"
                p_abort = subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(src_dir), "--output", str(bak_conc)],
                    capture_output=True, text=True, env=abort_env,
                )
                self.assertNotEqual(p_abort.returncode, 0)
                self.assertEqual(hashlib.sha256(bak_conc.read_bytes()).hexdigest(), prev_sha)
                self.assertEqual(list(bak_dir.glob("*.tmp")), [])
                self.assertEqual(list(bak_dir.glob("dxwp-backup-stage-*")), [])

                # Scenario K: Insufficient free space fails cleanly without touching previous backup
                low_env = os.environ.copy()
                low_env["DXWP_BACKUP_MIN_FREE_BYTES"] = str(10**18)
                p_low = subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "dxwp_backup.py"), "backup", "--data-dir", str(src_dir), "--output", str(bak_conc)],
                    capture_output=True, text=True, env=low_env,
                )
                self.assertNotEqual(p_low.returncode, 0)
                self.assertIn("剩余空间不足", p_low.stderr + p_low.stdout)
                self.assertEqual(hashlib.sha256(bak_conc.read_bytes()).hexdigest(), prev_sha)
            finally:
                src_proc.terminate()
                src_proc.wait(timeout=5)
                if src_proc.stdout: src_proc.stdout.close()
                if src_proc.stderr: src_proc.stderr.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

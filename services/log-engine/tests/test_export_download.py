from __future__ import annotations

import gzip
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

LOG_ENGINE_DIR = Path(__file__).resolve().parents[1]
ENGINE_DIR = LOG_ENGINE_DIR / "engine"
sys.path.insert(0, str(LOG_ENGINE_DIR))
sys.path.insert(0, str(ENGINE_DIR))

try:
    import pymysql  # noqa: F401
    import sqlglot  # noqa: F401
except ImportError:
    mysql_stub = sys.modules.get("mysql_db") or types.ModuleType("mysql_db")
    if not hasattr(mysql_stub, "Error"):
        class _MySQLError(Exception):
            pass

        mysql_stub.Error = _MySQLError
    if not hasattr(mysql_stub, "IntegrityError"):
        class _IntegrityError(mysql_stub.Error):
            pass

        mysql_stub.IntegrityError = _IntegrityError
    sys.modules["mysql_db"] = mysql_stub

import collector_hub  # noqa: E402
import logdata  # noqa: E402
from n9e_bridge.auth import AuthError, UnifiedActor  # noqa: E402

_APP_SPEC = importlib.util.spec_from_file_location("obshub_log_engine_app", LOG_ENGINE_DIR / "app.py")
app = importlib.util.module_from_spec(_APP_SPEC)
assert _APP_SPEC and _APP_SPEC.loader
_APP_SPEC.loader.exec_module(app)


class TestExportDownloadAuthAndStreaming(unittest.TestCase):
    """v0.4.8: 验证导出下载 Cookie 回退鉴权、64KB 流式附件下发、HEAD 预检与安全边界。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmpdir.name)
        self.export_dir = self.state_dir / "exports"
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "test.db"

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                scope TEXT NOT NULL DEFAULT 'self',
                department TEXT DEFAULT '',
                nickname TEXT DEFAULT ''
            );
            INSERT INTO users(id, username, role, scope, nickname)
            VALUES (1, 'root', 'admin', 'all', 'Admin'),
                   (2, 'dev', 'user', 'self', 'Developer');
            """
            + logdata.SCHEMA
            + collector_hub.SCHEMA
        )
        conn.execute(
            "INSERT INTO rdlog_stores(id, name, department, owner_id, busi_group_id, key_hash, created_at) "
            "VALUES (1, 'test-store', 'rd', 1, 1, 'hash1', '2026-12-25T00:00:00Z')"
        )
        # Task 34: CSV file on disk
        (self.export_dir / "export-34.csv").write_text("ts,level,message\n2026-12-25,INFO,ok\n", encoding="utf-8-sig")
        conn.execute(
            "INSERT INTO rdlog_exports(id, owner_id, store_ids, filename, row_count, csv_text, created_at) "
            "VALUES (34, 1, '[1]', 'rd-logs-2026-12-25.csv', 1, '', '2026-12-25T06:58:02Z')"
        )
        # Task 35: GZIP file on disk
        gz_bytes = gzip.compress(b"ts,level,message\n2026-12-25,ERROR,boom\n")
        (self.export_dir / "export-35.csv.gz").write_bytes(gz_bytes)
        conn.execute(
            "INSERT INTO rdlog_exports(id, owner_id, store_ids, filename, row_count, csv_text, created_at) "
            "VALUES (35, 1, '[1]', 'rd-logs-2026-12-25.csv.gz', 1, '', '2026-12-25T06:58:54Z')"
        )
        # Task 36: Expired file (no file on disk, no csv_text, row_count > 0)
        conn.execute(
            "INSERT INTO rdlog_exports(id, owner_id, store_ids, filename, row_count, csv_text, created_at) "
            "VALUES (36, 1, '[1]', 'rd-logs-expired.csv', 10, '', '2026-12-25T05:00:00Z')"
        )
        # Task 37: Legacy csv_text fallback in DB
        conn.execute(
            "INSERT INTO rdlog_exports(id, owner_id, store_ids, filename, row_count, csv_text, created_at) "
            "VALUES (37, 1, '[1]', 'legacy-logs.csv', 1, 'ts,msg\n2026-12-25,legacy\n', '2026-12-25T04:00:00Z')"
        )
        conn.execute(
            "INSERT INTO rdlog_events(id, store_id, ts, level, message, trace_id, fields_json, bytes) "
            "VALUES (1, 1, '2026-12-25T07:30:00Z', 'ERROR', ?, 'trace-abc', '{\"env\":\"test\"}', 64)",
            ("boom ```code```\x00line2",),
        )
        conn.commit()
        conn.close()

        def _open_test_db():
            c = sqlite3.connect(self.db_path, check_same_thread=False)
            c.row_factory = sqlite3.Row
            return c

        def _fake_auth(headers):
            auth = headers.get("Authorization") or headers.get("authorization") or ""
            if auth == "Bearer valid-root-token":
                return UnifiedActor(user_id=1, username="root", is_admin=True, busi_group_ids=(1,), auth_mode="n9e_jwt")
            if auth == "Bearer valid-dev-token":
                return UnifiedActor(user_id=2, username="dev", is_admin=False, busi_group_ids=(1,), auth_mode="n9e_jwt")
            raise AuthError("请先登录 ObsHub（缺少 Authorization: Bearer Token 或 X-N9E-User 头）", 401)

        self.patches = [
            mock.patch.dict(os.environ, {"RD_STATE_DIR": str(self.state_dir), "RD_EXPORT_DIR": str(self.export_dir), "RD_INGEST_MODE": "local"}),
            mock.patch.object(app, "open_db", side_effect=_open_test_db),
            mock.patch.object(app, "authenticate_request", side_effect=_fake_auth),
            mock.patch.object(app, "_use_external_mysql", return_value=False),
        ]
        for p in self.patches:
            p.start()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.SlimHandler)
        self.server.role = "admin"
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def _request(self, method: str, path: str, headers: dict | None = None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, body
        finally:
            conn.close()

    def test_cookie_only_downloads_real_csv_and_gzip(self):
        st, hdrs, body = self._request("GET", "/rd/exports/34/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(st, 200)
        self.assertTrue(hdrs["content-type"].startswith("text/csv"))
        self.assertIn('attachment; filename="rd-logs-2026-12-25.csv"', hdrs["content-disposition"])
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(int(hdrs["content-length"]), len(body))
        self.assertIn("ts,level,message", body.decode("utf-8-sig"))

        st_gz, hdrs_gz, body_gz = self._request("GET", "/rd/exports/35/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(st_gz, 200)
        self.assertEqual(hdrs_gz["content-type"], "application/gzip")
        self.assertIn('attachment; filename="rd-logs-2026-12-25.csv.gz"', hdrs_gz["content-disposition"])
        self.assertIn("ERROR,boom", gzip.decompress(body_gz).decode("utf-8"))

    def test_bearer_header_still_works_and_takes_precedence(self):
        st, hdrs, body = self._request(
            "GET",
            "/rd/exports/34/download",
            {"Authorization": "Bearer valid-root-token", "Cookie": "obshub_n9e_token=invalid-token"},
        )
        self.assertEqual(st, 200)
        self.assertIn("INFO,ok", body.decode("utf-8-sig"))

    def test_missing_or_malformed_cookie_returns_401(self):
        st1, _, body1 = self._request("GET", "/rd/exports/34/download")
        self.assertEqual(st1, 401)
        self.assertIn("error", json.loads(body1))

        st2, _, _ = self._request("GET", "/rd/exports/34/download", {"Cookie": "obshub_n9e_token=bad;;;=="})
        self.assertEqual(st2, 401)

    def test_other_user_cannot_download_task(self):
        st, _, _ = self._request("GET", "/rd/exports/34/download", {"Cookie": "obshub_n9e_token=valid-dev-token"})
        self.assertEqual(st, 404)

    def test_head_probe_returns_headers_without_body_or_marking_downloaded(self):
        with mock.patch.object(logdata, "_mark_export_downloaded") as mark_mock:
            st, hdrs, body = self._request("HEAD", "/rd/exports/34/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(st, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(hdrs["content-length"]), 0)
        self.assertIn("attachment;", hdrs["content-disposition"])
        mark_mock.assert_not_called()

    def test_expired_and_legacy_csv_text_fallback(self):
        st_exp, _, body_exp = self._request("GET", "/rd/exports/36/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(st_exp, 410)
        self.assertIn("已过期清理", json.loads(body_exp)["error"])

        st_leg, hdrs_leg, body_leg = self._request("GET", "/rd/exports/37/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(st_leg, 200)
        self.assertIn('attachment; filename="legacy-logs.csv"', hdrs_leg["content-disposition"])
        self.assertIn("legacy", body_leg.decode("utf-8-sig"))

    def test_path_traversal_outside_export_dir_is_rejected(self):
        outside = self.state_dir / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        with mock.patch.object(logdata, "dispatch", return_value=(200, {
            "id": 34,
            "filename": "secret.txt",
            "content_type": "text/plain",
            "file_path": str(outside),
        })):
            st, _, _ = self._request("GET", "/rd/exports/34/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(st, 410)

    def test_md_default_and_txt_export_formats(self):
        db = app.open_db()
        try:
            actor = {"id": 1, "username": "root", "role": "admin", "scope": "all"}
            # 1) Default format should be md with enriched query preamble & level summary
            st_md, res_md = logdata.dispatch(
                db,
                "POST",
                "/rd/exports",
                {},
                {"env": "test", "level": "ERROR", "service_name": "im-meeting", "start": "2026-12-25T00:00:00Z"},
                actor,
            )
            db.commit()
            self.assertEqual(st_md, 201)
            self.assertTrue(res_md["filename"].endswith(".md"))

            # 2) txt format
            st_txt, res_txt = logdata.dispatch(db, "POST", "/rd/exports", {}, {"format": "txt"}, actor)
            db.commit()
            self.assertEqual(st_txt, 201)
            self.assertTrue(res_txt["filename"].endswith(".txt"))

            # 3) docx format should now be rejected
            st_err, res_err = logdata.dispatch(db, "POST", "/rd/exports", {}, {"format": "docx"}, actor)
            self.assertEqual(st_err, 400)
            self.assertIn("不支持的导出格式", res_err["error"])
        finally:
            db.close()

        # Verify HTTP downloads with Cookie only
        s1, h1, b1 = self._request("GET", f"/rd/exports/{res_md['id']}/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(s1, 200)
        self.assertEqual(h1["content-type"], "text/markdown; charset=utf-8")
        md_text = b1.decode("utf-8")
        self.assertIn("# ObsHub 日志导出报告", md_text)
        self.assertIn("service_name=im-meeting", md_text)
        self.assertIn("ERROR: 1", md_text)
        self.assertIn("````text", md_text)

        s2, h2, b2 = self._request("GET", f"/rd/exports/{res_txt['id']}/download", {"Cookie": "obshub_n9e_token=valid-root-token"})
        self.assertEqual(s2, 200)
        self.assertEqual(h2["content-type"], "text/plain; charset=utf-8")
        self.assertIn("[ERROR] [test-store] [trace=trace-abc]", b2.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()

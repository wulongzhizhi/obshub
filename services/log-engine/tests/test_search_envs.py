import os
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

try:
    import pymysql  # noqa: F401
    import sqlglot  # noqa: F401
except ImportError:
    mysql_stub = sys.modules.get("mysql_db") or types.ModuleType("mysql_db")
    if not hasattr(mysql_stub, "IntegrityError"):
        class _IntegrityError(Exception):
            pass

        mysql_stub.IntegrityError = _IntegrityError
    sys.modules["mysql_db"] = mysql_stub

import collector_hub  # noqa: E402
import logdata  # noqa: E402


class TestSearchEnvs(unittest.TestCase):
    """v0.3.16: 回归验证日志查询自定义运行环境配置、默认测试环境、自动发现与删除兜底。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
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
                   (2, 'dev', 'user', 'all', 'Developer');
            """
            + logdata.SCHEMA
            + collector_hub.SCHEMA
        )
        self.admin = {"id": 1, "username": "root", "role": "admin", "scope": "all"}
        self.user = {"id": 2, "username": "dev", "role": "user", "scope": "all"}

    def test_default_envs_seed_with_test_as_default(self):
        status, payload = logdata.dispatch(self.db, "GET", "/rd/search/envs", {}, {}, self.admin)
        self.assertEqual(status, 200)
        self.assertEqual(payload["default_env"], "test")
        codes = [item["code"] for item in payload["items"]]
        self.assertEqual(codes, ["test", "prod"])
        self.assertTrue(payload["items"][0]["is_default"])
        self.assertFalse(payload["items"][1]["is_default"])

    def test_upsert_delete_and_non_admin_guard(self):
        # 非管理员不能修改环境字典
        st_forbidden, _ = logdata.dispatch(
            self.db,
            "POST",
            "/rd/search/envs",
            {},
            {"code": "uat", "name": "预发环境", "color": "orange"},
            self.user,
        )
        self.assertEqual(st_forbidden, 403)

        # 新增 uat 并设为默认
        st, res = logdata.dispatch(
            self.db,
            "POST",
            "/rd/search/envs",
            {},
            {"code": "uat", "name": "预发环境", "color": "orange", "sort_order": 3, "is_default": True},
            self.admin,
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["default_env"], "uat")
        self.assertIn("uat", [i["code"] for i in res["items"]])

        # 删除 uat 后自动回退默认环境到 test
        st_del, res_del = logdata.dispatch(
            self.db, "DELETE", "/rd/search/envs/uat", {}, {}, self.admin
        )
        self.assertEqual(st_del, 200)
        self.assertEqual(res_del["default_env"], "test")
        self.assertEqual([i["code"] for i in res_del["items"]], ["test", "prod"])

        # 删除 prod，再尝试删除最后一个 test 应被拒绝
        logdata.dispatch(self.db, "DELETE", "/rd/search/envs/prod", {}, {}, self.admin)
        st_last, err_last = logdata.dispatch(
            self.db, "DELETE", "/rd/search/envs/test", {}, {}, self.admin
        )
        self.assertEqual(st_last, 400)
        self.assertIn("至少需保留", err_last["error"])

    def test_discover_envs_from_nodes_and_events(self):
        self.db.execute(
            "INSERT INTO rdlog_stores(id, name, owner_id, department, key_hash, quota_daily, sample_rate, created_at, busi_group_id) "
            "VALUES (1, 'app-core', 1, '', 'k1', 1000, 1.0, '2026-12-22T00:00:00Z', 0)"
        )
        self.db.execute(
            "INSERT INTO collector_nodes(host, ip, host_group) "
            "VALUES ('node-gray-1', '10.0.0.2', 'gray')"
        )
        self.db.execute(
            "INSERT INTO rdlog_events(store_id, ts, level, message, trace_id, fields_json, bytes) "
            "VALUES (1, '2026-12-22T01:00:00Z', 'INFO', 'ok', '', '{\"env\":\"staging\"}', 10)"
        )
        with mock.patch.dict(os.environ, {"RD_INGEST_MODE": ""}):
            st, payload = logdata.dispatch(self.db, "GET", "/rd/search/envs", {}, {}, self.user)
        self.assertEqual(st, 200)
        discovered_codes = [d["code"] for d in payload["discovered"]]
        self.assertEqual(discovered_codes, ["gray", "staging"])


if __name__ == "__main__":
    unittest.main()

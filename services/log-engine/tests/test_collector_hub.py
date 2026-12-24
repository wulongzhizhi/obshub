import json
import re
import sqlite3
import sys
import types
import unittest
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

try:
    import pymysql  # noqa: F401
    import sqlglot  # noqa: F401
except ImportError:  # 本地缺少容器依赖时使用轻量桩模块执行 SQLite 单测
    sys.modules["mysql_db"] = types.ModuleType("mysql_db")

import collector_hub  # noqa: E402


class TestCollectorHubMultiline(unittest.TestCase):
    """回归验证 obshub-log-engine v0.3.14 多行合并、空行过滤、首行级别判定与 [otel.javaagent] 前缀兼容。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE rdlog_stores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL
            );
            INSERT INTO rdlog_stores(id, name) VALUES (1, 'app-core');
            """
            + collector_hub.SCHEMA
        )
        self.db.execute(
            "INSERT INTO collector_store_keys(store_id, api_key, updated_at) VALUES (1, 'test-key-123', 0)"
        )
        self.db.execute(
            """
            INSERT INTO collector_vector_tasks
            (name, host, store_id, source_kind, include_json, exclude_json, containers_json, enabled, revision, updated_at)
            VALUES (?, ?, 1, 'both', ?, '[]', ?, 1, 1, 0)
            """,
            (
                "dev02-app-core",
                "dev02-hz",
                json.dumps(["/data/application/**/*.log"]),
                json.dumps(["easybiz-ai-platform-test"]),
            ),
        )
        self.db.execute(
            """
            INSERT INTO collector_vector_tasks
            (name, host, store_id, source_kind, include_json, exclude_json, containers_json, enabled, revision, updated_at)
            VALUES (?, ?, 1, 'file', ?, '[]', '[]', 1, 1, 0)
            """,
            (
                "k8s-pods",
                "dev02-hz",
                json.dumps(["/var/log/pods/**/*.log"]),
            ),
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_rendered_toml_contains_multiline_reduce_and_48kb(self):
        toml = collector_hub.render_vector_toml(self.db, "dev02-hz", mask_secrets=False)["toml"]
        self.assertIn('multiline.mode = "halt_before"', toml)
        self.assertIn('strip_whitespace(msg_in) == "" { abort }', toml)
        self.assertIn("truncate(body_msg, 48000)", toml)
        self.assertIn("lvl_hdr = truncate(raw, 180)", toml)
        self.assertIn('type = "reduce"', toml)
        self.assertIn("max_events = 256", toml)
        self.assertIn("stdout|stderr", toml)
        self.assertIn('fingerprint.strategy = "checksum"', toml)
        self.assertIn("fingerprint.lines = 3", toml)

    def test_otel_javaagent_and_springboot_start_patterns(self):
        toml = collector_hub.render_vector_toml(self.db, "dev02-hz", mask_secrets=False)["toml"]
        m = re.search(r"multiline\.start_pattern = '([^']+)'", toml)
        self.assertIsNotNone(m)
        pat = re.compile(m.group(1))

        # 应该作为新日志首行匹配
        self.assertTrue(pat.match("[otel.javaagent 2026-12-22 10:55:27:566 +0800] [OkHttp] ERROR io.otel"))
        self.assertTrue(pat.match("2026-12-22T10:27:53.153+08:00  INFO 15191 --- [main] App : ok"))
        self.assertTrue(pat.match("2026/12/22 10:27:53 [error] 1#1: *2 upstream timed out"))

        # 不应匹配（必须并入上一条日志）
        self.assertFalse(pat.match("java.net.ConnectException: Failed to connect"))
        self.assertFalse(pat.match("\tat okhttp3.internal.connection.RealConnection.connectSocket(RealConnection.kt:295)"))
        self.assertFalse(pat.match("Caused by: java.net.ConnectException: Connection refused"))
        self.assertFalse(pat.match("\t... 20 more"))
        self.assertFalse(pat.match(" Consume Time：3 ms 2026-12-22 10:27:53"))


if __name__ == "__main__":
    unittest.main()

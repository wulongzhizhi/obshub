import json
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

import dataflow  # noqa: E402
import logdata  # noqa: E402
import pilot_search  # noqa: E402


class TestPilotSearchAgg(unittest.TestCase):
    """C1 回归测试：验证 multi-dim count 聚合优先走原生 doc_values 规避 Painless 脚本与 PIT。"""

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
            VALUES (1, 'root', 'admin', 'all', 'Admin');
            """
            + logdata.SCHEMA
        )
        self.admin = {"id": 1, "username": "root", "role": "admin", "scope": "all"}
        self.db.execute(
            "INSERT INTO rdlog_stores(id, name, owner_id, department, key_hash, created_at) "
            "VALUES (8, 'prod-app-core', 1, '', 'hash-k8', '2026-12-25T00:00:00Z')"
        )
        self.db.execute(
            "INSERT INTO rdlog_derived(store_id, name, source, transform) VALUES (8, 'derived_tag', 'message', 'upper')"
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_multidim_service_level_count_uses_docvalues_without_painless_or_pit(self):
        calls = []

        def fake_es(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            return {
                "timed_out": False,
                "_shards": {"total": 2, "successful": 2, "failed": 0},
                "aggregations": {
                    "groups": {
                        "after_key": {"d0": "lms-admin-test", "d1": "INFO"},
                        "buckets": [
                            {"key": {"d0": "lms-admin-test", "d1": "ERROR"}, "doc_count": 42},
                            {"key": {"d0": "lms-admin-test", "d1": "INFO"}, "doc_count": 900},
                            {"key": {"d0": None, "d1": "WARN"}, "doc_count": 3},
                        ],
                    }
                },
            }

        with mock.patch.object(dataflow, "namespace", return_value="rdflow-ns"), \
             mock.patch.object(dataflow, "es", side_effect=fake_es):
            res = pilot_search.indexed_aggregate(
                self.db,
                self.admin,
                {
                    "store_id": 8,
                    "group_by": ["fields.service", "level"],
                    "metric": "count",
                    "start": "2026-12-25T00:00:00Z",
                    "end": "2026-12-25T23:59:59Z",
                    "limit": 50,
                },
            )

        self.assertEqual(res["metric"], "count")
        self.assertEqual(len(res["items"]), 3)
        self.assertEqual(
            res["items"][0],
            {"dimensions": {"fields.service": "lms-admin-test", "level": "INFO"}, "value": 900, "count": 900},
        )
        self.assertEqual(
            res["items"][2],
            {"dimensions": {"fields.service": None, "level": "WARN"}, "value": 3, "count": 3},
        )
        self.assertEqual(len(calls), 1)
        method, path, body, params = calls[0]
        self.assertEqual(method, "POST")
        self.assertIn("-s8-2026-12-25/_search", path)
        self.assertNotIn("_pit", path)
        self.assertNotIn("runtime_mappings", body)
        self.assertEqual(params.get("allow_partial_search_results"), "true")
        sources = body["aggs"]["groups"]["composite"]["sources"]
        self.assertEqual(sources[0]["d0"]["terms"]["field"], "fields.service")
        self.assertEqual(sources[1]["d1"]["terms"]["field"], "level")

    def test_single_builtin_level_and_hour_level_skip_runtime_mappings(self):
        calls = []

        def fake_es(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            return {
                "timed_out": False,
                "_shards": {"total": 1, "successful": 1, "failed": 0},
                "aggregations": {
                    "groups": {
                        "buckets": [
                            {"key": {"d0": 1766620800000, "d1": "ERROR"}, "doc_count": 15},
                        ]
                    }
                },
            }

        with mock.patch.object(dataflow, "namespace", return_value="rdflow-ns"), \
             mock.patch.object(dataflow, "es", side_effect=fake_es):
            res = pilot_search.indexed_aggregate(
                self.db,
                self.admin,
                {"store_id": 8, "group_by": ["hour", "level"], "metric": "count"},
            )

        self.assertEqual(res["items"][0]["dimensions"], {"hour": "2025-12-25T00", "level": "ERROR"})
        self.assertNotIn("runtime_mappings", calls[0][2])
        self.assertNotIn("_pit", calls[0][1])

        calls.clear()

        def single_level_es(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            return {
                "timed_out": False,
                "_shards": {"total": 1, "successful": 1, "failed": 0},
                "aggregations": {"groups": {"buckets": [{"key": {"d0": "INFO"}, "doc_count": 100}]}},
            }

        with mock.patch.object(dataflow, "namespace", return_value="rdflow-ns"), \
             mock.patch.object(dataflow, "es", side_effect=single_level_es):
            res_lvl = pilot_search.indexed_aggregate(
                self.db, self.admin, {"store_id": 8, "group_by": "level", "metric": "count"}
            )
        self.assertEqual(res_lvl["items"][0]["dimensions"], {"level": "INFO"})
        self.assertNotIn("runtime_mappings", calls[0][2])

    def test_numeric_avg_still_builds_painless_script_and_pit(self):
        calls = []

        def fake_es(method, path, body=None, params=None):
            calls.append((method, path, body, params))
            if path.endswith("/_pit"):
                return {"id": "pit-1", "_shards": {"total": 1, "failed": 0}}
            if method == "DELETE":
                return {"succeeded": True}
            return {
                "timed_out": False,
                "_shards": {"total": 1, "successful": 1, "failed": 0},
                "aggregations": {
                    "groups": {
                        "buckets": [
                            {"key": {"d0": "sorders"}, "doc_count": 4, "statistics": {"count": 4, "avg": 12.5}}
                        ]
                    }
                },
            }

        with mock.patch.object(dataflow, "namespace", return_value="rdflow-ns"), \
             mock.patch.object(dataflow, "es", side_effect=fake_es):
            res = pilot_search.indexed_aggregate(
                self.db,
                self.admin,
                {
                    "store_id": 8,
                    "group_by": ["fields.service"],
                    "metric": "avg",
                    "metric_field": "fields.latency",
                },
            )

        self.assertEqual(res["items"][0], {"dimensions": {"fields.service": "orders"}, "value": 12.5, "count": 4})
        search_call = next(c for c in calls if c[1] == "/_search")
        self.assertIn("runtime_mappings", search_call[2])
        self.assertIn("yxl_aggregate_d0", search_call[2]["runtime_mappings"])
        self.assertIn("yxl_aggregate_metric", search_call[2]["runtime_mappings"])

    def test_derived_field_and_message_still_rejected_with_409(self):
        with self.assertRaises(logdata.Problem) as ctx_derived:
            pilot_search.indexed_aggregate(
                self.db,
                self.admin,
                {"store_id": 8, "group_by": ["fields.derived_tag", "level"], "metric": "count"},
            )
        self.assertEqual(ctx_derived.exception.status, 409)

        with self.assertRaises(logdata.Problem) as ctx_msg:
            pilot_search.indexed_aggregate(
                self.db,
                self.admin,
                {"store_id": 8, "group_by": ["message", "level"], "metric": "count"},
            )
        self.assertEqual(ctx_msg.exception.status, 409)


if __name__ == "__main__":
    unittest.main()

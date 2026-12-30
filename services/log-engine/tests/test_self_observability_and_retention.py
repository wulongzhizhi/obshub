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
import log_error_metrics  # noqa: E402


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE rdflow_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO rdflow_meta VALUES('namespace', 'a61c1f421284bd83d5d8');
        CREATE TABLE rdlog_stores(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        INSERT INTO rdlog_stores VALUES(8, 'prod-app-core');
        INSERT INTO rdlog_stores VALUES(9, 'prod-ack-im');
        """
    )
    return conn


class TestSelfObservabilityAndRetention(unittest.TestCase):
    def test_sync_intake_health_pushes_deadletter_and_freshness(self):
        pushed = []
        now_sec = 1798608000.0  # 2026-12-30T05:20:00Z
        now_ms = int(now_sec * 1000)

        def fake_es(method, path, body=None, params=None, timeout=5):
            if path.endswith("/_count"):
                return {"count": 3}
            return {
                "aggregations": {
                    "by_store": {
                        "buckets": [
                            {"key": 8, "max_ts": {"value": now_ms - 5000}},
                            {"key": 9, "max_ts": {"value": now_ms - 12000}},
                        ]
                    }
                }
            }

        def fake_vm(url, payload, headers):
            pushed.append(payload.decode("utf-8"))
            return 204

        syncer = log_error_metrics.LogErrorMetricsSyncer(
            _make_db, es_fn=fake_es, vm_post_fn=fake_vm, now_fn=lambda: now_sec
        )
        res = syncer.sync_intake_health()
        self.assertTrue(res["ok"])
        self.assertEqual(res["deadletter_total"], 3)
        self.assertEqual(res["freshness_stores"], 2)
        self.assertEqual(len(pushed), 1)
        text = pushed[0]
        self.assertIn('obshub_kafka_intake_deadletter_total{namespace="rdflow-a61c1f421284bd83d5d8"} 3', text)
        self.assertIn('obshub_log_freshness_lag_seconds{store_id="8",store_name="prod-app-core"} 5.0', text)
        self.assertIn('obshub_log_freshness_lag_seconds{store_id="9",store_name="prod-ack-im"} 12.0', text)

    def test_sync_intake_health_handles_404_deadletter_index_as_zero(self):
        pushed = []
        now_sec = 1798608000.0

        def fake_es(method, path, body=None, params=None, timeout=5):
            if path.endswith("/_count"):
                raise dataflow.FlowError(404, "index_not_found")
            return {"aggregations": {"by_store": {"buckets": []}}}

        syncer = log_error_metrics.LogErrorMetricsSyncer(
            _make_db, es_fn=fake_es, vm_post_fn=lambda u, p, h: (pushed.append(p.decode()), 204)[1], now_fn=lambda: now_sec
        )
        res = syncer.sync_intake_health()
        self.assertTrue(res["ok"])
        self.assertEqual(res["deadletter_total"], 0)
        self.assertIn('obshub_kafka_intake_deadletter_total{namespace="rdflow-a61c1f421284bd83d5d8"} 0', pushed[0])

    def test_get_retention_boundaries_parses_store_and_jaeger_limits(self):
        def fake_es(method, path, body=None, params=None, timeout=4):
            if path.startswith("/_cat/indices"):
                return [
                    {"index": "rdflow-a61c1f421284bd83d5d8-s8-2026-12-28"},
                    {"index": "rdflow-a61c1f421284bd83d5d8-s8-2026-12-30"},
                    {"index": "obshub-test-jaeger-span-2026-12-29"},
                    {"index": "obshub-test-jaeger-span-2026-12-30"},
                ]
            if path == "/_ilm/policy":
                return {
                    "rdflow-a61c1f421284bd83d5d8-s8": {"policy": {"phases": {"delete": {"min_age": "3d"}}}},
                    "rdflow-a61c1f421284bd83d5d8-s1": {"policy": {"phases": {"delete": {"min_age": "36h"}}}},
                    "obshub-jaeger-del-3d": {"policy": {"phases": {"delete": {"min_age": "2d"}}}},
                }
            return {}

        res = log_error_metrics.get_retention_boundaries(_make_db, es_fn=fake_es, force=True)
        self.assertEqual(res["stores"][8]["earliest_date"], "2026-12-28")
        self.assertEqual(res["stores"][8]["retention_days"], 3)
        self.assertEqual(res["stores"][1]["retention_days"], 1.5)
        self.assertEqual(res["trace"]["earliest_date"], "2026-12-29")
        self.assertEqual(res["trace"]["retention_days"], 2)


if __name__ == "__main__":
    unittest.main()

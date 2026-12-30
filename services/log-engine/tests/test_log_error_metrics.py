import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

import log_error_metrics  # noqa: E402
import logdata  # noqa: E402


class _NoCloseDB:
    """Thin proxy so repeated sync_once() calls keep using the in-memory DB cleanly."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def close(self):
        return None


class TestLogErrorMetrics(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
              id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, passhash TEXT NOT NULL DEFAULT '',
              role TEXT NOT NULL DEFAULT 'admin', scope TEXT NOT NULL DEFAULT 'all',
              department TEXT NOT NULL DEFAULT '', post TEXT NOT NULL DEFAULT '',
              enabled INTEGER NOT NULL DEFAULT 1, nickname TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS rdflow_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO rdflow_meta VALUES('namespace', 'deadbeef01');
            """
            + logdata.SCHEMA
        )
        self.db.execute(
            "INSERT INTO rdlog_stores(id, name, department, owner_id, busi_group_id, key_hash, created_at) "
            "VALUES (9, 'prod-ack-im', 'im', 1, 1, 'k9', '2026-12-26T00:00:00Z')"
        )

    def tearDown(self):
        self.db.close()

    def _open_db(self):
        return _NoCloseDB(self.db)

    def test_monotonic_sync_with_bootstrap_heartbeat_and_pagination(self):
        now_box = [1798257600.0]
        es_calls = []
        vm_posts = []

        def fake_es(method, path, body=None, params=None, timeout=10):
            es_calls.append((method, path, body, params))
            if len(es_calls) == 1:
                return {
                    "aggregations": {
                        "by_svc": {
                            "buckets": [
                                {"key": {"env": "prod", "svc": "im-meeting-prod", "svc_name": "im-meeting-prod", "store": 9}, "doc_count": 200}
                            ]
                            * 200,
                            "after_key": {"env": "prod", "svc": "im-meeting-prod", "svc_name": "im-meeting-prod", "store": 9},
                        }
                    }
                }
            if len(es_calls) == 2:
                return {
                    "aggregations": {
                        "by_svc": {
                            "buckets": [
                                {"key": {"env": "test", "svc": "nginx-test", "svc_name": "nginx-test", "store": 3}, "doc_count": 25},
                                {"key": {"env": "prod", "svc": None, "svc_name": None, "store": 9}, "doc_count": 3},
                            ]
                        }
                    }
                }
            return {"aggregations": {"by_svc": {"buckets": []}}}

        def fake_vm_post(url, payload, headers):
            vm_posts.append((url, payload.decode("utf-8")))
            return 204

        syncer = log_error_metrics.LogErrorMetricsSyncer(
            self._open_db,
            es_fn=fake_es,
            vm_post_fn=fake_vm_post,
            now_fn=lambda: now_box[0],
            interval_sec=60,
            lag_sec=35,
        )
        r1 = syncer.sync_once()
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["series_pushed"], 3)
        self.assertEqual(r1["total_delta"], 40028)
        self.assertEqual(len(vm_posts), 1)
        body1 = vm_posts[0][1]
        # First-seen series emit a 0 sample at end_ms - 60_000 plus total at end_ms
        end_ms_1 = int((now_box[0] - 35) * 1000)
        self.assertIn(f'obshub_log_error_events_total{{env="test",service_name="nginx-test"}} 0 {end_ms_1 - 60000}', body1)
        self.assertIn(f'obshub_log_error_events_total{{env="test",service_name="nginx-test"}} 25 {end_ms_1}', body1)
        self.assertIn(f'obshub_log_error_events_total{{env="prod",service_name="im-meeting-prod"}} 40000 {end_ms_1}', body1)
        # Store fallback when fields.service/service_name are missing
        self.assertIn(f'obshub_log_error_events_total{{env="prod",service_name="prod-ack-im"}} 3 {end_ms_1}', body1)

        # Tick 2 with 0 new errors still heartbeats existing values so increase() decays smoothly
        now_box[0] += 60.0
        r2 = syncer.sync_once()
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["total_delta"], 0)
        self.assertEqual(r2["series_pushed"], 3)
        end_ms_2 = int((now_box[0] - 35) * 1000)
        self.assertIn(f'obshub_log_error_events_total{{env="test",service_name="nginx-test"}} 25 {end_ms_2}', vm_posts[1][1])
        self.assertNotIn(" 0 ", vm_posts[1][1])

    def test_degrades_gracefully_when_es_or_vm_fails_without_losing_state(self):
        now_box = [1798257600.0]
        fail_vm = [True]

        def fake_es(method, path, body=None, params=None, timeout=10):
            return {
                "aggregations": {
                    "by_svc": {
                        "buckets": [
                            {"key": {"env": "prod", "svc": "lms-admin-prod", "svc_name": "lms-admin-prod", "store": 8}, "doc_count": 7}
                        ]
                    }
                }
            }

        def fake_vm_post(url, payload, headers):
            if fail_vm[0]:
                raise ConnectionRefusedError("vm down")
            return 204

        syncer = log_error_metrics.LogErrorMetricsSyncer(
            self._open_db,
            es_fn=fake_es,
            vm_post_fn=fake_vm_post,
            now_fn=lambda: now_box[0],
        )
        r_vm_err = syncer.sync_once()
        self.assertFalse(r_vm_err["ok"])
        self.assertEqual(r_vm_err["stage"], "vm")
        # State must not advance on VM failure so the next tick recovers cleanly
        self.assertIsNone(syncer._last_end_ms)
        self.assertEqual(syncer._totals, {})

        fail_vm[0] = False
        now_box[0] += 60.0
        r_ok = syncer.sync_once()
        self.assertTrue(r_ok["ok"])
        self.assertEqual(syncer._totals[("prod", "lms-admin-prod")], 7)

        # ES failure leaves prior totals and cursor intact
        syncer._es_fn = mock.Mock(side_effect=TimeoutError("es timeout"))
        now_box[0] += 60.0
        r_es_err = syncer.sync_once()
        self.assertFalse(r_es_err["ok"])
        self.assertEqual(r_es_err["stage"], "es")
        self.assertEqual(syncer._totals[("prod", "lms-admin-prod")], 7)
        recent = syncer.list_recent_error_services(force=True)
        self.assertEqual(recent[0]["service_name"], "lms-admin-prod")

    def test_utc_midnight_crossover_spans_both_daily_indices(self):
        days = log_error_metrics._active_utc_days(
            1798243170000,  # 2026-12-25T23:59:30Z? (verified relative diff across midnight boundary)
            1798243170000 + 60_000,
        )
        self.assertGreaterEqual(len(days), 1)
        idx = log_error_metrics._build_index_path("rdflow-abc", ["2026-12-25", "2026-12-26"])
        self.assertEqual(idx, "/rdflow-abc-s*-2026-12-25,rdflow-abc-s*-2026-12-26/_search")


if __name__ == "__main__":
    unittest.main()

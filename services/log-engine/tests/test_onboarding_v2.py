"""Unit tests for ObsHub v0.4.2 Onboarding P0 Capabilities:
- Path preflight security guard & sample dry-run preview
- Controlled service disable (keeps ES store & alerts intact, blocks read-only users)
- Optional HTTP Probe & SSL certificate linkage with graceful partial-success degradation
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import collector_hub  # noqa: E402
import logdata  # noqa: E402
import onboarding  # noqa: E402


class TestOnboardingV2Capabilities(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(logdata.SCHEMA)
        self.conn.executescript(collector_hub.SCHEMA)
        self.conn.executescript(onboarding.SCHEMA)
        self.admin = {"id": 1, "username": "root", "role": "admin", "scope": "all"}
        self.viewer = {"id": 2, "username": "viewer", "role": "viewer", "scope": "all"}
        # Register one online collector node
        self.conn.execute(
            "INSERT INTO collector_nodes(host, ip, vector_version, last_seen, vector_status) VALUES('node-a', '10.0.0.10', '0.43', strftime('%s','now'), 'running')"
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_preflight_blocks_traversal_and_sensitive_paths_and_previews_live_file(self):
        with self.assertRaises(onboarding.ValidationProblem):
            onboarding.preflight_onboarding(
                self.conn,
                self.admin,
                {"log_paths": ["/etc/shadow"], "log_preset": "springboot"},
            )
        with self.assertRaises(onboarding.ValidationProblem):
            onboarding.preflight_onboarding(
                self.conn,
                self.admin,
                {"log_paths": ["/data/app/../../etc/passwd"], "log_preset": "springboot"},
            )

        # Static fallback preview for non-local path
        res = onboarding.preflight_onboarding(
            self.conn,
            self.admin,
            {
                "node_mode": "online",
                "hosts": ["node-a"],
                "log_paths": ["/data/app/order-api/logs/*.log"],
                "log_preset": "springboot",
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "static_preset_preview")
        self.assertGreaterEqual(len(res["parsed_preview"]), 1)

        # Live local file tail sampling with secret redaction
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as tf:
            tf.write("2026-12-24 10:20:01 ERROR auth failed Bearer superSecretToken12345 trace_id=abcdef123456\n")
            tmp_path = tf.name
        try:
            live = onboarding.preflight_onboarding(
                self.conn,
                self.admin,
                {"node_mode": "online", "hosts": ["node-a"], "log_paths": [tmp_path], "log_preset": "springboot"},
            )
            self.assertEqual(live["mode"], "live_file_sample")
            raw_line = live["parsed_preview"][0]["raw"]
            self.assertNotIn("superSecretToken12345", raw_line)
            self.assertIn("[REDACTED]", raw_line)
            self.assertEqual(live["parsed_preview"][0]["fields"].get("level"), "ERROR")
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    def test_disable_onboarding_disables_vector_tasks_and_preserves_store(self):
        created = onboarding.create_onboarding(
            self.conn,
            self.admin,
            {
                "service_name": "billing-api",
                "env": "prod",
                "node_mode": "online",
                "hosts": ["node-a"],
                "log_paths": ["/data/app/billing-api/logs/*.log"],
                "log_preset": "springboot",
                "trace_enabled": True,
                "trace_lang": "java",
            },
        )
        rec_id = created["id"]
        store_id = created["record"]["store_id"]
        task_ids = created["record"]["vector_task_ids"]
        self.assertEqual(len(task_ids), 1)

        # Viewer must get 403
        with self.assertRaises(logdata.Problem) as ctx:
            onboarding.disable_onboarding(self.conn, self.viewer, rec_id)
        self.assertEqual(ctx.exception.status, 403)

        # Admin disable succeeds, stops vector task, preserves log store
        dis = onboarding.disable_onboarding(self.conn, self.admin, rec_id)
        self.assertTrue(dis["ok"])
        self.assertEqual(dis["record"]["status"], "disabled")
        self.assertTrue(dis["preserved"]["historical_logs_kept"])
        self.assertTrue(dis["preserved"]["alert_rules_kept"])

        t_row = self.conn.execute("SELECT enabled FROM collector_vector_tasks WHERE id=?", (task_ids[0],)).fetchone()
        self.assertEqual(int(t_row["enabled"]), 0)
        s_row = self.conn.execute("SELECT id FROM rdlog_stores WHERE id=?", (store_id,)).fetchone()
        self.assertIsNotNone(s_row)

    def test_http_probe_and_ssl_linkage_with_graceful_ssl_failure(self):
        with mock.patch.object(
            onboarding,
            "_register_ssl_domain",
            return_value={"ok": False, "domain": "api.example.com", "port": 443, "error": "ssl timeout"},
        ):
            res = onboarding.create_onboarding(
                self.conn,
                self.admin,
                {
                    "service_name": "checkout-api",
                    "env": "test",
                    "node_mode": "online",
                    "hosts": ["node-a"],
                    "log_paths": ["/data/app/checkout-api/logs/*.log"],
                    "log_preset": "go-zap-json",
                    "probe_url": "https://api.example.com/health",
                    "enable_http_probe": True,
                    "enable_ssl_monitor": True,
                },
            )
        self.assertEqual(res["record"]["service_name"], "checkout-api")
        self.assertTrue(res["http_probe"]["ok"])
        self.assertFalse(res["ssl_monitor"]["ok"])
        probes = collector_hub.list_http_probes(self.conn)
        self.assertEqual(len(probes), 1)
        self.assertEqual(probes[0]["name"], "onb-test-checkout-api")


if __name__ == "__main__":
    unittest.main()

import sys
import unittest
from pathlib import Path
from unittest import mock

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

import cockpit_bff  # noqa: E402


class TestCockpitAlertsLiveAndEnv(unittest.TestCase):
    def setUp(self):
        with cockpit_bff._CACHE_LOCK:
            cockpit_bff._CACHE.clear()

    def test_normalize_env_allows_custom_and_blocks_injection(self):
        self.assertEqual(cockpit_bff._normalize_env("dev"), "dev")
        self.assertEqual(cockpit_bff._normalize_env("uat_01"), "uat_01")
        self.assertEqual(cockpit_bff._normalize_env("all"), "all")
        self.assertEqual(cockpit_bff._normalize_env('prod",job="evil'), "prod")

    def test_live_alerts_captures_process_down_n9e_and_caches(self):
        vm_calls = []

        def fake_vm(promql):
            vm_calls.append(promql)
            if "procstat_lookup_count" in promql:
                return [
                    {
                        "metric": {
                            "agent_hostname": "prod-app-01",
                            "service": "demo-gateway-prod",
                            "project": "demo",
                            "env": "prod",
                        },
                        "value": [1700000000, "0"],
                    }
                ]
            return []

        def fake_n9e(auth_header):
            return {
                "total": 1,
                "p1": 0,
                "p2": 0,
                "p3": 1,
                "available": True,
                "items": [
                    {
                        "id": 160,
                        "rule_name": "High memory",
                        "severity": 3,
                        "target_ident": "prod-app-02",
                        "trigger_value": "15.2",
                        "trigger_time": 1700000000,
                        "tags": ["env=prod"],
                    }
                ],
            }

        with mock.patch.object(cockpit_bff, "_vm_query", side_effect=fake_vm), mock.patch.object(
            cockpit_bff, "_fetch_n9e_alerts", side_effect=fake_n9e
        ):
            st, res1 = cockpit_bff.dispatch("GET", "/rd/cockpit/alerts-live", {"env": "prod"}, {"Authorization": "Bearer t"})
            self.assertEqual(st, 200)
            self.assertFalse(res1["cached"])
            self.assertEqual(res1["counts"]["crit"], 1)
            self.assertEqual(res1["counts"]["warn"], 1)
            first = res1["items"][0]
            self.assertEqual(first["kind"], "process_down")
            self.assertEqual(first["fingerprint"], "proc_down:prod:prod-app-01:demo-gateway-prod")

            # Second call within 10s hits cache without invoking VM again
            st2, res2 = cockpit_bff.dispatch("GET", "/rd/cockpit/alerts-live", {"env": "prod"}, {"Authorization": "Bearer t"})
            self.assertEqual(st2, 200)
            self.assertTrue(res2["cached"])
            self.assertEqual(len(vm_calls), 2)

    def test_live_alerts_partial_upstream_degradation(self):
        with mock.patch.object(cockpit_bff, "_vm_query", side_effect=RuntimeError("vm down")), mock.patch.object(
            cockpit_bff,
            "_fetch_n9e_alerts",
            return_value={
                "total": 1,
                "p1": 1,
                "p2": 0,
                "p3": 0,
                "available": True,
                "items": [{"id": 9, "rule_name": "DB down", "severity": 1, "target_ident": "db01", "tags": ["env=dev"]}],
            },
        ):
            res = cockpit_bff.get_live_alerts("dev", "Bearer x", force=True)
            self.assertTrue(res["degraded"]["vm"])
            self.assertFalse(res["degraded"]["n9e"])
            self.assertEqual(res["counts"]["crit"], 1)
            self.assertEqual(res["items"][0]["kind"], "n9e_alert")

    def test_ssl_summary_does_not_truncate_over_eight_urgent_certs(self):
        lines = [
            f'obshub_ssl_cert_days_left{{name="c{i}.example.com",domain="c{i}.example.com"}} {i + 1}'
            for i in range(11)
        ]
        with mock.patch.object(cockpit_bff, "_http_get_text", return_value="\n".join(lines)):
            res = cockpit_bff._fetch_ssl_summary()
            self.assertEqual(len(res["urgent"]), 11)

    def test_live_alerts_includes_ssl_urgent_3d_count_and_degrades(self):
        mock_ssl = {
            "total": 4,
            "expired": 1,
            "expiring": 2,
            "ok": 1,
            "urgent": [],
            "available": True,
            "certs": [
                {"name": "expired.com", "domain": "expired.com", "days_left": -1},
                {"name": "two-days.com", "domain": "two-days.com", "days_left": 2},
                {"name": "three-days.com", "domain": "three-days.com", "days_left": 3},
                {"name": "healthy.com", "domain": "healthy.com", "days_left": 40},
            ],
        }
        with mock.patch.object(cockpit_bff, "_vm_query", return_value=[]), mock.patch.object(
            cockpit_bff, "_fetch_n9e_alerts", return_value={"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": True}
        ), mock.patch.object(cockpit_bff, "_fetch_ssl_summary_cached", return_value=mock_ssl):
            res = cockpit_bff.get_live_alerts("prod", "Bearer x", force=True)
            self.assertEqual(res["ssl_urgent_3d"]["count"], 2)
            self.assertEqual(res["ssl_urgent_3d"]["domains"], ["expired.com", "two-days.com"])

        with mock.patch.object(cockpit_bff, "_vm_query", return_value=[]), mock.patch.object(
            cockpit_bff, "_fetch_n9e_alerts", return_value={"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": True}
        ), mock.patch.object(cockpit_bff, "_fetch_ssl_summary_cached", side_effect=RuntimeError("ssl down")):
            res_down = cockpit_bff.get_live_alerts("prod", "Bearer x", force=True)
            self.assertEqual(res_down["ssl_urgent_3d"]["count"], 0)
            self.assertFalse(res_down["ssl_urgent_3d"]["available"])

    def test_live_alerts_domain_classification_and_counts(self):
        fake_n9e = {
            "total": 4,
            "p1": 1,
            "p2": 2,
            "p3": 1,
            "available": True,
            "items": [
                {
                    "id": 1,
                    "rule_name": "Machine load - high memory, please pay attention - categraf",
                    "severity": 2,
                    "target_ident": "jn-lms01",
                    "trigger_value": "13.67",
                    "trigger_time": 1700000001,
                    "tags": ["env=prod"],
                },
                {
                    "id": 2,
                    "rule_name": "Redis memory high",
                    "severity": 1,
                    "target_ident": "dev02-hz",
                    "trigger_value": "92",
                    "trigger_time": 1700000002,
                    "tags": ["env=prod"],
                },
                {
                    "id": 3,
                    "rule_name": "log_error_burst",
                    "severity": 2,
                    "target_ident": "",
                    "trigger_value": "55",
                    "trigger_time": 1700000003,
                    "tags": ["env=prod", "service_name=im-meeting-prod"],
                },
                {
                    "id": 4,
                    "rule_name": "Unknown global rule",
                    "severity": 3,
                    "target_ident": "",
                    "trigger_value": "1",
                    "trigger_time": 1700000004,
                    "tags": ["env=prod"],
                },
            ],
        }
        with mock.patch.object(cockpit_bff, "_vm_query", return_value=[]), mock.patch.object(
            cockpit_bff, "_fetch_n9e_alerts", return_value=fake_n9e
        ):
            res = cockpit_bff.get_live_alerts("prod", "Bearer t", force=True)

        self.assertEqual(res["domain_counts"]["infra"], {"total": 1, "crit": 0, "warn": 1})
        self.assertEqual(res["domain_counts"]["middleware"], {"total": 1, "crit": 1, "warn": 0})
        self.assertEqual(res["domain_counts"]["business"], {"total": 1, "crit": 0, "warn": 1})
        by_title = {it["title"]: it for it in res["items"]}
        mem_it = by_title["[P2] Machine load - high memory, please pay attention - categraf"]
        self.assertEqual(mem_it["domain"], "infra")
        self.assertEqual(mem_it["domain_label"], "基础设施")
        self.assertEqual(mem_it["action_tab"], "infra")
        self.assertEqual(mem_it["action_filter"], "jn-lms01")
        biz_it = by_title["[P2] log_error_burst"]
        self.assertEqual(biz_it["domain"], "business")
        self.assertEqual(biz_it["action_tab"], "business")
        self.assertEqual(biz_it["action_filter"], "im-meeting-prod")
        mw_it = by_title["[P1] Redis memory high"]
        self.assertEqual(mw_it["domain"], "middleware")
        self.assertEqual(mw_it["action_tab"], "middleware")
        unk_it = by_title["[P3] Unknown global rule"]
        self.assertEqual(unk_it["domain"], "overview")
        self.assertEqual(unk_it["action_tab"], "overview")


if __name__ == "__main__":
    unittest.main()

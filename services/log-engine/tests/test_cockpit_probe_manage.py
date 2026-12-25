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
    sys.modules["mysql_db"] = types.ModuleType("mysql_db")

import cockpit_bff  # noqa: E402
import collector_hub  # noqa: E402
import logdata  # noqa: E402


class TestCockpitProbeManage(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(collector_hub.SCHEMA)
        import time
        now_ts = int(time.time())
        self.db.execute(
            "INSERT INTO collector_nodes(host, ip, host_group, last_seen) VALUES (?, ?, ?, ?)",
            ("jn-erp01", "10.0.0.10", "erp", now_ts),
        )
        self.db.execute(
            "INSERT INTO collector_nodes(host, ip, host_group, last_seen) VALUES (?, ?, ?, ?)",
            ("jn-lms01", "10.0.0.11", "lms", now_ts),
        )
        self.admin = {"id": 1, "username": "root", "role": "admin"}
        self.viewer = {"id": 2, "username": "dev1", "role": "standard"}
        collector_hub.save_http_probe(
            self.db,
            self.admin,
            {
                "name": "lms-学员",
                "host": "jn-erp01",
                "category": "cdn",
                "targets": ["https://lms-employee.eysscm.com/"],
            },
        )

    def tearDown(self):
        self.db.close()

    def test_get_probe_candidates_filters_wildcards_and_dedups(self):
        mock_ssl = {
            "total": 5,
            "expired": 0,
            "expiring": 0,
            "ok": 5,
            "urgent": [],
            "available": True,
            "certs": [
                {"name": "泛域名", "domain": "*.eysscm.com", "days_left": 60},
                {"name": "本地", "domain": "localhost", "days_left": 60},
                {"name": "lms-学员", "domain": "lms-employee.eysscm.com", "days_left": 45},
                {"name": "ERP 门户", "domain": "erp.eysscm.com", "days_left": 90},
                {"name": "ERP 门户重复", "domain": "ERP.EYSSCM.COM", "days_left": 90},
            ],
        }
        with mock.patch.object(cockpit_bff, "_fetch_ssl_summary", return_value=mock_ssl):
            res = cockpit_bff.get_probe_candidates(self.db)

        domains = [c["domain"] for c in res["candidates"]]
        self.assertEqual(domains, ["erp.eysscm.com", "lms-employee.eysscm.com"])
        self.assertFalse(res["candidates"][0]["already_monitored"])
        self.assertTrue(res["candidates"][1]["already_monitored"])
        self.assertEqual(res["default_host"], "jn-erp01")
        self.assertEqual(len(res["existing_probes"]), 1)

    def test_get_probe_candidates_degrades_when_ssl_unavailable(self):
        mock_ssl = {"total": 0, "expired": 0, "expiring": 0, "ok": 0, "urgent": [], "certs": [], "available": False}
        with mock.patch.object(cockpit_bff, "_fetch_ssl_summary", return_value=mock_ssl):
            res = cockpit_bff.get_probe_candidates(self.db)
        self.assertEqual(res["candidates"], [])
        self.assertFalse(res["ssl_available"])
        self.assertIn("jn-erp01", res["hosts"])

    def test_quick_add_probes_batch_and_permissions(self):
        with self.assertRaises(logdata.Problem) as ctx:
            cockpit_bff.quick_add_probes(
                self.db,
                self.viewer,
                {"host": "jn-erp01", "items": [{"name": "erp", "url": "https://erp.eysscm.com/"}]},
            )
        self.assertEqual(ctx.exception.status, 403)

        res = cockpit_bff.quick_add_probes(
            self.db,
            self.admin,
            {
                "host": "jn-erp01",
                "items": [
                    {"name": "lms-学员", "url": "https://lms-employee.eysscm.com/"},
                    {"name": "lms-学员", "url": "https://erp.eysscm.com/"},
                ],
            },
        )
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(len(res["created"]), 1)
        self.assertEqual(res["created"][0]["name"], "lms-学员-2")

    def test_quick_add_rejects_over_20_items(self):
        items = [{"name": f"site-{i}", "url": f"https://s{i}.example.com/"} for i in range(21)]
        with self.assertRaises(logdata.Problem) as ctx:
            cockpit_bff.quick_add_probes(self.db, self.admin, {"host": "jn-erp01", "items": items})
        self.assertEqual(ctx.exception.status, 400)

    def test_probe_connectivity_validates_scheme_and_admin(self):
        with self.assertRaises(logdata.Problem) as ctx:
            cockpit_bff.test_probe_connectivity(self.viewer, {"url": "https://erp.eysscm.com/"})
        self.assertEqual(ctx.exception.status, 403)

        with self.assertRaises(logdata.Problem) as ctx2:
            cockpit_bff.test_probe_connectivity(self.admin, {"url": "ftp://erp.eysscm.com/"})
        self.assertEqual(ctx2.exception.status, 400)

    def test_quick_add_defaults_to_head_with_env_label_and_405_fallback(self):
        res = cockpit_bff.quick_add_probes(
            self.db,
            self.admin,
            {"host": "jn-erp01", "env": "prod", "items": [{"name": "asc-site", "url": "https://asc.eysscm.com/"}]},
        )
        self.assertEqual(len(res["created"]), 1)
        probes = {p["name"]: p for p in collector_hub.list_http_probes(self.db)}
        self.assertEqual(probes["asc-site"]["method"], "HEAD")
        self.assertEqual(probes["asc-site"]["labels"].get("env"), "prod")

        class _Resp:
            def __init__(self, code):
                self.status_code = code

        with mock.patch.object(cockpit_bff, "_HTTP_SESSION") as sess:
            sess.request.side_effect = [_Resp(405), _Resp(200)]
            chk = cockpit_bff.test_probe_connectivity(self.admin, {"url": "https://asc.eysscm.com/", "method": "HEAD"})
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["fallback_method"], "GET")
        self.assertEqual(chk["method_used"], "GET")

    def test_deleted_probe_tombstone_and_multi_remote_addr_aggregation(self):
        # 1) Create and delete a probe -> tombstone suppresses stale VM samples immediately
        created = cockpit_bff.quick_add_probes(
            self.db,
            self.admin,
            {"host": "jn-erp01", "env": "prod", "items": [{"name": "供应链首页", "url": "https://www.eysscm.com/"}]},
        )
        pid = created["created"][0]["id"]
        collector_hub.delete_http_probe(self.db, self.admin, pid)

        def fake_vm_query(promql):
            if "http_response_response_time" in promql and "avg_over_time" not in promql and "max_over_time" not in promql:
                return [
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://www.eysscm.com/", "probe": "供应链首页"}, "value": [100, "0.57"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.1:443"}, "value": [100, "0.03"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.2:443"}, "value": [100, "0.05"]},
                ]
            if "avg_over_time" in promql:
                return [
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://www.eysscm.com/", "probe": "供应链首页"}, "value": [100, "571.1"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.1:443"}, "value": [100, "30.0"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.2:443"}, "value": [100, "50.0"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.3:443"}, "value": [100, "100.0"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.4:443"}, "value": [100, "220.0"]},
                ]
            if "max_over_time(http_response_response_time" in promql:
                return [
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.1:443"}, "value": [100, "120.0"]},
                    {"metric": {"agent_hostname": "jn-erp01", "target": "https://asc.eysscm.com/", "probe": "asc.eysscm.com:443", "remote_addr": "1.1.1.4:443"}, "value": [100, "2800.0"]},
                ]
            return []

        with mock.patch.object(cockpit_bff, "_vm_query", side_effect=fake_vm_query), \
             mock.patch.object(cockpit_bff, "_vm_query_range", return_value=[]), \
             mock.patch.object(cockpit_bff, "_fetch_n9e_alerts", return_value={"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": False}), \
             mock.patch.object(cockpit_bff, "_fetch_n9e_targets", return_value={"total": 0, "hosts": {}, "available": False}), \
             mock.patch.object(cockpit_bff, "_fetch_ssl_summary", return_value={"total": 0, "expired": 0, "expiring": 0, "ok": 0, "urgent": [], "available": False}):
            ov = cockpit_bff.get_overview("prod", "1h", "", force=True)

        names = [p["probe_name"] for p in ov["probes"]]
        self.assertNotIn("供应链首页", names)
        self.assertEqual(names, ["asc.eysscm.com:443"])
        self.assertEqual(ov["probes"][0]["avg3m_ms"], 100.0)
        self.assertEqual(ov["probes"][0]["max3m_ms"], 2800.0)

        # 2) Re-creating clears the tombstone immediately
        cockpit_bff.quick_add_probes(
            self.db,
            self.admin,
            {"host": "jn-erp01", "env": "prod", "items": [{"name": "供应链首页", "url": "https://www.eysscm.com/"}]},
        )
        with mock.patch.object(cockpit_bff, "_vm_query", side_effect=fake_vm_query), \
             mock.patch.object(cockpit_bff, "_vm_query_range", return_value=[]), \
             mock.patch.object(cockpit_bff, "_fetch_n9e_alerts", return_value={"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": False}), \
             mock.patch.object(cockpit_bff, "_fetch_n9e_targets", return_value={"total": 0, "hosts": {}, "available": False}), \
             mock.patch.object(cockpit_bff, "_fetch_ssl_summary", return_value={"total": 0, "expired": 0, "expiring": 0, "ok": 0, "urgent": [], "available": False}):
            ov2 = cockpit_bff.get_overview("prod", "1h", "", force=True)
        self.assertIn("供应链首页", [p["probe_name"] for p in ov2["probes"]])


if __name__ == "__main__":
    unittest.main()

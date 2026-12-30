import sqlite3
import sys
import types
import unittest
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_DIR))
sys.path.insert(0, str(ROOT_DIR))

try:
    import pymysql  # noqa: F401
    import sqlglot  # noqa: F401
except ImportError:
    if "mysql_db" not in sys.modules:
        _m = types.ModuleType("mysql_db")
        _m.IntegrityError = sqlite3.IntegrityError
        _m.OperationalError = sqlite3.OperationalError
        sys.modules["mysql_db"] = _m

import alert_wizard  # noqa: E402
import collector_hub  # noqa: E402
import logdata  # noqa: E402
import onboarding  # noqa: E402


ADMIN_ACTOR = {"id": 1, "username": "root", "role": "admin", "scope": "all", "busi_group_ids": [1]}
READONLY_ACTOR = {"id": 2, "username": "viewer", "role": "member", "scope": "busi_group", "busi_group_ids": [1]}


class FakeNightingale:
    """In-memory mock for Nightingale alert-rules / datasource / targets endpoints."""

    def __init__(self):
        self.next_id = 100
        self.rules: dict[int, dict] = {}
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, path: str, *, auth_header: str = "", payload=None, timeout: float = 5.0):
        self.calls.append((method, path))
        if method == "POST" and path == "/api/n9e/datasource/list":
            return 200, {"dat": [{"id": 7, "name": "victoriametrics", "plugin_type": "prometheus"}], "err": ""}
        if method == "GET" and path.startswith("/api/n9e/busi-group/") and path.endswith("/alert-rules"):
            return 200, {"dat": list(self.rules.values()), "err": ""}
        if method == "POST" and path.startswith("/api/n9e/busi-group/") and path.endswith("/alert-rules"):
            resp_dat = {}
            for r in payload or []:
                rid = self.next_id
                self.next_id += 1
                stored = {**r, "id": rid}
                self.rules[rid] = stored
                resp_dat[r["name"]] = ""
            return 200, {"dat": resp_dat, "err": ""}
        if method == "PUT" and "/alert-rule/" in path:
            rid = int(path.rsplit("/", 1)[-1])
            if rid not in self.rules:
                return 404, {"err": "not found"}
            self.rules[rid] = {**payload, "id": rid}
            return 200, {"dat": self.rules[rid], "err": ""}
        if method == "DELETE" and path.startswith("/api/n9e/busi-group/") and path.endswith("/alert-rules"):
            for rid in (payload or {}).get("ids") or []:
                self.rules.pop(int(rid), None)
            return 200, {"dat": None, "err": ""}
        if method == "GET" and path.startswith("/api/n9e/targets"):
            return 200, {"dat": {"list": [{"ident": "prod-node-02", "host_ip": "10.0.0.22"}]}, "err": ""}
        return 200, {"dat": [], "err": ""}


class TestZeroCodeAlertWizard(unittest.TestCase):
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
            INSERT INTO users(id, username, role, scope) VALUES (1, 'root', 'admin', 'all');
            """
            + logdata.SCHEMA
            + collector_hub.SCHEMA
            + onboarding.SCHEMA
            + alert_wizard.SCHEMA
        )
        self.n9e = FakeNightingale()

    def tearDown(self):
        self.db.close()

    def test_compile_all_five_alert_intents(self):
        c1 = alert_wizard.compile_alert_intent(
            {"intent": "trace_error_rate", "target_name": "order-service", "span_name": "POST /api/orders/checkout", "threshold": 5}
        )
        self.assertIn('service_name="order-service"', c1["prom_ql"])
        self.assertIn('span_name="POST /api/orders/checkout"', c1["prom_ql"])
        self.assertIn('status_code="STATUS_CODE_ERROR"', c1["prom_ql"])
        self.assertTrue(c1["prom_ql"].endswith("> 5"))

        c2 = alert_wizard.compile_alert_intent(
            {"intent": "trace_p95_latency", "target_name": "order-service", "threshold": 350}
        )
        self.assertIn("traces_span_metrics_duration_milliseconds_bucket", c2["prom_ql"])
        self.assertIn("histogram_quantile(0.95", c2["prom_ql"])
        self.assertTrue(c2["prom_ql"].endswith("> 350"))

        c3 = alert_wizard.compile_alert_intent(
            {"intent": "log_error_burst", "target_name": "order-service", "keyword": "DB lock wait timeout", "threshold": 15}
        )
        self.assertIn("obshub_log_error_events_total", c3["prom_ql"])
        self.assertIn("DB lock wait timeout", c3["n9e_rule"]["note"])

        c4 = alert_wizard.compile_alert_intent(
            {"intent": "host_resource_high", "target_name": "app-node-01", "metric_kind": "disk", "threshold": 88}
        )
        self.assertIn('disk_used_percent{ident="app-node-01"', c4["prom_ql"])
        self.assertTrue(c4["prom_ql"].endswith("> 88"))

        c5 = alert_wizard.compile_alert_intent(
            {"intent": "ssl_expiry_soon", "target_name": "api.example.com", "threshold": 14}
        )
        self.assertEqual(c5["prom_ql"], 'obshub_ssl_cert_days_left{domain="api.example.com"} < 14')

        c6 = alert_wizard.compile_alert_intent(
            {"intent": "process_down", "target_name": "demo-gateway-prod", "env": "prod"}
        )
        self.assertEqual(c6["prom_ql"], 'procstat_lookup_count{service="demo-gateway-prod",env="prod"} == 0')
        self.assertEqual(c6["params"]["severity"], 1)
        self.assertEqual(c6["params"]["duration_sec"], 60)

        with self.assertRaises(logdata.Problem) as bad_ctx:
            alert_wizard.compile_alert_intent({"intent": "process_down", "target_name": 'bad"svc'})
        self.assertEqual(bad_ctx.exception.status, 400)

        # Ensure Nightingale rule names never contain forbidden characters (< > [ ] / *)
        for compiled in (c1, c2, c3, c4, c5, c6):
            for bad_ch in ("<", ">", "[", "]", "/", "*"):
                self.assertNotIn(bad_ch, compiled["name"])

    def test_baseline_with_real_24h_history_and_honest_degradation(self):
        # 1. Real 24h history where P95 ~= 140ms -> recommended 350ms
        vals = [[1700000000 + i * 900, str(100 + (i % 10) * 4.5)] for i in range(40)]
        bl = alert_wizard.compute_alert_baseline(
            {"intent": "trace_p95_latency", "target_name": "order-service"},
            vm_query_range_fn=lambda q, d, s: [{"metric": {}, "values": vals}],
        )
        self.assertTrue(bl["has_history"])
        self.assertFalse(bl["query_error"])
        self.assertAlmostEqual(bl["p95"], 140.5, delta=1.5)
        self.assertGreaterEqual(bl["recommended_threshold"], 340)
        self.assertTrue(len(bl["points"]) > 0)

        # 2. No historical data -> honest degradation, empty points, default threshold
        bl_empty = alert_wizard.compute_alert_baseline(
            {"intent": "trace_p95_latency", "target_name": "brand-new-svc"},
            vm_query_range_fn=lambda q, d, s: [],
        )
        self.assertFalse(bl_empty["has_history"])
        self.assertFalse(bl_empty["query_error"])
        self.assertEqual(bl_empty["points"], [])
        self.assertEqual(bl_empty["recommended_threshold"], 500.0)
        self.assertIn("暂无 24h 历史数据", bl_empty["message"])

        # 3. VM timeout / exception -> honest degradation, never crashes
        def _boom(q, d, s):
            raise TimeoutError("vm timeout")

        bl_err = alert_wizard.compute_alert_baseline(
            {"intent": "trace_p95_latency", "target_name": "brand-new-svc"},
            vm_query_range_fn=_boom,
        )
        self.assertFalse(bl_err["has_history"])
        self.assertTrue(bl_err["query_error"])
        self.assertEqual(bl_err["points"], [])
        self.assertEqual(bl_err["recommended_threshold"], 500.0)

    def test_idempotent_save_uncovered_assets_and_standard_pack(self):
        # Register payment-service via log store + trace & one host via collector_nodes
        logdata.create_store(self.db, {"name": "payment-service-prod"}, ADMIN_ACTOR)
        collector_hub.record_heartbeat(self.db, {"host": "app-node-01", "ip": "10.0.0.11"})

        insp1 = alert_wizard.inspect_uncovered_assets(
            self.db,
            ADMIN_ACTOR,
            vm_query_fn=lambda q: [{"metric": {"service_name": "payment-service"}, "value": [1, "10"]}],
            n9e_req_fn=self.n9e.request,
        )
        svc_names = [s["name"] for s in insp1["uncovered_services"]]
        host_names = [h["name"] for h in insp1["uncovered_hosts"]]
        self.assertIn("payment-service", svc_names)
        self.assertIn("app-node-01", host_names)
        self.assertIn("prod-node-02", host_names)

        # Apply standard protection pack for payment-service -> creates 4 rules (incl. process_down P1)
        pack1 = alert_wizard.apply_standard_pack(
            self.db,
            ADMIN_ACTOR,
            {"target_type": "service", "target_name": "payment-service", "env": "prod"},
            n9e_req_fn=self.n9e.request,
            vm_query_range_fn=lambda q, d, s: [],
        )
        self.assertEqual(pack1["created"], 4)
        self.assertEqual(pack1["updated"], 0)
        self.assertEqual(len(self.n9e.rules), 4)

        # Clicking again MUST be idempotent (0 created, 4 updated, still 4 rules in N9E!)
        pack2 = alert_wizard.apply_standard_pack(
            self.db,
            ADMIN_ACTOR,
            {"target_type": "service", "target_name": "payment-service", "env": "prod"},
            n9e_req_fn=self.n9e.request,
            vm_query_range_fn=lambda q, d, s: [],
        )
        self.assertEqual(pack2["created"], 0)
        self.assertEqual(pack2["updated"], 4)
        self.assertEqual(len(self.n9e.rules), 4)

        # Re-inspect uncovered assets -> payment-service is now covered!
        insp2 = alert_wizard.inspect_uncovered_assets(
            self.db,
            ADMIN_ACTOR,
            vm_query_fn=lambda q: [{"metric": {"service_name": "payment-service"}, "value": [1, "10"]}],
            n9e_req_fn=self.n9e.request,
        )
        self.assertNotIn("payment-service", [s["name"] for s in insp2["uncovered_services"]])

    def test_readonly_user_rejected_and_mysql_ddl_compatible(self):
        with self.assertRaises(logdata.Problem) as ctx:
            alert_wizard.save_wizard_alert(
                self.db,
                READONLY_ACTOR,
                {"intent": "trace_error_rate", "target_name": "order-service", "threshold": 5},
                n9e_req_fn=self.n9e.request,
            )
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(len(self.n9e.rules), 0)

        with self.assertRaises(logdata.Problem) as ctx2:
            alert_wizard.apply_standard_pack(
                self.db,
                READONLY_ACTOR,
                {"target_type": "service", "target_name": "order-service"},
                n9e_req_fn=self.n9e.request,
            )
        self.assertEqual(ctx2.exception.status, 403)
        self.assertIn("CREATE TABLE IF NOT EXISTS rd_wizard_alert_bindings", alert_wizard.MYSQL_SCHEMA)
        self.assertNotIn("TEXT NOT NULL DEFAULT", alert_wizard.MYSQL_SCHEMA)

    def test_toggle_and_delete_wizard_alert_and_readonly_403(self):
        saved = alert_wizard.save_wizard_alert(
            self.db,
            ADMIN_ACTOR,
            {"intent": "process_down", "target_name": "lms-admin-prod", "env": "prod", "threshold": 0},
            n9e_req_fn=self.n9e.request,
        )
        bid = saved["id"]
        n9e_id = saved["n9e_rule_id"]
        self.assertTrue(alert_wizard.list_bindings(self.db)[0]["enabled"])
        self.assertEqual(self.n9e.rules[n9e_id]["disabled"], 0)

        # Readonly user cannot toggle or delete
        with self.assertRaises(logdata.Problem) as ctx_t:
            alert_wizard.toggle_wizard_alert(self.db, READONLY_ACTOR, bid, {"enabled": False}, n9e_req_fn=self.n9e.request)
        self.assertEqual(ctx_t.exception.status, 403)
        with self.assertRaises(logdata.Problem) as ctx_d:
            alert_wizard.delete_wizard_alert(self.db, READONLY_ACTOR, bid, n9e_req_fn=self.n9e.request)
        self.assertEqual(ctx_d.exception.status, 403)

        # Admin toggle off -> updates N9E disabled=1 and local enabled=False
        tog_off = alert_wizard.toggle_wizard_alert(self.db, ADMIN_ACTOR, bid, {"enabled": False}, n9e_req_fn=self.n9e.request)
        self.assertFalse(tog_off["enabled"])
        self.assertEqual(self.n9e.rules[n9e_id]["disabled"], 1)
        self.assertFalse(alert_wizard.list_bindings(self.db)[0]["enabled"])

        # Admin delete -> removes N9E rule and local binding row
        deleted = alert_wizard.delete_wizard_alert(self.db, ADMIN_ACTOR, bid, n9e_req_fn=self.n9e.request)
        self.assertEqual(deleted["deleted"], bid)
        self.assertTrue(deleted["n9e_deleted"])
        self.assertNotIn(n9e_id, self.n9e.rules)
        self.assertEqual(alert_wizard.list_bindings(self.db), [])

        # Deleting a binding whose N9E rule was already removed still cleans local DB gracefully
        saved2 = alert_wizard.save_wizard_alert(
            self.db,
            ADMIN_ACTOR,
            {"intent": "log_error_burst", "target_name": "oa-server", "threshold": 20},
            n9e_req_fn=self.n9e.request,
        )
        self.n9e.rules.clear()
        deleted2 = alert_wizard.delete_wizard_alert(self.db, ADMIN_ACTOR, saved2["id"], n9e_req_fn=self.n9e.request)
        self.assertEqual(deleted2["deleted"], saved2["id"])
        self.assertEqual(alert_wizard.list_bindings(self.db), [])

    def test_inspect_uncovered_assets_discovers_non_otel_prod_services_and_recommends_by_signal(self):
        collector_hub.record_heartbeat(self.db, {"host": "jn-lms01", "ip": "172.17.0.92", "host_group": "prod"})
        self.db.execute(
            "INSERT INTO collector_vector_tasks(name, host, store_id, source_kind, include_json, exclude_json, containers_json, enabled, revision, updated_at) "
            "VALUES ('prod-lms01-app', 'jn-lms01', 8, 'docker', '[]', '[]', '[\"yiyunying-agent-api\"]', 1, 1, 1)"
        )

        def fake_vm(promql: str):
            if "traces_span_metrics_calls_total" in promql:
                return [{"metric": {"service_name": "im-meeting-test", "deployment_environment": "test"}, "value": [1, "5"]}]
            if "procstat_lookup_count" in promql:
                return [
                    {"metric": {"service": "lms-admin-prod", "env": "prod"}, "value": [1, "1"]},
                    {"metric": {"service": "java-total-summary", "env": "prod"}, "value": [1, "8"]},
                ]
            if "obshub_log_error_events_total" in promql:
                return [
                    {"metric": {"service_name": "lms-admin-prod", "env": "prod"}, "value": [1, "3"]},
                    {"metric": {"service_name": "im-easemob-webhook-prod", "env": "prod"}, "value": [1, "12"]},
                ]
            return []

        insp = alert_wizard.inspect_uncovered_assets(self.db, ADMIN_ACTOR, vm_query_fn=fake_vm, n9e_req_fn=self.n9e.request)
        by_name = {s["name"]: s for s in insp["uncovered_services"]}
        self.assertNotIn("java-total-summary", by_name)

        lms = by_name["lms-admin-prod"]
        self.assertEqual(lms["env"], "prod")
        self.assertTrue(lms["has_procstat"])
        self.assertTrue(lms["has_log"])
        self.assertFalse(lms["has_trace"])
        self.assertEqual(lms["recommended_intents"], ["process_down", "log_error_burst"])

        webhook = by_name["im-easemob-webhook-prod"]
        self.assertEqual(webhook["env"], "prod")
        self.assertEqual(webhook["recommended_intents"], ["log_error_burst"])

        agent_api = by_name["yiyunying-agent-api"]
        self.assertEqual(agent_api["env"], "prod")
        self.assertEqual(agent_api["recommended_intents"], ["log_error_burst"])

        trace_svc = by_name["im-meeting-test"]
        self.assertEqual(trace_svc["env"], "test")
        self.assertEqual(trace_svc["recommended_intents"], ["trace_error_rate", "trace_p95_latency"])

        # Applying pack with explicit intents creates only relevant rules (no bogus trace rules for non-OTel service)
        pack = alert_wizard.apply_standard_pack(
            self.db,
            ADMIN_ACTOR,
            {
                "targets": [
                    {
                        "target_type": "service",
                        "target_name": "lms-admin-prod",
                        "env": "prod",
                        "intents": lms["recommended_intents"],
                    }
                ]
            },
            n9e_req_fn=self.n9e.request,
            vm_query_range_fn=lambda q, d, s: [],
        )
        self.assertEqual(pack["created"], 2)
        self.assertEqual({r["intent"] for r in pack["rules"]}, {"process_down", "log_error_burst"})

        # Partial VM query failure degrades without crashing
        def flaky_vm(promql: str):
            if "procstat_lookup_count" in promql:
                raise TimeoutError("vm procstat timeout")
            return fake_vm(promql)

        insp_deg = alert_wizard.inspect_uncovered_assets(self.db, ADMIN_ACTOR, vm_query_fn=flaky_vm, n9e_req_fn=self.n9e.request)
        self.assertIn("im-easemob-webhook-prod", [s["name"] for s in insp_deg["uncovered_services"]])


if __name__ == "__main__":
    unittest.main()

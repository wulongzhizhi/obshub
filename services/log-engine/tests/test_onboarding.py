import json
import sqlite3
import sys
import types
import unittest
from datetime import datetime, timezone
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

import collector_hub  # noqa: E402
import logdata  # noqa: E402
import onboarding  # noqa: E402


ADMIN_ACTOR = {"id": 1, "username": "root", "role": "admin", "scope": "all", "busi_group_ids": [1]}
READONLY_ACTOR = {"id": 2, "username": "viewer", "role": "member", "scope": "busi_group", "busi_group_ids": [1]}


class TestGuidedOnboarding(unittest.TestCase):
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
        )
        # Register one online collector node
        collector_hub.record_heartbeat(
            self.db,
            {"host": "app-node-01", "ip": "10.0.0.11", "host_group": "test", "vector_status": "running"},
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_negative_path_traversal_and_sensitive_paths_rejected_with_structured_400(self):
        bad_paths = [
            "/data/app/../../etc/shadow",
            "/.ssh/id_rsa",
            "/home/deploy/.ssh/authorized_keys",
            "/etc/passwd",
            "/proc/self/environ",
            "/var/run/docker.sock",
            "logs/app.log",
            "./app.log",
            "/",
            "/data/app/order.log; cat /etc/shadow",
        ]
        for bad in bad_paths:
            with self.subTest(bad_path=bad):
                with self.assertRaises(onboarding.ValidationProblem) as ctx:
                    onboarding.create_onboarding(
                        self.db,
                        ADMIN_ACTOR,
                        {
                            "service_name": "order-service",
                            "env": "test",
                            "node_mode": "online",
                            "hosts": ["app-node-01"],
                            "log_paths": [bad],
                            "log_preset": "springboot",
                        },
                    )
                exc = ctx.exception
                self.assertEqual(exc.status, 400)
                self.assertEqual(exc.field, "log_paths")
                self.assertTrue(exc.errors)
        # Ensure zero side effects in DB
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM collector_vector_tasks").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rd_onboarding_records").fetchone()[0], 0)

    def test_online_node_onboarding_idempotent_and_vector_hot_dispatch(self):
        res1 = onboarding.create_onboarding(
            self.db,
            ADMIN_ACTOR,
            {
                "service_name": "order-service",
                "env": "test",
                "node_mode": "online",
                "hosts": ["app-node-01"],
                "log_paths": ["/data/app/order/logs/*.log"],
                "log_preset": "springboot",
                "trace_enabled": True,
                "trace_lang": "java",
            },
            request_host="obshub.example.local:18090",
        )
        self.assertEqual(res1["store"]["store_name"], "test-order-service")
        self.assertTrue(res1["store"]["created"])
        self.assertTrue(res1["store"]["key_bound"])
        self.assertEqual(onboarding.normalize_new_store_name("nginx-test", "test"), "test-nginx")
        self.assertEqual(onboarding.normalize_new_store_name("test-nginx", "test"), "test-nginx")
        self.assertEqual(len(res1["vector_tasks"]), 1)
        self.assertEqual(res1["vector_tasks"][0]["revision"], 1)
        self.assertIn("-Dotel.service.name=order-service", res1["otel_snippet"]["command"])
        self.assertIn("deployment.environment=test", res1["otel_snippet"]["command"])

        # Rendered vector.toml for app-node-01 must include the new log glob, explicit service_name, and Nginx lowercase level support
        toml_res = collector_hub.render_vector_toml(self.db, "app-node-01", mask_secrets=False)
        self.assertIn("/data/app/order/logs/*.log", toml_res["toml"])
        self.assertIn('multiline.mode = "halt_before"', toml_res["toml"])
        self.assertIn('svc = "order-service"', toml_res["toml"])
        self.assertIn('contains(lvl_hdr, "[error]")', toml_res["toml"])
        self.assertIn('contains(lvl_hdr, "[warn]")', toml_res["toml"])

        # Duplicate (service_name, env) without allow_overwrite/edit_record_id MUST return 409 Conflict
        with self.assertRaises(onboarding.ConflictProblem) as dup_ctx:
            onboarding.create_onboarding(
                self.db,
                ADMIN_ACTOR,
                {
                    "service_name": "order-service",
                    "env": "test",
                    "node_mode": "online",
                    "hosts": ["app-node-01"],
                    "log_paths": ["/data/app/order/logs/*.log"],
                    "log_preset": "springboot",
                },
            )
        self.assertEqual(dup_ctx.exception.status, 409)
        self.assertEqual(dup_ctx.exception.code, "DUPLICATE_SERVICE_ONBOARDING")
        self.assertEqual(dup_ctx.exception.existing["id"], res1["id"])

        # Different service_name with overlapping host+path MUST return 409 LOG_PATH_CONFLICT
        with self.assertRaises(onboarding.ConflictProblem) as path_ctx:
            onboarding.create_onboarding(
                self.db,
                ADMIN_ACTOR,
                {
                    "service_name": "order-service-v2",
                    "env": "test",
                    "node_mode": "online",
                    "hosts": ["app-node-01"],
                    "log_paths": ["/data/app/order/logs/error.log"],
                    "log_preset": "springboot",
                },
            )
        self.assertEqual(path_ctx.exception.status, 409)
        self.assertEqual(path_ctx.exception.code, "LOG_PATH_CONFLICT")
        self.assertTrue(path_ctx.exception.conflicts)

        # Idempotent re-submit with edit_record_id updates revision instead of duplicating tasks/stores
        res2 = onboarding.create_onboarding(
            self.db,
            ADMIN_ACTOR,
            {
                "service_name": "order-service",
                "env": "test",
                "edit_record_id": res1["id"],
                "node_mode": "online",
                "hosts": ["app-node-01"],
                "log_paths": ["/data/app/order/logs/*.log", "/data/app/order/logs/err.log"],
                "log_preset": "springboot",
                "trace_enabled": True,
                "trace_lang": "java",
            },
        )
        self.assertFalse(res2["store"]["created"])
        self.assertEqual(res2["id"], res1["id"])
        self.assertEqual(res2["vector_tasks"][0]["revision"], 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM collector_vector_tasks").fetchone()[0], 1)

        # Shrinking hosts disables orphan Vector task on removed node
        collector_hub.record_heartbeat(
            self.db,
            {"host": "app-node-02", "ip": "10.0.0.12", "host_group": "test", "vector_status": "running"},
        )
        res3 = onboarding.create_onboarding(
            self.db,
            ADMIN_ACTOR,
            {
                "service_name": "order-service",
                "env": "test",
                "allow_overwrite": True,
                "node_mode": "online",
                "hosts": ["app-node-02"],
                "log_paths": ["/data/app/order/logs/*.log"],
                "log_preset": "springboot",
            },
        )
        self.assertEqual(len(res3["disabled_orphan_tasks"]), 1)
        old_enabled = self.db.execute(
            "SELECT enabled FROM collector_vector_tasks WHERE id=?",
            (res3["disabled_orphan_tasks"][0],),
        ).fetchone()[0]
        self.assertEqual(old_enabled, 0)

    def test_new_server_generates_one_liner_and_all_otel_languages(self):
        res = onboarding.create_onboarding(
            self.db,
            ADMIN_ACTOR,
            {
                "service_name": "billing-api",
                "env": "prod",
                "node_mode": "new",
                "log_paths": ["/data/app/billing/logs/"],
                "log_preset": "python-traceback",
                "trace_enabled": True,
                "trace_lang": "python",
            },
            request_host="127.0.0.1:18090",
        )
        self.assertIsNotNone(res["new_node_setup"])
        self.assertIn("OBSHUB_COLLECTOR_TOKEN=", res["new_node_setup"]["command"])
        self.assertIn("http://127.0.0.1:18090/rd/collectors/agent-sync.py", res["new_node_setup"]["command"])
        self.assertIn("OTEL_SERVICE_NAME=billing-api", res["otel_snippet"]["command"])
        self.assertIn("deployment.environment=prod", res["otel_snippet"]["command"])
        # Trailing slash auto-normalized to *.log
        self.assertEqual(res["record"]["log_paths"], ["/data/app/billing/logs/*.log"])

        for lang in ("java", "python", "go", "nodejs", "nginx", "docker-compose"):
            snip = onboarding.render_otel_snippet("billing-api", "prod", lang, request_host="127.0.0.1:18090")
            self.assertIn("billing-api", snip["command"])
        nginx_snip = onboarding.render_otel_snippet("edge-gw", "prod", "nginx", request_host="127.0.0.1:18090")
        self.assertIn("ngx_otel_module.so", nginx_snip["command"])
        self.assertIn("otel_service_name edge-gw;", nginx_snip["command"])

    def test_verify_onboarding_never_fakes_success_and_detects_real_data(self):
        res = onboarding.create_onboarding(
            self.db,
            ADMIN_ACTOR,
            {
                "service_name": "order-service",
                "env": "test",
                "node_mode": "online",
                "hosts": ["app-node-01"],
                "log_paths": ["/data/app/order/logs/*.log"],
                "log_preset": "springboot",
                "trace_enabled": True,
                "trace_lang": "java",
            },
        )
        rec_id = res["id"]
        store_id = res["store"]["store_id"]

        # 1. Before any data arrives: must stay waiting with troubleshooting hints
        v0 = onboarding.verify_onboarding(
            self.db,
            ADMIN_ACTOR,
            rec_id,
            vm_query_fn=lambda q: [],
            jaeger_probe_fn=lambda svc, mins: (False, 0),
        )
        self.assertEqual(v0["status"], "waiting")
        self.assertFalse(v0["log"]["ready"])
        self.assertFalse(v0["trace"]["ready"])
        self.assertTrue(v0["dispatch"]["ready"])
        self.assertGreater(v0["checked_at"], 0)
        self.assertTrue(len(v0["troubleshooting"]) >= 2)

        # 2. Insert a real log event within last 5 minutes -> partial (log ready, trace waiting)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.execute(
            "INSERT INTO rdlog_events(store_id, ts, level, message, trace_id, fields_json, bytes) VALUES(?,?,?,?,?,?,?)",
            (store_id, now_iso, "INFO", "order started", "", json.dumps({"env": "test"}), 20),
        )
        v1 = onboarding.verify_onboarding(
            self.db,
            ADMIN_ACTOR,
            rec_id,
            vm_query_fn=lambda q: [],
            jaeger_probe_fn=lambda svc, mins: (False, 0),
        )
        self.assertEqual(v1["status"], "partial")
        self.assertTrue(v1["log"]["ready"])
        self.assertEqual(v1["log"]["count_5m"], 1)
        self.assertFalse(v1["trace"]["ready"])

        # 3. Real trace spanmetrics arrive in VM -> ready!
        v2 = onboarding.verify_onboarding(
            self.db,
            ADMIN_ACTOR,
            rec_id,
            vm_query_fn=lambda q: [{"metric": {"service_name": "order-service"}, "value": [1, "3"]}],
            jaeger_probe_fn=lambda svc, mins: (False, 0),
        )
        self.assertEqual(v2["status"], "ready")
        self.assertTrue(v2["log"]["ready"])
        self.assertTrue(v2["trace"]["ready"])
        self.assertEqual(v2["troubleshooting"], [])
        self.assertIn(f"store_id={store_id}", v2["log"]["link"])
        self.assertIn("service=order-service", v2["trace"]["link"])
        self.assertFalse(v2["log"]["idle"])

        # 4. Quiet window later (no logs/traces in last 5m): must stay sticky 'ready' with idle=True instead of regressing to waiting
        self.db.execute("DELETE FROM rdlog_events WHERE store_id=?", (store_id,))
        v3 = onboarding.verify_onboarding(
            self.db,
            ADMIN_ACTOR,
            rec_id,
            vm_query_fn=lambda q: [],
            jaeger_probe_fn=lambda svc, mins: (False, 0),
        )
        self.assertEqual(v3["status"], "ready")
        self.assertTrue(v3["log"]["ready"])
        self.assertTrue(v3["log"]["idle"])
        self.assertFalse(v3["log"]["active_5m"])
        self.assertTrue(v3["trace"]["ready"])
        self.assertTrue(v3["trace"]["idle"])
        self.assertEqual(v3["troubleshooting"], [])

    def test_readonly_actor_blocked_and_mysql_ddl_compatible(self):
        with self.assertRaises(logdata.Problem) as ctx:
            onboarding.create_onboarding(
                self.db,
                READONLY_ACTOR,
                {
                    "service_name": "order-service",
                    "env": "test",
                    "node_mode": "online",
                    "hosts": ["app-node-01"],
                    "log_paths": ["/data/app/order/logs/*.log"],
                },
            )
        self.assertEqual(ctx.exception.status, 403)
        self.assertIn("CREATE TABLE IF NOT EXISTS rd_onboarding_records", onboarding.MYSQL_SCHEMA)
        self.assertNotIn("TEXT NOT NULL DEFAULT", onboarding.MYSQL_SCHEMA)

    def test_reuse_existing_shared_store_precision_probe_rename_and_env_blueprint(self):
        import store_blueprint

        # 1. Bootstrap standard stores with env prefix 'test' -> test-app-core .. test-infra-syslog + global sec-audit
        boot = store_blueprint.ensure_default_stores(self.db, ADMIN_ACTOR, env="test")
        created_names = [x["name"] for x in boot["created"]]
        self.assertIn("test-edge-gateway", created_names)
        self.assertIn("test-app-core", created_names)
        self.assertIn("sec-audit", created_names)
        self.assertNotIn("test-sec-audit", created_names)

        # 2. Custom env 'uat' bootstrap creates uat-* stores and skips shared sec-audit
        boot_uat = store_blueprint.ensure_default_stores(self.db, ADMIN_ACTOR, env="uat")
        uat_names = [x["name"] for x in boot_uat["created"]]
        self.assertIn("uat-edge-gateway", uat_names)
        self.assertIn("sec-audit", boot_uat["skipped"])

        # 3. Recommend existing store for (test, nginx-access) -> test-edge-gateway
        meta = onboarding.get_meta(self.db, ADMIN_ACTOR)
        rec_sid = onboarding.recommend_store_id(meta["stores"], "test", "nginx-access")
        gw_store = next(s for s in meta["stores"] if s["name"] == "test-edge-gateway")
        self.assertEqual(rec_sid, gw_store["id"])

        # 4. Onboard nginx-test reusing test-edge-gateway (zero new store created, auto-binds collector key for unused store!)
        self.assertIsNone(self.db.execute("SELECT api_key FROM collector_store_keys WHERE store_id=?", (gw_store["id"],)).fetchone())
        res = onboarding.create_onboarding(
            self.db,
            ADMIN_ACTOR,
            {
                "service_name": "nginx-test",
                "env": "test",
                "store_mode": "existing",
                "store_id": gw_store["id"],
                "node_mode": "online",
                "hosts": ["app-node-01"],
                "log_paths": ["/var/log/nginx/error.log"],
                "log_preset": "nginx-access",
                "trace_enabled": False,
            },
        )
        self.assertFalse(res["store"]["created"])
        self.assertTrue(res["store"]["reused"])
        self.assertTrue(res["store"]["key_bound"])
        self.assertTrue(res["store"]["key_auto_bound"])
        self.assertIsNotNone(self.db.execute("SELECT api_key FROM collector_store_keys WHERE store_id=?", (gw_store["id"],)).fetchone())
        self.assertEqual(res["store"]["store_name"], "test-edge-gateway")
        self.assertIn("service_name", res["log_link"])

        # 5. Another service writes into shared test-edge-gateway -> nginx-test must STILL be waiting!
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.execute(
            "INSERT INTO rdlog_events(store_id, ts, level, message, trace_id, fields_json, bytes) VALUES(?,?,?,?,?,?,?)",
            (gw_store["id"], now_iso, "INFO", "other svc log", "", json.dumps({"env": "test", "service_name": "other-gw"}), 20),
        )
        v_other = onboarding.verify_onboarding(self.db, ADMIN_ACTOR, res["id"])
        self.assertEqual(v_other["status"], "waiting")
        self.assertFalse(v_other["log"]["ready"])

        # 6. Now nginx-test itself writes into test-edge-gateway -> flips to ready!
        self.db.execute(
            "INSERT INTO rdlog_events(store_id, ts, level, message, trace_id, fields_json, bytes) VALUES(?,?,?,?,?,?,?)",
            (gw_store["id"], now_iso, "ERROR", "nginx error", "", json.dumps({"env": "test", "service_name": "nginx-test"}), 20),
        )
        v_real = onboarding.verify_onboarding(self.db, ADMIN_ACTOR, res["id"])
        self.assertEqual(v_real["status"], "ready")
        self.assertTrue(v_real["log"]["ready"])

        # 7. Controlled store rename updates rdlog_stores and cascades rd_onboarding_records.store_name
        renamed = logdata.rename_store(self.db, ADMIN_ACTOR, gw_store["id"], "test-gateway-v2")
        self.assertEqual(renamed["name"], "test-gateway-v2")
        rec_after = self.db.execute("SELECT store_name FROM rd_onboarding_records WHERE id=?", (res["id"],)).fetchone()
        self.assertEqual(rec_after["store_name"], "test-gateway-v2")


if __name__ == "__main__":
    unittest.main()

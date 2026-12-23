import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT_DIR / "engine"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ENGINE_DIR))

try:
    import pymysql  # noqa: F401
    import sqlglot  # noqa: F401
except ImportError:
    if "mysql_db" not in sys.modules:
        _m = types.ModuleType("mysql_db")
        _m.Error = sqlite3.Error
        _m.IntegrityError = sqlite3.IntegrityError
        _m.OperationalError = sqlite3.OperationalError
        _m.DatabaseError = sqlite3.DatabaseError
        sys.modules["mysql_db"] = _m

import ai_alert_diagnoser  # noqa: E402
import alert_wizard  # noqa: E402
import app as log_app  # noqa: E402
import collector_hub  # noqa: E402
import logdata  # noqa: E402
import onboarding  # noqa: E402
import self_healing  # noqa: E402
from n9e_bridge.auth import sign_headers  # noqa: E402


ADMIN_ACTOR = {"id": 1, "username": "root", "role": "admin", "scope": "all", "busi_group_ids": [1]}
READONLY_ACTOR = {"id": 2, "username": "viewer", "role": "member", "scope": "busi_group", "busi_group_ids": [1]}
SECRET = "test-obshub-heal-secret"


class TestGraduatedSelfHealing(unittest.TestCase):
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
            + ai_alert_diagnoser.SCHEMA
            + self_healing.SCHEMA
        )

    def tearDown(self):
        self.db.close()

    def test_whitelist_validation_blocks_arbitrary_shell_traversal_stateful_db_and_l2_ratelimit(self):
        # 1. Valid params for all 4 whitelisted playbooks
        p1 = self_healing.validate_playbook_params("disk_safe_cleanup", "L2", {"host": "node-01", "target_dir": "/data/app/logs", "retain_days": 7})
        self.assertEqual(p1["target_dir"], "/data/app/logs")
        p2 = self_healing.validate_playbook_params("container_forensic_restart", "L2", {"host": "node-01", "container_name": "order-service"})
        self.assertEqual(p2["tail_lines"], 300)
        p3 = self_healing.validate_playbook_params("collector_self_recover", "L2", {"host": "node-01", "agent_service": "vector"})
        self.assertEqual(p3["agent_service"], "vector")
        p4 = self_healing.validate_playbook_params("gateway_ip_rate_limit", "L3", {"source_ip": "203.0.113.10", "rate_rps": 30, "ttl_minutes": 30})
        self.assertEqual(p4["source_ip"], "203.0.113.10")

        # 2. Reject unknown playbook
        with self.assertRaises(logdata.Problem):
            self_healing.validate_playbook_params("arbitrary_exec", "L2", {"host": "node-01"})

        # 3. Reject freeform shell/cmd/script keys
        with self.assertRaises(logdata.Problem):
            self_healing.validate_playbook_params("disk_safe_cleanup", "L2", {"host": "node-01", "cmd": "rm -rf /"})

        # 4. Reject shell injection & path traversal & sensitive dirs
        for bad_dir in ("/data/logs; rm -rf /", "/data/../../etc/passwd", "/etc/nginx", "/root/.ssh", "/"):
            with self.assertRaises(logdata.Problem):
                self_healing.validate_playbook_params("disk_safe_cleanup", "L2", {"host": "node-01", "target_dir": bad_dir})

        # 5. Reject stateful DB containers on L2 auto-restart
        for db_cname in ("obshub-mysql", "redis-master", "prod-postgres-01", "kafka-broker-1"):
            with self.assertRaises(logdata.Problem):
                self_healing.validate_playbook_params("container_forensic_restart", "L2", {"host": "node-01", "container_name": db_cname})

        # 6. Reject gateway_ip_rate_limit on L2 (must be L3)
        with self.assertRaises(logdata.Problem):
            self_healing.validate_playbook_params("gateway_ip_rate_limit", "L2", {"source_ip": "203.0.113.10"})

    def test_forensics_first_order_abort_on_forensics_failure_and_cooldown_lock(self):
        saved = self_healing.save_policy(
            self.db,
            ADMIN_ACTOR,
            {
                "rule_id": 501,
                "target_type": "service",
                "target_name": "order-service",
                "level": "L2",
                "playbook_id": "container_forensic_restart",
                "params": {"host": "app-node-01", "container_name": "order-service", "tail_lines": 300},
                "cooldown_sec": 900,
                "require_forensics": True,
            },
        )
        pid = saved["policy"]["id"]

        # Case A: Forensics fails -> MUST abort before restart!
        exec_calls = []
        res_fail = self_healing.trigger_self_healing(
            self.db,
            {"policy_id": pid, "rule_name": "order-service 健康检查失败"},
            actor=ADMIN_ACTOR,
            forensics_fn=lambda db, p, prm, ctx: {"ok": False, "error": "docker daemon unreachable"},
            executor_fn=lambda p, prm, spec, ctx: exec_calls.append("executed") or {"ok": True},
        )
        self.assertEqual(res_fail["execution"]["status"], "FORENSICS_FAILED")
        self.assertEqual(len(exec_calls), 0)

        # Case B: Forensics succeeds -> strictly runs BEFORE executor, redacts secrets, verifies recovery -> HEALED
        call_order = []

        def ok_forensics(db, p, prm, ctx):
            call_order.append("forensics")
            return {
                "ok": True,
                "tail_logs": "ERROR timeout Authorization: Bearer secretForensicsTok123 password=dbpass",
                "container_inspect": {"OOMKilled": True, "ExitCode": 137},
            }

        def ok_exec(p, prm, spec, ctx):
            call_order.append("execute")
            return {"ok": True, "mode": "test_mock", "steps": spec["audited_steps"]}

        def ok_verify(p, prm, ctx):
            call_order.append("verify")
            return {"recovered": True, "metric": "trace_error_rate_pct", "value": 0.2, "detail": "错误率已回落至 0.2%"}

        res_ok = self_healing.trigger_self_healing(
            self.db,
            {"policy_id": pid, "rule_name": "order-service 健康检查失败"},
            actor=ADMIN_ACTOR,
            forensics_fn=ok_forensics,
            executor_fn=ok_exec,
            verifier_fn=ok_verify,
            cluster_probe_fn=lambda db, s, n, c: {"total_instances": 5, "unhealthy_instances": 1},
        )
        ex = res_ok["execution"]
        self.assertEqual(ex["status"], "HEALED")
        self.assertEqual(call_order, ["forensics", "execute", "verify"])
        # Forensics secrets MUST be redacted before persistence
        raw_forensics = json.dumps(ex["forensics"], ensure_ascii=False)
        self.assertNotIn("secretForensicsTok123", raw_forensics)
        self.assertNotIn("dbpass", raw_forensics)
        self.assertIn("[REDACTED]", raw_forensics)

        # Case C: Repeat trigger within 15m cooldown -> COOLDOWN_SKIPPED, zero execution
        res_cd = self_healing.trigger_self_healing(
            self.db,
            {"policy_id": pid, "rule_name": "order-service 健康检查失败"},
            actor=ADMIN_ACTOR,
            forensics_fn=ok_forensics,
            executor_fn=ok_exec,
            verifier_fn=ok_verify,
            cluster_probe_fn=lambda db, s, n, c: {"total_instances": 5, "unhealthy_instances": 1},
        )
        self.assertEqual(res_cd["execution"]["status"], "COOLDOWN_SKIPPED")
        self.assertEqual(call_order, ["forensics", "execute", "verify"])  # No second execution!

    def test_blast_radius_circuit_breaker_and_unresolved_escalation(self):
        saved = self_healing.save_policy(
            self.db,
            ADMIN_ACTOR,
            {
                "rule_id": 601,
                "target_type": "service",
                "target_name": "pay-node-01",
                "service_name": "payment-service",
                "level": "L2",
                "playbook_id": "container_forensic_restart",
                "params": {"host": "node-01", "container_name": "pay-node-01"},
                "blast_radius_pct": 30.0,
            },
        )
        pid = saved["policy"]["id"]

        # 2 of 5 instances abnormal = 40% >= 30% -> MUST trip CIRCUIT_BROKEN!
        exec_calls = []
        res_cb = self_healing.trigger_self_healing(
            self.db,
            {
                "policy_id": pid,
                "cluster_status": {"total_instances": 5, "unhealthy_instances": 2},
            },
            actor=ADMIN_ACTOR,
            executor_fn=lambda *a: exec_calls.append(1) or {"ok": True},
        )
        self.assertEqual(res_cb["execution"]["status"], "CIRCUIT_BROKEN")
        self.assertIn("爆炸半径熔断", res_cb["execution"]["guard_reason"])
        self.assertEqual(len(exec_calls), 0)

        # 1 of 5 abnormal = 20% < 30%, executes, but verifier reports still abnormal -> UNRESOLVED
        res_unres = self_healing.trigger_self_healing(
            self.db,
            {
                "policy_id": pid,
                "cluster_status": {"total_instances": 5, "unhealthy_instances": 1},
            },
            actor=ADMIN_ACTOR,
            forensics_fn=lambda *a: {"ok": True, "summary": "captured"},
            executor_fn=lambda *a: {"ok": True},
            verifier_fn=lambda *a: {"recovered": False, "detail": "错误率仍为 18%，未恢复"},
        )
        self.assertEqual(res_unres["execution"]["status"], "UNRESOLVED")
        self.assertIn("未恢复", res_unres["execution"]["guard_reason"])

    def test_l3_approval_workflow_rbac_and_mysql_ddl(self):
        # Readonly user cannot create policy
        with self.assertRaises(logdata.Problem) as ctx:
            self_healing.save_policy(
                self.db,
                READONLY_ACTOR,
                {"target_name": "api-gw", "level": "L3", "playbook_id": "gateway_ip_rate_limit", "params": {"source_ip": "198.51.100.7"}},
            )
        self.assertEqual(ctx.exception.status, 403)

        saved = self_healing.save_policy(
            self.db,
            ADMIN_ACTOR,
            {
                "rule_id": 701,
                "target_name": "api-gw",
                "level": "L3",
                "playbook_id": "gateway_ip_rate_limit",
                "params": {"source_ip": "198.51.100.7", "rate_rps": 15, "ttl_minutes": 30},
            },
        )
        pid = saved["policy"]["id"]

        # Trigger L3 -> PENDING_APPROVAL, ZERO execution
        exec_calls = []
        trig = self_healing.trigger_self_healing(
            self.db,
            {"policy_id": pid, "rule_name": "异常 IP 5xx 洪峰"},
            executor_fn=lambda *a: exec_calls.append(1) or {"ok": True},
        )
        ex = trig["execution"]
        self.assertEqual(ex["status"], "PENDING_APPROVAL")
        self.assertTrue(len(ex["approval_token"]) >= 16)
        self.assertEqual(len(exec_calls), 0)

        # Readonly user cannot approve or reject
        with self.assertRaises(logdata.Problem) as ctx2:
            self_healing.approve_execution(self.db, READONLY_ACTOR, ex["id"])
        self.assertEqual(ctx2.exception.status, 403)

        # Admin approves -> executes with forensics & records audit trail
        approved = self_healing.approve_execution(
            self.db,
            ADMIN_ACTOR,
            ex["id"],
            operator_ip="10.0.0.99",
            forensics_fn=lambda *a: {"ok": True, "summary": "ip snapshot"},
            executor_fn=lambda *a: exec_calls.append("approved_exec") or {"ok": True, "applied": True},
            verifier_fn=lambda *a: {"recovered": True, "detail": "5xx 洪峰已回落"},
        )
        self.assertEqual(approved["execution"]["status"], "HEALED")
        self.assertEqual(approved["execution"]["approved_by"], "root")
        self.assertEqual(approved["execution"]["operator_ip"], "10.0.0.99")
        self.assertEqual(exec_calls, ["approved_exec"])

        # Re-approving completed task returns 409
        with self.assertRaises(logdata.Problem) as ctx3:
            self_healing.approve_execution(self.db, ADMIN_ACTOR, ex["id"])
        self.assertEqual(ctx3.exception.status, 409)

        # MySQL DDL strict check
        self.assertEqual(len(self_healing.MYSQL_SCHEMAS), 2)
        for ddl in self_healing.MYSQL_SCHEMAS:
            self.assertNotIn("TEXT NOT NULL DEFAULT", ddl)
            self.assertIn("CREATE TABLE IF NOT EXISTS", ddl)


class TestSelfHealingHttpEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_state_dir = log_app.STATE_DIR
        cls._orig_secret = os.environ.get("N9E_BRIDGE_SECRET")
        cls._orig_roles = os.environ.pop("RD_ROLES_CONFIG", None)
        os.environ["N9E_BRIDGE_SECRET"] = SECRET
        log_app.STATE_DIR = Path(cls._tmpdir.name)
        log_app.init_db()

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), log_app.SlimHandler)
        cls.server.role = "admin"
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        log_app.STATE_DIR = cls._orig_state_dir
        if cls._orig_secret is None:
            os.environ.pop("N9E_BRIDGE_SECRET", None)
        else:
            os.environ["N9E_BRIDGE_SECRET"] = cls._orig_secret
        if cls._orig_roles is not None:
            os.environ["RD_ROLES_CONFIG"] = cls._orig_roles
        cls._tmpdir.cleanup()

    def _req(self, method: str, path: str, body=None, *, auth: bool = True, is_admin: bool = True):
        headers = sign_headers(1 if is_admin else 2, "root" if is_admin else "viewer", is_admin, [1], SECRET) if auth else {}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                ct = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(raw) if "application/json" in ct else raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, raw

    def test_full_http_view_policy_webhook_bridge_and_l3_approval(self):
        # 1. Serve /view/self-healing HTML
        st, html = self._req("GET", "/view/self-healing")
        self.assertEqual(st, 200)
        self.assertIn("自愈战报与现场留证中心", html)

        # 2. Readonly user rejected on policy save (403)
        st_ro, _ = self._req(
            "POST",
            "/rd/heal/playbooks",
            {"target_name": "edge-gw", "level": "L3", "playbook_id": "gateway_ip_rate_limit", "params": {"source_ip": "203.0.113.55"}},
            is_admin=False,
        )
        self.assertEqual(st_ro, 403)

        # 3. Admin creates L3 policy
        st_cr, cr = self._req(
            "POST",
            "/rd/heal/playbooks",
            {
                "rule_id": 8801,
                "target_name": "edge-gw",
                "level": "L3",
                "playbook_id": "gateway_ip_rate_limit",
                "params": {"source_ip": "203.0.113.55", "rate_rps": 20, "ttl_minutes": 30},
            },
        )
        self.assertEqual(st_cr, 200)
        self.assertEqual(cr["policy"]["level"], "L3")

        # 4. Firing alert webhook bridges automatically into self-healing L3 PENDING_APPROVAL
        st_wh, wh = self._req(
            "POST",
            "/rd/ai/alert-webhook",
            {
                "rule_id": 8801,
                "rule_name": "edge-gw 5xx 洪峰告警",
                "severity": 1,
                "tags_map": {"service_name": "edge-gw"},
            },
            auth=False,
        )
        self.assertEqual(st_wh, 200)
        self.assertTrue(wh["self_healing"]["matched"])
        ex_id = wh["self_healing"]["execution"]["id"]
        self.assertEqual(wh["self_healing"]["execution"]["status"], "PENDING_APPROVAL")

        # 5. Readonly user can view execution & meta (200) but cannot approve (403)
        st_ex, ex_det = self._req("GET", f"/rd/heal/executions/{ex_id}", is_admin=False)
        self.assertEqual(st_ex, 200)
        self.assertEqual(ex_det["diagnosis_id"], wh["id"])

        st_app_ro, _ = self._req("POST", f"/rd/heal/executions/{ex_id}/approve", {}, is_admin=False)
        self.assertEqual(st_app_ro, 403)

        # 6. Admin approves -> HEALED
        st_app, app_res = self._req("POST", f"/rd/heal/executions/{ex_id}/approve", {}, is_admin=True)
        self.assertEqual(st_app, 200)
        self.assertEqual(app_res["execution"]["status"], "HEALED")
        self.assertEqual(app_res["execution"]["approved_by"], "root")

        # 7. Prometheus self-observability metrics
        st_m, met = self._req("GET", "/rd/heal/metrics", is_admin=False)
        self.assertEqual(st_m, 200)
        self.assertIn("obshub_heal_executions_total", met)
        self.assertIn("obshub_heal_blocked_total", met)


if __name__ == "__main__":
    unittest.main()

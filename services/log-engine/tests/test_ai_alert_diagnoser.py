import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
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
from n9e_bridge.auth import sign_headers  # noqa: E402


ADMIN_ACTOR = {"id": 1, "username": "root", "role": "admin", "scope": "all", "busi_group_ids": [1]}
SECRET = "test-obshub-ai-diag-secret"


class TestAiAlertDiagnoser(unittest.TestCase):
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
        )
        # Clear AI env overrides so tests control LLM availability deterministically
        self._saved_env = {}
        for k in (
            "OBSHUB_AI_API_URL", "OBSHUB_AI_API_KEY", "OBSHUB_AI_MODEL", "OBSHUB_AI_API_TYPE",
            "OBSHUB_AI_FEISHU_WEBHOOK", "OBSHUB_AI_DINGTALK_WEBHOOK",
            "RD_OPENAI_BASE_URL", "RD_OPENAI_KEY_FILE",
            "RD_DEEPSEEK_BASE_URL", "RD_DEEPSEEK_KEY_FILE",
            "RD_QWEN_BASE_URL", "RD_QWEN_KEY_FILE",
        ):
            self._saved_env[k] = os.environ.pop(k, None)

        # Create order-service store and seed ERROR logs in [T - 3m, T + 1m]
        st = logdata.create_store(self.db, {"name": "order-service-prod"}, ADMIN_ACTOR)
        self.store_id = st["id"]
        self.api_key = st["api_key"]
        self.trigger_ts = int(time.time())

    def tearDown(self):
        self.db.close()
        for k, v in self._saved_env.items():
            if v is not None:
                os.environ[k] = v

    def _seed_logs(self, messages: list[tuple[str, str, str]]):
        events = []
        for idx, (lvl, msg, tid) in enumerate(messages):
            ts_str = datetime.fromtimestamp(self.trigger_ts - 30 + idx, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            events.append({
                "ts": ts_str,
                "level": lvl,
                "message": msg,
                "trace_id": tid,
                "fields": {"service_name": "order-service", "env": "prod", "host": "app-node-01"},
            })
        logdata.ingest_batch(self.db, self.store_id, events, api_key=self.api_key)
        self.db.commit()

    def _sample_jaeger_traces(self, svc, start_s, end_s, limit):
        return [
            {
                "traceID": "abcdef1234567890abcdef1234567890",
                "processes": {"p1": {"serviceName": svc}},
                "spans": [
                    {
                        "processID": "p1",
                        "operationName": "POST /api/orders/checkout",
                        "startTime": (self.trigger_ts - 15) * 1_000_000,
                        "duration": 1_850_000,
                        "tags": [
                            {"key": "http.status_code", "value": 500},
                            {"key": "error", "value": True},
                            {"key": "otel.status_description", "value": "DB lock wait timeout user_token=Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123def456"},
                        ],
                    }
                ],
            }
        ]

    def _sample_vm_metrics(self, promql, start_s, end_s, step):
        self.assertEqual(start_s, self.trigger_ts - 180)
        self.assertEqual(end_s, self.trigger_ts + 60)
        if "STATUS_CODE_ERROR" in promql:
            return [{"metric": {}, "values": [[start_s, "1.2"], [end_s, "14.8"]]}]
        if "duration_milliseconds_bucket" in promql:
            return [{"metric": {}, "values": [[start_s, "120"], [end_s, "1640"]]}]
        return [{"metric": {}, "values": [[start_s, "45"], [end_s, "62"]]}]

    def test_redaction_covers_tokens_passwords_aksk_dsn_jwt_and_mobile(self):
        secret_log = (
            "Auth failed Authorization: Bearer superSecretToken999 "
            "password=MyPass!2026 ak=LTAI5tAbCdEfGhIjKlMnOp "
            "aws=AKIAIOSFODNN7EXAMPLE openai=sk-proj-1234567890abcdef123456 "
            "dsn=mysql://admin:DbSecret987@10.0.0.8:3306/orders "
            "jwt=eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyIjoicm9vdCJ9.sig1234567890 "
            "phone=13812345678"
        )
        redacted, cnt = ai_alert_diagnoser.redact_sensitive_text(secret_log)
        self.assertGreaterEqual(cnt, 7)
        for leak in (
            "superSecretToken999",
            "MyPass!2026",
            "LTAI5tAbCdEfGhIjKlMnOp",
            "AKIAIOSFODNN7EXAMPLE",
            "sk-proj-1234567890abcdef123456",
            "DbSecret987",
            "eyJhbGciOiJIUzI1NiJ9",
            "13812345678",
        ):
            self.assertNotIn(leak, redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_multidimensional_llm_diagnosis_redaction_and_webhook_push(self):
        self._seed_logs([
            ("ERROR", "MySQL lock wait timeout on order_id=1001 Authorization: Bearer topSecretJwt111 password=PassWord#1 phone=13987654321", "abcdef1234567890abcdef1234567890"),
            ("ERROR", "MySQL lock wait timeout on order_id=1002 Authorization: Bearer topSecretJwt222 password=PassWord#2 phone=13987654322", "abcdef1234567890abcdef1234567890"),
            ("WARN", "HikariPool connection wait 920ms ak=LTAI5tAbCdEfGhIjKlMnOp", ""),
        ])

        captured_prompts: list[str] = []
        captured_webhooks: list[tuple[str, dict]] = []

        def fake_n9e_llm(_auth):
            return [{
                "id": 1,
                "name": "deepseek-prod",
                "api_type": "openai",
                "api_url": "https://api.deepseek.com/v1",
                "api_key": "real-key-in-mock",
                "model": "deepseek-chat",
                "enabled": True,
                "is_default": True,
            }]

        def fake_llm(cfg, prompt, timeout_sec):
            captured_prompts.append(prompt)
            self.assertEqual(cfg["source"], "n9e_obshub_ai")
            self.assertEqual(cfg["model"], "deepseek-chat")
            return json.dumps({
                "summary": "order-service 下单接口因 MySQL 锁等待导致 5xx 错误率飙升至 14.8%",
                "probable_causes": [
                    {
                        "title": "MySQL 行锁等待超时引发接口 500",
                        "confidence": "high",
                        "detail": "窗口内连续出现 2 次 lock wait timeout，且对应 Trace 耗时 1850ms 报错。",
                        "evidence": "Trace abcdef1234567890 + ERROR×2",
                    }
                ],
                "recommended_actions": [
                    "检查 MySQL INNODB_TRX 与锁等待 SQL",
                    "核查 HikariPool 连接池水位与慢事务",
                ],
            }, ensure_ascii=False)

        def fake_wh_post(url, body, timeout):
            captured_webhooks.append((url, body))
            return True, 200, "ok"

        res = ai_alert_diagnoser.diagnose_alert(
            self.db,
            {
                "rule_id": 42,
                "rule_name": "order-service 接口 5xx 错误率 > 5%",
                "severity": 1,
                "trigger_time": self.trigger_ts,
                "trigger_value": "14.8%",
                "tags_map": {"service_name": "order-service", "deployment_environment": "prod"},
                "notify_webhooks": [
                    {"kind": "feishu", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/test-1", "secret": "fs-sec"},
                    {"kind": "dingtalk", "url": "https://oapi.dingtalk.com/robot/send?access_token=abc", "secret": "dt-sec"},
                ],
            },
            request_host="obshub.local:18090",
            vm_query_window_fn=self._sample_vm_metrics,
            jaeger_fetch_fn=self._sample_jaeger_traces,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
            webhook_post_fn=fake_wh_post,
        )

        # 1. Verify LLM diagnosis result & evidence correlation
        self.assertEqual(res["status"], "llm_ok")
        self.assertTrue(res["llm_used"])
        self.assertEqual(res["llm_model"], "deepseek-chat")
        self.assertGreater(res["redaction_count"], 0)
        self.assertEqual(len(res["evidence"]["logs"]["top_errors"]), 2)  # 2 similar ERRORs deduplicated into 1 + 1 WARN
        self.assertEqual(res["evidence"]["logs"]["top_errors"][0]["count"], 2)
        self.assertEqual(len(res["evidence"]["traces"]["top_traces"]), 1)
        self.assertIn("/view/search", res["evidence_links"]["log_path"])
        self.assertIn("/trace-console?traceId=abcdef1234567890", res["evidence_links"]["trace_samples"][0]["path"])

        # 2. Verify ZERO secrets leaked in outbound LLM prompt, persisted result, or pushed webhooks
        self.assertEqual(len(captured_prompts), 1)
        all_outbound = captured_prompts[0] + json.dumps(res, ensure_ascii=False) + json.dumps(captured_webhooks, ensure_ascii=False)
        for leak in ("topSecretJwt111", "topSecretJwt222", "PassWord#1", "PassWord#2", "13987654321", "LTAI5tAbCdEfGhIjKlMnOp", "eyJhbGciOiJIUzI1NiJ9"):
            self.assertNotIn(leak, all_outbound)

        # 3. Verify both Feishu & DingTalk webhooks signed & delivered
        self.assertEqual(len(captured_webhooks), 2)
        self.assertIn("sign", captured_webhooks[0][1])
        self.assertIn("sign=", captured_webhooks[1][0])
        self.assertTrue(all(d["ok"] for d in res["webhook_delivery"]))

        # 4. Verify 5-minute debounce cache suppresses duplicate LLM calls during alert storm
        res_cached = ai_alert_diagnoser.diagnose_alert(
            self.db,
            {
                "rule_id": 42,
                "rule_name": "order-service 接口 5xx 错误率 > 5%",
                "trigger_time": self.trigger_ts + 20,
                "tags_map": {"service_name": "order-service", "deployment_environment": "prod"},
            },
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertTrue(res_cached["cached"])
        self.assertEqual(res_cached["id"], res["id"])
        self.assertEqual(len(captured_prompts), 1)  # LLM NOT called a second time!

    def test_llm_timeout_and_no_llm_graceful_degradation(self):
        self.assertEqual(ai_alert_diagnoser.LLM_HARD_TIMEOUT_SEC, 12.0)
        self._seed_logs([("ERROR", "Connection refused to redis:6379 password=redispass", "")])

        # Case A: Unconfigured LLM -> deterministic 3-signal evidence card
        res_no_llm = ai_alert_diagnoser.diagnose_alert(
            self.db,
            {
                "rule_id": 88,
                "rule_name": "order-service 异常",
                "trigger_time": self.trigger_ts,
                "tags_map": {"service_name": "order-service"},
            },
            vm_query_window_fn=self._sample_vm_metrics,
            jaeger_fetch_fn=self._sample_jaeger_traces,
            n9e_llm_fetch_fn=lambda _: [],
        )
        self.assertEqual(res_no_llm["status"], "degraded_no_llm")
        self.assertFalse(res_no_llm["llm_used"])
        self.assertTrue(len(res_no_llm["probable_causes"]) >= 1)
        self.assertTrue(len(res_no_llm["recommended_actions"]) >= 1)
        self.assertNotIn("redispass", json.dumps(res_no_llm, ensure_ascii=False))

        # Case B: Slow LLM exceeds hard timeout -> fast non-blocking degradation
        def slow_llm(_cfg, _prompt, _timeout):
            time.sleep(1.5)
            return "{}"

        t0 = time.monotonic()
        res_timeout = ai_alert_diagnoser.diagnose_alert(
            self.db,
            {
                "rule_id": 89,
                "rule_name": "order-service 超时演练",
                "trigger_time": self.trigger_ts,
                "tags_map": {"service_name": "order-service"},
            },
            llm_timeout_sec=0.2,
            vm_query_window_fn=self._sample_vm_metrics,
            jaeger_fetch_fn=self._sample_jaeger_traces,
            n9e_llm_fetch_fn=lambda _: [{
                "name": "slow-llm", "api_type": "openai",
                "api_url": "https://example.invalid/v1", "api_key": "k",
                "model": "m", "enabled": True, "is_default": True,
            }],
            llm_call_fn=slow_llm,
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0)
        self.assertEqual(res_timeout["status"], "degraded_timeout")
        self.assertFalse(res_timeout["llm_used"])
        self.assertTrue(res_timeout["summary"])

        # Case C: Alert recovery event skipped cleanly
        res_rec = ai_alert_diagnoser.diagnose_alert(
            self.db,
            {"rule_id": 89, "rule_name": "order-service 超时演练", "is_recovered": True, "tags_map": {"service_name": "order-service"}},
        )
        self.assertTrue(res_rec.get("skipped"))

    def test_deterministic_diagnosis_avoids_oom_substring_false_positive(self):
        alert = {
            "rule_name": "高延迟告警",
            "trigger_value": "520ms",
            "host": "h1",
            "target_name": "im-meeting-prod",
            "target_type": "service",
            "env": "prod",
            "window_start": 0,
            "window_end": 240,
        }
        ev_normal = {
            "metrics": {"items": []},
            "logs": {"total_matched": 3, "top_errors": [{"level": "WARN", "count": 3, "store_name": "prod-ack-im", "sample_message": '{"roomUuid":"375791424","inMemoryOnly":true}'}]},
            "traces": {"top_traces": []},
        }
        diag_normal = ai_alert_diagnoser._build_deterministic_diagnosis(alert, ev_normal, "degraded_error")
        self.assertFalse(any("JVM/进程堆占用" in a for a in diag_normal["recommended_actions"]))

        ev_oom = {
            "metrics": {"items": []},
            "logs": {"total_matched": 1, "top_errors": [{"level": "ERROR", "count": 1, "store_name": "prod-app-core", "sample_message": "Container killed due to OOMKilled"}]},
            "traces": {"top_traces": []},
        }
        diag_oom = ai_alert_diagnoser._build_deterministic_diagnosis(alert, ev_oom, "degraded_error")
        self.assertTrue(any("JVM/进程堆占用" in a for a in diag_oom["recommended_actions"]))

    def test_mysql_ddl_and_alert_wizard_callback_wiring(self):
        self.assertIn("CREATE TABLE IF NOT EXISTS rd_ai_diagnoses", ai_alert_diagnoser.MYSQL_SCHEMA)
        self.assertNotIn("TEXT NOT NULL DEFAULT", ai_alert_diagnoser.MYSQL_SCHEMA)

        compiled = alert_wizard.compile_alert_intent(
            {"intent": "trace_error_rate", "target_name": "order-service", "threshold": 5}
        )
        self.assertTrue(any("/rd/ai/alert-webhook" in cb for cb in compiled["n9e_rule"]["callbacks"]))

        compiled_off = alert_wizard.compile_alert_intent(
            {"intent": "trace_error_rate", "target_name": "order-service", "threshold": 5, "ai_diagnose_enabled": False}
        )
        self.assertEqual(compiled_off["n9e_rule"]["callbacks"], [])


class TestAiDiagnosisHttpEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_state_dir = log_app.STATE_DIR
        cls._orig_secret = os.environ.get("N9E_BRIDGE_SECRET")
        cls._orig_roles = os.environ.pop("RD_ROLES_CONFIG", None)
        cls._orig_wh_tok = os.environ.pop("OBSHUB_AI_WEBHOOK_TOKEN", None)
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
        if cls._orig_wh_tok is not None:
            os.environ["OBSHUB_AI_WEBHOOK_TOKEN"] = cls._orig_wh_tok
        else:
            os.environ.pop("OBSHUB_AI_WEBHOOK_TOKEN", None)
        cls._tmpdir.cleanup()

    def _req(self, method: str, path: str, body=None, *, auth: bool = True, is_admin: bool = True, extra_headers=None):
        headers = {}
        if auth:
            headers = sign_headers(1 if is_admin else 2, "root" if is_admin else "viewer", is_admin, [1], SECRET)
        if extra_headers:
            headers.update(extra_headers)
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

    def test_http_webhook_status_list_detail_and_rbac(self):
        # 1. Internal loopback Nightingale webhook works without user JWT (degrades cleanly without LLM)
        st, wh = self._req(
            "POST",
            "/rd/ai/alert-webhook",
            {
                "rule_id": 701,
                "rule_name": "checkout-api 5xx 告警",
                "severity": 2,
                "trigger_value": "11.2%",
                "tags_map": {"service_name": "checkout-api", "env": "test"},
            },
            auth=False,
        )
        self.assertEqual(st, 200)
        self.assertGreater(wh["id"], 0)
        self.assertEqual(wh["target_name"], "checkout-api")
        self.assertIn(wh["status"], ("degraded_no_llm", "llm_ok", "degraded_error", "degraded_timeout"))

        # 2. Enforce webhook shared token when configured
        os.environ["OBSHUB_AI_WEBHOOK_TOKEN"] = "wh-secret-token"
        try:
            st_deny, _ = self._req("POST", "/rd/ai/alert-webhook", {"rule_name": "x"}, auth=False)
            self.assertEqual(st_deny, 401)
            st_ok, _ = self._req(
                "POST",
                "/rd/ai/alert-webhook",
                {"rule_id": 701, "rule_name": "checkout-api 5xx 告警", "tags_map": {"service_name": "checkout-api", "env": "test"}},
                auth=False,
                extra_headers={"X-ObsHub-Webhook-Token": "wh-secret-token"},
            )
            self.assertEqual(st_ok, 200)
        finally:
            os.environ.pop("OBSHUB_AI_WEBHOOK_TOKEN", None)

        # 3. Readonly user can view diagnoses list, detail & status (per RBAC design)
        st_list, lst = self._req("GET", "/rd/ai/diagnoses", is_admin=False)
        self.assertEqual(st_list, 200)
        self.assertGreaterEqual(len(lst["items"]), 1)

        st_det, det = self._req("GET", f"/rd/ai/diagnoses/{wh['id']}", is_admin=False)
        self.assertEqual(st_det, 200)
        self.assertEqual(det["id"], wh["id"])

        st_stat, stat = self._req("GET", "/rd/ai/status", is_admin=False)
        self.assertEqual(st_stat, 200)
        self.assertEqual(stat["debounce_window_sec"], 300)
        self.assertEqual(stat["hard_timeout_sec"], 12.0)

        st_met, met = self._req("GET", "/rd/ai/metrics", is_admin=False)
        self.assertEqual(st_met, 200)
        self.assertIn("obshub_ai_diagnoses_total", met)


if __name__ == "__main__":
    unittest.main()

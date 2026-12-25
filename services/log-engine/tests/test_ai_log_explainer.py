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
import ai_log_explainer  # noqa: E402
import app as log_app  # noqa: E402
from n9e_bridge.auth import sign_headers  # noqa: E402


ROCKETMQ_LOG_A = (
    "2026-12-24 14:24:41.796 WARN [1] [MQClientFactoryScheduledThread] "
    "[o.a.r.c.i.f.MQClientInstance#?:?] - updateTopicRouteInfoFromNameServer Exception\n"
    "org.apache.rocketmq.client.exception.MQClientException: CODE: 17  DESC: "
    "No topic route info in name server for the topic: office-agent-im-reply-result-dev\n"
    "See https://rocketmq.apache.org/docs/bestPractice/06FAQ for further details.\n"
    "\tat org.apache.rocketmq.client.impl.MQClientAPIImpl.getTopicRouteInfoFromNameServer(MQClientAPIImpl.java:2070)\n"
    "\tat java.base/java.lang.Thread.run(Thread.java:840)"
)

ROCKETMQ_LOG_B = (
    "2026-12-24 14:24:32.252 WARN [1] [RebalanceService] "
    "[o.a.r.c.i.f.MQClientInstance#?:?] - updateTopicRouteInfoFromNameServer Exception\n"
    "org.apache.rocketmq.client.exception.MQClientException: CODE: 17  DESC: "
    "No topic route info in name server for the topic: office-agent-im-reply-result-dev\n"
    "See https://rocketmq.apache.org/docs/bestPractice/06FAQ for further details.\n"
    "\tat org.apache.rocketmq.client.impl.MQClientAPIImpl.getTopicRouteInfoFromNameServer(MQClientAPIImpl.java:2070)\n"
    "\tat org.apache.rocketmq.client.impl.consumer.RebalanceService.run(RebalanceService.java:51)"
)

SECRET = "test-obshub-log-explain-secret"


class TestAiLogExplainer(unittest.TestCase):
    def setUp(self):
        ai_log_explainer.reset_runtime_state()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db_lock = threading.Lock()
        self.db.executescript(ai_alert_diagnoser.SCHEMA + ai_log_explainer.SCHEMA)

    def tearDown(self):
        ai_log_explainer.reset_runtime_state()
        self.db.close()

    def _run_db(self, fn):
        with self.db_lock:
            return fn(self.db)

    def test_fingerprint_merges_same_error_across_threads_and_timestamps(self):
        fp_a = ai_log_explainer.build_log_fingerprint(ROCKETMQ_LOG_A)
        fp_b = ai_log_explainer.build_log_fingerprint(ROCKETMQ_LOG_B)
        self.assertEqual(fp_a, fp_b)

        other = (
            "2026-12-24 14:24:31.164 WARN [Thread-2289] c.e.r.s.ConferenceV2Jobs - failed\n"
            "com.easybiz.rtc.service.ConferenceWebhookConsumer$ProcessingException: meeting not found"
        )
        self.assertNotEqual(fp_a, ai_log_explainer.build_log_fingerprint(other))

    def test_compact_log_keeps_business_frames_and_bounds_size(self):
        frames = [
            f"\tat org.apache.rocketmq.client.impl.Frame{i}.call(Frame{i}.java:{i})"
            for i in range(40)
        ]
        frames.append("\tat com.easybiz.agent.im.WebhookConsumer.onMessage(WebhookConsumer.java:88)")
        big_log = ROCKETMQ_LOG_B + "\n" + "\n".join(frames)
        compact = ai_log_explainer.compact_log_for_llm(big_log, max_chars=900)
        self.assertLessEqual(len(compact), 900)
        self.assertIn("CODE: 17", compact)
        self.assertIn("WebhookConsumer.java:88", compact)

    def test_multilevel_cache_redaction_and_env_mismatch(self):
        calls = []

        def fake_n9e_llm(_auth):
            return [{
                "name": "deepseek-prod",
                "api_type": "openai",
                "api_url": "https://api.example.com/v1",
                "api_key": "sk-dummy",
                "model": "deepseek-chat",
                "enabled": True,
            }]

        def fake_llm(_cfg, prompt, _timeout):
            calls.append(prompt)
            return json.dumps({
                "translation": "RocketMQ NameServer 中找不到 Topic office-agent-im-reply-result-dev 的路由信息（CODE: 17）。",
                "summary": "test 环境服务疑似误配了 dev 后缀的 RocketMQ Topic。",
                "probable_causes": [
                    "测试环境配置串用了 -dev 的 Topic 名称",
                    "测试环境 RocketMQ 未创建该 Topic",
                ],
                "check_steps": [
                    "核对 im-easemob-webhook-test 在 test 环境的配置中心 Topic 配置",
                    "登录 test 环境 RocketMQ 控制台确认 Topic 是否存在",
                ],
            }, ensure_ascii=False)

        payload_a = {
            "mode": "diagnose",
            "message": ROCKETMQ_LOG_A + "\nAuthorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaa.bbb",
            "level": "ERROR",
            "env": "test",
            "service": "im-easemob-webhook-test",
        }
        r1 = ai_log_explainer.explain_log(
            payload_a,
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertEqual(r1["status"], "llm_ok")
        self.assertTrue(r1["llm_used"])
        self.assertFalse(r1["cached"])
        self.assertEqual(r1["cache_layer"], "none")
        self.assertGreaterEqual(r1["redaction_count"], 1)
        self.assertIn("跨环境", r1["env_mismatch_hint"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("eyJhbGci", calls[0])

        # Second call with a different thread & timestamp hits L1 memory cache (0 LLM calls)
        payload_b = {
            "mode": "diagnose",
            "message": ROCKETMQ_LOG_B,
            "level": "ERROR",
            "env": "test",
            "service": "im-easemob-webhook-test",
        }
        r2 = ai_log_explainer.explain_log(
            payload_b,
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertTrue(r2["cached"])
        self.assertEqual(r2["cache_layer"], "memory")
        self.assertEqual(len(calls), 1)

        # Clear L1 memory cache -> hits L2 DB cache (still 0 extra LLM calls)
        ai_log_explainer.reset_runtime_state()
        r3 = ai_log_explainer.explain_log(
            payload_b,
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertTrue(r3["cached"])
        self.assertEqual(r3["cache_layer"], "db")
        self.assertEqual(len(calls), 1)

        # force_refresh bypasses cache
        r4 = ai_log_explainer.explain_log(
            {**payload_b, "force_refresh": True},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertFalse(r4["cached"])
        self.assertEqual(len(calls), 2)

    def test_singleflight_coalesces_concurrent_requests(self):
        call_count = 0
        count_lock = threading.Lock()

        def fake_n9e_llm(_auth):
            return [{
                "name": "llm",
                "api_type": "openai",
                "api_url": "https://api.example.com/v1",
                "api_key": "sk-test",
                "model": "qwen-turbo",
                "enabled": True,
            }]

        def slow_llm(_cfg, _prompt, _timeout):
            nonlocal call_count
            with count_lock:
                call_count += 1
            time.sleep(0.15)
            return json.dumps({
                "translation": "连接超时",
                "summary": "下游响应慢",
                "probable_causes": ["下游慢查询"],
                "check_steps": ["查链路追踪"],
            }, ensure_ascii=False)

        results = []
        errors = []

        def worker():
            try:
                res = ai_log_explainer.explain_log(
                    {"message": "java.net.SocketTimeoutException: Read timed out", "env": "prod", "service": "order-svc"},
                    db_runner=self._run_db,
                    n9e_llm_fetch_fn=fake_n9e_llm,
                    llm_call_fn=slow_llm,
                )
                results.append(res)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 5)
        self.assertEqual(call_count, 1)
        layers = {r["cache_layer"] for r in results}
        self.assertIn("none", layers)
        self.assertTrue(layers.intersection({"inflight", "memory"}))

    def test_rule_fallback_when_no_llm_or_timeout(self):
        res = ai_log_explainer.explain_log(
            {
                "mode": "diagnose",
                "message": ROCKETMQ_LOG_B,
                "level": "ERROR",
                "env": "test",
                "service": "im-easemob-webhook-test",
            },
            db_runner=self._run_db,
            n9e_llm_fetch_fn=lambda _: [],
        )
        self.assertEqual(res["status"], "degraded_no_llm")
        self.assertFalse(res["llm_used"])
        self.assertIn("CODE: 17", res["translation"])
        self.assertIn("跨环境", res["env_mismatch_hint"])
        self.assertGreaterEqual(len(res["probable_causes"]), 2)
        self.assertGreaterEqual(len(res["check_steps"]), 2)

    def test_translate_and_diagnose_are_distinct_for_dingtalk_60121_and_trace_sanitizer(self):
        import logdata as ld

        dingtalk_log = (
            "2026-12-24 15:32:23.850 [ConsumeMessageThread_todo-remind-consumer-group-v2_5] ERROR topsdk - [logApiError,50] - "
            '2026-12-24 15:32:23.850^_^dingtalk^_^dingtalk.oapi.v2.user.getbymobile^_^172.17.124.146^_^Linux^_^4330^_'
            '^https://oapi.dingtalk.com/topapi/v2/user/getbymobile^_^access_token=cbbabc9d07e03e7db494ec9dc6563db2&mobile=14000000651^_'
            '^{"errcode":60121,"errmsg":"找不到该用户","request_id":"16kp69scrvomb"}'
        )
        fake_ev = lambda **_kw: {
            "freq_15m": 42,
            "affected_hosts": 1,
            "context_logs": [{"ts": "2026-12-24T07:32:20Z", "level": "ERROR", "message": "retry"}],
            "related_traces": [],
            "metrics_summary": {},
            "badges": ["近15m同服务告警日志 42 条 / 1 台主机"],
        }
        r_trans = ai_log_explainer.explain_log(
            {"mode": "translate", "message": dingtalk_log, "env": "test", "service": "lms-admin-test"},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=lambda _: [],
            evidence_fn=fake_ev,
        )
        r_diag = ai_log_explainer.explain_log(
            {"mode": "diagnose", "message": dingtalk_log, "env": "test", "service": "lms-admin-test"},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=lambda _: [],
            evidence_fn=fake_ev,
        )
        # Translate mode must NOT collect external evidence or emit SRE long-term fixes
        self.assertEqual(r_trans["evidence_badges"], [])
        self.assertEqual(r_trans["long_term_fixes"], [])
        self.assertGreaterEqual(len(r_trans["key_fields"]), 2)
        self.assertIn("60121", r_trans["translation"])

        # Diagnose mode must classify as business dirty data with concrete fixes & expected impact
        self.assertEqual(r_diag["fault_category"], "业务脏数据")
        self.assertGreaterEqual(len(r_diag["evidence_badges"]), 1)
        self.assertGreaterEqual(len(r_diag["long_term_fixes"]), 2)
        self.assertIn("90%", r_diag["expected_impact"])
        self.assertNotEqual(r_trans["translation"], r_diag["summary"])

        # Verify logdata.clean_event strips invalid placeholder trace_id like 'unavailable'
        _, _, _, cleaned_tid, _, _ = ld.clean_event(
            {"message": "test", "level": "ERROR", "trace_id": "unavailable"},
            {},
            set(),
            "2026-12-24T07:32:23Z",
        )
        self.assertEqual(cleaned_tid, "")

    def test_info_room_uuid_does_not_false_match_oom_and_degraded_error_ttl_is_60s(self):
        rtc_info = (
            '2026-12-25 10:49:47.637 [meeting-listening-scheduled-4] INFO c.e.r.s.i.LocalRtcCaptureRuntime - '
            '[logAudioProbeEvent,552] - [] [RTC-AUDIO-PROBE] {"stage":"SUMMARY","roomUuid":"375791424",'
            '"diagnosticErrorsTotal":0,"outOfOrderArrivalsTotal":0}'
        )
        res_info = ai_log_explainer.explain_log(
            {"mode": "translate", "message": rtc_info, "level": "INFO", "env": "prod", "service": "im-meeting-prod"},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=lambda _: [{"enabled": True, "provider": "openai", "api_url": "https://x.test/v1", "api_key": "sk-t", "model": "m"}],
            llm_call_fn=lambda *_a, **_kw: "not-json-truncated",
        )
        self.assertEqual(res_info["status"], "degraded_error")
        self.assertNotIn("OutOfMemoryError", res_info["translation"])
        self.assertNotIn("内存耗尽", res_info["translation"])

        # Verify degraded_error DB TTL is short (60s)
        row = self._run_db(lambda c: c.execute("SELECT created_at, expires_at FROM rd_ai_log_explains LIMIT 1").fetchone())
        self.assertIsNotNone(row)
        self.assertEqual(row[1] - row[0], 60)

        # Real OutOfMemoryError still matches accurately
        res_oom = ai_log_explainer.explain_log(
            {"mode": "translate", "message": "2026-12-25 10:50:00 ERROR o.s.Boot - java.lang.OutOfMemoryError: Java heap space", "level": "ERROR", "env": "prod", "service": "demo"},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=lambda _: [],
        )
        self.assertIn("OutOfMemoryError", res_oom["translation"])

    def test_http_endpoint_end_to_end(self):
        orig_state = log_app.STATE_DIR
        orig_secret = os.environ.get("OBSHUB_BRIDGE_SECRET")
        orig_roles = os.environ.get("RD_ROLES_CONFIG")
        os.environ["OBSHUB_BRIDGE_SECRET"] = SECRET
        os.environ.pop("RD_ROLES_CONFIG", None)
        with tempfile.TemporaryDirectory() as td:
            log_app.STATE_DIR = Path(td)
            log_app.init_db()
            server = ThreadingHTTPServer(("127.0.0.1", 0), log_app.SlimHandler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                hdrs = {"Content-Type": "application/json", **sign_headers(1, "root", True, [1], SECRET)}
                req = urllib.request.Request(
                    f"{base}/rd/ai/log-explain",
                    data=json.dumps({
                        "mode": "diagnose",
                        "message": ROCKETMQ_LOG_B,
                        "level": "ERROR",
                        "env": "test",
                        "service": "im-easemob-webhook-test",
                    }).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertIn("CODE: 17", data["translation"])
                self.assertIn("跨环境", data["env_mismatch_hint"])

                # Second HTTP call hits memory cache
                req2 = urllib.request.Request(
                    f"{base}/rd/ai/log-explain",
                    data=json.dumps({
                        "mode": "diagnose",
                        "message": ROCKETMQ_LOG_A,
                        "level": "ERROR",
                        "env": "test",
                        "service": "im-easemob-webhook-test",
                    }).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req2, timeout=5) as resp2:
                    data2 = json.loads(resp2.read().decode("utf-8"))
                self.assertTrue(data2["cached"])
                self.assertEqual(data2["cache_layer"], "memory")

                # Missing message returns 400
                req_bad = urllib.request.Request(
                    f"{base}/rd/ai/log-explain",
                    data=json.dumps({"mode": "translate", "message": ""}).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                server.shutdown()
                server.server_close()
                log_app.STATE_DIR = orig_state
                if orig_secret is None:
                    os.environ.pop("OBSHUB_BRIDGE_SECRET", None)
                else:
                    os.environ["OBSHUB_BRIDGE_SECRET"] = orig_secret
                if orig_roles is not None:
                    os.environ["RD_ROLES_CONFIG"] = orig_roles


if __name__ == "__main__":
    unittest.main()

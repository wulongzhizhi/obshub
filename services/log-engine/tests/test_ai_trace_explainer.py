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
import ai_trace_explainer  # noqa: E402
import app as log_app  # noqa: E402
from n9e_bridge.auth import sign_headers  # noqa: E402


SECRET = "test-obshub-trace-explain-secret"


def _make_n_plus_one_trace():
    base_us = 1798100000_000_000
    spans = [
        {
            "traceID": "c974f6a11cf9bfd6d4816c8ff379fd5f",
            "spanID": "root0001",
            "operationName": "UserLearningActivityDailyXxlJob.refresh",
            "references": [],
            "startTime": base_us,
            "duration": 1_200_000,  # 1200ms
            "processID": "p1",
            "tags": [{"key": "span.kind", "value": "internal"}],
        }
    ]
    for i in range(20):
        spans.append({
            "traceID": "c974f6a11cf9bfd6d4816c8ff379fd5f",
            "spanID": f"sql{i:05d}",
            "operationName": "SELECT lms.study_task_stage_user_instance",
            "references": [{"refType": "CHILD_OF", "traceID": "c974f6a11cf9bfd6d4816c8ff379fd5f", "spanID": "root0001"}],
            "startTime": base_us + i * 50_000,
            "duration": 45_000,  # 45ms each -> 900ms total
            "processID": "p1",
            "tags": [
                {"key": "span.kind", "value": "client"},
                {"key": "db.system", "value": "mysql"},
                {"key": "db.statement", "value": f"SELECT user_id FROM study_task_stage_user_instance WHERE id = {i}"},
            ],
        })
    return {"traceID": "c974f6a11cf9bfd6d4816c8ff379fd5f", "processes": {"p1": {"serviceName": "lms-admin-test"}}, "spans": spans}


def _make_external_llm_trace():
    base_us = 1798101000_000_000
    return {
        "traceID": "4067f73088f6b55ad8f69d3c6fd07a88",
        "processes": {"p1": {"serviceName": "easybiz-ayue-test"}},
        "spans": [
            {
                "traceID": "4067f73088f6b55ad8f69d3c6fd07a88",
                "spanID": "r1",
                "operationName": "POST /ayue-api/navigation/resolve",
                "references": [],
                "startTime": base_us,
                "duration": 2_400_000,
                "processID": "p1",
                "tags": [{"key": "span.kind", "value": "server"}],
            },
            {
                "traceID": "4067f73088f6b55ad8f69d3c6fd07a88",
                "spanID": "c1",
                "operationName": "POST",
                "references": [{"refType": "CHILD_OF", "traceID": "4067f73088f6b55ad8f69d3c6fd07a88", "spanID": "r1"}],
                "startTime": base_us + 2_000,
                "duration": 2_390_000,
                "processID": "p1",
                "tags": [
                    {"key": "span.kind", "value": "client"},
                    {"key": "url.full", "value": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions?api_key=sk-secret123456"},
                ],
            },
        ],
    }


class TestAiTraceExplainer(unittest.TestCase):
    def setUp(self):
        ai_trace_explainer.reset_runtime_state()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db_lock = threading.Lock()
        self.db.executescript(ai_alert_diagnoser.SCHEMA + ai_trace_explainer.SCHEMA)

    def tearDown(self):
        ai_trace_explainer.reset_runtime_state()
        self.db.close()

    def _run_db(self, fn):
        with self.db_lock:
            return fn(self.db)

    def test_deterministic_profile_detects_n_plus_one_and_external_bottleneck(self):
        prof_n1, _ = ai_trace_explainer.analyze_trace_profile(_make_n_plus_one_trace())
        self.assertEqual(prof_n1["primary_bottleneck_type"], "N+1 循环查库")
        self.assertEqual(len(prof_n1["n_plus_one_hotspots"]), 1)
        self.assertEqual(prof_n1["n_plus_one_hotspots"][0]["count"], 20)

        prof_ext, _ = ai_trace_explainer.analyze_trace_profile(_make_external_llm_trace())
        self.assertEqual(prof_ext["primary_bottleneck_type"], "外部第三方慢依赖")
        self.assertGreater(prof_ext["attribution"]["external_http_pct"], 95.0)
        # Query string with api_key must be stripped by _normalize_url
        self.assertNotIn("sk-secret", json.dumps(prof_ext))

    def test_llm_explain_multilevel_cache_and_fallback(self):
        calls = []

        def fake_n9e_llm(_auth):
            return [{
                "name": "llm",
                "api_type": "openai",
                "api_url": "https://api.example.com/v1",
                "api_key": "sk-dummy",
                "model": "gpt-test",
                "enabled": True,
            }]

        def fake_llm(_cfg, prompt, _timeout):
            calls.append(prompt)
            return json.dumps({
                "bottleneck_type": "N+1 循环查库",
                "headline": "lms-admin-test 循环执行 20 次 study_task_stage_user_instance 查询，占总耗时 75%。",
                "hotspots": [{"location": "lms-admin-test · SELECT study_task_stage_user_instance", "metric": "20次 / 900ms", "why_slow": "循环内逐条查库"}],
                "optimization_plan": [{"action": "改为 WHERE id IN (...) 批量查询", "difficulty": "低", "expected_gain": "耗时降低 80%"}],
                "expected_impact": "消除 N+1 后任务耗时预计从 1.2s 降至 200ms 以内，大幅降低 DB 压力。",
                "prevention": ["增加单链路 Span 数量门禁告警"],
            }, ensure_ascii=False)

        tr = _make_n_plus_one_trace()
        r1 = ai_trace_explainer.explain_trace(
            {"env": "test", "trace": tr},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertEqual(r1["status"], "llm_ok")
        self.assertTrue(r1["llm_used"])
        self.assertFalse(r1["cached"])
        self.assertEqual(len(calls), 1)

        # L1 memory hit
        r2 = ai_trace_explainer.explain_trace(
            {"env": "test", "trace": tr},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertTrue(r2["cached"])
        self.assertEqual(r2["cache_layer"], "memory")
        self.assertEqual(len(calls), 1)

        # L2 DB hit after memory reset
        ai_trace_explainer.reset_runtime_state()
        r3 = ai_trace_explainer.explain_trace(
            {"env": "test", "trace": tr},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=fake_n9e_llm,
            llm_call_fn=fake_llm,
        )
        self.assertTrue(r3["cached"])
        self.assertEqual(r3["cache_layer"], "db")
        self.assertEqual(len(calls), 1)

        # Fallback when no LLM configured
        ai_trace_explainer.reset_runtime_state()
        rfb = ai_trace_explainer.explain_trace(
            {"env": "prod", "trace": _make_external_llm_trace()},
            db_runner=self._run_db,
            n9e_llm_fetch_fn=lambda _: [],
        )
        self.assertEqual(rfb["status"], "degraded_no_llm")
        self.assertEqual(rfb["bottleneck_type"], "外部第三方慢依赖")
        self.assertGreaterEqual(len(rfb["optimization_plan"]), 2)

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
                    f"{base}/rd/ai/trace-explain",
                    data=json.dumps({"env": "test", "trace": _make_n_plus_one_trace()}).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["bottleneck_type"], "N+1 循环查库")
                self.assertGreaterEqual(len(data["optimization_plan"]), 1)

                # Missing trace returns 400
                req_bad = urllib.request.Request(
                    f"{base}/rd/ai/trace-explain",
                    data=json.dumps({"env": "test"}).encode("utf-8"),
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

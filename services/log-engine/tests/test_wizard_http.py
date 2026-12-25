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
    else:
        _m = sys.modules["mysql_db"]
        for attr, val in (
            ("Error", sqlite3.Error),
            ("IntegrityError", sqlite3.IntegrityError),
            ("OperationalError", sqlite3.OperationalError),
            ("DatabaseError", sqlite3.DatabaseError),
        ):
            if not hasattr(_m, attr):
                setattr(_m, attr, val)

import app as log_app  # noqa: E402
from n9e_bridge.auth import sign_headers  # noqa: E402


SECRET = "test-obshub-wizard-secret"


class TestWizardHttpEndToEnd(unittest.TestCase):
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

    def _req(self, method: str, path: str, body=None, *, is_admin: bool = True, extra_headers=None):
        headers = sign_headers(1 if is_admin else 2, "root" if is_admin else "viewer", is_admin, [1], SECRET)
        if extra_headers:
            headers.update(extra_headers)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                ct = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(raw) if "application/json" in ct else raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, raw

    def test_onboarding_html_and_full_http_lifecycle(self):
        # 1. Serve /view/onboarding (purified, no alert controls) & /view/alert-wizard HTML
        st, html = self._req("GET", "/view/onboarding")
        self.assertEqual(st, 200)
        self.assertIn("快速接入业务", html)
        self.assertNotIn("btnOpenAlertWizard", html)
        self.assertNotIn("chkAlerts", html)
        self.assertNotIn("btnConfigAlertForSvc", html)

        st_aw, html_aw = self._req("GET", "/view/alert-wizard")
        self.assertEqual(st_aw, 200)
        self.assertIn("一键配告警", html_aw)
        self.assertIn("/rd/wizard/alerts", html_aw)

        # 2. Fetch meta
        st, meta = self._req("GET", "/rd/wizard/onboarding/meta")
        self.assertEqual(st, 200)
        self.assertEqual(len(meta["presets"]), 5)
        self.assertEqual(len(meta["trace_languages"]), 6)

        # 3. Structured 400 on path traversal
        st, err = self._req(
            "POST",
            "/rd/wizard/onboarding",
            {
                "service_name": "order-http-test",
                "env": "test",
                "node_mode": "new",
                "log_paths": ["/data/app/../../etc/shadow"],
                "log_preset": "springboot",
            },
        )
        self.assertEqual(st, 400)
        self.assertEqual(err.get("field"), "log_paths")
        self.assertEqual(err.get("code"), "PATH_TRAVERSAL_FORBIDDEN")
        self.assertTrue(err.get("errors"))

        # 4. Readonly user gets 403
        st_ro, _ = self._req(
            "POST",
            "/rd/wizard/onboarding",
            {
                "service_name": "order-http-test",
                "env": "test",
                "node_mode": "new",
                "log_paths": ["/data/app/order/logs/*.log"],
            },
            is_admin=False,
        )
        self.assertEqual(st_ro, 403)

        # 5. Valid onboarding creates store + new-node one-liner + OTel snippet
        st, created = self._req(
            "POST",
            "/rd/wizard/onboarding",
            {
                "service_name": "order-http-test",
                "env": "test",
                "node_mode": "new",
                "log_paths": ["/data/app/order/logs/*.log"],
                "log_preset": "springboot",
                "trace_enabled": False,
            },
        )
        self.assertEqual(st, 200)
        rec_id = created["id"]
        store_id = created["store"]["store_id"]

        # 6. Verify initially returns waiting (never fakes success)
        st, v0 = self._req("GET", f"/rd/wizard/onboarding/{rec_id}/verify")
        self.assertEqual(st, 200)
        self.assertEqual(v0["status"], "waiting")
        self.assertFalse(v0["log"]["ready"])

        # 7. Push a real log via /rd/ingest using store's bound key -> verify flips to ready!
        conn = log_app.open_db()
        try:
            api_key = conn.execute("SELECT api_key FROM collector_store_keys WHERE store_id=?", (store_id,)).fetchone()[0]
        finally:
            conn.close()
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        req_ing = urllib.request.Request(
            self.base + "/rd/ingest",
            data=json.dumps({
                "store_id": store_id,
                "events": [{"ts": now_iso, "level": "INFO", "message": "hello obshub", "fields": {"env": "test"}}],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-YXL-Key": api_key},
            method="POST",
        )
        with urllib.request.urlopen(req_ing, timeout=5) as resp:
            self.assertEqual(resp.status, 200)

        st, v1 = self._req("GET", f"/rd/wizard/onboarding/{rec_id}/verify")
        self.assertEqual(st, 200)
        self.assertEqual(v1["status"], "ready")
        self.assertTrue(v1["log"]["ready"])
        self.assertEqual(v1["log"]["count_5m"], 1)

        # Ensure GET /verify persisted status='ready' & first_log_seen_at across DB connections
        st, listed = self._req("GET", "/rd/wizard/onboarding")
        self.assertEqual(st, 200)
        rec_persisted = next(r for r in listed["items"] if r["id"] == rec_id)
        self.assertEqual(rec_persisted["status"], "ready")
        self.assertGreater(rec_persisted["first_log_seen_at"], 0)

        # 8. Alert preview, baseline honest degradation, uncovered assets & readonly 403
        st, prev = self._req(
            "POST",
            "/rd/wizard/alert-preview",
            {"intent": "trace_p95_latency", "target_name": "order-http-test", "threshold": 400},
        )
        self.assertEqual(st, 200)
        self.assertIn("traces_span_metrics_duration_milliseconds_bucket", prev["prom_ql"])

        st, bl = self._req("GET", "/rd/wizard/alert-baseline?intent=trace_p95_latency&target_name=order-http-test")
        self.assertEqual(st, 200)
        self.assertFalse(bl["has_history"])
        self.assertEqual(bl["points"], [])

        st, uncov = self._req("GET", "/rd/wizard/uncovered-assets")
        self.assertEqual(st, 200)
        self.assertIn("order-http-test", [s["name"] for s in uncov["uncovered_services"]])

        st_ro_alert, _ = self._req(
            "POST",
            "/rd/wizard/alerts",
            {"intent": "trace_error_rate", "target_name": "order-http-test", "threshold": 5},
            is_admin=False,
        )
        self.assertEqual(st_ro_alert, 403)

        st_ro_del, _ = self._req("DELETE", "/rd/wizard/alerts/1", is_admin=False)
        self.assertEqual(st_ro_del, 403)

        st_404, _ = self._req("DELETE", "/rd/wizard/alerts/99999", is_admin=True)
        self.assertEqual(st_404, 404)


if __name__ == "__main__":
    unittest.main()

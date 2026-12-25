import sys
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1] / "engine" / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import yxl_collector_sync as sync_mod  # noqa: E402


def _make_args(**overrides):
    base = {
        "server": "http://127.0.0.1:17000",
        "token": "tok",
        "host": "dev02-hz",
        "group": "default",
        "ingest_uri": "",
        "vector_api_addr": "127.0.0.1:8686",
        "vector_prom_addr": "127.0.0.1:9598",
        "vector_container": "yxl-vector",
        "vector_config": "/tmp/mock-vector.toml",
        "categraf_service": "categraf",
        "categraf_conf_dir": "",
        "categraf_plugins": "",
        "interval": 15,
    }
    base.update(overrides)
    return types.SimpleNamespace(**base)


class TestCollectorSync(unittest.TestCase):
    """C2 回归测试：验证 /sync 恢复后瞬时 sync error 自清零、校验失败保留及版本探测 600s 缓存。"""

    def setUp(self):
        sync_mod._clear_version_cache()

    def test_transient_sync_error_clears_on_recovery_without_revision_change(self):
        args = _make_args()
        state = {
            "applied_v_rev": 3,
            "applied_c_rev": 1,
            "v_err": "",
            "c_err": "",
            "last_health_ts": 0,
            "vector_health": {},
        }
        heartbeats = []

        def fake_http_round1(method, url, token, body=None, timeout=15):
            if method == "GET":
                raise urllib.error.URLError("Connection refused")
            heartbeats.append(body)
            return {"ok": True}

        with mock.patch.object(sync_mod, "_probe_vector", return_value=("online", "vector 0.43.1")), \
             mock.patch.object(sync_mod, "_probe_categraf", return_value=("online", "categraf v0.5.4")), \
             mock.patch.object(sync_mod, "_probe_vector_health", return_value={}), \
             mock.patch.object(sync_mod, "_http_json", side_effect=fake_http_round1):
            sync_mod.sync_tick(args, state, "127.0.0.1")

        self.assertTrue(state["v_err"].startswith("sync error:"))
        self.assertTrue(heartbeats[-1]["vector_error"].startswith("sync error:"))

        # 第二轮恢复，且服务端下发的 revision 与已应用 revision 相同（3 == 3）
        def fake_http_round2(method, url, token, body=None, timeout=15):
            if method == "GET":
                return {"vector": {"revision": 3, "toml": "data_dir = '/var/lib/vector'"}, "categraf": {"revision": 1}}
            heartbeats.append(body)
            return {"ok": True}

        with mock.patch.object(sync_mod, "_probe_vector", return_value=("online", "vector 0.43.1")), \
             mock.patch.object(sync_mod, "_probe_categraf", return_value=("online", "categraf v0.5.4")), \
             mock.patch.object(sync_mod, "_probe_vector_health", return_value={}), \
             mock.patch.object(sync_mod, "_apply_vector") as apply_vec, \
             mock.patch.object(sync_mod, "_http_json", side_effect=fake_http_round2):
            sync_mod.sync_tick(args, state, "127.0.0.1")

        apply_vec.assert_not_called()
        self.assertEqual(state["v_err"], "")
        self.assertEqual(heartbeats[-1]["vector_error"], "")

    def test_real_vector_validate_error_is_preserved_across_same_revision_ticks(self):
        args = _make_args()
        state = {
            "applied_v_rev": 3,
            "applied_c_rev": 1,
            "v_err": "",
            "c_err": "",
            "last_health_ts": 0,
            "vector_health": {},
        }
        heartbeats = []

        def fake_http(method, url, token, body=None, timeout=15):
            if method == "GET":
                return {"vector": {"revision": 4, "toml": "broken toml"}, "categraf": {"revision": 1}}
            heartbeats.append(body)
            return {"ok": True}

        with mock.patch.object(sync_mod, "_probe_vector", return_value=("online", "vector 0.43.1")), \
             mock.patch.object(sync_mod, "_probe_categraf", return_value=("online", "categraf v0.5.4")), \
             mock.patch.object(sync_mod, "_probe_vector_health", return_value={}), \
             mock.patch.object(sync_mod, "_apply_vector", return_value=(False, "vector validate failed: syntax error")), \
             mock.patch.object(sync_mod, "_http_json", side_effect=fake_http):
            sync_mod.sync_tick(args, state, "127.0.0.1")
            sync_mod.sync_tick(args, state, "127.0.0.1")

        self.assertEqual(state["applied_v_rev"], 3)
        self.assertEqual(state["v_err"], "vector validate failed: syntax error")
        self.assertEqual(heartbeats[-1]["vector_error"], "vector validate failed: syntax error")

    def test_version_probe_cached_for_600s_and_refreshed_on_restart(self):
        ver_calls = []

        def fake_run(cmd, timeout=15):
            if "inspect" in cmd:
                return 0, "running", ""
            if "is-active" in cmd:
                return 0, "active", ""
            ver_calls.append(cmd)
            if "vector" in cmd:
                return 0, "vector 0.43.1", ""
            return 0, "categraf v0.5.4", ""

        now_vals = [100.0, 100.0, 115.0, 115.0, 130.0, 130.0, 145.0, 145.0, 160.0, 160.0]
        with mock.patch.object(sync_mod, "_run", side_effect=fake_run), \
             mock.patch.object(sync_mod.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"), \
             mock.patch.object(sync_mod.os.path, "isfile", return_value=True), \
             mock.patch.object(sync_mod.time, "monotonic", side_effect=now_vals):
            for _ in range(5):
                vs, vv = sync_mod._probe_vector("yxl-vector")
                cs, cv = sync_mod._probe_categraf("categraf")
                self.assertEqual((vs, vv), ("online", "vector 0.43.1"))
                self.assertEqual((cs, cv), ("online", "categraf v0.5.4"))

        self.assertEqual(len(ver_calls), 2)

        # 状态变为 offline 后恢复 online，应刷新版本；或者超过 600s 后刷新
        def fake_run_offline(cmd, timeout=15):
            if "inspect" in cmd:
                return 0, "exited", ""
            return 1, "", ""

        with mock.patch.object(sync_mod, "_run", side_effect=fake_run_offline):
            vs, vv = sync_mod._probe_vector("yxl-vector")
            self.assertEqual((vs, vv), ("offline", ""))

        with mock.patch.object(sync_mod, "_run", side_effect=fake_run), \
             mock.patch.object(sync_mod.time, "monotonic", return_value=200.0):
            vs, vv = sync_mod._probe_vector("yxl-vector")
            self.assertEqual((vs, vv), ("online", "vector 0.43.1"))
        self.assertEqual(len(ver_calls), 3)

        # 超过 600s 后刷新一次
        with mock.patch.object(sync_mod, "_run", side_effect=fake_run), \
             mock.patch.object(sync_mod.time, "monotonic", return_value=850.0):
            vs, vv = sync_mod._probe_vector("yxl-vector")
            self.assertEqual((vs, vv), ("online", "vector 0.43.1"))
        self.assertEqual(len(ver_calls), 4)


if __name__ == "__main__":
    unittest.main()

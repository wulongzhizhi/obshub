import unittest
from pathlib import Path


COCKPIT_HTML = Path(__file__).resolve().parents[1] / "static" / "cockpit.html"


class TestCockpitDockerUiSemantics(unittest.TestCase):
    def test_distinguishes_historical_oom_while_running_from_dead_oom(self):
        html = COCKPIT_HTML.read_text(encoding="utf-8")
        start = html.index("function renderDockerTable(containers)")
        end = html.index("/* ---------- RENDER MIDDLEWARE ---------- */", start)
        fn = html[start:end]

        self.assertIn('const deadOom = c.status !== "running" && c.oom_killed > 0;', fn)
        self.assertIn('const histOom = c.status === "running" && c.oom_killed > 0;', fn)
        self.assertIn('运行中(曾OOM)', fn)
        self.assertIn('deadOom ? "OOMKilled"', fn)
        self.assertIn('曾触发', fn)
        self.assertIn('异常停止', fn)
        self.assertIn('曾重启/OOM', fn)
        self.assertIn('c.status === "running" && (c.oom_killed > 0 || (c.restarts || 0) > 0)', fn)
        self.assertNotIn('const stTxt = c.oom_killed > 0 ? "OOMKilled"', fn)

    def test_switch_tab_syncs_self_and_parent_cockpit_url_only_when_on_cockpit_route(self):
        html = COCKPIT_HTML.read_text(encoding="utf-8")
        start = html.index("function switchTab(tab, opts = {})")
        end = html.index("window.obshubCockpitTab = switchTab;", start)
        fn = html[start:end]

        self.assertIn('selfUrl.searchParams.set("tab", tab)', fn)
        self.assertIn("window.history.replaceState", fn)
        self.assertIn('pHash.startsWith("#/view/cockpit")', fn)
        self.assertIn('hp.set("tab", tab)', fn)
        self.assertIn("parent.history.replaceState", fn)


if __name__ == "__main__":
    unittest.main()

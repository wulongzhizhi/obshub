import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

import cockpit_bff  # noqa: E402


class TestCockpitVmPool(unittest.TestCase):
    """C3 回归测试：验证 Cockpit VM 并发池默认对齐 12 且对非法值安全回退。"""

    def test_resolve_vm_pool_size_bounds_and_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OBSHUB_VM_POOL_SIZE", None)
            self.assertEqual(cockpit_bff._resolve_vm_pool_size(), 12)

        cases = [
            ("", 12),
            ("abc", 12),
            ("0", 12),
            ("-4", 12),
            ("1", 2),
            ("8", 8),
            ("16", 16),
            ("100", 32),
        ]
        for raw, expected in cases:
            with mock.patch.dict(os.environ, {"OBSHUB_VM_POOL_SIZE": raw}):
                self.assertEqual(cockpit_bff._resolve_vm_pool_size(), expected, f"raw={raw!r}")

    def test_default_pool_max_workers_is_12(self):
        self.assertLessEqual(cockpit_bff._VM_POOL._max_workers, 16)
        self.assertEqual(cockpit_bff._VM_POOL._max_workers, cockpit_bff._resolve_vm_pool_size())


if __name__ == "__main__":
    unittest.main()

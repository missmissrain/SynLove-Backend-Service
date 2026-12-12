"""功能：验证终端清单与在线观测接口的字段边界。

实现：临时 DeviceStore 真实建表并写入一条设备，分别读取清单和 observations。
注册参数：无。
"""

import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "personal-agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "terminal-pc"))
from terminalService.fleetService.DeviceRegistry import DeviceRegistry
from terminalService.fleetService.DeviceStore import DeviceStore


class DeviceRegistryBoundaryTests(unittest.TestCase):
    """清单接口不拥有在线结论。"""

    def test_inventory_excludes_heartbeat_and_observations_include_it(self):
        """验证默认清单不返回 lastSeen/leaseUntil，观测接口才返回原始字段。"""
        with tempfile.TemporaryDirectory() as folder:
            store = DeviceStore(Path(folder) / "devices.sqlite")
            store.db.execute(
                "INSERT INTO devices(id,name,kind,platform,transport,parentId,publicKey,enabled,lastSeen,leaseUntil) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("fixture", "测试", "windows", "", "direct", "", "PUBLIC", 1, 123.0, 456.0),
            )
            store.db.commit()
            registry = DeviceRegistry(store)
            inventory = registry.list()[0]
            observations = registry.observations()["devices"][0]
            self.assertNotIn("lastSeen", inventory)
            self.assertNotIn("leaseUntil", inventory)
            self.assertEqual(observations["lastSeen"], 123.0)
            self.assertEqual(observations["leaseUntil"], 456.0)
            store.close()


if __name__ == "__main__":
    unittest.main()

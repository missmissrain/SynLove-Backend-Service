"""功能：验证终端身份查询只返回终端服务拥有的签名字段。
实现：临时 DeviceStore，不访问线上设备。
注册参数：unittest 自动发现。
"""
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "personal-agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "terminal-pc"))
from terminalService.fleetService.DeviceStore import DeviceStore


class DeviceIdentityTests(unittest.TestCase):
    """核对签名公钥接口与在线事实的边界。"""

    def test_identity_query_excludes_online_fields(self):
        """ident为已登记设备ID；返回公钥和启用状态，不泄漏在线结论。"""
        with tempfile.TemporaryDirectory() as folder:
            store = DeviceStore(Path(folder) / "devices.sqlite")
            store.db.execute("INSERT INTO devices(id,name,kind,platform,transport,parentId,publicKey,enabled,lastSeen) VALUES(?,?,?,?,?,?,?,?,?)",
                             ("fixture", "测试", "windows", "", "direct", "", "PUBLIC", 1, 123.0))
            store.db.commit()
            value = store.get_device_identity("fixture")
            self.assertEqual(value["publicKey"], "PUBLIC")
            self.assertTrue(value["enabled"])
            self.assertTrue(value["identityReady"])
            self.assertNotIn("lastSeen", value)
            self.assertNotIn("leaseUntil", value)
            store.close()

    def test_unknown_identity_is_rejected(self):
        """未知设备不得返回空身份，避免签名校验静默降级。"""
        with tempfile.TemporaryDirectory() as folder:
            store = DeviceStore(Path(folder) / "devices.sqlite")
            with self.assertRaisesRegex(ValueError, "设备不存在"):
                store.get_device_identity("missing")
            store.close()


if __name__ == "__main__":
    unittest.main()

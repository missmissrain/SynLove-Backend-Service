"""功能：检查出站节点从旧业务端口迁入插件服务的配置迁移。
实现：临时私有配置执行预览、原子写入和幂等验证；不连接 Hub 或生产节点。
注册参数：无；测试目录与插件地址均使用临时夹具。
"""

import json
import tempfile
import unittest
from pathlib import Path

from tools.MigrateRelayNodeConfig import MigrateRelayNodeConfig


class RelayNodeConfigMigrationTests(unittest.TestCase):
    """退役能力不会注册，现有身份与凭据逐字保留。"""

    def test_preview_and_apply_preserve_identity(self):
        """无参数；预览不落盘，执行后仅变更业务能力并保留可恢复备份。"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "node.json"
            source = {"hubUrl": "wss://relay.example/ws/node", "token": "secret-value", "nodeId": "home",
                      "capabilities": [{"name": "crawlerCenter"}, {"name": "webCollection"},
                                       {"name": "scheduler"}, {"name": "video"}],
                      "workers": {"crawlerCenter": {"mode": "synlove-business"},
                                  "scheduler": {"mode": "synlove-business"},
                                  "webCollection": {"mode": "synlove-business", "timeoutMs": 7000},
                                  "video": {"mode": "synlove-plugin", "baseUrl": "http://127.0.0.1:1"}}}
            path.write_text(json.dumps(source), encoding="utf-8")
            migration = MigrateRelayNodeConfig(path)
            _, preview = migration.plan()
            self.assertEqual(preview["removed"], ["crawlerCenter", "scheduler"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), source)
            result = migration.apply()
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["token"], source["token"])
            self.assertEqual(saved["nodeId"], source["nodeId"])
            self.assertEqual([row["name"] for row in saved["capabilities"]], ["webCollection", "video"])
            self.assertNotIn("baseUrl", saved["workers"]["video"])
            self.assertNotIn("timeoutMs", saved["workers"]["webCollection"])
            self.assertEqual(json.loads(Path(result["backup"]).read_text(encoding="utf-8")), source)
            self.assertFalse(migration.apply()["changed"])

    def test_reject_invalid_credential_environment_name(self):
        """无参数；插件 worker 只接受合法的凭据环境变量名。"""
        with self.assertRaisesRegex(ValueError, "环境变量名"):
            MigrateRelayNodeConfig("node.json", "bad-key")


if __name__ == "__main__":
    unittest.main()

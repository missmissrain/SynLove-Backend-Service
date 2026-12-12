"""功能：验证 Models 模型出站节点私有配置迁移。
实现：临时配置检查预览、备份、字段保留与冲突；不启动模型或 Node。
注册参数：无；所有输入均为临时文件。
"""

import json
import tempfile
import unittest
from pathlib import Path

from tools.MigrateModelNodeConfig import MigrateModelNodeConfig


class ModelNodeConfigMigrationTests(unittest.TestCase):
    """节点声明只写 ModelHub 服务配置，保留原有模型登记。"""

    def test_preview_apply_and_conflict(self):
        """无参数；预览不落盘，应用保留模型并备份，冲突时拒绝覆盖。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            hub = root / "config/modelHub.json"
            hub.parent.mkdir(parents=True)
            original = {"version": 1, "service": {"host": "127.0.0.1"},
                        "models": [{"name": "asr-streaming"}]}
            hub.write_text(json.dumps(original), encoding="utf-8")
            entry, node, catalog = (root / name for name in ("entry.js", "node.json", "serviceConfig.json"))
            for path in (entry, catalog):
                path.write_text("{}", encoding="utf-8")
            node.write_text(json.dumps({"workers": {"chat": {"mode": "openai",
                                                             "baseUrl": "http://127.0.0.1:8080/v1",
                                                             "model": "old-model"}}}), encoding="utf-8")
            migration = MigrateModelNodeConfig(hub, entry, node, catalog)
            self.assertTrue(migration.plan()[1]["changed"])
            self.assertEqual(json.loads(hub.read_text(encoding="utf-8")), original)
            result = migration.apply()
            self.assertEqual(json.loads(Path(result["backup"]).read_text(encoding="utf-8")), original)
            self.assertEqual(json.loads(hub.read_text(encoding="utf-8"))["models"], original["models"])
            self.assertEqual(json.loads(node.read_text(encoding="utf-8"))["workers"]["chat"],
                             {"mode": "openai"})
            self.assertEqual(json.loads(Path(result["backup"]).parent.joinpath("Node-node.json")
                                        .read_text(encoding="utf-8"))["workers"]["chat"]["model"], "old-model")
            self.assertFalse(migration.apply()["changed"])
            other = root / "other.json"
            other.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "冲突"):
                MigrateModelNodeConfig(hub, entry, other, catalog).plan()


if __name__ == "__main__":
    unittest.main()

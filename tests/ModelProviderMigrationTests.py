"""功能：验证旧 provider 迁移冲突、预览、幂等及原字节回滚。
实现：临时目录模拟 BOM、换行和多所有者字段；只使用夹具凭据。
注册参数：无。
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kernel.storage.AtomicJson import AtomicJson
from tools.MigrateModelProviders import MigrateModelProviders


class ModelProviderMigrationTests(unittest.TestCase):
    """迁移必须删旧表，发生冲突则不落盘，失败恢复原字节。"""

    def setUp(self):
        """无参数；创建四个显式文件，保留非标准空白便于核对回滚。"""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = [self.root / name for name in ("hub.json", "models.json", "secrets.json", "legacy.json")]
        values = [{"cloud": {"providers": {"fixture": {"baseURL": "https://fixture.example/v1/", "api": "responses"}}}},
                  {"providers": {"fixture": {"baseURL": "https://fixture.example/v1", "api": "openai-responses",
                                             "models": [{"id": "alpha"}]}}},
                  {"unrelated": {"value": "preserved"}},
                  {"providers": {"fixture": {"apiKey": "fixture-key"}}, "other": "keep"}]
        for path, value in zip(self.paths, values):
            path.write_bytes(b"\xef\xbb\xbf" + (json.dumps(value, indent=1) + "\r\n").encode())
        self.tool = MigrateModelProviders(*self.paths)

    def tearDown(self):
        """无参数；移除当前用例临时目录。"""
        self.temp.cleanup()

    def test_preview_apply_and_repeat_preserve_other_owners(self):
        """预览不改文件；应用删旧字段、保留其他所有者；再次应用无变更。"""
        before = [path.read_bytes() for path in self.paths]
        self.assertTrue(self.tool.execute()["changed"])
        self.assertEqual([path.read_bytes() for path in self.paths], before)
        self.assertTrue(self.tool.execute(True)["applied"])
        values = [json.loads(path.read_text(encoding="utf-8-sig")) for path in self.paths]
        self.assertNotIn("providers", values[0]["cloud"])
        self.assertNotIn("providers", values[3])
        self.assertEqual(values[2]["providers"]["fixture"]["apiKey"], "fixture-key")
        self.assertEqual(values[2]["unrelated"], {"value": "preserved"})
        self.assertEqual(values[3]["other"], "keep")
        self.assertFalse(self.tool.execute(True)["changed"])

    def test_conflict_or_missing_model_never_writes(self):
        """地址、密钥或未登记模型冲突均要求人工裁决，不猜测覆盖。"""
        for index, value in ((1, {"providers": {}}),
                (2, {"providers": {"fixture": {"apiKey": "different-key"}}})):
            original = self.paths[index].read_bytes()
            self.paths[index].write_text(json.dumps(value), encoding="utf-8")
            before = [path.read_bytes() for path in self.paths]
            with self.assertRaises(ValueError):
                self.tool.execute(True)
            self.assertEqual([path.read_bytes() for path in self.paths], before)
            self.paths[index].write_bytes(original)

    def test_write_failure_restores_exact_bytes(self):
        """第二次写失败，之前写过的文件和未写文件都恢复 BOM 及原换行。"""
        before = [path.read_bytes() for path in self.paths]
        write = AtomicJson.write

        def fail(path, value):
            """path/value 为保存参数；只在目标密钥写入时模拟故障。"""
            if Path(path) == self.paths[2]:
                raise OSError("fixture failure")
            return write(path, value)

        with patch.object(AtomicJson, "write", side_effect=fail):
            with self.assertRaises(OSError):
                self.tool.execute(True)
        self.assertEqual([path.read_bytes() for path in self.paths], before)

    def test_explicit_restore_is_byte_exact_and_rejects_later_changes(self):
        """成功迁移后可显式恢复原字节；后续人工修改不能被旧备份覆盖。"""
        before = [path.read_bytes() for path in self.paths]
        result = self.tool.execute(True)
        folder = self.root / "备份" / result["backupName"]
        current = self.paths[0].read_bytes()
        self.paths[0].write_bytes(current + b"\n")
        with self.assertRaises(ValueError):
            self.tool.restore(folder)
        self.paths[0].write_bytes(current)
        self.assertTrue(self.tool.restore(folder)["restored"])
        self.assertEqual([path.read_bytes() for path in self.paths], before)

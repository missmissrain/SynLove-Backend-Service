"""功能：验证终端启动时安全拆分历史指令。
实现：临时 SQLite 库构造中断与冲突场景。注册参数：无。
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "personal-agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "terminal-pc"))
from terminalService.fleetService.DeviceStore import DeviceStore
from kernel.storage.SqlDatabase import SqlDatabase


class CommandStoreMigrationTests(unittest.TestCase):
    """覆盖旧表保全、部分复制恢复和兼容旧字段。"""

    def setUp(self):
        """无参数。创建现役空库，再添加无 owner 字段的旧指令表。"""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "devices.sqlite"
        with closing(DeviceStore(self.path)) as store:
            self.target = SqlDatabase(store.command_path)
        self.source = SqlDatabase(self.path)
        with self.source.session() as db:
            db.execute("CREATE TABLE commands(id TEXT PRIMARY KEY, deviceId TEXT, body TEXT,"
                       "state TEXT, result TEXT, created REAL)")
            db.executemany("INSERT INTO commands VALUES(?, 'pc', '{}', 'done', ?, 1)",
                           [("a", "first"), ("b", "second")])

    def test_resume_partial_copy(self):
        """无参数。补齐部分复制，兼容旧记录缺少 owner，并可重复启动。"""
        with self.target.session() as db:
            db.execute("INSERT INTO commands VALUES('a', 'pc', '{}', 'done', 'first', 1, NULL)")
        for _ in range(2):
            with closing(DeviceStore(self.path)) as store:
                self.assertFalse(store.db.execute("PRAGMA table_info(commands)").fetchall())
                rows = store.command_db.execute("SELECT id,result,owner FROM commands ORDER BY id")
                self.assertEqual([tuple(row) for row in rows],
                                 [("a", "first", None), ("b", "second", None)])

    def test_equal_count_conflict_preserves_both_databases(self):
        """无参数。目标行数相同但结果值不同，启动失败并保全两边记录。"""
        with self.target.session() as db:
            db.executemany("INSERT INTO commands VALUES(?, 'pc', '{}', 'done', ?, 1, NULL)",
                           [("a", "wrong"), ("b", "second")])
        with self.assertRaisesRegex(RuntimeError, "记录不一致"):
            DeviceStore(self.path)
        with self.source.snapshot() as source, self.target.snapshot() as target:
            self.assertEqual(source.execute("SELECT result FROM commands WHERE id='a'").fetchone()[0], "first")
            self.assertEqual(target.execute("SELECT result FROM commands WHERE id='a'").fetchone()[0], "wrong")

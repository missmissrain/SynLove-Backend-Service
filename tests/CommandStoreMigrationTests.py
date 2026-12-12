"""功能：验证设备仓储只接受显式完成物理拆分的数据库。
实现：构造含旧指令表的临时 SQLite 库，确认启动拒绝自动迁移或覆盖独立库。
注册参数：unittest 自动发现；临时目录由测试自身创建。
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
    """阻止服务启动时暗中拆分历史指令。"""

    def test_legacy_table_requires_explicit_cutover(self):
        """无参数；旧库含历史指令时拒绝启动且不创建新指令库。"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "devices.sqlite"
            with SqlDatabase(path).session() as db:
                db.execute("CREATE TABLE commands(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT)")
                db.execute("INSERT INTO commands VALUES('c1','pc','{}')")
            with self.assertRaisesRegex(RuntimeError, "显式离线拆分"):
                DeviceStore(path)
            self.assertFalse(path.with_name("devices-commands.sqlite").exists())
            with SqlDatabase(path, read_only=True).snapshot() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 1)

    def test_clean_database_creates_command_store(self):
        """无参数；新部署仍创建独立指令库并可正常读取设备清单。"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "devices.sqlite"
            with closing(DeviceStore(path)) as store:
                self.assertEqual(store.list_devices(), [])
                self.assertTrue(store.command_path.is_file())

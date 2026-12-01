"""功能：验证设备数据库拆分迁移的完整性和回滚边界。
实现：临时 SQLite 源库、随机输出目录，不连接线上设备。
注册参数：unittest 自动发现。
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fleetService.DeviceDatabaseMigration import DeviceDatabaseMigration


class DeviceDatabaseMigrationTests(unittest.TestCase):
    """校验清单表和 commands 表拆分后数据完全一致。"""

    def test_migrate_preserves_rows_and_source(self):
        """源库不变，两个目标库逐表行数和哈希一致。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "devices.sqlite"
            db = sqlite3.connect(source)
            db.executescript("""
                CREATE TABLE devices(id TEXT PRIMARY KEY,name TEXT);
                CREATE TABLE pairs(code TEXT PRIMARY KEY,deviceId TEXT,expires REAL);
                CREATE TABLE messages(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT,delivered INTEGER);
                CREATE TABLE nonces(id TEXT PRIMARY KEY,expires REAL,reply TEXT);
                CREATE TABLE commands(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT,state TEXT,result TEXT,created REAL);
                INSERT INTO devices VALUES('d1','手机');
                INSERT INTO pairs VALUES('p1','d1',123.0);
                INSERT INTO messages VALUES('m1','d1','{}',0);
                INSERT INTO nonces VALUES('n1',123.0,'{}');
                INSERT INTO commands VALUES('c1','d1','{}','done','{}',123.0);
                """)
            db.commit()
            db.close()
            before = source.read_bytes()
            manifest = DeviceDatabaseMigration(source, root / "split").migrate()
            self.assertTrue(manifest["sourceUnchanged"])
            self.assertTrue(all(row["ok"] for row in manifest["checks"].values()))
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(json.loads((root / "split/device-database-migration.json").read_text())["checks"]["commands"]["targetRows"], 1)

    def test_existing_outputs_require_explicit_overwrite(self):
        """已有产物必须显式覆盖，避免误删迁移结果。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "devices.sqlite"
            db = sqlite3.connect(source)
            db.execute("CREATE TABLE devices(id TEXT PRIMARY KEY,name TEXT)")
            db.commit()
            db.close()
            out = root / "split"
            out.mkdir()
            (out / "devices-inventory.sqlite").write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                DeviceDatabaseMigration(source, out).migrate()


if __name__ == "__main__":
    unittest.main()


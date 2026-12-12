"""功能：验证设备数据库拆分迁移的完整性和回滚边界。
实现：临时 SQLite 源库、随机输出目录，不连接线上设备。
注册参数：unittest 自动发现。
"""

import json
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "personal-agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "terminal-pc"))
from terminalService.fleetService.DeviceDatabaseMigration import DeviceDatabaseMigration


class DeviceDatabaseMigrationTests(unittest.TestCase):
    """校验清单表和 commands 表拆分后数据完全一致。"""

    def make_source(self, path):
        """path 为临时源库路径；建立拆分所需五张表并返回连接。"""
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE devices(id TEXT PRIMARY KEY,name TEXT);
            CREATE TABLE pairs(code TEXT PRIMARY KEY,deviceId TEXT,expires REAL);
            CREATE TABLE messages(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT,delivered INTEGER);
            CREATE TABLE nonces(id TEXT PRIMARY KEY,expires REAL,reply TEXT);
            CREATE TABLE commands(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT,state TEXT,result TEXT,created REAL);
            INSERT INTO devices VALUES('d1','测试');
            INSERT INTO commands VALUES('c1','d1','{}','queued',NULL,1.0);
        """)
        db.commit()
        return db

    def test_publication_failure_restores_all_previous_outputs(self):
        """发布第二份文件失败时，首份数据库及旧清单均恢复原字节。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "devices.sqlite"
            self.make_source(source).close()
            out = root / "split"
            migration = DeviceDatabaseMigration(source, out)
            migration.migrate()
            originals = {path.name: path.read_bytes() for path in out.iterdir() if path.is_file()}
            real = __import__("os").replace
            failed = False

            def replace(staged, final):
                """staged/final 为发布文件；只在指令库首次发布时注入错误。"""
                nonlocal failed
                if Path(final).name == "devices-commands.sqlite" and not failed:
                    failed = True
                    raise OSError("simulated publish failure")
                return real(staged, final)

            with patch("terminalService.fleetService.DeviceDatabaseMigration.os.replace", side_effect=replace):
                with self.assertRaisesRegex(OSError, "publish failure"):
                    DeviceDatabaseMigration(source, out, overwrite=True).migrate()
            self.assertTrue(failed)
            self.assertEqual({path.name: path.read_bytes() for path in out.iterdir() if path.is_file()}, originals)

    def test_wal_write_during_copy_rejects_publication(self):
        """源库 WAL 在拷贝时提交新指令，发布前必须拒绝旧快照。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "devices.sqlite"
            writer = self.make_source(source)
            writer.execute("PRAGMA journal_mode=WAL")
            writer.commit()
            migration = DeviceDatabaseMigration(source, root / "split")
            original = migration._checks

            def change(*args):
                """args 为待校验的源库与拆分库；校验后模拟另一连接提交。"""
                value = original(*args)
                writer.execute("INSERT INTO commands VALUES('c2','d1','{}','queued',NULL,2.0)")
                writer.commit()
                return value

            try:
                with patch.object(migration, "_checks", side_effect=change):
                    with self.assertRaisesRegex(RuntimeError, "源库在迁移期间发生变化"):
                        migration.migrate()
                self.assertFalse((root / "split/devices-inventory.sqlite").exists())
            finally:
                writer.close()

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

    def test_restore_rebuilds_legacy_tables_with_manifest_hashes(self):
        """拆分产物可恢复为旧表结构，逐表哈希与迁移清单一致。"""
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
            INSERT INTO devices VALUES('d1','测试');
            INSERT INTO commands VALUES('c1','d1','{}','queued',NULL,1.0);
            """)
            db.commit()
            db.close()
            split = root / "split"
            migration = DeviceDatabaseMigration(source, split).migrate()
            check = migration["checks"]["commands"]
            legacy = json.dumps([["c1", "d1", "{}", "queued", None, 1.0]], separators=(",", ":"))
            self.assertEqual(check["sourceHash"], hashlib.sha256(legacy.encode("utf-8")).hexdigest())
            restored = root / "restored.sqlite"
            result = DeviceDatabaseMigration(source, split).restore(split / "device-database-migration.json", restored)
            self.assertTrue(result["verified"])
            db = sqlite3.connect(restored)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM devices").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 1)
            db.close()
            manifest = split / "device-database-migration.json"
            overwriter = DeviceDatabaseMigration(source, split, overwrite=True)
            with self.assertRaisesRegex(ValueError, "恢复目标不能覆盖"):
                overwriter.restore(manifest, source)
            before = restored.read_bytes()
            db = sqlite3.connect(split / "devices-commands.sqlite")
            db.execute("UPDATE commands SET state='failed'")
            db.commit()
            db.close()
            with self.assertRaisesRegex(ValueError, "恢复表校验失败"):
                overwriter.restore(manifest, restored)
            self.assertEqual(restored.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()


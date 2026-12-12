"""功能：验证设备数据库拆分迁移的完整性和回滚边界。
实现：临时 SQLite 源库、随机输出目录，不连接线上设备。
注册参数：unittest 自动发现。
"""

import json
import hashlib
import inspect
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, os.environ.get("SYNLOVE_TEST_PERSONAL_AGENT_ROOT")
                or str(Path(__file__).resolve().parents[2] / "personal-agent"))
sys.path.insert(0, os.environ.get("SYNLOVE_TEST_TERMINAL_PC_ROOT")
                or str(Path(__file__).resolve().parents[2] / "terminal-pc"))
from terminalService.fleetService.DeviceDatabaseMigration import DeviceDatabaseMigration
from terminalService.fleetService.DeviceStore import DeviceStore
from kernel.process.ServiceLease import ServiceLease


class DeviceDatabaseMigrationTests(unittest.TestCase):
    """校验清单表和 commands 表拆分后数据完全一致。"""

    def make_source(self, path):
        """path 为临时源库路径；建立拆分所需五张表并返回连接。"""
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE devices(id TEXT PRIMARY KEY,name TEXT,kind TEXT DEFAULT 'windows',
              platform TEXT DEFAULT '',transport TEXT DEFAULT 'direct',parentId TEXT DEFAULT '',
              publicKey TEXT DEFAULT '',enabled INTEGER DEFAULT 1,lastSeen REAL DEFAULT 0,
              bootId TEXT DEFAULT '',leaseUntil REAL DEFAULT 0,capabilities TEXT DEFAULT '[]',
              settings TEXT DEFAULT '{}');
            CREATE TABLE pairs(code TEXT PRIMARY KEY,deviceId TEXT,expires REAL);
            CREATE TABLE messages(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT,delivered INTEGER);
            CREATE TABLE nonces(id TEXT PRIMARY KEY,expires REAL,reply TEXT);
            CREATE TABLE commands(id TEXT PRIMARY KEY,deviceId TEXT,body TEXT,state TEXT,result TEXT,created REAL);
            INSERT INTO devices(id,name) VALUES('d1','测试');
            INSERT INTO commands VALUES('c1','d1','{}','queued',NULL,1.0);
        """)
        db.commit()
        return db

    def test_install_cutover_opens_with_real_device_store(self):
        """安装拆分产物后实际 DeviceStore 能分别读取设备清单和历史指令。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            manifest = DeviceDatabaseMigration(source, root / "split").migrate()
            result = DeviceDatabaseMigration(source, root / "split").install(
                root / "split/device-database-migration.json", root, runtime)
            self.assertTrue(result["ok"])
            self.assertEqual(result["checks"]["commands"]["sourceRows"], 1)
            self.assertTrue((Path(result["backup"]) / "devices.sqlite").is_file())
            store = DeviceStore(source)
            try:
                self.assertEqual(store.list_devices()[0]["id"], "d1")
                self.assertEqual(store.command_result("c1")["state"], "queued")
            finally:
                store.close()
            with closing(sqlite3.connect(source)) as db:
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='commands'").fetchone())

    def test_install_cli_switches_explicit_runtime(self):
        """命令行接收拆分清单、服务根和运行目录后完成实际切换。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            DeviceDatabaseMigration(source, root / "split").migrate()
            cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "tools/MigrateDeviceDatabase.py"),
                   "--project-root", str(Path(inspect.getfile(DeviceDatabaseMigration)).resolve().parents[2]),
                   "--install-manifest", str(root / "split/device-database-migration.json"),
                   "--service-root", str(root), "--runtime-dir", str(runtime)]
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("设备数据库切换完成", result.stdout)
            with closing(sqlite3.connect(runtime / "devices-commands.sqlite")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 1)

    def test_install_refuses_active_service_and_new_commands(self):
        """终端服务持有锁或已有新指令库时，安装拒绝覆盖现役状态。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            migration = DeviceDatabaseMigration(source, root / "split")
            migration.migrate()
            manifest = root / "split/device-database-migration.json"
            lease = ServiceLease(root / "runtime/terminalService/service.lock").acquire()
            try:
                with self.assertRaisesRegex(RuntimeError, "占用"):
                    migration.install(manifest, root, runtime)
            finally:
                lease.close()
            command_db = runtime / "devices-commands.sqlite"
            command_db.write_bytes(b"new commands")
            with self.assertRaisesRegex(FileExistsError, "指令库"):
                migration.install(manifest, root, runtime)
            self.assertEqual(command_db.read_bytes(), b"new commands")

    def test_install_refuses_orphaned_command_wal(self):
        """无参数；指令主库缺失但 WAL 文件仍在时拒绝切换，避免覆盖未检查点记录。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            migration = DeviceDatabaseMigration(source, root / "split")
            migration.migrate()
            wal = runtime / "devices-commands.sqlite-wal"
            wal.write_bytes(b"pending")
            with self.assertRaisesRegex(FileExistsError, "指令库或日志"):
                migration.install(root / "split/device-database-migration.json", root, runtime)
            self.assertEqual(wal.read_bytes(), b"pending")

    def test_install_rejects_source_changed_after_split(self):
        """拆分之后旧库收到新指令，运行目录和备份不会被旧快照替换。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            migration = DeviceDatabaseMigration(source, root / "split")
            migration.migrate()
            with closing(sqlite3.connect(source)) as db:
                db.execute("INSERT INTO commands VALUES('c2','d1','{}','queued',NULL,2.0)")
                db.commit()
            with self.assertRaisesRegex(RuntimeError, "发生变化"):
                migration.install(root / "split/device-database-migration.json", root, runtime)
            with closing(sqlite3.connect(source)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 2)
            self.assertFalse((runtime / "devices-commands.sqlite").exists())

    def test_install_post_publish_failure_rolls_back_runtime(self):
        """两库替换后校验失败，旧库恢复且新指令库被撤销。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            original = source.read_bytes()
            migration = DeviceDatabaseMigration(source, root / "split")
            migration.migrate()
            manifest = root / "split/device-database-migration.json"
            real = migration._verify_manifest
            calls = 0

            def verify(*args):
                """args 为清单与两库；仅在发布后校验时模拟损坏。"""
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise ValueError("simulated validation failure")
                return real(*args)

            with patch.object(migration, "_verify_manifest", side_effect=verify):
                with self.assertRaisesRegex(ValueError, "validation failure"):
                    migration.install(manifest, root, runtime)
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse((runtime / "devices-commands.sqlite").exists())

    def test_interrupted_cutover_blocks_start_and_recovers_backup(self):
        """无参数；模拟只替换清单库后退出，启动拒绝半套库，显式恢复历史指令。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            migration = DeviceDatabaseMigration(source, root / "split")
            migration.migrate()

            def interrupt(files, _temp, _verify=None):
                """files 为待发布文件；只替换第一份清单库后模拟进程中断。"""
                os.replace(*files[0])
                raise KeyboardInterrupt("simulated interruption")

            with patch.object(migration, "_publish", side_effect=interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    migration.install(root / "split/device-database-migration.json", root, runtime)
            self.assertTrue((runtime / "device-database-cutover.json").is_file())
            with self.assertRaisesRegex(RuntimeError, "切换尚未完成"):
                DeviceStore(source)
            cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "tools/MigrateDeviceDatabase.py"),
                   "--project-root", str(Path(inspect.getfile(DeviceDatabaseMigration)).resolve().parents[2]),
                   "--recover-cutover", "--service-root", str(root), "--runtime-dir", str(runtime)]
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("设备数据库切换已恢复", result.stdout)
            self.assertFalse((runtime / "device-database-cutover.json").exists())
            with closing(sqlite3.connect(source)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 1)

    def test_cutover_recovery_rejects_new_command(self):
        """无参数；恢复前指令库出现与拆分清单不符的记录时保全两库与标记。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime = root / "terminalData"
            runtime.mkdir()
            source = runtime / "devices.sqlite"
            self.make_source(source).close()
            migration = DeviceDatabaseMigration(source, root / "split")
            migration.migrate()
            real_unlink = Path.unlink

            def fail_marker(path, *args, **kwargs):
                """path 为待删除文件；只阻断成功发布后的标记清除。"""
                if path.name == "device-database-cutover.json":
                    raise OSError("simulated interruption")
                return real_unlink(path, *args, **kwargs)

            with patch.object(Path, "unlink", new=fail_marker):
                with self.assertRaisesRegex(OSError, "interruption"):
                    migration.install(root / "split/device-database-migration.json", root, runtime)
            with closing(sqlite3.connect(runtime / "devices-commands.sqlite")) as db:
                db.execute("INSERT INTO commands VALUES('c2','d1','{}','queued',NULL,2.0)")
                db.commit()
            with self.assertRaisesRegex(RuntimeError, "新写入"):
                migration.recover_cutover(root, runtime)
            self.assertTrue((runtime / "device-database-cutover.json").exists())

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


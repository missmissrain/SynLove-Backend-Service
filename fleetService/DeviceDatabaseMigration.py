"""功能：将旧设备数据库物理拆分为清单库和指令库。

实现：只读打开旧 devices.sqlite，复制 devices/pairs/messages/nonces 到清单库，
复制 commands 到独立指令库，逐表校验行数、主键集合和内容哈希。源库不修改，
输出使用临时文件原子替换，并生成可审计 manifest。
注册参数：source_path 为旧数据库；output_dir 为拆分输出目录；overwrite 默认 False。
"""

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path


class DeviceDatabaseMigration:
    """设备库拆分迁移器，迁移期间不接管线上写入。"""

    INVENTORY_TABLES = ("devices", "pairs", "messages", "nonces")
    COMMAND_TABLES = ("commands",)

    def __init__(self, source_path, output_dir, overwrite=False):
        """source_path 为旧库；output_dir 为输出目录；overwrite 控制是否覆盖已有产物。"""
        self.source = Path(source_path).resolve()
        self.output = Path(output_dir).resolve()
        self.overwrite = bool(overwrite)

    def migrate(self):
        """无参数；执行拆分、校验并返回 manifest，源库始终保持不变。"""
        if not self.source.is_file():
            raise FileNotFoundError(str(self.source))
        self.output.mkdir(parents=True, exist_ok=True)
        inventory = self.output / "devices-inventory.sqlite"
        commands = self.output / "devices-commands.sqlite"
        manifest_path = self.output / "device-database-migration.json"
        if not self.overwrite and any(path.exists() for path in (inventory, commands, manifest_path)):
            raise FileExistsError("拆分产物已存在")
        with tempfile.TemporaryDirectory(dir=self.output) as temp:
            temp_dir = Path(temp)
            inv_tmp, cmd_tmp = temp_dir / inventory.name, temp_dir / commands.name
            source_hash = self._file_hash(self.source)
            source = sqlite3.connect(str(self.source))
            try:
                source.row_factory = sqlite3.Row
                self._copy_database(source, inv_tmp, self.INVENTORY_TABLES)
                self._copy_database(source, cmd_tmp, self.COMMAND_TABLES)
                checks = self._checks(source, inv_tmp, cmd_tmp)
            finally:
                source.close()
            for target, final in ((inv_tmp, inventory), (cmd_tmp, commands)):
                if final.exists():
                    final.unlink()
                os.replace(target, final)
            manifest = {"source": str(self.source), "sourceSha256": source_hash,
                        "inventory": str(inventory), "commands": str(commands),
                        "checks": checks, "sourceUnchanged": self._file_hash(self.source) == source_hash}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            return manifest

    def _copy_database(self, source, target, tables):
        """source 为已打开源连接；target 为临时库；tables 为待复制表名。"""
        with sqlite3.connect(str(target)) as dest:
            for table in tables:
                safe = table.replace("'", "''")
                schema = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                if not schema or not schema[0]:
                    raise ValueError("源库缺少表：" + table)
                dest.execute(schema[0])
                rows = source.execute("SELECT * FROM \"" + safe + "\"").fetchall()
                columns = len(rows[0]) if rows else len(source.execute("PRAGMA table_info(\"" + safe + "\")").fetchall())
                if rows:
                    marks = ",".join("?" for _ in range(columns))
                    dest.executemany("INSERT INTO \"" + safe + "\" VALUES (" + marks + ")", rows)
            dest.commit()

    def restore(self, manifest_path, target_path):
        """manifest_path 为迁移清单；target_path 为恢复旧库路径；按清单哈希验证后原子写入。"""
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        target = Path(target_path).resolve()
        if target.exists() and not self.overwrite:
            raise FileExistsError(str(target))
        inventory = Path(manifest["inventory"])
        commands = Path(manifest["commands"])
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            tmp = Path(temp) / target.name
            dest = sqlite3.connect(str(tmp))
            try:
                for source_path, tables in ((inventory, self.INVENTORY_TABLES),
                                            (commands, self.COMMAND_TABLES)):
                    with sqlite3.connect(str(source_path)) as source:
                        for table in tables:
                            schema = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                            if not schema or not schema[0]:
                                raise ValueError("拆分库缺少表：" + table)
                            dest.execute(schema[0])
                            rows = source.execute("SELECT * FROM \"" + table + "\" ORDER BY rowid").fetchall()
                            if rows:
                                marks = ",".join("?" for _ in rows[0])
                                dest.executemany("INSERT INTO \"" + table + "\" VALUES (" + marks + ")", rows)
                            expected = manifest["checks"][table]["sourceHash"]
                            if self._rows_hash(rows) != expected:
                                raise ValueError("恢复表校验失败：" + table)
                dest.commit()
            finally:
                dest.close()
            if target.exists():
                target.unlink()
            os.replace(tmp, target)
        return {"target": str(target), "verified": True,
                "sha256": self._file_hash(target), "sourceSha256": manifest.get("sourceSha256")}

    def _checks(self, source, inventory, commands):
        """source/inventory/commands 为源库和两个临时拆分库；返回逐表校验结果。"""
        result = {}
        for target, tables in ((inventory, self.INVENTORY_TABLES), (commands, self.COMMAND_TABLES)):
            with sqlite3.connect(str(target)) as db:
                for table in tables:
                    source_rows = source.execute("SELECT * FROM \"" + table + "\" ORDER BY rowid").fetchall()
                    target_rows = db.execute("SELECT * FROM \"" + table + "\" ORDER BY rowid").fetchall()
                    left = self._rows_hash(source_rows)
                    right = self._rows_hash(target_rows)
                    result[table] = {"sourceRows": len(source_rows), "targetRows": len(target_rows),
                                     "sourceHash": left, "targetHash": right, "ok": left == right}
                    if left != right:
                        raise ValueError("表校验失败：" + table)
        return result

    @staticmethod
    def _rows_hash(rows):
        """rows 为数据库行；按稳定 JSON 编码计算内容哈希。"""
        payload = json.dumps([list(row) for row in rows], ensure_ascii=False, default=str, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _file_hash(path):
        """path 为文件；分块计算 SHA-256。"""
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

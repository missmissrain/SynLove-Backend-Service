"""功能：将旧设备数据库物理拆分为清单库和指令库。

实现：只读打开旧 devices.sqlite，复制 devices/pairs/messages/nonces 到清单库，
复制 commands 到独立指令库，逐表校验行数、主键集合和内容哈希。源库不修改，
输出使用临时文件原子替换，并生成可审计 manifest。
注册参数：source_path 为旧数据库；output_dir 为拆分输出目录；overwrite 默认 False。
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from kernel.storage.SqlDatabase import SqlDatabase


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
        outputs = (inventory, commands, manifest_path)
        if any(path.exists() and path.samefile(self.source) for path in outputs):
            raise ValueError("拆分产物不能覆盖源库")
        if not self.overwrite and any(path.exists() for path in outputs):
            raise FileExistsError("拆分产物已存在")
        with tempfile.TemporaryDirectory(dir=self.output) as temp:
            temp_dir = Path(temp)
            inv_tmp, cmd_tmp = temp_dir / inventory.name, temp_dir / commands.name
            source_hash = self._file_hash(self.source)
            with SqlDatabase(self.source, read_only=True).snapshot() as source:
                source.execute("BEGIN")
                for target, tables in ((inv_tmp, self.INVENTORY_TABLES), (cmd_tmp, self.COMMAND_TABLES)):
                    with SqlDatabase(target).session() as dest:
                        self._copy_tables(source, dest, tables)
                checks = self._checks(source, inv_tmp, cmd_tmp)
            if self._file_hash(self.source) != source_hash:
                raise RuntimeError("源库在迁移期间发生变化")
            for target, final in ((inv_tmp, inventory), (cmd_tmp, commands)):
                os.replace(target, final)
            manifest = {"source": str(self.source), "sourceSha256": source_hash,
                        "inventory": str(inventory), "commands": str(commands),
                        "checks": checks, "sourceUnchanged": True}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            return manifest

    def _copy_tables(self, source, dest, tables):
        """source/dest 为数据库连接，tables 为固定表名；按行复制结构和记录。"""
        for table in tables:
            schema = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not schema or not schema[0]:
                raise ValueError("源库缺少表：" + table)
            dest.execute(schema[0])
            rows = source.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
            marks = ",".join("?" for _ in rows.description)
            dest.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)

    def restore(self, manifest_path, target_path):
        """manifest_path 为迁移清单；target_path 为恢复旧库路径；按清单哈希验证后原子写入。"""
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        target = Path(target_path).resolve()
        if target.exists() and not self.overwrite:
            raise FileExistsError(str(target))
        inventory = Path(manifest["inventory"])
        commands = Path(manifest["commands"])
        inputs = (inventory, commands, Path(manifest["source"]), Path(manifest_path))
        if target.exists() and any(path.exists() and target.samefile(path) for path in inputs):
            raise ValueError("恢复目标不能覆盖源库或拆分产物")
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            tmp = Path(temp) / target.name
            with SqlDatabase(tmp).session() as dest:
                for source_path, tables in ((inventory, self.INVENTORY_TABLES),
                                            (commands, self.COMMAND_TABLES)):
                    with SqlDatabase(source_path, read_only=True).snapshot() as source:
                        self._copy_tables(source, dest, tables)
            with SqlDatabase(tmp, read_only=True).snapshot() as restored:
                for table in self.INVENTORY_TABLES + self.COMMAND_TABLES:
                    count, digest = self._table_digest(restored, table)
                    expected = manifest["checks"][table]
                    if (count, digest) != (expected["sourceRows"], expected["sourceHash"]):
                        raise ValueError("恢复表校验失败：" + table)
            os.replace(tmp, target)
        return {"target": str(target), "verified": True,
                "sha256": self._file_hash(target), "sourceSha256": manifest.get("sourceSha256")}

    def _checks(self, source, inventory, commands):
        """source/inventory/commands 为源库和两个临时拆分库；返回逐表校验结果。"""
        result = {}
        for target, tables in ((inventory, self.INVENTORY_TABLES), (commands, self.COMMAND_TABLES)):
            with SqlDatabase(target, read_only=True).snapshot() as db:
                for table in tables:
                    source_count, left = self._table_digest(source, table)
                    target_count, right = self._table_digest(db, table)
                    ok = (source_count, left) == (target_count, right)
                    result[table] = {"sourceRows": source_count, "targetRows": target_count,
                                     "sourceHash": left, "targetHash": right, "ok": ok}
                    if not ok:
                        raise ValueError("表校验失败：" + table)
        return result

    @staticmethod
    def _table_digest(db, table):
        """db 为数据库连接，table 为固定表名；逐行计算旧版 JSON 数组的摘要和行数。"""
        digest = hashlib.sha256(b"[")
        count = 0
        for count, row in enumerate(db.execute(f'SELECT * FROM "{table}" ORDER BY rowid'), 1):
            if count > 1:
                digest.update(b",")
            payload = json.dumps(list(row), ensure_ascii=False, default=str, separators=(",", ":"))
            digest.update(payload.encode("utf-8"))
        digest.update(b"]")
        return count, digest.hexdigest()

    @staticmethod
    def _file_hash(path):
        """path 为文件；分块计算 SHA-256。"""
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

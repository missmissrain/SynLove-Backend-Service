"""功能：离线合并旧云端 provider 与密钥，删除第二份登记。
实现：预览时拒绝地址、协议及凭据冲突；应用前备份原字节，回读失败逐文件精确恢复。
注册参数：--hub-config、--models-config、--secrets、--legacy-secrets 为显式文件；--apply 默认关闭。
运行前须停止使用这些配置的 Models 实例；仅配置所有者执行，不读取 Core 凭据。
"""
import argparse
import copy
import json
import hashlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(os.environ.get("SYNLOVE_AGENT_ROOT") or
                           (Path(__file__).resolve().parents[2] / "personal-agent")).resolve()))
from kernel.storage.AtomicJson import AtomicJson
from kernel.transport.HttpJson import split_url


class MigrateModelProviders:
    """把旧代理配置迁入模型唯一目录，不猜测任何模型标识。"""

    def __init__(self, hub_config, models_config, secrets, legacy_secrets):
        """四个参数为显式配置路径；目标与旧文件不得重叠。"""
        self.paths = [Path(item).resolve() for item in (hub_config, models_config, secrets, legacy_secrets)]
        if len(set(self.paths)) != 4:
            raise ValueError("模型迁移文件不得重叠")

    def plan(self):
        """无参数；返回迁移内容及原始字节，只在内存持有密钥，预览不落盘。"""
        raw = [path.read_bytes() if path.is_file() else None for path in self.paths]
        if raw[0] is None or raw[1] is None:
            raise ValueError("缺少模型目录或 Hub 配置")
        values = [json.loads(item.decode("utf-8-sig")) if item is not None else {} for item in raw]
        if any(not isinstance(item, dict) for item in values):
            raise ValueError("迁移配置必须为对象")
        hub, models, secrets, legacy = copy.deepcopy(values)
        providers = models.setdefault("providers", {})
        old = (hub.get("cloud") or {}).get("providers") or {}
        keys = legacy.get("providers") or {}
        if any(not isinstance(item, dict) for item in (providers, old, keys, secrets.get("providers", {}))):
            raise ValueError("provider 表必须为对象")
        for name in sorted(set(old) | set(keys) | {name for name, item in providers.items() if item.get("apiKey")}):
            source, item = old.get(name) or {}, providers.get(name)
            if not isinstance(source, dict) or not isinstance(item, dict) or not item.get("models"):
                raise ValueError("请先在模型目录登记 provider 与模型：" + name)
            for field, value in source.items():
                if field == "apiKey":
                    continue
                if field == "api":
                    value = {"responses": "openai-responses", "chat": "openai-completions"}.get(value, value)
                if field == "baseURL":
                    value = str(value).rstrip("/")
                    url = split_url(value)
                    if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment or url.username or url.password:
                        raise ValueError("旧模型地址无效")
                current = item.get(field)
                if field == "baseURL" and isinstance(current, str):
                    current = current.rstrip("/")
                if current is not None and current != value:
                    raise ValueError("provider 配置冲突：" + name + "." + field)
                item[field] = value
            target = secrets.setdefault("providers", {}).setdefault(name, {})
            incoming = (keys.get(name) or {}).copy()
            for value in (source.get("apiKey"), item.pop("apiKey", None)):
                if value:
                    if incoming.get("apiKey") not in (None, value):
                        raise ValueError("旧 provider 凭据冲突：" + name)
                    incoming["apiKey"] = value
            for field, value in incoming.items():
                if target.get(field) not in (None, value):
                    raise ValueError("provider 凭据冲突：" + name)
                target[field] = value
        if "cloud" in hub:
            hub["cloud"].pop("providers", None)
        legacy.pop("providers", None)
        result = [hub, models, secrets, legacy]
        changed = [index for index in range(4) if result[index] != values[index]]
        return result, raw, changed

    def execute(self, apply=False):
        """apply 默认假；校验后备份及写入，失败恢复原字节并继续抛出错误。"""
        values, raw, changed = self.plan()
        report = {"changed": bool(changed), "fileCount": len(changed), "applied": False}
        if not apply or not changed:
            return report
        folder = self.paths[0].parent / "备份" / ("ModelProvidersv1.0-" +
            datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f"))
        folder.mkdir(parents=True, exist_ok=False)
        for index in changed:
            if raw[index] is not None:
                AtomicJson.write_bytes(folder / (str(index) + ".json"), raw[index])
        AtomicJson.write(folder / "版本记录.json", {"version": "1.0", "files": [
            {"index": index, "path": str(self.paths[index]), "existed": raw[index] is not None,
             "sha256": hashlib.sha256(raw[index]).hexdigest() if raw[index] is not None else None,
             "migratedSha256": hashlib.sha256(json.dumps(values[index], ensure_ascii=False, indent=2).encode("utf-8")).hexdigest()}
            for index in changed]})
        try:
            for index in changed:
                AtomicJson.write(self.paths[index], values[index])
            for index in changed:
                if json.loads(self.paths[index].read_text(encoding="utf-8-sig")) != values[index]:
                    raise ValueError("迁移回读校验失败")
        except Exception:
            for index in changed:
                if raw[index] is None:
                    self.paths[index].unlink(missing_ok=True)
                else:
                    AtomicJson.write_bytes(self.paths[index], raw[index])
            raise
        return {**report, "applied": True, "backupName": folder.name}

    def restore(self, folder):
        """folder为本工具生成的备份；校验原件摘要、明确路径及当前迁移版本后逐字节回滚。"""
        folder = Path(folder).resolve()
        if folder.parent != self.paths[0].parent / "备份":
            raise ValueError("备份不属于当前迁移目录")
        records = json.loads((folder / "版本记录.json").read_text(encoding="utf-8"))["files"]
        restore = []
        for row in records:
            index = row["index"]
            if type(index) is not int or not 0 <= index < 4 or str(self.paths[index]) != row["path"]:
                raise ValueError("备份路径不匹配")
            data = (folder / (str(index) + ".json")).read_bytes() if row["existed"] else None
            if data is not None and hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError("备份内容校验失败")
            current = self.paths[index].read_bytes()
            if hashlib.sha256(current).hexdigest() != row["migratedSha256"]:
                raise ValueError("配置已有后续变更，拒绝覆盖回滚")
            restore.append((self.paths[index], data, current))
        try:
            for path, data, _ in restore:
                if data is None:
                    path.unlink()
                else:
                    AtomicJson.write_bytes(path, data)
        except Exception:
            for path, _, current in restore:
                AtomicJson.write_bytes(path, current)
            raise
        return {"restored": True, "fileCount": len(restore)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="离线迁移 Models provider，默认仅预览")
    for flag in ("hub-config", "models-config", "secrets", "legacy-secrets"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--restore", help="本次迁移备份目录；与 --apply 互斥")
    args = parser.parse_args()
    if args.restore and args.apply:
        parser.error("--restore 与 --apply 互斥")
    tool = MigrateModelProviders(args.hub_config, args.models_config, args.secrets, args.legacy_secrets)
    print(json.dumps(tool.restore(args.restore) if args.restore else tool.execute(args.apply), ensure_ascii=False))

"""功能：把模型出站节点的启动声明登记到 Models 私有配置。
实现：只写 service 中的节点入口、节点配置和统一服务目录路径；先备份再原子替换。
注册参数：--hub-config、--entry、--node-config、--service-config 必填；--project-root 默认相邻主仓；--apply 默认关闭，仅预览。
"""

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

class MigrateModelNodeConfig:
    """Models 的节点私有配置迁移入口，不触碰模型权重和 Hub 凭据。"""

    def __init__(self, hub_config, entry, node_config, service_config):
        """hub_config 为 ModelHub 配置；entry/node_config 为 Node 文件；service_config 为统一服务目录。"""
        self.path = Path(hub_config).resolve()
        self.values = {"outboundNodeEntry": str(Path(entry).resolve()),
                       "outboundNodeConfig": str(Path(node_config).resolve()),
                       "serviceConfigFile": str(Path(service_config).resolve())}
        for path in (self.path, *(Path(value) for value in self.values.values())):
            if not path.is_file():
                raise FileNotFoundError("模型节点迁移所需文件不存在：" + str(path))

    def plan(self):
        """无参数；只读检查 ModelHub 登记和节点 worker 的重复配置，返回脱敏摘要。"""
        data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("service"), dict):
            raise ValueError("ModelHub 配置缺少 service 对象")
        service = data["service"]
        changed = []
        for key, value in self.values.items():
            old = service.get(key)
            old_path = Path(old) if isinstance(old, str) else None
            if old_path and not old_path.is_absolute():
                old_path = self.path.parent.parent / old_path
            if old_path and old_path.resolve() != Path(value):
                raise ValueError("ModelHub 出站节点配置冲突：" + key)
            if old != value:
                service[key] = value
                changed.append(key)
        _, worker_fields = self.node_plan()
        return data, {"changed": bool(changed or worker_fields), "fields": sorted(changed),
                      "workerFields": sorted(worker_fields)}

    def node_plan(self):
        """无参数；从私有 Node 配置移除已由统一服务目录拥有的模型字段。"""
        path = Path(self.values["outboundNodeConfig"])
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("模型节点配置必须为 JSON 对象")
        workers = data.get("workers", {})
        if not isinstance(workers, dict):
            raise ValueError("模型节点 worker 表无效")
        changed = []
        for name in ("chat", "tts", "asr"):
            worker = workers.get(name)
            if worker is None:
                continue
            if not isinstance(worker, dict):
                raise ValueError("模型节点 worker 无效：" + name)
            for field in ("baseUrl", "model", "timeoutMs", "voice", "format", "apiKeyEnv"):
                if field in worker:
                    worker.pop(field)
                    changed.append(name + "." + field)
        return data, changed

    def apply(self):
        """无参数；备份两份私有配置，先迁 Node worker，再登记 ModelHub，并回读确认。"""
        from kernel.storage.AtomicJson import AtomicJson
        data, report = self.plan()
        if not report["changed"]:
            return report
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        folder = self.path.parent.parent / "备份" / ("ModelNodeConfigv1.0-" + stamp)
        folder.mkdir(parents=True, exist_ok=False)
        backup = folder / self.path.name
        shutil.copy2(self.path, backup)
        node_path = Path(self.values["outboundNodeConfig"])
        node_backup = folder / ("Node-" + node_path.name)
        shutil.copy2(node_path, node_backup)
        (folder / "备份记录.json").write_text(json.dumps(
            {"version": "1.0", "source": str(self.path), "backup": str(backup),
             "nodeSource": str(node_path), "nodeBackup": str(node_backup), "createdAt": stamp},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "版本说明.md").write_text("# Models 私有节点配置备份 v1.0\n", encoding="utf-8")
        node_data, node_fields = self.node_plan()
        try:
            if node_fields:
                AtomicJson.write(node_path, node_data)
            AtomicJson.write(self.path, data)
            if self.plan()[1]["changed"]:
                raise RuntimeError("ModelHub 节点配置回读校验失败")
        except BaseException:
            AtomicJson.write(self.path, json.loads(backup.read_text(encoding="utf-8-sig")))
            AtomicJson.write(node_path, json.loads(node_backup.read_text(encoding="utf-8-sig")))
            raise
        report["backup"] = str(backup)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hub-config", required=True)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--node-config", required=True)
    parser.add_argument("--service-config", required=True)
    parser.add_argument("--project-root", help="主项目源码根；默认后台仓库的相邻 personal-agent")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    project_root = Path(args.project_root).resolve() if args.project_root else Path(__file__).resolve().parents[2] / "personal-agent"
    if args.apply:
        if not (project_root / "kernel/storage/AtomicJson.py").is_file():
            parser.error("主项目公共存储层不存在，请指定 --project-root")
        sys.path.insert(0, str(project_root))
    migration = MigrateModelNodeConfig(args.hub_config, args.entry, args.node_config, args.service_config)
    result = migration.apply() if args.apply else migration.plan()[1]
    print(json.dumps(result, ensure_ascii=False))

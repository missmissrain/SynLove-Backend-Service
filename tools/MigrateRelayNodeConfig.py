"""功能：显式迁移后台出站节点配置中的退役业务能力。

实现：保留 Hub 身份与令牌，删除旧抓取、计划注册和插件端点副本；插件地址由统一服务目录注入。
注册参数：--config 为私有 node.json；--plugins-key-env 默认为 SYNLOVE_PLUGINS_API_KEY；--enable-weather 登记天气；--apply 默认关闭。
"""

import argparse
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path


class MigrateRelayNodeConfig:
    """只修改出站业务能力表，不改变私有 Hub 凭据或节点身份。"""

    RETIRED = frozenset(("crawlerCenter", "scheduler"))
    PLUGINS = frozenset(("webCollection", "video", "plugins"))

    def __init__(self, config, plugins_key_env="SYNLOVE_PLUGINS_API_KEY", enable_weather=False):
        """config 为私有配置；plugins_key_env 为鉴权变量；enable_weather 控制是否登记天气。"""
        self.config = Path(config).resolve()
        if not plugins_key_env or not plugins_key_env.replace("_", "").isalnum():
            raise ValueError("插件凭据环境变量名无效")
        self.key_env = plugins_key_env
        self.enable_weather = enable_weather

    def plan(self):
        """无参数；读取现有配置并返回脱敏的变更摘要及待写内容，不修改文件。"""
        data = json.loads(self.config.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("capabilities"), list) or not isinstance(data.get("workers"), dict):
            raise ValueError("节点配置缺少能力表或 worker 表")
        caps = data["capabilities"]
        workers = data["workers"]
        names = [row.get("name") for row in caps if isinstance(row, dict)]
        if len(names) != len(caps) or len(names) != len(set(names)):
            raise ValueError("节点能力表含无效或重复名称")
        removed = sorted((set(names) | set(workers)) & self.RETIRED)
        data["capabilities"] = [row for row in caps if row["name"] not in self.RETIRED]
        for name in self.RETIRED:
            workers.pop(name, None)
        changed = []
        if self.enable_weather and "plugins" not in names:
            if "plugins" in workers:
                raise ValueError("存在未登记的 plugins worker")
            data["capabilities"].append({"name": "plugins", "priority": 10, "concurrency": 4})
            workers["plugins"] = {}
            names.append("plugins")
        for name in self.PLUGINS & set(names):
            worker = workers.get(name)
            if not isinstance(worker, dict):
                raise ValueError("插件能力缺少 worker：" + name)
            previous = dict(worker)
            worker.update({"mode": "synlove-plugin", "apiKeyEnv": self.key_env})
            for field in ("baseUrl", "model", "timeoutMs", "voice", "format"):
                worker.pop(field, None)
            if worker != previous:
                changed.append(name)
        return data, {"removed": removed, "pluginsUpdated": sorted(changed), "changed": bool(removed or changed)}

    def apply(self):
        """无参数；停服后备份原配置并原子写入新能力表，返回不含凭据的结果。"""
        data, report = self.plan()
        if not report["changed"]:
            return report
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        folder = Path(__file__).resolve().parents[1] / "备份" / ("RelayNodeConfigv1.0-" + stamp)
        folder.mkdir(parents=True, exist_ok=False)
        backup = folder / self.config.name
        shutil.copy2(self.config, backup)
        (folder / "备份记录.json").write_text(json.dumps(
            {"version": "1.0", "source": str(self.config), "backup": str(backup), "createdAt": stamp},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "版本说明.md").write_text("# 业务出站节点私有配置备份 v1.0\n", encoding="utf-8")
        temp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.config.parent,
                                             prefix=".node-migrate-", suffix=".json", delete=False) as stream:
                temp = Path(stream.name)
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.config)
            report["backup"] = str(backup)
            return report
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--plugins-key-env", default="SYNLOVE_PLUGINS_API_KEY")
    parser.add_argument("--enable-weather", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    migration = MigrateRelayNodeConfig(args.config, args.plugins_key_env, args.enable_weather)
    result = migration.apply() if args.apply else migration.plan()[1]
    print(json.dumps(result, ensure_ascii=False))

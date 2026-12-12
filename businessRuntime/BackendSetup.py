"""功能：初始化迁移期后台出站节点所需的连接配置。
实现：只建立出站节点缺失的 Hub 身份配置；服务目录由主项目唯一维护。
注册参数：--existing-node-config 可复用服务器已有节点资料；默认不安装依赖。
"""

import argparse
import json
from pathlib import Path


class BackendSetup:
    """仅建立出站节点的首次接入配置。"""

    def __init__(self, root=None):
        """root为businessRuntime目录；默认使用当前脚本所在目录。"""
        self.root = Path(root or Path(__file__).resolve().parent)

    def initialize_files(self, node_config=None):
        """node_config为可选既有节点配置路径；不会修改既有节点或覆盖业务数据库。"""
        relay = self.root.parent / "relayNode"
        target = relay / "config" / "node.json"
        if not target.exists():
            value = json.loads((relay / "config" / "node.example.json").read_text(encoding="utf-8-sig"))
            if node_config:
                old = json.loads(Path(node_config).read_text(encoding="utf-8-sig"))
                value["hubUrl"] = old["hubUrl"]
                value["token"] = old.get("token", "${RELAY_TOKEN}")
                value["nodeId"] = (old.get("nodeId") or "synlove-home") + "-business"
            target.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"initialized": True, "relayConfig": str(target)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--existing-node-config")
    args = parser.parse_args()
    print(json.dumps(BackendSetup().initialize_files(args.existing_node_config), ensure_ascii=False))

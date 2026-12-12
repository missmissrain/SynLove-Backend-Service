"""功能：由 Models 服务持有 chat、TTS、ASR 出站 Node 的进程生命周期。
实现：读取 Models 私有服务配置并调用共享 ManagedRelayNode；后台线程维护失败恢复，关闭仅回收本实例。
注册参数：root 为后台仓库根；service 为 modelHub 配置的 service 对象；secrets 为内存私有环境值，默认空；两个节点路径默认均不配置。
"""

import threading
from pathlib import Path

from kernel.process.ManagedRelayNode import ManagedRelayNode
from kernel.registry.ServiceCatalog import ServiceCatalog


class ModelNodeRuntime:
    """ModelHub 内的模型出站节点管理器，不接管外部节点。"""

    def __init__(self, root, service, secrets=None):
        """root 为后台仓库根；service 提供可选节点路径；secrets 为仅供本节点使用的内存凭据。"""
        self.root = Path(root).resolve()
        raw_entry = service.get("outboundNodeEntry") if isinstance(service, dict) else None
        raw_config = service.get("outboundNodeConfig") if isinstance(service, dict) else None
        if bool(raw_entry) != bool(raw_config):
            raise ValueError("Models 出站节点入口与配置须同时登记")
        self.node = None
        if raw_entry:
            raw_service = service.get("serviceConfigFile")
            if not isinstance(raw_service, str) or not raw_service.strip():
                raise ValueError("Models 出站节点须登记统一服务目录文件")
            service_file = Path(raw_service)
            service_file = service_file.resolve() if service_file.is_absolute() else (self.root / service_file).resolve()
            if not service_file.is_file():
                raise FileNotFoundError("Models 出站节点的统一服务目录不存在")
            catalog = ServiceCatalog(path=service_file)
            selected = {}
            for name in ("llm", "tts", "asr"):
                key = catalog.get_service(name).get("apiKeyEnv")
                if isinstance(key, str) and key and key in (secrets or {}):
                    selected[key] = secrets[key]
            entry = Path(raw_entry)
            config = Path(raw_config)
            entry = entry.resolve() if entry.is_absolute() else (self.root / entry).resolve()
            config = config.resolve() if config.is_absolute() else (self.root / config).resolve()
            self.node = ManagedRelayNode(self.root, entry, config,
                                         "model-outbound-node", {"chat", "tts", "asr"},
                                         {"SYNLOVE_SERVICE_CONFIG": str(service_file), **selected})
        self.stop = threading.Event()
        self.thread = None
        self.last_error = ""

    def start(self):
        """无参数；已登记时启动模型 Node 和独立维护线程，未登记时保持外部节点模式。"""
        if self.node is None:
            return False
        self.node.start()
        self.thread = threading.Thread(target=self.maintain, name="model-outbound-node", daemon=True)
        self.thread.start()
        return True

    def maintain(self):
        """无参数；周期检查本实例启动的 Node，崩溃达到上限后记录错误并停止重试。"""
        while not self.stop.wait(3):
            try:
                self.node.maintain()
                self.last_error = ""
            except Exception as exc:
                self.last_error = type(exc).__name__
                break

    def status(self):
        """无参数；返回节点配置与受管进程状态，不返回路径、令牌或完整错误。"""
        return {"configured": self.node is not None,
                "running": self.node.status()["running"] if self.node else None,
                "errorType": self.last_error or None}

    def close(self):
        """无参数；先停维护线程，再只回收本实例持有的模型节点进程。"""
        self.stop.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=5)
        if self.node:
            self.node.close()

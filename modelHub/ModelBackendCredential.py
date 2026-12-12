"""功能：由 Models 服务独占保存后台服务访问凭据。
实现：使用模型配置目录的 secrets.json，锁内读改写并经 AtomicJson 原子保存。
注册参数：root 为后台仓库根；配置目录由 SYNLOVE_MODEL_CONFIG_DIR 或生产根定位。
"""

import json
from datetime import datetime, timezone
import shutil
import threading
from pathlib import Path

from kernel.storage.AtomicJson import AtomicJson
from kernel.registry.ProjectPaths import model_config_dir


class ModelBackendCredential:
    """后台服务凭据的唯一写入入口。"""

    def __init__(self, root, lock=None):
        """root 为后台仓库根；lock 与模型配置管理共享，构造时不读取凭据。"""
        self.root = Path(root)
        self.lock = lock or threading.RLock()

    def _path(self):
        """无参数；返回模型服务所有的凭据文件路径。"""
        return model_config_dir(self.root) / "secrets.json"

    def _read(self):
        """无参数；读取现有凭据，缺失返回空对象，损坏时明确失败。"""
        try:
            value = json.loads(self._path().read_text("utf-8-sig"))
        except FileNotFoundError:
            return {}
        if not isinstance(value, dict):
            raise ValueError("模型凭据文件必须为对象")
        return value

    def current(self):
        """无参数；仅供回环服务调用方取后台访问密钥，绝不写入日志。"""
        with self.lock:
            section = self._read().get("backendService") or {}
            if not isinstance(section, dict):
                raise ValueError("后台凭据配置必须为对象")
            key = section.get("apiKey") or ""
            if not isinstance(key, str):
                raise ValueError("后台密钥必须为字符串")
            return {"ok": True, "hasApiKey": bool(key), "apiKey": key}

    def update(self, body):
        """body 提供 apiKey 字符串或 clearApiKey=true；只修改后台访问凭据。"""
        key = body.get("apiKey")
        clear = body.get("clearApiKey") is True
        if clear == bool(key) or (key is not None and
                                 (not isinstance(key, str) or len(key) > 4096 or "\n" in key or "\r" in key)):
            raise ValueError("须且只能提交有效 apiKey 或 clearApiKey")
        with self.lock:
            data = self._read()
            section = data.get("backendService") or {}
            if not isinstance(section, dict):
                raise ValueError("后台凭据配置必须为对象")
            data["backendService"] = {**section, "apiKey": "" if clear else key}
            path = self._path()
            if path.is_file():
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
                shutil.copy2(path, path.with_name(path.name + ".bak-" + stamp))
            AtomicJson.write(path, data)
            return {"ok": True, "hasApiKey": not clear}

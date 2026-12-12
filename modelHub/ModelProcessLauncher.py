"""模型进程启动器。

功能：按 ModelHub 登记的固定启动声明启动 ASR、TTS 或 LLM 服务。
实现：只通过共享 ProcessManager 管理进程，并限制脚本位于模型仓内。
注册参数：root 为后台模型仓根目录；launch 声明须显式提供 pythonEnv 和 script，
startupSeconds 默认 20 秒，环境变量中的解释器路径由部署者配置。
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from kernel.process.ProcessManager import ProcessManager
from kernel.process.ProcessSpec import ProcessSpec


class ModelProcessLauncher:
    """持有 ModelHub 启动的模型子进程，不接管外部进程。"""

    def __init__(self, root):
        """root 为后台模型仓根目录；创建受管进程表但不启动模型。"""
        self.root = Path(root).resolve()
        self.process = ProcessManager(self.root)

    def start(self, item):
        """item 为模型登记；校验固定启动声明并返回新进程的 PID 与启动期限。"""
        launch = item.get("launch")
        if not isinstance(launch, dict):
            return {"ok": False, "error": "模型服务离线且未配置受管启动"}
        name = str(item.get("name", ""))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name):
            return {"ok": False, "error": "模型登记名无效"}
        env_key = str(launch.get("pythonEnv", ""))
        executable = os.environ.get(env_key, "") if env_key.startswith("SYNLOVE_") else ""
        if not executable or not Path(executable).is_file():
            return {"ok": False, "error": "模型解释器未配置或不存在", "pythonEnv": env_key}
        relative = launch.get("script", "")
        if not isinstance(relative, str) or not relative:
            return {"ok": False, "error": "模型启动脚本未配置"}
        script = (self.root / relative).resolve()
        if not script.is_relative_to(self.root) or not script.is_file():
            return {"ok": False, "error": "模型启动脚本不存在或越界"}
        args = launch.get("args", [])
        if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
            return {"ok": False, "error": "模型启动参数无效"}
        if "{model}" in args:
            paths = launch.get("modelPaths", [])
            if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
                return {"ok": False, "error": "模型权重路径无效"}
            model = next((path for raw in paths if
                          (path := (self.root / raw).resolve()).exists() and
                          (path.is_file() or (path.is_dir() and (path / "config.json").is_file()))), None)
            if model is None:
                return {"ok": False, "error": "受管模型权重不存在"}
            args = [str(model) if arg == "{model}" else arg for arg in args]
        try:
            seconds = float(launch.get("startupSeconds", 20))
        except (TypeError, ValueError):
            return {"ok": False, "error": "模型启动期限无效"}
        if not 1 <= seconds <= 60:
            return {"ok": False, "error": "模型启动期限无效"}
        env = dict(os.environ)
        agent_root = env.get("SYNLOVE_AGENT_ROOT", "")
        if agent_root:
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (agent_root, env.get("PYTHONPATH", ""))))
        spec = ProcessSpec("model-" + name, [executable, str(script), *args],
                           cwd=self.root, env=env)
        pid = self.process.ensure(spec)
        return {"ok": True, "pid": pid, "deadline": time.monotonic() + seconds,
                "process": spec.name}

    def status(self, name):
        """name 为模型登记名；返回本启动器持有的进程状态。"""
        return self.process.status("model-" + name)

    def stop(self, name):
        """name 为模型登记名；仅结束本启动器创建且仍由其持有的进程。"""
        return self.process.stop("model-" + name)

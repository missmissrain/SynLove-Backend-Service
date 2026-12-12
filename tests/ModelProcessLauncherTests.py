"""ModelHub 受管进程启动边界契约。

功能：拒绝未登记的解释器、越界脚本和缺失权重。
实现：临时模型仓与环境覆盖，不启动真实模型或下载权重。
注册参数：无，由统一回归阶段运行。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modelHub.ModelProcessLauncher import ModelProcessLauncher


class ModelProcessLauncherTests(unittest.TestCase):
    """验证受管启动输入先校验再交给进程层。"""

    def test_requires_registered_python_and_local_script(self):
        """无参数；解释器缺失或脚本越界时不创建进程。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            launcher = ModelProcessLauncher(root)
            item = {"name": "asr-whisper", "launch": {"pythonEnv": "SYNLOVE_ASR_PYTHON",
                    "script": "../outside.py", "args": []}}
            with patch.dict(os.environ, {"SYNLOVE_ASR_PYTHON": ""}):
                self.assertFalse(launcher.start(item)["ok"])
            with patch.dict(os.environ, {"SYNLOVE_ASR_PYTHON": os.sys.executable}):
                self.assertFalse(launcher.start(item)["ok"])
            self.assertFalse(launcher.status("asr-whisper")["running"])

    def test_missing_weight_does_not_spawn(self):
        """无参数；模型路径不存在时不运行已登记脚本。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "serve.py"
            script.write_text("pass\n", encoding="utf-8")
            launcher = ModelProcessLauncher(root)
            item = {"name": "llm-gemma", "launch": {"pythonEnv": "SYNLOVE_LLM_PYTHON",
                    "script": "serve.py", "args": ["--model", "{model}"],
                    "modelPaths": ["missing.gguf"]}}
            with patch.dict(os.environ, {"SYNLOVE_LLM_PYTHON": os.sys.executable}):
                self.assertFalse(launcher.start(item)["ok"])
            self.assertFalse(launcher.status("llm-gemma")["running"])

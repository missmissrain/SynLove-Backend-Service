"""模型服务安装与前台启动入口。

功能：从后台模型仓的唯一安装清单选择 ASR、TTS 或 LLM。
实现：委托 ModelServiceInstaller，不在脚本内重复进程与下载逻辑。
注册参数：命令行服务名必填；--plan 只显示计划，--install-only 只安装。
"""

import os
import sys
from pathlib import Path

agent_root = os.environ.get("SYNLOVE_AGENT_ROOT", "")
if not agent_root or not (Path(agent_root) / "kernel/process/ProcessManager.py").is_file():
    raise SystemExit("SYNLOVE_AGENT_ROOT 必须指向同版本主仓共享内核")
sys.path.insert(0, str(Path(agent_root).resolve()))

from modelHub.ModelServiceInstaller import ModelServiceInstaller


if __name__ == "__main__":
    raise SystemExit(ModelServiceInstaller().run_cli())

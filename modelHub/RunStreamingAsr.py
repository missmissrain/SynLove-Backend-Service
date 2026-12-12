"""功能：启动 Models 持有的流式 ASR WebSocket 服务。
实现：从 ModelHub 固定启动参数和部署环境读取端口与权重目录，不读取业务服务配置。
注册参数：--port 必填，--host 默认 127.0.0.1；SYNLOVE_STREAMING_ASR_MODEL_DIR 必填。
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from modelHub.StreamingAsrServer import StreamingAsrServer  # noqa: E402


def main():
    """无参数；校验受管启动声明及模型目录后运行唯一流式 ASR 实例。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost"):
        parser.error("流式 ASR 只允许本机回环监听")
    model = os.environ.get("SYNLOVE_STREAMING_ASR_MODEL_DIR", "")
    if not model:
        parser.error("SYNLOVE_STREAMING_ASR_MODEL_DIR 未设置")
    folder = Path(os.path.expandvars(model)).resolve()
    if not folder.is_dir():
        parser.error("流式 ASR 模型目录不存在")
    StreamingAsrServer(host=args.host, port=args.port, model_dir=folder).serve_forever()


if __name__ == "__main__":
    main()

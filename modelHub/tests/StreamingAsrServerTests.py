"""功能：验证流式 ASR 服务的配置入口边界。
实现：使用最小依赖替身检查缺少端口或模型目录时立即失败，避免隐藏运行时回退。
注册参数：无；测试通过临时模块替身运行，不加载真实 ASR 权重。
"""
import sys
import types
import unittest
from unittest.mock import patch


class StreamingAsrServerTests(unittest.TestCase):
    """验证流式 ASR 必须显式接收模型服务配置。"""

    def test_missing_port_fails_explicitly(self):
        """port 缺失时应立即报错，不回退到隐藏端口。"""
        fake = types.ModuleType("sherpa_onnx")
        with patch.dict(sys.modules, {"sherpa_onnx": fake}):
            from modelHub.StreamingAsrServer import StreamingAsrServer
            with self.assertRaisesRegex(ValueError, "端口必须"):
                StreamingAsrServer(model_dir="runtime/asr")

    def test_missing_model_directory_fails_explicitly(self):
        """model_dir 缺失时应立即报错，不延迟到首次请求。"""
        fake = types.ModuleType("sherpa_onnx")
        with patch.dict(sys.modules, {"sherpa_onnx": fake}):
            from modelHub.StreamingAsrServer import StreamingAsrServer
            with self.assertRaisesRegex(ValueError, "模型目录必须"):
                StreamingAsrServer(port=10095)


if __name__ == "__main__":
    unittest.main()

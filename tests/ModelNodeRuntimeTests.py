"""功能：验证模型出站节点归 Models 服务持有。
实现：临时目录与受管进程替身检查服务目录注入、能力隔离和生命周期；不连接真实 Hub。
注册参数：无；节点和目录均由临时夹具提供。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from modelHub.ModelNodeRuntime import ModelNodeRuntime


class ModelNodeRuntimeTests(unittest.TestCase):
    """模型节点只读取已登记目录，且随 ModelHub 启停。"""

    def test_requires_service_directory_for_managed_model_node(self):
        """无参数；配置了模型 Node 却没提供统一服务目录时明确失败。"""
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "统一服务目录"):
                ModelNodeRuntime(folder, {"outboundNodeEntry": "entry.js", "outboundNodeConfig": "node.json"})

    def test_managed_node_receives_directory_and_closes_owned_process(self):
        """无参数；模型节点只注册 chat/TTS/ASR 并注入服务目录，关闭只回收本实例。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entry = root / "relayNode/dist/tools/startNode.js"
            entry.parent.mkdir(parents=True)
            entry.write_text("", encoding="utf-8")
            node = root / "modelNode.json"
            node.write_text(json.dumps({"capabilities": [{"name": "chat"}],
                                        "workers": {"chat": {"mode": "gemma"}}}), encoding="utf-8")
            catalog = root / "serviceConfig.json"
            catalog.write_text(json.dumps({"version": 1, "services": {
                "llm": {"baseURL": "http://127.0.0.1:8080/v1", "apiKeyEnv": "SYNLOVE_LLM_API_KEY", "model": "fixture-llm"},
                "tts": {"baseURL": "http://127.0.0.1:7862/v1", "apiKeyEnv": "SYNLOVE_TTS_API_KEY", "model": "fixture-tts"},
                "asr": {"baseURL": "http://127.0.0.1:8081/v1", "apiKeyEnv": "SYNLOVE_ASR_API_KEY", "model": "fixture-asr"}
            }}), encoding="utf-8")
            managed = Mock()
            with patch("modelHub.ModelNodeRuntime.ManagedRelayNode", return_value=managed) as constructor:
                runtime = ModelNodeRuntime(root, {"outboundNodeEntry": str(entry),
                                                  "outboundNodeConfig": str(node),
                                                  "serviceConfigFile": str(catalog)},
                                           {"SYNLOVE_LLM_API_KEY": "fixture-key", "OTHER_PRIVATE_KEY": "skip"})
                runtime.start()
                runtime.close()
            self.assertEqual(constructor.call_args.args[3:5],
                             ("model-outbound-node", {"chat", "tts", "asr"}))
            self.assertEqual(constructor.call_args.args[5]["SYNLOVE_SERVICE_CONFIG"], str(catalog))
            self.assertEqual(constructor.call_args.args[5]["SYNLOVE_LLM_API_KEY"], "fixture-key")
            self.assertNotIn("OTHER_PRIVATE_KEY", constructor.call_args.args[5])
            managed.start.assert_called_once()
            managed.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()

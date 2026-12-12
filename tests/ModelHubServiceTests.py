"""功能：验证独立 ModelHub HTTP 服务的管理协议。
实现：使用临时登记表和真实 ThreadingHTTPServer，不加载权重、不访问生产端口。
注册参数：无。
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from modelHub.ModelHubService import ModelHubHandler, ModelHubService


class ModelHubServiceTests(unittest.TestCase):
    """独立 8810 管理服务的 HTTP 回归。"""

    def setUp(self):
        """无参数；启动隔离配置的真实 HTTP 管理服务。"""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        config = self.root / "modelHub.json"
        config.write_text(json.dumps({
            "version": 1,
            "service": {"host": "127.0.0.1", "port": 8810, "protocol": 1},
            "models": [],
        }), encoding="utf-8")
        ModelHubHandler.hub = ModelHubService(self.root, config)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHubHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_port

    def tearDown(self):
        """无参数；关闭隔离 HTTP 服务并清理临时目录。"""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
        self.temp.cleanup()
        ModelHubHandler.hub = None

    def request(self, method, path, body=None):
        """method/path/body 为隔离 HTTP 请求参数；返回状态码和 JSON。"""
        raw = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, raw,
                                         {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_health_and_status_are_real_http_routes(self):
        """健康和状态接口返回 ModelHub 协议、显存快照及模型目录。"""
        status, health = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual((health["ok"], health["service"], health["protocol"]), (True, "modelhub", 1))
        status, snapshot = self.request("GET", "/v1/gpu/status")
        self.assertEqual(status, 200)
        self.assertIn("models", snapshot)

    def test_readiness_is_a_modelhub_http_query(self):
        """无参数；控制台可通过 ModelHub HTTP 查询模型服务就绪状态。"""
        hub = ModelHubHandler.hub
        model = {"name": "tts-breeze", "service": "tts", "enabled": True,
                 "weightPaths": ["missing.bin"], "healthUrl": "http://127.0.0.1:1/health"}
        with patch.object(hub.registry, "inventory", return_value=[model]), \
                patch.object(hub, "model_status", return_value={"serviceOnline": True, "loaded": True}):
            status, value = self.request("GET", "/v1/readiness?service=tts")
        self.assertEqual(status, 200)
        self.assertTrue(value["ok"])
        self.assertEqual(value["modelService"], "tts")

    def test_backend_credential_is_owned_by_models(self):
        """无参数；回环管理接口保存密钥且仅向服务调用方返回，其他密钥字段保持不变。"""
        folder = self.root / "modelConfig"
        folder.mkdir()
        path = folder / "secrets.json"
        path.write_text(json.dumps({"providers": {"fixture": {"apiKey": "other"}}}), "utf-8")
        with patch.dict(os.environ, {"SYNLOVE_MODEL_CONFIG_DIR": str(folder)}):
            status, saved = self.request("POST", "/v1/config/backend-credential", {"apiKey": "fixture-key"})
            self.assertEqual((status, saved["hasApiKey"]), (200, True))
            status, current = self.request("GET", "/v1/config/backend-credential")
            self.assertEqual((status, current["apiKey"]), (200, "fixture-key"))
            browser = urllib.request.Request(self.base + "/v1/config/backend-credential",
                                             headers={"Origin": "http://127.0.0.1:3082"})
            with self.assertRaises(urllib.error.HTTPError) as rejected:
                urllib.request.urlopen(browser, timeout=5)
            self.assertEqual(rejected.exception.code, 403)
            self.assertEqual(json.loads(path.read_text("utf-8"))["providers"]["fixture"]["apiKey"], "other")
            status, cleared = self.request("POST", "/v1/config/backend-credential", {"clearApiKey": True})
            self.assertEqual((status, cleared["hasApiKey"]), (200, False))
            self.assertTrue(list(folder.glob("secrets.json.bak-*")))

    def test_unknown_model_is_rejected_without_loading(self):
        """未登记模型的加载与卸载都返回冲突，不产生模型副作用。"""
        status, result = self.request("POST", "/v1/gpu/load", {"model": "unknown"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])
        status, result = self.request("POST", "/v1/gpu/unload", {"model": "unknown"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])

    def test_service_alias_load_resolves_unique_registered_model(self):
        """调用方 asr 服务名映射至 asr-whisper；不需要复制后端模型名称表。"""
        hub = ModelHubHandler.hub
        model = {"name": "asr-whisper", "service": "asr", "enabled": True,
                 "healthUrl": "http://127.0.0.1:1/health"}
        with patch.object(hub.registry, "models", return_value=[model]), \
                patch.object(hub, "model_status", return_value={"serviceOnline": True, "loaded": False}):
            status, result = self.request("POST", "/v1/gpu/load", {"model": "asr"})
            self.assertEqual(status, 200)
            self.assertTrue(result["ok"])
            self.assertEqual(result["mode"], "lazy")

    def test_wrong_health_identity_never_launches_second_process(self):
        """无参数；端口有响应但服务身份错误时不在同一端口启动模型。"""
        hub = ModelHubHandler.hub
        model = {"name": "asr-whisper", "service": "asr", "expectedService": "asr",
                 "enabled": True, "healthUrl": "http://127.0.0.1:1/health",
                 "launch": {"pythonEnv": "SYNLOVE_ASR_PYTHON", "script": "missing.py"}}
        with patch.object(hub.registry, "models", return_value=[model]), \
                patch.object(hub, "_request_json", return_value={
                    "httpStatus": 200, "ok": True, "service": "wrong", "protocol": 1}), \
                patch.object(hub.launcher, "start") as start:
            status, result = self.request("POST", "/v1/gpu/load", {"model": "asr"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])
        start.assert_not_called()

    def test_ambiguous_service_alias_is_rejected(self):
        """同一服务有多个启用模型时拒绝猜测；精确模型名仍然有效。"""
        hub = ModelHubHandler.hub
        models = [{"name": name, "service": "asr", "enabled": True}
                  for name in ("asr-whisper", "asr-other")]
        with patch.object(hub.registry, "models", return_value=models), \
                patch.object(hub, "model_status") as probe:
            status, result = self.request("POST", "/v1/gpu/load", {"model": "asr"})
            self.assertEqual(status, 409)
            self.assertFalse(result["ok"])
            probe.assert_not_called()
            self.assertEqual(hub._model("asr-whisper")["name"], "asr-whisper")

    def test_release_peers_excludes_canonical_target(self):
        """使用服务别名让位时不能把目标模型自身卸载。"""
        hub = ModelHubHandler.hub
        models = [{"name": "tts-breeze", "service": "tts", "enabled": True,
                   "resourceManaged": True, "healthUrl": "http://127.0.0.1:1/health"},
                  {"name": "llm-gemma", "service": "llm", "resourceManaged": True}]
        with patch.object(hub.registry, "models", return_value=models), \
                patch.object(hub, "unload", return_value={"ok": True}) as unload:
            status, result = self.request("POST", "/v1/gpu/release-peers", {"target": "tts"})
            self.assertEqual(status, 200)
            self.assertTrue(result["ok"])
            self.assertEqual(result["target"], "tts-breeze")
            unload.assert_called_once_with("llm-gemma")

    def test_managed_shutdown_stops_only_owned_models(self):
        """本机关闭入口先回收受管模型，再停止 ModelHub HTTP 服务。"""
        hub = ModelHubHandler.hub
        with patch.object(hub.registry, "models", return_value=[{"name": "llm-gemma"}]), \
                patch.object(hub.launcher, "status", return_value={"running": True}), \
                patch.object(hub.launcher, "stop", return_value=True) as stop:
            status, value = self.request("POST", "/shutdown", {})
            self.assertEqual(status, 200)
            self.assertEqual(value["stoppedModels"], ["llm-gemma"])
            stop.assert_called_once_with("llm-gemma")
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())


if __name__ == "__main__":
    unittest.main()

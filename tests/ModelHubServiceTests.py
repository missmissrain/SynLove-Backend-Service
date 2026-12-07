"""功能：验证独立 ModelHub HTTP 服务的管理协议。
实现：使用临时登记表和真实 ThreadingHTTPServer，不加载权重、不访问生产端口。
注册参数：无。
"""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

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

    def test_unknown_model_is_rejected_without_loading(self):
        """未登记模型的加载与卸载都返回冲突，不产生模型副作用。"""
        status, result = self.request("POST", "/v1/gpu/load", {"model": "unknown"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])
        status, result = self.request("POST", "/v1/gpu/unload", {"model": "unknown"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()

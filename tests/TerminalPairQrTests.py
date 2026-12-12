"""功能：验证终端配对二维码由终端服务生成并通过鉴权管理接口返回。
实现：回环 HTTP 桩模拟配对包，核对安卓二维码、其他终端文件和未授权拒绝。
注册参数：无；使用随机本机端口与模拟接入包，不读生产凭据。
"""
import base64
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "personal-agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "terminal-pc"))
from terminalService.fleetService.TerminalAdminHandler import TerminalAdminHandler
from kernel.transport.HttpJson import JsonHttpClient


class TerminalPairQrTests(unittest.TestCase):
    """配对包的真实 HTTP 回路和鉴权边界。"""

    def setUp(self):
        """无参数；建立回环终端管理接口与模拟配对服务。"""
        self.bundle = {"kind": "android", "transport": "direct", "deviceId": "phone-fixture",
                       "relayToken": "fixture-secret", "protocol": "synlove-terminal-v1"}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), TerminalAdminHandler)
        self.server.token = "fixture-admin"
        self.server.manager = Mock()
        self.server.manager.pairing_bundle.return_value = self.bundle
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = JsonHttpClient("http://127.0.0.1:%d" % self.server.server_port,
                                     token="fixture-admin")

    def tearDown(self):
        """无参数；关闭回环管理服务。"""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_android_pair_returns_original_bundle_and_png(self):
        """安卓 direct 配对时返回完整接入包和可显示的 PNG。"""
        value = self.client.request_json("POST", "/v1/pair", {"deviceId": "phone-fixture"})
        self.assertEqual(value["bundle"], self.bundle)
        self.assertEqual(value["expiresSeconds"], 600)
        self.assertTrue(base64.b64decode(value["qrImage"].split(",", 1)[1]).startswith(
            b"\x89PNG\r\n\x1a\n"))
        self.server.manager.pairing_bundle.assert_called_once_with({"deviceId": "phone-fixture"})

    def test_other_pair_keeps_downloadable_bundle(self):
        """Windows 配对仍只交付接入包，不生成无用二维码。"""
        self.server.manager.pairing_bundle.return_value = {**self.bundle, "kind": "windows"}
        value = self.client.request_json("POST", "/v1/pair", {"deviceId": "pc-fixture"})
        self.assertEqual(value["bundle"]["kind"], "windows")
        self.assertNotIn("qrImage", value)

    def test_unauthorized_pair_does_not_create_bundle(self):
        """未授权请求不生成配对码，也不返回二维码。"""
        status, raw = JsonHttpClient("http://127.0.0.1:%d" % self.server.server_port).request_response(
            "POST", "/v1/pair", json.dumps({"deviceId": "phone-fixture"}).encode(), accept_errors=True)
        self.assertEqual(status, 401)
        self.assertNotIn("fixture-secret", raw.decode("utf-8"))
        self.server.manager.pairing_bundle.assert_not_called()

    def test_public_health_identifies_only_new_instance(self):
        """无参数；无凭据健康请求仅暴露非敏感身份，旧实例不能冒充独立终端。"""
        public = JsonHttpClient("http://127.0.0.1:%d" % self.server.server_port)
        self.assertEqual(public.request_json("GET", "/health"), {
            "ok": True, "service": "terminal", "protocol": 1, "owner": "legacy"})
        self.server.owner = "terminalService"
        self.assertEqual(public.request_json("GET", "/health")["owner"], "terminalService")
        self.assertEqual(public.request_response("GET", "/v1/health", accept_errors=True)[0], 401)


if __name__ == "__main__":
    unittest.main()

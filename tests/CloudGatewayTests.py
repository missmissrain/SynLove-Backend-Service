"""功能：验证 ModelHub 云端反代经公共流式 HTTP 客户端转发。"""
import io
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from modelHub.CloudGateway import CloudGateway
from modelHub.ModelConfigStore import ModelConfigStore
from unittest.mock import patch
import os


class CloudGatewayTests(unittest.TestCase):
    """验证 JSON 与 SSE 上游的真实 HTTP 转发边界。"""

    def test_proxy_uses_stream_response_for_sse(self):
        """无参数；云端 SSE 响应经公共客户端逐块写回调用方。"""
        class Upstream(BaseHTTPRequestHandler):
            """隔离上游模型服务。"""
            def do_POST(self):
                """无参数；返回固定 SSE 数据。"""
                body = b"data: ok\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                """无参数；测试不输出访问日志。"""
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "modelConfig.json").write_text(json.dumps({"providers": {
                    "fixture": {"baseURL": "http://127.0.0.1:%d/v1" % server.server_port,
                                "models": [{"id": "fixture"}]}}}), encoding="utf-8")
                with patch.dict(os.environ, {"SYNLOVE_MODEL_CONFIG_DIR": folder}):
                    gateway = CloudGateway(root, {"cloud": {"enabled": True}}, ModelConfigStore(root))

                class Handler:
                    """隔离 ModelHub 调用方。"""
                    command = "POST"
                    path = "/_model/fixture/chat/completions"
                    client_address = ("127.0.0.1", 1)
                    headers = {"Content-Type": "application/json", "Accept": "text/event-stream",
                               "Content-Length": str(len(json.dumps({"model": "fixture"}).encode("utf-8"))),
                               "Host": "127.0.0.1"}
                    rfile = io.BytesIO(json.dumps({"model": "fixture"}).encode("utf-8"))
                    wfile = io.BytesIO()

                    def send_response(self, code):
                        """code为上游状态码；保存到测试对象。"""
                        self.code = code

                    def send_header(self, key, value):
                        """key/value为响应头；保存到测试对象。"""
                        setattr(self, "header_" + key.lower().replace("-", "_"), value)

                    def end_headers(self):
                        """无参数；结束响应头。"""
                        return

                handler = Handler()
                with patch.dict(os.environ, {"SYNLOVE_MODEL_CONFIG_DIR": folder}):
                    self.assertTrue(gateway.handle(handler))
                self.assertEqual(handler.code, 200)
                self.assertEqual(handler.wfile.getvalue(), b"data: ok\n\n")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()

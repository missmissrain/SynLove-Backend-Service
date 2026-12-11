"""功能：提供模型推理跨 HTTP 回归的隔离上游。
实现：保存收到的路径、鉴权和 JSON，按协议返回固定文本；不访问真实模型。
注册参数：reply 为输出文本，received 为请求记录；测试前清空。
"""
import json
from http.server import BaseHTTPRequestHandler


class ModelInferenceUpstream(BaseHTTPRequestHandler):
    """同时模拟 Responses 与 Chat Completions 的本机上游。"""

    reply = "测试模型结果"
    received = []
    fail_models = set()

    def do_POST(self):
        """无参数；记录请求并按路径返回对应模型协议。"""
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        self.received.append({"path": self.path, "auth": self.headers.get("Authorization"),
                              "body": body})
        if body.get("model") in self.fail_models:
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.endswith("/responses"):
            result = {"output": [{"type": "message", "content": [
                {"type": "output_text", "text": self.reply}]}]}
        else:
            result = {"choices": [{"message": {"content": self.reply}}]}
        raw = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, _format, *_args):
        """不输出测试请求日志。"""
        return

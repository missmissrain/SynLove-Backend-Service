"""功能：验证模型目录和凭据只由 ModelHub HTTP 修改。
实现：临时配置和回环服务覆盖脱敏读取、写入、回滚、非法参数及跨源拒绝。
注册参数：SYNLOVE_MODEL_CONFIG_DIR 指向测试目录；不访问生产模型配置。
"""
import json
import base64
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from kernel.storage.AtomicJson import AtomicJson
from modelHub.ModelHubService import ModelHubHandler, ModelHubService
from ModelInferenceUpstream import ModelInferenceUpstream
from services.ModelHubGateway import ModelHubGateway
from presenceAgent.PresenceModelClient import PresenceModelClient
from screenInitiative.screenModel import ScreenModel


class ModelConfigApiTests(unittest.TestCase):
    """模型配置的真实 HTTP 管理契约。"""

    def setUp(self):
        """无参数；创建隔离配置及随机端口的 ModelHub。"""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "models"
        self.config.mkdir()
        (self.config / "modelConfig.json").write_text(json.dumps({
            "providers": {"fixture": {"baseURL": "https://model.example/v1", "models": [
                {"id": "alpha", "name": "Alpha", "input": ["text"]}]}},
            "defaultModel": {"provider": "fixture", "model": "alpha"},
            "failover": {"enabled": True, "order": [{"provider": "fixture", "model": "alpha"}]},
            "other": "preserve"}), encoding="utf-8")
        (self.config / "secrets.json").write_text(json.dumps({
            "providers": {"fixture": {"apiKey": "old-fixture-key"}},
            "weixin": {"token": "other-owner-token"}}), encoding="utf-8")
        self.env = patch.dict(os.environ, {"SYNLOVE_MODEL_CONFIG_DIR": str(self.config)})
        self.env.start()
        (self.root / "modelHub.json").write_text(json.dumps({"version": 1, "models": []}), encoding="utf-8")
        ModelHubHandler.hub = ModelHubService(self.root, self.root / "modelHub.json")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHubHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_port

    def tearDown(self):
        """无参数；释放服务、环境与临时目录。"""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        ModelHubHandler.hub = None
        self.env.stop()
        self.temp.cleanup()

    def request(self, method, route, body=None, headers=None):
        """method/route/body/headers 为回环 HTTP 请求；返回状态码和 JSON。"""
        raw = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + route, raw,
                                         {"Content-Type": "application/json", **(headers or {})}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_read_and_update_model_config_without_exposing_keys(self):
        """目录响应脱敏；默认模型与窗口写入后再读可见。"""
        status, catalog = self.request("GET", "/v1/config/models")
        self.assertEqual(status, 200)
        self.assertNotIn("old-fixture-key", json.dumps(catalog))
        self.assertNotIn("other-owner-token", json.dumps(catalog))
        self.assertEqual(catalog["default"]["model"], "alpha")
        self.assertEqual(self.request("GET", "/v1/config/failover")[1]["order"], ["fixture/alpha"])
        status, saved = self.request("POST", "/v1/config/context-window",
                                     {"provider": "fixture", "model": "alpha", "tokens": 32000})
        self.assertEqual(status, 200)
        self.assertEqual(saved["contextWindow"], 32000)
        status, saved = self.request("POST", "/v1/config/default",
                                     {"provider": "fixture", "model": "alpha"})
        self.assertEqual(status, 200)
        self.assertEqual(saved["default"], {"provider": "fixture", "model": "alpha"})
        self.assertEqual(self.request("GET", "/v1/config/models")[1]["providers"][0]
                         ["models"][0]["contextWindow"], 32000)

    def test_sdk_proxy_stream_paths_credentials_and_rotation(self):
        """经真实 ModelHub HTTP 验证 SSE、取消、Anthropic 和凭据轮换。"""
        from kernel.transport.HttpJson import JsonHttpClient
        received = []

        class Upstream(BaseHTTPRequestHandler):
            """随机端口上游；接收两种 SDK 协议并返回可验证字节。"""
            def do_POST(self):
                """无参数；记录请求路径及请求头，返回 SSE 或 JSON。"""
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                received.append((self.command, self.path, dict(self.headers), raw))
                stream = "/responses" in self.path
                error = self.path.endswith("/fail")
                data = b"data: first\n\ndata: second\n\n" if stream else (
                    b'{"error":"fixture-private-error"}' if error else b'{"ok":true}')
                self.send_response(429 if error else 200)
                self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                for index in range(0, len(data), 5):
                    self.wfile.write(data[index:index + 5])
                    self.wfile.flush()

            do_GET = do_POST
            do_DELETE = do_POST
            do_PUT = do_POST

            def log_message(self, *_args):
                """_args 为访问日志；测试不打印请求。"""
                return

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        client = JsonHttpClient(self.base, timeout=4, proxy=False, redirect=False)
        path = self.config / "modelConfig.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["providers"]["fixture"].update({"baseURL": "http://127.0.0.1:%d/v1" % upstream.server_port,
                                           "api": "openai-responses"})
        path.write_text(json.dumps(cfg), encoding="utf-8")
        try:
            for method, suffix in (("POST", "/responses?mode=fast"), ("GET", "/tasks/one"),
                                   ("DELETE", "/tasks/one"), ("PUT", "/tasks/one")):
                status, raw = client.request_response(method, "/_model/fixture" + suffix,
                    b'{"model":"alpha"}', headers={"Content-Type": "application/json",
                    "Authorization": "Bearer fixture-caller"}, accept_errors=True)
                self.assertEqual(status, 200)
                if method == "POST":
                    self.assertEqual(raw, b"data: first\n\ndata: second\n\n")
                self.assertEqual(received[-1][:2], (method, "/v1" + suffix))
                self.assertEqual(received[-1][2]["Authorization"], "Bearer old-fixture-key")
            cfg["providers"]["fixture"].update({"baseURL": "http://127.0.0.1:%d/anthropic" % upstream.server_port,
                                               "api": "anthropic-messages"})
            path.write_text(json.dumps(cfg), encoding="utf-8")
            (self.config / "secrets.json").write_text(json.dumps({
                "providers": {"fixture": {"apiKey": "rotated-fixture-key"}}}), encoding="utf-8")
            status, _ = client.request_response("POST", "/_model/fixture/v1/messages", b"{}",
                headers={"x-api-key": "fixture-caller", "anthropic-version": "2023-06-01"}, accept_errors=True)
            self.assertEqual(status, 200)
            headers = {key.lower(): value for key, value in received[-1][2].items()}
            self.assertEqual(received[-1][1], "/anthropic/v1/messages")
            self.assertEqual(headers["x-api-key"], "rotated-fixture-key")
            self.assertNotIn("authorization", headers)
            status, raw = client.request_response("POST", "/_model/fixture/fail", b"{}", accept_errors=True)
            self.assertEqual(status, 429)
            self.assertNotIn(b"fixture-private-error", raw)
            count = len(received)
            for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "same-origin"},
                            {"Host": "bad.example"}):
                self.assertEqual(client.request_response("POST", "/_model/fixture/responses", b"{}",
                                 headers=headers, accept_errors=True)[0], 403)
            self.assertEqual(client.request_response("GET", "/_model/missing/responses", accept_errors=True)[0], 404)
            self.assertEqual(client.request_response("GET", "/_model/fixture/%2e%2e/responses", accept_errors=True)[0], 400)
            self.assertEqual(len(received), count)
        finally:
            upstream.shutdown()
            upstream.server_close()
            thread.join(3)

    def test_proxy_delivers_first_event_before_upstream_finishes(self):
        """上游等待客户端收到首事件再结束；代理不能缓存整段后才返回。"""
        from kernel.transport.BinaryHttpClient import BinaryHttpClient
        release = threading.Event()

        class Upstream(BaseHTTPRequestHandler):
            """用事件屏障验证真实流式响应，没有定时假定网络已发送。"""
            def do_POST(self):
                """无参数；先发ack，收到测试释放事件后发final并关闭连接。"""
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"data: ack\n\n")
                self.wfile.flush()
                if release.wait(4):
                    self.wfile.write(b"data: final\n\n")

            def log_message(self, *_args):
                """_args为访问日志；测试不打印请求。"""
                return

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        path = self.config / "modelConfig.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["providers"]["fixture"]["baseURL"] = "http://127.0.0.1:%d" % upstream.server_port
        path.write_text(json.dumps(cfg), encoding="utf-8")
        try:
            with BinaryHttpClient(self.base, timeout=2).open_response(
                    "/_model/fixture/responses", body=b"{}", method="POST") as response:
                first = response.read1(4096)
                self.assertEqual(first, b"data: ack\n\n")
                self.assertFalse(release.is_set())
                release.set()
                self.assertEqual(response.read(), b"data: final\n\n")
        finally:
            release.set()
            upstream.shutdown()
            upstream.server_close()
            thread.join(3)

    def test_harness_bootstrap_is_local_and_preserves_model_identity(self):
        """本机 Core 只获取代理元数据；provider 与 TTS 密钥均不下发。"""
        config_path = self.config / "modelConfig.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["tts"] = {"httpApiKeyEnv": "SYNLOVE_TTS_API_KEY"}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        secret_path = self.config / "secrets.json"
        secrets = json.loads(secret_path.read_text(encoding="utf-8"))
        secrets["tts"] = {"httpApiKey": "fixture-tts-key"}
        secret_path.write_text(json.dumps(secrets), encoding="utf-8")
        status, value = self.request("GET", "/v1/config/harness-bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(value["defaultModel"], {"provider": "fixture", "model": "alpha"})
        self.assertEqual(value["modelProxyProtocol"], 1)
        self.assertEqual(value["providers"]["fixture"]["baseURL"], "/_model/fixture")
        self.assertNotIn("apiKey", value["providers"]["fixture"])
        self.assertNotIn("tts", value)
        for secret in ("old-fixture-key", "fixture-tts-key", "https://model.example"):
            self.assertNotIn(secret, json.dumps(value))
        resolved = ModelHubGateway({"baseURL": self.base}).harness_bootstrap()
        self.assertEqual(resolved["providers"]["fixture"]["baseURL"], self.base + "/_model/fixture")
        self.assertNotIn("weixin", value)
        self.assertNotIn("other-owner-token", json.dumps(value))
        self.assertEqual(self.request("GET", "/v1/config/harness-bootstrap", headers={
            "Origin": "https://elsewhere.example"})[0], 403)

    def test_add_provider_preserves_other_secrets_and_rolls_back_on_failure(self):
        """新 provider 分文件保存；密钥写失败时定义文件恢复。"""
        body = {"provider": "second", "model": "beta", "baseURL": "https://second.example/v1",
                "apiKey": "new-fixture-key", "vision": True}
        status, saved = self.request("POST", "/v1/config/models", body)
        self.assertEqual(status, 200)
        self.assertNotIn("new-fixture-key", json.dumps(saved))
        config = json.loads((self.config / "modelConfig.json").read_text(encoding="utf-8"))
        secrets = json.loads((self.config / "secrets.json").read_text(encoding="utf-8"))
        self.assertEqual(config["other"], "preserve")
        self.assertNotIn("apiKey", config["providers"]["second"])
        self.assertEqual(secrets["providers"]["second"]["apiKey"], "new-fixture-key")
        self.assertEqual(secrets["weixin"]["token"], "other-owner-token")
        before = json.loads((self.config / "modelConfig.json").read_text(encoding="utf-8"))
        original_write = AtomicJson.write

        def fail_secret(path, value):
            """path/value 为写入参数；模拟密钥文件不可写。"""
            if Path(path).name == "secrets.json":
                raise OSError("fixture")
            return original_write(path, value)

        with patch.object(AtomicJson, "write", side_effect=fail_secret):
            status, _ = self.request("POST", "/v1/config/models",
                                     {"provider": "third", "model": "gamma",
                                      "baseURL": "https://third.example", "apiKey": "failed-key"})
        self.assertEqual(status, 503)
        self.assertEqual(json.loads((self.config / "modelConfig.json").read_text(encoding="utf-8")), before)

    def test_invalid_or_cross_origin_write_does_not_change_config(self):
        """拒绝未知模型、无效窗口及浏览器跨源管理请求。"""
        before = (self.config / "modelConfig.json").read_bytes()
        self.assertEqual(self.request("POST", "/v1/config/default",
                                      {"provider": "fixture", "model": "missing"})[0], 400)
        self.assertEqual(self.request("POST", "/v1/config/context-window",
                                      {"provider": "fixture", "model": "alpha", "tokens": 500})[0], 400)
        self.assertEqual(self.request("POST", "/v1/config/models",
                                      {"provider": "third", "model": "gamma",
                                       "baseURL": "https://third.example"},
                                      {"Origin": "https://elsewhere.example"})[0], 403)
        self.assertEqual(self.request("GET", "/v1/config/models", headers={
            "Origin": "https://elsewhere.example"})[0], 403)
        self.assertEqual((self.config / "modelConfig.json").read_bytes(), before)

    def test_inference_routes_text_and_image_without_exposing_credentials(self):
        """Models 经真实 HTTP 请求两种协议；拒绝未登记候选与跨源请求。"""
        ModelInferenceUpstream.received = []
        ModelInferenceUpstream.fail_models = set()
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), ModelInferenceUpstream)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            path = self.config / "modelConfig.json"
            cfg = json.loads(path.read_text(encoding="utf-8"))
            cfg["providers"]["fixture"].update({
                "baseURL": "http://127.0.0.1:%d/v1" % upstream.server_port,
                "api": "openai-responses"})
            path.write_text(json.dumps(cfg), encoding="utf-8")
            body = {"provider": "fixture", "model": "alpha", "prompt": "测试提示词",
                    "text": "在场证据", "imageBase64": base64.b64encode(b"jpeg").decode("ascii")}
            status, value = self.request("POST", "/v1/config/infer", body)
            self.assertEqual(status, 200)
            self.assertEqual(value["text"], ModelInferenceUpstream.reply)
            self.assertNotIn("old-fixture-key", json.dumps(value))
            received = ModelInferenceUpstream.received[0]
            self.assertEqual(received["path"], "/v1/responses")
            self.assertEqual(received["auth"], "Bearer old-fixture-key")
            self.assertEqual(received["body"]["input"][0]["content"][1]["type"], "input_image")
            self.assertFalse(received["body"]["store"])
            self.assertNotIn("tools", received["body"])
            self.assertEqual(self.request("POST", "/v1/config/infer", {**body, "model": "unknown"})[0], 400)
            self.assertEqual(self.request("POST", "/v1/config/infer", {**body,
                                          "imageBase64": "not-base64"})[0], 400)
            self.assertEqual(self.request("POST", "/v1/config/infer", body,
                                          {"Origin": "https://elsewhere.example"})[0], 403)
            self.assertEqual(len(ModelInferenceUpstream.received), 1)
            prompts = self.root / "prompts"
            prompts.mkdir()
            (prompts / "PresenceReasoning.md").write_text("在场提示词", encoding="utf-8")
            (prompts / "ScreenInitiative.md").write_text("屏幕提示词", encoding="utf-8")
            ModelInferenceUpstream.reply = json.dumps({
                "speak": False, "busy": False, "sensitive": False, "confidence": 0.9,
                "text": "暂不打扰", "topicKey": "fixture", "emotion": "neutral", "modality": "auto"})
            gateway = ModelHubGateway({"baseURL": self.base})
            self.assertEqual(json.loads(PresenceModelClient(self.root, gateway).ask({"device": "pc"}))
                             ["text"], "暂不打扰")
            screen = ScreenModel(self.root, gateway)
            self.assertFalse(screen.decide_screen(b"jpeg", {"device": "pc"})["speak"])
            self.assertEqual(screen.selected_model, {"provider": "fixture", "model": "alpha"})
            self.assertEqual(ModelInferenceUpstream.received[-1]["body"]["input"][0]
                             ["content"][1]["type"], "input_image")
            cfg["providers"]["fixture"]["api"] = "openai-completions"
            path.write_text(json.dumps(cfg), encoding="utf-8")
            self.assertEqual(self.request("POST", "/v1/config/infer", body)[0], 200)
            self.assertEqual(ModelInferenceUpstream.received[-1]["path"], "/v1/chat/completions")
            cfg["failover"]["order"] = [{"provider": "fixture", "model": "beta"}]
            cfg["providers"]["fixture"]["models"].append(
                {"id": "beta", "name": "Beta", "input": ["text"]})
            path.write_text(json.dumps(cfg), encoding="utf-8")
            ModelInferenceUpstream.fail_models = {"alpha"}
            start = len(ModelInferenceUpstream.received)
            self.assertEqual(json.loads(PresenceModelClient(self.root, gateway).ask({}))
                             ["text"], "暂不打扰")
            self.assertEqual([row["body"]["model"] for row in ModelInferenceUpstream.received[start:]],
                             ["alpha", "beta"])
        finally:
            ModelInferenceUpstream.fail_models = set()
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=3)

    def test_console_uses_model_hub_for_models_and_tool_plan(self):
        """无参数；启动真实 Node 控制台，验证模型设置及工具计划跨服务 HTTP 闭环。"""
        root = Path(os.environ.get("SYNLOVE_PERSONAL_AGENT_ROOT") or
                    Path(__file__).resolve().parents[2] / "personal-agent")
        service = self.root / "serviceConfig.json"
        catalog = json.loads((root / "config" / "serviceConfig.example.json").read_text(encoding="utf-8"))
        catalog["services"]["modelhub"]["baseURL"] = self.base
        service.write_text(json.dumps(catalog), encoding="utf-8")
        script = """
import { createServer } from 'node:http'
const catalog = JSON.parse(process.env.SYNLOVE_FIXTURE_CATALOG)
const core = createServer((req, res) => {
  res.setHeader('Content-Type', 'application/json')
  const path = new URL(req.url, 'http://127.0.0.1').pathname
  const body = path === '/v1/core/service-directory'
    ? { ok: true, service: 'core', protocol: 1, services: catalog.services }
    : path === '/v1/core/tool-inventory'
      ? { ok: true, service: 'core', protocol: 1, catalog: { packages: {}, tools: {} }, own: { packages: {}, tools: {} }, installed: [] }
      : { ok: true, exists: false, path: 'fixture', text: '', sha256: '', preset: 'fixture' }
  res.end(JSON.stringify(body))
})
await new Promise(resolve => core.listen(0, '127.0.0.1', resolve))
const coreUrl = `http://127.0.0.1:${core.address().port}`
process.env.SYNLOVE_CORE_BASE_URL = coreUrl + '/v1'
process.env.SYNLOVE_CORE_WEBURL = coreUrl
const { server, initialize_console } = await import('./console/server.mjs')
await initialize_console()
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
const url = `http://127.0.0.1:${server.address().port}`
async function call(path, body) {
  const response = await fetch(url + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  return { status: response.status, body: await response.json() }
}
try {
  const before = await call('/api/models')
  const window = await call('/api/models/context-window',
    { provider: 'fixture', model: 'alpha', tokens: 48000 })
  const added = await call('/api/models/add',
    { provider: 'fixture', model: 'beta' })
  const selected = await call('/api/models/default',
    { provider: 'fixture', model: 'beta' })
  const after = await call('/api/models')
  const tools = await call('/api/tools')
  console.log(JSON.stringify({ before, window, added, selected, after, toolsStatus: tools.status }))
} finally {
  await new Promise(resolve => server.close(resolve))
  await new Promise(resolve => core.close(resolve))
}
"""
        result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=root,
                                env={**os.environ, "SYNLOVE_SERVICE_CONFIG": str(service),
                                     "SYNLOVE_FIXTURE_CATALOG": json.dumps(catalog)},
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual([data[name]["status"] for name in
                          ("before", "window", "added", "selected", "after")], [200] * 5)
        self.assertEqual(data["before"]["body"]["default"]["model"], "alpha")
        self.assertEqual(data["after"]["body"]["default"]["model"], "beta")
        self.assertEqual(data["after"]["body"]["providers"][0]["models"][0]
                         ["contextWindow"], 48000)
        self.assertEqual(data["toolsStatus"], 200)
        command = subprocess.run([sys.executable, "-X", "utf8", "switch_model.py",
                                  "fixture", "alpha"], cwd=root,
                                 env={**os.environ, "SYNLOVE_SERVICE_CONFIG": str(service)},
                                 capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(command.returncode, 0, command.stderr)
        self.assertEqual(self.request("GET", "/v1/config/models")[1]["default"]["model"], "alpha")


if __name__ == "__main__":
    unittest.main()
